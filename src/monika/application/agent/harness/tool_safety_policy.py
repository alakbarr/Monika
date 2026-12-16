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
from typing import Any, Callable, Dict, List, Mapping, Optional, Set, Tuple

from monika.application.agent.harness.action_reviewer import build_filtered_review_history
from monika.application.agent.harness.path_policy import PathPolicy
from monika.application.agent.harness.tool_scheduler import PlannedToolCall, ToolCallOutcome
from monika.application.agent.harness.user_approval_service import (
    ApprovalOutcome,
    get_user_approval_service,
    is_allowed_approval_outcome,
)
from monika.application.analysis.tools.tool_guardrails import ReadBeforeMutateGuard
from monika.core.security.kill_switch import KillSwitchCoordinator, KillSwitchSnapshot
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
    is_autonomous_cron_safe_tool,
    is_broker_write_tool,
    is_in_plan_mode,
)

logger = logging.getLogger("TradingAgent.Agent.Harness.ToolSafetyPolicy")

_HEADLESS_BYPASSABLE_ACTION_TYPES: frozenset[str] = frozenset({"file_write", "exit_plan_mode"})


def _has_supervised_or_interactive_signal(
    guard_ctx: Mapping[str, Any],
    domain_profile: str,
    require_approval: Optional[bool],
) -> bool:
    if require_approval is True or domain_profile == "chat":
        return True
    if (
        guard_ctx.get("interactive_chat") is True
        or guard_ctx.get("gateway_api") is True
        or guard_ctx.get("require_operator_approval") is True
        or guard_ctx.get("untrusted_content_ingested") is True
    ):
        return True
    raw_mode = guard_ctx.get("autonomy_mode")
    raw_iface = guard_ctx.get("interface")
    return bool(
        (isinstance(raw_mode, str) and bool(raw_mode.strip()))
        or (isinstance(raw_iface, str) and bool(raw_iface.strip()))
    )


def _suppressed_by_headless_trading_default(
    tool_name: str,
    action_type: Optional[str],
    guard_ctx: Mapping[str, Any],
    domain_profile: str,
    require_approval: Optional[bool],
    eff_mode: str,
) -> bool:
    """Preserve headless programmatic defaults when no mode, channel, or interactive flag was specified."""
    if eff_mode != "supervised" or not action_type:
        return False
    if _has_supervised_or_interactive_signal(guard_ctx, domain_profile, require_approval):
        return False
    return action_type in _HEADLESS_BYPASSABLE_ACTION_TYPES or is_broker_write_tool(tool_name)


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
        Delegates 100% of modes to PermissionPolicy SSoT.
        """
        if require_approval is False:
            return None, None
        guard_ctx = guard_context or {}
        eff_mode = resolve_autonomy_mode(guard_context=guard_ctx)
        act_type, act_desc = PermissionPolicy.classify_action_type(
            tool_name=tool_name,
            arguments=arguments,
            mode=eff_mode,
            allow_unprompted_screenshot=bool(guard_ctx.get("allow_unprompted_screenshot", False)),
            untrusted_content_ingested=(guard_ctx.get("untrusted_content_ingested") is True),
            scoped_deliverable_allowed=scoped_deliverable_allowed,
            require_plan_approval=bool(guard_ctx.get("require_plan_approval", False))
            or (require_approval is True and tool_name == "exit_plan_mode"),
        )
        if _suppressed_by_headless_trading_default(
            tool_name, act_type, guard_ctx, domain_profile, require_approval, eff_mode
        ):
            return None, None
        return act_type, (act_desc or None)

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
        justification = str(
            (arguments or {}).get("reason") or (arguments or {}).get("justification") or action_desc or ""
        ).strip()
        details = {
            "tool_name": tool_name,
            "args": arguments or {},
            "session_id": session_id,
            "filtered_review_history": filtered_review,
            "justification": justification,
        }

        approval_svc = get_user_approval_service()
        grant_check = getattr(approval_svc, "has_session_or_pattern_grant", None)
        cached_grant = (
            grant_check(session_id, action_type, tool_name=tool_name, arguments=arguments)
            if callable(grant_check)
            else None
        )
        if cached_grant is not None:
            audit_fn = getattr(approval_svc, "_record_audit", None)
            if callable(audit_fn):
                res_audit = audit_fn(
                    action_type,
                    action_desc or f"Operation: {tool_name}",
                    cached_grant,
                    details,
                    reason="Cached session/pattern approval grant",
                    justification=justification or None,
                )
                if inspect.isawaitable(res_audit):
                    await res_audit
            return None

        approved = False
        granted_outcome: Any = ApprovalOutcome.UNAVAILABLE
        if approval_callback is not None:
            try:
                cb_res = approval_callback(action_type, action_desc, details)
                if inspect.isawaitable(cb_res):
                    cb_res = await cb_res
                granted_outcome = cb_res
                approved = is_allowed_approval_outcome(cb_res)
            except Exception as cb_err:
                logger.warning(f"[ToolSafetyPolicy] Approval callback error for '{tool_name}' (fail-closed): {cb_err}")
                approved = False
        else:
            outcome = await approval_svc.request_approval(
                action_type=action_type,
                description=action_desc or f"Operation: {tool_name}",
                details=details,
                justification=justification or None,
            )
            granted_outcome = outcome
            approved = is_allowed_approval_outcome(outcome)

        if approved:
            norm_out = (
                str(granted_outcome.value if isinstance(granted_outcome, ApprovalOutcome) else granted_outcome)
                .strip()
                .lower()
            )
            if norm_out == ApprovalOutcome.ALLOWED_SESSION.value:
                grant_sess = getattr(approval_svc, "grant_session_approval", None)
                if callable(grant_sess):
                    grant_sess(session_id, action_type, tool_name=tool_name, arguments=arguments)
            elif norm_out == ApprovalOutcome.ALLOWED_PATTERN.value:
                pat = str((arguments or {}).get("approval_pattern") or f"{tool_name.strip().lower()}*")
                grant_pat = getattr(approval_svc, "grant_pattern_approval", None)
                if callable(grant_pat):
                    grant_pat(
                        session_id,
                        pat,
                        action_type=action_type,
                        tool_name=tool_name,
                        arguments=arguments,
                    )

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
        if perm.decision == "allow" or _suppressed_by_headless_trading_default(
            tool_name,
            perm.action_type,
            effective_guard_ctx,
            domain_profile,
            effective_require_approval,
            eff_mode,
        ):
            return None
        perm_override_type: Optional[str] = perm.action_type
        perm_override_desc: Optional[str] = perm.detail

        if hitl_interceptor_active and effective_approval_cb is None and effective_require_approval is not False:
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

    @staticmethod
    def _format_kill_switch_halt(snap: KillSwitchSnapshot) -> str:
        src = "+".join(
            part for part, active in (("estop", snap.estop_active), ("kill_flag", snap.disk_flag_active)) if active
        )
        return f"Execution halted by local kill-switch ({src}): {snap.error or 'local sentinel active'}"

    @classmethod
    def inspect_batch_kill_switch_and_duplicates(
        cls,
        raw_planned: List[PlannedToolCall],
        *,
        is_read_only_fn: Callable[[PlannedToolCall], bool],
        compute_sig_fn: Callable[[str, Any], str],
    ) -> Tuple[Optional[str], Dict[str, str]]:
        """Check pre-batch kill-switch for mutating batches and index duplicate same-round mutations."""
        if any(not is_read_only_fn(c) for c in raw_planned):
            ks_pre = KillSwitchCoordinator.is_local_kill_active()
            if ks_pre.is_active:
                return cls._format_kill_switch_halt(ks_pre), {}

        seen_sigs: Set[str] = set()
        duplicate_ids: Dict[str, str] = {}
        for planned_call in raw_planned:
            if not is_read_only_fn(planned_call):
                sig = compute_sig_fn(planned_call.name, planned_call.arguments)
                if sig in seen_sigs:
                    duplicate_ids[planned_call.call_id] = sig
                else:
                    seen_sigs.add(sig)
        return None, duplicate_ids

    @classmethod
    def check_mutation_step_safety(
        cls,
        call: PlannedToolCall,
        *,
        duplicate_mutation_ids: Mapping[str, str],
        is_read_only_fn: Callable[[PlannedToolCall], bool],
    ) -> Tuple[Optional[ToolCallOutcome], Optional[str]]:
        """Block duplicate same-round mutations or mid-batch kill-switch before running a mutating call."""
        if call.call_id in duplicate_mutation_ids:
            payload = {
                "status": "duplicate_blocked",
                "error": (f"Duplicate mutating tool call '{call.name}' blocked in the same batch (idempotency guard)."),
                "signature": duplicate_mutation_ids[call.call_id],
            }
            return (
                ToolCallOutcome(
                    call_id=call.call_id,
                    name=call.name,
                    content=json.dumps(payload),
                    is_error=True,
                    error_code="DUPLICATE_MUTATION_CALL",
                ),
                None,
            )
        if not is_read_only_fn(call):
            ks_step = KillSwitchCoordinator.is_local_kill_active()
            if ks_step.is_active:
                halt_msg = cls._format_kill_switch_halt(ks_step)
                return (
                    ToolCallOutcome(
                        call_id=call.call_id,
                        name=call.name,
                        content=json.dumps({"status": "blocked", "error": halt_msg}),
                        is_error=True,
                        error_code="KILL_SWITCH_ACTIVE",
                    ),
                    halt_msg,
                )
        return None, None

    @staticmethod
    def outcomes_have_pending_approval(outcomes: List[ToolCallOutcome]) -> bool:
        """Return True when any successful tool outcome yielded for interactive operator HITL confirmation."""
        for outcome in outcomes:
            if (
                outcome.is_error
                or not isinstance(outcome.content, str)
                or "pending_operator_approval" not in outcome.content
            ):
                continue
            try:
                parsed = json.loads(outcome.content)
            except ValueError, TypeError:
                return True
            if isinstance(parsed, dict) and parsed.get("status") == "pending_operator_approval":
                return True
        return False

    @staticmethod
    def detect_intra_batch_dependencies(planned_calls: List[PlannedToolCall]) -> List[PlannedToolCall]:
        """Demote read/write calls sharing a normalized mutated resource to sequential barriers."""
        from monika.application.agent.harness.turn_tool_guards import extract_batch_resource_keys

        written_resources: Set[str] = set()
        resolved: List[PlannedToolCall] = []
        for call in planned_calls:
            res_keys = extract_batch_resource_keys(call.name, call.arguments)
            is_safe = call.is_concurrency_safe
            if res_keys:
                if any(k in written_resources for k in res_keys):
                    is_safe = False
                if not call.is_concurrency_safe:
                    written_resources.update(res_keys)
            resolved.append(
                PlannedToolCall(
                    call_id=call.call_id,
                    name=call.name,
                    arguments=call.arguments,
                    is_concurrency_safe=is_safe,
                )
            )
        return resolved


def is_scoped_deliverable_write_allowed(
    tool_name: str,
    arguments: Dict[str, Any],
    guard_context: Mapping[str, Any],
) -> bool:
    return PathPolicy.is_scoped_deliverable_write_allowed(tool_name, arguments, guard_context)


__all__ = ["FILE_WRITE_TOOLS", "ToolSafetyPolicy", "is_scoped_deliverable_write_allowed"]
