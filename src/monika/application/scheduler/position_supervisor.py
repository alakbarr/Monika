"""
Unified Position Supervisor (Phase 8 - I1).
Consolidates MT5 position polling into a single high-efficiency supervisor loop,
distributing consistent position snapshots to specialized evaluators without polling contention.
"""

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from monika.core.primitives.async_locks import LoopBoundAsyncLock
from monika.core.primitives.async_tasks import cancel_and_await_task

logger = logging.getLogger("TradingAgent.Scheduler.PositionSupervisor")


class PositionSupervisor:
    """Unified supervisor for position polling, health distribution, and evaluator coordination."""

    def __init__(
        self,
        mt5_client: Any,
        settings: Optional[dict] = None,
        poll_interval_seconds: float = 10.0,
        recovery_event: Optional[asyncio.Event] = None,
    ):
        self.mt5_client = mt5_client
        self.settings = settings or {}
        self.poll_interval = poll_interval_seconds
        self._recovery_event = recovery_event

        self._running = False
        self._stop_event = asyncio.Event()
        self._task: Optional[asyncio.Task] = None
        self._latest_positions: List[Dict[str, Any]] = []
        self._latest_account_info: Optional[Dict[str, Any]] = None
        self._last_poll_time: Optional[datetime] = None
        self._evaluators: Dict[str, Callable[[List[Dict[str, Any]], Optional[Dict[str, Any]]], Any]] = {}
        self._lock = LoopBoundAsyncLock()
        trail_cfg = self.settings.get("trading", {}).get("trailing_stop") or self.settings.get("trailing_stop") or {}
        self.trailing_stop_enabled = bool(trail_cfg.get("enabled", True))
        self.sleeve_exit_engine_enabled = bool(trail_cfg.get("sleeve_exit_engine_enabled", True))

    def register_evaluator(
        self,
        name: str,
        callback: Callable[[List[Dict[str, Any]], Optional[Dict[str, Any]]], Any],
    ) -> None:
        """Register a downstream evaluator to receive latest position snapshots."""
        self._evaluators[name] = callback
        logger.info(f"[PositionSupervisor] Registered evaluator: {name}")

    def unregister_evaluator(self, name: str) -> None:
        """Remove an evaluator from dispatch list."""
        self._evaluators.pop(name, None)

    async def get_latest_snapshot(self) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]], Optional[datetime]]:
        """Return the latest cached positions and account info."""
        async with self._lock:
            return (
                list(self._latest_positions),
                dict(self._latest_account_info) if self._latest_account_info else None,
                self._last_poll_time,
            )

    async def poll_once(self) -> None:
        """Fetch positions and account info once and distribute to evaluators."""
        if not self.mt5_client:
            return

        try:
            async with asyncio.timeout(10.0):
                connected = await self.mt5_client.is_connected() if hasattr(self.mt5_client, "is_connected") else True
                if not connected:
                    return

                positions = (
                    await self.mt5_client.get_open_positions() if hasattr(self.mt5_client, "get_open_positions") else []
                )
                account_info = (
                    await self.mt5_client.get_account_info() if hasattr(self.mt5_client, "get_account_info") else None
                )

            async with self._lock:
                self._latest_positions = positions or []
                self._latest_account_info = account_info
                self._last_poll_time = datetime.now(timezone.utc)

            # Distribute snapshot to registered evaluators concurrently via asyncio.gather
            import inspect

            pos_snap = list(self._latest_positions)
            acct_snap = dict(self._latest_account_info) if self._latest_account_info else None

            async def _run_eval(name: str, fn: Callable[[List[Dict[str, Any]], Optional[Dict[str, Any]]], Any]) -> None:
                eval_t0 = time.monotonic()
                try:
                    async with asyncio.timeout(30.0):
                        if inspect.iscoroutinefunction(fn):
                            await fn(pos_snap, acct_snap)
                        else:
                            res = fn(pos_snap, acct_snap)
                            if inspect.isawaitable(res):
                                await res
                except Exception as eval_err:
                    elapsed_s = time.monotonic() - eval_t0
                    eval_detail = f"{type(eval_err).__name__}: {eval_err}" if str(eval_err) else type(eval_err).__name__
                    logger.warning(
                        f"[PositionSupervisor] Evaluator '{name}' raised error: {eval_detail} (elapsed={elapsed_s:.2f}s)"
                    )

            if self._evaluators:
                await asyncio.gather(*(_run_eval(n, fn) for n, fn in list(self._evaluators.items())))
                sig = (len(pos_snap), len(self._evaluators), "completed")
                now_m = time.monotonic()
                prev_sig = getattr(self, "_last_report_sig", None)
                prev_mono = float(getattr(self, "_last_report_mono", 0.0))
                if sig != prev_sig or (now_m - prev_mono) >= 300.0:
                    self._last_report_sig = sig
                    self._last_report_mono = now_m
                    from monika.application.services.agent_room_service import AgentRoomService

                    await AgentRoomService.emit_domain_report_safe(
                        group_id="portfolio_manager",
                        agent_role="portfolio_synthesis",
                        title="Position Supervisor Poll",
                        summary=f"positions={len(pos_snap)} evaluators={len(self._evaluators)}",
                        status="completed",
                    )

        except TimeoutError:
            logger.warning("[PositionSupervisor] Poll cycle timed out after 10.0s (MT5 IPC busy/stalled).")
            from monika.application.services.agent_room_service import AgentRoomService

            await AgentRoomService.emit_domain_report_safe(
                group_id="portfolio_manager",
                agent_role="portfolio_synthesis",
                title="Position Supervisor Timeout",
                summary="MT5 poll timed out after 10.0s",
                status="failed",
            )
        except Exception as e:
            err_detail = f"{type(e).__name__}: {e}" if str(e) else type(e).__name__
            logger.error(f"[PositionSupervisor] Poll cycle error: {err_detail}", exc_info=True)

    async def start(self) -> None:
        """Start background polling loop after optional recovery barrier."""
        self._running = True
        if self._recovery_event is not None and not self._recovery_event.is_set():
            try:
                await asyncio.wait_for(self._recovery_event.wait(), timeout=180.0)
            except asyncio.TimeoutError:
                logger.warning("[PositionSupervisor] Recovery barrier timed out after 180s; proceeding.")
        logger.info(f"[PositionSupervisor] Starting supervisor loop (interval={self.poll_interval}s)")
        while self._running and not self._stop_event.is_set():
            await self.poll_once()
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.poll_interval)
            except asyncio.TimeoutError:
                logger.debug("[PositionSupervisor] Poll wait interval elapsed.")

    async def stop(self) -> None:
        """Gracefully stop background loop."""
        self._running = False
        self._stop_event.set()
        await cancel_and_await_task(self._task, name="position_supervisor.loop", logger=logger)
        logger.info("[PositionSupervisor] Supervisor stopped.")
