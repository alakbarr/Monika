"""ForexFactory economic calendar and FairEconomy JSON feed scraper."""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
import re
import tempfile
import time
from datetime import datetime, timezone
from typing import Any, List, Optional
from zoneinfo import ZoneInfo

from dateutil import parser as dateutil_parser
import lxml.etree as lxml_etree
import lxml.html as lxml_html

from monika.core.paths import DATA_DIR
from monika.core.security.prompt_injection_scanner import PromptInjectionScanner
from monika.core.security.ssrf_guard import SSRFViolationError, validate_request_url
from monika.core.serialization import fast_json
from monika.infrastructure.data_ingestion.scrapers.base_scraper import BaseScraper
from monika.infrastructure.data_ingestion.scrapers.models import CalendarEvent
from monika.infrastructure.network.http_client_factory import HttpClientFactory, fetch_public_url_sync

logger = logging.getLogger("TradingAgent.ForexFactoryScraper")

_FAIRECONOMY_FEED_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
_MAX_FEED_BYTES = 2 * 1024 * 1024
_DEFAULT_FEED_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
}


def _clean_val(val: Any) -> Optional[str]:
    if val is None:
        return None
    s = str(val).strip()
    if not s or s in ("-", "--", "---", "N/A", "n/a", "ND", "nd"):
        return None
    return s


def _ff_cache_path() -> Path:
    cache_dir = DATA_DIR / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    return cache_dir / "ff_calendar_thisweek.json"


def _write_cache_atomic(cache_path: Path, raw_items: List[dict]) -> None:
    """Persist calendar feed cache via atomic temp file swap."""
    if not raw_items:
        return
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    temp_name: Optional[str] = None
    try:
        with tempfile.NamedTemporaryFile("wb", dir=cache_path.parent, delete=False) as tf:
            tf.write(fast_json.dumps_bytes(raw_items))
            temp_name = tf.name
        os.replace(temp_name, cache_path)
    finally:
        if temp_name and os.path.exists(temp_name):
            try:
                os.unlink(temp_name)
            except OSError:
                logging.getLogger("monika.suppressed").debug("suppressed")


def _read_cache_file(cache_path: Path, max_age_seconds: int) -> Optional[List[dict]]:
    if not cache_path.exists():
        return None
    try:
        age = time.time() - cache_path.stat().st_mtime
        if age > max_age_seconds:
            return None
        cached = fast_json.loads(cache_path.read_bytes())
        if isinstance(cached, list) and cached:
            return cached
    except Exception:
        return None
    return None


def _decode_faireconomy_feed_body(status: int, body: bytes, feed_url: str) -> Optional[List[dict]]:
    if status != 200:
        logger.debug(f"FairEconomy feed HTTP {status} for {feed_url}")
        return None
    if len(body) > _MAX_FEED_BYTES:
        logger.warning(f"FairEconomy feed response exceeded {_MAX_FEED_BYTES} bytes; rejecting.")
        return None
    parsed = fast_json.loads(body)
    return parsed if isinstance(parsed, list) else None


def _fetch_faireconomy_feed_http(feed_url: str, timeout_sec: float = 6.0) -> Optional[List[dict]]:
    """Fetch FairEconomy JSON feed via isolated SSRF-safe HTTP pool."""
    try:
        status, _, body = fetch_public_url_sync(
            feed_url,
            headers=_DEFAULT_FEED_HEADERS,
            max_bytes=_MAX_FEED_BYTES,
            timeout_seconds=timeout_sec,
        )
    except SSRFViolationError:
        raise
    except ValueError as exc:
        logger.warning(f"FairEconomy feed response rejected ({_MAX_FEED_BYTES} bytes cap): {exc}")
        return None
    return _decode_faireconomy_feed_body(status, body, feed_url)


async def _afetch_faireconomy_feed_http(feed_url: str, timeout_sec: float = 6.0) -> Optional[List[dict]]:
    """Async FairEconomy JSON feed fetch via pooled SSRF-safe HttpClientFactory."""
    try:
        status, _, body = await HttpClientFactory.get_instance().fetch_public_url(
            feed_url,
            headers=_DEFAULT_FEED_HEADERS,
            max_bytes=_MAX_FEED_BYTES,
            timeout_seconds=timeout_sec,
        )
    except SSRFViolationError:
        raise
    except ValueError as exc:
        logger.warning(f"FairEconomy async feed response rejected ({_MAX_FEED_BYTES} bytes cap): {exc}")
        return None
    return _decode_faireconomy_feed_body(status, body, feed_url)


def _parse_faireconomy_items(raw_items: List[dict]) -> List[CalendarEvent]:
    """Parse and deduplicate raw FairEconomy feed items with prompt-injection sanitization."""
    eastern_tz = ZoneInfo("America/New_York")
    events: List[CalendarEvent] = []
    seen_keys: set[tuple[str, str, str]] = set()

    for item in raw_items:
        if not isinstance(item, dict):
            continue
        raw_date = str(item.get("date", "") or "")
        try:
            parsed_dt = (
                dateutil_parser.isoparse(raw_date)
                if hasattr(dateutil_parser, "isoparse")
                else dateutil_parser.parse(raw_date)
            )
            if parsed_dt.tzinfo is None:
                parsed_dt = parsed_dt.replace(tzinfo=eastern_tz)
            iso_time = parsed_dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except Exception:
            iso_time = raw_date

        raw_impact = str(item.get("impact", "Low") or "Low").strip().capitalize()
        impact = raw_impact if raw_impact in ("High", "Medium", "Low") else "Low"

        currency = str(item.get("country", "") or "").strip().upper()
        raw_title = str(item.get("title", "") or "").strip()
        title = PromptInjectionScanner.sanitize_or_block(raw_title, source="forexfactory_calendar")

        dedupe_key = (iso_time, currency, title)
        if dedupe_key in seen_keys:
            continue
        seen_keys.add(dedupe_key)

        actual = _clean_val(item.get("actual"))
        forecast = _clean_val(item.get("forecast"))
        previous = _clean_val(item.get("previous"))

        events.append(
            CalendarEvent(
                time=iso_time,
                currency=currency,
                impact=impact,
                event_name=title,
                actual=actual,
                forecast=forecast,
                previous=previous,
                country=currency[:2] if currency else None,
            )
        )
    return events


class ForexFactoryCalendarScraper(BaseScraper):
    def __init__(self, headless=True, profile_name="ff_calendar", lazy=True):
        super().__init__(headless, profile_name, load_mode="eager", no_imgs=True, lazy=lazy)
        self.feed_url = _FAIRECONOMY_FEED_URL
        self.urls = [
            "https://www.forexfactory.com/calendar?week=this",
            "https://www.forexfactory.com/calendar?week=next",
        ]

    def _get_cache_path(self) -> Path:
        return _ff_cache_path()

    def _load_from_cache(self, max_age_seconds: int = 3600) -> Optional[List[dict]]:
        cache_path = self._get_cache_path()
        data = _read_cache_file(cache_path, max_age_seconds)
        if data is not None:
            age = time.time() - cache_path.stat().st_mtime
            logger.info(f"Loaded {len(data)} events from ForexFactory local cache (age: {age / 60:.1f}m)")
            return data
        return None

    def _save_to_cache(self, raw_items: List[dict]) -> None:
        if not raw_items:
            return
        try:
            _write_cache_atomic(self._get_cache_path(), raw_items)
        except Exception as e:
            logger.debug(f"Failed to write ForexFactory cache: {e}")

    def fetch_feed_events(self, max_cache_age: int = 3600, ignore_cache: bool = False) -> List[CalendarEvent]:
        """
        Mengambil peristiwa kalender ekonomi langsung dari feed resmi FairEconomy / ForexFactory JSON.
        Dilengkapi caching lokal atomik (TTL default 1 jam) untuk mencegah 429 Too Many Requests.
        """
        raw_items = None if ignore_cache else self._load_from_cache(max_age_seconds=max_cache_age)

        # 1. Direct bounded HTTP fetch with SSRF validation
        if not raw_items:
            try:
                raw_items = _fetch_faireconomy_feed_http(self.feed_url, timeout_sec=6.0)
                if raw_items:
                    self._save_to_cache(raw_items)
            except Exception as http_err:
                logger.debug(f"Direct HTTP fetch for FairEconomy feed failed: {http_err}")

        # 2. Browser page fallback if HTTP failed (e.g. Cloudflare / 429)
        if not raw_items and hasattr(self, "page") and self.page and not getattr(self, "is_closed", False):
            try:
                page_obj: Any = self.page
                page_obj.get(validate_request_url(self.feed_url), timeout=10)
                raw_text = page_obj.run_js("return document.body.innerText")
                if raw_text and raw_text.strip().startswith("["):
                    raw_items = fast_json.loads(raw_text.strip())
                    self._save_to_cache(raw_items)
            except Exception as browser_err:
                logger.debug(f"Browser fetch for FairEconomy feed failed: {browser_err}")

        # 3. Graceful fallback to stale cache (max 24h) on rate limit
        if not raw_items:
            raw_items = self._load_from_cache(max_age_seconds=86400)
            if raw_items:
                logger.warning(
                    f"ForexFactory feed unavailable — served {len(raw_items)} events from stale cache fallback."
                )

        if not raw_items:
            return []

        events = _parse_faireconomy_items(raw_items)
        logger.info(
            f"ForexFactory (FairEconomy feed): Fetched {len(events)} events (events with actual: {sum(1 for e in events if e.actual)})."
        )
        return events

    fetch_events_from_feed = fetch_feed_events

    def fetch_events(
        self, prefer_feed: bool = True, max_cache_age: int = 3600, ignore_cache: bool = False
    ) -> List[CalendarEvent]:
        if prefer_feed:
            feed_events = self.fetch_feed_events(max_cache_age=max_cache_age, ignore_cache=ignore_cache)
            if feed_events:
                return feed_events

        all_events = []
        for url in self.urls:
            if getattr(self, "is_closed", False):
                break
            logger.info(f"Navigating to ForexFactory: {url}")
            success = self.navigate_with_fallback(url, "css:table.calendar__table", timeout=10)
            if not success or getattr(self, "is_closed", False):
                if not success:
                    logger.warning(f"Failed to load ForexFactory {url} (anti-bot challenge or slow CDN)")
                continue

            if not self.page:
                continue
            page_obj: Any = self.page
            page_obj.wait(2)
            html = page_obj.html or ""
            events = _parse_forexfactory_table_html(
                html,
                url,
                is_closed_fn=lambda: bool(getattr(self, "is_closed", False)),
            )
            all_events.extend(events)

        logger.info(f"ForexFactory: Fetched {len(all_events)} events total.")
        return all_events


def fetch_forexfactory_feed_direct(max_cache_age: int = 3600, ignore_cache: bool = False) -> List[CalendarEvent]:
    """
    Lightweight zero-browser helper to fetch and parse FairEconomy JSON calendar feed.
    Safe for sub-minute background loops without Chromium overhead or port allocation.
    """
    cache_path = _ff_cache_path()
    raw_items: Optional[List[dict]] = None if ignore_cache else _read_cache_file(cache_path, max_cache_age)

    if not raw_items:
        try:
            raw_items = _fetch_faireconomy_feed_http(_FAIRECONOMY_FEED_URL, timeout_sec=5.0)
            if raw_items:
                _write_cache_atomic(cache_path, raw_items)
        except Exception as e:
            logger.debug(f"Direct FairEconomy HTTP fetch failed: {e}")

    if not raw_items:
        raw_items = _read_cache_file(cache_path, 86400)

    if not raw_items:
        return []

    return _parse_faireconomy_items(raw_items)


async def afetch_forexfactory_feed_direct(max_cache_age: int = 3600, ignore_cache: bool = False) -> List[CalendarEvent]:
    """
    Async zero-browser helper fetching FairEconomy JSON feed via pooled HttpClientFactory
    with threaded cache write and PromptInjectionScanner parsing.
    """
    cache_path = _ff_cache_path()
    raw_items: Optional[List[dict]] = None if ignore_cache else _read_cache_file(cache_path, max_cache_age)

    if not raw_items:
        try:
            raw_items = await _afetch_faireconomy_feed_http(_FAIRECONOMY_FEED_URL, timeout_sec=5.0)
            if raw_items:
                await asyncio.to_thread(_write_cache_atomic, cache_path, raw_items)
        except Exception as e:
            logger.debug(f"Direct FairEconomy async HTTP fetch failed: {e}")

    if not raw_items:
        raw_items = _read_cache_file(cache_path, 86400)

    if not raw_items:
        return []

    return await asyncio.to_thread(_parse_faireconomy_items, raw_items)


def _ff_classes(el: lxml_html.HtmlElement) -> set[str]:
    return set((el.get("class") or "").split())


def _ff_text(el: lxml_html.HtmlElement) -> str:
    return "".join(el.itertext()).strip()


def _parse_forexfactory_table_html(
    html: str,
    url: str,
    *,
    is_closed_fn: Any = None,
) -> List[CalendarEvent]:
    """Parse ForexFactory HTML calendar rows using hardened lxml.html."""
    try:
        parser = lxml_html.HTMLParser(no_network=True, collect_ids=False)
        doc = lxml_html.fromstring(html, parser=parser)
        if doc.tag.lower() not in ("html", "body"):
            wrapper = lxml_html.Element("body")
            wrapper.append(doc)
            doc = wrapper
    except lxml_etree.ParserError, ValueError:
        return []

    tables = doc.xpath(".//table[contains(concat(' ', normalize-space(@class), ' '), ' calendar__table ')]")
    if not tables:
        logger.warning(f"No calendar table found on {url}")
        return []

    parsed_events: List[CalendarEvent] = []
    current_time_str = "12:00am"
    current_date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    eastern_tz = ZoneInfo("America/New_York")

    for row in tables[0].xpath(".//tr[contains(concat(' ', normalize-space(@class), ' '), ' calendar__row ')]"):
        if is_closed_fn is not None and is_closed_fn():
            break
        row_classes = _ff_classes(row)
        if "calendar__row--new-day" in row_classes:
            current_time_str = "12:00am"
            date_cells = row.xpath(".//td[contains(concat(' ', normalize-space(@class), ' '), ' calendar__date ')]")
            if date_cells:
                date_spans = date_cells[0].xpath(
                    ".//span[contains(concat(' ', normalize-space(@class), ' '), ' date ')]"
                )
                current_date_str = _ff_text(date_spans[0]) if date_spans else _ff_text(date_cells[0])

        time_cells = row.xpath(".//td[contains(concat(' ', normalize-space(@class), ' '), ' calendar__time ')]")
        if time_cells:
            t_str = _ff_text(time_cells[0])
            if "all day" in t_str.lower() or "day" in t_str.lower():
                current_time_str = "12:00am"
            elif t_str and ("am" in t_str.lower() or "pm" in t_str.lower()):
                current_time_str = t_str

        full_time_str = f"{current_date_str} {current_time_str}".strip()

        currency_cells = row.xpath(".//td[contains(concat(' ', normalize-space(@class), ' '), ' calendar__currency ')]")
        if not currency_cells:
            continue
        currency = _ff_text(currency_cells[0])

        impact = "Low"
        impact_cells = row.xpath(".//td[contains(concat(' ', normalize-space(@class), ' '), ' calendar__impact ')]")
        if impact_cells:
            spans = impact_cells[0].xpath(".//span")
            if spans:
                cls = _ff_classes(spans[0])
                if "icon--ff-impact-red" in cls:
                    impact = "High"
                elif "icon--ff-impact-ora" in cls:
                    impact = "Medium"
                elif "icon--ff-impact-yel" in cls:
                    impact = "Low"

        event_cells = row.xpath(".//td[contains(concat(' ', normalize-space(@class), ' '), ' calendar__event ')]")
        if not event_cells:
            continue
        event_name = PromptInjectionScanner.sanitize_or_block(
            _ff_text(event_cells[0]),
            source="forexfactory_calendar",
        )

        actual_cells = row.xpath(".//td[contains(concat(' ', normalize-space(@class), ' '), ' calendar__actual ')]")
        actual = _clean_val(_ff_text(actual_cells[0])) if actual_cells else None

        forecast_cells = row.xpath(".//td[contains(concat(' ', normalize-space(@class), ' '), ' calendar__forecast ')]")
        forecast = _clean_val(_ff_text(forecast_cells[0])) if forecast_cells else None

        previous_cells = row.xpath(".//td[contains(concat(' ', normalize-space(@class), ' '), ' calendar__previous ')]")
        previous = _clean_val(_ff_text(previous_cells[0])) if previous_cells else None

        try:
            now_ny = datetime.now(eastern_tz)
            default_dt = datetime(now_ny.year, 1, 1, 0, 0, 0)
            parsed_dt = dateutil_parser.parse(full_time_str, default=default_dt)
            if now_ny.month == 12 and parsed_dt.month == 1:
                parsed_dt = parsed_dt.replace(year=now_ny.year + 1)
            elif now_ny.month == 1 and parsed_dt.month == 12:
                parsed_dt = parsed_dt.replace(year=now_ny.year - 1)
            if parsed_dt.tzinfo is None:
                parsed_dt = parsed_dt.replace(tzinfo=eastern_tz)
            iso_utc_time = parsed_dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except Exception:
            if current_date_str:
                now_utc = datetime.now(timezone.utc)
                try:
                    if re.match(r"^\d{4}-\d{2}-\d{2}", current_date_str):
                        iso_utc_time = f"{current_date_str[:10]}T00:00:00Z"
                    else:
                        date_with_year = (
                            current_date_str
                            if str(now_utc.year) in current_date_str
                            else f"{current_date_str} {now_utc.year}"
                        )
                        parsed_fallback = dateutil_parser.parse(date_with_year, default=now_utc)
                        iso_utc_time = parsed_fallback.replace(hour=0, minute=0, second=0, microsecond=0).strftime(
                            "%Y-%m-%dT%H:%M:%SZ"
                        )
                except Exception:
                    iso_utc_time = (
                        f"{current_date_str[:10]}T00:00:00Z"
                        if re.match(r"^\d{4}-\d{2}-\d{2}", current_date_str)
                        else now_utc.strftime("%Y-%m-%dT00:00:00Z")
                    )
            else:
                continue

        parsed_events.append(
            CalendarEvent(
                time=iso_utc_time,
                currency=currency,
                impact=impact,
                event_name=event_name,
                actual=actual if actual else None,
                forecast=forecast if forecast else None,
                previous=previous if previous else None,
            )
        )
    return parsed_events
