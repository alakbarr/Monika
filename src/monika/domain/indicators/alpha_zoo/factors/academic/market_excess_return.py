"""academic MKT_RF: market factor as 21-day return, cross-sectionally z-scored.

Reference:
    Sharpe, W. F. (1964). "Capital Asset Prices: A Theory of Market Equilibrium
    under Conditions of Risk." The Journal of Finance, 19(3), 425-442.

This is a price-based proxy: the original CAPM market factor is the
value-weighted excess return of the market portfolio. We approximate the
per-stock market-factor exposure as the 21-day total return cross-sectionally
z-scored, suitable for ranking long-short portfolios.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from monika.domain.indicators.factor_primitives import cross_sectional_zscore, delta, safe_div

__alpha_meta__ = {
    "id": "academic_mkt_rf",
    "nickname": "[PRICE PROXY] Market factor (Sharpe 1964) — 21d demeaned return",
    "theme": ["momentum"],
    "formula_latex": r"\mathrm{zscore}_{x}\bigl((\mathrm{close}_t - \mathrm{close}_{t-21}) / \mathrm{close}_{t-21}\bigr)",
    "columns_required": ["close"],
    "universe": ["equity_us", "equity_cn", "equity_hk"],
    "frequency": ["1d"],
    "decay_horizon": 21,
    "min_warmup_bars": 21,
    "notes": (
        "[PRICE PROXY] for the Sharpe (1964) / Fama-French market factor (MKT-RF). "
        "The original definition uses value-weighted market excess returns; here we "
        "use a 21-day per-stock total return and cross-sectional z-score per date "
        "for long-short ranking. Top z-scores = strong recent winners; bottom = losers."
    ),
    "direction": "positive_bullish",
    "requires_cross_section": True,
}


def compute(panel: dict | pd.DataFrame) -> pd.DataFrame | pd.Series:
    """Return 21-day return cross-sectional z-score per stock."""
    close = panel["close"]
    ret = safe_div(delta(close, 21), close.shift(21))
    return cross_sectional_zscore(ret, allow_single_asset_passthrough=True)
