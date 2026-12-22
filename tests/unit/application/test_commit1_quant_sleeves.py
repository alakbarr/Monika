"""Commit 1 unit tests: 8 upgraded quant sleeves, multi-ccy calendar blackout, and _edge_runner_phases."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.analysis.strategies import (
    crypto_asymmetric_trend as cat_mod,
    equity_gap_fade_bear_short as egf_mod,
    equity_intraday_gap_fade as s5_mod,
    fx_yield_carry_jpy as fyc_mod,
    index_ibs_pullback as s2_mod,
    london_gold_breakout as s4_mod,
    metals_donchian_trend as s3_mod,
)
from monika.application.analysis.strategies.base_strategy import CandleDict, EdgeSignal
from monika.application.scheduler import _edge_calendar_and_expiry as cal_mod
from monika.application.scheduler import _edge_runner_phases as phases_mod
from monika.application.scheduler._edge_strategy_evaluators import arbitrate_and_route_candidates


def _bars_d1(n: int, end_dt: datetime, closes: list[float], spread: float = 2.0) -> list[CandleDict]:
    return [
        CandleDict(
            timestamp=end_dt - timedelta(days=n - i),
            open=closes[i],
            high=closes[i] + spread,
            low=max(0.01, closes[i] - spread),
            close=closes[i],
            volume=1000.0,
        )
        for i in range(n)
    ]


def _yield_rows(latest: date, vals: list[float]) -> list[dict[str, object]]:
    return [
        {"date": (latest - timedelta(days=len(vals) - 1 - i)).isoformat(), "yield_percent": v}
        for i, v in enumerate(vals)
    ]


def _vix_rows(latest: date, closes: list[float], *, newest_first: bool = True) -> list[dict[str, object]]:
    rows = [{"date": (latest - timedelta(days=i)).isoformat(), "close": c} for i, c in enumerate(closes)]
    return rows if newest_first else list(reversed(rows))


def _dxy_rows(latest: date, closes: list[float]) -> list[dict[str, object]]:
    return [{"date": (latest - timedelta(days=i)).isoformat(), "close": c} for i, c in enumerate(closes)]


@pytest.mark.asyncio
async def test_e5_fx_yield_carry_jpy_spread_alignment_and_vix_brake(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc)
    today = now.date()
    strat = fyc_mod.FxYieldCarryJpyStrategy(settings={})
    assert strat.atr_tp_mult == 4.5
    assert strat.trail_mult == 2.4
    assert strat.trail_trigger_r == 1.6

    # Helper edge cases
    assert fyc_mod._parse_finite_float(True) is None
    assert fyc_mod._parse_finite_float("bad") is None
    assert fyc_mod._extract_date_value_map([SimpleNamespace(date=today, yield_percent=1.2)]) == {today: 1.2}
    assert fyc_mod._align_us_minus_jp_spread({today: 4.0}, {}) == []
    assert fyc_mod._align_us_minus_jp_spread({today: 4.0}, {today - timedelta(days=20): 1.0}) == []

    # US10Y-JP10Y aligned buy signal via macro_port.get_bond_yields (VIX < 20, 5d_chg < 0.12)
    us_rows = _yield_rows(today, [4.0] * 49 + [4.6])
    jp_rows = _yield_rows(today, [1.0] * 50)
    up_bars = _bars_d1(70, now, [145.0 + i * 0.25 for i in range(70)], spread=0.5)
    vix_calm_asc = _vix_rows(today, [16.0, 16.2, 16.4, 16.5, 16.6, 16.8, 17.0], newest_first=False)
    macro_ok = SimpleNamespace(
        get_treasury_yields=AsyncMock(return_value=us_rows),
        get_bond_yields=AsyncMock(return_value=jp_rows),
        get_vix_series=AsyncMock(return_value=vix_calm_asc),
    )
    monkeypatch.setattr(fyc_mod, "get_macro_data_port", lambda _s: macro_ok)
    monkeypatch.setattr(strat, "get_historical_candles", AsyncMock(return_value=up_bars))
    sig_buy = await strat.evaluate(None, "USDJPY", as_of=now)
    assert sig_buy.valid is True and sig_buy.direction == "buy"
    assert sig_buy.meta["yield_basis"] == "us10y_minus_jp10y"
    assert sig_buy.meta["regime"] == "carry_risk_on"
    assert sig_buy.meta["trailing_override"]["allow_breakeven"] is False
    assert sig_buy.meta["trailing_override"]["trail_trigger_r"] == 1.6

    # VIX >= 20 blocks LONG carry
    macro_high_vix = SimpleNamespace(
        get_treasury_yields=AsyncMock(return_value=us_rows),
        get_bond_yields=AsyncMock(return_value=jp_rows),
        get_vix_series=AsyncMock(return_value=_vix_rows(today, [21.0] * 7)),
    )
    monkeypatch.setattr(fyc_mod, "get_macro_data_port", lambda _s: macro_high_vix)
    assert (await strat.evaluate(None, "USDJPY", as_of=now)).valid is False

    # VIX stale / insufficient / empty / missing method branches
    for bad_vix in (
        [{"date": "2026-07-01", "close": 16.0}],
        _vix_rows(today, [16.0, 16.1, 16.2]),
        ["not-a-dict", {"date": today.isoformat(), "close": -1.0}],
    ):
        macro_bv = SimpleNamespace(
            get_treasury_yields=AsyncMock(return_value=us_rows),
            get_bond_yields=AsyncMock(return_value=[]),
            get_vix_series=AsyncMock(return_value=bad_vix),
        )
        monkeypatch.setattr(fyc_mod, "get_macro_data_port", lambda _s: macro_bv)
        assert (await strat.evaluate(None, "USDJPY", as_of=now)).valid is False

    # get_bond_yields raises -> fallback to US10Y; session ToolMarketStorePort lookup path
    macro_no_vix_method = SimpleNamespace(
        get_treasury_yields=AsyncMock(return_value=us_rows),
        get_bond_yields=AsyncMock(return_value=[]),
    )
    monkeypatch.setattr(fyc_mod, "get_macro_data_port", lambda _s: macro_no_vix_method)
    assert (await strat.evaluate(None, "USDJPY", as_of=now)).valid is False

    # VIX rows without date still compute 5d change
    macro_nodate_vix = SimpleNamespace(
        get_treasury_yields=AsyncMock(return_value=us_rows),
        get_bond_yields=AsyncMock(return_value=[]),
        get_vix_series=AsyncMock(return_value=[{"close": 15.0} for _ in range(7)]),
    )
    monkeypatch.setattr(fyc_mod, "get_macro_data_port", lambda _s: macro_nodate_vix)
    assert (await strat.evaluate(None, "USDJPY", as_of=now)).valid is True

    macro_err_jp = SimpleNamespace(
        get_treasury_yields=AsyncMock(return_value=us_rows),
        get_bond_yields=AsyncMock(side_effect=RuntimeError("boom")),
        get_vix_series=AsyncMock(return_value=_vix_rows(today, [15.0] * 7)),
    )
    monkeypatch.setattr(fyc_mod, "get_macro_data_port", lambda _s: macro_err_jp)
    sig_fb = await strat.evaluate(None, "USDJPY", as_of=now)
    assert sig_fb.valid is True and sig_fb.meta["yield_basis"] == "us10y_fallback"

    fake_store = SimpleNamespace(
        list_bond_yields=AsyncMock(
            return_value=[SimpleNamespace(date=today - timedelta(days=i), yield_percent=1.0) for i in range(50)]
        )
    )
    macro_no_gb = SimpleNamespace(
        get_treasury_yields=AsyncMock(return_value=us_rows),
        get_vix_series=AsyncMock(return_value=_vix_rows(today, [15.0] * 7)),
    )
    monkeypatch.setattr(fyc_mod, "get_macro_data_port", lambda _s: macro_no_gb)
    monkeypatch.setattr(fyc_mod, "resolve_port", lambda *_a, **_k: fake_store)
    sig_store = await strat.evaluate(object(), "USDJPY", as_of=now)
    assert sig_store.valid is True and sig_store.meta["yield_basis"] == "us10y_minus_jp10y"

    monkeypatch.setattr(fyc_mod, "resolve_port", MagicMock(side_effect=LookupError("missing")))
    sig_no_store = await strat.evaluate(object(), "USDJPY", as_of=now)
    assert sig_no_store.valid is True and sig_no_store.meta["yield_basis"] == "us10y_fallback"

    # VIX filter disabled allows buy without VIX series
    strat_nv = fyc_mod.FxYieldCarryJpyStrategy(
        settings={"trading": {"edge_strategy": {"strategies": {"fx_yield_carry_jpy": {"require_vix_filter": False}}}}}
    )
    monkeypatch.setattr(strat_nv, "get_historical_candles", AsyncMock(return_value=up_bars))
    sig_nv = await strat_nv.evaluate(None, "USDJPY", as_of=now)
    assert sig_nv.valid is True


@pytest.mark.asyncio
async def test_e3_crypto_asymmetric_trend_sma200_vix_dxy(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc)
    today = now.date()
    strat = cat_mod.CryptoAsymmetricTrendStrategy(settings={})
    assert strat.min_d1_bars == 205
    assert strat.trail_trigger_r == 1.8

    # Insufficient (<205)
    monkeypatch.setattr(
        strat, "get_historical_candles", AsyncMock(return_value=_bars_d1(160, now, [100.0 + i for i in range(160)]))
    )
    assert (await strat.evaluate(None, "BTCUSD", as_of=now)).valid is False

    # Close <= SMA200
    below_sma = [200.0] * 180 + [100.0] * 30
    monkeypatch.setattr(strat, "get_historical_candles", AsyncMock(return_value=_bars_d1(210, now, below_sma)))
    assert (await strat.evaluate(None, "BTCUSD", as_of=now)).valid is False

    # Secular bull with VIX=20, DXY/SMA50=1.0 passes; VIX=30 fails
    up_closes = [60000.0 + i * 100.0 + (200.0 if i % 2 == 0 else -50.0) for i in range(210)]
    monkeypatch.setattr(
        strat, "get_historical_candles", AsyncMock(return_value=_bars_d1(210, now, up_closes, spread=500.0))
    )
    monkeypatch.setattr(
        cat_mod,
        "get_macro_data_port",
        lambda _s: SimpleNamespace(
            get_vix_series=AsyncMock(return_value=_vix_rows(today, [20.0] * 5)),
            get_latest_dxy=AsyncMock(return_value=_dxy_rows(today, [100.0] * 55)),
        ),
    )
    sig_ok = await strat.evaluate(None, "BTCUSD", as_of=now)
    assert sig_ok.valid is True and sig_ok.meta["regime"] == "crypto_secular_bull"
    assert sig_ok.meta["trailing_override"]["allow_breakeven"] is False
    assert sig_ok.meta["trailing_override"]["trail_trigger_r"] == 1.8

    # require_macro_filter=False bypasses macro gate cleanly
    strat_nomac = cat_mod.CryptoAsymmetricTrendStrategy(
        settings={
            "trading": {"edge_strategy": {"strategies": {"crypto_asymmetric_trend": {"require_macro_filter": False}}}}
        }
    )
    monkeypatch.setattr(
        strat_nomac, "get_historical_candles", AsyncMock(return_value=_bars_d1(210, now, up_closes, spread=500.0))
    )
    assert (await strat_nomac.evaluate(None, "BTCUSD", as_of=now)).valid is True

    monkeypatch.setattr(
        cat_mod,
        "get_macro_data_port",
        lambda _s: SimpleNamespace(
            get_vix_series=AsyncMock(return_value=_vix_rows(today, [30.0] * 5)),
            get_latest_dxy=AsyncMock(return_value=_dxy_rows(today, [100.0] * 55)),
        ),
    )
    assert (await strat.evaluate(None, "BTCUSD", as_of=now)).valid is False


@pytest.mark.asyncio
async def test_e8_bear_swing_short_guards(monkeypatch: pytest.MonkeyPatch) -> None:
    mon_open = datetime(2026, 8, 10, 13, 35, tzinfo=timezone.utc)
    strat = egf_mod.EquityGapFadeBearShortStrategy(settings={})
    assert strat.atr_sl_mult == 2.5
    assert strat.atr_tp_mult == 4.0
    assert strat.max_open_gap_atr == 1.75
    assert strat.max_hold_trading_days == 5

    # Close < SMA200 but >= SMA50 -> rejected
    bars_above_50 = _bars_d1(210, mon_open, [200.0] * 160 + [100.0] * 49 + [120.0], spread=4.0)
    monkeypatch.setattr(strat, "get_historical_candles", AsyncMock(return_value=bars_above_50))
    assert (await strat.evaluate(None, "#AAPL", as_of=mon_open)).valid is False

    # High vol_shock -> rejected
    bear_bars = _bars_d1(210, mon_open, [120.0] * 160 + [100.0] * 49 + [90.0], spread=4.0)
    bear_bars[-3]["high"] = 200.0
    monkeypatch.setattr(strat, "get_historical_candles", AsyncMock(return_value=bear_bars))
    assert (await strat.evaluate(None, "#AAPL", as_of=mon_open)).valid is False

    # SPX missing / invalid / high gap / VIX missing / VIX 1d drop
    good_bear = _bars_d1(210, mon_open, [120.0] * 160 + [100.0] * 49 + [90.0], spread=4.0)
    today_eq = CandleDict(timestamp=mon_open, open=100.0, high=101.0, low=99.0, close=100.0, volume=100.0)
    spx_base = _bars_d1(30, mon_open, [5000.0] * 30, spread=25.0)
    spx_bad_gap = CandleDict(timestamp=mon_open, open=5050.0, high=5055.0, low=5045.0, close=5050.0, volume=100.0)
    spx_ok_gap = CandleDict(timestamp=mon_open, open=5000.0, high=5005.0, low=4995.0, close=5000.0, volume=100.0)
    monkeypatch.setattr(egf_mod, "get_instrument_spec", lambda _s: SimpleNamespace(pip_size=0.01, digits=2))
    monkeypatch.setattr(egf_mod, "default_friction_for_symbol", lambda _s: {"spread_pips": 1.0})

    for spx_ret in ([], _bars_d1(20, mon_open, [5000.0] * 20, spread=0.0), spx_base, spx_base + [spx_bad_gap]):

        async def _c(
            _s: object, sym: str, *_a: object, _r: list[CandleDict] = spx_ret, **_k: object
        ) -> list[CandleDict]:
            return _r if sym == "US500" else good_bear + [today_eq]

        monkeypatch.setattr(strat, "get_historical_candles", _c)
        assert (await strat.evaluate(None, "#AAPL", as_of=mon_open)).valid is False

    async def _c_ok(_s: object, sym: str, *_a: object, **_k: object) -> list[CandleDict]:
        return spx_base + [spx_ok_gap] if sym == "US500" else good_bear + [today_eq]

    monkeypatch.setattr(strat, "get_historical_candles", _c_ok)
    for mp in (
        None,
        SimpleNamespace(),
        SimpleNamespace(get_vix_series=AsyncMock(return_value=[{"date": "2026-08-10", "close": 20.0}])),
        SimpleNamespace(
            get_vix_series=AsyncMock(
                return_value=[{"date": "2026-08-10", "close": 18.0}, {"date": "2026-08-07", "close": 22.0}]
            )
        ),
    ):
        monkeypatch.setattr(egf_mod, "get_macro_data_port", lambda _s, _mp=mp: _mp)
        assert (await strat.evaluate(None, "#AAPL", as_of=mon_open)).valid is False

    # require_macro_filter=False skips SPX and VIX checks
    strat_nomac = egf_mod.EquityGapFadeBearShortStrategy(
        settings={
            "trading": {
                "edge_strategy": {"strategies": {"equity_gap_fade_bear_short": {"require_macro_filter": False}}}
            }
        }
    )
    monkeypatch.setattr(strat_nomac, "get_historical_candles", _c_ok)
    assert (await strat_nomac.evaluate(None, "#AAPL", as_of=mon_open)).valid is True

    monkeypatch.setattr(
        egf_mod,
        "get_macro_data_port",
        lambda _s: SimpleNamespace(
            get_vix_series=AsyncMock(
                return_value=[{"date": "2026-08-10", "close": 22.0}, {"date": "2026-08-07", "close": 22.0}]
            )
        ),
    )
    sig_ok = await strat.evaluate(None, "#AAPL", as_of=mon_open)
    assert sig_ok.valid is True
    assert sig_ok.force_session_close is False
    assert sig_ok.max_hold_minutes == 5 * 1440
    assert sig_ok.meta["trailing_override"]["mode"] == "equity_sma5_d1"


@pytest.mark.asyncio
async def test_s4_london_gold_dxy_filter_and_s5_s2_s3_upgrades(monkeypatch: pytest.MonkeyPatch) -> None:
    utc_08 = datetime(2026, 6, 10, 8, 0, tzinfo=timezone.utc)
    strat = s4_mod.LondonGoldBreakoutStrategy({})
    # DXY insufficient
    monkeypatch.setattr(
        s4_mod,
        "get_macro_data_port",
        lambda _s: SimpleNamespace(get_latest_dxy=AsyncMock(return_value=_dxy_rows(utc_08.date(), [100.0] * 10))),
    )
    assert (await strat._check_dxy_regime(None, "buy", utc_08))[0] is False
    # DXY too strong blocks BUY
    monkeypatch.setattr(
        s4_mod,
        "get_macro_data_port",
        lambda _s: SimpleNamespace(
            get_latest_dxy=AsyncMock(return_value=_dxy_rows(utc_08.date(), [105.0] + [100.0] * 54))
        ),
    )
    assert (await strat._check_dxy_regime(None, "buy", utc_08))[0] is False
    # DXY too weak blocks SELL
    monkeypatch.setattr(
        s4_mod,
        "get_macro_data_port",
        lambda _s: SimpleNamespace(
            get_latest_dxy=AsyncMock(return_value=_dxy_rows(utc_08.date(), [95.0] + [100.0] * 54))
        ),
    )
    assert (await strat._check_dxy_regime(None, "sell", utc_08))[0] is False
    # Disabled DXY filter passes
    strat_no_dxy = s4_mod.LondonGoldBreakoutStrategy(
        {"trading": {"edge_strategy": {"strategies": {"london_gold_breakout": {"require_dxy_filter": False}}}}}
    )
    assert (await strat_no_dxy._check_dxy_regime(None, "buy", utc_08))[0] is True

    # S4 evaluate() returns dxy_regime_filtered when DXY blocks BUY breakout
    d1_good = _bars_d1(20, utc_08, [2500.0] * 20, spread=25.0)
    day0 = utc_08.replace(hour=0, minute=0, second=0, microsecond=0)
    h1_brk = (
        [
            {
                "timestamp": day0 - timedelta(hours=24 - h),
                "open": 2500.0,
                "high": 2505.0,
                "low": 2495.0,
                "close": 2501.0,
            }
            for h in range(24)
        ]
        + [
            {"timestamp": day0 + timedelta(hours=h), "open": 2501.0, "high": 2506.0, "low": 2496.0, "close": 2502.0}
            for h in range(1, 6)
        ]
        + [{"timestamp": day0 + timedelta(hours=7), "open": 2504.0, "high": 2525.0, "low": 2503.0, "close": 2522.0}]
    )
    monkeypatch.setattr(strat, "get_historical_candles", AsyncMock(side_effect=[d1_good, h1_brk]))
    monkeypatch.setattr(
        s4_mod,
        "get_macro_data_port",
        lambda _s: SimpleNamespace(
            get_latest_dxy=AsyncMock(return_value=_dxy_rows(utc_08.date(), [105.0] + [100.0] * 54))
        ),
    )
    sig_dxy_blk = await strat.evaluate(None, "XAUUSD", as_of=utc_08)
    assert sig_dxy_blk.valid is False and "dxy_regime_filtered" in sig_dxy_blk.tags

    # S5 defaults check + vol_shock gate
    s5 = s5_mod.EquityIntradayGapFadeStrategy({})
    assert s5.atr_sl_mult == 1.6
    assert s5.atr_tp_mult == 2.4
    assert s5.min_open_gap_atr == -2.00
    assert s5.max_open_gap_atr == -0.75
    assert s5.max_vol_shock == 1.70
    mon_open = datetime(2026, 8, 10, 13, 35, tzinfo=timezone.utc)
    spx_bull = _bars_d1(225, mon_open, [4000.0 + i * 5.0 for i in range(225)], spread=25.0)
    spx_today = CandleDict(timestamp=mon_open, open=5120.0, high=5130.0, low=5110.0, close=5120.0, volume=100.0)
    eq_shock = _bars_d1(170, mon_open, [100.0 + i * 0.2 for i in range(170)], spread=2.0)
    eq_shock[-3]["high"] = 200.0

    async def _s5_bars(_s: object, sym: str, *_a: object, **_k: object) -> list[CandleDict]:
        return spx_bull + [spx_today] if sym == "US500" else eq_shock

    monkeypatch.setattr(s5, "get_historical_candles", _s5_bars)
    sig_s5_shock = await s5.evaluate(None, "#AAPL", as_of=mon_open)
    assert sig_s5_shock.valid is False and "vol_shock" in sig_s5_shock.rationale

    # S2 & S3 strategy metadata sanity
    assert s2_mod.IndexIbsPullbackStrategy.strategy_id == "index_ibs_pullback"
    assert s3_mod.MetalsDonchianTrendStrategy.strategy_id == "metals_donchian_trend"


@pytest.mark.asyncio
async def test_multi_ccy_calendar_blackout_and_edge_runner_phases() -> None:
    now = datetime(2026, 11, 18, 14, 0, tzinfo=timezone.utc)
    seen_currencies: list[list[str]] = []

    async def _fake_cal(**kwargs: object) -> list[dict[str, object]]:
        ccys = kwargs.get("currencies")
        if isinstance(ccys, list):
            seen_currencies.append(ccys)
        return [{"event_name": "BOJ Interest Rate Decision"}]

    port = SimpleNamespace(get_economic_calendar=AsyncMock(side_effect=_fake_cal))
    blk, reason = await cal_mod.check_deterministic_calendar_blackout(
        None,
        symbol="EURJPY",
        strategy_id="fx_yield_carry_jpy",
        now_utc=now,
        macro_port=port,
    )
    assert blk is True and "EUR/JPY" in reason and "BOJ" in reason
    assert seen_currencies == [["EUR", "JPY"]]

    # _edge_runner_phases helpers
    meta: dict[str, object] = {}
    assert phases_mod.attach_signal_regime(meta, {"regime": "TREND"}) == "TREND"
    assert meta["regime"] == "TREND"
    assert phases_mod.resolve_signal_regime({"regime": "CUSTOM"}, {"regime": "TREND"}) == "CUSTOM"
    assert phases_mod.resolve_signal_regime(None, None) == "UNKNOWN"

    s1 = EdgeSignal(strategy_id="connors_rsi2_equity", symbol="#AAPL", direction="buy", valid=True, confidence=0.8)
    s5 = EdgeSignal(strategy_id="equity_intraday_gap_fade", symbol="#AAPL", direction="buy", valid=True, confidence=0.9)
    e8 = EdgeSignal(
        strategy_id="equity_gap_fade_bear_short", symbol="#AAPL", direction="sell", valid=True, confidence=0.7
    )
    kept, conflict = phases_mod.partition_us_equity_conflicts([s1, e8])
    assert kept == [] and conflict == ["connors_rsi2_equity", "equity_gap_fade_bear_short"]
    dedup = phases_mod.filter_orthogonal_priority_dedup([s5, s1, s1])
    assert [s.strategy_id for s in dedup] == ["connors_rsi2_equity"]

    # Decay weight zero-total fallback + active/monitoring/decayed multipliers
    assert phases_mod.attach_signal_regime({"regime": "EXISTING"}, {"regime": "TREND"}) == "EXISTING"
    state_map = {"a": "active", "m": "monitoring", "d": "decayed"}
    decay_stub = SimpleNamespace(
        get_health=lambda sid: SimpleNamespace(state=SimpleNamespace(value=state_map.get(sid, "active")))
    )
    b1 = EdgeSignal(strategy_id="a", symbol="XAUUSD", direction="buy", valid=True, confidence=1.0)
    b2 = EdgeSignal(strategy_id="m", symbol="XAUUSD", direction="buy", valid=True, confidence=1.0)
    sl1 = EdgeSignal(strategy_id="d", symbol="XAUUSD", direction="sell", valid=True, confidence=1.0)
    wb_nz, ws_nz, rb_nz, rs_nz = phases_mod.compute_candidate_direction_weights(
        [b1, b2],
        [sl1],
        decay_stub,
        monitoring_states=("monitoring",),
        decayed_states=("decayed",),
        default_state="active",
    )
    assert wb_nz == pytest.approx(1.8) and ws_nz == pytest.approx(0.5)
    assert rb_nz + rs_nz == pytest.approx(1.0)

    wb, ws, rb, rs = phases_mod.compute_candidate_direction_weights(
        [],
        [],
        decay_stub,
        monitoring_states=("monitoring",),
        decayed_states=("decayed",),
        default_state="active",
    )
    assert (wb, ws, rb, rs) == (0.0, 0.0, 0.5, 0.5)

    # Confirm conflict path routes through arbitrate_and_route_candidates
    runner = SimpleNamespace(_signal_cooldowns={}, _materialize_and_route=AsyncMock())
    await arbitrate_and_route_candidates(runner, object(), "#AAPL", [s1, e8], 1000.0, None)
    runner._materialize_and_route.assert_not_awaited()


@pytest.mark.asyncio
async def test_london_gold_and_e8_fail_closed_on_non_positive_macro_denominators(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fail-closed division guards on non-positive DXY/SMA50 and VIX observations."""
    utc_08 = datetime(2026, 8, 10, 8, 0, tzinfo=timezone.utc)
    s4 = s4_mod.LondonGoldBreakoutStrategy(settings={})
    zero_dxy = [{"date": (utc_08 - timedelta(days=i)).isoformat(), "close": 0.0} for i in range(55)]
    monkeypatch.setattr(
        s4_mod, "get_macro_data_port", lambda _s: SimpleNamespace(get_latest_dxy=AsyncMock(return_value=zero_dxy))
    )
    ok_dxy, ratio_dxy, reason_dxy = await s4._check_dxy_regime(None, "buy", utc_08)
    assert ok_dxy is False and ratio_dxy is None and "Insufficient DXY" in reason_dxy

    zero_vix = [{"date": "2026-08-10", "close": 20.0}, {"date": "2026-08-07", "close": 0.0}]
    monkeypatch.setattr(
        egf_mod, "get_macro_data_port", lambda _s: SimpleNamespace(get_vix_series=AsyncMock(return_value=zero_vix))
    )
    ok_vix, chg_vix, reason_vix = await egf_mod._load_vix_1d_chg(None, utc_08)
    assert ok_vix is False and chg_vix == 0.0 and "Insufficient VIX" in reason_vix
    assert fyc_mod._normalize_yield_date(date(2026, 8, 10)) == date(2026, 8, 10)
