"""
Operations, Daemon, Config, Inspect, and Chat Subparser Builders for Monika CLI.
"""

from __future__ import annotations

import argparse
from typing import Any


def register_ops_subparsers(subparsers: Any, default_api_url: str) -> None:
    """Register daemon, execution, config, chat, logs, doctor, and setup subparsers."""
    run_parser = subparsers.add_parser("run", help="Start the trading agent daemon")
    run_parser.add_argument(
        "--mode", type=str, choices=["live", "paper"], default=argparse.SUPPRESS, help="Trading execution mode"
    )
    run_parser.add_argument(
        "--confirm-live",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Explicit acknowledgement for live trading mode",
    )
    run_parser.add_argument(
        "--auto-execute",
        action="store_true",
        default=False,
        help="Enable autonomous execution when starting live mode",
    )
    run_parser.add_argument(
        "--allow-onboarding",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Start Dashboard in Onboarding Standby Mode when credentials are not yet configured",
    )
    run_parser.add_argument(
        "--config", type=str, default=argparse.SUPPRESS, help="Optional custom path to settings.yaml"
    )

    status_parser = subparsers.add_parser("status", help="Show system status, flags, and open positions")
    status_parser.add_argument(
        "--no-daemon",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Disable auto-spawning trading daemon if not running",
    )
    status_parser.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Output JSON")

    subparsers.add_parser("pause", help="Pause all new trading proposals")

    resume_parser = subparsers.add_parser("resume", help="Resume trading (clears pause flags)")
    resume_parser.add_argument("-y", "--yes", action="store_true", help="Skip interactive confirmation")
    resume_parser.add_argument(
        "--clear-kill-switch",
        action="store_true",
        default=False,
        help="Explicitly clear an active emergency kill switch flag",
    )

    kill_parser = subparsers.add_parser("kill", help="Trigger emergency kill switch")
    kill_parser.add_argument("-y", "--yes", action="store_true", help="Skip interactive confirmation")

    stop_parser = subparsers.add_parser("stop", help="Stop the background trading daemon gracefully")
    stop_parser.add_argument(
        "-f", "--force", action="store_true", default=False, help="Force terminate daemon immediately"
    )
    stop_parser.add_argument("--url", type=str, default=default_api_url, help="Dashboard API base URL")

    positions_parser = subparsers.add_parser("positions", help="List all open positions (real & paper)")
    positions_parser.add_argument(
        "--no-daemon",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Disable auto-spawning trading daemon if not running",
    )
    positions_parser.add_argument("--paper", action="store_true", default=False, help="List paper positions only")
    positions_parser.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Output JSON")

    unsuspend_parser = subparsers.add_parser("unsuspend", help="Unsuspend symbols blocked by streak losses")
    unsuspend_parser.add_argument("--symbol", type=str, default=None, help="Specific symbol to unsuspend (e.g. EURUSD)")
    unsuspend_parser.add_argument("--all", action="store_true", default=False, help="Unsuspend all symbols")

    tui_parser = subparsers.add_parser("tui", help="Launch rich Textual terminal dashboard")
    tui_parser.add_argument("--url", type=str, default=default_api_url, help="Dashboard API base URL")
    tui_parser.add_argument("--token", type=str, default=None, help="Dashboard API key")
    tui_parser.add_argument("--refresh", type=int, default=5, help="Refresh interval in seconds")
    tui_parser.add_argument(
        "--theme",
        type=str,
        default=None,
        choices=[
            "swiss_precision",
            "obsidian",
            "swiss_precision_v5",
            "alabaster",
            "high_contrast",
            "no_color",
            "light",
            "retro_vintage",
            "modern_dark",
            "daylight",
        ],
        help="TUI color theme",
    )
    tui_parser.add_argument(
        "--no-daemon",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Disable auto-spawning trading daemon if not running",
    )

    chat_parser = subparsers.add_parser("chat", help="Interactive REPL chat with agent")
    chat_parser.add_argument("--url", type=str, default=default_api_url, help="Dashboard API base URL")
    chat_parser.add_argument("--token", type=str, default=None, help="Dashboard API key")
    chat_parser.add_argument("--session-id", type=str, default=None, help="Conversation session ID")
    chat_parser.add_argument(
        "--offline", action="store_true", default=False, help="Force direct local engine (bypasses API server)"
    )
    chat_parser.add_argument(
        "--model",
        type=str,
        default="auto",
        choices=["auto", "fast", "medium", "analyze", "research"],
        help="Model routing preference",
    )
    chat_parser.add_argument(
        "--no-daemon",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Disable auto-spawning trading daemon if not running",
    )

    config_parser = subparsers.add_parser("config", help="Inspect and update system configuration")
    config_sub = config_parser.add_subparsers(dest="config_action", help="Config actions: show, set")

    show_parser = config_sub.add_parser("show", help="Show current configuration or a specific section")
    show_parser.add_argument("section", nargs="?", default=None, help="Specific section path (e.g. trading.risk)")
    show_parser.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Output in JSON format")
    show_parser.add_argument("--url", type=str, default=default_api_url, help="Dashboard API base URL")
    show_parser.add_argument("--token", type=str, default=None, help="Dashboard API key")
    show_parser.add_argument(
        "--config", type=str, default=argparse.SUPPRESS, help="Optional custom path to settings.yaml"
    )

    set_parser = config_sub.add_parser(
        "set", help="Update configuration parameter (e.g. trading.risk.max_daily_drawdown_percent=4.0)"
    )
    set_parser.add_argument("assignments", nargs="+", help="One or more key=value assignments")
    set_parser.add_argument("--reason", type=str, default="Updated via CLI", help="Audit reason for config change")
    set_parser.add_argument("--url", type=str, default=default_api_url, help="Dashboard API base URL")
    set_parser.add_argument("--token", type=str, default=None, help="Dashboard API key")
    set_parser.add_argument(
        "--config", type=str, default=argparse.SUPPRESS, help="Optional custom path to settings.yaml"
    )

    get_parser = config_sub.add_parser("get", help="Retrieve specific configuration parameter")
    get_parser.add_argument("key", type=str, help="Parameter key path (e.g. trading.risk.risk_percent_per_trade)")
    get_parser.add_argument(
        "--raw",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Show raw unmasked format (secrets remain masked unless --reveal-secrets is passed)",
    )
    get_parser.add_argument(
        "--reveal-secrets",
        action="store_true",
        default=False,
        help="Explicitly reveal unmasked secret values when combined with --raw",
    )
    get_parser.add_argument(
        "--config", type=str, default=argparse.SUPPRESS, help="Optional custom path to settings.yaml"
    )

    unset_parser = config_sub.add_parser("unset", help="Unset a configuration parameter")
    unset_parser.add_argument("key", type=str, help="Parameter key path to remove")
    unset_parser.add_argument(
        "--config", type=str, default=argparse.SUPPRESS, help="Optional custom path to settings.yaml"
    )

    edit_parser = config_sub.add_parser(
        "edit", help="Open settings.yaml or plugin config in default editor and validate upon exit"
    )
    edit_parser.add_argument(
        "plugin_id",
        nargs="?",
        default=None,
        help="Optional plugin ID or name to edit specific plugin config (e.g. discord_alert)",
    )
    edit_parser.add_argument(
        "--config", type=str, default=argparse.SUPPRESS, help="Optional custom path to settings.yaml"
    )

    subparsers.add_parser("onboarding", help="Launch trader personalization and risk style onboarding interview")

    sessions_parser = subparsers.add_parser("sessions", help="List conversation sessions with metadata")
    sessions_parser.add_argument(
        "--source",
        type=str,
        choices=["all", "telegram", "dashboard", "cli"],
        default="all",
        help="Filter by conversation source",
    )
    sessions_parser.add_argument("--limit", type=int, default=20, help="Max sessions to display")
    sessions_parser.add_argument("--url", type=str, default=default_api_url, help="Dashboard API base URL")
    sessions_parser.add_argument("--token", type=str, default=None, help="Dashboard API key")

    logs_parser = subparsers.add_parser("logs", help="Stream activity logs (tail -f style)")
    logs_parser.add_argument("-n", "--lines", type=int, default=20, help="Initial number of log lines to show")
    logs_parser.add_argument(
        "-f", "--follow", action="store_true", default=False, help="Follow log output in real time"
    )
    logs_parser.add_argument(
        "--source",
        type=str,
        choices=["db", "file"],
        default="db",
        help="Read from SQL ActivityLog ('db') or redacted runtime log file ('file')",
    )
    logs_parser.add_argument(
        "--file",
        type=str,
        default="monika.log",
        help="Target log filename inside logs/ directory when --source file is used",
    )
    logs_parser.add_argument("--category", type=str, default=None, help="Filter by category")
    logs_parser.add_argument(
        "--level", "--severity", dest="severity", type=str, default=None, help="Filter by severity"
    )

    doctor_parser = subparsers.add_parser("doctor", help="Run comprehensive system diagnostics with optional auto-fix")
    doctor_parser.add_argument(
        "--fix", action="store_true", default=False, help="Attempt to auto-fix recoverable issues"
    )
    doctor_parser.add_argument(
        "--offline", action="store_true", default=False, help="Skip live database and model connection probes"
    )
    doctor_parser.add_argument(
        "--live",
        action="store_true",
        default=False,
        help="Perform deep realtime probes including WAL integrity and API latency benchmark",
    )
    doctor_parser.add_argument("-v", "--verbose", action="store_true", default=False, help="Show verbose details")
    doctor_parser.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Output diagnostics JSON")

    comp_parser = subparsers.add_parser("completion", help="Generate shell completion script")
    comp_parser.add_argument("shell", choices=["bash", "zsh", "fish", "powershell"], help="Target shell")

    setup_parser = subparsers.add_parser("setup", help="Launch interactive onboarding setup wizard")
    setup_parser.add_argument(
        "--config", type=str, default=argparse.SUPPRESS, help="Optional custom path to settings.yaml"
    )
    setup_parser.add_argument(
        "--section",
        type=str,
        choices=["all", "mt5", "db", "llm", "risk", "telegram"],
        default="all",
        help="Configure specific section only",
    )
    setup_parser.add_argument("--quick", action="store_true", default=False, help="Quick setup with sensible defaults")

    sync_ea_parser = subparsers.add_parser(
        "sync-ea",
        help="Compile AIAgent_EA.mq5 if needed, deploy to MT5 terminals, and safely restart MT5",
    )
    sync_ea_parser.add_argument(
        "--force", action="store_true", default=False, help="Force recompilation of AIAgent_EA.mq5"
    )
    sync_ea_parser.add_argument(
        "--no-compile", action="store_true", default=False, help="Skip .mq5 compilation and deploy bundled .ex5 only"
    )
    sync_ea_parser.add_argument(
        "--no-restart", action="store_true", default=False, help="Deploy EA files without restarting running MT5"
    )
    sync_ea_parser.add_argument(
        "--force-restart",
        action="store_true",
        default=False,
        help="Allow MT5 restart even if broker positions/orders are active",
    )
    sync_ea_parser.add_argument(
        "--watch", action="store_true", default=False, help="Continuously watch AIAgent_EA.mq5 and auto-sync on edits"
    )
    sync_ea_parser.add_argument(
        "--interval", type=float, default=1.0, help="Polling interval in seconds when --watch is active"
    )
    sync_ea_parser.add_argument(
        "--pre-commit",
        action="store_true",
        default=False,
        help="Cross-platform pre-commit mode (compiles .mq5 -> .ex5 without restarting live MT5)",
    )
    sync_ea_parser.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Output JSON")
