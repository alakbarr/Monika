# ==============================================================================
# File: core/streaming/live_event_hub.py
# Description: Shared Live WebSocket Event Hub & Monotonic Replay Ring Buffer
# ==============================================================================

"""Framework-neutral live event hub shared by Dashboard, Telegram, and Application services."""

from __future__ import annotations

import asyncio
from collections import deque
from datetime import datetime, timezone
import logging
from typing import Any, Dict, List

from monika.core.serialization import fast_json

logger = logging.getLogger("TradingAgent.Core.LiveEventHub")

_active_websockets: set[Any] = set()
_client_queues: Dict[Any, asyncio.Queue[str]] = {}


class StreamSequenceManager:
    """Manages monotonic sequence counter and ring buffer for live websocket stream events."""

    _seq: int = 0
    _buffer: deque[dict[str, Any]] = deque(maxlen=500)

    @classmethod
    def get_seq(cls) -> int:
        return cls._seq

    @classmethod
    def next_seq(cls) -> int:
        cls._seq += 1
        return cls._seq

    @classmethod
    def record_event(cls, message: dict[str, Any]) -> dict[str, Any]:
        seq = cls.next_seq()
        message["seq"] = seq
        message["as_of_seq"] = seq
        cls._buffer.append(dict(message))
        return message

    @classmethod
    def get_events_since(cls, since_seq: int) -> List[dict[str, Any]]:
        return [ev for ev in list(cls._buffer) if int(ev.get("seq", 0)) > since_seq]

    @classmethod
    def reset(cls) -> None:
        cls._seq = 0
        cls._buffer.clear()


def get_current_stream_seq() -> int:
    """Return latest monotonic WebSocket event sequence number."""
    return StreamSequenceManager.get_seq()


def get_buffered_events_since(since_seq: int) -> List[dict[str, Any]]:
    """Retrieve buffered events strictly newer than since_seq for reconnect replay."""
    return StreamSequenceManager.get_events_since(since_seq)


def record_stream_event(message: dict[str, Any]) -> dict[str, Any]:
    """Stamp message with monotonic seq and as_of_seq and append to ring buffer."""
    return StreamSequenceManager.record_event(message)


async def broadcast_live_event(event_type: str, payload: dict[str, Any]) -> None:
    """Broadcast an event to all connected dashboard live-feed WebSockets non-blockingly."""
    if not _active_websockets and not _client_queues and event_type == "tick":
        return

    message = {
        "type": event_type,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "payload": payload,
    }
    record_stream_event(message)

    if not _active_websockets and not _client_queues:
        return

    encoded = fast_json.dumps(message)
    dead: list[Any] = []
    for ws, q in list(_client_queues.items()):
        try:
            q.put_nowait(encoded)
        except asyncio.QueueFull:
            logger.warning("[LiveEventHub] Client queue full, marking dead")
            dead.append(ws)
        except Exception:
            dead.append(ws)

    async def _send_direct(ws: Any) -> Any:
        try:
            async with asyncio.timeout(2.0):
                if callable(getattr(type(ws), "send_text", None)) or not hasattr(ws, "send_json"):
                    await ws.send_text(encoded)
                else:
                    await ws.send_json(message)
            return None
        except Exception:
            return ws

    direct_clients = [ws for ws in list(_active_websockets) if ws not in _client_queues]
    if direct_clients:
        results = await asyncio.gather(*(_send_direct(ws) for ws in direct_clients))
        dead.extend(ws for ws in results if ws is not None)

    for ws in dead:
        _active_websockets.discard(ws)
        _client_queues.pop(ws, None)
        try:
            await ws.close()
        except Exception as exc:
            logging.getLogger(__name__).debug("WebSocket client close on unregister skipped: %s", exc)
