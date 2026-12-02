"""Full-coverage unit tests for Chunk 1 of infrastructure/data_ingestion."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import sys
import threading
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.core.primitives import clock
from monika.infrastructure.browser import stealth_helpers
from monika.infrastructure.data_ingestion.scrapers.news import kitco_news, rss_base, rss_rba, tradingview_news
from monika.infrastructure.data_ingestion.scrapers.news.rss_boe import BoeRssScraper
from monika.infrastructure.data_ingestion.scrapers.news.rss_boj import BojRssScraper
from monika.infrastructure.data_ingestion.scrapers.news.rss_ecb import EcbRssScraper
from monika.infrastructure.data_ingestion.scrapers.news.rss_fed import FedRssScraper
from monika.infrastructure.data_ingestion.scrapers.sentiment import (
    binance_sentiment,
    fxssi_sentiment,
    myfxbook_sentiment,
)
from monika.infrastructure.data_ingestion.scrapers.social import twitter_watch
from monika.infrastructure.database.domain_models.market import PriceOHLCV
from monika.infrastructure.database.models import SystemConfig


def _make_pw_fetch_ctrl(fetch_page_fn: object) -> SimpleNamespace:
    return SimpleNamespace(fetch_page=fetch_page_fn)


def _make_pw_browser_ctrl(page: object, *, clear_fn: object = None, add_cookies_fn: object = None) -> object:
    async def _noop(*_a: object, **_kw: object) -> None:
        return None

    context = SimpleNamespace(
        add_init_script=AsyncMock(side_effect=_noop),
        route=AsyncMock(side_effect=_noop),
        clear_cookies=AsyncMock(side_effect=clear_fn or _noop),
        add_cookies=AsyncMock(side_effect=add_cookies_fn or _noop),
        new_page=AsyncMock(return_value=page),
        close=AsyncMock(side_effect=_noop),
    )
    browser = SimpleNamespace(new_context=AsyncMock(return_value=context))

    class _Ctrl:
        @asynccontextmanager
        async def acquire_browser(self, priority: str = "normal"):
            yield browser

    return _Ctrl(), context


@pytest.mark.asyncio
async def test_rss_wrappers_and_rba_full_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    assert BoeRssScraper().source_name == "boe_official"
    assert BojRssScraper().source_name == "boj_official"
    assert EcbRssScraper().source_name == "ecb_official"
    assert FedRssScraper().source_name == "federal_reserve_official"

    rss_xml = (
        b"<rss><channel>"
        b"<item><title>Rate Hold</title><link>https://rba.gov.au/1</link><pubDate>2026-11-20T10:00:00Z</pubDate></item>"
        b"<item><title>Minutes</title><link>https://rba.gov.au/2</link></item>"
        b"</channel></rss>"
    )

    async_uas: list[str] = []

    async def _fake_fetch(
        url: str, headers: dict[str, str], timeout_seconds: float, **_kw: object
    ) -> tuple[int, dict[str, str], bytes]:
        async_uas.append(headers.get("User-Agent", ""))
        return 200, {}, rss_xml

    monkeypatch.setattr(
        rss_base.HttpClientFactory,
        "get_instance",
        lambda: SimpleNamespace(fetch_public_url=_fake_fetch),
    )
    rba = rss_rba.RbaRssScraper()
    assert rba.primary_ua == rss_base._FALLBACK_UA
    assert rba.fallback_ua == rss_base._DEFAULT_UA
    async_items = await rba.afetch_news(limit=10)
    assert len(async_items) == 2
    assert async_uas == [rss_base._FALLBACK_UA, rss_base._FALLBACK_UA]
    async_single = await rba.afetch_news(limit=5, feed_url="https://www.rba.gov.au/rss/rss-cb-speeches.xml")
    assert len(async_single) == 2

    # RBA 403 on primary curl UA falls back to _DEFAULT_UA (async + sync)
    async_403_uas: list[str] = []

    async def _fake_rba_403(
        url: str, headers: dict[str, str], timeout_seconds: float, **_kw: object
    ) -> tuple[int, dict[str, str], bytes]:
        ua = headers.get("User-Agent", "")
        async_403_uas.append(ua)
        return (200, {}, rss_xml) if ua == rss_base._DEFAULT_UA else (403, {}, b"")

    monkeypatch.setattr(
        rss_base.HttpClientFactory,
        "get_instance",
        lambda: SimpleNamespace(fetch_public_url=_fake_rba_403),
    )
    assert len(await rba.afetch_news(limit=5, feed_url="https://www.rba.gov.au/rss/rss-cb-speeches.xml")) == 2
    assert async_403_uas == [rss_base._FALLBACK_UA, rss_base._DEFAULT_UA]

    fake_feed = SimpleNamespace(
        status=200,
        bozo=0,
        entries=[
            {"title": "Hold", "link": "https://rba.gov.au/1"},
            {"title": "Speech", "link": "https://rba.gov.au/2"},
        ],
    )
    sync_uas: list[str] = []

    def _fake_parse(*a: object, **kw: object) -> object:
        sync_uas.append(str(kw.get("agent", "")))
        return fake_feed

    fake_feedparser = SimpleNamespace(parse=_fake_parse)
    monkeypatch.setitem(sys.modules, "feedparser", fake_feedparser)
    sync_items = rba.fetch_news(limit=10)
    assert len(sync_items) == 2
    assert sync_uas == [rss_base._FALLBACK_UA, rss_base._FALLBACK_UA]
    sync_single = rba.fetch_news(limit=5, feed_url="https://www.rba.gov.au/rss/rss-cb-speeches.xml")
    assert len(sync_single) == 2


@pytest.mark.asyncio
async def test_rss_base_all_branches_full_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    handler = rss_base._TimeoutHandler(timeout=7.5)
    req = SimpleNamespace(timeout=0.0)
    assert handler.http_request(req).timeout == 7.5
    assert handler.https_request(req).timeout == 7.5

    assert rss_base._normalize_published_ts("") == ""
    assert rss_base._normalize_published_ts("not-a-timestamp") == "not-a-timestamp"
    assert rss_base._normalize_published_ts("2026-11-20") == "2026-11-20"
    assert rss_base._normalize_published_ts("2026-11-20T12:00:00") == "2026-11-20T12:00:00Z"
    assert rss_base._strip_html("") == ""
    assert rss_base._strip_html("<p>Alpha</p>") == "Alpha"
    assert rss_base._strip_html("Plain text only") == "Plain text only"
    assert rss_base._strip_html("<script>evil()</script>EURUSD &lt; 1.10<!--c-->") == "EURUSD < 1.10"
    with monkeypatch.context() as mp_strip:
        mp_strip.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
        assert rss_base._strip_html("<p>Lxml</p>") == "Lxml"
        mp_strip.setattr(
            rss_base.lxml_html,
            "fromstring",
            lambda *_a, **_kw: (_ for _ in ()).throw(ValueError("bad html")),
        )
        assert rss_base._strip_html("<p>Fallback</p>") == "Fallback"
    assert rss_base._find_child_text(42, ("title",)) == ""

    scraper = rss_base.RssBaseScraper("test_feed", "https://example.com/rss.xml")
    assert scraper._sanitize_text("") == ""
    scraper.close()

    with pytest.raises(rss_base.ScraperFetchError):
        scraper.parse_xml_bytes(b"<broken-xml", limit=5)

    rss_payload = (
        b"<rss><meta>skip</meta><!-- root comment --><channel>"
        b"<item><!-- child comment --><title></title><link>https://example.com/empty</link></item>"
        b"<item><title>First</title><link href='https://example.com/1'/><summary>Sum</summary></item>"
        b"<item><title>Dup</title><link>https://example.com/1</link></item>"
        b"<item><title>Second</title><link>https://example.com/2</link></item>"
        b"</channel></rss>"
    )
    assert len(scraper.parse_xml_bytes(rss_payload, limit=1)) == 1
    assert len(scraper.parse_xml_bytes(rss_payload, limit=5)) == 2
    assert len(scraper.parse_xml_bytes(rss_payload, limit=5, skip_urls={"https://example.com/1"})) == 1

    atom_payload = (
        b'<feed xmlns="http://www.w3.org/2005/Atom">'
        b'<entry><title>Atom News</title><link href="https://example.com/atom"/><published>2026-11-20T09:00:00Z</published></entry>'
        b"</feed>"
    )
    assert scraper.parse_xml_bytes(atom_payload, limit=5)[0].url == "https://example.com/atom"

    custom_payload = b"<root><item><title>Other</title><link>https://example.com/other</link></item></root>"
    assert scraper.parse_xml_bytes(custom_payload, limit=5)[0].url == "https://example.com/other"

    with pytest.raises(rss_base.ScraperFetchError, match="Invalid RSS"):
        await scraper.afetch_news(feed_url="ftp://example.com/rss")

    async def _fetch_403_then_200(
        url: str, headers: dict[str, str], timeout_seconds: float, **_kw: object
    ) -> tuple[int, dict[str, str], bytes]:
        if headers.get("User-Agent") == rss_base._FALLBACK_UA:
            return 200, {}, custom_payload
        return 403, {}, b""

    monkeypatch.setattr(
        rss_base.HttpClientFactory,
        "get_instance",
        lambda: SimpleNamespace(fetch_public_url=_fetch_403_then_200),
    )
    assert len(await scraper.afetch_news()) == 1

    async def _fetch_304(
        url: str, headers: dict[str, str], timeout_seconds: float, **_kw: object
    ) -> tuple[int, str, bytes]:
        return 304, "", b""

    monkeypatch.setattr(
        rss_base.HttpClientFactory,
        "get_instance",
        lambda: SimpleNamespace(fetch_public_url=_fetch_304),
    )
    assert await scraper.afetch_news() == []

    async def _fetch_empty_rss(
        url: str, headers: dict[str, str], timeout_seconds: float, **_kw: object
    ) -> tuple[int, str, bytes]:
        return 200, "application/rss+xml", b"<rss><channel></channel></rss>"

    monkeypatch.setattr(
        rss_base.HttpClientFactory,
        "get_instance",
        lambda: SimpleNamespace(fetch_public_url=_fetch_empty_rss),
    )
    assert await scraper.afetch_news() == []

    async def _fetch_500(
        url: str, headers: dict[str, str], timeout_seconds: float, **_kw: object
    ) -> tuple[int, dict[str, str], bytes]:
        return 500, {}, b""

    monkeypatch.setattr(
        rss_base.HttpClientFactory,
        "get_instance",
        lambda: SimpleNamespace(fetch_public_url=_fetch_500),
    )
    with pytest.raises(rss_base.ScraperFetchError, match="HTTP 500"):
        await scraper.afetch_news()

    async def _fetch_ssrf(
        url: str, headers: dict[str, str], timeout_seconds: float, **_kw: object
    ) -> tuple[int, dict[str, str], bytes]:
        raise rss_base.SSRFViolationError("blocked loopback")

    monkeypatch.setattr(
        rss_base.HttpClientFactory,
        "get_instance",
        lambda: SimpleNamespace(fetch_public_url=_fetch_ssrf),
    )
    with pytest.raises(rss_base.ScraperFetchError, match="SSRF"):
        await scraper.afetch_news()

    async def _fetch_err(
        url: str, headers: dict[str, str], timeout_seconds: float, **_kw: object
    ) -> tuple[int, dict[str, str], bytes]:
        raise rss_base.ScraperFetchError("direct scraper error")

    monkeypatch.setattr(
        rss_base.HttpClientFactory,
        "get_instance",
        lambda: SimpleNamespace(fetch_public_url=_fetch_err),
    )
    with pytest.raises(rss_base.ScraperFetchError, match="direct scraper error"):
        await scraper.afetch_news()

    async def _fetch_boom(
        url: str, headers: dict[str, str], timeout_seconds: float, **_kw: object
    ) -> tuple[int, dict[str, str], bytes]:
        raise RuntimeError("network down")

    monkeypatch.setattr(
        rss_base.HttpClientFactory,
        "get_instance",
        lambda: SimpleNamespace(fetch_public_url=_fetch_boom),
    )
    with pytest.raises(rss_base.ScraperFetchError, match="network down"):
        await scraper.afetch_news()

    # Sync fetch_news branches
    assert scraper.fetch_news(feed_url="ftp://bad.example.com") == []
    assert scraper.fetch_news(feed_url="http://127.0.0.1/private.xml") == []

    with monkeypatch.context() as mp:
        mp.setitem(sys.modules, "feedparser", None)
        assert scraper.fetch_news() == []

    calls_fp = {"n": 0}

    def _parse_403_then_500(*args: object, **kwargs: object) -> object:
        calls_fp["n"] += 1
        return SimpleNamespace(status=403 if calls_fp["n"] == 1 else 500, entries=[])

    monkeypatch.setitem(sys.modules, "feedparser", SimpleNamespace(parse=_parse_403_then_500))
    assert scraper.fetch_news() == []

    class CharacterEncodingOverride(Exception):
        pass

    bozo_feed = SimpleNamespace(
        status=200,
        bozo=1,
        bozo_exception=RuntimeError("bad xml entity"),
        entries=[
            {"link": "", "title": "Skip"},
            {"link": "https://example.com/a", "title": "Entry One", "summary": [{"value": "<b>Body</b>"}]},
            {"link": "https://example.com/a", "title": "Dup"},
            {"link": "https://example.com/b", "title": "NoSummary"},
            {"link": "https://example.com/c", "title": "OverLimit"},
        ],
    )
    monkeypatch.setitem(sys.modules, "feedparser", SimpleNamespace(parse=lambda *a, **kw: bozo_feed))
    assert len(scraper.fetch_news(limit=2)) == 2

    benign_feed = SimpleNamespace(
        status=200,
        bozo=1,
        bozo_exception=CharacterEncodingOverride("override"),
        entries=[{"link": "https://example.com/x", "title": "Benign"}],
    )
    monkeypatch.setitem(sys.modules, "feedparser", SimpleNamespace(parse=lambda *a, **kw: benign_feed))
    assert len(scraper.fetch_news()) == 1

    monkeypatch.setitem(
        sys.modules,
        "feedparser",
        SimpleNamespace(parse=lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("parser boom"))),
    )
    assert scraper.fetch_news() == []


@pytest.mark.asyncio
async def test_kitco_news_full_coverage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("monika.core.paths.DATA_DIR", tmp_path)

    async def _fake_404(url: str, headers: dict[str, str], timeout_seconds: float) -> tuple[int, str, bytes]:
        return 404, "text/html", b"Not Found"

    monkeypatch.setattr(
        kitco_news.HttpClientFactory,
        "get_instance",
        lambda: SimpleNamespace(fetch_public_url=_fake_404),
    )
    kitco = kitco_news.KitcoNewsScraper()
    assert await kitco.afetch_news(raise_on_error=False) == []
    with pytest.raises(kitco_news.ScraperFetchError):
        await kitco.afetch_news(raise_on_error=True)

    # Empty body, malformed HTML, relative times (min/hr/day/sec/TZ/badts), duplicates, limit, and is_closed
    assert kitco._parse_html_bytes(b"   ") == []
    with monkeypatch.context() as mp:
        mp.setattr(
            kitco_news.lxml_html,
            "fromstring",
            lambda _b: (_ for _ in ()).throw(kitco_news.lxml_etree.ParserError("bad html")),
        )
        assert kitco._parse_html_bytes(b"<html>bad</html>") == []

    html_doc = (
        b"<html><body>"
        b'<a href="/news/article/0">Short</a>'
        b'<a href="">Missing href headline exceeding twenty chars</a>'
        b'<a href="/news/article/min">Gold rallies strongly above resistance\n5 minutes ago</a>'
        b'<a href="/news/article/min">Gold rallies strongly above resistance\nDuplicate skip\n5 minutes ago</a>'
        b'<a href="https://www.kitco.com/news/article/m2">Silver breaks key technical level\nSummary text here\n15 minutes ago</a>'
        b'<a href="/news/article/hr">Oil volatility climbs higher\nEnergy summary line\n2 hours ago</a>'
        b'<a href="/news/article/day">Copper supply tightens further\nMetals note\n3 days ago</a>'
        b'<a href="/news/article/sec">Platinum ticks higher quickly\nFlash move\n10 seconds ago</a>'
        b'<a href="/news/article/tz1">Treasury yields steady today\nMacro detail\n2026-11-20 14:30</a>'
        b'<a href="/news/article/tz2">Dollar index consolidates range\nFX detail\n2026-11-20T14:30:00Z</a>'
        b'<a href="/news/article/badts">Bad timestamp text still accepted\nBody detail\nnot a parseable date</a>'
        b'<a href="/news/article/over">Over limit article headline skipped</a>'
        b"</body></html>"
    )

    async def _fake_ok(url: str, headers: dict[str, str], timeout_seconds: float) -> tuple[int, str, bytes]:
        return 200, "text/html", html_doc

    monkeypatch.setattr(
        kitco_news.HttpClientFactory,
        "get_instance",
        lambda: SimpleNamespace(fetch_public_url=_fake_ok),
    )
    kitco2 = kitco_news.KitcoNewsScraper()
    items = await kitco2.afetch_news(limit=8)
    assert len(items) == 8
    assert items[-1].url.endswith("/badts")

    # __NEXT_DATA__ branches: absent script, invalid JSON, short title skipped, dup URL skipped, valid extraction, limit break
    assert kitco2._parse_html_bytes(b"<html><body><p>Empty</p></body></html>") == []
    bad_next_html = b'<html><body><script id="__NEXT_DATA__">{bad</script></body></html>'
    assert kitco2._parse_html_bytes(bad_next_html) == []

    next_payload = {
        "props": {
            "items": [
                {"url": "/news/article/short", "title": "Short"},
                {
                    "url": "/news/article/nd1",
                    "title": "NextData gold climbs strongly on inflation print",
                    "teaser": "Gold moves higher.",
                    "createdAt": "2026-11-20T10:00:00Z",
                },
                {
                    "url": "/news/article/nd1",
                    "title": "Duplicate NextData gold climbs strongly on inflation print",
                },
                {
                    "urlAlias": "https://www.kitco.com/news/article/nd2",
                    "headline": "NextData silver breaks multi-month resistance level",
                },
            ]
        }
    }
    good_next_html = (
        f'<html><body><script id="__NEXT_DATA__">{json.dumps(next_payload)}</script></body></html>'
    ).encode("utf-8")
    assert len(kitco2._parse_html_bytes(good_next_html, limit=1)) == 1
    assert len(kitco2._parse_html_bytes(good_next_html, limit=5)) == 2

    # Generic exception & SSRFViolationError
    async def _fake_err(url: str, headers: dict[str, str], timeout_seconds: float) -> tuple[int, str, bytes]:
        raise RuntimeError("network err")

    monkeypatch.setattr(
        kitco_news.HttpClientFactory,
        "get_instance",
        lambda: SimpleNamespace(fetch_public_url=_fake_err),
    )
    assert await kitco2.afetch_news(raise_on_error=False) == []
    with pytest.raises(kitco_news.ScraperFetchError):
        await kitco2.afetch_news(raise_on_error=True)

    async def _fake_ssrf(url: str, headers: dict[str, str], timeout_seconds: float) -> tuple[int, str, bytes]:
        raise kitco_news.SSRFViolationError("blocked")

    monkeypatch.setattr(
        kitco_news.HttpClientFactory,
        "get_instance",
        lambda: SimpleNamespace(fetch_public_url=_fake_ssrf),
    )
    assert await kitco2.afetch_news(raise_on_error=False) == []
    with pytest.raises(kitco_news.ScraperFetchError):
        await kitco2.afetch_news(raise_on_error=True)

    # Running-loop sync fetch_news branch + isolated local factory close_all (sync, async, missing) & singleton untouched
    async def _fake_ok_sync(url: str, headers: dict[str, str], timeout_seconds: float) -> tuple[int, str, bytes]:
        return 200, "text/html", html_doc

    async def _async_close_all() -> None:
        return None

    singleton_calls = {"closed": False}

    async def _singleton_close_all() -> None:
        singleton_calls["closed"] = True

    def _make_factory_cls(close_impl: object) -> type:
        class _LocalHttpFactory:
            def __init__(self) -> None:
                self.fetch_public_url = _fake_ok_sync
                if close_impl is not None:
                    self.close_all = close_impl

            @classmethod
            def get_instance(cls) -> SimpleNamespace:
                return SimpleNamespace(fetch_public_url=_fake_ok_sync, close_all=_singleton_close_all)

        return _LocalHttpFactory

    with monkeypatch.context() as mp_sync:
        mp_sync.setattr(kitco_news, "HttpClientFactory", _make_factory_cls(lambda: None))
        assert len(kitco2.fetch_news(limit=2)) == 2
        mp_sync.setattr(kitco_news, "HttpClientFactory", _make_factory_cls(_async_close_all))
        assert len(kitco2.fetch_news(limit=1)) == 1
        mp_sync.setattr(kitco_news, "HttpClientFactory", _make_factory_cls(None))
        assert len(kitco2.fetch_news(limit=1)) == 1
    assert singleton_calls["closed"] is False

    kitco2.close()
    assert await kitco2.afetch_news() == []
    assert kitco2.fetch_news() == []


def test_tradingview_news_full_coverage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import socket

    monkeypatch.setattr(tradingview_news, "DATA_DIR", tmp_path)
    monkeypatch.setattr("monika.core.paths.DATA_DIR", tmp_path)
    monkeypatch.setenv("TRADINGVIEW_WATCHLIST_ID", "")
    monkeypatch.setattr(
        "monika.core.security.ssrf_guard.socket.getaddrinfo",
        lambda *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", 443))],
    )
    tradingview_news.TradingViewNewsScraper.reset_http_failure_count()

    # Context manager + watchlist empty from env/settings + closed fetch_news + _save_to_jsonl empty
    with tradingview_news.TradingViewNewsScraper(settings={}) as tv_plain:
        assert tv_plain.target_url == "https://www.tradingview.com/news-flow/"
        tv_plain._save_to_jsonl([])
    assert tv_plain.fetch_news() == []
    assert asyncio.run(tv_plain.afetch_news()) == []

    # _parse_tv_browser_html & _extract_tv_article_paragraphs edge cases
    assert tradingview_news._parse_tv_browser_html("", 5) == []
    assert tradingview_news._parse_tv_browser_html("<a></a>", 0) == []
    assert tradingview_news._parse_tv_browser_html("\x00", 5) == []
    assert (
        tradingview_news._parse_tv_browser_html(
            '<html><body><div data-qa-id="news-headline-card">'
            '<span data-qa-id="news-headline-title">Headline Without Any Link Tag Exceeding Fifteen</span></div></body></html>',
            5,
        )
        == []
    )
    assert tradingview_news._extract_tv_article_paragraphs("") == ""
    assert tradingview_news._extract_tv_article_paragraphs("\x00") == ""
    assert tradingview_news._extract_tv_article_paragraphs("<html><body><p>short</p></body></html>") == ""

    # _load_tradingview_cookies: missing file, invalid JSON, valid dict & list cookies, os.path.exists fail
    tv_wl = tradingview_news.TradingViewNewsScraper(settings={"scraping": {"tradingview_watchlist_id": "12345"}})
    assert tv_wl._load_tradingview_cookies() == []

    sess_dir = tmp_path / "sessions"
    sess_dir.mkdir(parents=True, exist_ok=True)
    sess_file = sess_dir / "tv_session.json"
    sess_file.write_text("{bad-json", encoding="utf-8")
    assert tv_wl._load_tradingview_cookies() == []

    sess_file.write_text('[{"name": "sid", "value": "x"}]', encoding="utf-8")
    loaded_cookies = tv_wl._load_tradingview_cookies()
    assert any(c.get("name") == "locale" and c.get("value") == "en" for c in loaded_cookies)
    assert any(c.get("name") == "lang" and c.get("value") == "en" for c in loaded_cookies)
    assert tv_wl._cookies_injected is True

    tv_err = tradingview_news.TradingViewNewsScraper(watchlist_id="99")
    with monkeypatch.context() as mp:
        mp.setattr(os.path, "exists", lambda p: (_ for _ in ()).throw(OSError("stat fail")))
        assert tv_err._find_session_file() is None
    tv_err.close()

    # _save_to_jsonl error when DATA_DIR is a regular file
    bad_dir_file = tmp_path / "regular_file"
    bad_dir_file.write_text("x", encoding="utf-8")
    with monkeypatch.context() as mp:
        mp.setattr(tradingview_news, "DATA_DIR", bad_dir_file)
        tv_wl._save_to_jsonl([{"headline": "A"}])

    # HTTP API success paths (endpoint 1 non-200, endpoint 2 valid with dict/empty provider & distinct summary)
    with monkeypatch.context() as mp:
        tv_seq1 = [
            (503, "text/plain", b""),
            (
                200,
                "application/json",
                json.dumps(
                    {
                        "items": [
                            "bad-non-dict",
                            {"title": "   "},
                            {
                                "title": "API Headline",
                                "storyPath": "/news/api1",
                                "published": 1700000000,
                                "provider": {"name": "DJ"},
                                "summary": "Distinct API Summary",
                            },
                            {
                                "title": "API No Pub No Prov",
                                "url": "https://www.tradingview.com/news/api2",
                                "provider": "",
                            },
                        ]
                    }
                ).encode("utf-8"),
            ),
        ]
        mp.setattr(tradingview_news, "fetch_public_url_sync", lambda *a, s=tv_seq1, **kw: s.pop(0))
        api_news = tradingview_news.TradingViewNewsScraper(watchlist_id="").fetch_news()
        assert len(api_news) == 2 and api_news[1].source == "TradingView"

    # Empty items from endpoint 1 + endpoint 2 raises -> 0 items
    with monkeypatch.context() as mp:
        tv_seq2: list[object] = [(200, "application/json", b'{"items": []}'), RuntimeError("ep2 err")]

        def _tv_pop2(*_a: object, **_kw: object) -> tuple[int, str, bytes]:
            nxt = tv_seq2.pop(0)
            if isinstance(nxt, Exception):
                raise nxt
            assert isinstance(nxt, tuple)
            return nxt

        mp.setattr(tradingview_news, "fetch_public_url_sync", _tv_pop2)
        assert tradingview_news.TradingViewNewsScraper(watchlist_id="").fetch_news() == []

    # Both endpoints return only empty-title items -> []
    with monkeypatch.context() as mp:
        tv_seq3 = [(200, "application/json", b'{"items": [{"title": ""}]}'), (404, "text/plain", b"")]
        mp.setattr(tradingview_news, "fetch_public_url_sync", lambda *a, s=tv_seq3, **kw: s.pop(0))
        assert tradingview_news.TradingViewNewsScraper(watchlist_id="")._fetch_via_http_api() == []

    # Sync HTTP fetch raising -> raise_on_error=True raises ScraperFetchError
    with monkeypatch.context() as mp:
        mp.setattr(
            tradingview_news,
            "fetch_public_url_sync",
            lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("client fail")),
        )
        assert tradingview_news.TradingViewNewsScraper(watchlist_id="").fetch_news(raise_on_error=False) == []
        with pytest.raises(tradingview_news.ScraperFetchError):
            tradingview_news.TradingViewNewsScraper(watchlist_id="").fetch_news(raise_on_error=True)

    # Browser fallback paths via Playwright controller (after 3 consecutive HTTP failures)
    cards_html = """
    <a href="/news/short">Short</a>
    <a href="/news/valid-story">
      <div data-qa-id="news-headline-card">
        <span data-qa-id="news-headline-title">Title Over Fifteen Chars</span>
        <relative-time event-time="2026-11-20T10:00:00Z"></relative-time>
        <span data-qa-id="news-headline-description">Detailed summary text</span>
      </div>
    </a>
    <a href="http://127.0.0.1/blocked">
      <div data-qa-id="news-headline-card">
        <span data-qa-id="news-headline-title">Blocked Localhost Headline</span>
      </div>
    </a>
    <div data-qa-id="news-headline-card">
      <a href="/news/fail"><span data-qa-id="news-headline-title">Second Valid Title Over 15</span></a>
    </div>
    <a href="/news/valid-story">Duplicate Link Exceeding Fifteen</a>
    <div data-qa-id="news-headline-card"><span>NoHrefCard Exceeding Fifteen</span></div>
    <div data-qa-id="news-headline-card"><span data-qa-id="news-headline-title">Headline Without Any Link Tag</span></div>
    <a href="/news/extra">Limit Break Headline Over Fifteen</a>
    """

    async def _pub_article(url: str, **_kw: object) -> tuple[int, str, bytes]:
        if "/news/fail" in url:
            raise RuntimeError("article fetch fail")
        if "/news/one" in url:
            return (200, "text/html", b"<html><body><p>short</p></body></html>")
        if "/news/404" in url:
            return (404, "text/html", b"")
        return (
            200,
            "text/html",
            b"<html><body><p>Too short</p><p>A very detailed macro paragraph exceeding twenty chars.</p></body></html>",
        )

    tv_ref: dict[str, tradingview_news.TradingViewNewsScraper | None] = {"s": None}

    async def _pub_closing(url: str, **_kw: object) -> tuple[int, str, bytes]:
        if tv_ref["s"] is not None:
            tv_ref["s"].is_closed = True
        return (200, "text/html", b"<html><body><p>Closing paragraph exceeding twenty chars.</p></body></html>")

    with monkeypatch.context() as mp:
        mp.setattr(tradingview_news, "fetch_public_url_sync", lambda *a, **kw: (500, "text/plain", b""))
        mp.setattr(
            tradingview_news.HttpClientFactory, "get_instance", lambda: SimpleNamespace(fetch_public_url=_pub_article)
        )

        fake_ctrl = _make_pw_fetch_ctrl(
            AsyncMock(side_effect=['<div data-qa-id="empty-state-cards"></div>', cards_html])
        )
        mp.setattr(tradingview_news, "get_playwright_browser_controller", lambda: fake_ctrl)

        tradingview_news.TradingViewNewsScraper.reset_http_failure_count()
        tv_full = tradingview_news.TradingViewNewsScraper(watchlist_id="555")
        tv_full._cookies_injected = True
        assert tv_full.fetch_news(limit=3, fetch_full_content=True) == []
        assert tv_full.fetch_news(limit=3, fetch_full_content=True) == []
        res_full = tv_full.fetch_news(limit=3, fetch_full_content=True)
        assert len(res_full) == 1 and res_full[0].url.endswith("/news/valid-story")

        # fetch_full_content=False & empty/non-200 article & limit truncation
        two_cards = """
        <a href="/news/404"><div data-qa-id="news-headline-card">Headline Non200 Exceeding Fifteen</div></a>
        <a href="/news/one"><div data-qa-id="news-headline-card">Headline One Exceeding Fifteen</div></a>
        <a href="/news/two"><div data-qa-id="news-headline-card">Headline Two Exceeding Fifteen</div></a>
        """
        fake_ctrl.fetch_page = AsyncMock(return_value=two_cards)
        assert len(tv_full.fetch_news(limit=5, fetch_full_content=False)) == 3
        assert len(tv_full.fetch_news(limit=2, fetch_full_content=True)) == 2
        tv_full.close()

        # is_closed mid full_content loop
        tv_close = tradingview_news.TradingViewNewsScraper(watchlist_id="555")
        tv_close._cookies_injected = True
        tv_ref["s"] = tv_close
        mp.setattr(
            tradingview_news.HttpClientFactory, "get_instance", lambda: SimpleNamespace(fetch_public_url=_pub_closing)
        )
        assert len(tv_close.fetch_news(limit=5, fetch_full_content=True)) == 1

        # Empty html returned & raise_on_error=True; missing session reverts target_url; browser exception & CancelledError
        fake_ctrl.fetch_page = AsyncMock(return_value="")
        tv_nav_fail = tradingview_news.TradingViewNewsScraper(watchlist_id="555")
        assert tv_nav_fail.fetch_news(raise_on_error=False) == []
        with pytest.raises(tradingview_news.ScraperFetchError):
            tv_nav_fail.fetch_news(raise_on_error=True)

        fake_ctrl.fetch_page = AsyncMock(side_effect=RuntimeError("playwright err"))
        with pytest.raises(tradingview_news.ScraperFetchError):
            tv_nav_fail.fetch_news(raise_on_error=True)

        sess_file.unlink(missing_ok=True)
        tv_nosess = tradingview_news.TradingViewNewsScraper(watchlist_id="555")
        tv_nosess._cookies_injected = True
        fake_ctrl.fetch_page = AsyncMock(return_value="<html></html>")
        assert tv_nosess.fetch_news(limit=1, raise_on_error=False) == []
        assert tv_nosess.target_url == "https://www.tradingview.com/news-flow/"

        fake_ctrl.fetch_page = AsyncMock(side_effect=asyncio.CancelledError())
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(tv_nosess._afetch_via_browser(limit=1, fetch_full_content=False))

    tradingview_news.TradingViewNewsScraper.reset_http_failure_count()


def test_stealth_helpers_profile_reaper_full_coverage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(stealth_helpers, "DATA_DIR", tmp_path)
    real_prof_dir = stealth_helpers.get_profiles_dir()
    assert real_prof_dir.exists()
    assert stealth_helpers.prune_browser_profile_caches(profile_name="nonexistent_prof") == 0

    missing_dir = tmp_path / "does_not_exist"
    with monkeypatch.context() as mp:
        mp.setattr(stealth_helpers, "get_profiles_dir", lambda: missing_dir)
        assert stealth_helpers.prune_browser_profile_caches() == 0
        assert stealth_helpers.prune_stale_test_profiles() == 0

    prof_root = tmp_path / "profiles"
    prof_root.mkdir()
    monkeypatch.setattr(stealth_helpers, "get_profiles_dir", lambda: prof_root)

    (prof_root / "test_regular_file.txt").write_text("not a dir", encoding="utf-8")
    small_prof = prof_root / "small_profile"
    cache_dir = small_prof / "Default" / "Cache"
    cache_dir.mkdir(parents=True)
    (cache_dir / "tiny.bin").write_bytes(b"abc")
    # Below 10MB threshold -> does not prune
    assert stealth_helpers.prune_browser_profile_caches(max_cache_size_mb=10.0) == 0

    # Force getsize error (hits OSError handler cleanly)
    with monkeypatch.context() as mp:
        mp.setattr(stealth_helpers.os.path, "getsize", lambda p: (_ for _ in ()).throw(OSError("perm denied")))
        assert stealth_helpers.prune_browser_profile_caches(max_cache_size_mb=0.0) == 0

    # Stale vs fresh test dirs + rmtree exception
    fresh_dir = prof_root / "test_fresh"
    fresh_dir.mkdir()
    stale_dir = prof_root / "test_old"
    stale_dir.mkdir()
    old_ts = time.time() - (20 * 86400.0)
    os.utime(stale_dir, (old_ts, old_ts))

    with monkeypatch.context() as mp:
        mp.setattr(stealth_helpers.shutil, "rmtree", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("rm fail")))
        assert stealth_helpers.prune_browser_profile_caches(max_cache_size_mb=0.0) == 0
        assert stealth_helpers.prune_stale_test_profiles(max_age_days=7.0) == 0

    # Clean real rmtree
    assert stealth_helpers.prune_stale_test_profiles(max_age_days=7.0) == 1


@pytest.mark.asyncio
async def test_binance_fxssi_myfxbook_sentiment_full_coverage(
    db_session, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    try:
        # 1. BinanceSentimentFetcher simulated clock (empty then populated DB)
        sim_now = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
        clock.set_simulated_now(sim_now)
        bf = binance_sentiment.BinanceSentimentFetcher(db_session)
        sim_empty = await bf.fetch()
        assert sim_empty["ratios"]["BTCUSDT"]["long_short_ratio"] == 1.0

        db_session.add(
            PriceOHLCV(
                symbol="BTCUSD",
                timeframe="H4",
                timestamp=sim_now - timedelta(hours=4),
                open=90000.0,
                high=91000.0,
                low=89500.0,
                close=90500.0,
                volume=100.0,
            )
        )
        await db_session.flush()
        sim_bars = await bf.fetch()
        assert sim_bars["ratios"]["BTCUSDT"]["long_percent"] == 100.0

        # Binance live mode
        clock.reset_to_system_time()

        async def _fapi_hit(url: str, params: dict | None = None, timeout: float = 15) -> list[dict]:
            return [{"longAccount": "0.55", "shortAccount": "0.45", "longShortRatio": "1.22"}]

        with monkeypatch.context() as mp:
            mp.setattr(binance_sentiment, "fetch_with_retry", _fapi_hit)
            assert (await bf.fetch())["ratios"]["BTCUSDT"]["long_percent"] == pytest.approx(55.0)

        async def _fapi_miss_dapi_hit(url: str, params: dict | None = None, timeout: float = 15) -> list[dict] | None:
            if "dapi" in url:
                return [{"longAccount": "0.60", "shortAccount": "0.40", "longShortRatio": "1.5"}]
            return []

        with monkeypatch.context() as mp:
            mp.setattr(binance_sentiment, "fetch_with_retry", _fapi_miss_dapi_hit)
            res1 = await bf.fetch()
            assert res1["ratios"]["BTCUSDT"]["long_percent"] == pytest.approx(60.0)
            # Run second time to update existing SystemConfig row
            res2 = await bf.fetch()
            assert res2["source"] == "binance_futures"

        async def _all_empty(url: str, params: dict | None = None, timeout: float = 15) -> None:
            return None

        with monkeypatch.context() as mp:
            mp.setattr(binance_sentiment, "fetch_with_retry", _all_empty)
            res_err = await bf.fetch()
            assert "error" in res_err

        async def _raise_retry(url: str, params: dict | None = None, timeout: float = 15) -> None:
            raise RuntimeError("binance timeout")

        with monkeypatch.context() as mp:
            mp.setattr(binance_sentiment, "fetch_with_retry", _raise_retry)
            res_exc = await bf.fetch()
            assert "binance timeout" in res_exc["error"]

        # 2. FXSSISentimentFetcher
        now_utc = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
        assert fxssi_sentiment._is_cache_fresh("", now_utc) is False
        assert fxssi_sentiment._is_cache_fresh("bad-ts", now_utc) is False
        assert fxssi_sentiment._is_cache_fresh("2026-11-20T11:00:00", now_utc) is True
        assert fxssi_sentiment._is_cache_fresh("2026-11-20T11:00:00Z", datetime(2026, 11, 20, 12, 0)) is True

        fx = fxssi_sentiment.FXSSISentimentFetcher(db_session)

        # _parse_html edge cases (unknown sym, list filter, dup, missing bar, bad bar text, fallback regex)
        edge_html = (
            '<div class="cur-rat-pair" data-filter="USDCAD"><div class="ratio-bar-left">50%</div></div>'
            '<div class="cur-rat-pair" data-filter="EURUSD"><div class="ratio-bar-left">bad</div><div class="ratio-bar-right">bad</div></div>'
            '<div class="cur-rat-pair" data-filter="EURUSD"><div class="ratio-bar-left">55%</div><div class="ratio-bar-right">45%</div></div>'
            '<div class="cur-rat-pair" data-filter="EURUSD"><div class="ratio-bar-left">60%</div><div class="ratio-bar-right">40%</div></div>'
            '<div class="cur-rat-pair" data-filter="GBPUSD"><div class="ratio-bar-left">52%</div></div>'
            "<p>USDJPY 70% 30%</p>"
        )
        parsed_fx = fx._parse_html(edge_html)
        assert parsed_fx["EURUSD"]["long_percent"] == 55.0
        assert parsed_fx["USDJPY"]["short_percent"] == 30.0
        assert (
            fx._parse_html("<html><body><p>EURUSD Average 58% 42%</p></body></html>")["EURUSD"]["long_percent"] == 58.0
        )
        assert fx._parse_html("\x00") == {}

        # HTTP status error + body too large + <3 pairs falling back to browser
        class _FxHttpxResp:
            def __init__(self, code: int, content: bytes) -> None:
                self.status_code = code
                self.content = content

        class _FxHttpxClient:
            def __init__(self, resp: _FxHttpxResp) -> None:
                self._r = resp

            def __enter__(self) -> _FxHttpxClient:
                return self

            def __exit__(self, *args: object) -> None:
                return None

            def get(self, url: str, headers: dict[str, str] | None = None) -> _FxHttpxResp:
                return self._r

        with monkeypatch.context() as mp:
            mp.setattr(fxssi_sentiment, "fetch_public_url_sync", lambda *a, **kw: (502, "text/html", b"bad"))
            with pytest.raises(RuntimeError, match="502"):
                fx._fetch_via_http()

        with monkeypatch.context() as mp:
            mp.setattr(
                fxssi_sentiment,
                "fetch_public_url_sync",
                lambda *a, **kw: (200, "text/html", b"x" * (fxssi_sentiment._MAX_HTTP_BYTES + 1)),
            )
            with pytest.raises(RuntimeError, match="exceeded"):
                fx._fetch_via_http()

        # Playwright fallback: empty html, valid html, exception, HTTP fast path >=3 pairs & exception fallback
        with monkeypatch.context() as mp:
            mp.setattr(
                fxssi_sentiment,
                "fetch_public_url_sync",
                lambda *a, **kw: (200, "text/html", b"<p>EURUSD 50% 50%</p>"),
            )
            mp.setattr(
                fxssi_sentiment,
                "get_playwright_browser_controller",
                lambda: _make_pw_fetch_ctrl(AsyncMock(return_value="")),
            )
            assert "error" in fx.fetch_sync()

            mp.setattr(
                fxssi_sentiment,
                "get_playwright_browser_controller",
                lambda: _make_pw_fetch_ctrl(AsyncMock(return_value="<p>EURUSD 60% 40%</p>")),
            )
            assert fx.fetch_sync()["ratios"]["EURUSD"]["long_percent"] == 60.0

            mp.setattr(
                fxssi_sentiment,
                "get_playwright_browser_controller",
                lambda: _make_pw_fetch_ctrl(AsyncMock(side_effect=RuntimeError("boot crash"))),
            )
            assert "boot crash" in fx.fetch_sync()["error"]

            # Direct HTTP fast path >=3 pairs (289-295) & HTTP exception fallback (296-297)
            mp.setattr(
                fxssi_sentiment,
                "fetch_public_url_sync",
                lambda *a, **kw: (200, "text/html", b"<p>EURUSD 55% 45% GBPUSD 60% 40% USDJPY 52% 48%</p>"),
            )
            http_sync = fx.fetch_sync()
            assert http_sync["source"] == "fxssi" and len(http_sync["ratios"]) == 3

            mp.setattr(
                fxssi_sentiment,
                "fetch_public_url_sync",
                lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("http net down")),
            )
            assert "boot crash" in fx.fetch_sync()["error"]

        # FXSSI simulated clock (empty vs populated PriceOHLCV)
        clock.set_simulated_now(sim_now)
        db_session.add(
            PriceOHLCV(
                symbol="EURUSD",
                timeframe="H4",
                timestamp=sim_now - timedelta(hours=2),
                open=1.08,
                high=1.09,
                low=1.07,
                close=1.085,
                volume=50.0,
            )
        )
        await db_session.flush()
        fx_sim = await fx.fetch()
        assert fx_sim["ratios"]["EURUSD"]["long_percent"] != 50.0
        assert fx_sim["ratios"]["XAUUSD"]["long_percent"] == 50.0
        clock.reset_to_system_time()

        def _fake_fx_factory(status_code: int, body_bytes: bytes) -> SimpleNamespace:
            async def _fetch_pub(*_a: object, **_kw: object) -> tuple[int, str, bytes]:
                return status_code, "text/html", body_bytes

            return SimpleNamespace(fetch_public_url=_fetch_pub)

        # FXSSI no-DB + empty-DB + timeout before DB save (returns "timed out")
        orig_timeout = asyncio.timeout
        with monkeypatch.context() as mp:
            mp.setattr(fxssi_sentiment.asyncio, "timeout", lambda s: orig_timeout(0.01))
            mp.setattr(
                fxssi_sentiment.HttpClientFactory,
                "get_instance",
                lambda: _fake_fx_factory(200, b""),
            )

            async def _slow_fx_fetch(*_a: object, **_kw: object) -> str:
                await asyncio.sleep(0.2)
                return ""

            mp.setattr(
                fxssi_sentiment,
                "get_playwright_browser_controller",
                lambda: _make_pw_fetch_ctrl(_slow_fx_fetch),
            )
            res_to = await fx.fetch()
            assert "timed out" in res_to["error"]

            # Also cover self.session is None on error and during simulation
            fx_no_db = fxssi_sentiment.FXSSISentimentFetcher(None)
            clock.set_simulated_now(datetime(2026, 11, 20, 12, 0, tzinfo=UTC))
            try:
                assert "error" in await fx_no_db.fetch()
            finally:
                clock.reset_to_system_time()
            res_to_no_db = await fx_no_db.fetch()
            assert "timed out" in res_to_no_db["error"]

        # FXSSI CancelledError propagation inside afetch_via_http
        with monkeypatch.context() as mp:

            def _cancel_fx_factory() -> object:
                raise asyncio.CancelledError()

            mp.setattr(fxssi_sentiment.HttpClientFactory, "get_instance", _cancel_fx_factory)
            with pytest.raises(asyncio.CancelledError):
                await fx.fetch()

        # FXSSI live fetch saving DB: HTTP <3 pairs falls through to browser sync, then HTTP 3 pairs succeeds
        with monkeypatch.context() as mp:
            mp.setattr(
                fxssi_sentiment.HttpClientFactory,
                "get_instance",
                lambda: _fake_fx_factory(200, b"<p>EURUSD 50% 50%</p>"),
            )
            mp.setattr(
                fxssi_sentiment,
                "get_playwright_browser_controller",
                lambda: _make_pw_fetch_ctrl(AsyncMock(return_value="<p>EURUSD 60% 40%</p>")),
            )
            res_fx_fb = await fx.fetch()
            assert res_fx_fb["ratios"]["EURUSD"]["long_percent"] == 60.0

        latest_tmp = (
            await db_session.execute(
                __import__("sqlalchemy").select(SystemConfig).where(SystemConfig.key == "fxssi_sentiment_latest")
            )
        ).scalar_one()
        latest_tmp.value = "{expired"
        await db_session.flush()

        three_pairs_html = b"<p>EURUSD 55% 45% GBPUSD 60% 40% USDJPY 52% 48%</p>"
        with monkeypatch.context() as mp:
            mp.setattr(
                fxssi_sentiment.HttpClientFactory,
                "get_instance",
                lambda: _fake_fx_factory(200, three_pairs_html),
            )
            res_fx1 = await fx.fetch()
            assert len(res_fx1["ratios"]) == 3

        # Pre-fetch <6h DB cache gate returns cached=True WITHOUT making any HTTP/browser call!
        with monkeypatch.context() as mp:
            mp.setattr(
                fxssi_sentiment.HttpClientFactory,
                "get_instance",
                lambda: (_ for _ in ()).throw(AssertionError("pre-fetch <6h cache should skip HTTP")),
            )
            mp.setattr(
                fxssi_sentiment,
                "get_playwright_browser_controller",
                lambda: (_ for _ in ()).throw(AssertionError("pre-fetch <6h cache should skip browser")),
            )
            res_fx_cached = await fx.fetch()
            assert res_fx_cached.get("cached") is True
            assert len(res_fx_cached["ratios"]) == 3

        # Overwrite with dict non-list history then >360 history entries & existing latest config
        from sqlalchemy import select as sa_select

        latest_row = (
            await db_session.execute(sa_select(SystemConfig).where(SystemConfig.key == "fxssi_sentiment_latest"))
        ).scalar_one()
        hist_row = (
            await db_session.execute(sa_select(SystemConfig).where(SystemConfig.key == "fxssi_sentiment_history"))
        ).scalar_one()

        for hist_val in (
            "{bad-json",
            '{"not": "a list"}',
            json.dumps([{"timestamp": "t", "ratios": {}}] * 365),
        ):
            latest_row.value = json.dumps({"ratios": {"EURUSD": {}}, "fetched_at": "2020-01-01T00:00:00Z"})
            hist_row.value = hist_val
            await db_session.flush()
            with monkeypatch.context() as mp:
                mp.setattr(
                    fxssi_sentiment.HttpClientFactory,
                    "get_instance",
                    lambda: _fake_fx_factory(200, three_pairs_html),
                )
                await fx.fetch()

        # CancelledError inside _afetch_via_browser
        latest_row.value = "{corrupt"
        await db_session.flush()
        gate_cancel = asyncio.Event()
        entered_cancel = asyncio.Event()

        async def _cancel_fx_fetch(*_a: object, **_kw: object) -> str:
            entered_cancel.set()
            await gate_cancel.wait()
            return ""

        with monkeypatch.context() as mp:
            mp.setattr(
                fxssi_sentiment.HttpClientFactory,
                "get_instance",
                lambda: _fake_fx_factory(200, b""),
            )
            mp.setattr(
                fxssi_sentiment,
                "get_playwright_browser_controller",
                lambda: _make_pw_fetch_ctrl(_cancel_fx_fetch),
            )
            task = asyncio.create_task(fx.fetch())
            await entered_cancel.wait()
            task.cancel()
            gate_cancel.set()
            with pytest.raises(asyncio.CancelledError):
                await task

        # Concurrent DB fallback fresh -> expired -> corrupt
        latest_row.value = json.dumps({"ratios": {"EURUSD": {}}, "fetched_at": "2020-01-01T00:00:00Z"})
        await db_session.flush()

        async def _populate_fresh_during_scrape(*_a: object, **_kw: object) -> str:
            latest_row.value = json.dumps(
                {"ratios": {"EURUSD": {"long_percent": 55.0}}, "fetched_at": datetime.now(UTC).isoformat()}
            )
            raise RuntimeError("down")

        with monkeypatch.context() as mp:
            mp.setattr(
                fxssi_sentiment.HttpClientFactory,
                "get_instance",
                lambda: _fake_fx_factory(500, b""),
            )
            mp.setattr(
                fxssi_sentiment,
                "get_playwright_browser_controller",
                lambda: _make_pw_fetch_ctrl(_populate_fresh_during_scrape),
            )
            cached_fresh = await fx.fetch()
            assert cached_fresh.get("fallback") is True

        with monkeypatch.context() as mp:
            mp.setattr(
                fxssi_sentiment.HttpClientFactory,
                "get_instance",
                lambda: _fake_fx_factory(500, b""),
            )
            mp.setattr(
                fxssi_sentiment,
                "get_playwright_browser_controller",
                lambda: _make_pw_fetch_ctrl(AsyncMock(side_effect=RuntimeError("down"))),
            )
            latest_row.value = json.dumps({"ratios": {"EURUSD": {}}, "fetched_at": "2020-01-01T00:00:00Z"})
            await db_session.flush()
            expired_res = await fx.fetch()
            assert "error" in expired_res

            latest_row.value = "{bad-json"
            await db_session.flush()
            corrupt_res = await fx.fetch()
            assert "error" in corrupt_res

        # 3. MyFxBookSentimentFetcher
        monkeypatch.delenv("MYFXBOOK_EMAIL", raising=False)
        monkeypatch.delenv("MYFXBOOK_PASSWORD", raising=False)
        myfxbook_sentiment.MyFxBookSentimentFetcher.reset_api_session()
        assert myfxbook_sentiment._is_cache_fresh("", now_utc) is False
        assert myfxbook_sentiment._is_cache_fresh("bad", now_utc) is False
        assert myfxbook_sentiment._is_cache_fresh("2026-11-20T11:00:00", now_utc) is True
        assert myfxbook_sentiment._is_cache_fresh("2026-11-20T11:00:00Z", datetime(2026, 11, 20, 12, 0)) is True

        mfb = myfxbook_sentiment.MyFxBookSentimentFetcher(db_session)

        assert (
            mfb._parse_html(
                "<table>"
                "<tr><td>NZDUSD 50%</td></tr>"
                "<tr><td>GBPUSD 50%</td></tr>"
                "<tr><td>EURUSD</td><td>30%</td><td>70%</td></tr>"
                "<tr><td>EURUSD</td><td>40%</td><td>60%</td></tr>"
                "</table>"
            )["EURUSD"]["long_percent"]
            == 70.0
        )

        assert mfb._parse_html("") == {}
        with monkeypatch.context() as mp_bad:
            mp_bad.setattr(
                myfxbook_sentiment.lxml_html,
                "fromstring",
                lambda *_a, **_kw: (_ for _ in ()).throw(ValueError("bad html")),
            )
            assert mfb._parse_html("<html></html>") == {}

        # Stub CurlCffiClient for curl_cffi HTTP-first paths & browser fallback isolation
        curl_state: dict[str, object] = {"mode": "http_403"}

        class _FakeCurlClient:
            def __init__(self, **_kw: object) -> None:
                pass

            async def __aenter__(self) -> _FakeCurlClient:
                return self

            async def __aexit__(self, *_a: object) -> None:
                return None

            async def fetch_public_url(self, *_a: object, **_kw: object) -> tuple[int, str, bytes]:
                mode = curl_state["mode"]
                if mode == "http_200":
                    return (
                        200,
                        "text/html",
                        b"<table><tr><td>EURUSD</td><td>SHORT 35%</td><td>LONG 65%</td></tr></table>",
                    )
                if mode == "http_empty_html":
                    return 200, "text/html", b"<html><body>challenge</body></html>"
                if mode == "ssrf":
                    raise myfxbook_sentiment.SSRFViolationError("blocked loopback")
                if mode == "boom":
                    raise RuntimeError("curl failed")
                if mode == "cancel":
                    raise asyncio.CancelledError()
                return 403, "text/html", b""

        monkeypatch.setattr(myfxbook_sentiment, "CurlCffiClient", _FakeCurlClient)

        # Verify curl_cffi HTTP-first works without browser, CancelledError propagates, SSRF fails closed, and fallback
        curl_state["mode"] = "cancel"
        with pytest.raises(asyncio.CancelledError):
            await mfb.fetch()

        curl_state["mode"] = "http_200"
        with (
            caplog.at_level(logging.INFO, logger=myfxbook_sentiment.logger.name),
            monkeypatch.context() as mp_nob,
        ):
            caplog.clear()
            mp_nob.setattr(
                myfxbook_sentiment,
                "get_playwright_browser_controller",
                lambda: (_ for _ in ()).throw(AssertionError("curl_cffi success should skip browser")),
            )
            res_curl = await mfb.fetch()
            assert res_curl["ratios"]["EURUSD"]["long_percent"] == 65.0
            assert "MyFxBook sentiment fetched via curl_cffi: 1 pairs in " in caplog.text

        # Clear fresh DB entry before testing SSRF and fallback paths
        existing_mfb = (
            await db_session.execute(sa_select(SystemConfig).where(SystemConfig.key == "myfxbook_sentiment_latest"))
        ).scalar_one()
        existing_mfb.value = "{expired"
        await db_session.flush()

        curl_state["mode"] = "ssrf"
        assert "SSRF blocked" in (await mfb.fetch())["error"]

        curl_state["mode"] = "boom"
        monkeypatch.setattr(
            myfxbook_sentiment,
            "get_playwright_browser_controller",
            lambda: _make_pw_fetch_ctrl(AsyncMock(return_value="")),
        )
        assert "All MyFxBook extraction methods failed" in (await mfb.fetch())["error"]

        curl_state["mode"] = "http_empty_html"
        assert "All MyFxBook extraction methods failed" in (await mfb.fetch())["error"]

        curl_state["mode"] = "http_403"
        # fetch_sync empty html, valid html, exception
        assert "All MyFxBook extraction methods failed" in mfb.fetch_sync()["error"]

        mfb_good_html = "<table><tr><td>EURUSD</td><td>SHORT 40%</td><td>LONG 60%</td></tr></table>"
        monkeypatch.setattr(
            myfxbook_sentiment,
            "get_playwright_browser_controller",
            lambda: _make_pw_fetch_ctrl(AsyncMock(return_value=mfb_good_html)),
        )
        with caplog.at_level(logging.INFO, logger=myfxbook_sentiment.logger.name):
            caplog.clear()
            assert mfb.fetch_sync()["ratios"]["EURUSD"]["long_percent"] == 60.0
            assert "MyFxBook sentiment fetched via playwright: 1 pairs in " in caplog.text

        monkeypatch.setattr(
            myfxbook_sentiment,
            "get_playwright_browser_controller",
            lambda: _make_pw_fetch_ctrl(AsyncMock(return_value="<html></html>")),
        )
        assert "error" in mfb.fetch_sync()

        with monkeypatch.context() as mp:
            mp.setattr(
                myfxbook_sentiment,
                "get_playwright_browser_controller",
                lambda: _make_pw_fetch_ctrl(AsyncMock(side_effect=RuntimeError("mfb boot"))),
            )
            assert "mfb boot" in mfb.fetch_sync()["error"]

        # simulated clock
        clock.set_simulated_now(sim_now)
        mfb_sim = await mfb.fetch()
        assert mfb_sim["ratios"]["EURUSD"]["long_percent"] != 50.0
        assert mfb_sim["ratios"]["XAUUSD"]["long_percent"] == 50.0
        clock.reset_to_system_time()

        # Timeout BEFORE saving to DB + No-DB + Empty-DB cache miss
        with monkeypatch.context() as mp:
            mp.setattr(myfxbook_sentiment.asyncio, "timeout", lambda s: orig_timeout(0.01))

            async def _slow_mfb_fetch(*_a: object, **_kw: object) -> str:
                await asyncio.sleep(0.2)
                return ""

            mp.setattr(
                myfxbook_sentiment,
                "get_playwright_browser_controller",
                lambda: _make_pw_fetch_ctrl(_slow_mfb_fetch),
            )
            res_mfb_to = await mfb.fetch()
            assert "timed out" in res_mfb_to["error"]

            mfb_no_db = myfxbook_sentiment.MyFxBookSentimentFetcher(None)
            clock.set_simulated_now(datetime(2026, 11, 20, 12, 0, tzinfo=UTC))
            try:
                assert "error" in await mfb_no_db.fetch()
            finally:
                clock.reset_to_system_time()
            res_mfb_nodb = await mfb_no_db.fetch()
            assert "timed out" in res_mfb_nodb["error"]

        # live fetch insert -> pre-fetch <6h cache hit -> stale cache re-fetches and updates DB
        monkeypatch.setattr(
            myfxbook_sentiment,
            "get_playwright_browser_controller",
            lambda: _make_pw_fetch_ctrl(AsyncMock(return_value=mfb_good_html)),
        )
        assert (await mfb.fetch())["source"] == "myfxbook"

        with monkeypatch.context() as mp:
            mp.setattr(
                myfxbook_sentiment,
                "get_playwright_browser_controller",
                lambda: (_ for _ in ()).throw(AssertionError("pre-fetch <6h cache should skip browser")),
            )
            assert (await mfb.fetch()).get("cached") is True

        mfb_row = (
            await db_session.execute(sa_select(SystemConfig).where(SystemConfig.key == "myfxbook_sentiment_latest"))
        ).scalar_one()
        mfb_row.value = json.dumps({"ratios": {"EURUSD": {}}, "fetched_at": "2020-01-01T00:00:00Z"})
        await db_session.flush()
        assert (await mfb.fetch())["source"] == "myfxbook"

        mfb_row.value = "{corrupt"
        await db_session.flush()
        gate_mc = asyncio.Event()
        entered_mc = asyncio.Event()

        async def _cancel_mfb_fetch(*_a: object, **_kw: object) -> str:
            entered_mc.set()
            await gate_mc.wait()
            return ""

        with monkeypatch.context() as mp:
            mp.setattr(
                myfxbook_sentiment,
                "get_playwright_browser_controller",
                lambda: _make_pw_fetch_ctrl(_cancel_mfb_fetch),
            )
            task_m = asyncio.create_task(mfb.fetch())
            await entered_mc.wait()
            task_m.cancel()
            gate_mc.set()
            with pytest.raises(asyncio.CancelledError):
                await task_m

        # Concurrent DB fallback fresh -> expired -> corrupt
        mfb_row.value = json.dumps({"ratios": {"EURUSD": {}}, "fetched_at": "2020-01-01T00:00:00Z"})
        await db_session.flush()

        async def _mfb_populate_and_empty(*_a: object, **_kw: object) -> str:
            mfb_row.value = json.dumps(
                {"ratios": {"EURUSD": {"long_percent": 60.0}}, "fetched_at": datetime.now(UTC).isoformat()}
            )
            return "<html></html>"

        monkeypatch.setattr(
            myfxbook_sentiment,
            "get_playwright_browser_controller",
            lambda: _make_pw_fetch_ctrl(_mfb_populate_and_empty),
        )
        assert (await mfb.fetch()).get("fallback") is True

        monkeypatch.setattr(
            myfxbook_sentiment,
            "get_playwright_browser_controller",
            lambda: _make_pw_fetch_ctrl(AsyncMock(return_value="<html></html>")),
        )
        mfb_row.value = json.dumps({"ratios": {"EURUSD": {}}, "fetched_at": "2020-01-01T00:00:00Z"})
        await db_session.flush()
        assert "error" in (await mfb.fetch())
        mfb_row.value = "{bad"
        await db_session.flush()
        assert "error" in (await mfb.fetch())
    finally:
        clock.reset_to_system_time()


@pytest.mark.asyncio
async def test_twitter_watch_async_empty_pool_alert(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(twitter_watch, "DATA_DIR", tmp_path)
    monkeypatch.setattr("monika.core.paths.DATA_DIR", tmp_path)
    sent_alerts: list[str] = []

    class _FakeNotifier:
        async def send_warning(self, msg: str) -> None:
            sent_alerts.append(msg)

    monkeypatch.setattr("monika.infrastructure.notifications.telegram_notifier.AgentNotifier", _FakeNotifier)
    tw = twitter_watch.TwitterWatchScraper()
    assert tw._pick_session() is None
    await asyncio.sleep(0.01)
    assert len(sent_alerts) == 1

    # Cover _alert inner exception and outer asyncio.get_running_loop exception
    class _ErrNotifier:
        async def send_warning(self, msg: str) -> None:
            raise RuntimeError("telegram error")

    monkeypatch.setattr("monika.infrastructure.notifications.telegram_notifier.AgentNotifier", _ErrNotifier)
    assert tw._pick_session() is None
    await asyncio.sleep(0.01)

    with monkeypatch.context() as mp:
        mp.setattr(asyncio, "get_running_loop", lambda: (_ for _ in ()).throw(ValueError("loop err")))
        assert tw._pick_session() is None
    with monkeypatch.context() as mp:
        mp.setattr(asyncio, "get_running_loop", lambda: SimpleNamespace(is_running=lambda: False))
        assert tw._pick_session() is None
    tw.close()


def test_twitter_watch_full_coverage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(twitter_watch, "DATA_DIR", tmp_path)
    monkeypatch.setattr("monika.core.paths.DATA_DIR", tmp_path)
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())

    sess_dir = tmp_path / "sessions"
    sess_dir.mkdir(parents=True, exist_ok=True)
    (sess_dir / "twitter_quarantined.json").write_text("{bad-quar", encoding="utf-8")
    (sess_dir / "twitter_pool_state.json").write_text("{bad-pool", encoding="utf-8")

    def _tw_page(
        *,
        url: str = "https://x.com/i/lists/1?lang=en",
        wait_exc: Exception | None = None,
        login_loc_count: int = 0,
        eval_seq: list[object] | None = None,
        on_goto: object = None,
    ) -> MagicMock:
        p = MagicMock()
        p.url = url

        async def _goto(u: str, **_kw: object) -> None:
            p.url = u
            if callable(on_goto):
                on_goto(p, u)

        p.goto = AsyncMock(side_effect=_goto)
        p.wait_for_selector = AsyncMock(side_effect=wait_exc) if wait_exc is not None else AsyncMock()
        p.locator = MagicMock(return_value=MagicMock(count=AsyncMock(return_value=login_loc_count)))
        if eval_seq is not None:
            p.evaluate = AsyncMock(side_effect=eval_seq)
        else:
            p.evaluate = AsyncMock(return_value=[])
        return p

    # 1. Corrupt cookies, legacy list quarantine, ISO parse, closed scraper, fail-closed string cookies
    page_tw = _tw_page(wait_exc=TimeoutError("no art"))
    ctrl_tw, _ = _make_pw_browser_ctrl(page_tw)
    monkeypatch.setattr(twitter_watch, "get_playwright_browser_controller", lambda: ctrl_tw)

    tw = twitter_watch.TwitterWatchScraper(list_url="https://x.com/i/lists/1?lang=en")
    assert tw._load_quarantined() == {}
    assert twitter_watch._parse_iso_dt("invalid-iso") is None
    assert twitter_watch._parse_iso_dt("2026-11-20T12:00:00") is not None
    assert twitter_watch._parse_twitter_article_html("", cutoff_time=datetime.now(UTC), seen_urls=set()) == (
        None,
        False,
    )
    tw._mark_quarantined("same_sess.json")
    assert "same_sess.json" in tw._load_quarantined()

    (sess_dir / "twitter_quarantined.json").write_text(json.dumps(["legacy_sess.json", 123, ""]), encoding="utf-8")
    assert "legacy_sess.json" in tw._load_quarantined()
    (sess_dir / "twitter_quarantined.json").write_text(json.dumps({"ok": 123}), encoding="utf-8")
    assert tw._load_quarantined() == {}
    (sess_dir / "twitter_quarantined.json").write_text('"non-list-non-dict"', encoding="utf-8")
    assert tw._load_quarantined() == {}

    (sess_dir / "twitter_session_pool.json").write_text("{bad-json", encoding="utf-8")
    assert tw.fetch_latest_tweets() == []
    (sess_dir / "twitter_session_pool.json").unlink(missing_ok=True)
    (sess_dir / "twitter_quarantined.json").unlink(missing_ok=True)
    (sess_dir / "twitter_session_tmp.json").write_text(
        json.dumps([{"name": "auth", "value": "1", "domain": ".x.com"}]), encoding="utf-8"
    )
    (sess_dir / "twitter_pool_state.json").write_text('["not-a-dict"]', encoding="utf-8")
    assert tw._pick_session() == str(sess_dir / "twitter_session_tmp.json")
    (sess_dir / "twitter_session_tmp.json").unlink(missing_ok=True)
    (sess_dir / "twitter_quarantined.json").write_text('{"ok": 123}', encoding="utf-8")

    (sess_dir / "twitter_session_a.json").write_text("{bad-json", encoding="utf-8")
    assert tw._load_cookies(str(sess_dir / "twitter_session_a.json")) is None

    (sess_dir / "twitter_session_a.json").write_text("{}", encoding="utf-8")
    assert tw._load_cookies(str(sess_dir / "twitter_session_a.json")) is None

    (sess_dir / "twitter_session_a.json").write_text('[{"name": ""}]', encoding="utf-8")
    assert tw._load_cookies(str(sess_dir / "twitter_session_a.json")) is None

    (sess_dir / "twitter_session_a.json").write_text('"string-not-obj"', encoding="utf-8")
    assert tw._load_cookies(str(sess_dir / "twitter_session_a.json")) is None

    tw.close()
    assert tw.fetch_latest_tweets() == []
    assert tw.last_fetch_status == "no_browser"

    # 2. Exhaust 2 sessions in fetch_latest_tweets (bad cookies + login wall, plus immediate login wall)
    (sess_dir / "twitter_quarantined.json").unlink(missing_ok=True)
    (sess_dir / "twitter_pool_state.json").unlink(missing_ok=True)
    (sess_dir / "twitter_session_a.json").write_text("{bad-json", encoding="utf-8")
    (sess_dir / "twitter_session_b.json").write_text(
        json.dumps([{"name": "auth", "value": "1", "domain": ".twitter.com"}]), encoding="utf-8"
    )
    rot_page = _tw_page(
        wait_exc=TimeoutError("timeout"), on_goto=lambda p, u: setattr(p, "url", "https://x.com/i/flow/login")
    )
    ctrl_rot, _ = _make_pw_browser_ctrl(rot_page)
    monkeypatch.setattr(twitter_watch, "get_playwright_browser_controller", lambda: ctrl_rot)
    tw_rot = twitter_watch.TwitterWatchScraper()
    assert tw_rot.fetch_latest_tweets() == []
    tw_rot.close()

    # Immediate login wall after hydration (before wait_for_selector) +Sign in locator raising + no articles
    (sess_dir / "twitter_quarantined.json").unlink(missing_ok=True)
    (sess_dir / "twitter_session_a.json").unlink(missing_ok=True)
    no_art_page = _tw_page(wait_exc=TimeoutError("timeout"))
    no_art_page.locator = MagicMock(return_value=MagicMock(count=AsyncMock(side_effect=RuntimeError("loc err"))))
    ctrl_no_art, _ = _make_pw_browser_ctrl(no_art_page)
    monkeypatch.setattr(twitter_watch, "get_playwright_browser_controller", lambda: ctrl_no_art)
    tw_no_art = twitter_watch.TwitterWatchScraper()
    assert tw_no_art.fetch_latest_tweets() == []
    tw_no_art.close()

    # 3. Rich article parsing via _parse_twitter_article_html & afetch_latest_tweets
    (sess_dir / "twitter_quarantined.json").unlink(missing_ok=True)
    fresh_iso = (datetime.now(UTC) - timedelta(minutes=5)).isoformat().replace("+00:00", "Z")
    old_iso = "2020-01-01T00:00:00Z"

    art_htmls = [
        "",
        "<article>no permalink</article>",
        '<article><a href="/u/status/1">link</a><span>no time</span></article>',
        '<article><a href="/u/status/2">link</a><time datetime="">t</time></article>',
        f'<article><a href="/u/status/3">link</a><time datetime="{fresh_iso}"></time><div data-testid="socialContext">Pinned</div><div data-testid="tweetText">Ignore pinned</div></article>',
        f'<article><a href="/u/status/4">link</a><time datetime="{fresh_iso}"></time><div data-testid="socialContext">Suggested topic</div><div data-testid="User-Name"><span>DisplayOnly</span></div><div data-testid="tweetPhoto"></div><div data-testid="tweetPhoto"><img src=""/></div><div data-testid="tweetText">Non retweet social context</div></article>',
        f'<article><a href="/u/status/402">link</a><time datetime="{fresh_iso}"></time><div data-testid="User-Name"><span>DisplayOnly</span></div><div data-testid="tweetPhoto"></div><div data-testid="tweetPhoto"><img src=""/></div></article>',
        f'<article><a href="/u/status/5">link</a><time datetime="{fresh_iso}"></time><div data-testid="User-Name"><span>Name</span><span>@TraderOne</span></div><div data-testid="socialContext">Reposted by Bot</div><div data-testid="tweetText">Market break</div><div data-testid="tweetPhoto"><img src="https://pbs.twimg.com/img1.jpg"/></div></article>',
        f'<article><a href="/u/status/5">dup</a><time datetime="{fresh_iso}"></time><div data-testid="tweetText">Dup</div></article>',
    ] + [
        f'<article><a href="/u/status/{10 + i}">old</a><time datetime="{old_iso}"></time><div data-testid="tweetText">Old</div></article>'
        for i in range(6)
    ]

    assert twitter_watch._parse_twitter_article_html("\x00", cutoff_time=datetime.now(UTC), seen_urls=set()) == (
        None,
        False,
    )
    assert (
        twitter_watch._parse_twitter_article_html(
            '<article><a href="/u/status/999">x</a><time datetime="t"></time>',
            cutoff_time=datetime.now(UTC),
            seen_urls=set(),
        )[0]
        is None
    )
    with monkeypatch.context() as mp_lx:
        mp_lx.setattr(
            twitter_watch.lxml_html, "fromstring", lambda *_a, **_kw: (_ for _ in ()).throw(ValueError("bad"))
        )
        assert twitter_watch._parse_twitter_article_html(
            '<article><a href="/u/status/998">x</a></article>',
            cutoff_time=datetime.now(UTC),
            seen_urls=set(),
        ) == (None, False)

    parse_page = _tw_page(eval_seq=[art_htmls, None])
    ctrl_parse, _ = _make_pw_browser_ctrl(parse_page)
    monkeypatch.setattr(twitter_watch, "get_playwright_browser_controller", lambda: ctrl_parse)
    with twitter_watch.TwitterWatchScraper() as tw_parse:
        tweets = tw_parse.fetch_latest_tweets(max_age_minutes=60)
        assert len(tweets) == 2 and tweets[1].username == "traderone" and tweets[1].is_retweet is True

    # 4. max_fetch_limit=1 break, monotonic deadline break, 8 scrolls, clear_cookies/close error swallow, CancelledError
    lim_arts = [
        f'<article><a href="/u/status/101">a</a><time datetime="{fresh_iso}"></time><div data-testid="tweetText">One</div></article>',
        f'<article><a href="/u/status/102">b</a><time datetime="{fresh_iso}"></time><div data-testid="tweetText">Two</div></article>',
    ]
    lim_page = _tw_page(eval_seq=[lim_arts, None])
    ctrl_lim, ctx_lim = _make_pw_browser_ctrl(lim_page)
    ctx_lim.clear_cookies.side_effect = [None, RuntimeError("clear err")]
    ctx_lim.close.side_effect = RuntimeError("close err")
    monkeypatch.setattr(twitter_watch, "get_playwright_browser_controller", lambda: ctrl_lim)
    tw_lim = twitter_watch.TwitterWatchScraper()
    tw_lim.max_fetch_limit = 1
    assert len(tw_lim.fetch_latest_tweets()) == 1
    tw_lim.close()

    # Monotonic timeout inside outer & inner scroll loop
    ticks = iter([0.0, 20.0, 40.0, 80.0, 100.0])
    tw_dead = twitter_watch.TwitterWatchScraper()
    lim_page2 = _tw_page(eval_seq=[lim_arts])
    ctrl_dead, _ = _make_pw_browser_ctrl(lim_page2)
    monkeypatch.setattr(twitter_watch, "get_playwright_browser_controller", lambda: ctrl_dead)
    with monkeypatch.context() as mp:
        mp.setattr(twitter_watch, "time", SimpleNamespace(monotonic=lambda: next(ticks, 100.0)))
        tw_dead.fetch_latest_tweets()
    tw_dead.close()

    # Outer loop reaches 8 scrolls naturally + route_handler + non-list evaluate + minimal context/page without optional attrs
    captured_tw_routes: list[object] = []

    async def _cap_route(_pat: str, handler: object) -> None:
        captured_tw_routes.append(handler)

    empty_scroll_page = _tw_page(eval_seq=["not-a-list"] * 8)
    ctrl_scroll, ctx_scroll = _make_pw_browser_ctrl(empty_scroll_page)
    ctx_scroll.route = AsyncMock(side_effect=_cap_route)
    monkeypatch.setattr(twitter_watch, "get_playwright_browser_controller", lambda: ctrl_scroll)
    tw_scroll = twitter_watch.TwitterWatchScraper()
    assert tw_scroll.fetch_latest_tweets() == []
    r_tw = MagicMock(request=MagicMock(url="https://x.com/", resource_type="document"), continue_=AsyncMock())
    with monkeypatch.setattr.__self__.context() if False else monkeypatch.context() as mp_rt:
        mp_rt.setattr(
            "monika.infrastructure.browser.playwright_controller.async_validate_request_url",
            AsyncMock(return_value="https://x.com/"),
        )
        asyncio.run(captured_tw_routes[-1](r_tw))
    tw_scroll.close()

    min_page = MagicMock(spec=["goto", "wait_for_selector", "url"])
    min_page.url = "https://x.com/i/lists/1?lang=en"
    min_page.goto = AsyncMock()
    min_page.wait_for_selector = AsyncMock()
    min_ctx = MagicMock(spec=["new_page", "close"])
    min_ctx.new_page = AsyncMock(return_value=min_page)
    min_ctx.close = AsyncMock()
    min_br = SimpleNamespace(new_context=AsyncMock(return_value=min_ctx))

    class _MinTwCtrl:
        @asynccontextmanager
        async def acquire_browser(self, priority: str = "normal"):
            yield min_br

    monkeypatch.setattr(twitter_watch, "get_playwright_browser_controller", lambda: _MinTwCtrl())
    tw_min = twitter_watch.TwitterWatchScraper()
    assert tw_min.fetch_latest_tweets() == []
    tw_min.close()

    # Controller failure & CancelledError in afetch_latest_tweets
    class _ErrCtrl:
        @asynccontextmanager
        async def acquire_browser(self, priority: str = "normal"):
            if False:
                yield None
            raise RuntimeError("pw down")

    monkeypatch.setattr(twitter_watch, "get_playwright_browser_controller", lambda: _ErrCtrl())
    tw_err_pw = twitter_watch.TwitterWatchScraper()
    assert tw_err_pw.fetch_latest_tweets() == []
    assert tw_err_pw.last_fetch_status == "error"

    class _CancelCtrl:
        @asynccontextmanager
        async def acquire_browser(self, priority: str = "normal"):
            if False:
                yield None
            raise asyncio.CancelledError()

    monkeypatch.setattr(twitter_watch, "get_playwright_browser_controller", lambda: _CancelCtrl())
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(tw_err_pw.afetch_latest_tweets())
