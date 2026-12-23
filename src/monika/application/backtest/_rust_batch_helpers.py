"""Rust-accelerated batch trade outcome evaluation and multi-asset bar alignment helpers (D14)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import numpy as np

from monika.core.native.rust_bridge import align_multi_asset_i64, sim_batch_trade_outcomes_f64


def align_multi_asset_bars_rust(
    ts_series: Sequence[Sequence[int] | np.ndarray],
) -> tuple[np.ndarray, np.ndarray] | None:
    """K-way merge sorted int64 timestamps into `(union_grid, idx_map)` via Rust `align_multi_asset_i64`."""
    if not ts_series:
        return None
    arrays = [np.asarray(ts, dtype=np.int64) for ts in ts_series]
    return align_multi_asset_i64(arrays)


def batch_evaluate_outcomes_rust(
    *,
    directions: Sequence[int] | np.ndarray,
    signal_bar_indices: Sequence[int] | np.ndarray,
    entry_prices: Sequence[float] | np.ndarray,
    stop_losses: Sequence[float] | np.ndarray,
    take_profits: Sequence[float] | np.ndarray,
    opens: Sequence[float] | np.ndarray,
    highs: Sequence[float] | np.ndarray,
    lows: Sequence[float] | np.ndarray,
    closes: Sequence[float] | np.ndarray,
    timestamps: Sequence[int] | np.ndarray,
    slippage_cost: float = 0.0,
    max_hold_bars: int = 0,
) -> list[dict[str, Any]] | None:
    """Run batch zero-lookahead forward intra-bar outcome simulation via Rust `sim_batch_trade_outcomes_f64`."""
    dirs = np.asarray(directions, dtype=np.int64)
    if dirs.size == 0:
        return []
    return sim_batch_trade_outcomes_f64(
        dirs,
        np.asarray(signal_bar_indices, dtype=np.int64),
        np.asarray(entry_prices, dtype=np.float64),
        np.asarray(stop_losses, dtype=np.float64),
        np.asarray(take_profits, dtype=np.float64),
        np.asarray(opens, dtype=np.float64),
        np.asarray(highs, dtype=np.float64),
        np.asarray(lows, dtype=np.float64),
        np.asarray(closes, dtype=np.float64),
        np.asarray(timestamps, dtype=np.int64),
        slippage_cost=float(slippage_cost),
        max_hold_bars=int(max_hold_bars),
    )
