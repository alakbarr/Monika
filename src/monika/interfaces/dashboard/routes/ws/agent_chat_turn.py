"""
Agent Chat WebSocket Turn Execution Helper.
"""

from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timezone
import logging
from typing import Any, Optional
import uuid

from fastapi import WebSocket

from monika.core.streaming.stream_scrubber import StatefulStreamScrubber
from monika.core.streaming.streaming_lease import get_stream_lease_coordinator, keepalive_stream_lease
from monika.interfaces.dashboard.routes.ws.common import TokenCoalescingBuffer

logger = logging.getLogger("TradingAgent.DashboardAPI.WebSocket.AgentChat")


async def run_chat_turn_impl(
    websocket: WebSocket,
    agent: Any,
    session_id: str,
    input_text: str,
    tools_used: list[str],
    *,
    image_bytes: Optional[bytes] = None,
) -> None:
    """Execute one Agent Chat turn under streaming lease and dispatch coalesced frames."""
    try:
        async with get_stream_lease_coordinator().acquire_lease(
            f"ws:{session_id}",
            owner="websocket_agent_chat",
            timeout_sec=10.0,
            duration_sec=120.0,
        ) as stream_lease:
            async with keepalive_stream_lease(stream_lease, interval_sec=15.0):
                coalescer = TokenCoalescingBuffer(websocket, flush_interval=0.033)

                async def _leased_token_cb(chunk: str) -> None:
                    await stream_lease.write(chunk, writer_fn=coalescer.push)

                handle_kwargs: dict[str, Any] = {
                    "session_id": session_id,
                    "token_callback": _leased_token_cb,
                }
                if image_bytes is not None:
                    handle_kwargs["image_bytes"] = image_bytes
                try:
                    reply_text, pending = await agent.handle(input_text, **handle_kwargs)
                except TypeError:
                    try:
                        reply_text, pending = await agent.handle(input_text, token_callback=_leased_token_cb)
                    except TypeError:
                        reply_text, pending = await agent.handle(input_text)

                if "Turn interrupted" in reply_text:
                    return

                if getattr(stream_lease, "is_valid", False):
                    stream_lease.heartbeat()
                if not coalescer.has_streamed:
                    await coalescer.stream_text(reply_text)
                else:
                    await coalescer.flush(final=True)

                if hasattr(agent, "pop_pending_charts"):
                    for chart_buf in agent.pop_pending_charts():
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
                    for filename, file_buf in agent.pop_pending_files():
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

                from monika.application.agent.chat.pending_actions import mark_and_collect_pending_actions

                for item, ttl_sec in await mark_and_collect_pending_actions(agent, pending):
                    await websocket.send_json(
                        {
                            "type": "approval_request",
                            "action": item.to_dict(),
                            "expires_in": ttl_sec,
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
