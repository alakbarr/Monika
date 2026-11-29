from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import Any, Callable, Optional
from unittest.mock import AsyncMock, MagicMock, patch

from monika.infrastructure.data_ingestion.scrapers.calendar.calendar_investing import InvestingCalendarScraper
from monika.infrastructure.data_ingestion.scrapers.models import CalendarEvent
from monika.infrastructure.database.adapters import parse_timestamp


class _FakeLocator:
    def __init__(self, *, count: int = 0, html: str = "", on_click: Optional[Callable[[], None]] = None):
        self._count = count
        self._html = html
        self._on_click = on_click
        self.first = self

    async def count(self) -> int:
        return self._count

    async def inner_html(self, timeout: int = 3000) -> str:
        return self._html

    async def click(self, timeout: int = 3000) -> None:
        if self._on_click is not None:
            self._on_click()


def _make_playwright_setup(
    *,
    locator_fn: Optional[Callable[[str], _FakeLocator]] = None,
    wait_side_effect: Optional[Exception] = None,
    content_html: str = "",
    tz_value: Optional[str] = "UTC",
):
    visited_urls: list[str] = []
    fake_page = MagicMock()
    fake_page.set_viewport_size = AsyncMock()

    async def _goto(url: str, **_kw: Any) -> None:
        visited_urls.append(url)

    fake_page.goto = AsyncMock(side_effect=_goto)
    if wait_side_effect is not None:
        fake_page.wait_for_selector = AsyncMock(side_effect=wait_side_effect)
    else:
        fake_page.wait_for_selector = AsyncMock()
    fake_page.locator = MagicMock(side_effect=locator_fn or (lambda sel: _FakeLocator()))
    fake_page.evaluate = AsyncMock(return_value=tz_value)
    fake_page.content = AsyncMock(return_value=content_html)

    fake_context = MagicMock()
    fake_context.add_init_script = AsyncMock()
    fake_context.route = AsyncMock()
    fake_context.new_page = AsyncMock(return_value=fake_page)
    fake_context.close = AsyncMock()
    fake_browser = MagicMock(new_context=AsyncMock(return_value=fake_context))

    acquire_calls = {"count": 0, "priorities": []}

    class _Controller:
        @asynccontextmanager
        async def acquire_browser(self, priority: str = "normal"):
            acquire_calls["count"] += 1
            acquire_calls["priorities"].append(priority)
            yield fake_browser

    return _Controller(), fake_page, visited_urls, acquire_calls


class TestInvestingCalendarScraper:
    def setup_method(self):
        InvestingCalendarScraper.clear_cache()

    def teardown_method(self):
        InvestingCalendarScraper.clear_cache()

    @patch(
        "monika.infrastructure.data_ingestion.scrapers.calendar.calendar_forexfactory.afetch_forexfactory_feed_direct",
        new=AsyncMock(return_value=[]),
    )
    def test_fetch_events_fail_navigate(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            "monika.infrastructure.data_ingestion.scrapers.calendar.calendar_forexfactory.DATA_DIR", tmp_path
        )
        ctrl, _page, visited_urls, _calls = _make_playwright_setup(wait_side_effect=TimeoutError("wait timeout"))
        with patch(
            "monika.infrastructure.data_ingestion.scrapers.calendar.calendar_investing.get_playwright_browser_controller",
            return_value=ctrl,
        ):
            scraper = InvestingCalendarScraper()
            events = scraper.fetch_events()
        assert events == []
        assert visited_urls == [scraper.target_url]

    @patch(
        "monika.infrastructure.data_ingestion.scrapers.calendar.calendar_forexfactory.afetch_forexfactory_feed_direct",
        new=AsyncMock(return_value=[]),
    )
    def test_fetch_events_no_table(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            "monika.infrastructure.data_ingestion.scrapers.calendar.calendar_forexfactory.DATA_DIR", tmp_path
        )
        ctrl, _page, _visited, _calls = _make_playwright_setup()
        with patch(
            "monika.infrastructure.data_ingestion.scrapers.calendar.calendar_investing.get_playwright_browser_controller",
            return_value=ctrl,
        ):
            scraper = InvestingCalendarScraper()
            events = scraper.fetch_events()
        assert events == []

    def test_fetch_events_success(self, tmp_path, monkeypatch):
        monkeypatch.setattr(InvestingCalendarScraper, "CACHE_FILE", tmp_path / "cache.json")
        table_html = """
            <table>
                <tr>
                    <td>Check</td>
                    <td>10:00</td>
                    <td>US</td>
                    <td>NFP Act:100</td>
                    <td>opacity-20</td>
                    <td>100K</td>
                    <td>90K</td>
                    <td>80K</td>
                </tr>
                <tr>
                    <td>Check</td>
                    <td>14:00</td>
                    <td>EU</td>
                    <td>ECB Rate</td>
                    <td></td>
                    <td>-</td>
                    <td>-</td>
                    <td>-</td>
                </tr>
            </table>
        """

        def _loc(sel: str) -> _FakeLocator:
            if "sign-up" in sel:
                return _FakeLocator(count=0)
            if "datatable" in sel or "table" in sel:
                return _FakeLocator(count=1, html=table_html)
            return _FakeLocator()

        ctrl, _page, _visited, _calls = _make_playwright_setup(locator_fn=_loc)
        with patch(
            "monika.infrastructure.data_ingestion.scrapers.calendar.calendar_investing.get_playwright_browser_controller",
            return_value=ctrl,
        ):
            scraper = InvestingCalendarScraper()
            events = scraper.fetch_events()
        assert len(events) == 2

        dt0 = parse_timestamp(events[0].time)
        assert dt0 is not None
        assert dt0.tzname() == "UTC"
        assert events[0].currency == "USD"
        assert events[0].event_name == "NFP"
        assert events[0].impact == "Medium"
        assert events[0].actual == "100K"

        dt1 = parse_timestamp(events[1].time)
        assert dt1 is not None
        assert dt1.tzname() == "UTC"
        assert events[1].currency == "EUR"
        assert events[1].event_name == "ECB Rate"
        assert events[1].impact == "High"
        assert events[1].actual is None
        assert events[1].forecast is None

    def test_apply_time_filter_button_success(self, tmp_path, monkeypatch):
        monkeypatch.setattr(InvestingCalendarScraper, "CACHE_FILE", tmp_path / "cache.json")
        monkeypatch.setattr(asyncio, "sleep", AsyncMock())
        clicks: list[str] = []
        table_html = "<table><tr><td>Check</td><td>10:00</td><td>US</td><td>CPI</td><td></td><td>3%</td><td>3%</td><td>3%</td></tr></table>"

        def _loc(sel: str) -> _FakeLocator:
            if "This Week" in sel:
                return _FakeLocator(count=1, on_click=lambda: clicks.append(sel))
            if "datatable" in sel:
                return _FakeLocator(count=1, html=table_html)
            return _FakeLocator()

        ctrl, _page, _visited, _calls = _make_playwright_setup(locator_fn=_loc)
        with patch(
            "monika.infrastructure.data_ingestion.scrapers.calendar.calendar_investing.get_playwright_browser_controller",
            return_value=ctrl,
        ):
            scraper = InvestingCalendarScraper()
            events = scraper.fetch_events(fast_mode=False, time_filter="This Week")
        assert len(events) == 1
        assert events[0].event_name == "CPI"
        assert len(clicks) == 1

    def test_find_calendar_table_priority_and_content_fallback(self, tmp_path, monkeypatch):
        monkeypatch.setattr(InvestingCalendarScraper, "CACHE_FILE", tmp_path / "cache.json")
        checked: list[str] = []
        table_html = "<table><tr><td>Check</td><td>10:00</td><td>US</td><td>PPI</td><td></td><td>1%</td><td>1%</td><td>1%</td></tr></table>"

        def _loc(sel: str) -> _FakeLocator:
            checked.append(sel)
            if "datatable" in sel:
                return _FakeLocator(count=1, html=table_html)
            return _FakeLocator()

        ctrl, _page, _visited, _calls = _make_playwright_setup(locator_fn=_loc)
        with patch(
            "monika.infrastructure.data_ingestion.scrapers.calendar.calendar_investing.get_playwright_browser_controller",
            return_value=ctrl,
        ):
            scraper = InvestingCalendarScraper()
            events = scraper.fetch_events(fast_mode=True)
        assert len(events) == 1
        assert events[0].event_name == "PPI"
        assert any("datatable" in s for s in checked)

    def test_shared_memory_and_disk_cache(self, tmp_path, monkeypatch):
        test_cache_file = tmp_path / "test_calendar_cache.json"
        monkeypatch.setattr(InvestingCalendarScraper, "CACHE_FILE", test_cache_file)
        InvestingCalendarScraper.clear_cache()

        sample_event = CalendarEvent(
            time="2026-10-31T10:00:00Z",
            currency="USD",
            impact="High",
            event_name="Federal Reserve Decision",
            actual="5.25%",
            forecast="5.25%",
            previous="5.50%",
        )

        assert InvestingCalendarScraper.get_cached_events(fast_mode=False, time_filter="This Week") is None

        InvestingCalendarScraper.save_cached_events(False, "This Week", [sample_event])
        assert test_cache_file.exists()

        cached = InvestingCalendarScraper.get_cached_events(fast_mode=False, time_filter="This Week")
        assert cached is not None
        assert len(cached) == 1
        assert cached[0].event_name == "Federal Reserve Decision"

        with InvestingCalendarScraper._CACHE_LOCK:
            InvestingCalendarScraper._SHARED_CACHE.clear()
        disk_cached = InvestingCalendarScraper.get_cached_events(fast_mode=False, time_filter="This Week")
        assert disk_cached is not None
        assert len(disk_cached) == 1
        assert disk_cached[0].currency == "USD"

    def test_lazy_browser_initialization_and_priority(self, tmp_path, monkeypatch):
        test_cache_file = tmp_path / "test_calendar_cache_lazy.json"
        monkeypatch.setattr(InvestingCalendarScraper, "CACHE_FILE", test_cache_file)
        InvestingCalendarScraper.clear_cache()

        sample_event = CalendarEvent(
            time="2026-10-31T12:00:00Z",
            currency="EUR",
            impact="High",
            event_name="CPI Data",
        )
        InvestingCalendarScraper.save_cached_events(False, "This Week", [sample_event])

        ctrl, _page, _visited, acquire_calls = _make_playwright_setup()
        with patch(
            "monika.infrastructure.data_ingestion.scrapers.calendar.calendar_investing.get_playwright_browser_controller",
            return_value=ctrl,
        ):
            scraper = InvestingCalendarScraper(headless=True, lazy_browser=True)
            assert scraper.lazy_browser is True
            events = scraper.fetch_events(fast_mode=False, time_filter="This Week")
        assert len(events) == 1
        assert events[0].event_name == "CPI Data"
        assert acquire_calls["count"] == 0
        scraper.close()

    def test_cleanup_profile_cache_bloat(self, tmp_path, monkeypatch):
        from monika.infrastructure.browser import stealth_helpers

        profiles_root = tmp_path / "browser_profile"
        mock_base = profiles_root / "test_bloated_profile"
        mock_cache = mock_base / "Default" / "Cache"
        mock_cache.mkdir(parents=True, exist_ok=True)
        large_file = mock_cache / "data_0"
        expected_bytes = 105 * 1024 * 1024
        large_file.write_bytes(b"0" * expected_bytes)

        monkeypatch.setattr(stealth_helpers, "get_profiles_dir", lambda: profiles_root)

        cleaned = InvestingCalendarScraper.cleanup_profile_cache_bloat("test_bloated_profile")
        assert cleaned == expected_bytes
        assert not mock_cache.exists()

    def test_route_handler_blocks_stylesheets_and_telemetry(self):
        captured_routes: list[Any] = []
        ctrl, _page, _visited, _acquire_calls = _make_playwright_setup()
        ctx = asyncio.run(ctrl.acquire_browser().__aenter__()).new_context.return_value

        async def _capture_route(_pat: str, handler: Any) -> None:
            captured_routes.append(handler)

        ctx.route = AsyncMock(side_effect=_capture_route)
        with patch(
            "monika.infrastructure.data_ingestion.scrapers.calendar.calendar_investing.get_playwright_browser_controller",
            return_value=ctrl,
        ):
            scraper = InvestingCalendarScraper(headless=True, lazy_browser=True)
            scraper.fetch_events(force_refresh=True)
        assert len(captured_routes) == 1
        r_css = MagicMock(
            request=MagicMock(url="https://www.investing.com/style.css", resource_type="stylesheet"),
            abort=AsyncMock(),
        )
        r_tel = MagicMock(
            request=MagicMock(url="https://www.googletagmanager.com/gtm.js", resource_type="script"),
            abort=AsyncMock(),
        )
        with patch(
            "monika.infrastructure.browser.playwright_controller.async_validate_request_url",
            AsyncMock(side_effect=lambda u: u),
        ):
            asyncio.run(captured_routes[0](r_css))
            asyncio.run(captured_routes[0](r_tel))
        r_css.abort.assert_awaited_once_with("blockedbyclient")
        r_tel.abort.assert_awaited_once_with("blockedbyclient")
