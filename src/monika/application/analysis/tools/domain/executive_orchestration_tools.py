# ==============================================================================
# File: application/analysis/tools/domain/executive_orchestration_tools.py
# ==============================================================================

"""
Executive Orchestration Tools Giving Monika End-to-End Organizational Control.

Exposes 7 tools (2 audited parallel-safe read tools + 5 mutating orchestration tools):
1. `get_agent_organization_status`
2. `get_executive_briefing`
3. `dispatch_agent_directive`
4. `orchestrate_agent_swarm`
5. `broadcast_agent_directive`
6. `evaluate_and_give_feedback`
7. `control_agent_group`
"""

from __future__ import annotations

import asyncio
import importlib
import json
import secrets
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

from monika.application.analysis.tools.unified_registry import unified_tool_registry
from monika.core.container import get_container, get_runtime_hook, resolve_port
from monika.core.primitives.event_bus import (
    AgentDirectiveCompletedEvent,
    AgentDirectiveIssuedEvent,
    get_event_bus,
)
from monika.core.security.prompt_injection_scanner import PromptInjectionScanner
from monika.core.security.tool_classification import ToolCapability
from monika.domain.agents.hierarchy import (
    MONIKA_AGENT_ID,
    ORCHESTRATION_GROUP_ID,
    get_group_spec,
    list_agent_groups,
)
from monika.domain.ports.orchestration_store_port import OrchestrationStorePort


class GetOrganizationStatusInput(BaseModel):
    """Input for inspecting Monika's 9-room agent organization and active control-plane queues."""

    group_id: Optional[str] = Field(default=None, description="Optional group_id filter to inspect a single room.")


class GetExecutiveBriefingInput(BaseModel):
    """Input for fetching Monika's on-demand SSOT Executive Briefing."""

    force_digest: bool = Field(
        default=False,
        description="Set True to also dispatch a formatted Executive Digest immediately.",
    )


class DispatchAgentDirectiveInput(BaseModel):
    """Input for dispatching a single durable directive from Monika to a group Lead or subagent."""

    group_id: str = Field(..., min_length=1, max_length=64, description="Target room group_id (e.g. 'macro', 'news').")
    objective: str = Field(..., min_length=2, max_length=4000, description="Concrete directive objective.")
    target_role: Optional[str] = Field(
        default=None, max_length=64, description="Optional canonical role inside group_id; defaults to group Lead."
    )
    priority: int = Field(default=2, ge=0, le=3, description="Priority 0 (P0 highest) .. 3 (P3 low).")
    await_reply: bool = Field(
        default=True, description="Await the target agent's immediate reply inline (uses caller_handles immunity)."
    )
    hop_count: int = Field(default=0, ge=0, le=10, description="Current hierarchical delegation hop count.")
    visited_roles: list[str] = Field(default_factory=list, description="Previously visited roles for cycle guard.")


class OrchestrateAgentSwarmInput(BaseModel):
    """Input for fanning out a coordinated directive in parallel across multiple agent groups."""

    group_ids: list[str] = Field(..., min_length=1, max_length=8, description="List of target domain group_ids.")
    objective: str = Field(..., min_length=2, max_length=4000, description="Shared mission or question for the swarm.")
    priority: int = Field(default=2, ge=0, le=3, description="Directive priority 0..3.")


class BroadcastAgentDirectiveInput(BaseModel):
    """Input for broadcasting a cross-team directive via Orchestration HQ and domain rooms."""

    content: str = Field(..., min_length=2, max_length=4000, description="Directive announcement message.")
    target_groups: list[str] = Field(
        default_factory=list, description="Target domain group_ids; empty broadcasts to all 8 domain Leads."
    )
    priority: int = Field(default=2, ge=0, le=3, description="Directive priority 0..3.")


class EvaluateAndGiveFeedbackInput(BaseModel):
    """Input for evaluating an agent deliverable/obstacle and storing coaching feedback."""

    group_id: str = Field(..., min_length=1, max_length=64)
    target_role: str = Field(..., min_length=1, max_length=64)
    status: str = Field(default="completed", max_length=32)
    summary: str = Field(..., min_length=1, max_length=4000)
    directive_id: Optional[str] = Field(default=None, max_length=64)
    revision_count: int = Field(default=0, ge=0, le=5)


class ControlAgentGroupInput(BaseModel):
    """Input for interrupting, resuming, or checking runtime status of a domain room."""

    group_id: str = Field(..., min_length=1, max_length=64)
    action: Literal["interrupt", "resume", "status"]
    reason: str = Field(default="Monika executive control", max_length=500)


def _extract_settings(context: Any) -> Optional[dict[str, Any]]:
    if isinstance(context, dict) and isinstance(context.get("settings"), dict):
        return context["settings"]
    raw_settings = getattr(context, "settings", None)
    return raw_settings if isinstance(raw_settings, dict) else None


def _extract_session_factory(context: Any) -> Any:
    return context.get("session_factory") if isinstance(context, dict) else getattr(context, "session_factory", None)


def _resolve_hook_symbol(hook_name: str, _module_path: str = "", _attr_name: str = "") -> Any:
    hook = get_runtime_hook(hook_name)
    if not callable(hook):
        importlib.import_module("monika.application.bootstrap")
        hook = get_runtime_hook(hook_name)
    if not callable(hook):
        raise RuntimeError(f"Runtime hook {hook_name!r} is not registered.")
    return hook()


def _room_service() -> Any:
    return _resolve_hook_symbol("get_agent_room_service_cls")


@unified_tool_registry.register(
    name="get_agent_organization_status",
    category="MULTI_AGENT",
    input_model=GetOrganizationStatusInput,
    parallel_safe=True,
    capability=ToolCapability.READ,
)
async def handle_get_agent_organization_status(
    params: GetOrganizationStatusInput,
    context: Optional[Any] = None,
) -> str:
    """Return a concise JSON snapshot of Monika's 9-room agent organization and active daemon status."""
    get_autonomous_daemon = _resolve_hook_symbol("get_autonomous_daemon_fn")
    AgentRoomService = _room_service()

    settings = _extract_settings(context)
    sf = _extract_session_factory(context)
    snap = await AgentRoomService.get_hierarchy_snapshot(settings=settings, session_factory=sf)
    groups = snap.get("groups", [])
    if params.group_id:
        groups = [g for g in groups if str(g.get("group_id")) == params.group_id.strip().lower()]
    payload = {
        "daemon": get_autonomous_daemon().status_snapshot(),
        "critical_execution_locked": snap.get("critical_execution_locked", False),
        "groups": [
            {
                "group_id": g["group_id"],
                "lead": g["lead"]["role"],
                "subagent_count": len(g["subagents"]),
                "running": g["running"],
                "interrupted": g["interrupted"],
                "active_directives_count": g.get("active_directives_count", 0),
                "open_incidents_count": g.get("open_incidents_count", 0),
                "report_count": g.get("report_count", 0),
            }
            for g in groups
        ],
    }
    return json.dumps(payload, indent=2, default=str)


@unified_tool_registry.register(
    name="get_executive_briefing",
    category="MULTI_AGENT",
    input_model=GetExecutiveBriefingInput,
    parallel_safe=True,
    capability=ToolCapability.READ,
)
async def handle_get_executive_briefing(
    params: GetExecutiveBriefingInput,
    context: Optional[Any] = None,
) -> str:
    """Fetch Monika's unified Executive Briefing (and optionally dispatch the formatted digest)."""
    get_executive_reporting_service = _resolve_hook_symbol("get_executive_reporting_service_fn")

    settings = _extract_settings(context)
    sf = _extract_session_factory(context)
    reporting = get_executive_reporting_service()
    if params.force_digest:
        res = await reporting.send_executive_digest(force=True, settings=settings, session_factory=sf)
        return json.dumps(res, indent=2, default=str)
    briefing = await reporting.build_executive_briefing(settings=settings, session_factory=sf)
    return json.dumps(briefing, indent=2, default=str)


@unified_tool_registry.register(
    name="dispatch_agent_directive",
    category="MULTI_AGENT",
    input_model=DispatchAgentDirectiveInput,
    timeout_seconds=120.0,
    parallel_safe=False,
    capability=ToolCapability.ADMIN_CONTROL,
)
async def handle_dispatch_agent_directive(
    params: DispatchAgentDirectiveInput,
    context: Optional[Any] = None,
) -> str:
    """Dispatch a durable directive from Monika to a specific domain room Lead or subagent."""
    AgentOrchestrationHub = _resolve_hook_symbol("get_agent_orchestration_hub_cls")
    AgentRoomService = _room_service()

    spec = get_group_spec(params.group_id)
    if spec is None:
        return json.dumps({"status": "error", "error": f"Unknown group_id: {params.group_id!r}"})
    target = (params.target_role or spec.lead_role).strip().lower()
    settings = _extract_settings(context)
    sf = _extract_session_factory(context)
    orch_cfg = (settings or {}).get("autonomous_orchestrator", {}) if isinstance(settings, dict) else {}
    max_hops = int(orch_cfg.get("max_delegation_hops", 3) or 3) if isinstance(orch_cfg, dict) else 3

    try:
        AgentOrchestrationHub.validate_delegation_guard(
            content=params.objective,
            target_role=target,
            hop_count=params.hop_count,
            max_hops=max_hops,
            visited_roles=params.visited_roles,
        )
    except ValueError as exc:
        return json.dumps({"status": "rejected", "error": str(exc)})

    directive_id = f"dir_{secrets.token_hex(6)}"
    eval_mode = "caller_handles" if params.await_reply else "async"
    if get_container().has("orchestration_store"):
        orch = resolve_port("orchestration_store", OrchestrationStorePort)
        await orch.create_directive(
            directive_id=directive_id,
            group_id=spec.group_id,
            target_role=target,
            issuer_role=MONIKA_AGENT_ID,
            objective=params.objective,
            idempotency_key=f"tool:{directive_id}",
            priority=params.priority,
            hop_count=params.hop_count + 1,
            eval_mode=eval_mode,
            tx_opener=sf,
        )
    await get_event_bus().publish(
        AgentDirectiveIssuedEvent(
            directive_id=directive_id,
            group_id=spec.group_id,
            target_role=target,
            issuer_role=MONIKA_AGENT_ID,
            objective=params.objective[:300],
            priority=params.priority,
        )
    )

    if not params.await_reply:
        await AgentRoomService.post_room_activity(
            group_id=spec.group_id,
            sender_role=MONIKA_AGENT_ID,
            target_role=target,
            content=f"[DIRECTIVE {directive_id}] {params.objective}",
            message_type="delegation",
            session_factory=sf,
        )
        return json.dumps(
            {"status": "queued", "directive_id": directive_id, "group_id": spec.group_id, "target_role": target}
        )

    chat_res = await AgentRoomService.send_room_chat(
        group_id=spec.group_id,
        content=params.objective,
        target_role=target,
        sender_role=MONIKA_AGENT_ID,
        settings=settings,
        session_factory=sf,
    )
    reply_text = str(chat_res.get("agent_message", {}).get("content") or "")
    if get_container().has("orchestration_store"):
        orch = resolve_port("orchestration_store", OrchestrationStorePort)
        await orch.update_directive_status(
            directive_id=directive_id,
            status="completed",
            result_summary=reply_text[:1000],
            tx_opener=sf,
        )
    await get_event_bus().publish(
        AgentDirectiveCompletedEvent(
            directive_id=directive_id,
            group_id=spec.group_id,
            target_role=target,
            status="completed",
            summary=reply_text[:1000],
            eval_mode="caller_handles",
        )
    )
    return json.dumps(
        {
            "status": "completed",
            "directive_id": directive_id,
            "group_id": spec.group_id,
            "target_role": target,
            "reply": reply_text,
        },
        default=str,
    )


@unified_tool_registry.register(
    name="orchestrate_agent_swarm",
    category="MULTI_AGENT",
    input_model=OrchestrateAgentSwarmInput,
    timeout_seconds=180.0,
    parallel_safe=False,
    capability=ToolCapability.ADMIN_CONTROL,
)
async def handle_orchestrate_agent_swarm(
    params: OrchestrateAgentSwarmInput,
    context: Optional[Any] = None,
) -> str:
    """Coordinate parallel multi-group execution via TaskGroup and summarize responses."""
    AgentRoomService = _room_service()

    scan = PromptInjectionScanner.scan(params.objective)
    if not scan.is_safe:
        return json.dumps(
            {
                "status": "rejected",
                "error": f"PromptInjectionScanner blocked swarm objective ({scan.threat_score:.2f}).",
            }
        )

    valid_specs = [
        s
        for gid in dict.fromkeys(params.group_ids)
        if (s := get_group_spec(gid)) is not None and not s.is_orchestration
    ]
    if not valid_specs:
        return json.dumps({"status": "error", "error": "No valid non-orchestration group_ids provided."})

    settings = _extract_settings(context)
    sf = _extract_session_factory(context)
    results: dict[str, dict[str, str]] = {}

    async def _run_group(gid: str, lead: str) -> None:
        try:
            res = await AgentRoomService.send_room_chat(
                group_id=gid,
                content=params.objective,
                target_role=lead,
                sender_role=MONIKA_AGENT_ID,
                settings=settings,
                session_factory=sf,
            )
            results[gid] = {
                "status": "completed",
                "lead_role": lead,
                "reply": str(res.get("agent_message", {}).get("content") or ""),
            }
        except Exception as exc:
            results[gid] = {"status": "error", "lead_role": lead, "error": str(exc)}

    async with asyncio.TaskGroup() as tg:
        for spec in valid_specs:
            _ = tg.create_task(_run_group(spec.group_id, spec.lead_role))

    summary_lines = [f"[SWARM SYNTHESIS] Objective: {params.objective[:200]}"]
    for gid, outcome in results.items():
        snippet = outcome.get("reply") or outcome.get("error") or ""
        summary_lines.append(f"- {gid} ({outcome['status']}): {snippet[:180]}")
    await AgentRoomService.post_room_activity(
        group_id=ORCHESTRATION_GROUP_ID,
        sender_role=MONIKA_AGENT_ID,
        content="\n".join(summary_lines),
        message_type="report",
        metadata={"swarm_groups": [s.group_id for s in valid_specs]},
        session_factory=sf,
    )
    return json.dumps({"status": "completed", "results": results}, indent=2, default=str)


@unified_tool_registry.register(
    name="broadcast_agent_directive",
    category="MULTI_AGENT",
    input_model=BroadcastAgentDirectiveInput,
    parallel_safe=False,
    capability=ToolCapability.ADMIN_CONTROL,
)
async def handle_broadcast_agent_directive(
    params: BroadcastAgentDirectiveInput,
    context: Optional[Any] = None,
) -> str:
    """Broadcast a cross-room directive from Monika to target domain Leads."""
    AgentRoomService = _room_service()

    scan = PromptInjectionScanner.scan(params.content)
    if not scan.is_safe:
        return json.dumps(
            {"status": "rejected", "error": f"PromptInjectionScanner blocked broadcast ({scan.threat_score:.2f})."}
        )

    sf = _extract_session_factory(context)
    specs = (
        [
            s
            for gid in dict.fromkeys(params.target_groups)
            if (s := get_group_spec(gid)) is not None and not s.is_orchestration
        ]
        if params.target_groups
        else [s for s in list_agent_groups() if not s.is_orchestration]
    )
    if not specs:
        return json.dumps({"status": "error", "error": "No valid target domain groups specified."})

    await AgentRoomService.post_room_activity(
        group_id=ORCHESTRATION_GROUP_ID,
        sender_role=MONIKA_AGENT_ID,
        content=f"[BROADCAST P{params.priority}] {params.content}",
        message_type="delegation",
        metadata={"target_groups": [s.group_id for s in specs]},
        session_factory=sf,
    )
    dispatched: list[str] = []
    for spec in specs:
        await AgentRoomService.post_room_activity(
            group_id=spec.group_id,
            sender_role=MONIKA_AGENT_ID,
            target_role=spec.lead_role,
            content=f"[MONIKA BROADCAST] {params.content}",
            message_type="delegation",
            session_factory=sf,
        )
        dispatched.append(spec.group_id)
    return json.dumps({"status": "broadcasted", "groups": dispatched})


@unified_tool_registry.register(
    name="evaluate_and_give_feedback",
    category="MULTI_AGENT",
    input_model=EvaluateAndGiveFeedbackInput,
    parallel_safe=False,
    capability=ToolCapability.ADMIN_CONTROL,
)
async def handle_evaluate_and_give_feedback(
    params: EvaluateAndGiveFeedbackInput,
    context: Optional[Any] = None,
) -> str:
    """Evaluate a role deliverable or obstacle and issue persistent Monika coaching feedback."""
    get_executive_feedback_evaluator = _resolve_hook_symbol("get_executive_feedback_evaluator_fn")

    ev = get_executive_feedback_evaluator()
    res = await ev.evaluate_submission(
        group_id=params.group_id,
        target_role=params.target_role,
        status=params.status,
        summary=params.summary,
        directive_id=params.directive_id,
        revision_count=params.revision_count,
    )
    return json.dumps(res or {"status": "ignored"}, indent=2, default=str)


@unified_tool_registry.register(
    name="control_agent_group",
    category="MULTI_AGENT",
    input_model=ControlAgentGroupInput,
    parallel_safe=False,
    capability=ToolCapability.ADMIN_CONTROL,
)
async def handle_control_agent_group(
    params: ControlAgentGroupInput,
    context: Optional[Any] = None,
) -> str:
    """Inspect, interrupt cooperatively, or resume a target domain room."""
    AgentRoomService = _room_service()

    sf = _extract_session_factory(context)
    settings = _extract_settings(context)
    if params.action == "status":
        snap = await AgentRoomService.get_hierarchy_snapshot(settings=settings, session_factory=sf)
        grp = next((g for g in snap.get("groups", []) if g["group_id"] == params.group_id.strip().lower()), None)
        if grp is None:
            return json.dumps({"status": "error", "error": f"Unknown group_id: {params.group_id!r}"})
        return json.dumps(grp, indent=2, default=str)
    if params.action == "interrupt":
        res = await AgentRoomService.interrupt_group(
            group_id=params.group_id,
            reason=params.reason,
            requested_by=MONIKA_AGENT_ID,
            session_factory=sf,
        )
        return json.dumps(res, indent=2, default=str)
    res = await AgentRoomService.clear_group_interrupt(
        group_id=params.group_id,
        cleared_by=MONIKA_AGENT_ID,
        session_factory=sf,
    )
    return json.dumps(res, indent=2, default=str)


__all__ = [
    "BroadcastAgentDirectiveInput",
    "ControlAgentGroupInput",
    "DispatchAgentDirectiveInput",
    "EvaluateAndGiveFeedbackInput",
    "GetExecutiveBriefingInput",
    "GetOrganizationStatusInput",
    "OrchestrateAgentSwarmInput",
    "handle_broadcast_agent_directive",
    "handle_control_agent_group",
    "handle_dispatch_agent_directive",
    "handle_evaluate_and_give_feedback",
    "handle_get_agent_organization_status",
    "handle_get_executive_briefing",
    "handle_orchestrate_agent_swarm",
]
