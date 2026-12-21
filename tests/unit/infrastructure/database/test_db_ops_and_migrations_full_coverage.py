"""Comprehensive SQLite & migration branch coverage for DB maintenance, WAL, search, telemetry, and Alembic."""

from __future__ import annotations

from contextlib import closing, redirect_stdout
from datetime import UTC, datetime, timedelta
import importlib.util
import io
import os
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
import pytest
import sqlalchemy as sa
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from monika.infrastructure.database import (
    _cleanup_maintenance,
    backup,
    cleanup,
    db as db_mod,
    sqlite_wal,
    telemetry_sinks,
)
from monika.infrastructure.database.fts5_cjk import Fts5SessionSearch, sanitize_fts5_term, tokenize_cjk_bigram
from monika.infrastructure.database.models import (
    ActivityLog,
    AssetAnalysis,
    Base,
    ConfluenceFactorOutcome,
    DecisionReflection,
    IdempotencyInFlight,
    MT5Signal,
    NewsItem,
    PaperTradeRecord,
    Position,
    RiskState,
    SystemConfig,
    TradeOutcome,
    TradePlan,
    TradePlanLeg,
)
from monika.infrastructure.database.repair_ledger import RepairLedgerRunner
from monika.infrastructure.database.session_db_wal import (
    SessionDbReadPool,
    SessionDbWal,
    check_fd_headroom,
    close_session_db_wal,
    get_session_db_wal,
)
from monika.infrastructure.database.session_lifecycle import SessionLifecycleManager, derive_session_title


def _repo_root() -> Path:
    return next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())


def _load_initial_migration() -> Any:
    mig_path = (
        _repo_root()
        / "src"
        / "monika"
        / "infrastructure"
        / "database"
        / "migrations"
        / "versions"
        / "0001_initial_schema.py"
    )
    spec = importlib.util.spec_from_file_location("m0001_full_cov", mig_path)
    assert spec is not None and spec.loader is not None
    mod: Any = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# backup.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_backup_sqlite_pg_and_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path))

    res_off = await backup.create_backup({"database": {"backup": {"enabled": False}}}, force=False)
    assert res_off["skipped"] is True

    monkeypatch.setenv("DATABASE_URL", "")
    res_no_url = await backup.create_backup({"database": {"backup": {"enabled": True}}}, force=True)
    assert "error" in res_no_url

    missing_db = tmp_path / "does_not_exist.db"
    res_missing = await backup.create_backup(
        {
            "database": {
                "url": f"sqlite+aiosqlite:///{missing_db.as_posix()}",
                "backup": {"enabled": True, "backup_dir": str(tmp_path / "b")},
            }
        },
        force=True,
    )
    assert "not found" in res_missing["error"]

    src_db = tmp_path / "live.db"
    with closing(sqlite3.connect(src_db)) as conn:
        conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY)")
        conn.execute("INSERT INTO t VALUES (1)")
        conn.commit()
    db_url = f"sqlite+aiosqlite:///{src_db.as_posix()}"

    b_dir = tmp_path / "bkp"
    b_dir.mkdir()
    for i in range(4):
        (b_dir / f"trading_agent_2025010{i}_000000.db.gz").write_bytes(b"old")

    res_ok = await backup.create_backup(
        {"database": {"url": db_url, "backup": {"enabled": True, "backup_dir": str(b_dir), "keep_last_n": 2}}},
        force=False,
    )
    assert res_ok["success"] is True and Path(res_ok["backup_file"]).is_file()
    assert len(list(b_dir.glob("trading_agent_*.db.gz"))) <= 2

    with patch("shutil.copyfileobj", side_effect=OSError("disk full")):
        res_cp_err = await backup.create_backup(
            {"database": {"url": db_url, "backup": {"enabled": True, "backup_dir": str(b_dir)}}},
            force=True,
        )
        assert "error" in res_cp_err

    assert "error" in await backup.create_backup(
        {"database": {"url": "postgresql://bad-url-without-at", "backup": {"enabled": True, "backup_dir": str(b_dir)}}},
        force=True,
    )

    pg_cfg = {
        "database": {
            "url": "postgresql://u:p@localhost:5432/monika",
            "backup": {"enabled": True, "backup_dir": str(b_dir), "keep_last_n": 2},
        }
    }

    async def _raise_fnf(*_a: Any, **_kw: Any) -> Any:
        raise FileNotFoundError("no pg_dump")

    async def _fail_rc(*_a: Any, **_kw: Any) -> tuple[int, str, str]:
        return 1, "", "pg fail"

    async def _raise_timeout(*_a: Any, **_kw: Any) -> Any:
        raise TimeoutError("timed out")

    async def _ok_dump(*_a: Any, **_kw: Any) -> tuple[int, str, str]:
        return 0, "-- ok\n", ""

    monkeypatch.setattr("monika.core.platform.safe_subprocess_run", _raise_fnf)
    assert (await backup.create_backup(pg_cfg, force=True)).get("skipped") is True

    monkeypatch.setattr("monika.core.platform.safe_subprocess_run", _fail_rc)
    assert "error" in await backup.create_backup(pg_cfg, force=True)

    monkeypatch.setattr("monika.core.platform.safe_subprocess_run", _raise_timeout)
    assert "timed out" in (await backup.create_backup(pg_cfg, force=True))["error"]

    for i in range(4):
        (b_dir / f"trading_agent_2025010{i}_000000.sql.gz").write_bytes(b"sql")
    monkeypatch.setattr("monika.core.platform.safe_subprocess_run", _ok_dump)
    res_pg_ok = await backup.create_backup(pg_cfg, force=True)
    assert res_pg_ok["success"] is True and Path(res_pg_ok["backup_file"]).is_file()


# ---------------------------------------------------------------------------
# cleanup.py & _cleanup_maintenance.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cleanup_and_maintenance_full_branches(
    db_session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path))

    old_ts = datetime.now(UTC) - timedelta(days=200)
    for i in range(3):
        db_session.add(ActivityLog(category="system", description=f"old_{i}", actor="system", timestamp=old_ts))
    db_session.add(
        IdempotencyInFlight(
            idempotency_key="ik_old",
            symbol="EURUSD",
            action="BUY",
            status="done",
            payload_hash="h",
            expires_at=old_ts,
        )
    )
    await db_session.commit()

    assert (
        await cleanup._chunked_delete(
            db_session, ActivityLog, ActivityLog.timestamp < datetime.now(UTC) - timedelta(days=10), chunk_size=2
        )
        == 3
    )
    assert (
        await cleanup._chunked_delete(
            db_session, IdempotencyInFlight, IdempotencyInFlight.expires_at < datetime.now(UTC) - timedelta(days=10)
        )
        >= 1
    )

    with patch("monika.core.primitives.clock.is_simulated", return_value=True):
        assert await cleanup.cleanup_old_data(db_session, {"retention": {}}) is None

    db_session.add(SystemConfig(key="autopsy_old_1", value="v", updated_at=old_ts))
    db_session.add(NewsItem(source="s", title="t", url="https://u/1", published_at=old_ts, fetched_at=old_ts))
    await db_session.commit()

    with patch("monika.core.primitives.clock.is_simulated", return_value=False):
        res_clean = await cleanup.cleanup_old_data(db_session, {"retention": {"news_days": 30, "ohclv_days": 30}})
        assert res_clean is None
        remaining_news = (await db_session.execute(sa.select(NewsItem))).scalars().all()
        assert remaining_news == []

    class _ErrSess:
        rolled_back = False

        async def execute(self, *_args: Any) -> Any:
            raise RuntimeError("cleanup boom")

        async def rollback(self) -> None:
            self.rolled_back = True

    err_sess: Any = _ErrSess()
    with patch("monika.core.primitives.clock.is_simulated", return_value=False):
        assert await cleanup.cleanup_old_data(err_sess, {"retention": {}}) is None
        assert err_sess.rolled_back is True


@pytest.mark.asyncio
async def test_maintenance_and_reset_paper_trading_full_branches(
    db_session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path))

    class _BadUrlEngine:
        url = "sqlite+aiosqlite:///broken.db"

        def connect(self) -> Any:
            raise RuntimeError("conn err")

    bad_eng: Any = _BadUrlEngine()
    res_bad = await _cleanup_maintenance.run_post_cleanup_maintenance(bad_eng, force=True)
    assert res_bad["status"] == "failed"

    maint_db = tmp_path / "maint.db"
    real_eng = create_async_engine(f"sqlite+aiosqlite:///{maint_db.as_posix()}")
    try:
        async with real_eng.begin() as conn:
            await conn.execute(text("CREATE TABLE m (id INTEGER PRIMARY KEY)"))
        res_m = await _cleanup_maintenance.run_post_cleanup_maintenance(real_eng, force=True)
        assert res_m["status"] == "ok" and res_m["operations"]
    finally:
        await real_eng.dispose()

    class _SqliteOptimizeFailConn:
        dialect = SimpleNamespace(name="sqlite")

        async def execution_options(self, **_kw: Any) -> "_SqliteOptimizeFailConn":
            return self

        async def execute(self, *_a: Any, **_kw: Any) -> Any:
            raise RuntimeError("pragma fail")

        async def __aenter__(self) -> "_SqliteOptimizeFailConn":
            return self

        async def __aexit__(self, *_a: Any) -> bool:
            return False

    class _SqliteOptErrEngine:
        def connect(self) -> _SqliteOptimizeFailConn:
            return _SqliteOptimizeFailConn()

    opt_err_eng: Any = _SqliteOptErrEngine()
    res_opt_err = await _cleanup_maintenance.run_post_cleanup_maintenance(opt_err_eng, force=True)
    assert any(op.startswith("SKIP sqlite optimize:") for op in res_opt_err["operations"])

    aa = AssetAnalysis(symbol="EURUSD", decision="buy", confidence=0.8)
    db_session.add(aa)
    await db_session.flush()

    pt1 = PaperTradeRecord(
        symbol="EURUSD", direction="buy", entry_price=1.1, stop_loss=1.0, take_profit=1.2, analysis_id=aa.id
    )
    pt2 = PaperTradeRecord(
        symbol="GBPUSD", direction="sell", entry_price=1.2, stop_loss=1.3, take_profit=1.1, analysis_id=None
    )
    db_session.add_all([pt1, pt2])
    await db_session.flush()

    pos1 = Position(
        symbol="EURUSD", direction="buy", volume=0.1, entry_price=1.1, is_paper=True, mt5_ticket=9001, analysis_id=aa.id
    )
    pos2 = Position(
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.1,
        status="closed",
        is_paper=True,
        mt5_ticket=9002,
        analysis_id=aa.id,
    )
    db_session.add_all([pos1, pos2])
    await db_session.flush()

    plan = TradePlan(
        analysis_id=aa.id,
        symbol="EURUSD",
        direction="buy",
        status="PENDING_PROBE",
        entry_price=1.1,
        stop_loss=1.0,
        take_profit=1.2,
    )
    db_session.add(plan)
    await db_session.flush()

    db_session.add_all(
        [
            MT5Signal(symbol="EURUSD", action="BUY", mt5_ticket=9001, asset_analysis_id=aa.id),
            DecisionReflection(symbol="EURUSD", decision="buy", confidence=0.8, analysis_id=aa.id, position_id=pos1.id),
            ConfluenceFactorOutcome(
                paper_trade_id=pt1.id, symbol="EURUSD", factor_name="fvg", was_present=True, trade_outcome="tp_hit"
            ),
            TradeOutcome(symbol="EURUSD", direction="buy", position_id=pos1.id),
            TradePlanLeg(
                plan_id=plan.id,
                leg_type="probe",
                volume=0.05,
                target_entry=1.1,
                stop_loss=1.0,
                take_profit=1.2,
                position_id=pos1.id,
            ),
            SystemConfig(key="autopsy_1", value="v"),
            SystemConfig(key="position_exit_review_last_1", value="v"),
            SystemConfig(key="flash_crash_blocked_EURUSD", value="true"),
            SystemConfig(key="suspended_symbols", value='["EURUSD"]'),
            SystemConfig(key="adaptive_threshold_EURUSD", value='{"adjustment": 0.5}'),
            SystemConfig(key="adaptive_threshold_BAD", value="{corrupt"),
            SystemConfig(key="trading_paused", value="true"),
            RiskState(date=datetime.now(UTC), trading_paused=True, reason="loss streak"),
        ]
    )
    await db_session.commit()

    res_reset = await _cleanup_maintenance.reset_paper_trading_history(
        db_session, create_backup=True, backup_dir=None, unlock_all=True
    )
    assert res_reset["status"] == "success"
    assert res_reset["backup_file"] is not None and Path(res_reset["backup_file"]).is_file()
    assert res_reset["trading_unpaused"] is True

    res_min = await _cleanup_maintenance.reset_paper_trading_history(db_session, create_backup=False, unlock_all=False)
    assert res_min["status"] == "success" and res_min["backup_file"] is None

    class _BrokenResetSess:
        rolled = False

        async def execute(self, *_a: Any) -> Any:
            raise RuntimeError("reset fail")

        async def rollback(self) -> None:
            self.rolled = True

    broken_rs: Any = _BrokenResetSess()
    with pytest.raises(RuntimeError, match="reset fail"):
        await _cleanup_maintenance.reset_paper_trading_history(broken_rs)
    assert broken_rs.rolled is True


# ---------------------------------------------------------------------------
# fts5_cjk.py, repair_ledger.py, session_db_wal.py, session_lifecycle.py, sqlite_wal.py
# ---------------------------------------------------------------------------


def test_fts5_repair_wal_and_lifecycle_full_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TEST_DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path))

    assert sanitize_fts5_term('hello "world"*') == "hello world"
    assert tokenize_cjk_bigram("") == ""
    assert tokenize_cjk_bigram("a!b") == "a b"
    assert "東京 京都" in tokenize_cjk_bigram("東京都")
    assert "金" in tokenize_cjk_bigram("金")
    assert "EURUSD 東京" in tokenize_cjk_bigram("EURUSD東京")

    with monkeypatch.context() as mp_lin:
        mp_lin.setattr(sys, "platform", "linux")
        fake_res: Any = SimpleNamespace(RLIMIT_NOFILE=7, getrlimit=lambda _r: (100, 100))
        orig_res = sys.modules.get("resource")
        sys.modules.__setitem__("resource", fake_res)
        try:
            orig_listdir = os.listdir
            with patch("os.listdir", side_effect=lambda p: ["0", "1"] if p == "/proc/self/fd" else orig_listdir(p)):
                assert check_fd_headroom(reserve=10) is True
            with patch("os.listdir", side_effect=OSError("no proc")):
                assert check_fd_headroom() is True
        finally:
            if orig_res is None:
                sys.modules.pop("resource", None)
            else:
                sys.modules.__setitem__("resource", orig_res)

    with monkeypatch.context() as mp_win:
        mp_win.setattr(sys, "platform", "win32")
        assert check_fd_headroom() is True

    wal_path = tmp_path / "harness_sessions.db"
    monkeypatch.setenv("MONIKA_HARNESS_DB", str(wal_path))
    close_session_db_wal()
    wal = get_session_db_wal()
    try:
        assert get_session_db_wal() is wal
        wal.create_or_touch_session("s1", title="Root")
        msg_id = wal.append_message("s1", role="user", content="hello world 東京 market analysis", turn_ordinal=1)
        wal.append_message("s1", role="assistant", content='{"id": "call_orphan_1"}', turn_ordinal=2)
        wal.append_message("s1", role="assistant", content="```python\nunclosed fence", turn_ordinal=3)
        wal.record_tool_execution("s1", turn_ordinal=2, tool_name="calc", arguments={"x": 1}, output="ok")
        assert wal.get_tool_records("s1", turn_ordinal=2)
        assert wal.get_tool_records("s1")

        with pytest.raises(ValueError, match="Invalid"):
            wal.wal_checkpoint("INVALID")
        wal.wal_checkpoint("PASSIVE")

        vac_dest = tmp_path / "vac_copy.db"
        vac_dest.write_text("stale", encoding="utf-8")
        wal.vacuum_into(vac_dest)
        assert vac_dest.is_file()

        no_pool_wal = SessionDbWal(db_path=tmp_path / "no_pool.db", enable_read_pool=False)
        try:
            with no_pool_wal.acquire_reader() as r_conn:
                assert r_conn.execute("SELECT 1").fetchone()[0] == 1
        finally:
            no_pool_wal.close()

        wal.get_connection().close()
        assert wal.get_session("s1") is not None

        fts = Fts5SessionSearch(wal.get_connection())
        fts.index_message(msg_id, "s1", "user", "hello world 東京 market analysis")
        fts.index_message(msg_id + 99, "s1", "user", "")
        assert fts.reindex_all_messages() >= 1
        assert fts.search("hello", session_id="s1")
        assert fts.search("東京")
        assert fts.search("") == []

        # Keep FTS table intact during RepairLedger + SessionLifecycleManager writes
        lock_file = wal.lock_path
        lock_file.write_text("stale", encoding="utf-8")
        old_mtime = datetime.now(UTC).timestamp() - 3600
        os.utime(lock_file, (old_mtime, old_mtime))

        ledger = RepairLedgerRunner(wal)
        assert ledger.cleanup_stale_lockfiles(max_age_seconds=10.0) == 0
        assert ledger.detect_and_repair_orphaned_tool_calls(session_id="s1") >= 1
        wal.create_or_touch_session("s2")
        wal.append_message("s2", "assistant", '{"id": "toolu_s2"}', 1)
        assert ledger.detect_and_repair_orphaned_tool_calls() >= 1
        assert ledger.repair_scratchpad_artifacts(session_id="s1") >= 1
        summary = ledger.run_all_repairs()
        assert "orphaned_tools_repaired" in summary
        assert len(ledger.get_repair_history()) >= 1

        slm = SessionLifecycleManager(wal)
        assert derive_session_title([]) == "New Agent Session"
        assert len(derive_session_title([{"role": "user", "content": "Line1\nLine2 " + ("x" * 100)}])) <= 64

        with pytest.raises(ValueError, match="not found"):
            slm.fork_session("missing_sess")
        fork_id = slm.fork_session("s1", up_to_turn=2)
        lineage = slm.get_session_lineage(fork_id)
        assert [x["session_id"] for x in lineage] == [fork_id, "s1"]
        slm.mark_session_closed(fork_id, reason="done")

        with pytest.raises(ValueError, match="not found"):
            slm.rewind_session("missing", target_turn=1)
        rewound = slm.rewind_session(fork_id, target_turn=1, preserve_carrier=True)
        assert rewound >= 1

        exported = slm.export_session_json(fork_id)
        exported["session"]["metadata_json"] = "{corrupt"
        exported["tool_records"] = [
            {"turn_ordinal": 1, "tool_name": "t", "arguments_json": {"a": 1}, "status": "ok"},
            {"turn_ordinal": 1, "tool_name": "t2", "arguments_json": None, "status": "ok"},
        ]
        imported_id = slm.import_session_json(exported, override_session_id="imported_1")
        assert wal.get_session(imported_id) is not None

        fallback_imp_id = slm.import_session_json({"schema_version": 999})
        assert wal.get_session(fallback_imp_id) is not None

        # Trigger FTS5 fallback LIKE search cleanly after all inserts finished
        conn = wal.get_connection()
        for trig in (
            "trg_session_messages_fts_ad",
            "trg_session_messages_fts_ai",
            "trg_session_messages_fts_au",
        ):
            conn.execute(f"DROP TRIGGER IF EXISTS {trig};")
        conn.execute("DROP TABLE session_messages_fts;")
        assert fts.search("hello", session_id="s1")
        assert fts.search("hello")
    finally:
        close_session_db_wal()

    pool = SessionDbReadPool(tmp_path / "pool_test.db", max_connections=1)
    try:
        with pool.acquire_reader():
            with pytest.raises(TimeoutError):
                with pool.acquire_reader(timeout=0.01):
                    pass
    finally:
        pool.close()
    with pytest.raises(RuntimeError, match="closed"):
        with pool.acquire_reader():
            pass

    target_legacy = tmp_path / "new_wal.db"
    src_legacy = tmp_path / "old_wal.db"
    with closing(sqlite3.connect(src_legacy)) as c:
        c.execute("CREATE TABLE a (x INT)")
        c.commit()
    assert sqlite_wal.migrate_legacy_sqlite_file(target_legacy, [src_legacy]) == target_legacy
    assert sqlite_wal.migrate_legacy_sqlite_file(target_legacy, [src_legacy]) == target_legacy
    assert sqlite_wal.migrate_legacy_sqlite_file(tmp_path / "same.db", [tmp_path / "same.db"]) == tmp_path / "same.db"

    bad_target = tmp_path / "fail_mig.db"
    with patch("shutil.copy2", side_effect=OSError("copy denied")):
        sqlite_wal.migrate_legacy_sqlite_file(bad_target, [src_legacy])

    with closing(sqlite_wal.open_wal_connection(target_legacy)) as wconn:
        sqlite_wal.ensure_harness_wal_schema(wconn)
    assert sqlite_wal.shrink_memory_sync(target_legacy) is True
    assert sqlite_wal.shrink_memory_sync(tmp_path / "nonexistent.db") is False
    assert isinstance(sqlite_wal.get_default_harness_db_path(), Path)


@pytest.mark.asyncio
async def test_sqlite_wal_async_shrink_and_telemetry_sinks_full_branches(
    db_session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path))
    wal_p = tmp_path / "shrink_async.db"
    with closing(sqlite3.connect(wal_p)) as c:
        c.execute("CREATE TABLE z (id INT)")
        c.commit()
    assert await sqlite_wal.shrink_memory(wal_p) is True

    sink = telemetry_sinks.DbTelemetrySink()
    await sink.persist_activity("unknown_cat", "desc", "actor", session=db_session)
    await sink.persist_activity_bulk([], session=db_session)
    await sink.persist_activity_bulk(
        [{"category": "trading", "description": "msg", "actor": "sys"}],
        session=db_session,
    )
    await sink.persist_spans([])
    await db_session.commit()

    row = (await db_session.execute(sa.select(ActivityLog).where(ActivityLog.description == "desc"))).scalar_one()
    assert row.category == "system"

    # Point module db engine to disposable tmp_path SQLite for persist_spans & no-session persist_activity paths
    sink_db = tmp_path / "sink_events.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{sink_db.as_posix()}")
    await db_mod.close_db()
    try:
        eng = db_mod.get_engine()
        async with eng.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        await sink.persist_activity("trading", "no_sess_act", "sys")
        await sink.persist_activity_bulk([{"category": "unknown", "description": "bulk_no_sess", "actor": "sys"}])
        await sink.persist_spans(
            [
                {
                    "trace_id": "t1",
                    "span_id": "s1",
                    "parent_span_id": None,
                    "name": "op",
                    "start_time": 1.0,
                    "end_time": 2.0,
                    "status": "OK",
                    "attributes": {"k": "v"},
                }
            ]
        )

        batched = telemetry_sinks.BatchedTelemetrySink(flush_interval_seconds=60.0, max_queue_size=2)
        batched.start()
        try:
            for i in range(4):
                await batched.persist_activity("trading", f"b_{i}", "sys")
            flushed = await batched.flush()
            assert flushed <= 2
            assert await batched.flush() == 0
        finally:
            await batched.stop()
    finally:
        await db_mod.close_db()

    batched_global = telemetry_sinks.enable_batched_telemetry(flush_interval_seconds=60.0)
    assert batched_global is not None
    await telemetry_sinks.disable_batched_telemetry()


# ---------------------------------------------------------------------------
# migrations/env.py & 0001_initial_schema.py downgrade/offline PG branches
# ---------------------------------------------------------------------------


def test_migrations_env_and_initial_schema_downgrade_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _repo_root()
    cfg = Config(str(repo / "alembic.ini"))
    cfg.set_main_option("script_location", str(repo / "src" / "monika" / "infrastructure" / "database" / "migrations"))
    cfg.attributes["configure_logger"] = False

    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql://u:p@localhost:5432/monika")
    pg_out = io.StringIO()
    cfg_pg = Config(str(repo / "alembic.ini"))
    cfg_pg.set_main_option(
        "script_location", str(repo / "src" / "monika" / "infrastructure" / "database" / "migrations")
    )
    cfg_pg.attributes["configure_logger"] = False
    with redirect_stdout(pg_out):
        command.upgrade(cfg_pg, "head", sql=True)
        command.downgrade(cfg_pg, "head:base", sql=True)
    ddl_sql = pg_out.getvalue()
    assert "ALTER TABLE alembic_version" in ddl_sql
    assert "DROP TABLE" in ddl_sql

    online_db = tmp_path / "alembic_online.db"
    monkeypatch.setenv("TEST_DATABASE_URL", f"sqlite:///{online_db.as_posix()}")
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")

    mig = _load_initial_migration()
    empty_engine = sa.create_engine(f"sqlite:///{(tmp_path / 'empty_down.db').as_posix()}")
    try:
        with empty_engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                mig.downgrade()
    finally:
        empty_engine.dispose()

    no_idx_db = tmp_path / "no_idx_down.db"
    no_idx_engine = sa.create_engine(f"sqlite:///{no_idx_db.as_posix()}")
    try:
        with no_idx_engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                mig.upgrade()
                idx_rows = conn.execute(
                    text("SELECT name FROM sqlite_master WHERE type='index' AND sql IS NOT NULL")
                ).fetchall()
                for (idx_name,) in idx_rows:
                    conn.execute(text(f'DROP INDEX IF EXISTS "{idx_name}"'))
                mig.downgrade()
                remaining = conn.execute(text("SELECT name FROM sqlite_master WHERE type='table'")).fetchall()
                assert remaining == []
    finally:
        no_idx_engine.dispose()
