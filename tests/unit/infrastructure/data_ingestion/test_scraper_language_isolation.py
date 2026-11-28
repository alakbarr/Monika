"""Unit tests verifying English (en-US) isolation and cookie handling across browser scrapers."""

from __future__ import annotations

import json
from pathlib import Path
import socket
from unittest.mock import MagicMock, patch

import monika.infrastructure.data_ingestion.scrapers.news.kitco_news as kitco_mod
import monika.infrastructure.data_ingestion.scrapers.news.tradingview_news as tv_mod
from monika.infrastructure.data_ingestion.scrapers.base_scraper import BaseScraper
from monika.infrastructure.data_ingestion.scrapers.calendar.calendar_investing import InvestingCalendarScraper
from monika.infrastructure.data_ingestion.scrapers.macro.cme_fedwatch import FedWatchScraper
from monika.infrastructure.data_ingestion.scrapers.news.kitco_news import KitcoNewsScraper
from monika.infrastructure.data_ingestion.scrapers.news.tradingview_news import TradingViewNewsScraper
from monika.infrastructure.data_ingestion.scrapers.social.twitter_watch import TwitterWatchScraper


def _fake_page() -> MagicMock:
    page = MagicMock()
    page.eles.return_value = []
    page.ele.return_value = None
    page.set = MagicMock()
    page.set.cookies = MagicMock()
    page.wait = MagicMock()
    page.wait.ele_displayed.return_value = False
    page.url = "https://x.com/i/lists/12345?lang=en"
    return page


def _fake_getaddrinfo(*args, **kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", 443))]


class TestScraperLanguageIsolation:
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    def test_base_scraper_forces_english_locale(self, mock_options, mock_page):
        opt = MagicMock()
        mock_options.return_value = opt
        mock_page.return_value = _fake_page()

        scraper = BaseScraper(headless=True)
        try:
            args = [c.args[0] for c in opt.set_argument.call_args_list]
            prefs = {c.args[0]: c.args[1] for c in opt.set_pref.call_args_list}
            assert "--lang=en-US,en" in args
            assert "--disable-features=Translate" in args
            assert "--disable-translate" in args
            assert prefs.get("intl.accept_languages") == "en-US,en"
            assert prefs.get("translate.enabled") is False
            assert prefs.get("translate_whitelists") == {}
        finally:
            scraper.close()

    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    def test_all_scrapers_inherit_english_settings(self, mock_options, mock_page):
        opt = MagicMock()
        mock_options.return_value = opt
        mock_page.return_value = _fake_page()

        browser_scrapers = [
            InvestingCalendarScraper(headless=True),
            FedWatchScraper(headless=True),
            TradingViewNewsScraper(headless=True),
        ]
        kitco_scraper = KitcoNewsScraper(headless=True)
        try:
            for scraper in browser_scrapers:
                assert isinstance(scraper, BaseScraper)
                scraper.ensure_browser()
            args = [c.args[0] for c in opt.set_argument.call_args_list]
            assert args.count("--lang=en-US,en") == 3
            assert not isinstance(kitco_scraper, BaseScraper)
            assert "en-US,en" in kitco_mod._DEFAULT_HEADERS["Accept-Language"]
        finally:
            for scraper in browser_scrapers:
                scraper.close()
            kitco_scraper.close()

    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    def test_twitter_scraper_url_appends_lang_en(self, mock_options, mock_page, tmp_path: Path):
        fake_page = _fake_page()
        mock_page.return_value = fake_page

        session_file = tmp_path / "twitter_session_1.json"
        session_file.write_text(
            json.dumps([{"name": "auth_token", "value": "token123", "domain": ".twitter.com", "path": "/"}]),
            encoding="utf-8",
        )

        scraper = TwitterWatchScraper(list_url="https://x.com/i/lists/12345")
        try:
            scraper.session_dir = tmp_path
            scraper.quarantined_file = tmp_path / "quarantined.json"
            scraper.fetch_latest_tweets(max_age_minutes=60)

            visited_urls = [c.args[0] for c in fake_page.get.call_args_list]
            assert "https://x.com/i/lists/12345?lang=en" in visited_urls
            cookie_payloads = [c.args[0] for c in fake_page.set.cookies.call_args_list]
            assert any(
                isinstance(p, dict) and p.get("name") == "lang" and p.get("value") == "en" for p in cookie_payloads
            )
        finally:
            scraper.close()

    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    @patch("monika.core.security.ssrf_guard.socket.getaddrinfo", side_effect=_fake_getaddrinfo)
    @patch("monika.infrastructure.data_ingestion.scrapers.news.tradingview_news.httpx.Client")
    def test_tradingview_scraper_injects_english_cookies(
        self, mock_client_cls, _mock_dns, mock_options, mock_page, monkeypatch, tmp_path: Path
    ):
        fake_page = _fake_page()
        fake_page.wait.ele_displayed.return_value = True
        mock_page.return_value = fake_page

        mock_client = MagicMock()
        mock_client.get.return_value = MagicMock(status_code=503, content=b"")
        mock_client_cls.return_value.__enter__.return_value = mock_client

        sessions_dir = tmp_path / "sessions"
        sessions_dir.mkdir(parents=True)
        (sessions_dir / "tv_session.json").write_text(
            json.dumps([{"name": "sessionid", "value": "tv_val", "domain": ".tradingview.com", "path": "/"}]),
            encoding="utf-8",
        )
        monkeypatch.setattr(tv_mod, "DATA_DIR", tmp_path)

        TradingViewNewsScraper.reset_http_failure_count()
        scraper = TradingViewNewsScraper(headless=True, watchlist_id="12345")
        try:
            assert scraper.fetch_news(limit=1) == []
            assert scraper.fetch_news(limit=1) == []
            mock_page.assert_not_called()

            scraper.fetch_news(limit=1)
            mock_page.assert_called_once()
            cookie_calls = [c.args[0] for c in fake_page.set.cookies.call_args_list]
            flattened = [item for call in cookie_calls for item in (call if isinstance(call, list) else [call])]
            assert any(
                isinstance(c, dict)
                and c.get("name") == "locale"
                and c.get("value") == "en"
                and c.get("domain") == ".tradingview.com"
                for c in flattened
            )
            assert any(
                isinstance(c, dict)
                and c.get("name") == "lang"
                and c.get("value") == "en"
                and c.get("domain") == ".tradingview.com"
                for c in flattened
            )
        finally:
            TradingViewNewsScraper.reset_http_failure_count()
            scraper.close()
