# ==============================================================================
# File: scrapers/news/rss_theblock.py
# ==============================================================================

"""The Block institutional crypto, ETF, and regulatory news RSS scraper."""

from monika.infrastructure.data_ingestion.scrapers.news.rss_base import RssBaseScraper


class TheBlockRssScraper(RssBaseScraper):
    def __init__(self):
        super().__init__(
            source_name="the_block_crypto",
            feed_url="https://www.theblock.co/rss.xml",
            stale_threshold_days=7,
        )
