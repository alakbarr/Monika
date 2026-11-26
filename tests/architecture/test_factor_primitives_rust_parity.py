# ==============================================================================
# File: tests/indicators/test_factor_primitives_rust_parity.py
# Description: Rigorous numerical parity tests for native Rust factor primitives.
# ==============================================================================

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from monika.domain.indicators.factor_primitives import (
    _calc_resi_rsqr,
    decay_linear,
    ts_argmax,
    ts_argmin,
    ts_corr,
    ts_cov,
    ts_max,
    ts_mean,
    ts_min,
    ts_prod,
    ts_rank,
    ts_scale,
    ts_std,
    ts_sum,
    ts_zscore,
)
from monika.core.native.rust_bridge import (
    ts_mean_f64,
    ts_sum_f64,
    ts_std_f64,
    ts_max_f64,
    ts_min_f64,
)


def test_rolling_primitives_direct_rust_calls():
    arr = np.array([10.0, 20.0, 30.0, 40.0, 50.0], dtype=np.float64)

    mean = ts_mean_f64(arr, 3)
    assert mean is not None
    assert np.isnan(mean[0]) and np.isnan(mean[1])
    np.testing.assert_allclose(mean[2:], [20.0, 30.0, 40.0])

    sum_ = ts_sum_f64(arr, 3)
    assert sum_ is not None
    assert np.isnan(sum_[0]) and np.isnan(sum_[1])
    np.testing.assert_allclose(sum_[2:], [60.0, 90.0, 120.0])

    std = ts_std_f64(arr, 3)
    assert std is not None
    assert np.isnan(std[0]) and np.isnan(std[1])
    np.testing.assert_allclose(std[2:], [10.0, 10.0, 10.0])

    max_ = ts_max_f64(arr, 3)
    assert max_ is not None
    assert np.isnan(max_[0]) and np.isnan(max_[1])
    np.testing.assert_allclose(max_[2:], [30.0, 40.0, 50.0])

    min_ = ts_min_f64(arr, 3)
    assert min_ is not None
    assert np.isnan(min_[0]) and np.isnan(min_[1])
    np.testing.assert_allclose(min_[2:], [10.0, 20.0, 30.0])


def test_factor_primitives_series_parity():
    np.random.seed(42)
    raw = np.random.randn(100) * 10.0 + 100.0
    series = pd.Series(raw, name="close")

    for window in (5, 10, 20):
        # 1. ts_mean
        res_mean = ts_mean(series, window)
        expected_mean = series.rolling(window, min_periods=window).mean()
        pd.testing.assert_series_equal(res_mean, expected_mean)

        # 2. ts_sum
        res_sum = ts_sum(series, window)
        expected_sum = series.rolling(window, min_periods=window).sum()
        pd.testing.assert_series_equal(res_sum, expected_sum)

        # 3. ts_std
        res_std = ts_std(series, window)
        expected_std = series.rolling(window, min_periods=window).std(ddof=1)
        pd.testing.assert_series_equal(res_std, expected_std)

        # 4. ts_max
        res_max = ts_max(series, window)
        expected_max = series.rolling(window, min_periods=window).max()
        pd.testing.assert_series_equal(res_max, expected_max)

        # 5. ts_min
        res_min = ts_min(series, window)
        expected_min = series.rolling(window, min_periods=window).min()
        pd.testing.assert_series_equal(res_min, expected_min)


def test_factor_primitives_nan_fail_closed():
    arr_with_nan = np.array([10.0, np.nan, 30.0, 40.0, 50.0], dtype=np.float64)

    # Any window touching NaN should yield NaN
    mean = ts_mean_f64(arr_with_nan, 3)
    assert mean is not None
    # Index 0, 1: warmup NaN
    # Index 2: window [10, NaN, 30] -> NaN
    # Index 3: window [NaN, 30, 40] -> NaN
    # Index 4: window [30, 40, 50] -> 40.0
    assert np.isnan(mean[2])
    assert np.isnan(mean[3])
    assert np.isclose(mean[4], 40.0)


def test_factor_primitives_single_col_dataframe_fast_path():
    np.random.seed(99)
    df1 = pd.DataFrame({"A": np.random.randn(40) + 50.0})
    df2 = pd.DataFrame({"A": np.random.randn(40) + 50.0}, index=df1.index)

    pd.testing.assert_frame_equal(ts_mean(df1, 5), df1.rolling(5, min_periods=5).mean())
    pd.testing.assert_frame_equal(ts_sum(df1, 5), df1.rolling(5, min_periods=5).sum())
    pd.testing.assert_frame_equal(ts_std(df1, 5), df1.rolling(5, min_periods=5).std(ddof=1))
    pd.testing.assert_frame_equal(ts_max(df1, 5), df1.rolling(5, min_periods=5).max())
    pd.testing.assert_frame_equal(ts_min(df1, 5), df1.rolling(5, min_periods=5).min())
    pd.testing.assert_frame_equal(ts_corr(df1, df2, 5), df1.rolling(5, min_periods=5).corr(df2))
    assert isinstance(ts_zscore(df1, 5), pd.DataFrame)
    assert isinstance(ts_scale(df1, 5), pd.DataFrame)

    multi = pd.DataFrame({"A": df1["A"], "B": df2["A"]}, index=df1.index)
    assert isinstance(ts_zscore(multi, 5), pd.DataFrame)
    assert isinstance(ts_scale(multi, 5), pd.DataFrame)


def test_factor_primitives_2d_rust_parity_and_prod(monkeypatch: pytest.MonkeyPatch):
    rng = np.random.default_rng(314)
    df_a = pd.DataFrame(rng.normal(10.0, 1.5, size=(60, 4)), columns=["A", "B", "C", "D"])
    df_b = pd.DataFrame(rng.normal(20.0, 2.0, size=(60, 4)), columns=["A", "B", "C", "D"])
    df_a.iloc[12, 1] = np.nan

    rust_ops = (
        ts_mean(df_a, 7),
        ts_sum(df_a, 7),
        ts_std(df_a, 7),
        ts_max(df_a, 7),
        ts_min(df_a, 7),
        ts_prod(df_a / 10.0, 5),
        ts_rank(df_a, 7),
        ts_argmax(df_a, 7),
        ts_argmin(df_a, 7),
        decay_linear(df_a, 7),
        ts_corr(df_a, df_b, 7),
        ts_cov(df_a, df_b, 7),
        ts_cov(df_a["A"], df_b["A"], 7),
        *_calc_resi_rsqr(df_a.rename(columns={"A": "close"}), 7),
    )

    monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
    py_ops = (
        ts_mean(df_a, 7),
        ts_sum(df_a, 7),
        ts_std(df_a, 7),
        ts_max(df_a, 7),
        ts_min(df_a, 7),
        ts_prod(df_a / 10.0, 5),
        ts_rank(df_a, 7),
        ts_argmax(df_a, 7),
        ts_argmin(df_a, 7),
        decay_linear(df_a, 7),
        ts_corr(df_a, df_b, 7),
        ts_cov(df_a, df_b, 7),
        ts_cov(df_a["A"], df_b["A"], 7),
        *_calc_resi_rsqr(df_a.rename(columns={"A": "close"}), 7),
    )
    for r_res, p_res in zip(rust_ops, py_ops):
        np.testing.assert_allclose(r_res.to_numpy(), p_res.to_numpy(), rtol=1e-9, atol=1e-12, equal_nan=True)

    # Mismatched DataFrame shape fallback parity
    mis = ts_corr(df_a, df_a[["A"]], 5)
    assert list(mis.columns) == ["A", "B", "C", "D"]

    with pytest.raises(ValueError, match="ts_prod"):
        ts_prod(df_a, 0)
