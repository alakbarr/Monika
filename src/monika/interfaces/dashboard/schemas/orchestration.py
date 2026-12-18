# ==============================================================================
# File: interfaces/dashboard/schemas/orchestration.py
# Description: Executive Orchestration Control Plane & Group Resume Schemas
# ==============================================================================

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import Field

from monika.interfaces.dashboard.schemas.agents import AgentGroupMessageItem
from monika.interfaces.dashboard.schemas.system import BaseSchema, ResponseSchema


class AgentInterruptClearResponse(ResponseSchema):
    status: str = "resumed"
    group_id: str
    was_interrupted: bool = False
    cleared_by: str
    message: AgentGroupMessageItem


class OrchestrationStatusResponse(ResponseSchema):
    status: str = "success"
    daemon: Dict[str, Any] = Field(default_factory=dict)
    briefing: Dict[str, Any] = Field(default_factory=dict)


class AgentDirectiveItem(ResponseSchema):
    directive_id: str
    group_id: str
    target_role: str
    issuer_role: str
    objective: str
    status: str = "pending"
    priority: int = 2
    hop_count: int = 0
    revision_count: int = 0
    parent_directive_id: Optional[str] = None
    eval_mode: str = "async"
    result_summary: Optional[str] = None
    error_text: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class AgentDirectiveListResponse(ResponseSchema):
    status: str = "success"
    count: int = 0
    directives: List[AgentDirectiveItem] = Field(default_factory=list)


class AgentDirectiveCreateRequest(BaseSchema):
    group_id: str = Field(..., min_length=1, max_length=64)
    objective: str = Field(..., min_length=2, max_length=4000)
    target_role: Optional[str] = Field(default=None, max_length=64)
    priority: int = Field(default=2, ge=0, le=3)
    eval_mode: Literal["async", "caller_handles"] = "async"


class AgentDirectiveResponse(ResponseSchema):
    status: str = "success"
    created: bool = True
    directive: AgentDirectiveItem


class AutonomousIncidentItem(ResponseSchema):
    incident_id: str
    fingerprint: str
    severity: str = "P1"
    tier: int = 1
    component: str
    summary: str
    status: str = "open"
    occurrences: int = 1
    actions_taken_json: Optional[str] = None
    resolution_notes: Optional[str] = None
    first_seen_at: Optional[str] = None
    last_seen_at: Optional[str] = None
    resolved_at: Optional[str] = None


class AutonomousIncidentListResponse(ResponseSchema):
    status: str = "success"
    count: int = 0
    incidents: List[AutonomousIncidentItem] = Field(default_factory=list)


class ProactiveProposalItem(ResponseSchema):
    proposal_id: str
    group_id: str
    proposer_role: str
    title: str
    rationale: str
    proposed_action_json: Optional[str] = None
    priority: int = 2
    status: str = "pending"
    decided_by: Optional[str] = None
    decision_notes: Optional[str] = None
    created_at: Optional[str] = None
    decided_at: Optional[str] = None


class ProactiveProposalListResponse(ResponseSchema):
    status: str = "success"
    count: int = 0
    proposals: List[ProactiveProposalItem] = Field(default_factory=list)


class ProactiveProposalDecideRequest(BaseSchema):
    decision: Literal["approved", "rejected", "escalated"]
    decision_notes: Optional[str] = Field(default=None, max_length=1000)


class ProactiveProposalResponse(ResponseSchema):
    status: str = "success"
    proposal: ProactiveProposalItem


class AgentFeedbackItem(ResponseSchema):
    feedback_id: str
    group_id: str
    target_role: str
    verdict: str
    feedback_summary: str
    eval_source: str = "deterministic"
    directive_id: Optional[str] = None
    report_id: Optional[int] = None
    memory_key: Optional[str] = None
    created_at: Optional[str] = None


class AgentFeedbackListResponse(ResponseSchema):
    status: str = "success"
    count: int = 0
    feedback: List[AgentFeedbackItem] = Field(default_factory=list)


class ExecutiveDigestResponse(ResponseSchema):
    status: str = "success"
    sent: bool = False
    delivered: bool = False
    queued_flushed: int = 0
    slot_key: str = ""
    briefing: Dict[str, Any] = Field(default_factory=dict)


__all__ = [
    "AgentDirectiveCreateRequest",
    "AgentDirectiveItem",
    "AgentDirectiveListResponse",
    "AgentDirectiveResponse",
    "AgentFeedbackItem",
    "AgentFeedbackListResponse",
    "AgentInterruptClearResponse",
    "AutonomousIncidentItem",
    "AutonomousIncidentListResponse",
    "ExecutiveDigestResponse",
    "OrchestrationStatusResponse",
    "ProactiveProposalDecideRequest",
    "ProactiveProposalItem",
    "ProactiveProposalListResponse",
    "ProactiveProposalResponse",
]
