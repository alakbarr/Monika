"""academic return skewness: inverse trailing skewness of daily returns.

Reference:
    Harvey, C. R., & Siddique, A. (2000). "Conditional Skewness in Asset
    Pricing Tests." The Journal of Finance, 55(3), 1263-1295.

Investors pay a premium for positively-skewed (lottery-like) payoffs, so
positively-skewed stocks earn lower subsequent returns and negatively-skewed
stocks earn higher ones. Computed as the negative of the trailing 60-day
skewness of daily returns, then cross-sectional z-scored per date. Higher
z-scores = more negatively-skewed names (the long leg of the skewness premium).
"""

from __future__ import annotations

import pandas as pd

from monika.domain.indicators.factor_primitives import cross_sectional_zscore, safe_div

__alpha_meta__ = {
    "id": "academic_retskew",
    "nickname": "Harvey-Siddique 2000 return skewness — inverse 60d skew",
    "theme": ["volatility"],
    "formula_latex": r"\mathrm{zscore}_{x}\bigl(-\mathrm{skew}_{60}(r_t)\bigr)",
    "columns_required": ["close"],
    "universe": ["equity_us", "equity_cn", "equity_hk"],
    "frequency": ["1d"],
    "decay_horizon": 60,
    "min_warmup_bars": 61,
    "notes": (
        "Harvey & Siddique (2000) skewness premium. Negative of the trailing "
        "60-day sample skewness of daily simple returns, cross-sectional z-score "
        "per date for long-short ranking. Top z-scores = most negatively-skewed "
        "names, which command a return premium over lottery-like positively-skewed "
        "names. Uses a 1-day return (one extra warmup bar over the 60-day window)."
    ),
    "direction": "positive_bullish",
    "requires_cross_section": True,
}


def compute(panel: dict | pd.DataFrame) -> pd.DataFrame | pd.Series:
    """Return inverse 60-day return-skewness cross-sectional z-score per stock."""
    close = panel["close"]
    daily_ret = safe_div(close - close.shift(1), close.shift(1))
    if isinstance(daily_ret, pd.DataFrame) and len(daily_ret) >= 60:
        import numpy as np

        from monika.core.native.rust_bridge import ts_skew_2d_f64

        rust_skew = ts_skew_2d_f64(daily_ret.to_numpy(dtype=np.float64, na_value=np.nan, copy=False), 60)
        if rust_skew is not None:
            skew = pd.DataFrame(rust_skew, index=daily_ret.index, columns=daily_ret.columns)
            return cross_sectional_zscore(-skew)
    skew = daily_ret.rolling(window=60, min_periods=60).skew()
    return cross_sectional_zscore(-skew)
