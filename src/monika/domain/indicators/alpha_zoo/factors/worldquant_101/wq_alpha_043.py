"""Kakushadze Alpha #43.

Formula (paper appendix): ts_rank(volume/adv20,20) * ts_rank(-1*delta(close,7),8)
Source: Kakushadze (2015), "101 Formulaic Alphas", arXiv:1601.00991, eq. 43.
"""

from __future__ import annotations


import pandas as pd

from monika.domain.indicators.factor_primitives import (
    delta,
    safe_div,
    ts_mean,
    ts_rank,
)

ALPHA_ID = "alpha101_043"

__alpha_meta__ = {
    "id": "alpha101_043",
    "nickname": "Kakushadze Alpha #43",
    "theme": ["volume", "momentum"],
    "formula_latex": "ts_rank(volume/adv20,20) * ts_rank(-1*delta(close,7),8)",
    "columns_required": ["close", "volume"],
    "extras_required": [],
    "requires_sector": False,
    "universe": ["equity_us", "equity_in", "equity_kr"],
    "frequency": ["1D"],
    "decay_horizon": 5,
    "min_warmup_bars": 39,
    "notes": "",
    "direction": "positive_bullish",
    "requires_cross_section": False,
}


def compute(panel: dict | pd.DataFrame) -> pd.DataFrame | pd.Series:
    """Compute the alpha on the OHLCV+ panel and return a wide DataFrame."""
    close = panel["close"]
    volume = panel["volume"]
    adv20 = ts_mean(volume, 20)

    # Helper aliases (local closures keep the file standalone & purity-safe).
    out = ts_rank(safe_div(volume, adv20), 20) * ts_rank(-1.0 * delta(close, 7), 8)
    return out
