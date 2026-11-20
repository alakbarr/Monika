# ==============================================================================
# File: src/monika/infrastructure/data_ingestion/sources/vix_mt5.py
# ==============================================================================

"""
MetaTrader 5 Real-Time VIX CFD Fetcher (Tier 0).

Probes the local connected MT5 terminal for candidate VIX CFD instruments
(e.g., 'VIX', 'VOLX', 'VIX.f', 'USVOL', 'VIXX', '.VIX', 'VIXIndex') off the event
loop with a hard timeout, normalizes broker server timestamps via BrokerTimeResolver,
and rejects non-positive/non-finite prices fail-closed.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
import math
from typing import Optional, Tuple

logger = logging.getLogger("TradingAgent.VIX.MT5")

_MT5_VIX_TIMEOUT_SECONDS = 10.0

CANDIDATE_VIX_SYMBOLS: Tuple[str, ...] = (
    "VIX",
    "VOLX",
    "VOLX.cash",
    "VIX.f",
    "USVOL",
    "VIXX",
    ".VIX",
    "VIXIndex",
)


def _is_valid_vix(value: float) -> bool:
    return math.isfinite(value) and value > 0.0


def _fetch_vix_sync() -> Optional[Tuple[float, datetime]]:
    """Synchronously probe MT5 for live VIX price & normalized UTC timestamp."""
    import MetaTrader5 as mt5

    terminal_info = mt5.terminal_info()
    if not terminal_info or not getattr(terminal_info, "connected", False):
        return None

    from monika.infrastructure.brokers.mt5.broker_time import BrokerTimeResolver

    offset_seconds = BrokerTimeResolver.resolve_offset_seconds()

    for sym in CANDIDATE_VIX_SYMBOLS:
        info = mt5.symbol_info(sym)
        if info is None:
            continue
        if not info.visible:
            mt5.symbol_select(sym, True)

        tick = mt5.symbol_info_tick(sym)
        if tick is not None:
            raw_last = float(getattr(tick, "last", 0.0) or 0.0)
            raw_tick_time = getattr(tick, "time", None)
            if _is_valid_vix(raw_last) and isinstance(raw_tick_time, (int, float)) and raw_tick_time > 0:
                ts = datetime.fromtimestamp(float(raw_tick_time) - offset_seconds, tz=timezone.utc)
                logger.info(f"[MT5VIX] Found real-time VIX on symbol '{sym}': {raw_last} (ts: {ts})")
                return raw_last, ts

        rates = mt5.copy_rates_from_pos(sym, mt5.TIMEFRAME_M5, 0, 1)
        if rates is not None and len(rates) > 0:
            close_val = float(rates[0]["close"])
            raw_bar_time = rates[0]["time"]
            if _is_valid_vix(close_val) and isinstance(raw_bar_time, (int, float)) and raw_bar_time > 0:
                ts = datetime.fromtimestamp(float(raw_bar_time) - offset_seconds, tz=timezone.utc)
                logger.info(f"[MT5VIX] Found real-time VIX M5 close on symbol '{sym}': {close_val} (ts: {ts})")
                return close_val, ts

    return None


class MT5VIXFetcher:
    """Fetches real-time VIX CFD rates from active MetaTrader 5 broker terminal if available."""

    @classmethod
    async def fetch_vix(cls) -> Optional[Tuple[float, datetime]]:
        """
        Attempts to read live VIX rate from local MT5 connection in a worker thread
        bounded by an explicit async timeout.
        """
        try:
            async with asyncio.timeout(_MT5_VIX_TIMEOUT_SECONDS):
                return await asyncio.to_thread(_fetch_vix_sync)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.debug(f"[MT5VIX] MT5 VIX probe non-fatal: {e}")
            return None
