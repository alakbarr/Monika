"""Kakushadze Alpha #93.

Formula (paper appendix): Ts_Rank(decay_linear(correlation(IndNeutralize(vwap, industry), adv81, 17), 20), 8) / rank(decay_linear(delta(0.524*close+0.476*vwap, 3), 16))
Source: Kakushadze (2015), "101 Formulaic Alphas", arXiv:1601.00991, eq. 93.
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

ALPHA_ID = "alpha101_093"

__alpha_meta__ = {
    "id": "alpha101_093",
    "nickname": "Kakushadze Alpha #93",
    "theme": ["volume"],
    "formula_latex": "Ts_Rank(decay_linear(correlation(IndNeutralize(vwap, industry), adv81, 17), 20), 8) / rank(decay_linear(delta(0.524*close+0.476*vwap, 3), 16))",
    "columns_required": ["close", "volume", "vwap"],
    "extras_required": [],
    "requires_sector": True,
    "universe": ["equity_us", "equity_in", "equity_kr"],
    "frequency": ["1D"],
    "decay_horizon": 5,
    "min_warmup_bars": 123,
    "notes": "Industry neutralization implemented via per-row sector group demean (panel['sector'] required). When sector tag is absent the registry rejects via SkipAlpha; the compute() also has a degraded global demean fallback. This is a partial approximation of the paper's IndClass.industry/subindustry/sector neutralization.",
    "direction": "positive_bullish",
    "requires_cross_section": True,
}


_ind_neutralize = industry_neutralize


def compute(panel: dict | pd.DataFrame) -> pd.DataFrame | pd.Series:
    """Compute the alpha on the OHLCV+ panel and return a wide DataFrame."""
    close = panel["close"]
    volume = panel["volume"]
    vwap = panel["vwap"]
    adv81 = ts_mean(volume, 81)

    # Helper aliases (local closures keep the file standalone & purity-safe).
    ind_neutralize = _ind_neutralize
    a = ts_rank(decay_linear(ts_corr(ind_neutralize(vwap, panel), adv81, 17), 20), 8)
    mix = close * 0.524434 + vwap * (1.0 - 0.524434)
    b = rank(decay_linear(delta(mix, 3), 16))
    out = safe_div(a, b)
    return out
