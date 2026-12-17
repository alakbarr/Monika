# ==============================================================================
# File: cli/subcommands/daemon.py
# ==============================================================================

"""
Daemon & Lifecycle Subcommands (run, stop, pause, resume, kill, status).
"""

import argparse
from typing import Any

from monika.interfaces.cli.subcommands._parsers import build_daemon_subparser
from monika.interfaces.cli.subcommands.base import Subcommand
from monika.interfaces.cli.theme import get_console, stamp_err


class DaemonSubcommand(Subcommand):
    name = "daemon"
    description = "Manage Monika Trading Agent daemon process lifecycle."

    def register_subparser(self, subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
        return build_daemon_subparser(subparsers)

    async def execute(self, args: argparse.Namespace) -> int:
        raw_action = getattr(args, "daemon_action", None)
        action = raw_action if raw_action and raw_action != "daemon" else "status"
        from monika.interfaces.cli.commands.daemon_ctrl import (
            _cmd_kill,
            _cmd_pause,
            _cmd_resume,
            _cmd_status,
            _cmd_stop,
        )

        res: Any = 0
        if action == "status":
            res = await _cmd_status(args)
        elif action == "pause":
            res = await _cmd_pause(args)
        elif action == "resume":
            res = await _cmd_resume(args)
        elif action == "kill":
            res = await _cmd_kill(args)
        elif action == "stop":
            res = await _cmd_stop(args)
        else:
            get_console().print(f"{stamp_err('ERROR')} Unknown daemon action: {action}")
            return 1
        return int(res) if isinstance(res, int) else 0
