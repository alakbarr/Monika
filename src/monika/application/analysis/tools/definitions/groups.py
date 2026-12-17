# ==============================================================================
# File: application/analysis/tools/definitions/groups.py
# ==============================================================================

"""
Tool collections and stage groupings for AI Trading Agent pipelines.
"""

from __future__ import annotations

from monika.application.analysis.tools.definitions._strategy_lab import ALL_MISSION_LAB_AND_MT5_TOOLS
from monika.application.analysis.tools.definitions._triggers import (
    TRIGGER_EXTENSION_TOOLS,
)
from monika.application.analysis.tools.definitions.base import *
from monika.application.analysis.tools.definitions.macro import *
from monika.application.analysis.tools.definitions.market import *
from monika.application.analysis.tools.definitions.smc import *
from monika.application.analysis.tools.definitions.trading import *
from monika.application.analysis.tools.definitions.intelligence import *
from monika.application.analysis.tools.definitions.system import *
from monika.application.analysis.tools.definitions.files import *

MACRO_ANALYSIS_TOOLS: list[dict] = [
    GET_ECONOMIC_CALENDAR,
    GET_INTEREST_RATES,
    GET_TREASURY_YIELDS,
    GET_BOND_YIELD_SPREADS,
    GET_FEDWATCH_PROBABILITIES,
    GET_CENTRAL_BANK_EXPECTATIONS,
    GET_NEWS_DIGEST,
    GET_NEWS_ITEMS,  # Fallback when digest unavailable
    GET_VIX,
    GET_DXY,
    GET_FEAR_GREED,
    GET_EIA_OIL_INVENTORY,
    GET_MARKET_SESSION,
    GET_SURPRISE_SUMMARY,
    GET_PRECOMPUTED_COT_SIGNALS,
    GET_COT_REPORT,  # Fallback when precomputed COT unavailable
    GET_ECONOMIC_SURPRISE,  # Fallback when surprise_summary unavailable
    GET_PRICE_MOMENTUM,  # Priced-In Score Method 3: run-up vs ATR
    GET_FUNDING_RATE,  # BTC sentiment indicator (also useful for macro)
    GET_STABLECOIN_LIQUIDITY,
    WEB_SEARCH,
    SAVE_MARKET_INTELLIGENCE,
    LIST_ACTIVE_INTELLIGENCE,
    ARCHIVE_MARKET_INTELLIGENCE,
    SUBMIT_FUNDAMENTAL_BRIEF,
    INSPECT_ECONOMIC_REPORT,
    DIFF_CENTRAL_BANK_DOCUMENTS,
    GET_MACRO_CROSS_REPORT_SYNTHESIS,
    GET_G10_MACRO_DIVERGENCE,
    GET_FED_NET_LIQUIDITY_AND_STRESS,
    GET_TREASURY_AUCTION_RESULTS,
    GET_MACRO_RATES,
    GET_MACRO_SENTIMENT,
    GET_MACRO_EVENTS,
    GET_CRYPTO_CONTEXT,
]


MACRO_BUNDLED_TOOLS: list[dict] = [
    GET_MACRO_RATES,
    GET_MACRO_SENTIMENT,
    GET_MACRO_EVENTS,
    GET_CRYPTO_CONTEXT,
    GET_MARKET_QUOTE,
    WEB_SEARCH,
    UPDATE_SCRATCHPAD,
    SUBMIT_FUNDAMENTAL_BRIEF,
]


WEEKEND_CRYPTO_MACRO_TOOLS: list[dict] = [
    GET_VIX,
    GET_FEAR_GREED,
    GET_FEDWATCH_PROBABILITIES,
    GET_NEWS_DIGEST,
    GET_NEWS_ITEMS,
    GET_DXY,
    GET_FUNDING_RATE,
    GET_STABLECOIN_LIQUIDITY,
    GET_PRICE_MOMENTUM,
    GET_CRYPTO_CONTEXT,
    GET_MACRO_EVENTS,
    SUBMIT_FUNDAMENTAL_BRIEF,
]


WEEKEND_CRYPTO_BUNDLED_TOOLS: list[dict] = [
    GET_CRYPTO_CONTEXT,
    GET_MACRO_EVENTS,
    UPDATE_SCRATCHPAD,
    SUBMIT_FUNDAMENTAL_BRIEF,
]


PER_ASSET_ANALYSIS_TOOLS: list[dict] = [
    GET_TIMESFM_FORECAST,
    GET_MARKET_SESSION,
    GET_MARKET_REGIME,
    GET_MULTI_TIMEFRAME_SUMMARY,
    GET_BOND_YIELD_SPREADS,
    GET_CENTRAL_BANK_EXPECTATIONS,
    GET_LIQUIDITY_SWEEP_CONTEXT,
    GET_MACRO_BIAS_SCORE,
    GET_VOLUME_PROFILE_CONTEXT,
    GET_VOLATILITY_REGIME,
    GET_FUNDAMENTAL_BRIEF,
    GET_NEWS_ITEMS,
    GET_ECONOMIC_CALENDAR,
    GET_PRICE_HISTORY,
    GET_TECHNICAL_INDICATORS,
    GET_ATR,
    GET_DAILY_RANGE_CONTEXT,
    GET_OPTIMAL_INTRADAY_LEVELS,
    GET_DXY,
    GET_SWING_POINTS,
    GET_STRUCTURE_BREAKS,
    GET_FIBONACCI_LEVELS,
    GET_SMC_ZONES,
    GET_SR_ZONES,
    GET_LIQUIDITY_ZONES,
    GET_FVG_ZONES,
    GET_ORDER_BLOCKS,
    GET_PRECOMPUTED_COT_SIGNALS,
    GET_COT_REPORT,
    GET_VIX,
    GET_EIA_OIL_INVENTORY,
    GET_FEAR_GREED,
    GET_FUNDING_RATE,
    GET_STABLECOIN_LIQUIDITY,
    GET_RETAIL_SENTIMENT,
    GET_FOREX_SENTIMENT,
    GET_FXSSI_SENTIMENT,
    GET_PRICE_MOMENTUM,
    GET_OPEN_POSITIONS,
    GET_RISK_STATE,
    GET_STRUCTURED_SENTIMENT,
    GET_SPREAD_SNAPSHOT,
    CALCULATE_POSITION_SIZE,
    UPDATE_SCRATCHPAD,
    READ_SCRATCHPAD,
    TRANSITION_PHASE,
    WEB_SEARCH,
    READ_URL,
    SEARCH_ACADEMIC,
    SUBMIT_ASSET_ANALYSIS,
]


ASSET_CORE_TOOLS: list[dict] = [
    SUBMIT_ASSET_ANALYSIS,
    CALCULATE_POSITION_SIZE,
    UPDATE_SCRATCHPAD,
    READ_SCRATCHPAD,
    GET_NEWS_ITEMS,
    GET_ECONOMIC_CALENDAR,
    GET_OPTIMAL_INTRADAY_LEVELS,
    GET_SPREAD_SNAPSHOT,
]


ASSET_RESTRICTED_TOOLS: list[dict] = [
    SUBMIT_ASSET_ANALYSIS,
    CALCULATE_POSITION_SIZE,
    UPDATE_SCRATCHPAD,
    READ_SCRATCHPAD,
    GET_OPTIMAL_INTRADAY_LEVELS,
    GET_SPREAD_SNAPSHOT,
    GET_NEWS_ITEMS,
    GET_ECONOMIC_CALENDAR,
    GET_MARKET_CONTEXT,
    GET_PRICE_DATA,
    GET_TECHNICAL_ANALYSIS,
    GET_INSTITUTIONAL_DATA,
    GET_EIA_OIL_INVENTORY,
    SCAN_PATTERN_SIMILARITY,
]


ASSET_EXPANDED_TOOLS: list[dict] = ASSET_RESTRICTED_TOOLS


ASSET_PRESCREEN_TOOLS: list[dict] = [
    GET_PRICE_HISTORY,
    GET_TECHNICAL_INDICATORS,
    GET_MULTI_TIMEFRAME_SUMMARY,
    GET_ATR,
    GET_SMC_ZONES,
    GET_FUNDAMENTAL_BRIEF,
    SUBMIT_ASSET_ANALYSIS,
]


OPERATOR_INTERACTIVE_TOOLS: list[dict] = [
    # === DATA PASAR & MAKRO ===
    GET_MARKET_SESSION,
    GET_FUNDAMENTAL_BRIEF,
    GET_ECONOMIC_CALENDAR,
    GET_WEEKLY_MACRO_SUMMARY,
    GET_INTEREST_RATES,
    GET_TREASURY_YIELDS,
    GET_FEDWATCH_PROBABILITIES,
    GET_CENTRAL_BANK_EXPECTATIONS,
    GET_EIA_OIL_INVENTORY,
    GET_NEWS_ITEMS,
    GET_NEWS_DIGEST,
    GET_VIX,
    GET_COT_REPORT,
    GET_BOND_YIELD_SPREADS,
    GET_SPREAD_SNAPSHOT,
    # === REVIEW TEKNIKAL & SMC ===
    GET_CHART,
    GET_PRICE_HISTORY,
    GET_TECHNICAL_INDICATORS,
    GET_MULTI_TIMEFRAME_SUMMARY,
    GET_ATR,
    GET_SWING_POINTS,
    GET_STRUCTURE_BREAKS,
    GET_SMC_ZONES,
    GET_FVG_ZONES,
    GET_ORDER_BLOCKS,
    GET_SR_ZONES,
    GET_LIQUIDITY_ZONES,
    GET_VOLUME_PROFILE_CONTEXT,
    GET_FIBONACCI_LEVELS,
    GET_DXY,
    GET_PRICE_MOMENTUM,
    GET_DAILY_RANGE_CONTEXT,
    GET_OPTIMAL_INTRADAY_LEVELS,
    GET_MARKET_REGIME,
    GET_VOLATILITY_REGIME,
    # === SENTIMENT ===
    GET_FEAR_GREED,
    GET_FUNDING_RATE,
    GET_STABLECOIN_LIQUIDITY,
    GET_RETAIL_SENTIMENT,
    GET_FOREX_SENTIMENT,
    GET_FXSSI_SENTIMENT,
    GET_STRUCTURED_SENTIMENT,
    # === PORTFOLIO, PAPER TRADING & STATS ===
    GET_PAPER_TRADING_PERFORMANCE,
    GET_TRADE_HISTORY,
    GET_ASSET_ANALYSIS,
    GET_ACCOUNT_INFO,
    GET_OPEN_POSITIONS,
    GET_PENDING_ORDERS,
    GET_PORTFOLIO_EXPOSURE,
    GET_SWAP_RATES,
    GET_ACTIVE_TRIGGERS,
    GET_TRADE_DETAILS,
    # === ANALISIS KUANTITATIF & KALIBRASI ===
    GET_TIMESFM_FORECAST,
    GET_EDGE_TRACKER_STATUS,
    GET_CALIBRATION_STATUS,
    GET_MARKET_CORRELATIONS,
    RUN_MONTE_CARLO_SIMULATION,
    # === SYSTEM HEALTH, AUDIT & RISK ===
    GET_SYSTEM_HEALTH,
    GET_TOKEN_USAGE_AND_COSTS,
    GET_RECENT_ACTIVITY,
    GET_RECENT_SYSTEM_MESSAGES,
    LIST_OPERATOR_COMMANDS,
    GET_RISK_STATE,
    GET_CONVERSATION_HISTORY,
    # === AMIDR DEEP RESEARCH & OPERATOR INTEL ===
    WEB_SEARCH,
    READ_URL,
    SEARCH_ACADEMIC,
    SAVE_MARKET_INTELLIGENCE,
    LIST_ACTIVE_INTELLIGENCE,
    ARCHIVE_MARKET_INTELLIGENCE,
    # === DATABASE INSPECTION & ADMIN OPERATIONS ===
    INSPECT_DATABASE_SCHEMA,
    READ_DATABASE_RECORDS,
    # === SIZING & SMC CONTEXT ===
    CALCULATE_POSITION_SIZE,
    GET_LIQUIDITY_SWEEP_CONTEXT,
    SCAN_PATTERN_SIMILARITY,
    # === EKSEKUSI ===
    PROPOSE_ACTION,
]


def _schema_name(schema: object) -> str:
    """Extract canonical tool name from an Anthropic or OpenAI tool schema dict."""
    if not isinstance(schema, dict):
        return ""
    fn = schema.get("function")
    fn_name = fn.get("name") if isinstance(fn, dict) else ""
    return str(schema.get("name") or fn_name or "").strip()


def _extend_unique(target: list[dict], items: list[dict]) -> None:
    """Append items to target list while preserving order and avoiding duplicate tool names."""
    existing_names = {t_name for t in target if (t_name := _schema_name(t))}
    for item in items:
        t_name = _schema_name(item)
        if t_name:
            if t_name in existing_names:
                continue
            existing_names.add(t_name)
        elif item in target:
            continue
        target.append(item)


_extend_unique(OPERATOR_INTERACTIVE_TOOLS, FILE_TOOLS)
OPERATOR_INTERACTIVE_TOOLS.append(CALCULATE_MARGIN)
OPERATOR_INTERACTIVE_TOOLS.append(CREATE_PRICE_ALERT)
_extend_unique(OPERATOR_INTERACTIVE_TOOLS, TRIGGER_EXTENSION_TOOLS)

ASSET_CORE_TOOLS.append(GET_VERIFIED_MARKET_SNAPSHOT)
ASSET_RESTRICTED_TOOLS.append(GET_VERIFIED_MARKET_SNAPSHOT)
PER_ASSET_ANALYSIS_TOOLS.append(GET_VERIFIED_MARKET_SNAPSHOT)
OPERATOR_INTERACTIVE_TOOLS.append(GET_VERIFIED_MARKET_SNAPSHOT)
OPERATOR_INTERACTIVE_TOOLS.append(GET_COMPREHENSIVE_ASSET_BRIEF)

MACRO_ANALYSIS_TOOLS.append(GET_MARKET_QUOTE)
ASSET_CORE_TOOLS.append(GET_MARKET_QUOTE)
ASSET_RESTRICTED_TOOLS.append(GET_MARKET_QUOTE)
_extend_unique(ASSET_RESTRICTED_TOOLS, [WEB_SEARCH])
PER_ASSET_ANALYSIS_TOOLS.append(GET_MARKET_QUOTE)
ASSET_PRESCREEN_TOOLS.append(GET_MARKET_QUOTE)
OPERATOR_INTERACTIVE_TOOLS.append(GET_MARKET_QUOTE)

PER_ASSET_ANALYSIS_TOOLS.append(RETRIEVE_SPILLED_CONTEXT)
_extend_unique(ASSET_CORE_TOOLS, [RETRIEVE_SPILLED_CONTEXT])
_extend_unique(OPERATOR_INTERACTIVE_TOOLS, [RETRIEVE_SPILLED_CONTEXT])

OPERATOR_INTERACTIVE_TOOLS.append(DELEGATE_SPECIALIST_ANALYSIS)
_extend_unique(MACRO_ANALYSIS_TOOLS, [DELEGATE_SPECIALIST_ANALYSIS])
_extend_unique(ASSET_CORE_TOOLS, [DELEGATE_SPECIALIST_ANALYSIS])

OPERATOR_INTERACTIVE_TOOLS.extend([SKILLS_LIST_TOOL, SKILL_VIEW_TOOL, CREATE_SKILL_TOOL, BIND_SKILL_TO_AGENTS_TOOL])
_extend_unique(MACRO_ANALYSIS_TOOLS, [SKILLS_LIST_TOOL, SKILL_VIEW_TOOL])
_extend_unique(ASSET_CORE_TOOLS, [SKILLS_LIST_TOOL, SKILL_VIEW_TOOL])


OPERATOR_INTERACTIVE_TOOLS.append(RUN_TRADE_COUNTERFACTUAL)


OPERATOR_INTERACTIVE_TOOLS.extend([GET_DEBATE_STATISTICS, GET_REJECTION_HISTORY, GET_MARKET_CHRONICLE])


OPERATOR_INTERACTIVE_TOOLS.append(SEARCH_HISTORICAL_MEMORIES)


OPERATOR_INTERACTIVE_TOOLS.append(MANAGE_CRON)


OPERATOR_INTERACTIVE_TOOLS.append(QUERY_SIGNAL_PERFORMANCE)


OPERATOR_INTERACTIVE_TOOLS.append(GET_LATEST_RISK_VERDICT)


OPERATOR_INTERACTIVE_TOOLS.append(EXPORT_DEBATE_TRANSCRIPTS)


OPERATOR_INTERACTIVE_TOOLS.append(TRIGGER_LEARNING_CYCLE)


OPERATOR_INTERACTIVE_TOOLS.append(RUN_SYSTEM_DOCTOR_CHECK)


OPERATOR_INTERACTIVE_TOOLS.append(SET_TRAILING_STOP)


OPERATOR_INTERACTIVE_TOOLS.append(EXPORT_HISTORICAL_DATA_CSV)


OPERATOR_INTERACTIVE_TOOLS.append(TRIGGER_MARKET_SCAN)


OPERATOR_INTERACTIVE_TOOLS.append(RUN_STRATEGY_BACKTEST)


OPERATOR_INTERACTIVE_TOOLS.append(GET_PNL_SUMMARY)


OPERATOR_INTERACTIVE_TOOLS.append(PLOT_PRICE_CHART)
OPERATOR_INTERACTIVE_TOOLS.extend([INSPECT_USER_CHART_TOOL, MANAGE_CHART_DRAWINGS_TOOL])


OPERATOR_INTERACTIVE_TOOLS.append(DETECT_CANDLESTICK_PATTERNS)


OPERATOR_INTERACTIVE_TOOLS.append(RUN_ADHOC_SYMBOL_DEBATE)


OPERATOR_INTERACTIVE_TOOLS.append(RUN_HOSTILE_STRESS_TEST)


OPERATOR_INTERACTIVE_TOOLS.append(RUN_ANALYTICAL_QUERY)


QUANT_AND_REPORTING_TOOLS = [
    EXPORT_TRADES_TO_EXCEL,
    GENERATE_DOCX_REPORT,
    GENERATE_PPTX_DECK,
    GENERATE_TEARSHEET_REPORT,
    EXPORT_DATASET_FILE,
    CANCEL_STALE_PENDING_ORDERS,
    CLOSE_POSITIONS_BATCH,
    RUN_WALK_FORWARD_ANALYSIS,
    RUN_PARAMETER_PLATEAU_OPTIMIZATION,
    GET_MACRO_PRICED_IN_SCORE,
    GET_SYNTHETIC_CROSS_RATE,
]


SYSTEM_ADMIN_TOOLS = [
    SEARCH_TOOLS_TOOL,
    GET_ECONOMIC_SURPRISE,
    GET_GRADUATION_STATUS_TOOL,
    SIMULATE_PRICE_SHOCK_TOOL,
    ADD_JOURNAL_ENTRY_TOOL,
    GET_JOURNAL_ENTRIES_TOOL,
    READ_SYSTEM_LOGS_TOOL,
    GET_SYMBOL_SPECIFICATION,
    RESTART_MT5_SERVICE_TOOL,
    INSPECT_MONIKA_RUNTIME_TOOL,
    INSPECT_AI_CATALOG_TOOL,
    GROUND_AI_MODEL_TOOL,
    SYNC_PROVIDER_MODELS_TOOL,
    REGISTER_AI_MODEL_TOOL,
    REMOVE_AI_MODEL_TOOL,
    MANAGE_AI_PROVIDER_TOOL,
    SWITCH_AGENT_MODEL_TOOL,
    UI_BRIDGE_TOOL,
    UPDATE_CONFIG_PARAMETER_TOOL,
]


_extend_unique(OPERATOR_INTERACTIVE_TOOLS, SYSTEM_ADMIN_TOOLS)
_extend_unique(
    OPERATOR_INTERACTIVE_TOOLS,
    [
        GET_INDUCEMENTS,
        GET_BREAKER_BLOCKS,
        GET_JUDAS_SWING,
        GET_EQUAL_HIGHS_LOWS,
        GET_WICK_TO_WICK_FVG,
        GET_INVERTED_FVG,
        EXECUTE_ANALYSIS_CODE,
        TRIGGER_MARKET_SCAN,
        GET_PNL_SUMMARY,
    ],
)
_extend_unique(OPERATOR_INTERACTIVE_TOOLS, QUANT_AND_REPORTING_TOOLS)


ADVANCED_TECHNICAL_TOOLS = [
    QUERY_DATABASE_SQL,
    CAPTURE_TERMINAL_SCREENSHOT,
    GET_SERVER_TELEMETRY,
    GET_BROKER_EXPENSES_SUMMARY,
    GET_ACTIVE_NEGATIVE_CONSTRAINTS,
    GET_SMT_DIVERGENCE,
    TERMINAL_TOOL,
    COMPUTER_USE_TOOL,
    CALCULATE_CONFLUENCE_TOOL,
    GET_SLIPPAGE_SUMMARY_TOOL,
    BACKUP_DATABASE_TOOL,
    COMPILE_MQL5_EA_TOOL,
    GET_MT5_BROKER_LOGS_TOOL,
    GET_MT5_DEAL_HISTORY_TOOL,
    GET_MT5_ORDER_HISTORY_TOOL,
    GET_MT5_TERMINAL_INFO_TOOL,
]


_extend_unique(OPERATOR_INTERACTIVE_TOOLS, ADVANCED_TECHNICAL_TOOLS)


RESEARCH_AUTOMATION_TOOLS = [
    GET_PIVOT_POINTS,
    GET_ICHIMOKU,
    SCAN_CHART_PATTERNS,
    GET_SEASONALITY,
    GET_DIVERGENCES,
    GET_RECENT_TICK_FLOW,
    EXPORT_TICK_DATA,
    GET_LATENCY_BREAKDOWN,
    BROWSER_TOOL,
    SAVE_SCRIPT,
    LIST_SAVED_SCRIPTS,
    RUN_SAVED_SCRIPT,
    GET_INDONESIA_MACRO,
    GET_EARNINGS_CALENDAR,
    SEARCH_SOCIAL_SENTIMENT,
]


_extend_unique(OPERATOR_INTERACTIVE_TOOLS, RESEARCH_AUTOMATION_TOOLS)


PORTFOLIO_RISK_AND_SCANNER_TOOLS = [
    SIMULATE_PORTFOLIO_DRAWDOWN_TOOL,
    CALCULATE_KELLY_CRITERION_TOOL,
    RUN_WALK_FORWARD_OPTIMIZATION_TOOL,
    OPTIMIZE_STRATEGY_PARAMETERS_TOOL,
    RUN_MODEL_BENCHMARK_TOOL,
    EVALUATE_DEBATE_EFFICACY_TOOL,
    SCAN_SMC_SETUPS_TOOL,
    GET_CARRY_TRADE_RANKINGS_TOOL,
    GET_COMMODITY_SPREAD_TOOL,
    GET_MT5_CHART_OBJECTS_TOOL,
    CAPTURE_MT5_CHART_SCREENSHOT_TOOL,
    PLOT_EQUITY_CURVE_TOOL,
    GET_ECB_QT_PROGRESS,
    GET_GLOBAL_PMI_TREND,
]


_extend_unique(OPERATOR_INTERACTIVE_TOOLS, PORTFOLIO_RISK_AND_SCANNER_TOOLS)
_extend_unique(
    PER_ASSET_ANALYSIS_TOOLS,
    [t for t in PORTFOLIO_RISK_AND_SCANNER_TOOLS if t is not RUN_MODEL_BENCHMARK_TOOL],
)
_extend_unique(OPERATOR_INTERACTIVE_TOOLS, [DIFF_CENTRAL_BANK_DOCUMENTS, TODO_WRITE])
_extend_unique(OPERATOR_INTERACTIVE_TOOLS, ALL_MISSION_LAB_AND_MT5_TOOLS)


_INTERACTIVE_EXCLUDED_TOOLS: frozenset[str] = frozenset(
    {
        "submit_asset_analysis",
        "submit_fundamental_brief",
        "transition_analysis_phase",
        "web_fetch",
        "ask_question",
        "schedule_cron_job",
        "manage_todo",
    }
)


def _sync_unified_interactive_tools() -> list[dict]:
    """Append all canonical interactive-eligible tools from UnifiedToolRegistry into OPERATOR_INTERACTIVE_TOOLS."""
    try:
        from monika.application.analysis.tools.unified_registry import unified_tool_registry

        if hasattr(unified_tool_registry, "_ensure_builtins_loaded"):
            unified_tool_registry._ensure_builtins_loaded()
        unified_tool_registry.register_post_domain_hook(_sync_unified_interactive_tools)
        entries = unified_tool_registry.list_tools(only_available=False)
        if not isinstance(entries, (list, tuple)) or not entries:
            fallback_names = (
                "apply_file_patch",
                "memory",
                "session_search",
                "clarify_with_user",
                "manage_cron",
                "delegate_task",
            )
            entries = [e for n in fallback_names if (e := unified_tool_registry.get_tool(n)) is not None]
        existing_names = {str(t.get("name", "")) for t in OPERATOR_INTERACTIVE_TOOLS if isinstance(t, dict)}
        appended: list[dict] = []
        for entry in entries:
            schema = entry.get_anthropic_schema()
            tool_name = str(
                (schema.get("name") if isinstance(schema, dict) else "") or getattr(entry, "name", "") or ""
            ).strip()
            if not tool_name or tool_name in existing_names or tool_name in _INTERACTIVE_EXCLUDED_TOOLS:
                continue
            OPERATOR_INTERACTIVE_TOOLS.append(schema)
            existing_names.add(tool_name)
            appended.append(schema)
        all_tools = globals().get("ALL_TOOLS")
        if appended and isinstance(all_tools, list):
            _extend_unique(all_tools, appended)
        return appended
    except Exception:
        return []


def _deduplicate_tool_schemas(schemas: list[dict]) -> list[dict]:
    """Return an order-preserving deduplicated copy of tool schemas keyed by tool name."""
    seen_names: set[str] = set()
    unique: list[dict] = []
    for item in schemas:
        if not isinstance(item, dict):
            continue
        t_name = _schema_name(item)
        if t_name:
            if t_name in seen_names:
                continue
            seen_names.add(t_name)
        unique.append(item)
    return unique


_SYNCED_INTERACTIVE_DOMAIN_TOOLS = _sync_unified_interactive_tools()
OPERATOR_INTERACTIVE_TOOLS[:] = _deduplicate_tool_schemas(OPERATOR_INTERACTIVE_TOOLS)


ALL_TOOLS: list[dict] = list(
    {
        t["name"]: t
        for t in MACRO_ANALYSIS_TOOLS
        + WEEKEND_CRYPTO_MACRO_TOOLS
        + PER_ASSET_ANALYSIS_TOOLS
        + OPERATOR_INTERACTIVE_TOOLS
        + ASSET_CORE_TOOLS
        + ASSET_RESTRICTED_TOOLS
        + QUANT_AND_REPORTING_TOOLS
        + SYSTEM_ADMIN_TOOLS
        + ADVANCED_TECHNICAL_TOOLS
        + RESEARCH_AUTOMATION_TOOLS
        + [
            GET_VERIFIED_MARKET_SNAPSHOT,
            GET_COMPREHENSIVE_ASSET_BRIEF,
            GET_MARKET_QUOTE,
            EXECUTE_ANALYSIS_CODE,
            RETRIEVE_SPILLED_CONTEXT,
            DELEGATE_SPECIALIST_ANALYSIS,
            SKILLS_LIST_TOOL,
            SKILL_VIEW_TOOL,
            SEARCH_HISTORICAL_MEMORIES,
            MANAGE_CRON,
            QUERY_SIGNAL_PERFORMANCE,
            GET_LATEST_RISK_VERDICT,
            EXPORT_DEBATE_TRANSCRIPTS,
            TRIGGER_LEARNING_CYCLE,
            RUN_SYSTEM_DOCTOR_CHECK,
            SET_TRAILING_STOP,
            EXPORT_HISTORICAL_DATA_CSV,
            TRIGGER_MARKET_SCAN,
            RUN_STRATEGY_BACKTEST,
            GET_PNL_SUMMARY,
            PLOT_PRICE_CHART,
            DETECT_CANDLESTICK_PATTERNS,
            RUN_ADHOC_SYMBOL_DEBATE,
            RUN_HOSTILE_STRESS_TEST,
            RUN_ANALYTICAL_QUERY,
            GET_INDUCEMENTS,
            GET_BREAKER_BLOCKS,
            GET_JUDAS_SWING,
            GET_EQUAL_HIGHS_LOWS,
            GET_WICK_TO_WICK_FVG,
            GET_INVERTED_FVG,
            GET_MARKET_CONTEXT,
            GET_PORTFOLIO_STATE,
            TODO_WRITE,
            GET_PREDICTION_MARKET_ODDS,
        ]
    }.values()
)


MASTER_TOOL_CATALOG = ALL_TOOLS

__all__ = [
    "MASTER_TOOL_CATALOG",
    "MACRO_ANALYSIS_TOOLS",
    "MACRO_BUNDLED_TOOLS",
    "WEEKEND_CRYPTO_MACRO_TOOLS",
    "WEEKEND_CRYPTO_BUNDLED_TOOLS",
    "PER_ASSET_ANALYSIS_TOOLS",
    "ASSET_CORE_TOOLS",
    "ASSET_RESTRICTED_TOOLS",
    "ASSET_EXPANDED_TOOLS",
    "ASSET_PRESCREEN_TOOLS",
    "OPERATOR_INTERACTIVE_TOOLS",
    "QUANT_AND_REPORTING_TOOLS",
    "SYSTEM_ADMIN_TOOLS",
    "ADVANCED_TECHNICAL_TOOLS",
    "RESEARCH_AUTOMATION_TOOLS",
    "PORTFOLIO_RISK_AND_SCANNER_TOOLS",
    "ALL_TOOLS",
]
