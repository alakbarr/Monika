# ==============================================================================
# File: scheduler/cron_outbox.py
# ==============================================================================

"""Outbox leasing, delivery flushing, and session steering delivery helpers for UnifiedCronEngine."""

from __future__ import annotations

import asyncio
import datetime
import logging
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any, Coroutine, Dict, List, Optional, TypeVar

from monika.application.scheduler.cron_storage import (
    DELIVERY_LEASE_SECONDS,
    DeliveryStatus,
    UnifiedCronJob,
)

if TYPE_CHECKING:
    from monika.application.scheduler.unified_cron_engine import UnifiedCronEngine

logger = logging.getLogger("TradingAgent.Scheduler.UnifiedCronEngine")
_T = TypeVar("_T")


def run_coro_sync(
    coro: Coroutine[Any, Any, _T],
    target_loop: Optional[asyncio.AbstractEventLoop],
    *,
    timeout: Optional[float] = None,
) -> _T:
    """Execute coroutine on `target_loop` or current event loop synchronously."""
    if target_loop is not None and target_loop.is_running():
        fut = asyncio.run_coroutine_threadsafe(coro, target_loop)
        return fut.result(timeout=timeout)
    try:
        loop = asyncio.get_event_loop()
        if loop.is_running():
            fut = asyncio.run_coroutine_threadsafe(coro, loop)
            return fut.result(timeout=timeout)
        return loop.run_until_complete(coro)
    except RuntimeError:
        return asyncio.run(coro)


class CronOutboxManager:
    """Manages persistent outbox delivery leases, retries, session deliveries, and flusher loop."""

    def __init__(self, engine: UnifiedCronEngine) -> None:
        self._engine = engine

    def prune_outbox(self, max_age_seconds: float = 7 * 86400.0) -> int:
        cutoff = time.time() - max_age_seconds
        with self._engine._lock:
            conn = self._engine._get_connection()
            try:
                cursor = conn.cursor()
                cursor.execute(
                    "DELETE FROM cron_outbox WHERE status IN ('sent', 'failed') AND created_at < ?",
                    (cutoff,),
                )
                deleted = cursor.rowcount
                conn.commit()
                return deleted
            except Exception as e:
                logger.debug(f"[UnifiedCronEngine] Prune outbox notice: {e}")
                return 0
            finally:
                conn.close()

    def enqueue_session_cron_delivery(
        self,
        job_id: str,
        target_session_id: str,
        payload: str,
        db_path: Optional[Path] = None,
    ) -> str:
        from monika.application.bootstrap import resolve_port
        from monika.domain.ports.scheduler_research_store_port import SchedulerResearchStorePort

        delivery_id = f"cdel_{uuid.uuid4().hex[:12]}"
        now = datetime.datetime.now(datetime.UTC).isoformat()
        resolve_port("scheduler_research_store", SchedulerResearchStorePort).enqueue_cron_delivery(
            delivery_id=delivery_id,
            job_id=job_id,
            target_session_id=target_session_id or "default",
            payload_text=payload,
            created_at=now,
            db_path=db_path,
        )
        return delivery_id

    @staticmethod
    def drain_cron_deliveries(
        target_session_id: str,
        steering_queue: Optional[Any] = None,
        db_path: Optional[Path] = None,
    ) -> List[Dict[str, Any]]:
        from monika.application.agent.harness.harness_state import SteeringMessage
        from monika.application.bootstrap import resolve_port
        from monika.domain.ports.scheduler_research_store_port import SchedulerResearchStorePort

        now = datetime.datetime.now(datetime.UTC).isoformat()
        records = resolve_port("scheduler_research_store", SchedulerResearchStorePort).drain_pending_cron_deliveries(
            target_session_id=target_session_id or "default",
            delivered_at=now,
            db_path=db_path,
        )
        drained: List[Dict[str, Any]] = []
        for rec in records:
            item = {
                "delivery_id": rec.delivery_id,
                "job_id": rec.job_id,
                "text": rec.text,
                "created_at": rec.created_at,
            }
            drained.append(item)
            if steering_queue is not None:
                msg = SteeringMessage(
                    content=f"[cron:{rec.job_id}] {rec.text}",
                    sender="cron",
                    mode="immediate",
                    source_channel="cron",
                )
                if hasattr(steering_queue, "enqueue_steering"):
                    steering_queue.enqueue_steering(msg)
                elif hasattr(steering_queue, "append"):
                    steering_queue.append(msg)
        return drained

    def enqueue_outbox_delivery(
        self,
        job_id: str,
        channel: str,
        destination: Optional[str],
        payload: str,
    ) -> str:
        delivery_id = f"del_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
        now = time.time()
        with self._engine._lock:
            conn = self._engine._get_connection()
            try:
                conn.execute(
                    """
                    INSERT INTO outbox_deliveries (
                        delivery_id, job_id, channel, destination, payload,
                        status, lease_expires_at, created_at, updated_at, retry_count
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        delivery_id,
                        job_id,
                        channel,
                        destination,
                        payload,
                        DeliveryStatus.PENDING,
                        0.0,
                        now,
                        now,
                        0,
                    ),
                )
                conn.commit()
            finally:
                conn.close()
        return delivery_id

    def acquire_outbox_lease(
        self,
        batch_size: int = 10,
        lease_seconds: float = DELIVERY_LEASE_SECONDS,
    ) -> List[Dict[str, Any]]:
        now = time.time()
        new_expiry = now + lease_seconds
        deliveries: List[Dict[str, Any]] = []

        with self._engine._lock:
            conn = self._engine._get_connection()
            try:
                cursor = conn.cursor()
                cursor.execute(
                    """
                    SELECT delivery_id, job_id, channel, destination, payload, status, retry_count
                    FROM outbox_deliveries
                    WHERE (status = ? OR (status = ? AND lease_expires_at < ?) OR (status = ? AND retry_count < 3))
                    ORDER BY created_at ASC
                    LIMIT ?
                    """,
                    (
                        DeliveryStatus.PENDING,
                        DeliveryStatus.SENDING,
                        now,
                        DeliveryStatus.FAILED,
                        batch_size,
                    ),
                )
                rows = cursor.fetchall()
                for row in rows:
                    del_id = row[0]
                    cursor.execute(
                        """
                        UPDATE outbox_deliveries
                        SET status = ?, lease_expires_at = ?, updated_at = ?
                        WHERE delivery_id = ?
                        """,
                        (DeliveryStatus.SENDING, new_expiry, now, del_id),
                    )
                    deliveries.append(
                        {
                            "delivery_id": del_id,
                            "job_id": row[1],
                            "channel": row[2],
                            "destination": row[3],
                            "payload": row[4],
                            "status": DeliveryStatus.SENDING,
                            "retry_count": row[6],
                        }
                    )
                conn.commit()
            finally:
                conn.close()

        return deliveries

    def mark_outbox_sent(self, delivery_id: str) -> None:
        now = time.time()
        with self._engine._lock:
            conn = self._engine._get_connection()
            try:
                conn.execute(
                    """
                    UPDATE outbox_deliveries
                    SET status = ?, updated_at = ?, lease_expires_at = 0
                    WHERE delivery_id = ?
                    """,
                    (DeliveryStatus.SENT, now, delivery_id),
                )
                conn.commit()
            finally:
                conn.close()

    def mark_outbox_failed(self, delivery_id: str, error_message: str) -> None:
        now = time.time()
        with self._engine._lock:
            conn = self._engine._get_connection()
            try:
                conn.execute(
                    """
                    UPDATE outbox_deliveries
                    SET status = ?, error_message = ?, retry_count = retry_count + 1,
                        updated_at = ?, lease_expires_at = 0
                    WHERE delivery_id = ?
                    """,
                    (DeliveryStatus.FAILED, error_message, now, delivery_id),
                )
                conn.commit()
            finally:
                conn.close()

    def run_flusher_loop(self) -> None:
        logger.info("[UnifiedCronEngine] Outbox delivery flusher loop started.")
        while self._engine._is_running:
            try:
                self._engine._flush_outbox()
            except Exception as exc:
                logger.error(f"[UnifiedCronEngine] Error in outbox flusher loop: {exc}", exc_info=True)
            for _ in range(15):
                if not self._engine._is_running:
                    break
                time.sleep(1.0)
        logger.info("[UnifiedCronEngine] Outbox delivery flusher loop stopped.")

    def flush_outbox(self, batch_size: int = 10) -> int:
        deliveries = self._engine.acquire_outbox_lease(batch_size=batch_size, lease_seconds=DELIVERY_LEASE_SECONDS)
        if not deliveries:
            return 0

        flushed = 0
        for item in deliveries:
            del_id = item["delivery_id"]
            channel = item["channel"]
            payload = item["payload"]
            dest = item.get("destination")
            retry_count = item.get("retry_count", 0)

            if retry_count >= 3:
                self._engine.mark_outbox_failed(
                    del_id, f"Permanent delivery failure: exceeded max retries ({retry_count})"
                )
                continue

            try:
                if self._engine._channel_dispatcher:
                    job = self._engine.get_job(item["job_id"]) or UnifiedCronJob(
                        job_id=item["job_id"],
                        schedule_expression="",
                        prompt="",
                        name=f"job_{item['job_id']}",
                        target_delivery=channel,
                        target_destination=dest,
                    )
                    self._engine._channel_dispatcher(job, payload)
                elif channel == "telegram":
                    from monika.application.bootstrap import resolve_port
                    from monika.domain.ports.notification_port import NotificationPort

                    notifier: Any = resolve_port("notification_port", NotificationPort).create_notifier()
                    msg = f"<b>[JADWAL OTOMATIS: {item['job_id']}]</b>\n\n{payload}"
                    run_coro_sync(notifier.send(msg), self._engine._loop, timeout=30.0)
                elif channel in ("log", "cli"):
                    logger.info(f"[UnifiedCronEngine.Outbox] ({channel}) {payload}")
                else:
                    raise RuntimeError(f"Unsupported outbox channel '{channel}' with no dispatcher registered")
                self._engine.mark_outbox_sent(del_id)
                flushed += 1
            except Exception as exc:
                logger.warning(f"[UnifiedCronEngine] Outbox delivery attempt failed for {del_id}: {exc}")
                self._engine.mark_outbox_failed(del_id, str(exc))

        return flushed
