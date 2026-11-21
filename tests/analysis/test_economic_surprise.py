from tests.conftest import create_mock_async_session
import pytest
from unittest.mock import AsyncMock, MagicMock
from monika.application.analysis.calculators.economic_surprise import _parse_numeric, compute_surprise_scores
from monika.infrastructure.database.models import EconomicCalendar


class TestEconomicSurprise:
    def test_parse_numeric(self):
        assert _parse_numeric("1.5") == 1.5
        assert _parse_numeric("1.5%") == 1.5
        assert _parse_numeric("2,000") == 2000.0
        assert _parse_numeric("1.5K") == 1500.0
        assert _parse_numeric("-2.5M") == -2500000.0
        assert _parse_numeric("1B") == 1000000000.0

        # Invalid / Empty
        assert _parse_numeric("-") is None
        assert _parse_numeric("--") is None
        assert _parse_numeric("N/A") is None
        assert _parse_numeric("") is None
        assert _parse_numeric(None) is None
        assert _parse_numeric("invalid") is None

    @pytest.mark.asyncio
    async def test_compute_surprise_scores(self, db_session):
        from datetime import datetime, timedelta, timezone

        ev_time = datetime(2026, 6, 5, 12, 30, tzinfo=timezone.utc)
        event1 = EconomicCalendar(
            event_name="",
            currency="USD",
            impact="high",
            event_time=ev_time,
            actual="200K",
            forecast="150K",
            surprise_score=None,
        )
        event2 = EconomicCalendar(
            event_name="",
            currency="USD",
            impact="high",
            event_time=ev_time + timedelta(minutes=1),
            actual="1.5%",
            forecast="1.5%",
            surprise_score=None,
        )
        event3 = EconomicCalendar(
            event_name="",
            currency="USD",
            impact="medium",
            event_time=ev_time + timedelta(minutes=2),
            actual="-1.0M",
            forecast="2.0M",
            surprise_score=None,
        )
        event4 = EconomicCalendar(
            event_name="",
            currency="USD",
            impact="low",
            event_time=ev_time + timedelta(minutes=3),
            actual="1.0",
            forecast="0.0",
            surprise_score=None,
        )
        event5 = EconomicCalendar(
            event_name="",
            currency="USD",
            impact="low",
            event_time=ev_time + timedelta(minutes=4),
            actual="N/A",
            forecast="10K",
            surprise_score=None,
        )
        db_session.add_all([event1, event2, event3, event4, event5])
        await db_session.commit()

        updated = await compute_surprise_scores(db_session)
        for ev in (event1, event2, event3, event4, event5):
            await db_session.refresh(ev)

        assert updated == 4
        assert event1.surprise_score == 33.3333
        assert event2.surprise_score == 0.0
        assert event3.surprise_score == -150.0

        # event4: forecast = 0 -> diff = 1.0 - 0.0 = 1.0 (since abs(forecast) <= 0.001)
        assert event4.surprise_score == 1.0

        # event5: un-updated
        assert event5.surprise_score is None

    @pytest.mark.asyncio
    async def test_compute_surprise_scores_no_events(self):
        session = create_mock_async_session()
        session.add = MagicMock()
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        session.execute.return_value = mock_result

        updated = await compute_surprise_scores(session)

        assert updated == 0
        session.commit.assert_not_called()
