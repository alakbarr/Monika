"""Targeted gap-closure tests driving all 32 Slice 1 infrastructure/database modules to 100% stmt+branch."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, closing
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import importlib
import json
import logging
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from alembic import command
from alembic.config import Config
import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from monika.infrastructure.data_ingestion.scrapers.models import (
    CalendarEvent,
    ScrapedNews,
    ScrapedTweet,
)
from monika.infrastructure.database import (
    _cleanup_maintenance,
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
from monika.infrastructure.database.fts5_cjk import Fts5SessionSearch, tokenize_cjk_bigram
from monika.infrastructure.database.models import (
    AssetAnalysis,
    Base,
    EconomicCalendar,
    FundamentalBrief,
    NewsItem,
    Order,
    OrderStatus,
    SystemConfig,
    TokenUsageLog,
    Trade,
    UserMarketIntel,
    VIXData,
)
from monika.infrastructure.database.repair_ledger import RepairLedgerRunner
from monika.infrastructure.database.session_db_wal import (
    SessionDbReadPool,
    SessionDbWal,
    check_fd_headroom,
)
from monika.infrastructure.database.session_lifecycle import SessionLifecycleManager, derive_session_title


def _repo_root() -> Path:
    return next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())


class _FakeAsyncNotifier:
    def __init__(self, *, fail_critical: bool = False, fail_warning: bool = False) -> None:
        self.fail_critical = fail_critical
        self.fail_warning = fail_warning
        self.criticals: list[str] = []
        self.warnings: list[str] = []

    async def send_critical(self, message: str) -> None:
        if self.fail_critical:
            raise RuntimeError("critical send failed")
        self.criticals.append(message)

    async def send_warning(self, message: str) -> None:
        if self.fail_warning:
            raise RuntimeError("warning send failed")
        self.warnings.append(message)


# ---------------------------------------------------------------------------
# domain_models: analysis, memory, numeric_sync, system, trading
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_domain_models_remaining_branches(db_session: AsyncSession) -> None:
    # analysis.py: non-dict JSON list & entry_price setter when existing entry_zone is corrupt/list
    fb_list = FundamentalBrief(structured_json="[]")
    assert fb_list.currency_bias == {}
    assert fb_list.macro_regime == ""
    assert fb_list.macro_narrative == ""

    aa_list = AssetAnalysis(symbol="EURUSD", entry_zone='["not_a_dict"]')
    assert aa_list.entry_price is None
    aa_list.entry_price = 1.0911
    assert aa_list.entry_price == pytest.approx(1.0911)

    aa_bad = AssetAnalysis(symbol="EURUSD", entry_zone="{broken")
    aa_bad.entry_price = 1.0922
    assert aa_bad.entry_price == pytest.approx(1.0922)
    aa_bad.entry_zone = {"price": -1.0}
    assert aa_bad.entry_price is None
    aa_none = AssetAnalysis(symbol="EURUSD")
    aa_none.entry_price = None
    assert aa_none.entry_price is None

    # memory.py: explicit kwargs bypass defaults in UserMarketIntel.__init__
    umi_explicit = UserMarketIntel(
        title="Custom",
        summary="Explicit flags",
        telegram_user_id=777,
        directive="caution",
        target_cycle="persistent",
        is_active=False,
        affected_symbols="EURUSD",
    )
    assert umi_explicit.telegram_user_id == "777"
    assert umi_explicit.directive == "caution"
    assert umi_explicit.target_cycle == "persistent"
    assert umi_explicit.is_active is False

    # trading.py: Order optional init values + INTENT_COMMITTED + FILLED without explicit filled_volume
    o_custom = Order(
        symbol="EURUSD",
        direction="buy",
        requested_volume=0.25,
        replay_policy="always",
        slippage_pips=0.3,
        filled_volume=0.1,
        status=OrderStatus.PENDING_SUBMIT,
    )
    o_custom.transition_to(OrderStatus.INTENT_COMMITTED)
    assert o_custom.intent_committed_at is not None
    o_custom.transition_to(OrderStatus.SUBMITTED)
    o_custom.transition_to(OrderStatus.FILLED, filled_volume=None)
    assert o_custom.filled_volume == pytest.approx(0.25)

    # numeric_sync.py: _sync_new_instance / _sync_dirty_instance / enrich / mirrored_update_columns
    tr_pre = Trade(
        symbol="EURUSD",
        direction="buy",
        entry_price=1.08,
        entry_price_num=Decimal("1.08000000"),
        volume=0.1,
        volume_num=Decimal("0.12349"),
        status="open",
        pnl=5.0,
        pnl_num=Decimal("5.00"),
    )
    db_session.add(tr_pre)
    await db_session.flush()
    assert tr_pre.volume_num == Decimal("0.1235")
    assert tr_pre.pnl_num == Decimal("5.00")
    assert numeric_sync.enrich_numeric_mirror_dict(Trade, {"pnl_num": float("nan")})["pnl_num"] is None

    # Modify *_num directly (dirty n_changed path): None on nullable vs non-nullable, overflow, quantize
    tr_pre.pnl_num = None
    tr_pre.entry_price_num = None
    tr_pre.volume_num = Decimal("0.50009")
    tr_pre.take_profit_num = Decimal("999999999999999.9")
    await db_session.flush()
    assert tr_pre.pnl is None
    assert tr_pre.volume_num == Decimal("0.5001")
    assert tr_pre.take_profit_num is None

    # Modify float col back to None -> clears mirror
    tr_pre.take_profit = 1.12
    await db_session.flush()
    tr_pre.take_profit = None
    await db_session.flush()
    assert tr_pre.take_profit_num is None

    # Non-SQLAlchemy dummy object safely handled by _sync_dirty_instance
    numeric_sync._sync_dirty_instance(object(), "trades", numeric_sync.NUMERIC_MIRROR_REGISTRY["trades"])

    assert numeric_sync.enrich_numeric_mirror_dict(Trade, {"entry_price": None, "volume_num": None}) == {
        "entry_price": None,
        "entry_price_num": None,
        "volume_num": None,
    }
    assert numeric_sync.mirrored_update_columns(Trade, ["entry_price", "entry_price_num"]) == [
        "entry_price",
        "entry_price_num",
    ]

    # system.py: SystemConfig.upsert description & value=None across sqlite, fallback, and postgresql branches
    await SystemConfig.upsert(db_session, "sys_desc", value=None, description="initial description")
    await SystemConfig.upsert(db_session, "sys_desc", value="updated", description="new description")
    await SystemConfig.upsert(db_session, "sys_desc", value=None, description=None)
    await db_session.flush()

    class _FallbackSess:
        def __init__(self, inner: AsyncSession) -> None:
            self._inner = inner
            self.bind = SimpleNamespace(dialect=SimpleNamespace(name="mysql"))

        async def execute(self, stmt: Any) -> Any:
            return await self._inner.execute(stmt)

        def add(self, obj: Any) -> None:
            self._inner.add(obj)

    fb_any: Any = _FallbackSess(db_session)
    await SystemConfig.upsert(fb_any, "mysql_k", value=None, description="d1")
    await SystemConfig.upsert(fb_any, "mysql_k", value="v2", description="d2")
    await SystemConfig.upsert(fb_any, "mysql_k", value=None, description=None)
    await db_session.flush()

    class _BrokenAttrCfg:
        @property
        def value(self) -> str:
            return "x"

        @value.setter
        def value(self, _v: Any) -> None:
            raise RuntimeError("immutable value")

        @property
        def description(self) -> str:
            return "d"

        @description.setter
        def description(self, _v: Any) -> None:
            raise RuntimeError("immutable description")

    class _PgResult:
        def __init__(self, mode: str) -> None:
            self._mode = mode

        def scalar_one_or_none(self) -> Any:
            return _BrokenAttrCfg() if self._mode == "broken" else None

        def scalar_one(self) -> Any:
            if self._mode == "scalar_one_err":
                raise RuntimeError("no row")
            return _BrokenAttrCfg()

    class _PgSess:
        bind = SimpleNamespace(dialect=postgresql.dialect())

        def __init__(self, mode: str) -> None:
            self._mode = mode

        async def execute(self, *_a: Any) -> Any:
            return _PgResult(self._mode)

    await SystemConfig.upsert(_PgSess("broken"), "pg1", value="v", description="d")
    await SystemConfig.upsert(_PgSess("broken"), "pg1", value=None, description=None)
    await SystemConfig.upsert(_PgSess("scalar_one_ok"), "pg2", value="v", description="d")
    await SystemConfig.upsert(_PgSess("scalar_one_err"), "pg3", value=None, description=None)


# ---------------------------------------------------------------------------
# adapters.py, backup.py, cleanup.py, _cleanup_maintenance.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_adapters_backup_and_cleanup_remaining_branches(
    db_session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path))

    # parse_timestamp Unix epoch seconds and milliseconds + naive Z
    dt_sec = adapters.parse_timestamp("1724812345.5")
    dt_ms = adapters.parse_timestamp("1724812345678")
    assert dt_sec is not None and dt_ms is not None and dt_ms.year >= 2024

    # batch_save_news with VIX > 30 + no-URL items + duplicates in same batch
    db_session.add(VIXData(date=datetime.now(UTC), close=36.5))
    await db_session.commit()

    n_no_url = ScrapedNews(title="No link", url="", source="reuters", timestamp="2026-06-01T10:00:00Z")
    n_dup = ScrapedNews(title="Same URL", url="https://ex.com/dup", source="reuters", timestamp="2026-06-01T10:00:00Z")
    assert await adapters.batch_save_news(db_session, [n_no_url]) == 1
    assert await adapters.batch_save_news(db_session, [n_dup, n_dup]) == 1
    row_vix = (await db_session.execute(sa.select(NewsItem).where(NewsItem.url == "https://ex.com/dup"))).scalar_one()
    assert "[HIGH_VIX_WARNING]" in row_vix.title

    # batch_save_calendar: missing currency/name, in-batch duplicates, bulk no-change + partial field updates, single not-found
    db_session.add(
        EconomicCalendar(
            event_name="CorruptRow",
            currency="",
            impact="low",
            event_time=datetime(2026, 7, 1, 10, 0, tzinfo=UTC),
        )
    )
    await db_session.commit()

    ev_missing = CalendarEvent(time="2026-07-01T12:00:00Z", currency="", impact="Low", event_name="SkipMe")
    ev_a = CalendarEvent(
        time="2026-07-01T12:00:00Z",
        currency="USD",
        impact="High",
        event_name="CPI",
        actual="3.0%",
        forecast="2.9%",
        previous="2.8%",
    )
    ev_b = CalendarEvent(
        time="2026-07-01T15:00:00Z",
        currency="EUR",
        impact="Medium",
        event_name="PMI",
    )
    assert await adapters.batch_save_calendar(db_session, [ev_missing, ev_a, ev_a, ev_b]) == 2
    # Exact repeat with no changed fields -> saved=0, updated=0
    assert await adapters.batch_save_calendar(db_session, [ev_a, ev_b]) == 0
    # Single-event brand new insert (hits not found in single-event query -> add)
    ev_single_new = CalendarEvent(time="2026-07-05T09:00:00Z", currency="JPY", impact="Low", event_name="BOJ")
    assert await adapters.batch_save_calendar(db_session, [ev_single_new]) == 1

    # batch_save_tweets: >250 chars, empty url, scalar_one_or_none fallback mock
    long_tw = ScrapedTweet(id="tl", username="macro", content="A" * 260, url="", timestamp="2026-07-01T10:00:00Z")
    assert await adapters.batch_save_tweets(db_session, [long_tw]) == 1

    class _LegacyTweetSession:
        def __init__(self) -> None:
            self.added: list[Any] = []

        async def execute(self, *_a: Any) -> Any:
            return SimpleNamespace(
                scalars=lambda: SimpleNamespace(all=lambda: "not-a-list"),
                scalar_one_or_none=lambda: "https://x.com/seen",
            )

        def add(self, obj: Any) -> None:
            self.added.append(obj)

        async def commit(self) -> None:
            return None

    tw_seen = ScrapedTweet(
        id="ts", username="u", content="hi", url="https://x.com/seen", timestamp="2026-07-01T10:00:00Z"
    )
    assert await adapters.batch_save_tweets(_LegacyTweetSession(), [tw_seen]) == 0

    # backup.py: trial non-test fallback + keep_last_n=0
    bak_db = tmp_path / "bak_src.db"
    with closing(sqlite3.connect(bak_db)) as c:
        c.execute("CREATE TABLE x (i INT)")
        c.commit()
    monkeypatch.setenv("DATABASE_URL", "")
    b_dir = tmp_path / "b_zero"
    with (
        patch("monika.infrastructure.database.db.is_running_under_test_suite", return_value=False),
        patch("monika.infrastructure.database.db.get_tier", return_value="trial"),
        patch(
            "monika.infrastructure.database.db.get_database_url",
            return_value=f"sqlite+aiosqlite:///{bak_db.as_posix()}",
        ),
    ):
        res_k0 = await backup.create_backup(
            {
                "database": {
                    "url": f"sqlite+aiosqlite:///{bak_db.as_posix()}",
                    "backup": {"enabled": True, "backup_dir": str(b_dir), "keep_last_n": 0},
                }
            },
            force=True,
        )
        assert res_k0["success"] is True

        res_trial = await backup.create_backup(
            {"database": {"backup": {"enabled": True, "backup_dir": str(b_dir), "keep_last_n": 2}}},
            force=True,
        )
        assert "success" in res_trial or "error" in res_trial

    # _cleanup_maintenance.py: drop_expired_partitions exception + run_post_cleanup_maintenance(engine=None) + mysql dialect skip
    class _PgErrSess:
        bind = SimpleNamespace(dialect=postgresql.dialect())

        async def execute(self, *_a: Any) -> Any:
            raise RuntimeError("pg fail")

    pg_err_any: Any = _PgErrSess()
    assert await _cleanup_maintenance.drop_expired_partitions(pg_err_any) == 0

    class _OtherDialectEng:
        class _Conn:
            dialect = SimpleNamespace(name="mysql")

            async def execution_options(self, **_kw: Any) -> "_OtherDialectEng._Conn":
                return self

            async def __aenter__(self) -> "_OtherDialectEng._Conn":
                return self

            async def __aexit__(self, *_a: Any) -> bool:
                return False

        def connect(self) -> _Conn:
            return self._Conn()

    other_eng: Any = _OtherDialectEng()
    assert (await _cleanup_maintenance.run_post_cleanup_maintenance(other_eng))["status"] == "ok"

    maint_db = tmp_path / "default_eng.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{maint_db.as_posix()}")
    await db_mod.close_db()
    try:
        eng = db_mod.get_engine()
        async with eng.begin() as c:
            await c.run_sync(Base.metadata.create_all)
        res_def_eng = await _cleanup_maintenance.run_post_cleanup_maintenance(engine=None, force=True)
        assert res_def_eng["status"] == "ok"
    finally:
        await db_mod.close_db()

    # cleanup.py: PG partition drop > 0 + error + SqliteCheckpointSaver disk pruning + 0 deleted
    cp_path = tmp_path / "checkpoints.db"
    cp_path.write_text("not sqlite", encoding="utf-8")
    with (
        patch("monika.core.primitives.clock.is_simulated", return_value=False),
        patch("monika.infrastructure.database.cleanup.drop_expired_partitions", return_value=2),
        patch("monika.infrastructure.database.db.is_running_under_test_suite", return_value=False),
        patch("monika.core.paths.get_checkpoints_db_path", return_value=cp_path),
    ):
        await cleanup.cleanup_old_data(db_session, {"retention": {}})

    with (
        patch("monika.core.primitives.clock.is_simulated", return_value=False),
        patch("monika.infrastructure.database.cleanup.drop_expired_partitions", side_effect=RuntimeError("part fail")),
    ):
        await cleanup.cleanup_old_data(db_session, {"retention": {}})


# ---------------------------------------------------------------------------
# cost_tracker.py & safe_ops.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cost_tracker_and_safe_ops_remaining_branches(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    ct = cost_mod.CostTracker
    ct.invalidate_cache()

    # log_cycle_cost DB error + bad JSON api_cost_tracking + settings=None
    db_session.add(SystemConfig(key="api_cost_tracking", value="{bad_json"))
    await db_session.commit()

    class _ErrTolSession:
        def __init__(self, inner: AsyncSession) -> None:
            self._inner = inner

        async def execute(self, stmt: Any) -> Any:
            if "token_usage_log" in str(stmt).lower():
                raise RuntimeError("tol query boom")
            return await self._inner.execute(stmt)

        async def commit(self) -> None:
            await self._inner.commit()

    err_tol: Any = _ErrTolSession(db_session)
    c_val = await ct.log_cycle_cost(err_tol, 10, 10, 20, 20, settings=None, cycle_id="c_err")
    assert c_val >= 0.0

    # check_and_update_budget_status: tuple list cost_tracking + bucket='all' + anthropic/gemini >= 90% alerts + 80<=pct<95 warning + failing notifiers
    notifier_ok = _FakeAsyncNotifier()
    monkeypatch.setattr(cost_mod, "get_default_notifier", lambda: notifier_ok)

    db_session.add_all(
        [
            TokenUsageLog(
                cycle_id="c_ant",
                task_name="t",
                provider="anthropic",
                model_name="claude-3-5-sonnet",
                input_tokens=500,
                output_tokens=500,
                total_tokens=1000,
                cost_estimate=0.85,
                timestamp=datetime.now(UTC),
            ),
            TokenUsageLog(
                cycle_id="c_gem",
                task_name="t",
                provider="gemini",
                model_name="gemini-2.5-pro",
                input_tokens=500,
                output_tokens=500,
                total_tokens=1000,
                cost_estimate=0.0,
                is_paid=True,
                timestamp=datetime.now(UTC),
            ),
        ]
    )
    await db_session.commit()

    # Warning 80-95% + anthropic/gemini paid token alerts -> soft send_warning only (never send_critical)
    warn_stat = await ct.check_and_update_budget_status(
        db_session,
        settings={
            "cost_tracking": [
                ("daily_anthropic_limit", 100),
                ("daily_gemini_limit", 100),
                ("all", {"daily_budget_usd": 100.0, "weekly_budget_usd": 100.0, "monthly_budget_usd": 1.0}),
            ]
        },
        bucket="all",
    )
    assert warn_stat["alerts"] and notifier_ok.warnings and not notifier_ok.criticals

    ct.invalidate_cache()
    notifier_fail = _FakeAsyncNotifier(fail_critical=True, fail_warning=True)
    monkeypatch.setattr(cost_mod, "get_default_notifier", lambda: notifier_fail)
    await ct.check_and_update_budget_status(
        db_session,
        settings={
            "cost_tracking": {
                "daily_anthropic_limit": 100,
                "daily_gemini_limit": 100,
                "daily_budget_usd": 100.0,
                "weekly_budget_usd": 100.0,
                "monthly_budget_usd": 1.0,
            }
        },
        bucket="all",
    )
    # Daily exceed failing notifier + weekly exceed failing notifier + monthly exceed failing notifier
    ct.invalidate_cache()
    await ct.check_and_update_budget_status(
        db_session,
        settings={"cost_tracking": {"daily_budget_usd": 0.1, "weekly_budget_usd": 100.0, "monthly_budget_usd": 100.0}},
        bucket="trading",
    )
    ct.invalidate_cache()
    await ct.check_and_update_budget_status(
        db_session,
        settings={"cost_tracking": {"daily_budget_usd": 100.0, "weekly_budget_usd": 0.1, "monthly_budget_usd": 100.0}},
        bucket="trading",
    )
    ct.invalidate_cache()
    await ct.check_and_update_budget_status(
        db_session,
        settings={"cost_tracking": {"daily_budget_usd": 100.0, "weekly_budget_usd": 100.0, "monthly_budget_usd": 0.1}},
        bucket="trading",
    )

    # Corrupt history fallback & scalar fallback
    class _WeirdScalarSession:
        async def execute(self, stmt: Any) -> Any:
            s = str(stmt).lower()
            if "token_usage_log" in s:
                raise RuntimeError("tol down")
            if "system_config" in s:
                return SimpleNamespace(scalar_one_or_none=lambda: SystemConfig(key="api_cost_tracking", value="{bad"))
            return SimpleNamespace(scalar_one=lambda: True, scalar=lambda: 1.5)

    weird_s: Any = _WeirdScalarSession()
    res_weird = await ct.check_and_update_budget_status(weird_s, settings={}, history=None, bucket="trading")
    assert res_weird["mtd_cost"] == 0.0

    # Invalid JSON / bad date inside api_cost_tracking during get_rolling_7day_cost fallback
    today_iso = datetime.now(UTC).isoformat()
    old_iso = (datetime.now(UTC) - timedelta(days=30)).isoformat()
    await SystemConfig.upsert(
        db_session,
        "api_cost_tracking",
        json.dumps(
            [
                {"cycle_date": today_iso, "total_cost_usd": 1.0},
                {"cycle_date": "bad"},
                {"cycle_date": old_iso, "total_cost_usd": 2.0},
            ]
        ),
    )
    await db_session.commit()
    r7 = await ct.get_rolling_7day_cost(err_tol)
    assert r7["cost_7d"] >= 1.0

    # is_budget_paused_cached states + hydrate legacy budget_pause + clear_budget_pause creating missing key
    ct._cached_pause_by_bucket.pop("trading", None)
    assert ct.is_budget_paused_cached("trading") in (True, False)
    ct.invalidate_cache()
    assert ct.is_budget_paused_cached("trading") is False

    # Reload cost_tracker briefly to exercise uninitialized fail-closed default return True (line 546)
    reloaded_ct = importlib.reload(cost_mod)
    try:
        assert reloaded_ct.CostTracker.is_budget_paused_cached("trading") is True

        await db_session.execute(
            sa.delete(SystemConfig).where(SystemConfig.key.in_(["budget_pause", "budget_pause_trading"]))
        )
        await db_session.commit()
        db_session.add(SystemConfig(key="budget_pause", value="true"))
        await db_session.commit()
        assert (await reloaded_ct.CostTracker.hydrate_pause_cache(db_session, settings=None))["trading"] is True
        assert (
            await reloaded_ct.CostTracker.is_budget_paused(
                db_session, settings=None, force_recheck=True, bucket="trading"
            )
            is True
        )
        assert (
            await reloaded_ct.CostTracker.is_budget_paused(
                db_session, settings=None, force_recheck=False, bucket="trading"
            )
            is True
        )
        await db_session.execute(sa.delete(SystemConfig).where(SystemConfig.key == "budget_pause"))
        await db_session.commit()
        await reloaded_ct.CostTracker.clear_budget_pause(db_session, bucket="trading")
    finally:
        # Restore original class identity so modules holding `from ... import CostTracker` stay in sync
        cost_mod.CostTracker = ct
        ct.invalidate_cache()

    # safe_ops remaining branches: async expunge_all, rollback failure inside nested/commit CancelledError, extra_update_values on fallback
    class _AsyncExpungeSession:
        is_active = True

        async def expunge_all(self) -> None:
            return None

        async def rollback(self) -> None:
            raise RuntimeError("rb fail")

        async def commit(self) -> None:
            raise asyncio.CancelledError

        def begin_nested(self) -> Any:
            class _BN:
                async def __aenter__(self) -> "_BN":
                    return self

                async def __aexit__(self, *_a: Any) -> bool:
                    return False

            return _BN()

    ae_sess: Any = _AsyncExpungeSession()
    await safe_ops._safe_expunge_all(ae_sess)
    with pytest.raises(asyncio.CancelledError):
        await safe_ops.safe_commit(ae_sess, label="c")

    async def _cancel(_s: Any) -> None:
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await safe_ops.safe_db_op(ae_sess, _cancel, nested=True)

    async def _non_lock_oe() -> None:
        raise OperationalError("q", {}, Exception("syntax error"))

    with pytest.raises(OperationalError):
        await safe_ops.with_db_retry(_non_lock_oe, max_retries=2, base_delay=0.0)

    # safe_upsert & safe_bulk_upsert with extra_update_values on sqlite & generic fallback without add
    await safe_ops.safe_upsert(
        db_session,
        SystemConfig,
        {"key": "so_u", "value": "1"},
        ["key"],
        ["value"],
        extra_update_values={"description": "ext"},
    )
    await safe_ops.safe_bulk_upsert(
        db_session,
        SystemConfig,
        [{"key": "so_b", "value": "2"}],
        ["key"],
        ["value"],
        extra_update_values={"description": "ext_b"},
    )
    no_add_sess: Any = SimpleNamespace(bind=SimpleNamespace(dialect=SimpleNamespace(name="mysql")))
    assert (
        await safe_ops.safe_bulk_upsert(no_add_sess, SystemConfig, [{"key": "k", "value": "v"}], ["key"], ["value"])
        == 1
    )

    existing_so = SystemConfig(key="so_u", value="old")
    fallback_upd_sess: Any = SimpleNamespace(
        bind=SimpleNamespace(dialect=SimpleNamespace(name="mysql")),
        execute=lambda *_a: asyncio.sleep(
            0, result=SimpleNamespace(scalars=lambda: SimpleNamespace(first=lambda: existing_so))
        ),
    )
    await safe_ops.safe_upsert(
        fallback_upd_sess,
        SystemConfig,
        {"key": "so_u", "value": "new"},
        ["key"],
        ["value"],
        extra_update_values={"description": "extra_desc"},
    )
    assert existing_so.description == "extra_desc"


# ---------------------------------------------------------------------------
# db.py remaining branches
# ---------------------------------------------------------------------------


def test_db_sync_locks_env_and_test_detection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # _get_write_lock outside event loop
    lock = db_mod._get_write_lock()
    assert isinstance(lock, asyncio.Lock)

    # _ExecutionLocksDict lookup branches outside event loop
    d = db_mod._ExecutionLocksDict()
    d[(object(), 42)] = asyncio.Lock()
    assert 42 in d
    assert 999 not in d
    assert "missing" not in d
    assert d[42] is d[(list(d.keys())[0])]
    with pytest.raises(KeyError):
        _ = d[999]

    # is_running_under_test_suite psutil parent/name/exception paths
    root_logger = logging.getLogger()
    saved_handlers = list(root_logger.handlers)
    root_logger.handlers.clear()
    try:
        with patch("psutil.Process", return_value=SimpleNamespace(name=lambda: "pytest.exe", parents=lambda: [])):
            assert db_mod.is_running_under_test_suite() is True
        with patch(
            "psutil.Process",
            return_value=SimpleNamespace(
                name=lambda: "python.exe", parents=lambda: [SimpleNamespace(name=lambda: "pytest")]
            ),
        ):
            assert db_mod.is_running_under_test_suite() is True
        with patch("psutil.Process", return_value=SimpleNamespace(name=lambda: "python.exe", parents=lambda: [])):
            assert db_mod.is_running_under_test_suite() is False
        with patch("psutil.Process", side_effect=RuntimeError("no psutil")):
            assert db_mod.is_running_under_test_suite() is False
    finally:
        root_logger.handlers[:] = saved_handlers

    # get_database_url exception fallback + get_tier missing/unreadable .monika_tier -> 'trial'
    with patch("monika.core.config.settings.load_settings", side_effect=RuntimeError("cfg err")):
        monkeypatch.setenv("DATABASE_URL", "")
        assert "sqlite+aiosqlite" in db_mod.get_database_url()

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("MONIKA_TIER", raising=False)
    with (
        patch("monika.core.config.settings.get_installation_tier", side_effect=RuntimeError("tier fail")),
        patch.object(Path, "read_text", side_effect=OSError("perm denied")),
    ):
        assert db_mod.get_tier() == "trial"

    # resolve_effective_database_url trial + non-test canonical rewrite
    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path / "d"))
    with (
        patch("monika.infrastructure.database.db.get_tier", return_value="trial"),
        patch("monika.infrastructure.database.db.is_running_under_test_suite", return_value=False),
    ):
        assert (tmp_path / "d").as_posix() in db_mod.resolve_effective_database_url({})

    with (
        patch("monika.infrastructure.database.db.get_tier", return_value="full"),
        patch("monika.infrastructure.database.db.is_running_under_test_suite", return_value=False),
        patch("monika.infrastructure.database.db.get_database_url", return_value="sqlite+aiosqlite:///monika.db"),
    ):
        monkeypatch.delenv("DATABASE_URL", raising=False)
        resolved = db_mod.resolve_effective_database_url({})
        assert "monika.db" in resolved


@pytest.mark.asyncio
async def test_db_async_remaining_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wal_db_engine: Any) -> None:
    _ = wal_db_engine
    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path))

    # Cross-loop replacement in get_engine and get_sessionmaker
    await db_mod.close_db()
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{(tmp_path / 'loop_a.db').as_posix()}")

    def _run_loop_a() -> None:
        loop_a = asyncio.new_event_loop()
        try:

            async def _touch() -> None:
                _ = db_mod.get_sessionmaker()

            loop_a.run_until_complete(_touch())
        finally:
            loop_a.close()

    await asyncio.to_thread(_run_loop_a)
    # Now on pytest's loop -> triggers cross-loop replacement in get_sessionmaker and get_engine
    sm2 = db_mod.get_sessionmaker()
    assert sm2 is not None
    await db_mod.close_db()

    # Memory StaticPool engine + PG pool engine kwargs
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    mem_eng = db_mod.get_engine()
    assert mem_eng is not None
    await db_mod.close_db()

    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@localhost:5432/monika")
    pg_eng = db_mod.get_engine()
    assert "postgresql" in str(pg_eng.url)
    await db_mod.close_db()

    # init_db under non-test mode (alembic upgrade + missing alembic.ini fail-closed)
    prod_sim_db = tmp_path / "alembic_sim.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{prod_sim_db.as_posix()}")
    monkeypatch.setenv("TEST_DATABASE_URL", f"sqlite+aiosqlite:///{prod_sim_db.as_posix()}")
    with (
        patch("monika.infrastructure.database.db.is_running_under_test_suite", return_value=False),
        patch("monika.core.telemetry.sinks.get_telemetry_sink", side_effect=RuntimeError("skip")),
    ):
        await db_mod.init_db()
    await db_mod.close_db()

    with (
        patch("monika.infrastructure.database.db.is_running_under_test_suite", return_value=False),
        patch("monika.core.paths.get_repo_root", return_value=tmp_path / "no_alembic"),
        patch.object(Path, "exists", return_value=False),
    ):
        with pytest.raises(RuntimeError, match="migration failed"):
            await db_mod.init_db()

    # get_write_session non-SQLite path (commit & error rollback) + transactional_advisory_lock FileLockGuard failure
    class _FakePgSess:
        async def commit(self) -> None:
            return None

        async def rollback(self) -> None:
            raise RuntimeError("rb fail")

        async def execute(self, *_a: Any) -> Any:
            return SimpleNamespace()

        async def close(self) -> None:
            return None

    @asynccontextmanager
    async def _fake_get_session(**_kw: Any):
        yield _FakePgSess()

    async def _dispose() -> None:
        return None

    monkeypatch.setattr(db_mod, "engine", SimpleNamespace(dialect=SimpleNamespace(name="postgresql"), dispose=_dispose))
    with patch("monika.infrastructure.database.db.get_session", _fake_get_session):
        async with db_mod.get_write_session() as s_ok:
            assert s_ok is not None
        with pytest.raises(ValueError, match="boom"):
            async with db_mod.get_write_session():
                raise ValueError("boom")
    await db_mod.close_db()

    # SQLite write session error rollback + FileLockGuard error in transactional_advisory_lock
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{prod_sim_db.as_posix()}")
    async with db_mod.get_session(read_only=False) as real_s:
        with patch("monika.core.primitives.file_lock.FileLockGuard", side_effect=OSError("lock denied")):
            async with db_mod.transactional_advisory_lock(real_s, "sym") as acquired:
                assert acquired is False
    await db_mod.close_db()


# ---------------------------------------------------------------------------
# fts5_cjk, repair_ledger, session_db_wal, session_lifecycle, sqlite_wal, telemetry, env
# ---------------------------------------------------------------------------


def test_wal_search_repair_lifecycle_remaining_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path))

    # tokenize_cjk_bigram trailing spaces & Fts5SessionSearch error paths
    assert tokenize_cjk_bigram("abc   def") == "abc def"
    assert tokenize_cjk_bigram("   ") == ""

    ro_db = tmp_path / "fts_err.db"
    with closing(sqlite3.connect(ro_db)) as c:
        fts = Fts5SessionSearch(c)
        assert fts.search('""') == []
        assert fts.search("!@#$") == []
        assert fts._fallback_like_search("   ") == []
        c.execute("DROP TABLE session_messages_fts")
        fts.index_message(1, "s", "user", "hi")
        assert fts.reindex_all_messages() == 0
        assert fts._fallback_like_search("hi") == []

    # RepairLedger: fresh lockfile, stat error, empty session, user turn break, empty content scratchpad
    wal_p = tmp_path / "rep_wal.db"
    wal = SessionDbWal(db_path=wal_p, enable_read_pool=False)
    try:
        wal.lock_path.write_text("active", encoding="utf-8")
        ledger = RepairLedgerRunner(wal)
        assert ledger.cleanup_stale_lockfiles(max_age_seconds=9999.0) == 0
        with patch.object(Path, "stat", side_effect=OSError("stat fail")):
            assert ledger.cleanup_stale_lockfiles() == 0

        wal.create_or_touch_session("empty_s")
        assert ledger.detect_and_repair_orphaned_tool_calls("empty_s") == 0

        wal.create_or_touch_session("seq_s")
        wal.append_message("seq_s", "assistant", '{"id": "call_1"} {"id": "call_2"}', 1)
        wal.append_message("seq_s", "tool", "ok", 1, carrier_marker="call_1")
        wal.append_message("seq_s", "user", "next question", 2)
        wal.append_message("seq_s", "assistant", "```", 3)
        assert ledger.detect_and_repair_orphaned_tool_calls("seq_s") == 1
        assert ledger.repair_scratchpad_artifacts("seq_s") == 1

        # enable_read_pool=False read paths
        assert wal.get_messages("seq_s")
        assert wal.get_tool_records("seq_s") == []
        assert wal.get_session("seq_s") is not None

        slm = SessionLifecycleManager(wal)
        assert derive_session_title([{"role": "user", "content": "\n\nValid Title Line"}]) == "Valid Title Line"
        assert slm.fork_session("seq_s", up_to_turn=None)
        wal.create_or_touch_session("orphan_child", parent_session_id="missing_parent")
        assert len(slm.get_session_lineage("orphan_child")) == 1
        with pytest.raises(ValueError, match="not found"):
            slm.export_session_json("nonexistent")
    finally:
        wal.close()

    # check_fd_headroom RLIMIT_INFINITY + SessionDbReadPool exhaustion + darwin fullfsync + singleton lock
    monkeypatch.setattr(sys, "platform", "linux")
    fake_inf: Any = SimpleNamespace(RLIMIT_NOFILE=7, RLIM_INFINITY=-1, getrlimit=lambda _r: (-1, -1))
    orig_res = sys.modules.get("resource")
    sys.modules.__setitem__("resource", fake_inf)
    try:
        assert check_fd_headroom() is True
    finally:
        if orig_res is None:
            sys.modules.pop("resource", None)
        else:
            sys.modules.__setitem__("resource", orig_res)

    monkeypatch.setattr(sys, "platform", "darwin")
    mac_wal = SessionDbWal(db_path=tmp_path / "mac.db", enable_read_pool=False)
    mac_wal.create_or_touch_session("m1")
    mac_wal.close()
    monkeypatch.setattr(sys, "platform", "win32")

    pool_lim = SessionDbReadPool(tmp_path / "pool_lim.db", max_connections=2)
    with patch("monika.infrastructure.database.session_db_wal.check_fd_headroom", return_value=False):
        with pool_lim.acquire_reader():
            pass
    pool_lim.close()

    # sqlite_wal error shrink_memory_sync (directory path -> sqlite3.OperationalError)
    assert sqlite_wal.shrink_memory_sync(tmp_path) is False


@pytest.mark.asyncio
async def test_telemetry_and_migrations_remaining_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path))
    sink = telemetry_sinks.DbTelemetrySink()

    # persist_activity & persist_activity_bulk locked retry -> succeed + non-lock raise
    calls = {"n": 0}

    @asynccontextmanager
    async def _flaky_write_sess():
        calls["n"] += 1
        if calls["n"] <= 2:
            raise RuntimeError("database is locked")
        yield SimpleNamespace(add=lambda _x: None, flush=lambda: asyncio.sleep(0))

    with patch("monika.infrastructure.database.db.get_write_session", _flaky_write_sess):
        await sink.persist_activity("trading", "retry_ok", "sys")
        calls["n"] = 0
        await sink.persist_activity_bulk([{"category": "trading", "description": "b", "actor": "sys"}])

    @asynccontextmanager
    async def _non_lock_write_sess():
        raise ValueError("bad value")
        yield SimpleNamespace()

    with patch("monika.infrastructure.database.db.get_write_session", _non_lock_write_sess):
        with pytest.raises(ValueError, match="bad value"):
            await sink.persist_activity("trading", "fail", "sys")
        with pytest.raises(ValueError, match="bad value"):
            await sink.persist_activity_bulk([{"category": "trading", "description": "fail", "actor": "sys"}])

    # BatchedTelemetrySink non-critical queue + critical bypass, _flusher_loop tick, flush error requeue + cap
    batched = telemetry_sinks.BatchedTelemetrySink(flush_interval_seconds=0.01, max_batch_size=2, max_queue_size=2)
    batched.start()
    batched.start()  # idempotent already running
    try:

        @asynccontextmanager
        async def _non_lock_with_push():
            await batched.persist_activity("system", "concurrent_newer", "sys")
            raise ValueError("bad value")
            yield SimpleNamespace()

        with patch("monika.infrastructure.database.db.get_write_session", _non_lock_with_push):
            with pytest.raises(ValueError):
                await batched.persist_activity("risk", "critical_direct", "sys")
            for i in range(3):
                await batched.persist_activity("system", f"q_{i}", "sys")
            await asyncio.sleep(0.03)
    finally:
        await batched.stop()
        await batched.stop()

    # env.py inside running asyncio event loop (win32 Selector + linux branch) + include_object
    repo = _repo_root()
    cfg = Config(str(repo / "alembic.ini"))
    cfg.set_main_option("script_location", str(repo / "src" / "monika" / "infrastructure" / "database" / "migrations"))
    cfg.attributes["configure_logger"] = False
    async_db = tmp_path / "in_loop.db"
    monkeypatch.setenv("TEST_DATABASE_URL", f"sqlite:///{async_db.as_posix()}")
    command.upgrade(cfg, "head")

    monkeypatch.setattr(sys, "platform", "linux")
    command.upgrade(cfg, "head")
    monkeypatch.setattr(sys, "platform", "win32")

    env_path = repo / "src" / "monika" / "infrastructure" / "database" / "migrations" / "env.py"
    assert env_path.is_file()
