"""Kakushadze Alpha #89.

Formula (paper appendix): Ts_Rank(decay_linear(correlation(low, adv10, 7), 6), 4) - Ts_Rank(decay_linear(delta(IndNeutralize(vwap, industry),3),10),15)
Source: Kakushadze (2015), "101 Formulaic Alphas", arXiv:1601.00991, eq. 89.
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

ALPHA_ID = "alpha101_089"

__alpha_meta__ = {
    "id": "alpha101_089",
    "nickname": "Kakushadze Alpha #89",
    "theme": ["volume", "momentum"],
    "formula_latex": "Ts_Rank(decay_linear(correlation(low, adv10, 7), 6), 4) - Ts_Rank(decay_linear(delta(IndNeutralize(vwap, industry),3),10),15)",
    "columns_required": ["low", "volume", "vwap", "close"],
    "extras_required": [],
    "requires_sector": True,
    "universe": ["equity_us", "equity_in", "equity_kr"],
    "frequency": ["1D"],
    "decay_horizon": 5,
    "min_warmup_bars": 30,
    "notes": "Industry neutralization implemented via per-row sector group demean (panel['sector'] required). When sector tag is absent the registry rejects via SkipAlpha; the compute() also has a degraded global demean fallback. This is a partial approximation of the paper's IndClass.industry/subindustry/sector neutralization.",
    "direction": "positive_bullish",
    "requires_cross_section": False,
}


_ind_neutralize = industry_neutralize


def compute(panel: dict | pd.DataFrame) -> pd.DataFrame | pd.Series:
    """Compute the alpha on the OHLCV+ panel and return a wide DataFrame."""
    low = panel["low"]
    volume = panel["volume"]
    vwap = panel["vwap"]
    adv10 = ts_mean(volume, 10)

    # Helper aliases (local closures keep the file standalone & purity-safe).
    ind_neutralize = _ind_neutralize
    mix = low * 0.967285 + low * (1.0 - 0.967285)
    a = ts_rank(decay_linear(ts_corr(mix, adv10, 7), 6), 4)
    b = ts_rank(decay_linear(delta(ind_neutralize(vwap, panel), 3), 10), 15)
    out = a - b
    return out
