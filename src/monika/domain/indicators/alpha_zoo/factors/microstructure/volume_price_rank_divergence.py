"""Microstructure Volume Price Rank Divergence Alpha.

Formula: -ts_corr(ts_rank(delta(ln(Vol)), 6), ts_rank((C - O) / O, 6), 6)
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from monika.domain.indicators.factor_primitives import delta, safe_div, ts_corr, ts_rank

__alpha_meta__ = {
    "id": "microstructure_volume_price_rank_divergence",
    "name": "microstructure_volume_price_rank_divergence",
    "nickname": "Volume-Price Rank Divergence Correlation",
    "category": "microstructure",
    "theme": ["microstructure"],
    "formula_latex": r"-\text{ts\_corr}(\text{ts\_rank}(\Delta \ln(\text{Vol}), 6), \text{ts\_rank}(\frac{C-O}{O}, 6), 6)",
    "columns_required": ["close", "open", "volume"],
    "lookback": 12,
    "min_warmup_bars": 12,
    "decay_horizon": 3,
    "direction": "positive_bullish",
    "requires_cross_section": False,
    "description": "Identifies volume-price divergence: unbacked price advances forecast mean-reverting retracements.",
}


def compute(panel: dict | pd.DataFrame) -> pd.DataFrame | pd.Series:
    """Compute Volume Price Rank Divergence without infinities or look-ahead."""
    cl = panel["close"]
    op = panel["open"]
    vol = panel["volume"]

    safe_vol = vol.where(vol > 0)
    delta_log_vol = delta(np.log(safe_vol), 1)
    intraday_ret = safe_div(cl - op, op)

    r_vol = ts_rank(delta_log_vol, 6)
    r_ret = ts_rank(intraday_ret, 6)
    corr = ts_corr(r_vol, r_ret, 6)
    return -1.0 * corr
