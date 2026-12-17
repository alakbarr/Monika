# ==============================================================================
# File: infrastructure/adapters/persistence_adapter.py
# ==============================================================================

"""Concrete Infrastructure Adapter for Canonical Domain Port #1 (Persistence & UnitOfWork)."""

from __future__ import annotations

from contextlib import asynccontextmanager
import logging
from pathlib import Path
from typing import AsyncContextManager, AsyncIterator, Mapping, Optional

from sqlalchemy import text

from monika.domain.ports.persistence_port import (
    BackupOutcome,
    CleanupSummary,
    CostTrackingPort,
    DatabaseHealthStatus,
    DatabaseMaintenancePort,
    EventStorePort,
    PersistedEventRecord,
    PersistencePort,
    UnitOfWorkFactoryPort,
    WebhookNonceStorePort,
)
from monika.domain.ports.unit_of_work import UnitOfWorkPort
from monika.infrastructure.database import backup, cleanup
from monika.infrastructure.database.cost_tracker import CostTracker
from monika.infrastructure.database.db import (
    close_db,
    get_database_url,
    get_engine,
    get_session,
    init_db,
    transactional_advisory_lock,
)
from monika.infrastructure.database.event_store import TradingEventStore
from monika.infrastructure.database.repositories.unit_of_work import SqlAlchemyUnitOfWork
from monika.infrastructure.database.models import Base
from monika.infrastructure.database.sqlite_wal import shrink_memory, shrink_memory_sync
from monika.infrastructure.database.webhook_nonce_store import SqliteWebhookNonceStore


class SqlAlchemyUnitOfWorkFactory(UnitOfWorkFactoryPort):
    """Typed factory instantiating SqlAlchemyUnitOfWork scopes."""

    def create(self, *, read_only: bool = False) -> UnitOfWorkPort:
        return SqlAlchemyUnitOfWork(read_only=read_only)


class SqlAlchemyDatabaseMaintenanceAdapter(DatabaseMaintenancePort):
    """Concrete DatabaseMaintenancePort wrapping lifecycle, connectivity, backup, retention, and WAL shrink."""

    async def initialize(self) -> None:
        await init_db()

    async def ensure_tables(self) -> None:
        async with get_engine().begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def close(self) -> None:
        await close_db()

    async def check_health(self) -> DatabaseHealthStatus:
        url = get_database_url().lower()
        backend = "postgresql" if "postgres" in url else "sqlite"
        try:
            async with get_engine().connect() as conn:
                await conn.execute(text("SELECT 1"))
            return DatabaseHealthStatus(healthy=True, backend=backend, detail="ok")
        except Exception as exc:
            return DatabaseHealthStatus(healthy=False, backend=backend, detail=str(exc))

    async def compact_memory(self, db_path: Optional[Path] = None) -> bool:
        import asyncio

        if db_path is not None:
            return await shrink_memory(db_path=db_path)
        return await asyncio.to_thread(self.compact_memory_sync, None)

    def compact_memory_sync(self, db_path: Optional[Path] = None) -> bool:
        released = False
        try:
            eng = get_engine()
            if eng is not None and "sqlite" in str(eng.url):
                with eng.sync_engine.connect() as conn:
                    conn.exec_driver_sql("PRAGMA shrink_memory;")
                released = True
        except Exception as exc:
            logging.getLogger("TradingAgent.Database.PersistenceAdapter").debug(
                "SQLite engine PRAGMA shrink_memory skipped: %s", exc
            )
        wal_released = shrink_memory_sync(db_path=db_path)
        return released or wal_released

    async def create_backup(
        self,
        settings: Optional[Mapping[str, object]] = None,
        *,
        force: bool = False,
    ) -> BackupOutcome:
        result = await backup.create_backup(dict(settings or {}), force=force)
        succeeded = bool(result.get("success", result.get("ok", False)))
        raw_path = result.get("path") or result.get("backup_path")
        raw_err = result.get("error")
        return BackupOutcome(
            succeeded=succeeded,
            backup_path=str(raw_path) if raw_path is not None else None,
            error=str(raw_err) if raw_err is not None else None,
        )

    async def run_retention_cleanup(
        self,
        settings: Optional[Mapping[str, object]] = None,
    ) -> CleanupSummary:
        cfg = dict(settings or {})
        async with get_session() as session:
            await cleanup.cleanup_old_data(session, settings=cfg)
            await session.commit()
        maintenance = await cleanup.run_post_cleanup_maintenance()
        return CleanupSummary(
            succeeded=True,
            details={str(k): v for k, v in maintenance.items()},
        )


class SqlAlchemyEventStoreAdapter(EventStorePort):
    """Concrete EventStorePort encapsulating session handling around TradingEventStore."""

    async def emit_event(
        self,
        event_type: str,
        payload: Mapping[str, object],
        *,
        correlation_id: str = "system",
        causation_id: Optional[str] = None,
        actor: str = "system",
        strict: Optional[bool] = None,
    ) -> str:
        async with get_session() as session:
            event_id = await TradingEventStore.emit(
                session,
                event_type=event_type,
                payload=dict(payload),
                correlation_id=correlation_id,
                causation_id=causation_id,
                actor=actor,
                strict=strict,
            )
            await session.commit()
            return event_id

    async def get_event_chain(self, correlation_id: str) -> list[PersistedEventRecord]:
        async with get_session() as session:
            rows = await TradingEventStore.get_chain(session, correlation_id)
            return [
                PersistedEventRecord(
                    event_id=str(row.id),
                    event_type=str(row.event_type),
                    correlation_id=str(row.correlation_id),
                    causation_id=str(row.causation_id) if row.causation_id is not None else None,
                    actor=str(row.actor or "system"),
                    payload=dict(row.payload) if isinstance(row.payload, dict) else {},
                    created_at=row.ts_created,
                )
                for row in rows
            ]


class SqlAlchemyCostTrackingAdapter(CostTrackingPort):
    """Concrete CostTrackingPort encapsulating session handling around CostTracker."""

    async def is_budget_paused(
        self,
        settings: Optional[Mapping[str, object]] = None,
        *,
        bucket: str = "trading",
    ) -> bool:
        async with get_session() as session:
            return bool(await CostTracker.is_budget_paused(session, settings=dict(settings or {}), bucket=bucket))

    async def clear_budget_pause(self, *, bucket: Optional[str] = None) -> None:
        async with get_session() as session:
            await CostTracker.clear_budget_pause(session, bucket=bucket)
            await session.commit()

    async def get_rolling_7day_cost(self) -> dict[str, object]:
        async with get_session() as session:
            raw = await CostTracker.get_rolling_7day_cost(session)
            return {str(k): v for k, v in raw.items()}


class SqlAlchemyPersistenceAdapter(PersistencePort):
    """Concrete PersistencePort encapsulating all SQLAlchemy sessions, locks, and repositories."""

    def __init__(self) -> None:
        self._uow_factory = SqlAlchemyUnitOfWorkFactory()
        self._maintenance = SqlAlchemyDatabaseMaintenanceAdapter()
        self._events = SqlAlchemyEventStoreAdapter()
        self._costs = SqlAlchemyCostTrackingAdapter()

    def unit_of_work(self, *, read_only: bool = False) -> UnitOfWorkPort:
        return self._uow_factory.create(read_only=read_only)

    def advisory_lock(self, key: str) -> AsyncContextManager[bool]:
        @asynccontextmanager
        async def _lock_scope() -> AsyncIterator[bool]:
            async with get_session() as session:
                async with transactional_advisory_lock(session, key) as acquired:
                    yield bool(acquired)

        return _lock_scope()

    @property
    def maintenance(self) -> DatabaseMaintenancePort:
        return self._maintenance

    @property
    def events(self) -> EventStorePort:
        return self._events

    @property
    def costs(self) -> CostTrackingPort:
        return self._costs

    def open_webhook_nonce_store(self, db_path: Optional[Path] = None) -> WebhookNonceStorePort:
        return SqliteWebhookNonceStore(db_path)


__all__ = [
    "SqlAlchemyCostTrackingAdapter",
    "SqlAlchemyDatabaseMaintenanceAdapter",
    "SqlAlchemyEventStoreAdapter",
    "SqlAlchemyPersistenceAdapter",
    "SqlAlchemyUnitOfWorkFactory",
]
