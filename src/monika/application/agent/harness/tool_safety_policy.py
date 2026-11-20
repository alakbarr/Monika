# ==============================================================================
# Package: monika.application.agent.harness
# File: tool_safety_policy.py
# ==============================================================================

"""
Tool Safety Policy & Approval Gate Controller.
Enforces institutional permissions, Operator Confirmation Cards, and SafetyFortress
approval gates for side-effecting operations (broker mutations, file writes, terminal executions).
"""

from __future__ import annotations

import inspect
import json
import logging
from typing import Any, Callable, Dict, List, Optional, Tuple

from monika.application.agent.harness.action_reviewer import build_filtered_review_history
from monika.application.agent.harness.tool_scheduler import ToolCallOutcome
from monika.application.agent.harness.user_approval_service import (
    ApprovalOutcome,
    get_user_approval_service,
)
from monika.core.security.tool_classification import (
    FILE_WRITE_TOOLS,
    MUTATING_ACTIONS_MAP,
    is_mutating_mcp_tool,
    is_safe_read_only_terminal,
)

logger = logging.getLogger("TradingAgent.Agent.Harness.ToolSafetyPolicy")


class ToolSafetyPolicy:
    """Evaluates whether a tool call requires human-in-the-loop approval and enforces verdicts."""

    @staticmethod
    def classify_action_type(
        tool_name: str,
        arguments: Dict[str, Any],
        domain_profile: str = "trading",
        require_approval: Optional[bool] = None,
        guard_context: Optional[Dict[str, Any]] = None,
        scoped_deliverable_allowed: bool = False,
    ) -> Tuple[Optional[str], Optional[str]]:
        """
        Determine (action_type, action_description) if tool requires approval; else (None, None).
        """
        guard_ctx = guard_context or {}
        action_type: Optional[str] = None
        action_desc: Optional[str] = None

        if tool_name == "terminal":
            cmd = str((arguments or {}).get("command", "")).strip()
            if not is_safe_read_only_terminal(cmd):
                action_type = "execute_terminal_command"
                action_desc = f"Execute mutating terminal command: {cmd}"
        elif tool_name == "computer_use":
            gui_action = str((arguments or {}).get("action", "")).lower().strip()
            if gui_action != "screenshot":
                action_type = "desktop_gui_action"
                action_desc = f"Desktop GUI action '{gui_action}'"
        elif is_mutating_mcp_tool(tool_name):
            action_type = "mcp_write"
            action_desc = f"MCP write tool '{tool_name}'"
        elif (
            require_approval is True
            or (
                require_approval is None
                and domain_profile == "chat"
                and not (tool_name in FILE_WRITE_TOOLS and scoped_deliverable_allowed)
            )
            or (
                tool_name == "exit_plan_mode"
                and (
                    guard_ctx.get("interactive_chat") is True
                    or guard_ctx.get("gateway_api") is True
                    or guard_ctx.get("require_operator_approval") is True
                )
            )
        ):
            if tool_name in FILE_WRITE_TOOLS:
                action_type = "file_write"
                action_desc = f"File write tool '{tool_name}'"
            elif tool_name == "exit_plan_mode":
                action_type = "exit_plan_mode"
                action_desc = "Exit Plan Mode and enable workspace mutations"
            elif tool_name in MUTATING_ACTIONS_MAP:
                action_type = MUTATING_ACTIONS_MAP[tool_name]
                action_desc = f"Mutating tool '{tool_name}' ({action_type})"

        return action_type, action_desc

    @classmethod
    async def evaluate_gate(
        cls,
        call_id: str,
        tool_name: str,
        arguments: Dict[str, Any],
        session_id: str,
        domain_profile: str = "trading",
        require_approval: Optional[bool] = None,
        approval_callback: Optional[Callable[..., Any]] = None,
        guard_context: Optional[Dict[str, Any]] = None,
        scoped_deliverable_allowed: bool = False,
        surface_messages: Optional[List[Dict[str, Any]]] = None,
    ) -> Optional[ToolCallOutcome]:
        """
        Evaluates the SafetyFortress approval gate for a tool call.
        Returns None if approved/unrestricted, or a blocking ToolCallOutcome if denied.
        """
        if require_approval is False:
            return None

        action_type, action_desc = cls.classify_action_type(
            tool_name=tool_name,
            arguments=arguments,
            domain_profile=domain_profile,
            require_approval=require_approval,
            guard_context=guard_context,
            scoped_deliverable_allowed=scoped_deliverable_allowed,
        )

        if action_type is None:
            return None

        filtered_review = build_filtered_review_history(
            messages=surface_messages or [],
            pending_tool_name=tool_name,
            pending_args=arguments or {},
        )
        details = {
            "tool_name": tool_name,
            "args": arguments or {},
            "session_id": session_id,
            "filtered_review_history": filtered_review,
        }

        approved = False
        if approval_callback is not None:
            try:
                cb_res = approval_callback(action_type, action_desc, details)
                if inspect.isawaitable(cb_res):
                    cb_res = await cb_res
                if isinstance(cb_res, bool):
                    approved = cb_res
                elif cb_res == ApprovalOutcome.ALLOWED_ONCE:
                    approved = True
                elif isinstance(cb_res, str):
                    approved = cb_res.strip().lower() in ("allow", "allowed", "allowed-once", "approved", "yes", "true")
            except Exception as cb_err:
                logger.warning(f"[ToolSafetyPolicy] Approval callback error for '{tool_name}' (fail-closed): {cb_err}")
                approved = False
        else:
            outcome = await get_user_approval_service().request_approval(
                action_type=action_type,
                description=action_desc or f"Operation: {tool_name}",
                details=details,
            )
            approved = outcome == ApprovalOutcome.ALLOWED_ONCE

        if not approved:
            return ToolCallOutcome(
                call_id=call_id,
                name=tool_name,
                content=json.dumps(
                    {
                        "status": "blocked_by_safety_fortress",
                        "action_type": action_type,
                        "error": f"Tool '{tool_name}' requires operator authorization and was denied/unavailable.",
                    }
                ),
                is_error=True,
                error_code="APPROVAL_REQUIRED",
            )

        return None


__all__ = ["FILE_WRITE_TOOLS", "ToolSafetyPolicy"]
