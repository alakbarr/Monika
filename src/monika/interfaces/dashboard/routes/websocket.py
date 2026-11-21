# ==============================================================================
# File: logging_observability/dashboard/routes/websocket.py
# Description: WebSocket Streaming & Conversation Session Endpoints
# ==============================================================================

import asyncio
import json
import logging
import os
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Query, Request, WebSocket, WebSocketDisconnect

from monika.core.security.http_auth import (
    LOCAL_SESSION_COOKIE_NAME,
    get_ws_ticket_manager,
    resolve_client_locality,
)
from monika.core.serialization import fast_json
from monika.core.streaming.session_keys import assert_session_owner
from monika.core.streaming.stream_scrubber import StatefulStreamScrubber
from monika.core.streaming.streaming_lease import get_stream_lease_coordinator
from monika.interfaces.dashboard.rbac import ROLE_HIERARCHY, Role, require_role, resolve_role
from monika.interfaces.dashboard.routes.common import (
    _active_websockets,
    _client_queues,
    get_buffered_events_since,
    get_current_stream_seq,
    get_dashboard_dependency,
)

logger = logging.getLogger("TradingAgent.DashboardAPI.WebSocket")

router = APIRouter()
websocket_router = router

MAX_ACTIVE_WEBSOCKETS = 100
_VALID_SESSION_ID_RE = re.compile(r"^[a-zA-Z0-9:_-]{1,96}$")


def _is_origin_allowed(websocket: WebSocket, is_localhost: bool) -> bool:
    origin = websocket.headers.get("origin")
    if not origin:
        # Direct non-browser clients (CLI, automated scripts, backend integration tests)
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


@router.post("/api/v1/ws/ticket", tags=["WebSocket"])
@require_role(Role.VIEWER)
async def create_ws_ticket(request: Request):
    """Generate an ephemeral, single-use ticket for secure WebSocket connection."""
    manager = get_ws_ticket_manager()
    role_val = getattr(request.state, "role", Role.VIEWER)
    role_str = role_val.value if isinstance(role_val, Role) else str(role_val)
    raw_uid = getattr(request.state, "user_id", None) or request.headers.get("X-User-Id") or f"dash_{role_str}"
    user_id = re.sub(r"[^a-zA-Z0-9_-]", "", str(raw_uid))[:48] or f"dash_{role_str}"
    ticket = manager.create_ticket(user_id=user_id, role=role_str)
    return {
        "status": "success",
        "ticket": ticket,
        "expires_in_seconds": 30,
        "role": role_str,
    }


@router.websocket("/ws/live-feed")
async def websocket_live_feed(websocket: WebSocket):
    """Real-time WebSocket stream untuk push updates tick, posisi, dan activity logs with auth verification."""
    direct_host = websocket.client.host if websocket.client else "127.0.0.1"
    client_host, is_localhost = resolve_client_locality(direct_host, websocket.headers)

    if not _is_origin_allowed(websocket, is_localhost):
        logger.warning(f"[Dashboard WS] Disallowed Origin '{websocket.headers.get('origin')}' from {client_host}")
        try:
            await websocket.close(code=1008, reason="Forbidden: Origin not allowed")
        except Exception:
            pass
        return

    if websocket.query_params.get("token") or websocket.query_params.get("api_key"):
        logger.warning(f"[Dashboard WS] Rejected query parameter auth (?token=/api_key=) from {client_host}")
        try:
            await websocket.close(
                code=1008,
                reason="Forbidden: Query parameter API keys are disabled; use ?ticket= or headers",
            )
        except Exception:
            pass
        return

    ticket_mgr = get_ws_ticket_manager()

    role = None
    authenticated = False

    ticket_param = websocket.query_params.get("ticket")
    if ticket_param:
        ticket_payload = ticket_mgr.validate_and_consume(ticket_param)
        if ticket_payload:
            role = Role(ticket_payload.role) if ticket_payload.role in [r.value for r in Role] else Role.VIEWER
            authenticated = True

    if not authenticated:
        auth_header = websocket.headers.get("authorization", "")
        bearer_key = auth_header.replace("Bearer ", "").strip() if auth_header.startswith("Bearer ") else ""
        cookie_key = websocket.cookies.get(LOCAL_SESSION_COOKIE_NAME, "").strip() if is_localhost else ""
        client_key = websocket.headers.get("x-api-key") or bearer_key or cookie_key or ""

        try:
            role = resolve_role(str(client_key), is_localhost=is_localhost)
            authenticated = True
        except PermissionError:
            if client_key:
                logger.warning(f"[Dashboard WS] Unauthorized connection attempt from {client_host}")
                try:
                    await websocket.close(code=1008, reason="Unauthorized: Invalid API key")
                except Exception:
                    pass
                return
            authenticated = False

    if len(_active_websockets) >= MAX_ACTIVE_WEBSOCKETS:
        logger.warning(f"[Dashboard WS] Max concurrent WebSocket limit ({MAX_ACTIVE_WEBSOCKETS}) reached")
        try:
            await websocket.close(code=1013, reason="Server busy: WebSocket connection limit reached")
        except Exception:
            pass
        return

    await websocket.accept()

    if not authenticated:
        try:
            raw_auth = await asyncio.wait_for(websocket.receive_text(), timeout=10.0)
            auth_msg = json.loads(raw_auth)
            if auth_msg.get("type") == "authenticate":
                if auth_msg.get("ticket"):
                    ticket_payload = ticket_mgr.validate_and_consume(auth_msg["ticket"])
                    if ticket_payload:
                        role = (
                            Role(ticket_payload.role) if ticket_payload.role in [r.value for r in Role] else Role.VIEWER
                        )
                        authenticated = True
                    else:
                        try:
                            await websocket.close(code=1008, reason="Unauthorized: Expired or invalid ticket")
                        except Exception:
                            pass
                        return
                else:
                    token = auth_msg.get("token") or auth_msg.get("api_key") or ""
                    role = resolve_role(str(token), is_localhost=is_localhost)
                    authenticated = True
            else:
                try:
                    await websocket.close(code=1008, reason="Unauthorized: Expected authenticate message")
                except Exception:
                    pass
                return
        except WebSocketDisconnect:
            logger.info(f"[Dashboard WS] Client disconnected during handshake from {client_host}")
            return
        except (asyncio.TimeoutError, json.JSONDecodeError, PermissionError) as auth_err:
            err_detail = (
                str(auth_err)
                if str(auth_err)
                else f"{type(auth_err).__name__} (timed out waiting for authenticate message)"
            )
            logger.warning(f"[Dashboard WS] Handshake auth failed from {client_host}: {err_detail}")
            try:
                await websocket.close(code=1008, reason="Unauthorized: Authentication handshake failed")
            except Exception:
                pass
            return

    queue: asyncio.Queue = asyncio.Queue(maxsize=1000)
    _active_websockets.add(websocket)
    _client_queues[websocket] = queue

    async def _send_worker():
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                if isinstance(item, str):
                    await websocket.send_text(item)
                elif isinstance(item, (bytes, bytearray)):
                    await websocket.send_bytes(bytes(item))
                else:
                    await websocket.send_text(fast_json.dumps(item))
                queue.task_done()
        except Exception:
            pass

    sender_task = asyncio.create_task(_send_worker())

    try:
        current_seq = get_current_stream_seq()
        await queue.put(
            {
                "type": "connection_established",
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "status": "connected",
                "seq": current_seq,
                "as_of_seq": current_seq,
            }
        )

        # Replay catch-up on reconnect if since_seq was provided via query param
        since_raw = websocket.query_params.get("since_seq") or websocket.query_params.get("last_seq")
        if since_raw:
            try:
                since_seq = int(since_raw)
                missed_events = get_buffered_events_since(since_seq)
                for ev in missed_events:
                    await queue.put(ev)
            except ValueError, TypeError:
                pass

        try:
            from monika.domain.risk.approval_hub import ApprovalHub

            open_reqs = ApprovalHub.get_instance().get_open_requests()
            if open_reqs:
                await queue.put(
                    {
                        "type": "open_approvals",
                        "requests": open_reqs,
                        "seq": get_current_stream_seq(),
                        "as_of_seq": get_current_stream_seq(),
                    }
                )
        except Exception:
            pass

        while True:
            data = await websocket.receive_text()
            if data == "ping":
                await queue.put("pong")
            elif data:
                try:
                    msg = json.loads(data)
                    if msg.get("type") == "authenticate":
                        await queue.put({"type": "authenticated", "role": role.value if role else "viewer"})
                    elif msg.get("type") in ("replay", "catch_up", "sync"):
                        since_seq = msg.get("since_seq") or msg.get("last_seq") or 0
                        missed = get_buffered_events_since(int(since_seq))
                        await queue.put(
                            {
                                "type": "replay_batch",
                                "events": missed,
                                "count": len(missed),
                                "as_of_seq": get_current_stream_seq(),
                            }
                        )
                    elif msg.get("type") == "steer":
                        if not role or ROLE_HIERARCHY.get(role, -1) < ROLE_HIERARCHY.get(Role.OPERATOR, 1):
                            await queue.put({"type": "error", "message": "Forbidden: Requires OPERATOR role or above"})
                            continue
                        text = msg.get("message") or (
                            msg.get("payload", {}).get("message") if isinstance(msg.get("payload"), dict) else None
                        )
                        symbol = msg.get("symbol") or "ALL"
                        if text:
                            from monika.domain.risk.approval_hub import ApprovalHub

                            operator_tag = f"ws:{role.value if role else 'client'}"
                            steer_res = await ApprovalHub.get_instance().steer(symbol, str(text), operator=operator_tag)
                            await queue.put({"type": "steer_acknowledged", **steer_res})
                    elif msg.get("type") in ("approve", "approval_approve"):
                        if not role or ROLE_HIERARCHY.get(role, -1) < ROLE_HIERARCHY.get(Role.OPERATOR, 1):
                            await queue.put({"type": "error", "message": "Forbidden: Requires OPERATOR role or above"})
                            continue
                        req_id = msg.get("request_id") or msg.get("action_id")
                        operator_tag = f"ws:{role.value if role else 'client'}"
                        from monika.domain.risk.approval_hub import ApprovalHub

                        ok, res_str = await ApprovalHub.get_instance().approve(str(req_id), operator=operator_tag)
                        await queue.put(
                            {"type": "approval_result", "request_id": req_id, "success": ok, "message": res_str}
                        )
                    elif msg.get("type") in ("reject", "approval_reject"):
                        if not role or ROLE_HIERARCHY.get(role, -1) < ROLE_HIERARCHY.get(Role.OPERATOR, 1):
                            await queue.put({"type": "error", "message": "Forbidden: Requires OPERATOR role or above"})
                            continue
                        req_id = msg.get("request_id") or msg.get("action_id")
                        reason = msg.get("reason", "")
                        operator_tag = f"ws:{role.value if role else 'client'}"
                        from monika.domain.risk.approval_hub import ApprovalHub

                        ok, res_str = await ApprovalHub.get_instance().reject(
                            str(req_id), operator=operator_tag, reason=reason
                        )
                        await queue.put(
                            {"type": "approval_result", "request_id": req_id, "success": ok, "message": res_str}
                        )
                except Exception:
                    pass
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        _active_websockets.discard(websocket)
        _client_queues.pop(websocket, None)
        try:
            queue.put_nowait(None)
        except Exception:
            pass
        sender_task.cancel()
        try:
            await sender_task
        except asyncio.CancelledError:
            pass


class TokenCoalescingBuffer:
    """
    High-performance 30 FPS (~33ms flush interval) token coalescing stream buffer.
    Coalesces incoming fine-grained tokens/chunks and safely strips reasoning blocks
    and credentials via StatefulStreamScrubber before dispatching over WebSocket.
    """

    def __init__(
        self,
        websocket: WebSocket,
        flush_interval: float = 0.033,
        max_buffer_chars: int = 120,
        scrub: bool = True,
    ):
        self.websocket = websocket
        self.flush_interval = flush_interval
        self.max_buffer_chars = max_buffer_chars
        self._buffer: list[str] = []
        self._buffer_len: int = 0
        self._last_flush: float = 0.0
        self.has_streamed: bool = False
        self.scrubber: Optional[StatefulStreamScrubber] = StatefulStreamScrubber() if scrub else None
        self._last_thought_idx: int = 0

    async def push(self, token: str):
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
                        pass
            if not token:
                return
        self.has_streamed = True
        self._buffer.append(token)
        self._buffer_len += len(token)
        now = asyncio.get_event_loop().time()

        should_flush = (
            self._buffer_len >= self.max_buffer_chars
            or (self._buffer_len > 0 and (now - self._last_flush) >= self.flush_interval)
            or ("\n" in token)
        )
        if should_flush:
            await self.flush()

    async def flush(self, final: bool = False):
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
        self._last_flush = asyncio.get_event_loop().time()
        try:
            await self.websocket.send_json({"type": "delta", "text": chunk})
        except Exception:
            pass

    async def stream_text(self, text: str):
        """Streams text smoothly through the coalescing buffer at ~30 FPS."""
        tokens = re.findall(r"\S+|\s+", text)
        for tok in tokens:
            await self.push(tok)
            now = asyncio.get_event_loop().time()
            if (now - self._last_flush) >= self.flush_interval:
                await self.flush()
                await asyncio.sleep(self.flush_interval)
        await self.flush(final=True)


def _authorize_ws_chat_session(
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


@router.websocket("/ws/agent-chat")
async def websocket_agent_chat(websocket: WebSocket):
    """Bidirectional streaming chat with Trading Agent for dashboard."""
    direct_host = websocket.client.host if websocket.client else "127.0.0.1"
    client_host, is_localhost = resolve_client_locality(direct_host, websocket.headers)

    if not _is_origin_allowed(websocket, is_localhost):
        logger.warning(f"[AgentChat WS] Disallowed Origin '{websocket.headers.get('origin')}' from {client_host}")
        try:
            await websocket.close(code=1008, reason="Forbidden: Origin not allowed")
        except Exception:
            pass
        return

    if websocket.query_params.get("token") or websocket.query_params.get("api_key"):
        logger.warning(f"[AgentChat WS] Rejected query parameter auth (?token=/api_key=) from {client_host}")
        try:
            await websocket.close(
                code=1008,
                reason="Forbidden: Query parameter API keys are disabled; use ?ticket= or headers",
            )
        except Exception:
            pass
        return

    ticket_mgr = get_ws_ticket_manager()

    role: Optional[Role] = None
    principal_uid: Optional[str] = None
    authenticated = False

    ticket_param = websocket.query_params.get("ticket")
    if ticket_param:
        ticket_payload = ticket_mgr.validate_and_consume(ticket_param)
        if ticket_payload:
            role = Role(ticket_payload.role) if ticket_payload.role in [r.value for r in Role] else Role.VIEWER
            principal_uid = ticket_payload.user_id
            authenticated = True

    if not authenticated:
        auth_header = websocket.headers.get("authorization", "")
        bearer_key = auth_header.replace("Bearer ", "").strip() if auth_header.startswith("Bearer ") else ""
        cookie_key = websocket.cookies.get(LOCAL_SESSION_COOKIE_NAME, "").strip() if is_localhost else ""
        client_key = websocket.headers.get("x-api-key") or bearer_key or cookie_key or ""

        try:
            role = resolve_role(str(client_key), is_localhost=is_localhost)
            authenticated = True
        except PermissionError as e:
            if client_key:
                logger.warning(f"[AgentChat WS] Unauthorized attempt from {client_host}: {e}")
                try:
                    await websocket.close(code=1008, reason="Unauthorized: Invalid API key")
                except Exception:
                    pass
                return
            authenticated = False

    if len(_active_websockets) >= MAX_ACTIVE_WEBSOCKETS:
        logger.warning(f"[AgentChat WS] Max concurrent WebSocket limit ({MAX_ACTIVE_WEBSOCKETS}) reached")
        try:
            await websocket.close(code=1013, reason="Server busy: WebSocket connection limit reached")
        except Exception:
            pass
        return

    requested_sid_param = websocket.query_params.get("session_id")
    session_id = ""
    if authenticated:
        ok_sid, session_id, sid_err = _authorize_ws_chat_session(
            requested_sid_param,
            role,
            principal_uid,
        )
        if not ok_sid:
            logger.warning(f"[AgentChat WS] Rejected session access from {client_host}: {sid_err}")
            try:
                await websocket.close(code=1008, reason=sid_err)
            except Exception:
                pass
            return

    await websocket.accept()

    if not authenticated:
        try:
            raw_auth = await asyncio.wait_for(websocket.receive_text(), timeout=10.0)
            auth_msg = json.loads(raw_auth)
            if auth_msg.get("type") == "authenticate":
                if auth_msg.get("ticket"):
                    ticket_payload = ticket_mgr.validate_and_consume(auth_msg["ticket"])
                    if ticket_payload:
                        role = (
                            Role(ticket_payload.role) if ticket_payload.role in [r.value for r in Role] else Role.VIEWER
                        )
                        principal_uid = ticket_payload.user_id
                        authenticated = True
                    else:
                        try:
                            await websocket.close(code=1008, reason="Unauthorized: Expired or invalid ticket")
                        except Exception:
                            pass
                        return
                else:
                    token = auth_msg.get("token") or auth_msg.get("api_key") or ""
                    role = resolve_role(str(token), is_localhost=is_localhost)
                    authenticated = True
            else:
                try:
                    await websocket.close(code=1008, reason="Unauthorized: Expected authenticate message")
                except Exception:
                    pass
                return
        except WebSocketDisconnect:
            logger.info(f"[AgentChat WS] Client disconnected during handshake from {client_host}")
            return
        except (asyncio.TimeoutError, json.JSONDecodeError, PermissionError) as auth_err:
            err_detail = (
                str(auth_err)
                if str(auth_err)
                else f"{type(auth_err).__name__} (timed out waiting for authenticate message)"
            )
            logger.warning(f"[AgentChat WS] Handshake auth failed from {client_host}: {err_detail}")
            try:
                await websocket.close(code=1008, reason="Unauthorized: Authentication handshake failed")
            except Exception:
                pass
            return

        ok_sid, session_id, sid_err = _authorize_ws_chat_session(
            requested_sid_param,
            role,
            principal_uid,
        )
        if not ok_sid:
            logger.warning(f"[AgentChat WS] Rejected session access from {client_host}: {sid_err}")
            try:
                await websocket.close(code=1008, reason=sid_err)
            except Exception:
                pass
            return
    tier_models = {}
    try:
        from monika.core.config.settings import load_settings

        _cfg = load_settings()
        _task_roles = _cfg.get("llm", {}).get("task_roles") or _cfg.get("llm", {}).get("roles", {})
        tier_models = {
            "fast": _task_roles.get("chat_interactive_fast", {}).get("primary")
            or _task_roles.get("chat_telegram", {}).get("primary", "gemini-3.5-flash-lite"),
            "medium": _task_roles.get("chat_interactive_balanced", {}).get("primary")
            or _task_roles.get("chat_telegram_medium", {}).get("primary", "glm-5.3-flash"),
            "complex": _task_roles.get("chat_interactive_reasoning", {}).get("primary")
            or _task_roles.get("chat_telegram_complex", {}).get("primary", "deepseek-v4.1-flash-1017"),
            "deep_research": _task_roles.get("chat_interactive_pro", {}).get("primary")
            or _task_roles.get("deep_research", {}).get("primary", "gemini-4-argon"),
        }
    except Exception as _cfg_err:
        logger.debug(f"[AgentChat WS] Failed to resolve tier models: {_cfg_err}")

    turn_task: Optional[asyncio.Task] = None

    try:
        await websocket.send_json(
            {
                "type": "connection_established",
                "role": role.value if role else "viewer",
                "session_id": session_id,
                "current_seq": get_current_stream_seq(),
                "tier_models": tier_models,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
        )
        since_raw = websocket.query_params.get("since_seq") or websocket.query_params.get("last_seq")
        if since_raw is not None:
            try:
                since_seq = int(since_raw)
                missed_events = get_buffered_events_since(since_seq)
                for ev in missed_events:
                    ev_sid = ev.get("session_id")
                    if ev_sid is None or ev_sid == session_id:
                        await websocket.send_text(fast_json.dumps(ev))
            except ValueError, TypeError:
                pass
        try:
            from monika.domain.risk.approval_hub import ApprovalHub

            open_reqs = ApprovalHub.get_instance().get_open_requests()
            if open_reqs:
                await websocket.send_json(
                    {
                        "type": "open_approvals",
                        "requests": open_reqs,
                    }
                )
        except Exception:
            pass

        from monika.core.config.settings import load_settings

        raw_settings = get_dashboard_dependency("settings") or load_settings()
        settings: dict = dict(raw_settings) if isinstance(raw_settings, dict) else raw_settings.model_dump()
        from monika.application.agent.chat_agent import ChatAgent

        agent = ChatAgent(settings=settings, user_id=session_id, is_admin=(role == Role.ADMIN))

        tools_used: list[str] = []

        async def tool_event_hook(event_type: str, data: dict):
            if event_type == "start":
                tool_name = data.get("tool", "")
                if tool_name not in tools_used:
                    tools_used.append(tool_name)
                await websocket.send_json(
                    {
                        "type": "tool_start",
                        "tool": tool_name,
                        "input": data.get("input", {}),
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    }
                )
            elif event_type == "result":
                await websocket.send_json(
                    {
                        "type": "tool_result",
                        "tool": data.get("tool", ""),
                        "summary": data.get("summary", ""),
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    }
                )

        agent.set_tool_event_listener(tool_event_hook)

        while True:
            raw_data = await websocket.receive_text()
            if raw_data == "ping":
                await websocket.send_text("pong")
                continue

            try:
                msg = json.loads(raw_data)
            except Exception:
                await websocket.send_json({"type": "error", "message": "Invalid JSON format"})
                continue

            event_type = msg.get("type", "message")

            if event_type == "authenticate":
                token = msg.get("token") or msg.get("api_key") or ""
                try:
                    role = resolve_role(str(token), is_localhost=is_localhost)
                    agent.is_admin = role == Role.ADMIN
                    await websocket.send_json({"type": "authenticated", "role": role.value})
                except PermissionError:
                    await websocket.send_json({"type": "error", "message": "Invalid authentication token"})
                continue

            if event_type == "interrupt":
                user_role_level = ROLE_HIERARCHY.get(role, 0) if role is not None else 0
                if user_role_level < ROLE_HIERARCHY.get(Role.OPERATOR, 1):
                    await websocket.send_json(
                        {
                            "type": "error",
                            "message": "Forbidden: Interrupting the agent requires Operator or Admin role.",
                        }
                    )
                    continue
                interrupted = agent.interrupt("Turn interrupted by dashboard user.")
                if turn_task and not turn_task.done():
                    turn_task.cancel()
                await websocket.send_json(
                    {
                        "type": "interrupted",
                        "success": interrupted,
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    }
                )
                continue

            if event_type in ("reset_session", "clear_session", "clear"):
                user_role_level = ROLE_HIERARCHY.get(role, 0) if role is not None else 0
                if user_role_level < ROLE_HIERARCHY.get(Role.OPERATOR, 1):
                    await websocket.send_json(
                        {
                            "type": "error",
                            "message": "Forbidden: Resetting chat session requires Operator or Admin role.",
                        }
                    )
                    continue
                if turn_task and not turn_task.done():
                    turn_task.cancel()
                deleted_count = await agent.reset(session_id=session_id)
                await websocket.send_json(
                    {
                        "type": "session_reset",
                        "session_id": session_id,
                        "deleted_messages": deleted_count,
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    }
                )
                continue

            elif event_type == "approval_response":
                user_role_level = ROLE_HIERARCHY.get(role, 0) if role is not None else 0
                if user_role_level < ROLE_HIERARCHY.get(Role.OPERATOR, 1):
                    await websocket.send_json(
                        {
                            "type": "error",
                            "message": "Forbidden: Approving or denying actions requires Operator or Admin role.",
                        }
                    )
                    continue

                action_id = msg.get("action_id", "")
                decision = str(msg.get("decision", "")).lower()
                operator_tag = f"ws:{role.value if role else 'client'}"

                try:
                    from monika.domain.risk.approval_hub import ApprovalHub

                    if decision in ("allow_once", "allow_session"):
                        await ApprovalHub.get_instance().approve(action_id, operator=operator_tag)
                    elif decision in ("deny", "reject"):
                        await ApprovalHub.get_instance().reject(
                            action_id, operator=operator_tag, reason=str(msg.get("reason", ""))
                        )
                except Exception:
                    pass

                if decision == "allow_once":
                    ok, res_text = await agent.confirm_action(action_id)
                    await websocket.send_json(
                        {
                            "type": "complete",
                            "text": res_text,
                            "action_id": action_id,
                            "status": "approved" if ok else "failed",
                        }
                    )
                elif decision == "allow_session":
                    ok, res_text = await agent.approve_for_session(action_id)
                    await websocket.send_json(
                        {
                            "type": "complete",
                            "text": res_text,
                            "action_id": action_id,
                            "status": "session_approved" if ok else "failed",
                        }
                    )
                elif decision in ("deny", "reject"):
                    res_text = await agent.reject_action(action_id)
                    await websocket.send_json(
                        {
                            "type": "complete",
                            "text": res_text,
                            "action_id": action_id,
                            "status": "denied",
                        }
                    )
                else:
                    await websocket.send_json(
                        {
                            "type": "error",
                            "message": f"Unknown decision '{decision}'. Use allow_once, allow_session, or deny.",
                        }
                    )
                continue

            elif event_type == "message":
                user_role_level = ROLE_HIERARCHY.get(role, 0) if role is not None else 0
                if user_role_level < ROLE_HIERARCHY.get(Role.OPERATOR, 1):
                    await websocket.send_json(
                        {
                            "type": "error",
                            "message": "Forbidden: Sending messages to the chat agent requires Operator or Admin role.",
                        }
                    )
                    continue

                if turn_task and not turn_task.done():
                    await websocket.send_json(
                        {
                            "type": "error",
                            "message": "Agent is currently busy processing another message. Please wait or interrupt.",
                        }
                    )
                    continue

                text = msg.get("text", "").strip()
                if not text:
                    continue

                model_pref = msg.get("model", "auto")
                processed_text = text
                if model_pref in ("fast", "tier_lite") and not text.startswith("/"):
                    processed_text = f"/fast {text}"
                elif model_pref in ("deep_research", "research") and not text.startswith("/"):
                    processed_text = f"/research {text}"
                elif model_pref in ("medium", "tier_medium") and not text.startswith("/"):
                    processed_text = f"/medium {text}"
                elif model_pref in ("complex", "tier_deep") and not text.startswith("/"):
                    processed_text = f"/analyze {text}"

                tools_used.clear()

                async def _run_chat_turn(input_text: str):
                    try:
                        async with get_stream_lease_coordinator().acquire_lease(
                            f"ws:{session_id}",
                            owner="websocket_agent_chat",
                            timeout_sec=10.0,
                            duration_sec=60.0,
                        ) as stream_lease:
                            coalescer = TokenCoalescingBuffer(websocket, flush_interval=0.033)

                            async def _leased_token_cb(chunk: str) -> None:
                                await stream_lease.write(chunk, writer_fn=coalescer.push)

                            try:
                                reply_text, pending = await agent.handle(input_text, token_callback=_leased_token_cb)
                            except TypeError:
                                reply_text, pending = await agent.handle(input_text)

                            if "Turn interrupted" in reply_text:
                                return

                            stream_lease.heartbeat()
                            if not coalescer.has_streamed:
                                await coalescer.stream_text(reply_text)
                            else:
                                await coalescer.flush(final=True)

                            import base64

                            if hasattr(agent, "pop_pending_charts"):
                                charts = agent.pop_pending_charts()
                                for chart_buf in charts:
                                    try:
                                        chart_buf.seek(0)
                                        b64_chart = base64.b64encode(chart_buf.getvalue()).decode("utf-8")
                                        await websocket.send_json(
                                            {
                                                "type": "chart_image",
                                                "data": b64_chart,
                                                "timestamp": datetime.now(timezone.utc).isoformat(),
                                            }
                                        )
                                    except Exception as _ch_err:
                                        logger.warning(f"Failed to stream chart over WS: {_ch_err}")

                            if hasattr(agent, "pop_pending_files"):
                                files = agent.pop_pending_files()
                                for filename, file_buf in files:
                                    try:
                                        file_buf.seek(0)
                                        b64_file = base64.b64encode(file_buf.getvalue()).decode("utf-8")
                                        await websocket.send_json(
                                            {
                                                "type": "file_download",
                                                "filename": filename,
                                                "data": b64_file,
                                                "timestamp": datetime.now(timezone.utc).isoformat(),
                                            }
                                        )
                                    except Exception as _f_err:
                                        logger.warning(f"Failed to stream file over WS: {_f_err}")

                            if pending:
                                await websocket.send_json(
                                    {
                                        "type": "approval_request",
                                        "action": pending.to_dict(),
                                        "expires_in": 90,
                                        "timestamp": datetime.now(timezone.utc).isoformat(),
                                    }
                                )

                            sanitized_reply = StatefulStreamScrubber.scrub_text(reply_text)
                            await websocket.send_json(
                                {
                                    "type": "complete",
                                    "text": sanitized_reply,
                                    "tools_used": list(tools_used),
                                    "timestamp": datetime.now(timezone.utc).isoformat(),
                                }
                            )
                    except asyncio.CancelledError:
                        raise
                    except Exception as err:
                        err_id = uuid.uuid4().hex[:8]
                        logger.error(f"[AgentChat WS] Error during turn [ErrorID: {err_id}]: {err}", exc_info=True)
                        await websocket.send_json(
                            {
                                "type": "error",
                                "message": f"Agent turn failed (error_id={err_id})",
                                "error_id": err_id,
                                "timestamp": datetime.now(timezone.utc).isoformat(),
                            }
                        )

                turn_task = asyncio.create_task(_run_chat_turn(processed_text))

    except WebSocketDisconnect:
        logger.info(f"[AgentChat WS] Disconnected {session_id}")
    except Exception as e:
        logger.debug(f"[AgentChat WS] Session error: {e}")
    finally:
        if turn_task and not turn_task.done():
            turn_task.cancel()


@router.get("/api/v1/sessions", tags=["Sessions"])
@require_role(Role.VIEWER)
async def list_sessions(
    request: Request,
    source: Optional[str] = Query(default=None, description="'telegram' or 'dashboard'"),
    limit: int = Query(default=50, ge=1, le=200),
):
    """List conversation sessions with message counts, activity times, and preview."""
    from sqlalchemy import desc, func, select

    from monika.infrastructure.database.db import AsyncSessionLocal
    from monika.infrastructure.database.models import TelegramConversation

    async with AsyncSessionLocal() as session:
        query = (
            select(
                TelegramConversation.telegram_user_id,
                func.count(TelegramConversation.id).label("message_count"),
                func.max(TelegramConversation.timestamp).label("last_active"),
                func.min(TelegramConversation.timestamp).label("first_active"),
            )
            .group_by(TelegramConversation.telegram_user_id)
            .order_by(desc("last_active"))
            .limit(limit)
        )

        if source == "dashboard":
            query = query.where(TelegramConversation.telegram_user_id.like("dash%"))
        elif source == "telegram":
            query = query.where(~TelegramConversation.telegram_user_id.like("dash%"))

        rows = (await session.execute(query)).all()

        results = []
        for row in rows:
            uid = row.telegram_user_id
            latest = (
                await session.execute(
                    select(TelegramConversation.message, TelegramConversation.role)
                    .where(TelegramConversation.telegram_user_id == uid)
                    .order_by(TelegramConversation.timestamp.desc())
                    .limit(1)
                )
            ).first()

            results.append(
                {
                    "session_id": uid,
                    "source": "dashboard" if uid.startswith("dash") else "telegram",
                    "message_count": row.message_count,
                    "last_active": row.last_active.isoformat() if row.last_active else None,
                    "first_active": row.first_active.isoformat() if row.first_active else None,
                    "last_message": latest.message[:120] if latest else "",
                    "last_role": latest.role if latest else "",
                }
            )
        return results


@router.get("/api/v1/sessions/{session_id}/messages", tags=["Sessions"])
@require_role(Role.VIEWER)
async def get_session_messages(
    session_id: str,
    request: Request,
    limit: int = Query(default=100, ge=1, le=500),
):
    """Retrieve conversation transcript for a given session."""
    from sqlalchemy import select

    from monika.infrastructure.database.db import AsyncSessionLocal
    from monika.infrastructure.database.models import TelegramConversation

    async with AsyncSessionLocal() as session:
        stmt = (
            select(TelegramConversation)
            .where(TelegramConversation.telegram_user_id == session_id)
            .order_by(TelegramConversation.timestamp.asc())
            .limit(limit)
        )
        msgs = (await session.execute(stmt)).scalars().all()
        return [
            {
                "id": m.id,
                "session_id": m.telegram_user_id,
                "role": m.role,
                "message": m.message,
                "timestamp": m.timestamp.isoformat() if m.timestamp else None,
            }
            for m in msgs
        ]


@router.websocket("/ws/logs")
async def websocket_system_logs(websocket: WebSocket):
    """Read-only redacted live log streamer (requires Role.OPERATOR + strict Origin + logs/ confinement)."""
    from monika.application.services.log_stream_service import LogStreamService

    direct_host = websocket.client.host if websocket.client else "127.0.0.1"
    client_host, is_localhost = resolve_client_locality(direct_host, websocket.headers)

    if not _is_origin_allowed(websocket, is_localhost):
        logger.warning(f"[Logs WS] Disallowed Origin '{websocket.headers.get('origin')}' from {client_host}")
        await websocket.close(code=1008, reason="Forbidden: Origin not allowed")
        return

    if websocket.query_params.get("token") or websocket.query_params.get("api_key"):
        await websocket.close(
            code=1008,
            reason="Forbidden: Query parameter API keys are disabled; use ?ticket= or headers",
        )
        return

    ticket_mgr = get_ws_ticket_manager()
    role: Optional[Role] = None
    authenticated = False

    ticket_param = websocket.query_params.get("ticket")
    if ticket_param:
        ticket_payload = ticket_mgr.validate_and_consume(ticket_param)
        if ticket_payload:
            role = Role(ticket_payload.role) if ticket_payload.role in [r.value for r in Role] else Role.VIEWER
            authenticated = True

    if not authenticated:
        auth_header = websocket.headers.get("authorization", "")
        bearer_key = auth_header.replace("Bearer ", "").strip() if auth_header.startswith("Bearer ") else ""
        cookie_key = websocket.cookies.get(LOCAL_SESSION_COOKIE_NAME, "").strip() if is_localhost else ""
        client_key = websocket.headers.get("x-api-key") or bearer_key or cookie_key or ""
        try:
            role = resolve_role(str(client_key), is_localhost=is_localhost)
            authenticated = True
        except PermissionError:
            await websocket.close(code=1008, reason="Unauthorized: Operator or Admin credentials required")
            return

    role_level = ROLE_HIERARCHY.get(role, 0) if role is not None else 0
    if role_level < ROLE_HIERARCHY[Role.OPERATOR]:
        await websocket.close(code=1008, reason="Forbidden: Role.OPERATOR or ADMIN required for live logs")
        return

    filename = websocket.query_params.get("file") or None
    min_level = (websocket.query_params.get("level") or "INFO").upper()
    try:
        streamer = LogStreamService.create_streamer(filename=filename, min_level=min_level)
    except (PermissionError, ValueError) as exc:
        await websocket.close(code=1008, reason=f"Invalid log target: {exc}")
        return

    await websocket.accept()
    try:
        snapshot = await LogStreamService.read_recent_lines(filename=filename, min_level=min_level, limit=80)
        await websocket.send_json({"type": "snapshot", **snapshot})
        async for line in streamer.tail(poll_interval_seconds=0.5):
            await websocket.send_json(
                {
                    "type": "log_line",
                    "file": streamer.log_path.name,
                    "line": line,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                }
            )
    except WebSocketDisconnect:
        pass
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.debug(f"[Logs WS] Stream ended cleanly: {exc}")
    finally:
        streamer.stop()


@router.websocket("/ws/terminal")
@router.websocket("/ws/pty/{session_id}")
async def websocket_terminal_pty(websocket: WebSocket, session_id: Optional[str] = None):
    """Interactive bidirectional PTY terminal console streaming via PtyBridgeManager (opt-in only)."""
    from monika.infrastructure.sandboxes.pty_bridge import get_pty_bridge_manager

    direct_host = websocket.client.host if websocket.client else "127.0.0.1"
    client_host, is_localhost = resolve_client_locality(direct_host, websocket.headers)

    if os.getenv("MONIKA_ENABLE_WEB_PTY", "false").strip().lower() != "true":
        logger.warning(f"[PtyBridge] Rejected disabled Web PTY attempt from {client_host}")
        try:
            await websocket.close(
                code=1008,
                reason="Forbidden: Web PTY terminal is disabled by default (set MONIKA_ENABLE_WEB_PTY=true to enable)",
            )
        except Exception:
            pass
        return

    if not _is_origin_allowed(websocket, is_localhost):
        logger.warning(f"[PtyBridge] Disallowed Origin '{websocket.headers.get('origin')}' from {client_host}")
        await websocket.close(code=1008, reason="Forbidden: Origin not allowed")
        return

    if websocket.query_params.get("token") or websocket.query_params.get("api_key"):
        logger.warning(f"[PtyBridge] Rejected query parameter auth (?token=/api_key=) from {client_host}")
        await websocket.close(
            code=1008,
            reason="Forbidden: Query parameter API keys are disabled; use ?ticket= or headers",
        )
        return

    ticket_mgr = get_ws_ticket_manager()
    role: Optional[Role] = None
    authenticated = False

    ticket_param = websocket.query_params.get("ticket")
    if ticket_param:
        ticket_payload = ticket_mgr.validate_and_consume(ticket_param)
        if ticket_payload:
            role = Role(ticket_payload.role) if ticket_payload.role in [r.value for r in Role] else Role.VIEWER
            authenticated = True

    if not authenticated:
        auth_header = websocket.headers.get("authorization", "")
        bearer_key = auth_header.replace("Bearer ", "").strip() if auth_header.startswith("Bearer ") else ""
        cookie_key = websocket.cookies.get(LOCAL_SESSION_COOKIE_NAME, "").strip() if is_localhost else ""
        client_key = websocket.headers.get("x-api-key") or bearer_key or cookie_key or ""

        # Terminal shell requires explicit token or ticket even on localhost to prevent CSWSH attacks
        if not client_key and not ticket_param:
            logger.warning(
                f"[PtyBridge] Rejected terminal shell connection on localhost without explicit token or ticket from {client_host}"
            )
            await websocket.close(code=1008, reason="Forbidden: Terminal shell requires explicit ticket or API key")
            return

        try:
            role = resolve_role(str(client_key), is_localhost=is_localhost)
            authenticated = True
        except PermissionError:
            logger.warning(f"[PtyBridge] Unauthorized terminal connection attempt from {client_host}")
            await websocket.close(code=1008, reason="Unauthorized: Invalid API key")
            return

    if role != Role.ADMIN:
        logger.warning(f"[PtyBridge] Forbidden: Role '{role}' cannot access terminal shell from {client_host}")
        await websocket.close(code=1008, reason="Forbidden: ADMIN role required for terminal shell")
        return

    await websocket.accept()
    sid = session_id or str(uuid.uuid4())
    manager = get_pty_bridge_manager()
    pty_session = await manager.get_or_create_session(sid)
    recv_task: Optional[asyncio.Task[None]] = None
    flush_task: Optional[asyncio.Task[None]] = None

    try:
        await websocket.send_text(f"\x1b[33m[Monika PTY Bridge] Connected session {sid}\x1b[0m\r\n")
        # Replay history buffer if returning to active session
        history = pty_session.get_history()
        if history:
            await websocket.send_text(history)

        async def _receiver() -> None:
            while not pty_session.is_closed:
                try:
                    data = await websocket.receive_text()
                    if not data:
                        continue
                    # Parse control frames (resize or structured input)
                    if data.startswith("{") and data.endswith("}"):
                        try:
                            msg = json.loads(data)
                            if msg.get("type") == "resize":
                                cols = max(20, min(int(msg.get("cols", 80)), 500))
                                rows = max(5, min(int(msg.get("rows", 24)), 200))
                                await pty_session.resize(cols, rows)
                                continue
                            elif msg.get("type") == "input":
                                data = str(msg.get("data", ""))
                        except Exception:
                            pass
                    await pty_session.write_input(data)
                    if not pty_session.process:
                        responses = pty_session.append_output(data)
                        for resp in responses:
                            await websocket.send_bytes(resp)
                except WebSocketDisconnect:
                    break
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    logger.debug(f"[PtyBridge] Receiver error: {e}")
                    break

        async def _flusher() -> None:
            # If real subprocess is attached, stream its stdout chunks and record into buffer
            if pty_session.process and pty_session.process.stdout:
                while not pty_session.is_closed:
                    try:
                        chunk = await pty_session.process.stdout.read(1024)
                        if not chunk:
                            break
                        text = chunk.decode("utf-8", errors="replace")
                        pty_session.append_output(text)
                        await websocket.send_text(text)
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        break
            else:
                while not pty_session.is_closed:
                    await asyncio.sleep(0.05)
                    buffered = pty_session.drain_output()
                    if buffered:
                        try:
                            await websocket.send_text(buffered)
                        except WebSocketDisconnect, ConnectionResetError, RuntimeError:
                            break

        recv_task = asyncio.create_task(_receiver())
        flush_task = asyncio.create_task(_flusher())
        _done, pending = await asyncio.wait(
            {recv_task, flush_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
    except Exception as e:
        logger.warning(f"[PtyBridge] WebSocket error: {e}")
    finally:
        for task in (recv_task, flush_task):
            if task is not None and not task.done():
                task.cancel()
        await manager.close_session(sid)
        try:
            await websocket.close()
        except Exception:
            pass
