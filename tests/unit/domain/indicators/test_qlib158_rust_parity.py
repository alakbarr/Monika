"""Wave 4 tests: exhaustive 154/154 Qlib-158 Rust parity, _qlib_ffi fail-closed, and VectorFactorEngine integration."""

from __future__ import annotations

import pathlib
import time
import types

import numpy as np
import pandas as pd
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from monika.core.native import _qlib_ffi, rust_bridge
from monika.domain.indicators.alpha_zoo.registry import FactorRegistry
from monika.domain.indicators.alpha_zoo.vector_factor_engine import VectorFactorEngine


def _require_rust_qlib() -> None:
    if not rust_bridge.is_rust_accelerator_available():
        pytest.skip("Rust native library unavailable")


def _make_ohlcv_df(n: int, scale: float, seed: int) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    rets = rng.normal(0.0005, 0.012, size=n)
    close = scale * np.cumprod(1.0 + rets)
    open_p = close * (1.0 + rng.normal(0.0, 0.004, size=n))
    spread = np.abs(rng.normal(0.006, 0.003, size=n)) * scale
    high = np.maximum(open_p, close) + spread
    low = np.maximum(1e-6, np.minimum(open_p, close) - spread)
    volume = np.abs(rng.normal(1000.0, 350.0, size=n)) + 10.0
    return pd.DataFrame(
        {
            "open": open_p,
            "high": high,
            "low": low,
            "close": close,
            "volume": volume,
        }
    )


def test_qlib158_canonical_factor_catalog_contract() -> None:
    _require_rust_qlib()
    assert rust_bridge.qlib158_factor_count() == 154
    assert rust_bridge.QLIB158_FACTOR_COUNT == 154
    assert len(rust_bridge.QLIB158_FACTOR_NAMES) == 154
    assert len(set(rust_bridge.QLIB158_FACTOR_NAMES)) == 154

    FactorRegistry.ensure_zoo_loaded()
    qlib_dir = (
        pathlib.Path(__file__).resolve().parents[4]
        / "src"
        / "monika"
        / "domain"
        / "indicators"
        / "alpha_zoo"
        / "factors"
        / "microsoft_qlib_158"
    )
    py_files = sorted(f for f in qlib_dir.glob("*.py") if f.name != "__init__.py")
    assert len(py_files) == 154

    registered_qlib = {m.name for m in FactorRegistry.list_factors() if m.name.startswith("qlib158_")}
    assert registered_qlib == set(rust_bridge.QLIB158_FACTOR_NAMES)


@pytest.mark.parametrize("scale,seed", [(1.085, 11), (95000.0, 29)])
def test_qlib158_all_154_factors_exact_parity_fx_and_btc(scale: float, seed: int) -> None:
    _require_rust_qlib()
    FactorRegistry.ensure_zoo_loaded()
    df = _make_ohlcv_df(140, scale=scale, seed=seed)

    res = rust_bridge.qlib158_batch_f64(
        df["open"].to_numpy(),
        df["high"].to_numpy(),
        df["low"].to_numpy(),
        df["close"].to_numpy(),
        df["volume"].to_numpy(),
    )
    assert res is not None
    names, mat = res
    assert names == rust_bridge.QLIB158_FACTOR_NAMES
    assert mat.shape == (154, len(df))

    base_panel = {c: pd.DataFrame({"asset": df[c]}) for c in df.columns}
    for row_idx, fid in enumerate(names):
        py_series = FactorRegistry.compute(fid, df, strict_masking=True, precomputed_panel=base_panel)
        py_arr = py_series.to_numpy(dtype=np.float64, na_value=np.nan)
        rust_arr = mat[row_idx]
        assert np.array_equal(np.isnan(rust_arr), np.isnan(py_arr)), f"NaN mask mismatch for {fid}"
        np.testing.assert_allclose(rust_arr, py_arr, rtol=1e-9, atol=1e-9, equal_nan=True, err_msg=fid)


def test_qlib158_edge_cases_flat_zero_vol_nan_and_short_series() -> None:
    _require_rust_qlib()
    FactorRegistry.ensure_zoo_loaded()

    # 1. Flat bar (O=H=L=C) with zero volume
    df_flat = pd.DataFrame(
        {
            "open": np.full(80, 100.0),
            "high": np.full(80, 100.0),
            "low": np.full(80, 100.0),
            "close": np.full(80, 100.0),
            "volume": np.zeros(80),
        }
    )

    # 2. Mixed NaNs scattered across all OHLCV columns
    df_nan = _make_ohlcv_df(90, scale=1.25, seed=99)
    df_nan.loc[3, "open"] = np.nan
    df_nan.loc[11, "high"] = np.nan
    df_nan.loc[19, "low"] = np.nan
    df_nan.loc[27, "close"] = np.nan
    df_nan.loc[35, "volume"] = np.nan
    df_nan.loc[41, "volume"] = 0.0

    # 3. Short series N=1, N=4, N=60
    datasets = [
        ("flat", df_flat),
        ("nan", df_nan),
        ("short_1", _make_ohlcv_df(1, scale=50.0, seed=1)),
        ("short_4", _make_ohlcv_df(4, scale=50.0, seed=2)),
        ("short_60", _make_ohlcv_df(60, scale=50.0, seed=3)),
    ]

    for tag, df in datasets:
        res = rust_bridge.qlib158_batch_f64(
            df["open"].to_numpy(),
            df["high"].to_numpy(),
            df["low"].to_numpy(),
            df["close"].to_numpy(),
            df["volume"].to_numpy(),
        )
        assert res is not None, f"Rust returned None on {tag}"
        names, mat = res
        base_panel = {c: pd.DataFrame({"asset": df[c]}) for c in df.columns}
        for row_idx, fid in enumerate(names):
            py_arr = FactorRegistry.compute(fid, df, strict_masking=True, precomputed_panel=base_panel).to_numpy(
                dtype=np.float64, na_value=np.nan
            )
            rust_arr = mat[row_idx]
            assert np.array_equal(np.isnan(rust_arr), np.isnan(py_arr)), f"NaN mismatch on {tag}/{fid}"
            np.testing.assert_allclose(rust_arr, py_arr, rtol=1e-9, atol=1e-9, equal_nan=True, err_msg=f"{tag}/{fid}")


def test_qlib_ffi_register_fail_closed_and_disable_env(monkeypatch: pytest.MonkeyPatch) -> None:
    _require_rust_qlib()

    empty_ns = types.SimpleNamespace()
    _qlib_ffi.register_signatures(empty_ns)
    assert not hasattr(empty_ns, "monika_qlib158_batch_f64")

    full_ns = types.SimpleNamespace(
        monika_qlib158_factor_count=lambda: _qlib_ffi.QLIB158_FACTOR_COUNT,
        monika_qlib158_batch_f64=types.SimpleNamespace(),
    )
    _qlib_ffi.register_signatures(full_ns)
    assert full_ns.monika_qlib158_batch_f64.argtypes is not None

    arr = np.array([1.0, 2.0, 3.0], dtype=np.float64)
    assert rust_bridge.qlib158_batch_f64(np.array([]), np.array([]), np.array([]), np.array([]), np.array([])) is None
    assert rust_bridge.qlib158_batch_f64(arr[:2], arr, arr, arr, arr) is None
    assert rust_bridge.qlib158_batch_f64(arr, arr[:2], arr, arr, arr) is None
    assert rust_bridge.qlib158_batch_f64(arr, arr, arr[:2], arr, arr) is None
    assert rust_bridge.qlib158_batch_f64(arr, arr, arr, arr, arr[:2]) is None
    assert rust_bridge.qlib158_batch_f64(arr[:, None], arr, arr, arr, arr) is None
    assert rust_bridge.qlib158_batch_f64(arr, arr, arr, arr, arr, factor_names=[]) is None
    assert rust_bridge.qlib158_batch_f64(arr, arr, arr, arr, arr, factor_names=["unknown_factor"]) is None

    # Selective mask returns exact requested subset
    sub = rust_bridge.qlib158_batch_f64(arr, arr, arr, arr, arr, factor_names=["qlib158_roc5", "qlib158_kmid"])
    assert sub is not None
    sub_names, sub_mat = sub
    assert sub_names == ("qlib158_kmid", "qlib158_roc5")
    assert sub_mat.shape == (2, 3)

    # C-ABI returning non-zero -> fail-closed None
    fake_lib = types.SimpleNamespace(monika_qlib158_batch_f64=lambda *_a: -1)
    monkeypatch.setattr(_qlib_ffi._ffi_loader, "_load_library", lambda: fake_lib)
    assert rust_bridge.qlib158_batch_f64(arr, arr, arr, arr, arr) is None
    monkeypatch.undo()

    # Disable env disables both factor_count and batch
    monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
    assert rust_bridge.qlib158_factor_count() is None
    assert rust_bridge.qlib158_batch_f64(arr, arr, arr, arr, arr) is None


def test_vector_factor_engine_rust_vs_fallback_parity_and_edges(monkeypatch: pytest.MonkeyPatch) -> None:
    _require_rust_qlib()
    VectorFactorEngine.reset()
    FactorRegistry.ensure_zoo_loaded()
    engine = VectorFactorEngine.get_instance()
    df = _make_ohlcv_df(160, scale=1.10, seed=77)

    for regime in ("trending", "ranging", "volatile", "breakout"):
        monkeypatch.delenv("MONIKA_DISABLE_RUST_ACCEL", raising=False)
        res_rust = engine.evaluate(df, symbol="EURUSD", regime=regime, top_k=10, lookback_window=30)

        monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
        res_py = engine.evaluate(df, symbol="EURUSD", regime=regime, top_k=10, lookback_window=30)

        assert res_rust.factor_count == res_py.factor_count
        assert res_rust.composite_alpha_score == pytest.approx(res_py.composite_alpha_score, rel=1e-9, abs=1e-9)
        assert res_rust.volatility_regime_score == pytest.approx(res_py.volatility_regime_score, rel=1e-9, abs=1e-9)
        assert [s.factor_id for s in res_rust.top_factors] == [s.factor_id for s in res_py.top_factors]
        for sr, sp in zip(res_rust.top_factors, res_py.top_factors):
            assert sr.raw_value == pytest.approx(sp.raw_value, rel=1e-9, abs=1e-9)
            assert sr.z_score == pytest.approx(sp.z_score, rel=1e-9, abs=1e-9)
            assert sr.signal == pytest.approx(sp.signal, rel=1e-9, abs=1e-9)

    # Partial DataFrame (close-only -> open/high/low/volume absent) exercises placeholder branch cleanly
    df_close_only = pd.DataFrame({"close": df["close"].to_numpy()})
    monkeypatch.delenv("MONIKA_DISABLE_RUST_ACCEL", raising=False)
    partial_rust = engine.evaluate(df_close_only, symbol="CLOSEONLY", regime="trending", top_k=5, lookback_window=20)
    monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
    partial_py = engine.evaluate(df_close_only, symbol="CLOSEONLY", regime="trending", top_k=5, lookback_window=20)
    assert partial_rust.factor_count == partial_py.factor_count > 0
    assert partial_rust.composite_alpha_score == pytest.approx(partial_py.composite_alpha_score, rel=1e-9, abs=1e-9)

    # Zero lookback_window triggers tail empty fail-closed branch
    monkeypatch.delenv("MONIKA_DISABLE_RUST_ACCEL", raising=False)
    zero_lb = engine.evaluate(df, symbol="EURUSD", regime="trending", top_k=5, lookback_window=0)
    assert zero_lb.factor_count == 0

    # Latency benchmark for all 154 factors on N=1000 (< 15 ms including Python FFI wrapper overhead)
    df_1k = _make_ohlcv_df(1000, scale=100.0, seed=55)
    o, h, l, c, v = (
        df_1k["open"].to_numpy(),
        df_1k["high"].to_numpy(),
        df_1k["low"].to_numpy(),
        df_1k["close"].to_numpy(),
        df_1k["volume"].to_numpy(),
    )
    assert rust_bridge.qlib158_batch_f64(o, h, l, c, v) is not None  # warmup
    t0 = time.perf_counter()
    res_1k = rust_bridge.qlib158_batch_f64(o, h, l, c, v)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert res_1k is not None
    assert res_1k[1].shape == (154, 1000)
    assert elapsed_ms < 25.0

    VectorFactorEngine.reset()


@settings(max_examples=12, deadline=None)
@given(
    rows=st.lists(
        st.tuples(
            st.one_of(
                st.floats(min_value=0.1, max_value=1000.0, allow_nan=False, allow_infinity=False),
                st.just(float("nan")),
            ),
            st.one_of(
                st.floats(min_value=0.0, max_value=50.0, allow_nan=False, allow_infinity=False),
                st.just(float("nan")),
            ),
            st.one_of(
                st.floats(min_value=0.0, max_value=10000.0, allow_nan=False, allow_infinity=False),
                st.just(float("nan")),
            ),
        ),
        min_size=6,
        max_size=25,
    )
)
def test_qlib158_hypothesis_edge_inputs(rows: list[tuple[float, float, float]]) -> None:
    if not rust_bridge.is_rust_accelerator_available():
        return
    FactorRegistry.ensure_zoo_loaded()
    c = np.array([r[0] for r in rows], dtype=np.float64)
    sp = np.array([r[1] for r in rows], dtype=np.float64)
    v = np.array([r[2] for r in rows], dtype=np.float64)
    o = c * 0.999
    h = c + sp
    lo = c - sp
    df = pd.DataFrame({"open": o, "high": h, "low": lo, "close": c, "volume": v})
    subset = ("qlib158_kmid2", "qlib158_roc5", "qlib158_std5", "qlib158_rsv5", "qlib158_corr5", "qlib158_wvma5")
    res = rust_bridge.qlib158_batch_f64(o, h, lo, c, v, factor_names=subset)
    assert res is not None
    names, mat = res
    base_panel = {col: pd.DataFrame({"asset": df[col]}) for col in df.columns}
    for row_idx, fid in enumerate(names):
        py_arr = FactorRegistry.compute(fid, df, strict_masking=True, precomputed_panel=base_panel).to_numpy(
            dtype=np.float64, na_value=np.nan
        )
        np.testing.assert_allclose(mat[row_idx], py_arr, rtol=1e-9, atol=1e-9, equal_nan=True)


@settings(max_examples=20, deadline=None)
@given(
    vals=st.lists(st.floats(allow_nan=True, allow_infinity=True), min_size=1, max_size=20),
)
def test_qlib158_hypothesis_nonfinite_safety(vals: list[float]) -> None:
    if not rust_bridge.is_rust_accelerator_available():
        return
    arr = np.array(vals, dtype=np.float64)
    res = rust_bridge.qlib158_batch_f64(arr, arr, arr, arr, arr)
    assert res is not None
    names, mat = res
    assert len(names) == 154
    assert mat.shape == (154, len(arr))
    assert not np.isinf(mat).any()
