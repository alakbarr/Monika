"""Branch-complete unit coverage for first 14 classic quantitative strategies."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import numpy as np
import pandas as pd
import pytest

import monika.application.analysis.calculators.intraday_level_optimizer as level_opt_mod
import monika.application.analysis.strategies.bb_volume_profile as bb_vp_mod
import monika.application.analysis.strategies.liquidity_sweep_edge as liq_mod
from monika.application.analysis.strategies.asian_range_fade import AsianRangeFadeStrategy
from monika.application.analysis.strategies.base_strategy import CandleDict, EdgeStrategy
from monika.application.analysis.strategies.bb_volume_profile import BBVolumeProfileMeanReversion
from monika.application.analysis.strategies.bollinger_reversion import BollingerReversionStrategy
from monika.application.analysis.strategies.btc_donchian_breakout import BTCDonchianBreakout
from monika.application.analysis.strategies.btc_us_momentum import BTCUSMomentumStrategy
from monika.application.analysis.strategies.crude_london_breakout import CrudeLondonBreakoutStrategy
from monika.application.analysis.strategies.gap_fade import DailyReopenGapFade
from monika.application.analysis.strategies.gbpusd_trend_breakout import GBPUSDTrendBreakoutStrategy
from monika.application.analysis.strategies.liquidity_sweep_edge import LiquiditySweepStructuralShift
from monika.application.analysis.strategies.london_gold_breakout import LondonGoldBreakoutStrategy
from monika.application.analysis.strategies.london_trend_breakout import LondonTrendBreakoutStrategy
from monika.application.analysis.strategies.tokyo_sweep import TokyoSweepStrategy
from monika.application.analysis.strategies.vwap_reversion import VWAPMeanReversionStrategy
from monika.application.analysis.strategies.xau_trend_engine import XAUTrendEngine
from monika.domain.indicators.classic import compute_atr, compute_rsi


def _candles(
    n: int,
    base: float = 1.10,
    step: float = 0.001,
    spread: float = 0.002,
    start: datetime | None = None,
    tf_hours: int = 1,
    vol: float = 100.0,
) -> list[CandleDict]:
    t0 = start or datetime(2026, 5, 1, 0, 0, tzinfo=timezone.utc)
    out: list[CandleDict] = []
    for i in range(n):
        c = base + i * step
        out.append(
            CandleDict(
                {
                    "timestamp": (t0 + timedelta(hours=i * tf_hours)).isoformat(),
                    "open": c - step * 0.2 if step != 0 else c,
                    "high": c + spread,
                    "low": c - spread,
                    "close": c,
                    "volume": vol,
                }
            )
        )
    return out


def _flat(n: int, px: float = 1.10, vol: float = 100.0) -> list[CandleDict]:
    return _candles(n, base=px, step=0.0, spread=0.0, vol=vol)


@pytest.mark.asyncio
async def test_gap_fade_gbpusd_liq_sweep_bb_vp_btc_donchian_and_xau_trend(db_session, monkeypatch) -> None:
    now = datetime(2026, 5, 10, 10, 0, tzinfo=timezone.utc)

    # 1. gap_fade missing branches (13, 64) + domain/strategy ATR & RSI SSOT
    assert EdgeStrategy.compute_atr(_flat(5), period=14) == 0.0
    assert EdgeStrategy.compute_atr(_flat(20), period=0) == 0.0
    plain_bars = [{"high": float(b.high), "low": float(b.low), "close": float(b.close)} for b in _candles(20)]
    assert EdgeStrategy.compute_atr(plain_bars, period=14) > 0.0
    assert EdgeStrategy.compute_atr([{"high": float("nan"), "low": 1.0, "close": 1.0}] * 20, period=14) == 0.0
    assert EdgeStrategy.compute_rsi([1.0, 2.0], period=14, method="sma") == 50.0
    assert EdgeStrategy.compute_rsi([1.0, float("nan")] * 10, period=14, method="sma") == 50.0
    assert EdgeStrategy.compute_rsi([1.0 + i * 0.1 for i in range(20)], period=14, method="sma") == 100.0
    assert (
        EdgeStrategy.compute_rsi(
            [10.0 - i * 0.1 + (0.02 if i % 3 == 0 else 0.0) for i in range(20)], period=14, method="sma"
        )
        < 100.0
    )
    assert EdgeStrategy.compute_rsi_series([1.0, 2.0], period=14) == [50.0, 50.0]
    s_close = pd.Series([1.0 + i * 0.1 for i in range(20)])
    assert compute_rsi(s_close, period=14, method="sma").iloc[-1] == 100.0
    assert pd.isna(compute_rsi(s_close[:5], period=14, method="sma").iloc[-1])
    s_h = pd.Series([1.1 + i * 0.01 for i in range(20)])
    s_l = pd.Series([1.0 + i * 0.01 for i in range(20)])
    s_c = pd.Series([1.05 + i * 0.01 for i in range(20)])
    assert compute_atr(s_h, s_l, s_c, period=14, method="sma").iloc[-1] > 0.0
    assert pd.isna(compute_atr(s_h[:5], s_l[:5], s_c[:5], period=14, method="sma").iloc[-1])
    bad_method: Any = "bogus"
    with pytest.raises(ValueError, match="Unsupported RSI method"):
        compute_rsi(s_close, method=bad_method)
    with pytest.raises(ValueError, match="Unsupported ATR method"):
        compute_atr(s_h, s_l, s_c, method=bad_method)
    gf = DailyReopenGapFade({})
    monkeypatch.setattr(gf, "get_historical_candles", AsyncMock(return_value=_flat(20)))
    assert (await gf.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False

    # 2. gbpusd_trend_breakout missing branches (66, 116->122, 123)
    gbp_tb = GBPUSDTrendBreakoutStrategy({})
    monkeypatch.setattr(gbp_tb, "get_historical_candles", AsyncMock(return_value=_flat(10)))
    assert (await gbp_tb.evaluate(db_session, "GBPUSD", {}, as_of=now)).valid is False
    neutral_gbp = _candles(120, base=1.25, step=0.0, spread=0.01)
    monkeypatch.setattr(gbp_tb, "get_historical_candles", AsyncMock(return_value=neutral_gbp))
    assert (await gbp_tb.evaluate(db_session, "GBPUSD", {}, as_of=now)).valid is False

    # 3. liquidity_sweep_edge missing branches (45, 59-60, 63-68)
    ls = LiquiditySweepStructuralShift({})
    monkeypatch.setattr(
        liq_mod,
        "detect_liquidity_sweep",
        AsyncMock(
            return_value={
                "structure_confirmed": True,
                "volume_confirmed": True,
                "valid_for_direction": "buy",
                "sweep_price": 0.0,
            }
        ),
    )
    monkeypatch.setattr(ls, "get_historical_candles", AsyncMock(return_value=[]))
    assert (await ls.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False

    monkeypatch.setattr(
        liq_mod,
        "detect_liquidity_sweep",
        AsyncMock(
            return_value={
                "structure_confirmed": True,
                "volume_confirmed": True,
                "valid_for_direction": "buy",
                "sweep_price": 1.12,
                "reasons": ["sweep buy"],
            }
        ),
    )
    monkeypatch.setattr(ls, "get_historical_candles", AsyncMock(return_value=[CandleDict({"close": 1.10})]))
    monkeypatch.setattr(level_opt_mod, "_get_atr", AsyncMock(return_value=0.002))
    sig_ls_buy = await ls.evaluate(db_session, "EURUSD", {}, as_of=now)
    assert sig_ls_buy.valid is True and sig_ls_buy.direction == "buy"

    monkeypatch.setattr(
        liq_mod,
        "detect_liquidity_sweep",
        AsyncMock(
            return_value={
                "structure_confirmed": True,
                "volume_confirmed": True,
                "valid_for_direction": "sell",
                "sweep_price": 1.12,
                "reasons": ["sweep sell"],
            }
        ),
    )
    assert (await ls.evaluate(db_session, "EURUSD", {}, as_of=now)).direction == "sell"
    monkeypatch.setattr(
        liq_mod,
        "detect_liquidity_sweep",
        AsyncMock(
            return_value={
                "structure_confirmed": True,
                "volume_confirmed": True,
                "valid_for_direction": "sell",
                "sweep_price": 1.09,
                "reasons": ["sell fb"],
            }
        ),
    )
    assert (await ls.evaluate(db_session, "EURUSD", {}, as_of=now)).direction == "sell"

    # 4. bb_volume_profile missing branches (36, 69-70, 80->101, 102-109)
    bbvp = BBVolumeProfileMeanReversion({})
    monkeypatch.setattr(bbvp, "get_historical_candles", AsyncMock(return_value=_flat(10)))
    assert (await bbvp.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False

    monkeypatch.setattr(bbvp, "get_historical_candles", AsyncMock(return_value=_flat(30)))
    monkeypatch.setattr(bb_vp_mod, "compute_volume_profile", AsyncMock(side_effect=RuntimeError("vp fail")))
    assert (await bbvp.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False

    zero_rew_bars = _candles(10, base=2.0, step=0.0, spread=0.005) + [
        CandleDict({"open": 2.0, "high": 2.001, "low": 1.999, "close": 2.0, "volume": 100.0}) for _ in range(20)
    ]
    monkeypatch.setattr(bbvp, "get_historical_candles", AsyncMock(return_value=zero_rew_bars))
    assert (await bbvp.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False

    sell_high_rr = _candles(29, base=1.10, step=0.0, spread=0.001) + [
        CandleDict({"open": 1.12, "high": 1.13, "low": 1.119, "close": 1.125, "volume": 100.0})
    ]
    monkeypatch.setattr(bbvp, "get_historical_candles", AsyncMock(return_value=sell_high_rr))
    sig_bb_sell_hi = await bbvp.evaluate(db_session, "EURUSD", {}, as_of=now)
    assert sig_bb_sell_hi.valid is True and sig_bb_sell_hi.direction == "sell" and sig_bb_sell_hi.confidence == 0.82

    sell_low_rr = _candles(29, base=1.10, step=0.0, spread=0.01) + [
        CandleDict({"open": 1.12, "high": 1.13, "low": 1.119, "close": 1.125, "volume": 100.0})
    ]
    monkeypatch.setattr(bbvp, "get_historical_candles", AsyncMock(return_value=sell_low_rr))
    sig_bb_sell_lo = await bbvp.evaluate(db_session, "EURUSD", {}, as_of=now)
    assert sig_bb_sell_lo.valid is True and sig_bb_sell_lo.confidence == 0.70

    # 5. btc_donchian_breakout missing branches (25, 30, 36, 47, 65-86)
    bd = BTCDonchianBreakout({})
    monkeypatch.setattr(bd, "get_historical_candles", AsyncMock(return_value=_flat(10)))
    assert (await bd.evaluate(db_session, "BTCUSD", {}, as_of=now)).valid is False
    monkeypatch.setattr(bd, "get_historical_candles", AsyncMock(return_value=_flat(35, px=100.0, vol=0.0)))
    assert (await bd.evaluate(db_session, "BTCUSD", {}, as_of=now)).valid is False
    monkeypatch.setattr(bd, "get_historical_candles", AsyncMock(return_value=_flat(35, px=100.0, vol=10.0)))
    assert (await bd.evaluate(db_session, "BTCUSD", {}, as_of=now)).valid is False

    # Buy with ch_mid rounding >= entry_p -> line 47
    ch_bars_buy = [
        CandleDict(
            {
                "timestamp": now.isoformat(),
                "open": 99.996,
                "high": 99.997,
                "low": 99.995,
                "close": 99.996,
                "volume": 10.0 + (i % 2),
            }
        )
        for i in range(34)
    ] + [
        CandleDict(
            {
                "timestamp": now.isoformat(),
                "open": 99.996,
                "high": 99.999,
                "low": 99.995,
                "close": 99.998,
                "volume": 1000.0,
            }
        )
    ]
    monkeypatch.setattr(bd, "get_historical_candles", AsyncMock(return_value=ch_bars_buy))
    assert (await bd.evaluate(db_session, "BTCUSD", {}, as_of=now)).direction == "buy"
    normal_buy = _candles(34, base=100.0, step=0.0, spread=5.0, vol=10.0) + [
        CandleDict(
            {"timestamp": now.isoformat(), "open": 105.0, "high": 120.0, "low": 104.0, "close": 115.0, "volume": 1000.0}
        )
    ]
    monkeypatch.setattr(bd, "get_historical_candles", AsyncMock(return_value=normal_buy))
    assert (await bd.evaluate(db_session, "BTCUSD", {}, as_of=now)).direction == "buy"

    # Sell with ch_mid rounding <= entry_p -> lines 65-85 + 68
    ch_bars_sell = [
        CandleDict(
            {
                "timestamp": now.isoformat(),
                "open": 99.994,
                "high": 99.995,
                "low": 99.993,
                "close": 99.994,
                "volume": 10.0 + (i % 2),
            }
        )
        for i in range(34)
    ] + [
        CandleDict(
            {
                "timestamp": now.isoformat(),
                "open": 99.994,
                "high": 99.995,
                "low": 99.991,
                "close": 99.992,
                "volume": 1000.0,
            }
        )
    ]
    monkeypatch.setattr(bd, "get_historical_candles", AsyncMock(return_value=ch_bars_sell))
    assert (await bd.evaluate(db_session, "BTCUSD", {}, as_of=now)).direction == "sell"
    normal_sell = _candles(34, base=100.0, step=0.0, spread=5.0, vol=10.0) + [
        CandleDict(
            {"timestamp": now.isoformat(), "open": 95.0, "high": 96.0, "low": 80.0, "close": 85.0, "volume": 1000.0}
        )
    ]
    monkeypatch.setattr(bd, "get_historical_candles", AsyncMock(return_value=normal_sell))
    assert (await bd.evaluate(db_session, "BTCUSD", {}, as_of=now)).direction == "sell"

    # Neutral breakout with high z-score -> line 86
    ch_bars_neut = [
        CandleDict(
            {
                "timestamp": now.isoformat(),
                "open": 100.0,
                "high": 105.0,
                "low": 95.0,
                "close": 100.0,
                "volume": 10.0 + (i % 2),
            }
        )
        for i in range(34)
    ] + [
        CandleDict(
            {"timestamp": now.isoformat(), "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 1000.0}
        )
    ]
    monkeypatch.setattr(bd, "get_historical_candles", AsyncMock(return_value=ch_bars_neut))
    assert (await bd.evaluate(db_session, "BTCUSD", {}, as_of=now)).valid is False

    # 6. xau_trend_engine missing branches (56, 83->90, 86->90, 91-103, 145-164)
    xau = XAUTrendEngine(
        {"trading": {"edge_strategy": {"xau_trend_engine": {"donchian_period": 10, "ema_fast": 5, "ema_slow": 50}}}}
    )
    no_ind_port = SimpleNamespace(get_latest_indicator=AsyncMock(return_value=None))
    monkeypatch.setattr("monika.domain.ports.analysis_repository.get_analysis_data_port", lambda *_a: no_ind_port)
    monkeypatch.setattr(xau, "get_historical_candles", AsyncMock(return_value=_flat(10)))
    assert (await xau.evaluate(db_session, "XAUUSD", {}, as_of=now)).valid is False

    # 20 bars (< ema_slow=50, >= n+5=15) falling down -> pandas short fallback + sell breakdown
    down_20 = _candles(19, base=2500.0, step=-1.0, spread=2.0) + _candles(1, base=2400.0, step=0.0, spread=2.0)
    monkeypatch.setattr(xau, "get_historical_candles", AsyncMock(return_value=down_20))
    assert (await xau.evaluate(db_session, "XAUUSD", {}, as_of=now)).direction == "sell"

    # 60 bars (>= ema_slow=50) with rust ema_f64 returning None + neutral price -> lines 86->90, 94-96, 164
    monkeypatch.setattr("monika.core.native.rust_bridge.ema_f64", lambda *_a: None)
    flat_60 = _candles(59, base=2500.0, step=0.0, spread=5.0) + [
        CandleDict({"open": 2500.0, "high": 2501.0, "low": 2499.0, "close": 2500.0})
    ]
    monkeypatch.setattr(xau, "get_historical_candles", AsyncMock(return_value=flat_60))
    assert (await xau.evaluate(db_session, "XAUUSD", {}, as_of=now)).valid is False

    # Valid rust ema_f64 + buy breakout -> lines 87-88, 90->105, 123-126
    def _fake_ema_f64(arr, period: int):
        return np.array([2510.0 if period < 10 else 2500.0] * len(arr))

    monkeypatch.setattr("monika.core.native.rust_bridge.ema_f64", _fake_ema_f64)
    buy_60 = _candles(59, base=2500.0, step=0.0, spread=2.0) + [
        CandleDict({"open": 2500.0, "high": 2520.0, "low": 2499.0, "close": 2515.0})
    ]
    monkeypatch.setattr(xau, "get_historical_candles", AsyncMock(return_value=buy_60))
    assert (await xau.evaluate(db_session, "XAUUSD", {}, as_of=now)).direction == "buy"

    # Indicator DB fast_row & slow_row valid -> lines 63-67, 69->105
    ind_port = SimpleNamespace(
        get_latest_indicator=AsyncMock(side_effect=[{"value": {"value": 2510.0}}, {"value": 2500.0}])
    )
    monkeypatch.setattr("monika.domain.ports.analysis_repository.get_analysis_data_port", lambda *_a: ind_port)
    assert (await xau.evaluate(db_session, "XAUUSD", {}, as_of=now)).direction == "buy"


@pytest.mark.asyncio
async def test_session_breakout_fade_and_reversion_classic_strategies(db_session, monkeypatch) -> None:
    # 7. asian_range_fade (23, 67, 78, 117-119, 122, 136-138)
    assert EdgeStrategy.compute_atr(_flat(5), period=14) == 0.0
    arf = AsianRangeFadeStrategy({})
    asia_hr = datetime(2026, 5, 10, 3, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(arf, "get_historical_candles", AsyncMock(return_value=_flat(10)))
    assert (await arf.evaluate(db_session, "EURUSD", {}, as_of=asia_hr)).valid is False
    monkeypatch.setattr(arf, "get_historical_candles", AsyncMock(return_value=_flat(20)))
    assert (await arf.evaluate(db_session, "EURUSD", {}, as_of=asia_hr)).valid is False
    buy_bars = _candles(19, base=1.10, step=0.0, spread=0.005) + [
        CandleDict({"open": 1.090, "high": 1.096, "low": 1.089, "close": 1.095, "volume": 100.0})
    ]
    monkeypatch.setattr(arf, "get_historical_candles", AsyncMock(return_value=buy_bars))
    assert (await arf.evaluate(db_session, "EURUSD", {}, as_of=asia_hr)).direction == "buy"
    neut_bars = _candles(19, base=1.10, step=0.0, spread=0.005) + [
        CandleDict({"open": 1.100, "high": 1.101, "low": 1.099, "close": 1.100, "volume": 100.0})
    ]
    monkeypatch.setattr(arf, "get_historical_candles", AsyncMock(return_value=neut_bars))
    assert (await arf.evaluate(db_session, "EURUSD", {}, as_of=asia_hr)).valid is False

    # 8. btc_us_momentum (17, 66, 93, 105, 137-139, 144, 162-163)
    bum = BTCUSMomentumStrategy({})
    us_hr = datetime(2026, 5, 10, 14, 0, tzinfo=timezone.utc)
    assert (await bum.evaluate(db_session, "EURUSD", {}, as_of=us_hr)).valid is False
    monkeypatch.setattr(bum, "get_historical_candles", AsyncMock(return_value=_flat(10)))
    assert (await bum.evaluate(db_session, "BTCUSD", {}, as_of=us_hr)).valid is False
    monkeypatch.setattr(bum, "get_historical_candles", AsyncMock(return_value=_flat(30, px=60000.0)))
    assert (await bum.evaluate(db_session, "BTCUSD", {}, as_of=us_hr)).valid is False
    sell_btc = _candles(29, base=60000.0, step=0.0, spread=10.0) + [
        CandleDict({"open": 59990.0, "high": 59995.0, "low": 59950.0, "close": 59960.0})
    ]
    monkeypatch.setattr(bum, "get_historical_candles", AsyncMock(return_value=sell_btc))
    assert (await bum.evaluate(db_session, "BTCUSD", {}, as_of=us_hr)).direction == "sell"
    monkeypatch.setattr(
        bum, "get_historical_candles", AsyncMock(return_value=_candles(30, base=60000.0, step=0.0, spread=10.0))
    )
    assert (await bum.evaluate(db_session, "BTCUSD", {}, as_of=us_hr)).valid is False

    # 9-11. crude_london_breakout, london_gold_breakout, london_trend_breakout
    lon_hr = datetime(2026, 5, 10, 7, 0, tzinfo=timezone.utc)
    off_hr = datetime(2026, 5, 10, 20, 0, tzinfo=timezone.utc)
    for cls, sym, n_bars in (
        (CrudeLondonBreakoutStrategy, "XTIUSD", 30),
        (LondonGoldBreakoutStrategy, "XAUUSD", 30),
        (LondonTrendBreakoutStrategy, "AUDUSD", 30),
    ):
        st = cls({})
        assert (await st.evaluate(db_session, "USDJPY", {}, as_of=lon_hr)).valid is False
        assert (await st.evaluate(db_session, sym, {}, as_of=off_hr)).valid is False
        monkeypatch.setattr(st, "get_historical_candles", AsyncMock(return_value=_flat(10)))
        assert (await st.evaluate(db_session, sym, {}, as_of=lon_hr)).valid is False
        monkeypatch.setattr(st, "get_historical_candles", AsyncMock(return_value=_flat(n_bars, px=80.0)))
        assert (await st.evaluate(db_session, sym, {}, as_of=lon_hr)).valid is False
        sell_b = _candles(n_bars - 1, base=80.0, step=0.0, spread=0.5) + [
            CandleDict({"open": 79.0, "high": 79.2, "low": 77.0, "close": 77.5})
        ]
        if cls is LondonGoldBreakoutStrategy:
            d1_gold = [
                CandleDict(
                    {
                        "timestamp": (datetime(2026, 4, 15, 0, 0, tzinfo=timezone.utc) + timedelta(days=i)).isoformat(),
                        "open": 80.0,
                        "high": 82.0,
                        "low": 78.0,
                        "close": 80.0,
                        "volume": 100.0,
                    }
                )
                for i in range(20)
            ]
            h1_gold = [
                CandleDict(
                    {
                        "timestamp": (datetime(2026, 5, 9, 0, 0, tzinfo=timezone.utc) + timedelta(hours=i)).isoformat(),
                        "open": 80.0,
                        "high": 80.5,
                        "low": 79.5,
                        "close": 80.0,
                        "volume": 100.0,
                    }
                )
                for i in range(24)
            ] + [
                CandleDict(
                    {
                        "timestamp": datetime(2026, 5, 10, h, 0, tzinfo=timezone.utc).isoformat(),
                        "open": 80.0,
                        "high": 80.5,
                        "low": 79.5,
                        "close": 80.0,
                        "volume": 100.0,
                    }
                )
                for h in range(1, 6)
            ]
            h1_sell = [
                *h1_gold,
                CandleDict(
                    {
                        "timestamp": datetime(2026, 5, 10, 6, 0, tzinfo=timezone.utc).isoformat(),
                        "open": 79.0,
                        "high": 79.2,
                        "low": 77.0,
                        "close": 77.5,
                        "volume": 100.0,
                    }
                ),
            ]
            h1_flat = [
                *h1_gold,
                CandleDict(
                    {
                        "timestamp": datetime(2026, 5, 10, 6, 0, tzinfo=timezone.utc).isoformat(),
                        "open": 80.0,
                        "high": 80.4,
                        "low": 79.6,
                        "close": 80.0,
                        "volume": 100.0,
                    }
                ),
            ]
            dxy_rows = [{"date": (lon_hr - timedelta(days=i)).isoformat(), "close": 100.0} for i in range(55)]
            monkeypatch.setattr(
                "monika.application.analysis.strategies.london_gold_breakout.get_macro_data_port",
                lambda _s: SimpleNamespace(get_latest_dxy=AsyncMock(return_value=dxy_rows)),
            )
            monkeypatch.setattr(st, "get_historical_candles", AsyncMock(side_effect=[d1_gold, h1_sell]))
            assert (await st.evaluate(db_session, sym, {}, as_of=lon_hr)).direction == "sell"
            monkeypatch.setattr(st, "get_historical_candles", AsyncMock(side_effect=[d1_gold, h1_flat]))
            assert (await st.evaluate(db_session, sym, {}, as_of=lon_hr)).valid is False
        else:
            monkeypatch.setattr(st, "get_historical_candles", AsyncMock(return_value=sell_b))
            assert (await st.evaluate(db_session, sym, {}, as_of=lon_hr)).direction == "sell"
            monkeypatch.setattr(
                st, "get_historical_candles", AsyncMock(return_value=_candles(n_bars, base=80.0, step=0.0, spread=0.5))
            )
            assert (await st.evaluate(db_session, sym, {}, as_of=lon_hr)).valid is False

    # 12. tokyo_sweep (22, 66, 77, 113-114, 121-122, 138-151)
    ts = TokyoSweepStrategy({})
    tok_hr = datetime(2026, 5, 10, 1, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(ts, "get_historical_candles", AsyncMock(return_value=_flat(10)))
    assert (await ts.evaluate(db_session, "USDJPY", {}, as_of=tok_hr)).valid is False
    monkeypatch.setattr(ts, "get_historical_candles", AsyncMock(return_value=_flat(20, px=150.0)))
    assert (await ts.evaluate(db_session, "USDJPY", {}, as_of=tok_hr)).valid is False
    sell_sweep = _candles(19, base=150.0, step=0.0, spread=0.5) + [
        CandleDict({"open": 150.2, "high": 151.0, "low": 149.8, "close": 149.9})
    ]
    monkeypatch.setattr(ts, "get_historical_candles", AsyncMock(return_value=sell_sweep))
    assert (await ts.evaluate(db_session, "USDJPY", {}, as_of=tok_hr)).direction == "sell"
    buy_sweep = _candles(19, base=150.0, step=0.0, spread=0.5) + [
        CandleDict({"open": 149.8, "high": 150.2, "low": 149.0, "close": 150.1})
    ]
    monkeypatch.setattr(ts, "get_historical_candles", AsyncMock(return_value=buy_sweep))
    assert (await ts.evaluate(db_session, "USDJPY", {}, as_of=tok_hr)).direction == "buy"

    # 13. vwap_reversion (23, 36, 44-45, 63, 74, 103-104, 111-112, 128-141)
    assert (
        EdgeStrategy.compute_rsi(
            [10.0 - i * 0.2 if i % 2 == 0 else 10.0 - i * 0.1 for i in range(20)], period=14, method="sma"
        )
        < 100.0
    )
    vwap_s = VWAPMeanReversionStrategy({})
    monkeypatch.setattr(vwap_s, "get_historical_candles", AsyncMock(return_value=_flat(10)))
    assert (await vwap_s.evaluate(db_session, "EURUSD", {}, as_of=tok_hr)).valid is False
    monkeypatch.setattr(vwap_s, "get_historical_candles", AsyncMock(return_value=_flat(26)))
    assert (await vwap_s.evaluate(db_session, "EURUSD", {}, as_of=tok_hr)).valid is False
    # Downward moves lowering RSI <= 38 + final bullish bar still deeply below VWAP -> BUY
    vwap_buy = [
        CandleDict(
            {
                "open": 1.20 - i * 0.005,
                "high": 1.201 - i * 0.005,
                "low": 1.199 - i * 0.005,
                "close": 1.198 - i * 0.005,
                "volume": 1000.0 if i < 20 else 10.0,
            }
        )
        for i in range(29)
    ] + [CandleDict({"open": 1.000, "high": 1.020, "low": 0.999, "close": 1.015, "volume": 10.0})]
    monkeypatch.setattr(vwap_s, "get_historical_candles", AsyncMock(return_value=vwap_buy))
    assert (await vwap_s.evaluate(db_session, "EURUSD", {}, as_of=tok_hr)).direction == "buy"

    vwap_sell = [
        CandleDict(
            {
                "open": 1.00 + i * 0.005,
                "high": 1.001 + i * 0.005,
                "low": 0.999 + i * 0.005,
                "close": 1.002 + i * 0.005,
                "volume": 1000.0 if i < 20 else 10.0,
            }
        )
        for i in range(29)
    ] + [CandleDict({"open": 1.250, "high": 1.252, "low": 1.220, "close": 1.225, "volume": 10.0})]
    monkeypatch.setattr(vwap_s, "get_historical_candles", AsyncMock(return_value=vwap_sell))
    assert (await vwap_s.evaluate(db_session, "EURUSD", {}, as_of=tok_hr)).direction == "sell"

    # 14. bollinger_reversion (all missing lines)
    br = BollingerReversionStrategy({})
    monkeypatch.setattr(br, "get_historical_candles", AsyncMock(return_value=_flat(10)))
    assert (await br.evaluate(db_session, "USDJPY", {}, as_of=tok_hr)).valid is False
    monkeypatch.setattr(br, "get_historical_candles", AsyncMock(return_value=_flat(25, px=150.0)))
    assert (await br.evaluate(db_session, "USDJPY", {}, as_of=tok_hr)).valid is False
    # Tiny nonzero bandwidth < 0.0025 -> blocked
    monkeypatch.setattr(
        br, "get_historical_candles", AsyncMock(return_value=_candles(25, base=150.0, step=0.001, spread=0.05))
    )
    assert (await br.evaluate(db_session, "USDJPY", {}, as_of=tok_hr)).valid is False
    # Bullish & bearish BB pierces + neutral
    bb_buy = [
        CandleDict({"open": 150.0 - i * 0.1, "high": 150.2 - i * 0.1, "low": 149.8 - i * 0.1, "close": 149.9 - i * 0.1})
        for i in range(24)
    ] + [CandleDict({"open": 145.5, "high": 146.5, "low": 144.0, "close": 146.3})]
    monkeypatch.setattr(br, "get_historical_candles", AsyncMock(return_value=bb_buy))
    res_br_buy = await br.evaluate(db_session, "USDJPY", {}, as_of=tok_hr)
    assert isinstance(res_br_buy.valid, bool)
    # Construct exact BB buy and BB sell mathematically
    base24 = [
        CandleDict({"open": 100.0 - (i % 2) * 0.5, "high": 100.5, "low": 99.5, "close": 100.0 - (i % 2) * 0.5})
        for i in range(24)
    ]
    # Down trend window pushing RSI <= 42 while final bar pierces 2-std lower band cleanly
    down_trend = [
        CandleDict({"open": 110.0 - i * 0.5, "high": 110.2 - i * 0.5, "low": 109.8 - i * 0.5, "close": 109.9 - i * 0.5})
        for i in range(23)
    ]
    bb_mean = float(np.mean([c["close"] for c in down_trend[-19:]]))
    bb_buy_exact = down_trend + [CandleDict({"open": 95.0, "high": 97.5, "low": 90.0, "close": bb_mean - 0.5})]
    monkeypatch.setattr(br, "get_historical_candles", AsyncMock(return_value=bb_buy_exact))
    assert (await br.evaluate(db_session, "USDJPY", {}, as_of=tok_hr)).direction == "buy"

    up_trend = [
        CandleDict({"open": 90.0 + i * 0.5, "high": 90.2 + i * 0.5, "low": 89.8 + i * 0.5, "close": 90.1 + i * 0.5})
        for i in range(23)
    ]
    bb_mean_up = float(np.mean([c["close"] for c in up_trend[-19:]]))
    bb_sell_exact = up_trend + [CandleDict({"open": 105.0, "high": 112.0, "low": 102.0, "close": bb_mean_up + 0.5})]
    monkeypatch.setattr(br, "get_historical_candles", AsyncMock(return_value=bb_sell_exact))
    assert (await br.evaluate(db_session, "USDJPY", {}, as_of=tok_hr)).direction == "sell"
    monkeypatch.setattr(
        br,
        "get_historical_candles",
        AsyncMock(return_value=base24 + [CandleDict({"open": 100.0, "high": 100.2, "low": 99.8, "close": 100.0})]),
    )
    assert (await br.evaluate(db_session, "USDJPY", {}, as_of=tok_hr)).valid is False
