from __future__ import annotations

import json
import os
import socket
from unittest.mock import MagicMock, patch

import pytest

from monika.core.security.prompt_injection_scanner import PromptInjectionScanner
from monika.infrastructure.data_ingestion.scrapers.models import ScraperFetchError
from monika.infrastructure.data_ingestion.scrapers.news.tradingview_news import TradingViewNewsScraper


def _make_fake_page():
    page = MagicMock()
    page.process_id = None
    page.html = ""
    page.wait.ele_displayed.return_value = True
    return page


def _fake_getaddrinfo(*args, **kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", 443))]


class TestTradingViewNewsScraper:
    def setup_method(self):
        TradingViewNewsScraper.reset_http_failure_count()

    def teardown_method(self):
        TradingViewNewsScraper.reset_http_failure_count()

    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    def test_init_defaults_lazy_true_and_skips_browser_boot(self, mock_page_cls, _mock_opts):
        scraper = TradingViewNewsScraper()
        assert scraper.lazy is True
        assert scraper.page is None
        mock_page_cls.assert_not_called()

    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    @patch(
        "monika.infrastructure.data_ingestion.scrapers.news.tradingview_news.fetch_public_url_sync",
        return_value=(500, "text/plain", b""),
    )
    def test_fetch_news_fail_closed_without_browser(
        self, _mock_fetch_sync, mock_page_cls, _mock_opts, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("monika.infrastructure.data_ingestion.scrapers.news.tradingview_news.DATA_DIR", tmp_path)

        scraper = TradingViewNewsScraper()
        assert scraper.fetch_news() == []
        mock_page_cls.assert_not_called()
        with pytest.raises(ScraperFetchError):
            scraper.fetch_news(raise_on_error=True)
        mock_page_cls.assert_not_called()

    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    @patch("monika.infrastructure.data_ingestion.scrapers.news.tradingview_news.fetch_public_url_sync")
    def test_fetch_news_http_api_first_single_scan_no_browser(
        self, mock_fetch_sync, mock_page_cls, _mock_opts, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("monika.infrastructure.data_ingestion.scrapers.news.tradingview_news.DATA_DIR", tmp_path)
        payload = {
            "items": [
                {
                    "title": "Fed Holds Rates Steady",
                    "storyPath": "/news/123",
                    "provider": "Reuters",
                    "published": "2026-10-16T00:00:00Z",
                    "summary": "Fed decides to keep rates unchanged.",
                }
            ]
        }
        mock_fetch_sync.return_value = (200, "application/json", json.dumps(payload).encode("utf-8"))

        scan_inputs: list[str] = []
        orig_scan = PromptInjectionScanner.sanitize_or_block

        def _spy_scan(text: str, source: str = "external_data", threshold: float = 0.70) -> str:
            scan_inputs.append(text)
            return orig_scan(text, source=source, threshold=threshold)

        with patch.object(PromptInjectionScanner, "sanitize_or_block", side_effect=_spy_scan):
            scraper = TradingViewNewsScraper()
            news = scraper.fetch_news(limit=5)

        mock_page_cls.assert_not_called()
        assert len(news) == 1
        assert news[0].title == "Fed Holds Rates Steady"
        assert news[0].source == "Reuters"
        assert news[0].url == "https://www.tradingview.com/news/123"
        assert news[0].summary == "Fed decides to keep rates unchanged."
        assert (tmp_path / "news" / "tradingview.jsonl").exists()
        # Title + summary each scanned exactly once (no double scan!)
        assert scan_inputs == ["Fed Holds Rates Steady", "Fed decides to keep rates unchanged."]

    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    @patch(
        "monika.infrastructure.data_ingestion.scrapers.news.tradingview_news.fetch_public_url_sync",
        return_value=(500, "text/plain", b""),
    )
    def test_browser_fallback_requires_auth_watchlist_and_3_failures(
        self, _mock_fetch_sync, mock_page_cls, _mock_opts, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("monika.infrastructure.data_ingestion.scrapers.news.tradingview_news.DATA_DIR", tmp_path)
        sess_dir = tmp_path / "sessions"
        sess_dir.mkdir(parents=True)
        (sess_dir / "tv_session.json").write_text(json.dumps([{"name": "sessionid", "value": "abc"}]), encoding="utf-8")

        visited_urls: list[str] = []
        mock_page = _make_fake_page()
        mock_page.get.side_effect = lambda url, **kw: visited_urls.append(url)
        mock_page_cls.return_value = mock_page

        empty_card = MagicMock()
        mock_page.ele.side_effect = lambda sel, timeout=None: empty_card if "empty-state-cards" in sel else None

        a1 = MagicMock()
        parent_a = MagicMock()
        parent_a.attr.return_value = "/news/public-1"
        a1.parent.return_value = parent_a
        title_ele = MagicMock()
        title_ele.text = "This is a headline from public news flow"
        time_ele = MagicMock()
        time_ele.attr.return_value = "2026-10-16T00:00:00Z"
        body_ele = MagicMock()
        body_ele.text = "Body summary from public news flow"
        a1.ele.side_effect = lambda sel, timeout=None: (
            title_ele if "title" in sel else (time_ele if "time" in sel else body_ele)
        )
        mock_page.eles.side_effect = lambda sel, timeout=None: [a1] if "news-headline-card" in sel else []

        scraper = TradingViewNewsScraper(watchlist_id="12345")
        # Failures 1 & 2 stay fail-closed without booting Chromium
        assert scraper.fetch_news(limit=5) == []
        assert scraper.fetch_news(limit=5) == []
        mock_page_cls.assert_not_called()

        # Failure 3 triggers dormant browser fallback
        news = scraper.fetch_news(limit=5)
        mock_page_cls.assert_called_once()
        assert "https://www.tradingview.com/news-flow/" in visited_urls
        assert len(news) == 1
        assert news[0].title == "This is a headline from public news flow"

    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    @patch(
        "monika.infrastructure.data_ingestion.scrapers.news.tradingview_news.fetch_public_url_sync",
        return_value=(503, "text/plain", b""),
    )
    def test_no_browser_fallback_after_3_failures_without_auth_session(
        self, _mock_fetch_sync, mock_page_cls, _mock_opts, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("monika.infrastructure.data_ingestion.scrapers.news.tradingview_news.DATA_DIR", tmp_path)

        scraper = TradingViewNewsScraper(watchlist_id="12345")
        for _ in range(4):
            assert scraper.fetch_news(limit=5) == []
        mock_page_cls.assert_not_called()

    def test_fetch_news_aborts_when_closed(self):
        scraper = TradingViewNewsScraper()
        scraper.is_closed = True
        assert scraper.fetch_news(limit=5) == []

    def test_configurable_watchlist_id(self):
        s1 = TradingViewNewsScraper(watchlist_id="999999")
        assert s1.target_url == "https://www.tradingview.com/news-flow/?watchlist=999999"

        s2 = TradingViewNewsScraper(settings={"scraping": {"tradingview_watchlist_id": "888888"}})
        assert s2.target_url == "https://www.tradingview.com/news-flow/?watchlist=888888"

        with patch.dict(os.environ, {"TRADINGVIEW_WATCHLIST_ID": "777777"}):
            s3 = TradingViewNewsScraper()
            assert s3.target_url == "https://www.tradingview.com/news-flow/?watchlist=777777"

    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    @patch(
        "monika.infrastructure.data_ingestion.scrapers.news.tradingview_news.fetch_public_url_sync",
        return_value=(500, "text/plain", b""),
    )
    def test_browser_fallback_invalid_session_json_reverts_to_public_url(
        self, _mock_fetch_sync, mock_page_cls, _mock_opts, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("monika.infrastructure.data_ingestion.scrapers.news.tradingview_news.DATA_DIR", tmp_path)
        sess_dir = tmp_path / "sessions"
        sess_dir.mkdir(parents=True)
        (sess_dir / "tv_session.json").write_text("{invalid-json", encoding="utf-8")

        mock_page = _make_fake_page()
        mock_page_cls.return_value = mock_page
        mock_page.eles.return_value = []

        scraper = TradingViewNewsScraper(watchlist_id="12345")
        TradingViewNewsScraper.reset_http_failure_count()
        for _ in range(3):
            assert scraper.fetch_news(limit=5) == []
        # First fallback failed cookie injection and rewrote target_url to public news-flow
        assert scraper.target_url == "https://www.tradingview.com/news-flow/"
        # Second fallback hits target_url without 'watchlist=' directly
        TradingViewNewsScraper.reset_http_failure_count()
        for _ in range(3):
            assert scraper.fetch_news(limit=5) == []
        assert mock_page_cls.call_count == 1

    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    @patch("monika.core.security.ssrf_guard.socket.getaddrinfo", side_effect=_fake_getaddrinfo)
    @patch(
        "monika.infrastructure.data_ingestion.scrapers.news.tradingview_news.fetch_public_url_sync",
        return_value=(500, "text/plain", b""),
    )
    def test_browser_fallback_full_content_blocks_ssrf_article_url(
        self, _mock_fetch_sync, _mock_dns, mock_page_cls, _mock_opts, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("monika.infrastructure.data_ingestion.scrapers.news.tradingview_news.DATA_DIR", tmp_path)
        monkeypatch.setattr(
            "monika.infrastructure.data_ingestion.scrapers.news.tradingview_news.time.sleep", lambda s: None
        )
        sess_dir = tmp_path / "sessions"
        sess_dir.mkdir(parents=True)
        (sess_dir / "tv_session.json").write_text(json.dumps([{"name": "sessionid", "value": "abc"}]), encoding="utf-8")

        visited_urls: list[str] = []
        mock_page = _make_fake_page()
        mock_page.get.side_effect = lambda url, **kw: visited_urls.append(url)
        mock_page_cls.return_value = mock_page

        def _make_card(href: str, title_txt: str) -> MagicMock:
            card = MagicMock()
            parent_a = MagicMock()
            parent_a.attr.return_value = href
            card.parent.return_value = parent_a
            t_ele = MagicMock()
            t_ele.text = title_txt
            tm_ele = MagicMock()
            tm_ele.attr.return_value = "2026-10-16T00:00:00Z"
            b_ele = MagicMock()
            b_ele.text = "Snippet text"
            card.ele.side_effect = lambda sel, timeout=None: (
                t_ele if "title" in sel else (tm_ele if "time" in sel else b_ele)
            )
            return card

        bad_card = _make_card("http://127.0.0.1/secret-article", "Blocked SSRF localhost headline article")
        good_card = _make_card("/news/safe-article", "Allowed external TradingView headline article")
        mock_page.ele.return_value = None
        mock_page.eles.side_effect = lambda sel, timeout=None: (
            [bad_card, good_card]
            if "news-headline-card" in sel
            else [MagicMock(text="Full paragraph longer than twenty chars.")]
        )

        TradingViewNewsScraper.reset_http_failure_count()
        scraper = TradingViewNewsScraper(watchlist_id="12345")
        assert scraper.fetch_news(limit=5, fetch_full_content=True) == []
        assert scraper.fetch_news(limit=5, fetch_full_content=True) == []
        news = scraper.fetch_news(limit=5, fetch_full_content=True)
        assert "http://127.0.0.1/secret-article" not in visited_urls
        assert "https://www.tradingview.com/news/safe-article" in visited_urls
        assert len(news) == 1
        assert news[0].url == "https://www.tradingview.com/news/safe-article"

    @pytest.mark.asyncio
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    async def test_afetch_news_async_http_and_browser_fallback(self, mock_page_cls, _mock_opts, tmp_path, monkeypatch):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        import monika.infrastructure.data_ingestion.scrapers.news.tradingview_news as tv_mod

        monkeypatch.setattr(tv_mod, "DATA_DIR", tmp_path)
        TradingViewNewsScraper.reset_http_failure_count()

        # 1. is_closed early return
        closed_tv = TradingViewNewsScraper(watchlist_id="")
        closed_tv.is_closed = True
        assert await closed_tv.afetch_news() == []

        # 2. HTTP 503 on ep1, HTTP 200 on ep2 -> success
        payload = {
            "items": [
                {
                    "title": "Async TV Story",
                    "storyPath": "/news/async-1",
                    "provider": "Dow Jones",
                    "published": "2026-11-28T00:00:00Z",
                    "summary": "Async summary body",
                }
            ]
        }
        seq: list[object] = [
            (503, "text/plain", b""),
            (200, "application/json", json.dumps(payload).encode("utf-8")),
        ]

        async def _fake_pub(*_a, **_kw):
            nxt = seq.pop(0)
            if isinstance(nxt, Exception):
                raise nxt
            return nxt

        monkeypatch.setattr(
            tv_mod.HttpClientFactory, "get_instance", lambda: SimpleNamespace(fetch_public_url=_fake_pub)
        )
        tv = TradingViewNewsScraper(watchlist_id="")
        res = await tv.afetch_news(limit=5)
        assert len(res) == 1 and res[0].title == "Async TV Story"

        # 3. Endpoints failing/empty -> [] and ScraperFetchError
        seq[:] = [RuntimeError("ep1 err"), (200, "application/json", b'{"items": []}')]
        assert await tv.afetch_news(raise_on_error=False) == []
        seq[:] = [(404, "text/plain", b""), (404, "text/plain", b"")]
        with pytest.raises(ScraperFetchError):
            await tv.afetch_news(raise_on_error=True)

        # 4. Authenticated browser fallback after 3 consecutive failures (fail -> raise_on_error, then success)
        sess_dir = tmp_path / "sessions"
        sess_dir.mkdir(parents=True)
        (sess_dir / "tv_session.json").write_text(json.dumps([{"name": "sessionid", "value": "abc"}]), encoding="utf-8")

        fake_page = _make_fake_page()
        fake_page.wait.ele_displayed.return_value = False
        mock_page_cls.return_value = fake_page

        TradingViewNewsScraper.reset_http_failure_count()
        tv_auth = TradingViewNewsScraper(watchlist_id="12345")
        seq[:] = [(500, "text/plain", b"")] * 6
        assert await tv_auth.afetch_news(limit=5) == []
        assert await tv_auth.afetch_news(limit=5) == []
        with pytest.raises(ScraperFetchError):
            await tv_auth.afetch_news(limit=5, raise_on_error=True)

        # Now browser succeeds
        fake_page.wait.ele_displayed.return_value = True
        a1 = MagicMock()
        parent_a = MagicMock()
        parent_a.attr.return_value = "/news/async-browser"
        a1.parent.return_value = parent_a
        title_ele = MagicMock(text="Browser Fallback Headline Async")
        time_ele = MagicMock()
        time_ele.attr.return_value = "2026-11-28T00:00:00Z"
        body_ele = MagicMock(text="Browser summary body")
        a1.ele.side_effect = lambda sel, timeout=None: (
            title_ele if "title" in sel else (time_ele if "time" in sel else body_ele)
        )
        fake_page.ele.return_value = None
        fake_page.eles.side_effect = lambda sel, timeout=None: [a1] if "news-headline-card" in sel else []

        TradingViewNewsScraper.reset_http_failure_count()
        seq[:] = [(500, "text/plain", b"")] * 6
        assert await tv_auth.afetch_news(limit=5) == []
        assert await tv_auth.afetch_news(limit=5) == []
        browser_res = await tv_auth.afetch_news(limit=5)
        assert len(browser_res) == 1 and browser_res[0].title == "Browser Fallback Headline Async"
