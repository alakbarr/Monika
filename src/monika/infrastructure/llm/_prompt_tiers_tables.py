# ==============================================================================
# Package: monika.infrastructure.llm
# File: _prompt_tiers_tables.py
# ==============================================================================

"""Declarative tier limits, regex patterns, and role priority tables for prompt_tiers."""

from __future__ import annotations

import re
from typing import Dict, Tuple

_COMPACT_CHAR_LIMIT = 10000  # ~2,500-3,200 tokens (P1.1 compact upper ceiling)
_STANDARD_CHAR_LIMIT = 36000  # ~9,000 tokens (P1.1 standard upper ceiling)
_COMPACT_PARAM_TAG_RE = re.compile(
    r"(?:^|[:/\-_])(0\.5b|1b|1\.5b|2b|3b|4b|7b|8b|9b|12b|13b|14b|20b|22b|24b|27b|30b|32b|tiny|micro|nano)(?:$|[:/\-_])",
    re.IGNORECASE,
)
_COMPACT_VARIANT_RE = re.compile(
    r"(?:^|[:/\-_])(flash|haiku|mini|lite|small|fast)(?:$|[:/\-_.0-9])",
    re.IGNORECASE,
)
_STRICT_EIGHT_TOOL_TAG_RE = re.compile(
    r"(?:^|[:/\-_])(0\.5b|1b|1\.5b|2b|3b|4b|7b|8b|9b|12b|13b|14b|tiny|micro|nano)(?:$|[:/\-_])",
    re.IGNORECASE,
)
_FULL_FRONTIER_MODEL_TAGS: Tuple[str, ...] = (
    "opus",
    "pro",
    "sonnet",
    "gpt-5",
    "gpt-6",
    "gpt-4o",
    "o1",
    "o3",
    "reasoner",
    "r1",
    "gemini-4-argon",
    "gemini-4-carbon",
    "gemini-4-neon",
)
_GENERAL_ESSENTIAL_PREFIXES: Tuple[str, ...] = (
    "load_tool_category",
    "retrieve_spilled_context",
    "execute_analysis_code",
    "inspect_workspace",
    "read_file",
    "write_file",
    "apply_file_patch",
    "edit_file",
    "run_terminal_command",
    "terminal",
    "search_",
    "web_search",
    "fetch_url",
)
_TRADING_ESSENTIAL_PREFIXES: Tuple[str, ...] = (
    "retrieve_spilled_context",
    "submit_",
    "calculate_position_size",
    "validate_trade_risk",
    "get_asset_bundle",
    "get_macro_rates",
    "get_price_history",
)
_ESSENTIAL_TOOL_PREFIXES: Tuple[str, ...] = _GENERAL_ESSENTIAL_PREFIXES + _TRADING_ESSENTIAL_PREFIXES

_ROLE_DOMAIN_PRIORITY_TOOLS: Dict[str, Tuple[str, ...]] = {
    "coding": (
        "read_file",
        "apply_file_patch",
        "write_file",
        "search_files",
        "terminal",
        "search_tools",
        "describe_tool",
        "invoke_deferred_tool",
        "execute_code",
        "lsp_query",
        "present_deliverables",
        "enter_plan_mode",
        "inspect_workspace",
    ),
    "devops": (
        "read_file",
        "terminal",
        "apply_file_patch",
        "write_file",
        "search_files",
        "search_tools",
        "describe_tool",
        "invoke_deferred_tool",
        "read_system_logs",
        "process_manage",
        "inspect_workspace",
    ),
    "research": (
        "web_search",
        "read_url",
        "browser",
        "search_academic",
        "read_file",
        "search_tools",
        "describe_tool",
        "invoke_deferred_tool",
        "retrieve_spilled_context",
        "search_historical_memories",
        "get_fundamental_brief",
        "get_macro_rates",
    ),
    "os_cua": (
        "computer_use",
        "terminal",
        "browser",
        "read_url",
        "read_file",
        "search_tools",
        "describe_tool",
        "invoke_deferred_tool",
        "capture_terminal_screenshot",
        "process_manage",
        "write_file",
        "inspect_workspace",
    ),
    "trading": (
        "submit_asset_analysis",
        "submit_fundamental_brief",
        "calculate_position_size",
        "get_market_context",
        "get_price_data",
        "get_institutional_data",
        "get_macro_rates",
        "get_macro_sentiment",
        "get_macro_events",
        "web_search",
        "load_tool_category",
        "search_tools",
        "invoke_deferred_tool",
        "retrieve_spilled_context",
        "get_price_history",
        "get_technical_indicators",
        "get_smc_zones",
    ),
    "general": (
        "web_search",
        "read_url",
        "read_file",
        "search_tools",
        "describe_tool",
        "invoke_deferred_tool",
        "retrieve_spilled_context",
        "get_system_health",
        "present_deliverables",
        "apply_file_patch",
        "write_file",
        "search_files",
        "execute_code",
    ),
    "chat": (
        "web_search",
        "read_url",
        "read_file",
        "search_tools",
        "describe_tool",
        "invoke_deferred_tool",
        "retrieve_spilled_context",
        "get_system_health",
        "present_deliverables",
        "get_market_quote",
        "get_account_info",
    ),
    "subagent": (
        "read_file",
        "search_files",
        "apply_file_patch",
        "write_file",
        "terminal",
        "web_search",
        "read_url",
        "search_tools",
        "load_tool_category",
        "describe_tool",
        "present_deliverables",
    ),
}

_MUST_KEEP_SECTION_HEADERS: Tuple[str, ...] = (
    "=== ROLE DIRECTIVE ===",
    "=== SSoT RISK",
    "=== SSoT EXECUTION INVARIANTS",
    "=== NEGATIVE CONSTRAINTS ===",
    "=== OUTPUT CONTRACT ===",
    "=== COMPACT EXECUTION SCAFFOLD",
    "=== PRE-ANSWER 3-POINT SELF-CHECK ===",
    "MONIKA TRADING CONSTITUTION",
)
_CRITICAL_LINE_RE = re.compile(
    r"(^###\s*PHASE\s+\d|riskgate|calculate_position_size|execute_analysis_code|outputverifier|read_file|fail[- ]closed|"
    r"submit_fundamental_brief|submit_asset_analysis|adopted_bracket|LONG_OPTION_A|SHORT_OPTION_B|zero-arithmetic|"
    r"role directive|constitution|schema|json|stop[- ]condition|mandatory|never\b|must\b|prohibit|r:r)",
    re.IGNORECASE,
)
_SECTION_HEADER_RE = re.compile(
    r"^(?:===\s+.+?\s*===|#{1,3}\s+\S.*|\[[A-Z0-9_ -]{3,}\](?:\s*:)?)$",
    re.MULTILINE,
)
_P0_SECTION_RE = re.compile(
    r"(?:role\s*directive|constitution|ssot\s*risk|ssot\s*execution|negative\s*constraints|"
    r"output\s*contract|compact\s*execution\s*scaffold|pre-answer|self[- ]check|\[MUST_KEEP\]|"
    r"fail[- ]closed|riskgate|schema|structured\s+response)",
    re.IGNORECASE,
)
_P1_SECTION_RE = re.compile(
    r"(?:workflow|verification|phase\s+\d|tool\s+usage|capabilities|execution|deliverable|invariant|rules?)",
    re.IGNORECASE,
)
_P3_SECTION_RE = re.compile(
    r"(?:example|examples|sample|few[- ]shot|verbose|historical|chronicle|filler|changelog|appendix)",
    re.IGNORECASE,
)
