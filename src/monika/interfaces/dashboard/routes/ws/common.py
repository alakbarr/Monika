"""
WebSocket Shared Auth, Bounded Coalescing Buffer, Ticket Issuance & Conversation Session Routes.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import uuid
from typing import Any, List, Optional
from weakref import WeakKeyDictionary

from fastapi import APIRouter, Depends, Query, Request, WebSocket
from fastapi.responses import JSONResponse

from monika.core.security.http_auth import (
    LOCAL_SESSION_COOKIE_NAME,
    OwnerAuthResult,
    get_ws_ticket_manager,
    is_trusted_native_origin,
    verify_owner_credential_async,
)
from monika.core.streaming.session_keys import assert_session_owner
from monika.core.streaming.stream_scrubber import StatefulStreamScrubber
from monika.interfaces.dashboard.auth import require_owner_dep
from monika.interfaces.dashboard.schemas import (
    ConversationMessageItem,
    ConversationSessionItem,
    SessionMutationResponse,
    SessionRenameRequest,
    WsTicketResponse,
)

logger = logging.getLogger("TradingAgent.DashboardAPI.WebSocket")

router = APIRouter()
websocket_router = router

MAX_ACTIVE_WEBSOCKETS = 100
_VALID_SESSION_ID_RE = re.compile(r"^[a-zA-Z0-9:_-]{1,96}$")
_FALLBACK_WS_SECURITY: WeakKeyDictionary[object, tuple[str, Optional[str]]] = WeakKeyDictionary()
_DEVICE_WS_CONNECTIONS: dict[str, set[WebSocket]] = {}
_PENDING_WS_RESERVATIONS: set[object] = set()


def try_reserve_ws_slot(websocket: object, active_set: set[Any], *, limit: int = MAX_ACTIVE_WEBSOCKETS) -> bool:
    """Synchronously reserve a WebSocket capacity slot before accept()/auth awaits (RC-14)."""
    if websocket in active_set or websocket in _PENDING_WS_RESERVATIONS:
        return True
    if (len(active_set) + len(_PENDING_WS_RESERVATIONS)) >= int(limit):
        return False
    _PENDING_WS_RESERVATIONS.add(websocket)
    return True


def promote_ws_reservation(websocket: Any, active_set: set[Any]) -> None:
    """Promote a reserved slot into ``active_set`` once handshake authentication succeeds."""
    _PENDING_WS_RESERVATIONS.discard(websocket)
    active_set.add(websocket)


def release_ws_reservation(websocket: object) -> None:
    """Release an unpromoted pending WebSocket reservation on auth failure, cancel, or disconnect."""
    _PENDING_WS_RESERVATIONS.discard(websocket)


def register_device_ws(device_id: Optional[str], websocket: WebSocket) -> None:
    """Register an authenticated WebSocket under its `device_id` for instant revocation."""
    if not device_id:
        return
    bucket = _DEVICE_WS_CONNECTIONS.setdefault(device_id, set())
    bucket.add(websocket)


def unregister_device_ws(websocket: WebSocket, device_id: Optional[str] = None) -> None:
    """Remove a disconnected WebSocket from the active per-device registry."""
    if device_id:
        bucket = _DEVICE_WS_CONNECTIONS.get(device_id)
        if bucket is not None:
            bucket.discard(websocket)
            if not bucket:
                _DEVICE_WS_CONNECTIONS.pop(device_id, None)
        return
    for key in list(_DEVICE_WS_CONNECTIONS.keys()):
        bucket = _DEVICE_WS_CONNECTIONS[key]
        bucket.discard(websocket)
        if not bucket:
            _DEVICE_WS_CONNECTIONS.pop(key, None)


def get_active_ws_count_for_device(device_id: str) -> int:
    """Return number of open WebSocket channels linked to `device_id`."""
    return len(_DEVICE_WS_CONNECTIONS.get(device_id, ()))


async def close_all_ws_for_device(
    device_id: str,
    *,
    code: int = 1008,
    reason: str = "Device revoked",
) -> int:
    """Close all open WebSocket channels for `device_id` in parallel (<100ms) on revocation."""
    targets = list(_DEVICE_WS_CONNECTIONS.pop(device_id, ()))
    if not targets:
        return 0
    await asyncio.gather(
        *(close_ws_safely(ws, code=code, reason=reason) for ws in targets),
        return_exceptions=True,
    )
    return len(targets)


class DashboardDeviceWsSessionAdapter:
    """Adapter implementing `DeviceWsSessionPort` for immediate 4-channel WS revocation."""

    async def close_device_sockets(
        self,
        device_id: str,
        *,
        code: int = 1008,
        reason: str = "Device revoked",
    ) -> int:
        return await close_all_ws_for_device(device_id, code=code, reason=reason)

    def count_device_sockets(self, device_id: str) -> int:
        return get_active_ws_count_for_device(device_id)


async def _verify_device_token_for_ws(token: str) -> Optional[str]:
    try:
        from monika.core.container import resolve_port
        from monika.domain.ports.device_pairing_port import DevicePairingStorePort

        store = resolve_port("device_pairing_store", DevicePairingStorePort)
        return await store.verify_device_token(token)
    except Exception as exc:
        logger.debug("[Dashboard WS] Fail-closed device verification unavailable: %s", exc)
        return None


async def verify_ws_owner_credential(
    candidate_token: str,
    *,
    is_localhost: bool,
) -> OwnerAuthResult:
    """Verify WebSocket token (`DASHBOARD_API_KEY`, `mkd_*` device token, or local boot token)."""
    configured_api_key = os.getenv("DASHBOARD_API_KEY", "").strip() or None
    return await verify_owner_credential_async(
        str(candidate_token or ""),
        is_localhost=is_localhost,
        configured_api_key=configured_api_key,
        async_device_verifier=_verify_device_token_for_ws,
    )


def attach_ws_security_state(
    websocket: WebSocket,
    *,
    fingerprint: str,
    device_id: Optional[str] = None,
) -> None:
    """Bind principal fingerprint and optional device_id onto websocket.state (or fallback map)."""
    state = getattr(websocket, "state", None)
    if state is not None:
        state.auth_fingerprint = fingerprint
        state.device_id = device_id
        return
    _FALLBACK_WS_SECURITY[websocket] = (fingerprint, device_id)


def read_ws_security_state(websocket: WebSocket) -> tuple[str, Optional[str]]:
    """Read principal fingerprint and optional device_id from websocket.state or fallback store safely."""
    state = getattr(websocket, "state", None)
    if state is not None:
        fp = str(getattr(state, "auth_fingerprint", "") or "")
        dev_id = getattr(state, "device_id", None)
        return fp, (str(dev_id) if dev_id else None)
    cached = _FALLBACK_WS_SECURITY.get(websocket)
    if cached is not None:
        return cached
    return "", None


def is_origin_allowed(websocket: WebSocket, is_localhost: bool) -> bool:
    origin = websocket.headers.get("origin")
    if not origin:
        return True
    if is_trusted_native_origin(origin):
        return True
    allowed_raw = os.getenv("DASHBOARD_ALLOWED_ORIGINS", "")
    allowed = [o.strip() for o in allowed_raw.split(",") if o.strip() and o.strip() != "*"] or [
        "http://localhost:5173",
        "http://localhost:4173",
        "http://localhost:3000",
        "http://localhost:8000",
        "http://127.0.0.1:5173",
        "http://127.0.0.1:4173",
        "http://127.0.0.1:3000",
        "http://127.0.0.1:8000",
    ]
    return origin in allowed


async def close_ws_safely(websocket: WebSocket, code: int, reason: str) -> None:
    """Close a WebSocket best-effort while suppressing already-disconnected errors."""
    try:
        await websocket.close(code=code, reason=reason)
    except Exception as exc:
        logger.debug("Best-effort websocket close failed: %s", exc)


async def resolve_ws_pre_accept_auth(
    websocket: WebSocket,
    *,
    client_host: str,
    is_localhost: bool,
    ws_logger: logging.Logger,
    log_prefix: str,
) -> tuple[bool, Optional[str], Optional[str], bool]:
    """Authenticate WS upgrade via ?ticket= or headers/cookie; reject failed ?ticket= immediately."""
    ticket_mgr = get_ws_ticket_manager()
    principal_uid: Optional[str] = None
    device_id: Optional[str] = None
    authenticated = False

    ticket_param = websocket.query_params.get("ticket")
    if ticket_param:
        ticket_payload = ticket_mgr.validate_and_consume(ticket_param)
        if ticket_payload:
            attach_ws_security_state(
                websocket,
                fingerprint=ticket_payload.fingerprint,
                device_id=ticket_payload.device_id,
            )
            principal_uid = ticket_payload.user_id
            device_id = ticket_payload.device_id
            authenticated = True

    if not authenticated:
        auth_header = websocket.headers.get("authorization", "")
        bearer_key = auth_header.replace("Bearer ", "").strip() if auth_header.startswith("Bearer ") else ""
        cookie_key = websocket.cookies.get(LOCAL_SESSION_COOKIE_NAME, "").strip() if is_localhost else ""
        client_key = (
            websocket.headers.get("x-device-token")
            or websocket.headers.get("x-api-key")
            or bearer_key
            or cookie_key
            or ""
        )
        auth_res = await verify_ws_owner_credential(str(client_key), is_localhost=is_localhost)
        if auth_res.authenticated:
            attach_ws_security_state(
                websocket,
                fingerprint=auth_res.fingerprint,
                device_id=auth_res.device_id,
            )
            principal_uid = auth_res.principal_id
            device_id = auth_res.device_id
            authenticated = True
        elif client_key or ticket_param:
            reason = (
                "Unauthorized: Expired or invalid ticket"
                if (ticket_param and not client_key)
                else "Unauthorized: Invalid API key"
            )
            ws_logger.warning(f"{log_prefix} Unauthorized connection attempt from {client_host}: {reason}")
            await close_ws_safely(websocket, code=1008, reason=reason)
            return True, None, None, False

    return False, principal_uid, device_id, authenticated


def authorize_ws_chat_session(
    requested_sid: Optional[str],
    principal_uid: Optional[str],
) -> tuple[bool, str, str]:
    """Validate WebSocket agent-chat session_id format and owner continuity."""
    caller_uid = (principal_uid or "owner").strip() or "owner"
    if not requested_sid:
        return True, f"dash:owner:{uuid.uuid4().hex[:8]}", ""
    clean_sid = requested_sid.strip()
    if not _VALID_SESSION_ID_RE.match(clean_sid):
        return False, "", "Forbidden: Invalid session_id format"
    assert_session_owner(clean_sid, caller_user_id=caller_uid, is_admin=True)
    return True, clean_sid, ""


class TokenCoalescingBuffer:
    """
    30 FPS (~33ms flush interval) bounded token coalescing stream buffer.
    Scrubs reasoning blocks and credentials via StatefulStreamScrubber before WebSocket dispatch.
    """

    MAX_PENDING_CHUNKS = 512

    def __init__(
        self,
        websocket: WebSocket,
        flush_interval: float = 0.033,
        max_buffer_chars: int = 120,
        scrub: bool = True,
    ) -> None:
        self.websocket = websocket
        self.flush_interval = flush_interval
        self.max_buffer_chars = max_buffer_chars
        self._buffer: list[str] = []
        self._buffer_len: int = 0
        self._last_flush: float = 0.0
        self.has_streamed: bool = False
        self.scrubber: Optional[StatefulStreamScrubber] = StatefulStreamScrubber() if scrub else None
        self._last_thought_idx: int = 0

    async def push(self, token: str) -> None:
        if not token:
            return
        if self.scrubber is not None:
            token = self.scrubber.process_delta(token)
            curr_thought_len = len(self.scrubber._accumulated_thinking)
            if curr_thought_len > self._last_thought_idx:
                new_parts = self.scrubber._accumulated_thinking[self._last_thought_idx :]
                self._last_thought_idx = curr_thought_len
                thought_str = "".join(new_parts)
                if thought_str:
                    try:
                        await self.websocket.send_json({"type": "thought_delta", "text": thought_str})
                    except Exception as exc:
                        logger.debug("Websocket thought_delta send skipped: %s", exc)
            if not token:
                return
        self.has_streamed = True
        if len(self._buffer) >= self.MAX_PENDING_CHUNKS:
            await self.flush()
        self._buffer.append(token)
        self._buffer_len += len(token)
        now = asyncio.get_running_loop().time()

        should_flush = (
            self._buffer_len >= self.max_buffer_chars
            or (self._buffer_len > 0 and (now - self._last_flush) >= self.flush_interval)
            or ("\n" in token)
        )
        if should_flush:
            await self.flush()

    async def flush(self, final: bool = False) -> None:
        if final and self.scrubber is not None:
            trailing = self.scrubber.flush()
            if trailing:
                self._buffer.append(trailing)
                self._buffer_len += len(trailing)

        if not self._buffer:
            return
        chunk = "".join(self._buffer)
        self._buffer.clear()
        self._buffer_len = 0
        self._last_flush = asyncio.get_running_loop().time()
        try:
            await self.websocket.send_json({"type": "delta", "text": chunk})
        except Exception as exc:
            logger.debug("Websocket delta send skipped: %s", exc)

    async def stream_text(self, text: str) -> None:
        """Streams text smoothly through the coalescing buffer at ~30 FPS."""
        tokens = re.findall(r"\S+|\s+", text)
        for tok in tokens:
            await self.push(tok)
            now = asyncio.get_running_loop().time()
            if (now - self._last_flush) >= self.flush_interval:
                await self.flush()
                await asyncio.sleep(self.flush_interval)
        await self.flush(final=True)


@router.post(
    "/api/v1/ws/ticket", response_model=WsTicketResponse, tags=["WebSocket"], dependencies=[Depends(require_owner_dep)]
)
async def create_ws_ticket(request: Request) -> dict[str, Any]:
    """Generate an ephemeral, single-use ticket for secure WebSocket connection."""
    manager = get_ws_ticket_manager()
    raw_uid = getattr(request.state, "principal_id", None) or request.headers.get("X-User-Id") or "owner"
    user_id = re.sub(r"[^a-zA-Z0-9_-]", "", str(raw_uid))[:48] or "owner"
    device_id = getattr(request.state, "device_id", None)
    fp = getattr(request.state, "auth_fingerprint", "") or ""
    ticket = manager.create_ticket(user_id=user_id, device_id=device_id, fingerprint=str(fp))
    return {
        "status": "success",
        "ticket": ticket,
        "expires_in_seconds": 60,
        "web_pty_enabled": os.getenv("MONIKA_ENABLE_WEB_PTY", "false").strip().lower() == "true",
    }


def _extract_request_principal(request: Request) -> str:
    raw_uid = getattr(request.state, "principal_id", None) or request.headers.get("X-User-Id") or "owner"
    return re.sub(r"[^a-zA-Z0-9_-]", "", str(raw_uid))[:48] or "owner"


@router.get(
    "/api/v1/sessions",
    response_model=List[ConversationSessionItem],
    tags=["Sessions"],
    dependencies=[Depends(require_owner_dep)],
)
async def list_sessions(
    request: Request,
    source: Optional[str] = Query(default=None, description="'telegram', 'dashboard', 'web', or 'cli'"),
    channel: Optional[str] = Query(
        default=None, description="Alias for source ('web', 'dashboard', 'telegram', 'cli')"
    ),
    search: Optional[str] = Query(default=None, description="Case-insensitive filter on session id, title, or preview"),
    limit: int = Query(default=50, ge=1, le=200),
) -> list[dict[str, Any]]:
    """List conversation sessions with message counts, activity times, title, and preview."""
    from monika.application.services.session_history_service import SessionHistoryService

    return await SessionHistoryService.list_sessions(source=source, channel=channel, search=search, limit=limit)


@router.get(
    "/api/v1/sessions/{session_id}/messages",
    response_model=List[ConversationMessageItem],
    tags=["Sessions"],
    dependencies=[Depends(require_owner_dep)],
)
async def get_session_messages(
    session_id: str,
    request: Request,
    limit: int = Query(default=100, ge=1, le=500),
) -> list[dict[str, Any]]:
    """Retrieve conversation transcript for a given session."""
    from monika.application.services.session_history_service import SessionHistoryService

    return await SessionHistoryService.get_session_messages(session_id=session_id, limit=limit)


@router.patch(
    "/api/v1/sessions/{session_id}",
    response_model=SessionMutationResponse,
    tags=["Sessions"],
    dependencies=[Depends(require_owner_dep)],
)
async def rename_session(
    session_id: str,
    payload: SessionRenameRequest,
    request: Request,
) -> Any:
    """Rename a conversation session."""
    from monika.application.services.session_history_service import SessionHistoryService

    principal_uid = _extract_request_principal(request)
    ok_sid, clean_sid, sid_err = authorize_ws_chat_session(session_id, principal_uid)
    if not ok_sid:
        return JSONResponse(status_code=403, content={"status": "forbidden", "message": sid_err})

    clean_title = payload.title.strip()
    if not clean_title:
        return JSONResponse(
            status_code=422, content={"status": "validation_error", "message": "Title cannot be empty."}
        )

    updated = await SessionHistoryService.rename_session(session_id=clean_sid, title=clean_title)
    if not updated:
        return JSONResponse(
            status_code=404,
            content={"status": "not_found", "message": f"Session '{clean_sid}' not found."},
        )
    return SessionMutationResponse(
        status="success",
        session_id=clean_sid,
        title=clean_title,
        message="Session renamed.",
    )


@router.delete(
    "/api/v1/sessions/{session_id}",
    response_model=SessionMutationResponse,
    tags=["Sessions"],
    dependencies=[Depends(require_owner_dep)],
)
async def delete_session(
    session_id: str,
    request: Request,
) -> Any:
    """Delete a conversation session from canonical AgentSession and legacy TelegramConversation tables."""
    from monika.application.services.session_history_service import SessionHistoryService

    principal_uid = _extract_request_principal(request)
    ok_sid, clean_sid, sid_err = authorize_ws_chat_session(session_id, principal_uid)
    if not ok_sid:
        return JSONResponse(status_code=403, content={"status": "forbidden", "message": sid_err})

    outcome = await SessionHistoryService.delete_session(session_id=clean_sid)
    if not outcome.get("existed"):
        return JSONResponse(
            status_code=404,
            content={"status": "not_found", "message": f"Session '{clean_sid}' not found."},
        )
    return SessionMutationResponse(
        status="success",
        session_id=clean_sid,
        deleted_messages=int(outcome.get("deleted_messages") or 0),
        message="Session deleted.",
    )
