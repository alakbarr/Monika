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

from monika.core.primitives.liveness_context import (
    advance_active_turn_generation,
    bind_active_turn_watchdog,
    get_active_turn_watchdog,
    reset_active_turn_watchdog,
)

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

    def update_stall_timeout(self, stall_timeout_seconds: float) -> None:
        """Dynamically adjust the streaming generation stall threshold during an active turn."""
        if stall_timeout_seconds > 0 and stall_timeout_seconds != self.stall_timeout_seconds:
            self.stall_timeout_seconds = float(stall_timeout_seconds)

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


def start_turn_liveness_watchdog(
    harness: Any,
    *,
    turn_id: str,
    effective_timeout: float,
    base_thinking_level: str,
    is_free_tier: bool,
    provider_name: str,
    cancel_event: Optional[Any],
    resolve_stall_timeout_fn: Optional[Callable[..., float]] = None,
    get_client_method_fn: Optional[Callable[[Any, str], Optional[Callable[..., Any]]]] = None,
) -> tuple[TurnLivenessWatchdog, Any]:
    """Instantiate, start, and bind a task-local TurnLivenessWatchdog for a loop run."""
    from monika.application.agent.harness.stream_relay import StreamRelay
    from monika.application.agent.harness.turn_budget import resolve_turn_stall_timeout

    stall_fn = resolve_stall_timeout_fn or resolve_turn_stall_timeout
    method_fn = get_client_method_fn or StreamRelay.get_real_client_method
    eff_stall = stall_fn(
        harness.settings,
        base_thinking_level=base_thinking_level,
        is_free_tier=is_free_tier,
        provider_name=provider_name,
        effective_timeout=effective_timeout,
    )
    watchdog = TurnLivenessWatchdog(
        turn_id=turn_id,
        timeout_seconds=max(effective_timeout + 60.0, 540.0),
        stall_timeout_seconds=eff_stall,
        check_interval_seconds=float((harness.settings or {}).get("turn_liveness_check_interval", 5.0)),
        cancel_event=cancel_event if isinstance(cancel_event, asyncio.Event) else None,
        abort_on_hang=False,
    )
    watchdog.start()
    wd_token = bind_active_turn_watchdog(watchdog)
    set_wd_fn = method_fn(harness.llm_client, "set_active_watchdog")
    if set_wd_fn is not None:
        set_wd_fn(watchdog)
    return watchdog, wd_token


def refresh_turn_watchdog_stall(
    harness: Any,
    watchdog: TurnLivenessWatchdog,
    *,
    entry_prov_name: str,
    base_thinking_level: str,
    effective_timeout: float,
    get_str_attr_fn: Optional[Callable[..., str]] = None,
    resolve_free_fn: Optional[Callable[[Any], bool]] = None,
    resolve_stall_timeout_fn: Optional[Callable[..., float]] = None,
) -> None:
    """Recompute and apply per-turn stall timeout dynamically as active provider changes."""
    from monika.application.agent.harness.context_budget_manager import ContextBudgetManager
    from monika.application.agent.harness.stream_relay import StreamRelay
    from monika.application.agent.harness.turn_budget import resolve_turn_stall_timeout

    str_fn = get_str_attr_fn or StreamRelay.get_client_str_attr
    free_fn = resolve_free_fn or ContextBudgetManager.resolve_is_free_tier
    stall_fn = resolve_stall_timeout_fn or resolve_turn_stall_timeout
    cur_prov = str_fn(harness.llm_client, "provider_name", "provider", default=entry_prov_name)
    cur_tl = str_fn(harness.llm_client, "thinking_level", default=base_thinking_level).lower()
    cur_free = free_fn(harness.llm_client)
    watchdog.update_stall_timeout(
        stall_fn(
            harness.settings,
            base_thinking_level=cur_tl,
            is_free_tier=cur_free,
            provider_name=cur_prov,
            effective_timeout=effective_timeout,
        )
    )


def cleanup_turn_loop_exit(
    harness: Any,
    liveness_watchdog: TurnLivenessWatchdog,
    touched_thinking_snapshots: dict[int, tuple[Any, dict[str, Any]]],
    tool_session_token: Any,
    state: Optional[Any],
    wd_token: Optional[Any],
    *,
    get_client_method_fn: Optional[Callable[[Any, str], Optional[Callable[..., Any]]]] = None,
    reset_tool_session_fn: Optional[Callable[[Any], None]] = None,
) -> bool:
    """Stop watchdog, restore task-local/fallback bindings, and clean up harness turn state."""
    from monika.application.agent.harness.stream_relay import StreamRelay
    from monika.application.analysis.tools.session_scope import reset_tool_session_id

    method_fn = get_client_method_fn or StreamRelay.get_real_client_method
    reset_fn = reset_tool_session_fn or reset_tool_session_id
    liveness_watchdog.stop()
    if wd_token is not None:
        reset_active_turn_watchdog(wd_token)
    active_owner_wd = getattr(harness.llm_client, "_active_watchdog", None)
    if active_owner_wd is None or active_owner_wd is liveness_watchdog:
        set_wd_fn = method_fn(harness.llm_client, "set_active_watchdog")
        if set_wd_fn is not None:
            set_wd_fn(None)
    streamed_already = bool(getattr(harness, "_active_streamed_deltas", False))
    harness._active_tools_ref = None
    harness._active_response_schema = None
    harness._active_temperature = None
    harness._active_max_tokens = None
    harness._active_on_text_delta = None
    harness._active_streamed_deltas = False
    for cl_obj, snap in touched_thinking_snapshots.values():
        harness._restore_client_thinking_state(cl_obj, snap)
    reset_fn(tool_session_token)
    if state is not None and hasattr(state, "mark_idle"):
        state.mark_idle()
    return streamed_already


__all__ = [
    "TurnLivenessWatchdog",
    "advance_active_turn_generation",
    "bind_active_turn_watchdog",
    "cleanup_turn_loop_exit",
    "get_active_turn_watchdog",
    "refresh_turn_watchdog_stall",
    "reset_active_turn_watchdog",
    "start_turn_liveness_watchdog",
]
