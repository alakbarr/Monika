# ==============================================================================
# File: core/config/_operator_surfaces.py
# ==============================================================================

"""Pure configuration specs for Monika Web Dashboard workspaces and REST/WS API surfaces."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class DashboardPanelSpec:
    """Declarative specification for one Web Dashboard navigation tab."""

    tab_id: str
    workspace_id: str
    workspace_roman: str
    workspace_label: str
    label: str
    description: str
    admin_only: bool = False


@dataclass(frozen=True)
class RestApiSurfaceSpec:
    """Declarative specification for one Monika REST/WS API surface group."""

    prefix: str
    surface_name: str
    policy_class: str
    description: str
    endpoints: tuple[str, ...]
    admin_only: bool = False


DASHBOARD_PANEL_SPECS: tuple[DashboardPanelSpec, ...] = (
    # Workspace I: Chat (5)
    DashboardPanelSpec(
        "chat", "chat", "I", "Chat", "Chat", "Monika Orchestrator interactive workspace & multimodal chat"
    ),
    DashboardPanelSpec(
        "sessions", "chat", "I", "Chat", "Session History", "Browse and resume historical interactive chat sessions"
    ),
    DashboardPanelSpec(
        "subagents", "chat", "I", "Chat", "Sub-Agents", "Inspect active specialist sub-agents and parallel delegations"
    ),
    DashboardPanelSpec(
        "memories", "chat", "I", "Chat", "Memories", "Inspect institutional long-term memories and negative constraints"
    ),
    DashboardPanelSpec(
        "skills", "chat", "I", "Chat", "Skills", "Browse procedural general, trading, and micro-playbook skills"
    ),
    # Workspace II: Brief & Data (9)
    DashboardPanelSpec(
        "macro",
        "brief_data",
        "II",
        "Brief & Data",
        "Macro Fundamental",
        "Fundamental macro briefs, central bank stances, and regime summary",
    ),
    DashboardPanelSpec(
        "asset_analysis",
        "brief_data",
        "II",
        "Brief & Data",
        "Asset Analysis",
        "Per-pair AI & quantitative verdicts, entries, SL/TP, and debates",
    ),
    DashboardPanelSpec(
        "trade_signals",
        "brief_data",
        "II",
        "Brief & Data",
        "Trade Signals",
        "Active actionable signals, EV-R:R qualification, and triggers",
    ),
    DashboardPanelSpec(
        "news", "brief_data", "II", "Brief & Data", "News", "Live market news feed and sentiment classifications"
    ),
    DashboardPanelSpec(
        "twitter", "brief_data", "II", "Brief & Data", "Twitter", "Curated social/X macro & geopolitical headlines feed"
    ),
    DashboardPanelSpec(
        "vix", "brief_data", "II", "Brief & Data", "VIX", "Volatility index term structure and fear regime"
    ),
    DashboardPanelSpec(
        "fedwatch", "brief_data", "II", "Brief & Data", "CME FedWatch", "Fed funds implied rate hike/cut probabilities"
    ),
    DashboardPanelSpec(
        "sentiment",
        "brief_data",
        "II",
        "Brief & Data",
        "Sentiment",
        "Retail positioning, Fear & Greed, and crypto funding rates",
    ),
    DashboardPanelSpec(
        "calendar_cot",
        "brief_data",
        "II",
        "Brief & Data",
        "Calendar & COT",
        "Economic release calendar and CFTC Commitment of Traders",
    ),
    # Workspace III: Terminal (1)
    DashboardPanelSpec(
        "trading_terminal",
        "terminal",
        "III",
        "Terminal",
        "Chart & Active Ledger",
        "Interactive OHLCV chart with custom overlays, order ticket, and active trades",
    ),
    # Workspace IV: Performance (2)
    DashboardPanelSpec(
        "performance_metrics",
        "performance",
        "IV",
        "Performance",
        "Performance Metrics",
        "Paper/live graduation gate, Brier/ECE calibration, and edge attribution",
    ),
    DashboardPanelSpec(
        "trade_history",
        "performance",
        "IV",
        "Performance",
        "Trade History",
        "Closed trade archive, slippage/expenses, and counterfactual outcomes",
    ),
    # Workspace V: Lab (2)
    DashboardPanelSpec(
        "strategy_backtest",
        "lab",
        "V",
        "Lab",
        "Strategy Backtest",
        "Point-in-time custom strategy runner, walk-forward, and Monte Carlo",
    ),
    DashboardPanelSpec(
        "llm_benchmark",
        "lab",
        "V",
        "Lab",
        "LLM Benchmark",
        "Multi-model decision LLM leaderboard, replay evals, and GEPA metrics",
    ),
    # Workspace VI: Settings (6)
    DashboardPanelSpec(
        "settings_trade_risk",
        "settings",
        "VI",
        "Settings",
        "Trade & Risk",
        "Mechanical Fortress risk percentages, drawdown caps, and strategy profiles",
        admin_only=True,
    ),
    DashboardPanelSpec(
        "settings_app",
        "settings",
        "VI",
        "Settings",
        "App",
        "Application alerts, UI sound, market hours, and autonomous scheduler settings",
        admin_only=True,
    ),
    DashboardPanelSpec(
        "settings_llm",
        "settings",
        "VI",
        "Settings",
        "LLM",
        "Decision/Specialist model family assignments, ACP profiles, and failover",
        admin_only=True,
    ),
    DashboardPanelSpec(
        "settings_budget",
        "settings",
        "VI",
        "Settings",
        "Budget",
        "Daily/monthly LLM token spend limits and cost telemetry thresholds",
        admin_only=True,
    ),
    DashboardPanelSpec(
        "settings_plugins_mcp",
        "settings",
        "VI",
        "Settings",
        "Plugins & MCP",
        "Manage sandboxed plugins and external Model Context Protocol servers",
        admin_only=True,
    ),
    DashboardPanelSpec(
        "settings_credential",
        "settings",
        "VI",
        "Settings",
        "Credential",
        "Encrypted vault bindings for broker, API keys, and OAuth sessions",
        admin_only=True,
    ),
    # Workspace VII: System (5)
    DashboardPanelSpec(
        "sys_risk_monitor",
        "system_obs",
        "VII",
        "System",
        "Risk Fortress",
        "Live RiskGate state, drawdown buffers, kill-switch status, and constraints",
    ),
    DashboardPanelSpec(
        "sys_dag",
        "system_obs",
        "VII",
        "System",
        "Pipeline DAG",
        "LangGraph execution node DAG and cycle latency metrics",
    ),
    DashboardPanelSpec(
        "sys_observability",
        "system_obs",
        "VII",
        "System",
        "Traces & Activity",
        "Structured tool traces, event ledger, and audit activity logs",
    ),
    DashboardPanelSpec(
        "sys_diagnostics",
        "system_obs",
        "VII",
        "System",
        "Host Diagnostics",
        "SystemDoctor probes, DB health, MT5/EA bridge heartbeat, and logs",
    ),
    DashboardPanelSpec(
        "sys_pty",
        "system_obs",
        "VII",
        "System",
        "OS PTY Shell",
        "Admin-only sandboxed diagnostic interactive terminal session",
        admin_only=True,
    ),
)


REST_API_SURFACE_SPECS: tuple[RestApiSurfaceSpec, ...] = (
    RestApiSurfaceSpec(
        "/api/v1",
        "system",
        "READ_SAFE",
        "Core runtime health, telemetry, activity, and system status",
        ("/api/v1/health", "/api/v1/status", "/api/v1/activity"),
    ),
    RestApiSurfaceSpec(
        "/api/v1/trading",
        "trading",
        "READ_SAFE / MUTATE_HITL_ALLOW",
        "Positions, pending orders, risk verdicts, close/breakeven, and kill switch",
        ("/api/v1/trades/history", "/api/v1/positions", "/api/v1/risk", "/api/v1/kill"),
    ),
    RestApiSurfaceSpec(
        "/api/v1/market/custom-indicators",
        "custom_indicators",
        "READ_SAFE / MUTATE_HITL_ALLOW",
        "Custom Indicator Fortress CRUD, MQL5 export, and chart evaluation",
        ("/api/v1/market/custom-indicators",),
    ),
    RestApiSurfaceSpec(
        "/api/v1/missions",
        "missions",
        "READ_SAFE / MUTATE_HITL_ALLOW",
        "Autonomous wave mission lifecycle (list, inspect, start, pause, steer, cancel)",
        ("/api/v1/missions",),
    ),
    RestApiSurfaceSpec(
        "/api/v1/backtest",
        "backtest",
        "READ_SAFE / MUTATE_HITL_ALLOW",
        "Walk-forward backtests, parameter plateau, and custom strategy runs",
        ("/api/v1/backtest",),
    ),
    RestApiSurfaceSpec(
        "/api/v1/benchmark",
        "benchmark",
        "READ_SAFE / MUTATE_HITL_ALLOW",
        "Multi-model LLM arena benchmarks, leaderboards, and replay jobs",
        ("/api/v1/benchmark",),
    ),
    RestApiSurfaceSpec(
        "/api/v1/memory",
        "memory",
        "READ_SAFE / MUTATE_HITL_ALLOW",
        "Long-term institutional memories, reflections, and search",
        ("/api/v1/memory",),
    ),
    RestApiSurfaceSpec(
        "/api/v1/traces",
        "traces",
        "READ_SAFE",
        "Execution trace search and observability timeline inspection",
        ("/api/v1/traces",),
    ),
    RestApiSurfaceSpec(
        "/api/v1/intelligence",
        "intelligence",
        "READ_SAFE / MUTATE_HITL_ALLOW",
        "Manual market intelligence briefs, macro events, and sentiment snapshots",
        ("/api/v1/intelligence",),
    ),
    RestApiSurfaceSpec(
        "/api/v1/config",
        "config",
        "READ_SAFE / HARD_DENIED",
        "Config schema, dynamic model/provider catalog, and settings inspection (mutations gated via admin HITL)",
        (
            "/api/v1/config",
            "/api/v1/config/schema",
            "/api/v1/config/budget",
            "/api/v1/config/models",
            "/api/v1/config/models/discovery",
            "/api/v1/config/providers",
        ),
        admin_only=True,
    ),
    RestApiSurfaceSpec(
        "/api/v1/plugins",
        "plugins_and_mcp",
        "READ_SAFE / HARD_DENIED",
        "Plugin & MCP client/server status and lifecycle",
        ("/api/v1/plugins", "/api/v1/mcp", "/api/v1/mcp/clients"),
        admin_only=True,
    ),
    RestApiSurfaceSpec(
        "/api/v1/credentials",
        "credentials",
        "HARD_DENIED",
        "Encrypted secret vault management (blocked from automated agent calls)",
        ("/api/v1/credentials",),
        admin_only=True,
    ),
    RestApiSurfaceSpec(
        "/ws",
        "websocket",
        "STREAM",
        "Real-time dashboard telemetry feed and interactive agent chat websockets",
        ("/ws/live", "/ws/chat"),
    ),
)


__all__ = [
    "DASHBOARD_PANEL_SPECS",
    "DashboardPanelSpec",
    "REST_API_SURFACE_SPECS",
    "RestApiSurfaceSpec",
]
