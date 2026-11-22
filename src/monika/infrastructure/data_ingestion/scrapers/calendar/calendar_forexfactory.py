"""ForexFactory economic calendar and FairEconomy JSON feed scraper."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import re
import tempfile
import time
from datetime import datetime, timezone
from typing import Any, List, Optional
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
from dateutil import parser as dateutil_parser
import httpx

from monika.core.paths import DATA_DIR
from monika.core.security.prompt_injection_scanner import PromptInjectionScanner
from monika.core.security.ssrf_guard import validate_request_url
from monika.infrastructure.data_ingestion.scrapers.base_scraper import BaseScraper
from monika.infrastructure.data_ingestion.scrapers.models import CalendarEvent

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
        with tempfile.NamedTemporaryFile("w", dir=cache_path.parent, delete=False, encoding="utf-8") as tf:
            json.dump(raw_items, tf)
            temp_name = tf.name
        os.replace(temp_name, cache_path)
    finally:
        if temp_name and os.path.exists(temp_name):
            try:
                os.unlink(temp_name)
            except OSError:
                logging.getLogger("monika.suppressed").debug("suppressed")


def _fetch_faireconomy_feed_http(feed_url: str, timeout_sec: float = 6.0) -> Optional[List[dict]]:
    """Fetch FairEconomy JSON feed using SSRF validation and bounded httpx Client."""
    safe_url = validate_request_url(feed_url)
    with httpx.Client(timeout=timeout_sec, trust_env=False, follow_redirects=False) as client:
        resp = client.get(safe_url, headers=_DEFAULT_FEED_HEADERS)
        if resp.status_code != 200:
            logger.debug(f"FairEconomy feed HTTP {resp.status_code} for {safe_url}")
            return None
        raw_bytes = resp.content
        if len(raw_bytes) > _MAX_FEED_BYTES:
            logger.warning(f"FairEconomy feed response exceeded {_MAX_FEED_BYTES} bytes; rejecting.")
            return None
        parsed = json.loads(raw_bytes.decode("utf-8"))
        return parsed if isinstance(parsed, list) else None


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
        if not cache_path.exists():
            return None
        try:
            mtime = cache_path.stat().st_mtime
            age = time.time() - mtime
            if age > max_age_seconds:
                logger.debug(f"ForexFactory cache is stale ({age:.0f}s > {max_age_seconds}s)")
                return None
            with open(cache_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list) and data:
                    logger.info(f"Loaded {len(data)} events from ForexFactory local cache (age: {age / 60:.1f}m)")
                    return data
        except Exception as e:
            logger.debug(f"Failed to read ForexFactory cache: {e}")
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
                    parsed = json.loads(raw_text.strip())
                    if isinstance(parsed, list):
                        raw_items = parsed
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
            html = page_obj.html
            soup = BeautifulSoup(html, "html.parser")

            table = soup.find("table", class_="calendar__table")
            if not table:
                logger.warning(f"No calendar table found on {url}")
                continue

            current_time_str = "12:00am"
            current_date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            for row in table.find_all("tr", class_="calendar__row"):
                if getattr(self, "is_closed", False):
                    break
                row_classes = row.get("class")
                row_class_list = (
                    row_classes
                    if isinstance(row_classes, list)
                    else [row_classes]
                    if isinstance(row_classes, str)
                    else []
                )
                if "calendar__row--new-day" in row_class_list:
                    current_time_str = "12:00am"
                    td_date = row.find("td", class_="calendar__date")
                    if td_date:
                        date_span = td_date.find("span", class_="date")
                        if date_span:
                            current_date_str = date_span.get_text(strip=True)
                        else:
                            current_date_str = td_date.get_text(strip=True)

                td_time = row.find("td", class_="calendar__time")
                if td_time:
                    t_str = td_time.get_text(strip=True)
                    if "all day" in t_str.lower() or "day" in t_str.lower():
                        current_time_str = "12:00am"
                    elif t_str and ("am" in t_str.lower() or "pm" in t_str.lower()):
                        current_time_str = t_str

                full_time_str = f"{current_date_str} {current_time_str}".strip()

                td_currency = row.find("td", class_="calendar__currency")
                if not td_currency:
                    continue
                currency = td_currency.get_text(strip=True)

                td_impact = row.find("td", class_="calendar__impact")
                impact = "Low"
                if td_impact:
                    span = td_impact.find("span")
                    if span:
                        cls_attr = span.get("class")
                        cls = (
                            cls_attr if isinstance(cls_attr, list) else [cls_attr] if isinstance(cls_attr, str) else []
                        )
                        if "icon--ff-impact-red" in cls:
                            impact = "High"
                        elif "icon--ff-impact-ora" in cls:
                            impact = "Medium"
                        elif "icon--ff-impact-yel" in cls:
                            impact = "Low"

                td_event = row.find("td", class_="calendar__event")
                if not td_event:
                    continue
                event_name = PromptInjectionScanner.sanitize_or_block(
                    td_event.get_text(strip=True),
                    source="forexfactory_calendar",
                )

                td_actual = row.find("td", class_="calendar__actual")
                actual = _clean_val(td_actual.get_text(strip=True)) if td_actual else None

                td_forecast = row.find("td", class_="calendar__forecast")
                forecast = _clean_val(td_forecast.get_text(strip=True)) if td_forecast else None

                td_previous = row.find("td", class_="calendar__previous")
                previous = _clean_val(td_previous.get_text(strip=True)) if td_previous else None

                eastern_tz = ZoneInfo("America/New_York")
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
                                iso_utc_time = parsed_fallback.replace(
                                    hour=0, minute=0, second=0, microsecond=0
                                ).strftime("%Y-%m-%dT00:00:00Z")
                        except Exception:
                            iso_utc_time = (
                                f"{current_date_str[:10]}T00:00:00Z"
                                if re.match(r"^\d{4}-\d{2}-\d{2}", current_date_str)
                                else now_utc.strftime("%Y-%m-%dT00:00:00Z")
                            )
                    else:
                        continue

                all_events.append(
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

        logger.info(f"ForexFactory: Fetched {len(all_events)} events total.")
        return all_events


def fetch_forexfactory_feed_direct(max_cache_age: int = 3600, ignore_cache: bool = False) -> List[CalendarEvent]:
    """
    Lightweight zero-browser helper to fetch and parse FairEconomy JSON calendar feed.
    Safe for sub-minute background loops without Chromium overhead or port allocation.
    """
    cache_path = _ff_cache_path()
    raw_items: Optional[List[dict]] = None

    if not ignore_cache and cache_path.exists():
        try:
            age = time.time() - cache_path.stat().st_mtime
            if age <= max_cache_age:
                with open(cache_path, "r", encoding="utf-8") as f:
                    cached = json.load(f)
                    if isinstance(cached, list) and cached:
                        raw_items = cached
        except Exception:
            raw_items = None

    if not raw_items:
        try:
            raw_items = _fetch_faireconomy_feed_http(_FAIRECONOMY_FEED_URL, timeout_sec=5.0)
            if raw_items:
                _write_cache_atomic(cache_path, raw_items)
        except Exception as e:
            logger.debug(f"Direct FairEconomy HTTP fetch failed: {e}")

    if not raw_items and cache_path.exists():
        try:
            age = time.time() - cache_path.stat().st_mtime
            if age <= 86400:
                with open(cache_path, "r", encoding="utf-8") as f:
                    cached = json.load(f)
                    if isinstance(cached, list) and cached:
                        raw_items = cached
        except Exception:
            raw_items = None

    if not raw_items:
        return []

    return _parse_faireconomy_items(raw_items)
