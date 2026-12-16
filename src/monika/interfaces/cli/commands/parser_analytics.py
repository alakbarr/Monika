"""
Profile, Ask, Analyze, Backtest, Plugin, Benchmark, Auth, and Audit Subparser Builders.
"""

from __future__ import annotations

import argparse
from typing import Any


def register_analytics_subparsers(subparsers: Any) -> None:
    """Register profile, query, simulation, plugin, benchmark, eval, auth, and audit subparsers."""
    profile_parser = subparsers.add_parser("profile", help="Manage isolated trading environments and profiles")
    prof_sub = profile_parser.add_subparsers(
        dest="profile_action", help="Profile actions: list, use, create, delete, export, import"
    )
    prof_sub.add_parser("list", help="List all trading profiles")
    use_p = prof_sub.add_parser("use", help="Switch active profile")
    use_p.add_argument("name", type=str, help="Name of the profile to activate")
    create_p = prof_sub.add_parser("create", help="Create new isolated profile")
    create_p.add_argument("name", type=str, help="Name of the new profile")
    create_p.add_argument("--clone", type=str, default=None, help="Optional source profile to clone configuration from")
    del_p = prof_sub.add_parser("delete", help="Delete an isolated profile")
    del_p.add_argument("name", type=str, help="Name of the profile to delete")
    exp_p = prof_sub.add_parser("export", help="Export profile to zip archive")
    exp_p.add_argument("name", type=str, help="Name of the profile to export")
    exp_p.add_argument("zip_path", type=str, help="Output path for zip archive")
    imp_p = prof_sub.add_parser("import", help="Import profile from zip archive")
    imp_p.add_argument("zip_path", type=str, help="Path to zip archive")
    imp_p.add_argument("--name", type=str, default=None, help="Optional new profile name")

    ask_parser = subparsers.add_parser("ask", help="Send a single question or command to Monika chat agent")
    ask_parser.add_argument("question", nargs="*", type=str, help="Question or instruction for Monika")
    ask_parser.add_argument(
        "-r", "--raw", action="store_true", default=argparse.SUPPRESS, help="Print raw response without formatting"
    )
    ask_parser.add_argument(
        "--output-json", type=str, default=argparse.SUPPRESS, help="Save query result and proposal metadata to JSON"
    )

    analyze_parser = subparsers.add_parser("analyze", help="Trigger ad-hoc multi-timeframe analysis for a symbol")
    analyze_parser.add_argument("symbol", type=str, help="Symbol to analyze (e.g. EURUSD, XAUUSD)")
    analyze_parser.add_argument("--context", type=str, default="", help="Optional custom analytical context")

    backtest_parser = subparsers.add_parser("backtest", help="Run historical backtest or walk-forward analysis")
    backtest_parser.add_argument("--days", type=int, default=30, help="Lookback days from today (default: 30)")
    backtest_parser.add_argument("--start", type=str, default=None, help="Start date (YYYY-MM-DD)")
    backtest_parser.add_argument("--end", type=str, default=None, help="End date (YYYY-MM-DD)")
    backtest_parser.add_argument(
        "--mode",
        type=str,
        choices=["full", "replay", "walk_forward", "langgraph_parity"],
        default=argparse.SUPPRESS,
        help="Simulation mode",
    )
    backtest_parser.add_argument("--equity", type=float, default=10000.0, help="Initial account equity in USD")
    backtest_parser.add_argument(
        "--is-days", dest="is_days", type=int, default=90, help="Walk-forward In-Sample window days"
    )
    backtest_parser.add_argument(
        "--oos-days", dest="oos_days", type=int, default=30, help="Walk-forward Out-of-Sample window days"
    )
    backtest_parser.add_argument("--symbol", type=str, default=None, help="Filter simulation to a specific symbol")
    backtest_parser.add_argument("--strategy", type=str, default=None, help="Filter simulation to a specific strategy")

    mcp_parser = subparsers.add_parser(
        "mcp-serve", help="Launch Monika as a Model Context Protocol (MCP) server over stdio"
    )
    mcp_parser.add_argument(
        "--config", type=str, default=argparse.SUPPRESS, help="Optional custom path to settings.yaml"
    )

    plugin_parser = subparsers.add_parser("plugin", help="Manage plugins: list, install, uninstall, info")
    plugin_sub = plugin_parser.add_subparsers(
        dest="plugin_action", help="Plugin actions: list, install, uninstall, info"
    )
    plugin_sub.add_parser("list", help="List all detected plugins")
    inst_p = plugin_sub.add_parser("install", help="Install plugin package via pip")
    inst_p.add_argument("package_name", type=str, help="Package name to install")
    uninst_p = plugin_sub.add_parser("uninstall", help="Uninstall plugin package via pip")
    uninst_p.add_argument("package_name", type=str, help="Package name to uninstall")
    info_p = plugin_sub.add_parser("info", help="Show plugin metadata and configuration")
    info_p.add_argument("package_name", type=str, help="Plugin ID")
    enable_p = plugin_sub.add_parser("enable", help="Enable a plugin by ID")
    enable_p.add_argument("plugin_name", type=str, help="Plugin identifier to enable")
    disable_p = plugin_sub.add_parser("disable", help="Disable a plugin by ID")
    disable_p.add_argument("plugin_name", type=str, help="Plugin identifier to disable")

    bench_parser = subparsers.add_parser("benchmark", help="Evaluate LLM models, test tiers, and inspect leaderboards")
    bench_sub = bench_parser.add_subparsers(
        dest="bench_action", help="Benchmark actions: run, leaderboard, history, tasks, models"
    )
    brun_p = bench_sub.add_parser("run", help="Execute benchmark evaluation across models and tasks")
    brun_p.add_argument("--tasks", nargs="*", default=None, help="Subset task IDs")
    brun_p.add_argument("--models", nargs="*", default=None, help="Subset model IDs")
    brun_p.add_argument(
        "--tier",
        choices=["small_free_local", "decision_model", "cheap_efficient", "cheap_smart", "high_intelligence"],
        default=None,
        help="Model tier filter",
    )
    brun_p.add_argument(
        "--mode",
        choices=["standard", "arena"],
        default=argparse.SUPPRESS,
        help="Benchmark execution mode: standard or arena",
    )
    brun_p.add_argument("--use-fixtures", action="store_true", default=False, help="Use Sept 2026 market fixtures")
    brun_p.add_argument("--compare-routers", action="store_true", default=False, help="Compare provider routers")
    brun_p.add_argument("--mock-llm", action="store_true", default=False, help="Run dry-run with mock LLM responses")
    brun_p.add_argument("--judge-models", nargs="*", default=None, help="Multi-judge ensemble model list")
    brun_p.add_argument("--symbols", nargs="*", default=None, help="Symbols for per-asset analysis")
    brun_p.add_argument("--judge-model", default=None, help="Judge model name")
    brun_p.add_argument("--reference-model", default=None, help="Reference model name")
    brun_p.add_argument("--concurrency", type=int, default=4, help="Async concurrency")
    brun_p.add_argument("--output", default=None, help="Output report markdown path")

    blead_p = bench_sub.add_parser("leaderboard", help="Show aggregated model leaderboard")
    blead_p.add_argument("--run-id", type=int, default=None, help="Specific benchmark run ID")
    bhist_p = bench_sub.add_parser("history", help="Show historical benchmark runs")
    bhist_p.add_argument("--limit", type=int, default=15, help="Number of past runs to display")
    bench_sub.add_parser("tasks", help="List all 45 evaluation tasks and categories")
    bench_sub.add_parser("models", help="List candidate models, tiers, and router matrix")

    eval_parser = subparsers.add_parser("eval", help="Run offline evaluations and point-in-time LLM decision replay")
    eval_sub = eval_parser.add_subparsers(dest="eval_action", help="Eval actions: replay")
    ereplay_p = eval_sub.add_parser("replay", help="Replay stored historical analyses deterministically")
    ereplay_p.add_argument("--analysis-ids", nargs="+", type=int, required=True, help="AssetAnalysis IDs to replay")
    ereplay_p.add_argument("--model", default=None, help="Candidate model name for replay")
    ereplay_p.add_argument(
        "--contexts",
        default=None,
        help="Optional JSON file of extracted historical replay transcripts keyed by analysis_id",
    )

    stress_parser = subparsers.add_parser(
        "stress-test",
        aliases=["stresstest"],
        help="Run adversarial hostile market probe battery to test fail-closed risk invariants",
    )
    stress_parser.add_argument("--symbol", type=str, default="EURUSD", help="Symbol to probe (default: EURUSD)")
    stress_parser.add_argument("--price", type=float, default=1.0850, help="Baseline reference price (default: 1.0850)")

    backup_parser = subparsers.add_parser("backup", help="Create database backup snapshot")
    backup_parser.add_argument("--dest", type=str, default=None, help="Custom destination folder")
    backup_parser.add_argument("--force", action="store_true", default=False, help="Force backup")

    provider_choices = [
        "zai",
        "glm",
        "opencode",
        "opencode_go",
        "opencode-go",
        "claude",
        "claude_agent",
        "claude-agent",
        "ca",
        "anthropic",
        "codex",
        "chatgpt",
        "antigravity",
        "agy",
    ]
    auth_parser = subparsers.add_parser("auth", help="Manage subscription and OAuth authentication")
    auth_sub = auth_parser.add_subparsers(dest="auth_action", help="Auth actions: status, login, logout")
    auth_sub.add_parser("status", help="Show authentication status of all subscription providers")
    login_p = auth_sub.add_parser("login", help="Authenticate with a subscription provider")
    login_p.add_argument("provider", nargs="?", default=None, choices=provider_choices, help="Provider name to login")
    login_p.add_argument("--api-key", default=None, dest="api_key", help="Provide API key non-interactively")
    login_p.add_argument("--no-input", action="store_true", dest="no_input", help="Disable interactive prompts")
    login_p.add_argument(
        "--profile",
        default="default",
        dest="profile",
        help="Profile ID for multi-profile providers (e.g. antigravity)",
    )
    logout_p = auth_sub.add_parser("logout", help="Log out and clear stored tokens for a provider")
    logout_p.add_argument("provider", choices=provider_choices, help="Provider name to logout")
    logout_p.add_argument("--profile", default="default", dest="profile", help="Profile ID to log out")

    ha_parser = subparsers.add_parser("harness-audit", help="Run hermetic agent-harness invariant audit")
    ha_parser.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Print full report as JSON")
    ha_parser.add_argument("--strict", action="store_true", default=False, help="Exit non-zero if any check fails")
    ha_parser.add_argument("--include-wiring", action="store_true", default=False, help="Run extended runtime wiring")
    ha_parser.add_argument(
        "--include-sandboxed",
        action="store_true",
        default=False,
        help="Run 8 sandboxed E2E scenarios, MAST-14 regression gate, and Probes 1-28",
    )
    ha_parser.add_argument("--output", type=str, default=None, help="Write JSON report inside workspace/data dir")

    acp_parser = subparsers.add_parser("acp", help="Run Agent Client Protocol (ACP) stdio JSON-RPC 2.0 bridge")
    acp_parser.add_argument("--workspace-root", type=str, default=None, help="Restrict ACP session CWD")
    acp_parser.add_argument(
        "--require-auth", action="store_true", default=False, help="Require explicit authenticate RPC handshake"
    )
