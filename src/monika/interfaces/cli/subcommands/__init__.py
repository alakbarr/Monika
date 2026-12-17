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


from monika.interfaces.cli.subcommands._parsers import (
    build_daemon_subparser,
    build_desks_subparser,
    build_mcp_subparser,
    build_missions_subparser,
    build_runcard_subparser,
    build_simulation_subparser,
    build_strategy_subparser,
    build_trading_subparser,
    build_upgrade_subparser,
)

# Backward-compatible test alias for duplicate-choice check
_register_mcp_subparser = build_mcp_subparser


AVAILABLE_SUBCOMMANDS: List[Subcommand] = [
    _LazySubcommand(
        "daemon",
        "Manage Monika Trading Agent daemon process lifecycle.",
        "monika.interfaces.cli.subcommands.daemon",
        "DaemonSubcommand",
        build_daemon_subparser,
    ),
    _LazySubcommand(
        "trading",
        "Trading operations and position inspection.",
        "monika.interfaces.cli.subcommands.trading",
        "TradingSubcommand",
        build_trading_subparser,
    ),
    _LazySubcommand(
        "simulation",
        "Run backtests and parallel market scenario stress-tests.",
        "monika.interfaces.cli.subcommands.simulation",
        "SimulationSubcommand",
        build_simulation_subparser,
    ),
    _LazySubcommand(
        "mcp",
        "Expose Monika as a Model Context Protocol (MCP) server.",
        "monika.interfaces.cli.subcommands.mcp",
        "McpSubcommand",
        build_mcp_subparser,
    ),
    _LazySubcommand(
        "runcard",
        "Generate and verify cryptographic execution run cards.",
        "monika.interfaces.cli.subcommands.runcard",
        "RunCardSubcommand",
        build_runcard_subparser,
    ),
    _LazySubcommand(
        "upgrade",
        "Upgrade installation from Trial Package to Full Package",
        "monika.interfaces.cli.subcommands.upgrade",
        "UpgradeSubcommand",
        build_upgrade_subparser,
    ),
    _LazySubcommand(
        "desks",
        "Inspect and manage declarative institutional trading desk swarms.",
        "monika.interfaces.cli.subcommands.desks",
        "DesksSubcommand",
        build_desks_subparser,
    ),
    _LazySubcommand(
        "strategy",
        "List, select strategy profiles (penta_multi_asset), and enable or disable strategies.",
        "monika.interfaces.cli.subcommands.strategy",
        "StrategySubcommand",
        build_strategy_subparser,
    ),
    _LazySubcommand(
        "missions",
        "Inspect, steer, extend, and cancel autonomous missions.",
        "monika.interfaces.cli.missions_cmd",
        "MissionsSubcommand",
        build_missions_subparser,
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
