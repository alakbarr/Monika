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
    get_ws_ticket_manager,
    resolve_client_locality,
)
from monika.interfaces.dashboard.routes.ws.common import (
    is_origin_allowed,
    register_device_ws,
    router,
    unregister_device_ws,
    verify_ws_owner_credential,
)

logger = logging.getLogger("TradingAgent.DashboardAPI.WebSocket.PtyBridge")
_active_pty_sockets: dict[WebSocket, str] = {}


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
    authenticated = False
    pty_fp = ""
    device_id: Optional[str] = None

    ticket_param = websocket.query_params.get("ticket")
    if ticket_param:
        ticket_payload = ticket_mgr.validate_and_consume(ticket_param)
        if ticket_payload:
            pty_fp = ticket_payload.fingerprint or ""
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
        if not client_key and not ticket_param:
            await websocket.close(code=1008, reason="Forbidden: Terminal shell requires explicit ticket or API key")
            return
        auth_res = await verify_ws_owner_credential(str(client_key), is_localhost=is_localhost)
        if not auth_res.authenticated:
            await websocket.close(code=1008, reason="Unauthorized: Invalid API key")
            return
        pty_fp = auth_res.fingerprint
        device_id = auth_res.device_id
        authenticated = True

    await websocket.accept()
    _active_pty_sockets[websocket] = pty_fp
    register_device_ws(device_id, websocket)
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
        unregister_device_ws(websocket, device_id)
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
