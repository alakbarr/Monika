"""Coalesced asynchronous DB token-usage flush worker runtime."""

import asyncio
import logging
import threading
from typing import Any, Optional

logger = logging.getLogger("TradingAgent.LLMClient")


class TokenFlushWorkerRuntime:
    """Manages per-event-loop background token usage queues and flush tasks."""

    _guard = threading.Lock()
    _queues: dict[asyncio.AbstractEventLoop, asyncio.Queue[Any]] = {}
    _flush_tasks: dict[asyncio.AbstractEventLoop, asyncio.Task[Any]] = {}
    _queue: Optional[asyncio.Queue[Any]] = None
    _flush_task: Optional[asyncio.Task[Any]] = None

    @classmethod
    def _prune_closed_locked(cls) -> None:
        for lp in [k for k in cls._queues if k.is_closed()]:
            cls._queues.pop(lp, None)
        for lp in [k for k in cls._flush_tasks if k.is_closed()]:
            cls._flush_tasks.pop(lp, None)

    @classmethod
    def get_queue(cls) -> asyncio.Queue[Any]:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            if cls._queue is None:
                cls._queue = asyncio.Queue(maxsize=5000)
            return cls._queue

        with cls._guard:
            cls._prune_closed_locked()
            q = cls._queues.get(loop)
            if q is None:
                q = asyncio.Queue(maxsize=5000)
                cls._queues[loop] = q
            task = cls._flush_tasks.get(loop)
            if task is None or task.done():
                task = loop.create_task(_flush_token_usage_worker(q))
                cls._flush_tasks[loop] = task
            cls._queue = q
            cls._flush_task = task
            return q

    @classmethod
    async def flush_and_stop(cls, timeout: float = 5.0) -> int:
        """Drain queued token logs for the active loop and cleanly stop the worker."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            cls.reset()
            return 0

        task = cls._flush_tasks.pop(loop, None)
        if task is not None and not task.done():
            task.cancel()
            try:
                async with asyncio.timeout(timeout):
                    await task
            except asyncio.CancelledError:
                current = asyncio.current_task()
                if current is not None and current.cancelling() > 0:
                    raise
                logger.debug("[TokenFlushWorker] Flush worker task cancelled during shutdown.")
            except TimeoutError as exc:
                logger.debug(f"[TokenFlushWorker] Timed out waiting for flush worker stop: {exc}")

        q = cls._queues.pop(loop, None)
        if cls._queue is q:
            cls._queue = None
        if cls._flush_task is task:
            cls._flush_task = None
        if q is None:
            return 0
        return await _drain_queue_to_db(q)

    @classmethod
    def reset(cls) -> None:
        for task in list(cls._flush_tasks.values()):
            if not task.done():
                task.cancel()
        cls._flush_tasks.clear()
        cls._queues.clear()
        if cls._flush_task and not cls._flush_task.done():
            cls._flush_task.cancel()
        cls._flush_task = None
        cls._queue = None


def _get_token_usage_queue() -> asyncio.Queue[Any]:
    return TokenFlushWorkerRuntime.get_queue()


async def _drain_queue_to_db(q: asyncio.Queue[Any]) -> int:
    batch: list[Any] = []
    while not q.empty():
        try:
            batch.append(q.get_nowait())
            q.task_done()
        except asyncio.QueueEmpty:
            break
    if not batch:
        return 0
    try:
        from monika.infrastructure.database.db import get_session

        async with get_session() as s:
            s.add_all(batch)
            await s.commit()
    except Exception as exc:
        logger.debug(f"[TokenFlushWorker] Shutdown drain non-fatal error: {exc}")
    return len(batch)


async def _flush_token_usage_worker(q: Optional[asyncio.Queue[Any]] = None) -> None:
    """Background worker coalescing token usage records and flushing every 5s or 20 items."""
    target_q = q or _get_token_usage_queue()
    try:
        while True:
            try:
                batch = []
                try:
                    item = await asyncio.wait_for(target_q.get(), timeout=5.0)
                    batch.append(item)
                    target_q.task_done()
                except asyncio.TimeoutError:
                    continue

                while len(batch) < 20 and not target_q.empty():
                    try:
                        item = target_q.get_nowait()
                        batch.append(item)
                        target_q.task_done()
                    except asyncio.QueueEmpty:
                        break

                from monika.infrastructure.database.db import get_session

                async with get_session() as s:
                    s.add_all(batch)
                    await s.commit()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.debug(f"[TokenFlushWorker] Coalesced write non-fatal error: {e}")
                await asyncio.sleep(1.0)
    finally:
        if not target_q.empty():
            await _drain_queue_to_db(target_q)


__all__ = [
    "TokenFlushWorkerRuntime",
    "_drain_queue_to_db",
    "_flush_token_usage_worker",
    "_get_token_usage_queue",
]
