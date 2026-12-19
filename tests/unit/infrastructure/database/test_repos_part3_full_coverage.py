"""Comprehensive real-SQLite unit & branch coverage tests for Wave 2B Part 3 repositories."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
import json
from pathlib import Path
import shutil
import sqlite3
import sys
import types
from typing import Any, AsyncIterator, cast

import pytest
import pytest_asyncio
from sqlalchemy import create_engine, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from monika.domain.entities.order_status import OrderStatus
from monika.domain.ports.tool_submission_store_port import ToolAssetAnalysisPayload
from monika.infrastructure.database import db as db_mod
from monika.infrastructure.database import session_db_wal as session_db_wal_mod
from monika.infrastructure.database.domain_models.benchmark import BenchmarkResult, BenchmarkRun
from monika.infrastructure.database.models import (
    ActivityLog,
    AssetAnalysis,
    BacktestRun,
    BacktestTrade,
    BondYieldData,
    CandidateLesson,
    CentralBankRateExpectation,
    COTReport,
    ContextSpillBlob,
    CyclePerformance,
    DecisionReflection,
    DXYData,
    EconomicCalendar,
    FedWatchProbability,
    FundamentalBrief,
    FVGZone,
    InterestRate,
    LiquidityZone,
    MT5Signal,
    NewsDigest,
    NewsDigestSlice,
    NewsItem,
    Order,
    OrderBlock,
    OrderLog,
    PaperTradeRecord,
    PlaybookRuleAttribution,
    Position,
    PriceOHLCV,
    RiskState,
    SRZone,
    StructureBreak,
    SwingPoint,
    SystemConfig,
    TechnicalIndicator,
    TelegramConversation,
    TelegramTopicBinding,
    TimesFMForecast,
    TokenUsageLog,
    TradeOutcome,
    TradeTrigger,
    TreasuryYield,
    UserMarketIntel,
    UserPreference,
    VIXData,
    Base,
)
from monika.infrastructure.database.repositories import unit_of_work as uow_mod
from monika.infrastructure.database.repositories.service_benchmark_store_repository import (
    SqlAlchemyServiceBenchmarkStoreRepository,
)
from monika.infrastructure.database.repositories.service_cli_store_repository import (
    SqlAlchemyServiceCliStoreRepository,
)
from monika.infrastructure.database.repositories.service_dashboard_intel_repository import (
    SqlAlchemyServiceDashboardIntelRepository,
)
from monika.infrastructure.database.repositories.service_dashboard_query_repository import (
    SqlAlchemyServiceDashboardQueryRepository,
)
from monika.infrastructure.database.repositories.service_dashboard_trading_repository import (
    SqlAlchemyServiceDashboardTradingRepository,
)
from monika.infrastructure.database.repositories.service_market_store_repository import (
    SqlAlchemyServiceMarketStoreRepository,
)
from monika.infrastructure.database.repositories.service_operator_store_repository import (
    SqlAlchemyServiceOperatorStoreRepository,
)
from monika.infrastructure.database.repositories.service_telegram_query_repository import (
    SqlAlchemyServiceTelegramQueryRepository,
)
from monika.infrastructure.database.repositories.service_trading_store_repository import (
    SqlAlchemyServiceTradingStoreRepository,
)
from monika.infrastructure.database.repositories.token_audit_repository import SqlAlchemyTokenAuditRepository
from monika.infrastructure.database.repositories.tool_market_repository import SqlAlchemyToolMarketRepository
from monika.infrastructure.database.repositories.tool_submission_repository import SqlAlchemyToolSubmissionRepository
from monika.infrastructure.database.repositories.tool_trade_intel_repository import (
    SqlAlchemyToolTradeIntelRepository,
)
from monika.infrastructure.database.repositories.trade_proposal_repository import TradeProposalRepository
from monika.infrastructure.database.repositories.unit_of_work import SqlAlchemyUnitOfWork
from monika.infrastructure.database.repositories.user_preference_repository import (
    CHART_WORKSPACE_CATEGORY,
    SqlAlchemyUserPreferenceRepository,
)


@pytest.fixture(scope="module")
def _schema_template_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Create the full ORM SQLite schema once per module so each test copies it in ~1ms."""
    tpl_path = tmp_path_factory.mktemp("repo_schema_tpl") / "template.db"
    sync_engine = create_engine(f"sqlite:///{tpl_path.as_posix()}", echo=False)
    try:
        Base.metadata.create_all(sync_engine)
    finally:
        sync_engine.dispose()
    return tpl_path


@pytest_asyncio.fixture
async def sqlite_env(
    tmp_path: Path, _schema_template_db: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[dict[str, Any]]:
    """Create an isolated file-backed SQLite database with all ORM tables and wire db_mod."""
    db_path = tmp_path / "repos_part3.db"
    shutil.copy2(_schema_template_db, db_path)
    db_url = f"sqlite+aiosqlite:///{db_path.as_posix()}"
    engine = create_async_engine(db_url, echo=False)

    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setattr(db_mod, "engine", engine)
    monkeypatch.setattr(db_mod, "get_engine", lambda: engine)
    monkeypatch.setattr(db_mod, "get_sessionmaker", lambda: session_factory)
    monkeypatch.setattr(db_mod, "AsyncSessionLocal", session_factory)
    monkeypatch.setattr(uow_mod, "get_engine", lambda: engine)

    @asynccontextmanager
    async def tx_opener() -> AsyncIterator[AsyncSession]:
        async with session_factory() as sess:
            yield sess

    try:
        yield {
            "db_path": db_path,
            "db_url": db_url,
            "engine": engine,
            "session_factory": session_factory,
            "tx_opener": tx_opener,
            "tmp_path": tmp_path,
        }
    finally:
        await engine.dispose()


class _ConcurrencyRetrySession:
    """Thin delegating wrapper around a real AsyncSession to deterministically test retry branches."""

    def __init__(
        self, real_session: AsyncSession, fail_attempts: int, err_msg: str, fail_rollback: bool = False
    ) -> None:
        self._real = real_session
        self._fail_attempts = fail_attempts
        self._err_msg = err_msg
        self._fail_rollback = fail_rollback
        self.calls = 0

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)

    async def execute(self, stmt: Any, *args: Any, **kwargs: Any) -> Any:
        self.calls += 1
        if self.calls <= self._fail_attempts:
            raise RuntimeError(self._err_msg)
        return await self._real.execute(stmt, *args, **kwargs)

    async def rollback(self) -> None:
        if self._fail_rollback:
            raise RuntimeError("rollback boom")
        await self._real.rollback()


@pytest.mark.asyncio
async def test_trade_proposal_and_user_preference_repositories(db_session: AsyncSession) -> None:
    now = datetime.now(UTC)
    tp_repo = TradeProposalRepository(db_session)

    assert await tp_repo.get_trigger_by_id(9999) is None
    assert await tp_repo.get_recent_triggers() == []
    assert await tp_repo.update_trigger_status(9999, "fired") is None
    assert list(await tp_repo.get_recent_signals()) == []
    assert list(await tp_repo.get_recent_executed_analysis_ids()) == []

    analysis = AssetAnalysis(symbol="EURUSD", decision="buy", confidence=0.82, generated_at=now)
    db_session.add(analysis)
    await db_session.flush()

    created = await tp_repo.create_trigger(
        trigger_type="price_level",
        condition_json='{"price": 1.09}',
        asset_analysis_id=analysis.id,
        status="pending",
    )
    assert created.id is not None
    fetched = await tp_repo.get_trigger_by_id(created.id)
    assert fetched is not None and fetched.trigger_type == "price_level"

    pending = await tp_repo.get_recent_triggers(limit=10, status="pending")
    assert len(pending) == 1
    assert len(await tp_repo.get_recent_triggers(limit=10, status=None)) == 1

    cancelled = await tp_repo.update_trigger_status(created.id, "cancelled")
    assert cancelled is not None and cancelled.status == "cancelled"
    fired = await tp_repo.update_trigger_status(created.id, "fired")
    assert fired is not None and fired.status == "fired" and fired.fired_at is not None
    custom_ts = now - timedelta(minutes=5)
    fired2 = await tp_repo.update_trigger_status(created.id, "fired", fired_at=custom_ts)
    assert fired2 is not None and fired2.fired_at is not None

    db_session.add(MT5Signal(asset_analysis_id=analysis.id, symbol="EURUSD", action="buy", status="executed"))
    await db_session.flush()
    assert len(await tp_repo.get_recent_signals(limit=5)) == 1
    assert list(await tp_repo.get_recent_executed_analysis_ids(limit=5)) == [analysis.id]

    up_repo = SqlAlchemyUserPreferenceRepository(db_session)
    assert await up_repo.get_preference("ui", "missing") is None
    assert await up_repo.delete_preference("ui", "missing") is False

    saved = await up_repo.set_preference("ui", "theme", {"mode": "dark"})
    assert saved == {"mode": "dark"}
    assert await up_repo.get_preference("ui", "theme") == {"mode": "dark"}
    updated = await up_repo.set_preference("ui", "theme", {"mode": "light"})
    assert updated == {"mode": "light"}

    db_session.add(UserPreference(user_id="default", category="ui", key="empty", value_json="", is_active=True))
    db_session.add(
        UserPreference(user_id="default", category="ui", key="list_val", value_json="[1, 2]", is_active=True)
    )
    db_session.add(UserPreference(user_id="default", category="ui", key="bad_json", value_json="{oops", is_active=True))
    await db_session.flush()

    assert await up_repo.get_preference("ui", "empty") is None
    assert await up_repo.get_preference("ui", "list_val") == {"value": [1, 2]}
    assert await up_repo.get_preference("ui", "bad_json") is None
    listed = await up_repo.list_preferences("ui")
    assert listed["theme"] == {"mode": "light"}
    assert listed["list_val"] == {"value": [1, 2]}
    assert "bad_json" not in listed

    assert await up_repo.delete_preference("ui", "theme") is True

    empty_ws = await up_repo.resolve_chart_workspace_config(symbol=None)
    assert empty_ws == {"scope": "global", "symbol": ""}

    await up_repo.set_preference(CHART_WORKSPACE_CATEGORY, "global", {"timeframe": "H1"})
    global_ws = await up_repo.resolve_chart_workspace_config(symbol="xauusd")
    assert global_ws["scope"] == "global" and global_ws["timeframe"] == "H1" and global_ws["symbol"] == "XAUUSD"

    await up_repo.set_preference(CHART_WORKSPACE_CATEGORY, "XAUUSD", {"timeframe": "M15"})
    sym_ws = await up_repo.resolve_chart_workspace_config(symbol="xauusd")
    assert sym_ws["scope"] == "symbol" and sym_ws["timeframe"] == "M15"

    bundle = await up_repo.get_chart_workspace_bundle()
    assert bundle["global"]["timeframe"] == "H1"
    assert bundle["symbols"]["XAUUSD"]["timeframe"] == "M15"


@pytest.mark.asyncio
async def test_unit_of_work_external_and_internal_lifecycle(
    sqlite_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    session_factory = sqlite_env["session_factory"]

    async with session_factory() as ext_sess:
        uow_ext = SqlAlchemyUnitOfWork(session=ext_sess)
        async with uow_ext as ctx:
            for prop_name in (
                "positions",
                "trade_proposals",
                "system_config",
                "activity_logs",
                "risk",
                "analyses",
                "paper_trades",
                "market_data",
                "user_preferences",
            ):
                first = getattr(ctx, prop_name)
                second = getattr(ctx, prop_name)
                assert first is second
            async with ctx.nested():
                await ctx.system_config.set("uow_key", "val1")
            await ctx.commit()
            assert await ctx.system_config.get("uow_key") == "val1"

        with pytest.raises(RuntimeError, match="boom_ext"):
            async with SqlAlchemyUnitOfWork(session=ext_sess) as ctx_err:
                await ctx_err.system_config.set("uow_err", "should_rollback")
                raise RuntimeError("boom_ext")
        assert await SqlAlchemyUnitOfWork(session=ext_sess).system_config.get("uow_err") is None

    unopened = SqlAlchemyUnitOfWork()
    with pytest.raises(RuntimeError, match="not active"):
        _ = unopened.session
    await unopened.commit()
    await unopened.rollback()
    await unopened.__aexit__(None, None, None)

    async with SqlAlchemyUnitOfWork(read_only=False) as uow_rw:
        await uow_rw.system_config.set("uow_rw_key", "persisted")
        await uow_rw.commit()

    async with SqlAlchemyUnitOfWork(read_only=True) as uow_ro:
        assert await uow_ro.system_config.get("uow_rw_key") == "persisted"

    with pytest.raises(RuntimeError, match="boom_int"):
        async with SqlAlchemyUnitOfWork(read_only=False):
            raise RuntimeError("boom_int")

    class _PgDialect:
        name = "postgresql"

    class _FakePgEngine:
        dialect = _PgDialect()

    monkeypatch.setattr(uow_mod, "get_engine", lambda: _FakePgEngine())
    async with SqlAlchemyUnitOfWork(read_only=False) as uow_pg:
        assert await uow_pg.system_config.get("uow_rw_key") == "persisted"

    monkeypatch.setattr(uow_mod, "get_engine", lambda: sqlite_env["engine"])

    def _boom_get_session(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("get_session_failed")

    monkeypatch.setattr(uow_mod, "get_session", _boom_get_session)
    with pytest.raises(RuntimeError, match="get_session_failed"):
        async with SqlAlchemyUnitOfWork(read_only=False):
            pass

    monkeypatch.setattr(uow_mod, "get_engine", lambda: _FakePgEngine())
    with pytest.raises(RuntimeError, match="get_session_failed"):
        async with SqlAlchemyUnitOfWork(read_only=False):
            pass


@pytest.mark.asyncio
async def test_unit_of_work_aenter_failure_without_pragma(
    sqlite_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cover __aenter__ failure cleanly without generator pragma."""

    class _BrokenCtx:
        async def __aenter__(self) -> Any:
            raise RuntimeError("broken_aenter")

        async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
            return None

    monkeypatch.setattr(uow_mod, "get_session", lambda *a, **kw: _BrokenCtx())
    with pytest.raises(RuntimeError, match="broken_aenter"):
        async with SqlAlchemyUnitOfWork(read_only=False):
            pass

    class _PgDialect2:
        name = "postgresql"

    class _FakePgEngine2:
        dialect = _PgDialect2()

    monkeypatch.setattr(uow_mod, "get_engine", lambda: _FakePgEngine2())
    with pytest.raises(RuntimeError, match="broken_aenter"):
        async with SqlAlchemyUnitOfWork(read_only=False):
            pass
    assert True


@pytest.mark.asyncio
async def test_tool_market_repository_and_macro_mixin(db_session: AsyncSession) -> None:
    now = datetime.now(UTC)
    t1 = now - timedelta(hours=3)
    t2 = now - timedelta(hours=1)
    future = now + timedelta(hours=2)

    db_session.add_all(
        [
            PriceOHLCV(
                symbol="EURUSD", timeframe="H1", timestamp=t1, open=1.08, high=1.09, low=1.07, close=1.085, volume=100
            ),
            PriceOHLCV(
                symbol="EURUSD", timeframe="H1", timestamp=t2, open=1.085, high=1.095, low=1.08, close=1.092, volume=150
            ),
            SwingPoint(symbol="EURUSD", timeframe="H1", timestamp=t1, type="low", price=1.07),
            StructureBreak(symbol="EURUSD", timeframe="H1", type="BOS", direction="bullish", price=1.09, formed_at=t1),
            SRZone(symbol="EURUSD", timeframe="H1", price_high=1.095, price_low=1.09, strength=3, last_touched=t1),
            SRZone(symbol="EURUSD", timeframe="H1", price_high=1.075, price_low=1.07, strength=5, last_touched=None),
            OrderBlock(
                symbol="EURUSD",
                timeframe="H1",
                direction="bullish",
                price_high=1.082,
                price_low=1.078,
                formed_at=t1,
                mitigated_at=None,
            ),
            OrderBlock(
                symbol="EURUSD",
                timeframe="H1",
                direction="bearish",
                price_high=1.096,
                price_low=1.093,
                formed_at=t2,
                mitigated_at=future,
            ),
            FVGZone(
                symbol="EURUSD",
                timeframe="H1",
                gap_high=1.088,
                gap_low=1.084,
                direction="bullish",
                formed_at=t1,
                filled_at=None,
            ),
            FVGZone(
                symbol="EURUSD",
                timeframe="H1",
                gap_high=1.094,
                gap_low=1.091,
                direction="bearish",
                formed_at=t2,
                filled_at=future,
            ),
            LiquidityZone(
                symbol="EURUSD",
                timeframe="H1",
                zone_high=1.098,
                zone_low=1.095,
                type="above_swing_high",
                identified_at=t1,
            ),
            TechnicalIndicator(
                symbol="EURUSD", timeframe="H1", timestamp=t1, indicator_name="RSI_14", value_json='{"rsi": 55}'
            ),
            EconomicCalendar(
                event_name="NFP Payrolls", currency="USD", impact="high", event_time=t1, surprise_score=1.2
            ),
            EconomicCalendar(
                event_name="PMI Flash", currency="EUR", impact="medium", event_time=t2, surprise_score=None
            ),
            TreasuryYield(tenor="10Y", yield_percent=4.2, date=t1),
            TreasuryYield(tenor="2Y", yield_percent=4.5, date=t2),
            BondYieldData(country_tenor="DE_10Y", date=t1, yield_percent=2.3),
            InterestRate(bank="FED", rate_percent=5.25, effective_date=t1),
            CentralBankRateExpectation(bank="FED", meeting_date="2026-12", current_rate=5.25, fetched_at=t1),
            CentralBankRateExpectation(bank="ECB", meeting_date="2026-12", current_rate=3.25, fetched_at=t2),
            FedWatchProbability(meeting_date="Dec 2026", probabilities_json='{"hold": 80}', fetched_at=t1),
            COTReport(
                report_date=t1,
                market_code="EUR",
                dealer_long=10,
                dealer_short=5,
                asset_mgr_long=20,
                asset_mgr_short=15,
                leveraged_long=30,
                leveraged_short=10,
            ),
            VIXData(date=t1, close=16.5),
            DXYData(date=t1, close=104.2),
            NewsItem(
                source="rss",
                title="USD CPI Surge",
                summary="Inflation rises",
                url="https://x.test/1",
                currency_tags="USD",
                impact="HIGH",
                fetched_at=t1,
                published_at=t1,
            ),
            NewsDigest(generated_at=t1, period_hours=4, digest_text="Macro summary", items_processed=1),
            NewsDigestSlice(period_start=t1, period_end=t2, generated_at=t2),
            SystemConfig(key="k1", value="v1"),
            SystemConfig(key="k_empty", value=""),
            SystemConfig(key="k_none", value=None),
            RiskState(date=t1, daily_pnl=100.0),
            FundamentalBrief(generated_at=t1, risk_sentiment="risk_on", structured_json="{}"),
            ActivityLog(category="error", description="Boom", actor="sys", timestamp=t1),
            TokenUsageLog(
                provider="gemini",
                model_name="flash",
                task_name="analyze",
                input_tokens=10,
                output_tokens=5,
                total_tokens=15,
                cost_estimate=0.01,
                timestamp=t1,
            ),
            PaperTradeRecord(
                symbol="EURUSD",
                direction="buy",
                entry_price=1.08,
                stop_loss=1.07,
                take_profit=1.10,
                status="closed",
                opened_at=t1,
                closed_at=t2,
                pnl_pct=1.5,
            ),
            Position(
                symbol="EURUSD",
                direction="buy",
                volume=0.1,
                entry_price=1.08,
                status="closed",
                opened_at=t1,
                closed_at=t2,
                pnl=50.0,
            ),
            AssetAnalysis(symbol="EURUSD", decision="buy", confidence=0.8, generated_at=t1),
        ]
    )
    await db_session.commit()

    repo = SqlAlchemyToolMarketRepository()

    bars_asc = await repo.list_ohlcv_bars(
        symbol="EURUSD", timeframe="H1", since=t1, until=now, ascending=True, limit=5, tx=db_session
    )
    assert len(bars_asc) == 2
    bars_all = await repo.list_ohlcv_bars(symbol="EURUSD", timeframe="H1", ascending=False, limit=None, tx=db_session)
    assert len(bars_all) == 2

    assert await repo.get_latest_ohlcv_bar(symbol="EURUSD", timeframe="H1", until=now, tx=db_session) is not None
    assert await repo.get_latest_ohlcv_bar(symbol="EURUSD", timeframe=None, until=None, tx=db_session) is not None
    assert await repo.get_latest_ohlcv_close(symbol="EURUSD", timeframes=["H1"], until=now, tx=db_session) == 1.092
    assert await repo.get_latest_ohlcv_close(symbol="MISSING", timeframes=None, until=None, tx=db_session) is None
    assert len(await repo.list_ohlcv_closes(symbol="EURUSD", timeframe="H1", tx=db_session)) == 2
    assert len(await repo.list_ohlcv_timestamp_closes(symbol="EURUSD", timeframe="H1", tx=db_session)) == 2

    assert len(await repo.list_swing_points(symbol="EURUSD", timeframe="H1", until=now, tx=db_session)) == 1
    assert len(await repo.list_swing_points(symbol="EURUSD", timeframe="H1", until=None, tx=db_session)) == 1
    assert len(await repo.list_structure_breaks(symbol="EURUSD", timeframe="H1", until=now, tx=db_session)) == 1
    assert len(await repo.list_structure_breaks(symbol="EURUSD", timeframe="H1", until=None, tx=db_session)) == 1

    assert (
        len(
            await repo.list_sr_zones(symbol="EURUSD", timeframe="H1", as_of=now, order_by="last_touched", tx=db_session)
        )
        == 2
    )
    assert (
        len(await repo.list_sr_zones(symbol="EURUSD", timeframe=None, as_of=None, order_by="strength", tx=db_session))
        == 2
    )
    assert len(await repo.list_sr_zones(symbol="EURUSD", order_by=None, tx=db_session)) == 2

    assert (
        len(
            await repo.list_order_blocks(
                symbol="EURUSD", timeframe="H1", since=t1, as_of=now, unmitigated_only=True, tx=db_session
            )
        )
        == 2
    )
    assert (
        len(
            await repo.list_order_blocks(
                symbol="EURUSD", timeframe=None, since=None, as_of=None, unmitigated_only=True, tx=db_session
            )
        )
        == 1
    )
    assert len(await repo.list_order_blocks(symbol="EURUSD", unmitigated_only=False, tx=db_session)) == 2

    assert (
        len(
            await repo.list_fvg_zones(
                symbol="EURUSD", timeframe="H1", as_of=now, unfilled_only=True, order_desc=True, tx=db_session
            )
        )
        == 2
    )
    assert (
        len(
            await repo.list_fvg_zones(
                symbol="EURUSD", timeframe=None, as_of=None, unfilled_only=True, order_desc=False, tx=db_session
            )
        )
        == 1
    )
    assert len(await repo.list_fvg_zones(symbol="EURUSD", unfilled_only=False, order_desc=False, tx=db_session)) == 2

    assert len(await repo.list_liquidity_zones(symbol="EURUSD", timeframe="H1", tx=db_session)) == 1
    assert (
        await repo.get_latest_technical_indicator(
            symbol="EURUSD", timeframe="H1", indicator_name="RSI_14", until=now, tx=db_session
        )
        is not None
    )

    # Macro mixin methods and filters
    assert (
        len(
            await repo.list_economic_calendar_events(
                since=t1,
                until=now,
                event_name_like="NFP",
                impact_filter="high",
                currencies=["USD"],
                require_surprise_score=True,
                ascending=True,
                limit=10,
                synchronized=True,
                tx=db_session,
            )
        )
        == 1
    )
    assert (
        len(
            await repo.list_economic_calendar_events(
                impact_filter="medium", ascending=False, limit=None, synchronized=False, tx=db_session
            )
        )
        == 1
    )
    assert len(await repo.list_economic_calendar_events(impact_filter="high_and_medium", tx=db_session)) == 2
    assert len(await repo.list_economic_calendar_events(impact_filter="low", tx=db_session)) == 2

    assert len(await repo.list_treasury_yields(since=t1, until=now, tenor="10Y", tx=db_session)) == 1
    assert len(await repo.list_treasury_yields(since=t1, until=now, tenor=None, tx=db_session)) == 2

    assert len(await repo.list_bond_yields(until=now, since=t1, country_tenor="DE_10Y", limit=5, tx=db_session)) == 1
    assert len(await repo.list_bond_yields(until=now, since=None, country_tenor=None, limit=None, tx=db_session)) == 1

    assert len(await repo.list_interest_rates(until=now, tx=db_session)) == 1
    assert (
        len(
            await repo.list_central_bank_expectations(
                bank="FED", order_by_bank=True, limit=5, synchronized=True, tx=db_session
            )
        )
        == 1
    )
    assert (
        len(
            await repo.list_central_bank_expectations(
                bank=None, order_by_bank=False, limit=None, synchronized=False, tx=db_session
            )
        )
        == 2
    )
    assert len(await repo.list_fedwatch_probabilities(until=now, meeting_filter="Dec", tx=db_session)) == 1
    assert len(await repo.list_fedwatch_probabilities(until=now, meeting_filter=None, tx=db_session)) == 1
    assert len(await repo.list_cot_reports(until=now, market_codes=["EUR"], tx=db_session)) == 1
    assert len(await repo.list_cot_reports(until=now, market_codes=None, tx=db_session)) == 1
    assert len(await repo.list_vix_data(since=t1, until=now, tx=db_session)) == 1

    assert len(await repo.list_dxy_data(since=t1, until=now, limit=5, synchronized=True, tx=db_session)) == 1
    assert len(await repo.list_dxy_data(since=t1, until=None, limit=None, synchronized=False, tx=db_session)) == 1
    assert len(await repo.list_dxy_data(since=None, until=now, tx=db_session)) == 1
    assert len(await repo.list_dxy_data(since=None, until=None, tx=db_session)) == 1

    assert (
        len(
            await repo.list_news_items(
                cutoff=t1, until=now, query_text="CPI", currency="USD", allowed_impacts=["HIGH"], tx=db_session
            )
        )
        == 1
    )
    assert (
        len(
            await repo.list_news_items(
                cutoff=t1,
                until=now,
                query_text="CPI",
                currency="USD,EUR",
                allowed_impacts=["HIGH"],
                source_filter="rss",
                tx=db_session,
            )
        )
        == 1
    )
    assert (
        len(
            await repo.list_news_items(
                cutoff=t1, until=now, query_text=None, currency=" , ", allowed_impacts=None, tx=db_session
            )
        )
        == 1
    )
    assert (
        len(
            await repo.list_news_items(
                cutoff=t1, until=now, query_text=None, currency=None, allowed_impacts=None, tx=db_session
            )
        )
        == 1
    )
    assert len(await repo.list_recent_news_items_for_symbol(since=t1, symbol="USD", tx=db_session)) == 1
    assert len(await repo.list_recent_news_items_for_symbol(since=t1, symbol=None, tx=db_session)) == 1

    assert await repo.get_latest_news_digest(until=now, since=t1, tx=db_session) is not None
    assert await repo.get_latest_news_digest(until=now, since=None, tx=db_session) is not None
    assert await repo.get_latest_news_digest_slice(tx=db_session) is not None

    assert await repo.get_system_config_value(key="k1", tx=db_session) == "v1"
    assert await repo.get_first_system_config_value(keys=["missing", "k1"], tx=db_session) == "v1"
    assert await repo.list_system_config_values(keys=["k1", "k_empty", "k_none"], synchronized=True, tx=db_session) == [
        "v1"
    ]
    assert await repo.list_system_config_values(keys=["k1"], synchronized=False, tx=db_session) == ["v1"]

    assert await repo.get_latest_risk_state(since=t1, tx=db_session) is not None
    assert await repo.get_latest_fundamental_brief(tx=db_session) is not None
    assert len(await repo.list_recent_error_logs(since=t1, categories=["error"], tx=db_session)) == 1
    assert len(await repo.list_token_usage_by_model(since=t1, tx=db_session)) == 1
    assert len(await repo.list_token_usage_by_task(since=t1, tx=db_session)) == 1

    assert (
        len(
            await repo.list_paper_trades(
                status="closed", symbol="EURUSD", closed_since=t1, ascending_closed=True, tx=db_session
            )
        )
        == 1
    )
    assert (
        len(
            await repo.list_paper_trades(
                status=None, symbol=None, closed_since=None, ascending_closed=False, tx=db_session
            )
        )
        == 1
    )
    assert len(await repo.list_closed_positions_since(closed_since=t1, tx=db_session)) == 1
    assert len(await repo.list_asset_analyses_since(generated_since=t1, tx=db_session)) == 1

    # _safe_execute branches: None session, non-session object, _session_lock, concurrency retries, re-raise
    assert await repo.list_treasury_yields(since=t1, until=now, tx=None) == []
    assert await repo.list_treasury_yields(since=t1, until=now, tx=object()) == []

    lock = asyncio.Lock()
    setattr(db_session, "_session_lock", lock)
    assert len(await repo.list_treasury_yields(since=t1, until=now, tx=db_session)) == 2
    setattr(lock, "_owner_task", asyncio.current_task())
    assert len(await repo.list_treasury_yields(since=t1, until=now, tx=db_session)) == 2
    delattr(db_session, "_session_lock")

    retry_ok = _ConcurrencyRetrySession(db_session, fail_attempts=1, err_msg="database is locked")
    assert len(await repo.list_treasury_yields(since=t1, until=now, tx=retry_ok)) == 2

    retry_rb_fail = _ConcurrencyRetrySession(
        db_session, fail_attempts=1, err_msg="database is locked", fail_rollback=True
    )
    assert len(await repo.list_treasury_yields(since=t1, until=now, tx=retry_rb_fail)) == 2

    retry_exhaust = _ConcurrencyRetrySession(db_session, fail_attempts=5, err_msg="database is locked")
    with pytest.raises(RuntimeError, match="database is locked"):
        await repo.list_treasury_yields(since=t1, until=now, tx=retry_exhaust)

    non_concur = _ConcurrencyRetrySession(db_session, fail_attempts=1, err_msg="unexpected sql failure")
    with pytest.raises(RuntimeError, match="unexpected sql failure"):
        await repo.list_treasury_yields(since=t1, until=now, tx=non_concur)


@pytest.mark.asyncio
async def test_tool_submission_repository_and_queries(sqlite_env: dict[str, Any]) -> None:
    session_factory = sqlite_env["session_factory"]
    repo = SqlAlchemyToolSubmissionRepository()
    now = datetime.now(UTC)
    t1 = now - timedelta(hours=2)

    async with repo.open_tx() as tx_sess:
        await repo.upsert_system_config("sub_k", "v1", tx=tx_sess, commit=False)
        await repo.commit_tx(tx=tx_sess)
        await repo.upsert_system_config("sub_k", "v2", tx=tx_sess, commit=True)
        await repo.commit_tx(tx=None)
        await repo.rollback_tx(tx=None)
        await repo.rollback_tx(tx=tx_sess)

    async with session_factory() as sess:
        assert await repo.increment_system_config_counter("retry_cnt", tx=sess) == 1
        assert await repo.increment_system_config_counter("retry_cnt", tx=sess) == 2

        assert await repo.cleanup_stale_tool_caches(now=now, tx=sess) == 0
        sess.add_all(
            [
                SystemConfig(key="cache_tool_empty", value=""),
                SystemConfig(key="cache_tool_bad", value="{bad"),
                SystemConfig(key="cache_tool_fresh", value=json.dumps({"timestamp": now.isoformat()})),
                SystemConfig(
                    key="cache_tool_stale", value=json.dumps({"timestamp": (now - timedelta(days=3)).isoformat()})
                ),
            ]
        )
        await sess.commit()
        assert await repo.cleanup_stale_tool_caches(now=now, max_age_seconds=3600, tx=sess) == 3

        assert await repo.get_latest_fundamental_brief(tx=sess) is None
        assert await repo.get_latest_cot_report(market_code="EUR", tx=sess) is None
        assert await repo.get_latest_vix_close(tx=sess) is None
        assert await repo.get_latest_risk_state_since(since=t1, tx=sess) is None
        assert await repo.get_latest_price_close(symbol="EURUSD", timeframe="H1", as_of=now, tx=sess) is None
        assert await repo.get_latest_symbol_close(symbol="EURUSD", tx=sess) is None
        assert (
            await repo.get_latest_indicator_value_json(
                symbol="EURUSD", timeframe="H1", indicator_name="RSI", as_of=now, tx=sess
            )
            is None
        )
        assert await repo.get_system_config_value("absent", tx=sess) is None
        assert await repo.get_first_system_config_value(["absent"], tx=sess) is None

        b1 = await repo.create_fundamental_brief(
            generated_at=t1,
            valid_until=now + timedelta(hours=6),
            content_markdown="# Brief 1",
            structured_json='{"regime":"neutral"}',
            confidence=0.7,
            risk_sentiment="neutral",
            tx=sess,
        )
        b2 = await repo.create_fundamental_brief(
            generated_at=now,
            valid_until=now + timedelta(hours=6),
            content_markdown="# Brief 2",
            structured_json='{"regime":"risk_on"}',
            confidence=0.85,
            risk_sentiment="risk_on",
            tx=sess,
        )
        assert await repo.get_latest_fundamental_brief(tx=sess) is not None
        assert await repo.get_latest_fundamental_brief_id(tx=sess) == b2.brief_id
        assert len(await repo.list_recent_fundamental_briefs(limit=5, tx=sess)) == 2
        prev_brief = await repo.get_previous_fundamental_brief_record(exclude_brief_id=b2.brief_id, tx=sess)
        assert prev_brief is not None

        payload_none = ToolAssetAnalysisPayload(
            symbol="EURUSD",
            generated_at=t1,
            brief_id=b1.brief_id,
            decision="buy",
            confidence=0.75,
            entry_zone='{"price": 1.08}',
            stop_loss=1.07,
            take_profit=1.10,
            invalidation="break low",
            invalidation_price=1.069,
            invalidation_direction="below",
            reevaluation_trigger="{}",
            rationale="r1",
            priced_in_score=20,
            priced_in_override_justification=None,
            confluence_score=80,
            confluence_factors_json="[]",
            specialist_biases_json="",
            context_snapshot_id="snap1",
            ssvp_cds_score_at_analysis=0.9,
            decision_source="llm",
            source_strategy_id=None,
            has_playbook_id=True,
            price_at_analysis=None,
        )
        assert await repo.update_existing_asset_analysis(analysis_id=999999, payload=payload_none, tx=sess) is None
        aid1 = await repo.create_asset_analysis_and_flush(payload=payload_none, tx=sess)
        assert aid1 is not None

        payload_with = ToolAssetAnalysisPayload(
            symbol="EURUSD",
            generated_at=now,
            brief_id=b2.brief_id,
            decision="sell",
            confidence=0.85,
            entry_zone='{"price": 1.09}',
            stop_loss=1.10,
            take_profit=1.07,
            invalidation="break high",
            invalidation_price=1.105,
            invalidation_direction="above",
            reevaluation_trigger="{}",
            rationale="r2",
            priced_in_score=10,
            priced_in_override_justification="ok",
            confluence_score=90,
            confluence_factors_json='["ob"]',
            specialist_biases_json='{"macro":"bear"}',
            context_snapshot_id="snap2",
            ssvp_cds_score_at_analysis=0.95,
            decision_source="playbook",
            source_strategy_id="strat_1",
            has_playbook_id=False,
            price_at_analysis=1.09,
        )
        aid2 = await repo.create_asset_analysis_and_flush(payload=payload_with, tx=sess)
        assert aid2 is not None
        upd1 = await repo.update_existing_asset_analysis(analysis_id=aid1, payload=payload_with, tx=sess)
        assert upd1 is not None and upd1.decision == "sell"
        upd_keep = await repo.update_existing_asset_analysis(analysis_id=aid1, payload=payload_none, tx=sess)
        assert upd_keep is not None
        payload_clear = ToolAssetAnalysisPayload(**{**payload_none.__dict__, "has_playbook_id": False})
        upd2 = await repo.update_existing_asset_analysis(analysis_id=aid1, payload=payload_clear, tx=sess)
        assert upd2 is not None

        assert await repo.cancel_superseded_pending_triggers(symbol="EURUSD", exclude_analysis_id=aid2, tx=sess) == 0
        await repo.add_trade_trigger(
            asset_analysis_id=aid1, trigger_type="price_level", condition_json='{"p": 1.08}', tx=sess
        )
        await sess.commit()
        assert await repo.cancel_superseded_pending_triggers(symbol="EURUSD", exclude_analysis_id=aid2, tx=sess) == 1

        # Populate market & macro records for _tool_submission_market_queries & _tool_submission_queries
        sess.add_all(
            [
                PriceOHLCV(
                    symbol="EURUSD",
                    timeframe="H1",
                    timestamp=t1,
                    open=1.08,
                    high=1.09,
                    low=1.07,
                    close=1.085,
                    volume=100,
                ),
                TechnicalIndicator(
                    symbol="EURUSD", timeframe="H1", timestamp=t1, indicator_name="RSI", value_json='{"v": 52}'
                ),
                FVGZone(
                    symbol="EURUSD",
                    timeframe="H1",
                    gap_high=1.088,
                    gap_low=1.084,
                    direction="bullish",
                    formed_at=t1,
                    filled_at=None,
                ),
                OrderBlock(
                    symbol="EURUSD",
                    timeframe="H1",
                    direction="bullish",
                    price_high=1.082,
                    price_low=1.078,
                    formed_at=t1,
                    mitigated_at=None,
                ),
                SwingPoint(symbol="EURUSD", timeframe="H1", timestamp=t1, type="low", price=1.07),
                SwingPoint(symbol="EURUSD", timeframe="H1", timestamp=t1, type="high", price=1.10),
                SRZone(symbol="EURUSD", timeframe="H1", price_high=1.095, price_low=1.09, strength=3),
                LiquidityZone(
                    symbol="EURUSD", timeframe="H1", zone_high=1.099, zone_low=1.096, type="above_swing_high"
                ),
                COTReport(
                    report_date=t1,
                    market_code="EUR",
                    dealer_long=1,
                    dealer_short=1,
                    asset_mgr_long=2,
                    asset_mgr_short=1,
                    leveraged_long=5,
                    leveraged_short=2,
                ),
                VIXData(date=t1, close=17.3),
                EconomicCalendar(event_name="FOMC", currency="USD", impact="high", event_time=now),
                NewsItem(source="rss", title="BREAKING news", url="https://x.test/b", fetched_at=now),
                PaperTradeRecord(
                    symbol="EURUSD",
                    direction="buy",
                    entry_price=1.08,
                    stop_loss=1.07,
                    take_profit=1.10,
                    status="closed",
                    opened_at=t1,
                    closed_at=now,
                    pnl_pct=1.0,
                ),
                Position(symbol="EURUSD", direction="buy", volume=0.1, entry_price=1.08, status="open", opened_at=t1),
                RiskState(date=now, trading_paused=False, daily_pnl=25.0, current_drawdown=1.2),
                ActivityLog(category="error", description="Err", actor="sys", timestamp=now),
            ]
        )
        await sess.commit()

        assert await repo.get_system_config_value("sub_k", tx=sess) == "v2"
        assert await repo.get_system_config_value_safe("sub_k", tx=None) is None
        assert await repo.get_system_config_value_safe("sub_k", tx=sess, max_retries=0) is None
        assert await repo.get_system_config_value_safe("absent", tx=sess) is None
        assert await repo.get_system_config_value_safe("sub_k", tx=object()) is None
        lock = asyncio.Lock()
        setattr(sess, "_session_lock", lock)
        assert await repo.get_system_config_value_safe("sub_k", tx=sess) == "v2"
        setattr(lock, "_owner_task", asyncio.current_task())
        assert await repo.get_system_config_value_safe("sub_k", tx=sess) == "v2"
        delattr(sess, "_session_lock")

        retry_s = _ConcurrencyRetrySession(sess, fail_attempts=1, err_msg="database is locked")
        assert await repo.get_system_config_value_safe("sub_k", tx=retry_s) == "v2"
        retry_rb = _ConcurrencyRetrySession(sess, fail_attempts=1, err_msg="database is locked", fail_rollback=True)
        assert await repo.get_system_config_value_safe("sub_k", tx=retry_rb) == "v2"
        with pytest.raises(RuntimeError, match="other err"):
            await repo.get_system_config_value_safe(
                "sub_k",
                tx=_ConcurrencyRetrySession(sess, fail_attempts=1, err_msg="other err"),
            )

        assert await repo.get_first_system_config_value(["sub_k"], tx=sess) == "v2"
        assert await repo.get_latest_price_close(symbol="EURUSD", timeframe="H1", as_of=now, tx=sess) == 1.085
        assert await repo.get_latest_symbol_close(symbol="EURUSD", tx=sess) == 1.085
        assert len(await repo.list_recent_price_bars(symbol="EURUSD", timeframe="H1", as_of=now, limit=5, tx=sess)) == 1
        stats = await repo.get_ohlcv_count_and_latest_timestamp(symbol="EURUSD", timeframes=["H1"], as_of=now, tx=sess)
        assert stats.bar_count == 1
        assert (
            await repo.get_latest_indicator_value_json(
                symbol="EURUSD", timeframe="H1", indicator_name="RSI", as_of=now, tx=sess
            )
            == '{"v": 52}'
        )
        assert (
            len(
                await repo.list_indicator_value_jsons(
                    symbol="EURUSD", timeframe="H1", indicator_name="RSI", since=t1, until=now, limit=5, tx=sess
                )
            )
            == 1
        )
        assert (
            await repo.get_latest_indicator_timestamp(symbol="EURUSD", timeframes=["H1"], as_of=now, tx=sess)
            is not None
        )

        assert (
            len(
                await repo.list_unfilled_fvg_zones(
                    symbol="EURUSD", timeframes=["H1"], limit=5, order_by_formed_desc=True, tx=sess
                )
            )
            == 1
        )
        assert (
            len(
                await repo.list_unfilled_fvg_zones(
                    symbol="EURUSD", timeframes=["H1"], limit=None, order_by_formed_desc=False, tx=sess
                )
            )
            == 1
        )
        assert (
            len(
                await repo.list_unmitigated_order_blocks(
                    symbol="EURUSD", timeframes=["H1"], limit=5, order_by_formed_desc=True, tx=sess
                )
            )
            == 1
        )
        assert (
            len(
                await repo.list_unmitigated_order_blocks(
                    symbol="EURUSD", timeframes=["H1"], limit=None, order_by_formed_desc=False, tx=sess
                )
            )
            == 1
        )
        assert (
            len(
                await repo.list_swing_points_around_entry(
                    symbol="EURUSD", timeframes=["H1"], swing_type="low", entry_price=1.08, limit=5, tx=sess
                )
            )
            == 1
        )
        assert (
            len(
                await repo.list_swing_points_around_entry(
                    symbol="EURUSD", timeframes=["H1"], swing_type="high", entry_price=1.08, limit=5, tx=sess
                )
            )
            == 1
        )
        assert len(await repo.list_recent_swing_points(symbol="EURUSD", timeframes=["H1"], limit=5, tx=sess)) == 2
        assert len(await repo.list_sr_zones(symbol="EURUSD", timeframes=["H1"], tx=sess)) == 1
        assert len(await repo.list_liquidity_zones(symbol="EURUSD", timeframes=["H1"], tx=sess)) == 1

        cot = await repo.get_latest_cot_report(market_code="EUR", tx=sess)
        assert cot is not None and cot.leveraged_long == 5.0
        assert await repo.get_latest_vix_close(tx=sess) == 17.3
        assert len(await repo.list_high_impact_events(start_time=t1, end_time=now, limit=1, tx=sess)) == 1
        assert (
            len(
                await repo.list_high_impact_events(
                    start_time=now + timedelta(days=1), end_time=now + timedelta(days=2), limit=1, tx=sess
                )
            )
            == 0
        )
        assert len(await repo.list_high_impact_events(start_time=t1, end_time=now, limit=5, tx=sess)) == 1
        assert await repo.count_recent_breaking_news_and_high_events(since=t1, until=now, tx=sess) == 2

        assert (
            len(
                await repo.list_paper_trades(
                    symbol="EURUSD", status="closed", closed_since=t1, limit=5, order_by_opened_desc=True, tx=sess
                )
            )
            == 1
        )
        assert (
            len(
                await repo.list_paper_trades(
                    symbol=None, status=None, closed_since=None, limit=None, order_by_opened_desc=False, tx=sess
                )
            )
            == 1
        )
        assert (
            len(
                await repo.list_live_positions(
                    symbol="EURUSD", status="open", opened_since=t1, limit=5, order_by_opened_desc=True, tx=sess
                )
            )
            == 1
        )
        assert (
            len(
                await repo.list_live_positions(
                    symbol=None, status=None, opened_since=None, limit=None, order_by_opened_desc=False, tx=sess
                )
            )
            == 1
        )

        await repo.add_trade_trigger(
            asset_analysis_id=aid2, trigger_type="price_level", condition_json='{"p": 1.09}', status="pending", tx=sess
        )
        await sess.commit()
        assert (
            len(await repo.list_trade_triggers_with_analysis(symbol="EURUSD", status="pending", limit=5, tx=sess)) == 1
        )
        assert len(await repo.list_trade_triggers_with_analysis(symbol=None, status=None, limit=5, tx=sess)) == 2
        rs = await repo.get_latest_risk_state_since(since=t1, tx=sess)
        assert rs is not None and rs.daily_pnl == 25.0
        assert await repo.count_recent_error_logs(since=t1, categories=["error"], limit=5, tx=sess) == 1


@pytest.mark.asyncio
async def test_tool_trade_intel_repository_query_and_ops(sqlite_env: dict[str, Any]) -> None:
    session_factory = sqlite_env["session_factory"]
    tmp_path: Path = sqlite_env["tmp_path"]
    repo = SqlAlchemyToolTradeIntelRepository()
    now = datetime.now(UTC)
    t1 = now - timedelta(hours=3)
    t2 = now - timedelta(hours=1)

    async with repo.open_tx() as tx_sess:
        await repo.log_activity(
            tx=tx_sess, category="trading", description="uncommitted", actor="test", timestamp=now, commit=False
        )
        await repo.commit_tx(tx=tx_sess)
        await repo.log_activity(
            tx=tx_sess, category="system", description="alert event", actor="test", timestamp=now, commit=True
        )

    async with session_factory() as sess:
        assert await repo.get_latest_price_close(tx=sess, symbol="EURUSD") is None
        assert await repo.get_closed_paper_pnl_pct_sum(tx=sess) is None
        assert await repo.list_order_slippage_samples(tx=None, symbol="EURUSD", cutoff=t1) == []
        assert await repo.get_spilled_blob_payload(tx=sess, blob_id="missing") is None
        assert (
            await repo.archive_market_intelligence(
                tx=sess, intel_id=99999, archived_at=now, activity_description="none"
            )
            is None
        )

        await repo.create_behavioral_quarantine_preference(
            tx=sess, user_id="u1", category="quarantine", key="q1", value_json='{"block": true}', created_at=now
        )
        intel = await repo.create_market_intelligence(
            tx=sess,
            telegram_user_id="tg1",
            intel_type="breaking_news",
            title="Shock",
            summary="Fed hike",
            full_content="Full",
            affected_symbols="USD",
            directive="caution",
            target_cycle="next_cycle_only",
            created_at=t1,
            expires_at=now + timedelta(hours=4),
            metadata_json='{"src": "manual"}',
            chronicle_entry={
                "event_date": t1,
                "category": "policy_change",
                "headline": "Hike",
                "narrative": "N",
                "currencies_affected": "USD",
                "severity": "high",
                "is_ongoing": True,
                "created_at": t1,
            },
            activity_description="intel_created",
        )
        intel2 = await repo.create_market_intelligence(
            tx=sess,
            telegram_user_id="tg2",
            intel_type="tactical_directive",
            title="NoChronicle",
            summary="Neutral",
            full_content=None,
            affected_symbols="ALL",
            directive="neutral",
            target_cycle="continuous",
            created_at=t2,
            expires_at=now + timedelta(hours=4),
            metadata_json=None,
            chronicle_entry=None,
            activity_description="intel2_created",
        )
        archived = await repo.archive_market_intelligence(
            tx=sess, intel_id=intel2.id, archived_at=now, activity_description="arch"
        )
        assert archived is not None

        await repo.create_price_alert_trigger(tx=sess, condition_json='{"symbol": "EURUSD"}', created_at=now)
        await repo.create_journal_entry(
            tx=sess, user_id="u1", content="Good entry", symbol="EURUSD", sentiment_tag="calm", broker_ticket_ref=101
        )

        brief = FundamentalBrief(generated_at=t1, risk_sentiment="neutral")
        analysis = AssetAnalysis(
            symbol="EURUSD", decision="buy", confidence=0.85, generated_at=t2, debate_verdict="confirmed"
        )
        sess.add_all([brief, analysis])
        await sess.flush()

        ord1 = Order(
            symbol="EURUSD",
            order_type="MARKET",
            direction="BUY",
            requested_price=1.08,
            requested_volume=0.1,
            slippage_pips=0.5,
            status=OrderStatus.PENDING_SUBMIT,
            created_at=t1,
        )
        sess.add(ord1)
        pos_open = Position(
            symbol="EURUSD",
            direction="buy",
            volume=0.1,
            entry_price=1.08,
            mt5_ticket=202,
            status="open",
            opened_at=t1,
            pnl=15.0,
        )
        pos_win = Position(
            symbol="GBPUSD",
            direction="buy",
            volume=0.1,
            entry_price=1.25,
            mt5_ticket=203,
            status="open",
            opened_at=t1,
            pnl=25.0,
        )
        pos_loss = Position(
            symbol="USDJPY",
            direction="sell",
            volume=0.1,
            entry_price=150.0,
            mt5_ticket=204,
            status="open",
            opened_at=t1,
            pnl=-15.0,
        )
        pos_zero = Position(
            symbol="AUDUSD",
            direction="buy",
            volume=0.1,
            entry_price=0.66,
            mt5_ticket=205,
            status="open",
            opened_at=t1,
            pnl=0.0,
        )
        pos_closed = Position(
            symbol="EURUSD",
            direction="buy",
            volume=0.1,
            entry_price=1.08,
            mt5_ticket=206,
            status="closed",
            is_paper=False,
            opened_at=t1,
            closed_at=t2,
            pnl=40.0,
        )
        pt_open = PaperTradeRecord(
            symbol="EURUSD",
            direction="buy",
            entry_price=1.08,
            stop_loss=1.07,
            take_profit=1.10,
            status="open",
            opened_at=t1,
            analysis_id=analysis.id,
        )
        pt_win = PaperTradeRecord(
            symbol="EURUSD",
            direction="buy",
            entry_price=1.08,
            stop_loss=1.07,
            take_profit=1.10,
            status="closed",
            opened_at=t1,
            closed_at=t2,
            pnl_pct=1.2,
            analysis_id=analysis.id,
        )
        pt_loss = PaperTradeRecord(
            symbol="GBPUSD",
            direction="sell",
            entry_price=1.25,
            stop_loss=1.26,
            take_profit=1.23,
            status="closed",
            opened_at=t1,
            closed_at=t2,
            pnl_pct=-0.5,
            analysis_id=analysis.id,
        )
        sess.add_all(
            [
                pos_open,
                pos_win,
                pos_loss,
                pos_zero,
                pos_closed,
                pt_open,
                pt_win,
                pt_loss,
                PriceOHLCV(
                    symbol="EURUSD",
                    timeframe="H1",
                    timestamp=t1,
                    open=1.08,
                    high=1.09,
                    low=1.07,
                    close=1.085,
                    volume=10,
                ),
                PriceOHLCV(
                    symbol="EURUSD",
                    timeframe="H1",
                    timestamp=t2,
                    open=1.085,
                    high=1.095,
                    low=1.08,
                    close=1.092,
                    volume=20,
                ),
                TradeOutcome(symbol="EURUSD", direction="buy", closed_at=t2),
                OrderLog(
                    action="place",
                    symbol="EURUSD",
                    requested_by="agent",
                    approved_by=None,
                    result="rejected",
                    timestamp=t2,
                ),
                DecisionReflection(
                    symbol="EURUSD",
                    decision="buy",
                    confidence=0.8,
                    status="pending",
                    analysis_id=analysis.id,
                    created_at=t2,
                ),
                TelegramConversation(telegram_user_id="tg1", role="user", message="hi", timestamp=t2),
                ContextSpillBlob(blob_id="blob_1", tool_name="t", payload_text="spilled payload"),
            ]
        )
        await sess.commit()

        # Insert non-numeric slippage via raw SQLite to exercise isinstance(val, (int, float)) False
        await sess.execute(
            text(
                "INSERT INTO orders (id, client_order_id, symbol, order_type, direction, requested_price, slippage_pips, requested_volume, filled_volume, status, replay_policy, created_at, updated_at) "
                "VALUES ('bad_ord', 'CID_BAD', 'GBPUSD', 'MARKET', 'BUY', 1.08, 'nan_str', 0.1, 0.0, 'SUBMITTED', 'never', :ts, :ts)"
            ),
            {"ts": now.isoformat()},
        )
        await sess.commit()

        assert len(await repo.cancel_stale_paper_orders(tx=sess, cutoff=now)) >= 1
        assert await repo.close_open_positions_batch(tx=sess, filter_type="profit", closed_at=now) == 2
        assert await repo.close_open_positions_batch(tx=sess, filter_type="loss", closed_at=now) == 1
        assert await repo.close_open_positions_batch(tx=sess, filter_type="other", closed_at=now) == 0
        assert await repo.close_open_positions_batch(tx=sess, filter_type="all", closed_at=now) == 1

        # Query coverage
        assert len(await repo.list_activity_logs(tx=sess, categories=["trading"], search="intel")) >= 1
        assert len(await repo.list_activity_logs(tx=sess, categories=["trading", "system"], search=None)) >= 2
        assert len(await repo.list_activity_logs(tx=sess, categories=None, search=None)) >= 2
        assert await repo.list_open_positions(tx=sess, broker_ticket=202, symbol="EURUSD") == []
        assert await repo.list_open_positions(tx=sess, broker_ticket=None, symbol=None) == []
        assert len(await repo.list_open_paper_trades(tx=sess)) == 1
        assert await repo.get_latest_price_close(tx=sess, symbol="EURUSD") == 1.092
        assert await repo.get_closed_paper_pnl_pct_sum(tx=sess) == pytest.approx(0.7)
        assert await repo.list_order_slippage_samples(tx=sess, symbol="EURUSD", cutoff=t1 - timedelta(hours=1)) == [0.5]
        assert await repo.list_order_slippage_samples(tx=sess, symbol="GBPUSD", cutoff=t1 - timedelta(hours=1)) == []

        assert (
            len(
                await repo.list_paper_trade_history(
                    tx=sess, status="closed", symbol="EURUSD", opened_since=t1 - timedelta(hours=1)
                )
            )
            == 1
        )
        assert len(await repo.list_paper_trade_history(tx=sess, status="all", symbol=None, opened_since=None)) == 3
        assert (
            len(
                await repo.list_position_history(
                    tx=sess,
                    status="closed",
                    is_paper=False,
                    symbol="EURUSD",
                    opened_since=t1 - timedelta(hours=1),
                    closed_since=t1,
                    order_by_closed=True,
                    limit=5,
                )
            )
            >= 1
        )
        assert (
            len(
                await repo.list_position_history(
                    tx=sess,
                    status="all",
                    is_paper=None,
                    symbol=None,
                    opened_since=None,
                    closed_since=None,
                    order_by_closed=False,
                    limit=None,
                )
            )
            >= 5
        )
        assert len(await repo.list_position_history(tx=sess, order_by_closed=False, limit=5)) == 5

        assert len(await repo.list_closed_paper_trades(tx=sess, symbol="EURUSD", limit=5)) == 1
        assert len(await repo.list_closed_paper_trades(tx=sess, symbol=None, limit=None)) == 2
        assert await repo.get_latest_paper_trade(tx=sess) is not None
        assert await repo.get_paper_trade_by_id(tx=sess, trade_id=pt_win.id) is not None
        assert await repo.get_position_by_id_or_ticket(tx=sess, trade_id=206) is not None
        tot_pnl, tot_cnt, win_cnt = await repo.aggregate_closed_position_pnl(tx=sess, is_paper=False, closed_since=t1)
        assert tot_cnt >= 1 and win_cnt >= 1 and tot_pnl >= 40.0

        assert len(await repo.list_forward_ohlcv_bars(tx=sess, symbol="EURUSD", timeframe="H1", after_ts=t1)) == 1
        assert len(await repo.list_closed_trade_outcomes(tx=sess, cutoff=t1, symbol="EURUSD")) == 1
        assert len(await repo.list_closed_trade_outcomes(tx=sess, cutoff=t1, symbol=None)) == 1
        assert len(await repo.list_closed_positions_since(tx=sess, cutoff=t1, symbol="EURUSD")) >= 1
        assert len(await repo.list_closed_positions_since(tx=sess, cutoff=t1, symbol=None)) >= 1
        assert len(await repo.list_order_logs_since(tx=sess, cutoff=t1, symbol="EURUSD")) == 1
        assert len(await repo.list_order_logs_since(tx=sess, cutoff=t1, symbol=None)) == 1
        assert len(await repo.list_rejected_order_logs(tx=sess, cutoff=t1, limit=5, symbol="EURUSD")) == 1
        assert len(await repo.list_rejected_order_logs(tx=sess, cutoff=t1, limit=5, symbol=None)) == 1
        assert len(await repo.list_active_market_intelligence(tx=sess, now_utc=now)) == 1
        assert intel.id is not None

        assert len(await repo.list_debate_analyses_since(tx=sess, cutoff=t1, symbol="EURUSD", limit=5)) == 1
        assert len(await repo.list_debate_analyses_since(tx=sess, cutoff=t1, symbol=None, limit=None)) == 1
        assert (
            len(
                await repo.list_market_chronicles(
                    tx=sess, limit=5, start_dt=t1 - timedelta(hours=1), end_dt=now, category="policy"
                )
            )
            == 1
        )
        assert len(await repo.list_market_chronicles(tx=sess, limit=5, start_dt=None, end_dt=None, category=None)) == 1
        assert len(await repo.list_pending_decision_reflections(tx=sess, since=t1)) == 1
        assert await repo.get_latest_decision_reflection(tx=sess, symbol="EURUSD", analysis_id=analysis.id) is not None
        assert await repo.get_latest_decision_reflection(tx=sess, symbol="EURUSD", analysis_id=None) is not None
        assert await repo.get_asset_analysis_by_id(tx=sess, analysis_id=analysis.id) is not None
        assert len(await repo.list_asset_analyses(tx=sess, symbol="EURUSD", before_dt=now, since_dt=t1, limit=5)) == 1
        assert len(await repo.list_asset_analyses(tx=sess, symbol=None, before_dt=None, since_dt=None, limit=5)) == 1

        assert (
            len(
                await repo.list_signal_performance_pairs(
                    tx=sess, cutoff=t1, min_confidence=0.5, max_confidence=1.0, outcome="win", symbol="EURUSD"
                )
            )
            == 1
        )
        assert (
            len(
                await repo.list_signal_performance_pairs(
                    tx=sess, cutoff=t1, min_confidence=0.5, max_confidence=1.0, outcome="loss", symbol=None
                )
            )
            == 1
        )
        assert (
            len(
                await repo.list_signal_performance_pairs(
                    tx=sess, cutoff=t1, min_confidence=0.5, max_confidence=1.0, outcome="all", symbol=None
                )
            )
            >= 2
        )

        assert len(await repo.list_active_trade_triggers(tx=sess, symbol="EURUSD")) == 1
        assert len(await repo.list_active_trade_triggers(tx=sess, symbol=None)) == 1
        assert len(await repo.list_recent_conversations(tx=sess)) == 1
        assert await repo.get_latest_fundamental_brief(tx=sess) is not None
        assert len(await repo.export_named_dataset_rows(tx=sess, table_name="paper_trades")) >= 1
        assert len(await repo.export_named_dataset_rows(tx=sess, table_name="chronicle")) >= 1
        assert len(await repo.list_journal_entries(tx=sess, symbol="EURUSD", sentiment_tag="calm")) == 1
        assert len(await repo.list_journal_entries(tx=sess, symbol=None, sentiment_tag=None)) == 1
        assert await repo.get_spilled_blob_payload(tx=sess, blob_id="blob_1") == "spilled payload"

        # Ops schema / serialize / read_table_records / readonly SQL / backup
        class _LocalBase(DeclarativeBase):
            pass

        class _SecretModel(_LocalBase):
            __tablename__ = "tmp_secret_rows"
            id: Mapped[int] = mapped_column(primary_key=True)
            api_secret: Mapped[str] = mapped_column()
            created_day: Mapped[date] = mapped_column()

        ser = repo.serialize_table_row(
            row=_SecretModel(id=1, api_secret="super_secret", created_day=date(2026, 11, 24)),
            columns=["api_secret", "created_day"],
        )
        assert ser == {"api_secret": "********", "created_day": "2026-11-24"}
        assert repo.serialize_table_row(row=object()) == {}

        assert repo.inspect_database_schema(table_filter="missing_tbl")["status"] == "error"
        assert repo.inspect_database_schema(table_filter="paper_trade_records")["status"] == "success"
        assert repo.inspect_database_schema()["status"] == "success"

        assert (await repo.read_table_records(tx=sess, table_name="bad_tbl"))["status"] == "error"
        r_pt = await repo.read_table_records(
            tx=sess,
            table_name="paper_trade_records",
            filters={
                "pnl_usd": {"gt": 5},
                "profit": {"lte": 5.0},
                "symbol": ["EURUSD", "GBPUSD"],
                "exit_reason": {"is_null": True},
                "direction": {"ilike": "bu", "like": "%u%", "neq": "sell"},
                "entry_price": {"gte": 1.0, "lt": 2.0},
                "id": {"in": [pt_open.id, pt_win.id]},
                "nonexistent_col": 123,
            },
            order_by="id asc",
            columns=["id", "symbol"],
        )
        assert r_pt["status"] == "success"
        r_pt_desc = await repo.read_table_records(
            tx=sess,
            table_name="paper_trade_records",
            filters={
                "pnl_usd": {"gt": -1},
                "exit_reason": {"is_null": False},
                "id": {"in": "not_a_list"},
                "stop_loss": None,
            },
            order_by="id desc",
        )
        assert r_pt_desc["status"] == "success"
        r_refl = await repo.read_table_records(
            tx=sess,
            table_name="decision_reflections",
            filters={"pnl_usd": 0.0, "symbol": "EURUSD"},
            order_by="bad_sort_col",
        )
        assert r_refl["status"] == "success"
        r_to = await repo.read_table_records(
            tx=sess,
            table_name="trade_outcomes",
            filters={"pnl_usd": {"gt": -100.0}},
        )
        assert r_to["status"] == "success"
        r_act = await repo.read_table_records(
            tx=sess,
            table_name="activity_log",
            filters={"pnl_usd": 1, "profit": 1},
            order_by="id",
        )
        assert r_act["status"] == "success"
        r_err = await repo.read_table_records(
            tx=sess,
            table_name="activity_log",
            filters=cast(Any, "not_a_mapping"),
            limit=5,
        )
        assert r_err["status"] == "success"

        sql_ok = await repo.execute_readonly_sql(
            tx=sess,
            sql="SELECT 1 AS num_val, 'abc' AS text_val, 'tok123' AS api_token, NULL AS null_val",
        )
        assert sql_ok["status"] == "success" and sql_ok["rows"][0]["api_token"] == "********"

        sqlite3.register_converter("ts_dt", lambda b: datetime.fromisoformat(b.decode()))
        dt_engine = create_async_engine(
            "sqlite+aiosqlite:///:memory:",
            connect_args={"detect_types": sqlite3.PARSE_COLNAMES},
        )
        try:
            dt_sf = async_sessionmaker(dt_engine, class_=AsyncSession, expire_on_commit=False)
            async with dt_sf() as dt_sess:
                sql_dt = await repo.execute_readonly_sql(
                    tx=dt_sess,
                    sql="SELECT '2026-11-24T00:00:00+00:00' AS \"ts [ts_dt]\"",
                )
                assert sql_dt["status"] == "success" and isinstance(sql_dt["rows"][0]["ts"], str)
        finally:
            await dt_engine.dispose()

        sql_err = await repo.execute_readonly_sql(tx=sess, sql="SELECT * FROM no_such_table")
        assert sql_err["status"] == "error"

        await sess.execute(text("DROP TABLE market_chronicle"))
        await sess.commit()
        r_drop = await repo.read_table_records(tx=sess, table_name="market_chronicle")
        assert r_drop["status"] == "error"

    bkp_res = await repo.create_database_backup(
        settings={
            "database": {
                "url": sqlite_env["db_url"],
                "backup": {"enabled": True, "backup_dir": str(tmp_path / "backups")},
            }
        },
        force=True,
    )
    assert bkp_res.get("success") is True or "file" in bkp_res


@pytest.mark.asyncio
async def test_service_benchmark_and_cli_store_repositories(
    sqlite_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    session_factory = sqlite_env["session_factory"]
    tx_opener = sqlite_env["tx_opener"]
    tmp_path: Path = sqlite_env["tmp_path"]
    now = datetime.now(UTC)

    bench_repo = SqlAlchemyServiceBenchmarkStoreRepository()
    reg = bench_repo.get_runtime_model_registry_bundle()
    assert "CANDIDATE_MODELS" in reg
    cands, matrix = bench_repo.list_candidate_models_and_router_matrix({})
    assert isinstance(cands, list) and isinstance(matrix, dict)
    assert isinstance(bench_repo.get_tier_models("flash", {}), list)

    empty_lb = await bench_repo.get_benchmark_leaderboard(tx_opener=tx_opener)
    assert empty_lb["leaderboard"] == []
    assert await bench_repo.get_backtest_run_details(run_id=9999, tx_opener=tx_opener) is None
    assert await bench_repo.get_benchmark_run_detail_rows(run_id=9999, tx_opener=tx_opener) is None

    async with session_factory() as sess:
        bt_run = BacktestRun(
            mode="replay", start_date=now - timedelta(days=5), end_date=now, total_trades=1, win_rate=100.0
        )
        sess.add(bt_run)
        await sess.flush()
        sess.add(
            BacktestTrade(
                run_id=bt_run.id,
                symbol="EURUSD",
                direction="buy",
                entry_time=now,
                entry_price=1.08,
                stop_loss=1.07,
                take_profit=1.10,
                pnl_pct=1.2,
            )
        )

        bm_run1 = BenchmarkRun(
            started_at=now - timedelta(hours=1),
            finished_at=now,
            judge_model="j1",
            reference_model="r1",
            tasks_json='["t1"]',
            models_json='["m1"]',
        )
        bm_run2 = BenchmarkRun(
            started_at=now,
            finished_at=None,
            judge_model="j1",
            reference_model="r1",
            tasks_json="{bad",
            models_json=None,
        )
        bm_run3 = BenchmarkRun(
            started_at=now - timedelta(minutes=30),
            finished_at=None,
            judge_model="j1",
            reference_model="r1",
            tasks_json="[]",
            models_json="{bad",
        )
        sess.add_all([bm_run1, bm_run2, bm_run3])
        await sess.flush()
        sess.add_all(
            [
                BenchmarkResult(
                    run_id=bm_run2.id,
                    task_id="t1",
                    category="c1",
                    model_name="m1",
                    provider="gemini",
                    context_key="ctx",
                    overall_score=0.85,
                    latency_s=1.0,
                    cost_usd=0.001,
                    input_tokens=10,
                    output_tokens=5,
                    judge_scores_json='{"a":1}',
                    error=None,
                ),
                BenchmarkResult(
                    run_id=bm_run2.id,
                    task_id="t3",
                    category="c1",
                    model_name="m1",
                    provider="gemini",
                    context_key="ctx",
                    overall_score=0.75,
                    latency_s=1.5,
                    cost_usd=0.001,
                    input_tokens=10,
                    output_tokens=5,
                    judge_scores_json='{"a":1}',
                    error=None,
                ),
                BenchmarkResult(
                    run_id=bm_run2.id,
                    task_id="t1",
                    category="c1",
                    model_name="m2",
                    provider="gemini",
                    context_key="ctx",
                    overall_score=0.50,
                    latency_s=2.0,
                    cost_usd=0.002,
                    input_tokens=10,
                    output_tokens=5,
                    judge_scores_json="{bad",
                    error=None,
                ),
                BenchmarkResult(
                    run_id=bm_run2.id,
                    task_id="t2",
                    category="c1",
                    model_name="m3",
                    provider="gemini",
                    context_key="ctx",
                    overall_score=None,
                    latency_s=1.0,
                    cost_usd=0.0,
                    error="timeout",
                ),
                BenchmarkResult(
                    run_id=bm_run1.id,
                    task_id="jev_news_realtime",
                    category="news",
                    model_name="m1",
                    provider="typesafe",
                    context_key="ctx",
                    overall_score=0.90,
                    latency_s=0.1,
                    cost_usd=0.0001,
                    judge_scores_json='{"a":1}',
                    error=None,
                ),
            ]
        )
        await sess.commit()
        bt_id, bm_id = bt_run.id, bm_run2.id

    assert (await bench_repo.list_backtest_runs(tx_opener=tx_opener))["total"] == 1
    bt_det = await bench_repo.get_backtest_run_details(run_id=bt_id, limit=1, offset=0, tx_opener=tx_opener)
    assert bt_det is not None and bt_det["trades_count"] == 1
    bt_det_off = await bench_repo.get_backtest_run_details(run_id=bt_id, limit=None, offset=1, tx_opener=tx_opener)
    assert bt_det_off is not None and bt_det_off["trades_count"] == 0

    assert (await bench_repo.list_benchmark_runs())["total"] == 3
    assert (await bench_repo.get_benchmark_run_detail_rows(run_id=bm_id, tx_opener=tx_opener))["total_results"] == 4
    assert (await bench_repo.compare_benchmark_task(task_id="t1", tx_opener=tx_opener))["total_evaluations"] == 2
    assert (await bench_repo.compare_benchmark_task(task_id="decision_news_realtime", tx_opener=tx_opener))[
        "total_evaluations"
    ] == 1
    quad = await bench_repo.get_benchmark_quadrant(run_id=bm_id, tx_opener=tx_opener)
    assert len(quad["points"]) == 3
    assert len((await bench_repo.get_benchmark_leaderboard(run_id=bm_id, tx_opener=tx_opener))["leaderboard"]) == 3
    assert len((await bench_repo.get_benchmark_leaderboard(run_id=None, tx_opener=tx_opener))["leaderboard"]) == 3

    # CLI Store Repository
    cli_repo = SqlAlchemyServiceCliStoreRepository()
    assert await cli_repo.get_latest_benchmark_results(run_id=None) is not None
    assert len(await cli_repo.list_benchmark_runs()) == 3
    assert (await cli_repo.get_latest_benchmark_results(run_id=bm_id))["run_id"] == bm_id

    async with session_factory() as sess:
        empty_status = await cli_repo.get_daemon_status_raw(tx=sess)
        assert empty_status["current_equity"] is None
        empty_snap = await cli_repo.fetch_tui_db_snapshot_data(tx=sess)
        assert empty_snap["performance"]["total_trades"] == 0

    await cli_repo.inject_tui_steer(message="watch DXY", mode="follow_up")
    await cli_repo.inject_tui_steer(message="stay flat", mode="continuous")

    async with session_factory() as sess:
        sess.add_all(
            [
                TelegramConversation(telegram_user_id="cli_1", role="user", message="hello"),
                RiskState(date=now, starting_equity=10200.0, daily_pnl=200.0),
                Position(symbol="EURUSD", direction="buy", volume=0.1, entry_price=1.08, status="open", pnl=15.0),
                PaperTradeRecord(
                    symbol="EURUSD", direction="buy", entry_price=1.08, stop_loss=1.07, take_profit=1.10, status="open"
                ),
                PaperTradeRecord(
                    symbol="EURUSD",
                    direction="buy",
                    entry_price=1.08,
                    stop_loss=1.07,
                    take_profit=1.10,
                    status="closed",
                    closed_at=now - timedelta(hours=2),
                    pnl_pct=2.0,
                    exit_reason="tp_hit",
                ),
                PaperTradeRecord(
                    symbol="EURUSD",
                    direction="sell",
                    entry_price=1.09,
                    stop_loss=1.10,
                    take_profit=1.07,
                    status="closed",
                    closed_at=now - timedelta(hours=1),
                    pnl_pct=-1.0,
                    exit_reason="sl_hit",
                ),
                VIXData(date=now, close=15.5),
                TokenUsageLog(
                    provider="gemini",
                    model_name="flash",
                    task_name="t",
                    input_tokens=10,
                    output_tokens=5,
                    cached_tokens=2,
                    cost_estimate=0.01,
                ),
                AssetAnalysis(symbol="EURUSD", decision="buy", confidence=0.8, generated_at=now),
                EconomicCalendar(event_name="CPI", currency="USD", impact="high", event_time=now + timedelta(hours=2)),
            ]
        )
        await sess.commit()

    logs_all = await cli_repo.list_cli_activity_logs(lines=10)
    assert len(logs_all) >= 2
    assert len(await cli_repo.list_cli_activity_logs(after_id=0, category="analysis", severity="steer")) >= 2
    assert len(await cli_repo.list_tui_active_sessions_summary()) == 1

    async with session_factory() as sess:
        status_pop = await cli_repo.get_daemon_status_raw(tx=sess)
        assert status_pop["daily_pnl"] == 200.0
        snap_pop = await cli_repo.fetch_tui_db_snapshot_data(tx=sess)
        assert snap_pop["performance"]["consecutive_losses"] == 1
        assert snap_pop["performance"]["profit_factor"] == 2.0

        # Also test gross_loss == 0 & gross_profit > 0 and all consecutive losses without break
        await sess.execute(text("DELETE FROM paper_trade_records WHERE status = 'closed'"))
        sess.add(
            PaperTradeRecord(
                symbol="EURUSD",
                direction="buy",
                entry_price=1.08,
                stop_loss=1.07,
                take_profit=1.10,
                status="closed",
                closed_at=now,
                pnl_pct=3.0,
                exit_reason="tp_hit",
            )
        )
        await sess.commit()
        snap_win_only = await cli_repo.fetch_tui_db_snapshot_data(tx=sess)
        assert snap_win_only["performance"]["profit_factor"] == 3.0

        await sess.execute(text("DELETE FROM paper_trade_records WHERE status = 'closed'"))
        sess.add(
            PaperTradeRecord(
                symbol="EURUSD",
                direction="buy",
                entry_price=1.08,
                stop_loss=1.07,
                take_profit=1.10,
                status="closed",
                closed_at=now,
                pnl_pct=-1.0,
                exit_reason="sl_hit",
            )
        )
        await sess.execute(text("DROP TABLE economic_calendar"))
        await sess.commit()
        snap_no_cal = await cli_repo.fetch_tui_db_snapshot_data(tx=sess)
        assert snap_no_cal["calendar"] == []
        assert snap_no_cal["performance"]["consecutive_losses"] == 1

    # Benchmark empty run_id=None case
    async with session_factory() as sess:
        await sess.execute(text("DELETE FROM llm_benchmark_result"))
        await sess.execute(text("DELETE FROM llm_benchmark_run"))
        await sess.commit()
    assert (await cli_repo.get_latest_benchmark_results(run_id=None)) == {"run_id": None, "results": []}

    assert cli_repo.get_context_tracker_summary() is not None
    import monika.infrastructure.llm.context_tracker as ctx_tracker_mod

    monkeypatch.setattr(ctx_tracker_mod, "get_context_tracker", lambda: (_ for _ in ()).throw(RuntimeError("no ctx")))
    assert cli_repo.get_context_tracker_summary() is None
    assert cli_repo.get_auth_provider() is not None
    cli_bkp = await cli_repo.create_db_backup(
        {
            "database": {
                "url": sqlite_env["db_url"],
                "backup": {"enabled": True, "backup_dir": str(tmp_path / "cli_bkp")},
            }
        },
        force=True,
    )
    assert "error" not in cli_bkp


@pytest.mark.asyncio
async def test_service_dashboard_intel_query_and_trading_repositories(
    sqlite_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    session_factory = sqlite_env["session_factory"]
    tx_opener = sqlite_env["tx_opener"]
    now = datetime.now(UTC)
    t1 = now - timedelta(hours=4)

    intel_repo = SqlAlchemyServiceDashboardIntelRepository()
    query_repo = SqlAlchemyServiceDashboardQueryRepository()
    trading_repo = SqlAlchemyServiceDashboardTradingRepository()

    assert (
        await intel_repo.fetch_decision_dossier_bundle(analysis_id="999999", ticket=None, tx_opener=tx_opener) is None
    )
    assert (
        await intel_repo.fetch_decision_dossier_bundle(analysis_id="999999", ticket=888888, tx_opener=tx_opener) is None
    )
    assert await query_repo.get_latest_brief(tx_opener=tx_opener) is None
    empty_diag = await query_repo.fetch_health_diagnostics_bundle(tx_opener=tx_opener)
    assert empty_diag["db_ok"] is True and empty_diag["api_cost"] == 0.0
    assert await query_repo.probe_engine_health() is True

    from monika.infrastructure.database.repositories.service_dashboard_query_repository import _parse_iso_datetime

    assert _parse_iso_datetime(datetime(2026, 1, 1, 12, 0)).tzinfo == UTC
    assert _parse_iso_datetime(now).tzinfo is not None
    assert _parse_iso_datetime("bad-iso") is None
    assert _parse_iso_datetime(12345) is None

    async with session_factory() as sess:
        b1 = FundamentalBrief(
            generated_at=t1,
            valid_until=now + timedelta(hours=6),
            content_markdown="md",
            structured_json='{"a":1}',
            confidence=0.8,
            risk_sentiment="risk_on",
        )
        b2 = FundamentalBrief(
            generated_at=now,
            valid_until=now + timedelta(hours=6),
            content_markdown="md2",
            structured_json="{bad",
            confidence=0.5,
            risk_sentiment="neutral",
        )
        b3 = FundamentalBrief(
            generated_at=t1 - timedelta(hours=1),
            valid_until=now,
            content_markdown="md3",
            structured_json=None,
            confidence=0.5,
            risk_sentiment="neutral",
        )
        sess.add_all([b1, b2, b3])
        await sess.flush()

        a1 = AssetAnalysis(
            symbol="EURUSD",
            decision="buy",
            confidence=0.85,
            generated_at=t1,
            brief_id=b1.id,
            reevaluation_trigger='{"detail":"break"}',
            specialist_biases_json='{"m":"bull"}',
            debate_bull_thesis='{"t":"up"}',
            debate_bear_dissent='{"d":"down"}',
            debate_verdict="confirmed",
            confluence_score=80,
            priced_in_score=20,
            stop_loss=1.07,
            take_profit=1.10,
        )
        a2 = AssetAnalysis(
            symbol="GBPUSD",
            decision="sell",
            confidence=85.0,
            generated_at=now,
            brief_id=None,
            reevaluation_trigger="plain_text",
            specialist_biases_json="{bad",
            debate_bull_thesis=None,
            debate_bear_dissent="{bad",
            confluence_score=70,
            priced_in_score=30,
        )
        a3 = AssetAnalysis(
            symbol="USDJPY",
            decision="buy",
            confidence=0.0,
            generated_at=t1 + timedelta(minutes=10),
            brief_id=b2.id,
            reevaluation_trigger=None,
            specialist_biases_json=None,
        )
        sess.add_all([a1, a2, a3])
        await sess.flush()

        pos1 = Position(
            symbol="EURUSD",
            direction="buy",
            volume=0.1,
            entry_price=1.08,
            mt5_ticket=5001,
            analysis_id=a1.id,
            status="open",
        )
        pos2 = Position(
            symbol="GBPUSD",
            direction="sell",
            volume=0.2,
            entry_price=1.25,
            mt5_ticket=5002,
            analysis_id=None,
            status="open",
        )
        trig1 = TradeTrigger(
            asset_analysis_id=a1.id, trigger_type="price_level", condition_json='{"p": 1.08}', status="pending"
        )
        sig1 = MT5Signal(asset_analysis_id=a1.id, symbol="EURUSD", action="buy", status="executed", mt5_ticket=5001)
        sig2 = MT5Signal(asset_analysis_id=a2.id, symbol="GBPUSD", action="sell", status="pending")
        sig3 = MT5Signal(asset_analysis_id=a3.id, symbol="USDJPY", action="buy", status="pending")
        pt1 = PaperTradeRecord(
            symbol="EURUSD",
            direction="buy",
            entry_price=1.08,
            stop_loss=1.07,
            take_profit=1.10,
            exit_price=1.095,
            status="closed",
            closed_at=now,
            exit_reason="tp_hit",
            pnl_pct=1.5,
            holding_hours=3.0,
            analysis_id=a1.id,
        )
        to1 = TradeOutcome(symbol="EURUSD", direction="buy", closed_at=now)
        sess.add_all(
            [
                pos1,
                pos2,
                trig1,
                sig1,
                sig2,
                sig3,
                pt1,
                to1,
                EconomicCalendar(event_name="CPI", currency="USD", impact="high", event_time=now),
                COTReport(
                    report_date=now,
                    market_code="EUR",
                    dealer_long=1,
                    dealer_short=1,
                    asset_mgr_long=5,
                    asset_mgr_short=2,
                    leveraged_long=3,
                    leveraged_short=1,
                ),
                NewsItem(
                    source="rss",
                    title="EUR rally",
                    summary="up",
                    url="https://x.test/n",
                    currency_tags="EURUSD",
                    impact="high",
                    sentiment="bullish",
                    fetched_at=now,
                ),
                FedWatchProbability(meeting_date="Dec", probabilities_json='{"hold":90}', fetched_at=now),
                CentralBankRateExpectation(bank="FED", meeting_date="Dec", fetched_at=now),
                TreasuryYield(tenor="10Y", yield_percent=4.1, date=now),
                BondYieldData(country_tenor="DE_10Y", yield_percent=2.2, date=now),
                SystemConfig(key="api_costs", value='{"total_usd_ytd": 1.25}'),
                SystemConfig(key="pref_a", value="va"),
                SystemConfig(key="skill_attribution_s1", value='{"status":"active"}'),
                SystemConfig(key="skill_attribution_bad", value="{bad"),
                SystemConfig(key="cds_threshold_calibration", value="0.7"),
                SystemConfig(key="score_inflation_report", value="{}"),
                RiskState(
                    date=now, starting_equity=10000.0, daily_pnl=50.0, current_drawdown=0.5, trading_paused=False
                ),
                VIXData(date=now, close=14.8),
                ActivityLog(category="scraping", description="scraped", actor="cron", timestamp=now),
                ActivityLog(category="analysis", description="analyzed", actor="agent", timestamp=now),
                DecisionReflection(
                    symbol="EURUSD",
                    decision="buy",
                    confidence=0.8,
                    was_profitable=True,
                    is_paper_whatif=False,
                    reflection_text="good lesson",
                    specific_lesson="hold",
                    rationale_summary="trend",
                    next_trade_adjustment="none",
                ),
                DecisionReflection(
                    symbol="GBPUSD",
                    decision="sell",
                    confidence=0.7,
                    was_profitable=False,
                    is_paper_whatif=True,
                    reflection_text="bad lesson",
                ),
                CandidateLesson(symbol="EURUSD", lesson_text="avoid news spike", status="active"),
                PlaybookRuleAttribution(
                    rule_hash="h1", symbol="EURUSD", rule_text="r1", status="golden", times_triggered=3
                ),
                TokenUsageLog(
                    provider="gemini",
                    model_name="flash",
                    task_name="t",
                    cycle_id="c1",
                    input_tokens=10,
                    output_tokens=5,
                    cached_tokens=2,
                    cache_creation_tokens=1,
                    timestamp=now,
                ),
            ]
        )
        await sess.commit()
        a1_id, pos1_id, trig1_id = a1.id, pos1.id, trig1.id

    assert len(await intel_repo.list_analyses(symbol="EURUSD", tx_opener=tx_opener)) == 1
    assert len(await intel_repo.list_analyses(symbol=None)) == 3
    assert (
        await intel_repo.fetch_decision_dossier_bundle(analysis_id=str(a1_id), ticket=5001, tx_opener=tx_opener)
        is not None
    )
    assert (
        await intel_repo.fetch_decision_dossier_bundle(analysis_id="GBPUSD", ticket=None, tx_opener=tx_opener)
        is not None
    )
    assert (
        await intel_repo.fetch_decision_dossier_bundle(analysis_id="999999", ticket=5001, tx_opener=tx_opener)
        is not None
    )
    assert (
        await intel_repo.fetch_decision_dossier_bundle(analysis_id="999999", ticket=5002, tx_opener=tx_opener)
        is not None
    )
    assert len(await intel_repo.get_decision_distribution_rows(since=t1 - timedelta(hours=1), tx_opener=tx_opener)) == 3
    assert len(await intel_repo.list_debate_outcomes(tx_opener=tx_opener)) == 3
    sigs = await intel_repo.list_broker_signals(tx_opener=tx_opener)
    assert len(sigs) == 3 and sigs[0]["decision"] in ("buy", "sell")
    assert len(await intel_repo.list_trade_triggers(tx_opener=tx_opener)) == 1
    assert (
        len(
            await intel_repo.list_calendar_events(
                start_time=t1, end_time=now + timedelta(hours=1), currency="USD", impact="high", tx_opener=tx_opener
            )
        )
        == 1
    )
    assert (
        len(
            await intel_repo.list_calendar_events(start_time=t1, end_time=now + timedelta(hours=1), tx_opener=tx_opener)
        )
        == 1
    )
    assert len(await intel_repo.list_cot_reports(market_code="EUR", tx_opener=tx_opener)) == 1
    assert len(await intel_repo.list_cot_reports(tx_opener=tx_opener)) == 1
    assert (
        len(
            await intel_repo.list_classified_news(
                since=t1, symbol="EURUSD", sentiment="bull", impact="high", tx_opener=tx_opener
            )
        )
        == 1
    )
    assert len(await intel_repo.list_classified_news(since=t1, tx_opener=tx_opener)) == 1
    assert len(await intel_repo.list_recent_sentiment_news(since=t1, tx_opener=tx_opener)) == 1
    assert len(await intel_repo.list_tearsheet_trade_models(tx_opener=tx_opener)) == 1
    fw, cb = await intel_repo.fetch_fedwatch_and_cb_rows(tx_opener=tx_opener)
    assert len(fw) == 1 and len(cb) == 1
    ty, gb = await intel_repo.fetch_yields_and_bonds_rows(tx_opener=tx_opener)
    assert len(ty) == 1 and len(gb) == 1
    assert await intel_repo.get_config_value_by_key("pref_a", tx_opener=tx_opener) == "va"
    assert await intel_repo.get_config_map_by_keys(["pref_a"], tx_opener=tx_opener) == {"pref_a": "va"}
    assert await intel_repo.get_config_map_by_prefix("pref_", tx_opener=tx_opener) == {"pref_a": "va"}
    await intel_repo.mark_skill_attribution_deprecated("s1", "obsolete", tx_opener=tx_opener)
    await intel_repo.mark_skill_attribution_deprecated("bad", "obsolete", tx_opener=tx_opener)
    await intel_repo.mark_skill_attribution_deprecated("missing", "obsolete", tx_opener=tx_opener)

    # Tearsheet fallback to TradeOutcome when no closed PaperTradeRecord
    async with session_factory() as sess:
        await sess.execute(text("DELETE FROM paper_trade_records"))
        await sess.commit()
    assert len(await intel_repo.list_tearsheet_trade_models(tx_opener=tx_opener)) == 1

    # Dashboard Query Repo
    await query_repo.record_activity(
        category="system", description="ping", actor="dash", related_id=1, tx_opener=tx_opener
    )
    diag = await query_repo.fetch_health_diagnostics_bundle(tx_opener=tx_opener)
    assert diag["db_ok"] is True and diag["api_cost"] == 1.25
    quota_res = await query_repo.get_llm_quota_usage(tx_opener=tx_opener)
    assert "gemini:flash" in quota_res["slots"]
    assert len(await query_repo.list_vix_history(tx_opener=tx_opener)) == 1
    assert (await query_repo.get_latest_brief())["id"] == b2.id
    assert (await query_repo.get_overview_db_snapshot(tx_opener=tx_opener))["pos_count"] == 2
    # Exercise circuit_breaker_paused DB snapshot states
    import json as _json

    for cb_raw, exp_cb in [
        ("bad-json", True),
        (_json.dumps({"components": []}), True),
        (_json.dumps({"components": {"EA": "unbounded"}}), True),
        (_json.dumps({"components": {"EA": {"expires_at": (t1 - timedelta(days=3650)).isoformat()}}}), False),
        (
            _json.dumps({"components": {"EA": {"expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat()}}}),
            True,
        ),
    ]:
        async with session_factory() as s_cb:
            await SystemConfig.upsert(s_cb, key="circuit_breaker_paused", value=cb_raw)
            await s_cb.commit()
        assert (await query_repo.get_overview_db_snapshot(tx_opener=tx_opener))["cb_paused_cfg"] is exp_cb
    async with session_factory() as s_cb:
        await SystemConfig.upsert(s_cb, key="circuit_breaker_paused", value="{}")
        await s_cb.commit()
    assert len(await query_repo.list_recent_activity(tx_opener=tx_opener)) >= 1
    assert (await query_repo.fetch_analysis_quality_raw(since=t1 - timedelta(minutes=1), tx_opener=tx_opener))[
        "analyses"
    ]
    assert (await query_repo.fetch_ssvp_health_configs(tx_opener=tx_opener))[0] == "0.7"
    assert (
        len(
            await query_repo.list_memory_reflections(
                symbol="EURUSD", profitable_only=True, whatif_only=False, search="good", tx_opener=tx_opener
            )
        )
        == 1
    )
    assert (
        len(
            await query_repo.list_memory_reflections(
                profitable_only=False, whatif_only=True, search="  ", tx_opener=tx_opener
            )
        )
        == 1
    )
    assert (
        len(await query_repo.list_memory_reflections(profitable_only=None, whatif_only=None, tx_opener=tx_opener)) == 2
    )
    assert len(await query_repo.list_memory_lessons(symbol="EURUSD", status="active", tx_opener=tx_opener)) == 1
    assert len(await query_repo.list_memory_lessons(tx_opener=tx_opener)) == 1
    assert len(await query_repo.list_memory_playbooks(tx_opener=tx_opener)) == 1
    assert isinstance(query_repo.get_context_tracker_summary(), dict)
    assert len(await query_repo.list_playbook_tree_rows(tx_opener=tx_opener)) == 1
    assert len(await query_repo.list_prompt_cache_token_rows(tx_opener=tx_opener)) == 1

    # Also exercise dead-letter count exception fallback and malformed MAX(timestamp)/non-str values in raw SQLite
    from monika.infrastructure.database.repositories.delivery_ledger_repo import SqlAlchemyDeliveryLedgerRepository

    monkeypatch.setattr(
        SqlAlchemyDeliveryLedgerRepository,
        "count_dead_letters",
        lambda self: (_ for _ in ()).throw(RuntimeError("dl err")),
    )
    async with session_factory() as sess:
        await sess.execute(text("DELETE FROM fundamental_briefs WHERE structured_json IS NOT NULL"))
        await sess.execute(text("UPDATE vix_data SET date = 'not-a-date'"))
        await sess.execute(
            text(
                "INSERT INTO cot_report (report_date, market_code, dealer_long, dealer_short, asset_mgr_long, asset_mgr_short, leveraged_long, leveraged_short, fetched_at) VALUES (9999999999, 'ZZZ', 1, 1, 1, 1, 1, 1, '2026-11-24')"
            )
        )
        await sess.commit()
    assert (await query_repo.get_latest_brief(tx_opener=tx_opener))["structured"] is None
    diag_dl = await query_repo.fetch_health_diagnostics_bundle(tx_opener=tx_opener)
    assert diag_dl["dead_letter_count"] == 0

    async with session_factory() as sess:
        sess.add(
            PaperTradeRecord(
                symbol="EURUSD",
                direction="buy",
                entry_price=1.08,
                stop_loss=1.07,
                take_profit=1.10,
                exit_price=1.09,
                status="closed",
                closed_at=now,
                exit_reason="tp_hit",
                pnl_pct=1.0,
                holding_hours=2.0,
                analysis_id=a1_id,
            )
        )
        await sess.commit()
        assert len(await query_repo.list_edge_metrics_records(since=t1, tx=sess)) == 1
        assert (
            len(
                (
                    await query_repo.search_memory_db_records(
                        term="%lesson%", symbol="EURUSD", include_reflections=True, tx=sess
                    )
                )[0]
            )
            == 1
        )
        assert (
            len(
                (
                    await query_repo.search_memory_db_records(
                        term="%lesson%", symbol=None, include_reflections=True, tx=sess
                    )
                )[0]
            )
            == 2
        )
        assert (
            len(
                (
                    await query_repo.search_memory_db_records(
                        term="%news%", symbol=None, include_reflections=False, tx=sess
                    )
                )[1]
            )
            == 1
        )
        assert len(await query_repo.list_closed_paper_trade_models(symbol="EURUSD", tx=sess)) == 1
        assert len(await query_repo.list_closed_paper_trade_models(symbol=None, tx=sess)) == 1

    # Exercise fallback/error branches in probe_engine_health & fetch_health_diagnostics_bundle via broken engine
    class _BrokenEngine:
        def connect(self) -> Any:
            raise RuntimeError("engine offline")

    monkeypatch.setattr(db_mod, "get_engine", lambda: _BrokenEngine())
    assert await query_repo.probe_engine_health() is False
    bad_diag = await query_repo.fetch_health_diagnostics_bundle(
        tx_opener=lambda: (_ for _ in ()).throw(RuntimeError("no session"))
    )
    assert bad_diag["db_ok"] is False

    # Dashboard Trading Repo
    assert len(await trading_repo.list_recent_positions()) == 2
    assert (await trading_repo.fetch_risk_overview_records(today_start=t1, tx_opener=tx_opener))["risk"] is not None
    await trading_repo.record_tactical_directive(
        title="Dir1",
        summary="Sum1",
        target_cycle="next_cycle_only",
        affected_symbols="EURUSD",
        created_at=now,
        activity_category="trading",
        activity_description="recorded",
        tx_opener=tx_opener,
    )
    await trading_repo.record_tactical_directive(
        title="Dir2",
        summary="Sum2",
        target_cycle="next_cycle_only",
        affected_symbols="ALL",
        created_at=now,
        activity_category=None,
        activity_description=None,
        tx_opener=tx_opener,
    )
    async with session_factory() as sess:
        assert await trading_repo.get_position_by_id(pos1_id, tx=sess) is not None
        assert await trading_repo.get_position_by_ticket(5001, tx=sess) is not None
        assert len(await trading_repo.list_open_positions(symbol="EURUSD", tx=sess)) == 1
        trig = await trading_repo.get_trade_trigger_by_id(trig1_id, tx=sess)
        assert trig is not None
        assert await trading_repo.get_asset_analysis_by_id(a1_id, tx=sess) is not None
        await trading_repo.finalize_trigger_approval(
            trigger=trig, new_status="fired", fired_at=now, trade_id=trig1_id, tx=sess
        )


@pytest.mark.asyncio
async def test_service_market_telegram_and_trading_store_repositories(
    sqlite_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    session_factory = sqlite_env["session_factory"]
    tx_opener = sqlite_env["tx_opener"]
    tmp_path: Path = sqlite_env["tmp_path"]
    now = datetime.now(UTC)
    t1 = now - timedelta(hours=2)

    mkt_repo = SqlAlchemyServiceMarketStoreRepository()
    tg_repo = SqlAlchemyServiceTelegramQueryRepository()
    trd_repo = SqlAlchemyServiceTradingStoreRepository()

    # Empty defaults
    assert await mkt_repo.list_ohlcv_bars("EURUSD", "H1", tx=None) == []
    assert await mkt_repo.list_upcoming_calendar_events(as_of=now, tx=None) == []
    assert await mkt_repo.get_latest_order_flow_json("EURUSD", tx=None) is None
    assert await mkt_repo.probe_db_connectivity(tx=object()) is False
    assert await mkt_repo.probe_db_connectivity(tx=None) is True

    async with session_factory() as sess:
        assert await mkt_repo.probe_db_connectivity(tx=sess) is True
        a1 = AssetAnalysis(
            symbol="EURUSD",
            decision="buy",
            confidence=0.8,
            generated_at=t1,
            entry_zone='{"price": 1.08}',
            stop_loss=1.07,
            take_profit=1.10,
            price_at_analysis=1.081,
        )
        a2 = AssetAnalysis(
            symbol="GBPUSD",
            decision="wait",
            confidence=0.5,
            generated_at=now,
            entry_zone="bad_json",
            price_at_analysis=1.25,
        )
        a3_ez = AssetAnalysis(
            symbol="CADJPY", decision="buy", confidence=0.7, generated_at=now, entry_zone='{"price": 0}'
        )
        a4_no_ez = AssetAnalysis(
            symbol="AUDUSD", decision="buy", confidence=0.7, generated_at=now, entry_zone=None, price_at_analysis=0.65
        )
        a5_bad_shape = AssetAnalysis(
            symbol="NZDJPY",
            decision="buy",
            confidence=0.7,
            generated_at=now,
            entry_zone='{"note":"np"}',
            price_at_analysis=90.0,
        )
        sess.add_all([a1, a2, a3_ez, a4_no_ez, a5_bad_shape])
        await sess.flush()

        pos1 = Position(
            symbol="EURUSD",
            direction="buy",
            volume=0.1,
            entry_price=1.08,
            sl=1.085,
            tp=1.10,
            mt5_ticket=8001,
            analysis_id=a1.id,
            status="open",
            opened_at=t1,
            pnl=20.0,
        )
        pos2 = Position(
            symbol="EURUSD",
            direction="sell",
            volume=0.1,
            entry_price=1.09,
            sl=1.085,
            mt5_ticket=None,
            status="open",
            is_paper=True,
            opened_at=now,
        )
        pos3 = Position(
            symbol="XAUUSD",
            direction="buy",
            volume=0.2,
            entry_price=2600.0,
            sl=None,
            mt5_ticket=8003,
            status="closed",
            opened_at=t1,
            closed_at=now,
            pnl=100.0,
        )
        pos_sell_miss = Position(
            symbol="GBPUSD",
            direction="sell",
            volume=0.1,
            entry_price=1.25,
            sl=1.26,
            mt5_ticket=8004,
            status="open",
            opened_at=now,
        )
        pos_buy_miss = Position(
            symbol="USDJPY",
            direction="buy",
            volume=0.1,
            entry_price=150.0,
            sl=149.0,
            mt5_ticket=8005,
            status="open",
            opened_at=now,
        )
        sess.add_all([pos1, pos2, pos3, pos_sell_miss, pos_buy_miss])
        await sess.flush()

        pt_dup = PaperTradeRecord(
            id=pos2.id,
            symbol="EURUSD",
            direction="buy",
            entry_price=1.08,
            stop_loss=1.07,
            take_profit=1.10,
            status="open",
            requested_lot=0.1,
            pnl_pct=1.0,
            opened_at=now - timedelta(minutes=5),
        )
        pt_open = PaperTradeRecord(
            id=9901,
            symbol="EURUSD",
            direction="buy",
            entry_price=1.08,
            stop_loss=1.07,
            take_profit=1.10,
            status="open",
            requested_lot=0.1,
            pnl_pct=1.0,
            opened_at=now,
            analysis_id=a1.id,
        )
        sess.add_all(
            [
                pt_dup,
                pt_open,
                ActivityLog(category="system", description="seeded", actor="test", timestamp=now),
                Order(
                    symbol="EURUSD",
                    order_type="MARKET",
                    direction="BUY",
                    requested_price=1.08,
                    requested_volume=0.1,
                    status=OrderStatus.SUBMITTED,
                    is_paper=True,
                ),
                OrderLog(action="place", symbol="EURUSD", requested_by="agent", result="ok", timestamp=now),
                PriceOHLCV(
                    symbol="EURUSD",
                    timeframe="H4",
                    timestamp=now,
                    open=1.08,
                    high=1.09,
                    low=1.07,
                    close=1.085,
                    volume=10,
                ),
                EconomicCalendar(event_name="CPI", currency="USD", impact="high", event_time=now + timedelta(hours=3)),
                TechnicalIndicator(
                    symbol="EURUSD",
                    timeframe="H4",
                    timestamp=now,
                    indicator_name="ORDER_FLOW_SNAPSHOT",
                    value_json='{"delta": 5}',
                ),
                TechnicalIndicator(
                    symbol="EURUSD", timeframe="H4", timestamp=t1, indicator_name="RSI_14", value_json="{bad"
                ),
                TechnicalIndicator(
                    symbol="EURUSD",
                    timeframe="H4",
                    timestamp=t1 - timedelta(minutes=1),
                    indicator_name="RSI_14",
                    value_json="55",
                ),
                OrderBlock(
                    symbol="EURUSD", timeframe="H4", direction="bullish", price_high=1.08, price_low=1.07, formed_at=now
                ),
                StructureBreak(
                    symbol="EURUSD", timeframe="H4", type="BOS", direction="bullish", price=1.09, formed_at=now
                ),
                FVGZone(
                    symbol="EURUSD", timeframe="H4", gap_high=1.085, gap_low=1.081, direction="bullish", formed_at=now
                ),
                LiquidityZone(
                    symbol="EURUSD", timeframe="H4", zone_high=1.095, zone_low=1.092, type="above_swing_high"
                ),
                RiskState(date=now, starting_equity=10000.0, daily_pnl=100.0),
                SystemConfig(key="account_balance", value="10000"),
                SystemConfig(
                    key="fear_greed_latest", value='{"current_value": 65, "classification": "Greed", "wow_change": 5}'
                ),
                TimesFMForecast(
                    symbol="EURUSD",
                    timeframe="H4",
                    generated_at=now,
                    horizon_steps=12,
                    quantiles_json='{"q50":[1.09]}',
                    expected_range=0.01,
                    quantile_skew=0.1,
                    volatility_expansion_ratio=1.1,
                    is_fallback=False,
                ),
                DecisionReflection(
                    symbol="EURUSD", decision="buy", confidence=0.8, reflection_text="momentum", specific_lesson="hold"
                ),
                PlaybookRuleAttribution(rule_hash="p1", symbol="EURUSD", rule_text="rule1", times_triggered=4),
                UserMarketIntel(
                    telegram_user_id="tg",
                    intel_type="tactical_directive",
                    title="T",
                    summary="S",
                    is_active=True,
                    expires_at=now + timedelta(hours=2),
                ),
                UserMarketIntel(
                    telegram_user_id="tg", intel_type="tactical_directive", title="T2", summary="S2", is_active=False
                ),
                TelegramConversation(telegram_user_id="u_chat", role="user", message="hello"),
                TelegramConversation(telegram_user_id="u_chat", role="assistant", message="world"),
                FedWatchProbability(meeting_date="Dec", probabilities_json='{"hold":80}', fetched_at=now),
                FedWatchProbability(meeting_date="Jan", probabilities_json="{bad", fetched_at=t1),
                CentralBankRateExpectation(
                    bank="FED", meeting_date="Dec", current_rate=5.25, prob_cut=20.0, fetched_at=now
                ),
                TreasuryYield(tenor="2Y", yield_percent=4.5, date=now),
                TreasuryYield(tenor="10Y", yield_percent=4.2, date=now),
                TreasuryYield(tenor="10Y", yield_percent=4.1, date=t1),
                BondYieldData(country_tenor="DE_10Y", yield_percent=2.3, date=now),
                COTReport(
                    report_date=now,
                    market_code="EUR",
                    dealer_long=1,
                    dealer_short=1,
                    asset_mgr_long=4,
                    asset_mgr_short=2,
                    leveraged_long=3,
                    leveraged_short=1,
                ),
                VIXData(date=now, close=18.2),
                FundamentalBrief(generated_at=now, risk_sentiment="risk_off"),
                TokenUsageLog(provider="gemini", model_name="flash", task_name="t", total_tokens=100, timestamp=now),
                CyclePerformance(cycle_at=now, api_cost_usd=0.05),
            ]
        )
        await sess.commit()
        pt_id, pos1_id, a1_id = pt_open.id, pos1.id, a1.id

        # Market store methods
        assert len(await mkt_repo.get_open_positions(symbol="EURUSD", tx=sess)) == 2
        assert len(await mkt_repo.get_closed_positions(tx=sess)) == 1
        assert isinstance(await mkt_repo.get_portfolio_metrics(tx=sess), dict)
        assert len(await mkt_repo.get_active_orders(tx=sess)) == 1
        assert len(await mkt_repo.get_recent_order_logs(tx=sess)) == 1
        assert len(await mkt_repo.list_ohlcv_bars("EURUSD", "H4", as_of=now + timedelta(minutes=1), tx=sess)) == 1
        assert len(await mkt_repo.list_ohlcv_bars("EURUSD", "H4", as_of=None, tx=sess)) == 1
        assert (
            len(
                await mkt_repo.list_upcoming_calendar_events(
                    as_of=now, currencies=["USD"], impact_levels=["high"], tx=sess
                )
            )
            == 1
        )
        assert (
            len(await mkt_repo.list_upcoming_calendar_events(as_of=now, currencies=None, impact_levels=None, tx=sess))
            == 1
        )
        assert (
            await mkt_repo.get_latest_order_flow_json("EURUSD", as_of=now + timedelta(minutes=1), tx=sess) is not None
        )
        assert await mkt_repo.get_latest_order_flow_json("EURUSD", as_of=None, tx=sess) is not None

        class _DomClient:
            async def market_book_add(self, symbol: str) -> bool:
                return symbol == "EURUSD"

            async def market_book_get(self, symbol: str) -> list[dict[str, float]]:
                return [{"price": 1.08, "volume": 5.0}]

        assert len(await mkt_repo.fetch_dom_books_for_client("EURUSD", broker_client=_DomClient())) == 1
        assert await mkt_repo.fetch_dom_books_for_client("NONE", broker_client=_DomClient()) == []

        ind_map, has_ind = await mkt_repo.get_technical_indicators_snapshot_rows("EURUSD", "H4", tx_opener=tx_opener)
        assert has_ind and "ORDER_FLOW_SNAPSHOT" in ind_map
        snap = await mkt_repo.get_market_structure_snapshot("EURUSD", "H4", include_liquidity=True, tx=sess)
        assert snap["timesfm_cone"] is not None and len(snap["liquidity_zones"]) == 1
        assert (await mkt_repo.get_market_structure_snapshot("NONE", "H4", include_liquidity=False))[
            "timesfm_cone"
        ] is None

        import monika.infrastructure.ml.timesfm_engine as mkt_tfm_mod

        with monkeypatch.context() as mp:
            mp.setattr(
                mkt_tfm_mod.TimesFMEngine,
                "get_latest_forecast",
                lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("tfm err")),
            )
            assert (await mkt_repo.get_market_structure_snapshot("EURUSD", "H4", include_liquidity=False, tx=sess))[
                "timesfm_cone"
            ] is None

        await mkt_repo.save_chart_workspace_preference("EURUSD", {"timeframe": "H4"}, tx=sess)
        assert (await mkt_repo.resolve_chart_workspace_config("EURUSD", tx=sess))["timeframe"] == "H4"
        assert "EURUSD" in (await mkt_repo.get_chart_workspace_bundle(tx=sess))["symbols"]
        ws_bundle = await mkt_repo.load_chart_workspace_db_bundle("EURUSD", timeframe=None, need_candles=True, tx=sess)
        assert len(ws_bundle["candles"]) == 1 and ws_bundle["latest_ai_proposal"] is not None
        ws_gbp = await mkt_repo.load_chart_workspace_db_bundle("GBPUSD", timeframe="H1", need_candles=False, tx=sess)
        assert ws_gbp["latest_ai_proposal"]["entry_price"] == 1.25
        ws_cad = await mkt_repo.load_chart_workspace_db_bundle("CADJPY", timeframe="H1", need_candles=False, tx=sess)
        assert ws_cad["latest_ai_proposal"]["entry_price"] == 0.0
        ws_aud = await mkt_repo.load_chart_workspace_db_bundle("AUDUSD", timeframe="H1", need_candles=False, tx=sess)
        assert ws_aud["latest_ai_proposal"]["entry_price"] == 0.65
        ws_nzd = await mkt_repo.load_chart_workspace_db_bundle("NZDJPY", timeframe="H1", need_candles=False, tx=sess)
        assert ws_nzd["latest_ai_proposal"]["entry_price"] == 90.0
        ws_none = await mkt_repo.load_chart_workspace_db_bundle("USDJPY", timeframe="H1", need_candles=False, tx=sess)
        assert ws_none["latest_ai_proposal"] is None
        await mkt_repo.delete_chart_workspace_preference("EURUSD", tx=sess)

        # Cover ref_equity fallback from RiskState.starting_equity and non-positive balance/equity branches
        await sess.execute(text("UPDATE system_config SET value = '-5' WHERE key = 'account_balance'"))
        await sess.commit()
        ws_eur_neg = await mkt_repo.load_chart_workspace_db_bundle(
            "EURUSD", timeframe="H4", need_candles=False, tx=sess
        )
        assert len(ws_eur_neg["active_positions"]) >= 2

        await sess.execute(text("UPDATE system_config SET value = 'bad_num' WHERE key = 'account_balance'"))
        await sess.commit()
        ws_eur2 = await mkt_repo.load_chart_workspace_db_bundle("EURUSD", timeframe="H4", need_candles=False, tx=sess)
        assert len(ws_eur2["active_positions"]) >= 2

        await sess.execute(text("DELETE FROM system_config WHERE key = 'account_balance'"))
        await sess.execute(text("UPDATE risk_state SET starting_equity = -10.0"))
        await sess.commit()
        ws_eur_none = await mkt_repo.load_chart_workspace_db_bundle(
            "EURUSD", timeframe="H4", need_candles=False, tx=sess
        )
        assert len(ws_eur_none["active_positions"]) >= 2

        await sess.execute(text("UPDATE asset_analysis SET decision = 'hold' WHERE symbol = 'EURUSD'"))
        await sess.commit()
        ws_fallback_aa = await mkt_repo.load_chart_workspace_db_bundle(
            "EURUSD", timeframe="H4", need_candles=False, tx=sess
        )
        assert ws_fallback_aa["latest_ai_proposal"] is not None

        # Telegram Query Repository
        snap_tg = await tg_repo.get_status_db_snapshot(tx=sess, today=t1)
        assert snap_tg["pos_count"] == 4
        assert await tg_repo.get_today_risk_state(tx=sess, today=t1) is not None

        # Trading Store Repository (tx-based methods)
        assert trd_repo.resolve_position_store(sess) is not None
        assert trd_repo.resolve_activity_store(sess) is not None
        assert trd_repo.resolve_config_store(sess) is not None
        assert await trd_repo.get_latest_analysis_for_symbol("EURUSD", tx=None) is None
        assert await trd_repo.get_latest_analysis_for_symbol("EURUSD", tx=sess) is not None

        class _ErrExecSession:
            async def execute(self, *a: Any, **kw: Any) -> Any:
                raise RuntimeError("bad exec")

        assert await trd_repo.get_latest_analysis_for_symbol("EURUSD", tx=_ErrExecSession()) is None
        assert await trd_repo.get_latest_analysis_for_symbol("EURUSD", tx=object()) is None
        trd_repo.record_breakeven_order_logs(tx=object(), entries=[], actor="test")
        trd_repo.record_breakeven_order_logs(
            tx=sess, entries=[{"symbol": "EURUSD", "ticket": 8001, "sl": 1.08, "tp": 1.10}], actor="test"
        )
        await trd_repo.clear_budget_pause(tx=sess)
        va = await trd_repo.create_voice_analysis_record(
            symbol="EURUSD",
            direction="buy",
            sl=1.07,
            tp=1.10,
            entry_zone_json='{"price":1.08}',
            transcript="buy eur",
            tx=sess,
        )
        assert va is not None
        vix_val, sent = await trd_repo.get_vix_and_brief_snapshot(tx=sess)
        assert vix_val == 18.2 and sent == "risk_off"
        await sess.commit()

    # Telegram non-tx methods (using sqlite_env wired get_session)
    assert len(await tg_repo.list_open_positions()) == 4
    assert await tg_repo.get_latest_brief() is not None
    assert await tg_repo.get_latest_analysis("EURUSD") is not None
    assert len(await tg_repo.list_recent_activity()) >= 1
    assert await tg_repo.get_latest_analysis_time() is not None
    trailing = await tg_repo.list_open_trailing_positions()
    assert len(trailing) == 4 and any(t["be_triggered"] for t in trailing)
    fw_data = await tg_repo.get_fedwatch_data()
    assert len(fw_data["fedwatch"]) == 2 and len(fw_data["central_banks"]) == 1
    y_data = await tg_repo.get_yields_data()
    assert y_data["is_inverted"] is True
    assert (await tg_repo.get_fear_greed_data())["current_value"] == 65
    assert len(await tg_repo.list_cot_data("eur")) == 1
    assert len(await tg_repo.list_cot_data(None)) == 1
    assert len(await tg_repo.list_vix_recent()) == 1
    weekly = await tg_repo.get_weekly_report_db_bundle(week_ago=t1 - timedelta(days=1))
    assert weekly["cycles"] == 1
    weekly_empty = await tg_repo.get_weekly_report_db_bundle(week_ago=now + timedelta(days=1))
    assert weekly_empty["cycles"] == 0 and weekly_empty["avg_cost_q"] is None

    async with session_factory() as sess:
        await sess.execute(text("DELETE FROM treasury_yields WHERE tenor = '2Y'"))
        await sess.execute(text("DELETE FROM system_config WHERE key = 'fear_greed_latest'"))
        await sess.commit()
    assert (await tg_repo.get_yields_data())["spread_2s10s"] is None
    assert (await tg_repo.get_fear_greed_data())["current_value"] == 50

    import monika.infrastructure.llm.rate_limiting.credit_balance_tracker as cbt_mod

    async def _fake_credit_report() -> dict[str, Any]:
        return {"openrouter": {}, "deepseek": {}, "quotas": {}, "expenses": {}}

    monkeypatch.setattr(cbt_mod.CreditBalanceTracker, "get_full_credit_report", staticmethod(_fake_credit_report))
    assert "openrouter" in await tg_repo.get_credit_report()

    # Trading store non-tx methods
    b_stat, rolling = await trd_repo.get_cost_report({"cost": {"daily_budget_usd": 5.0}})
    assert isinstance(b_stat, dict) and isinstance(rolling, dict)
    assert (await trd_repo.get_audit_trail(ticket=99999))["found"] is False
    assert (await trd_repo.get_audit_trail(ticket=8001))["found"] is True
    assert (await trd_repo.get_audit_trail(ticket=None))["found"] is True
    assert len(await trd_repo.list_tearsheet_trades_since(t1 - timedelta(days=1))) >= 1
    assert len((await trd_repo.get_ohlcv_and_smc_data("NONE", "H4", include_smc=False))["rows"]) == 0
    assert (await trd_repo.find_position_for_partial_close(8001))["symbol"] == "EURUSD"
    async with session_factory() as sess:
        await sess.execute(text("UPDATE positions SET volume = 0.0 WHERE mt5_ticket = 8004"))
        await sess.commit()
    assert await trd_repo.find_position_for_partial_close(8004) is None
    assert await trd_repo.find_position_for_partial_close(99999) is None
    await trd_repo.reject_trade_proposal(str(a1_id), description="rejected")
    assert len(await trd_repo.list_tearsheet_trades_since(t1 - timedelta(days=1))) >= 1
    await trd_repo.reject_trade_proposal("non_numeric", description="rejected")
    await trd_repo.record_system_activity(category="system", description="note", actor="test")
    assert trd_repo.get_runtime_model_registry() is not None
    assert len(await trd_repo.export_user_chat("u_chat", limit=5)) == 2
    assert await trd_repo.delete_recent_user_chat_messages("u_chat", limit=2) == 2
    assert await trd_repo.delete_recent_user_chat_messages("u_chat", limit=2) == 0
    assert len(await trd_repo.search_memory_reflections("momentum")) == 1
    assert len(await trd_repo.search_memory_reflections("")) == 1
    assert len(await trd_repo.list_playbook_attributions()) == 1
    ohlcv_smc = await trd_repo.get_ohlcv_and_smc_data("EURUSD", "H4", include_smc=True)
    assert len(ohlcv_smc["rows"]) == 1 and len(ohlcv_smc["fvg_list"]) == 1 and len(ohlcv_smc["ob_list"]) == 1
    assert len(await trd_repo.list_active_market_intel(now=now)) == 1
    assert await trd_repo.archive_market_intel(99999, "u1") == "not_found"
    async with session_factory() as sess:
        intel_rows = (await sess.execute(text("SELECT id FROM user_market_intel ORDER BY id"))).all()
        active_id, inactive_id = intel_rows[0][0], intel_rows[1][0]
    assert await trd_repo.archive_market_intel(inactive_id, "u1") == "already_inactive"
    assert await trd_repo.archive_market_intel(active_id, "u1") == "archived"
    assert len(await trd_repo.list_upcoming_calendar_36h("USD")) == 1
    assert len(await trd_repo.list_upcoming_calendar_36h(None)) == 1

    # Fake MetaTrader5 module for get_broker_pending_orders (public sys.modules injection)
    fake_mt5 = types.SimpleNamespace(
        orders_get=lambda symbol=None: [
            types.SimpleNamespace(
                ticket=11,
                symbol="EURUSD",
                type=2,
                volume_current=0.1,
                volume_initial=0.1,
                price_open=1.08,
                price_current=1.081,
                sl=1.07,
                tp=1.10,
                comment="",
                magic=1,
                time_setup=1700000000,
            )
        ]
    )
    monkeypatch.setitem(sys.modules, "MetaTrader5", fake_mt5)
    assert len(trd_repo.get_broker_pending_orders()) == 1

    # WAL path absent vs present + backup
    wal_path = tmp_path / "wal_session.db"
    monkeypatch.setattr(session_db_wal_mod, "DEFAULT_SESSION_DB_PATH", wal_path)
    monkeypatch.setattr(session_db_wal_mod, "get_session_db_path", lambda: wal_path)
    assert trd_repo.get_session_wal_if_exists() is None
    wal_path.write_bytes(b"")
    try:
        wal_inst = trd_repo.get_session_wal_if_exists()
        assert wal_inst is not None
    finally:
        session_db_wal_mod.close_session_db_wal()

    trd_bkp = await trd_repo.create_db_backup(
        {
            "database": {
                "url": sqlite_env["db_url"],
                "backup": {"enabled": True, "backup_dir": str(tmp_path / "trd_bkp")},
            }
        },
        force=True,
    )
    assert "error" not in trd_bkp
    assert pt_id > 0 and pos1_id > 0


@pytest.mark.asyncio
async def test_service_operator_and_token_audit_repositories(
    sqlite_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    session_factory = sqlite_env["session_factory"]
    tx_opener = sqlite_env["tx_opener"]
    tmp_path: Path = sqlite_env["tmp_path"]
    now = datetime.now(UTC)

    op_repo = SqlAlchemyServiceOperatorStoreRepository()
    tok_repo = SqlAlchemyTokenAuditRepository()

    # Empty TokenAudit checks (including tx=None via real SQLite get_session)
    empty_sum = await tok_repo.get_summary(hours=24, tx=None)
    assert empty_sum["total_calls"] == 0
    assert await tok_repo.get_role_breakdown(hours=24) == []
    assert await tok_repo.get_subsystem_breakdown(hours=24) == []
    assert await tok_repo.get_symbol_breakdown(hours=24) == []
    assert await tok_repo.get_provider_breakdown(hours=24) == []
    assert await tok_repo.get_recent_logs(limit=10) == []
    assert await tok_repo.get_stage_and_slot_breakdown(hours=24) == []
    assert (await tok_repo.get_cache_performance_audit(hours=24))["total_calls"] == 0
    assert (await tok_repo.get_cycle_cost_breakdown(hours=24))["total_cycles"] == 0

    async with session_factory() as sess:
        sess.add_all(
            [
                TokenUsageLog(
                    provider="gemini",
                    model_name="flash",
                    task_name="t1",
                    task_role="analyst",
                    subsystem="stage1",
                    symbol="EURUSD",
                    cycle_id="c1",
                    input_tokens=100,
                    output_tokens=50,
                    thinking_tokens=10,
                    total_tokens=150,
                    cached_tokens=40,
                    cache_creation_tokens=10,
                    cost_estimate=0.005,
                    execution_time_ms=120,
                    status="success",
                    slot_name="primary",
                    timestamp=now,
                ),
                TokenUsageLog(
                    provider="openai",
                    model_name="gpt4",
                    task_name="t2",
                    task_role=None,
                    subsystem=None,
                    symbol=None,
                    cycle_id=None,
                    input_tokens=0,
                    output_tokens=0,
                    thinking_tokens=0,
                    total_tokens=0,
                    cached_tokens=0,
                    cache_creation_tokens=0,
                    cost_estimate=None,
                    execution_time_ms=None,
                    status="error",
                    slot_name="fallback_1",
                    timestamp=now,
                ),
                TokenUsageLog(
                    provider="gemini",
                    model_name="pro",
                    task_name="t3",
                    task_role="judge",
                    subsystem="debate",
                    symbol="XAUUSD",
                    cycle_id="c1",
                    input_tokens=50,
                    output_tokens=20,
                    thinking_tokens=0,
                    total_tokens=70,
                    cached_tokens=0,
                    cache_creation_tokens=0,
                    cost_estimate=0.0,
                    execution_time_ms=None,
                    status="rate_limited",
                    slot_name="primary",
                    timestamp=now,
                ),
            ]
        )
        await sess.commit()

        summary = await tok_repo.get_summary(hours=24, tx=sess)
        assert summary["total_calls"] == 3 and summary["error_count"] == 1 and summary["rate_limit_count"] == 1
        assert len(await tok_repo.get_role_breakdown(hours=24, tx=sess)) == 3
        assert len(await tok_repo.get_subsystem_breakdown(hours=24, tx=sess)) == 3
        assert len(await tok_repo.get_symbol_breakdown(hours=24, tx=sess)) == 3
        assert len(await tok_repo.get_provider_breakdown(hours=24, tx=sess)) == 3
        assert len(await tok_repo.get_recent_logs(limit=10, tx=sess)) == 3
        assert len(await tok_repo.get_stage_and_slot_breakdown(hours=24, tx=sess)) == 3
        assert (await tok_repo.get_cache_performance_audit(hours=24, tx=sess))["total_input_tokens"] == 150
        assert (await tok_repo.get_cycle_cost_breakdown(cycle_id="c1", hours=24, tx=sess))["total_cycles"] == 1
        assert (await tok_repo.get_cycle_cost_breakdown(cycle_id=None, hours=24, tx=sess))["total_cycles"] == 2

    # Operator Store non-tx & infra wiring
    async with op_repo.open_tx(tx_opener=tx_opener) as s1:
        assert s1 is not None
    async with op_repo.open_tx() as s2:
        assert s2 is not None
    async with op_repo.open_write_tx() as s3:
        assert s3 is not None
    assert op_repo.get_tx_factory() is not None
    streamed_all = [s async for s in op_repo.stream_db_dependency()]
    assert len(streamed_all) == 1 and streamed_all[0] is not None

    assert op_repo.get_storage_models() is not None
    assert op_repo.get_storage_backend() is db_mod
    assert op_repo.get_pty_manager() is not None

    # Test storage init / close on a dedicated tmp_path URL
    op_db = tmp_path / "op_init.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{op_db.as_posix()}")
    await op_repo.init_storage()
    await op_repo.close_storage()
    # Re-wire sqlite_env after close_storage
    monkeypatch.setattr(db_mod, "engine", sqlite_env["engine"])
    monkeypatch.setattr(db_mod, "get_engine", lambda: sqlite_env["engine"])
    monkeypatch.setattr(db_mod, "get_sessionmaker", lambda: session_factory)
    monkeypatch.setattr(db_mod, "AsyncSessionLocal", session_factory)

    # RepairLedger in isolated tmp_path
    op_wal = tmp_path / "op_wal.db"
    monkeypatch.setattr(session_db_wal_mod, "get_session_db_path", lambda: op_wal)
    op_repo.run_storage_repair_ledger()

    assert await op_repo.test_database_connectivity(sqlite_env["db_url"]) is None
    assert await op_repo.test_database_connectivity("sqlite+aiosqlite:///Z:/nonexistent_dir_xyz/bad.db") is not None

    # probe_broker_terminal_connection branches via public mt5_compat.ensure_mt5_module
    import monika.infrastructure.brokers.mt5_compat as mt5_compat_mod

    monkeypatch.setattr(mt5_compat_mod, "ensure_mt5_module", lambda: (_ for _ in ()).throw(ImportError("no mt5")))
    assert op_repo.probe_broker_terminal_connection("1", "p", "s", "")["stage"] == "import"

    term_exe = tmp_path / "terminal64.exe"
    term_exe.write_text("exe", encoding="utf-8")

    fake_mt5_init_fail = types.SimpleNamespace(initialize=lambda **kw: False, last_error=lambda: (-1, "init fail"))
    monkeypatch.setattr(mt5_compat_mod, "ensure_mt5_module", lambda: fake_mt5_init_fail)
    assert op_repo.probe_broker_terminal_connection("1", "p", "s", str(term_exe))["stage"] == "initialize"

    fake_mt5_login_fail = types.SimpleNamespace(
        initialize=lambda **kw: True,
        login=lambda **kw: False,
        last_error=lambda: (-2, "auth fail"),
        shutdown=lambda: None,
    )
    monkeypatch.setattr(mt5_compat_mod, "ensure_mt5_module", lambda: fake_mt5_login_fail)
    assert op_repo.probe_broker_terminal_connection("123", "p", "s", "")["stage"] == "login"

    fake_mt5_no_acc = types.SimpleNamespace(
        initialize=lambda **kw: True,
        account_info=lambda: None,
        terminal_info=lambda: None,
        shutdown=lambda: None,
    )
    monkeypatch.setattr(mt5_compat_mod, "ensure_mt5_module", lambda: fake_mt5_no_acc)
    assert op_repo.probe_broker_terminal_connection("bad_int", "p", "s", "")["stage"] == "account_info"

    fake_mt5_ok = types.SimpleNamespace(
        initialize=lambda **kw: True,
        login=lambda **kw: True,
        account_info=lambda: types.SimpleNamespace(
            login=123, server="Demo", company="Broker", balance=5000.0, currency="USD", leverage=100
        ),
        terminal_info=lambda: types.SimpleNamespace(trade_allowed=True),
        symbol_info=lambda sym: types.SimpleNamespace(spread=12, digits=5) if sym == "EURUSD" else None,
        shutdown=lambda: None,
    )
    monkeypatch.setattr(mt5_compat_mod, "ensure_mt5_module", lambda: fake_mt5_ok)
    ok_res = op_repo.probe_broker_terminal_connection("123", "p", "s", "")
    assert ok_res["ok"] is True and ok_res["probe_symbol"] == "EURUSD"

    fake_mt5_xau = types.SimpleNamespace(
        initialize=lambda **kw: True,
        account_info=lambda: types.SimpleNamespace(login=123),
        terminal_info=lambda: None,
        symbol_info=lambda sym: None,
        shutdown=lambda: None,
    )
    monkeypatch.setattr(mt5_compat_mod, "ensure_mt5_module", lambda: fake_mt5_xau)
    ok_none = op_repo.probe_broker_terminal_connection("", "", "", "")
    assert ok_none["ok"] is True and ok_none["probe_symbol"] is None

    sym_calls = {"n": 0}

    def _flaky_symbol_info(sym: str) -> Any:
        sym_calls["n"] += 1
        return types.SimpleNamespace(spread=5, digits=5) if (sym == "EURUSD" and sym_calls["n"] == 1) else None

    fake_mt5_flaky_sym = types.SimpleNamespace(
        initialize=lambda **kw: True,
        account_info=lambda: types.SimpleNamespace(login=123),
        terminal_info=lambda: None,
        symbol_info=_flaky_symbol_info,
        shutdown=lambda: None,
    )
    monkeypatch.setattr(mt5_compat_mod, "ensure_mt5_module", lambda: fake_mt5_flaky_sym)
    assert op_repo.probe_broker_terminal_connection("", "", "", "")["probe_digits"] is None

    assert isinstance(op_repo.detect_subscription_provider_flags({}), dict)
    op_repo.configure_llm_rate_limiters({})

    import monika.infrastructure.auth.antigravity_bridge_launcher as agy_launcher_mod
    import monika.infrastructure.auth.antigravity_bridge as agy_bridge_mod
    import monika.infrastructure.brokers.ea_bridge.ea_installer as ea_inst_mod
    import monika.infrastructure.ml.timesfm_engine as tfm_mod
    from monika.domain.ports.onboarding_infra_port import EaSyncResultDTO

    monkeypatch.setattr(agy_bridge_mod, "is_antigravity_needed_in_settings", lambda s: True)
    monkeypatch.setattr(agy_launcher_mod, "ensure_antigravity_bridge_running", lambda: True)
    monkeypatch.setattr(tfm_mod, "ensure_timesfm_sidecar_running", lambda **kw: True)
    monkeypatch.setattr(
        ea_inst_mod.EaInstallerAdapter,
        "sync_and_deploy_ea",
        lambda self, **kw: EaSyncResultDTO(
            compile_result=None,
            terminals=(),
            any_updated=True,
            any_restarted=False,
            message="updated",
        ),
    )
    await op_repo.ensure_runtime_sidecars(
        {
            "timesfm": {"enabled": True, "mode": "sidecar"},
            "execution": {"auto_sync_ea": True, "mt5_common_dir": str(tmp_path)},
        }
    )

    monkeypatch.setattr(agy_bridge_mod, "is_antigravity_needed_in_settings", lambda s: False)
    monkeypatch.setattr(
        ea_inst_mod.EaInstallerAdapter,
        "sync_and_deploy_ea",
        lambda self, **kw: EaSyncResultDTO(
            compile_result=None,
            terminals=(),
            any_updated=False,
            any_restarted=False,
            message="clean",
        ),
    )
    await op_repo.ensure_runtime_sidecars(
        {
            "timesfm": {"enabled": False, "mode": "sidecar"},
            "execution": {"auto_sync_ea": True},
            "mt5": "invalid_not_dict",
        }
    )
    await op_repo.ensure_runtime_sidecars(
        {
            "timesfm": {"enabled": False, "mode": "sidecar"},
            "execution": "invalid_not_dict",
        }
    )
    await op_repo.ensure_runtime_sidecars(
        {
            "timesfm": {"enabled": False, "mode": "sidecar"},
            "execution": {"auto_sync_ea": False},
        }
    )

    monkeypatch.setattr(
        agy_bridge_mod, "is_antigravity_needed_in_settings", lambda s: (_ for _ in ()).throw(RuntimeError("agy err"))
    )
    monkeypatch.setattr(
        tfm_mod, "ensure_timesfm_sidecar_running", lambda **kw: (_ for _ in ()).throw(RuntimeError("tfm err"))
    )
    monkeypatch.setattr(
        ea_inst_mod.EaInstallerAdapter,
        "sync_and_deploy_ea",
        lambda self, **kw: (_ for _ in ()).throw(RuntimeError("ea err")),
    )
    await op_repo.ensure_runtime_sidecars({"timesfm": {"enabled": True, "mode": "sidecar"}})

    stopped_calls: list[str] = []
    monkeypatch.setattr(agy_launcher_mod, "stop_antigravity_bridge", lambda: stopped_calls.append("agy") or True)
    monkeypatch.setattr(tfm_mod, "stop_timesfm_sidecar", lambda: stopped_calls.append("tfm") or True)
    await op_repo.shutdown_runtime_sidecars()
    assert stopped_calls == ["agy", "tfm"]

    monkeypatch.setattr(
        agy_launcher_mod, "stop_antigravity_bridge", lambda: (_ for _ in ()).throw(RuntimeError("agy stop err"))
    )
    monkeypatch.setattr(tfm_mod, "stop_timesfm_sidecar", lambda: (_ for _ in ()).throw(RuntimeError("tfm stop err")))
    await op_repo.shutdown_runtime_sidecars()

    import monika.infrastructure.mcp.dispatcher as mcp_disp_mod

    async def _noop_stdio(self: Any) -> None:
        return None

    monkeypatch.setattr(mcp_disp_mod.MonikaMcpDispatcher, "run_stdio", _noop_stdio)
    await op_repo.run_mcp_stdio({})
    assert op_repo.get_mcp_dispatcher_factory() is mcp_disp_mod.MonikaMcpDispatcher

    op_repo.invalidate_cost_tracker_cache()
    nonce_store = op_repo.create_webhook_nonce_store(tmp_path / "nonces.db")
    assert nonce_store is not None

    await op_repo.persist_kill_switch_activation(actor="op", reason="test", tx_opener=tx_opener)

    # Cover persist_kill_switch_activation non-SQLite, get_bind error, rollback/pragma error branches
    @asynccontextmanager
    async def _non_sqlite_tx():
        class _PgSess:
            def __init__(self, *, bind_err: bool = False, fail_commit: bool = False, has_rb: bool = True):
                self._bind_err = bind_err
                self._fail_commit = fail_commit
                if has_rb:
                    self.rollback = self._rb
                self.added: list[Any] = []

            def add(self, obj: Any) -> None:
                self.added.append(obj)

            async def execute(self, *_a: Any, **_k: Any) -> Any:
                return types.SimpleNamespace(scalar_one_or_none=lambda: None)

            async def flush(self) -> None:
                return None

            async def commit(self) -> None:
                if self._fail_commit:
                    raise RuntimeError("commit boom")

            async def _rb(self) -> None:
                raise RuntimeError("rb boom")

        yield _PgSess()

    await op_repo.persist_kill_switch_activation(actor="op", reason="pg", tx_opener=_non_sqlite_tx)

    @asynccontextmanager
    async def _bind_err_tx():
        class _BindErrSess:
            def __init__(self) -> None:
                self._bind_calls = 0

            def get_bind(self) -> Any:
                self._bind_calls += 1
                if self._bind_calls == 1:
                    raise RuntimeError("no bind")
                return None

            def add(self, _o: Any) -> None:
                return None

            async def execute(self, *_a: Any, **_k: Any) -> Any:
                return types.SimpleNamespace(scalar_one_or_none=lambda: None)

            async def flush(self) -> None:
                return None

            async def commit(self) -> None:
                raise RuntimeError("commit boom")

        yield _BindErrSess()

    with pytest.raises(RuntimeError, match="commit boom"):
        await op_repo.persist_kill_switch_activation(actor="op", reason="bind_err", tx_opener=_bind_err_tx)

    @asynccontextmanager
    async def _sqlite_fail_tx():
        class _FakeConn:
            async def exec_driver_sql(self, sql: str) -> None:
                if "60000" in sql:
                    raise RuntimeError("pragma restore fail")

        class _SqliteFailSess:
            def get_bind(self) -> Any:
                return types.SimpleNamespace(dialect=types.SimpleNamespace(name="sqlite"))

            async def connection(self) -> Any:
                return _FakeConn()

            def add(self, _o: Any) -> None:
                return None

            async def execute(self, *_a: Any, **_k: Any) -> Any:
                return types.SimpleNamespace(scalar_one_or_none=lambda: None)

            async def flush(self) -> None:
                return None

            async def commit(self) -> None:
                raise RuntimeError("sqlite commit fail")

            async def rollback(self) -> None:
                raise RuntimeError("sqlite rb fail")

        yield _SqliteFailSess()

    with pytest.raises(RuntimeError, match="sqlite commit fail"):
        await op_repo.persist_kill_switch_activation(actor="op", reason="sql_err", tx_opener=_sqlite_fail_tx)

    await op_repo.log_activity(category="system", description="default_tx", actor="op")
    async with session_factory() as sess:
        assert await op_repo.get_system_config_value("kill_switch", tx=sess) == "true"
        await op_repo.set_system_config_value("op_k", "op_v", description="desc", tx=sess)
        await op_repo.log_activity(category="system", description="a", actor="op", tx=sess, commit=False)
        await op_repo.log_activity(category="system", description="b", actor="op", tx=sess, commit=True)
        sess.add(
            PaperTradeRecord(
                symbol="EURUSD",
                direction="buy",
                entry_price=1.08,
                stop_loss=1.07,
                take_profit=1.10,
                status="closed",
                pnl_pct=1.5,
            )
        )
        await sess.commit()
        assert len(await op_repo.list_closed_paper_trade_pnl(tx=sess)) == 1

    await op_repo.record_webhook_intel(
        symbol="EURUSD",
        intel_text="TV BUY webhook",
        created_at=now,
        expires_at=now + timedelta(hours=6),
        audit_description="webhook recorded",
        tx_opener=tx_opener,
    )
    await op_repo.record_config_update_audit(
        actor="op", reason="cfg", override_audit_note="override", tx_opener=tx_opener
    )
    await op_repo.record_config_update_audit(actor="op", reason="cfg2", override_audit_note=None, tx_opener=tx_opener)
    trig_id = await op_repo.create_webhook_trade_trigger(
        condition_json='{"p": 1.08}', created_at=now, direction="BUY", symbol="EURUSD", tx_opener=tx_opener
    )
    assert trig_id is not None

    # Conversations & topics
    async with session_factory() as sess:
        sess.add_all(
            [
                TelegramConversation(telegram_user_id="dash_1", role="user", message="d1", timestamp=now),
                TelegramConversation(telegram_user_id="cli_1", role="user", message="c1", timestamp=now),
                TelegramConversation(telegram_user_id="tg_1", role="assistant", message="t1", timestamp=now),
            ]
        )
        await sess.commit()

    assert len(await op_repo.list_conversation_sessions(source="dashboard", tx_opener=tx_opener)) == 1
    assert len(await op_repo.list_conversation_sessions(source="cli", tx_opener=tx_opener)) == 1
    assert len(await op_repo.list_conversation_sessions(source="telegram", tx_opener=tx_opener)) == 1
    assert len(await op_repo.list_conversation_sessions(source=None, tx_opener=tx_opener)) == 3
    assert len(await op_repo.list_session_messages(session_id="dash_1", tx_opener=tx_opener)) == 1
    assert len(await op_repo.list_tui_active_sessions(tx_opener=tx_opener)) == 3

    assert await op_repo.get_topic_binding_session_id(100, 1, tx_opener=tx_opener) is None
    sid = await op_repo.create_or_update_topic_binding(100, 1, "General", "sess_100_1", tx_opener=tx_opener)
    assert sid == "sess_100_1"
    assert await op_repo.get_topic_binding_session_id(100, 1, tx_opener=tx_opener) == "sess_100_1"
    assert (
        await op_repo.create_or_update_topic_binding(100, 1, "Updated", "sess_other", tx_opener=tx_opener)
        == "sess_100_1"
    )
    assert (
        await op_repo.create_or_update_topic_binding(100, 1, "Updated", "sess_other", tx_opener=tx_opener)
        == "sess_100_1"
    )
    # IntegrityError when session_id already exists on a different (chat_id, topic_id)
    assert (
        await op_repo.create_or_update_topic_binding(200, 2, "Collide", "sess_100_1", tx_opener=tx_opener)
        == "sess_100_1"
    )

    # IntegrityError race where (300, 3) already exists in DB when commit executes
    async with session_factory() as winner_sess:
        winner_sess.add(TelegramTopicBinding(chat_id=300, topic_id=3, topic_name="W", session_id="sess_300_3_winner"))
        await winner_sess.commit()

    class _RaceSession:
        def __init__(self, inner: AsyncSession) -> None:
            self._inner = inner
            self._calls = 0

        def add(self, obj: Any) -> None:
            self._inner.add(obj)

        async def execute(self, stmt: Any, *a: Any, **kw: Any) -> Any:
            self._calls += 1
            if self._calls == 1:
                miss_stmt = select(TelegramTopicBinding).where(TelegramTopicBinding.chat_id == -999999)
                return await self._inner.execute(miss_stmt)
            return await self._inner.execute(stmt, *a, **kw)

        async def rollback(self) -> None:
            await self._inner.rollback()

        async def commit(self) -> None:
            await self._inner.commit()

    @asynccontextmanager
    async def race_tx_opener() -> AsyncIterator[_RaceSession]:
        async with session_factory() as sess:
            yield _RaceSession(sess)

    assert (
        await op_repo.create_or_update_topic_binding(300, 3, "Loser", "sess_300_3_loser", tx_opener=race_tx_opener)
        == "sess_300_3_winner"
    )
    assert len(await op_repo.list_topic_bindings(100, tx_opener=tx_opener)) == 1
    await op_repo.delete_topic_binding(100, 1, tx_opener=tx_opener)
    assert await op_repo.get_topic_binding_session_id(100, 1, tx_opener=tx_opener) is None
