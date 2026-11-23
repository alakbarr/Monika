"""Modular execution mixins decomposing OrderExecutor."""

from monika.application.execution.service.executors.analysis_executor import AnalysisOrderComponent
from monika.application.execution.service.executors.analysis_preflight import (
    AnalysisPreflightComponent,
    PreflightContext,
)
from monika.application.execution.service.executors.analysis_submission import AnalysisSubmissionComponent
from monika.application.execution.service.base import _ExecutionServiceBase
from monika.application.execution.service.executors.paired_executor import PairedOrderComponent
from monika.application.execution.service.executors.preplanned_executor import PreplannedOrderComponent
from monika.application.execution.service.executors.proposal_executor import ProposalOrderComponent
from monika.application.execution.service.executors.tranche_executor import TrancheOrderComponent

__all__ = [
    "_ExecutionServiceBase",
    "_ExecutionServiceMixinBase",
    "PreflightContext",
    "AnalysisPreflightComponent",
    "AnalysisPreflightMixin",
    "AnalysisSubmissionComponent",
    "AnalysisSubmissionMixin",
    "AnalysisOrderComponent",
    "AnalysisOrderMixin",
    "ProposalOrderComponent",
    "ProposalOrderMixin",
    "PreplannedOrderComponent",
    "PreplannedOrderMixin",
    "PairedOrderComponent",
    "PairedOrderMixin",
    "TrancheOrderComponent",
    "TrancheOrderMixin",
]

AnalysisOrderMixin = AnalysisOrderComponent
AnalysisPreflightMixin = AnalysisPreflightComponent
AnalysisSubmissionMixin = AnalysisSubmissionComponent
PairedOrderMixin = PairedOrderComponent
PreplannedOrderMixin = PreplannedOrderComponent
ProposalOrderMixin = ProposalOrderComponent
TrancheOrderMixin = TrancheOrderComponent
_ExecutionServiceMixinBase = _ExecutionServiceBase
