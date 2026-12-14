# ==============================================================================
# File: application/analysis/tools/definitions/_strategy_lab.py
# ==============================================================================

"""Tool definitions for Autonomous Missions, Strategy Lab, and MT5 Trader Toolkit."""

from __future__ import annotations

from monika.application.analysis.tools.definitions.base import _tool

START_AUTONOMOUS_MISSION = _tool(
    "start_autonomous_mission",
    "Start an autonomous multi-wave mission with durable budget, acceptance criteria, and goal deduplication.",
    {
        "goal": {"type": "string", "description": "Objective of the autonomous mission."},
        "archetype": {
            "type": "string",
            "enum": [
                "strategy_discovery",
                "mt5_performance_audit",
                "deep_research_deliverable",
                "coding_engineering",
                "general_autonomous",
            ],
            "description": "Mission archetype (default strategy_discovery).",
        },
        "criteria": {
            "type": "object",
            "description": "Optional MissionAcceptanceCriteria overrides (including contract_items, workspace_root, require_independent_evaluator).",
        },
        "budget": {"type": "object", "description": "Optional MissionBudgetPolicy overrides."},
        "origin_channel": {"type": "string", "description": "Origin channel (e.g. chat, telegram)."},
        "origin_chat_id": {"type": "string", "description": "Origin chat identifier."},
        "auto_launch": {"type": "boolean", "description": "Whether to launch background runner immediately."},
    },
    ["goal"],
)

GET_MISSION_STATUS = _tool(
    "get_mission_status",
    "Get autonomous mission status, recent waves, Pareto frontier, pending approvals, and remaining holdout budget.",
    {"mission_id": {"type": "string", "description": "Mission ID (e.g. msn_...)."}},
    ["mission_id"],
)

LIST_MISSIONS = _tool(
    "list_missions",
    "List autonomous missions optionally filtered by status.",
    {
        "statuses": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Optional list of MissionStatus values.",
        },
        "limit": {"type": "integer", "description": "Maximum missions to return (default 25)."},
    },
    [],
)

STEER_MISSION = _tool(
    "steer_mission",
    "Inject a mid-mission steering directive into a running or queued autonomous mission.",
    {
        "mission_id": {"type": "string", "description": "Mission ID to steer."},
        "instruction": {"type": "string", "description": "Steering instruction for the next wave."},
        "actor": {"type": "string", "description": "Actor name (default operator)."},
    },
    ["mission_id", "instruction"],
)

PAUSE_MISSION = _tool(
    "pause_mission",
    "Pause an active autonomous mission cleanly at its next checkpoint.",
    {"mission_id": {"type": "string", "description": "Mission ID to pause."}},
    ["mission_id"],
)

RESUME_MISSION = _tool(
    "resume_mission",
    "Resume a paused or interrupted autonomous mission.",
    {
        "mission_id": {"type": "string", "description": "Mission ID to resume."},
        "auto_launch": {"type": "boolean", "description": "Whether to launch runner immediately."},
    },
    ["mission_id"],
)

EXTEND_MISSION_BUDGET = _tool(
    "extend_mission_budget",
    "Extend wave, wall-clock hour, paid cost, or holdout audit ceilings for a mission.",
    {
        "mission_id": {"type": "string", "description": "Mission ID to extend."},
        "extra_waves": {"type": "integer", "description": "Additional waves (default 12)."},
        "extra_hours": {"type": "number", "description": "Additional wall-clock hours (default 2.0)."},
        "extra_paid_cost_usd": {"type": "number", "description": "Additional paid LLM budget USD (default 5.0)."},
        "extra_holdout_audits": {"type": "integer", "description": "Additional sealed holdout audits (default 3)."},
        "auto_resume": {"type": "boolean", "description": "Resume mission after extending budget."},
    },
    ["mission_id"],
)

CANCEL_MISSION = _tool(
    "cancel_mission",
    "Cancel an autonomous mission and terminate its active background runner task.",
    {"mission_id": {"type": "string", "description": "Mission ID to cancel."}},
    ["mission_id"],
)

INSPECT_HISTORICAL_DATA_COVERAGE = _tool(
    "inspect_historical_data_coverage",
    "Inspect local OHLCV bar count, date span, and 3-way split sufficiency for symbols and timeframes.",
    {
        "symbols": {"type": "array", "items": {"type": "string"}, "description": "Symbols to inspect."},
        "timeframes": {"type": "array", "items": {"type": "string"}, "description": "Timeframes to inspect."},
        "days": {"type": "integer", "description": "Lookback days (default 540)."},
        "min_required_weeks": {"type": "integer", "description": "Minimum weeks required (default 48)."},
    },
    ["symbols", "timeframes"],
)

SYNC_HISTORICAL_DATA_FOR_BACKTEST = _tool(
    "sync_historical_data_for_backtest",
    "Inspect OHLCV coverage and trigger backfill or fallback data fetch for insufficient targets.",
    {
        "symbols": {"type": "array", "items": {"type": "string"}, "description": "Symbols to sync."},
        "timeframes": {"type": "array", "items": {"type": "string"}, "description": "Timeframes to sync."},
        "days": {"type": "integer", "description": "Lookback days (default 540)."},
        "min_required_weeks": {"type": "integer", "description": "Minimum weeks required (default 48)."},
    },
    ["symbols", "timeframes"],
)

LIST_STRATEGY_INDICATORS = _tool(
    "list_strategy_indicators",
    "List all built-in causal technical indicators available for visual and Python custom strategies.",
    {},
    [],
)

LIST_CUSTOM_STRATEGIES = _tool(
    "list_custom_strategies",
    "List saved custom strategies from the Strategy Backtest Lab.",
    {"active_only": {"type": "boolean", "description": "Return only active strategies."}},
    [],
)

CREATE_OR_UPDATE_CUSTOM_STRATEGY = _tool(
    "create_or_update_custom_strategy",
    "Validate and create or update a custom strategy in visual or causal Python mode.",
    {
        "strategy_id": {"type": "string", "description": "Existing strategy ID to update (omit to create new)."},
        "name": {"type": "string", "description": "Strategy name."},
        "mode": {"type": "string", "enum": ["visual", "python"], "description": "Strategy definition mode."},
        "symbol": {"type": "string", "description": "Primary symbol (e.g. XAUUSD)."},
        "timeframe": {"type": "string", "description": "Primary timeframe (e.g. H1)."},
        "visual_rules": {"type": "object", "description": "Visual rules JSON when mode is visual."},
        "python_code": {"type": "string", "description": "Causal Python code when mode is python."},
        "description": {"type": "string", "description": "Optional strategy description."},
        "is_active": {"type": "boolean", "description": "Whether strategy is active."},
    },
    ["name", "mode"],
)

RUN_CUSTOM_STRATEGY_BACKTEST = _tool(
    "run_custom_strategy_backtest",
    "Run Stage-1 exploration backtest for a custom strategy (sealed holdout remains physically withheld).",
    {
        "strategy_id": {"type": "string", "description": "Custom strategy ID to backtest."},
        "days": {"type": "integer", "description": "Lookback days (default 90)."},
        "initial_equity": {"type": "number", "description": "Initial account equity USD (default 10000)."},
        "symbol_override": {"type": "string", "description": "Optional symbol override."},
        "timeframe_override": {"type": "string", "description": "Optional timeframe override."},
    },
    ["strategy_id"],
)

EVALUATE_STRATEGY_PORTFOLIO = _tool(
    "evaluate_strategy_portfolio",
    "Evaluate a multi-strategy portfolio on Stage-1 Exploration (IS + Walk-Forward Validation, no holdout).",
    {
        "streams": {
            "type": "array",
            "items": {"type": "object"},
            "description": "List of strategy stream dicts with strategy_id, symbol, timeframe, bars, signals.",
        },
        "risk_config": {"type": "object", "description": "Optional PortfolioRiskConfig fields."},
        "embargo_bars": {"type": "integer", "description": "Embargo gap bars between splits (default 24)."},
    },
    ["streams"],
)

AUDIT_CANDIDATE_ON_SEALED_HOLDOUT = _tool(
    "audit_candidate_on_sealed_holdout",
    "Consume one mission holdout audit slot, run Stage-2 sealed holdout + 8-point proof, and sign certification.",
    {
        "mission_id": {"type": "string", "description": "Mission ID owning the holdout audit budget."},
        "profile_id": {"type": "string", "description": "Candidate profile ID to certify."},
        "streams": {
            "type": "array",
            "items": {"type": "object"},
            "description": "List of strategy stream dicts with strategy_id, symbol, timeframe, bars, signals.",
        },
        "is_pf": {"type": "number", "description": "In-sample profit factor from Stage-1 exploration."},
        "n_trials_total": {"type": "integer", "description": "Total exploration trials run."},
        "n_distinct_families": {"type": "integer", "description": "Distinct strategy families explored."},
        "exploration_trial_srs": {
            "type": "array",
            "items": {"type": "number"},
            "description": "Sharpe ratios across exploration trials.",
        },
        "exploration_p_values": {
            "type": "array",
            "items": {"type": "number"},
            "description": "P-values across exploration trials.",
        },
        "strategy_code_hashes": {
            "type": "object",
            "description": "Map of strategy_id to SHA-256 code hash.",
        },
        "dataset_hash": {"type": "string", "description": "SHA-256 hash of dataset."},
        "data_source": {"type": "string", "description": "Dataset provenance label."},
        "risk_config": {"type": "object", "description": "Optional PortfolioRiskConfig fields."},
        "embargo_bars": {"type": "integer", "description": "Embargo gap bars (default 24)."},
    },
    ["mission_id", "profile_id", "streams", "is_pf"],
)

LIST_STRATEGY_PROFILES = _tool(
    "list_strategy_profiles",
    "List built-in and custom strategy profiles with custom flags and strategy IDs.",
    {},
    [],
)

CREATE_CUSTOM_STRATEGY_PROFILE = _tool(
    "create_custom_strategy_profile",
    "Validate CustomStrategyProfileSpec, verify HMAC-SHA256 certification, and persist custom profile.",
    {"profile": {"type": "object", "description": "CustomStrategyProfileSpec JSON payload."}},
    ["profile"],
)

PROPOSE_ACTIVATE_STRATEGY_PROFILE = _tool(
    "propose_activate_strategy_profile",
    "Verify certification and graduation mode, then create a HITL approval proposal to activate a profile.",
    {
        "profile_id": {"type": "string", "description": "Target strategy profile ID to propose."},
        "mission_id": {"type": "string", "description": "Optional mission ID for durable approval record."},
        "rationale": {"type": "string", "description": "Reason for proposing profile activation."},
    },
    ["profile_id"],
)

ROLLBACK_STRATEGY_PROFILE = _tool(
    "rollback_strategy_profile",
    "Propose or execute (when confirmed=true) rollback to the previous recorded strategy profile.",
    {
        "confirmed": {"type": "boolean", "description": "Set true only after explicit human HITL confirmation."},
        "mission_id": {"type": "string", "description": "Optional mission ID for durable approval record."},
        "target_path": {"type": "string", "description": "Optional settings.yaml path override."},
    },
    [],
)

AUDIT_MT5_EXECUTION_QUALITY = _tool(
    "audit_mt5_execution_quality",
    "Audit MT5 deal slippage, commission + swap % of gross profit, Wednesday triple-swap, and ECN vs Standard savings.",
    {
        "deals": {"type": "array", "items": {"type": "object"}, "description": "Optional MT5 deal records."},
        "days": {"type": "integer", "description": "Lookback days if fetching from store/broker (default 30)."},
    },
    [],
)

RUN_BEHAVIORAL_DISCIPLINE_AUDIT = _tool(
    "run_behavioral_discipline_audit",
    "Audit merged bot and manual MT5 deals for revenge trading, overtrading, session/weekday/WIB edge, and MAE/MFE.",
    {
        "deals": {"type": "array", "items": {"type": "object"}, "description": "Optional MT5 deal records."},
        "max_trades_per_day": {"type": "integer", "description": "Overtrading threshold per day (default 6)."},
        "revenge_window_minutes": {"type": "integer", "description": "Minutes after SL to flag revenge (default 15)."},
        "days": {"type": "integer", "description": "Lookback days if fetching from store (default 30)."},
    },
    [],
)

EVALUATE_PROP_FIRM_READINESS = _tool(
    "evaluate_prop_firm_readiness",
    "Evaluate prop-firm DD headroom, 30% consistency rule, min days, news compliance, and Monte Carlo pass odds.",
    {
        "preset": {
            "type": "string",
            "enum": ["ftmo", "fundednext", "the5ers", "custom"],
            "description": "Prop firm rule preset (default ftmo).",
        },
        "deals": {"type": "array", "items": {"type": "object"}, "description": "Closed trade deal records."},
        "initial_balance": {"type": "number", "description": "Account starting balance USD (default 100000)."},
        "current_equity": {"type": "number", "description": "Current account equity USD."},
        "high_water_mark": {"type": "number", "description": "Account equity high-water mark USD."},
        "daily_start_equity": {"type": "number", "description": "Equity at start of trading day USD."},
        "custom_rules": {"type": "object", "description": "Custom rule overrides when preset is custom."},
        "news_events": {"type": "array", "items": {"type": "object"}, "description": "High-impact news timestamps."},
    },
    [],
)

SCAN_WATCHLIST_SETUPS = _tool(
    "scan_watchlist_setups",
    "Scan watchlist or full broker MT5 liquid universe across H4/H1 multi-TF V7 setups, ATR R:R, spread survival, 9-cluster dedup, and news filter.",
    {
        "symbols": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Optional watchlist symbols to scan. Omit when using universe_mode='mt5_liquid'.",
        },
        "universe_mode": {
            "type": "string",
            "enum": ["mt5_liquid", "watchlist_only"],
            "description": "Symbol universe selection mode (default watchlist_only when symbols passed, mt5_liquid when omitted).",
        },
        "profile": {
            "type": "string",
            "enum": ["dual_tf_core", "all_4_multitf"],
            "description": "Scanner strategy profile (default dual_tf_core).",
        },
        "market_data": {
            "type": "object",
            "description": "Optional map of symbol -> {htf_bars, ltf_bars, spread_pips, pip_size}.",
        },
        "min_rr": {"type": "number", "description": "Minimum reward-to-risk ratio (default 1.5)."},
        "top_n": {"type": "integer", "description": "Maximum ranked setups to return (default 8)."},
        "news_blackout_symbols": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Symbols currently inside a high-impact news blackout window.",
        },
    },
    [],
)

SCHEDULE_PRE_NEWS_SHIELD = _tool(
    "schedule_pre_news_shield",
    "Build a pre-news blackout & position protection schedule for upcoming high-impact macro events or persist pre-news shield triggers.",
    {
        "events": {
            "type": "array",
            "items": {"type": "object"},
            "description": "Optional explicit list of upcoming news events.",
        },
        "symbols": {"type": "array", "items": {"type": "string"}, "description": "Watched symbols."},
        "symbol": {"type": "string", "description": "Single watched symbol when scheduling calendar-backed trigger."},
        "minutes_before": {"type": "integer", "description": "Blackout minutes before event (default 30)."},
        "minutes_after": {"type": "integer", "description": "Blackout minutes after event (default 15)."},
        "action_mode": {
            "type": "string",
            "enum": ["block_new_entries", "tighten_sl", "close_exposed"],
            "description": "Protective action mode (default block_new_entries).",
        },
        "event_title": {
            "type": "string",
            "description": "Explicit event title when scheduling single calendar trigger.",
        },
        "event_time": {"type": "string", "description": "Explicit ISO-8601 UTC event timestamp."},
        "lead_minutes": {
            "type": "integer",
            "description": "Lead minutes before event when auto-resolving calendar triggers (default 30).",
        },
        "lookahead_hours": {"type": "number", "description": "Calendar lookahead window in hours (default 48)."},
    },
    [],
)

MISSION_TOOLS: list[dict] = [
    START_AUTONOMOUS_MISSION,
    GET_MISSION_STATUS,
    LIST_MISSIONS,
    STEER_MISSION,
    PAUSE_MISSION,
    RESUME_MISSION,
    EXTEND_MISSION_BUDGET,
    CANCEL_MISSION,
]

STRATEGY_LAB_TOOLS: list[dict] = [
    INSPECT_HISTORICAL_DATA_COVERAGE,
    SYNC_HISTORICAL_DATA_FOR_BACKTEST,
    LIST_STRATEGY_INDICATORS,
    LIST_CUSTOM_STRATEGIES,
    CREATE_OR_UPDATE_CUSTOM_STRATEGY,
    RUN_CUSTOM_STRATEGY_BACKTEST,
    EVALUATE_STRATEGY_PORTFOLIO,
    AUDIT_CANDIDATE_ON_SEALED_HOLDOUT,
    LIST_STRATEGY_PROFILES,
    CREATE_CUSTOM_STRATEGY_PROFILE,
    PROPOSE_ACTIVATE_STRATEGY_PROFILE,
    ROLLBACK_STRATEGY_PROFILE,
]

MT5_TRADER_TOOLKIT_TOOLS: list[dict] = [
    AUDIT_MT5_EXECUTION_QUALITY,
    RUN_BEHAVIORAL_DISCIPLINE_AUDIT,
    EVALUATE_PROP_FIRM_READINESS,
    SCAN_WATCHLIST_SETUPS,
    SCHEDULE_PRE_NEWS_SHIELD,
]

ALL_MISSION_LAB_AND_MT5_TOOLS: list[dict] = [
    *MISSION_TOOLS,
    *STRATEGY_LAB_TOOLS,
    *MT5_TRADER_TOOLKIT_TOOLS,
]

__all__ = [
    "ALL_MISSION_LAB_AND_MT5_TOOLS",
    "MISSION_TOOLS",
    "MT5_TRADER_TOOLKIT_TOOLS",
    "STRATEGY_LAB_TOOLS",
]
