# ==============================================================================
# File: scrapers/news/rss_aljazeera.py
# ==============================================================================

"""Al Jazeera global and Middle East geopolitical news RSS scraper."""

from monika.infrastructure.data_ingestion.scrapers.news.rss_base import RssBaseScraper


class AlJazeeraRssScraper(RssBaseScraper):
    def __init__(self):
        super().__init__(
            source_name="aljazeera_world",
            feed_url="https://www.aljazeera.com/xml/rss/all.xml",
            stale_threshold_days=7,
        )
