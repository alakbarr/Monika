"""Kakushadze Alpha #87.

Formula (paper appendix): max(rank(decay_linear(delta(0.37*close+0.63*vwap, 2), 3)), Ts_Rank(decay_linear(abs(correlation(IndNeutralize(adv81, industry), close, 13)), 5), 14)) * -1
Source: Kakushadze (2015), "101 Formulaic Alphas", arXiv:1601.00991, eq. 87.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from monika.domain.indicators.factor_primitives import (
    industry_neutralize,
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

ALPHA_ID = "alpha101_087"

__alpha_meta__ = {
    "id": "alpha101_087",
    "nickname": "Kakushadze Alpha #87",
    "theme": ["momentum"],
    "formula_latex": "max(rank(decay_linear(delta(0.37*close+0.63*vwap, 2), 3)), Ts_Rank(decay_linear(abs(correlation(IndNeutralize(adv81, industry), close, 13)), 5), 14)) * -1",
    "columns_required": ["close", "vwap", "volume"],
    "extras_required": [],
    "requires_sector": True,
    "universe": ["equity_us", "equity_in", "equity_kr"],
    "frequency": ["1D"],
    "decay_horizon": 5,
    "min_warmup_bars": 110,
    "notes": "Industry neutralization implemented via per-row sector group demean (panel['sector'] required). When sector tag is absent the registry rejects via SkipAlpha; the compute() also has a degraded global demean fallback. This is a partial approximation of the paper's IndClass.industry/subindustry/sector neutralization.",
    "direction": "positive_bullish",
    "requires_cross_section": True,
}


_ind_neutralize = industry_neutralize


def compute(panel: dict | pd.DataFrame) -> pd.DataFrame | pd.Series:
    """Compute the alpha on the OHLCV+ panel and return a wide DataFrame."""
    close = panel["close"]
    vwap = panel["vwap"]
    volume = panel["volume"]
    adv81 = ts_mean(volume, 81)

    # Helper aliases (local closures keep the file standalone & purity-safe).
    ind_neutralize = _ind_neutralize
    mix = close * 0.369701 + vwap * (1.0 - 0.369701)
    a = rank(decay_linear(delta(mix, 2), 3))
    b = ts_rank(decay_linear(ts_corr(ind_neutralize(adv81, panel), close, 13).abs(), 5), 14)
    # np.fmax returns the other side when one is missing; mask where a gap sits
    # inside an input's reach (#1463). A side that is undefined on complete data (a
    # constant window's correlation) keeps the other side, as before (#1452).
    # volume: adv81 + corr 13 + decay 5 + ts_rank 14; close: corr 13 + decay 5 + ts_rank 14; vwap: delta 2 + decay 3.
    arr_a = a.to_numpy(dtype=np.float64, na_value=np.nan)
    arr_b = b.to_numpy(dtype=np.float64, na_value=np.nan)
    out = pd.DataFrame(np.fmax(arr_a, arr_b), index=close.index, columns=close.columns) * -1.0
    return out.where(observed_over((volume, 110), (close, 30), (vwap, 5)))
