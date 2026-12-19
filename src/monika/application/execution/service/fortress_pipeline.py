"""Unified Mechanical Fortress admission pipeline helpers.

Centralizes ESTOP checks, IdempotencyGuard acquisition, EffectGate admission,
and ambiguous-broker-failure detection across all order executors.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Callable, Coroutine, Optional, Tuple, TypeVar

from monika.application.agent.estop import get_estop_details, is_estop_active
from monika.application.execution.effect_gate import AbortRequested

logger = logging.getLogger("TradingAgent.Execution.FortressPipeline")

T = TypeVar("T")

_AMBIGUOUS_RETCODES = frozenset({-1, 10011, 10012, 10031})
_AMBIGUOUS_ERROR_TOKENS = (
    "timeout",
    "timed out",
    "disconnect",
    "connection",
    "network",
    "already in flight",
    "gateway error 502",
    "gateway error 503",
    "gateway error 504",
    "gateway error 409",
    "ambiguous",
)


class FortressAdmissionPipeline:
    """Deterministic, fail-closed admission gate shared by all order executors."""

    @staticmethod
    def check_estop() -> Optional[str]:
        """Return rejection reason if ESTOP is active, else None."""
        if not is_estop_active():
            return None
        details = get_estop_details() or {}
        return str(details.get("reason") or "ESTOP sentinel active")

    @staticmethod
    async def acquire_idempotency(
        guard: Any,
        *,
        symbol: str,
        direction: str,
        entry_price: Optional[float],
        analysis_id: Optional[int] = None,
        proposal_id: Optional[str] = None,
    ) -> Tuple[bool, str, Optional[str]]:
        """Generate an idempotency key and acquire the distributed/in-memory lock."""
        if guard is None:
            return False, "", "IdempotencyGuard unavailable (fail-closed)"
        idem_key = guard.generate_key(
            symbol=symbol,
            direction=direction,
            entry_price=entry_price,
            analysis_id=analysis_id,
            proposal_id=proposal_id,
        )
        acquired, reason = await guard.acquire_lock(key=idem_key, symbol=symbol, direction=direction)
        return bool(acquired), idem_key, reason

    @staticmethod
    async def admit_broker_effect(
        effect_gate: Any,
        effect_fn: Callable[[], Coroutine[Any, Any, T]],
        *,
        context_name: str,
        timeout_seconds: float = 10.0,
    ) -> T:
        """Execute a mutating broker side-effect under mandatory EffectGate + timeout."""
        if effect_gate is None:
            raise AbortRequested("EffectGate is not initialized — failing closed")
        async with asyncio.timeout(timeout_seconds):
            return await effect_gate.admit(effect_fn, context_name=context_name)

    @staticmethod
    def is_ambiguous_result(mt5_result: Any) -> bool:
        """Return True if broker failure outcome is ambiguous and requires reconciliation."""
        if not isinstance(mt5_result, dict):
            return True
        if mt5_result.get("reconciliation_required") or mt5_result.get("ambiguous"):
            return True
        status_str = str(mt5_result.get("status") or "").strip().upper()
        if status_str.startswith("AMBIGUOUS"):
            return True
        retcode = mt5_result.get("retcode")
        if retcode in _AMBIGUOUS_RETCODES:
            return True
        err_text = str(mt5_result.get("error") or "").lower()
        return any(tok in err_text for tok in _AMBIGUOUS_ERROR_TOKENS)
