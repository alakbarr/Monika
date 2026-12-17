"""Tracked asyncio background task helpers preserving strong references and surfacing failures."""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
import logging
from typing import Any


def spawn_tracked_task(
    coro: Coroutine[Any, Any, Any],
    *,
    task_set: set[asyncio.Task[Any]],
    name: str,
    logger: logging.Logger,
    loop: asyncio.AbstractEventLoop | None = None,
) -> asyncio.Task[Any]:
    """Schedule ``coro`` with strong-reference tracking, auto-discard, and exception logging."""
    task = loop.create_task(coro, name=name) if loop is not None else asyncio.create_task(coro, name=name)
    task_set.add(task)

    def _on_done(done_task: asyncio.Task[Any]) -> None:
        task_set.discard(done_task)
        if done_task.cancelled():
            return
        exc = done_task.exception()
        if exc is not None:
            logger.warning("Background task %s failed: %s", name, exc, exc_info=exc)

    task.add_done_callback(_on_done)
    return task


async def drain_tracked_tasks(
    task_set: set[asyncio.Task[Any]],
    *,
    timeout: float = 5.0,
) -> None:
    """Await active tracked tasks up to ``timeout``, cancelling stragglers cleanly."""
    pending = [task for task in list(task_set) if not task.done()]
    if not pending:
        return
    done, still_pending = await asyncio.wait(pending, timeout=timeout)
    if still_pending:
        for task in still_pending:
            task.cancel()
        await asyncio.gather(*still_pending, return_exceptions=True)
    task_set.difference_update(done)


async def cancel_and_await_task(
    task: asyncio.Task[Any] | None,
    *,
    name: str,
    logger: logging.Logger,
) -> None:
    """Cancel an optional task and await its exit while propagating outer cancellation."""
    if task is None:
        return
    if task.done():
        if not task.cancelled():
            exc = task.exception()
            if exc is not None:
                logger.debug("Background task %s failed before shutdown: %s", name, exc)
        return
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        current = asyncio.current_task()
        if current is not None and current.cancelling() > 0:
            raise
    except Exception as exc:
        logger.debug("Background task %s shutdown error: %s", name, exc)
