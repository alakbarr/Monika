"""Branch-complete coverage for synthesized strategies part 1 (8 alpha modules)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.analysis.strategies.base_strategy import CandleDict
from monika.application.analysis.strategies.synthesized.alpha_audusd_5f9ce8 import (
    SynthesizedStrategy_alpha_audusd_5f9ce8,
)
from monika.application.analysis.strategies.synthesized.alpha_btcusd_96feb9 import (
    SynthesizedStrategy_alpha_btcusd_96feb9,
)
from monika.application.analysis.strategies.synthesized.alpha_btcusd_b22661 import (
    SynthesizedStrategy_alpha_btcusd_b22661,
)
from monika.application.analysis.strategies.synthesized.alpha_eurusd_6d622a import (
    SynthesizedStrategy_alpha_eurusd_6d622a,
)
from monika.application.analysis.strategies.synthesized.alpha_gbpusd_867953 import (
    SynthesizedStrategy_alpha_gbpusd_867953,
)
from monika.application.analysis.strategies.synthesized.alpha_usdjpy_13a603 import (
    SynthesizedStrategy_alpha_usdjpy_13a603,
)
from monika.application.analysis.strategies.synthesized.alpha_usdjpy_7c9264 import (
    SynthesizedStrategy_alpha_usdjpy_7c9264,
)
from monika.application.analysis.strategies.synthesized.alpha_usdjpy_e3c1b2 import (
    SynthesizedStrategy_alpha_usdjpy_e3c1b2,
)


def _bars(n: int, base: float = 100.0, step: float = 0.0, spread: float = 1.0, vol: float = 100.0) -> list[CandleDict]:
    t0 = datetime(2026, 5, 1, 0, 0, tzinfo=timezone.utc)
    return [
        CandleDict(
            {
                "timestamp": (t0 + timedelta(hours=i)).isoformat(),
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
async def test_synthesized_audusd_and_btcusd_pair(db_session, monkeypatch) -> None:
    now = datetime(2026, 5, 10, 12, 0, tzinfo=timezone.utc)

    # 1. alpha_audusd_5f9ce8
    s_aud = SynthesizedStrategy_alpha_audusd_5f9ce8({})
    assert (await s_aud.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False

    monkeypatch.setattr(s_aud, "get_historical_candles", AsyncMock(side_effect=[_bars(10), _bars(40)]))
    assert (await s_aud.evaluate(db_session, "AUDUSD", {}, as_of=now)).valid is False

    monkeypatch.setattr(s_aud, "get_historical_candles", AsyncMock(side_effect=[_bars(60), _bars(10)]))
    assert (await s_aud.evaluate(db_session, "AUDUSD", {}, as_of=now)).valid is False

    # No pivots (strictly flat highs/lows -> `>` condition never satisfied)
    htf_flat = [{"open": 0.65, "high": 0.66, "low": 0.64, "close": 0.65} for _ in range(60)]
    ltf_plain = _bars(40, base=0.65, spread=0.002)
    monkeypatch.setattr(s_aud, "get_historical_candles", AsyncMock(side_effect=[htf_flat, ltf_plain]))
    assert (await s_aud.evaluate(db_session, "AUDUSD", {}, as_of=now)).valid is False

    # Valid HTF pivots + dict & object candles + Buy SSL sweep + Sell BSL sweep + Neutral
    htf_piv = _bars(60, base=0.65, step=0.0, spread=0.001)
    htf_piv[20] = CandleDict({"open": 0.650, "high": 0.660, "low": 0.649, "close": 0.650, "volume": 100.0})
    htf_piv[35] = CandleDict({"open": 0.650, "high": 0.651, "low": 0.640, "close": 0.650, "volume": 100.0})

    ltf_buy = _bars(38, base=0.650, step=0.0, spread=0.001) + [
        CandleDict({"open": 0.642, "high": 0.643, "low": 0.635, "close": 0.641, "volume": 100.0}),
        CandleDict({"open": 0.641, "high": 0.655, "low": 0.640, "close": 0.654, "volume": 100.0}),
    ]
    monkeypatch.setattr(s_aud, "get_historical_candles", AsyncMock(side_effect=[htf_piv, ltf_buy]))
    assert (await s_aud.evaluate(db_session, "AUDUSD", {}, as_of=now)).direction == "buy"

    ltf_sell = _bars(38, base=0.650, step=0.0, spread=0.001) + [
        CandleDict({"open": 0.658, "high": 0.665, "low": 0.657, "close": 0.659, "volume": 100.0}),
        CandleDict({"open": 0.659, "high": 0.660, "low": 0.645, "close": 0.646, "volume": 100.0}),
    ]
    monkeypatch.setattr(s_aud, "get_historical_candles", AsyncMock(side_effect=[htf_piv, ltf_sell]))
    assert (await s_aud.evaluate(db_session, "AUDUSD", {}, as_of=now)).direction == "sell"

    ltf_zero_rng = _bars(39, base=0.650, step=0.0, spread=0.001) + [
        CandleDict({"open": 0.650, "high": 0.650, "low": 0.650, "close": 0.650, "volume": 100.0})
    ]
    monkeypatch.setattr(s_aud, "get_historical_candles", AsyncMock(side_effect=[htf_piv, ltf_zero_rng]))
    assert (await s_aud.evaluate(db_session, "AUDUSD", {}, as_of=now)).valid is False

    # 2. alpha_btcusd_96feb9
    s_b1 = SynthesizedStrategy_alpha_btcusd_96feb9({})
    assert s_b1._candles_to_df([]).empty is True
    assert (await s_b1.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False

    monkeypatch.setattr(s_b1, "get_historical_candles", AsyncMock(side_effect=[_bars(10), _bars(10)]))
    assert (await s_b1.evaluate(db_session, "BTCUSD", {}, as_of=now)).valid is False

    s_b1_small_win = SynthesizedStrategy_alpha_btcusd_96feb9({"htf_lookback": 3})
    monkeypatch.setattr(s_b1_small_win, "get_historical_candles", AsyncMock(side_effect=[_bars(35), _bars(10)]))
    assert (await s_b1_small_win.evaluate(db_session, "BTCUSD", {}, as_of=now)).valid is False

    # Invalid ATR
    monkeypatch.setattr(
        s_b1, "get_historical_candles", AsyncMock(side_effect=[_bars(35, base=50000.0, spread=0.0), _bars(10)])
    )
    assert (await s_b1.evaluate(db_session, "BTCUSD", {}, as_of=now)).valid is False

    # Bullish sweep + fallback <20 LTF + plain dicts + boosts -> buy
    htf_btc = [
        {"open": 50000.0, "high": 50100.0, "low": 49900.0, "close": 50000.0, "volume": 100.0} for _ in range(31)
    ] + [
        {"open": 49800.0, "high": 49850.0, "low": 49700.0, "close": 49820.0, "volume": 100.0},
        {"open": 49820.0, "high": 50500.0, "low": 49810.0, "close": 50480.0, "volume": 500.0},
        {"open": 50000.0, "high": 50100.0, "low": 49900.0, "close": 50000.0, "volume": 100.0},
        {"open": 50000.0, "high": 50100.0, "low": 49900.0, "close": 50000.0, "volume": 100.0},
    ]
    # LTF fallback branch (< 20): reuse htf_btc? Place sweep on ltf_btc >= 20 too:
    ltf_btc_buy = _bars(25, base=50000.0, spread=50.0, vol=100.0) + [
        CandleDict({"open": 49800.0, "high": 49850.0, "low": 49600.0, "close": 49820.0, "volume": 100.0}),
        CandleDict({"open": 49820.0, "high": 50600.0, "low": 49810.0, "close": 50580.0, "volume": 500.0}),
    ]
    monkeypatch.setattr(s_b1, "get_historical_candles", AsyncMock(side_effect=[htf_btc, ltf_btc_buy]))
    assert (await s_b1.evaluate(db_session, "BTCUSD", {}, as_of=now)).direction == "buy"

    # Bearish sweep + high confidence threshold rejection
    ltf_btc_sell = _bars(25, base=50000.0, spread=50.0, vol=100.0) + [
        CandleDict({"open": 50200.0, "high": 50600.0, "low": 50150.0, "close": 50180.0, "volume": 100.0}),
        CandleDict({"open": 50180.0, "high": 50200.0, "low": 49400.0, "close": 49410.0, "volume": 500.0}),
    ]
    monkeypatch.setattr(s_b1, "get_historical_candles", AsyncMock(side_effect=[htf_btc, ltf_btc_sell]))
    assert (await s_b1.evaluate(db_session, "BTCUSD", {}, as_of=now)).direction == "sell"

    s_b1_hi_conf = SynthesizedStrategy_alpha_btcusd_96feb9({"min_confidence": 0.99})
    monkeypatch.setattr(s_b1_hi_conf, "get_historical_candles", AsyncMock(side_effect=[htf_btc, ltf_btc_sell]))
    assert (await s_b1_hi_conf.evaluate(db_session, "BTCUSD", {}, as_of=now)).valid is False
    # Modest buy & sell without any confidence boosts (169->175, 185->191)
    ltf_btc_mod_buy = ltf_btc_buy[:-1] + [
        CandleDict({"open": 49790.0, "high": 49960.0, "low": 49770.0, "close": 49900.0, "volume": 100.0})
    ]
    monkeypatch.setattr(s_b1, "get_historical_candles", AsyncMock(side_effect=[htf_btc, ltf_btc_mod_buy]))
    assert (await s_b1.evaluate(db_session, "BTCUSD", {}, as_of=now)).valid is False
    ltf_btc_mod_sell = ltf_btc_sell[:-1] + [
        CandleDict({"open": 50180.0, "high": 50200.0, "low": 50010.0, "close": 50070.0, "volume": 100.0})
    ]
    monkeypatch.setattr(s_b1, "get_historical_candles", AsyncMock(side_effect=[htf_btc, ltf_btc_mod_sell]))
    assert (await s_b1.evaluate(db_session, "BTCUSD", {}, as_of=now)).valid is False

    # Htf < 20 fallback using ltf_btc & exception branch
    monkeypatch.setattr(
        s_b1, "get_historical_candles", AsyncMock(side_effect=[_bars(32, base=50000.0, spread=50.0), _bars(5)])
    )
    assert (await s_b1.evaluate(db_session, "BTCUSD", {}, as_of=now)).valid is False

    monkeypatch.setattr(s_b1, "get_historical_candles", AsyncMock(side_effect=RuntimeError("b96 err")))
    assert (await s_b1.evaluate(db_session, "BTCUSD", {}, as_of=now)).valid is False

    # Empty df path inside _candles_to_df (all NaN close)
    assert s_b1._candles_to_df([{"open": 1, "high": 1, "low": 1, "close": float("nan"), "volume": 1}]).empty is True

    # 3. alpha_btcusd_b22661
    s_b2 = SynthesizedStrategy_alpha_btcusd_b22661({})
    assert (await s_b2.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False
    monkeypatch.setattr(s_b2, "get_historical_candles", AsyncMock(return_value=_bars(20)))
    assert (await s_b2.evaluate(db_session, "BTCUSD", {}, as_of=now)).valid is False

    # Zero vol_ratio fallback lookback (line 82) + NaN curr_rvol exit (line 117)
    nan_b2 = _bars(89, base=50000.0, spread=0.0) + [
        {"open": 50000.0, "high": 50000.0, "low": 50000.0, "close": 50000.0, "volume": float("nan")}
    ]
    monkeypatch.setattr(s_b2, "get_historical_candles", AsyncMock(return_value=nan_b2))
    assert (await s_b2.evaluate(db_session, "BTCUSD", {}, as_of=now)).valid is False

    # Bullish & Bearish & Neutral
    b2_buy = _bars(89, base=50000.0, step=0.0, spread=10.0, vol=100.0) + [
        CandleDict({"open": 50000.0, "high": 50500.0, "low": 49990.0, "close": 50450.0, "volume": 1000.0})
    ]
    monkeypatch.setattr(s_b2, "get_historical_candles", AsyncMock(return_value=b2_buy))
    assert (await s_b2.evaluate(db_session, "BTCUSD", {}, as_of=now)).direction == "buy"

    b2_sell = _bars(89, base=50000.0, step=0.0, spread=10.0, vol=100.0) + [
        CandleDict({"open": 50000.0, "high": 50010.0, "low": 49500.0, "close": 49550.0, "volume": 1000.0})
    ]
    monkeypatch.setattr(s_b2, "get_historical_candles", AsyncMock(return_value=b2_sell))
    assert (await s_b2.evaluate(db_session, "BTCUSD", {}, as_of=now)).direction == "sell"

    monkeypatch.setattr(s_b2, "get_historical_candles", AsyncMock(return_value=_bars(90, base=50000.0, spread=10.0)))
    assert (await s_b2.evaluate(db_session, "BTCUSD", {}, as_of=now)).valid is False


@pytest.mark.asyncio
async def test_synthesized_eurusd_gbpusd_and_usdjpy_suite(db_session, monkeypatch) -> None:
    now = datetime(2026, 5, 10, 12, 0, tzinfo=timezone.utc)

    # 4. alpha_eurusd_6d622a (30-32, 63-64, 68, 145, 165-179, 198-200)
    s_eu = SynthesizedStrategy_alpha_eurusd_6d622a({})
    monkeypatch.setattr(s_eu, "get_historical_candles", AsyncMock(side_effect=RuntimeError("fetch err")))
    assert (await s_eu.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False

    bad_elem = {"open": 1.1}
    monkeypatch.setattr(s_eu, "get_historical_candles", AsyncMock(return_value=_bars(59) + [bad_elem]))
    assert (await s_eu.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False

    nan_65 = [
        {"open": 1.1, "high": float("nan"), "low": float("nan"), "close": float("nan"), "volume": 10.0}
        for _ in range(65)
    ]
    monkeypatch.setattr(s_eu, "get_historical_candles", AsyncMock(return_value=nan_65))
    assert (await s_eu.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False

    eu_buy = _bars(65, base=1.10, step=0.0002, spread=0.0005, vol=100.0) + [
        CandleDict({"open": 1.112, "high": 1.130, "low": 1.111, "close": 1.129, "volume": 500.0})
    ]
    monkeypatch.setattr(s_eu, "get_historical_candles", AsyncMock(return_value=eu_buy))
    assert (await s_eu.evaluate(db_session, "EURUSD", {}, as_of=now)).direction == "buy"

    eu_sell = _bars(65, base=1.20, step=-0.0002, spread=0.0005, vol=100.0) + [
        CandleDict({"open": 1.188, "high": 1.189, "low": 1.160, "close": 1.162, "volume": 500.0})
    ]
    monkeypatch.setattr(s_eu, "get_historical_candles", AsyncMock(return_value=eu_sell))
    assert (await s_eu.evaluate(db_session, "EURUSD", {}, as_of=now)).direction == "sell"

    # Trigger outer calc exception (base_window=None raises TypeError on / df["vol_ratio"])
    s_eu_broken = SynthesizedStrategy_alpha_eurusd_6d622a({})
    setattr(s_eu_broken, "base_window", None)
    monkeypatch.setattr(s_eu_broken, "get_historical_candles", AsyncMock(return_value=_bars(65)))
    assert (await s_eu_broken.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False

    # 5. alpha_gbpusd_867953 (26, 41, 94, 122-145, 168-169)
    s_gu = SynthesizedStrategy_alpha_gbpusd_867953({})
    assert (await s_gu.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False
    monkeypatch.setattr(s_gu, "get_historical_candles", AsyncMock(return_value=_bars(10)))
    assert (await s_gu.evaluate(db_session, "GBPUSD", {}, as_of=now)).valid is False
    all_nan_gu = [{"open": 1.2, "high": float("nan"), "low": 1.2, "close": 1.2} for _ in range(35)]
    monkeypatch.setattr(s_gu, "get_historical_candles", AsyncMock(return_value=all_nan_gu))
    assert (await s_gu.evaluate(db_session, "GBPUSD", {}, as_of=now)).valid is False

    gu_buy = _bars(35, base=1.30, step=-0.002, spread=0.001) + [
        CandleDict({"open": 1.210, "high": 1.225, "low": 1.205, "close": 1.220})
    ]
    monkeypatch.setattr(s_gu, "get_historical_candles", AsyncMock(return_value=gu_buy))
    assert (await s_gu.evaluate(db_session, "GBPUSD", {}, as_of=now)).direction == "buy"

    gu_sell = _bars(35, base=1.20, step=0.002, spread=0.001) + [
        CandleDict({"open": 1.290, "high": 1.295, "low": 1.275, "close": 1.280})
    ]
    monkeypatch.setattr(s_gu, "get_historical_candles", AsyncMock(return_value=gu_sell))
    assert (await s_gu.evaluate(db_session, "GBPUSD", {}, as_of=now)).direction == "sell"

    gu_buy_no_wick = gu_buy[:-1] + [CandleDict({"open": 1.225, "high": 1.225, "low": 1.210, "close": 1.210})]
    monkeypatch.setattr(s_gu, "get_historical_candles", AsyncMock(return_value=gu_buy_no_wick))
    assert (await s_gu.evaluate(db_session, "GBPUSD", {}, as_of=now)).valid is False
    gu_sell_no_wick = gu_sell[:-1] + [CandleDict({"open": 1.275, "high": 1.290, "low": 1.275, "close": 1.290})]
    monkeypatch.setattr(s_gu, "get_historical_candles", AsyncMock(return_value=gu_sell_no_wick))
    assert (await s_gu.evaluate(db_session, "GBPUSD", {}, as_of=now)).valid is False

    monkeypatch.setattr(s_gu, "get_historical_candles", AsyncMock(side_effect=RuntimeError("gu err")))
    assert (await s_gu.evaluate(db_session, "GBPUSD", {}, as_of=now)).valid is False

    # 6. alpha_usdjpy_7c9264
    s_uj1 = SynthesizedStrategy_alpha_usdjpy_7c9264({})
    monkeypatch.setattr(s_uj1, "get_historical_candles", AsyncMock(return_value=_bars(10)))
    assert (await s_uj1.evaluate(db_session, "USDJPY", {}, as_of=now)).valid is False
    nan_uj1 = [CandleDict({"high": float("nan"), "low": 150.0, "close": 150.0, "volume": 100.0}) for _ in range(35)]
    monkeypatch.setattr(s_uj1, "get_historical_candles", AsyncMock(return_value=nan_uj1))
    assert (await s_uj1.evaluate(db_session, "USDJPY", {}, as_of=now)).valid is False

    # Flat channel (prev_donchian_width == 0 -> expansion_ratio = 1.0)
    monkeypatch.setattr(s_uj1, "get_historical_candles", AsyncMock(return_value=_bars(35, base=150.0, spread=0.0)))
    assert (await s_uj1.evaluate(db_session, "USDJPY", {}, as_of=now)).valid is False

    # Expansion > dynamic_threshold (bar[-2] widened band vs bar[-3]) -> Buy breakout, Sell breakout, MR buy, MR sell
    uj_exp_buy = _bars(32, base=150.0, spread=0.1, vol=100.0) + [
        CandleDict({"open": 150.0, "high": 152.0, "low": 148.0, "close": 150.0, "volume": 100.0}),
        CandleDict({"open": 150.0, "high": 153.5, "low": 149.9, "close": 153.0, "volume": 100.0}),
    ]
    monkeypatch.setattr(s_uj1, "get_historical_candles", AsyncMock(return_value=uj_exp_buy))
    assert (await s_uj1.evaluate(db_session, "USDJPY", {}, as_of=now)).direction == "buy"

    uj_exp_sell = _bars(32, base=150.0, spread=0.1, vol=100.0) + [
        CandleDict({"open": 150.0, "high": 152.0, "low": 148.0, "close": 150.0, "volume": 100.0}),
        CandleDict({"open": 150.0, "high": 150.1, "low": 146.5, "close": 147.0, "volume": 100.0}),
    ]
    monkeypatch.setattr(s_uj1, "get_historical_candles", AsyncMock(return_value=uj_exp_sell))
    assert (await s_uj1.evaluate(db_session, "USDJPY", {}, as_of=now)).direction == "sell"

    # Expanding channel WITHOUT breaking out: close above VWAP+mid (buy), below VWAP+mid (sell)
    uj_chan_buy = _bars(32, base=150.0, spread=0.1, vol=100.0) + [
        CandleDict({"open": 150.0, "high": 152.0, "low": 148.0, "close": 150.0, "volume": 100.0}),
        CandleDict({"open": 151.0, "high": 151.5, "low": 150.5, "close": 151.4, "volume": 100.0}),
    ]
    monkeypatch.setattr(s_uj1, "get_historical_candles", AsyncMock(return_value=uj_chan_buy))
    assert (await s_uj1.evaluate(db_session, "USDJPY", {}, as_of=now)).direction == "buy"

    uj_chan_sell = _bars(32, base=150.0, spread=0.1, vol=100.0) + [
        CandleDict({"open": 150.0, "high": 152.0, "low": 148.0, "close": 150.0, "volume": 100.0}),
        CandleDict({"open": 149.0, "high": 149.5, "low": 148.5, "close": 148.6, "volume": 100.0}),
    ]
    monkeypatch.setattr(s_uj1, "get_historical_candles", AsyncMock(return_value=uj_chan_sell))
    assert (await s_uj1.evaluate(db_session, "USDJPY", {}, as_of=now)).direction == "sell"

    uj_chan_neut = _bars(32, base=150.0, spread=0.1, vol=100.0) + [
        CandleDict({"open": 150.0, "high": 152.0, "low": 148.0, "close": 150.0, "volume": 100.0}),
        CandleDict({"open": 150.0, "high": 150.5, "low": 149.5, "close": 150.0, "volume": 100.0}),
    ]
    monkeypatch.setattr(s_uj1, "get_historical_candles", AsyncMock(return_value=uj_chan_neut))
    assert (await s_uj1.evaluate(db_session, "USDJPY", {}, as_of=now)).valid is False

    monkeypatch.setattr(s_uj1, "get_historical_candles", AsyncMock(side_effect=RuntimeError("uj1 err")))
    assert (await s_uj1.evaluate(db_session, "USDJPY", {}, as_of=now)).valid is False

    # 7. alpha_usdjpy_13a603 (44, 71, 92, 152, 162-163, 171-189, 206-236, 259-260)
    s_uj2 = SynthesizedStrategy_alpha_usdjpy_13a603({})
    obj_candle = SimpleNamespace(open=150.0, high=151.0, low=149.0, close=150.0, volume=10.0)
    assert len(s_uj2._to_df([obj_candle])) == 1
    monkeypatch.setattr(s_uj2, "get_historical_candles", AsyncMock(side_effect=[[], [], []]))
    assert (await s_uj2.evaluate(db_session, "USDJPY", {}, as_of=now)).valid is False
    nan_5 = [CandleDict({"open": 1.0, "high": float("nan"), "low": 1.0, "close": 1.0}) for _ in range(5)]
    monkeypatch.setattr(s_uj2, "get_historical_candles", AsyncMock(side_effect=[nan_5, _bars(10), _bars(10)]))
    assert (await s_uj2.evaluate(db_session, "USDJPY", {}, as_of=now)).valid is False

    # No HTF swing levels (monotonic increasing highs & monotonic increasing lows -> no middle peak/trough)
    mono_htf = [CandleDict({"open": 100 + i, "high": 101 + i, "low": 99 + i, "close": 100 + i}) for i in range(60)]
    monkeypatch.setattr(s_uj2, "get_historical_candles", AsyncMock(side_effect=[mono_htf, _bars(30), _bars(30)]))
    assert (await s_uj2.evaluate(db_session, "USDJPY", {}, as_of=now)).valid is False

    # Uptrend HTF + bearish sweep (wick above swing high) + displacement + ltf pullback -> sell
    htf_up = (
        _bars(50, base=145.0, step=0.1, spread=0.2)
        + [
            CandleDict({"open": 150.0, "high": 152.0, "low": 149.5, "close": 151.0}),  # peak
        ]
        + _bars(15, base=151.2, step=0.05, spread=0.2)
    )
    htf_up[25] = CandleDict({"open": 147.0, "high": 147.5, "low": 144.0, "close": 147.0})  # trough
    mtf_sell_setup = _bars(25, base=150.0, step=0.0, spread=0.2) + [
        CandleDict({"open": 150.0, "high": 150.0, "low": 150.0, "close": 150.0}),  # candle_range <= 0 -> 152
        CandleDict({"open": 151.8, "high": 153.0, "low": 151.5, "close": 151.6}),  # upper wick >= 0.55 above 152.0
        CandleDict(
            {"open": 151.6, "high": 151.7, "low": 151.5, "close": 151.65}
        ),  # small non-displacement bar -> 179->176
        CandleDict(
            {"open": 151.5, "high": 152.8, "low": 151.4, "close": 152.7}
        ),  # bullish displacement bar inside up check
        CandleDict({"open": 152.7, "high": 152.8, "low": 152.4, "close": 152.6}),
    ]
    ltf_pullback_low = _bars(20, base=152.0, spread=0.1) + [
        CandleDict({"open": 152.2, "high": 152.3, "low": 151.9, "close": 152.0})
    ]
    monkeypatch.setattr(
        s_uj2, "get_historical_candles", AsyncMock(side_effect=[htf_up, mtf_sell_setup, ltf_pullback_low])
    )
    assert (await s_uj2.evaluate(db_session, "USDJPY", {}, as_of=now)).direction == "sell"
    monkeypatch.setattr(
        s_uj2,
        "get_historical_candles",
        AsyncMock(side_effect=[htf_up, mtf_sell_setup[:-3] + mtf_sell_setup[-4:-2], ltf_pullback_low]),
    )
    assert (await s_uj2.evaluate(db_session, "USDJPY", {}, as_of=now)).valid is False
    monkeypatch.setattr(
        s_uj2,
        "get_historical_candles",
        AsyncMock(side_effect=[htf_up, mtf_sell_setup, _bars(21, base=155.0, spread=0.1)]),
    )
    assert (await s_uj2.evaluate(db_session, "USDJPY", {}, as_of=now)).valid is False

    # Downtrend HTF + bullish sweep + bearish displacement -> buy
    htf_dn = (
        _bars(50, base=155.0, step=-0.1, spread=0.2)
        + [
            CandleDict({"open": 149.0, "high": 156.0, "low": 148.0, "close": 149.0}),
        ]
        + _bars(15, base=149.0, step=-0.05, spread=0.2)
    )
    mtf_buy_setup = _bars(25, base=150.0, step=0.0, spread=0.2) + [
        CandleDict({"open": 148.2, "high": 148.5, "low": 147.0, "close": 148.4}),  # lower wick below 148.0
        CandleDict({"open": 148.4, "high": 148.5, "low": 148.3, "close": 148.35}),  # small non-displacement -> 187->184
        CandleDict({"open": 148.5, "high": 148.6, "low": 147.1, "close": 147.2}),
        CandleDict({"open": 147.2, "high": 147.4, "low": 147.0, "close": 147.3}),
    ]
    ltf_pullback_hi = _bars(20, base=148.0, spread=0.1) + [
        CandleDict({"open": 147.5, "high": 148.1, "low": 147.4, "close": 148.0})
    ]
    monkeypatch.setattr(
        s_uj2, "get_historical_candles", AsyncMock(side_effect=[htf_dn, mtf_buy_setup, ltf_pullback_hi])
    )
    assert (await s_uj2.evaluate(db_session, "USDJPY", {}, as_of=now)).direction == "buy"
    monkeypatch.setattr(
        s_uj2,
        "get_historical_candles",
        AsyncMock(side_effect=[htf_dn, mtf_buy_setup[:27], ltf_pullback_hi]),
    )
    assert (await s_uj2.evaluate(db_session, "USDJPY", {}, as_of=now)).valid is False
    monkeypatch.setattr(
        s_uj2,
        "get_historical_candles",
        AsyncMock(side_effect=[htf_dn, mtf_buy_setup, _bars(21, base=145.0, spread=0.1)]),
    )
    assert (await s_uj2.evaluate(db_session, "USDJPY", {}, as_of=now)).valid is False

    monkeypatch.setattr(s_uj2, "get_historical_candles", AsyncMock(side_effect=RuntimeError("uj2 err")))
    assert (await s_uj2.evaluate(db_session, "USDJPY", {}, as_of=now)).valid is False

    # 8. alpha_usdjpy_e3c1b2
    s_uj3 = SynthesizedStrategy_alpha_usdjpy_e3c1b2({})
    assert (await s_uj3.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False
    monkeypatch.setattr(s_uj3, "get_historical_candles", AsyncMock(return_value=_bars(10)))
    assert (await s_uj3.evaluate(db_session, "USDJPY", {}, as_of=now)).valid is False
    uj3_sell = (
        [CandleDict({"open": 146.0, "high": 146.2, "low": 145.4, "close": 145.6})]
        + _bars(60, base=145.0, step=0.1, spread=0.2)
        + [CandleDict({"open": 160.0, "high": 161.0, "low": 157.0, "close": 158.0})]
    )
    monkeypatch.setattr(s_uj3, "get_historical_candles", AsyncMock(return_value=uj3_sell))
    assert (await s_uj3.evaluate(db_session, "USDJPY", {}, as_of=now)).direction == "sell"
    uj3_buy = (
        [CandleDict({"open": 159.0, "high": 159.8, "low": 158.8, "close": 159.5})]
        + _bars(60, base=160.0, step=-0.1, spread=0.2)
        + [CandleDict({"open": 144.0, "high": 147.0, "low": 143.0, "close": 146.5})]
    )
    monkeypatch.setattr(s_uj3, "get_historical_candles", AsyncMock(return_value=uj3_buy))
    assert (await s_uj3.evaluate(db_session, "USDJPY", {}, as_of=now)).direction == "buy"
    uj3_sell_norej = uj3_sell[:-1] + [CandleDict({"open": 157.5, "high": 160.2, "low": 157.0, "close": 160.0})]
    monkeypatch.setattr(s_uj3, "get_historical_candles", AsyncMock(return_value=uj3_sell_norej))
    assert (await s_uj3.evaluate(db_session, "USDJPY", {}, as_of=now)).valid is False
    uj3_buy_norej = uj3_buy[:-1] + [CandleDict({"open": 146.5, "high": 147.0, "low": 143.8, "close": 144.0})]
    monkeypatch.setattr(s_uj3, "get_historical_candles", AsyncMock(return_value=uj3_buy_norej))
    assert (await s_uj3.evaluate(db_session, "USDJPY", {}, as_of=now)).valid is False
    monkeypatch.setattr(s_uj3, "get_historical_candles", AsyncMock(return_value=_bars(60, base=150.0, spread=0.5)))
    assert (await s_uj3.evaluate(db_session, "USDJPY", {}, as_of=now)).valid is False
    monkeypatch.setattr(s_uj3, "get_historical_candles", AsyncMock(side_effect=RuntimeError("uj3 err")))
    assert (await s_uj3.evaluate(db_session, "USDJPY", {}, as_of=now)).valid is False
