"""Execution service orchestration mixins."""

from monika.application.execution.service.emergency_manager import EmergencyManagerComponent
from monika.application.execution.service.order_executor import (
    _EXECUTED_ANALYSIS_IDS,
    _EXECUTION_LOCK,
    _LAST_CLEANUP_TIME,
    ExecutionResult,
    OrderExecutorComponent,
)
from monika.application.execution.service.order_lifecycle_service import OrderLifecycleService
from monika.application.execution.service.position_synchronizer import PositionSynchronizerComponent
from monika.application.execution.service.reconciliation import ReconciliationHelper
from monika.application.execution.service.risk_evaluator import RiskEvaluatorComponent
from monika.application.execution.service.base import _ExecutionServiceBase
from monika.domain.execution.order_creator import OrderCreator
from monika.domain.execution.sizing_calculator import SizingCalculator
from monika.domain.execution.state_machine import OrderStateMachine

# Register lifecycle transition handler for application execution service
OrderStateMachine.set_lifecycle_handler(OrderLifecycleService.transition_order_state)

__all__ = [
    "ExecutionResult",
    "_ExecutionServiceBase",
    "_ExecutionServiceMixinBase",
    "OrderExecutorComponent",
    "OrderExecutorMixin",
    "RiskEvaluatorComponent",
    "RiskEvaluatorMixin",
    "PositionSynchronizerComponent",
    "PositionSynchronizerMixin",
    "EmergencyManagerComponent",
    "EmergencyManagerMixin",
    "OrderStateMachine",
    "OrderLifecycleService",
    "ReconciliationHelper",
    "SizingCalculator",
    "OrderCreator",
    "_EXECUTION_LOCK",
    "_EXECUTED_ANALYSIS_IDS",
    "_LAST_CLEANUP_TIME",
]

EmergencyManagerMixin = EmergencyManagerComponent
OrderExecutorMixin = OrderExecutorComponent
PositionSynchronizerMixin = PositionSynchronizerComponent
RiskEvaluatorMixin = RiskEvaluatorComponent
_ExecutionServiceMixinBase = _ExecutionServiceBase
