# ==============================================================================
# File: interfaces/cli/commands/parser.py
# ==============================================================================

"""
CLI Argument Parser and Subcommand Registration for Monika.
"""

from __future__ import annotations

import argparse
import importlib
import os
import sys
from typing import List, NoReturn, Optional


def _load_sibling(mod_short: str):
    full_name = f"monika.interfaces.cli.commands.{mod_short}"
    return importlib.import_module(full_name)


def _get_cli_version() -> str:
    try:
        from monika import __version__

        if __version__:
            return __version__
    except Exception as exc:
        import logging as _logging

        _logging.getLogger("TradingAgent.CLI").debug("CLI __version__ module lookup skipped: %s", exc)
    try:
        from importlib.metadata import version

        return version("monika-trading-agent")
    except Exception:
        return "1.0.0"


class _LazyVersionAction(argparse.Action):
    """Print package version lazily without importing importlib.metadata on --help."""

    def __init__(self, option_strings, dest=argparse.SUPPRESS, default=argparse.SUPPRESS, help=None):
        super().__init__(option_strings=option_strings, dest=dest, default=default, nargs=0, help=help)

    def __call__(self, parser, namespace, values, option_string=None):
        parser.exit(message=f"{parser.prog} {_get_cli_version()}\n")


def _make_help_formatter(prog: str) -> argparse.HelpFormatter:
    """Create HelpFormatter using os.get_terminal_size without importing shutil (bz2/lzma/zstd)."""
    try:
        cols = os.get_terminal_size().columns
    except OSError:
        cols = 100
    return argparse.HelpFormatter(prog, width=max(40, min(cols, 120) - 2))


class MonikaArgumentParser(argparse.ArgumentParser):
    """Custom argument parser providing fuzzy suggestions and styled Rich error panels."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("formatter_class", _make_help_formatter)
        super().__init__(*args, **kwargs)

    def error(self, message: str) -> NoReturn:
        import difflib
        import re

        m = re.search(r"invalid choice:\s*'([^']+)'\s*\(choose from (.*?)\)", message)
        suggestion = ""
        if m:
            typo = m.group(1)
            choices = [c.strip().strip("'") for c in m.group(2).split(",")]
            matches = difflib.get_close_matches(typo, choices, n=2, cutoff=0.5)
            if matches:
                suggestion = f"\nDid you mean: {', '.join(matches)}?"
            err_msg = f"monika: error: '{typo}' is not a valid command.{suggestion}"
        else:
            err_msg = f"monika: error: {message}"

        try:
            from rich.console import Console
            from rich.markup import escape
            from rich.panel import Panel
            from monika.interfaces.cli.theme import BEAR_LOSS, get_ledger_box

            err_console = Console(stderr=True, no_color=bool(os.environ.get("NO_COLOR", "")))
            panel = Panel(
                f"{escape(err_msg)}\n\nRun 'monika --help' to view all commands.",
                title=f"[bold {BEAR_LOSS}]CLI ERROR[/]",
                border_style=BEAR_LOSS,
                box=get_ledger_box(),
            )
            err_console.print(panel)
        except Exception:
            sys.stderr.write(f"{err_msg}\nRun 'monika --help' to view all commands.\n")
        self.exit(2)


def parse_args(args_list: Optional[List[str]] = None) -> argparse.Namespace:
    default_api_url = (
        os.environ.get("MONIKA_API_URL")
        or os.environ.get("TRADEAGENT_API_URL")
        or os.environ.get("DASHBOARD_URL")
        or "http://127.0.0.1:8000"
    )
    parser = MonikaArgumentParser(
        prog="monika",
        description="AI Trading Agent CLI Interface",
    )
    parser.add_argument("-V", "--version", action=_LazyVersionAction, help="Show program's version number and exit")
    parser.add_argument(
        "-p",
        "--profile",
        type=str,
        default=None,
        help="Target isolated environment profile (e.g. paper, live, propfirm)",
    )
    parser.add_argument(
        "--no-daemon", action="store_true", default=False, help="Disable auto-spawning trading daemon if not running"
    )
    parser.add_argument("--json", action="store_true", default=False, help="Emit pure machine-readable JSON to stdout")
    parser.add_argument(
        "--no-color", action="store_true", default=False, help="Disable ANSI color output (honors NO_COLOR)"
    )
    parser.add_argument(
        "--no-input", action="store_true", default=False, help="Fail closed instead of waiting on interactive prompts"
    )
    subparsers = parser.add_subparsers(dest="command", help="Administrative subcommands")

    _load_sibling("parser_ops").register_ops_subparsers(subparsers, default_api_url)
    _load_sibling("parser_models").register_models_subparsers(subparsers, default_api_url)
    _load_sibling("parser_analytics").register_analytics_subparsers(subparsers)

    try:
        from monika.interfaces.cli.subcommands import AVAILABLE_SUBCOMMANDS

        for sc in AVAILABLE_SUBCOMMANDS:
            if sc.name and sc.name not in subparsers.choices:
                sc.register_subparser(subparsers)
    except Exception as exc:
        import logging as _logging

        _logging.getLogger("TradingAgent.CLI").debug("Optional plugin CLI subparser registration skipped: %s", exc)

    parser.add_argument("-q", "--query", type=str, default=None, help="Execute single one-shot query and exit")
    parser.add_argument("-r", "--raw", action="store_true", default=False, help="Print raw response without formatting")
    parser.add_argument("--output-json", type=str, default=None, help="Save one-shot query result to JSON file")
    parser.add_argument("--mode", type=str, choices=["live", "paper"], default="paper", help="Trading execution mode")
    parser.add_argument(
        "--confirm-live", action="store_true", default=False, help="Explicit acknowledgement for live trading mode"
    )
    parser.add_argument(
        "--allow-onboarding",
        action="store_true",
        default=False,
        help="Start Dashboard in Onboarding Standby Mode when credentials are not yet configured",
    )
    parser.add_argument("--config", type=str, default=None, help="Optional custom path to settings.yaml")

    parsed = parser.parse_args(args_list)

    if getattr(parsed, "query", None):
        parsed.command = "ask"
        parsed.question = [parsed.query]

    if getattr(parsed, "no_color", False):
        os.environ["NO_COLOR"] = "1"

    if getattr(parsed, "profile", None):
        from monika.interfaces.cli.profile_manager import ProfileManager

        pm = ProfileManager()
        clean_prof = pm._validate_profile_name(parsed.profile, allow_default=True)
        if clean_prof != "default":
            prof_dir = pm._safe_profile_dir(clean_prof)
            if not os.path.exists(prof_dir):
                raise FileNotFoundError(f"Profile '{clean_prof}' does not exist at {prof_dir}")
            p_cfg = os.path.join(prof_dir, "settings.yaml")
            if os.path.exists(p_cfg) and not getattr(parsed, "config", None):
                parsed.config = p_cfg
        if os.environ.get("MT5_COMMON_FILES_PATH"):
            os.environ["MT5_COMMON_FILES_PATH"] = os.path.join(
                os.environ["MT5_COMMON_FILES_PATH"], "profiles", clean_prof
            )

    if not parsed.command:
        parsed.command = "status"
    return parsed
