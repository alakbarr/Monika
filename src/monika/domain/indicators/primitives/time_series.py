# ==============================================================================
# File: indicators/primitives/time_series.py
# Causal Rolling Time-Series Primitives (Rust C-ABI Accelerated + Vectorized)
# ==============================================================================

"""Strictly causal rolling time-series factor operators."""

from __future__ import annotations

from typing import Any, overload

import numpy as np
import pandas as pd
import polars as pl
from numpy.lib.stride_tricks import sliding_window_view

from monika.domain.indicators.primitives.math_ops import _as_float

HAS_BOTTLENECK: bool = False
try:
    import bottleneck as bn

    HAS_BOTTLENECK = True
except ImportError:
    bn = None


@overload
def ts_rank(df: pd.Series, n: int) -> pd.Series: ...
@overload
def ts_rank(df: pd.DataFrame, n: int) -> pd.DataFrame: ...
@overload
def ts_rank(df: Any, n: int) -> Any: ...
def ts_rank(df: Any, n: int) -> Any:
    """Rolling causal time-series percentile rank in [0, 1] over n bars; warmup -> NaN."""
    if n < 1:
        raise ValueError(f"ts_rank window must be >= 1, got {n}")

    is_series = isinstance(df, pd.Series)
    s_name = df.name if is_series else None
    input_df = df.to_frame() if is_series else (df if isinstance(df, pd.DataFrame) else pd.DataFrame(df))

    arr = input_df.to_numpy(dtype=np.float64)
    T, C = arr.shape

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

    windows = sliding_window_view(arr, window_shape=n, axis=0)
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
def ts_zscore(df: pd.Series, n: int) -> pd.Series: ...
@overload
def ts_zscore(df: pd.DataFrame, n: int) -> pd.DataFrame: ...
@overload
def ts_zscore(df: Any, n: int) -> Any: ...
def ts_zscore(df: Any, n: int) -> Any:
    """Strictly causal rolling time-series z-score over n bars (ddof=1). Zero std/warmup -> NaN."""
    if n < 2:
        raise ValueError(f"ts_zscore window must be >= 2, got {n}")
    df_f = _as_float(df) if isinstance(df, (pd.DataFrame, pd.Series)) else pd.Series(df, dtype=np.float64)
    mean = df_f.rolling(window=n, min_periods=n).mean()
    std = df_f.rolling(window=n, min_periods=n).std(ddof=1)
    res = (df_f - mean) / std.where(std > 0)
    return res.replace([np.inf, -np.inf], np.nan)


@overload
def ts_scale(df: pd.Series, n: int, a: float = ...) -> pd.Series: ...
@overload
def ts_scale(df: pd.DataFrame, n: int, a: float = ...) -> pd.DataFrame: ...
@overload
def ts_scale(df: Any, n: int, a: float = ...) -> Any: ...
def ts_scale(df: Any, n: int, a: float = 1.0) -> Any:
    """Strictly causal rolling L1 normalization over n bars so sum(|window|) scales x to a."""
    if n < 1:
        raise ValueError(f"ts_scale window must be >= 1, got {n}")
    df_f = _as_float(df) if isinstance(df, (pd.DataFrame, pd.Series)) else pd.Series(df, dtype=np.float64)
    abs_sum = df_f.abs().rolling(window=n, min_periods=n).sum()
    if isinstance(abs_sum, (pd.Series, pd.DataFrame)):
        denom = abs_sum.where(abs_sum > 0)
    else:
        denom = pd.Series(abs_sum, index=df_f.index, dtype=np.float64).where(abs_sum > 0)
    res = (df_f * a) / denom
    return res.replace([np.inf, -np.inf], np.nan)


@overload
def ts_corr(x: pd.Series, y: pd.Series, n: int) -> pd.Series: ...
@overload
def ts_corr(x: pd.DataFrame, y: pd.DataFrame, n: int) -> pd.DataFrame: ...
@overload
def ts_corr(x: Any, y: Any, n: int) -> Any: ...
def ts_corr(x: Any, y: Any, n: int) -> Any:
    """Rolling Pearson correlation with min_periods=n; constant windows -> NaN."""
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


def _dispatch_rolling_1d(df: Any, n: int, op_name: str, rust_fn_name: str, ddof: int | None = None) -> Any:
    """Shared causal rolling dispatcher across Polars, NumPy, Pandas Series/DataFrame with Rust C-ABI fast path."""
    if isinstance(df, (pl.Expr, pl.Series)):
        method = getattr(df, f"rolling_{op_name}")
        return method(window_size=n, min_samples=n, **({"ddof": ddof} if ddof is not None else {}))
    if isinstance(df, pl.DataFrame):
        expr = getattr(pl.all(), f"rolling_{op_name}")
        return df.select(expr(window_size=n, min_samples=n, **({"ddof": ddof} if ddof is not None else {})))

    from monika.core.native import rust_bridge

    rust_fn = getattr(rust_bridge, rust_fn_name)
    if isinstance(df, np.ndarray):
        arr = np.ascontiguousarray(df, dtype=np.float64)
        if arr.ndim == 1:
            fast = rust_fn(arr, n)
            if fast is not None:
                return fast
        roll = pd.Series(df).rolling(window=n, min_periods=n)
        return np.asarray(getattr(roll, op_name)(ddof=ddof) if ddof is not None else getattr(roll, op_name)())

    if isinstance(df, pd.Series):
        arr = df.to_numpy(dtype=np.float64)
        if arr.ndim == 1:
            fast = rust_fn(arr, n)
            if fast is not None:
                return pd.Series(fast, index=df.index, name=df.name)
        roll = df.rolling(window=n, min_periods=n)
        return getattr(roll, op_name)(ddof=ddof) if ddof is not None else getattr(roll, op_name)()

    if hasattr(df, "rolling"):
        roll = df.rolling(window=n, min_periods=n)
        return getattr(roll, op_name)(ddof=ddof) if ddof is not None else getattr(roll, op_name)()

    roll = pd.Series(df).rolling(window=n, min_periods=n)
    return np.asarray(getattr(roll, op_name)(ddof=ddof) if ddof is not None else getattr(roll, op_name)())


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
    return _dispatch_rolling_1d(df, n, "mean", "ts_mean_f64")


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
    return _dispatch_rolling_1d(df, n, "sum", "ts_sum_f64")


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
    return _dispatch_rolling_1d(df, n, "std", "ts_std_f64", ddof=1)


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
    return _dispatch_rolling_1d(df, n, "max", "ts_max_f64")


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
    return _dispatch_rolling_1d(df, n, "min", "ts_min_f64")


@overload
def ts_argmax(df: pd.Series, n: int) -> pd.Series: ...
@overload
def ts_argmax(df: pd.DataFrame, n: int) -> pd.DataFrame: ...
@overload
def ts_argmax(df: Any, n: int) -> Any: ...
def ts_argmax(df: Any, n: int) -> Any:
    """Rolling argmax returning 0-based index into the n-bar window; warmup/NaN -> NaN."""
    if n < 1:
        raise ValueError(f"ts_argmax window must be >= 1, got {n}")
    is_series = isinstance(df, pd.Series)
    s_name = df.name if is_series else None
    input_df = df.to_frame() if is_series else (df if isinstance(df, pd.DataFrame) else pd.DataFrame(df))
    arr = input_df.to_numpy(dtype=np.float64)
    _, C = arr.shape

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
        return (
            pd.Series(res_arr[:, 0], index=input_df.index, name=s_name)
            if is_series
            else pd.DataFrame(res_arr, index=input_df.index, columns=input_df.columns)
        )

    if HAS_BOTTLENECK and bn is not None:
        raw = bn.move_argmax(arr, window=n, min_count=n, axis=0)
        res_df = pd.DataFrame((n - 1) - raw, index=input_df.index, columns=input_df.columns)
        return res_df.iloc[:, 0].rename(s_name) if is_series else res_df

    def _argmax_last(sub: np.ndarray) -> float:
        if np.isnan(sub).any():
            return np.nan
        return float(np.argmax(sub))

    res_df = input_df.rolling(window=n, min_periods=n).apply(_argmax_last, raw=True)
    return res_df.iloc[:, 0].rename(s_name) if is_series else res_df


@overload
def ts_argmin(df: pd.Series, n: int) -> pd.Series: ...
@overload
def ts_argmin(df: pd.DataFrame, n: int) -> pd.DataFrame: ...
@overload
def ts_argmin(df: Any, n: int) -> Any: ...
def ts_argmin(df: Any, n: int) -> Any:
    """Rolling argmin returning 0-based index into the n-bar window; warmup/NaN -> NaN."""
    if n < 1:
        raise ValueError(f"ts_argmin window must be >= 1, got {n}")
    is_series = isinstance(df, pd.Series)
    s_name = df.name if is_series else None
    input_df = df.to_frame() if is_series else (df if isinstance(df, pd.DataFrame) else pd.DataFrame(df))
    arr = input_df.to_numpy(dtype=np.float64)
    _, C = arr.shape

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
        return (
            pd.Series(res_arr[:, 0], index=input_df.index, name=s_name)
            if is_series
            else pd.DataFrame(res_arr, index=input_df.index, columns=input_df.columns)
        )

    if HAS_BOTTLENECK and bn is not None:
        raw = bn.move_argmin(arr, window=n, min_count=n, axis=0)
        res_df = pd.DataFrame((n - 1) - raw, index=input_df.index, columns=input_df.columns)
        return res_df.iloc[:, 0].rename(s_name) if is_series else res_df

    def _argmin_last(sub: np.ndarray) -> float:
        if np.isnan(sub).any():
            return np.nan
        return float(np.argmin(sub))

    res_df = input_df.rolling(window=n, min_periods=n).apply(_argmin_last, raw=True)
    return res_df.iloc[:, 0].rename(s_name) if is_series else res_df


@overload
def decay_linear(df: pd.Series, n: int) -> pd.Series: ...
@overload
def decay_linear(df: pd.DataFrame, n: int) -> pd.DataFrame: ...
@overload
def decay_linear(df: Any, n: int) -> Any: ...
def decay_linear(df: Any, n: int) -> Any:
    """Linear decay-weighted moving average (weights n, n-1, ..., 1 normalized); warmup/NaN -> NaN."""
    if n < 1:
        raise ValueError(f"decay_linear window must be >= 1, got {n}")

    if isinstance(df, pl.Expr):
        weights = [n - i for i in range(n)]
        denom = float(sum(weights))
        expr = df * weights[0]
        for i, w in enumerate(weights[1:], start=1):
            expr = expr + df.shift(i) * w
        return expr / denom

    if isinstance(df, pl.Series):
        s_name = df.name or "value"
        weights = [n - i for i in range(n)]
        denom = float(sum(weights))
        col_expr = pl.col(s_name)
        expr = col_expr * weights[0]
        for i, w in enumerate(weights[1:], start=1):
            expr = expr + col_expr.shift(i) * w
        return df.to_frame().select((expr / denom).alias(s_name)).to_series()

    weights = np.arange(1, n + 1, dtype=np.float64)
    weights /= weights.sum()

    is_series = isinstance(df, pd.Series)
    s_name = df.name if is_series else None
    input_df = df.to_frame() if is_series else (df if isinstance(df, pd.DataFrame) else pd.DataFrame(df))
    arr = input_df.to_numpy(dtype=np.float64)
    T, C = arr.shape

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
        return (
            pd.Series(res_arr[:, 0], index=input_df.index, name=s_name)
            if is_series
            else pd.DataFrame(res_arr, index=input_df.index, columns=input_df.columns)
        )

    if T < n:

        def _apply(sub: np.ndarray) -> float:
            if np.isnan(sub).any():
                return np.nan
            return float(np.dot(sub, weights))

        res_df = input_df.rolling(window=n, min_periods=n).apply(_apply, raw=True)
        return res_df.iloc[:, 0].rename(s_name) if is_series else res_df

    windows = sliding_window_view(arr, window_shape=n, axis=0)
    nan_mask = np.isnan(windows).any(axis=2)
    weighted = np.where(nan_mask[..., np.newaxis], 0.0, windows)
    dot = np.einsum("ijk,k->ij", weighted, weights)
    result = np.full((T, C), np.nan)
    result[n - 1 :] = np.where(nan_mask, np.nan, dot)
    res_df = pd.DataFrame(result, index=input_df.index, columns=input_df.columns)
    return res_df.iloc[:, 0].rename(s_name) if is_series else res_df


def _calc_resi_rsqr(df: pd.DataFrame, window: int) -> tuple[pd.Series, pd.Series]:
    """Calculates rolling linear regression residual and R-squared of close on time t=0..window-1."""
    y = df["close"].to_numpy(dtype=np.float64, copy=False)
    n = len(y)
    resi = np.full(n, np.nan, dtype=np.float64)
    rsqr = np.full(n, np.nan, dtype=np.float64)

    if n < window or window < 2:
        return pd.Series(resi, index=df.index), pd.Series(rsqr, index=df.index)

    x = np.arange(window, dtype=np.float64)
    x_mean = (window - 1.0) / 2.0
    x_dm = x - x_mean
    sum_x_dm2 = float(np.sum(x_dm**2))
    windows = sliding_window_view(y, window_shape=window)
    valid_mask = ~np.isnan(windows).any(axis=1)

    if not np.any(valid_mask):
        return pd.Series(resi, index=df.index), pd.Series(rsqr, index=df.index)

    valid_windows = windows[valid_mask]
    y_mean = np.mean(valid_windows, axis=1)
    y_dm = valid_windows - y_mean[:, None]
    cov_xy = np.dot(y_dm, x_dm)
    slope = cov_xy / sum_x_dm2 if sum_x_dm2 > 1e-12 else np.zeros_like(cov_xy)
    intercept = y_mean - slope * x_mean
    y_pred = intercept + slope * (window - 1)
    residuals = valid_windows[:, -1] - y_pred

    ss_tot = np.sum(y_dm**2, axis=1)
    if sum_x_dm2 > 1e-12:
        denom = sum_x_dm2 * ss_tot
        safe_denom = np.where(denom > 1e-12, denom, 1.0)
        r2 = np.where(denom > 1e-12, (cov_xy**2) / safe_denom, 0.0)
    else:
        r2 = np.zeros_like(ss_tot)

    dest_indices = np.arange(window - 1, n)[valid_mask]
    resi[dest_indices] = residuals
    rsqr[dest_indices] = np.clip(r2, 0.0, 1.0)
    return pd.Series(resi, index=df.index), pd.Series(rsqr, index=df.index)
