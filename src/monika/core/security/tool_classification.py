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


from monika.core.security._tool_safety_predicates import (
    AUTONOMOUS_CRON_BLOCKED_TOOLS as AUTONOMOUS_CRON_BLOCKED_TOOLS,
    _ERROR_STATUS_VALUES as _ERROR_STATUS_VALUES,
    _EXTERNAL_MCP_HARD_DENY_EXACT as _EXTERNAL_MCP_HARD_DENY_EXACT,
    _EXTERNAL_MCP_HOST_INTERNAL_TOOLS as _EXTERNAL_MCP_HOST_INTERNAL_TOOLS,
    _NON_ERROR_WITH_TEXT_STATUSES as _NON_ERROR_WITH_TEXT_STATUSES,
    _PURE_COMPUTE_TOOL_NAMES as _PURE_COMPUTE_TOOL_NAMES,
    _READ_TOOL_PREFIXES as _READ_TOOL_PREFIXES,
    is_autonomous_cron_safe_tool as is_autonomous_cron_safe_tool,
    is_external_mcp_safe as is_external_mcp_safe,
    is_mutating_mcp_tool as is_mutating_mcp_tool,
    is_safe_read_only_terminal as is_safe_read_only_terminal,
    is_tool_error_payload as is_tool_error_payload,
    resolve_tool_capability as resolve_tool_capability,
)
