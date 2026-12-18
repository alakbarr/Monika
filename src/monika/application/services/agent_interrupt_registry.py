# ==============================================================================
# File: application/services/agent_interrupt_registry.py
# ==============================================================================

"""
Cooperative Interrupt Registry for Scheduled Lead Agent Pipelines.

Provides checkpoint-based interruption tokens between LLM pipeline stages while
strictly locking out interrupts whenever critical order execution
(`execution_node` / `execute_analysis`) is active.
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import threading
from typing import Any, Iterator, Optional


class CriticalExecutionLockedError(RuntimeError):
    """Raised when an operator attempts to interrupt while active broker execution holds the critical lock."""


class CooperativeInterruptError(RuntimeError):
    """Raised at a pipeline stage boundary when a cooperative interrupt token is pending."""

    def __init__(self, group_id: str, reason: str) -> None:
        self.group_id = group_id
        self.reason = reason
        super().__init__(f"Pipeline '{group_id}' cooperatively interrupted: {reason}")


@dataclass
class InterruptToken:
    group_id: str
    reason: str
    requested_by: str
    requested_at: str
    active: bool = True


class AgentInterruptRegistry:
    """Thread-safe cooperative interrupt & critical-execution lock registry."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tokens: dict[str, InterruptToken] = {}
        self._critical_depth: int = 0
        self._critical_reason: str = ""
        self._running_tasks: dict[str, set[asyncio.Task[Any]]] = {}

    @property
    def is_critical_execution_locked(self) -> bool:
        with self._lock:
            return self._critical_depth > 0

    @contextmanager
    def critical_execution_guard(self, reason: str = "execution") -> Iterator[None]:
        """Hard-lock out cooperative interrupts while active order execution runs."""
        with self._lock:
            self._critical_depth += 1
            self._critical_reason = reason
        try:
            yield
        finally:
            with self._lock:
                self._critical_depth = max(0, self._critical_depth - 1)
                if self._critical_depth == 0:
                    self._critical_reason = ""

    def register_running_task(self, group_id: str, task: asyncio.Task[Any]) -> None:
        with self._lock:
            self._running_tasks.setdefault(group_id, set()).add(task)

    def unregister_running_task(self, group_id: str, task: Optional[asyncio.Task[Any]] = None) -> None:
        with self._lock:
            if task is None:
                self._running_tasks.pop(group_id, None)
                return
            tasks = self._running_tasks.get(group_id)
            if not tasks:
                return
            tasks.discard(task)
            if not tasks:
                self._running_tasks.pop(group_id, None)

    def request_interrupt(
        self,
        group_id: str,
        *,
        reason: str = "Operator requested cooperative interrupt",
        requested_by: str = "operator",
    ) -> InterruptToken:
        """Issue a cooperative interrupt token unless active broker execution holds the critical lock."""
        with self._lock:
            if self._critical_depth > 0:
                raise CriticalExecutionLockedError(
                    f"Interrupt locked during critical execution phase ({self._critical_reason}). "
                    "Use Emergency Kill-Switch to halt trading immediately."
                )
            token = InterruptToken(
                group_id=group_id,
                reason=reason.strip() or "Operator requested cooperative interrupt",
                requested_by=requested_by.strip() or "operator",
                requested_at=datetime.now(timezone.utc).isoformat(),
                active=True,
            )
            self._tokens[group_id] = token
            return token

    def get_token(self, group_id: str) -> Optional[InterruptToken]:
        with self._lock:
            tok = self._tokens.get(group_id)
            return tok if (tok is not None and tok.active) else None

    def is_interrupted(self, group_id: str) -> bool:
        return self.get_token(group_id) is not None

    def check_checkpoint(self, group_id: str) -> None:
        """Call between LLM stages; consumes active interrupt token and raises CooperativeInterruptError."""
        token = self.consume_interrupt(group_id)
        if token is not None:
            raise CooperativeInterruptError(group_id, token.reason)

    def consume_interrupt(self, group_id: str) -> Optional[InterruptToken]:
        with self._lock:
            tok = self._tokens.pop(group_id, None)
            if tok is not None and tok.active:
                tok.active = False
                return tok
            return None

    def clear_interrupt(self, group_id: str) -> bool:
        """Explicitly clear an active cooperative interrupt token (manual/autonomous resume)."""
        with self._lock:
            tok = self._tokens.pop(group_id, None)
            if tok is not None:
                was_active = tok.active
                tok.active = False
                return was_active
            return False

    async def wait_for_running_task_release(self, group_id: str, timeout_seconds: float = 5.0) -> bool:
        """Await release of any registered pipeline task cleanly, preserving CancelledError semantics."""
        with self._lock:
            tasks = [t for t in self._running_tasks.get(group_id, ()) if not t.done()]
        if not tasks:
            return True
        try:
            async with asyncio.timeout(timeout_seconds):
                await asyncio.gather(*(asyncio.shield(t) for t in tasks), return_exceptions=True)
            return True
        except TimeoutError:
            return False
        except asyncio.CancelledError:
            raise

    def status_snapshot(self) -> dict[str, Any]:
        with self._lock:
            active_tokens = {
                gid: {
                    "reason": tok.reason,
                    "requested_by": tok.requested_by,
                    "requested_at": tok.requested_at,
                }
                for gid, tok in self._tokens.items()
                if tok.active
            }
            return {
                "critical_execution_locked": self._critical_depth > 0,
                "critical_reason": self._critical_reason or None,
                "active_interrupts": active_tokens,
                "running_groups": sorted(
                    gid for gid, tasks in self._running_tasks.items() if any(not t.done() for t in tasks)
                ),
            }

    def reset(self) -> None:
        with self._lock:
            self._tokens.clear()
            self._critical_depth = 0
            self._critical_reason = ""
            self._running_tasks.clear()


_REGISTRY = AgentInterruptRegistry()


def get_agent_interrupt_registry() -> AgentInterruptRegistry:
    """Return the process-wide cooperative interrupt registry."""
    return _REGISTRY


__all__ = [
    "AgentInterruptRegistry",
    "CooperativeInterruptError",
    "CriticalExecutionLockedError",
    "InterruptToken",
    "get_agent_interrupt_registry",
]
