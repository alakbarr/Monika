# ==============================================================================
# File: cli/subcommands/daemon.py
# ==============================================================================

"""
Daemon & Lifecycle Subcommands (run, stop, pause, resume, kill, status).
"""

import argparse
import asyncio
import os
import sys
from typing import Any

from monika.interfaces.cli.subcommands.base import Subcommand
from monika.interfaces.cli.theme import get_console, stamp_err, stamp_info, stamp_ok, stamp_warn


class DaemonSubcommand(Subcommand):
    name = "daemon"
    description = "Manage Monika Trading Agent daemon process lifecycle."

    def register_subparser(self, subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
        parser = subparsers.add_parser("daemon", help="Manage daemon process.")
        sub = parser.add_subparsers(dest="daemon_action")

        # Subactions
        sub.add_parser("status", help="Show system status and daemon state.")
        sub.add_parser("pause", help="Pause trading proposals.")
        sub.add_parser("resume", help="Resume trading proposals.")

        kill_p = sub.add_parser("kill", help="Trigger emergency kill switch.")
        kill_p.add_argument("-y", "--yes", action="store_true", help="Bypass confirmation prompt.")

        stop_p = sub.add_parser("stop", help="Stop running Monika daemon.")
        stop_p.add_argument("-f", "--force", action="store_true", help="Force kill daemon.")

        return parser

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
