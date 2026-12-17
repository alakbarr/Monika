"""Unit tests verifying English (en-US) isolation and cookie handling across browser scrapers."""

from __future__ import annotations

from contextlib import asynccontextmanager
import json
from pathlib import Path
import socket
from unittest.mock import AsyncMock, MagicMock, patch

import monika.infrastructure.data_ingestion.scrapers.news.kitco_news as kitco_mod
import monika.infrastructure.data_ingestion.scrapers.news.tradingview_news as tv_mod
from monika.infrastructure.browser.stealth_helpers import STEALTH_ARGS, build_stealth_context_kwargs
from monika.infrastructure.data_ingestion.scrapers.calendar.calendar_investing import InvestingCalendarScraper
from monika.infrastructure.data_ingestion.scrapers.macro.cme_fedwatch import FedWatchScraper
from monika.infrastructure.data_ingestion.scrapers.news.kitco_news import KitcoNewsScraper
from monika.infrastructure.data_ingestion.scrapers.news.tradingview_news import TradingViewNewsScraper
from monika.infrastructure.data_ingestion.scrapers.social.twitter_watch import TwitterWatchScraper


def _fake_playwright_page() -> MagicMock:
    page = MagicMock()
    page.goto = AsyncMock()
    page.wait_for_selector = AsyncMock(side_effect=TimeoutError("no articles"))
    page.evaluate = AsyncMock(return_value=[])
    page.locator = MagicMock(return_value=MagicMock(count=AsyncMock(return_value=0)))
    page.url = "https://x.com/i/lists/12345?lang=en"
    return page


def _fake_getaddrinfo(*args, **kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", 443))]


class TestScraperLanguageIsolation:
    def test_stealth_helpers_force_english_locale(self):
        from monika.infrastructure.browser.stealth_helpers import STEALTH_INIT_SCRIPT

        assert "--disable-blink-features=AutomationControlled" in STEALTH_ARGS
        assert "['en-US', 'en']" in STEALTH_INIT_SCRIPT
        kwargs = build_stealth_context_kwargs()
        assert kwargs["locale"] == "en-US"
        assert "en-US,en" in kwargs["extra_http_headers"]["Accept-Language"]

    def test_all_scrapers_use_lazy_playwright_and_english_settings(self):
        with patch(
            "monika.infrastructure.browser.playwright_controller.get_playwright_browser_controller"
        ) as mock_ctrl:
            scrapers = [
                InvestingCalendarScraper(headless=True),
                FedWatchScraper(headless=True),
                TradingViewNewsScraper(headless=True),
            ]
            kitco_scraper = KitcoNewsScraper(headless=True)
            try:
                mock_ctrl.assert_not_called()
                for scraper in scrapers:
                    assert getattr(scraper, "lazy", True) is True
                assert "en-US,en" in kitco_mod._DEFAULT_HEADERS["Accept-Language"]
            finally:
                for scraper in scrapers:
                    scraper.close()
                kitco_scraper.close()

    def test_twitter_scraper_url_appends_lang_en(self, tmp_path: Path):
        fake_page = _fake_playwright_page()
        fake_context = MagicMock()
        fake_context.add_init_script = AsyncMock()
        fake_context.route = AsyncMock()
        fake_context.clear_cookies = AsyncMock()
        fake_context.add_cookies = AsyncMock()
        fake_context.new_page = AsyncMock(return_value=fake_page)
        fake_context.close = AsyncMock()
        fake_browser = MagicMock(new_context=AsyncMock(return_value=fake_context))

        class _FakeController:
            @asynccontextmanager
            async def acquire_browser(self, priority: str = "normal"):
                yield fake_browser

        session_file = tmp_path / "twitter_session_1.json"
        session_file.write_text(
            json.dumps([{"name": "auth_token", "value": "token123", "domain": ".twitter.com", "path": "/"}]),
            encoding="utf-8",
        )

        scraper = TwitterWatchScraper(list_url="https://x.com/i/lists/12345")
        try:
            scraper.session_dir = tmp_path
            scraper.quarantined_file = tmp_path / "quarantined.json"
            with patch(
                "monika.infrastructure.data_ingestion.scrapers.social.twitter_watch.get_playwright_browser_controller",
                return_value=_FakeController(),
            ):
                scraper.fetch_latest_tweets(max_age_minutes=60)

            visited_urls = [c.args[0] for c in fake_page.goto.call_args_list]
            assert "https://x.com/i/lists/12345?lang=en" in visited_urls
            cookie_payloads = [c.args[0] for c in fake_context.add_cookies.call_args_list]
            flattened = [item for batch in cookie_payloads for item in (batch if isinstance(batch, list) else [batch])]
            assert any(
                isinstance(p, dict)
                and p.get("name") == "lang"
                and p.get("value") == "en"
                and p.get("domain") == ".x.com"
                for p in flattened
            )
        finally:
            scraper.close()

    @patch(
        "monika.infrastructure.data_ingestion.scrapers.news.tradingview_news.fetch_public_url_sync",
        return_value=(503, "text/plain", b""),
    )
    def test_tradingview_scraper_injects_english_cookies(self, _mock_fetch_sync, monkeypatch, tmp_path: Path):
        sessions_dir = tmp_path / "sessions"
        sessions_dir.mkdir(parents=True)
        (sessions_dir / "tv_session.json").write_text(
            json.dumps([{"name": "sessionid", "value": "tv_val", "domain": ".tradingview.com", "path": "/"}]),
            encoding="utf-8",
        )
        monkeypatch.setattr("monika.core.paths.DATA_DIR", tmp_path)

        fake_ctrl = MagicMock()
        fake_ctrl.fetch_page = AsyncMock(return_value="<html></html>")

        TradingViewNewsScraper.reset_http_failure_count()
        scraper = TradingViewNewsScraper(headless=True, watchlist_id="12345")
        try:
            with patch(
                "monika.infrastructure.data_ingestion.scrapers.news.tradingview_news.get_playwright_browser_controller",
                return_value=fake_ctrl,
            ):
                assert scraper.fetch_news(limit=1) == []
                assert scraper.fetch_news(limit=1) == []
                fake_ctrl.fetch_page.assert_not_awaited()

                scraper.fetch_news(limit=1)
                fake_ctrl.fetch_page.assert_awaited_once()
                cookies = fake_ctrl.fetch_page.call_args.kwargs.get("cookies") or []
                assert any(
                    isinstance(c, dict)
                    and c.get("name") == "locale"
                    and c.get("value") == "en"
                    and c.get("domain") == ".tradingview.com"
                    for c in cookies
                )
                assert any(
                    isinstance(c, dict)
                    and c.get("name") == "lang"
                    and c.get("value") == "en"
                    and c.get("domain") == ".tradingview.com"
                    for c in cookies
                )
        finally:
            TradingViewNewsScraper.reset_http_failure_count()
            scraper.close()
