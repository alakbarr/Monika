"""Tests for PostgreSQL/SQLite transactional advisory lock and real concurrent contention."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from monika.infrastructure.database.db import transactional_advisory_lock
from monika.infrastructure.database.models import Base


class _FailingPgSession:
    """Minimal PostgreSQL-dialect session whose execute() raises on lock query."""

    def get_bind(self) -> Any:
        return SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    async def execute(self, *_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("Database connection blip / socket timeout")


@pytest.mark.asyncio
async def test_transactional_advisory_lock_fail_closed_on_postgres_error() -> None:
    """Verify PostgreSQL advisory lock error yields False (fail-closed)."""
    pg_session: Any = _FailingPgSession()
    async with transactional_advisory_lock(pg_session, lock_key=778899) as acquired:
        assert acquired is False


@pytest.mark.asyncio
async def test_real_concurrency_in_memory_lock_contention(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify concurrent SQLite AsyncSessions serialize cleanly via transactional_advisory_lock."""
    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path / "lock_data"))
    db_path = tmp_path / "concurrency.db"
    eng = create_async_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(bind=eng, class_=AsyncSession, expire_on_commit=False)

    active_workers: list[int] = []
    max_concurrent = 0

    async def worker(worker_id: int) -> None:
        nonlocal max_concurrent
        async with session_factory() as session:
            async with transactional_advisory_lock(session, lock_key="EURUSD_lock") as acquired:
                assert acquired is True
                active_workers.append(worker_id)
                if len(active_workers) > max_concurrent:
                    max_concurrent = len(active_workers)
                await asyncio.sleep(0)
                active_workers.remove(worker_id)

    try:
        await asyncio.gather(*(worker(i) for i in range(5)))
        assert max_concurrent == 1
    finally:
        await eng.dispose()
