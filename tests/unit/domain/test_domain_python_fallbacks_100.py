"""Unit tests closing pure-Python fallbacks in cross_sectional and dynamic_correlation."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from monika.domain.indicators.primitives import cross_sectional as cs
from monika.domain.market import dynamic_correlation as dc


def test_cross_sectional_and_dynamic_correlation_python_fallbacks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")

    # cross_sectional.py:140-152 dynamic sector matrix (changes across rows) + all-NaN row skip
    df = pd.DataFrame(
        [[1.0, 3.0, 10.0], [np.nan, np.nan, np.nan], [2.0, 4.0, 8.0]],
        columns=["A", "B", "C"],
    )
    sectors = pd.DataFrame(
        [["TECH", "TECH", "FIN"], ["TECH", "FIN", "FIN"], ["FIN", "TECH", "TECH"]],
        columns=["A", "B", "C"],
    )
    out = cs.industry_neutralize(df, {"sector": sectors})
    assert out.shape == (3, 3)
    assert out.iloc[0, 0] == pytest.approx(-1.0)
    assert out.iloc[0, 1] == pytest.approx(1.0)
    assert np.isnan(out.iloc[1]).all()

    # dynamic_correlation.py:92-108 pure-Python Pearson + zero-variance branch
    assert dc.calculate_pearson_correlation([1.0, 2.0, 3.0], [2.0, 4.0, 6.0]) == pytest.approx(1.0)
    assert dc.calculate_pearson_correlation([1.0, 1.0, 1.0], [2.0, 3.0, 4.0]) == 0.0
