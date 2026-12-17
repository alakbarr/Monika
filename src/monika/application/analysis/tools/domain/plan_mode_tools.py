# ==============================================================================
# File: analysis/tools/domain/plan_mode_tools.py
# Description: Plan Mode Lifecycle Tools (enter_plan_mode, propose_plan, exit_plan_mode)
# ==============================================================================

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional
import uuid

from pydantic import BaseModel, Field

from monika.application.analysis.tools.unified_registry import unified_tool_registry

logger = logging.getLogger("Monika.Application.Tools.PlanMode")


class EnterPlanModeInput(BaseModel):
    """Input schema for entering read-only plan mode."""

    reason: str = Field(default="", description="Why plan mode is being entered.")


class ProposePlanInput(BaseModel):
    """Input schema for proposing a structured execution plan."""

    title: str = Field(..., description="Short descriptive title of the plan.")
    steps: List[str] = Field(..., min_length=1, description="Ordered, actionable steps.")
    risks: List[str] = Field(default_factory=list, description="Identified risks and mitigations.")


class ExitPlanModeInput(BaseModel):
    """Input schema for exiting plan mode after plan approval."""

    approved: bool = Field(default=True, description="Whether the proposed plan was approved.")


def _resolve_plan_guard(context: Optional[Any]) -> Optional[Any]:
    if isinstance(context, dict):
        return context.get("plan_mode_guard")
    return getattr(context, "plan_mode_guard", None)


def _set_plan_mode_state(context: Optional[Any], active: bool) -> None:
    guard = _resolve_plan_guard(context)
    if guard is None and context is not None and hasattr(context, "is_plan_mode"):
        guard = context
    if guard is not None:
        guard.is_plan_mode = active
    if isinstance(context, dict):
        context["is_plan_mode"] = active
        context["plan_mode"] = active


@unified_tool_registry.register(
    name="enter_plan_mode",
    category="SYSTEM",
    input_model=EnterPlanModeInput,
)
async def handle_enter_plan_mode(params: EnterPlanModeInput, context: Optional[Any] = None) -> Dict[str, Any]:
    """Activate read-only Plan Mode so mutating tools are blocked until plan approval."""
    _set_plan_mode_state(context, True)
    return {
        "success": True,
        "is_plan_mode": True,
        "reason": params.reason,
    }


@unified_tool_registry.register(
    name="propose_plan",
    category="SYSTEM",
    input_model=ProposePlanInput,
    input_examples=[
        {
            "title": "Harden position sizing step rounding",
            "steps": ["Inspect position_sizing.py", "Add Decimal step floor", "Run pytest unit tests"],
            "risks": ["Volume rounded below broker minimum"],
        },
        {
            "title": "Add browser console error capture",
            "steps": ["Subscribe to pageerror events", "Expose failed_requests in snapshot"],
            "risks": ["Unbounded log growth across long sessions"],
        },
    ],
)
async def handle_propose_plan(params: ProposePlanInput, context: Optional[Any] = None) -> Dict[str, Any]:
    """Submit and persist a structured Markdown execution plan for review before exiting Plan Mode."""
    plan_id = f"plan_{uuid.uuid4().hex[:10]}"
    ws_raw = ""
    if isinstance(context, dict):
        ws_raw = str(context.get("workspace_cwd") or context.get("workspace_root") or "").strip()
    elif context is not None:
        ws_raw = str(getattr(context, "workspace_cwd", "") or getattr(context, "workspace_root", "") or "").strip()

    def _persist_plan_sync() -> Optional[Path]:
        if ws_raw and Path(ws_raw).is_dir():
            plan_dir = Path(ws_raw) / ".monika" / "plans"
        else:
            from monika.core.paths import get_data_dir

            plan_dir = get_data_dir() / "plans"
        try:
            plan_dir.mkdir(parents=True, exist_ok=True)
            out_path = plan_dir / f"{plan_id}.md"
            lines = [f"# {params.title}", "", "## Steps", *[f"{i}. {s}" for i, s in enumerate(params.steps, start=1)]]
            if params.risks:
                lines.extend(["", "## Risks & Mitigations", *[f"- {r}" for r in params.risks]])
            out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            return out_path
        except OSError as exc:
            logger.debug("Non-fatal plan persistence failed for %s: %s", plan_id, exc)
            return None

    plan_path = await asyncio.to_thread(_persist_plan_sync)

    return {
        "success": True,
        "status": "plan_proposed",
        "plan_id": plan_id,
        "plan_path": str(plan_path) if plan_path is not None else None,
        "title": params.title,
        "steps": list(params.steps),
        "risks": list(params.risks),
    }


@unified_tool_registry.register(
    name="exit_plan_mode",
    category="SYSTEM",
    input_model=ExitPlanModeInput,
)
async def handle_exit_plan_mode(params: ExitPlanModeInput, context: Optional[Any] = None) -> Dict[str, Any]:
    """Exit Plan Mode when approved by operator HITL, restoring full tool execution."""
    if not params.approved:
        return {
            "success": False,
            "is_plan_mode": True,
            "error": "Plan was not approved; remaining in Plan Mode.",
        }
    ctx = context if isinstance(context, dict) else {}
    requires_operator_approval = bool(
        ctx.get("interactive_chat") or ctx.get("gateway_api") or ctx.get("require_operator_approval")
    )
    if requires_operator_approval and not bool(ctx.get("operator_approved")):
        return {
            "success": False,
            "is_plan_mode": True,
            "status": "pending_operator_approval",
            "error": "exit_plan_mode requires explicit operator confirmation before unlocking mutating tools.",
        }
    _set_plan_mode_state(context, False)
    return {
        "success": True,
        "is_plan_mode": False,
    }
