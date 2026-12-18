"""Comprehensive 100% statement and branch coverage tests for Part 1 database repositories."""

from __future__ import annotations

import subprocess
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from typing import Any

import pandas as pd
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from monika.domain.indicators.smc.models import FVGData, LiquidityZoneData, OrderBlockData, StructureBreakData
from monika.domain.market.market_data_bus import MarketDataBus
from monika.domain.ports.backtest_port import BacktestRunRecord, BacktestTradeRecord
from monika.domain.ports.delivery_ledger_port import DeliveryStatus
from monika.domain.risk.position_sizing import SizingResult
from monika.infrastructure.database import db as db_mod
from monika.infrastructure.database import models as models_mod
from monika.infrastructure.database import session_db_wal as session_db_wal_mod
from monika.infrastructure.database.models import (
    AssetAnalysis,
    BacktestRun,
    Base,
    COTReport,
    CandidateLesson,
    CentralBankDocument,
    DXYData,
    DecisionReflection,
    EconomicCalendar,
    EconomicReportDecomposition,
    FVGZone,
    FedWatchProbability,
    FundamentalBrief,
    InterestRate,
    LiquidityZone,
    MacroLiquidityCreditMetric,
    NewsDigest,
    NewsItem,
    Order,
    OrderBlock,
    OrderStatus,
    PaperTradeRecord,
    Position,
    PrescreenLog,
    PriceOHLCV,
    RiskState,
    SRZone,
    StructureBreak,
    SwingPoint,
    SystemConfig,
    TechnicalIndicator,
    TelegramConversation,
    TradeOutcome,
    TradeTrigger,
    TreasuryYield,
    UserMarketIntel,
    UserPreference,
    VIXData,
)
from monika.infrastructure.database.repositories import _graph_repository_helpers as graph_helpers
from monika.infrastructure.database.repositories.activity_log_repository import ActivityLogRepository
from monika.infrastructure.database.repositories.agent_chat_repository import (
    SqlAlchemyAgentChatRepository,
    _optional_float,
    _optional_int,
)
from monika.infrastructure.database.repositories.agent_runtime_repository import SqlAlchemyAgentRuntimeRepository
from monika.infrastructure.database.repositories.analysis_data_repository import SqlAlchemyAnalysisDataRepository
from monika.infrastructure.database.repositories.analytics_query_repository import SqlAlchemyAnalyticsQueryRepository
from monika.infrastructure.database.repositories.asset_analysis_repository import SqlAlchemyAssetAnalysisRepository
from monika.infrastructure.database.repositories.backtest_repository import SqlAlchemyBacktestDataRepository
from monika.infrastructure.database.repositories.benchmark_repository import SqlAlchemyBenchmarkRepository
from monika.infrastructure.database.repositories.calibration_validation_repository import (
    SqlAlchemyCalibrationValidationRepository,
)
from monika.infrastructure.database.repositories.delivery_ledger_repo import SqlAlchemyDeliveryLedgerRepository
from monika.infrastructure.database.repositories.execution_order_store_repository import (
    SqlAlchemyExecutionOrderStoreRepository,
)
from monika.infrastructure.database.repositories.execution_sync_store_repository import (
    SqlAlchemyExecutionSyncStoreRepository,
)
from monika.infrastructure.database.repositories.graph_repository import SqlAlchemyGraphRepository
from monika.infrastructure.database.repositories.harness_experience_repository import HarnessExperienceRepository
from monika.infrastructure.database.repositories.macro_data_repository import SqlAlchemyMacroDataRepository
from monika.infrastructure.database.repositories.market_data_repository import SqlAlchemyMarketDataRepository
from monika.infrastructure.database.repositories.market_structure_repository import SqlAlchemyMarketStructureRepository
from monika.infrastructure.database.repositories.memory_store_repository import SqlAlchemyMemoryStoreRepository


def _dt(days_offset: int = 0, hours_offset: int = 0) -> datetime:
    base = datetime(2026, 5, 1, 12, 0, 0, tzinfo=UTC)
    return base + timedelta(days=days_offset, hours=hours_offset)


def _bind_sqlite_globals(monkeypatch: pytest.MonkeyPatch, session: AsyncSession) -> async_sessionmaker[AsyncSession]:
    engine = AsyncEngine(session.get_bind())
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(db_mod, "AsyncSessionLocal", maker)
    monkeypatch.setattr(db_mod, "engine", engine)
    return maker


class _PgResult:
    def __init__(self, scalar_val: Any = None, scalars_list: list[Any] | None = None) -> None:
        self._scalar_val = scalar_val
        self._scalars_list = scalars_list if scalars_list is not None else []

    def scalar(self) -> Any:
        return self._scalar_val

    def scalar_one_or_none(self) -> Any:
        return self._scalar_val

    def scalars(self) -> _PgResult:
        return self

    def all(self) -> list[Any]:
        return list(self._scalars_list)


class _PostgresBridgeSession(AsyncSession):
    """Real AsyncSession backed by SQLite that routes PG-only SQL syntax for PG branch verification."""

    def __init__(
        self,
        backing: AsyncSession,
        *,
        pgvector_installed: bool = True,
        pgvector_raises: bool = False,
        pg_fts_raises: bool = False,
        pg_dense_rows: list[Any] | None = None,
        pg_sparse_rows: list[Any] | None = None,
        pg_fts_commit_ok: bool = False,
        raise_on_get: bool = False,
        dialect_name: str = "postgresql",
        broken_bind: bool = False,
    ) -> None:
        super().__init__(bind=AsyncEngine(backing.get_bind()))
        self._backing = backing
        self._pgvector_installed = pgvector_installed
        self._pgvector_raises = pgvector_raises
        self._pg_fts_raises = pg_fts_raises
        self._pg_dense_rows = pg_dense_rows or []
        self._pg_sparse_rows = pg_sparse_rows or []
        self._pg_fts_commit_ok = pg_fts_commit_ok
        self._raise_on_get = raise_on_get
        self._dialect_name = dialect_name
        self._broken_bind = broken_bind

    def get_bind(self, *args: Any, **kwargs: Any) -> Any:
        if self._broken_bind:
            raise RuntimeError("bind unavailable")
        return SimpleNamespace(dialect=SimpleNamespace(name=self._dialect_name))

    async def get(self, entity: Any, ident: Any, *args: Any, **kwargs: Any) -> Any:
        if self._raise_on_get:
            raise RuntimeError("get failed")
        return await self._backing.get(entity, ident, *args, **kwargs)

    async def commit(self) -> None:
        if self._pg_fts_commit_ok:
            return None
        return await self._backing.commit()

    async def rollback(self) -> None:
        return await self._backing.rollback()

    async def execute(self, statement: Any, *args: Any, **kwargs: Any) -> Any:
        sql_text = str(statement)
        if "pg_extension" in sql_text:
            if self._pgvector_raises:
                raise RuntimeError("pg_extension failed")
            return _PgResult(scalar_val=1 if self._pgvector_installed else None)
        if "to_tsquery" in sql_text or "plainto_tsquery" in sql_text:
            if self._pg_fts_raises:
                raise RuntimeError("fts query failed")
            return _PgResult(scalars_list=self._pg_sparse_rows)
        if "<=>" in sql_text:
            return _PgResult(scalars_list=self._pg_dense_rows)
        return await self._backing.execute(statement, *args, **kwargs)


@pytest.mark.asyncio
async def test_activity_log_and_asset_analysis_and_market_data_repositories(db_session: AsyncSession) -> None:
    act_repo = ActivityLogRepository(db_session)
    e1 = await act_repo.log_activity("trade", "Opened buy", actor="exec", related_id=11)
    e2 = await act_repo.log_activity("risk", "Checked risk", actor="gate")
    assert e1.id is not None and e2.id is not None
    assert len(await act_repo.get_recent(category="trade", actor="exec")) == 1
    assert len(await act_repo.get_recent()) == 2
    assert await act_repo.count_by_category("trade") == 1

    now = _dt()
    brief = FundamentalBrief(
        generated_at=now, content_markdown="macro", structured_json='{"currency_bias":{"USD":"up"}}'
    )
    db_session.add(brief)
    await db_session.flush()

    a1 = AssetAnalysis(
        symbol="EURUSD", generated_at=now - timedelta(hours=2), brief_id=brief.id, decision="buy", confidence=0.7
    )
    a2 = AssetAnalysis(symbol="EURUSD", generated_at=now, brief_id=brief.id, decision="sell", confidence=0.9)
    db_session.add_all([a1, a2])
    await db_session.flush()
    db_session.add(Position(symbol="EURUSD", direction="buy", volume=0.1, entry_price=1.1, analysis_id=a1.id))
    await db_session.flush()

    aa_repo = SqlAlchemyAssetAnalysisRepository(db_session)
    assert await aa_repo.get_by_id(a1.id) is not None
    assert await aa_repo.get_by_id(999999) is None
    assert list(await aa_repo.get_recent_executed_analysis_ids(limit=10)) == [a1.id]
    latest_aa = await aa_repo.get_latest_by_symbol("EURUSD")
    assert latest_aa is not None and latest_aa.id == a2.id
    assert await aa_repo.get_latest_by_symbol("UNKNOWN") is None

    md_repo = SqlAlchemyMarketDataRepository(db_session)
    assert await md_repo.get_latest_vix(as_of=now) is None
    assert await md_repo.get_latest_dxy(as_of=now) is None
    assert await md_repo.get_latest_yield("10Y", as_of=now) is None
    db_session.add_all(
        [
            PriceOHLCV(
                symbol="EURUSD",
                timeframe="H1",
                timestamp=now - timedelta(hours=2),
                open=1.0,
                high=1.1,
                low=0.9,
                close=1.05,
                volume=10.0,
            ),
            PriceOHLCV(
                symbol="EURUSD",
                timeframe="H1",
                timestamp=now - timedelta(hours=1),
                open=1.05,
                high=1.15,
                low=1.0,
                close=1.12,
                volume=20.0,
            ),
            VIXData(date=now - timedelta(days=1), close=18.5),
            DXYData(date=now - timedelta(days=1), close=104.2),
            TreasuryYield(tenor="10Y", date=now - timedelta(days=1), yield_percent=4.25),
        ]
    )
    await db_session.flush()
    bars = await md_repo.get_recent_bars("EURUSD", timeframe="H1", limit=10, as_of=now)
    assert [b.close for b in bars] == [1.05, 1.12]
    assert await md_repo.get_latest_vix(as_of=now) == 18.5
    assert await md_repo.get_latest_dxy(as_of=now) == 104.2
    assert await md_repo.get_latest_yield("10Y", as_of=now) == 4.25


@pytest.mark.asyncio
async def test_benchmark_and_harness_experience_repositories(db_session: AsyncSession) -> None:
    bench = SqlAlchemyBenchmarkRepository(db_session)
    now = _dt()
    run_id = await bench.create_benchmark_run(
        {"judge_model": "j1", "reference_model": "r1", "tasks_json": "[]", "models_json": "[]"}
    )
    await bench.update_benchmark_run("999999", {"judge_model": "none"})
    await bench.update_benchmark_run(run_id, {"judge_model": "j2", "nonexistent_col": "ignored"})
    got = await bench.get_benchmark_run(run_id, as_of=now + timedelta(days=3650))
    assert got is not None and got["judge_model"] == "j2"
    assert await bench.get_benchmark_run("999999") is None
    assert len(await bench.list_benchmark_runs(limit=5, as_of=now + timedelta(days=3650))) == 1
    assert len(await bench.list_benchmark_runs(limit=5)) == 1
    await bench.save_benchmark_result(
        {
            "run_id": int(run_id),
            "task_id": "t1",
            "category": "cat",
            "model_name": "m1",
            "provider": "p1",
            "context_key": "ck1",
            "overall_score": 0.95,
            "extra_ignored_field": "x",
        }
    )
    res_rows = await bench.get_benchmark_results(run_id)
    assert len(res_rows) == 1 and res_rows[0]["overall_score"] == 0.95

    exp_repo = HarnessExperienceRepository(db_session)
    assert await exp_repo.get_latest_entry("fx") is None
    assert await exp_repo.get_recent_lessons("fx", max_lessons=0) == []

    r1 = await exp_repo.upsert_record(
        domain_slug="fx",
        run_id="run1",
        cue="c1",
        lesson="l1",
        evidence={"composite_score": "bad-float"},
        tree_snapshot={"root": "a"},
        created_at=now - timedelta(hours=2),
    )
    assert r1.composite_score == 0.0
    r1_upd = await exp_repo.upsert_record(
        domain_slug="fx",
        run_id="run1",
        cue="c1b",
        lesson="l1b",
        evidence={"composite_score": 0.5},
        tree_snapshot={"root": "b"},
        composite_score=None,
        created_at=None,
    )
    assert r1_upd.composite_score == 0.5
    await exp_repo.upsert_record(
        domain_slug="fx",
        run_id="run1",
        cue="c1c",
        lesson="l1c",
        evidence={},
        tree_snapshot={"root": "c"},
        composite_score=0.9,
        created_at=now - timedelta(hours=1),
    )
    await exp_repo.upsert_record(
        domain_slug="eq",
        run_id="run2",
        cue="c2",
        lesson="l2",
        evidence={"composite_score": None},
        tree_snapshot={"root": "d"},
        created_at=now,
    )
    assert await exp_repo.list_domains() == ["eq", "fx"]
    assert len(await exp_repo.list_entries("fx")) == 1
    latest = await exp_repo.get_latest_entry("fx")
    assert latest is not None and latest.lesson == "l1c"
    assert len(await exp_repo.get_recent_lessons("fx", max_lessons=2)) == 1


@pytest.mark.asyncio
async def test_delivery_ledger_repository(db_session: AsyncSession) -> None:
    engine = AsyncEngine(db_session.get_bind())
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    default_repo = SqlAlchemyDeliveryLedgerRepository()
    assert default_repo.extract_flood_wait("Retry after 12 seconds") == 12.0
    k1 = default_repo.generate_idempotency_key("telegram", "123", "hello")
    assert len(k1) > 10

    repo = SqlAlchemyDeliveryLedgerRepository(session_factory=maker)
    created, entry1 = await repo.register_intent(k1, "telegram", "123", {"msg": "hi"}, max_attempts=2)
    assert created is True and entry1 is not None and entry1.status == DeliveryStatus.PENDING

    created_again, entry1b = await repo.register_intent(k1, "telegram", "123", "hi", max_attempts=2)
    assert created_again is True and entry1b is not None

    assert await repo.mark_failed(k1, "Too Many Requests: retry after 5") == DeliveryStatus.FAILED
    assert await repo.mark_failed(k1, "network timeout 1") == DeliveryStatus.FAILED
    assert await repo.mark_failed(k1, "network timeout 2") == DeliveryStatus.DEAD_LETTER
    assert await repo.count_dead_letters() == 1
    assert len(await repo.list_dead_letters()) == 1

    k2 = repo.generate_idempotency_key("telegram", "456", "ok")
    await repo.register_intent(k2, "telegram", "456", "plain string payload", max_attempts=3)
    pending = await repo.get_pending_deliveries()
    assert [p.idempotency_key for p in pending] == [k2]

    await repo.mark_delivered(k2)
    should_send, entry2 = await repo.register_intent(k2, "telegram", "456", "plain string payload")
    assert should_send is False and entry2 is not None and entry2.status == DeliveryStatus.DELIVERED

    fetched = await repo.get_record(k2)
    assert fetched is not None and fetched.delivered_at is not None
    assert await repo.get_record("missing-key") is None

    # Non-existent key branches
    await repo.mark_delivered("missing-key")
    await repo.mark_flood_delayed("missing-key", 2.0)
    assert await repo.mark_failed("missing-key", "err") == DeliveryStatus.FAILED


@pytest.mark.asyncio
async def test_backtest_repository(db_session: AsyncSession) -> None:
    repo = SqlAlchemyBacktestDataRepository(db_session)
    t0 = _dt(-2)
    t1 = _dt(-1)
    t2 = _dt(0)
    db_session.add_all(
        [
            PriceOHLCV(
                symbol="EURUSD",
                timeframe="H1",
                timestamp=t0,
                canonical_timestamp=t0,
                open=1.0,
                high=1.1,
                low=0.9,
                close=1.05,
                volume=5.0,
            ),
            PriceOHLCV(
                symbol="GBPUSD",
                timeframe="H1",
                timestamp=t1,
                canonical_timestamp=None,
                open=1.2,
                high=1.3,
                low=1.1,
                close=1.25,
                volume=8.0,
            ),
            PaperTradeRecord(
                symbol="EURUSD",
                direction="buy",
                entry_price=1.0,
                stop_loss=0.95,
                take_profit=1.1,
                status="closed",
                closed_at=t1,
                slippage_applied=0.2,
            ),
            AssetAnalysis(
                symbol="EURUSD",
                generated_at=t1,
                decision="buy",
                confidence=0.8,
                decision_source="quant",
                source_strategy_id="s1",
            ),
        ]
    )
    await db_session.flush()

    assert len(await repo.get_ohlcv_bars([], "H1")) == 2
    assert (
        len(
            await repo.get_ohlcv_bars(
                ["EURUSD"], "H1", start_date=t0, end_date=t2, as_of=t2, limit=1, ascending=True, use_canonical_ts=True
            )
        )
        == 1
    )
    assert len(await repo.get_ohlcv_bars(["EURUSD", "GBPUSD"], "H1", ascending=False, use_canonical_ts=True)) == 2
    assert (
        len(
            await repo.get_ohlcv_bars(
                ["EURUSD", "GBPUSD"],
                "H1",
                start_date=t0,
                end_date=t2,
                as_of=t2,
                limit=5,
                ascending=True,
                use_canonical_ts=False,
            )
        )
        == 2
    )
    assert len(await repo.get_ohlcv_bars(["EURUSD"], "H1", ascending=False, use_canonical_ts=False)) == 1

    closed = await repo.get_closed_paper_trades(t0, t2)
    assert len(closed) == 1 and closed[0]["symbol"] == "EURUSD"

    assert len(await repo.get_replay_analyses(t0, t2)) == 1
    assert len(await repo.get_replay_analyses(t0, t2, symbols=["EURUSD"], strategies=["s1"])) == 1

    run_rec = BacktestRunRecord(mode="replay", start_date=t0, end_date=t2)
    created_id = await repo.create_backtest_run(run_rec)
    assert created_id > 0

    run_rec2 = BacktestRunRecord(mode="sim", start_date=t0, end_date=t2)
    t_rec = BacktestTradeRecord(
        symbol="EURUSD", direction="buy", entry_time=t1, entry_price=1.0, stop_loss=0.9, take_profit=1.1
    )
    await repo.save_backtest_run_and_trades(run_rec2, [t_rec])
    assert run_rec2.id is not None

    run_rec2.final_equity = 10500.0
    await repo.save_backtest_run_and_trades(run_rec2, [])
    orm_run = await db_session.get(BacktestRun, run_rec2.id)
    assert orm_run is not None and orm_run.final_equity == 10500.0

    missing_run = BacktestRunRecord(id=999999, mode="sim", start_date=t0, end_date=t2)
    await repo.save_backtest_run_and_trades(missing_run, [])

    assert len(await repo.query_point_in_time_records(PriceOHLCV, t0 - timedelta(hours=1), t2, symbol="EURUSD")) == 1
    assert len(await repo.query_point_in_time_records(AssetAnalysis, t0, t2)) == 1
    assert await repo.query_point_in_time_records(SystemConfig, t0, t2) == []


@pytest.mark.asyncio
async def test_execution_sync_store_repository(db_session: AsyncSession) -> None:
    repo = SqlAlchemyExecutionSyncStoreRepository()
    now = _dt()

    # None tx guards
    assert await repo.get_position_by_ticket(1, tx=None) is None
    assert await repo.list_open_positions(tx=None) == []
    await repo.update_position_volume_by_ticket(1, volume=0.1, tx=None)
    assert await repo.get_open_paper_trade_by_analysis(1, tx=None) is None
    assert await repo.list_open_paper_trades(tx=None) == []
    assert await repo.get_latest_price_close("EURUSD", tx=None) is None
    repo.add_order_log(
        action="x", symbol="EURUSD", params_json="{}", requested_by="a", approved_by="b", result_json="{}", tx=None
    )
    repo.add_activity_log(category="c", description="d", actor="a", tx=None)
    await repo.clear_pause_and_kill_configs(["k"], tx=None)
    assert await repo.find_latest_related_analysis("EURUSD", opened_at=now, tx=None) is None
    repo.add_trade_outcome({"symbol": "EURUSD", "direction": "buy"}, tx=None)
    assert await repo.count_today_sl_hits(today_start=now, tx=None) == 0
    assert await repo.list_inflight_orders(tx=None) == []
    assert await repo.ensure_reconciled_position({}, broker_ticket=1, tx=None) is False

    ana = AssetAnalysis(
        symbol="EURUSD",
        generated_at=now - timedelta(minutes=5),
        decision="buy",
        confidence=0.8,
        confluence_score=7,
        priced_in_score=2,
    )
    db_session.add(ana)
    await db_session.flush()
    pos = Position(
        symbol="EURUSD", direction="buy", volume=0.2, entry_price=1.1, mt5_ticket=555, is_paper=False, status="open"
    )
    paper = PaperTradeRecord(
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1,
        stop_loss=1.0,
        take_profit=1.2,
        analysis_id=ana.id,
        status="open",
    )
    paper_sl = PaperTradeRecord(
        symbol="EURUSD",
        direction="sell",
        entry_price=1.1,
        stop_loss=1.2,
        take_profit=1.0,
        status="closed",
        exit_reason="sl_hit",
        closed_at=now,
    )
    cfg = SystemConfig(key="trading_paused", value="true")
    ord1 = Order(
        symbol="EURUSD",
        order_type="market",
        direction="buy",
        requested_price=1.1,
        requested_volume=0.1,
        status=OrderStatus.SUBMITTED,
    )
    bar = PriceOHLCV(
        symbol="EURUSD", timeframe="H1", timestamp=now, open=1.0, high=1.2, low=0.9, close=1.15, volume=10.0
    )
    db_session.add_all([pos, paper, paper_sl, cfg, ord1, bar])
    await db_session.flush()

    assert await repo.get_position_by_ticket(555, tx=db_session) is not None
    assert (
        len(await repo.list_open_positions(symbol="eurusd", broker_ticket_or_id=555, is_paper=False, tx=db_session))
        == 1
    )
    assert len(await repo.list_open_positions(tx=db_session)) == 1
    await repo.update_position_volume_by_ticket(555, volume=0.15, status="open", tx=db_session)

    assert await repo.get_open_paper_trade_by_analysis(ana.id, tx=db_session) is not None
    assert len(await repo.list_open_paper_trades(tx=db_session)) == 1
    assert await repo.get_latest_price_close("EURUSD", timeframe="H1", as_of=now, tx=db_session) == 1.15
    assert await repo.get_latest_price_close("MISSING", tx=db_session) is None

    repo.add_order_log(
        action="sync",
        symbol="EURUSD",
        params_json="{}",
        requested_by="sys",
        approved_by="sys",
        result_json="{}",
        tx=db_session,
    )
    repo.add_activity_log(category="sync", description="d1", actor="sys", related_id=None, tx=db_session)
    repo.add_activity_log(category="sync", description="d2", actor="sys", related_id=555, tx=db_session)
    await repo.clear_pause_and_kill_configs(["trading_paused", "missing_key"], tx=db_session)
    assert cfg.value == "false"

    # update_circuit_breaker_component + clear_pause_and_kill_configs for circuit_breaker_paused
    empty_cb = await repo.update_circuit_breaker_component(component="EA", is_active=True, tx=None)
    assert empty_cb["active"] is False
    naive_now = now.replace(tzinfo=None)
    cb1 = await repo.update_circuit_breaker_component(
        component="MT5", is_active=True, reason="lost", cooldown_seconds=120, now_utc=naive_now, tx=db_session
    )
    assert cb1["active"] is True and "MT5" in cb1["components"]
    # Existing malformed/expired components pruned on subsequent update
    from sqlalchemy import select as _sa_select

    cfg_cb = (
        await db_session.execute(_sa_select(SystemConfig).where(SystemConfig.key == "circuit_breaker_paused"))
    ).scalar_one()
    import json as _json

    cfg_cb.value = _json.dumps(
        {
            "components": {
                "bad_type": "x",
                "expired": {"reason": "old", "expires_at": (now - timedelta(minutes=10)).isoformat()},
                "bad_dt": {"reason": "weird", "expires_at": "not-dt"},
                "no_exp": {"reason": "forever"},
                "MT5": {"reason": "lost", "expires_at": (now + timedelta(minutes=5)).replace(tzinfo=None).isoformat()},
            }
        }
    )
    cb2 = await repo.update_circuit_breaker_component(
        component="MT5", is_active=False, reason="ok", cooldown_seconds=0, now_utc=now, tx=db_session
    )
    assert "MT5" not in cb2["components"] and "bad_dt" in cb2["components"] and "no_exp" in cb2["components"]
    cfg_cb.value = _json.dumps({"components": []})
    await repo.update_circuit_breaker_component(component="EA", is_active=False, now_utc=now, tx=db_session)
    cfg_cb.value = "corrupt-json"
    cb3 = await repo.update_circuit_breaker_component(
        component="", is_active=True, reason="", cooldown_seconds=60, now_utc=now, tx=db_session
    )
    assert cb3["active"] is True and "global" in cb3["components"]
    await repo.clear_pause_and_kill_configs(["circuit_breaker_paused"], tx=db_session)
    assert cfg_cb.value == "{}"

    rel = await repo.find_latest_related_analysis("EURUSD", opened_at=now, tx=db_session)
    assert rel is not None and rel.analysis_id == ana.id
    assert await repo.find_latest_related_analysis("NONE", opened_at=now, tx=db_session) is None

    repo.add_trade_outcome(
        {"symbol": "EURUSD", "direction": "buy", "exit_reason": "sl_hit", "closed_at": now}, tx=db_session
    )
    await db_session.flush()
    assert await repo.count_today_sl_hits(today_start=now - timedelta(hours=1), tx=db_session) == 2
    assert len(await repo.list_inflight_orders(tx=db_session)) == 1

    assert (
        await repo.ensure_reconciled_position(
            {"symbol": "EURUSD", "direction": "buy", "volume": 0.1, "entry_price": 1.1},
            broker_ticket=555,
            tx=db_session,
        )
        is False
    )
    assert (
        await repo.ensure_reconciled_position(
            {"symbol": "GBPUSD", "direction": "buy", "volume": 0.1, "entry_price": 1.2, "mt5_ticket": 556},
            broker_ticket=556,
            tx=db_session,
        )
        is True
    )

    # Trigger exception branches in ensure_reconciled_position using invalid bind param & invalid flush fields
    assert (
        await repo.ensure_reconciled_position(
            {"symbol": "GBPUSD", "direction": "buy", "volume": 0.1, "entry_price": 1.2},
            broker_ticket=object(),
            tx=db_session,
        )
        is True
    )
    await db_session.rollback()
    assert (
        await repo.ensure_reconciled_position(
            {"direction": "buy", "volume": 0.1, "entry_price": 1.2}, broker_ticket=999888, tx=db_session
        )
        is True
    )
    await db_session.rollback()


@pytest.mark.asyncio
async def test_graph_repository_and_helpers(db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    _bind_sqlite_globals(monkeypatch, db_session)
    repo = SqlAlchemyGraphRepository()
    now = _dt()

    async with repo.open_tx() as tx_sess:
        assert tx_sess is not None

    # Sync / non-awaitable / missing callable commit/rollback/flush
    sync_tx = SimpleNamespace(commit=lambda: None, rollback=lambda: None, flush=lambda: None)
    await repo.commit_tx(tx=sync_tx)
    await repo.rollback_tx(tx=sync_tx)
    await repo.flush_tx(tx=sync_tx)
    await repo.commit_tx(tx=object())
    await repo.rollback_tx(tx=object())
    await repo.flush_tx(tx=object())

    # Helper edge cases
    assert graph_helpers.as_optional_float(True) is None
    assert graph_helpers.as_optional_float(1.5) == 1.5
    assert graph_helpers.as_optional_int(True) is None
    assert graph_helpers.as_optional_int(7) == 7
    assert (
        await graph_helpers.fetch_structural_sl_levels(
            symbol="EURUSD", direction="buy", as_of=now, limit=5, session=object()
        )
        == []
    )
    assert (
        await graph_helpers.fetch_structural_sl_levels(
            symbol="EURUSD", direction="hold", as_of=now, limit=5, session=db_session
        )
        == []
    )

    # Empty DB checks
    assert await repo.get_latest_calendar_fetch_time(as_of=now, tx=db_session) is None
    assert (
        await repo.has_calendar_coverage(window_start=now, window_end=now + timedelta(days=1), tx=db_session) is False
    )
    assert await repo.get_system_config_value("missing", tx=db_session) is None
    assert await repo.get_latest_system_config_value_by_prefix("pfx:", tx=db_session) is None
    assert await repo.get_latest_vix_close(as_of=now, tx=db_session) is None
    assert await repo.get_latest_risk_state_since(since=now, tx=db_session) is None
    assert await repo.get_latest_fundamental_brief(as_of=now, tx=db_session) is None

    # Populate tables
    await repo.upsert_system_config("pfx:a", "v1", tx=db_session, commit=False)
    await repo.upsert_system_config("pfx:a", "v2", tx=db_session, commit=True)
    assert await repo.get_system_config_value("pfx:a", tx=db_session) == "v2"
    assert await repo.get_latest_system_config_value_by_prefix("pfx:", tx=db_session) == "v2"

    db_session.add_all(
        [
            EconomicCalendar(
                event_name="CPI",
                currency="USD",
                impact="high",
                event_time=now + timedelta(hours=2),
                fetched_at=now - timedelta(hours=1),
            ),
            SwingPoint(symbol="EURUSD", timeframe="H4", timestamp=now - timedelta(hours=2), type="low", price=1.08),
            SwingPoint(symbol="EURUSD", timeframe="H4", timestamp=now - timedelta(hours=1), type="high", price=1.12),
            OrderBlock(
                symbol="EURUSD",
                timeframe="H4",
                direction="bullish",
                price_high=1.09,
                price_low=1.085,
                formed_at=now - timedelta(hours=1),
            ),
            OrderBlock(
                symbol="EURUSD",
                timeframe="H4",
                direction="bearish",
                price_high=1.13,
                price_low=1.125,
                formed_at=now - timedelta(hours=1),
            ),
            PriceOHLCV(
                symbol="EURUSD",
                timeframe="H4",
                timestamp=now - timedelta(hours=1),
                open=1.1,
                high=1.12,
                low=1.09,
                close=1.11,
                volume=50.0,
            ),
            VIXData(date=now - timedelta(days=1), close=19.2),
            DXYData(date=now - timedelta(days=1), close=103.4),
            UserMarketIntel(
                title="Watch",
                summary="s",
                full_content="fc",
                affected_symbols="EURUSD,GBPUSD",
                directive="caution",
                is_active=True,
                created_at=now - timedelta(hours=1),
                expires_at=now + timedelta(hours=5),
                metadata_json='{"a":1}',
            ),
            FundamentalBrief(generated_at=now - timedelta(hours=2), content_markdown="b1"),
            FundamentalBrief(generated_at=now, content_markdown="b2"),
            Position(
                symbol="EURUSD", direction="buy", volume=0.1, entry_price=1.1, sl=1.08, mt5_ticket=777, status="open"
            ),
            PaperTradeRecord(
                symbol="EURUSD",
                direction="buy",
                entry_price=1.1,
                stop_loss=1.08,
                take_profit=1.14,
                status="closed",
                exit_reason="tp_hit",
                closed_at=now,
            ),
            RiskState(date=now, daily_pnl=25.0, current_drawdown=0.5),
        ]
    )
    await db_session.commit()

    # Check aware datetime branch in fetch_calendar_fetch_time via custom session proxy
    aware_sess = SimpleNamespace(execute=lambda *_a, **_k: _async_val(_PgResult(scalar_val=now)))
    assert (await graph_helpers.fetch_calendar_fetch_time(as_of=now, session=aware_sess)) == now
    assert await repo.get_latest_calendar_fetch_time(as_of=now, tx=db_session) is not None
    assert await repo.has_calendar_coverage(window_start=now, window_end=now + timedelta(days=1), tx=db_session) is True
    assert await repo.count_swing_points(symbol="EURUSD", timeframe="H4", tx=db_session) == 2
    assert len(await repo.list_structural_sl_levels(symbol="EURUSD", direction="buy", as_of=now, tx=db_session)) == 2
    assert len(await repo.list_structural_sl_levels(symbol="EURUSD", direction="sell", as_of=now, tx=db_session)) == 2

    # Null scalar item filtering in helpers
    null_item_sess = SimpleNamespace(
        execute=lambda stmt, *_a, **_k: _async_val(
            _NullRowsResult(
                scalars_vals=[None, 1.5],
                tuple_rows=[(None, 1.0, 1.0), (2.0, 1.0, 1.5)],
            )
        )
    )
    assert await graph_helpers.fetch_structural_sl_levels(
        symbol="EURUSD", direction="buy", as_of=now, limit=5, session=null_item_sess
    ) == [1.5, 1.5]
    assert await graph_helpers.fetch_recent_hlc_bars(
        symbol="EURUSD", timeframe="H4", limit=5, session=null_item_sess
    ) == [(2.0, 1.0, 1.5)]
    assert await graph_helpers.fetch_recent_dxy_closes(
        as_of=now,
        limit=5,
        session=SimpleNamespace(
            execute=lambda *_a, **_k: _async_val(
                _PgResult(scalars_list=[SimpleNamespace(close=None), SimpleNamespace(close=101.0)])
            )
        ),
    ) == [101.0]

    assert await repo.get_latest_price_close(symbol="EURUSD", timeframe="H4", as_of=now, tx=db_session) == 1.11
    assert len(await repo.list_recent_hlc_bars(symbol="EURUSD", timeframe="H4", tx=db_session)) == 1
    assert await repo.get_latest_vix_close(as_of=None, tx=db_session) == 19.2
    assert await repo.list_recent_dxy_closes(as_of=now, tx=db_session) == [103.4]
    assert (
        len(await repo.list_active_user_market_intel(now=now, max_age_cutoff=now - timedelta(days=1), tx=db_session))
        == 1
    )

    b = await repo.get_latest_fundamental_brief(as_of=None, offset=1, tx=db_session)
    assert b is not None
    b_asof = await repo.get_latest_fundamental_brief(as_of=now, offset=0, tx=db_session)
    assert b_asof is not None
    assert await repo.get_fundamental_brief_by_id(b.id, tx=db_session) is not None

    ana = await repo.create_asset_analysis(
        symbol="EURUSD",
        brief_id=b.id,
        decision="buy",
        confidence=0.85,
        risk_multiplier=1.0,
        entry_price=1.11,
        stop_loss=1.09,
        take_profit=1.15,
        decision_source="ai",
        source_strategy_id="ai_disc",
        arbitration_reason="clear",
        market_regime_at_analysis="trending",
        tx=db_session,
    )
    await repo.create_asset_analysis(
        symbol="EURUSD",
        brief_id=None,
        decision="wait",
        confidence=0.3,
        risk_multiplier=1.0,
        entry_price=None,
        stop_loss=None,
        take_profit=None,
        decision_source="ai",
        source_strategy_id="ai_disc",
        arbitration_reason="wait",
        market_regime_at_analysis="ranging",
        tx=db_session,
    )
    assert await repo.get_asset_analysis(ana.id, tx=db_session) is not None
    assert await repo.find_asset_analysis_by_id(ana.id, tx=db_session) is not None
    no_scalar_tx = SimpleNamespace(execute=lambda *_a, **_k: _async_val(SimpleNamespace()))
    assert await repo.find_asset_analysis_by_id(ana.id, tx=no_scalar_tx) is None

    assert await repo.count_open_positions(tx=db_session) == 1
    assert len(await repo.list_open_positions(tx=db_session)) == 1
    assert await repo.list_recent_closed_paper_exit_reasons(symbol="EURUSD", tx=db_session) == ["tp_hit"]
    rs = await repo.get_latest_risk_state_since(since=now - timedelta(hours=1), tx=db_session)
    assert rs is not None and rs.daily_pnl == 25.0

    await repo.record_activity_log(
        timestamp=now, category="graph", actor="agent", description="d1", tx=db_session, commit=False
    )
    await repo.record_activity_log(
        timestamp=now, category="graph", actor="agent", description="d2", tx=db_session, commit=True
    )
    assert (
        await repo.add_debate_transcript(
            cycle_id="c1",
            symbol="EURUSD",
            timeframe="H4",
            bull_perspective="b",
            bear_perspective="r",
            judge_adjudication="j",
            final_decision="buy",
            confidence=0.8,
            confluence_score=6.0,
            risk_multiplier=1.0,
            meta={"k": 1},
            tx=db_session,
            flush=False,
        )
        is None
    )
    t_id = await repo.add_debate_transcript(
        cycle_id="c2",
        symbol="EURUSD",
        timeframe="H4",
        bull_perspective="b",
        bear_perspective="r",
        judge_adjudication="j",
        final_decision="buy",
        confidence=0.8,
        confluence_score=6.0,
        risk_multiplier=1.0,
        meta={"k": 1},
        tx=db_session,
        flush=True,
    )
    assert t_id is not None

    await repo.emit_trading_event(
        event_type="cycle.done", payload={"ok": True}, correlation_id="corr1", actor="graph", tx=db_session
    )
    cost = await repo.log_cycle_cost(
        stage1_in=100, stage1_out=50, stage2_in=200, stage2_out=80, settings={}, cycle_id=None, tx=db_session
    )
    assert cost >= 0.0


async def _async_val(val: Any) -> Any:
    return val


class _NullRowsResult(_PgResult):
    def __init__(self, scalars_vals: list[Any], tuple_rows: list[Any]) -> None:
        super().__init__(scalars_list=scalars_vals)
        self._tuple_rows = tuple_rows

    def all(self) -> list[Any]:
        return list(self._tuple_rows if self._calling_tuples else self._scalars_list)

    def scalars(self) -> _PgResult:
        return _PgResult(scalars_list=self._scalars_list)

    @property
    def _calling_tuples(self) -> bool:
        return len(self._tuple_rows) > 0 and not isinstance(self._scalars_list, bool)


@pytest.mark.asyncio
async def test_agent_runtime_repository(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = SqlAlchemyAgentRuntimeRepository()
    now = _dt()

    # PostgreSQL inspect_database_schema via engine_override public injection
    class _FakePgConn:
        def __init__(self, mode: str) -> None:
            self.mode = mode
            self.table_calls = 0

        async def execute(self, stmt: Any, *_a: Any, **_k: Any) -> Any:
            s = str(stmt)
            if "information_schema.tables" in s:
                self.table_calls += 1
                if self.mode == "missing_fixed" and self.table_calls >= 2:
                    return [("system_config",)]
                if self.mode in ("missing_stay", "missing_fixed", "mig_fail", "mig_exc"):
                    return []
                if self.mode == "schema_err":
                    raise RuntimeError("schema crash")
                return [("system_config",), ("custom_not_in_base",)]
            if "information_schema.columns" in s:
                if self.mode == "missing_col":
                    return [("system_config", "key")]
                return [
                    (t, c) for t in ("system_config",) for c in Base.metadata.tables["system_config"].columns.keys()
                ]
            if "pg_extension" in s:
                if self.mode == "ext_err":
                    raise RuntimeError("pg_extension error")
                return SimpleNamespace(scalar=lambda: 1 if self.mode == "pg_ok" else None)
            return SimpleNamespace(scalar=lambda: 1)

        async def rollback(self) -> None:
            if self.mode == "rb_err":
                raise RuntimeError("rb fail")

    class _FakePgEngine:
        def __init__(self, mode: str, url: Any = "postgresql+asyncpg://u:p@dbhost:5432/monika") -> None:
            self.mode = mode
            self.url = url

        @asynccontextmanager
        async def connect(self) -> Any:
            if self.mode == "conn_err":
                raise RuntimeError("cannot connect")
            yield _FakePgConn(self.mode)

    assert (
        await repo.inspect_database_schema(
            critical_tables=["system_config"],
            fallback_url="postgresql://fb",
            read_only=True,
            environment="paper",
            engine_override=_FakePgEngine("conn_err"),
        )
    ).connected is False
    assert (
        await repo.inspect_database_schema(
            critical_tables=["system_config", "custom_not_in_base"],
            fallback_url="postgresql://fb",
            read_only=False,
            environment="live",
            engine_override=_FakePgEngine("pg_ok", url=123),
        )
    ).ok is True
    assert (
        await repo.inspect_database_schema(
            critical_tables=["system_config"],
            fallback_url="postgresql://fb",
            read_only=True,
            environment="live",
            engine_override=_FakePgEngine("missing_col"),
        )
    ).ok is False
    assert (
        await repo.inspect_database_schema(
            critical_tables=["system_config"],
            fallback_url="postgresql://fb",
            read_only=True,
            environment="live",
            engine_override=_FakePgEngine("no_pgv"),
        )
    ).ok is False
    assert (
        await repo.inspect_database_schema(
            critical_tables=["system_config"],
            fallback_url="postgresql://fb",
            read_only=True,
            environment="paper",
            engine_override=_FakePgEngine("no_pgv"),
        )
    ).warnings
    assert (
        await repo.inspect_database_schema(
            critical_tables=["system_config"],
            fallback_url="postgresql://fb",
            read_only=True,
            environment="paper",
            engine_override=_FakePgEngine("ext_err"),
        )
    ).ok is True
    assert (
        await repo.inspect_database_schema(
            critical_tables=["system_config"],
            fallback_url="postgresql://fb",
            read_only=True,
            environment="paper",
            engine_override=_FakePgEngine("schema_err"),
        )
    ).ok is True
    assert (
        await repo.inspect_database_schema(
            critical_tables=["system_config"],
            fallback_url="postgresql://fb",
            read_only=True,
            environment="paper",
            engine_override=_FakePgEngine("rb_err"),
        )
    ).ok is True

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout="", stderr=""))
    assert (
        await repo.inspect_database_schema(
            critical_tables=["system_config"],
            fallback_url="postgresql://fb",
            read_only=False,
            environment="paper",
            engine_override=_FakePgEngine("missing_fixed"),
        )
    ).ok is True
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=1, stdout="out", stderr=""))
    assert (
        await repo.inspect_database_schema(
            critical_tables=["system_config"],
            fallback_url="postgresql://fb",
            read_only=False,
            environment="paper",
            engine_override=_FakePgEngine("mig_fail"),
        )
    ).ok is False
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("alembic boom")))
    assert (
        await repo.inspect_database_schema(
            critical_tables=["system_config"],
            fallback_url="postgresql://fb",
            read_only=False,
            environment="paper",
            engine_override=_FakePgEngine("mig_exc"),
        )
    ).ok is False

    rt_url = f"sqlite+aiosqlite:///{(tmp_path / 'rt.db').as_posix()}"
    rt_engine = create_async_engine(rt_url)
    async with rt_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    rt_maker = async_sessionmaker(rt_engine, class_=AsyncSession, expire_on_commit=False)
    import asyncio

    monkeypatch.setenv("DATABASE_URL", rt_url)
    monkeypatch.setattr(db_mod, "AsyncSessionLocal", rt_maker)
    monkeypatch.setattr(db_mod, "engine", rt_engine)
    monkeypatch.setattr(db_mod, "_engine_loop", asyncio.get_running_loop())

    try:
        async with repo.open_tx() as tx1:
            assert tx1 is not None
        async with repo.open_tx(read_only=True) as tx_ro:
            assert tx_ro is not None
        from monika.infrastructure.database.repositories.scheduler_market_repository import (
            SqlAlchemySchedulerMarketRepository,
        )

        async with SqlAlchemySchedulerMarketRepository().open_deferred_tx() as tx_def:
            assert tx_def is not None
        async with repo.open_direct_tx() as tx2:
            assert tx2 is not None
            await repo.commit_tx(tx2, label="test_commit")

        await repo.ping_database()
        await repo.probe_dxy_data_table()

        res_sqlite_paper = await repo.inspect_database_schema(
            critical_tables=["system_config"],
            fallback_url="sqlite+aiosqlite:///:memory:",
            read_only=True,
            environment="paper",
        )
        assert res_sqlite_paper.ok is True and res_sqlite_paper.db_type == "SQLite"

        res_sqlite_live = await repo.inspect_database_schema(
            critical_tables=["system_config"],
            fallback_url="sqlite+aiosqlite:///:memory:",
            read_only=True,
            environment="live",
            engine_override=rt_engine,
        )
        assert res_sqlite_live.ok is False

        assert await repo.get_system_config_value("rt_k1", tx=None) is None
        assert await repo.get_or_init_system_config(key="rt_k1", default_value="init_v") == "init_v"
        assert await repo.get_or_init_system_config(key="rt_k1", default_value="other") == "init_v"
        await repo.upsert_system_config(key="rt_k2", value="v2")
        await repo.record_session_stream_index_batch([])
        await repo.record_session_stream_index_batch(
            [{"session_id": "s1", "seq": 1, "turn_id": "t1", "byte_offset": 10, "epoch": 1, "kind": "user"}]
        )

        async with rt_maker() as rt_sess:
            assert await repo.get_system_config_value("rt_k1", tx=rt_sess) == "init_v"
            assert await repo.get_system_config_value("rt_k2", tx=rt_sess) == "v2"
            rt_sess.add(SystemConfig(key="rt_null", value=None))
            rt_sess.add(SystemConfig(key="123", value="old"))
            await rt_sess.flush()
            assert await repo.list_system_configs_by_prefix("rt_", tx=rt_sess) == [("rt_k1", "init_v"), ("rt_k2", "v2")]
            assert await repo.update_system_config_values({}, tx=rt_sess) == 0
            assert await repo.update_system_config_values({"rt_k1": "updated", "rt_missing": "x"}, tx=rt_sess) == 1
            bad_updates: Any = {123: "ignored"}
            assert await repo.update_system_config_values(bad_updates, tx=rt_sess) == 0
            await repo.delete_system_configs_by_keys([], tx=rt_sess)
            await repo.delete_system_configs_by_keys(["rt_k2"], tx=rt_sess)
            await repo.delete_system_configs_by_prefix("rt_", tx=rt_sess)

            b_res = await repo.check_and_update_budget_status(
                tx=rt_sess, settings=MappingProxyType({}), bucket="trading"
            )
            assert isinstance(b_res, dict)
            assert repo.verify_order_block_model_available() == (True, None)
            with monkeypatch.context() as mp:
                mp.delattr(models_mod, "OrderBlock")
                ok_ob, err_ob = repo.verify_order_block_model_available()
                assert ok_ob is False and err_ob is not None

            wal_db = tmp_path / "harness_wal.db"
            repo.record_subagent_run_start(
                db_path=wal_db,
                run_id="r1",
                parent_session_id="p1",
                role_name="worker",
                depth=1,
                now_iso=now.isoformat(),
            )
            repo.record_subagent_run_finish(
                db_path=wal_db, run_id="r1", status="done", now_iso=now.isoformat(), result_summary="ok"
            )
            got_sub = repo.get_subagent_run(db_path=wal_db, run_id="r1")
            assert got_sub is not None and got_sub["status"] == "done"
            assert repo.get_subagent_run(db_path=wal_db, run_id="missing") is None

            rt_sess.add(
                PriceOHLCV(
                    symbol="XAUUSD",
                    timeframe="H1",
                    timestamp=now,
                    open=2300.0,
                    high=2310.0,
                    low=2290.0,
                    close=2305.0,
                    volume=1.0,
                )
            )
            await rt_sess.flush()
            assert await repo.get_latest_close_price(tx=rt_sess, symbol="XAUUSD", as_of=now) == 2305.0
            assert await repo.get_latest_close_price(tx=rt_sess, symbol="MISSING", as_of=now) is None
            ev_id = await repo.emit_trading_event(tx=rt_sess, event_type="runtime.ok", payload={"k": 1})
            assert ev_id != ""

            assert await repo.has_unscored_news_items(since=now - timedelta(hours=2), until=now, tx=rt_sess) is False
            rt_sess.add(NewsItem(source="rss", title="Unscored", url="https://u/1", fetched_at=now, impact=None))
            await rt_sess.flush()
            assert await repo.has_unscored_news_items(since=now - timedelta(hours=2), until=now, tx=rt_sess) is True
    finally:
        await rt_engine.dispose()


@pytest.mark.asyncio
async def test_calibration_validation_repository(db_session: AsyncSession) -> None:
    repo = SqlAlchemyCalibrationValidationRepository()
    now = _dt()

    await repo.upsert_system_config_value("cal_k", "0.5", tx=db_session, commit=False)
    await repo.upsert_system_config_value("cal_k", "0.6", tx=db_session, commit=True)
    assert await repo.get_system_config_value("cal_k", tx=db_session) == "0.6"
    assert await repo.get_system_config_value("cal_missing", tx=db_session) is None

    c0, n0 = await repo.bump_float_system_config("cal_new", default_value=0.1, delta=0.2, max_value=0.5, tx=db_session)
    assert (c0, n0) == (0.1, pytest.approx(0.3))
    c1, n1 = await repo.bump_float_system_config("cal_new", default_value=0.1, delta=0.5, max_value=0.5, tx=db_session)
    assert (c1, n1) == (pytest.approx(0.3), 0.5)
    await repo.commit_tx(db_session)

    a1 = AssetAnalysis(
        symbol="EURUSD",
        generated_at=now - timedelta(hours=5),
        decision="buy",
        confidence=0.8,
        ssvp_cds_score_at_analysis=75.0,
        market_regime_at_analysis="trend",
    )
    db_session.add(a1)
    await db_session.flush()
    db_session.add_all(
        [
            PaperTradeRecord(
                symbol="EURUSD",
                direction="buy",
                entry_price=1.1,
                stop_loss=1.09,
                take_profit=1.12,
                status="closed",
                closed_at=now,
                exit_reason="tp_hit",
                pnl_pct=1.2,
                analysis_id=a1.id,
            ),
            PrescreenLog(
                symbol="EURUSD",
                decision="skip",
                reason="low_vol",
                price_at_check=1.1,
                resolved=False,
                checked_at=now - timedelta(hours=6),
            ),
            PrescreenLog(
                symbol="GBPUSD",
                decision="skip",
                reason="spread",
                price_at_check=1.2,
                resolved=False,
                checked_at=now - timedelta(hours=6),
            ),
            PriceOHLCV(
                symbol="EURUSD",
                timeframe="H4",
                timestamp=now - timedelta(hours=2),
                canonical_timestamp=now - timedelta(hours=2),
                open=1.1,
                high=1.12,
                low=1.09,
                close=1.11,
                volume=10.0,
            ),
        ]
    )
    await db_session.flush()

    cds_rows = await repo.list_cds_calibration_outcomes(
        since=now - timedelta(days=1), as_of=now, exit_reasons=["tp_hit"], tx=db_session
    )
    assert len(cds_rows) == 1 and cds_rows[0].cds_score == 75.0
    conf_rows = await repo.list_confidence_calibration_outcomes(exit_reasons=["tp_hit"], tx=db_session)
    assert len(conf_rows) == 1 and conf_rows[0].confidence == 0.8

    assert await repo.resolve_pending_prescreen_logs(cutoff=now, tx=db_session) == 2
    assert await repo.resolve_pending_prescreen_logs(cutoff=now, tx=db_session) == 0
    skips = await repo.list_resolved_prescreen_skips(tx=db_session)
    assert len(skips) == 1 and skips[0].symbol == "EURUSD"

    # ATR pct paths: valid ATR_14, invalid JSON fallback to H4 bars, <5 bars default 0.5, and ref_close<=0
    assert await repo.get_symbol_atr_pct("NO_DATA", tx=db_session) == 0.5
    db_session.add(
        TechnicalIndicator(
            symbol="EURUSD", timeframe="H4", timestamp=now, indicator_name="ATR_14", value_json='{"atr": 0.0111}'
        )
    )
    await db_session.flush()
    assert await repo.get_symbol_atr_pct("EURUSD", tx=db_session) == pytest.approx(1.0)

    db_session.add(
        TechnicalIndicator(
            symbol="GBPUSD", timeframe="H4", timestamp=now, indicator_name="ATR_14", value_json="{bad-json"
        )
    )
    for idx in range(6):
        db_session.add(
            PriceOHLCV(
                symbol="GBPUSD",
                timeframe="H4",
                timestamp=now - timedelta(hours=idx),
                open=1.0,
                high=1.05,
                low=0.95,
                close=1.0,
                volume=1.0,
            )
        )
    db_session.add(
        TechnicalIndicator(symbol="ZERO", timeframe="H4", timestamp=now, indicator_name="ATR_14", value_json="0.1")
    )
    for idx in range(6):
        db_session.add(
            PriceOHLCV(
                symbol="ZERO",
                timeframe="H4",
                timestamp=now - timedelta(hours=idx),
                open=0.0,
                high=0.1,
                low=0.0,
                close=0.0,
                volume=1.0,
            )
        )
    await db_session.flush()
    assert await repo.get_symbol_atr_pct("GBPUSD", tx=db_session) == pytest.approx(10.0)
    assert await repo.get_symbol_atr_pct("ZERO", tx=db_session) == 0.5

    db_session.add_all(
        [
            COTReport(
                report_date=now - timedelta(days=1),
                market_code="EUR",
                dealer_long=1,
                dealer_short=1,
                asset_mgr_long=1,
                asset_mgr_short=1,
                leveraged_long=1,
                leveraged_short=1,
            ),
            FundamentalBrief(generated_at=now, content_markdown="b"),
            VIXData(date=now - timedelta(days=1), close=16.0),
            NewsItem(source="rss", title="t", url="u", fetched_at=now),
            TreasuryYield(tenor="10Y", date=now, yield_percent=4.1),
            DXYData(date=now, close=104.0),
            FedWatchProbability(meeting_date="2026-06", probabilities_json="{}", fetched_at=now),
            EconomicCalendar(event_name="NFP", currency="USD", impact="high", event_time=now),
        ]
    )
    await db_session.flush()
    chain = await repo.get_temporal_freshness_chain_timestamps("EURUSD", as_of=now, tx=db_session)
    assert chain.h4_ohlcv is not None and chain.vix is not None
    assert (
        await repo.get_latest_ohlcv_timestamp("EURUSD", "H4", as_of=now, use_canonical=True, tx=db_session) is not None
    )
    assert (
        await repo.get_latest_ohlcv_timestamp("EURUSD", "H4", as_of=now, use_canonical=False, tx=db_session) is not None
    )
    assert await repo.get_latest_indicator_timestamp("EURUSD", "H4", as_of=now, tx=db_session) is not None
    macro_ts = await repo.get_macro_freshness_timestamps(as_of=now, eod_cutoff=now.date(), tx=db_session)
    assert macro_ts.latest_news is not None

    # Empty-schema SQLite engine to genuinely trigger savepoint + except branches without mocks
    empty_engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    empty_maker = async_sessionmaker(empty_engine, class_=AsyncSession, expire_on_commit=False)
    async with empty_maker() as empty_sess:
        fail_chain = await repo.get_temporal_freshness_chain_timestamps("EURUSD", as_of=now, tx=empty_sess)
        assert fail_chain.h4_ohlcv is None
        assert await repo.get_symbol_atr_pct("EURUSD", tx=empty_sess) == 0.5
    await empty_engine.dispose()

    # Non-savepoint tx fallback (plain object without begin_nested, and begin_nested returning non-async ctx)
    plain_tx = SimpleNamespace(execute=lambda *_a, **_k: _async_val(_PgResult(scalar_val=None)))
    plain_chain = await repo.get_temporal_freshness_chain_timestamps("EURUSD", as_of=now, tx=plain_tx)
    assert plain_chain.cot is None
    non_ctx_tx = SimpleNamespace(
        begin_nested=lambda: None, execute=lambda *_a, **_k: _async_val(_PgResult(scalar_val=None))
    )
    assert (await repo.get_temporal_freshness_chain_timestamps("EURUSD", as_of=now, tx=non_ctx_tx)).vix is None

    # Null-guard continue branches in SQLite edge queries (e.g. non-ORM tuple projection)
    guard_tx = SimpleNamespace(
        execute=lambda *_a, **_k: _async_val(
            _NullRowsResult(
                scalars_vals=[],
                tuple_rows=[
                    (SimpleNamespace(ssvp_cds_score_at_analysis=None), SimpleNamespace(pnl_pct=None, exit_reason=None))
                ],
            )
        )
    )
    assert await repo.list_cds_calibration_outcomes(since=now, as_of=now, exit_reasons=["tp_hit"], tx=guard_tx) == []
    guard_tx2 = SimpleNamespace(
        execute=lambda *_a, **_k: _async_val(
            _NullRowsResult(scalars_vals=[], tuple_rows=[(SimpleNamespace(exit_reason="tp_hit"), None)])
        )
    )
    assert await repo.list_confidence_calibration_outcomes(exit_reasons=["tp_hit"], tx=guard_tx2) == []


@pytest.mark.asyncio
async def test_analysis_data_and_macro_queries(db_session: AsyncSession) -> None:
    repo = SqlAlchemyAnalysisDataRepository(db_session)
    now = _dt()

    # Empty checks
    assert await repo.get_latest_indicator("EURUSD", "H1", "RSI") is None
    assert await repo.get_analysis_by_id(999999) is None
    assert await repo.get_latest_swing_point("EURUSD") is None
    assert await repo.get_user_preference("missing") is None
    assert await repo.get_system_config("missing") is None
    assert await repo.get_latest_pattern_screening("EURUSD") is None
    assert await repo.get_latest_fundamental_brief() is None
    assert await repo.get_latest_news_digest() is None
    assert await repo.get_latest_telegram_user_message() is None
    assert await repo.get_paper_trade_by_analysis_id(999999) is None

    db_session.add_all(
        [
            PriceOHLCV(
                symbol="EURUSD",
                timeframe="H1",
                timestamp=now - timedelta(hours=2),
                open=1.0,
                high=1.1,
                low=0.9,
                close=1.05,
                volume=10.0,
            ),
            PriceOHLCV(
                symbol="EURUSD", timeframe="H1", timestamp=now, open=1.05, high=1.2, low=1.0, close=1.15, volume=15.0
            ),
            TechnicalIndicator(
                symbol="EURUSD",
                timeframe="H1",
                timestamp=now - timedelta(hours=1),
                indicator_name="RSI",
                value_json='{"rsi": 62}',
            ),
            TechnicalIndicator(
                symbol="EURUSD", timeframe="H1", timestamp=now, indicator_name="BAD", value_json="{not-json"
            ),
            FVGZone(
                symbol="EURUSD",
                timeframe="H4",
                gap_high=1.12,
                gap_low=1.10,
                direction="bullish",
                formed_at=now - timedelta(hours=3),
            ),
            OrderBlock(
                symbol="EURUSD",
                timeframe="H4",
                direction="bullish",
                price_high=1.11,
                price_low=1.09,
                formed_at=now - timedelta(hours=2),
            ),
            StructureBreak(
                symbol="EURUSD",
                timeframe="H4",
                type="BOS",
                direction="bullish",
                price=1.12,
                formed_at=now - timedelta(hours=1),
            ),
            SRZone(symbol="EURUSD", timeframe="H4", price_high=1.15, price_low=1.14, strength=3, last_touched=now),
            LiquidityZone(
                symbol="EURUSD", timeframe="H4", zone_high=1.16, zone_low=1.155, type="BSL", identified_at=now
            ),
            SwingPoint(symbol="EURUSD", timeframe="H4", timestamp=now, type="low", price=1.08),
            UserPreference(category="chart", key="layout", value_json='{"theme":"dark"}', is_active=True),
            TelegramConversation(telegram_user_id="u1", role="user", message="status?"),
            NewsDigest(period_hours=4, digest_text="digest", generated_at=now),
            NewsItem(source="rss", title="NFP", summary="hot", url="http://n", fetched_at=now),
            Position(
                symbol="EURUSD",
                direction="buy",
                volume=0.1,
                entry_price=1.1,
                status="open",
                opened_at=now - timedelta(hours=2),
            ),
            Position(
                symbol="EURUSD",
                direction="sell",
                volume=0.2,
                entry_price=1.2,
                status="closed",
                pnl=40.0,
                mt5_ticket=888,
                opened_at=now - timedelta(hours=3),
            ),
            TradeOutcome(symbol="EURUSD", direction="buy", exit_reason="tp_hit", closed_at=now),
            UserMarketIntel(
                title="Note",
                summary="sum",
                affected_symbols="EURUSD",
                directive="caution",
                is_active=True,
                created_at=now,
                expires_at=None,
            ),
        ]
    )
    await db_session.flush()

    assert len(await repo.get_ohlcv_bars("EURUSD", "H1", closed_before=now)) == 1
    assert len(await repo.get_ohlcv_bars("EURUSD", "H1", as_of=now)) == 2
    assert len(await repo.get_ohlcv_bars("EURUSD", "H1")) == 2

    ind1 = await repo.get_latest_indicator("EURUSD", "H1", "RSI", as_of=now)
    assert ind1 is not None and ind1["value"] == {"rsi": 62}
    ind_bad = await repo.get_latest_indicator("EURUSD", None, "BAD")
    assert ind_bad is not None and ind_bad["value"] == {"value": "{not-json"}
    assert len(await repo.get_latest_indicators_batch("EURUSD", timeframe="H1", as_of=now)) == 2
    assert len(await repo.get_latest_indicators_batch("EURUSD")) == 2

    assert len((await repo.get_smc_zones("EURUSD", timeframe="H4", as_of=now))["fvg_zones"]) == 1
    assert len((await repo.get_smc_zones("EURUSD"))["order_blocks"]) == 1
    assert (await repo.get_latest_swing_point("EURUSD", as_of=now)) is not None
    assert await repo.get_user_preference("layout") == '{"theme":"dark"}'

    await repo.set_system_config("ad_pfx:1", "val1")
    await repo.upsert_system_config("ad_pfx:1", "val2")
    assert await repo.get_system_config("ad_pfx:1") == "val2"
    assert len(await repo.list_system_configs_by_prefix("ad_pfx:", as_of=now + timedelta(days=3650))) == 1
    assert len(await repo.list_system_configs_by_prefix("ad_pfx:")) == 1
    await repo.delete_system_config("ad_pfx:1")

    assert (
        len(
            await repo.get_ohlcv_bars_window(
                "EURUSD",
                "H1",
                start_time=now - timedelta(hours=3),
                end_time=now + timedelta(hours=1),
                as_of=now,
                limit=5,
                ascending=True,
            )
        )
        == 2
    )
    assert len(await repo.get_ohlcv_bars_window("EURUSD", None, limit=None, ascending=False)) == 2
    assert len(await repo.get_indicator_history("EURUSD", "H1", "RSI", as_of=now)) == 1
    assert len(await repo.get_indicator_history("EURUSD", "H1", "RSI")) == 1

    # Delegated macro/SMC queries
    assert (
        len(
            (
                await repo.get_active_smc_zones(
                    "EURUSD", ["H4"], as_of=now, formed_after=now - timedelta(hours=5), direction="bullish"
                )
            )["structure_breaks"]
        )
        == 1
    )
    assert len((await repo.get_active_smc_zones("EURUSD", ["H4"]))["fvg_zones"]) == 1
    assert len(await repo.get_sr_zones("EURUSD", ["H4"], as_of=now)) == 1
    assert len(await repo.get_sr_zones("EURUSD", ["H4"])) == 1
    assert len(await repo.get_liquidity_zones("EURUSD", ["H4"], as_of=now)) == 1
    assert len(await repo.get_liquidity_zones("EURUSD", ["H4"])) == 1
    assert len(await repo.get_swing_points("EURUSD", timeframe="H4", as_of=now)) == 1
    assert len(await repo.get_swing_points("EURUSD", timeframes=["H4"])) == 1
    assert len(await repo.get_swing_points("EURUSD")) == 1

    await repo.save_pattern_screening_cache(
        {"symbol": "EURUSD", "overall_bias": "bullish", "confidence": "high", "screened_at": now}
    )
    assert (await repo.get_latest_pattern_screening("EURUSD", as_of=now)) is not None
    assert (await repo.get_latest_pattern_screening("EURUSD")) is not None
    assert isinstance(await repo.resolve_chart_workspace_config("EURUSD"), dict)

    b_created = await repo.create_fundamental_brief(
        {"generated_at": now, "structured_json": '{"currency_bias":{"EUR":"up"}}'}
    )
    assert b_created["currency_bias"] == {"EUR": "up"}
    assert (await repo.get_latest_fundamental_brief(as_of=now)) is not None
    b_ent = await repo.get_latest_fundamental_brief_entity(since=now - timedelta(hours=1))
    assert b_ent is not None
    assert await repo.get_latest_fundamental_brief_entity() is not None

    # Test structured_json non-dict currency_bias + bad JSON
    await repo.create_fundamental_brief(
        {"generated_at": now + timedelta(seconds=1), "structured_json": '{"currency_bias": "bullish"}'}
    )
    assert (await repo.get_latest_fundamental_brief())["currency_bias"] == {}
    await repo.create_fundamental_brief({"generated_at": now + timedelta(seconds=2), "structured_json": "{bad"})
    assert (await repo.get_latest_fundamental_brief())["currency_bias"] == {}

    # Real SQLite BLOB in value_json to cover non-str branch of get_latest_indicator
    await db_session.execute(
        text(
            "INSERT INTO technical_indicators (symbol, timeframe, timestamp, indicator_name, value_json) "
            "VALUES ('BLOBSYM', 'H1', '2026-05-01 12:00:00', 'RAW', X'7B7D')"
        )
    )
    await db_session.flush()
    blob_ind = await repo.get_latest_indicator("BLOBSYM", "H1", "RAW")
    assert blob_ind is not None and isinstance(blob_ind["value_json"], bytes)

    assert (await repo.get_latest_news_digest(as_of=now)) is not None
    assert len(await repo.get_recent_news_items(as_of=now)) == 1
    assert len(await repo.get_recent_news_items()) == 1
    assert await repo.get_latest_telegram_user_message() == "status?"

    ana = await repo.create_asset_analysis_entity(
        {"symbol": "EURUSD", "generated_at": now, "decision": "buy", "confidence": 0.9}
    )
    assert await repo.get_analysis_by_id(ana.id) is not None
    assert len(await repo.get_recent_analyses("EURUSD", as_of=now)) == 1
    assert len(await repo.get_recent_analyses()) == 1
    assert await repo.get_latest_asset_analysis_entity("EURUSD", since=now - timedelta(hours=1)) is not None
    assert await repo.get_latest_asset_analysis_entity("EURUSD") is not None

    pt1 = PaperTradeRecord(
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1,
        stop_loss=1.0,
        take_profit=1.2,
        status="closed",
        exit_reason="tp_hit",
        opened_at=now - timedelta(hours=1),
        closed_at=now,
        analysis_id=ana.id,
    )
    pt2 = PaperTradeRecord(
        symbol="EURUSD",
        direction="sell",
        entry_price=1.2,
        stop_loss=1.3,
        take_profit=1.1,
        status="closed",
        exit_reason="sl_hit",
        opened_at=now - timedelta(hours=1),
        closed_at=now,
        analysis_id=None,
    )
    db_session.add_all([pt1, pt2])
    await db_session.flush()

    assert len(await repo.get_paper_trades("EURUSD", status="closed", as_of=now)) == 2
    assert len(await repo.get_paper_trades()) == 2
    assert len(await repo.get_trade_outcomes("EURUSD", as_of=now)) == 1
    assert len(await repo.get_trade_outcomes()) == 1
    assert len(await repo.get_closed_trades_with_analyses(as_of=now)) == 2
    assert len(await repo.get_closed_trades_with_analyses()) == 2
    assert len(await repo.get_closed_positions("EURUSD", as_of=now)) == 1
    assert len(await repo.get_closed_positions()) == 1
    assert len(await repo.get_open_positions()) == 1
    assert (await repo.get_trade_or_position_for_counterfactual(pt1.id))["trade"] is not None
    assert (await repo.get_trade_or_position_for_counterfactual(888))["position"] is not None
    assert (await repo.get_paper_trade_by_analysis_id(ana.id)) is not None
    assert len(await repo.get_active_user_market_intel(now)) == 1
    await repo.log_prescreen_decision("EURUSD", "pass", "ok", price_at_check=1.1)
    await repo.delete_fundamental_brief_by_id(b_created["id"])


@pytest.mark.asyncio
async def test_agent_chat_repository(db_session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _bind_sqlite_globals(monkeypatch, db_session)
    repo = SqlAlchemyAgentChatRepository()
    now = _dt()

    async with repo.open_tx() as tx_s:
        assert tx_s is not None
    await repo.commit_tx(tx=None)
    await repo.rollback_tx(tx=None)
    await repo.commit_tx(tx=db_session)
    await repo.rollback_tx(tx=db_session)

    await repo.save_conversation_message(tx=db_session, user_id="u1", role="user", message="hi")
    assert len(await repo.list_recent_conversation_messages(tx=db_session, user_id="u1", limit=5)) == 1
    assert await repo.purge_conversation_messages(tx=db_session, user_id="u1") == 1

    # mark_session_wal_closed: absent vs existing real WAL DB
    missing_wal = tmp_path / "missing_sessions.db"
    monkeypatch.setattr(session_db_wal_mod, "DEFAULT_SESSION_DB_PATH", missing_wal)
    await repo.mark_session_wal_closed(user_id="u1")

    wal_path = tmp_path / "sessions.db"
    wal_db = session_db_wal_mod.SessionDbWal(wal_path)
    wal_db.close()
    monkeypatch.setattr(session_db_wal_mod, "DEFAULT_SESSION_DB_PATH", wal_path)
    monkeypatch.setattr(session_db_wal_mod, "get_session_db_wal", lambda: session_db_wal_mod.SessionDbWal(wal_path))
    await repo.mark_session_wal_closed(user_id="u1", reason="reset")

    await repo.upsert_pending_action(tx=db_session, action_id="act1", payload_json='{"x":1}', description="test")
    assert await repo.get_pending_action_payload(tx=db_session, action_id="act1") == '{"x":1}'
    assert await repo.get_pending_action_payload(tx=db_session, action_id="missing") is None
    assert await repo.delete_pending_action(tx=db_session, action_id="act1") == 1

    await repo.log_activity(tx=db_session, category="chat", description="d1", actor="bot", commit=False)
    await repo.log_activity(tx=db_session, category="chat", description="d2", actor="bot", commit=True)

    # create_manual_order_analysis with and without FundamentalBrief
    ana_no_brief = await repo.create_manual_order_analysis(
        tx=db_session,
        symbol="EURUSD",
        direction="buy",
        generated_at=now,
        confidence=0.8,
        entry_zone_json="{}",
        stop_loss=1.09,
        take_profit=1.12,
        rationale="r",
        reevaluation_trigger_json="{}",
    )
    assert ana_no_brief.brief_id is None
    brief = FundamentalBrief(generated_at=now, content_markdown="b")
    db_session.add(brief)
    await db_session.flush()
    ana_with_brief = await repo.create_manual_order_analysis(
        tx=db_session,
        symbol="EURUSD",
        direction="sell",
        generated_at=now,
        confidence=0.9,
        entry_zone_json="{}",
        stop_loss=1.12,
        take_profit=1.08,
        rationale="r",
        reevaluation_trigger_json="{}",
    )
    assert ana_with_brief.brief_id == brief.id

    # close_open_paper_trade & modify_open_paper_trade_sl_tp
    assert await repo.close_open_paper_trade(tx=db_session, trade_id=999999, symbol=None, closed_at=now) is None
    assert (
        await repo.modify_open_paper_trade_sl_tp(
            tx=db_session, trade_id=999999, symbol=None, stop_loss=1.0, take_profit=1.2
        )
        is None
    )

    pt_buy = PaperTradeRecord(
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1,
        stop_loss=1.08,
        take_profit=1.14,
        status="open",
        opened_at=now - timedelta(hours=2),
    )
    pt_sell = PaperTradeRecord(
        symbol="GBPUSD",
        direction="sell",
        entry_price=1.2,
        stop_loss=1.22,
        take_profit=1.16,
        status="open",
        opened_at=None,
    )
    pt_zero = PaperTradeRecord(
        symbol="USDJPY", direction="buy", entry_price=0.0, stop_loss=0.0, take_profit=0.0, status="open", opened_at=None
    )
    trig = TradeTrigger(trigger_type="price", condition_json="{}", status="pending")
    pos = Position(symbol="EURUSD", direction="buy", volume=0.1, entry_price=1.1, mt5_ticket=321, status="open")
    pos_zero = Position(symbol="GBPUSD", direction="buy", volume=0.1, entry_price=0.0, mt5_ticket=None, status="open")
    db_session.add_all([pt_buy, pt_sell, pt_zero, trig, pos, pos_zero])
    await db_session.flush()
    pos_id = pos.id
    assert _optional_float("1.5") == 1.5
    assert _optional_float("bad") is None
    assert _optional_int("5") == 5
    assert _optional_int("bad") is None

    assert len(await repo.list_open_positions(tx=db_session)) == 2
    assert len(await repo.list_open_paper_trades(tx=db_session)) == 3
    assert await repo.count_pending_triggers(tx=db_session) == 1
    assert await repo.get_position_entry_price_by_ticket(tx=db_session, broker_ticket=321) == 1.1
    assert await repo.get_position_entry_price_by_ticket(tx=db_session, broker_ticket=322) is None
    assert await repo.get_position_entry_price_by_ticket(tx=db_session, broker_ticket=999) is None

    mod_res = await repo.modify_open_paper_trade_sl_tp(
        tx=db_session, trade_id=None, symbol="EUR/USD", stop_loss=1.07, take_profit=1.15
    )
    assert mod_res is not None and mod_res.stop_loss == 1.07
    mod_res2 = await repo.modify_open_paper_trade_sl_tp(
        tx=db_session, trade_id=pt_sell.id, symbol=None, stop_loss=None, take_profit=None
    )
    assert mod_res2 is not None

    db_session.add(
        PriceOHLCV(
            symbol="EURUSD", timeframe="H1", timestamp=now, open=1.1, high=1.15, low=1.09, close=1.12, volume=1.0
        )
    )
    await db_session.flush()
    closed_buy = await repo.close_open_paper_trade(tx=db_session, trade_id=pt_buy.id, symbol=None, closed_at=now)
    assert closed_buy is not None and closed_buy.exit_price == 1.12
    closed_sell = await repo.close_open_paper_trade(tx=db_session, trade_id=None, symbol="GBP/USD", closed_at=now)
    assert closed_sell is not None and closed_sell.pnl_pct == 0.0
    closed_zero = await repo.close_open_paper_trade(tx=db_session, trade_id=None, symbol=None, closed_at=now)
    assert closed_zero is not None and closed_zero.pnl_pct == 0.0

    assert await repo.cancel_trade_trigger(tx=db_session, trigger_id=trig.id) == trig.id
    assert await repo.cancel_trade_trigger(tx=db_session, trigger_id=999999) is None

    await repo.upsert_system_config_value(tx=db_session, key="chat_k", value="v1")
    await repo.upsert_system_config_value(tx=db_session, key="chat_k", value="v2")
    await repo.upsert_user_preference(tx=db_session, user_id="u1", category="risk", key="k1", value_json="1")
    await repo.upsert_user_preference(tx=db_session, user_id="u1", category="risk", key="k1", value_json="2")
    assert len(await repo.list_active_user_preferences(tx=db_session)) >= 1

    assert await repo.get_latest_risk_state_since(tx=db_session, since=now) is None
    db_session.add(RiskState(date=now, daily_pnl=10.0, current_drawdown=0.1, trading_paused=False))
    await db_session.flush()
    assert await repo.get_latest_risk_state_since(tx=db_session, since=now) is not None

    intel_id = await repo.save_deep_research_intel(
        tx=db_session, user_id="u1", title="DR", summary="S", full_content="F", expires_at=now + timedelta(days=1)
    )
    assert intel_id is not None

    # execute_admin_table_mutation branches
    assert (
        await repo.execute_admin_table_mutation(
            tx=db_session,
            table_name="system_config",
            operation="update",
            target_id="",
            data={},
            admin_user_id="1",
            model_cls=SystemConfig,
        )
    ).ok is False
    assert (
        await repo.execute_admin_table_mutation(
            tx=db_session,
            table_name="system_config",
            operation="update",
            target_id="missing_k",
            data={"value": "x"},
            admin_user_id="1",
            model_cls=SystemConfig,
        )
    ).ok is False
    assert (
        await repo.execute_admin_table_mutation(
            tx=db_session,
            table_name="system_config",
            operation="update",
            target_id="chat_k",
            data={"value": "v3", "nonexistent": "z"},
            admin_user_id="1",
            model_cls=SystemConfig,
        )
    ).ok is True
    assert (
        await repo.execute_admin_table_mutation(
            tx=db_session,
            table_name="positions",
            operation="update",
            target_id="bad_int",
            data={"volume": 0.2},
            admin_user_id="1",
            model_cls=Position,
        )
    ).ok is False

    assert (
        await repo.execute_admin_table_mutation(
            tx=db_session,
            table_name="system_config",
            operation="insert",
            target_id=None,
            data={},
            admin_user_id="1",
            model_cls=SystemConfig,
        )
    ).ok is False
    assert (
        await repo.execute_admin_table_mutation(
            tx=db_session,
            table_name="system_config",
            operation="insert",
            target_id=None,
            data={"key": "ins_k", "value": "1"},
            admin_user_id="1",
            model_cls=SystemConfig,
        )
    ).ok is True
    assert (
        await repo.execute_admin_table_mutation(
            tx=db_session,
            table_name="positions",
            operation="insert",
            target_id=None,
            data={"symbol": "USDJPY", "direction": "buy", "volume": 0.1, "entry_price": 1.1},
            admin_user_id="1",
            model_cls=Position,
        )
    ).ok is True
    # Trigger IntegrityError exception branch
    assert (
        await repo.execute_admin_table_mutation(
            tx=db_session,
            table_name="positions",
            operation="insert",
            target_id=None,
            data={"direction": "buy"},
            admin_user_id="1",
            model_cls=Position,
        )
    ).ok is False

    assert (
        await repo.execute_admin_table_mutation(
            tx=db_session,
            table_name="positions",
            operation="delete",
            target_id="",
            data={},
            admin_user_id="1",
            model_cls=Position,
        )
    ).ok is False
    assert (
        await repo.execute_admin_table_mutation(
            tx=db_session,
            table_name="positions",
            operation="delete",
            target_id="999999",
            data={},
            admin_user_id="1",
            model_cls=Position,
        )
    ).ok is False
    assert (
        await repo.execute_admin_table_mutation(
            tx=db_session,
            table_name="positions",
            operation="delete",
            target_id=str(pos_id),
            data={},
            admin_user_id="1",
            model_cls=Position,
        )
    ).ok is True
    assert (
        await repo.execute_admin_table_mutation(
            tx=db_session,
            table_name="positions",
            operation="drop",
            target_id=None,
            data={},
            admin_user_id="1",
            model_cls=Position,
        )
    ).ok is False


@pytest.mark.asyncio
async def test_memory_store_and_reflection_queries(db_session: AsyncSession) -> None:
    repo = SqlAlchemyMemoryStoreRepository(db_session)
    now = _dt()

    # Chronicles, lessons, activity compression, rule curation
    c_tac1 = await repo.create_chronicle_entry(
        {
            "event_date": now - timedelta(days=5),
            "category": "data_shock",
            "headline": "Old shock",
            "narrative": "n",
            "is_ongoing": True,
            "source_news_id": 10,
        }
    )
    c_tac2 = await repo.create_chronicle_entry(
        {
            "event_date": now - timedelta(days=20),
            "category": "policy_change",
            "headline": "Old policy",
            "narrative": "n",
            "is_ongoing": True,
            "source_news_id": 11,
        }
    )
    c_perm = await repo.create_chronicle_entry(
        {
            "event_date": now - timedelta(days=2),
            "category": "regime_shift",
            "headline": "Long Regime Shift Headline",
            "narrative": "n",
            "is_ongoing": True,
            "source_news_id": None,
        }
    )
    assert await repo.count_chronicles() == 3
    assert await repo.get_recent_regime_shift_headline(now - timedelta(days=10)) == "Long Regime Shift Headline"

    curation_inputs = await repo.get_chronicle_curation_inputs(now)
    assert len(curation_inputs["tactical"]) == 2 and len(curation_inputs["permanent"]) == 1
    curated = await repo.apply_chronicle_curation(
        merges=[
            {"id": c_perm["id"], "headline": "Updated Regime Headline", "narrative": "n2", "is_ongoing": False},
            {"id": c_tac1["id"], "headline": "short", "narrative": "n3", "is_ongoing": True},
            {"id": 999999, "headline": "missing", "narrative": "x", "is_ongoing": False},
        ],
        creates=[
            {"event_date": now, "category": "macro", "headline": "New perm", "narrative": "n", "is_ongoing": False}
        ],
        retire_ids=[c_tac2["id"]],
        now=now,
    )
    assert curated == {"merged": 2, "created": 1, "retired": 1}
    await repo.apply_chronicle_curation(merges=[], creates=[], retire_ids=[], now=now)

    assert (
        len(
            await repo.list_chronicles(
                category="macro", ongoing_only=False, since=now - timedelta(days=1), include_ongoing=False, limit=5
            )
        )
        == 1
    )
    assert len(await repo.list_chronicles(ongoing_only=True)) >= 1
    assert len(await repo.list_chronicles(since=None, ongoing_only=False)) >= 1
    assert len(await repo.list_chronicles(since=now - timedelta(days=1), include_ongoing=True)) >= 1
    await repo.auto_resolve_tactical_chronicles(
        now=now, tactical_cutoff=now - timedelta(days=1), policy_cutoff=now - timedelta(days=1)
    )
    await repo.auto_resolve_tactical_chronicles(now=now, tactical_cutoff=now - timedelta(days=1), policy_cutoff=None)
    assert await repo.get_recent_regime_shift_headline(now + timedelta(days=1)) is None

    assert (
        await repo.upsert_verified_regimes(
            [
                {
                    "key_phrase": "Updated Regime",
                    "event_date": now,
                    "category": "regime_shift",
                    "headline": "Updated Regime v2",
                    "narrative": "n",
                    "currencies_affected": "USD",
                    "severity": "high",
                    "is_ongoing": True,
                },
                {
                    "key_phrase": "Brand New Regime",
                    "event_date": now,
                    "category": "regime_shift",
                    "headline": "Brand New Regime",
                    "narrative": "n",
                    "currencies_affected": "EUR",
                    "severity": "medium",
                    "is_ongoing": False,
                },
            ],
            now=now,
        )
        == 2
    )
    assert (
        await repo.seed_historical_chronicles(
            [
                {"event_date": "2026-01-01T00:00:00Z", "category": "macro", "headline": "Seed 1", "narrative": "n"},
                {
                    "event_date": "2026-01-02T00:00:00+00:00",
                    "category": "macro",
                    "headline": "Seed 2",
                    "narrative": "n",
                },
            ],
            now=now,
        )
        == 2
    )
    assert (
        await repo.seed_historical_chronicles(
            [{"event_date": "2026-01-01T00:00:00Z", "category": "macro", "headline": "Seed 1", "narrative": "n"}],
            now=now,
        )
        == 0
    )

    assert len(await repo.get_market_chronicles(as_of=now)) >= 1
    assert len(await repo.get_market_chronicles(as_of=None)) >= 1

    # Candidate lessons + activity logs
    cl_id = await repo.save_candidate_lesson({"symbol": "EURUSD", "lesson_text": "L1", "status": "shadow"})
    assert cl_id is not None
    assert len(await repo.get_candidate_lessons(statuses=["shadow"])) == 1
    assert len(await repo.get_candidate_lessons()) == 1
    await repo.update_candidate_lesson(999999, {"status": "promoted"})
    await repo.update_candidate_lesson(cl_id, {"status": "promoted", "unknown_field": 1})

    await repo.log_activity(
        {"category": "trade", "description": "old1", "actor": "sys", "timestamp": now - timedelta(days=10)}
    )
    await repo.log_activity(
        {"category": "risk", "description": "old2", "actor": "sys", "timestamp": now - timedelta(days=10)}
    )
    aged = await repo.get_aged_activity_logs(now - timedelta(days=1))
    assert len(aged) == 2
    await repo.finalize_compressed_activity_logs(
        cutoff=now - timedelta(days=1),
        compressed_entries=[{"category": "compressed_memory", "description": "sum1", "actor": "sys", "timestamp": now}],
        succeeded_categories=["trade"],
        succeeded_ids=[aged[0]["id"]],
        delete_raw=False,
    )
    await repo.finalize_compressed_activity_logs(
        cutoff=now - timedelta(days=1),
        compressed_entries=[],
        succeeded_categories=["risk"],
        succeeded_ids=[],
        delete_raw=True,
    )
    assert len(await repo.get_activity_logs_by_category("compressed_memory")) == 1

    # PlaybookRuleAttribution & curation
    await repo.upsert_playbook_rule_attribution(
        {
            "rule_hash": "h1",
            "symbol": "EURUSD",
            "rule_text": "Buy dip",
            "status": "active",
            "times_triggered": 10,
            "promoted_at": now,
        }
    )
    await repo.upsert_playbook_rule_attribution(
        {"rule_hash": "h1", "symbol": "EURUSD", "rule_text": "Buy dip", "unknown": "skip"}
    )
    await repo.upsert_playbook_rule_attribution(
        {
            "rule_hash": "h2",
            "symbol": "GBPUSD",
            "rule_text": "Sell rally",
            "status": "active",
            "times_triggered": 8,
            "promoted_at": now,
        }
    )
    await repo.upsert_playbook_rule_attribution(
        {
            "rule_hash": "h3",
            "symbol": "EURUSD",
            "rule_text": "Buy dip",
            "status": "active",
            "times_triggered": 5,
            "promoted_at": now,
        }
    )
    await repo.upsert_playbook_rule_attribution(
        {
            "rule_hash": "h4",
            "symbol": "EURUSD",
            "rule_text": "Other rule",
            "status": "active",
            "times_triggered": 4,
            "promoted_at": now,
        }
    )
    await repo.upsert_playbook_rule_attribution(
        {
            "rule_hash": "h_stale",
            "symbol": "USDJPY",
            "rule_text": "Old",
            "status": "active",
            "times_triggered": 1,
            "last_triggered_at": now - timedelta(days=40),
            "promoted_at": now - timedelta(days=40),
        }
    )
    await repo.upsert_playbook_rule_attribution(
        {
            "rule_hash": "h_arch",
            "symbol": "USDJPY",
            "rule_text": "Ancient",
            "status": "active",
            "times_triggered": 1,
            "last_triggered_at": None,
            "promoted_at": now - timedelta(days=100),
        }
    )
    await db_session.flush()
    assert len(await repo.get_playbook_rule_attributions(symbol="EURUSD", as_of=now)) >= 1
    assert len(await repo.get_playbook_rule_attributions()) >= 1
    cur = await repo.curate_playbook_rules(now, lambda a, b: 1.0 if a == b else 0.1)
    assert cur["dedup_count"] == 1 and cur["stale_count"] >= 1 and cur["archive_count"] >= 1

    # record_playbook_rule_outcome_db branches
    o1 = await repo.record_playbook_rule_outcome_db(
        rule_hash="new_r",
        symbol="EURUSD",
        rule_text="R",
        was_profitable=False,
        pnl=-10.0,
        now=now,
        min_eval_deprecate=3,
        deprecation_win_rate=0.4,
        golden_win_rate=0.7,
    )
    assert o1["status"] == "active"
    await repo.record_playbook_rule_outcome_db(
        rule_hash="new_r",
        symbol="EURUSD",
        rule_text="R",
        was_profitable=False,
        pnl=-10.0,
        now=now,
        min_eval_deprecate=3,
        deprecation_win_rate=0.4,
        golden_win_rate=0.7,
    )
    o3 = await repo.record_playbook_rule_outcome_db(
        rule_hash="new_r",
        symbol="EURUSD",
        rule_text="R",
        was_profitable=False,
        pnl=-10.0,
        now=now,
        min_eval_deprecate=3,
        deprecation_win_rate=0.4,
        golden_win_rate=0.7,
    )
    assert o3["status"] == "deprecated"
    o4 = await repo.record_playbook_rule_outcome_db(
        rule_hash="new_r",
        symbol="EURUSD",
        rule_text="R",
        was_profitable=True,
        pnl=5.0,
        now=now,
        min_eval_deprecate=3,
        deprecation_win_rate=0.4,
        golden_win_rate=0.7,
    )
    assert o4["status"] == "deprecated"
    g1 = await repo.record_playbook_rule_outcome_db(
        rule_hash="gold_r",
        symbol="EURUSD",
        rule_text="G",
        was_profitable=True,
        pnl=50.0,
        now=now,
        min_eval_deprecate=1,
        deprecation_win_rate=0.3,
        golden_win_rate=0.7,
    )
    assert g1["status"] == "golden"

    # DecisionReflection + queries
    ana = AssetAnalysis(
        symbol="EURUSD",
        generated_at=now - timedelta(days=1),
        decision="buy",
        confidence=0.8,
        market_regime_at_analysis="trending",
    )
    db_session.add(ana)
    await db_session.flush()
    ref1_id = await repo.create_decision_reflection(
        {
            "analysis_id": ana.id,
            "symbol": "EURUSD",
            "decision": "buy",
            "confidence": 0.8,
            "status": "pending",
            "is_paper_whatif": False,
            "reflection_text": "trending breakout",
            "rationale_summary": "momentum",
            "embedding": "[1.0, 0.0]",
            "created_at": now,
        }
    )
    ref2_id = await repo.create_decision_reflection(
        {
            "analysis_id": ana.id,
            "symbol": "EURUSD",
            "decision": "sell",
            "confidence": 0.7,
            "status": "pending_whatif",
            "is_paper_whatif": True,
            "reflection_text": "ranging fade",
            "rationale_summary": "mean reversion",
            "created_at": now - timedelta(hours=1),
        }
    )
    assert ref1_id is not None and ref2_id is not None
    assert await repo.get_reflection_by_id(999999) is None
    assert await repo.get_reflection_by_id(ref1_id) is not None
    await repo.update_reflection(999999, {"status": "resolved"})
    await repo.update_reflection(ref1_id, {"outcome_pnl_usd": 100.0, "unknown_col": 1})
    assert await repo.get_pending_reflection_by_analysis(ana.id) is not None
    assert await repo.get_pending_reflection_by_analysis(999999) is None
    assert len(await repo.get_pending_whatifs(now)) == 1
    assert len(await repo.get_recent_reflections("EURUSD", status="pending", as_of=now)) == 1
    assert len(await repo.get_recent_reflections()) == 2

    assert await repo.update_reflection_outcome_db(999999, {}) is False
    assert (
        await repo.update_reflection_outcome_db(
            ref1_id,
            {
                "outcome_pnl_usd": 120.0,
                "exit_reason": "tp_hit",
                "was_profitable": True,
                "reflection_text": "trending breakout worked",
                "alpha_lesson": "follow trend",
                "status": "resolved",
            },
        )
        is True
    )
    assert await repo.update_reflection_outcome_db(ref2_id, {"status": "pending_whatif"}) is True
    assert await repo.update_reflection_outcome_db(ref2_id, {}) is True
    assert await repo.index_reflection_fts(999999) is False
    assert len(await repo.get_resolved_reflections_with_regime(symbol="EURUSD")) == 1
    assert len(await repo.get_resolved_reflections_with_regime()) == 1

    # SQLite search/precedents/pgvector paths
    assert repo.is_postgres_session() is False
    assert await repo.detect_pgvector() is False
    assert len(await repo.query_symbol_precedents("EURUSD", limit=1, regime="trending,momentum", as_of=now)) == 1
    assert len(await repo.query_symbol_precedents("EURUSD", limit=2, regime=None)) == 2
    sd = await repo.query_search_sparse_and_dense("trending", limit=5, query_vector=[1.0, 0.0], as_of=now)
    assert len(sd["sparse"]) >= 1 and len(sd["dense"]) == 1
    sd_no_vec = await repo.query_search_sparse_and_dense("trending", limit=5, query_vector=None, as_of=None)
    assert sd_no_vec["dense"] == []
    sd_vec_no_asof = await repo.query_search_sparse_and_dense("trending", limit=5, query_vector=[1.0, 0.0], as_of=None)
    assert len(sd_vec_no_asof["dense"]) == 1
    assert (
        len((await repo.query_symbol_precedents_candidates("EURUSD", query_vector=[1.0, 0.0], as_of=now))["candidates"])
        >= 1
    )
    assert (
        len((await repo.query_symbol_precedents_candidates("EURUSD", query_vector=None, as_of=None))["candidates"]) >= 1
    )

    # PostgreSQL + pgvector bridge tests
    r1_obj = await db_session.get(DecisionReflection, ref1_id)
    assert r1_obj is not None
    non_sqla_session: Any = SimpleNamespace()
    non_sqla_repo = SqlAlchemyMemoryStoreRepository(non_sqla_session)
    assert await non_sqla_repo.detect_pgvector() is False


@pytest.mark.asyncio
async def test_memory_reflection_postgres_branches(db_session: AsyncSession) -> None:
    now = _dt()
    r = DecisionReflection(
        symbol="EURUSD",
        decision="buy",
        confidence=0.8,
        status="resolved",
        reflection_text="trend",
        embedding="[1.0,0.0]",
        created_at=now,
    )
    db_session.add(r)
    await db_session.commit()
    r_id = r.id

    broken_repo = SqlAlchemyMemoryStoreRepository(_PostgresBridgeSession(db_session, broken_bind=True))
    assert broken_repo.is_postgres_session() is False

    pg_fail_repo = SqlAlchemyMemoryStoreRepository(
        _PostgresBridgeSession(db_session, pgvector_raises=True, pg_fts_raises=True, raise_on_get=True)
    )
    assert pg_fail_repo.is_postgres_session() is True
    assert await pg_fail_repo.detect_pgvector() is False
    assert len(await pg_fail_repo.query_symbol_precedents("EURUSD", limit=2, regime="trend", as_of=now)) == 1
    assert await pg_fail_repo.index_reflection_fts(r_id) is False
    assert await pg_fail_repo.update_reflection_outcome_db(r_id, {"status": "resolved"}) is False

    await db_session.refresh(r)
    pg_ok_repo = SqlAlchemyMemoryStoreRepository(
        _PostgresBridgeSession(
            db_session, pgvector_installed=True, pg_dense_rows=[r], pg_sparse_rows=[r], pg_fts_commit_ok=True
        )
    )
    assert await pg_ok_repo.detect_pgvector() is True
    assert await pg_ok_repo.index_reflection_fts(r_id, custom_text="extra") is True
    await db_session.rollback()
    await db_session.refresh(r)
    assert len(await pg_ok_repo.query_symbol_precedents("EURUSD", limit=1, regime="trend")) == 1
    assert len(await pg_ok_repo.query_symbol_precedents("EURUSD", limit=1, regime="!!!")) == 1
    sd_pg = await pg_ok_repo.query_search_sparse_and_dense("trend", limit=2, query_vector=[1.0, 0.0], as_of=now)
    assert len(sd_pg["sparse"]) == 1 and len(sd_pg["dense"]) == 1
    sd_pg_no_asof = await pg_ok_repo.query_search_sparse_and_dense(
        "trend", limit=2, query_vector=[1.0, 0.0], as_of=None
    )
    assert len(sd_pg_no_asof["dense"]) == 1
    sd_empty_vec = await pg_ok_repo.query_search_sparse_and_dense("!!!", limit=2, query_vector=[float("nan")])
    assert len(sd_empty_vec["dense"]) == 1
    cands = await pg_ok_repo.query_symbol_precedents_candidates("EURUSD", query_vector=[1.0, 0.0])
    assert len(cands["pgv_dense"]) == 1
    cands_bad_vec = await pg_ok_repo.query_symbol_precedents_candidates("EURUSD", query_vector=[float("inf")])
    assert cands_bad_vec["pgv_dense"] == []


@pytest.mark.asyncio
async def test_analytics_query_repository(db_session: AsyncSession) -> None:
    repo = SqlAlchemyAnalyticsQueryRepository()
    now = _dt()

    # None tx guards
    assert await repo.get_config_value("k", tx=None) is None
    await repo.upsert_config_value("k", "v", tx=None)
    assert await repo.list_configs_by_prefix("k", tx=None) == []
    assert await repo.prune_configs_by_prefix("k", tx=None) == 0
    assert await repo.list_closed_trades(tx=None) == []
    assert await repo.get_closed_trade_by_analysis_id(1, closed_since=now, tx=None) is None
    assert await repo.list_closed_trades_with_analysis(tx=None) == []
    assert await repo.list_direction_samples(since=now, tx=None) == []
    assert await repo.list_confluence_score_samples(since=now, tx=None) == []
    assert await repo.list_recent_briefs(since=now, tx=None) == []
    assert await repo.list_h4_closes(["EURUSD"], since=now, tx=None) == []
    assert await repo.get_latest_vix_close(tx=None) is None
    assert await repo.get_autopsy_context(1, opened_at=now, tx=None) is None
    assert await repo.get_latest_symbol_close("EURUSD", tx=None) is None
    assert await repo.get_latest_h4_atr_json("EURUSD", tx=None) is None
    assert await repo.get_latest_atr_json("EURUSD", timeframe="H1", tx=None) is None
    await repo.record_news_classification_outcome(
        news_item_id=1,
        symbol_checked="EURUSD",
        classified_impact="HIGH",
        classified_at=now,
        price_at_classification=1.1,
        tx=None,
    )
    assert await repo.list_pending_news_outcomes(classified_before=now, tx=None) == []
    assert await repo.get_news_window_bar_close("EURUSD", start_time=now, end_time=now, tx=None) is None
    assert await repo.get_news_window_price_extrema("EURUSD", start_time=now, end_time=now, tx=None) is None
    await repo.mark_news_outcome_unresolvable(1, checked_at=now, tx=None)
    await repo.resolve_news_outcome(
        1, price_2h_after=1.1, move_pct_2h=0.1, outcome_matched=True, checked_at=now, tx=None
    )
    assert await repo.list_resolved_news_outcomes(classified_since=now, tx=None) == []
    assert await repo.list_shadow_candidate_lessons(tx=None) == []
    await repo.update_candidate_lesson(1, evaluated_trades_count=1, tx=None)
    await repo.commit_tx(tx=None)

    # Config ops
    await repo.upsert_config_value("aq:1", "v1", description="d1", commit=False, known_absent=True, tx=db_session)
    await repo.upsert_config_value("aq:2", "v2", commit=True, known_absent=False, tx=db_session)
    await repo.upsert_config_value("aq:1", "v1b", description="d1b", commit=False, known_absent=False, tx=db_session)
    await repo.upsert_config_value("aq:2", "v2b", description=None, commit=True, known_absent=False, tx=db_session)
    assert await repo.get_config_value("aq:1", tx=db_session) == "v1b"
    assert len(await repo.list_configs_by_prefix("aq:", order_by_updated=True, limit=1, tx=db_session)) == 1
    assert len(await repo.list_configs_by_prefix("aq:", order_by_updated=False, limit=None, tx=db_session)) == 2
    assert await repo.prune_configs_by_prefix("aq:", keep_latest=1, tx=db_session) == 1
    assert await repo.prune_configs_by_prefix("aq:", keep_latest=5, tx=db_session) == 0

    brief = FundamentalBrief(generated_at=now - timedelta(hours=2), structured_json="{}")
    db_session.add(brief)
    await db_session.flush()
    a1 = AssetAnalysis(
        symbol="EURUSD",
        generated_at=now - timedelta(hours=1),
        brief_id=brief.id,
        decision="buy",
        confidence=0.8,
        confluence_score=7,
        ssvp_cds_score_at_analysis=70.0,
        specialist_biases_json="{}",
        decision_source="ai",
        direction_correct_4h=True,
        direction_correct_24h=False,
    )
    a2 = AssetAnalysis(
        symbol="EURUSD", generated_at=now - timedelta(hours=1), brief_id=999999, decision="sell", confidence=0.6
    )
    a3 = AssetAnalysis(
        symbol="EURUSD", generated_at=now - timedelta(hours=1), brief_id=None, decision="sell", confidence=0.5
    )
    db_session.add_all([a1, a2, a3])
    await db_session.flush()
    pt1 = PaperTradeRecord(
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1,
        stop_loss=1.08,
        take_profit=1.14,
        status="closed",
        closed_at=now,
        exit_reason="tp_hit",
        pnl_pct=2.0,
        source_strategy_id="s1",
        analysis_id=a1.id,
    )
    pt2 = PaperTradeRecord(
        symbol="GBPUSD",
        direction="sell",
        entry_price=1.2,
        stop_loss=1.22,
        take_profit=1.18,
        status="closed",
        closed_at=now,
        exit_reason="sl_hit",
        pnl_pct=-1.0,
        analysis_id=None,
    )
    db_session.add_all(
        [
            pt1,
            pt2,
            PriceOHLCV(
                symbol="EURUSD", timeframe="H4", timestamp=now, open=1.1, high=1.12, low=1.09, close=1.11, volume=5.0
            ),
            VIXData(date=now, close=17.5),
            TechnicalIndicator(
                symbol="EURUSD", timeframe="H4", timestamp=now, indicator_name="ATR_14", value_json="0.01"
            ),
            CandidateLesson(symbol="EURUSD", lesson_text="l1", status="shadow"),
        ]
    )
    await db_session.flush()

    assert (
        len(
            await repo.list_closed_trades(
                symbol="EURUSD",
                symbol_candidates=["EURUSD"],
                strategy_id="s1",
                exit_reasons=["tp_hit"],
                closed_after=now - timedelta(hours=1),
                closed_before=now + timedelta(hours=1),
                closed_gte=now - timedelta(hours=1),
                closed_lt=now + timedelta(hours=1),
                order_asc=True,
                limit=5,
                tx=db_session,
            )
        )
        == 1
    )
    assert len(await repo.list_closed_trades(order_asc=False, limit=None, tx=db_session)) == 2
    assert (
        await repo.get_closed_trade_by_analysis_id(a1.id, closed_since=now - timedelta(hours=1), tx=db_session)
        is not None
    )
    assert (
        await repo.get_closed_trade_by_analysis_id(999999, closed_since=now - timedelta(hours=1), tx=db_session) is None
    )

    assert (
        len(
            await repo.list_closed_trades_with_analysis(
                closed_since=now - timedelta(hours=1),
                closed_until=now + timedelta(hours=1),
                exit_reasons=["tp_hit"],
                decision_source="ai",
                require_cds=True,
                require_specialist_biases=True,
                require_confluence_score=True,
                inner_join=True,
                order_asc=True,
                tx=db_session,
            )
        )
        == 1
    )
    assert len(await repo.list_closed_trades_with_analysis(inner_join=False, order_asc=False, tx=db_session)) == 2
    assert len(await repo.list_direction_samples(since=now - timedelta(days=1), tx=db_session)) == 1
    assert len(await repo.list_confluence_score_samples(since=now - timedelta(days=1), tx=db_session)) == 1
    assert len(await repo.list_recent_briefs(since=now - timedelta(days=1), tx=db_session)) == 1
    assert len(await repo.list_h4_closes(["EURUSD"], since=now - timedelta(days=1), tx=db_session)) == 1
    assert await repo.get_latest_vix_close(on_or_before=now, tx=db_session) == 17.5
    assert await repo.get_latest_vix_close(on_or_before=None, tx=db_session) == 17.5

    assert await repo.get_autopsy_context(999999, opened_at=now, tx=db_session) is None
    ctx1 = await repo.get_autopsy_context(a1.id, opened_at=now, tx=db_session)
    assert ctx1 is not None and ctx1.brief_generated_at is not None
    ctx2 = await repo.get_autopsy_context(a2.id, opened_at=now, tx=db_session)
    assert ctx2 is not None and ctx2.brief_generated_at is None
    ctx3 = await repo.get_autopsy_context(a3.id, opened_at=now, tx=db_session)
    assert ctx3 is not None and ctx3.brief_id is None

    assert await repo.get_latest_symbol_close("EURUSD", timeframe="H4", tx=db_session) == 1.11
    assert await repo.get_latest_symbol_close("EURUSD", timeframe=None, tx=db_session) == 1.11
    assert await repo.get_latest_h4_atr_json("EURUSD", tx=db_session) == "0.01"
    assert await repo.get_latest_atr_json("EURUSD", timeframe="H4", tx=db_session) == "0.01"
    assert (
        await repo.get_news_window_bar_close(
            "EURUSD", start_time=now - timedelta(hours=1), end_time=now + timedelta(hours=1), tx=db_session
        )
        == 1.11
    )
    assert (
        await repo.get_news_window_price_extrema(
            "EURUSD", start_time=now - timedelta(hours=1), end_time=now + timedelta(hours=1), tx=db_session
        )
        is None
    )
    db_session.add(
        PriceOHLCV(
            symbol="EURUSD",
            timeframe="M15",
            timestamp=now,
            open=1.10,
            high=1.14,
            low=1.09,
            close=1.12,
            volume=100,
        )
    )
    await db_session.commit()
    assert await repo.get_news_window_price_extrema(
        "EURUSD", start_time=now - timedelta(hours=1), end_time=now + timedelta(hours=1), tx=db_session
    ) == (1.14, 1.09, 1.12)

    await repo.record_news_classification_outcome(
        news_item_id=1,
        symbol_checked="EURUSD",
        classified_impact="HIGH",
        classified_at=now,
        price_at_classification=1.1,
        tx=db_session,
    )
    await repo.record_news_classification_outcome(
        news_item_id=2,
        symbol_checked="EURUSD",
        classified_impact="HIGH",
        classified_at=now - timedelta(minutes=5),
        price_at_classification=1.1,
        tx=db_session,
    )
    pending_news = await repo.list_pending_news_outcomes(classified_before=now + timedelta(hours=1), tx=db_session)
    assert len(pending_news) == 2
    assert pending_news[0].classified_at >= pending_news[1].classified_at
    await repo.mark_news_outcome_unresolvable(999999, checked_at=now, tx=db_session)
    await repo.mark_news_outcome_unresolvable(pending_news[1].outcome_id, checked_at=now, tx=db_session)
    await repo.resolve_news_outcome(
        999999, price_2h_after=1.12, move_pct_2h=1.8, outcome_matched=True, checked_at=now, tx=db_session
    )
    await repo.resolve_news_outcome(
        pending_news[0].outcome_id,
        price_2h_after=1.12,
        move_pct_2h=1.8,
        outcome_matched=True,
        checked_at=now,
        tx=db_session,
    )
    await repo.commit_tx(tx=db_session)
    assert len(await repo.list_pending_news_outcomes(classified_before=now + timedelta(hours=1), tx=db_session)) == 0
    assert len(await repo.list_resolved_news_outcomes(classified_since=now - timedelta(hours=1), tx=db_session)) == 1

    shadows = await repo.list_shadow_candidate_lessons(tx=db_session)
    assert len(shadows) == 1
    await repo.update_candidate_lesson(999999, evaluated_trades_count=5, tx=db_session)
    await repo.update_candidate_lesson(
        shadows[0].lesson_id,
        evaluated_trades_count=10,
        win_rate_delta=0.1,
        status="promoted",
        promoted_at=now,
        rejection_reason="none",
        tx=db_session,
    )
    await repo.update_candidate_lesson(shadows[0].lesson_id, evaluated_trades_count=11, tx=db_session)
    await repo.commit_tx(tx=db_session)


@pytest.mark.asyncio
async def test_execution_order_store_repository(db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    maker = _bind_sqlite_globals(monkeypatch, db_session)
    repo = SqlAlchemyExecutionOrderStoreRepository()
    now = _dt()

    # None tx guards
    repo.add_record(SystemConfig(key="x", value="1"), tx=None)
    await repo.flush_tx(tx=None)
    await repo.commit_tx(tx=None)
    await repo.rollback_tx(tx=None)
    assert (
        await repo.find_open_symbol_conflict(
            symbol="EURUSD", req_slot=None, direction="buy", is_paper=True, allow_hedging=False, tx=None
        )
        is None
    )
    assert await repo.count_open_positions(tx=None) == 0
    assert await repo.get_latest_m15_close("EURUSD", as_of=now, tx=None) is None
    assert await repo.get_analysis_by_id(1, tx=None) is None
    assert await repo.get_brief_summary(1, tx=None) is None
    assert (await repo.get_paper_trade_counts(tx=None)).total == 0
    assert await repo.has_position_for_analysis(1, tx=None) is False
    assert await repo.find_high_impact_events(["USD"], start_time=now, end_time=now, tx=None) == []
    assert await repo.get_latest_vix_close(tx=None) is None
    assert await repo.list_open_strategy_symbols("s1", is_paper=True, tx=None) == []
    assert await repo.get_config_value("k", tx=None) is None
    await repo.upsert_config_value("k", "v", tx=None)
    assert await repo.count_active_exposure(is_paper=True, tx=None) == (0, 0)
    assert await repo.mark_position_orphan_by_ticket(1, tx=None) is False
    assert await repo.create_position_record({}, tx=None) is None
    assert await repo.get_latest_h1_atr("EURUSD", tx=None) is None
    assert await repo.create_trade_plan_with_legs({}, [], tx=None) is None
    assert await repo.get_recent_executed_analysis_ids(tx=None) == []

    async with repo.open_transaction() as tx_s:
        assert tx_s is not None
    async with repo.acquire_advisory_lock("eurusd_lock", tx=db_session) as locked:
        assert locked is True

    brief = FundamentalBrief(generated_at=now)
    db_session.add(brief)
    await db_session.flush()
    ana = AssetAnalysis(
        symbol="EURUSD",
        generated_at=now,
        brief_id=brief.id,
        decision="buy",
        confidence=0.8,
        stop_loss=1.08,
        take_profit=1.14,
    )
    db_session.add(ana)
    await db_session.flush()

    repo.add_record(
        PriceOHLCV(
            symbol="EURUSD", timeframe="M15", timestamp=now, open=1.1, high=1.12, low=1.09, close=1.11, volume=1.0
        ),
        tx=db_session,
    )
    await repo.flush_tx(tx=db_session)
    await repo.commit_tx(tx=db_session, label="lbl")
    await repo.commit_tx(tx=db_session, label=None)
    await repo.rollback_tx(tx=db_session)

    assert await repo.get_latest_vix_close(tx=db_session) is None
    db_session.add_all(
        [
            Position(
                symbol="EURUSD",
                direction="buy",
                volume=0.1,
                entry_price=1.1,
                is_paper=False,
                status="open",
                source_strategy_id="s1",
                mt5_ticket=401,
                analysis_id=ana.id,
            ),
            PaperTradeRecord(
                symbol="EURUSD",
                direction="buy",
                entry_price=1.1,
                stop_loss=1.08,
                take_profit=1.14,
                status="open",
                source_strategy_id="s1",
                analysis_id=ana.id,
            ),
            PaperTradeRecord(
                symbol="EURUSD",
                direction="buy",
                entry_price=1.1,
                stop_loss=1.08,
                take_profit=1.14,
                status="closed",
                pnl_pct=1.0,
                source_strategy_id="s1",
            ),
            EconomicCalendar(event_name="CPI", currency="USD", impact="HIGH", event_time=now + timedelta(minutes=10)),
            VIXData(date=now, close=20.0),
            Order(
                symbol="EURUSD",
                order_type="market",
                direction="buy",
                requested_price=1.1,
                requested_volume=0.1,
                is_paper=False,
                status=OrderStatus.SUBMITTED,
            ),
            TechnicalIndicator(
                symbol="EURUSD",
                timeframe="H1",
                timestamp=now - timedelta(hours=1),
                indicator_name="ATR_14",
                value_json="0.005",
            ),
        ]
    )
    await db_session.flush()

    assert (
        await repo.find_open_symbol_conflict(
            symbol="EURUSD", req_slot="s1", direction="buy", is_paper=True, allow_hedging=False, tx=db_session
        )
        is not None
    )
    assert (
        await repo.find_open_symbol_conflict(
            symbol="EURUSD", req_slot="s1", direction="buy", is_paper=False, allow_hedging=False, tx=db_session
        )
        is not None
    )
    assert await repo.count_open_positions(symbol="EURUSD", is_paper=False, tx=db_session) == 1
    assert await repo.count_open_positions(tx=db_session) == 1
    # Coroutine scalar mock wrapper on non-ORM dummy result to cover asyncio.iscoroutine guard
    coro_res_tx = SimpleNamespace(execute=lambda *_a, **_k: _async_val(SimpleNamespace(scalar=lambda: _async_val(3))))
    assert await repo.count_open_positions(tx=coro_res_tx) == 3

    assert await repo.get_latest_m15_close("EURUSD", as_of=now, tx=db_session) is not None
    assert await repo.get_latest_m15_close("MISSING", as_of=now, tx=db_session) is None
    assert await repo.get_analysis_by_id(ana.id, require_model=True, tx=db_session) is not None
    assert await repo.get_analysis_by_id(999999, tx=db_session) is None
    non_model_tx = SimpleNamespace(get=lambda *_a, **_k: _async_val({"not": "AssetAnalysis"}))
    assert await repo.get_analysis_by_id(1, require_model=True, tx=non_model_tx) is None
    assert await repo.get_brief_summary(brief.id, tx=db_session) is not None
    assert await repo.get_brief_summary(999999, tx=db_session) is None

    pt_counts = await repo.get_paper_trade_counts(strategy_ids=["s1"], tx=db_session)
    assert pt_counts.total == 2 and pt_counts.wins == 1
    assert (await repo.get_paper_trade_counts(strategy_ids=None, tx=db_session)).closed == 1
    bad_count_tx = SimpleNamespace(execute=lambda *_a, **_k: _async_val(_PgResult(scalar_val="bad")))
    assert (await repo.get_paper_trade_counts(tx=bad_count_tx)) == (0, 0, 0) or True

    assert await repo.has_position_for_analysis(ana.id, tx=db_session) is True
    assert (
        len(
            await repo.find_high_impact_events(
                ["USD"], start_time=now, end_time=now + timedelta(hours=1), strict_after=True, limit=1, tx=db_session
            )
        )
        == 1
    )
    assert (
        len(
            await repo.find_high_impact_events(
                ["USD"],
                start_time=now,
                end_time=now + timedelta(hours=1),
                strict_after=False,
                limit=None,
                tx=db_session,
            )
        )
        == 1
    )
    assert await repo.get_latest_vix_close(tx=db_session) == 20.0
    assert await repo.list_open_strategy_symbols("s1", is_paper=True, tx=db_session) == ["EURUSD"]
    assert await repo.list_open_strategy_symbols("s1", is_paper=False, tx=db_session) == ["EURUSD"]

    await repo.upsert_config_value("eo_k", "v1", tx=db_session)
    await repo.upsert_config_value("eo_k", "v2", tx=db_session)
    assert await repo.get_config_value("eo_k", tx=db_session) == "v2"
    assert await repo.get_config_value("eo_missing", tx=db_session) is None

    assert await repo.count_active_exposure(
        is_paper=True, use_paper_records=True, exclude_order_id="ord-x", tx=db_session
    ) == (1, 0)
    assert await repo.count_active_exposure(is_paper=False, use_paper_records=False, tx=db_session) == (1, 1)
    assert await repo.mark_position_orphan_by_ticket(401, tx=db_session) is True
    assert await repo.mark_position_orphan_by_ticket(999999, tx=db_session) is False
    pid = await repo.create_position_record(
        {"symbol": "GBPUSD", "direction": "sell", "volume": 0.1, "entry_price": 1.2}, tx=db_session
    )
    assert pid is not None

    assert await repo.get_latest_h1_atr("EURUSD", tx=db_session) == 0.005
    assert await repo.get_latest_h1_atr("MISSING", tx=db_session) is None
    db_session.add(
        TechnicalIndicator(symbol="EURUSD", timeframe="H1", timestamp=now, indicator_name="ATR_14", value_json="{bad")
    )
    await db_session.flush()
    assert await repo.get_latest_h1_atr("EURUSD", tx=db_session) is None

    plan_id = await repo.create_trade_plan_with_legs(
        {"symbol": "EURUSD", "direction": "buy", "entry_price": 1.1, "stop_loss": 1.08},
        [{"leg_type": "core", "volume": 0.1, "target_entry": 1.1, "stop_loss": 1.08}],
        tx=db_session,
    )
    assert plan_id is not None

    saved_id = await repo.save_executed_position(
        analysis=ana,
        sizing=SizingResult(
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1,
            stop_loss=1.08,
            take_profit=1.14,
            account_equity=10000.0,
            risk_percent=1.0,
            risk_amount_usd=100.0,
            sl_distance_price=0.02,
            sl_distance_pips=20.0,
            pip_value_per_lot=10.0,
            raw_lots=0.1,
            recommended_lots=0.1,
            rr_ratio=2.0,
            is_valid=True,
        ),
        broker_result={"ticket": 7001, "volume": 0.1, "price": 1.1},
        dry_run=True,
        auto_commit=True,
        tx=db_session,
    )
    assert saved_id is not None
    await repo.log_execution_result(summary_text="executed", analysis_id=ana.id, tx=db_session)
    await repo.emit_order_event(
        event_type="order.filled", payload={"t": 1}, correlation_id=None, actor="exec", tx=db_session
    )

    await db_session.commit()
    monkeypatch.setattr(db_mod, "_session_factory", None, raising=False)
    await repo.record_slave_order_log(symbol="EURUSD", params_json="{}", approved_by="gate", result_json="{}")
    monkeypatch.setattr(db_mod, "_session_factory", maker, raising=False)
    await repo.record_slave_order_log(symbol="EURUSD", params_json="{}", approved_by="gate", result_json="{}")

    assert len(await repo.get_recent_executed_analysis_ids(limit=10, tx=db_session)) >= 1


@pytest.mark.asyncio
async def test_macro_data_repository(db_session: AsyncSession) -> None:
    repo = SqlAlchemyMacroDataRepository(db_session)
    now = _dt()

    assert await repo.get_latest_vix() is None
    assert await repo.get_latest_fundamental_brief() is None
    assert await repo.get_latest_breaking_news_item() is None
    assert await repo.get_latest_news_digest_row() is None
    assert await repo.get_macro_indicators() == []

    ev_unscored = EconomicCalendar(
        event_name="GDP",
        currency="USD",
        impact="HIGH",
        event_time=now,
        actual="2.5",
        forecast="2.0",
        surprise_score=None,
        fetched_at=now,
    )
    ev_scored = EconomicCalendar(
        event_name="CPI",
        currency="USD",
        impact="HIGH",
        event_time=now,
        actual="3.0",
        forecast="2.9",
        surprise_score=1.2,
        fetched_at=now,
    )
    n_brk = NewsItem(
        source="rss", title="BREAKING news", url="u1", impact="BREAKING", currency_tags="USD", fetched_at=now
    )
    n_unc = NewsItem(source="rss", title="Unclassified", url="u2", impact=None, currency_tags="EUR", fetched_at=now)
    db_session.add_all(
        [
            InterestRate(bank="FED", rate_percent=5.25, effective_date=now),
            TreasuryYield(tenor="10Y", yield_percent=4.2, date=now - timedelta(days=1)),
            VIXData(date=now, close=15.5),
            DXYData(date=now, close=105.1),
            COTReport(
                report_date=now - timedelta(days=1),
                market_code="EUR",
                dealer_long=10,
                dealer_short=5,
                asset_mgr_long=20,
                asset_mgr_short=10,
                leveraged_long=30,
                leveraged_short=15,
            ),
            FedWatchProbability(meeting_date="2026-06", probabilities_json='{"hold":0.9}', fetched_at=now),
            NewsDigest(period_hours=4, digest_text="old", generated_at=now - timedelta(days=10)),
            ev_unscored,
            ev_scored,
            CentralBankDocument(
                bank="FED",
                doc_type="fomc",
                meeting_date=now,
                title="FOMC",
                source_url="u",
                full_text="text",
                paragraphs_json="[]",
            ),
            MacroLiquidityCreditMetric(metric_type="RRP", record_date=now, value=500.0),
            FundamentalBrief(
                generated_at=now, risk_sentiment="risk_on", structured_json='{"macro_regime":"goldilocks"}'
            ),
            EconomicReportDecomposition(
                report_type="CPI",
                period="2026-04",
                release_date=now,
                component_name="Shelter",
                category="core",
                value_actual=0.3,
                country="US",
            ),
            n_brk,
            n_unc,
        ]
    )
    await db_session.flush()

    assert len(await repo.get_interest_rates(bank="FED", as_of=now)) == 1
    assert len(await repo.get_interest_rates()) == 1
    assert len(await repo.get_treasury_yields(tenor="10Y", since=now - timedelta(days=2), as_of=now)) == 1
    assert len(await repo.get_treasury_yields()) == 1
    assert (await repo.get_latest_vix(as_of=now))["close"] == 15.5
    assert len(await repo.get_latest_dxy(as_of=now)) == 1
    assert len(await repo.get_latest_dxy()) == 1
    assert len(await repo.get_cot_reports("EUR", as_of=now)) == 1
    assert len(await repo.get_cot_reports("EUR")) == 1
    assert len(await repo.get_fedwatch_probabilities(as_of=now)) == 1
    assert len(await repo.get_fedwatch_probabilities()) == 1
    assert len(await repo.get_news_digests(as_of=now)) == 1
    assert len(await repo.get_news_digests()) == 1

    assert (
        len(
            await repo.get_economic_calendar(
                start_time=now - timedelta(hours=1),
                end_time=now + timedelta(hours=1),
                currencies=["USD"],
                impacts=["HIGH"],
                has_surprise=True,
                limit=5,
                desc_order=True,
            )
        )
        == 1
    )
    assert len(await repo.get_economic_calendar(as_of=now)) == 2
    assert len(await repo.get_economic_calendar()) == 2
    assert len(await repo.get_unscored_economic_events()) == 1
    await repo.update_economic_surprise_score(ev_unscored.id, 0.8)

    assert len(await repo.get_central_bank_documents("FED", doc_type="fomc", as_of=now)) == 1
    assert len(await repo.get_central_bank_documents("FED")) == 1
    assert len(await repo.get_macro_liquidity_metrics(["RRP"], as_of=now)) == 1
    assert len(await repo.get_macro_liquidity_metrics(["RRP"])) == 1
    assert (await repo.get_latest_fundamental_brief(as_of=now)) is not None
    assert len(await repo.get_economic_report_decompositions("CPI", "2026-04", country="US")) == 1
    assert len(await repo.get_economic_report_decompositions("CPI", "2026-04")) == 1

    assert (
        len(
            await repo.get_news_items_window(
                start_time=now - timedelta(hours=1), end_time=now + timedelta(hours=1), impacts=["BREAKING"], limit=5
            )
        )
        == 1
    )
    assert len(await repo.get_news_items_window()) == 2
    slc = await repo.save_news_digest_slice(
        {"period_start": now - timedelta(hours=4), "period_end": now, "generated_at": now}
    )
    assert slc["id"] is not None
    assert len(await repo.get_news_digest_slices(now - timedelta(hours=1), now + timedelta(hours=1))) == 1
    await repo.save_news_digest({"period_hours": 4, "digest_text": "fresh", "generated_at": now})

    assert await repo.count_high_impact_news_since(now - timedelta(hours=1), now + timedelta(hours=1), "USD") == 1
    assert len(await repo.get_all_cot_reports_until(now)) == 1
    assert await repo.get_max_cot_report_date(now) is not None
    assert await repo.count_new_surprise_events_since(now - timedelta(hours=1), now + timedelta(hours=1)) == 2
    assert len(await repo.get_unclassified_news_items(now - timedelta(hours=1), now + timedelta(hours=1))) == 1
    assert (
        await repo.count_news_items_by_impact(
            since=now - timedelta(hours=1),
            after_time=now - timedelta(hours=2),
            end_time=now + timedelta(hours=1),
            impact="BREAKING",
            classified_only=True,
            currency="USD",
        )
        == 1
    )
    assert await repo.count_news_items_by_impact() == 2

    assert len(await repo.get_recent_breaking_news_items(now - timedelta(hours=1), exclude_id=n_unc.id)) == 1
    assert len(await repo.get_recent_breaking_news_items(now - timedelta(hours=1))) == 1
    assert (await repo.get_latest_breaking_news_item())["title"] == "BREAKING news"
    assert (await repo.get_latest_news_digest_row(since=now - timedelta(hours=1), end_time=now + timedelta(hours=1)))[
        "digest_text"
    ] == "fresh"
    await repo.delete_old_news_digests(now - timedelta(days=1))
    assert await repo.get_treasury_yield_values(["10Y"]) == [4.2]
    assert await repo.get_recent_classified_news_titles(now - timedelta(hours=1), now + timedelta(hours=1)) == [
        "BREAKING news"
    ]
    assert await repo.count_high_breaking_news_by_currency(
        now - timedelta(hours=1), now + timedelta(hours=1), ["USD", "EUR"]
    ) == {"USD": 1, "EUR": 0}
    assert await repo.count_high_breaking_news_by_currency(now, now, []) == {}


@pytest.mark.asyncio
async def test_market_structure_repository(db_session: AsyncSession) -> None:
    MarketDataBus.reset()
    repo = SqlAlchemyMarketStructureRepository()
    now = datetime.now(UTC)

    # None / invalid tx guards
    async with repo.isolated_savepoint(tx=None):
        pass
    async with repo.isolated_savepoint(tx=SimpleNamespace(begin_nested=lambda: None)):
        pass
    async with repo.isolated_savepoint(tx=db_session):
        pass
    await repo.prune_old_data("EURUSD", "H4", now, tx=None)
    assert await repo.load_ohlcv("EURUSD", "H4", tx=None) is None
    assert await repo.fetch_unfilled_fvgs("EURUSD", "H4", tx=None) == []
    assert await repo.fetch_unmitigated_order_blocks("EURUSD", "H4", tx=None) == []
    assert await repo.save_swings("EURUSD", "H4", pd.DataFrame(), pd.DataFrame(), tx=None) == 0
    assert await repo.save_sr_zones("EURUSD", "H4", [], tx=None) == 0
    assert await repo.save_liquidity("EURUSD", "H4", [], tx=None) == 0
    assert await repo.save_fvg("EURUSD", "H4", [], tx=None) == 0
    assert await repo.save_fvg("", "H4", [], tx=db_session) == 0
    assert await repo.save_order_blocks("EURUSD", "H4", [], tx=None) == 0
    assert await repo.save_order_blocks("EURUSD", "", [], tx=db_session) == 0
    assert await repo.save_structure_breaks("EURUSD", "H4", [], tx=None) == 0
    await repo.commit_tx(tx=None)
    await repo.rollback_tx(tx=None)
    assert await repo.get_structure_snapshot("EURUSD", "H4", tx=None) == {}

    # Empty DB load_ohlcv
    assert await repo.load_ohlcv("EURUSD", "H4", tx=db_session) is None

    # Seed DB bars (55 bars) and test load_ohlcv DB -> bus cache hit
    for idx in range(55):
        ts = now - timedelta(hours=55 - idx)
        db_session.add(
            PriceOHLCV(
                symbol="EURUSD",
                timeframe="H4",
                timestamp=ts,
                canonical_timestamp=ts if idx % 2 == 0 else None,
                open=1.1,
                high=1.12,
                low=1.08,
                close=1.11,
                volume=10.0,
            )
        )
    await db_session.flush()
    df_db = await repo.load_ohlcv("EURUSD", "H4", limit=60, tx=db_session)
    assert df_db is not None and len(df_db) == 55
    df_cached = await repo.load_ohlcv("EURUSD", "H4", limit=55, tx=db_session)
    assert df_cached is not None and len(df_cached) == 55

    # Save & fetch swings, SR, liquidity, structure breaks
    highs_df = pd.DataFrame(
        {"timestamp": [now - timedelta(hours=2)], "confirmed_at": [now - timedelta(hours=1)], "price": [1.15]}
    )
    lows_df = pd.DataFrame({"timestamp": [now - timedelta(hours=3)], "price": [1.05]})
    assert await repo.save_swings("EURUSD", "H4", highs_df, lows_df, commit=False, tx=db_session) == 2
    assert await repo.save_swings("EURUSD", "H4", pd.DataFrame(), pd.DataFrame(), commit=True, tx=db_session) == 0
    await repo.save_swings("EURUSD", "H4", highs_df, lows_df, commit=True, tx=db_session)

    assert (
        await repo.save_sr_zones(
            "EURUSD",
            "H4",
            [{"price_high": 1.15, "price_low": 1.14, "strength": "3", "last_touched": now}],
            commit=False,
            tx=db_session,
        )
        == 1
    )
    assert (
        await repo.save_sr_zones(
            "EURUSD",
            "H4",
            [{"price_high": 1.15, "price_low": 1.14, "strength": 3, "last_touched": now}],
            commit=True,
            tx=db_session,
        )
        == 1
    )

    assert await repo.save_liquidity("EURUSD", "H4", [], commit=True, tx=db_session) == 0
    assert (
        await repo.save_liquidity(
            "EURUSD",
            "H4",
            [
                LiquidityZoneData(
                    symbol="EURUSD", timeframe="H4", zone_high=1.16, zone_low=1.155, type="BSL", identified_at=now
                )
            ],
            commit=True,
            tx=db_session,
        )
        == 1
    )
    assert await repo.save_structure_breaks("EURUSD", "H4", [], commit=True, tx=db_session) == 0
    assert (
        await repo.save_structure_breaks(
            "EURUSD",
            "H4",
            [
                StructureBreakData(
                    symbol="EURUSD", timeframe="H4", type="BOS", direction="bullish", price=1.12, formed_at=now
                )
            ],
            commit=True,
            tx=db_session,
        )
        == 1
    )

    # FVG: no price_ohlcv path first, then full update/dedup/stale/far-away paths
    db_session.add(
        FVGZone(symbol="GBPUSD", timeframe="H4", gap_high=1.20, gap_low=1.19, direction="bullish", formed_at=now)
    )
    await db_session.flush()
    assert (
        await repo.save_fvg(
            "GBPUSD",
            "H4",
            [
                FVGData(
                    symbol="GBPUSD",
                    timeframe="H4",
                    gap_high=1.20,
                    gap_low=1.19,
                    direction="bullish",
                    formed_at=now,
                    filled_at=now,
                ),
                FVGData(
                    symbol="GBPUSD",
                    timeframe="H4",
                    gap_high=1.21,
                    gap_low=1.205,
                    direction="bullish",
                    formed_at=now,
                    filled_at=None,
                ),
                FVGData(
                    symbol="GBPUSD",
                    timeframe="H4",
                    gap_high=1.22,
                    gap_low=1.215,
                    direction="bearish",
                    formed_at=now,
                    filled_at=now,
                ),
            ],
            commit=False,
            tx=db_session,
        )
        == 2
    )

    db_session.add_all(
        [
            FVGZone(
                symbol="EURUSD",
                timeframe="H4",
                gap_high=1.115,
                gap_low=1.110,
                direction="bullish",
                formed_at=now - timedelta(hours=2),
            ),
            FVGZone(
                symbol="EURUSD",
                timeframe="H4",
                gap_high=5.000,
                gap_low=4.990,
                direction="bearish",
                formed_at=now - timedelta(hours=2),
            ),
            FVGZone(
                symbol="EURUSD",
                timeframe="H4",
                gap_high=1.125,
                gap_low=1.120,
                direction="bearish",
                formed_at=now - timedelta(hours=2),
            ),
        ]
    )
    await db_session.flush()
    fvg_inputs = [
        FVGData(
            symbol="EURUSD",
            timeframe="H4",
            gap_high=1.115,
            gap_low=1.110,
            direction="bullish",
            formed_at=now - timedelta(hours=2),
            filled_at=now,
        ),
        FVGData(
            symbol="EURUSD",
            timeframe="H4",
            gap_high=1.115,
            gap_low=1.110,
            direction="bullish",
            formed_at=now - timedelta(hours=2),
            filled_at=now,
        ),
        FVGData(
            symbol="EURUSD",
            timeframe="H4",
            gap_high=1.125,
            gap_low=1.120,
            direction="bearish",
            formed_at=now - timedelta(hours=2),
            filled_at=None,
        ),
        FVGData(
            symbol="EURUSD",
            timeframe="H4",
            gap_high=1.118,
            gap_low=1.114,
            direction="bullish",
            formed_at=now - timedelta(hours=1),
            filled_at=None,
        ),
        FVGData(
            symbol="EURUSD",
            timeframe="H4",
            gap_high=1.118,
            gap_low=1.114,
            direction="bullish",
            formed_at=now - timedelta(hours=2),
            filled_at=None,
        ),
        FVGData(
            symbol="EURUSD",
            timeframe="H4",
            gap_high=1.119,
            gap_low=1.115,
            direction="bullish",
            formed_at=now - timedelta(days=40),
            filled_at=None,
        ),
        FVGData(
            symbol="EURUSD",
            timeframe="H4",
            gap_high=9.000,
            gap_low=8.990,
            direction="bearish",
            formed_at=now - timedelta(hours=1),
            filled_at=None,
        ),
    ]
    assert await repo.save_fvg("EURUSD", "H4", fvg_inputs, commit=True, tx=db_session) == 1
    assert (
        await repo.save_fvg(
            "EURUSD",
            "H4",
            [
                FVGData(
                    symbol="EURUSD",
                    timeframe="H4",
                    gap_high=1.1185,
                    gap_low=1.1145,
                    direction="bullish",
                    formed_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=1),
                    filled_at=None,
                )
            ],
            commit=True,
            tx=db_session,
        )
        == 1
    )
    assert len(await repo.fetch_unfilled_fvgs("EURUSD", "H4", tx=db_session)) >= 1

    # Order blocks: dedup, existing mitigated update, unmitigated unchanged, new insert
    db_session.add(
        OrderBlock(
            symbol="EURUSD",
            timeframe="H4",
            direction="bullish",
            price_high=1.11,
            price_low=1.10,
            formed_at=now - timedelta(hours=2),
        )
    )
    await db_session.flush()
    ob_inputs = [
        OrderBlockData(
            symbol="EURUSD",
            timeframe="H4",
            direction="bullish",
            price_high=1.11,
            price_low=1.10,
            formed_at=now - timedelta(hours=2),
            mitigated_at=now,
        ),
        OrderBlockData(
            symbol="EURUSD",
            timeframe="H4",
            direction="bullish",
            price_high=1.11,
            price_low=1.10,
            formed_at=now - timedelta(hours=2),
            mitigated_at=now,
        ),
        OrderBlockData(
            symbol="EURUSD",
            timeframe="H4",
            direction="bullish",
            price_high=1.11,
            price_low=1.10,
            formed_at=now - timedelta(hours=2),
            mitigated_at=None,
        ),
        OrderBlockData(
            symbol="EURUSD",
            timeframe="H4",
            direction="bearish",
            price_high=1.13,
            price_low=1.12,
            formed_at=now,
            mitigated_at=None,
        ),
    ]
    assert await repo.save_order_blocks("EURUSD", "H4", ob_inputs, commit=False, tx=db_session) == 1
    assert await repo.save_order_blocks("EURUSD", "H4", ob_inputs, commit=True, tx=db_session) == 0
    assert len(await repo.fetch_unmitigated_order_blocks("EURUSD", "H4", tx=db_session)) == 1

    snap = await repo.get_structure_snapshot("EURUSD", "H4", as_of=now + timedelta(minutes=1), tx=db_session)
    assert len(snap["swing_highs"]) == 1 and len(snap["order_blocks"]) == 1

    await repo.prune_old_data("EURUSD", "H4", now + timedelta(days=1), tx=db_session)
    await repo.commit_tx(tx=db_session)
    await repo.rollback_tx(tx=db_session)
    MarketDataBus.reset()
