# Adapted from microsoft/qlib@d5379c520f66a39953bad76234a7019a72796fd0:qlib/contrib/data/handler.py
# (Apache-2.0). Copyright (c) Microsoft Corporation.
"""qlib158 CNTD10: formula = \\mathrm{CNTP}_10 - \\mathrm{CNTN}_10."""

from __future__ import annotations

import pandas as pd

from monika.domain.indicators.factor_primitives import ts_mean

__alpha_meta__ = {
    "id": "qlib158_cntd10",
    "theme": ["reversal"],
    "formula_latex": "\\\\mathrm{CNTP}_10 - \\\\mathrm{CNTN}_10",
    "columns_required": ["close"],
    "universe": ["equity_us", "equity_cn", "equity_hk", "equity_in", "equity_kr"],
    "frequency": ["1d"],
    "decay_horizon": 10,
    "min_warmup_bars": 10,
    "notes": "A missing close leaves window+1 rolling rows NaN; on sparse panels this can trigger the >95% NaN registry guard (from ~30% missing bars).",
    "direction": "positive_bullish",
    "requires_cross_section": False,
}


def compute(panel: dict | pd.DataFrame) -> pd.DataFrame | pd.Series:
    """Return qlib158 CNTD10 on the supplied OHLCV panel."""
    c = panel["close"]
    prev = c.shift(1)
    up = (c > prev).astype("float64").where(c.notna() & prev.notna())  # a missing close is not an up day
    dn = (c < prev).astype("float64").where(c.notna() & prev.notna())  # ...nor a down day
    up_w = ts_mean(up, 10)
    dn_w = ts_mean(dn, 10)
    return up_w - dn_w
