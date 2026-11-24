"""Comprehensive 100% statement and branch coverage tests for microstructure, order_flow, regime_detector, and cointegration."""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

import monika.core.native.rust_bridge as rust_bridge
import monika.domain.indicators.cointegration as coint
import monika.domain.indicators.order_flow as order_flow_mod
import monika.domain.risk.position_sizing as position_sizing_mod
from monika.domain.indicators.cointegration import (
    CointegrationResult,
    _linear_regression,
    adf_test_approx,
    analyze_pairs_cointegration,
    fit_ornstein_uhlenbeck,
)
from monika.domain.indicators.microstructure import (
    calculate_amihud_illiquidity_mt5,
    calculate_kyles_lambda_ols,
    calculate_roll_effective_spread,
    calculate_vpin_fractional,
    compute_amihud_illiquidity,
    compute_kyle_lambda,
    compute_roll_effective_spread,
    compute_vpin,
    get_microstructure_metrics,
)
from monika.domain.indicators.order_flow import (
    OrderFlowEngine,
    OrderFlowSnapshot,
    compute_symbol_microstructure,
)
from monika.domain.indicators.regime_detector import (
    RegimeState,
    SchmittRegimeDetector,
    get_schmitt_regime_detector,
)


# ==============================================================================
# Cointegration & Ornstein-Uhlenbeck
# ==============================================================================


def test_cointegration_helpers_adf_ou_and_pairs() -> None:
    assert _linear_regression(np.array([]), np.array([])) == (0.0, 0.0)
    assert _linear_regression(np.array([2.0]), np.array([5.0])) == (0.0, 5.0)
    assert _linear_regression(np.array([3.0, 3.0, 3.0]), np.array([1.0, 2.0, 3.0])) == (0.0, 2.0)

    # Short & constant series
    stat_s, p_s, _ = adf_test_approx(np.array([1.0, 2.0, 3.0]))
    assert stat_s == 0.0 and p_s == 1.0
    stat_c, p_c, _ = adf_test_approx(np.ones(25))
    assert stat_c == 0.0 and p_c == 1.0

    # Pure linear ramp with max_lags=1 makes [1, y_{t-1}, dy_{t-1}] rank-deficient -> LinAlgError
    ramp = np.arange(30, dtype=float)
    stat_r, p_r, _ = adf_test_approx(ramp, max_lags=1)
    assert stat_r == 0.0 and p_r == 1.0

    # Alternating exact {-1, +1} series of length 31 (even dy count) with max_lags=0 -> var_gamma == 0.0
    osc_even = np.array([1.0 if i % 2 == 0 else -1.0 for i in range(31)], dtype=float)
    stat_osc, p_osc, _ = adf_test_approx(osc_even, max_lags=0)
    assert stat_osc == 0.0 and p_osc == 1.0

    # Exact deterministic AR(1) series spanning all 4 p-value thresholds (0.01, 0.05, 0.10, >0.10)
    rng0 = np.random.default_rng(0)
    ar_by_phi: dict[float, np.ndarray] = {}
    for phi in (0.65, 0.72, 0.78, 0.85):
        y = np.zeros(80)
        for t in range(1, 80):
            y[t] = phi * y[t - 1] + rng0.normal(0.0, 1.0)
        ar_by_phi[phi] = y

    rng1 = np.random.default_rng(1)
    y_001 = np.zeros(80)
    for t in range(1, 80):
        y_001[t] = 0.65 * y_001[t - 1] + rng1.normal(0.0, 1.0)

    _, p_001, _ = adf_test_approx(y_001, max_lags=1)
    _, p_005, _ = adf_test_approx(ar_by_phi[0.78], max_lags=1)
    _, p_010, _ = adf_test_approx(ar_by_phi[0.65], max_lags=1)
    _, p_hi, _ = adf_test_approx(ar_by_phi[0.85], max_lags=1)
    assert p_001 == 0.01
    assert p_005 == 0.05
    assert p_010 == 0.10
    assert p_hi > 0.10

    # OU parameter estimation: short/empty, constant, b <= 0, b >= 1, and stationary 0 < b < 1
    assert fit_ornstein_uhlenbeck(np.array([])) == (0.0, 0.0, 999.0)
    assert fit_ornstein_uhlenbeck(np.ones(20)) == (0.0, 1.0, 999.0)
    osc = np.array([1.0 if i % 2 == 0 else -1.0 for i in range(30)], dtype=float)
    assert fit_ornstein_uhlenbeck(osc)[2] == 999.0
    explosive = np.array([1.05**i for i in range(30)], dtype=float)
    assert fit_ornstein_uhlenbeck(explosive)[2] == 999.0

    kappa, theta, hl = fit_ornstein_uhlenbeck(y_001)
    assert kappa > 0.0 and math.isfinite(theta) and hl < 999.0

    # Pairs cointegration: insufficient valid obs, constant series, valid cointegrated pair, alias
    short_res = analyze_pairs_cointegration(np.arange(10.0), np.arange(10.0))
    assert not short_res.is_cointegrated and short_res.half_life_bars == 999.0

    const_res = analyze_pairs_cointegration(np.ones(40), np.arange(40.0))
    assert not const_res.is_cointegrated and const_res.hedge_ratio_beta == 0.0

    x = np.cumsum(np.random.default_rng(42).normal(0.0, 1.0, 100)) + 50.0
    y = 2.0 * x + 5.0 + y_001[0] + np.concatenate([y_001, np.zeros(20)])
    pair_res = coint.test_cointegration_ou(y, x, max_lags=1)
    assert isinstance(pair_res, CointegrationResult)
    assert pair_res.hedge_ratio == pair_res.hedge_ratio_beta
    assert pair_res.ou_half_life_bars == pair_res.half_life_bars
    assert "hedge_ratio" in pair_res
    assert "not_a_field" not in pair_res
    assert pair_res["hedge_ratio"] == pair_res.hedge_ratio_beta
    with pytest.raises(KeyError):
        _ = pair_res["missing_field"]

    # Zero-variance spread (y == 2*x) -> spread_std <= 1e-12 -> latest_z = 0.0
    exact_pair = analyze_pairs_cointegration(2.0 * x + 1.0, x)
    assert exact_pair.spread_zscore_latest == 0.0


# ==============================================================================
# Microstructure (Rust + Fallback + Wrappers + Error Branches)
# ==============================================================================


@pytest.mark.parametrize("disable_rust", [False, True])
def test_microstructure_vpin_kyle_roll_amihud_and_wrappers(monkeypatch: pytest.MonkeyPatch, disable_rust: bool) -> None:
    if disable_rust:
        monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
    else:
        monkeypatch.delenv("MONIKA_DISABLE_RUST_ACCEL", raising=False)

    # Guard cases for compute_vpin
    assert math.isnan(compute_vpin(pd.DataFrame(), bucket_volume=10.0))
    bad_cols = pd.DataFrame({"open": [1.0, 2.0, 3.0], "volume": [5.0, 5.0, 5.0]})
    assert math.isnan(compute_vpin(bad_cols, bucket_volume=5.0))
    assert math.isnan(compute_vpin(pd.DataFrame({"price": [1.0, 2.0], "volume": [1.0, 1.0]}), bucket_volume=0.0))
    assert math.isnan(
        compute_vpin(pd.DataFrame({"price": [1.0, 2.0], "volume": [1.0, 1.0]}), bucket_volume=1.0, n_buckets=0)
    )
    assert math.isnan(compute_vpin(pd.DataFrame({"price": [1.0, 2.0], "volume": [-1.0, 2.0]}), bucket_volume=1.0))
    assert math.isnan(compute_vpin(pd.DataFrame({"price": [1.0, 2.0], "volume": [0.0, 0.0]}), bucket_volume=1.0))
    assert math.isnan(
        compute_vpin(
            pd.DataFrame({"price": [100.0, 101.0], "volume": [1e-15, 1e-15]}),
            bucket_volume=1e-15,
            n_buckets=2,
        )
    )

    # Test with 'close' column, zero-vol row mixed in, multi-bucket large trade, and remainder
    closes = [100.0 + (0.2 if i % 2 == 0 else -0.1) * (i + 1) for i in range(25)]
    vols = [0.0, 50.0] + [10.0] * 22 + [3.0]
    trades_close = pd.DataFrame({"close": closes, "volume": vols})
    vpin_val = compute_vpin(trades_close, bucket_volume=10.0, n_buckets=10)
    assert 0.0 <= vpin_val <= 1.0

    # Exact bucket fill (tot_v == bucket_volume, v_left == 0 after while loop -> skips `if v_left > 0.0:`)
    exact_df = pd.DataFrame({"price": [100.0 + (i % 2) * 0.5 for i in range(20)], "volume": [10.0] * 20})
    assert 0.0 <= compute_vpin(exact_df, bucket_volume=10.0, n_buckets=10) <= 1.0

    # Insufficient completed buckets in fallback too
    tiny_df = pd.DataFrame({"price": [100.0, 101.0, 102.0], "volume": [1.0, 1.0, 1.0]})
    assert math.isnan(compute_vpin(tiny_df, bucket_volume=10.0, n_buckets=10))

    # Roll effective spread edges
    assert compute_roll_effective_spread(pd.Series(dtype=float)).empty
    assert compute_roll_effective_spread(pd.Series([1.0, 2.0, 3.0]), window=20).isna().all()
    roll_res = calculate_roll_effective_spread(pd.Series(np.linspace(100.0, 110.0, 30)), window=10)
    assert math.isfinite(roll_res["effective_spread"])
    assert math.isnan(calculate_roll_effective_spread(pd.Series(dtype=float))["effective_spread"])

    # Amihud edges & wrapper
    assert compute_amihud_illiquidity(pd.Series([0.01]), pd.Series([100.0])).empty
    ohlcv_30 = pd.DataFrame(
        {
            "close": np.linspace(100.0, 115.0, 30),
            "volume": np.linspace(100.0, 400.0, 30),
        }
    )
    assert math.isfinite(
        calculate_amihud_illiquidity_mt5(ohlcv_30, contract_size=100.0, window=10)["amihud_illiquidity"]
    )
    assert math.isnan(calculate_amihud_illiquidity_mt5(ohlcv_30.iloc[:1], window=10)["amihud_illiquidity"])

    # Kyle's Lambda edges, constant signed_vol (denom == 0), NaN window, and wrapper
    assert compute_kyle_lambda(pd.Series([1.0, 2.0]), pd.Series([1.0, 2.0]), window=10).empty
    assert compute_kyle_lambda(pd.Series([1.0, 2.0, 3.0]), pd.Series([1.0, 2.0, 3.0]), window=2).empty

    p_chg = pd.Series([0.1 * i for i in range(25)])
    sv_const = pd.Series([5.0] * 25)
    k_const = compute_kyle_lambda(p_chg, sv_const, window=5)
    assert k_const.iloc[-1] == 0.0

    sv_nan = pd.Series([float(i) for i in range(25)])
    sv_nan.iloc[10] = np.nan
    k_nan = compute_kyle_lambda(p_chg, sv_nan, window=5)
    assert math.isnan(float(k_nan.iloc[10]))

    assert math.isfinite(calculate_kyles_lambda_ols(ohlcv_30, window=10)["kyles_lambda"])
    assert math.isnan(calculate_kyles_lambda_ols(ohlcv_30.iloc[:5], window=10)["kyles_lambda"])
    assert math.isfinite(calculate_vpin_fractional(exact_df, bucket_volume=10.0, num_buckets=10)["vpin"])


def test_get_microstructure_metrics_fallbacks_and_routing(monkeypatch: pytest.MonkeyPatch) -> None:
    ohlcv = pd.DataFrame(
        {
            "close": np.linspace(100.0, 110.0, 25),
            "volume": np.linspace(100.0, 200.0, 25),
        }
    )
    zero_trades = pd.DataFrame({"price": [100.0] * 15, "volume": [0.0] * 15})
    m_btc = get_microstructure_metrics("BTCUSD", trades_df=zero_trades, ohlcv_df=ohlcv.iloc[:10])
    assert math.isnan(m_btc["vpin"])
    assert "roll_spread" not in m_btc

    # Unknown commodity symbol where get_instrument_spec returns None -> MT5_CONTRACT_SIZES fallback
    m_copper = get_microstructure_metrics("COPPER", ohlcv_df=ohlcv)
    assert "amihud_illiquidity" in m_copper and math.isfinite(m_copper["amihud_illiquidity"])

    # Force KeyError in get_instrument_spec (public symbol) to test exception fallback lines 312-314
    def _raise_key_error(_sym: str) -> None:
        raise KeyError("simulated spec miss")

    monkeypatch.setattr(position_sizing_mod, "get_instrument_spec", _raise_key_error)
    m_oil = get_microstructure_metrics("XTIUSD", ohlcv_df=ohlcv)
    assert "amihud_illiquidity" in m_oil and math.isfinite(m_oil["amihud_illiquidity"])


# ==============================================================================
# Regime Detector (Rust + Fallback + Singleton + Stale/NaN/Inf)
# ==============================================================================


@pytest.mark.parametrize("disable_rust", [False, True])
def test_regime_detector_rust_fallback_and_singleton(monkeypatch: pytest.MonkeyPatch, disable_rust: bool) -> None:
    if disable_rust:
        monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
    else:
        monkeypatch.delenv("MONIKA_DISABLE_RUST_ACCEL", raising=False)

    SchmittRegimeDetector.reset()
    inst1 = get_schmitt_regime_detector()
    inst2 = SchmittRegimeDetector.get_instance()
    assert inst1 is inst2
    assert inst1.last_updated_at is None
    SchmittRegimeDetector.reset()

    det = SchmittRegimeDetector(enter_fused=0.65, exit_fused=0.45, correlation_window=20, pair_threshold=0.70)

    # Non-DataFrame, 1-column, leading NaNs with enough clean rows, too few clean rows, inf rows, zero-std col
    bad_input: object = None
    assert math.isnan(det.compute_edge_density(bad_input))
    assert math.isnan(det.compute_edge_density(pd.DataFrame({"a": [0.1] * 25})))

    rng = np.random.default_rng(123)
    base = rng.normal(0.0, 1.0, 25)
    df_lead_nan = pd.DataFrame({"a": base, "b": base + rng.normal(0.0, 0.05, 25)})
    df_lead_nan.iloc[0, :] = np.nan
    dens_ok = det.compute_edge_density(df_lead_nan)
    assert dens_ok == pytest.approx(1.0)

    df_too_few_clean = df_lead_nan.copy()
    df_too_few_clean.iloc[:18, :] = np.nan
    assert math.isnan(det.compute_edge_density(df_too_few_clean))

    df_inf = df_lead_nan.iloc[1:].copy()
    df_inf.iloc[-3, 0] = np.inf
    assert math.isnan(det.compute_edge_density(df_inf))

    df_zero_std = pd.DataFrame({"a": np.ones(25), "b": rng.normal(0.0, 1.0, 25)})
    assert math.isnan(det.compute_edge_density(df_zero_std))

    # Overflowing finite values (1e200) in Python fallback yield non-finite pair_corrs -> NaN
    if disable_rust:
        df_overflow = pd.DataFrame(
            {
                "a": [1e200 if i % 2 == 0 else -1e200 for i in range(25)],
                "b": [1e200 if i % 2 == 0 else -1e200 for i in range(25)],
            }
        )
        with np.errstate(over="ignore", invalid="ignore"):
            assert math.isnan(det.compute_edge_density(df_overflow))

    # Update with as_of=None leaves last_updated_at unchanged
    ts0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert det.update(df_lead_nan.iloc[1:], as_of=None) == RegimeState.FUSED
    assert det.last_updated_at is None
    assert det.update(df_lead_nan.iloc[1:], as_of=ts0) == RegimeState.FUSED
    assert det.last_updated_at == ts0
    assert det.is_stale(now=ts0 + timedelta(hours=10)) is True

    # Trigger except (ImportError, OSError, RuntimeError, ValueError) on public rust_bridge call
    if not disable_rust:

        def _raise_runtime(*_args: object, **_kwargs: object) -> float:
            raise RuntimeError("simulated rust error")

        monkeypatch.setattr(rust_bridge, "correlation_edge_density_f64", _raise_runtime)
        assert det.compute_edge_density(df_lead_nan.iloc[1:]) == pytest.approx(1.0)


# ==============================================================================
# Order Flow Engine (DOM L2, Tick Rule CVD Rust + Fallback, Divergences, VPIN)
# ==============================================================================


@pytest.mark.parametrize("disable_rust", [False, True])
def test_order_flow_dom_cvd_rust_and_fallback(monkeypatch: pytest.MonkeyPatch, disable_rust: bool) -> None:
    if disable_rust:
        monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
    else:
        monkeypatch.delenv("MONIKA_DISABLE_RUST_ACCEL", raising=False)

    ts = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)

    # OrderFlowSnapshot.to_dict timestamp & vpin combinations
    d1 = OrderFlowSnapshot("EURUSD", "REAL_DOM_L2", 0.25, 10.0, "NONE", vpin=0.45678, timestamp=ts).to_dict()
    assert d1["vpin"] == 0.4568 and isinstance(d1["timestamp"], str)
    raw_ts_obj: object = "2026-01-01"
    d2 = OrderFlowSnapshot("EURUSD", "REAL_DOM_L2", 0.0, 0.0, "NONE", vpin=float("nan"), timestamp=raw_ts_obj).to_dict()
    assert d2["vpin"] is None and d2["timestamp"] == "2026-01-01"
    d3 = OrderFlowSnapshot("EURUSD", "REAL_DOM_L2", 0.0, 0.0, "NONE", vpin=None, timestamp=None).to_dict()
    assert d3["timestamp"] is None and d3["vpin"] is None

    # DOM L2: empty, dicts, objects with volume_dbl, zero volume, crossed spread
    snap_empty = OrderFlowEngine.compute_dom_l2_snapshot("EURUSD", [], as_of=ts)
    assert snap_empty.order_book_imbalance == 0.0

    books_dict = [
        {"type": 2, "price": 1.1000, "volume": 100.0},
        {"type": 1, "price": 1.1005, "volume": 50.0},
    ]
    snap_dict = OrderFlowEngine.compute_dom_l2_snapshot("EURUSD", books_dict, as_of=ts)
    assert snap_dict.order_book_imbalance > 0.0 and snap_dict.top_of_book_depth["spread"] == pytest.approx(0.0005)

    books_obj_zero = [
        SimpleNamespace(type=2, price=1.1010, volume_dbl=0.0),
        SimpleNamespace(type=1, price=1.1000, volume_dbl=0.0),
    ]
    snap_zero_dom = OrderFlowEngine.compute_dom_l2_snapshot("EURUSD", books_obj_zero)
    assert snap_zero_dom.order_book_imbalance == 0.0 and snap_zero_dom.top_of_book_depth["spread"] == 0.0

    # Tick-rule CVD fail-closed paths: None, missing volume, parse error, time/timestamp col, bad timestamp attr
    assert OrderFlowEngine.compute_tick_rule_cvd("EURUSD", df=None).cvd_session_delta == 0.0
    assert (
        OrderFlowEngine.compute_tick_rule_cvd("EURUSD", df=pd.DataFrame({"close": [1.0, 2.0]})).cvd_session_delta == 0.0
    )

    bad_close_df = pd.DataFrame({"close": ["bad", "vals"], "volume": [10.0, 20.0]})
    assert OrderFlowEngine.compute_tick_rule_cvd("EURUSD", df=bad_close_df).cvd_session_delta == 0.0

    df_time_col = pd.DataFrame({"time": [ts, ts + timedelta(hours=1)], "close": [100.0, 100.0], "volume": [10.0, 20.0]})
    snap_time = OrderFlowEngine.compute_tick_rule_cvd("EURUSD", df=df_time_col)
    assert snap_time.timestamp == ts + timedelta(hours=1) and snap_time.cvd_session_delta == 30.0

    df_ts_col = pd.DataFrame(
        {"timestamp": [ts, ts + timedelta(hours=1)], "close": [100.0, 101.0], "volume": [10.0, 20.0]}
    )
    snap_ts = OrderFlowEngine.compute_tick_rule_cvd("EURUSD", df=df_ts_col)
    assert snap_ts.timestamp == ts + timedelta(hours=1)

    # Object whose to_pydatetime() raises -> hits except Exception: eff_ts = None (lines 144-145)
    class _BrokenTs:
        def to_pydatetime(self) -> datetime:
            raise ValueError("broken ts")

    df_broken_ts = pd.DataFrame(
        {
            "timestamp": [_BrokenTs(), _BrokenTs(), _BrokenTs()],
            "close": [100.0, 101.0, 102.0],
            "volume": [10.0, 20.0, 30.0],
        }
    )
    assert OrderFlowEngine.compute_tick_rule_cvd("EURUSD", df=df_broken_ts).timestamp is None

    # Rising price + rising CVD (>=4 bars) -> cvd_divergence == "NONE"
    rising_df = pd.DataFrame({"close": [100.0, 101.0, 102.0, 103.0, 104.0], "volume": [10.0, 10.0, 10.0, 10.0, 10.0]})
    assert OrderFlowEngine.compute_tick_rule_cvd("EURUSD", df=rising_df).cvd_divergence == "NONE"

    # Divergences: BEARISH_ABSORPTION (price up, CVD down) & BULLISH_ABSORPTION (price down, CVD up)
    idx_10 = pd.date_range("2026-01-01", periods=10, freq="1h", tz="UTC")
    bear_abs_df = pd.DataFrame(
        {
            "close": [100.0, 99.0, 98.0, 97.0, 98.0, 99.0, 100.0, 101.0, 102.0, 103.0],
            "volume": [10.0, 1000.0, 1000.0, 1000.0, 10.0, 10.0, 10.0, 10.0, 10.0, 10.0],
        },
        index=idx_10,
    )
    snap_ba = OrderFlowEngine.compute_tick_rule_cvd("EURUSD", df=bear_abs_df)
    assert snap_ba.cvd_divergence == "BEARISH_ABSORPTION"

    bull_abs_df = pd.DataFrame(
        {
            "close": [100.0, 101.0, 102.0, 103.0, 102.0, 101.0, 100.0, 99.0, 98.0, 97.0],
            "volume": [10.0, 1000.0, 1000.0, 1000.0, 10.0, 10.0, 10.0, 10.0, 10.0, 10.0],
        },
        index=idx_10,
    )
    snap_bua = OrderFlowEngine.compute_tick_rule_cvd("EURUSD", df=bull_abs_df)
    assert snap_bua.cvd_divergence == "BULLISH_ABSORPTION"

    # BTCUSD >= 20 bars triggers VPIN computation (finite, NaN, and ValueError fallback)
    idx_25 = pd.date_range("2026-01-01", periods=25, freq="1h", tz="UTC")
    btc_df = pd.DataFrame(
        {
            "close": [50000.0 + (i % 3) * 10.0 for i in range(25)],
            "volume": [5.0 + i for i in range(25)],
        },
        index=idx_25,
    )
    snap_btc = OrderFlowEngine.compute_tick_rule_cvd("BTCUSD", df=btc_df)
    assert snap_btc.vpin is not None and 0.0 <= snap_btc.vpin <= 1.0

    # NaN in close with positive volumes makes compute_vpin return NaN -> vpin stays None
    btc_nan_close = btc_df.copy()
    btc_nan_close.iloc[5, 0] = np.nan
    snap_btc_nan = OrderFlowEngine.compute_tick_rule_cvd("BTCUSD", df=btc_nan_close)
    assert snap_btc_nan.vpin is None

    # Public compute_vpin raising ValueError -> hits lines 198-199 cleanly
    def _raise_val_err(*_args: object, **_kwargs: object) -> float:
        raise ValueError("simulated vpin error")

    monkeypatch.setattr(order_flow_mod, "compute_vpin", _raise_val_err)
    snap_btc_err = OrderFlowEngine.compute_tick_rule_cvd("BTCUSD", df=btc_df)
    assert snap_btc_err.vpin is None

    # Delegation helper compute_symbol_microstructure
    sym_res = compute_symbol_microstructure("EURUSD", ohlcv_df=btc_df)
    assert "kyle_lambda" in sym_res and "roll_spread" in sym_res
