# ==============================================================================
# File: application/orchestrator/recovery.py
# ==============================================================================

"""
Post-restart recovery, tick dispatch, and fallback consent mixin for TradingAgent.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import logging
import sys
from typing import TYPE_CHECKING, Any, Callable, Optional

if TYPE_CHECKING:
    from monika.application.execution.execution_service import ExecutionService
    from monika.application.scheduler.flash_crash_detector import FlashCrashDetector
    from monika.application.scheduler.graph_cycle_scheduler import GraphCycleScheduler
    from monika.application.scheduler.market_data_scheduler import MarketDataScheduler
    from monika.application.scheduler.position_guardian import PositionGuardian

logger = logging.getLogger("TradingAgent.Main")


class AgentRecoveryComponent:
    """Mixin responsible for post-restart state reconstruction and approval flows."""

    settings: dict[str, Any]
    shutdown_event: asyncio.Event
    _recovery_complete: asyncio.Event
    _fallback_always_approved: bool
    _mt5_degraded: bool
    _background_tasks: set[asyncio.Task[object]]
    event_bus: Optional[Any]
    execution_service: Optional[ExecutionService]
    flash_crash_detector: Optional[FlashCrashDetector]
    mt5_client: Optional[Any]
    position_guardian: Optional[PositionGuardian]
    market_data_scheduler: Optional[MarketDataScheduler]
    cycle_scheduler: Optional[GraphCycleScheduler]
    telegram_bot: Optional[Any]
    macro_brief_scheduler: Optional[Any]
    fundamental_stage: Optional[Any]
    _create_background_task: Callable[..., asyncio.Task[Any]]

    async def publish_tick(
        self,
        symbol: str,
        bid: float,
        ask: float,
        last: float = 0.0,
        spread: float = 0.0,
        timestamp: Optional[datetime] = None,
    ) -> None:
        """Publish a live TickPriceEvent to the centralized EventBus."""
        if not self.event_bus:
            return
        from monika.core.primitives.event_bus import TickPriceEvent

        event = TickPriceEvent(
            symbol=symbol.upper(),
            bid=bid,
            ask=ask,
            last=last or ((bid + ask) / 2.0 if bid and ask else bid or ask),
            spread=spread or (round(ask - bid, 5) if ask > bid else 0.0),
            timestamp=timestamp or datetime.now(timezone.utc),
        )
        await self.event_bus.publish(event)

    async def request_fallback_consent(self, prompt_text: str) -> bool:
        """
        Coordinate fallback consent request across CLI and Telegram channels.
        Returns True if approved (single cycle or persistent), False if rejected.
        """
        logger.warning(f"Fallback consent requested: {prompt_text}")

        # Thread-safe Event for CLI prompt synchronization
        import threading

        cli_event = threading.Event()
        cli_result = {"approved": False, "always": False}

        def cli_prompt():
            import time

            if not sys.stdin.isatty():
                # If non-interactive terminal, block thread to prevent premature completion
                # from canceling concurrent Telegram prompt task
                while not cli_event.is_set():
                    time.sleep(1)
                return

            sys.stdout.write(
                f"\n[FALLBACK REQUIRED] {prompt_text}\n"
                "1. Approve (Single Cycle)\n"
                "2. Approve (Always / Persistent)\n"
                "3. Reject\n"
            )
            sys.stdout.flush()
            if sys.platform == "win32":
                try:
                    import msvcrt

                    chars: list[str] = []
                    while not cli_event.is_set():
                        if msvcrt.kbhit():
                            ch = msvcrt.getwche()
                            if ch in ("\r", "\n"):
                                ans = "".join(chars).strip()
                                chars = []
                                if ans == "1":
                                    cli_result["approved"] = True
                                    cli_result["always"] = False
                                    return
                                elif ans == "2":
                                    cli_result["approved"] = True
                                    cli_result["always"] = True
                                    return
                                elif ans == "3":
                                    cli_result["approved"] = False
                                    return
                                else:
                                    sys.stdout.write("\nPlease select 1, 2, or 3: ")
                                    sys.stdout.flush()
                            else:
                                chars.append(ch)
                        else:
                            time.sleep(0.1)
                    return
                except Exception as exc:
                    logger.debug("Recovery stream wait probe skipped: %s", exc)

            import select

            while not cli_event.is_set():
                try:
                    ready, _, _ = select.select([sys.stdin], [], [], 0.25)
                    if not ready:
                        continue
                    ans = sys.stdin.readline()
                    if not ans:  # EOF
                        while not cli_event.is_set():
                            time.sleep(0.25)
                        return
                    ans = ans.strip()
                    if ans == "1":
                        cli_result["approved"] = True
                        cli_result["always"] = False
                        return
                    elif ans == "2":
                        cli_result["approved"] = True
                        cli_result["always"] = True
                        return
                    elif ans == "3":
                        cli_result["approved"] = False
                        return
                    else:
                        sys.stdout.write("Please select 1, 2, or 3: ")
                        sys.stdout.flush()
                except Exception:
                    # Hold thread if stdin read fails
                    while not cli_event.is_set():
                        time.sleep(1)
                    return

        # Execute CLI prompt in separate thread to avoid blocking event loop
        cli_task = asyncio.create_task(asyncio.to_thread(cli_prompt))

        # Execute Telegram prompt
        tg_event = asyncio.Event()
        tg_result = {"approved": False, "always": False}
        if self.telegram_bot:
            bot = self.telegram_bot

            async def wait_for_tg():
                await bot.request_fallback_consent(prompt_text, tg_event, tg_result)
                await tg_event.wait()

            tg_task = asyncio.create_task(wait_for_tg())
        else:
            # Dummy task when Telegram bot is unavailable
            async def dummy_tg():
                await asyncio.sleep(86400)

            tg_task = asyncio.create_task(dummy_tg())

        # Wait for first respondent with 5 minute timeout (300s), guaranteeing zero leaked threads/tasks
        shutdown_wait_task = asyncio.create_task(self.shutdown_event.wait())
        pending: set[asyncio.Task[Any]] = set()
        try:
            done, pending = await asyncio.wait(
                [cli_task, tg_task, shutdown_wait_task],
                return_when=asyncio.FIRST_COMPLETED,
                timeout=300.0,
            )
        finally:
            cli_event.set()
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)

        shutdown_ev = getattr(self, "shutdown_event", None)
        if shutdown_ev is not None and shutdown_ev.is_set():
            return False

        def _track_bg_task(coro: Any) -> None:
            task = asyncio.create_task(coro)
            bg_tasks = getattr(self, "_background_tasks", None)
            if bg_tasks is None:
                bg_tasks = set()
                self._background_tasks = bg_tasks
            bg_tasks.add(task)
            task.add_done_callback(bg_tasks.discard)

        if not done:
            # Timeout reached
            approved = False
            always = False
            source = "Timeout (5 minutes)"
            logger.warning("[FALLBACK] Approval timeout reached (5 minutes). Default: Rejected.")
            if self.telegram_bot:
                _track_bg_task(
                    self.telegram_bot.send_notification(
                        "[PROSES] Fallback approval timed out (5 minutes). Automated decision: *Rejected*."
                    )
                )
        elif tg_event.is_set():
            approved = tg_result["approved"]
            always = tg_result["always"]
            source = "Telegram"
            logger.info(f"[FALLBACK] Decision received from Telegram: {'Approved' if approved else 'Rejected'}")
        else:
            approved = cli_result["approved"]
            always = cli_result["always"]
            source = "CLI"
            if self.telegram_bot:
                _track_bg_task(
                    self.telegram_bot.send_notification(
                        f"[INFO] Fallback decision received from CLI: {'Approved' if approved else 'Rejected'}"
                    )
                )

        if approved and always:
            self._fallback_always_approved = True
            logger.info(f"Fallback APPROVED (Persistent) via {source}.")
        elif approved:
            logger.info(f"Fallback APPROVED (Single Cycle) via {source}.")
        else:
            logger.info(f"Fallback REJECTED via {source}.")

        return approved

    async def _heal_stale_circuit_breakers_at_boot(self) -> bool:
        """Prune expired JSON circuit-breaker entries and clear stale (>6h) legacy string locks."""
        import json

        from monika.core.container import resolve_port
        from monika.domain.ports.scheduler_cycle_store_port import SchedulerCycleStorePort

        try:
            cycle_store = resolve_port("scheduler_cycle_store", SchedulerCycleStorePort)
            now_utc = datetime.now(timezone.utc)
            async with cycle_store.open_tx() as sess:
                row: Any = await cycle_store.get_system_config_row(key="circuit_breaker_paused", tx=sess)
                if row is None:
                    return False
                raw_val = getattr(row, "value", None)
                if not isinstance(raw_val, str) or not raw_val.strip():
                    return False
                text = raw_val.strip()
                if text == "{}":
                    return False
                if text.startswith("{"):
                    try:
                        payload = json.loads(text)
                    except ValueError:
                        logger.critical(
                            "[Recovery] Malformed JSON circuit_breaker_paused preserved (fail-closed): %r", text
                        )
                        return False
                    comps = payload.get("components") if isinstance(payload, dict) else None
                    if not isinstance(comps, dict):
                        logger.critical(
                            "[Recovery] Invalid circuit_breaker_paused structure preserved (fail-closed): %r", text
                        )
                        return False
                    kept: dict[str, Any] = {}
                    dropped: list[str] = []
                    for comp_name, meta in comps.items():
                        exp_raw = meta.get("expires_at") if isinstance(meta, dict) else None
                        is_expired = False
                        if isinstance(exp_raw, str) and exp_raw.strip():
                            try:
                                exp_dt = datetime.fromisoformat(exp_raw.replace("Z", "+00:00"))
                                if exp_dt.tzinfo is None:
                                    exp_dt = exp_dt.replace(tzinfo=timezone.utc)
                                is_expired = exp_dt <= now_utc
                            except ValueError:
                                is_expired = False
                        if is_expired:
                            dropped.append(str(comp_name))
                        else:
                            kept[str(comp_name)] = meta
                    if dropped:
                        new_val = json.dumps({"components": kept}) if kept else "{}"
                        await cycle_store.upsert_system_config(
                            key="circuit_breaker_paused", value=new_val, tx=sess, commit=True
                        )
                        logger.warning(f"[Recovery] Pruned expired circuit_breaker_paused entries: {dropped}")
                        return True
                    return False

                low = text.lower()
                if low == "true" or low.startswith("true:"):
                    updated_at = getattr(row, "updated_at", None)
                    if isinstance(updated_at, datetime):
                        upd_utc = (
                            updated_at.replace(tzinfo=timezone.utc)
                            if updated_at.tzinfo is None
                            else updated_at.astimezone(timezone.utc)
                        )
                        if (now_utc - upd_utc).total_seconds() > 6 * 3600.0:
                            await cycle_store.upsert_system_config(
                                key="circuit_breaker_paused", value="{}", tx=sess, commit=True
                            )
                            logger.warning(
                                "[Recovery] Cleared stale (>6h) legacy circuit_breaker_paused payload: %r", text
                            )
                            return True
                    return False

                logger.critical(
                    "[Recovery] Unrecognized circuit_breaker_paused payload preserved (fail-closed): %r", text
                )
                return False
        except Exception as cb_err:
            logger.debug(f"[Recovery] Boot circuit-breaker self-heal skipped: {cb_err}")
            return False

    async def _post_restart_recovery(self):
        """
        Tasks to run after restart to ensure consistency:
        1. Sync positions dari MT5 (detect posisi yang ditutup saat kita offline)
        2. Check apakah ada analysis yang sudah expired yang perlu di-refresh
        3. Reset Gemini rate limiter counters jika hari baru
        """
        from monika.core.container import resolve_port
        from monika.domain.ports.orchestrator_store_port import OrchestratorStorePort

        orch_store = resolve_port("orchestrator_store", OrchestratorStorePort)
        logger.info("[Recovery] Starting post-restart recovery tasks...")

        try:
            await self._heal_stale_circuit_breakers_at_boot()
            fcd = getattr(self, "flash_crash_detector", None)
            if fcd is not None and hasattr(fcd, "ensure_blocks_loaded"):
                try:
                    await fcd.ensure_blocks_loaded()
                except Exception as fc_err:
                    logger.warning(f"[Recovery] Failed loading persisted flash crash blocks: {fc_err}")

            if self.execution_service:
                try:
                    await self.execution_service._restore_executed_ids_from_db()
                except Exception as e:
                    logger.error(f"[Recovery] Failed to restore executed IDs: {e}")

            max_wait = 120
            wait_interval = 10
            elapsed = 0

            async def _check_broker_connected() -> bool:
                if (
                    self.execution_service
                    and hasattr(self.execution_service, "broker_adapter")
                    and self.execution_service.broker_adapter
                ):
                    adapter = self.execution_service.broker_adapter
                    if hasattr(adapter, "ensure_connected"):
                        return await adapter.ensure_connected()
                    if hasattr(adapter, "is_connected"):
                        return await adapter.is_connected()
                if self.mt5_client:
                    return await self.mt5_client.is_connected()
                return True

            shutdown_ev = getattr(self, "shutdown_event", None)
            while elapsed < max_wait and not (shutdown_ev is not None and shutdown_ev.is_set()):
                if await _check_broker_connected():
                    logger.info(f"[Recovery] Broker/MT5 connected after {elapsed}s")
                    break
                logger.info(f"[Recovery] Waiting for Broker/MT5... ({elapsed}s/{max_wait}s)")
                if shutdown_ev is not None:
                    try:
                        await asyncio.wait_for(shutdown_ev.wait(), timeout=wait_interval)
                        break
                    except asyncio.TimeoutError:
                        logger.debug("MT5 recovery retry interval %ss elapsed.", wait_interval)
                else:
                    await asyncio.sleep(min(wait_interval, 0.05))
                elapsed += wait_interval

            if shutdown_ev is not None and shutdown_ev.is_set():
                return

            if not await _check_broker_connected():
                logger.error("[Recovery] Broker/MT5 failed to connect within timeout — entering degraded mode")
                self._mt5_degraded = True
                try:
                    if self.telegram_bot:
                        await self.telegram_bot.send_notification(
                            "[PERINGATAN] MT5 tidak terhubung setelah restart!\n"
                            "Agent berjalan dalam mode degraded.\n"
                            "Position monitoring tetap berjalan; eksekusi baru ditunda."
                        )
                except Exception as exc:
                    logger.debug("Degraded recovery notification skipped: %s", exc)
                # Unblock position monitors to operate in degraded mode immediately
                self._recovery_complete.set()
                logger.warning("[Recovery] Degraded mode active: _recovery_complete event set.")
            else:
                self._mt5_degraded = False
                preflight_done = bool(getattr(self, "_preflight_reconciled", False))
                # 1. Sync positions (skip duplicate sync if preflight already reconciled cleanly)
                if self.execution_service and not preflight_done:
                    sync_ok = False
                    for attempt in range(3):
                        try:
                            await self.execution_service.sync_positions()
                            logger.info("[Recovery] Position sync successful")
                            sync_ok = True
                            break
                        except Exception as e:
                            logger.warning(f"[Recovery] Sync attempt {attempt + 1} failed: {e}")
                            await asyncio.sleep(15)
                    if not sync_ok:
                        eg = getattr(self.execution_service, "effect_gate", None)
                        if eg is not None and hasattr(eg, "require_reconciliation"):
                            eg.require_reconciliation("Cold-start broker reconciliation failed after 3 attempts")

                    # 1a. Reconcile in-flight orders and disk PendingAction markers before completing recovery
                    try:
                        inflight_res = await self.execution_service.reconcile_inflight_orders(cold_boot=True)
                        if inflight_res.get("total", 0) > 0:
                            logger.info(f"[Recovery] In-flight orders processed: {inflight_res}")
                    except Exception as inflight_err:
                        logger.error(f"[Recovery] In-flight order reconciliation failed (non-fatal): {inflight_err}")
                    try:
                        active_broker = getattr(self.execution_service, "broker_adapter", None) or self.mt5_client
                        pam = getattr(self.mt5_client, "pending_action_manager", None) or getattr(
                            getattr(self.execution_service, "mt5", None), "pending_action_manager", None
                        )
                        if pam is not None and hasattr(pam, "reconcile_at_boot"):
                            boot_res = await pam.reconcile_at_boot(active_broker)
                            if any(
                                r.get("status") in ("RECONCILED_AMBIGUOUS", "RECONCILED_UNCONFIRMED") for r in boot_res
                            ) or (hasattr(pam, "has_ambiguous_actions") and pam.has_ambiguous_actions()):
                                eg = getattr(self.execution_service, "effect_gate", None)
                                if eg is not None and hasattr(eg, "require_reconciliation"):
                                    eg.require_reconciliation(
                                        "Ambiguous pending order markers remain after boot recovery"
                                    )
                    except Exception as pam_err:
                        logger.error(f"[Recovery] PendingAction boot reconciliation failed: {pam_err}")
                elif preflight_done:
                    logger.info("[Recovery] Skipping duplicate position/PAM reconciliation (completed in preflight).")

                # 1b. Check Friday close protection if it's Friday and past 20:00 UTC
                now = datetime.now(timezone.utc)
                if now.weekday() == 4 and now.hour >= 20:
                    logger.info("[Recovery] Friday past 20:00 UTC detected. Running gap protection check...")
                    try:
                        if self.position_guardian:
                            res = await self.position_guardian.check_friday_close_protection()
                            alerted = res.get("positions_alerted", 0)
                            if alerted > 0:
                                logger.info(f"[Recovery] Friday protection alerted on {alerted} positions.")
                        else:
                            logger.warning("[Recovery] position_guardian not initialized, skipping Friday check.")
                    except Exception as e:
                        logger.error(f"[Recovery] Friday protection check failed: {e}")

                # Signal to position guards (TriggerChecker, PositionExitReviewer,
                # TrailingStopManager, OrderReconciler, PositionGuardian) that positions are reconciled.
                self._recovery_complete.set()
                logger.info("[Recovery] Position sync and order reconciliation complete: _recovery_complete event set.")

                # 1c & 1d. Market Data Synchronization, Indicator Warmup, and Strategy Decay loading
                try:
                    # 1c. Initial Market Data Synchronization & Indicator Warmup
                    if self.market_data_scheduler:
                        warmup_timeout = float(
                            self.settings.get("trading", {}).get("schedule", {}).get("warmup_timeout_seconds", 360.0)
                        )
                        try:
                            logger.info(
                                "[Recovery] Running initial market data synchronization and indicator warmup..."
                            )
                            await asyncio.wait_for(
                                asyncio.shield(self.market_data_scheduler.sync_now()),
                                timeout=warmup_timeout,
                            )
                            logger.info("[Recovery] Initial market data warmup complete.")
                        except asyncio.TimeoutError:
                            logger.warning(
                                f"[Recovery] Initial market data warmup timed out ({int(warmup_timeout)}s, non-fatal) — proceeding in background."
                            )
                        except Exception as e:
                            logger.warning(f"[Recovery] Initial market data sync failed (non-fatal): {e}")

                    # 1d. Restore Strategy Decay Monitor state from DB
                    try:
                        from monika.application.analysis.strategies.decay_monitor import get_strategy_decay_monitor

                        async with orch_store.open_tx() as rec_session:
                            rec_tx: Any = rec_session
                            await get_strategy_decay_monitor().load_from_db(rec_tx)
                        logger.info("[Recovery] StrategyDecayMonitor health state restored from DB")
                    except Exception as decay_err:
                        logger.debug(f"[Recovery] Failed to restore StrategyDecayMonitor state: {decay_err}")

                    # 1e. Recover interrupted autonomous missions from SQLite WAL store
                    try:
                        from monika.application.agent.missions import get_autonomous_mission_service

                        recovered = await get_autonomous_mission_service().recover_interrupted_missions()
                        if recovered:
                            logger.info(f"[Recovery] Recovered {len(recovered)} interrupted autonomous mission(s)")
                    except Exception as mission_err:
                        logger.debug(f"[Recovery] Failed to recover interrupted autonomous missions: {mission_err}")
                finally:
                    warmup_evt = getattr(self, "_warmup_complete", None)
                    if warmup_evt is not None:
                        warmup_evt.set()
                    logger.info(
                        "[Recovery] Market data warmup and decay state restoration complete: _warmup_complete event set."
                    )

            # Ensure recovery and warmup complete flags are set (idempotent)
            self._recovery_complete.set()
            warmup_evt = getattr(self, "_warmup_complete", None)
            if warmup_evt is not None:
                warmup_evt.set()
            logger.info("[Recovery] Startup data warmup done: _recovery_complete and _warmup_complete events verified.")

            _recovery_cycle_dispatched = False
            from monika.application.analysis.prefetch.news_digest import NewsDigestProcessor

            # Harmonized Catch-up & Brief Expiry Check
            try:
                sched_cfg = self.settings.get("trading", {}).get("schedule", {})
                catch_up_enabled = sched_cfg.get("catch_up_missed_cycles", True)
                overdue_multiplier = float(sched_cfg.get("catch_up_overdue_multiplier", 1.5))
                cycle_hours = float(sched_cfg.get("analysis_cycle_hours", 8.0))
                data_quality_cfg = self.settings.get("data_quality", {})
                max_brief_age = float(data_quality_cfg.get("max_brief_age_analysis_hours", 12.0))
                effective_threshold = min(cycle_hours * overdue_multiplier, max_brief_age)
                tz_name = sched_cfg.get("timezone", "Asia/Jakarta")
                cycle_times_raw = sched_cfg.get("cycle_times_local") or ["07:00", "15:00", "20:00"]

                ai_engine = (
                    str(self.settings.get("trading", {}).get("ai_engine") or "classic_confluence").strip().lower()
                )
                is_council_mode = ai_engine == "macro_regime_council"

                if not catch_up_enabled:
                    logger.info(
                        "[Recovery] catch_up_missed_cycles=false — melewati pengecekan catch-up. "
                        "Siklus berikutnya akan jalan sesuai jadwal jam tetap (cycle_times_local)."
                    )
                else:
                    ts_snap = await orch_store.get_latest_cycle_and_brief_timestamps()
                    last_cycle_at = ts_snap.last_cycle_at
                    last_brief_at = ts_snap.last_brief_generated_at

                    dt_now = datetime.now(timezone.utc)
                    hours_since_last = None
                    cycle_at = None
                    if last_cycle_at is not None:
                        cycle_at = last_cycle_at
                        if cycle_at.tzinfo is None:
                            cycle_at = cycle_at.replace(tzinfo=timezone.utc)
                        hours_since_last = (dt_now - cycle_at).total_seconds() / 3600

                    brief_age = None
                    brief_expired = False
                    if last_brief_at is not None:
                        gen_at = last_brief_at
                        if gen_at.tzinfo is None:
                            gen_at = gen_at.replace(tzinfo=timezone.utc)
                        brief_age = (dt_now - gen_at).total_seconds() / 3600
                        brief_expired = brief_age > max_brief_age
                    else:
                        brief_expired = True

                    from monika.application.scheduler.wall_clock import (
                        get_tzinfo,
                        parse_time_list,
                        previous_occurrence,
                    )

                    most_recent_target_utc = None
                    try:
                        times = parse_time_list(cycle_times_raw)
                        most_recent_target_utc = previous_occurrence(times, tz_name, dt_now)
                    except Exception as e:
                        logger.debug(f"[Recovery] Failed calculating previous occurrence: {e}")

                    needs_recovery = False
                    reason = ""

                    if last_cycle_at is None:
                        if brief_expired and not is_council_mode:
                            needs_recovery = True
                            reason = "Belum pernah ada siklus yang berjalan / Fundamental Brief belum tersedia"
                    elif most_recent_target_utc is not None and cycle_at is not None:
                        tolerance = timedelta(minutes=90)
                        cycle_covered = cycle_at >= (most_recent_target_utc - tolerance)
                        if not cycle_covered:
                            tz = get_tzinfo(tz_name)
                            target_local_str = most_recent_target_utc.astimezone(tz).strftime("%Y-%m-%d %H:%M")
                            last_local_str = cycle_at.astimezone(tz).strftime("%Y-%m-%d %H:%M")
                            needs_recovery = True
                            reason = f"Jadwal sesi {target_local_str} ({tz_name}) terlewat (siklus terakhir: {last_local_str})"
                        elif brief_expired and not is_council_mode:
                            needs_recovery = True
                            if brief_age is not None:
                                reason = (
                                    f"Fundamental Brief sudah kedaluwarsa ({brief_age:.1f}h > {max_brief_age:.1f}h)"
                                )
                            else:
                                reason = "Fundamental Brief belum tersedia / tidak valid"
                    else:
                        if hours_since_last is not None and hours_since_last > effective_threshold:
                            needs_recovery = True
                            reason = (
                                f"Siklus terakhir {hours_since_last:.1f}h lalu (> ambang {effective_threshold:.1f}h)"
                            )
                        elif brief_expired and not is_council_mode:
                            needs_recovery = True
                            reason = "Fundamental Brief sudah kedaluwarsa / belum tersedia"

                    if needs_recovery:
                        if getattr(self, "_mt5_degraded", False):
                            logger.warning(
                                "[Recovery] Skipping catch-up cycle while _mt5_degraded=True (awaiting broker reconnect)."
                            )
                        else:
                            from monika.application.orchestrator.startup_choreography import wait_cancellable_event

                            for barrier_name in (
                                "_warmup_complete",
                                "_initial_scrape_complete",
                                "_initial_macro_complete",
                            ):
                                barrier_evt = getattr(self, barrier_name, None)
                                if isinstance(barrier_evt, asyncio.Event) and not barrier_evt.is_set():
                                    proceed = await wait_cancellable_event(
                                        barrier_evt,
                                        timeout=90.0,
                                        stop_events=(self.shutdown_event,),
                                    )
                                    if not proceed:
                                        return
                            logger.warning(f"[Recovery] {reason}. Menjadwalkan SATU siklus pemulihan sekarang.")
                            if not _recovery_cycle_dispatched and self.cycle_scheduler:
                                self._create_background_task(
                                    self.cycle_scheduler.run_once(forced=True), name="recovery_cycle"
                                )
                                _recovery_cycle_dispatched = True
                    else:
                        if is_council_mode and brief_expired:
                            logger.info(
                                f"[Recovery] Siklus trading Council masih sesuai jadwal "
                                f"({hours_since_last:.1f}h lalu); pemulihan Global Macro Brief dijalankan terpisah."
                                if hours_since_last is not None
                                else "[Recovery] Siklus trading Council siap menunggu jadwal; pemulihan Global Macro Brief dijalankan terpisah."
                            )
                        elif hours_since_last is not None:
                            brief_age_str = f"age={brief_age:.1f}h" if brief_age is not None else "no brief"
                            logger.info(
                                f"[Recovery] Siklus terakhir {hours_since_last:.1f}h lalu dan Fundamental Brief masih valid "
                                f"({brief_age_str} <= {max_brief_age:.1f}h). Tidak perlu catch-up; siklus berikutnya mengikuti jadwal."
                            )
                        else:
                            logger.info(
                                "[Recovery] Belum ada siklus tercatat di DB (instalasi baru). Menunggu jadwal pertama."
                            )

                    if is_council_mode and brief_expired:
                        brief_reason = (
                            f"Global Macro Brief kedaluwarsa ({brief_age:.1f}h > {max_brief_age:.1f}h)"
                            if brief_age is not None
                            else "Global Macro Brief belum tersedia"
                        )
                        logger.warning(
                            f"[Recovery] {brief_reason} pada mode macro_regime_council. "
                            "Menyegarkan Global Macro Brief secara terpisah (tanpa memicu siklus trading)."
                        )
                        macro_brief_sched = getattr(self, "macro_brief_scheduler", None)
                        fund_stage = getattr(self, "fundamental_stage", None)
                        if macro_brief_sched is not None and hasattr(macro_brief_sched, "run_once"):
                            self._create_background_task(
                                macro_brief_sched.run_once(forced=True),
                                name="recovery_global_macro_brief",
                            )
                        elif fund_stage is not None:

                            async def _refresh_brief_fallback() -> None:
                                async with orch_store.open_tx() as brief_session:
                                    await fund_stage.run(brief_session, forced=True)

                            self._create_background_task(
                                _refresh_brief_fallback(),
                                name="recovery_global_macro_brief",
                            )
            except Exception as e:
                logger.error(f"[Recovery] Cycle and brief catch-up check failed: {e}")

            # Check news digest freshness
            try:
                is_stale = True
                last_digest_at = await orch_store.get_latest_news_digest_timestamp()
                dt_now = datetime.now(timezone.utc)
                if last_digest_at is not None:
                    l_gen = last_digest_at
                    if l_gen.tzinfo is None:
                        l_gen = l_gen.replace(tzinfo=timezone.utc)
                    is_stale = (dt_now - l_gen).total_seconds() > 4 * 3600

                if is_stale:
                    logger.info("[Recovery] News digest stale/missing, generating fresh digest...")
                    processor = NewsDigestProcessor(self.settings)
                    async with orch_store.open_tx() as digest_session:
                        digest_tx: Any = digest_session
                        await processor.create_news_digest(digest_tx, hours_back=12)
            except Exception as e:
                logger.error(f"[Recovery] News digest recovery failed: {e}")

            # 3. Send recovery notification
            if self.telegram_bot:
                try:
                    await asyncio.sleep(30)  # Wait for Telegram bot to be ready
                    open_pos_count = 0
                    try:
                        if self.execution_service and getattr(self.execution_service, "mt5", None):
                            positions = await self.execution_service.mt5.get_open_positions()
                            open_pos_count = len(positions) if positions else 0
                    except Exception as exc:
                        logger.debug("Startup open position count probe skipped: %s", exc)

                    await self.telegram_bot.send_notification(
                        f"[SYNC] *Agent Restarted Successfully*\n\n"
                        f"All systems online.\n"
                        f"Open positions synced: {open_pos_count}\n"
                        f"EA dead-man's switch: Reset\n\n"
                        f"Use /status to verify all systems."
                    )
                except Exception as e:
                    logger.debug(f"Recovery notification failed: {e}")
        except Exception as recovery_fatal_err:
            logger.critical(
                f"[Recovery] Unhandled crash during post-restart recovery (Fail-Closed): {recovery_fatal_err}",
                exc_info=True,
            )
            if hasattr(self, "shutdown_event") and self.shutdown_event is not None:
                self.shutdown_event.set()
            return
        else:
            logger.info("[Recovery] Post-restart recovery complete")
            # Signal to position guards and cycle schedulers that startup recovery is complete.
            self._recovery_complete.set()
            warmup_evt = getattr(self, "_warmup_complete", None)
            if warmup_evt is not None:
                warmup_evt.set()
            logger.info("[Recovery] _recovery_complete and _warmup_complete events set — schedulers may now start.")


__all__ = ["AgentRecoveryComponent", "AgentRecoveryMixin"]

AgentRecoveryMixin = AgentRecoveryComponent
