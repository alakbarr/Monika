# ==============================================================================
# File: indicators/primitives/cross_sectional.py
# Strictly Cross-Sectional Factor Primitives (Zero Axis=0 Look-Ahead)
# ==============================================================================

"""Cross-sectional rank, z-score, scaling, and industry neutralization."""

from __future__ import annotations

from typing import Any, overload

import numpy as np
import pandas as pd

from monika.domain.indicators.primitives.math_ops import _as_float


class CrossSectionRequiredError(ValueError):
    """Raised when a cross-sectional operator is invoked on single-asset/1D data."""


def _validate_multi_asset_df(df: Any, op_name: str) -> pd.DataFrame:
    """Reject 1D Series or 1-column DataFrames to prevent full-sample axis=0 look-ahead."""
    if isinstance(df, pd.Series):
        raise CrossSectionRequiredError(
            f"{op_name}() is strictly cross-sectional (axis=1) and cannot run on a 1D Series without look-ahead bias; use ts_{op_name}() instead."
        )
    if isinstance(df, pd.DataFrame):
        if df.shape[1] < 2:
            raise CrossSectionRequiredError(
                f"{op_name}() requires >= 2 asset columns (got shape {df.shape}); axis=0 normalization across time is forbidden."
            )
        return df
    raise CrossSectionRequiredError(
        f"{op_name}() requires a multi-column DataFrame with >= 2 asset columns, got {type(df).__name__}."
    )


@overload
def rank(df: pd.DataFrame) -> pd.DataFrame: ...
@overload
def rank(df: Any) -> Any: ...
def rank(df: Any) -> Any:
    """Percentile rank strictly across assets per timestamp (axis=1). Warmup/NaN preserved."""
    multi = _validate_multi_asset_df(df, "rank")
    return multi.rank(axis=1, method="average", pct=True, na_option="keep")


@overload
def zscore(df: pd.DataFrame) -> pd.DataFrame: ...
@overload
def zscore(df: Any) -> Any: ...
def zscore(df: Any) -> Any:
    """Cross-sectional z-score per timestamp (axis=1, ddof=1). Zero std -> NaN."""
    multi = _validate_multi_asset_df(df, "zscore")
    df_f = _as_float(multi)
    mean = df_f.mean(axis=1, skipna=True)
    std = df_f.std(axis=1, ddof=1, skipna=True)
    res = df_f.sub(mean, axis=0).div(std.where(std > 0), axis=0)
    return res.replace([np.inf, -np.inf], np.nan)


@overload
def scale(df: pd.DataFrame, a: float = ...) -> pd.DataFrame: ...
@overload
def scale(df: Any, a: float = ...) -> Any: ...
def scale(df: Any, a: float = 1.0) -> Any:
    """Cross-sectional L1 normalization per timestamp (axis=1) so sum(|x|) == a."""
    multi = _validate_multi_asset_df(df, "scale")
    df_f = _as_float(multi)
    abs_sum = df_f.abs().sum(axis=1, skipna=True)
    abs_sum = abs_sum.where(abs_sum > 0)
    res = df_f.mul(a).div(abs_sum, axis=0)
    return res.replace([np.inf, -np.inf], np.nan)


def cross_sectional_zscore(df: pd.DataFrame | pd.Series, *, allow_single_asset_passthrough: bool = False) -> Any:
    """Per-row cross-sectional z-score with optional safe passthrough for single-asset mode (never axis=0)."""
    if isinstance(df, pd.Series) or (isinstance(df, pd.DataFrame) and df.shape[1] <= 1):
        if allow_single_asset_passthrough:
            return df
        raise CrossSectionRequiredError("cross_sectional_zscore requires >= 2 asset columns.")
    return zscore(df)


def industry_neutralize(x: pd.DataFrame | pd.Series, panel: Any) -> pd.DataFrame | pd.Series:
    """Industry/sector neutralize cross-sectionally per row; single-asset returns x unchanged (no axis=0 leakage)."""
    if isinstance(x, pd.Series) or (hasattr(x, "shape") and len(x.shape) > 1 and x.shape[1] <= 1):
        return x
    sector_df = panel.get("sector") if isinstance(panel, dict) else None
    if sector_df is None or not isinstance(sector_df, pd.DataFrame) or sector_df.shape != x.shape:
        row_mean = x.mean(axis=1, skipna=True)
        return x.sub(row_mean, axis=0)
    arr = x.to_numpy(dtype=np.float64, copy=True)
    n_rows, n_cols = arr.shape
    if n_rows == 0 or n_cols == 0:
        return pd.DataFrame(arr, index=x.index, columns=x.columns)

    sec_arr = sector_df.to_numpy()
    if n_rows == 1 or bool(np.all(sec_arr == sec_arr[0:1])):
        codes, _ = pd.factorize(sec_arr[0], sort=False)
        n_grp = int(codes.max()) + 1 if codes.size > 0 else 0
        for g in range(n_grp):
            mask = codes == g
            grp_vals = arr[:, mask]
            valid = ~np.isnan(grp_vals)
            cnt = valid.sum(axis=1)
            sums = np.where(valid, grp_vals, 0.0).sum(axis=1)
            means = np.divide(sums, cnt, out=np.zeros(n_rows, dtype=np.float64), where=cnt > 0)
            arr[:, mask] = np.where(cnt[:, None] > 0, grp_vals - means[:, None], grp_vals)
        return pd.DataFrame(arr, index=x.index, columns=x.columns)

    for i in range(n_rows):
        row = arr[i]
        codes, _ = pd.factorize(sec_arr[i], sort=False)
        n_grp = int(codes.max()) + 1 if codes.size > 0 else 0
        valid = (codes >= 0) & (~np.isnan(row))
        if n_grp <= 0 or not np.any(valid):
            continue
        counts = np.bincount(codes[valid], minlength=n_grp)
        sums = np.bincount(codes[valid], weights=row[valid], minlength=n_grp)
        means = np.divide(sums, counts, out=np.zeros(n_grp, dtype=np.float64), where=counts > 0)
        apply_mask = (codes >= 0) & (counts[np.maximum(codes, 0)] > 0)
        row[apply_mask] -= means[codes[apply_mask]]
    return pd.DataFrame(arr, index=x.index, columns=x.columns)
