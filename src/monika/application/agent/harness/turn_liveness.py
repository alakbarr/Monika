# ==============================================================================
# Package: monika.application.agent.harness
# File: turn_liveness.py
# ==============================================================================

"""
Turn Liveness Sentinel & Activity Deadlock Watchdog.
Monitors multi-turn tool loops to detect and abort hanging execution threads,
stalled SSE/LLM streams, and re-baselines timers during Windows Modern Standby.
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
import logging
import time
from typing import Any, Callable, Optional

_real_asyncio_sleep = asyncio.sleep

logger = logging.getLogger("TradingAgent.Agent.Harness.TurnLiveness")


class TurnLivenessWatchdog:
    """
    Guards a running turn against unhandled hangs, deadlocked background tasks,
    streaming stalls, or unresponsive upstream network calls.
    Features generation-counter tracking and async context management.
    """

    def __init__(
        self,
        turn_id: str,
        timeout_seconds: float = 600.0,
        stall_timeout_seconds: float = 30.0,
        check_interval_seconds: float = 5.0,
        on_hang_detected: Optional[Callable[[str], None]] = None,
        task_to_cancel: Optional[asyncio.Task[Any]] = None,
        cancel_event: Optional[asyncio.Event] = None,
        abort_on_hang: bool = False,
    ):
        self.turn_id = turn_id
        self.timeout_seconds = timeout_seconds
        self.stall_timeout_seconds = stall_timeout_seconds
        self.check_interval_seconds = check_interval_seconds
        self.on_hang_detected = on_hang_detected
        self.task_to_cancel = task_to_cancel
        self.cancel_event = cancel_event
        self.abort_on_hang = abort_on_hang
        self.hang_detected: bool = False

        now_mono = time.monotonic()
        now_wall = time.time()
        self._last_activity_mono = now_mono
        self._last_wall_time = now_wall
        self._last_mono_time = now_mono
        self._generation_counter = 0
        self._last_checked_gen = 0
        self._last_gen_advance_mono = now_mono
        self._is_active = False
        self._watchdog_task: Optional[asyncio.Task[Any]] = None

    def set_task_to_cancel(self, task: asyncio.Task[Any]) -> None:
        """Attach or update the task to be aborted on deadlock."""
        self.task_to_cancel = task

    @property
    def generation(self) -> int:
        """Current generation progress counter."""
        return self._generation_counter

    def advance_generation(self, count: int = 1) -> int:
        """Advance the generation counter when tokens or chunks arrive."""
        now_mono = time.monotonic()
        self._generation_counter += count
        self._last_gen_advance_mono = now_mono
        self._last_activity_mono = now_mono
        return self._generation_counter

    def record_activity(self, step_name: str = "", chunk_len: int = 1) -> None:
        """Updates activity timestamp and generation counter to postpone hang triggers."""
        now_mono = time.monotonic()
        self._last_activity_mono = now_mono
        if chunk_len > 0:
            self._generation_counter += chunk_len
            self._last_gen_advance_mono = now_mono
        if step_name:
            logger.debug(
                f"[TurnLiveness:{self.turn_id}] Activity heartbeat: {step_name} (gen={self._generation_counter})"
            )

    def start(self) -> None:
        """Starts background liveness inspection."""
        self._is_active = True
        now_mono = time.monotonic()
        now_wall = time.time()
        self._last_activity_mono = now_mono
        self._last_gen_advance_mono = now_mono
        self._last_wall_time = now_wall
        self._last_mono_time = now_mono
        self._last_checked_gen = self._generation_counter
        self._watchdog_task = asyncio.create_task(self._monitor_loop())

    def stop(self) -> None:
        """Stops the liveness monitor."""
        self._is_active = False
        if self._watchdog_task and not self._watchdog_task.done():
            self._watchdog_task.cancel()

    async def __aenter__(self) -> "TurnLivenessWatchdog":
        self.start()
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.stop()
        if self._watchdog_task:
            with suppress(asyncio.CancelledError):
                await self._watchdog_task

    async def _monitor_loop(self) -> None:
        while self._is_active:
            try:
                t_before_mono = time.monotonic()
                t_before_wall = time.time()
                await _real_asyncio_sleep(self.check_interval_seconds)
                now_mono = time.monotonic()
                now_wall = time.time()

                delta_mono = now_mono - t_before_mono
                delta_wall = now_wall - t_before_wall

                # Detect Windows Modern Standby / OS sleep: wall time advanced significantly faster than monotonic sleep
                if (delta_wall - delta_mono) > (self.check_interval_seconds * 3.0) or delta_mono > (
                    self.check_interval_seconds * 3.0
                ):
                    pause_sec = max(delta_wall, delta_mono)
                    logger.warning(
                        f"[TurnLiveness:{self.turn_id}] Detected system sleep/resume (loop paused {pause_sec:.1f}s). "
                        "Re-baselining liveness timers."
                    )
                    self._last_activity_mono = now_mono
                    self._last_gen_advance_mono = now_mono
                    self._last_wall_time = now_wall
                    self._last_mono_time = now_mono
                    continue

                idle_duration = now_mono - self._last_activity_mono

                # 1. Total dead-stall check
                if idle_duration > self.timeout_seconds:
                    self.hang_detected = True
                    msg = (
                        f"[TurnLiveness] Turn {self.turn_id} deadlocked! "
                        f"No activity for {idle_duration:.1f}s (limit: {self.timeout_seconds:.1f}s)"
                    )
                    logger.error(msg)
                    if self.cancel_event:
                        self.cancel_event.set()
                    if self.abort_on_hang and self.task_to_cancel and not self.task_to_cancel.done():
                        self.task_to_cancel.cancel()
                    if self.on_hang_detected:
                        self.on_hang_detected(msg)
                    break

                # 2. Generation progress check (detect streaming / socket freeze)
                if self._generation_counter == self._last_checked_gen:
                    stall_duration = now_mono - self._last_gen_advance_mono
                    if stall_duration > self.stall_timeout_seconds:
                        msg = (
                            f"[TurnLiveness] Turn {self.turn_id} generation stalled at gen={self._generation_counter} "
                            f"for {stall_duration:.1f}s (stall threshold: {self.stall_timeout_seconds:.1f}s)"
                        )
                        logger.warning(msg)
                        if self.on_hang_detected:
                            self.on_hang_detected(msg)
                        self._last_gen_advance_mono = now_mono
                else:
                    self._last_checked_gen = self._generation_counter

            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error(f"[TurnLiveness:{self.turn_id}] Watchdog error: {exc}")


__all__ = ["TurnLivenessWatchdog"]
