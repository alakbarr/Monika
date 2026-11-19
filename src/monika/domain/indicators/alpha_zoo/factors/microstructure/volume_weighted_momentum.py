"""Microstructure Volume Weighted Momentum Alpha.

Formula: VWAP(5) / VWAP(14) - 1.0
"""

from __future__ import annotations

import pandas as pd

from monika.domain.indicators.factor_primitives import safe_div, ts_sum

__alpha_meta__ = {
    "id": "microstructure_volume_weighted_momentum",
    "name": "microstructure_volume_weighted_momentum",
    "nickname": "Volume-Weighted Momentum Surge",
    "category": "momentum",
    "theme": ["momentum"],
    "formula_latex": r"\frac{\text{SMA}(C \times \text{Vol}, 5)}{\text{SMA}(\text{Vol}, 5)} / \frac{\text{SMA}(C \times \text{Vol}, 14)}{\text{SMA}(\text{Vol}, 14)} - 1",
    "columns_required": ["close", "volume"],
    "lookback": 14,
    "min_warmup_bars": 14,
    "decay_horizon": 5,
    "direction": "positive_bullish",
    "requires_cross_section": False,
    "description": "VWAP crossover divergence measuring short-term volume-weighted velocity relative to medium-term baseline.",
}


def compute(panel: dict | pd.DataFrame) -> pd.DataFrame | pd.Series:
    """Compute Volume Weighted Momentum for both Series and multi-asset DataFrames."""
    cl = panel["close"]
    vol = panel["volume"]
    pv = cl * vol
    vwap_fast = safe_div(ts_sum(pv, 5), ts_sum(vol, 5))
    vwap_slow = safe_div(ts_sum(pv, 14), ts_sum(vol, 14))
    return safe_div(vwap_fast - vwap_slow, vwap_slow)
