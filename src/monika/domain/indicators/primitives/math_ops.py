# ==============================================================================
# File: indicators/primitives/math_ops.py
# Safe Arithmetic, Lagging & Observation-Reach Primitives
# ==============================================================================

"""Core safe arithmetic, lagging, and causal observation-reach primitives."""

from __future__ import annotations

from enum import Enum
from typing import TYPE_CHECKING, Any, overload

import numpy as np
import pandas as pd

if TYPE_CHECKING:
    import polars as pl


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


def vwap(panel: Any, market: Any = None) -> pd.DataFrame | pd.Series:
    """Market-aware VWAP-equivalent reference price (OHLC/4 typical proxy when VWAP absent)."""
    if isinstance(panel, pd.DataFrame):
        if "vwap" in panel.columns:
            return panel["vwap"]
        return (panel["high"] + panel["low"] + panel["close"] + panel.get("open", panel["close"])) / 4.0
    if isinstance(panel, dict):
        if "vwap" in panel and isinstance(panel["vwap"], (pd.DataFrame, pd.Series)):
            return panel["vwap"]
        h = panel.get("high")
        lo = panel.get("low")
        c = panel.get("close")
        o = panel.get("open", c)
        if h is not None and lo is not None and c is not None and o is not None:
            return (h + lo + c + o) / 4.0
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
def safe_div(a: Any, b: Any, eps: float = 1e-12) -> Any:
    """Division with zero/NaN guards returning NaN instead of +/-inf or silent 0."""
    if type(a).__module__.startswith("polars") or type(b).__module__.startswith("polars"):
        import polars as pl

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

    df_target: pd.DataFrame | None = a if isinstance(a, pd.DataFrame) else (b if isinstance(b, pd.DataFrame) else None)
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

    s_target: pd.Series | None = a if isinstance(a, pd.Series) else (b if isinstance(b, pd.Series) else None)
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
def delta(df: pd.Series, d: int) -> pd.Series: ...
@overload
def delta(df: pd.DataFrame, d: int) -> pd.DataFrame: ...
@overload
def delta(df: Any, d: int) -> Any: ...
def delta(df: Any, d: int) -> Any:
    """Difference at lag d: df - df.shift(d). Strictly requires d >= 1."""
    if d < 1:
        raise ValueError(f"delta lag must be >= 1 (lookahead violation forbidden), got {d}")
    if type(df).__module__.startswith("polars"):
        import polars as pl

        if isinstance(df, (pl.Expr, pl.Series)):
            return df.diff(d)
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
        with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
            out = np.sign(arr) * np.power(np.abs(arr), p)
        out = np.where(np.isfinite(out), out, np.nan)
        if isinstance(df, pd.DataFrame):
            return pd.DataFrame(out, index=df.index, columns=df.columns)
        return pd.Series(out, index=df.index, name=df.name)
    arr = np.asarray(df, dtype=np.float64)
    with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
        out = np.sign(arr) * np.power(np.abs(arr), p)
    return np.where(np.isfinite(out), out, np.nan)


def observed_over(*inputs: tuple[pd.DataFrame | pd.Series, int]) -> pd.DataFrame | pd.Series:
    """Mask indicating cells where every input has complete observations over its lookback reach."""
    if not inputs:
        raise ValueError("observed_over requires at least one (frame, n) pair")
    present = None
    for frame, n in inputs:
        seen = frame.notna().astype(float).rolling(n, min_periods=n).min().eq(1.0)
        present = seen if present is None else present & seen
    return present if present is not None else pd.Series(dtype=bool)
