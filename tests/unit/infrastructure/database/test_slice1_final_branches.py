"""Final targeted tests closing the remaining Slice 1 branches to 100.0% stmt+branch."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, closing
from datetime import UTC, datetime, timedelta
import importlib
import logging
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

from alembic.config import Config
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from monika.core.telemetry.sinks import get_telemetry_sink, set_telemetry_sink
from monika.infrastructure.data_ingestion.scrapers.models import CalendarEvent, ScrapedTweet
from monika.infrastructure.database import (
    adapters,
    backup,
    cleanup,
    cost_tracker as cost_mod,
    db as db_mod,
    safe_ops,
    sqlite_wal,
    telemetry_sinks,
)
from monika.infrastructure.database.domain_models import numeric_sync
from monika.infrastructure.database.fts5_cjk import Fts5SessionSearch
from monika.infrastructure.database.models import (
    AssetAnalysis,
    EconomicCalendar,
    SystemConfig,
    TokenUsageLog,
    Trade,
    UserMarketIntel,
)
from monika.infrastructure.database.repair_ledger import RepairLedger
from monika.infrastructure.database.session_db_wal import (
    SessionDbReadPool,
    SessionDbWal,
    check_fd_headroom,
    close_session_db_wal,
    get_session_db_wal,
)
import monika.infrastructure.database.session_db_wal as wal_mod
from monika.infrastructure.database.session_lifecycle import derive_session_title


def _repo_root() -> Path:
    return next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())


@pytest.mark.asyncio
async def test_domain_models_and_adapters_final_gaps(
    db_session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # analysis.py lines 192 & 205-208
    aa = AssetAnalysis(symbol="EURUSD")
    aa_any: Any = aa
    aa_any.entry_zone = {"price": 1.09}
    aa.entry_price = 1.095
    assert aa.entry_price == pytest.approx(1.095)
    bad_val: Any = "not_a_float"
    aa.entry_price = bad_val

    # memory.py default kwargs path (else branch after kwargs refactor)
    umi = UserMarketIntel(title="Default", summary="No explicit id")
    assert umi.telegram_user_id == "0"

    # system.py SystemConfig.upsert fallback lines 250-270 when scalar_one_or_none is None & attrs fail
    class _ReadOnlyCfg:
        @property
        def value(self) -> str:
            return "x"

        @value.setter
        def value(self, _v: str) -> None:
            raise AttributeError("ro")

        @property
        def description(self) -> str:
            return "d"

        @description.setter
        def description(self, _d: str) -> None:
            raise AttributeError("ro")

    class _WeirdUpsertSession:
        def __init__(self, scalar_one_ok: bool) -> None:
            self.bind = db_session.get_bind()
            self._ok = scalar_one_ok

        async def execute(self, _stmt: Any) -> Any:
            if self._ok:
                return SimpleNamespace(scalar_one_or_none=lambda: None, scalar_one=lambda: _ReadOnlyCfg())

            def _boom() -> Any:
                raise RuntimeError("no row")

            return SimpleNamespace(scalar_one_or_none=lambda: None, scalar_one=_boom)

    ws1: Any = _WeirdUpsertSession(scalar_one_ok=True)
    res1 = await SystemConfig.upsert(ws1, "k1", "v1", "desc1")
    assert res1 is not None
    ws2: Any = _WeirdUpsertSession(scalar_one_ok=False)
    res2 = await SystemConfig.upsert(ws2, "k2", "v2", "desc2")
    assert res2.key == "k2"

    # numeric_sync.py: nan *_num on new instance (162), missing attr in dirty sync (175), mirrored_update_columns *_num-only (266-267)
    tr_nan = Trade(
        symbol="GBPUSD",
        direction="buy",
        entry_price=1.25,
        volume=0.1,
        status="open",
        pnl=2.0,
        pnl_num=float("nan"),
    )
    db_session.add(tr_nan)
    await db_session.flush()
    assert tr_nan.pnl_num is None

    with patch(
        "monika.infrastructure.database.domain_models.numeric_sync.instance_state",
        return_value=SimpleNamespace(attrs={}),
    ):
        numeric_sync._sync_dirty_instance(tr_nan, "trades", numeric_sync.NUMERIC_MIRROR_REGISTRY["trades"])

    cols_ext = numeric_sync.mirrored_update_columns(Trade, ["entry_price_num"])
    assert "entry_price" in cols_ext

    # adapters.py: bulk calendar wrong-day cand (287->285), same-day with existing actual (288->290),
    # small batch invalid time (292->327), duplicate update forecast & previous (339-343),
    # batch_save_tweets missing scalars/all on response (380->387, 383->387)
    base_dt = datetime.now(UTC).replace(hour=12, minute=0, second=0, microsecond=0)
    db_session.add_all(
        [
            EconomicCalendar(
                currency="USD",
                event_name="NFP",
                impact="High",
                event_time=base_dt - timedelta(hours=18),
                actual="100K",
                forecast="90K",
                previous="80K",
            ),
            EconomicCalendar(
                currency="USD",
                event_name="CPI",
                impact="High",
                event_time=base_dt,
                actual="3.0%",
                forecast="2.9%",
                previous="2.8%",
            ),
        ]
    )
    await db_session.commit()

    cal_batch = [
        CalendarEvent(
            time=base_dt.isoformat(),
            currency="USD",
            impact="High",
            event_name="NFP",
            actual="110K",
            forecast="105K",
            previous="100K",
        ),
        CalendarEvent(
            time=(base_dt + timedelta(hours=2)).isoformat(),
            currency="USD",
            impact="High",
            event_name="CPI",
            actual="3.1%",
            forecast="3.0%",
            previous="2.9%",
        ),
        CalendarEvent(
            time=base_dt.isoformat(),
            currency="EUR",
            impact="Medium",
            event_name="PMI",
            actual="50.0",
            forecast="49.5",
            previous="49.0",
        ),
    ]
    await adapters.batch_save_calendar(db_session, cal_batch)

    bad_time_ev = CalendarEvent(
        time="not-a-timestamp",
        currency="JPY",
        impact="High",
        event_name="BOJ Rate",
        actual="0.5%",
        forecast="0.5%",
        previous="0.25%",
    )
    await adapters.batch_save_calendar(db_session, [bad_time_ev])

    class _WeirdTweetSession:
        def __init__(self, result_obj: Any) -> None:
            self._res = result_obj
            self.added: list[Any] = []

        async def execute(self, _stmt: Any) -> Any:
            return self._res

        def add(self, item: Any) -> None:
            self.added.append(item)

        async def commit(self) -> None:
            return None

    t_list = [
        ScrapedTweet(id="t1", username="a", content="hello", timestamp=base_dt.isoformat(), url="https://x.com/1")
    ]
    ws_tw1: Any = _WeirdTweetSession(SimpleNamespace())
    ws_tw2: Any = _WeirdTweetSession(SimpleNamespace(scalars=lambda: SimpleNamespace()))
    assert await adapters.batch_save_tweets(ws_tw1, t_list) == 1
    assert await adapters.batch_save_tweets(ws_tw2, t_list) == 1

    # backup.py lines 60->63 & 88-89
    real_db = tmp_path / "bkp_src.db"
    with closing(sqlite3.connect(str(real_db))) as c:
        c.execute("CREATE TABLE t (id INTEGER)")
        c.commit()

    monkeypatch.setenv("DATABASE_URL", "")
    orig_unlink = Path.unlink

    def _fail_tmp_unlink(self: Path, missing_ok: bool = False) -> None:
        if self.suffix == ".db" and "backup" not in str(self):
            raise OSError("cannot unlink temp")
        orig_unlink(self, missing_ok=missing_ok)

    with (
        patch("monika.infrastructure.database.db.is_running_under_test_suite", return_value=False),
        patch("monika.infrastructure.database.db.get_tier", return_value="full"),
        patch(
            "monika.infrastructure.database.db.get_database_url",
            return_value=f"sqlite+aiosqlite:///{real_db.as_posix()}",
        ),
        patch(
            "monika.infrastructure.database.db.resolve_effective_database_url",
            return_value=f"sqlite+aiosqlite:///{real_db.as_posix()}",
        ),
        patch.object(Path, "unlink", _fail_tmp_unlink),
    ):
        res_bkp = await backup.create_backup(
            {
                "database": {
                    "url": "",
                    "backup": {"enabled": True, "backup_dir": str(tmp_path / "bkp"), "keep_last_n": 1},
                }
            }
        )
        assert "backup_file" in res_bkp

    # cleanup.py line 329 (disk checkpoint pruning branch)
    cp_path = tmp_path / "langgraph_cp.db"
    cp_path.write_bytes(b"")
    with (
        patch("monika.infrastructure.database.db.is_running_under_test_suite", return_value=False),
        patch("monika.core.paths.get_checkpoints_db_path", return_value=cp_path),
        patch(
            "monika.infrastructure.graph.checkpointers.sqlite_checkpointer.SqliteCheckpointSaver.aprune_disk_checkpoints",
            new=AsyncMock(return_value=0),
        ) as mocked_prune,
    ):
        await cleanup.cleanup_old_data(db_session, settings={"database": {"retention": {}}})
        assert mocked_prune.await_count == 1


@pytest.mark.asyncio
async def test_cost_tracker_and_safe_ops_final_gaps(db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    ct = cost_mod.CostTracker
    ct.invalidate_cache()

    # _extract_scalar fallback branches & provider token weird row paths (247-260, 314->313, 317-318)
    class _ScalarOnlyRes:
        def scalar(self) -> float:
            return 0.5

    class _BoomScalarRes:
        def scalar_one(self) -> float:
            raise RuntimeError("s1")

        def scalar(self) -> float:
            raise RuntimeError("s2")

    class _EmptyRes:
        pass

    class _WeirdBudgetSession:
        def __init__(self, mode: str) -> None:
            self._mode = mode

        async def execute(self, stmt: Any) -> Any:
            s = str(stmt).lower()
            if "system_config" in s:
                return SimpleNamespace(scalar_one_or_none=lambda: None)
            if "group by" in s:
                return SimpleNamespace(all=lambda: [("too_short",), ("anthropic", "bad_int")])
            if self._mode == "scalar_only":
                return _ScalarOnlyRes()
            if self._mode == "boom":
                return _BoomScalarRes()
            return _EmptyRes()

        async def commit(self) -> None:
            return None

    for mode in ("scalar_only", "boom", "empty"):
        ws: Any = _WeirdBudgetSession(mode)
        await ct.check_and_update_budget_status(ws, settings={"cost_tracking": {"enforce": False}}, bucket="trading")

    # None notifier for alerts (392->397), monthly exceeded (407->412), daily exceeded (443->478), weekly exceeded (452->478), 80-95 warning (487->492)
    db_session.add(
        TokenUsageLog(
            cycle_id="c_high",
            task_name="t",
            provider="anthropic",
            model_name="claude",
            input_tokens=500,
            output_tokens=500,
            total_tokens=1000,
            cost_estimate=0.85,
            timestamp=datetime.now(UTC),
        )
    )
    await db_session.commit()

    monkeypatch.setattr(cost_mod, "get_default_notifier", lambda: None)
    await ct.check_and_update_budget_status(
        db_session,
        settings={
            "cost_tracking": {
                "daily_anthropic_limit": 100,
                "daily_budget_usd": 100.0,
                "weekly_budget_usd": 100.0,
                "monthly_budget_usd": 1.0,
            }
        },
        bucket="trading",
    )
    await ct.check_and_update_budget_status(
        db_session,
        settings={"cost_tracking": {"daily_budget_usd": 100.0, "weekly_budget_usd": 100.0, "monthly_budget_usd": 0.5}},
        bucket="trading",
    )
    await ct.check_and_update_budget_status(
        db_session,
        settings={"cost_tracking": {"daily_budget_usd": 0.5, "weekly_budget_usd": 100.0, "monthly_budget_usd": 100.0}},
        bucket="trading",
    )
    await ct.check_and_update_budget_status(
        db_session,
        settings={"cost_tracking": {"daily_budget_usd": 100.0, "weekly_budget_usd": 0.5, "monthly_budget_usd": 100.0}},
        bucket="trading",
    )

    # send_warning exception (489-490)
    class _FailWarnNotifier:
        async def send_critical(self, _m: str) -> None:
            return None

        async def send_warning(self, _m: str) -> None:
            raise RuntimeError("warn fail")

    monkeypatch.setattr(cost_mod, "get_default_notifier", lambda: _FailWarnNotifier())
    await ct.check_and_update_budget_status(
        db_session,
        settings={"cost_tracking": {"daily_budget_usd": 100.0, "weekly_budget_usd": 100.0, "monthly_budget_usd": 1.0}},
        bucket="trading",
    )

    # Reloaded CostTracker: _cache_invalidated path (546), force_recheck/settings paths in is_budget_paused (607-614, 618->623, 625->628)
    reloaded = importlib.reload(cost_mod)
    reloaded.CostTracker.invalidate_cache()
    assert reloaded.CostTracker.is_budget_paused_cached("general") is False

    await db_session.execute(sa.delete(SystemConfig).where(SystemConfig.key == "budget_pause_general"))
    await db_session.commit()
    assert (
        await reloaded.CostTracker.is_budget_paused(db_session, settings={}, force_recheck=True, bucket="trading")
        is False
    )
    assert (
        await reloaded.CostTracker.is_budget_paused(db_session, settings=None, force_recheck=True, bucket="general")
        is False
    )

    reloaded.CostTracker._cached_pause_by_bucket.pop("trading", None)
    reloaded.CostTracker._cached_pause_state = None
    reloaded.CostTracker._cached_pause_time = datetime.now(UTC)
    assert (
        await reloaded.CostTracker.is_budget_paused(db_session, settings=None, force_recheck=False, bucket="trading")
        is False
    )

    reloaded.CostTracker._cached_pause_by_bucket.pop("trading", None)
    reloaded.CostTracker._cached_pause_state = True
    reloaded.CostTracker._cached_pause_time = datetime.now(UTC)
    assert (
        await reloaded.CostTracker.is_budget_paused(db_session, settings=None, force_recheck=False, bucket="trading")
        is True
    )

    # get_rolling_7day_cost JSON parse error path (697-698)
    await SystemConfig.upsert(db_session, "api_cost_tracking", "{broken_json")
    await db_session.commit()

    class _ErrTolSession:
        def __init__(self, inner: AsyncSession) -> None:
            self._inner = inner

        async def execute(self, stmt: Any) -> Any:
            if "token_usage_log" in str(stmt).lower():
                raise RuntimeError("tol down")
            return await self._inner.execute(stmt)

    err_tol: Any = _ErrTolSession(db_session)
    r7 = await reloaded.CostTracker.get_rolling_7day_cost(err_tol)
    assert r7["cost_7d"] == 0.0

    # safe_ops remaining branches: _safe_expunge_all no attr (30->exit), CancelledError with working rollback (89, 167),
    # PG safe_upsert & safe_bulk_upsert without extra_update_values (215->217, 300->302), fallback missing update_col (233->232)
    no_exp_sess: Any = SimpleNamespace()
    await safe_ops._safe_expunge_all(no_exp_sess)

    class _CancelGoodRollback:
        is_active = True

        async def rollback(self) -> None:
            return None

        async def commit(self) -> None:
            raise asyncio.CancelledError

        def expunge_all(self) -> None:
            return None

    cgr: Any = _CancelGoodRollback()

    async def _raise_cancel(_s: Any) -> None:
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await safe_ops.safe_db_op(cgr, _raise_cancel, nested=False)
    with pytest.raises(asyncio.CancelledError):
        await safe_ops.safe_commit(cgr, label="cancel_ok")

    class _PgExecSession:
        def __init__(self) -> None:
            self.bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))
            self.exec_calls = 0

        async def execute(self, _stmt: Any) -> Any:
            self.exec_calls += 1
            return SimpleNamespace()

    pg_s: Any = _PgExecSession()
    await safe_ops.safe_upsert(pg_s, SystemConfig, {"key": "k", "value": "v"}, ["key"], update_cols=["value"])
    await safe_ops.safe_bulk_upsert(pg_s, SystemConfig, [{"key": "k", "value": "v"}], ["key"], update_cols=["value"])
    assert pg_s.exec_calls == 2

    class _FallbackSess:
        def __init__(self, row_obj: Any) -> None:
            self.bind = SimpleNamespace(dialect=SimpleNamespace(name="other"))
            self._row = row_obj

        async def execute(self, _stmt: Any) -> Any:
            return SimpleNamespace(scalars=lambda: SimpleNamespace(first=lambda: self._row))

    fb_row = SystemConfig(key="x", value="old")
    fb_s: Any = _FallbackSess(fb_row)
    await safe_ops.safe_upsert(fb_s, SystemConfig, {"key": "x", "value": "new"}, ["key"], update_cols=["not_present"])
    assert fb_row.value == "old"


@pytest.mark.asyncio
async def test_db_wal_telemetry_env_final_gaps(
    db_session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = db_session
    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path))

    # db.py sync & async gaps
    proxy = db_mod._AsyncSessionLocalProxy()
    monkeypatch.setattr(db_mod, "AsyncSessionLocal", SimpleNamespace(custom_tag=42))
    assert proxy.custom_tag == 42
    monkeypatch.setattr(db_mod, "AsyncSessionLocal", proxy)
    await db_mod.close_db()
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{(tmp_path / 'p.db').as_posix()}")
    saved_db_mod = sys.modules.get("monika.infrastructure.database.db")
    try:
        sys.modules.pop("monika.infrastructure.database.db", None)
        with pytest.raises(AttributeError):
            _ = proxy.nonexistent_attr_xyz
    finally:
        if saved_db_mod is not None:
            sys.modules["monika.infrastructure.database.db"] = saved_db_mod
    await db_mod.close_db()

    # is_running_under_test_suite parent non-pytest loop (114->112)
    root_logger = logging.getLogger()
    saved_h = list(root_logger.handlers)
    root_logger.handlers.clear()
    try:
        with patch(
            "psutil.Process",
            return_value=SimpleNamespace(
                name=lambda: "python.exe", parents=lambda: [SimpleNamespace(name=lambda: "cmd.exe")]
            ),
        ):
            assert db_mod.is_running_under_test_suite() is False
    finally:
        root_logger.handlers[:] = saved_h

    # get_tier empty .monika_tier & unreadable .monika_tier (155->151, 157-158)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("MONIKA_TIER", raising=False)
    tier_file = tmp_path / ".monika_tier"
    tier_file.write_text("   ", encoding="utf-8")
    with patch("monika.core.config.settings.get_installation_tier", side_effect=RuntimeError("no")):
        assert db_mod.get_tier() == "trial"
        with patch.object(Path, "read_text", side_effect=OSError("bad")):
            assert db_mod.get_tier() == "trial"

    # outside-loop get_engine, get_sessionmaker, _get_write_lock cache hit (212-213, 333-334, 437->439)
    await db_mod.close_db()

    def _sync_outside_loop() -> None:
        _ = db_mod._get_write_lock()
        _ = db_mod._get_write_lock()
        with (
            patch("monika.core.config.settings.load_settings", side_effect=RuntimeError("no cfg")),
            patch("monika.infrastructure.database.db.create_async_engine", wraps=sa.ext.asyncio.create_async_engine),
        ):
            _ = db_mod.get_sessionmaker()

    await asyncio.to_thread(_sync_outside_loop)

    # Cross-loop get_sessionmaker with old_engine=None (339->345) & failing old dispose (337-347), then get_engine
    await db_mod.close_db()
    monkeypatch.setattr(db_mod, "engine", None)
    monkeypatch.setattr(db_mod, "_engine_loop", object())
    _ = db_mod.get_sessionmaker()
    await db_mod.close_db()

    fake_bad_old = SimpleNamespace(
        sync_engine=SimpleNamespace(dispose=lambda close=True: (_ for _ in ()).throw(RuntimeError("disp")))
    )
    monkeypatch.setattr(db_mod, "engine", fake_bad_old)
    monkeypatch.setattr(db_mod, "_engine_loop", object())
    _ = db_mod.get_sessionmaker()
    await db_mod.close_db()

    monkeypatch.setattr(db_mod, "engine", fake_bad_old)
    monkeypatch.setattr(db_mod, "_engine_loop", object())
    _ = db_mod.get_engine()
    await db_mod.close_db()

    # Non-sqlite/non-pg dialect URL branch (266->291)
    monkeypatch.setenv("DATABASE_URL", "mysql+aiomysql://u:p@localhost/db")
    with patch(
        "monika.infrastructure.database.db.create_async_engine",
        return_value=SimpleNamespace(url="mysql://db", dispose=AsyncMock()),
    ):
        _ = db_mod.get_engine()
    await db_mod.close_db()

    # SQLite connect hook immutable isolation_level + WARNING logger level in init_db & close_db (299-300, 366-368, 668)
    class _ImmutableConn:
        def __setattr__(self, name: str, val: Any) -> None:
            if name == "isolation_level":
                raise RuntimeError("immutable")
            super().__setattr__(name, val)

        def cursor(self) -> Any:
            return SimpleNamespace(execute=lambda _sql: None, fetchone=lambda: ("delete",), close=lambda: None)

        def create_function(self, *_a: Any, **_kw: Any) -> None:
            return None

    class _ImmutableWalConn(_ImmutableConn):
        def cursor(self) -> Any:
            return SimpleNamespace(execute=lambda _sql: None, fetchone=lambda: ("wal",), close=lambda: None)

    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{(tmp_path / 'hook.db').as_posix()}")
    ta_logger = logging.getLogger("TradingAgent")
    saved_lvl = ta_logger.level
    ta_logger.setLevel(logging.WARNING)
    monkeypatch.setenv("MONIKA_VERBOSE_LOGS", "0")
    prev_db_sink = get_telemetry_sink()
    set_telemetry_sink(telemetry_sinks.DbTelemetrySink())  # non-None before init_db -> 408->exit
    try:
        await db_mod.init_db()
        assert logging.getLogger("monika.infrastructure.database.db").level == logging.WARNING
        eng_hook = db_mod.get_engine()
        eng_hook.sync_engine.pool.dispatch.connect(_ImmutableConn(), object())
        eng_hook.sync_engine.pool.dispatch.connect(_ImmutableWalConn(), object())
    finally:
        await db_mod.close_db()
        ta_logger.setLevel(saved_lvl)
        if prev_db_sink is not None:
            set_telemetry_sink(prev_db_sink)

    # get_session CancelledError (476), rollback errors in get_session & get_write_session (482-483, 515-516)
    class _BrokenRollbackSess:
        async def connection(self, **_kw: Any) -> None:
            return None

        async def rollback(self) -> None:
            raise RuntimeError("rb fail")

        async def commit(self) -> None:
            raise RuntimeError("cm fail")

    @asynccontextmanager
    async def _bad_sm():
        yield _BrokenRollbackSess()

    class _FakeSmCallable:
        def __call__(self, *_a: Any, **_kw: Any) -> Any:
            return _bad_sm()

    monkeypatch.setattr(db_mod, "AsyncSessionLocal", _FakeSmCallable())
    with pytest.raises(asyncio.CancelledError):
        async with db_mod.get_session():
            raise asyncio.CancelledError
    with pytest.raises(RuntimeError, match="cm fail"):
        async with db_mod.get_write_session():
            pass

    @asynccontextmanager
    async def _bad_get_sess(**_kw: Any):
        yield _BrokenRollbackSess()

    with patch("monika.infrastructure.database.db.get_session", _bad_get_sess):
        monkeypatch.setattr(
            db_mod, "engine", SimpleNamespace(dialect=SimpleNamespace(name="sqlite"), dispose=AsyncMock())
        )
        with pytest.raises(RuntimeError, match="cm fail"):
            async with db_mod.get_write_session():
                pass
    await db_mod.close_db()

    # _ExecutionLocksDict inside running event loop (537->541, 543-544, 550->554, 553->563, 556-557)
    ed = db_mod._ExecutionLocksDict()
    loop_cur = asyncio.get_running_loop()
    ed[(loop_cur, 77)] = asyncio.Lock()
    ed[(object(), 88)] = asyncio.Lock()
    assert 77 in ed
    assert 88 in ed
    assert ed[77] is ed[(loop_cur, 77)]
    assert ed[88] is ed[(list(ed.keys())[1])]
    with pytest.raises(KeyError):
        _ = ed["missing_str"]

    # transactional_advisory_lock FileLockGuard failure via real FileLockGuard (637-640)
    monkeypatch.setattr(db_mod, "AsyncSessionLocal", proxy)
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{(tmp_path / 'adv.db').as_posix()}")
    await db_mod.init_db()
    async with db_mod.get_session(read_only=False) as real_s:
        with patch("monika.core.primitives.file_lock.FileLockGuard", side_effect=OSError("locked out")):
            async with db_mod.transactional_advisory_lock(real_s, "EURUSD") as acq:
                assert acq is False
    await db_mod.close_db()

    # session_lifecycle line 53->45
    assert (
        derive_session_title([{"role": "user", "content": "###"}, {"role": "user", "content": "Real Title"}])
        == "Real Title"
    )

    # repair_ledger line 163 (msg with row_id None)
    wal_rep = SessionDbWal(db_path=tmp_path / "rl_none.db", enable_read_pool=False)
    try:
        wal_rep.create_or_touch_session("s_norow")
        wrapper_any: Any = SimpleNamespace(
            get_connection=wal_rep.get_connection,
            get_messages=lambda _sid, active_only=True: [
                {"row_id": None, "role": "assistant", "content": '{"id": "call_z"}', "turn_ordinal": 1}
            ],
            insert_message_after=wal_rep.insert_message_after,
            append_message=wal_rep.append_message,
        )
        rep = RepairLedger(wrapper_any)
        assert rep.detect_and_repair_orphaned_tool_calls("s_norow") == 1
    finally:
        wal_rep.close()

    # sqlite_wal lines 68-69 & 76-82
    leg = tmp_path / "legacy_ok.sqlite"
    with closing(sqlite3.connect(str(leg))) as lc:
        lc.execute("CREATE TABLE a (x INT)")
        lc.commit()
    target_w = tmp_path / "migrated.sqlite"
    real_connect = sqlite3.connect

    class _SrcFailPragma:
        def __init__(self, inner: sqlite3.Connection) -> None:
            self._inner = inner

        def execute(self, sql: str) -> Any:
            if "wal_checkpoint" in sql:
                raise sqlite3.OperationalError("busy pragma")
            return self._inner.execute(sql)

        def backup(self, _dst: sqlite3.Connection) -> None:
            raise RuntimeError("backup fail")

        def close(self) -> None:
            self._inner.close()

    def _wrap_connect(path: str, *a: Any, **kw: Any) -> Any:
        c = real_connect(path, *a, **kw)
        if str(leg) == path:
            return _SrcFailPragma(c)
        return c

    orig_path_unlink = Path.unlink

    def _fail_mig_unlink(self: Path, missing_ok: bool = False) -> None:
        if ".migrate_" in self.name:
            raise OSError("cannot unlink migrate tmp")
        orig_path_unlink(self, missing_ok=missing_ok)

    with (
        patch("monika.infrastructure.database.sqlite_wal.sqlite3.connect", _wrap_connect),
        patch.object(Path, "unlink", _fail_mig_unlink),
    ):
        sqlite_wal.migrate_legacy_sqlite_file(target_w, [leg])
    for leftover in tmp_path.glob(".migrate_*"):
        orig_path_unlink(leftover, missing_ok=True)

    # sqlite_wal 78->58: failure before tmp_path exists
    leg_early = tmp_path / "early_err.sqlite"
    leg_early.write_bytes(b"corrupt")
    with patch(
        "monika.infrastructure.database.sqlite_wal.sqlite3.connect", side_effect=sqlite3.OperationalError("bad")
    ):
        sqlite_wal.migrate_legacy_sqlite_file(tmp_path / "early_tgt.sqlite", [leg_early])

    # fts5_cjk line 203 (tokens present before sanitize -> empty after sanitize)
    fts_c = sqlite3.connect(":memory:")
    with closing(fts_c):
        fts_obj = Fts5SessionSearch(fts_c)
        with patch("monika.infrastructure.database.fts5_cjk.sanitize_fts5_term", return_value=""):
            assert fts_obj.search("hello") == []

    # session_db_wal lines 56-61, 89, 109-112, 133-134, 148-151, 158, 163-164, 176-179, 227-232, 558-561, 573-574, 577->exit
    monkeypatch.setattr(sys, "platform", "linux")
    fake_fin = SimpleNamespace(RLIMIT_NOFILE=7, RLIM_INFINITY=-1, getrlimit=lambda _r: (100, 100))
    orig_res = sys.modules.get("resource")
    sys.modules.__setitem__("resource", fake_fin)
    orig_exists = Path.exists
    orig_iterdir = Path.iterdir
    try:
        with (
            patch.object(
                Path,
                "exists",
                lambda p, *_a, **_kw: True if str(p) in ("/proc/self/fd", "\\proc\\self\\fd") else orig_exists(p),
            ),
            patch.object(
                Path, "iterdir", lambda p: iter([Path("0"), Path("1")]) if "fd" in str(p) else orig_iterdir(p)
            ),
        ):
            assert check_fd_headroom(reserve=10) is True
            assert check_fd_headroom(reserve=99) is False
        with patch.object(Path, "exists", lambda p, *_a, **_kw: False if "fd" in str(p) else orig_exists(p)):
            assert check_fd_headroom() is True
    finally:
        if orig_res is None:
            sys.modules.pop("resource", None)
        else:
            sys.modules.__setitem__("resource", orig_res)
        monkeypatch.setattr(sys, "platform", "win32")

    pool_w = SessionDbReadPool(tmp_path / "rp_edge.db", max_connections=1)
    with patch.object(
        wal_mod,
        "sqlite3",
        SimpleNamespace(
            connect=lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("conn boom")),
            Error=sqlite3.Error,
            Connection=sqlite3.Connection,
            Row=sqlite3.Row,
        ),
    ):
        with pytest.raises(RuntimeError, match="conn boom"):
            pool_w._create_connection()

    monkeypatch.setattr(wal_mod, "_PROCESS_ACTIVE_READERS", wal_mod._READ_POOL_PROCESS_MAX)
    with pytest.raises(TimeoutError):
        with pool_w.acquire_reader(timeout=0.01):
            pass
    monkeypatch.setattr(wal_mod, "_PROCESS_ACTIVE_READERS", 0)

    # Full pool on exit (148-149), untracked _close_conn (158), closed pool on exit (150-151), bad close on pool.close (163-164, 176-179)
    with pool_w.acquire_reader() as _c1:
        extra_mem = sqlite3.connect(":memory:")
        pool_w._pool.put_nowait(extra_mem)
    extra_mem.close()

    untracked_mem = sqlite3.connect(":memory:")
    pool_w._close_conn(untracked_mem)
    untracked_mem.close()

    with pool_w.acquire_reader():
        pool_w._closed = True

    class _BadCloser:
        def close(self) -> None:
            raise RuntimeError("bad close")

    bad_closer: Any = _BadCloser()
    real_in_pool = sqlite3.connect(":memory:")
    pool_w._all_conns.add(bad_closer)
    pool_w._all_conns.add(real_in_pool)
    pool_w._pool.put_nowait(real_in_pool)
    pool_w.close()

    # SessionDbWal pragma failures (227-232), vacuum_into OSError unlink (558-561), close() bad conn + unused local (573-574, 577->exit)
    wal_unused = SessionDbWal(db_path=tmp_path / "unused_w.db", enable_read_pool=False)
    await asyncio.to_thread(wal_unused.close)

    class _PragmaFailConn:
        def __init__(self, inner: sqlite3.Connection) -> None:
            self._inner = inner
            self.row_factory: Any = None

        def execute(self, sql: str, *args: Any, **kwargs: Any) -> Any:
            if "fullfsync" in sql or "mmap_size" in sql:
                raise sqlite3.OperationalError("unsupported pragma")
            if "VACUUM INTO" in sql:
                tmp_target = sql.split("'")[1]
                Path(tmp_target).write_bytes(b"vac")
                return None
            return self._inner.execute(sql, *args, **kwargs)

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

        def commit(self) -> None:
            self._inner.commit()

        def close(self) -> None:
            self._inner.close()

        def __enter__(self) -> _PragmaFailConn:
            self._inner.__enter__()
            return self

        def __exit__(self, *args: Any) -> Any:
            return self._inner.__exit__(*args)

    monkeypatch.setattr(sys, "platform", "darwin")
    try:
        with patch(
            "monika.infrastructure.database.session_db_wal.sqlite3.connect",
            side_effect=lambda p, *a, **k: _PragmaFailConn(real_connect(p, *a, **k)),
        ):
            wal_pfail = SessionDbWal(db_path=tmp_path / "pfail.db", enable_read_pool=False)
            _ = wal_pfail.get_connection()
            monkeypatch.setattr(sys, "platform", "win32")

            def _fail_vac_unlink(self_p: Path, missing_ok: bool = False) -> None:
                if ".vacuum_" in self_p.name:
                    raise OSError("vac")
                orig_path_unlink(self_p, missing_ok=missing_ok)

            with (
                patch("monika.infrastructure.database.session_db_wal.os.replace", side_effect=OSError("replace fail")),
                patch.object(Path, "unlink", _fail_vac_unlink),
            ):
                with pytest.raises(OSError, match="replace fail"):
                    wal_pfail.vacuum_into(tmp_path / "vac_out.db")
        wal_pfail._all_conns.add(bad_closer)
        wal_pfail.close()
    finally:
        monkeypatch.setattr(sys, "platform", "win32")
        for leftover in tmp_path.glob(".vacuum_*"):
            orig_path_unlink(leftover, missing_ok=True)

    close_session_db_wal()
    assert get_session_db_wal(db_path=tmp_path / "g.db") is not None
    close_session_db_wal()

    # telemetry_sinks lines 177-178, 225-226, 273->275, 278-279, 283->exit, 289-290, 299->303
    sync_sink = telemetry_sinks.BatchedTelemetrySink()
    await asyncio.to_thread(sync_sink.start)  # outside running loop -> 177-178
    assert sync_sink._running is False
    await sync_sink._flusher_loop()  # _running False -> 283->exit

    b_edge = telemetry_sinks.BatchedTelemetrySink(flush_interval_seconds=0.005, max_batch_size=5, max_queue_size=1)
    # 225-226: QueueFull rescue exception when get_nowait raises inside QueueFull handler
    bad_q: Any = SimpleNamespace(
        maxsize=1,
        put_nowait=lambda _i: (_ for _ in ()).throw(asyncio.QueueFull()),
        get_nowait=lambda: (_ for _ in ()).throw(RuntimeError("q broken")),
    )
    b_edge._queue = bad_q
    await b_edge.persist_activity("system", "dropped", "sys")

    # 273->275 & 278-279: flush failure with non-overflow (len<=maxsize) and QueueFull during requeue
    b_rq = telemetry_sinks.BatchedTelemetrySink(max_batch_size=5, max_queue_size=1)
    await b_rq.persist_activity("system", "item1", "sys")

    # Non-overflow: empty queue after pop, max_queue_size=1 -> combined=[item1] (len<=1 -> 273->275)
    @asynccontextmanager
    async def _plain_fail():
        raise RuntimeError("db err")
        yield SimpleNamespace()

    with patch("monika.infrastructure.database.db.get_write_session", _plain_fail):
        assert await b_rq.flush() == 0

    # QueueFull on second put during requeue (278-279)
    b_qfull = telemetry_sinks.BatchedTelemetrySink(max_batch_size=5, max_queue_size=2)
    await b_qfull.persist_activity("system", "i1", "sys")
    await b_qfull.persist_activity("system", "i2", "sys")
    put_calls = {"n": 0}
    orig_put = b_qfull._queue.put_nowait

    def _put_fail_second(val: Any) -> None:
        put_calls["n"] += 1
        if put_calls["n"] >= 2:
            raise asyncio.QueueFull()
        orig_put(val)

    b_qfull_any: Any = b_qfull._queue
    b_qfull_any.put_nowait = _put_fail_second
    with patch("monika.infrastructure.database.db.get_write_session", _plain_fail):
        assert await b_qfull.flush() == 0

    # _flusher_loop general exception catch (289-290)
    b_loop = telemetry_sinks.BatchedTelemetrySink(flush_interval_seconds=0.005)
    b_loop._running = True

    async def _boom_flush() -> int:
        b_loop._running = False
        raise RuntimeError("loop flush boom")

    with patch.object(b_loop, "flush", _boom_flush):
        await b_loop._flusher_loop()

    # enable_batched_telemetry twice (299->303)
    prev_sink = get_telemetry_sink()
    try:
        t1 = telemetry_sinks.enable_batched_telemetry(flush_interval_seconds=1.0)
        t2 = telemetry_sinks.enable_batched_telemetry(flush_interval_seconds=1.0)
        assert t1 is t2
    finally:
        await telemetry_sinks.disable_batched_telemetry()
        if prev_sink is not None:
            set_telemetry_sink(prev_sink)

    # migrations/env.py remaining gaps (30, 43-45, 48, 62-72, 112->121, 127->139, 132->134, 135)
    repo = _repo_root()
    env_path = repo / "src" / "monika" / "infrastructure" / "database" / "migrations" / "env.py"
    cfg_real = Config(str(repo / "alembic.ini"))
    cfg_real.set_main_option("sqlalchemy.url", f"sqlite+aiosqlite:///{(tmp_path / 'env_test.db').as_posix()}")

    ta_log = logging.getLogger("TradingAgent")
    saved_ta_h = list(ta_log.handlers)
    ta_log.handlers.clear()
    monkeypatch.delenv("TEST_DATABASE_URL", raising=False)
    try:
        with (
            patch("alembic.context.config", cfg_real, create=True),
            patch("alembic.context.is_offline_mode", return_value=True),
            patch("alembic.context.configure"),
            patch("alembic.context.begin_transaction"),
            patch("alembic.context.run_migrations"),
            patch("monika.infrastructure.database.db.is_running_under_test_suite", return_value=False),
        ):
            ns: dict[str, Any] = {"__file__": str(env_path), "__name__": "alembic_env_test"}
            exec(compile(env_path.read_text(encoding="utf-8"), str(env_path), "exec"), ns)
            assert ns["include_object"](None, "checkpoints", "table", False, None) is False
            assert ns["include_object"](None, "price_ohlcv_2025_01", "table", False, None) is False
            assert ns["include_object"](None, "price_ohlcv_rejected", "table", False, None) is True
            assert ns["include_object"](None, "idx_foo", "index", False, None) is True

            # run_async_migrations PG dialect branch (112->121, 127->139) & SQLite FK violation (132->134, 135)
            class _FakeAsyncConn:
                def __init__(self, in_tx: bool, fk_rows: list[Any]) -> None:
                    self.in_transaction = lambda: in_tx
                    self._fk = fk_rows

                async def run_sync(self, _fn: Any) -> None:
                    return None

                async def commit(self) -> None:
                    return None

                async def rollback(self) -> None:
                    return None

                async def exec_driver_sql(self, sql: str) -> Any:
                    return SimpleNamespace(fetchall=lambda: self._fk if "foreign_key_check" in sql else [])

            class _FakeConnectable:
                def __init__(self, dname: str, in_tx: bool, fk_rows: list[Any]) -> None:
                    self.dialect = SimpleNamespace(name=dname)
                    self.sync_engine = object()
                    self._conn = _FakeAsyncConn(in_tx, fk_rows)

                @asynccontextmanager
                async def connect(self):
                    yield self._conn

                async def dispose(self) -> None:
                    return None

            pg_conn = _FakeConnectable("postgresql", False, [])
            with patch.dict(ns, {"async_engine_from_config": lambda *_a, **_k: pg_conn}):
                await ns["run_async_migrations"]()

            sq_fk_conn = _FakeConnectable("sqlite", False, [("orders", 1, "asset_analysis", 0)])
            with (
                patch.dict(
                    ns,
                    {
                        "async_engine_from_config": lambda *_a, **_k: sq_fk_conn,
                        "event": SimpleNamespace(listens_for=lambda *_a: lambda f: f),
                    },
                ),
                pytest.raises(RuntimeError, match="foreign key violation"),
            ):
                await ns["run_async_migrations"]()
    finally:
        ta_log.handlers[:] = saved_ta_h


@pytest.mark.asyncio
async def test_db_fast_busy_timeout_and_batched_sink_flush_100(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wal_db_engine: Any
) -> None:
    _ = wal_db_engine
    db_file = tmp_path / "fast_timeout.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file.as_posix()}")
    monkeypatch.setenv("MONIKA_VERBOSE_LOGS", "1")
    ta_logger = logging.getLogger("TradingAgent")
    saved_lvl = ta_logger.level
    ta_logger.setLevel(logging.INFO)
    try:
        await db_mod.init_db()
        # Real SQLite fast_busy_timeout happy path + fast-fail warning path (489-495, 506, 515-518)
        with db_mod.sqlite_fast_busy_timeout(5):
            async with db_mod.get_session() as s_ok:
                assert s_ok is not None
            with pytest.raises(RuntimeError, match="fast boom"):
                async with db_mod.get_session():
                    raise RuntimeError("fast boom")

        # BatchedTelemetrySink real SQLite happy flush (telemetry_sinks.py:250-263)
        sink = telemetry_sinks.BatchedTelemetrySink(flush_interval_seconds=60.0, max_batch_size=10)
        await sink.persist_activity("info", "flushed_real_sqlite", actor="test")
        flushed = await sink.flush()
        assert flushed >= 1

        # Edge branches in get_session fast_busy_timeout (490->498, 493->498, 496-497, 519-520)
        @asynccontextmanager
        async def _cm(sess_obj: Any):
            yield sess_obj

        class _NoBindSess:
            async def connection(self, **_kw: Any) -> None:
                return None

            async def rollback(self) -> None:
                return None

        class _PgSess(_NoBindSess):
            def get_bind(self) -> Any:
                return SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

        class _BindErrSess(_NoBindSess):
            def get_bind(self) -> Any:
                raise RuntimeError("bind boom")

        class _RestoreErrSess:
            def __init__(self) -> None:
                self._conn_calls = 0

            def get_bind(self) -> Any:
                return SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))

            async def execute(self, *_a: Any, **_k: Any) -> None:
                return None

            async def connection(self, **_kw: Any) -> Any:
                self._conn_calls += 1
                if self._conn_calls >= 2:
                    raise RuntimeError("restore pragma boom")
                return SimpleNamespace()

            async def rollback(self) -> None:
                return None

        for fake_sess in (_NoBindSess(), _PgSess(), _BindErrSess(), _RestoreErrSess()):
            with (
                patch.object(db_mod, "get_sessionmaker", return_value=lambda s=fake_sess: _cm(s)),
                db_mod.sqlite_fast_busy_timeout(5),
            ):
                async with db_mod.get_session() as yielded:
                    assert yielded is fake_sess
    finally:
        await db_mod.close_db()
        ta_logger.setLevel(saved_lvl)
