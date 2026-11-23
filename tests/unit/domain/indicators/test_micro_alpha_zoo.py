# ==============================================================================
# File: tests/indicators/test_micro_alpha_zoo.py
# Monika Curated 1D FactorRegistry Execution Tests (Consolidated from MicroAlphaZoo)
# ==============================================================================

import numpy as np
import pandas as pd
import pytest

from monika.domain.indicators.alpha_zoo.registry import FactorRegistry


@pytest.fixture
def sample_ohlcv():
    np.random.seed(42)
    n = 80
    close = 100.0 + np.cumsum(np.random.randn(n) * 0.5)
    high = close + np.random.uniform(0.1, 1.0, n)
    low = close - np.random.uniform(0.1, 1.0, n)
    open_ = low + np.random.uniform(0.0, 1.0, n) * (high - low)
    volume = np.random.uniform(1000.0, 5000.0, n)

    return pd.DataFrame(
        {
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": volume,
        }
    )


def test_registry_lists_curated_1d_causal_factors():
    factors = FactorRegistry.list_factors(requires_cross_section=False)
    assert len(factors) >= 150
    names = {f.name for f in factors}
    assert "qlib158_kmid" in names
    assert "qlib158_wvma60" in names
    assert "alpha101_101" in names
    assert "microstructure_range_dispersion" in names
    assert "microstructure_volume_weighted_momentum" in names


def test_individual_factor_computations_with_warmup_enforcement(sample_ohlcv):
    a101 = FactorRegistry.compute("alpha101_101", sample_ohlcv)
    assert len(a101) == len(sample_ohlcv)

    kmid = FactorRegistry.compute("qlib158_kmid", sample_ohlcv)
    assert len(kmid) == len(sample_ohlcv)

    rsv = FactorRegistry.compute("qlib158_rsv20", sample_ohlcv)
    assert np.isnan(rsv.iloc[0])  # Warmup strictly masked to NaN

    vwm = FactorRegistry.compute("microstructure_volume_weighted_momentum", sample_ohlcv)
    assert len(vwm) == len(sample_ohlcv)
    assert np.isnan(vwm.iloc[0])


def test_compute_all_1d_factors_zero_inf(sample_ohlcv):
    all_df = FactorRegistry.compute_all(sample_ohlcv, include_cross_sectional=False)
    assert isinstance(all_df, pd.DataFrame)
    assert len(all_df) == len(sample_ohlcv)
    assert all_df.shape[1] >= 150
    assert not np.isinf(all_df.to_numpy(dtype=np.float64)).any()
