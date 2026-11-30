"""Unit tests for ActiveCalendarPoller."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from tests.conftest import create_mock_async_session
from monika.application.scheduler.active_calendar_poller import ActiveCalendarPoller


class TestActiveCalendarPoller:
    @pytest.mark.asyncio
    async def test_poll_for_events_async_investing_without_close_branch(self):
        poller = ActiveCalendarPoller(settings={})
        poller.running = True
        poller.poll_interval = 0.0

        async def _afetch(_fast, priority="normal"):
            poller.running = False
            assert priority == "release_critical"
            return [SimpleNamespace(event_name="US CPI YoY", actual="3.2%", forecast="3.0%", previous="2.9%")]

        from monika.core.container import get_container
        from monika.domain.ports.scheduler_ingestion_port import SchedulerIngestionPort
        from monika.domain.ports.scheduler_market_store_port import SchedulerMarketStorePort

        fake_inv = SimpleNamespace(afetch_events=_afetch)
        fake_store = MagicMock(spec=SchedulerMarketStorePort)
        fake_store.list_high_impact_calendar_at = AsyncMock(
            return_value=[SimpleNamespace(id=1, event_name="US CPI YoY", actual=None)]
        )
        fake_store.update_calendar_actuals = AsyncMock(return_value=[])
        fake_ing = MagicMock(spec=SchedulerIngestionPort)
        fake_ing.create_calendar_scraper = MagicMock(return_value=fake_inv)
        fake_ing.fetch_forexfactory_direct = MagicMock(return_value=[])
        fake_ing.create_macro_fetcher = MagicMock(return_value=None)

        get_container().register("scheduler_market_store", fake_store)
        get_container().register("scheduler_ingestion_port", fake_ing)
        with patch(
            "monika.application.scheduler.active_calendar_poller.get_session",
            return_value=create_mock_async_session(),
        ):
            await poller._poll_for_events(datetime.now(timezone.utc) - timedelta(seconds=1))
        fake_store.update_calendar_actuals.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_generate_pseudo_news_suppresses_breaking_when_post_release_analyzer_active(self):
        """Verify pseudo-news gets impact='HIGH' and does not trigger news_watcher when post_release_analyzer is active."""
        poller = ActiveCalendarPoller(settings={})
        mock_nw = MagicMock()
        mock_nw.run_once = AsyncMock()
        poller._news_watcher = mock_nw
        poller._post_release_analyzer = MagicMock()

        mock_session = create_mock_async_session()
        added_items = []
        mock_session.add = MagicMock(side_effect=lambda item: added_items.append(item))

        events = [
            {"event_name": "US CPI YoY", "actual": "3.2%", "forecast": "3.0%", "previous": "2.9%", "currency": "USD"}
        ]

        await poller._generate_pseudo_news(mock_session, events)

        assert len(added_items) == 1
        news_item = added_items[0]
        assert news_item.impact == "HIGH"  # Not BREAKING
        assert "US CPI YoY" in news_item.title
        # NewsWatcher should NOT be triggered
        mock_nw.run_once.assert_not_called()

    @pytest.mark.asyncio
    async def test_generate_pseudo_news_fallback_when_post_release_analyzer_none(self):
        """Verify fallback behavior sets impact='BREAKING' and triggers news_watcher when post_release_analyzer is None."""
        poller = ActiveCalendarPoller(settings={})
        mock_nw = MagicMock()
        mock_nw.run_once = AsyncMock()
        poller._news_watcher = mock_nw
        poller._post_release_analyzer = None

        mock_session = create_mock_async_session()
        added_items = []
        mock_session.add = MagicMock(side_effect=lambda item: added_items.append(item))

        events = [
            {
                "event_name": "US Non-Farm Payrolls",
                "actual": "250K",
                "forecast": "180K",
                "previous": "150K",
                "currency": "USD",
            }
        ]

        await poller._generate_pseudo_news(mock_session, events)

        assert len(added_items) == 1
        news_item = added_items[0]
        assert news_item.impact == "BREAKING"
        # Wait a tiny moment for background task
        assert len(poller._background_tasks) >= 1 or mock_nw.run_once.called

    @pytest.mark.asyncio
    async def test_completed_poll_slot_is_not_repolled_within_window(self):
        """Once a release slot completes polling, _check_schedule must not re-spawn it inside the 10m lookback."""
        import time as _time
        from datetime import datetime, timedelta, timezone
        from types import SimpleNamespace
        from monika.core.container import get_container
        from monika.domain.ports.scheduler_market_store_port import SchedulerMarketStorePort

        poller = ActiveCalendarPoller(settings={})
        slot_time = datetime.now(timezone.utc) - timedelta(minutes=2)
        stale_slot = datetime.now(timezone.utc) - timedelta(minutes=30)
        poller._completed_poll_times[slot_time] = _time.monotonic()
        poller._completed_poll_times[stale_slot] = _time.monotonic() - 1000.0

        ev_snap = SimpleNamespace(
            id=1,
            event_name="US CPI",
            event_time=slot_time,
            forecast="2.7%",
            previous="2.6%",
        )
        fake_store = MagicMock(spec=SchedulerMarketStorePort)
        fake_store.list_pending_high_impact_calendar = AsyncMock(return_value=[ev_snap])
        get_container().register("scheduler_market_store", fake_store)

        with patch(
            "monika.application.scheduler.active_calendar_poller.get_session",
            return_value=create_mock_async_session(),
        ):
            await poller._check_schedule()
        assert slot_time not in poller.active_polling_tasks
        assert stale_slot not in poller._completed_poll_times
        assert slot_time in poller._completed_poll_times
