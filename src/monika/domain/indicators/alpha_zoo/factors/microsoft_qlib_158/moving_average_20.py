# Adapted from microsoft/qlib@d5379c520f66a39953bad76234a7019a72796fd0:qlib/contrib/data/handler.py
# (Apache-2.0). Copyright (c) Microsoft Corporation.
"""qlib158 MA20: formula = \\mathrm{ts\\_mean}(\\mathrm{close}, 20) / \\mathrm{close}."""

from __future__ import annotations

import pandas as pd

from monika.domain.indicators.factor_primitives import safe_div, ts_mean

__alpha_meta__ = {
    "id": "qlib158_ma20",
    "theme": ["momentum"],
    "formula_latex": "\\\\mathrm{ts\\\\_mean}(\\\\mathrm{close}, 20) / \\\\mathrm{close}",
    "columns_required": ["close"],
    "universe": ["equity_us", "equity_cn", "equity_hk", "equity_in", "equity_kr"],
    "frequency": ["1d"],
    "decay_horizon": 20,
    "min_warmup_bars": 20,
    "direction": "positive_bullish",
    "requires_cross_section": False,
}


def compute(panel: dict | pd.DataFrame) -> pd.DataFrame | pd.Series:
    """Return qlib158 MA20 on the supplied OHLCV panel."""
    c = panel["close"]
    return safe_div(ts_mean(c, 20), c)
