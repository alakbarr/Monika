"""Cross-process SQLite WAL contention tests for IdempotencyGuard (RC-04)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import multiprocessing
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from monika.infrastructure.brokers.idempotency_guard import IdempotencyGuard
from monika.infrastructure.database import db as db_mod
from monika.infrastructure.database.models import Base, IdempotencyInFlight


def _worker_attempt_reclaim(
    db_path_str: str,
    key: str,
    barrier: Any,
    out_q: Any,
) -> None:
    async def _run() -> bool:
        eng = create_async_engine(f"sqlite+aiosqlite:///{db_path_str}")

        @event.listens_for(eng.sync_engine, "connect")
        def _cfg(dbapi_conn: Any, _rec: Any) -> None:
            dbapi_conn.isolation_level = None
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA busy_timeout=10000")
            cur.close()

        @event.listens_for(eng.sync_engine, "begin")
        def _begin(conn: Any) -> None:
            db_mod._sqlite_begin_dispatch(conn)

        sm = async_sessionmaker(eng, class_=AsyncSession, expire_on_commit=False)
        orig_sm = db_mod._async_session_factory
        orig_eng = db_mod.engine
        db_mod._async_session_factory = sm
        db_mod.engine = eng
        try:
            guard = IdempotencyGuard()
            barrier.wait(timeout=10.0)
            ok, _reason = await guard.acquire_lock(key, "EURUSD", "BUY", ttl_seconds=60.0)
            return ok
        finally:
            db_mod._async_session_factory = orig_sm
            db_mod.engine = orig_eng
            await eng.dispose()

    out_q.put(asyncio.run(_run()))


@pytest.mark.asyncio
async def test_idempotency_guard_multiprocess_wal_reclaim_single_winner(tmp_path: Path) -> None:
    db_path = tmp_path / "idem_mp.db"
    db_url = f"sqlite+aiosqlite:///{db_path.as_posix()}"
    eng = create_async_engine(db_url)

    @event.listens_for(eng.sync_engine, "connect")
    def _cfg(dbapi_conn: Any, _rec: Any) -> None:
        dbapi_conn.isolation_level = None
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA busy_timeout=10000")
        cur.close()

    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    sm = async_sessionmaker(eng, class_=AsyncSession, expire_on_commit=False)
    expired_dt = datetime.now(timezone.utc) - timedelta(seconds=120)
    async with sm() as s:
        s.add(
            IdempotencyInFlight(
                idempotency_key="mp_race_key",
                symbol="EURUSD",
                action="BUY",
                status="EXPIRED",
                ticket=None,
                payload_hash="h0",
                created_at=expired_dt,
                expires_at=expired_dt,
            )
        )
        await s.commit()
    await eng.dispose()

    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(4)
    out_q = ctx.Queue()
    procs = [
        ctx.Process(target=_worker_attempt_reclaim, args=(db_path.as_posix(), "mp_race_key", barrier, out_q))
        for _ in range(4)
    ]
    for p in procs:
        p.start()
    for p in procs:
        p.join(timeout=20.0)
        assert p.exitcode == 0

    results = [out_q.get(timeout=2.0) for _ in range(4)]
    assert sum(1 for r in results if r) == 1, f"Expected exactly 1 winner across 4 OS processes, got {results}"
