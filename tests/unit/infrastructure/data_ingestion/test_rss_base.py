from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from monika.core.security.ssrf_guard import SSRFViolationError
from monika.infrastructure.data_ingestion.scrapers.models import ScraperFetchError
from monika.infrastructure.data_ingestion.scrapers.news.rss_base import RssBaseScraper


class TestRssBaseScraper:
    def test_fetch_news_summary_only(self):
        mock_feedparser = MagicMock()
        mock_feed = MagicMock()
        mock_feed.entries = [
            {
                "link": "https://example.com/1",
                "title": "News 1",
                "published": "2023-01-01",
                "summary": "This is news 1",
            },
            {
                "link": "https://example.com/2",
                "title": "News 2",
                "pubDate": "2023-01-02",
                "description": [{"value": "<b>News 2 desc</b>"}],
            },
            {"title": "News 3"},
        ]
        mock_feedparser.parse.return_value = mock_feed

        scraper = RssBaseScraper("Test", "https://example.com/feed.xml")

        with (
            patch(
                "monika.infrastructure.data_ingestion.scrapers.news.rss_base.validate_request_url",
                side_effect=lambda u: u,
            ),
            patch.dict("sys.modules", {"feedparser": mock_feedparser}),
        ):
            news = scraper.fetch_news(limit=2)

        assert len(news) == 2
        assert news[0].title == "News 1"
        assert news[0].url == "https://example.com/1"
        assert news[0].summary == "This is news 1"

        assert news[1].title == "News 2"
        assert news[1].summary == "News 2 desc"
        assert news[1].timestamp == "2023-01-02"

    def test_fetch_news_updated_date_fallback(self):
        mock_feedparser = MagicMock()
        mock_feed = MagicMock()
        mock_feed.status = 200
        mock_feed.entries = [
            {
                "link": "https://example.com/dc",
                "title": "Dublin Core News",
                "updated": "2026-09-29T14:30:00+10:00",
                "description": "Rate hike decision",
            }
        ]
        mock_feedparser.parse.return_value = mock_feed
        scraper = RssBaseScraper("TestDC", "https://example.com/feed.xml")

        with (
            patch(
                "monika.infrastructure.data_ingestion.scrapers.news.rss_base.validate_request_url",
                side_effect=lambda u: u,
            ),
            patch.dict("sys.modules", {"feedparser": mock_feedparser}),
        ):
            news = scraper.fetch_news(limit=1)

        assert len(news) == 1
        assert news[0].title == "Dublin Core News"
        assert news[0].timestamp == "2026-09-29T04:30:00Z"

    def test_fetch_news_403_retry_fallback(self):
        mock_feedparser = MagicMock()
        first_feed = MagicMock()
        first_feed.status = 403
        first_feed.entries = []

        second_feed = MagicMock()
        second_feed.status = 200
        second_feed.entries = [
            {
                "link": "https://example.com/recovered",
                "title": "Recovered News",
                "pubDate": "2026-09-30",
                "summary": "Recovered after 403",
            }
        ]
        mock_feedparser.parse.side_effect = [first_feed, second_feed]
        scraper = RssBaseScraper("Test403", "https://example.com/feed.xml")

        with (
            patch(
                "monika.infrastructure.data_ingestion.scrapers.news.rss_base.validate_request_url",
                side_effect=lambda u: u,
            ),
            patch.dict("sys.modules", {"feedparser": mock_feedparser}),
        ):
            news = scraper.fetch_news(limit=1)

        assert len(news) == 1
        assert news[0].title == "Recovered News"
        assert mock_feedparser.parse.call_count == 2

    def test_fetch_news_benign_encoding_override_does_not_warn(self, caplog):
        import logging

        class CharacterEncodingOverride(Exception):
            pass

        mock_feedparser = MagicMock()
        mock_feed = MagicMock()
        mock_feed.status = 200
        mock_feed.bozo = 1
        mock_feed.bozo_exception = CharacterEncodingOverride("document declared as us-ascii, but parsed as utf-8")
        mock_feed.entries = [
            {
                "link": "https://www.federalreserve.gov/newsevents/pressreleases/monetary20261026a.htm",
                "title": "Federal Reserve issues FOMC statement",
                "pubDate": "2026-10-26",
                "summary": "Policy rate decision",
            }
        ]
        mock_feedparser.parse.return_value = mock_feed
        scraper = RssBaseScraper("federal_reserve_official", "https://www.federalreserve.gov/feeds/press_all.xml")

        with (
            caplog.at_level(logging.WARNING),
            patch(
                "monika.infrastructure.data_ingestion.scrapers.news.rss_base.validate_request_url",
                side_effect=lambda u: u,
            ),
            patch.dict("sys.modules", {"feedparser": mock_feedparser}),
        ):
            news = scraper.fetch_news(limit=5)

        assert len(news) == 1
        assert not any("bozo exception" in rec.message for rec in caplog.records)

    def test_fetch_news_blocks_private_ssrf_url(self):
        scraper = RssBaseScraper("SSRFTest", "http://127.0.0.1:8080/internal-feed.xml")
        assert scraper.fetch_news(limit=5) == []

    @pytest.mark.asyncio
    async def test_afetch_news_parses_rss_safely_without_xxe(self):
        xxe_payload = b"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE foo [ <!ENTITY xxe SYSTEM "file:///etc/passwd"> ]>
<rss version="2.0">
  <channel>
    <item>
      <title>Fed Hold &xxe;</title>
      <link>https://www.federalreserve.gov/release1</link>
      <pubDate>2026-10-26T14:00:00+00:00</pubDate>
      <description>&lt;b&gt;Policy held steady&lt;/b&gt;</description>
    </item>
  </channel>
</rss>"""
        mock_factory = MagicMock()
        mock_factory.fetch_public_url = AsyncMock(return_value=(200, "application/rss+xml", xxe_payload))
        scraper = RssBaseScraper("FED", "https://www.federalreserve.gov/feeds/press_all.xml")

        with patch(
            "monika.infrastructure.data_ingestion.scrapers.news.rss_base.HttpClientFactory.get_instance",
            return_value=mock_factory,
        ):
            items = await scraper.afetch_news(limit=5)

        assert len(items) == 1
        assert "/etc/passwd" not in items[0].title
        assert items[0].summary == "Policy held steady"
        assert items[0].timestamp == "2026-10-26T14:00:00Z"

    @pytest.mark.asyncio
    async def test_afetch_news_raises_on_http_error_or_ssrf(self):
        mock_factory = MagicMock()
        mock_factory.fetch_public_url = AsyncMock(return_value=(502, "text/plain", b"Bad Gateway"))
        scraper = RssBaseScraper("FED", "https://www.federalreserve.gov/feeds/press_all.xml")

        with patch(
            "monika.infrastructure.data_ingestion.scrapers.news.rss_base.HttpClientFactory.get_instance",
            return_value=mock_factory,
        ):
            with pytest.raises(ScraperFetchError, match="HTTP 502"):
                await scraper.afetch_news(limit=5)

        mock_factory.fetch_public_url = AsyncMock(side_effect=SSRFViolationError("private ip"))
        with patch(
            "monika.infrastructure.data_ingestion.scrapers.news.rss_base.HttpClientFactory.get_instance",
            return_value=mock_factory,
        ):
            with pytest.raises(ScraperFetchError, match="SSRF"):
                await scraper.afetch_news(limit=5)
