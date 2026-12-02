# ==============================================================================
# File: scrapers/news/rss_marketwatch.py
# ==============================================================================

from monika.infrastructure.data_ingestion.scrapers.news.rss_base import RssBaseScraper


class MarketwatchRssScraper(RssBaseScraper):
    def __init__(self):
        super().__init__(
            source_name="marketwatch_pulse",
            feed_url="https://feeds.content.dowjones.io/public/rss/mw_topstories",
            extra_feed_urls=("https://feeds.content.dowjones.io/public/rss/mw_bulletins",),
            fallback_urls=("https://feeds.marketwatch.com/marketwatch/topstories/",),
        )
