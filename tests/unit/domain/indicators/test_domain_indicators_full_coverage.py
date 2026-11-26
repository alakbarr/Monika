"""100% statement and branch coverage tests for core domain indicator modules."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import numpy as np
import pandas as pd
import polars as pl
import pytest

from monika.domain.indicators._classic_extended import (
    compute_cvd_series,
    compute_donchian_channels,
    compute_ichimoku_series,
    compute_keltner_channels,
    compute_obv,
    compute_supertrend,
    compute_vwap,
    compute_wma,
    detect_macd_divergence,
    detect_rsi_divergence,
)
from monika.domain.indicators.candlestick_patterns import (
    _trailing_trend_context,
    detect_candlestick_patterns,
)
from monika.domain.indicators.chart_patterns import (
    detect_double_tops_bottoms,
    detect_harmonic_patterns,
    detect_head_and_shoulders,
    find_swing_pivots,
    scan_all_chart_patterns,
)
from monika.domain.indicators.classic import (
    compute_adx,
    compute_atr,
    compute_bollinger_bands,
    compute_ichimoku,
    compute_lag1_autocorrelation,
    compute_macd,
    compute_moving_averages,
    compute_pivot_points,
    compute_rsi,
    compute_stochastic,
    compute_yang_zhang_volatility,
)
from monika.domain.indicators.polars_indicators import (
    _rsi_from_avgs,
    _sma_seeded_ema_np,
    _to_f64_numpy,
    compute_adx_polars,
    compute_atr_polars,
    compute_bollinger_bands_polars,
    compute_ema_polars,
    compute_macd_polars,
    compute_rsi_polars,
    compute_sma_polars,
    compute_stochastic_polars,
    compute_yang_zhang_polars,
)
from monika.domain.indicators.technical import (
    TechnicalIndicatorCalculator,
    _append_adx,
    _append_bollinger,
    _append_macd,
    _append_scalar_series,
    _append_stochastic,
)


def _sample_ohlcv_df(n: int = 80, start_price: float = 100.0, vol_val: float = 1000.0) -> pd.DataFrame:
    idx = pd.date_range("2026-01-01", periods=n, freq="1h", tz=timezone.utc)
    t = np.linspace(0.0, 4.0 * np.pi, n)
    close = start_price + 5.0 * np.sin(t) + np.linspace(0.0, 4.0, n)
    high = close + 1.5
    low = close - 1.5
    open_ = close - 0.3
    volume = np.full(n, vol_val, dtype=float)
    return pd.DataFrame(
        {"open": open_, "high": high, "low": low, "close": close, "volume": volume},
        index=idx,
    )


class _LenOnlyNonIterable:
    def __len__(self) -> int:
        return 3


class _CustomCandleSeq:
    def __init__(self, items: list[dict[str, object]]) -> None:
        self._items = items

    def __len__(self) -> int:
        return len(self._items)

    def __iter__(self):
        return iter(self._items)


# ---------------------------------------------------------------------------
# technical.py
# ---------------------------------------------------------------------------


def test_technical_append_helpers_empty_and_none() -> None:
    keys = [datetime(2026, 1, 1, tzinfo=timezone.utc)]
    result_map: dict[datetime, list[dict[str, object]]] = {keys[0]: []}
    empty_s = pd.Series(dtype=float)

    _append_scalar_series(result_map, keys, "S", None, 1, 2)
    _append_scalar_series(result_map, keys, "S", empty_s, 1, 2)
    _append_macd(result_map, keys, None, None, None, 1)
    _append_macd(result_map, keys, empty_s, None, None, 1)
    _append_bollinger(result_map, keys, None, None, None, None, None, 1)
    _append_bollinger(result_map, keys, empty_s, empty_s, empty_s, None, None, 1)
    _append_stochastic(result_map, keys, None, None, 1)
    _append_stochastic(result_map, keys, empty_s, None, 1)
    _append_adx(result_map, keys, 14, None, None, None, 1)
    _append_adx(result_map, keys, 14, empty_s, None, None, 1)

    assert result_map[keys[0]] == []


def test_technical_calculator_index_types_and_guards() -> None:
    calc = TechnicalIndicatorCalculator({"indicators": {"ma_periods": [10]}})
    none_val: Any = None
    assert calc._compute_all(none_val) == {}
    assert calc._compute_all(pd.DataFrame()) == {}
    assert calc._compute_all(pd.DataFrame({"close": [1.0, 2.0]})) == {}

    # Epoch float index with zero volume -> skips OBV branch
    df_epoch = _sample_ohlcv_df(n=60, vol_val=0.0)
    df_epoch.index = [1700000000.0 + i * 3600.0 for i in range(60)]
    res_epoch = calc._compute_all(df_epoch, is_final=True)
    assert len(res_epoch) == 60
    last_items = res_epoch[max(res_epoch.keys())]
    names = {item["name"] for item in last_items}
    assert "RSI_14" in names
    assert "OBV" not in names

    # ISO string index with > 100 bars and is_final=False
    df_str = _sample_ohlcv_df(n=110, vol_val=500.0)
    df_str.index = [(datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(hours=i)).isoformat() for i in range(110)]
    res_str = calc._compute_all(df_str, is_final=False)
    assert len(res_str) == 100
    last_str_names = {item["name"] for item in res_str[max(res_str.keys())]}
    assert "OBV" in last_str_names
    assert "AC1_20" in last_str_names

    # DatetimeIndex input hits Timestamp.to_pydatetime() branch
    res_dt = calc._compute_all(_sample_ohlcv_df(n=40), is_final=True)
    assert len(res_dt) == 40


# ---------------------------------------------------------------------------
# classic.py
# ---------------------------------------------------------------------------


def test_classic_short_and_polars_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    short_df = _sample_ohlcv_df(n=5)
    assert compute_yang_zhang_volatility(pd.DataFrame(), window=20).empty
    assert compute_yang_zhang_volatility(short_df, window=20).isna().all()
    assert compute_lag1_autocorrelation(pd.Series(dtype=float), window=20).empty
    assert compute_lag1_autocorrelation(short_df["close"], window=20).isna().all()

    df = _sample_ohlcv_df(n=60)
    close_s = df["close"]
    high_s = df["high"]
    low_s = df["low"]

    # Flat series with Rust enabled covers diff == 0.0 / mavg == 0.0 guards
    zeros = pd.Series(np.zeros(30), index=df.index[:30])
    u0, m0, l0, pb0, wb0 = compute_bollinger_bands(zeros, period=10, std_dev=2.0)
    assert float(pb0.iloc[-1]) == 0.0
    assert float(wb0.iloc[-1]) == 0.0
    assert float(u0.iloc[-1]) == 0.0 and float(m0.iloc[-1]) == 0.0 and float(l0.iloc[-1]) == 0.0

    # Fallback paths via MONIKA_DISABLE_RUST_ACCEL=1
    monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
    yz_fb = compute_yang_zhang_volatility(df, window=10)
    assert np.isfinite(float(yz_fb.iloc[-1]))

    ma_fb = compute_moving_averages(close_s.to_numpy(), sma_periods=(10,), ema_periods=(10,))
    assert "SMA_10" in ma_fb and "EMA_10" in ma_fb

    rsi_fb = compute_rsi(close_s, period=14)
    sk_fb, sd_fb = compute_stochastic(high_s, low_s, close_s, k_period=14, d_period=3)
    macd_fb, msig_fb, mhist_fb = compute_macd(close_s)
    bu, bm, bl, bpb, bwb = compute_bollinger_bands(close_s, period=20, std_dev=2.0)
    atr_fb = compute_atr(high_s, low_s, close_s, period=14)
    adx_fb, pdi_fb, ndi_fb = compute_adx(high_s, low_s, close_s, period=14)
    ac1_fb = compute_lag1_autocorrelation(close_s, window=10)
    wma_fb = compute_wma(close_s, period=10)
    kcu_fb, kcm_fb, kcl_fb = compute_keltner_channels(high_s, low_s, close_s, window=10, window_atr=10)

    for arr in (
        rsi_fb,
        sk_fb,
        sd_fb,
        macd_fb,
        msig_fb,
        mhist_fb,
        bu,
        bm,
        bl,
        bpb,
        bwb,
        atr_fb,
        adx_fb,
        pdi_fb,
        ndi_fb,
        ac1_fb,
        wma_fb,
        kcu_fb,
        kcm_fb,
        kcl_fb,
    ):
        assert np.isfinite(float(arr.iloc[-1]))


def test_classic_pivots_and_ichimoku_branches() -> None:
    fib = compute_pivot_points(110.0, 90.0, 102.0, method="fibonacci")
    cam = compute_pivot_points(110.0, 90.0, 102.0, method="camarilla")
    wood = compute_pivot_points(110.0, 90.0, 102.0, method="woodie")
    cls = compute_pivot_points(110.0, 90.0, 102.0, method="classic")
    all_piv = compute_pivot_points(110.0, 90.0, 102.0, method="all")
    assert set(all_piv.keys()) == {"classic", "fibonacci", "camarilla", "woodie"}
    assert all_piv["fibonacci"] == fib
    assert all_piv["camarilla"] == cam
    assert all_piv["woodie"] == wood
    assert all_piv["classic"] == cls

    assert compute_ichimoku(pd.DataFrame())["status"] == "unavailable"
    assert compute_ichimoku(_sample_ohlcv_df(n=20))["status"] == "unavailable"

    # Length 60 >= 52 but < 52 + 26 -> senkou_b is NaN so sa_val/sb_val check skips
    ichi_mid = compute_ichimoku(_sample_ohlcv_df(n=60))
    assert ichi_mid["status"] == "success"
    assert ichi_mid["cloud_color"] == "neutral"
    assert ichi_mid["price_vs_cloud"] == "inside"

    # Strong uptrend -> last_close above cloud
    n = 100
    up = pd.DataFrame(
        {
            "high": np.linspace(101.0, 201.0, n),
            "low": np.linspace(99.0, 199.0, n),
            "close": np.linspace(100.0, 200.0, n),
        }
    )
    assert compute_ichimoku(up)["price_vs_cloud"] == "above"

    # Strong downtrend -> last_close below cloud
    dn = pd.DataFrame(
        {
            "high": np.linspace(201.0, 101.0, n),
            "low": np.linspace(199.0, 99.0, n),
            "close": np.linspace(200.0, 100.0, n),
        }
    )
    assert compute_ichimoku(dn)["price_vs_cloud"] == "below"

    # Inside cloud: stable band [90..110] with last bar close near midpoint 100
    h_in = np.full(n, 110.0)
    l_in = np.full(n, 90.0)
    c_in = np.full(n, 100.0)
    h_in[:40] = 120.0
    l_in[:40] = 80.0
    # Slight divergence between tenkan=9 and kijun=26 prior bars so cloud top != bottom
    h_in[-40:-25] = 115.0
    l_in[-40:-25] = 95.0
    df_in = pd.DataFrame({"high": h_in, "low": l_in, "close": c_in})
    res_in = compute_ichimoku(df_in)
    assert res_in["price_vs_cloud"] == "inside"


# ---------------------------------------------------------------------------
# _classic_extended.py
# ---------------------------------------------------------------------------


def test_classic_extended_divergences_all_branches() -> None:
    # Exception path on invalid string series when computing RSI/MACD internally
    bad_s = pd.Series(["bad"] * 25)
    assert "RSI computation failed" in detect_rsi_divergence(bad_s, bad_s, bad_s)["details"]
    assert "MACD computation failed" in detect_macd_divergence(bad_s, bad_s, bad_s)["details"]

    # Insufficient data
    short = pd.Series(np.linspace(100.0, 110.0, 10))
    assert detect_rsi_divergence(short, short, short)["details"] == "Insufficient data"
    assert detect_macd_divergence(short, short, short)["details"] == "Insufficient data"

    # Valid lookback=30 setup using explicit series
    idx = pd.RangeIndex(30)
    base_h = pd.Series(np.full(30, 105.0), index=idx)
    base_l = pd.Series(np.full(30, 95.0), index=idx)
    base_c = pd.Series(np.full(30, 100.0), index=idx)

    # All-NaN sub_low / sub_high slices skip comparisons cleanly
    nan_s = pd.Series(np.full(30, np.nan), index=idx)
    assert (
        detect_rsi_divergence(nan_s, nan_s, base_c, rsi=pd.Series(np.full(30, 50.0), index=idx))["divergence"] == "none"
    )
    assert (
        detect_macd_divergence(nan_s, nan_s, base_c, macd_line=pd.Series(np.zeros(30), index=idx))["divergence"]
        == "none"
    )

    # RSI mixed (simultaneous bullish + bearish), bullish-only, bearish-only, none, and NaN rsi at extrema
    rsi_vals = pd.Series(np.full(30, 50.0), index=idx)
    high_m = base_h.copy()
    low_m = base_l.copy()
    # Prior [0..19]: low at 5 = 92 (rsi=25), high at 10 = 108 (rsi=75)
    low_m.iloc[5] = 92.0
    rsi_vals.iloc[5] = 25.0
    high_m.iloc[10] = 108.0
    rsi_vals.iloc[10] = 75.0
    # Recent [20..29]: low at 22 = 90 (rsi=35 < 50 -> bullish), high at 26 = 112 (rsi=65 > 50 -> bearish)
    low_m.iloc[22] = 90.0
    rsi_vals.iloc[22] = 35.0
    high_m.iloc[26] = 112.0
    rsi_vals.iloc[26] = 65.0

    assert detect_rsi_divergence(high_m, low_m, base_c, rsi=rsi_vals)["divergence"] == "mixed"
    assert detect_rsi_divergence(base_h, low_m, base_c, rsi=rsi_vals)["divergence"] == "bullish"
    assert detect_rsi_divergence(high_m, base_l, base_c, rsi=rsi_vals)["divergence"] == "bearish"

    rsi_nan = rsi_vals.copy()
    rsi_nan.iloc[22] = np.nan
    rsi_nan.iloc[26] = np.nan
    assert detect_rsi_divergence(high_m, low_m, base_c, rsi=rsi_nan)["divergence"] == "none"

    # Detect internal compute_rsi / compute_macd path when macd_hist is passed but macd_line is None
    df_real = _sample_ohlcv_df(n=40)
    assert detect_rsi_divergence(df_real["high"], df_real["low"], df_real["close"])["divergence"] in {
        "none",
        "bullish",
        "bearish",
        "mixed",
    }
    assert detect_macd_divergence(
        df_real["high"], df_real["low"], df_real["close"], macd_hist=pd.Series(np.zeros(40), index=df_real.index)
    )["divergence"] in {"none", "bullish", "bearish"}

    # MACD regular & hidden divergences + NaN guard
    macd_s = pd.Series(np.zeros(30), index=idx)
    macd_s.iloc[5] = -0.5
    macd_s.iloc[22] = -0.2  # with lower low -> regular bullish
    macd_s.iloc[10] = 0.5
    macd_s.iloc[26] = 0.2  # with higher high -> regular bearish

    assert detect_macd_divergence(base_h, low_m, base_c, macd_line=macd_s)["type"] == "regular"
    assert detect_macd_divergence(high_m, base_l, base_c, macd_line=macd_s)["type"] == "regular"

    # Hidden bullish: higher low (92 -> 94) + lower MACD (-0.1 -> -0.5)
    low_hb = base_l.copy()
    low_hb.iloc[5] = 92.0
    low_hb.iloc[22] = 94.0
    macd_hb = pd.Series(np.full(30, 0.0), index=idx)
    macd_hb.iloc[5] = -0.1
    macd_hb.iloc[22] = -0.5
    res_hb = detect_macd_divergence(base_h, low_hb, base_c, macd_line=macd_hb)
    assert res_hb["divergence"] == "bullish" and res_hb["type"] == "hidden"

    # Hidden bearish: lower high (112 -> 109) + higher MACD (0.1 -> 0.5)
    high_hbear = base_h.copy()
    high_hbear.iloc[10] = 112.0
    high_hbear.iloc[26] = 109.0
    macd_hbear = pd.Series(np.zeros(30), index=idx)
    macd_hbear.iloc[10] = 0.1
    macd_hbear.iloc[26] = 0.5
    res_hbear = detect_macd_divergence(high_hbear, base_l, base_c, macd_line=macd_hbear)
    assert res_hbear["divergence"] == "bearish" and res_hbear["type"] == "hidden"

    # Non-divergent lows/highs and NaN MACD at extrema
    macd_nan = macd_s.copy()
    macd_nan.iloc[22] = np.nan
    macd_nan.iloc[26] = np.nan
    assert detect_macd_divergence(high_m, low_m, base_c, macd_line=macd_nan)["divergence"] == "none"

    low_same = base_l.copy()
    low_same.iloc[5] = 91.0
    low_same.iloc[22] = 94.0
    macd_same = pd.Series(np.zeros(30), index=idx)
    macd_same.iloc[5] = -0.5
    macd_same.iloc[22] = 0.1  # both higher -> not divergent
    assert detect_macd_divergence(base_h, low_same, base_c, macd_line=macd_same)["divergence"] == "none"


def test_classic_extended_wma_vwap_obv_cvd_ichimoku_keltner() -> None:
    assert compute_wma(pd.Series(dtype=float), period=5).empty
    short_s = pd.Series([1.0, 2.0, 3.0])
    assert compute_wma(short_s, period=5).isna().all()
    wma = compute_wma(pd.Series(np.arange(1.0, 15.0)), period=5)
    assert np.isfinite(float(wma.iloc[-1]))

    # VWAP empty
    empty = pd.Series(dtype=float)
    assert compute_vwap(empty, empty, empty, empty).empty

    # Multi-day DatetimeIndex (with volume and without volume)
    dates_multi = pd.date_range("2026-01-01", periods=10, freq="12h", tz=timezone.utc)
    c_m = pd.Series(np.linspace(100.0, 109.0, 10), index=dates_multi)
    h_m = c_m + 1.0
    l_m = c_m - 1.0
    v_pos = pd.Series(np.full(10, 100.0), index=dates_multi)
    v_zero = pd.Series(np.zeros(10), index=dates_multi)

    assert len(compute_vwap(h_m, l_m, c_m, v_pos, window=3)) == 10
    assert len(compute_vwap(h_m, l_m, c_m, v_zero, window=3)) == 10
    assert len(compute_vwap(h_m, l_m, c_m, v_pos, window=None)) == 10
    assert len(compute_vwap(h_m, l_m, c_m, v_zero, window=None)) == 10
    # Non-monotonic DatetimeIndex fallback (with and without volume)
    h_rev, l_rev, c_rev = h_m.iloc[::-1], l_m.iloc[::-1], c_m.iloc[::-1]
    assert len(compute_vwap(h_rev, l_rev, c_rev, v_pos.iloc[::-1], window=None)) == 10
    assert len(compute_vwap(h_rev, l_rev, c_rev, v_zero.iloc[::-1], window=None)) == 10

    # Single-day DatetimeIndex falls through multi-day branch to cumulative VWAP
    dates_one = pd.date_range("2026-01-01 09:00", periods=5, freq="1h", tz=timezone.utc)
    c_one = pd.Series(np.linspace(100.0, 104.0, 5), index=dates_one)
    assert len(compute_vwap(c_one + 1.0, c_one - 1.0, c_one, pd.Series(np.full(5, 50.0), index=dates_one))) == 5

    # Integer RangeIndex cumulative VWAP (with and without volume, plus None inputs)
    c_r = pd.Series(np.linspace(100.0, 105.0, 6))
    none_s: Any = None
    assert len(compute_vwap(none_s, none_s, c_r, none_s)) == 6
    assert len(compute_vwap(c_r + 1.0, c_r - 1.0, c_r, pd.Series(np.full(6, 50.0)))) == 6
    assert len(compute_vwap(c_r + 1.0, c_r - 1.0, c_r, pd.Series(np.zeros(6)))) == 6

    # Keltner & Ichimoku series
    df = _sample_ohlcv_df(n=80)
    ku, km, kl = compute_keltner_channels(df["high"], df["low"], df["close"])
    assert (ku.dropna() > km.dropna()).all() and (km.dropna() > kl.dropna()).all()
    ich_s = compute_ichimoku_series(df["high"], df["low"], df["close"])
    assert set(ich_s.keys()) == {"tenkan_sen", "kijun_sen", "senkou_span_a", "senkou_span_b", "chikou_span"}

    # OBV
    assert compute_obv(empty, empty).empty
    assert (compute_obv(c_r, pd.Series(np.zeros(6))) == 0.0).all()
    obv = compute_obv(pd.Series([100.0, 101.0, 99.0, 99.0]), pd.Series([10.0, 20.0, 5.0, 3.0]))
    assert list(obv) == [0.0, 20.0, 15.0, 15.0]

    # CVD
    assert compute_cvd_series(empty, empty, empty, empty, empty).empty
    o_cvd = pd.Series([100.0, 100.0, 102.0])
    h_cvd = pd.Series([102.0, 100.0, 102.0])
    l_cvd = pd.Series([98.0, 100.0, 102.0])
    c_cvd = pd.Series([101.0, 100.0, 101.0])
    v_cvd = pd.Series([10.0, 20.0, 15.0])
    cvd = compute_cvd_series(o_cvd, h_cvd, l_cvd, c_cvd, v_cvd)
    assert len(cvd) == 3 and np.isfinite(float(cvd.iloc[-1]))


def test_classic_extended_supertrend_and_donchian_fallbacks(monkeypatch: pytest.MonkeyPatch) -> None:
    empty = pd.Series(dtype=float)
    st_e, dir_e = compute_supertrend(empty, empty, empty, period=5)
    assert st_e.empty and dir_e.empty

    short = pd.Series([100.0, 101.0, 102.0])
    st_s, dir_s = compute_supertrend(short + 1.0, short - 1.0, short, period=10)
    assert st_s.isna().all() and (dir_s == 1).all()

    # Construct sequence exercising initial bullish, flips both ways, band holding/updating
    n = 40
    # Start calm then spike above bu_arr at bar start_idx=2, then trend down then trend up
    idx = pd.RangeIndex(n)
    c_vals = np.array(
        [
            100.0,
            100.2,
            105.0,
            106.0,
            107.0,
            108.0,
            107.5,
            107.2,
            104.0,
            99.0,
            96.0,
            95.0,
            95.5,
            96.0,
            98.0,
            104.0,
            108.0,
            109.0,
        ]
        + list(np.linspace(109.0, 95.0, 11))
        + list(np.linspace(96.0, 115.0, 11))
    )
    h_vals = c_vals + 0.5
    l_vals = c_vals - 0.5
    # Make bar 2 have low=95, high=105, close=105 -> hl2=100, c_arr[2] > bu_arr[2] when mult=0.1 and small atr
    h_vals[2] = 105.0
    l_vals[2] = 95.0
    c_vals[2] = 105.0

    h_s = pd.Series(h_vals, index=idx)
    l_s = pd.Series(l_vals, index=idx)
    c_s = pd.Series(c_vals, index=idx)

    # Rust path (ndarray and Series)
    st_r, dr_r = compute_supertrend(h_vals, l_vals, c_vals, period=3, multiplier=0.5)
    assert len(st_r) == n and len(dr_r) == n
    du_r, dm_r, dl_r = compute_donchian_channels(h_vals, l_vals, c_vals, window=5)
    assert len(du_r) == n and np.isfinite(float(dm_r.iloc[-1])) and np.isfinite(float(dl_r.iloc[-1]))

    # Python fallback path
    monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
    st_bull_init, dr_bull_init = compute_supertrend(h_s, l_s, c_s, period=3, multiplier=0.1)
    assert dr_bull_init.iloc[2] == 1 and (-1 in dr_bull_init.values) and (1 in dr_bull_init.values)
    assert st_bull_init.dropna().notna().all()

    # Bearish initial at start_idx
    c_bear = c_s.copy()
    c_bear.iloc[2] = 96.0
    st_bear_init, dr_bear_init = compute_supertrend(h_s, l_s, c_bear, period=3, multiplier=0.5)
    assert dr_bear_init.iloc[2] == -1 and (1 in dr_bear_init.values)
    assert st_bear_init.dropna().notna().all()

    du_fb, dm_fb, dl_fb = compute_donchian_channels(h_s, l_s, c_s, window=5)
    assert (du_fb.dropna() >= dm_fb.dropna()).all() and (dm_fb.dropna() >= dl_fb.dropna()).all()


# ---------------------------------------------------------------------------
# candlestick_patterns.py
# ---------------------------------------------------------------------------


def test_candlestick_patterns_all_types_and_inputs() -> None:
    assert detect_candlestick_patterns(None)["overall_bias"] == "neutral"
    assert detect_candlestick_patterns([{"open": 1, "high": 2, "low": 1, "close": 1}])["latest_pattern"] is None
    assert detect_candlestick_patterns(_LenOnlyNonIterable())["detected_patterns"] == []
    assert detect_candlestick_patterns([{"open": "x"}, {"open": "y"}])["detected_patterns"] == []

    # Direct _trailing_trend_context coverage
    assert _trailing_trend_context([{"high": 2, "low": 1, "close": 1.5}], 1) == "neutral"

    # Build explicit candle sequences for each pattern and trend context
    # Downtrend prefix (bars 0..4) -> Bullish Pin Bar (bar 5), Dragonfly Doji (bar 6)
    down_candles = [
        {"open": 120.0, "high": 121.0, "low": 118.0, "close": 118.0},
        {"open": 118.0, "high": 118.5, "low": 115.0, "close": 115.5},
        {"open": 115.5, "high": 116.0, "low": 112.0, "close": 112.5},
        {"open": 112.5, "high": 113.0, "low": 109.0, "close": 109.5},
        {"open": 109.5, "high": 110.0, "low": 106.0, "close": 106.5},
        # bar 5: Bullish Pin Bar in downtrend
        {"open": 108.5, "high": 109.5, "low": 99.5, "close": 109.0},
        # bar 6: Dragonfly Doji in downtrend
        {"open": 109.8, "high": 110.0, "low": 100.0, "close": 110.0},
        # bar 7: Flat bar skipped (total_range <= 1e-7)
        {"open": 110.0, "high": 110.0, "low": 110.0, "close": 110.0},
        # bar 8: Standard Doji
        {"open": 110.0, "high": 115.0, "low": 105.0, "close": 110.2},
    ]
    res_down = detect_candlestick_patterns(tuple(down_candles), lookback=8)
    pat_names_down = {p["pattern"] for p in res_down["detected_patterns"]}
    assert "Dragonfly Doji (Bullish Rejection)" in pat_names_down
    assert "Bullish Pin Bar / Hammer" in pat_names_down
    assert "Standard Doji" in pat_names_down
    assert res_down["overall_bias"] == "bullish"

    # Neutral context at i == 1 for both Pin Bar and Shooting Star via lookback >= n
    pin_neutral = detect_candlestick_patterns(
        [
            {"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.5},
            {"open": 108.5, "high": 109.5, "low": 99.5, "close": 109.0},
        ],
        lookback=5,
    )
    assert pin_neutral["detected_patterns"][-1]["confidence"] == 0.75

    star_neutral = detect_candlestick_patterns(
        [
            {"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.5},
            {"open": 100.5, "high": 110.0, "low": 100.0, "close": 100.2},
        ],
        lookback=5,
    )
    assert star_neutral["detected_patterns"][-1]["pattern"] == "Bearish Pin Bar / Shooting Star"

    # Uptrend prefix -> Gravestone Doji, Shooting Star, Bearish Engulfing, Evening Star + bad row skipped
    up_candles = [
        {"open": 100.0, "high": 102.0, "low": 99.0, "close": 101.5},
        {"open": 101.5, "high": 104.0, "low": 101.0, "close": 103.5},
        {"open": 103.5, "high": 106.0, "low": 103.0, "close": 105.5},
        {"open": 105.5, "high": 108.0, "low": 105.0, "close": 107.5},
        {"open": 107.5, "high": 110.0, "low": 107.0, "close": 109.5},
        # Gravestone Doji in uptrend
        {"open": 100.2, "high": 110.0, "low": 100.0, "close": 100.1},
        # Bearish Pin Bar in uptrend
        {"open": 100.5, "high": 110.0, "low": 100.0, "close": 101.0},
        # Strong bull candle then Bearish Engulfing
        {"open": 101.0, "high": 105.0, "low": 100.5, "close": 104.0},
        {"open": 104.5, "high": 105.5, "low": 99.0, "close": 99.5},
        # Evening star trio: strong bull -> small body -> strong bear closing below midpoint
        {"open": 100.0, "high": 110.0, "low": 99.5, "close": 109.5},
        {"open": 109.5, "high": 110.5, "low": 108.5, "close": 109.0},
        {"open": 108.8, "high": 109.0, "low": 101.0, "close": 101.5},
        {"open": "not_a_number"},
    ]
    res_up = detect_candlestick_patterns(_CustomCandleSeq(up_candles), lookback=8)
    pat_names_up = {p["pattern"] for p in res_up["detected_patterns"]}
    assert "Gravestone Doji (Bearish Rejection)" in pat_names_up
    assert "Bearish Pin Bar / Shooting Star" in pat_names_up
    assert "Bearish Engulfing" in pat_names_up
    assert "Evening Star" in pat_names_up
    assert res_up["overall_bias"] == "bearish"

    # DataFrame input with Bullish Engulfing + Morning Star + tied bias -> neutral
    mixed_df = pd.DataFrame(
        [
            {"open": 110.0, "high": 111.0, "low": 100.0, "close": 101.0},  # p2_is_bear
            {"open": 101.0, "high": 102.0, "low": 100.5, "close": 101.5},  # small body + Bullish Engulfing fail
            {"open": 101.5, "high": 109.0, "low": 101.0, "close": 108.0},  # Morning Star!
            {"open": 109.0, "high": 109.5, "low": 106.0, "close": 106.5},  # bear
            {"open": 106.0, "high": 112.0, "low": 105.5, "close": 111.5},  # Bullish Engulfing
            {"open": 105.0, "high": 106.0, "low": 101.0, "close": 102.0},  # p_is_bull False -> close fail Engulf
            {"open": 102.0, "high": 108.0, "low": 101.5, "close": 102.5},  # not engulfing
        ]
    )
    res_df = detect_candlestick_patterns(mixed_df, lookback=7)
    df_pats = {p["pattern"] for p in res_df["detected_patterns"]}
    assert "Morning Star" in df_pats
    assert "Bullish Engulfing" in df_pats

    # Tied bullish == bearish counts -> overall_bias == "neutral"
    tied = detect_candlestick_patterns(
        [
            {"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.5},
            {"open": 108.0, "high": 109.6, "low": 99.5, "close": 109.5},
            {"open": 100.2, "high": 110.0, "low": 100.0, "close": 101.7},
        ],
        lookback=5,
    )
    assert tied["bullish_patterns_count"] == 1 and tied["bearish_patterns_count"] == 1
    assert tied["overall_bias"] == "neutral"


# ---------------------------------------------------------------------------
# chart_patterns.py
# ---------------------------------------------------------------------------


def test_chart_patterns_pivots_and_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    # Rust enabled with timestamps shorter than array -> _format_confirmed_at returns None
    dates = pd.date_range("2026-01-01", periods=30, freq="1h", tz=timezone.utc)
    h_arr = np.array([100.0 + (6.0 if i == 15 else 0.0) for i in range(30)])
    l_arr = np.array([98.0 - (6.0 if i == 25 else 0.0) for i in range(30)])
    piv_short_ts = find_swing_pivots(h_arr, l_arr, order=2, timestamps=dates[:2])
    assert len(piv_short_ts) >= 1 and "confirmed_at" not in piv_short_ts[0]

    # Python fallback via MONIKA_DISABLE_RUST_ACCEL=1
    monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
    assert find_swing_pivots(np.array([1.0, 2.0]), np.array([1.0, 2.0]), order=2) == []
    assert find_swing_pivots(np.arange(10.0), np.arange(10.0), order=2) == []

    # Fallback with valid timestamps vs None timestamps + consecutive high/low deduplication
    piv_ts = find_swing_pivots(h_arr, l_arr, order=2, timestamps=dates)
    assert "confirmed_at" in piv_ts[0]
    piv_no_ts = find_swing_pivots(h_arr, l_arr, order=2, timestamps=None)
    assert "confirmed_at" not in piv_no_ts[0]

    # Consecutive high pivots (monotone rising lows prevents troughs): 15 -> 12 (keep 15), 15 -> 20 (replace 20)
    h_consec = np.array([10.0, 10.0, 15.0, 10.0, 10.0, 12.0, 10.0, 10.0, 20.0, 10.0, 10.0])
    l_mono = np.arange(1.0, 12.0)
    piv_h_dedup = find_swing_pivots(h_consec, l_mono, order=2)
    assert len(piv_h_dedup) == 1 and piv_h_dedup[0]["price"] == 20.0

    # Consecutive low pivots (monotone falling highs prevents peaks): 5 -> 7 (keep 5), 5 -> 2 (replace 2)
    l_consec = np.array([10.0, 10.0, 5.0, 10.0, 10.0, 7.0, 10.0, 10.0, 2.0, 10.0, 10.0])
    h_mono = np.arange(20.0, 9.0, -1.0)
    piv_l_dedup = find_swing_pivots(h_mono, l_consec, order=2)
    assert len(piv_l_dedup) == 1 and piv_l_dedup[0]["price"] == 2.0


def test_chart_patterns_detectors_and_scanner() -> None:
    assert detect_double_tops_bottoms([]) == []
    assert detect_head_and_shoulders([]) == []
    assert detect_harmonic_patterns([]) == []

    # Double top (pass & fail), double bottom (pass & fail), and type mismatch
    piv_dt = [
        {"index": 1, "type": "high", "price": 100.0},
        {"index": 5, "type": "low", "price": 90.0},
        {"index": 9, "type": "high", "price": 100.5},  # double top pass
        {"index": 13, "type": "high", "price": 110.0},  # consecutive high mismatch
        {"index": 17, "type": "low", "price": 90.0},
        {"index": 21, "type": "high", "price": 105.0},
        {"index": 25, "type": "low", "price": 90.2},  # double bottom pass
        {"index": 29, "type": "high", "price": 110.0},
        {"index": 33, "type": "low", "price": 75.0},  # diff too large -> fail
    ]
    dt_res = detect_double_tops_bottoms(piv_dt, tolerance=0.02)
    assert any(p["pattern"] == "Double Top" for p in dt_res)
    assert any(p["pattern"] == "Double Bottom" for p in dt_res)

    # Head & Shoulders + Inverse H&S + fail branches
    piv_hs = [
        {"index": 1, "type": "high", "price": 100.0},
        {"index": 4, "type": "low", "price": 90.0},
        {"index": 8, "type": "high", "price": 110.0},
        {"index": 12, "type": "low", "price": 90.0},
        {"index": 16, "type": "high", "price": 101.0},  # H&S pass
        {"index": 20, "type": "low", "price": 100.0},
        {"index": 24, "type": "high", "price": 110.0},
        {"index": 28, "type": "low", "price": 85.0},
        {"index": 32, "type": "high", "price": 110.0},
        {"index": 36, "type": "low", "price": 101.0},  # Inverse H&S pass
        # Fail shoulder tolerance & head condition
        {"index": 40, "type": "high", "price": 120.0},
        {"index": 44, "type": "low", "price": 90.0},
        {"index": 48, "type": "high", "price": 115.0},  # p3 < p1 -> skip
    ]
    hs_res = detect_head_and_shoulders(piv_hs, tolerance=0.03)
    assert any(p["pattern"] == "Head and Shoulders" for p in hs_res)
    assert any(p["pattern"] == "Inverse Head and Shoulders" for p in hs_res)

    # Tolerance fail on H&S and Inverse H&S
    assert (
        detect_head_and_shoulders(
            [
                {"index": 1, "type": "high", "price": 100.0},
                {"index": 2, "type": "low", "price": 90.0},
                {"index": 3, "type": "high", "price": 120.0},
                {"index": 4, "type": "low", "price": 90.0},
                {"index": 5, "type": "high", "price": 115.0},
            ],
            tolerance=0.01,
        )
        == []
    )
    assert (
        detect_head_and_shoulders(
            [
                {"index": 1, "type": "low", "price": 100.0},
                {"index": 2, "type": "high", "price": 110.0},
                {"index": 3, "type": "low", "price": 80.0},
                {"index": 4, "type": "high", "price": 110.0},
                {"index": 5, "type": "low", "price": 115.0},
            ],
            tolerance=0.01,
        )
        == []
    )
    assert (
        detect_head_and_shoulders(
            [
                {"index": 1, "type": "low", "price": 90.0},
                {"index": 2, "type": "high", "price": 110.0},
                {"index": 3, "type": "low", "price": 95.0},
                {"index": 4, "type": "high", "price": 110.0},
                {"index": 5, "type": "low", "price": 90.0},
            ],
            tolerance=0.05,
        )
        == []
    )

    # Non-H&S type pattern hits elif inverse check False branch
    assert detect_head_and_shoulders([{"index": i, "type": "high", "price": 100.0} for i in range(5)]) == []

    # Harmonic guards: non-XABCD and zero XA
    assert (
        detect_harmonic_patterns(
            [
                {"index": 1, "type": "low", "price": 100.0},
                {"index": 2, "type": "low", "price": 100.0},
                {"index": 3, "type": "high", "price": 110.0},
                {"index": 4, "type": "low", "price": 102.0},
                {"index": 5, "type": "high", "price": 108.0},
            ]
        )
        == []
    )
    assert (
        detect_harmonic_patterns(
            [
                {"index": 1, "type": "low", "price": 100.0},
                {"index": 2, "type": "high", "price": 100.0},
                {"index": 3, "type": "low", "price": 100.0},
                {"index": 4, "type": "high", "price": 105.0},
                {"index": 5, "type": "low", "price": 101.0},
            ]
        )
        == []
    )
    # Bearish Gartley match
    harm_res = detect_harmonic_patterns(
        [
            {"index": 1, "type": "high", "price": 100.0},
            {"index": 2, "type": "low", "price": 0.0},
            {"index": 3, "type": "high", "price": 61.8},
            {"index": 4, "type": "low", "price": 20.0},
            {"index": 5, "type": "high", "price": 78.6},
        ],
        tolerance=0.05,
    )
    assert any(p["pattern"] == "Bearish Gartley" for p in harm_res)

    # scan_all_chart_patterns branches
    none_df: Any = None
    assert scan_all_chart_patterns(none_df)["count"] == 0
    assert scan_all_chart_patterns(pd.DataFrame())["count"] == 0

    # Construct 35-bar DataFrame containing clear Double Top at idx 10 and idx 20 (order=3)
    n = 35
    h_dt = np.full(n, 100.0)
    l_dt = np.full(n, 98.0)
    h_dt[10] = 110.0
    l_dt[15] = 85.0
    h_dt[20] = 110.0
    dates_s = pd.date_range("2026-01-01", periods=n, freq="1h", tz=timezone.utc)

    df_time_col = pd.DataFrame({"time": dates_s, "high": h_dt, "low": l_dt, "close": (h_dt + l_dt) * 0.5})
    res_tc = scan_all_chart_patterns(df_time_col, order=3)
    assert res_tc["count"] >= 1
    assert "confirmed_index" in res_tc["patterns"][0]
    assert "confirmed_at" in res_tc["patterns"][0]

    # Object timestamp with None values -> skips confirmed_at on patterns
    ts_obj = pd.Series([None] * n, dtype=object)
    df_null_ts = pd.DataFrame({"timestamp": ts_obj, "high": h_dt, "low": l_dt, "close": (h_dt + l_dt) * 0.5})
    res_null_ts = scan_all_chart_patterns(df_null_ts, order=3)
    assert "confirmed_index" in res_null_ts["patterns"][0]
    assert "confirmed_at" not in res_null_ts["patterns"][0]

    # Plain RangeIndex -> timestamps is None
    df_plain = pd.DataFrame({"high": h_dt, "low": l_dt, "close": (h_dt + l_dt) * 0.5})
    assert scan_all_chart_patterns(df_plain, order=3)["count"] >= 1


# ---------------------------------------------------------------------------
# polars_indicators.py
# ---------------------------------------------------------------------------


def test_polars_indicators_full_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    # _to_f64_numpy dtype conversion branch
    arr_f32 = np.array([1.0, 2.0, 3.0], dtype=np.float32)
    assert _to_f64_numpy(arr_f32).dtype == np.float64
    assert _to_f64_numpy(pl.Series("s", [1.0, 2.0], dtype=pl.Float64)).dtype == np.float64

    # Short / invalid periods across all polars functions
    s_short = pl.Series("close", [100.0, 101.0, 102.0])
    assert compute_sma_polars(s_short, period=10).null_count() == 3
    assert compute_ema_polars(s_short, period=10).null_count() == 3
    assert compute_rsi_polars(s_short, period=10).null_count() == 3
    assert (
        compute_stochastic_polars(pl.DataFrame({"high": s_short, "low": s_short, "close": s_short}), k_period=10)[
            "stoch_k"
        ].null_count()
        == 3
    )
    assert (
        compute_atr_polars(pl.DataFrame({"high": s_short, "low": s_short, "close": s_short}), period=10).null_count()
        == 3
    )
    assert compute_bollinger_bands_polars(s_short, period=10)["upper"].null_count() == 3
    assert (
        compute_yang_zhang_polars(
            pl.DataFrame({"open": s_short, "high": s_short, "low": s_short, "close": s_short}), window=10
        ).null_count()
        == 3
    )
    assert compute_macd_polars(s_short, fast=12, slow=26, signal=9)["macd"].null_count() == 3
    assert (
        compute_adx_polars(pl.DataFrame({"high": s_short, "low": s_short, "close": s_short}), period=14)[
            "adx"
        ].null_count()
        == 3
    )

    # Missing low/close ValueError guards on stochastic, atr, adx
    with pytest.raises(ValueError):
        compute_stochastic_polars(s_short)
    with pytest.raises(ValueError):
        compute_atr_polars(s_short)
    with pytest.raises(ValueError):
        compute_adx_polars(s_short)

    # _rsi_from_avgs edge cases
    assert np.isnan(_rsi_from_avgs(float("nan"), 1.0))
    assert _rsi_from_avgs(0.0, 0.0) == 50.0
    assert _rsi_from_avgs(2.0, 0.0) == 100.0
    assert _rsi_from_avgs(0.0, 2.0) == 0.0
    assert 0.0 < _rsi_from_avgs(1.0, 1.0) < 100.0

    # Normal Rust-enabled Series calls across all Polars indicator wrappers
    df_p = _sample_ohlcv_df(n=40)
    sh = pl.Series("high", df_p["high"].to_numpy())
    sl = pl.Series("low", df_p["low"].to_numpy())
    sc = pl.Series("close", df_p["close"].to_numpy())
    so = pl.Series("open", df_p["open"].to_numpy())
    assert np.isfinite(float(compute_sma_polars(sc, period=5)[-1]))
    assert np.isfinite(float(compute_ema_polars(sc, period=5)[-1]))
    assert np.isfinite(float(compute_rsi_polars(sc, period=5)[-1]))
    assert len(compute_bollinger_bands_polars(sc, period=5, num_std=2.0)) == 40
    assert len(compute_macd_polars(sc, fast=5, slow=10, signal=3)) == 40
    assert len(compute_stochastic_polars(sh, sl, sc, k_period=5, d_period=3)) == 40
    assert len(compute_atr_polars(sh, sl, sc, period=5)) == 40
    assert len(compute_adx_polars(sh, sl, sc, period=5)) == 40
    assert np.isfinite(
        float(compute_yang_zhang_polars(pl.DataFrame({"open": so, "high": sh, "low": sl, "close": sc}), window=5)[-1])
    )

    # Fallbacks via MONIKA_DISABLE_RUST_ACCEL=1
    monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
    assert np.isfinite(float(compute_sma_polars(sc, period=5)[-1]))
    assert np.isfinite(float(compute_ema_polars(sc, period=5)[-1]))
    assert np.isfinite(float(compute_rsi_polars(sc, period=5)[-1]))
    assert len(compute_stochastic_polars(sh, sl, sc, k_period=5, d_period=3)) == 40
    assert np.isfinite(float(compute_atr_polars(sh, sl, sc, period=5)[-1]))
    assert len(compute_bollinger_bands_polars(sc, period=5, num_std=2.0)) == 40
    assert np.isfinite(
        float(compute_yang_zhang_polars(pl.DataFrame({"open": so, "high": sh, "low": sl, "close": sc}), window=5)[-1])
    )
    assert len(compute_macd_polars(sc, fast=5, slow=10, signal=3)) == 40
    assert np.isfinite(float(compute_adx_polars(sh, sl, sc, period=5)["adx"][-1]))

    # MACD with len(macd_line[t0:]) < signal -> hits _sma_seeded_ema_np(period > len) guard
    macd_short_sig = compute_macd_polars(
        pl.Series("c", [100.0, 101.0, 102.0, 103.0, 104.0, 105.0]), fast=2, slow=5, signal=10
    )
    assert macd_short_sig["macd_signal"].is_nan().all()

    # NaN propagation branches in EMA, RSI, ATR, ADX fallbacks
    arr_nan_seed = pl.Series("c", [100.0, np.nan, 102.0, 103.0, 104.0, 105.0, 106.0])
    assert np.isnan(float(compute_ema_polars(arr_nan_seed, period=3)[-1]))
    assert np.isnan(float(compute_rsi_polars(arr_nan_seed, period=3)[-1]))
    assert _sma_seeded_ema_np(np.array([1.0, 2.0, 3.0]), period=5).shape == (3,)
    arr_nan_mid = pl.Series("c", [100.0, 101.0, 102.0, 103.0, 104.0, np.nan, 106.0])
    assert np.isnan(float(compute_ema_polars(arr_nan_mid, period=3)[-1]))
    assert np.isnan(float(compute_rsi_polars(arr_nan_mid, period=3)[-1]))

    atr_nan_seed = compute_atr_polars(arr_nan_seed + 1.0, arr_nan_seed - 1.0, arr_nan_seed, period=3)
    assert np.isnan(float(atr_nan_seed[-1]))
    atr_nan_mid = compute_atr_polars(arr_nan_mid + 1.0, arr_nan_mid - 1.0, arr_nan_mid, period=3)
    assert np.isnan(float(atr_nan_mid[-1]))
    assert np.isnan(
        float(compute_adx_polars(arr_nan_seed + 1.0, arr_nan_seed - 1.0, arr_nan_seed, period=3)["adx"][-1])
    )

    # ADX flat bars (trs[i] == 0.0 -> pdi=0, ndi=0, dx=0) and exact n == 2 * period boundary
    flat_6 = pl.Series("x", np.full(6, 100.0))
    adx_flat = compute_adx_polars(flat_6, flat_6, flat_6, period=3)
    assert float(adx_flat["adx"][-1]) == 0.0
