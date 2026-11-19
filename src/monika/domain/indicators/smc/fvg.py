# ==============================================================================
# File: indicators/smc/fvg.py
# ==============================================================================

"""Canonical Fair Value Gap (FVG), Wick FVG, and Inverted FVG detection."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence

import numpy as np
import pandas as pd

from monika.domain.indicators.smc.models import (
    FVGData,
    InvertedFVGResult,
    _causal_atr_array,
    _search_ts,
    _slice_after_timestamp,
)

logger = logging.getLogger("TradingAgent.Structure")


def check_fvg_filled(
    ohlcv: pd.DataFrame,
    start_idx: int,
    gap_high: float,
    gap_low: float,
    direction: str,
) -> Optional[datetime]:
    """Check whether FVG reached 50% midpoint fill by subsequent candles."""
    gap_mid = (gap_high + gap_low) / 2.0
    n = len(ohlcv)
    if start_idx >= n:
        return None

    lows = np.asarray(ohlcv["low"], dtype=float)
    highs = np.asarray(ohlcv["high"], dtype=float)

    def _get_ts(idx: int) -> Optional[datetime]:
        raw = ohlcv["timestamp"].iloc[idx] if "timestamp" in ohlcv.columns else ohlcv.index.values[idx]
        ts = pd.to_datetime(raw, utc=True)
        return ts.to_pydatetime() if isinstance(ts, pd.Timestamp) else None

    if direction == "bullish":
        hits = np.flatnonzero(lows[start_idx:] <= gap_mid)
        if len(hits) > 0:
            return _get_ts(start_idx + int(hits[0]))
    else:
        hits = np.flatnonzero(highs[start_idx:] >= gap_mid)
        if len(hits) > 0:
            return _get_ts(start_idx + int(hits[0]))
    return None


def find_fvg(
    df: pd.DataFrame,
    symbol: str,
    timeframe: str,
    existing_fvgs: Optional[Sequence[Any]] = None,
    min_atr_factor: float = 0.3,
) -> list[FVGData]:
    """
    Detect Fair Value Gaps (FVG) from 3-candle imbalance patterns using causal True-Range ATR.
    An FVG is marked filled when price retraces into 50% of the gap.
    """
    zones: list[FVGData] = []
    n = len(df)
    if n < 3:
        return zones

    highs = np.asarray(df["high"], dtype=float)
    lows = np.asarray(df["low"], dtype=float)
    closes = np.asarray(df["close"], dtype=float) if "close" in df.columns else highs
    timestamps = [t.to_pydatetime() if hasattr(t, "to_pydatetime") else t for t in df.index]

    atr = _causal_atr_array(highs, lows, closes, period=14)

    if existing_fvgs:
        for item in existing_fvgs:
            g_high = float(item.gap_high)
            g_low = float(item.gap_low)
            direction = str(item.direction)
            formed_at = item.formed_at
            filled_at = item.filled_at
            if filled_at is None:
                start_idx = _search_ts(timestamps, formed_at, side="right")
                if start_idx < n:
                    gap_mid = (g_high + g_low) / 2.0
                    if direction == "bullish":
                        hits = np.flatnonzero(lows[start_idx:] <= gap_mid)
                        if len(hits) > 0:
                            filled_at = timestamps[start_idx + int(hits[0])]
                    else:
                        hits = np.flatnonzero(highs[start_idx:] >= gap_mid)
                        if len(hits) > 0:
                            filled_at = timestamps[start_idx + int(hits[0])]
            zones.append(
                FVGData(
                    symbol=symbol,
                    timeframe=timeframe,
                    gap_high=g_high,
                    gap_low=g_low,
                    direction=direction,
                    formed_at=formed_at,
                    filled_at=filled_at,
                )
            )

    from monika.core.native.rust_bridge import find_fvg_f64

    rust_fvg = find_fvg_f64(highs, lows, atr, min_atr_factor=min_atr_factor)
    if rust_fvg is not None:
        f_indices, f_types, f_gap_high, f_gap_low, f_filled = rust_fvg
        for k in range(len(f_indices)):
            form_idx = int(f_indices[k])
            dir_str = "bullish" if f_types[k] == 1 else "bearish"
            fill_idx = int(f_filled[k])
            f_at = timestamps[fill_idx] if fill_idx >= 0 else None
            zones.append(
                FVGData(
                    symbol=symbol,
                    timeframe=timeframe,
                    gap_high=float(f_gap_high[k]),
                    gap_low=float(f_gap_low[k]),
                    direction=dir_str,
                    formed_at=timestamps[form_idx],
                    filled_at=f_at,
                )
            )
        return zones

    for i in range(n - 2):
        candle_1_high = highs[i]
        candle_1_low = lows[i]
        candle_3_high = highs[i + 2]
        candle_3_low = lows[i + 2]
        formed_dt = timestamps[i + 2]
        current_atr = float(atr[i + 2]) if np.isfinite(atr[i + 2]) else 0.0

        if candle_3_low > candle_1_high:
            gap_low = float(candle_1_high)
            gap_high = float(candle_3_low)
            if (gap_high - gap_low) >= current_atr * min_atr_factor:
                gap_mid = (gap_high + gap_low) / 2.0
                hits = np.flatnonzero(lows[i + 3 :] <= gap_mid)
                filled_at = timestamps[i + 3 + int(hits[0])] if len(hits) > 0 else None
                zones.append(
                    FVGData(
                        symbol=symbol,
                        timeframe=timeframe,
                        gap_high=gap_high,
                        gap_low=gap_low,
                        direction="bullish",
                        formed_at=formed_dt,
                        filled_at=filled_at,
                    )
                )
        elif candle_3_high < candle_1_low:
            gap_high = float(candle_1_low)
            gap_low = float(candle_3_high)
            if (gap_high - gap_low) >= current_atr * min_atr_factor:
                gap_mid = (gap_high + gap_low) / 2.0
                hits = np.flatnonzero(highs[i + 3 :] >= gap_mid)
                filled_at = timestamps[i + 3 + int(hits[0])] if len(hits) > 0 else None
                zones.append(
                    FVGData(
                        symbol=symbol,
                        timeframe=timeframe,
                        gap_high=gap_high,
                        gap_low=gap_low,
                        direction="bearish",
                        formed_at=formed_dt,
                        filled_at=filled_at,
                    )
                )

    return zones


def find_wick_to_wick_fvg(df: pd.DataFrame, min_atr: float = 0.0, symbol: Optional[str] = None) -> List[Dict[str, Any]]:
    """
    Detect Implied / Wick-to-Wick Fair Value Gaps backed by the Rust C-ABI accelerator
    and canonical FVG detector geometry.
    """
    implied_fvgs: List[Dict[str, Any]] = []
    if df is None or len(df) < 3:
        return implied_fvgs

    pip_size = 0.0001
    if symbol:
        clean = symbol.upper().replace(".M", "").replace("/", "")
        if "JPY" in clean:
            pip_size = 0.01
        elif any(k in clean for k in ("XAU", "GOLD")):
            pip_size = 0.1
        elif any(k in clean for k in ("BTC", "ETH", "US30", "NAS100", "SPX500")):
            pip_size = 1.0

    from monika.core.native.rust_bridge import find_wick_fvg_f64

    if "high" in df.columns and "low" in df.columns:
        h_arr = df["high"].to_numpy(dtype=float)
        l_arr = df["low"].to_numpy(dtype=float)
        rust_res = find_wick_fvg_f64(h_arr, l_arr, min_atr=min_atr)
        if rust_res is not None:
            indices, types, gap_lows, gap_highs, midpoints = rust_res
            df_idx = df.index
            for k in range(len(indices)):
                idx_i = int(indices[k])
                g_low = float(gap_lows[k])
                g_high = float(gap_highs[k])
                implied_fvgs.append(
                    {
                        "type": "bullish_implied_fvg" if types[k] == 1 else "bearish_implied_fvg",
                        "gap_low": round(g_low, 5),
                        "gap_high": round(g_high, 5),
                        "midpoint": round(float(midpoints[k]), 5),
                        "time": str(df_idx[idx_i]),
                        "gap_size_pips": round((g_high - g_low) / pip_size, 2),
                    }
                )
            return implied_fvgs

    highs = np.asarray(df["high"], dtype=float)
    lows = np.asarray(df["low"], dtype=float)
    for i in range(2, len(df)):
        c1_high, c1_low = float(highs[i - 2]), float(lows[i - 2])
        c3_high, c3_low = float(highs[i]), float(lows[i])

        if c3_low > c1_high:
            gap_size = c3_low - c1_high
            if min_atr <= 0 or gap_size >= min_atr * 0.2:
                implied_fvgs.append(
                    {
                        "type": "bullish_implied_fvg",
                        "gap_low": round(c1_high, 5),
                        "gap_high": round(c3_low, 5),
                        "midpoint": round((c1_high + c3_low) / 2.0, 5),
                        "time": str(df.index[i]),
                        "gap_size_pips": round(gap_size / pip_size, 2),
                    }
                )
        elif c3_high < c1_low:
            gap_size = c1_low - c3_high
            if min_atr <= 0 or gap_size >= min_atr * 0.2:
                implied_fvgs.append(
                    {
                        "type": "bearish_implied_fvg",
                        "gap_low": round(c3_high, 5),
                        "gap_high": round(c1_low, 5),
                        "midpoint": round((c1_low + c3_high) / 2.0, 5),
                        "time": str(df.index[i]),
                        "gap_size_pips": round(gap_size / pip_size, 2),
                    }
                )
    return implied_fvgs


def detect_inverted_fvg(df: pd.DataFrame, fvg_zones: List[Any]) -> List[InvertedFVGResult]:
    """
    Identify Inverted Fair Value Gaps (IFVG) strictly after FVG formation time.
    Uses causal UTC timezone slicing (fails closed to empty slice on invalid timestamps).
    """
    ifvgs: List[InvertedFVGResult] = []
    if df is None or df.empty or not fvg_zones:
        return ifvgs

    last_close = float(df["close"].iloc[-1])

    for fvg in fvg_zones:
        fvg_type = str(
            getattr(fvg, "type", "")
            or getattr(fvg, "direction", "")
            or (fvg.get("type") or fvg.get("direction") if isinstance(fvg, dict) else "")
            or ""
        )
        price_low = float(
            getattr(fvg, "price_low", 0.0)
            or getattr(fvg, "gap_low", 0.0)
            or (fvg.get("price_low") or fvg.get("gap_low", 0.0) if isinstance(fvg, dict) else 0.0)
            or 0.0
        )
        price_high = float(
            getattr(fvg, "price_high", 0.0)
            or getattr(fvg, "gap_high", 0.0)
            or (fvg.get("price_high") or fvg.get("gap_high", 0.0) if isinstance(fvg, dict) else 0.0)
            or 0.0
        )
        fvg_time = str(
            getattr(fvg, "time", "")
            or getattr(fvg, "formed_at", "")
            or getattr(fvg, "timestamp", "")
            or (fvg.get("time") or fvg.get("formed_at") or fvg.get("timestamp", "") if isinstance(fvg, dict) else "")
            or ""
        )

        if not price_low or not price_high or price_high <= price_low:
            continue

        midpoint = round((price_low + price_high) / 2.0, 5)
        df_after_fvg = _slice_after_timestamp(df, fvg_time) if fvg_time else df
        if df_after_fvg.empty:
            continue

        close_arr = np.asarray(df_after_fvg["close"], dtype=float)

        if "bull" in fvg_type.lower():
            match_idx = np.where(close_arr < price_low)[0]
            if len(match_idx) > 0:
                first_broken_idx = int(match_idx[0])
                inv_time = str(df_after_fvg.index[first_broken_idx])
                retest_slice = df_after_fvg["high"].iloc[first_broken_idx : first_broken_idx + 6]
                retested = bool(len(retest_slice) > 0 and retest_slice.max() >= price_low and last_close <= price_high)
                ifvgs.append(
                    InvertedFVGResult(
                        ifvg_detected=True,
                        direction="BEARISH_RESISTANCE",
                        price_low=round(price_low, 5),
                        price_high=round(price_high, 5),
                        midpoint=midpoint,
                        original_fvg_type="bullish",
                        original_fvg_time=fvg_time,
                        inverted_at=inv_time,
                        retested=retested,
                        strength=1.3 if retested else 1.0,
                    )
                )
        elif "bear" in fvg_type.lower():
            match_idx = np.where(close_arr > price_high)[0]
            if len(match_idx) > 0:
                first_broken_idx = int(match_idx[0])
                inv_time = str(df_after_fvg.index[first_broken_idx])
                retest_slice = df_after_fvg["low"].iloc[first_broken_idx : first_broken_idx + 6]
                retested = bool(len(retest_slice) > 0 and retest_slice.min() <= price_high and last_close >= price_low)
                ifvgs.append(
                    InvertedFVGResult(
                        ifvg_detected=True,
                        direction="BULLISH_SUPPORT",
                        price_low=round(price_low, 5),
                        price_high=round(price_high, 5),
                        midpoint=midpoint,
                        original_fvg_type="bearish",
                        original_fvg_time=fvg_time,
                        inverted_at=inv_time,
                        retested=retested,
                        strength=1.3 if retested else 1.0,
                    )
                )

    return ifvgs
