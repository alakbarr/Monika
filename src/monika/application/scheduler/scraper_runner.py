# ==============================================================================
# File: scheduler/scraper_runner.py
# ==============================================================================

"""
Scraper Runner: Eksekutor periodik seluruh scraper (data disimpan ke DB).
"""

import asyncio
from collections.abc import Sequence
import datetime as _dt
import inspect
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, AsyncContextManager, Optional

from monika.core.primitives.memory_guard import has_sufficient_host_memory
from monika.core.validation.market_calendar import is_forex_market_closed
from monika.domain.ports.notification_port import NotificationPort
from monika.domain.ports.scheduler_ingestion_port import SchedulerIngestionPort
from monika.domain.ports.scheduler_market_store_port import SchedulerMarketStorePort

logger = logging.getLogger("TradingAgent.ScraperRunner")


def _market_store() -> SchedulerMarketStorePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("scheduler_market_store", SchedulerMarketStorePort)


def _ingestion_port() -> SchedulerIngestionPort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("scheduler_ingestion_port", SchedulerIngestionPort)


def _has_callable_async_attr(obj: object, attr_name: str) -> bool:
    attr = getattr(obj, attr_name, None)
    return inspect.iscoroutinefunction(attr) or inspect.isfunction(attr) or inspect.ismethod(attr)


def get_session(*, read_only: bool = False) -> AsyncContextManager[Any]:
    """Open a managed persistence transaction via SchedulerMarketStorePort."""
    return _market_store().open_tx(read_only=read_only)


async def batch_save_calendar(session: Any, events: Any) -> int:
    return await _market_store().batch_save_calendar(session, events)


async def batch_save_news(session: Any, items: Any) -> int:
    return await _market_store().batch_save_news(session, items)


async def batch_save_fedwatch(session: Any, meetings: Any) -> int:
    return await _market_store().batch_save_fedwatch(session, meetings)


async def batch_save_tweets(session: Any, tweets: Any) -> int:
    return await _market_store().batch_save_tweets(session, tweets)


DEFAULT_SCRAPER_TIMEOUTS: dict[str, float] = {
    "calendar": 90.0,
    "fedwatch": 90.0,
    "tradingview": 30.0,
    "kitco": 30.0,
    "twitter": 90.0,
    "telegram_osint": 30.0,
}


def _compute_rss_cooldown_hours(
    consecutive: int,
    *,
    is_rate_limited: bool,
    alert_threshold: int,
) -> float:
    """Return exponential cooldown hours after RSS rate-limit/anti-bot or repeated failures."""
    if is_rate_limited:
        return float(min(12, 2 ** min(max(1, consecutive), 4)))
    if consecutive >= alert_threshold:
        over = consecutive - alert_threshold + 1
        return float(min(12, 2 ** min(over, 4)))
    return 0.0


class ScraperRunner:
    """
    Menjalankan scraper (news, calendar, social, macro) dengan antrean dan delay (stagger)
    agar terhindar dari rate-limit. Melacak kegagalan scraper & mengirim notifikasi Telegram.
    """

    def __init__(self, settings: dict):
        self.settings = settings
        self._running = True
        self._stop_requested = False
        sched_cfg = settings.get("trading", {}).get("schedule", {})
        self.scraper_stagger = sched_cfg.get("scraper_stagger_seconds", 10)
        scraping_cfg = settings.get("scraping", {})
        sources_cfg = scraping_cfg.get("sources", {})
        self.enabled_sources = sources_cfg
        self.failure_alert_threshold: int = int(scraping_cfg.get("consecutive_failure_alert", 3))
        if isinstance(scraping_cfg, dict) and scraping_cfg:
            try:
                from monika.application.bootstrap import resolve_port
                from monika.domain.ports.agent_runtime_ops_port import AgentRuntimeOpsPort

                resolve_port("agent_runtime_ops_port", AgentRuntimeOpsPort).configure_browser_runtime(scraping_cfg)
            except Exception as exc:
                logger.debug(f"[ScraperRunner] Browser runtime config note: {exc}")
        # Track consecutive failures, stale feeds, and per-source cooldowns across cycles
        self._consecutive_failures: dict[str, int] = {}
        self._consecutive_stale: dict[str, int] = {}
        self._rss_cooldown_until: dict[str, datetime] = {}
        import threading

        self._scrapers_lock = threading.Lock()
        self._active_scrapers: set = set()
        from concurrent.futures import ThreadPoolExecutor

        self._executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="scraper_runner")

    def _register_scraper(self, scraper):
        with self._scrapers_lock:
            self._active_scrapers.add(scraper)
        return scraper

    def _unregister_scraper(self, scraper):
        with self._scrapers_lock:
            self._active_scrapers.discard(scraper)

    def _cleanup_timed_out_scrapers(self) -> int:
        """
        Forcibly closes all currently active scrapers and kills their process trees.
        Returns the number of scrapers cleaned up.
        """
        with self._scrapers_lock:
            scrapers_to_close = list(self._active_scrapers)
            self._active_scrapers.clear()

        cleaned = 0
        for scraper in scrapers_to_close:
            try:
                pid = getattr(scraper, "browser_pid", None)
                if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0:
                    _ingestion_port().kill_scraper_process_tree(pid)
                if hasattr(scraper, "close"):
                    scraper.close()
                cleaned += 1
            except Exception as e:
                logger.debug(f"Error closing active scraper during cleanup: {e}")
        return cleaned

    async def _arecycle_idle_browser(self) -> bool:
        try:
            from monika.application.bootstrap import resolve_port
            from monika.domain.ports.agent_runtime_ops_port import AgentRuntimeOpsPort

            return await resolve_port("agent_runtime_ops_port", AgentRuntimeOpsPort).arecycle_idle_browser_runtime()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug(f"[ScraperRunner] Idle browser recycle skipped: {exc}")
            return False

    async def run_all(self) -> dict:
        """
        Menjalankan seluruh scraper aktif secara bergiliran.

        Returns:
            Dict hasil scraping per sumber.
        """
        if self._stop_requested or not self._running:
            return {}
        results = {}

        # Jalankan scraper news RSS (lebih ringan, tidak buka browser per artikel)
        results["rss"] = await self._run_rss_scrapers()

        # Telegram OSINT breaking news (pure HTTP 24/7, no weekend skip)
        if not self._running:
            return results
        if self.enabled_sources.get("telegram_osint", {}).get("enabled", False):
            results["telegram_osint"] = await self._run_single("telegram_osint", self._fetch_telegram_osint)

        # Stagger sebelum browser scrapers
        if not self._running:
            return results
        await asyncio.sleep(self.scraper_stagger)

        fx_closed = is_forex_market_closed(datetime.now(timezone.utc))
        for cfg_key, res_key, fetch_coro_fn in (
            ("investing_calendar", "calendar", self._fetch_calendar),
            ("tradingview", "tradingview", self._fetch_tradingview),
            ("kitco", "kitco", self._fetch_kitco),
            ("cme_fedwatch", "fedwatch", self._fetch_fedwatch),
        ):
            if not self._running:
                return results
            if self.enabled_sources.get(cfg_key, {}).get("enabled", True):
                if fx_closed:
                    results[res_key] = {"status": "skipped_market_closed"}
                    continue
                results[res_key] = await self._run_single(res_key, fetch_coro_fn)
                if res_key in ("calendar", "fedwatch"):
                    await self._arecycle_idle_browser()
                if not self._running:
                    return results
                await asyncio.sleep(self.scraper_stagger)

        # Twitter (optional, lower priority)
        if not self._running:
            return results
        if self.enabled_sources.get("twitter", {}).get("enabled", True):
            results["twitter"] = await self._run_single("twitter", self._fetch_twitter)
            await self._arecycle_idle_browser()

        logger.info(f"ScraperRunner complete: {results}")
        return results

    # ------------------------------------------------------------------
    # Generic single-scraper runner with consecutive-failure tracking
    # ------------------------------------------------------------------

    async def _run_single(self, name: str, fetch_fn) -> dict:
        """
        Mengeksekusi satu scraper, menghitung error beruntun, dan notifikasi bila perlu.

        Returns:
            Dict hasil fetch atau error message.
        """
        if not self._running:
            return {"skipped": "shutdown"}
        timeout_sec = DEFAULT_SCRAPER_TIMEOUTS.get(name, 90.0)
        try:
            # Timeout per jenis scraper untuk mencegah zombie tasks
            result = await asyncio.wait_for(fetch_fn(), timeout=timeout_sec)
            # Success: reset failure counter
            if name in self._consecutive_failures:
                if self._consecutive_failures[name] >= self.failure_alert_threshold:
                    logger.info(
                        f"Scraper '{name}' recovered after {self._consecutive_failures[name]} consecutive failures."
                    )
                del self._consecutive_failures[name]
            return result
        except asyncio.TimeoutError:
            self._consecutive_failures[name] = self._consecutive_failures.get(name, 0) + 1
            count = self._consecutive_failures[name]
            logger.warning(f"Scraper '{name}' timed out after {int(timeout_sec)}s (consecutive: {count}).")
            cleaned = self._cleanup_timed_out_scrapers()
            if cleaned > 0:
                logger.info(f"Cleaned up {cleaned} active scraper process tree(s) after timeout on '{name}'.")
            if count >= 3:
                try:
                    old_executor = self._executor
                    self._executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="scraper_runner")
                    old_executor.shutdown(wait=False, cancel_futures=True)
                    logger.info(f"Re-initialized ScraperRunner thread pool after repeated timeouts on '{name}'.")
                except Exception as ex_err:
                    logger.debug(f"Failed to recycle executor: {ex_err}")
            return {"error": f"Scraper '{name}' timed out after {int(timeout_sec)}s", "consecutive_failures": count}
        except Exception as e:
            if type(e).__name__ == "BrowserMemoryDeferredError":
                logger.info(f"Scraper '{name}' deferred due to low RAM: {e}")
                return {"saved": 0, "status": "deferred_low_ram"}
            self._consecutive_failures[name] = self._consecutive_failures.get(name, 0) + 1
            count = self._consecutive_failures[name]
            log_fn = logger.error if count >= self.failure_alert_threshold else logger.warning
            log_fn(f"Scraper '{name}' failed (consecutive: {count}): {e}")

            if count == self.failure_alert_threshold:
                msg = (
                    f"[PERINGATAN] <b>Scraper Alert</b>\n"
                    f"Scraper <code>{name}</code> has failed {count} times consecutively.\n"
                    f"Error: {str(e)[:200]}\n"
                    f"Check scraper logs or website availability."
                )
                logger.warning(f"Scraper '{name}' consecutive failure threshold reached ({count}). Alerting admin.")
                try:
                    from monika.application.bootstrap import resolve_port

                    await resolve_port("notification_port", NotificationPort).send_warning(msg)
                except Exception as notify_err:
                    logger.warning(f"Could not send scraper failure alert: {notify_err}")

            return {"error": str(e), "consecutive_failures": count}

    async def _run_in_executor(self, fn, *args):
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, fn, *args)

    def reset(self, settings: Optional[dict] = None) -> None:
        """Reset runner runtime flags and thread pool while preserving failure/cooldown state."""
        if isinstance(settings, dict):
            self.settings = settings
            sched_cfg = settings.get("trading", {}).get("schedule", {})
            self.scraper_stagger = sched_cfg.get("scraper_stagger_seconds", 10)
            scraping_cfg = settings.get("scraping", {})
            self.enabled_sources = scraping_cfg.get("sources", {})
            self.failure_alert_threshold = int(scraping_cfg.get("consecutive_failure_alert", 3))
        self._running = True
        self._stop_requested = False
        with self._scrapers_lock:
            self._active_scrapers.clear()
        try:
            self._executor.shutdown(wait=False, cancel_futures=True)
        except Exception as exc:
            logger.debug("ScraperRunner executor shutdown skipped: %s", exc)
        from concurrent.futures import ThreadPoolExecutor

        self._executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="scraper_runner")

    async def __aenter__(self) -> "ScraperRunner":
        self.reset()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        self.stop()

    async def refresh_calendar(self) -> dict:
        """Public alias to refresh economic calendar data."""
        return await self._fetch_calendar()

    def stop(self) -> None:
        """Shutdown thread pool executor and forcibly close all active scrapers."""
        self._running = False
        self._stop_requested = True
        self._cleanup_timed_out_scrapers()

        try:
            self._executor.shutdown(wait=False, cancel_futures=True)
        except Exception as e:
            logger.debug(f"Error shutting down scraper executor: {e}")

    # ------------------------------------------------------------------
    # Fetch implementations (sync code wrapped in executor)
    # ------------------------------------------------------------------

    async def _fetch_calendar(self) -> dict:
        events: list[Any] = []
        source = "forexfactory"
        now_utc = datetime.now(timezone.utc)
        is_forward_window = now_utc.weekday() >= 4 and (now_utc.weekday() > 4 or now_utc.hour >= 18)

        # Tier 1: Fast direct HTTP ForexFactory/FairEconomy JSON feed (zero browser)
        try:
            port = _ingestion_port()
            if _has_callable_async_attr(port, "afetch_forexfactory_direct"):
                events = list(await asyncio.wait_for(port.afetch_forexfactory_direct(), timeout=15.0) or [])
            else:
                events = list(
                    await asyncio.wait_for(self._run_in_executor(port.fetch_forexfactory_direct), timeout=15.0) or []
                )
            if events:
                logger.info(f"ForexFactory direct feed: got {len(events)} events")
        except (asyncio.TimeoutError, Exception) as ff_err:
            ff_err_msg = type(ff_err).__name__ if not str(ff_err) else f"{type(ff_err).__name__}: {ff_err}"
            logger.warning(f"ForexFactory direct feed failed or timed out: {ff_err_msg}")
            events = []

        async def _fetch_finnhub() -> list[Any]:
            try:
                scraper: Any = _ingestion_port().create_calendar_scraper("finnhub")
                if _has_callable_async_attr(scraper, "afetch_today_events"):
                    return list(await asyncio.wait_for(scraper.afetch_today_events(), timeout=15.0) or [])
                return list(
                    await asyncio.wait_for(self._run_in_executor(scraper.fetch_today_events), timeout=15.0) or []
                )
            except Exception as finnhub_err:
                logger.error(f"Finnhub calendar fetch failed: {finnhub_err}")
                return []

        def _cal_key(ev: object) -> Optional[str]:
            t = getattr(ev, "time", None)
            c = getattr(ev, "currency", None)
            n = getattr(ev, "event_name", None)
            if t is None and c is None and n is None:
                return None
            return f"{t}_{c}_{n}"

        async def _afetch_investing(filters: list[str]) -> list[Any]:
            scraper: Any = self._register_scraper(
                _ingestion_port().create_calendar_scraper("investing", headless=True, lazy_browser=True)
            )
            timed_out_or_cancelled = False
            try:
                collected: list[Any] = []
                seen_keys: set[str] = set()
                for time_flt in filters:
                    try:
                        if _has_callable_async_attr(scraper, "afetch_events"):
                            batch = await scraper.afetch_events(fast_mode=False, time_filter=time_flt)
                        else:
                            batch = await self._run_in_executor(
                                lambda flt=time_flt: scraper.fetch_events(fast_mode=False, time_filter=flt)
                            )
                        if batch:
                            for ev in batch:
                                ev_key = _cal_key(ev)
                                if ev_key is None:
                                    collected.append(ev)
                                elif ev_key not in seen_keys:
                                    seen_keys.add(ev_key)
                                    collected.append(ev)
                    except asyncio.TimeoutError, asyncio.CancelledError:
                        raise
                    except Exception as flt_err:
                        logger.debug(f"Investing calendar filter '{time_flt}' note: {flt_err}")
                return collected
            except asyncio.TimeoutError, asyncio.CancelledError:
                timed_out_or_cancelled = True
                raise
            finally:
                if not timed_out_or_cancelled:
                    self._unregister_scraper(scraper)
                    if hasattr(scraper, "close"):
                        scraper.close()

        # Tier 2: Finnhub REST API fallback when Tier 1 returned 0 events
        if not events:
            logger.warning("ForexFactory direct feed returned 0 events — activating Finnhub tier")
            events = await _fetch_finnhub()
            if events:
                logger.info(f"Finnhub fallback: got {len(events)} events")
                source = "finnhub"

        # Tier 3: Dormant InvestingCalendar (fallback when Tier 1 & 2 failed, or Next Week in forward window)
        if not events:
            logger.warning("Finnhub tier returned 0 events — activating dormant InvestingCalendar fallback")
            fallback_filters = ["This Week", "Next Week"] if is_forward_window else ["This Week"]
            try:
                events = await asyncio.wait_for(_afetch_investing(fallback_filters), timeout=60.0)
                if events:
                    source = "investing"
            except (asyncio.TimeoutError, Exception) as inv_err:
                inv_err_msg = type(inv_err).__name__ if not str(inv_err) else f"{type(inv_err).__name__}: {inv_err}"
                logger.warning(f"InvestingCalendarScraper fallback failed or timed out: {inv_err_msg}")
                if isinstance(inv_err, asyncio.TimeoutError):
                    self._cleanup_timed_out_scrapers()
                events = []
        elif is_forward_window and source == "forexfactory":
            # Forward-planning window (Fri >= 18 UTC / weekend): supplement Next Week via Finnhub or Investing
            existing_keys = {k for e in events if (k := _cal_key(e)) is not None}
            added_forward = 0
            for fw_ev in await _fetch_finnhub():
                fw_key = _cal_key(fw_ev)
                if fw_key is None or fw_key not in existing_keys:
                    if fw_key is not None:
                        existing_keys.add(fw_key)
                    events.append(fw_ev)
                    added_forward += 1
            if added_forward == 0:
                try:
                    nw_events = await asyncio.wait_for(_afetch_investing(["Next Week"]), timeout=45.0)
                    for nw in nw_events:
                        nw_key = _cal_key(nw)
                        if nw_key is None or nw_key not in existing_keys:
                            if nw_key is not None:
                                existing_keys.add(nw_key)
                            events.append(nw)
                except (asyncio.TimeoutError, Exception) as nw_err:
                    if isinstance(nw_err, asyncio.TimeoutError):
                        self._cleanup_timed_out_scrapers()
                    logger.debug(f"Optional next week calendar fetch note: {nw_err}")

        async with get_session() as session:
            n = await batch_save_calendar(session, events)
        if n == 0 and not events:
            if now_utc.weekday() < 5:
                raise RuntimeError("All calendar scraper sources failed to return events")
        return {"saved": n, "source": source}

    def _finish_registered_scraper(self, scraper: Any) -> None:
        self._unregister_scraper(scraper)
        if hasattr(scraper, "close"):
            scraper.close()

    async def _execute_registered_scraper(self, scraper: Any, awaitable: Any) -> Any:
        self._register_scraper(scraper)
        try:
            result = await awaitable
        except asyncio.TimeoutError, asyncio.CancelledError:
            raise
        except BaseException:
            self._finish_registered_scraper(scraper)
            raise
        self._finish_registered_scraper(scraper)
        return result

    async def _fetch_tradingview(self) -> dict:
        scraper: Any = _ingestion_port().create_news_scraper("tradingview", headless=True)
        awaitable = (
            scraper.afetch_news(limit=25, raise_on_error=True)
            if _has_callable_async_attr(scraper, "afetch_news")
            else self._run_in_executor(lambda: scraper.fetch_news(limit=25, raise_on_error=True))
        )
        news_items = await self._execute_registered_scraper(scraper, awaitable)
        async with get_session() as session:
            n = await batch_save_news(session, news_items)
        if n == 0 and not news_items:
            now_utc = datetime.now(timezone.utc)
            if now_utc.weekday() < 5:
                raise RuntimeError("TradingView scraper returned 0 items during active market window")
        return {"saved": n}

    async def _fetch_kitco(self) -> dict:
        scraper: Any = _ingestion_port().create_news_scraper("kitco", headless=True)
        awaitable = (
            scraper.afetch_news(limit=15, raise_on_error=True)
            if _has_callable_async_attr(scraper, "afetch_news")
            else self._run_in_executor(lambda: scraper.fetch_news(limit=15, raise_on_error=True))
        )
        news_items = await self._execute_registered_scraper(scraper, awaitable)
        async with get_session() as session:
            n = await batch_save_news(session, news_items)
        if n == 0 and not news_items:
            now_utc = datetime.now(timezone.utc)
            if now_utc.weekday() < 5:
                raise RuntimeError("Kitco scraper returned 0 items during active market window")
        return {"saved": n}

    def _check_browser_memory_guard(self, source_name: str) -> Optional[dict]:
        """Defer heavy Playwright browser scraping when host RAM or OS commit headroom is critically low."""
        mem_ok, snap = has_sufficient_host_memory(min_available_ram_mb=256.0, min_commit_free_mb=1024.0)
        if not mem_ok:
            logger.warning(
                f"[ScraperRunner] Deferring Playwright scrape '{source_name}' due to low host memory "
                f"(avail_ram={snap.available_ram_mb:.0f} MB, commit_free={snap.commit_free_mb:.0f} MB, "
                f"commit_used={snap.commit_percent:.0f}%)."
            )
            return {"saved": 0, "status": "deferred_low_memory"}
        return None

    async def _fetch_fedwatch(self) -> dict:
        latest_fw: Optional[datetime] = None
        try:
            async with get_session(read_only=True) as session:
                latest_fw = await _market_store().get_latest_fedwatch_fetched_at(tx=session)
        except MemoryError:
            logger.error("[ScraperRunner] FedWatch freshness check hit MemoryError; deferring Playwright scrape.")
            return {"saved": 0, "status": "deferred_memory_error"}
        except Exception as exc:
            logger.debug(f"[ScraperRunner] FedWatch freshness check skipped: {exc}")
        if isinstance(latest_fw, _dt.datetime):
            if latest_fw.tzinfo is None:
                latest_fw = latest_fw.replace(tzinfo=timezone.utc)
            if (datetime.now(timezone.utc) - latest_fw).total_seconds() < 4 * 3600:
                logger.info("[ScraperRunner] Skipping CME FedWatch scrape (<4h fresh cache).")
                return {"saved": 0, "status": "skipped_fresh_4h"}
        deferred = self._check_browser_memory_guard("fedwatch")
        if deferred is not None:
            return deferred
        scraper: Any = _ingestion_port().create_news_scraper("fedwatch", headless=True)
        awaitable = (
            scraper.afetch_probabilities()
            if _has_callable_async_attr(scraper, "afetch_probabilities")
            else self._run_in_executor(scraper.fetch_probabilities)
        )
        meetings = await self._execute_registered_scraper(scraper, awaitable)
        async with get_session() as session:
            n = await batch_save_fedwatch(session, meetings)
        if n == 0 and not meetings:
            now_utc = datetime.now(timezone.utc)
            if now_utc.weekday() < 5:
                raise RuntimeError("CME FedWatch scraper returned 0 meetings during active market window")
        return {"saved": n}

    async def _fetch_twitter(self) -> dict:
        fetch_meta: dict[str, Any] = {"had_rendered_articles": False, "status": "ok"}
        list_url = self.enabled_sources.get("twitter", {}).get("list_url")
        scraper: Any = _ingestion_port().create_news_scraper("twitter", headless=True, list_url=list_url)
        awaitable = (
            scraper.afetch_latest_tweets(max_age_minutes=360)
            if _has_callable_async_attr(scraper, "afetch_latest_tweets")
            else self._run_in_executor(lambda: scraper.fetch_latest_tweets(max_age_minutes=360))
        )
        tweets = await self._execute_registered_scraper(scraper, awaitable)
        fetch_meta["had_rendered_articles"] = getattr(scraper, "had_rendered_articles", False)
        fetch_meta["status"] = getattr(scraper, "last_fetch_status", "ok")
        async with get_session() as session:
            n = await batch_save_tweets(session, tweets)
        if n == 0 and not tweets:
            if fetch_meta.get("status") == "dom_parse_failed":
                raise RuntimeError(
                    "Twitter watch scraper rendered DOM articles but parsed 0 tweets (possible X DOM change)"
                )
            if fetch_meta.get("had_rendered_articles"):
                logger.info("Twitter watch scraper rendered timeline articles; 0 new tweets within 360m window.")
                return {"saved": 0, "status": "no_new_tweets"}
            if fetch_meta.get("status") == "no_articles":
                logger.info(
                    "Twitter watch scraper returned 0 tweets (session pool rate-limited or empty feed); skipping failure alert."
                )
                return {"saved": 0, "status": "rate_limited_or_empty"}
            if fetch_meta.get("status") == "deferred_low_ram":
                logger.info("Twitter watch scraper deferred due to low RAM; skipping failure alert.")
                return {"saved": 0, "status": "deferred_low_ram"}
        return {"saved": n}

    async def _fetch_telegram_osint(self) -> dict:
        channels = self.enabled_sources.get("telegram_osint", {}).get("channels")
        kwargs: dict[str, Any] = {"channels": channels} if channels is not None else {}
        scraper: Any = _ingestion_port().create_news_scraper("telegram_osint", **kwargs)
        awaitable = (
            scraper.afetch_news(limit=30, raise_on_error=True)
            if _has_callable_async_attr(scraper, "afetch_news")
            else self._run_in_executor(lambda: scraper.fetch_news(limit=30, raise_on_error=True))
        )
        news_items = await self._execute_registered_scraper(scraper, awaitable)
        async with get_session() as session:
            n = await batch_save_news(session, news_items)
        return {"saved": n}

    async def _send_rss_warning(self, message: str) -> None:
        try:
            from monika.application.bootstrap import resolve_port

            await resolve_port("notification_port", NotificationPort).send_warning(message)
        except Exception as notify_err:
            logger.debug(f"RSS failure alert note: {notify_err}")

    # ------------------------------------------------------------------
    # RSS scrapers (dikelompokkan — dilacak sebagai satu unit "rss")
    # ------------------------------------------------------------------

    async def _run_rss_scrapers(self) -> dict:
        rss_factories = _ingestion_port().list_rss_scraper_factories(self.enabled_sources)

        sem = asyncio.Semaphore(6)
        db_lock = asyncio.Lock()
        collected_news: list[Any] = []
        seen_urls: set[str] = set()

        async def _filter_existing_urls(urls: Sequence[str]) -> set[str]:
            async with db_lock:
                async with get_session(read_only=True) as session:
                    return await _market_store().filter_existing_news_urls(urls, tx=session)

        async def _run_one_rss(name: str, cls: Any) -> None:
            rss_name = f"rss_{name}"
            cooldown_until = self._rss_cooldown_until.get(rss_name)
            if cooldown_until is not None and datetime.now(timezone.utc) < cooldown_until:
                logger.debug(f"RSS {name} in cooldown until {cooldown_until.isoformat()}; skipping this cycle.")
                return
            async with sem:
                if not self._running:
                    return
                scraper = self._register_scraper(cls())
                try:
                    if _has_callable_async_attr(scraper, "afetch_news"):
                        afetch_params = inspect.signature(scraper.afetch_news).parameters
                        accepts_dedup = "url_dedup_fn" in afetch_params or any(
                            p.kind is inspect.Parameter.VAR_KEYWORD for p in afetch_params.values()
                        )
                        if accepts_dedup:
                            coro = scraper.afetch_news(limit=15, url_dedup_fn=_filter_existing_urls)
                        else:
                            coro = scraper.afetch_news(limit=15)
                        news_items = await asyncio.wait_for(coro, timeout=30.0)
                    else:
                        news_items = await asyncio.wait_for(
                            self._run_in_executor(scraper.fetch_news, 15),
                            timeout=30.0,
                        )
                    for item in news_items or ():
                        item_url = getattr(item, "url", None)
                        if isinstance(item_url, str) and item_url:
                            key_url = item_url[:1000]
                            if key_url in seen_urls:
                                continue
                            seen_urls.add(key_url)
                        collected_news.append(item)
                    logger.info(f"RSS {name}: {len(news_items or ())} items fetched")
                    if getattr(scraper, "is_stale_feed", False):
                        stale_count = self._consecutive_stale.get(rss_name, 0) + 1
                        self._consecutive_stale[rss_name] = stale_count
                        logger.warning(f"RSS {name} returned stale feed (consecutive: {stale_count})")
                        if stale_count == self.failure_alert_threshold:
                            await self._send_rss_warning(
                                f"[PERINGATAN] <b>RSS Stale Feed Alert</b>\n"
                                f"RSS <code>{name}</code> has been stale for {stale_count} consecutive cycles."
                            )
                    else:
                        self._consecutive_stale.pop(rss_name, None)
                    self._rss_cooldown_until.pop(rss_name, None)
                    prev_failures = self._consecutive_failures.pop(rss_name, 0)
                    if prev_failures > 0:
                        logger.info(f"RSS {name} recovered after {prev_failures} consecutive failure(s).")
                except asyncio.CancelledError:
                    raise
                except asyncio.TimeoutError:
                    self._consecutive_failures[rss_name] = self._consecutive_failures.get(rss_name, 0) + 1
                    count = self._consecutive_failures[rss_name]
                    logger.warning(f"RSS {name} timed out after 30s (consecutive: {count})")
                except Exception as e:
                    self._consecutive_failures[rss_name] = self._consecutive_failures.get(rss_name, 0) + 1
                    count = self._consecutive_failures[rss_name]
                    is_antibot = bool(getattr(e, "is_antibot_challenge", False))
                    is_rate_limited = (
                        bool(getattr(e, "is_rate_limited", False)) or type(e).__name__ == "ScraperRateLimitError"
                    )
                    cd_hours = _compute_rss_cooldown_hours(
                        count,
                        is_rate_limited=is_rate_limited,
                        alert_threshold=self.failure_alert_threshold,
                    )
                    if is_antibot:
                        cd_hours = max(cd_hours, 12.0)
                    cooldown_note = ""
                    if cd_hours > 0.0:
                        self._rss_cooldown_until[rss_name] = datetime.now(timezone.utc) + _dt.timedelta(hours=cd_hours)
                        cooldown_note = (
                            f" [anti-bot checkpoint; cooldown {cd_hours:.0f}h]"
                            if is_antibot
                            else f" [cooldown {cd_hours:.0f}h]"
                        )
                    err_msg = str(e) if str(e) else type(e).__name__
                    log_fn = (
                        logger.warning
                        if is_antibot
                        else (logger.error if count >= self.failure_alert_threshold else logger.warning)
                    )
                    log_fn(f"RSS {name} failed (consecutive: {count}){cooldown_note}: {err_msg}")
                    if count == self.failure_alert_threshold and not is_antibot:
                        await self._send_rss_warning(
                            f"[PERINGATAN] <b>RSS Scraper Alert</b>\n"
                            f"RSS <code>{name}</code> failed {count} times consecutively.\n"
                            f"Error: {err_msg[:200]}"
                        )
                finally:
                    self._unregister_scraper(scraper)
                    if hasattr(scraper, "close"):
                        scraper.close()

        tasks = [_run_one_rss(name, cls) for name, cls in rss_factories]
        if tasks and self._running:
            try:
                await asyncio.wait_for(asyncio.gather(*tasks), timeout=90.0)
            except TimeoutError:
                logger.warning(
                    f"[ScraperRunner] RSS batch exceeded 90s budget; saving {len(collected_news)} partial items."
                )

        total_saved = 0
        if collected_news:
            async with get_session(read_only=False) as session:
                total_saved = await batch_save_news(session, collected_news)

        return {"saved": total_saved}
