# ==============================================================================
# File: application/services/role_activity_bridge.py
# ==============================================================================

"""
Layer-A Universal 47-Role Activity Bridge & Zero-Duplicate Coalescer.

Captures every LLM completion and terminal 0-token failure across all canonical roles,
deduplicates double-fires within a 5s window, folds redundant routine completions when
Layer-B rich domain reports already fired within 30s, and escalates obstacles immediately.
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
import logging
import threading
import time
from typing import Any, Awaitable, Callable, Optional

from monika.core.config.role_profiles import resolve_canonical_task_role
from monika.core.primitives.event_bus import (
    AgentObstacleReportedEvent,
    EventBus,
    RoleExecutionObservedEvent,
    get_event_bus,
)
from monika.domain.agents.hierarchy import ORCHESTRATION_GROUP_ID, get_group_for_role, get_group_spec

logger = logging.getLogger("TradingAgent.Services.RoleActivityBridge")

PostActivityFn = Callable[..., Awaitable[dict[str, Any]]]


class RoleActivityBridge:
    """Thread-safe EventBus bridge mapping all 47 canonical roles into living room streams."""

    def __init__(
        self,
        *,
        flush_interval_seconds: float = 15.0,
        rich_dedup_seconds: float = 30.0,
        error_dedup_seconds: float = 5.0,
        clock_fn: Callable[[], float] = time.monotonic,
        post_activity_fn: Optional[PostActivityFn] = None,
        bus: Optional[EventBus] = None,
    ) -> None:
        self._flush_interval = max(0.05, float(flush_interval_seconds))
        self._rich_dedup_s = max(1.0, float(rich_dedup_seconds))
        self._error_dedup_s = max(0.5, float(error_dedup_seconds))
        self._clock = clock_fn
        self._post_activity_fn = post_activity_fn
        self._bus = bus
        self._lock = threading.Lock()
        self._last_rich_report_at: dict[tuple[str, str], float] = {}
        self._last_error_fp: dict[tuple[str, str], float] = {}
        self._pending_success: dict[tuple[str, str], dict[str, Any]] = {}
        self._subscribed = False
        self._flush_task: Optional[asyncio.Task[None]] = None
        self._stop_event: Optional[asyncio.Event] = None

    def mark_rich_report(self, group_id: str, role: str) -> None:
        """Record that Layer B already posted a rich domain report for `(group_id, role)`."""
        canon = resolve_canonical_task_role((role or "").strip().lower(), warn=False)
        with self._lock:
            self._last_rich_report_at[(group_id, canon)] = self._clock()

    async def _dispatch_room_activity(
        self,
        *,
        group_id: str,
        sender_role: str,
        content: str,
        message_type: str,
        metadata: Optional[dict[str, Any]] = None,
        cycle_id: Optional[str] = None,
    ) -> dict[str, Any]:
        if self._post_activity_fn is not None:
            return await self._post_activity_fn(
                group_id=group_id,
                sender_role=sender_role,
                content=content,
                message_type=message_type,
                metadata=metadata,
                cycle_id=cycle_id,
            )
        from monika.application.services.agent_room_service import AgentRoomService

        return await AgentRoomService.post_room_activity(
            group_id=group_id,
            sender_role=sender_role,
            content=content,
            message_type=message_type,
            metadata=metadata,
            cycle_id=cycle_id,
        )

    async def handle_event(self, event: RoleExecutionObservedEvent) -> bool:
        """Process one observed execution event; returns True if an obstacle emitted immediately."""
        role = resolve_canonical_task_role((event.task_role or "").strip().lower(), warn=False)
        if not role:
            return False
        group_id = get_group_for_role(role) or ORCHESTRATION_GROUP_ID
        now = self._clock()

        if (event.status or "success").strip().lower() != "success":
            err_msg = str(event.error or event.status or "unknown_failure").strip()
            fp = (role, err_msg[:80])
            with self._lock:
                prev = self._last_error_fp.get(fp, -1e9)
                if now - prev < self._error_dedup_s:
                    return False
                self._last_error_fp[fp] = now

            sym_tag = f" ({event.symbol})" if event.symbol else ""
            content = (
                f"[OBSTACLE] Role `{role}` failed ({event.status}){sym_tag} "
                f"on `{event.model_name or 'unknown'}`: {err_msg[:400]}"
            )
            try:
                await self._dispatch_room_activity(
                    group_id=group_id,
                    sender_role=role,
                    content=content,
                    message_type="obstacle",
                    metadata={
                        "role": role,
                        "subsystem": event.subsystem,
                        "model": event.model_name,
                        "status": event.status,
                        "symbol": event.symbol,
                        "error": err_msg[:400],
                    },
                    cycle_id=event.cycle_id,
                )
            except Exception as exc:
                logger.debug("[RoleActivityBridge] Failed persisting room obstacle for %s: %s", role, exc)

            bus = self._bus or get_event_bus()
            await bus.publish(
                AgentObstacleReportedEvent(
                    group_id=group_id,
                    agent_role=role,
                    component=event.subsystem or role,
                    error_summary=err_msg[:400],
                    severity="P1",
                )
            )
            return True

        key = (group_id, role)
        with self._lock:
            entry = self._pending_success.get(key)
            if entry is None:
                self._pending_success[key] = {
                    "calls": 1,
                    "last_model": event.model_name or "unknown",
                    "last_ms": event.execution_time_ms,
                    "symbols": [event.symbol] if event.symbol else [],
                    "cycle_id": event.cycle_id,
                    "subsystem": event.subsystem,
                }
            else:
                entry["calls"] = int(entry["calls"]) + 1
                entry["last_model"] = event.model_name or entry["last_model"]
                entry["last_ms"] = event.execution_time_ms if event.execution_time_ms is not None else entry["last_ms"]
                if event.symbol and event.symbol not in entry["symbols"]:
                    entry["symbols"].append(event.symbol)
                entry["cycle_id"] = event.cycle_id or entry["cycle_id"]
        return False

    async def flush_once(self) -> int:
        """Flush pending non-error role telemetry pulses, folding duplicates already reported by Layer B."""
        now = self._clock()
        to_emit: list[tuple[str, str, dict[str, Any]]] = []
        with self._lock:
            pending_items = list(self._pending_success.items())
            self._pending_success.clear()
            for (group_id, role), info in pending_items:
                last_rich = self._last_rich_report_at.get((group_id, role), -1e9)
                if now - last_rich <= self._rich_dedup_s:
                    continue
                to_emit.append((group_id, role, info))

        emitted = 0
        for group_id, role, info in to_emit:
            spec = get_group_spec(group_id)
            if spec is None:
                continue
            syms = ", ".join(info["symbols"][:4])
            sym_note = f" [{syms}]" if syms else ""
            lat_note = f" ({info['last_ms']}ms)" if info.get("last_ms") is not None else ""
            content = (
                f"[ACTIVITY] `{role}` completed {info['calls']} turn(s){sym_note} via `{info['last_model']}`{lat_note}."
            )
            try:
                await self._dispatch_room_activity(
                    group_id=group_id,
                    sender_role=role,
                    content=content,
                    message_type="activity",
                    metadata=info,
                    cycle_id=info.get("cycle_id"),
                )
                emitted += 1
            except Exception as exc:
                logger.debug("[RoleActivityBridge] Activity flush skipped for %s/%s: %s", group_id, role, exc)
        return emitted

    async def _flush_loop(self) -> None:
        stop_ev = self._stop_event
        assert stop_ev is not None
        while not stop_ev.is_set():
            try:
                await asyncio.wait_for(stop_ev.wait(), timeout=self._flush_interval)
                break
            except TimeoutError:
                await self.flush_once()

    def start(self, *, bus: Optional[EventBus] = None) -> None:
        """Subscribe to RoleExecutionObservedEvent and launch periodic flush loop when inside an event loop."""
        if bus is not None:
            self._bus = bus
        target_bus = self._bus or get_event_bus()
        if not self._subscribed:
            target_bus.subscribe(RoleExecutionObservedEvent, self.handle_event, priority=5)
            self._subscribed = True
        if self._flush_task is None or self._flush_task.done():
            self._stop_event = asyncio.Event()
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return
            self._flush_task = loop.create_task(self._flush_loop(), name="role_activity_bridge_flush")

    async def stop(self) -> None:
        """Flush buffered pulses, cancel periodic loop, and unsubscribe cleanly."""
        if self._stop_event is not None:
            self._stop_event.set()
        if self._flush_task is not None and not self._flush_task.done():
            self._flush_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._flush_task
        self._flush_task = None
        await self.flush_once()
        if self._subscribed:
            target_bus = self._bus or get_event_bus()
            target_bus.unsubscribe(RoleExecutionObservedEvent, self.handle_event)
            self._subscribed = False


_BRIDGE_LOCK = threading.Lock()
_BRIDGE_INSTANCE: Optional[RoleActivityBridge] = None


def get_role_activity_bridge() -> RoleActivityBridge:
    """Return process-wide RoleActivityBridge singleton."""
    global _BRIDGE_INSTANCE
    with _BRIDGE_LOCK:
        if _BRIDGE_INSTANCE is None:
            _BRIDGE_INSTANCE = RoleActivityBridge()
        return _BRIDGE_INSTANCE


def reset_role_activity_bridge() -> None:
    """Reset the shared RoleActivityBridge instance (for isolated test cleanup)."""
    global _BRIDGE_INSTANCE
    with _BRIDGE_LOCK:
        _BRIDGE_INSTANCE = None


__all__ = [
    "RoleActivityBridge",
    "get_role_activity_bridge",
    "reset_role_activity_bridge",
]
