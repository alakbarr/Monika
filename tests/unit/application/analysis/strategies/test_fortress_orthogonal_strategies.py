"""Comprehensive unit & Hypothesis property tests for Batch 3 multi-asset fortress upgrades."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from hypothesis import given, settings as hyp_settings, strategies as st

from monika.application.analysis.strategies import load_all_strategies
from monika.application.analysis.strategies.asia_brk_metals import AsiaBrkMetalsStrategy
from monika.application.analysis.strategies.base_strategy import CandleDict, EdgeSignal
from monika.application.analysis.strategies.connors_rsi2_equity import ConnorsRsi2EquityStrategy
from monika.application.analysis.strategies.cta_d1_trend import CtaD1TrendStrategy
from monika.application.analysis.strategies.index_ibs_pullback import IndexIbsPullbackStrategy
from monika.application.analysis.strategies.metals_donchian_trend import MetalsDonchianTrendStrategy
from monika.application.analysis.strategies.pretrade_gate import (
    DEFAULT_ROUND_TRIP_COSTS,
    PRETRADE_PROFILE_POLICIES,
)
from monika.application.analysis.strategies.registry import StrategyRegistry
from monika.application.analytics.paper_fill_evaluator import SLIPPAGE_MODEL, PaperFillEvaluator
from monika.application.backtest.outcome_evaluator import OutcomeEvaluator
from monika.application.backtest.point_in_time_engine import BacktestTrade, PointInTimeBacktestEngine
from monika.application.scheduler.edge_strategy_runner import EdgeStrategyRunner
from monika.core.config.strategy_profiles import StrategyProfileService
import monika.core.primitives.clock as clock
from monika.domain.execution.market_friction import ASSET_FRICTION_PROFILE
from monika.domain.market.instrument_identity import resolve_instrument_identity
from monika.domain.ports.risk_ports import get_strategy_factor_family
from monika.domain.risk.evaluators.execution_checks import DEFAULT_SYMBOL_MAX_SPREAD_POINTS
from monika.domain.risk.instruments.instruments import get_asset_group
from tests.conftest import create_mock_async_session


def _make_d1_candles(
    closes: list[float],
    *,
    start: datetime = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc),
    spread: float = 2.0,
    last_high_low: tuple[float, float] | None = None,
) -> list[CandleDict]:
    out: list[CandleDict] = []
    for i, c in enumerate(closes):
        hi = c + spread
        lo = max(0.01, c - spread)
        if last_high_low is not None and i == len(closes) - 1:
            hi, lo = last_high_low
        out.append(
            CandleDict(
                timestamp=(start + timedelta(days=i)).isoformat(),
                open=c,
                high=hi,
                low=lo,
                close=c,
                volume=1000.0,
            )
        )
    return out


def _make_h4_candles(
    closes: list[float],
    *,
    start: datetime = datetime(2026, 10, 1, 0, 0, tzinfo=timezone.utc),
    spread: float = 2.0,
) -> list[CandleDict]:
    return [
        CandleDict(
            timestamp=(start + timedelta(hours=4 * i)).isoformat(),
            open=c,
            high=c + spread,
            low=max(0.01, c - spread),
            close=c,
            volume=500.0,
        )
        for i, c in enumerate(closes)
    ]


def test_instrument_friction_spread_and_profile_parity() -> None:
    """Verify US100/USTEC/ETHUSD/SOLUSD canonical parity and fortress profile wiring."""
    assert resolve_instrument_identity("US100").canonical_symbol == "USTEC"
    assert get_asset_group("US100") == "INDICES"
    assert ASSET_FRICTION_PROFILE["US100"]["spread_pips"] == pytest.approx(2.5)
    assert ASSET_FRICTION_PROFILE["USTEC"]["slippage_pips"] == pytest.approx(1.0)
    assert DEFAULT_SYMBOL_MAX_SPREAD_POINTS["US100"] == pytest.approx(80.0)
    assert DEFAULT_SYMBOL_MAX_SPREAD_POINTS["SOLUSD"] == pytest.approx(120.0)
    assert DEFAULT_ROUND_TRIP_COSTS["US100"] == pytest.approx(2.50)
    assert DEFAULT_ROUND_TRIP_COSTS["SOLUSD"] == pytest.approx(0.25)
    assert "cta_d1_trend" in PRETRADE_PROFILE_POLICIES
    assert "index_d1_ibs" in PRETRADE_PROFILE_POLICIES
    assert get_strategy_factor_family("cta_d1_trend") == "trend_cta"
    assert get_strategy_factor_family("index_ibs_pullback") == "mean_reversion_index"
    assert OutcomeEvaluator.get_contract_size("US100") == pytest.approx(1.0)
    assert "US100" in SLIPPAGE_MODEL and "ETHUSD" in SLIPPAGE_MODEL and "SOLUSD" in SLIPPAGE_MODEL

    host = SimpleNamespace(settings={})
    pfe = PaperFillEvaluator(host)
    assert pfe.get_realistic_spread("US100") > 0.0
    assert pfe.get_realistic_spread("SOLUSD") > 0.0

    load_all_strategies(force=True)
    assert StrategyRegistry.get_strategy("cta_d1_trend") is not None
    assert StrategyRegistry.get_strategy("index_ibs_pullback") is not None

    assert StrategyProfileService.resolve_profile_id("default") == "penta_multi_asset"
    spec = StrategyProfileService.get_profile("default")
    assert spec.strategies["cta_d1_trend"]["enabled"] is False
    assert spec.strategies["index_ibs_pullback"]["enabled"] is True
    assert spec.strategies["index_ibs_pullback"]["applicable_symbols"] == ["US100", "US500", "US30"]
    assert spec.strategies["connors_rsi2_equity"]["atr_sl_mult"] == pytest.approx(3.0)
    assert spec.strategies["connors_rsi2_equity"]["ranking_mode"] == "atr_pct"
    assert spec.strategies["metals_donchian_trend"]["enabled"] is True
    assert spec.strategies["crypto_donchian_h4"]["enabled"] is False
    assert spec.strategies["london_gold_breakout"]["enabled"] is True
    assert spec.strategies["equity_intraday_gap_fade"]["enabled"] is True
    assert spec.strategies["asia_brk_metals"]["enabled"] is False

    # Verify realistic fallback swap & small-notional 24/7 crypto commission cap (prevents 600bps SOLUSD distortion)
    from monika.domain.market.swap_estimator import FALLBACK_SWAP

    assert FALLBACK_SWAP["SOLUSD"]["long"] == pytest.approx(-0.20)
    assert FALLBACK_SWAP["ETHUSD"]["long"] == pytest.approx(-4.23)
    assert FALLBACK_SWAP["US100"]["long"] == pytest.approx(-1.17)

    ev_comm = OutcomeEvaluator(commission_per_lot_usd=5.0, apply_costs=True)
    sol_trade = BacktestTrade(
        symbol="SOLUSD",
        direction="buy",
        entry_time=datetime(2026, 1, 5, 0, 0, tzinfo=timezone.utc),
        entry_price=100.0,
        stop_loss=95.0,
        take_profit=125.0,
        confidence=80,
        confluence_score=10,
        rationale="sol comm cap",
        model_used="quant:cta_d1_trend",
        source_strategy_id="cta_d1_trend",
    )
    sol_trade.executed_lots = 50.0
    sol_out = ev_comm._calculate_outcome(
        sol_trade, datetime(2026, 1, 6, 0, 0, tzinfo=timezone.utc), 105.0, "tp_hit", apply_costs=True
    )
    assert sol_out["commission_usd"] == pytest.approx(5.0)  # 10bps of $5,000 notional, not $250 flat FX lot fee!

    ai_only_settings = {"trading": {"decision_mode": "ai_only"}}
    assert CtaD1TrendStrategy(ai_only_settings).is_enabled("BTCUSD") is False
    assert IndexIbsPullbackStrategy(ai_only_settings).is_enabled("US100") is False
    custom_sym_settings = {
        "trading": {"edge_strategy": {"strategies": {"cta_d1_trend": {"applicable_symbols": ["SOLUSD"]}}}}
    }
    assert CtaD1TrendStrategy(custom_sym_settings).is_enabled("SOLUSD") is True
    assert CtaD1TrendStrategy(custom_sym_settings).is_enabled("XAUUSD") is False


@pytest.mark.asyncio
async def test_cta_d1_trend_buy_sell_and_all_fail_closed_guards() -> None:
    """Cover CtaD1TrendStrategy BUY, SELL, config overrides, and every fail-closed rejection branch."""
    session = create_mock_async_session()
    as_of = datetime(2026, 6, 1, 0, 0, tzinfo=timezone.utc)

    # 1. Outside universe
    strat = CtaD1TrendStrategy(
        {"trading": {"edge_strategy": {"strategies": {"cta_d1_trend": {"applicable_symbols": ["BTCUSD"]}}}}}
    )
    res_oob = await strat.evaluate(session, "EURUSD", as_of=as_of)
    assert not res_oob.valid

    # 2. Insufficient history
    strat_def = CtaD1TrendStrategy({})
    with patch.object(strat_def, "get_historical_candles", AsyncMock(return_value=_make_d1_candles([100.0] * 10))):
        assert not (await strat_def.evaluate(session, "BTCUSD", as_of=as_of.replace(tzinfo=None))).valid

    # 3. Non-finite / invalid OHLC
    bad_closes = [100.0] * 60
    bad_closes[-1] = float("nan")
    with patch.object(strat_def, "get_historical_candles", AsyncMock(return_value=_make_d1_candles(bad_closes))):
        assert not (await strat_def.evaluate(session, "BTCUSD", as_of=as_of)).valid

    # 4. Zero ATR
    flat_bars = _make_d1_candles([100.0] * 65, spread=0.0)
    with patch.object(strat_def, "get_historical_candles", AsyncMock(return_value=flat_bars)):
        assert not (await strat_def.evaluate(session, "BTCUSD", as_of=as_of)).valid

    # 5. Low ADX14 rejection
    chop_closes = [100.0 + (1.0 if i % 2 == 0 else -1.0) for i in range(65)]
    with patch.object(
        strat_def, "get_historical_candles", AsyncMock(return_value=_make_d1_candles(chop_closes, spread=2.0))
    ):
        r_adx = await strat_def.evaluate(session, "BTCUSD", as_of=as_of)
        assert not r_adx.valid and "ADX14" in r_adx.rationale

    # 6. Fresh BUY breakout (uptrend, prior bar inside Donchian(20), trigger bar breaks out above)
    up_closes = [10000.0 + i * 200.0 for i in range(44)] + [20000.0] * 20 + [20600.0]
    up_bars = _make_d1_candles(up_closes, spread=250.0)
    with patch.object(strat_def, "get_historical_candles", AsyncMock(return_value=up_bars)):
        r_buy = await strat_def.evaluate(session, "BTCUSD", as_of=as_of)
    assert r_buy.valid and r_buy.direction == "buy"
    assert r_buy.stop_loss < r_buy.entry_price < r_buy.take_profit
    assert r_buy.meta["pretrade_profile"] == "cta_d1_trend"
    assert r_buy.meta["trailing_override"]["trail_timeframe"] == "D1"

    # 7. Fresh SELL breakout (downtrend, prior bar inside Donchian(20), trigger bar breaks below)
    dn_closes = [30000.0 - i * 200.0 for i in range(44)] + [20000.0] * 20 + [19400.0]
    dn_bars = _make_d1_candles(dn_closes, spread=250.0)
    with patch.object(strat_def, "get_historical_candles", AsyncMock(return_value=dn_bars)):
        r_sell = await strat_def.evaluate(session, "BTCUSD", as_of=as_of)
    assert r_sell.valid and r_sell.direction == "sell"
    assert r_sell.take_profit < r_sell.entry_price < r_sell.stop_loss

    # 8. No breakout when trigger bar stays inside channel
    no_brk = _make_d1_candles([10000.0 + i * 200.0 for i in range(44)] + [20000.0] * 21, spread=250.0)
    with patch.object(strat_def, "get_historical_candles", AsyncMock(return_value=no_brk)):
        r_none = await strat_def.evaluate(session, "BTCUSD", as_of=as_of)
    assert not r_none.valid and "No fresh D1 Donchian" in r_none.rationale

    # 9. Friction/SL guard rejection (tiny ATR on BTCUSD so 16.0 / sl_dist > 0.12)
    tiny_bars = _make_d1_candles([1000.0 + i * 10.0 for i in range(44)] + [1500.0] * 20 + [1540.0], spread=5.0)
    strat_tight = CtaD1TrendStrategy(
        {"trading": {"edge_strategy": {"strategies": {"cta_d1_trend": {"max_cost_to_sl_ratio": 0.12}}}}}
    )
    with patch.object(strat_tight, "get_historical_candles", AsyncMock(return_value=tiny_bars)):
        r_fric = await strat_tight.evaluate(session, "BTCUSD", as_of=as_of)
    assert not r_fric.valid and "Friction/SL" in r_fric.rationale

    # 10. Degenerate bracket (build_bracket raises ValueError)
    with (
        patch.object(strat_def, "get_historical_candles", AsyncMock(return_value=up_bars)),
        patch(
            "monika.application.analysis.strategies.cta_d1_trend.EdgeStrategy.build_bracket",
            side_effect=ValueError("negative sl"),
        ),
    ):
        r_deg = await strat_def.evaluate(session, "BTCUSD", as_of=as_of)
    assert not r_deg.valid and "Degenerate bracket" in r_deg.rationale


@pytest.mark.asyncio
async def test_index_ibs_pullback_happy_path_and_all_guards() -> None:
    """Cover IndexIbsPullbackStrategy BUY signal (with/without today_bar) and all fail-closed guards."""
    session = create_mock_async_session()
    nyse_open = datetime(2026, 11, 17, 14, 35, tzinfo=timezone.utc)  # Tue 09:35 EST

    strat_cfg = IndexIbsPullbackStrategy(
        {"trading": {"edge_strategy": {"strategies": {"index_ibs_pullback": {"applicable_symbols": ["US100"]}}}}}
    )
    assert not (await strat_cfg.evaluate(session, "US500", as_of=nyse_open)).valid

    strat = IndexIbsPullbackStrategy({})
    fake_macro = MagicMock(
        get_vix_series=AsyncMock(return_value=[{"close": 16.5}]),
        get_latest_dxy=AsyncMock(return_value=[{"close": 100.0}] * 50),
        has_upcoming_high_impact_event=AsyncMock(return_value=False),
        has_active_earnings_blackout=AsyncMock(return_value=False),
    )
    # Weekend & off-hours
    assert not (await strat.evaluate(session, "US100", as_of=datetime(2026, 11, 15, 14, 35, tzinfo=timezone.utc))).valid
    assert not (await strat.evaluate(session, "US100", as_of=datetime(2026, 11, 17, 16, 0, tzinfo=timezone.utc))).valid

    # Insufficient bars
    with patch.object(strat, "get_historical_candles", AsyncMock(return_value=_make_d1_candles([100.0] * 50))):
        assert not (await strat.evaluate(session, "US100", as_of=nyse_open.replace(tzinfo=None))).valid

    base_closes = [18000.0 + i * 10.0 for i in range(204)] + [19950.0]
    # Non-finite close
    bad_c = list(base_closes)
    bad_c[-1] = float("nan")
    with patch.object(strat, "get_historical_candles", AsyncMock(return_value=_make_d1_candles(bad_c))):
        assert not (await strat.evaluate(session, "US100", as_of=nyse_open)).valid

    # Zero prior bar range
    with patch.object(
        strat,
        "get_historical_candles",
        AsyncMock(return_value=_make_d1_candles(base_closes, last_high_low=(19950.0, 19950.0))),
    ):
        assert not (await strat.evaluate(session, "US100", as_of=nyse_open)).valid

    # Below SMA200
    below_sma = [22000.0 - i * 10.0 for i in range(205)]
    with patch.object(
        strat,
        "get_historical_candles",
        AsyncMock(return_value=_make_d1_candles(below_sma, last_high_low=(20100.0, 19955.0))),
    ):
        r_sma = await strat.evaluate(session, "US100", as_of=nyse_open)
        assert not r_sma.valid and "SMA200" in r_sma.rationale

    # Not a down day
    up_day = [18000.0 + i * 10.0 for i in range(205)]
    with patch.object(
        strat,
        "get_historical_candles",
        AsyncMock(return_value=_make_d1_candles(up_day, last_high_low=(20200.0, 20030.0))),
    ):
        r_up = await strat.evaluate(session, "US100", as_of=nyse_open)
        assert not r_up.valid and "down day" in r_up.rationale

    # High IBS (>0.20)
    with patch.object(
        strat,
        "get_historical_candles",
        AsyncMock(return_value=_make_d1_candles(base_closes, last_high_low=(20000.0, 19800.0))),
    ):
        r_ibs = await strat.evaluate(session, "US100", as_of=nyse_open)
        assert not r_ibs.valid and "IBS=" in r_ibs.rationale

    # Zero ATR14 (all flat prior 30 bars except last bar range)
    flat_30 = [18000.0] * 175 + [19950.0] * 30
    flat_bars = _make_d1_candles(flat_30, spread=0.0)
    flat_bars[-2]["close"] = 19960.0
    flat_bars[-1]["high"] = 20050.0
    flat_bars[-1]["low"] = 19945.0
    with (
        patch.object(strat, "get_historical_candles", AsyncMock(return_value=flat_bars)),
        patch("monika.application.analysis.strategies.index_ibs_pullback.EdgeStrategy.compute_atr", return_value=0.0),
    ):
        assert not (await strat.evaluate(session, "US100", as_of=nyse_open)).valid

    # Valid BUY with today_bar + gap guard + degenerate bracket
    good_bars = _make_d1_candles(
        base_closes,
        start=datetime(2026, 2, 1, 0, 0, tzinfo=timezone.utc),
        spread=40.0,
        last_high_low=(20100.0, 19940.0),
    )
    today_ok = CandleDict(
        timestamp=datetime(2026, 11, 17, 14, 30, tzinfo=timezone.utc).isoformat(),
        open=19960.0,
        high=19980.0,
        low=19940.0,
        close=19970.0,
        volume=100.0,
    )
    future_bar = CandleDict(
        timestamp=datetime(2026, 11, 18, 14, 30, tzinfo=timezone.utc).isoformat(),
        open=21000.0,
        high=21100.0,
        low=20900.0,
        close=21050.0,
        volume=100.0,
    )
    with (
        patch.object(strat, "get_historical_candles", AsyncMock(return_value=[*good_bars, today_ok, future_bar])),
        patch("monika.application.analysis.strategies.index_ibs_pullback.get_macro_data_port", return_value=fake_macro),
    ):
        sig = await strat.evaluate(session, "US100", as_of=nyse_open)
    assert sig.valid and sig.direction == "buy"
    assert sig.entry_price == pytest.approx(19960.0)
    assert sig.stop_loss < sig.entry_price < sig.take_profit
    assert sig.meta["pretrade_profile"] == "index_d1_ibs"
    assert sig.meta["ranking_score"] > 0.8

    # Huge opening gap rejected
    today_gap = CandleDict(
        timestamp=datetime(2026, 11, 17, 14, 30, tzinfo=timezone.utc).isoformat(),
        open=20500.0,
        high=20510.0,
        low=20490.0,
        close=20500.0,
        volume=100.0,
    )
    with patch.object(strat, "get_historical_candles", AsyncMock(return_value=[*good_bars, today_gap])):
        r_gap = await strat.evaluate(session, "US100", as_of=nyse_open)
        assert not r_gap.valid and "Opening gap" in r_gap.rationale

    # Degenerate bracket
    with (
        patch.object(strat, "get_historical_candles", AsyncMock(return_value=[*good_bars, today_ok])),
        patch("monika.application.analysis.strategies.index_ibs_pullback.get_macro_data_port", return_value=fake_macro),
        patch(
            "monika.application.analysis.strategies.index_ibs_pullback.EdgeStrategy.build_bracket",
            side_effect=ValueError("bad"),
        ),
    ):
        r_deg = await strat.evaluate(session, "US100", as_of=nyse_open)
        assert not r_deg.valid and "Degenerate bracket" in r_deg.rationale


@pytest.mark.asyncio
async def test_upgraded_connors_metals_and_asia_strategies() -> None:
    """Cover Connors SharpeMom60/guards, Metals ADX/ER/24-7 rollover, and Asia friction/universe guards."""
    session = create_mock_async_session()
    nyse_open = datetime(2026, 11, 17, 14, 35, tzinfo=timezone.utc)
    fake_macro = MagicMock(
        get_vix_series=AsyncMock(return_value=[{"close": 16.5}]),
        get_latest_dxy=AsyncMock(return_value=[{"close": 100.0}] * 50),
        has_upcoming_high_impact_event=AsyncMock(return_value=False),
        has_active_earnings_blackout=AsyncMock(return_value=False),
    )

    # Connors RSI2: min_price_usd, max_atr_pct, and SharpeMom60 ranking_score
    connors = ConnorsRsi2EquityStrategy({})
    spx_bars = _make_d1_candles(
        [5000.0 + i * 10.0 for i in range(58)] + [5550.0, 5510.0],
        start=datetime(2026, 8, 1, 0, 0, tzinfo=timezone.utc),
        spread=10.0,
    )
    penny_eq = _make_d1_candles(
        [2.0 + i * 0.01 for i in range(155)] + [3.6, 3.55, 3.40],
        start=datetime(2026, 4, 1, 0, 0, tzinfo=timezone.utc),
        spread=0.05,
    )
    connors_ticks = {
        "_live_ticks": {
            "#NVDA": {"ask": 174.0, "bid": 173.99},
            "#PENNY": {"ask": 3.35, "bid": 3.34},
            "#VOL": {"ask": 170.0, "bid": 169.9},
            "US500": {"ask": 5510.0, "bid": 5509.5},
        }
    }
    with (
        patch.object(connors, "get_historical_candles", AsyncMock(side_effect=[penny_eq, spx_bars])),
        patch(
            "monika.application.analysis.strategies.connors_rsi2_equity.get_macro_data_port", return_value=fake_macro
        ),
    ):
        r_penny = await connors.evaluate(session, "#PENNY", settings=connors_ticks, as_of=nyse_open)
    assert not r_penny.valid and "min_price_usd" in r_penny.rationale

    high_vol_eq = _make_d1_candles(
        [100.0 + i * 0.5 for i in range(155)] + [180.0, 178.0, 172.0],
        start=datetime(2026, 4, 1, 0, 0, tzinfo=timezone.utc),
        spread=25.0,
    )
    with (
        patch.object(connors, "get_historical_candles", AsyncMock(side_effect=[high_vol_eq, spx_bars])),
        patch(
            "monika.application.analysis.strategies.connors_rsi2_equity.get_macro_data_port", return_value=fake_macro
        ),
    ):
        r_atr = await connors.evaluate(session, "#VOL", settings=connors_ticks, as_of=nyse_open)
    assert not r_atr.valid and "ATR14/Close" in r_atr.rationale

    good_eq = _make_d1_candles(
        [100.0 + i * 0.5 for i in range(155)] + [180.0, 179.0, 176.0],
        start=datetime(2026, 4, 1, 0, 0, tzinfo=timezone.utc),
        spread=3.5,
    )
    with (
        patch.object(connors, "get_historical_candles", AsyncMock(side_effect=[good_eq, spx_bars])),
        patch(
            "monika.application.analysis.strategies.connors_rsi2_equity.get_macro_data_port", return_value=fake_macro
        ),
    ):
        r_ok = await connors.evaluate(session, "#NVDA", settings=connors_ticks, as_of=nyse_open)
    assert r_ok.valid and "ranking_score" in r_ok.meta and r_ok.meta["sharpe_mom_60d"] > 0.0

    # MetalsDonchianTrend: 24/7 BTCUSD at 22:00 UTC + ADX/ER filters
    h4_dt = datetime(2026, 11, 17, 22, 0, tzinfo=timezone.utc)
    m_strat = MetalsDonchianTrendStrategy(
        {
            "trading": {
                "edge_strategy": {
                    "strategies": {
                        "metals_donchian_trend": {
                            "applicable_symbols": ["BTCUSD", "XAUUSD"],
                            "adx_min": 22.0,
                            "er_min": 0.25,
                        }
                    }
                }
            }
        }
    )
    h4_up = _make_h4_candles([60000.0 + i * 200.0 for i in range(30)] + [66000.0] * 20 + [66800.0], spread=120.0)
    h4_up[-1]["open"] = 66005.0
    d1_up = _make_d1_candles([30000.0 + i * 100.0 for i in range(265)], spread=200.0)
    with (
        patch.object(m_strat, "get_historical_candles", AsyncMock(side_effect=[h4_up, d1_up])),
        patch(
            "monika.application.analysis.strategies.metals_donchian_trend.get_macro_data_port",
            return_value=fake_macro,
        ),
    ):
        r_btc = await m_strat.evaluate(session, "BTCUSD", as_of=h4_dt)
    assert r_btc.valid and r_btc.direction == "buy"

    # Low ADX reject
    m_high_adx = MetalsDonchianTrendStrategy(
        {
            "trading": {
                "edge_strategy": {
                    "strategies": {"metals_donchian_trend": {"applicable_symbols": ["BTCUSD"], "adx_min": 101.0}}
                }
            }
        }
    )
    with patch.object(m_high_adx, "get_historical_candles", AsyncMock(side_effect=[h4_up, d1_up])):
        r_low_adx = await m_high_adx.evaluate(session, "BTCUSD", as_of=h4_dt)
    assert not r_low_adx.valid and "adx_min" in r_low_adx.rationale

    # Low ER reject (wiggle before breakout lowers Kaufman ER below 0.95)
    h4_wig = _make_h4_candles(
        [60000.0 + i * 200.0 for i in range(30)] + [66000.0 if i % 2 == 0 else 65900.0 for i in range(20)] + [66800.0],
        spread=120.0,
    )
    h4_wig[-1]["open"] = 66005.0
    m_high_er = MetalsDonchianTrendStrategy(
        {
            "trading": {
                "edge_strategy": {
                    "strategies": {"metals_donchian_trend": {"applicable_symbols": ["BTCUSD"], "er_min": 0.95}}
                }
            }
        }
    )
    with patch.object(m_high_er, "get_historical_candles", AsyncMock(side_effect=[h4_wig, d1_up])):
        r_low_er = await m_high_er.evaluate(session, "BTCUSD", as_of=h4_dt)
    assert not r_low_er.valid and "er_min" in r_low_er.rationale

    # AsiaBrkMetals: applicable_symbols restriction + friction guard
    asia = AsiaBrkMetalsStrategy(
        {
            "trading": {
                "edge_strategy": {
                    "strategies": {"asia_brk_metals": {"applicable_symbols": ["XAUUSD"], "max_cost_to_sl_ratio": 0.001}}
                }
            }
        }
    )
    assert not (await asia.evaluate(session, "XAGUSD", as_of=datetime(2026, 11, 17, 8, 0, tzinfo=timezone.utc))).valid

    m15_bars = [
        CandleDict(
            timestamp=(datetime(2026, 11, 17, 1, 0, tzinfo=timezone.utc) + timedelta(minutes=15 * i)).isoformat(),
            open=2600.0,
            high=2602.0,
            low=2598.0,
            close=2600.5,
            volume=50.0,
        )
        for i in range(20)
    ]
    m15_bars.append(
        CandleDict(
            timestamp=datetime(2026, 11, 17, 7, 30, tzinfo=timezone.utc).isoformat(),
            open=2601.0,
            high=2605.0,
            low=2600.5,
            close=2604.0,
            volume=100.0,
        )
    )
    h4_m = _make_h4_candles([2600.0] * 20, spread=2.0)
    d1_m = _make_d1_candles([2500.0 + i * 2.0 for i in range(60)], spread=5.0)
    with patch.object(asia, "get_historical_candles", AsyncMock(side_effect=[m15_bars, h4_m, d1_m])):
        r_afric = await asia.evaluate(session, "XAUUSD", as_of=datetime(2026, 11, 17, 8, 0, tzinfo=timezone.utc))
    assert not r_afric.valid and "Friction/SL" in r_afric.rationale

    asia_ok = AsiaBrkMetalsStrategy(
        {"trading": {"edge_strategy": {"strategies": {"asia_brk_metals": {"applicable_symbols": ["XAUUSD"]}}}}}
    )
    with patch.object(asia_ok, "get_historical_candles", AsyncMock(side_effect=[m15_bars, h4_m, d1_m])):
        r_aok = await asia_ok.evaluate(session, "XAUUSD", as_of=datetime(2026, 11, 17, 8, 0, tzinfo=timezone.utc))
    assert r_aok.valid and r_aok.direction == "buy"


@pytest.mark.asyncio
async def test_cross_sectional_ranking_and_dynamic_exit_parity() -> None:
    """Verify EdgeStrategyRunner Phase 2 ranking_score ordering and OutcomeEvaluator/PIT dynamic dispatch."""
    # 1. PointInTimeBacktestEngine._evaluation_kwargs_for_trade
    t_cta = BacktestTrade(
        symbol="BTCUSD",
        direction="buy",
        entry_time=datetime(2026, 11, 13, 0, 0, tzinfo=timezone.utc),
        entry_price=80000.0,
        stop_loss=76000.0,
        take_profit=100000.0,
        confidence=80,
        confluence_score=10,
        rationale="cta",
        model_used="quant:cta_d1_trend",
        source_strategy_id="cta_d1_trend",
    )
    assert PointInTimeBacktestEngine._evaluation_kwargs_for_trade(t_cta)["timeframe"] == "D1"
    assert PointInTimeBacktestEngine._evaluation_kwargs_for_trade(t_cta)["max_holding_hours"] == 24 * 60

    t_ibs = BacktestTrade(
        symbol="US100",
        direction="buy",
        entry_time=datetime(2026, 11, 13, 14, 35, tzinfo=timezone.utc),
        entry_price=20000.0,
        stop_loss=19600.0,
        take_profit=21200.0,
        confidence=80,
        confluence_score=10,
        rationale="ibs",
        model_used="quant:index_ibs_pullback",
        source_strategy_id="index_ibs_pullback",
    )
    assert PointInTimeBacktestEngine._evaluation_kwargs_for_trade(t_ibs)["exit_mode"] == "equity_sma5_d1"

    # 2. OutcomeEvaluator: CTA D1 trade skips Friday close & uses D1 timeframe
    t_cta.executed_lots = 0.1
    ev = OutcomeEvaluator(
        settings={"trading": {"edge_strategy": {"strategies": {"index_ibs_pullback": {"max_hold_trading_days": 7}}}}}
    )
    fri_bar = {
        "timestamp": datetime(2026, 11, 13, 21, 0, tzinfo=timezone.utc),  # Friday 21:00 UTC
        "open": 80100.0,
        "high": 82000.0,
        "low": 79900.0,
        "close": 81500.0,
    }
    tp_bar = {
        "timestamp": datetime(2026, 11, 16, 0, 0, tzinfo=timezone.utc),
        "open": 81500.0,
        "high": 100500.0,
        "low": 81000.0,
        "close": 100200.0,
    }
    fake_port = MagicMock()
    fake_port.get_ohlcv_bars = AsyncMock(side_effect=[[fri_bar, tp_bar], []])
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def _fake_sess():
        yield MagicMock()

    with (
        patch("monika.application.backtest.outcome_evaluator.get_session", _fake_sess),
        patch("monika.application.backtest.outcome_evaluator.get_backtest_data_port", return_value=fake_port),
    ):
        out = await ev.evaluate_trade(t_cta, apply_costs=False, simulate_guardian=True)
    assert out["exit_reason"] == "tp_hit"

    # 3. EdgeStrategyRunner Phase 2 cross-sectional ranking orders #NVDA (score 3.5) ahead of #AAPL (score 0.5)
    runner = EdgeStrategyRunner(
        settings={
            "trading": {
                "asset_universe": [],
                "quant_universe": ["#AAPL", "#NVDA"],
                "paper_trading": {"enabled": True},
            }
        }
    )
    routed_order: list[str] = []

    async def _fake_route(_runner, _session, sym, _cands, _ts, _reg):
        routed_order.append(sym)

    sig_aapl = EdgeSignal(
        strategy_id="connors_rsi2_equity",
        symbol="#AAPL",
        direction="buy",
        valid=True,
        confidence=0.80,
        entry_price=220.0,
        stop_loss=210.0,
        take_profit=240.0,
        meta={"ranking_score": 0.50},
    )
    sig_nvda = EdgeSignal(
        strategy_id="connors_rsi2_equity",
        symbol="#NVDA",
        direction="buy",
        valid=True,
        confidence=0.78,
        entry_price=140.0,
        stop_loss=130.0,
        take_profit=160.0,
        meta={"ranking_score": 3.50},
    )

    async def _fake_eval_all(_sess, sym, _settings, current_regime=None):
        return [sig_aapl] if sym == "#AAPL" else [sig_nvda]

    fake_risk = MagicMock()
    fake_risk.list_active_symbol_slots = AsyncMock(
        return_value=SimpleNamespace(blocked_slots=[], legacy_block_all=False)
    )
    fake_risk.get_system_config_value = AsyncMock(return_value=None)
    fake_risk.list_recent_closed_positions = AsyncMock(return_value=[])
    fake_risk.get_recent_strategy_analysis_time = AsyncMock(return_value=None)
    fake_decay = MagicMock()
    fake_decay.is_tradeable = MagicMock(return_value=True)

    with (
        clock.frozen_time(datetime(2026, 11, 17, 14, 35, tzinfo=timezone.utc)),
        patch("monika.core.container.resolve_port", return_value=fake_risk),
        patch(
            "monika.application.scheduler.edge_strategy_runner.validate_data_freshness",
            AsyncMock(return_value={"errors": []}),
        ),
        patch("monika.application.scheduler.edge_strategy_runner.get_session", _fake_sess),
        patch(
            "monika.application.scheduler.edge_strategy_runner.StrategyRegistry.evaluate_all",
            side_effect=_fake_eval_all,
        ),
        patch(
            "monika.application.scheduler.edge_strategy_runner.StrategyRegistry.get_tier",
            return_value=SimpleNamespace(value="validated"),
        ),
        patch("monika.application.scheduler.edge_strategy_runner.get_strategy_decay_monitor", return_value=fake_decay),
        patch(
            "monika.application.scheduler.edge_strategy_runner.evaluate_pretrade_gate",
            AsyncMock(return_value=(True, "ok")),
        ),
        patch(
            "monika.application.scheduler.edge_strategy_runner.arbitrate_and_route_candidates",
            side_effect=_fake_route,
        ),
    ):
        await runner.run_once()
    assert routed_order == ["#NVDA", "#AAPL"]

    # 4. PIT checkpoints & full-mode execution covering index_ibs_pullback, weekend 24/7 skip, and cross-sectional ranking
    eng = PointInTimeBacktestEngine(
        start_date=datetime(2026, 11, 13, 0, 0, tzinfo=timezone.utc),  # Friday
        end_date=datetime(2026, 11, 16, 23, 0, tzinfo=timezone.utc),  # Monday
        symbols=["#AAPL", "#NVDA", "US100", "XAUUSD", "BTCUSD"],
        settings={
            "trading": {
                "strategy_profile": "hybrid_optimal",
                "decision_mode": "quant_profile",
                "risk": {
                    "us_equity_max_concurrent": 1,
                    "metals_max_concurrent": 1,
                    "max_concurrent_positions": 10,
                },
                "edge_strategy": {
                    "strategies": {
                        "connors_rsi2_equity": {"enabled": True},
                        "index_ibs_pullback": {"enabled": True, "applicable_symbols": ["US100"]},
                        "cta_d1_trend": {"enabled": True, "applicable_symbols": ["XAUUSD", "BTCUSD"]},
                        "asia_brk_metals": {"enabled": False},
                        "metals_donchian_trend": {"enabled": False},
                        "london_gold_breakout": {"enabled": False},
                    }
                },
            },
            "backtest": {"enforce_risk_gate": False},
        },
    )
    cps = eng._build_quant_checkpoints({"cta_d1_trend", "index_ibs_pullback", "metals_donchian_trend"}, False)
    assert any(dt.weekday() == 5 and met for dt, _eq, met, _ai in cps)
    assert any(dt.weekday() == 0 and eq for dt, eq, _met, _ai in cps)

    # Full-mode dry run proving #NVDA (rank 3.5) beats #AAPL (rank 0.5) for single equity slot + weekend XAUUSD skip
    class _FakeEqStrat:
        applicable_symbols = {"#AAPL", "#NVDA"}
        compatible_regimes = {"ALL"}

        def __init__(self, _s):
            pass

        def is_enabled(self, _sym):
            return True

        async def evaluate(self, session, symbol, settings=None, as_of=None):
            return EdgeSignal(
                strategy_id="connors_rsi2_equity",
                symbol=symbol,
                direction="buy",
                valid=True,
                confidence=0.80,
                entry_price=150.0,
                stop_loss=140.0,
                take_profit=175.0,
                max_hold_minutes=4 * 1440,
                meta={"ranking_score": 3.5 if symbol == "#NVDA" else 0.5},
            )

    class _FakeIbsStrat:
        applicable_symbols = {"US100"}
        compatible_regimes = {"ALL"}

        def __init__(self, _s):
            pass

        def is_enabled(self, _sym):
            return True

        async def evaluate(self, session, symbol, settings=None, as_of=None):
            return EdgeSignal(
                strategy_id="index_ibs_pullback",
                symbol=symbol,
                direction="buy",
                valid=True,
                confidence=0.82,
                entry_price=20000.0,
                stop_loss=19600.0,
                take_profit=21200.0,
                max_hold_minutes=7 * 1440,
                meta={"ranking_score": 0.9},
            )

    class _FakeCtaStrat:
        applicable_symbols = {"XAUUSD", "BTCUSD"}
        compatible_regimes = {"ALL"}

        def __init__(self, _s):
            pass

        def is_enabled(self, _sym):
            return True

        async def evaluate(self, session, symbol, settings=None, as_of=None):
            return EdgeSignal(
                strategy_id="cta_d1_trend",
                symbol=symbol,
                direction="buy",
                valid=True,
                confidence=0.85,
                entry_price=2600.0 if symbol == "XAUUSD" else 85000.0,
                stop_loss=2550.0 if symbol == "XAUUSD" else 81000.0,
                take_profit=2850.0 if symbol == "XAUUSD" else 105000.0,
                max_hold_minutes=60 * 1440,
                meta={"ranking_score": 0.4},
            )

    fake_sizer = MagicMock()
    fake_sizer.risk_percent = 2.0
    fake_sizer.calculate_with_session = AsyncMock(return_value=SimpleNamespace(is_valid=True, recommended_lots=0.1))

    @asynccontextmanager
    async def _pit_sess():
        yield SimpleNamespace(info={})

    def _get_strat(sid: str):
        return {
            "connors_rsi2_equity": _FakeEqStrat,
            "index_ibs_pullback": _FakeIbsStrat,
            "cta_d1_trend": _FakeCtaStrat,
        }.get(sid)

    with (
        patch("monika.application.backtest.point_in_time_engine.get_session", _pit_sess),
        patch("monika.application.backtest.pit_quant_runner.get_backtest_data_port", return_value=None),
        patch("monika.application.analysis.strategies.load_all_strategies"),
        patch("monika.application.analysis.strategies.registry.StrategyRegistry.get_strategy", side_effect=_get_strat),
        patch("monika.core.container.resolve_shared_position_sizer", return_value=fake_sizer),
    ):
        await eng._run_quant_profile_full_mode("quant_profile")

    eq_traded = [t.symbol for t in eng.trades if t.source_strategy_id == "connors_rsi2_equity"]
    assert eq_traded == ["#NVDA"]
    assert any(t.source_strategy_id == "index_ibs_pullback" and t.symbol == "US100" for t in eng.trades)
    assert any(t.source_strategy_id == "cta_d1_trend" and t.symbol == "BTCUSD" for t in eng.trades)
    # Also verify non-equity metals cap guard, natural timeframe cadence filters, & index_ibs_pullback-only run_eq branch
    eng2 = PointInTimeBacktestEngine(
        start_date=datetime(2026, 11, 13, 0, 0, tzinfo=timezone.utc),
        end_date=datetime(2026, 11, 13, 18, 0, tzinfo=timezone.utc),
        symbols=["XAUUSD", "XAGUSD", "US100"],
        settings={
            "trading": {
                "strategy_profile": "hybrid_optimal",
                "decision_mode": "quant_profile",
                "risk": {"metals_max_concurrent": 1, "max_concurrent_positions": 10},
                "edge_strategy": {
                    "strategies": {
                        "connors_rsi2_equity": {"enabled": False},
                        "index_ibs_pullback": {"enabled": True, "applicable_symbols": ["US100"]},
                        "cta_d1_trend": {"enabled": True, "applicable_symbols": ["XAUUSD", "XAGUSD"]},
                        "asia_brk_metals": {"enabled": True, "applicable_symbols": ["XAUUSD"]},
                        "metals_donchian_trend": {"enabled": True, "applicable_symbols": ["XAUUSD"]},
                        "london_gold_breakout": {"enabled": True, "applicable_symbols": ["XAUUSD"]},
                    }
                },
            },
            "backtest": {"enforce_risk_gate": False},
        },
    )

    class _FakeMetalsCta(_FakeCtaStrat):
        applicable_symbols = {"XAUUSD", "XAGUSD"}

    class _FakeNoopStrat:
        applicable_symbols = {"XAUUSD"}
        compatible_regimes = {"ALL"}

        def __init__(self, _s):
            pass

        def is_enabled(self, _sym):
            return True

        async def evaluate(self, session, symbol, settings=None, as_of=None):
            return EdgeSignal(strategy_id="noop", symbol=symbol, direction=None, valid=False, confidence=0.0)

    def _get_strat2(sid: str):
        return {
            "cta_d1_trend": _FakeMetalsCta,
            "index_ibs_pullback": _FakeIbsStrat,
            "asia_brk_metals": _FakeNoopStrat,
            "metals_donchian_trend": _FakeNoopStrat,
            "london_gold_breakout": _FakeNoopStrat,
        }.get(sid)

    with (
        patch("monika.application.backtest.point_in_time_engine.get_session", _pit_sess),
        patch("monika.application.backtest.pit_quant_runner.get_backtest_data_port", return_value=None),
        patch("monika.application.analysis.strategies.load_all_strategies"),
        patch(
            "monika.application.analysis.strategies.registry.StrategyRegistry.get_strategy",
            side_effect=_get_strat2,
        ),
        patch("monika.core.container.resolve_shared_position_sizer", return_value=fake_sizer),
    ):
        await eng2._run_quant_profile_full_mode("quant_profile")
    assert sum(1 for t in eng2.trades if t.source_strategy_id == "cta_d1_trend") == 1
    assert any(t.source_strategy_id == "index_ibs_pullback" and t.symbol == "US100" for t in eng2.trades)


@hyp_settings(max_examples=40, deadline=None)
@given(
    last_close=st.one_of(
        st.floats(allow_nan=True, allow_infinity=True),
        st.floats(min_value=-1e4, max_value=1e6, allow_nan=False, allow_infinity=False),
    ),
    spread=st.one_of(
        st.floats(allow_nan=True, allow_infinity=True),
        st.floats(min_value=-50.0, max_value=500.0, allow_nan=False, allow_infinity=False),
    ),
)
def test_hypothesis_cta_and_ibs_fail_closed_on_extreme_floats(last_close: float, spread: float) -> None:
    """Property test: CTA D1 and Index IBS never crash on NaN/Inf/negative floats and always respect bracket geometry."""
    import asyncio

    async def _check() -> None:
        session = create_mock_async_session()
        as_of = datetime(2026, 11, 17, 14, 35, tzinfo=timezone.utc)
        closes_cta = [1000.0 + i * 5.0 for i in range(64)] + [last_close]
        bars_cta = [
            CandleDict(
                timestamp=(datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(days=i)).isoformat(),
                open=c,
                high=c + spread,
                low=c - spread,
                close=c,
                volume=100.0,
            )
            for i, c in enumerate(closes_cta)
        ]
        cta = CtaD1TrendStrategy({})
        with patch.object(cta, "get_historical_candles", AsyncMock(return_value=bars_cta)):
            sig = await cta.evaluate(session, "BTCUSD", as_of=as_of)
        if sig.valid:
            assert sig.entry_price is not None and sig.stop_loss is not None and sig.take_profit is not None
            assert sig.stop_loss > 0 and sig.take_profit > 0
            if sig.direction == "buy":
                assert sig.stop_loss < sig.entry_price < sig.take_profit
            else:
                assert sig.take_profit < sig.entry_price < sig.stop_loss

        closes_ibs = [18000.0 + i * 5.0 for i in range(204)] + [last_close]
        bars_ibs = [
            CandleDict(
                timestamp=(datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(days=i)).isoformat(),
                open=c,
                high=c + spread,
                low=c - spread,
                close=c,
                volume=100.0,
            )
            for i, c in enumerate(closes_ibs)
        ]
        ibs = IndexIbsPullbackStrategy({})
        with patch.object(ibs, "get_historical_candles", AsyncMock(return_value=bars_ibs)):
            sig2 = await ibs.evaluate(session, "US100", as_of=as_of)
        if sig2.valid:
            assert sig2.entry_price is not None and sig2.stop_loss is not None and sig2.take_profit is not None
            assert sig2.stop_loss > 0 and sig2.stop_loss < sig2.entry_price < sig2.take_profit

    asyncio.run(_check())
