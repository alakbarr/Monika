# ==============================================================================
# File: scrapers/calendar/calendar_finnhub.py
# ==============================================================================
"""
Kalender Ekonomi Finnhub — sumber cadangan jika InvestingCalendarScraper gagal.

Menggunakan endpoint /calendar/economic gratis (tidak perlu scraping, batas 60 request/menit).
Menghindari kegagalan tunggal dari Investing.com untuk memblokir trading saat berita berisiko tinggi.

Env:
    FINNHUB_API_KEY — Wajib (dapatkan di finnhub.io).
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any, List, Optional

import aiohttp
import httpx

from monika.core.security.prompt_injection_scanner import PromptInjectionScanner
from monika.core.security.ssrf_guard import validate_request_url
from monika.infrastructure.data_ingestion.scrapers.models import CalendarEvent, ScraperFetchError
from monika.infrastructure.llm.rate_limiting.http_retry import _CIRCUIT_BREAKER
from monika.infrastructure.network.http_client_factory import HttpClientFactory

logger = logging.getLogger("TradingAgent.FinnhubCalendar")

_IMPACT_MAP = {
    "high": "High",
    "medium": "Medium",
    "low": "Low",
    "na": "Low",
}

COUNTRY_TO_CURRENCY = {
    "US": "USD",
    "USA": "USD",
    "EZ": "EUR",
    "EU": "EUR",
    "EMU": "EUR",
    "DE": "EUR",
    "FR": "EUR",
    "IT": "EUR",
    "GB": "GBP",
    "UK": "GBP",
    "JP": "JPY",
    "JPN": "JPY",
    "AU": "AUD",
    "AUS": "AUD",
    "CA": "CAD",
    "CAN": "CAD",
    "CH": "CHF",
    "NZ": "NZD",
    "CN": "CNY",
}


class FinnhubCalendarScraper:
    """
    Mengambil data kalender ekonomi dari API Finnhub.
    Sesuai dengan interface InvestingCalendarScraper: fetch_today_events().
    """

    BASE_URL = "https://finnhub.io/api/v1/calendar/economic"
    EARNINGS_URL = "https://finnhub.io/api/v1/calendar/earnings"
    _endpoint_403_detected: bool = False
    _endpoint_403_until: float = 0.0

    def __init__(self, api_key: str | None = None, days_ahead: int = 2):
        self.api_key = api_key or os.getenv("FINNHUB_API_KEY", "")
        self.days_ahead = days_ahead

    @classmethod
    def _in_403_cooldown(cls) -> bool:
        if cls._endpoint_403_until > 0 and time.time() >= cls._endpoint_403_until:
            cls._endpoint_403_detected = False
            cls._endpoint_403_until = 0.0
        return time.time() < cls._endpoint_403_until or (cls._endpoint_403_detected and cls._endpoint_403_until == 0.0)

    @classmethod
    def _record_403(cls) -> None:
        cls._endpoint_403_detected = True
        cls._endpoint_403_until = time.time() + 1800.0

    def fetch_today_events(self) -> List[CalendarEvent]:
        """Mengambil berita ekonomi hari ini sampai days_ahead secara sinkron."""
        if not self.api_key:
            logger.warning("FINNHUB_API_KEY not set — FinnhubCalendarScraper disabled")
            return []

        if self._in_403_cooldown():
            logger.debug("Finnhub economic calendar in 403 cooldown — skipping request.")
            return []

        today = datetime.now(timezone.utc).date()
        start_date = today - timedelta(days=today.weekday())
        end = start_date + timedelta(days=13)

        domain = "finnhub.io"
        if domain in _CIRCUIT_BREAKER and time.time() < _CIRCUIT_BREAKER[domain]:
            logger.warning(f"Circuit breaker OPEN for {domain}, skipping Finnhub calendar fetch")
            return []

        safe_url = validate_request_url(self.BASE_URL)
        data = None
        last_error = "unknown error"
        max_retries = 3
        with httpx.Client(timeout=15.0, trust_env=False, follow_redirects=False) as client:
            for attempt in range(max_retries):
                try:
                    resp = client.get(
                        safe_url,
                        params={
                            "from": start_date.isoformat(),
                            "to": end.isoformat(),
                            "token": self.api_key,
                        },
                    )
                    if resp.status_code == 403:
                        self._record_403()
                        logger.info("Finnhub economic calendar returned 403 Forbidden — cooling down for 30m")
                        return []

                    if resp.status_code == 429:
                        _CIRCUIT_BREAKER[domain] = time.time() + 60.0
                        last_error = "HTTP 429 rate limited"
                        logger.warning(f"Finnhub rate limited (429), circuit breaker set for {domain}")
                        time.sleep(2.0 * (attempt + 1))
                        continue

                    if resp.status_code in (500, 502, 503, 504):
                        last_error = f"HTTP {resp.status_code}"
                        logger.warning(f"Finnhub server error {resp.status_code}, retry {attempt + 1}/{max_retries}")
                        time.sleep(1.0 * (2**attempt))
                        continue

                    if resp.status_code >= 400:
                        raise ScraperFetchError(f"Finnhub calendar returned HTTP {resp.status_code}")

                    data = resp.json()
                    break
                except ScraperFetchError:
                    raise
                except Exception as e:
                    last_error = str(e) or type(e).__name__
                    logger.warning(f"Finnhub calendar fetch attempt {attempt + 1}/{max_retries} failed: {last_error}")
                    time.sleep(1.0 * (2**attempt))

        if data is None:
            logger.error("Finnhub calendar fetch failed after all retries")
            _CIRCUIT_BREAKER[domain] = time.time() + 60.0
            raise ScraperFetchError(f"Finnhub calendar fetch failed after {max_retries} retries: {last_error}")

        events = self._parse_events(data.get("economicCalendar", []))
        logger.info(f"FinnhubCalendarScraper: fetched {len(events)} events ({today} to {end})")
        try:
            from monika.infrastructure.data_ingestion.sources.circuit_breaker import record_feed_heartbeat

            record_feed_heartbeat("finnhub", metadata={"events_count": len(events)})
            record_feed_heartbeat("economic_calendar", metadata={"source": "finnhub", "events_count": len(events)})
        except Exception as hb_err:
            logger.debug(f"Finnhub heartbeat note: {hb_err}")
        return events

    def _parse_events(self, events_raw: list) -> List[CalendarEvent]:
        """Parse raw Finnhub calendar JSON records into CalendarEvent models."""
        events: List[CalendarEvent] = []
        for item in events_raw:
            try:
                unit = (item.get("unit") or "").strip()

                def _fmt(val: Any) -> Optional[str]:
                    if val is None or str(val).strip() in ("", "-", "--", "N/A", "n/a"):
                        return None
                    s = str(val).strip()
                    if unit and not s.endswith(unit):
                        return f"{s}{unit}"
                    return s

                raw_name = str(item.get("event") or "Unknown Event").strip()
                clean_name = PromptInjectionScanner.sanitize_or_block(raw_name, source="finnhub_calendar")
                ev = CalendarEvent(
                    event_name=clean_name,
                    time=item.get("time", ""),
                    currency=COUNTRY_TO_CURRENCY.get(
                        (item.get("country") or "").upper(), (item.get("country") or "").upper() or "USD"
                    ),
                    impact=_IMPACT_MAP.get(str(item.get("impact", "low")).lower(), "Low"),
                    actual=_fmt(item.get("actual")),
                    forecast=_fmt(item.get("estimate")),
                    previous=_fmt(item.get("prev")),
                    country=(item.get("country") or "").upper() or None,
                )
                events.append(ev)
            except Exception as parse_err:
                logger.debug(f"Failed to parse Finnhub event: {parse_err} — item={item}")
                continue
        return events

    async def afetch_today_events(self) -> List[CalendarEvent]:
        """Mengambil berita ekonomi secara non-blocking menggunakan pooled SSRF-safe session."""
        if not self.api_key:
            logger.warning("FINNHUB_API_KEY not set — FinnhubCalendarScraper disabled")
            return []

        if self._in_403_cooldown():
            logger.debug("Finnhub economic calendar in 403 cooldown — skipping request.")
            return []

        today = datetime.now(timezone.utc).date()
        start_date = today - timedelta(days=today.weekday())
        end = start_date + timedelta(days=13)

        domain = "finnhub.io"
        if domain in _CIRCUIT_BREAKER and time.time() < _CIRCUIT_BREAKER[domain]:
            logger.warning(f"Circuit breaker OPEN for {domain}, skipping Finnhub calendar fetch")
            return []

        data = None
        last_error = "unknown error"
        max_retries = 3
        req_timeout = aiohttp.ClientTimeout(total=15)

        for attempt in range(max_retries):
            try:
                session = await HttpClientFactory.get_instance().get_public_session()
                params = {
                    "from": start_date.isoformat(),
                    "to": end.isoformat(),
                    "token": self.api_key,
                }
                async with session.get(self.BASE_URL, params=params, timeout=req_timeout) as resp:
                    if resp.status == 403:
                        self._record_403()
                        logger.info("Finnhub economic calendar returned 403 Forbidden — cooling down for 30m")
                        return []

                    if resp.status == 429:
                        _CIRCUIT_BREAKER[domain] = time.time() + 60.0
                        last_error = "HTTP 429 rate limited"
                        logger.warning(f"Finnhub rate limited (429), circuit breaker set for {domain}")
                        await asyncio.sleep(2.0 * (attempt + 1))
                        continue

                    if resp.status in (500, 502, 503, 504):
                        last_error = f"HTTP {resp.status}"
                        logger.warning(f"Finnhub server error {resp.status}, retry {attempt + 1}/{max_retries}")
                        await asyncio.sleep(1.0 * (2**attempt))
                        continue

                    if resp.status >= 400:
                        raise ScraperFetchError(f"Finnhub async calendar returned HTTP {resp.status}")

                    resp.raise_for_status()
                    data = await resp.json()
                    break
            except ScraperFetchError:
                raise
            except Exception as e:
                last_error = str(e) or type(e).__name__
                logger.warning(f"Finnhub async calendar fetch attempt {attempt + 1}/{max_retries} failed: {last_error}")
                await asyncio.sleep(1.0 * (2**attempt))

        if data is None:
            logger.error("Finnhub async calendar fetch failed after all retries")
            _CIRCUIT_BREAKER[domain] = time.time() + 60.0
            raise ScraperFetchError(f"Finnhub async calendar fetch failed after {max_retries} retries: {last_error}")

        events = self._parse_events(data.get("economicCalendar", []))
        logger.info(f"FinnhubCalendarScraper (async): fetched {len(events)} events ({today} to {end})")
        try:
            from monika.infrastructure.data_ingestion.sources.circuit_breaker import record_feed_heartbeat

            record_feed_heartbeat("finnhub", metadata={"events_count": len(events)})
            record_feed_heartbeat("economic_calendar", metadata={"source": "finnhub", "events_count": len(events)})
        except Exception as hb_err:
            logger.debug(f"Finnhub heartbeat note: {hb_err}")
        return events

    fetch_events = fetch_today_events
    afetch_events = afetch_today_events

    def fetch_earnings_calendar(
        self, symbol: str | None = None, from_date: str | None = None, to_date: str | None = None
    ) -> List[dict]:
        """Fetch corporate earnings calendar from Finnhub."""
        if not self.api_key:
            return []
        safe_url = validate_request_url(self.EARNINGS_URL)
        today = datetime.now(timezone.utc).date()
        from_str = from_date or today.strftime("%Y-%m-%d")
        to_str = to_date or (today + timedelta(days=30)).strftime("%Y-%m-%d")
        params = {"from": from_str, "to": to_str, "token": self.api_key}
        if symbol:
            params["symbol"] = symbol.upper().strip()
        with httpx.Client(timeout=10.0, trust_env=False, follow_redirects=False) as client:
            resp = client.get(safe_url, params=params)
            if resp.status_code >= 400:
                raise ScraperFetchError(f"Finnhub earnings calendar returned HTTP {resp.status_code}")
            data = resp.json()
            return data.get("earningsCalendar", [])

    async def afetch_earnings_calendar(
        self, symbol: str | None = None, from_date: str | None = None, to_date: str | None = None
    ) -> List[dict]:
        """Async fetch corporate earnings calendar from Finnhub."""
        if not self.api_key:
            return []
        today = datetime.now(timezone.utc).date()
        from_str = from_date or today.strftime("%Y-%m-%d")
        to_str = to_date or (today + timedelta(days=30)).strftime("%Y-%m-%d")
        params = {"from": from_str, "to": to_str, "token": self.api_key}
        if symbol:
            params["symbol"] = symbol.upper().strip()
        session = await HttpClientFactory.get_instance().get_public_session()
        async with session.get(self.EARNINGS_URL, params=params, timeout=aiohttp.ClientTimeout(total=10)) as resp:
            if resp.status >= 400:
                raise ScraperFetchError(f"Finnhub async earnings calendar returned HTTP {resp.status}")
            data = await resp.json()
            return data.get("earningsCalendar", [])
