# ==============================================================================
# File: infrastructure/database/telemetry_sinks.py
# Description: Database-backed TelemetrySink & BatchedTelemetrySink implementations.
# ==============================================================================

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Optional

from monika.core.telemetry.activity_logger import CATEGORIES
from monika.core.telemetry.sinks import TelemetrySink, set_telemetry_sink

logger = logging.getLogger("TradingAgent.TelemetrySinks")

CRITICAL_CATEGORIES = frozenset({"trading", "risk"})


class DbTelemetrySink:
    """Direct synchronous-transaction SQLAlchemy implementation of TelemetrySink."""

    async def persist_activity(
        self,
        category: str,
        description: str,
        related_id: int | None = None,
        actor: str = "system",
        session: Any = None,
    ) -> int | None:
        from monika.infrastructure.database.db import get_write_session
        from monika.infrastructure.database.models import ActivityLog

        cat = category.lower().strip()
        if cat not in CATEGORIES:
            cat = "system"

        if session is not None:
            entry = ActivityLog(
                timestamp=datetime.now(UTC),
                category=cat,
                description=description[:2000],
                related_id=related_id,
                actor=actor,
            )
            session.add(entry)
            await session.flush()
            return entry.id

        for attempt in range(3):
            try:
                async with get_write_session() as new_session:
                    entry = ActivityLog(
                        timestamp=datetime.now(UTC),
                        category=cat,
                        description=description[:2000],
                        related_id=related_id,
                        actor=actor,
                    )
                    new_session.add(entry)
                    await new_session.flush()
                    return entry.id
            except Exception as err:
                if attempt < 2 and ("locked" in str(err).lower() or "busy" in str(err).lower()):
                    await asyncio.sleep(0.05 * (2**attempt))
                    continue
                raise
        return None

    async def persist_activity_bulk(
        self,
        entries: list[dict[str, Any]],
        session: Any = None,
    ) -> int:
        if not entries:
            return 0
        from monika.infrastructure.database.db import get_write_session
        from monika.infrastructure.database.models import ActivityLog

        async def _do_bulk(sess: Any) -> int:
            count = 0
            for item in entries:
                cat = str(item.get("category", "system")).lower().strip()
                if cat not in CATEGORIES:
                    cat = "system"
                sess.add(
                    ActivityLog(
                        timestamp=datetime.now(UTC),
                        category=cat,
                        description=str(item.get("description", ""))[:2000],
                        related_id=item.get("related_id"),
                        actor=str(item.get("actor", "system")),
                    )
                )
                count += 1
            return count

        if session is not None:
            return await _do_bulk(session)

        for attempt in range(3):
            try:
                async with get_write_session() as new_session:
                    return await _do_bulk(new_session)
            except Exception as err:
                if attempt < 2 and ("locked" in str(err).lower() or "busy" in str(err).lower()):
                    await asyncio.sleep(0.05 * (2**attempt))
                    continue
                raise
        return 0

    async def persist_spans(self, spans: list[Any]) -> None:
        if not spans:
            return
        from monika.infrastructure.database.db import get_write_session
        from monika.infrastructure.database.models import TradingEvent

        count = 0
        async with get_write_session() as session:
            for span in spans:
                payload = span.to_dict() if hasattr(span, "to_dict") else dict(span)
                event = TradingEvent(
                    id=str(uuid.uuid4()),
                    event_type="trace.span_evicted",
                    correlation_id=getattr(span, "trace_id", None) or payload.get("trace_id"),
                    causation_id=getattr(span, "parent_span_id", None) or payload.get("parent_span_id"),
                    payload=payload,
                    actor="trace_store",
                    ts_created=datetime.now(UTC),
                )
                session.add(event)
                count += 1
        logger.debug(f"[DbTelemetrySink] Persisted {count} evicted trace spans to DB.")


@dataclass
class _QueuedActivity:
    timestamp: datetime
    category: str
    description: str
    related_id: Optional[int]
    actor: str


class BatchedTelemetrySink(DbTelemetrySink):
    """
    High-performance dual-lane batched telemetry sink implementing TelemetrySink.

    1. Critical lane (risk, trading, explicit session): Writes immediately via DbTelemetrySink.
    2. Routine lane (scraping, system, analysis): Enqueued and flushed in micro-batches.
    """

    def __init__(
        self,
        flush_interval_seconds: float = 2.0,
        max_batch_size: int = 50,
        max_queue_size: int = 1000,
    ) -> None:
        self.flush_interval = flush_interval_seconds
        self.max_batch_size = max_batch_size
        self._queue: asyncio.Queue[_QueuedActivity] = asyncio.Queue(maxsize=max_queue_size)
        self._flusher_task: Optional[asyncio.Task[None]] = None
        self._running = False
        self._lock = asyncio.Lock()

    def start(self) -> None:
        """Start the background batch flusher task."""
        if not self._running:
            try:
                loop = asyncio.get_running_loop()
                if loop and loop.is_running():
                    self._running = True
                    self._flusher_task = asyncio.create_task(self._flusher_loop(), name="BatchedTelemetryFlusher")
            except RuntimeError:
                self._running = False

    async def stop(self) -> None:
        """Gracefully stop and flush all queued telemetry."""
        self._running = False
        if self._flusher_task and not self._flusher_task.done():
            self._flusher_task.cancel()
            try:
                await self._flusher_task
            except asyncio.CancelledError:
                logging.getLogger("monika.suppressed").debug("suppressed")
        await self.flush()

    async def persist_activity(
        self,
        category: str,
        description: str,
        related_id: Optional[int] = None,
        actor: str = "system",
        session: Any = None,
    ) -> Optional[int]:
        """Dual-lane activity persistence."""
        now = datetime.now(UTC)
        cat = category.lower().strip()

        if cat in CRITICAL_CATEGORIES or session is not None:
            return await super().persist_activity(
                category=cat,
                description=description,
                related_id=related_id,
                actor=actor,
                session=session,
            )

        item = _QueuedActivity(
            timestamp=now,
            category=cat,
            description=description[:2000],
            related_id=related_id,
            actor=actor,
        )
        try:
            self._queue.put_nowait(item)
        except asyncio.QueueFull:
            try:
                _ = self._queue.get_nowait()
                self._queue.put_nowait(item)
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")
        return None

    async def flush(self) -> int:
        """Flush queued activities to database in micro-batches capped by max_batch_size."""
        async with self._lock:
            items: list[_QueuedActivity] = []
            while len(items) < self.max_batch_size and not self._queue.empty():
                try:
                    items.append(self._queue.get_nowait())
                except asyncio.QueueEmpty:
                    break

            if not items:
                return 0

            from monika.infrastructure.database.db import get_write_session
            from monika.infrastructure.database.models import ActivityLog

            count = len(items)
            try:
                async with get_write_session() as sess:
                    entries = [
                        ActivityLog(
                            timestamp=item.timestamp,
                            category=item.category,
                            description=item.description,
                            related_id=item.related_id,
                            actor=item.actor,
                        )
                        for item in items
                    ]
                    sess.add_all(entries)
                    await sess.flush()
                logger.debug(f"[BatchedTelemetrySink] Flushed {count} activity log entries")
                return count
            except Exception as e:
                logger.warning(f"[BatchedTelemetrySink] Batch flush failed (re-queueing {count} items): {e}")
                # Drain any newer items so failed batch stays at the head, capped at maxsize (drop-oldest on overflow)
                newer: list[_QueuedActivity] = []
                while not self._queue.empty():
                    try:
                        newer.append(self._queue.get_nowait())
                    except asyncio.QueueEmpty:
                        break
                combined = items + newer
                maxsize = self._queue.maxsize
                if maxsize > 0 and len(combined) > maxsize:
                    combined = combined[-maxsize:]
                for entry in combined:
                    try:
                        self._queue.put_nowait(entry)
                    except asyncio.QueueFull:
                        break
                return 0

    async def _flusher_loop(self) -> None:
        while self._running:
            try:
                await asyncio.sleep(self.flush_interval)
                await self.flush()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.debug(f"[BatchedTelemetrySink] Error in flusher loop: {e}")


_GLOBAL_BATCHED_SINK: Optional[BatchedTelemetrySink] = None


def enable_batched_telemetry(flush_interval_seconds: float = 2.0) -> BatchedTelemetrySink:
    """Enable global batched telemetry sink for high-throughput non-stop operation."""
    global _GLOBAL_BATCHED_SINK
    if _GLOBAL_BATCHED_SINK is None:
        _GLOBAL_BATCHED_SINK = BatchedTelemetrySink(flush_interval_seconds=flush_interval_seconds)
        _GLOBAL_BATCHED_SINK.start()
        set_telemetry_sink(_GLOBAL_BATCHED_SINK)
    return _GLOBAL_BATCHED_SINK


async def disable_batched_telemetry() -> None:
    """Disable and flush global batched telemetry sink."""
    global _GLOBAL_BATCHED_SINK
    if _GLOBAL_BATCHED_SINK is not None:
        await _GLOBAL_BATCHED_SINK.stop()
        set_telemetry_sink(None)
        _GLOBAL_BATCHED_SINK = None


__all__: list[str] = [
    "TelemetrySink",
    "DbTelemetrySink",
    "BatchedTelemetrySink",
    "enable_batched_telemetry",
    "disable_batched_telemetry",
]
