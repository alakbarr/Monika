# ==============================================================================
# File: scrapers/news/rss_actionforex.py
# ==============================================================================

"""ActionForex real-time FX macro and technical commentary RSS scraper."""

from monika.infrastructure.data_ingestion.scrapers.news.rss_base import RssBaseScraper


class ActionForexRssScraper(RssBaseScraper):
    def __init__(self):
        super().__init__(
            source_name="actionforex",
            feed_url="https://www.actionforex.com/feed/",
            stale_threshold_days=7,
        )
