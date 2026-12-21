"""Full statement & branch coverage tests for academic/microstructure/qlib158 factors, registry, vector engine, and primitives."""

from __future__ import annotations

import importlib
import sys
import types
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd
import polars as pl
import pytest

from monika.domain.indicators.alpha_zoo import (
    AlphaMeta,
    FactorRegistry,
    FactorSignal,
    RegistryError,
    VectorFactorEngine,
    VectorFactorResult,
    get_vector_factor_engine,
    load_alpha_meta_from_py,
)
from monika.domain.indicators.alpha_zoo.registry import parse_alpha_meta_from_source
from monika.domain.indicators.primitives import (
    CrossSectionRequiredError,
    Market,
    _as_float,
    _calc_resi_rsqr,
    cross_sectional_zscore,
    decay_linear,
    delta,
    industry_neutralize,
    observed_over,
    rank,
    safe_div,
    scale,
    signed_power,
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
    vwap,
    zscore,
)
from monika.domain.ports.auth_mcp_port import AlphaCatalogPort
from monika.infrastructure.adapters.auth_mcp_adapter import FileAlphaCatalogAdapter


def _make_academic_panel(n_bars: int = 290, seed: int = 202) -> dict[str, pd.DataFrame]:
    rng = np.random.default_rng(seed)
    dates = pd.date_range("2025-01-01", periods=n_bars, freq="1D", tz="UTC")
    tickers = ["AAPL", "MSFT", "GOOG", "NVDA"]
    drifts = np.array([0.0005, -0.0001, 0.0008, 0.0002])
    vols = np.array([0.014, 0.019, 0.023, 0.027])
    rets = rng.normal(drifts, vols, size=(n_bars, len(tickers)))
    close_arr = 100.0 * np.exp(np.cumsum(rets, axis=0))
    open_arr = close_arr * (1.0 + rng.normal(0.0, 0.005, size=(n_bars, len(tickers))))
    spread = np.abs(rng.normal(0.01, 0.004, size=(n_bars, len(tickers)))) * close_arr
    high_arr = np.maximum(open_arr, close_arr) + spread
    low_arr = np.maximum(1.0, np.minimum(open_arr, close_arr) - spread)
    vol_arr = rng.uniform(500.0, 5000.0, size=(n_bars, len(tickers)))
    return {
        "open": pd.DataFrame(open_arr, index=dates, columns=tickers),
        "high": pd.DataFrame(high_arr, index=dates, columns=tickers),
        "low": pd.DataFrame(low_arr, index=dates, columns=tickers),
        "close": pd.DataFrame(close_arr, index=dates, columns=tickers),
        "volume": pd.DataFrame(vol_arr, index=dates, columns=tickers),
    }


def test_academic_factors_full_coverage_and_causality(monkeypatch: pytest.MonkeyPatch):
    academic_dir = Path("src/monika/domain/indicators/alpha_zoo/factors/academic")
    mod_names = sorted(p.stem for p in academic_dir.glob("*.py") if p.name != "__init__.py")
    assert len(mod_names) == 13

    modules = [importlib.import_module(f"monika.domain.indicators.alpha_zoo.factors.academic.{n}") for n in mod_names]
    panel = _make_academic_panel(n_bars=290, seed=202)
    single_panel = {k: v[["AAPL"]].copy() for k, v in panel.items()}
    short_panel = {k: v.iloc[:60].copy() for k, v in panel.items()}

    # Inject a NaN span inside correlation_rewiring window so missing-coverage path runs too.
    panel_with_gaps = {k: v.copy() for k, v in panel.items()}
    panel_with_gaps["close"].iloc[150:175, 0] = np.nan

    for mod in modules:
        res = mod.compute(panel)
        assert isinstance(res, pd.DataFrame)
        assert res.shape == (290, 4)
        assert not np.isinf(res.to_numpy(dtype=np.float64)).any()
        warmup = int(mod.__alpha_meta__["min_warmup_bars"])
        assert res.iloc[min(warmup, 280) :].notna().any().any()

        # Short panel exercises warmup early-exit (e.g. correlation_rewiring 0-iteration loop).
        res_short = mod.compute(short_panel)
        assert res_short.shape == (60, 4)

        if mod.__name__.endswith("market_excess_return") or not mod.__alpha_meta__.get("requires_cross_section"):
            res_single = mod.compute(single_panel)
            assert res_single.shape == (290, 1)
        else:
            with pytest.raises(CrossSectionRequiredError):
                mod.compute(single_panel)

    corr_mod = importlib.import_module("monika.domain.indicators.alpha_zoo.factors.academic.correlation_rewiring")
    gap_res = corr_mod.compute(panel_with_gaps)
    assert np.isnan(gap_res.iloc[180, 0])
    rust_corr = corr_mod.compute(panel)
    monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
    py_corr = corr_mod.compute(panel)
    py_gap = corr_mod.compute(panel_with_gaps)
    monkeypatch.delenv("MONIKA_DISABLE_RUST_ACCEL", raising=False)
    np.testing.assert_allclose(rust_corr.to_numpy(), py_corr.to_numpy(), rtol=1e-9, atol=1e-12, equal_nan=True)
    np.testing.assert_allclose(gap_res.to_numpy(), py_gap.to_numpy(), rtol=1e-9, atol=1e-12, equal_nan=True)

    split = 265
    shocked = {k: v.copy() for k, v in panel.items()}
    shocked["close"].iloc[split:] *= 3.0
    shocked["volume"].iloc[split:] *= 5.0
    for mod in modules:
        np.testing.assert_allclose(
            mod.compute(panel).iloc[:split].to_numpy(dtype=np.float64),
            mod.compute(shocked).iloc[:split].to_numpy(dtype=np.float64),
            rtol=1e-9,
            atol=1e-12,
            equal_nan=True,
        )


def test_qlib158_and_microstructure_all_factors_full_coverage():
    panel_multi = _make_academic_panel(n_bars=90, seed=404)
    panel = {k: v[["AAPL"]].copy() for k, v in panel_multi.items()}
    panel["vwap"] = (panel["high"] + panel["low"] + panel["close"] + panel["open"]) / 4.0
    panel["amount"] = panel["close"] * panel["volume"]

    qlib_dir = Path("src/monika/domain/indicators/alpha_zoo/factors/microsoft_qlib_158")
    qlib_names = sorted(p.stem for p in qlib_dir.glob("*.py") if p.name != "__init__.py")
    assert len(qlib_names) == 154

    micro_dir = Path("src/monika/domain/indicators/alpha_zoo/factors/microstructure")
    micro_names = sorted(p.stem for p in micro_dir.glob("*.py") if p.name != "__init__.py")
    assert len(micro_names) == 4

    for pkg, names in (("microsoft_qlib_158", qlib_names), ("microstructure", micro_names)):
        for name in names:
            mod = importlib.import_module(f"monika.domain.indicators.alpha_zoo.factors.{pkg}.{name}")
            res = mod.compute(panel)
            assert isinstance(res, pd.DataFrame)
            assert res.shape == (90, 1)
            assert not np.isinf(res.to_numpy(dtype=np.float64)).any()
            assert res.iloc[65:].notna().any().any(), f"{name} produced all-NaN post-warmup"


def test_cross_sectional_primitives_full_coverage():
    idx = pd.date_range("2025-01-01", periods=4, freq="1D")
    s = pd.Series([1.0, 2.0, 3.0, 4.0], index=idx, name="s")
    df_1col = pd.DataFrame({"A": s})
    arr = np.array([[1.0, 2.0], [3.0, 4.0]])

    for op in (rank, zscore, scale):
        with pytest.raises(CrossSectionRequiredError):
            op(s)
        with pytest.raises(CrossSectionRequiredError):
            op(df_1col)
        with pytest.raises(CrossSectionRequiredError):
            op(arr)

    df_multi = pd.DataFrame(
        {
            "A": [1.0, 2.0, 0.0, np.inf],
            "B": [3.0, 2.0, 0.0, 2.0],
            "C": [5.0, 2.0, 0.0, 4.0],
        },
        index=idx,
    )
    r = rank(df_multi)
    assert r.iloc[0, 0] == pytest.approx(1.0 / 3.0)

    z = zscore(df_multi)
    assert z.iloc[0, 0] == pytest.approx(-1.0)
    assert np.isnan(z.iloc[1, 0])
    assert np.isnan(z.iloc[3, 0])

    sc = scale(df_multi, a=2.0)
    assert sc.iloc[0].abs().sum() == pytest.approx(2.0)
    assert np.isnan(sc.iloc[2, 0])

    with pytest.raises(CrossSectionRequiredError):
        cross_sectional_zscore(s, allow_single_asset_passthrough=False)
    with pytest.raises(CrossSectionRequiredError):
        cross_sectional_zscore(df_1col, allow_single_asset_passthrough=False)
    assert cross_sectional_zscore(s, allow_single_asset_passthrough=True) is s
    assert cross_sectional_zscore(df_1col, allow_single_asset_passthrough=True) is df_1col
    assert cross_sectional_zscore(df_multi.iloc[:2]).shape == (2, 3)

    assert industry_neutralize(s, {}) is s
    assert industry_neutralize(df_1col, {}) is df_1col

    df_small = pd.DataFrame({"A": [1.0, 2.0], "B": [3.0, 4.0], "C": [np.nan, 6.0]}, index=idx[:2])
    sec_df = pd.DataFrame(
        {"A": ["TECH", "TECH"], "B": ["TECH", "TECH"], "C": ["FIN", "FIN"]},
        index=idx[:2],
    )
    assert industry_neutralize(df_small, None).iloc[0, 0] == pytest.approx(-1.0)
    assert industry_neutralize(df_small, {"sector": "bad"}).iloc[0, 0] == pytest.approx(-1.0)
    assert industry_neutralize(df_small, {"sector": sec_df.iloc[:1]}).iloc[0, 0] == pytest.approx(-1.0)

    sec_res = industry_neutralize(df_small, {"sector": sec_df})
    assert sec_res.iloc[0, 0] == pytest.approx(-1.0)
    assert np.isnan(sec_res.iloc[0, 2])
    assert sec_res.iloc[1, 2] == pytest.approx(0.0)

    # Dynamic per-row sector changes + all-NaN row
    df_dyn = pd.DataFrame(
        {"A": [1.0, 2.0, np.nan], "B": [3.0, 4.0, np.nan], "C": [5.0, 6.0, np.nan]},
        index=idx[:3],
    )
    sec_dyn = pd.DataFrame(
        {"A": ["TECH", "FIN", "TECH"], "B": ["TECH", "TECH", "FIN"], "C": ["FIN", "FIN", "FIN"]},
        index=idx[:3],
    )
    dyn_res = industry_neutralize(df_dyn, {"sector": sec_dyn})
    assert dyn_res.iloc[0, 0] == pytest.approx(-1.0)
    assert dyn_res.iloc[1, 0] == pytest.approx(-2.0)
    assert np.isnan(dyn_res.iloc[2, 0])

    empty_df = pd.DataFrame({"A": pd.Series(dtype=float), "B": pd.Series(dtype=float)})
    empty_sec = pd.DataFrame({"A": pd.Series(dtype=object), "B": pd.Series(dtype=object)})
    assert industry_neutralize(empty_df, {"sector": empty_sec}).empty


def test_math_ops_primitives_full_coverage():
    assert Market.CRYPTO.value == "crypto"

    df_int = pd.DataFrame({"a": [1, 2], "b": [3, 4]})
    df_f = _as_float(df_int)
    assert df_f.dtypes.eq(np.float64).all()
    assert _as_float(df_f) is df_f

    s_int = pd.Series([1, 2], name="x")
    s_f = _as_float(s_int)
    assert s_f.dtype == np.float64
    assert _as_float(s_f) is s_f
    raw_list = [1, 2]
    assert _as_float(raw_list) is raw_list

    # vwap variants
    df_vwap = pd.DataFrame({"high": [12.0], "low": [8.0], "close": [10.0], "open": [10.0], "vwap": [11.0]})
    assert vwap(df_vwap).iloc[0] == pytest.approx(11.0)
    assert vwap(df_vwap.drop(columns=["vwap"])).iloc[0] == pytest.approx(10.0)
    assert vwap({"vwap": df_vwap["vwap"]}).iloc[0] == pytest.approx(11.0)
    assert vwap({"high": s_f, "low": s_f, "close": s_f, "open": s_f}).iloc[0] == pytest.approx(1.0)
    assert vwap({"close": s_f}).iloc[0] == pytest.approx(1.0)
    assert vwap({}).empty
    assert vwap(s_f) is s_f
    assert vwap(123).empty

    # safe_div across Polars Expr, Polars Series, pandas DataFrame/Series, numpy, scalars
    pl_df = pl.DataFrame({"a": [10.0, 20.0], "b": [2.0, 0.0]})
    res_expr_l = pl_df.select(safe_div(pl.col("a"), 2.0).alias("x"))["x"].to_list()
    assert res_expr_l[0] == pytest.approx(5.0)
    res_expr_r = pl_df.select(safe_div(10.0, pl.col("b")).alias("x"))["x"].to_list()
    assert res_expr_r[0] == pytest.approx(5.0) and res_expr_r[1] is None

    pl_s = pl.Series("v", [2.0, 0.0])
    assert safe_div(10.0, pl_s)[0] == pytest.approx(5.0)
    assert safe_div(pl.Series("v", [10.0, 20.0]), 2.0)[1] == pytest.approx(10.0)

    pd_df = pd.DataFrame({"a": [10.0, 20.0], "b": [6.0, 8.0]})
    pd_col_s = pd.Series([2.0, 2.0], index=["a", "b"])
    assert safe_div(pd_df, 2.0).iloc[0, 0] == pytest.approx(5.0)
    assert safe_div(20.0, pd_df).iloc[0, 0] == pytest.approx(2.0)
    assert safe_div(pd_col_s, pd_df).iloc[0, 0] == pytest.approx(0.2)

    pd_s = pd.Series([10.0, 20.0], name="s")
    assert safe_div(pd_s, pd.Series([2.0, 0.0])).iloc[0] == pytest.approx(5.0)
    assert np.isnan(safe_div(20.0, pd.Series([2.0, 0.0])).iloc[1])
    assert np.isnan(safe_div(10.0, 0.0))
    assert safe_div(10.0, 2.0) == pytest.approx(5.0)
    np.testing.assert_allclose(
        safe_div(np.array([4.0, 4.0]), np.array([2.0, 0.0])),
        [2.0, np.nan],
        equal_nan=True,
    )

    # delta across Polars, pandas, numpy short and long
    with pytest.raises(ValueError, match="lookahead violation"):
        delta(pd_s, 0)
    pl_d = pl_df.select(delta(pl.col("a"), 1).alias("d"))["d"].to_list()
    assert pl_d[0] is None and pl_d[1] == pytest.approx(10.0)
    assert delta(pl_s, 1)[1] == pytest.approx(-2.0)
    pl_df_delta = delta(pl_df, 1)
    assert pl_df_delta["a"][1] == pytest.approx(10.0)
    np.testing.assert_allclose(delta(np.array([1.0, 4.0, 9.0]), 1), [np.nan, 3.0, 5.0], equal_nan=True)
    np.testing.assert_allclose(delta(np.array([1.0, 4.0]), 5), [np.nan, np.nan], equal_nan=True)

    # signed_power
    sp_df = signed_power(pd.DataFrame({"x": [-4.0, 9.0]}), 0.5)
    np.testing.assert_allclose(sp_df["x"].to_numpy(), [-2.0, 3.0])
    sp_s = signed_power(pd.Series([-4.0, 9.0], name="x"), 0.5)
    np.testing.assert_allclose(sp_s.to_numpy(), [-2.0, 3.0])
    sp_arr = signed_power(np.array([-4.0, 1e308]), 2.0)
    assert sp_arr[0] == pytest.approx(-16.0) and np.isnan(sp_arr[1])

    # observed_over
    with pytest.raises(ValueError, match="requires at least one"):
        observed_over()
    s1 = pd.Series([1.0, np.nan, 3.0, 4.0, 5.0])
    s2 = pd.Series([1.0, 2.0, 3.0, 4.0, 5.0])
    mask = observed_over((s1, 2), (s2, 2))
    assert not bool(mask.iloc[2])
    assert bool(mask.iloc[4])


def test_time_series_primitives_full_coverage(monkeypatch):
    s = pd.Series([10.0, 20.0, 15.0, 30.0, 25.0, 35.0], name="px")
    s_nan = pd.Series([10.0, np.nan, 15.0, 30.0, 25.0, 35.0], name="px")
    df = pd.DataFrame({"a": s, "b": [5.0, 6.0, 7.0, 8.0, 9.0, 10.0]})
    df_nan = pd.DataFrame({"a": s_nan, "b": [5.0, 6.0, np.nan, 8.0, 9.0, 10.0]})
    arr_1d = s.to_numpy(dtype=np.float64)

    # Invalid window guards
    for fn, args in [
        (ts_rank, (s, 0)),
        (ts_zscore, (s, 1)),
        (ts_scale, (s, 0)),
        (ts_corr, (s, s, 1)),
        (ts_cov, (s, s, 1)),
        (ts_mean, (s, 0)),
        (ts_sum, (s, 0)),
        (ts_std, (s, 1)),
        (ts_max, (s, 0)),
        (ts_min, (s, 0)),
        (ts_argmax, (s, 0)),
        (ts_argmin, (s, 0)),
        (decay_linear, (s, 0)),
    ]:
        with pytest.raises(ValueError):
            fn(*args)

    # Rust-accelerated fast paths (Series, DataFrame, 1D/0D ndarray, list)
    assert isinstance(ts_rank(s, 3), pd.Series)
    assert isinstance(ts_rank(df, 3), pd.DataFrame)
    assert isinstance(ts_corr(s, s * 2.0, 3), pd.Series)
    assert isinstance(ts_corr(df, df * 2.0, 3), pd.DataFrame)
    assert isinstance(ts_cov(s, s * 2.0, 3), pd.Series)
    assert isinstance(ts_cov(df, df * 2.0, 3), pd.DataFrame)
    assert isinstance(ts_mean(arr_1d, 3), np.ndarray)
    with pytest.raises(ValueError, match="1-dimensional"):
        ts_mean(np.zeros((3, 2)), 2)
    assert isinstance(ts_sum([1.0, 2.0, 3.0, 4.0], 2), np.ndarray)
    assert isinstance(ts_max(s, 3), pd.Series)
    assert isinstance(ts_min(df, 3), pd.DataFrame)
    assert isinstance(ts_argmax(s, 3), pd.Series)
    assert isinstance(ts_argmin(s, 3), pd.Series)
    assert isinstance(decay_linear(s, 3), pd.Series)
    assert isinstance(decay_linear(df, 3), pd.DataFrame)

    # Polars paths
    pl_df = pl.DataFrame({"x": [1.0, 2.0, 3.0, 4.0, 5.0]})
    assert pl_df.select(ts_mean(pl.col("x"), 2))["x"][1] == pytest.approx(1.5)
    assert ts_mean(pl_df, 2)["x"][1] == pytest.approx(1.5)
    assert ts_std(pl_df, 2)["x"][1] == pytest.approx(np.sqrt(0.5))
    assert pl_df.select(decay_linear(pl.col("x"), 1))["x"][0] == pytest.approx(1.0)
    assert pl_df.select(decay_linear(pl.col("x"), 3))["x"][2] == pytest.approx(14.0 / 6.0)
    assert decay_linear(pl.Series("x", [1.0, 2.0, 3.0]), 1)[0] == pytest.approx(1.0)
    assert decay_linear(pl.Series("x", [1.0, 2.0, 3.0]), 3)[2] == pytest.approx(14.0 / 6.0)

    # List inputs on ts_zscore / ts_scale
    tz_list = ts_zscore([1.0, 1.0, 1.0, 2.0], 2)
    assert np.isnan(tz_list.iloc[1])
    ts_sc_list = ts_scale([0.0, 0.0, 2.0, 4.0], 2)
    assert np.isnan(ts_sc_list.iloc[1])

    # _calc_resi_rsqr edge cases
    resi_bad_w, rsqr_bad_w = _calc_resi_rsqr(pd.DataFrame({"close": [1.0, 2.0, 3.0]}), 1)
    assert resi_bad_w.isna().all() and rsqr_bad_w.isna().all()

    resi_all_nan, rsqr_all_nan = _calc_resi_rsqr(pd.DataFrame({"close": [np.nan, np.nan, np.nan, np.nan]}), 3)
    assert resi_all_nan.isna().all() and rsqr_all_nan.isna().all()

    resi_flat, rsqr_flat = _calc_resi_rsqr(pd.DataFrame({"close": [5.0, 5.0, 5.0, 5.0]}), 3)
    assert resi_flat.iloc[2] == pytest.approx(0.0) and rsqr_flat.iloc[2] == pytest.approx(0.0)

    # Pure-Python/NumPy fallback paths with Rust disabled
    monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
    assert isinstance(ts_prod(s, 3), pd.Series)
    assert isinstance(ts_prod(df, 3), pd.DataFrame)
    assert isinstance(ts_cov(s, s * 2.0, 3), pd.Series)
    assert isinstance(ts_cov(df, df * 2.0, 3), pd.DataFrame)
    resi_py, rsqr_py = _calc_resi_rsqr(pd.DataFrame({"close": [1.0, 2.5, 2.0, 4.0, 5.0]}), 3)
    assert np.isfinite(resi_py.iloc[2]) and 0.0 <= rsqr_py.iloc[2] <= 1.0
    resi_nan_py, rsqr_nan_py = _calc_resi_rsqr(pd.DataFrame({"close": [np.nan, np.nan, np.nan, np.nan]}), 3)
    assert resi_nan_py.isna().all() and rsqr_nan_py.isna().all()
    assert ts_rank(s.iloc[:2], 5).isna().all()
    assert ts_rank(df.iloc[:2], 5).isna().all().all()
    assert ts_rank(s_nan, 3).iloc[4] >= 0.0
    assert ts_rank(df_nan, 3).iloc[4, 0] >= 0.0

    assert isinstance(ts_corr(s, s * 2.0, 3), pd.Series)
    assert isinstance(ts_mean(arr_1d, 3), np.ndarray)
    assert isinstance(ts_std(arr_1d, 3), np.ndarray)
    assert isinstance(ts_mean(s, 3), pd.Series)
    assert isinstance(ts_std(s, 3), pd.Series)
    assert isinstance(ts_sum(df, 3), pd.DataFrame)
    assert isinstance(ts_std(df, 3), pd.DataFrame)
    assert isinstance(ts_mean([1.0, 2.0, 3.0, 4.0], 2), np.ndarray)
    assert isinstance(ts_std([1.0, 2.0, 3.0, 4.0], 2), np.ndarray)

    argmax_fb_s = ts_argmax(s_nan, 3)
    argmax_fb_df = ts_argmax(df_nan, 3)
    assert np.isnan(argmax_fb_s.iloc[2]) and argmax_fb_s.iloc[4] == pytest.approx(1.0)
    assert np.isnan(argmax_fb_df.iloc[2, 0]) and argmax_fb_df.iloc[4, 0] == pytest.approx(1.0)

    argmin_fb_s = ts_argmin(s_nan, 3)
    argmin_fb_df = ts_argmin(df_nan, 3)
    assert np.isnan(argmin_fb_s.iloc[2]) and argmin_fb_s.iloc[4] == pytest.approx(0.0)
    assert np.isnan(argmin_fb_df.iloc[2, 0]) and argmin_fb_df.iloc[4, 0] == pytest.approx(0.0)

    assert decay_linear(s.iloc[:2], 5).isna().all()
    assert decay_linear(df.iloc[:2], 5).isna().all().all()
    dl_fb_s = decay_linear(s_nan, 3)
    dl_fb_df = decay_linear(df_nan, 3)
    assert np.isnan(dl_fb_s.iloc[2]) and np.isfinite(dl_fb_s.iloc[4])
    assert np.isnan(dl_fb_df.iloc[2, 0]) and np.isfinite(dl_fb_df.iloc[4, 0])

    # Exercise bottleneck acceleration branch cleanly with a pure-Python module implementing move_argmax/move_argmin
    import monika.domain.indicators.primitives.time_series as ts_mod

    fake_bn = types.ModuleType("bottleneck")

    def _move_argmax(a: np.ndarray, window: int, min_count: int | None = None, axis: int = -1) -> np.ndarray:
        if window > a.shape[0]:
            raise ValueError(f"Moving window (={window}) must between 1 and {a.shape[0]}, inclusive")
        out = np.full(a.shape, np.nan, dtype=np.float64)
        mc = window if min_count is None else min_count
        for i in range(mc - 1, a.shape[0]):
            for c in range(a.shape[1]):
                win = a[i - window + 1 : i + 1, c]
                if not np.isnan(win).any():
                    out[i, c] = float((window - 1) - int(np.argmax(win)))
        return out

    def _move_argmin(a: np.ndarray, window: int, min_count: int | None = None, axis: int = -1) -> np.ndarray:
        if window > a.shape[0]:
            raise ValueError(f"Moving window (={window}) must between 1 and {a.shape[0]}, inclusive")
        out = np.full(a.shape, np.nan, dtype=np.float64)
        mc = window if min_count is None else min_count
        for i in range(mc - 1, a.shape[0]):
            for c in range(a.shape[1]):
                win = a[i - window + 1 : i + 1, c]
                if not np.isnan(win).any():
                    out[i, c] = float((window - 1) - int(np.argmin(win)))
        return out

    setattr(fake_bn, "move_argmax", _move_argmax)
    setattr(fake_bn, "move_argmin", _move_argmin)
    monkeypatch.setitem(sys.modules, "bottleneck", fake_bn)
    try:
        reloaded = importlib.reload(ts_mod)
        assert reloaded.HAS_BOTTLENECK is True
        bn_max_s = reloaded.ts_argmax(s_nan, 3)
        bn_max_df = reloaded.ts_argmax(df_nan, 3)
        bn_min_s = reloaded.ts_argmin(s_nan, 3)
        bn_min_df = reloaded.ts_argmin(df_nan, 3)
        np.testing.assert_allclose(bn_max_s.to_numpy(), argmax_fb_s.to_numpy(), equal_nan=True)
        np.testing.assert_allclose(bn_max_df.to_numpy(), argmax_fb_df.to_numpy(), equal_nan=True)
        np.testing.assert_allclose(bn_min_s.to_numpy(), argmin_fb_s.to_numpy(), equal_nan=True)
        np.testing.assert_allclose(bn_min_df.to_numpy(), argmin_fb_df.to_numpy(), equal_nan=True)
        short_s = pd.Series([1.0, 2.0, 3.0], name="short")
        assert reloaded.ts_argmax(short_s, 5).isna().all()
        assert reloaded.ts_argmin(short_s, 5).isna().all()
    finally:
        monkeypatch.delitem(sys.modules, "bottleneck", raising=False)
        importlib.reload(ts_mod)


class _TestCatalogPort(AlphaCatalogPort):
    """Typed in-memory AlphaCatalogPort for deterministic registry testing."""

    def __init__(self, sources: list[tuple[Path, str]], callables: dict[str, object]) -> None:
        self._sources = sources
        self._callables = callables

    def load_catalog_dict(self, catalog_path: Optional[Path] = None) -> dict[str, object]:
        return {}

    def hydrate_factor_registry(self, catalog_path: Optional[Path] = None) -> int:
        return 0

    def read_factor_source(self, file_path: Path) -> str:
        for p, src in self._sources:
            if p == file_path:
                return src
        raise FileNotFoundError(str(file_path))

    def discover_factor_sources(self, factors_dir: Path) -> list[tuple[Path, str]]:
        return list(self._sources)

    def load_factor_compute(self, module_name: str, file_path: Path) -> object:
        return self._callables.get(str(file_path))


def test_factor_registry_full_coverage():
    try:
        # parse_alpha_meta_from_source & load_alpha_meta_from_py
        parsed_theme = parse_alpha_meta_from_source(
            "X = 1\n__alpha_meta__ = {'theme': ['reversal'], 'min_warmup_bars': 3}\n",
            fallback_name="fb",
        )
        assert parsed_theme.name == "fb"
        assert parsed_theme.category == "mean_reversion"
        assert parsed_theme.parameters["lookback"] == 3

        loaded_wq1 = load_alpha_meta_from_py(
            Path("src/monika/domain/indicators/alpha_zoo/factors/worldquant_101/wq_alpha_001.py"),
            catalog_port=FileAlphaCatalogAdapter(),
        )
        assert loaded_wq1.name == "alpha101_001"

        with pytest.raises(RegistryError, match="not a dict"):
            parse_alpha_meta_from_source("__alpha_meta__ = [1, 2]\n", fallback_name="x")

        with pytest.raises(RegistryError, match="No valid __alpha_meta__"):
            parse_alpha_meta_from_source("OTHER = {'id': 'a'}\n", fallback_name="x")

        # Port unconfigured error & ensure_zoo_loaded without port
        FactorRegistry.configure_catalog_port(None)
        FactorRegistry.clear()
        with pytest.raises(RegistryError, match="AlphaCatalogPort not configured"):
            FactorRegistry.get_catalog_port()
        FactorRegistry.ensure_zoo_loaded()

        # Missing file on load_alpha_meta_from_py
        empty_port = _TestCatalogPort([], {})
        with pytest.raises(RegistryError, match="Factor source file not found"):
            load_alpha_meta_from_py(Path("does_not_exist.py"), catalog_port=empty_port)

        # Hydrate from catalog (valid + invalid + empty)
        FactorRegistry.clear()
        assert FactorRegistry.hydrate_from_catalog({}) == 0
        loaded_count = FactorRegistry.hydrate_from_catalog(
            {
                "skip_missing_fields": {"family": "", "file_name": ""},
                "skip_missing_file": {"family": "worldquant_101", "file_name": "nope.py"},
                "valid_wq": {
                    "id": "alpha101_001",
                    "family": "worldquant_101",
                    "file_name": "wq_alpha_001.py",
                    "category": "mean-reversion",
                    "min_warmup_bars": 25,
                },
            }
        )
        assert loaded_count == 1
        assert len(FactorRegistry.list_factors(category="mean_reversion")) == 1

        # Custom port covering _wrap_factor_callable array return, _alias_names edge cases, _resolve_alias, load_zoo_factors
        p_qlib_custom = Path("microsoft_qlib_158/custom_qlib.py")
        p_bad_meta = Path("academic/bad_meta.py")
        p_non_callable = Path("academic/non_callable.py")
        p_qlib_num = Path("microsoft_qlib_158/qlib_wvma12.py")

        custom_port = _TestCatalogPort(
            sources=[
                (p_qlib_custom, "__alpha_meta__ = {'id': 'custom_qlib', 'min_warmup_bars': 2}\n"),
                (p_bad_meta, "NO_META = 1\n"),
                (p_non_callable, "__alpha_meta__ = {'id': 'non_callable', 'min_warmup_bars': 2}\n"),
                (p_qlib_num, "__alpha_meta__ = {'id': 'qlib_wvma12', 'min_warmup_bars': 2}\n"),
            ],
            callables={
                str(p_qlib_custom): lambda panel: np.ones(len(panel["close"]), dtype=np.float64),
                str(p_non_callable): "not_callable",
                str(p_qlib_num): lambda panel: panel["close"] * 2.0,
            },
        )
        FactorRegistry.configure_catalog_port(custom_port)
        FactorRegistry.clear()

        # Decorator & register_manual & alias resolution against _FACTORS and _LAZY_MANIFEST
        @FactorRegistry.register(
            AlphaMeta(name="reg_dec_1", category="momentum", lookback=3, columns_required=["close"], min_warmup_bars=2)
        )
        def _dec_factor(panel: dict[str, pd.DataFrame]) -> list[float]:
            return [1.0] * len(panel["close"])

        FactorRegistry.register_manual(
            "custom_alpha20",
            lambda df: pd.DataFrame({"a": df["close"], "b": df["close"]}),
            AlphaMeta(
                name="custom_alpha20", category="momentum", lookback=2, columns_required=["close"], min_warmup_bars=2
            ),
        )
        FactorRegistry.register_manual(
            "qlib_foo_15",
            lambda df: df["close"],
            AlphaMeta(
                name="qlib_foo_15", category="momentum", lookback=2, columns_required=["close"], min_warmup_bars=2
            ),
        )
        FactorRegistry.register_manual(
            "zero_warmup_duck",
            lambda df: pd.Series(np.arange(len(df), dtype=float), index=df.index),
            AlphaMeta.model_construct(
                name="zero_warmup_duck",
                category="momentum",
                lookback=1,
                columns_required=["close"],
                min_warmup_bars=0,
                decay_horizon=5,
                direction="positive_bullish",
                requires_cross_section=False,
            ),
        )
        FactorRegistry.register_manual(
            "failing_factor",
            lambda _arg: (_ for _ in ()).throw(RuntimeError("boom")),
            AlphaMeta(
                name="failing_factor", category="momentum", lookback=2, columns_required=["close"], min_warmup_bars=2
            ),
        )
        FactorRegistry.register_manual(
            "short_idx_factor",
            lambda df: pd.Series([1.0, 2.0], index=[0, 2]),
            AlphaMeta(
                name="short_idx_factor", category="momentum", lookback=2, columns_required=["close"], min_warmup_bars=1
            ),
        )

        # Trigger lazy manifest + _resolve_alias paths (with and without underscore)
        fn_lazy, _ = FactorRegistry.get("qlib_wvma_12")
        assert callable(fn_lazy)
        fn_factors_alias1, _ = FactorRegistry.get("custom_alpha_20")
        assert callable(fn_factors_alias1)
        fn_factors_alias2, _ = FactorRegistry.get("qlib_foo15")
        assert callable(fn_factors_alias2)

        with pytest.raises(RegistryError, match="not registered"):
            FactorRegistry.get("non_callable")
        with pytest.raises(RegistryError, match="not registered"):
            FactorRegistry.get("unknown_alpha")
        with pytest.raises(RegistryError, match="not registered"):
            FactorRegistry.get("unknown")

        df_test = pd.DataFrame({"close": [10.0, 11.0, 12.0, 13.0]})
        df_ohlcv = pd.DataFrame(
            {
                "open": [10.0, 11.0, 12.0, 13.0],
                "high": [11.0, 12.0, 13.0, 14.0],
                "low": [9.0, 10.0, 11.0, 12.0],
                "close": [10.0, 11.0, 12.0, 13.0],
                "volume": [100.0, 110.0, 120.0, 130.0],
            }
        )
        s_dec = FactorRegistry.compute("reg_dec_1", df_ohlcv, strict_masking=False)
        assert s_dec.iloc[1] == pytest.approx(1.0)

        s_qlib = FactorRegistry.compute("custom_qlib", df_test)
        assert s_qlib.iloc[2] == pytest.approx(1.0)

        df_nan_close = pd.DataFrame({"close": [10.0, np.nan, 12.0, 13.0]})
        s_masked = FactorRegistry.compute("custom_qlib", df_nan_close, strict_masking=True)
        assert np.isnan(s_masked.iloc[1]) and s_masked.iloc[2] == pytest.approx(1.0)

        s_mismatched = FactorRegistry.compute("short_idx_factor", df_nan_close, strict_masking=True)
        assert s_mismatched.iloc[0] == pytest.approx(1.0) and s_mismatched.loc[2] == pytest.approx(2.0)

        s_zero = FactorRegistry.compute("zero_warmup_duck", df_test, strict_masking=False)
        assert s_zero.iloc[0] == pytest.approx(0.0)

        with pytest.raises(RegistryError, match="requires column"):
            FactorRegistry.compute("reg_dec_1", pd.DataFrame({"open": [1.0, 2.0]}))

        with pytest.raises(RegistryError, match="multi-column DataFrame"):
            FactorRegistry.compute("custom_alpha20", df_test)

        all_out = FactorRegistry.compute_all(df_test)
        assert all_out["failing_factor"].isna().all()

        loaded_dir_count = FactorRegistry.load_zoo_factors(Path("fake_dir"))
        assert loaded_dir_count == 2
        FactorRegistry.load_zoo_factors()
    finally:
        FactorRegistry.configure_catalog_port(FileAlphaCatalogAdapter())
        FactorRegistry.clear()
        FactorRegistry.ensure_zoo_loaded()


def test_vector_factor_engine_full_coverage():
    try:
        VectorFactorEngine.reset()
        engine = get_vector_factor_engine()
        assert len(engine.get_available_factors(include_cross_sectional=True)) > len(
            engine.get_available_factors(include_cross_sectional=False)
        )

        # Prompt context branches: empty, neutral, bearish
        empty_res = VectorFactorResult(symbol="EURUSD", regime="trending", composite_alpha_score=0.0, factor_count=0)
        assert "Insufficient data" in empty_res.to_prompt_context()
        assert engine.evaluate(pd.DataFrame(), symbol="EURUSD").factor_count == 0

        neutral_res = VectorFactorResult(symbol="EURUSD", regime="ranging", composite_alpha_score=0.0, factor_count=1)
        assert "(NEUTRAL)" in neutral_res.to_prompt_context()
        bearish_res = VectorFactorResult(
            symbol="EURUSD",
            regime="volatile",
            composite_alpha_score=-0.5,
            factor_count=1,
            top_factors=[
                FactorSignal(
                    factor_id="v1",
                    name="v1",
                    category="volatility",
                    raw_value=1.0,
                    z_score=1.2,
                    signal=0.6,
                    direction="neutral_volatility",
                    description="vol",
                )
            ],
        )
        assert "(BEARISH)" in bearish_res.to_prompt_context()
        assert "[vol]" in bearish_res.to_prompt_context()

        # Uppercase columns + pre-existing amount & vwap + top_k larger than category subset
        n = 35
        rng = np.random.default_rng(17)
        close = 100.0 + np.cumsum(rng.normal(0.0, 0.5, n))
        df_upper = pd.DataFrame(
            {
                "Open": close - 0.1,
                "High": close + 0.4,
                "Low": close - 0.4,
                "Close": close,
                "Volume": rng.uniform(100.0, 500.0, n),
                "Amount": close * 200.0,
                "Vwap": close,
            }
        )
        res_upper = engine.evaluate(df_upper, symbol="XAUUSD", regime="trending", top_k=500)
        assert res_upper.factor_count > 0

        # Second evaluate reuses _executor and covers missing columns / NaN tail / constant std
        df_partial = pd.DataFrame({"close": [10.0] * 14 + [np.nan]})
        res_partial = engine.evaluate(df_partial, symbol="XAUUSD", regime="trending", top_k=5)
        assert res_partial.factor_count == 0

        df_flat = pd.DataFrame(
            {
                "open": [100.0] * 30,
                "high": [101.0] * 30,
                "low": [99.0] * 30,
                "close": [100.0] * 30,
                "volume": [500.0] * 30,
            }
        )
        res_flat = engine.evaluate(df_flat, symbol="FLAT", regime="volatile", top_k=5)
        assert res_flat.composite_alpha_score == 0.0

        # Small candidate set (<= 4 factors) covering sequential path, empty series, exception, lookback<3, vol-only
        FactorRegistry.clear()
        FactorRegistry.configure_catalog_port(None)
        FactorRegistry.register_manual(
            "seq_empty",
            lambda _p: pd.Series(dtype=float),
            AlphaMeta(
                name="seq_empty", category="volatility", lookback=2, columns_required=["close"], min_warmup_bars=2
            ),
        )
        FactorRegistry.register_manual(
            "seq_raise",
            lambda _p: (_ for _ in ()).throw(ValueError("fail")),
            AlphaMeta(
                name="seq_raise", category="volatility", lookback=2, columns_required=["close"], min_warmup_bars=2
            ),
        )
        FactorRegistry.register_manual(
            "seq_vol",
            lambda p: p["close"].diff(),
            AlphaMeta(
                name="seq_vol",
                category="volatility",
                lookback=2,
                columns_required=["close"],
                min_warmup_bars=2,
                direction="neutral_volatility",
            ),
        )
        df_seq = pd.DataFrame({"close": np.linspace(100.0, 120.0, 15)})
        res_vol_only = engine.evaluate(df_seq, symbol="VOL", regime="volatile", top_k=2, lookback_window=10)
        assert res_vol_only.composite_alpha_score == 0.0
        assert res_vol_only.volatility_regime_score >= 0.0

        res_short_win = engine.evaluate(df_seq, symbol="VOL", regime="volatile", top_k=2, lookback_window=2)
        assert res_short_win.factor_count == 0
    finally:
        VectorFactorEngine.reset()
        FactorRegistry.configure_catalog_port(FileAlphaCatalogAdapter())
        FactorRegistry.clear()
        FactorRegistry.ensure_zoo_loaded()
