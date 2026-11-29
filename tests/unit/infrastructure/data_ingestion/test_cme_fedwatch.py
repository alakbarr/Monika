from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, Callable, Optional
from unittest.mock import AsyncMock, MagicMock, patch

from monika.infrastructure.data_ingestion.scrapers.macro.cme_fedwatch import FedWatchScraper


class _FakeLocator:
    def __init__(self, *, count: int = 0, text: str = "", on_click: Optional[Callable[[], None]] = None):
        self._count = count
        self._text = text
        self._on_click = on_click
        self.first = self

    async def count(self) -> int:
        return self._count

    async def inner_text(self) -> str:
        return self._text

    async def click(self, timeout: int = 5000) -> None:
        if self._on_click is not None:
            self._on_click()


def _make_playwright_fedwatch(*, frame: Any = None, frames: Optional[list[Any]] = None):
    fake_page = MagicMock()
    fake_page.goto = AsyncMock()
    fake_page.evaluate = AsyncMock(return_value=True)
    fake_page.locator = MagicMock(return_value=_FakeLocator())
    fake_page.frames = frames if frames is not None else ([frame] if frame is not None else [])

    fake_context = MagicMock()
    fake_context.add_init_script = AsyncMock()
    fake_context.route = AsyncMock()
    fake_context.new_page = AsyncMock(return_value=fake_page)
    fake_context.close = AsyncMock()
    fake_browser = MagicMock(new_context=AsyncMock(return_value=fake_context))

    class _Controller:
        @asynccontextmanager
        async def acquire_browser(self, priority: str = "normal"):
            yield fake_browser

    return _Controller(), fake_page


class TestFedWatchScraper:
    def test_fetch_probabilities_success(self, monkeypatch):
        monkeypatch.setattr(asyncio, "sleep", AsyncMock())
        html = """
        <html>
            <table></table>
            <table></table>
            <table></table>
            <table></table>
            <table>
                <tr>
                    <td>5.25-5.50 (Current)</td>
                    <td>10.0%</td>
                    <td></td>
                    <td></td>
                    <td></td>
                </tr>
                <tr>
                    <td>5.00-5.25</td>
                    <td>60.0%</td>
                    <td></td>
                    <td></td>
                    <td></td>
                </tr>
                <tr>
                    <td>5.25-5.50</td>
                    <td>40.0%</td>
                    <td></td>
                    <td></td>
                    <td></td>
                </tr>
            </table>
        </html>
        """
        mock_frame = MagicMock()
        mock_frame.url = "https://cmegroup-tools.quikstrike.net/User/QuikStrikeView.aspx"
        mock_frame.locator = MagicMock(
            side_effect=lambda sel: _FakeLocator(count=1, text="Sep 16, 2026") if "ctrl0" in sel else _FakeLocator()
        )
        mock_frame.evaluate = AsyncMock(return_value=False)
        mock_frame.content = AsyncMock(return_value=html)

        ctrl, _page = _make_playwright_fedwatch(frame=mock_frame)
        with patch(
            "monika.infrastructure.data_ingestion.scrapers.macro.cme_fedwatch.get_playwright_browser_controller",
            return_value=ctrl,
        ):
            scraper = FedWatchScraper()
            meetings = scraper.fetch_probabilities()

        assert len(meetings) == 1
        meeting = meetings[0]
        assert meeting.meeting_date == "Sep 16, 2026"
        assert meeting.current_rate_ref == 0.06
        assert "CUT 25 bps (60.0%)" in meeting.most_likely
        assert len(meeting.probabilities) == 3

    def test_fetch_probabilities_no_iframe(self, monkeypatch):
        monkeypatch.setattr(asyncio, "sleep", AsyncMock())
        ctrl, _page = _make_playwright_fedwatch(frames=[])
        ticks = iter([0.0, 5.0, 35.0])
        scraper = FedWatchScraper()
        with (
            patch(
                "monika.infrastructure.data_ingestion.scrapers.macro.cme_fedwatch.get_playwright_browser_controller",
                return_value=ctrl,
            ),
            patch(
                "monika.infrastructure.data_ingestion.scrapers.macro.cme_fedwatch.time",
                SimpleNamespace(monotonic=lambda: next(ticks, 40.0)),
            ),
        ):
            meetings = scraper.fetch_probabilities()
        assert meetings == []

    def test_fetch_probabilities_dynamic_table_detection(self, monkeypatch):
        """Verify dynamic table detection works when table is at index 0 with TARGET RATE header."""
        monkeypatch.setattr(asyncio, "sleep", AsyncMock())
        html = """
        <html>
            <table>
                <thead>
                    <tr><th>TARGET RATE</th><th>PROBABILITY</th><th>PRIOR DAY</th><th>1 WEEK</th><th>1 MONTH</th></tr>
                </thead>
                <tbody>
                    <tr><td>4.50-4.75 (Current)</td><td>20.0%</td><td></td><td></td><td></td></tr>
                    <tr><td>4.25-4.50</td><td>80.0%</td><td></td><td></td><td></td></tr>
                </tbody>
            </table>
        </html>
        """
        mock_frame = MagicMock()
        mock_frame.url = "https://cmegroup-tools.quikstrike.net/tool"
        mock_frame.locator = MagicMock(
            side_effect=lambda sel: _FakeLocator(count=1, text="Nov 05, 2026") if "ctrl0" in sel else _FakeLocator()
        )
        mock_frame.evaluate = AsyncMock(return_value=False)
        mock_frame.content = AsyncMock(return_value=html)

        ctrl, _page = _make_playwright_fedwatch(frame=mock_frame)
        with patch(
            "monika.infrastructure.data_ingestion.scrapers.macro.cme_fedwatch.get_playwright_browser_controller",
            return_value=ctrl,
        ):
            scraper = FedWatchScraper()
            meetings = scraper.fetch_probabilities()
        assert len(meetings) == 1
        assert meetings[0].meeting_date == "Nov 05, 2026"
        assert len(meetings[0].probabilities) == 2
        assert "CUT 25 bps (80.0%)" in meetings[0].most_likely

    def test_fetch_probabilities_dynamic_rate_fallback(self, monkeypatch):
        """Verify dynamic rate is fetched when table has no (Current) marker."""
        monkeypatch.setattr(asyncio, "sleep", AsyncMock())
        html = """
        <html>
            <table>
                <tr><th>TARGET RATE</th><th>PROBABILITY</th><th>X</th><th>Y</th><th>Z</th></tr>
                <tr><td>4.75-5.00</td><td>15.0%</td><td></td><td></td><td></td></tr>
                <tr><td>4.50-4.75</td><td>85.0%</td><td></td><td></td><td></td></tr>
            </table>
        </html>
        """
        mock_frame = MagicMock()
        mock_frame.url = "https://quikstrike.net/tool"
        mock_frame.locator = MagicMock(
            side_effect=lambda sel: _FakeLocator(count=1, text="Dec 16, 2026") if "ctrl0" in sel else _FakeLocator()
        )
        mock_frame.evaluate = AsyncMock(return_value=False)
        mock_frame.content = AsyncMock(return_value=html)

        class _FailingSessionCM:
            async def __aenter__(self):
                raise RuntimeError("no db in unit test")

            async def __aexit__(self, *_args):
                return False

        monkeypatch.setenv("FED_FUNDS_RATE", "4.75")
        ctrl, _page = _make_playwright_fedwatch(frame=mock_frame)
        with (
            patch(
                "monika.infrastructure.data_ingestion.scrapers.macro.cme_fedwatch.get_playwright_browser_controller",
                return_value=ctrl,
            ),
            patch("monika.infrastructure.database.db.get_session", return_value=_FailingSessionCM()),
            patch("monika.core.config.settings.get_settings", return_value={}),
        ):
            scraper = FedWatchScraper()
            meetings = scraper.fetch_probabilities()
        assert len(meetings) == 1
        assert meetings[0].meeting_date == "Dec 16, 2026"
        assert meetings[0].current_rate_ref == 0.05
        assert len(meetings[0].probabilities) == 2

    def test_fetch_probabilities_tab_retry_recovery(self, monkeypatch):
        """Verify scraper gracefully retries and recovers when a transient click failure occurs on tab."""
        monkeypatch.setattr(asyncio, "sleep", AsyncMock())
        clicks = {"count": 0}

        def _click() -> None:
            clicks["count"] += 1
            if clicks["count"] == 1:
                raise RuntimeError("Transient DOM refresh")

        html = """
        <html>
            <table>
                <thead>
                    <tr><th>TARGET RATE</th><th>PROBABILITY</th><th>PRIOR DAY</th><th>1 WEEK</th><th>1 MONTH</th></tr>
                </thead>
                <tbody>
                    <tr><td>4.50-4.75 (Current)</td><td>25.0%</td><td></td><td></td><td></td></tr>
                    <tr><td>4.25-4.50</td><td>75.0%</td><td></td><td></td><td></td></tr>
                </tbody>
            </table>
        </html>
        """
        mock_frame = MagicMock()
        mock_frame.url = "https://quikstrike.net/tool"
        mock_frame.locator = MagicMock(
            side_effect=lambda sel: (
                _FakeLocator(count=1, text="Jan 27, 2027", on_click=_click) if "ctrl0" in sel else _FakeLocator()
            )
        )
        mock_frame.evaluate = AsyncMock(return_value=False)
        mock_frame.content = AsyncMock(return_value=html)

        ctrl, _page = _make_playwright_fedwatch(frame=mock_frame)
        with patch(
            "monika.infrastructure.data_ingestion.scrapers.macro.cme_fedwatch.get_playwright_browser_controller",
            return_value=ctrl,
        ):
            scraper = FedWatchScraper()
            meetings = scraper.fetch_probabilities()
        assert len(meetings) == 1
        assert meetings[0].meeting_date == "Jan 27, 2027"
        assert clicks["count"] == 2

    def test_route_handler_blocks_stylesheets_and_telemetry(self, monkeypatch):
        monkeypatch.setattr(asyncio, "sleep", AsyncMock())
        ctrl, _page = _make_playwright_fedwatch(frame=None)
        captured_routes: list[Any] = []
        ctx = asyncio.run(ctrl.acquire_browser().__aenter__()).new_context.return_value

        async def _capture_route(_pat: str, handler: Any) -> None:
            captured_routes.append(handler)

        ctx.route = AsyncMock(side_effect=_capture_route)
        with patch(
            "monika.infrastructure.data_ingestion.scrapers.macro.cme_fedwatch.get_playwright_browser_controller",
            return_value=ctrl,
        ):
            scraper = FedWatchScraper()
            monkeypatch.setattr(scraper, "_locate_quikstrike_frame", AsyncMock(return_value=None))
            scraper.fetch_probabilities()
        assert len(captured_routes) == 1
        r_css = MagicMock(
            request=MagicMock(url="https://www.cmegroup.com/app.css", resource_type="stylesheet"),
            abort=AsyncMock(),
        )
        r_tel = MagicMock(
            request=MagicMock(url="https://cdn.optimizely.com/js/1.js", resource_type="script"),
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

    def test_lazy_fallback_policy_rate_and_lkg_cache(self, monkeypatch):
        import monika.core.config.settings as settings_mod

        monkeypatch.setattr(asyncio, "sleep", AsyncMock())

        html_with_current = """
        <html><table>
          <tr><th>TARGET RATE</th><th>PROBABILITY</th><th>1D</th><th>1W</th><th>1M</th></tr>
          <tr><td>4.50-4.75 (Current)</td><td>100.0%</td><td></td><td></td><td></td></tr>
        </table></html>
        """
        mock_frame = MagicMock()
        mock_frame.url = "https://quikstrike.net/tool"
        mock_frame.locator = MagicMock(
            side_effect=lambda sel: _FakeLocator(count=1, text="Dec 16, 2026") if "ctrl0" in sel else _FakeLocator()
        )
        mock_frame.evaluate = AsyncMock(return_value=False)
        mock_frame.content = AsyncMock(return_value=html_with_current)
        ctrl, _page = _make_playwright_fedwatch(frame=mock_frame)

        db_spy = MagicMock()
        cfg_spy = MagicMock(return_value={})
        monkeypatch.setattr(settings_mod, "_LKG_SETTINGS_CACHE", {})
        with (
            patch(
                "monika.infrastructure.data_ingestion.scrapers.macro.cme_fedwatch.get_playwright_browser_controller",
                return_value=ctrl,
            ),
            patch("monika.infrastructure.database.db.get_session", db_spy),
            patch("monika.core.config.settings.get_settings", cfg_spy),
        ):
            meetings = FedWatchScraper().fetch_probabilities()
        assert len(meetings) == 1
        assert db_spy.call_count == 0
        assert cfg_spy.call_count == 0

        # When (Current) is absent across 2 meetings, fallback policy rate is queried ONCE with read_only=True
        html_no_current = """
        <html><table>
          <tr><th>TARGET RATE</th><th>PROBABILITY</th><th>1D</th><th>1W</th><th>1M</th></tr>
          <tr><td>4.50-4.75</td><td>100.0%</td><td></td><td></td><td></td></tr>
        </table></html>
        """
        mock_frame.locator = MagicMock(
            side_effect=lambda sel: (
                _FakeLocator(count=1, text="Dec 16, 2026")
                if "ctrl0" in sel
                else (_FakeLocator(count=1, text="Jan 27, 2027") if "ctrl1" in sel else _FakeLocator())
            )
        )
        mock_frame.content = AsyncMock(return_value=html_no_current)
        ctrl2, _page2 = _make_playwright_fedwatch(frame=mock_frame)

        class _NoDbCM:
            async def __aenter__(self):
                raise RuntimeError("no db")

            async def __aexit__(self, *_a):
                return False

        db_spy_ro = MagicMock(return_value=_NoDbCM())
        monkeypatch.setattr(settings_mod, "_LKG_SETTINGS_CACHE", {"macro": {"fed_funds_rate": 4.75}})
        cfg_spy2 = MagicMock(side_effect=AssertionError("should use _LKG_SETTINGS_CACHE"))
        with (
            patch(
                "monika.infrastructure.data_ingestion.scrapers.macro.cme_fedwatch.get_playwright_browser_controller",
                return_value=ctrl2,
            ),
            patch("monika.infrastructure.database.db.get_session", db_spy_ro),
            patch("monika.core.config.settings.get_settings", cfg_spy2),
        ):
            scraper2 = FedWatchScraper()
            scraper2.max_meetings = 2
            meetings2 = scraper2.fetch_probabilities()
        assert len(meetings2) == 2
        db_spy_ro.assert_called_once_with(read_only=True)
        assert cfg_spy2.call_count == 0
        assert meetings2[0].current_rate_ref == 0.05
        assert meetings2[1].current_rate_ref == 0.05
