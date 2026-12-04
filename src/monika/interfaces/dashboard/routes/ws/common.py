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

from fastapi import APIRouter, Query, Request, WebSocket
from fastapi.responses import JSONResponse

from monika.core.security.http_auth import LOCAL_SESSION_COOKIE_NAME, SafeModeManager, get_ws_ticket_manager
from monika.core.streaming.session_keys import assert_session_owner
from monika.core.streaming.stream_scrubber import StatefulStreamScrubber
from monika.interfaces.dashboard.rbac import Role, require_role, resolve_role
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
_FALLBACK_WS_SECURITY: WeakKeyDictionary[object, tuple[str, Role]] = WeakKeyDictionary()


def attach_ws_security_state(websocket: WebSocket, *, fingerprint: str, base_role: Role) -> None:
    """Bind principal fingerprint & base role onto websocket.state (or WeakKeyDictionary on mocks)."""
    state = getattr(websocket, "state", None)
    if state is not None:
        state.auth_fingerprint = fingerprint
        state.base_role = base_role
        return
    _FALLBACK_WS_SECURITY[websocket] = (fingerprint, base_role)


def read_ws_security_state(websocket: WebSocket, *, default_role: Optional[Role]) -> tuple[str, Role]:
    """Read principal fingerprint & base role from websocket.state or fallback store safely."""
    state = getattr(websocket, "state", None)
    if state is not None:
        fp = str(getattr(state, "auth_fingerprint", "") or SafeModeManager.principal_fingerprint(""))
        base_r = getattr(state, "base_role", None) or default_role or Role.VIEWER
        return fp, base_r
    cached = _FALLBACK_WS_SECURITY.get(websocket)
    if cached is not None:
        return cached
    return SafeModeManager.principal_fingerprint(""), default_role or Role.VIEWER


def is_origin_allowed(websocket: WebSocket, is_localhost: bool) -> bool:
    origin = websocket.headers.get("origin")
    if not origin:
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
    except Exception:
        logging.getLogger("monika.suppressed").debug("suppressed")


async def resolve_ws_pre_accept_auth(
    websocket: WebSocket,
    *,
    client_host: str,
    is_localhost: bool,
    ws_logger: logging.Logger,
    log_prefix: str,
) -> tuple[bool, Optional[Role], Optional[str], bool]:
    """Authenticate WS upgrade via ?ticket= or headers/cookie; reject failed ?ticket= immediately."""
    ticket_mgr = get_ws_ticket_manager()
    role: Optional[Role] = None
    principal_uid: Optional[str] = None
    authenticated = False

    ticket_param = websocket.query_params.get("ticket")
    if ticket_param:
        ticket_payload = ticket_mgr.validate_and_consume(ticket_param)
        if ticket_payload:
            base_role = Role(ticket_payload.role) if ticket_payload.role in [r.value for r in Role] else Role.VIEWER
            fp = ticket_payload.fingerprint or SafeModeManager.principal_fingerprint("")
            role = SafeModeManager.resolve_effective_role(base_role, fp)
            attach_ws_security_state(websocket, fingerprint=fp, base_role=base_role)
            principal_uid = ticket_payload.user_id
            authenticated = True

    if not authenticated:
        auth_header = websocket.headers.get("authorization", "")
        bearer_key = auth_header.replace("Bearer ", "").strip() if auth_header.startswith("Bearer ") else ""
        cookie_key = websocket.cookies.get(LOCAL_SESSION_COOKIE_NAME, "").strip() if is_localhost else ""
        client_key = websocket.headers.get("x-api-key") or bearer_key or cookie_key or ""
        try:
            base_role = resolve_role(str(client_key), is_localhost=is_localhost)
            fp = SafeModeManager.principal_fingerprint(str(client_key))
            role = SafeModeManager.resolve_effective_role(base_role, fp)
            attach_ws_security_state(websocket, fingerprint=fp, base_role=base_role)
            authenticated = True
        except PermissionError:
            if client_key or ticket_param:
                reason = (
                    "Unauthorized: Expired or invalid ticket"
                    if (ticket_param and not client_key)
                    else "Unauthorized: Invalid API key"
                )
                ws_logger.warning(f"{log_prefix} Unauthorized connection attempt from {client_host}: {reason}")
                await close_ws_safely(websocket, code=1008, reason=reason)
                return True, None, None, False
            authenticated = False

    return False, role, principal_uid, authenticated


def authorize_ws_chat_session(
    requested_sid: Optional[str],
    role: Optional[Role],
    principal_uid: Optional[str],
) -> tuple[bool, str, str]:
    """Validate and authorize WebSocket agent-chat session_id (anti-IDOR) via session_keys."""
    role_val = role.value if role else "viewer"
    caller_uid = (principal_uid or f"dash_{role_val}").strip() or f"dash_{role_val}"
    if not requested_sid:
        return True, f"dash:{role_val}:{uuid.uuid4().hex[:8]}", ""
    clean_sid = requested_sid.strip()
    if not _VALID_SESSION_ID_RE.match(clean_sid):
        return False, "", "Forbidden: Invalid session_id format"
    try:
        assert_session_owner(clean_sid, caller_user_id=caller_uid, is_admin=(role == Role.ADMIN))
    except PermissionError as exc:
        return False, "", str(exc)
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
                    except Exception:
                        logging.getLogger("monika.suppressed").debug("suppressed")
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
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")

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


@router.post("/api/v1/ws/ticket", response_model=WsTicketResponse, tags=["WebSocket"])
@require_role(Role.VIEWER)
async def create_ws_ticket(request: Request) -> dict[str, Any]:
    """Generate an ephemeral, single-use ticket for secure WebSocket connection."""
    manager = get_ws_ticket_manager()
    role_val = getattr(request.state, "role", Role.VIEWER)
    role_str = role_val.value if isinstance(role_val, Role) else str(role_val)
    raw_uid = getattr(request.state, "user_id", None) or request.headers.get("X-User-Id") or f"dash_{role_str}"
    user_id = re.sub(r"[^a-zA-Z0-9_-]", "", str(raw_uid))[:48] or f"dash_{role_str}"
    fp = getattr(request.state, "auth_fingerprint", "") or ""
    ticket = manager.create_ticket(user_id=user_id, role=role_str, fingerprint=str(fp))
    return {
        "status": "success",
        "ticket": ticket,
        "expires_in_seconds": 30,
        "role": role_str,
        "web_pty_enabled": os.getenv("MONIKA_ENABLE_WEB_PTY", "false").strip().lower() == "true",
    }


def _extract_request_principal(request: Request) -> tuple[Role, str]:
    role_val = getattr(request.state, "role", Role.VIEWER)
    role = role_val if isinstance(role_val, Role) else Role.VIEWER
    raw_uid = getattr(request.state, "user_id", None) or request.headers.get("X-User-Id") or f"dash_{role.value}"
    user_id = re.sub(r"[^a-zA-Z0-9_-]", "", str(raw_uid))[:48] or f"dash_{role.value}"
    return role, user_id


@router.get("/api/v1/sessions", response_model=List[ConversationSessionItem], tags=["Sessions"])
@require_role(Role.VIEWER)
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


@router.get("/api/v1/sessions/{session_id}/messages", response_model=List[ConversationMessageItem], tags=["Sessions"])
@require_role(Role.VIEWER)
async def get_session_messages(
    session_id: str,
    request: Request,
    limit: int = Query(default=100, ge=1, le=500),
) -> list[dict[str, Any]]:
    """Retrieve conversation transcript for a given session."""
    from monika.application.services.session_history_service import SessionHistoryService

    return await SessionHistoryService.get_session_messages(session_id=session_id, limit=limit)


@router.patch("/api/v1/sessions/{session_id}", response_model=SessionMutationResponse, tags=["Sessions"])
@require_role(Role.OPERATOR)
async def rename_session(
    session_id: str,
    payload: SessionRenameRequest,
    request: Request,
) -> Any:
    """Rename a conversation session (enforces session ownership unless Admin)."""
    from monika.application.services.session_history_service import SessionHistoryService

    role, principal_uid = _extract_request_principal(request)
    ok_sid, clean_sid, sid_err = authorize_ws_chat_session(session_id, role, principal_uid)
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


@router.delete("/api/v1/sessions/{session_id}", response_model=SessionMutationResponse, tags=["Sessions"])
@require_role(Role.OPERATOR)
async def delete_session(
    session_id: str,
    request: Request,
) -> Any:
    """Delete a conversation session from canonical AgentSession and legacy TelegramConversation tables."""
    from monika.application.services.session_history_service import SessionHistoryService

    role, principal_uid = _extract_request_principal(request)
    ok_sid, clean_sid, sid_err = authorize_ws_chat_session(session_id, role, principal_uid)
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
