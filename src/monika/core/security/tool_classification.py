"""Canonical ToolCapability classification contract across core, domain, application, and infrastructure."""

from __future__ import annotations

from enum import Enum
import re
from typing import Any, Dict, FrozenSet, Iterable, Optional, Tuple


class ToolCategory(str, Enum):
    """Canonical single-source-of-truth tool categories across RoleCapabilityProfile and registries."""

    CORE = "CORE"
    CODING = "CODING"
    SHELL = "SHELL"
    FILESYSTEM = "FILESYSTEM"
    GIT = "GIT"
    SEARCH = "SEARCH"
    CUA = "CUA"
    BROWSER = "BROWSER"
    WEB = "WEB"
    MACRO = "MACRO"
    TECHNICAL = "TECHNICAL"
    SENTIMENT = "SENTIMENT"
    POSITION = "POSITION"
    EXECUTION = "EXECUTION"
    MEMORY = "MEMORY"
    MULTI_AGENT = "MULTI_AGENT"
    TASK_MANAGEMENT = "TASK_MANAGEMENT"
    INTERACTIVE = "INTERACTIVE"
    GENERAL = "GENERAL"


TOOL_CATEGORY_ALIASES: Dict[str, str] = {
    "DEVELOPMENT": ToolCategory.CODING.value,
    "COMPUTATION": ToolCategory.CODING.value,
    "SYSTEM": ToolCategory.SHELL.value,
    "SYSTEM_AUTOMATION": ToolCategory.CUA.value,
    "RESEARCH": ToolCategory.WEB.value,
    "MARKET_ANALYSIS": ToolCategory.TECHNICAL.value,
    "MARKET_DATA": ToolCategory.TECHNICAL.value,
    "ANALYSIS": ToolCategory.TECHNICAL.value,
    "TRADING_HOURS": ToolCategory.TECHNICAL.value,
    "RISK": ToolCategory.POSITION.value,
    "INTEL": ToolCategory.POSITION.value,
    "REPORTING": ToolCategory.POSITION.value,
    "KNOWLEDGE": ToolCategory.MEMORY.value,
    "TRADING": ToolCategory.EXECUTION.value,
    "GEOPOLITICAL": ToolCategory.MACRO.value,
    "DATA_SHOCK": ToolCategory.MACRO.value,
}

# Core harness discovery, planning, telemetry, deliverable, and submission tools accessible to any role with CORE.
CORE_META_TOOLS: FrozenSet[str] = frozenset(
    {
        "tool_search",
        "search_tools",
        "describe_tool",
        "load_tool_category",
        "retrieve_spilled_context",
        "todo_write",
        "manage_todo",
        "present_deliverables",
        "ask_question",
        "clarify",
        "enter_plan_mode",
        "propose_plan",
        "exit_plan_mode",
        "update_scratchpad",
        "read_scratchpad",
        "submit_asset_analysis",
        "submit_fundamental_brief",
        "get_market_quote",
        "get_open_positions",
        "calculate_position_size",
        "calculate_margin",
        "get_system_health",
        "get_token_usage_and_costs",
        "get_edge_tracker_status",
        "get_calibration_status",
        "get_conversation_history",
        "get_recent_activity",
        "get_latency_breakdown",
    }
)


def normalize_tool_category(raw_category: str, *, tool_name: Optional[str] = None) -> str:
    """Normalize any tool category or legacy synonym into its canonical ToolCategory string."""
    if tool_name and tool_name.strip().lower() in CORE_META_TOOLS:
        return ToolCategory.CORE.value
    upper = (raw_category or "").strip().upper()
    if not upper:
        return ToolCategory.GENERAL.value
    return TOOL_CATEGORY_ALIASES.get(upper, upper)


def expand_category_aliases(raw_category: str) -> Tuple[str, ...]:
    """Return a category along with its canonical target and any legacy synonyms sharing that target."""
    canon = normalize_tool_category(raw_category)
    raw_upper = (raw_category or "").strip().upper()
    variants: list[str] = []
    for candidate in (canon, raw_upper):
        if candidate and candidate not in variants:
            variants.append(candidate)
    for alias, target in TOOL_CATEGORY_ALIASES.items():
        if target == canon and alias not in variants:
            variants.append(alias)
    return tuple(variants)


def is_tool_category_allowed(
    tool_category: str,
    allowed_categories: Iterable[str],
    *,
    tool_name: Optional[str] = None,
) -> bool:
    """Symmetrically check whether a tool category (or synonym) is permitted for a role."""
    allowed_tuple = tuple(allowed_categories or ())
    if not allowed_tuple:
        return False
    canon_tool_cat = normalize_tool_category(tool_category, tool_name=tool_name)
    canon_allowed = {normalize_tool_category(c) for c in allowed_tuple if c}
    if canon_tool_cat in canon_allowed:
        return True
    if canon_tool_cat == ToolCategory.GENERAL.value and ToolCategory.CORE.value in canon_allowed:
        return True
    return False


class ToolCapability(str, Enum):
    """Single authoritative capability classification for every tool in Monika."""

    READ = "read"  # Pure read / market data / file view
    PURE_COMPUTE = "pure_compute"  # Deterministic sizing / indicator math
    WORKSPACE_WRITE = "workspace_write"  # FS write/patch, artifact creation, saved scripts
    EXTERNAL_NET = "external_net"  # Web search/fetch, browser, external MCP calls
    CUA_INPUT = "cua_input"  # Desktop GUI inspection / mouse / keyboard
    BROKER_WRITE = "broker_write"  # Live/paper order mutation & submission
    ADMIN_CONTROL = "admin_control"  # Emergency stop, skill/cron/plugin/config mutation


PROTECTED_FINANCIAL_TOOLS: FrozenSet[str] = frozenset(
    {
        "propose_action",
        "propose_trade",
        "modify_position",
        "close_position",
        "close_positions_batch",
        "set_trailing_stop",
        "cancel_stale_pending_orders",
        "submit_asset_analysis",
        "submit_fundamental_brief",
        "execute_order",
        "place_order",
        "modify_order",
        "close_order",
        "close_all_positions",
        "cancel_order",
        "emergency_stop",
        "kill",
    }
)

PTC_ALLOWED_CAPABILITIES: FrozenSet[ToolCapability] = frozenset(
    {
        ToolCapability.READ,
        ToolCapability.PURE_COMPUTE,
    }
)

AUDITED_PARALLEL_SAFE_READ_TOOLS: FrozenSet[str] = frozenset(
    {
        "read_file",
        "view_file",
        "inspect_file",
        "list_dir",
        "search_files",
        "lsp_query",
        "get_market_quote",
        "get_account_info",
        "get_candles",
        "get_open_positions",
        "get_symbol_info",
        "get_market_regime",
        "get_price_data",
        "get_technical_analysis",
        "get_news_items",
        "get_bond_yield_spreads",
    }
)

PLAN_MODE_EXTRA_TOOLS: FrozenSet[str] = frozenset(
    {
        "enter_plan_mode",
        "propose_plan",
        "exit_plan_mode",
        "ask_question",
        "chat_response",
        "update_scratchpad",
    }
)

PLAN_MODE_READONLY_TOOLS: FrozenSet[str] = frozenset(
    {
        "lsp_query",
        "web_search",
        "retrieve_spilled_context",
        "skill_view",
        "skills_list",
        "manage_todo",
        "search_tools",
        "describe_tool",
        "load_tool_category",
        "git_show",
        "terminal_interactive_read",
        "read_url",
        "fetch_web_page",
        "web_fetch",
    }
)

PLAN_MODE_CONTEXT_KEY: str = "is_plan_mode"


def is_in_plan_mode(context: Optional[Any]) -> Optional[bool]:
    """Resolve canonical Plan Mode flag from context dict/object ('is_plan_mode' or legacy 'plan_mode')."""
    if context is None:
        return None
    if isinstance(context, dict):
        for key in (PLAN_MODE_CONTEXT_KEY, "plan_mode"):
            if key in context and context[key] is not None:
                return bool(context[key])
        return None
    for attr in (PLAN_MODE_CONTEXT_KEY, "plan_mode"):
        val = getattr(context, attr, None)
        if val is not None:
            return bool(val)
    return None


def is_broker_write_tool(name: str, capability: ToolCapability | None = None) -> bool:
    """Return True if tool must be protected by asyncio.shield & TurnJournal crash barrier."""
    if capability == ToolCapability.BROKER_WRITE:
        return True
    return (name or "").strip().lower() in PROTECTED_FINANCIAL_TOOLS


def is_parallel_safe_capability(capability: ToolCapability | None) -> bool:
    """Only READ and PURE_COMPUTE capabilities may ever opt in to parallel execution."""
    return capability in PTC_ALLOWED_CAPABILITIES


FILE_WRITE_TOOLS: FrozenSet[str] = frozenset(
    {
        "write_file",
        "patch",
        "patch_file",
        "edit_file",
        "modify_file",
        "patch_source_file",
        "write_source_file",
        "apply_file_patch",
        "create_file",
    }
)

MUTATING_ACTIONS_MAP: Dict[str, str] = {
    "place_order": "place_order",
    "close_position": "close_position",
    "close_positions_batch": "close_all_positions",
    "set_trailing_stop": "set_trailing_stop",
    "cancel_stale_pending_orders": "cancel_stale_pending_orders",
    "modify_sl_tp": "modify_sl_tp",
    "bulk_breakeven": "bulk_breakeven",
    "secure_positions": "secure_positions",
    "cancel_order": "cancel_order",
    "close_paper_trade": "close_paper_trade",
    "modify_paper_sl_tp": "modify_paper_sl_tp",
    "update_config_parameter": "update_config",
    "restart_mt5_service": "restart_service",
}

_MCP_MUTATING_TOKENS: FrozenSet[str] = frozenset(
    {
        "add",
        "append",
        "apply",
        "chmod",
        "chown",
        "clear",
        "commit",
        "copy",
        "create",
        "delete",
        "drop",
        "edit",
        "execute",
        "grant",
        "insert",
        "install",
        "kill",
        "merge",
        "mkdir",
        "modify",
        "move",
        "patch",
        "post",
        "publish",
        "purge",
        "push",
        "put",
        "remove",
        "rename",
        "replace",
        "reset",
        "restart",
        "revoke",
        "run",
        "save",
        "send",
        "set",
        "start",
        "stop",
        "sync",
        "terminate",
        "touch",
        "uninstall",
        "update",
        "upload",
        "write",
    }
)

_MCP_READ_ONLY_TOKENS: FrozenSet[str] = frozenset(
    {
        "browse",
        "check",
        "count",
        "describe",
        "exists",
        "fetch",
        "find",
        "get",
        "head",
        "health",
        "info",
        "inspect",
        "list",
        "lookup",
        "ping",
        "query",
        "read",
        "scan",
        "search",
        "show",
        "stat",
        "status",
        "tail",
        "validate",
        "view",
    }
)

_SAFE_PIPE_FILTERS: FrozenSet[str] = frozenset(
    {
        "head",
        "tail",
        "grep",
        "findstr",
        "select-object",
        "select-string",
        "more",
        "less",
        "sort",
        "wc",
        "measure-object",
        "out-string",
        "find",
    }
)

_DANGEROUS_PIPE_TARGETS: FrozenSet[str] = frozenset(
    {
        "bash",
        "sh",
        "zsh",
        "powershell",
        "pwsh",
        "cmd",
        "iex",
        "invoke-expression",
        "sudo",
        "rm",
        "del",
        "python",
        "python3",
        "py",
        "node",
        "ruby",
        "perl",
        "curl",
        "wget",
        "tee",
        "set-content",
        "add-content",
        "out-file",
        "remove-item",
    }
)

_MULTI_WORD_READ_ONLY_STARTERS = (
    "git status",
    "git log",
    "git diff",
    "git branch",
    "git show",
)

_SINGLE_WORD_READ_ONLY_STARTERS: FrozenSet[str] = frozenset(
    {
        "uptime",
        "tasklist",
        "dir",
        "ls",
        "ps",
        "whoami",
        "date",
        "hostname",
        "cat",
        "type",
        "head",
        "tail",
        "get-content",
        "findstr",
        "grep",
        "wc",
    }
)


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

        # Reject mutating flags on find (-delete/-exec/-ok) and git (-o/--output/config)
        if re.search(r"(?:^|\s)-(?:delete|exec|execdir|ok|fprint|fprintf)\b", cand_lower):
            return False
        if re.search(r"\bgit\b[^\n]*(?:\s(?:--output|-o)(?:=|\s|$)|\bconfig\b)", cand_lower):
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
        "terminal_interactive_close",
        "execute_code",
        "execute_analysis_code",
        "computer_use",
        "browser",
        "propose_plan",
        "exit_plan_mode",
        "ask_question",
        "spawn_subagent",
        "delegate_task",
        "remove_file",
        "delete_file",
        "update_config_parameter",
        "restart_mt5_service",
    }
)


def is_autonomous_cron_safe_tool(name: str) -> bool:
    """Return True only for read-only / non-mutating tools safe in unattended cron runs."""
    clean = (name or "").strip().lower()
    if not clean:
        return False
    return not (
        clean in AUTONOMOUS_CRON_BLOCKED_TOOLS
        or clean in FILE_WRITE_TOOLS
        or clean in MUTATING_ACTIONS_MAP
        or is_broker_write_tool(clean)
        or is_mutating_mcp_tool(clean)
    )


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
        "update_config_parameter",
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
        "delegate_task",
        "spawn_subagent",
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
        "simulate_price_shock",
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
        "restart_mt5_service",
        "restart_service",
        "update_config",
        "process_manage",
    }:
        return ToolCapability.ADMIN_CONTROL

    if clean in {"create_skill", "skill_manage"}:
        return ToolCapability.ADMIN_CONTROL

    if clean == "computer_use" or ("screenshot" in clean and not clean.startswith("capture_")):
        return ToolCapability.CUA_INPUT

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

    if clean in _PURE_COMPUTE_TOOL_NAMES or any(
        tok in clean for tok in ("calculate", "simulate", "compute", "counterfactual", "replay")
    ):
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
