# ==============================================================================
# File: domain/ports/tool_market_runtime_port.py
# ==============================================================================

"""
Typed Domain Runtime Port for Market, Macro, News, Sentiment, and System Info Tool Handlers
(PR R3.4 Slice D).

Wraps external non-database scrapers, data fetchers, freshness validators, web/academic
search clients, and broker client/terminal compatibility helpers. Resolved via
`resolve_port("tool_market_runtime_port", ToolMarketRuntimePort)`.
"""

from __future__ import annotations

from datetime import datetime
from typing import Mapping, Optional, Protocol, Sequence, runtime_checkable


@runtime_checkable
class ToolMarketRuntimePort(Protocol):
    """Typed gateway for non-DB external fetchers, scrapers, validators, and broker runtime helpers."""

    def get_broker_client(
        self,
        settings: Optional[Mapping[str, object]] = None,
    ) -> Optional[object]:
        """Resolve the active broker client instance using optional settings."""
        ...

    def get_broker_terminal_info(
        self,
        *,
        require_bridge_available: bool = True,
    ) -> Optional[object]:
        """Fetch raw terminal info telemetry from the local/remote broker bridge if available."""
        ...

    def validate_ohlcv_freshness(
        self,
        bars: Sequence[Mapping[str, object]],
        *,
        symbol: str,
        reference_date: datetime,
        max_stale_days: int = 5,
    ) -> None:
        """Validate OHLCV bar freshness; raises on stale market data."""
        ...

    def create_data_fetcher(
        self,
        source_name: str,
        *,
        tx: Optional[object] = None,
        config: Optional[Mapping[str, object]] = None,
    ) -> object:
        """Instantiate a named macro/sentiment/commodity data fetcher optionally bound to `tx`."""
        ...

    def create_scraper(
        self,
        source_name: str,
        *,
        headless: bool = True,
        lazy_browser: bool = True,
        profile_name: Optional[str] = None,
    ) -> object:
        """Instantiate an external calendar or social scraper by `source_name`."""
        ...

    async def list_recent_twitter_news(
        self,
        *,
        query: str,
        hours_back: int = 24,
        limit: int = 10,
        tx: Optional[object] = None,
    ) -> list[dict[str, object]]:
        """Return recent persisted NewsItem rows where `source == 'twitter'` matching `query`."""
        ...

    def get_web_search_service(
        self,
        settings: Optional[Mapping[str, object]] = None,
    ) -> object:
        """Return the configured financial web search service."""
        ...

    def create_web_search_client(self) -> object:
        """Instantiate a standalone web search client for fallback lookups."""
        ...

    def create_web_reader(self, *, max_chars: int = 12000) -> object:
        """Instantiate a web URL content reader bounded to `max_chars`."""
        ...

    def create_academic_search_client(self) -> object:
        """Instantiate an academic paper search client (e.g. arXiv)."""
        ...


__all__ = ["ToolMarketRuntimePort"]
