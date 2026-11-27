"""
Live Feed WebSocket Endpoint (/ws/live-feed).
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
from typing import Any, Optional

from fastapi import WebSocket, WebSocketDisconnect

from monika.core.security.http_auth import (
    LOCAL_SESSION_COOKIE_NAME,
    get_ws_ticket_manager,
    resolve_client_locality,
)
from monika.core.serialization import fast_json
from monika.interfaces.dashboard.rbac import ROLE_HIERARCHY, Role, resolve_role
from monika.interfaces.dashboard.routes.common import (
    _active_websockets,
    _client_queues,
    get_buffered_events_since,
    get_current_stream_seq,
)
from monika.interfaces.dashboard.routes.ws.common import (
    MAX_ACTIVE_WEBSOCKETS,
    is_origin_allowed,
    router,
)

logger = logging.getLogger("TradingAgent.DashboardAPI.WebSocket.LiveFeed")


@router.websocket("/ws/live-feed")
async def websocket_live_feed(websocket: WebSocket) -> None:
    """Real-time WebSocket stream for ticks, positions, and activity logs."""
    direct_host = websocket.client.host if websocket.client else "127.0.0.1"
    client_host, is_localhost = resolve_client_locality(direct_host, websocket.headers)

    if not is_origin_allowed(websocket, is_localhost):
        logger.warning(f"[Dashboard WS] Disallowed Origin '{websocket.headers.get('origin')}' from {client_host}")
        try:
            await websocket.close(code=1008, reason="Forbidden: Origin not allowed")
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")
        return

    if websocket.query_params.get("token") or websocket.query_params.get("api_key"):
        logger.warning(f"[Dashboard WS] Rejected query parameter auth (?token=/api_key=) from {client_host}")
        try:
            await websocket.close(
                code=1008,
                reason="Forbidden: Query parameter API keys are disabled; use ?ticket= or headers",
            )
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")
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
            if client_key:
                logger.warning(f"[Dashboard WS] Unauthorized connection attempt from {client_host}")
                try:
                    await websocket.close(code=1008, reason="Unauthorized: Invalid API key")
                except Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")
                return
            authenticated = False

    if len(_active_websockets) >= MAX_ACTIVE_WEBSOCKETS:
        logger.warning(f"[Dashboard WS] Max concurrent WebSocket limit ({MAX_ACTIVE_WEBSOCKETS}) reached")
        try:
            await websocket.close(code=1013, reason="Server busy: WebSocket connection limit reached")
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")
        return

    await websocket.accept()

    if not authenticated:
        try:
            raw_auth = await asyncio.wait_for(websocket.receive_text(), timeout=10.0)
            auth_msg = fast_json.loads(raw_auth)
            if auth_msg.get("type") == "authenticate":
                if auth_msg.get("ticket"):
                    ticket_payload = ticket_mgr.validate_and_consume(auth_msg["ticket"])
                    if ticket_payload:
                        role = (
                            Role(ticket_payload.role) if ticket_payload.role in [r.value for r in Role] else Role.VIEWER
                        )
                        authenticated = True
                    else:
                        await websocket.close(code=1008, reason="Unauthorized: Expired or invalid ticket")
                        return
                else:
                    token = auth_msg.get("token") or auth_msg.get("api_key") or ""
                    role = resolve_role(str(token), is_localhost=is_localhost)
                    authenticated = True
            else:
                await websocket.close(code=1008, reason="Unauthorized: Expected authenticate message")
                return
        except WebSocketDisconnect:
            return
        except (asyncio.TimeoutError, fast_json.JSONDecodeError, PermissionError) as auth_err:
            err_detail = (
                str(auth_err)
                if str(auth_err)
                else f"{type(auth_err).__name__} (timed out waiting for authenticate message)"
            )
            logger.warning(f"[Dashboard WS] Handshake auth failed from {client_host}: {err_detail}")
            try:
                await websocket.close(code=1008, reason="Unauthorized: Authentication handshake failed")
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")
            return

    queue: asyncio.Queue[Any] = asyncio.Queue(maxsize=1000)
    _active_websockets.add(websocket)
    _client_queues[websocket] = queue

    async def _send_worker() -> None:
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
        except asyncio.CancelledError:
            raise
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")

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

        since_raw = websocket.query_params.get("since_seq") or websocket.query_params.get("last_seq")
        if since_raw:
            try:
                since_seq = int(since_raw)
                for ev in get_buffered_events_since(since_seq):
                    await queue.put(ev)
            except ValueError, TypeError:
                logging.getLogger("monika.suppressed").debug("suppressed")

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
            logging.getLogger("monika.suppressed").debug("suppressed")

        while True:
            data = await websocket.receive_text()
            if data == "ping":
                await queue.put("pong")
            elif data:
                try:
                    msg = fast_json.loads(data)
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

                            steer_res = await ApprovalHub.get_instance().steer(
                                symbol, str(text), operator=f"ws:{role.value if role else 'client'}"
                            )
                            await queue.put({"type": "steer_acknowledged", **steer_res})
                    elif msg.get("type") in ("approve", "approval_approve"):
                        if not role or ROLE_HIERARCHY.get(role, -1) < ROLE_HIERARCHY.get(Role.OPERATOR, 1):
                            await queue.put({"type": "error", "message": "Forbidden: Requires OPERATOR role or above"})
                            continue
                        req_id = msg.get("request_id") or msg.get("action_id")
                        from monika.domain.risk.approval_hub import ApprovalHub

                        ok, res_str = await ApprovalHub.get_instance().approve(
                            str(req_id), operator=f"ws:{role.value if role else 'client'}"
                        )
                        await queue.put(
                            {"type": "approval_result", "request_id": req_id, "success": ok, "message": res_str}
                        )
                    elif msg.get("type") in ("reject", "approval_reject"):
                        if not role or ROLE_HIERARCHY.get(role, -1) < ROLE_HIERARCHY.get(Role.OPERATOR, 1):
                            await queue.put({"type": "error", "message": "Forbidden: Requires OPERATOR role or above"})
                            continue
                        req_id = msg.get("request_id") or msg.get("action_id")
                        reason = msg.get("reason", "")
                        from monika.domain.risk.approval_hub import ApprovalHub

                        ok, res_str = await ApprovalHub.get_instance().reject(
                            str(req_id), operator=f"ws:{role.value if role else 'client'}", reason=reason
                        )
                        await queue.put(
                            {"type": "approval_result", "request_id": req_id, "success": ok, "message": res_str}
                        )
                except Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")
    except WebSocketDisconnect:
        logging.getLogger("monika.suppressed").debug("suppressed")
    except asyncio.CancelledError:
        raise
    except Exception:
        logging.getLogger("monika.suppressed").debug("suppressed")
    finally:
        _active_websockets.discard(websocket)
        _client_queues.pop(websocket, None)
        try:
            queue.put_nowait(None)
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")
        sender_task.cancel()
        try:
            await sender_task
        except asyncio.CancelledError:
            logging.getLogger("monika.suppressed").debug("suppressed")
