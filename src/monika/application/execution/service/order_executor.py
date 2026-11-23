# ==============================================================================
# File: execution/service/order_executor.py
# ==============================================================================

"""
Order Executor Service Coordinator.
Orchestrates trade execution pipelines by composing modular executor mixins:
- ProposalOrderComponent: PR-14 Financial Fortress proposal validation & execution
- PreplannedOrderComponent: Sub-second conditional trigger execution
- PairedOrderComponent: Two-legged simultaneous & spread hedged order execution
- TrancheOrderComponent: Multi-target tranche scaling order execution
- AnalysisOrderComponent: Single AssetAnalysis preflight validation and locked broker execution
"""

from __future__ import annotations

import asyncio
import logging
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from monika.application.bootstrap import resolve_port
from monika.application.execution.service.base import _ExecutionServiceBase
from monika.domain.ports.execution_store_port import ExecutionOrderStorePort
from monika.domain.ports.notification_port import NotificationPort
from monika.domain.risk.position_sizing import SizingResult

logger = logging.getLogger("TradingAgent.ExecutionService.OrderExecutor")


def get_session() -> Any:
    """Open an async persistence transaction via ExecutionOrderStorePort."""
    return resolve_port("execution_order_store", ExecutionOrderStorePort).open_transaction()


_DEFAULT_GET_SESSION = get_session


def transactional_advisory_lock(session: object, lock_key: str) -> Any:
    """Acquire a named transactional advisory lock via ExecutionOrderStorePort."""
    return resolve_port("execution_order_store", ExecutionOrderStorePort).acquire_advisory_lock(lock_key, tx=session)


async def safe_commit(session: object, label: str = "tx") -> None:
    """Commit transaction via ExecutionOrderStorePort with retry/label semantics."""
    await resolve_port("execution_order_store", ExecutionOrderStorePort).commit_tx(tx=session, label=label)


def AgentNotifier() -> NotificationPort:
    """Resolve NotificationPort via ServiceContainer (preserves test patch seam)."""
    return resolve_port("notification_port", NotificationPort)


@dataclass
class ExecutionResult:
    """Hasil lengkap dari percobaan eksekusi, mulai dari sizing hingga MT5."""

    symbol: str
    analysis_id: Optional[int]
    decision: str  # buy | sell | avoid | wait

    # Sizing
    sizing: Optional[SizingResult]

    # Risk gate
    risk_approved: bool
    risk_checks_passed: list[str]
    risk_checks_failed: list[str]
    risk_rejection_reasons: list[str]

    # MT5 execution
    executed: bool
    mt5_ticket: Optional[int]
    executed_price: Optional[float]
    executed_lots: Optional[float]
    mt5_error: Optional[str]

    # DB
    position_id: Optional[int]

    # Metadata
    timestamp: datetime
    elapsed_ms: float

    def summary(self) -> str:
        if not self.risk_approved:
            return (
                f"BLOCKED [{self.symbol}] {self.decision.upper()} — RiskGate: {'; '.join(self.risk_rejection_reasons)}"
            )
        if self.executed:
            return (
                f"EXECUTED [{self.symbol}] {self.decision.upper()} "
                f"{self.executed_lots}lots @ {self.executed_price} | "
                f"ticket={self.mt5_ticket}"
            )
        return f"FAILED [{self.symbol}] {self.decision.upper()} — MT5: {self.mt5_error}"


_EXECUTED_ANALYSIS_IDS = {}
_LAST_CLEANUP_TIME = time.time()


def _executed_analysis_key(analysis_id: Any, is_paper: bool) -> tuple[Any, bool]:
    """Partition executed analysis ID cache keys by mode (paper vs live)."""
    if isinstance(analysis_id, int) and not isinstance(analysis_id, bool):
        return (int(analysis_id), bool(is_paper))
    return (analysis_id, bool(is_paper))


def is_analysis_executed(analysis_id: Any, is_paper: bool) -> bool:
    """Return True if analysis_id was executed in the matching mode (or recorded as a bare legacy int key)."""
    if analysis_id is None:
        return False
    mode_key = _executed_analysis_key(analysis_id, is_paper)
    return mode_key in _EXECUTED_ANALYSIS_IDS or analysis_id in _EXECUTED_ANALYSIS_IDS


def mark_analysis_executed(analysis_id: Any, is_paper: bool, ts: Optional[float] = None) -> None:
    """Record analysis_id execution timestamp scoped strictly to its execution mode."""
    if analysis_id is None:
        return
    _EXECUTED_ANALYSIS_IDS[_executed_analysis_key(analysis_id, is_paper)] = float(ts) if ts is not None else time.time()


class _LoopBoundLockProxy:
    """Thread-safe and event-loop-safe proxy for asyncio.Lock."""

    def __init__(self) -> None:
        self._locks: dict[Optional[asyncio.AbstractEventLoop], asyncio.Lock] = {}

    def _get_lock(self) -> asyncio.Lock:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop not in self._locks:
            self._locks[loop] = asyncio.Lock()
        return self._locks[loop]

    async def acquire(self) -> bool:
        return await self._get_lock().acquire()

    def release(self) -> None:
        self._get_lock().release()

    def locked(self) -> bool:
        return self._get_lock().locked()

    async def __aenter__(self) -> Any:
        return await self._get_lock().__aenter__()

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> Any:
        return await self._get_lock().__aexit__(exc_type, exc_val, exc_tb)


_EXECUTION_LOCK = _LoopBoundLockProxy()


class AnalysisPrunerState:
    """Manages TTL prune state and timestamp tracking for executed analysis IDs."""

    last_cleanup_time: float = _LAST_CLEANUP_TIME

    @classmethod
    def get_last_cleanup_time(cls) -> float:
        return float(cls.last_cleanup_time)

    @classmethod
    def set_last_cleanup_time(cls, ts: float) -> None:
        cls.last_cleanup_time = ts

    @classmethod
    def reset(cls) -> None:
        cls.last_cleanup_time = time.time()


def _prune_executed_analysis_ids(ttl_seconds: float = 86400.0) -> None:
    """
    Prune entries in _EXECUTED_ANALYSIS_IDS older than ttl_seconds (default 24h / 86,400s)
    to prevent memory leak over weeks of 24/7 uptime (M-8).
    Mutates dictionary in-place to preserve reference identity across imports.
    """
    now = time.time()
    last_cleanup = AnalysisPrunerState.get_last_cleanup_time()
    if (now - last_cleanup) >= 60.0 or len(_EXECUTED_ANALYSIS_IDS) > 200:
        expired = []
        for aid, ts in list(_EXECUTED_ANALYSIS_IDS.items()):
            if not isinstance(ts, (int, float)) or isinstance(ts, bool) or (now - ts) >= ttl_seconds:
                expired.append(aid)
        for aid in expired:
            _EXECUTED_ANALYSIS_IDS.pop(aid, None)
        AnalysisPrunerState.set_last_cleanup_time(now)


from monika.application.execution.service.executors.analysis_executor import AnalysisOrderComponent
from monika.application.execution.service.executors.paired_executor import PairedOrderComponent
from monika.application.execution.service.executors.preplanned_executor import PreplannedOrderComponent
from monika.application.execution.service.executors.proposal_executor import ProposalOrderComponent
from monika.application.execution.service.executors.tranche_executor import TrancheOrderComponent


class OrderExecutorComponent(
    ProposalOrderComponent,
    PreplannedOrderComponent,
    PairedOrderComponent,
    TrancheOrderComponent,
    AnalysisOrderComponent,
    _ExecutionServiceBase,
):
    """Mixin untuk alur eksekusi order (analisis tunggal, berpasangan, preplanned, tranche, proposal)."""


__all__ = [
    "ExecutionResult",
    "OrderExecutorComponent",
    "OrderExecutorMixin",
    "_EXECUTION_LOCK",
    "_EXECUTED_ANALYSIS_IDS",
    "is_analysis_executed",
    "mark_analysis_executed",
    "_LAST_CLEANUP_TIME",
    "_prune_executed_analysis_ids",
    "get_session",
    "transactional_advisory_lock",
    "safe_commit",
    "AgentNotifier",
]

OrderExecutorMixin = OrderExecutorComponent
