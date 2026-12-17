# ==============================================================================
# File: application/services/workspace_chart/serializer.py
# ==============================================================================

"""Timestamp extraction, Lightweight-Charts JSON serialization, and confluence summary."""

from __future__ import annotations

from datetime import datetime, timezone
import logging
from typing import Any

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)


def _extract_unix_timestamps(df: pd.DataFrame) -> list[int]:
    """Extract integer UTC unix timestamps from DataFrame index or timestamp column."""
    if isinstance(df.index, pd.DatetimeIndex):
        return [int(ts.timestamp()) for ts in df.index]

    for col in ("timestamp", "time", "date", "Date", "Timestamp", "Time"):
        if col in df.columns:
            series = df[col]
            sample = series.iloc[0] if len(series) > 0 else None
            if isinstance(sample, (int, float, np.integer, np.floating)):
                if float(sample) > 1e11:
                    return [int(float(v) // 1000) for v in series]
                return [int(float(v)) for v in series]
            try:
                dt_series = pd.to_datetime(series, utc=True)
                return [int(ts.timestamp()) for ts in dt_series]
            except Exception as exc:
                logger.debug("Pandas timestamp conversion fallback for column %s: %s", col, exc)

    now_ts = int(datetime.now(timezone.utc).timestamp())
    step = 3600
    start = now_ts - (len(df) * step)
    return [start + (i * step) for i in range(len(df))]


def pack_series(
    s: pd.Series,
    n_total: int,
    slice_start: int,
    slice_len: int,
    target_idx: pd.Index,
    target_ts: list[int],
) -> list[dict[str, Any]]:
    """Serialize finite tail values of an indicator Series into chart time-value points."""
    if s is None or len(s) == 0:
        return []
    if len(s) == n_total:
        arr = s.to_numpy(dtype=np.float64, na_value=np.nan)
        if slice_len < n_total:
            arr = arr[slice_start:]
        return [{"time": t, "value": round(float(v), 6)} for t, v in zip(target_ts, arr) if np.isfinite(v)]
    pts: list[dict[str, Any]] = []
    for t, idx in zip(target_ts, target_idx):
        v = s.get(idx)
        if v is not None and pd.notna(v) and np.isfinite(v):
            pts.append({"time": t, "value": round(float(v), 6)})
    return pts


def summarize_overall(summary_dict: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Compute directional alignment ratio and confluence adjustment from workspace indicator summary."""
    bullish_count = sum(1 for item in summary_dict.values() if item.get("signal") == "bullish")
    bearish_count = sum(1 for item in summary_dict.values() if item.get("signal") == "bearish")
    neutral_count = sum(1 for item in summary_dict.values() if item.get("signal") == "neutral")
    total_directional = bullish_count + bearish_count
    alignment_ratio = round(max(bullish_count, bearish_count) / total_directional, 4) if total_directional > 0 else 0.0

    if bullish_count > bearish_count:
        bias = "bullish"
    elif bearish_count > bullish_count:
        bias = "bearish"
    else:
        bias = "neutral"

    if alignment_ratio >= 0.75 and total_directional >= 3:
        confluence_adj = 2
    elif alignment_ratio >= 0.60:
        confluence_adj = 1
    else:
        confluence_adj = 0

    return {
        "bullish_count": bullish_count,
        "bearish_count": bearish_count,
        "neutral_count": neutral_count,
        "total_directional": total_directional,
        "bias": bias,
        "alignment_ratio": alignment_ratio,
        "alignment_pct": round(alignment_ratio * 100.0, 1),
        "confluence_adjustment": confluence_adj,
    }
