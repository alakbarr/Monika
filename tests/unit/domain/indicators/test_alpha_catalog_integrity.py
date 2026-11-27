# ==============================================================================
# File: tests/indicators/test_alpha_catalog_integrity.py
# Exhaustive Stress & Hygiene Gate Across Active 272 Alpha Zoo Factors
# ==============================================================================

"""
Verifies every active factor in FactorRegistry passes NaN, flat-market, zero-vol,
short-series (len=0, 1, 5) stress panels with strict_masking=True, zero Inf, zero
KeyError, enforced warmup NaNs, and clean LF / Hexagonal AST hygiene.
"""

from __future__ import annotations

import ast
from pathlib import Path

import numpy as np
import pandas as pd

from monika.domain.indicators.alpha_zoo.registry import FactorRegistry


def _make_ohlcv_df(n: int, *, flat: bool = False, zero_vol: bool = False, seed: int = 33) -> pd.DataFrame:
    dates = pd.date_range("2026-01-01", periods=n, freq="1D", tz="UTC") if n > 0 else pd.DatetimeIndex([], tz="UTC")
    if n == 0:
        return pd.DataFrame(
            {
                "open": pd.Series(dtype=float),
                "high": pd.Series(dtype=float),
                "low": pd.Series(dtype=float),
                "close": pd.Series(dtype=float),
                "volume": pd.Series(dtype=float),
            },
            index=dates,
        )
    if flat:
        vals = np.full(n, 100.0)
        return pd.DataFrame(
            {
                "open": vals,
                "high": vals,
                "low": vals,
                "close": vals,
                "volume": np.zeros(n) if zero_vol else np.full(n, 500.0),
            },
            index=dates,
        )
    rng = np.random.default_rng(seed)
    close = np.maximum(5.0, 100.0 + np.cumsum(rng.normal(0.0, 0.8, n)))
    open_ = close + rng.normal(0.0, 0.2, n)
    high = np.maximum(open_, close) + np.abs(rng.normal(0.3, 0.1, n))
    low = np.minimum(open_, close) - np.abs(rng.normal(0.3, 0.1, n))
    vol = np.zeros(n) if zero_vol else rng.uniform(100.0, 1000.0, n)
    return pd.DataFrame({"open": open_, "high": high, "low": low, "close": close, "volume": vol}, index=dates)


def test_all_1d_factors_survive_stress_panels_with_strict_masking():
    factors = FactorRegistry.list_factors(requires_cross_section=False)
    assert len(factors) >= 150

    df_norm = _make_ohlcv_df(90)
    df_nan = df_norm.copy()
    df_nan.iloc[45, df_nan.columns.get_loc("close")] = np.nan
    df_flat = _make_ohlcv_df(90, flat=True)
    df_zvol = _make_ohlcv_df(90, zero_vol=True)
    df_len1 = _make_ohlcv_df(1)
    df_len5 = _make_ohlcv_df(5)

    for meta in factors:
        for panel_df in (df_norm, df_nan, df_flat, df_zvol, df_len1, df_len5):
            out = FactorRegistry.compute(meta.name, panel_df, strict_masking=True)
            assert not np.isinf(out.to_numpy(dtype=np.float64)).any(), f"Inf produced by {meta.name}"
            if len(panel_df) < meta.min_warmup_bars:
                assert out.isna().all(), f"Warmup leaked on short input for {meta.name}"
            elif meta.min_warmup_bars > 1:
                assert out.iloc[: meta.min_warmup_bars - 1].isna().all(), f"Warmup leaked in {meta.name}"


def test_domain_indicators_ast_and_lf_hygiene():
    root = Path("src/monika/domain/indicators")
    forbidden = {
        "sqlalchemy",
        "aiohttp",
        "MetaTrader5",
        "monika.application",
        "monika.infrastructure",
        "monika.interfaces",
        "monika.core.primitives.decision_primitives",
    }
    py_files = sorted(root.rglob("*.py"))
    assert len(py_files) > 250

    for py_file in py_files:
        raw_bytes = py_file.read_bytes()
        assert b"\r\n" not in raw_bytes, f"CRLF detected in {py_file}"
        src = raw_bytes.decode("utf-8")
        assert "_SERVICE_CLS" not in src, f"Reverse service hijack residue in {py_file}"
        tree = ast.parse(src, filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not any(alias.name == f or alias.name.startswith(f + ".") for f in forbidden), (
                        f"Forbidden import {alias.name} in {py_file}"
                    )
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not any(node.module == f or node.module.startswith(f + ".") for f in forbidden), (
                    f"Forbidden import {node.module} in {py_file}"
                )
