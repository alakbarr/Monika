"""Kakushadze Alpha #61.

Formula (paper appendix): rank(vwap - ts_min(vwap,16)) < rank(correlation(vwap, adv180, 18))
Source: Kakushadze (2015), "101 Formulaic Alphas", arXiv:1601.00991, eq. 61.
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

ALPHA_ID = "alpha101_061"

__alpha_meta__ = {
    "id": "alpha101_061",
    "nickname": "Kakushadze Alpha #61",
    "theme": ["volume"],
    "formula_latex": "rank(vwap - ts_min(vwap,16)) < rank(correlation(vwap, adv180, 18))",
    "columns_required": ["volume", "vwap", "close"],
    "extras_required": [],
    "requires_sector": False,
    "universe": ["equity_us", "equity_in", "equity_kr"],
    "frequency": ["1D"],
    "decay_horizon": 5,
    "min_warmup_bars": 197,
    "notes": "",
    "direction": "positive_bullish",
    "requires_cross_section": True,
}


def compute(panel: dict | pd.DataFrame) -> pd.DataFrame | pd.Series:
    """Compute the alpha on the OHLCV+ panel and return a wide DataFrame."""
    volume = panel["volume"]
    vwap = panel["vwap"]
    adv180 = ts_mean(volume, 180)

    # Helper aliases (local closures keep the file standalone & purity-safe).
    lhs = rank(vwap - ts_min(vwap, 16))
    rhs = rank(ts_corr(vwap, adv180, 18))
    out = (lhs < rhs).astype(float).where(lhs.notna() & rhs.notna())
    # Reach of each input through the nested windows; a gap inside it is not a verdict (#1463).
    # volume: adv180 + corr 18; vwap: corr 18.
    return out.where(observed_over((volume, 197), (vwap, 18)))
