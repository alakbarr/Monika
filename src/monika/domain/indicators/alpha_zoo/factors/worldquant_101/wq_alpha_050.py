"""Kakushadze Alpha #50.

Formula (paper appendix): -1 * ts_max(rank(correlation(rank(volume), rank(vwap), 5)), 5)
Source: Kakushadze (2015), "101 Formulaic Alphas", arXiv:1601.00991, eq. 50.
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

ALPHA_ID = "alpha101_050"

__alpha_meta__ = {
    "id": "alpha101_050",
    "nickname": "Kakushadze Alpha #50",
    "theme": ["volume"],
    "formula_latex": "-1 * ts_max(rank(correlation(rank(volume), rank(vwap), 5)), 5)",
    "columns_required": ["volume", "vwap", "close"],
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
    volume = panel["volume"]
    vwap = panel["vwap"]

    # Helper aliases (local closures keep the file standalone & purity-safe).
    out = -1.0 * ts_max(rank(ts_corr(rank(volume), rank(vwap), 5)), 5)
    return out
