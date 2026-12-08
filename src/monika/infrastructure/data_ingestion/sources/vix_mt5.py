# ==============================================================================
# File: src/monika/infrastructure/data_ingestion/sources/vix_mt5.py
# ==============================================================================

"""
MetaTrader 5 Real-Time VIX CFD Fetcher (Tier 0).

Probes the local connected MT5 terminal for candidate VIX CFD instruments
(e.g., 'VIX', 'VOLX', 'VIX.f', 'USVOL', 'VIXX', '.VIX', 'VIXIndex') serialized
through MT5Client's STA worker when active (preventing MetaTrader5 C-extension
thread contention), caches negative symbol probes for 6h per client, normalizes
broker server timestamps via BrokerTimeResolver, and rejects non-positive or
non-finite prices fail-closed.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import functools
import logging
import math
import time
from typing import Any, Callable, Optional, Protocol, Tuple, runtime_checkable

logger = logging.getLogger("TradingAgent.VIX.MT5")

_MT5_VIX_TIMEOUT_SECONDS = 10.0
_NEGATIVE_PROBE_TTL_SECONDS = 6 * 3600


class _NoVixSymbolType:
    """Sentinel distinguishing 'broker exposes no VIX symbol' from transient tick absence."""

    def __str__(self) -> str:
        return "__NO_VIX_SYMBOL__"


_NO_VIX_SYMBOL = _NoVixSymbolType()
_ProbeResult = Optional[Tuple[float, datetime]] | _NoVixSymbolType | str


@runtime_checkable
class _STAExecutorClient(Protocol):
    async def _run_in_executor(
        self,
        func: Callable[[], _ProbeResult],
        *,
        priority: int = ...,
        timeout: Optional[float] = ...,
    ) -> _ProbeResult: ...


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


def _probe_vix_sync(offset_seconds: Optional[int] = None) -> _ProbeResult:
    """Synchronously probe MT5 for live VIX price, returning (val, ts), _NO_VIX_SYMBOL, or None."""
    import MetaTrader5 as mt5

    terminal_info = mt5.terminal_info()
    if not terminal_info or not getattr(terminal_info, "connected", False):
        return None

    if offset_seconds is None:
        from monika.infrastructure.brokers.mt5.broker_time import BrokerTimeResolver

        offset_seconds = BrokerTimeResolver.resolve_offset_seconds()
    any_symbol_found = False

    for sym in CANDIDATE_VIX_SYMBOLS:
        info = mt5.symbol_info(sym)
        if info is None:
            continue
        any_symbol_found = True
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

    return None if any_symbol_found else _NO_VIX_SYMBOL


def _fetch_vix_sync() -> Optional[Tuple[float, datetime]]:
    """Synchronously probe MT5 for live VIX price & normalized UTC timestamp."""
    res = _probe_vix_sync()
    return None if isinstance(res, (_NoVixSymbolType, str)) else res


class MT5VIXFetcher:
    """Fetches real-time VIX CFD rates from active MetaTrader 5 broker terminal if available."""

    _negative_probe_until: dict[int, float] = {}

    @classmethod
    def reset_cache(cls) -> None:
        """Clear cached negative VIX symbol probes (used on reconnect or test isolation)."""
        cls._negative_probe_until.clear()

    @classmethod
    async def fetch_vix(cls) -> Optional[Tuple[float, datetime]]:
        """
        Read live VIX rate via MT5Client's serialized STA worker when active,
        falling back to asyncio.to_thread when invoked standalone.
        """
        try:
            from monika.core.container import get_container
            from monika.infrastructure.brokers.mt5.constants import PRIORITY_BACKGROUND

            mt5_client = get_container().get("singleton:mt5_client")
            if isinstance(mt5_client, _STAExecutorClient):
                client_key = id(mt5_client)
                now_mono = time.monotonic()
                if cls._negative_probe_until.get(client_key, 0.0) > now_mono:
                    return None
                probe_fn: Any = _probe_vix_sync
                uses_iso = getattr(mt5_client, "_uses_process_isolation", None)
                if callable(uses_iso) and uses_iso():
                    from monika.infrastructure.brokers.mt5.broker_time import BrokerTimeResolver

                    cli_cfg = getattr(mt5_client, "settings", None)
                    cached_off = getattr(mt5_client, "_broker_utc_offset_seconds", None)
                    if isinstance(cached_off, int) and not isinstance(cached_off, bool):
                        off_sec = cached_off
                    else:
                        fresh_off = BrokerTimeResolver.get_cached_offset_if_fresh(cli_cfg)
                        off_sec = (
                            fresh_off
                            if fresh_off is not None
                            else int(BrokerTimeResolver.get_configured_offset_hours(cli_cfg) * 3600)
                        )
                    probe_fn = functools.partial(_probe_vix_sync, off_sec)
                raw_res = await mt5_client._run_in_executor(
                    probe_fn,
                    priority=PRIORITY_BACKGROUND,
                    timeout=_MT5_VIX_TIMEOUT_SECONDS,
                )
                if isinstance(raw_res, _NoVixSymbolType) or raw_res == "__NO_VIX_SYMBOL__":
                    cls._negative_probe_until[client_key] = now_mono + _NEGATIVE_PROBE_TTL_SECONDS
                    logger.info("[MT5VIX] Broker does not expose VIX CFD symbols; caching negative probe for 6h.")
                    return None
                return None if isinstance(raw_res, str) else raw_res

            async with asyncio.timeout(_MT5_VIX_TIMEOUT_SECONDS):
                return await asyncio.to_thread(_fetch_vix_sync)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.debug(f"[MT5VIX] MT5 VIX probe non-fatal: {e}")
            return None
