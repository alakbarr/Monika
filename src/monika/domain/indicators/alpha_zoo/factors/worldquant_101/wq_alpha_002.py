"""Kakushadze Alpha #2.

Formula (paper appendix): -1 * correlation(rank(delta(log(volume), 2)), rank(((close-open)/open)), 6)
Source: Kakushadze (2015), "101 Formulaic Alphas", arXiv:1601.00991, eq. 2.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from monika.domain.indicators.factor_primitives import (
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

ALPHA_ID = "alpha101_002"

__alpha_meta__ = {
    "id": "alpha101_002",
    "nickname": "Kakushadze Alpha #2",
    "theme": ["volume", "reversal"],
    "formula_latex": "-1 * correlation(rank(delta(log(volume), 2)), rank(((close-open)/open)), 6)",
    "columns_required": ["open", "close", "volume"],
    "extras_required": [],
    "requires_sector": False,
    "universe": ["equity_us", "equity_in", "equity_kr"],
    "frequency": ["1D"],
    "decay_horizon": 5,
    "min_warmup_bars": 10,
    "notes": "",
    "direction": "positive_bullish",
    "requires_cross_section": True,
}


def compute(panel: dict | pd.DataFrame) -> pd.DataFrame | pd.Series:
    """Compute the alpha on the OHLCV+ panel and return a wide DataFrame."""
    close = panel["close"]
    open_ = panel["open"]
    volume = panel["volume"]

    # Helper aliases (local closures keep the file standalone & purity-safe).
    vol_safe = np.maximum(volume, 1e-8)
    log_vol = np.log(vol_safe)
    ret_open = safe_div(close - open_, open_)
    out = -1.0 * ts_corr(rank(delta(log_vol, 2)), rank(ret_open), 6)
    return out
