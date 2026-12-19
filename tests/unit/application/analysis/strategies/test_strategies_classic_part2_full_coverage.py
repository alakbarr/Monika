"""Branch-complete unit coverage for remaining 13 classic quantitative strategies."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np
import pytest

import monika.application.analysis.strategies.connors_rsi2_equity as connors_mod
import monika.application.analysis.strategies.tri_convergent_alpha as tca_mod
import monika.application.analysis.strategies.tsm_momentum as tsm_mod
import monika.core.primitives.clock as clock_mod
from monika.application.analysis.strategies.asia_brk_metals import AsiaBrkMetalsStrategy
from monika.application.analysis.strategies.base_strategy import CandleDict, EdgeStrategy
from monika.application.analysis.strategies.btcusd_dynamic_donchian import BTCUSDDynamicDonchianStrategy
from monika.application.analysis.strategies.connors_rsi2_equity import (
    ConnorsRsi2EquityStrategy,
    _bar_et_date,
)
from monika.application.analysis.strategies.metals_donchian_trend import MetalsDonchianTrendStrategy
from monika.application.analysis.strategies.smc_fvg import SMCFairValueGapStrategy
from monika.application.analysis.strategies.smt_divergence import SMTDivergenceStrategy
from monika.application.analysis.strategies.tokyo_range_fade import TokyoRangeFadeStrategy
from monika.application.analysis.strategies.tri_convergent_alpha import TriConvergentAlphaStrategy
from monika.application.analysis.strategies.tsm_momentum import (
    TimeSeriesMomentum,
    TrendTrailingMomentum,
)
from monika.application.analysis.strategies.usdjpy_atr_exhaustion import USDJPYATRExhaustionStrategy
from monika.application.analysis.strategies.xauusd_atr_exhaustion import XAUUSDATRExhaustionStrategy
from monika.application.analysis.strategies.xti_pairs_readiness import XTIPairsReadiness
from monika.application.analysis.strategies.xtiusd_atr_exhaustion import XTIUSDATRExhaustionStrategy


def _bars(
    n: int,
    base: float = 100.0,
    step: float = 0.0,
    spread: float = 1.0,
    start: datetime | None = None,
    hours: int = 1,
    vol: float = 100.0,
) -> list[CandleDict]:
    t0 = start or datetime(2026, 5, 1, 0, 0, tzinfo=timezone.utc)
    return [
        CandleDict(
            {
                "timestamp": (t0 + timedelta(hours=i * hours)).isoformat(),
                "open": base + i * step - 0.1,
                "high": base + i * step + spread,
                "low": base + i * step - spread,
                "close": base + i * step,
                "volume": vol,
            }
        )
        for i in range(n)
    ]


@pytest.mark.asyncio
async def test_donchian_tokyo_fade_tsm_and_exhaustion(db_session, monkeypatch) -> None:
    now = datetime(2026, 5, 10, 3, 0, tzinfo=timezone.utc)

    # 1. btcusd_dynamic_donchian (44, 69-185)
    dyn = BTCUSDDynamicDonchianStrategy({})
    assert (await dyn.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False
    monkeypatch.setattr(dyn, "get_historical_candles", AsyncMock(return_value=_bars(20)))
    assert (await dyn.evaluate(db_session, "BTCUSD", {}, as_of=now)).valid is False

    # Expanding vol_ratio >= 1.15 + buy breakout
    exp_bars = _bars(90, base=50000.0, step=0.0, spread=5.0, vol=100.0) + [
        CandleDict({"open": 50000.0, "high": 50500.0, "low": 49900.0, "close": 50400.0, "volume": 500.0})
        for _ in range(10)
    ]
    exp_bars[-1] = CandleDict({"open": 50400.0, "high": 51000.0, "low": 50300.0, "close": 50900.0, "volume": 1000.0})
    monkeypatch.setattr(dyn, "get_historical_candles", AsyncMock(return_value=exp_bars))
    assert (await dyn.evaluate(db_session, "BTCUSD", {}, as_of=now)).direction == "buy"

    # Contracting vol_ratio <= 0.85 + sell breakdown
    con_bars = (
        _bars(85, base=50000.0, step=0.0, spread=200.0, vol=100.0)
        + _bars(14, base=50000.0, step=0.0, spread=5.0, vol=100.0)
        + [CandleDict({"open": 50000.0, "high": 50010.0, "low": 49400.0, "close": 49500.0, "volume": 1000.0})]
    )
    monkeypatch.setattr(dyn, "get_historical_candles", AsyncMock(return_value=con_bars))
    assert (await dyn.evaluate(db_session, "BTCUSD", {}, as_of=now)).direction == "sell"

    # Mid vol scale (0.85..1.15) + neutral channel
    mid_bars = _bars(85, base=50000.0, step=0.0, spread=10.0, vol=100.0) + _bars(
        15, base=50000.0, step=0.0, spread=10.0, vol=100.0
    )
    monkeypatch.setattr(dyn, "get_historical_candles", AsyncMock(return_value=mid_bars))
    assert (await dyn.evaluate(db_session, "BTCUSD", {}, as_of=now)).valid is False

    # Empty channel_slice branch when min_lookback > 80
    dyn_wide = BTCUSDDynamicDonchianStrategy(
        {"trading": {"edge_strategy": {"btcusd_dynamic_donchian": {"min_lookback": 120, "max_lookback": 48}}}}
    )
    monkeypatch.setattr(dyn_wide, "get_historical_candles", AsyncMock(return_value=_bars(85, base=50000.0, spread=5.0)))
    assert (await dyn_wide.evaluate(db_session, "BTCUSD", {}, as_of=now)).valid is False

    # 2. tokyo_range_fade
    assert EdgeStrategy.compute_atr(_bars(5)) == 0.0
    assert EdgeStrategy.compute_rsi([1.0, 2.0], method="sma") == 50.0
    assert EdgeStrategy.compute_rsi([1.0 + i * 0.1 for i in range(20)], method="sma") == 100.0
    assert (
        EdgeStrategy.compute_rsi([10.0 - i * 0.1 + (0.02 if i % 3 == 0 else 0.0) for i in range(20)], method="sma")
        < 100.0
    )
    trf = TokyoRangeFadeStrategy({})
    assert (await trf.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False
    assert (await trf.evaluate(db_session, "GBPUSD", {}, as_of=now.replace(hour=10))).valid is False
    monkeypatch.setattr(trf, "get_historical_candles", AsyncMock(return_value=_bars(10)))
    assert (await trf.evaluate(db_session, "GBPUSD", {}, as_of=now)).valid is False
    monkeypatch.setattr(trf, "get_historical_candles", AsyncMock(return_value=_bars(22, base=1.25, spread=0.0)))
    assert (await trf.evaluate(db_session, "GBPUSD", {}, as_of=now)).valid is False
    trf_sell = _bars(21, base=1.25, step=0.002, spread=0.002) + [
        CandleDict({"open": 1.298, "high": 1.305, "low": 1.280, "close": 1.282})
    ]
    monkeypatch.setattr(trf, "get_historical_candles", AsyncMock(return_value=trf_sell))
    assert (await trf.evaluate(db_session, "GBPUSD", {}, as_of=now)).direction == "sell"
    trf_buy = _bars(21, base=1.30, step=-0.002, spread=0.002) + [
        CandleDict({"open": 1.252, "high": 1.270, "low": 1.240, "close": 1.268})
    ]
    monkeypatch.setattr(trf, "get_historical_candles", AsyncMock(return_value=trf_buy))
    assert (await trf.evaluate(db_session, "GBPUSD", {}, as_of=now)).direction == "buy"
    monkeypatch.setattr(
        trf, "get_historical_candles", AsyncMock(return_value=_bars(22, base=1.25, step=0.0, spread=0.01))
    )
    assert (await trf.evaluate(db_session, "GBPUSD", {}, as_of=now)).valid is False

    # 3. tsm_momentum & TrendTrailingMomentum
    tsm = TimeSeriesMomentum(
        {"trading": {"edge_strategy": {"tsm_momentum": {"lookback_short": 4, "lookback_med": 6, "lookback_long": 8}}}}
    )
    # H1 fallback with mixed date strings & datetimes (< min_lb + 1 -> fail, then >= min_lb + 1 -> proceed)
    monkeypatch.setattr(tsm, "get_historical_candles", AsyncMock(side_effect=[_bars(1, base=150.0), _bars(3, hours=1)]))
    assert (await tsm.evaluate(db_session, "USDJPY", {}, as_of=now)).valid is False

    h1_daily = [
        CandleDict(
            {
                "timestamp": datetime(2026, 4, 1 + i, 12, 0, tzinfo=timezone.utc)
                if i % 2 == 0
                else (datetime(2026, 4, 1 + i, 12, 0, tzinfo=timezone.utc)).isoformat(),
                "close": 140.0 + i * 0.5,
            }
        )
        for i in range(15)
    ]
    # Flat agreement failure & insufficient votes (< 2 lookbacks)
    tsm_short_votes = TimeSeriesMomentum(
        {
            "trading": {
                "edge_strategy": {"tsm_momentum": {"lookback_short": 4, "lookback_med": 100, "lookback_long": 200}}
            }
        }
    )
    monkeypatch.setattr(
        tsm_short_votes, "get_historical_candles", AsyncMock(return_value=_bars(6, base=1.1, step=0.01, hours=24))
    )
    assert (await tsm_short_votes.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False

    monkeypatch.setattr(tsm, "get_historical_candles", AsyncMock(return_value=_bars(12, base=1.1, step=0.0, hours=24)))
    assert (await tsm.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False

    # STRICT_REGIME fail + SMC conflict + TimesFM vetoes & confirming skew & exception
    monkeypatch.setattr(tsm, "get_historical_candles", AsyncMock(side_effect=[[], h1_daily]))
    monkeypatch.setattr(tsm_mod, "classify_market_regime", AsyncMock(return_value={"regime": "RANGING"}))
    assert (await tsm.evaluate(db_session, "USDJPY", {}, as_of=now)).valid is False

    monkeypatch.setattr(tsm_mod, "classify_market_regime", AsyncMock(return_value={"regime": "TREND"}))
    tsm_up = _bars(12, base=150.0, step=0.5, hours=24)
    tsm_down = _bars(12, base=150.0, step=-0.5, hours=24)
    port_smc_bear = SimpleNamespace(
        get_active_smc_zones=AsyncMock(return_value={"structure_breaks": [{"direction": "bearish"}]})
    )
    monkeypatch.setattr(tsm_mod, "get_analysis_data_port", lambda *_a: port_smc_bear)
    monkeypatch.setattr(tsm, "get_historical_candles", AsyncMock(return_value=tsm_up))
    assert (await tsm.evaluate(db_session, "USDJPY", {}, as_of=now)).valid is False

    port_smc_bull = SimpleNamespace(
        get_active_smc_zones=AsyncMock(return_value={"structure_breaks": [{"direction": "bullish"}]})
    )
    monkeypatch.setattr(tsm_mod, "get_analysis_data_port", lambda *_a: port_smc_bull)
    monkeypatch.setattr(
        "monika.domain.ports.runtime_ports.get_timesfm_engine",
        lambda: (
            lambda _s: SimpleNamespace(
                get_latest_forecast=AsyncMock(return_value={"is_fallback": False, "quantile_skew": -0.5})
            )
        ),
    )
    assert (await tsm.evaluate(db_session, "USDJPY", {}, as_of=now)).valid is False

    monkeypatch.setattr(
        port_smc_bull, "get_active_smc_zones", AsyncMock(return_value={"structure_breaks": [{"direction": "bearish"}]})
    )
    monkeypatch.setattr(tsm, "get_historical_candles", AsyncMock(return_value=tsm_down))
    monkeypatch.setattr(
        "monika.domain.ports.runtime_ports.get_timesfm_engine",
        lambda: (
            lambda _s: SimpleNamespace(
                get_latest_forecast=AsyncMock(return_value={"is_fallback": False, "quantile_skew": 0.5})
            )
        ),
    )
    assert (await tsm.evaluate(db_session, "USDJPY", {}, as_of=now)).valid is False

    monkeypatch.setattr(
        "monika.domain.ports.runtime_ports.get_timesfm_engine",
        lambda: (
            lambda _s: SimpleNamespace(
                get_latest_forecast=AsyncMock(return_value={"is_fallback": False, "quantile_skew": -0.25})
            )
        ),
    )
    sig_tsm_sell = await tsm.evaluate(db_session, "USDJPY", {}, as_of=now)
    assert sig_tsm_sell.valid is True and sig_tsm_sell.direction == "sell"

    monkeypatch.setattr(
        "monika.domain.ports.runtime_ports.get_timesfm_engine", lambda: (_ for _ in ()).throw(RuntimeError("tfm err"))
    )
    assert (await tsm.evaluate(db_session, "USDJPY", {}, as_of=now)).valid is True
    assert TrendTrailingMomentum({}).strategy_id == "trend_trailing"

    # Non-strict symbol (EURUSD), empty D1 breaks, TimesFM None & neutral skew, entry_p=0
    port_smc_empty = SimpleNamespace(get_active_smc_zones=AsyncMock(return_value={"structure_breaks": []}))
    monkeypatch.setattr(tsm_mod, "get_analysis_data_port", lambda *_a: port_smc_empty)
    monkeypatch.setattr("monika.domain.ports.runtime_ports.get_timesfm_engine", lambda: None)
    monkeypatch.setattr(tsm, "get_historical_candles", AsyncMock(return_value=tsm_up))
    assert (await tsm.evaluate(db_session, "EURUSD", {}, as_of=now)).direction == "buy"
    monkeypatch.setattr(
        "monika.domain.ports.runtime_ports.get_timesfm_engine",
        lambda: (
            lambda _s: SimpleNamespace(
                get_latest_forecast=AsyncMock(return_value={"is_fallback": False, "quantile_skew": 0.0})
            )
        ),
    )
    assert (await tsm.evaluate(db_session, "EURUSD", {}, as_of=now)).direction == "buy"
    tsm_zero_entry = _bars(11, base=1.1, step=0.0, hours=24) + [
        CandleDict({"timestamp": "2026-05-09T00:00:00+00:00", "open": 0.0, "high": 0.0, "low": 0.0, "close": 0.0})
    ]
    monkeypatch.setattr(tsm, "get_historical_candles", AsyncMock(return_value=tsm_zero_entry))
    sig_zero_ep = await tsm.evaluate(db_session, "EURUSD", {}, as_of=now)
    assert sig_zero_ep.valid is True and sig_zero_ep.stop_loss is None

    # 4-6. usdjpy, xauusd, xtiusd ATR exhaustion
    uj = USDJPYATRExhaustionStrategy({})
    assert (await uj.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False
    monkeypatch.setattr(uj, "get_historical_candles", AsyncMock(return_value=_bars(10)))
    assert (await uj.evaluate(db_session, "USDJPY", {}, as_of=now)).valid is False
    uj_sell = (
        [CandleDict({"open": 146.0, "high": 146.2, "low": 145.4, "close": 145.6})]
        + _bars(75, base=145.0, step=0.1, spread=0.2)
        + [CandleDict({"open": 160.0, "high": 161.0, "low": 157.0, "close": 158.0})]
    )
    monkeypatch.setattr(uj, "get_historical_candles", AsyncMock(return_value=uj_sell))
    assert (await uj.evaluate(db_session, "USDJPY", {}, as_of=now)).direction == "sell"
    uj_buy = (
        [CandleDict({"open": 159.0, "high": 159.8, "low": 158.8, "close": 159.5})]
        + _bars(75, base=160.0, step=-0.1, spread=0.2)
        + [CandleDict({"open": 144.0, "high": 147.0, "low": 143.0, "close": 146.5})]
    )
    monkeypatch.setattr(uj, "get_historical_candles", AsyncMock(return_value=uj_buy))
    assert (await uj.evaluate(db_session, "USDJPY", {}, as_of=now)).direction == "buy"
    monkeypatch.setattr(
        uj, "get_historical_candles", AsyncMock(return_value=_bars(75, base=150.0, step=0.0, spread=0.5))
    )
    assert (await uj.evaluate(db_session, "USDJPY", {}, as_of=now)).valid is False
    uj_sell_norej = uj_sell[:-1] + [CandleDict({"open": 157.5, "high": 160.2, "low": 157.0, "close": 160.0})]
    monkeypatch.setattr(uj, "get_historical_candles", AsyncMock(return_value=uj_sell_norej))
    assert (await uj.evaluate(db_session, "USDJPY", {}, as_of=now)).valid is False
    uj_buy_norej = uj_buy[:-1] + [CandleDict({"open": 146.5, "high": 147.0, "low": 143.8, "close": 144.0})]
    monkeypatch.setattr(uj, "get_historical_candles", AsyncMock(return_value=uj_buy_norej))
    assert (await uj.evaluate(db_session, "USDJPY", {}, as_of=now)).valid is False
    monkeypatch.setattr(uj, "get_historical_candles", AsyncMock(side_effect=RuntimeError("uj boom")))
    assert (await uj.evaluate(db_session, "USDJPY", {}, as_of=now)).valid is False

    xau_ex = XAUUSDATRExhaustionStrategy({})
    assert (await xau_ex.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False
    monkeypatch.setattr(xau_ex, "get_historical_candles", AsyncMock(return_value=_bars(10)))
    assert (await xau_ex.evaluate(db_session, "XAUUSD", {}, as_of=now)).valid is False
    monkeypatch.setattr(xau_ex, "get_historical_candles", AsyncMock(return_value=_bars(60, base=2500.0, spread=0.0)))
    assert (await xau_ex.evaluate(db_session, "XAUUSD", {}, as_of=now)).valid is False
    xau_sell = _bars(65, base=2500.0, step=1.0, spread=0.5) + [
        CandleDict({"open": 2580.0, "high": 2585.0, "low": 2578.0, "close": 2584.0})
    ]
    monkeypatch.setattr(xau_ex, "get_historical_candles", AsyncMock(return_value=xau_sell))
    assert (await xau_ex.evaluate(db_session, "XAUUSD", {}, as_of=now)).direction == "sell"
    xau_buy = _bars(65, base=2580.0, step=-1.0, spread=0.5) + [
        CandleDict({"open": 2500.0, "high": 2502.0, "low": 2495.0, "close": 2496.0})
    ]
    monkeypatch.setattr(xau_ex, "get_historical_candles", AsyncMock(return_value=xau_buy))
    assert (await xau_ex.evaluate(db_session, "XAUUSD", {}, as_of=now)).direction == "buy"
    monkeypatch.setattr(
        xau_ex, "get_historical_candles", AsyncMock(return_value=_bars(65, base=2500.0, step=0.0, spread=1.0))
    )
    assert (await xau_ex.evaluate(db_session, "XAUUSD", {}, as_of=now)).valid is False

    xti_ex = XTIUSDATRExhaustionStrategy({})
    assert (await xti_ex.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False
    monkeypatch.setattr(xti_ex, "get_historical_candles", AsyncMock(return_value=_bars(10)))
    assert (await xti_ex.evaluate(db_session, "XTIUSD", {}, as_of=now)).valid is False
    monkeypatch.setattr(xti_ex, "get_historical_candles", AsyncMock(return_value=_bars(65, base=75.0, spread=0.0)))
    assert (await xti_ex.evaluate(db_session, "XTIUSD", {}, as_of=now)).valid is False
    xti_sell = _bars(65, base=70.0, step=0.2, spread=0.3) + [
        CandleDict({"open": 88.0, "high": 90.0, "low": 87.5, "close": 89.5})
    ]
    monkeypatch.setattr(xti_ex, "get_historical_candles", AsyncMock(return_value=xti_sell))
    assert (await xti_ex.evaluate(db_session, "XTIUSD", {}, as_of=now)).direction == "sell"
    xti_buy = _bars(65, base=90.0, step=-0.2, spread=0.3) + [
        CandleDict({"open": 70.0, "high": 70.5, "low": 68.0, "close": 68.5})
    ]
    monkeypatch.setattr(xti_ex, "get_historical_candles", AsyncMock(return_value=xti_buy))
    assert (await xti_ex.evaluate(db_session, "XTIUSD", {}, as_of=now)).direction == "buy"
    monkeypatch.setattr(xti_ex, "get_historical_candles", AsyncMock(return_value=_bars(65, base=75.0, spread=0.3)))
    assert (await xti_ex.evaluate(db_session, "XTIUSD", {}, as_of=now)).valid is False
    monkeypatch.setattr(xti_ex, "get_historical_candles", AsyncMock(side_effect=RuntimeError("xti err")))
    assert (await xti_ex.evaluate(db_session, "XTIUSD", {}, as_of=now)).valid is False


@pytest.mark.asyncio
async def test_smc_smt_metals_connors_tri_and_xti_pairs(db_session, tmp_path, monkeypatch) -> None:
    now = datetime(2026, 5, 10, 8, 0, tzinfo=timezone.utc)

    # 7. smc_fvg (53-159)
    fvg = SMCFairValueGapStrategy({})
    bull_fvg_bars = _bars(12, base=1.10, spread=0.001) + [
        CandleDict({"open": 1.100, "high": 1.101, "low": 1.099, "close": 1.100}),
        CandleDict({"open": 1.101, "high": 1.110, "low": 1.100, "close": 1.109}),
        CandleDict({"open": 1.109, "high": 1.115, "low": 1.105, "close": 1.112}),
        CandleDict({"open": 1.112, "high": 1.113, "low": 1.108, "close": 1.103}),  # retesting [1.101..1.105]
    ]
    monkeypatch.setattr(fvg, "get_historical_candles", AsyncMock(return_value=bull_fvg_bars))
    assert (await fvg.evaluate(db_session, "EURUSD", {}, as_of=now)).direction == "buy"

    bear_fvg_bars = _bars(12, base=1.10, spread=0.001) + [
        CandleDict({"open": 1.100, "high": 1.102, "low": 1.100, "close": 1.101}),
        CandleDict({"open": 1.100, "high": 1.101, "low": 1.089, "close": 1.090}),
        CandleDict({"open": 1.090, "high": 1.094, "low": 1.088, "close": 1.090}),
        CandleDict({"open": 1.090, "high": 1.098, "low": 1.090, "close": 1.097}),  # retesting [1.094..1.100]
    ]
    monkeypatch.setattr(fvg, "get_historical_candles", AsyncMock(return_value=bear_fvg_bars))
    assert (await fvg.evaluate(db_session, "EURUSD", {}, as_of=now)).direction == "sell"
    monkeypatch.setattr(fvg, "get_historical_candles", AsyncMock(return_value=_bars(20, base=1.10, spread=0.002)))
    assert (await fvg.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False
    mit_bull = bull_fvg_bars[:-1] + [
        CandleDict({"open": 1.105, "high": 1.106, "low": 1.102, "close": 1.104}),
        CandleDict({"open": 1.104, "high": 1.105, "low": 1.103, "close": 1.104}),
    ]
    monkeypatch.setattr(fvg, "get_historical_candles", AsyncMock(return_value=mit_bull))
    assert (await fvg.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False
    mit_bear = bear_fvg_bars[:-1] + [
        CandleDict({"open": 1.095, "high": 1.098, "low": 1.093, "close": 1.096}),
        CandleDict({"open": 1.096, "high": 1.097, "low": 1.095, "close": 1.096}),
    ]
    monkeypatch.setattr(fvg, "get_historical_candles", AsyncMock(return_value=mit_bear))
    assert (await fvg.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False
    out_bull = bull_fvg_bars[:-1] + [CandleDict({"open": 1.12, "high": 1.13, "low": 1.118, "close": 1.125})]
    monkeypatch.setattr(fvg, "get_historical_candles", AsyncMock(return_value=out_bull))
    assert (await fvg.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False
    out_bear = bear_fvg_bars[:-1] + [CandleDict({"open": 1.085, "high": 1.086, "low": 1.080, "close": 1.081})]
    monkeypatch.setattr(fvg, "get_historical_candles", AsyncMock(return_value=out_bear))
    assert (await fvg.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False
    q = 2.0**69 + 2.0**18
    d = 131072.0
    bull_zero_risk = [CandleDict({"open": q, "high": q, "low": q, "close": q}) for _ in range(17)] + [
        CandleDict({"open": q, "high": q + d, "low": q, "close": q + d}),
        CandleDict({"open": q + d, "high": q + d, "low": q + d, "close": q + d}),
        CandleDict({"open": q, "high": q, "low": q, "close": q}),
    ]
    monkeypatch.setattr(fvg, "get_historical_candles", AsyncMock(return_value=bull_zero_risk))
    assert (await fvg.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False
    bear_zero_risk = [CandleDict({"open": q, "high": q, "low": q, "close": q}) for _ in range(16)] + [
        CandleDict({"open": q + d, "high": q + d, "low": q + d, "close": q + d}),
        CandleDict({"open": q + d, "high": q + d, "low": q, "close": q}),
        CandleDict({"open": q, "high": q, "low": q, "close": q}),
        CandleDict({"open": q, "high": q, "low": q, "close": q}),
    ]
    monkeypatch.setattr(fvg, "get_historical_candles", AsyncMock(return_value=bear_zero_risk))
    assert (await fvg.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False

    with monkeypatch.context() as mp:
        mp.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
        monkeypatch.setattr(fvg, "get_historical_candles", AsyncMock(return_value=bull_fvg_bars))
        assert (await fvg.evaluate(db_session, "EURUSD", {}, as_of=now)).direction == "buy"
        monkeypatch.setattr(fvg, "get_historical_candles", AsyncMock(return_value=bear_fvg_bars))
        assert (await fvg.evaluate(db_session, "EURUSD", {}, as_of=now)).direction == "sell"
        monkeypatch.setattr(fvg, "get_historical_candles", AsyncMock(return_value=mit_bull))
        assert (await fvg.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False
        monkeypatch.setattr(fvg, "get_historical_candles", AsyncMock(return_value=mit_bear))
        assert (await fvg.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False

    # 8. smt_divergence
    assert EdgeStrategy.compute_atr(_bars(5)) == 0.0
    assert EdgeStrategy.compute_rsi_series([1.0, 2.0]) == [50.0, 50.0]
    assert EdgeStrategy.compute_rsi_series([10.0, 9.0, 10.0, 9.0] * 5, period=14)[-1] < 100.0
    smt = SMTDivergenceStrategy({})
    monkeypatch.setattr(smt, "get_historical_candles", AsyncMock(return_value=_bars(10)))
    assert (await smt.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False
    monkeypatch.setattr(smt, "get_historical_candles", AsyncMock(return_value=_bars(25, base=1.10, spread=0.0)))
    assert (await smt.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False
    # Bullish SMT: mixed oscillations raising RSI at curr > ref_rsi + 2 while curr_low < ref_low
    smt_buy = _bars(16, base=1.10, step=0.0, spread=0.002) + [
        CandleDict(
            {"open": 1.105, "high": 1.106, "low": 1.095, "close": 1.096}
        ),  # -9 ref_bar: sharp drop lowers ref_rsi
        CandleDict({"open": 1.096, "high": 1.098, "low": 1.094, "close": 1.097}),
        CandleDict({"open": 1.097, "high": 1.102, "low": 1.096, "close": 1.101}),
        CandleDict({"open": 1.101, "high": 1.105, "low": 1.100, "close": 1.104}),
        CandleDict({"open": 1.104, "high": 1.107, "low": 1.103, "close": 1.106}),
        CandleDict({"open": 1.106, "high": 1.109, "low": 1.105, "close": 1.108}),
        CandleDict({"open": 1.108, "high": 1.111, "low": 1.107, "close": 1.110}),
        CandleDict({"open": 1.110, "high": 1.113, "low": 1.109, "close": 1.112}),
        CandleDict({"open": 1.100, "high": 1.115, "low": 1.090, "close": 1.114}),  # curr_low=1.090 < 1.095 & high RSI
    ]
    monkeypatch.setattr(smt, "get_historical_candles", AsyncMock(return_value=smt_buy))
    assert (await smt.evaluate(db_session, "EURUSD", {}, as_of=now)).direction == "buy"
    smt_sell = _bars(16, base=1.10, step=0.0, spread=0.002) + [
        CandleDict({"open": 1.100, "high": 1.115, "low": 1.099, "close": 1.114}),  # -9 ref_bar: spike up raises ref_rsi
        CandleDict({"open": 1.114, "high": 1.115, "low": 1.110, "close": 1.111}),
        CandleDict({"open": 1.111, "high": 1.112, "low": 1.106, "close": 1.107}),
        CandleDict({"open": 1.107, "high": 1.108, "low": 1.102, "close": 1.103}),
        CandleDict({"open": 1.103, "high": 1.104, "low": 1.098, "close": 1.099}),
        CandleDict({"open": 1.099, "high": 1.100, "low": 1.094, "close": 1.095}),
        CandleDict({"open": 1.095, "high": 1.096, "low": 1.090, "close": 1.091}),
        CandleDict({"open": 1.091, "high": 1.092, "low": 1.086, "close": 1.087}),
        CandleDict({"open": 1.110, "high": 1.120, "low": 1.080, "close": 1.085}),  # curr_high=1.120 > 1.115 & low RSI
    ]
    monkeypatch.setattr(smt, "get_historical_candles", AsyncMock(return_value=smt_sell))
    assert (await smt.evaluate(db_session, "EURUSD", {}, as_of=now)).direction == "sell"
    monkeypatch.setattr(smt, "get_historical_candles", AsyncMock(return_value=_bars(25, base=1.10, spread=0.002)))
    assert (await smt.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False

    # 9. metals_donchian_trend (LONG-ONLY >= 260 D1 bars & macro intermarket gate)
    md = MetalsDonchianTrendStrategy({"trading": {"edge_strategy": {"metals_donchian_trend": {"donchian_period": 5}}}})
    assert (await md.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False
    assert (await md.evaluate(db_session, "XAUUSD", {}, as_of=now.replace(hour=21))).valid is False
    monkeypatch.setattr(md, "get_historical_candles", AsyncMock(return_value=_bars(4)))
    assert (await md.evaluate(db_session, "XAUUSD", {}, as_of=now)).valid is False
    d1_up = _bars(265, base=2000.0, step=2.0, spread=2.0, start=datetime(2025, 6, 1, tzinfo=timezone.utc), hours=24)
    monkeypatch.setattr(
        md, "get_historical_candles", AsyncMock(side_effect=[_bars(12, base=2500.0, spread=0.0), d1_up])
    )
    assert (await md.evaluate(db_session, "XAUUSD", {}, as_of=now)).valid is False
    h4_sell = _bars(16, base=2500.0, step=0.0, spread=2.0, hours=4) + [
        CandleDict({"open": 2500.0, "high": 2501.0, "low": 2490.0, "close": 2492.0})
    ]
    monkeypatch.setattr(md, "get_historical_candles", AsyncMock(side_effect=[h4_sell, d1_up]))
    assert (await md.evaluate(db_session, "XAUUSD", {}, as_of=now)).valid is False  # LONG-ONLY: breakdown blocked
    h4_buy = _bars(16, base=2500.0, step=0.0, spread=2.0, hours=4) + [
        CandleDict({"open": 2500.0, "high": 2512.0, "low": 2499.0, "close": 2510.0})
    ]
    fake_md_macro = SimpleNamespace(
        get_vix_series=AsyncMock(return_value=[{"close": 16.5}]),
        get_latest_dxy=AsyncMock(return_value=[{"close": 100.0}] * 50),
        has_upcoming_high_impact_event=AsyncMock(return_value=False),
    )
    monkeypatch.setattr(
        "monika.application.analysis.strategies.metals_donchian_trend.get_macro_data_port",
        lambda _sess: fake_md_macro,
    )
    monkeypatch.setattr(md, "get_historical_candles", AsyncMock(side_effect=[h4_buy, d1_up]))
    assert (await md.evaluate(db_session, "XAUUSD", {}, as_of=now)).direction == "buy"
    monkeypatch.setattr(
        md, "get_historical_candles", AsyncMock(side_effect=[_bars(17, base=2500.0, spread=2.0, hours=4), d1_up])
    )
    assert (await md.evaluate(db_session, "XAUUSD", {}, as_of=now)).valid is False

    # 10. asia_brk_metals
    abm = AsiaBrkMetalsStrategy({})
    assert (await abm.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False
    assert (await abm.evaluate(db_session, "XAUUSD", {}, as_of=now.replace(hour=15))).valid is False
    monkeypatch.setattr(abm, "get_historical_candles", AsyncMock(return_value=_bars(5)))
    assert (await abm.evaluate(db_session, "XAUUSD", {}, as_of=now)).valid is False
    d1_55_down = _bars(
        55, base=2500.0, step=-2.0, spread=1.0, start=datetime(2026, 2, 1, tzinfo=timezone.utc), hours=24
    )
    h4_20 = _bars(20, base=2500.0, spread=5.0, start=datetime(2026, 5, 1, tzinfo=timezone.utc), hours=4)
    m15_no_asia = _bars(25, base=2500.0, spread=1.0, start=datetime(2026, 5, 9, 10, 0, tzinfo=timezone.utc))
    monkeypatch.setattr(abm, "get_historical_candles", AsyncMock(side_effect=[m15_no_asia, h4_20, d1_55_down]))
    assert (await abm.evaluate(db_session, "XAUUSD", {}, as_of=now)).valid is False

    asia_12 = [
        CandleDict(
            {
                "timestamp": datetime(2026, 5, 10, 1 + i // 3, (i % 3) * 15, tzinfo=timezone.utc).isoformat(),
                "open": 2500.0,
                "high": 2500.0,
                "low": 2500.0,
                "close": 2500.0,
            }
        )
        for i in range(12)
    ] + [
        CandleDict(
            {
                "timestamp": datetime(2026, 5, 10, 6 + i // 4, (i % 4) * 15, tzinfo=timezone.utc).isoformat(),
                "open": 2500.0,
                "high": 2500.0,
                "low": 2500.0,
                "close": 2500.0,
            }
        )
        for i in range(8)
    ]
    monkeypatch.setattr(abm, "get_historical_candles", AsyncMock(side_effect=[asia_12, h4_20, d1_55_down]))
    assert (await abm.evaluate(db_session, "XAUUSD", {}, as_of=now)).valid is False

    # Bad Asia range width (< 0.25 * h4_atr)
    asia_narrow = _bars(12, base=2500.0, spread=0.1, start=datetime(2026, 5, 10, 1, 0, tzinfo=timezone.utc), hours=1)
    asia_narrow = [
        CandleDict(
            {
                "timestamp": datetime(2026, 5, 10, 1 + i // 3, (i % 3) * 15, tzinfo=timezone.utc).isoformat(),
                "open": 2500.0,
                "high": 2500.1,
                "low": 2499.9,
                "close": 2500.0,
            }
        )
        for i in range(12)
    ] + [
        CandleDict(
            {
                "timestamp": datetime(2026, 5, 10, 6 + i // 4, (i % 4) * 15, tzinfo=timezone.utc).isoformat(),
                "open": 2500.0,
                "high": 2500.1,
                "low": 2499.9,
                "close": 2500.0,
            }
        )
        for i in range(10)
    ]
    monkeypatch.setattr(abm, "get_historical_candles", AsyncMock(side_effect=[asia_narrow, h4_20, d1_55_down]))
    assert (await abm.evaluate(db_session, "XAUUSD", {}, as_of=now)).valid is False

    # Rollover sig bar + gap + sell + no breakout + degenerate tp
    asia_ok = [
        CandleDict(
            {
                "timestamp": datetime(2026, 5, 10, 1 + i // 3, (i % 3) * 15, tzinfo=timezone.utc).isoformat(),
                "open": 2500.0,
                "high": 2503.0,
                "low": 2497.0,
                "close": 2500.0,
            }
        )
        for i in range(12)
    ]
    m15_pre = [
        CandleDict(
            {
                "timestamp": datetime(2026, 5, 10, 6 + i // 4, (i % 4) * 15, tzinfo=timezone.utc).isoformat(),
                "open": 2500.0,
                "high": 2501.0,
                "low": 2499.0,
                "close": 2500.0,
            }
        )
        for i in range(7)
    ]
    roll_bars = (
        asia_ok
        + m15_pre
        + [
            CandleDict(
                {
                    "timestamp": datetime(2026, 5, 9, 22, 0, tzinfo=timezone.utc).isoformat(),
                    "open": 2500.0,
                    "high": 2501.0,
                    "low": 2499.0,
                    "close": 2500.0,
                }
            )
        ]
    )
    monkeypatch.setattr(abm, "get_historical_candles", AsyncMock(side_effect=[roll_bars, h4_20, d1_55_down]))
    assert (await abm.evaluate(db_session, "XAUUSD", {}, as_of=now)).valid is False

    gap_bars = (
        asia_ok
        + m15_pre
        + [
            CandleDict(
                {
                    "timestamp": datetime(2026, 5, 10, 7, 45, tzinfo=timezone.utc).isoformat(),
                    "open": 2510.0,
                    "high": 2511.0,
                    "low": 2509.0,
                    "close": 2510.0,
                }
            )
        ]
    )
    monkeypatch.setattr(abm, "get_historical_candles", AsyncMock(side_effect=[gap_bars, h4_20, d1_55_down]))
    assert (await abm.evaluate(db_session, "XAUUSD", {}, as_of=now)).valid is False

    sell_m15 = (
        asia_ok
        + m15_pre
        + [
            CandleDict(
                {
                    "timestamp": datetime(2026, 5, 10, 7, 45, tzinfo=timezone.utc).isoformat(),
                    "open": 2500.0,
                    "high": 2501.0,
                    "low": 2494.0,
                    "close": 2495.0,
                }
            )
        ]
    )
    monkeypatch.setattr(abm, "get_historical_candles", AsyncMock(side_effect=[sell_m15, h4_20, d1_55_down]))
    assert (await abm.evaluate(db_session, "XAUUSD", {}, as_of=now)).direction == "sell"
    neut_m15 = (
        asia_ok
        + m15_pre
        + [
            CandleDict(
                {
                    "timestamp": datetime(2026, 5, 10, 7, 45, tzinfo=timezone.utc).isoformat(),
                    "open": 2500.0,
                    "high": 2501.0,
                    "low": 2499.0,
                    "close": 2500.0,
                }
            )
        ]
    )
    monkeypatch.setattr(abm, "get_historical_candles", AsyncMock(side_effect=[neut_m15, h4_20, d1_55_down]))
    assert (await abm.evaluate(db_session, "XAUUSD", {}, as_of=now)).valid is False

    # Degenerate tp<=0 on XAGUSD
    asia_low_px = (
        [
            CandleDict(
                {
                    "timestamp": datetime(2026, 5, 10, 1 + i // 3, (i % 3) * 15, tzinfo=timezone.utc).isoformat(),
                    "open": 1.0,
                    "high": 2.0,
                    "low": 0.8,
                    "close": 1.0,
                }
            )
            for i in range(12)
        ]
        + [
            CandleDict(
                {
                    "timestamp": datetime(2026, 5, 10, 6 + i // 4, (i % 4) * 15, tzinfo=timezone.utc).isoformat(),
                    "open": 1.0,
                    "high": 1.2,
                    "low": 0.8,
                    "close": 1.0,
                }
            )
            for i in range(7)
        ]
        + [
            CandleDict(
                {
                    "timestamp": datetime(2026, 5, 10, 7, 45, tzinfo=timezone.utc).isoformat(),
                    "open": 1.0,
                    "high": 1.1,
                    "low": 0.5,
                    "close": 0.6,
                }
            )
        ]
    )
    h4_big = _bars(20, base=1.0, spread=0.5, start=datetime(2026, 5, 1, tzinfo=timezone.utc), hours=4)
    monkeypatch.setattr(abm, "get_historical_candles", AsyncMock(side_effect=[asia_low_px, h4_big, d1_55_down]))
    assert (await abm.evaluate(db_session, "XAGUSD", {}, as_of=now)).valid is False

    # 11. connors_rsi2_equity remaining lines
    connors_mod._load_equity_universe_symbols.cache_clear()
    monkeypatch.setattr(connors_mod, "get_repo_root", lambda: tmp_path / "missing_repo")
    assert connors_mod._load_equity_universe_symbols() == set()
    connors_mod._load_equity_universe_symbols.cache_clear()
    eq_cfg_dir = tmp_path / "good_repo" / "config" / "universes"
    eq_cfg_dir.mkdir(parents=True)
    (eq_cfg_dir / "us_equities_303.json").write_text("{corrupt", encoding="utf-8")
    monkeypatch.setattr(connors_mod, "get_repo_root", lambda: tmp_path / "good_repo")
    assert connors_mod._load_equity_universe_symbols() == set()
    connors_mod._load_equity_universe_symbols.cache_clear()
    (eq_cfg_dir / "us_equities_303.json").write_text(json.dumps({"symbols": ["", "AAPL"]}), encoding="utf-8")
    assert "AAPL" in connors_mod._load_equity_universe_symbols()
    connors_mod._load_equity_universe_symbols.cache_clear()

    assert EdgeStrategy.compute_rsi(np.array([1.0, 2.0]), period=2, method="wilder", min_bars=4) == 50.0
    with monkeypatch.context() as mp:
        mp.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
        assert (
            0.0
            < EdgeStrategy.compute_rsi(np.array([10.0, 11.0, 10.5, 11.5, 12.0]), period=2, method="wilder", min_bars=4)
            <= 100.0
        )
        assert (
            EdgeStrategy.compute_rsi(np.array([10.0, 10.0, 10.0, 10.0, 10.0]), period=2, method="wilder", min_bars=4)
            == 50.0
        )
    assert _bar_et_date(CandleDict({"timestamp": "bad-ts"})) is None

    c_dis = ConnorsRsi2EquityStrategy({"trading": {"edge_strategy": {"connors_rsi2_equity": {"enabled": False}}}})
    assert c_dis.is_enabled("AAPL.US") is False
    assert (
        ConnorsRsi2EquityStrategy(
            {"trading": {"edge_strategy": {"connors_rsi2_equity": {"enabled": True}}}}
        ).is_enabled("AAPL.US")
        is True
    )
    assert ConnorsRsi2EquityStrategy({"trading": {"decision_mode": "ai_only"}}).is_enabled("AAPL.US") is False

    cr = ConnorsRsi2EquityStrategy({})
    assert cr.is_enabled("AAPL.US") is True
    nyse_open = datetime(2026, 5, 11, 13, 35, tzinfo=timezone.utc)  # Monday 09:35 EDT
    weekend = datetime(2026, 5, 10, 13, 35, tzinfo=timezone.utc)
    assert (await cr.evaluate(db_session, "EURUSD", {}, as_of=nyse_open)).valid is False
    assert (
        await cr.evaluate(db_session, "AAPL.US", {"trading": {"quant_universe": ["MSFT.US"]}}, as_of=nyse_open)
    ).valid is False
    assert (await cr.evaluate(db_session, "AAPL.US", {}, as_of=weekend)).valid is False

    # Future eq bar branch (164->160) + short spx + down spx + stock <= sma150 + atr=0 + snap error + prev_close fallback + spread>20% + sl<=0
    fut_bar = CandleDict(
        {
            "timestamp": (nyse_open + timedelta(days=5)).isoformat(),
            "open": 100.0,
            "high": 101.0,
            "low": 99.0,
            "close": 100.0,
        }
    )
    d1_start = datetime(2025, 10, 1, 0, 0, tzinfo=timezone.utc)
    spx_down = _bars(55, base=5000.0, step=-1.0, spread=5.0, start=d1_start, hours=24)
    spx_up = _bars(55, base=5000.0, step=1.0, spread=5.0, start=d1_start, hours=24)
    eq_155_up = _bars(155, base=100.0, step=0.2, spread=0.5, start=d1_start, hours=24)
    monkeypatch.setattr(cr, "get_historical_candles", AsyncMock(side_effect=[eq_155_up + [fut_bar], _bars(10)]))
    assert (await cr.evaluate(db_session, "AAPL.US", {}, as_of=nyse_open)).valid is False
    monkeypatch.setattr(cr, "get_historical_candles", AsyncMock(side_effect=[eq_155_up, spx_down]))
    assert (await cr.evaluate(db_session, "AAPL.US", {}, as_of=nyse_open)).valid is False
    eq_zero_close = eq_155_up[:-1] + [
        CandleDict({"timestamp": eq_155_up[-1]["timestamp"], "open": 100.0, "high": 100.0, "low": 0.0, "close": 0.0})
    ]
    monkeypatch.setattr(cr, "get_historical_candles", AsyncMock(side_effect=[eq_zero_close, spx_up]))
    assert (await cr.evaluate(db_session, "AAPL.US", {}, as_of=nyse_open)).valid is False
    eq_below_sma = _bars(155, base=200.0, step=-0.5, spread=0.5, start=d1_start, hours=24)
    monkeypatch.setattr(cr, "get_historical_candles", AsyncMock(side_effect=[eq_below_sma, spx_up]))
    assert (await cr.evaluate(db_session, "AAPL.US", {}, as_of=nyse_open)).valid is False

    # Zero ATR -> 200
    eq_flat_top = [
        CandleDict(
            {
                "timestamp": (d1_start + timedelta(days=i)).isoformat(),
                "open": 100.0 + (i < 120) * (-10.0),
                "high": 100.0,
                "low": 100.0,
                "close": 100.0 if i >= 120 else 90.0,
            }
        )
        for i in range(155)
    ]
    cr_high_rsi = ConnorsRsi2EquityStrategy(
        {"trading": {"edge_strategy": {"connors_rsi2_equity": {"rsi_entry_max": 100.0, "assumed_spread_usd": 10.0}}}}
    )
    monkeypatch.setattr(cr_high_rsi, "get_historical_candles", AsyncMock(side_effect=[eq_flat_top, spx_up]))
    assert (await cr_high_rsi.evaluate(db_session, "AAPL.US", {}, as_of=nyse_open)).valid is False

    # MarketSnapshotService exception + prev_close fallback + spread>20% (line 262) + sl<=0 (line 267)
    monkeypatch.setattr(clock_mod, "is_simulated", lambda: False)
    monkeypatch.setattr(
        "monika.application.services.market_snapshot_service.MarketSnapshotService",
        SimpleNamespace(get_instance=lambda: (_ for _ in ()).throw(RuntimeError("snap err"))),
    )
    monkeypatch.setattr(cr_high_rsi, "get_historical_candles", AsyncMock(side_effect=[eq_155_up, spx_up]))
    assert (await cr_high_rsi.evaluate(db_session, "AAPL.US", {}, as_of=nyse_open)).valid is False  # spread > 20%

    cr_sl_zero = ConnorsRsi2EquityStrategy(
        {"trading": {"edge_strategy": {"connors_rsi2_equity": {"rsi_entry_max": 100.0, "atr_sl_mult": 100.0}}}}
    )
    eq_cheap = _bars(155, base=1.0, step=0.05, spread=0.5, start=d1_start, hours=24)
    monkeypatch.setattr(cr_sl_zero, "get_historical_candles", AsyncMock(side_effect=[eq_cheap, spx_up]))
    assert (await cr_sl_zero.evaluate(db_session, "AAPL.US", {}, as_of=nyse_open)).valid is False

    # 12. tri_convergent_alpha
    tca = TriConvergentAlphaStrategy({})
    import pandas as pd

    assert tca._compute_zoo_alpha_score(pd.DataFrame([{"close": 1.0}] * 10)) == (0.0, {})
    assert (await tca.evaluate(db_session, "ZZZBAD", {}, as_of=now)).valid is False
    monkeypatch.setattr(tca, "get_historical_candles", AsyncMock(return_value=_bars(20)))
    assert (await tca.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False

    # Weak alpha (< 0.35)
    monkeypatch.setattr(
        tca, "get_historical_candles", AsyncMock(return_value=_bars(70, base=1.10, step=0.0, spread=0.001, vol=100.0))
    )
    assert (await tca.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False

    # Strong buy alpha + TimesFM vetoes & passes & compute_optimal_levels reject/fallback
    tca_buy = _bars(65, base=1.10, step=0.001, spread=0.001, vol=100.0) + [
        CandleDict(
            {
                "timestamp": (now + timedelta(hours=i)).isoformat(),
                "open": 1.16 + i * 0.01,
                "high": 1.18 + i * 0.01,
                "low": 1.159 + i * 0.01,
                "close": 1.178 + i * 0.01,
                "volume": 5000.0,
            }
        )
        for i in range(5)
    ]
    monkeypatch.setattr(tca, "get_historical_candles", AsyncMock(return_value=tca_buy))
    monkeypatch.setattr(
        tca_mod,
        "get_timesfm_engine",
        lambda: (
            lambda _s: SimpleNamespace(
                get_latest_forecast=AsyncMock(
                    return_value={"is_fallback": False, "quantiles": {"q10": 1.0, "q50": 1.2, "q90": 1.21}}
                )
            )
        ),
    )
    assert (await tca.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False  # bearish veto

    tca_sell = _bars(65, base=1.20, step=-0.001, spread=0.001, vol=100.0) + [
        CandleDict(
            {
                "timestamp": (now + timedelta(hours=i)).isoformat(),
                "open": 1.12 - i * 0.01,
                "high": 1.121 - i * 0.01,
                "low": 1.10 - i * 0.01,
                "close": 1.102 - i * 0.01,
                "volume": 5000.0,
            }
        )
        for i in range(5)
    ]
    monkeypatch.setattr(tca, "get_historical_candles", AsyncMock(return_value=tca_sell))
    monkeypatch.setattr(
        tca_mod,
        "get_timesfm_engine",
        lambda: (
            lambda _s: SimpleNamespace(
                get_latest_forecast=AsyncMock(
                    return_value={"is_fallback": False, "quantiles": {"q10": 1.09, "q50": 1.10, "q90": 1.50}}
                )
            )
        ),
    )
    assert (await tca.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False  # bullish veto

    # Confirming skew + optimal levels rejection + fallback ATR levels (buy and sell)
    monkeypatch.setattr(tca_mod, "get_timesfm_engine", lambda: None)
    monkeypatch.setattr(
        tca_mod,
        "compute_optimal_levels",
        AsyncMock(return_value={"entry_allowed": False, "rejection_reason": "blocked"}),
    )
    assert (await tca.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False

    monkeypatch.setattr(
        tca_mod,
        "get_timesfm_engine",
        lambda: (
            lambda _s: SimpleNamespace(
                get_latest_forecast=AsyncMock(
                    return_value={"is_fallback": False, "quantiles": {"q10": 1.09, "q50": 1.10, "q90": 1.11}}
                )
            )
        ),
    )
    monkeypatch.setattr(
        tca_mod,
        "compute_optimal_levels",
        AsyncMock(return_value={"entry_allowed": True, "entry_price": 1.10, "stop_loss": None, "take_profit": None}),
    )
    assert (await tca.evaluate(db_session, "EURUSD", {}, as_of=now)).direction == "sell"

    monkeypatch.setattr(tca, "get_historical_candles", AsyncMock(return_value=tca_buy))
    assert (await tca.evaluate(db_session, "EURUSD", {}, as_of=now)).direction == "buy"

    # TimesFM fallback=True (174->195), non-empty optimal SL/TP/RR (233->252), and atr_approx=0 fallback (243)
    monkeypatch.setattr(
        tca_mod,
        "get_timesfm_engine",
        lambda: lambda _s: SimpleNamespace(get_latest_forecast=AsyncMock(return_value={"is_fallback": True})),
    )
    monkeypatch.setattr(
        tca_mod,
        "compute_optimal_levels",
        AsyncMock(
            return_value={
                "entry_allowed": True,
                "entry_price": 1.2,
                "stop_loss": 1.18,
                "take_profit": 1.24,
                "rr_ratio": 2.0,
            }
        ),
    )
    assert (await tca.evaluate(db_session, "EURUSD", {}, as_of=now)).direction == "buy"

    tca_low_t = TriConvergentAlphaStrategy(
        {"trading": {"edge_strategy": {"tri_convergent_alpha": {"min_alpha_threshold": 0.1}}}}
    )
    tca_flat_end = _bars(55, base=1.10, spread=0.001, vol=100.0) + [
        CandleDict({"open": 1.10, "high": 1.10, "low": 1.10, "close": 1.10, "volume": 100.0}) for _ in range(15)
    ]
    monkeypatch.setattr(tca_low_t, "get_historical_candles", AsyncMock(return_value=tca_flat_end))
    monkeypatch.setattr(
        tca_mod,
        "compute_optimal_levels",
        AsyncMock(return_value={"entry_allowed": True, "entry_price": 1.10, "stop_loss": None, "take_profit": None}),
    )
    assert (await tca_low_t.evaluate(db_session, "EURUSD", {}, as_of=now)).direction == "buy"

    # 13. xti_pairs_readiness remaining branches (55, 89, 102, 127-129, 132, 142-143, 157-159, 174-186)
    xpr_cfg1 = {"trading": {"edge_strategy": {"xti_pairs_readiness": {"enabled": True, "lookback_bars": 1}}}}
    xpr_cfg = {"trading": {"edge_strategy": {"xti_pairs_readiness": {"enabled": True}}}}
    xpr = XTIPairsReadiness(xpr_cfg1)
    brent_5 = _bars(5, base=85.0, step=0.0, start=datetime(2026, 4, 1, tzinfo=timezone.utc), hours=24)
    monkeypatch.setattr(xpr, "get_historical_candles", AsyncMock(side_effect=[brent_5, []]))
    assert (await xpr.evaluate(db_session, "XTIUSD", xpr_cfg1, as_of=now)).valid is False

    monkeypatch.setattr(xpr, "get_historical_candles", AsyncMock(side_effect=[brent_5, brent_5]))
    assert (await xpr.evaluate(db_session, "XTIUSD", xpr_cfg1, as_of=now)).valid is False

    xpr_std = XTIPairsReadiness(xpr_cfg)
    xti_zero = _bars(5, base=0.0, step=0.0, start=datetime(2026, 4, 1, tzinfo=timezone.utc), hours=24)
    monkeypatch.setattr(xpr_std, "get_historical_candles", AsyncMock(side_effect=[brent_5, xti_zero]))
    assert (await xpr_std.evaluate(db_session, "XTIUSD", xpr_cfg, as_of=now)).valid is False

    xti_const = _bars(5, base=80.0, step=0.0, start=datetime(2026, 4, 1, tzinfo=timezone.utc), hours=24)
    monkeypatch.setattr(xpr_std, "get_historical_candles", AsyncMock(side_effect=[brent_5, xti_const]))
    assert (await xpr_std.evaluate(db_session, "XTIUSD", xpr_cfg, as_of=now)).valid is False

    # Stationary spread >= 15 bars + normal Z within bounds (127) + adfuller TypeError fallback + TimesFM confirm/counter/error
    brent_20 = _bars(20, base=85.0, step=0.0, start=datetime(2026, 4, 1, tzinfo=timezone.utc), hours=24)
    xti_20 = [
        CandleDict(
            {
                "timestamp": (datetime(2026, 4, 1, tzinfo=timezone.utc) + timedelta(days=i)).isoformat(),
                "close": 80.0 + (0.2 if i % 2 == 0 else -0.2),
            }
        )
        for i in range(19)
    ] + [CandleDict({"timestamp": datetime(2026, 4, 20, tzinfo=timezone.utc).isoformat(), "close": 85.0})]
    xti_norm = xti_20[:-1] + [
        CandleDict({"timestamp": datetime(2026, 4, 20, tzinfo=timezone.utc).isoformat(), "close": 80.0})
    ]
    monkeypatch.setattr(xpr_std, "get_historical_candles", AsyncMock(side_effect=[brent_20, xti_norm]))
    assert (await xpr_std.evaluate(db_session, "XTIUSD", xpr_cfg, as_of=now)).valid is False
    monkeypatch.setattr(xpr_std, "get_historical_candles", AsyncMock(side_effect=[brent_20, xti_20]))
    monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
    import statsmodels.tsa.stattools as st_mod

    monkeypatch.setattr(
        st_mod,
        "adfuller",
        lambda *_a, **kw: (
            (_ for _ in ()).throw(TypeError("no result_object")) if "result_object" in kw else (0.0, 0.01)
        ),
    )
    monkeypatch.setattr(
        "monika.domain.ports.runtime_ports.get_timesfm_engine",
        lambda: (
            lambda _s: SimpleNamespace(
                get_latest_forecast=AsyncMock(return_value={"is_fallback": False, "quantile_skew": -0.25})
            )
        ),
    )
    assert (await xpr_std.evaluate(db_session, "XTIUSD", xpr_cfg, as_of=now)).direction == "sell"

    xti_20_buy = xti_20[:-1] + [
        CandleDict({"timestamp": datetime(2026, 4, 20, tzinfo=timezone.utc).isoformat(), "close": 75.0})
    ]
    monkeypatch.setattr(
        "monika.domain.ports.runtime_ports.get_timesfm_engine",
        lambda: (
            lambda _s: SimpleNamespace(
                get_latest_forecast=AsyncMock(return_value={"is_fallback": False, "quantile_skew": 0.25})
            )
        ),
    )
    monkeypatch.setattr(xpr_std, "get_historical_candles", AsyncMock(side_effect=[brent_20, xti_20_buy]))
    assert (await xpr_std.evaluate(db_session, "XTIUSD", xpr_cfg, as_of=now)).direction == "buy"

    monkeypatch.setattr(
        "monika.domain.ports.runtime_ports.get_timesfm_engine",
        lambda: (
            lambda _s: SimpleNamespace(
                get_latest_forecast=AsyncMock(return_value={"is_fallback": False, "quantile_skew": 0.0})
            )
        ),
    )
    monkeypatch.setattr(xpr_std, "get_historical_candles", AsyncMock(side_effect=[brent_20, xti_20_buy]))
    assert (await xpr_std.evaluate(db_session, "XTIUSD", xpr_cfg, as_of=now)).direction == "buy"

    # adfuller exception path MUST fail closed (safety invariant: no counter-trend without stationarity proof)
    monkeypatch.setattr(st_mod, "adfuller", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("adf fail")))
    monkeypatch.setattr(xpr_std, "get_historical_candles", AsyncMock(side_effect=[brent_20, xti_20]))
    adf_err_sig = await xpr_std.evaluate(db_session, "XTIUSD", xpr_cfg, as_of=now)
    assert adf_err_sig.valid is False and adf_err_sig.direction is None

    # TimesFM counter-skew caution on sell (with stationary ADF)
    monkeypatch.setattr(st_mod, "adfuller", lambda *_a, **_k: (0.0, 0.01))
    monkeypatch.setattr(
        "monika.domain.ports.runtime_ports.get_timesfm_engine",
        lambda: (
            lambda _s: SimpleNamespace(
                get_latest_forecast=AsyncMock(return_value={"is_fallback": False, "quantile_skew": 0.45})
            )
        ),
    )
    monkeypatch.setattr(xpr_std, "get_historical_candles", AsyncMock(side_effect=[brent_20, xti_20]))
    assert (await xpr_std.evaluate(db_session, "XTIUSD", xpr_cfg, as_of=now)).direction == "sell"

    monkeypatch.setattr(
        "monika.domain.ports.runtime_ports.get_timesfm_engine", lambda: (_ for _ in ()).throw(RuntimeError("tfm"))
    )
    monkeypatch.setattr(xpr_std, "get_historical_candles", AsyncMock(side_effect=[brent_20, xti_20]))
    assert (await xpr_std.evaluate(db_session, "XTIUSD", xpr_cfg, as_of=now)).direction == "sell"
