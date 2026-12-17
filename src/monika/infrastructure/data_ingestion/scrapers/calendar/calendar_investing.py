# ==============================================================================
# File: scrapers/calendar/calendar_investing.py
# ==============================================================================

from __future__ import annotations

import asyncio
from dataclasses import asdict
from datetime import datetime, timezone
import logging
from pathlib import Path
import re
import threading
import time
from typing import Any, Dict, List, Literal, Optional, Tuple

import lxml.etree as lxml_etree
import lxml.html as lxml_html

from monika.core.paths import get_data_dir
from monika.core.security.prompt_injection_scanner import PromptInjectionScanner
from monika.core.serialization import fast_json
from monika.infrastructure.browser.playwright_controller import (
    SCRAPER_BLOCK_TYPES,
    _guarded_context_route,
    get_playwright_browser_controller,
)
from monika.infrastructure.browser.stealth_helpers import (
    STEALTH_INIT_SCRIPT,
    build_stealth_context_kwargs,
    prune_browser_profile_caches,
    run_coro_sync,
)
from monika.infrastructure.data_ingestion.scrapers.models import CalendarEvent

logger = logging.getLogger("TradingAgent.InvestingScraper")

_TABLE_WAIT_SELECTOR = (
    'table#economicCalendarData, table[class*="datatable"], table[class*="genTbl"], [data-test="calendar-table"], table'
)
_MONTH_RE = re.compile(r"\s*\((Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec|Q\d|H\d)\)", re.IGNORECASE)
_COUNTRY_TO_CURRENCY: dict[str, str] = {
    "US": "USD",
    "EU": "EUR",
    "EZ": "EUR",
    "DE": "EUR",
    "FR": "EUR",
    "IT": "EUR",
    "ES": "EUR",
    "GB": "GBP",
    "UK": "GBP",
    "JP": "JPY",
    "AUD": "AUD",
    "CA": "CAD",
    "CH": "CHF",
    "NZ": "NZD",
    "CN": "CNY",
}


class _DynamicInvestingCacheFile:
    """Resolve Investing.com disk cache dynamically under get_data_dir()."""

    def __get__(self, obj: Any, owner: Any = None) -> Path:
        return get_data_dir() / "cache" / "investing_calendar.json"


class InvestingCalendarScraper:
    """Stealth Playwright Investing.com economic calendar scraper with shared 15m cache & FF fallback."""

    CACHE_TTL_SECONDS: float = 900.0
    CACHE_FILE: Any = _DynamicInvestingCacheFile()
    _SHARED_CACHE: Dict[Tuple[bool, str], Tuple[float, List[CalendarEvent]]] = {}
    _CACHE_LOCK = threading.Lock()

    def __init__(
        self,
        headless: bool = True,
        profile_name: Optional[str] = "investing_calendar",
        lazy_browser: bool = True,
    ):
        self.headless = headless
        self.profile_name = profile_name
        self.lazy_browser = lazy_browser
        self.target_url = "https://www.investing.com/economic-calendar/"
        self.is_closed = False
        self.browser_pid: Optional[int] = None
        self._cache = self._SHARED_CACHE

    def __enter__(self) -> InvestingCalendarScraper:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def close(self) -> None:
        self.is_closed = True

    @classmethod
    def cleanup_profile_cache_bloat(cls, profile_name: Optional[str] = "investing_calendar") -> int:
        """Prune disposable legacy browser profile caches if cumulative size exceeds 100 MB."""
        if not profile_name:
            return 0
        return prune_browser_profile_caches(max_cache_size_mb=100.0, profile_name=profile_name)

    @classmethod
    def clear_cache(cls) -> None:
        """Clear both in-memory and on-disk calendar caches."""
        with cls._CACHE_LOCK:
            cls._SHARED_CACHE.clear()
            if cls.CACHE_FILE.exists():
                try:
                    cls.CACHE_FILE.unlink(missing_ok=True)
                except Exception as exc:
                    logger.debug("Failed clearing Investing cache file: %s", exc)

    @classmethod
    def get_cached_events(
        cls, fast_mode: bool = False, time_filter: Optional[str] = None
    ) -> Optional[List[CalendarEvent]]:
        """Read fresh (<15m) calendar events from memory or disk cache without launching Chromium."""
        cache_key = (fast_mode, str(time_filter).lower() if time_filter else "default")
        now_ts = time.time()

        with cls._CACHE_LOCK:
            if cache_key in cls._SHARED_CACHE:
                cache_time, cached_events = cls._SHARED_CACHE[cache_key]
                if now_ts - cache_time < cls.CACHE_TTL_SECONDS and cached_events:
                    return list(cached_events)

            if cls.CACHE_FILE.exists():
                try:
                    mtime = cls.CACHE_FILE.stat().st_mtime
                    if now_ts - mtime < cls.CACHE_TTL_SECONDS:
                        data = fast_json.loads(cls.CACHE_FILE.read_bytes())
                        key_str = f"{fast_mode}_{str(time_filter).lower() if time_filter else 'default'}"
                        if key_str in data:
                            events = [CalendarEvent(**item) for item in data[key_str]]
                            if events:
                                cls._SHARED_CACHE[cache_key] = (mtime, events)
                                return list(events)
                except Exception as e:
                    logger.debug(f"[InvestingCalendarScraper] Disk cache read note: {e}")

        return None

    @classmethod
    def save_cached_events(cls, fast_mode: bool, time_filter: Optional[str], events: List[CalendarEvent]) -> None:
        """Atomically persist calendar events to memory and disk cache."""
        if not events:
            return
        cache_key = (fast_mode, str(time_filter).lower() if time_filter else "default")
        key_str = f"{fast_mode}_{str(time_filter).lower() if time_filter else 'default'}"
        now_ts = time.time()

        with cls._CACHE_LOCK:
            cls._SHARED_CACHE[cache_key] = (now_ts, list(events))
            try:
                cls.CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
                existing: dict[str, Any] = {}
                if cls.CACHE_FILE.exists():
                    try:
                        existing = fast_json.loads(cls.CACHE_FILE.read_bytes())
                    except Exception:
                        existing = {}
                existing[key_str] = [asdict(e) for e in events]
                tmp_path = cls.CACHE_FILE.with_suffix(".tmp")
                tmp_path.write_bytes(fast_json.dumps_bytes(existing))
                tmp_path.replace(cls.CACHE_FILE)
            except Exception as e:
                logger.debug(f"[InvestingCalendarScraper] Disk cache write note: {e}")

    async def _apply_time_filter_playwright(self, page: Any, time_filter: str) -> bool:
        """Click Investing.com time-filter tab cleanly via Playwright locators."""
        tab_selectors = {
            "today": ('button:has-text("Today")', "#timeFrame_today"),
            "this week": ('button:has-text("This Week")', 'button:has-text("This week")', "#timeFrame_thisWeek"),
            "next week": ('button:has-text("Next Week")', 'button:has-text("Next week")', "#timeFrame_nextWeek"),
            "yesterday": ('button:has-text("Yesterday")', "#timeFrame_yesterday"),
            "tomorrow": ('button:has-text("Tomorrow")', "#timeFrame_tomorrow"),
        }
        for sel in tab_selectors.get(time_filter.lower(), ()):
            try:
                loc = page.locator(sel)
                target = getattr(loc, "first", loc)
                if await target.count() > 0:
                    await target.click(timeout=3000)
                    await asyncio.sleep(0.75)
                    return True
            except Exception as exc:
                logger.debug("Investing filter click skipped: %s", exc)
        return False

    async def _extract_calendar_table_html(self, page: Any) -> str:
        """Extract calendar table HTML from Playwright page cleanly."""
        selectors = (
            'table[class*="datatable"], table#economicCalendarData, table[class*="genTbl"]',
            '[data-test="calendar-table"]',
            ".economic-calendar",
            "table",
        )
        for sel in selectors:
            try:
                loc = page.locator(sel)
                target = getattr(loc, "first", loc)
                if await target.count() > 0:
                    html = await target.inner_html(timeout=3000)
                    if html:
                        return str(html)
            except Exception as exc:
                logger.debug("Investing calendar table selector read skipped: %s", exc)
        if hasattr(page, "content"):
            return str((await page.content()) or "")
        return ""

    async def afetch_events(
        self,
        fast_mode: bool = False,
        time_filter: Optional[str] = None,
        force_refresh: bool = False,
        *,
        priority: Literal["release_critical", "normal"] = "normal",
    ) -> List[CalendarEvent]:
        """Fetch Investing.com economic calendar via consolidated stealth Playwright with FF failover."""
        if not force_refresh:
            cached_events = self.get_cached_events(fast_mode=fast_mode, time_filter=time_filter)
            if cached_events:
                logger.info(
                    f"Returning {len(cached_events)} Investing.com calendar events from cache "
                    f"(fast_mode={fast_mode}, filter={time_filter or 'default'})"
                )
                return cached_events

        if getattr(self, "is_closed", False):
            return await self._afallback_forexfactory()

        all_events_dict: Dict[str, CalendarEvent] = {}
        try:
            controller = get_playwright_browser_controller()
            async with controller.acquire_browser(priority=priority) as browser:
                context = await browser.new_context(**build_stealth_context_kwargs())
                try:
                    if hasattr(context, "add_init_script"):
                        await context.add_init_script(STEALTH_INIT_SCRIPT)
                    if hasattr(context, "route"):

                        async def _route_handler(route: Any) -> None:
                            await _guarded_context_route(route, SCRAPER_BLOCK_TYPES, block_telemetry=True)

                        await context.route("**/*", _route_handler)

                    page = await context.new_page()
                    if hasattr(page, "set_viewport_size"):
                        await page.set_viewport_size({"width": 1920, "height": 1080})

                    logger.info(f"Navigating to Investing.com via Playwright: {self.target_url}")
                    await page.goto(self.target_url, wait_until="domcontentloaded", timeout=20000)
                    try:
                        await page.wait_for_selector(_TABLE_WAIT_SELECTOR, timeout=15000)
                    except Exception as wait_err:
                        logger.warning(f"Calendar table selector wait timed out on {self.target_url}: {wait_err}")

                    try:
                        popup = page.locator('[data-test="sign-up-dialog-close-button"]')
                        target_pop = getattr(popup, "first", popup)
                        if await target_pop.count() > 0:
                            await target_pop.click(timeout=1500)
                    except Exception as exc:
                        logger.debug("Investing popup dismissal skipped: %s", exc)

                    browser_tz: Optional[str] = None
                    if hasattr(page, "evaluate"):
                        try:
                            tz_res = await page.evaluate("() => Intl.DateTimeFormat().resolvedOptions().timeZone")
                            if isinstance(tz_res, str) and tz_res.strip():
                                browser_tz = tz_res.strip()
                        except Exception as exc:
                            logger.debug("Investing browser timezone probe skipped: %s", exc)

                    if fast_mode:
                        table_html = await self._extract_calendar_table_html(page)
                        events = await asyncio.to_thread(
                            self._parse_table_html, table_html, all_events_dict, browser_tz
                        )
                        if events:
                            self.save_cached_events(fast_mode=fast_mode, time_filter=time_filter, events=events)
                            return events
                        return await self._afallback_forexfactory()

                    time_filters = [time_filter] if time_filter else ["This Week", "Next Week"]
                    for filter_label in time_filters:
                        if getattr(self, "is_closed", False):
                            break
                        if not await self._apply_time_filter_playwright(page, filter_label):
                            logger.warning(f"Failed to apply time filter: {filter_label}")
                        table_html = await self._extract_calendar_table_html(page)
                        if table_html:
                            await asyncio.to_thread(self._parse_table_html, table_html, all_events_dict, browser_tz)

                    res = list(all_events_dict.values())
                    if res:
                        self.save_cached_events(fast_mode=fast_mode, time_filter=time_filter, events=res)
                        return res
                    return await self._afallback_forexfactory()
                finally:
                    try:
                        await context.close()
                    except Exception as close_err:
                        logger.debug(f"[InvestingCalendarScraper] Context close note: {close_err}")
        except asyncio.CancelledError:
            raise
        except Exception as err:
            logger.warning(f"Investing.com Playwright scrape failed ({err}); falling back to ForexFactory feed.")
            return await self._afallback_forexfactory()

    def fetch_events(
        self, fast_mode: bool = False, time_filter: Optional[str] = None, force_refresh: bool = False
    ) -> List[CalendarEvent]:
        return run_coro_sync(
            lambda: self.afetch_events(fast_mode=fast_mode, time_filter=time_filter, force_refresh=force_refresh)
        )

    async def _afallback_forexfactory(self) -> List[CalendarEvent]:
        """Async secondary failover via FairEconomy / ForexFactory JSON feed."""
        try:
            from monika.infrastructure.data_ingestion.scrapers.calendar.calendar_forexfactory import (
                afetch_forexfactory_feed_direct,
            )

            events = await afetch_forexfactory_feed_direct()
            if events:
                logger.info(f"Failover successful: retrieved {len(events)} events from ForexFactory JSON backup feed.")
                return events
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f"Secondary ForexFactory calendar direct failover error: {e}")
        return []

    def _fallback_forexfactory(self) -> List[CalendarEvent]:
        return run_coro_sync(self._afallback_forexfactory)

    def _parse_table_html(
        self,
        table_html_or_doc: Any,
        all_events_dict: dict[str, CalendarEvent],
        browser_tz_str: Optional[str] = None,
    ) -> List[CalendarEvent]:
        if isinstance(table_html_or_doc, lxml_html.HtmlElement):
            doc = table_html_or_doc
        else:
            raw_html = str(table_html_or_doc or "").strip()
            if not raw_html:
                return list(all_events_dict.values())
            wrapped = raw_html if "<table" in raw_html.lower() else f"<table>{raw_html}</table>"
            try:
                parser = lxml_html.HTMLParser(no_network=True, collect_ids=False)
                doc = lxml_html.fromstring(wrapped, parser=parser)
            except lxml_etree.ParserError, ValueError:
                return list(all_events_dict.values())

        current_date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        src_tz = datetime.now(timezone.utc).astimezone().tzinfo
        if browser_tz_str:
            try:
                from zoneinfo import ZoneInfo

                src_tz = ZoneInfo(browser_tz_str)
            except Exception as exc:
                logger.debug("Invalid Investing browser timezone %r: %s", browser_tz_str, exc)

        def _cell_text(el: lxml_html.HtmlElement) -> str:
            return "".join(el.itertext()).strip()

        for row in doc.xpath(".//tr"):
            day_matches = row.xpath(
                ".//td[contains(concat(' ', normalize-space(@class), ' '), ' theDay ')] "
                "| .//th[contains(concat(' ', normalize-space(@class), ' '), ' theDay ')]"
            )
            day_cell = day_matches[0] if day_matches else None
            row_tds = row.xpath(".//td")
            if day_cell is None and len(row_tds) == 1 and row_tds[0].get("colspan") is not None:
                day_cell = row_tds[0]

            if day_cell is not None:
                raw_date_text = _cell_text(day_cell)
                try:
                    from dateutil import parser as dateutil_parser

                    now_utc = datetime.now(timezone.utc)
                    parsed_dt = dateutil_parser.parse(
                        raw_date_text, fuzzy=True, default=datetime(now_utc.year, 1, 1, tzinfo=timezone.utc)
                    )
                    if now_utc.month == 12 and parsed_dt.month == 1:
                        parsed_dt = parsed_dt.replace(year=now_utc.year + 1)
                    elif now_utc.month == 1 and parsed_dt.month == 12:
                        parsed_dt = parsed_dt.replace(year=now_utc.year - 1)
                    current_date_str = parsed_dt.strftime("%Y-%m-%d")
                except Exception as exc:
                    logger.debug("[InvestingCalendar] Date header parse skipped (%s): %s", raw_date_text, exc)
                continue

            if len(row_tds) < 8:
                continue

            time_str = _cell_text(row_tds[1])
            country_code = _cell_text(row_tds[2]).upper()
            currency = _COUNTRY_TO_CURRENCY.get(country_code, country_code)

            raw_title = " ".join(" ".join(chunk.split()) for chunk in row_tds[3].itertext() if chunk.strip())
            clean_title = re.split(r"Act:|Cons:|Prev\.:", raw_title)[0].strip()
            clean_title = _MONTH_RE.sub("", clean_title).strip()
            clean_title = PromptInjectionScanner.sanitize_or_block(clean_title, source="investing_calendar")

            impact_html = str(lxml_html.tostring(row_tds[4], encoding="unicode")).lower()
            if "holiday" in impact_html or "holiday" in clean_title.lower():
                impact = "Low"
            else:
                muted_stars = impact_html.count("opacity-20")
                if muted_stars == 0:
                    impact = "High"
                elif muted_stars == 1:
                    impact = "Medium"
                else:
                    impact = "Low"

            actual = _cell_text(row_tds[5])
            forecast = _cell_text(row_tds[6])
            previous = _cell_text(row_tds[7])

            if "TIME" in time_str.upper() and "CUR" in currency.upper():
                continue

            actual_val = actual if actual and actual not in ["", "-", "--"] else None
            forecast_val = forecast if forecast and forecast not in ["", "-", "--"] else None
            previous_val = previous if previous and previous not in ["", "-", "--"] else None

            if time_str and len(time_str) <= 5 and ":" in time_str:
                try:
                    local_dt = datetime.strptime(f"{current_date_str} {time_str}", "%Y-%m-%d %H:%M").replace(
                        tzinfo=src_tz
                    )
                    full_time_str = local_dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                except Exception:
                    full_time_str = f"{current_date_str} {time_str}"
            else:
                full_time_str = f"{current_date_str} {time_str}" if time_str else current_date_str

            event_hash = f"{full_time_str}_{currency}_{clean_title}"
            all_events_dict[event_hash] = CalendarEvent(
                time=full_time_str,
                currency=currency,
                impact=impact,
                event_name=clean_title,
                actual=actual_val,
                forecast=forecast_val,
                previous=previous_val,
                country=country_code,
            )

        return list(all_events_dict.values())
