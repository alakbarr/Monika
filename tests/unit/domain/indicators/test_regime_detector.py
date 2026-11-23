"""
Unit tests for indicators/regime_detector.py (SchmittRegimeDetector hysteresis & fail-closed behavior).
"""

import math
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import pytest

from monika.domain.indicators.regime_detector import RegimeState, SchmittRegimeDetector


def test_schmitt_regime_detector_transitions_and_hysteresis():
    detector = SchmittRegimeDetector(enter_fused=0.60, exit_fused=0.40, correlation_window=20)
    assert detector.state == RegimeState.DIVERSIFIED
    assert detector.is_stale() is True

    dates = pd.date_range("2025-01-01", periods=30, freq="1D", tz=timezone.utc)
    rng = np.random.default_rng(42)

    # 1. Independent assets -> density ~0.0 -> stays DIVERSIFIED
    df_div = pd.DataFrame(rng.normal(0, 1, (30, 4)), index=dates)
    state = detector.update(df_div, as_of=datetime(2025, 1, 30, tzinfo=timezone.utc))
    assert state == RegimeState.DIVERSIFIED
    assert detector.is_stale(now=datetime(2025, 1, 30, 1, 0, tzinfo=timezone.utc)) is False

    # 2. Highly correlated positive crisis regime -> density = 1.0 -> transitions to FUSED
    base_shock = rng.normal(0, 1, 30)
    df_fused = pd.DataFrame({f"asset_{i}": base_shock + rng.normal(0, 0.05, 30) for i in range(4)}, index=dates)
    state = detector.update(df_fused, as_of=datetime(2025, 1, 30, 2, 0, tzinfo=timezone.utc))
    assert state == RegimeState.FUSED
    assert detector.last_density >= 0.60

    # 3. Intermediate density = 0.50 (3 positive pairs among {a0,a1,a2}, while a3 is independent -> 3/6 = 0.50)
    # Must STAY FUSED because exit_fused=0.40 and 0.50 is inside hysteresis band (0.40, 0.60)
    base = rng.normal(0, 1, 30)
    df_mid = pd.DataFrame(
        {
            "a0": base,
            "a1": base + rng.normal(0, 0.01, 30),
            "a2": base + rng.normal(0, 0.02, 30),
            "a3": rng.normal(0, 1, 30),
        },
        index=dates,
    )
    mid_density = detector.compute_edge_density(df_mid)
    assert 0.40 < mid_density < 0.60
    state = detector.update(df_mid, as_of=datetime(2025, 1, 30, 3, 0, tzinfo=timezone.utc))
    assert state == RegimeState.FUSED

    # 4. Data dropout (empty / NaN / constant frozen feed) while FUSED -> FAIL-CLOSED: stays FUSED!
    assert math.isnan(detector.compute_edge_density(pd.DataFrame()))
    assert detector.update(pd.DataFrame()) == RegimeState.FUSED
    df_nan = df_fused.copy()
    df_nan.iloc[-5:, :] = np.nan
    assert detector.update(df_nan) == RegimeState.FUSED

    # 5. Back to genuinely uncorrelated finite returns -> drops below exit_fused (0.40) -> DIVERSIFIED
    state = detector.update(df_div, as_of=datetime(2025, 1, 30, 4, 0, tzinfo=timezone.utc))
    assert state == RegimeState.DIVERSIFIED


def test_schmitt_regime_negative_hedge_not_treated_as_contagion():
    """Negatively correlated hedges (-1.0) must NOT falsely trigger FUSED contagion."""
    detector = SchmittRegimeDetector(enter_fused=0.60, exit_fused=0.40, correlation_window=20, pair_threshold=0.70)
    rng = np.random.default_rng(7)
    base = rng.normal(0, 1, 30)
    df_hedge = pd.DataFrame({"long_asset": base, "inverse_hedge": -base + rng.normal(0, 0.01, 30)})
    dens = detector.compute_edge_density(df_hedge)
    assert dens == pytest.approx(0.0)
    assert detector.update(df_hedge) == RegimeState.DIVERSIFIED
