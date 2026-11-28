"""Full-coverage unit tests for Chunk 2 of infrastructure/data_ingestion (BaseScraper + calendars)."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.infrastructure.browser import stealth_helpers
from monika.infrastructure.data_ingestion.scrapers.calendar import (
    calendar_finnhub,
    calendar_forexfactory,
    calendar_investing,
)
from monika.infrastructure.llm.rate_limiting import http_retry


class _InvLocator:
    def __init__(
        self,
        *,
        count: int = 0,
        html: str = "",
        count_exc: Exception | None = None,
        click_exc: Exception | None = None,
        html_exc: Exception | None = None,
        on_click: object = None,
    ) -> None:
        self._count = count
        self._html = html
        self._count_exc = count_exc
        self._click_exc = click_exc
        self._html_exc = html_exc
        self._on_click = on_click
        self.first = self

    async def count(self) -> int:
        if self._count_exc is not None:
            raise self._count_exc
        return self._count

    async def inner_html(self, timeout: int = 3000) -> str:
        if self._html_exc is not None:
            raise self._html_exc
        return self._html

    async def click(self, timeout: int = 3000) -> None:
        if self._click_exc is not None:
            raise self._click_exc
        if callable(self._on_click):
            self._on_click()


def _make_inv_pw_ctrl(
    *,
    locator_fn: object = None,
    wait_exc: Exception | None = None,
    goto_exc: Exception | None = None,
    content_html: str = "",
    tz_value: object = "UTC",
    eval_exc: Exception | None = None,
    close_exc: Exception | None = None,
) -> object:
    page = MagicMock()
    page.set_viewport_size = AsyncMock()
    page.goto = AsyncMock(side_effect=goto_exc) if goto_exc is not None else AsyncMock()
    page.wait_for_selector = AsyncMock(side_effect=wait_exc) if wait_exc is not None else AsyncMock()
    page.locator = MagicMock(side_effect=locator_fn or (lambda sel: _InvLocator()))
    page.evaluate = AsyncMock(side_effect=eval_exc) if eval_exc is not None else AsyncMock(return_value=tz_value)
    page.content = AsyncMock(return_value=content_html)

    context = MagicMock()
    context.add_init_script = AsyncMock()
    context.route = AsyncMock()
    context.new_page = AsyncMock(return_value=page)
    context.close = AsyncMock(side_effect=close_exc) if close_exc is not None else AsyncMock()
    browser = MagicMock(new_context=AsyncMock(return_value=context))

    class _Ctrl:
        @asynccontextmanager
        async def acquire_browser(self, priority: str = "normal"):
            yield browser

    return _Ctrl(), page, context


@pytest.mark.asyncio
async def test_calendar_finnhub_full_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    orig_async_sleep = asyncio.sleep
    monkeypatch.setattr(calendar_finnhub.time, "sleep", lambda s: None)
    monkeypatch.setattr(calendar_finnhub.asyncio, "sleep", lambda s: orig_async_sleep(0))
    orig_cb = dict(http_retry._CIRCUIT_BREAKER)
    try:
        calendar_finnhub.FinnhubCalendarScraper._endpoint_403_detected = False
        calendar_finnhub.FinnhubCalendarScraper._endpoint_403_until = 0.0
        http_retry._CIRCUIT_BREAKER.clear()

        # Cooldown expiry reset (81-83)
        calendar_finnhub.FinnhubCalendarScraper._endpoint_403_detected = True
        calendar_finnhub.FinnhubCalendarScraper._endpoint_403_until = 1.0
        assert calendar_finnhub.FinnhubCalendarScraper._in_403_cooldown() is False

        # Missing API key
        monkeypatch.setenv("FINNHUB_API_KEY", "")
        no_key = calendar_finnhub.FinnhubCalendarScraper(api_key="")
        assert no_key.fetch_today_events() == []
        assert await no_key.afetch_today_events() == []
        assert no_key.fetch_earnings_calendar() == []
        assert await no_key.afetch_earnings_calendar() == []

        sc = calendar_finnhub.FinnhubCalendarScraper(api_key="demo-key")

        # 403 cooldown skip
        calendar_finnhub.FinnhubCalendarScraper._record_403()
        assert sc.fetch_today_events() == []
        assert await sc.afetch_today_events() == []
        calendar_finnhub.FinnhubCalendarScraper._endpoint_403_detected = False
        calendar_finnhub.FinnhubCalendarScraper._endpoint_403_until = 0.0

        # Circuit breaker open skip (107-108, 222-223)
        http_retry._CIRCUIT_BREAKER["finnhub.io"] = time.time() + 120.0
        assert sc.fetch_today_events() == []
        assert await sc.afetch_today_events() == []
        http_retry._CIRCUIT_BREAKER.pop("finnhub.io", None)

        # Sync HTTP fetch responses via fetch_public_url_sync
        def _use_sync_seq(mp: pytest.MonkeyPatch, seq: list[object]) -> None:
            def _pop_sync(*_a: object, **_kw: object) -> tuple[int, str, bytes]:
                nxt = seq.pop(0)
                if isinstance(nxt, Exception):
                    raise nxt
                assert isinstance(nxt, tuple)
                return nxt

            mp.setattr(calendar_finnhub, "fetch_public_url_sync", _pop_sync)

        # 403 sync
        with monkeypatch.context() as mp:
            _use_sync_seq(mp, [(403, "text/plain", b"")])
            assert sc.fetch_today_events() == []
        calendar_finnhub.FinnhubCalendarScraper._endpoint_403_detected = False
        calendar_finnhub.FinnhubCalendarScraper._endpoint_403_until = 0.0

        # 429, 503, RuntimeError exhausting retries
        with monkeypatch.context() as mp:
            _use_sync_seq(mp, [(429, "text/plain", b""), (503, "text/plain", b""), RuntimeError("net err")])
            with pytest.raises(calendar_finnhub.ScraperFetchError, match="net err"):
                sc.fetch_today_events()
        http_retry._CIRCUIT_BREAKER.pop("finnhub.io", None)

        # 400 immediate ScraperFetchError
        with monkeypatch.context() as mp:
            _use_sync_seq(mp, [(400, "text/plain", b"")])
            with pytest.raises(calendar_finnhub.ScraperFetchError, match="HTTP 400"):
                sc.fetch_today_events()

        # 200 success + parse edge cases + heartbeat exception
        sample_cal = {
            "economicCalendar": [
                {
                    "event": "US CPI",
                    "country": "US",
                    "impact": "high",
                    "actual": "3.1",
                    "estimate": "3.0%",
                    "prev": "--",
                    "unit": "%",
                    "time": "2026-11-20 13:30:00",
                },
                "not-a-dict-raises-in-parse",
            ]
        }
        sample_cal_bytes = json.dumps(sample_cal).encode("utf-8")
        with monkeypatch.context() as mp:
            _use_sync_seq(mp, [(200, "application/json", sample_cal_bytes)])
            mp.setattr(
                "monika.infrastructure.data_ingestion.sources.circuit_breaker.record_feed_heartbeat",
                lambda *a, **kw: None,
            )
            assert len(sc.fetch_today_events()) == 1

        with monkeypatch.context() as mp:
            _use_sync_seq(mp, [(200, "application/json", sample_cal_bytes)])
            mp.setattr(
                "monika.infrastructure.data_ingestion.sources.circuit_breaker.record_feed_heartbeat",
                lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("hb err")),
            )
            evs = sc.fetch_today_events()
            assert len(evs) == 1 and evs[0].actual == "3.1%" and evs[0].forecast == "3.0%" and evs[0].previous is None

        # Earnings sync: symbol & 200 vs 404 error
        with monkeypatch.context() as mp:
            _use_sync_seq(
                mp,
                [(200, "application/json", json.dumps({"earningsCalendar": [{"symbol": "AAPL"}]}).encode("utf-8"))],
            )
            assert sc.fetch_earnings_calendar(symbol="aapl") == [{"symbol": "AAPL"}]

        with monkeypatch.context() as mp:
            _use_sync_seq(mp, [(404, "text/plain", b"")])
            with pytest.raises(calendar_finnhub.ScraperFetchError, match="earnings"):
                sc.fetch_earnings_calendar()

        # Async afetch_today_events + afetch_earnings_calendar via HttpClientFactory.fetch_public_url
        def _use_async_seq(seq: list[tuple[int, object] | Exception]) -> None:
            queue = list(seq)

            async def _fetch_pub(*_a: object, **_kw: object) -> tuple[int, str, bytes]:
                nxt = queue.pop(0)
                if isinstance(nxt, Exception):
                    raise nxt
                code, payload = nxt
                body = json.dumps(payload).encode("utf-8") if payload is not None else b""
                return code, "application/json", body

            monkeypatch.setattr(
                calendar_finnhub.HttpClientFactory,
                "get_instance",
                lambda: SimpleNamespace(fetch_public_url=_fetch_pub),
            )

        _use_async_seq([(403, None)])
        assert await sc.afetch_today_events() == []
        calendar_finnhub.FinnhubCalendarScraper._endpoint_403_detected = False
        calendar_finnhub.FinnhubCalendarScraper._endpoint_403_until = 0.0

        _use_async_seq([(429, None), (502, None), RuntimeError("async net err")])
        with pytest.raises(calendar_finnhub.ScraperFetchError, match="async net err"):
            await sc.afetch_today_events()
        http_retry._CIRCUIT_BREAKER.pop("finnhub.io", None)

        _use_async_seq([(400, None)])
        with pytest.raises(calendar_finnhub.ScraperFetchError, match="HTTP 400"):
            await sc.afetch_today_events()

        _use_async_seq([(200, sample_cal)])
        with monkeypatch.context() as mp:
            mp.setattr(
                "monika.infrastructure.data_ingestion.sources.circuit_breaker.record_feed_heartbeat",
                lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("async hb err")),
            )
            a_evs = await sc.afetch_today_events()
            assert len(a_evs) == 1

        _use_async_seq([(200, {"earningsCalendar": [{"symbol": "MSFT"}]})])
        assert await sc.afetch_earnings_calendar(symbol="msft") == [{"symbol": "MSFT"}]

        _use_async_seq([(500, None)])
        with pytest.raises(calendar_finnhub.ScraperFetchError, match="earnings"):
            await sc.afetch_earnings_calendar()
    finally:
        calendar_finnhub.FinnhubCalendarScraper._endpoint_403_detected = False
        calendar_finnhub.FinnhubCalendarScraper._endpoint_403_until = 0.0
        http_retry._CIRCUIT_BREAKER.clear()
        http_retry._CIRCUIT_BREAKER.update(orig_cb)


def test_calendar_forexfactory_full_coverage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(calendar_forexfactory, "DATA_DIR", tmp_path)
    monkeypatch.setattr("monika.core.paths.DATA_DIR", tmp_path)
    monkeypatch.setenv("SCRAPER_ALLOW_GUI_FALLBACK", "false")

    # _clean_val & _write_cache_atomic edge cases
    assert calendar_forexfactory._clean_val(None) is None
    assert calendar_forexfactory._clean_val("--") is None
    assert calendar_forexfactory._clean_val("2.5%") == "2.5%"
    cache_file = tmp_path / "cache" / "ff_calendar_thisweek.json"
    calendar_forexfactory._write_cache_atomic(cache_file, [])  # 57 empty early return

    with monkeypatch.context() as mp:
        mp.setattr(
            calendar_forexfactory.os, "replace", lambda s, d: (_ for _ in ()).throw(RuntimeError("replace fail"))
        )
        mp.setattr(calendar_forexfactory.os, "unlink", lambda p: (_ for _ in ()).throw(OSError("unlink fail")))
        with pytest.raises(RuntimeError, match="replace fail"):
            calendar_forexfactory._write_cache_atomic(cache_file, [{"title": "x"}])

    # _fetch_faireconomy_feed_http branches (SSRF, non-200, exception, oversized, non-list)
    with pytest.raises(calendar_forexfactory.SSRFViolationError):
        calendar_forexfactory._fetch_faireconomy_feed_http("http://127.0.0.1/private.json")

    with monkeypatch.context() as mp:
        mp.setattr(calendar_forexfactory, "fetch_public_url_sync", lambda *a, **kw: (429, "text/plain", b""))
        assert calendar_forexfactory._fetch_faireconomy_feed_http("https://nfs.faireconomy.media/x.json") is None
        mp.setattr(
            calendar_forexfactory,
            "fetch_public_url_sync",
            lambda *a, **kw: (_ for _ in ()).throw(ValueError("exceeded cap")),
        )
        assert calendar_forexfactory._fetch_faireconomy_feed_http("https://nfs.faireconomy.media/x.json") is None
        mp.setattr(
            calendar_forexfactory,
            "fetch_public_url_sync",
            lambda *a, **kw: (200, "application/json", b"x" * (calendar_forexfactory._MAX_FEED_BYTES + 1)),
        )
        assert calendar_forexfactory._fetch_faireconomy_feed_http("https://nfs.faireconomy.media/x.json") is None
        mp.setattr(
            calendar_forexfactory,
            "fetch_public_url_sync",
            lambda *a, **kw: (200, "application/json", b'{"not": "a list"}'),
        )
        assert calendar_forexfactory._fetch_faireconomy_feed_http("https://nfs.faireconomy.media/x.json") is None

    # _parse_faireconomy_items (non-dict, naive date, bad date, duplicate, custom dateutil no isoparse)
    raw_items = json.loads(
        json.dumps(
            [
                "non-dict",
                {"title": "NFP", "country": "USD", "impact": "High", "date": "2026-11-20T08:30:00", "actual": "200K"},
                {"title": "NFP", "country": "USD", "impact": "High", "date": "2026-11-20T08:30:00"},
                {"title": "BadDate", "country": "", "impact": "Weird", "date": "not-a-date"},
            ]
        )
    )
    parsed = calendar_forexfactory._parse_faireconomy_items(raw_items)
    assert len(parsed) == 2

    ff = calendar_forexfactory.ForexFactoryCalendarScraper(lazy=True)
    ff._save_to_cache([])
    with monkeypatch.context() as mp:
        mp.setattr(calendar_forexfactory, "DATA_DIR", tmp_path)
        bad_f = tmp_path / "cache" / "ff_calendar_thisweek.json"
        bad_f.parent.mkdir(parents=True, exist_ok=True)
        bad_f.write_text("{bad-json", encoding="utf-8")
        assert ff._load_from_cache(max_age_seconds=3600) is None
        bad_f.write_text('{"not": "list"}', encoding="utf-8")
        assert ff._load_from_cache(max_age_seconds=3600) is None
        old_ts = time.time() - 99999
        os.utime(bad_f, (old_ts, old_ts))
        assert ff._load_from_cache(max_age_seconds=10) is None

    # Cache write error in _save_to_cache
    reg_file = tmp_path / "not_a_dir"
    reg_file.write_text("x", encoding="utf-8")
    with monkeypatch.context() as mp:
        mp.setattr(calendar_forexfactory, "DATA_DIR", reg_file)
        ff._save_to_cache([{"title": "A"}])

    # Direct HTML fallback (no legacy DrissionPage browser) + pure HTTP fetch_feed_events paths
    with monkeypatch.context() as mp:
        mp.setattr(
            calendar_forexfactory,
            "fetch_public_url_sync",
            lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("http fail")),
        )
        mp.setattr(
            calendar_forexfactory.HttpClientFactory,
            "get_instance",
            lambda: SimpleNamespace(fetch_public_url=AsyncMock(side_effect=RuntimeError("async http fail"))),
        )
        assert ff.fetch_feed_events(ignore_cache=True) == []
        assert ff.fetch_events(prefer_feed=False) == []
        assert asyncio.run(ff.afetch_events(prefer_feed=False)) == []

        mp.setattr(
            calendar_forexfactory,
            "fetch_public_url_sync",
            lambda *a, **kw: (
                200,
                "application/json",
                b'[{"title":"CPI","country":"USD","impact":"High","date":"2026-11-20T08:30:00Z"}]',
            ),
        )
        evs_direct = ff.fetch_events(prefer_feed=True, ignore_cache=True)
        assert len(evs_direct) == 1 and evs_direct[0].event_name == "CPI"
        assert len(ff.fetch_feed_events(ignore_cache=False)) == 1
        assert len(ff.fetch_feed_events(ignore_cache=True)) == 1  # served after save

        # Stale cache fallback (<24h, >max_cache_age) when HTTP fails logs line 251
        stale_ff = time.time() - 7200
        os.utime(cache_file, (stale_ff, stale_ff))
        mp.setattr(calendar_forexfactory, "fetch_public_url_sync", lambda *a, **kw: (503, "text/plain", b""))
        mp.setattr(
            calendar_forexfactory.HttpClientFactory,
            "get_instance",
            lambda: SimpleNamespace(fetch_public_url=AsyncMock(return_value=(503, "text/plain", b""))),
        )
        assert len(ff.fetch_feed_events(max_cache_age=60, ignore_cache=False)) == 1
        assert len(asyncio.run(ff.afetch_events(prefer_feed=True, max_cache_age=60))) == 1

        cache_file.unlink(missing_ok=True)
        assert ff.fetch_feed_events(ignore_cache=True) == []

        # Non-list / invalid response in _fetch_faireconomy_feed_http returns [] cleanly
        cache_file.unlink(missing_ok=True)
        mp.setattr(calendar_forexfactory, "fetch_public_url_sync", lambda *a, **kw: (200, "application/json", b"[]"))
        assert ff.fetch_feed_events(ignore_cache=True) == []

    # _parse_forexfactory_table_html coverage (dates, impacts, fallbacks, rollover, missing table, is_closed_fn)
    html_ff = """
    <table class="calendar__table">
      <tr class="calendar__row calendar__row--new-day">
        <td class="calendar__date"><span class="date">Nov 20</span></td>
        <td class="calendar__time">All Day</td>
        <td class="calendar__currency">USD</td>
        <td class="calendar__impact"><span class="icon--ff-impact-red"></span></td>
        <td class="calendar__event">CPI</td>
        <td class="calendar__actual">3.0%</td>
        <td class="calendar__forecast">2.9%</td>
        <td class="calendar__previous">2.8%</td>
      </tr>
      <tr class="calendar__row calendar__row--new-day">
        <td class="calendar__date">2026-11-21</td>
        <td class="calendar__time">8:30am</td>
        <td class="calendar__currency">EUR</td>
        <td class="calendar__impact"><span class="icon--ff-impact-ora"></span></td>
        <td class="calendar__event">PMI</td>
      </tr>
      <tr class="calendar__row">
        <td class="calendar__time">bad_non_ampm</td>
        <td class="calendar__currency">GBP</td>
        <td class="calendar__impact"><span class="icon--ff-impact-yel"></span></td>
        <td class="calendar__event">GDP</td>
      </tr>
      <tr class="calendar__row calendar__row--new-day">
        <td class="calendar__date">2026-11-20</td>
        <td class="calendar__time">8:30am UTC</td>
        <td class="calendar__currency">CHF</td>
        <td class="calendar__impact"><span class="icon--ff-impact-other"></span></td>
        <td class="calendar__event">SNB Speech</td>
      </tr>
      <tr class="calendar__row calendar__row--new-day">
        <td class="calendar__date">Nov 20</td>
        <td class="calendar__time">invalid_time_fallback</td>
        <td class="calendar__currency">AUD</td>
        <td class="calendar__event">RBA Note</td>
      </tr>
      <tr class="calendar__row calendar__row--new-day">
        <td class="calendar__date">InvalidDateStrXYZ</td>
        <td class="calendar__time">9:00pm</td>
        <td class="calendar__currency">JPY</td>
        <td class="calendar__impact"></td>
        <td class="calendar__event">Rate</td>
      </tr>
      <tr class="calendar__row calendar__row--new-day">
        <td class="calendar__date"></td>
        <td class="calendar__time">bad_non_ampm</td>
        <td class="calendar__currency">NZD</td>
        <td class="calendar__event">SkippedEmptyDate</td>
      </tr>
      <tr class="calendar__row">
        <td class="calendar__currency">CAD</td>
      </tr>
      <tr class="calendar__row">
        <td class="calendar__event">NoCcy</td>
      </tr>
    </table>
    """
    ff_evs = calendar_forexfactory._parse_forexfactory_table_html(html_ff, "https://www.forexfactory.com/1")
    assert len(ff_evs) == 6

    with ff as ff_ctx:
        assert ff_ctx.fetch_events(prefer_feed=False) == []
    assert ff.is_closed is True

    orig_dt = calendar_forexfactory.datetime

    class _DecDatetime(orig_dt):
        @classmethod
        def now(cls, tz=None):
            return orig_dt(2026, 12, 30, 12, 0, tzinfo=tz)

    class _JanDatetime(orig_dt):
        @classmethod
        def now(cls, tz=None):
            return orig_dt(2027, 1, 2, 12, 0, tzinfo=tz)

    dec_html = (
        '<table class="calendar__table"><tr class="calendar__row calendar__row--new-day">'
        '<td class="calendar__date">Jan 2</td><td class="calendar__time">9:00am</td>'
        '<td class="calendar__currency">USD</td><td class="calendar__event">NY</td></tr></table>'
    )
    with monkeypatch.context() as mp:
        mp.setattr(calendar_forexfactory, "datetime", _DecDatetime)
        assert calendar_forexfactory._parse_forexfactory_table_html(dec_html, "https://www.forexfactory.com/1")[
            0
        ].time.startswith("2027-")

    jan_html = (
        '<table class="calendar__table"><tr class="calendar__row calendar__row--new-day">'
        '<td class="calendar__date">Dec 30</td><td class="calendar__time">9:00am</td>'
        '<td class="calendar__currency">USD</td><td class="calendar__event">PrevY</td></tr>'
        '<tr class="calendar__row calendar__row--new-day">'
        '<td class="calendar__time">9:30am</td><td class="calendar__currency">EUR</td>'
        '<td class="calendar__event">NoDateTd</td></tr>'
        '<tr class="calendar__row calendar__row--new-day">'
        '<td class="calendar__date">Nov 20</td><td class="calendar__time">99:99am</td>'
        '<td class="calendar__currency">GBP</td><td class="calendar__event">BadTimeGoodDate</td></tr></table>'
    )
    with monkeypatch.context() as mp:
        mp.setattr(calendar_forexfactory, "datetime", _JanDatetime)
        evs_mixed = calendar_forexfactory._parse_forexfactory_table_html(jan_html, "https://www.forexfactory.com/1")
        assert evs_mixed[0].time.startswith("2026-") and len(evs_mixed) == 3

    # Empty table, wrapped html root (`doc.tag == "html"`), is_closed_fn break
    assert (
        calendar_forexfactory._parse_forexfactory_table_html(
            "<html><body><div>no table</div></body></html>", "https://ff.com"
        )
        == []
    )
    assert (
        calendar_forexfactory._parse_forexfactory_table_html(html_ff, "https://ff.com", is_closed_fn=lambda: True) == []
    )

    # fetch_forexfactory_feed_direct: fresh cache, corrupt cache -> http, stale 24h cache, no cache -> []
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_text(
        json.dumps([{"title": "DirectCache", "country": "USD", "date": "2026-11-20T08:00:00Z"}]), encoding="utf-8"
    )
    assert len(calendar_forexfactory.fetch_forexfactory_feed_direct()) == 1

    stale_ts = time.time() - 7200
    os.utime(cache_file, (stale_ts, stale_ts))
    with monkeypatch.context() as mp:
        mp.setattr(calendar_forexfactory, "fetch_public_url_sync", lambda *a, **kw: (503, "text/plain", b""))
        assert len(calendar_forexfactory.fetch_forexfactory_feed_direct(max_cache_age=60)) == 1

        cache_file.write_text("{corrupt", encoding="utf-8")
        assert calendar_forexfactory.fetch_forexfactory_feed_direct(ignore_cache=False) == []

        mp.setattr(
            calendar_forexfactory,
            "fetch_public_url_sync",
            lambda *a, **kw: (
                200,
                "application/json",
                json.dumps([{"title": "FreshHTTP", "country": "EUR", "date": "2026-11-20T08:00:00Z"}]).encode("utf-8"),
            ),
        )
        assert len(calendar_forexfactory.fetch_forexfactory_feed_direct(ignore_cache=True)) == 1

        # Fresh non-list cache -> HTTP fail exception -> stale non-list / >86400 cache
        cache_file.write_text('{"not":"list"}', encoding="utf-8")
        mp.setattr(
            calendar_forexfactory,
            "fetch_public_url_sync",
            lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("ff http boom")),
        )
        assert calendar_forexfactory.fetch_forexfactory_feed_direct(max_cache_age=999999) == []

        very_old = time.time() - 200000
        os.utime(cache_file, (very_old, very_old))
        assert calendar_forexfactory.fetch_forexfactory_feed_direct(max_cache_age=60) == []

        # _parse_forexfactory_table_html invalid HTML ValueError + async afetch_forexfactory_feed_direct paths
        assert calendar_forexfactory._parse_forexfactory_table_html("\x00", "https://ff.com") == []

        import asyncio as _ff_asyncio

        cache_file.unlink(missing_ok=True)

        async def _ff_async_ok(*_a: object, **_kw: object) -> tuple[int, str, bytes]:
            return (
                200,
                "application/json",
                json.dumps([{"title": "AsyncDirect", "country": "USD", "date": "2026-11-20T08:00:00Z"}]).encode(
                    "utf-8"
                ),
            )

        mp.setattr(
            calendar_forexfactory.HttpClientFactory,
            "get_instance",
            lambda: SimpleNamespace(fetch_public_url=_ff_async_ok),
        )

        assert len(_ff_asyncio.run(calendar_forexfactory.afetch_forexfactory_feed_direct(ignore_cache=True))) == 1
        # Fresh cache hit on afetch_forexfactory_feed_direct
        assert len(_ff_asyncio.run(calendar_forexfactory.afetch_forexfactory_feed_direct(max_cache_age=3600))) == 1

        # Error, SSRF & ValueError paths on afetch_forexfactory_feed_direct / _afetch_faireconomy_feed_http
        cache_file.unlink(missing_ok=True)
        mp.setattr(
            calendar_forexfactory.HttpClientFactory,
            "get_instance",
            lambda: SimpleNamespace(
                fetch_public_url=lambda *a, **kw: (_ for _ in ()).throw(
                    calendar_forexfactory.SSRFViolationError("loopback")
                )
            ),
        )
        assert _ff_asyncio.run(calendar_forexfactory.afetch_forexfactory_feed_direct(ignore_cache=True)) == []

        mp.setattr(
            calendar_forexfactory.HttpClientFactory,
            "get_instance",
            lambda: SimpleNamespace(
                fetch_public_url=lambda *a, **kw: (_ for _ in ()).throw(ValueError("exceeded cap"))
            ),
        )
        assert (
            _ff_asyncio.run(calendar_forexfactory._afetch_faireconomy_feed_http("https://ff.local/feed.json")) is None
        )
        assert _ff_asyncio.run(calendar_forexfactory.afetch_forexfactory_feed_direct(ignore_cache=True)) == []


def test_calendar_investing_full_coverage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(calendar_investing, "DATA_DIR", tmp_path)
    monkeypatch.setattr("monika.core.paths.DATA_DIR", tmp_path)
    monkeypatch.setattr(calendar_investing.InvestingCalendarScraper, "CACHE_FILE", tmp_path / "cache" / "inv_cal.json")
    monkeypatch.setenv("SCRAPER_ALLOW_GUI_FALLBACK", "false")
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    calendar_investing.InvestingCalendarScraper.clear_cache()

    assert calendar_investing.InvestingCalendarScraper.cleanup_profile_cache_bloat(None) == 0
    with monkeypatch.context() as mp:
        mp.setattr(stealth_helpers, "get_profiles_dir", lambda: tmp_path / "profiles")
        assert calendar_investing.InvestingCalendarScraper.cleanup_profile_cache_bloat("inv_prof") == 0

    # Lazy / non-lazy init + context manager never crashes
    with calendar_investing.InvestingCalendarScraper(lazy_browser=False, profile_name="inv_nonlazy") as non_lazy:
        assert non_lazy.is_closed is False
    assert non_lazy.is_closed is True

    # Disk cache read/write edge cases (expired memory, non-dict disk, expired disk, write OSError)
    c_file = calendar_investing.InvestingCalendarScraper.CACHE_FILE
    c_file.parent.mkdir(parents=True, exist_ok=True)
    calendar_investing.InvestingCalendarScraper._SHARED_CACHE[(False, "default")] = (time.time() - 99999.0, [])
    c_file.write_text("{corrupt-json", encoding="utf-8")
    assert calendar_investing.InvestingCalendarScraper.get_cached_events() is None
    c_file.write_text("[]", encoding="utf-8")
    assert calendar_investing.InvestingCalendarScraper.get_cached_events() is None
    c_file.write_text(json.dumps({"False_default": []}), encoding="utf-8")
    assert calendar_investing.InvestingCalendarScraper.get_cached_events() is None
    old_c = time.time() - 99999.0
    os.utime(c_file, (old_c, old_c))
    assert calendar_investing.InvestingCalendarScraper.get_cached_events() is None
    calendar_investing.InvestingCalendarScraper.save_cached_events(False, None, [])
    c_file.write_text("{corrupt-json-for-save", encoding="utf-8")
    ev_sample = calendar_investing.CalendarEvent(
        time="2026-11-20T12:00:00Z", currency="USD", impact="High", event_name="NFP"
    )
    calendar_investing.InvestingCalendarScraper.save_cached_events(False, None, [ev_sample])
    assert len(calendar_investing.InvestingCalendarScraper.get_cached_events() or []) == 1

    not_dir_p = tmp_path / "not_dir_file"
    not_dir_p.write_text("x", encoding="utf-8")
    with monkeypatch.context() as mp:
        mp.setattr(calendar_investing.InvestingCalendarScraper, "CACHE_FILE", not_dir_p / "inv.json")
        calendar_investing.InvestingCalendarScraper.save_cached_events(False, None, [ev_sample])

    with monkeypatch.context() as mp:
        mp.setattr(Path, "unlink", lambda self, missing_ok=False: (_ for _ in ()).throw(PermissionError("no unlink")))
        calendar_investing.InvestingCalendarScraper.clear_cache()

    # _apply_time_filter_playwright & _extract_calendar_table_html branches
    inv_tf = calendar_investing.InvestingCalendarScraper(lazy_browser=True)
    tf_page_ok = MagicMock()
    tf_page_ok.locator = MagicMock(
        side_effect=lambda sel: _InvLocator(count=1) if "Today" in sel else _InvLocator(count_exc=RuntimeError("skip"))
    )
    assert asyncio.run(inv_tf._apply_time_filter_playwright(tf_page_ok, "Today")) is True
    assert asyncio.run(inv_tf._apply_time_filter_playwright(tf_page_ok, "This Week")) is False

    tbl_page = MagicMock()
    tbl_page.locator = MagicMock(
        side_effect=lambda sel: (
            _InvLocator(count=1, html="<table><tr><td>ok</td></tr></table>")
            if sel == "table"
            else (
                _InvLocator(count=1, html="")
                if "calendar-table" in sel
                else _InvLocator(count=1, html_exc=RuntimeError("inner err"))
            )
        )
    )
    tbl_page.content = AsyncMock(return_value="<html>content</html>")
    assert "<table>" in asyncio.run(inv_tf._extract_calendar_table_html(tbl_page))

    tbl_page.locator = MagicMock(return_value=_InvLocator(count=0))
    assert "<html>content</html>" == asyncio.run(inv_tf._extract_calendar_table_html(tbl_page))
    delattr(tbl_page, "content")
    assert "" == asyncio.run(inv_tf._extract_calendar_table_html(tbl_page))

    # _fallback_forexfactory & _afallback_forexfactory success/error/CancelledError
    with monkeypatch.context() as mp:
        mp.setattr(calendar_forexfactory, "afetch_forexfactory_feed_direct", AsyncMock(return_value=[ev_sample]))
        assert len(inv_tf._fallback_forexfactory()) == 1
        mp.setattr(
            calendar_forexfactory, "afetch_forexfactory_feed_direct", AsyncMock(side_effect=RuntimeError("ff err"))
        )
        assert inv_tf._fallback_forexfactory() == []
        mp.setattr(
            calendar_forexfactory,
            "afetch_forexfactory_feed_direct",
            AsyncMock(side_effect=asyncio.CancelledError()),
        )
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(inv_tf._afallback_forexfactory())

    sample_inv_html = """
    <table>
      <tr><th class="theDay">Jan 2</th></tr>
      <tr><th class="theDay">Dec 30</th></tr>
      <tr><td colspan="8">Invalid Header Text XYZ</td></tr>
      <tr><td></td><td>Time</td><td>Cur</td><td>Event</td><td>Imp</td><td>Act</td><td>For</td><td>Prev</td></tr>
      <tr><td></td><td>14:30</td><td>US</td><td>NFP (Nov)</td><td><span>High</span></td><td>210K</td><td>200K</td><td>190K</td></tr>
      <tr><td></td><td>15:00</td><td>EU</td><td>ECB Speech (Q4)</td><td><span class="opacity-20"></span></td><td>-</td><td>--</td><td>1.0</td></tr>
      <tr><td></td><td>99:99</td><td>GB</td><td>Bank Holiday</td><td><span></span></td><td></td><td></td><td></td></tr>
      <tr><td></td><td>Tentative</td><td>JP</td><td>BoJ Policy (Dec)</td><td><span class="opacity-20"></span><span class="opacity-20"></span></td><td>0.5%</td><td>0.5%</td><td>0.5%</td></tr>
      <tr><td>short</td></tr>
    </table>
    """
    calendar_investing.InvestingCalendarScraper.clear_cache()

    # fast_mode=True, popup click error, invalid ZoneInfo tz, cache hit
    ctrl_fast, _p_fast, _c_fast = _make_inv_pw_ctrl(
        locator_fn=lambda sel: (
            _InvLocator(count=1, click_exc=RuntimeError("pop"))
            if "sign-up" in sel
            else (_InvLocator(count=1, html=sample_inv_html) if "calendar-table" in sel else _InvLocator())
        ),
        tz_value="Invalid/Zone_Name",
    )
    with monkeypatch.context() as mp:
        mp.setattr(calendar_investing, "get_playwright_browser_controller", lambda: ctrl_fast)
        inv_fast = calendar_investing.InvestingCalendarScraper(lazy_browser=True)
        res_fast = inv_fast.fetch_events(fast_mode=True, force_refresh=True)
        assert len(res_fast) == 4
        assert len(inv_fast.fetch_events(fast_mode=True, force_refresh=False)) == 4
        inv_fast.close()

    # Normal mode with time_filter fail, evaluate tz empty & raise, context close raise, route guard, minimal context/page
    inv_routes: list[object] = []
    ctrl_norm, _p_norm, _c_norm = _make_inv_pw_ctrl(
        locator_fn=lambda sel: (
            _InvLocator(count=1, html=sample_inv_html) if "economic-calendar" in sel else _InvLocator()
        ),
        tz_value="  ",
        close_exc=RuntimeError("close err"),
    )

    async def _cap_inv_route(_pat: str, handler: object) -> None:
        inv_routes.append(handler)

    _c_norm.route = AsyncMock(side_effect=_cap_inv_route)
    with monkeypatch.context() as mp:
        mp.setattr(calendar_investing, "get_playwright_browser_controller", lambda: ctrl_norm)
        mp.setattr(calendar_forexfactory, "DATA_DIR", tmp_path)
        mp.setattr(calendar_forexfactory, "afetch_forexfactory_feed_direct", AsyncMock(return_value=[]))
        inv_norm = calendar_investing.InvestingCalendarScraper(lazy_browser=True)
        assert len(inv_norm.fetch_events(fast_mode=False, force_refresh=True)) == 4
        r_inv = MagicMock(
            request=MagicMock(url="https://example.com/", resource_type="document"), continue_=AsyncMock()
        )
        mp.setattr(
            "monika.infrastructure.browser.playwright_controller.async_validate_request_url",
            AsyncMock(return_value="https://example.com/"),
        )
        asyncio.run(inv_routes[-1](r_inv))
        inv_norm.is_closed = True
        assert asyncio.run(inv_norm.afetch_events(force_refresh=True)) == []

    # Minimal context/page lacking optional add_init_script / route / set_viewport_size / evaluate
    min_inv_page = MagicMock(spec=["goto", "wait_for_selector", "locator", "content"])
    min_inv_page.goto = AsyncMock()
    min_inv_page.wait_for_selector = AsyncMock()
    min_inv_page.locator = MagicMock(return_value=_InvLocator(count=0))
    min_inv_page.content = AsyncMock(return_value="")
    min_inv_ctx = MagicMock(spec=["new_page", "close"])
    min_inv_ctx.new_page = AsyncMock(return_value=min_inv_page)
    min_inv_ctx.close = AsyncMock()
    min_inv_br = MagicMock(new_context=AsyncMock(return_value=min_inv_ctx))

    class _MinInvCtrl:
        @asynccontextmanager
        async def acquire_browser(self, priority: str = "normal"):
            yield min_inv_br

    with monkeypatch.context() as mp:
        mp.setattr(calendar_forexfactory, "afetch_forexfactory_feed_direct", AsyncMock(return_value=[]))
        mp.setattr(calendar_investing, "get_playwright_browser_controller", lambda: _MinInvCtrl())
        assert calendar_investing.InvestingCalendarScraper(lazy_browser=True).fetch_events(force_refresh=True) == []

    # CancelledError, outer Playwright exception -> fallback, fast/normal empty table -> fallback
    class _CancelCtrl:
        @asynccontextmanager
        async def acquire_browser(self, priority: str = "normal"):
            if False:
                yield None
            raise asyncio.CancelledError()

    class _ErrCtrl:
        @asynccontextmanager
        async def acquire_browser(self, priority: str = "normal"):
            if False:
                yield None
            raise RuntimeError("pw down")

    with monkeypatch.context() as mp:
        mp.setattr(calendar_forexfactory, "afetch_forexfactory_feed_direct", AsyncMock(return_value=[]))
        mp.setattr(calendar_investing, "get_playwright_browser_controller", lambda: _CancelCtrl())
        inv_edge = calendar_investing.InvestingCalendarScraper(lazy_browser=True)
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(inv_edge.afetch_events(force_refresh=True))

        mp.setattr(calendar_investing, "get_playwright_browser_controller", lambda: _ErrCtrl())
        assert inv_edge.fetch_events(force_refresh=True) == []

        ctrl_empty, _pe, _ce = _make_inv_pw_ctrl(
            wait_exc=TimeoutError("wait err"),
            content_html="<table><tr><td>only one</td></tr></table>",
            eval_exc=RuntimeError("tz eval fail"),
        )
        mp.setattr(calendar_investing, "get_playwright_browser_controller", lambda: ctrl_empty)
        assert inv_edge.fetch_events(fast_mode=True, force_refresh=True) == []
        assert inv_edge.fetch_events(fast_mode=False, force_refresh=True) == []

        # Mid-loop is_closed during time_filters
        inv_mid = calendar_investing.InvestingCalendarScraper(lazy_browser=True)
        mp.setattr(
            inv_mid,
            "_apply_time_filter_playwright",
            AsyncMock(side_effect=lambda p, lbl: setattr(inv_mid, "is_closed", True) or False),
        )
        ctrl_mid, _pm, _cm = _make_inv_pw_ctrl(
            locator_fn=lambda sel: (
                _InvLocator(count=1, html=sample_inv_html) if "economic-calendar" in sel else _InvLocator()
            )
        )
        mp.setattr(calendar_investing, "get_playwright_browser_controller", lambda: ctrl_mid)
        assert len(inv_mid.fetch_events(fast_mode=False, force_refresh=True)) == 4

    # _parse_table_html rollover / lxml error / element passthrough
    import datetime as dt_mod

    orig_dt_cls = dt_mod.datetime

    class _DecInvDT(orig_dt_cls):
        @classmethod
        def now(cls, tz=None):
            return orig_dt_cls(2026, 12, 30, 12, 0, tzinfo=tz)

    class _JanInvDT(orig_dt_cls):
        @classmethod
        def now(cls, tz=None):
            return orig_dt_cls(2027, 1, 2, 12, 0, tzinfo=tz)

    with monkeypatch.context() as mp:
        mp.setattr(calendar_investing, "datetime", _DecInvDT)
        inv_tf._parse_table_html(sample_inv_html, {})
        mp.setattr(calendar_investing, "datetime", _JanInvDT)
        inv_tf._parse_table_html(sample_inv_html, {})
    assert inv_tf._parse_table_html("", {}) == []
    with monkeypatch.context() as mp_inv:
        mp_inv.setattr(
            calendar_investing.lxml_html,
            "fromstring",
            lambda *_a, **_kw: (_ for _ in ()).throw(ValueError("bad html")),
        )
        assert inv_tf._parse_table_html("<table><tr></tr></table>", {}) == []
    assert inv_tf._parse_table_html(calendar_investing.lxml_html.fromstring("<table></table>"), {}) == []

    # __main__ block
    import runpy

    with monkeypatch.context() as mp:
        mp.setattr(calendar_investing, "get_playwright_browser_controller", lambda: ctrl_fast)
        assert calendar_investing.__file__ is not None
        runpy.run_path(calendar_investing.__file__, run_name="__main__")
        calendar_investing.InvestingCalendarScraper.clear_cache()
