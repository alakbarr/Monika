"""Wave 11B tests closing edge coverage gaps in crypto_asymmetric_trend and fx_yield_carry_jpy."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.analysis.strategies import crypto_asymmetric_trend as cat_mod
from monika.application.analysis.strategies import fx_yield_carry_jpy as fyc_mod
from monika.application.analysis.strategies.base_strategy import CandleDict


def _d1_bars(n: int, end_dt: datetime, closes: list[float], spread: float = 2.0) -> list[CandleDict]:
    return [
        CandleDict(
            timestamp=end_dt - timedelta(days=n - i),
            open=closes[i],
            high=closes[i] + spread,
            low=max(0.01, closes[i] - spread),
            close=closes[i],
            volume=100.0,
        )
        for i in range(n)
    ]


@pytest.mark.asyncio
async def test_crypto_asymmetric_trend_all_guards(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc)
    strat = cat_mod.CryptoAsymmetricTrendStrategy(settings={})

    # Non-positive close (85)
    bad_closes = [100.0] * 109 + [0.0]
    monkeypatch.setattr(strat, "get_historical_candles", AsyncMock(return_value=_d1_bars(110, now, bad_closes)))
    assert (await strat.evaluate(None, "BTCUSD", as_of=now)).valid is False

    # Flat closes -> zero diff std (89)
    flat_closes = [100.0] * 110
    monkeypatch.setattr(strat, "get_historical_candles", AsyncMock(return_value=_d1_bars(110, now, flat_closes)))
    assert (await strat.evaluate(None, "BTCUSD", as_of=now)).valid is False

    # Downtrend -> raw_fc <= min_forecast (100)
    down_closes = [200.0 - i * 0.8 for i in range(110)]
    monkeypatch.setattr(strat, "get_historical_candles", AsyncMock(return_value=_d1_bars(110, now, down_closes)))
    assert (await strat.evaluate(None, "BTCUSD", as_of=now)).valid is False

    # Uptrend with zero ATR (104)
    up_closes = [100.0 + i * 1.2 for i in range(110)]
    zero_atr = _d1_bars(110, now, up_closes, spread=0.0)
    monkeypatch.setattr(strat, "get_historical_candles", AsyncMock(return_value=zero_atr))
    monkeypatch.setattr(cat_mod.EdgeStrategy, "compute_atr", staticmethod(lambda *_a, **_k: 0.0))
    assert (await strat.evaluate(None, "BTCUSD", as_of=now)).valid is False

    # Missing instrument spec (108), high friction (113), degenerate geometry (121)
    monkeypatch.setattr(cat_mod.EdgeStrategy, "compute_atr", staticmethod(lambda *_a, **_k: 5.0))
    monkeypatch.setattr(strat, "get_historical_candles", AsyncMock(return_value=_d1_bars(110, now, up_closes)))
    monkeypatch.setattr(cat_mod, "get_instrument_spec", lambda _s: None)
    assert (await strat.evaluate(None, "BTCUSD", as_of=now)).valid is False

    monkeypatch.setattr(cat_mod, "get_instrument_spec", lambda _s: SimpleNamespace(pip_size=1.0))
    monkeypatch.setattr(cat_mod, "default_friction_for_symbol", lambda _s: {"spread_pips": 999.0, "slippage_pips": 0.0})
    assert (await strat.evaluate(None, "BTCUSD", as_of=now)).valid is False

    monkeypatch.setattr(cat_mod, "default_friction_for_symbol", lambda _s: {"spread_pips": 0.1, "slippage_pips": 0.0})
    strat_bad = cat_mod.CryptoAsymmetricTrendStrategy(
        settings={"trading": {"edge_strategy": {"strategies": {"crypto_asymmetric_trend": {"atr_tp_mult": 0.0}}}}}
    )
    monkeypatch.setattr(strat_bad, "get_historical_candles", AsyncMock(return_value=_d1_bars(110, now, up_closes)))
    assert (await strat_bad.evaluate(None, "BTCUSD", as_of=now)).valid is False


@pytest.mark.asyncio
async def test_fx_yield_carry_jpy_all_guards(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc)
    strat = fyc_mod.FxYieldCarryJpyStrategy(settings={})

    def _yields(latest: date, vals: list[float], add_nan: bool = False) -> list[dict]:
        rows = [
            {"date": (latest - timedelta(days=len(vals) - 1 - i)).isoformat(), "yield_percent": v}
            for i, v in enumerate(vals)
        ]
        if add_nan:
            rows.append({"date": latest.isoformat(), "yield_percent": float("nan")})
            rows.insert(0, {"date": (latest - timedelta(days=90)).isoformat(), "yield_percent": float("nan")})
        return rows

    # Stale yield date (111)
    stale_y = _yields(date(2026, 7, 1), [4.0] * 50)
    monkeypatch.setattr(
        fyc_mod, "get_macro_data_port", lambda _s: SimpleNamespace(get_treasury_yields=AsyncMock(return_value=stale_y))
    )
    assert (await strat.evaluate(None, "USDJPY", as_of=now)).valid is False

    # Insufficient bars (117) and non-finite NaN yield filtered (102->94)
    fresh_down_y = _yields(date(2026, 8, 10), [4.5] * 49 + [3.8], add_nan=True)
    crisis_vix = [
        {"date": (date(2026, 8, 10) - timedelta(days=i)).isoformat(), "close": 26.0 if i == 0 else 24.0}
        for i in range(7)
    ]
    monkeypatch.setattr(
        fyc_mod,
        "get_macro_data_port",
        lambda _s: SimpleNamespace(
            get_treasury_yields=AsyncMock(return_value=fresh_down_y),
            get_vix_series=AsyncMock(return_value=crisis_vix),
        ),
    )
    monkeypatch.setattr(strat, "get_historical_candles", AsyncMock(return_value=_d1_bars(20, now, [150.0] * 20)))
    assert (await strat.evaluate(None, "USDJPY", as_of=now)).valid is False

    # Non-positive close (121)
    monkeypatch.setattr(
        strat, "get_historical_candles", AsyncMock(return_value=_d1_bars(70, now, [150.0] * 69 + [0.0]))
    )
    assert (await strat.evaluate(None, "USDJPY", as_of=now)).valid is False

    # No carry-momentum alignment (132)
    monkeypatch.setattr(strat, "get_historical_candles", AsyncMock(return_value=_d1_bars(70, now, [150.0] * 70)))
    assert (await strat.evaluate(None, "USDJPY", as_of=now)).valid is False

    # Sell direction with zero ATR (136) then valid sell signal (129-130, 145-146)
    down_px = [160.0 - i * 0.25 for i in range(70)]
    monkeypatch.setattr(strat, "get_historical_candles", AsyncMock(return_value=_d1_bars(70, now, down_px, spread=0.0)))
    monkeypatch.setattr(fyc_mod.EdgeStrategy, "compute_atr", staticmethod(lambda *_a, **_k: 0.0))
    assert (await strat.evaluate(None, "USDJPY", as_of=now)).valid is False

    monkeypatch.setattr(fyc_mod.EdgeStrategy, "compute_atr", staticmethod(lambda *_a, **_k: 1.0))
    sig_sell = await strat.evaluate(None, "USDJPY", as_of=now)
    assert sig_sell.valid is True and sig_sell.direction == "sell"
