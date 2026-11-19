"""Kakushadze Alpha #62.

Formula (paper appendix): (rank(correlation(vwap, sum(adv20,22), 10)) < rank(((rank(open)+rank(open)) < (rank((high+low)/2)+rank(high))))) * -1
Source: Kakushadze (2015), "101 Formulaic Alphas", arXiv:1601.00991, eq. 62.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from monika.domain.indicators.factor_primitives import (
    decay_linear,
    delta,
    observed_over,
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

ALPHA_ID = "alpha101_062"

__alpha_meta__ = {
    "id": "alpha101_062",
    "nickname": "Kakushadze Alpha #62",
    "theme": ["volume"],
    "formula_latex": "(rank(correlation(vwap, sum(adv20,22), 10)) < rank(((rank(open)+rank(open)) < (rank((high+low)/2)+rank(high))))) * -1",
    "columns_required": ["open", "high", "low", "volume", "vwap", "close"],
    "extras_required": [],
    "requires_sector": False,
    "universe": ["equity_us", "equity_in", "equity_kr"],
    "frequency": ["1D"],
    "decay_horizon": 5,
    "min_warmup_bars": 35,
    "notes": "",
    "direction": "positive_bullish",
    "requires_cross_section": True,
}


def _rolling_sum(df: Any, n: int) -> Any:
    """Rolling window sum; warmup -> NaN."""
    if n < 1:
        raise ValueError("rolling_sum requires n >= 1")
    return df.rolling(window=n, min_periods=n).sum()


def compute(panel: dict | pd.DataFrame) -> pd.DataFrame | pd.Series:
    """Compute the alpha on the OHLCV+ panel and return a wide DataFrame."""
    open_ = panel["open"]
    high = panel["high"]
    low = panel["low"]
    volume = panel["volume"]
    vwap = panel["vwap"]
    adv20 = ts_mean(volume, 20)

    # Helper aliases (local closures keep the file standalone & purity-safe).
    rolling_sum = _rolling_sum
    lhs = rank(ts_corr(vwap, rolling_sum(adv20, 22), 10))
    lhs_inner = rank(open_) + rank(open_)
    rhs_inner = rank((high + low) / 2.0) + rank(high)
    inner = (lhs_inner < rhs_inner).astype(float).where(lhs_inner.notna() & rhs_inner.notna())
    rhs = rank(inner)
    out = (lhs < rhs).astype(float).where(lhs.notna() & rhs.notna()) * -1.0
    # Reach of each input through the nested windows; a gap inside it is not a verdict (#1463).
    # volume: adv20 + sum 22 + corr 10; vwap: corr 10.
    return out.where(observed_over((volume, 50), (vwap, 10)))
