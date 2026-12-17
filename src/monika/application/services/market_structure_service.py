# ==============================================================================
# File: application/services/market_structure_service.py
# Monika Market Structure Application Service
# ==============================================================================

"""
Market Structure Application Service.

Orchestrates market structure primitive detection (Swing Points, S/R Zones,
Liquidity Pools, FVGs, Order Blocks, BOS/CHoCH) by composing pure domain
algorithms in `monika.domain.indicators.smc` with an injected
`MarketStructureStorePort` (F6-CRIT-23: composition + savepoint isolation).
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Optional, Sequence, Union

import pandas as pd

from monika.core.container import get_container
from monika.domain.indicators.smc.models import FVGData, LiquidityZoneData, OrderBlockData, StructureBreakData
from monika.domain.indicators.smc.structure_breaks import (
    MarketStructureAnalyzer as DomainMarketStructureAnalyzer,
    detect_structure_breaks,
    find_liquidity_zones,
)
from monika.domain.indicators.smc.fvg import find_fvg
from monika.domain.indicators.smc.order_blocks import find_order_blocks
from monika.domain.indicators.smc.swings import find_sr_zones, find_swings
from monika.domain.ports.indicator_store_port import MarketStructureStorePort

logger = logging.getLogger("TradingAgent.Services.MarketStructure")


def _zero_counts() -> dict[str, int]:
    return {
        "swing_points": 0,
        "sr_zones": 0,
        "liquidity_zones": 0,
        "fvg_zones": 0,
        "order_blocks": 0,
        "struct_breaks": 0,
    }


class MarketStructureService:
    """
    Application Service that detects and persists market structure primitives
    via composition over DomainMarketStructureAnalyzer and MarketStructureStorePort.
    """

    def __init__(
        self,
        session: Optional[object] = None,
        settings: Optional[dict[str, Any]] = None,
        *,
        store: Optional[MarketStructureStorePort] = None,
    ) -> None:
        self.session: Optional[object] = session
        self.settings: dict[str, Any] = settings or {}
        self._analyzer = DomainMarketStructureAnalyzer(settings=self.settings)
        self.swing_window: int = int(self._analyzer.swing_window)
        self.sr_tolerance: float = float(self._analyzer.sr_tolerance)
        self.sr_min_touches: int = int(self._analyzer.sr_min_touches)
        self._store: Optional[MarketStructureStorePort] = store
        self._last_analyzed_candle: dict[tuple[str, str], tuple[object, float, float, float]] = {}
        self._last_analysis_counts: dict[tuple[str, str], dict[str, int]] = {}
        self._last_prune_time: dict[tuple[str, str], float] = {}

    def _get_store(self) -> MarketStructureStorePort:
        if self._store is None:
            from monika.core.container import resolve_port

            self._store = resolve_port("market_structure_store", MarketStructureStorePort)
        return self._store

    async def analyze(self, symbol: str, timeframe: str, force: bool = False) -> dict[str, int]:
        """Run market structure analysis (Swing, S/R, Liq, FVG, OB, BOS) and persist."""
        store = self._get_store()
        try:
            df = await self._load_ohlcv(symbol, timeframe)
            if df is None or len(df) < (self.swing_window * 2 + 3):
                logger.warning(f"Insufficient data for structure analysis: {symbol}/{timeframe}")
                return _zero_counts()

            last_ts = df.index[-1]
            last_high = float(df["high"].iloc[-1])
            last_low = float(df["low"].iloc[-1])
            last_close = float(df["close"].iloc[-1])
            candle_sig: tuple[object, float, float, float] = (last_ts, last_high, last_low, last_close)

            if not force:
                cached_sig = self._last_analyzed_candle.get((symbol, timeframe))
                if cached_sig == candle_sig:
                    cached_counts = self._last_analysis_counts.get((symbol, timeframe))
                    if cached_counts is not None:
                        logger.debug(
                            f"Structure delta-check: {symbol}/{timeframe} candle unchanged ({last_ts}), skipping recompute."
                        )
                        return dict(cached_counts)

            await self._prune_old_data(symbol, timeframe)
            if self.session is None:
                return {}

            existing_fvgs = await store.fetch_unfilled_fvgs(symbol, timeframe, tx=self.session)
            existing_obs = await store.fetch_unmitigated_order_blocks(symbol, timeframe, tx=self.session)

            def _cpu_compute() -> tuple[
                pd.DataFrame,
                pd.DataFrame,
                list[dict[str, Any]],
                list[LiquidityZoneData],
                list[FVGData],
                list[OrderBlockData],
                list[StructureBreakData],
            ]:
                sh, sl = find_swings(df, self.swing_window)
                sr = find_sr_zones(sh, sl, df, tolerance=self.sr_tolerance, min_touches=self.sr_min_touches)
                lq = find_liquidity_zones(sh, sl, symbol, timeframe, df)
                fv = find_fvg(df, symbol, timeframe, existing_fvgs)
                ob = find_order_blocks(df, symbol, timeframe, existing_obs)
                sb = detect_structure_breaks(df, sh, sl, symbol, timeframe)
                return sh, sl, sr, lq, fv, ob, sb

            (
                swing_highs,
                swing_lows,
                sr_zones,
                liq_zones,
                fvg_zones,
                order_blocks,
                struct_breaks,
            ) = await asyncio.to_thread(_cpu_compute)

            counts = {
                "swing_points": await self._save_swings(symbol, timeframe, swing_highs, swing_lows, commit=False),
                "sr_zones": await self._save_sr_zones(symbol, timeframe, sr_zones, commit=False),
                "liquidity_zones": await self._save_liquidity(symbol, timeframe, liq_zones, commit=False),
                "fvg_zones": await self._save_fvg(symbol, timeframe, fvg_zones, commit=False),
                "order_blocks": await self._save_order_blocks(symbol, timeframe, order_blocks, commit=False),
                "struct_breaks": await self._save_structure_breaks(symbol, timeframe, struct_breaks, commit=False),
            }
            await store.commit_tx(self.session)

            self._last_analyzed_candle[(symbol, timeframe)] = candle_sig
            self._last_analysis_counts[(symbol, timeframe)] = dict(counts)

            logger.debug(
                f"Structure analysis {symbol}/{timeframe}: "
                f"swings={counts['swing_points']}, SR={counts['sr_zones']}, "
                f"liq={counts['liquidity_zones']}, fvg={counts['fvg_zones']}, "
                f"OB={counts['order_blocks']}, BOS={counts['struct_breaks']}"
            )
            return counts
        except Exception:
            await store.rollback_tx(self.session)
            raise

    async def analyze_all(self, symbols: list[str], timeframes: list[str]) -> dict[str, dict[str, int]]:
        """Run analysis across symbol/timeframe matrix with per-pair savepoint isolation (F6-CRIT-23)."""
        store = self._get_store()
        results: dict[str, dict[str, int]] = {}
        for symbol in symbols:
            for tf in timeframes:
                key = f"{symbol}/{tf}"
                try:
                    async with store.isolated_savepoint(self.session):
                        results[key] = await self.analyze(symbol, tf)
                    await store.commit_tx(self.session)
                except Exception as e:
                    logger.error(f"Structure analysis failed for {key}: {e}")
                    try:
                        await store.rollback_tx(self.session)
                    except Exception as rb_exc:
                        logger.debug("MarketStructure session rollback failed for %s: %s", key, rb_exc)
                    results[key] = _zero_counts()

        total_swings = sum(r.get("swing_points", 0) for r in results.values())
        total_sr = sum(r.get("sr_zones", 0) for r in results.values())
        total_liq = sum(r.get("liquidity_zones", 0) for r in results.values())
        total_fvg = sum(r.get("fvg_zones", 0) for r in results.values())
        total_ob = sum(r.get("order_blocks", 0) for r in results.values())
        total_bos = sum(r.get("struct_breaks", 0) for r in results.values())
        logger.info(
            f"Structure analysis complete: {len(results)} pairs "
            f"(swings={total_swings}, SR={total_sr}, liq={total_liq}, "
            f"fvg={total_fvg}, OB={total_ob}, BOS={total_bos})"
        )
        return results

    async def _prune_old_data(self, symbol: str, timeframe: str) -> None:
        prune_key = (symbol.upper(), timeframe.upper())
        now_mono = time.monotonic()
        if prune_key in self._last_prune_time and (now_mono - self._last_prune_time[prune_key]) < 3600.0:
            return
        self._last_prune_time[prune_key] = now_mono

        cutoff = datetime.now(timezone.utc) - timedelta(days=90)
        try:
            await self._get_store().prune_old_data(symbol, timeframe, cutoff, tx=self.session)
        except Exception as e:
            logger.debug(f"Structure pruning non-fatal error: {e}")

    async def _load_ohlcv(self, symbol: str, timeframe: str) -> Optional[pd.DataFrame]:
        return await self._get_store().load_ohlcv(symbol, timeframe, limit=500, tx=self.session)

    def _find_swings(self, df: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
        return find_swings(df, self.swing_window)

    def _find_sr_zones(
        self,
        swing_highs: pd.DataFrame,
        swing_lows: pd.DataFrame,
        df: pd.DataFrame,
    ) -> list[dict[str, Any]]:
        return find_sr_zones(swing_highs, swing_lows, df, tolerance=self.sr_tolerance, min_touches=self.sr_min_touches)

    def _find_liquidity_zones(
        self,
        swing_highs: pd.DataFrame,
        swing_lows: pd.DataFrame,
        symbol: str,
        timeframe: str,
        df: pd.DataFrame,
    ) -> list[LiquidityZoneData]:
        return find_liquidity_zones(swing_highs, swing_lows, symbol, timeframe, df)

    def _find_fvg(
        self,
        df: pd.DataFrame,
        symbol: str = "",
        timeframe: str = "",
        existing_fvgs: Optional[Sequence[FVGData]] = None,
    ) -> list[FVGData]:
        return find_fvg(df, symbol, timeframe, existing_fvgs)

    def _find_order_blocks(
        self,
        df: pd.DataFrame,
        symbol: str = "",
        timeframe: str = "",
        existing_obs: Optional[Sequence[OrderBlockData]] = None,
    ) -> list[OrderBlockData]:
        return find_order_blocks(df, symbol, timeframe, existing_obs)

    def _detect_structure_breaks(
        self,
        df: pd.DataFrame,
        swing_highs: pd.DataFrame,
        swing_lows: pd.DataFrame,
        symbol: str = "",
        timeframe: str = "",
    ) -> list[StructureBreakData]:
        return detect_structure_breaks(df, swing_highs, swing_lows, symbol, timeframe)

    async def _save_swings(
        self,
        symbol: str,
        timeframe: str,
        highs: pd.DataFrame,
        lows: pd.DataFrame,
        commit: bool = True,
    ) -> int:
        return await self._get_store().save_swings(symbol, timeframe, highs, lows, commit=commit, tx=self.session)

    async def _save_sr_zones(
        self,
        symbol: str,
        timeframe: str,
        zones: Sequence[Mapping[str, object]],
        commit: bool = True,
    ) -> int:
        return await self._get_store().save_sr_zones(symbol, timeframe, zones, commit=commit, tx=self.session)

    async def _save_liquidity(
        self,
        symbol: str,
        timeframe: str,
        zones: Sequence[LiquidityZoneData],
        commit: bool = True,
    ) -> int:
        return await self._get_store().save_liquidity(symbol, timeframe, zones, commit=commit, tx=self.session)

    async def _save_fvg(
        self,
        arg1: Union[str, Sequence[FVGData]],
        arg2: Optional[Union[str, Sequence[FVGData]]] = None,
        arg3: Optional[Union[str, Sequence[FVGData]]] = None,
        commit: bool = True,
    ) -> int:
        if isinstance(arg1, str) and isinstance(arg2, str):
            sym, tf = arg1, arg2
            zones: Sequence[FVGData] = arg3 if isinstance(arg3, Sequence) and not isinstance(arg3, str) else ()
        elif isinstance(arg1, Sequence) and not isinstance(arg1, str):
            zones = arg1
            sym = arg2 if isinstance(arg2, str) else (zones[0].symbol if zones else "")
            tf = arg3 if isinstance(arg3, str) else (zones[0].timeframe if zones else "")
        else:
            return 0
        if not sym or not tf:
            return 0
        return await self._get_store().save_fvg(sym, tf, zones, commit=commit, tx=self.session)

    async def _save_order_blocks(
        self,
        arg1: Union[str, Sequence[OrderBlockData]],
        arg2: Optional[Union[str, Sequence[OrderBlockData]]] = None,
        arg3: Optional[Union[str, Sequence[OrderBlockData]]] = None,
        commit: bool = True,
    ) -> int:
        if isinstance(arg1, str) and isinstance(arg2, str):
            sym, tf = arg1, arg2
            blocks: Sequence[OrderBlockData] = arg3 if isinstance(arg3, Sequence) and not isinstance(arg3, str) else ()
        elif isinstance(arg1, Sequence) and not isinstance(arg1, str):
            blocks = arg1
            sym = arg2 if isinstance(arg2, str) else (blocks[0].symbol if blocks else "")
            tf = arg3 if isinstance(arg3, str) else (blocks[0].timeframe if blocks else "")
        else:
            return 0
        if not sym or not tf:
            return 0
        return await self._get_store().save_order_blocks(sym, tf, blocks, commit=commit, tx=self.session)

    async def _save_structure_breaks(
        self,
        symbol: str,
        timeframe: str,
        breaks: Sequence[StructureBreakData],
        commit: bool = True,
    ) -> int:
        return await self._get_store().save_structure_breaks(symbol, timeframe, breaks, commit=commit, tx=self.session)

    async def get_structure_snapshot(
        self,
        symbol: str,
        timeframe: str,
        as_of: Optional[datetime] = None,
    ) -> dict[str, object]:
        return await self._get_store().get_structure_snapshot(symbol, timeframe, as_of=as_of, tx=self.session)


# Canonical & backward-compatible aliases
MarketStructureAnalyzer = MarketStructureService
MarketStructureCalculator = MarketStructureService
