# ==============================================================================
# File: indicators/primitives/time_series.py
# Causal Rolling Time-Series Primitives (Rust C-ABI Accelerated + Vectorized)
# ==============================================================================

"""Strictly causal rolling time-series factor operators."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, overload

import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view

if TYPE_CHECKING:
    pass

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
    if is_series:
        from monika.core.native.rust_bridge import ts_rank_f64

        s_arr = df.to_numpy(dtype=np.float64, copy=False)
        if s_arr.size >= n:
            fast_1d = ts_rank_f64(s_arr, n)
            if fast_1d is not None:
                return pd.Series(fast_1d, index=df.index, name=s_name)
    input_df = df.to_frame() if is_series else (df if isinstance(df, pd.DataFrame) else pd.DataFrame(df))

    arr = input_df.to_numpy(dtype=np.float64)
    T, C = arr.shape

    from monika.core.native.rust_bridge import ts_op_2d_f64

    rust_arr = ts_op_2d_f64(arr, n, "rank")
    if rust_arr is not None:
        if is_series:
            return pd.Series(rust_arr[:, 0], index=input_df.index, name=s_name)
        return pd.DataFrame(rust_arr, index=input_df.index, columns=input_df.columns)

    if T < n:
        nan_df = pd.DataFrame(np.nan, index=input_df.index, columns=input_df.columns)
        return nan_df.iloc[:, 0].rename(s_name) if is_series else nan_df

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
    mean = ts_mean(df_f, n)
    std = ts_std(df_f, n)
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
    abs_sum = ts_sum(df_f.abs(), n)
    denom = abs_sum.where(abs_sum > 0)
    res = (df_f * a) / denom
    return res.replace([np.inf, -np.inf], np.nan)


def _dispatch_pair_2d(x: Any, y: Any, n: int, op: str) -> Any:
    """Shared causal rolling pairwise corr/cov dispatcher with 1D/2D Rust C-ABI fast path."""
    if isinstance(x, pd.Series) and isinstance(y, pd.Series):
        from monika.core.native.rust_bridge import rolling_corr_f64, ts_pair_2d_f64

        x_vals = x.to_numpy(dtype=np.float64)
        y_vals = y.to_numpy(dtype=np.float64)
        if op == "corr":
            rust_res = rolling_corr_f64(x_vals, y_vals, n)
        else:
            pair_2d = (
                ts_pair_2d_f64(x_vals[:, None], y_vals[:, None], n, "cov")
                if len(x_vals) > 0 and len(x_vals) == len(y_vals)
                else None
            )
            rust_res = pair_2d[:, 0] if pair_2d is not None else None
        if rust_res is not None:
            return pd.Series(rust_res, index=x.index, name=x.name)

        roll = x.astype(float).rolling(window=n, min_periods=n)
        res_s = roll.corr(y.astype(float)) if op == "corr" else roll.cov(y.astype(float))
        return res_s.replace([np.inf, -np.inf], np.nan)

    if (
        isinstance(x, pd.DataFrame)
        and isinstance(y, pd.DataFrame)
        and x.shape == y.shape
        and x.columns.equals(y.columns)
        and x.index.equals(y.index)
    ):
        from monika.core.native.rust_bridge import ts_pair_2d_f64

        rust_pair = ts_pair_2d_f64(x.to_numpy(dtype=np.float64), y.to_numpy(dtype=np.float64), n, op)
        if rust_pair is not None:
            return pd.DataFrame(rust_pair, index=x.index, columns=x.columns)

    x_df = x.to_frame() if isinstance(x, pd.Series) else (x if isinstance(x, pd.DataFrame) else pd.DataFrame(x))
    y_df = y.to_frame() if isinstance(y, pd.Series) else (y if isinstance(y, pd.DataFrame) else pd.DataFrame(y))
    x_f = _as_float(x_df)
    y_f = _as_float(y_df)
    cols = x_f.columns.union(y_f.columns)
    xa = x_f.reindex(columns=cols)
    ya = y_f.reindex(columns=cols)
    roll_df = xa.rolling(window=n, min_periods=n)
    res_df = roll_df.corr(ya) if op == "corr" else roll_df.cov(ya)
    return res_df.replace([np.inf, -np.inf], np.nan)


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
    return _dispatch_pair_2d(x, y, n, "corr")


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
    return _dispatch_pair_2d(x, y, n, "cov")


def _dispatch_rolling_1d(df: Any, n: int, op_name: str, rust_fn_name: str, ddof: int | None = None) -> Any:
    """Shared causal rolling dispatcher across Polars, NumPy, Pandas Series/DataFrame with Rust C-ABI fast path."""
    if type(df).__module__.startswith("polars"):
        import polars as pl

        if isinstance(df, (pl.Expr, pl.Series)):
            method = getattr(df, f"rolling_{op_name}")
            return method(window_size=n, min_samples=n, **({"ddof": ddof} if ddof is not None else {}))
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
        fast = rust_fn(arr, n)
        if fast is not None:
            return pd.Series(fast, index=df.index, name=df.name)
        roll = df.rolling(window=n, min_periods=n)
        return getattr(roll, op_name)(ddof=ddof) if ddof is not None else getattr(roll, op_name)()

    if isinstance(df, pd.DataFrame):
        rust_2d = rust_bridge.ts_op_2d_f64(df.to_numpy(dtype=np.float64), n, op_name)
        if rust_2d is not None:
            return pd.DataFrame(rust_2d, index=df.index, columns=df.columns)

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
def ts_prod(df: pd.Series, n: int) -> pd.Series: ...
@overload
def ts_prod(df: pd.DataFrame, n: int) -> pd.DataFrame: ...
@overload
def ts_prod(df: Any, n: int) -> Any: ...
def ts_prod(df: Any, n: int) -> Any:
    """Rolling causal product over n bars with strict warmup/NaN propagation."""
    if n < 1:
        raise ValueError(f"ts_prod window must be >= 1, got {n}")
    is_series = isinstance(df, pd.Series)
    s_name = df.name if is_series else None
    input_df = df.to_frame() if is_series else (df if isinstance(df, pd.DataFrame) else pd.DataFrame(df))
    arr = input_df.to_numpy(dtype=np.float64)

    from monika.core.native.rust_bridge import ts_op_2d_f64

    rust_arr = ts_op_2d_f64(arr, n, "prod")
    if rust_arr is not None:
        return (
            pd.Series(rust_arr[:, 0], index=input_df.index, name=s_name)
            if is_series
            else pd.DataFrame(rust_arr, index=input_df.index, columns=input_df.columns)
        )

    res_df = input_df.rolling(window=n, min_periods=n).apply(np.prod, raw=True)
    return res_df.iloc[:, 0].rename(s_name) if is_series else res_df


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
    if is_series:
        from monika.core.native.rust_bridge import ts_argmax_f64

        s_arr = df.to_numpy(dtype=np.float64, copy=False)
        if s_arr.size >= n:
            fast_1d = ts_argmax_f64(s_arr, n)
            if fast_1d is not None:
                return pd.Series(fast_1d, index=df.index, name=s_name)
    input_df = df.to_frame() if is_series else (df if isinstance(df, pd.DataFrame) else pd.DataFrame(df))
    arr = input_df.to_numpy(dtype=np.float64)

    from monika.core.native.rust_bridge import ts_op_2d_f64

    rust_arr = ts_op_2d_f64(arr, n, "argmax")
    if rust_arr is not None:
        return (
            pd.Series(rust_arr[:, 0], index=input_df.index, name=s_name)
            if is_series
            else pd.DataFrame(rust_arr, index=input_df.index, columns=input_df.columns)
        )

    if HAS_BOTTLENECK and bn is not None and arr.shape[0] >= n:
        raw = bn.move_argmax(arr, window=n, min_count=n, axis=0)
        res_df = pd.DataFrame((n - 1) - raw, index=input_df.index, columns=input_df.columns)
        return res_df.iloc[:, 0].rename(s_name) if is_series else res_df

    def _argmax_last(sub: np.ndarray) -> float:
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
    if is_series:
        from monika.core.native.rust_bridge import ts_argmin_f64

        s_arr = df.to_numpy(dtype=np.float64, copy=False)
        if s_arr.size >= n:
            fast_1d = ts_argmin_f64(s_arr, n)
            if fast_1d is not None:
                return pd.Series(fast_1d, index=df.index, name=s_name)
    input_df = df.to_frame() if is_series else (df if isinstance(df, pd.DataFrame) else pd.DataFrame(df))
    arr = input_df.to_numpy(dtype=np.float64)

    from monika.core.native.rust_bridge import ts_op_2d_f64

    rust_arr = ts_op_2d_f64(arr, n, "argmin")
    if rust_arr is not None:
        return (
            pd.Series(rust_arr[:, 0], index=input_df.index, name=s_name)
            if is_series
            else pd.DataFrame(rust_arr, index=input_df.index, columns=input_df.columns)
        )

    if HAS_BOTTLENECK and bn is not None and arr.shape[0] >= n:
        raw = bn.move_argmin(arr, window=n, min_count=n, axis=0)
        res_df = pd.DataFrame((n - 1) - raw, index=input_df.index, columns=input_df.columns)
        return res_df.iloc[:, 0].rename(s_name) if is_series else res_df

    def _argmin_last(sub: np.ndarray) -> float:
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

    if type(df).__module__.startswith("polars"):
        import polars as pl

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
    if is_series:
        from monika.core.native.rust_bridge import decay_linear_f64

        s_arr = df.to_numpy(dtype=np.float64, copy=False)
        if s_arr.size >= n:
            fast_1d = decay_linear_f64(s_arr, n)
            if fast_1d is not None:
                return pd.Series(fast_1d, index=df.index, name=s_name)
    input_df = df.to_frame() if is_series else (df if isinstance(df, pd.DataFrame) else pd.DataFrame(df))
    arr = input_df.to_numpy(dtype=np.float64)
    T, C = arr.shape

    from monika.core.native.rust_bridge import ts_op_2d_f64

    rust_arr = ts_op_2d_f64(arr, n, "decay_linear")
    if rust_arr is not None:
        return (
            pd.Series(rust_arr[:, 0], index=input_df.index, name=s_name)
            if is_series
            else pd.DataFrame(rust_arr, index=input_df.index, columns=input_df.columns)
        )

    if T < n:
        nan_df = pd.DataFrame(np.nan, index=input_df.index, columns=input_df.columns)
        return nan_df.iloc[:, 0].rename(s_name) if is_series else nan_df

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
    if n >= window >= 2:
        from monika.core.native.rust_bridge import ts_resi_rsqr_2d_f64

        rust_pair = ts_resi_rsqr_2d_f64(y[:, None], window)
        if rust_pair is not None:
            return (
                pd.Series(rust_pair[0][:, 0], index=df.index),
                pd.Series(rust_pair[1][:, 0], index=df.index),
            )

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
    slope = cov_xy / sum_x_dm2
    intercept = y_mean - slope * x_mean
    y_pred = intercept + slope * (window - 1)
    residuals = valid_windows[:, -1] - y_pred

    ss_tot = np.sum(y_dm**2, axis=1)
    denom = sum_x_dm2 * ss_tot
    safe_denom = np.where(denom > 1e-12, denom, 1.0)
    r2 = np.where(denom > 1e-12, (cov_xy**2) / safe_denom, 0.0)

    dest_indices = np.arange(window - 1, n)[valid_mask]
    resi[dest_indices] = residuals
    rsqr[dest_indices] = np.clip(r2, 0.0, 1.0)
    return pd.Series(resi, index=df.index), pd.Series(rsqr, index=df.index)
