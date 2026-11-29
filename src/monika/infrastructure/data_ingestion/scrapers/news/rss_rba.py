# ==============================================================================
# File: scrapers/news/rss_rba.py
# ==============================================================================

"""Reserve Bank of Australia official RSS feeds (Speeches & Monetary Policy Media Releases). Critical for AUDUSD."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence, Set as AbstractSet
from typing import List, Optional

from monika.infrastructure.data_ingestion.scrapers.models import ScrapedNews
from monika.infrastructure.data_ingestion.scrapers.news.rss_base import _FALLBACK_UA, RssBaseScraper


class RbaRssScraper(RssBaseScraper):
    def __init__(self):
        super().__init__(
            source_name="rba_official",
            feed_url="https://www.rba.gov.au/rss/rss-cb-media-releases.xml",
            user_agent=_FALLBACK_UA,
        )
        self.feed_urls = [
            "https://www.rba.gov.au/rss/rss-cb-media-releases.xml",
            "https://www.rba.gov.au/rss/rss-cb-speeches.xml",
        ]

    async def afetch_news(
        self,
        limit: int = 30,
        fetch_full_text: bool = False,
        feed_url: Optional[str] = None,
        *,
        url_dedup_fn: Optional[Callable[[Sequence[str]], Awaitable[AbstractSet[str]]]] = None,
    ) -> List[ScrapedNews]:
        urls = [feed_url] if feed_url else self.feed_urls
        all_news: List[ScrapedNews] = []
        seen_urls: set[str] = set()
        per_feed_limit = max(10, limit // len(urls))
        for url in urls:
            items = await super().afetch_news(
                limit=per_feed_limit,
                fetch_full_text=fetch_full_text,
                feed_url=url,
                url_dedup_fn=url_dedup_fn,
            )
            for item in items:
                if item.url not in seen_urls:
                    seen_urls.add(item.url)
                    all_news.append(item)
        return all_news[:limit]

    def fetch_news(
        self,
        limit: int = 30,
        fetch_full_text: bool = False,
        feed_url: Optional[str] = None,
    ) -> List[ScrapedNews]:
        urls = [feed_url] if feed_url else self.feed_urls
        all_news: List[ScrapedNews] = []
        seen_urls: set[str] = set()
        per_feed_limit = max(10, limit // len(urls))
        for url in urls:
            items = super().fetch_news(limit=per_feed_limit, fetch_full_text=fetch_full_text, feed_url=url)
            for item in items:
                if item.url not in seen_urls:
                    seen_urls.add(item.url)
                    all_news.append(item)
        return all_news[:limit]
