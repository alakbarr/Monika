"""academic Amihud illiquidity: average absolute return per dollar of volume.

Reference:
    Amihud, Y. (2002). "Illiquidity and stock returns: cross-section and
    time-series effects." Journal of Financial Markets, 5(1), 31-56.

The Amihud (2002) ILLIQ measure: the daily ratio of absolute return to dollar
volume, averaged over a trailing window, captures the price impact of trading.
Illiquid stocks (high ILLIQ) command a return premium. Computed over a 21-day
window then cross-sectional z-scored per date. Higher z-scores = less liquid
names (the long leg of the illiquidity premium).
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from monika.domain.indicators.factor_primitives import cross_sectional_zscore, safe_div, ts_mean

__alpha_meta__ = {
    "id": "academic_illiq",
    "nickname": "Amihud 2002 illiquidity — |return| per dollar volume",
    "theme": ["liquidity"],
    "formula_latex": r"\mathrm{zscore}_{x}\bigl(\mathrm{ts\_mean}(|r_t| / (\mathrm{close}_t \cdot \mathrm{volume}_t),\,21)\bigr)",
    "columns_required": ["close", "volume"],
    "universe": ["equity_us", "equity_cn", "equity_hk"],
    "frequency": ["1d"],
    "decay_horizon": 21,
    "min_warmup_bars": 22,
    "notes": (
        "Amihud (2002) ILLIQ. Daily |simple return| divided by dollar volume "
        "(close * volume), averaged over a trailing 21-day window, then "
        "cross-sectional z-score per date for long-short ranking. Top z-scores = "
        "least liquid names, which carry the illiquidity premium. Uses a 1-day "
        "return (one extra warmup bar over the 21-day average window)."
    ),
    "direction": "neutral_volatility",
    "requires_cross_section": True,
}


def compute(panel: dict | pd.DataFrame) -> pd.DataFrame | pd.Series:
    """Return 21-day Amihud illiquidity cross-sectional z-score per stock."""
    close = panel["close"]
    volume = panel["volume"]
    daily_ret = safe_div(close - close.shift(1), close.shift(1))
    dollar_volume = close * volume
    illiq = safe_div(daily_ret.abs(), dollar_volume)
    return cross_sectional_zscore(ts_mean(illiq, 21))
