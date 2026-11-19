# ==============================================================================
# File: infrastructure/brokers/mt5_order_flow_adapter.py
# ==============================================================================

"""Infrastructure adapter fetching MetaTrader 5 Level-2 DOM depth with timeouts."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, Optional, Sequence

logger = logging.getLogger("Monika.Infrastructure.Mt5OrderFlowAdapter")


class Mt5OrderFlowAdapter:
    """Queries broker L2 Depth-of-Market asynchronously with strict timeouts."""

    def __init__(self, mt5_client: Any = None, timeout_seconds: float = 5.0) -> None:
        self.mt5_client = mt5_client
        self.timeout_seconds = timeout_seconds
        self._dom_supported_symbols: Dict[str, bool] = {}

    async def check_dom_support(self, symbol: str) -> bool:
        """Subscribe and check if broker exposes DOM Level-2 book for symbol."""
        if symbol in self._dom_supported_symbols:
            return self._dom_supported_symbols[symbol]
        if self.mt5_client is None:
            self._dom_supported_symbols[symbol] = False
            return False
        try:
            async with asyncio.timeout(self.timeout_seconds):
                supported = await self.mt5_client.market_book_add(symbol)
            self._dom_supported_symbols[symbol] = bool(supported)
            return self._dom_supported_symbols[symbol]
        except Exception as exc:
            logger.debug("DOM check error for %s: %s", symbol, exc)
            self._dom_supported_symbols[symbol] = False
            return False

    async def fetch_dom_books(self, symbol: str) -> Optional[Sequence[Any]]:
        """Fetch current L2 DOM entries for symbol with strict timeout, returning None on unavailability."""
        if not await self.check_dom_support(symbol) or self.mt5_client is None:
            return None
        try:
            async with asyncio.timeout(self.timeout_seconds):
                books = await self.mt5_client.market_book_get(symbol)
            return list(books) if books else None
        except Exception as exc:
            logger.debug("DOM book fetch error for %s: %s", symbol, exc)
            return None
