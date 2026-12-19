"""Unit & property-based tests for pure TimesFM 3.0 domain math, multi-horizon RiskGate, and sizing."""

from __future__ import annotations

import math
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from hypothesis import given, strategies as st
import numpy as np
import pandas as pd
import pytest

from monika.domain.risk._sizing_core import apply_timesfm_sizing_multiplier
from monika.domain.risk.evaluators.intelligence_checks import RiskIntelligenceChecks
from monika.domain.risk.position_sizing import PositionSizer
from monika.domain.risk.timesfm_math import (
    compute_3frame_composite_score,
    compute_cross_asset_vol_shock_multiplier,
    compute_ols_beta_causal,
    compute_robust_wilder_atr,
    compute_safe_partial_lots,
    compute_trade_tail_metrics,
    compute_yang_zhang_log_vol,
    evaluate_causal_wf_decision,
    validate_residual_diagnostics,
)


def test_yang_zhang_and_robust_atr_all_branches() -> None:
    assert compute_yang_zhang_log_vol([], [], [], []).size == 0
    yz = compute_yang_zhang_log_vol([100, 101, 102], [103, 104, 105], [99, 100, 101], [101, 102, 103])
    assert yz.shape == (3,) and np.all(np.isfinite(yz))

    assert compute_robust_wilder_atr(None, fallback_atr=2.5) == 2.5
    assert compute_robust_wilder_atr(None, fallback_atr=float("nan")) == 0.0
    assert compute_robust_wilder_atr(None, fallback_atr=True) == 0.0
    assert compute_robust_wilder_atr(pd.DataFrame({"close": [1.0, 2.0, 3.0, 4.0]}), fallback_atr=1.2) == 1.2
    bad_df = pd.DataFrame({"high": [1.0, 1.0, 1.0], "low": [2.0, 2.0, 2.0], "close": [1.5, 1.5, 1.5]})
    assert compute_robust_wilder_atr(bad_df, fallback_atr=0.5) == 0.5
    # Normal OHLC with a single huge outlier bar gets winsorized cleanly
    n = 30
    close = np.full(n, 40.0)
    high = np.full(n, 40.25)
    low = np.full(n, 39.75)
    high[10] = 60.0
    df = pd.DataFrame({"high": high, "low": low, "close": close})
    atr = compute_robust_wilder_atr(df, fallback_atr=0.05)
    assert 0.20 < atr < 2.0
    # Flat bars trigger floor cleanly
    flat_df = pd.DataFrame({"high": [100.0] * 10, "low": [100.0] * 10, "close": [100.0] * 10})
    assert compute_robust_wilder_atr(flat_df) >= 0.02


def test_beta_tail_metrics_3frame_wf_volshock_partial_and_residuals() -> None:
    assert compute_ols_beta_causal([1.0, 2.0], [1.0, 2.0]) == 1.0
    assert compute_ols_beta_causal(np.full(20, 1.0), np.full(20, 1.0)) == 1.0
    s_nan = np.array([1.0, np.nan, 2.0, np.nan, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0])
    assert compute_ols_beta_causal(s_nan, np.full(12, 1.0)) == 1.0
    rng_b = np.random.default_rng(42)
    rb_series = np.cumsum(rng_b.normal(0.0, 0.01, size=70))
    rs_series = 1.5 * rb_series + np.cumsum(rng_b.normal(0.0, 0.001, size=70))
    beta = compute_ols_beta_causal(rs_series, rb_series, window=60)
    assert 1.4 <= beta <= 1.6
    # Non-finite covariance edge
    assert compute_ols_beta_causal(rs_series, rs_series) == pytest.approx(1.0)
    with patch("monika.domain.risk.timesfm_math.math.isfinite", side_effect=[True, False]):
        assert compute_ols_beta_causal(rs_series, rb_series, window=60) == 1.0

    # Tail metrics fallback & normal
    empty_m = compute_trade_tail_metrics({}, 100.0, 95.0, 2.0)
    assert empty_m["down_tail_to_sl"] == 1.0
    q = {"q10": [94.0, 93.0], "q50": [99.0, 101.0], "q90": [104.0, 106.0]}
    tm = compute_trade_tail_metrics(q, 100.0, 95.0, 2.0, horizon_step=1)
    assert tm["down_tail_to_sl"] == pytest.approx(1.4, abs=1e-3)
    assert tm["d1_drift_atr"] == pytest.approx(-0.5, abs=1e-3)
    comp = compute_3frame_composite_score(tm, tm, tm)
    assert "clean_sota_score" in comp

    # WF decision: non-finite, defensive extreme/smooth, crash guard, expanding accept/reject, warmup accept/reject
    assert (
        evaluate_causal_wf_decision(
            strategy_id="connors_rsi2_equity", frame_metrics={"dt_ens3": float("nan")}, prior_scores=[]
        )[0]
        is False
    )
    assert (
        evaluate_causal_wf_decision(strategy_id="index_ibs_pullback", frame_metrics={"vr_ens2": 2.1}, prior_scores=[])[
            1
        ]
        == 0.70
    )
    assert (
        evaluate_causal_wf_decision(strategy_id="index_ibs_pullback", frame_metrics={"vr_ens2": 1.0}, prior_scores=[])[
            0
        ]
        is True
    )
    assert (
        evaluate_causal_wf_decision(
            strategy_id="connors_rsi2_equity", frame_metrics={"dt_ens3": 2.2, "vr_ens2": 1.0}, prior_scores=[]
        )[0]
        is False
    )
    prior = list(np.linspace(-1.0, 1.0, 25))
    assert (
        evaluate_causal_wf_decision(
            strategy_id="connors_rsi2_equity",
            frame_metrics={"dt_ens3": 0.9, "d1_ens3": 0.0, "vr_ens2": 1.1, "clean_sota_score": -0.95},
            prior_scores=prior,
        )[0]
        is False
    )
    ok_wf, m_wf, r_wf = evaluate_causal_wf_decision(
        strategy_id="connors_rsi2_equity",
        frame_metrics={"dt_ens3": 0.9, "d1_ens3": -0.1, "vr_ens2": 1.1, "clean_sota_score": 0.8},
        prior_scores=prior,
    )
    assert ok_wf and 0.65 <= m_wf <= 1.20 and r_wf == "causal_wf_accept"
    assert (
        evaluate_causal_wf_decision(
            strategy_id="connors_rsi2_equity",
            frame_metrics={"dt_ens3": 0.4, "d1_ens3": 0.0, "vr_ens2": 1.0},
            prior_scores=[],
        )[0]
        is False
    )
    ok_w, m_w, r_w = evaluate_causal_wf_decision(
        strategy_id="connors_rsi2_equity",
        frame_metrics={"dt_ens3": 0.9, "d1_ens3": 0.0, "vr_ens2": 1.1},
        prior_scores=[],
    )
    assert ok_w and 0.65 <= m_w <= 1.18 and r_w == "warmup_accept"

    # Cross-asset vol shock
    assert compute_cross_asset_vol_shock_multiplier({}, {"enabled": False})[0] == 1.0
    assert compute_cross_asset_vol_shock_multiplier({"US500": 1.5})[0] == 1.0
    assert compute_cross_asset_vol_shock_multiplier({"US500": 1.3, "BTCUSD": 1.4}, {"shadow_only": False})[0] == 0.75
    assert compute_cross_asset_vol_shock_multiplier({"US500": 1.3, "BTCUSD": 1.4}, {"shadow_only": True})[0] == 1.0

    # Partial lots
    bad_bool: Any = True
    assert compute_safe_partial_lots(bad_bool, 0.5, 0.01, 0.01) == 0.0
    assert compute_safe_partial_lots(float("nan"), 0.5, 0.01, 0.01) == 0.0
    assert compute_safe_partial_lots(0.01, 0.5, 0.01, 0.01) == 0.0
    assert compute_safe_partial_lots(0.05, 0.5, 0.01, 0.01) == 0.02
    assert compute_safe_partial_lots(10.0, 0.5, 0.01, 0.01) == 5.0

    # Residual diagnostics (Rust kernels + error paths)
    assert validate_residual_diagnostics([1.0, 2.0], [1.0])["reason"] == "length_mismatch"
    assert validate_residual_diagnostics([1.0] * 5, [1.0] * 5)["reason"] == "insufficient_samples"
    rng = np.random.default_rng(7)
    res_ok = validate_residual_diagnostics(rng.normal(size=40), np.zeros(40))
    assert res_ok["ok"] is True and "durbin_watson" in res_ok
    with patch("monika.domain.risk.timesfm_math.durbin_watson_f64", return_value=None):
        assert validate_residual_diagnostics(rng.normal(size=20), np.zeros(20))["reason"] == "kernel_unavailable"


@given(
    total=st.floats(allow_nan=True, allow_infinity=True),
    frac=st.floats(allow_nan=True, allow_infinity=True),
)
def test_property_partial_lots_never_exceeds_or_goes_negative(total: float, frac: float) -> None:
    out = compute_safe_partial_lots(total, frac, 0.01, 0.01)
    assert math.isfinite(out) and out >= 0.0
    if out > 0.0:
        assert math.isfinite(total) and out >= 0.01 and (total - out) >= 0.01 - 1e-9


@pytest.mark.asyncio
async def test_deterministic_quant_sizing_and_s4_risk_gate_exemption() -> None:
    settings: dict[str, Any] = {
        "trading": {
            "risk": {"dynamic_risk_scaling": False, "risk_percent_per_trade": 1.0},
            "timesfm": {
                "enabled": True,
                "sizing": {"enabled": True, "allow_bounded_boost": True, "hard_single_trade_cap_pct": 3.5},
                "vol_shock": {"enabled": True, "shadow_only": False, "benchmark_symbols": ["US500", "BTCUSD"]},
            },
        }
    }
    fake_prov = MagicMock()
    fake_prov.get_latest_timesfm_forecast = AsyncMock(
        side_effect=[
            {"is_fallback": False, "volatility_expansion_ratio": 1.25},
            {"is_fallback": False, "volatility_expansion_ratio": 1.30},
        ]
    )
    with patch("monika.domain.ports.get_default_risk_data_provider", return_value=fake_prov):
        rp, ceil_p = await apply_timesfm_sizing_multiplier(
            None,
            "#AAPL",
            "buy",
            100.0,
            2.5,
            2.5,
            settings["trading"]["risk"],
            settings,
            None,
            True,
            source_strategy_id="connors_rsi2_equity",
            timesfm_meta={"risk_multiplier": 1.15},
            deterministic_quant=True,
        )
    assert rp == pytest.approx(2.5 * 1.15 * 0.75, rel=1e-4)
    assert ceil_p == pytest.approx(2.5 * 1.15, rel=1e-4)

    # Disabled sizing on deterministic_quant=True leaves risk untouched
    rp0, _ = await apply_timesfm_sizing_multiplier(
        None,
        "#AAPL",
        "buy",
        100.0,
        2.5,
        2.5,
        {},
        {"timesfm": {"sizing": {"enabled": False}}},
        None,
        True,
        deterministic_quant=True,
    )
    assert rp0 == 2.5

    # RiskGate crypto_donchian_h4 is exempt from H1 24h cone
    sizer = PositionSizer(settings)
    sizing = sizer.calculate(
        symbol="BTCUSD",
        direction="buy",
        entry_price=90000.0,
        stop_loss=87500.0,
        take_profit=102000.0,
        account_equity=10000.0,
    )
    host = MagicMock(settings=settings)
    checks = RiskIntelligenceChecks(host)
    prop = MagicMock(
        source_strategy_id="crypto_donchian_h4",
        metadata={
            "timesfm_forecast": {"quantiles": {"q10": [88000.0] * 24, "q50": [90000.0] * 24, "q90": [92000.0] * 24}}
        },
        _trade_meta={},
    )
    ok, msg = await checks.check_timesfm_expectancy(None, "BTCUSD", "buy", sizing, is_backtest=True, proposal=prop)
    assert ok is True and "crypto_donchian_h4" in msg
