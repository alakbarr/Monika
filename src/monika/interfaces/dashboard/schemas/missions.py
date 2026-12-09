# ==============================================================================
# File: interfaces/dashboard/schemas/missions.py
# Description: Autonomous Missions & HITL Profile Approval Schemas
# ==============================================================================

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import Field

from monika.interfaces.dashboard.schemas.system import BaseSchema, ResponseSchema


class MissionSteerRequest(BaseSchema):
    instruction: str = Field(..., description="Mid-mission steering directive")


class MissionExtendRequest(BaseSchema):
    extra_waves: int = Field(default=12, ge=1, le=100)
    extra_hours: float = Field(default=2.0, ge=0.0, le=48.0)
    extra_paid_cost_usd: float = Field(default=5.0, ge=0.0, le=100.0)


class MissionApprovalActionRequest(BaseSchema):
    approval_id: str = Field(..., min_length=1)
    note: Optional[str] = Field(default=None)


class MissionListResponse(ResponseSchema):
    status: str = "success"
    count: int = 0
    missions: List[Dict[str, Any]] = Field(default_factory=list)


class MissionDetailResponse(ResponseSchema):
    status: str = "success"
    mission: Dict[str, Any] = Field(default_factory=dict)
    waves: List[Dict[str, Any]] = Field(default_factory=list)
    pareto_frontier: List[Dict[str, Any]] = Field(default_factory=list)
    pending_approvals: List[Dict[str, Any]] = Field(default_factory=list)
    deliverables: List[Dict[str, Any]] = Field(default_factory=list)
    remaining_holdout_audits: int = 0


class MissionActionResponse(ResponseSchema):
    status: str = "success"
    mission_id: str
    mission_status: str
    mission: Optional[Dict[str, Any]] = None
    message: str = ""


class MissionSteerResponse(ResponseSchema):
    status: str = "success"
    mission_id: str
    event_id: int
    instruction: str
    message: str = ""


class MissionApprovalActionResponse(ResponseSchema):
    status: str = "success"
    mission_id: str
    approval_id: str
    action_type: str
    profile_id: str
    approval_status: str
    target_mode: str = "PAPER"
    reloaded: Optional[bool] = None
    message: str = ""


class MissionDeliverablesResponse(ResponseSchema):
    status: str = "success"
    mission_id: str
    count: int = 0
    deliverables: List[Dict[str, Any]] = Field(default_factory=list)
