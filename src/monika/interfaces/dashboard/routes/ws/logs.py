"""
Read-Only Redacted System Log Streamer WebSocket Endpoint (/ws/logs).
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
import os

from fastapi import WebSocket, WebSocketDisconnect

from monika.core.security.http_auth import (
    LOCAL_SESSION_COOKIE_NAME,
    get_ws_ticket_manager,
    resolve_client_locality,
    verify_owner_credential,
)
from monika.interfaces.dashboard.routes.ws.common import is_origin_allowed, router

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

    ticket_param = websocket.query_params.get("ticket")
    if ticket_param:
        ticket_payload = ticket_mgr.validate_and_consume(ticket_param)
        if ticket_payload:
            authenticated = True

    if not authenticated:
        auth_header = websocket.headers.get("authorization", "")
        bearer_key = auth_header.replace("Bearer ", "").strip() if auth_header.startswith("Bearer ") else ""
        cookie_key = websocket.cookies.get(LOCAL_SESSION_COOKIE_NAME, "").strip() if is_localhost else ""
        client_key = websocket.headers.get("x-api-key") or bearer_key or cookie_key or ""
        configured_api_key = os.getenv("DASHBOARD_API_KEY", "").strip() or None
        auth_res = verify_owner_credential(
            str(client_key),
            is_localhost=is_localhost,
            configured_api_key=configured_api_key,
        )
        if not auth_res.authenticated:
            await websocket.close(code=1008, reason="Unauthorized: Owner credentials required")
            return
        authenticated = True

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
        logging.getLogger("monika.suppressed").debug("suppressed")
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.debug(f"[Logs WS] Stream ended cleanly: {exc}")
    finally:
        streamer.stop()
