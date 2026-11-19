# ==============================================================================
# File: indicators/smc/structure_breaks.py
# ==============================================================================

"""Causal Liquidity Zones, Structure Breaks (BOS/CHoCH), and MarketStructureAnalyzer."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Optional, Sequence

import numpy as np
import pandas as pd

from monika.domain.indicators.smc.fvg import check_fvg_filled, find_fvg
from monika.domain.indicators.smc.models import (
    FVGData,
    LiquidityZoneData,
    OrderBlockData,
    StructureBreakData,
    _causal_atr_array,
    _resolve_reference_time,
    _search_ts,
)
from monika.domain.indicators.smc.order_blocks import find_order_blocks
from monika.domain.indicators.smc.swings import find_sr_zones, find_swings

logger = logging.getLogger("TradingAgent.Structure")


def find_liquidity_zones(
    swing_highs: pd.DataFrame,
    swing_lows: pd.DataFrame,
    symbol: str,
    timeframe: str,
    df: pd.DataFrame,
    as_of: Optional[datetime] = None,
) -> list[LiquidityZoneData]:
    """
    Identify unswept liquidity pools anchored at structural swing extremes
    with per-bar causal ATR buffer (zero look-ahead, deterministic reference time).
    """
    zones: list[LiquidityZoneData] = []
    ref_time = _resolve_reference_time(df, as_of=as_of)

    if len(df) == 0:
        if not swing_highs.empty and "price" in swing_highs.columns:
            for p in swing_highs["price"].to_numpy(dtype=float):
                price = float(p)
                zones.append(
                    LiquidityZoneData(
                        symbol=symbol,
                        timeframe=timeframe,
                        zone_high=round(price + price * 0.001, 5),
                        zone_low=price,
                        type="above_swing_high",
                        identified_at=ref_time,
                    )
                )
        if not swing_lows.empty and "price" in swing_lows.columns:
            for p in swing_lows["price"].to_numpy(dtype=float):
                price = float(p)
                zones.append(
                    LiquidityZoneData(
                        symbol=symbol,
                        timeframe=timeframe,
                        zone_high=price,
                        zone_low=round(price - price * 0.001, 5),
                        type="below_swing_low",
                        identified_at=ref_time,
                    )
                )
        return zones[-10:]

    highs = np.asarray(df["high"], dtype=float)
    lows = np.asarray(df["low"], dtype=float)
    closes = np.asarray(df["close"], dtype=float) if "close" in df.columns else highs
    timestamps = [t.to_pydatetime() if hasattr(t, "to_pydatetime") else t for t in df.index]

    atr_arr = _causal_atr_array(highs, lows, closes, period=14)
    n = len(highs)

    if not swing_highs.empty and "price" in swing_highs.columns:
        sh_prices = swing_highs["price"].to_numpy(dtype=float)
        sh_timestamps = swing_highs["timestamp"].tolist()
        for ts, price_val in zip(sh_timestamps, sh_prices):
            price = float(price_val)
            idx = _search_ts(timestamps, ts, side="right")
            bar_i = max(0, min(n - 1, idx - 1))
            local_atr = float(atr_arr[bar_i]) if len(atr_arr) > 0 and np.isfinite(atr_arr[bar_i]) else 0.0
            buffer = (local_atr * 0.15) if local_atr > 0 else (price * 0.001)
            if idx >= n or float(highs[idx:].max()) <= price:
                zones.append(
                    LiquidityZoneData(
                        symbol=symbol,
                        timeframe=timeframe,
                        zone_high=round(price + buffer, 5),
                        zone_low=price,
                        type="above_swing_high",
                        identified_at=timestamps[bar_i] if timestamps else ref_time,
                    )
                )

    if not swing_lows.empty and "price" in swing_lows.columns:
        sl_prices = swing_lows["price"].to_numpy(dtype=float)
        sl_timestamps = swing_lows["timestamp"].tolist()
        for ts, price_val in zip(sl_timestamps, sl_prices):
            price = float(price_val)
            idx = _search_ts(timestamps, ts, side="right")
            bar_i = max(0, min(n - 1, idx - 1))
            local_atr = float(atr_arr[bar_i]) if len(atr_arr) > 0 and np.isfinite(atr_arr[bar_i]) else 0.0
            buffer = (local_atr * 0.15) if local_atr > 0 else (price * 0.001)
            if idx >= n or float(lows[idx:].min()) >= price:
                zones.append(
                    LiquidityZoneData(
                        symbol=symbol,
                        timeframe=timeframe,
                        zone_high=price,
                        zone_low=round(price - buffer, 5),
                        type="below_swing_low",
                        identified_at=timestamps[bar_i] if timestamps else ref_time,
                    )
                )

    return zones[-10:]


def detect_structure_breaks(
    df: pd.DataFrame,
    swing_highs: pd.DataFrame,
    swing_lows: pd.DataFrame,
    symbol: str,
    timeframe: str,
) -> list[StructureBreakData]:
    """
    Detect BOS and CHoCH with candle-close confirmation strictly within the causal span
    [prior_swing .. current_swing] (no forward scanning past current_swing).
    """
    breaks: list[StructureBreakData] = []
    swings: list[tuple[Any, float, str]] = []
    if not swing_highs.empty and "timestamp" in swing_highs.columns:
        for t, p in zip(swing_highs["timestamp"].tolist(), swing_highs["price"].to_numpy(dtype=float)):
            swings.append((t, float(p), "high"))
    if not swing_lows.empty and "timestamp" in swing_lows.columns:
        for t, p in zip(swing_lows["timestamp"].tolist(), swing_lows["price"].to_numpy(dtype=float)):
            swings.append((t, float(p), "low"))

    if not swings or df is None or df.empty:
        return []

    swings.sort(key=lambda x: x[0])
    closes = np.asarray(df["close"], dtype=float)
    timestamps = [t.to_pydatetime() if hasattr(t, "to_pydatetime") else t for t in df.index]

    from monika.core.native.rust_bridge import detect_structure_breaks_f64

    s_indices = [_search_ts(timestamps, t, side="left") for t, _, _ in swings]
    s_prices = [p for _, p, _ in swings]
    s_types = [1 if typ == "high" else 2 for _, _, typ in swings]

    rust_breaks = detect_structure_breaks_f64(closes, s_indices, s_prices, s_types)
    if rust_breaks is not None:
        b_indices, b_types, b_dirs, b_prices = rust_breaks
        for k in range(len(b_indices)):
            b_idx = int(b_indices[k])
            b_type = "ChoCH" if b_types[k] == 2 else "BOS"
            b_dir = "bullish" if b_dirs[k] == 1 else "bearish"
            breaks.append(
                StructureBreakData(
                    symbol=symbol,
                    timeframe=timeframe,
                    type=b_type,
                    direction=b_dir,
                    price=float(b_prices[k]),
                    formed_at=timestamps[b_idx],
                )
            )
        return breaks[-10:]

    current_trend = "ranging"
    last_high: Optional[float] = None
    last_high_ts: Any = None
    last_low: Optional[float] = None
    last_low_ts: Any = None

    for ts, price, typ in swings:
        if typ == "high":
            if last_high and price > last_high:
                start_i = _search_ts(timestamps, last_high_ts, side="left") if last_high_ts is not None else 0
                end_i = _search_ts(timestamps, ts, side="right")
                hits = np.flatnonzero(closes[start_i:end_i] > last_high)
                if len(hits) > 0:
                    break_idx = start_i + int(hits[0])
                    if break_idx < len(timestamps):
                        break_type = "ChoCH" if current_trend == "bearish" else "BOS"
                        breaks.append(
                            StructureBreakData(
                                symbol=symbol,
                                timeframe=timeframe,
                                type=break_type,
                                direction="bullish",
                                price=last_high,
                                formed_at=timestamps[break_idx],
                            )
                        )
                        current_trend = "bullish"
            elif last_high and price < last_high:
                current_trend = "bearish"
            last_high = price
            last_high_ts = ts
        else:
            if last_low and price < last_low:
                start_i = _search_ts(timestamps, last_low_ts, side="left") if last_low_ts is not None else 0
                end_i = _search_ts(timestamps, ts, side="right")
                hits = np.flatnonzero(closes[start_i:end_i] < last_low)
                if len(hits) > 0:
                    break_idx = start_i + int(hits[0])
                    if break_idx < len(timestamps):
                        break_type = "ChoCH" if current_trend == "bullish" else "BOS"
                        breaks.append(
                            StructureBreakData(
                                symbol=symbol,
                                timeframe=timeframe,
                                type=break_type,
                                direction="bearish",
                                price=last_low,
                                formed_at=timestamps[break_idx],
                            )
                        )
                        current_trend = "bearish"
            elif last_low and price > last_low:
                current_trend = "bullish"
            last_low = price
            last_low_ts = ts

    return breaks[-10:]


class MarketStructureAnalyzer:
    """
    Pure Domain Market Structure Detector for OHLCV data (zero DB dependencies).
    For DB persistence and loading, use monika.application.services.market_structure_service.
    """

    def __init__(self, session: Any = None, settings: Optional[dict] = None):
        self.session = session
        self.settings = settings or {}
        indicators_cfg = self.settings.get("trading", {}).get("indicators", {}) or self.settings.get("indicators", {})
        self.swing_window: int = indicators_cfg.get("swing_window", 5)
        self.sr_tolerance: float = indicators_cfg.get("sr_tolerance", 0.002)
        self.sr_min_touches: int = indicators_cfg.get("sr_min_touches", 2)

    def _find_swings(self, df: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
        return find_swings(df, swing_window=self.swing_window)

    def _find_sr_zones(
        self, swing_highs: pd.DataFrame, swing_lows: pd.DataFrame, df: pd.DataFrame
    ) -> list[dict[str, Any]]:
        return find_sr_zones(swing_highs, swing_lows, df, tolerance=self.sr_tolerance, min_touches=self.sr_min_touches)

    def _find_liquidity_zones(
        self, swing_highs: pd.DataFrame, swing_lows: pd.DataFrame, symbol: str, timeframe: str, df: pd.DataFrame
    ) -> list[LiquidityZoneData]:
        return find_liquidity_zones(swing_highs, swing_lows, symbol, timeframe, df)

    def _find_fvg(
        self, df: pd.DataFrame, symbol: str, timeframe: str, existing_fvgs: Optional[Sequence[Any]] = None
    ) -> list[FVGData]:
        return find_fvg(df, symbol, timeframe, existing_fvgs=existing_fvgs)

    def _find_order_blocks(
        self, df: pd.DataFrame, symbol: str, timeframe: str, existing_obs: Optional[Sequence[Any]] = None
    ) -> list[OrderBlockData]:
        return find_order_blocks(df, symbol, timeframe, existing_obs=existing_obs)

    def _detect_structure_breaks(
        self, df: pd.DataFrame, swing_highs: pd.DataFrame, swing_lows: pd.DataFrame, symbol: str, timeframe: str
    ) -> list[StructureBreakData]:
        return detect_structure_breaks(df, swing_highs, swing_lows, symbol, timeframe)

    _check_fvg_filled = staticmethod(check_fvg_filled)

    def analyze_dataframe(self, df: pd.DataFrame, symbol: str, timeframe: str) -> dict[str, Any]:
        """Pure in-memory analysis of OHLCV DataFrame."""
        sh, sl = self._find_swings(df)
        sr = self._find_sr_zones(sh, sl, df)
        lq = self._find_liquidity_zones(sh, sl, symbol, timeframe, df)
        fv = self._find_fvg(df, symbol, timeframe)
        ob = self._find_order_blocks(df, symbol, timeframe)
        sb = self._detect_structure_breaks(df, sh, sl, symbol, timeframe)
        return {
            "swing_highs": sh,
            "swing_lows": sl,
            "sr_zones": sr,
            "liquidity_zones": lq,
            "fvg_zones": fv,
            "order_blocks": ob,
            "structure_breaks": sb,
        }

    async def analyze(self, symbol: str, timeframe: str) -> dict[str, int]:
        """Contract method overridden by MarketStructureService."""
        return {
            "swing_points": 0,
            "sr_zones": 0,
            "liquidity_zones": 0,
            "fvg_zones": 0,
            "order_blocks": 0,
            "struct_breaks": 0,
        }

    async def analyze_all(self, symbols: list[str], timeframes: list[str]) -> dict[str, dict[str, int]]:
        """Contract method overridden by MarketStructureService."""
        return {s: await self.analyze(s, "H1") for s in symbols}

    async def get_structure_snapshot(self, symbol: str, timeframe: str) -> dict[str, Any]:
        """Contract method overridden by MarketStructureService."""
        return {}


MarketStructureCalculator = MarketStructureAnalyzer
