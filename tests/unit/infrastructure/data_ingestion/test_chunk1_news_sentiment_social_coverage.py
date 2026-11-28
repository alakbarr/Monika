"""Full-coverage unit tests for Chunk 1 of infrastructure/data_ingestion."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from monika.core.primitives import clock
from monika.infrastructure.data_ingestion.scrapers import base_scraper
from monika.infrastructure.data_ingestion.scrapers import profile_reaper as reaper_mod
from monika.infrastructure.data_ingestion.scrapers.news import kitco_news, rss_base, rss_rba, tradingview_news
from monika.infrastructure.data_ingestion.scrapers.news.rss_boe import BoeRssScraper
from monika.infrastructure.data_ingestion.scrapers.news.rss_boj import BojRssScraper
from monika.infrastructure.data_ingestion.scrapers.news.rss_ecb import EcbRssScraper
from monika.infrastructure.data_ingestion.scrapers.news.rss_fed import FedRssScraper
from monika.infrastructure.data_ingestion.scrapers.profile_reaper import BrowserProfileReaper
from monika.infrastructure.data_ingestion.scrapers.sentiment import (
    binance_sentiment,
    fxssi_sentiment,
    myfxbook_sentiment,
)
from monika.infrastructure.data_ingestion.scrapers.social import twitter_watch
from monika.infrastructure.database.domain_models.market import PriceOHLCV
from monika.infrastructure.database.models import SystemConfig


class _FakeCookiesSetter:
    def __init__(self, fail_on_call: int = 0) -> None:
        self.calls = 0
        self.fail_on_call = fail_on_call
        self.recorded: list[object] = []

    def cookies(self, payload: object) -> None:
        self.calls += 1
        if self.fail_on_call and self.calls == self.fail_on_call:
            raise RuntimeError("cookie error")
        self.recorded.append(payload)


class _FakeWait:
    def __init__(self, result: bool = True, exc: Exception | None = None, call_exc: Exception | None = None) -> None:
        self.result = result
        self.exc = exc
        self.call_exc = call_exc

    def __call__(self, secs: float = 0.0) -> None:
        if self.call_exc is not None:
            raise self.call_exc

    def ele_displayed(self, selector: str, timeout: float = 10.0) -> bool:
        if self.exc is not None:
            raise self.exc
        return self.result


class _FakeScroll:
    def __init__(self) -> None:
        self.downs: list[int] = []

    def down(self, px: int) -> None:
        self.downs.append(px)


class _FakeBrowserOptions:
    def set_local_port(self, port: int) -> None:
        return None

    def set_browser_path(self, path: str) -> None:
        return None

    def set_user_data_path(self, path: str) -> None:
        return None

    def set_pref(self, key: str, value: object) -> None:
        return None

    def set_timeouts(self, **kwargs: object) -> None:
        return None

    def set_load_mode(self, mode: str) -> None:
        return None

    def no_imgs(self, flag: bool) -> None:
        return None

    def headless(self, flag: bool) -> None:
        return None

    def set_user_agent(self, ua: str) -> None:
        return None

    def set_argument(self, arg: str) -> None:
        return None


class _FakeElement:
    def __init__(
        self,
        text: str = "",
        attrs: dict[str, str] | None = None,
        children: dict[str, _FakeElement] | None = None,
        parent_ele: _FakeElement | None = None,
        html: str = "",
        raise_on_text: bool = False,
    ) -> None:
        self._text = text
        self._attrs = attrs or {}
        self._children = children or {}
        self._parent = parent_ele
        self.html = html
        self._raise_on_text = raise_on_text

    @property
    def text(self) -> str:
        if self._raise_on_text:
            raise RuntimeError("element text error")
        return self._text

    def attr(self, key: str) -> str | None:
        return self._attrs.get(key)

    def parent(self, selector: str, timeout: float = 0.5) -> _FakeElement | None:
        return self._parent

    def ele(self, selector: str, timeout: float = 0.5) -> _FakeElement | None:
        return self._children.get(selector)


class _FakePage:
    def __init__(self) -> None:
        self.process_id = None
        self.url = "https://example.com/"
        self.title = "Clean Page"
        self.html = ""
        self.set = _FakeCookiesSetter()
        self.wait_obj = _FakeWait()
        self.scroll = _FakeScroll()
        self._ele_map: dict[str, object] = {}
        self._eles_map: dict[str, list[object]] = {}
        self.get_raises_for: set[str] = set()
        self.eles_raises_for: set[str] = set()
        self.ele_raises_for: set[str] = set()
        self.wait_raises: bool = False
        self.on_get: object = None
        self.quit_calls = 0

    @property
    def wait(self) -> object:
        if self.wait_raises:
            raise RuntimeError("wait crashed")
        return self.wait_obj

    def wait_fn(self, secs: float) -> None:
        if self.wait_raises:
            raise RuntimeError("page wait crashed")

    def __call__(self, *args: object, **kwargs: object) -> None:
        return None

    def get(self, url: str, timeout: float = 10.0) -> None:
        self.url = url
        if url in self.get_raises_for:
            raise RuntimeError(f"get failed for {url}")
        if callable(self.on_get):
            self.on_get(self, url)

    def ele(self, selector: str, timeout: float = 0.5) -> object:
        if selector in self.ele_raises_for:
            raise RuntimeError(f"ele error {selector}")
        return self._ele_map.get(selector)

    def eles(self, selector: str, timeout: float = 0.5) -> list[object]:
        if selector in self.eles_raises_for:
            raise RuntimeError(f"eles error {selector}")
        return list(self._eles_map.get(selector, []))

    def quit(self, timeout: float = 2.0, force: bool = True) -> None:
        self.quit_calls += 1


class _FakeWaitMethodPage(_FakePage):
    """Variant whose .wait works both as page.wait.ele_displayed(...) and page.wait(secs)."""

    def __init__(self, raise_wait: bool = False) -> None:
        super().__init__()
        self.wait_obj = _FakeWait(
            result=True,
            call_exc=RuntimeError("wait fail") if raise_wait else None,
        )


def _install_fake_browser(monkeypatch: pytest.MonkeyPatch, page_factory: object) -> None:
    monkeypatch.setattr(base_scraper, "ChromiumOptions", _FakeBrowserOptions)
    monkeypatch.setattr(base_scraper, "ChromiumPage", page_factory)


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

    async def _fake_fetch(
        url: str, headers: dict[str, str], timeout_seconds: float, **_kw: object
    ) -> tuple[int, dict[str, str], bytes]:
        return 200, {}, rss_xml

    monkeypatch.setattr(
        rss_base.HttpClientFactory,
        "get_instance",
        lambda: SimpleNamespace(fetch_public_url=_fake_fetch),
    )
    rba = rss_rba.RbaRssScraper()
    async_items = await rba.afetch_news(limit=10)
    assert len(async_items) == 2
    async_single = await rba.afetch_news(limit=5, feed_url="https://www.rba.gov.au/rss/rss-cb-speeches.xml")
    assert len(async_single) == 2

    fake_feed = SimpleNamespace(
        status=200,
        bozo=0,
        entries=[
            {"title": "Hold", "link": "https://rba.gov.au/1"},
            {"title": "Speech", "link": "https://rba.gov.au/2"},
        ],
    )
    fake_feedparser = SimpleNamespace(parse=lambda *a, **kw: fake_feed)
    monkeypatch.setitem(sys.modules, "feedparser", fake_feedparser)
    sync_items = rba.fetch_news(limit=10)
    assert len(sync_items) == 2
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
    with monkeypatch.context() as mp_strip:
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
    monkeypatch.setattr(tradingview_news, "DATA_DIR", tmp_path)
    monkeypatch.setattr("monika.core.paths.DATA_DIR", tmp_path)
    monkeypatch.setattr(tradingview_news.time, "sleep", lambda s: None)
    monkeypatch.setenv("TRADINGVIEW_WATCHLIST_ID", "")
    monkeypatch.setenv("SCRAPER_ALLOW_GUI_FALLBACK", "false")
    tradingview_news.TradingViewNewsScraper.reset_http_failure_count()

    class _FakeHttpxResp:
        def __init__(self, status_code: int, payload: object) -> None:
            self.status_code = status_code
            self.content = json.dumps(payload).encode("utf-8") if not isinstance(payload, bytes) else payload

    class _FakeHttpxClient:
        def __init__(self, responses: list[object], fail_enter: bool = False) -> None:
            self._responses = list(responses)
            self._fail_enter = fail_enter

        def __enter__(self) -> _FakeHttpxClient:
            if self._fail_enter:
                raise RuntimeError("httpx client init error")
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def get(self, url: str, headers: dict[str, str] | None = None) -> _FakeHttpxResp:
            nxt = self._responses.pop(0)
            if isinstance(nxt, Exception):
                raise nxt
            return nxt

    # Watchlist empty from env/settings + closed fetch_news + _save_to_jsonl empty
    base_page = _FakePage()
    _install_fake_browser(monkeypatch, lambda opts: base_page)
    tv_plain = tradingview_news.TradingViewNewsScraper(settings={})
    assert tv_plain.target_url == "https://www.tradingview.com/news-flow/"
    tv_plain._save_to_jsonl([])
    tv_plain.close()
    assert tv_plain.fetch_news() == []

    # _prepare_session invalid JSON + os.path.exists failure + partial cookie failure + _save_to_jsonl OSError
    sess_dir = tmp_path / "sessions"
    sess_dir.mkdir(parents=True, exist_ok=True)
    sess_file = sess_dir / "tv_session.json"
    sess_file.write_text("{bad-json", encoding="utf-8")

    tv_wl = tradingview_news.TradingViewNewsScraper(
        settings={"scraping": {"tradingview_watchlist_id": "12345"}}, lazy=False
    )
    tv_wl._prepare_session()  # hits invalid JSON warning

    sess_file.write_text('[{"name": "sid", "value": "x"}]', encoding="utf-8")
    base_page.set = _FakeCookiesSetter(fail_on_call=2)
    tv_wl._prepare_session()  # second cookies() raises cleanly -> _cookies_injected=True
    tv_wl.close()

    # Outer _find_session_file error via os.path.exists raising
    tv_err = tradingview_news.TradingViewNewsScraper(watchlist_id="99", lazy=False)
    with monkeypatch.context() as mp:
        mp.setattr(os.path, "exists", lambda p: (_ for _ in ()).throw(OSError("stat fail")))
        tv_err._prepare_session()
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

    # Browser fallback paths (after 3 consecutive HTTP failures with authenticated watchlist)
    wait_sel = 'css:[data-qa-id="news-headline-card"], [data-name="news-headline-card"], a[href*="/news/"], article, [data-qa-id="empty-state-cards"]'
    art_sel = 'css:[data-qa-id="news-headline-card"], [data-name="news-headline-card"], a[href*="/news/"], article'

    tv_page = _FakePage()
    tv_page.wait_obj = _FakeWait(result=True)
    tv_page._ele_map['css:[data-qa-id="empty-state-cards"]'] = _FakeElement(text="Empty")
    tv_page._eles_map["tag:p"] = [
        _FakeElement(text="Too short"),
        _FakeElement(text="A very detailed macro paragraph exceeding twenty chars."),
    ]
    tv_page.get_raises_for.add("https://www.tradingview.com/news/fail")
    tv_page._eles_map[art_sel] = [
        _FakeElement(text="Short", attrs={"href": "/news/short"}),
        _FakeElement(
            text="Valid headline exceeding fifteen chars",
            attrs={"href": "/news/valid-story"},
            children={
                'css:[data-qa-id="news-headline-title"]': _FakeElement(text="Title Over Fifteen Chars"),
                "tag:relative-time": _FakeElement(attrs={"event-time": "2026-11-20T10:00:00Z"}),
                'css:[data-qa-id="news-headline-description"], [data-qa-id="news-headline-body"], p, span': _FakeElement(
                    text="Detailed summary text"
                ),
            },
        ),
        _FakeElement(text="", attrs={"href": "/news/boom"}, raise_on_text=True),
        _FakeElement(
            text="Second Valid Headline Over Fifteen",
            attrs={"href": "/news/fail"},
            children={'css:[data-qa-id="news-headline-title"]': _FakeElement(text="Second Valid Title Over 15")},
        ),
        _FakeElement(text="Limit Break Headline Over Fifteen", attrs={"href": "/news/extra"}),
    ]
    _install_fake_browser(monkeypatch, lambda opts: tv_page)
    with monkeypatch.context() as mp:
        mp.setattr(tradingview_news, "fetch_public_url_sync", lambda *a, **kw: (500, "text/plain", b""))
        tv_full = tradingview_news.TradingViewNewsScraper(watchlist_id="555")
        tv_full._cookies_injected = True
        res_full = tv_full.fetch_news(limit=2, fetch_full_content=True)
        assert len(res_full) == 1
        tv_full.close()

    # Empty state raising + no full content + empty paragraphs in full_content fallback
    tv_page2 = _FakePage()
    tv_page2.wait_obj = _FakeWait(result=True)
    tv_page2.ele_raises_for.add('css:[data-qa-id="empty-state-cards"]')
    tv_page2._eles_map[art_sel] = [
        _FakeElement(text="Headline One Exceeding Fifteen", attrs={"href": "/news/one"}),
        _FakeElement(text="Headline Two Exceeding Fifteen", attrs={"href": "/news/two"}),
    ]
    _install_fake_browser(monkeypatch, lambda opts: tv_page2)
    with monkeypatch.context() as mp:
        mp.setattr(tradingview_news, "fetch_public_url_sync", lambda *a, **kw: (500, "text/plain", b""))
        tv_no_full = tradingview_news.TradingViewNewsScraper(watchlist_id="555")
        tv_no_full._cookies_injected = True
        assert len(tv_no_full.fetch_news(limit=5, fetch_full_content=False)) == 2
        assert len(tv_no_full.fetch_news(limit=1, fetch_full_content=True)) == 1
        tv_no_full.close()

    # is_closed mid-loop in article loop & full_content loop + browser without cookies + navigate fail
    tv_page_close = _FakePage()
    tv_page_close.wait_obj = _FakeWait(result=True)

    class _ClosingRef:
        scraper: tradingview_news.TradingViewNewsScraper | None = None

    class _ClosingEle(_FakeElement):
        @property
        def text(self) -> str:
            if _ClosingRef.scraper is not None:
                _ClosingRef.scraper.is_closed = True
            return super().text

    tv_page_close._eles_map[art_sel] = [
        _FakeElement(text="First Headline Over Fifteen", attrs={"href": "/news/first"}),
        _ClosingEle(text="Second Headline Triggers Close", attrs={"href": "/news/second"}),
    ]
    _install_fake_browser(monkeypatch, lambda opts: tv_page_close)
    with monkeypatch.context() as mp:
        mp.setattr(tradingview_news, "fetch_public_url_sync", lambda *a, **kw: (500, "text/plain", b""))
        tv_close1 = tradingview_news.TradingViewNewsScraper(watchlist_id="555")
        _ClosingRef.scraper = tv_close1
        tv_close1.fetch_news(limit=5, fetch_full_content=False)

    tv_page_close2 = _FakePage()
    tv_page_close2.wait_obj = _FakeWait(result=True)
    tv_page_close2._eles_map[art_sel] = [
        _FakeElement(text="Full One Headline Exceeding Fifteen", attrs={"href": "/news/f1"}),
        _FakeElement(text="Full Two Headline Exceeding Fifteen", attrs={"href": "/news/f2"}),
    ]
    _install_fake_browser(monkeypatch, lambda opts: tv_page_close2)
    with monkeypatch.context() as mp:
        mp.setattr(tradingview_news, "fetch_public_url_sync", lambda *a, **kw: (500, "text/plain", b""))
        tv_close2 = tradingview_news.TradingViewNewsScraper(watchlist_id="555")
        tv_page_close2.on_get = lambda p, u: setattr(tv_close2, "is_closed", True) if "/news/f1" in u else None
        assert len(tv_close2.fetch_news(limit=5, fetch_full_content=True)) == 1

    # Browser navigate fail & outer browser exception with raise_on_error=True + session missing in browser
    fail_nav_page = _FakePage()
    fail_nav_page.wait_obj = _FakeWait(result=False)
    _install_fake_browser(monkeypatch, lambda opts: fail_nav_page)
    with monkeypatch.context() as mp:
        mp.setattr(tradingview_news, "fetch_public_url_sync", lambda *a, **kw: (500, "text/plain", b""))
        tv_nav_fail = tradingview_news.TradingViewNewsScraper(watchlist_id="555")
        assert tv_nav_fail.fetch_news(raise_on_error=False) == []
        with pytest.raises(tradingview_news.ScraperFetchError):
            tv_nav_fail.fetch_news(raise_on_error=True)

    boom_page = _FakePage()
    boom_page.wait_obj = _FakeWait(result=True)
    boom_page.eles_raises_for.add(art_sel)
    _install_fake_browser(monkeypatch, lambda opts: boom_page)
    with monkeypatch.context() as mp:
        mp.setattr(tradingview_news, "fetch_public_url_sync", lambda *a, **kw: (404, "text/plain", b""))
        with pytest.raises(tradingview_news.ScraperFetchError):
            tradingview_news.TradingViewNewsScraper(watchlist_id="555").fetch_news(raise_on_error=True)

    # Empty state None branch
    tv_page_none_empty = _FakePage()
    tv_page_none_empty.wait_obj = _FakeWait(result=True)
    _install_fake_browser(monkeypatch, lambda opts: tv_page_none_empty)
    with monkeypatch.context() as mp:
        mp.setattr(tradingview_news, "fetch_public_url_sync", lambda *a, **kw: (404, "text/plain", b""))
        tv_none_empty = tradingview_news.TradingViewNewsScraper(watchlist_id="555")
        tv_none_empty._cookies_injected = True
        assert tv_none_empty.fetch_news(limit=1, raise_on_error=False) == []
        tv_none_empty.close()
    tradingview_news.TradingViewNewsScraper.reset_http_failure_count()
    assert wait_sel


def test_profile_reaper_full_coverage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(reaper_mod, "DATA_DIR", tmp_path)
    real_prof_dir = BrowserProfileReaper.get_profiles_dir()
    assert real_prof_dir.exists()
    assert BrowserProfileReaper.prune_profile_caches(profile_name="nonexistent_prof") == 0

    missing_dir = tmp_path / "does_not_exist"
    with monkeypatch.context() as mp:
        mp.setattr(BrowserProfileReaper, "get_profiles_dir", classmethod(lambda cls: missing_dir))
        assert BrowserProfileReaper.prune_profile_caches() == 0
        assert BrowserProfileReaper.prune_stale_test_profiles() == 0

    prof_root = tmp_path / "profiles"
    prof_root.mkdir()
    monkeypatch.setattr(BrowserProfileReaper, "get_profiles_dir", classmethod(lambda cls: prof_root))

    (prof_root / "test_regular_file.txt").write_text("not a dir", encoding="utf-8")
    small_prof = prof_root / "small_profile"
    cache_dir = small_prof / "Default" / "Cache"
    cache_dir.mkdir(parents=True)
    (cache_dir / "tiny.bin").write_bytes(b"abc")
    # Below 10MB threshold -> does not prune
    assert BrowserProfileReaper.prune_profile_caches(max_cache_size_mb=10.0) == 0

    # Force getsize error (hits OSError handler cleanly)
    with monkeypatch.context() as mp:
        mp.setattr(reaper_mod.os.path, "getsize", lambda p: (_ for _ in ()).throw(OSError("perm denied")))
        assert BrowserProfileReaper.prune_profile_caches(max_cache_size_mb=0.0) == 0

    # Stale vs fresh test dirs + rmtree exception
    fresh_dir = prof_root / "test_fresh"
    fresh_dir.mkdir()
    stale_dir = prof_root / "test_old"
    stale_dir.mkdir()
    old_ts = time.time() - (20 * 86400.0)
    os.utime(stale_dir, (old_ts, old_ts))

    with monkeypatch.context() as mp:
        mp.setattr(reaper_mod.shutil, "rmtree", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("rm fail")))
        assert BrowserProfileReaper.prune_profile_caches(max_cache_size_mb=0.0) == 0
        assert BrowserProfileReaper.prune_stale_test_profiles(max_age_days=7.0) == 0

    # Clean real rmtree
    assert BrowserProfileReaper.prune_stale_test_profiles(max_age_days=7.0) == 1


@pytest.mark.asyncio
async def test_binance_fxssi_myfxbook_sentiment_full_coverage(
    db_session, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("SCRAPER_ALLOW_GUI_FALLBACK", "false")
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
        fx._cleanup_active_scraper()

        class _BrokenCloser:
            browser_pid = 12345

            def close(self) -> None:
                raise RuntimeError("close fail")

        broken_fx = fxssi_sentiment.FXSSISentimentFetcher(db_session)
        with monkeypatch.context() as mp:
            mp.setattr(fxssi_sentiment, "kill_process_tree", lambda pid: True)
            setattr(broken_fx, "_active_scraper", _BrokenCloser())
            broken_fx._cleanup_active_scraper()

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

        # Browser wait raising + empty html + page=None + BaseScraper init crash
        with monkeypatch.context() as mp:
            mp.setattr(
                fxssi_sentiment,
                "fetch_public_url_sync",
                lambda *a, **kw: (200, "text/html", b"<p>EURUSD 50% 50%</p>"),
            )
            empty_fx_page = _FakeWaitMethodPage(raise_wait=True)
            _install_fake_browser(monkeypatch, lambda opts: empty_fx_page)
            assert "error" in fx.fetch_sync()

            valid_fx_page = _FakeWaitMethodPage(raise_wait=False)
            valid_fx_page.html = "<p>EURUSD 60% 40%</p>"
            _install_fake_browser(monkeypatch, lambda opts: valid_fx_page)
            assert fx.fetch_sync()["ratios"]["EURUSD"]["long_percent"] == 60.0

            mp.setattr(fxssi_sentiment, "BaseScraper", lambda **kw: (_ for _ in ()).throw(RuntimeError("boot crash")))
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
        gate_fx = threading.Event()
        with monkeypatch.context() as mp:
            mp.setattr(fxssi_sentiment.asyncio, "timeout", lambda s: orig_timeout(0.01))
            mp.setattr(
                fxssi_sentiment.HttpClientFactory,
                "get_instance",
                lambda: _fake_fx_factory(200, b""),
            )

            class _SlowFxScraper(fxssi_sentiment.BaseScraper):
                def __init__(self, **kw: object) -> None:
                    super().__init__(headless=True, lazy=True)

                def navigate_with_fallback(self, *a: object, **kw: object) -> bool:
                    gate_fx.wait(timeout=0.3)
                    return False

            mp.setattr(fxssi_sentiment, "BaseScraper", _SlowFxScraper)
            res_to = await fx.fetch()
            gate_fx.set()
            assert "timed out" in res_to["error"]

            # Also cover self.session is None on error (323->343) and during simulation
            fx_no_db = fxssi_sentiment.FXSSISentimentFetcher(None)
            clock.set_simulated_now(datetime(2026, 11, 20, 12, 0, tzinfo=UTC))
            try:
                assert "error" in await fx_no_db.fetch()
            finally:
                clock.reset_to_system_time()
            gate_fx.clear()
            res_to_no_db = await fx_no_db.fetch()
            gate_fx.set()
            assert "timed out" in res_to_no_db["error"]

        # FXSSI CancelledError propagation inside afetch_via_http (line 358)
        with monkeypatch.context() as mp:

            def _cancel_fx_factory() -> object:
                raise asyncio.CancelledError()

            mp.setattr(fxssi_sentiment.HttpClientFactory, "get_instance", _cancel_fx_factory)
            with pytest.raises(asyncio.CancelledError):
                await fx.fetch()

        # FXSSI live fetch saving DB: HTTP <3 pairs falls through to browser sync (line 358), then HTTP 3 pairs succeeds
        with monkeypatch.context() as mp:
            mp.setattr(
                fxssi_sentiment.HttpClientFactory,
                "get_instance",
                lambda: _fake_fx_factory(200, b"<p>EURUSD 50% 50%</p>"),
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
                "BaseScraper",
                lambda **kw: (_ for _ in ()).throw(AssertionError("pre-fetch <6h cache should skip browser")),
            )
            res_fx_cached = await fx.fetch()
            assert res_fx_cached.get("cached") is True
            assert len(res_fx_cached["ratios"]) == 3

        # Overwrite with dict non-list history (304) then >360 history entries & existing latest config (expire cache between runs)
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

        # CancelledError (expire latest cache first so live scrape runs)
        latest_row.value = "{corrupt"
        await db_session.flush()
        gate_cancel = threading.Event()
        entered_cancel = threading.Event()

        class _CancelFxScraper(fxssi_sentiment.BaseScraper):
            def __init__(self, **kw: object) -> None:
                super().__init__(headless=True, lazy=True)

            def navigate_with_fallback(self, *a: object, **kw: object) -> bool:
                entered_cancel.set()
                gate_cancel.wait(timeout=1.0)
                return False

        with monkeypatch.context() as mp:
            mp.setattr(
                fxssi_sentiment.HttpClientFactory,
                "get_instance",
                lambda: _fake_fx_factory(200, b""),
            )
            mp.setattr(fxssi_sentiment, "BaseScraper", _CancelFxScraper)
            task = asyncio.create_task(fx.fetch())
            while not entered_cancel.is_set():
                await asyncio.sleep(0.005)
            task.cancel()
            gate_cancel.set()
            with pytest.raises(asyncio.CancelledError):
                await task

        # Concurrent DB fallback fresh -> expired -> corrupt (populate fresh cache during scrape so fallback branch fires)
        latest_row.value = json.dumps({"ratios": {"EURUSD": {}}, "fetched_at": "2020-01-01T00:00:00Z"})
        await db_session.flush()

        def _populate_fresh_during_scrape(**_kw):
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
            mp.setattr(fxssi_sentiment, "BaseScraper", _populate_fresh_during_scrape)
            cached_fresh = await fx.fetch()
            assert cached_fresh.get("fallback") is True

        with monkeypatch.context() as mp:
            mp.setattr(
                fxssi_sentiment.HttpClientFactory,
                "get_instance",
                lambda: _fake_fx_factory(500, b""),
            )
            mp.setattr(fxssi_sentiment, "BaseScraper", lambda **kw: (_ for _ in ()).throw(RuntimeError("down")))
            latest_row.value = json.dumps({"ratios": {"EURUSD": {}}, "fetched_at": "2020-01-01T00:00:00Z"})
            await db_session.flush()
            expired_res = await fx.fetch()
            assert "error" in expired_res

            latest_row.value = "{bad-json"
            await db_session.flush()
            corrupt_res = await fx.fetch()
            assert "error" in corrupt_res

        # 3. MyFxBookSentimentFetcher
        assert myfxbook_sentiment._is_cache_fresh("", now_utc) is False
        assert myfxbook_sentiment._is_cache_fresh("bad", now_utc) is False
        assert myfxbook_sentiment._is_cache_fresh("2026-11-20T11:00:00", now_utc) is True
        assert myfxbook_sentiment._is_cache_fresh("2026-11-20T11:00:00Z", datetime(2026, 11, 20, 12, 0)) is True

        mfb = myfxbook_sentiment.MyFxBookSentimentFetcher(db_session)
        mfb._cleanup_active_scraper()
        with monkeypatch.context() as mp:
            mp.setattr(myfxbook_sentiment, "kill_process_tree", lambda pid: True)
            setattr(mfb, "_active_scraper", _BrokenCloser())
            mfb._cleanup_active_scraper()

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
        with monkeypatch.context() as mp_nob:
            mp_nob.setattr(
                myfxbook_sentiment,
                "BaseScraper",
                lambda **_kw: (_ for _ in ()).throw(AssertionError("curl_cffi success should skip browser")),
            )
            res_curl = await mfb.fetch()
            assert res_curl["ratios"]["EURUSD"]["long_percent"] == 65.0

        # Clear fresh DB entry before testing SSRF and fallback paths
        existing_mfb = (
            await db_session.execute(sa_select(SystemConfig).where(SystemConfig.key == "myfxbook_sentiment_latest"))
        ).scalar_one()
        existing_mfb.value = "{expired"
        await db_session.flush()

        curl_state["mode"] = "ssrf"
        assert "SSRF blocked" in (await mfb.fetch())["error"]

        curl_state["mode"] = "boom"
        _install_fake_browser(monkeypatch, lambda opts: None)
        assert "Failed to initialize" in (await mfb.fetch())["error"]

        curl_state["mode"] = "http_empty_html"
        assert "Failed to initialize" in (await mfb.fetch())["error"]

        curl_state["mode"] = "http_403"
        # fetch_sync page=None, exception, BaseScraper crash, valid
        _install_fake_browser(monkeypatch, lambda opts: None)
        assert "Failed to initialize" in mfb.fetch_sync()["error"]

        mfb_good_page = _FakeWaitMethodPage()
        mfb_good_page.html = "<table><tr><td>EURUSD</td><td>SHORT 40%</td><td>LONG 60%</td></tr></table>"
        _install_fake_browser(monkeypatch, lambda opts: mfb_good_page)
        assert mfb.fetch_sync()["ratios"]["EURUSD"]["long_percent"] == 60.0

        mfb_empty_page = _FakeWaitMethodPage()
        mfb_empty_page.html = "<html></html>"
        _install_fake_browser(monkeypatch, lambda opts: mfb_empty_page)
        assert "error" in mfb.fetch_sync()

        with monkeypatch.context() as mp:
            mp.setattr(myfxbook_sentiment, "BaseScraper", lambda **kw: (_ for _ in ()).throw(RuntimeError("mfb boot")))
            assert "mfb boot" in mfb.fetch_sync()["error"]

        # simulated clock
        clock.set_simulated_now(sim_now)
        mfb_sim = await mfb.fetch()
        assert mfb_sim["ratios"]["EURUSD"]["long_percent"] != 50.0
        assert mfb_sim["ratios"]["XAUUSD"]["long_percent"] == 50.0
        clock.reset_to_system_time()

        # Timeout BEFORE saving to DB + Cancel + No-DB + Empty-DB cache miss
        gate_mfb = threading.Event()
        with monkeypatch.context() as mp:
            mp.setattr(myfxbook_sentiment.asyncio, "timeout", lambda s: orig_timeout(0.01))

            class _SlowMfbScraper(myfxbook_sentiment.BaseScraper):
                def __init__(self, **kw: object) -> None:
                    super().__init__(headless=True, lazy=True)

                @property
                def page(self) -> object:
                    return mfb_empty_page

                @page.setter
                def page(self, _value: object) -> None:
                    return None

                def navigate_with_fallback(self, *a: object, **kw: object) -> bool:
                    gate_mfb.wait(timeout=0.3)
                    return False

            mp.setattr(myfxbook_sentiment, "BaseScraper", _SlowMfbScraper)
            res_mfb_to = await mfb.fetch()
            gate_mfb.set()
            assert "timed out" in res_mfb_to["error"]

            mfb_no_db = myfxbook_sentiment.MyFxBookSentimentFetcher(None)
            clock.set_simulated_now(datetime(2026, 11, 20, 12, 0, tzinfo=UTC))
            try:
                assert "error" in await mfb_no_db.fetch()
            finally:
                clock.reset_to_system_time()
            gate_mfb.clear()
            res_mfb_nodb = await mfb_no_db.fetch()
            gate_mfb.set()
            assert "timed out" in res_mfb_nodb["error"]

        # live fetch insert -> pre-fetch <6h cache hit -> stale cache re-fetches and updates DB
        _install_fake_browser(monkeypatch, lambda opts: mfb_good_page)
        assert (await mfb.fetch())["source"] == "myfxbook"

        with monkeypatch.context() as mp:
            mp.setattr(
                myfxbook_sentiment,
                "BaseScraper",
                lambda **kw: (_ for _ in ()).throw(AssertionError("pre-fetch <6h cache should skip browser")),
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
        gate_mc = threading.Event()
        entered_mc = threading.Event()

        class _CancelMfbScraper(myfxbook_sentiment.BaseScraper):
            def __init__(self, **kw: object) -> None:
                super().__init__(headless=True, lazy=True)

            @property
            def page(self) -> object:
                return mfb_empty_page

            @page.setter
            def page(self, _value: object) -> None:
                return None

            def navigate_with_fallback(self, *a: object, **kw: object) -> bool:
                entered_mc.set()
                gate_mc.wait(timeout=1.0)
                return False

        with monkeypatch.context() as mp:
            mp.setattr(myfxbook_sentiment, "BaseScraper", _CancelMfbScraper)
            task_m = asyncio.create_task(mfb.fetch())
            while not entered_mc.is_set():
                await asyncio.sleep(0.005)
            task_m.cancel()
            gate_mc.set()
            with pytest.raises(asyncio.CancelledError):
                await task_m

        # Concurrent DB fallback fresh -> expired -> corrupt
        mfb_row.value = json.dumps({"ratios": {"EURUSD": {}}, "fetched_at": "2020-01-01T00:00:00Z"})
        await db_session.flush()

        def _mfb_populate_and_empty(_opts=None, **_kw):
            mfb_row.value = json.dumps(
                {"ratios": {"EURUSD": {"long_percent": 60.0}}, "fetched_at": datetime.now(UTC).isoformat()}
            )
            return mfb_empty_page

        _install_fake_browser(monkeypatch, _mfb_populate_and_empty)
        assert (await mfb.fetch()).get("fallback") is True

        _install_fake_browser(monkeypatch, lambda opts: mfb_empty_page)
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
    monkeypatch.setattr("monika.core.paths.DATA_DIR", tmp_path)
    sent_alerts: list[str] = []

    class _FakeNotifier:
        async def send_warning(self, msg: str) -> None:
            sent_alerts.append(msg)

    monkeypatch.setattr("monika.infrastructure.notifications.telegram_notifier.AgentNotifier", _FakeNotifier)
    _install_fake_browser(monkeypatch, lambda opts: _FakePage())
    tw = twitter_watch.TwitterWatchScraper()
    assert tw._pick_session() is None
    await asyncio.sleep(0.01)
    assert len(sent_alerts) == 1

    # Cover _alert inner exception (84-85) and outer asyncio.get_running_loop exception (89-90)
    class _ErrNotifier:
        async def send_warning(self, msg: str) -> None:
            raise RuntimeError("telegram error")

    monkeypatch.setattr("monika.infrastructure.notifications.telegram_notifier.AgentNotifier", _ErrNotifier)
    assert tw._pick_session() is None
    await asyncio.sleep(0.01)

    with monkeypatch.context() as mp:
        mp.setattr(asyncio, "get_running_loop", lambda: (_ for _ in ()).throw(ValueError("loop err")))
        assert tw._pick_session() is None
    tw.close()


def test_twitter_watch_full_coverage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("monika.core.paths.DATA_DIR", tmp_path)
    monkeypatch.setattr(twitter_watch.time, "sleep", lambda s: None)

    sess_dir = tmp_path / "sessions"
    sess_dir.mkdir(parents=True, exist_ok=True)
    (sess_dir / "twitter_quarantined.json").write_text("{bad-quar", encoding="utf-8")
    (sess_dir / "twitter_pool_state.json").write_text("{bad-pool", encoding="utf-8")

    # 1. Corrupt cookies + non-dict/non-list cookies + page=None + ?lang=en active page + idempotent quarantine (51->56)
    page_tw = _FakePage()
    page_tw.wait_obj = _FakeWait(result=False)
    _install_fake_browser(monkeypatch, lambda opts: page_tw)
    tw = twitter_watch.TwitterWatchScraper(list_url="https://x.com/i/lists/1?lang=en")
    assert tw._load_quarantined() == []
    assert tw._parse_iso("invalid-iso") is None
    tw._mark_quarantined("same_sess.json")
    tw._mark_quarantined("same_sess.json")
    # list_url already containing lang=en on active page (166->170) + bad pool_state.json (101-102)
    (sess_dir / "twitter_session_pool.json").write_text("{bad-json", encoding="utf-8")
    assert tw.fetch_latest_tweets() == []
    (sess_dir / "twitter_session_pool.json").unlink(missing_ok=True)

    (sess_dir / "twitter_session_a.json").write_text("{bad-json", encoding="utf-8")
    assert tw._load_cookies(str(sess_dir / "twitter_session_a.json")) is None

    (sess_dir / "twitter_session_a.json").write_text('"string-not-obj"', encoding="utf-8")
    assert tw._load_cookies(str(sess_dir / "twitter_session_a.json")) == "string-not-obj"

    tw.page = None
    assert tw.fetch_latest_tweets() == []
    assert tw.last_fetch_status == "no_browser"
    tw.close()

    # 2. Exhaust 2 sessions in fetch_latest_tweets (181-182 bad cookies + login wall, 173->227 loop completion)
    (sess_dir / "twitter_quarantined.json").unlink(missing_ok=True)
    (sess_dir / "twitter_pool_state.json").unlink(missing_ok=True)
    (sess_dir / "twitter_session_a.json").write_text("{bad-json", encoding="utf-8")
    (sess_dir / "twitter_session_b.json").write_text(
        json.dumps([{"name": "auth", "value": "1", "domain": ".twitter.com"}]), encoding="utf-8"
    )
    rot_page = _FakePage()
    rot_page.set = _FakeCookiesSetter(fail_on_call=2)
    rot_page.wait_obj = _FakeWait(result=False)

    def _hydrate_redirect(p: _FakePage, u: str) -> None:
        if "lists" in u:
            p.url = "https://x.com/i/flow/login"

    rot_page.on_get = _hydrate_redirect
    _install_fake_browser(monkeypatch, lambda opts: rot_page)
    tw_rot = twitter_watch.TwitterWatchScraper()
    assert tw_rot.fetch_latest_tweets() == []
    tw_rot.close()

    # Clean single valid session with no articles rendered at all -> hits line 223-225 & duplicate session break
    (sess_dir / "twitter_quarantined.json").unlink(missing_ok=True)
    (sess_dir / "twitter_session_a.json").unlink(missing_ok=True)
    no_art_page = _FakePage()
    no_art_page.wait_obj = _FakeWait(result=False)
    _install_fake_browser(monkeypatch, lambda opts: no_art_page)
    tw_no_art = twitter_watch.TwitterWatchScraper()
    assert tw_no_art.fetch_latest_tweets() == []
    tw_no_art.close()

    # 3. Rich article parsing (bad link, no time, empty datetime, pinned, other socialContext, retweet, no @ user, photo variants, old cutoff)
    (sess_dir / "twitter_quarantined.json").unlink(missing_ok=True)
    fresh_iso = (datetime.now(UTC) - timedelta(minutes=5)).isoformat().replace("+00:00", "Z")
    old_iso = "2020-01-01T00:00:00Z"

    art_htmls = [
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

    class _BoomArticle:
        @property
        def html(self) -> str:
            raise RuntimeError("bad html")

    parse_page = _FakePage()
    parse_page.wait_obj = _FakeWait(result=True)
    parse_page._eles_map["tag:article"] = [SimpleNamespace(html=h) for h in art_htmls] + [_BoomArticle()]
    _install_fake_browser(monkeypatch, lambda opts: parse_page)

    with monkeypatch.context() as mp:
        # Force lxml failure once to hit html.parser fallback (267-268)
        orig_bs = twitter_watch.BeautifulSoup

        def _bs_fallback(markup: str, parser: str = "html.parser", **kw: object) -> object:
            if parser == "lxml":
                raise RuntimeError("no lxml")
            return orig_bs(markup, parser, **kw)

        mp.setattr(twitter_watch, "BeautifulSoup", _bs_fallback)
        tw_parse = twitter_watch.TwitterWatchScraper()
        tweets = tw_parse.fetch_latest_tweets(max_age_minutes=60)
        assert len(tweets) == 2 and tweets[1].username == "traderone" and tweets[1].is_retweet is True
        tw_parse.close()

    # 4. max_fetch_limit=1 break + is_closed break + monotonic deadline break
    lim_page = _FakePage()
    lim_page.wait_obj = _FakeWait(result=True)
    lim_page._eles_map["tag:article"] = [
        SimpleNamespace(
            html=f'<article><a href="/u/status/101">a</a><time datetime="{fresh_iso}"></time><div data-testid="tweetText">One</div></article>'
        ),
        SimpleNamespace(
            html=f'<article><a href="/u/status/102">b</a><time datetime="{fresh_iso}"></time><div data-testid="tweetText">Two</div></article>'
        ),
    ]
    _install_fake_browser(monkeypatch, lambda opts: lim_page)
    tw_lim = twitter_watch.TwitterWatchScraper()
    tw_lim.max_fetch_limit = 1
    assert len(tw_lim.fetch_latest_tweets()) == 1
    tw_lim.close()

    # Monotonic timeout inside outer & inner scroll loop
    ticks = {"t": 100.0}

    def _fast_mono() -> float:
        ticks["t"] += 20.0
        return ticks["t"]

    _install_fake_browser(monkeypatch, lambda opts: lim_page)
    tw_dead_outer = twitter_watch.TwitterWatchScraper()
    with monkeypatch.context() as mp:
        mp.setattr(twitter_watch.time, "monotonic", _fast_mono)
        tw_dead_outer.fetch_latest_tweets()
    tw_dead_outer.close()

    # Outer loop reaches 8 scrolls naturally + inner is_closed break
    empty_scroll_page = _FakePage()
    empty_scroll_page.wait_obj = _FakeWait(result=True)
    _install_fake_browser(monkeypatch, lambda opts: empty_scroll_page)
    tw_scroll = twitter_watch.TwitterWatchScraper()
    assert tw_scroll.fetch_latest_tweets() == []
    tw_scroll.close()

    # Inner (249) & outer (240) is_closed triggers mid-article iteration
    close_page = _FakePage()
    close_page.wait_obj = _FakeWait(result=True)
    _install_fake_browser(monkeypatch, lambda opts: close_page)
    tw_mid_close = twitter_watch.TwitterWatchScraper()

    class _CloseArticle:
        @property
        def html(self) -> str:
            tw_mid_close.is_closed = True
            return "<article></article>"

    close_page._eles_map["tag:article"] = [_CloseArticle(), SimpleNamespace(html="<article></article>")]
    assert tw_mid_close.fetch_latest_tweets() == []
    tw_mid_close.is_closed = True
    tw_outer_close = twitter_watch.TwitterWatchScraper()
    outer_page = _FakePage()
    outer_page.wait_obj = _FakeWait(result=True)
    setattr(outer_page.scroll, "down", lambda px: setattr(tw_outer_close, "is_closed", True))
    tw_outer_close.page = outer_page
    tw_outer_close.fetch_latest_tweets()
    tw_outer_close.close()
