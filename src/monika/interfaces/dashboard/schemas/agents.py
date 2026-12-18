# ==============================================================================
# File: interfaces/dashboard/schemas/agents.py
# Description: Hierarchical Sub-Agent Rooms, Reports & Cooperative Interrupt Schemas
# ==============================================================================

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import Field

from monika.interfaces.dashboard.schemas.system import BaseSchema, ResponseSchema


class AgentRoleMetaItem(ResponseSchema):
    role: str
    effective_config_role: str
    primary_model: Optional[str] = None
    fallback_1: Optional[str] = None
    fallbacks: List[str] = Field(default_factory=list)
    provider: Optional[str] = None
    thinking: Optional[Any] = None
    temperature: Optional[float] = None
    max_tokens: Optional[int] = None
    is_fast_reflex: bool = False
    chat_allowed: bool = True


class AgentGroupItem(ResponseSchema):
    group_id: str
    label: str
    description: str
    is_orchestration: bool = False
    lead: AgentRoleMetaItem
    subagents: List[AgentRoleMetaItem] = Field(default_factory=list)
    interrupted: bool = False
    interrupt_info: Optional[Dict[str, Any]] = None
    running: bool = False
    report_count: int = 0
    latest_report_at: Optional[str] = None
    latest_report_title: Optional[str] = None
    active_directives_count: int = 0
    open_incidents_count: int = 0


class AgentHierarchyResponse(ResponseSchema):
    status: str = "success"
    critical_execution_locked: bool = False
    critical_reason: Optional[str] = None
    groups: List[AgentGroupItem] = Field(default_factory=list)


class AgentGroupMessageItem(ResponseSchema):
    id: int
    group_id: str
    sender_role: str
    sender_type: str = "agent"
    target_role: Optional[str] = None
    message_type: str = "chat"
    content: str
    metadata_json: Optional[str] = None
    cycle_id: Optional[str] = None
    created_at: Optional[str] = None


class AgentGroupMessagesResponse(ResponseSchema):
    group_id: str
    count: int = 0
    messages: List[AgentGroupMessageItem] = Field(default_factory=list)


class AgentTaskReportItem(ResponseSchema):
    id: int
    group_id: str
    agent_role: str
    title: str
    summary: str
    payload_json: Optional[str] = None
    status: str = "completed"
    symbol: Optional[str] = None
    cycle_id: Optional[str] = None
    duration_ms: Optional[int] = None
    created_at: Optional[str] = None


class AgentTaskReportsResponse(ResponseSchema):
    group_id: str
    count: int = 0
    reports: List[AgentTaskReportItem] = Field(default_factory=list)


class AgentGroupChatRequest(BaseSchema):
    content: str = Field(..., min_length=1, max_length=8000)
    target_role: Optional[str] = Field(default=None, max_length=64)
    sender_role: str = Field(default="user", max_length=64)


class AgentGroupChatResponse(ResponseSchema):
    status: str = "success"
    group_id: str
    target_role: str
    model_used: Optional[str] = None
    user_message: AgentGroupMessageItem
    agent_message: AgentGroupMessageItem


class AgentInterruptRequest(BaseSchema):
    reason: str = Field(default="Operator requested cooperative interrupt", max_length=500)


class AgentInterruptResponse(ResponseSchema):
    status: str = "interrupted"
    group_id: str
    reason: str
    requested_by: str
    requested_at: str
    message: AgentGroupMessageItem
