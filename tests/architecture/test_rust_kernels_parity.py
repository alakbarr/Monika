# ==============================================================================
# File: tests/core/test_rust_kernels_parity.py
# Description: Parity and invariant verification for Rust C-ABI kernels and NumPy fallbacks.
# ==============================================================================

import numpy as np
import pandas as pd
import polars as pl
import pytest

from monika.application.backtest.monte_carlo_engine import MonteCarloStressTester
from monika.core.native.rust_bridge import (
    decay_linear_f64,
    is_rust_accelerator_available,
    macd_f64,
    monte_carlo_simulate_f64,
    rolling_corr_f64,
    sma_f64,
    stochastic_f64,
    ts_argmax_f64,
    ts_argmin_f64,
    ts_rank_f64,
    yang_zhang_f64,
)
from monika.domain.indicators.factor_primitives import decay_linear, ts_corr, ts_rank
from monika.domain.indicators.polars_indicators import compute_macd_polars, compute_stochastic_polars


def test_rust_accelerator_available():
    """Verify that monika_core_rs compiled DLL/so is loadable."""
    assert is_rust_accelerator_available() is True


def test_ts_rank_parity():
    np.random.seed(42)
    # 100 observations, window 10
    raw = np.random.randn(100)
    # Insert NaN at position 25 to test strict NaN propagation
    raw[25] = np.nan

    s = pd.Series(raw)
    rust_out = ts_rank_f64(raw, 10)
    assert rust_out is not None

    py_out = ts_rank(s, 10).to_numpy()

    # Verify warmup NaN
    assert np.isnan(rust_out[:9]).all()
    assert np.isnan(py_out[:9]).all()

    # Compare finite values
    valid_mask = ~np.isnan(rust_out) & ~np.isnan(py_out)
    assert np.sum(valid_mask) > 50
    np.testing.assert_allclose(rust_out[valid_mask], py_out[valid_mask], rtol=1e-12, atol=1e-12)

    # Verify strict NaN propagation at window containing position 25
    for t in range(25, 35):
        assert np.isnan(rust_out[t])
        assert np.isnan(py_out[t])


def test_decay_linear_parity():
    np.random.seed(123)
    raw = np.random.uniform(10.0, 50.0, size=80)
    raw[40] = np.nan

    s = pd.Series(raw)
    rust_out = decay_linear_f64(raw, 5)
    assert rust_out is not None

    py_out = decay_linear(s, 5).to_numpy()

    # Verify warmup NaN
    assert np.isnan(rust_out[:4]).all()
    assert np.isnan(py_out[:4]).all()

    # Compare finite values
    valid_mask = ~np.isnan(rust_out) & ~np.isnan(py_out)
    assert np.sum(valid_mask) > 50
    np.testing.assert_allclose(rust_out[valid_mask], py_out[valid_mask], rtol=1e-12, atol=1e-12)

    # Verify strict NaN propagation
    for t in range(40, 45):
        assert np.isnan(rust_out[t])
        assert np.isnan(py_out[t])


def test_rolling_corr_parity():
    np.random.seed(456)
    x = np.random.randn(90)
    y = x * 0.7 + np.random.randn(90) * 0.3
    x[30] = np.nan

    s_x = pd.Series(x)
    s_y = pd.Series(y)

    rust_out = rolling_corr_f64(x, y, 10)
    assert rust_out is not None

    py_out = ts_corr(s_x, s_y, 10).to_numpy()

    # Verify warmup NaN
    assert np.isnan(rust_out[:9]).all()
    assert np.isnan(py_out[:9]).all()

    # Compare finite values
    valid_mask = ~np.isnan(rust_out) & ~np.isnan(py_out)
    assert np.sum(valid_mask) > 50
    np.testing.assert_allclose(rust_out[valid_mask], py_out[valid_mask], rtol=1e-7, atol=1e-7)

    # Test constant series in window returns NaN without error
    const_x = np.ones(20)
    const_y = np.arange(20, dtype=float)
    rust_const = rolling_corr_f64(const_x, const_y, 5)
    assert rust_const is not None
    assert np.isnan(rust_const).all()


def test_monte_carlo_simulate_determinism():
    returns = np.array([0.01, -0.005, 0.02, -0.01, 0.015, -0.02, 0.008, 0.03, -0.012, 0.005])
    res1 = monte_carlo_simulate_f64(
        returns,
        num_simulations=500,
        initial_equity=10000.0,
        ruin_drawdown_pct=0.30,
        mode_code=0,
        block_size=3,
        seed=42,
    )
    res2 = monte_carlo_simulate_f64(
        returns,
        num_simulations=500,
        initial_equity=10000.0,
        ruin_drawdown_pct=0.30,
        mode_code=0,
        block_size=3,
        seed=42,
    )
    assert res1 is not None and res2 is not None
    max_dds1, final_eqs1, ruin1 = res1
    max_dds2, final_eqs2, ruin2 = res2

    np.testing.assert_array_equal(max_dds1, max_dds2)
    np.testing.assert_array_equal(final_eqs1, final_eqs2)
    assert ruin1 == ruin2


def test_monte_carlo_stress_tester_integration():
    tester = MonteCarloStressTester(seed=42)
    trade_returns = [0.02, -0.01, 0.015, -0.005, 0.03, -0.02, 0.01, -0.008, 0.025, -0.015]
    result = tester.simulate_trade_sequence(
        trade_returns,
        num_simulations=1000,
        initial_equity=10000.0,
        ruin_drawdown_pct=0.40,
        mode="bootstrap",
    )
    assert result["is_valid"] is True
    assert result["num_simulations"] == 1000
    assert result["var_95_drawdown_pct"] >= 0.0
    assert result["max_simulated_dd_pct"] >= result["var_95_drawdown_pct"]
    assert "median_p50" in result["final_equity_distribution"]


def test_yang_zhang_parity():
    np.random.seed(101)
    n = 60
    window = 14
    close = 100.0 + np.cumsum(np.random.normal(0, 1, n))
    high = close + np.random.uniform(0.5, 2.0, n)
    low = close - np.random.uniform(0.5, 2.0, n)
    open_p = close + np.random.uniform(-0.5, 0.5, n)

    yz_arr = yang_zhang_f64(open_p, high, low, close, window=window)
    assert yz_arr is not None
    assert len(yz_arr) == n
    assert np.isnan(yz_arr[:window]).all()
    assert (yz_arr[window:] >= 0.0).all()
    assert (yz_arr[window:] > 0.0).any()

    # Pure-Python/NumPy Yang-Zhang reference verification (F1-MED-04)
    o = np.clip(open_p.astype(np.float64), 1e-6, None)
    h = np.clip(high.astype(np.float64), 1e-6, None)
    low_arr = np.clip(low.astype(np.float64), 1e-6, None)
    c = np.clip(close.astype(np.float64), 1e-6, None)

    log_oc = np.log(c / o)
    log_co_prev = np.full(n, np.nan, dtype=np.float64)
    log_co_prev[1:] = np.log(o[1:] / c[:-1])
    log_ho = np.log(h / o)
    log_lo = np.log(low_arr / o)
    log_hc = np.log(h / c)
    log_lc = np.log(low_arr / c)
    rs_bar = log_ho * log_hc + log_lo * log_lc

    k = 0.34 / (1.34 + (window + 1) / (window - 1))
    py_yz = np.full(n, np.nan, dtype=np.float64)
    for t in range(window, n):
        sl = slice(t - window + 1, t + 1)
        overnight_var = float(np.var(log_co_prev[sl], ddof=1))
        oc_var = float(np.var(log_oc[sl], ddof=1))
        rs_mean = float(np.mean(rs_bar[sl]))
        py_yz[t] = float(np.sqrt(max(0.0, overnight_var + k * oc_var + (1.0 - k) * rs_mean)))

    np.testing.assert_allclose(yz_arr[window:], py_yz[window:], rtol=1e-6, atol=1e-6)


def test_stochastic_parity():
    np.random.seed(202)
    n = 50
    close = 100.0 + np.cumsum(np.random.normal(0, 1, n))
    high = close + np.random.uniform(0.5, 2.0, n)
    low = close - np.random.uniform(0.5, 2.0, n)

    res = stochastic_f64(high, low, close, k_period=14, d_period=3)
    assert res is not None
    k, d = res
    assert len(k) == n
    assert len(d) == n
    # Warmup NaNs
    assert np.isnan(k[:13]).all()
    assert (k[13:] >= 0.0).all() and (k[13:] <= 100.0).all()
    assert (d[15:] >= 0.0).all() and (d[15:] <= 100.0).all()


def test_macd_parity():
    np.random.seed(303)
    n = 80
    close = 100.0 + np.cumsum(np.random.normal(0, 1, n))

    res = macd_f64(close, fast_period=12, slow_period=26, signal_period=9)
    assert res is not None
    m_line, s_line, h_diff = res
    assert len(m_line) == n
    assert np.isnan(m_line[:25]).all()
    assert not np.isnan(m_line[25:]).any()
    sig_start = 25 + 9 - 1
    assert np.isnan(s_line[:sig_start]).all()
    assert not np.isnan(s_line[sig_start:]).any()
    # Hist = macd - signal
    np.testing.assert_allclose(h_diff[sig_start:], m_line[sig_start:] - s_line[sig_start:], rtol=1e-12)


def test_ts_argmax_argmin_parity():
    np.random.seed(404)
    arr = np.array([10.0, 30.0, 20.0, 5.0, 40.0, 15.0, 25.0])
    w = 3
    max_idx = ts_argmax_f64(arr, w)
    min_idx = ts_argmin_f64(arr, w)
    assert max_idx is not None and min_idx is not None
    assert np.isnan(max_idx[:2]).all()
    assert np.isnan(min_idx[:2]).all()

    # Index 2: [10, 30, 20] -> max 30 at offset 1, min 10 at offset 0
    assert max_idx[2] == 1.0
    assert min_idx[2] == 0.0
    # Index 3: [30, 20, 5] -> max 30 at offset 0, min 5 at offset 2
    assert max_idx[3] == 0.0
    assert min_idx[3] == 2.0
    # Index 4: [20, 5, 40] -> max 40 at offset 2, min 5 at offset 1
    assert max_idx[4] == 2.0
    assert min_idx[4] == 1.0


def test_polars_stochastic_and_macd_rust_vs_fallback_parity(monkeypatch):
    rng = np.random.default_rng(777)
    n = 60
    close = 100.0 + np.cumsum(rng.normal(0, 0.8, size=n))
    high = close + rng.uniform(0.2, 1.5, size=n)
    low = close - rng.uniform(0.2, 1.5, size=n)
    # Inject flat-bar region (indices 25..35) to verify identical 50.0 handling
    high[25:35] = 105.0
    low[25:35] = 105.0
    close[25:35] = 105.0

    monkeypatch.delenv("MONIKA_DISABLE_RUST_ACCEL", raising=False)
    stoch_rust = compute_stochastic_polars(pl.Series("high", high), low, close, k_period=5, d_period=3)
    macd_rust = compute_macd_polars(pl.Series("close", close), fast=6, slow=12, signal=4)

    monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
    stoch_fb = compute_stochastic_polars(pl.Series("high", high), low, close, k_period=5, d_period=3)
    macd_fb = compute_macd_polars(pl.Series("close", close), fast=6, slow=12, signal=4)

    for col in ("stoch_k", "stoch_d"):
        r_arr = stoch_rust[col].to_numpy()
        f_arr = stoch_fb[col].to_numpy()
        r_nan = np.isnan(r_arr)
        f_nan = np.isnan(f_arr)
        np.testing.assert_array_equal(r_nan, f_nan)
        np.testing.assert_allclose(r_arr[~r_nan], f_arr[~f_nan], atol=1e-9)

    for col in ("macd", "macd_signal", "macd_diff"):
        r_arr = macd_rust[col].to_numpy()
        f_arr = macd_fb[col].to_numpy()
        r_nan = np.isnan(r_arr)
        f_nan = np.isnan(f_arr)
        np.testing.assert_array_equal(r_nan, f_nan)
        np.testing.assert_allclose(r_arr[~r_nan], f_arr[~f_nan], atol=1e-9)


def test_sma_nan_recovery_and_yang_zhang_non_finite():
    arr = np.array([1.0, 2.0, np.nan, 4.0, 5.0, 6.0, 7.0], dtype=np.float64)
    out = sma_f64(arr, 3)
    assert out is not None
    assert np.isnan(out[2]) and np.isnan(out[3]) and np.isnan(out[4])
    # Once NaN exits rolling window at index 5 ([4, 5, 6]), SMA must recover
    assert out[5] == pytest.approx(5.0)
    assert out[6] == pytest.approx(6.0)

    bad = np.full(30, 10.0, dtype=np.float64)
    bad[5] = np.nan
    good = np.full(30, 10.0, dtype=np.float64)
    yz_bad = yang_zhang_f64(bad, good, good, good, window=14)
    assert yz_bad is not None
    # Windows containing corrupted bar 5 (indices 14..18 for 14-bar lookback) fail closed as NaN
    assert np.isnan(yz_bad[14:19]).all()
    # Once corrupted bar leaves the window at index 19, Yang-Zhang recovers cleanly
    assert np.allclose(yz_bad[19:], 0.0)


def test_wave2_canonical_bundle_dst_vwap_and_guards(monkeypatch):
    from monika.core.native._bundle_ffi import (
        BUNDLE_FLAG_EXTENDED,
        BUNDLE_FLAG_OBV,
        BUNDLE_FLAG_YZ_AC1,
        compute_canonical_bundle_f64,
    )
    from monika.core.native._ffi_loader import index_to_local_day_codes_i64

    idx = pd.date_range("2025-11-01 20:00", periods=120, freq="1h", tz="US/Eastern")
    rng = np.random.default_rng(2025)
    closes = 100.0 + np.cumsum(rng.normal(0.0, 0.5, size=120))
    opens = closes - rng.normal(0.0, 0.2, size=120)
    highs = np.maximum(opens, closes) + rng.uniform(0.1, 0.8, size=120)
    lows = np.minimum(opens, closes) - rng.uniform(0.1, 0.8, size=120)
    vols = rng.uniform(100.0, 1000.0, size=120)
    day_codes = index_to_local_day_codes_i64(idx)
    assert day_codes is not None

    monkeypatch.delenv("MONIKA_DISABLE_RUST_ACCEL", raising=False)
    res = compute_canonical_bundle_f64(
        opens, highs, lows, closes, vols, day_codes=day_codes, sma_periods=(10, 20), ema_periods=(9, 21)
    )
    assert res is not None
    assert set(res.keys()) >= {
        "sma_10",
        "sma_20",
        "ema_9",
        "ema_21",
        "rsi",
        "macd",
        "bb_pct_b",
        "bb_width",
        "obv",
        "yang_zhang",
        "ac1",
        "vwap",
        "supertrend",
        "donchian_upper",
        "keltner_upper",
        "ichimoku_tenkan",
    }
    # Verify local-TZ DST VWAP resets on first bar of each US/Eastern calendar day
    typical = (highs + lows + closes) / 3.0
    day_changes = np.flatnonzero(np.diff(day_codes) != 0) + 1
    assert len(day_changes) >= 3
    for dc in day_changes:
        assert res["vwap"][dc] == pytest.approx(typical[dc], abs=1e-10)

    # Tail slicing & reduced flag mask
    tail = compute_canonical_bundle_f64(
        opens,
        highs,
        lows,
        closes,
        vols,
        sma_periods=(),
        ema_periods=(),
        n_tail=10,
        flags=0,
    )
    assert tail is not None
    assert tail["rsi"].shape == (10,)
    assert "vwap" not in tail and "obv" not in tail and "yang_zhang" not in tail
    np.testing.assert_allclose(tail["rsi"], res["rsi"][-10:], equal_nan=True)

    # Fail-closed invalid inputs
    assert compute_canonical_bundle_f64(opens[:5], highs, lows, closes, vols) is None
    assert compute_canonical_bundle_f64(np.array([]), np.array([]), np.array([]), np.array([]), np.array([])) is None
    assert compute_canonical_bundle_f64(opens, highs, lows, closes, vols, n_tail=0) is None
    assert compute_canonical_bundle_f64(opens, highs, lows, closes, vols, day_codes=day_codes[:5]) is None

    # Minimal OBV + YZ/AC1 only flags
    mid = compute_canonical_bundle_f64(opens, highs, lows, closes, vols, flags=BUNDLE_FLAG_OBV | BUNDLE_FLAG_YZ_AC1)
    assert mid is not None and "obv" in mid and "yang_zhang" in mid and "vwap" not in mid
    ext = compute_canonical_bundle_f64(opens, highs, lows, closes, vols, flags=BUNDLE_FLAG_EXTENDED)
    assert ext is not None and "vwap" in ext and "obv" not in ext

    # Verify TechnicalIndicatorCalculator._compute_all parity Rust vs fallback
    from monika.domain.indicators.technical import TechnicalIndicatorCalculator

    df = pd.DataFrame({"open": opens, "high": highs, "low": lows, "close": closes, "volume": vols}, index=idx)
    calc = TechnicalIndicatorCalculator()
    ti_rust = calc._compute_all(df, include_json=False)
    monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
    ti_fb = calc._compute_all(df, include_json=False)
    last_ts = max(ti_rust.keys())
    rust_map = {e["name"]: e["value"] for e in ti_rust[last_ts]}
    fb_map = {e["name"]: e["value"] for e in ti_fb[last_ts]}
    assert set(rust_map.keys()) == set(fb_map.keys())
    for key in ("RSI_14", "ATR_14", "OBV"):
        assert key in rust_map
        assert rust_map[key] == pytest.approx(fb_map[key], rel=1e-4, abs=1e-4)


def test_wave2_smc_advanced_and_order_blocks_parity(monkeypatch):
    from monika.core.native._smc_advanced_ffi import (
        detect_breaker_blocks_f64,
        detect_equal_levels_f64,
        smc_rasterize_active_masks_i64,
    )
    from monika.domain.indicators.smc.order_blocks import detect_breaker_blocks

    monkeypatch.delenv("MONIKA_DISABLE_RUST_ACCEL", raising=False)
    prices = np.array([100.0, 100.02, 105.0, 100.01, 105.02], dtype=np.float64)
    tols = np.full(5, 0.05, dtype=np.float64)
    eq = detect_equal_levels_f64(prices, tols, min_touches=2)
    assert eq is not None
    gids, avgs, _ltols, cnts = eq
    assert cnts.tolist() == [3, 2]
    assert gids.tolist() == [0, 0, 1, 0, 1]
    assert avgs[0] == pytest.approx(100.01, abs=1e-9)
    assert detect_equal_levels_f64(prices, tols[:2]) is None
    assert detect_equal_levels_f64(prices, tols, min_touches=1) is None
    assert detect_equal_levels_f64(np.array([], dtype=np.float64), np.array([], dtype=np.float64)) is not None

    # Rasterizer interval + pulse + empty guards
    bar_ts = np.arange(10, dtype=np.int64) * 10
    r_int = smc_rasterize_active_masks_i64(
        bar_ts,
        np.array([10, 30], dtype=np.int64),
        np.array([1, 2], dtype=np.uint8),
        end_ts_ns=np.array([40, np.iinfo(np.int64).max], dtype=np.int64),
    )
    assert r_int is not None
    bull, bear = r_int
    assert bull.tolist() == [0, 1, 1, 1, 0, 0, 0, 0, 0, 0]
    assert bear.tolist() == [0, 0, 0, 1, 1, 1, 1, 1, 1, 1]

    r_pulse = smc_rasterize_active_masks_i64(
        bar_ts,
        np.array([10], dtype=np.int64),
        np.array([1], dtype=np.uint8),
        start_bar_lag=5,
        fixed_pulse_bars=5,
    )
    assert r_pulse is not None
    assert r_pulse[0].tolist() == [0, 0, 0, 0, 0, 0, 1, 1, 1, 1]
    assert smc_rasterize_active_masks_i64(bar_ts, np.array([10], dtype=np.int64), np.array([1], dtype=np.uint8)) is None
    assert (
        smc_rasterize_active_masks_i64(
            np.array([], dtype=np.int64), np.array([], dtype=np.int64), np.array([], dtype=np.uint8), fixed_pulse_bars=5
        )
        is not None
    )

    # Breaker blocks: empty swings guard + Rust vs Python parity
    idx = pd.date_range("2025-01-01", periods=10, freq="1h", tz="UTC")
    df = pd.DataFrame(
        {
            "high": [102, 101, 100, 99, 100.5, 99.5, 101, 102, 101, 100],
            "low": [100, 99, 98, 97, 98.5, 98, 99, 100, 99, 98],
            "close": [101, 100, 98.5, 97.5, 99, 98.8, 100.2, 101.5, 100, 99],
        },
        index=idx,
    )
    obs = [{"type": "bullish", "price_low": 99.0, "price_high": 101.0, "time": str(idx[0])}]
    swings = [
        {"type": "swing_low", "price": 99.0, "time": str(idx[0])},
        {"type": "swing_low", "price": 97.0, "time": str(idx[1])},
    ]
    br_rust = detect_breaker_blocks(df, obs, swings=swings)
    monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
    br_fb = detect_breaker_blocks(df, obs, swings=swings)
    assert len(br_rust) == len(br_fb) == 1
    assert br_rust[0] == br_fb[0]
    monkeypatch.delenv("MONIKA_DISABLE_RUST_ACCEL", raising=False)
    empty_sw = detect_breaker_blocks_f64(
        df["high"].to_numpy(dtype=np.float64),
        df["low"].to_numpy(dtype=np.float64),
        df["close"].to_numpy(dtype=np.float64),
        idx.as_unit("ns").asi8,
        np.array([1], dtype=np.uintp),
        np.array([1], dtype=np.uint8),
        np.array([101.0], dtype=np.float64),
        np.array([99.0], dtype=np.float64),
    )
    assert empty_sw is not None and int(empty_sw[4][0]) == 0


def test_wave2_time_series_1d_fast_paths(monkeypatch):
    from monika.domain.indicators.primitives.time_series import decay_linear, ts_argmax, ts_argmin, ts_rank

    for n_len in (3, 5, 20):
        rng = np.random.default_rng(100 + n_len)
        s = pd.Series(rng.normal(10.0, 2.0, size=n_len), name="x")
        for fn in (ts_rank, ts_argmax, ts_argmin, decay_linear):
            monkeypatch.delenv("MONIKA_DISABLE_RUST_ACCEL", raising=False)
            r_out = fn(s, 5)
            monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
            f_out = fn(s, 5)
            np.testing.assert_allclose(
                r_out.to_numpy(dtype=float), f_out.to_numpy(dtype=float), atol=1e-9, equal_nan=True
            )


def test_wave2_ffi_error_and_retry_branches(monkeypatch):
    import ctypes as _ct
    import types

    from monika.core.native import _bundle_ffi, _ffi_loader, _smc_advanced_ffi

    empty_lib = types.SimpleNamespace()
    _bundle_ffi.register_signatures(empty_lib)
    _smc_advanced_ffi.register_signatures(empty_lib)

    arr1d = np.arange(10, dtype=np.float64)
    assert _bundle_ffi.compute_canonical_bundle_f64(arr1d.reshape(2, 5), arr1d, arr1d, arr1d, arr1d) is None

    def _always_fail(*_args):
        return -1

    stub_bundle_fail = types.SimpleNamespace(monika_compute_canonical_bundle_f64=_always_fail)
    monkeypatch.setattr(_ffi_loader, "_load_library", lambda: stub_bundle_fail)
    assert _bundle_ffi.compute_canonical_bundle_f64(arr1d, arr1d, arr1d, arr1d, arr1d) is None

    stub_smc_fail = types.SimpleNamespace(
        monika_detect_equal_levels_f64=_always_fail,
        monika_detect_breaker_blocks_f64=_always_fail,
        monika_smc_rasterize_active_masks_i64=_always_fail,
    )
    monkeypatch.setattr(_ffi_loader, "_load_library", lambda: stub_smc_fail)
    assert _smc_advanced_ffi.detect_equal_levels_f64(arr1d, arr1d, min_touches=2) is None
    assert (
        _smc_advanced_ffi.detect_breaker_blocks_f64(
            arr1d.reshape(2, 5),
            arr1d,
            arr1d,
            np.arange(10, dtype=np.int64),
            np.array([0], dtype=np.uintp),
            np.array([1], dtype=np.uint8),
            np.array([2.0]),
            np.array([1.0]),
        )
        is None
    )
    assert (
        _smc_advanced_ffi.detect_breaker_blocks_f64(
            arr1d,
            arr1d[:5],
            arr1d,
            np.arange(10, dtype=np.int64),
            np.array([0], dtype=np.uintp),
            np.array([1], dtype=np.uint8),
            np.array([2.0]),
            np.array([1.0]),
        )
        is None
    )
    assert (
        _smc_advanced_ffi.detect_breaker_blocks_f64(
            arr1d,
            arr1d,
            arr1d,
            np.arange(10, dtype=np.int64),
            np.array([0], dtype=np.uintp),
            np.array([1], dtype=np.uint8),
            np.array([2.0]),
            np.array([1.0]),
            low_swing_ts_ns=np.array([1, 2], dtype=np.int64),
            low_swing_prices=np.array([1.0]),
        )
        is None
    )
    assert (
        _smc_advanced_ffi.detect_breaker_blocks_f64(
            arr1d,
            arr1d,
            arr1d,
            np.arange(10, dtype=np.int64),
            np.array([0], dtype=np.uintp),
            np.array([1], dtype=np.uint8),
            np.array([2.0]),
            np.array([1.0]),
        )
        is None
    )
    ts = np.arange(10, dtype=np.int64)
    assert (
        _smc_advanced_ffi.smc_rasterize_active_masks_i64(
            ts, np.array([1, 2], dtype=np.int64), np.array([1], dtype=np.uint8), fixed_pulse_bars=2
        )
        is None
    )
    assert (
        _smc_advanced_ffi.smc_rasterize_active_masks_i64(
            ts,
            np.array([1], dtype=np.int64),
            np.array([1], dtype=np.uint8),
            end_ts_ns=np.array([1, 2], dtype=np.int64),
        )
        is None
    )
    assert (
        _smc_advanced_ffi.smc_rasterize_active_masks_i64(
            ts, np.array([1], dtype=np.int64), np.array([1], dtype=np.uint8), fixed_pulse_bars=2
        )
        is None
    )

    state = {"calls": 0}

    def _eq_retry(*args):
        out_ng_ptr = _ct.cast(args[9], _ct.POINTER(_ct.c_size_t))
        state["calls"] += 1
        if state["calls"] == 1:
            out_ng_ptr[0] = 2
            return -2
        out_ng_ptr[0] = 1
        return 0

    stub_retry = types.SimpleNamespace(monika_detect_equal_levels_f64=_eq_retry)
    monkeypatch.setattr(_ffi_loader, "_load_library", lambda: stub_retry)
    retried = _smc_advanced_ffi.detect_equal_levels_f64(arr1d, arr1d, min_touches=2)
    assert retried is not None and len(retried[3]) == 1

    monkeypatch.setattr(_ffi_loader, "_load_library", lambda: None)
    assert _smc_advanced_ffi.detect_equal_levels_f64(arr1d, arr1d, min_touches=2) is None
    assert (
        _smc_advanced_ffi.smc_rasterize_active_masks_i64(
            ts, np.array([1], dtype=np.int64), np.array([1], dtype=np.uint8), fixed_pulse_bars=2
        )
        is None
    )


def test_wave3_mc_thread_invariance(monkeypatch):
    rng = np.random.default_rng(314)
    returns = rng.normal(0.001, 0.02, size=80)
    for mode in (0, 1, 2):
        baseline = None
        for n_thr in ("1", "2", "4", "8"):
            monkeypatch.setenv("MONIKA_RUST_THREADS", n_thr)
            res = monte_carlo_simulate_f64(
                returns,
                num_simulations=256,
                initial_equity=10000.0,
                ruin_drawdown_pct=0.25,
                mode_code=mode,
                block_size=4,
                seed=777,
            )
            assert res is not None
            if baseline is None:
                baseline = res
            else:
                np.testing.assert_array_equal(res[0], baseline[0])
                np.testing.assert_array_equal(res[1], baseline[1])
                assert res[2] == baseline[2]


def test_wave3_cross_sectional_skew_and_alpha1d_parity(monkeypatch):
    from monika.core.native import _alpha_ffi, _ffi_loader, _stats_ffi
    from monika.domain.indicators.alpha_zoo.registry import FactorRegistry
    from monika.domain.indicators.primitives.cross_sectional import industry_neutralize, rank, scale, zscore

    rng = np.random.default_rng(99)
    arr = rng.normal(5.0, 2.0, size=(30, 6))
    arr[2, 1] = np.nan
    arr[5, 2] = np.inf
    arr[8, :] = 3.0
    df = pd.DataFrame(arr, columns=list("ABCDEF"))
    sector_static = pd.DataFrame([["Tech", "Tech", "Fin", "Fin", "Ind", "Ind"]] * 30, columns=df.columns)

    for fn in (rank, zscore, scale):
        monkeypatch.delenv("MONIKA_DISABLE_RUST_ACCEL", raising=False)
        r_df = fn(df)
        monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
        f_df = fn(df)
        np.testing.assert_allclose(r_df.to_numpy(), f_df.to_numpy(), atol=1e-12, equal_nan=True)

    monkeypatch.delenv("MONIKA_DISABLE_RUST_ACCEL", raising=False)
    rn = industry_neutralize(df, {"sector": sector_static})
    monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
    fn_df = industry_neutralize(df, {"sector": sector_static})
    np.testing.assert_allclose(rn.to_numpy(), fn_df.to_numpy(), atol=1e-12, equal_nan=True)

    # Skewness parity (including constant window)
    monkeypatch.delenv("MONIKA_DISABLE_RUST_ACCEL", raising=False)
    sk_arr = rng.normal(0.0, 1.0, size=(80, 3))
    sk_arr[10:25, 0] = 4.0
    sk_df = pd.DataFrame(sk_arr, columns=["A", "B", "C"])
    r_skew = _stats_ffi.ts_skew_2d_f64(sk_arr, 10)
    f_skew = sk_df.rolling(10, min_periods=10).skew().to_numpy()
    assert r_skew is not None
    assert r_skew[20, 0] == 0.0
    np.testing.assert_allclose(r_skew[25:, :], f_skew[25:, :], atol=1e-9, equal_nan=True)
    assert _stats_ffi.ts_skew_2d_f64(sk_arr, 2) is None
    assert _stats_ffi.ts_skew_2d_f64(np.array([1.0, 2.0]), 5) is None

    # All 27 live 1D alpha factors parity vs FactorRegistry.compute(strict_masking=True)
    n = 280
    idx = pd.date_range("2024-01-01", periods=n, freq="1D", tz="UTC")
    close = 100.0 + np.cumsum(rng.normal(0.05, 1.2, size=n))
    open_ = close + rng.normal(0.0, 0.4, size=n)
    high = np.maximum(open_, close) + rng.uniform(0.2, 1.2, size=n)
    low = np.minimum(open_, close) - rng.uniform(0.2, 1.2, size=n)
    vol = rng.uniform(500.0, 2000.0, size=n)
    vwap = (high + low + close) / 3.0
    ohlcv = pd.DataFrame(
        {"open": open_, "high": high, "low": low, "close": close, "volume": vol, "vwap": vwap},
        index=idx,
    )
    a_res = _alpha_ffi.alpha_1d_batch_f64(
        open_, high, low, close, vol, list(_alpha_ffi.ALPHA1D_FACTOR_NAMES), vwap=vwap
    )
    assert a_res is not None
    names, mat = a_res
    assert len(names) == 27 and mat.shape == (27, n)
    for row_i, fname in enumerate(names):
        py_series = FactorRegistry.compute(fname, ohlcv, strict_masking=True)
        py_arr = py_series.to_numpy(dtype=np.float64, na_value=np.nan)
        np.testing.assert_allclose(mat[row_i], py_arr, rtol=1e-5, atol=1e-5, equal_nan=True)

    # _alpha_ffi error/edge branches for 100% coverage
    import types

    _alpha_ffi.register_signatures(types.SimpleNamespace())
    assert _alpha_ffi.cs_rank_2d_f64(np.array([1.0, 2.0])) is None
    assert _alpha_ffi.cs_scale_2d_f64(np.array([1.0, 2.0])) is None
    assert _alpha_ffi.cs_indneutralize_2d_f64(np.array([1.0, 2.0]), np.array([0], dtype=np.int32), 1) is None
    assert _alpha_ffi.cs_indneutralize_2d_f64(arr, np.array([0], dtype=np.int32), 1, is_static=True) is None
    assert _alpha_ffi.alpha_1d_batch_f64(open_, high, low, close, vol, ["nonexistent_factor"]) is None
    assert _alpha_ffi.alpha_1d_batch_f64(open_.reshape(2, -1), high, low, close, vol, ["alpha101_006"]) is None
    assert _alpha_ffi.alpha_1d_batch_f64(open_[:5], high, low, close, vol, ["alpha101_006"]) is None
    assert _alpha_ffi.alpha_1d_batch_f64(open_, high, low, close, vol, ["alpha101_006"], vwap=vwap[:5]) is None

    def _fail(*_a):
        return -1

    monkeypatch.setattr(_ffi_loader, "_load_library", lambda: types.SimpleNamespace(monika_alpha_1d_batch_f64=_fail))
    assert _alpha_ffi.alpha_1d_batch_f64(open_, high, low, close, vol, ["alpha101_006"]) is None
    monkeypatch.setattr(_ffi_loader, "_load_library", lambda: None)
    assert _alpha_ffi.cs_rank_2d_f64(arr) is None
    assert _alpha_ffi.cs_scale_2d_f64(arr) is None
    assert _alpha_ffi.cs_indneutralize_2d_f64(arr, np.zeros(6, dtype=np.int32), 1) is None
    assert _alpha_ffi.alpha_1d_batch_f64(open_, high, low, close, vol, ["alpha101_006"]) is None
    assert _stats_ffi.ts_skew_2d_f64(sk_arr, 10) is None


def test_wave4_bootstrap_calib_corr_align_and_metrics(monkeypatch):
    import types

    from monika.application.calibration.confidence_calibrator import fit_isotonic_pav, fit_platt_scaling
    from monika.core.native import _calib_corr_ffi, _ffi_loader, _portfolio_ffi
    from monika.domain.market.dynamic_correlation import calculate_pearson_correlation

    # Dual-mode Sharpe epsilon fix: constant returns MUST give 0.0 (not ~5e15!)
    const_rets = np.full(40, 0.01, dtype=np.float64)
    monkeypatch.delenv("MONIKA_DISABLE_RUST_ACCEL", raising=False)
    m_rust = _portfolio_ffi.sim_performance_summary_f64(const_rets)
    monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
    m_fb = _portfolio_ffi.sim_performance_summary_f64(const_rets)
    assert m_rust is not None and m_fb is not None
    assert m_rust["per_trade_sharpe"] == 0.0
    assert m_fb["per_trade_sharpe"] == 0.0
    monkeypatch.delenv("MONIKA_DISABLE_RUST_ACCEL", raising=False)

    # Weekly bootstrap + MC
    wb = _calib_corr_ffi.weekly_bootstrap_and_mc_f64(
        np.array([0.02, -0.01, 0.03, 0.01, -0.005]),
        np.array([0.01, -0.02, 0.03, -0.01, 0.02]),
        bootstrap_iters=200,
        mc_iters=200,
        ruin_dd_pct=10.0,
        seed=42,
    )
    assert wb is not None and wb["mc_var99_dd"] >= wb["mc_var95_dd"]

    # Platt scaling & PAV parity Rust vs Python
    probs = [0.1, 0.15, 0.2, 0.35, 0.45, 0.55, 0.65, 0.7, 0.85, 0.9]
    outs = [0, 0, 0, 1, 0, 1, 0, 1, 1, 1]
    monkeypatch.delenv("MONIKA_DISABLE_RUST_ACCEL", raising=False)
    pl_r = fit_platt_scaling(probs, outs)
    pav_r = fit_isotonic_pav(probs, outs)
    monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
    pl_f = fit_platt_scaling(probs, outs)
    pav_f = fit_isotonic_pav(probs, outs)
    assert pl_r == pl_f
    assert pav_r == pav_f

    # Pearson & EWMA corr parity vs pandas adjust=True, ignore_na=False
    monkeypatch.delenv("MONIKA_DISABLE_RUST_ACCEL", raising=False)
    assert calculate_pearson_correlation(probs, [float(x) for x in outs]) == pytest.approx(
        _calib_corr_ffi.pearson_pair_f64(probs, [float(x) for x in outs]) or 0.0
    )
    rng = np.random.default_rng(12)
    a = rng.normal(0.0, 1.0, size=50)
    b = a * 0.6 + rng.normal(0.0, 0.8, size=50)
    a[10] = np.nan
    b[25] = np.nan
    r_ewma = _calib_corr_ffi.ewma_corr_pair_f64(a, b, span=10, min_periods=3)
    p_ewma = float(pd.Series(a).ewm(span=10, min_periods=3, adjust=True, ignore_na=False).corr(pd.Series(b)).iloc[-1])
    assert r_ewma is not None and r_ewma == pytest.approx(p_ewma, abs=1e-10)
    mat = np.column_stack([a, b, -a])
    rmat = _calib_corr_ffi.ewma_corr_matrix_f64(mat, span=10, min_periods=3)
    assert rmat is not None and rmat.shape == (3, 3) and rmat[0, 1] == pytest.approx(p_ewma, abs=1e-10)

    # Multi-asset k-way align with 1D flat reshape
    t1 = np.array([10, 30, 50], dtype=np.int64)
    t2 = np.array([20, 30, 40, 50], dtype=np.int64)
    aligned = _calib_corr_ffi.align_multi_asset_i64([t1, t2])
    assert aligned is not None
    grid, idx_map = aligned
    assert grid.tolist() == [10, 20, 30, 40, 50]
    assert idx_map.tolist() == [[0, -1, 1, -1, 2], [-1, 0, 1, 2, 3]]
    empty_al = _calib_corr_ffi.align_multi_asset_i64([np.array([], dtype=np.int64)])
    assert empty_al is not None and empty_al[0].size == 0

    # _calib_corr_ffi error/edge branches for 100% coverage
    _calib_corr_ffi.register_signatures(types.SimpleNamespace())
    assert _calib_corr_ffi.weekly_bootstrap_and_mc_f64(np.array([1.0]).reshape(1, 1), np.array([1.0])) is None
    assert _calib_corr_ffi.weekly_bootstrap_and_mc_f64(np.array([]), np.array([1.0])) is None
    assert _calib_corr_ffi.fit_platt_scaling_f64(np.array([1.0]).reshape(1, 1), np.array([1], dtype=np.uint8)) is None
    assert _calib_corr_ffi.fit_platt_scaling_f64(np.array([1.0, 2.0]), np.array([1], dtype=np.uint8)) is None
    assert _calib_corr_ffi.fit_isotonic_pav_f64(np.array([1.0]).reshape(1, 1), np.array([1], dtype=np.uint8)) is None
    assert _calib_corr_ffi.fit_isotonic_pav_f64(np.array([1.0, 2.0]), np.array([1], dtype=np.uint8)) is None
    assert _calib_corr_ffi.fit_isotonic_pav_f64(np.array([]), np.array([], dtype=np.uint8)) == []
    assert _calib_corr_ffi.pearson_pair_f64(np.array([1.0]), np.array([1.0, 2.0])) is None
    assert _calib_corr_ffi.ewma_corr_pair_f64(np.array([1.0]), np.array([1.0]), span=0) is None
    assert _calib_corr_ffi.ewma_corr_pair_f64(np.array([1.0]), np.array([1.0, 2.0]), span=3) is None
    assert _calib_corr_ffi.ewma_corr_matrix_f64(np.array([1.0, 2.0]), span=3) is None
    assert _calib_corr_ffi.ewma_corr_matrix_f64(mat, span=0) is None

    def _fail(*_a):
        return -1

    stub_fail = types.SimpleNamespace(
        monika_weekly_bootstrap_and_mc_f64=_fail,
        monika_fit_platt_scaling_f64=_fail,
        monika_fit_isotonic_pav_f64=_fail,
        monika_align_multi_asset_i64=_fail,
    )
    monkeypatch.setattr(_ffi_loader, "_load_library", lambda: stub_fail)
    assert _calib_corr_ffi.weekly_bootstrap_and_mc_f64(np.array([1.0]), np.array([1.0])) is None
    assert _calib_corr_ffi.fit_platt_scaling_f64(np.array([0.5]), np.array([1], dtype=np.uint8)) is None
    assert _calib_corr_ffi.fit_isotonic_pav_f64(np.array([0.5]), np.array([1], dtype=np.uint8)) is None
    assert _calib_corr_ffi.align_multi_asset_i64([t1, t2]) is None

    monkeypatch.setattr(_ffi_loader, "_load_library", lambda: None)
    assert _calib_corr_ffi.weekly_bootstrap_and_mc_f64(np.array([1.0]), np.array([1.0])) is None
    assert _calib_corr_ffi.fit_platt_scaling_f64(np.array([0.5]), np.array([1], dtype=np.uint8)) is None
    assert _calib_corr_ffi.fit_isotonic_pav_f64(np.array([0.5]), np.array([1], dtype=np.uint8)) is None
    assert _calib_corr_ffi.pearson_pair_f64(np.array([1.0]), np.array([1.0])) is None
    assert _calib_corr_ffi.ewma_corr_pair_f64(np.array([1.0]), np.array([1.0]), span=3) is None
    assert _calib_corr_ffi.ewma_corr_matrix_f64(mat, span=3) is None
    assert _calib_corr_ffi.align_multi_asset_i64([t1, t2]) is None


def test_wave5_security_text_dedup_and_ac_parity(monkeypatch):
    import types

    from monika.core.native import _ffi_loader, _security_ffi
    from monika.core.primitives.currency_tags import extract_currency_tags
    from monika.core.security.log_redactor import redact_sensitive_text
    from monika.core.security.terminal_guard import is_hardline_blocked_command

    # 0% FN proof across ALL secret redaction & terminal blocklist triggers
    secret_samples = [
        "sk-1234567890abcdefghij",
        "AIzaSyA123456789012345678901234567890",
        "gsk_12345678901234567890123456",
        "tvly-1234567890abcdefghij",
        "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.abc",
        "postgres://admin:secret123@db.local:5432/monika",
        "123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw",
        "-----BEGIN PRIVATE KEY-----",
    ]
    for sample in secret_samples:
        monkeypatch.delenv("MONIKA_DISABLE_RUST_ACCEL", raising=False)
        assert _security_ffi.log_redact_needs_scan_utf8(sample) is True
        r_red = redact_sensitive_text(sample)
        monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
        f_red = redact_sensitive_text(sample)
        assert r_red == f_red

    monkeypatch.delenv("MONIKA_DISABLE_RUST_ACCEL", raising=False)
    assert _security_ffi.log_redact_needs_scan_utf8("") is False
    assert _security_ffi.log_redact_needs_scan_utf8("EURUSD closed 1.0845 spread 0.6") is False
    assert _security_ffi.terminal_guard_needs_check_utf8("ls -la src/") is False
    assert _security_ffi.terminal_guard_needs_check_utf8("rm\t-rf /tmp/x") is True
    assert _security_ffi.terminal_guard_needs_check_utf8("ls env:") is True
    assert is_hardline_blocked_command("ls -la src/")[0] is False
    assert is_hardline_blocked_command("rm -rf /")[0] is True

    # Dedup polarity + lesson clustering + currency tags + keyword batch + emoji + doc score
    assert _security_ffi.dedup_titles_utf8(
        ["Fed cuts rates sharply", "Fed cuts rates sharply", "Fed hikes rates sharply"], threshold=0.7
    ) == [True, False, True]
    assert _security_ffi.cluster_lessons_utf8(
        ["", "avoid london breakout chase", "avoid london breakout chase session"], threshold=0.6
    ) == [-1, 0, 0]

    for txt in (
        "Fed holds rates as Gold and Bitcoin rally",
        "ECB and BoE react to crude oil surge",
        "Quiet session with no currency",
    ):
        monkeypatch.delenv("MONIKA_DISABLE_RUST_ACCEL", raising=False)
        r_tag = extract_currency_tags(txt)
        monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
        f_tag = extract_currency_tags(txt)
        assert r_tag == f_tag

    monkeypatch.delenv("MONIKA_DISABLE_RUST_ACCEL", raising=False)
    kw_res = _security_ffi.keyword_classify_batch_utf8(
        ["War erupts in Hormuz", "CPI report today", "Quiet day"],
        ["war"],
        ["cpi", "fomc"],
    )
    assert kw_res is not None and kw_res[0] == [2, 1, 0]
    assert _security_ffi.strip_unicode_emojis_utf8("Hi 🚀🔥 ✓") == "Hi  "
    assert _security_ffi.strip_unicode_emojis_utf8("") == ""
    assert _security_ffi.score_sections_utf8(
        "docs/risk.md", ["risk gate", "other"], ["risk risk", "none"], ["risk"]
    ) == [
        7.0,
        2.0,
    ]
    assert _security_ffi.dedup_titles_utf8([]) == []
    assert _security_ffi.cluster_lessons_utf8([]) == []
    assert _security_ffi.keyword_classify_batch_utf8([], ["war"], ["cpi"]) == ([], [])
    assert _security_ffi.score_sections_utf8("a", [], [], ["x"]) == []
    assert _security_ffi.score_sections_utf8("a", ["h"], ["b1", "b2"], ["x"]) is None

    # _security_ffi register/error branches for 100% coverage
    _security_ffi.register_signatures(types.SimpleNamespace())

    def _fail(*_a):
        return -1

    stub_fail = types.SimpleNamespace(
        monika_log_redact_needs_scan_utf8=_fail,
        monika_terminal_guard_needs_check_utf8=_fail,
        monika_dedup_titles_utf8=_fail,
        monika_cluster_lessons_utf8=_fail,
        monika_currency_tags_utf8=_fail,
        monika_keyword_classify_batch_utf8=_fail,
        monika_strip_unicode_emojis_utf8=_fail,
        monika_score_sections_utf8=_fail,
    )
    monkeypatch.setattr(_ffi_loader, "_load_library", lambda: stub_fail)
    assert _security_ffi.log_redact_needs_scan_utf8("a") is None
    assert _security_ffi.terminal_guard_needs_check_utf8("a") is None
    assert _security_ffi.dedup_titles_utf8(["a"]) is None
    assert _security_ffi.cluster_lessons_utf8(["a"]) is None
    assert _security_ffi.currency_tags_utf8("a") is None
    assert _security_ffi.keyword_classify_batch_utf8(["a"], ["w"], ["c"]) is None
    assert _security_ffi.strip_unicode_emojis_utf8("a") is None
    assert _security_ffi.score_sections_utf8("a", ["h"], ["b"], ["t"]) is None

    monkeypatch.setattr(_ffi_loader, "_load_library", lambda: None)
    assert _security_ffi.log_redact_needs_scan_utf8("a") is None
    assert _security_ffi.terminal_guard_needs_check_utf8("a") is None
    assert _security_ffi.dedup_titles_utf8(["a"]) is None
    assert _security_ffi.cluster_lessons_utf8(["a"]) is None
    assert _security_ffi.currency_tags_utf8("a") is None
    assert _security_ffi.keyword_classify_batch_utf8(["a"], ["w"], ["c"]) is None
    assert _security_ffi.strip_unicode_emojis_utf8("a") is None
    assert _security_ffi.score_sections_utf8("a", ["h"], ["b"], ["t"]) is None
