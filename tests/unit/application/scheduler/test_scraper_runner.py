import asyncio
import logging
import threading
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

    def create_news_scraper(self, source, *, headless=True, list_url=None):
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
        with (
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
        with patch("asyncio.sleep", new_callable=AsyncMock):
            res = await runner.run_all()

        assert "error" in res["fedwatch"]
        assert "Failed to scrape" in res["fedwatch"]["error"]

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
        with patch("asyncio.sleep", new_callable=AsyncMock):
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
        get_container().register(
            "scheduler_ingestion_port",
            _StubIngestionPort(calendar_scrapers={"investing": lambda: _StubScraper(fetch_result=[object()])}),
        )

        runner = ScraperRunner(settings)
        res = await runner.refresh_calendar()
        assert res["saved"] == 15
        assert res["source"] == "investing"

    @pytest.mark.asyncio
    @patch("monika.application.scheduler.scraper_runner.get_session")
    @patch("monika.application.scheduler.scraper_runner.batch_save_calendar")
    async def test_fetch_calendar_fallback_to_forexfactory(self, mock_save_cal, mock_get_session, settings):
        mock_get_session.return_value = _make_session_ctx()
        mock_save_cal.return_value = 8
        get_container().register(
            "scheduler_ingestion_port",
            _StubIngestionPort(
                calendar_scrapers={"investing": lambda: _StubScraper(error=RuntimeError("Investing timeout"))},
                ff_direct=[object()],
            ),
        )

        runner = ScraperRunner(settings)
        res = await runner.refresh_calendar()
        assert res["saved"] == 8
        assert res["source"] == "forexfactory"

    @pytest.mark.asyncio
    async def test_scraper_custom_timeouts(self, settings):
        _ = ScraperRunner(settings)
        from monika.application.scheduler.scraper_runner import DEFAULT_SCRAPER_TIMEOUTS

        assert DEFAULT_SCRAPER_TIMEOUTS["calendar"] == 180.0
        assert DEFAULT_SCRAPER_TIMEOUTS["fedwatch"] == 120.0
        assert DEFAULT_SCRAPER_TIMEOUTS["twitter"] == 120.0
        assert DEFAULT_SCRAPER_TIMEOUTS["rss"] == 60.0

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

        with (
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
        try:
            with patch("asyncio.sleep", new_callable=AsyncMock):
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
            calendar_scrapers={"investing": lambda: _StubScraper(error=asyncio.TimeoutError())},
            ff_direct=[object()],
        )
        get_container().register("scheduler_ingestion_port", stub_ingestion)

        runner = ScraperRunner(settings)
        runner._register_scraper(lingering_scraper)

        res = await runner.refresh_calendar()
        assert res["saved"] == 5
        assert res["source"] == "forexfactory"
        assert lingering_scraper.closed is True
        assert 7777 in stub_ingestion.killed_pids
