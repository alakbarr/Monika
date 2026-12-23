"""Tests for Commit 3: Phase C (Trailing/PaperTracker/AI Risk Multiplier) & Phase D (Closed Bars/London Gold/Equities)."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from hypothesis import given, settings as h_settings, strategies as st

import monika.core.primitives.clock as clock
from monika.application.analysis.strategies.base_strategy import CandleDict
from monika.application.analysis.strategies.connors_rsi2_equity import ConnorsRsi2EquityStrategy
from monika.application.analysis.strategies.london_gold_breakout import LondonGoldBreakoutStrategy
from monika.application.analysis.strategies.pretrade_gate import evaluate_pretrade_gate
from monika.application.backtest.outcome_evaluator import OutcomeEvaluator
from monika.application.bootstrap import ensure_risk_ports_registered
from monika.application.scheduler.edge_strategy_runner import EdgeStrategyRunner
from monika.application.scheduler.market_data_scheduler import MarketDataScheduler
from monika.application.scheduler.trailing_stop_manager import TrailingStopManager
from monika.application.services.market_snapshot_service import MarketSnapshotService
from monika.application.analytics.paper_tracker import _SL_UPDATED_AT, PaperTracker
from monika.core.primitives.event_bus import TickPriceEvent
from monika.core.risk.quant_scorecard import AI_DISCRETIONARY_SLOT
from monika.core.risk.trailing_math import AI_R_RATCHET_MODE, AI_R_RATCHET_OVERRIDE, compute_r_ratchet_stop
from monika.domain.execution.order_emulator import ClientOrderEmulator
from monika.domain.market.candle_ring_buffer import RingBufferHub
from monika.domain.risk.position_sizing import PositionSizer
from monika.domain.risk.risk_gate import RiskGate
from monika.infrastructure.database.models import (
    AssetAnalysis,
    BacktestTrade,
    PaperTradeRecord,
    Position,
    PriceOHLCV,
    VIXData,
)


@pytest.fixture(autouse=True)
def _reset_caches():
    _SL_UPDATED_AT.clear()
    MarketSnapshotService.reset()
    RingBufferHub.get_instance().clear() if hasattr(RingBufferHub.get_instance(), "clear") else None
    yield
    _SL_UPDATED_AT.clear()
    MarketSnapshotService.reset()


@pytest.mark.asyncio
async def test_consecutive_losses_scoped_by_strategy_slot(db_session):
    """AI SL hits must not trigger consecutive-loss rejection or scaling requirement on asia_brk_metals."""
    now = datetime(2026, 6, 10, 12, 0, tzinfo=timezone.utc)
    for i in range(4):
        db_session.add(
            PaperTradeRecord(
                symbol="XAUUSD",
                direction="buy",
                entry_price=2600.0 + i,
                stop_loss=2590.0,
                initial_stop_loss=2590.0,
                take_profit=2620.0,
                risk_pct=1.0,
                status="closed",
                exit_reason="sl_hit",
                pnl_pct=-1.0,
                opened_at=now - timedelta(hours=10 - i),
                closed_at=now - timedelta(hours=8 - i),
                source_strategy_id=AI_DISCRETIONARY_SLOT,
                decision_source="llm_stage2",
            )
        )
    await db_session.commit()

    settings = {
        "trading": {
            "paper_trading": {"enabled": True, "streak_loss_policy": "strict"},
            "risk": {"max_consecutive_losses_per_symbol": 3},
        }
    }
    gate = RiskGate(settings=settings)
    with clock.frozen_time(now):
        ok_quant, msg_quant = await gate._check_consecutive_losses(
            db_session, "XAUUSD", is_paper=True, source_strategy_id="asia_brk_metals"
        )
        ok_ai, msg_ai = await gate._check_consecutive_losses(
            db_session, "XAUUSD", is_paper=True, source_strategy_id=AI_DISCRETIONARY_SLOT
        )

    assert ok_quant is True, msg_quant
    assert "0/3" in msg_quant
    assert ok_ai is False, msg_ai


@pytest.mark.asyncio
async def test_copula_tail_risk_respects_as_of_upper_bound(db_session):
    """_check_copula_tail_risk must never query future OHLCV rows beyond simulated as_of timestamp."""
    as_of = datetime(2026, 5, 1, 12, 0, tzinfo=timezone.utc)
    # Seed 50 future H1 rows after as_of with identical sharp crashes on XAUUSD & EURUSD
    # and only 10 past rows before as_of (insufficient history -> passes safely).
    for i in range(10):
        ts = as_of - timedelta(hours=10 - i)
        db_session.add(
            PriceOHLCV(
                symbol="XAUUSD",
                timeframe="H1",
                timestamp=ts,
                open=2500.0,
                high=2505.0,
                low=2495.0,
                close=2500.0 + i,
                volume=100.0,
            )
        )
        db_session.add(
            PriceOHLCV(
                symbol="EURUSD",
                timeframe="H1",
                timestamp=ts,
                open=1.10,
                high=1.11,
                low=1.09,
                close=1.10 + i * 0.001,
                volume=100.0,
            )
        )

    for i in range(1, 51):
        ts = as_of + timedelta(hours=i)
        crash = 0.90 if i % 5 == 0 else 1.01
        db_session.add(
            PriceOHLCV(
                symbol="XAUUSD",
                timeframe="H1",
                timestamp=ts,
                open=2500.0,
                high=2510.0,
                low=2200.0,
                close=2500.0 * (crash ** (i % 6)),
                volume=100.0,
            )
        )
        db_session.add(
            PriceOHLCV(
                symbol="EURUSD",
                timeframe="H1",
                timestamp=ts,
                open=1.10,
                high=1.11,
                low=0.95,
                close=1.10 * (crash ** (i % 6)),
                volume=100.0,
            )
        )
    await db_session.commit()

    ensure_risk_ports_registered()
    gate = RiskGate(settings={"trading": {"paper_trading": {"enabled": True}}})
    ok, reason = await gate._check_copula_tail_risk(
        db_session,
        "XAUUSD",
        simulated_positions=[{"symbol": "EURUSD", "direction": "buy"}],
        as_of=as_of,
        is_paper=True,
    )
    assert ok is True
    assert "Insufficient candle history" in reason


@given(
    ai_mult=st.floats(min_value=0.1, max_value=1.5, allow_nan=False, allow_infinity=False),
    equity=st.floats(min_value=10000.0, max_value=100000.0, allow_nan=False, allow_infinity=False),
)
@h_settings(max_examples=40, deadline=None)
def test_property_ai_risk_multiplier_bounds_and_quant_isolation(ai_mult: float, equity: float):
    """ai_risk_multiplier scales only hybrid AI discretionary sizing and respects ceiling & min-lot fail-closed."""
    settings = {
        "trading": {
            "decision_mode": "hybrid",
            "risk": {
                "risk_percent_per_trade": 1.0,
                "dynamic_risk_max_pct": 1.0,
                "max_risk_amount_usd": None,
                "vix_risk_adjustment": False,
                "ai_risk_multiplier": ai_mult,
            },
        }
    }
    sizer = PositionSizer(settings=settings)
    ai_res = sizer.calculate(
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1000,
        stop_loss=1.0950,
        take_profit=1.1150,
        account_equity=equity,
        enforce_risk_ceiling=True,
        source_strategy_id=AI_DISCRETIONARY_SLOT,
        decision_source="llm_stage2",
        is_ai_discretionary=True,
    )
    quant_res = sizer.calculate(
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1000,
        stop_loss=1.0950,
        take_profit=1.1150,
        account_equity=equity,
        enforce_risk_ceiling=True,
        source_strategy_id="asia_brk_metals",
        decision_source="quant",
    )

    assert ai_res.is_valid is True
    assert quant_res.is_valid is True
    expected_cap = 1.0 * min(1.0, ai_mult)
    assert ai_res.risk_percent <= expected_cap + 1e-3
    # Quant sizing must NEVER be reduced when ai_risk_multiplier < 1.0
    assert quant_res.risk_percent >= ai_res.risk_percent - 1e-4 or ai_mult >= 1.0


def test_min_lot_budget_fail_closed_under_ai_risk_multiplier():
    """Tiny equity with low ai_risk_multiplier must reject instead of rounding up above budget."""
    sizer = PositionSizer(
        settings={
            "trading": {
                "decision_mode": "hybrid",
                "risk": {
                    "risk_percent_per_trade": 1.0,
                    "vix_risk_adjustment": False,
                    "ai_risk_multiplier": 0.5,
                },
            }
        }
    )
    res = sizer.calculate(
        symbol="XAUUSD",
        direction="buy",
        entry_price=2600.0,
        stop_loss=2570.0,  # 30.0 dist -> 0.01 lot = $30 risk, whereas 0.5% of $1000 = $5 budget
        take_profit=2660.0,
        account_equity=1000.0,
        enforce_risk_ceiling=True,
        is_ai_discretionary=True,
    )
    assert res.is_valid is False
    assert res.recommended_lots == 0.0


@pytest.mark.asyncio
async def test_shared_r_ratchet_parity_across_all_four_engines(db_session):
    """ClientOrderEmulator, TrailingStopManager, PaperTracker, and OutcomeEvaluator share exact AI R-ratchet levels."""
    entry = 2600.0
    init_sl = 2580.0  # 1R = 20.0
    tp = 2660.0
    # +1.35R = 2627.0 -> SL = 2600 + 0.25*20 = 2605.0
    # +1.75R = 2635.0 -> SL = 2600 + 1.00*20 = 2620.0
    sl_t1, r1 = compute_r_ratchet_stop(
        direction="buy",
        entry_price=entry,
        initial_sl=init_sl,
        current_sl=init_sl,
        favorable_price=2627.0,
        override_cfg=AI_R_RATCHET_OVERRIDE,
    )
    assert sl_t1 == pytest.approx(2605.0)
    assert "be_triggered" in r1

    sl_t2, r2 = compute_r_ratchet_stop(
        direction="buy",
        entry_price=entry,
        initial_sl=init_sl,
        current_sl=sl_t1,
        favorable_price=2635.0,
        override_cfg=AI_R_RATCHET_OVERRIDE,
    )
    assert sl_t2 == pytest.approx(2620.0)
    assert "r_ratchet" in r2

    # 1. ClientOrderEmulator parity
    emulator = ClientOrderEmulator(settings={})
    emulator._dispatch_sl_modification = AsyncMock(return_value=True)
    await emulator.register_position(
        ticket=901,
        symbol="XAUUSD",
        direction="buy",
        entry_price=entry,
        current_sl=init_sl,
        atr=10.0,
        metadata={"initial_sl": init_sl, "trailing_override": AI_R_RATCHET_OVERRIDE},
    )
    pos_mem = emulator.get_all_tracked()[901]
    adj1 = await emulator.on_tick(TickPriceEvent(symbol="XAUUSD", bid=2627.0, ask=2627.2, last=2627.0))
    assert len(adj1) == 1 and pos_mem.current_sl == pytest.approx(2605.0)
    assert pos_mem.breakeven_activated is True
    adj2 = await emulator.on_tick(TickPriceEvent(symbol="XAUUSD", bid=2635.0, ask=2635.2, last=2635.0))
    assert len(adj2) == 1 and pos_mem.current_sl == pytest.approx(2620.0)
    assert pos_mem.trailing_activated is True

    # 2. TrailingStopManager parity
    tsm = TrailingStopManager(settings={"trading": {"risk": {"trailing_stop": {"enabled": True}}}})
    db_pos = Position(
        mt5_ticket=901,
        symbol="XAUUSD",
        direction="buy",
        volume=0.1,
        entry_price=entry,
        sl=init_sl,
        tp=tp,
        opened_at=datetime(2026, 6, 1, 8, 0, tzinfo=timezone.utc),
        status="open",
        is_paper=True,
        trailing_override_json=json.dumps(AI_R_RATCHET_OVERRIDE),
    )
    db_session.add(db_pos)
    await db_session.flush()
    handled1, tsm_sl1, _, _ = await tsm._evaluate_custom_exit_mode(
        session=db_session,
        pos=db_pos,
        override_cfg=AI_R_RATCHET_OVERRIDE,
        current_price=2627.0,
        entry=entry,
        current_sl=init_sl,
        atr=10.0,
    )
    assert handled1 is True and tsm_sl1 == pytest.approx(2605.0)
    handled2, tsm_sl2, _, _ = await tsm._evaluate_custom_exit_mode(
        session=db_session,
        pos=db_pos,
        override_cfg=AI_R_RATCHET_OVERRIDE,
        current_price=2635.0,
        entry=entry,
        current_sl=tsm_sl1,
        atr=10.0,
    )
    assert handled2 is True and tsm_sl2 == pytest.approx(2620.0)
    db_pos.status = "closed"
    await db_session.flush()

    # 3. PaperTracker durable SL ratchet + restart watermark + no same-bar premature stop + Position.sl sync
    t_open = datetime(2026, 6, 1, 8, 0, tzinfo=timezone.utc)
    bar1_ts = datetime(2026, 6, 1, 8, 15, tzinfo=timezone.utc)
    bar2_ts = datetime(2026, 6, 1, 8, 30, tzinfo=timezone.utc)
    ana = AssetAnalysis(
        symbol="XAUUSD",
        decision="buy",
        entry_price=entry,
        stop_loss=init_sl,
        take_profit=tp,
        confidence=0.85,
        confluence_score=12,
        source_strategy_id=AI_DISCRETIONARY_SLOT,
        decision_source="llm_stage2",
        generated_at=t_open,
    )
    db_session.add(ana)
    await db_session.flush()
    linked_pos = Position(
        analysis_id=ana.id,
        mt5_ticket=902,
        symbol="XAUUSD",
        direction="buy",
        volume=0.1,
        entry_price=entry,
        sl=init_sl,
        tp=tp,
        opened_at=t_open,
        status="open",
        is_paper=True,
        source_strategy_id=AI_DISCRETIONARY_SLOT,
        decision_source="llm_stage2",
        trailing_override_json=json.dumps(AI_R_RATCHET_OVERRIDE),
    )
    pt = PaperTradeRecord(
        analysis_id=ana.id,
        symbol="XAUUSD",
        direction="buy",
        entry_price=entry,
        initial_stop_loss=init_sl,
        stop_loss=init_sl,
        take_profit=tp,
        risk_pct=1.0,
        initial_risk_pct=1.0,
        opened_at=t_open,
        status="open",
        source_strategy_id=AI_DISCRETIONARY_SLOT,
        decision_source="llm_stage2",
        trailing_override_json=json.dumps(AI_R_RATCHET_OVERRIDE),
    )
    db_session.add_all([linked_pos, pt])
    # Bar1 reaches 2627.0 (+1.35R) while its low (2604.0) is below the new BE lock 2605.0 -> must NOT close on bar1!
    db_session.add(
        PriceOHLCV(
            symbol="XAUUSD",
            timeframe="M15",
            timestamp=bar1_ts,
            open=2605.0,
            high=2627.0,
            low=2604.0,
            close=2625.0,
            volume=100.0,
        )
    )
    await db_session.commit()

    tracker = PaperTracker(settings={"trading": {"decision_mode": "hybrid", "paper_trading": {"enabled": True}}})
    with clock.frozen_time(bar1_ts + timedelta(minutes=1)):
        closed1 = await tracker.check_and_close_trades(db_session)
    assert closed1 == []
    await db_session.refresh(pt)
    await db_session.refresh(linked_pos)
    assert pt.status == "open"
    assert pt.stop_loss == pytest.approx(2605.0)
    assert linked_pos.sl == pytest.approx(2605.0)
    ov_saved = json.loads(pt.trailing_override_json)
    assert ov_saved.get("mode") == AI_R_RATCHET_MODE
    assert "sl_updated_at" in ov_saved

    # Simulate process restart (clear in-memory watermark) -> bar1 must NOT trigger false SL hit!
    _SL_UPDATED_AT.clear()
    db_session.add(
        PriceOHLCV(
            symbol="XAUUSD",
            timeframe="M15",
            timestamp=bar2_ts,
            open=2625.0,
            high=2635.5,
            low=2624.0,
            close=2633.0,
            volume=100.0,
        )
    )
    await db_session.commit()
    with clock.frozen_time(bar2_ts + timedelta(minutes=1)):
        closed2 = await tracker.check_and_close_trades(db_session)
    assert closed2 == []
    await db_session.refresh(pt)
    assert pt.stop_loss == pytest.approx(2620.0)

    # 4. OutcomeEvaluator parity
    ev = OutcomeEvaluator(settings={"trading": {"decision_mode": "hybrid"}}, apply_costs=False)
    bt_trade = BacktestTrade(
        symbol="XAUUSD",
        direction="buy",
        entry_time=t_open,
        entry_price=entry,
        stop_loss=init_sl,
        take_profit=tp,
        confidence=85,
        confluence_score=12,
        rationale="test",
        source_strategy_id=AI_DISCRETIONARY_SLOT,
        decision_source="llm_stage2",
        executed_lots=0.1,
    )
    # Add bar3 touching 2619.5 -> hits ratcheted 2620.0 SL -> be_sl_hit
    bar3_ts = datetime(2026, 6, 1, 8, 45, tzinfo=timezone.utc)
    db_session.add(
        PriceOHLCV(
            symbol="XAUUSD",
            timeframe="M15",
            timestamp=bar3_ts,
            open=2628.0,
            high=2629.0,
            low=2619.5,
            close=2621.0,
            volume=100.0,
        )
    )
    await db_session.commit()

    @asynccontextmanager
    async def _ev_sess():
        yield db_session

    with patch("monika.application.backtest.outcome_evaluator.get_session", _ev_sess):
        out = await ev.evaluate_trade(bt_trade, apply_costs=False)
    assert out["exit_reason"] == "be_sl_hit"
    assert out["exit_price"] == pytest.approx(2620.0)


@pytest.mark.asyncio
async def test_closed_bars_and_london_gold_breakout_window_6_to_9(db_session):
    """get_historical_candles excludes forming bars and london_gold_breakout evaluates hours (6,7,8,9)."""
    now_915 = datetime(2026, 6, 2, 9, 15, tzinfo=timezone.utc)
    # 30 closed H1 bars (up to 08:00 UTC) breaking upward in 08:00 bar, PLUS forming 09:00 bar crashing down!
    for h_back in range(30, 0, -1):
        ts = now_915.replace(minute=0, second=0, microsecond=0) - timedelta(hours=h_back)
        base = 2600.0
        o = base
        h = base + 3.0
        lo = base - 3.0
        c = base + 1.0
        if h_back == 1:  # 08:00 UTC closed breakout bar (range <= 1.45 ATR to satisfy anti-chase gate)
            o, h, lo, c = 2601.0, 2609.0, 2600.5, 2608.5
        db_session.add(
            PriceOHLCV(symbol="XAUUSD", timeframe="H1", timestamp=ts, open=o, high=h, low=lo, close=c, volume=100.0)
        )

    # Seed 20 closed D1 bars (ATR/close >= 1.35%) for causal D1 volatility regime gate
    for d_back in range(20, 0, -1):
        d_ts = now_915.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=d_back)
        db_session.add(
            PriceOHLCV(
                symbol="XAUUSD",
                timeframe="D1",
                timestamp=d_ts,
                open=2600.0,
                high=2630.0,
                low=2570.0,
                close=2600.0,
                volume=1000.0,
            )
        )

    # Seed 55 causal DXY rows for LondonGoldBreakout DXY/SMA50 regime filter
    from monika.infrastructure.database.models import DXYData

    for d_back in range(55, 0, -1):
        dxy_dt = now_915.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=d_back)
        db_session.add(DXYData(date=dxy_dt, close=100.0))

    # Forming 09:00 UTC bar (bearish reversal) MUST be ignored by closed_only=True
    db_session.add(
        PriceOHLCV(
            symbol="XAUUSD",
            timeframe="H1",
            timestamp=datetime(2026, 6, 2, 9, 0, tzinfo=timezone.utc),
            open=2614.0,
            high=2614.5,
            low=2580.0,
            close=2582.0,
            volume=50.0,
        )
    )
    await db_session.commit()

    strat = LondonGoldBreakoutStrategy(settings={})
    closed_candles = await strat.get_historical_candles(db_session, "XAUUSD", "H1", limit=40, as_of=now_915)
    last_ts = LondonGoldBreakoutStrategy.parse_candle_utc(closed_candles[-1]["timestamp"])
    assert last_ts == datetime(2026, 6, 2, 8, 0, tzinfo=timezone.utc)

    sig = await strat.evaluate(db_session, "XAUUSD", settings={}, as_of=now_915)
    assert sig.valid is True
    assert sig.direction == "buy"
    assert "macro_gate_exempt" not in sig.meta
    assert sig.meta.get("pretrade_profile") == "london_gold_brk"
    assert sig.meta.get("trailing_override", {}).get("skip_trade_plan") is True
    assert sig.meta.get("trailing_override", {}).get("mode") == "london_gold_intraday"

    allowed, reason = await evaluate_pretrade_gate(db_session, "XAUUSD", {}, as_of=now_915, signal=sig)
    assert (allowed, reason) == (True, "ok:london_gold_brk")


@pytest.mark.asyncio
async def test_connors_rsi2_reads_d1_asset_market_snapshot_and_runner_polls_open_window(db_session):
    """ConnorsRsi2Equity reads D1 AssetMarketSnapshot attrs and EdgeStrategyRunner polls only in 09:30-09:45 ET."""
    # Summer EDT (UTC-4): 2026-06-03 09:35 ET = 13:35 UTC
    open_utc = datetime(2026, 6, 3, 13, 35, tzinfo=timezone.utc)
    MarketSnapshotService.get_instance().set_snapshot(
        "#AAPL",
        "D1",
        timestamp=open_utc,
        open_=182.80,
        high=182.90,
        low=182.70,
        close=182.80,
        volume=1000.0,
        indicators={"ask": 182.80, "bid": 182.70},
    )
    MarketSnapshotService.get_instance().set_snapshot(
        "US500",
        "D1",
        timestamp=open_utc,
        open_=5152.0,
        high=5155.0,
        low=5148.0,
        close=5152.0,
        volume=1000.0,
        indicators={"ask": 5152.0, "bid": 5151.0},
    )

    # Seed 165 closed D1 bars for #AAPL and US500 ending yesterday (monotonic weekdays)
    eq_bars = []
    spx_bars = []
    bar_dates = []
    cur_d = open_utc.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=1)
    while len(bar_dates) < 165:
        if cur_d.weekday() < 5:
            bar_dates.append(cur_d)
        cur_d -= timedelta(days=1)
    bar_dates.reverse()
    for idx, bar_dt in enumerate(bar_dates):
        px = 169.0 + idx * 0.1
        if idx == len(bar_dates) - 2:
            px -= 0.2
        elif idx == len(bar_dates) - 1:
            px -= 0.6  # crisp 2-day pullback for RSI(2) <= 25 while remaining > SMA150 and within 1.5*ATR14 of 184.05
        eq_bars.append(
            CandleDict(
                {
                    "timestamp": bar_dt.isoformat(),
                    "open": px,
                    "high": px + 3.5,
                    "low": px - 3.5,
                    "close": px,
                    "volume": 100.0,
                }
            )
        )
        spx_px = 5010.0 + idx
        if idx == len(bar_dates) - 2:
            spx_px -= 10.0
        elif idx == len(bar_dates) - 1:
            spx_px -= 22.0
        spx_bars.append(
            CandleDict(
                {
                    "timestamp": bar_dt.isoformat(),
                    "open": spx_px - 10.0,
                    "high": spx_px + 10.0,
                    "low": spx_px - 20.0,
                    "close": spx_px,
                    "volume": 100.0,
                }
            )
        )

    db_session.add(VIXData(date=open_utc - timedelta(hours=12), close=17.0))
    await db_session.flush()

    strat = ConnorsRsi2EquityStrategy(
        settings={
            "trading": {"decision_mode": "hybrid", "edge_strategy": {"connors_rsi2_equity": {"rsi_entry_max": 25.0}}}
        }
    )
    with (
        patch("monika.application.analysis.strategies.connors_rsi2_equity.clock.is_simulated", return_value=False),
        patch.object(
            strat,
            "get_historical_candles",
            side_effect=lambda s, sym, tf, lim, as_of=None, closed_only=True: spx_bars if sym == "US500" else eq_bars,
        ),
    ):
        sig = await strat.evaluate(db_session, "#AAPL", as_of=open_utc)
    assert sig.valid is True
    assert sig.entry_price == pytest.approx(182.80, abs=0.01)

    # EdgeStrategyRunner NYSE open quote poll & off-hours skip + MarketDataScheduler pre-open slot (08:30 ET)
    assert EdgeStrategyRunner._is_nyse_equity_open_window(open_utc) is True
    assert EdgeStrategyRunner._is_nyse_equity_open_window(datetime(2026, 6, 3, 2, 0, tzinfo=timezone.utc)) is False
    assert MarketDataScheduler._quant_d1_sync_slot(datetime(2026, 6, 3, 12, 35, tzinfo=timezone.utc)) == (
        "2026-06-03",
        "premarket",
    )  # 08:35 EDT

    MarketSnapshotService.reset()
    mock_mt5 = AsyncMock()
    mock_mt5.get_current_price = AsyncMock(return_value={"bid": 200.00, "ask": 200.04, "last": 200.02})
    sched_stub = SimpleNamespace(_mt5=mock_mt5)
    runner = EdgeStrategyRunner(settings={"trading": {"decision_mode": "hybrid"}}, market_data_scheduler=sched_stub)
    snap_svc = MarketSnapshotService.get_instance()
    snap_svc.set_snapshot(
        "#MSFT",
        "D1",
        timestamp=open_utc,
        open_=198.0,
        high=201.0,
        low=197.5,
        close=199.5,
        volume=12345.0,
    )
    count = await runner._poll_equity_open_snapshots(["#MSFT"], open_utc)
    assert count == 2
    snap_open = snap_svc.get_snapshot("#MSFT", "OPEN_QUOTE")
    assert snap_open is not None and snap_open.indicators.get("ask") == pytest.approx(200.04)
    assert snap_svc.get_snapshot("US500", "OPEN_QUOTE") is not None
    # Closed D1 candle must NOT be overwritten with volume=0.0
    snap_d1 = snap_svc.get_snapshot("#MSFT", "D1")
    assert snap_d1 is not None and snap_d1.volume == pytest.approx(12345.0)


@pytest.mark.asyncio
async def test_check_correlation_exposure_uses_normalized_risk_units_not_max_lot(db_session):
    """High max_lot_per_symbol (100.0) must not inflate DynamicCorrelationMatrix heat 100x past correlation_limit."""
    from unittest.mock import patch

    from monika.domain.risk.position_sizing import SizingResult
    from monika.domain.risk.risk_gate import RiskGate

    settings = {
        "trading": {
            "decision_mode": "hybrid",
            "allow_hedging": False,
            "risk": {
                "risk_percent_per_trade": 2.0,
                "max_lot_per_symbol": 100.0,
                "correlation_limit": 3,
                "correlation_threshold": 0.65,
                "max_portfolio_heat_pct": 21.5,
            },
        }
    }
    gate = RiskGate(settings=settings, mt5_client=None)
    existing_xau = [{"symbol": "XAUUSD", "direction": "sell", "volume": 0.04, "risk_pct": 1.5}]
    sizing_ok = SizingResult(
        symbol="XAUUSD",
        direction="sell",
        entry_price=2600.0,
        stop_loss=2630.0,
        take_profit=2540.0,
        account_equity=10000.0,
        risk_percent=2.0,
        risk_amount_usd=200.0,
        sl_distance_price=30.0,
        sl_distance_pips=300.0,
        pip_value_per_lot=10.0,
        raw_lots=0.066,
        recommended_lots=0.06,
        rr_ratio=2.0,
        is_valid=True,
    )
    corr_pair = {"XAUUSD": {"XAUUSD": 1.0}}
    with patch.object(gate.dynamic_correlation_matrix, "get_matrix", AsyncMock(return_value=corr_pair)):
        ok_two, reason_two = await gate.check_correlation_exposure(
            db_session,
            "XAUUSD",
            "sell",
            volume=0.06,
            simulated_positions=existing_xau,
            sizing=sizing_ok,
            account_equity=10000.0,
        )
        assert ok_two is True, f"Orthogonal 2nd XAUUSD falsely inflated with max_lot=100: {reason_two}"

        over_positions = [{"symbol": "XAUUSD", "direction": "sell", "volume": 0.05, "risk_pct": 2.0} for _ in range(3)]
        ok_four, reason_four = await gate.check_correlation_exposure(
            db_session,
            "XAUUSD",
            "sell",
            volume=0.05,
            simulated_positions=over_positions,
            sizing=sizing_ok,
            account_equity=10000.0,
        )
        assert ok_four is False
        assert "Correlated exposure limit exceeded" in reason_four
