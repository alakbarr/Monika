# ==============================================================================
# File: execution/effect_gate.py
# ==============================================================================

"""
Effect Gate (Synchronous Side-Effect Admission Gate).

Prevents execution of external mutating operations (such as order submissions to MT5)
if an abort signal or emergency kill-switch has been triggered while orders are
queued or mid-execution.
"""

import asyncio
import logging
from typing import Any, Callable, Coroutine, Optional, TypeVar

logger = logging.getLogger("TradingAgent.Execution.EffectGate")

T = TypeVar("T")


class AbortRequested(Exception):
    """Raised when a side-effect is denied because an abort/kill-switch was triggered."""

    pass


class EffectGateResult:
    """Wrapper result for effect gate execution."""

    def __init__(self, success: bool, result: Any = None, error: Optional[Exception] = None, aborted: bool = False):
        self.success = success
        self.result = result
        self.error = error
        self.aborted = aborted

    def __repr__(self) -> str:
        return f"<EffectGateResult success={self.success} aborted={self.aborted} error={self.error}>"


class EffectGate:
    """
    Synchronous admission gate for mutating side-effect operations (broker order dispatch).

    Guarantees:
    - Atomically checks abort status prior to dispatching mutating payloads to external brokers.
    - If kill-switch or shutdown_event is active, admit() immediately rejects execution.
    - Eliminates race conditions where queued orders might execute after kill-switch invocation.
    """

    def __init__(self):
        self._abort_event = asyncio.Event()
        self._lock = asyncio.Lock()
        self._abort_reason: str = ""
        self._in_flight: set[asyncio.Task[Any]] = set()
        self._needs_reconciliation: bool = False

    @property
    def is_aborted(self) -> bool:
        """Returns True if the gate is currently aborted."""
        return self._abort_event.is_set()

    @property
    def needs_reconciliation(self) -> bool:
        """Returns True if an in-flight effect was interrupted and reconciliation is required."""
        return self._needs_reconciliation

    @property
    def in_flight_count(self) -> int:
        """Returns the number of currently executing admitted effects."""
        return len(self._in_flight)

    @property
    def abort_reason(self) -> str:
        """Returns the reason string for the most recent abort request."""
        return self._abort_reason

    def require_reconciliation(self, reason: str = "Ambiguous broker state requires reconciliation") -> None:
        """Fail-closed latch blocking new order admissions until broker reconciliation succeeds."""
        self._needs_reconciliation = True
        if reason and not self._abort_reason:
            self._abort_reason = reason
        logger.warning("[EffectGate] Reconciliation latch ARMED: %s", reason)

    def mark_reconciled(self) -> None:
        """Clears the reconciliation-required flag after broker state is verified."""
        self._needs_reconciliation = False

    def request_abort(self, reason: str = "Emergency abort requested"):
        """Triggers a synchronous abort signal on the gate and cancels active in-flight tasks."""
        self._abort_reason = reason
        self._abort_event.set()
        if self._in_flight:
            self._needs_reconciliation = True
            for task in list(self._in_flight):
                if not task.done():
                    task.cancel()
        logger.warning(f"[EffectGate] ABORT TRIGGERED: {reason}. All future mutating effects blocked.")

    def reset(self, *, clear_reconciliation: bool = False):
        """Resets abort latch to active while preserving pending reconciliation locks unless explicitly cleared."""
        self._abort_reason = ""
        self._abort_event.clear()
        if clear_reconciliation:
            self._needs_reconciliation = False
        logger.info(
            "[EffectGate] Gate reset to ACTIVE (needs_reconciliation=%s).",
            self._needs_reconciliation,
        )

    async def admit(
        self,
        effect_fn: Callable[[], Coroutine[Any, Any, T]],
        abort_signal: Optional[asyncio.Event] = None,
        context_name: str = "order_submission",
    ) -> T:
        """
        Executes coroutine effect_fn ONLY if no abort signal is active.

        Acquires self._lock only for atomic abort/in-flight registration and
        releases it before awaiting effect_fn so request_abort/reset never stall.
        """
        current_task = asyncio.current_task()
        async with self._lock:
            if self._abort_event.is_set():
                logger.error(
                    f"[EffectGate] ADMISSION BLOCKED for '{context_name}': Gate is aborted ({self._abort_reason})."
                )
                raise AbortRequested(f"Admission blocked: {self._abort_reason}")

            if self._needs_reconciliation:
                logger.error(
                    f"[EffectGate] ADMISSION BLOCKED for '{context_name}': Broker reconciliation required after abort."
                )
                raise AbortRequested("Admission blocked: Broker reconciliation required")

            if abort_signal is not None and abort_signal.is_set():
                self._abort_reason = "External abort signal set"
                self._abort_event.set()
                logger.error(f"[EffectGate] ADMISSION BLOCKED for '{context_name}': External abort signal active.")
                raise AbortRequested("Admission blocked: External abort signal active")

            if current_task is not None:
                self._in_flight.add(current_task)

        logger.debug(f"[EffectGate] Admitted effect '{context_name}'. Executing payload...")
        try:
            return await effect_fn()
        finally:
            if current_task is not None:
                self._in_flight.discard(current_task)
