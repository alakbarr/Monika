# ==============================================================================
# File: interfaces/cli/main.py
# ==============================================================================

"""
Monika Algorithmic Trading Platform - Unified CLI Interface & Dispatcher.
Coordinates subcommands, interactive TUI, background daemon, and diagnostics.
"""

from __future__ import annotations

import argparse
import atexit
import os
import sys
from typing import TYPE_CHECKING, Any, List, NoReturn, Optional

# Ensure src (and repo root in non-packaged mode) directories are on path
_pkg_src_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_repo_root = os.path.dirname(_pkg_src_root)
_is_packaged = os.environ.get("MONIKA_PACKAGED", "").strip().lower() in ("1", "true", "yes") or bool(
    getattr(sys, "frozen", False)
)
if not _is_packaged:
    for _p in (_repo_root, _pkg_src_root):
        if os.path.exists(_p) and _p not in sys.path:
            sys.path.insert(0, _p)
elif os.path.exists(_pkg_src_root) and _pkg_src_root not in sys.path:
    sys.path.insert(0, _pkg_src_root)

_parent_dir = _repo_root


def _reset_terminal_modes() -> None:
    """Restore terminal mouse, screen buffer, bracketed paste, and cursor visibility on exit."""
    try:
        if sys.stdout and hasattr(sys.stdout, "isatty") and sys.stdout.isatty():
            # Disable mouse tracking (1000, 1002, 1003, 1006), exit alt buffer (1049), disable bracketed paste (2004), show cursor (25h)
            sys.stdout.write("\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l\x1b[?1049l\x1b[?2004l\x1b[?25h")
            sys.stdout.flush()
    except Exception as exc:
        import logging as _logging

        _logging.getLogger("TradingAgent.CLI").debug("Terminal mode reset skipped: %s", exc)


atexit.register(_reset_terminal_modes)


def arm_exit_watchdog(timeout_s: float = 15.0) -> None:
    """Escort thread ensuring clean process termination if async loops hang during shutdown."""
    import threading
    import time

    def _force_exit():
        time.sleep(timeout_s)
        _reset_terminal_modes()
        os._exit(0)

    t = threading.Thread(target=_force_exit, daemon=True, name="exit-watchdog")
    t.start()


if TYPE_CHECKING:
    from monika.interfaces.cli.theme import (
        BEAR_LOSS,
        BRASS,
        BULL_PROFIT,
        LEDGER_BOX,
        MUTED,
        PAPER,
        PHOSPHOR_AMBER,
        get_console,
        get_ledger_box,
        stamp_err,
        stamp_exec,
        stamp_info,
        stamp_ok,
        stamp_warn,
    )
    from monika.application.main import (
        TradingAgent,
        acquire_single_instance_lock,
        release_single_instance_lock,
        run_startup_checks,
    )
    from monika.core.config.settings import load_all_config, load_settings
    from monika.interfaces.cli.commands import (
        MonikaArgumentParser,
        _acli_run,
        _cmd_analyze,
        _cmd_ask,
        _cmd_backtest,
        _cmd_backup,
        _cmd_benchmark,
        _cmd_benchmark_history,
        _cmd_benchmark_leaderboard,
        _cmd_benchmark_models,
        _cmd_benchmark_run,
        _cmd_benchmark_tasks,
        _cmd_chat,
        _cmd_config,
        _cmd_config_edit,
        _cmd_config_get,
        _cmd_config_set,
        _cmd_config_show,
        _cmd_config_unset,
        _cmd_doctor,
        _cmd_kill,
        _cmd_logs,
        _cmd_models,
        _cmd_onboarding,
        _cmd_pause,
        _cmd_positions,
        _cmd_profile,
        _cmd_providers,
        _cmd_resume,
        _cmd_sessions,
        _cmd_setup,
        _cmd_status,
        _cmd_stop,
        _cmd_stress_test,
        _cmd_tui,
        _cmd_unsuspend,
        handle_auth_command,
    )
    from monika.interfaces.cli.context import (
        DEFAULT_API_URL,
        ensure_daemon_running,
        get_daemon_pid,
        get_pid_file_path,
        is_daemon_running,
        spawn_daemon_background,
    )


def _get_logger() -> Any:
    import logging

    return logging.getLogger("TradingAgent.CLI")


def _load_parser_module():
    import importlib

    return importlib.import_module("monika.interfaces.cli.commands.parser")


class RichMonikaArgumentParser(argparse.ArgumentParser):
    """Custom argument parser providing fuzzy suggestions and styled Rich error panels."""

    def error(self, message: str) -> NoReturn:
        import difflib
        import re
        from rich.console import Console
        from rich.panel import Panel

        err_console = Console(stderr=True)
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

        bear_loss = globals().get("BEAR_LOSS") or __getattr__("BEAR_LOSS")
        ledger_box_fn = globals().get("get_ledger_box") or __getattr__("get_ledger_box")
        panel = Panel(
            f"{err_msg}\n\nRun 'python -m monika.interfaces.cli.main --help' to view all commands.",
            title=f"[bold {bear_loss}]CLI ERROR[/]",
            border_style=bear_loss,
            box=ledger_box_fn(),
        )
        err_console.print(panel)
        self.exit(2)


def parse_args(args_list: Optional[List[str]] = None) -> argparse.Namespace:
    _parser_mod = _load_parser_module()
    return _parser_mod.parse_args(args_list)


MonikaArgumentParser = RichMonikaArgumentParser


_THEME_ATTRS = frozenset(
    {
        "BEAR_LOSS",
        "BRASS",
        "BULL_PROFIT",
        "LEDGER_BOX",
        "MUTED",
        "PAPER",
        "PHOSPHOR_AMBER",
        "get_console",
        "get_ledger_box",
        "stamp_err",
        "stamp_exec",
        "stamp_info",
        "stamp_ok",
        "stamp_warn",
    }
)


def __getattr__(name: str) -> Any:
    if name == "logger":
        val = _get_logger()
        globals()[name] = val
        return val
    if name in _THEME_ATTRS:
        from monika.interfaces.cli import theme as _theme

        val = getattr(_theme, name)
        globals()[name] = val
        return val
    # 1. Database via Application OnboardingService
    if name in ("init_db", "close_db", "get_session"):
        from monika.application.services.onboarding_service import OnboardingService

        val = getattr(OnboardingService, name)
        globals()[name] = val
        return val

    # 2. Database models via Application OnboardingService
    if name in ("PaperTradeRecord", "Position", "RiskState", "SystemConfig"):
        from monika.application.services.onboarding_service import OnboardingService

        models = OnboardingService.get_database_models()
        val = getattr(models, name)
        globals()[name] = val
        return val

    # 3. Application main & TradingAgent
    if name in (
        "TradingAgent",
        "acquire_single_instance_lock",
        "release_single_instance_lock",
        "run_startup_checks",
        "PID_FILE",
    ):
        from monika.application import main as _app_main

        val = getattr(_app_main, name, None)
        globals()[name] = val
        return val

    # 4. Settings
    if name in ("load_all_config", "load_settings"):
        from monika.core.config import settings

        val = getattr(settings, name)
        globals()[name] = val
        return val

    # 5. Notifications via Application CliRuntimeService
    if name == "TelegramNotifier":
        from monika.application.services.cli_runtime_service import CliRuntimeService

        notifier_cls = CliRuntimeService.get_telegram_notifier_class()
        globals()[name] = notifier_cls
        return notifier_cls

    # 6. Context helpers
    if name in (
        "DEFAULT_API_URL",
        "ensure_daemon_running",
        "get_daemon_pid",
        "get_pid_file_path",
        "is_daemon_running",
        "spawn_daemon_background",
    ):
        from monika.interfaces.cli import context

        val = getattr(context, name)
        globals()[name] = val
        return val

    # 7. Command controllers
    _command_handlers = {
        "_cmd_status": ("daemon_ctrl", "_cmd_status"),
        "_cmd_pause": ("daemon_ctrl", "_cmd_pause"),
        "_cmd_resume": ("daemon_ctrl", "_cmd_resume"),
        "_cmd_unsuspend": ("daemon_ctrl", "_cmd_unsuspend"),
        "_cmd_kill": ("daemon_ctrl", "_cmd_kill"),
        "_cmd_stop": ("daemon_ctrl", "_cmd_stop"),
        "_cmd_positions": ("daemon_ctrl", "_cmd_positions"),
        "_acli_run": ("daemon_ctrl", "_acli_run"),
        "_cmd_tui": ("daemon_ctrl", "_cmd_tui"),
        "_cmd_chat": ("daemon_ctrl", "_cmd_chat"),
        "_cmd_config": ("config_ctrl", "_cmd_config"),
        "_cmd_config_edit": ("config_ctrl", "_cmd_config_edit"),
        "_cmd_config_get": ("config_ctrl", "_cmd_config_get"),
        "_cmd_config_set": ("config_ctrl", "_cmd_config_set"),
        "_cmd_config_show": ("config_ctrl", "_cmd_config_show"),
        "_cmd_config_unset": ("config_ctrl", "_cmd_config_unset"),
        "_cmd_onboarding": ("config_ctrl", "_cmd_onboarding"),
        "_cmd_doctor": ("inspect_ctrl", "_cmd_doctor"),
        "_cmd_logs": ("inspect_ctrl", "_cmd_logs"),
        "_cmd_models": ("models_ctrl", "_cmd_models"),
        "_cmd_profile": ("inspect_ctrl", "_cmd_profile"),
        "_cmd_providers": ("models_ctrl", "_cmd_providers"),
        "_cmd_sessions": ("inspect_ctrl", "_cmd_sessions"),
        "_cmd_setup": ("inspect_ctrl", "_cmd_setup"),
        "_cmd_sync_ea": ("inspect_ctrl", "_cmd_sync_ea"),
        "_cmd_ask": ("analysis_ctrl", "_cmd_ask"),
        "_cmd_analyze": ("analysis_ctrl", "_cmd_analyze"),
        "_cmd_backtest": ("analysis_ctrl", "_cmd_backtest"),
        "_cmd_stress_test": ("analysis_ctrl", "_cmd_stress_test"),
        "_cmd_backup": ("analysis_ctrl", "_cmd_backup"),
        "_cmd_benchmark": ("benchmark_ctrl", "_cmd_benchmark"),
        "_cmd_benchmark_history": ("benchmark_ctrl", "_cmd_benchmark_history"),
        "_cmd_benchmark_leaderboard": ("benchmark_ctrl", "_cmd_benchmark_leaderboard"),
        "_cmd_benchmark_models": ("benchmark_ctrl", "_cmd_benchmark_models"),
        "_cmd_benchmark_run": ("benchmark_ctrl", "_cmd_benchmark_run"),
        "_cmd_benchmark_tasks": ("benchmark_ctrl", "_cmd_benchmark_tasks"),
        "_cmd_eval": ("eval_ctrl", "_cmd_eval"),
        "handle_auth_command": ("auth_ctrl", "handle_auth_command"),
    }
    if name in _command_handlers:
        import importlib

        mod_name, func_name = _command_handlers[name]
        mod = importlib.import_module(f"monika.interfaces.cli.commands.{mod_name}")
        val = getattr(mod, func_name)
        globals()[name] = val
        return val

    raise AttributeError(f"module '{__name__}' has no attribute '{name}'")


async def _dispatch_cli(args: Any) -> None:
    import importlib

    from monika.interfaces.cli.dispatch import dispatch_cli_command

    await dispatch_cli_command(args, importlib.import_module(__name__))


def run() -> None:
    if len(sys.argv) == 2 and sys.argv[1] in ("-V", "--version"):
        from monika.interfaces.cli.commands.parser import _get_cli_version

        sys.stdout.write(f"monika {_get_cli_version()}\n")
        return

    args = parse_args()

    import logging

    from monika.application.bootstrap import install_bootstrap_hardening
    from monika.interfaces.cli.platform_compat import apply_platform_fixes

    install_bootstrap_hardening()
    apply_platform_fixes()

    READONLY_COMMANDS = {
        "status",
        "positions",
        "doctor",
        "sessions",
        "logs",
        "desks",
        "auth",
        "plugin",
        "benchmark",
        "config",
        "profile",
        "mcp",
        "mcp-serve",
        "mcp_serve",
        "runcard",
        "strategy",
        "harness-audit",
        "completion",
    }
    is_readonly = (args.command in READONLY_COMMANDS or getattr(args, "json", False)) and not getattr(
        args, "verbose", False
    )
    log_level = logging.WARNING if is_readonly else logging.INFO

    from monika.core.telemetry.activity_logger import setup_logging

    setup_logging(level=log_level)

    from monika.interfaces.cli.context import silence_cli_console_logs

    if is_readonly:
        silence_cli_console_logs()

    import importlib

    this_mod = importlib.import_module(__name__)
    DAEMON_CLIENT_COMMANDS = {"tui", "chat", "ask", "analyze"}
    if args.command in DAEMON_CLIENT_COMMANDS and not getattr(args, "no_daemon", False):
        ensure_fn = getattr(this_mod, "ensure_daemon_running")
        ensure_fn(args)

    if args.command == "tui":
        from monika.interfaces.cli.tui import run_tui

        default_url = getattr(this_mod, "DEFAULT_API_URL", "http://127.0.0.1:8000")
        run_tui(
            api_url=getattr(args, "url", default_url),
            api_key=getattr(args, "token", None),
            refresh_interval=getattr(args, "refresh", 5),
            theme_name=getattr(args, "theme", None),
        )
        return

    from monika.core.platform import run_async

    try:
        run_async(_dispatch_cli(args))
    except KeyboardInterrupt:
        _get_logger().info("CLI execution terminated by user.")
        sys.exit(130)
    except SystemExit:
        raise
    except Exception as e:
        _get_logger().critical(f"CLI encountered fatal exception: {e}", exc_info=True)
        sys.exit(1)


main = run

__all__ = [
    "BEAR_LOSS",
    "BRASS",
    "BULL_PROFIT",
    "DEFAULT_API_URL",
    "LEDGER_BOX",
    "MUTED",
    "MonikaArgumentParser",
    "PAPER",
    "PHOSPHOR_AMBER",
    "RichMonikaArgumentParser",
    "TradingAgent",
    "_acli_run",
    "_cmd_analyze",
    "_cmd_ask",
    "_cmd_backtest",
    "_cmd_backup",
    "_cmd_benchmark",
    "_cmd_benchmark_history",
    "_cmd_benchmark_leaderboard",
    "_cmd_benchmark_models",
    "_cmd_benchmark_run",
    "_cmd_benchmark_tasks",
    "_cmd_chat",
    "_cmd_config",
    "_cmd_config_edit",
    "_cmd_config_get",
    "_cmd_config_set",
    "_cmd_config_show",
    "_cmd_config_unset",
    "_cmd_doctor",
    "_cmd_kill",
    "_cmd_logs",
    "_cmd_models",
    "_cmd_onboarding",
    "_cmd_pause",
    "_cmd_positions",
    "_cmd_profile",
    "_cmd_providers",
    "_cmd_resume",
    "_cmd_sessions",
    "_cmd_setup",
    "_cmd_status",
    "_cmd_stop",
    "_cmd_stress_test",
    "_cmd_tui",
    "_cmd_unsuspend",
    "acquire_single_instance_lock",
    "arm_exit_watchdog",
    "ensure_daemon_running",
    "get_console",
    "get_daemon_pid",
    "get_ledger_box",
    "get_pid_file_path",
    "handle_auth_command",
    "is_daemon_running",
    "load_all_config",
    "load_settings",
    "main",
    "parse_args",
    "release_single_instance_lock",
    "run",
    "run_startup_checks",
    "spawn_daemon_background",
    "stamp_err",
    "stamp_exec",
    "stamp_info",
    "stamp_ok",
    "stamp_warn",
]


if __name__ == "__main__":
    run()
