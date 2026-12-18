# ==============================================================================
# File: scheduler/digest_slice_scheduler.py
# ==============================================================================

"""
Digest Slice Scheduler: Menjalankan snapshot berkala berita setiap 2 jam.
Mendukung eksekusi terjadwal dan eksekusi event-driven (misal saat BREAKING news).
"""

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, AsyncContextManager, Optional

from monika.application.analysis.prefetch.digest_slice_generator import DigestSliceGenerator
from monika.domain.ports.scheduler_research_store_port import SchedulerResearchStorePort

logger = logging.getLogger("TradingAgent.DigestSliceScheduler")


def _research_store() -> SchedulerResearchStorePort:
    from monika.core.container import resolve_port

    return resolve_port("scheduler_research_store", SchedulerResearchStorePort)


def get_session(*, read_only: bool = False) -> AsyncContextManager[Any]:
    """Open a managed persistence transaction via SchedulerResearchStorePort."""
    return _research_store().open_tx(read_only=read_only)


class DigestSliceScheduler:
    """Scheduler background untuk membuat NewsDigestSlice setiap 2 jam."""

    def __init__(self, settings: Optional[dict] = None):
        self.settings = settings or {}
        sched_cfg = self.settings.get("news_classification", {}).get("slice_schedule", {})
        self.interval_minutes: int = sched_cfg.get("interval_minutes", 120)  # Default 2 jam
        self.slice_generator = DigestSliceGenerator(self.settings)
        self._running = False
        self._stop_event = asyncio.Event()
        self._task: Optional[asyncio.Task] = None
        self._initial_scrape_complete: Optional[asyncio.Event] = None

    async def run_once(self, session: Any, trigger: str = "scheduled") -> Optional[Any]:
        """Menjalankan satu kali pembuatan slice berita."""
        now_utc = datetime.now(timezone.utc)
        period_start = now_utc - timedelta(minutes=self.interval_minutes)

        # Cek apakah sudah ada slice yang dibuat sangat baru (kurang dari 30 menit) jika trigger='scheduled'
        if trigger == "scheduled":
            recent_slice_cnt = await _research_store().count_recent_digest_slices(
                since=now_utc - timedelta(minutes=30),
                tx=session,
            )
            if recent_slice_cnt > 0:
                logger.debug(
                    "[DigestSliceScheduler] Slice already generated within last 30 minutes, skipping scheduled tick."
                )
                return None

        try:
            slice_entry = await self.slice_generator.generate_slice(
                session=session, period_start=period_start, period_end=now_utc, trigger=trigger
            )
            return slice_entry
        except Exception as e:
            logger.error(f"[DigestSliceScheduler] Failed to generate slice: {e}", exc_info=True)
            return None

    async def start(self):
        """Memulai background loop."""
        self._running = True
        logger.info(f"[DigestSliceScheduler] Started. Interval: {self.interval_minutes} minutes.")

        scrape_evt = getattr(self, "_initial_scrape_complete", None)
        if isinstance(scrape_evt, asyncio.Event) and not scrape_evt.is_set():
            from monika.application.orchestrator.startup_choreography import wait_cancellable_event

            if not await wait_cancellable_event(scrape_evt, timeout=90.0, stop_events=(self._stop_event,)):
                return

        # Initial run on startup if no slice exists in last 2 hours
        async with get_session() as session:
            try:
                two_hours_ago = datetime.now(timezone.utc) - timedelta(hours=2)
                has_recent = await _research_store().has_recent_digest_slice(since=two_hours_ago, tx=session)
                if not has_recent:
                    logger.info(
                        "[DigestSliceScheduler] No slice in last 2 hours on startup. Generating initial slice..."
                    )
                    await self.run_once(session, trigger="startup")
            except Exception as e:
                logger.warning(f"[DigestSliceScheduler] Startup slice check failed: {e}")

        while self._running:
            try:
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=self.interval_minutes * 60)
                    break
                except asyncio.TimeoutError:
                    logger.debug("DigestSliceScheduler %sm sleep elapsed.", self.interval_minutes)
                if not self._running:
                    break
                async with get_session() as session:
                    await self.run_once(session, trigger="scheduled")
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"[DigestSliceScheduler] Error in background loop: {e}")
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=60)
                    break
                except asyncio.TimeoutError:
                    logger.debug("DigestSliceScheduler retry 60s sleep elapsed.")

    def stop(self):
        """Menghentikan scheduler."""
        self._running = False
        self._stop_event.set()
        if self._task and not self._task.done():
            self._task.cancel()
        logger.info("[DigestSliceScheduler] Stopped.")
