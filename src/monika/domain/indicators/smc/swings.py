# ==============================================================================
# File: indicators/smc/swings.py
# ==============================================================================

"""Canonical Swing Points and Support/Resistance Zone detection."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Optional

import numpy as np
import pandas as pd

from monika.domain.indicators.smc.models import _resolve_reference_time

logger = logging.getLogger("TradingAgent.Structure")


def find_swings(df: pd.DataFrame, swing_window: int = 5) -> tuple[pd.DataFrame, pd.DataFrame]:
    """
    Detect swing high/low points using a symmetric fractal window (n-candle comparison).
    Every swing includes `confirmed_at` = timestamps[i + n] so downstream consumers enforce causality.
    """
    n = max(1, swing_window)
    columns = ["timestamp", "price", "confirmed_at", "confirmation_lag_bars"]
    if len(df) < 2 * n + 1:
        return pd.DataFrame(columns=columns), pd.DataFrame(columns=columns)

    highs_idx: list[dict[str, Any]] = []
    lows_idx: list[dict[str, Any]] = []

    prices_high = np.asarray(df["high"], dtype=float)
    prices_low = np.asarray(df["low"], dtype=float)
    timestamps = list(df.index)
    total_len = len(df)

    from monika.core.native.rust_bridge import find_swings_f64

    fast_swings = find_swings_f64(prices_high, prices_low, n)
    if fast_swings is not None:
        sh_idx, sl_idx = fast_swings
        highs_idx = [
            {
                "timestamp": timestamps[i],
                "price": float(prices_high[i]),
                "confirmed_at": timestamps[i + n],
                "confirmation_lag_bars": n,
            }
            for i in sh_idx
        ]
        lows_idx = [
            {
                "timestamp": timestamps[i],
                "price": float(prices_low[i]),
                "confirmed_at": timestamps[i + n],
                "confirmation_lag_bars": n,
            }
            for i in sl_idx
        ]
        swing_highs = pd.DataFrame(highs_idx) if highs_idx else pd.DataFrame(columns=columns)
        swing_lows = pd.DataFrame(lows_idx) if lows_idx else pd.DataFrame(columns=columns)
        return swing_highs, swing_lows

    for i in range(n, total_len - n):
        if prices_high[i] <= prices_high[i - 1] and prices_low[i] >= prices_low[i - 1]:
            continue

        h_val = prices_high[i]
        l_val = prices_low[i]

        max_surrounding_h = max(prices_high[i - n : i].max(), prices_high[i + 1 : i + n + 1].max())
        if h_val > max_surrounding_h:
            highs_idx.append(
                {
                    "timestamp": timestamps[i],
                    "price": float(h_val),
                    "confirmed_at": timestamps[i + n],
                    "confirmation_lag_bars": n,
                }
            )

        min_surrounding_l = min(prices_low[i - n : i].min(), prices_low[i + 1 : i + n + 1].min())
        if l_val < min_surrounding_l:
            lows_idx.append(
                {
                    "timestamp": timestamps[i],
                    "price": float(l_val),
                    "confirmed_at": timestamps[i + n],
                    "confirmation_lag_bars": n,
                }
            )

    swing_highs = pd.DataFrame(highs_idx) if highs_idx else pd.DataFrame(columns=columns)
    swing_lows = pd.DataFrame(lows_idx) if lows_idx else pd.DataFrame(columns=columns)
    return swing_highs, swing_lows


def find_sr_zones(
    swing_highs: pd.DataFrame,
    swing_lows: pd.DataFrame,
    df: pd.DataFrame,
    tolerance: float = 0.002,
    min_touches: int = 2,
    as_of: Optional[datetime] = None,
) -> list[dict[str, Any]]:
    """
    Cluster nearby swing points into S/R zones using deterministic recency weighting
    anchored to `as_of` (or last candle timestamp, never wall-clock time).
    """
    all_points: list[tuple[float, Any]] = []
    if not swing_highs.empty and "price" in swing_highs.columns:
        for p, t in zip(swing_highs["price"].to_numpy(dtype=float), swing_highs["timestamp"].tolist()):
            all_points.append((float(p), t))
    if not swing_lows.empty and "price" in swing_lows.columns:
        for p, t in zip(swing_lows["price"].to_numpy(dtype=float), swing_lows["timestamp"].tolist()):
            all_points.append((float(p), t))

    if not all_points:
        return []

    ref_now = _resolve_reference_time(df, as_of=as_of)
    if ref_now == datetime(1970, 1, 1, tzinfo=timezone.utc):
        # Derive reference time deterministically from latest swing timestamp if df is empty
        point_dts = [
            (t.replace(tzinfo=timezone.utc) if getattr(t, "tzinfo", None) is None else t) for _, t in all_points
        ]
        ref_now = max(point_dts)

    from monika.core.native.rust_bridge import find_sr_zones_f64

    prices = [p for p, _ in all_points]
    epoch_ts = [
        (t.replace(tzinfo=timezone.utc).timestamp() if getattr(t, "tzinfo", None) is None else t.timestamp())
        for _, t in all_points
    ]
    rust_sr = find_sr_zones_f64(prices, epoch_ts, tolerance=tolerance, min_touches=min_touches)
    if rust_sr is not None:
        p_high, p_low, touches, last_ts = rust_sr
        zones = []
        for k in range(len(p_high)):
            last_touch_ts = datetime.fromtimestamp(float(last_ts[k]), tz=timezone.utc)
            recency_hours = max(0.0, (ref_now - last_touch_ts).total_seconds() / 3600.0)
            recency_factor = max(0.3, min(1.0, 1.0 - (recency_hours / (30.0 * 24.0))))
            zones.append(
                {
                    "price_high": float(p_high[k]),
                    "price_low": float(p_low[k]),
                    "strength": round(int(touches[k]) * recency_factor, 2),
                    "touches": int(touches[k]),
                    "last_touched": last_touch_ts,
                }
            )
        return zones

    all_points.sort(key=lambda x: x[0])
    zones = []
    used = [False] * len(all_points)

    for i in range(len(all_points)):
        if used[i]:
            continue
        price_i, ts_i = all_points[i]
        cluster = [(price_i, ts_i)]
        used[i] = True
        for j in range(i + 1, len(all_points)):
            if used[j]:
                continue
            price_j, ts_j = all_points[j]
            if abs(price_j - price_i) / max(1e-8, abs(price_i)) <= tolerance:
                cluster.append((price_j, ts_j))
                used[j] = True
            else:
                break

        if len(cluster) >= min_touches:
            cluster_prices = [p for p, _ in cluster]
            cluster_times = [t for _, t in cluster]
            last_touch_ts = max(cluster_times)
            last_touch_aware = (
                last_touch_ts.replace(tzinfo=timezone.utc)
                if getattr(last_touch_ts, "tzinfo", None) is None
                else last_touch_ts
            )
            recency_hours = max(0.0, (ref_now - last_touch_aware).total_seconds() / 3600.0)
            recency_factor = max(0.3, min(1.0, 1.0 - (recency_hours / (30.0 * 24.0))))
            zones.append(
                {
                    "price_high": max(cluster_prices),
                    "price_low": min(cluster_prices),
                    "strength": round(len(cluster) * recency_factor, 2),
                    "touches": len(cluster),
                    "last_touched": last_touch_ts,
                }
            )
    return zones
