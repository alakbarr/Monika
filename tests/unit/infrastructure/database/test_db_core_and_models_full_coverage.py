"""Comprehensive SQLite & PostgreSQL-dialect unit coverage for core DB modules and domain models."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
import importlib
from pathlib import Path
import sys
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import text
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from monika.infrastructure.data_ingestion.scrapers.models import (
    CalendarEvent,
    FedMeeting,
    FedProbability,
    ScrapedNews,
    ScrapedTweet,
)
from monika.infrastructure.database import adapters, cost_tracker as cost_mod, db as db_mod, safe_ops
from monika.infrastructure.database.domain_models import (
    base as base_mod,
    benchmark as benchmark_mod,
    numeric_sync,
    trading as trading_mod,
)
from monika.infrastructure.database.models import (
    ActivityLog,
    AssetAnalysis,
    Base,
    DecisionReflection,
    FundamentalBrief,
    Order,
    PaperTradeRecord,
    Position,
    PriceOHLCV,
    SystemConfig,
    TokenUsageLog,
    Trade,
    UserMarketIntel,
)
from monika.infrastructure.database.webhook_nonce_store import SqliteWebhookNonceStore


class _FakeNotifier:
    def __init__(self) -> None:
        self.messages: list[str] = []

    async def send_message(self, message: str) -> None:
        self.messages.append(message)

    async def send_critical(self, message: str) -> None:
        self.messages.append(message)


class _BrokenRollbackSession:
    """Minimal session double simulating commit/execute/rollback failures cleanly."""

    def __init__(
        self,
        *,
        is_active: bool = True,
        fail_execute: bool = False,
        fail_execute_substr: str | None = None,
        fail_commit: bool = False,
        fail_rollback: bool = False,
        dialect_name: str = "sqlite",
    ) -> None:
        self.is_active = is_active
        self._fail_execute = fail_execute
        self._fail_execute_substr = fail_execute_substr
        self._fail_commit = fail_commit
        self._fail_rollback = fail_rollback
        self.added: list[Any] = []
        self.rolled_back = 0
        self.committed = 0
        self.expunged = 0
        self.bind = SimpleNamespace(dialect=SimpleNamespace(name=dialect_name))

    def add(self, obj: Any) -> None:
        self.added.append(obj)

    def expunge_all(self) -> None:
        if self._fail_rollback:
            raise RuntimeError("expunge broken")
        self.expunged += 1

    async def execute(self, *args: Any, **_kwargs: Any) -> Any:
        if self._fail_execute and (
            self._fail_execute_substr is None or (args and self._fail_execute_substr in str(args[0]).lower())
        ):
            raise OperationalError("stmt", {}, Exception("database is locked"))
        return SimpleNamespace(
            scalar_one_or_none=lambda: None,
            scalar=lambda: 0.0,
            all=lambda: [],
            scalars=lambda: SimpleNamespace(all=lambda: []),
        )

    async def commit(self) -> None:
        if self._fail_commit:
            raise OperationalError("commit", {}, Exception("database is locked"))
        self.committed += 1

    async def rollback(self) -> None:
        self.rolled_back += 1
        if self._fail_rollback:
            raise RuntimeError("rollback boom")

    def begin_nested(self):
        sess = self

        class _Nested:
            async def __aenter__(self) -> "_Nested":
                return self

            async def __aexit__(self, *_args: Any) -> bool:
                if sess._fail_rollback:
                    raise RuntimeError("savepoint rollback boom")
                return False

        return _Nested()


# ---------------------------------------------------------------------------
# domain_models: base, benchmark, analysis, memory, numeric_sync, system, trading
# ---------------------------------------------------------------------------


def test_base_tsvector_import_fallback_and_benchmark_now() -> None:
    saved_pg = sys.modules.get("sqlalchemy.dialects.postgresql")
    try:
        sys.modules.__setitem__("sqlalchemy.dialects.postgresql", None)
        reloaded = importlib.reload(base_mod)
        assert reloaded.TSVECTOR_TYPE is sa.Text
    finally:
        if saved_pg is None:
            sys.modules.pop("sqlalchemy.dialects.postgresql", None)
        else:
            sys.modules.__setitem__("sqlalchemy.dialects.postgresql", saved_pg)
        importlib.reload(base_mod)

    now_dt = benchmark_mod._now()
    assert now_dt.tzinfo is UTC

    fb_empty = FundamentalBrief()
    assert fb_empty.currency_bias == {}
    assert fb_empty.macro_regime == ""
    assert fb_empty.macro_narrative == ""

    fb_bad = FundamentalBrief(structured_json="{not json")
    assert fb_bad.currency_bias == {}
    assert fb_bad.macro_regime == ""
    assert fb_bad.macro_narrative == ""

    fb_ok = FundamentalBrief(
        structured_json='{"currency_bias":{"USD":"bullish"},"macro_regime":"risk_off","macro_narrative":"Tightening"}'
    )
    assert fb_ok.currency_bias == {"USD": "bullish"}
    assert fb_ok.macro_regime == "risk_off"
    assert fb_ok.macro_narrative == "Tightening"

    aa = AssetAnalysis(symbol="EURUSD", decision="buy", entry_zone='{"price": 1.0845}')
    assert aa.entry_price == pytest.approx(1.0845)
    aa.entry_price = 1.0899
    assert aa.entry_price == pytest.approx(1.0899)
    aa.entry_price = None
    assert aa.entry_price is None
    aa_dict = AssetAnalysis(symbol="EURUSD", entry_zone={"price": "bad"})
    assert aa_dict.entry_price is None
    aa_dict_ok = AssetAnalysis(symbol="EURUSD", entry_zone={"price": 1.085})
    assert aa_dict_ok.entry_price == pytest.approx(1.085)
    aa_bad = AssetAnalysis(symbol="EURUSD", entry_zone="{broken_json")
    assert aa_bad.entry_price is None
    aa_none = AssetAnalysis(symbol="EURUSD")
    assert aa_none.entry_price is None
    aa.invalidation_condition = "Close below 1.0780"
    assert aa.invalidation_condition == "Close below 1.0780"

    refl = DecisionReflection(symbol="EURUSD", decision="buy", confidence=0.8)
    refl.pnl = 42.5
    assert refl.pnl == pytest.approx(42.5)
    assert refl.outcome_pnl_usd == pytest.approx(42.5)

    umi = UserMarketIntel(
        title="Fed hawkish",
        summary="Hawkish rate guidance",
        affected_symbols=["EURUSD", "USDJPY"],
        metadata_json={"weight": 0.9},
        expires_at=datetime.now(UTC),
    )
    assert umi.affected_symbols_list == ["EURUSD", "USDJPY"]
    assert umi.metadata_dict == {"weight": 0.9}
    assert umi.expires_at is not None

    umi_str = UserMarketIntel(
        title="Raw string metadata",
        summary="String JSON inputs",
        affected_symbols="ALL",
        metadata_json='{"k":"v"}',
    )
    assert umi_str.affected_symbols_list == ["ALL"]
    assert umi_str.metadata_dict == {"k": "v"}

    umi_corrupt = UserMarketIntel(title="Corrupt", summary="Invalid JSON")
    umi_corrupt.affected_symbols = None
    umi_corrupt.metadata_json = "{bad"
    assert umi_corrupt.affected_symbols_list == []
    assert umi_corrupt.metadata_dict == {}
    umi_corrupt.affected_symbols = "{bad"
    umi_corrupt.metadata_json = None
    assert umi_corrupt.affected_symbols_list == ["{bad"]
    assert umi_corrupt.metadata_dict == {}
    umi_corrupt.affected_symbols = ""
    assert umi_corrupt.affected_symbols_list == []

    act = ActivityLog(category="system", description="x", actor="system", related_id=True)
    assert act.related_id is None
    act_str = ActivityLog(category="system", description="x", actor="system", related_id="not_int")
    assert act_str.related_id is None
    act_ok = ActivityLog(category="system", description="x", actor="system", related_id="42")
    assert act_ok.related_id == 42

    order = Order(symbol="EURUSD", direction="buy", requested_volume=0.1)
    assert order.is_terminal is False
    assert order.can_transition_to(trading_mod.OrderStatus.SUBMITTED) is True
    order.transition_to(trading_mod.OrderStatus.SUBMITTED, allow_same_state=True)
    with pytest.raises(trading_mod.InvalidOrderStateTransitionError):
        order.transition_to(trading_mod.OrderStatus.SUBMITTED, allow_same_state=False)
    order.transition_to(
        "filled",
        executed_price=1.085,
        ticket=12345,
        slippage_pips=0.2,
        filled_volume=0.1,
        reason="fill ok",
    )
    assert order.is_terminal is True
    with pytest.raises(trading_mod.InvalidOrderStateTransitionError):
        order.transition_to("pending_submit")

    pos = Position(symbol="EURUSD", direction="buy", volume=0.25, entry_price=1.08, sl=1.08, tp=1.09, status="closed")
    assert pos.lots == pytest.approx(0.25)
    pos.lots = 0.30
    assert pos.volume == pytest.approx(0.30)
    assert pos.stop_loss == pytest.approx(1.08)
    pos.stop_loss = 1.075
    assert pos.sl == pytest.approx(1.075)
    assert pos.take_profit == pytest.approx(1.09)
    pos.take_profit = 1.095
    assert pos.tp == pytest.approx(1.095)
    assert pos.side == "buy"
    pos._mt5_exit_price = 1.094
    assert pos.exit_price == pytest.approx(1.094)
    pos.exit_reason = "tp_hit"
    assert pos.exit_reason == "tp_hit"
    pos.pnl_pct = 1.5
    assert pos.pnl_pct == pytest.approx(1.5)
    assert Position(symbol="EURUSD", direction="sell", volume=0.1, entry_price=1.08).exit_reason == "closed"

    paper = PaperTradeRecord(
        symbol="GBPUSD",
        direction="buy",
        entry_price=1.25,
        stop_loss=1.24,
        take_profit=1.26,
        requested_lot=0.4,
        pnl_pct=2.25,
    )
    assert paper.lot_size == pytest.approx(0.4)
    paper.lot_size = 0.5
    assert paper.volume == pytest.approx(0.5)
    paper.volume = 0.6
    assert paper.requested_lot == pytest.approx(0.6)
    assert paper.pnl_usd is None


def test_numeric_sync_edge_cases_and_helpers() -> None:
    assert numeric_sync.to_safe_decimal(True, 10, 2, "bool_val") is None
    assert numeric_sync.to_safe_decimal(float("nan"), 10, 2, "nan_val") is None
    assert numeric_sync.to_safe_decimal(float("inf"), 10, 2, "inf_val") is None
    assert numeric_sync.to_safe_decimal("not-a-number", 10, 2, "bad_str") is None
    assert numeric_sync.to_safe_decimal("sNaN", 10, 2, "snan_val") is None
    assert numeric_sync.to_safe_decimal(10**20, 8, 2, "overflow_val") is None
    assert numeric_sync.to_safe_decimal("1.2345", 10, 2, "ok") == Decimal("1.23")

    enriched = numeric_sync.enrich_numeric_mirror_dict(SystemConfig, {"key": "k", "value": "v"})
    assert enriched == {"key": "k", "value": "v"}

    enriched_ohlcv = numeric_sync.enrich_numeric_mirror_dict(
        PriceOHLCV, {"open": 1.1, "close_num": Decimal("2.2"), "high": float("nan")}
    )
    assert enriched_ohlcv["open_num"] == Decimal("1.10000000")
    assert enriched_ohlcv["close_num"] == Decimal("2.2")
    assert enriched_ohlcv["high_num"] is None

    assert numeric_sync.mirrored_update_columns(SystemConfig, ["value"]) == ["value"]
    assert "entry_price_num" in numeric_sync.mirrored_update_columns(Trade, ["entry_price"])

    assert numeric_sync._is_float_col_nullable(object(), "missing_col") is True
    numeric_sync.register_numeric_sync_listener()


@pytest.mark.asyncio
async def test_numeric_sync_flush_and_system_config_upsert_dialects(db_session: AsyncSession) -> None:
    tr = Trade(symbol="EURUSD", direction="buy", entry_price=1.0850, volume=0.1, status="open", pnl=10.0)
    db_session.add(tr)
    await db_session.flush()
    assert tr.entry_price_num == Decimal("1.08500000")

    tr.pnl = float("nan")
    tr.entry_price = 10**25
    await db_session.flush()
    assert tr.pnl_num is None and tr.entry_price_num is None

    # Insert new Trade with overflowed nullable take_profit + non-nullable entry_price unchanged
    tr2 = Trade(
        symbol="GBPUSD",
        direction="sell",
        entry_price=1.25,
        take_profit=float("nan"),
        volume=0.1,
        status="open",
        pnl=10**25,
    )
    db_session.add(tr2)
    await db_session.flush()
    assert tr2.take_profit_num is None and tr2.pnl_num is None

    bar = PriceOHLCV(
        symbol="EURUSD",
        timeframe="H1",
        timestamp=datetime.now(UTC),
        open=1.1,
        high=1.2,
        low=1.0,
        close=1.15,
        volume=100.0,
    )
    db_session.add(bar)
    await db_session.flush()
    bar.open = 10**25
    await db_session.flush()

    await SystemConfig.upsert(db_session, "cfg_a", "val_1")
    await SystemConfig.upsert(db_session, "cfg_a", "val_2")
    row = (await db_session.execute(sa.select(SystemConfig).where(SystemConfig.key == "cfg_a"))).scalar_one()
    assert row.value == "val_2"

    class _OtherDialectWrapper:
        def __init__(self, inner: AsyncSession) -> None:
            self._inner = inner
            self.bind = SimpleNamespace(dialect=SimpleNamespace(name="mysql"))
            self.added: list[Any] = []

        async def execute(self, stmt: Any) -> Any:
            return await self._inner.execute(stmt)

        def add(self, obj: Any) -> None:
            self._inner.add(obj)
            self.added.append(obj)

    wrap_any: Any = _OtherDialectWrapper(db_session)
    await SystemConfig.upsert(wrap_any, "cfg_b", "first")
    await SystemConfig.upsert(wrap_any, "cfg_b", "second")
    await db_session.flush()
    row_b = (await db_session.execute(sa.select(SystemConfig).where(SystemConfig.key == "cfg_b"))).scalar_one()
    assert row_b.value == "second"

    captured: list[str] = []

    class _PgExecCapture:
        bind = SimpleNamespace(dialect=postgresql.dialect())

        async def execute(self, stmt: Any) -> Any:
            captured.append(str(stmt.compile(dialect=postgresql.dialect())))
            return SimpleNamespace(scalar_one_or_none=lambda: None)

    pg_sess: Any = _PgExecCapture()
    await SystemConfig.upsert(pg_sess, "pg_key", "pg_val")
    assert any("ON CONFLICT (key) DO UPDATE" in sql or "INSERT" in sql for sql in captured)


# ---------------------------------------------------------------------------
# safe_ops.py & webhook_nonce_store.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_safe_ops_and_webhook_nonce_no_ignores(db_session: AsyncSession, tmp_path: Path) -> None:
    bad_expunge: Any = _BrokenRollbackSession(fail_rollback=True)
    await safe_ops._safe_expunge_all(bad_expunge)

    inactive: Any = _BrokenRollbackSession(is_active=False)

    async def _noop(_s: Any) -> str:
        return "ran"

    async def _raise_cancel(_s: Any) -> None:
        raise asyncio.CancelledError

    async def _raise_err(_s: Any) -> None:
        raise RuntimeError("boom")

    assert await safe_ops.safe_db_op(inactive, _noop, default="fallback", label="inactive") == "fallback"

    with pytest.raises(asyncio.CancelledError):
        await safe_ops.safe_db_op(db_session, _raise_cancel, label="cancel_nested", nested=True)

    # Inactive session returns default cleanly without invoking op
    assert await safe_ops.safe_db_op(inactive, _raise_cancel, label="cancel_outer_inactive", nested=False) is None

    active_sess: Any = _BrokenRollbackSession(fail_rollback=True)
    with pytest.raises(asyncio.CancelledError):
        await safe_ops.safe_db_op(active_sess, _raise_cancel, label="cancel_outer_active", nested=False)

    assert await safe_ops.safe_db_op(active_sess, _raise_err, label="err_outer", default=77, nested=False) == 77
    assert await safe_ops.safe_nested_db_op(db_session, _raise_err, default=88, label="err_nested") == 88

    async def _non_retryable() -> None:
        raise ValueError("not locked")

    with pytest.raises(ValueError, match="not locked"):
        await safe_ops.with_db_retry(_non_retryable, max_retries=3, base_delay=0.0, label="bad")

    attempts = {"n": 0}

    async def _flaky_locked() -> str:
        attempts["n"] += 1
        if attempts["n"] < 2:
            raise OperationalError("q", {}, Exception("database is locked"))
        return "ok"

    assert await safe_ops.with_db_retry(_flaky_locked, max_retries=3, base_delay=0.0, label="ok") == "ok"

    async def _always_locked() -> None:
        raise OperationalError("q", {}, Exception("database table is locked"))

    with pytest.raises(OperationalError):
        await safe_ops.with_db_retry(_always_locked, max_retries=2, base_delay=0.0, label="exhaust")

    db_session.add(SystemConfig(key="safe_commit_k", value="1"))
    assert await safe_ops.safe_commit(db_session, label="ok") is True
    failing_commit: Any = _BrokenRollbackSession(fail_commit=True, fail_rollback=True)
    assert await safe_ops.safe_commit(failing_commit, label="fail") is False

    await safe_ops.atomic_upsert_system_config(db_session, "atomic_k", "v1")
    await safe_ops.atomic_upsert_system_config(db_session, "atomic_k", "v2")
    got = (await db_session.execute(sa.select(SystemConfig).where(SystemConfig.key == "atomic_k"))).scalar_one()
    assert got.value == "v2"

    mysql_sess: Any = SimpleNamespace(
        bind=SimpleNamespace(dialect=SimpleNamespace(name="mysql")),
        added=[],
    )

    async def _mysql_exec_missing(_stmt: Any) -> Any:
        return SimpleNamespace(scalars=lambda: SimpleNamespace(first=lambda: None))

    mysql_sess.execute = _mysql_exec_missing
    mysql_sess.add = lambda obj: mysql_sess.added.append(obj)
    await safe_ops.safe_upsert(mysql_sess, SystemConfig, {"key": "m1", "value": "v1"}, ["key"], ["value"])
    assert len(mysql_sess.added) == 1

    existing_cfg = SystemConfig(key="m1", value="old")

    async def _mysql_exec_existing(_stmt: Any) -> Any:
        return SimpleNamespace(scalars=lambda: SimpleNamespace(first=lambda: existing_cfg))

    mysql_sess.execute = _mysql_exec_existing
    await safe_ops.safe_upsert(mysql_sess, SystemConfig, {"key": "m1", "value": "new"}, ["key"], ["value"])
    assert existing_cfg.value == "new"

    assert await safe_ops.safe_bulk_upsert(db_session, SystemConfig, [], ["key"], ["value"]) == 0
    count_bulk = await safe_ops.safe_bulk_upsert(
        db_session,
        SystemConfig,
        [{"key": "b1", "value": "1"}, {"key": "b2", "value": "2"}],
        ["key"],
        ["value"],
        chunk_size=1,
    )
    assert count_bulk == 2

    added_bulk: list[Any] = []
    bulk_mysql_sess: Any = SimpleNamespace(
        bind=SimpleNamespace(dialect=SimpleNamespace(name="mysql")),
        add=lambda item: added_bulk.append(item),
    )
    count_other = await safe_ops.safe_bulk_upsert(
        bulk_mysql_sess,
        SystemConfig,
        [{"key": "b3", "value": "3"}],
        ["key"],
        ["value"],
    )
    assert count_other == 1 and len(added_bulk) == 1

    nonce_db = tmp_path / "subdir" / "nonces.db"
    store = SqliteWebhookNonceStore(nonce_db)
    assert store.check_and_record("n1", now=100.0, cutoff=50.0) is True
    assert store.check_and_record("n1", now=101.0, cutoff=50.0) is False
    assert store.check_and_record("n1", now=200.0, cutoff=150.0) is True


# ---------------------------------------------------------------------------
# db.py: URL resolution, tier, proxy, sessions, advisory locks, close, shrink
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_db_module_resolution_proxy_locks_and_sessions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("MONIKA_DB_URL", raising=False)

    env_file = tmp_path / ".env"
    env_file.write_text("# comment\nDATABASE_URL='sqlite+aiosqlite:///./from_env.db'\n", encoding="utf-8")
    try:
        reloaded = importlib.reload(db_mod)
        assert "from_env.db" in reloaded.get_database_url()
        assert "from_env.db" in reloaded.DATABASE_URL
        with pytest.raises(AttributeError):
            _ = getattr(reloaded, "DOES_NOT_EXIST_123")
    finally:
        env_file.unlink(missing_ok=True)
        monkeypatch.delenv("DATABASE_URL", raising=False)
        importlib.reload(db_mod)

    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost:5432/monika")
    assert "postgresql+asyncpg://" in db_mod.resolve_effective_database_url({})

    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert "sqlite+aiosqlite://" in db_mod.resolve_effective_database_url(
        {"database": {"url": "sqlite:///./rel_test.db"}}
    )

    assert db_mod.is_running_under_test_suite() is True
    monkeypatch.delenv("MONIKA_ALLOW_PROD_DB_IN_TEST", raising=False)
    with pytest.raises(RuntimeError, match="SAFETY GUARD"):
        db_mod.verify_safe_database_url("sqlite+aiosqlite:///./monika_prod.db")

    def _broken_tier() -> str:
        raise RuntimeError("settings fail")

    monkeypatch.setattr("monika.core.config.settings.get_installation_tier", _broken_tier)
    monkeypatch.setenv("MONIKA_TIER", "staging")
    assert db_mod.get_tier() == "staging"
    monkeypatch.delenv("MONIKA_TIER", raising=False)
    tier_file = tmp_path / ".monika_tier"
    tier_file.write_text("pro", encoding="utf-8")
    assert db_mod.get_tier() in ("pro", "trial", "full")
    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path / "data_dir"))
    assert db_mod.get_canonical_db_path() == (tmp_path / "data_dir" / "monika.db").resolve()

    assert "memory" in db_mod.resolve_effective_database_url({"database": {"url": "sqlite+aiosqlite:///:memory:"}})
    assert "postgresql+asyncpg://" in db_mod.resolve_effective_database_url(
        {"database": {"url": "postgresql://u:p@pg.local/db"}}
    )
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert "sqlite+aiosqlite" in db_mod.resolve_effective_database_url({})

    db_file = tmp_path / "rw_test.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file.as_posix()}")
    await db_mod.close_db()
    try:
        eng = db_mod.get_engine()
        async with eng.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        sm = db_mod.get_sessionmaker()
        assert db_mod.get_engine() is eng
        assert db_mod.get_sessionmaker() is sm
        assert bool(db_mod.AsyncSessionLocal) is True
        assert "AsyncSessionLocal" in repr(db_mod.AsyncSessionLocal)
        assert callable(getattr(db_mod.AsyncSessionLocal, "configure", None))

        async with db_mod.AsyncSessionLocal() as direct_s:
            await direct_s.execute(text("SELECT 1"))

        async with db_mod.get_write_session() as ws:
            ws.add(SystemConfig(key="w_k", value="w_v"))
        async with db_mod.get_read_session() as rs:
            got = (await rs.execute(sa.select(SystemConfig).where(SystemConfig.key == "w_k"))).scalar_one()
            assert got.value == "w_v"

        with pytest.raises(RuntimeError, match="write err"):
            async with db_mod.get_write_session():
                raise RuntimeError("write err")

        async with db_mod.get_session(read_only=False) as s:
            async with db_mod.transactional_advisory_lock(s, "lock_sym") as locked:
                assert locked is True

        await db_mod.shrink_sqlite_memory(eng)

        class _ErrConnEngine:
            url = "sqlite+aiosqlite:///x.db"

            def connect(self) -> Any:
                raise RuntimeError("connect err")

        await db_mod.shrink_sqlite_memory(_ErrConnEngine())
    finally:
        await db_mod.close_db()

    class _EventLoopClosedEngine:
        def __init__(self, fail_recreate: bool = False) -> None:
            pool = SimpleNamespace(
                recreate=(lambda: (_ for _ in ()).throw(RuntimeError("recreate fail")))
                if fail_recreate
                else (lambda: None)
            )
            self.sync_engine = SimpleNamespace(pool=pool)

        async def dispose(self) -> None:
            raise RuntimeError("Event loop is closed")

    class _BoomDisposeEngine:
        async def dispose(self) -> None:
            raise RuntimeError("dispose boom")

    monkeypatch.setattr(db_mod, "engine", _EventLoopClosedEngine(fail_recreate=False))
    await db_mod.close_db()
    monkeypatch.setattr(db_mod, "engine", _EventLoopClosedEngine(fail_recreate=True))
    await db_mod.close_db()
    monkeypatch.setattr(db_mod, "engine", _BoomDisposeEngine())
    with pytest.raises(RuntimeError, match="dispose boom"):
        await db_mod.close_db()


# ---------------------------------------------------------------------------
# adapters.py & cost_tracker.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_adapters_full_coverage(db_session: AsyncSession) -> None:
    assert adapters.parse_timestamp("") is None
    dt_aware: Any = datetime.now(UTC)
    parsed_aware = adapters.parse_timestamp(dt_aware)
    assert parsed_aware is not None and parsed_aware.tzinfo is UTC
    dt_naive: Any = datetime(2026, 5, 1, 12, 0)
    parsed_naive = adapters.parse_timestamp(dt_naive)
    assert parsed_naive is not None and parsed_naive.tzinfo is UTC
    assert adapters.parse_timestamp("2026-05-01T12:00:00Z") is not None
    assert adapters.parse_timestamp("2026-05-01 12:00:00") is not None
    assert adapters.parse_timestamp("2026-05-01") is not None
    assert adapters.parse_timestamp("Fri, 01 May 2026 12:00:00 +0000") is not None
    assert adapters.parse_timestamp("unparseable-timestamp-xyz") is None

    news_1 = ScrapedNews(
        title="Fed hikes USD",
        url="https://example.com/1",
        source="reuters",
        timestamp="2026-05-01T10:00:00Z",
        summary="Rate move",
    )
    news_2 = ScrapedNews(
        title="VIX alert",
        url="https://example.com/2",
        source="bloomberg",
        timestamp="2026-05-01T11:00:00Z",
        summary="Volatility",
    )
    assert await adapters.batch_save_news(db_session, [news_1, news_2]) == 2
    assert await adapters.batch_save_news(db_session, [news_1]) == 0

    ev1 = CalendarEvent(
        time="2026-06-01T12:30:00Z",
        currency="USD",
        impact="High",
        event_name="Non-Farm Payrolls",
        actual="200K",
        forecast="180K",
        previous="175K",
    )
    ev2 = CalendarEvent(time="2026-06-01T14:00:00Z", currency="EUR", impact="Medium", event_name="ECB Speech")
    ev_bad_ts = CalendarEvent(time="not-a-date", currency="USD", impact="Low", event_name="Bad Time")
    assert await adapters.batch_save_calendar(db_session, []) == 0
    assert await adapters.batch_save_calendar(db_session, [ev1, ev2, ev_bad_ts]) == 2

    ev1_upd = CalendarEvent(
        time="2026-06-01T12:35:00Z",
        currency="USD",
        impact="High",
        event_name="Non-Farm Payrolls",
        actual="210K",
        forecast="180K",
        previous="175K",
        surprise_score=1.5,
    )
    ev2_shift = CalendarEvent(
        time="2026-06-01T16:30:00Z",
        currency="EUR",
        impact="Medium",
        event_name="ECB Speech",
        actual="Done",
    )
    ev3_new = CalendarEvent(time="2026-06-02T08:00:00Z", currency="GBP", impact="Low", event_name="UK PMI")
    assert await adapters.batch_save_calendar(db_session, [ev1_upd, ev2_shift, ev3_new]) == 1

    ev1_single_shift = CalendarEvent(
        time="2026-06-01T18:00:00Z",
        currency="USD",
        impact="High",
        event_name="Non-Farm Payrolls",
        actual="215K",
    )
    assert await adapters.batch_save_calendar(db_session, [ev1_single_shift]) == 0

    assert await adapters.batch_save_tweets(db_session, []) == 0
    tw = ScrapedTweet(
        id="t1",
        username="zerohedge",
        content="Gold USD breaking out",
        url="https://x.com/1",
        timestamp="2026-06-01T09:00:00Z",
    )
    assert await adapters.batch_save_tweets(db_session, [tw]) == 1
    assert await adapters.batch_save_tweets(db_session, [tw]) == 0

    assert await adapters.batch_save_fedwatch(db_session, []) == 0
    fm = FedMeeting(
        meeting_date="2026-06-18",
        current_rate_ref=4.5,
        probabilities=[
            FedProbability(
                target_range="425-450",
                probability=85.5,
                action="Hold",
                prior_1d=84.0,
                prior_1w=80.0,
                prior_1m=70.0,
            )
        ],
        most_likely="425-450",
    )
    assert await adapters.batch_save_fedwatch(db_session, [fm]) == 1

    # safe_commit returns False cleanly without throwing
    broken: Any = _BrokenRollbackSession(fail_execute=False, fail_commit=True, fail_rollback=False)
    await adapters.batch_save_news(broken, [news_1])
    await adapters.batch_save_calendar(broken, [ev1])
    await adapters.batch_save_tweets(broken, [tw])
    await adapters.batch_save_fedwatch(broken, [fm])


@pytest.mark.asyncio
async def test_cost_tracker_full_branches(db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    ct = cost_mod.CostTracker
    ct.invalidate_cache()
    notifier = _FakeNotifier()
    monkeypatch.setattr(cost_mod, "get_default_notifier", lambda: notifier)

    assert ct._resolve_task_provider({"providers": {"primary": "openai"}}, "gpt-4o") == "openai"
    assert ct._resolve_task_provider({"provider": {"primary": "anthropic"}}, "claude-3-5-sonnet") == "anthropic"
    assert ct._resolve_task_provider({"provider": "google"}, "gemini-2.5-pro") == "google"
    assert ct._resolve_task_provider("not-a-dict", "claude-3-5-sonnet")

    assert ct._resolve_bucket_limits({"trading": {"daily_budget_usd": 12.0}}, "trading")[1] == pytest.approx(12.0)
    assert ct._resolve_bucket_limits({}, "general")[1] == pytest.approx(10.0)
    assert ct._resolve_bucket_limits({}, "other")[1] > 0

    db_session.add(
        TokenUsageLog(
            cycle_id="c1",
            task_name="analyze",
            task_role="chief_analyst",
            provider="openai",
            model_name="gpt-4o",
            input_tokens=100,
            output_tokens=50,
            total_tokens=150,
            cost_estimate=0.85,
            timestamp=datetime.now(UTC),
        )
    )
    db_session.add(
        TokenUsageLog(
            cycle_id="c_gen",
            task_name="chat",
            task_role="chat",
            provider="openai",
            model_name="gpt-4o",
            input_tokens=100,
            output_tokens=50,
            total_tokens=150,
            cost_estimate=9.5,
            timestamp=datetime.now(UTC),
        )
    )
    await db_session.commit()

    agg_cost = await ct.log_cycle_cost(
        db_session,
        100,
        50,
        200,
        100,
        settings={"llm": {"task_roles": {"stage1_fundamental": {"primary": "openai"}}}, "cost_tracking": {}},
        cycle_id="c1",
    )
    assert agg_cost >= 0.0

    est_cost = await ct.log_cycle_cost(
        db_session,
        100,
        50,
        200,
        100,
        settings={"llm": {"default_model": "gpt-4o"}, "cost_tracking": {"daily_budget_usd": 100.0}},
        cycle_id="c_no_rows",
    )
    assert est_cost >= 0.0

    warn_status = await ct.check_and_update_budget_status(
        db_session,
        settings={"cost_tracking": {"daily_budget_usd": 1.0, "weekly_budget_usd": 100.0, "monthly_budget_usd": 500.0}},
        bucket="trading",
    )
    assert warn_status["is_paused"] is False

    db_session.add(
        TokenUsageLog(
            cycle_id="c_over",
            task_name="analyze",
            task_role="chief_analyst",
            provider="openai",
            model_name="gpt-4o",
            input_tokens=10,
            output_tokens=10,
            total_tokens=20,
            cost_estimate=5.0,
            timestamp=datetime.now(UTC),
        )
    )
    await db_session.commit()
    over_status = await ct.check_and_update_budget_status(
        db_session,
        settings={
            "cost_tracking": {
                "daily_budget_usd": 1.0,
                "weekly_budget_usd": 2.0,
                "monthly_budget_usd": 3.0,
                "enforce": True,
            }
        },
        bucket="trading",
    )
    assert over_status["is_paused"] is True and over_status["alerts"]
    assert ct.is_budget_paused_cached("trading") is True
    assert await ct.is_budget_paused(db_session, settings={"cost_tracking": {}}, bucket="trading") is True

    gen_status = await ct.check_and_update_budget_status(
        db_session,
        settings={
            "cost_tracking": {
                "general": {
                    "daily_budget_usd": 5.0,
                    "weekly_budget_usd": 20.0,
                    "monthly_budget_usd": 50.0,
                    "enforce": True,
                }
            }
        },
        bucket="general",
    )
    assert gen_status["is_paused"] is True

    resumed = await ct.check_and_update_budget_status(
        db_session,
        settings={
            "cost_tracking": {"daily_budget_usd": 100.0, "weekly_budget_usd": 200.0, "monthly_budget_usd": 500.0}
        },
        bucket="trading",
    )
    assert resumed["is_paused"] is False

    not_enforced = await ct.check_and_update_budget_status(
        db_session,
        settings={"cost_tracking": {"enforce": False, "daily_budget_usd": 0.01}},
        bucket="trading",
    )
    assert not_enforced["is_paused"] is False

    ct.invalidate_cache()
    hydrated = await ct.hydrate_pause_cache(db_session, settings=None)
    assert hydrated.get("general") is True
    hydrated_cfg = await ct.hydrate_pause_cache(
        db_session, settings={"cost_tracking": {"general": {"daily_budget_usd": 5.0}}}
    )
    assert hydrated_cfg.get("general") is True
    await ct.clear_budget_pause(db_session, bucket="general")
    await ct.clear_budget_pause(db_session, bucket=None)
    assert ct.is_budget_paused_cached("general") is False

    rolling = await ct.get_rolling_7day_cost(db_session)
    assert rolling["cost_7d"] > 0

    eval_res = await ct.evaluate_budget(db_session, settings={"cost_tracking": {"daily_budget_usd": 100.0}})
    assert "is_paused" in eval_res
    assert await ct._check_budget(db_session, [], 0.0, {"cost_tracking": {"daily_budget_usd": 100.0}}) is None

    err_s_tol: Any = _BrokenRollbackSession(fail_execute=True, fail_execute_substr="token_usage_log")
    fallback_res = await ct.check_and_update_budget_status(
        err_s_tol,
        settings={"cost_tracking": {"daily_budget_usd": 10.0}},
        history=[{"timestamp": datetime.now(UTC).isoformat(), "cost_usd": 0.5}],
        bucket="trading",
    )
    assert fallback_res["daily_cost"] >= 0.0
    err_s: Any = _BrokenRollbackSession(fail_execute=True)
    with pytest.raises(OperationalError):
        await ct.hydrate_pause_cache(err_s, settings=None)
    with pytest.raises(OperationalError):
        await ct.is_budget_paused(err_s, settings=None, force_recheck=True, bucket="trading")
    with pytest.raises(OperationalError):
        await ct.clear_budget_pause(err_s, "trading")
    assert (await ct.get_rolling_7day_cost(err_s_tol))["cost_7d"] == 0.0
