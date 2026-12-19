# ==============================================================================
# File: scheduler/trigger_checker.py
# ==============================================================================

"""
Trigger Checker: Pemantauan presisi tinggi (interval pendek).

Fungsi:
Mengecek kondisi 'pending' triggers (price level, indikator, time) dengan
pencocokan angka murni, TANPA memanggil model AI. Jika terpenuhi, trigger 'fired'
dan barulah re-analisis (Stage 2) dipicu untuk aset tersebut.
"""

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, AsyncContextManager, Optional

from monika.application.scheduler import _trigger_actions, _trigger_evaluators
from monika.core.config.strategy_profiles import is_classic_stage2_disabled
from monika.core.primitives import clock as clock
from monika.core.primitives.async_locks import LoopBoundAsyncLock
from monika.domain.ports.scheduler_trigger_store_port import SchedulerTriggerStorePort

logger = logging.getLogger("TradingAgent.TriggerChecker")


def _trigger_store() -> SchedulerTriggerStorePort:
    from monika.core.container import resolve_port

    return resolve_port("scheduler_trigger_store", SchedulerTriggerStorePort)


def get_session(*, read_only: bool = False) -> AsyncContextManager[Any]:
    """Open a managed persistence transaction via SchedulerTriggerStorePort."""
    return _trigger_store().open_tx(read_only=read_only)


async def safe_commit(session: Any, label: str = "") -> None:
    """Commit transaction safely via SchedulerTriggerStorePort."""
    await _trigger_store().commit_tx(session, label=label)


class TriggerChecker:
    """
    Mengevaluasi triggers. Jika terpenuhi -> fired -> re-analisis aset.
    """

    def __init__(
        self, settings: dict, per_asset_stage=None, execution_service=None, cycle_scheduler=None, recovery_event=None
    ):
        """
        Args:
            settings:          Dictionary konfigurasi lengkap.
            per_asset_stage:   Instance PerAssetStage. Jika diberikan, trigger yang 'fired'
                               akan memicu ulang analisis AI untuk simbol tersebut.
            execution_service: Instance ExecutionService untuk mengeksekusi keputusan trading.
            cycle_scheduler:   Instance GraphCycleScheduler opsional untuk delegasi eksekusi graf.
            recovery_event:    Optional[asyncio.Event] untuk sinkronisasi post-restart recovery.
        """
        sched_cfg = settings.get("trading", {}).get("schedule", {})
        trigger_cfg = settings.get("trading", {}).get("trigger_checker", {})
        self.interval_minutes: float = sched_cfg.get("trigger_check_minutes", 2)
        self.max_age_hours: float = float(trigger_cfg.get("max_trigger_age_hours", 18.0))
        self.settings = settings
        self._per_asset = per_asset_stage
        self._execution_service = execution_service
        self._cycle_scheduler = cycle_scheduler
        self._recovery_event = recovery_event
        self._running = False
        self._background_tasks: set[asyncio.Task] = set()
        self._reanalyzing_symbols: set[str] = set()
        self._stop_event = asyncio.Event()

    @property
    def _mt5(self):
        if self._cycle_scheduler and hasattr(self._cycle_scheduler, "_mt5") and self._cycle_scheduler._mt5:
            return self._cycle_scheduler._mt5
        if self._execution_service:
            return getattr(self._execution_service, "mt5_client", None) or getattr(self._execution_service, "mt5", None)
        return None

    @property
    def execution_service(self):
        return self._execution_service

    @property
    def dry_run(self) -> bool:
        if self._cycle_scheduler and hasattr(self._cycle_scheduler, "dry_run"):
            return self._cycle_scheduler.dry_run
        if self._execution_service and hasattr(self._execution_service, "dry_run"):
            return self._execution_service.dry_run
        return False

    @property
    def asset_universe(self) -> list:
        if self._cycle_scheduler and hasattr(self._cycle_scheduler, "asset_universe"):
            return self._cycle_scheduler.asset_universe
        return self.settings.get("trading", {}).get("asset_universe") or self.settings.get("trading", {}).get(
            "symbols", []
        )

    async def run_once(self) -> dict:
        """
        Satu iterasi: cek semua pending trigger & evaluasi.

        Returns:
            Dict hasil cek (jumlah fired, aset direanalisis, dll).
        """
        if not hasattr(self, "_run_lock"):
            self._run_lock = LoopBoundAsyncLock()
        async with self._run_lock:
            return await self._run_once_locked()

    async def _run_once_locked(self) -> dict:
        async with get_session() as session:
            await self._expire_stale_triggers(session)
            pending = await self._get_pending_triggers(session)

        if not pending:
            logger.debug("No pending triggers found")
            return {"checked": 0, "fired": 0, "symbols_reanalyzed": []}

        logger.info(f"Checking {len(pending)} pending triggers...")
        fired_count = 0
        reanalyzed: list[str] = []

        store = _trigger_store()
        for trigger in pending:
            try:
                eval_result = await self._evaluate_trigger(trigger)
                if eval_result == "invalid":
                    async with get_session() as session:
                        await store.update_trigger_status(trigger_id=trigger.id, status="invalid", tx=session)
                        await safe_commit(session, label="trigger_invalid")
                    continue
                elif eval_result == "expired":
                    async with get_session() as session:
                        await store.update_trigger_status(trigger_id=trigger.id, status="expired", tx=session)
                        await safe_commit(session, label="trigger_expired")
                    continue
                elif eval_result is True:
                    is_exit_or_cancel_trigger = trigger.trigger_type in (
                        "force_close",
                        "cancel_pending",
                        "order_ttl",
                        "cancel_pending_order",
                    )
                    if not is_exit_or_cancel_trigger and trigger.trigger_type != "event_rule":
                        still_valid = await _trigger_actions.validate_non_exit_trigger_with_decision_model(
                            self, trigger, store
                        )
                        if not still_valid:
                            continue

                    if trigger.trigger_type == "force_close":
                        closed_ok = await self._handle_force_close(trigger)
                        if not closed_ok:
                            continue
                        async with get_session() as session:
                            symbol = await self._fire_trigger(session, trigger)
                        fired_count += 1
                    else:
                        if trigger.trigger_type in ("cancel_pending", "order_ttl", "cancel_pending_order"):
                            cancel_ok = await self._handle_cancel_pending_order(trigger)
                            if not cancel_ok:
                                logger.warning(
                                    f"[TriggerChecker] Cancel pending order failed for trigger {trigger.id}; will retry."
                                )
                                continue
                        async with get_session() as session:
                            claim_fn = getattr(store, "claim_trigger_for_execution", None)
                            if callable(claim_fn):
                                import inspect as _inspect

                                claim_res = claim_fn(
                                    trigger_id=trigger.id,
                                    allowed_statuses=("pending",),
                                    new_status="fired",
                                    fired_at=datetime.now(timezone.utc),
                                    tx=session,
                                )
                                claimed = bool(await claim_res if _inspect.isawaitable(claim_res) else claim_res)
                                if not claimed:
                                    logger.info(
                                        f"[TriggerChecker] Skipping trigger {trigger.id}: already claimed concurrently."
                                    )
                                    continue
                            symbol = await self._fire_trigger(session, trigger)
                        fired_count += 1

                    await _trigger_actions.dispatch_fired_trigger_actions(self, trigger, symbol, store, reanalyzed)

            except Exception as e:
                logger.error(f"Error evaluating trigger id={trigger.id}: {e}")

        if fired_count:
            logger.info(f"Trigger check complete: {fired_count}/{len(pending)} fired | re-analyzed: {reanalyzed}")

        invalidation_alerts = await self.check_invalidation_conditions()

        return {
            "checked": len(pending),
            "fired": fired_count,
            "symbols_reanalyzed": reanalyzed,
            "invalidation_alerts": invalidation_alerts,
        }

    async def check_invalidation_conditions(self) -> list[dict]:
        return await _trigger_actions.check_invalidation_conditions(self)

    async def start(self) -> None:
        """Looping trigger check (continuous)."""
        self._running = True
        logger.info(f"Trigger checker starting (interval: {self.interval_minutes}m)")

        if self._recovery_event:
            logger.info("[TriggerChecker] Waiting for recovery event before first check pass...")
            try:
                await asyncio.wait_for(self._recovery_event.wait(), timeout=180.0)
                logger.info("[TriggerChecker] Recovery complete, starting trigger check loop.")
            except asyncio.TimeoutError:
                logger.warning("[TriggerChecker] Recovery event wait timed out (180s). Proceeding anyway.")

        while self._running:
            try:
                result = await self.run_once()
                if result["fired"] > 0:
                    logger.info(f"Fired {result['fired']} triggers this pass")
            except Exception as e:
                logger.error(f"Trigger check loop error: {e}")

            sleep_duration = self.interval_minutes * 60
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=sleep_duration)
                break
            except asyncio.TimeoutError:
                logger.debug("TriggerChecker %ss sleep elapsed.", sleep_duration)

    check_once = run_once

    def stop(self) -> None:
        self._running = False
        self._stop_event.set()
        for task in list(self._background_tasks):
            if not task.done():
                task.cancel()
        logger.info("Trigger checker stop requested.")

    async def _handle_force_close(self, trigger: Any) -> bool:
        return await _trigger_actions.handle_force_close(self, trigger)

    async def _handle_cancel_pending_order(self, trigger: Any) -> bool:
        return await _trigger_actions.handle_cancel_pending_order(self, trigger)

    def _spawn_background_reanalysis(self, symbol: str) -> None:
        """Spawn background reanalysis task with reference retention and deduplication."""
        if symbol in self._reanalyzing_symbols:
            logger.info(f"Background re-analysis for {symbol} already running, skipping duplicate.")
            return
        self._reanalyzing_symbols.add(symbol)
        task = asyncio.create_task(self._background_reanalysis(symbol))
        self._background_tasks.add(task)
        task.add_done_callback(lambda t: (self._background_tasks.discard(t), self._reanalyzing_symbols.discard(symbol)))

    async def _background_reanalysis(self, symbol: str) -> None:
        """Run Stage 2 re-analysis in background without blocking execution path."""
        if not self._per_asset or is_classic_stage2_disabled(self.settings):
            return
        try:
            cycle_lock = getattr(self._cycle_scheduler, "_cycle_lock", None) if self._cycle_scheduler else None
            if cycle_lock:
                async with cycle_lock:
                    async with get_session() as session:
                        await self._per_asset.run_one(session, symbol, bypass_prescreen=True, skip_cooldown=True)
            else:
                async with get_session() as session:
                    await self._per_asset.run_one(session, symbol, bypass_prescreen=True, skip_cooldown=True)
        except Exception as e:
            logger.error(f"Background re-analysis failed for {symbol}: {e}")
        finally:
            self._reanalyzing_symbols.discard(symbol)

    async def _expire_stale_triggers(self, session: Any) -> int:
        """Batch auto-expire stale triggers that exceeded max_age_hours."""
        cutoff_time = datetime.now(timezone.utc) - timedelta(hours=self.max_age_hours)
        expired_count = await _trigger_store().expire_stale_triggers(
            cutoff_time=cutoff_time,
            trigger_types=["price_level", "indicator", "news"],
            tx=session,
        )
        if expired_count > 0:
            logger.info(f"Auto-expired {expired_count} stale pending triggers (age > {self.max_age_hours}h)")
        return expired_count

    async def _get_pending_triggers(self, session: Any) -> list[Any]:
        """Ambil pending triggers with eagerly loaded analysis relationship."""
        return await _trigger_store().list_pending_triggers_with_analysis(tx=session)

    async def _fire_trigger(self, session: Any, trigger: Any) -> Optional[str]:
        return await _trigger_actions.fire_trigger(session, trigger)

    async def _evaluate_trigger(self, trigger: Any) -> "bool | str":
        return await _trigger_evaluators.evaluate_trigger(self, trigger)

    def _check_macro_event(self, trigger: Any, condition: dict) -> "bool | str":
        return _trigger_evaluators.check_macro_event(trigger, condition)

    async def _check_price_level(self, trigger: Any, condition: dict) -> "bool | str":
        return await _trigger_evaluators.check_price_level(self, trigger, condition)

    async def _check_indicator(self, trigger: Any, condition: dict) -> "bool | str":
        return await _trigger_evaluators.check_indicator(trigger, condition, checker=self)

    @staticmethod
    def _check_time(trigger: Any, condition: dict) -> "bool | str":
        return _trigger_evaluators.check_time(trigger, condition)

    @staticmethod
    def _trigger_age_exceeded(trigger: Any, max_hours: float) -> bool:
        return _trigger_evaluators.trigger_age_exceeded(trigger, max_hours)

    async def validate_trigger_with_decision_model(
        self,
        trigger: Any,
        current_price: Optional[float] = None,
        symbol: Optional[str] = None,
        macro_context: Optional[str] = None,
    ) -> dict:
        return await _trigger_evaluators.validate_trigger_with_decision_model(
            self,
            trigger,
            current_price=current_price,
            symbol=symbol,
            macro_context=macro_context,
        )
