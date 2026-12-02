# ==============================================================================
# File: analysis/tools/handlers/market_data/base.py
# ==============================================================================

"""
Base execution context and session resolution helpers for market data tools.
"""

import logging
from typing import Any, Optional

logger = logging.getLogger("TradingAgent.Tools.MarketData")


_BROKER_ALIAS_FALLBACKS: dict[str, tuple[str, ...]] = {
    "USTEC": ("US100", "NAS100", "NDX"),
    "US100": ("USTEC", "NAS100", "NDX"),
    "DE30": ("GER40", "DE40", "GER30"),
    "GER40": ("DE30", "DE40", "GER30"),
    "DE40": ("GER40", "DE30"),
    "US500": ("SPX500", "SPX"),
    "XTIUSD": ("USOIL", "WTI"),
    "USOIL": ("XTIUSD", "WTI"),
    "XBRUSD": ("UKOIL", "BRENT"),
    "UKOIL": ("XBRUSD", "BRENT"),
}


def candidate_symbol_aliases(canonical_symbol: str, raw_symbol: Optional[Any] = None) -> list[str]:
    """Return ordered deduplicated symbol candidates (canonical first, then raw request & broker aliases)."""
    clean = str(canonical_symbol or "").strip().upper().replace("/", "")
    out: list[str] = []
    if clean:
        out.append(clean)
    if isinstance(raw_symbol, str) and raw_symbol.strip():
        raw_clean = raw_symbol.strip().upper().replace("/", "")
        if raw_clean and raw_clean not in out:
            out.append(raw_clean)
    for alias in _BROKER_ALIAS_FALLBACKS.get(clean, ()):
        if alias not in out:
            out.append(alias)
    return out


def _get_session_and_symbol(args: dict, ctx: dict) -> tuple[Optional[Any], Optional[str], dict]:
    executor = ctx.get("executor")
    session = ctx.get("session") or getattr(executor, "session", None)
    settings = ctx.get("settings") or getattr(executor, "settings", {}) or {}
    sym = None
    if executor and hasattr(executor, "_resolve_symbol"):
        sym = executor._resolve_symbol(args)
    if not sym:
        sym = args.get("symbol") or getattr(executor, "symbol", None)
    if sym and isinstance(sym, str):
        sym = sym.strip().upper().replace("/", "")
    return session, sym, settings
