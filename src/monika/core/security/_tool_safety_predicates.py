"""Tool safety, terminal read-only, cron, MCP, and error payload predicates."""

from __future__ import annotations

import re
from typing import Any, FrozenSet, Optional, Tuple


def is_safe_read_only_terminal(cmd: str) -> bool:
    """Classify shell commands as safe read-only queries versus mutating or dangerous actions."""
    if not isinstance(cmd, str):
        return False
    cmd_clean = cmd.strip()
    if not cmd_clean:
        return False

    from monika.core.security.terminal_guard import deobfuscate_command

    candidates = [cmd_clean, deobfuscate_command(cmd_clean)]
    for candidate in candidates:
        cand_lower = candidate.lower()
        has_secret_ref = any(
            s in cand_lower
            for s in (
                ".env",
                "secret",
                "credentials",
                "id_rsa",
                "id_ed25519",
                ".key",
                ".pem",
                "shadow",
                "passwd",
                ".ssh",
                "vault.enc",
                "vault.key",
                "settings.yaml",
                "vault/",
                "vault\\",
            )
        )
        if has_secret_ref:
            return False

        # Reject mutating flags on find (-delete/-exec/-ok), git config overrides, and env-provider leaks
        if re.search(r"(?:^|\s)-(?:delete|exec|execdir|ok|fprint|fprintf)\b", cand_lower):
            return False
        if re.search(r"\bgit\b[^\n]*(?:\s(?:--output|-o)(?:=|\s|$)|\bconfig\b|\s-c\s)", cand_lower):
            return False
        if re.search(
            r"(?:\benv\s*:|\$env:|get-childitem\s+env\b|printenv\b|os\.environ|process\.env)",
            cand_lower,
        ):
            return False

    cmd_eval = deobfuscate_command(cmd_clean)
    has_forbidden = any(ch in cmd_eval for ch in (";", "&", ">", "<", "`", "\n", "\r")) or "$(" in cmd_eval
    if has_forbidden:
        return False

    def _is_read_only_head(segment: str) -> bool:
        seg_lower = segment.strip().lower()
        if not seg_lower:
            return False
        if any(seg_lower.startswith(s) for s in _MULTI_WORD_READ_ONLY_STARTERS):
            return True
        first_word = seg_lower.split()[0]
        return first_word in _SINGLE_WORD_READ_ONLY_STARTERS

    if "|" not in cmd_eval:
        return _is_read_only_head(cmd_eval)

    segments = [s.strip() for s in cmd_eval.split("|")]
    if not segments or not segments[0]:
        return False
    if not _is_read_only_head(segments[0]):
        return False

    for seg in segments[1:]:
        seg_lower = seg.lower().strip()
        if not seg_lower:
            return False
        tokens = seg_lower.split()
        first_word = tokens[0]
        if first_word not in _SAFE_PIPE_FILTERS:
            return False
        seg_tokens = set(re.findall(r"[a-zA-Z0-9_\-]+", seg_lower))
        if seg_tokens.intersection(_DANGEROUS_PIPE_TARGETS):
            return False

    return True


def is_mutating_mcp_tool(tool_name: str) -> bool:
    """Classify MCP tools for approval; unknown tools fail closed (require approval)."""
    if not isinstance(tool_name, str) or not tool_name.startswith("mcp_"):
        return False
    tokens = {part for part in tool_name.lower().split("_") if part}
    if tokens & _MCP_MUTATING_TOKENS:
        return True
    if tokens & _MCP_READ_ONLY_TOKENS:
        return False
    return True


AUTONOMOUS_CRON_BLOCKED_TOOLS: FrozenSet[str] = frozenset(
    {
        "terminal",
        "terminal_interactive_open",
        "terminal_interactive_send",
        "terminal_interactive_signal",
        "terminal_interactive_close",
        "execute_code",
        "execute_analysis_code",
        "computer_use",
        "browser",
        "browser_session_navigate",
        "browser_session_snapshot",
        "browser_session_click",
        "browser_session_type",
        "browser_session_close",
        "propose_plan",
        "exit_plan_mode",
        "ask_question",
        "clarify_with_user",
        "spawn_subagent",
        "delegate_task",
        "dispatch_agent_directive",
        "orchestrate_agent_swarm",
        "broadcast_agent_directive",
        "evaluate_and_give_feedback",
        "control_agent_group",
        "remove_file",
        "delete_file",
        "update_config_parameter",
        "switch_agent_model",
        "register_ai_model",
        "remove_ai_model",
        "manage_ai_provider",
        "sync_provider_models",
        "ground_ai_model",
        "restart_mt5_service",
        "memory",
        "manage_cron",
        "schedule_cron_job",
        "save_script",
        "run_saved_script",
        "process_manage",
        "create_skill",
        "skill_manage",
        "bind_skill_to_agents",
        "manage_chart_drawings",
        "backup_database",
        "export_trades_to_excel",
        "generate_docx_report",
        "generate_pptx_deck",
        "generate_tearsheet_report",
        "export_dataset_file",
        "monika_api",
        "create_indicator_alert",
        "schedule_event_rule",
        "schedule_pre_news_shield",
        "start_autonomous_mission",
        "steer_mission",
        "pause_mission",
        "resume_mission",
        "extend_mission_budget",
        "cancel_mission",
        "create_or_update_custom_strategy",
        "create_custom_strategy_profile",
        "propose_activate_strategy_profile",
        "rollback_strategy_profile",
        "audit_candidate_on_sealed_holdout",
        "sync_historical_data_for_backtest",
        "run_custom_strategy_backtest",
        "manage_custom_indicator",
    }
)


def is_autonomous_cron_safe_tool(name: str) -> bool:
    """Return True only for READ or PURE_COMPUTE tools safe in unattended cron runs."""
    clean = (name or "").strip().lower()
    if not clean:
        return False
    if (
        clean in AUTONOMOUS_CRON_BLOCKED_TOOLS
        or clean in FILE_WRITE_TOOLS
        or clean in MUTATING_ACTIONS_MAP
        or is_broker_write_tool(clean)
        or is_mutating_mcp_tool(clean)
    ):
        return False
    return resolve_tool_capability(clean) in PTC_ALLOWED_CAPABILITIES


_ERROR_STATUS_VALUES: FrozenSet[str] = frozenset(
    {
        "validation_failed",
        "validation_error",
        "error",
        "failed",
        "rejected",
        "blocked",
        "schema_validation_error",
        "denied",
        "blocked_by_safety_fortress",
        "blocked_by_role_capability",
        "guardrail_reject",
        "guardrail_nudge",
        "read_tools_disabled",
        "execution_error",
        "serialization_error",
        "invalid_tool_arguments",
        "rejected_verification_required",
        "rejected_confluence_too_low",
    }
)

_NON_ERROR_WITH_TEXT_STATUSES: FrozenSet[str] = frozenset(
    {
        "saved",
        "success",
        "updated",
        "ok",
        "already_executed",
        "superseded",
        "quota_exceeded",
        "pending_operator_approval",
        "anti_laziness_nudge",
    }
)


def is_tool_error_payload(res: Any) -> bool:
    """Determine if a tool return payload (dict or str) represents an error or block."""
    if isinstance(res, dict):
        status_val = str(res.get("status", "")).strip().lower()
        if status_val in _ERROR_STATUS_VALUES:
            return True
        if res.get("is_error") is True or res.get("valid") is False or res.get("success") is False:
            return True
        err_val = res.get("error")
        if err_val and status_val not in _NON_ERROR_WITH_TEXT_STATUSES:
            return True
        return False
    if isinstance(res, str):
        low = res.strip().lower()
        return low.startswith(
            ("[error]", "[blocked]", "[failed", "[rejected", "error:", "exit code ", "tool execution failed:")
        )
    return False


_EXTERNAL_MCP_HARD_DENY_EXACT: FrozenSet[str] = frozenset(
    {
        "monika_execute_quant_calc",
        "execute_code",
        "execute_analysis_code",
        "execute_python_code",
        "terminal",
        "handle_terminal",
        "run_terminal_command",
        "process_manage",
        "save_script",
        "run_saved_script",
        "computer_use",
        "browser",
        "browse_web_page",
        "web_search",
        "read_url",
        "fetch_web_page",
        "web_fetch",
        "search_academic",
        "search_academic_papers",
        "create_skill",
        "skill_manage",
        "bind_skill_to_agents",
        "manage_chart_drawings",
        "update_config_parameter",
        "switch_agent_model",
        "inspect_ai_catalog",
        "ground_ai_model",
        "sync_provider_models",
        "register_ai_model",
        "remove_ai_model",
        "manage_ai_provider",
        "restart_mt5_service",
        "restart_service",
        "update_config",
        "capture_terminal_screenshot",
        "capture_mt5_chart_screenshot",
        "manage_todo",
        "todo_write",
        "manage_kanban_board",
        "update_kanban_board",
        "create_board_task",
        "claim_board_task",
        "complete_board_task",
        "list_board_tasks",
        "enter_plan_mode",
        "plan_enter",
        "exit_plan_mode",
        "propose_plan",
        "clarify_with_user",
        "ask_clarification",
        "ask_question",
        "present_deliverables",
        "update_scratchpad",
        "delegate_tool",
        "dispatch_agent_directive",
        "orchestrate_agent_swarm",
        "broadcast_agent_directive",
        "evaluate_and_give_feedback",
        "control_agent_group",
        "delegate_task",
        "spawn_subagent",
        "schedule_pre_news_shield",
        "start_autonomous_mission",
        "steer_mission",
        "pause_mission",
        "resume_mission",
        "extend_mission_budget",
        "cancel_mission",
        "create_or_update_custom_strategy",
        "create_custom_strategy_profile",
        "propose_activate_strategy_profile",
        "rollback_strategy_profile",
        "audit_candidate_on_sealed_holdout",
        "sync_historical_data_for_backtest",
        "run_custom_strategy_backtest",
        "manage_custom_indicator",
    }
)

_EXTERNAL_MCP_HOST_INTERNAL_TOOLS: FrozenSet[str] = frozenset(
    {
        "read_file",
        "view_file",
        "inspect_file",
        "list_dir",
        "search_files",
        "list_directory",
        "grep_search",
        "search_code",
        "read_database_records",
        "inspect_database_schema",
        "lsp_query",
        "retrieve_spilled_context",
        "read_scratchpad",
        "list_saved_scripts",
    }
)

_PURE_COMPUTE_TOOL_NAMES: FrozenSet[str] = frozenset(
    {
        "calculate_position_size",
        "calculate_margin",
        "calculate_confluence",
        "simulate_price_shock",
        "run_strategy_backtest",
        "run_monte_carlo_simulation",
        "evaluate_custom_indicator",
        "evaluate_prop_firm_readiness",
        "evaluate_strategy_portfolio",
        "run_walk_forward_analysis",
        "run_parameter_plateau_optimization",
        "run_trade_counterfactual",
        "trade_counterfactual",
        "counterfactual_replay",
        "trigger_market_scan",
    }
)

_READ_TOOL_PREFIXES: Tuple[str, ...] = (
    "get_",
    "list_",
    "view_",
    "search_",
    "inspect_",
    "check_",
    "read_",
    "monika_get_",
    "monika_list_",
    "monika_search_",
)


def resolve_tool_capability(
    name: str,
    category: Optional[str] = None,
    explicit: Optional[ToolCapability] = None,
) -> ToolCapability:
    """Resolve a deterministic fail-closed ToolCapability for any tool lacking explicit metadata."""
    if explicit is not None:
        return explicit

    clean = (name or "").strip().lower()
    if not clean:
        return ToolCapability.ADMIN_CONTROL

    if is_broker_write_tool(clean) or clean in MUTATING_ACTIONS_MAP:
        return ToolCapability.BROKER_WRITE

    if clean in {
        "update_config_parameter",
        "switch_agent_model",
        "restart_mt5_service",
        "restart_service",
        "update_config",
        "process_manage",
        "backup_database",
        "manage_cron",
        "schedule_cron_job",
    }:
        return ToolCapability.ADMIN_CONTROL

    if clean in {"ground_ai_model", "sync_provider_models"}:
        return ToolCapability.EXTERNAL_NET

    if clean == "inspect_ai_catalog":
        return ToolCapability.READ

    if clean in {"create_skill", "skill_manage", "bind_skill_to_agents"}:
        return ToolCapability.ADMIN_CONTROL

    if clean == "computer_use" or ("screenshot" in clean and not clean.startswith("capture_")):
        return ToolCapability.CUA_INPUT

    if clean in _PURE_COMPUTE_TOOL_NAMES:
        return ToolCapability.PURE_COMPUTE

    canon_cat = normalize_tool_category(category or "", tool_name=clean)

    if canon_cat == ToolCategory.EXECUTION.value and not clean.startswith(_READ_TOOL_PREFIXES):
        return ToolCapability.BROKER_WRITE
    if canon_cat == ToolCategory.CUA.value:
        return ToolCapability.CUA_INPUT
    if canon_cat in {ToolCategory.WEB.value, ToolCategory.SEARCH.value, ToolCategory.BROWSER.value} or (
        clean.startswith("browser")
        or clean in {"web_search", "read_url", "fetch_web_page", "web_fetch", "search_academic"}
    ):
        return ToolCapability.EXTERNAL_NET

    if (
        clean in FILE_WRITE_TOOLS
        or clean
        in {
            "remove_file",
            "delete_file",
            "save_script",
            "execute_code",
            "execute_analysis_code",
            "terminal",
            "monika_execute_quant_calc",
            "export_trades_to_excel",
            "generate_docx_report",
            "generate_pptx_deck",
            "generate_tearsheet_report",
            "export_dataset_file",
            "manage_chart_drawings",
        }
        or clean.startswith("terminal_interactive")
        or (
            canon_cat == ToolCategory.SHELL.value
            and not (
                clean.startswith(("probe", "test_", "echo", "custom_", "run_system_doctor_check"))
                or "probe" in clean
                or "doctor" in clean
                or "screenshot" in clean
                or clean in AUDITED_PARALLEL_SAFE_READ_TOOLS
                or clean.startswith(_READ_TOOL_PREFIXES)
            )
        )
    ):
        return ToolCapability.WORKSPACE_WRITE

    if any(
        tok in clean for tok in ("calculate", "simulate", "compute", "counterfactual", "replay")
    ) and not is_mutating_mcp_tool(clean):
        return ToolCapability.PURE_COMPUTE

    if (
        clean in AUDITED_PARALLEL_SAFE_READ_TOOLS
        or clean in _EXTERNAL_MCP_HOST_INTERNAL_TOOLS
        or clean
        in {
            "skills_list",
            "skill_view",
            "search_historical_memories",
            "query_database_sql",
            "run_system_doctor_check",
            "capture_terminal_screenshot",
            "get_active_triggers",
            "audit_mt5_execution_quality",
            "run_behavioral_discipline_audit",
            "scan_watchlist_setups",
        }
        or clean.startswith(_READ_TOOL_PREFIXES)
        or "probe" in clean
        or "doctor" in clean
        or "screenshot" in clean
        or clean.startswith(("probe", "test_", "echo", "custom_"))
        or canon_cat
        in {
            ToolCategory.TECHNICAL.value,
            ToolCategory.MACRO.value,
            ToolCategory.SENTIMENT.value,
            ToolCategory.POSITION.value,
            ToolCategory.MEMORY.value,
            ToolCategory.CORE.value,
        }
    ):
        if clean.startswith(("monika_get_", "monika_list_", "monika_search_")) or not is_mutating_mcp_tool(clean):
            return ToolCapability.READ

    if clean.startswith("mcp_"):
        return ToolCapability.EXTERNAL_NET if is_mutating_mcp_tool(clean) else ToolCapability.READ

    return ToolCapability.ADMIN_CONTROL


def is_external_mcp_safe(
    name: str,
    category: Optional[str] = None,
    explicit: Optional[ToolCapability] = None,
    *,
    allow_developer_tools: bool = False,
) -> bool:
    """
    Fail-closed capability allowlist for tools exposed over external MCP servers/dispatchers.
    Default exposes strictly market/analytics READ and PURE_COMPUTE tools and never exposes
    broker mutations, host shells, RCE sandboxes, host FS/DB/LSP inspection, or external web tools.
    """
    clean = (name or "").strip().lower()
    if not clean:
        return False

    if (
        clean in _EXTERNAL_MCP_HARD_DENY_EXACT
        or clean.startswith(("terminal_interactive", "browser_", "mcp_", "propose_", "submit_", "close_", "modify_"))
        or is_broker_write_tool(clean, explicit)
        or clean in MUTATING_ACTIONS_MAP
    ):
        return False

    cap = resolve_tool_capability(clean, category=category, explicit=explicit)
    if cap in {
        ToolCapability.BROKER_WRITE,
        ToolCapability.ADMIN_CONTROL,
        ToolCapability.CUA_INPUT,
        ToolCapability.EXTERNAL_NET,
    }:
        return False

    if allow_developer_tools:
        if clean in {"read_database_records", "inspect_database_schema", "lsp_query", "run_saved_script"}:
            return False
        return cap in {ToolCapability.READ, ToolCapability.PURE_COMPUTE, ToolCapability.WORKSPACE_WRITE}

    if clean in _EXTERNAL_MCP_HOST_INTERNAL_TOOLS:
        return False

    return cap in PTC_ALLOWED_CAPABILITIES


def is_file_write_tool(name: str) -> bool:
    """Return True if tool mutates workspace files."""
    clean = (name or "").strip().lower()
    return clean in FILE_WRITE_TOOLS or clean in FILE_WRITE_EXTRA_TOOLS


def resolve_default_concurrency_safety(canonical: str) -> Optional[bool]:
    """Resolve concurrency safety from centralized mutating, DB-serialized, and read allowlists."""
    clean = (canonical or "").strip()
    if any(clean.startswith(p) for p in CONCURRENCY_MUTATING_PREFIXES):
        return False
    if clean in DATABASE_SERIALIZED_TOOLS:
        return False
    if clean in STANDALONE_CONCURRENCY_SAFE_TOOLS:
        return True
    if any(clean.startswith(p) for p in CONCURRENCY_SAFE_READ_PREFIXES):
        return True
    return None


from monika.core.security._tool_classification_constants import (
    AUDITED_PARALLEL_SAFE_READ_TOOLS,
    CONCURRENCY_MUTATING_PREFIXES,
    CONCURRENCY_SAFE_READ_PREFIXES,
    DATABASE_SERIALIZED_TOOLS,
    FILE_WRITE_EXTRA_TOOLS,
    FILE_WRITE_TOOLS,
    MUTATING_ACTIONS_MAP,
    PTC_ALLOWED_CAPABILITIES,
    STANDALONE_CONCURRENCY_SAFE_TOOLS,
    ToolCapability,
    ToolCategory,
    _DANGEROUS_PIPE_TARGETS,
    _MCP_MUTATING_TOKENS,
    _MCP_READ_ONLY_TOKENS,
    _MULTI_WORD_READ_ONLY_STARTERS,
    _SAFE_PIPE_FILTERS,
    _SINGLE_WORD_READ_ONLY_STARTERS,
    is_broker_write_tool,
    normalize_tool_category,
)
