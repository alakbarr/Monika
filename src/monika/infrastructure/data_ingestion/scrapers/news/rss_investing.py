# ==============================================================================
# File: scrapers/news/rss_investing.py
# ==============================================================================

from monika.infrastructure.data_ingestion.scrapers.news.rss_base import RssBaseScraper


class InvestingRssScraper(RssBaseScraper):
    def __init__(self):
        super().__init__(
            source_name="investing_world_news",
            feed_url="https://www.investing.com/rss/news_1.rss",
            extra_feed_urls=(
                "https://www.investing.com/rss/news_11.rss",
                "https://www.investing.com/rss/news_14.rss",
                "https://www.investing.com/rss/news_301.rss",
            ),
        )
