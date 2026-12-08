# ==============================================================================
# File: application/analysis/tools/definitions/system.py
# ==============================================================================

"""
System diagnostics, code execution, skills, reports, terminal, and utility tool definitions.
"""

from __future__ import annotations

from monika.application.analysis.tools.definitions._system_extended import (
    ASK_QUESTION,
    BACKUP_DATABASE_TOOL,
    BROWSER_TOOL,
    CAPTURE_TERMINAL_SCREENSHOT,
    COMPILE_MQL5_EA_TOOL,
    COMPUTER_USE_TOOL,
    EVALUATE_DEBATE_EFFICACY_TOOL,
    EXPORT_DATASET_FILE,
    EXPORT_TRADES_TO_EXCEL,
    GENERATE_DOCX_REPORT,
    GENERATE_PPTX_DECK,
    GENERATE_TEARSHEET_REPORT,
    GET_GRADUATION_STATUS_TOOL,
    GET_LATENCY_BREAKDOWN,
    GET_MT5_BROKER_LOGS_TOOL,
    GET_MT5_DEAL_HISTORY_TOOL,
    GET_MT5_ORDER_HISTORY_TOOL,
    GET_MT5_TERMINAL_INFO_TOOL,
    GET_SERVER_TELEMETRY,
    GROUND_AI_MODEL_TOOL,
    INSPECT_AI_CATALOG_TOOL,
    INSPECT_MONIKA_RUNTIME_TOOL,
    LIST_SAVED_SCRIPTS,
    MANAGE_AI_PROVIDER_TOOL,
    OPTIMIZE_STRATEGY_PARAMETERS_TOOL,
    QUERY_DATABASE_SQL,
    READ_SYSTEM_LOGS_TOOL,
    REGISTER_AI_MODEL_TOOL,
    REMOVE_AI_MODEL_TOOL,
    RESTART_MT5_SERVICE_TOOL,
    RUN_ANALYTICAL_QUERY,
    RUN_MODEL_BENCHMARK_TOOL,
    RUN_PARAMETER_PLATEAU_OPTIMIZATION,
    RUN_SAVED_SCRIPT,
    RUN_WALK_FORWARD_ANALYSIS,
    RUN_WALK_FORWARD_OPTIMIZATION_TOOL,
    SAVE_SCRIPT,
    SWITCH_AGENT_MODEL_TOOL,
    SYNC_PROVIDER_MODELS_TOOL,
    TERMINAL_TOOL,
    TODO_WRITE,
    UI_BRIDGE_TOOL,
    UPDATE_CONFIG_PARAMETER_TOOL,
)
from monika.application.analysis.tools.definitions.base import _tool

GET_SYSTEM_HEALTH = _tool(
    name="get_system_health",
    description=(
        "Fetch comprehensive system health status: cycle scheduler status, last cycle run timestamp, "
        "risk circuit breaker / paused status, active scrapers health, MT5 connection status, and recent error count."
    ),
    properties={},
    required=[],
)


GET_TOKEN_USAGE_AND_COSTS = _tool(
    name="get_token_usage_and_costs",
    description=(
        "Fetch AI token consumption and estimated API costs for today and past days across models and task roles."
    ),
    properties={
        "days_back": {
            "type": "integer",
            "description": "Number of days back to report. Default: 1 (today).",
        },
    },
    required=[],
)


INSPECT_DATABASE_SCHEMA = _tool(
    name="inspect_database_schema",
    description=(
        "Inspect database tables and schema structure. Exclusively available to Admin. "
        "Returns list of all available tables in the database with their columns, primary keys, and types. "
        "Provide table_name to view detailed column definitions for a specific table, or omit to list all available tables."
    ),
    properties={
        "table_name": {
            "type": "string",
            "description": "Optional specific table name (e.g. 'system_config', 'positions', 'paper_trade_records', 'trade_triggers') to inspect in detail.",
        }
    },
    required=[],
)


READ_DATABASE_RECORDS = _tool(
    name="read_database_records",
    description=(
        "Query records from any database table. Exclusively available to Admin. "
        "Returns formatted records with sensitive fields masked. "
        "Supports equality filtering, sorting, pagination, and column selection. Read-only operation."
    ),
    properties={
        "table_name": {
            "type": "string",
            "description": "Name of the table to query (e.g. 'system_config', 'positions', 'paper_trade_records', 'trade_triggers').",
        },
        "filters": {
            "type": "object",
            "description": "Optional key-value equality filters, e.g. {'symbol': 'EURUSD', 'status': 'open'} or {'key': 'trailing_stop'}.",
        },
        "columns": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Optional list of column names to retrieve. If omitted, returns all columns.",
        },
        "order_by": {
            "type": "string",
            "description": "Optional column name to sort by, with optional 'asc' or 'desc', e.g. 'created_at desc' or 'id desc'.",
        },
        "limit": {"type": "integer", "description": "Maximum number of records to return (default 10, max 50)."},
        "offset": {"type": "integer", "description": "Number of records to skip for pagination (default 0)."},
    },
    required=["table_name"],
)


EXECUTE_ANALYSIS_CODE = _tool(
    name="execute_analysis_code",
    description=(
        "Execute a Python script in an isolated sandbox to perform batch read/compute data operations efficiently. "
        "The script has access to a sandboxed 'tools' object exposing strictly allowlisted read-only and "
        "pure-compute tools (e.g. tools.get_price_history, tools.get_technical_indicators, tools.get_chart, "
        "tools.get_market_quote, tools.run_strategy_backtest, tools.evaluate_custom_indicator, "
        "tools.run_monte_carlo_simulation, tools.calculate_position_size, and read-only GET/discover tools.monika_api). "
        "Print final structured results to stdout as JSON."
    ),
    properties={
        "code": {
            "type": "string",
            "description": (
                "Python code to execute using allowlisted sandbox tools such as "
                "tools.get_chart(symbol='EURUSD', timeframe='H4'), tools.get_market_quote(symbol='EURUSD'), "
                "tools.get_price_history(symbol='EURUSD', timeframe='H4'), or "
                "tools.evaluate_custom_indicator(indicator='rsi', prices=[...])."
            ),
        },
    },
    required=["code"],
)


RETRIEVE_SPILLED_CONTEXT = _tool(
    name="retrieve_spilled_context",
    description=(
        "Retrieve spilled tool observations or large context blobs from PostgreSQL or disk caches. "
        "Pass `blob_id` (from `_spill_ref`, e.g. 'spill_1234abcd' or 'db://spill/spill_1234abcd') or `file_path` "
        "to paginate via offset/max_chars or line_offset/line_limit, or pass `grep_pattern` (with or without `blob_id` "
        "to search across active session spilled blobs)."
    ),
    properties={
        "blob_id": {
            "type": "string",
            "description": "The blob pointer, identifier, or file path (from `_spill_ref`, e.g. 'spill_1234abcd', 'db://spill/spill_1234abcd', or 'data/tool_spill/foo.json'). Optional if `grep_pattern` is provided.",
        },
        "file_path": {
            "type": "string",
            "description": "Direct file path to the spilled output file on disk (alias for blob_id).",
        },
        "path": {
            "type": "string",
            "description": "Direct file path to the spilled output file on disk (alias for blob_id).",
        },
        "storage_key": {
            "type": "string",
            "description": "Backward-compatible alias for blob_id.",
        },
        "offset": {
            "type": "integer",
            "description": "Starting character offset for pagination (default 0).",
        },
        "max_chars": {
            "type": "integer",
            "description": "Maximum characters to retrieve (default 4000, max 15000).",
        },
        "limit": {
            "type": "integer",
            "description": "Generic limit on lines or characters to retrieve (alias for line_limit or max_chars).",
        },
        "grep_pattern": {
            "type": "string",
            "description": "Optional regex or substring pattern to search lines within the spilled content (searches across active session blobs if blob_id is omitted).",
        },
        "line_offset": {
            "type": "integer",
            "description": "Starting line offset (0-based) for line pagination.",
        },
        "line_limit": {
            "type": "integer",
            "description": "Maximum number of lines to retrieve when using line pagination (1-500).",
        },
    },
    required=[],
)


DELEGATE_SPECIALIST_ANALYSIS = _tool(
    name="delegate_specialist_analysis",
    description=(
        "Delegate deep specialized analysis to an isolated subagent. "
        "The specialist runs with isolated context, avoiding parent history pollution, "
        "and returns a structured analytical summary. "
        "Roles: 'macro_specialist', 'technical_specialist', 'sentiment_specialist', 'risk_specialist'."
    ),
    properties={
        "specialist_role": {
            "type": "string",
            "enum": ["macro_specialist", "technical_specialist", "sentiment_specialist", "risk_specialist"],
            "description": "Specialist subagent role to execute.",
        },
        "task_prompt": {
            "type": "string",
            "description": "Concrete prompt detailing the specialized task to analyze.",
        },
        "symbol": {
            "type": "string",
            "description": "Optional trading instrument symbol (e.g. 'EURUSD', 'XAUUSD').",
        },
    },
    required=["specialist_role", "task_prompt"],
)


SKILLS_LIST_TOOL = _tool(
    name="skills_list",
    description=(
        "List all available institutional trading playbooks, analytical frameworks, and tactical skills. "
        "Returns skill names, categories, and concise capability summaries. "
        "Use this to discover specialized frameworks without prompt token bloat."
    ),
    properties={},
    required=[],
)


SKILL_VIEW_TOOL = _tool(
    name="skill_view",
    description=(
        "Retrieve and view the full content and operational guidelines of a specific trading skill or playbook by name. "
        "Available skills include: 'central_banks_framework', 'event_probability_playbook', 'smc_ict_playbook', "
        "'macro_analysis_framework', 'market_dynamics_framework', 'adjudication_framework', etc."
    ),
    properties={
        "skill_name": {
            "type": "string",
            "description": "Exact name of the skill or playbook to inspect (without .md extension).",
        }
    },
    required=["skill_name"],
)


CREATE_SKILL_TOOL = _tool(
    name="create_skill",
    description=(
        "Create, author, and register a new persistent trading skill or playbook markdown file in the runtime skills directory. "
        "Use when user asks to create a new skill, save an identified edge/pattern into a playbook, or distill learnings into a reusable skill."
    ),
    properties={
        "skill_name": {
            "type": "string",
            "description": "Identifier for the skill (e.g. 'gold_london_sweep_playbook', 'orderblock_reversal').",
        },
        "content": {
            "type": "string",
            "description": "Complete markdown instructions, entry/exit criteria, and rules for the skill.",
        },
        "category": {
            "type": "string",
            "description": "Category for the skill: 'trading', 'tactical', 'macro', 'technical', 'discipline'. Default: 'trading'.",
        },
        "description": {
            "type": "string",
            "description": "Short 1-sentence description or summary of the skill.",
        },
    },
    required=["skill_name", "content"],
)


BIND_SKILL_TO_AGENTS_TOOL = _tool(
    name="bind_skill_to_agents",
    description=(
        "Bind an existing or newly created skill/playbook directly to specific agent roles (e.g. 'specialist_technical', "
        "'specialist_macro', 'risk_officer', 'deep_research', 'monika') so the full Tier-2 skill instructions are injected "
        "into those agents' prompts automatically."
    ),
    properties={
        "skill_name": {
            "type": "string",
            "description": "Slug/name of the skill to bind (without .md extension).",
        },
        "agent_roles": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Target agent roles to bind (e.g. ['specialist_technical', 'deep_research']).",
        },
        "mode": {
            "type": "string",
            "enum": ["add", "replace", "remove"],
            "description": "Binding update mode: 'add' (default), 'replace', or 'remove'.",
        },
    },
    required=["skill_name", "agent_roles"],
)


MANAGE_CRON = _tool(
    name="manage_cron",
    description=(
        "Schedules, lists, or removes dynamic recurring cron tasks or reminders. "
        "Use when the operator asks to schedule a recurring scan, report, or reminder."
    ),
    properties={
        "action": {"type": "string", "enum": ["add", "list", "remove", "clear"], "description": "Action to perform"},
        "name": {"type": "string", "description": "Unique identifier name for the cron job."},
        "cron_expression": {
            "type": "string",
            "description": "Standard 5-part cron expression (e.g. '0 9 * * 1-5', '*/30 * * * *').",
        },
        "instruction": {"type": "string", "description": "The command, prompt, or instruction to execute on schedule."},
        "description": {"type": "string", "description": "Optional memo/description."},
    },
    required=["action"],
)


TRIGGER_LEARNING_CYCLE = _tool(
    name="trigger_learning_cycle",
    description=(
        "Trigger the system self-reflection and learning loop: reviews recent closed trades, identifies error patterns, "
        "synthesizes negative constraints, and updates institutional playbooks."
    ),
    properties={
        "days_back": {"type": "integer", "description": "Lookback days for reflection (default: 7)."},
    },
    required=[],
)


RUN_SYSTEM_DOCTOR_CHECK = _tool(
    name="run_system_doctor_check",
    description=(
        "Run comprehensive system doctor diagnostic check verifying directories, API keys, MT5 terminal bridge, database tables, and scrapers."
    ),
    properties={
        "live_probes": {
            "type": "boolean",
            "description": "Whether to perform live network/broker probes (APIs, MT5, Redis). Default: false (offline diagnostic).",
        }
    },
    required=[],
)


EXPORT_HISTORICAL_DATA_CSV = _tool(
    name="export_historical_data_csv",
    description=(
        "Export historical OHLCV candle data to a CSV file on disk for external backtesting and quant research."
    ),
    properties={
        "symbol": {"type": "string", "description": "Trading pair symbol (e.g. 'EURUSD', 'XAUUSD')."},
        "timeframe": {"type": "string", "description": "Candle timeframe ('M15', 'H1', 'H4', 'D1'). Default: 'H1'."},
        "days_back": {"type": "integer", "description": "Number of days of historical data to export (default: 30)."},
        "output_filename": {"type": "string", "description": "Optional custom filename for the CSV."},
    },
    required=["symbol"],
)


TRIGGER_MARKET_SCAN = _tool(
    name="trigger_market_scan",
    description=(
        "Trigger ad-hoc market opportunity scan across symbols and return top ranked trade recommendations based on current market regime and macro conditions."
    ),
    properties={
        "symbols": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Optional list of symbols to scan. Defaults to active asset universe.",
        },
        "force": {"type": "boolean", "description": "Force fresh scan even if cached brief exists."},
    },
    required=[],
)


RUN_STRATEGY_BACKTEST = _tool(
    name="run_strategy_backtest",
    description=(
        "Run isolated point-in-time strategy backtest on historical OHLCV data. "
        "Returns: total trades, win rate %, profit factor, Sharpe ratio, Sortino ratio, max drawdown %, and sample trade list."
    ),
    properties={
        "symbol": {"type": "string", "description": "Symbol to test (e.g. 'EURUSD', 'XAUUSD', 'BTCUSD')."},
        "timeframe": {"type": "string", "description": "Timeframe ('H1', 'H4', 'M15'). Default: 'H1'."},
        "strategy": {
            "type": "string",
            "description": "Strategy name (e.g. 'smc_fvg', 'btc_donchian_breakout', 'gap_fade', 'xau_trend', 'tsm_momentum', 'tri_convergent').",
        },
        "days_back": {"type": "integer", "description": "Lookback historical window in days (default: 90)."},
    },
    required=["symbol"],
)


GET_PNL_SUMMARY = _tool(
    name="get_pnl_summary",
    description=(
        "Retrieve aggregated profit/loss summary for real and paper trades across horizons: "
        "today, this week (Monday to now), this month, and all-time. "
        "Includes total PnL ($), trade counts, win rate %, and win/loss breakdown."
    ),
    properties={
        "horizons": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Optional list of horizons to query (e.g. ['today', 'this_week', 'this_month']). Defaults to all.",
        },
    },
    required=[],
)


RUN_ADHOC_SYMBOL_DEBATE = _tool(
    name="run_adhoc_symbol_debate",
    description=(
        "Trigger an ad-hoc Multi-Agent Debate session (Bull Specialist vs Bear Specialist vs Investment Judge) "
        "for a specific symbol to evaluate conflicting structural, fundamental, and quantitative evidence."
    ),
    properties={
        "symbol": {"type": "string", "description": "The asset symbol to debate (e.g. 'XAUUSD', 'EURUSD', 'BTCUSD')."},
    },
    required=["symbol"],
)


RUN_HOSTILE_STRESS_TEST = _tool(
    name="run_hostile_stress_test",
    description=(
        "Run Hostile Market Feed Wire Probes and RiskGate adversarial stress testing battery "
        "(flash crashes, spread blowouts, crossed book, stale feeds, zero-liquidity) to verify fail-closed protection."
    ),
    properties={
        "symbol": {"type": "string", "description": "Trading asset symbol to probe (default: 'EURUSD')."},
    },
    required=[],
)


GET_RECENT_SYSTEM_MESSAGES = _tool(
    name="get_recent_system_messages",
    description=(
        "Retrieve recent outbound system notifications, Daily Desk Reports, alerts, command outputs, "
        "and chart captions actually delivered to the caller's Telegram chat within the requested window. "
        "Always call this when the user asks about a previous report, notification, or message from Monika."
    ),
    properties={
        "category": {
            "type": "string",
            "description": (
                "Optional category filter: 'daily_desk_report', 'risk_alert', 'position_alert', "
                "'chart_artifact', 'news_alert', 'trade_proposal', or 'system_info'."
            ),
        },
        "query": {
            "type": "string",
            "description": "Optional search keywords inside message title or body (e.g. 'tearsheet', 'calendar').",
        },
        "hours": {
            "type": "integer",
            "description": "Lookback window in hours (default: 12, range: 1-168).",
        },
        "limit": {
            "type": "integer",
            "description": "Maximum number of recent messages to return (default: 5, range: 1-20).",
        },
    },
    required=[],
)


LIST_OPERATOR_COMMANDS = _tool(
    name="list_operator_commands",
    description=(
        "List verified live Telegram slash commands (/...), Monika CLI subcommands (monika ...), "
        "Web Dashboard Workspaces I-VII tabs, and REST API surfaces directly from the registered "
        "Single Source of Truth, filtered by caller RBAC role. Always call this before listing surfaces or commands."
    ),
    properties={
        "surface": {
            "type": "string",
            "enum": ["all", "telegram", "cli", "dashboard", "api"],
            "description": "Command/surface filter: 'all', 'telegram', 'cli', 'dashboard', or 'api'. Defaults to 'all'.",
        },
        "query": {
            "type": "string",
            "description": "Optional keyword filter across names, aliases, tabs, API prefixes, and descriptions.",
        },
    },
    required=[],
)


__all__ = [
    "ASK_QUESTION",
    "TODO_WRITE",
    "GET_SYSTEM_HEALTH",
    "GET_TOKEN_USAGE_AND_COSTS",
    "INSPECT_DATABASE_SCHEMA",
    "READ_DATABASE_RECORDS",
    "EXECUTE_ANALYSIS_CODE",
    "RETRIEVE_SPILLED_CONTEXT",
    "DELEGATE_SPECIALIST_ANALYSIS",
    "SKILLS_LIST_TOOL",
    "SKILL_VIEW_TOOL",
    "CREATE_SKILL_TOOL",
    "BIND_SKILL_TO_AGENTS_TOOL",
    "MANAGE_CRON",
    "TRIGGER_LEARNING_CYCLE",
    "RUN_SYSTEM_DOCTOR_CHECK",
    "EXPORT_HISTORICAL_DATA_CSV",
    "TRIGGER_MARKET_SCAN",
    "RUN_STRATEGY_BACKTEST",
    "GET_PNL_SUMMARY",
    "RUN_ADHOC_SYMBOL_DEBATE",
    "RUN_HOSTILE_STRESS_TEST",
    "RUN_ANALYTICAL_QUERY",
    "EXPORT_TRADES_TO_EXCEL",
    "GENERATE_DOCX_REPORT",
    "GENERATE_PPTX_DECK",
    "GENERATE_TEARSHEET_REPORT",
    "EXPORT_DATASET_FILE",
    "RUN_WALK_FORWARD_ANALYSIS",
    "RUN_PARAMETER_PLATEAU_OPTIMIZATION",
    "GET_GRADUATION_STATUS_TOOL",
    "READ_SYSTEM_LOGS_TOOL",
    "RESTART_MT5_SERVICE_TOOL",
    "SWITCH_AGENT_MODEL_TOOL",
    "UI_BRIDGE_TOOL",
    "UPDATE_CONFIG_PARAMETER_TOOL",
    "QUERY_DATABASE_SQL",
    "CAPTURE_TERMINAL_SCREENSHOT",
    "GET_SERVER_TELEMETRY",
    "INSPECT_MONIKA_RUNTIME_TOOL",
    "TERMINAL_TOOL",
    "COMPUTER_USE_TOOL",
    "BACKUP_DATABASE_TOOL",
    "COMPILE_MQL5_EA_TOOL",
    "GET_MT5_BROKER_LOGS_TOOL",
    "GET_MT5_DEAL_HISTORY_TOOL",
    "GET_MT5_ORDER_HISTORY_TOOL",
    "GET_MT5_TERMINAL_INFO_TOOL",
    "GET_LATENCY_BREAKDOWN",
    "BROWSER_TOOL",
    "SAVE_SCRIPT",
    "LIST_SAVED_SCRIPTS",
    "RUN_SAVED_SCRIPT",
    "RUN_WALK_FORWARD_OPTIMIZATION_TOOL",
    "OPTIMIZE_STRATEGY_PARAMETERS_TOOL",
    "RUN_MODEL_BENCHMARK_TOOL",
    "EVALUATE_DEBATE_EFFICACY_TOOL",
    "GET_RECENT_SYSTEM_MESSAGES",
    "LIST_OPERATOR_COMMANDS",
    "INSPECT_AI_CATALOG_TOOL",
    "GROUND_AI_MODEL_TOOL",
    "SYNC_PROVIDER_MODELS_TOOL",
    "REGISTER_AI_MODEL_TOOL",
    "REMOVE_AI_MODEL_TOOL",
    "MANAGE_AI_PROVIDER_TOOL",
]
