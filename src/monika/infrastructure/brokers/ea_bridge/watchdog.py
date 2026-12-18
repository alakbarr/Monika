"""
File: execution/ea_bridge/watchdog.py
PR-16: Dual Heartbeat EA Watchdog for Monika.
Actively monitors MQL5 EA heartbeat and trips safety circuits if the broker EA freezes,
disconnects, or fails to write its heartbeat within threshold.
"""

import asyncio
import logging
import time
from typing import Any, Callable, Mapping, Optional

from monika.infrastructure.brokers.ea_bridge.heartbeat_writer import EA_STALE_THRESHOLD_SECONDS, HeartbeatManager

logger = logging.getLogger("TradingAgent.Execution.EAWatchdog")


class EAWatchdog:
    """
    Active watchdog monitoring the EA -> Python heartbeat.
    Ensures that MT5 terminal and MQL5 EA are alive and responsive before allowing trade execution.
    """

    def __init__(
        self,
        heartbeat_manager: Optional[HeartbeatManager] = None,
        stale_threshold_seconds: float = EA_STALE_THRESHOLD_SECONDS,
        check_interval_seconds: float = 15.0,
        on_trip_callback: Optional[Callable[[str], Any]] = None,
        on_recover_callback: Optional[Callable[[], Any]] = None,
        consecutive_failures_threshold: int = 1,
        expected_magic: Optional[int] = None,
        settings: Optional[Mapping[str, Any]] = None,
        startup_grace_seconds: float = 0.0,
    ):
        self.hb_manager = heartbeat_manager or HeartbeatManager(
            expected_magic=expected_magic,
            settings=settings,
        )
        self.expected_magic: Optional[int] = (
            int(expected_magic) if expected_magic is not None else getattr(self.hb_manager, "expected_magic", None)
        )
        self.stale_threshold = stale_threshold_seconds
        self.check_interval = check_interval_seconds
        self.on_trip_callback = on_trip_callback
        self.on_recover_callback = on_recover_callback
        self.consecutive_failures_threshold = max(1, consecutive_failures_threshold)
        self.startup_grace_seconds = max(0.0, float(startup_grace_seconds))
        self._started_at: float = time.monotonic()
        self.paper_trading: bool = False

        self._running = False
        self._stop_event = asyncio.Event()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._is_ea_alive = False  # Fail-closed until first verified heartbeat
        self._last_stale_seconds = -1
        self._consecutive_failures = 0
        self._tripped = False

    @property
    def is_alive(self) -> bool:
        """Returns True if the EA heartbeat is fresh and not tripped."""
        return self._is_ea_alive and not self._tripped

    @property
    def last_stale_seconds(self) -> int:
        return self._last_stale_seconds

    def _dispatch_to_loop(self, callback: Callable[[], Any]) -> None:
        loop = self._loop
        if loop is not None and not loop.is_closed():
            try:
                running_loop = asyncio.get_running_loop()
            except RuntimeError:
                running_loop = None
            if running_loop is not loop:
                loop.call_soon_threadsafe(callback)
                return
        callback()

    def check_now(self) -> tuple[bool, int]:
        """
        Immediately inspects EA heartbeat freshness.
        Returns:
            (is_healthy: bool, stale_seconds: int)
        """
        if self.expected_magic is not None and isinstance(self.hb_manager, HeartbeatManager):
            alive, stale = self.hb_manager.check_ea_alive(
                stale_threshold_seconds=self.stale_threshold,
                expected_magic=self.expected_magic,
            )
        else:
            alive, stale = self.hb_manager.check_ea_alive(stale_threshold_seconds=self.stale_threshold)
        self._last_stale_seconds = stale

        if not alive or stale < 0 or stale > self.stale_threshold:
            self._consecutive_failures += 1
            self._is_ea_alive = False
            hb_reason = getattr(self.hb_manager, "last_failure_reason", None)
            if isinstance(hb_reason, str) and hb_reason:
                reason = hb_reason
            elif stale < -1:
                reason = f"EA heartbeat clock skewed ({stale}s)"
            elif stale >= 0:
                reason = f"EA heartbeat stale ({stale}s > {self.stale_threshold}s)"
            else:
                reason = "EA heartbeat file missing"
            if self.startup_grace_seconds > 0.0 and (time.monotonic() - self._started_at) < self.startup_grace_seconds:
                logger.debug(f"[EAWatchdog] Within startup grace ({self.startup_grace_seconds:.0f}s): {reason}")
                return False, stale
            if self._consecutive_failures >= self.consecutive_failures_threshold and not self._tripped:
                self._tripped = True
                if self.paper_trading:
                    logger.warning(f"[EAWatchdog] DEGRADED (paper_trading=True): {reason}")
                else:
                    logger.error(f"[EAWatchdog] TRIP: {reason}")
                self._dispatch_to_loop(lambda r=reason: self._emit_trip_event(r))
            return False, stale

        # EA is alive and fresh
        self._consecutive_failures = 0
        self._is_ea_alive = True
        if self._tripped:
            self._tripped = False
            logger.info(f"[EAWatchdog] RECOVER: EA heartbeat restored ({stale}s lag).")
            self._dispatch_to_loop(self._emit_recover_event)

        return True, stale

    async def run_forever(self) -> None:
        """Runs the periodic watchdog loop."""
        self._loop = asyncio.get_running_loop()
        self._running = True
        self._started_at = time.monotonic()
        self._stop_event.clear()
        logger.info(f"[EAWatchdog] Started. Monitoring EA heartbeat every {self.check_interval}s.")

        while self._running and not self._stop_event.is_set():
            try:
                await asyncio.to_thread(self.check_now)
            except Exception as e:
                logger.error(f"[EAWatchdog] Error during heartbeat inspection: {e}")

            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.check_interval)
            except asyncio.TimeoutError:
                logger.debug("[EAWatchdog] Poll interval elapsed normally.")

    def stop(self) -> None:
        """Signals watchdog loop to terminate cleanly across threads."""
        self._running = False
        self._dispatch_to_loop(self._stop_event.set)

    def _emit_trip_event(self, reason: str) -> None:
        """Emits circuit breaker trip on EventBus and invokes callback."""
        try:
            from monika.core.primitives.event_bus import CircuitBreakerEvent, get_event_bus

            bus = get_event_bus()
            bus.publish_nowait(CircuitBreakerEvent(component="MQL5_EA_Bridge", reason=reason))
        except Exception as e:
            logger.debug(f"[EAWatchdog] EventBus notification non-fatal: {e}")

        if self.on_trip_callback:
            try:
                self.on_trip_callback(reason)
            except Exception as e:
                logger.error(f"[EAWatchdog] Error in on_trip_callback: {e}")

    def _emit_recover_event(self) -> None:
        """Emits circuit breaker recovery and invokes callback."""
        try:
            from monika.core.primitives.event_bus import CircuitBreakerEvent, get_event_bus

            bus = get_event_bus()
            bus.publish_nowait(
                CircuitBreakerEvent(component="MQL5_EA_Bridge", is_active=False, reason="EA heartbeat restored")
            )
        except Exception as e:
            logger.debug(f"[EAWatchdog] EventBus recover notification non-fatal: {e}")

        if self.on_recover_callback:
            try:
                self.on_recover_callback()
            except Exception as e:
                logger.error(f"[EAWatchdog] Error in on_recover_callback: {e}")


HeartbeatManager.set_watchdog_factory(EAWatchdog)
