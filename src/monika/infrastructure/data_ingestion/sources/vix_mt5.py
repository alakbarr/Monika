# ==============================================================================
# File: src/monika/infrastructure/data_ingestion/sources/vix_mt5.py
# ==============================================================================

"""
MetaTrader 5 Real-Time VIX CFD Fetcher (Tier 0).

Probes the local connected MT5 terminal for candidate VIX CFD instruments
(e.g., 'VIX', 'VOLX', 'VIX.f', 'USVOL', 'VIXX', '.VIX', 'VIXIndex').
If available, retrieves real-time tick/bar pricing with zero external API cost.
Falls back gracefully if MT5 is unavailable or the broker does not offer VIX.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Optional, Tuple

logger = logging.getLogger("TradingAgent.VIX.MT5")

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


class MT5VIXFetcher:
    """Fetches real-time VIX CFD rates from active MetaTrader 5 broker terminal if available."""

    @classmethod
    async def fetch_vix(cls) -> Optional[Tuple[float, datetime]]:
        """
        Attempts to read live VIX rate from local MT5 connection.

        Returns:
            (vix_price, timestamp) or None if unavailable.
        """
        try:
            import MetaTrader5 as mt5

            terminal_info = mt5.terminal_info()
            if not terminal_info or not getattr(terminal_info, "connected", False):
                return None

            for sym in CANDIDATE_VIX_SYMBOLS:
                info = mt5.symbol_info(sym)
                if info is not None:
                    if not info.visible:
                        mt5.symbol_select(sym, True)

                    # Try live tick first
                    tick = mt5.symbol_info_tick(sym)
                    if tick is not None and getattr(tick, "last", 0) > 0:
                        ts = datetime.fromtimestamp(tick.time, tz=timezone.utc)
                        logger.info(f"[MT5VIX] Found real-time VIX on symbol '{sym}': {tick.last} (ts: {ts})")
                        return float(tick.last), ts

                    # Fallback to latest H1/M5 bar
                    rates = mt5.copy_rates_from_pos(sym, mt5.TIMEFRAME_M5, 0, 1)
                    if rates is not None and len(rates) > 0:
                        close_val = float(rates[0]["close"])
                        ts = datetime.fromtimestamp(rates[0]["time"], tz=timezone.utc)
                        logger.info(f"[MT5VIX] Found real-time VIX M5 close on symbol '{sym}': {close_val} (ts: {ts})")
                        return close_val, ts

            return None
        except Exception as e:
            logger.debug(f"[MT5VIX] MT5 VIX probe non-fatal: {e}")
            return None
