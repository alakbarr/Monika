# Adapted from microsoft/qlib@d5379c520f66a39953bad76234a7019a72796fd0:qlib/contrib/data/handler.py
# (Apache-2.0). Copyright (c) Microsoft Corporation.
"""qlib158 CNTN20: formula = \\mathrm{rolling\\_mean}(\\mathrm{1}[\\mathrm{close}<\\mathrm{close}_{{-1}}], 20)."""

from __future__ import annotations

import pandas as pd

from monika.domain.indicators.factor_primitives import ts_mean

__alpha_meta__ = {
    "id": "qlib158_cntn20",
    "theme": ["reversal"],
    "formula_latex": "\\\\mathrm{rolling\\\\_mean}(\\\\mathrm{1}[\\\\mathrm{close}<\\\\mathrm{close}_{{-1}}], 20)",
    "columns_required": ["close"],
    "universe": ["equity_us", "equity_cn", "equity_hk", "equity_in", "equity_kr"],
    "frequency": ["1d"],
    "decay_horizon": 20,
    "min_warmup_bars": 20,
    "notes": "A missing close leaves window+1 rolling rows NaN; on sparse panels this can trigger the >95% NaN registry guard (from ~15% missing bars).",
    "direction": "positive_bearish",
    "requires_cross_section": False,
}


def compute(panel: dict | pd.DataFrame) -> pd.DataFrame | pd.Series:
    """Return qlib158 CNTN20 on the supplied OHLCV panel."""
    c = panel["close"]
    prev = c.shift(1)
    dn = (c < prev).astype("float64").where(c.notna() & prev.notna())  # a missing close is not a down day
    return ts_mean(dn, 20)
