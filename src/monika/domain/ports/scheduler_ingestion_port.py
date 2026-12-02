# ==============================================================================
# File: domain/ports/scheduler_ingestion_port.py
# ==============================================================================

"""
Typed Domain External Ingestion & Scraper Factory Port for Market, Macro, Calendar,
and Scraper Schedulers (PR R3.3 Wave B3 — Cluster S1).
"""

from __future__ import annotations

from typing import Mapping, Optional, Protocol, runtime_checkable


@runtime_checkable
class SchedulerIngestionPort(Protocol):
    """Typed gateway constructing external macro fetchers, calendar/news/RSS scrapers, and cleanup helpers."""

    def create_macro_fetcher(
        self,
        source_name: str,
        tx: object,
        *,
        settings: Optional[Mapping[str, object]] = None,
    ) -> object:
        """Instantiate a named macro/sentiment data fetcher or macro trigger router bound to `tx`."""
        ...

    def create_calendar_scraper(
        self,
        source: str,
        *,
        headless: bool = True,
        lazy_browser: bool = True,
        profile_name: Optional[str] = None,
    ) -> object:
        """Instantiate an economic calendar scraper ('investing', 'forexfactory', 'finnhub')."""
        ...

    def fetch_forexfactory_direct(
        self,
        *,
        max_cache_age: Optional[int] = None,
        ignore_cache: bool = False,
    ) -> list[object]:
        """Fetch economic calendar events directly from the fast HTTP ForexFactory feed."""
        ...

    async def afetch_forexfactory_direct(
        self,
        *,
        max_cache_age: Optional[int] = None,
        ignore_cache: bool = False,
    ) -> list[object]:
        """Async HTTP fetch of economic calendar events directly from the ForexFactory feed."""
        ...

    def create_news_scraper(
        self,
        source: str,
        *,
        headless: bool = True,
        list_url: Optional[str] = None,
        channels: Optional[list[str] | tuple[str, ...]] = None,
    ) -> object:
        """Instantiate a browser/API/OSINT scraper ('tradingview', 'kitco', 'fedwatch', 'twitter', 'telegram_osint')."""
        ...

    def list_rss_scraper_factories(
        self,
        enabled_sources: Mapping[str, object],
    ) -> list[tuple[str, object]]:
        """Return `(name, scraper_class)` pairs for enabled RSS news feeds."""
        ...

    def kill_scraper_process_tree(self, pid: int) -> None:
        """Forcibly terminate a lingering browser scraper process tree by PID."""
        ...


__all__ = ["SchedulerIngestionPort"]
