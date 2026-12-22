"""Commit 4 tests: Regime-gated london_gold_breakout (XAUUSD exclusive, 8-site wired, 5 exit engines)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import monika.core.primitives.clock as clock
from monika.application.analysis.council.cognitive_strategy_auditor import _TRACK2_BREAKOUT_STRATEGIES
from monika.application.analysis.strategies.london_gold_breakout import LondonGoldBreakoutStrategy
from monika.application.analytics.paper_fill_evaluator import PaperFillEvaluator
from monika.application.backtest._london_gold_outcome import evaluate_london_gold_bars, resolve_backtest_exit_config
from monika.application.scheduler.trailing_stop_manager import TrailingStopManager
from monika.core.risk.trailing_math import (
    LONDON_GOLD_INTRADAY_MODE,
    is_exempt_friday_management,
    is_mandatory_friday_cutoff_mode,
)
from monika.domain.ports.analytics_store_port import BarSnapshot
from monika.domain.risk._quant_sleeve_sizing import resolve_quant_sleeve_multiplier
from monika.domain.risk.evaluators._council_risk_helpers import (
    check_per_leg_position_cap,
    classify_engine_leg,
    scope_entries_to_engine_leg,
)
from monika.domain.risk.evaluators._xau_exclusivity import check_xau_metals_exclusivity
from monika.domain.risk.risk_gate import RiskGate


def _make_d1_bars(ref_utc: datetime, *, atr_pct: float = 0.020, count: int = 20) -> list[dict[str, Any]]:
    base_day = ref_utc.replace(hour=0, minute=0, second=0, microsecond=0)
    price = 2500.0
    span = price * atr_pct
    bars = []
    for i in range(count):
        ts = base_day - timedelta(days=(count - i))
        bars.append(
            {"timestamp": ts, "open": price, "high": price + span / 2.0, "low": price - span / 2.0, "close": price}
        )
    return bars


def _make_h1_bars(
    ref_utc: datetime, *, include_today_asia: bool = True, bullish_breakout: bool = True
) -> list[dict[str, Any]]:
    day0 = ref_utc.replace(hour=0, minute=0, second=0, microsecond=0)
    bars: list[dict[str, Any]] = []
    # 24 prior-day bars
    for h in range(24):
        ts = day0 - timedelta(hours=(24 - h))
        bars.append({"timestamp": ts, "open": 2500.0, "high": 2505.0, "low": 2495.0, "close": 2501.0})
    if include_today_asia:
        for h in range(1, 6):
            ts = day0 + timedelta(hours=h)
            bars.append({"timestamp": ts, "open": 2501.0, "high": 2506.0, "low": 2496.0, "close": 2502.0})
    # Current 07:00 UTC closed H1 bar
    ts_cur = day0 + timedelta(hours=7)
    if bullish_breakout:
        bars.append({"timestamp": ts_cur, "open": 2504.0, "high": 2525.0, "low": 2503.0, "close": 2522.0})
    else:
        bars.append({"timestamp": ts_cur, "open": 2502.0, "high": 2505.0, "low": 2498.0, "close": 2500.0})
    return bars


@pytest.mark.asyncio
async def test_london_gold_timezone_causal_d1_gate_no_stale_asia_and_override() -> None:
    """Verify utc_now.hour fix, causal D1 ATR% regime gate, fail-closed Asian bars, and trailing_override."""
    strat = LondonGoldBreakoutStrategy({"trading": {"edge_strategy": {"strategies": {"london_gold_breakout": {}}}}})
    assert strat.factor_family == "breakout_metals"
    assert strat.exit_style == LONDON_GOLD_INTRADAY_MODE
    assert strat.max_hold_hours == 14
    assert strat.min_d1_atr_pct == pytest.approx(0.0135)

    # Reject out-of-range param fail-closed
    with pytest.raises(ValueError, match="min_d1_atr_pct"):
        LondonGoldBreakoutStrategy(
            {"trading": {"edge_strategy": {"strategies": {"london_gold_breakout": {"min_d1_atr_pct": 0.50}}}}}
        )

    # 1. Timezone fix: 08:00+07:00 is 01:00 UTC (outside London window!)
    wib_tz = timezone(timedelta(hours=7))
    wib_08 = datetime(2026, 6, 10, 8, 0, tzinfo=wib_tz)
    sig_out = await strat.evaluate(None, "XAUUSD", as_of=wib_08)
    assert sig_out.valid is False and "outside_window" in sig_out.tags

    # 15:00+07:00 is 08:00 UTC (INSIDE London window!)
    wib_15 = datetime(2026, 6, 10, 15, 0, tzinfo=wib_tz)
    utc_08 = wib_15.astimezone(timezone.utc)

    # 2. Causal D1 ATR% below 1.35% -> rejected
    low_d1 = _make_d1_bars(utc_08, atr_pct=0.008)
    with patch.object(strat, "get_historical_candles", AsyncMock(return_value=low_d1)):
        sig_low_vol = await strat.evaluate(None, "XAUUSD", as_of=wib_15)
    assert sig_low_vol.valid is False and "d1_vol_regime_filtered" in sig_low_vol.tags

    # 3. Missing today's Asian bars -> fail closed (NO stale candles[-8:-1] fallback!)
    good_d1 = _make_d1_bars(utc_08, atr_pct=0.020)
    h1_no_asia = _make_h1_bars(utc_08, include_today_asia=False, bullish_breakout=True)
    with patch.object(strat, "get_historical_candles", AsyncMock(side_effect=[good_d1, h1_no_asia])):
        sig_no_asia = await strat.evaluate(None, "XAUUSD", as_of=wib_15)
    assert sig_no_asia.valid is False and "insufficient_asia_bars" in sig_no_asia.tags

    # 4. Valid London bullish breakout emits exact metadata (NO macro_gate_exempt, NO exempt_friday_close)
    h1_ok = _make_h1_bars(utc_08, include_today_asia=True, bullish_breakout=True)
    dxy_rows = [{"date": (utc_08 - timedelta(days=i)).isoformat(), "close": 100.0} for i in range(55)]
    fake_macro = SimpleNamespace(get_latest_dxy=AsyncMock(return_value=dxy_rows))
    with (
        patch.object(strat, "get_historical_candles", AsyncMock(side_effect=[good_d1, h1_ok])),
        patch(
            "monika.application.analysis.strategies.london_gold_breakout.get_macro_data_port",
            return_value=fake_macro,
        ),
    ):
        sig_ok = await strat.evaluate(None, "XAUUSD", as_of=wib_15)
    assert sig_ok.valid is True and sig_ok.direction == "buy"
    assert sig_ok.max_hold_minutes == 14 * 60
    assert "macro_gate_exempt" not in sig_ok.meta
    ov = sig_ok.meta["trailing_override"]
    assert ov == {
        "mode": LONDON_GOLD_INTRADAY_MODE,
        "max_hold_hours": 14,
        "friday_close_utc": "20:30",
        "skip_trade_plan": True,
    }
    ov_json = json.dumps(ov)
    assert is_mandatory_friday_cutoff_mode(ov_json) is True
    assert is_exempt_friday_management(ov_json, source_strategy_id="london_gold_breakout") is False


@pytest.mark.asyncio
async def test_xau_exclusivity_all_4_sources_and_quant_metals_leg_cap() -> None:
    """Exclusive XAUUSD rejects london_gold vs metals_donchian across all 4 sources; quant_metals leg isolated."""
    # 1. 4-tuple pending row with explicit default_symbol="XAUUSD"
    ok_pend, reason_pend = check_xau_metals_exclusivity(
        [("ord-1", "metals_donchian_trend", "buy", "edge_registry")],
        symbol="XAUUSD.m",
        source_strategy_id="london_gold_breakout",
        default_symbol="XAUUSD",
    )
    assert ok_pend is False and "Exclusive XAUUSD" in reason_pend

    # 2. Reverse direction: metals_donchian blocked when london_gold holds XAUUSD
    ok_rev, _ = check_xau_metals_exclusivity(
        [{"symbol": "GOLD", "source_strategy_id": "london_gold_breakout", "direction": "buy"}],
        symbol="XAUUSD",
        source_strategy_id="metals_donchian_trend",
    )
    assert ok_rev is False

    # 3. XAGUSD unaffected
    ok_xag, _ = check_xau_metals_exclusivity(
        [{"symbol": "XAUUSD", "source_strategy_id": "london_gold_breakout"}],
        symbol="XAGUSD",
        source_strategy_id="metals_donchian_trend",
    )
    assert ok_xag is True

    # 4. Wired inside RiskGate.execution_checks.check_no_duplicate for BOTH simulated & DB snapshot
    gate = RiskGate({"trading": {"risk": {"allow_hedging": False, "metals_max_concurrent": 3}}})
    ok_sim, msg_sim = await gate.execution_checks.check_no_duplicate(
        None,
        "XAUUSD",
        simulated_positions=[{"symbol": "XAUUSD", "source_strategy_id": "metals_donchian_trend", "direction": "buy"}],
        direction="buy",
        source_strategy_id="london_gold_breakout",
    )
    assert ok_sim is False and "Exclusive XAUUSD" in msg_sim

    fake_repo = MagicMock()
    fake_repo.get_active_exposure_snapshot = AsyncMock(
        return_value={
            "pending_rows": [("ord-9", "london_gold_breakout", "buy", "edge_registry")],
            "paper_rows": [],
            "existing_rows": [],
        }
    )
    gate_db = RiskGate({"trading": {"risk": {"allow_hedging": False}}}, data_provider=fake_repo)
    ok_db, msg_db = await gate_db.execution_checks.check_no_duplicate(
        MagicMock(),
        "XAUUSD",
        is_paper=True,
        direction="buy",
        source_strategy_id="metals_donchian_trend",
    )
    assert ok_db is False and "Exclusive XAUUSD" in msg_db

    # 5. Sizing vol-parity, quant_metals leg isolation & cap, Track 2 wiring
    mult = resolve_quant_sleeve_multiplier(
        {
            "sleeve_vol_parity_multipliers": {"london_gold_breakout": 1.15},
            "group_slot_decay_weights": {"METALS": [1.0, 0.8]},
        },
        strategy_id="london_gold_breakout",
        open_group_count=0,
    )
    assert mult == pytest.approx(1.15)
    assert classify_engine_leg("london_gold_breakout") == "quant_metals"
    assert classify_engine_leg("metals_donchian_trend") == "quant_metals"
    scoped = scope_entries_to_engine_leg(
        [
            {"symbol": "#AAPL", "source_strategy_id": "connors_rsi2_equity"},
            {"symbol": "XAGUSD", "source_strategy_id": "metals_donchian_trend"},
        ],
        source_strategy_id="london_gold_breakout",
    )
    assert len(scoped) == 1 and scoped[0]["symbol"] == "XAGUSD"
    ok_cap, _ = check_per_leg_position_cap(
        [
            {"symbol": "XAGUSD", "source_strategy_id": "metals_donchian_trend"},
            {"symbol": "XPTUSD", "source_strategy_id": "metals_donchian_trend"},
        ],
        source_strategy_id="london_gold_breakout",
        risk_cfg={"metals_max_concurrent": 2},
    )
    assert ok_cap is False
    assert "london_gold_breakout" in _TRACK2_BREAKOUT_STRATEGIES


@pytest.mark.asyncio
async def test_london_gold_all_5_exit_engines_friday_cutoff_and_m15_sl_first() -> None:
    """Verify TrailingStopManager Friday 20:30 cutoff under _is_forex_blocked, Paper M15 SL-first, and Backtest replay."""
    # 1. TrailingStopManager Friday 20:30 UTC cutoff runs BEFORE recent/news skips & passes _is_forex_blocked=True
    fri_2035 = datetime(2026, 6, 12, 20, 35, tzinfo=timezone.utc)
    pos = SimpleNamespace(
        id=1,
        symbol="XAUUSD",
        direction="buy",
        entry_price=2500.0,
        sl=2480.0,
        tp=2540.0,
        mt5_ticket=777,
        is_paper=True,
        opened_at=fri_2035 - timedelta(minutes=2),  # < recent skip window — mandatory Friday close must STILL fire!
        pair_group_id=None,
        source_strategy_id="london_gold_breakout",
        decision_source="edge_registry",
        trailing_override_json=json.dumps(
            {
                "mode": LONDON_GOLD_INTRADAY_MODE,
                "max_hold_hours": 14,
                "friday_close_utc": "20:30",
                "skip_trade_plan": True,
            }
        ),
    )
    exec_svc = MagicMock()
    exec_svc.close_position_by_ticket = AsyncMock(return_value={"success": True})
    mgr = TrailingStopManager(settings={"trading": {"trailing_stop": {"enabled": True}}}, execution_service=exec_svc)
    mgr._is_forex_blocked = True
    fake_sess = MagicMock(commit=AsyncMock())
    with patch.object(clock, "now", return_value=fri_2035):
        res_tsm = await mgr._check_position(fake_sess, pos, current_price_override=2510.0)
    assert res_tsm.get("action") == "closed" and res_tsm.get("reason") == "london_gold_intraday_friday_close"

    # While still open mid-week (<14h), TrailingStopManager skips generic ATR trail (returns {})
    wed_10 = datetime(2026, 6, 10, 10, 0, tzinfo=timezone.utc)
    pos.opened_at = wed_10 - timedelta(hours=2)
    with patch.object(clock, "now", return_value=wed_10):
        res_hold = await mgr._check_position(fake_sess, pos, current_price_override=2515.0)
    assert res_hold == {}

    # 2. PaperFillEvaluator M15-first direct SL-before-timeout (never returns None on SL touch!)
    open_dt = datetime(2026, 6, 10, 8, 0, tzinfo=timezone.utc)
    trade: Any = SimpleNamespace(
        id=10,
        symbol="XAUUSD",
        direction="buy",
        entry_price=2500.0,
        stop_loss=2485.0,
        initial_stop_loss=2485.0,
        take_profit=2530.0,
        initial_risk_pct=1.0,
        risk_pct=1.0,
        opened_at=open_dt,
        status="open",
        closed_at=None,
        exit_price=None,
        exit_reason=None,
        pnl_pct=None,
        holding_hours=None,
        slippage_applied=None,
        accounting_status="ok",
        requested_lot=0.1,
    )
    m15_bars_sl = [
        BarSnapshot(
            symbol="XAUUSD",
            timestamp=open_dt + timedelta(hours=15),
            open=2500.0,
            high=2505.0,
            low=2480.0,
            close=2490.0,
        ),
    ]
    fake_book = MagicMock()
    fake_book.get_bars_since_open = AsyncMock(return_value=m15_bars_sl)
    fake_book.resolve_initial_stop_loss = AsyncMock(return_value=2485.0)
    pfe = PaperFillEvaluator(
        settings={"trading": {"paper_trading": {"initial_balance": 10000.0}}},
        position_book=fake_book,
    )
    res_sl, _ = await pfe.apply_custom_mode_paper_bar_exit(
        MagicMock(),
        trade,
        {"mode": LONDON_GOLD_INTRADAY_MODE, "max_hold_hours": 14, "friday_close_utc": "20:30"},
        open_dt + timedelta(hours=16),
    )
    assert res_sl is not None and res_sl["exit_reason"] == "sl_hit" and res_sl["detection_tf"] == "M15"

    # 3. Backtest OutcomeEvaluator replay helper (SL, TP, Friday 20:30 cutoff, 14h timeout)
    eff_mode, req_tf, eff_hold = resolve_backtest_exit_config(
        strat_id="london_gold_breakout",
        dec_src="edge_registry",
        symbol="XAUUSD",
        decision_mode="quant_profile",
        trading_cfg={},
        exit_mode=None,
        timeframe=None,
        max_holding_hours=None,
        default_max_holding_hours=48,
    )
    assert (eff_mode, req_tf, eff_hold) == (LONDON_GOLD_INTRADAY_MODE, "M15", 14)

    class _FakeEval:
        def _calculate_outcome(self, _t: Any, ts: Any, px: Any, reason: str, **_kw: Any) -> dict[str, Any]:
            return {"exit_time": ts, "exit_price": px, "exit_reason": reason}

    bt_trade = SimpleNamespace(direction="buy", entry_price=2500.0, stop_loss=2485.0, take_profit=2530.0)
    bar_fri = SimpleNamespace(timestamp=fri_2035, open=2505.0, high=2510.0, low=2502.0, close=2508.0)
    out_fri = evaluate_london_gold_bars(
        _FakeEval(),
        trade=bt_trade,
        bars=[bar_fri],
        trade_entry_time=fri_2035 - timedelta(hours=5),
        spread_pip=0.2,
        apply_costs=False,
        atr_pips=None,
    )
    assert out_fri is not None and out_fri["exit_reason"] == "london_gold_intraday_friday_close"
