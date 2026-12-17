# ==============================================================================
# File: core/streaming/streaming_lease.py
# ==============================================================================

"""
Single-Writer Stream Lease & Output Serialization Coordinator.
Institutional-grade streaming telemetry and outbox protection.

Prevents split-brain terminal or outbox corruption when concurrent asynchronous
coroutines (e.g. GraphCycleScheduler, NewsWatcher, PositionGuardian, interactive CLI/bot)
attempt to write streaming token deltas to the same surface (Telegram chat, PTY, WebSocket).
Enforces exclusive leaseholder rights with per-event-loop locks, monotonic deadlines,
and lease-ID ownership verification on renewal and release.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
import logging
import time
from typing import Any
import uuid
import weakref

logger = logging.getLogger(__name__)


class LeaseAcquisitionTimeoutError(TimeoutError):
    """Raised when acquiring a stream writer lease exceeds timeout."""


class LeaseExpiredOrInvalidError(RuntimeError):
    """Raised when an operation is attempted on an invalid, evicted, or released lease."""


@dataclass
class LeaseRecord:
    lease_id: str
    surface_id: str
    owner: str
    acquired_at: float
    expires_at: float


class StreamWriterLeaseCoordinator:
    """
    Coordinates exclusive stream write locks across output surfaces safely
    across multiple event loops using monotonic clocks and lease-ID ownership checks.
    """

    def __init__(self, default_duration_sec: float = 30.0):
        self.default_duration_sec = default_duration_sec
        self._active_leases: dict[str, LeaseRecord] = {}
        self._loop_master_locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
            weakref.WeakKeyDictionary()
        )
        self._loop_surface_locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Lock]] = (
            weakref.WeakKeyDictionary()
        )

    def _get_loop_state(self) -> tuple[asyncio.Lock, dict[str, asyncio.Lock]]:
        loop = asyncio.get_running_loop()
        master_lock = self._loop_master_locks.get(loop)
        if master_lock is None:
            master_lock = asyncio.Lock()
            self._loop_master_locks[loop] = master_lock
        surface_locks = self._loop_surface_locks.get(loop)
        if surface_locks is None:
            surface_locks = {}
            self._loop_surface_locks[loop] = surface_locks
        return master_lock, surface_locks

    async def _get_surface_lock(self, surface_id: str) -> tuple[asyncio.Lock, dict[str, asyncio.Lock], asyncio.Lock]:
        master_lock, surface_locks = self._get_loop_state()
        async with master_lock:
            if surface_id not in surface_locks:
                surface_locks[surface_id] = asyncio.Lock()
            return surface_locks[surface_id], surface_locks, master_lock

    async def _evict_stale_lease_if_needed(self, surface_id: str) -> None:
        master_lock, surface_locks = self._get_loop_state()
        async with master_lock:
            existing = self._active_leases.get(surface_id)
            if existing and time.monotonic() >= existing.expires_at:
                logger.warning(
                    f"[StreamLease] Evicting stale lease {existing.lease_id[:8]} "
                    f"for surface '{surface_id}' (expired at monotonic {existing.expires_at:.1f})."
                )
                self._active_leases.pop(surface_id, None)
                lock = surface_locks.get(surface_id)
                if lock and lock.locked():
                    # Replace stale lock instance so evicted writer's delayed release never unlocks new owner
                    surface_locks[surface_id] = asyncio.Lock()

    def _is_lease_active(self, record: LeaseRecord) -> bool:
        current = self._active_leases.get(record.surface_id)
        return current is not None and current.lease_id == record.lease_id and time.monotonic() < record.expires_at

    @asynccontextmanager
    async def acquire_lease(
        self,
        surface_id: str,
        owner: str = "default_worker",
        timeout_sec: float = 10.0,
        duration_sec: float | None = None,
    ) -> AsyncIterator[StreamWriterLeaseHandle]:
        """Acquires an exclusive single-writer stream lease for a designated surface ID."""
        duration = float(duration_sec if duration_sec is not None else self.default_duration_sec)
        await self._evict_stale_lease_if_needed(surface_id)
        surface_lock, surface_locks, master_lock = await self._get_surface_lock(surface_id)

        try:
            await asyncio.wait_for(surface_lock.acquire(), timeout=timeout_sec)
        except TimeoutError as exc:
            raise LeaseAcquisitionTimeoutError(
                f"Timed out after {timeout_sec:.1f}s waiting for stream lease on surface '{surface_id}'."
            ) from exc

        lease_id = str(uuid.uuid4())
        now = time.monotonic()
        record = LeaseRecord(
            lease_id=lease_id,
            surface_id=surface_id,
            owner=owner,
            acquired_at=now,
            expires_at=now + duration,
        )
        async with master_lock:
            self._active_leases[surface_id] = record

        handle = StreamWriterLeaseHandle(
            coordinator=self,
            record=record,
            surface_lock=surface_lock,
            surface_locks_map=surface_locks,
            duration_sec=duration,
        )

        try:
            logger.debug(f"[StreamLease] Acquired lease {lease_id[:8]} for surface '{surface_id}' by '{owner}'.")
            yield handle
        finally:
            await handle._release_internal()


class StreamWriterLeaseHandle:
    """Handle held by active writer allowing chunk emission and heartbeat refreshes."""

    def __init__(
        self,
        coordinator: StreamWriterLeaseCoordinator,
        record: LeaseRecord,
        surface_lock: asyncio.Lock,
        surface_locks_map: dict[str, asyncio.Lock],
        duration_sec: float,
    ):
        self._coordinator = coordinator
        self._record = record
        self._lock = surface_lock
        self._surface_locks_map = surface_locks_map
        self._duration_sec = duration_sec
        self._is_released = False

    @property
    def is_valid(self) -> bool:
        if self._is_released:
            return False
        return self._coordinator._is_lease_active(self._record)

    def heartbeat(self) -> None:
        """Extends the lease expiration time from monotonic now."""
        if self._is_released or not self._coordinator._is_lease_active(self._record):
            raise LeaseExpiredOrInvalidError("Cannot extend a released or evicted lease.")
        self._record.expires_at = time.monotonic() + self._duration_sec

    async def write(
        self,
        chunk: str,
        writer_fn: Callable[[str], Any] | None = None,
    ) -> None:
        """Dispatches a chunk through writer_fn if lease is valid and active."""
        if not self.is_valid:
            raise LeaseExpiredOrInvalidError(
                f"Stream lease {self._record.lease_id[:8]} for surface '{self._record.surface_id}' has expired."
            )
        self.heartbeat()

        if writer_fn:
            res = writer_fn(chunk)
            if asyncio.iscoroutine(res):
                await res

    async def _release_internal(self) -> None:
        if self._is_released:
            return
        self._is_released = True
        current = self._coordinator._active_leases.get(self._record.surface_id)
        if current is not None and current.lease_id == self._record.lease_id:
            self._coordinator._active_leases.pop(self._record.surface_id, None)
        # Only release if this lock instance is still the registered surface lock
        if self._surface_locks_map.get(self._record.surface_id) is self._lock and self._lock.locked():
            self._lock.release()
        logger.debug(
            f"[StreamLease] Released lease {self._record.lease_id[:8]} on surface '{self._record.surface_id}'."
        )


# Global singleton coordinator
_GLOBAL_LEASE_COORDINATOR = StreamWriterLeaseCoordinator()


def get_stream_lease_coordinator() -> StreamWriterLeaseCoordinator:
    """Returns the process-wide StreamWriterLeaseCoordinator singleton."""
    return _GLOBAL_LEASE_COORDINATOR


@asynccontextmanager
async def keepalive_stream_lease(
    handle: StreamWriterLeaseHandle | None,
    *,
    interval_sec: float = 20.0,
) -> AsyncIterator[None]:
    """Periodically refresh a stream writer lease while a long multi-tool turn executes."""
    if handle is None or not isinstance(getattr(handle, "is_valid", None), bool):
        yield
        return

    step = max(0.05, float(interval_sec))

    async def _pulse() -> None:
        while handle.is_valid:
            await asyncio.sleep(step)
            if handle.is_valid:
                handle.heartbeat()

    task = asyncio.create_task(_pulse())
    try:
        yield
    finally:
        if not task.done():
            task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            logger.debug("Stream lease keepalive pulse cancelled cleanly.")
