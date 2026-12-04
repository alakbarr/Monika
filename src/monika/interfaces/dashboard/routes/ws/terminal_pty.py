"""
Bidirectional PTY Terminal WebSocket Endpoints (/ws/terminal, /ws/pty/{session_id}).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from typing import Optional
import uuid

from fastapi import WebSocket, WebSocketDisconnect

from monika.core.security.http_auth import (
    LOCAL_SESSION_COOKIE_NAME,
    SafeModeManager,
    get_ws_ticket_manager,
    resolve_client_locality,
)
from monika.interfaces.dashboard.rbac import Role, resolve_role
from monika.interfaces.dashboard.routes.ws.common import close_ws_safely, is_origin_allowed, router

logger = logging.getLogger("TradingAgent.DashboardAPI.WebSocket.PtyBridge")
_active_pty_sockets: dict[WebSocket, str] = {}


async def close_pty_sessions_for_fingerprint(fingerprint: str) -> int:
    """Immediately terminate active PTY WebSocket sessions bound to a downgraded principal."""
    closed = 0
    for ws, ws_fp in list(_active_pty_sockets.items()):
        if ws_fp == fingerprint:
            await close_ws_safely(ws, code=1008, reason="Forbidden: Admin privileges downgraded via Safe Mode")
            closed += 1
    return closed


@router.websocket("/ws/terminal")
@router.websocket("/ws/pty/{session_id}")
async def websocket_terminal_pty(websocket: WebSocket, session_id: Optional[str] = None) -> None:
    """Interactive bidirectional PTY terminal console streaming via PtyBridgeManager (opt-in only)."""
    from monika.application.services.onboarding_service import OnboardingService

    get_pty_bridge_manager = OnboardingService.get_pty_bridge_manager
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
            logging.getLogger("monika.suppressed").debug("suppressed")
        return

    if not is_origin_allowed(websocket, is_localhost):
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
    pty_fp = ""

    ticket_param = websocket.query_params.get("ticket")
    if ticket_param:
        ticket_payload = ticket_mgr.validate_and_consume(ticket_param)
        if ticket_payload:
            base_role = Role(ticket_payload.role) if ticket_payload.role in [r.value for r in Role] else Role.VIEWER
            pty_fp = ticket_payload.fingerprint or ""
            role = SafeModeManager.resolve_effective_role(base_role, pty_fp) if pty_fp else base_role
            authenticated = True

    if not authenticated:
        auth_header = websocket.headers.get("authorization", "")
        bearer_key = auth_header.replace("Bearer ", "").strip() if auth_header.startswith("Bearer ") else ""
        cookie_key = websocket.cookies.get(LOCAL_SESSION_COOKIE_NAME, "").strip() if is_localhost else ""
        client_key = websocket.headers.get("x-api-key") or bearer_key or cookie_key or ""
        if not client_key and not ticket_param:
            await websocket.close(code=1008, reason="Forbidden: Terminal shell requires explicit ticket or API key")
            return
        try:
            base_role = resolve_role(str(client_key), is_localhost=is_localhost)
            pty_fp = SafeModeManager.principal_fingerprint(str(client_key))
            role = SafeModeManager.resolve_effective_role(base_role, pty_fp)
            authenticated = True
        except PermissionError:
            await websocket.close(code=1008, reason="Unauthorized: Invalid API key")
            return

    if role != Role.ADMIN:
        await websocket.close(code=1008, reason="Forbidden: ADMIN role required for terminal shell")
        return

    await websocket.accept()
    _active_pty_sockets[websocket] = pty_fp
    sid = session_id or str(uuid.uuid4())
    manager = get_pty_bridge_manager()
    pty_session = await manager.get_or_create_session(sid)
    recv_task: Optional[asyncio.Task[None]] = None
    flush_task: Optional[asyncio.Task[None]] = None

    try:
        await websocket.send_text(f"\x1b[33m[Monika PTY Bridge] Connected session {sid}\x1b[0m\r\n")
        history = pty_session.get_history()
        if history:
            await websocket.send_text(history)

        async def _receiver() -> None:
            while not pty_session.is_closed:
                try:
                    data = await websocket.receive_text()
                    if not data:
                        continue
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
                            logging.getLogger("monika.suppressed").debug("suppressed")
                    await pty_session.write_input(data)
                    if not pty_session.process:
                        for resp in pty_session.append_output(data):
                            await websocket.send_bytes(resp)
                except WebSocketDisconnect:
                    break
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    logger.debug(f"[PtyBridge] Receiver error: {e}")
                    break

        async def _flusher() -> None:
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
        _done, pending = await asyncio.wait({recv_task, flush_task}, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.warning(f"[PtyBridge] WebSocket error: {e}")
    finally:
        _active_pty_sockets.pop(websocket, None)
        for task in (recv_task, flush_task):
            if task is not None and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError, Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")
        await manager.close_session(sid)
        try:
            await websocket.close()
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")
