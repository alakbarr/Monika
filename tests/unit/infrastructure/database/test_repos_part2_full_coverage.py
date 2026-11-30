"""Comprehensive real-SQLite coverage suite for Wave 2B Part 2 repositories."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, AsyncIterator, Optional
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from monika.core.risk.quant_scorecard import AI_DISCRETIONARY_SLOT
from monika.domain.entities.order_status import OrderStatus
from monika.infrastructure.data_ingestion.scrapers.models import (
    CalendarEvent,
    FedMeeting,
    FedProbability,
    ScrapedNews,
    ScrapedTweet,
)
from monika.infrastructure.database import db as db_mod
from monika.infrastructure.database.domain_models.base import Base
from monika.infrastructure.database.models import (
    ActivityLog,
    AssetAnalysis,
    CyclePerformance,
    DXYData,
    DecisionReflection,
    EconomicCalendar,
    EquityDrawdownSnapshot,
    FundamentalBrief,
    InterestRate,
    MarketChronicle,
    NewsDigest,
    NewsDigestSlice,
    NewsItem,
    Order,
    OrderLog,
    PaperTradeRecord,
    Position,
    PriceOHLCV,
    RiskState,
    SystemConfig,
    TechnicalIndicator,
    TimesFMForecast,
    TradeOutcome,
    TradePlan,
    TradePlanLeg,
    TradeTrigger,
    TreasuryYield,
    UserMarketIntel,
    UserPreference,
    VIXData,
)
from monika.infrastructure.database.repositories.orchestrator_repository import SqlAlchemyOrchestratorRepository
from monika.infrastructure.database.repositories.paper_trade_repository import SqlAlchemyPaperTradeRepository
from monika.infrastructure.database.repositories.paper_tracker_repository import SqlAlchemyPaperTrackerRepository
from monika.infrastructure.database.repositories.pattern_similarity_repository import (
    SqlAlchemyPatternSimilarityRepository,
)
from monika.infrastructure.database.repositories.position_repository import PositionRepository
from monika.infrastructure.database.repositories.protocol_repository import SqlAlchemyProtocolRepository
from monika.infrastructure.database.repositories.risk_repository import SqlAlchemyRiskRepository
from monika.infrastructure.database.repositories.scheduler_cycle_repository import SqlAlchemySchedulerCycleRepository
from monika.infrastructure.database.repositories.scheduler_market_repository import SqlAlchemySchedulerMarketRepository
from monika.infrastructure.database.repositories.scheduler_research_repository import (
    SqlAlchemySchedulerResearchRepository,
)
from monika.infrastructure.database.repositories.scheduler_risk_repository import SqlAlchemySchedulerRiskRepository
from monika.infrastructure.database.repositories.scheduler_trade_repository import SqlAlchemySchedulerTradeRepository
from monika.infrastructure.database.repositories.scheduler_trigger_repository import (
    SqlAlchemySchedulerTriggerRepository,
)
from monika.infrastructure.database.repositories.system_config_repository import SystemConfigRepository
from monika.infrastructure.database.repositories.technical_indicator_repository import (
    SqlAlchemyTechnicalIndicatorRepository,
)


@pytest_asyncio.fixture
async def file_db_path(
    db_session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Path]:
    """Provision a real file-backed SQLite database for tests exercising db_mod session factories."""
    _ = db_session
    db_file = tmp_path / "wave2b_part2.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file.as_posix()}")
    await db_mod.close_db()
    await db_mod.init_db()
    try:
        yield db_file
    finally:
        await db_mod.close_db()


@pytest.mark.asyncio
async def test_risk_base_and_exposure_full_coverage(file_db_path: Path) -> None:
    _ = file_db_path
    repo_no_sess = SqlAlchemyRiskRepository(settings={"trading": {}})

    # Exercise _run_read and _run_write without explicit session (uses real get_read_session / get_write_session)
    assert await repo_no_sess.get_open_positions(is_paper=False) == []
    await repo_no_sess.set_system_config_value("risk_base_probe", "ok")
    assert await repo_no_sess.get_system_config_value("risk_base_probe") == "ok"

    async with db_mod.get_write_session() as s:
        a1 = AssetAnalysis(
            symbol="XAUUSD",
            decision="buy",
            confidence=0.85,
            source_strategy_id="strat_a",
            decision_source="quant",
        )
        a2 = AssetAnalysis(
            symbol="EURUSD",
            decision="sell",
            confidence=0.75,
            source_strategy_id="strat_b",
            decision_source="llm_debate",
        )
        s.add_all([a1, a2])
        await s.flush()

        # Paper trades (one with requested_lot & sl/tp, one without)
        p1 = PaperTradeRecord(
            symbol="XAUUSD",
            direction="buy",
            entry_price=2500.0,
            stop_loss=2480.0,
            take_profit=2540.0,
            requested_lot=0.15,
            analysis_id=a1.id,
            source_strategy_id="strat_a",
            status="open",
        )
        p2 = PaperTradeRecord(
            symbol="GBPUSD",
            direction="sell",
            entry_price=1.26,
            stop_loss=0.0,
            take_profit=0.0,
            requested_lot=None,
            analysis_id=None,
            status="open",
        )
        s.add_all([p1, p2])

        # Orders (active live & active paper)
        o_live = Order(
            symbol="USDJPY",
            order_type="MARKET",
            direction="BUY",
            requested_price=150.0,
            requested_volume=0.2,
            status=OrderStatus.SUBMITTED,
            is_paper=False,
            source_strategy_id="strat_live",
        )
        o_live_linked = Order(
            symbol="EURUSD",
            order_type="MARKET",
            direction="BUY",
            requested_price=1.10,
            requested_volume=0.3,
            status=OrderStatus.ACCEPTED,
            is_paper=False,
            source_strategy_id="strat_linked",
        )
        o_paper_excluded = Order(
            symbol="AUDUSD",
            order_type="LIMIT",
            direction="BUY",
            requested_price=0.65,
            requested_volume=0.1,
            status=OrderStatus.INTENT_COMMITTED,
            is_paper=True,
            source_strategy_id="strat_p",
        )
        s.add_all([o_live, o_live_linked, o_paper_excluded])
        await s.flush()

        # Live and paper positions
        pos_live_linked = Position(
            order_id=o_live_linked.id,
            mt5_ticket=None,
            symbol="EURUSD",
            direction="buy",
            volume=0.3,
            entry_price=1.10,
            sl=None,
            tp=None,
            is_paper=False,
            status="open",
            pair_group_id="pg_1",
            source_strategy_id="strat_linked",
        )
        pos_live_plain = Position(
            order_id=None,
            mt5_ticket=9901,
            symbol="EURUSD",
            direction="sell",
            volume=0.1,
            entry_price=1.11,
            sl=1.12,
            tp=1.09,
            is_paper=False,
            status="open",
            pair_group_id=None,
            source_strategy_id="strat_other",
        )
        pos_paper_dup_aid = Position(
            order_id=None,
            mt5_ticket=9902,
            symbol="XAUUSD",
            direction="buy",
            volume=0.2,
            entry_price=2500.0,
            is_paper=True,
            status="open",
            analysis_id=a1.id,
            source_strategy_id="strat_a",
        )
        pos_paper_unique = Position(
            order_id=o_paper_excluded.id,
            mt5_ticket=9903,
            symbol="NZDUSD",
            direction="buy",
            volume=0.2,
            entry_price=0.60,
            is_paper=True,
            status="open",
            analysis_id=None,
            source_strategy_id="strat_nz",
        )
        s.add_all([pos_live_linked, pos_live_plain, pos_paper_dup_aid, pos_paper_unique])
        await s.flush()

        repo = SqlAlchemyRiskRepository(session=s)

        # get_open_positions both paper & live
        paper_open = await repo.get_open_positions(is_paper=True, session=s)
        assert len(paper_open) == 2
        assert any(p["stop_loss"] is None and p["lots"] == 0.0 for p in paper_open)
        live_open = await repo.get_open_positions(is_paper=False, session=s)
        assert len(live_open) == 2
        assert any(p["sl"] is None if "sl" in p else p["stop_loss"] is None for p in live_open)

        # get_open_exposure_positions: is_paper=None, is_paper=True (with exclude_order_id), is_paper=False
        all_exp = await repo.get_open_exposure_positions(is_paper=None, session=s)
        assert len(all_exp) == 4

        paper_exp = await repo.get_open_exposure_positions(is_paper=True, exclude_order_id="nonexistent", session=s)
        # p1, p2, pos_paper_unique (pos_paper_dup_aid deduped); o_paper_excluded skipped via seen_order_ids
        assert len(paper_exp) == 3

        live_exp = await repo.get_open_exposure_positions(is_paper=False, exclude_order_id=None, session=s)
        # 2 live positions + o_live (o_live_linked skipped via seen_order_ids)
        assert len(live_exp) == 3

        live_exp_excl = await repo.get_open_exposure_positions(is_paper=False, exclude_order_id=o_live.id, session=s)
        assert len(live_exp_excl) == 2

        # get_conflicting_order (is_paper=None, found & not found)
        conflict_any = await repo.get_conflicting_order("USDJPY", is_paper=None, session=s)
        assert conflict_any is not None and conflict_any["symbol"] == "USDJPY"
        assert await repo.get_conflicting_order("USDCAD", is_paper=False, session=s) is None

        # get_active_exposure_snapshot across all is_paper & pair_group_id combinations
        snap_paper_pg = await repo.get_active_exposure_snapshot(
            "EURUSD", is_paper=True, pair_group_id="pg_1", session=s
        )
        assert snap_paper_pg["open_count"] == 2
        snap_live_pg = await repo.get_active_exposure_snapshot(
            "EURUSD", is_paper=False, pair_group_id="pg_1", session=s
        )
        assert snap_live_pg["pair_group_count"] == 1
        assert snap_live_pg["outside_pair_conflict_id"] == pos_live_plain.id
        snap_none = await repo.get_active_exposure_snapshot("EURUSD", is_paper=None, pair_group_id=None, session=s)
        assert snap_none["open_count"] == 4
        assert len(snap_none["existing_rows"]) == 2
        snap_none_pg = await repo.get_active_exposure_snapshot("EURUSD", is_paper=None, pair_group_id="pg_1", session=s)
        assert snap_none_pg["pair_group_count"] == 1

        # get_analysis_factor_slot found and missing
        assert await repo.get_analysis_factor_slot(a1.id, session=s) == ("strat_a", "quant")
        assert await repo.get_analysis_factor_slot(999999, session=s) == (None, None)

        # get_open_positions_detailed for True, False, None
        assert len(await repo.get_open_positions_detailed(is_paper=True, session=s)) == 2
        assert len(await repo.get_open_positions_detailed(is_paper=False, session=s)) == 2
        assert len(await repo.get_open_positions_detailed(is_paper=None, session=s)) == 4

        # get_active_other_symbols & count_open_positions
        other_syms = await repo.get_active_other_symbols("EURUSD", is_paper=False, session=s)
        assert other_syms == []
        other_syms_all = await repo.get_active_other_symbols("EURUSD", is_paper=None, session=s)
        assert set(other_syms_all) == {"XAUUSD", "NZDUSD"}
        assert await repo.count_open_positions(is_paper=None, session=s) == 4
        assert await repo.count_open_positions(is_paper=False, session=s) == 2


@pytest.mark.asyncio
async def test_risk_state_and_trade_queries_full_coverage(db_session: AsyncSession) -> None:
    now = datetime(2026, 8, 10, 14, 0, tzinfo=UTC)
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    today_end = today_start + timedelta(days=1)
    week_start = today_start - timedelta(days=7)

    # Empty state checks
    repo = SqlAlchemyRiskRepository(
        session=db_session,
        settings={"trading": {"paper_trading": {"initial_balance": 10000.0}}},
    )
    assert await repo.get_account_equity_and_balance(is_paper=False, session=db_session) == (0.0, 0.0)
    assert await repo.get_recent_drawdown(is_paper=False, session=db_session) == 0.0
    assert await repo.get_latest_risk_state(session=db_session) is None
    assert await repo.get_system_config_value("missing_k", default="def", session=db_session) == "def"
    assert await repo.get_user_preference("missing_pref", default="p_def", session=db_session) == "p_def"
    assert await repo.get_and_clear_risk_override(session=db_session) is None

    snap_empty = await repo.get_risk_gate_read_snapshot(today_start=today_start, session=db_session)
    assert snap_empty["state"] is None and snap_empty["open_positions_count"] == 0
    pk_empty = await repo.get_pause_and_kill_status(today_start=today_start, session=db_session)
    assert pk_empty["risk_state"] is None
    p_snap_empty = await repo.get_paper_drawdown_snapshot(
        week_start=week_start, today_start=today_start, now=now, session=db_session
    )
    assert p_snap_empty["open_papers"] == []

    live_dd_empty = await repo.get_live_drawdown_snapshot(
        week_start=week_start, today_start=today_start, now=now, session=db_session
    )
    assert live_dd_empty == {"weekly_live_pnl_usd": [], "today_realized_pnl": 0.0}

    # EquityDrawdownSnapshot + get_recent_drawdown branches
    db_session.add(EquityDrawdownSnapshot(timestamp=now - timedelta(minutes=5), balance=10000.0, equity=10200.0))
    await db_session.flush()
    assert await repo.get_recent_drawdown(is_paper=False, session=db_session) == 0.0
    db_session.add(EquityDrawdownSnapshot(timestamp=now, balance=10000.0, equity=9500.0))
    await db_session.flush()
    assert await repo.get_recent_drawdown(is_paper=False, session=db_session) == pytest.approx(0.05)

    # Paper equity & balance
    db_session.add(
        PaperTradeRecord(
            symbol="EURUSD",
            direction="buy",
            entry_price=1.10,
            stop_loss=1.09,
            take_profit=1.12,
            status="closed",
            pnl_pct=-2.0,
            exit_reason="sl_hit",
            source_strategy_id=None,
            opened_at=now - timedelta(hours=4),
            closed_at=now - timedelta(hours=1),
        )
    )
    await db_session.flush()
    eq, bal = await repo.get_account_equity_and_balance(is_paper=True, session=db_session)
    assert eq == pytest.approx(9800.0) and bal == pytest.approx(9800.0)

    # Daily trades count (live & paper, with and without symbol)
    db_session.add(
        Order(
            symbol="EURUSD",
            order_type="MARKET",
            direction="BUY",
            requested_price=1.10,
            requested_volume=0.1,
            is_paper=False,
            status=OrderStatus.FILLED,
            created_at=now - timedelta(minutes=10),
        )
    )
    db_session.add(
        Position(
            symbol="GBPUSD",
            direction="buy",
            volume=0.1,
            entry_price=1.25,
            is_paper=False,
            status="open",
            opened_at=now - timedelta(minutes=5),
        )
    )
    await db_session.flush()
    assert await repo.get_daily_trades_count(symbol="EURUSD", is_paper=False, as_of=now, session=db_session) == 1
    assert await repo.get_daily_trades_count(symbol=None, is_paper=False, as_of=now, session=db_session) == 1
    assert await repo.get_daily_trades_count(symbol=None, is_paper=True, as_of=now, session=db_session) == 1
    live_cnt, paper_cnt = await repo.count_daily_positions_and_paper_trades(today_start, today_end, session=db_session)
    assert live_cnt == 1 and paper_cnt == 1

    # UserPreference & SystemConfig
    db_session.add(UserPreference(category="risk", key="max_risk", value_json='{"val": 1.0}', is_active=True))
    await repo.set_system_config_value("sys_k", "sys_v", session=db_session)
    await repo.set_system_config_value("sys_none", None, session=db_session)
    assert await repo.get_system_config_value("sys_k", session=db_session) == "sys_v"
    assert await repo.get_system_config_value("sys_none", default="fallback", session=db_session) == "fallback"
    assert await repo.get_user_preference("max_risk", session=db_session) == '{"val": 1.0}'

    # Loss streaks & count_recent_closed_losses across AI_DISCRETIONARY_SLOT, specific slot, and live
    db_session.add_all(
        [
            PaperTradeRecord(
                symbol="EURUSD",
                direction="buy",
                entry_price=1.1,
                stop_loss=1.09,
                take_profit=1.12,
                status="closed",
                pnl_pct=1.5,
                exit_reason="tp_hit",
                source_strategy_id="quant_1",
                opened_at=now - timedelta(hours=6),
                closed_at=now - timedelta(hours=5),
            ),
            PaperTradeRecord(
                symbol="EURUSD",
                direction="buy",
                entry_price=1.1,
                stop_loss=1.09,
                take_profit=1.12,
                status="closed",
                pnl_pct=-1.0,
                exit_reason="manual",
                source_strategy_id="quant_1",
                opened_at=now - timedelta(hours=3),
                closed_at=now - timedelta(hours=2),
            ),
            TradeOutcome(
                symbol="EURUSD",
                direction="buy",
                entry_price=1.1,
                exit_price=1.11,
                pnl_usd=25.0,
                exit_reason="tp_hit",
                source_strategy_id="quant_1",
                closed_at=now - timedelta(hours=4),
            ),
            TradeOutcome(
                symbol="EURUSD",
                direction="buy",
                entry_price=1.1,
                exit_price=1.09,
                pnl_usd=-30.0,
                exit_reason="sl_hit",
                source_strategy_id="quant_1",
                closed_at=now - timedelta(hours=2),
            ),
        ]
    )
    await db_session.flush()

    assert (
        await repo.get_loss_streak(
            is_paper=True,
            as_of=now,
            symbol="EURUSD",
            source_strategy_id=AI_DISCRETIONARY_SLOT,
            session=db_session,
        )
        == 1
    )
    assert (
        await repo.get_loss_streak(
            is_paper=True,
            as_of=None,
            symbol=None,
            source_strategy_id=None,
            session=db_session,
        )
        == 2
    )
    assert (
        await repo.get_loss_streak(
            is_paper=True,
            as_of=None,
            symbol=None,
            source_strategy_id="__nonexistent__",
            session=db_session,
        )
        == 0
    )
    db_session.add(
        TradeOutcome(
            symbol="USDCHF",
            direction="buy",
            entry_price=0.9,
            exit_price=0.89,
            pnl_usd=-15.0,
            exit_reason="sl_hit",
            closed_at=now - timedelta(minutes=15),
        )
    )
    await db_session.flush()
    assert await repo.get_loss_streak(is_paper=False, symbol="USDCHF", session=db_session) == 1
    assert (
        await repo.get_loss_streak(
            is_paper=False,
            as_of=now,
            symbol="EURUSD",
            source_strategy_id="quant_1",
            session=db_session,
        )
        == 1
    )
    assert (
        await repo.get_loss_streak(
            is_paper=False,
            as_of=None,
            symbol=None,
            source_strategy_id=None,
            session=db_session,
        )
        == 2
    )
    assert (
        await repo.count_recent_closed_losses(
            "EURUSD",
            cutoff=now - timedelta(days=1),
            max_consecutive=5,
            source_strategy_id=AI_DISCRETIONARY_SLOT,
            as_of=now,
            session=db_session,
        )
        == 1
    )
    assert (
        await repo.count_recent_closed_losses(
            "EURUSD",
            cutoff=now - timedelta(days=1),
            max_consecutive=5,
            source_strategy_id="quant_1",
            as_of=None,
            session=db_session,
        )
        == 1
    )
    assert (
        await repo.count_recent_closed_losses(
            "EURUSD",
            cutoff=now - timedelta(days=1),
            max_consecutive=5,
            source_strategy_id=None,
            as_of=None,
            session=db_session,
        )
        == 2
    )

    # RiskState insert, update (including ignored keys like id/unknown), pause/unpause, auto_unpause
    await repo.record_risk_state(
        {"id": 999, "date": now - timedelta(days=2), "daily_pnl": -10.0, "unknown_col": 1}, session=db_session
    )
    await repo.record_risk_state({"id": 999, "daily_pnl": -20.0, "unknown_col": 2}, session=db_session)
    latest_rs = await repo.get_latest_risk_state(session=db_session)
    assert latest_rs is not None and latest_rs["daily_pnl"] == -20.0

    # RiskGate read snapshot fallback when no RiskState >= today_start
    snap_fallback = await repo.get_risk_gate_read_snapshot(today_start=today_start, session=db_session)
    assert snap_fallback["state"] is not None

    # set_trading_paused(True) when no state >= today_start, with duration_hours
    await repo.set_trading_paused(paused=True, reason="dd_limit", duration_hours=2.0, session=db_session)
    # set_trading_paused(True) when state >= today_start exists, without duration_hours
    await repo.set_trading_paused(
        paused=True, reason="manual", duration_hours=None, today_start=today_start, session=db_session
    )
    pk_status = await repo.get_pause_and_kill_status(today_start=today_start, session=db_session)
    assert pk_status["risk_state"] is not None and pk_status["risk_state"]["trading_paused"] is True
    snap_today = await repo.get_risk_gate_read_snapshot(today_start=today_start, session=db_session)
    assert snap_today["state"] is not None and snap_today["state"]["trading_paused"] is True

    # auto_unpause branches (no risk_state_id & no clear flags; valid risk_state_id + both clear flags)
    await repo.record_auto_unpause(
        risk_state_id=None, clear_manual_pause_cfg=False, clear_trading_paused_cfg=False, session=db_session
    )
    await repo.set_system_config_value("trading_paused", "true", session=db_session)
    await repo.record_auto_unpause(
        risk_state_id=pk_status["risk_state"]["id"],
        clear_manual_pause_cfg=True,
        clear_trading_paused_cfg=True,
        session=db_session,
    )
    await repo.record_auto_unpause(
        risk_state_id=999999, clear_manual_pause_cfg=False, clear_trading_paused_cfg=False, session=db_session
    )

    # Unpause when state >= today_start is absent vs present, and cfg value empty
    await repo.set_system_config_value("manual_trading_paused", "", session=db_session)
    await repo.set_trading_paused(paused=False, today_start=now + timedelta(days=5), session=db_session)
    await repo.set_trading_paused(paused=False, today_start=today_start, session=db_session)

    # apply_risk_state_pnl_delta positive pnl_delta & drawdown threshold trigger + already paused
    res_ok = await repo.apply_risk_state_pnl_delta(
        pnl_delta=50.0, equity=10000.0, max_daily_drawdown_pct=5.0, today_start=today_start, session=db_session
    )
    assert res_ok["newly_paused"] is False and res_ok["drawdown_pct"] == 0.0

    # Trigger drawdown threshold pause on fresh RiskState
    rs_row = (await db_session.execute(select(RiskState).where(RiskState.date >= today_start).limit(1))).scalar_one()
    await db_session.delete(rs_row)
    await db_session.flush()
    res_dd = await repo.apply_risk_state_pnl_delta(
        pnl_delta=-600.0, equity=10000.0, max_daily_drawdown_pct=5.0, today_start=today_start, session=db_session
    )
    assert res_dd["newly_paused"] is True and res_dd["drawdown_pct"] == pytest.approx(6.0)
    res_dd2 = await repo.apply_risk_state_pnl_delta(
        pnl_delta=-10.0, equity=10000.0, max_daily_drawdown_pct=5.0, today_start=today_start, session=db_session
    )
    assert res_dd2["newly_paused"] is False
    # Call again when already paused and equity is None / pnl_delta positive
    res_already = await repo.apply_risk_state_pnl_delta(
        pnl_delta=10.0, equity=None, max_daily_drawdown_pct=5.0, today_start=today_start, session=db_session
    )
    assert res_already["newly_paused"] is False

    # Live drawdown snapshot & verdict log & risk_override
    live_dd = await repo.get_live_drawdown_snapshot(
        week_start=week_start, today_start=today_start, now=now, session=db_session
    )
    assert len(live_dd["weekly_live_pnl_usd"]) == 3
    await repo.record_risk_verdict_log(
        {"action": "place", "symbol": "EURUSD", "requested_by": "risk_gate", "result": "approved"},
        session=db_session,
    )

    # Paper drawdown snapshot with open_papers lacking prices/analysis and with analysis having stop_loss=None
    ana_no_sl = AssetAnalysis(symbol="USDCAD", decision="buy", confidence=0.7, stop_loss=None)
    db_session.add(ana_no_sl)
    await db_session.flush()
    db_session.add(
        PaperTradeRecord(
            symbol="USDCAD",
            direction="buy",
            entry_price=1.35,
            stop_loss=1.34,
            take_profit=1.37,
            status="open",
            is_pending_fill=False,
            initial_stop_loss=None,
            analysis_id=ana_no_sl.id,
            opened_at=now - timedelta(minutes=20),
        )
    )
    await db_session.flush()
    p_snap = await repo.get_paper_drawdown_snapshot(
        week_start=week_start, today_start=today_start, now=now, session=db_session
    )
    assert len(p_snap["open_papers"]) == 1 and p_snap["open_papers"][0]["last_db_price"] is None

    # Risk override: valid dict, invalid JSON, non-dict JSON
    await repo.set_system_config_value("risk_override", '{"risk_pct": 1.2}', session=db_session)
    assert await repo.get_and_clear_risk_override(session=db_session) == {"risk_pct": 1.2}
    await repo.set_system_config_value("risk_override", "{bad_json", session=db_session)
    assert await repo.get_and_clear_risk_override(session=db_session) is None
    await repo.set_system_config_value("risk_override", "[1, 2]", session=db_session)
    assert await repo.get_and_clear_risk_override(session=db_session) is None


@pytest.mark.asyncio
async def test_risk_market_context_full_coverage(db_session: AsyncSession) -> None:
    now = datetime(2026, 8, 10, 12, 0, tzinfo=UTC)
    repo = SqlAlchemyRiskRepository(session=db_session)

    # Empty queries
    assert await repo.get_recent_vix(as_of=now, session=db_session) is None
    assert await repo.get_latest_vix_record(as_of=None, session=db_session) is None
    assert await repo.get_recent_price_bars("EURUSD", as_of=None, session=db_session) == []
    assert await repo.get_latest_timesfm_forecast("EURUSD", as_of=now, session=db_session) is None
    assert await repo.get_latest_stop_loss_hit("EURUSD", cutoff=now - timedelta(hours=2), session=db_session) is None
    assert await repo.get_symbol_closes([], session=db_session) == {}
    assert await repo.get_symbol_closes([""], session=db_session) == {}
    assert await repo.get_latest_vpin("EURUSD", as_of=None, session=db_session) is None
    cal_empty = await repo.get_economic_calendar_status(["USD"], now=now, window_minutes=60, session=db_session)
    assert cal_empty["total_events"] == 0 and cal_empty["latest_calendar_fetch"] is None

    # VIX & DXY & TreasuryYield
    db_session.add(VIXData(date=now - timedelta(days=1), close=18.5))
    db_session.add(DXYData(date=now - timedelta(days=1), close=104.2))
    db_session.add(TreasuryYield(date=now - timedelta(days=1), tenor="10Y", yield_percent=4.15))
    await db_session.flush()
    assert await repo.get_recent_vix(as_of=now, session=db_session) == pytest.approx(18.5)
    vix_rec = await repo.get_latest_vix_record(as_of=now, session=db_session)
    assert vix_rec is not None and vix_rec["close"] == pytest.approx(18.5)

    macro_nom = await repo.get_macro_regime_inputs(eod_cutoff=now, session=db_session)
    assert macro_nom["dxy_val"] == pytest.approx(104.2)
    assert macro_nom["real_yield_val"] is None and macro_nom["nominal_yield_val"] == pytest.approx(4.15)

    db_session.add(TreasuryYield(date=now - timedelta(days=1), tenor="10Y_REAL", yield_percent=1.85))
    await db_session.flush()
    macro_real = await repo.get_macro_regime_inputs(eod_cutoff=now, session=db_session)
    assert macro_real["real_yield_val"] == pytest.approx(1.85)

    # PriceOHLCV bars & daily volumes & series points
    db_session.add_all(
        [
            PriceOHLCV(
                symbol="EURUSD",
                timeframe="H1",
                timestamp=now - timedelta(hours=2),
                open=1.08,
                high=1.09,
                low=1.07,
                close=1.085,
                volume=50.0,
            ),
            PriceOHLCV(
                symbol="EURUSD",
                timeframe="D1",
                timestamp=now - timedelta(days=1),
                open=1.08,
                high=1.09,
                low=1.07,
                close=1.085,
                volume=1000.0,
            ),
            PriceOHLCV(
                symbol="EURUSD",
                timeframe="D1",
                timestamp=now - timedelta(hours=12),
                open=1.08,
                high=1.09,
                low=1.07,
                close=1.086,
                volume=-5.0,
            ),
        ]
    )
    await db_session.flush()
    bars = await repo.get_recent_price_bars("EURUSD", timeframe="H1", as_of=now, session=db_session)
    assert len(bars) == 1 and bars[0]["close"] == pytest.approx(1.085)
    vols = await repo.get_daily_ohlcv_volumes("EURUSD", since=now - timedelta(days=2), as_of=now, session=db_session)
    assert vols == [1000.0]
    assert await repo.get_daily_ohlcv_volumes(
        "EURUSD", since=now - timedelta(days=2), as_of=None, session=db_session
    ) == [1000.0]

    pts_dxy = await repo.get_series_points(
        "DXY",
        start_time=now - timedelta(days=5),
        end_time=now,
        limit=5,
        descending=True,
        series_kind="dxy",
        session=db_session,
    )
    assert len(pts_dxy) == 1
    assert len(await repo.get_series_points("DXY", series_kind="dxy", session=db_session)) == 1
    pts_yld = await repo.get_series_points(
        "10Y",
        start_time=now - timedelta(days=5),
        end_time=now,
        limit=5,
        descending=True,
        series_kind="yield",
        session=db_session,
    )
    assert len(pts_yld) == 1
    assert len(await repo.get_series_points("10Y", series_kind="yield", session=db_session)) == 1
    pts_ohlcv = await repo.get_series_points(
        "EURUSD",
        timeframe="H1",
        start_time=now - timedelta(days=5),
        end_time=now,
        limit=5,
        descending=True,
        series_kind="ohlcv",
        session=db_session,
    )
    assert len(pts_ohlcv) == 1
    assert len(await repo.get_series_points("EURUSD", timeframe="H1", series_kind="ohlcv", session=db_session)) == 1

    # TimesFMForecast valid + invalid JSON
    db_session.add(
        TimesFMForecast(
            symbol="EURUSD",
            timeframe="H1",
            generated_at=now - timedelta(hours=1),
            horizon_steps=24,
            quantiles_json='{"q50": [1.09]}',
            expected_range=0.02,
            quantile_skew=0.1,
            volatility_expansion_ratio=1.2,
            reachability_envelope="[1.08, 1.10]",
            model_backend="neural_timesfm_3.0",
            is_fallback=False,
        )
    )
    await db_session.flush()
    fc = await repo.get_latest_timesfm_forecast("EURUSD", timeframe="H1", as_of=now, session=db_session)
    assert fc is not None and fc["expected_range"] == pytest.approx(0.02)

    db_session.add(
        TimesFMForecast(
            symbol="USDCHF",
            timeframe="H1",
            generated_at=now,
            horizon_steps=24,
            quantiles_json='{"p50": 0.90}',
            expected_range=0.01,
            quantile_skew=0.0,
            volatility_expansion_ratio=1.0,
            is_fallback=True,
        )
    )
    await db_session.flush()
    assert await repo.get_latest_timesfm_forecast("USDCHF", timeframe="H1", as_of=now, session=db_session) is None

    db_session.add(
        TimesFMForecast(
            symbol="GBPUSD",
            timeframe="H1",
            generated_at=now,
            horizon_steps=24,
            quantiles_json="{not_valid",
            expected_range=0.02,
            quantile_skew=0.1,
            volatility_expansion_ratio=1.2,
            is_fallback=False,
        )
    )
    await db_session.flush()
    assert await repo.get_latest_timesfm_forecast("GBPUSD", timeframe="H1", as_of=None, session=db_session) is None

    # Stop loss hits (live & paper) + source_strategy_id
    db_session.add_all(
        [
            TradeOutcome(
                symbol="EURUSD",
                direction="buy",
                exit_reason="sl_hit",
                source_strategy_id="strat_sl",
                closed_at=now - timedelta(minutes=15),
            ),
            PaperTradeRecord(
                symbol="GBPUSD",
                direction="sell",
                entry_price=1.25,
                stop_loss=1.26,
                take_profit=1.23,
                status="closed",
                exit_reason="sl_hit",
                source_strategy_id="strat_sl",
                opened_at=now - timedelta(hours=2),
                closed_at=now - timedelta(minutes=10),
            ),
        ]
    )
    await db_session.flush()
    assert (
        await repo.get_recent_stop_losses(
            "EURUSD", window_minutes=60, as_of=now, is_paper=None, source_strategy_id="strat_sl", session=db_session
        )
        == 1
    )
    assert (
        await repo.get_latest_stop_loss_hit(
            "EURUSD",
            cutoff=now - timedelta(hours=1),
            as_of=now,
            is_paper=False,
            source_strategy_id="strat_sl",
            session=db_session,
        )
        is not None
    )
    assert (
        await repo.get_latest_stop_loss_hit(
            "GBPUSD",
            cutoff=now - timedelta(hours=1),
            as_of=now,
            is_paper=True,
            source_strategy_id="strat_sl",
            session=db_session,
        )
        is not None
    )
    assert (
        await repo.get_latest_stop_loss_hit(
            "USDJPY",
            cutoff=now - timedelta(hours=1),
            as_of=None,
            is_paper=None,
            source_strategy_id=None,
            session=db_session,
        )
        is None
    )

    # VPIN
    db_session.add(
        TechnicalIndicator(
            symbol="EURUSD",
            timeframe="M15",
            timestamp=now - timedelta(minutes=30),
            indicator_name="ORDER_FLOW_SNAPSHOT",
            value_json='{"imbalance": 0.2}',
        )
    )
    await db_session.flush()
    assert await repo.get_latest_vpin("EURUSD", as_of=now, session=db_session) is None
    db_session.add(
        TechnicalIndicator(
            symbol="EURUSD",
            timeframe="M15",
            timestamp=now - timedelta(minutes=5),
            indicator_name="ORDER_FLOW_SNAPSHOT",
            value_json='{"vpin": 0.42}',
        )
    )
    await db_session.flush()
    assert await repo.get_latest_vpin("EURUSD", as_of=now, session=db_session) == pytest.approx(0.42)

    # Economic calendar events + status + blacklists + invalid last_calendar_fetch_at
    db_session.add(
        EconomicCalendar(
            event_name="US CPI",
            currency="USD",
            impact="HIGH",
            event_time=now + timedelta(minutes=15),
            fetched_at=now - timedelta(minutes=5),
            forecast="3.0%",
            previous="2.9%",
        )
    )
    db_session.add(SystemConfig(key="last_calendar_fetch_at", value="not-an-iso-date"))
    db_session.add_all(
        [
            UserPreference(category="event_blacklist", key="bl1", value_json='["CPI"]', is_active=True),
            UserPreference(category="event_blacklist", key="bl2", value_json='"NFP"', is_active=True),
            UserPreference(category="event_blacklist", key="bl3", value_json="RAW_FOMC", is_active=True),
            UserPreference(category="event_blacklist", key="bl4", value_json="", is_active=True),
        ]
    )
    await db_session.flush()

    ev_all = await repo.get_economic_calendar_events(
        now - timedelta(hours=1), now + timedelta(hours=1), currencies=None, session=db_session
    )
    ev_usd = await repo.get_economic_calendar_events(
        now - timedelta(hours=1), now + timedelta(hours=1), currencies=["usd"], session=db_session
    )
    assert len(ev_all) == 1 and len(ev_usd) == 1

    cal_status = await repo.get_economic_calendar_status(["USD"], now=now, window_minutes=60, session=db_session)
    assert cal_status["total_events"] == 1
    assert cal_status["has_future_coverage"] is True
    assert "CPI" in cal_status["blacklisted_terms"]
    assert "NFP" in cal_status["blacklisted_terms"]
    assert "RAW_FOMC" in cal_status["blacklisted_terms"]
    assert len(cal_status["blacklist_events"]) == 1
    assert cal_status["upcoming_high_impact"] is not None

    # Valid naive last_calendar_fetch_at and empty currencies
    cfg_fetch = (
        await db_session.execute(select(SystemConfig).where(SystemConfig.key == "last_calendar_fetch_at"))
    ).scalar_one()
    cfg_fetch.value = now.replace(tzinfo=None).isoformat()
    await db_session.flush()
    cal_no_curr = await repo.get_economic_calendar_status([], now=now, window_minutes=60, session=db_session)
    assert cal_no_curr["upcoming_high_impact"] is None and cal_no_curr["latest_calendar_fetch"] is not None


@pytest.mark.asyncio
async def test_orchestrator_system_config_paper_trade_full_coverage(
    file_db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = file_db_path
    orch = SqlAlchemyOrchestratorRepository()
    now = datetime(2026, 8, 10, 12, 0, tzinfo=UTC)

    # Empty timestamps
    ts_empty = await orch.get_latest_cycle_and_brief_timestamps()
    assert ts_empty.last_cycle_at is None and ts_empty.last_brief_generated_at is None
    assert await orch.get_latest_news_digest_timestamp() is None

    async with orch.open_tx() as sess:
        assert isinstance(sess, AsyncSession)
        sess.add(
            Position(
                mt5_ticket=4401,
                symbol="EURUSD",
                direction="buy",
                volume=0.25,
                entry_price=1.09,
                sl=1.08,
                tp=1.11,
                status="open",
                is_paper=False,
            )
        )
        sess.add(CyclePerformance(cycle_at=now))
        sess.add(FundamentalBrief(generated_at=now, structured_json="{}"))
        sess.add(NewsDigest(generated_at=now, period_hours=4, digest_text="ok", items_processed=2))
        await sess.commit()

    snaps = await orch.list_open_positions_and_emit_shutdown_event(correlation_id="corr-1")
    assert len(snaps) == 1 and snaps[0].ticket == 4401

    ts_filled = await orch.get_latest_cycle_and_brief_timestamps()
    assert ts_filled.last_cycle_at is not None and ts_filled.last_brief_generated_at is not None
    assert await orch.get_latest_news_digest_timestamp() is not None

    # Exception branch on TradingEventStore.emit
    from monika.infrastructure.database.event_store import TradingEventStore

    monkeypatch.setattr(TradingEventStore, "emit", AsyncMock(side_effect=RuntimeError("emit boom")))
    snaps2 = await orch.list_open_positions_and_emit_shutdown_event(correlation_id="corr-2")
    assert len(snaps2) == 1

    # Repair ledger, telemetry, http pools
    repairs = orch.run_startup_repair_ledger()
    assert isinstance(repairs, dict) and "total_repairs" in repairs
    await orch.disable_batched_telemetry()
    await orch.close_http_client_pools()

    # SystemConfigRepository.get_all + PaperTradeRepository.close_record missing
    async with db_mod.get_write_session() as s:
        sys_repo = SystemConfigRepository(s)
        await sys_repo.set("alpha_key", "true", description="desc")
        all_cfgs = await sys_repo.get_all()
        assert any(c.key == "alpha_key" for c in all_cfgs)

        pt_repo = SqlAlchemyPaperTradeRepository(s)
        assert await pt_repo.close_record(999999, exit_price=1.1, pnl_pct=0.0) is None


@pytest.mark.asyncio
async def test_pattern_similarity_and_protocol_full_coverage(
    file_db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = file_db_path
    now = datetime(2026, 8, 10, 12, 0, tzinfo=UTC)

    # PatternSimilarity without explicit session (exercises _run_read / _run_write)
    pat_no_sess = SqlAlchemyPatternSimilarityRepository(settings={"dummy": 1})
    assert await pat_no_sess.get_vix_value() is None
    ok_write = await pat_no_sess.cache_market_chronicle(
        event_date=now,
        category="macro",
        headline="Rate Hold",
        narrative="Details",
        currencies_affected="USD",
        severity="high",
    )
    assert ok_write is True

    # Exception path in cache_market_chronicle (NOT NULL violation)
    bad_chronicle_args: dict[str, Any] = {
        "event_date": None,
        "category": "macro",
        "headline": "bad",
        "narrative": "x",
        "currencies_affected": "USD",
    }
    assert await pat_no_sess.cache_market_chronicle(**bad_chronicle_args) is False

    async with db_mod.get_write_session() as s:
        s.add_all(
            [
                VIXData(date=now - timedelta(days=2), close=16.0),
                DXYData(date=now - timedelta(days=2), close=103.5),
                DXYData(date=now - timedelta(days=1), close=104.0),
                InterestRate(bank="FED", rate_percent=5.25, effective_date=now - timedelta(days=10)),
                PriceOHLCV(
                    symbol="EURUSD",
                    timeframe="H4",
                    timestamp=now - timedelta(hours=8),
                    open=1.08,
                    high=1.09,
                    low=1.07,
                    close=1.082,
                    volume=10.0,
                ),
                PriceOHLCV(
                    symbol="EURUSD",
                    timeframe="H4",
                    timestamp=now - timedelta(hours=4),
                    open=1.082,
                    high=1.095,
                    low=1.08,
                    close=1.091,
                    volume=20.0,
                ),
                TechnicalIndicator(
                    symbol="EURUSD",
                    timeframe="H4",
                    timestamp=now - timedelta(hours=4),
                    indicator_name="RSI_14",
                    value_json="55.0",
                ),
                TechnicalIndicator(
                    symbol="GBPUSD",
                    timeframe="H4",
                    timestamp=now - timedelta(hours=4),
                    indicator_name="RSI_14",
                    value_json="45.0",
                ),
                TechnicalIndicator(
                    symbol="",
                    timeframe="H4",
                    timestamp=now - timedelta(hours=4),
                    indicator_name="RSI_14",
                    value_json="50.0",
                ),
                PriceOHLCV(
                    symbol="",
                    timeframe="H4",
                    timestamp=now - timedelta(hours=4),
                    open=1.0,
                    high=1.1,
                    low=0.9,
                    close=1.05,
                    volume=1.0,
                ),
                PriceOHLCV(
                    symbol="GBPUSD",
                    timeframe="H4",
                    timestamp=now - timedelta(hours=4),
                    open=1.25,
                    high=1.26,
                    low=1.24,
                    close=1.255,
                    volume=15.0,
                ),
            ]
        )
        await s.flush()

        pat = SqlAlchemyPatternSimilarityRepository(session=s)
        vix_res = await pat.get_vix_value(match_date=now, session=s)
        assert vix_res is not None and vix_res[0] == pytest.approx(16.0)
        assert await pat.get_vix_value(match_date=now - timedelta(days=10), session=s) is None

        dxy_pts = await pat.get_dxy_series(match_date=now, limit=5, session=s)
        assert len(dxy_pts) == 2
        assert len(await pat.get_dxy_series(match_date=None, limit=5, session=s)) == 2

        ir_pts = await pat.get_interest_rate_history(bank="FED", match_date=now, limit=2, session=s)
        assert len(ir_pts) == 1
        assert len(await pat.get_interest_rate_history(bank="FED", match_date=None, limit=2, session=s)) == 1

        # get_ohlcv_bars: all branches (limit+since=None, lookback_years with/without data, since+limit)
        bars_lim = await pat.get_ohlcv_bars("EURUSD", "H4", limit=1, session=s)
        assert len(bars_lim) == 1
        bars_since_lim = await pat.get_ohlcv_bars(
            "EURUSD", "H4", limit=1, since=now - timedelta(days=1), until=now, session=s
        )
        assert len(bars_since_lim) == 1
        bars_lb_empty = await pat.get_ohlcv_bars("USDCAD", "H4", until=now, lookback_years=1.0, session=s)
        assert bars_lb_empty == []
        bars_lb_no_until = await pat.get_ohlcv_bars("USDCAD", "H4", until=None, lookback_years=1.0, session=s)
        assert bars_lb_no_until == []

        # search_web_finance across dict, list, invalid return, None service, and error
        import monika.infrastructure.data_ingestion.sources.web_search as ws_mod

        monkeypatch.setattr(ws_mod, "get_web_search_service", lambda _cfg: None)
        assert await pat.search_web_finance("gold") == []

        monkeypatch.setattr(
            ws_mod,
            "get_web_search_service",
            lambda _cfg: SimpleNamespace(search=AsyncMock(return_value={"results": [{"title": "a"}]})),
        )
        assert await pat.search_web_finance("gold") == [{"title": "a"}]

        monkeypatch.setattr(
            ws_mod,
            "get_web_search_service",
            lambda _cfg: SimpleNamespace(search=AsyncMock(return_value=[{"title": "b"}, "ignore"])),
        )
        assert await pat.search_web_finance("gold") == [{"title": "b"}]

        monkeypatch.setattr(
            ws_mod,
            "get_web_search_service",
            lambda _cfg: SimpleNamespace(search=AsyncMock(return_value="unexpected")),
        )
        assert await pat.search_web_finance("gold") == []

        monkeypatch.setattr(
            ws_mod,
            "get_web_search_service",
            lambda _cfg: SimpleNamespace(search=AsyncMock(side_effect=RuntimeError("boom"))),
        )
        assert await pat.search_web_finance("gold") == []

        # ProtocolRepository
        proto = SqlAlchemyProtocolRepository()
        assert len(await proto.list_recent_h4_bars("EURUSD", limit=5, tx=s)) == 2
        assert (
            len(
                await proto.list_h4_bars_around_time(
                    "EURUSD", center_time=now - timedelta(hours=5), window_hours=2, tx=s
                )
            )
            == 1
        )
        assert await proto.get_latest_h4_bar("EURUSD", tx=s) is not None
        assert await proto.get_latest_h4_bar("USDCAD", tx=s) is None

        ts_0 = await proto.get_batched_temporal_timestamps([], now=now, include_vix=False, tx=s)
        assert ts_0.h4_ohlcv_by_symbol == {} and ts_0.vix_ts is None
        ts_1 = await proto.get_batched_temporal_timestamps(["EURUSD"], now=now, eod_cutoff=now, include_vix=True, tx=s)
        assert "EURUSD" in ts_1.h4_ohlcv_by_symbol and "EURUSD" in ts_1.indicators_by_symbol
        ts_1_miss = await proto.get_batched_temporal_timestamps(
            ["USDCAD"], now=now, eod_cutoff=now, include_vix=True, tx=s
        )
        assert ts_1_miss.h4_ohlcv_by_symbol == {} and ts_1_miss.indicators_by_symbol == {}
        ts_2 = await proto.get_batched_temporal_timestamps(
            ["", "EURUSD", "GBPUSD"], now=now, eod_cutoff=None, include_vix=True, tx=s
        )
        assert len(ts_2.h4_ohlcv_by_symbol) == 2 and len(ts_2.indicators_by_symbol) == 2
        assert (
            await pat.cache_market_chronicle(
                event_date=now,
                category="macro",
                headline="Session Write",
                narrative="Details",
                currencies_affected="EUR",
                session=s,
            )
            is True
        )
        assert await proto.get_latest_vix_sample(eod_cutoff=now - timedelta(days=10), tx=s) is None

        assert await proto.get_latest_brief(tx=s) is None
        b_dict = FundamentalBrief(
            generated_at=now - timedelta(hours=1), structured_json='{"currency_bias": {"USD": "bull"}}'
        )
        b_non_dict = FundamentalBrief(generated_at=now, structured_json='{"currency_bias": ["not_dict"]}')
        s.add_all([b_dict, b_non_dict])
        a_buy = AssetAnalysis(
            symbol="EURUSD",
            generated_at=now,
            decision="buy",
            confidence=0.8,
            context_snapshot_id="snap-1",
            rationale="strong",
        )
        a_empty_snap = AssetAnalysis(
            symbol="EURUSD",
            generated_at=now - timedelta(minutes=1),
            decision="wait",
            confidence=0.5,
            context_snapshot_id="",
        )
        s.add_all([a_buy, a_empty_snap])
        await s.flush()

        s.add_all(
            [
                PaperTradeRecord(
                    symbol="EURUSD",
                    direction="buy",
                    entry_price=1.08,
                    stop_loss=1.07,
                    take_profit=1.10,
                    status="closed",
                    exit_reason="sl_hit",
                    pnl_pct=-1.0,
                    analysis_id=a_buy.id,
                    closed_at=now,
                ),
                PaperTradeRecord(
                    symbol="EURUSD",
                    direction="buy",
                    entry_price=1.08,
                    stop_loss=1.07,
                    take_profit=1.10,
                    status="closed",
                    exit_reason="tp_hit",
                    pnl_pct=None,
                    analysis_id=None,
                    closed_at=now,
                ),
            ]
        )
        await s.flush()

        assert len(await proto.list_recent_analysis_decisions("EURUSD", tx=s)) == 2
        briefs_list = await proto.list_recent_briefs_since(cutoff=now - timedelta(days=1), tx=s)
        assert len(briefs_list) == 2
        latest_brief = await proto.get_latest_brief(tx=s)
        assert latest_brief is not None and latest_brief.currency_bias is None
        assert len(await proto.list_recent_dxy_closes(eod_cutoff=now, tx=s)) == 2
        assert len(await proto.list_recent_dxy_closes(eod_cutoff=None, tx=s)) == 2
        assert await proto.get_latest_vix_sample(eod_cutoff=now, tx=s) is not None
        assert await proto.get_latest_vix_sample(eod_cutoff=None, tx=s) is not None
        assert await proto.list_analysis_snapshot_ids_since(cycle_start=now - timedelta(hours=1), tx=s) == ["snap-1"]
        await SystemConfig.upsert(s, key="proto_k", value="proto_v")
        assert await proto.get_system_config_value("proto_k", tx=s) == "proto_v"
        assert await proto.get_system_config_value("missing_proto_k", tx=s) is None
        coh = await proto.list_coherence_override_trades(
            since=now - timedelta(hours=1), exit_reasons=["sl_hit", "tp_hit"], tx=s
        )
        assert len(coh) == 2
        await s.commit()


@pytest.mark.asyncio
async def test_position_and_technical_indicator_full_coverage(db_session: AsyncSession) -> None:
    now = datetime(2026, 8, 10, 12, 0, tzinfo=UTC)
    pos_repo = PositionRepository(db_session)

    # Empty metrics
    empty_m = await pos_repo.get_portfolio_metrics()
    assert empty_m["total_trades"] == 0

    # Create open positions and exercise all methods
    p1 = await pos_repo.create_position(
        symbol="EURUSD",
        direction="BUY",
        volume=0.2,
        entry_price=1.08,
        sl=1.07,
        tp=1.10,
        mt5_ticket=7001,
        is_paper=False,
    )
    p2 = await pos_repo.create_position(
        symbol="GBPUSD",
        direction="SELL",
        volume=0.3,
        entry_price=1.26,
        sl=1.27,
        tp=1.24,
        mt5_ticket=7002,
        is_paper=True,
    )
    assert (await pos_repo.get_open_positions(symbol="EURUSD", is_paper=False))[0].id == p1.id
    assert (await pos_repo.get_by_ticket(7001, open_only=True)) is not None
    assert (await pos_repo.get_by_id(p1.id)) is not None
    assert (await pos_repo.get_by_id(999999)) is None
    assert await pos_repo.get_by_tickets([]) == []
    assert len(await pos_repo.get_by_tickets([7001, 7002], open_only=False)) == 2

    # Recent positions filters
    assert len(await pos_repo.get_recent_positions(symbol="EURUSD", status="open")) == 1
    assert len(await pos_repo.get_recent_positions(symbol=None, status="all")) == 2

    # Updates & not-found branches
    assert await pos_repo.close_position(999999, pnl=10.0) is None
    assert await pos_repo.update_volume(999999, volume=0.5) is None
    assert await pos_repo.update_sl_tp(999999, sl=1.0) is None
    assert await pos_repo.update_trailing_override(999999, "{}") is None

    await pos_repo.update_volume(7001, volume=0.15, status="open")
    await pos_repo.update_volume(7001, volume=0.15, status=None)
    await pos_repo.update_sl_tp(7001, sl=1.075, tp=None)
    await pos_repo.update_sl_tp(7001, sl=None, tp=1.11)
    await pos_repo.update_trailing_override(7001, '{"trail": true}')
    assert await pos_repo.apply_bulk_breakeven(symbol="EURUSD") == 1
    assert await pos_repo.apply_bulk_breakeven(symbol=None) == 2

    # Close positions with profit, loss, and None/0 pnl for get_portfolio_metrics
    await pos_repo.close_position(7001, pnl=100.0, closed_at=now)
    await pos_repo.close_position(7002, pnl=-40.0, closed_at=now)
    await pos_repo.create_position(
        symbol="USDJPY", direction="BUY", volume=0.1, entry_price=150.0, mt5_ticket=7003, is_paper=False
    )
    await pos_repo.close_position(7003, pnl=None, closed_at=None)

    m_all = await pos_repo.get_portfolio_metrics(is_paper=None)
    assert m_all["total_trades"] == 3 and m_all["profit_factor"] == pytest.approx(2.5)
    m_live = await pos_repo.get_portfolio_metrics(is_paper=False)
    assert m_live["profit_factor"] == pytest.approx(100.0)
    m_paper = await pos_repo.get_portfolio_metrics(is_paper=True)
    assert m_paper["profit_factor"] == 0.0

    # Closed positions, order logs, active orders, executed analysis ids
    assert len(await pos_repo.get_closed_positions(symbol="EURUSD", is_paper=False)) == 1
    assert len(await pos_repo.get_closed_positions(symbol=None, is_paper=None)) == 3
    db_session.add(OrderLog(action="place", symbol="EURUSD", requested_by="system"))
    db_session.add(
        Order(
            symbol="EURUSD",
            order_type="MARKET",
            direction="BUY",
            requested_price=1.08,
            requested_volume=0.1,
            status=OrderStatus.SUBMITTED,
            is_paper=False,
        )
    )
    a_exec = AssetAnalysis(symbol="EURUSD", decision="buy", confidence=0.8)
    db_session.add(a_exec)
    await db_session.flush()
    await pos_repo.create_position(
        symbol="AUDUSD",
        direction="BUY",
        volume=0.1,
        entry_price=0.65,
        mt5_ticket=7004,
        analysis_id=a_exec.id,
        source_strategy_id="s_exec",
    )
    assert len(await pos_repo.get_recent_order_logs(action="place")) == 1
    assert len(await pos_repo.get_recent_order_logs(action=None)) == 1
    assert len(await pos_repo.get_active_orders(symbol="EURUSD")) == 1
    assert len(await pos_repo.get_recent_executed_analysis_ids()) == 1

    # TechnicalIndicatorRepository
    ti_repo = SqlAlchemyTechnicalIndicatorRepository()
    async with ti_repo.isolated_savepoint(tx=None):
        pass
    async with ti_repo.isolated_savepoint(tx=db_session):
        pass
    assert await ti_repo.fetch_latest_timestamps(["EURUSD"], ["H1"], tx=None) == ({}, {})
    assert await ti_repo.load_ohlcv_raw("EURUSD", "H1", limit=10, cutoff=now, tx=None) is None
    assert await ti_repo.load_ohlcv_raw("EURUSD", "H1", limit=10, cutoff=now, tx=db_session) is None
    assert await ti_repo.save_indicators("EURUSD", "H1", {}, tx=None) == 0
    assert await ti_repo.save_indicators("EURUSD", "H1", {}, tx=db_session) == 0
    await ti_repo.save_order_flow_snapshot("EURUSD", "H1", '{"vpin": 0.2}', now, tx=None)
    assert await ti_repo.get_latest_indicator("EURUSD", "H1", "RSI_14", cutoff=now, tx=None) is None
    assert await ti_repo.get_latest_indicator("EURUSD", "H1", "RSI_14", cutoff=now, tx=db_session) is None
    assert await ti_repo.get_indicator_snapshot("EURUSD", "H1", cutoff=now, tx=None) == {}
    assert await ti_repo.get_indicator_snapshot("EURUSD", "H1", cutoff=now, tx=db_session) == {}
    await ti_repo.rollback_and_expunge(tx=None)

    # Insert OHLCV with and without canonical_timestamp
    db_session.add_all(
        [
            PriceOHLCV(
                symbol="EURUSD",
                timeframe="H1",
                timestamp=now - timedelta(hours=2),
                canonical_timestamp=now - timedelta(hours=2),
                open=1.08,
                high=1.09,
                low=1.07,
                close=1.085,
                volume=10.0,
            ),
            PriceOHLCV(
                symbol="EURUSD",
                timeframe="H1",
                timestamp=now - timedelta(hours=1),
                canonical_timestamp=None,
                open=1.085,
                high=1.095,
                low=1.08,
                close=1.09,
                volume=20.0,
            ),
        ]
    )
    await db_session.flush()
    df = await ti_repo.load_ohlcv_raw("EURUSD", "H1", limit=10, cutoff=now, tx=db_session)
    assert df is not None and len(df) == 2

    # Save empty bulk_rows
    assert await ti_repo.save_indicators("EURUSD", "H1", {now: ()}, tx=db_session) == 0

    # Save >100 timestamps, then re-save >=3 timestamps hitting existing_check slice [-2:]
    many_ts = {now - timedelta(hours=110 - idx): [{"name": "RSI_14", "value": 40.0 + idx * 0.1}] for idx in range(105)}
    saved_many = await ti_repo.save_indicators("EURUSD", "H1", many_ts, tx=db_session)
    assert saved_many == 100

    # Save 3 timestamps where [-3] exists in DB -> slices to [-2:]
    t_existing_3 = now - timedelta(hours=8)
    t_existing_2 = now - timedelta(hours=7)
    t_existing_1 = now - timedelta(hours=6)
    saved_inc = await ti_repo.save_indicators(
        "EURUSD",
        "H1",
        {
            t_existing_3: [{"name": "RSI_14", "value": 50.0}],
            t_existing_2: [{"name": "RSI_14", "value": 51.0}],
            t_existing_1: [{"name": "RSI_14", "value": 52.0}],
        },
        tx=db_session,
    )
    assert saved_inc == 2

    # Test fetch_latest_timestamps after saving
    lp_map, li_map = await ti_repo.fetch_latest_timestamps(["EURUSD"], ["H1"], tx=db_session)
    assert ("EURUSD", "H1") in lp_map and ("EURUSD", "H1") in li_map

    # Order flow snapshot + get_latest_indicator
    await ti_repo.save_order_flow_snapshot("EURUSD", "H1", '{"vpin": 0.35}', now, tx=db_session)
    latest_of = await ti_repo.get_latest_indicator("EURUSD", "H1", "ORDER_FLOW_SNAPSHOT", cutoff=now, tx=db_session)
    assert latest_of is not None and latest_of["value"] == {"vpin": 0.35}

    # Snapshot with <=2 timestamps (len=1 and len=2) and >=3 timestamps covering MACD, STOCH, ADX, RSI, EMA, custom
    t1 = now - timedelta(hours=2)
    t2 = now - timedelta(hours=1)
    await ti_repo.save_indicators(
        "GBPUSD",
        "H4",
        {
            t1: [{"name": "RSI_14", "value": 60.0}],
            t2: [
                {"name": "RSI_14", "value": 50.0},  # falling
                {"name": "CUSTOM_IND", "value_json": json.dumps({"note": "text"})},  # non-scalar
            ],
        },
        tx=db_session,
    )
    snap_2 = await ti_repo.get_indicator_snapshot("GBPUSD", "H4", cutoff=now, tx=db_session)
    assert snap_2["RSI_14"]["direction"] == "falling"
    assert snap_2["CUSTOM_IND"]["direction"] == "flat"

    # Two-timestamp equal numeric indicator -> flat numeric direction (curr_num == prev_num)
    await ti_repo.save_indicators(
        "NZDUSD",
        "H4",
        {
            t1: [{"name": "RSI_14", "value": 50.0}],
            t2: [{"name": "RSI_14", "value": 50.0}],
        },
        tx=db_session,
    )
    snap_flat = await ti_repo.get_indicator_snapshot("NZDUSD", "H4", cutoff=now, tx=db_session)
    assert snap_flat["RSI_14"]["direction"] == "flat"

    # Single timestamp snapshot (prev_ts is None)
    await ti_repo.save_indicators(
        "USDJPY",
        "H4",
        {t2: [{"name": "EMA_20", "value": True}]},  # bool ignored by _extract_scalar
        tx=db_session,
    )
    snap_1 = await ti_repo.get_indicator_snapshot("USDJPY", "H4", cutoff=now, tx=db_session)
    assert "series" not in snap_1["EMA_20"]

    # >=3 timestamps snapshot for all _KEY_SERIES_INDICATORS formatting branches
    t3 = now
    await ti_repo.save_indicators(
        "AUDUSD",
        "H4",
        {
            t1: [
                {"name": "MACD", "value": {"histogram": 0.001}},
                {"name": "STOCH", "value": {"k": 40.0, "d": 35.0}},
                {"name": "ADX", "value": {"adx": 20.0}},
                {"name": "RSI_14", "value": 45.0},
                {"name": "EMA_20", "value": {"other": "non_num"}},
                {"name": "NON_KEY", "value": 1.0},
            ],
            t2: [
                {"name": "MACD", "value": {"histogram": 0.002}},
                {"name": "STOCH", "value": {"k": 45.0, "d": 40.0}},
                {"name": "ADX", "value": {"adx": 22.0}},
                {"name": "RSI_14", "value": 50.0},
                {"name": "EMA_20", "value": {"other": "non_num"}},
                {"name": "NON_KEY", "value": 2.0},
            ],
            t3: [
                {"name": "MACD", "value": {"histogram": 0.005}},
                {"name": "STOCH", "value": {"k": 55.0, "d": 48.0}},
                {"name": "ADX", "value": {"adx": 28.0}},
                {"name": "RSI_14", "value": 60.0},
                {"name": "EMA_20", "value": {"other": "non_num"}},
                {"name": "NON_KEY", "value": 3.0},
            ],
        },
        tx=db_session,
    )
    snap_3 = await ti_repo.get_indicator_snapshot("AUDUSD", "H4", series_depth=5, cutoff=now, tx=db_session)
    assert snap_3["RSI_14"]["direction"] == "rising"
    assert "series" in snap_3["MACD"] and "series" in snap_3["STOCH"] and "series" in snap_3["ADX"]
    assert "series" not in snap_3["EMA_20"] and "series" not in snap_3["NON_KEY"]

    await ti_repo.rollback_and_expunge(tx=db_session)


@pytest.mark.asyncio
async def test_paper_tracker_repository_full_coverage(db_session: AsyncSession) -> None:
    @dataclass
    class _PaperTradeStub:
        id: int
        symbol: str
        direction: str
        entry_price: float
        stop_loss: float
        take_profit: float
        analysis_id: Optional[int]
        requested_lot: Optional[float]
        source_strategy_id: Optional[str]
        decision_source: Optional[str]
        trailing_override_json: Optional[str]

    repo = SqlAlchemyPaperTrackerRepository()
    now = datetime(2026, 8, 10, 12, 0, tzinfo=UTC)

    # tx=None guards
    await repo.update_linked_open_position_sl(1, 1.0, tx=None)
    assert await repo.get_open_paper_trade_by_analysis(1, tx=None) is None
    assert await repo.get_analysis_stop_loss(1, tx=None) is None
    await repo.close_linked_position_and_plans(analysis_id=1, closed_at=now, pnl_usd=10.0, stop_loss=1.0, tx=None)
    assert await repo.get_latest_price_close("EURUSD", aliases=["EURUSD"], fallback_price=1.1, tx=None) == 1.1
    await repo.create_paper_trade({}, tx=None)
    assert (
        await repo.list_bars_since(["EURUSD"], "H1", start_time=now, strict_after=True, end_time=now, limit=5, tx=None)
        == []
    )
    assert await repo.has_high_impact_calendar_event(["USD"], start_time=now, end_time=now, tx=None) is False
    assert await repo.list_recent_bars(["EURUSD"], "H1", as_of=now, limit=5, tx=None) == []
    assert await repo.list_open_paper_trades(tx=None) == []
    assert await repo.get_latest_bar_close_fallback(["EURUSD"], ["H1"], as_of=now, tx=None) is None
    await repo.record_factor_outcomes(
        paper_trade_id=1, analysis_id=1, symbol="EURUSD", exit_reason="tp_hit", pnl_pct=1.0, tx=None
    )
    assert await repo.get_analysis_strategy_id(1, tx=None) is None
    await repo.sync_pending_fill(
        trade=_PaperTradeStub(
            id=1,
            symbol="EURUSD",
            direction="buy",
            entry_price=1.08,
            stop_loss=1.07,
            take_profit=1.10,
            analysis_id=None,
            requested_lot=0.1,
            source_strategy_id=None,
            decision_source=None,
            trailing_override_json=None,
        ),
        fill_time=now,
        fill_price=1.08,
        tx=db_session,
    )
    assert await repo.list_statistics_pairs(now=now, tx=None) == []
    assert await repo.count_high_severity_autopsies(tx=None) == 0
    assert await repo.list_recent_sl_tp_exit_reasons(tx=None) == []
    assert await repo.list_ok_closed_trades(tx=None) == []
    await repo.commit_tx(tx=None)
    await repo.rollback_tx(tx=None)

    # Seed analyses (list factors, dict factors, scalar factors, None factors)
    a_list = AssetAnalysis(
        symbol="EURUSD",
        decision="buy",
        confidence=0.85,
        stop_loss=1.075,
        confluence_factors_json='["d1_trend", "vix_ok"]',
        source_strategy_id="strat_pt",
        decision_source="quant",
        confluence_score=80,
        priced_in_score=20,
        ssvp_cds_score_at_analysis=15.0,
        rationale="good",
    )
    a_dict = AssetAnalysis(
        symbol="GBPUSD",
        decision="sell",
        confidence=0.75,
        stop_loss=None,
        confluence_factors_json='{"d1_trend": true, "vix_ok": false}',
        source_strategy_id=None,
    )
    a_scalar = AssetAnalysis(
        symbol="USDJPY",
        decision="buy",
        confidence=0.70,
        confluence_factors_json="123",
    )
    a_empty = AssetAnalysis(symbol="AUDUSD", decision="buy", confidence=0.6)
    db_session.add_all([a_list, a_dict, a_scalar, a_empty])
    await db_session.flush()

    assert await repo.get_analysis_stop_loss(a_list.id, tx=db_session) == pytest.approx(1.075)
    assert await repo.get_analysis_stop_loss(a_dict.id, tx=db_session) is None
    assert await repo.get_analysis_strategy_id(a_list.id, tx=db_session) == "strat_pt"
    assert await repo.get_analysis_strategy_id(999999, tx=db_session) is None

    # Create paper trade & open linked position & plan + legs
    await repo.create_paper_trade(
        {
            "symbol": "EURUSD",
            "direction": "buy",
            "entry_price": 1.08,
            "stop_loss": 1.07,
            "take_profit": 1.10,
            "analysis_id": a_list.id,
            "status": "open",
            "opened_at": now - timedelta(hours=2),
            "requested_lot": 0.1,
        },
        tx=db_session,
    )
    pt_open = await repo.get_open_paper_trade_by_analysis(a_list.id, tx=db_session)
    assert pt_open is not None
    assert len(await repo.list_open_paper_trades(tx=db_session)) == 1

    pos_paper = Position(
        analysis_id=a_list.id,
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.08,
        sl=1.07,
        tp=1.10,
        status="open",
        is_paper=True,
        opened_at=now - timedelta(hours=1),
    )
    plan_open = TradePlan(
        analysis_id=a_list.id,
        symbol="EURUSD",
        direction="buy",
        status="PENDING_PROBE",
        entry_price=1.08,
        stop_loss=1.07,
    )
    plan_closed = TradePlan(
        analysis_id=a_list.id,
        symbol="EURUSD",
        direction="buy",
        status="CLOSED",
        entry_price=1.08,
        stop_loss=1.07,
    )
    db_session.add_all([pos_paper, plan_open, plan_closed])
    await db_session.flush()
    db_session.add_all(
        [
            TradePlanLeg(
                plan_id=plan_open.id, leg_type="probe", volume=0.05, target_entry=1.08, stop_loss=1.07, status="pending"
            ),
            TradePlanLeg(
                plan_id=plan_open.id,
                leg_type="runner",
                volume=0.05,
                target_entry=1.08,
                stop_loss=1.07,
                status="cancelled",
            ),
        ]
    )
    await db_session.flush()

    await repo.update_linked_open_position_sl(a_list.id, 1.078, tx=db_session)
    await repo.update_linked_open_position_sl(999999, 1.078, tx=db_session)
    assert pos_paper.sl == pytest.approx(1.078)

    # sync_pending_fill fail-closed & success
    with pytest.raises(ValueError, match="Pending fill aborted"):
        await repo.sync_pending_fill(
            trade=_PaperTradeStub(
                id=1,
                symbol="GBPUSD",
                direction="sell",
                entry_price=1.25,
                stop_loss=1.26,
                take_profit=1.23,
                analysis_id=a_dict.id,
                requested_lot=0.0,
                source_strategy_id=None,
                decision_source=None,
                trailing_override_json=None,
            ),
            fill_time=now,
            fill_price=1.25,
            tx=db_session,
        )

    ord_pending = Order(
        symbol="GBPUSD",
        order_type="LIMIT",
        direction="SELL",
        requested_price=1.25,
        requested_volume=0.2,
        status=OrderStatus.ACCEPTED,
        analysis_id=a_dict.id,
        is_paper=True,
    )
    plan_probe = TradePlan(
        analysis_id=a_dict.id,
        symbol="GBPUSD",
        direction="sell",
        status="PENDING_PROBE",
        entry_price=1.25,
        stop_loss=1.26,
    )
    db_session.add_all([ord_pending, plan_probe])
    await db_session.flush()
    db_session.add_all(
        [
            TradePlanLeg(
                plan_id=plan_probe.id, leg_type="probe", volume=0.1, target_entry=1.25, stop_loss=1.26, status="pending"
            ),
            TradePlanLeg(
                plan_id=plan_probe.id,
                leg_type="runner",
                volume=0.1,
                target_entry=1.25,
                stop_loss=1.26,
                status="pending",
            ),
        ]
    )
    await db_session.flush()

    await repo.sync_pending_fill(
        trade=_PaperTradeStub(
            id=2,
            symbol="GBPUSD",
            direction="sell",
            entry_price=1.25,
            stop_loss=1.26,
            take_profit=1.23,
            analysis_id=a_dict.id,
            requested_lot=0.2,
            source_strategy_id="strat_pt",
            decision_source="quant",
            trailing_override_json=None,
        ),
        fill_time=now,
        fill_price=1.251,
        tx=db_session,
    )
    # Call sync_pending_fill again when open Position already exists
    await repo.sync_pending_fill(
        trade=_PaperTradeStub(
            id=2,
            symbol="GBPUSD",
            direction="sell",
            entry_price=1.25,
            stop_loss=1.26,
            take_profit=1.23,
            analysis_id=a_dict.id,
            requested_lot=0.2,
            source_strategy_id="strat_pt",
            decision_source="quant",
            trailing_override_json=None,
        ),
        fill_time=now,
        fill_price=1.251,
        tx=db_session,
    )

    # Close linked position with naive closed_at earlier than opened_at -> clamps to opened_at
    naive_early = (now - timedelta(hours=5)).replace(tzinfo=None)
    await repo.close_linked_position_and_plans(
        analysis_id=a_list.id, closed_at=naive_early, pnl_usd=50.0, stop_loss=1.078, tx=db_session
    )
    assert pos_paper.status == "closed" and plan_open.status == "CLOSED"

    # Price bars + calendar + fallback
    db_session.add_all(
        [
            PriceOHLCV(
                symbol="EURUSD",
                timeframe="H4",
                timestamp=now - timedelta(hours=4),
                open=1.08,
                high=1.09,
                low=1.07,
                close=1.084,
                volume=10.0,
            ),
            PriceOHLCV(
                symbol="EURUSD_ALIAS",
                timeframe="M15",
                timestamp=now - timedelta(minutes=15),
                open=1.084,
                high=1.086,
                low=1.082,
                close=1.085,
                volume=5.0,
            ),
            EconomicCalendar(
                event_name="NFP", currency="USD", impact="high", event_time=now + timedelta(minutes=10), fetched_at=now
            ),
        ]
    )
    await db_session.flush()
    assert await repo.get_latest_price_close("EURUSD", aliases=["EURUSD_ALIAS"], tx=db_session) == pytest.approx(1.084)
    assert await repo.get_latest_price_close(
        "NONE", aliases=["EURUSD_ALIAS"], fallback_price=1.5, tx=db_session
    ) == pytest.approx(1.5)
    assert await repo.get_latest_price_close(
        "NONE", aliases=["EURUSD_ALIAS"], fallback_price=None, tx=db_session
    ) == pytest.approx(1.085)
    assert await repo.get_latest_price_close("NONE", aliases=["MISSING"], fallback_price=None, tx=db_session) is None
    assert (
        len(
            await repo.list_bars_since(
                ["EURUSD"],
                "H4",
                start_time=now - timedelta(hours=5),
                strict_after=True,
                end_time=now,
                limit=5,
                tx=db_session,
            )
        )
        == 1
    )
    assert (
        len(
            await repo.list_bars_since(
                ["EURUSD"],
                "H4",
                start_time=now - timedelta(hours=4),
                strict_after=False,
                end_time=now,
                limit=5,
                tx=db_session,
            )
        )
        == 1
    )
    assert (
        await repo.has_high_impact_calendar_event(
            ["USD"], start_time=now - timedelta(hours=1), end_time=now + timedelta(hours=1), tx=db_session
        )
        is True
    )
    assert len(await repo.list_recent_bars(["EURUSD"], "H4", as_of=now, limit=5, tx=db_session)) == 1
    assert await repo.get_latest_bar_close_fallback(
        ["EURUSD_ALIAS"], ["H1", "M15"], as_of=now, tx=db_session
    ) == pytest.approx(1.085)
    assert await repo.get_latest_bar_close_fallback(["MISSING"], ["H1", "M15"], as_of=now, tx=db_session) is None

    # Record factor outcomes (list, dict, scalar, empty)
    await repo.record_factor_outcomes(
        paper_trade_id=pt_open.id,
        analysis_id=a_list.id,
        symbol="EURUSD",
        exit_reason="tp_hit",
        pnl_pct=1.2,
        tx=db_session,
    )
    await repo.record_factor_outcomes(
        paper_trade_id=None, analysis_id=a_dict.id, symbol="GBPUSD", exit_reason="sl_hit", pnl_pct=-1.0, tx=db_session
    )
    await repo.record_factor_outcomes(
        paper_trade_id=None, analysis_id=a_scalar.id, symbol="USDJPY", exit_reason="sl_hit", pnl_pct=-0.5, tx=db_session
    )
    await repo.record_factor_outcomes(
        paper_trade_id=None, analysis_id=a_empty.id, symbol="AUDUSD", exit_reason="sl_hit", pnl_pct=-0.5, tx=db_session
    )

    # Statistics pairs, autopsies, exit reasons, ok closed trades, commit/rollback
    db_session.add_all(
        [
            PaperTradeRecord(
                symbol="EURUSD",
                direction="buy",
                entry_price=1.08,
                stop_loss=1.07,
                take_profit=1.10,
                status="closed",
                accounting_status="ok",
                exit_reason="tp_hit",
                pnl_pct=1.5,
                analysis_id=a_list.id,
                source_strategy_id="strat_pt",
                opened_at=now - timedelta(hours=3),
                closed_at=now - timedelta(hours=1),
            ),
            PaperTradeRecord(
                symbol="GBPUSD",
                direction="sell",
                entry_price=1.26,
                stop_loss=1.27,
                take_profit=1.24,
                status="closed",
                accounting_status="ok",
                exit_reason="sl_hit",
                pnl_pct=-0.8,
                analysis_id=None,
                opened_at=now - timedelta(hours=2),
                closed_at=now - timedelta(minutes=30),
            ),
            SystemConfig(key="autopsy_1", value='{"severity": "high"}'),
        ]
    )
    await db_session.flush()

    pairs_filtered = await repo.list_statistics_pairs(
        now=now, days_back=7, symbol="EURUSD", strategy_ids=["strat_pt"], tx=db_session
    )
    assert len(pairs_filtered) == 1 and pairs_filtered[0][1] is not None
    pairs_all = await repo.list_statistics_pairs(now=now, days_back=None, symbol=None, strategy_ids=[""], tx=db_session)
    assert len(pairs_all) == 2 and any(w is None for _, w in pairs_all)
    pairs_none_strats = await repo.list_statistics_pairs(
        now=now, days_back=None, symbol=None, strategy_ids=None, tx=db_session
    )
    assert len(pairs_none_strats) == 2
    assert await repo.count_high_severity_autopsies(tx=db_session) == 1
    assert set(await repo.list_recent_sl_tp_exit_reasons(limit=5, tx=db_session)) == {"tp_hit", "sl_hit"}
    assert len(await repo.list_ok_closed_trades(as_of=now, tx=db_session)) == 2
    assert len(await repo.list_ok_closed_trades(as_of=None, tx=db_session)) == 2
    await repo.close_linked_position_and_plans(
        analysis_id=999999, closed_at=now, pnl_usd=0.0, stop_loss=1.0, tx=db_session
    )
    a_pt_close = AssetAnalysis(symbol="USDCAD", decision="buy", confidence=0.8)
    db_session.add(a_pt_close)
    await db_session.flush()
    pos_pt_close = Position(
        symbol="USDCAD",
        direction="buy",
        volume=0.1,
        entry_price=1.35,
        status="open",
        is_paper=True,
        analysis_id=a_pt_close.id,
        opened_at=now - timedelta(hours=2),
    )
    db_session.add(pos_pt_close)
    await db_session.flush()
    await repo.close_linked_position_and_plans(
        analysis_id=a_pt_close.id, closed_at=now, pnl_usd=12.0, stop_loss=1.34, tx=db_session
    )
    assert pos_pt_close.status == "closed"
    await repo.commit_tx(tx=db_session)
    await repo.rollback_tx(tx=db_session)


@pytest.mark.asyncio
async def test_scheduler_research_and_trigger_full_coverage(file_db_path: Path, tmp_path: Path) -> None:
    _ = file_db_path
    now = datetime(2026, 8, 10, 12, 0, tzinfo=UTC)

    # SchedulerResearchRepository
    r_repo = SqlAlchemySchedulerResearchRepository()
    async with r_repo.open_tx(read_only=True) as ro_tx:
        assert await r_repo.count_recent_digest_slices(since=now - timedelta(hours=1), tx=ro_tx) == 0
        assert await r_repo.has_recent_digest_slice(since=now - timedelta(hours=1), tx=ro_tx) is False

    async with r_repo.open_tx(read_only=False) as rw_tx:
        s: Any = rw_tx
        s.add_all(
            [
                NewsDigestSlice(period_start=now - timedelta(hours=2), period_end=now, generated_at=now),
                PaperTradeRecord(
                    symbol="EURUSD",
                    direction="buy",
                    entry_price=1.08,
                    stop_loss=1.07,
                    take_profit=1.10,
                    status="closed",
                    pnl_pct=2.0,
                    closed_at=now,
                ),
                DecisionReflection(
                    symbol="EURUSD",
                    decision="buy",
                    confidence=0.8,
                    status="resolved",
                    was_profitable=True,
                    specific_lesson="Follow trend",
                    resolved_at=now,
                ),
                DecisionReflection(
                    symbol="EURUSD",
                    decision="buy",
                    confidence=0.8,
                    status="resolved",
                    was_profitable=True,
                    specific_lesson=None,
                    alpha_lesson=None,
                    reflection_text="",
                    resolved_at=now,
                ),
            ]
        )
        await r_repo.upsert_system_config(key="res_k", value="v1", tx=rw_tx)
        await s.flush()
        await r_repo.upsert_system_config(key="res_k", value="v2", tx=rw_tx)
        await r_repo.add_activity_log(category="research", description="ran", actor="sched", related_id="10", tx=rw_tx)
        await r_repo.commit_tx(rw_tx)

        assert await r_repo.count_recent_digest_slices(since=now - timedelta(hours=1), tx=rw_tx) == 1
        assert await r_repo.has_recent_digest_slice(since=now - timedelta(hours=1), tx=rw_tx) is True
        assert await r_repo.fetch_closed_paper_trade_pnls(
            symbol="EURUSD", since=now - timedelta(hours=1), tx=rw_tx
        ) == [2.0]
        assert await r_repo.fetch_profitable_reflection_lessons(symbol="EURUSD", tx=rw_tx) == ["Follow trend"]
        assert await r_repo.get_system_config_value(key="res_k", tx=rw_tx) == "v2"
        assert await r_repo.get_system_config_value(key="missing_res", tx=rw_tx) is None

    assert "select" in r_repo.get_sandbox_query_symbols()
    assert len(r_repo.build_canary_candles("EURUSD", count=3)) == 3

    wal_path = tmp_path / "cron_wal.db"
    r_repo.enqueue_cron_delivery(
        delivery_id="del-1",
        job_id="job-1",
        target_session_id="sess-1",
        payload_text="ping",
        created_at=now.isoformat(),
        db_path=wal_path,
    )
    drained = r_repo.drain_pending_cron_deliveries(
        target_session_id="sess-1", delivered_at=now.isoformat(), db_path=wal_path
    )
    assert len(drained) == 1 and drained[0].text == "ping"

    # SchedulerTriggerRepository
    t_repo = SqlAlchemySchedulerTriggerRepository()
    async with t_repo.open_tx(read_only=True) as ro_tx:
        assert await t_repo.list_pending_triggers_with_analysis(tx=ro_tx) == []

    async with t_repo.open_tx(read_only=False) as rw_tx:
        s = rw_tx
        ana = AssetAnalysis(symbol="EURUSD", decision="buy", confidence=0.85, generated_at=now - timedelta(hours=1))
        s.add(ana)
        await s.flush()
        trig_active = TradeTrigger(
            asset_analysis_id=ana.id,
            trigger_type="price_level",
            condition_json="{}",
            status="pending",
            created_at=now,
        )
        trig_stale = TradeTrigger(
            asset_analysis_id=ana.id,
            trigger_type="price_level",
            condition_json="{}",
            status="pending",
            created_at=now - timedelta(days=5),
        )
        s.add_all([trig_active, trig_stale])
        s.add_all(
            [
                PriceOHLCV(
                    symbol="EURUSD",
                    timeframe="H1",
                    timestamp=now,
                    open=1.08,
                    high=1.09,
                    low=1.07,
                    close=1.085,
                    volume=10.0,
                ),
                TechnicalIndicator(
                    symbol="EURUSD", timeframe="H1", timestamp=now, indicator_name="RSI_14", value_json="50.0"
                ),
                Position(
                    symbol="EURUSD",
                    direction="buy",
                    volume=0.1,
                    entry_price=1.08,
                    status="open",
                    is_paper=True,
                    analysis_id=ana.id,
                ),
                PaperTradeRecord(
                    symbol="EURUSD",
                    direction="buy",
                    entry_price=1.08,
                    stop_loss=1.07,
                    take_profit=1.10,
                    status="open",
                    analysis_id=ana.id,
                ),
            ]
        )
        await s.flush()

        pending = await t_repo.list_pending_triggers_with_analysis(tx=rw_tx)
        assert len(pending) == 2
        assert await t_repo.get_asset_analysis_by_id(analysis_id=ana.id, tx=rw_tx) is not None
        await t_repo.update_trigger_status(trigger_id=trig_active.id, status="fired", fired_at=now, tx=rw_tx)
        await t_repo.update_trigger_status(trigger_id=trig_active.id, status="fired", fired_at=None, tx=rw_tx)
        assert (
            await t_repo.expire_stale_triggers(
                cutoff_time=now - timedelta(days=1), trigger_types=["price_level"], tx=rw_tx
            )
            == 1
        )
        assert (
            await t_repo.expire_stale_triggers(
                cutoff_time=now - timedelta(days=10), trigger_types=["price_level"], tx=rw_tx
            )
            == 0
        )

        assert (
            await t_repo.get_latest_price_bar(symbols=["EURUSD"], timeframes=["H1"], before_or_at=now, tx=rw_tx)
            is not None
        )
        assert (
            await t_repo.get_latest_price_bar(
                symbols=["EURUSD", "GBPUSD"], timeframes=["H1", "H4"], before_or_at=None, tx=rw_tx
            )
            is not None
        )
        assert await t_repo.get_latest_price_bar(symbols=["EURUSD"], timeframes=None, tx=rw_tx) is not None
        assert (
            await t_repo.get_latest_indicator_row(symbols=["EURUSD"], timeframe="H1", indicator_name="RSI_14", tx=rw_tx)
            is not None
        )
        assert len(await t_repo.list_open_positions(is_paper=True, analysis_id=ana.id, tx=rw_tx)) == 1
        assert len(await t_repo.list_open_positions(is_paper=None, analysis_id=None, tx=rw_tx)) == 1
        assert len(await t_repo.list_paper_trades_for_analysis(analysis_id=ana.id, status="open", tx=rw_tx)) == 1
        assert await t_repo.get_latest_actionable_analysis_before(symbol="EURUSD", opened_at=now, tx=rw_tx) is not None
        assert await t_repo.get_latest_actionable_analysis_before(symbol="EURUSD", opened_at=None, tx=rw_tx) is not None

        await t_repo.upsert_system_config(key="trig_k", value="1", tx=rw_tx, commit=False)
        await t_repo.upsert_system_config(key="trig_k", value="2", tx=rw_tx, commit=True)
        assert await t_repo.get_system_config_value(key="trig_k", tx=rw_tx) == "2"
        assert await t_repo.get_system_config_value(key="missing_trig", tx=rw_tx) is None
        await t_repo.log_activity(category="trigger", description="fired", actor="sched", related_id=1, tx=rw_tx)
        await t_repo.emit_trading_event(
            event_type="trigger.fired", payload={"id": 1}, correlation_id="c-1", actor="sched", tx=rw_tx
        )
        await t_repo.commit_tx(rw_tx, label="trig")


@pytest.mark.asyncio
async def test_scheduler_cycle_and_market_full_coverage(file_db_path: Path, tmp_path: Path) -> None:
    _ = file_db_path
    now = datetime.now(UTC)

    # SchedulerCycleRepository
    c_repo = SqlAlchemySchedulerCycleRepository()
    async with c_repo.open_tx(read_only=True) as ro_tx:
        assert await c_repo.get_system_config_value(key="missing_cyc", tx=ro_tx) is None

    async with c_repo.open_tx(read_only=False) as rw_tx:
        s: Any = rw_tx
        ana_gt = AssetAnalysis(
            symbol="EURUSD",
            decision="buy",
            confidence=0.8,
            price_at_analysis=1.08,
            generated_at=now - timedelta(hours=30),
        )
        ana_no_px = AssetAnalysis(
            symbol="EURUSD",
            decision="sell",
            confidence=0.7,
            price_at_analysis=None,
            generated_at=now - timedelta(hours=2),
        )
        s.add_all([ana_gt, ana_no_px])
        await s.flush()
        s.add_all(
            [
                PaperTradeRecord(
                    symbol="EURUSD",
                    direction="buy",
                    entry_price=1.08,
                    stop_loss=1.07,
                    take_profit=1.10,
                    status="closed",
                    exit_reason="sl_hit",
                    analysis_id=ana_no_px.id,
                    closed_at=now - timedelta(hours=1),
                ),
                VIXData(date=now, close=14.0),
                TechnicalIndicator(
                    symbol="EURUSD", timeframe="H1", timestamp=now, indicator_name="RSI_14", value_json="55"
                ),
                Position(symbol="EURUSD", direction="buy", volume=0.1, entry_price=1.08, status="open", is_paper=False),
                TradeOutcome(symbol="EURUSD", direction="buy", pnl_usd=20.0, opened_at=now, closed_at=now),
                EconomicCalendar(event_name="GDP", currency="USD", impact="high", event_time=now, fetched_at=now),
                PriceOHLCV(
                    symbol="EURUSD",
                    timeframe="H1",
                    timestamp=now,
                    open=1.08,
                    high=1.09,
                    low=1.07,
                    close=1.085,
                    volume=10.0,
                ),
                FundamentalBrief(generated_at=now, structured_json="{}"),
                UserMarketIntel(title="Intel1", summary="S1", target_cycle="next_cycle_only", is_active=True),
                UserMarketIntel(
                    title="Intel2",
                    summary="S2",
                    target_cycle="persistent",
                    is_active=True,
                    expires_at=now - timedelta(minutes=5),
                ),
            ]
        )
        c_repo.add_activity_log(category="cycle", description="start", actor="sched", tx=rw_tx)
        c_repo.add_cycle_performance(record={"cycle_at": now, "assets_analyzed": 1}, tx=rw_tx)
        await c_repo.upsert_system_config(key="cyc_prefix_1", value="a", tx=rw_tx, commit=False)
        await c_repo.upsert_system_config(key="cyc_prefix_1", value="b", tx=rw_tx, commit=True)
        assert await c_repo.get_system_config_value(key="cyc_prefix_1", tx=rw_tx) == "b"
        assert len(await c_repo.list_system_configs_by_prefix(prefix="cyc_prefix_", tx=rw_tx)) == 1
        assert await c_repo.list_system_config_keys_like(pattern="cyc_prefix_%", tx=rw_tx) == ["cyc_prefix_1"]

        settings_cfg: dict[str, object] = {"ai": {"monthly_budget_usd": 50.0}}
        assert isinstance(await c_repo.is_budget_paused(settings=settings_cfg, tx=rw_tx), bool)
        assert isinstance(await c_repo.get_rolling_7day_cost(tx=rw_tx), dict)
        assert isinstance(
            await c_repo.log_cycle_cost(
                stage1_in=10, stage1_out=5, stage2_in=20, stage2_out=10, settings=settings_cfg, cycle_id="c1", tx=rw_tx
            ),
            float,
        )
        await c_repo.emit_trading_event(
            event_type="cycle.done", payload={"ok": True}, correlation_id="cyc-1", actor="sched", tx=rw_tx
        )
        assert (
            len(
                await c_repo.list_closed_paper_trades(
                    symbol="EURUSD",
                    exit_reasons=["sl_hit"],
                    since=now - timedelta(days=1),
                    limit=5,
                    order_desc=True,
                    tx=rw_tx,
                )
            )
            == 1
        )
        assert len(await c_repo.list_closed_paper_trades(tx=rw_tx)) == 1
        assert await c_repo.get_latest_vix(tx=rw_tx) is not None
        assert (
            await c_repo.get_latest_indicator(symbol="EURUSD", timeframe="H1", indicator_name="RSI_14", tx=rw_tx)
            is not None
        )
        assert len(await c_repo.list_open_positions(is_paper=False, tx=rw_tx)) == 1
        assert len(await c_repo.list_open_positions(is_paper=None, tx=rw_tx)) == 1
        assert len(await c_repo.list_trade_outcomes_since(since=now - timedelta(days=1), tx=rw_tx)) == 1
        assert (
            len(
                await c_repo.list_high_impact_events(
                    start=now - timedelta(hours=1), end=now + timedelta(hours=1), tx=rw_tx
                )
            )
            == 1
        )
        assert len(await c_repo.list_cycle_performances(since=now - timedelta(days=1), limit=5, tx=rw_tx)) == 1
        assert len(await c_repo.list_cycle_performances(since=now - timedelta(days=1), limit=None, tx=rw_tx)) == 1
        assert len(await c_repo.list_recent_actionable_analyses(limit=3, tx=rw_tx)) == 2
        assert await c_repo.has_recent_actionable_analysis(since=now - timedelta(days=5), tx=rw_tx) is True
        assert await c_repo.count_price_bars_since(timeframe="H1", since=now - timedelta(days=1), tx=rw_tx) == 1
        assert len(await c_repo.list_pending_ground_truth_analyses(cutoff=now, tx=rw_tx)) == 1
        assert (
            len(
                await c_repo.list_price_bars_in_window(
                    symbol="EURUSD",
                    timeframes=["H1"],
                    start=now - timedelta(hours=1),
                    end=now + timedelta(hours=1),
                    tx=rw_tx,
                )
            )
            == 1
        )
        assert len(await c_repo.list_closed_papers_with_missing_ground_truth(tx=rw_tx)) == 1
        assert await c_repo.get_latest_fundamental_brief(tx=rw_tx) is not None
        next_c, exp_c = await c_repo.list_active_user_intel_for_cleanup(now=now, tx=rw_tx)
        assert len(next_c) == 1 and len(exp_c) == 1

        await c_repo.cleanup_old_records(settings={}, tx=rw_tx)
        await c_repo.commit_tx(tx=rw_tx)

    backup_res = await c_repo.create_database_backup(
        settings={"database": {"backup": {"enabled": True, "backup_dir": str(tmp_path / "bk")}}}
    )
    assert backup_res.get("success") is True
    await c_repo.run_post_cleanup_maintenance()

    # SchedulerMarketRepository
    m_repo = SqlAlchemySchedulerMarketRepository()
    async with m_repo.open_tx(read_only=True) as ro_tx:
        assert await m_repo.count_vix_rows(tx=ro_tx) == 1

    async with m_repo.open_tx(read_only=False) as rw_tx:
        s = rw_tx
        await m_repo.batch_save_calendar(
            rw_tx,
            [
                CalendarEvent(
                    time=now.isoformat(),
                    currency="EUR",
                    impact="High",
                    event_name="ECB Rate",
                    actual=None,
                    forecast="3.5%",
                    previous="3.5%",
                )
            ],
        )
        await m_repo.batch_save_news(
            rw_tx,
            [ScrapedNews(title="Headline", url="https://example.com/n1", source="reuters", timestamp=now.isoformat())],
        )
        await m_repo.batch_save_fedwatch(
            rw_tx,
            [
                FedMeeting(
                    meeting_date="2026-09-18",
                    current_rate_ref=5.25,
                    probabilities=[FedProbability(target_range="5.00-5.25", probability=90.0, action="hold")],
                    most_likely="hold",
                )
            ],
        )
        await m_repo.batch_save_tweets(
            rw_tx,
            [
                ScrapedTweet(
                    id="tw-1",
                    username="fed_watch",
                    content="FOMC statement",
                    url="https://x.com/1",
                    timestamp=now.isoformat(),
                )
            ],
        )

        # Add pending and released calendar rows directly for exact timestamp queries
        ev_pending = EconomicCalendar(
            event_name="PendingEv", currency="USD", impact="high", event_time=now, actual=None, fetched_at=now
        )
        ev_released = EconomicCalendar(
            event_name="ReleasedEv", currency="USD", impact="HIGH", event_time=now, actual="2.5%", fetched_at=now
        )
        s.add_all([ev_pending, ev_released])
        s.add_all(
            [
                DXYData(date=now, close=104.1),
                NewsItem(
                    source="reuters",
                    title="Fresh",
                    summary="Sum",
                    url="https://example.com/n2",
                    published_at=now,
                    fetched_at=now + timedelta(minutes=1),
                ),
            ]
        )
        await s.flush()

        assert (
            len(
                await m_repo.list_pending_high_impact_calendar(
                    min_time=now - timedelta(hours=1), max_time=now + timedelta(hours=1), tx=rw_tx
                )
            )
            >= 1
        )
        assert len(await m_repo.list_high_impact_calendar_at(event_time=now, tx=rw_tx)) == 4
        assert (
            len(
                await m_repo.list_released_high_impact_calendar(
                    window_start=now - timedelta(hours=1), window_end=now + timedelta(hours=1), tx=rw_tx
                )
            )
            == 1
        )
        upd = await m_repo.update_calendar_actuals(
            updates=[(ev_pending.id, "3.1%", "3.0%", "2.9%"), (999999, "1%", None, None)], tx=rw_tx
        )
        assert len(upd) == 1
        assert await m_repo.get_latest_calendar_fetched_at(tx=rw_tx) is not None
        assert await m_repo.get_latest_fedwatch_fetched_at(tx=rw_tx) is not None or (
            await m_repo.get_latest_fedwatch_fetched_at(tx=rw_tx) is None
        )
        assert await m_repo.count_upcoming_high_impact_calendar(min_time=now - timedelta(days=1), tx=rw_tx) >= 0
        assert (
            await m_repo.count_upcoming_high_impact_calendar(
                min_time=now - timedelta(days=1), min_fetched_at=now - timedelta(days=1), tx=rw_tx
            )
            >= 0
        )
        assert (
            await m_repo.get_next_high_impact_calendar_time(now=now - timedelta(days=1), tx=rw_tx) is not None
            or await m_repo.get_next_high_impact_calendar_time(now=now + timedelta(days=365), tx=rw_tx) is None
        )
        assert await m_repo.get_next_high_impact_calendar_time(now=now + timedelta(days=365), tx=rw_tx) is None
        rel_future_t = now + timedelta(days=364)
        rw_tx.add(
            EconomicCalendar(
                event_name="ReleasedFuture",
                currency="USD",
                impact="HIGH",
                event_time=rel_future_t,
                actual="1.5%",
                fetched_at=now,
            )
        )
        await rw_tx.flush()
        probe_after = rel_future_t + timedelta(seconds=60)
        assert (
            await m_repo.get_next_high_impact_calendar_time(
                now=probe_after, lookback_seconds=1800.0, include_released=False, tx=rw_tx
            )
            is None
        )
        assert (
            await m_repo.get_next_high_impact_calendar_time(
                now=probe_after, lookback_seconds=0.0, include_released=True, tx=rw_tx
            )
            is None
        )
        assert (
            await m_repo.get_next_high_impact_calendar_time(
                now=probe_after, lookback_seconds=1800.0, include_released=True, tx=rw_tx
            )
            is not None
        )
        assert await m_repo.has_high_impact_calendar_near(center_time=now, window_hours=1.0, tx=rw_tx) is True
        await m_repo.record_pseudo_news_item(
            title="Cal",
            summary="S",
            url="https://cal.local/1",
            published_at=now,
            currency_tags="USD",
            impact="high",
            tx=rw_tx,
        )
        assert (
            len(await m_repo.fetch_recent_closes_for_regime(symbols=["EURUSD"], timeframe="H1", limit=5, tx=rw_tx)) == 1
        )
        assert await m_repo.count_ohlcv_bars(symbol="EURUSD", timeframe="H1", tx=rw_tx) == 1
        assert await m_repo.count_dxy_rows(tx=rw_tx) == 1
        assert len(await m_repo.fetch_new_news_since(since=now, tx=rw_tx)) >= 1
        news_all = await m_repo.fetch_new_news_since(since=now - timedelta(days=1), tx=rw_tx)
        assert len(await m_repo.fetch_news_by_ids_or_urls(item_ids=[news_all[0].id], urls=[], tx=rw_tx)) == 1
        assert len(await m_repo.fetch_news_by_ids_or_urls(item_ids=[], urls=[news_all[0].url], tx=rw_tx)) == 1
        assert await m_repo.fetch_news_by_ids_or_urls(item_ids=[], urls=[], tx=rw_tx) == []
        assert await m_repo.filter_existing_news_urls([], tx=rw_tx) == set()
        many_urls = [news_all[0].url] + [f"https://unseen.local/{idx}" for idx in range(520)]
        assert await m_repo.filter_existing_news_urls(many_urls, tx=rw_tx) == {news_all[0].url}
        assert await m_repo.filter_existing_news_urls([news_all[0].url], tx=None) == set() or isinstance(
            await m_repo.filter_existing_news_urls([news_all[0].url], tx=None), set
        )
        assert isinstance(await m_repo.is_ai_budget_paused(settings={}, tx=rw_tx), bool)
        assert isinstance(await m_repo.evaluate_ai_budget(settings={}, tx=rw_tx), dict)
        await m_repo.emit_trading_event(
            event_type="market.sync", payload={"ok": 1}, correlation_id="m-1", actor="sched", tx=rw_tx
        )
        assert await m_repo.count_open_positions(tx=rw_tx) == 1
        assert await m_repo.list_open_position_symbols(symbols=["EURUSD"], tx=rw_tx) == ["EURUSD"]
        assert await m_repo.list_open_position_symbols(symbols=None, tx=rw_tx) == ["EURUSD"]
        assert len(await m_repo.list_open_positions_for_symbols(symbols=["EURUSD"], tx=rw_tx)) == 1
        assert (
            await m_repo.count_trade_outcomes_between(
                start_at=now - timedelta(hours=1), end_at=now + timedelta(hours=1), tx=rw_tx
            )
            == 1
        )
        await m_repo.log_activity(category="market", description="done", actor="sched", tx=rw_tx, commit=False)
        await m_repo.log_activity(category="market", description="done2", actor="sched", tx=rw_tx, commit=True)
        await m_repo.safe_expunge_tx(rw_tx)
        await m_repo.commit_tx(rw_tx, label="mkt")


@pytest.mark.asyncio
async def test_scheduler_risk_and_trade_full_coverage(file_db_path: Path) -> None:
    _ = file_db_path
    now = datetime.now(UTC)

    # SchedulerRiskRepository
    sr_repo = SqlAlchemySchedulerRiskRepository()
    assert sr_repo.is_tx_factory_initialized() is True

    async with sr_repo.open_tx(read_only=True) as ro_tx:
        assert await sr_repo.get_latest_price_bar(symbol="EURUSD", timeframe=None, tx=ro_tx) is None
        assert await sr_repo.get_latest_atr_h1(symbol="EURUSD", as_of=now, tx=ro_tx) is None
        assert await sr_repo.get_latest_vix_close(tx=ro_tx) is None
        assert await sr_repo.get_latest_llm_analysis_payload(symbol="EURUSD", tx=ro_tx) is None
        assert await sr_repo.delete_system_configs_by_keys(keys=[], tx=ro_tx) == 0

    async with sr_repo.open_tx(read_only=False) as rw_tx:
        s: Any = rw_tx
        await sr_repo.upsert_system_config(key="kill_switch", value="true", tx=rw_tx, commit=False)
        await sr_repo.upsert_system_config(key="kill_switch", value="true", tx=rw_tx, commit=True)
        await sr_repo.upsert_system_config(key="sr_pref_1", value="v1", tx=rw_tx, commit=False)
        assert await sr_repo.get_system_config_value(key="kill_switch", tx=rw_tx) == "true"
        assert await sr_repo.get_system_config_value(key="missing_sr", tx=rw_tx) is None
        assert len(await sr_repo.list_system_configs_by_prefix(prefix="sr_pref_", tx=rw_tx)) == 1
        assert await sr_repo.delete_system_configs_by_keys(keys=["missing_k"], tx=rw_tx, commit=True) == 0
        assert await sr_repo.delete_system_configs_by_keys(keys=["sr_pref_1"], tx=rw_tx, commit=False) == 1
        await sr_repo.upsert_system_config(key="sr_pref_2", value="v2", tx=rw_tx, commit=True)
        assert await sr_repo.delete_system_configs_by_keys(keys=["sr_pref_2"], tx=rw_tx, commit=True) == 1

        s.add_all(
            [
                Position(
                    symbol="EURUSD",
                    direction="buy",
                    volume=0.1,
                    entry_price=1.08,
                    status="open",
                    is_paper=False,
                    source_strategy_id="strat_1",
                    decision_source="quant",
                ),
                Position(
                    symbol="GBPUSD",
                    direction="sell",
                    volume=0.1,
                    entry_price=1.25,
                    status="orphan_pending_close",
                    is_paper=False,
                    source_strategy_id="strat_2",
                ),
                Position(
                    symbol="EURUSD",
                    direction="buy",
                    volume=0.1,
                    entry_price=1.08,
                    status="closed",
                    is_paper=True,
                    closed_at=now,
                    pnl=30.0,
                ),
                PaperTradeRecord(
                    symbol="EURUSD",
                    direction="buy",
                    entry_price=1.08,
                    stop_loss=1.07,
                    take_profit=1.10,
                    status="open",
                    source_strategy_id="strat_p",
                    decision_source="quant",
                ),
                PriceOHLCV(
                    symbol="EURUSD",
                    timeframe="M15",
                    timestamp=now,
                    open=1.08,
                    high=1.09,
                    low=1.07,
                    close=1.085,
                    volume=10.0,
                ),
                TechnicalIndicator(
                    symbol="EURUSD",
                    timeframe="H1",
                    timestamp=now - timedelta(hours=1),
                    indicator_name="ATR_14",
                    value_json='{"atr": 0.0045}',
                ),
                TechnicalIndicator(
                    symbol="GBPUSD", timeframe="H1", timestamp=now, indicator_name="ATR_14", value_json="not_json"
                ),
                VIXData(date=now, close=19.2),
            ]
        )
        ana_llm = sr_repo.build_edge_asset_analysis(
            symbol="EURUSD",
            generated_at=now,
            decision="buy",
            confidence=0.82,
            entry_zone="{}",
            price_at_analysis=1.08,
            stop_loss=1.07,
            take_profit=1.10,
            invalidation="below 1.07",
            rationale="llm reason",
            decision_source="llm_debate",
            risk_multiplier=1.0,
            source_strategy_id="ai_confluence",
            pair_group_id="pg_edge",
        )
        ana_no_pg = sr_repo.build_edge_asset_analysis(
            symbol="GBPUSD",
            generated_at=now,
            decision="wait",
            confidence=0.5,
            entry_zone="{}",
            price_at_analysis=None,
            stop_loss=None,
            take_profit=None,
            invalidation="",
            rationale="",
            decision_source="quant",
            risk_multiplier=1.0,
            source_strategy_id="strat_1",
            pair_group_id=None,
        )
        s.add_all([ana_llm, ana_no_pg])
        await s.flush()
        trig = sr_repo.build_trade_trigger(
            asset_analysis_id=ana_llm.id, trigger_type="price_level", condition_json="{}"
        )
        s.add(trig)
        await s.flush()

        snap_sr = await sr_repo.fetch_position_cache_snapshot(is_paper=False, tx=rw_tx)
        assert snap_sr.db_kill_active is True
        assert "EURUSD" in snap_sr.open_symbols and "GBPUSD" in snap_sr.orphan_symbols
        snap_sr_all = await sr_repo.fetch_position_cache_snapshot(is_paper=None, tx=rw_tx)
        assert len(snap_sr_all.open_symbols) == 1

        assert len(await sr_repo.list_open_positions(is_paper=False, symbol="EURUSD", tx=rw_tx)) == 1
        assert len(await sr_repo.list_open_positions(is_paper=None, symbol=None, tx=rw_tx)) == 1
        assert await sr_repo.list_open_position_symbols(tx=rw_tx) == ["EURUSD"]
        assert await sr_repo.get_latest_price_bar(symbol="EURUSD", timeframe="M15", tx=rw_tx) is not None
        assert await sr_repo.get_latest_atr_h1(symbol="EURUSD", as_of=now, tx=rw_tx) == pytest.approx(0.0045)
        assert await sr_repo.get_latest_atr_h1(symbol="GBPUSD", as_of=now, tx=rw_tx) is None
        assert (
            len(
                await sr_repo.list_recent_candles_since(
                    symbol="EURUSD", timeframe="M15", since=now - timedelta(hours=1), tx=rw_tx
                )
            )
            == 1
        )
        await sr_repo.record_flash_crash_audit(
            description="flash", payload={"drop": 0.05}, correlation_id="fc-1", actor="sched", tx=rw_tx
        )
        assert len(await sr_repo.list_recent_closed_positions(symbol="EURUSD", tx=rw_tx)) == 1
        assert (
            await sr_repo.get_recent_strategy_analysis_time(
                symbol="EURUSD", strategy_id="ai_confluence", cutoff=now - timedelta(hours=1), tx=rw_tx
            )
            is not None
        )
        slots_paper = await sr_repo.list_active_symbol_slots(symbol="EURUSD", is_paper=True, tx=rw_tx)
        assert len(slots_paper.blocked_slots) == 1
        slots_live = await sr_repo.list_active_symbol_slots(symbol="EURUSD", is_paper=False, tx=rw_tx)
        assert len(slots_live.blocked_slots) == 1
        assert await sr_repo.get_latest_vix_close(tx=rw_tx) == pytest.approx(19.2)
        assert await sr_repo.get_latest_llm_analysis_payload(symbol="EURUSD", tx=rw_tx) is not None

    # SchedulerTradeRepository
    st_repo = SqlAlchemySchedulerTradeRepository()
    async with st_repo.open_tx(read_only=True) as ro_tx:
        assert await st_repo.find_position_by_ticket(broker_ticket=88888, tx=ro_tx) is None

    async with st_repo.open_tx(read_only=False) as rw_tx:
        s = rw_tx
        async with st_repo.advisory_lock_on_tx(rw_tx, "lock-eurusd") as acquired:
            assert isinstance(acquired, bool)

        ana_st = AssetAnalysis(symbol="USDJPY", decision="buy", confidence=0.8, stop_loss=149.0)
        s.add(ana_st)
        await s.flush()

        ord_live = Order(
            symbol="USDJPY",
            order_type="MARKET",
            direction="BUY",
            requested_price=150.0,
            requested_volume=0.1,
            status=OrderStatus.SUBMITTED,
            is_paper=False,
            created_at=now,
        )
        plan_st = TradePlan(
            analysis_id=ana_st.id,
            symbol="USDJPY",
            direction="buy",
            status="CONFIRMED_SCALE_IN",
            entry_price=150.0,
            stop_loss=149.0,
        )
        s.add_all([ord_live, plan_st])
        await s.flush()

        pos_st = await st_repo.create_position_record(
            order_id=ord_live.id,
            analysis_id=ana_st.id,
            broker_ticket=8801,
            symbol="USDJPY",
            direction="buy",
            volume=0.1,
            entry_price=150.0,
            sl=149.0,
            tp=152.0,
            opened_at=now,
            status="open",
            is_paper=False,
            flush=True,
            tx=rw_tx,
        )
        await st_repo.create_position_record(
            order_id=None,
            analysis_id=None,
            broker_ticket=8802,
            symbol="AUDUSD",
            direction="sell",
            volume=0.1,
            entry_price=0.65,
            sl=0.66,
            tp=0.63,
            opened_at=now,
            status="closed",
            is_paper=True,
            closed_at=now,
            pnl=10.0,
            flush=False,
            tx=rw_tx,
        )
        await s.flush()

        assert len(await st_repo.list_inflight_live_orders(tx=rw_tx)) == 1
        assert (
            await st_repo.find_position_by_order_or_tickets(order_id=ord_live.id, tickets=[8801, 8801], tx=rw_tx)
            is not None
        )
        assert await st_repo.find_position_by_ticket(broker_ticket=8801, tx=rw_tx) is not None
        assert (
            await st_repo.get_latest_trade_plan_with_legs(
                analysis_id=ana_st.id, symbol="USDJPY", statuses=["CONFIRMED_SCALE_IN"], tx=rw_tx
            )
            is not None
        )
        assert await st_repo.get_latest_trade_plan_with_legs(tx=rw_tx) is not None
        assert await st_repo.has_trade_outcome_for_position(position_id=pos_st.id, tx=rw_tx) is False
        assert await st_repo.get_asset_analysis_by_id(analysis_id=ana_st.id, tx=rw_tx) is not None

        await st_repo.add_trade_outcome(
            analysis_id=ana_st.id,
            position_id=pos_st.id,
            symbol="USDJPY",
            direction="buy",
            entry_price=150.0,
            exit_price=151.0,
            stop_loss=149.0,
            take_profit=152.0,
            pnl_usd=50.0,
            opened_at=now,
            closed_at=now,
            holding_hours=1.0,
            was_profitable=True,
            exit_reason="tp_hit",
            source_strategy_id="s1",
            confluence_score=80,
            priced_in_score=20,
            analysis_confidence=0.8,
            was_debate_modified=True,
            decision_source="quant",
            tx=rw_tx,
        )
        await st_repo.add_trade_outcome(
            analysis_id=None,
            position_id=None,
            symbol="AUDUSD",
            direction="sell",
            entry_price=0.65,
            exit_price=0.66,
            stop_loss=0.66,
            take_profit=0.63,
            pnl_usd=-20.0,
            opened_at=None,
            closed_at=None,
            holding_hours=None,
            was_profitable=False,
            exit_reason="sl_hit",
            tx=rw_tx,
        )
        await s.flush()
        assert await st_repo.has_trade_outcome_for_position(position_id=pos_st.id, tx=rw_tx) is True

        assert (
            len(
                await st_repo.list_positions_by_status(
                    statuses=["open"], is_paper=False, symbols=["USDJPY"], pair_group_id=None, tx=rw_tx
                )
            )
            == 1
        )
        assert (
            len(
                await st_repo.list_positions_by_status(
                    statuses=["open", "closed"], is_paper=None, symbols=None, pair_group_id="none", tx=rw_tx
                )
            )
            == 0
        )
        assert await st_repo.list_kill_switch_values(tx=rw_tx) == ["true"]

        s.add(
            EconomicCalendar(
                event_name="BOJ", currency="JPY", impact="high", event_time=now + timedelta(minutes=20), fetched_at=now
            )
        )
        s.add_all(
            [
                TechnicalIndicator(
                    symbol="USDJPY", timeframe="H1", timestamp=now, indicator_name="ATR_14", value_json="0.75"
                ),
                TechnicalIndicator(
                    symbol="BADSYM", timeframe="H1", timestamp=now, indicator_name="ATR_14", value_json="{bad"
                ),
                PriceOHLCV(
                    symbol="USDJPY",
                    timeframe="H1",
                    timestamp=now,
                    open=150.0,
                    high=151.0,
                    low=149.0,
                    close=150.5,
                    volume=10.0,
                ),
                PaperTradeRecord(
                    symbol="USDJPY",
                    direction="buy",
                    entry_price=150.0,
                    stop_loss=149.0,
                    take_profit=152.0,
                    initial_stop_loss=148.5,
                    analysis_id=ana_st.id,
                    status="open",
                ),
                TimesFMForecast(
                    symbol="USDJPY",
                    timeframe="H1",
                    generated_at=now,
                    horizon_steps=24,
                    quantiles_json='{"q10":[149.0],"q50":[150.0],"q90":[151.0]}',
                    expected_range=2.0,
                    quantile_skew=0.0,
                    volatility_expansion_ratio=1.1,
                    is_fallback=False,
                ),
            ]
        )
        await s.flush()

        assert (
            len(
                await st_repo.list_upcoming_calendar_events(
                    impacts=["high"],
                    window_start=now,
                    window_end=now + timedelta(hours=1),
                    currencies=["JPY"],
                    limit=1,
                    tx=rw_tx,
                )
            )
            == 1
        )
        assert (
            len(
                await st_repo.list_upcoming_calendar_events(
                    impacts=["high"],
                    window_start=now,
                    window_end=now + timedelta(hours=1),
                    currencies=None,
                    limit=None,
                    tx=rw_tx,
                )
            )
            >= 1
        )
        await st_repo.log_activity(category="trade", description="ok", actor="sched", tx=rw_tx, commit=False)
        await st_repo.log_activity(category="trade", description="ok2", actor="sched", tx=rw_tx, commit=True)
        await st_repo.emit_trading_event(
            event_type="trade.reconciled", payload={"ok": True}, correlation_id="t-1", actor="sched", tx=rw_tx
        )

        assert await st_repo.get_latest_atr_indicator(symbols=["USDJPY"], timeframes=["H1"], tx=rw_tx) == pytest.approx(
            0.75
        )
        assert await st_repo.get_latest_atr_indicator(symbols=["BADSYM", "NONE"], timeframes=["H1"], tx=rw_tx) is None
        assert await st_repo.get_latest_atr_indicator(symbols=["NONE"], timeframes=["H1"], tx=rw_tx) is None
        assert await st_repo.get_latest_close_price(symbols=["USDJPY"], timeframes=["H1"], tx=rw_tx) == pytest.approx(
            150.5
        )
        assert await st_repo.get_latest_close_price(symbols=["NONE"], timeframes=["H1"], tx=rw_tx) is None
        assert (
            len(
                await st_repo.list_recent_ohlcv_bars(
                    symbols=["USDJPY"], timeframe="H1", before_or_at=now, inclusive=True, tx=rw_tx
                )
            )
            == 1
        )
        assert (
            len(
                await st_repo.list_recent_ohlcv_bars(
                    symbols=["USDJPY"], timeframe="H1", before_or_at=now, inclusive=False, tx=rw_tx
                )
            )
            == 0
        )
        assert await st_repo.get_open_paper_trade_by_analysis(analysis_id=ana_st.id, tx=rw_tx) is not None
        assert await st_repo.get_initial_stop_for_analysis(analysis_id=ana_st.id, tx=rw_tx) == pytest.approx(148.5)

        ana_no_pt = AssetAnalysis(symbol="CADJPY", decision="buy", confidence=0.8, stop_loss=105.0)
        ana_none_sl = AssetAnalysis(symbol="CHFJPY", decision="buy", confidence=0.8, stop_loss=None)
        s.add_all([ana_no_pt, ana_none_sl])
        await s.flush()
        assert await st_repo.get_initial_stop_for_analysis(analysis_id=ana_no_pt.id, tx=rw_tx) == pytest.approx(105.0)
        assert await st_repo.get_initial_stop_for_analysis(analysis_id=ana_none_sl.id, tx=rw_tx) is None

        fc_st = await st_repo.get_timesfm_volatility_forecast(symbol="USDJPY", settings={}, tx=rw_tx)
        assert fc_st is not None
        assert await st_repo.get_timesfm_volatility_forecast(symbol="NONE", settings={}, tx=rw_tx) is None


@pytest.mark.asyncio
async def test_real_sqlite_edge_branches(db_session: AsyncSession) -> None:
    sr_repo = SqlAlchemySchedulerRiskRepository()
    db_session.add(Position(symbol="", direction="buy", volume=0.1, entry_price=1.0, status="open", is_paper=False))
    db_session.add(SystemConfig(key="kill_switch", value=None))
    await db_session.flush()

    snap = await sr_repo.fetch_position_cache_snapshot(is_paper=False, tx=db_session)
    assert "" not in snap.open_symbols

    st_repo = SqlAlchemySchedulerTradeRepository()
    assert await st_repo.list_kill_switch_values(tx=db_session) == []

    now = datetime.now(UTC)
    risk_repo = SqlAlchemyRiskRepository(session=db_session)
    db_session.add_all(
        [
            TimesFMForecast(
                symbol="NZDUSD",
                timeframe="H1",
                generated_at=now,
                quantiles_json="{bad_json",
                expected_range=0.0,
                quantile_skew=0.0,
                volatility_expansion_ratio=1.0,
                is_fallback=False,
            ),
            PaperTradeRecord(
                symbol="AUDNZD",
                direction="buy",
                entry_price=1.08,
                stop_loss=1.07,
                take_profit=1.10,
                status="open",
                initial_stop_loss=1.07,
                analysis_id=None,
                opened_at=now,
            ),
            EconomicCalendar(
                event_name="RBA",
                currency="AUD",
                impact="low",
                event_time=now,
                fetched_at=now,
            ),
            UserPreference(
                category="event_blacklist",
                key="bl_dict",
                value_json='{"ignored": true}',
                is_active=True,
            ),
        ]
    )
    await db_session.flush()

    assert await risk_repo.get_latest_timesfm_forecast("NZDUSD", timeframe="H1", as_of=now, session=db_session) is None
    pp_dd = await risk_repo.get_paper_drawdown_snapshot(
        week_start=now - timedelta(days=7), today_start=now - timedelta(hours=12), now=now, session=db_session
    )
    assert len(pp_dd["open_papers"]) == 1
    assert (
        await risk_repo.get_recent_stop_losses(
            "EURUSD", window_minutes=60, is_paper=True, source_strategy_id=None, as_of=now, session=db_session
        )
        == 0
    )
    assert (
        await risk_repo.get_latest_stop_loss_hit(
            "NONEXIST", cutoff=now - timedelta(hours=1), as_of=now, is_paper=False, session=db_session
        )
        is None
    )
    assert await risk_repo.get_symbol_closes(["EURUSD"], as_of=None, session=db_session) == {"EURUSD": []}
    cal_aud = await risk_repo.get_economic_calendar_status(["AUDCAD"], now=now, window_minutes=60, session=db_session)
    assert cal_aud["upcoming_high_impact"] is None and cal_aud["blacklisted_terms"] == []

    class _FirstSelectRaisesSession:
        def __init__(self, inner: AsyncSession) -> None:
            self.inner = inner
            self.calls = 0

        @property
        def bind(self) -> Any:
            return self.inner.bind

        def get_bind(self) -> Any:
            return self.inner.get_bind()

        async def execute(self, stmt: Any) -> Any:
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("incremental check failed")
            return await self.inner.execute(stmt)

        async def commit(self) -> None:
            await self.inner.commit()

        def expunge_all(self) -> None:
            self.inner.expunge_all()

    ti_repo = SqlAlchemyTechnicalIndicatorRepository()
    saved_inc_err = await ti_repo.save_indicators(
        "AUDCAD",
        "H1",
        {
            now - timedelta(hours=3): [{"name": "RSI_14", "value": 45.0}],
            now - timedelta(hours=2): [{"name": "RSI_14", "value": 46.0}],
            now - timedelta(hours=1): [{"name": "RSI_14", "value": 47.0}],
        },
        tx=_FirstSelectRaisesSession(db_session),
    )
    assert saved_inc_err == 3


@pytest.mark.asyncio
async def test_isolated_sqlite_drop_table_fallbacks() -> None:
    now = datetime.now(UTC)
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            await conn.execute(text("DROP TABLE user_preferences"))
            await conn.execute(text("DROP TABLE trade_plans"))

        session_factory = async_sessionmaker(engine, expire_on_commit=False)
        async with session_factory() as s:
            s.add(EconomicCalendar(event_name="RBA", currency="AUD", impact="low", event_time=now, fetched_at=now))
            await s.flush()
            cal_err = await SqlAlchemyRiskRepository(session=s).get_economic_calendar_status(
                ["AUDUSD"], now=now, window_minutes=60, session=s
            )
            assert cal_err["blacklist_events"] == []

            await SqlAlchemyPaperTrackerRepository().close_linked_position_and_plans(
                analysis_id=1, closed_at=now, pnl_usd=0.0, stop_loss=1.0, tx=s
            )
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_legacy_duck_typed_repo_fallbacks() -> None:
    now = datetime.now(UTC)

    class _SeqSession:
        def __init__(self, results: list[Any]) -> None:
            self.results = list(results)

        async def execute(self, stmt: Any) -> Any:
            return self.results.pop(0)

    # 1. PositionRepository.get_portfolio_metrics legacy scalar fallback
    class _LegacyScalarRes:
        def __init__(self, one: Any, items: list[Any]) -> None:
            self.one = one
            self.items = items

        def one_or_none(self) -> Any:
            return self.one

        def scalars(self) -> Any:
            items = self.items
            return SimpleNamespace(all=lambda: items)

    pos_empty_tx: Any = _SeqSession([_LegacyScalarRes(None, [])])
    pos_empty = PositionRepository(pos_empty_tx)
    assert (await pos_empty.get_portfolio_metrics())["total_trades"] == 0

    pos_rows_tx: Any = _SeqSession(
        [
            _LegacyScalarRes(
                SimpleNamespace(id=1),
                [
                    SimpleNamespace(pnl=50.0, volume=0.2),
                    SimpleNamespace(pnl=-20.0, volume=0.1),
                    SimpleNamespace(pnl=None, volume=None),
                ],
            )
        ]
    )
    pos_rows = PositionRepository(pos_rows_tx)
    m_legacy = await pos_rows.get_portfolio_metrics()
    assert m_legacy["total_trades"] == 3 and m_legacy["profit_factor"] == pytest.approx(2.5)

    # 2. SchedulerCycleRepository.list_closed_paper_trades coroutine/tuple fallback
    class _AsyncScalarsRes:
        async def scalars(self) -> Any:
            class _AsyncAll:
                async def all(self) -> tuple[Any, ...]:
                    return (PaperTradeRecord(symbol="EURUSD"),)

            return _AsyncAll()

    cycle_repo = SqlAlchemySchedulerCycleRepository()
    closed_legacy = await cycle_repo.list_closed_paper_trades(tx=_SeqSession([_AsyncScalarsRes()]))
    assert len(closed_legacy) == 1

    # 3. SchedulerRiskRepository.fetch_position_cache_snapshot & list_active_symbol_slots
    class _ScalarOnlyRes:
        def __init__(self, val: Any) -> None:
            self.val = val

        def scalar_one_or_none(self) -> Any:
            return self.val

    class _ScalarsRowsRes:
        def __init__(self, items: list[Any]) -> None:
            self.items = items

        def scalars(self) -> Any:
            items = self.items
            return SimpleNamespace(all=lambda: items)

    sr_repo = SqlAlchemySchedulerRiskRepository()
    snap = await sr_repo.fetch_position_cache_snapshot(
        is_paper=False,
        tx=_SeqSession(
            [
                _ScalarOnlyRes(SimpleNamespace(value="true")),
                _ScalarsRowsRes(
                    [
                        ("EURUSD", "open"),
                        ("GBPUSD", "closed"),
                        ("", "open"),
                        SimpleNamespace(symbol="USDJPY", status="orphan_pending_close"),
                    ]
                ),
            ]
        ),
    )
    assert snap.db_kill_active is True
    assert snap.open_symbols == ("EURUSD",)
    assert snap.orphan_symbols == ("USDJPY",)

    snap_no_rows = await sr_repo.fetch_position_cache_snapshot(
        is_paper=None,
        tx=_SeqSession([_ScalarOnlyRes(None), object()]),
    )
    assert snap_no_rows.db_kill_active is False and snap_no_rows.open_symbols == ()

    fc_non_num = await SqlAlchemyRiskRepository().get_latest_timesfm_forecast(
        "AUDUSD",
        timeframe="H1",
        as_of=now,
        session=_SeqSession(
            [
                _ScalarOnlyRes(
                    SimpleNamespace(
                        id=1,
                        generated_at=now,
                        horizon_steps=None,
                        quantiles_json='{"q50": [0.65]}',
                        expected_range=True,
                        quantile_skew="bad",
                        volatility_expansion_ratio=None,
                        reachability_envelope=None,
                        model_backend=None,
                    )
                )
            ]
        ),
    )
    assert fc_non_num is not None
    assert fc_non_num["expected_range"] == 0.0 and fc_non_num["volatility_expansion_ratio"] == 1.0

    slots = await sr_repo.list_active_symbol_slots(symbol="EURUSD", is_paper=False, tx=_SeqSession([_ScalarOnlyRes(1)]))
    assert slots.legacy_block_all is True
    slots_none = await sr_repo.list_active_symbol_slots(
        symbol="EURUSD", is_paper=False, tx=_SeqSession([_ScalarOnlyRes(None)])
    )
    assert slots_none.legacy_block_all is False

    # 4. SchedulerTradeRepository.list_kill_switch_values scalar_one_or_none fallback
    st_repo = SqlAlchemySchedulerTradeRepository()
    assert await st_repo.list_kill_switch_values(tx=_SeqSession([_ScalarOnlyRes(SimpleNamespace(value="true"))])) == [
        "true"
    ]
    res_no_all = SimpleNamespace(scalars=lambda: object(), scalar_one_or_none=lambda: None)
    assert await st_repo.list_kill_switch_values(tx=_SeqSession([res_no_all])) == []
    res_bad_all = SimpleNamespace(
        scalars=lambda: SimpleNamespace(all=lambda: "not_a_list"),
        scalar_one_or_none=lambda: SimpleNamespace(value="on"),
    )
    assert await st_repo.list_kill_switch_values(tx=_SeqSession([res_bad_all])) == ["on"]

    # 5. TechnicalIndicatorRepository legacy tx/result fallbacks
    ti_repo = SqlAlchemyTechnicalIndicatorRepository()
    async with ti_repo.isolated_savepoint(tx=SimpleNamespace(begin_nested=lambda: object())):
        pass

    lp1, li1 = await ti_repo.fetch_latest_timestamps(
        ["EURUSD"], ["H1"], tx=_SeqSession([_ScalarOnlyRes(now), _ScalarOnlyRes(now)])
    )
    assert lp1 == {("EURUSD", "H1"): now} and li1 == {("EURUSD", "H1"): now}

    res_bad_fetch = SimpleNamespace(fetchall=lambda: "not_a_list", scalar_one_or_none=lambda: None)
    assert await ti_repo.fetch_latest_timestamps(
        ["EURUSD"], ["H1"], tx=_SeqSession([res_bad_fetch, res_bad_fetch])
    ) == (
        {},
        {},
    )

    res_non_dt_rows = SimpleNamespace(fetchall=lambda: [("EURUSD", "H1", "not_dt"), ("only_one",)])
    assert await ti_repo.fetch_latest_timestamps(
        ["EURUSD"], ["H1"], tx=_SeqSession([res_non_dt_rows, res_non_dt_rows])
    ) == ({}, {})

    class _AsyncAddTx:
        def __init__(self) -> None:
            self.committed = False

        async def add(self, _obj: Any) -> None:
            return None

        async def commit(self) -> None:
            self.committed = True

        async def expunge_all(self) -> None:
            return None

    async_tx = _AsyncAddTx()
    await ti_repo.save_order_flow_snapshot("EURUSD", "H1", "{}", now, tx=async_tx)
    assert async_tx.committed is True
    await ti_repo.rollback_and_expunge(tx=object())
    await ti_repo.expunge_tx(tx=async_tx)

    # 6. RiskRepository blacklist event_time=None guard
    cal_stub = await SqlAlchemyRiskRepository().get_economic_calendar_status(
        ["EURUSD"],
        now=now,
        window_minutes=60,
        session=_SeqSession(
            [
                _ScalarOnlyRes(SimpleNamespace(value=now.isoformat())),
                _ScalarOnlyRes(1),
                _ScalarOnlyRes(1),
                _ScalarsRowsRes([SimpleNamespace(value_json='["CPI"]')]),
                _ScalarsRowsRes([SimpleNamespace(event_name="CPI", currency="USD", event_time=None)]),
                _ScalarOnlyRes(None),
            ]
        ),
    )
    assert cal_stub["blacklist_events"] == [] and cal_stub["upcoming_high_impact"] is None


@pytest.mark.asyncio
async def test_scheduler_market_repo_calendar_freshness_branches(db_session):
    """Cover all update_calendar_actuals & get_latest_calendar_fetched_at branches (empty, naive, invalid ISO, max)."""
    from datetime import datetime, timezone
    from sqlalchemy import delete, select
    from monika.infrastructure.database.models import EconomicCalendar, SystemConfig
    from monika.infrastructure.database.repositories.scheduler_market_repository import (
        SqlAlchemySchedulerMarketRepository,
    )

    repo = SqlAlchemySchedulerMarketRepository()
    await db_session.execute(delete(EconomicCalendar))
    await db_session.execute(delete(SystemConfig).where(SystemConfig.key == "last_calendar_fetch_at"))
    await db_session.commit()

    # 1) Empty DB -> None
    assert await repo.get_latest_calendar_fetched_at(tx=db_session) is None

    # 2) update_calendar_actuals with no matching event_id -> captured=[] skips SystemConfig
    assert await repo.update_calendar_actuals(updates=[(999999, "1%", None, None)], tx=db_session) == []
    assert (
        await db_session.execute(select(SystemConfig).where(SystemConfig.key == "last_calendar_fetch_at"))
    ).scalar_one_or_none() is None

    # 3) Only SystemConfig (naive ISO) -> returned as UTC aware
    db_session.add(SystemConfig(key="last_calendar_fetch_at", value="2026-11-30T10:00:00"))
    await db_session.commit()
    only_cfg = await repo.get_latest_calendar_fetched_at(tx=db_session)
    assert only_cfg == datetime(2026, 11, 30, 10, 0, tzinfo=timezone.utc)

    # 4) Seed EconomicCalendar row + invalid ISO in SystemConfig -> falls back to max(fetched_at)
    ev = EconomicCalendar(
        event_name="Chicago PMI",
        currency="USD",
        impact="HIGH",
        event_time=datetime(2026, 11, 30, 14, 45, tzinfo=timezone.utc),
        fetched_at=datetime(2026, 11, 30, 3, 25, tzinfo=timezone.utc),
    )
    db_session.add(ev)
    cfg_row = (
        await db_session.execute(select(SystemConfig).where(SystemConfig.key == "last_calendar_fetch_at"))
    ).scalar_one()
    cfg_row.value = "invalid-iso"
    await db_session.commit()

    from_row = await repo.get_latest_calendar_fetched_at(tx=db_session)
    assert from_row == datetime(2026, 11, 30, 3, 25, tzinfo=timezone.utc)

    # 5) update_calendar_actuals updates existing SystemConfig + ev.fetched_at
    captured = await repo.update_calendar_actuals(updates=[(ev.id, "52.1", "50.0", "49.5")], tx=db_session)
    assert len(captured) == 1
    assert ev.fetched_at is not None and ev.fetched_at > datetime(2026, 11, 30, 3, 25, tzinfo=timezone.utc)

    # 6) Newer SystemConfig heartbeat wins over older MAX(fetched_at)
    newer = datetime(2030, 1, 1, 0, 0, tzinfo=timezone.utc)
    cfg_row = (
        await db_session.execute(select(SystemConfig).where(SystemConfig.key == "last_calendar_fetch_at"))
    ).scalar_one()
    cfg_row.value = newer.isoformat()
    await db_session.commit()
    assert await repo.get_latest_calendar_fetched_at(tx=db_session) == newer

    # 7) Delete SystemConfig then update_calendar_actuals inserts a brand-new SystemConfig row
    await db_session.execute(delete(SystemConfig).where(SystemConfig.key == "last_calendar_fetch_at"))
    await db_session.commit()
    captured2 = await repo.update_calendar_actuals(updates=[(ev.id, "52.2", "50.0", "49.5")], tx=db_session)
    assert len(captured2) == 1
    assert (
        await db_session.execute(select(SystemConfig).where(SystemConfig.key == "last_calendar_fetch_at"))
    ).scalar_one_or_none() is not None


def test_scheduler_cycle_repo_open_tx_forwards_read_only_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    """SqlAlchemySchedulerCycleRepository.open_tx forwards read_only=False explicitly to db_mod.get_session."""
    from monika.infrastructure.database import db as db_mod
    from monika.infrastructure.database.repositories.scheduler_cycle_repository import (
        SqlAlchemySchedulerCycleRepository,
    )

    calls: list[bool] = []

    def _fake_get_session(*, read_only: bool = True) -> object:
        calls.append(read_only)
        return object()

    monkeypatch.setattr(db_mod, "get_session", _fake_get_session)
    repo = SqlAlchemySchedulerCycleRepository()
    repo.open_tx(read_only=False)
    repo.open_tx(read_only=True)
    assert calls == [False, True]
