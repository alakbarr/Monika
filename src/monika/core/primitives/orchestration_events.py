# ==============================================================================
# File: core/primitives/orchestration_events.py
# ==============================================================================

"""Typed EventBus events for universal 47-role observability and executive orchestration."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from monika.core.primitives._event_base import AppEvent


@dataclass(frozen=True, slots=True)
class RoleExecutionObservedEvent(AppEvent):
    """Emitted on every role LLM completion or terminal failure (including 0-token errors)."""

    task_role: str = ""
    subsystem: str = ""
    model_name: str = ""
    status: str = "success"
    execution_time_ms: Optional[int] = None
    symbol: Optional[str] = None
    cycle_id: Optional[str] = None
    error: Optional[str] = None


@dataclass(frozen=True, slots=True)
class AgentDirectiveIssuedEvent(AppEvent):
    """Emitted when Monika or a Lead issues a durable directive."""

    directive_id: str = ""
    group_id: str = ""
    target_role: str = ""
    issuer_role: str = ""
    objective: str = ""
    priority: int = 2


@dataclass(frozen=True, slots=True)
class AgentDirectiveCompletedEvent(AppEvent):
    """Emitted when an agent directive completes or fails."""

    directive_id: str = ""
    group_id: str = ""
    target_role: str = ""
    status: str = "completed"
    summary: str = ""
    eval_mode: str = "async"
    revision_count: int = 0


@dataclass(frozen=True, slots=True)
class AgentObstacleReportedEvent(AppEvent):
    """Emitted immediately when any role or pipeline reports an obstacle or error."""

    group_id: str = ""
    agent_role: str = ""
    component: str = ""
    error_summary: str = ""
    severity: str = "P1"
    directive_id: Optional[str] = None


@dataclass(frozen=True, slots=True)
class AgentFeedbackIssuedEvent(AppEvent):
    """Emitted when Monika records an evaluation verdict and optional coaching feedback."""

    feedback_id: str = ""
    group_id: str = ""
    target_role: str = ""
    verdict: str = "APPROVED"
    feedback_summary: str = ""
    memory_key: Optional[str] = None


@dataclass(frozen=True, slots=True)
class ProactiveProposalSubmittedEvent(AppEvent):
    """Emitted when a domain Lead proposes a proactive action or investigation."""

    proposal_id: str = ""
    group_id: str = ""
    proposer_role: str = ""
    title: str = ""
    priority: int = 2


@dataclass(frozen=True, slots=True)
class AutonomousIncidentEvent(AppEvent):
    """Emitted when an incident is detected or self-healed across Tiers 0-3."""

    incident_id: str = ""
    fingerprint: str = ""
    severity: str = "P1"
    tier: int = 1
    component: str = ""
    summary: str = ""
    status: str = "open"


@dataclass(frozen=True, slots=True)
class ExecutiveDigestReadyEvent(AppEvent):
    """Emitted when an executive summary digest has been compiled and dispatched."""

    digest_id: str = ""
    incident_count: int = 0
    proposal_count: int = 0
    summary: str = ""


__all__ = [
    "AgentDirectiveCompletedEvent",
    "AgentDirectiveIssuedEvent",
    "AgentFeedbackIssuedEvent",
    "AgentObstacleReportedEvent",
    "AutonomousIncidentEvent",
    "ExecutiveDigestReadyEvent",
    "ProactiveProposalSubmittedEvent",
    "RoleExecutionObservedEvent",
]
