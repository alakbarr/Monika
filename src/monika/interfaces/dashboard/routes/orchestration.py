# ==============================================================================
# File: interfaces/dashboard/routes/orchestration.py
# Description: Executive Orchestration Control Plane REST API Endpoints
# ==============================================================================

from __future__ import annotations

import secrets
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from monika.application.orchestrator._executive_wiring import (
    get_autonomous_daemon,
    get_executive_reporting_service,
)
from monika.application.services.agent_orchestration_hub import AgentOrchestrationHub
from monika.application.services.agent_room_service import AgentRoomService
from monika.core.container import resolve_port
from monika.core.primitives.event_bus import AgentDirectiveIssuedEvent, get_event_bus
from monika.domain.agents.hierarchy import MONIKA_AGENT_ID, get_group_spec
from monika.domain.ports.orchestration_store_port import OrchestrationStorePort
from monika.interfaces.dashboard.auth import require_owner_dep
from monika.interfaces.dashboard.schemas.orchestration import (
    AgentDirectiveCreateRequest,
    AgentDirectiveListResponse,
    AgentDirectiveResponse,
    AgentFeedbackListResponse,
    AutonomousIncidentListResponse,
    ExecutiveDigestResponse,
    OrchestrationStatusResponse,
    ProactiveProposalDecideRequest,
    ProactiveProposalListResponse,
    ProactiveProposalResponse,
)

orchestration_router = APIRouter(
    tags=["Orchestration"],
    dependencies=[Depends(require_owner_dep)],
)


def _store() -> OrchestrationStorePort:
    return resolve_port("orchestration_store", OrchestrationStorePort)


@orchestration_router.get(
    "/api/v1/orchestration/status",
    response_model=OrchestrationStatusResponse,
)
async def get_orchestration_status(request: Request) -> dict[str, Any]:
    """Return single-leader daemon state and consolidated executive briefing."""
    briefing = await get_executive_reporting_service().build_executive_briefing()
    return {
        "status": "success",
        "daemon": get_autonomous_daemon().status_snapshot(),
        "briefing": briefing,
    }


@orchestration_router.get(
    "/api/v1/orchestration/directives",
    response_model=AgentDirectiveListResponse,
)
async def list_orchestration_directives(
    request: Request,
    group_id: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    """List durable executive directives across domain groups."""
    rows = await _store().list_directives(group_id=group_id, status=status, limit=limit)
    return {"status": "success", "count": len(rows), "directives": rows}


@orchestration_router.post(
    "/api/v1/orchestration/directives",
    response_model=AgentDirectiveResponse,
)
async def create_orchestration_directive(
    payload: AgentDirectiveCreateRequest,
    request: Request,
) -> dict[str, Any]:
    """Issue a validated executive directive into the control plane and target room."""
    spec = get_group_spec(payload.group_id)
    if spec is None:
        raise HTTPException(status_code=404, detail=f"Unknown agent group: {payload.group_id!r}")
    target = (payload.target_role or spec.lead_role).strip().lower()
    actor = str(getattr(request.state, "principal_id", MONIKA_AGENT_ID) or MONIKA_AGENT_ID)
    try:
        AgentOrchestrationHub.validate_delegation_guard(content=payload.objective, target_role=target)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    directive_id = f"dir_{secrets.token_hex(6)}"
    row, created = await _store().create_directive(
        directive_id=directive_id,
        group_id=spec.group_id,
        target_role=target,
        issuer_role=actor,
        objective=payload.objective,
        idempotency_key=f"api:{directive_id}",
        priority=payload.priority,
        eval_mode=payload.eval_mode,
    )
    await AgentRoomService.post_room_activity(
        group_id=spec.group_id,
        sender_role=actor,
        target_role=target,
        content=f"[DIRECTIVE {directive_id}] {payload.objective}",
        message_type="delegation",
    )
    await get_event_bus().publish(
        AgentDirectiveIssuedEvent(
            directive_id=directive_id,
            group_id=spec.group_id,
            target_role=target,
            issuer_role=actor,
            objective=payload.objective[:300],
            priority=payload.priority,
        )
    )
    return {"status": "success", "created": created, "directive": row}


@orchestration_router.get(
    "/api/v1/orchestration/incidents",
    response_model=AutonomousIncidentListResponse,
)
async def list_orchestration_incidents(
    request: Request,
    status: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    """List autonomous Tier 0-3 self-healing and escalation incidents."""
    rows = await _store().list_incidents(status=status, limit=limit)
    return {"status": "success", "count": len(rows), "incidents": rows}


@orchestration_router.get(
    "/api/v1/orchestration/proposals",
    response_model=ProactiveProposalListResponse,
)
async def list_orchestration_proposals(
    request: Request,
    status: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    """List proactive Lead proposals awaiting or completed by executive triage."""
    rows = await _store().list_proposals(status=status, limit=limit)
    return {"status": "success", "count": len(rows), "proposals": rows}


@orchestration_router.post(
    "/api/v1/orchestration/proposals/{proposal_id}/decide",
    response_model=ProactiveProposalResponse,
)
async def decide_orchestration_proposal(
    proposal_id: str,
    payload: ProactiveProposalDecideRequest,
    request: Request,
) -> dict[str, Any]:
    """Approve, reject, or escalate a proactive Lead proposal."""
    actor = str(getattr(request.state, "principal_id", "owner") or "owner")
    row = await _store().decide_proposal(
        proposal_id=proposal_id,
        status=payload.decision,
        decided_by=actor,
        decision_notes=payload.decision_notes,
    )
    if row is None:
        raise HTTPException(status_code=404, detail=f"Proposal {proposal_id!r} not found")
    return {"status": "success", "proposal": row}


@orchestration_router.get(
    "/api/v1/orchestration/feedback",
    response_model=AgentFeedbackListResponse,
)
async def list_orchestration_feedback(
    request: Request,
    group_id: Optional[str] = Query(default=None),
    target_role: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    """List Monika's closed-loop evaluation & coaching feedback history."""
    rows = await _store().list_feedback(group_id=group_id, target_role=target_role, limit=limit)
    return {"status": "success", "count": len(rows), "feedback": rows}


@orchestration_router.post(
    "/api/v1/orchestration/digest/trigger",
    response_model=ExecutiveDigestResponse,
)
async def trigger_executive_digest(request: Request) -> dict[str, Any]:
    """Trigger immediate Executive Digest compilation and delivery."""
    res = await get_executive_reporting_service().send_executive_digest(force=True)
    return {
        "status": "success",
        "sent": bool(res.get("sent", False)),
        "delivered": bool(res.get("delivered", False)),
        "queued_flushed": int(res.get("queued_flushed", 0) or 0),
        "slot_key": str(res.get("slot_key", "")),
        "briefing": dict(res.get("briefing") or {}),
    }


__all__ = [
    "create_orchestration_directive",
    "decide_orchestration_proposal",
    "get_orchestration_status",
    "list_orchestration_directives",
    "list_orchestration_feedback",
    "list_orchestration_incidents",
    "list_orchestration_proposals",
    "orchestration_router",
    "trigger_executive_digest",
]
