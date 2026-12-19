"""
Wave 2 SQLite engines, ADR-004 state directory split, WAL pragmas, and safety ops tests.
"""

import asyncio
import sqlite3
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from monika.core.paths import (
    get_checkpoints_db_path,
    get_data_dir,
    get_harness_state_db_path,
    get_session_db_path,
    get_state_dir,
)
from monika.infrastructure.database import db as db_mod
from monika.infrastructure.database.cleanup import reset_paper_trading_history
from monika.infrastructure.database.fts5_cjk import Fts5SessionSearch, tokenize_cjk_bigram
from monika.infrastructure.database.models import Base, PaperTradeRecord, SystemConfig
from monika.infrastructure.database.repair_ledger import RepairLedgerRunner
from monika.infrastructure.database.session_db_wal import SessionDbWal
from monika.infrastructure.database.sqlite_wal import (
    SQLITE_PRAGMA_STATEMENTS,
    apply_sqlite_pragmas_sync,
    get_default_harness_db_path,
    migrate_legacy_sqlite_file,
)
from monika.infrastructure.graph.checkpointers.sqlite_checkpointer import SqliteCheckpointSaver


def test_adr004_canonical_paths_and_migration(tmp_path, monkeypatch):
    data_root = tmp_path / "data"
    monkeypatch.setenv("MONIKA_DATA_DIR", str(data_root))

    state_dir = get_state_dir()
    assert state_dir == (data_root / "state").resolve()
    assert get_session_db_path() == (state_dir / "session_db.sqlite").resolve()
    assert get_checkpoints_db_path() == (state_dir / "checkpoints.sqlite").resolve()
    assert get_harness_state_db_path() == (state_dir / "harness_state.db").resolve()
    assert get_default_harness_db_path() == (state_dir / "harness_state.db").resolve()

    legacy = tmp_path / "legacy.db"
    with sqlite3.connect(legacy) as conn:
        conn.execute("CREATE TABLE t (x INTEGER)")
        conn.execute("INSERT INTO t VALUES (42)")
        conn.commit()

    target = state_dir / "harness_state.db"
    migrated = migrate_legacy_sqlite_file(target, [legacy])
    assert migrated == target
    assert target.exists()
    with sqlite3.connect(target) as conn:
        assert conn.execute("SELECT x FROM t").fetchone() == (42,)


def test_sqlite_pragmas_sync_and_statements(tmp_path):
    assert "PRAGMA foreign_keys=ON" in SQLITE_PRAGMA_STATEMENTS
    db_file = tmp_path / "pragmas.db"
    with sqlite3.connect(db_file) as conn:
        apply_sqlite_pragmas_sync(conn)
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"


def test_repair_ledger_preserves_static_lockfile_and_fts5_standalone(tmp_path):
    db_path = tmp_path / "sessions.db"
    wal = SessionDbWal(db_path=db_path)
    lock_file = Path(f"{db_path}.lock")
    lock_file.write_text("active-lock", encoding="utf-8")

    ledger = RepairLedgerRunner(wal)
    removed = ledger.cleanup_stale_lockfiles(max_age_seconds=0.0)
    assert removed == 0
    assert lock_file.exists()

    # Fts5SessionSearch must preserve standalone message indexing without requiring session_messages rows
    search = Fts5SessionSearch(wal.get_connection())
    search.index_message(row_id=1, session_id="sess-1", role="assistant", content="黄金突破 resistance 2650")
    tokens = tokenize_cjk_bigram("黄金突破")
    assert "黄金" in tokens
    hits = search.search("黄金")
    assert len(hits) >= 1
    assert hits[0]["session_id"] == "sess-1"
    wal.close()


@pytest.mark.asyncio
async def test_reset_paper_history_preserves_kill_switch_in_system_config(tmp_path):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with maker() as session:
        session.add_all(
            [
                SystemConfig(key="kill_switch", value="true"),
                SystemConfig(key="trading_paused", value="true"),
                PaperTradeRecord(
                    symbol="XAUUSD",
                    direction="BUY",
                    entry_price=2600.0,
                    stop_loss=2580.0,
                    take_profit=2640.0,
                ),
            ]
        )
        await session.commit()

        await reset_paper_trading_history(
            session=session,
            backup_dir=str(tmp_path / "backups"),
            unlock_all=True,
        )

        kill_row = (await session.execute(select(SystemConfig).where(SystemConfig.key == "kill_switch"))).scalar_one()
        pause_row = (
            await session.execute(select(SystemConfig).where(SystemConfig.key == "trading_paused"))
        ).scalar_one_or_none()
        assert kill_row.value == "true"
        assert pause_row is None or pause_row.value == "false"

    await engine.dispose()


def test_db_engine_reinitializes_cleanly_across_event_loops(tmp_path, monkeypatch):
    db_file = tmp_path / "loop_switch.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file.as_posix()}")

    async def _run_in_loop(val: str) -> str:
        eng = db_mod.get_engine()
        async with eng.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        maker = async_sessionmaker(bind=eng, class_=AsyncSession, expire_on_commit=False)
        async with maker() as session:
            await SystemConfig.upsert(session, key="loop_probe", value=val)
            await session.commit()
            row = (await session.execute(select(SystemConfig).where(SystemConfig.key == "loop_probe"))).scalar_one()
            return str(row.value)

    try:
        assert asyncio.run(_run_in_loop("first")) == "first"
        assert asyncio.run(_run_in_loop("second")) == "second"
    finally:
        asyncio.run(db_mod.close_db())


def test_sqlite_checkpointer_db_before_memory_and_load_limit(tmp_path, monkeypatch):
    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path / "data"))
    assert get_data_dir() == (tmp_path / "data").resolve()

    ckpt_path = tmp_path / "data" / "state" / "checkpoints.sqlite"
    saver = SqliteCheckpointSaver(db_path=str(ckpt_path), load_limit=2)
    assert saver.load_limit == 2

    for i in range(4):
        cfg = {"configurable": {"thread_id": f"thr-{i}", "checkpoint_ns": ""}}
        saver.put(cfg, {"v": 1, "id": f"c-{i}", "ts": f"2026-11-19T12:0{i}:00Z", "channel_values": {}}, {}, {})

    # DB failure must abort before in-memory state is mutated
    def _fail_persist(*_a, **_kw):
        raise sqlite3.OperationalError("simulated disk full")

    monkeypatch.setattr(saver, "_persist_checkpoint_sync", _fail_persist)
    with pytest.raises(sqlite3.OperationalError, match="disk full"):
        saver.put(
            {"configurable": {"thread_id": "thr-fail", "checkpoint_ns": ""}},
            {"v": 1, "id": "c-fail", "ts": "2026-11-19T12:09:00Z", "channel_values": {}},
            {},
            {},
        )
    assert "thr-fail" not in saver.storage

    # Re-open with load_limit=2: only latest 2 threads should warm into memory cache
    saver2 = SqliteCheckpointSaver(db_path=str(ckpt_path), load_limit=2)
    assert len(saver2.storage) == 2
    assert "thr-3" in saver2.storage
    assert "thr-2" in saver2.storage
