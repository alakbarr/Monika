"""Kakushadze Alpha #48.

Formula (paper appendix): indneutralize(...subindustry...) / sum((delta(close,1)/delay(close,1))^2, 250)
Source: Kakushadze (2015), "101 Formulaic Alphas", arXiv:1601.00991, eq. 48.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from monika.domain.indicators.factor_primitives import (
    industry_neutralize,
    decay_linear,
    delta,
    rank,
    safe_div,
    scale,
    signed_power,
    ts_argmax,
    ts_argmin,
    ts_corr,
    ts_cov,
    ts_max,
    ts_mean,
    ts_min,
    ts_rank,
    ts_std,
)

ALPHA_ID = "alpha101_048"

__alpha_meta__ = {
    "id": "alpha101_048",
    "nickname": "Kakushadze Alpha #48",
    "theme": ["momentum", "volatility"],
    "formula_latex": "indneutralize(...subindustry...) / sum((delta(close,1)/delay(close,1))^2, 250)",
    "columns_required": ["close"],
    "extras_required": [],
    "requires_sector": True,
    "universe": ["equity_us", "equity_in", "equity_kr"],
    "frequency": ["1D"],
    "decay_horizon": 5,
    "min_warmup_bars": 251,
    "notes": "Industry neutralization implemented via per-row sector group demean (panel['sector'] required). When sector tag is absent the registry rejects via SkipAlpha; the compute() also has a degraded global demean fallback. This is a partial approximation of the paper's IndClass.industry/subindustry/sector neutralization.",
    "direction": "positive_bullish",
    "requires_cross_section": False,
}


def _rolling_sum(df: Any, n: int) -> Any:
    """Rolling window sum; warmup -> NaN."""
    if n < 1:
        raise ValueError("rolling_sum requires n >= 1")
    return df.rolling(window=n, min_periods=n).sum()


def _delay(df: Any, n: int) -> Any:
    """Backward shift by n (lookahead-safe; n>=1 required)."""
    if n < 1:
        raise ValueError("delay requires n >= 1 (lookahead ban)")
    return df.shift(n)


_ind_neutralize = industry_neutralize


def compute(panel: dict | pd.DataFrame) -> pd.DataFrame | pd.Series:
    """Compute the alpha on the OHLCV+ panel and return a wide DataFrame."""
    close = panel["close"]

    # Helper aliases (local closures keep the file standalone & purity-safe).
    rolling_sum = _rolling_sum
    delay = _delay
    ind_neutralize = _ind_neutralize
    num = safe_div(ts_corr(delta(close, 1), delta(delay(close, 1), 1), 250) * delta(close, 1), close)
    num = ind_neutralize(num, panel)
    denom = rolling_sum(safe_div(delta(close, 1), delay(close, 1)).pow(2), 250)
    out = safe_div(num, denom)
    return out
