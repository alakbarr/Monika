# ==============================================================================
# File: scrapers/news/rss_rba.py
# ==============================================================================

"""Reserve Bank of Australia official RSS feeds (Speeches & Monetary Policy Media Releases). Critical for AUDUSD."""

from __future__ import annotations

from monika.infrastructure.data_ingestion.scrapers.news.rss_base import _FALLBACK_UA, RssBaseScraper


class RbaRssScraper(RssBaseScraper):
    def __init__(self):
        super().__init__(
            source_name="rba_official",
            feed_url="https://www.rba.gov.au/rss/rss-cb-media-releases.xml",
            user_agent=_FALLBACK_UA,
            extra_feed_urls=("https://www.rba.gov.au/rss/rss-cb-speeches.xml",),
            stale_threshold_days=45,
        )
        self.feed_urls = [self.feed_url, *self.extra_feed_urls]
