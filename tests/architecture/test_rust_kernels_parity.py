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
