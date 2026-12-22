"""Unit tests closing edge/fallback coverage gaps in strategies, calculators, and memory clustering."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.analysis.calculators.macro_regime_grounding import _extract_finite_series
from monika.application.analysis.memory import lesson_consolidator as lc
from monika.application.analysis.strategies.base_strategy import CandleDict, EdgeStrategy
from monika.application.analysis.strategies.crypto_asymmetric_trend import CryptoAsymmetricTrendStrategy
from monika.application.analysis.strategies.equity_gap_fade_bear_short import EquityGapFadeBearShortStrategy
from monika.application.analysis.strategies.fx_yield_carry_jpy import FxYieldCarryJpyStrategy, _normalize_yield_date
from monika.application.analysis.strategies.london_gold_breakout import LondonGoldBreakoutStrategy
from monika.application.analysis.strategies.metals_donchian_trend import check_h4_donchian_breakout


def _make_d1_bars(
    n: int, base_dt: datetime, *, close_val: float = 100.0, high_off: float = 2.0, low_off: float = 2.0
) -> list[CandleDict]:
    return [
        CandleDict(
            timestamp=base_dt - timedelta(days=n - i),
            open=close_val,
            high=close_val + high_off,
            low=close_val - low_off,
            close=close_val,
            volume=1000.0,
        )
        for i in range(n)
    ]


@pytest.mark.asyncio
async def test_equity_gap_fade_bear_short_edge_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    s_off = EquityGapFadeBearShortStrategy(
        settings={"trading": {"edge_strategy": {"strategies": {"equity_gap_fade_bear_short": {"enabled": False}}}}}
    )
    assert s_off.is_enabled("#AAPL") is False
    s_ai = EquityGapFadeBearShortStrategy(settings={"trading": {"decision_mode": "ai_only"}})
    assert s_ai.is_enabled("#AAPL") is False

    s = EquityGapFadeBearShortStrategy(
        settings={
            "trading": {"quant_universe": ["#MSFT"]},
            "strategies": {"equity_gap_fade_bear_short": {"enabled": True}},
        }
    )
    mon_open = datetime(2026, 8, 10, 13, 35, tzinfo=timezone.utc)  # Mon 09:35 ET
    assert (await s.evaluate(None, "EURUSD", as_of=mon_open)).valid is False
    assert (await s.evaluate(None, "#AAPL", as_of=mon_open)).valid is False

    s_all = EquityGapFadeBearShortStrategy(
        settings={"trading": {"edge_strategy": {"strategies": {"equity_gap_fade_bear_short": {"enabled": True}}}}}
    )
    sat = datetime(2026, 8, 8, 13, 35, tzinfo=timezone.utc)
    assert (await s_all.evaluate(None, "#AAPL", as_of=sat)).valid is False
    late = datetime(2026, 8, 10, 16, 0, tzinfo=timezone.utc)
    assert (await s_all.evaluate(None, "#AAPL", as_of=late)).valid is False

    # Insufficient history
    monkeypatch.setattr(s_all, "get_historical_candles", AsyncMock(return_value=_make_d1_bars(10, mon_open)))
    assert (await s_all.evaluate(None, "#AAPL", as_of=mon_open)).valid is False

    # Non-positive close
    bad_bars = _make_d1_bars(210, mon_open, close_val=100.0)
    bad_bars[-1]["close"] = -1.0
    monkeypatch.setattr(s_all, "get_historical_candles", AsyncMock(return_value=bad_bars))
    assert (await s_all.evaluate(None, "#AAPL", as_of=mon_open)).valid is False

    # Below min_price_usd
    low_bars = _make_d1_bars(210, mon_open, close_val=2.0, high_off=0.5, low_off=0.5)
    monkeypatch.setattr(s_all, "get_historical_candles", AsyncMock(return_value=low_bars))
    assert (await s_all.evaluate(None, "#AAPL", as_of=mon_open)).valid is False

    # >= SMA200 (not bearish)
    bull_bars = _make_d1_bars(210, mon_open, close_val=100.0)
    bull_bars[-1]["close"] = 120.0
    monkeypatch.setattr(s_all, "get_historical_candles", AsyncMock(return_value=bull_bars))
    assert (await s_all.evaluate(None, "#AAPL", as_of=mon_open)).valid is False

    # Zero ATR14 & low ATR%
    flat_bars = _make_d1_bars(210, mon_open, close_val=100.0, high_off=0.0, low_off=0.0)
    flat_bars[-1]["close"] = 80.0
    monkeypatch.setattr(s_all, "get_historical_candles", AsyncMock(return_value=flat_bars))
    assert (await s_all.evaluate(None, "#AAPL", as_of=mon_open)).valid is False

    low_atr_bars = _make_d1_bars(210, mon_open, close_val=100.0, high_off=0.5, low_off=0.5)
    low_atr_bars[-1]["close"] = 95.0
    monkeypatch.setattr(s_all, "get_historical_candles", AsyncMock(return_value=low_atr_bars))
    assert (await s_all.evaluate(None, "#AAPL", as_of=mon_open)).valid is False

    # Valid bearish setup with today_bar open missing -> fail-closed genuine_open check
    bear_bars = _make_d1_bars(210, mon_open, close_val=100.0, high_off=4.0, low_off=4.0)
    bear_bars[-1]["close"] = 90.0
    bear_bars[-1]["high"] = 94.0
    bear_bars[-1]["low"] = 86.0
    monkeypatch.setattr(s_all, "get_historical_candles", AsyncMock(return_value=bear_bars))
    assert (await s_all.evaluate(None, "#AAPL", as_of=mon_open)).valid is False

    # Gap out of bounds + spread ratio exceeded (both PIT and live)
    today_small_gap = CandleDict(timestamp=mon_open, open=90.5, high=91.0, low=90.0, close=90.5, volume=100.0)
    monkeypatch.setattr(s_all, "get_historical_candles", AsyncMock(return_value=bear_bars + [today_small_gap]))
    assert (await s_all.evaluate(None, "#AAPL", as_of=mon_open)).valid is False

    today_ok_gap = CandleDict(timestamp=mon_open, open=100.0, high=101.0, low=99.0, close=100.0, volume=100.0)
    monkeypatch.setattr(s_all, "get_historical_candles", AsyncMock(return_value=bear_bars + [today_ok_gap]))
    from monika.application.analysis.strategies import equity_gap_fade_bear_short as egf_mod

    monkeypatch.setattr(egf_mod, "get_instrument_spec", lambda _sym: None)
    assert (await s_all.evaluate(None, "#AAPL", as_of=mon_open)).valid is False

    monkeypatch.setattr(egf_mod, "get_instrument_spec", lambda _sym: SimpleNamespace(pip_size=0.01, digits=2))
    monkeypatch.setattr(egf_mod, "default_friction_for_symbol", lambda _sym: {"spread_pips": 999.0})
    assert (await s_all.evaluate(None, "#AAPL", as_of=mon_open)).valid is False

    # Valid PIT signal (3-5D SMA5 bear swing short) and invalid SL/TP geometry
    spx_flat = _make_d1_bars(30, mon_open, close_val=5000.0, high_off=25.0, low_off=25.0)
    spx_today = CandleDict(timestamp=mon_open, open=5000.0, high=5010.0, low=4990.0, close=5000.0, volume=100.0)
    vix_ok = [{"date": "2026-08-10", "close": 22.0}, {"date": "2026-08-07", "close": 22.0}]

    async def _candles_for_sym(_sess: object, sym: str, *_a: object, **_k: object) -> list[CandleDict]:
        if sym == "US500":
            return spx_flat + [spx_today]
        return bear_bars + [today_ok_gap]

    monkeypatch.setattr(s_all, "get_historical_candles", _candles_for_sym)
    monkeypatch.setattr(
        egf_mod, "get_macro_data_port", lambda _s: SimpleNamespace(get_vix_series=AsyncMock(return_value=vix_ok))
    )
    monkeypatch.setattr(egf_mod, "default_friction_for_symbol", lambda _sym: {"spread_pips": 1.0})
    sig_ok = await s_all.evaluate(None, "#AAPL", as_of=mon_open)
    assert sig_ok.valid is True
    assert sig_ok.exit_style == "equity_sma5_d1"
    s_bad_geom = EquityGapFadeBearShortStrategy(
        settings={"trading": {"edge_strategy": {"strategies": {"equity_gap_fade_bear_short": {"atr_sl_mult": 0.0}}}}}
    )
    monkeypatch.setattr(s_bad_geom, "get_historical_candles", _candles_for_sym)
    assert (await s_bad_geom.evaluate(None, "#AAPL", as_of=mon_open)).valid is False

    # ai_only mode disables strategy when cfg has no explicit enabled key (L53-55)
    s_ai = EquityGapFadeBearShortStrategy(settings={"trading": {"decision_mode": "ai_only"}})
    assert s_ai.is_enabled("#AAPL") is False
    assert EquityGapFadeBearShortStrategy(settings={}).is_enabled("#AAPL") is True

    # Future bar date exercises L109->105 and quant_universe match exercises L86->91
    future_bar = CandleDict(
        timestamp=mon_open + timedelta(days=5), open=100.0, high=101.0, low=99.0, close=100.0, volume=100.0
    )
    s_qu = EquityGapFadeBearShortStrategy(settings={"trading": {"quant_universe": ["#AAPL"]}})
    monkeypatch.setattr(s_qu, "get_historical_candles", AsyncMock(return_value=bear_bars + [future_bar]))
    assert (await s_qu.evaluate(None, "#AAPL", as_of=mon_open)).valid is False

    monkeypatch.setattr(egf_mod, "_resolve_live_open_quote", lambda *_a, **_k: (100.0, 5.0, True))
    monkeypatch.setattr(egf_mod.clock, "now", lambda: mon_open)
    assert (await s_all.evaluate(None, "#AAPL", as_of=None)).valid is False


@pytest.mark.asyncio
async def test_fx_yield_carry_crypto_metals_and_helpers(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _normalize_yield_date(date(2026, 6, 1)) == date(2026, 6, 1)
    assert _normalize_yield_date("2026-06-01T12:00:00Z") == date(2026, 6, 1)
    assert _normalize_yield_date("bad-date-xx") is None
    assert _normalize_yield_date(123) is None

    from monika.application.analysis.strategies import fx_yield_carry_jpy as fyc_mod

    fyc_off = FxYieldCarryJpyStrategy(
        settings={"trading": {"edge_strategy": {"strategies": {"fx_yield_carry_jpy": {"enabled": False}}}}}
    )
    assert fyc_off.is_enabled("USDJPY") is False
    fyc = FxYieldCarryJpyStrategy(settings={"strategies": {"fx_yield_carry_jpy": {"enabled": True}}})
    assert (await fyc.evaluate(None, "EURUSD")).valid is False

    monkeypatch.setattr(fyc_mod, "get_macro_data_port", lambda _sess: None)
    assert (await fyc.evaluate(None, "USDJPY")).valid is False

    fake_macro = SimpleNamespace(
        get_treasury_yields=AsyncMock(
            return_value=[
                "not_dict",
                {"date": None, "yield_pct": 4.0},
                {"date": "2026-06-01", "yield_pct": True},
                {"date": "2026-06-01", "yield_pct": 4.1},
                {"date": "2026-06-01", "yield_pct": 4.2},
            ]
        )
    )
    monkeypatch.setattr(fyc_mod, "get_macro_data_port", lambda _sess: fake_macro)
    assert (await fyc.evaluate(None, "USDJPY")).valid is False

    # Crypto disabled + non-universe
    cat_off = CryptoAsymmetricTrendStrategy(
        settings={"trading": {"edge_strategy": {"strategies": {"crypto_asymmetric_trend": {"enabled": False}}}}}
    )
    assert cat_off.is_enabled("BTCUSD") is False
    cat = CryptoAsymmetricTrendStrategy(settings={"strategies": {"crypto_asymmetric_trend": {"enabled": True}}})
    assert (await cat.evaluate(None, "EURUSD")).valid is False

    # Metals check_h4_donchian_breakout short history
    assert check_h4_donchian_breakout([], don_period=20, adx_min=20.0, er_min=0.2)[0] is False

    # LondonGold short H1 & base_strategy H1 bucket & _extract_finite_series
    assert EdgeStrategy._current_bucket_start(datetime(2026, 8, 10, 14, 37, 12, tzinfo=timezone.utc), "H1").minute == 0
    lgb = LondonGoldBreakoutStrategy(settings={"strategies": {"london_gold_breakout": {"enabled": True}}})
    monkeypatch.setattr(lgb, "_check_causal_d1_regime", AsyncMock(return_value=(True, "bull", {})))
    monkeypatch.setattr(lgb, "get_historical_candles", AsyncMock(return_value=[]))
    assert (await lgb.evaluate(None, "XAUUSD", as_of=datetime(2026, 8, 10, 8, 30, tzinfo=timezone.utc))).valid is False

    assert _extract_finite_series("not_a_list", ["val"]) == []
    assert _extract_finite_series(["bad", {"val": True}, {"val": "nope"}, {"val": 2.5}, {"val": 1.5}], ["val"]) == [
        2.5,
        1.5,
    ]

    # Pure-Python lesson_consolidator clustering fallback
    monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
    assert lc._overlap_similarity(set(), {"a"}) == 0.0
    clusters = lc.cluster_lessons_semantically(
        [
            "avoid chasing extended breakout entries during low volume",
            "avoid chasing extended breakout entries during thin volume",
            "unrelated bond yield curve inversion note",
        ],
        similarity_threshold=0.4,
        min_cluster_size=2,
    )
    assert len(clusters) == 2 and clusters[0]["frequency"] == 2 and clusters[1]["frequency"] == 1
