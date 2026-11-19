# Adapted from microsoft/qlib@d5379c520f66a39953bad76234a7019a72796fd0:qlib/contrib/data/handler.py
# (Apache-2.0). Copyright (c) Microsoft Corporation.
"""qlib158 MAX30: formula = \\mathrm{ts\\_max}(\\mathrm{high}, 30) / \\mathrm{close}."""

from __future__ import annotations

import pandas as pd

from monika.domain.indicators.factor_primitives import safe_div, ts_max

__alpha_meta__ = {
    "id": "qlib158_max30",
    "theme": ["momentum"],
    "formula_latex": "\\\\mathrm{ts\\\\_max}(\\\\mathrm{high}, 30) / \\\\mathrm{close}",
    "columns_required": ["high", "close"],
    "universe": ["equity_us", "equity_cn", "equity_hk", "equity_in", "equity_kr"],
    "frequency": ["1d"],
    "decay_horizon": 30,
    "min_warmup_bars": 30,
    "direction": "positive_bullish",
    "requires_cross_section": False,
}


def compute(panel: dict | pd.DataFrame) -> pd.DataFrame | pd.Series:
    """Return qlib158 MAX30 on the supplied OHLCV panel."""
    h = panel["high"]
    c = panel["close"]
    return safe_div(ts_max(h, 30), c)
