"""Phase 4 comprehensive tests: S1-S5 suite, macro intermarket gate, Friday EST EOD parity, Vol-Parity, Hypothesis."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from hypothesis import given, settings as hyp_settings, strategies as st
import pytest

from monika.application.analysis.arbitration.signal_arbitrator import SignalArbitrator
from monika.application.analysis.calculators.macro_regime_grounding import (
    COUNCIL_BRACKET_SPECS,
    evaluate_macro_intermarket_gate,
)
from monika.application.analysis.strategies.base_strategy import CandleDict, EdgeSignal
from monika.application.analysis.strategies.crypto_donchian_h4 import CryptoDonchianH4Strategy
from monika.application.analysis.strategies.equity_intraday_gap_fade import EquityIntradayGapFadeStrategy
from monika.application.analysis.strategies.pretrade_gate import PRETRADE_PROFILE_POLICIES
from monika.application.analytics._paper_equity_exits import apply_equity_custom_paper_exit
from monika.application.analytics.paper_fill_evaluator import BarSnapshot
from monika.application.backtest.outcome_evaluator import OutcomeEvaluator
from monika.application.backtest.point_in_time_engine import PointInTimeBacktestEngine
from monika.application.scheduler._edge_strategy_evaluators import arbitrate_and_route_candidates, materialize_and_route
from monika.application.scheduler._trailing_stop_evaluators import evaluate_custom_exit_mode
from monika.application.scheduler.edge_strategy_runner import EdgeStrategyRunner
from monika.application.scheduler.trailing_stop_manager import TrailingStopManager
from monika.core.config._schemas_trading import RiskConfig
from monika.core.risk.ev_rr_policy import EV_RR_ALLOWED_STRATEGIES, resolve_effective_min_rr
from monika.core.risk.trailing_math import (
    compute_equity_profit_lock_sl,
    compute_r_ratchet_stop,
    is_equity_intraday_eod_due,
    is_exempt_friday_management,
    is_exempt_news_sl_modification,
)
from monika.domain.ports.risk_ports import get_strategy_factor_family
from monika.domain.risk._quant_sleeve_sizing import resolve_quant_sleeve_multiplier
from monika.domain.risk._sizing_core import resolve_bounded_risk_percent
from monika.domain.risk.evaluators._council_risk_helpers import (
    check_per_leg_position_cap,
    classify_engine_leg,
    evaluate_min_rr_with_council,
    evaluate_paper_fallback_spread_to_tp,
    extract_analysis_strategy_slots,
)
from monika.domain.risk.portfolio_correlation_gate import (
    check_single_proposal_concentration,
    filter_correlated_proposals,
    resolve_group_position_limits,
)
from tests.conftest import create_mock_async_session


def _d1_series(count: int, closes: list[float], *, end_dt: datetime, vol: float = 1_000_000.0) -> list[CandleDict]:
    out: list[CandleDict] = []
    start = end_dt - timedelta(days=count - 1)
    for i in range(count):
        c = closes[i]
        out.append(
            CandleDict(
                timestamp=datetime(start.year, start.month, start.day, 0, 0, tzinfo=UTC) + timedelta(days=i),
                open=c - 0.5,
                high=c + 2.5,
                low=c - 2.0,
                close=c,
                volume=vol,
            )
        )
    return out


def _h4_series(
    count: int, *, base: float = 2600.0, breakout: float | None = None, end_dt: datetime
) -> list[CandleDict]:
    out: list[CandleDict] = []
    start = end_dt - timedelta(hours=4 * (count + 1))
    for i in range(count):
        ts = start + timedelta(hours=4 * i)
        if i == count - 1 and breakout is not None:
            out.append(
                CandleDict(timestamp=ts, open=base + 1.0, high=breakout + 2.0, low=base, close=breakout, volume=500.0)
            )
        else:
            out.append(
                CandleDict(timestamp=ts, open=base, high=base + 5.0, low=base - 5.0, close=base + 1.0, volume=500.0)
            )
    return out


def _fake_macro_port(
    *,
    vix: float = 18.0,
    dxy_vals: list[float] | None = None,
    eq_earn: bool = False,
    tier1: bool = False,
) -> MagicMock:
    base_d = datetime(2026, 11, 19, tzinfo=UTC)
    dxy_rows = [
        {"record_date": (base_d - timedelta(days=i)).isoformat(), "close": val}
        for i, val in enumerate(dxy_vals or ([101.0] * 55))
    ]
    return MagicMock(
        has_active_earnings_blackout=AsyncMock(return_value=eq_earn),
        has_upcoming_high_impact_event=AsyncMock(return_value=tier1),
        get_vix_series=AsyncMock(return_value=[{"close": vix}]),
        get_latest_dxy=AsyncMock(return_value=dxy_rows),
    )


@pytest.mark.asyncio
async def test_evaluate_macro_intermarket_gate_all_paths() -> None:
    for ac, (_, sl_m, tp_m, _) in COUNCIL_BRACKET_SPECS.items():
        assert (tp_m / sl_m) >= 1.50, f"{ac} must enforce R:R >= 1.50"

    dt = datetime(2026, 11, 20, 14, 35, tzinfo=UTC)
    ok_spx, reason_spx, _ = await evaluate_macro_intermarket_gate(
        symbol="#AAPL",
        strategy_id="connors_rsi2_equity",
        as_of=dt,
        macro_data=None,
        spx_close=5000.0,
        spx_sma50=5100.0,
        require_spx_above_sma50=True,
    )
    assert not ok_spx and "us500_below_sma50" in reason_spx

    ok_spx2, reason_spx2, _ = await evaluate_macro_intermarket_gate(
        symbol="BTCUSD",
        strategy_id="crypto_donchian_h4",
        as_of=dt,
        macro_data=None,
        spx_close=None,
        spx_sma200=5000.0,
        require_spx_above_sma200=True,
    )
    assert not ok_spx2 and "us500_sma200_unavailable" in reason_spx2

    ok_none, reason_none, _ = await evaluate_macro_intermarket_gate(
        symbol="US100", strategy_id="index_ibs_pullback", as_of=dt, macro_data=None, fail_closed_on_missing_port=True
    )
    assert not ok_none and "macro_data_port_unavailable" in reason_none

    ok_earn, r_earn, _ = await evaluate_macro_intermarket_gate(
        symbol="#NVDA", strategy_id="connors_rsi2_equity", as_of=dt, macro_data=_fake_macro_port(eq_earn=True)
    )
    assert not ok_earn and "eq_earn_blackout" in r_earn

    ok_t1, r_t1, _ = await evaluate_macro_intermarket_gate(
        symbol="XAUUSD", strategy_id="metals_donchian_trend", as_of=dt, macro_data=_fake_macro_port(tier1=True)
    )
    assert not ok_t1 and "tier1_macro_blackout" in r_t1

    ok_vix_strict, r_vix, _ = await evaluate_macro_intermarket_gate(
        symbol="BTCUSD",
        strategy_id="crypto_donchian_h4",
        as_of=dt,
        macro_data=_fake_macro_port(vix=28.0),
        vix_max=28.0,
        vix_strict_lt=True,
    )
    assert not ok_vix_strict and "vix_blocked:28.00>=28.00" in r_vix

    ok_dxy, r_dxy, _ = await evaluate_macro_intermarket_gate(
        symbol="XAUUSD",
        strategy_id="metals_donchian_trend",
        as_of=dt,
        macro_data=_fake_macro_port(dxy_vals=[106.0] + [100.0] * 54),
        require_dxy_soft=True,
    )
    assert not ok_dxy and "dxy_headwind" in r_dxy

    ok_eur, _, _ = await evaluate_macro_intermarket_gate(
        symbol="XAUEUR",
        strategy_id="metals_donchian_trend",
        as_of=dt,
        macro_data=_fake_macro_port(dxy_vals=[106.0] + [100.0] * 54),
        require_dxy_soft=True,
    )
    assert ok_eur

    bad_port = _fake_macro_port()
    bad_port.has_upcoming_high_impact_event = AsyncMock(side_effect=asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        await evaluate_macro_intermarket_gate(
            symbol="XAUUSD", strategy_id="metals_donchian_trend", as_of=dt, macro_data=bad_port
        )

    # Remaining branches of evaluate_macro_intermarket_gate
    ok_u50, r_u50, _ = await evaluate_macro_intermarket_gate(
        symbol="#AAPL",
        strategy_id="connors_rsi2_equity",
        as_of=dt,
        macro_data=None,
        spx_close=None,
        spx_sma50=5000.0,
        require_spx_above_sma50=True,
    )
    assert not ok_u50 and r_u50 == "us500_sma50_unavailable_fail_closed"

    ok_u200, r_u200, _ = await evaluate_macro_intermarket_gate(
        symbol="BTCUSD",
        strategy_id="crypto_donchian_h4",
        as_of=dt,
        macro_data=None,
        spx_close=4900.0,
        spx_sma200=5000.0,
        require_spx_above_sma200=True,
    )
    assert not ok_u200 and "us500_below_sma200" in r_u200

    ok_bypass, r_bypass, _ = await evaluate_macro_intermarket_gate(
        symbol="US100",
        strategy_id="index_ibs_pullback",
        as_of=dt,
        macro_data=None,
        fail_closed_on_missing_port=False,
    )
    assert ok_bypass and r_bypass == "ok:macro_port_bypassed"

    ok_not1, _, _ = await evaluate_macro_intermarket_gate(
        symbol="XAUUSD",
        strategy_id="metals_donchian_trend",
        as_of=dt,
        macro_data=_fake_macro_port(dxy_vals=[101.0] * 10),
        check_tier1_macro_blackout=False,
        require_dxy_soft=True,
    )
    assert not ok_not1

    dxy_short = _fake_macro_port(dxy_vals=[101.0] * 20)
    ok_dshort, r_dshort, _ = await evaluate_macro_intermarket_gate(
        symbol="XAUUSD",
        strategy_id="metals_donchian_trend",
        as_of=dt,
        macro_data=dxy_short,
        require_dxy_soft=True,
    )
    assert not ok_dshort and "dxy_sma50_insufficient_fail_closed" in r_dshort

    ok_dpass, r_dpass, _ = await evaluate_macro_intermarket_gate(
        symbol="XAUUSD",
        strategy_id="metals_donchian_trend",
        as_of=dt,
        macro_data=_fake_macro_port(dxy_vals=[101.0] * 55),
        require_dxy_soft=True,
    )
    assert ok_dpass and r_dpass == "ok"

    err_port = _fake_macro_port()
    err_port.get_vix_series = AsyncMock(side_effect=RuntimeError("db down"))
    ok_err, r_err, _ = await evaluate_macro_intermarket_gate(
        symbol="US100", strategy_id="index_ibs_pullback", as_of=dt, macro_data=err_port, vix_max=33.0
    )
    assert not ok_err and "RuntimeError" in r_err


@pytest.mark.asyncio
async def test_s4_crypto_and_s5_equity_intraday_full_coverage() -> None:
    open_utc = datetime(2026, 11, 20, 14, 35, tzinfo=UTC)  # 09:35 ET Friday EST
    spx_220 = _d1_series(220, [4800.0 + i * 3.0 for i in range(219)] + [5400.0], end_dt=open_utc - timedelta(days=1))
    spx_220[-3] = CandleDict(
        timestamp=spx_220[-3].timestamp, open=5450.0, high=5460.0, low=5390.0, close=5420.0, volume=1e6
    )

    # S4 Happy Path + All Rejection Branches
    assert "SOLUSD" in CryptoDonchianH4Strategy({})._effective_symbols()
    s4 = CryptoDonchianH4Strategy(
        {
            "trading": {
                "edge_strategy": {"strategies": {"crypto_donchian_h4": {"applicable_symbols": ["BTCUSD", "ETHUSD"]}}}
            }
        }
    )
    assert s4._effective_symbols() == {"BTCUSD", "ETHUSD"}
    assert not (await s4.evaluate(create_mock_async_session(), "XAUUSD", as_of=open_utc)).valid

    c_d1 = _d1_series(60, [60000.0 + i * 250.0 for i in range(60)], end_dt=open_utc - timedelta(days=1))
    c_h4 = _h4_series(30, base=74000.0, breakout=74200.0, end_dt=open_utc)

    async def _hist_s4(_sess, sym, tf, _lim, as_of=None, closed_only=True):
        if sym == "US500":
            return spx_220
        return c_h4 if tf == "H4" else c_d1

    with (
        patch.object(s4, "get_historical_candles", side_effect=_hist_s4),
        patch(
            "monika.application.analysis.strategies.crypto_donchian_h4.get_macro_data_port",
            return_value=_fake_macro_port(vix=22.0),
        ),
    ):
        sig4 = await s4.evaluate(create_mock_async_session(), "BTCUSD", as_of=open_utc)
    assert sig4.valid and sig4.direction == "buy" and sig4.factor_family == "trend_crypto"

    # Insufficient D1 history, D1 trend misaligned, no breakout, VIX >= 28, degenerate SL <= 0
    with patch.object(s4, "get_historical_candles", AsyncMock(return_value=[])):
        assert not (await s4.evaluate(create_mock_async_session(), "BTCUSD", as_of=open_utc)).valid

    c_d1_dn = _d1_series(60, [80000.0 - i * 250.0 for i in range(60)], end_dt=open_utc - timedelta(days=1))
    with patch.object(s4, "get_historical_candles", AsyncMock(side_effect=[c_h4, c_d1_dn, spx_220])):
        assert "misaligned" in (await s4.evaluate(create_mock_async_session(), "BTCUSD", as_of=open_utc)).rationale

    c_h4_nobrk = _h4_series(30, base=74000.0, breakout=None, end_dt=open_utc)
    with patch.object(s4, "get_historical_candles", AsyncMock(side_effect=[c_h4_nobrk, c_d1, spx_220])):
        assert "breakout" in (await s4.evaluate(create_mock_async_session(), "BTCUSD", as_of=open_utc)).rationale

    with (
        patch.object(s4, "get_historical_candles", side_effect=_hist_s4),
        patch(
            "monika.application.analysis.strategies.crypto_donchian_h4.get_macro_data_port",
            return_value=_fake_macro_port(vix=29.0),
        ),
    ):
        assert "vix_blocked" in (await s4.evaluate(create_mock_async_session(), "BTCUSD", as_of=open_utc)).rationale

    c_h4_huge_atr = _h4_series(30, base=10.0, breakout=50.0, end_dt=open_utc)
    for k in range(10, 29):
        c_h4_huge_atr[k] = CandleDict(
            timestamp=c_h4_huge_atr[k].timestamp, open=20.0, high=49.0, low=0.1, close=12.0, volume=10.0
        )
    c_h4_huge_atr[-1] = CandleDict(
        timestamp=c_h4_huge_atr[-1].timestamp, open=12.0, high=60.0, low=0.1, close=50.0, volume=10.0
    )
    with (
        patch.object(s4, "get_historical_candles", AsyncMock(side_effect=[c_h4_huge_atr, c_d1, spx_220])),
        patch(
            "monika.application.analysis.strategies.crypto_donchian_h4.get_macro_data_port",
            return_value=_fake_macro_port(vix=20.0),
        ),
    ):
        assert (
            "Degenerate SL/TP" in (await s4.evaluate(create_mock_async_session(), "BTCUSD", as_of=open_utc)).rationale
        )

    # S5 Equity Intraday Gap Fade Happy Path + All Guards
    assert not EquityIntradayGapFadeStrategy(
        {"trading": {"edge_strategy": {"strategies": {"equity_intraday_gap_fade": {"enabled": False}}}}}
    ).is_enabled("#AAPL")
    assert not EquityIntradayGapFadeStrategy({"trading": {"decision_mode": "ai_only"}}).is_enabled("#AAPL")
    s5 = EquityIntradayGapFadeStrategy({})
    assert s5.is_enabled("#AAPL") and not s5.is_enabled("EURUSD")
    assert not (await s5.evaluate(create_mock_async_session(), "EURUSD", as_of=open_utc)).valid
    assert not (
        await s5.evaluate(
            create_mock_async_session(), "#AAPL", settings={"trading": {"quant_universe": ["#MSFT"]}}, as_of=open_utc
        )
    ).valid
    assert not (
        await s5.evaluate(create_mock_async_session(), "#AAPL", as_of=datetime(2026, 11, 21, 14, 35, tzinfo=UTC))
    ).valid
    assert not (
        await s5.evaluate(create_mock_async_session(), "#AAPL", as_of=datetime(2026, 11, 20, 16, 0, tzinfo=UTC))
    ).valid

    eq_160 = _d1_series(
        160, [100.0 + i * 0.4 for i in range(160)], end_dt=open_utc - timedelta(days=1), vol=1_000_000.0
    )
    eq_160[-1] = CandleDict(
        timestamp=eq_160[-1].timestamp, open=163.0, high=167.0, low=161.0, close=163.6, volume=1_500_000.0
    )
    s5_set = {
        "trading": {
            "decision_mode": "hybrid",
            "_live_ticks": {"US500": {"bid": 5395.0, "ask": 5396.0}, "#AAPL": {"bid": 157.5, "ask": 157.6}},
        }
    }

    async def _hist_s5(_sess, sym, _tf, _lim, as_of=None, closed_only=True):
        return spx_220 if sym == "US500" else eq_160

    with (
        patch.object(s5, "get_historical_candles", side_effect=_hist_s5),
        patch(
            "monika.application.analysis.strategies.equity_intraday_gap_fade.get_macro_data_port",
            return_value=_fake_macro_port(vix=20.0),
        ),
    ):
        sig5 = await s5.evaluate(create_mock_async_session(), "#AAPL", settings=s5_set, as_of=open_utc)
    assert sig5.valid and sig5.exit_style == "equity_intraday_eod"

    # Insufficient bars, non-finite SPX, SPX gap >= 0.15, RVOL < 1, zero avg vol, spread floor, EQ_EARN
    with patch.object(s5, "get_historical_candles", AsyncMock(return_value=[])):
        assert not (await s5.evaluate(create_mock_async_session(), "#AAPL", settings=s5_set, as_of=open_utc)).valid

    spx_bad = list(spx_220)
    spx_bad[-5] = CandleDict(
        timestamp=spx_bad[-5].timestamp, open=1.0, high=1.0, low=1.0, close=float("nan"), volume=1e6
    )
    with patch.object(s5, "get_historical_candles", AsyncMock(side_effect=[eq_160, spx_bad])):
        assert (
            "Non-positive"
            in (await s5.evaluate(create_mock_async_session(), "#AAPL", settings=s5_set, as_of=open_utc)).rationale
        )

    s5_gap_spx = {
        "trading": {"_live_ticks": {"US500": {"ask": 5900.0, "bid": 5899.0}, "#AAPL": {"ask": 157.5, "bid": 157.4}}}
    }
    with patch.object(s5, "get_historical_candles", side_effect=_hist_s5):
        assert (
            "US500 open gap"
            in (await s5.evaluate(create_mock_async_session(), "#AAPL", settings=s5_gap_spx, as_of=open_utc)).rationale
        )

    eq_low_vol = list(eq_160)
    eq_low_vol[-1] = CandleDict(
        timestamp=eq_low_vol[-1].timestamp, open=163.0, high=167.0, low=161.0, close=163.6, volume=100.0
    )
    with patch.object(s5, "get_historical_candles", AsyncMock(side_effect=[eq_low_vol, spx_220])):
        assert (
            "RVOL"
            in (await s5.evaluate(create_mock_async_session(), "#AAPL", settings=s5_set, as_of=open_utc)).rationale
        )

    eq_zero_vol = _d1_series(160, [100.0 + i * 0.4 for i in range(160)], end_dt=open_utc - timedelta(days=1), vol=0.0)
    eq_zero_vol[-1] = CandleDict(
        timestamp=eq_zero_vol[-1].timestamp, open=163.0, high=167.0, low=161.0, close=163.6, volume=100.0
    )
    with patch.object(s5, "get_historical_candles", AsyncMock(side_effect=[eq_zero_vol, spx_220])):
        assert (
            "Zero 20D baseline"
            in (await s5.evaluate(create_mock_async_session(), "#AAPL", settings=s5_set, as_of=open_utc)).rationale
        )

    eq_flat_atr = _d1_series(160, [100.0 + i * 0.4 for i in range(160)], end_dt=open_utc - timedelta(days=1), vol=1e6)
    with patch.object(s5, "get_historical_candles", AsyncMock(side_effect=[eq_flat_atr, spx_220])):
        r_atr = await s5.evaluate(
            create_mock_async_session(),
            "#AAPL",
            settings={
                "trading": {
                    "_live_ticks": {"US500": {"ask": 5395.0, "bid": 5394.0}, "#AAPL": {"ask": 157.5, "bid": 157.4}}
                }
            },
            as_of=open_utc,
        )
        assert not r_atr.valid

    eq_penny = _d1_series(160, [2.0 + i * 0.01 for i in range(160)], end_dt=open_utc - timedelta(days=1), vol=1e6)
    with patch.object(s5, "get_historical_candles", AsyncMock(side_effect=[eq_penny, spx_220])):
        assert (
            "min_price_usd"
            in (await s5.evaluate(create_mock_async_session(), "#AAPL", settings=s5_set, as_of=open_utc)).rationale
        )

    s5_flat_gap = {
        "trading": {"_live_ticks": {"US500": {"ask": 5395.0, "bid": 5394.0}, "#AAPL": {"ask": 163.6, "bid": 163.5}}}
    }
    with patch.object(s5, "get_historical_candles", side_effect=_hist_s5):
        assert (
            "outside"
            in (await s5.evaluate(create_mock_async_session(), "#AAPL", settings=s5_flat_gap, as_of=open_utc)).rationale
        )

    with (
        patch.object(s5, "get_historical_candles", side_effect=_hist_s5),
        patch(
            "monika.application.analysis.strategies.equity_intraday_gap_fade.get_macro_data_port",
            return_value=_fake_macro_port(eq_earn=True),
        ),
    ):
        assert (
            "eq_earn_blackout"
            in (await s5.evaluate(create_mock_async_session(), "#AAPL", settings=s5_set, as_of=open_utc)).rationale
        )

    # S5 remaining edge branches: enabled=True, quant_universe match, today_bar match, spx_genuine fail,
    # non-positive eq, split >35%, prev<=sma150, zero/low/high ATR, negative vol, missing open quote, spread floor, sl<=0
    assert EquityIntradayGapFadeStrategy(
        {"trading": {"edge_strategy": {"strategies": {"equity_intraday_gap_fade": {"enabled": True}}}}}
    ).is_enabled("#AAPL")
    s5_qu_set = {
        "trading": {
            "quant_universe": ["AAPL"],
            "_live_ticks": {"US500": {"bid": 5395.0, "ask": 5396.0}, "#AAPL": {"bid": 157.5, "ask": 157.6}},
        }
    }
    today_eq = CandleDict(timestamp=open_utc, open=157.5, high=158.0, low=157.0, close=157.6, volume=50000.0)
    today_spx = CandleDict(timestamp=open_utc, open=5395.5, high=5400.0, low=5390.0, close=5398.0, volume=50000.0)
    fut_eq = CandleDict(
        timestamp=open_utc + timedelta(days=2), open=157.5, high=158.0, low=157.0, close=157.6, volume=50000.0
    )
    fut_spx = CandleDict(
        timestamp=open_utc + timedelta(days=2), open=5395.5, high=5400.0, low=5390.0, close=5398.0, volume=50000.0
    )
    with (
        patch.object(
            s5,
            "get_historical_candles",
            AsyncMock(side_effect=[list(eq_160) + [today_eq, fut_eq], list(spx_220) + [today_spx, fut_spx]]),
        ),
        patch(
            "monika.application.analysis.strategies.equity_intraday_gap_fade.get_macro_data_port",
            return_value=_fake_macro_port(vix=20.0),
        ),
    ):
        assert (await s5.evaluate(create_mock_async_session(), "#AAPL", settings=s5_qu_set, as_of=open_utc)).valid

    with patch.object(s5, "get_historical_candles", side_effect=_hist_s5):
        assert (
            "US500 open gap filter requires genuine"
            in (
                await s5.evaluate(
                    create_mock_async_session(),
                    "#AAPL",
                    settings={"trading": {"_live_ticks": {"#AAPL": {"ask": 157.5, "bid": 157.4}}}},
                    as_of=open_utc,
                )
            ).rationale
        )

    eq_neg = list(eq_160)
    eq_neg[-10] = CandleDict(
        timestamp=eq_neg[-10].timestamp, open=1.0, high=2.0, low=0.5, close=0.0, volume=1_000_000.0
    )
    with patch.object(s5, "get_historical_candles", AsyncMock(side_effect=[eq_neg, spx_220])):
        assert (
            "Non-positive"
            in (await s5.evaluate(create_mock_async_session(), "#AAPL", settings=s5_set, as_of=open_utc)).rationale
        )

    eq_split = list(eq_160)
    eq_split[-1] = CandleDict(
        timestamp=eq_split[-1].timestamp, open=260.0, high=265.0, low=255.0, close=260.0, volume=1_500_000.0
    )
    with patch.object(s5, "get_historical_candles", AsyncMock(side_effect=[eq_split, spx_220])):
        assert (
            "Split/anomaly"
            in (await s5.evaluate(create_mock_async_session(), "#AAPL", settings=s5_set, as_of=open_utc)).rationale
        )

    eq_down = _d1_series(160, [300.0 - i * 0.5 for i in range(160)], end_dt=open_utc - timedelta(days=1), vol=1e6)
    with patch.object(s5, "get_historical_candles", AsyncMock(side_effect=[eq_down, spx_220])):
        assert (
            "<= SMA150"
            in (await s5.evaluate(create_mock_async_session(), "#AAPL", settings=s5_set, as_of=open_utc)).rationale
        )

    eq_zero_atr = list(eq_160)
    for j in range(-30, 0):
        c_val = 163.6
        eq_zero_atr[j] = CandleDict(
            timestamp=eq_zero_atr[j].timestamp, open=c_val, high=c_val, low=c_val, close=c_val, volume=1_000_000.0
        )
    with patch.object(s5, "get_historical_candles", AsyncMock(side_effect=[eq_zero_atr, spx_220])):
        assert (
            "Zero or negative ATR14"
            in (await s5.evaluate(create_mock_async_session(), "#AAPL", settings=s5_set, as_of=open_utc)).rationale
        )

    eq_low_atr = list(eq_160)
    for j in range(-30, 0):
        c_val = float(eq_low_atr[j].close)
        eq_low_atr[j] = CandleDict(
            timestamp=eq_low_atr[j].timestamp, open=c_val, high=c_val + 0.5, low=c_val - 0.5, close=c_val, volume=1e6
        )
    with patch.object(s5, "get_historical_candles", AsyncMock(side_effect=[eq_low_atr, spx_220])):
        assert (
            "below 2.5% floor"
            in (await s5.evaluate(create_mock_async_session(), "#AAPL", settings=s5_set, as_of=open_utc)).rationale
        )

    eq_high_atr = list(eq_160)
    for j in range(-30, 0):
        c_val = float(eq_high_atr[j].close)
        eq_high_atr[j] = CandleDict(
            timestamp=eq_high_atr[j].timestamp, open=c_val, high=c_val + 15.0, low=c_val - 15.0, close=c_val, volume=1e6
        )
    with patch.object(s5, "get_historical_candles", AsyncMock(side_effect=[eq_high_atr, spx_220])):
        assert (
            "exceeds 12% cap"
            in (await s5.evaluate(create_mock_async_session(), "#AAPL", settings=s5_set, as_of=open_utc)).rationale
        )

    eq_bad_vol = list(eq_160)
    eq_bad_vol[-2] = CandleDict(
        timestamp=eq_bad_vol[-2].timestamp, open=162.0, high=165.0, low=160.0, close=163.0, volume=-5.0
    )
    with patch.object(s5, "get_historical_candles", AsyncMock(side_effect=[eq_bad_vol, spx_220])):
        assert (
            "Insufficient volume history"
            in (await s5.evaluate(create_mock_async_session(), "#AAPL", settings=s5_set, as_of=open_utc)).rationale
        )

    s5_no_eq_open = {"trading": {"_live_ticks": {"US500": {"bid": 5395.0, "ask": 5396.0}}}}
    with patch.object(s5, "get_historical_candles", side_effect=_hist_s5):
        assert (
            "genuine open quote"
            in (
                await s5.evaluate(create_mock_async_session(), "#AAPL", settings=s5_no_eq_open, as_of=open_utc)
            ).rationale
        )

    s5_wide_spread = {
        "trading": {"_live_ticks": {"US500": {"bid": 5395.0, "ask": 5396.0}, "#AAPL": {"bid": 146.5, "ask": 157.5}}}
    }
    with patch.object(s5, "get_historical_candles", side_effect=_hist_s5):
        assert (
            "Spread friction"
            in (
                await s5.evaluate(create_mock_async_session(), "#AAPL", settings=s5_wide_spread, as_of=open_utc)
            ).rationale
        )

    s5_neg_sl = EquityIntradayGapFadeStrategy(
        {"trading": {"edge_strategy": {"strategies": {"equity_intraday_gap_fade": {"atr_sl_mult": 50.0}}}}}
    )
    with (
        patch.object(s5_neg_sl, "get_historical_candles", side_effect=_hist_s5),
        patch(
            "monika.application.analysis.strategies.equity_intraday_gap_fade.get_macro_data_port",
            return_value=_fake_macro_port(vix=20.0),
        ),
    ):
        assert (
            "Non-positive or degenerate SL"
            in (
                await s5_neg_sl.evaluate(create_mock_async_session(), "#AAPL", settings=s5_set, as_of=open_utc)
            ).rationale
        )

    assert "crypto_h4_don20" in PRETRADE_PROFILE_POLICIES and "equity_intraday_gap" in PRETRADE_PROFILE_POLICIES


@pytest.mark.asyncio
async def test_winter_friday_est_exit_b2_b3_s1_s5_dedup_and_paper_exits() -> None:
    fri_est = datetime(2026, 11, 20, 20, 55, tzinfo=UTC)  # 15:55 ET in winter EST
    opened_est = datetime(2026, 11, 20, 14, 35, tzinfo=UTC)
    assert is_equity_intraday_eod_due(fri_est, opened_est)
    assert is_equity_intraday_eod_due(fri_est + timedelta(days=1), opened_est)
    assert not is_equity_intraday_eod_due(opened_est - timedelta(days=1), opened_est)
    assert not is_equity_intraday_eod_due("bad", opened_est)
    assert is_exempt_friday_management({"mode": "equity_intraday_eod"})
    assert is_exempt_news_sl_modification({"mode": "equity_intraday_eod"})

    assert (
        compute_equity_profit_lock_sl(
            direction="buy", entry_price=100.0, current_sl=91.0, favorable_price=106.5, atr_value=3.0
        )
        == 103.0
    )
    assert (
        compute_equity_profit_lock_sl(
            direction="sell", entry_price=100.0, current_sl=109.0, favorable_price=93.5, atr_value=3.0
        )
        == 97.0
    )
    assert (
        compute_equity_profit_lock_sl(
            direction="buy", entry_price=100.0, current_sl=90.0, favorable_price=float("nan"), atr_value=3.0
        )
        is None
    )
    assert compute_r_ratchet_stop(
        direction="buy",
        entry_price=100.0,
        initial_sl=95.0,
        current_sl=95.0,
        favorable_price=108.0,
        override_cfg={"mode": "macro_council_fixed_horizon"},
    ) == (None, "")
    assert (
        compute_equity_profit_lock_sl(
            direction="sell", entry_price=100.0, current_sl=109.0, favorable_price=96.0, atr_value=3.0
        )
        is None
    )
    assert (
        compute_equity_profit_lock_sl(
            direction="sell", entry_price=100.0, current_sl=96.0, favorable_price=93.5, atr_value=3.0
        )
        is None
    )
    assert (
        compute_equity_profit_lock_sl(
            direction="buy", entry_price=100.0, current_sl=91.0, favorable_price=106.5, atr_value=3.0, lock_atr_mult=2.5
        )
        is None
    )
    assert (
        compute_equity_profit_lock_sl(
            direction="sell",
            entry_price=100.0,
            current_sl=109.0,
            favorable_price=93.5,
            atr_value=3.0,
            lock_atr_mult=2.5,
        )
        is None
    )
    assert (
        compute_equity_profit_lock_sl(
            direction="buy", entry_price=100.0, current_sl=104.0, favorable_price=107.0, atr_value=3.0
        )
        is None
    )
    assert (
        compute_equity_profit_lock_sl(
            direction="other", entry_price=100.0, current_sl=90.0, favorable_price=107.0, atr_value=3.0
        )
        is None
    )
    assert (
        compute_equity_profit_lock_sl(
            direction="buy", entry_price=100.0, current_sl=90.0, favorable_price=102.0, atr_value=0.0
        )
        is None
    )

    # Paper custom equity EOD + SMA5 + profit-lock exit parity
    fin_mock = AsyncMock(return_value={"exit_reason": "equity_intraday_eod", "pnl_pct": 1.2})
    bar_eod = BarSnapshot(symbol="#AAPL", timestamp=fri_est, open=160.0, high=161.0, low=159.0, close=160.5)
    bar_sl = BarSnapshot(symbol="#AAPL", timestamp=fri_est, open=160.0, high=161.0, low=148.0, close=155.0)
    trade_obj = SimpleNamespace(
        symbol="#AAPL", direction="buy", stop_loss=150.0, take_profit=170.0, entry_price=158.0, opened_at=opened_est
    )
    trade_sell = SimpleNamespace(
        symbol="#AAPL", direction="sell", stop_loss=168.0, take_profit=148.0, entry_price=158.0, opened_at=opened_est
    )
    eval_stub = SimpleNamespace(_bars_since_open=AsyncMock(side_effect=[[], [bar_eod]]), _get_store=MagicMock())
    res_eod, _ = await apply_equity_custom_paper_exit(
        evaluator=eval_stub,
        session=object(),
        trade=trade_obj,
        override_cfg={"mode": "equity_intraday_eod"},
        now=fri_est,
        mode="equity_intraday_eod",
        spread=0.02,
        sym_aliases=["#AAPL"],
        trail_fn=None,
        finalize_bar_close=fin_mock,
    )
    assert res_eod is not None and res_eod["exit_reason"] == "equity_intraday_eod"

    eval_sl = SimpleNamespace(_bars_since_open=AsyncMock(return_value=[bar_sl]), _get_store=MagicMock())
    assert (
        await apply_equity_custom_paper_exit(
            evaluator=eval_sl,
            session=object(),
            trade=trade_obj,
            override_cfg={"mode": "equity_intraday_eod"},
            now=fri_est,
            mode="equity_intraday_eod",
            spread=0.02,
            sym_aliases=["#AAPL"],
            trail_fn=None,
            finalize_bar_close=fin_mock,
        )
    ) == (None, False)
    res_eod_s, _ = await apply_equity_custom_paper_exit(
        evaluator=eval_sl,
        session=object(),
        trade=trade_sell,
        override_cfg={"mode": "equity_intraday_eod"},
        now=fri_est,
        mode="equity_intraday_eod",
        spread=0.02,
        sym_aliases=["#AAPL"],
        trail_fn=None,
        finalize_bar_close=fin_mock,
    )
    assert res_eod_s is not None

    # EOD fallback close when no M15/H1 bars present yet time >= 15:55 ET, and EOD not due yet
    eval_fb = SimpleNamespace(
        _bars_since_open=AsyncMock(return_value=[]),
        _get_store=MagicMock(return_value=SimpleNamespace(get_latest_bar_close_fallback=AsyncMock(return_value=161.0))),
    )
    res_fb, _ = await apply_equity_custom_paper_exit(
        evaluator=eval_fb,
        session=object(),
        trade=trade_obj,
        override_cfg={"mode": "equity_intraday_eod"},
        now=fri_est,
        mode="equity_intraday_eod",
        spread=0.02,
        sym_aliases=["#AAPL"],
        trail_fn=None,
        finalize_bar_close=fin_mock,
    )
    assert res_fb is not None
    assert (
        await apply_equity_custom_paper_exit(
            evaluator=eval_fb,
            session=object(),
            trade=trade_obj,
            override_cfg={"mode": "equity_intraday_eod"},
            now=opened_est,
            mode="equity_intraday_eod",
            spread=0.02,
            sym_aliases=["#AAPL"],
            trail_fn=None,
            finalize_bar_close=fin_mock,
        )
    ) == (None, False)

    # equity_sma5_d1 with profit-lock + close exit + empty/SL abort/sell branches
    d1_bars = [
        BarSnapshot(
            symbol="#AAPL",
            timestamp=opened_est + timedelta(days=i),
            open=158.0,
            high=167.0,
            low=156.0,
            close=166.0 if i == 5 else 155.0,
        )
        for i in range(6)
    ]
    trail_spy = AsyncMock()
    eval_sma = SimpleNamespace(
        _get_store=MagicMock(return_value=SimpleNamespace(list_recent_bars=AsyncMock(return_value=d1_bars)))
    )
    res_sma, sl_mod = await apply_equity_custom_paper_exit(
        evaluator=eval_sma,
        session=object(),
        trade=trade_obj,
        override_cfg={
            "mode": "equity_sma5_d1",
            "profit_lock_atr_mult": 2.0,
            "entry_atr": 3.0,
            "max_hold_trading_days": 8,
        },
        now=opened_est + timedelta(days=6),
        mode="equity_sma5_d1",
        spread=0.02,
        sym_aliases=["#AAPL"],
        trail_fn=trail_spy,
        finalize_bar_close=AsyncMock(return_value={"exit_reason": "equity_sma5_d1"}),
    )
    assert sl_mod and res_sma is not None

    # Additional _paper_equity_exits branches: EOD loop skip (early bar -> eod bar), fallback_px None, lock_sl None
    bar_early = BarSnapshot(
        symbol="#AAPL", timestamp=opened_est + timedelta(minutes=30), open=159.0, high=160.0, low=158.0, close=159.5
    )
    eval_loop = SimpleNamespace(_bars_since_open=AsyncMock(return_value=[bar_early, bar_eod]), _get_store=MagicMock())
    res_loop, _ = await apply_equity_custom_paper_exit(
        evaluator=eval_loop,
        session=object(),
        trade=trade_obj,
        override_cfg={"mode": "equity_intraday_eod"},
        now=fri_est,
        mode="equity_intraday_eod",
        spread=0.02,
        sym_aliases=["#AAPL"],
        trail_fn=None,
        finalize_bar_close=fin_mock,
    )
    assert res_loop is not None

    eval_fb_none = SimpleNamespace(
        _bars_since_open=AsyncMock(return_value=[]),
        _get_store=MagicMock(return_value=SimpleNamespace(get_latest_bar_close_fallback=AsyncMock(return_value=None))),
    )
    assert (
        await apply_equity_custom_paper_exit(
            evaluator=eval_fb_none,
            session=object(),
            trade=trade_obj,
            override_cfg={"mode": "equity_intraday_eod"},
            now=fri_est,
            mode="equity_intraday_eod",
            spread=0.02,
            sym_aliases=["#AAPL"],
            trail_fn=None,
            finalize_bar_close=fin_mock,
        )
    ) == (None, False)

    d1_bars_nolock = [
        BarSnapshot(
            symbol="#AAPL",
            timestamp=opened_est + timedelta(days=i),
            open=158.0,
            high=160.0,
            low=156.0,
            close=159.0 if i == 5 else 155.0,
        )
        for i in range(6)
    ]
    eval_nolock = SimpleNamespace(
        _get_store=MagicMock(return_value=SimpleNamespace(list_recent_bars=AsyncMock(return_value=d1_bars_nolock)))
    )
    res_nolock, sl_mod_nl = await apply_equity_custom_paper_exit(
        evaluator=eval_nolock,
        session=object(),
        trade=trade_obj,
        override_cfg={
            "mode": "equity_sma5_d1",
            "profit_lock_atr_mult": 2.0,
            "entry_atr": 3.0,
            "max_hold_trading_days": 8,
        },
        now=opened_est + timedelta(days=6),
        mode="equity_sma5_d1",
        spread=0.02,
        sym_aliases=["#AAPL"],
        trail_fn=trail_spy,
        finalize_bar_close=AsyncMock(return_value={"exit_reason": "equity_sma5_d1"}),
    )
    assert not sl_mod_nl and res_nolock is not None

    # TrailingStopManager Friday winter exemption using mock async session (NO private patching)
    fx_pos = SimpleNamespace(
        id=1,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.08,
        sl=1.07,
        tp=1.10,
        mt5_ticket=101,
        pair_group_id=None,
        trailing_override_json=None,
        source_strategy_id="ai_confluence",
        decision_source="ai",
        is_paper=True,
        opened_at=opened_est - timedelta(hours=2),
        analysis_id=None,
        volume=0.1,
    )
    s5_pos = SimpleNamespace(
        id=2,
        symbol="#AAPL",
        direction="buy",
        entry_price=158.0,
        sl=153.5,
        tp=164.75,
        mt5_ticket=102,
        pair_group_id=None,
        trailing_override_json=json.dumps({"mode": "equity_intraday_eod"}),
        source_strategy_id="equity_intraday_gap_fade",
        decision_source="edge_registry",
        is_paper=True,
        opened_at=opened_est,
        analysis_id=None,
        volume=1.0,
    )
    close_calls: list[int] = []

    async def _close_ticket(ticket: int, **_kw):
        close_calls.append(ticket)
        return {"success": True}

    exec_svc = MagicMock(
        close_position_by_ticket=AsyncMock(side_effect=_close_ticket),
        mt5=MagicMock(get_open_positions=AsyncMock(return_value=[{"ticket": 102, "price_current": 160.2}])),
    )
    mock_session = create_mock_async_session()

    def _exec_side_effect(_stmt):
        mock_res = MagicMock()
        mock_res.scalars.return_value.all.return_value = []
        mock_res.scalar_one_or_none.return_value = None
        mock_res.first.return_value = None
        mock_res.all.return_value = []
        return mock_res

    mock_session.execute.side_effect = _exec_side_effect
    tsm = TrailingStopManager({"trading": {"trailing_stop": {"enabled": True}}}, execution_service=exec_svc)
    with (
        patch("monika.application.scheduler.trailing_stop_manager.clock.now", return_value=fri_est),
        patch("monika.application.scheduler.trailing_stop_manager.get_session") as mock_get_sess,
    ):
        mock_get_sess.return_value.__aenter__.return_value = mock_session
        await tsm.run_once(prefetched_positions=[fx_pos, s5_pos])
    assert close_calls == [102]  # EURUSD (101) blocked by Friday EST window, #AAPL S5 (102) closed at 15:55 ET!

    qu_syms = EdgeStrategyRunner._resolve_quant_universe_list(
        {"quant_universe_file": "config/universes/us_equities_303.json"}
    )
    assert len(qu_syms) >= 300

    routed: list[str] = []
    runner_mock = SimpleNamespace(
        _signal_cooldowns={},
        _materialize_and_route=AsyncMock(side_effect=lambda _s, sig, regime_dict=None: routed.append(sig.strategy_id)),
    )
    s1_c = EdgeSignal(strategy_id="connors_rsi2_equity", symbol="#AAPL", direction="buy", valid=True, confidence=0.75)
    s5_c = EdgeSignal(
        strategy_id="equity_intraday_gap_fade", symbol="#AAPL", direction="buy", valid=True, confidence=0.90
    )
    await arbitrate_and_route_candidates(runner_mock, object(), "#AAPL", [s5_c, s1_c], 1000.0, None)
    assert routed == ["connors_rsi2_equity"]
    assert (
        PointInTimeBacktestEngine._evaluation_kwargs_for_trade(
            SimpleNamespace(source_strategy_id="equity_intraday_gap_fade")
        )["exit_mode"]
        == "equity_intraday_eod"
    )


@pytest.mark.asyncio
async def test_phase4c_zero_exception_risk_and_vol_parity() -> None:
    assert EV_RR_ALLOWED_STRATEGIES == frozenset()
    assert resolve_effective_min_rr({}, source_strategy_id="macro_regime_council") > 1.0
    with pytest.raises(ValueError):
        RiskConfig(strategy_min_rr_overrides={"macro_regime_council": 0.22})

    assert get_strategy_factor_family("crypto_donchian_h4") == "trend_crypto"
    assert get_strategy_factor_family("equity_intraday_gap_fade") == "mean_reversion_equity"
    assert classify_engine_leg("equity_intraday_gap_fade", symbol="#NVDA") == "us_equity"
    assert classify_engine_leg("crypto_donchian_h4", symbol="BTCUSD") == "trend_crypto"
    assert check_per_leg_position_cap(
        [], source_strategy_id="crypto_donchian_h4", risk_cfg={"crypto_max_concurrent": 2}
    )[0]
    assert (
        check_per_leg_position_cap([], source_strategy_id="crypto_donchian_h4", risk_cfg={})[1]
        == "per_leg_cap_not_configured"
    )

    limits = resolve_group_position_limits(
        {"trading": {"risk": {"crypto_max_concurrent": 2, "index_ibs_max_concurrent": 3}}}
    )
    assert limits["CRYPTO"] == 2 and limits["INDICES"] == 3

    assert resolve_quant_sleeve_multiplier(None, strategy_id="connors_rsi2_equity") is None
    assert resolve_quant_sleeve_multiplier({}, strategy_id="unknown") is None
    assert resolve_quant_sleeve_multiplier({"max_portfolio_heat_pct": 20.0}, strategy_id="index_ibs_pullback") is None
    assert (
        resolve_quant_sleeve_multiplier({"metals_risk_multiplier": 1.25}, strategy_id="metals_donchian_trend") == 1.25
    )

    risk_cfg = {
        "risk_percent_per_trade": 1.0,
        "dynamic_risk_scaling": False,
        "vix_risk_adjustment": False,
        "metals_risk_multiplier": 1.15,
        "sleeve_vol_parity_multipliers": {
            "connors_rsi2_equity": 2.50,
            "index_ibs_pullback": 2.00,
            "metals_donchian_trend": 1.15,
            "crypto_donchian_h4": 1.00,
            "equity_intraday_gap_fade": 0.90,
        },
        "group_slot_decay_weights": {"US_EQUITIES": [1.0, 0.88], "METALS": [1.0, 0.65, 0.45]},
    }
    assert resolve_quant_sleeve_multiplier(risk_cfg, strategy_id="connors_rsi2_equity", open_group_count=0) == 2.50
    assert resolve_quant_sleeve_multiplier(
        risk_cfg, strategy_id="metals_donchian_trend", open_group_count=1
    ) == pytest.approx(1.15 * 0.65, rel=1e-4)

    sizer_stub = SimpleNamespace(_current_risk_percent=lambda: 1.0)
    eff_s1, ceil_s1 = resolve_bounded_risk_percent(
        sizer_stub,
        1.0,
        risk_cfg,
        "#NVDA",
        slot_decay_mult=2.50,
        enforce_ceiling=True,
        strategy_id="connors_rsi2_equity",
    )
    assert eff_s1 == pytest.approx(2.50) and ceil_s1 == pytest.approx(2.50)

    arb = SignalArbitrator({"trading": {"decision_mode": "hybrid", "risk": {"vix_risk_adjustment": False}}})
    sig_s1 = EdgeSignal(
        strategy_id="connors_rsi2_equity",
        symbol="#NVDA",
        direction="buy",
        valid=True,
        confidence=0.80,
        entry_price=175.0,
        stop_loss=170.0,
        take_profit=183.0,
    )
    res_arb = await arb.arbitrate(
        None,
        "#NVDA",
        quant_signal=sig_s1,
        llm_decision=None,
        vix_level=29.0,
        regime_info={"regime": "volatile_chop", "volatility_chop": {"chop_block": True}},
    )
    assert res_arb.decision == "buy" and res_arb.risk_multiplier == 1.0

    # Portfolio correlation gate & _council_risk_helpers edge coverage
    custom_lims = resolve_group_position_limits(
        {"trading": {"risk": {"group_position_limits": {"US_EQUITIES": 10, "BAD_BOOL": True}}}}
    )
    assert custom_lims["US_EQUITIES"] == 10 and "BAD_BOOL" not in custom_lims
    ok_conc, reason_conc = check_single_proposal_concentration(
        "#AAPL",
        "buy",
        [SimpleNamespace(symbol="#MSFT", direction="buy")],
        settings={"trading": {"risk": {"us_equity_max_concurrent": 1}}},
    )
    assert not ok_conc and "Sector concentration cap" in reason_conc
    kept_corr, rej_corr = await filter_correlated_proposals(
        None,
        [
            ("#AAPL", {"decision": "buy", "confidence": 0.9, "source_strategy_id": "connors_rsi2_equity"}),
            ("#MSFT", {"decision": "buy", "confidence": 0.8, "source_strategy_id": "connors_rsi2_equity"}),
        ],
        settings={"trading": {"risk": {"us_equity_max_concurrent": 14}}},
    )
    assert len(kept_corr) + len(rej_corr) == 2
    kept_m, rej_m = await filter_correlated_proposals(
        None,
        [
            ("XAUUSD", {"decision": "buy", "confidence": 0.9, "source_strategy_id": "metals_donchian_trend"}),
            ("XAGUSD", {"decision": "buy", "confidence": 0.8, "source_strategy_id": "metals_donchian_trend"}),
        ],
        settings={"trading": {"risk": {"metals_max_concurrent": 3}}},
    )
    assert len(kept_m) + len(rej_m) == 2

    assert extract_analysis_strategy_slots({"source_strategy_id": "s1", "decision_source": "edge_registry"}) == (
        "s1",
        "edge_registry",
    )
    assert evaluate_min_rr_with_council(
        SimpleNamespace(rr_ratio=2.0, entry_price=100.0, stop_loss=95.0, take_profit=110.0, direction="buy"),
        {"source_strategy_id": "connors_rsi2_equity", "decision_source": "edge_registry"},
        {},
    )[0]
    council_dict_live = {
        "source_strategy_id": "macro_regime_council",
        "decision_source": "macro_regime_council",
        "confluence_factors_json": {
            "macro_council_scorecard": {
                "asset_class": "Indices",
                "archetype_id": "A1_TREND_PB_BUY",
                "live_wins": 8,
                "live_losses": 2,
            }
        },
    }
    assert evaluate_min_rr_with_council(
        SimpleNamespace(rr_ratio=2.0, entry_price=100.0, stop_loss=95.0, take_profit=110.0, direction="buy"),
        council_dict_live,
        {},
    )[0]
    council_dict_decayed = {
        "source_strategy_id": "macro_regime_council",
        "decision_source": "macro_regime_council",
        "confluence_factors_json": {
            "macro_council_scorecard": {
                "asset_class": "Indices",
                "archetype_id": "A1_TREND_PB_BUY",
                "live_wins": 0,
                "live_losses": 10,
            }
        },
    }
    assert not evaluate_min_rr_with_council(
        SimpleNamespace(rr_ratio=2.0, entry_price=100.0, stop_loss=95.0, take_profit=110.0, direction="buy"),
        council_dict_decayed,
        {},
    )[0]
    council_dict_prec = {
        "source_strategy_id": "macro_regime_council",
        "decision_source": "macro_regime_council",
        "confluence_factors_json": {
            "macro_council_scorecard": {
                "asset_class": "Indices",
                "archetype_id": "A1_TREND_PB_BUY",
                "precedents_count": 10,
                "precedents_win_rate": 0.7,
            }
        },
    }
    assert not evaluate_min_rr_with_council(
        SimpleNamespace(rr_ratio=2.0, entry_price=None, stop_loss=95.0, take_profit=110.0, direction="buy"),
        council_dict_prec,
        {},
    )[0]
    assert not evaluate_min_rr_with_council(
        SimpleNamespace(rr_ratio=2.0),
        {"source_strategy_id": "macro_regime_council", "decision_source": "macro_regime_council"},
        {},
    )[0]
    assert not evaluate_paper_fallback_spread_to_tp(
        symbol="UNKNOWN_NO_SPEC",
        sizing=SimpleNamespace(entry_price=1.0, stop_loss=0.9, take_profit=1.2),
        settings={},
        source_strategy_id="macro_regime_council",
        decision_source="macro_regime_council",
        skip_reason="ok",
    )[0]
    assert not evaluate_paper_fallback_spread_to_tp(
        symbol="EURUSD",
        sizing=SimpleNamespace(entry_price=1.1000, stop_loss=1.0990, take_profit=1.10001),
        settings={},
        source_strategy_id="macro_regime_council",
        decision_source="macro_regime_council",
        skip_reason="ok",
    )[0]
    assert evaluate_paper_fallback_spread_to_tp(
        symbol="EURUSD",
        sizing=SimpleNamespace(entry_price=1.1000, stop_loss=1.0800, take_profit=1.1500),
        settings={},
        source_strategy_id="macro_regime_council",
        decision_source="macro_regime_council",
        skip_reason="ok",
    ) == (True, "ok")


@hyp_settings(max_examples=80, deadline=None)
@given(
    mult=st.floats(allow_nan=True, allow_infinity=True),
    fav=st.floats(allow_nan=True, allow_infinity=True),
)
def test_phase4_hypothesis_and_throughput(mult: float, fav: float) -> None:
    res = compute_equity_profit_lock_sl(
        direction="buy", entry_price=100.0, current_sl=91.0, favorable_price=fav, atr_value=mult
    )
    assert res is None or (res > 91.0 and res < fav)


def test_phase4_throughput_100k_evaluations() -> None:
    risk_cfg = {
        "sleeve_vol_parity_multipliers": {"connors_rsi2_equity": 2.50},
        "group_slot_decay_weights": {"US_EQUITIES": [1.0, 0.88]},
    }
    t0 = time.perf_counter()
    for i in range(100_000):
        resolve_quant_sleeve_multiplier(risk_cfg, strategy_id="connors_rsi2_equity", open_group_count=i % 2)
    assert (time.perf_counter() - t0) < 15.0


@pytest.mark.asyncio
async def test_phase4_cognitive_track_wiring_trailing_and_backtest_parity(tmp_path) -> None:
    fri_est = datetime(2026, 11, 20, 20, 55, tzinfo=UTC)
    opened_est = datetime(2026, 11, 20, 14, 35, tzinfo=UTC)

    # 1. _edge_strategy_evaluators Track 1 & Track 2 cognitive audit wiring
    mock_sess = create_mock_async_session()
    runner_stub = SimpleNamespace(
        settings={
            "decision_mode": "hybrid",
            "trading": {
                "decision_mode": "hybrid",
                "edge_strategy": {"macro_gate_exempt_strategies": ["connors_rsi2_equity", "metals_donchian_trend"]},
                "risk": {"min_rr_ratio": 1.5},
            },
            "analysis": {"cognitive_auditor": {"enabled": True}},
            "paper_trading": {"enabled": True},
        },
        execution_service=None,
        model_gateway=MagicMock(),
        _record_analysis_and_route=AsyncMock(),
    )
    sig_t1 = EdgeSignal(
        strategy_id="connors_rsi2_equity",
        symbol="#NVDA",
        direction="buy",
        valid=True,
        confidence=0.80,
        entry_price=150.0,
        stop_loss=144.0,
        take_profit=159.0,
        rationale="S1 setup",
        meta={"macro_gate_exempt": True},
    )
    with (
        patch(
            "monika.domain.ports.macro_data_port.get_macro_data_port",
            return_value=SimpleNamespace(get_latest_fundamental_brief=AsyncMock(return_value={"theme": "risk_on"})),
        ),
        patch(
            "monika.application.analysis.council.cognitive_strategy_auditor.audit_edge_candidate",
            AsyncMock(return_value={"approved": False, "track": "track1_text_only", "rationale": "veto"}),
        ),
    ):
        await materialize_and_route(runner_stub, mock_sess, sig_t1)
    assert sig_t1.meta["cognitive_audit"]["approved"] is False

    sig_t2 = EdgeSignal(
        strategy_id="metals_donchian_trend",
        symbol="XAUUSD",
        direction="buy",
        valid=True,
        confidence=0.80,
        entry_price=2700.0,
        stop_loss=2660.0,
        take_profit=2780.0,
        rationale="S3 breakout",
        meta={"macro_gate_exempt": True},
    )
    ana_port_stub = SimpleNamespace(
        get_ohlcv_bars=AsyncMock(
            return_value=[
                {"time": opened_est, "open": 2700.0, "high": 2710.0, "low": 2690.0, "close": 2705.0, "volume": 100.0}
            ]
        )
    )
    macro_port_err = SimpleNamespace(get_latest_fundamental_brief=AsyncMock(side_effect=RuntimeError("no brief")))

    def _es_exec(_stmt):
        mr = MagicMock()
        mr.scalars.return_value.all.return_value = []
        mr.scalar_one_or_none.return_value = None
        mr.first.return_value = None
        mr.all.return_value = []
        return mr

    mock_sess.execute.side_effect = _es_exec
    with (
        patch("monika.domain.ports.macro_data_port.get_macro_data_port", return_value=macro_port_err),
        patch("monika.domain.ports.analysis_repository.get_analysis_data_port", return_value=ana_port_stub),
        patch(
            "monika.application.analysis.council.cognitive_strategy_auditor.audit_edge_candidate",
            AsyncMock(return_value={"approved": True, "track": "track2_multimodal", "rationale": "ok"}),
        ),
        patch(
            "monika.application.analysis.arbitration.signal_arbitrator.SignalArbitrator.arbitrate",
            AsyncMock(return_value=SimpleNamespace(decision="wait", arbitration_reason="test_done")),
        ),
    ):
        await materialize_and_route(runner_stub, mock_sess, sig_t2)
    assert sig_t2.meta["cognitive_audit"]["approved"] is True

    # 2. _trailing_stop_evaluators evaluate_custom_exit_mode for S5 & S1 profit-lock
    mgr_stub = MagicMock(_close_position_with_paper_sync=AsyncMock(return_value=True))
    pos_s5 = SimpleNamespace(symbol="#AAPL", direction="buy", mt5_ticket=501, opened_at=opened_est, analysis_id=None)
    with patch("monika.application.scheduler.trailing_stop_manager.clock.now", return_value=fri_est):
        h1, _, r1, d1 = await evaluate_custom_exit_mode(
            mgr_stub,
            session=mock_sess,
            pos=pos_s5,
            override_cfg={"mode": "equity_intraday_eod"},
            current_price=160.0,
            entry=158.0,
            current_sl=153.5,
            atr=3.0,
        )
    assert h1 and r1 == "equity_intraday_eod" and d1 is not None and d1["action"] == "closed"

    with patch("monika.application.scheduler.trailing_stop_manager.clock.now", return_value=opened_est):
        h2, nsl2, _, _ = await evaluate_custom_exit_mode(
            mgr_stub,
            session=mock_sess,
            pos=pos_s5,
            override_cfg={"mode": "equity_intraday_eod"},
            current_price=159.0,
            entry=158.0,
            current_sl=153.5,
            atr=3.0,
        )
    assert h2 and nsl2 is None

    pos_s1 = SimpleNamespace(symbol="#AAPL", direction="buy", mt5_ticket=502, opened_at=opened_est, analysis_id=None)

    def _tsm_d1_exec(_stmt):
        mr = MagicMock()
        mr.scalars.return_value.all.return_value = [
            SimpleNamespace(timestamp=opened_est - timedelta(days=i + 1), close=200.0) for i in range(6)
        ]
        mr.scalar_one_or_none.return_value = None
        mr.first.return_value = None
        return mr

    mock_sess_d1 = create_mock_async_session()
    mock_sess_d1.execute.side_effect = _tsm_d1_exec
    with patch(
        "monika.application.scheduler.trailing_stop_manager.clock.now",
        return_value=opened_est + timedelta(minutes=30),
    ):
        h3, lock_sl, lock_r, _ = await evaluate_custom_exit_mode(
            mgr_stub,
            session=mock_sess_d1,
            pos=pos_s1,
            override_cfg={
                "mode": "equity_sma5_d1",
                "profit_lock_atr_mult": 2.0,
                "entry_atr": 3.0,
                "max_hold_trading_days": 8,
            },
            current_price=166.0,
            entry=158.0,
            current_sl=149.0,
            atr=3.0,
        )
    assert h3 and lock_sl == 161.0 and "equity_profit_lock" in lock_r

    # 3. OutcomeEvaluator equity_intraday_eod & equity_sma5_d1 + profit-lock
    ev = OutcomeEvaluator(settings={"trading": {"decision_mode": "hybrid"}})
    tr_s5 = SimpleNamespace(
        symbol="#AAPL",
        direction="buy",
        entry_time=opened_est,
        entry_price=158.0,
        stop_loss=150.0,
        take_profit=175.0,
        executed_lots=1.0,
        source_strategy_id="equity_intraday_gap_fade",
        decision_source="edge_registry",
        trailing_override_json=json.dumps({"mode": "equity_intraday_eod"}),
        entry_equity=10000.0,
    )
    bt_port_s5 = MagicMock(
        get_ohlcv_bars=AsyncMock(
            return_value=[
                {"timestamp": fri_est, "open": 160.0, "high": 161.0, "low": 159.0, "close": 160.5, "volume": 100.0}
            ]
        )
    )
    with (
        patch("monika.application.backtest.outcome_evaluator.get_session") as oe_gs,
        patch("monika.application.backtest.outcome_evaluator.get_backtest_data_port", return_value=bt_port_s5),
    ):
        oe_gs.return_value.__aenter__.return_value = mock_sess
        out_s5 = await ev.evaluate_trade(tr_s5, apply_costs=False)
    assert out_s5["exit_reason"] == "equity_intraday_eod"

    tr_s1 = SimpleNamespace(
        symbol="#AAPL",
        direction="buy",
        entry_time=opened_est,
        entry_price=158.0,
        stop_loss=149.0,
        take_profit=180.0,
        executed_lots=1.0,
        source_strategy_id="connors_rsi2_equity",
        decision_source="edge_registry",
        trailing_override_json=json.dumps(
            {"mode": "equity_sma5_d1", "profit_lock_atr_mult": 2.0, "entry_atr": 3.0, "max_hold_trading_days": 8}
        ),
        entry_equity=10000.0,
    )
    d1_prior = [
        {
            "timestamp": opened_est - timedelta(days=i + 1),
            "open": 155.0,
            "high": 157.0,
            "low": 154.0,
            "close": 155.0,
            "volume": 100.0,
        }
        for i in range(6)
    ]
    d1_fwd = [
        {
            "timestamp": opened_est + timedelta(days=1),
            "open": 159.0,
            "high": 166.5,
            "low": 157.0,
            "close": 165.0,
            "volume": 100.0,
        }
    ]
    bt_port_s1 = MagicMock(get_ohlcv_bars=AsyncMock(side_effect=[d1_fwd, d1_prior]))
    with (
        patch("monika.application.backtest.outcome_evaluator.get_session") as oe_gs1,
        patch("monika.application.backtest.outcome_evaluator.get_backtest_data_port", return_value=bt_port_s1),
    ):
        oe_gs1.return_value.__aenter__.return_value = mock_sess
        out_s1 = await ev.evaluate_trade(tr_s1, apply_costs=False)
    assert out_s1["exit_reason"] == "equity_sma5_d1"

    # 4. pit_quant_runner _build_quant_checkpoints & S2/S4/S5/group caps
    eng = PointInTimeBacktestEngine(
        datetime(2026, 11, 20, 14, 0, tzinfo=UTC),
        datetime(2026, 11, 21, 16, 0, tzinfo=UTC),
        mode="full",
        symbols=["#AAPL", "#MSFT", "US100", "US500", "XAUUSD", "XAGUSD", "BTCUSD", "ETHUSD", "EURUSD"],
        settings={
            "backtest": {"enforce_risk_gate": False},
            "trading": {
                "decision_mode": "quant_profile",
                "strategy_profile": "unknown_custom",
                "asset_universe": ["US100", "US500", "XAUUSD", "XAGUSD", "BTCUSD", "ETHUSD", "EURUSD"],
                "quant_universe": ["#AAPL", "#MSFT"],
                "edge_strategy": {
                    "strategies": {
                        "connors_rsi2_equity": {"enabled": True},
                        "index_ibs_pullback": {"enabled": True},
                        "metals_donchian_trend": {"enabled": True},
                        "crypto_donchian_h4": {"enabled": True},
                        "equity_intraday_gap_fade": {"enabled": True},
                    }
                },
                "risk": {
                    "us_equity_max_concurrent": 1,
                    "metals_max_concurrent": 1,
                    "index_ibs_max_concurrent": 1,
                    "crypto_max_concurrent": 1,
                    "max_concurrent_positions": 10,
                    "sleeve_vol_parity_multipliers": {
                        "crypto_donchian_h4": 1.0,
                        "index_ibs_pullback": 2.0,
                        "equity_intraday_gap_fade": 0.9,
                    },
                    "group_slot_decay_weights": {
                        "US_EQUITIES": [1.0, 0.88],
                        "INDICES": [1.0],
                        "METALS": [1.0],
                        "CRYPTO": [1.0],
                    },
                },
            },
        },
        position_sizer=SimpleNamespace(
            risk_percent=1.0,
            calculate_with_session=AsyncMock(
                return_value=SimpleNamespace(is_valid=True, recommended_lots=0.1, risk_amount=100.0)
            ),
        ),
        risk_gate=MagicMock(check=AsyncMock(return_value=SimpleNamespace(approved=True))),
    )
    eng._evaluator = None
    cps = eng._build_quant_checkpoints({"cta_d1_trend", "custom_strat"}, include_ai_steps=False)
    assert len(cps) >= 10

    async def _fake_eval_strat(self_obj, _s=None, sym: str = "", *, session=None, symbol: str = "", **_kw):
        _ = (session, _s)
        sym = symbol or sym
        sid_v = getattr(self_obj, "strategy_id", "")
        if (
            (sid_v == "index_ibs_pullback" and sym in ("US100", "US500"))
            or (sid_v == "crypto_donchian_h4" and sym in ("BTCUSD", "ETHUSD"))
            or (sid_v == "metals_donchian_trend" and sym in ("XAUUSD", "XAGUSD"))
            or (sid_v == "equity_intraday_gap_fade" and sym in ("#AAPL", "#MSFT"))
        ):
            return EdgeSignal(
                strategy_id=sid_v,
                symbol=sym,
                direction="buy",
                valid=True,
                confidence=0.85,
                entry_price=100.0,
                stop_loss=95.0,
                take_profit=110.0,
            )
        return EdgeSignal(strategy_id=sid_v, symbol=sym, direction=None, valid=False, confidence=0.0, rationale="skip")

    eng._preload_quant_candle_series = AsyncMock()
    eng._open_session = MagicMock(
        return_value=MagicMock(__aenter__=AsyncMock(return_value=mock_sess), __aexit__=AsyncMock(return_value=False))
    )
    mock_sizer_pit = SimpleNamespace(
        risk_percent=1.0,
        calculate_with_session=AsyncMock(
            return_value=SimpleNamespace(is_valid=True, recommended_lots=0.1, risk_amount=100.0)
        ),
    )
    with (
        patch("monika.application.bootstrap.resolve_shared_position_sizer", return_value=mock_sizer_pit),
        patch(
            "monika.application.analysis.calculators.technical_regime_calculator.classify_market_regime",
            AsyncMock(return_value={"regime": "TREND"}),
        ),
        patch(
            "monika.application.analysis.strategies.index_ibs_pullback.IndexIbsPullbackStrategy.evaluate",
            new=_fake_eval_strat,
        ),
        patch(
            "monika.application.analysis.strategies.metals_donchian_trend.MetalsDonchianTrendStrategy.evaluate",
            new=_fake_eval_strat,
        ),
        patch(
            "monika.application.analysis.strategies.crypto_donchian_h4.CryptoDonchianH4Strategy.evaluate",
            new=_fake_eval_strat,
        ),
        patch(
            "monika.application.analysis.strategies.equity_intraday_gap_fade.EquityIntradayGapFadeStrategy.evaluate",
            new=_fake_eval_strat,
        ),
        patch(
            "monika.application.analysis.strategies.connors_rsi2_equity.ConnorsRsi2EquityStrategy.evaluate",
            new=_fake_eval_strat,
        ),
    ):
        await eng._run_quant_profile_full_mode("quant_profile")
    assert len(eng.trades) >= 4 and tmp_path is not None
