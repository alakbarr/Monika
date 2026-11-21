# ==============================================================================
# File: core/streaming/message_debouncer.py
# Description: Burst Message Debouncer with 0ms Slash-Command Bypass
# ==============================================================================

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Dict, Generic, List, TypeVar

T = TypeVar("T")

DEFAULT_DEBOUNCE_WINDOW_S = 0.4
DEFAULT_MAX_BATCH_CHARS = 8000


class MessageDebouncer(Generic[T]):
    """
    Coalesces consecutive rapid text bubbles for the same key into one batch turn.
    Any slash command (e.g. /kill, /status, /help) bypasses debouncing immediately (0ms).
    """

    def __init__(
        self,
        window_s: float = DEFAULT_DEBOUNCE_WINDOW_S,
        max_batch_chars: int = DEFAULT_MAX_BATCH_CHARS,
    ) -> None:
        self.window_s = max(0.0, float(window_s))
        self.max_batch_chars = max(256, int(max_batch_chars))
        self._buffers: Dict[str, List[str]] = {}
        self._futures: Dict[str, List[asyncio.Future[T]]] = {}
        self._tasks: Dict[str, asyncio.Task[None]] = {}
        self._background_tasks: set[asyncio.Task[None]] = set()

    async def submit(
        self,
        key: str,
        message: str,
        handler: Callable[[str], Awaitable[T]],
    ) -> T:
        """Submit incoming text for coalescing; slash commands execute immediately."""
        stripped = (message or "").strip()
        if stripped.startswith("/") or self.window_s <= 0.0:
            return await handler(stripped)

        loop = asyncio.get_running_loop()
        future: asyncio.Future[T] = loop.create_future()
        self._buffers.setdefault(key, []).append(stripped)
        self._futures.setdefault(key, []).append(future)

        prev_task = self._tasks.get(key)
        if prev_task is not None and not prev_task.done():
            prev_task.cancel()

        async def _flush() -> None:
            try:
                total_len = sum(len(m) for m in self._buffers.get(key, []))
                if total_len < self.max_batch_chars:
                    await asyncio.sleep(self.window_s)
            except asyncio.CancelledError:
                return

            msgs = self._buffers.pop(key, [])
            futs = self._futures.pop(key, [])
            self._tasks.pop(key, None)
            combined = "\n".join(msgs)[: self.max_batch_chars]
            try:
                result = await handler(combined)
            except BaseException as exc:
                for fut in futs:
                    if not fut.done():
                        fut.set_exception(exc)
                return
            for fut in futs:
                if not fut.done():
                    fut.set_result(result)

        task = asyncio.create_task(_flush())
        self._tasks[key] = task
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        return await future

    async def shutdown(self) -> None:
        """Cancel all pending debounce timers and futures cleanly."""
        pending_tasks = list(self._tasks.values())
        for task in pending_tasks:
            if not task.done():
                task.cancel()
        if pending_tasks:
            await asyncio.gather(*pending_tasks, return_exceptions=True)
        self._tasks.clear()
        self._buffers.clear()
        for futs in self._futures.values():
            for fut in futs:
                if not fut.done():
                    fut.cancel()
        self._futures.clear()


__all__ = [
    "DEFAULT_DEBOUNCE_WINDOW_S",
    "DEFAULT_MAX_BATCH_CHARS",
    "MessageDebouncer",
]
