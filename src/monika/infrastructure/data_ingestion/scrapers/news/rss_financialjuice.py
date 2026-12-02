# ==============================================================================
# File: scrapers/news/rss_financialjuice.py
# ==============================================================================

"""Real-time macro/FX squawk RSS scraper via FinancialJuice public feed."""

from monika.infrastructure.data_ingestion.scrapers.news.rss_base import RssBaseScraper


class FinancialJuiceRssScraper(RssBaseScraper):
    def __init__(self):
        super().__init__(
            source_name="financialjuice",
            feed_url="https://www.financialjuice.com/feed.ashx?xy=rss",
            stale_threshold_days=7,
        )
