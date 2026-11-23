"""Wave 3 invariant tests for E1-E6 extractions and W1 DecisionQualityEvaluator."""

from datetime import datetime, timezone

import numpy as np
import pandas as pd
import pytest

from monika.application.analysis.evaluation.decision_quality import DecisionQualityEvaluator
from monika.application.analytics.trade_autopsy import calculate_overtrading_drag, diagnose_behavioral_biases
from monika.application.backtest.statistical_tests import (
    TimesFMResidualValidator,
    basel_traffic_light,
    christoffersen_test,
    combinatorial_purged_splits,
    compute_forward_returns,
    detect_boundary_leakage,
    kupiec_pof_test,
)
from monika.domain.indicators.cointegration import adf_test_approx, analyze_pairs_cointegration
from monika.domain.risk.portfolio_optimizer import PortfolioOptimizer


def test_e1_hrp_handles_small_fx_intraday_variance():
    # FX intraday returns ~ 1e-4 -> variance ~ 1e-8..1e-10 (previously crushed by 1e-8 clamp)
    cov = np.array([[1e-9, 0.0], [0.0, 4e-9]], dtype=float)
    res = PortfolioOptimizer(["EURUSD", "GBPUSD"], cov).solve_hrp()
    assert res.converged is True
    assert res.weights["EURUSD"] > res.weights["GBPUSD"]
    assert sum(res.weights.values()) == pytest.approx(1.0, abs=1e-5)


def test_e2_cointegration_max_lags_and_constant_series():
    rng = np.random.default_rng(7)
    x = np.cumsum(rng.normal(0.0, 1.0, 80)) + 100.0
    y = 1.5 * x + rng.normal(0.0, 0.2, 80)
    res = analyze_pairs_cointegration(y, x, max_lags=3)
    assert res.hedge_ratio_beta == pytest.approx(1.5, abs=0.1)
    assert res.is_cointegrated is True

    # Constant series fails closed without LinAlgError/Polyfit crash
    const = np.ones(50) * 100.0
    res_const = analyze_pairs_cointegration(const, const)
    assert res_const.is_cointegrated is False
    stat, pval, _ = adf_test_approx(const, max_lags=2)
    assert stat == 0.0 and pval == 1.0


def test_e3_e4_e5_statistical_tests_hardening():
    # E3: prices <= 0 guarded to NaN
    prices = pd.Series([100.0, 0.0, -5.0, 102.0, 104.0])
    fwd = compute_forward_returns(prices, horizon=1)
    assert np.isnan(fwd.iloc[0])
    assert np.isnan(fwd.iloc[1])

    # E4: CPCV pre-test purge eliminates boundary leakage
    for train_idx, test_idx in combinatorial_purged_splits(
        120, n_splits=6, n_test_splits=2, embargo_pct=0.05, purge_bars=6
    ):
        assert detect_boundary_leakage(train_idx, test_idx, max_horizon=5) is False

    # E4: Kupiec invalid args fail closed; Christoffersen handles zero cells; Basel handles n > 1000
    with pytest.raises(ValueError):
        kupiec_pof_test(0, 0)
    ch = christoffersen_test(np.array([0, 1, 0, 0, 1, 0, 0]))
    assert np.isfinite(ch.lr_ind_stat)
    assert basel_traffic_light(exceptions=12, n_observations=1500, target_alpha=0.01) in ("GREEN", "YELLOW", "RED")

    # E5: TimesFMResidualValidator fails closed on insufficient/NaN data
    err_res = TimesFMResidualValidator.validate_residuals([1.0, 2.0], [1.0, 2.0])
    assert err_res.status == "ERROR"
    assert err_res.is_white_noise is False


def test_e6_behavioral_diagnostics_percent_equity_and_w1_decision_quality():
    from types import SimpleNamespace

    t0 = datetime(2026, 1, 5, 10, 0, tzinfo=timezone.utc)
    trades = [
        SimpleNamespace(symbol="EURUSD", open_time=t0, holding_seconds=600, pnl_usd=100.0, open_price=1.1050),
        SimpleNamespace(symbol="EURUSD", open_time=t0, holding_seconds=1800, pnl_usd=-50.0, open_price=1.1000),
    ]
    diag = diagnose_behavioral_biases(trades, initial_equity=10000.0)
    assert diag.disposition_ratio == 3.0
    drag_pct, _ = calculate_overtrading_drag(trades, initial_equity=10000.0)
    assert drag_pct == 0.0

    # W1: empty bars -> unscored None (not 0.5); missing ATR -> unscored None
    dq = DecisionQualityEvaluator()
    out_empty = dq.evaluate_decision("EURUSD", "buy", t0, 0.8, pd.DataFrame(), atr=0.005)
    assert out_empty.actual_outcome is None and out_empty.brier_score is None

    df = pd.DataFrame([{"open": 1.1, "high": 1.105, "low": 1.095, "close": 1.102}])
    out_no_atr = dq.evaluate_decision("EURUSD", "buy", t0, 0.8, df, atr=None)
    assert out_no_atr.actual_outcome is None and out_no_atr.brier_score is None
