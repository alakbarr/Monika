# ==============================================================================
# File: domain/ports/market_data_feed_port.py
# ==============================================================================

"""
Canonical Domain Port #3: Market Data Feed & External Ingestion Port.

Defines strictly typed domain protocols and immutable DTOs for external web search,
web document extraction, academic search, prediction markets, feed circuit-breakers,
and headless scraper profile maintenance. Pure bar validation logic resides in
`monika.domain.market.feed_validators`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional, Protocol, runtime_checkable


@dataclass(frozen=True)
class WebSearchResult:
    """Single normalized web or academic search hit."""

    title: str
    url: str
    snippet: str
    source: str = ""
    published_at: Optional[str] = None


@dataclass(frozen=True)
class WebDocumentSnapshot:
    """Normalized content extracted from a remote web URL."""

    url: str
    title: str
    content: str
    succeeded: bool
    status_code: int = 200
    error: Optional[str] = None


@dataclass(frozen=True)
class PredictionMarketSnapshot:
    """Normalized prediction market macro probability contract."""

    event_id: str
    question: str
    probability: float
    volume_usd: float = 0.0
    metadata: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class FeedCircuitSnapshot:
    """Health and trip state of an external data feed circuit breaker."""

    feed_name: str
    is_tripped: bool
    is_stale: bool
    age_seconds: Optional[float] = None
    reason: str = ""


@runtime_checkable
class MarketDataFeedPort(Protocol):
    """Canonical typed gateway for external web, research, prediction-market, and feed-health I/O."""

    async def search_web(
        self,
        query: str,
        *,
        max_results: int = 5,
        topic: str = "general",
    ) -> list[WebSearchResult]:
        """Execute a web search and return normalized hits."""
        ...

    async def read_web_url(self, url: str) -> WebDocumentSnapshot:
        """Fetch and extract readable text from `url` under SSRF protections."""
        ...

    async def search_academic(self, query: str, *, max_results: int = 5) -> list[WebSearchResult]:
        """Search academic preprints/papers and return normalized hits."""
        ...

    async def fetch_prediction_markets(self, *, limit: int = 10) -> list[PredictionMarketSnapshot]:
        """Fetch active macro prediction market probability contracts."""
        ...

    def check_feed_circuit(self, feed_name: str) -> FeedCircuitSnapshot:
        """Inspect staleness and circuit-breaker trip status for `feed_name`."""
        ...

    def record_feed_heartbeat(self, feed_name: str, *, metadata: Optional[dict[str, object]] = None) -> None:
        """Record a fresh heartbeat for `feed_name` on the feed circuit breaker."""
        ...

    def trip_feed_circuit(self, feed_name: str, reason: str, *, cooldown_seconds: float = 300.0) -> bool:
        """Trip the circuit breaker for `feed_name`."""
        ...

    def reap_stale_scraper_profiles(self, *, max_age_days: float = 7.0) -> int:
        """Remove expired ephemeral browser scraper profiles and return deleted count."""
        ...


__all__ = [
    "FeedCircuitSnapshot",
    "MarketDataFeedPort",
    "PredictionMarketSnapshot",
    "WebDocumentSnapshot",
    "WebSearchResult",
]
