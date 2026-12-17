# ==============================================================================
# File: cli/subcommands/trading.py
# ==============================================================================

"""
Trading Operations Subcommands (positions, unsuspend).
"""

import argparse

from monika.interfaces.cli.subcommands._parsers import build_trading_subparser
from monika.interfaces.cli.subcommands.base import Subcommand


class TradingSubcommand(Subcommand):
    name = "trading"
    description = "Trading operations and position inspection."

    def register_subparser(self, subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
        return build_trading_subparser(subparsers)

    async def execute(self, args: argparse.Namespace) -> int:
        raw_action = getattr(args, "trading_action", None)
        action = raw_action if raw_action and raw_action != "trading" else "positions"
        from monika.interfaces.cli.commands.daemon_ctrl import _cmd_positions, _cmd_unsuspend

        if action == "positions":
            res = await _cmd_positions(args)
            return int(res) if isinstance(res, int) else 0
        elif action == "unsuspend":
            res = await _cmd_unsuspend(args)
            return int(res) if isinstance(res, int) else 0
        return 2
