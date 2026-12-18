# ==============================================================================
# File: scheduler/cron_outbox.py
# ==============================================================================

"""Outbox leasing, delivery flushing, monitor script, subprocess, and watchdog helpers for UnifiedCronEngine."""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import logging
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from typing import TYPE_CHECKING, Any, Coroutine, Dict, List, Optional, Tuple, TypeVar
import uuid

from monika.application.scheduler.cron_storage import (
    DELIVERY_LEASE_SECONDS,
    UnifiedCronJob,
    cron_job_to_dto,
    dto_to_cron_job,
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
    """Manages persistent outbox delivery leases, retries, session deliveries, flusher loop, and job execution helpers."""

    def __init__(self, engine: UnifiedCronEngine) -> None:
        self._engine = engine

    def evaluate_due_jobs(self, async_dispatch: bool = False) -> None:
        """Advance due jobs under at-most-once pending_slot lock and dispatch them."""
        now = time.time()

        def _next_run(expr: str, from_ts: float, tzid: str) -> float:
            next_ts, _ = self._engine.parse_schedule_expression(expr, from_timestamp=from_ts, tzid=tzid)
            return next_ts

        with self._engine._lock:
            due_dtos, deactivated = self._engine._get_store().claim_due_jobs(
                now_ts=now,
                compute_next_run=_next_run,
                db_path=self._engine.db_path,
                misfire_grace_seconds=float(getattr(self._engine, "misfire_grace_seconds", 3600.0)),
            )
        for job_id, err_msg in deactivated:
            logger.error(
                f"[UnifiedCronEngine] Deactivating job '{job_id}': schedule expression cannot be parsed ({err_msg})."
            )

        due_jobs = [dto_to_cron_job(dto) for dto in due_dtos]
        for job in due_jobs:
            if async_dispatch:
                if self._engine._dispatch_executor is not None:
                    self._engine._dispatch_executor.submit(self._engine._dispatch_job, job)
                else:
                    threading.Thread(target=self._engine._dispatch_job, args=(job,), daemon=True).start()
            else:
                self._engine._dispatch_job(job)

    def run_monitor_script(self, job: UnifiedCronJob) -> Tuple[bool, Optional[str]]:
        """Run optional monitor_script; returns (should_skip_execution, reason_msg)."""
        from monika.core.security.terminal_guard import is_hardline_blocked_command

        if not job.monitor_script:
            return False, None
        if not self._engine._allow_shell_execution:
            logger.error(
                f"[UnifiedCronEngine] Refused monitor_script for '{job.job_id}': cron.allow_shell_execution=false"
            )
            self._engine._release_pending_slot(
                job.job_id, exit_code=-1, output="Blocked: cron.allow_shell_execution is false"
            )
            return True, None
        blocked, reason = is_hardline_blocked_command(job.monitor_script)
        if blocked:
            logger.error(f"[UnifiedCronEngine] TerminalGuard blocked monitor_script '{job.job_id}': {reason}")
            self._engine._release_pending_slot(job.job_id, exit_code=-1, output=f"Blocked by TerminalGuard: {reason}")
            return True, None
        try:
            stdout_val, _, _ = self._engine._run_subprocess_command(
                job.job_id, job.monitor_script, job.workdir, timeout=30
            )
            current_hash = hashlib.sha256((stdout_val or "").encode()).hexdigest()
            if job.last_monitor_hash and current_hash == job.last_monitor_hash:
                logger.info(
                    f"[UnifiedCronEngine] Output hash unchanged for job '{job.job_id}'. "
                    "Skipping execution to suppress unnecessary token consumption."
                )
                self._engine._release_pending_slot(job.job_id, exit_code=0, output="Skipped: Monitor hash unchanged.")
                return True, None
            with self._engine._lock:
                job.last_monitor_hash = current_hash
                self._engine._get_store().upsert_job(cron_job_to_dto(job), db_path=self._engine.db_path)
        except Exception as exc:
            logger.warning(f"[UnifiedCronEngine] Monitor script check failed for '{job.job_id}': {exc}")
        return False, None

    def run_subprocess_command(
        self, job_id: str, command: str, workdir: Optional[str], *, timeout: float
    ) -> Tuple[str, str, int]:
        """Run a shell command in a tracked subprocess with timeout."""
        shell = ["powershell.exe", "-NoProfile", "-Command"] if sys.platform == "win32" else ["/bin/bash", "-c"]
        proc = subprocess.Popen(
            shell + [command],
            cwd=workdir or os.getcwd(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        with self._engine._lock:
            self._engine._running_procs[job_id] = proc
        try:
            stdout_val, stderr_val = proc.communicate(timeout=timeout)
            return stdout_val, stderr_val, int(proc.returncode or 0)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise
        finally:
            with self._engine._lock:
                self._engine._running_procs.pop(job_id, None)

    def deliver_job_output(self, job: UnifiedCronJob, execution_output: str) -> None:
        """Deliver job output to target_delivery ('session' or outbox channel)."""
        if job.target_delivery == "session":
            self._engine.enqueue_session_cron_delivery(
                job_id=job.job_id,
                target_session_id=job.target_destination or "default",
                payload=execution_output,
            )
            return

        del_id = self._engine.enqueue_outbox_delivery(
            job_id=job.job_id,
            channel=job.target_delivery,
            destination=job.target_destination,
            payload=execution_output,
        )
        try:
            delivered = False
            if self._engine._channel_dispatcher:
                self._engine._channel_dispatcher(job, execution_output)
                delivered = True
            elif job.target_delivery == "telegram":
                from monika.core.container import resolve_port
                from monika.domain.ports.notification_port import NotificationPort

                notifier: Any = resolve_port("notification_port", NotificationPort).create_notifier()
                msg = f"<b>[JADWAL OTOMATIS: {job.name or job.job_id}]</b>\n\n{execution_output}"
                run_coro_sync(notifier.send(msg), self._engine._loop, timeout=30.0)
                delivered = True
            if delivered:
                self._engine.mark_outbox_sent(del_id)
            else:
                self._engine.mark_outbox_failed(
                    del_id, f"No channel dispatcher configured for target_delivery='{job.target_delivery}'"
                )
        except Exception as dist_exc:
            logger.warning(f"[UnifiedCronEngine] Result dispatch error: {dist_exc}")
            self._engine.mark_outbox_failed(del_id, str(dist_exc))

    def release_pending_slot(self, job_id: str, exit_code: int = 0, output: Optional[str] = None) -> None:
        with self._engine._lock:
            try:
                self._engine._get_store().release_pending_slot(
                    job_id=job_id,
                    exit_code=exit_code,
                    output=output,
                    db_path=self._engine.db_path,
                )
            except Exception as exc:
                logger.error(f"[UnifiedCronEngine] Failed releasing pending slot for '{job_id}': {exc}")

    def check_hung_jobs(self, max_runtime_sec: float = 600.0) -> List[str]:
        now = time.time()
        hung_jobs: List[str] = []

        with self._engine._lock:
            for job_id, start_time in list(self._engine._running_jobs.items()):
                if now - start_time > max_runtime_sec:
                    hung_jobs.append(job_id)
                    logger.warning(
                        f"[UnifiedCronWatchdog] Job '{job_id}' hung (running for {now - start_time:.1f}s > {max_runtime_sec}s). "
                        "Evicting and recording timeout."
                    )
                    self._engine._running_jobs.pop(job_id, None)
                    proc = self._engine._running_procs.pop(job_id, None)
                    if proc is not None and proc.poll() is None:
                        try:
                            proc.kill()
                        except Exception as kill_err:
                            logger.error(
                                f"[UnifiedCronWatchdog] Failed killing hung process for '{job_id}': {kill_err}"
                            )

            if hung_jobs:
                try:
                    self._engine._get_store().mark_hung_jobs(job_ids=hung_jobs, db_path=self._engine.db_path)
                except Exception as exc:
                    logger.error(f"[UnifiedCronWatchdog] Failed updating hung jobs status: {exc}")

        return hung_jobs

    def prune_outbox(self, max_age_seconds: float = 7 * 86400.0) -> int:
        cutoff = time.time() - max_age_seconds
        with self._engine._lock:
            try:
                return self._engine._get_store().prune_outbox(cutoff_ts=cutoff, db_path=self._engine.db_path)
            except Exception as e:
                logger.debug(f"[UnifiedCronEngine] Prune outbox notice: {e}")
                return 0

    def enqueue_session_cron_delivery(
        self,
        job_id: str,
        target_session_id: str,
        payload: str,
        db_path: Optional[Path] = None,
    ) -> str:
        from monika.core.container import resolve_port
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
        from monika.core.container import resolve_port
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
            self._engine._get_store().enqueue_outbox_delivery(
                delivery_id=delivery_id,
                job_id=job_id,
                channel=channel,
                destination=destination,
                payload=payload,
                now_ts=now,
                db_path=self._engine.db_path,
            )
        return delivery_id

    def acquire_outbox_lease(
        self,
        batch_size: int = 10,
        lease_seconds: float = DELIVERY_LEASE_SECONDS,
    ) -> List[Dict[str, Any]]:
        now = time.time()
        with self._engine._lock:
            rows = self._engine._get_store().acquire_outbox_lease(
                now_ts=now,
                batch_size=batch_size,
                lease_seconds=lease_seconds,
                db_path=self._engine.db_path,
            )
            return [dict(r) for r in rows]

    def mark_outbox_sent(self, delivery_id: str) -> None:
        now = time.time()
        with self._engine._lock:
            self._engine._get_store().mark_outbox_sent(
                delivery_id=delivery_id,
                now_ts=now,
                db_path=self._engine.db_path,
            )

    def mark_outbox_failed(self, delivery_id: str, error_message: str) -> None:
        now = time.time()
        with self._engine._lock:
            self._engine._get_store().mark_outbox_failed(
                delivery_id=delivery_id,
                error_message=error_message,
                now_ts=now,
                db_path=self._engine.db_path,
            )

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
            del_id = str(item["delivery_id"])
            channel = str(item["channel"])
            payload = str(item["payload"])
            raw_dest = item.get("destination")
            dest = str(raw_dest) if raw_dest is not None else None
            raw_retry = item.get("retry_count", 0)
            retry_count = int(raw_retry) if isinstance(raw_retry, (int, float, str)) else 0

            if retry_count >= 3:
                self._engine.mark_outbox_failed(
                    del_id, f"Permanent delivery failure: exceeded max retries ({retry_count})"
                )
                continue

            try:
                if self._engine._channel_dispatcher:
                    job = self._engine.get_job(str(item["job_id"])) or UnifiedCronJob(
                        job_id=str(item["job_id"]),
                        schedule_expression="",
                        prompt="",
                        name=f"job_{item['job_id']}",
                        target_delivery=channel,
                        target_destination=dest,
                    )
                    self._engine._channel_dispatcher(job, payload)
                elif channel == "telegram":
                    from monika.core.container import resolve_port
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
