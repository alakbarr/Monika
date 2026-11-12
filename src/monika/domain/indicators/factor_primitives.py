# ==============================================================================
# File: indicators/factor_primitives.py
# Monika Quantitative Factor Primitives & Vectorized Math Engine
# ==============================================================================

"""
Factor Primitives & Vectorized Numerical Foundation.

Provides mathematically rigorous, high-performance base operators for quantitative
factor analysis on MetaTrader 5 assets (Forex, Metals, Energy, Crypto, Indices).

Guarantees:
- Strict NaN propagation: No silent fillna(0). Missing values remain NaN.
- Division safety: Division by zero returns NaN (via safe_div).
- Lookahead prevention: delta(df, d) strictly requires d >= 1.
- Vectorized efficiency: Accelerated using NumPy sliding_window_view and einsum
  with graceful Bottleneck C-extension support when installed.
"""

from __future__ import annotations

import logging
from typing import Any, Optional, TypeVar, overload

import numpy as np
import pandas as pd
import polars as pl
from numpy.lib.stride_tricks import sliding_window_view

logger = logging.getLogger("TradingAgent.Indicators.FactorPrimitives")

T = TypeVar("T", pd.DataFrame, pd.Series)

# Check Bottleneck availability lazily
HAS_BOTTLENECK: bool = False
try:
    import bottleneck as bn

    HAS_BOTTLENECK = True
except ImportError:
    bn = None


@overload
def _as_float(df: pd.Series) -> pd.Series: ...
@overload
def _as_float(df: pd.DataFrame) -> pd.DataFrame: ...
@overload
def _as_float(df: Any) -> Any: ...
def _as_float(df: Any) -> Any:
    """Ensure data structure is cast to float64, preserving index and columns."""
    if isinstance(df, pd.DataFrame):
        if df.dtypes.eq(np.float64).all():
            return df
        return df.astype(np.float64)
    if isinstance(df, pd.Series):
        if getattr(df, "dtype", None) == np.float64:
            return df
        return df.astype(np.float64)
    return df


from enum import Enum


class Market(str, Enum):
    """Market identifier used by vwap for market-specific conventions."""

    EQUITY_US = "equity_us"
    EQUITY_CN = "equity_cn"
    EQUITY_HK = "equity_hk"
    EQUITY_IN = "equity_in"
    EQUITY_KR = "equity_kr"
    CRYPTO = "crypto"
    FOREX = "forex"
    COMMODITIES = "commodities"


def vwap(panel: Any, market: Any = None) -> pd.DataFrame | pd.Series:
    """Market-aware VWAP-equivalent reference price."""
    if isinstance(panel, pd.DataFrame):
        if "vwap" in panel.columns:
            return panel["vwap"]
        return (panel["high"] + panel["low"] + panel["close"] + panel.get("open", panel["close"])) / 4.0
    if isinstance(panel, dict):
        if "vwap" in panel and isinstance(panel["vwap"], (pd.DataFrame, pd.Series)):
            return panel["vwap"]
        h = panel.get("high")
        l = panel.get("low")
        c = panel.get("close")
        o = panel.get("open", c)
        if h is not None and l is not None and c is not None and o is not None:
            return (h + l + c + o) / 4.0
        if isinstance(c, (pd.DataFrame, pd.Series)):
            return c
    if isinstance(panel, (pd.DataFrame, pd.Series)):
        return panel
    return pd.Series(dtype=np.float64)


@overload
def safe_div(a: pd.Series, b: pd.Series | float | int, eps: float = ...) -> pd.Series: ...
@overload
def safe_div(a: float | int, b: pd.Series, eps: float = ...) -> pd.Series: ...
@overload
def safe_div(a: pd.DataFrame, b: pd.DataFrame | pd.Series | float | int, eps: float = ...) -> pd.DataFrame: ...
@overload
def safe_div(a: float | int | pd.Series, b: pd.DataFrame, eps: float = ...) -> pd.DataFrame: ...
@overload
def safe_div(a: float | int, b: float | int, eps: float = ...) -> float: ...
@overload
def safe_div(a: Any, b: Any, eps: float = ...) -> Any: ...
def safe_div(
    a: Any,
    b: Any,
    eps: float = 1e-12,
) -> Any:
    """
    Division with zero/NaN guards: a / (b + eps * sign(b)).
    If b is exactly 0.0 or NaN, the result is strictly NaN (never +/- inf or silent 0).
    """
    # Polars Expr / Series / DataFrame fast path
    if isinstance(a, pl.Expr) or isinstance(b, pl.Expr):
        a_expr = a if isinstance(a, pl.Expr) else pl.lit(a)
        b_expr = b if isinstance(b, pl.Expr) else pl.lit(b)
        sign = pl.when(b_expr >= 0.0).then(1.0).otherwise(-1.0)
        denom = b_expr + eps * sign
        return pl.when((b_expr == 0.0) | b_expr.is_null() | b_expr.is_nan()).then(None).otherwise(a_expr / denom)

    if isinstance(a, pl.Series) or isinstance(b, pl.Series):
        s_name = getattr(a, "name", None) or getattr(b, "name", "safe_div")
        a_expr = pl.col("a") if isinstance(a, pl.Series) else pl.lit(a)
        b_expr = pl.col("b") if isinstance(b, pl.Series) else pl.lit(b)
        n_rows = len(a) if isinstance(a, pl.Series) else (len(b) if isinstance(b, pl.Series) else 1)
        df_tmp = pl.DataFrame(
            {
                "a": a if isinstance(a, pl.Series) else [a] * n_rows,
                "b": b if isinstance(b, pl.Series) else [b] * n_rows,
            }
        )
        sign = pl.when(b_expr >= 0.0).then(1.0).otherwise(-1.0)
        denom = b_expr + eps * sign
        expr = pl.when((b_expr == 0.0) | b_expr.is_null() | b_expr.is_nan()).then(None).otherwise(a_expr / denom)
        return df_tmp.select(expr.alias(s_name)).to_series()

    if isinstance(a, pd.DataFrame):
        df_target: pd.DataFrame | None = a
    elif isinstance(b, pd.DataFrame):
        df_target = b
    else:
        df_target = None

    if df_target is not None:
        a_arr = (
            a.to_numpy(dtype=np.float64, na_value=np.nan)
            if isinstance(a, (pd.DataFrame, pd.Series))
            else np.asarray(a, dtype=np.float64)
        )
        b_arr = (
            b.to_numpy(dtype=np.float64, na_value=np.nan)
            if isinstance(b, (pd.DataFrame, pd.Series))
            else np.asarray(b, dtype=np.float64)
        )
        sign = np.where(b_arr == 0.0, 1.0, np.sign(b_arr))
        denom = b_arr + eps * sign
        with np.errstate(divide="ignore", invalid="ignore"):
            res_arr = np.where(b_arr == 0.0, np.nan, a_arr / denom)
        res_arr = np.where(np.isinf(res_arr), np.nan, res_arr)
        return pd.DataFrame(res_arr, index=df_target.index, columns=df_target.columns)

    if isinstance(a, pd.Series):
        s_target: pd.Series | None = a
    elif isinstance(b, pd.Series):
        s_target = b
    else:
        s_target = None

    if s_target is not None:
        a_arr = (
            a.to_numpy(dtype=np.float64, na_value=np.nan)
            if isinstance(a, pd.Series)
            else np.asarray(a, dtype=np.float64)
        )
        b_arr = (
            b.to_numpy(dtype=np.float64, na_value=np.nan)
            if isinstance(b, pd.Series)
            else np.asarray(b, dtype=np.float64)
        )
        sign = np.where(b_arr == 0.0, 1.0, np.sign(b_arr))
        denom = b_arr + eps * sign
        with np.errstate(divide="ignore", invalid="ignore"):
            res_arr = np.where(b_arr == 0.0, np.nan, a_arr / denom)
        res_arr = np.where(np.isinf(res_arr), np.nan, res_arr)
        return pd.Series(res_arr, index=s_target.index, name=getattr(s_target, "name", None))

    arr_a = np.asarray(a, dtype=np.float64)
    arr_b = np.asarray(b, dtype=np.float64)
    sign = np.where(arr_b == 0.0, 1.0, np.sign(arr_b))
    denom = arr_b + eps * sign
    with np.errstate(divide="ignore", invalid="ignore"):
        res = np.where(arr_b == 0.0, np.nan, arr_a / denom)
    res = np.where(np.isinf(res), np.nan, res)
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return float(res) if not np.isnan(res) else np.nan
    return res


@overload
def rank(df: pd.Series) -> pd.Series: ...
@overload
def rank(df: pd.DataFrame) -> pd.DataFrame: ...
@overload
def rank(df: Any) -> Any: ...
def rank(df: Any) -> Any:
    """
    Percentile rank across columns (axis=1 for multi-asset DataFrame cross-section, axis=0 for Series or single-asset DataFrame).
    Returns values in range (0.0, 1.0]. NaN values are strictly preserved.
    """
    if isinstance(df, pd.Series):
        return df.rank(axis=0, method="average", pct=True, na_option="keep")
    if isinstance(df, pd.DataFrame):
        if df.shape[1] == 1:
            return df.rank(axis=0, method="average", pct=True, na_option="keep")
        return df.rank(axis=1, method="average", pct=True, na_option="keep")
    s = pd.Series(df)
    res = s.rank(axis=0, method="average", pct=True, na_option="keep")
    return res.to_numpy()


@overload
def zscore(df: pd.Series) -> pd.Series: ...
@overload
def zscore(df: pd.DataFrame) -> pd.DataFrame: ...
@overload
def zscore(df: Any) -> Any: ...
def zscore(df: Any) -> Any:
    """
    Z-score per observation (axis=1 for multi-asset DataFrame cross-section, axis=0 for Series or single-asset DataFrame, ddof=1).
    Observations with zero variance or all NaNs become NaN (never silent 0).
    """
    df_f = _as_float(df) if isinstance(df, (pd.DataFrame, pd.Series)) else pd.Series(df, dtype=np.float64)
    if isinstance(df_f, pd.Series):
        mean = float(np.asarray(df_f.mean(skipna=True)).item())
        std = float(np.asarray(df_f.std(ddof=1, skipna=True)).item())
        if std == 0 or np.isnan(std):
            return pd.Series(np.nan, index=df_f.index, dtype=float, name=df_f.name)
        res = (df_f - mean) / std
        return res.replace([np.inf, -np.inf], np.nan)
    if isinstance(df_f, pd.DataFrame):
        if df_f.shape[1] == 1:
            mean = df_f.mean(axis=0, skipna=True)
            std = df_f.std(axis=0, ddof=1, skipna=True)
            res = df_f.sub(mean, axis=1).div(std.where(std > 0), axis=1)
            return res.replace([np.inf, -np.inf], np.nan)
        mean = df_f.mean(axis=1, skipna=True)
        std = df_f.std(axis=1, ddof=1, skipna=True)
        res = df_f.sub(mean, axis=0).div(std.where(std > 0), axis=0)
        return res.replace([np.inf, -np.inf], np.nan)
    return df


@overload
def scale(df: pd.Series, a: float = ...) -> pd.Series: ...
@overload
def scale(df: pd.DataFrame, a: float = ...) -> pd.DataFrame: ...
@overload
def scale(df: Any, a: float = ...) -> Any: ...
def scale(df: Any, a: float = 1.0) -> Any:
    """
    L1 normalization so sum of absolute values equals a.
    Zero sum or all NaN become NaN.
    """
    df_f = _as_float(df) if isinstance(df, (pd.DataFrame, pd.Series)) else pd.Series(df, dtype=np.float64)
    if isinstance(df_f, pd.Series):
        abs_sum = float(df_f.abs().sum(skipna=True))
        if abs_sum == 0 or np.isnan(abs_sum):
            return pd.Series(np.nan, index=df_f.index, dtype=float, name=df_f.name)
        res = (df_f * a) / abs_sum
        return res.replace([np.inf, -np.inf], np.nan)
    if isinstance(df_f, pd.DataFrame):
        if df_f.shape[1] == 1:
            abs_sum = df_f.abs().sum(axis=0, skipna=True)
            abs_sum = abs_sum.where(abs_sum > 0)
            return df_f.mul(a).div(abs_sum, axis=1)
        abs_sum = df_f.abs().sum(axis=1, skipna=True)
        abs_sum = abs_sum.where(abs_sum > 0)
        return df_f.mul(a).div(abs_sum, axis=0)
    return df


@overload
def delta(df: pd.Series, d: int) -> pd.Series: ...
@overload
def delta(df: pd.DataFrame, d: int) -> pd.DataFrame: ...
@overload
def delta(df: Any, d: int) -> Any: ...
def delta(df: Any, d: int) -> Any:
    """
    Difference at lag d: df - df.shift(d).
    Enforces strict lookahead ban: d >= 1 required.
    """
    if d < 1:
        raise ValueError(f"delta lag must be >= 1 (lookahead violation forbidden), got {d}")
    if isinstance(df, (pl.Expr, pl.Series)):
        return df.diff(d)
    if isinstance(df, pl.DataFrame):
        return df.select(pl.all().diff(d))
    if hasattr(df, "shift"):
        return df - df.shift(d)
    arr = np.asarray(df)
    res = np.full_like(arr, np.nan, dtype=np.float64)
    if len(arr) > d:
        res[d:] = arr[d:] - arr[:-d]
    return res


@overload
def signed_power(df: pd.Series, p: float) -> pd.Series: ...
@overload
def signed_power(df: pd.DataFrame, p: float) -> pd.DataFrame: ...
@overload
def signed_power(df: Any, p: float) -> Any: ...
def signed_power(df: Any, p: float) -> Any:
    """Computes sign(df) * |df|**p preserving sign without complex numbers."""
    if isinstance(df, (pd.DataFrame, pd.Series)):
        arr = df.to_numpy(dtype=np.float64, na_value=np.nan)
        out = np.sign(arr) * np.power(np.abs(arr), p)
        if isinstance(df, pd.DataFrame):
            return pd.DataFrame(out, index=df.index, columns=df.columns)
        return pd.Series(out, index=df.index, name=df.name)
    arr = np.asarray(df, dtype=np.float64)
    return np.sign(arr) * np.power(np.abs(arr), p)


@overload
def ts_rank(df: pd.Series, n: int) -> pd.Series: ...
@overload
def ts_rank(df: pd.DataFrame, n: int) -> pd.DataFrame: ...
@overload
def ts_rank(df: Any, n: int) -> Any: ...
def ts_rank(df: Any, n: int) -> Any:
    """
    Rolling time-series rank (percentile in [0, 1]) within an n-bar lookback window.
    Warmup rows (first n-1 rows) return NaN.
    Vectorized using numpy sliding_window_view for high throughput.
    """
    if n < 1:
        raise ValueError(f"ts_rank window must be >= 1, got {n}")

    is_series = isinstance(df, pd.Series)
    s_name = df.name if is_series else None
    input_df = df.to_frame() if is_series else (df if isinstance(df, pd.DataFrame) else pd.DataFrame(df))

    arr = input_df.to_numpy(dtype=np.float64)
    T, C = arr.shape

    # Fast-path via native Rust C-ABI kernel (monika_core_rs)
    from monika.core.native.rust_bridge import ts_rank_f64

    rust_cols = []
    rust_ok = True
    for c in range(C):
        col_res = ts_rank_f64(arr[:, c], n)
        if col_res is None:
            rust_ok = False
            break
        rust_cols.append(col_res)
    if rust_ok and len(rust_cols) == C:
        res_arr = np.column_stack(rust_cols)
        if is_series:
            return pd.Series(res_arr[:, 0], index=input_df.index, name=s_name)
        return pd.DataFrame(res_arr, index=input_df.index, columns=input_df.columns)

    if T < n:

        def _last_rank(sub: np.ndarray) -> float:
            if np.isnan(sub).all():
                return np.nan
            last = sub[-1]
            if np.isnan(last):
                return np.nan
            valid = sub[~np.isnan(sub)]
            if valid.size == 0:
                return np.nan
            less = (valid < last).sum()
            eq = (valid == last).sum()
            return float((less + 0.5 * (eq + 1)) / valid.size)

        res = input_df.rolling(window=n, min_periods=n).apply(_last_rank, raw=True)
        return res.iloc[:, 0].rename(s_name) if is_series else res

    windows = sliding_window_view(arr, window_shape=n, axis=0)  # (T-n+1, C, n)
    last_vals = windows[:, :, -1]
    nan_last = np.isnan(last_vals)
    nan_count = np.isnan(windows).sum(axis=2)
    valid_count = n - nan_count

    last_expanded = last_vals[:, :, np.newaxis]
    valid_mask = ~np.isnan(windows) & ~nan_last[:, :, np.newaxis]
    less = np.sum(np.where(valid_mask, windows < last_expanded, 0), axis=2)
    eq = np.sum(np.where(valid_mask, windows == last_expanded, 0), axis=2)
    rank_avg = less + 0.5 * (eq + 1)

    with np.errstate(divide="ignore", invalid="ignore"):
        pct = rank_avg / valid_count
    pct[nan_last | (nan_count > 0)] = np.nan

    result = np.full((T, C), np.nan)
    result[n - 1 :] = pct
    res_df = pd.DataFrame(result, index=input_df.index, columns=input_df.columns)
    return res_df.iloc[:, 0].rename(s_name) if is_series else res_df


@overload
def ts_corr(x: pd.Series, y: pd.Series, n: int) -> pd.Series: ...
@overload
def ts_corr(x: pd.DataFrame, y: pd.DataFrame, n: int) -> pd.DataFrame: ...
@overload
def ts_corr(x: Any, y: Any, n: int) -> Any: ...
def ts_corr(x: Any, y: Any, n: int) -> Any:
    """
    Rolling Pearson correlation with min_periods=n.
    Constant series in window return NaN (no silent zero).
    """
    if n < 2:
        raise ValueError(f"ts_corr window must be >= 2, got {n}")
    if isinstance(x, pd.Series) and isinstance(y, pd.Series):
        from monika.core.native.rust_bridge import rolling_corr_f64

        x_vals = x.to_numpy(dtype=np.float64)
        y_vals = y.to_numpy(dtype=np.float64)
        rust_corr = rolling_corr_f64(x_vals, y_vals, n)
        if rust_corr is not None:
            return pd.Series(rust_corr, index=x.index, name=x.name)

        corr = x.astype(float).rolling(window=n, min_periods=n).corr(y.astype(float))
        return corr.replace([np.inf, -np.inf], np.nan)

    x_df = x.to_frame() if isinstance(x, pd.Series) else (x if isinstance(x, pd.DataFrame) else pd.DataFrame(x))
    y_df = y.to_frame() if isinstance(y, pd.Series) else (y if isinstance(y, pd.DataFrame) else pd.DataFrame(y))
    x_f = _as_float(x_df)
    y_f = _as_float(y_df)
    cols = x_f.columns.union(y_f.columns)
    xa = x_f.reindex(columns=cols)
    ya = y_f.reindex(columns=cols)
    corr = xa.rolling(window=n, min_periods=n).corr(ya)
    res = corr.replace([np.inf, -np.inf], np.nan)
    if isinstance(x, pd.Series) and isinstance(y, pd.Series):
        return res.iloc[:, 0]
    return res


@overload
def ts_cov(x: pd.Series, y: pd.Series, n: int) -> pd.Series: ...
@overload
def ts_cov(x: pd.DataFrame, y: pd.DataFrame, n: int) -> pd.DataFrame: ...
@overload
def ts_cov(x: Any, y: Any, n: int) -> Any: ...
def ts_cov(x: Any, y: Any, n: int) -> Any:
    """Rolling sample covariance with min_periods=n."""
    if n < 2:
        raise ValueError(f"ts_cov window must be >= 2, got {n}")
    if isinstance(x, pd.Series) and isinstance(y, pd.Series):
        cov = x.astype(float).rolling(window=n, min_periods=n).cov(y.astype(float))
        return cov.replace([np.inf, -np.inf], np.nan)

    x_df = x.to_frame() if isinstance(x, pd.Series) else (x if isinstance(x, pd.DataFrame) else pd.DataFrame(x))
    y_df = y.to_frame() if isinstance(y, pd.Series) else (y if isinstance(y, pd.DataFrame) else pd.DataFrame(y))
    x_f = _as_float(x_df)
    y_f = _as_float(y_df)
    cols = x_f.columns.union(y_f.columns)
    xa = x_f.reindex(columns=cols)
    ya = y_f.reindex(columns=cols)
    cov = xa.rolling(window=n, min_periods=n).cov(ya)
    res = cov.replace([np.inf, -np.inf], np.nan)
    if isinstance(x, pd.Series) and isinstance(y, pd.Series):
        return res.iloc[:, 0]
    return res


@overload
def ts_mean(df: pd.Series, n: int) -> pd.Series: ...
@overload
def ts_mean(df: pd.DataFrame, n: int) -> pd.DataFrame: ...
@overload
def ts_mean(df: Any, n: int) -> Any: ...
def ts_mean(df: Any, n: int) -> Any:
    """Rolling arithmetic mean with strict warmup -> NaN."""
    if n < 1:
        raise ValueError(f"ts_mean window must be >= 1, got {n}")
    if isinstance(df, (pl.Expr, pl.Series)):
        return df.rolling_mean(window_size=n, min_samples=n)
    if isinstance(df, pl.DataFrame):
        return df.select(pl.all().rolling_mean(window_size=n, min_samples=n))

    # Fast-path via native Rust C-ABI kernel (monika_core_rs)
    if isinstance(df, np.ndarray):
        from monika.core.native.rust_bridge import ts_mean_f64

        arr = np.ascontiguousarray(df, dtype=np.float64)
        if arr.ndim == 1:
            fast = ts_mean_f64(arr, n)
            if fast is not None:
                return fast
        s = pd.Series(df)
        return np.asarray(s.rolling(window=n, min_periods=n).mean())

    if isinstance(df, pd.Series):
        from monika.core.native.rust_bridge import ts_mean_f64

        arr = df.to_numpy(dtype=np.float64)
        if arr.ndim == 1:
            fast = ts_mean_f64(arr, n)
            if fast is not None:
                return pd.Series(fast, index=df.index, name=df.name)
        return df.rolling(window=n, min_periods=n).mean()

    if hasattr(df, "rolling"):
        return df.rolling(window=n, min_periods=n).mean()
    s = pd.Series(df)
    return np.asarray(s.rolling(window=n, min_periods=n).mean())


@overload
def ts_sum(df: pd.Series, n: int) -> pd.Series: ...
@overload
def ts_sum(df: pd.DataFrame, n: int) -> pd.DataFrame: ...
@overload
def ts_sum(df: Any, n: int) -> Any: ...
def ts_sum(df: Any, n: int) -> Any:
    """Rolling sum with strict warmup -> NaN."""
    if n < 1:
        raise ValueError(f"ts_sum window must be >= 1, got {n}")
    if isinstance(df, (pl.Expr, pl.Series)):
        return df.rolling_sum(window_size=n, min_samples=n)
    if isinstance(df, pl.DataFrame):
        return df.select(pl.all().rolling_sum(window_size=n, min_samples=n))

    # Fast-path via native Rust C-ABI kernel (monika_core_rs)
    if isinstance(df, np.ndarray):
        from monika.core.native.rust_bridge import ts_sum_f64

        arr = np.ascontiguousarray(df, dtype=np.float64)
        if arr.ndim == 1:
            fast = ts_sum_f64(arr, n)
            if fast is not None:
                return fast
        s = pd.Series(df)
        return np.asarray(s.rolling(window=n, min_periods=n).sum())

    if isinstance(df, pd.Series):
        from monika.core.native.rust_bridge import ts_sum_f64

        arr = df.to_numpy(dtype=np.float64)
        if arr.ndim == 1:
            fast = ts_sum_f64(arr, n)
            if fast is not None:
                return pd.Series(fast, index=df.index, name=df.name)
        return df.rolling(window=n, min_periods=n).sum()

    if hasattr(df, "rolling"):
        return df.rolling(window=n, min_periods=n).sum()
    s = pd.Series(df)
    return np.asarray(s.rolling(window=n, min_periods=n).sum())


@overload
def ts_std(df: pd.Series, n: int) -> pd.Series: ...
@overload
def ts_std(df: pd.DataFrame, n: int) -> pd.DataFrame: ...
@overload
def ts_std(df: Any, n: int) -> Any: ...
def ts_std(df: Any, n: int) -> Any:
    """Rolling sample standard deviation (ddof=1) with warmup -> NaN."""
    if n < 2:
        raise ValueError(f"ts_std window must be >= 2, got {n}")
    if isinstance(df, (pl.Expr, pl.Series)):
        return df.rolling_std(window_size=n, min_samples=n, ddof=1)
    if isinstance(df, pl.DataFrame):
        return df.select(pl.all().rolling_std(window_size=n, min_samples=n, ddof=1))

    # Fast-path via native Rust C-ABI kernel (monika_core_rs)
    if isinstance(df, np.ndarray):
        from monika.core.native.rust_bridge import ts_std_f64

        arr = np.ascontiguousarray(df, dtype=np.float64)
        if arr.ndim == 1:
            fast = ts_std_f64(arr, n)
            if fast is not None:
                return fast
        s = pd.Series(df)
        return np.asarray(s.rolling(window=n, min_periods=n).std(ddof=1))

    if isinstance(df, pd.Series):
        from monika.core.native.rust_bridge import ts_std_f64

        arr = df.to_numpy(dtype=np.float64)
        if arr.ndim == 1:
            fast = ts_std_f64(arr, n)
            if fast is not None:
                return pd.Series(fast, index=df.index, name=df.name)
        return df.rolling(window=n, min_periods=n).std(ddof=1)

    if hasattr(df, "rolling"):
        return df.rolling(window=n, min_periods=n).std(ddof=1)
    s = pd.Series(df)
    return np.asarray(s.rolling(window=n, min_periods=n).std(ddof=1))


@overload
def ts_max(df: pd.Series, n: int) -> pd.Series: ...
@overload
def ts_max(df: pd.DataFrame, n: int) -> pd.DataFrame: ...
@overload
def ts_max(df: Any, n: int) -> Any: ...
def ts_max(df: Any, n: int) -> Any:
    """Rolling maximum with warmup -> NaN."""
    if n < 1:
        raise ValueError(f"ts_max window must be >= 1, got {n}")
    if isinstance(df, (pl.Expr, pl.Series)):
        return df.rolling_max(window_size=n, min_samples=n)
    if isinstance(df, pl.DataFrame):
        return df.select(pl.all().rolling_max(window_size=n, min_samples=n))

    # Fast-path via native Rust C-ABI kernel (monika_core_rs)
    if isinstance(df, np.ndarray):
        from monika.core.native.rust_bridge import ts_max_f64

        arr = np.ascontiguousarray(df, dtype=np.float64)
        if arr.ndim == 1:
            fast = ts_max_f64(arr, n)
            if fast is not None:
                return fast
        s = pd.Series(df)
        return np.asarray(s.rolling(window=n, min_periods=n).max())

    if isinstance(df, pd.Series):
        from monika.core.native.rust_bridge import ts_max_f64

        arr = df.to_numpy(dtype=np.float64)
        if arr.ndim == 1:
            fast = ts_max_f64(arr, n)
            if fast is not None:
                return pd.Series(fast, index=df.index, name=df.name)
        return df.rolling(window=n, min_periods=n).max()

    if hasattr(df, "rolling"):
        return df.rolling(window=n, min_periods=n).max()
    s = pd.Series(df)
    return np.asarray(s.rolling(window=n, min_periods=n).max())


@overload
def ts_min(df: pd.Series, n: int) -> pd.Series: ...
@overload
def ts_min(df: pd.DataFrame, n: int) -> pd.DataFrame: ...
@overload
def ts_min(df: Any, n: int) -> Any: ...
def ts_min(df: Any, n: int) -> Any:
    """Rolling minimum with warmup -> NaN."""
    if n < 1:
        raise ValueError(f"ts_min window must be >= 1, got {n}")
    if isinstance(df, (pl.Expr, pl.Series)):
        return df.rolling_min(window_size=n, min_samples=n)
    if isinstance(df, pl.DataFrame):
        return df.select(pl.all().rolling_min(window_size=n, min_samples=n))

    # Fast-path via native Rust C-ABI kernel (monika_core_rs)
    if isinstance(df, np.ndarray):
        from monika.core.native.rust_bridge import ts_min_f64

        arr = np.ascontiguousarray(df, dtype=np.float64)
        if arr.ndim == 1:
            fast = ts_min_f64(arr, n)
            if fast is not None:
                return fast
        s = pd.Series(df)
        return np.asarray(s.rolling(window=n, min_periods=n).min())

    if isinstance(df, pd.Series):
        from monika.core.native.rust_bridge import ts_min_f64

        arr = df.to_numpy(dtype=np.float64)
        if arr.ndim == 1:
            fast = ts_min_f64(arr, n)
            if fast is not None:
                return pd.Series(fast, index=df.index, name=df.name)
        return df.rolling(window=n, min_periods=n).min()

    if hasattr(df, "rolling"):
        return df.rolling(window=n, min_periods=n).min()
    s = pd.Series(df)
    return np.asarray(s.rolling(window=n, min_periods=n).min())


@overload
def ts_argmax(df: pd.Series, n: int) -> pd.Series: ...
@overload
def ts_argmax(df: pd.DataFrame, n: int) -> pd.DataFrame: ...
@overload
def ts_argmax(df: Any, n: int) -> Any: ...
def ts_argmax(df: Any, n: int) -> Any:
    """
    Rolling argmax returning 0-based index into the n-bar window.
    Warmup -> NaN. Uses native Rust C-ABI kernel if available, then Bottleneck, then numpy sliding window.
    """
    if n < 1:
        raise ValueError(f"ts_argmax window must be >= 1, got {n}")
    is_series = isinstance(df, pd.Series)
    s_name = df.name if is_series else None
    input_df = df.to_frame() if is_series else (df if isinstance(df, pd.DataFrame) else pd.DataFrame(df))

    arr = input_df.to_numpy(dtype=np.float64)
    _, C = arr.shape

    # Fast-path via native Rust C-ABI kernel (monika_core_rs)
    from monika.core.native.rust_bridge import ts_argmax_f64

    rust_cols = []
    rust_ok = True
    for c in range(C):
        col_res = ts_argmax_f64(arr[:, c], n)
        if col_res is None:
            rust_ok = False
            break
        rust_cols.append(col_res)
    if rust_ok and len(rust_cols) == C:
        res_arr = np.column_stack(rust_cols)
        if is_series:
            return pd.Series(res_arr[:, 0], index=input_df.index, name=s_name)
        return pd.DataFrame(res_arr, index=input_df.index, columns=input_df.columns)

    if HAS_BOTTLENECK and bn is not None:
        raw = bn.move_argmax(arr, window=n, min_count=n, axis=0)
        # Convert bottleneck reverse-offset (0=right, n-1=left) to 0-based window index (0=left, n-1=right)
        converted = (n - 1) - raw
        res_df = pd.DataFrame(converted, index=input_df.index, columns=input_df.columns)
        return res_df.iloc[:, 0].rename(s_name) if is_series else res_df

    def _argmax_last(sub: np.ndarray) -> float:
        if np.isnan(sub).all():
            return np.nan
        filled = np.where(np.isnan(sub), -np.inf, sub)
        return float(np.argmax(filled))

    res_df = input_df.rolling(window=n, min_periods=n).apply(_argmax_last, raw=True)
    return res_df.iloc[:, 0].rename(s_name) if is_series else res_df


@overload
def ts_argmin(df: pd.Series, n: int) -> pd.Series: ...
@overload
def ts_argmin(df: pd.DataFrame, n: int) -> pd.DataFrame: ...
@overload
def ts_argmin(df: Any, n: int) -> Any: ...
def ts_argmin(df: Any, n: int) -> Any:
    """
    Rolling argmin returning 0-based index into the n-bar window.
    Warmup -> NaN. Uses native Rust C-ABI kernel if available, then Bottleneck, then numpy sliding window.
    """
    if n < 1:
        raise ValueError(f"ts_argmin window must be >= 1, got {n}")
    is_series = isinstance(df, pd.Series)
    s_name = df.name if is_series else None
    input_df = df.to_frame() if is_series else (df if isinstance(df, pd.DataFrame) else pd.DataFrame(df))

    arr = input_df.to_numpy(dtype=np.float64)
    _, C = arr.shape

    # Fast-path via native Rust C-ABI kernel (monika_core_rs)
    from monika.core.native.rust_bridge import ts_argmin_f64

    rust_cols = []
    rust_ok = True
    for c in range(C):
        col_res = ts_argmin_f64(arr[:, c], n)
        if col_res is None:
            rust_ok = False
            break
        rust_cols.append(col_res)
    if rust_ok and len(rust_cols) == C:
        res_arr = np.column_stack(rust_cols)
        if is_series:
            return pd.Series(res_arr[:, 0], index=input_df.index, name=s_name)
        return pd.DataFrame(res_arr, index=input_df.index, columns=input_df.columns)

    if HAS_BOTTLENECK and bn is not None:
        raw = bn.move_argmin(arr, window=n, min_count=n, axis=0)
        # Convert bottleneck reverse-offset (0=right, n-1=left) to 0-based window index (0=left, n-1=right)
        converted = (n - 1) - raw
        res_df = pd.DataFrame(converted, index=input_df.index, columns=input_df.columns)
        return res_df.iloc[:, 0].rename(s_name) if is_series else res_df

    def _argmin_last(sub: np.ndarray) -> float:
        if np.isnan(sub).all():
            return np.nan
        filled = np.where(np.isnan(sub), np.inf, sub)
        return float(np.argmin(filled))

    res_df = input_df.rolling(window=n, min_periods=n).apply(_argmin_last, raw=True)
    return res_df.iloc[:, 0].rename(s_name) if is_series else res_df


@overload
def decay_linear(df: pd.Series, n: int) -> pd.Series: ...
@overload
def decay_linear(df: pd.DataFrame, n: int) -> pd.DataFrame: ...
@overload
def decay_linear(df: Any, n: int) -> Any: ...
def decay_linear(df: Any, n: int) -> Any:
    """
    Linear decay-weighted moving average with weights n, n-1, ..., 1 normalized.
    Vectorized using sliding_window_view and tensor contraction einsum.
    Warmup (first n-1 rows) -> NaN. Any NaN in the window propagates to NaN.
    """
    if n < 1:
        raise ValueError(f"decay_linear window must be >= 1, got {n}")

    if isinstance(df, pl.Expr):
        weights = [n - i for i in range(n)]
        denom = float(sum(weights))
        terms = [df.shift(i) * w for i, w in enumerate(weights)]
        expr = terms[0]
        for t in terms[1:]:
            expr = expr + t
        return expr / denom

    if isinstance(df, pl.Series):
        s_name = df.name or "value"
        weights = [n - i for i in range(n)]
        denom = float(sum(weights))
        terms = [pl.col(s_name).shift(i) * w for i, w in enumerate(weights)]
        expr = terms[0]
        for t in terms[1:]:
            expr = expr + t
        expr = expr / denom
        return df.to_frame().select(expr.alias(s_name)).to_series()

    weights = np.arange(1, n + 1, dtype=np.float64)
    weights /= weights.sum()

    is_series = isinstance(df, pd.Series)
    s_name = df.name if is_series else None
    input_df = df.to_frame() if is_series else (df if isinstance(df, pd.DataFrame) else pd.DataFrame(df))

    arr = input_df.to_numpy(dtype=np.float64)
    T, C = arr.shape

    # Fast-path via native Rust C-ABI kernel (monika_core_rs)
    from monika.core.native.rust_bridge import decay_linear_f64

    rust_cols = []
    rust_ok = True
    for c in range(C):
        col_res = decay_linear_f64(arr[:, c], n)
        if col_res is None:
            rust_ok = False
            break
        rust_cols.append(col_res)
    if rust_ok and len(rust_cols) == C:
        res_arr = np.column_stack(rust_cols)
        if is_series:
            return pd.Series(res_arr[:, 0], index=input_df.index, name=s_name)
        return pd.DataFrame(res_arr, index=input_df.index, columns=input_df.columns)

    if T < n:

        def _apply(sub: np.ndarray) -> float:
            if np.isnan(sub).any():
                return np.nan
            return float(np.dot(sub, weights))

        res_df = input_df.rolling(window=n, min_periods=n).apply(_apply, raw=True)
        return res_df.iloc[:, 0].rename(s_name) if is_series else res_df

    windows = sliding_window_view(arr, window_shape=n, axis=0)  # (T-n+1, C, n)
    nan_mask = np.isnan(windows).any(axis=2)
    weighted = np.where(nan_mask[..., np.newaxis], 0.0, windows)
    dot = np.einsum("ijk,k->ij", weighted, weights)

    result = np.full((T, C), np.nan)
    result[n - 1 :] = np.where(nan_mask, np.nan, dot)
    res_df = pd.DataFrame(result, index=input_df.index, columns=input_df.columns)
    return res_df.iloc[:, 0].rename(s_name) if is_series else res_df


def observed_over(*inputs: tuple[pd.DataFrame | pd.Series, int]) -> pd.DataFrame | pd.Series:
    """
    Mask indicating cells where every input has complete historical observations
    over its declared lookback reach.
    """
    if not inputs:
        raise ValueError("observed_over requires at least one (frame, n) pair")
    present = None
    for frame, n in inputs:
        seen = frame.notna().astype(float).rolling(n, min_periods=n).min().eq(1.0)
        present = seen if present is None else present & seen
    return present if present is not None else pd.Series(dtype=bool)
