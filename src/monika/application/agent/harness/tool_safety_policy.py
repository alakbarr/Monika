# ==============================================================================
# Package: monika.application.agent.harness
# File: tool_safety_policy.py
# ==============================================================================

"""
Tool Safety Policy & Approval Gate Controller.
Enforces institutional permissions, RoleCapabilityProfile gates, path safety,
Operator Confirmation Cards, and SafetyFortress approval gates for side-effecting
operations (broker mutations, file writes, terminal executions).
"""

from __future__ import annotations

import inspect
import json
import logging
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from monika.application.agent.harness.action_reviewer import build_filtered_review_history
from monika.application.agent.harness.path_policy import PathPolicy
from monika.application.agent.harness.tool_scheduler import ToolCallOutcome
from monika.application.agent.harness.user_approval_service import (
    ApprovalOutcome,
    get_user_approval_service,
)
from monika.application.analysis.tools.tool_guardrails import ReadBeforeMutateGuard
from monika.core.security.permission_policy import PermissionPolicy, resolve_autonomy_mode
from monika.core.security.terminal_guard import (
    SecurityViolationError,
    assert_safe_read_path,
    assert_safe_write_path,
    is_hardline_blocked_command,
)
from monika.core.security.tool_classification import (
    FILE_WRITE_TOOLS,
    MUTATING_ACTIONS_MAP,
    classify_extended_hitl_tool,
    is_autonomous_cron_safe_tool,
    is_broker_write_tool,
    is_in_plan_mode,
    is_mutating_mcp_tool,
    is_safe_read_only_terminal,
)

logger = logging.getLogger("TradingAgent.Agent.Harness.ToolSafetyPolicy")


def _blocked_outcome(
    call_id: str,
    tool_name: str,
    payload: Dict[str, Any],
    error_code: str,
) -> ToolCallOutcome:
    return ToolCallOutcome(
        call_id=call_id,
        name=tool_name,
        content=json.dumps(payload),
        is_error=True,
        error_code=error_code,
    )


class ToolSafetyPolicy:
    """Evaluates whether a tool call requires authorization or violates safety fortress rules."""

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
        eff_mode = resolve_autonomy_mode(guard_context=guard_ctx)
        if eff_mode == "autonomous_workspace":
            act_type, act_desc = PermissionPolicy.classify_action_type(
                tool_name=tool_name,
                arguments=arguments,
                mode="autonomous_workspace",
                allow_unprompted_screenshot=bool(guard_ctx.get("allow_unprompted_screenshot", False)),
                untrusted_content_ingested=(guard_ctx.get("untrusted_content_ingested") is True),
                scoped_deliverable_allowed=scoped_deliverable_allowed,
                require_plan_approval=bool(guard_ctx.get("require_plan_approval", False))
                or (require_approval is True and tool_name == "exit_plan_mode"),
            )
            return act_type, (act_desc or None)

        action_type: Optional[str] = None
        action_desc: Optional[str] = None

        if tool_name == "terminal":
            cmd = str((arguments or {}).get("command", "")).strip()
            if not is_safe_read_only_terminal(cmd):
                action_type = "execute_terminal_command"
                action_desc = f"Execute mutating terminal command: {cmd}"
        elif tool_name == "computer_use":
            gui_action = str((arguments or {}).get("action", "")).lower().strip()
            allow_unprompted = bool(guard_ctx.get("allow_unprompted_screenshot", False))
            if gui_action != "screenshot" or (
                (domain_profile == "chat" or guard_ctx.get("interactive_chat") is True) and not allow_unprompted
            ):
                action_type = "desktop_gui_action"
                action_desc = f"Desktop GUI action '{gui_action}'"
        elif is_mutating_mcp_tool(tool_name):
            action_type = "mcp_write"
            action_desc = f"MCP write tool '{tool_name}'"
        else:
            tainted = guard_ctx.get("untrusted_content_ingested") is True
            taint_escalated_sinks = FILE_WRITE_TOOLS | frozenset(
                {"execute_code", "execute_analysis_code", "propose_action"}
            )
            ext_type, ext_desc = classify_extended_hitl_tool(tool_name, arguments)
            if ext_type is not None:
                action_type = ext_type
                action_desc = ext_desc
            elif (
                require_approval is True
                or (
                    require_approval is None
                    and domain_profile == "chat"
                    and not (tool_name in FILE_WRITE_TOOLS and scoped_deliverable_allowed)
                )
                or (
                    require_approval is None
                    and tainted
                    and (tool_name in taint_escalated_sinks or tool_name in MUTATING_ACTIONS_MAP)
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
                elif tainted and tool_name in ("execute_code", "execute_analysis_code"):
                    action_type = "execute_code"
                    action_desc = f"Code execution '{tool_name}' escalated after untrusted content ingestion"
                elif tainted and tool_name == "propose_action":
                    action_type = "propose_action"
                    action_desc = "Trade proposal escalated after untrusted content ingestion"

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
        override_action_type: Optional[str] = None,
        override_action_desc: Optional[str] = None,
    ) -> Optional[ToolCallOutcome]:
        """
        Evaluates the SafetyFortress approval gate for a tool call.
        Returns None if approved/unrestricted, or a blocking ToolCallOutcome if denied.
        """
        if require_approval is False:
            return None

        if override_action_type:
            action_type, action_desc = override_action_type, override_action_desc
        else:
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
            return _blocked_outcome(
                call_id,
                tool_name,
                {
                    "status": "blocked_by_safety_fortress",
                    "action_type": action_type,
                    "error": f"Tool '{tool_name}' requires operator authorization and was denied/unavailable.",
                },
                "APPROVAL_REQUIRED",
            )

        return None

    @classmethod
    async def evaluate_fortress(
        cls,
        *,
        call_id: str,
        tool_name: str,
        arguments: Dict[str, Any],
        effective_approval_cb: Optional[Callable[[str, str, Dict[str, Any]], Any]],
        effective_require_approval: Optional[bool],
        session_id: str,
        guard_context: Optional[Dict[str, Any]],
        task_role: Optional[str],
        domain_profile: str,
        resolve_tool_category_fn: Callable[[str], Optional[str]],
        surface_messages: Optional[List[Dict[str, Any]]] = None,
    ) -> Optional[ToolCallOutcome]:
        """Enforce RoleCapabilityProfile, broker-write policy, hardline terminal blocklist, path safety, and HITL."""
        from monika.application.analysis.tools.unified_registry import unified_tool_registry

        raw_tool_name = tool_name
        resolved_tool_name = unified_tool_registry.resolve_name(tool_name)
        if resolved_tool_name:
            tool_name = resolved_tool_name

        def _blk(payload: Dict[str, Any], error_code: str) -> ToolCallOutcome:
            return _blocked_outcome(call_id, raw_tool_name, payload, error_code)

        effective_guard_ctx: Dict[str, Any] = dict(guard_context or {})
        t_lower = (tool_name or "").strip().lower()
        if t_lower == "invoke_deferred_tool":
            args_map = arguments if isinstance(arguments, dict) else {}
            target_name = str(args_map.get("tool_name") or "").strip()
            raw_target_args = args_map.get("arguments")
            if not target_name:
                return _blk(
                    {
                        "status": "blocked_by_safety_fortress",
                        "error": "invoke_deferred_tool requires a non-empty 'tool_name'.",
                    },
                    "ROLE_CAPABILITY_DENIED",
                )
            if raw_target_args is not None and not isinstance(raw_target_args, dict):
                return _blk(
                    {
                        "status": "blocked_by_safety_fortress",
                        "error": "invoke_deferred_tool 'arguments' must be an object.",
                    },
                    "ROLE_CAPABILITY_DENIED",
                )
            target_canon = unified_tool_registry.resolve_name(target_name) or target_name
            if target_canon.strip().lower() == "invoke_deferred_tool":
                return _blk(
                    {
                        "status": "blocked_by_safety_fortress",
                        "error": "invoke_deferred_tool cannot invoke itself.",
                    },
                    "ROLE_CAPABILITY_DENIED",
                )
            if effective_guard_ctx.get("is_admin") is False:
                from monika.application.analysis.tools.domain.tool_search_tools import is_tool_blocked_for_non_admin

                if is_tool_blocked_for_non_admin(target_canon) or is_tool_blocked_for_non_admin(target_name):
                    return _blk(
                        {
                            "status": "blocked_by_rbac",
                            "error": f"Access denied: deferred tool '{target_canon}' requires administrator privileges.",
                        },
                        "ROLE_CAPABILITY_DENIED",
                    )
            res = await cls.evaluate_fortress(
                call_id=call_id,
                tool_name=target_canon,
                arguments=dict(raw_target_args) if isinstance(raw_target_args, dict) else {},
                effective_approval_cb=effective_approval_cb,
                effective_require_approval=effective_require_approval,
                session_id=session_id,
                guard_context=effective_guard_ctx,
                task_role=task_role,
                domain_profile=domain_profile,
                resolve_tool_category_fn=resolve_tool_category_fn,
                surface_messages=surface_messages,
            )
            if res is not None:
                return _blk(json.loads(res.content), res.error_code or "ROLE_CAPABILITY_DENIED")
            return None

        scoped_deliverable_allowed = False
        is_cron_ctx = (
            bool(effective_guard_ctx.get("autonomous_cron"))
            or bool(effective_guard_ctx.get("is_cron"))
            or "cron" in str(effective_guard_ctx.get("trigger_source") or "").strip().lower()
        )
        if is_cron_ctx and not is_autonomous_cron_safe_tool(tool_name):
            return _blk(
                {
                    "status": "blocked_by_safety_fortress",
                    "error": f"Tool '{tool_name}' is forbidden in unattended autonomous cron execution.",
                },
                "ROLE_CAPABILITY_DENIED",
            )

        if tool_name == "terminal":
            cmd = str((arguments or {}).get("command", "")).strip()
            blocked, reason = is_hardline_blocked_command(cmd)
            if blocked:
                return _blk({"status": "blocked_by_safety_fortress", "error": reason}, "SECURITY_BLOCKLIST")
        elif tool_name == "terminal_interactive_send":
            raw_stdin = str((arguments or {}).get("input_text", ""))
            blocked, reason = is_hardline_blocked_command(raw_stdin)
            if blocked:
                return _blk({"status": "blocked_by_safety_fortress", "error": reason}, "SECURITY_BLOCKLIST")

        if tool_name in FILE_WRITE_TOOLS or tool_name in ReadBeforeMutateGuard.MUTATION_TOOLS:
            try:
                write_targets = PathPolicy.extract_target_paths(tool_name, arguments)
            except SecurityViolationError as sec_err:
                return _blk({"status": "blocked_by_safety_fortress", "error": str(sec_err)}, "SECURITY_PATH_VIOLATION")
            for tp in write_targets:
                try:
                    assert_safe_write_path(tp)
                except SecurityViolationError as sec_err:
                    return _blk(
                        {"status": "blocked_by_safety_fortress", "error": str(sec_err)},
                        "SECURITY_PATH_VIOLATION",
                    )

        if tool_name in ReadBeforeMutateGuard.READ_TOOLS:
            try:
                read_targets = PathPolicy.extract_target_paths(tool_name, arguments)
            except SecurityViolationError as sec_err:
                return _blk({"status": "blocked_by_safety_fortress", "error": str(sec_err)}, "SECURITY_PATH_VIOLATION")
            for tp in read_targets:
                try:
                    assert_safe_read_path(tp)
                except SecurityViolationError as sec_err:
                    return _blk(
                        {"status": "blocked_by_safety_fortress", "error": str(sec_err)},
                        "SECURITY_PATH_VIOLATION",
                    )

        in_plan_mode = is_in_plan_mode(effective_guard_ctx) is True
        hitl_interceptor_active = bool(
            effective_guard_ctx.get("hitl_interceptor_active") is True
            and effective_guard_ctx.get("interactive_chat") is True
            and not is_cron_ctx
            and not effective_guard_ctx.get("is_subagent")
            and not in_plan_mode
        )
        is_interactive_proposal = (
            tool_name == "propose_action" and effective_guard_ctx.get("interactive_chat") is True and not in_plan_mode
        )

        if task_role:
            from monika.core.config.role_profiles import (
                ROLE_CAPABILITY_PROFILES,
                get_role_capability_profile,
                resolve_canonical_task_role,
            )
            from monika.core.security.tool_classification import is_tool_category_allowed

            canonical_role = resolve_canonical_task_role(task_role, warn=False)
            if canonical_role in ROLE_CAPABILITY_PROFILES:
                cap_profile = get_role_capability_profile(canonical_role)
                if not cap_profile.allowed_tool_categories:
                    return _blk(
                        {
                            "status": "blocked_by_role_capability",
                            "role": canonical_role,
                            "error": f"Role '{canonical_role}' does not permit tool execution (allowed_tool_categories is empty).",
                        },
                        "ROLE_CAPABILITY_DENIED",
                    )
                resolved_cat = resolve_tool_category_fn(tool_name) or "GENERAL"
                if not is_interactive_proposal and not is_tool_category_allowed(
                    resolved_cat, cap_profile.allowed_tool_categories, tool_name=tool_name
                ):
                    return _blk(
                        {
                            "status": "blocked_by_role_capability",
                            "role": canonical_role,
                            "tool": tool_name,
                            "category": resolved_cat,
                            "error": f"Role '{canonical_role}' is not permitted to invoke tool '{tool_name}' in category '{resolved_cat}'.",
                        },
                        "ROLE_CAPABILITY_DENIED",
                    )
                if t_lower == "computer_use" and not cap_profile.allow_cua and not hitl_interceptor_active:
                    return _blk(
                        {
                            "status": "blocked_by_role_capability",
                            "role": canonical_role,
                            "error": f"Role '{canonical_role}' does not have CUA capability (allow_cua=False).",
                        },
                        "ROLE_CAPABILITY_DENIED",
                    )
                if tool_name in FILE_WRITE_TOOLS and not cap_profile.allow_filesystem_write:
                    scoped_deliverable_allowed = (
                        cap_profile.allow_deliverable_write
                        and PathPolicy.is_scoped_deliverable_write_allowed(
                            tool_name,
                            arguments or {},
                            effective_guard_ctx,
                        )
                    )
                    if not scoped_deliverable_allowed and not hitl_interceptor_active:
                        return _blk(
                            {
                                "status": "blocked_by_role_capability",
                                "role": canonical_role,
                                "error": f"Role '{canonical_role}' does not have filesystem write capability (allow_filesystem_write=False).",
                            },
                            "ROLE_CAPABILITY_DENIED",
                        )
                if (
                    t_lower in MUTATING_ACTIONS_MAP
                    and not cap_profile.allow_broker_write
                    and not hitl_interceptor_active
                ):
                    return _blk(
                        {
                            "status": "blocked_by_role_capability",
                            "role": canonical_role,
                            "error": f"LLM role '{canonical_role}' cannot execute direct broker or config/service mutations (allow_broker_write=False).",
                        },
                        "ROLE_CAPABILITY_DENIED",
                    )

        if (
            effective_guard_ctx.get("allow_broker_write") is False
            and is_broker_write_tool(tool_name)
            and not is_interactive_proposal
            and not (hitl_interceptor_active and t_lower in MUTATING_ACTIONS_MAP)
        ):
            return _blk(
                {
                    "status": "blocked_by_role_capability",
                    "role": task_role or "subagent",
                    "error": "Direct broker mutation blocked by fail-closed subagent policy (allow_broker_write=False).",
                },
                "ROLE_CAPABILITY_DENIED",
            )

        eff_mode = resolve_autonomy_mode(guard_context=effective_guard_ctx)
        perm_override_type: Optional[str] = None
        perm_override_desc: Optional[str] = None
        if eff_mode in ("autonomous_workspace", "strict_readonly"):
            from monika.application.analysis.tools.session_scope import get_active_workspace_cwd

            ws_cwd = get_active_workspace_cwd(effective_guard_ctx)
            perm_ctx = dict(effective_guard_ctx)
            if ws_cwd:
                perm_ctx["workspace_cwd"] = ws_cwd
            perm = PermissionPolicy.evaluate(
                tool_name,
                arguments or {},
                mode=eff_mode,
                guard_context=perm_ctx,
                allow_unprompted_screenshot=bool(effective_guard_ctx.get("allow_unprompted_screenshot", False)),
                untrusted_content_ingested=(effective_guard_ctx.get("untrusted_content_ingested") is True),
                scoped_deliverable_allowed=scoped_deliverable_allowed,
            )
            if perm.decision == "deny":
                return _blk(
                    {"status": "blocked_by_permission_policy", "reason": perm.reason, "error": perm.detail},
                    perm.reason,
                )
            if perm.decision == "allow":
                return None
            perm_override_type = perm.action_type
            perm_override_desc = perm.detail

        if hitl_interceptor_active and effective_approval_cb is None and effective_require_approval is not False:
            deferred_action_type = perm_override_type
            if deferred_action_type is None:
                deferred_action_type, _ = cls.classify_action_type(
                    tool_name=tool_name,
                    arguments=arguments or {},
                    domain_profile=domain_profile,
                    require_approval=effective_require_approval,
                    guard_context=effective_guard_ctx,
                    scoped_deliverable_allowed=scoped_deliverable_allowed,
                )
            if deferred_action_type is not None:
                return None

        gate_out = await cls.evaluate_gate(
            call_id=call_id,
            tool_name=tool_name,
            arguments=arguments or {},
            session_id=session_id,
            domain_profile=domain_profile,
            require_approval=effective_require_approval,
            approval_callback=effective_approval_cb,
            guard_context=effective_guard_ctx,
            scoped_deliverable_allowed=scoped_deliverable_allowed,
            surface_messages=surface_messages or [],
            override_action_type=perm_override_type,
            override_action_desc=perm_override_desc,
        )
        if gate_out is not None and gate_out.name != raw_tool_name:
            return _blk(json.loads(gate_out.content), gate_out.error_code or "APPROVAL_REQUIRED")
        return gate_out


def is_scoped_deliverable_write_allowed(
    tool_name: str,
    arguments: Dict[str, Any],
    guard_context: Mapping[str, Any],
) -> bool:
    return PathPolicy.is_scoped_deliverable_write_allowed(tool_name, arguments, guard_context)


__all__ = ["FILE_WRITE_TOOLS", "ToolSafetyPolicy", "is_scoped_deliverable_write_allowed"]
