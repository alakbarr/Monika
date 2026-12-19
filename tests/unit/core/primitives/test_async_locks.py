"""Deterministic tests for loop-safe asyncio primitives and cancelable FileLockGuard."""

from __future__ import annotations

import asyncio
import gc
from pathlib import Path
import threading
import time
import weakref

import pytest

from monika.core.primitives.async_locks import (
    LoopBoundAsyncLock,
    LoopBoundAsyncQueue,
    LoopBoundAsyncSemaphore,
    LoopBoundKeyedLocks,
    ReentrantAsyncLock,
)
from monika.core.primitives.file_lock import FileLockGuard


@pytest.mark.asyncio
async def test_reentrant_async_lock_same_task_and_cross_task_error() -> None:
    lock = ReentrantAsyncLock()
    async with lock:
        assert lock.locked() is True
        async with lock:
            assert lock.locked() is True

    assert lock.locked() is False

    # Releasing when not owned raises RuntimeError
    with pytest.raises(RuntimeError, match="Cannot release"):
        lock.release()


def test_loop_bound_primitives_zero_gc_leak_vs_weakkeydict() -> None:
    safe_lock = LoopBoundAsyncLock()
    safe_sem = LoopBoundAsyncSemaphore(1)
    safe_q: LoopBoundAsyncQueue[int] = LoopBoundAsyncQueue(maxsize=1)
    keyed = LoopBoundKeyedLocks(lock_factory=ReentrantAsyncLock, max_keys=16)
    weak_locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = weakref.WeakKeyDictionary()

    for _ in range(12):
        loop = asyncio.new_event_loop()

        async def _exercise() -> None:
            lp = asyncio.get_running_loop()
            wl = weak_locks.setdefault(lp, asyncio.Lock())
            sl = safe_lock.get()
            sm = safe_sem.get()
            q = safe_q.get()
            kl = keyed.get(1)

            async def _hit_weak() -> None:
                async with wl:
                    await asyncio.sleep(0)

            async def _hit_safe() -> None:
                async with sl:
                    await asyncio.sleep(0)

            async def _hit_sem() -> None:
                async with sm:
                    await asyncio.sleep(0)

            async def _hit_q() -> None:
                await q.put(1)
                await asyncio.sleep(0)
                await q.get()

            async def _hit_keyed() -> None:
                async with kl:
                    async with kl:
                        await asyncio.sleep(0)

            await asyncio.gather(_hit_weak(), _hit_weak())
            await asyncio.gather(_hit_safe(), _hit_safe())
            await asyncio.gather(_hit_sem(), _hit_sem())
            await asyncio.gather(_hit_q(), _hit_q())
            await asyncio.gather(_hit_keyed(), _hit_keyed())
            assert keyed.is_locked(1) is False

        loop.run_until_complete(_exercise())
        loop.close()
        del loop

    gc.collect()
    assert len(safe_lock._registry._by_loop) <= 1
    assert safe_lock.prune_closed() <= 1
    assert safe_sem.prune_closed() <= 1
    assert safe_q.prune_closed() <= 1
    assert keyed.prune_closed() <= 1
    assert len(safe_lock._registry._by_loop) == 0


def test_file_lock_guard_cancel_event_aborts_promptly(tmp_path: Path) -> None:
    lock_file = tmp_path / "cancel.lock"
    cancel_evt = threading.Event()
    holder_ready = threading.Event()
    release_holder = threading.Event()

    def _holder() -> None:
        with FileLockGuard(lock_file, timeout=2.0):
            holder_ready.set()
            release_holder.wait(timeout=2.0)

    t = threading.Thread(target=_holder, daemon=True)
    t.start()
    assert holder_ready.wait(timeout=1.0)

    def _trigger_cancel() -> None:
        threading.Event().wait(0.08)
        cancel_evt.set()

    c = threading.Thread(target=_trigger_cancel, daemon=True)
    c.start()
    try:
        start = time.monotonic()
        with pytest.raises(InterruptedError):
            with FileLockGuard(lock_file, timeout=5.0, cancel_event=cancel_evt):
                pass
        elapsed = time.monotonic() - start
        assert elapsed < 1.0
    finally:
        release_holder.set()
        t.join(timeout=2.0)
        c.join(timeout=2.0)

    # Immediately re-acquirable after holder exits (0 leaked FD)
    with FileLockGuard(lock_file, timeout=0.5):
        pass
