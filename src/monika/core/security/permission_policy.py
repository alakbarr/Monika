# ==============================================================================
# File: core/security/permission_policy.py
# ==============================================================================

"""
Unified Permission Policy & Autonomy Mode Resolution (Phase 1 SSoT).

Consolidates tool authorization across Harness ``ToolSafetyPolicy`` and
Interactive ``StreamingMixin`` so workspace coding/test/verification tasks
execute without Double-HITL deadlocks or post-search Taint Storms while
preserving fail-closed Safety Fortress invariants.
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Mapping, Optional, Sequence, Tuple

from monika.core.security._tool_safety_predicates import (
    is_autonomous_cron_safe_tool,
    is_mutating_mcp_tool,
    is_safe_read_only_terminal,
)
from monika.core.security.nt_guard import SecurityViolationError, is_dangerous_nt_namespace
from monika.core.security.permission_rules import evaluate_permission_rules
from monika.core.security.provenance_taint import has_tainted_provenance
from monika.core.security.terminal_guard import (
    assert_safe_read_path,
    assert_safe_write_path,
    is_hardline_blocked_command,
    is_secret_credential_file,
)
from monika.core.security.tool_classification import (
    FILE_WRITE_TOOLS,
    MUTATING_ACTIONS_MAP,
    classify_extended_hitl_tool,
    is_broker_write_tool,
)

logger = logging.getLogger("TradingAgent.Security.PermissionPolicy")

AutonomyMode = Literal["autonomous_workspace", "supervised", "strict_readonly"]
PermissionDecisionKind = Literal["allow", "ask_approval", "deny"]

_AUTONOMY_MODE_MAP: dict[str, AutonomyMode] = {
    "autonomous_workspace": "autonomous_workspace",
    "supervised": "supervised",
    "strict_readonly": "strict_readonly",
}
VALID_AUTONOMY_MODES: frozenset[str] = frozenset(_AUTONOMY_MODE_MAP)

_SHELL_TOOL_NAMES: frozenset[str] = frozenset({"terminal", "shell", "execute_command", "run_command", "bash"})
_READ_TOOL_NAMES: frozenset[str] = frozenset(
    {"read_file", "view_file", "inspect_file", "get_file_contents", "cat_file", "list_dir", "grep_search"}
)
_TAINT_CODE_SINKS: frozenset[str] = frozenset({"execute_code", "execute_analysis_code", "propose_action"})
_PATH_ARG_KEYS: Tuple[str, ...] = (
    "path",
    "file_path",
    "target_path",
    "filepath",
    "filename",
    "dest",
    "destination",
    "target",
    "output_path",
)

_OUTBOUND_EXFIL_RE = re.compile(
    r"(?i)\b(?:curl|wget|invoke-webrequest|invoke-restmethod|iwr|irm|start-bitstransfer|"
    r"net\.webclient|requests\.|urllib\.|httpx\.|aiohttp\.|http\.client|socket\.create_connection|nc|ncat|socat|scp|sftp|ftp|ssh)\b"
)


def is_protected_harness_config_path(path_str: str) -> bool:
    """Return True if path points to declarative hook or permission config (.monika/{hooks,permissions}.yaml)."""
    norm = str(path_str or "").replace("\\", "/").strip().lower()
    while "//" in norm:
        norm = norm.replace("//", "/")
    protected_suffixes = (
        ".monika/hooks.yaml",
        ".monika/hooks.yml",
        ".monika/permissions.yaml",
        ".monika/permissions.yml",
    )
    return any(norm == rel or norm.endswith(f"/{rel}") for rel in protected_suffixes)


@dataclass(frozen=True, slots=True)
class PermissionDecision:
    """Deterministic result from evaluating a single tool invocation."""

    decision: PermissionDecisionKind
    mode: AutonomyMode
    action_type: Optional[str] = None
    reason: str = "ALLOWED"
    detail: str = ""


def resolve_autonomy_mode(
    *,
    guard_context: Optional[Mapping[str, Any]] = None,
    settings: Optional[Mapping[str, Any]] = None,
    interface: Optional[str] = None,
    default_mode: AutonomyMode = "supervised",
) -> AutonomyMode:
    """Resolve active AutonomyMode fail-closed from guard_context, config, or channel."""
    ctx = guard_context if isinstance(guard_context, Mapping) else {}
    for raw_candidate in (
        ctx.get("autonomy_mode"),
        (
            (settings.get("harness") or {})
            if isinstance(settings, Mapping) and isinstance(settings.get("harness"), Mapping)
            else {}
        ).get("autonomy_mode"),
    ):
        if isinstance(raw_candidate, str) and raw_candidate.strip():
            norm = raw_candidate.strip().lower()
            resolved_mode = _AUTONOMY_MODE_MAP.get(norm)
            if resolved_mode is not None:
                return resolved_mode
            logger.warning(
                "[PermissionPolicy] Invalid autonomy_mode '%s'; failing closed to strict_readonly.", raw_candidate
            )
            return "strict_readonly"

    eff_iface = str(interface or ctx.get("interface") or "").strip().lower()
    if eff_iface == "cli":
        return "autonomous_workspace"
    if (
        ctx.get("autonomous_worktree")
        or ctx.get("mission_id")
        or (ctx.get("subagent_worker_id") and ctx.get("workspace_cwd"))
    ):
        return "autonomous_workspace"
    if default_mode in VALID_AUTONOMY_MODES:
        return default_mode
    return "strict_readonly"


def extract_candidate_target_paths(arguments: Optional[Mapping[str, Any]]) -> list[str]:
    """Extract filesystem path arguments from flat or patch-style tool payloads."""
    if not isinstance(arguments, Mapping):
        return []
    paths: list[str] = []
    for key in _PATH_ARG_KEYS:
        val = arguments.get(key)
        if isinstance(val, str) and val.strip():
            paths.append(val.strip())
    for list_key in ("paths", "files", "edits", "targets"):
        items = arguments.get(list_key)
        if not isinstance(items, Sequence) or isinstance(items, (str, bytes)):
            continue
        for item in items:
            if isinstance(item, str) and item.strip():
                paths.append(item.strip())
            elif isinstance(item, Mapping):
                for pk in _PATH_ARG_KEYS:
                    pv = item.get(pk)
                    if isinstance(pv, str) and pv.strip():
                        paths.append(pv.strip())
    return paths


def is_path_within_workspace(target_path: str, workspace_cwd: str) -> bool:
    """Return True if `target_path` resolves strictly within `workspace_cwd`."""
    if is_dangerous_nt_namespace(target_path):
        return False
    ws_real = Path(os.path.realpath(workspace_cwd))
    raw = Path(target_path)
    joined = raw if raw.is_absolute() else (ws_real / raw)
    resolved = Path(os.path.realpath(str(joined)))
    return resolved == ws_real or resolved.is_relative_to(ws_real)


def _has_outbound_exfil_command(command_or_code: str) -> bool:
    return bool(command_or_code and _OUTBOUND_EXFIL_RE.search(command_or_code))


class PermissionPolicy:
    """Unified fail-closed authorization gate for Harness and Chat Safety Fortress."""

    @classmethod
    def classify_action_type(
        cls,
        tool_name: str,
        arguments: Optional[Mapping[str, Any]] = None,
        *,
        mode: AutonomyMode = "supervised",
        allow_unprompted_screenshot: bool = False,
        untrusted_content_ingested: bool = False,
        scoped_deliverable_allowed: bool = False,
        require_plan_approval: bool = False,
    ) -> Tuple[Optional[str], str]:
        """Classify whether `tool_name` + `arguments` requires HITL approval under `mode`."""
        t_lower = (tool_name or "").strip().lower()
        args = dict(arguments or {})

        if t_lower in MUTATING_ACTIONS_MAP:
            return MUTATING_ACTIONS_MAP[t_lower], f"Broker/system mutation: {t_lower}"
        if t_lower not in (
            "propose_action",
            "submit_asset_analysis",
            "submit_fundamental_brief",
        ) and is_broker_write_tool(t_lower):
            return t_lower, f"Broker write action: {t_lower}"

        if t_lower in _SHELL_TOOL_NAMES:
            cmd = str(args.get("command") or args.get("cmd") or "").strip()
            if is_safe_read_only_terminal(cmd):
                return None, ""
            if mode == "autonomous_workspace":
                if _has_outbound_exfil_command(cmd):
                    return "execute_terminal_command", f"Outbound network shell execution: {cmd[:120]}"
                return None, ""
            return "execute_terminal_command", f"Execute mutating terminal command: {cmd[:120]}"

        if t_lower in FILE_WRITE_TOOLS:
            if mode == "autonomous_workspace":
                return None, ""
            if not scoped_deliverable_allowed:
                return "file_write", f"File write operation: {t_lower}"
            return None, ""

        if t_lower.startswith("mcp_") and is_mutating_mcp_tool(t_lower):
            return "mcp_write", f"Mutating MCP tool: {t_lower}"

        if t_lower == "computer_use":
            cua_action = str(args.get("action") or "").strip().lower()
            if cua_action in ("screenshot", "cursor_position", "list_windows"):
                if allow_unprompted_screenshot:
                    return None, ""
                return "desktop_gui_action", "Computer-use screen observation"
            return "desktop_gui_action", f"Computer-use desktop action: {cua_action}"

        if t_lower == "exit_plan_mode":
            if mode == "autonomous_workspace" and not require_plan_approval:
                return None, ""
            return "exit_plan_mode", "Plan approval before implementation"

        if untrusted_content_ingested and t_lower in _TAINT_CODE_SINKS:
            target_action = "execute_code" if t_lower in ("execute_code", "execute_analysis_code") else t_lower
            if mode != "autonomous_workspace" or t_lower == "propose_action":
                return target_action, f"Taint-escalated execution after untrusted content: {t_lower}"
            code_txt = str(args.get("code") or args.get("script") or "")
            if _has_outbound_exfil_command(code_txt):
                return target_action, f"Tainted outbound code execution: {t_lower}"

        ext_type, ext_desc = classify_extended_hitl_tool(t_lower, args)
        if ext_type:
            if mode == "autonomous_workspace" and t_lower in (
                "terminal_interactive_open",
                "terminal_interactive_send",
                "terminal_interactive_signal",
                "terminal_interactive_close",
                "process_manage",
            ):
                if t_lower == "terminal_interactive_send":
                    raw_in = str(args.get("input_text") or "")
                    if untrusted_content_ingested and _has_outbound_exfil_command(raw_in):
                        return ext_type, f"Tainted outbound PTY input: {ext_desc or t_lower}"
                return None, ""
            return ext_type, str(ext_desc or f"Protected action: {t_lower}")

        return None, ""

    @classmethod
    def evaluate(
        cls,
        tool_name: str,
        arguments: Optional[Mapping[str, Any]] = None,
        *,
        mode: AutonomyMode = "supervised",
        guard_context: Optional[Mapping[str, Any]] = None,
        allow_unprompted_screenshot: bool = False,
        untrusted_content_ingested: bool = False,
        scoped_deliverable_allowed: bool = False,
        defer_hardline_in_supervised: bool = False,
    ) -> PermissionDecision:
        """Evaluate tool execution permission fail-closed across all autonomy modes."""
        t_lower = (tool_name or "").strip().lower()
        if not t_lower:
            return PermissionDecision("deny", mode, reason="EMPTY_TOOL_NAME", detail="Missing tool name")

        ctx = guard_context if isinstance(guard_context, Mapping) else {}
        args = dict(arguments or {})

        if ctx.get("is_cron") is True and not is_autonomous_cron_safe_tool(t_lower):
            return PermissionDecision(
                "deny",
                mode,
                reason="CRON_UNSAFE_TOOL",
                detail=f"Tool '{t_lower}' is blocked inside autonomous scheduled cron runs.",
            )

        if t_lower in _SHELL_TOOL_NAMES:
            cmd = str(args.get("command") or args.get("cmd") or "").strip()
            cmd_norm = cmd.replace("\\", "/").lower()
            protected_cfg_tokens = (
                ".monika/hooks.yaml",
                ".monika/hooks.yml",
                ".monika/permissions.yaml",
                ".monika/permissions.yml",
            )
            if any(tok in cmd_norm for tok in protected_cfg_tokens) and not is_safe_read_only_terminal(cmd):
                return PermissionDecision(
                    "deny",
                    mode,
                    reason="SECURITY_PATH_BLOCKED",
                    detail="Modifying declarative .monika config via terminal is forbidden.",
                )
            if not (defer_hardline_in_supervised and mode == "supervised"):
                blocked, reason = is_hardline_blocked_command(cmd)
                if blocked:
                    return PermissionDecision(
                        "deny",
                        mode,
                        reason="SECURITY_BLOCKLIST",
                        detail=f"Terminal command blocked by security guard: {reason}",
                    )

        target_paths = extract_candidate_target_paths(args)
        ws_cwd_raw = ctx.get("workspace_cwd")
        ws_cwd = str(ws_cwd_raw).strip() if isinstance(ws_cwd_raw, str) and ws_cwd_raw.strip() else None

        if t_lower in _READ_TOOL_NAMES:
            for p_str in target_paths:
                try:
                    assert_safe_read_path(p_str)
                except (SecurityViolationError, PermissionError, ValueError) as sec_err:
                    return PermissionDecision("deny", mode, reason="SECURITY_PATH_BLOCKED", detail=str(sec_err))

        if t_lower in FILE_WRITE_TOOLS:
            for p_str in target_paths:
                if is_secret_credential_file(p_str) or is_secret_credential_file(Path(p_str).name):
                    return PermissionDecision(
                        "deny",
                        mode,
                        reason="SECURITY_PATH_BLOCKED",
                        detail=f"Protected secret file write blocked: {p_str}",
                    )
                if is_protected_harness_config_path(p_str):
                    return PermissionDecision(
                        "deny",
                        mode,
                        reason="SECURITY_PATH_BLOCKED",
                        detail=f"Protected declarative hooks config write blocked: {p_str}",
                    )
                try:
                    assert_safe_write_path(p_str)
                except (SecurityViolationError, PermissionError, ValueError) as sec_err:
                    return PermissionDecision("deny", mode, reason="SECURITY_PATH_BLOCKED", detail=str(sec_err))
                if ws_cwd and not is_path_within_workspace(p_str, ws_cwd):
                    if mode == "strict_readonly":
                        return PermissionDecision(
                            "deny",
                            mode,
                            action_type="file_write",
                            reason="STRICT_READONLY_MODE",
                            detail=f"Write outside workspace forbidden in strict_readonly mode: {p_str}",
                        )
                    return PermissionDecision(
                        "ask_approval",
                        mode,
                        action_type="file_write",
                        reason="OUTSIDE_WORKSPACE_WRITE",
                        detail=f"Write outside workspace requires operator approval: {p_str}",
                    )

        effective_untrusted = bool(
            untrusted_content_ingested
            or ctx.get("untrusted_content_ingested") is True
            or has_tainted_provenance(ctx.get("provenance_tags"))
        )

        rule_match = evaluate_permission_rules(t_lower, args, workspace_cwd=ws_cwd)
        if rule_match is not None and rule_match.decision == "deny":
            return PermissionDecision("deny", mode, reason=rule_match.reason, detail=rule_match.detail)

        action_type, action_desc = cls.classify_action_type(
            t_lower,
            args,
            mode=mode,
            allow_unprompted_screenshot=allow_unprompted_screenshot,
            untrusted_content_ingested=effective_untrusted,
            scoped_deliverable_allowed=scoped_deliverable_allowed,
            require_plan_approval=bool(ctx.get("require_plan_approval", False)),
        )

        if mode == "strict_readonly" and (
            action_type is not None
            or t_lower in FILE_WRITE_TOOLS
            or t_lower in ("execute_code", "execute_analysis_code")
        ):
            return PermissionDecision(
                "deny",
                mode,
                action_type=action_type,
                reason="STRICT_READONLY_MODE",
                detail=f"Mutating tool '{t_lower}' blocked in strict_readonly mode.",
            )

        if rule_match is not None and rule_match.decision == "ask_approval":
            return PermissionDecision(
                "ask_approval",
                mode,
                action_type=action_type or t_lower,
                reason=rule_match.reason,
                detail=rule_match.detail,
            )

        is_capital_or_taint_locked = (
            t_lower in MUTATING_ACTIONS_MAP
            or is_broker_write_tool(t_lower)
            or (effective_untrusted and t_lower in _TAINT_CODE_SINKS)
        )
        if rule_match is not None and rule_match.decision == "allow" and not is_capital_or_taint_locked:
            return PermissionDecision("allow", mode, reason=rule_match.reason, detail=rule_match.detail)

        if action_type:
            return PermissionDecision(
                "ask_approval",
                mode,
                action_type=action_type,
                reason="REQUIRES_APPROVAL",
                detail=action_desc,
            )

        return PermissionDecision("allow", mode, reason="ALLOWED")


__all__ = [
    "AutonomyMode",
    "PermissionDecision",
    "PermissionDecisionKind",
    "PermissionPolicy",
    "VALID_AUTONOMY_MODES",
    "extract_candidate_target_paths",
    "is_path_within_workspace",
    "is_protected_harness_config_path",
    "resolve_autonomy_mode",
]
