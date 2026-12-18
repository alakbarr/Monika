# ==============================================================================
# File: analysis/tools/tool_catalog.py
# ==============================================================================

"""Single-source-of-truth ToolCatalog backing ToolRegistry, UnifiedToolRegistry, and ProgressiveToolRegistry."""

from __future__ import annotations

import threading
from typing import Any, Callable, Dict, List, Set, Type


TRADING_TOOLSET: Set[str] = {
    "get_price_history",
    "get_market_quote",
    "get_economic_calendar",
    "get_technical_indicators",
    "get_atr",
    "get_daily_range_context",
    "get_optimal_intraday_levels",
    "get_smc_zones",
    "get_sr_zones",
    "get_liquidity_zones",
    "get_fvg_zones",
    "get_order_blocks",
    "get_structure_breaks",
    "get_swing_points",
    "get_fibonacci_levels",
    "get_market_regime",
    "get_volatility_regime",
    "get_price_momentum",
    "get_verified_market_snapshot",
    "get_comprehensive_asset_brief",
    "get_open_positions",
    "get_pending_orders",
    "get_account_info",
    "get_spread_snapshot",
    "get_swap_rates",
    "get_slippage_summary",
    "get_trade_history",
    "get_mt5_deal_history",
    "get_mt5_order_history",
    "get_mt5_broker_logs",
    "get_mt5_terminal_info",
    "get_broker_expenses_summary",
    "get_portfolio_exposure",
    "calculate_position_size",
    "calculate_margin",
    "propose_action",
    "get_risk_state",
    "get_interest_rates",
    "get_treasury_yields",
    "get_bond_yield_spreads",
    "get_central_bank_expectations",
    "get_dxy",
    "get_vix",
    "get_fear_greed_index",
    "get_retail_sentiment",
    "get_forex_sentiment",
    "get_fxssi_sentiment",
    "get_structured_sentiment",
    "get_news_digest",
    "get_news_items",
    "get_cot_report",
    "get_precomputed_cot_signals",
    "get_prediction_market_odds",
    "submit_asset_analysis",
    "submit_fundamental_brief",
    "get_macro_rates",
    "get_macro_sentiment",
    "get_macro_events",
    "get_crypto_context",
    "get_portfolio_state",
    "get_market_context",
    "get_price_data",
    "get_institutional_data",
    "get_technical_analysis",
}

DEVELOPER_TOOLSET: Set[str] = {
    "execute_code",
    "save_script",
    "list_saved_scripts",
    "run_saved_script",
    "terminal",
    "terminal_interactive_open",
    "terminal_interactive_read",
    "terminal_interactive_send",
    "terminal_interactive_signal",
    "terminal_interactive_close",
    "process_manage",
    "read_file",
    "write_file",
    "patch",
    "apply_file_patch",
    "search_files",
    "lsp_query",
    "present_deliverables",
    "manage_todo",
    "manage_kanban_board",
    "create_board_task",
    "claim_board_task",
    "complete_board_task",
    "list_board_tasks",
    "enter_plan_mode",
    "exit_plan_mode",
    "propose_plan",
    "retrieve_spilled_context",
}

RESEARCH_TOOLSET: Set[str] = {
    "web_search",
    "read_url",
    "web_fetch",
    "search_academic",
    "chart_vision_analyze",
    "capture_mt5_chart_screenshot",
    "inspect_user_chart",
    "manage_chart_drawings",
    "capture_terminal_screenshot",
    "browser",
    "browser_session_navigate",
    "browser_session_snapshot",
    "browser_session_click",
    "browser_session_type",
    "browser_session_close",
    "skills_list",
    "skill_view",
    "create_skill",
    "skill_manage",
    "bind_skill_to_agents",
    "clarify_with_user",
    "retrieve_spilled_context",
    "search_historical_memories",
}

BROKER_MUTATION_TOOLSET: Set[str] = {
    "set_trailing_stop",
    "close_positions_batch",
}

TOOLSETS: Dict[str, Set[str]] = {
    "TRADING": TRADING_TOOLSET,
    "DEVELOPER": DEVELOPER_TOOLSET,
    "RESEARCH": RESEARCH_TOOLSET,
    "BROKER_MUTATION": BROKER_MUTATION_TOOLSET,
}

DEFAULT_CATEGORY_MAP: Dict[str, List[str]] = {
    "MACRO": [
        "get_market_session",
        "get_fundamental_brief",
        "get_economic_calendar",
        "get_weekly_macro_summary",
        "get_vix",
        "get_cot_report",
        "get_bond_yield_spreads",
        "get_dxy",
        "get_interest_rates",
        "get_treasury_yields",
        "get_fedwatch_probabilities",
        "get_eia_oil_inventory",
        "diff_central_bank_documents",
    ],
    "TECHNICAL": [
        "get_price_history",
        "get_technical_indicators",
        "get_comprehensive_asset_brief",
        "get_multi_timeframe_summary",
        "get_atr",
        "get_swing_points",
        "get_structure_breaks",
        "get_smc_zones",
        "get_fibonacci_levels",
        "get_daily_range_context",
        "get_optimal_intraday_levels",
        "get_chart",
        "inspect_user_chart",
        "manage_chart_drawings",
        "get_market_quote",
        "get_timesfm_forecast",
        "get_market_regime",
        "get_volatility_regime",
    ],
    "SENTIMENT": [
        "get_news_items",
        "get_news_digest",
        "get_fear_greed_index",
        "get_funding_rate",
        "get_stablecoin_liquidity",
        "get_retail_sentiment",
        "get_forex_sentiment",
        "get_fxssi_sentiment",
        "get_structured_sentiment",
    ],
    "EXECUTION": ["propose_action", "get_spread_snapshot", "get_active_triggers", "get_swap_rates"],
    "POSITION": [
        "get_open_positions",
        "get_account_info",
        "get_trade_history",
        "get_trade_details",
        "get_paper_trading_performance",
        "get_risk_state",
        "get_asset_analysis",
        "get_edge_tracker_status",
        "get_market_correlations",
        "get_portfolio_exposure",
        "get_debate_statistics",
        "get_rejection_history",
        "run_trade_counterfactual",
        "run_monte_carlo_simulation",
        "audit_mt5_execution_quality",
        "run_behavioral_discipline_audit",
        "evaluate_prop_firm_readiness",
        "scan_watchlist_setups",
    ],
    "KNOWLEDGE": ["skills_list", "skill_view", "create_skill", "bind_skill_to_agents", "get_market_chronicle"],
    "MEMORY": ["skills_list", "skill_view", "create_skill", "bind_skill_to_agents", "get_market_chronicle"],
    "CORE": [
        "search_tools",
        "tool_search",
        "describe_tool",
        "load_tool_category",
        "get_market_quote",
        "calculate_position_size",
    ],
    "CODING": ["execute_code", "apply_file_patch", "patch", "lsp_query", "save_script", "run_saved_script"],
    "SHELL": [
        "terminal",
        "process_manage",
        "terminal_interactive_open",
        "terminal_interactive_send",
        "terminal_interactive_read",
        "terminal_interactive_signal",
        "terminal_interactive_close",
    ],
    "FILESYSTEM": ["read_file", "write_file", "patch", "search_files"],
    "CUA": ["computer_use"],
    "BROWSER": [
        "browser",
        "browser_session_navigate",
        "browser_session_snapshot",
        "browser_session_click",
        "browser_session_type",
        "browser_session_close",
    ],
    "WEB": ["web_search", "read_url"],
    "MULTI_AGENT": [
        "delegate_task",
        "get_agent_organization_status",
        "get_executive_briefing",
        "dispatch_agent_directive",
        "orchestrate_agent_swarm",
        "broadcast_agent_directive",
        "evaluate_and_give_feedback",
        "control_agent_group",
    ],
    "INTERACTIVE": ["clarify_with_user"],
    "TASK_MANAGEMENT": ["manage_cron", "todo_write"],
    "MISSIONS": [
        "start_autonomous_mission",
        "get_mission_status",
        "list_missions",
        "steer_mission",
        "pause_mission",
        "resume_mission",
        "extend_mission_budget",
        "cancel_mission",
    ],
    "STRATEGY_LAB": [
        "inspect_historical_data_coverage",
        "sync_historical_data_for_backtest",
        "list_strategy_indicators",
        "list_custom_strategies",
        "create_or_update_custom_strategy",
        "run_custom_strategy_backtest",
        "evaluate_strategy_portfolio",
        "audit_candidate_on_sealed_holdout",
        "list_strategy_profiles",
        "create_custom_strategy_profile",
        "propose_activate_strategy_profile",
        "rollback_strategy_profile",
    ],
    "MCP": [],
}

COMMON_TOOL_ALIASES: Dict[str, str] = {
    "submit_fundamental": "submit_fundamental_brief",
    "submit_fundamental_analysis": "submit_fundamental_brief",
    "submit_fundamental_brief_schema": "submit_fundamental_brief",
    "submit_asset": "submit_asset_analysis",
    "submit_trade_analysis": "submit_asset_analysis",
    "submit_asset_analysis_schema": "submit_asset_analysis",
    "get_account_balance": "get_account_info",
    "get_market_data": "get_price_history",
    "fetch_market_data": "get_price_history",
    "calculate_technical_indicators": "get_technical_indicators",
    "get_smc_levels": "get_smc_zones",
    "search_web": "web_search",
    "google_search": "web_search",
    "academic_search": "search_academic",
    "arxiv_search": "search_academic",
    "fetch_url": "read_url",
    "url_reader": "read_url",
    "web_fetch": "read_url",
    "save_intelligence": "save_market_intelligence",
    "save_intel": "save_market_intelligence",
    "archive_intel": "archive_market_intelligence",
    "delegate_specialist": "delegate_specialist_analysis",
    "todo": "todo_write",
    "schedule_cron_job": "manage_cron",
    "cron_manage": "manage_cron",
    "propose_trade": "propose_action",
}

UNIFIED_ONLY_COMPAT_ALIASES: Dict[str, str] = {
    "skills_list_tool": "skills_list",
    "skill_view_tool": "skill_view",
    "search_skills": "skills_list",
    "invoke_skill": "skill_view",
    "ask_clarification": "clarify_with_user",
    "clarify": "clarify_with_user",
    "browse_web_page": "browser",
    "describe_image": "chart_vision_analyze",
    "inspect_chart_image": "chart_vision_analyze",
    "search_academic_papers": "search_academic",
    "summarize_document": "read_url",
    "execute_python_code": "execute_code",
    "execute_analysis_code": "execute_code",
    "handle_terminal": "terminal",
    "run_terminal_command": "terminal",
    "patch_file": "patch",
    "apply_patch": "apply_file_patch",
    "list_directory": "search_files",
    "grep_search": "search_files",
    "search_code": "search_files",
    "plan_enter": "enter_plan_mode",
    "update_kanban_board": "manage_kanban_board",
    "fetch_economic_calendar": "get_economic_calendar",
    "modify_position": "propose_action",
    "modify_positions": "propose_action",
    "close_position": "close_positions_batch",
    "close_positions": "close_positions_batch",
}

EXECUTOR_ONLY_TOOL_ALIASES: Dict[str, str] = {
    "get_economic_calendars": "get_economic_calendar",
    "get_calendar": "get_economic_calendar",
    "get_open_position": "get_open_positions",
    "get_positions": "get_open_positions",
    "get_treasury_yield": "get_treasury_yields",
    "get_interest_rate": "get_interest_rates",
    "get_technical_indicator": "get_technical_indicators",
    "get_market_sessions": "get_market_session",
    "get_precomputed_cot_signal": "get_precomputed_cot_signals",
    "get_cot_signals": "get_precomputed_cot_signals",
    "cot_signals": "get_precomputed_cot_signals",
    "precomputed_cot": "get_precomputed_cot_signals",
    "surprise_summary": "get_surprise_summary",
    "economic_surprise_summary": "get_surprise_summary",
    "get_economic_surprise_summary": "get_surprise_summary",
    "get_news_item": "get_news_items",
    "get_news": "get_news_digest",
    "list_intelligence": "list_active_intelligence",
    "list_intel": "list_active_intelligence",
    "get_quote": "get_market_quote",
    "market_quote": "get_market_quote",
    "fetch_quote": "get_market_quote",
    "quote": "get_market_quote",
    "analytical_query": "run_analytical_query",
    "query_analytics": "run_analytical_query",
    "get_inducement": "get_inducements",
    "inducements": "get_inducements",
    "get_breaker_block": "get_breaker_blocks",
    "breaker_blocks": "get_breaker_blocks",
    "get_equal_highs": "get_equal_highs_lows",
    "get_equal_lows": "get_equal_highs_lows",
    "equal_highs_lows": "get_equal_highs_lows",
    "judas_swing": "get_judas_swing",
    "wick_fvg": "get_wick_to_wick_fvg",
    "wick_to_wick_fvg": "get_wick_to_wick_fvg",
    "manage_todo": "todo_write",
    "tool_search": "search_tools",
    "get_conversation_history": "session_search",
    "conversation_history": "session_search",
    "close_positions": "close_position",
    "modify_positions": "modify_position",
}


def build_compat_tool_aliases() -> Dict[str, str]:
    """Return canonical UnifiedToolRegistry compatibility aliases derived from SSOT."""
    return {**COMMON_TOOL_ALIASES, **UNIFIED_ONLY_COMPAT_ALIASES}


def build_executor_tool_aliases() -> Dict[str, str]:
    """Return canonical ToolExecutor normalization aliases derived from SSOT."""
    return {**COMMON_TOOL_ALIASES, **EXECUTOR_ONLY_TOOL_ALIASES}


class ToolCatalog:
    """Shared thread-safe metadata store projected by ToolRegistry, UnifiedToolRegistry, and ProgressiveToolRegistry."""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.definitions: Dict[str, Any] = {}
        self.toolsets: Dict[str, Set[str]] = {}
        self.handlers: Dict[str, Any] = {}
        self.handler_classes: Dict[str, Type[Any]] = {}
        self.legacy_aliases: Dict[str, str] = {}
        self.categories: Dict[str, List[str]] = {}
        self.entries: Dict[str, Any] = {}
        self.unified_aliases: Dict[str, str] = {}
        self.post_domain_hooks: List[Callable[[], Any]] = []
        self.schema_version: int = 0
        self.schema_cache: Dict[tuple[Any, ...], List[Dict[str, Any]]] = {}

    def invalidate_schema_cache(self) -> None:
        """Clear cached serialized schemas on registration or removal."""
        with self.lock:
            self.schema_version += 1
            self.schema_cache.clear()

    def register_post_domain_hook(self, hook: Callable[[], Any]) -> None:
        """Register an idempotent post-domain tool registration callback."""
        with self.lock:
            if hook not in self.post_domain_hooks:
                self.post_domain_hooks.append(hook)

    def run_post_domain_hooks(self) -> None:
        """Execute registered post-domain initialization callbacks safely outside lock."""
        with self.lock:
            hooks = list(self.post_domain_hooks)
        for hook in hooks:
            hook()


default_tool_catalog: ToolCatalog = ToolCatalog()

__all__ = [
    "BROKER_MUTATION_TOOLSET",
    "COMMON_TOOL_ALIASES",
    "DEFAULT_CATEGORY_MAP",
    "DEVELOPER_TOOLSET",
    "EXECUTOR_ONLY_TOOL_ALIASES",
    "RESEARCH_TOOLSET",
    "TOOLSETS",
    "TRADING_TOOLSET",
    "ToolCatalog",
    "UNIFIED_ONLY_COMPAT_ALIASES",
    "build_compat_tool_aliases",
    "build_executor_tool_aliases",
    "default_tool_catalog",
]
