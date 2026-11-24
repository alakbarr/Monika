"""Branch-complete coverage for synthesized strategies part 2 (remaining 7 alpha modules)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pandas as pd
import pytest

from monika.application.analysis.strategies.base_strategy import CandleDict
from monika.application.analysis.strategies.synthesized.alpha_xauusd_78210e import (
    SynthesizedStrategy_alpha_xauusd_78210e,
)
from monika.application.analysis.strategies.synthesized.alpha_xauusd_94ad53 import (
    SynthesizedStrategy_alpha_xauusd_94ad53,
)
from monika.application.analysis.strategies.synthesized.alpha_xauusd_96d26b import (
    SynthesizedStrategy_alpha_xauusd_96d26b,
)
from monika.application.analysis.strategies.synthesized.alpha_xauusd_a6d004 import (
    SynthesizedStrategy_alpha_xauusd_a6d004,
)
from monika.application.analysis.strategies.synthesized.alpha_xbrusd_e55dbf import (
    SynthesizedStrategy_alpha_xbrusd_e55dbf,
)
from monika.application.analysis.strategies.synthesized.alpha_xtiusd_f30ff5 import (
    SynthesizedStrategy_alpha_xtiusd_f30ff5,
)
from monika.application.analysis.strategies.synthesized.alpha_xtiusd_fd5506 import (
    SynthesizedStrategy_alpha_xtiusd_fd5506,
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
async def test_synthesized_xauusd_and_energy_alphas(db_session, monkeypatch) -> None:
    now = datetime(2026, 5, 10, 12, 0, tzinfo=timezone.utc)

    # 9. alpha_xauusd_78210e
    sx1 = SynthesizedStrategy_alpha_xauusd_78210e({})
    monkeypatch.setattr(sx1, "get_historical_candles", AsyncMock(return_value=_bars(10)))
    assert (await sx1.evaluate(db_session, "XAUUSD", {}, as_of=now)).valid is False
    monkeypatch.setattr(sx1, "get_historical_candles", AsyncMock(return_value=_bars(40, base=2500.0, spread=0.0)))
    assert (await sx1.evaluate(db_session, "XAUUSD", {}, as_of=now)).valid is False

    # High earlier ATR -> low current ATR (< 1/1.5 mean) + big price deviation -> buy & sell & low conf & non-exhausted
    hi_atr = _bars(25, base=2500.0, spread=30.0)
    lo_buy = (
        hi_atr
        + _bars(14, base=2500.0, spread=2.0)
        + [CandleDict({"open": 2480.0, "high": 2482.0, "low": 2479.0, "close": 2480.0})]
    )
    monkeypatch.setattr(sx1, "get_historical_candles", AsyncMock(return_value=lo_buy))
    assert (await sx1.evaluate(db_session, "XAUUSD", {}, as_of=now)).direction == "buy"

    lo_sell = (
        hi_atr
        + _bars(14, base=2500.0, spread=2.0)
        + [CandleDict({"open": 2520.0, "high": 2521.0, "low": 2518.0, "close": 2520.0})]
    )
    monkeypatch.setattr(sx1, "get_historical_candles", AsyncMock(return_value=lo_sell))
    assert (await sx1.evaluate(db_session, "XAUUSD", {}, as_of=now)).direction == "sell"

    lo_neut = (
        hi_atr
        + _bars(14, base=2500.0, spread=2.0)
        + [CandleDict({"open": 2500.0, "high": 2501.0, "low": 2499.0, "close": 2500.0})]
    )
    monkeypatch.setattr(sx1, "get_historical_candles", AsyncMock(return_value=lo_neut))
    assert (await sx1.evaluate(db_session, "XAUUSD", {}, as_of=now)).valid is False

    lo_low_conf = (
        hi_atr
        + _bars(14, base=2500.0, spread=2.0)
        + [CandleDict({"open": 2500.5, "high": 2502.5, "low": 2500.5, "close": 2502.3})]
    )
    monkeypatch.setattr(sx1, "get_historical_candles", AsyncMock(return_value=lo_low_conf))
    assert (await sx1.evaluate(db_session, "XAUUSD", {}, as_of=now)).valid is False

    monkeypatch.setattr(sx1, "get_historical_candles", AsyncMock(return_value=_bars(40, base=2500.0, spread=5.0)))
    assert (await sx1.evaluate(db_session, "XAUUSD", {}, as_of=now)).valid is False

    monkeypatch.setattr(sx1, "get_historical_candles", AsyncMock(side_effect=RuntimeError("sx1 err")))
    assert (await sx1.evaluate(db_session, "XAUUSD", {}, as_of=now)).valid is False

    # 10. alpha_xauusd_94ad53
    sx2 = SynthesizedStrategy_alpha_xauusd_94ad53({})
    assert sx2._parse_candles([]).empty is True
    assert (
        len(
            sx2._parse_candles(
                [
                    SimpleNamespace(open=1, high=2, low=1, close=1.5, volume=10),
                    SimpleNamespace(open=1, high=2, low=1, close=1.5),
                ]
            )
        )
        == 2
    )
    assert len(sx2._calculate_atr(pd.DataFrame([{"high": 1.0, "low": 1.0, "close": 1.0}]))) == 1
    assert (await sx2.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False
    monkeypatch.setattr(sx2, "get_historical_candles", AsyncMock(side_effect=[_bars(5), _bars(30)]))
    assert (await sx2.evaluate(db_session, "XAUUSD", {}, as_of=now)).valid is False

    no_sw_htf = _bars(25, base=2500.0, step=1.0, spread=0.2)
    monkeypatch.setattr(sx2, "get_historical_candles", AsyncMock(side_effect=[no_sw_htf, _bars(25)]))
    assert (await sx2.evaluate(db_session, "XAUUSD", {}, as_of=now)).valid is False

    htf_sw = _bars(25, base=2500.0, spread=1.0)
    htf_sw[10] = CandleDict({"open": 2500.0, "high": 2520.0, "low": 2499.0, "close": 2505.0})
    htf_sw[18] = CandleDict({"open": 2500.0, "high": 2501.0, "low": 2480.0, "close": 2495.0})

    ltf_buy_sw = _bars(22, base=2500.0, spread=2.0) + [
        CandleDict({"open": 2482.0, "high": 2485.0, "low": 2475.0, "close": 2484.0}),  # sweeps 2480 & closes above
        CandleDict(
            {"open": 2485.0, "high": 2505.0, "low": 2484.0, "close": 2503.0}
        ),  # strong bullish displacement + FVG
    ]
    monkeypatch.setattr(sx2, "get_historical_candles", AsyncMock(side_effect=[htf_sw, ltf_buy_sw]))
    assert (await sx2.evaluate(db_session, "XAUUSD", {}, as_of=now)).direction == "buy"

    ltf_buy_2bar_fvg = _bars(21, base=2482.0, spread=4.0) + [
        CandleDict({"open": 2480.0, "high": 2481.0, "low": 2478.0, "close": 2479.0}),  # idx+1 reclaims >2480
        CandleDict({"open": 2479.0, "high": 2481.5, "low": 2478.0, "close": 2481.0}),
        CandleDict({"open": 2482.0, "high": 2492.0, "low": 2482.0, "close": 2490.0}),  # FVG + <1.75 ATR
    ]
    monkeypatch.setattr(sx2, "get_historical_candles", AsyncMock(side_effect=[htf_sw, ltf_buy_2bar_fvg]))
    assert (await sx2.evaluate(db_session, "XAUUSD", {}, as_of=now)).direction == "buy"

    ltf_sell_sw = _bars(22, base=2500.0, spread=2.0) + [
        CandleDict({"open": 2518.0, "high": 2525.0, "low": 2515.0, "close": 2517.0}),  # sweeps 2520 & closes below
        CandleDict(
            {"open": 2516.0, "high": 2517.0, "low": 2495.0, "close": 2496.0}
        ),  # strong bearish displacement + FVG
    ]
    monkeypatch.setattr(sx2, "get_historical_candles", AsyncMock(side_effect=[htf_sw, ltf_sell_sw]))
    assert (await sx2.evaluate(db_session, "XAUUSD", {}, as_of=now)).direction == "sell"

    ltf_sell_2bar_fvg = _bars(21, base=2490.0, spread=2.0) + [
        CandleDict({"open": 2500.0, "high": 2503.0, "low": 2499.0, "close": 2502.0}),  # idx+1 reclaims <2501
        CandleDict({"open": 2502.0, "high": 2502.5, "low": 2499.0, "close": 2499.5}),
        CandleDict({"open": 2498.5, "high": 2498.5, "low": 2490.0, "close": 2490.5}),  # FVG + <1.75 ATR
    ]
    monkeypatch.setattr(sx2, "get_historical_candles", AsyncMock(side_effect=[htf_sw, ltf_sell_2bar_fvg]))
    assert (await sx2.evaluate(db_session, "XAUUSD", {}, as_of=now)).direction == "sell"

    # Multi-bar sweep (idx+1 close reclaim) & neutral & exception
    monkeypatch.setattr(
        sx2, "get_historical_candles", AsyncMock(side_effect=[htf_sw, _bars(25, base=2500.0, spread=1.0)])
    )
    assert (await sx2.evaluate(db_session, "XAUUSD", {}, as_of=now)).valid is False
    monkeypatch.setattr(sx2, "get_historical_candles", AsyncMock(side_effect=RuntimeError("sx2 err")))
    assert (await sx2.evaluate(db_session, "XAUUSD", {}, as_of=now)).valid is False

    # 11. alpha_xauusd_96d26b
    sx3 = SynthesizedStrategy_alpha_xauusd_96d26b({})
    assert (await sx3.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False
    monkeypatch.setattr(sx3, "get_historical_candles", AsyncMock(return_value=_bars(10)))
    assert (await sx3.evaluate(db_session, "XAUUSD", {}, as_of=now)).valid is False
    monkeypatch.setattr(sx3, "get_historical_candles", AsyncMock(return_value=_bars(40, base=2500.0, spread=0.0)))
    assert (await sx3.evaluate(db_session, "XAUUSD", {}, as_of=now)).valid is False

    sx3_buy = _bars(40, base=2550.0, step=-1.0, spread=0.5) + [
        CandleDict({"open": 2498.0, "high": 2504.0, "low": 2497.0, "close": 2503.0})
    ]
    monkeypatch.setattr(sx3, "get_historical_candles", AsyncMock(return_value=sx3_buy))
    assert (await sx3.evaluate(db_session, "XAUUSD", {}, as_of=now)).direction == "buy"

    sx3_sell = _bars(40, base=2450.0, step=1.0, spread=0.5) + [
        CandleDict({"open": 2515.0, "high": 2517.0, "low": 2508.0, "close": 2510.0})
    ]
    monkeypatch.setattr(sx3, "get_historical_candles", AsyncMock(return_value=sx3_sell))
    assert (await sx3.evaluate(db_session, "XAUUSD", {}, as_of=now)).direction == "sell"

    # Non-rejected oversold & overbought (130->157, 147->157)
    sx3_buy_norej = _bars(40, base=2500.0, step=1.0, spread=0.5) + [
        CandleDict({"open": 2539.0, "high": 2539.0, "low": 2515.5, "close": 2516.0})
    ]
    monkeypatch.setattr(sx3, "get_historical_candles", AsyncMock(return_value=sx3_buy_norej))
    assert (await sx3.evaluate(db_session, "XAUUSD", {}, as_of=now)).valid is False

    sx3_sell_norej = _bars(40, base=2550.0, step=-1.0, spread=0.5) + [
        CandleDict({"open": 2511.0, "high": 2534.5, "low": 2511.0, "close": 2534.0})
    ]
    monkeypatch.setattr(sx3, "get_historical_candles", AsyncMock(return_value=sx3_sell_norej))
    assert (await sx3.evaluate(db_session, "XAUUSD", {}, as_of=now)).valid is False

    # NaN ma_series case
    sx3_nan_ma = _bars(39, base=2500.0, spread=1.0) + [
        CandleDict({"open": 2500.0, "high": 2501.0, "low": 2499.0, "close": float("nan")})
    ]
    monkeypatch.setattr(sx3, "get_historical_candles", AsyncMock(return_value=sx3_nan_ma))
    assert (await sx3.evaluate(db_session, "XAUUSD", {}, as_of=now)).valid is False

    # 12. alpha_xauusd_a6d004
    sx4 = SynthesizedStrategy_alpha_xauusd_a6d004({})
    assert (await sx4.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False
    monkeypatch.setattr(sx4, "get_historical_candles", AsyncMock(return_value=_bars(20)))
    assert (await sx4.evaluate(db_session, "XAUUSD", {}, as_of=now)).valid is False

    x4_buy = _bars(62, base=2500.0, step=0.0, spread=1.0, vol=100.0) + [
        CandleDict({"open": 2500.0, "high": 2515.0, "low": 2499.0, "close": 2512.0, "volume": 500.0})
    ]
    x4_buy[-2] = CandleDict({"open": 2500.0, "high": 2510.0, "low": 2490.0, "close": 2502.0, "volume": 100.0})
    monkeypatch.setattr(sx4, "get_historical_candles", AsyncMock(return_value=x4_buy))
    assert (await sx4.evaluate(db_session, "XAUUSD", {}, as_of=now)).direction == "buy"

    x4_sell = _bars(62, base=2500.0, step=0.0, spread=1.0, vol=100.0) + [
        CandleDict({"open": 2500.0, "high": 2501.0, "low": 2480.0, "close": 2482.0, "volume": 500.0})
    ]
    x4_sell[-2] = CandleDict({"open": 2500.0, "high": 2510.0, "low": 2490.0, "close": 2498.0, "volume": 100.0})
    monkeypatch.setattr(sx4, "get_historical_candles", AsyncMock(return_value=x4_sell))
    assert (await sx4.evaluate(db_session, "XAUUSD", {}, as_of=now)).direction == "sell"

    monkeypatch.setattr(sx4, "get_historical_candles", AsyncMock(return_value=_bars(65, base=2500.0, spread=1.0)))
    assert (await sx4.evaluate(db_session, "XAUUSD", {}, as_of=now)).valid is False
    monkeypatch.setattr(sx4, "get_historical_candles", AsyncMock(side_effect=RuntimeError("sx4 err")))
    assert (await sx4.evaluate(db_session, "XAUUSD", {}, as_of=now)).valid is False

    # 13. alpha_xbrusd_e55dbf
    sxb = SynthesizedStrategy_alpha_xbrusd_e55dbf({"swing_window": 4})
    monkeypatch.setattr(sxb, "get_historical_candles", AsyncMock(side_effect=[_bars(5), _bars(5)]))
    assert (await sxb.evaluate(db_session, "XBRUSD", {}, as_of=now)).valid is False

    htf_br = _bars(30, base=80.0, spread=0.5)
    htf_br[12] = CandleDict({"open": 80.0, "high": 85.0, "low": 79.8, "close": 80.5})
    htf_br[20] = CandleDict({"open": 80.0, "high": 80.2, "low": 75.0, "close": 79.5})
    monkeypatch.setattr(
        sxb, "get_historical_candles", AsyncMock(side_effect=[htf_br, _bars(30, base=80.0, spread=0.0)])
    )
    assert (await sxb.evaluate(db_session, "XBRUSD", {}, as_of=now)).valid is False

    ltf_br_buy = _bars(28, base=80.0, spread=0.2) + [
        CandleDict({"open": 75.5, "high": 76.0, "low": 74.0, "close": 75.6}),
        CandleDict({"open": 75.6, "high": 80.0, "low": 75.5, "close": 79.8}),
    ]
    monkeypatch.setattr(sxb, "get_historical_candles", AsyncMock(side_effect=[htf_br, ltf_br_buy]))
    assert (await sxb.evaluate(db_session, "XBRUSD", {}, as_of=now)).direction == "buy"

    ltf_br_sell = _bars(28, base=80.0, spread=0.2) + [
        CandleDict({"open": 84.5, "high": 86.0, "low": 84.0, "close": 84.4}),
        CandleDict({"open": 84.4, "high": 84.5, "low": 80.0, "close": 80.2}),
    ]
    monkeypatch.setattr(sxb, "get_historical_candles", AsyncMock(side_effect=[htf_br, ltf_br_sell]))
    assert (await sxb.evaluate(db_session, "XBRUSD", {}, as_of=now)).direction == "sell"

    # Sweep without displacement & sweep+displacement failing close above support (182-189)
    ltf_br_nodisp_low = _bars(28, base=80.0, spread=0.2) + [
        CandleDict({"open": 75.5, "high": 76.0, "low": 74.0, "close": 75.6}),
        CandleDict({"open": 75.6, "high": 75.8, "low": 75.5, "close": 75.7}),
    ]
    monkeypatch.setattr(sxb, "get_historical_candles", AsyncMock(side_effect=[htf_br, ltf_br_nodisp_low]))
    assert (await sxb.evaluate(db_session, "XBRUSD", {}, as_of=now)).valid is False

    ltf_br_nodisp_hi = _bars(28, base=80.0, spread=0.2) + [
        CandleDict({"open": 84.5, "high": 86.0, "low": 84.0, "close": 84.4}),
        CandleDict({"open": 84.4, "high": 84.5, "low": 84.2, "close": 84.3}),
    ]
    monkeypatch.setattr(sxb, "get_historical_candles", AsyncMock(side_effect=[htf_br, ltf_br_nodisp_hi]))
    assert (await sxb.evaluate(db_session, "XBRUSD", {}, as_of=now)).valid is False

    ltf_br_incomplete = _bars(28, base=80.0, spread=0.2) + [
        CandleDict({"open": 75.5, "high": 76.0, "low": 72.0, "close": 73.0}),
        CandleDict({"open": 70.0, "high": 74.8, "low": 69.8, "close": 74.5}),
    ]
    monkeypatch.setattr(sxb, "get_historical_candles", AsyncMock(side_effect=[htf_br, ltf_br_incomplete]))
    assert (await sxb.evaluate(db_session, "XBRUSD", {}, as_of=now)).valid is False

    monkeypatch.setattr(
        sxb, "get_historical_candles", AsyncMock(side_effect=[htf_br, _bars(30, base=80.0, spread=0.2)])
    )
    assert (await sxb.evaluate(db_session, "XBRUSD", {}, as_of=now)).valid is False

    monkeypatch.setattr(sxb, "get_historical_candles", AsyncMock(side_effect=RuntimeError("sxb err")))
    assert (await sxb.evaluate(db_session, "XBRUSD", {}, as_of=now)).valid is False

    # 14. alpha_xtiusd_f30ff5
    sxt1 = SynthesizedStrategy_alpha_xtiusd_f30ff5({})
    assert (await sxt1.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False
    monkeypatch.setattr(sxt1, "get_historical_candles", AsyncMock(return_value=_bars(10)))
    assert (await sxt1.evaluate(db_session, "XTIUSD", {}, as_of=now)).valid is False
    monkeypatch.setattr(sxt1, "get_historical_candles", AsyncMock(return_value=_bars(30, base=75.0, spread=0.0)))
    assert (await sxt1.evaluate(db_session, "XTIUSD", {}, as_of=now)).valid is False

    class _WeirdCandle:
        close = 75.0

        @property
        def high(self):
            raise RuntimeError("force dict fallback")

        def __getitem__(self, k: str) -> float:
            return {"open": 75.0, "high": 75.2, "low": 74.8, "close": 75.0}[k]

    f3_buy = (
        [_WeirdCandle() for _ in range(5)]
        + _bars(25, base=85.0, step=-0.2, spread=0.1)
        + [CandleDict({"open": 76.0, "high": 76.1, "low": 74.0, "close": 74.5})]
    )
    monkeypatch.setattr(sxt1, "get_historical_candles", AsyncMock(return_value=f3_buy))
    assert (await sxt1.evaluate(db_session, "XTIUSD", {}, as_of=now)).direction == "buy"

    f3_sell = _bars(29, base=70.0, step=0.2, spread=0.1) + [
        CandleDict({"open": 78.0, "high": 82.0, "low": 77.9, "close": 81.5})
    ]
    monkeypatch.setattr(sxt1, "get_historical_candles", AsyncMock(return_value=f3_sell))
    assert (await sxt1.evaluate(db_session, "XTIUSD", {}, as_of=now)).direction == "sell"

    monkeypatch.setattr(sxt1, "get_historical_candles", AsyncMock(return_value=_bars(30, base=75.0, spread=0.2)))
    assert (await sxt1.evaluate(db_session, "XTIUSD", {}, as_of=now)).valid is False
    monkeypatch.setattr(sxt1, "get_historical_candles", AsyncMock(side_effect=RuntimeError("sxt1 err")))
    assert (await sxt1.evaluate(db_session, "XTIUSD", {}, as_of=now)).valid is False

    # 15. alpha_xtiusd_fd5506
    sxt2 = SynthesizedStrategy_alpha_xtiusd_fd5506({})
    assert (await sxt2.evaluate(db_session, "EURUSD", {}, as_of=now)).valid is False
    monkeypatch.setattr(sxt2, "get_historical_candles", AsyncMock(return_value=_bars(10)))
    assert (await sxt2.evaluate(db_session, "XTIUSD", {}, as_of=now)).valid is False
    monkeypatch.setattr(sxt2, "get_historical_candles", AsyncMock(return_value=_bars(40, base=75.0, spread=0.0)))
    assert (await sxt2.evaluate(db_session, "XTIUSD", {}, as_of=now)).valid is False

    fd_dropna_short = _bars(15, base=75.0, spread=0.2) + [
        CandleDict({"open": 75.0, "high": float("nan"), "low": 74.8, "close": 75.0}) for _ in range(15)
    ]
    monkeypatch.setattr(sxt2, "get_historical_candles", AsyncMock(return_value=fd_dropna_short))
    assert (await sxt2.evaluate(db_session, "XTIUSD", {}, as_of=now)).valid is False

    fd_sell = _bars(35, base=70.0, step=0.2, spread=0.2) + [
        CandleDict({"open": 81.0, "high": 85.0, "low": 80.8, "close": 81.5})
    ]
    monkeypatch.setattr(sxt2, "get_historical_candles", AsyncMock(return_value=fd_sell))
    assert (await sxt2.evaluate(db_session, "XTIUSD", {}, as_of=now)).direction == "sell"

    fd_buy = _bars(35, base=85.0, step=-0.2, spread=0.2) + [
        CandleDict({"open": 72.0, "high": 72.2, "low": 68.0, "close": 71.5})
    ]
    monkeypatch.setattr(sxt2, "get_historical_candles", AsyncMock(return_value=fd_buy))
    assert (await sxt2.evaluate(db_session, "XTIUSD", {}, as_of=now)).direction == "buy"

    # Overextended without RSI/wick exhaustion (141->174, 160->174)
    fd_sell_norej = _bars(35, base=90.0, step=-0.3, spread=0.2) + [
        CandleDict({"open": 79.8, "high": 87.2, "low": 79.8, "close": 87.0})
    ]
    monkeypatch.setattr(sxt2, "get_historical_candles", AsyncMock(return_value=fd_sell_norej))
    assert (await sxt2.evaluate(db_session, "XTIUSD", {}, as_of=now)).valid is False

    fd_buy_norej = _bars(35, base=70.0, step=0.3, spread=0.2) + [
        CandleDict({"open": 80.2, "high": 80.2, "low": 72.8, "close": 73.0})
    ]
    monkeypatch.setattr(sxt2, "get_historical_candles", AsyncMock(return_value=fd_buy_norej))
    assert (await sxt2.evaluate(db_session, "XTIUSD", {}, as_of=now)).valid is False

    monkeypatch.setattr(sxt2, "get_historical_candles", AsyncMock(return_value=_bars(35, base=75.0, spread=0.5)))
    assert (await sxt2.evaluate(db_session, "XTIUSD", {}, as_of=now)).valid is False
    monkeypatch.setattr(sxt2, "get_historical_candles", AsyncMock(side_effect=RuntimeError("sxt2 err")))
    assert (await sxt2.evaluate(db_session, "XTIUSD", {}, as_of=now)).valid is False
