"""Canonical ToolCategory, ToolCapability, and safety constant primitives for tool classification."""

from __future__ import annotations

from enum import Enum
from typing import Any, Callable, Dict, FrozenSet, Iterable, Optional, Tuple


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
    MCP = "MCP"
    MISSIONS = "MISSIONS"
    STRATEGY_LAB = "STRATEGY_LAB"
    GENERAL = "GENERAL"


TOOL_CATEGORY_ALIASES: Dict[str, str] = {
    "DEVELOPMENT": ToolCategory.CODING.value,
    "COMPUTATION": ToolCategory.CODING.value,
    "BENCHMARK": ToolCategory.CODING.value,
    "SYSTEM": ToolCategory.SHELL.value,
    "SYSTEM_AUTOMATION": ToolCategory.CUA.value,
    "RESEARCH": ToolCategory.WEB.value,
    "MARKET_ANALYSIS": ToolCategory.TECHNICAL.value,
    "MARKET_DATA": ToolCategory.TECHNICAL.value,
    "ANALYSIS": ToolCategory.TECHNICAL.value,
    "TRADING_HOURS": ToolCategory.TECHNICAL.value,
    "SMC": ToolCategory.TECHNICAL.value,
    "QUANT": ToolCategory.TECHNICAL.value,
    "SCREENING": ToolCategory.TECHNICAL.value,
    "NEWS": ToolCategory.SENTIMENT.value,
    "RISK": ToolCategory.POSITION.value,
    "INTEL": ToolCategory.POSITION.value,
    "REPORTING": ToolCategory.POSITION.value,
    "TRADE_INTEL": ToolCategory.POSITION.value,
    "ANALYTICS": ToolCategory.POSITION.value,
    "DATABASE": ToolCategory.POSITION.value,
    "KNOWLEDGE": ToolCategory.MEMORY.value,
    "TRADING": ToolCategory.EXECUTION.value,
    "GEOPOLITICAL": ToolCategory.MACRO.value,
    "DATA_SHOCK": ToolCategory.MACRO.value,
    "MT5_TOOLKIT": ToolCategory.POSITION.value,
    "PURE_COMPUTE": ToolCategory.TECHNICAL.value,
}

# Core harness discovery, planning, telemetry, deliverable, and submission tools accessible to any role with CORE.
CORE_META_TOOLS: FrozenSet[str] = frozenset(
    {
        "tool_search",
        "search_tools",
        "describe_tool",
        "load_tool_category",
        "invoke_deferred_tool",
        "retrieve_spilled_context",
        "todo_write",
        "manage_todo",
        "present_deliverables",
        "ask_question",
        "clarify",
        "clarify_with_user",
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
        "session_search",
        "get_recent_activity",
        "get_recent_system_messages",
        "list_operator_commands",
        "get_latency_breakdown",
        "skills_list",
        "skill_view",
        "inspect_monika_runtime",
        "search_system_docs",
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


def unwrap_deferred_tool_call(
    tool_name: str,
    arguments: Any = None,
    *,
    alias_resolver: Optional[Callable[[str], Optional[str]]] = None,
) -> Tuple[str, Dict[str, Any]]:
    """Unwrap `invoke_deferred_tool` payloads to canonical `(target_name, target_args)` once."""
    clean_name = (tool_name or "").strip()
    args_map: Dict[str, Any] = dict(arguments) if isinstance(arguments, dict) else {}
    if clean_name.lower() != "invoke_deferred_tool":
        resolved = alias_resolver(clean_name) if alias_resolver is not None and clean_name else None
        return (resolved or clean_name), args_map

    target_name = str(args_map.get("tool_name") or "").strip()
    if not target_name:
        return clean_name, {}
    if alias_resolver is not None:
        target_name = alias_resolver(target_name) or target_name
    if target_name.strip().lower() == "invoke_deferred_tool":
        return "invoke_deferred_tool", {}
    raw_target_args = args_map.get("arguments")
    target_args = dict(raw_target_args) if isinstance(raw_target_args, dict) else {}
    return target_name, target_args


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
        "modify_sl_tp",
        "bulk_breakeven",
        "secure_positions",
        "close_paper_trade",
        "modify_paper_sl_tp",
        "update_config_parameter",
        "switch_agent_model",
        "register_ai_model",
        "remove_ai_model",
        "manage_ai_provider",
        "restart_mt5_service",
    }
)

HITL_TOOL_EXECUTION_ALLOWLIST: FrozenSet[str] = frozenset(
    {
        "terminal_interactive_open",
        "terminal_interactive_send",
        "terminal_interactive_signal",
        "terminal_interactive_close",
        "browser_session_click",
        "browser_session_type",
        "process_manage",
        "save_script",
        "create_skill",
        "bind_skill_to_agents",
        "backup_database",
        "manage_cron",
        "schedule_cron_job",
        "update_config_parameter",
        "switch_agent_model",
        "register_ai_model",
        "remove_ai_model",
        "manage_ai_provider",
        "restart_mt5_service",
        "skill_manage",
        "run_system_doctor_check",
        "monika_api",
        "manage_custom_indicator",
        "create_indicator_alert",
        "schedule_event_rule",
    }
)


def classify_extended_hitl_tool(
    tool_name: str,
    arguments: Optional[Dict[str, Any]] = None,
) -> Tuple[Optional[str], Optional[str]]:
    """Classify extended stateful/mutating tools requiring HITL operator confirmation."""
    clean = (tool_name or "").strip().lower()
    args = arguments if isinstance(arguments, dict) else {}
    if clean in (
        "terminal_interactive_open",
        "terminal_interactive_send",
        "terminal_interactive_signal",
        "terminal_interactive_close",
    ):
        return "hitl_tool_execution", f"Interactive PTY action '{clean}'"
    if clean in ("browser_session_click", "browser_session_type"):
        return "hitl_tool_execution", f"Mutating browser session action '{clean}'"
    if clean == "process_manage":
        act = str(args.get("action") or "").strip().lower()
        if act in ("kill", "terminate", "stop"):
            return "hitl_tool_execution", f"Process management mutation '{act}'"
        return None, None
    if clean in (
        "save_script",
        "create_skill",
        "bind_skill_to_agents",
        "backup_database",
        "restart_mt5_service",
        "update_config_parameter",
        "switch_agent_model",
        "register_ai_model",
        "remove_ai_model",
        "manage_ai_provider",
    ):
        return "hitl_tool_execution", f"Protected admin/workspace action '{clean}'"
    if clean == "skill_manage":
        act = str(args.get("action") or "").strip().lower()
        if act in ("create", "edit", "patch", "delete", "write_file", "remove_file", "remove"):
            return "hitl_tool_execution", f"Skill workspace mutation '{act}'"
        return None, None
    if clean == "run_system_doctor_check":
        raw_live = args.get("live_probes")
        is_live = raw_live.strip().lower() in ("true", "1", "yes") if isinstance(raw_live, str) else bool(raw_live)
        if is_live:
            return "hitl_tool_execution", "Live broker/network diagnostics probe requested (live_probes=true)"
        return None, None
    if clean in ("manage_cron", "schedule_cron_job"):
        act = str(args.get("action") or "").strip().lower()
        if act in ("add", "remove", "clear"):
            return "hitl_tool_execution", f"Cron schedule mutation '{act}'"
        return None, None
    if clean == "monika_api":
        act = str(args.get("action") or "call").strip().lower()
        method = str(args.get("method") or "GET").strip().upper()
        if act != "discover" and method != "GET":
            return "hitl_tool_execution", f"Mutating monika_api call '{method} {args.get('path', '')}'"
        return None, None
    if clean == "manage_custom_indicator":
        act = str(args.get("action") or "").strip().lower()
        if act in ("create", "update", "delete"):
            return "hitl_tool_execution", f"Custom indicator mutation '{act}'"
        return None, None
    if clean == "create_indicator_alert":
        act = str(args.get("action_on_trigger") or "notify_only").strip().lower()
        preplanned = args.get("preplanned_order")
        has_preplanned = (isinstance(preplanned, dict) and len(preplanned) > 0) or (
            isinstance(preplanned, str) and len(preplanned.strip()) > 0
        )
        if act == "preplanned_order" or has_preplanned:
            return "hitl_tool_execution", "Indicator alert armed with preplanned order execution"
        return None, None
    if clean == "schedule_event_rule":
        act = str(args.get("action_on_trigger") or "block_new_entries").strip().lower()
        if act in ("block_new_entries", "tighten_sl_to_be", "close_exposed"):
            return "hitl_tool_execution", f"Event protection rule action '{act}'"
        return None, None
    return None, None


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
        "web_search",
        "read_url",
        "search_academic",
        "web_fetch",
        "search_social_sentiment",
        "inspect_ai_catalog",
        "get_agent_organization_status",
        "get_executive_briefing",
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
        "inspect_ai_catalog",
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


def format_scoped_tool_call(tool_name: str, tool_args: Optional[Dict[str, Any]] = None) -> str:
    """Attach canonical symbol/table + timeframe scope to a tool call key when present."""
    base = (tool_name or "").strip().lower()
    if not isinstance(tool_args, dict) or not tool_args:
        return base
    target = ""
    for key in ("symbol", "pair", "ticker", "asset", "table_name"):
        val = tool_args.get(key)
        if isinstance(val, str) and val.strip():
            target = val.strip().upper()
            break
    if not target:
        return base
    tf = ""
    for tf_key in ("timeframe", "tf"):
        tf_val = tool_args.get(tf_key)
        if isinstance(tf_val, str) and tf_val.strip():
            tf = tf_val.strip().upper()
            break
    return f"{base}::{target}:{tf}" if tf else f"{base}::{target}"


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

FILE_WRITE_EXTRA_TOOLS: FrozenSet[str] = frozenset({"delete_file", "append_file", "save_file", "remove_file"})

CONCURRENCY_MUTATING_PREFIXES: Tuple[str, ...] = (
    "execute_order",
    "modify_position",
    "close_position",
    "patch_",
    "patch",
    "write_",
    "write",
    "run_terminal",
    "terminal",
    "submit_",
    "submit",
    "create_",
    "update_",
    "delete_",
    "execute_market_order",
    "execute_order_guard",
    "propose_action",
)

DATABASE_SERIALIZED_TOOLS: FrozenSet[str] = frozenset(
    {
        "get_cot_report",
        "get_forex_sentiment",
        "get_funding_rate",
        "get_stablecoin_liquidity",
        "get_dxy",
        "get_vix",
        "get_treasury_yields",
        "get_bond_yield_spreads",
        "get_economic_calendar",
        "get_economic_surprise",
        "get_interest_rates",
        "get_precomputed_cot_signals",
        "get_surprise_summary",
        "get_retail_sentiment",
        "get_fxssi_sentiment",
        "get_fear_greed_index",
        "get_eia_oil_inventory",
        "get_fedwatch_probabilities",
        "get_central_bank_expectations",
        "get_price_history",
        "get_indicator_snapshot",
        "get_open_positions",
        "get_trade_history",
        "get_active_triggers",
        "get_system_health",
        "get_fundamental_brief",
        "get_smc_zones",
        "get_structure_breaks",
        "get_order_blocks",
        "get_liquidity_pools",
        "get_fair_value_gaps",
        "get_swing_points",
        "get_atr",
        "get_fibonacci_levels",
        "get_mt5_bars",
        "get_macro_bias_score",
        "get_daily_range_context",
        "get_volatility_regime",
        "get_sr_zones",
    }
)

STANDALONE_CONCURRENCY_SAFE_TOOLS: FrozenSet[str] = frozenset(
    {"get_market_quote", "calculate_position_size", "web_search", "scrape_url"}
)

CONCURRENCY_SAFE_READ_PREFIXES: Tuple[str, ...] = (
    "read_",
    "search_",
    "calculate_",
    "retrieve_",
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
    "switch_agent_model": "switch_agent_model",
    "register_ai_model": "register_ai_model",
    "remove_ai_model": "remove_ai_model",
    "manage_ai_provider": "manage_ai_provider",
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
