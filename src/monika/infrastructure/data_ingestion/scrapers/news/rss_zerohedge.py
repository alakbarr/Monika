# ==============================================================================
# File: scrapers/news/rss_zerohedge.py
# ==============================================================================

"""ZeroHedge macro, rates, and geopolitical news RSS scraper."""

from monika.infrastructure.data_ingestion.scrapers.news.rss_base import RssBaseScraper


class ZeroHedgeRssScraper(RssBaseScraper):
    def __init__(self):
        super().__init__(
            source_name="zerohedge",
            feed_url="https://feeds.feedburner.com/zerohedge/feed",
            stale_threshold_days=7,
        )
