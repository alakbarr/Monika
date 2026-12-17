# ==============================================================================
# File: scheduler/active_calendar_poller.py
# ==============================================================================

import asyncio
import inspect
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, AsyncContextManager, Optional

import monika.core.primitives.clock as clock
from monika.domain.ports.scheduler_ingestion_port import SchedulerIngestionPort
from monika.domain.ports.scheduler_market_store_port import SchedulerMarketStorePort

logger = logging.getLogger("TradingAgent.CalendarPoller")


def _market_store() -> SchedulerMarketStorePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("scheduler_market_store", SchedulerMarketStorePort)


def _ingestion_port() -> SchedulerIngestionPort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("scheduler_ingestion_port", SchedulerIngestionPort)


def get_session(*, read_only: bool = False, deferred: bool = False) -> AsyncContextManager[Any]:
    """Open a managed persistence transaction via SchedulerMarketStorePort."""
    if deferred:
        return _market_store().open_deferred_tx()
    return _market_store().open_tx(read_only=read_only)


def InvestingCalendarScraper(
    *, headless: bool = True, profile_name: Optional[str] = None, lazy_browser: bool = True
) -> Any:
    """Construct an Investing calendar scraper via SchedulerIngestionPort."""
    return _ingestion_port().create_calendar_scraper(
        "investing",
        headless=headless,
        lazy_browser=lazy_browser,
        profile_name=profile_name,
    )


class ActiveCalendarPoller:
    def __init__(self, settings: dict):
        self.settings = settings
        self.running = False
        self._stop_event = asyncio.Event()
        self.poll_interval = 15  # seconds
        self.active_polling_tasks = set()
        self._completed_poll_times: dict[datetime, float] = {}
        self._background_tasks: set[asyncio.Task] = set()
        self._news_watcher: Optional[Any] = None
        self._post_release_analyzer: Optional[Any] = None

    async def _compute_next_sleep_seconds(self) -> float:
        now = datetime.now(timezone.utc)
        try:
            async with get_session(read_only=True) as session:
                next_event = await _market_store().get_next_high_impact_calendar_time(
                    now=now, lookback_seconds=600.0, tx=session
                )
        except Exception as exc:
            logger.debug(f"[ActiveCalendarPoller] Dynamic sleep lookup skipped: {exc}")
            return 30.0
        if next_event is None:
            return 900.0
        if next_event.tzinfo is None:
            next_event = next_event.replace(tzinfo=timezone.utc)
        delta = (next_event - now).total_seconds()
        if delta <= 900.0:
            return 30.0
        return min(delta - 60.0, 900.0)

    async def start(self):
        self.running = True
        self._stop_event.clear()
        logger.info("ActiveCalendarPoller started. Monitoring schedule dynamically.")
        try:
            await self.ensure_calendar_freshness()
        except Exception as e:
            logger.warning(f"[ActiveCalendarPoller] Startup freshness check non-fatal: {e}")

        while self.running:
            try:
                await self._check_schedule()
            except Exception as e:
                logger.error(f"Error checking schedule: {e}")

            sleep_seconds = await self._compute_next_sleep_seconds()
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=sleep_seconds)
                break
            except asyncio.TimeoutError:
                logger.debug("ActiveCalendarPoller %ss sleep elapsed.", sleep_seconds)
            except asyncio.CancelledError:
                break

    def stop(self):
        self.running = False
        self._stop_event.set()
        logger.info("ActiveCalendarPoller stopped.")

    async def _check_schedule(self):
        now = datetime.now(timezone.utc)
        # Standby 15 seconds before scheduled event_time to eliminate latency
        target_time = now + timedelta(seconds=15)
        # Don't poll for events older than 10 minutes (safety boundary)
        max_time = now - timedelta(minutes=10)

        async with get_session(read_only=True) as session:
            pending_events = await _market_store().list_pending_high_impact_calendar(
                min_time=max_time,
                max_time=target_time,
                tx=session,
            )

            if pending_events:
                # Filter non-data events (speeches, meetings, etc.)
                valid_events = []
                skip_keywords = [
                    "speech",
                    "speak",
                    "speaks",
                    "meet",
                    "meeting",
                    "report",
                    "press conference",
                    "testimony",
                    "member",
                    "auction",
                ]
                for e in pending_events:
                    name_lower = e.event_name.lower()
                    if any(k in name_lower for k in skip_keywords):
                        continue
                    if not e.forecast and not e.previous:
                        continue
                    valid_events.append(e)

                # Prune completed slots older than 15 minutes so each release window is polled at most once
                now_mono = time.monotonic()
                self._completed_poll_times = {
                    ts: done_at for ts, done_at in self._completed_poll_times.items() if (now_mono - done_at) < 900.0
                }

                # Group by exact time to bundle multiple concurrent releases
                times = set([e.event_time for e in valid_events if e.event_time])
                for t in times:
                    if t not in self.active_polling_tasks and t not in self._completed_poll_times:
                        self.active_polling_tasks.add(t)
                        task = asyncio.create_task(self._poll_for_events(t))
                        self._background_tasks.add(task)
                        task.add_done_callback(self._background_tasks.discard)

    async def _poll_for_events(self, event_time: datetime):
        logger.info(f"Starting active polling for high-impact events scheduled at {event_time}")
        try:
            now = datetime.now(timezone.utc)
            # If event is in near future (pre-fetch standby), sleep until event time
            if event_time > now:
                await asyncio.sleep((event_time - now).total_seconds())

            # Aggressive polling window: 4 minutes from event release time
            end_time = datetime.now(timezone.utc) + timedelta(minutes=4)

            async with get_session(read_only=True) as session:
                db_events = await _market_store().list_high_impact_calendar_at(
                    event_time=event_time,
                    tx=session,
                )
                event_targets = [(e.id, e.event_name) for e in db_events if e.actual is None]

            if not event_targets:
                return

            target_names = [name for _, name in event_targets]
            captured_data: list[dict[str, Any]] = []
            ingestion = _ingestion_port()
            store = _market_store()

            try:
                while datetime.now(timezone.utc) < end_time and self.running:
                    # 1. Tier 1: Fast direct HTTP feed (<300ms, zero browser overhead)
                    try:
                        fresh_ff: list[Any] = await asyncio.to_thread(
                            ingestion.fetch_forexfactory_direct,
                            max_cache_age=10,
                            ignore_cache=True,
                        )
                        if fresh_ff:
                            matched_ff = []
                            for event_id, name in list(event_targets):
                                if name in target_names:
                                    for fresh in fresh_ff:
                                        if (
                                            fresh.event_name == name
                                            or name.lower() in fresh.event_name.lower()
                                            or fresh.event_name.lower() in name.lower()
                                        ) and fresh.actual:
                                            matched_ff.append((event_id, fresh.actual, fresh.forecast, fresh.previous))
                                            target_names.remove(name)
                                            break

                            if matched_ff:
                                async with get_session() as session:
                                    captured_data.extend(
                                        await store.update_calendar_actuals(updates=matched_ff, tx=session)
                                    )

                            if not target_names:
                                break
                    except Exception as ff_err:
                        logger.debug(f"Direct feed check error: {ff_err}")

                    # 2. Tier 2: Fallback to Playwright Investing scraper with release_critical priority
                    if target_names and datetime.now(timezone.utc) < end_time and self.running:
                        try:
                            s = InvestingCalendarScraper(
                                headless=True,
                                profile_name="active_calendar_poller",
                                lazy_browser=True,
                            )
                            try:
                                async_fn = getattr(s, "afetch_events", None)
                                if inspect.iscoroutinefunction(async_fn):
                                    fresh_data = await async_fn(True, priority="release_critical")
                                else:
                                    fresh_data = await asyncio.to_thread(s.fetch_events, True)
                            finally:
                                if hasattr(s, "close"):
                                    s.close()
                            if fresh_data:
                                matched_inv = []
                                for event_id, name in list(event_targets):
                                    if name in target_names:
                                        for fresh in fresh_data:
                                            if fresh.event_name == name and fresh.actual:
                                                matched_inv.append(
                                                    (event_id, fresh.actual, fresh.forecast, fresh.previous)
                                                )
                                                target_names.remove(name)
                                                break
                                if matched_inv:
                                    async with get_session() as session:
                                        captured_data.extend(
                                            await store.update_calendar_actuals(updates=matched_inv, tx=session)
                                        )
                                if not target_names:
                                    break
                        except Exception as inv_err:
                            logger.debug(f"Investing fallback check error: {inv_err}")

                    await asyncio.sleep(self.poll_interval)
            finally:
                pass

            # After loop ends (either by finding all, or timing out)
            if captured_data:
                async with get_session() as session:
                    await self._generate_pseudo_news(session, captured_data)
            elif target_names:
                logger.info(f"Active polling timed out. Missing data for: {target_names}")
        finally:
            self._completed_poll_times[event_time] = time.monotonic()
            self.active_polling_tasks.discard(event_time)

    async def _generate_pseudo_news(self, session, events):
        titles = []
        for e in events:
            ev_name = e.get("event_name") if isinstance(e, dict) else getattr(e, "event_name", "")
            act = e.get("actual") if isinstance(e, dict) else getattr(e, "actual", "")
            fc = e.get("forecast") if isinstance(e, dict) else getattr(e, "forecast", "")
            prev = e.get("previous") if isinstance(e, dict) else getattr(e, "previous", "")
            txt = f"{ev_name} actual: {act}"
            if fc:
                txt += f" vs {fc} forecast"
            if prev:
                txt += f" (prev: {prev})"
            titles.append(txt)

        combined_title = "BREAKING DATA: " + " | ".join(titles)
        tags_set = set([e.get("currency") if isinstance(e, dict) else getattr(e, "currency", None) for e in events])
        tags_set = {str(t) for t in tags_set if t}
        tags = ",".join(tags_set) if tags_set else None

        now_dt = clock.now()
        if now_dt.tzinfo is None:
            now_dt = now_dt.replace(tzinfo=timezone.utc)

        has_post_release_analyzer = getattr(self, "_post_release_analyzer", None) is not None
        impact_level = "HIGH" if has_post_release_analyzer else "BREAKING"

        await _market_store().record_pseudo_news_item(
            title=combined_title,
            summary="Instant release capture by Active Calendar Poller.",
            url=f"internal://calendar_poller/{now_dt.timestamp()}",
            published_at=now_dt,
            currency_tags=tags,
            impact=impact_level,
            tx=session,
        )
        logger.info(f"[ActiveCalendarPoller] Recorded release data: {combined_title} (impact={impact_level})")

        # Only trigger NewsWatcher directly if PostReleaseAnalyzer is not present to handle it
        if not has_post_release_analyzer and self._news_watcher is not None:
            try:
                logger.info("[ActiveCalendarPoller] Triggering immediate NewsWatcher run for pseudo-news")
                nw_task = asyncio.create_task(self._news_watcher.run_once())
                self._background_tasks.add(nw_task)
                nw_task.add_done_callback(self._background_tasks.discard)
            except Exception as e:
                logger.debug(f"Direct NewsWatcher trigger failed (non-fatal): {e}")

        # Hook MacroTriggerRouter to immediately ingest granular decomposition / statements
        for e in events:
            ev_name = e.get("event_name") if isinstance(e, dict) else getattr(e, "event_name", "")
            if ev_name:

                async def _run_macro_trigger(name: str):
                    try:
                        async with get_session(deferred=True) as bg_session:
                            router: Any = _ingestion_port().create_macro_fetcher(
                                "macro_trigger_router", bg_session, settings=self.settings
                            )
                            await router.on_calendar_event_released(name)
                    except Exception as bg_err:
                        logger.debug(
                            f"[ActiveCalendarPoller] Background MacroTriggerRouter error for '{name}': {bg_err}"
                        )

                logger.info(f"[ActiveCalendarPoller] Routing calendar release '{ev_name}' to MacroTriggerRouter...")
                r_task = asyncio.create_task(_run_macro_trigger(ev_name))
                self._background_tasks.add(r_task)
                r_task.add_done_callback(self._background_tasks.discard)

    async def ensure_calendar_freshness(self, max_age_hours: float = 6.0) -> bool:
        """Verifies calendar freshness. If older than max_age_hours and no upcoming events exist, proactively refreshes."""
        now = datetime.now(timezone.utc)
        stale_cutoff = now - timedelta(hours=max_age_hours)
        async with get_session(read_only=True) as session:
            store = _market_store()
            max_fetched = await store.get_latest_calendar_fetched_at(tx=session)
            if max_fetched is not None and max_fetched.tzinfo is None:
                max_fetched = max_fetched.replace(tzinfo=timezone.utc)
            if max_fetched is not None and (now - max_fetched).total_seconds() <= max_age_hours * 3600:
                return False
            upcoming_fresh = await store.count_upcoming_high_impact_calendar(
                min_time=now,
                min_fetched_at=stale_cutoff,
                tx=session,
            )
            if upcoming_fresh >= 1:
                logger.info(
                    "[ActiveCalendarPoller] Skipping duplicate calendar scrape — %d fresh upcoming high-impact events in DB.",
                    upcoming_fresh,
                )
                return False

        logger.info(f"[ActiveCalendarPoller] Calendar data is older than {max_age_hours}h. Proactively refreshing...")
        from monika.application.scheduler.scraper_runner import ScraperRunner

        runner = ScraperRunner(settings=self.settings)
        try:
            res_dict = await runner.refresh_calendar()
            logger.info(f"[ActiveCalendarPoller] Proactively refreshed calendar: {res_dict}")
            return True
        finally:
            runner.stop()
