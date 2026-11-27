"""Comprehensive Fase 4 Fortress, Scoping, Exits, and Property Invariant Tests."""

from __future__ import annotations

import json
import math
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from hypothesis import example, given, settings as hyp_settings
from hypothesis import strategies as st
from sqlalchemy import select

import monika.core.primitives.clock as clock
from monika.application.scheduler.position_exit_reviewer import PositionExitReviewer
from monika.application.scheduler.position_guardian import PositionGuardian
from monika.application.scheduler.position_state_cache import ActivePositionStateCache
from monika.application.scheduler.trailing_stop_manager import TrailingStopManager
from monika.application.scheduler.trigger_checker import TriggerChecker
from monika.application.analytics.paper_suspension import check_and_suspend_poor_performers
from monika.application.analytics.paper_tracker import PaperTracker
from monika.domain.execution.order_emulator import ClientOrderEmulator
from monika.domain.market.currency_utils import get_symbol_currencies
from monika.domain.market.instrument_identity import canonical_tick_symbol, symbol_query_aliases
from monika.domain.risk.portfolio_correlation_gate import filter_correlated_proposals
from monika.domain.risk.position_sizing import PositionSizer
from monika.domain.risk.risk_gate import RiskGate
from monika.domain.risk.trade_proposal import FortressAdmissionValidator, TradeProposal
from monika.infrastructure.database.models import (
    AssetAnalysis,
    EconomicCalendar,
    PaperTradeRecord,
    Position,
    PriceOHLCV,
    SystemConfig,
    TechnicalIndicator,
    TradeTrigger,
)


def _profile_b_settings() -> dict:
    return {
        "trading": {
            "decision_mode": "hybrid",
            "strategy_profile": "profile_b_optimal",
            "paper_trading": {"enabled": True, "initial_balance": 10000.0},
            "risk": {
                "risk_percent_per_trade": 1.25,
                "max_risk_amount_usd": None,
                "max_concurrent_positions": 14,
                "us_equity_max_concurrent": 12,
                "metals_max_concurrent": 2,
                "max_portfolio_heat_pct": 14.0,
                "max_weekly_drawdown_pct": 18.0,
                "max_daily_trades": 30,
                "min_rr_ratio": 1.5,
                "max_open_gap_atr": 1.5,
            },
        }
    }


def test_risk_gate_update_parameters_updates_all_fortress_limits() -> None:
    gate = RiskGate(settings=_profile_b_settings())
    gate.update_parameters(
        {
            "risk_percent_per_trade": 1.5,
            "max_concurrent_positions": 16,
            "max_daily_trades": 40,
            "max_portfolio_heat_pct": 18.0,
            "max_weekly_drawdown_pct": 22.0,
            "correlation_limit": 4,
            "us_equity_max_concurrent": 10,
            "slot_decay_weights": [1.0, 0.8, 0.5],
        }
    )
    assert gate.max_risk_pct == 1.5
    assert gate.max_concurrent == 16
    assert gate.max_daily_trades == 40
    assert gate.max_portfolio_heat_pct == 18.0
    assert gate.max_weekly_drawdown_pct == 22.0
    assert gate.correlation_limit == 4
    assert gate.us_equity_max_concurrent == 10
    assert gate.slot_decay_weights == [1.0, 0.8, 0.5]


@pytest.mark.asyncio
async def test_risk_gate_sync_risk_override_from_db_expires_ttl(db_session) -> None:
    expired_payload = {
        "max_risk_pct": 0.25,
        "expires_at": time.time() - 60.0,
    }
    db_session.add(SystemConfig(key="risk_override", value=json.dumps(expired_payload)))
    await db_session.commit()

    gate = RiskGate(settings=_profile_b_settings())
    await gate.sync_risk_override_from_db(db_session)

    remaining = (
        await db_session.execute(select(SystemConfig).where(SystemConfig.key == "risk_override"))
    ).scalar_one_or_none()
    assert remaining is None
    assert gate.max_risk_pct == 1.25


@pytest.mark.asyncio
async def test_risk_gate_scopes_no_duplicate_by_strategy_and_is_paper(db_session) -> None:
    settings = _profile_b_settings()
    gate = RiskGate(settings=settings)
    now = datetime(2026, 5, 1, 10, 0, tzinfo=timezone.utc)

    db_session.add(
        Position(
            symbol="XAUUSD",
            direction="buy",
            volume=0.1,
            entry_price=2400.0,
            sl=2380.0,
            tp=2440.0,
            status="open",
            is_paper=True,
            source_strategy_id="asia_brk_metals",
            mt5_ticket=1001,
            opened_at=now,
        )
    )
    db_session.add(
        Position(
            symbol="EURUSD",
            direction="buy",
            volume=0.1,
            entry_price=1.1000,
            sl=1.0950,
            tp=1.1100,
            status="open",
            is_paper=False,
            source_strategy_id="metals_donchian_trend",
            mt5_ticket=1002,
            opened_at=now,
        )
    )
    await db_session.commit()

    # Orthogonal strategy on XAUUSD is allowed in paper mode
    ok_ortho, _ = await gate._check_no_duplicate(
        db_session, "XAUUSD", is_paper=True, source_strategy_id="metals_donchian_trend"
    )
    assert ok_ortho is True

    # Same strategy + same paper scope is blocked
    ok_same, reason_same = await gate._check_no_duplicate(
        db_session, "XAUUSD", is_paper=True, source_strategy_id="asia_brk_metals"
    )
    assert ok_same is False
    assert "open position" in reason_same.lower() or "duplicate" in reason_same.lower()

    # Paper mode does not collide with live EURUSD position
    ok_paper_live_iso, _ = await gate._check_no_duplicate(
        db_session, "EURUSD", is_paper=True, source_strategy_id="metals_donchian_trend"
    )
    assert ok_paper_live_iso is True


def test_fortress_admission_validator_accepts_equity_cfd_lots() -> None:
    proposal = TradeProposal(
        proposal_id="eq_lot_test",
        symbol="#ABBV",
        direction="buy",
        entry_price=180.0,
        stop_loss=175.0,
        take_profit=188.0,
        lot_size=2.5,  # > Forex 1.0 cap, valid for contract_size=100 US equity CFDs
        account_equity=100000.0,
    )
    ok, reasons = FortressAdmissionValidator.validate_proposal(proposal)
    assert ok is True, f"Unexpected Fortress rejection: {reasons}"


@pytest.mark.asyncio
async def test_position_sizer_slot12_decay_exact_without_upclamp_and_pure_compounding(db_session) -> None:
    settings = _profile_b_settings()
    sizer = PositionSizer(settings)

    slot1 = await sizer.calculate_with_session(
        session=db_session,
        symbol="#ABBV",
        direction="buy",
        entry_price=180.0,
        stop_loss=175.0,
        take_profit=190.0,
        account_equity=50000.0,
        is_paper=True,
        deterministic_quant=True,
        slot_decay_multiplier=1.0,
    )
    slot12 = await sizer.calculate_with_session(
        session=db_session,
        symbol="#ABBV",
        direction="buy",
        entry_price=180.0,
        stop_loss=175.0,
        take_profit=190.0,
        account_equity=50000.0,
        is_paper=True,
        deterministic_quant=True,
        slot_decay_multiplier=0.25,
    )
    assert slot1.is_valid is True and slot12.is_valid is True
    # Pure % compounding: $50,000 * 1.25% = $625; slot 12 @ 0.25x = $156.25 (not clamped up to 0.30x)
    assert slot1.risk_percent == pytest.approx(1.25, rel=1e-3)
    assert slot12.risk_percent == pytest.approx(1.25 * 0.25, abs=0.02)
    assert slot12.recommended_lots <= slot1.recommended_lots * 0.26 + 0.01


@pytest.mark.asyncio
async def test_portfolio_correlation_gate_allows_12_us_equities_and_exempts_fx_usd_cap(db_session) -> None:
    now = datetime(2026, 5, 11, 14, 0, tzinfo=timezone.utc)
    for i in range(11):
        db_session.add(
            Position(
                symbol=f"#EQ{i}",
                direction="buy",
                volume=0.5,
                entry_price=100.0,
                sl=95.0,
                tp=110.0,
                status="open",
                is_paper=True,
                mt5_ticket=3000 + i,
                opened_at=now,
            )
        )
    await db_session.commit()

    proposals = [
        ("#ABBV", {"decision": "buy", "lot_size": 0.5, "confidence": 0.9, "entry_price": 180.0, "stop_loss": 175.0})
    ]
    approved, rejected = await filter_correlated_proposals(
        db_session,
        proposals,
        settings=_profile_b_settings(),
        is_paper=True,
    )
    assert len(approved) == 1
    assert rejected == []


def test_symbol_normalization_handles_hash_and_us_affixes() -> None:
    assert canonical_tick_symbol("#ABBV") == "ABBV"
    assert canonical_tick_symbol("#ADM.US") == "ADM"
    assert "#ABBV" in symbol_query_aliases("ABBV")
    assert "#ADM.US" in symbol_query_aliases("#ADM.US")
    assert ClientOrderEmulator.get_symbol_digits("#ABBV") == 2
    assert "XAG" in get_symbol_currencies("XAGUSD")
    assert get_symbol_currencies("#ABBV") == ("USD",)

    cache = ActivePositionStateCache()
    cache.update_snapshot(open_symbols={"#ABBV", "#ADM.US"})
    assert cache.has_open_position("ABBV") is True
    assert cache.has_open_position("#ABBV") is True
    assert cache.has_open_position("#ADM.US") is True


@pytest.mark.asyncio
async def test_order_emulator_respects_custom_modes() -> None:
    exec_mock = AsyncMock()
    exec_mock.modify_position_sl_tp = AsyncMock(return_value={"success": True})
    emu = ClientOrderEmulator(execution_service=exec_mock, settings=_profile_b_settings())

    # 1. equity_sma5_d1 must not be overwritten by generic tick ATR trailing
    await emu.register_position(
        ticket=501,
        symbol="#ABBV",
        direction="buy",
        entry_price=180.0,
        current_sl=176.0,
        atr=2.0,
        current_tp=190.0,
        metadata={"trailing_override_json": json.dumps({"mode": "equity_sma5_d1"})},
    )
    res_eq = await emu.on_tick(SimpleNamespace(symbol="#ABBV", bid=186.0, ask=186.05, last=186.0))
    assert res_eq == []

    # 2. metals_m15_be65 locks +0.15R when price hits +0.65R
    await emu.register_position(
        ticket=502,
        symbol="XAUUSD",
        direction="buy",
        entry_price=2400.0,
        current_sl=2390.0,
        atr=10.0,
        current_tp=2420.0,
        metadata={
            "initial_sl": 2390.0,
            "trailing_override_json": json.dumps({"mode": "metals_m15_be65", "be_trigger_r": 0.65, "be_lock_r": 0.15}),
        },
    )
    res_be = await emu.on_tick(SimpleNamespace(symbol="XAUUSD", bid=2406.6, ask=2406.8, last=2406.6))
    assert len(res_be) == 1
    assert res_be[0]["new_sl"] == pytest.approx(2401.5, abs=0.02)
    exec_mock.modify_position_sl_tp.assert_awaited_once()


@pytest.mark.asyncio
async def test_trailing_stop_manager_equity_sma5_d1_and_h4_ema20_trail(db_session) -> None:
    now = datetime(2026, 5, 11, 20, 5, tzinfo=timezone.utc)  # 16:05 EDT (after NYSE close)
    opened = datetime(2026, 5, 7, 13, 35, tzinfo=timezone.utc)

    # Seed D1 bars only (no H1 bars) where latest close (185.0) > SMA5
    closes = [180.0, 179.0, 178.0, 177.0, 185.0]
    for idx, c in enumerate(closes):
        ts = datetime(2026, 5, 5 + idx, 20, 0, tzinfo=timezone.utc)
        if ts.weekday() >= 5:
            ts = datetime(2026, 5, 11, 20, 0, tzinfo=timezone.utc)
        db_session.add(
            PriceOHLCV(
                symbol="#ABBV",
                timeframe="D1",
                timestamp=ts,
                open=c - 1.0,
                high=c + 1.0,
                low=c - 1.5,
                close=c,
                volume=0,
            )
        )
    db_session.add(
        TechnicalIndicator(
            symbol="#ABBV",
            timeframe="D1",
            timestamp=datetime(2026, 5, 11, 20, 0, tzinfo=timezone.utc),
            indicator_name="ATR_14",
            value_json="2.5",
        )
    )
    pos_eq = Position(
        symbol="#ABBV",
        direction="buy",
        volume=1.0,
        entry_price=177.5,
        sl=172.5,
        tp=190.0,
        status="open",
        is_paper=True,
        mt5_ticket=7001,
        opened_at=opened,
        trailing_override_json=json.dumps({"mode": "equity_sma5_d1", "max_hold_trading_days": 4}),
    )
    db_session.add(pos_eq)
    await db_session.commit()

    exec_mock = AsyncMock()
    exec_mock.close_position_by_ticket = AsyncMock(return_value={"success": True})
    mgr = TrailingStopManager(settings=_profile_b_settings(), execution_service=exec_mock)

    with clock.frozen_time(now):
        res = await mgr._check_position(db_session, pos_eq, current_price_override=185.0)

    assert res.get("action") == "closed"
    assert res.get("success") is True
    exec_mock.close_position_by_ticket.assert_awaited_once()

    # Now verify metals_h4_ema20_trail raises SL toward H4 EMA20 - 0.5*ATR at >= +1.2R
    h4_now = datetime(2026, 5, 11, 16, 15, tzinfo=timezone.utc)
    for k in range(30):
        c = 2380.0 + k * 2.0
        db_session.add(
            PriceOHLCV(
                symbol="XAUUSD",
                timeframe="H4",
                timestamp=h4_now - timedelta(hours=4 * (30 - k)),
                open=c - 1.0,
                high=c + 2.0,
                low=c - 2.0,
                close=c,
                volume=100,
            )
        )
    db_session.add(
        TechnicalIndicator(
            symbol="XAUUSD",
            timeframe="H4",
            timestamp=h4_now - timedelta(hours=4),
            indicator_name="ATR_14",
            value_json="10.0",
        )
    )
    pos_au = Position(
        symbol="XAUUSD",
        direction="buy",
        volume=0.1,
        entry_price=2400.0,
        sl=2380.0,
        tp=2500.0,
        status="open",
        is_paper=True,
        mt5_ticket=7002,
        opened_at=h4_now - timedelta(hours=20),
        trailing_override_json=json.dumps(
            {
                "mode": "metals_h4_ema20_trail",
                "trail_trigger_r": 1.2,
                "trail_ema_period": 20,
                "trail_atr_mult": 0.5,
                "max_hold_hours": 192,
            }
        ),
    )
    db_session.add(pos_au)
    await db_session.commit()

    exec_mock2 = AsyncMock()
    exec_mock2.modify_position_sl_tp = AsyncMock(return_value={"success": True})
    mgr2 = TrailingStopManager(settings=_profile_b_settings(), execution_service=exec_mock2)

    with clock.frozen_time(h4_now):
        res_au = await mgr2._check_position(db_session, pos_au, current_price_override=2445.0)

    assert res_au.get("success") is True
    assert res_au["new_sl"] > 2400.0


@pytest.mark.asyncio
async def test_position_guardian_exempts_equity_from_friday_and_usd_news(db_session) -> None:
    friday_utc = datetime(2026, 8, 28, 20, 40, tzinfo=timezone.utc)
    eq_pos = Position(
        id=91,
        symbol="#ABBV",
        direction="buy",
        volume=1.0,
        entry_price=180.0,
        sl=175.0,
        tp=190.0,
        status="open",
        is_paper=True,
        mt5_ticket=9101,
        trailing_override_json=json.dumps({"exempt_friday_close": True, "exempt_usd_news_close": True}),
    )
    guardian = PositionGuardian(
        settings={
            "trading": {
                "paper_trading": {"enabled": True},
                "weekend_management": {"strategy": "close_positions", "auto_close_friday_positions": True},
            }
        },
        execution_service=AsyncMock(),
    )

    mock_session = MagicMock()
    mock_exec = MagicMock()
    mock_exec.scalars.return_value.all.return_value = [eq_pos]
    mock_session.execute = AsyncMock(return_value=mock_exec)

    with (
        clock.frozen_time(friday_utc),
        patch("monika.application.scheduler.position_guardian.get_session") as mock_gs,
    ):
        mock_gs.return_value.__aenter__ = AsyncMock(return_value=mock_session)
        mock_gs.return_value.__aexit__ = AsyncMock(return_value=False)
        res_fri = await guardian.check_friday_close_protection()

    assert res_fri == {"positions_at_risk": 0}
    guardian.execution_service.close_position_by_ticket.assert_not_called()

    # Check USD news exemption via real DB query in check_and_protect
    db_session.add(
        Position(
            symbol="#ABBV",
            direction="buy",
            volume=1.0,
            entry_price=180.0,
            sl=175.0,
            tp=190.0,
            status="open",
            is_paper=True,
            mt5_ticket=9102,
            trailing_override_json=json.dumps({"mode": "equity_sma5_d1", "exempt_usd_news_close": True}),
        )
    )
    db_session.add(
        EconomicCalendar(
            event_name="US Non-Farm Payrolls",
            currency="USD",
            impact="high",
            event_time=friday_utc + timedelta(minutes=10),
        )
    )
    await db_session.commit()

    guardian2 = PositionGuardian(
        settings={
            "trading": {"paper_trading": {"enabled": True}},
            "news": {"position_guardian": {"enabled": True, "strategy": "close_before_news"}},
        },
        execution_service=AsyncMock(),
    )
    with (
        clock.frozen_time(friday_utc),
        patch("monika.application.scheduler.position_guardian.get_session") as mock_gs2,
    ):
        mock_gs2.return_value.__aenter__ = AsyncMock(return_value=db_session)
        mock_gs2.return_value.__aexit__ = AsyncMock(return_value=False)
        res_news = await guardian2.check_and_protect(emergency=True)

    assert res_news["action_taken"] is False


@pytest.mark.asyncio
async def test_position_exit_reviewer_skips_llm_for_deterministic_modes() -> None:
    per_asset_mock = AsyncMock()
    reviewer = PositionExitReviewer(settings=_profile_b_settings(), per_asset_stage=per_asset_mock)
    pos = Position(
        id=77,
        symbol="#ABBV",
        direction="buy",
        volume=1.0,
        entry_price=180.0,
        sl=175.0,
        tp=190.0,
        status="open",
        is_paper=True,
        source_strategy_id="connors_rsi2_equity",
        trailing_override_json=json.dumps({"mode": "equity_sma5_d1"}),
    )
    res = await reviewer._review_single_position(pos)
    assert res["action"] == "skipped_deterministic_exit"
    per_asset_mock.run_one.assert_not_called()


@pytest.mark.asyncio
async def test_trigger_checker_force_close_is_decision_free_and_retryable(db_session) -> None:
    now = datetime(2026, 5, 11, 18, 0, tzinfo=timezone.utc)
    ana = AssetAnalysis(
        symbol="XAUUSD",
        decision="buy",
        confidence=0.8,
        entry_price=2400.0,
        stop_loss=2390.0,
        take_profit=2420.0,
        price_at_analysis=2400.0,
        decision_source="edge_registry",
        source_strategy_id="asia_brk_metals",
    )
    db_session.add(ana)
    await db_session.flush()

    pos = Position(
        symbol="XAUUSD",
        direction="buy",
        volume=0.1,
        entry_price=2400.0,
        sl=2390.0,
        tp=2420.0,
        status="open",
        is_paper=True,
        mt5_ticket=8801,
        analysis_id=ana.id,
        opened_at=now - timedelta(hours=13),
    )
    pt = PaperTradeRecord(
        analysis_id=ana.id,
        symbol="XAUUSD",
        direction="buy",
        entry_price=2400.0,
        stop_loss=2390.0,
        take_profit=2420.0,
        initial_stop_loss=2390.0,
        initial_risk_pct=1.0,
        opened_at=now - timedelta(hours=13),
        status="open",
        risk_pct=1.0,
    )
    db_session.add(
        PriceOHLCV(
            symbol="XAUUSD",
            timeframe="M15",
            timestamp=now - timedelta(minutes=5),
            open=2404.0,
            high=2406.0,
            low=2403.0,
            close=2405.0,
            volume=50,
        )
    )
    trig = TradeTrigger(
        asset_analysis_id=ana.id,
        trigger_type="force_close",
        condition_json=json.dumps(
            {"symbol": "XAUUSD", "fire_at": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()}
        ),
        status="pending",
    )
    db_session.add_all([pos, pt, trig])
    await db_session.commit()

    exec_mock = AsyncMock()
    exec_mock.close_position_by_ticket = AsyncMock(return_value={"success": False, "error": "MT5 busy"})
    checker = TriggerChecker(settings=_profile_b_settings(), execution_service=exec_mock)

    class _NoCloseSessionCtx:
        async def __aenter__(self):
            return db_session

        async def __aexit__(self, *_a):
            return False

    with (
        clock.frozen_time(now),
        patch("monika.application.scheduler.trigger_checker.get_session", return_value=_NoCloseSessionCtx()),
        patch.object(checker, "validate_trigger_with_decision_model", new=AsyncMock()) as mock_decision,
    ):
        res1 = await checker.run_once()
        mock_decision.assert_not_called()
        assert res1["fired"] == 0
        await db_session.refresh(trig)
        assert trig.status == "pending"

        # Now broker succeeds -> both Position and PaperTradeRecord closed & trigger marked fired
        exec_mock.close_position_by_ticket = AsyncMock(return_value={"success": True})
        res2 = await checker.run_once()
        assert res2["fired"] == 1
        await db_session.refresh(trig)
        await db_session.refresh(pt)
        assert trig.status == "fired"
        assert pt.status == "closed"
        assert pt.exit_reason == "edge_max_hold"


@pytest.mark.asyncio
async def test_paper_tracker_handles_d1_equity_exit_swap_mode6_and_strategy_filter(db_session) -> None:
    open_dt = datetime(2026, 5, 4, 14, 0, tzinfo=timezone.utc)
    # Seed 5 D1 bars up to 2026-05-06 where May 6 close > SMA5
    bars = [
        (datetime(2026, 4, 30, 20, 0, tzinfo=timezone.utc), 182.0),
        (datetime(2026, 5, 1, 20, 0, tzinfo=timezone.utc), 181.0),
        (datetime(2026, 5, 4, 20, 0, tzinfo=timezone.utc), 178.0),
        (datetime(2026, 5, 5, 20, 0, tzinfo=timezone.utc), 177.0),
        (datetime(2026, 5, 6, 20, 0, tzinfo=timezone.utc), 186.0),
    ]
    for ts, close_px in bars:
        db_session.add(
            PriceOHLCV(
                symbol="#ABBV",
                timeframe="D1",
                timestamp=ts,
                open=close_px - 0.5,
                high=close_px + 1.0,
                low=close_px - 1.0,
                close=close_px,
                volume=0,
            )
        )

    pt_eq = PaperTradeRecord(
        symbol="#ABBV",
        direction="buy",
        entry_price=177.5,
        stop_loss=172.5,
        take_profit=195.0,
        initial_stop_loss=172.5,
        initial_risk_pct=1.25,
        accounting_status="ok",
        opened_at=open_dt,
        status="open",
        risk_pct=1.25,
        requested_lot=1.0,
        source_strategy_id="connors_rsi2_equity",
        trailing_override_json=json.dumps({"mode": "equity_sma5_d1", "max_hold_trading_days": 4}),
    )
    pt_other = PaperTradeRecord(
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1000,
        stop_loss=1.0950,
        take_profit=1.1100,
        initial_stop_loss=1.0950,
        initial_risk_pct=1.0,
        accounting_status="ok",
        opened_at=open_dt,
        closed_at=datetime(2026, 5, 6, 12, 0, tzinfo=timezone.utc),
        exit_reason="sl_hit",
        pnl_pct=-1.0,
        status="closed",
        risk_pct=1.0,
        source_strategy_id="legacy_ai",
    )
    db_session.add_all([pt_eq, pt_other])
    await db_session.commit()

    tracker = PaperTracker(_profile_b_settings())
    check_now = datetime(2026, 5, 7, 10, 0, tzinfo=timezone.utc)
    with clock.frozen_time(check_now):
        closed = await tracker.check_and_close_trades(db_session)
        assert len(closed) == 1
        assert closed[0]["exit_reason"] == "equity_sma5_d1"
        assert closed[0]["pnl_pct"] is not None and closed[0]["pnl_pct"] > 0

        stats_eq = await tracker.get_statistics(db_session, strategy_ids=["connors_rsi2_equity"])
        assert stats_eq["total_trades"] == 1
        assert stats_eq["win_rate_pct"] == 100.0


@pytest.mark.asyncio
async def test_paper_suspension_isolates_streaks_by_strategy(db_session) -> None:
    now = datetime(2026, 5, 11, 12, 0, tzinfo=timezone.utc)
    # 2 losses from asia_brk_metals and 2 losses from metals_donchian_trend -> neither hit 3
    for i in range(2):
        db_session.add(
            PaperTradeRecord(
                symbol="XAUUSD",
                direction="buy",
                entry_price=2400.0,
                stop_loss=2380.0,
                take_profit=2440.0,
                status="closed",
                exit_reason="sl_hit",
                pnl_pct=-1.0,
                opened_at=now - timedelta(hours=10 + i),
                closed_at=now - timedelta(hours=1 + i * 2),
                source_strategy_id="asia_brk_metals",
            )
        )
        db_session.add(
            PaperTradeRecord(
                symbol="XAUUSD",
                direction="sell",
                entry_price=2400.0,
                stop_loss=2420.0,
                take_profit=2360.0,
                status="closed",
                exit_reason="sl_hit",
                pnl_pct=-1.0,
                opened_at=now - timedelta(hours=12 + i),
                closed_at=now - timedelta(hours=2 + i * 2),
                source_strategy_id="metals_donchian_trend",
            )
        )
    await db_session.commit()

    settings = {
        "trading": {
            "auto_execute": True,
            "asset_universe": ["XAUUSD"],
            "paper_trading": {"streak_loss_policy": "strict", "suspension_hours": 12},
            "risk": {"max_consecutive_losses_per_symbol": 3},
        }
    }
    suspended = await check_and_suspend_poor_performers(db_session, settings)
    assert suspended == []


@given(
    equity=st.floats(min_value=2000.0, max_value=500000.0, allow_nan=False, allow_infinity=False),
    risk_pct=st.floats(min_value=0.25, max_value=2.5, allow_nan=False, allow_infinity=False),
    sl_dist=st.floats(min_value=1.0, max_value=20.0, allow_nan=False, allow_infinity=False),
    slot_idx=st.integers(min_value=0, max_value=11),
)
@example(equity=400040.0, risk_pct=2.5, sl_dist=1.0, slot_idx=0)
@example(equity=500000.0, risk_pct=2.5, sl_dist=1.0, slot_idx=0)
@hyp_settings(max_examples=40, deadline=None)
def test_hypothesis_slot_decay_risk_and_step_invariants(
    equity: float,
    risk_pct: float,
    sl_dist: float,
    slot_idx: int,
) -> None:
    schedule = [1.0, 1.0, 1.0, 1.0, 1.0, 0.75, 0.75, 0.50, 0.50, 0.35, 0.25, 0.25]
    # Schedule is monotonically non-increasing
    for k in range(1, len(schedule)):
        assert schedule[k] <= schedule[k - 1]

    mult = schedule[slot_idx]
    settings = {
        "trading": {
            "paper_trading": {"enabled": True},
            "risk": {
                "risk_percent_per_trade": risk_pct,
                "max_risk_amount_usd": None,
                "min_rr_ratio": 1.5,
            },
        }
    }
    sizer = PositionSizer(settings)
    spec = sizer._get_instrument_spec("#ABBV")
    assert spec is not None
    assert spec.max_lot == 500.0
    entry_px = 180.0
    sl_px = entry_px - sl_dist
    tp_px = entry_px + sl_dist * 1.6
    res = sizer.calculate(
        symbol="#ABBV",
        direction="buy",
        entry_price=entry_px,
        stop_loss=sl_px,
        take_profit=tp_px,
        account_equity=equity,
        is_paper=True,
        slot_decay_multiplier=mult,
        deterministic_quant=True,
    )
    assert not math.isnan(res.recommended_lots)
    if res.is_valid:
        step = spec.lot_step
        steps_count = res.recommended_lots / step
        assert abs(steps_count - round(steps_count)) < 1e-6
        assert spec.min_lot <= res.recommended_lots <= spec.max_lot
        expected_max_risk_usd = equity * (risk_pct / 100.0) * mult + 1.0  # floor rounding guarantees <= target
        assert res.risk_amount_usd <= expected_max_risk_usd + (sl_dist * 100.0 * step)


@pytest.mark.asyncio
async def test_execution_service_profile_graduation_gap_and_skip_trade_plan(db_session) -> None:
    from monika.application.execution.execution_service import ExecutionService
    from monika.infrastructure.database.models import NewsItem, TradePlan

    settings = _profile_b_settings()
    settings["trading"]["asset_universe"] = ["#ABBV", "XAUUSD"]
    now = datetime(2026, 5, 11, 14, 0, tzinfo=timezone.utc)

    # Seed D1 ATR & recent close for #ABBV so opening gap check has real ATR context
    db_session.add(
        PriceOHLCV(
            symbol="#ABBV",
            timeframe="D1",
            timestamp=now - timedelta(hours=12),
            open=178.0,
            high=181.0,
            low=177.0,
            close=180.0,
            volume=0,
        )
    )
    db_session.add(
        TechnicalIndicator(
            symbol="#ABBV",
            timeframe="D1",
            timestamp=now - timedelta(hours=12),
            indicator_name="ATR_14",
            value_json="2.5",
        )
    )
    db_session.add(
        NewsItem(
            source="rss_test",
            title="US Equities steady ahead of NYSE open",
            url="https://example.com/news/1",
            fetched_at=now - timedelta(minutes=30),
            published_at=now - timedelta(minutes=30),
        )
    )
    ana = AssetAnalysis(
        symbol="#ABBV",
        decision="buy",
        confidence=0.82,
        entry_price=182.0,  # 2.0/2.5 = 0.8x ATR opening gap (<= 1.5*ATR allowed)
        stop_loss=175.0,
        take_profit=193.0,
        price_at_analysis=180.0,
        decision_source="edge_registry",
        source_strategy_id="connors_rsi2_equity",
        confluence_factors_json=json.dumps(
            {
                "quant_scorecard": {
                    "scorecard_version": 1,
                    "strategy_id": "connors_rsi2_equity",
                    "direction": "buy",
                    "confidence": 0.82,
                    "rr_ratio": 1.57,
                    "valid": True,
                }
            }
        ),
    )
    db_session.add(ana)
    await db_session.commit()

    trailing_payload = json.dumps({"mode": "equity_sma5_d1", "max_hold_trading_days": 4, "skip_trade_plan": True})
    setattr(ana, "_trailing_override_json", trailing_payload)
    setattr(
        ana,
        "_trade_meta",
        {"slot_decay_multiplier": 0.25, "macro_gate_exempt": True, "trailing_override_json": trailing_payload},
    )

    mock_mt5 = MagicMock()
    mock_mt5.is_connected = True
    mock_mt5.get_current_price = AsyncMock(return_value={"bid": 182.0, "ask": 182.02, "time": now, "spread": 0.02})
    mock_mt5.get_spread = AsyncMock(
        return_value={"symbol": "#ABBV", "spread_points": 2.0, "spread_cost": 0.02, "bid": 182.0, "ask": 182.02}
    )
    mock_mt5.get_symbol_info = AsyncMock(
        return_value={
            "symbol": "#ABBV",
            "volume_min": 0.01,
            "volume_max": 100.0,
            "volume_step": 0.01,
            "contract_size": 100.0,
            "spread": 2,
            "point": 0.01,
            "digits": 2,
            "trade_tick_value": 1.0,
            "trade_tick_size": 0.01,
        }
    )
    mock_mt5.get_account_info = AsyncMock(
        return_value={
            "balance": 50000.0,
            "equity": 50000.0,
            "margin_free": 50000.0,
            "margin_mode": 2,
            "leverage": 100,
            "currency": "USD",
        }
    )
    mock_mt5.get_open_positions = AsyncMock(return_value=[])

    svc = ExecutionService(settings=settings, mt5_client=mock_mt5, dry_run=True)

    # Deterministic clock matching OHLCV seed so staleness & preflight gap checks pass cleanly
    with clock.frozen_time(now):
        res = await svc.execute_analysis(session=db_session, analysis=ana, account_equity=50000.0)
    assert res.executed is True, (
        f"Expected paper execution success, got: {res.risk_rejection_reasons} / {res.mt5_error}"
    )

    plans = (await db_session.execute(select(TradePlan).where(TradePlan.analysis_id == ana.id))).scalars().all()
    assert plans == []

    pts = (
        (await db_session.execute(select(PaperTradeRecord).where(PaperTradeRecord.analysis_id == ana.id)))
        .scalars()
        .all()
    )
    assert len(pts) == 1
    assert pts[0].source_strategy_id == "connors_rsi2_equity"
    assert pts[0].trailing_override_json == trailing_payload
