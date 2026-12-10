"""Infrastructure MT5 Broker-Wide Liquid Universe Discovery."""

from __future__ import annotations

from collections.abc import Sequence
import inspect
from typing import Any

from monika.domain.market.instrument_identity import canonical_symbol
from monika.domain.market.universe_discovery import (
    classify_macro_cluster,
    filter_liquid_broker_symbols,
)


def _fallback_watchlist_entries(base_watchlist: Sequence[str]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    entries: list[dict[str, Any]] = []
    for raw in base_watchlist:
        sym = str(raw or "").strip().upper()
        if not sym:
            continue
        norm = canonical_symbol(sym)
        if norm in seen:
            continue
        seen.add(norm)
        entries.append(
            {
                "symbol": sym,
                "canonical": norm,
                "cluster": classify_macro_cluster(norm),
                "digits": 2 if "XAU" in norm else (3 if "JPY" in norm else 5),
                "point": 0.01 if ("XAU" in norm or "JPY" in norm) else 0.00001,
                "spread": 0,
                "spread_price": 0.0,
                "is_equity": False,
                "visible": True,
                "source": "watchlist_fallback",
            }
        )
    return entries


async def discover_broker_universe(
    client: Any,
    *,
    include_equities: bool = False,
    base_watchlist: Sequence[str] = (),
    max_symbols: int = 60,
) -> list[dict[str, Any]]:
    """Query MT5 client for all tradable symbols and merge deduplicated liquid universe."""
    raw_symbols: list[dict[str, Any]] = []
    fetcher = getattr(client, "get_all_tradable_symbols", None)
    if callable(fetcher):
        res = fetcher()
        fetched = await res if inspect.isawaitable(res) else res
        if isinstance(fetched, list):
            raw_symbols = [row for row in fetched if isinstance(row, dict)]

    filtered = (
        filter_liquid_broker_symbols(
            raw_symbols,
            include_equities=include_equities,
            max_symbols=max_symbols,
        )
        if raw_symbols
        else []
    )
    if not filtered:
        return _fallback_watchlist_entries(base_watchlist)[: max(1, int(max_symbols))]

    seen = {str(item["canonical"]) for item in filtered}
    merged = list(filtered)
    for fallback_item in _fallback_watchlist_entries(base_watchlist):
        if str(fallback_item["canonical"]) not in seen and len(merged) < max(1, int(max_symbols)):
            seen.add(str(fallback_item["canonical"]))
            merged.append(fallback_item)
    return merged


__all__ = ["discover_broker_universe"]
