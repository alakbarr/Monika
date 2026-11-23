import sys
from pathlib import Path

sys.path.insert(0, str(next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())))

import numpy as np
import pandas as pd
from monika.application.analysis.calculators.garch_volatility import GarchVolatilityEngine
from monika.application.backtest.statistical_tests import TimesFMResidualValidator
from monika.infrastructure.data_ingestion.sources.fred_treasury_yield import TENOR_SERIES, SERIES_TO_TENOR


def test_garch_volatility():
    np.random.seed(42)
    returns = np.random.normal(0, 0.015, 150)
    res = GarchVolatilityEngine.estimate_garch11(returns, is_returns=True)
    assert res.status == "SUCCESS"
    assert res.persistence > 0
    assert res.annualized_forecast_vol > 0


def test_timesfm_residuals():
    np.random.seed(42)
    actual = np.linspace(100, 110, 50) + np.random.normal(0, 0.5, 50)
    # Lagged prediction produces positive autocorrelation
    pred = pd.Series(actual).shift(1).bfill().values
    res = TimesFMResidualValidator.validate_residuals(actual, pred)
    assert res.status == "SUCCESS"
    assert res.durbin_watson_stat > 0
    assert res.sample_size == 50


def test_fred_series_extensions():
    assert "DGS3MO" in TENOR_SERIES
    assert "THREEFYTP10" in TENOR_SERIES
    assert "ACMTP10" in TENOR_SERIES
    assert "CUSR0000SACL1E" in TENOR_SERIES
    assert SERIES_TO_TENOR["DGS3MO"] == "3M"
    assert SERIES_TO_TENOR["THREEFYTP10"] == "10Y_TERM_PREMIUM"
    assert SERIES_TO_TENOR["ACMTP10"] == "10Y_TERM_PREMIUM"
    assert SERIES_TO_TENOR["CUSR0000SACL1E"] == "SUPERCORE_CPI"


if __name__ == "__main__":
    test_garch_volatility()
    test_timesfm_residuals()
    test_fred_series_extensions()
    print("ALL FASE 3 QUANTITATIVE & MACRO TESTS PASSED!")
