"""Unified Order Submission Gateway (Fortress Admission & Execution Gateway).

Provides fail-closed, deterministic admission for all order executors:
1. ESTOP & Kill-Switch Validation
2. Idempotency Lock Acquisition (IdempotencyGuard)
3. Canonical Advisory Locking (lexicographical exec_{symbol})
4. Pre-submission RiskGate Evaluation
5. Mandatory EffectGate Admission with hard 10s timeout
6. Ambiguous Result Reconciliation detection
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import logging
from typing import Any, AsyncIterator, Callable, Coroutine, Optional, Sequence, Tuple, TypeVar

from monika.application.bootstrap import resolve_port
from monika.application.execution.service.fortress_pipeline import (
    FortressAdmissionPipeline,
)
from monika.domain.ports.broker_gateway_port import BrokerGatewayPort
from monika.domain.ports.execution_store_port import ExecutionOrderStorePort

logger = logging.getLogger("TradingAgent.Execution.SubmissionGateway")

T = TypeVar("T")


def transactional_advisory_lock(session: object, lock_key: str) -> Any:
    """Delegate transactional advisory locking through ExecutionOrderStorePort."""
    return resolve_port("execution_order_store", ExecutionOrderStorePort).acquire_advisory_lock(lock_key, tx=session)


_orig_db_advisory_lock = transactional_advisory_lock


class OrderSubmissionGateway:
    """Unified fortress gateway protecting all order execution paths."""

    @staticmethod
    def check_estop() -> Optional[str]:
        return FortressAdmissionPipeline.check_estop()

    @staticmethod
    async def acquire_idempotency(
        guard: Any = None,
        *,
        symbol: str,
        direction: str,
        entry_price: Optional[float] = None,
        analysis_id: Optional[int] = None,
        proposal_id: Optional[str] = None,
    ) -> Tuple[bool, str, Optional[str]]:
        eff_guard = guard or resolve_port("broker_gateway_port", BrokerGatewayPort).idempotency
        return await FortressAdmissionPipeline.acquire_idempotency(
            eff_guard,
            symbol=str(symbol),
            direction=str(direction),
            entry_price=float(entry_price) if isinstance(entry_price, (int, float)) else 0.0,
            analysis_id=analysis_id if isinstance(analysis_id, int) and not isinstance(analysis_id, bool) else None,
            proposal_id=str(proposal_id) if proposal_id is not None else None,
        )

    @staticmethod
    async def release_idempotency(guard: Any = None, idem_key: str = "") -> None:
        if not idem_key:
            return
        eff_guard = guard or resolve_port("broker_gateway_port", BrokerGatewayPort).idempotency
        if eff_guard is not None and hasattr(eff_guard, "release_lock"):
            try:
                await eff_guard.release_lock(idem_key)
            except Exception as ex:
                logger.debug("Error releasing idempotency key %s: %s", idem_key, ex)

    @staticmethod
    @asynccontextmanager
    async def acquire_symbol_locks(
        session: Any,
        symbols: Sequence[str],
        *,
        idem_guard: Any = None,
        idem_key: str = "",
    ) -> AsyncIterator[bool]:
        """Acquire transactional advisory locks in canonical lexicographical order to prevent deadlocks."""
        unique_sorted = sorted(list({str(s).strip().upper() for s in symbols if s}))
        if not unique_sorted:
            try:
                yield True
            finally:
                if idem_key:
                    await OrderSubmissionGateway.release_idempotency(idem_guard, idem_key)
            return

        lock_fn = transactional_advisory_lock
        if lock_fn is _orig_db_advisory_lock:
            from monika.application.execution.service import order_executor as _oe_mod

            lock_fn = getattr(_oe_mod, "transactional_advisory_lock", _orig_db_advisory_lock)

        locks = [lock_fn(session, f"exec_{sym}") for sym in unique_sorted]
        acquired_all = True
        entered = []
        try:
            for lk in locks:
                acq = await lk.__aenter__()
                entered.append(lk)
                if not acq:
                    acquired_all = False
                    break
            yield acquired_all
        finally:
            for lk in reversed(entered):
                try:
                    await lk.__aexit__(None, None, None)
                except Exception as ex:
                    logger.debug("Error releasing symbol advisory lock: %s", ex)
            if idem_key:
                await OrderSubmissionGateway.release_idempotency(idem_guard, idem_key)

    @staticmethod
    async def admit_broker_effect(
        effect_gate: Any,
        effect_fn: Callable[[], Coroutine[Any, Any, T]],
        *,
        context_name: str,
        timeout_seconds: float = 10.0,
    ) -> T:
        return await FortressAdmissionPipeline.admit_broker_effect(
            effect_gate,
            effect_fn,
            context_name=context_name,
            timeout_seconds=timeout_seconds,
        )

    @staticmethod
    def is_ambiguous_result(mt5_result: Any) -> bool:
        return FortressAdmissionPipeline.is_ambiguous_result(mt5_result)


__all__ = [
    "OrderSubmissionGateway",
]
