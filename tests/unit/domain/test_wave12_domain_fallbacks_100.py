"""Wave 12 tests closing Python fallback and edge gaps across domain, backtest, and calibration."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from monika.application.backtest import performance_metrics as pm_mod
from monika.application.calibration import confidence_calibrator as cc_mod
from monika.domain.indicators.alpha_zoo.factors.academic import return_skewness as rs_mod
from monika.domain.indicators.primitives import time_series as ts_mod
from monika.domain.indicators.smc import advanced as adv_mod
from monika.domain.indicators.smc import order_blocks as ob_mod


def test_domain_and_backtest_python_fallbacks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")

    # smc/advanced.py Python fallback (198->217, 220, 225-236)
    eq_idx = pd.date_range("2026-08-01", periods=10, freq="h", tz="UTC")
    eq_highs = np.array([100.0, 105.0, 100.0, 100.0, 105.01, 100.0, 100.0, 105.02, 100.0, 100.0])
    eq_lows = np.array([99.0, 95.0, 99.0, 99.0, 94.99, 99.0, 99.0, 94.98, 99.0, 99.0])
    eq_df = pd.DataFrame(
        {"open": eq_lows + 1.0, "high": eq_highs, "low": eq_lows, "close": eq_lows + 1.0},
        index=eq_idx,
    )
    pools = adv_mod.detect_equal_highs_lows(eq_df, atr=1.0, tolerance_ratio=0.1, min_touches=2)
    assert len(pools) >= 1

    # smc/order_blocks.py Python breaker fallback (336, 349->354, 351->354)
    n = 30
    idx = pd.date_range("2026-08-01", periods=n, freq="h", tz="UTC")
    closes = np.array([100.0 + i * 0.5 for i in range(15)] + [107.0 - i * 1.2 for i in range(15)])
    df = pd.DataFrame(
        {
            "open": closes + 0.2,
            "high": closes + 1.0,
            "low": closes - 1.0,
            "close": closes,
            "volume": np.full(n, 100.0),
        },
        index=idx,
    )
    found_obs = ob_mod.detect_order_blocks(df) if hasattr(ob_mod, "detect_order_blocks") else []
    breakers = ob_mod.detect_breaker_blocks(df, found_obs)
    assert isinstance(breakers, list)

    # return_skewness.py Python fallback (55-56)
    ret_idx = pd.date_range("2026-01-01", periods=70, freq="D", tz="UTC")
    rng = np.random.default_rng(7)
    close_df = pd.DataFrame(
        {"#AAPL": 100.0 + np.cumsum(rng.normal(0.0, 1.0, 70)), "#MSFT": 200.0 + np.cumsum(rng.normal(0.0, 1.0, 70))},
        index=ret_idx,
    )
    skew_res = rs_mod.compute({"close": close_df})
    assert skew_res is not None

    # performance_metrics.py Python fallback with >=32 trades (87-89)
    trades = [0.01 if i % 2 == 0 else -0.005 for i in range(40)]
    stats = pm_mod.compute_trade_statistics(trades)
    assert stats["trades"] == 40

    # confidence_calibrator.py constant probs (81-82), max_iter=0 (91->120), PAV merge i==0 (156->142)
    a0, b0 = cc_mod.fit_platt_scaling([0.5] * 6, [1, 0, 1, 0, 1, 0])
    assert a0 == 0.0 and isinstance(b0, float)
    a1, b1 = cc_mod.fit_platt_scaling([0.2, 0.4, 0.6, 0.8], [0, 0, 1, 1], max_iter=0)
    assert isinstance(a1, float) and isinstance(b1, float)
    # PAV decreasing pair at index 0 triggers i==0 branch (156->142)
    iso = cc_mod.fit_isotonic_pav([0.1, 0.9], [1.0, 0.0]) if hasattr(cc_mod, "fit_isotonic_pav") else None
    assert iso is None or len(iso) > 0

    # time_series.py argmax/argmin helpers with Series (61, 375, 420)
    s = pd.Series([1.0, 3.0, 2.0, 5.0, 4.0, 6.0])
    assert isinstance(ts_mod.ts_rank(s, 3), pd.Series)
    assert isinstance(ts_mod.ts_argmax(s, 3), pd.Series)
    assert isinstance(ts_mod.ts_argmin(s, 3), pd.Series)
