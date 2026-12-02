import pytest
from monika.infrastructure.data_ingestion.scrapers.news.rss_marketwatch import MarketwatchRssScraper


def test_init():
    scraper = MarketwatchRssScraper()
    assert scraper.source_name == "marketwatch_pulse"
    assert scraper.feed_url == "https://feeds.content.dowjones.io/public/rss/mw_marketpulse"
    assert scraper.fallback_urls == ("https://feeds.marketwatch.com/marketwatch/marketpulse/",)
