"""Canonical per-symbol max-spread limits and fail-closed settings resolution."""

from __future__ import annotations

import math
from typing import Any, Mapping

from monika.domain.market._global_council_specs import GLOBAL_MAX_SPREAD_POINTS
from monika.domain.market.instrument_identity import canonical_symbol

DEFAULT_SYMBOL_MAX_SPREAD_POINTS: dict[str, float] = {
    "BTCUSD": 3500.0,
    "ETHUSD": 2500.0,
    "SOLUSD": 120.0,
    "XAUUSD": 150.0,
    "XAGUSD": 80.0,
    "US500": 200.0,
    "US100": 80.0,
    "USTEC": 80.0,
    "US30": 150.0,
    "XTIUSD": 150.0,
    "XBRUSD": 150.0,
    **GLOBAL_MAX_SPREAD_POINTS,
}

_BASE_SPREAD_SANITY_CEILING: float = 2000.0


def resolve_max_spread_points_limit(
    symbol: str,
    cfg_map: Mapping[str, Any] | None = None,
) -> float | None:
    """Resolve configured max_spread_points for ``symbol`` with per-symbol fail-closed sanity cap.

    Returns ``None`` when no explicit override exists for ``symbol`` (caller falls back to
    ``DEFAULT_SYMBOL_MAX_SPREAD_POINTS``). Rejects non-finite or non-positive configured values
    fail-closed by returning ``0.0`` (which blocks execution on any positive spread).
    """
    if not isinstance(cfg_map, Mapping) or not cfg_map:
        return None
    sym_raw = str(symbol or "").strip()
    sym_canon = canonical_symbol(sym_raw)
    raw_val: Any = None
    for key in (sym_canon, sym_raw, sym_raw.upper()):
        if key and key in cfg_map:
            raw_val = cfg_map[key]
            break
    if raw_val is None:
        return None
    if isinstance(raw_val, bool):
        return 0.0
    try:
        parsed = float(raw_val)
    except TypeError, ValueError:
        return 0.0
    if not math.isfinite(parsed) or parsed <= 0.0:
        return 0.0
    default_for_sym = DEFAULT_SYMBOL_MAX_SPREAD_POINTS.get(
        sym_canon, DEFAULT_SYMBOL_MAX_SPREAD_POINTS.get(sym_raw, _BASE_SPREAD_SANITY_CEILING)
    )
    ceiling = max(_BASE_SPREAD_SANITY_CEILING, float(default_for_sym))
    return min(parsed, ceiling)


__all__ = [
    "DEFAULT_SYMBOL_MAX_SPREAD_POINTS",
    "resolve_max_spread_points_limit",
]
