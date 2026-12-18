# ==============================================================================
# Package: monika.application.agent.routing
# File: capability_packs.py
# ==============================================================================

"""Single-Source-of-Truth (SSOT) CapabilityPackRegistry for Monika chat & harness routing.

Every tool listed inside ``CAPABILITY_PACKS`` MUST resolve to a real tool registered
in ``OPERATOR_INTERACTIVE_TOOLS`` or ``unified_tool_registry`` (zero ghost tools).
Split-brain aliases (``search_tools``/``tool_search``, ``todo_write``/``manage_todo``,
``read_url``/``web_fetch``, ``manage_cron``/``schedule_cron_job``,
``clarify_with_user``/``ask_question``) canonicalize deterministically here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Tuple

# Canonical interactive-surface names matched cleanly by ToolExecutor and ChatToolRouter.
CANONICAL_TOOL_ALIASES: Dict[str, str] = {
    "tool_search": "search_tools",
    "search_tools": "search_tools",
    "manage_todo": "todo_write",
    "todo_write": "todo_write",
    "web_fetch": "read_url",
    "read_url": "read_url",
    "schedule_cron_job": "manage_cron",
    "manage_cron": "manage_cron",
    "ask_question": "clarify_with_user",
    "clarify_with_user": "clarify_with_user",
    "execute_analysis_code": "execute_code",
    "patch": "apply_file_patch",
}


@dataclass(frozen=True)
class CapabilityPack:
    """Declarative grouping of verified domain tools exposed to Stage-1 Decision routing."""

    pack_id: str
    domain: str
    description: str
    tools: Tuple[str, ...]
    admin_only: bool = False


CAPABILITY_PACKS: Tuple[CapabilityPack, ...] = (
    CapabilityPack(
        pack_id="macro_and_calendar",
        domain="trading",
        description=(
            "Economic calendar (NFP, CPI, PCE, GDP, FOMC), FedWatch probabilities, central bank expectations, "
            "interest rates, DXY, Treasury yields/auctions, ECB QT, carry trades, commodity spreads, macro bias/chronicle, "
            "COT institutional positioning, EIA oil, PMI trends, Fed liquidity stress, central bank redlines, and pre-news shield"
        ),
        tools=(
            "get_economic_calendar",
            "get_macro_events",
            "get_earnings_calendar",
            "get_fedwatch_probabilities",
            "get_central_bank_expectations",
            "get_interest_rates",
            "get_treasury_yields",
            "get_treasury_auction_results",
            "get_bond_yield_spreads",
            "get_dxy",
            "get_macro_rates",
            "get_fundamental_brief",
            "get_macro_bias_score",
            "get_macro_cross_report_synthesis",
            "get_macro_priced_in_score",
            "get_weekly_macro_summary",
            "get_market_chronicle",
            "get_market_session",
            "get_market_context",
            "get_institutional_data",
            "get_digest_slices",
            "inspect_economic_report",
            "get_ecb_qt_progress",
            "get_carry_trade_rankings",
            "get_commodity_spread",
            "get_global_pmi_trend",
            "get_g10_macro_divergence",
            "get_fed_net_liquidity_and_stress",
            "get_economic_surprise",
            "get_surprise_summary",
            "diff_central_bank_documents",
            "get_cot_report",
            "get_precomputed_cot_signals",
            "get_eia_oil_inventory",
            "get_prediction_market_odds",
            "get_indonesia_macro",
            "schedule_pre_news_shield",
            "schedule_event_rule",
        ),
    ),
    CapabilityPack(
        pack_id="news_intel",
        domain="trading",
        description=(
            "Breaking news verification, geopolitical headlines, news digest, social/retail/FXSSI sentiment, "
            "crypto funding & stablecoin liquidity, VIX, Fear & Greed index, and saving curated market intelligence"
        ),
        tools=(
            "get_news_items",
            "get_news_digest",
            "get_macro_sentiment",
            "get_vix",
            "get_fear_greed_index",
            "get_retail_sentiment",
            "get_forex_sentiment",
            "get_fxssi_sentiment",
            "get_structured_sentiment",
            "get_crypto_context",
            "get_funding_rate",
            "get_stablecoin_liquidity",
            "save_market_intelligence",
            "list_active_intelligence",
            "archive_market_intelligence",
            "search_social_sentiment",
        ),
    ),
    CapabilityPack(
        pack_id="trading_portfolio",
        domain="trading",
        description=(
            "Account balance/equity/margin, open/running positions, pending orders, live market quotes, "
            "symbol contract specs, daily/weekly/monthly PnL summary, trade history, active triggers, swaps, and spreads"
        ),
        tools=(
            "get_market_quote",
            "get_symbol_specification",
            "get_account_info",
            "get_open_positions",
            "get_pending_orders",
            "get_portfolio_state",
            "get_portfolio_exposure",
            "get_pnl_summary",
            "get_trade_history",
            "get_trade_details",
            "get_paper_trading_performance",
            "get_active_triggers",
            "get_swap_rates",
            "get_spread_snapshot",
        ),
    ),
    CapabilityPack(
        pack_id="technical_opportunity",
        domain="trading",
        description=(
            "Single-symbol buy/sell outlook, comprehensive live condition brief (SSR D1/H4/H1/M15, DXY, runway, V7 SL/TP1/TP2), "
            "SMC zones, FVG, order blocks, breaker blocks, Judas swing, inducements, liquidity sweeps, volume profile, "
            "Ichimoku, pivot points, candlesticks, GARCH/ATR volatility, TimesFM, and market scan"
        ),
        tools=(
            "get_comprehensive_asset_brief",
            "get_asset_analysis",
            "get_verified_market_snapshot",
            "get_technical_analysis",
            "get_technical_indicators",
            "get_multi_timeframe_summary",
            "get_smc_zones",
            "get_sr_zones",
            "get_liquidity_zones",
            "get_liquidity_sweep_context",
            "get_fvg_zones",
            "get_wick_to_wick_fvg",
            "get_inverted_fvg",
            "get_order_blocks",
            "get_breaker_blocks",
            "get_judas_swing",
            "get_inducements",
            "get_structure_breaks",
            "get_swing_points",
            "get_fibonacci_levels",
            "get_optimal_intraday_levels",
            "get_daily_range_context",
            "get_equal_highs_lows",
            "get_divergences",
            "get_smt_divergence",
            "calculate_confluence",
            "detect_candlestick_patterns",
            "scan_pattern_similarity",
            "get_pivot_points",
            "get_ichimoku",
            "get_seasonality",
            "get_volume_profile",
            "get_volume_profile_context",
            "get_market_regime",
            "get_volatility_regime",
            "get_garch_volatility",
            "get_atr",
            "get_price_data",
            "get_price_history",
            "get_price_momentum",
            "get_recent_tick_flow",
            "get_synthetic_cross_rate",
            "get_timesfm_forecast",
            "trigger_market_scan",
            "scan_watchlist_setups",
            "scan_smc_setups",
            "scan_chart_patterns",
            "run_adhoc_symbol_debate",
            "get_market_correlations",
            "get_copula_tail_risk",
            "get_chart",
        ),
    ),
    CapabilityPack(
        pack_id="risk_and_execution",
        domain="trading",
        description=(
            "Position lot sizing, margin calculation, risk gate/drawdown limits, trade/pending-order proposals "
            "under HITL confirmation, trailing stop adjustment, batch close, cancel stale orders, and price/behavioral alerts"
        ),
        tools=(
            "calculate_position_size",
            "calculate_margin",
            "get_risk_state",
            "propose_action",
            "set_trailing_stop",
            "close_positions_batch",
            "cancel_stale_pending_orders",
            "create_price_alert",
            "create_indicator_alert",
            "schedule_event_rule",
            "create_behavioral_alert",
        ),
    ),
    CapabilityPack(
        pack_id="loss_diagnostics",
        domain="trading",
        description=(
            "Post-mortem diagnostics of losing trades, why bot skipped or rejected trades, ticket details, "
            "historical reflections, negative constraints, MT5 execution quality, behavioral discipline, and prop-firm checks"
        ),
        tools=(
            "get_trade_history",
            "get_trade_details",
            "get_rejection_history",
            "get_latest_risk_verdict",
            "get_active_negative_constraints",
            "search_historical_memories",
            "get_recent_activity",
            "get_decision_quality_report",
            "run_behavioral_discipline_audit",
            "audit_mt5_execution_quality",
            "evaluate_prop_firm_readiness",
            "compare_broker_spread_profiles",
        ),
    ),
    CapabilityPack(
        pack_id="strategy_lab",
        domain="trading",
        description=(
            "Strategy backtesting, custom strategy synthesis/profiles, walk-forward analysis/optimization, "
            "plateau/stress tests, sealed holdout audits, Monte Carlo, counterfactual replay, Kelly, and edge/graduation status"
        ),
        tools=(
            "run_strategy_backtest",
            "run_custom_strategy_backtest",
            "create_or_update_custom_strategy",
            "create_custom_strategy_profile",
            "propose_activate_strategy_profile",
            "evaluate_strategy_portfolio",
            "audit_candidate_on_sealed_holdout",
            "run_walk_forward_analysis",
            "run_walk_forward_optimization",
            "optimize_strategy_parameters",
            "run_parameter_plateau_optimization",
            "run_monte_carlo_simulation",
            "run_hostile_stress_test",
            "run_trade_counterfactual",
            "simulate_price_shock",
            "simulate_portfolio_drawdown",
            "calculate_kelly_criterion",
            "list_custom_strategies",
            "list_strategy_profiles",
            "list_strategy_indicators",
            "evaluate_custom_indicator",
            "manage_custom_indicator",
            "inspect_historical_data_coverage",
            "sync_historical_data_for_backtest",
            "rollback_strategy_profile",
            "run_model_benchmark",
            "evaluate_debate_efficacy",
            "get_debate_statistics",
            "get_edge_tracker_status",
            "get_calibration_status",
            "get_graduation_status",
            "trigger_learning_cycle",
            "plot_equity_curve",
            "run_analytical_query",
            "query_signal_performance",
        ),
    ),
    CapabilityPack(
        pack_id="autonomous_missions",
        domain="trading",
        description=(
            "Long-horizon autonomous research/discovery missions: starting, monitoring mission status, "
            "listing missions, pausing, resuming, cancelling, steering, or extending mission budget"
        ),
        tools=(
            "start_autonomous_mission",
            "get_mission_status",
            "list_missions",
            "pause_mission",
            "resume_mission",
            "cancel_mission",
            "steer_mission",
            "extend_mission_budget",
        ),
    ),
    CapabilityPack(
        pack_id="mt5_toolkit",
        domain="trading",
        description=(
            "MetaTrader 5 bridge toolkit: execution slippage audit, broker deal/order/log history, terminal info, "
            "MQL5 EA compile, watchlist setups, pre-news shield, behavioral quarantine alerts, trailing stop, and chart screenshots"
        ),
        tools=(
            "audit_mt5_execution_quality",
            "run_behavioral_discipline_audit",
            "evaluate_prop_firm_readiness",
            "scan_watchlist_setups",
            "schedule_pre_news_shield",
            "schedule_event_rule",
            "create_behavioral_alert",
            "create_price_alert",
            "create_indicator_alert",
            "set_trailing_stop",
            "propose_action",
            "cancel_stale_pending_orders",
            "get_pending_orders",
            "get_mt5_deal_history",
            "get_mt5_order_history",
            "get_mt5_broker_logs",
            "get_mt5_terminal_info",
            "get_mt5_chart_objects",
            "capture_mt5_chart_screenshot",
            "compile_mql5_ea",
            "restart_mt5_service",
            "get_slippage_summary",
            "get_broker_expenses_summary",
            "get_symbol_specification",
            "get_market_quote",
        ),
    ),
    CapabilityPack(
        pack_id="chart_visual_review",
        domain="trading",
        description=(
            "Multimodal chart image inspection, user-uploaded or MT5 chart review with drawings/indicators, "
            "capturing MT5 chart screenshots, inspecting MT5 chart objects, and rendering annotated charts"
        ),
        tools=(
            "chart_vision_analyze",
            "inspect_user_chart",
            "manage_chart_drawings",
            "capture_mt5_chart_screenshot",
            "get_mt5_chart_objects",
            "plot_price_chart",
            "get_chart",
            "scan_chart_patterns",
            "capture_terminal_screenshot",
        ),
    ),
    CapabilityPack(
        pack_id="web_research",
        domain="research",
        description=(
            "Open internet web search, academic paper discovery, fetching and reading external URLs/pages, "
            "browser navigation, and curating market intelligence notes"
        ),
        tools=(
            "web_search",
            "read_url",
            "search_academic",
            "browser_session_navigate",
            "browser",
            "save_market_intelligence",
            "list_active_intelligence",
            "archive_market_intelligence",
        ),
    ),
    CapabilityPack(
        pack_id="quant_code_lab",
        domain="coding",
        description=(
            "Sandboxed Python quant coding, custom indicator thesis testing, iterative simulations, saved scripts "
            "lifecycle, tick/OHLCV CSV data export, and analytical SQL/DuckDB queries"
        ),
        tools=(
            "execute_code",
            "save_script",
            "list_saved_scripts",
            "run_saved_script",
            "export_tick_data",
            "export_historical_data_csv",
            "run_analytical_query",
        ),
    ),
    CapabilityPack(
        pack_id="reports_and_deliverables",
        domain="general",
        description=(
            "Generating DOCX Word reports, PowerPoint PPTX decks, Excel spreadsheets, PDF tearsheets, "
            "dataset exports, equity/price charts, debate transcripts, and presenting deliverable files"
        ),
        tools=(
            "generate_docx_report",
            "generate_pptx_deck",
            "export_trades_to_excel",
            "generate_tearsheet_report",
            "export_dataset_file",
            "present_deliverables",
            "plot_equity_curve",
            "plot_price_chart",
            "export_debate_transcripts",
        ),
    ),
    CapabilityPack(
        pack_id="coding_workspace",
        domain="coding",
        description=(
            "Software engineering in repository/workspace: reading files, searching codebase, patching/writing code, "
            "running pytest/linters in terminal/interactive shell, LSP symbol queries, plan mode, and task checklists"
        ),
        tools=(
            "read_file",
            "apply_file_patch",
            "write_file",
            "search_files",
            "terminal",
            "terminal_interactive_open",
            "terminal_interactive_read",
            "terminal_interactive_send",
            "terminal_interactive_signal",
            "terminal_interactive_close",
            "lsp_query",
            "execute_code",
            "enter_plan_mode",
            "propose_plan",
            "exit_plan_mode",
            "todo_write",
            "present_deliverables",
        ),
    ),
    CapabilityPack(
        pack_id="devops_infra",
        domain="devops",
        description=(
            "Server telemetry (CPU/RAM/disk), service health checks, system logs inspection, process management, "
            "Docker/nginx/systemd/deployment troubleshooting"
        ),
        tools=(
            "get_server_telemetry",
            "get_system_health",
            "read_system_logs",
            "process_manage",
            "terminal",
            "read_file",
            "search_files",
        ),
    ),
    CapabilityPack(
        pack_id="cua_desktop",
        domain="cua",
        description=(
            "Desktop GUI automation, computer use actions, browser page navigation/interaction, and capturing "
            "desktop or MT5 terminal screenshots"
        ),
        tools=(
            "computer_use",
            "browser_session_navigate",
            "browser_session_click",
            "browser_session_type",
            "browser_session_snapshot",
            "browser_session_close",
            "browser",
            "capture_terminal_screenshot",
            "capture_mt5_chart_screenshot",
        ),
    ),
    CapabilityPack(
        pack_id="system_self_awareness",
        domain="general",
        description=(
            "Monika self-awareness & diagnostics: inspecting Monika architecture, system health, doctor diagnostics, "
            "API token costs/latencies, active skills, playbooks, calibration/edge telemetry, scratchpad, and codebase docs"
        ),
        tools=(
            "inspect_monika_runtime",
            "search_system_docs",
            "monika_api",
            "get_system_health",
            "run_system_doctor_check",
            "get_server_telemetry",
            "read_system_logs",
            "get_token_usage_and_costs",
            "get_latency_breakdown",
            "get_recent_activity",
            "get_recent_system_messages",
            "list_operator_commands",
            "skills_list",
            "skill_view",
            "get_playbook_reference",
            "get_calibration_status",
            "get_edge_tracker_status",
            "get_decision_quality_report",
            "read_scratchpad",
            "update_scratchpad",
            "read_file",
            "search_files",
        ),
    ),
    CapabilityPack(
        pack_id="model_catalog_management",
        domain="general",
        description=(
            "Inspecting, discovering, web-grounding, registering, updating, removing, and switching AI models "
            "and providers/routers/harnesses (OpenRouter, 9Router, OpenCode, Antigravity, Gemini, OpenAI, Anthropic, "
            "DeepSeek, Ollama) with live endpoint probing and HITL approval"
        ),
        tools=(
            "inspect_ai_catalog",
            "ground_ai_model",
            "sync_provider_models",
            "web_search",
            "read_url",
            "register_ai_model",
            "remove_ai_model",
            "manage_ai_provider",
            "switch_agent_model",
        ),
        admin_only=True,
    ),
    CapabilityPack(
        pack_id="ui_control_and_config",
        domain="general",
        description=(
            "Changing runtime settings, trading risk rules (e.g. risk per trade), UI theme preferences, "
            "active LLM model/role assignments, strategy profiles, or checking system doctor status"
        ),
        tools=(
            "ui_bridge",
            "update_config_parameter",
            "switch_agent_model",
            "inspect_monika_runtime",
            "monika_api",
            "list_operator_commands",
            "get_system_health",
            "run_system_doctor_check",
            "propose_activate_strategy_profile",
            "list_strategy_profiles",
        ),
    ),
    CapabilityPack(
        pack_id="skill_lifecycle",
        domain="general",
        description=(
            "Listing, inspecting, creating, updating, or delegating domain knowledge skills (e.g. Elliott Wave "
            "skill synthesis and wiring skills to specialist agents)"
        ),
        tools=(
            "skills_list",
            "skill_view",
            "skill_manage",
            "create_skill",
            "bind_skill_to_agents",
            "delegate_task",
            "delegate_specialist_analysis",
            "search_files",
            "read_file",
            "write_file",
        ),
    ),
    CapabilityPack(
        pack_id="raw_database_sql",
        domain="coding",
        description=(
            "Explicit admin request to execute raw SQL queries, inspect database table schemas, read raw DB tables, "
            "or trigger database backups"
        ),
        tools=(
            "query_database_sql",
            "read_database_records",
            "inspect_database_schema",
            "backup_database",
        ),
        admin_only=True,
    ),
    CapabilityPack(
        pack_id="memory_and_orchestration",
        domain="general",
        description=(
            "Long-term curated memory, past conversation session search, cron job scheduling, specialist subagent "
            "delegation, team coordination boards, user clarification, dynamic tool discovery/invocation, and spilled context"
        ),
        tools=(
            "memory",
            "session_search",
            "manage_cron",
            "delegate_task",
            "delegate_specialist_analysis",
            "team_send_message",
            "team_receive_messages",
            "team_broadcast",
            "team_interrupt_agent",
            "manage_kanban_board",
            "create_board_task",
            "claim_board_task",
            "complete_board_task",
            "list_board_tasks",
            "clarify_with_user",
            "todo_write",
            "search_tools",
            "describe_tool",
            "load_tool_category",
            "invoke_deferred_tool",
            "retrieve_spilled_context",
            "add_journal_entry",
            "get_journal_entries",
        ),
    ),
    CapabilityPack(
        pack_id="executive_orchestration",
        domain="general",
        description=(
            "Monika autonomous executive supervision across 9 agent rooms: org status, executive briefings, "
            "dispatching directives to Leads, parallel agent swarms, cross-room broadcasts, coaching feedback, "
            "and interrupting or resuming agent groups"
        ),
        tools=(
            "get_agent_organization_status",
            "get_executive_briefing",
            "dispatch_agent_directive",
            "orchestrate_agent_swarm",
            "broadcast_agent_directive",
            "evaluate_and_give_feedback",
            "control_agent_group",
        ),
    ),
)

_PACK_BY_ID: Dict[str, CapabilityPack] = {pack.pack_id: pack for pack in CAPABILITY_PACKS}


class CapabilityPackRegistry:
    """Typed SSOT lookup and validation helper over ``CAPABILITY_PACKS``."""

    @staticmethod
    def all_packs() -> Tuple[CapabilityPack, ...]:
        return CAPABILITY_PACKS

    @staticmethod
    def get_pack(pack_id: str) -> Optional[CapabilityPack]:
        return _PACK_BY_ID.get((pack_id or "").strip().lower())

    @staticmethod
    def get_tools(pack_id: str) -> Tuple[str, ...]:
        pack = CapabilityPackRegistry.get_pack(pack_id)
        return pack.tools if pack is not None else ()

    @staticmethod
    def resolve_canonical_tool_name(tool_name: str) -> str:
        clean = str(tool_name or "").strip()
        return CANONICAL_TOOL_ALIASES.get(clean, clean)

    @staticmethod
    def find_packs_for_tool(tool_name: str) -> List[str]:
        canon = CapabilityPackRegistry.resolve_canonical_tool_name(tool_name)
        return [pack.pack_id for pack in CAPABILITY_PACKS if canon in pack.tools]

    @staticmethod
    def all_referenced_tools() -> Tuple[str, ...]:
        seen: set[str] = set()
        ordered: List[str] = []
        for pack in CAPABILITY_PACKS:
            for t_name in pack.tools:
                if t_name not in seen:
                    seen.add(t_name)
                    ordered.append(t_name)
        return tuple(ordered)

    @staticmethod
    def find_ghost_tools(registered_names: Iterable[str]) -> List[str]:
        """Return sorted list of referenced pack tools missing from registered tool catalog."""
        available = {CapabilityPackRegistry.resolve_canonical_tool_name(str(n)) for n in registered_names if n}
        raw_available = {str(n) for n in registered_names if n}
        all_known = available | raw_available
        missing = [t_name for t_name in CapabilityPackRegistry.all_referenced_tools() if t_name not in all_known]
        return sorted(missing)


__all__ = [
    "CANONICAL_TOOL_ALIASES",
    "CAPABILITY_PACKS",
    "CapabilityPack",
    "CapabilityPackRegistry",
]
