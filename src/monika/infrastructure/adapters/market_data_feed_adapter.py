# ==============================================================================
# File: infrastructure/adapters/market_data_feed_adapter.py
# ==============================================================================

"""Concrete Infrastructure Adapter for Canonical Domain Port #3 (MarketDataFeedPort)."""

from __future__ import annotations

from typing import Optional

from monika.domain.ports.market_data_feed_port import (
    FeedCircuitSnapshot,
    MarketDataFeedPort,
    PredictionMarketSnapshot,
    WebDocumentSnapshot,
    WebSearchResult,
)
from monika.infrastructure.data_ingestion.scrapers.profile_reaper import BrowserProfileReaper
from monika.infrastructure.data_ingestion.sources.academic_search import AcademicSearchClient
from monika.infrastructure.data_ingestion.sources.circuit_breaker import (
    DataFeedCircuitBreaker,
    get_data_feed_circuit_breaker,
)
from monika.infrastructure.data_ingestion.sources.prediction_market import PredictionMarketClient
from monika.infrastructure.data_ingestion.sources.web_reader import WebReader
from monika.infrastructure.data_ingestion.sources.web_search import WebSearchService, get_web_search_service


class InfrastructureMarketDataFeedAdapter(MarketDataFeedPort):
    """Concrete typed MarketDataFeedPort wrapping web search, web reader, academic, prediction markets, and feed breaker."""

    def __init__(
        self,
        *,
        search_service: Optional[WebSearchService] = None,
        web_reader: Optional[WebReader] = None,
        academic_client: Optional[AcademicSearchClient] = None,
        prediction_client: Optional[PredictionMarketClient] = None,
        circuit_breaker: Optional[DataFeedCircuitBreaker] = None,
    ) -> None:
        self._search = search_service
        self._reader = web_reader
        self._academic = academic_client
        self._prediction = prediction_client
        self._breaker = circuit_breaker

    def _get_breaker(self) -> DataFeedCircuitBreaker:
        if self._breaker is None:
            self._breaker = get_data_feed_circuit_breaker()
        return self._breaker

    async def search_web(
        self,
        query: str,
        *,
        max_results: int = 5,
        topic: str = "general",
    ) -> list[WebSearchResult]:
        svc = self._search or get_web_search_service()
        raw = await svc.search(query=query, topic=topic, max_results=max_results)
        items = raw.get("results", []) if isinstance(raw, dict) else []
        out: list[WebSearchResult] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            out.append(
                WebSearchResult(
                    title=str(item.get("title") or ""),
                    url=str(item.get("url") or ""),
                    snippet=str(item.get("content") or item.get("snippet") or ""),
                    source=str(item.get("source") or raw.get("provider") or ""),
                    published_at=str(item["published_date"]) if item.get("published_date") else None,
                )
            )
        return out

    async def read_web_url(self, url: str) -> WebDocumentSnapshot:
        reader = self._reader or WebReader()
        raw = await reader.read_url(url)
        if not isinstance(raw, dict):
            return WebDocumentSnapshot(
                url=url, title="", content="", succeeded=False, status_code=0, error="invalid_response"
            )
        err = raw.get("error")
        content = str(raw.get("content") or raw.get("text") or "")
        return WebDocumentSnapshot(
            url=str(raw.get("url") or url),
            title=str(raw.get("title") or ""),
            content=content,
            succeeded=err is None and bool(content),
            status_code=int(raw.get("status_code") or (200 if err is None else 0)),
            error=str(err) if err is not None else None,
        )

    async def search_academic(self, query: str, *, max_results: int = 5) -> list[WebSearchResult]:
        client = self._academic or AcademicSearchClient()
        raw = await client.search_papers(query=query, max_results=max_results)
        papers = raw.get("papers", []) if isinstance(raw, dict) else []
        out: list[WebSearchResult] = []
        for paper in papers:
            if not isinstance(paper, dict):
                continue
            out.append(
                WebSearchResult(
                    title=str(paper.get("title") or ""),
                    url=str(paper.get("url") or paper.get("link") or ""),
                    snippet=str(paper.get("summary") or paper.get("abstract") or ""),
                    source="arxiv",
                    published_at=str(paper["published"]) if paper.get("published") else None,
                )
            )
        return out

    async def fetch_prediction_markets(self, *, limit: int = 10) -> list[PredictionMarketSnapshot]:
        client = self._prediction or PredictionMarketClient()
        raw_events = await client.fetch_macro_events(limit=limit)
        out: list[PredictionMarketSnapshot] = []
        for ev in raw_events:
            if not isinstance(ev, dict):
                continue
            prob_raw = ev.get("probability", ev.get("yes_price", 0.0))
            vol_raw = ev.get("volume", ev.get("volume_usd", 0.0))
            out.append(
                PredictionMarketSnapshot(
                    event_id=str(ev.get("id") or ev.get("market_id") or ""),
                    question=str(ev.get("question") or ev.get("title") or ""),
                    probability=float(prob_raw) if isinstance(prob_raw, (int, float)) else 0.0,
                    volume_usd=float(vol_raw) if isinstance(vol_raw, (int, float)) else 0.0,
                    metadata={str(k): v for k, v in ev.items()},
                )
            )
        return out

    def check_feed_circuit(self, feed_name: str) -> FeedCircuitSnapshot:
        breaker = self._get_breaker()
        status = breaker.check_feed(feed_name)
        age = status.get("age_seconds")
        return FeedCircuitSnapshot(
            feed_name=feed_name,
            is_tripped=bool(breaker.is_tripped(feed_name)),
            is_stale=bool(status.get("is_stale", False)),
            age_seconds=float(age) if isinstance(age, (int, float)) else None,
            reason=str(status.get("reason") or ""),
        )

    def record_feed_heartbeat(self, feed_name: str, *, metadata: Optional[dict[str, object]] = None) -> None:
        self._get_breaker().record_feed_heartbeat(feed_name, metadata=dict(metadata) if metadata else None)

    def trip_feed_circuit(self, feed_name: str, reason: str, *, cooldown_seconds: float = 300.0) -> bool:
        return bool(self._get_breaker().trip(feed_name, reason=reason, cooldown_seconds=cooldown_seconds))

    def reap_stale_scraper_profiles(self, *, max_age_days: float = 7.0) -> int:
        return int(BrowserProfileReaper.prune_stale_test_profiles(max_age_days=max_age_days))


__all__ = ["InfrastructureMarketDataFeedAdapter"]
