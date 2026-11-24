"""Full statement & branch coverage tests for all 101 WorldQuant alphas and cross-sectional guards."""

from __future__ import annotations

import importlib
from types import ModuleType
from typing import Any

import numpy as np
import pandas as pd
import pytest

from monika.domain.indicators.primitives import CrossSectionRequiredError


def _load_all_wq_modules() -> list[ModuleType]:
    return [
        importlib.import_module(f"monika.domain.indicators.alpha_zoo.factors.worldquant_101.wq_alpha_{idx:03d}")
        for idx in range(1, 102)
    ]


def _make_multi_asset_panel(n_bars: int = 290, seed: int = 101, *, with_sector: bool = True) -> dict[str, pd.DataFrame]:
    rng = np.random.default_rng(seed)
    dates = pd.date_range("2025-01-01", periods=n_bars, freq="1D", tz="UTC")
    tickers = ["AAPL", "MSFT", "GOOG", "NVDA"]
    drifts = np.array([0.0004, -0.0002, 0.0007, 0.0001])
    vols = np.array([0.015, 0.018, 0.022, 0.026])
    rets = rng.normal(drifts, vols, size=(n_bars, len(tickers)))
    close_arr = 100.0 * np.exp(np.cumsum(rets, axis=0))
    open_arr = close_arr * (1.0 + rng.normal(0.0, 0.006, size=(n_bars, len(tickers))))
    spread = np.abs(rng.normal(0.012, 0.004, size=(n_bars, len(tickers)))) * close_arr
    high_arr = np.maximum(open_arr, close_arr) + spread
    low_arr = np.maximum(1.0, np.minimum(open_arr, close_arr) - spread)
    vol_arr = rng.uniform(500.0, 5000.0, size=(n_bars, len(tickers)))
    vwap_arr = (high_arr + low_arr + close_arr + open_arr) / 4.0

    panel: dict[str, pd.DataFrame] = {
        "open": pd.DataFrame(open_arr, index=dates, columns=tickers),
        "high": pd.DataFrame(high_arr, index=dates, columns=tickers),
        "low": pd.DataFrame(low_arr, index=dates, columns=tickers),
        "close": pd.DataFrame(close_arr, index=dates, columns=tickers),
        "volume": pd.DataFrame(vol_arr, index=dates, columns=tickers),
        "vwap": pd.DataFrame(vwap_arr, index=dates, columns=tickers),
    }
    if with_sector:
        sector_row = ["TECH", "TECH", "COMM", "SEMI"]
        panel["sector"] = pd.DataFrame([sector_row] * n_bars, index=dates, columns=tickers)
    return panel


def _make_single_asset_panel(n_bars: int = 290, *, as_series: bool = False) -> dict[str, pd.DataFrame | pd.Series]:
    multi = _make_multi_asset_panel(n_bars=n_bars, seed=77, with_sector=False)
    if as_series:
        return {k: v["AAPL"].copy() for k, v in multi.items()}
    return {k: v[["AAPL"]].copy() for k, v in multi.items()}


def _shock_panel_future(panel: dict[str, pd.DataFrame], split: int) -> dict[str, pd.DataFrame]:
    shocked: dict[str, pd.DataFrame] = {}
    for key, frame in panel.items():
        if key == "sector":
            shocked[key] = frame.copy()
            continue
        mod = frame.copy()
        if key == "low":
            mod.iloc[split:] = mod.iloc[split:] * 0.25
        elif key == "high":
            mod.iloc[split:] = mod.iloc[split:] * 3.5
        elif key == "volume":
            mod.iloc[split:] = mod.iloc[split:] * 8.0
        else:
            mod.iloc[split:] = mod.iloc[split:] * 2.4
        shocked[key] = mod
    return shocked


def test_wq101_cross_sectional_alphas_reject_single_asset():
    modules = _load_all_wq_modules()
    assert len(modules) == 101

    cs_modules = [m for m in modules if m.__alpha_meta__.get("requires_cross_section")]
    assert len(cs_modules) == 79

    df_panel = _make_single_asset_panel(n_bars=80, as_series=False)
    s_panel = _make_single_asset_panel(n_bars=80, as_series=True)

    for mod in cs_modules:
        with pytest.raises(CrossSectionRequiredError):
            mod.compute(df_panel)
        if not mod.__name__.endswith(("071", "073", "076", "077", "080", "082", "087", "088", "092", "096")):
            with pytest.raises(CrossSectionRequiredError):
                mod.compute(s_panel)


def test_wq101_all_alphas_multi_asset_shape_finiteness_and_sector_fallback():
    modules = _load_all_wq_modules()
    panel_with_sec = _make_multi_asset_panel(n_bars=290, seed=101, with_sector=True)
    panel_no_sec = {k: v for k, v in panel_with_sec.items() if k != "sector"}

    for mod in modules:
        res = mod.compute(panel_with_sec)
        assert isinstance(res, pd.DataFrame), f"{mod.__name__} did not return DataFrame"
        assert res.shape == (290, 4), f"{mod.__name__} bad shape {res.shape}"
        arr = res.to_numpy(dtype=np.float64)
        assert not np.isinf(arr).any(), f"{mod.__name__} emitted Inf"

        warmup = int(mod.__alpha_meta__["min_warmup_bars"])
        post = res.iloc[min(warmup, 280) :]
        assert post.notna().any().any(), f"{mod.__name__} produced all-NaN post-warmup"

        if mod.__alpha_meta__.get("requires_sector"):
            res_fallback = mod.compute(panel_no_sec)
            assert isinstance(res_fallback, pd.DataFrame)
            assert res_fallback.shape == (290, 4)
            assert not np.isinf(res_fallback.to_numpy(dtype=np.float64)).any()


def test_wq101_non_cross_sectional_single_asset_and_all_causality():
    modules = _load_all_wq_modules()
    non_cs = [m for m in modules if not m.__alpha_meta__.get("requires_cross_section")]
    assert len(non_cs) == 22

    df_panel = _make_single_asset_panel(n_bars=290, as_series=False)
    s_panel = _make_single_asset_panel(n_bars=290, as_series=True)
    for mod in non_cs:
        res_df = mod.compute(df_panel)
        assert isinstance(res_df, pd.DataFrame)
        assert res_df.shape == (290, 1)
        assert not np.isinf(res_df.to_numpy(dtype=np.float64)).any()

        if not mod.__name__.endswith("wq_alpha_084"):
            res_s = mod.compute(s_panel)
            assert isinstance(res_s, pd.Series)
            assert len(res_s) == 290
            assert not np.isinf(res_s.to_numpy(dtype=np.float64)).any()

    base = _make_multi_asset_panel(n_bars=290, seed=314, with_sector=True)
    split = 270
    shocked = _shock_panel_future(base, split=split)
    for mod in modules:
        out_base = mod.compute(base).iloc[:split].to_numpy(dtype=np.float64)
        out_shock = mod.compute(shocked).iloc[:split].to_numpy(dtype=np.float64)
        np.testing.assert_allclose(
            out_base,
            out_shock,
            rtol=1e-9,
            atol=1e-12,
            equal_nan=True,
            err_msg=f"Look-ahead leak in {mod.__name__}",
        )


def test_wq101_module_helpers_full_branch_coverage():
    modules = _load_all_wq_modules()

    idx = pd.date_range("2025-01-01", periods=3, freq="1D")
    s_ref = pd.Series([1.0, 2.0, 3.0], index=idx, name="s")
    df_ref = pd.DataFrame({"A": [1.0, 2.0, 3.0], "B": [4.0, 5.0, 6.0]}, index=idx)
    arr_ref = np.array([1.0, 2.0, 3.0])

    cond_s = pd.Series([True, False, True], index=idx, name="c")
    cond_df = pd.DataFrame({"A": [True, False, True], "B": [False, True, False]}, index=idx)
    cond_list = [True, False, True]
    cond_arr = np.array([True, False, True])

    x_sec = pd.DataFrame(
        {"A": [1.0, 2.0], "B": [3.0, 4.0], "C": [np.nan, 6.0]},
        index=idx[:2],
    )
    sec_df = pd.DataFrame(
        {"A": ["TECH", "TECH"], "B": ["TECH", "TECH"], "C": ["FIN", "FIN"]},
        index=idx[:2],
    )
    x_empty = pd.DataFrame({"A": pd.Series(dtype=float), "B": pd.Series(dtype=float)})
    sec_empty = pd.DataFrame({"A": pd.Series(dtype=object), "B": pd.Series(dtype=object)})

    helper_hits: dict[str, int] = {
        "_rolling_sum": 0,
        "_rolling_prod": 0,
        "_delay": 0,
        "_make_one": 0,
        "_where_ternary": 0,
        "_ind_neutralize": 0,
    }

    for mod in modules:
        rolling_sum = getattr(mod, "_rolling_sum", None)
        if rolling_sum is not None:
            helper_hits["_rolling_sum"] += 1
            rs = rolling_sum(df_ref, 2)
            assert rs.iloc[1, 0] == pytest.approx(3.0)
            with pytest.raises(ValueError):
                rolling_sum(df_ref, 0)

        rolling_prod = getattr(mod, "_rolling_prod", None)
        if rolling_prod is not None:
            helper_hits["_rolling_prod"] += 1
            rp = rolling_prod(df_ref, 2)
            assert rp.iloc[1, 0] == pytest.approx(2.0)

        delay = getattr(mod, "_delay", None)
        if delay is not None:
            helper_hits["_delay"] += 1
            dl = delay(df_ref, 1)
            assert np.isnan(dl.iloc[0, 0]) and dl.iloc[1, 0] == pytest.approx(1.0)
            with pytest.raises(ValueError):
                delay(df_ref, 0)

        make_one = getattr(mod, "_make_one", None)
        if make_one is not None:
            helper_hits["_make_one"] += 1
            one_s = make_one(s_ref)
            assert isinstance(one_s, pd.Series) and (one_s == 1.0).all()
            one_df = make_one(df_ref)
            assert isinstance(one_df, pd.DataFrame) and (one_df == 1.0).all().all()
            one_arr = make_one(arr_ref)
            assert isinstance(one_arr, np.ndarray) and np.all(one_arr == 1.0)

        where_ternary = getattr(mod, "_where_ternary", None)
        if where_ternary is not None:
            helper_hits["_where_ternary"] += 1
            res_scalar = where_ternary(cond_s, 1.0, 2)
            assert isinstance(res_scalar, pd.Series)
            np.testing.assert_allclose(res_scalar.to_numpy(), [1.0, 2.0, 1.0])

            res_df = where_ternary(cond_df, df_ref, df_ref * 2.0)
            assert isinstance(res_df, pd.DataFrame)
            assert res_df.iloc[0, 0] == pytest.approx(1.0)
            assert res_df.iloc[0, 1] == pytest.approx(8.0)

            res_list = where_ternary(cond_list, [1.0, 2.0, 3.0], [4.0, 5.0, 6.0])
            assert isinstance(res_list, np.ndarray)
            np.testing.assert_allclose(res_list, [1.0, 5.0, 3.0])

            res_a_series = where_ternary(cond_arr, s_ref, [10.0, 20.0, 30.0])
            assert isinstance(res_a_series, pd.Series)
            np.testing.assert_allclose(res_a_series.to_numpy(), [1.0, 20.0, 3.0])

        ind_neutralize = getattr(mod, "_ind_neutralize", None)
        if ind_neutralize is not None:
            helper_hits["_ind_neutralize"] += 1
            assert ind_neutralize(s_ref, {}) is s_ref
            one_col = df_ref[["A"]]
            assert ind_neutralize(one_col, {}) is one_col

            no_sec = ind_neutralize(x_sec, {})
            assert no_sec.iloc[0, 0] == pytest.approx(-1.0)

            with_sec = ind_neutralize(x_sec, {"sector": sec_df})
            assert with_sec.iloc[0, 0] == pytest.approx(-1.0)
            assert with_sec.iloc[0, 1] == pytest.approx(1.0)
            assert np.isnan(with_sec.iloc[0, 2])
            assert with_sec.iloc[1, 2] == pytest.approx(0.0)

            empty_sec = ind_neutralize(x_empty, {"sector": sec_empty})
            assert empty_sec.empty

    assert helper_hits["_rolling_sum"] == 30
    assert helper_hits["_rolling_prod"] == 2
    assert helper_hits["_delay"] == 17
    assert helper_hits["_make_one"] == 8
    assert helper_hits["_where_ternary"] == 10
    assert helper_hits["_ind_neutralize"] == 18
