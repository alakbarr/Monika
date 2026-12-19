"""Unified Order Submission Gateway (Fortress Admission & Execution Gateway).

Provides fail-closed, deterministic admission for all order executors:
1. ESTOP & Kill-Switch Validation
2. Idempotency Lock Acquisition (IdempotencyGuard)
3. Canonical Lock Hierarchy (Level 2A _EXECUTION_LOCK -> Level 2B exec_portfolio_global
   -> Level 3 lexicographically sorted exec_{symbol})
4. SQLite clean WAL snapshot refresh (zero nested-connection self-deadlock)
5. Pre-submission RiskGate Evaluation
6. Mandatory EffectGate Admission with hard 10s timeout
7. Ambiguous Result Reconciliation detection & fake-guard-compatible settlement
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import inspect
import logging
from typing import Any, AsyncIterator, Callable, Coroutine, Optional, Sequence, Tuple, TypeVar

from monika.application.execution.service.fortress_pipeline import (
    FortressAdmissionPipeline,
)
from monika.core.container import resolve_port
from monika.domain.ports.broker_gateway_port import BrokerGatewayPort
from monika.domain.ports.execution_store_port import ExecutionOrderStorePort

logger = logging.getLogger("TradingAgent.Execution.SubmissionGateway")

T = TypeVar("T")

PORTFOLIO_LOCK_KEY = "exec_portfolio_global"


def transactional_advisory_lock(
    session: object,
    lock_key: str,
    *,
    wait_timeout: float = 0.0,
    upgrade_sqlite_write: bool = False,
) -> Any:
    """Delegate transactional advisory locking through ExecutionOrderStorePort."""
    store = resolve_port("execution_order_store", ExecutionOrderStorePort)
    fn = store.acquire_advisory_lock
    try:
        sig = inspect.signature(fn)
        kwargs: dict[str, Any] = {"tx": session}
        if "wait_timeout" in sig.parameters:
            kwargs["wait_timeout"] = wait_timeout
        if "upgrade_sqlite_write" in sig.parameters:
            kwargs["upgrade_sqlite_write"] = upgrade_sqlite_write
        return fn(lock_key, **kwargs)
    except TypeError, ValueError:
        return fn(lock_key, tx=session)


_orig_db_advisory_lock = transactional_advisory_lock


def _invoke_lock_fn(
    lock_fn: Any,
    session: Any,
    lock_key: str,
    *,
    wait_timeout: float = 0.0,
    upgrade_sqlite_write: bool = False,
) -> Any:
    if lock_fn is _orig_db_advisory_lock:
        return lock_fn(
            session,
            lock_key,
            wait_timeout=wait_timeout,
            upgrade_sqlite_write=upgrade_sqlite_write,
        )
    try:
        sig = inspect.signature(lock_fn)
        kwargs: dict[str, Any] = {}
        if "wait_timeout" in sig.parameters:
            kwargs["wait_timeout"] = wait_timeout
        if "upgrade_sqlite_write" in sig.parameters:
            kwargs["upgrade_sqlite_write"] = upgrade_sqlite_write
        if kwargs:
            return lock_fn(session, lock_key, **kwargs)
    except (TypeError, ValueError) as sig_err:
        logger.debug("Signature inspection skipped for advisory lock helper: %s", sig_err)
    return lock_fn(session, lock_key)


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
        eff_guard: Any = guard or resolve_port("broker_gateway_port", BrokerGatewayPort).idempotency
        return await FortressAdmissionPipeline.acquire_idempotency(
            eff_guard,
            symbol=str(symbol),
            direction=str(direction),
            entry_price=float(entry_price) if isinstance(entry_price, (int, float)) else 0.0,
            analysis_id=analysis_id if isinstance(analysis_id, int) and not isinstance(analysis_id, bool) else None,
            proposal_id=str(proposal_id) if proposal_id is not None else None,
        )

    @staticmethod
    async def mark_idempotency_completed(
        guard: Any = None,
        idem_key: str = "",
        *,
        ticket: Optional[int] = None,
        metadata: Optional[dict[str, Any]] = None,
    ) -> None:
        if not idem_key:
            return
        eff_guard: Any = guard or resolve_port("broker_gateway_port", BrokerGatewayPort).idempotency
        if eff_guard is None:
            return
        if hasattr(eff_guard, "mark_completed"):
            try:
                await eff_guard.mark_completed(idem_key, ticket=ticket, metadata=metadata)
                return
            except TypeError:
                await eff_guard.mark_completed(idem_key, ticket)
                return
        if hasattr(eff_guard, "mark_confirmed"):
            await eff_guard.mark_confirmed(idem_key, ticket)

    @staticmethod
    async def mark_idempotency_failed(guard: Any = None, idem_key: str = "", error: str = "") -> None:
        if not idem_key:
            return
        eff_guard: Any = guard or resolve_port("broker_gateway_port", BrokerGatewayPort).idempotency
        if eff_guard is None or not hasattr(eff_guard, "mark_failed"):
            return
        try:
            await eff_guard.mark_failed(idem_key, error)
        except Exception as ex:
            logger.debug("Error marking idempotency key %s failed: %s", idem_key, ex)

    @staticmethod
    async def mark_idempotency_ambiguous(
        guard: Any = None,
        idem_key: str = "",
        reason: str = "",
        *,
        metadata: Optional[dict[str, Any]] = None,
    ) -> None:
        if not idem_key:
            return
        eff_guard: Any = guard or resolve_port("broker_gateway_port", BrokerGatewayPort).idempotency
        if eff_guard is None:
            return
        try:
            if hasattr(eff_guard, "mark_ambiguous"):
                await asyncio.shield(eff_guard.mark_ambiguous(idem_key, reason, metadata=metadata))
            elif hasattr(eff_guard, "mark_failed"):
                await asyncio.shield(eff_guard.mark_failed(idem_key, f"AMBIGUOUS_RECONCILE: {reason}"))
        except Exception as ex:
            logger.critical("CRITICAL: Failed marking idempotency key %s ambiguous: %s", idem_key, ex)

    @staticmethod
    async def release_idempotency_if_unsettled(guard: Any = None, idem_key: str = "") -> None:
        """Release only strict IN_FLIGHT keys; never delete COMPLETED, FAILED, or AMBIGUOUS_RECONCILE."""
        if not idem_key:
            return
        eff_guard: Any = guard or resolve_port("broker_gateway_port", BrokerGatewayPort).idempotency
        if eff_guard is None:
            return
        try:
            if hasattr(eff_guard, "release_if_unsettled"):
                await eff_guard.release_if_unsettled(idem_key)
            elif hasattr(eff_guard, "release_lock"):
                await eff_guard.release_lock(idem_key)
        except Exception as ex:
            logger.debug("Error releasing unsettled idempotency key %s: %s", idem_key, ex)

    @staticmethod
    async def release_idempotency(guard: Any = None, idem_key: str = "") -> None:
        """Backward-compatible wrapper delegating to non-destructive ``release_idempotency_if_unsettled``."""
        await OrderSubmissionGateway.release_idempotency_if_unsettled(guard, idem_key)

    @staticmethod
    @asynccontextmanager
    async def acquire_symbol_locks(
        session: Any,
        symbols: Sequence[str],
        *,
        idem_guard: Any = None,
        idem_key: str = "",
        include_portfolio_lock: bool = True,
        exec_lock: Any = None,
        portfolio_wait_timeout: float = 2.0,
        auto_release_idempotency: bool = True,
    ) -> AsyncIterator[bool]:
        """Acquire canonical entry locks in strict DAG order (Level 2A -> Level 2B -> Level 3)."""
        unique_sorted = sorted({str(s).strip().upper() for s in symbols if s})

        lock_fn = transactional_advisory_lock
        oe_exec_lock: Any = None
        from monika.application.execution.service import order_executor as _oe_mod

        if lock_fn is _orig_db_advisory_lock:
            lock_fn = getattr(_oe_mod, "transactional_advisory_lock", _orig_db_advisory_lock)
        if include_portfolio_lock:
            oe_exec_lock = exec_lock if exec_lock is not None else getattr(_oe_mod, "_EXECUTION_LOCK", None)

        acquired_exec = False
        entered: list[Any] = []
        acquired_all = True
        try:
            # Level 2A: In-process portfolio execution mutex
            if oe_exec_lock is not None:
                await oe_exec_lock.acquire()
                acquired_exec = True

            # Level 2B: Cross-process portfolio advisory lock (FileLock on SQLite, xact lock on PG)
            if include_portfolio_lock:
                port_lk = _invoke_lock_fn(
                    lock_fn,
                    session,
                    PORTFOLIO_LOCK_KEY,
                    wait_timeout=portfolio_wait_timeout,
                    upgrade_sqlite_write=False,
                )
                acq_port = await port_lk.__aenter__()
                entered.append(port_lk)
                if not acq_port:
                    acquired_all = False

            # Level 3: Per-symbol advisory locks in strict lexicographical order
            if acquired_all:
                for sym in unique_sorted:
                    lk = _invoke_lock_fn(
                        lock_fn,
                        session,
                        f"exec_{sym}",
                        wait_timeout=0.0,
                        upgrade_sqlite_write=False,
                    )
                    acq = await lk.__aenter__()
                    entered.append(lk)
                    if not acq:
                        acquired_all = False
                        break

            # Refresh clean SQLite WAL snapshot (read-only commit) without holding BEGIN IMMEDIATE across RPC.
            if acquired_all:
                try:
                    order_store = resolve_port("execution_order_store", ExecutionOrderStorePort)
                    refresh_fn = getattr(order_store, "refresh_tx_for_write", None)
                    if callable(refresh_fn):
                        import inspect as _inspect

                        ref_res = refresh_fn(tx=session, immediate_write=False)
                        if _inspect.isawaitable(ref_res):
                            await ref_res
                except Exception as ref_err:
                    logger.debug("Clean WAL snapshot refresh skipped: %s", ref_err)

            yield acquired_all
        finally:
            for lk in reversed(entered):
                try:
                    await lk.__aexit__(None, None, None)
                except Exception as ex:
                    logger.debug("Error releasing symbol advisory lock: %s", ex)
            if acquired_exec and oe_exec_lock is not None:
                try:
                    oe_exec_lock.release()
                except Exception as ex:
                    logger.debug("Error releasing execution mutex: %s", ex)
            if auto_release_idempotency and idem_key:
                # RC-40: Never trigger a separate SQLite write connection while session holds dirty writes.
                await OrderSubmissionGateway.release_idempotency_if_unsettled(idem_guard, idem_key)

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
    "PORTFOLIO_LOCK_KEY",
]
