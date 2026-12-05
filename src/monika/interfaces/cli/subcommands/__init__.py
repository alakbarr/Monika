# ==============================================================================
# File: cli/subcommands/__init__.py
# ==============================================================================

"""
Subcommands Registry for Monika Modular CLI.
"""

from __future__ import annotations

import argparse
import importlib
from typing import TYPE_CHECKING, Any, Callable, List, Optional

from monika.interfaces.cli.subcommands.base import Subcommand

if TYPE_CHECKING:
    from monika.interfaces.cli.missions_cmd import MissionsSubcommand
    from monika.interfaces.cli.subcommands.daemon import DaemonSubcommand
    from monika.interfaces.cli.subcommands.desks import DesksSubcommand
    from monika.interfaces.cli.subcommands.mcp import McpSubcommand
    from monika.interfaces.cli.subcommands.runcard import RunCardSubcommand
    from monika.interfaces.cli.subcommands.simulation import SimulationSubcommand
    from monika.interfaces.cli.subcommands.strategy import StrategySubcommand
    from monika.interfaces.cli.subcommands.trading import TradingSubcommand
    from monika.interfaces.cli.subcommands.upgrade import UpgradeSubcommand


class _LazySubcommand(Subcommand):
    """Lazy proxy for subcommands to defer module imports until needed."""

    def __init__(
        self,
        name: str,
        description: str,
        module_path: str,
        class_name: str,
        parser_builder: Optional[Callable[[argparse._SubParsersAction], argparse.ArgumentParser]] = None,
    ):
        self.name = name
        self.description = description
        self._module_path = module_path
        self._class_name = class_name
        self._parser_builder = parser_builder
        self._instance: Optional[Subcommand] = None

    def _get_real(self) -> Subcommand:
        if self._instance is None:
            mod = importlib.import_module(self._module_path)
            cls = getattr(mod, self._class_name)
            inst = cls()
            assert isinstance(inst, Subcommand)
            self._instance = inst
        return self._instance

    def register_subparser(self, subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
        if self._parser_builder is not None:
            return self._parser_builder(subparsers)
        return self._get_real().register_subparser(subparsers)

    async def execute(self, args: argparse.Namespace) -> int:
        return await self._get_real().execute(args)


def _register_upgrade_subparser(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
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


def _register_daemon_subparser(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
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


def _register_trading_subparser(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
    parser = subparsers.add_parser("trading", help="Trading operations and positions.")
    sub = parser.add_subparsers(dest="trading_action")
    pos_p = sub.add_parser("positions", help="List active open positions.")
    pos_p.add_argument("--paper", action="store_true", help="List paper positions only.")
    unsusp_p = sub.add_parser("unsuspend", help="Unsuspend symbol or all symbols.")
    unsusp_p.add_argument("symbol", nargs="?", default=None, help="Specific symbol.")
    unsusp_p.add_argument("--all", action="store_true", help="Unsuspend all symbols.")
    return parser


def _register_simulation_subparser(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
    parser = subparsers.add_parser("simulation", help="Backtesting & scenario stress simulations.")
    sub = parser.add_subparsers(dest="sim_action")
    bt_p = sub.add_parser("backtest", help="Run historical backtest engine.")
    bt_p.add_argument("--symbol", default="XAUUSD", help="Symbol to backtest.")
    bt_p.add_argument("--days", type=int, default=30, help="Days of history.")
    sc_p = sub.add_parser("scenario", help="Run parallel multi-scenario stress-tests.")
    sc_p.add_argument("--workers", type=int, default=4, help="Worker processes count.")
    sc_p.add_argument("--output", default="batch_results.jsonl", help="Output JSONL filename.")
    return parser


def _register_mcp_subparser(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
    if "mcp" in subparsers.choices:
        return subparsers.choices["mcp"]
    parser = subparsers.add_parser("mcp", help="Start Monika MCP stdio server.")
    parser.add_argument("--config", default=None, help="Custom settings YAML path.")
    return parser


def _register_runcard_subparser(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
    parser = subparsers.add_parser("runcard", help="Cryptographic Run Card management.")
    sub = parser.add_subparsers(dest="runcard_action")
    gen_p = sub.add_parser("generate", help="Generate signed cryptographic run card.")
    gen_p.add_argument("--output", default="run_card.json", help="Destination path for run_card.json.")
    ver_p = sub.add_parser("verify", help="Verify integrity and signature of a run card.")
    ver_p.add_argument("--input", default="run_card.json", help="Path to run_card.json.")
    return parser


def _register_desks_subparser(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
    parser = subparsers.add_parser(
        "desks",
        help="Inspect and manage declarative institutional trading desk swarms.",
    )
    desk_sub = parser.add_subparsers(dest="desk_action")
    desk_sub.add_parser("list", help="List all available specialized trading desk swarms.")
    inspect_p = desk_sub.add_parser("inspect", help="Inspect roles, prompts, and tools of a specific desk.")
    inspect_p.add_argument("desk_id", help="The desk ID to inspect (e.g. crypto_trading_desk).")
    return parser


def _register_strategy_subparser(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
    parser = subparsers.add_parser(
        "strategy",
        help="List, select strategy profiles (A/B/C/ai_only), and enable or disable strategies.",
    )
    act_sub = parser.add_subparsers(dest="strategy_action")
    list_p = act_sub.add_parser("list", help="Show active profile, available profiles, and strategy statuses.")
    list_p.add_argument("--config", type=str, default=None, help="Optional custom settings.yaml path")
    prof_p = act_sub.add_parser(
        "profile",
        help="Switch active strategy profile (hybrid_macro_council, profile_a_conservative, profile_b_optimal, profile_c_low_dd, ai_only).",
    )
    prof_p.add_argument("profile_id", help="Profile ID or alias (e.g. council, hybrid_macro_council, a, b, c, ai_only)")
    prof_p.add_argument(
        "--decision-mode",
        choices=["quant_profile", "hybrid", "ai_only"],
        default=None,
        help="Optional decision_mode override",
    )
    prof_p.add_argument(
        "--max-risk-usd",
        type=str,
        default=None,
        help="Optional max_risk_amount_usd override (number >= 10 or 'null')",
    )
    prof_p.add_argument("--config", type=str, default=None, help="Optional custom settings.yaml path")
    en_p = act_sub.add_parser("enable", help="Enable a specific strategy in settings.yaml")
    en_p.add_argument("strategy_id", help="Strategy ID")
    en_p.add_argument("--config", type=str, default=None, help="Optional custom settings.yaml path")
    dis_p = act_sub.add_parser("disable", help="Disable a specific strategy in settings.yaml")
    dis_p.add_argument("strategy_id", help="Strategy ID")
    dis_p.add_argument("--config", type=str, default=None, help="Optional custom settings.yaml path")
    rb_p = act_sub.add_parser("rollback", help="Roll back to previous_strategy_profile with hot-reload")
    rb_p.add_argument("--config", type=str, default=None, help="Optional custom settings.yaml path")
    return parser


def _register_missions_subparser(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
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


AVAILABLE_SUBCOMMANDS: List[Subcommand] = [
    _LazySubcommand(
        "daemon",
        "Manage Monika Trading Agent daemon process lifecycle.",
        "monika.interfaces.cli.subcommands.daemon",
        "DaemonSubcommand",
        _register_daemon_subparser,
    ),
    _LazySubcommand(
        "trading",
        "Trading operations and position inspection.",
        "monika.interfaces.cli.subcommands.trading",
        "TradingSubcommand",
        _register_trading_subparser,
    ),
    _LazySubcommand(
        "simulation",
        "Run backtests and parallel market scenario stress-tests.",
        "monika.interfaces.cli.subcommands.simulation",
        "SimulationSubcommand",
        _register_simulation_subparser,
    ),
    _LazySubcommand(
        "mcp",
        "Expose Monika as a Model Context Protocol (MCP) server.",
        "monika.interfaces.cli.subcommands.mcp",
        "McpSubcommand",
        _register_mcp_subparser,
    ),
    _LazySubcommand(
        "runcard",
        "Generate and verify cryptographic execution run cards.",
        "monika.interfaces.cli.subcommands.runcard",
        "RunCardSubcommand",
        _register_runcard_subparser,
    ),
    _LazySubcommand(
        "upgrade",
        "Upgrade installation from Trial Package to Full Package",
        "monika.interfaces.cli.subcommands.upgrade",
        "UpgradeSubcommand",
        _register_upgrade_subparser,
    ),
    _LazySubcommand(
        "desks",
        "Inspect and manage declarative institutional trading desk swarms.",
        "monika.interfaces.cli.subcommands.desks",
        "DesksSubcommand",
        _register_desks_subparser,
    ),
    _LazySubcommand(
        "strategy",
        "List, select strategy profiles (A/B/C/ai_only), and enable or disable strategies.",
        "monika.interfaces.cli.subcommands.strategy",
        "StrategySubcommand",
        _register_strategy_subparser,
    ),
    _LazySubcommand(
        "missions",
        "Inspect, steer, extend, and cancel autonomous missions.",
        "monika.interfaces.cli.missions_cmd",
        "MissionsSubcommand",
        _register_missions_subparser,
    ),
]


def __getattr__(name: str) -> Any:
    _mapping = {
        "DaemonSubcommand": ("monika.interfaces.cli.subcommands.daemon", "DaemonSubcommand"),
        "TradingSubcommand": ("monika.interfaces.cli.subcommands.trading", "TradingSubcommand"),
        "SimulationSubcommand": ("monika.interfaces.cli.subcommands.simulation", "SimulationSubcommand"),
        "McpSubcommand": ("monika.interfaces.cli.subcommands.mcp", "McpSubcommand"),
        "RunCardSubcommand": ("monika.interfaces.cli.subcommands.runcard", "RunCardSubcommand"),
        "UpgradeSubcommand": ("monika.interfaces.cli.subcommands.upgrade", "UpgradeSubcommand"),
        "DesksSubcommand": ("monika.interfaces.cli.subcommands.desks", "DesksSubcommand"),
        "StrategySubcommand": ("monika.interfaces.cli.subcommands.strategy", "StrategySubcommand"),
        "MissionsSubcommand": ("monika.interfaces.cli.missions_cmd", "MissionsSubcommand"),
    }
    if name in _mapping:
        mod_name, cls_name = _mapping[name]
        mod = importlib.import_module(mod_name)
        val = getattr(mod, cls_name)
        globals()[name] = val
        return val
    raise AttributeError(f"module '{__name__}' has no attribute '{name}'")


__all__ = [
    "Subcommand",
    "AVAILABLE_SUBCOMMANDS",
    "DaemonSubcommand",
    "TradingSubcommand",
    "SimulationSubcommand",
    "McpSubcommand",
    "RunCardSubcommand",
    "UpgradeSubcommand",
    "DesksSubcommand",
    "StrategySubcommand",
    "MissionsSubcommand",
]
