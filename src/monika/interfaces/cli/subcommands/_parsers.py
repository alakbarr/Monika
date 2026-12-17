# ==============================================================================
# File: cli/subcommands/_parsers.py
# ==============================================================================

"""Canonical zero-heavy-import argparse subparser builders for modular CLI subcommands."""

from __future__ import annotations

import argparse


def build_daemon_subparser(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
    parser = subparsers.add_parser("daemon", help="Manage daemon process.")
    sub = parser.add_subparsers(dest="daemon_action")
    sub.add_parser("status", help="Show system status and daemon state.")
    sub.add_parser("pause", help="Pause trading proposals.")
    res_p = sub.add_parser("resume", help="Resume trading proposals.")
    res_p.add_argument("-y", "--yes", action="store_true", help="Skip interactive confirmation.")
    res_p.add_argument("--clear-kill-switch", action="store_true", default=False, help="Clear active kill switch flag.")
    kill_p = sub.add_parser("kill", help="Trigger emergency kill switch.")
    kill_p.add_argument("-y", "--yes", action="store_true", help="Bypass confirmation prompt.")
    stop_p = sub.add_parser("stop", help="Stop running Monika daemon.")
    stop_p.add_argument("-f", "--force", action="store_true", help="Force kill daemon.")
    stop_p.add_argument("--url", type=str, default=None, help="Dashboard API base URL.")
    return parser


def build_trading_subparser(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
    parser = subparsers.add_parser("trading", help="Trading operations and positions.")
    sub = parser.add_subparsers(dest="trading_action")
    pos_p = sub.add_parser("positions", help="List active open positions.")
    pos_p.add_argument("--paper", action="store_true", help="List paper positions only.")
    unsusp_p = sub.add_parser("unsuspend", help="Unsuspend symbol or all symbols.")
    unsusp_p.add_argument("symbol", nargs="?", default=None, help="Specific symbol.")
    unsusp_p.add_argument("--all", action="store_true", help="Unsuspend all symbols.")
    return parser


def build_simulation_subparser(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
    parser = subparsers.add_parser("simulation", help="Backtesting & scenario stress simulations.")
    sub = parser.add_subparsers(dest="sim_action")
    bt_p = sub.add_parser("backtest", help="Run historical backtest engine.")
    bt_p.add_argument("--symbol", default="XAUUSD", help="Symbol to backtest.")
    bt_p.add_argument("--days", type=int, default=30, help="Days of history.")
    sc_p = sub.add_parser("scenario", help="Run parallel multi-scenario stress-tests.")
    sc_p.add_argument("--workers", type=int, default=4, help="Worker processes count.")
    sc_p.add_argument("--output", default="batch_results.jsonl", help="Output JSONL filename.")
    return parser


def build_mcp_subparser(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
    if "mcp" in subparsers.choices:
        return subparsers.choices["mcp"]
    parser = subparsers.add_parser("mcp", help="Start Monika MCP stdio server.")
    parser.add_argument("--config", default=None, help="Custom settings YAML path.")
    return parser


def build_runcard_subparser(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
    parser = subparsers.add_parser("runcard", help="Cryptographic Run Card management.")
    sub = parser.add_subparsers(dest="runcard_action")
    gen_p = sub.add_parser("generate", help="Generate signed cryptographic run card.")
    gen_p.add_argument("--output", default="run_card.json", help="Destination path for run_card.json.")
    ver_p = sub.add_parser("verify", help="Verify integrity and signature of a run card.")
    ver_p.add_argument("--input", default="run_card.json", help="Path to run_card.json.")
    return parser


def build_upgrade_subparser(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
    parser = subparsers.add_parser(
        "upgrade",
        help="Upgrade installation from Trial Package to Full Package",
        description="Upgrade from Trial to Full package with automated DB migration and dependency setup.",
    )
    parser.add_argument(
        "--yes", "-y", action="store_true", default=False, help="Automatic non-interactive confirmation"
    )
    parser.add_argument(
        "--skip-npm", action="store_true", default=False, help="Skip dashboard npm dependencies installation"
    )
    parser.add_argument(
        "--skip-weights",
        action="store_true",
        default=False,
        help="Skip TimesFM neural forecasting weights download",
    )
    return parser


def build_desks_subparser(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
    parser = subparsers.add_parser(
        "desks",
        help="Inspect and manage declarative institutional trading desk swarms.",
    )
    desk_sub = parser.add_subparsers(dest="desk_action")
    desk_sub.add_parser("list", help="List all available specialized trading desk swarms.")
    inspect_p = desk_sub.add_parser("inspect", help="Inspect roles, prompts, and tools of a specific desk.")
    inspect_p.add_argument("desk_id", help="The desk ID to inspect (e.g. crypto_trading_desk).")
    return parser


def build_strategy_subparser(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
    parser = subparsers.add_parser(
        "strategy",
        help="List, select strategy profiles (penta_multi_asset), and enable or disable strategies.",
    )
    act_sub = parser.add_subparsers(dest="strategy_action")
    list_p = act_sub.add_parser("list", help="Show active profile, available profiles, and strategy statuses.")
    list_p.add_argument("--config", type=str, default=None, help="Optional custom settings.yaml path")
    prof_p = act_sub.add_parser(
        "profile",
        help="Switch active strategy profile (penta_multi_asset or certified custom profile).",
    )
    prof_p.add_argument("profile_id", help="Profile ID or alias (e.g. penta_multi_asset, default, penta, core)")
    prof_p.add_argument(
        "--decision-mode",
        choices=["quant_profile", "hybrid", "ai_only"],
        default=None,
        help="Optional decision_mode override (defaults to profile specification)",
    )
    prof_p.add_argument(
        "--max-risk-usd",
        type=str,
        default=None,
        help="Optional max_risk_amount_usd override (number >= 10 or 'null' to uncap)",
    )
    prof_p.add_argument("--config", type=str, default=None, help="Optional custom settings.yaml path")
    en_p = act_sub.add_parser("enable", help="Enable a specific strategy inside trading.edge_strategy.strategies.")
    en_p.add_argument(
        "strategy_id", help="Strategy ID (e.g. connors_rsi2_equity, asia_brk_metals, metals_donchian_trend)"
    )
    en_p.add_argument("--config", type=str, default=None, help="Optional custom settings.yaml path")
    dis_p = act_sub.add_parser("disable", help="Disable a specific strategy inside trading.edge_strategy.strategies.")
    dis_p.add_argument("strategy_id", help="Strategy ID")
    dis_p.add_argument("--config", type=str, default=None, help="Optional custom settings.yaml path")
    rb_p = act_sub.add_parser("rollback", help="Roll back to previous_strategy_profile with hot-reload.")
    rb_p.add_argument("--config", type=str, default=None, help="Optional custom settings.yaml path")
    return parser


def build_missions_subparser(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
    parser = subparsers.add_parser(
        "missions",
        help="Inspect, steer, extend, and cancel autonomous missions.",
    )
    act_sub = parser.add_subparsers(dest="missions_action")
    act_sub.add_parser("list", help="List autonomous missions.")
    st_p = act_sub.add_parser("status", help="Show mission status and Pareto frontier.")
    st_p.add_argument("mission_id", help="Mission ID")
    steer_p = act_sub.add_parser("steer", help="Send a steering directive to a running mission.")
    steer_p.add_argument("mission_id", help="Mission ID")
    steer_p.add_argument("instruction", help="Steering instruction text")
    ext_p = act_sub.add_parser("extend", help="Extend mission wave/time/cost budget.")
    ext_p.add_argument("mission_id", help="Mission ID")
    ext_p.add_argument("--waves", type=int, default=12, help="Additional waves")
    can_p = act_sub.add_parser("cancel", help="Cancel an autonomous mission.")
    can_p.add_argument("mission_id", help="Mission ID")
    return parser


__all__ = [
    "build_daemon_subparser",
    "build_desks_subparser",
    "build_mcp_subparser",
    "build_missions_subparser",
    "build_runcard_subparser",
    "build_simulation_subparser",
    "build_strategy_subparser",
    "build_trading_subparser",
    "build_upgrade_subparser",
]
