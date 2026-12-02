# ==============================================================================
# File: scrapers/news/rss_bis.py
# ==============================================================================

"""Bank for International Settlements (BIS) global central bank speeches RSS scraper."""

from monika.infrastructure.data_ingestion.scrapers.news.rss_base import RssBaseScraper


class BisRssScraper(RssBaseScraper):
    def __init__(self):
        super().__init__(
            source_name="bis_central_banks",
            feed_url="https://www.bis.org/doclist/cbspeeches.rss",
            stale_threshold_days=45,
        )
