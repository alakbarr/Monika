# ==============================================================================
# File: infrastructure/database/repositories/cron_repository.py
# ==============================================================================

"""SQLAlchemy repository implementing `CronStorePort` across SQLite and PostgreSQL 16."""

from __future__ import annotations

from contextlib import contextmanager
import json
import logging
from pathlib import Path
import threading
from typing import Callable, Iterator, Optional, Sequence, Union

from sqlalchemy import delete, func, inspect, or_, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from monika.domain.ports.runtime_stores_port import CronJobDTO, CronStorePort
from monika.infrastructure.database.models import CronJob, OutboxDelivery
from monika.infrastructure.database.sync_engine import (
    create_sync_session_factory,
    ensure_tables_sync,
    get_sync_engine,
)

logger = logging.getLogger("TradingAgent.Infrastructure.CronRepository")

_CRON_TABLES = ("cron_jobs", "outbox_deliveries")
_LEGACY_CRON_COLUMNS: tuple[tuple[str, str], ...] = (
    ("name", "VARCHAR(128) DEFAULT ''"),
    ("target_destination", "VARCHAR(128)"),
    ("last_output", "TEXT"),
    ("pending_slot", "INTEGER DEFAULT 0"),
    ("timeout_seconds", "FLOAT DEFAULT 300.0"),
)


def _ensure_legacy_cron_columns(eng: Engine) -> None:
    if eng.dialect.name != "sqlite":
        return
    existing = {str(col["name"]) for col in inspect(eng).get_columns("cron_jobs")}
    missing = [(name, ddl) for name, ddl in _LEGACY_CRON_COLUMNS if name not in existing]
    if not missing:
        return
    with eng.begin() as conn:
        for col_name, ddl in missing:
            conn.exec_driver_sql(f"ALTER TABLE cron_jobs ADD COLUMN {col_name} {ddl}")


def _orm_to_dto(row: CronJob) -> CronJobDTO:
    return CronJobDTO(
        job_id=str(row.job_id),
        name=str(row.name or row.job_id),
        schedule_expression=str(row.schedule_expression),
        prompt=str(row.prompt),
        target_delivery=str(row.target_delivery),
        target_destination=row.target_destination,
        workdir=row.workdir,
        monitor_script=row.monitor_script,
        last_monitor_hash=row.last_monitor_hash,
        next_run_at=float(row.next_run_at),
        last_run_at=float(row.last_run_at) if row.last_run_at is not None else None,
        last_exit_code=int(row.last_exit_code) if row.last_exit_code is not None else None,
        last_output=row.last_output,
        is_active=bool(row.is_active),
        no_agent=bool(row.no_agent),
        pending_slot=bool(row.pending_slot),
        timeout_seconds=float(row.timeout_seconds or 300.0),
        metadata_json=str(row.metadata_json or "{}"),
    )


class SqlAlchemyCronRepository(CronStorePort):
    """Unified SQLAlchemy store for CronJob and OutboxDelivery records."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._isolated_engines: dict[str, Engine] = {}
        self._factories: dict[str, sessionmaker[Session]] = {}

    def _resolve_factory(self, db_path: Optional[Union[str, Path]] = None) -> tuple[Engine, sessionmaker[Session]]:
        key = "__canonical__" if db_path is None else str(db_path)
        with self._lock:
            is_mem = db_path is not None and str(db_path) == ":memory:"
            if key in self._isolated_engines:
                eng = self._isolated_engines[key]
                return eng, self._factories[key]
            eng = get_sync_engine(db_path, isolated=is_mem or db_path is not None)
            ensure_tables_sync(eng, _CRON_TABLES)
            _ensure_legacy_cron_columns(eng)
            factory = create_sync_session_factory(eng)
            if db_path is not None:
                self._isolated_engines[key] = eng
                self._factories[key] = factory
            return eng, factory

    @contextmanager
    def _session_scope(self, db_path: Optional[Union[str, Path]] = None) -> Iterator[Session]:
        _, factory = self._resolve_factory(db_path)
        with factory() as sess:
            try:
                yield sess
                sess.commit()
            except Exception:
                sess.rollback()
                raise

    def ensure_store(self, db_path: Optional[Union[str, Path]] = None) -> None:
        self._resolve_factory(db_path)

    def upsert_job(
        self,
        job: CronJobDTO,
        *,
        db_path: Optional[Union[str, Path]] = None,
    ) -> None:
        with self._lock, self._session_scope(db_path) as sess:
            existing = sess.get(CronJob, job.job_id)
            if existing is None:
                sess.add(
                    CronJob(
                        job_id=job.job_id,
                        name=job.name,
                        schedule_expression=job.schedule_expression,
                        prompt=job.prompt,
                        target_delivery=job.target_delivery,
                        target_destination=job.target_destination,
                        workdir=job.workdir,
                        monitor_script=job.monitor_script,
                        last_monitor_hash=job.last_monitor_hash,
                        next_run_at=job.next_run_at,
                        last_run_at=job.last_run_at,
                        last_exit_code=job.last_exit_code,
                        last_output=job.last_output,
                        is_active=1 if job.is_active else 0,
                        no_agent=1 if job.no_agent else 0,
                        pending_slot=1 if job.pending_slot else 0,
                        timeout_seconds=job.timeout_seconds,
                        metadata_json=job.metadata_json,
                    )
                )
            else:
                existing.name = job.name
                existing.schedule_expression = job.schedule_expression
                existing.prompt = job.prompt
                existing.target_delivery = job.target_delivery
                existing.target_destination = job.target_destination
                existing.workdir = job.workdir
                existing.monitor_script = job.monitor_script
                existing.last_monitor_hash = job.last_monitor_hash
                existing.next_run_at = job.next_run_at
                existing.last_run_at = job.last_run_at
                existing.last_exit_code = job.last_exit_code
                existing.last_output = job.last_output
                existing.is_active = 1 if job.is_active else 0
                existing.no_agent = 1 if job.no_agent else 0
                existing.pending_slot = 1 if job.pending_slot else 0
                existing.timeout_seconds = job.timeout_seconds
                existing.metadata_json = job.metadata_json

    def delete_job(
        self,
        job_id: str,
        *,
        db_path: Optional[Union[str, Path]] = None,
    ) -> bool:
        with self._lock, self._session_scope(db_path) as sess:
            res = sess.execute(delete(CronJob).where(CronJob.job_id == job_id))
            return bool(getattr(res, "rowcount", 0))

    def get_job(
        self,
        job_id: str,
        *,
        db_path: Optional[Union[str, Path]] = None,
    ) -> Optional[CronJobDTO]:
        with self._lock, self._session_scope(db_path) as sess:
            row = sess.get(CronJob, job_id)
            return _orm_to_dto(row) if row is not None else None

    def list_jobs(
        self,
        *,
        active_only: bool = False,
        db_path: Optional[Union[str, Path]] = None,
    ) -> list[CronJobDTO]:
        with self._lock, self._session_scope(db_path) as sess:
            stmt = select(CronJob)
            if active_only:
                stmt = stmt.where(CronJob.is_active == 1)
            stmt = stmt.order_by(CronJob.next_run_at.asc())
            rows = sess.execute(stmt).scalars().all()
            return [_orm_to_dto(r) for r in rows]

    def get_nearest_due_time(
        self,
        *,
        db_path: Optional[Union[str, Path]] = None,
    ) -> Optional[float]:
        with self._lock, self._session_scope(db_path) as sess:
            val = sess.execute(
                select(func.min(CronJob.next_run_at)).where(CronJob.is_active == 1, CronJob.pending_slot == 0)
            ).scalar_one_or_none()
            return float(val) if val is not None else None

    def claim_due_jobs(
        self,
        *,
        now_ts: float,
        compute_next_run: Callable[[str, float, str], float],
        db_path: Optional[Union[str, Path]] = None,
        misfire_grace_seconds: float = 0.0,
    ) -> tuple[list[CronJobDTO], list[tuple[str, str]]]:
        due: list[CronJobDTO] = []
        deactivated: list[tuple[str, str]] = []
        with self._lock, self._session_scope(db_path) as sess:
            rows = (
                sess.execute(
                    select(CronJob).where(
                        CronJob.is_active == 1,
                        CronJob.pending_slot == 0,
                        CronJob.next_run_at <= now_ts,
                    )
                )
                .scalars()
                .all()
            )
            for row in rows:
                try:
                    meta = json.loads(row.metadata_json or "{}") if row.metadata_json else {}
                except json.JSONDecodeError:
                    meta = {}
                tzid = str(meta.get("tzid") or "UTC") if isinstance(meta, dict) else "UTC"
                overdue = float(now_ts) - float(row.next_run_at)
                try:
                    next_ts = float(compute_next_run(row.schedule_expression, now_ts, tzid))
                except ValueError as err:
                    row.is_active = 0
                    row.last_output = f"Deactivated due to invalid schedule expression: '{row.schedule_expression}'"
                    deactivated.append((str(row.job_id), str(err)))
                    continue
                if misfire_grace_seconds > 0.0 and overdue > misfire_grace_seconds:
                    if next_ts <= now_ts:
                        row.is_active = 0
                        row.last_output = f"Deactivated misfired one-shot (overdue {overdue:.0f}s)"
                    else:
                        row.next_run_at = next_ts
                        row.pending_slot = 0
                        row.last_output = (
                            f"Skipped misfired slot (overdue {overdue:.0f}s > grace {misfire_grace_seconds:.0f}s)"
                        )
                    continue
                due.append(_orm_to_dto(row))
                row.next_run_at = next_ts
                row.last_run_at = now_ts
                row.pending_slot = 1
        return due, deactivated

    def enqueue_outbox_delivery(
        self,
        *,
        delivery_id: str,
        job_id: str,
        channel: str,
        destination: Optional[str],
        payload: str,
        now_ts: float,
        db_path: Optional[Union[str, Path]] = None,
    ) -> str:
        with self._lock, self._session_scope(db_path) as sess:
            sess.add(
                OutboxDelivery(
                    delivery_id=delivery_id,
                    job_id=job_id,
                    channel=channel,
                    destination=destination,
                    payload=payload,
                    status="PENDING",
                    lease_expires_at=0.0,
                    created_at=now_ts,
                    updated_at=now_ts,
                    retry_count=0,
                )
            )
        return delivery_id

    def acquire_outbox_lease(
        self,
        *,
        now_ts: float,
        batch_size: int = 10,
        lease_seconds: float = 300.0,
        db_path: Optional[Union[str, Path]] = None,
    ) -> list[dict[str, object]]:
        new_expiry = now_ts + lease_seconds
        leased: list[dict[str, object]] = []
        with self._lock, self._session_scope(db_path) as sess:
            stmt = (
                select(OutboxDelivery)
                .where(
                    or_(
                        OutboxDelivery.status == "PENDING",
                        (OutboxDelivery.status == "SENDING") & (OutboxDelivery.lease_expires_at < now_ts),
                        (OutboxDelivery.status == "FAILED") & (OutboxDelivery.retry_count < 3),
                    )
                )
                .order_by(OutboxDelivery.created_at.asc())
                .limit(batch_size)
            )
            rows = sess.execute(stmt).scalars().all()
            for row in rows:
                row.status = "SENDING"
                row.lease_expires_at = new_expiry
                row.updated_at = now_ts
                leased.append(
                    {
                        "delivery_id": row.delivery_id,
                        "job_id": row.job_id,
                        "channel": row.channel,
                        "destination": row.destination,
                        "payload": row.payload,
                        "status": "SENDING",
                        "retry_count": int(row.retry_count or 0),
                    }
                )
        return leased

    def mark_outbox_sent(
        self,
        *,
        delivery_id: str,
        now_ts: float,
        db_path: Optional[Union[str, Path]] = None,
    ) -> None:
        with self._lock, self._session_scope(db_path) as sess:
            sess.execute(
                update(OutboxDelivery)
                .where(OutboxDelivery.delivery_id == delivery_id)
                .values(status="SENT", updated_at=now_ts, lease_expires_at=0.0)
            )

    def mark_outbox_failed(
        self,
        *,
        delivery_id: str,
        error_message: str,
        now_ts: float,
        db_path: Optional[Union[str, Path]] = None,
    ) -> None:
        with self._lock, self._session_scope(db_path) as sess:
            sess.execute(
                update(OutboxDelivery)
                .where(OutboxDelivery.delivery_id == delivery_id)
                .values(
                    status="FAILED",
                    error_message=error_message,
                    retry_count=OutboxDelivery.retry_count + 1,
                    updated_at=now_ts,
                    lease_expires_at=0.0,
                )
            )

    def release_pending_slot(
        self,
        *,
        job_id: str,
        exit_code: int,
        output: Optional[str],
        monitor_hash: Optional[str] = None,
        db_path: Optional[Union[str, Path]] = None,
    ) -> None:
        values: dict[str, object] = {
            "pending_slot": 0,
            "last_exit_code": exit_code,
            "last_output": output,
        }
        if monitor_hash is not None:
            values["last_monitor_hash"] = monitor_hash
        with self._lock, self._session_scope(db_path) as sess:
            sess.execute(update(CronJob).where(CronJob.job_id == job_id).values(**values))

    def mark_hung_jobs(
        self,
        *,
        job_ids: Sequence[str],
        db_path: Optional[Union[str, Path]] = None,
    ) -> None:
        if not job_ids:
            return
        with self._lock, self._session_scope(db_path) as sess:
            sess.execute(
                update(CronJob)
                .where(CronJob.job_id.in_(list(job_ids)))
                .values(pending_slot=0, last_exit_code=-1, last_output="Job timed out by watchdog")
            )

    def prune_outbox(
        self,
        *,
        cutoff_ts: float,
        db_path: Optional[Union[str, Path]] = None,
    ) -> int:
        with self._lock, self._session_scope(db_path) as sess:
            res = sess.execute(
                delete(OutboxDelivery).where(
                    OutboxDelivery.status.in_(("SENT", "FAILED", "sent", "failed")),
                    OutboxDelivery.created_at < cutoff_ts,
                )
            )
            return int(getattr(res, "rowcount", 0) or 0)

    def checkpoint_and_close(
        self,
        *,
        db_path: Optional[Union[str, Path]] = None,
    ) -> None:
        with self._lock:
            key = "__canonical__" if db_path is None else str(db_path)
            eng = self._isolated_engines.pop(key, None)
            self._factories.pop(key, None)
            if eng is None:
                return
            try:
                if eng.dialect.name == "sqlite" and eng.url.database != ":memory:":
                    with eng.begin() as conn:
                        conn.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE);")
            except Exception as exc:
                logger.debug("SQLite cron WAL checkpoint skipped: %s", exc)
            try:
                eng.dispose()
            except Exception as exc:
                logger.debug("SQLite cron engine dispose skipped: %s", exc)


__all__ = ["SqlAlchemyCronRepository"]
