# ==============================================================================
# File: domain/ports/market_data_feed_port.py
# ==============================================================================

"""
Canonical Domain Port #3: Market Data Feed & External Ingestion Port.

Encapsulates live/historical macro fetchers, scrapers, web search/reader,
academic search, prediction markets, data feed circuit breakers, and bar validators.
"""

from __future__ import annotations

from typing import Any, Dict, Optional, Protocol, runtime_checkable


@runtime_checkable
class MarketDataFeedPort(Protocol):
    """Canonical gateway for all external market data, macro, news, and sentiment feeds."""

    def create_fetcher(self, name: str, *args: Any, **kwargs: Any) -> Any:
        """Instantiate a named data source fetcher or scraper (e.g. 'vix', 'dxy', 'cot', 'calendar_investing')."""
        ...

    def get_fetcher_class(self, name: str) -> Any:
        """Return a named data source or scraper class/function."""
        ...

    def get_web_search(self, *args: Any, **kwargs: Any) -> Any:
        """Return WebSearch service instance."""
        ...

    def get_web_reader(self, *args: Any, **kwargs: Any) -> Any:
        """Return WebReader service instance."""
        ...

    def get_academic_search(self, *args: Any, **kwargs: Any) -> Any:
        """Return AcademicSearchClient instance."""
        ...

    def get_prediction_market_client(self, *args: Any, **kwargs: Any) -> Any:
        """Return PredictionMarketClient instance."""
        ...

    def get_circuit_breaker(self) -> Any:
        """Return data feed circuit breaker."""
        ...

    def get_validators(self) -> Any:
        """Return market data validators module/facade."""
        ...

    def get_scraper_adapters(self) -> Any:
        """Return scraper-to-persistence adapters facade."""
        ...

    def get_browser_profile_reaper(self) -> Any:
        """Return browser scraper profile reaper utility."""
        ...


_MARKET_DATA_FEED_PORT: Optional[MarketDataFeedPort] = None


def register_market_data_feed_port(port: MarketDataFeedPort) -> None:
    """Register the canonical MarketDataFeedPort from bootstrap."""
    global _MARKET_DATA_FEED_PORT
    _MARKET_DATA_FEED_PORT = port


def get_market_data_feed_port() -> MarketDataFeedPort:
    """Return the registered MarketDataFeedPort (fail-closed if unregistered)."""
    if _MARKET_DATA_FEED_PORT is None:
        raise RuntimeError("MarketDataFeedPort is not registered in domain.ports.market_data_feed_port")
    return _MARKET_DATA_FEED_PORT


__all__ = [
    "MarketDataFeedPort",
    "register_market_data_feed_port",
    "get_market_data_feed_port",
]
