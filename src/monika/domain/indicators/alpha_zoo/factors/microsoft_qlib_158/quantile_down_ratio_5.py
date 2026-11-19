# Adapted from microsoft/qlib@d5379c520f66a39953bad76234a7019a72796fd0:qlib/contrib/data/handler.py
# (Apache-2.0). Copyright (c) Microsoft Corporation.
"""qlib158 QTLD5: formula = \\mathrm{quantile}_{{0.2}}(\\mathrm{close}, 5) / \\mathrm{close}."""

from __future__ import annotations

import pandas as pd

from monika.domain.indicators.factor_primitives import safe_div

__alpha_meta__ = {
    "id": "qlib158_qtld5",
    "theme": ["momentum"],
    "formula_latex": "\\\\mathrm{quantile}_{{0.2}}(\\\\mathrm{close}, 5) / \\\\mathrm{close}",
    "columns_required": ["close"],
    "universe": ["equity_us", "equity_cn", "equity_hk", "equity_in", "equity_kr"],
    "frequency": ["1d"],
    "decay_horizon": 5,
    "min_warmup_bars": 5,
    "direction": "positive_bullish",
    "requires_cross_section": False,
}


def compute(panel: dict | pd.DataFrame) -> pd.DataFrame | pd.Series:
    """Return qlib158 QTLD5 on the supplied OHLCV panel."""
    c = panel["close"]
    q = c.rolling(window=5, min_periods=5).quantile(0.2)
    return safe_div(q, c)
