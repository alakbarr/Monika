"""Concurrency regression tests for OrchestrationLease (RC-20), DeliveryLedger (RC-25), and RiskGate override (RC-26)."""

from __future__ import annotations

import asyncio
import json
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from monika.domain.risk.risk_gate import RiskGate
from monika.domain.risk.risk_state_manager import sync_override_from_db
from monika.infrastructure.database.db import _configure_async_sqlite_listeners
from monika.infrastructure.database.models import Base
from monika.infrastructure.database.repositories.delivery_ledger_repo import SqlAlchemyDeliveryLedgerRepository
from monika.infrastructure.database.repositories.orchestration_repository import SqlAlchemyOrchestrationRepository


@pytest.mark.asyncio
async def test_orchestration_lease_concurrent_acquire_single_winner_and_monotonic_token(tmp_path: Path) -> None:
    """10 concurrent lease acquires on fresh SQLite WAL must elect strictly 1 winner."""
    db_file = tmp_path / "lease_conc.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}", future=True)
    _configure_async_sqlite_listeners(engine.sync_engine)

    @event.listens_for(engine.sync_engine, "connect")
    def _set_wal(dbapi_conn: Any, _rec: Any) -> None:
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA busy_timeout=15000")
        cur.close()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    write_lock = asyncio.Lock()

    @asynccontextmanager
    async def _tx_opener():
        async with write_lock:
            async with factory() as sess:
                await sess.connection(execution_options={"immediate_write": True})
                yield sess

    repo = SqlAlchemyOrchestrationRepository()
    results = await asyncio.gather(
        *(
            repo.acquire_or_renew_lease(
                lease_key="scheduler_leader",
                owner_id=f"node-{i}",
                ttl_seconds=60,
                tx_opener=_tx_opener,
            )
            for i in range(10)
        )
    )
    winners = [r for r in results if r[0]]
    assert len(winners) == 1
    assert winners[0][1] == 1
    await engine.dispose()


@pytest.mark.asyncio
async def test_delivery_ledger_concurrent_mark_failed_exact_attempts(tmp_path: Path) -> None:
    """10 concurrent mark_failed calls must preserve exact SQL atomic attempts=10."""
    db_file = tmp_path / "delivery_conc.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}", future=True)
    _configure_async_sqlite_listeners(engine.sync_engine)

    @event.listens_for(engine.sync_engine, "connect")
    def _set_wal(dbapi_conn: Any, _rec: Any) -> None:
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA busy_timeout=15000")
        cur.close()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    write_lock = asyncio.Lock()

    @asynccontextmanager
    async def _write_sf():
        async with write_lock:
            async with factory() as sess:
                await sess.connection(execution_options={"immediate_write": True})
                yield sess

    repo = SqlAlchemyDeliveryLedgerRepository(session_factory=_write_sf)
    created, _ = await repo.register_intent("idem-dl-1", "telegram", "123", "hello", max_attempts=20)
    assert created is True

    await asyncio.gather(*(repo.mark_failed("idem-dl-1", f"err-{i}") for i in range(10)))
    rec = await repo.get_record("idem-dl-1")
    assert rec is not None
    assert rec.attempts == 10
    await engine.dispose()


@pytest.mark.asyncio
async def test_risk_gate_sync_override_drops_stale_db_read() -> None:
    """Concurrent in-memory update_parameters must prevent older DB snapshot overwriting it."""
    gate = RiskGate(settings={"trading": {"risk": {"max_daily_drawdown_percent": 3.0}}})
    stale_payload = json.dumps({"max_daily_drawdown_percent": 9.0, "expires_at": time.time() + 3600})

    class _RacingRepo:
        async def get_system_config_value(self, key: str, default: Any = None, session: Any = None) -> Any:
            _ = (key, default, session)
            # Simulate operator hot-reloading a stricter limit while DB read is in flight.
            gate.update_parameters({"max_daily_drawdown_percent": 1.5})
            return stale_payload

    gate._data_provider = _RacingRepo()
    await sync_override_from_db(gate, MagicMock())
    assert gate.max_daily_drawdown_pct == 1.5
