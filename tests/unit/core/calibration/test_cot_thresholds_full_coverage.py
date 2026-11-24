"""Full statement and branch coverage tests for monika.core.calibration.cot_thresholds."""

from __future__ import annotations

from monika.core.calibration.cot_thresholds import cot_extreme_score, get_cot_extreme_thresholds


def test_cot_thresholds_all_branches() -> None:
    assert get_cot_extreme_thresholds("EURJPY") == {"extreme_long": 80.0, "extreme_short": 20.0}
    assert get_cot_extreme_thresholds("XAUUSD") == {"extreme_long": 85.0, "extreme_short": 15.0}
    assert get_cot_extreme_thresholds("USDCAD") == {"extreme_long": 80.0, "extreme_short": 20.0}

    # Short/dirty history keeps static thresholds
    dirty_hist = [None, "bad", float("nan"), 10.0, 20.0, 30.0]
    assert get_cot_extreme_thresholds("GBPUSD", dirty_hist) == {"extreme_long": 85.0, "extreme_short": 15.0}

    # >=10 finite items computes blended thresholds
    long_hist = [10, 20, 30, 40, 50, 60, 70, 80, 90, 95]
    blended = get_cot_extreme_thresholds("USDJPY", long_hist)
    assert blended["extreme_long"] == (80.0 + 95.0) / 2.0
    assert blended["extreme_short"] == (20.0 + 20.0) / 2.0

    # cot_extreme_score all return paths
    none_val: object = None
    bad_val: object = "bad"
    assert cot_extreme_score("EURUSD", none_val) == 0
    assert cot_extreme_score("EURUSD", float("nan")) == 0
    assert cot_extreme_score("EURUSD", bad_val) == 0
    assert cot_extreme_score("EURUSD", 85.0) == -1
    assert cot_extreme_score("EURUSD", 15.0) == 1
    assert cot_extreme_score("EURUSD", 50.0) == 0
