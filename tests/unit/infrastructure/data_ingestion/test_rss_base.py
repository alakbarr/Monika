from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from monika.core.security.ssrf_guard import SSRFViolationError
from monika.infrastructure.data_ingestion.scrapers.models import ScraperFetchError, ScraperRateLimitError
from monika.infrastructure.data_ingestion.scrapers.news.rss_base import RssBaseScraper, _extract_error_snippet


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

    @pytest.mark.asyncio
    async def test_afetch_news_transient_retry_and_fallback_recovery(self):
        rss_xml = (
            b'<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>'
            b"<item><title>Fallback Story</title><link>https://example.com/fb</link>"
            b"<pubDate>2026-12-02T00:00:00Z</pubDate><description>Recovered</description></item>"
            b"</channel></rss>"
        )
        scraper = RssBaseScraper(
            "MW",
            "https://primary.example/rss",
            fallback_urls=("https://fallback.example/rss",),
        )

        # 1. Transient 502 recovers on retry
        mock_factory = MagicMock()
        mock_factory.fetch_public_url = AsyncMock(
            side_effect=[
                (502, "text/plain", b"Bad Gateway"),
                (200, "application/xml", rss_xml),
            ]
        )
        with (
            patch(
                "monika.infrastructure.data_ingestion.scrapers.news.rss_base.HttpClientFactory.get_instance",
                return_value=mock_factory,
            ),
            patch("monika.infrastructure.data_ingestion.scrapers.news.rss_base.asyncio.sleep", new_callable=AsyncMock),
        ):
            items = await scraper.afetch_news(limit=5)
        assert len(items) == 1
        assert items[0].title == "Fallback Story"

        # 2. Primary 400 falls back to fallback_urls and succeeds
        mock_factory.fetch_public_url = AsyncMock(
            side_effect=[
                (400, "text/html", b"<html>Error: host not found</html>"),
                (200, "application/xml", rss_xml),
            ]
        )
        with patch(
            "monika.infrastructure.data_ingestion.scrapers.news.rss_base.HttpClientFactory.get_instance",
            return_value=mock_factory,
        ):
            items = await scraper.afetch_news(limit=5)
        assert len(items) == 1
        assert mock_factory.fetch_public_url.await_args_list[1].args[0] == "https://fallback.example/rss"

        # 3. Primary and fallback both fail -> raises last error, and single-URL 400 includes sanitized snippet
        mock_factory.fetch_public_url = AsyncMock(
            side_effect=[
                (400, "text/html", b"<html>Error: host not found</html>"),
                (404, "text/plain", b""),
            ]
        )
        with patch(
            "monika.infrastructure.data_ingestion.scrapers.news.rss_base.HttpClientFactory.get_instance",
            return_value=mock_factory,
        ):
            with pytest.raises(ScraperFetchError, match="HTTP 404"):
                await scraper.afetch_news(limit=5)

        single = RssBaseScraper("MW", "https://primary.example/rss")
        mock_factory.fetch_public_url = AsyncMock(
            return_value=(400, "text/html", b"<html>Error: host not found</html>")
        )
        with patch(
            "monika.infrastructure.data_ingestion.scrapers.news.rss_base.HttpClientFactory.get_instance",
            return_value=mock_factory,
        ):
            with pytest.raises(ScraperFetchError, match=r"HTTP 400 \(Error: host not found\)"):
                await single.afetch_news(limit=5)

    def test_fetch_news_sync_fallback_urls(self):
        mock_feedparser = MagicMock()
        bad_feed = MagicMock(status=400, entries=[])
        ok_feed = MagicMock(
            status=200,
            bozo=0,
            entries=[
                {
                    "link": "https://example.com/sync-fb",
                    "title": "Sync Fallback",
                    "pubDate": "2026-12-02",
                    "summary": "Ok",
                }
            ],
        )
        scraper = RssBaseScraper(
            "MW",
            "https://primary.example/rss",
            fallback_urls=("https://fallback.example/rss",),
        )
        with (
            patch(
                "monika.infrastructure.data_ingestion.scrapers.news.rss_base.validate_request_url",
                side_effect=lambda u: u,
            ),
            patch.dict("sys.modules", {"feedparser": mock_feedparser}),
        ):
            mock_feedparser.parse.side_effect = [bad_feed, ok_feed]
            items = scraper.fetch_news(limit=5)
            assert len(items) == 1
            assert items[0].title == "Sync Fallback"

            mock_feedparser.parse.side_effect = [bad_feed, bad_feed]
            assert scraper.fetch_news(limit=5) == []

    def test_extract_error_snippet_strips_closed_and_unclosed_style_and_script(self):
        closed_body = (
            b"<html><head><title>Vercel Security Checkpoint</title>"
            b"<style>.spinner[data-astro]{display:flex}</style>"
            b"<script>window.__challenge=1;</script></head>"
            b"<body><p>Blocked</p></body></html>"
        )
        snip = _extract_error_snippet(closed_body)
        assert "Vercel Security Checkpoint" in snip
        assert ".spinner" not in snip
        assert "window.__challenge" not in snip

        unclosed_body = (
            b"<html><head><title>Vercel Security Checkpoint</title><style>"
            + (b".x{display:none}" * 700)
            + b"</style></head><body>Hi</body></html>"
        )
        snip2 = _extract_error_snippet(unclosed_body)
        assert snip2 == "Vercel Security Checkpoint"
        assert ".x" not in snip2

    @pytest.mark.asyncio
    async def test_afetch_news_429_and_antibot_challenges_do_not_blind_retry(self):
        vercel_html = (
            b"<html><head><title>Vercel Security Checkpoint</title>"
            b"<style>.spinner{flex-direction:column}</style></head><body>Verify</body></html>"
        )
        scraper = RssBaseScraper("coindesk", "https://www.coindesk.com/arc/outboundfeeds/rss/")
        mock_factory = MagicMock()

        # 1. HTTP 429 HTML challenge -> zero 250ms retry, raises ScraperRateLimitError with clean snippet
        mock_factory.fetch_public_url = AsyncMock(return_value=(429, "text/html; charset=utf-8", vercel_html))
        with (
            patch(
                "monika.infrastructure.data_ingestion.scrapers.news.rss_base.HttpClientFactory.get_instance",
                return_value=mock_factory,
            ),
            patch(
                "monika.infrastructure.data_ingestion.scrapers.news.rss_base.asyncio.sleep",
                new_callable=AsyncMock,
            ) as sleep_mock,
        ):
            with pytest.raises(ScraperRateLimitError) as exc_info:
                await scraper.afetch_news(limit=5)
        assert exc_info.value.status_code == 429
        assert exc_info.value.is_antibot_challenge is True
        assert exc_info.value.is_rate_limited is True
        assert ".spinner" not in str(exc_info.value)
        assert mock_factory.fetch_public_url.await_count == 1
        sleep_mock.assert_not_awaited()

        # 2. HTTP 429 non-HTML JSON (empty/JSON body) -> zero retry, raises ScraperRateLimitError
        mock_factory.fetch_public_url = AsyncMock(return_value=(429, "application/json", b'{"err":"rate limit"}'))
        with patch(
            "monika.infrastructure.data_ingestion.scrapers.news.rss_base.HttpClientFactory.get_instance",
            return_value=mock_factory,
        ):
            with pytest.raises(ScraperRateLimitError) as exc_json:
                await scraper.afetch_news(limit=5)
        assert exc_json.value.status_code == 429
        assert exc_json.value.is_antibot_challenge is False
        assert mock_factory.fetch_public_url.await_count == 1

        # 3. HTTP 403 plain -> retries with fallback UA and recovers; 403 Cloudflare challenge -> NO retry
        rss_xml = (
            b'<?xml version="1.0"?><rss version="2.0"><channel>'
            b"<item><title>OK</title><link>https://example.com/ok</link></item></channel></rss>"
        )
        mock_factory.fetch_public_url = AsyncMock(
            side_effect=[
                (403, "text/plain", b"Forbidden"),
                (200, "application/rss+xml", rss_xml),
            ]
        )
        with patch(
            "monika.infrastructure.data_ingestion.scrapers.news.rss_base.HttpClientFactory.get_instance",
            return_value=mock_factory,
        ):
            items = await scraper.afetch_news(limit=5)
        assert len(items) == 1
        assert mock_factory.fetch_public_url.await_count == 2

        mock_factory.fetch_public_url = AsyncMock(
            return_value=(403, "text/html", b"<html><title>Just a moment...</title></html>")
        )
        with patch(
            "monika.infrastructure.data_ingestion.scrapers.news.rss_base.HttpClientFactory.get_instance",
            return_value=mock_factory,
        ):
            with pytest.raises(ScraperRateLimitError) as exc_cf:
                await scraper.afetch_news(limit=5)
        assert exc_cf.value.status_code == 403
        assert exc_cf.value.is_antibot_challenge is True
        assert mock_factory.fetch_public_url.await_count == 1

        # 4. HTTP 503 anti-bot challenge -> NO 250ms retry, raises ScraperRateLimitError
        mock_factory.fetch_public_url = AsyncMock(
            return_value=(503, "text/html", b"<html>cf-challenge verify you are human</html>")
        )
        with (
            patch(
                "monika.infrastructure.data_ingestion.scrapers.news.rss_base.HttpClientFactory.get_instance",
                return_value=mock_factory,
            ),
            patch(
                "monika.infrastructure.data_ingestion.scrapers.news.rss_base.asyncio.sleep",
                new_callable=AsyncMock,
            ) as sleep_mock_503,
        ):
            with pytest.raises(ScraperRateLimitError):
                await scraper.afetch_news(limit=5)
        assert mock_factory.fetch_public_url.await_count == 1
        sleep_mock_503.assert_not_awaited()

        # 5. Longer first body tag followed by shorter tag picks longest without overwriting
        multi_desc_xml = (
            b'<?xml version="1.0"?><rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">'
            b"<channel><item><title>Multi Body</title><link>https://example.com/mb</link>"
            b"<content:encoded>This is a much longer full article body text.</content:encoded>"
            b"<description>Short blurb</description></item></channel></rss>"
        )
        parsed = scraper.parse_xml_bytes(multi_desc_xml, limit=5)
        assert len(parsed) == 1
        assert parsed[0].summary == "This is a much longer full article body text."
