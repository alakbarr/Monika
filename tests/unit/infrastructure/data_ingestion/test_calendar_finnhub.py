"""
Unit tests for FinnhubCalendarScraper asynchronous scraping (H-19).
"""

import pytest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from monika.core.serialization import fast_json
from monika.infrastructure.data_ingestion.scrapers.calendar.calendar_finnhub import FinnhubCalendarScraper


@pytest.fixture(autouse=True)
def reset_endpoint_flag():
    from monika.infrastructure.llm.rate_limiting.http_retry import _CIRCUIT_BREAKER

    FinnhubCalendarScraper._endpoint_403_detected = False
    FinnhubCalendarScraper._endpoint_403_until = 0.0
    _CIRCUIT_BREAKER.pop("finnhub.io", None)
    yield
    FinnhubCalendarScraper._endpoint_403_detected = False
    FinnhubCalendarScraper._endpoint_403_until = 0.0
    _CIRCUIT_BREAKER.pop("finnhub.io", None)


@pytest.mark.asyncio
async def test_finnhub_afetch_today_events_success():
    scraper = FinnhubCalendarScraper(api_key="test_finnhub_key")
    payload = fast_json.dumps_bytes(
        {
            "economicCalendar": [
                {
                    "event": "US Non-Farm Payrolls",
                    "time": "2026-09-15 12:30:00",
                    "country": "US",
                    "impact": "high",
                    "actual": "220k",
                    "estimate": "200k",
                    "prev": "180k",
                }
            ]
        }
    )
    fake_factory = SimpleNamespace(
        fetch_public_url=AsyncMock(return_value=(200, "application/json", payload)),
    )

    with patch(
        "monika.infrastructure.data_ingestion.scrapers.calendar.calendar_finnhub.HttpClientFactory.get_instance",
        return_value=fake_factory,
    ):
        events = await scraper.afetch_today_events()

        assert len(events) == 1
        ev = events[0]
        assert ev.event_name == "US Non-Farm Payrolls"
        assert ev.currency == "USD"
        assert ev.impact == "High"
        assert ev.actual == "220k"


@pytest.mark.asyncio
async def test_finnhub_afetch_today_events_403(caplog):
    import logging
    import time

    scraper = FinnhubCalendarScraper(api_key="test_finnhub_key")
    FinnhubCalendarScraper._endpoint_403_detected = False
    fake_factory = SimpleNamespace(
        fetch_public_url=AsyncMock(return_value=(403, "text/plain", b"")),
    )

    before = time.time()
    with (
        caplog.at_level(logging.INFO),
        patch(
            "monika.infrastructure.data_ingestion.scrapers.calendar.calendar_finnhub.HttpClientFactory.get_instance",
            return_value=fake_factory,
        ),
    ):
        events = await scraper.afetch_today_events()
        assert len(events) == 0
        assert FinnhubCalendarScraper._endpoint_403_detected is True
        assert FinnhubCalendarScraper._endpoint_403_until >= before + 21590.0
        assert "cooling down for 6h" in caplog.text

    FinnhubCalendarScraper._endpoint_403_detected = False
    FinnhubCalendarScraper._endpoint_403_until = 0.0
    before_sync = time.time()
    with (
        caplog.at_level(logging.INFO),
        patch(
            "monika.infrastructure.data_ingestion.scrapers.calendar.calendar_finnhub.fetch_public_url_sync",
            return_value=(403, "text/plain", b""),
        ),
    ):
        caplog.clear()
        assert scraper.fetch_today_events() == []
        assert FinnhubCalendarScraper._endpoint_403_until >= before_sync + 21590.0
        assert "cooling down for 6h" in caplog.text
