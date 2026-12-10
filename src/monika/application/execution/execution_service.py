# ==============================================================================
# File: execution/execution_service.py
# ==============================================================================

"""
Layanan Eksekusi (Execution Service) - Backward-Compatible Facade.

Refactored into modular components under `execution/service/`:
- `order_executor.py`: OrderExecutorComponent for order placement, preplanned orders, and DB tracking.
- `risk_evaluator.py`: RiskEvaluatorComponent for sizing, open position counting, and equity checks.
- `position_synchronizer.py`: PositionSynchronizerComponent for MT5 position syncing and SL/TP maintenance.
- `emergency_manager.py`: EmergencyManagerComponent for emergency ticket closure and kill-switch.
"""

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional

import monika.application.bootstrap as _bootstrap
from monika.application.execution.service.emergency_manager import EmergencyManagerComponent
from monika.application.execution.service.order_executor import (
    _EXECUTED_ANALYSIS_IDS,
    _EXECUTION_LOCK,
    _LAST_CLEANUP_TIME,
    ExecutionResult,
    OrderExecutorComponent,
    get_session,
    transactional_advisory_lock,
)
from monika.application.execution.service.position_synchronizer import PositionSynchronizerComponent
from monika.application.execution.service.risk_evaluator import RiskEvaluatorComponent
from monika.core.config.settings import resolve_execution_adapter_type
from monika.domain.ports.broker_gateway_port import BrokerGatewayPort, OrderRateThrottlerPort
from monika.domain.ports.execution import BrokerPort
from monika.domain.risk.mode_resolver import resolve_paper_trading_enabled
from monika.domain.risk.position_sizing import PositionSizer, SizingResult
from monika.domain.risk.risk_gate import RiskGate

logger = logging.getLogger("TradingAgent.ExecutionService")


def RateThrottler(settings: Optional[dict] = None) -> OrderRateThrottlerPort:
    """Resolve a configured OrderRateThrottlerPort through BrokerGatewayPort."""
    return _bootstrap.resolve_port("broker_gateway_port", BrokerGatewayPort).create_rate_throttler(settings or {})


# ---------------------------------------------------------------------------
# Layanan Eksekusi (Execution Service)
# ---------------------------------------------------------------------------


class ExecutionService(
    OrderExecutorComponent, RiskEvaluatorComponent, PositionSynchronizerComponent, EmergencyManagerComponent
):
    """
    Mengorkestrasi seluruh jalur dari analisis AI hingga eksekusi MT5.
    Backward-compatible facade combining modular execution service mixins.
    """

    def __init__(
        self,
        settings: dict,
        mt5_client: Optional[Any] = None,
        dry_run: bool = False,
        broker_adapter: Optional[BrokerPort] = None,
        risk_gate: Optional[RiskGate] = None,
        *,
        broker_gateway: Optional[BrokerGatewayPort] = None,
        position_sizer: Optional[PositionSizer] = None,
    ):
        """
        Args:
            settings:       Full settings dict.
            mt5_client:     Shared broker terminal client instance.
            dry_run:        If True, skips actual live order placement.
            broker_adapter: Standardized broker adapter interface.
            risk_gate:      Optional existing RiskGate instance.
            position_sizer: Optional shared PositionSizer instance.
        """
        from monika.application.bootstrap import resolve_shared_position_sizer, resolve_shared_risk_gate
        from monika.application.execution.broker_registry import BrokerAdapterRegistry

        self.settings = settings
        gateway = _bootstrap.resolve_port("broker_gateway_port", BrokerGatewayPort, broker_gateway)
        self._broker_gateway = gateway
        self.dry_run = resolve_paper_trading_enabled(self.settings, dry_run=dry_run)
        self._execution_lock = asyncio.Lock()

        chosen_adapter = broker_adapter
        if chosen_adapter is None:
            adapter_key = resolve_execution_adapter_type(
                self.settings if isinstance(self.settings, dict) else {}, default=""
            )
            chosen_adapter = (
                BrokerAdapterRegistry.get(adapter_key)
                if adapter_key and adapter_key not in ("live", "mt5", "mt5_live")
                else None
            )

        if mt5_client is not None:
            self.mt5 = mt5_client
        elif chosen_adapter is not None and not gateway.is_live_terminal_broker(chosen_adapter):
            # Non-terminal adapters (SimulatedBrokerAdapter, RemoteMT5GatewayAdapter, etc.) must not
            # spawn a local MetaTrader5 terminal worker during sizing or kill-switch handling.
            self.mt5 = getattr(chosen_adapter, "mt5_client", None) or chosen_adapter
        else:
            self.mt5 = gateway.create_terminal_client(self.settings)
        self.mt5_client = self.mt5  # Parity attribute alias
        self.sizer = (
            position_sizer
            if position_sizer is not None
            else resolve_shared_position_sizer(settings=settings, mt5_client=self.mt5)
        )
        self.gate = (
            risk_gate if risk_gate is not None else resolve_shared_risk_gate(settings=settings, mt5_client=self.mt5)
        )
        self.risk_gate = self.gate  # Backward-compatible alias

        if chosen_adapter is not None:
            self.broker_adapter = chosen_adapter
        else:
            self.broker_adapter = gateway.create_live_broker(
                self.mt5,
                settings=self.settings,
                dry_run=self.dry_run,
                service=self,
            )

        from monika.application.benchmark.trade_trajectory_logger import TradeTrajectoryLogger
        from monika.application.execution.effect_gate import EffectGate
        from monika.domain.execution.verification_engine import EvidenceFirstVerifier

        self.evidence_verifier = EvidenceFirstVerifier(settings)
        self.trajectory_logger = TradeTrajectoryLogger()
        self.rate_throttler = gateway.create_rate_throttler(self.settings)
        self.effect_gate = EffectGate()
        self.idempotency_guard = gateway.idempotency

    async def aclose(self) -> None:
        """Gracefully release broker adapter, rate throttler, and in-flight execution resources."""
        import inspect

        if hasattr(self, "broker_adapter") and hasattr(self.broker_adapter, "aclose"):
            try:
                res = self.broker_adapter.aclose()
                if inspect.isawaitable(res):
                    await res
            except Exception as e:
                logger.debug(f"[ExecutionService] Error closing broker_adapter: {e}")
        if hasattr(self, "mt5") and hasattr(self.mt5, "disconnect"):
            try:
                res = self.mt5.disconnect()
                if inspect.isawaitable(res):
                    await res
            except Exception as e:
                logger.debug(f"[ExecutionService] Error disconnecting MT5: {e}")


__all__ = [
    "ExecutionResult",
    "ExecutionService",
    "OrderExecutorComponent",
    "RiskEvaluatorComponent",
    "RiskEvaluatorMixin",
    "PositionSynchronizerComponent",
    "PositionSynchronizerMixin",
    "EmergencyManagerComponent",
    "EmergencyManagerMixin",
    "RateThrottler",
    "_EXECUTION_LOCK",
    "_EXECUTED_ANALYSIS_IDS",
    "_LAST_CLEANUP_TIME",
    "get_session",
    "transactional_advisory_lock",
    "PositionSizer",
    "RiskGate",
]

EmergencyManagerMixin = EmergencyManagerComponent
PositionSynchronizerMixin = PositionSynchronizerComponent
RiskEvaluatorMixin = RiskEvaluatorComponent
