"""Priority-aging staging and queue drain helpers for MT5ProcessWorker."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging
import time
from typing import Any, Optional

from monika.infrastructure.brokers.mt5.constants import (
    MT5QueueExpiredError,
    PRIORITY_BACKGROUND,
    PRIORITY_CRITICAL,
)


@dataclass(slots=True)
class QueuedMeta:
    """Side-channel lifecycle metadata for an 8-tuple item enqueued into MT5ProcessWorker."""

    enqueued_mono: float
    dispatched_evt: asyncio.Event
    crit_released: bool = False


def release_critical_once(worker: Any, priority: int, fid: int) -> None:
    """Decrement pending critical count at most once per critical item."""
    if priority != PRIORITY_CRITICAL:
        return
    meta = worker._pending_meta.get(fid)
    if meta is not None:
        if meta.crit_released:
            return
        meta.crit_released = True
    worker._pending_critical_count = max(0, worker._pending_critical_count - 1)
    if worker._pending_critical_count == 0 and worker._critical_waiting_event is not None:
        worker._critical_waiting_event.clear()


def drain_queue_into_staged(worker: Any, queue: asyncio.PriorityQueue[Any]) -> None:
    """Move all currently buffered queue items into staging without resolving task_done yet."""
    now_mono = time.monotonic()
    while True:
        try:
            raw_item = queue.get_nowait()
        except asyncio.QueueEmpty:
            break
        fut = raw_item[7]
        meta = worker._pending_meta.get(id(fut))
        enq = meta.enqueued_mono if meta is not None else now_mono
        worker._staged.append((raw_item, enq))


def pick_next_staged(worker: Any, queue: asyncio.PriorityQueue[Any]) -> Optional[tuple[Any, ...]]:
    """Purge cancelled/expired staged items and select next item with anti-starvation aging."""
    now_mono = time.monotonic()
    kept: list[tuple[tuple[Any, ...], float]] = []
    for item, enq in worker._staged:
        priority, _cnt, op, _args, _kwargs, deadline_mono, _idemp, fut = item
        fid = id(fut)
        if fut.cancelled():
            release_critical_once(worker, priority, fid)
            worker._pending_meta.pop(fid, None)
            queue.task_done()
            continue
        if now_mono >= deadline_mono:
            release_critical_once(worker, priority, fid)
            worker._pending_meta.pop(fid, None)
            if not fut.done() and not fut.cancelled():
                fut.set_exception(MT5QueueExpiredError(f"MT5 operation {op} expired in queue before dispatch"))
            queue.task_done()
            continue
        kept.append((item, enq))
    worker._staged = kept
    if not worker._staged:
        return None

    crit_candidates = [(idx, item[0][1]) for idx, item in enumerate(worker._staged) if item[0][0] == PRIORITY_CRITICAL]
    if crit_candidates:
        pick_idx = min(crit_candidates, key=lambda pair: pair[1])[0]
        worker._std_streak = 0
    else:
        bg_candidates = [
            (idx, item[1], item[0][1]) for idx, item in enumerate(worker._staged) if item[0][0] >= PRIORITY_BACKGROUND
        ]
        non_bg_exists = any(item[0][0] < PRIORITY_BACKGROUND for item in worker._staged)
        pick_idx = -1
        if bg_candidates:
            oldest_bg_idx, oldest_bg_enq, _ = min(bg_candidates, key=lambda pair: pair[2])
            if (
                not non_bg_exists
                or (now_mono - oldest_bg_enq) >= worker._bg_aging_seconds
                or worker._std_streak >= worker._max_std_before_bg
            ):
                pick_idx = oldest_bg_idx
                worker._std_streak = 0
        if pick_idx < 0:
            pick_idx = min(
                range(len(worker._staged)),
                key=lambda idx: (worker._staged[idx][0][0], worker._staged[idx][0][1]),
            )
            worker._std_streak += 1

    chosen_item, _ = worker._staged.pop(pick_idx)
    chosen_prio = chosen_item[0]
    chosen_fut = chosen_item[7]
    fid = id(chosen_fut)
    release_critical_once(worker, chosen_prio, fid)
    meta = worker._pending_meta.pop(fid, None)
    if meta is not None:
        meta.dispatched_evt.set()
    return chosen_item


def drain_pending_queues_on_close(worker: Any, queue: Optional[asyncio.PriorityQueue[Any]]) -> None:
    """Reject staged and remaining queued futures safely when closing worker."""
    for staged_item, _ in worker._staged:
        pending_fut = staged_item[7]
        if not pending_fut.done() and not pending_fut.cancelled():
            pending_fut.set_exception(ConnectionError("MT5 disconnected"))
        if queue is not None:
            try:
                queue.task_done()
            except ValueError as exc:
                logging.getLogger(__name__).debug("Staged queue.task_done skipped: %s", exc)
    worker._staged.clear()

    if queue is not None:
        while True:
            try:
                item = queue.get_nowait()
                pending_fut = item[-1]
                if hasattr(pending_fut, "done") and not pending_fut.done() and not pending_fut.cancelled():
                    pending_fut.set_exception(ConnectionError("MT5 disconnected"))
                try:
                    queue.task_done()
                except ValueError as exc:
                    logging.getLogger(__name__).debug("Drain queue.task_done skipped: %s", exc)
            except asyncio.QueueEmpty:
                break

    worker._pending_meta.clear()
    worker._pending_critical_count = 0
    if worker._critical_waiting_event is not None:
        worker._critical_waiting_event.clear()
    worker._std_streak = 0
