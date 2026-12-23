# ==============================================================================
# File: core/primitives/async_locks.py
# ==============================================================================

"""Loop-safe asyncio synchronization primitives (stdlib-only, zero GC leaks).

Python 3.14 ``WeakKeyDictionary[AbstractEventLoop, asyncio.Lock/Semaphore/Queue]``
retains strong cycles via ``primitive._loop -> loop`` when contended, pinning closed
event loops in memory permanently. ``LoopBoundAsyncResource`` avoids this by
storing primitives in a plain ``dict`` guarded by ``threading.Lock`` and lazily
pruning closed loops on cache misses (O(1) hot path).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Hashable
import threading
from typing import Generic, Literal, Optional, TypeVar

T = TypeVar("T")


class ReentrantAsyncLock(asyncio.Lock):
    """Task-reentrant ``asyncio.Lock`` allowing repeated acquisition by the same task."""

    def __init__(self) -> None:
        super().__init__()
        self._owner: Optional[asyncio.Task[object]] = None
        self._count: int = 0

    async def acquire(self) -> Literal[True]:
        current = asyncio.current_task()
        if current is not None and self._owner is current:
            self._count += 1
            return True
        await super().acquire()
        self._owner = current
        self._count = 1
        return True

    def release(self) -> None:
        current = asyncio.current_task()
        if self._owner is not current:
            raise RuntimeError("Cannot release an un-acquired lock or lock owned by another task")
        self._count -= 1
        if self._count == 0:
            self._owner = None
            super().release()

    def locked(self) -> bool:
        return super().locked()


class LoopBoundAsyncResource(Generic[T]):
    """Thread-safe, loop-bound asyncio primitive registry with lazy closed-loop pruning."""

    def __init__(self, factory: Callable[[], T]) -> None:
        self._factory = factory
        self._guard = threading.Lock()
        self._by_loop: dict[asyncio.AbstractEventLoop, T] = {}
        self._fallback: Optional[T] = None

    def get(self) -> T:
        """Return the primitive bound to the running event loop (or fallback if no loop runs)."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            with self._guard:
                if self._fallback is None:
                    self._fallback = self._factory()
                return self._fallback

        existing = self._by_loop.get(loop)
        if existing is not None:
            return existing

        with self._guard:
            closed = [lp for lp in self._by_loop if lp.is_closed()]
            for lp in closed:
                self._by_loop.pop(lp, None)
            existing = self._by_loop.get(loop)
            if existing is None:
                existing = self._factory()
                self._by_loop[loop] = existing
            return existing

    def prune_closed(self) -> int:
        """Remove entries bound to closed event loops and return how many were pruned."""
        with self._guard:
            closed = [lp for lp in self._by_loop if lp.is_closed()]
            for lp in closed:
                self._by_loop.pop(lp, None)
            return len(closed)

    def clear_unlocked(self, is_locked: Callable[[T], bool]) -> int:
        """Remove entries that are either on closed loops or currently unlocked."""
        with self._guard:
            removed = 0
            for lp, res in list(self._by_loop.items()):
                if lp.is_closed() or not is_locked(res):
                    self._by_loop.pop(lp, None)
                    removed += 1
            if self._fallback is not None and not is_locked(self._fallback):
                self._fallback = None
                removed += 1
            return removed

    def active_entries(self) -> list[T]:
        """Return snapshot list of currently registered loop-bound resources."""
        with self._guard:
            return list(self._by_loop.values())


class LoopBoundAsyncLock:
    """Async context manager proxy providing a distinct lock per running event loop."""

    def __init__(self, lock_factory: Callable[[], asyncio.Lock] = asyncio.Lock) -> None:
        self._registry: LoopBoundAsyncResource[asyncio.Lock] = LoopBoundAsyncResource(lock_factory)

    def get(self) -> asyncio.Lock:
        """Return the ``asyncio.Lock`` bound to the current running event loop."""
        return self._registry.get()

    async def acquire(self) -> Literal[True]:
        return await self.get().acquire()

    def release(self) -> None:
        self.get().release()

    def locked(self) -> bool:
        return self.get().locked()

    async def __aenter__(self) -> asyncio.Lock:
        lk = self.get()
        await lk.acquire()
        return lk

    async def __aexit__(self, exc_type: object, exc_val: object, exc_tb: object) -> None:
        self.get().release()

    def prune_closed(self) -> int:
        """Prune locks belonging to closed event loops."""
        return self._registry.prune_closed()

    def clear_unlocked(self) -> int:
        """Drop unlocked and closed-loop lock entries without breaking active holders."""
        return self._registry.clear_unlocked(lambda lk: lk.locked())


class LoopBoundAsyncSemaphore:
    """Loop-safe ``asyncio.Semaphore`` registry avoiding Python 3.14 WeakKeyDictionary leaks."""

    def __init__(self, value: int = 1) -> None:
        self._value = int(value)
        self._registry: LoopBoundAsyncResource[asyncio.Semaphore] = LoopBoundAsyncResource(
            lambda: asyncio.Semaphore(self._value)
        )

    def get(self) -> asyncio.Semaphore:
        """Return the ``asyncio.Semaphore`` bound to the current running event loop."""
        return self._registry.get()

    def prune_closed(self) -> int:
        return self._registry.prune_closed()


class LoopBoundAsyncQueue(Generic[T]):
    """Loop-safe ``asyncio.Queue`` registry avoiding Python 3.14 WeakKeyDictionary leaks."""

    def __init__(self, maxsize: int = 0) -> None:
        self._maxsize = int(maxsize)
        self._registry: LoopBoundAsyncResource[asyncio.Queue[T]] = LoopBoundAsyncResource(
            lambda: asyncio.Queue(maxsize=self._maxsize)
        )

    def get(self) -> asyncio.Queue[T]:
        """Return the ``asyncio.Queue`` bound to the current running event loop."""
        return self._registry.get()

    async def join(self) -> None:
        """Wait until all items in the current loop's queue have been processed."""
        await self.get().join()

    def prune_closed(self) -> int:
        return self._registry.prune_closed()


class LoopBoundKeyedLocks:
    """Bounded per-key lock registry isolated by event loop with lazy closed-loop pruning."""

    def __init__(
        self,
        *,
        lock_factory: Callable[[], asyncio.Lock] = asyncio.Lock,
        max_keys: int = 512,
    ) -> None:
        self._lock_factory = lock_factory
        self._max_keys = max(16, int(max_keys))
        self._guard = threading.Lock()
        self._by_loop: dict[asyncio.AbstractEventLoop, dict[Hashable, asyncio.Lock]] = {}

    def _prune_closed_unlocked(self) -> int:
        closed = [lp for lp in self._by_loop if lp.is_closed()]
        for lp in closed:
            self._by_loop.pop(lp, None)
        return len(closed)

    def get(self, key: Hashable) -> asyncio.Lock:
        """Return (creating if absent) the lock for ``key`` on the running event loop."""
        loop = asyncio.get_running_loop()
        with self._guard:
            if loop not in self._by_loop:
                self._prune_closed_unlocked()
                self._by_loop[loop] = {}
            bucket = self._by_loop[loop]
            existing = bucket.get(key)
            if existing is not None:
                return existing
            if len(bucket) >= self._max_keys:
                unlocked = [k for k, lk in bucket.items() if not lk.locked()]
                for uk in unlocked[: max(1, len(unlocked) // 2)]:
                    bucket.pop(uk, None)
            lk = self._lock_factory()
            bucket[key] = lk
            return lk

    def prune_closed(self) -> int:
        """Remove all keyed lock buckets belonging to closed event loops."""
        with self._guard:
            return self._prune_closed_unlocked()

    def clear_unlocked(self) -> int:
        """Drop all unlocked keys and closed-loop buckets while preserving active holders."""
        with self._guard:
            removed = self._prune_closed_unlocked()
            for lp, bucket in list(self._by_loop.items()):
                for k, lk in list(bucket.items()):
                    if not lk.locked():
                        bucket.pop(k, None)
                        removed += 1
                if not bucket:
                    self._by_loop.pop(lp, None)
            return removed

    def is_locked(self, key: Hashable) -> bool:
        """Return True if ``key`` currently has a locked entry on any live event loop."""
        with self._guard:
            for lp, bucket in self._by_loop.items():
                if lp.is_closed():
                    continue
                lk = bucket.get(key)
                if lk is not None and lk.locked():
                    return True
            return False


_SHARED_TICKET_LOCKS = LoopBoundKeyedLocks(lock_factory=ReentrantAsyncLock, max_keys=512)


def get_shared_ticket_lock(ticket: int, *, is_paper: bool = False) -> asyncio.Lock:
    """Return the process-wide loop-bound reentrant lock namespaced by ``(is_paper, ticket)``."""
    return _SHARED_TICKET_LOCKS.get((bool(is_paper), int(ticket)))


__all__ = [
    "LoopBoundAsyncLock",
    "LoopBoundAsyncQueue",
    "LoopBoundAsyncResource",
    "LoopBoundAsyncSemaphore",
    "LoopBoundKeyedLocks",
    "ReentrantAsyncLock",
    "get_shared_ticket_lock",
]
