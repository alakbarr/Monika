"""
Read-Only Redacted System Log Streamer WebSocket Endpoint (/ws/logs).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
import logging
from typing import Optional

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

logger = logging.getLogger("TradingAgent.DashboardAPI.WebSocket.Logs")


@router.websocket("/ws/logs")
async def websocket_system_logs(websocket: WebSocket) -> None:
    """Read-only redacted live log streamer (requires Owner Auth + strict Origin + logs/ confinement)."""
    from monika.application.services.log_stream_service import LogStreamService

    direct_host = websocket.client.host if websocket.client else "127.0.0.1"
    client_host, is_localhost = resolve_client_locality(direct_host, websocket.headers)

    if not is_origin_allowed(websocket, is_localhost):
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
    authenticated = False
    device_id: Optional[str] = None

    ticket_param = websocket.query_params.get("ticket")
    if ticket_param:
        ticket_payload = ticket_mgr.validate_and_consume(ticket_param)
        if ticket_payload:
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
        if not auth_res.authenticated:
            await websocket.close(code=1008, reason="Unauthorized: Owner credentials required")
            return
        device_id = auth_res.device_id
        authenticated = True

    filename = websocket.query_params.get("file") or None
    min_level = (websocket.query_params.get("level") or "INFO").upper()
    try:
        streamer = LogStreamService.create_streamer(filename=filename, min_level=min_level)
    except (PermissionError, ValueError) as exc:
        await websocket.close(code=1008, reason=f"Invalid log target: {exc}")
        return

    await websocket.accept()
    register_device_ws(device_id, websocket)

    async def _pump_logs() -> None:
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

    async def _watch_disconnect(rx_fn: Callable[[], Awaitable[object]]) -> None:
        try:
            while True:
                frame = await rx_fn()
                if isinstance(frame, dict) and frame.get("type") == "websocket.disconnect":
                    return
        except WebSocketDisconnect:
            return

    stream_task: Optional[asyncio.Task[None]] = None
    disconnect_task: Optional[asyncio.Task[None]] = None
    try:
        rx_fn: Optional[Callable[[], Awaitable[object]]] = None
        if hasattr(websocket, "receive") and callable(websocket.receive):
            rx_fn = websocket.receive
        elif callable(getattr(websocket, "receive_text", None)):
            rx_fn = websocket.receive_text

        if rx_fn is not None:
            stream_task = asyncio.create_task(_pump_logs())
            disconnect_task = asyncio.create_task(_watch_disconnect(rx_fn))
            done, _ = await asyncio.wait(
                {stream_task, disconnect_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if stream_task in done:
                await stream_task
        else:
            await _pump_logs()
    except WebSocketDisconnect:
        logger.debug("Logs websocket client disconnected cleanly.")
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.debug(f"[Logs WS] Stream ended cleanly: {exc}")
    finally:
        streamer.stop()
        pending_tasks = [t for t in (stream_task, disconnect_task) if t is not None and not t.done()]
        for pending_task in pending_tasks:
            pending_task.cancel()
        if pending_tasks:
            done_cleanup, _ = await asyncio.wait(pending_tasks)
            for finished_task in done_cleanup:
                if not finished_task.cancelled():
                    finished_task.exception()
        unregister_device_ws(websocket, device_id)
