# ==============================================================================
# File: analysis/tools/domain/plan_mode_tools.py
# Description: Plan Mode Lifecycle Tools (enter_plan_mode, propose_plan, exit_plan_mode)
# ==============================================================================

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from monika.application.analysis.tools.unified_registry import unified_tool_registry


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


@unified_tool_registry.register(
    name="enter_plan_mode",
    category="SYSTEM",
    input_model=EnterPlanModeInput,
)
async def handle_enter_plan_mode(params: EnterPlanModeInput, context: Optional[Any] = None) -> Dict[str, Any]:
    """Activate read-only Plan Mode so mutating tools are blocked until plan approval."""
    guard = _resolve_plan_guard(context)
    if guard is not None and hasattr(guard, "is_plan_mode"):
        guard.is_plan_mode = True
    return {
        "success": True,
        "is_plan_mode": True,
        "reason": params.reason,
    }


@unified_tool_registry.register(
    name="propose_plan",
    category="SYSTEM",
    input_model=ProposePlanInput,
)
async def handle_propose_plan(params: ProposePlanInput, context: Optional[Any] = None) -> Dict[str, Any]:
    """Submit a structured plan for user review before exiting Plan Mode."""
    return {
        "success": True,
        "status": "plan_proposed",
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
    """Exit Plan Mode when approved, restoring full tool execution."""
    if not params.approved:
        return {
            "success": False,
            "is_plan_mode": True,
            "error": "Plan was not approved; remaining in Plan Mode.",
        }
    guard = _resolve_plan_guard(context)
    if guard is not None and hasattr(guard, "is_plan_mode"):
        guard.is_plan_mode = False
    return {
        "success": True,
        "is_plan_mode": False,
    }
