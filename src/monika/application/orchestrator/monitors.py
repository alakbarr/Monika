# ==============================================================================
# File: application/orchestrator/monitors.py
# ==============================================================================

"""
Background monitoring and worker loop mixin for TradingAgent.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
import time
from typing import TYPE_CHECKING, Any, Callable, Coroutine, Optional

if TYPE_CHECKING:
    from monika.application.execution.execution_service import ExecutionService
    from monika.application.scheduler.flash_crash_detector import FlashCrashDetector
    from monika.application.scheduler.graph_cycle_scheduler import GraphCycleScheduler
    from monika.application.scheduler.market_data_scheduler import MarketDataScheduler
    from monika.application.scheduler.order_reconciler import OrderReconciler
    from monika.application.scheduler.position_guardian import PositionGuardian

logger = logging.getLogger("TradingAgent.Main")


class AgentMonitorsComponent:
    """Mixin providing background worker loops and system health monitors."""

    settings: dict[str, Any]
    shutdown_event: asyncio.Event
    _recovery_complete: asyncio.Event
    mt5_client: Optional[Any]
    mt5_health_checker: Optional[Any]
    execution_service: Optional[ExecutionService]
    cycle_scheduler: Optional[GraphCycleScheduler]
    order_reconciler: Optional[OrderReconciler]
    flash_crash_detector: Optional[FlashCrashDetector]
    position_guardian: Optional[PositionGuardian]
    market_data_scheduler: Optional[MarketDataScheduler]
    risk_parameter_reloader: Optional[Any]
    container: Optional[Any]
    publish_tick: Callable[..., Coroutine[Any, Any, None]]

    async def _run_tick_stream_loop(self) -> None:
        """
        Sub-second / low-latency event-driven tick stream publisher.
        Periodically samples live MT5 quotes and broadcasts TickPriceEvents to EventBus subscribers.
        """
        interval = float(self.settings.get("trading", {}).get("schedule", {}).get("tick_stream_interval_seconds", 5.0))
        base_symbols = list(
            self.settings.get("trading", {}).get(
                "asset_universe",
                ["XAUUSD", "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "BTCUSD", "XTIUSD", "XBRUSD"],
            )
        )
        logger.info(f"TickStream loop started (interval: {interval}s, base_symbols: {len(base_symbols)})")

        from monika.core.primitives.tick_coalescer import get_tick_coalescer

        coalescer = get_tick_coalescer()
        last_quote_ts: dict[str, float] = {}

        while not self.shutdown_event.is_set():
            try:
                # Respect either background tick poller thread (_tick_poller_thread) or async task (_poller_task)
                poller_thread = (
                    getattr(self.mt5_client, "_tick_poller_thread", None) if self.mt5_client is not None else None
                )
                poller_task = getattr(self.mt5_client, "_poller_task", None) if self.mt5_client is not None else None
                thread_alive = bool(poller_thread is not None and getattr(poller_thread, "is_alive", lambda: False)())
                task_alive = bool(poller_task is not None and hasattr(poller_task, "done") and not poller_task.done())
                if thread_alive or task_alive:
                    try:
                        await asyncio.wait_for(self.shutdown_event.wait(), timeout=interval)
                    except asyncio.TimeoutError:
                        logger.debug("Main loop monitor sleep interval elapsed.")
                    continue

                if self.mt5_client and await self.mt5_client.is_connected():
                    # Limit polling strictly to asset_universe + active open positions (never 303 closed equities)
                    poll_symbols: list[str] = list(dict.fromkeys(base_symbols))
                    state_cache = getattr(self, "position_state_cache", None)
                    open_syms = getattr(state_cache, "open_symbols", None) if state_cache is not None else None
                    if open_syms:
                        for osym in open_syms:
                            if osym and osym not in poll_symbols:
                                poll_symbols.append(osym)

                    async def _sample_and_publish(sym: str) -> None:
                        if not self.mt5_client:
                            return
                        try:
                            quote = await self.mt5_client.get_current_price(sym)
                            if quote and isinstance(quote, dict):
                                bid = float(quote.get("bid", 0.0) or 0.0)
                                ask = float(quote.get("ask", 0.0) or 0.0)
                                last = float(quote.get("last", 0.0) or 0.0)
                                raw_time = quote.get("time")
                                quote_ts: Optional[float] = None
                                if isinstance(raw_time, datetime):
                                    dt_utc = (
                                        raw_time.replace(tzinfo=timezone.utc)
                                        if raw_time.tzinfo is None
                                        else raw_time.astimezone(timezone.utc)
                                    )
                                    quote_ts = dt_utc.timestamp()
                                elif (
                                    isinstance(raw_time, (int, float))
                                    and not isinstance(raw_time, bool)
                                    and raw_time > 0
                                ):
                                    quote_ts = float(raw_time)
                                if quote_ts is not None:
                                    now_ts = time.time()
                                    if (now_ts - quote_ts) > 259200.0:
                                        logger.debug(
                                            "[TickStream] Dropping stale quote for %s (age=%.0fs)",
                                            sym,
                                            now_ts - quote_ts,
                                        )
                                        return
                                    prev_qts = last_quote_ts.get(sym)
                                    if prev_qts is not None and quote_ts < prev_qts:
                                        logger.debug("[TickStream] Dropping regressed quote timestamp for %s", sym)
                                        return
                                    last_quote_ts[sym] = quote_ts
                                if (bid > 0 or ask > 0) and coalescer.should_emit(sym):
                                    pub_kwargs: dict[str, Any] = {
                                        "symbol": sym,
                                        "bid": bid,
                                        "ask": ask,
                                        "last": last,
                                        "spread": round(ask - bid, 5) if ask > bid else 0.0,
                                    }
                                    if quote_ts is not None:
                                        pub_kwargs["timestamp"] = datetime.fromtimestamp(quote_ts, tz=timezone.utc)
                                    await self.publish_tick(**pub_kwargs)
                        except Exception as e:
                            logger.debug(f"TickStream quote error for {sym}: {e}")

                    for idx in range(0, len(poll_symbols), 48):
                        await asyncio.gather(*[_sample_and_publish(s) for s in poll_symbols[idx : idx + 48]])
            except Exception as e:
                logger.debug(f"TickStream loop error: {e}")

            try:
                await asyncio.wait_for(self.shutdown_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                logger.debug("TickStream monitor sleep interval elapsed.")

    async def _run_flash_crash_detector(self) -> None:
        """Dedicated loop to monitor flash crashes and extreme volatility spikes."""
        from monika.core.container import resolve_port
        from monika.domain.ports.orchestrator_store_port import OrchestratorStorePort

        orch_store = resolve_port("orchestrator_store", OrchestratorStorePort)
        interval = int(
            self.settings.get("trading", {}).get("risk", {}).get("flash_crash", {}).get("check_interval_seconds", 30)
        )
        logger.info(f"Flash Crash detector loop started (interval: {interval}s)")
        if hasattr(self, "_recovery_complete") and self._recovery_complete:
            try:
                await asyncio.wait_for(self._recovery_complete.wait(), timeout=180.0)
            except asyncio.TimeoutError:
                logger.debug("FlashCrash monitor waited 180s for recovery_complete; proceeding.")
        while not self.shutdown_event.is_set():
            try:
                async with orch_store.open_tx() as session:
                    session_tx: Any = session
                    if self.flash_crash_detector:
                        await self.flash_crash_detector.check(session_tx)
            except Exception as e:
                logger.error(f"Flash crash detector loop error: {e}")
            try:
                await asyncio.wait_for(self.shutdown_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                logger.debug("Flash crash monitor sleep interval elapsed.")

    async def _run_whatif_resolver(self) -> None:
        """Dedicated loop to resolve paper what-ifs."""
        check_interval_seconds = 3600  # Every 1 hour
        logger.info("What-If resolver started (interval: 1h)")

        from monika.application.analysis.memory.outcome_linker import OutcomeLinker
        from monika.core.container import resolve_port
        from monika.domain.ports.orchestrator_store_port import OrchestratorStorePort

        orch_store = resolve_port("orchestrator_store", OrchestratorStorePort)
        linker = OutcomeLinker()
        warmup_evt = getattr(self, "_warmup_complete", None)
        if isinstance(warmup_evt, asyncio.Event) and not warmup_evt.is_set():
            from monika.application.orchestrator.startup_choreography import wait_cancellable_event

            if not await wait_cancellable_event(warmup_evt, timeout=180.0, stop_events=(self.shutdown_event,)):
                return

        while not self.shutdown_event.is_set():
            try:
                async with orch_store.open_tx() as session:
                    session_tx: Any = session
                    await linker.process_paper_whatifs(session_tx)
            except Exception as e:
                logger.error(f"Error in What-If resolver loop: {e}")

            try:
                await asyncio.wait_for(self.shutdown_event.wait(), timeout=check_interval_seconds)
                break
            except asyncio.TimeoutError:
                logger.debug("Order reconciler monitor sleep interval elapsed.")

    async def _run_paper_trade_monitor(self) -> None:
        """Dedicated loop to monitor and close paper trades based on price action."""
        from monika.application.agent.monitors import run_paper_trade_monitor

        await run_paper_trade_monitor(self)

    async def _run_micro_playbook_compiler_loop(self) -> None:
        """
        Autonomous micro-playbook compilation loop.
        Evaluates trade memories and promotes high-performing strategies (>=3 consecutive wins or >=65% win rate).
        """
        from monika.application.analysis.memory.skill_evolution import MicroPlaybookCompiler
        from monika.core.container import resolve_port
        from monika.domain.ports.orchestrator_store_port import OrchestratorStorePort

        orch_store = resolve_port("orchestrator_store", OrchestratorStorePort)
        compiler = MicroPlaybookCompiler(self.settings)
        check_interval_seconds = 21600  # Run every 6 hours
        logger.info("Micro-playbook compiler loop started (interval: 6h)")
        warmup_evt = getattr(self, "_warmup_complete", None)
        if isinstance(warmup_evt, asyncio.Event) and not warmup_evt.is_set():
            from monika.application.orchestrator.startup_choreography import wait_cancellable_event

            if not await wait_cancellable_event(warmup_evt, timeout=180.0, stop_events=(self.shutdown_event,)):
                return
        while not self.shutdown_event.is_set():
            try:
                async with orch_store.open_tx() as session:
                    session_tx: Any = session
                    promoted = await compiler.evaluate_and_compile(session_tx, settings=self.settings)
                    if promoted:
                        logger.info(
                            f"[MicroPlaybookCompiler] Promoted {len(promoted)} autonomous micro-playbooks: {promoted}"
                        )
            except Exception as e:
                logger.warning(f"[MicroPlaybookCompiler] Loop iteration error (non-fatal): {e}")
            try:
                await asyncio.wait_for(self.shutdown_event.wait(), timeout=check_interval_seconds)
            except asyncio.TimeoutError:
                logger.debug("MicroPlaybookCompiler sleep interval elapsed.")

    async def _run_skill_curator_loop(self) -> None:
        """
        Autonomous background skill curator loop (MEDIUM-2).
        Periodically audits and archives stale playbooks and deduplicates redundant conditions (every 24 hours).
        """
        from monika.application.analysis.memory.playbook_lifecycle_orchestrator import PlaybookLifecycleOrchestrator
        from monika.core.container import resolve_port
        from monika.domain.ports.orchestrator_store_port import OrchestratorStorePort

        orch_store = resolve_port("orchestrator_store", OrchestratorStorePort)
        orchestrator = PlaybookLifecycleOrchestrator(self.settings)
        check_interval_seconds = 86400  # Run every 24 hours
        logger.info("Skill curator loop started via PlaybookLifecycleOrchestrator (interval: 24h)")
        # Allow daemon startup sequence and trading monitors to fully stabilize before first curation pass
        try:
            await asyncio.wait_for(self.shutdown_event.wait(), timeout=300)
        except asyncio.TimeoutError:
            logger.debug("SkillCurator initial 300s stabilization delay elapsed.")

        while not self.shutdown_event.is_set():
            try:
                async with orch_store.open_tx() as session:
                    session_tx: Any = session
                    res = await orchestrator.run_curation_cycle(session_tx)
                    logger.info(f"[PlaybookLifecycleOrchestrator] Completed cycle: {res}")
            except Exception as e:
                logger.warning(f"[SkillCurator] Loop iteration error (non-fatal): {e}")
            try:
                await asyncio.wait_for(self.shutdown_event.wait(), timeout=check_interval_seconds)
            except asyncio.TimeoutError:
                logger.debug("SkillCurator sleep interval elapsed.")

    async def _run_dashboard(self) -> None:
        """Run the FastAPI dashboard server via injected DashboardServerPort (no interface import)."""
        import inspect

        dashboard_runner = self.container.get("dashboard_runner") if self.container else None
        if callable(dashboard_runner):
            res = dashboard_runner(self)
            if inspect.isawaitable(res):
                await res
            return
        logger.debug("Dashboard runner not registered in ServiceContainer; skipping dashboard server.")

    async def _run_position_sync_loop(self) -> None:
        """
        Periodically sync MT5 positions to DB.
        Runs every 60 seconds — keeps DB positions up-to-date with actual MT5 state.
        """
        if self.order_reconciler and getattr(self.order_reconciler, "is_running", False):
            logger.info("[PositionSync] OrderReconciler is active; skipping standalone PositionSync loop.")
            return

        sync_interval = 60
        while not self.shutdown_event.is_set():
            try:
                if self.execution_service:
                    await self.execution_service.sync_positions()
            except Exception as e:
                logger.debug(f"Position sync error (non-fatal): {e}")
            try:
                await asyncio.wait_for(self.shutdown_event.wait(), timeout=sync_interval)
            except asyncio.TimeoutError:
                logger.debug("Position sync sleep interval elapsed.")

    async def _run_scraper_loop(self) -> None:
        from monika.application.agent.monitors import run_scraper_loop

        await run_scraper_loop(self)

    async def _run_risk_parameter_reloader(self) -> None:
        if hasattr(self, "risk_parameter_reloader") and self.risk_parameter_reloader:
            await self.risk_parameter_reloader.watch_and_reload(self.shutdown_event)

    async def _run_mt5_health_monitor(self) -> None:
        """Monitor MT5 connection health, actively relogin with backoff, and auto-heal market data."""
        consecutive_failures = 0
        max_failures_before_alert = 1
        was_disconnected = False
        next_reconnect_failure = 1
        reconnect_step = 0

        while not self.shutdown_event.is_set():
            try:
                await asyncio.wait_for(self.shutdown_event.wait(), timeout=60)
                break
            except asyncio.TimeoutError:
                logger.debug("MT5HealthMonitor 60s sleep interval elapsed.")
            try:
                if self.mt5_health_checker is not None:
                    is_conn = await self.mt5_health_checker.is_healthy()
                elif (
                    self.execution_service
                    and hasattr(self.execution_service, "broker_adapter")
                    and self.execution_service.broker_adapter
                ):
                    adapter = self.execution_service.broker_adapter
                    if hasattr(adapter, "ensure_connected"):
                        is_conn = await adapter.ensure_connected()
                    elif hasattr(adapter, "is_connected"):
                        is_conn = await adapter.is_connected()
                    else:
                        is_conn = True
                elif self.mt5_client:
                    is_conn = await self.mt5_client.is_connected()
                else:
                    is_conn = True
                if not is_conn:
                    consecutive_failures += 1
                    was_disconnected = True
                    ensure_fn: Any = getattr(self.mt5_client, "ensure_connected", None) if self.mt5_client else None
                    if callable(ensure_fn) and consecutive_failures >= next_reconnect_failure:
                        reconnect_res: Any = ensure_fn()
                        if await reconnect_res:
                            is_conn = True
                        else:
                            delay_cycles = min(5, 2**reconnect_step)
                            next_reconnect_failure = consecutive_failures + delay_cycles
                            reconnect_step = min(3, reconnect_step + 1)
                    if not is_conn:
                        logger.warning(f"MT5 health check failed ({consecutive_failures}/{max_failures_before_alert})")
                        if consecutive_failures == max_failures_before_alert:
                            if self.mt5_health_checker is not None:
                                self.mt5_health_checker.record_failure()
                            from monika.core.container import resolve_port
                            from monika.domain.ports.notification_port import NotificationPort

                            await resolve_port("notification_port", NotificationPort).send_critical(
                                f"[PLUGIN] <b>MT5 Connection Lost</b>\n"
                                f"MT5 has been disconnected for ~{consecutive_failures} minutes.\n"
                                f"[PERINGATAN] EA dead-man switch may trigger in ~2 minutes if not reconnected!\n"
                                f"Price data is stale. Analysis quality is degraded.\n"
                                f"Please check MT5 terminal immediately!"
                            )
                if is_conn:
                    next_reconnect_failure = 1
                    reconnect_step = 0
                    if was_disconnected:
                        # Auto-Healing: Reconnection detected!
                        logger.info(
                            "[MT5HealthMonitor] MT5 reconnected! Triggering instant auto-healing market data sync..."
                        )
                        was_disconnected = False
                        self._mt5_degraded = False
                        if self.mt5_health_checker is not None:
                            self.mt5_health_checker.record_success()
                        if self.execution_service:
                            try:
                                if hasattr(self.execution_service, "sync_positions"):
                                    await self.execution_service.sync_positions()
                                if hasattr(self.execution_service, "reconcile_inflight_orders"):
                                    await self.execution_service.reconcile_inflight_orders()
                                active_broker = (
                                    getattr(self.execution_service, "broker_adapter", None) or self.mt5_client
                                )
                                pam = getattr(self.mt5_client, "pending_action_manager", None) or getattr(
                                    getattr(self.execution_service, "mt5", None), "pending_action_manager", None
                                )
                                has_ambiguous = False
                                if pam is not None and hasattr(pam, "reconcile_at_boot"):
                                    boot_res = await pam.reconcile_at_boot(active_broker)
                                    has_ambiguous = any(
                                        r.get("status") in ("RECONCILED_AMBIGUOUS", "RECONCILED_UNCONFIRMED")
                                        for r in boot_res
                                    ) or bool(hasattr(pam, "has_ambiguous_actions") and pam.has_ambiguous_actions())
                                eg = getattr(self.execution_service, "effect_gate", None)
                                if eg is not None and not has_ambiguous and hasattr(eg, "mark_reconciled"):
                                    eg.mark_reconciled()
                            except Exception as rec_err:
                                logger.warning(f"[MT5HealthMonitor] Reconnect reconciliation warning: {rec_err}")
                        bus = getattr(self, "event_bus", None)
                        if bus is not None:
                            from monika.core.primitives.event_bus import CircuitBreakerEvent

                            await bus.publish(
                                CircuitBreakerEvent(
                                    component="MT5_Account_Integrity",
                                    is_active=False,
                                    reason="MT5 reconnected and account identity verified",
                                )
                            )
                        if self.market_data_scheduler:
                            sync_task = asyncio.create_task(self.market_data_scheduler.sync_now())
                            if not hasattr(self, "_background_tasks") or self._background_tasks is None:
                                self._background_tasks = set()
                            self._background_tasks.add(sync_task)
                            sync_task.add_done_callback(self._background_tasks.discard)
                        try:
                            from monika.core.container import resolve_port
                            from monika.domain.ports.notification_port import NotificationPort

                            await resolve_port("notification_port", NotificationPort).send_info(
                                "[OK] <b>MT5 Reconnected</b> — Market data auto-healing sync dispatched."
                            )
                        except Exception as exc:
                            logger.debug("MT5 reconnect notification skipped: %s", exc)
                    consecutive_failures = 0  # Reset on successful connection
            except Exception as e:
                logger.debug(f"MT5 health monitor error (non-fatal): {e}")

    async def _run_friday_close_monitor(self) -> None:
        """Check setiap 30 menit apakah mendekati Friday close."""
        if hasattr(self, "_recovery_complete") and self._recovery_complete:
            try:
                await asyncio.wait_for(self._recovery_complete.wait(), timeout=180.0)
            except asyncio.TimeoutError:
                logger.debug("Friday close guardian waited 180s for recovery_complete; proceeding.")
        while not self.shutdown_event.is_set():
            now = datetime.now(timezone.utc)
            if now.weekday() == 4 and 20 <= now.hour <= 21:
                if self.position_guardian:
                    await self.position_guardian.check_friday_close_protection()
            try:
                await asyncio.wait_for(self.shutdown_event.wait(), timeout=1800)  # 30 menit
            except asyncio.TimeoutError:
                logger.debug("Friday close guardian 30m sleep elapsed.")

    async def _run_position_guardian_loop(self) -> None:
        """Independent position guardian loop (default 60s, configurable via trading.position_guardian_interval_seconds)."""
        if hasattr(self, "_recovery_complete") and self._recovery_complete:
            try:
                await asyncio.wait_for(self._recovery_complete.wait(), timeout=180.0)
            except asyncio.TimeoutError:
                logger.debug("PositionGuardian waited 180s for recovery_complete; proceeding.")
        guardian_cfg = self.settings.get("trading", {}).get("position_guardian", {})
        interval = int(
            guardian_cfg.get("check_interval_seconds")
            or self.settings.get("trading", {}).get("position_guardian_interval_seconds", 60)
        )
        while not self.shutdown_event.is_set():
            try:
                if self.position_guardian:
                    await self.position_guardian.check_and_protect()
            except Exception as e:
                logger.debug(f"PositionGuardian check failed (non-fatal): {e}")
            try:
                await asyncio.wait_for(self.shutdown_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                logger.debug("PositionGuardian sleep interval elapsed.")

    async def _run_floating_drawdown_monitor(self) -> None:
        """Monitor floating drawdown."""
        from monika.application.agent.monitors import run_floating_drawdown_monitor

        await run_floating_drawdown_monitor(self)

    async def _run_margin_monitor(self) -> None:
        """Monitor account margin level and emit warning when critical (< 200%)."""
        from monika.application.agent.monitors import run_margin_monitor

        await run_margin_monitor(self)

    async def _run_db_health_check(self) -> None:
        """Monitor Database connection pool health."""
        from monika.application.agent.monitors import run_db_health_check

        await run_db_health_check(self)

    async def _run_cache_reaper_loop(self) -> None:
        """Periodic memory reaper loop (60s): evicts expired entries and cleans completed event bus tasks."""
        from monika.application.agent.readonly_replay_cache import ReadOnlyReplayCache

        logger.info("Starting memory cache reaper loop (interval: 60s)")
        while not self.shutdown_event.is_set():
            try:
                cache = ReadOnlyReplayCache.get_instance()
                evicted = cache.reap_expired()
                if evicted > 0:
                    logger.debug(f"[CacheReaper] Reaped {evicted} expired replay cache entries")

                # Clean completed background event bus tasks to prevent task set growth
                eb = getattr(self, "event_bus", None)
                if eb is not None:
                    cleaned_tasks = getattr(eb, "clean_finished_tasks", lambda: 0)()
                    if cleaned_tasks > 0:
                        logger.debug(f"[CacheReaper] Cleaned {cleaned_tasks} finished event tasks")
            except Exception as e:
                logger.debug(f"CacheReaper loop iteration error (non-fatal): {e}")

            try:
                await asyncio.wait_for(self.shutdown_event.wait(), timeout=60.0)
            except asyncio.TimeoutError:
                logger.debug("Health/heartbeat loop 60s sleep elapsed.")

    async def _run_memory_supervisor(self) -> None:
        """24/7 Process RSS Memory Supervisor & Progressive Compactor."""
        from monika.application.agent.monitors.memory_supervisor import (
            DEFAULT_COMPACT_MB,
            DEFAULT_COOLDOWN_SECONDS,
            DEFAULT_HARD_LIMIT_MB,
            DEFAULT_SYSTEM_LOW_RAM_MB,
            DEFAULT_WARN_MB,
            run_memory_supervisor,
        )

        mem_cfg = getattr(self, "settings", {}).get("memory_supervisor", {})
        if isinstance(mem_cfg, dict) and mem_cfg.get("enabled") is False:
            logger.info("[MemorySupervisor] Disabled by configuration.")
            return

        from monika.core.config.settings import get_timesfm_config

        # Adaptive threshold detection: 2.4GB profile applies ONLY when TimesFM runs in-process.
        # In default sidecar mode, main Python process stays compact (~400-700 MB).
        tfm_cfg = get_timesfm_config(getattr(self, "settings", None))
        tfm_enabled = bool(tfm_cfg.get("enabled", True))
        tfm_mode = str(tfm_cfg.get("mode", "sidecar") or "sidecar").strip().lower()
        ml_in_process = tfm_enabled and tfm_mode != "sidecar"

        default_warn = DEFAULT_WARN_MB if ml_in_process else (700.0 if tfm_enabled else 500.0)
        default_compact = DEFAULT_COMPACT_MB if ml_in_process else (950.0 if tfm_enabled else 750.0)
        default_hard = DEFAULT_HARD_LIMIT_MB if ml_in_process else (1400.0 if tfm_enabled else 1000.0)

        warn_mb = float(mem_cfg.get("warn_mb") or default_warn)
        compact_mb = float(mem_cfg.get("compact_mb") or default_compact)
        hard_limit_mb = float(mem_cfg.get("hard_limit_mb") or default_hard)
        interval_seconds = float(mem_cfg.get("interval_seconds") or 30.0)
        cooldown_seconds = float(mem_cfg.get("cooldown_seconds") or DEFAULT_COOLDOWN_SECONDS)
        system_low_ram_mb = float(mem_cfg.get("system_low_ram_mb") or DEFAULT_SYSTEM_LOW_RAM_MB)

        await run_memory_supervisor(
            stop_event=self.shutdown_event,
            interval_seconds=interval_seconds,
            warn_mb=warn_mb,
            compact_mb=compact_mb,
            hard_limit_mb=hard_limit_mb,
            cooldown_seconds=cooldown_seconds,
            system_low_ram_mb=system_low_ram_mb,
        )


__all__ = ["AgentMonitorsComponent", "AgentMonitorsMixin"]

AgentMonitorsMixin = AgentMonitorsComponent
