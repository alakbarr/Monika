"""Decoupled 3x/Session Institutional Global Macro Fundamental Brief Scheduler.

Runs on fixed local session wall-clock times (Asia/Tokyo-Sydney 07:00 WIB,
Europe/London 15:00 WIB, US/New York 20:00 WIB by default) under its own
non-blocking lock so Global Macro Brief generation never competes with or blocks
Macro-Regime Council trading cycles.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
from typing import Any, Optional

from monika.application.scheduler import wall_clock
from monika.core.config.strategy_profiles import is_macro_regime_council_mode
import monika.core.primitives.clock as clock
from monika.domain.ports.analysis_repository import get_analysis_data_port
from monika.domain.ports.scheduler_market_store_port import SchedulerMarketStorePort

logger = logging.getLogger("TradingAgent.MacroBriefScheduler")

DEFAULT_GLOBAL_BRIEF_TIMES_LOCAL: tuple[str, ...] = ("07:00", "15:00", "20:00")


def _market_store() -> SchedulerMarketStorePort:
    from monika.core.container import resolve_port

    return resolve_port("scheduler_market_store", SchedulerMarketStorePort)


class MacroBriefScheduler:
    """Independent scheduler producing Institutional English Global Macro Briefs."""

    def __init__(
        self,
        settings: Optional[dict[str, Any]] = None,
        *,
        fundamental_stage: Optional[Any] = None,
        telegram_bot: Optional[Any] = None,
        startup_delay_seconds: float = 2.0,
    ) -> None:
        self.settings = settings if settings is not None else {}
        self.fundamental_stage = fundamental_stage
        self.telegram_bot = telegram_bot
        self._startup_delay_seconds = max(0.0, float(startup_delay_seconds))
        self._brief_lock = asyncio.Lock()
        self._running = False
        self._stop_event = asyncio.Event()
        self._initial_scrape_complete: Optional[asyncio.Event] = None
        self._initial_macro_complete: Optional[asyncio.Event] = None

        sched_cfg = self.settings.get("trading", {}).get("schedule", {})
        self.timezone: str = str(sched_cfg.get("timezone") or "Asia/Jakarta")
        raw_times = sched_cfg.get("global_brief_times_local") or list(DEFAULT_GLOBAL_BRIEF_TIMES_LOCAL)
        try:
            self.times_local = wall_clock.parse_time_list(raw_times)
        except Exception as err:
            logger.warning(
                f"[MacroBriefScheduler] Invalid global_brief_times_local={raw_times} ({err}); using default."
            )
            self.times_local = wall_clock.parse_time_list(DEFAULT_GLOBAL_BRIEF_TIMES_LOCAL)

    def is_active_mode(self) -> bool:
        """Return True when Macro-Regime Council is active or decoupled briefs are explicitly enabled."""
        sched_cfg = self.settings.get("trading", {}).get("schedule", {})
        return is_macro_regime_council_mode(self.settings) or bool(sched_cfg.get("global_brief_always_enabled", False))

    def _resolve_fundamental_stage(self) -> Optional[Any]:
        if self.fundamental_stage is not None:
            return self.fundamental_stage
        from monika.application.analysis.stages.fundamental_stage import FundamentalStage

        self.fundamental_stage = FundamentalStage(self.settings)
        return self.fundamental_stage

    async def _has_fresh_brief(self, max_age_hours: float) -> bool:
        store = _market_store()
        async with store.open_tx(read_only=True) as tx:
            data_port = get_analysis_data_port(tx)
            if data_port is None:
                return False
            brief = await data_port.get_latest_fundamental_brief()
            if not isinstance(brief, dict):
                return False
            gen_at = brief.get("generated_at")
            if isinstance(gen_at, str):
                gen_at = datetime.fromisoformat(gen_at.replace("Z", "+00:00"))
            if not isinstance(gen_at, datetime):
                return False
            if gen_at.tzinfo is None:
                gen_at = gen_at.replace(tzinfo=timezone.utc)
            age_hours = max(0.0, (clock.now() - gen_at).total_seconds() / 3600.0)
            return age_hours <= max_age_hours

    async def run_once(self, *, forced: bool = False, trigger: str = "scheduled") -> dict[str, Any]:
        """Execute a single Global Macro Brief synthesis run under `_brief_lock`."""
        if not forced and not self.is_active_mode():
            return {"success": True, "skipped": True, "reason": "non_council_mode"}

        if self._brief_lock.locked():
            logger.info("[MacroBriefScheduler] Brief synthesis already running; skipping duplicate request.")
            return {"success": False, "skipped": True, "reason": "already_running"}

        async with self._brief_lock:
            stage = self._resolve_fundamental_stage()
            if stage is None:
                return {"success": False, "error": "FundamentalStage unavailable"}

            store = _market_store()
            async with store.open_tx(read_only=False) as tx:
                budget_paused = await store.is_ai_budget_paused(settings=self.settings, tx=tx)
                if budget_paused and not forced:
                    logger.warning("[MacroBriefScheduler] AI budget paused; skipping scheduled Global Macro Brief.")
                    return {"success": False, "skipped": True, "reason": "ai_budget_paused"}

                logger.info(f"[MacroBriefScheduler] Generating Global Macro Fundamental Brief (trigger={trigger})...")
                res = await stage.run(tx, forced=forced)
            brief_id = res.get("brief_id") if isinstance(res, dict) else None

            try:
                async with store.open_tx(read_only=False) as tx:
                    await store.log_activity(
                        category="analysis",
                        description=(
                            f"[MacroBriefScheduler] Global Macro Brief trigger={trigger} "
                            f"success={bool(isinstance(res, dict) and res.get('success'))} brief_id={brief_id}"
                        ),
                        actor="macro_brief_scheduler",
                        tx=tx,
                        commit=True,
                    )
            except Exception as log_err:
                logger.debug(f"[MacroBriefScheduler] Non-fatal activity log skip: {log_err}")

            if isinstance(res, dict) and res.get("success") and brief_id is not None:
                try:
                    from monika.application.analysis.event_broadcaster import emit_analysis_event

                    emit_analysis_event(
                        "global_macro_brief_updated",
                        {"brief_id": brief_id, "trigger": trigger, "timestamp": clock.now().isoformat()},
                    )
                except Exception as evt_err:
                    logger.debug(f"[MacroBriefScheduler] Broadcast note: {evt_err}")

            from monika.application.services.agent_room_service import AgentRoomService

            ok_macro = bool(isinstance(res, dict) and res.get("success"))
            await AgentRoomService.emit_domain_report_safe(
                group_id="macro",
                agent_role="stage1_fundamental",
                title=f"Macro Brief ({trigger})",
                summary=f"brief_id={brief_id} success={ok_macro}",
                status="completed" if ok_macro else "failed",
            )

            return res if isinstance(res, dict) else {"success": False, "error": "Invalid Stage 1 result"}

    async def start(self) -> None:
        """Start the session-aligned 3x/day wall-clock loop."""
        self._running = True
        self._stop_event.clear()
        logger.info(
            f"[MacroBriefScheduler] Started ({[t.strftime('%H:%M') for t in self.times_local]} {self.timezone})."
        )

        # Startup catch-up when brief is missing or stale under Council mode
        if self._startup_delay_seconds > 0.0:
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self._startup_delay_seconds)
                return
            except asyncio.TimeoutError:
                logger.debug("[MacroBriefScheduler] Startup delay elapsed without stop signal.")

        if self._running and not self._stop_event.is_set() and self.is_active_mode():
            from monika.application.orchestrator.startup_choreography import wait_cancellable_event

            for ev_attr in ("_initial_scrape_complete", "_initial_macro_complete"):
                ev = getattr(self, ev_attr, None)
                if isinstance(ev, asyncio.Event) and not ev.is_set():
                    if not await wait_cancellable_event(ev, timeout=90.0, stop_events=(self._stop_event,)):
                        return
            try:
                dq_cfg = self.settings.get("data_quality", {}) if isinstance(self.settings, dict) else {}
                tr_cfg = self.settings.get("trading", {}) if isinstance(self.settings, dict) else {}
                max_age = float(
                    dq_cfg.get("brief_validity_hours")
                    or dq_cfg.get("max_brief_age_analysis_hours")
                    or tr_cfg.get("brief_max_age_hours")
                    or 12.0
                )
                if not await self._has_fresh_brief(max_age):
                    await self.run_once(forced=True, trigger="startup_catchup")
            except asyncio.CancelledError:
                raise
            except Exception as err:
                logger.warning(f"[MacroBriefScheduler] Startup brief catch-up check failed: {err}")

        while self._running and not self._stop_event.is_set():
            try:
                await wall_clock.sleep_until_next(
                    self.times_local,
                    self.timezone,
                    label="MacroBriefScheduler",
                    shutdown_event=self._stop_event,
                )
                if not self._running or self._stop_event.is_set():
                    break
                if self.is_active_mode():
                    await self.run_once(forced=False, trigger="scheduled")
            except asyncio.CancelledError:
                raise
            except Exception as err:
                logger.error(f"[MacroBriefScheduler] Loop error: {err}", exc_info=True)
                try:
                    await asyncio.wait_for(
                        self._stop_event.wait(),
                        timeout=min(60.0, max(0.01, self._startup_delay_seconds)),
                    )
                    break
                except asyncio.TimeoutError:
                    logger.debug("[MacroBriefScheduler] Backoff wait elapsed; resuming schedule loop.")

    async def stop(self) -> None:
        """Signal loop termination."""
        self._running = False
        self._stop_event.set()
        logger.info("[MacroBriefScheduler] Stopped.")

    async def aclose(self) -> None:
        """Async close alias for orchestrator shutdown lifecycle."""
        await self.stop()


__all__ = ["DEFAULT_GLOBAL_BRIEF_TIMES_LOCAL", "MacroBriefScheduler"]
