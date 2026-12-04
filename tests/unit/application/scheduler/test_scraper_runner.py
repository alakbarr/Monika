import asyncio
import logging
import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.bootstrap import ensure_infra_ports_registered
from monika.application.scheduler import scraper_runner as sr_mod
from monika.application.scheduler.scraper_runner import ScraperRunner
from monika.core.container import get_container
from monika.domain.ports.notification_port import NotificationDeliveryResult
from tests.conftest import create_mock_async_session


class _StubScraper:
    """Minimal scraper stub tracking close() calls and optional browser PID."""

    def __init__(self, *, browser_pid=None, fetch_result=None, error=None, wait_event=None):
        self.browser_pid = browser_pid
        self._fetch_result = fetch_result if fetch_result is not None else []
        self._error = error
        self._wait_event = wait_event
        self.closed = False
        self.had_rendered_articles = False
        self.last_fetch_status = "ok"

    def fetch_events(self, **kwargs):
        if self._wait_event is not None:
            self._wait_event.wait(timeout=1.0)
        if self._error is not None:
            raise self._error
        return self._fetch_result

    def fetch_news(self, *args, **kwargs):
        if self._wait_event is not None:
            self._wait_event.wait(timeout=1.0)
        if self._error is not None:
            raise self._error
        return self._fetch_result

    async def afetch_news(self, *args, **kwargs):
        if self._wait_event is not None:
            await asyncio.to_thread(self._wait_event.wait, 1.0)
        if self._error is not None:
            raise self._error
        return self._fetch_result

    def fetch_probabilities(self):
        if self._error is not None:
            raise self._error
        return self._fetch_result

    def fetch_latest_tweets(self, **kwargs):
        if self._error is not None:
            raise self._error
        return self._fetch_result

    def close(self):
        self.closed = True


class _StubIngestionPort:
    """Stub implementing SchedulerIngestionPort for isolated ScraperRunner tests."""

    def __init__(
        self,
        *,
        rss_factories=None,
        calendar_scrapers=None,
        ff_direct=None,
        news_scrapers=None,
    ):
        self.rss_factories = rss_factories if rss_factories is not None else []
        self.calendar_scrapers = calendar_scrapers if calendar_scrapers is not None else {}
        self.ff_direct = ff_direct if ff_direct is not None else []
        self.news_scrapers = news_scrapers if news_scrapers is not None else {}
        self.created_calendar: list[str] = []
        self.created_news: list[str] = []
        self.killed_pids: list[int] = []

    def create_macro_fetcher(self, source_name, tx, *, settings=None):
        return object()

    def create_calendar_scraper(self, source, *, headless=True, lazy_browser=False, profile_name=None):
        self.created_calendar.append(source)
        entry = self.calendar_scrapers.get(source)
        return entry() if callable(entry) else (entry or _StubScraper())

    def fetch_forexfactory_direct(self, *, max_cache_age=None, ignore_cache=False):
        if callable(self.ff_direct):
            return self.ff_direct()
        return list(self.ff_direct)

    async def afetch_forexfactory_direct(self, *, max_cache_age=None, ignore_cache=False):
        return self.fetch_forexfactory_direct(max_cache_age=max_cache_age, ignore_cache=ignore_cache)

    def create_news_scraper(self, source, *, headless=True, list_url=None, channels=None):
        self.created_news.append(source)
        entry = self.news_scrapers.get(source)
        return entry() if callable(entry) else (entry or _StubScraper())

    def list_rss_scraper_factories(self, enabled_sources):
        return list(self.rss_factories)

    def kill_scraper_process_tree(self, pid: int) -> None:
        self.killed_pids.append(pid)


class _StubNotificationPort:
    """Stub implementing NotificationPort capturing warning alerts."""

    def __init__(self) -> None:
        self.warnings: list[str] = []

    @property
    def notifier(self):
        return self

    async def send_info(self, message: str) -> NotificationDeliveryResult:
        return NotificationDeliveryResult(delivered=True)

    async def send_markdown(self, message: str) -> NotificationDeliveryResult:
        return NotificationDeliveryResult(delivered=True)

    async def send_warning(self, message: str) -> NotificationDeliveryResult:
        self.warnings.append(message)
        return NotificationDeliveryResult(delivered=True)

    async def send_critical(self, message: str) -> NotificationDeliveryResult:
        return NotificationDeliveryResult(delivered=True)

    async def send_proposal(self, message: str, *, analysis_id=None) -> NotificationDeliveryResult:
        return NotificationDeliveryResult(delivered=True)

    async def send_cycle_summary(self, summary) -> NotificationDeliveryResult:
        return NotificationDeliveryResult(delivered=True)

    async def flush_outbox(self) -> int:
        return 0

    def create_notifier(self):
        return self

    def get_notifier_factory(self):
        return type(self)


def _make_session_ctx():
    mock_session = create_mock_async_session()
    mock_session.add = MagicMock()
    mock_ctx = AsyncMock()
    mock_ctx.__aenter__.return_value = mock_session
    return mock_ctx


class TestScraperRunner:
    @pytest.fixture
    def settings(self):
        return {
            "trading": {"schedule": {"scraper_stagger_seconds": 0}},
            "scraping": {
                "consecutive_failure_alert": 3,
                "sources": {
                    "rss_bloomberg": {"enabled": True},
                    "investing_calendar": {"enabled": True},
                    "tradingview": {"enabled": True},
                    "kitco": {"enabled": True},
                    "cme_fedwatch": {"enabled": True},
                    "twitter": {"enabled": True},
                },
            },
        }

    @pytest.mark.asyncio
    async def test_run_all_enabled(self, settings):
        stub_ingestion = _StubIngestionPort(
            rss_factories=[("bloomberg", lambda: _StubScraper(fetch_result=[{"title": "rss"}]))],
            calendar_scrapers={"investing": lambda: _StubScraper(fetch_result=[object()])},
            news_scrapers={
                "tradingview": lambda: _StubScraper(fetch_result=[{"title": "tv"}]),
                "kitco": lambda: _StubScraper(fetch_result=[{"title": "kitco"}]),
                "fedwatch": lambda: _StubScraper(fetch_result=[{"meeting": "2026-12"}]),
                "twitter": lambda: _StubScraper(fetch_result=[{"text": "tweet"}]),
            },
        )
        get_container().register("scheduler_ingestion_port", stub_ingestion)

        runner = ScraperRunner(settings)
        wed_dt = datetime(2026, 8, 19, 12, 0, tzinfo=timezone.utc)
        with (
            patch(
                "monika.application.scheduler.scraper_runner.datetime", MagicMock(now=MagicMock(return_value=wed_dt))
            ),
            patch("monika.application.scheduler.scraper_runner.get_session", return_value=_make_session_ctx()),
            patch("monika.application.scheduler.scraper_runner.batch_save_news", AsyncMock(return_value=5)),
            patch("monika.application.scheduler.scraper_runner.batch_save_calendar", AsyncMock(return_value=4)),
            patch("monika.application.scheduler.scraper_runner.batch_save_fedwatch", AsyncMock(return_value=3)),
            patch("monika.application.scheduler.scraper_runner.batch_save_tweets", AsyncMock(return_value=2)),
            patch("asyncio.sleep", new_callable=AsyncMock),
        ):
            res = await runner.run_all()

        assert res["rss"]["saved"] == 5
        assert res["calendar"]["saved"] == 4
        assert res["tradingview"]["saved"] == 5
        assert res["kitco"]["saved"] == 5
        assert res["fedwatch"]["saved"] == 3
        assert res["twitter"]["saved"] == 2
        assert set(stub_ingestion.created_news) == {"tradingview", "kitco", "fedwatch", "twitter"}

    @pytest.mark.asyncio
    async def test_run_all_disabled(self, settings):
        settings["scraping"]["sources"]["investing_calendar"]["enabled"] = False
        settings["scraping"]["sources"]["tradingview"]["enabled"] = False
        settings["scraping"]["sources"]["kitco"]["enabled"] = False
        settings["scraping"]["sources"]["cme_fedwatch"]["enabled"] = False
        settings["scraping"]["sources"]["twitter"]["enabled"] = False

        stub_ingestion = _StubIngestionPort(
            rss_factories=[("bloomberg", lambda: _StubScraper(fetch_result=[{"title": "rss"}]))],
        )
        get_container().register("scheduler_ingestion_port", stub_ingestion)

        runner = ScraperRunner(settings)
        with (
            patch("monika.application.scheduler.scraper_runner.get_session", return_value=_make_session_ctx()),
            patch("monika.application.scheduler.scraper_runner.batch_save_news", AsyncMock(return_value=5)),
            patch("asyncio.sleep", new_callable=AsyncMock),
        ):
            res = await runner.run_all()

        assert res["rss"]["saved"] == 5
        assert "calendar" not in res
        assert "tradingview" not in res
        assert stub_ingestion.created_calendar == []
        assert stub_ingestion.created_news == []

    @pytest.mark.asyncio
    @patch("monika.application.scheduler.scraper_runner.get_session")
    @patch("monika.application.scheduler.scraper_runner.batch_save_news")
    async def test_run_rss_scrapers(self, mock_save_news, mock_get_session, settings):
        # Only bloomberg=True — all others disabled explicitly
        settings["scraping"]["sources"] = {
            "rss_fed": {"enabled": False},
            "rss_ecb": {"enabled": False},
            "rss_boe": {"enabled": False},
            "rss_bloomberg": {"enabled": True},
            "rss_wsj": {"enabled": False},
            "rss_marketwatch": {"enabled": False},
            "rss_dow_jones": {"enabled": False},
            "rss_forexlive": {"enabled": False},
            "rss_fxstreet": {"enabled": False},
            "rss_investing": {"enabled": False},
            "rss_coindesk": {"enabled": False},
            "rss_boj": {"enabled": False},
            "rss_rba": {"enabled": False},
            "rss_reuters": {"enabled": False},
            "rss_cnbc": {"enabled": False},
            "rss_ft": {"enabled": False},
            "rss_financialjuice": {"enabled": False},
            "rss_oil_energy": {"enabled": False},
            "rss_bis": {"enabled": False},
            "rss_zerohedge": {"enabled": False},
            "rss_aljazeera": {"enabled": False},
            "rss_actionforex": {"enabled": False},
            "rss_theblock": {"enabled": False},
            "telegram_osint": {"enabled": False},
            "investing_calendar": {"enabled": False},
            "tradingview": {"enabled": False},
            "kitco": {"enabled": False},
            "cme_fedwatch": {"enabled": False},
            "twitter": {"enabled": False},
        }

        mock_get_session.return_value = _make_session_ctx()
        mock_save_news.return_value = 5

        runner = ScraperRunner(settings)
        with (
            patch(
                "monika.infrastructure.data_ingestion.scrapers.news.rss_bloomberg.BloombergRssScraper.afetch_news",
                new_callable=AsyncMock,
                return_value=[{"title": "test"}],
            ),
            patch("asyncio.sleep", new_callable=AsyncMock),
        ):
            res = await runner.run_all()

        # Only bloomberg enabled -> 1 scraper x 5 saved
        assert res["rss"]["saved"] == 5

    @pytest.mark.asyncio
    @patch("monika.application.scheduler.scraper_runner.get_session")
    @patch("monika.application.scheduler.scraper_runner.batch_save_calendar")
    async def test_run_calendar(self, mock_save_cal, mock_get_session, settings):
        mock_get_session.return_value = _make_session_ctx()
        mock_save_cal.return_value = 10
        get_container().register(
            "scheduler_ingestion_port",
            _StubIngestionPort(calendar_scrapers={"investing": lambda: _StubScraper(fetch_result=[object()])}),
        )

        runner = ScraperRunner(settings)
        res = await runner.refresh_calendar()
        assert res["saved"] == 10

    @pytest.mark.asyncio
    async def test_run_fedwatch_error(self, settings):
        settings["scraping"]["sources"] = {
            "investing_calendar": {"enabled": False},
            "tradingview": {"enabled": False},
            "kitco": {"enabled": False},
            "cme_fedwatch": {"enabled": True},
            "twitter": {"enabled": False},
        }
        get_container().register(
            "scheduler_ingestion_port",
            _StubIngestionPort(
                rss_factories=[],
                news_scrapers={"fedwatch": lambda: _StubScraper(error=RuntimeError("Failed to scrape"))},
            ),
        )

        runner = ScraperRunner(settings)
        wed_dt = datetime(2026, 8, 19, 12, 0, tzinfo=timezone.utc)
        with (
            patch(
                "monika.application.scheduler.scraper_runner.datetime", MagicMock(now=MagicMock(return_value=wed_dt))
            ),
            patch("asyncio.sleep", new_callable=AsyncMock),
        ):
            res = await runner.run_all()

        assert "error" in res["fedwatch"]
        assert "Failed to scrape" in res["fedwatch"]["error"]

    @pytest.mark.asyncio
    async def test_run_all_weekend_hibernates_tradfi_keeps_rss(self, settings):
        stub_ingestion = _StubIngestionPort(
            rss_factories=[("bloomberg", lambda: _StubScraper(fetch_result=[{"title": "rss"}]))],
            calendar_scrapers={"investing": lambda: _StubScraper(error=RuntimeError("should not run"))},
            news_scrapers={
                "tradingview": lambda: _StubScraper(error=RuntimeError("should not run")),
                "kitco": lambda: _StubScraper(error=RuntimeError("should not run")),
                "fedwatch": lambda: _StubScraper(error=RuntimeError("should not run")),
                "twitter": lambda: _StubScraper(fetch_result=[{"text": "tweet"}]),
            },
        )
        get_container().register("scheduler_ingestion_port", stub_ingestion)

        sat_dt = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
        runner = ScraperRunner(settings)
        with (
            patch(
                "monika.application.scheduler.scraper_runner.datetime", MagicMock(now=MagicMock(return_value=sat_dt))
            ),
            patch("monika.application.scheduler.scraper_runner.get_session", return_value=_make_session_ctx()),
            patch("monika.application.scheduler.scraper_runner.batch_save_news", AsyncMock(return_value=1)),
            patch("monika.application.scheduler.scraper_runner.batch_save_tweets", AsyncMock(return_value=1)),
            patch("asyncio.sleep", new_callable=AsyncMock),
        ):
            res = await runner.run_all()

        assert res["rss"]["saved"] == 1
        assert res["calendar"] == {"status": "skipped_market_closed"}
        assert res["tradingview"] == {"status": "skipped_market_closed"}
        assert res["kitco"] == {"status": "skipped_market_closed"}
        assert res["fedwatch"] == {"status": "skipped_market_closed"}
        assert res["twitter"]["saved"] == 1
        assert stub_ingestion.created_news == ["twitter"]

    @pytest.mark.asyncio
    async def test_consecutive_failure_alert(self, settings):
        """Alert fires after threshold consecutive failures."""
        settings["scraping"]["sources"] = {
            "investing_calendar": {"enabled": False},
            "tradingview": {"enabled": True},
            "kitco": {"enabled": False},
            "cme_fedwatch": {"enabled": False},
            "twitter": {"enabled": False},
        }
        stub_notif = _StubNotificationPort()
        ensure_infra_ports_registered()
        get_container().register("notification_port", stub_notif)
        get_container().register(
            "scheduler_ingestion_port",
            _StubIngestionPort(
                rss_factories=[],
                news_scrapers={"tradingview": lambda: _StubScraper(error=RuntimeError("scraper down"))},
            ),
        )

        runner = ScraperRunner(settings)
        wed_dt = datetime(2026, 8, 19, 12, 0, tzinfo=timezone.utc)
        with (
            patch(
                "monika.application.scheduler.scraper_runner.datetime", MagicMock(now=MagicMock(return_value=wed_dt))
            ),
            patch("asyncio.sleep", new_callable=AsyncMock),
        ):
            for _ in range(3):
                res = await runner.run_all()
                assert "error" in res["tradingview"]

        # After 3 consecutive failures, alert should have fired
        assert runner._consecutive_failures.get("tradingview") == 3
        assert len(stub_notif.warnings) == 1
        assert "tradingview" in stub_notif.warnings[0]

    def test_stop_closes_active_scrapers(self, settings):
        """ScraperRunner.stop() must forcibly close all registered active scrapers."""
        runner = ScraperRunner(settings)
        scraper_1 = _StubScraper()
        scraper_2 = _StubScraper()

        runner._register_scraper(scraper_1)
        runner._register_scraper(scraper_2)
        assert len(runner._active_scrapers) == 2

        runner.stop()
        assert not runner._running
        assert len(runner._active_scrapers) == 0
        assert scraper_1.closed is True
        assert scraper_2.closed is True

    @pytest.mark.asyncio
    @patch("monika.application.scheduler.scraper_runner.get_session")
    @patch("monika.application.scheduler.scraper_runner.batch_save_calendar")
    async def test_fetch_calendar_investing_success(self, mock_save_cal, mock_get_session, settings):
        mock_get_session.return_value = _make_session_ctx()
        mock_save_cal.return_value = 15
        seen_lazy: list[bool] = []

        class _LazyCapturingStub(_StubIngestionPort):
            def create_calendar_scraper(self, source, *, headless=True, lazy_browser=False, profile_name=None):
                if source == "investing":
                    seen_lazy.append(lazy_browser)
                return super().create_calendar_scraper(
                    source, headless=headless, lazy_browser=lazy_browser, profile_name=profile_name
                )

        get_container().register(
            "scheduler_ingestion_port",
            _LazyCapturingStub(calendar_scrapers={"investing": lambda: _StubScraper(fetch_result=[object()])}),
        )

        runner = ScraperRunner(settings)
        res = await runner.refresh_calendar()
        assert res["saved"] == 15
        assert res["source"] == "investing"
        assert seen_lazy == [True]

    @pytest.mark.asyncio
    @patch("monika.application.scheduler.scraper_runner.get_session")
    @patch("monika.application.scheduler.scraper_runner.batch_save_calendar")
    async def test_fetch_calendar_fallback_to_forexfactory(self, mock_save_cal, mock_get_session, settings):
        mock_get_session.return_value = _make_session_ctx()
        mock_save_cal.return_value = 8
        stub_ingestion = _StubIngestionPort(
            calendar_scrapers={"investing": lambda: _StubScraper(error=RuntimeError("Investing should stay dormant"))},
            ff_direct=[object()],
        )
        get_container().register("scheduler_ingestion_port", stub_ingestion)

        runner = ScraperRunner(settings)
        with patch(
            "monika.application.scheduler.scraper_runner.datetime",
            MagicMock(now=MagicMock(return_value=MagicMock(weekday=MagicMock(return_value=1), hour=10))),
        ):
            res = await runner.refresh_calendar()
        assert res["saved"] == 8
        assert res["source"] == "forexfactory"
        assert "investing" not in stub_ingestion.created_calendar

    @pytest.mark.asyncio
    @patch("monika.application.scheduler.scraper_runner.get_session")
    @patch("monika.application.scheduler.scraper_runner.batch_save_calendar")
    async def test_fetch_calendar_forward_window_supplements_next_week(self, mock_save_cal, mock_get_session, settings):
        mock_get_session.return_value = _make_session_ctx()
        mock_save_cal.side_effect = lambda _s, evs: len(evs)
        ev1 = SimpleNamespace(time="2026-11-27 10:00", currency="USD", event_name="NFP")
        ev2 = SimpleNamespace(time="2026-11-30 14:00", currency="USD", event_name="ISM")

        class _FinnhubFwdStub:
            async def afetch_today_events(self):
                return [ev1, ev2]

        stub_fh = _StubIngestionPort(
            ff_direct=[ev1],
            calendar_scrapers={
                "finnhub": lambda: _FinnhubFwdStub(),
                "investing": lambda: _StubScraper(error=RuntimeError("Investing should stay dormant")),
            },
        )
        get_container().register("scheduler_ingestion_port", stub_fh)
        runner = ScraperRunner(settings)
        with patch(
            "monika.application.scheduler.scraper_runner.datetime",
            MagicMock(now=MagicMock(return_value=MagicMock(weekday=MagicMock(return_value=5), hour=10))),
        ):
            res = await runner.refresh_calendar()
        assert res["saved"] == 2
        assert res["source"] == "forexfactory"
        assert "investing" not in stub_fh.created_calendar

        # When Finnhub returns empty on weekend, Investing Next Week supplements non-duplicate & keyless events
        ev3 = SimpleNamespace(time="2026-12-01 10:00", currency="USD", event_name="ADP")
        stub_inv_ok = _StubIngestionPort(
            ff_direct=[ev1],
            calendar_scrapers={
                "finnhub": lambda: _StubScraper(),
                "investing": lambda: _StubScraper(fetch_result=[ev1, ev3, object()]),
            },
        )
        get_container().register("scheduler_ingestion_port", stub_inv_ok)
        runner_ok = ScraperRunner(settings)
        with patch(
            "monika.application.scheduler.scraper_runner.datetime",
            MagicMock(now=MagicMock(return_value=MagicMock(weekday=MagicMock(return_value=5), hour=10))),
        ):
            res_ok = await runner_ok.refresh_calendar()
        assert res_ok["saved"] == 3

        # When Finnhub returns a keyless object, fw_key is None; if it only adds 0, check Investing empty + non-timeout errors
        stub_fh_keyless = _StubIngestionPort(
            ff_direct=[ev1],
            calendar_scrapers={
                "finnhub": lambda: _StubScraper(),
                "investing": lambda: _StubScraper(fetch_result=[]),
            },
        )

        # First verify Finnhub forward path with keyless object (fw_key is None)
        class _FinnhubKeylessFwd:
            async def afetch_today_events(self):
                return [object()]

        stub_fh_obj = _StubIngestionPort(
            ff_direct=[ev1],
            calendar_scrapers={
                "finnhub": lambda: _FinnhubKeylessFwd(),
                "investing": lambda: _StubScraper(fetch_result=[]),
            },
        )
        get_container().register("scheduler_ingestion_port", stub_fh_obj)
        with patch(
            "monika.application.scheduler.scraper_runner.datetime",
            MagicMock(now=MagicMock(return_value=MagicMock(weekday=MagicMock(return_value=5), hour=10))),
        ):
            res_obj = await ScraperRunner(settings).refresh_calendar()
        assert res_obj["saved"] == 2

        # Investing Next Week empty list -> batch falsy branch; non-timeout error -> non-TimeoutError branch
        get_container().register("scheduler_ingestion_port", stub_fh_keyless)
        with patch(
            "monika.application.scheduler.scraper_runner.datetime",
            MagicMock(now=MagicMock(return_value=MagicMock(weekday=MagicMock(return_value=5), hour=10))),
        ):
            res_empty_nw = await ScraperRunner(settings).refresh_calendar()
        assert res_empty_nw["saved"] == 1

        stub_nw_err = _StubIngestionPort(
            ff_direct=[ev1],
            calendar_scrapers={
                "finnhub": lambda: _StubScraper(),
                "investing": lambda: (_ for _ in ()).throw(RuntimeError("nw error")),
            },
        )
        get_container().register("scheduler_ingestion_port", stub_nw_err)
        with patch(
            "monika.application.scheduler.scraper_runner.datetime",
            MagicMock(now=MagicMock(return_value=MagicMock(weekday=MagicMock(return_value=5), hour=10))),
        ):
            res_nw_err = await ScraperRunner(settings).refresh_calendar()
        assert res_nw_err["saved"] == 1

        # And Tier 3 fallback non-timeout RuntimeError on weekend returns saved from mock
        stub_t3_err = _StubIngestionPort(
            ff_direct=[],
            calendar_scrapers={
                "finnhub": lambda: _StubScraper(),
                "investing": lambda: (_ for _ in ()).throw(RuntimeError("t3 err")),
            },
        )
        get_container().register("scheduler_ingestion_port", stub_t3_err)
        with patch(
            "monika.application.scheduler.scraper_runner.datetime",
            MagicMock(now=MagicMock(return_value=MagicMock(weekday=MagicMock(return_value=5), hour=10))),
        ):
            res_t3_err = await ScraperRunner(settings).refresh_calendar()
        assert res_t3_err["saved"] == 0

        # And if Investing Next Week times out on weekend, lingering scrapers are cleaned up
        lingering = _StubScraper(browser_pid=8888)
        stub_inv = _StubIngestionPort(
            ff_direct=[ev1],
            calendar_scrapers={
                "finnhub": lambda: _StubScraper(),
                "investing": lambda: _StubScraper(error=asyncio.TimeoutError()),
            },
        )
        get_container().register("scheduler_ingestion_port", stub_inv)
        runner2 = ScraperRunner(settings)
        runner2._register_scraper(lingering)
        with patch(
            "monika.application.scheduler.scraper_runner.datetime",
            MagicMock(now=MagicMock(return_value=MagicMock(weekday=MagicMock(return_value=5), hour=10))),
        ):
            res2 = await runner2.refresh_calendar()
        assert res2["saved"] == 1
        assert lingering.closed is True
        assert 8888 in stub_inv.killed_pids

    @pytest.mark.asyncio
    @patch("monika.application.scheduler.scraper_runner.get_session")
    @patch("monika.application.scheduler.scraper_runner.batch_save_calendar")
    async def test_fetch_calendar_tier2_finnhub_skips_investing(self, mock_save_cal, mock_get_session, settings):
        mock_get_session.return_value = _make_session_ctx()
        mock_save_cal.return_value = 6

        class _FinnhubStub:
            async def afetch_today_events(self):
                return [object()]

        stub_ingestion = _StubIngestionPort(
            ff_direct=[],
            calendar_scrapers={
                "finnhub": lambda: _FinnhubStub(),
                "investing": lambda: _StubScraper(error=RuntimeError("Investing should stay dormant")),
            },
        )
        get_container().register("scheduler_ingestion_port", stub_ingestion)

        runner = ScraperRunner(settings)
        res = await runner.refresh_calendar()
        assert res["saved"] == 6
        assert res["source"] == "finnhub"
        assert "investing" not in stub_ingestion.created_calendar

    @pytest.mark.asyncio
    async def test_scraper_custom_timeouts(self, settings):
        _ = ScraperRunner(settings)
        from monika.application.scheduler.scraper_runner import DEFAULT_SCRAPER_TIMEOUTS

        assert "rss" not in DEFAULT_SCRAPER_TIMEOUTS
        assert DEFAULT_SCRAPER_TIMEOUTS["calendar"] == 90.0
        assert DEFAULT_SCRAPER_TIMEOUTS["fedwatch"] == 90.0
        assert DEFAULT_SCRAPER_TIMEOUTS["tradingview"] == 30.0
        assert DEFAULT_SCRAPER_TIMEOUTS["kitco"] == 30.0
        assert DEFAULT_SCRAPER_TIMEOUTS["twitter"] == 90.0

    @pytest.mark.asyncio
    async def test_run_single_failure_logging_threshold(self, settings, caplog):
        """Verify logger.warning is used when count < failure_alert_threshold and logger.error when >= threshold."""
        settings["scraping"]["sources"] = {
            "investing_calendar": {"enabled": False},
            "tradingview": {"enabled": True},
            "kitco": {"enabled": False},
            "cme_fedwatch": {"enabled": False},
            "twitter": {"enabled": False},
        }
        get_container().register("notification_port", _StubNotificationPort())
        get_container().register(
            "scheduler_ingestion_port",
            _StubIngestionPort(
                rss_factories=[],
                news_scrapers={"tradingview": lambda: _StubScraper(error=RuntimeError("Temporary connection glitch"))},
            ),
        )

        runner = ScraperRunner(settings)
        assert runner.failure_alert_threshold == 3

        wed_dt = datetime(2026, 8, 19, 12, 0, tzinfo=timezone.utc)
        with (
            patch(
                "monika.application.scheduler.scraper_runner.datetime", MagicMock(now=MagicMock(return_value=wed_dt))
            ),
            caplog.at_level(logging.WARNING, logger="TradingAgent.ScraperRunner"),
            patch("asyncio.sleep", new_callable=AsyncMock),
        ):
            # Attempt 1: count=1 < 3 -> warning, not error
            caplog.clear()
            await runner.run_all()
            assert any(
                rec.levelno == logging.WARNING and "failed (consecutive: 1)" in rec.message for rec in caplog.records
            )
            assert not any(
                rec.levelno == logging.ERROR and "failed (consecutive: 1)" in rec.message for rec in caplog.records
            )

            # Attempt 2: count=2 < 3 -> warning, not error
            caplog.clear()
            await runner.run_all()
            assert any(
                rec.levelno == logging.WARNING and "failed (consecutive: 2)" in rec.message for rec in caplog.records
            )
            assert not any(
                rec.levelno == logging.ERROR and "failed (consecutive: 2)" in rec.message for rec in caplog.records
            )

            # Attempt 3: count=3 == 3 -> error
            caplog.clear()
            await runner.run_all()
            assert any(
                rec.levelno == logging.ERROR and "failed (consecutive: 3)" in rec.message for rec in caplog.records
            )

    @pytest.mark.asyncio
    async def test_run_all_aborts_when_stopped(self, settings):
        """run_all() should immediately abort if stopped."""
        runner = ScraperRunner(settings)
        runner.stop()
        res = await runner.run_all()
        assert res == {}

    def test_cleanup_timed_out_scrapers_kills_process_trees(self, settings):
        stub_ingestion = _StubIngestionPort()
        get_container().register("scheduler_ingestion_port", stub_ingestion)

        runner = ScraperRunner(settings)
        scraper1 = _StubScraper(browser_pid=5555)
        scraper2 = _StubScraper(browser_pid=None)

        runner._register_scraper(scraper1)
        runner._register_scraper(scraper2)
        assert len(runner._active_scrapers) == 2

        runner.stop()
        assert len(runner._active_scrapers) == 0
        assert scraper1.closed is True
        assert scraper2.closed is True
        assert stub_ingestion.killed_pids == [5555]

    @pytest.mark.asyncio
    async def test_run_single_timeout_triggers_cleanup(self, settings, monkeypatch):
        settings["scraping"]["sources"] = {
            "investing_calendar": {"enabled": False},
            "tradingview": {"enabled": True},
            "kitco": {"enabled": False},
            "cme_fedwatch": {"enabled": False},
            "twitter": {"enabled": False},
        }
        release_event = threading.Event()
        tv_scraper = _StubScraper(browser_pid=6666, wait_event=release_event)
        stub_ingestion = _StubIngestionPort(
            rss_factories=[],
            news_scrapers={"tradingview": tv_scraper},
        )
        get_container().register("scheduler_ingestion_port", stub_ingestion)
        monkeypatch.setitem(sr_mod.DEFAULT_SCRAPER_TIMEOUTS, "tradingview", 0.05)

        runner = ScraperRunner(settings)
        wed_dt = datetime(2026, 8, 19, 12, 0, tzinfo=timezone.utc)
        try:
            with (
                patch(
                    "monika.application.scheduler.scraper_runner.datetime",
                    MagicMock(now=MagicMock(return_value=wed_dt)),
                ),
                patch("asyncio.sleep", new_callable=AsyncMock),
            ):
                res = await runner.run_all()
        finally:
            release_event.set()

        tv_res = res["tradingview"]
        assert "error" in tv_res
        assert "timed out" in tv_res["error"]
        assert len(runner._active_scrapers) == 0
        assert tv_scraper.closed is True
        assert 6666 in stub_ingestion.killed_pids

    @pytest.mark.asyncio
    @patch("monika.application.scheduler.scraper_runner.get_session")
    @patch("monika.application.scheduler.scraper_runner.batch_save_calendar")
    async def test_fetch_calendar_timeout_cleans_up_scrapers(self, mock_save_cal, mock_get_session, settings):
        mock_get_session.return_value = _make_session_ctx()
        mock_save_cal.return_value = 5

        lingering_scraper = _StubScraper(browser_pid=7777)
        stub_ingestion = _StubIngestionPort(
            ff_direct=[],
            calendar_scrapers={
                "finnhub": lambda: _StubScraper(),
                "investing": lambda: _StubScraper(error=asyncio.TimeoutError()),
            },
        )
        get_container().register("scheduler_ingestion_port", stub_ingestion)

        runner = ScraperRunner(settings)
        runner._register_scraper(lingering_scraper)

        with patch(
            "monika.application.scheduler.scraper_runner.datetime",
            MagicMock(now=MagicMock(return_value=MagicMock(weekday=MagicMock(return_value=5), hour=12))),
        ):
            res = await runner.refresh_calendar()
        assert res["saved"] == 5
        assert lingering_scraper.closed is True
        assert 7777 in stub_ingestion.killed_pids

    @pytest.mark.asyncio
    async def test_rss_pre_dedup_skips_prompt_injection_scan_for_existing_urls(self, settings, monkeypatch):
        from monika.core.security.prompt_injection_scanner import PromptInjectionScanner
        from monika.domain.ports.scheduler_market_store_port import SchedulerMarketStorePort
        from monika.infrastructure.data_ingestion.scrapers.news.rss_base import RssBaseScraper

        rss_xml = (
            b'<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>'
            b"<item><title>Seen Story Title</title><link>https://news.example/seen</link>"
            b"<description>Already persisted body</description></item>"
            b"<item><title>Fresh Story Title</title><link>https://news.example/fresh</link>"
            b"<description>Brand new body</description></item>"
            b"</channel></rss>"
        )

        class _TestRssScraper(RssBaseScraper):
            def __init__(self) -> None:
                super().__init__(source_name="TestRSS", feed_url="https://news.example/feed.xml")

        saved_items: list[object] = []
        filter_calls: list[list[str]] = []

        mock_store = AsyncMock(spec=SchedulerMarketStorePort)
        mock_store.open_tx = MagicMock(side_effect=lambda **_kw: _make_session_ctx())

        async def _fake_filter_urls(urls, *, tx=None):
            url_list = list(urls)
            filter_calls.append(url_list)
            return {"https://news.example/seen"}

        async def _fake_save_news(tx, items):
            saved_items.extend(items)
            return len(items)

        mock_store.filter_existing_news_urls = AsyncMock(side_effect=_fake_filter_urls)
        mock_store.batch_save_news = AsyncMock(side_effect=_fake_save_news)

        scan_calls: list[str] = []
        orig_scan = PromptInjectionScanner.sanitize_or_block

        def _spy_scan(text: str, source: str = "external_data", threshold: float = 0.70) -> str:
            scan_calls.append(text)
            return orig_scan(text, source=source, threshold=threshold)

        fake_factory = SimpleNamespace(
            fetch_public_url=AsyncMock(return_value=(200, "application/rss+xml", rss_xml)),
        )
        get_container().register("scheduler_market_store", mock_store)
        get_container().register(
            "scheduler_ingestion_port",
            _StubIngestionPort(rss_factories=[("test_rss", _TestRssScraper)]),
        )

        with (
            patch(
                "monika.infrastructure.data_ingestion.scrapers.news.rss_base.HttpClientFactory.get_instance",
                return_value=fake_factory,
            ),
            patch.object(PromptInjectionScanner, "sanitize_or_block", side_effect=_spy_scan),
        ):
            runner = ScraperRunner(settings)
            res = await runner._run_rss_scrapers()

        assert res["saved"] == 1
        assert filter_calls == [["https://news.example/seen", "https://news.example/fresh"]]
        assert len(saved_items) == 1
        assert getattr(saved_items[0], "url") == "https://news.example/fresh"
        assert "Seen Story Title" not in scan_calls
        assert "Fresh Story Title" in scan_calls

    @pytest.mark.asyncio
    @patch("monika.application.scheduler.scraper_runner.get_session")
    @patch("monika.application.scheduler.scraper_runner.batch_save_calendar")
    @patch("monika.application.scheduler.scraper_runner.batch_save_news")
    @patch("monika.application.scheduler.scraper_runner.batch_save_fedwatch")
    @patch("monika.application.scheduler.scraper_runner.batch_save_tweets")
    async def test_fetch_sync_async_variants_no_close_and_timeout_unwind(
        self,
        mock_save_tweets,
        mock_save_fedwatch,
        mock_save_news,
        mock_save_cal,
        mock_get_session,
        settings,
    ):
        mock_get_session.return_value = _make_session_ctx()
        mock_save_cal.return_value = 1
        mock_save_news.return_value = 1
        mock_save_fedwatch.return_value = 1
        mock_save_tweets.return_value = 1

        class _HashableObj:
            def __init__(self, **kw):
                for k, v in kw.items():
                    setattr(self, k, v)

        class _SyncOnlyFFPort:
            def __init__(self, ff_direct):
                self.ff_direct = ff_direct
                self.killed_pids: list[int] = []
                self.afetch_forexfactory_direct = MagicMock()

            def create_macro_fetcher(self, source_name, tx, *, settings=None):
                return object()

            def create_calendar_scraper(self, source, *, headless=True, lazy_browser=False, profile_name=None):
                return _StubScraper()

            def fetch_forexfactory_direct(self, *, max_cache_age=None, ignore_cache=False):
                return list(self.ff_direct)

            def create_news_scraper(self, source, *, headless=True, list_url=None, channels=None):
                return _StubScraper()

            def list_rss_scraper_factories(self, enabled_sources):
                return []

            def kill_scraper_process_tree(self, pid: int) -> None:
                self.killed_pids.append(pid)

        # 1) Calendar sync-only port (hits port.fetch_forexfactory_direct executor branch)
        sync_ff_port = _SyncOnlyFFPort(ff_direct=[SimpleNamespace(time="10:00", currency="USD", event_name="CPI")])
        get_container().register("scheduler_ingestion_port", sync_ff_port)
        runner = ScraperRunner(settings)
        with patch(
            "monika.application.scheduler.scraper_runner.datetime",
            MagicMock(now=MagicMock(return_value=MagicMock(weekday=MagicMock(return_value=1), hour=10))),
        ):
            cal_res = await runner._fetch_calendar()
        assert cal_res == {"saved": 1, "source": "forexfactory"}
        assert len(mock_save_cal.call_args.args[1]) == 1

        # 2) Calendar investing async afetch_events without .close()
        inv_async = _HashableObj(
            afetch_events=AsyncMock(return_value=[SimpleNamespace(time="12:00", currency="EUR", event_name="GDP")])
        )
        finnhub_empty = _HashableObj(afetch_today_events=AsyncMock(return_value=[]))
        stub_cal_port = _StubIngestionPort(
            ff_direct=[],
            calendar_scrapers={"finnhub": lambda: finnhub_empty, "investing": lambda: inv_async},
        )
        get_container().register("scheduler_ingestion_port", stub_cal_port)
        with patch(
            "monika.application.scheduler.scraper_runner.datetime",
            MagicMock(now=MagicMock(return_value=MagicMock(weekday=MagicMock(return_value=1), hour=10))),
        ):
            cal_inv = await runner._fetch_calendar()
        assert cal_inv == {"saved": 1, "source": "investing"}

        # 3) News/macro/social without .close() covering async+sync execution paths
        tv_ok = _HashableObj(afetch_news=AsyncMock(return_value=[{"title": "tv"}]))
        kc_ok = _HashableObj(fetch_news=MagicMock(return_value=[{"title": "kc"}]))
        fw_ok = _HashableObj(afetch_probabilities=AsyncMock(return_value=[{"meeting": "Jun"}]))
        tw_ok = _HashableObj(
            afetch_latest_tweets=AsyncMock(return_value=[{"text": "macro"}]),
            had_rendered_articles=False,
            last_fetch_status="ok",
        )
        port_ok = _StubIngestionPort(
            news_scrapers={
                "tradingview": lambda: tv_ok,
                "kitco": lambda: kc_ok,
                "fedwatch": lambda: fw_ok,
                "twitter": lambda: tw_ok,
            }
        )
        get_container().register("scheduler_ingestion_port", port_ok)
        assert await runner._fetch_tradingview() == {"saved": 1}
        assert await runner._fetch_kitco() == {"saved": 1}
        assert await runner._fetch_fedwatch() == {"saved": 1}
        assert await runner._fetch_twitter() == {"saved": 1}
        assert len(runner._active_scrapers) == 0

        # 4) TimeoutError / CancelledError preserves scraper in _active_scrapers until cleanup
        tv_to = _HashableObj(
            afetch_news=AsyncMock(side_effect=asyncio.TimeoutError()), browser_pid=9001, close=MagicMock()
        )
        kc_to = _HashableObj(
            fetch_news=MagicMock(side_effect=asyncio.TimeoutError()), browser_pid=9002, close=MagicMock()
        )
        fw_to = _HashableObj(
            afetch_probabilities=AsyncMock(side_effect=asyncio.TimeoutError()), browser_pid=9003, close=MagicMock()
        )
        tw_to = _HashableObj(
            afetch_latest_tweets=AsyncMock(side_effect=asyncio.CancelledError()), browser_pid=9004, close=MagicMock()
        )
        port_to = _StubIngestionPort(
            news_scrapers={
                "tradingview": lambda: tv_to,
                "kitco": lambda: kc_to,
                "fedwatch": lambda: fw_to,
                "twitter": lambda: tw_to,
            }
        )
        get_container().register("scheduler_ingestion_port", port_to)
        with pytest.raises(asyncio.TimeoutError):
            await runner._fetch_tradingview()
        with pytest.raises(asyncio.TimeoutError):
            await runner._fetch_kitco()
        with pytest.raises(asyncio.TimeoutError):
            await runner._fetch_fedwatch()
        with pytest.raises(asyncio.CancelledError):
            await runner._fetch_twitter()
        assert len(runner._active_scrapers) == 4
        runner._cleanup_timed_out_scrapers()
        assert len(runner._active_scrapers) == 0
        assert set(port_to.killed_pids) == {9001, 9002, 9003, 9004}

    @pytest.mark.asyncio
    @patch("monika.application.scheduler.scraper_runner.get_session")
    @patch("monika.application.scheduler.scraper_runner.batch_save_news")
    async def test_rss_dedups_duplicate_urls_across_feeds_and_init_tolerates_missing_ops_port(
        self, mock_save_news, mock_get_session, settings, monkeypatch
    ):
        from monika.application import bootstrap as bootstrap_mod

        with monkeypatch.context() as mp:
            mp.setattr(bootstrap_mod, "resolve_port", MagicMock(side_effect=RuntimeError("no ops port")))
            runner = ScraperRunner({"scraping": {"min_browser_free_ram_mb": 350, "sources": {}}})

        mock_get_session.return_value = _make_session_ctx()
        mock_save_news.return_value = 1

        dup_item_1 = SimpleNamespace(url="https://dup.example/1", title="First")
        dup_item_2 = SimpleNamespace(url="https://dup.example/1", title="Duplicate")
        stub_ingestion = _StubIngestionPort(
            rss_factories=[
                ("feed_a", lambda: _StubScraper(fetch_result=[dup_item_1])),
                ("feed_b", lambda: _StubScraper(fetch_result=[dup_item_2])),
            ]
        )
        get_container().register("scheduler_ingestion_port", stub_ingestion)

        res = await runner._run_rss_scrapers()
        assert res == {"saved": 1}
        saved_items = mock_save_news.call_args[0][1]
        assert len(saved_items) == 1
        assert saved_items[0].title == "First"

    @pytest.mark.asyncio
    @patch("monika.application.scheduler.scraper_runner.get_session")
    @patch("monika.application.scheduler.scraper_runner.batch_save_tweets")
    async def test_deferred_low_ram_skips_failure_counters_and_alerts(
        self, mock_save_tweets, mock_get_session, settings
    ):
        from monika.infrastructure.browser.playwright_controller import BrowserMemoryDeferredError

        runner = ScraperRunner(settings)

        async def _raise_deferred():
            raise BrowserMemoryDeferredError("Low RAM < 350 MB")

        res_single = await runner._run_single("twitter", _raise_deferred)
        assert res_single == {"saved": 0, "status": "deferred_low_ram"}
        assert runner._consecutive_failures == {}

        mock_get_session.return_value = _make_session_ctx()
        mock_save_tweets.return_value = 0

        class _TwDeferred:
            had_rendered_articles = False
            last_fetch_status = "deferred_low_ram"
            afetch_latest_tweets = AsyncMock(return_value=[])

        tw_deferred = _TwDeferred()
        get_container().register(
            "scheduler_ingestion_port",
            _StubIngestionPort(news_scrapers={"twitter": lambda: tw_deferred}),
        )
        res_tw = await runner._fetch_twitter()
        assert res_tw == {"saved": 0, "status": "deferred_low_ram"}

    @pytest.mark.asyncio
    async def test_arecycle_idle_browser_and_run_all_stages(self, settings, monkeypatch):
        from monika.application import bootstrap as bootstrap_mod

        runner = ScraperRunner(settings)

        fake_ops = SimpleNamespace(arecycle_idle_browser_runtime=AsyncMock(return_value=True))
        with monkeypatch.context() as mp:
            mp.setattr(bootstrap_mod, "resolve_port", lambda *_a: fake_ops)
            assert await runner._arecycle_idle_browser() is True
            fake_ops.arecycle_idle_browser_runtime.assert_awaited_once()

        with monkeypatch.context() as mp:
            mp.setattr(bootstrap_mod, "resolve_port", MagicMock(side_effect=RuntimeError("no ops port")))
            assert await runner._arecycle_idle_browser() is False

        cancel_ops = SimpleNamespace(arecycle_idle_browser_runtime=AsyncMock(side_effect=asyncio.CancelledError()))
        with monkeypatch.context() as mp:
            mp.setattr(bootstrap_mod, "resolve_port", lambda *_a: cancel_ops)
            with pytest.raises(asyncio.CancelledError):
                await runner._arecycle_idle_browser()

        events: list[str] = []

        class _TrackingScraper(_StubScraper):
            def __init__(self, tag: str, **kwargs) -> None:
                super().__init__(**kwargs)
                self._tag = tag

            def fetch_events(self, **kwargs):
                events.append(f"run:{self._tag}")
                return super().fetch_events(**kwargs)

            async def afetch_news(self, *args, **kwargs):
                events.append(f"run:{self._tag}")
                return await super().afetch_news(*args, **kwargs)

            def fetch_probabilities(self):
                events.append(f"run:{self._tag}")
                return super().fetch_probabilities()

            def fetch_latest_tweets(self, **kwargs):
                events.append(f"run:{self._tag}")
                return super().fetch_latest_tweets(**kwargs)

        stub_ingestion = _StubIngestionPort(
            rss_factories=[("bloomberg", lambda: _TrackingScraper("rss", fetch_result=[{"title": "rss"}]))],
            calendar_scrapers={"investing": lambda: _TrackingScraper("calendar", fetch_result=[object()])},
            news_scrapers={
                "tradingview": lambda: _TrackingScraper("tradingview", fetch_result=[{"title": "tv"}]),
                "kitco": lambda: _TrackingScraper("kitco", fetch_result=[{"title": "kitco"}]),
                "fedwatch": lambda: _TrackingScraper("fedwatch", fetch_result=[{"meeting": "2026-12"}]),
                "twitter": lambda: _TrackingScraper("twitter", fetch_result=[{"text": "tweet"}]),
            },
        )
        from monika.infrastructure.browser import playwright_controller as pc_mod

        fake_ctrl = SimpleNamespace(
            prune_idle=AsyncMock(side_effect=lambda **_kw: events.append("recycle") or True),
        )
        container = get_container()
        container.register("scheduler_ingestion_port", stub_ingestion)

        wed_dt = datetime(2026, 8, 19, 12, 0, tzinfo=timezone.utc)
        with (
            patch(
                "monika.application.scheduler.scraper_runner.datetime", MagicMock(now=MagicMock(return_value=wed_dt))
            ),
            patch.object(pc_mod, "peek_playwright_browser_controller", return_value=fake_ctrl),
            patch("monika.application.scheduler.scraper_runner.get_session", return_value=_make_session_ctx()),
            patch("monika.application.scheduler.scraper_runner.batch_save_news", AsyncMock(return_value=5)),
            patch("monika.application.scheduler.scraper_runner.batch_save_calendar", AsyncMock(return_value=4)),
            patch("monika.application.scheduler.scraper_runner.batch_save_fedwatch", AsyncMock(return_value=3)),
            patch("monika.application.scheduler.scraper_runner.batch_save_tweets", AsyncMock(return_value=2)),
            patch("asyncio.sleep", new_callable=AsyncMock),
        ):
            await runner.run_all()

        assert fake_ctrl.prune_idle.await_count == 3
        fake_ctrl.prune_idle.assert_any_await(idle_ttl_seconds=0.0)
        assert events == [
            "run:rss",
            "run:calendar",
            "recycle",
            "run:tradingview",
            "run:kitco",
            "run:fedwatch",
            "recycle",
            "run:twitter",
            "recycle",
        ]

    @pytest.mark.asyncio
    async def test_run_rss_scrapers_batch_timeout_saves_partial_items(self, caplog: pytest.LogCaptureFixture):
        """When RSS batch hits the 90s budget, already collected news items are still persisted."""
        import logging

        runner = ScraperRunner({"scraping": {"sources": {}}})
        runner._running = True

        class _FastRSS:
            async def afetch_news(self, limit: int = 15):
                return [SimpleNamespace(url="https://example.com/news/1", title="Partial item")]

            def close(self):
                pass

        class _HungRSS:
            async def afetch_news(self, limit: int = 15):
                await asyncio.sleep(5.0)
                return []

            def close(self):
                pass

        stub_ingestion = _StubIngestionPort(
            rss_factories=[("fast", _FastRSS), ("hung", _HungRSS)],
            news_scrapers={},
        )
        get_container().register("scheduler_ingestion_port", stub_ingestion)

        real_wait_for = asyncio.wait_for

        async def _short_batch_wait_for(coro, timeout=None):
            if timeout == 90.0:
                return await real_wait_for(coro, timeout=0.05)
            return await real_wait_for(coro, timeout=timeout)

        save_mock = AsyncMock(return_value=1)
        with (
            patch("monika.application.scheduler.scraper_runner.asyncio.wait_for", side_effect=_short_batch_wait_for),
            patch("monika.application.scheduler.scraper_runner.get_session", return_value=_make_session_ctx()),
            patch("monika.application.scheduler.scraper_runner.batch_save_news", save_mock),
            caplog.at_level(logging.WARNING, logger="TradingAgent.ScraperRunner"),
        ):
            res = await runner._run_rss_scrapers()

        assert res == {"saved": 1}
        save_mock.assert_awaited_once()
        assert len(save_mock.await_args.args[1]) == 1
        assert any("RSS batch exceeded 90s budget" in r.message for r in caplog.records)

    @pytest.mark.asyncio
    async def test_run_rss_resets_consecutive_failures_on_empty_success_and_warns_below_threshold(
        self, caplog: pytest.LogCaptureFixture
    ):
        """Successful 304/empty RSS fetch clears consecutive failure count and respects warning threshold."""
        import logging

        runner = ScraperRunner({"scraping": {"sources": {}, "consecutive_failure_alert": 3}})
        runner._running = True

        responses: list[object] = [RuntimeError("HTTP 400"), []]

        class _FlakyThen304RSS:
            async def afetch_news(self, limit: int = 15):
                nxt = responses.pop(0)
                if isinstance(nxt, Exception):
                    raise nxt
                return nxt

            def close(self):
                pass

        get_container().register(
            "scheduler_ingestion_port",
            _StubIngestionPort(rss_factories=[("mw", _FlakyThen304RSS)], news_scrapers={}),
        )

        with caplog.at_level(logging.WARNING, logger="TradingAgent.ScraperRunner"):
            await runner._run_rss_scrapers()
            assert runner._consecutive_failures.get("rss_mw") == 1
            assert any(
                r.levelno == logging.WARNING and "RSS mw failed (consecutive: 1)" in r.message for r in caplog.records
            )
            assert not any(
                r.levelno == logging.ERROR and "RSS mw failed (consecutive: 1)" in r.message for r in caplog.records
            )

            await runner._run_rss_scrapers()
            assert "rss_mw" not in runner._consecutive_failures

    @pytest.mark.asyncio
    async def test_rss_rate_limit_cooldown_persistence_across_reset_and_recovery(
        self, caplog: pytest.LogCaptureFixture
    ):
        """Rate-limited RSS enters exponential cooldown, preserves failure count across reset(), alerts once, and recovers."""
        import logging

        from monika.application.scheduler.scraper_runner import _compute_rss_cooldown_hours
        from monika.infrastructure.data_ingestion.scrapers.models import ScraperRateLimitError

        assert _compute_rss_cooldown_hours(1, is_rate_limited=True, alert_threshold=3) == 2.0
        assert _compute_rss_cooldown_hours(2, is_rate_limited=True, alert_threshold=3) == 4.0
        assert _compute_rss_cooldown_hours(3, is_rate_limited=True, alert_threshold=3) == 8.0
        assert _compute_rss_cooldown_hours(4, is_rate_limited=True, alert_threshold=3) == 12.0
        assert _compute_rss_cooldown_hours(2, is_rate_limited=False, alert_threshold=3) == 0.0
        assert _compute_rss_cooldown_hours(3, is_rate_limited=False, alert_threshold=3) == 2.0

        runner = ScraperRunner({"scraping": {"sources": {}, "consecutive_failure_alert": 3}})
        stub_notif = _StubNotificationPort()
        get_container().register("notification_port", stub_notif)

        calls = {"n": 0}
        outcomes: list[object] = [
            ScraperRateLimitError("RSS coindesk returned HTTP 429 (Vercel Security Checkpoint)", status_code=429),
            ScraperRateLimitError("RSS coindesk returned HTTP 429 (Vercel Security Checkpoint)", status_code=429),
            ScraperRateLimitError("RSS coindesk returned HTTP 429 (Vercel Security Checkpoint)", status_code=429),
            [SimpleNamespace(url="https://coindesk.com/recovered", title="Recovered")],
        ]

        class _RateLimitedThenOkRSS:
            async def afetch_news(self, limit: int = 15):
                calls["n"] += 1
                nxt = outcomes.pop(0)
                if isinstance(nxt, Exception):
                    raise nxt
                return nxt

            def close(self):
                pass

        get_container().register(
            "scheduler_ingestion_port",
            _StubIngestionPort(rss_factories=[("coindesk", _RateLimitedThenOkRSS)], news_scrapers={}),
        )

        # Cycle 1 fails with 429 -> consecutive=1, cooldown set (~2h)
        with (
            patch("monika.application.scheduler.scraper_runner.get_session", return_value=_make_session_ctx()),
            patch(
                "monika.application.scheduler.scraper_runner.batch_save_news", new_callable=AsyncMock, return_value=1
            ),
            caplog.at_level(logging.INFO, logger="TradingAgent.ScraperRunner"),
        ):
            await runner._run_rss_scrapers()
            assert runner._consecutive_failures["rss_coindesk"] == 1
            assert "rss_coindesk" in runner._rss_cooldown_until
            assert calls["n"] == 1

            # Calling runner.stop() + runner.reset(new_settings) preserves failure/cooldown state
            runner.stop()
            runner.reset(
                {
                    "scraping": {"sources": {}, "consecutive_failure_alert": 3},
                    "trading": {"schedule": {"scraper_stagger_seconds": 5}},
                }
            )
            assert runner.scraper_stagger == 5
            assert runner._consecutive_failures["rss_coindesk"] == 1

            # Cycle while still in cooldown -> skipped cleanly (0 new HTTP hits)
            await runner._run_rss_scrapers()
            assert calls["n"] == 1

            # Advance past cooldown twice to hit threshold=3 and fire exactly one alert
            runner._rss_cooldown_until["rss_coindesk"] = datetime.now(timezone.utc) - timedelta(seconds=1)
            await runner._run_rss_scrapers()
            assert runner._consecutive_failures["rss_coindesk"] == 2
            assert len(stub_notif.warnings) == 0

            runner._rss_cooldown_until["rss_coindesk"] = datetime.now(timezone.utc) - timedelta(seconds=1)
            await runner._run_rss_scrapers()
            assert runner._consecutive_failures["rss_coindesk"] == 3
            assert len(stub_notif.warnings) == 1

            # Recovery after cooldown expires clears failure counter + cooldown and logs recovery
            runner._rss_cooldown_until["rss_coindesk"] = datetime.now(timezone.utc) - timedelta(seconds=1)
            res_rec = await runner._run_rss_scrapers()
            assert res_rec == {"saved": 1}
            assert "rss_coindesk" not in runner._consecutive_failures
            assert "rss_coindesk" not in runner._rss_cooldown_until
            assert any("RSS coindesk recovered after 3 consecutive failure(s)." in r.message for r in caplog.records)

    @pytest.mark.asyncio
    async def test_run_all_stops_cleanly_after_telegram_osint_when_stopped(self, settings):
        """run_all exits before browser stagger if runner.stop() fires during telegram_osint."""
        settings = dict(settings)
        settings["scraping"] = {
            "sources": {
                "telegram_osint": {"enabled": True},
                "investing_calendar": {"enabled": True},
            }
        }
        runner = ScraperRunner(settings)

        class _StopAfterTelegram:
            async def afetch_news(self, limit=30, raise_on_error=True):
                runner.stop()
                return []

            def close(self):
                pass

        get_container().register(
            "scheduler_ingestion_port",
            _StubIngestionPort(rss_factories=[], news_scrapers={"telegram_osint": _StopAfterTelegram}),
        )
        with (
            patch("monika.application.scheduler.scraper_runner.get_session", return_value=_make_session_ctx()),
            patch(
                "monika.application.scheduler.scraper_runner.batch_save_news", new_callable=AsyncMock, return_value=0
            ),
        ):
            res = await runner.run_all()
        assert "telegram_osint" in res
        assert "calendar" not in res
