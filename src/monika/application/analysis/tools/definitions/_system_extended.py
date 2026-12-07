# ==============================================================================
# File: application/analysis/tools/definitions/_system_extended.py
# ==============================================================================

"""
Extended system analytics, reporting, terminal, browser, script persistence,
quant optimization, and interactive tool definitions.
"""

from __future__ import annotations

from monika.application.analysis.tools.definitions.base import _tool
from monika.application.analysis.tools.definitions._model_catalog import (
    GROUND_AI_MODEL_TOOL,
    INSPECT_AI_CATALOG_TOOL,
    MANAGE_AI_PROVIDER_TOOL,
    REGISTER_AI_MODEL_TOOL,
    REMOVE_AI_MODEL_TOOL,
    SYNC_PROVIDER_MODELS_TOOL,
)

RUN_ANALYTICAL_QUERY = _tool(
    name="run_analytical_query",
    description=(
        "Execute safe, parameterized analytical aggregation query on historical trade performance, "
        "regime expectancy, holding times, session win-rates, MAE/MFE distribution, and slippage. "
        "Use this for post-mortems, institutional performance auditing, and statistical breakdowns."
    ),
    properties={
        "metric": {
            "type": "string",
            "enum": [
                "win_rate",
                "profit_factor",
                "sharpe_ratio",
                "expectancy_usd",
                "mae_mfe_distribution",
                "holding_time",
                "rejection_summary",
                "slippage_summary",
                "overview",
            ],
            "description": "Metric to calculate (default: 'overview').",
        },
        "group_by": {
            "type": "string",
            "enum": [
                "session",
                "market_regime",
                "symbol",
                "decision_source",
                "risk_reward_bucket",
                "hour",
                "hour_wib",
                "hour_utc",
                "none",
            ],
            "description": "Grouping dimension (e.g. 'session', 'market_regime', 'hour', 'hour_wib').",
        },
        "days_back": {
            "type": "integer",
            "description": "Lookback window in days (default: 90).",
        },
        "symbol": {
            "type": "string",
            "description": "Optional symbol filter (e.g. 'XAUUSD', 'EURUSD').",
        },
        "min_rr": {
            "type": "number",
            "description": "Optional minimum risk-to-reward ratio filter (e.g. 2.0, 2.5).",
        },
    },
    required=["metric"],
)


EXPORT_TRADES_TO_EXCEL = _tool(
    name="export_trades_to_excel",
    description="Export completed trade history, holding durations, commissions, and PnL to formatted Excel (.xlsx) file.",
    properties={
        "limit": {"type": "integer", "description": "Maximum number of recent trades to export (default: 200)."},
        "filename": {
            "type": "string",
            "description": "Optional output Excel filename (default: trades_export_<timestamp>.xlsx).",
        },
    },
    required=[],
)


GENERATE_DOCX_REPORT = _tool(
    name="generate_docx_report",
    description="Generate institutional Word (.docx) performance report with quantitative tables, risk metrics, and LLM narrative.",
    properties={
        "title": {"type": "string", "description": "Report title header."},
        "narrative": {"type": "string", "description": "Comprehensive LLM executive narrative synthesis."},
        "filename": {"type": "string", "description": "Optional output filename."},
    },
    required=[],
)


GENERATE_PPTX_DECK = _tool(
    name="generate_pptx_deck",
    description="Generate PowerPoint (.pptx) presentation pitch deck covering multi-agent trading performance and architecture.",
    properties={
        "title": {"type": "string", "description": "Title of presentation deck."},
        "subtitle": {"type": "string", "description": "Subtitle on title slide."},
        "filename": {"type": "string", "description": "Optional output filename."},
    },
    required=[],
)


GENERATE_TEARSHEET_REPORT = _tool(
    name="generate_tearsheet_report",
    description="Generate institutional HTML / PDF performance tearsheet from trading record database.",
    properties={
        "format": {"type": "string", "enum": ["html", "pdf"], "description": "Output format ('html' or 'pdf')."},
        "title": {"type": "string", "description": "Title header for tearsheet."},
    },
    required=[],
)


EXPORT_DATASET_FILE = _tool(
    name="export_dataset_file",
    description="Export database records (paper_trades, asset_analyses, chronicle) to CSV or Apache Parquet file for quantitative analysis.",
    properties={
        "table_name": {
            "type": "string",
            "enum": ["paper_trades", "asset_analyses", "chronicle"],
            "description": "Target database table.",
        },
        "format": {"type": "string", "enum": ["csv", "parquet"], "description": "File format ('csv' or 'parquet')."},
    },
    required=["table_name"],
)


RUN_WALK_FORWARD_ANALYSIS = _tool(
    name="run_walk_forward_analysis",
    description="Run Walk-Forward Analysis (WFA) on trading strategy to evaluate out-of-sample statistical robustness.",
    properties={
        "symbol": {"type": "string", "description": "Trading asset symbol (e.g. 'EURUSD', 'BTCUSD')."},
        "strategy": {"type": "string", "description": "Strategy name to backtest."},
        "n_folds": {"type": "integer", "description": "Number of walk-forward rolling folds (default: 4)."},
    },
    required=["symbol"],
)


RUN_PARAMETER_PLATEAU_OPTIMIZATION = _tool(
    name="run_parameter_plateau_optimization",
    description="Run Parameter Flat Plateau Optimization to find robust, curve-fitting-resistant parameter regions.",
    properties={
        "symbol": {"type": "string", "description": "Trading asset symbol (e.g. 'EURUSD')."},
        "n_trials": {"type": "integer", "description": "Number of optimization trials (default: 25)."},
    },
    required=["symbol"],
)


GET_GRADUATION_STATUS_TOOL = _tool(
    name="get_graduation_status",
    description="Evaluate trader's paper trading graduation progress toward live qualification (trades count, win rate, profit factor, max drawdown).",
    properties={},
    required=[],
)


READ_SYSTEM_LOGS_TOOL = _tool(
    name="read_system_logs",
    description="Safely read recent system activity logs from monika.log with optional line count and query filter.",
    properties={
        "file_name": {"type": "string", "description": "Log file name (default 'monika.log')."},
        "lines": {"type": "integer", "description": "Number of lines to read (default 50, max 200)."},
        "filter_query": {"type": "string", "description": "Optional search term to filter log lines."},
    },
    required=[],
)


RESTART_MT5_SERVICE_TOOL = _tool(
    name="restart_mt5_service",
    description="Safely cycle and restart the MT5 connection/service bridge to recover from hangs or timeouts.",
    properties={
        "force": {
            "type": "boolean",
            "description": "Force reconnect even if currently reported as connected. Default: true.",
        },
        "reason": {"type": "string", "description": "Reason for restarting MT5 connection (for audit logs)."},
    },
    required=[],
)


UPDATE_CONFIG_PARAMETER_TOOL = _tool(
    name="update_config_parameter",
    description="Safely update a configuration parameter in settings.yaml using atomic writes (e.g. 'trading.risk.risk_percent_per_trade').",
    properties={
        "key": {
            "type": "string",
            "description": "Dot-separated configuration key path (e.g. 'trading.risk.risk_percent_per_trade' or 'paper_trading.enabled').",
        },
        "value": {"type": "string", "description": "New value to set (will be auto-cast to number, bool, or string)."},
        "reason": {"type": "string", "description": "Reason for the configuration change (for audit logs)."},
    },
    required=["key", "value"],
)


INSPECT_MONIKA_RUNTIME_TOOL = _tool(
    name="inspect_monika_runtime",
    description=(
        "Read-only live introspection into Monika's runtime state: secret-redacted config + RiskConfig bounds, "
        "active LLM models/roles/quotas/cooldowns, system health, error/slow trace spans, plugins, MCP clients, "
        "skills, missions, and operator surfaces (Dashboard panels, WS, Telegram, CLI)."
    ),
    properties={
        "section": {
            "type": "string",
            "enum": [
                "summary",
                "config",
                "models",
                "health",
                "traces",
                "plugins",
                "mcp",
                "skills",
                "missions",
                "surfaces",
            ],
            "description": "Target runtime slice to inspect (default: 'summary').",
        },
        "query": {
            "type": "string",
            "description": "Optional substring filter within the selected section (e.g. 'risk', 'gemini', 'error').",
        },
    },
    required=[],
)


SWITCH_AGENT_MODEL_TOOL = _tool(
    name="switch_agent_model",
    description=(
        "Switch the active LLM model (and optional thinking level) for one or more canonical task roles "
        "with model-class compatibility validation (decision vs generation vs transcription), "
        "atomic settings.yaml persistence, runtime hot-reload, and live dashboard broadcast."
    ),
    properties={
        "model_id": {
            "type": "string",
            "description": "Cataloged LLM model identifier (e.g. 'claude-opus-5.5', 'gemini-4-hydrogen').",
        },
        "target_roles": {
            "type": "string",
            "description": (
                "Target task role or semantic alias: e.g. 'modelmu'/'chat' (updates chat_medium + chat_deep), "
                "'agen fundamental' (stage1_fundamental), 'chat_fast', 'chat_medium', 'chat_deep', 'debate_judge'."
            ),
        },
        "slot": {
            "type": "string",
            "enum": ["primary", "fallback", "fallback_1", "fallback_2", "fallback_3", "fallback_4"],
            "description": "Role slot to update (defaults to 'primary').",
        },
        "thinking": {
            "type": "string",
            "enum": ["none", "minimal", "low", "medium", "high", "max"],
            "description": "Optional reasoning/thinking tier override (inherits or defaults to 'medium' if omitted).",
        },
        "provider": {
            "type": "string",
            "description": "Optional provider name (required only when auto_catalog=True for custom models).",
        },
        "auto_catalog": {
            "type": "boolean",
            "description": "Set True together with provider only when registering a brand-new uncataloged custom model.",
        },
        "reason": {"type": "string", "description": "Operator audit reason for switching the model."},
    },
    required=["model_id"],
)


UI_BRIDGE_TOOL = _tool(
    name="ui_bridge",
    description=(
        "Safely control the Monika React Dashboard UI using structured allowlisted commands "
        "(set_theme, navigate_tab, set_chart_view, toggle_indicator, capture_chart_canvas, "
        "refresh_drawings, get_ui_state) with live WebSocket ACK and atomic headless ui_preferences persistence."
    ),
    properties={
        "action": {
            "type": "string",
            "enum": [
                "set_theme",
                "navigate_tab",
                "set_chart_view",
                "toggle_indicator",
                "capture_chart_canvas",
                "refresh_drawings",
                "get_ui_state",
            ],
            "description": "Allowlisted UI command action to perform.",
        },
        "theme": {
            "type": "string",
            "enum": ["light", "dark"],
            "description": "Theme mode when action='set_theme'.",
        },
        "tab": {
            "type": "string",
            "description": "Target dashboard tab ID/alias when action='navigate_tab' (e.g. 'trading_terminal').",
        },
        "symbol": {
            "type": "string",
            "description": "Trading symbol for chart actions (e.g. 'EURUSD', 'XAUUSD').",
        },
        "timeframe": {
            "type": "string",
            "enum": ["M1", "M5", "M15", "M30", "H1", "H4", "D1", "W1", "MN1"],
            "description": "Chart timeframe for set_chart_view or refresh_drawings.",
        },
        "indicator": {
            "type": "string",
            "description": "Indicator name when action='toggle_indicator' (e.g. 'ema', 'rsi', 'macd', 'smc_bos').",
        },
        "enabled": {
            "type": "boolean",
            "description": "Optional explicit on/off boolean when action='toggle_indicator'.",
        },
    },
    required=["action"],
)


QUERY_DATABASE_SQL = _tool(
    name="query_database_sql",
    description="Execute read-only SELECT query directly on PostgreSQL database with safety guardrails and 50 row limit (Admin only).",
    properties={
        "sql": {
            "type": "string",
            "description": "Read-only SELECT SQL statement (e.g. 'SELECT * FROM paper_trade_records WHERE pnl_pct > 0 ORDER BY id DESC LIMIT 10')",
        }
    },
    required=["sql"],
)


CAPTURE_TERMINAL_SCREENSHOT = _tool(
    name="capture_terminal_screenshot",
    description="Captures live terminal/desktop screenshot or renders high-fidelity visual status card delivered directly to chat.",
    properties={},
    required=[],
)


GET_SERVER_TELEMETRY = _tool(
    name="get_server_telemetry",
    description="Retrieve live server hardware telemetry (CPU, RAM, disk space, host uptime, top background process PIDs).",
    properties={},
    required=[],
)


TERMINAL_TOOL = _tool(
    name="terminal",
    description="Execute command line shell commands in workspace environment or check background processes.",
    properties={
        "command": {"type": "string", "description": "The shell command string to execute."},
        "workdir": {"type": "string", "description": "Optional working directory."},
        "timeout": {"type": "number", "description": "Timeout in seconds (default 60)."},
        "background": {"type": "boolean", "description": "Run command asynchronously in background if True."},
    },
    required=["command"],
)


COMPUTER_USE_TOOL = _tool(
    name="computer_use",
    description="Interact with desktop GUI applications via screenshot, mouse clicks, keystrokes, and text typing.",
    properties={
        "action": {
            "type": "string",
            "enum": ["screenshot", "mouse_move", "left_click", "right_click", "type_text", "key_press"],
            "description": "GUI action to perform.",
        },
        "coordinate": {
            "type": "array",
            "items": {"type": "integer"},
            "description": "Screen or window [x, y] coordinates ([0, 999] normalized or physical pixels).",
        },
        "text": {"type": "string", "description": "Text to type into active window."},
        "key": {"type": "string", "description": "Key to press (e.g. 'enter', 'tab', 'f9', 'ctrl+s')."},
        "target_window": {
            "type": "string",
            "description": "Optional window title substring to focus and scope coordinates/screenshots to.",
        },
        "snapshot_id": {
            "type": "string",
            "description": "Optional snapshot_id returned by a prior screenshot to verify UI state freshness.",
        },
    },
    required=["action"],
)


BACKUP_DATABASE_TOOL = _tool(
    name="backup_database",
    description="Trigger an on-demand compressed PostgreSQL database backup via pg_dump to the backups/ directory (Admin only).",
    properties={
        "force": {
            "type": "boolean",
            "description": "Force backup even if automated backup is disabled in settings.yaml (default: true).",
        }
    },
    required=[],
)


COMPILE_MQL5_EA_TOOL = _tool(
    name="compile_mql5_ea",
    description="Compile an MQL5 source file (.mq5) into executable binary (.ex5) using metaeditor64.exe headless compiler.",
    properties={"source_path": {"type": "string", "description": "Path to the .mq5 source file to compile."}},
    required=["source_path"],
)


GET_MT5_BROKER_LOGS_TOOL = _tool(
    name="get_mt5_broker_logs",
    description="Read and search daily text logs from both MetaTrader 5 terminal Logs/ and MQL5/Logs/ (EA execution logs) across all detected terminal/portable data directories.",
    properties={
        "lines": {
            "type": "integer",
            "description": "Number of recent matching lines to return (default 100, max 1000).",
        },
        "date": {
            "type": "string",
            "description": "Optional log date in YYYYMMDD format (defaults to local/UTC current date).",
        },
        "source": {
            "type": "string",
            "enum": ["all", "terminal", "ea"],
            "description": "Log directory scope: 'terminal', 'ea' (MQL5/Logs), or 'all'. Default: 'all'.",
        },
        "pattern": {"type": "string", "description": "Optional case-insensitive text filter across log lines."},
        "symbol": {"type": "string", "description": "Optional symbol filter (e.g. 'BTCUSD')."},
        "ticket": {"type": "integer", "description": "Optional MT5 ticket number filter (e.g. 2097919498)."},
    },
    required=[],
)


GET_MT5_DEAL_HISTORY_TOOL = _tool(
    name="get_mt5_deal_history",
    description="Read executed deal history (entry/exit prices, volume, profit, swap, commission, closing reason, magic, comment) directly from MetaTrader 5 terminal.",
    properties={
        "days_back": {
            "type": "integer",
            "description": "Lookback window in days when date_from is omitted (default 30).",
        },
        "date_from": {"type": "string", "description": "Optional ISO-8601 start timestamp (UTC)."},
        "date_to": {"type": "string", "description": "Optional ISO-8601 end timestamp (UTC)."},
        "symbol": {"type": "string", "description": "Optional symbol filter (e.g. 'BTCUSD', 'XAUUSD')."},
        "ticket": {"type": "integer", "description": "Optional position, order, or deal ticket ID."},
        "limit": {"type": "integer", "description": "Maximum number of deals to return inline (default 100, max 500)."},
    },
    required=[],
)


GET_MT5_ORDER_HISTORY_TOOL = _tool(
    name="get_mt5_order_history",
    description="Read historical order records (filled, canceled, expired orders with setup/done times and state) directly from MetaTrader 5 terminal.",
    properties={
        "days_back": {
            "type": "integer",
            "description": "Lookback window in days when date_from is omitted (default 30).",
        },
        "date_from": {"type": "string", "description": "Optional ISO-8601 start timestamp (UTC)."},
        "date_to": {"type": "string", "description": "Optional ISO-8601 end timestamp (UTC)."},
        "symbol": {"type": "string", "description": "Optional symbol filter (e.g. 'BTCUSD')."},
        "ticket": {"type": "integer", "description": "Optional order or position ticket ID."},
        "limit": {
            "type": "integer",
            "description": "Maximum number of orders to return inline (default 100, max 500).",
        },
    },
    required=[],
)


GET_MT5_TERMINAL_INFO_TOOL = _tool(
    name="get_mt5_terminal_info",
    description="Inspect MetaTrader 5 terminal status, trade permissions (Algo Trading button status: Hijau vs Merah), and broker connection.",
    properties={},
    required=[],
)


GET_LATENCY_BREAKDOWN = _tool(
    name="get_latency_breakdown",
    description="Inspect internal system latency telemetry: MT5 order round-trip ping, SQLite/PostgreSQL query timings, and LLM inference response times.",
    properties={},
    required=[],
)


BROWSER_TOOL = _tool(
    name="browser",
    description="Headless/interactive Playwright stealth browser automation. Overcomes Cloudflare, anti-bot protections, JavaScript-rendered dashboards, and paywalls.",
    properties={
        "action": {
            "type": "string",
            "enum": ["open", "extract", "click", "type", "screenshot", "close"],
            "description": "Browser action to execute.",
        },
        "url": {"type": "string", "description": "Target webpage URL (required for 'open')."},
        "selector": {"type": "string", "description": "CSS selector or element text for extract, click, or type."},
        "text": {"type": "string", "description": "Text to input for 'type' action."},
    },
    required=["action"],
)


SAVE_SCRIPT = _tool(
    name="save_script",
    description="Save a custom Python analysis, backtest, or quantitative script to persistent storage (data/user_scripts/) for re-execution across sessions.",
    properties={
        "script_name": {
            "type": "string",
            "description": "Unique filename for the script (e.g. 'volatility_model.py').",
        },
        "code": {"type": "string", "description": "Executable Python code containing analysis logic."},
        "description": {"type": "string", "description": "Optional brief description of what the script does."},
    },
    required=["script_name", "code"],
)


LIST_SAVED_SCRIPTS = _tool(
    name="list_saved_scripts",
    description="List all persisted custom Python quantitative and backtest scripts saved in data/user_scripts/.",
    properties={},
    required=[],
)


RUN_SAVED_SCRIPT = _tool(
    name="run_saved_script",
    description="Execute a previously saved Python script from data/user_scripts/ in the sandboxed runtime and capture output.",
    properties={
        "script_name": {"type": "string", "description": "Name of the script to execute (e.g. 'volatility_model.py')."}
    },
    required=["script_name"],
)


RUN_WALK_FORWARD_OPTIMIZATION_TOOL = _tool(
    name="run_walk_forward_optimization",
    description="Run Walk-Forward Optimization across chronological folds with purge gaps and embargo to test for overfitting (Q102).",
    properties={
        "strategy": {"type": "string", "description": "Strategy identifier (e.g. 'smc_fvg', 'liquidity_sweep')."},
        "symbol": {"type": "string", "description": "Instrument symbol (e.g. 'EURUSD', 'XAUUSD')."},
        "n_folds": {"type": "integer", "description": "Number of rolling train/test folds (default: 4)."},
    },
    required=["strategy", "symbol"],
)


OPTIMIZE_STRATEGY_PARAMETERS_TOOL = _tool(
    name="optimize_strategy_parameters",
    description="Run a parameter grid-search backtest over a specified range to find optimal Profit Factor and Sharpe (Q111).",
    properties={
        "strategy": {"type": "string", "description": "Strategy name (e.g. 'smc_fvg')."},
        "symbol": {"type": "string", "description": "Instrument symbol (e.g. 'XAUUSD')."},
        "param_name": {"type": "string", "description": "Parameter name to optimize (e.g. 'atr_period')."},
        "min_val": {"type": "number", "description": "Starting parameter value."},
        "max_val": {"type": "number", "description": "Ending parameter value."},
        "step": {"type": "number", "description": "Step increment (default: 1)."},
    },
    required=["strategy", "symbol", "param_name", "min_val", "max_val"],
)


RUN_MODEL_BENCHMARK_TOOL = _tool(
    name="run_model_benchmark",
    description="Benchmark trading LLMs head-to-head via Alpha Arena Elo tournament on decision accuracy and latency (Q112).",
    properties={
        "models": {"type": "array", "items": {"type": "string"}, "description": "List of model IDs to test."},
        "rounds": {"type": "integer", "description": "Number of benchmark rounds (default: 3)."},
    },
    required=[],
)


EVALUATE_DEBATE_EFFICACY_TOOL = _tool(
    name="evaluate_debate_efficacy",
    description="Evaluate whether Bull vs Bear dialectical debate improved trade win rates and filtered out losing setups (Q140).",
    properties={"days_back": {"type": "integer", "description": "Lookback window in days (default: 90)."}},
    required=[],
)


TODO_WRITE = _tool(
    name="todo_write",
    description=(
        "Record and update a structured task checklist to plan multi-step work and track execution progress. "
        "Provide the complete list of tasks. While work remains, keep exactly one task 'in_progress'. "
        "Mark each task 'completed' as soon as its verification proof is obtained."
    ),
    properties={
        "todos": {
            "type": "array",
            "description": "The complete list of planned tasks.",
            "items": {
                "type": "object",
                "properties": {
                    "content": {"type": "string", "description": "Clear imperative action item."},
                    "status": {
                        "type": "string",
                        "enum": ["pending", "in_progress", "completed", "cancelled"],
                        "description": "Current status of this task.",
                    },
                },
                "required": ["content", "status"],
            },
        }
    },
    required=["todos"],
)


ASK_QUESTION = _tool(
    name="ask_question",
    description=(
        "Ask the user one or more multiple-choice questions to clarify requirements, resolve ambiguity, "
        "or obtain authorization before critical steps. Put the recommended answer first, prefixed with '(Recommended)'."
    ),
    properties={
        "questions": {
            "type": "array",
            "description": "List of 1 to 4 questions to ask the user.",
            "items": {
                "type": "object",
                "properties": {
                    "question": {
                        "type": "string",
                        "description": "The specific question text to ask.",
                    },
                    "options": {
                        "type": "array",
                        "description": "List of 2 to 6 multiple choice options. Put recommended option first prefixed with '(Recommended)'.",
                        "items": {"type": "string"},
                    },
                    "is_multi_select": {
                        "type": "boolean",
                        "description": "Whether the user can select multiple options. Default is false.",
                    },
                },
                "required": ["question", "options"],
            },
        }
    },
    required=["questions"],
)


__all__ = [
    "ASK_QUESTION",
    "BACKUP_DATABASE_TOOL",
    "BROWSER_TOOL",
    "CAPTURE_TERMINAL_SCREENSHOT",
    "COMPILE_MQL5_EA_TOOL",
    "COMPUTER_USE_TOOL",
    "EVALUATE_DEBATE_EFFICACY_TOOL",
    "EXPORT_DATASET_FILE",
    "EXPORT_TRADES_TO_EXCEL",
    "GENERATE_DOCX_REPORT",
    "GENERATE_PPTX_DECK",
    "GENERATE_TEARSHEET_REPORT",
    "GET_GRADUATION_STATUS_TOOL",
    "GET_LATENCY_BREAKDOWN",
    "GET_MT5_BROKER_LOGS_TOOL",
    "GET_MT5_DEAL_HISTORY_TOOL",
    "GET_MT5_ORDER_HISTORY_TOOL",
    "GET_MT5_TERMINAL_INFO_TOOL",
    "GET_SERVER_TELEMETRY",
    "GROUND_AI_MODEL_TOOL",
    "INSPECT_AI_CATALOG_TOOL",
    "INSPECT_MONIKA_RUNTIME_TOOL",
    "LIST_SAVED_SCRIPTS",
    "MANAGE_AI_PROVIDER_TOOL",
    "OPTIMIZE_STRATEGY_PARAMETERS_TOOL",
    "QUERY_DATABASE_SQL",
    "READ_SYSTEM_LOGS_TOOL",
    "REGISTER_AI_MODEL_TOOL",
    "REMOVE_AI_MODEL_TOOL",
    "RESTART_MT5_SERVICE_TOOL",
    "RUN_ANALYTICAL_QUERY",
    "RUN_MODEL_BENCHMARK_TOOL",
    "RUN_PARAMETER_PLATEAU_OPTIMIZATION",
    "RUN_SAVED_SCRIPT",
    "RUN_WALK_FORWARD_ANALYSIS",
    "RUN_WALK_FORWARD_OPTIMIZATION_TOOL",
    "SAVE_SCRIPT",
    "SWITCH_AGENT_MODEL_TOOL",
    "SYNC_PROVIDER_MODELS_TOOL",
    "TERMINAL_TOOL",
    "TODO_WRITE",
    "UI_BRIDGE_TOOL",
    "UPDATE_CONFIG_PARAMETER_TOOL",
]
