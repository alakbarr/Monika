"""
Constants, priority levels, error classes, and symbol/timeframe utilities for MT5.
"""

import contextvars
import logging
from typing import Any, Optional

from monika.core.exceptions import BrokerConnectionError

logger = logging.getLogger("TradingAgent.MT5")

# Priority constants for asyncio PriorityQueue worker pattern
PRIORITY_CRITICAL = 0  # Emergency, kill-switch, order execution (place, modify, close)
PRIORITY_STANDARD = 5  # Ticks, account info, open positions, spread
PRIORITY_NORMAL = PRIORITY_STANDARD  # Alias for standard priority tasks
PRIORITY_BACKGROUND = 10  # Bulk historical rates (get_rates, copy_rates_range)

# Optional task-local timeout override for batch OHLCV sync (preserves 3-arg mock compatibility)
_OHLCV_IPC_TIMEOUT_CTX: contextvars.ContextVar[Optional[float]] = contextvars.ContextVar(
    "_mt5_ohlcv_ipc_timeout",
    default=None,
)

# MT5 timeframe string -> MT5 constant mapping
# Populated lazily on first connect to avoid import-time mt5 init
TIMEFRAME_MAP: dict[str, int] = {}


class MT5ProfileMismatchError(BrokerConnectionError):
    """Raised when the connected MT5 terminal login or trade mode does not match configured expectations."""

    pass


class MT5PreemptedError(TimeoutError):
    """Raised when a lower-priority MT5 operation is preempted by a pending critical trade/kill operation."""


class MT5QueueExpiredError(TimeoutError):
    """Raised when a queued MT5 operation expires before being dispatched to the worker process."""


_BROKER_SYMBOL_CACHE: dict[str, str] = {}


def _resolve_broker_symbol(symbol: str) -> str:
    """
    Resolves broker-specific symbol name with prefix/suffix handling (#AAPL, .US, US500/SPX500, EURUSDm).
    Prevents 1-2 char stock tickers ('A', '#A', 'CL') from colliding with FX pairs via broad prefix scans.
    """
    clean_sym = symbol.strip().upper()
    if clean_sym in _BROKER_SYMBOL_CACHE:
        return _BROKER_SYMBOL_CACHE[clean_sym]

    try:
        from monika.infrastructure.brokers.mt5_compat import ensure_mt5_module

        ensure_mt5_module()
        import MetaTrader5 as _mt5

        mt5: Any = _mt5

        # 1. Direct match check (prefer exact symbol before wildcard lookups)
        from monika.domain.market._global_council_specs import GLOBAL_ALIAS_MAP, GLOBAL_BROKER_ALIASES

        candidates: list[str] = [clean_sym]
        if not clean_sym.startswith("#"):
            candidates.append(f"#{clean_sym}")
        alias_cands = GLOBAL_BROKER_ALIASES.get(clean_sym) or GLOBAL_BROKER_ALIASES.get(
            GLOBAL_ALIAS_MAP.get(clean_sym, "")
        )
        if alias_cands:
            candidates.extend(c for c in alias_cands if c not in candidates)
        elif clean_sym == "USTEC":
            candidates.extend(c for c in GLOBAL_BROKER_ALIASES["US100"] if c not in candidates)
        stripped_hash = clean_sym.lstrip("#")
        common_suffixes = [
            "m",
            ".pro",
            ".raw",
            "+",
            ".a",
            ".ecn",
            "_i",
            ".s",
            "c",
            ".c",
            "_c",
            "cent",
            ".cent",
            ".US",
            ".NYSE",
            ".NAS",
            ".cash",
        ]
        for base_cand in (clean_sym, stripped_hash) if clean_sym.startswith("#") else (clean_sym, f"#{clean_sym}"):
            for sfx in common_suffixes:
                candidates.append(f"{base_cand}{sfx}")

        for cand in candidates:
            info = mt5.symbol_info(cand)
            if info is not None:
                if not getattr(info, "visible", True):
                    mt5.symbol_select(cand, True)
                if cand != clean_sym:
                    logger.info(f"Resolved broker symbol: {clean_sym} -> {cand}")
                _BROKER_SYMBOL_CACHE[clean_sym] = cand
                return cand

        # 2. Bounded wildcard scan prioritizing exact canonical equality before prefix suffix match
        matches = mt5.symbols_get(group=f"*{stripped_hash}*")
        if matches:
            for s in matches:
                name = getattr(s, "name", "")
                up = name.upper()
                if up in (clean_sym, stripped_hash, f"#{stripped_hash}", f"_{stripped_hash}"):
                    if not getattr(s, "visible", True):
                        mt5.symbol_select(name, True)
                    _BROKER_SYMBOL_CACHE[clean_sym] = name
                    return name
            # Require dot/underscore/non-alpha separator after root for short tickers (avoid "A" -> "AUDUSD")
            for s in matches:
                name = getattr(s, "name", "")
                up = name.upper()
                root_hit = None
                for prefix in (clean_sym, f"#{stripped_hash}", f"_{stripped_hash}", stripped_hash):
                    if up.startswith(prefix) and (
                        len(up) == len(prefix) or (not up[len(prefix)].isalpha()) or (len(prefix) >= 5)
                    ):
                        root_hit = name
                        break
                if root_hit:
                    mt5.symbol_select(root_hit, True)
                    logger.info(f"Resolved broker symbol via root match: {clean_sym} -> {root_hit}")
                    _BROKER_SYMBOL_CACHE[clean_sym] = root_hit
                    return root_hit
    except Exception as e:
        logger.debug(f"Broker symbol resolution fallback for {clean_sym}: {e}")
        return clean_sym

    return clean_sym


def _build_timeframe_map() -> dict[str, int]:
    """Membuat pemetaan timeframe string ke konstanta MT5. Dipanggil secara lazy (saat dibutuhkan)."""
    try:
        from monika.infrastructure.brokers.mt5_compat import ensure_mt5_module

        ensure_mt5_module()
        import MetaTrader5 as _mt5

        mt5: Any = _mt5
        return {
            "M1": mt5.TIMEFRAME_M1,
            "M5": mt5.TIMEFRAME_M5,
            "M15": mt5.TIMEFRAME_M15,
            "M30": mt5.TIMEFRAME_M30,
            "H1": mt5.TIMEFRAME_H1,
            "H4": mt5.TIMEFRAME_H4,
            "D1": mt5.TIMEFRAME_D1,
            "W1": mt5.TIMEFRAME_W1,
            "MN1": mt5.TIMEFRAME_MN1,
        }
    except Exception:
        # Standard MT5 timeframe ENUM constants fallback for mock / Linux CI environments
        return {
            "M1": 1,
            "M5": 5,
            "M15": 15,
            "M30": 30,
            "H1": 16385,
            "H4": 16388,
            "D1": 16408,
            "W1": 32769,
            "MN1": 49153,
        }
