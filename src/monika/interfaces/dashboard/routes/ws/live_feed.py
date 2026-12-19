"""
Live Feed WebSocket Endpoint (/ws/live-feed).
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect

from monika.core.primitives.async_tasks import cancel_and_await_task
from monika.core.security.http_auth import (
    get_ws_ticket_manager,
    resolve_client_locality,
)
from monika.core.serialization import fast_json
from monika.interfaces.dashboard.routes.common import (
    _active_websockets,
    _client_queues,
    get_buffered_events_since,
    get_current_stream_seq,
)
from monika.interfaces.dashboard.routes.ws.common import (
    MAX_ACTIVE_WEBSOCKETS,
    close_ws_safely,
    is_origin_allowed,
    register_device_ws,
    resolve_ws_pre_accept_auth,
    router,
    unregister_device_ws,
    verify_ws_owner_credential,
)

logger = logging.getLogger("TradingAgent.DashboardAPI.WebSocket.LiveFeed")


@router.websocket("/ws/live-feed")
async def websocket_live_feed(websocket: WebSocket) -> None:
    """Real-time WebSocket stream for ticks, positions, and activity logs."""
    direct_host = websocket.client.host if websocket.client else "127.0.0.1"
    client_host, is_localhost = resolve_client_locality(direct_host, websocket.headers)

    if not is_origin_allowed(websocket, is_localhost):
        logger.warning(f"[Dashboard WS] Disallowed Origin '{websocket.headers.get('origin')}' from {client_host}")
        await close_ws_safely(websocket, code=1008, reason="Forbidden: Origin not allowed")
        return

    if websocket.query_params.get("token") or websocket.query_params.get("api_key"):
        logger.warning(f"[Dashboard WS] Rejected query parameter auth (?token=/api_key=) from {client_host}")
        await close_ws_safely(
            websocket,
            code=1008,
            reason="Forbidden: Query parameter API keys are disabled; use ?ticket= or headers",
        )
        return

    ticket_mgr = get_ws_ticket_manager()
    should_abort, _principal_uid, device_id, authenticated = await resolve_ws_pre_accept_auth(
        websocket,
        client_host=client_host,
        is_localhost=is_localhost,
        ws_logger=logger,
        log_prefix="[Dashboard WS]",
    )
    if should_abort:
        return

    from monika.interfaces.dashboard.routes.ws.common import (
        promote_ws_reservation,
        release_ws_reservation,
        try_reserve_ws_slot,
    )

    if not try_reserve_ws_slot(websocket, _active_websockets, limit=MAX_ACTIVE_WEBSOCKETS):
        logger.warning(f"[Dashboard WS] Max concurrent WebSocket limit ({MAX_ACTIVE_WEBSOCKETS}) reached")
        await close_ws_safely(websocket, code=1013, reason="Server busy: WebSocket connection limit reached")
        return

    promoted = False
    try:
        await websocket.accept()

        if not authenticated:
            try:
                raw_auth = await asyncio.wait_for(websocket.receive_text(), timeout=10.0)
                auth_msg = fast_json.loads(raw_auth)
                if auth_msg.get("type") == "authenticate":
                    if auth_msg.get("ticket"):
                        ticket_payload = ticket_mgr.validate_and_consume(auth_msg["ticket"])
                        if ticket_payload:
                            device_id = ticket_payload.device_id
                            authenticated = True
                        else:
                            await websocket.close(code=1008, reason="Unauthorized: Expired or invalid ticket")
                            return
                    else:
                        token = auth_msg.get("token") or auth_msg.get("api_key") or ""
                        auth_res = await verify_ws_owner_credential(str(token), is_localhost=is_localhost)
                        if not auth_res.authenticated:
                            raise PermissionError("Invalid or missing API key")
                        device_id = auth_res.device_id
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
                except Exception as exc:
                    logger.debug("[Dashboard WS] Failed closing unauthenticated live_feed socket: %s", exc)
                return

        queue: asyncio.Queue[Any] = asyncio.Queue(maxsize=1000)
        promote_ws_reservation(websocket, _active_websockets)
        promoted = True
        _client_queues[websocket] = queue
        register_device_ws(device_id, websocket)
    finally:
        if not promoted:
            release_ws_reservation(websocket)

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
        except Exception as exc:
            logger.debug("[LiveFeed] Sender queue worker stopped: %s", exc)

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
            except (ValueError, TypeError) as exc:
                logger.debug("[LiveFeed] Ignoring invalid since_seq %r: %s", since_raw, exc)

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
        except Exception as exc:
            logger.debug("[LiveFeed] Skipping initial snapshot state enqueue: %s", exc)

        while True:
            data = await websocket.receive_text()
            if data == "ping":
                await queue.put("pong")
            elif data:
                try:
                    msg = fast_json.loads(data)
                    if msg.get("type") == "authenticate":
                        await queue.put({"type": "authenticated", "authenticated": True})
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
                        text = msg.get("message") or (
                            msg.get("payload", {}).get("message") if isinstance(msg.get("payload"), dict) else None
                        )
                        symbol = msg.get("symbol") or "ALL"
                        if text:
                            from monika.domain.risk.approval_hub import ApprovalHub

                            steer_res = await ApprovalHub.get_instance().steer(symbol, str(text), operator="ws:owner")
                            await queue.put({"type": "steer_acknowledged", **steer_res})
                    elif msg.get("type") in ("approve", "approval_approve"):
                        req_id = msg.get("request_id") or msg.get("action_id")
                        from monika.domain.risk.approval_hub import ApprovalHub

                        ok, res_str = await ApprovalHub.get_instance().approve(str(req_id), operator="ws:owner")
                        await queue.put(
                            {"type": "approval_result", "request_id": req_id, "success": ok, "message": res_str}
                        )
                    elif msg.get("type") in ("reject", "approval_reject"):
                        req_id = msg.get("request_id") or msg.get("action_id")
                        reason = msg.get("reason", "")
                        from monika.domain.risk.approval_hub import ApprovalHub

                        ok, res_str = await ApprovalHub.get_instance().reject(
                            str(req_id), operator="ws:owner", reason=reason
                        )
                        await queue.put(
                            {"type": "approval_result", "request_id": req_id, "success": ok, "message": res_str}
                        )
                except Exception as exc:
                    logger.debug("[LiveFeed] Failed sending message to websocket: %s", exc)
    except WebSocketDisconnect:
        logger.debug("[LiveFeed] Client disconnected cleanly.")
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.debug("[LiveFeed] Connection loop ended: %s", exc)
    finally:
        unregister_device_ws(websocket, device_id)
        _active_websockets.discard(websocket)
        _client_queues.pop(websocket, None)
        try:
            queue.put_nowait(None)
        except Exception as exc:
            logger.debug("[LiveFeed] Failed enqueueing shutdown sentinel: %s", exc)
        await cancel_and_await_task(sender_task, name="live_feed.sender", logger=logger)
