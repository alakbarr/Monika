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
import difflib
import importlib
import importlib.util
import logging
import os
import re
import sys
import threading
import time
from typing import TYPE_CHECKING, Any, List, NoReturn, Optional

# Ensure repo root and src directories are on path
_repo_root = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
)
for _p in (_repo_root, os.path.join(_repo_root, "src")):
    if os.path.exists(_p) and _p not in sys.path:
        sys.path.insert(0, _p)

_parent_dir = _repo_root

from monika.application.bootstrap import install_bootstrap_hardening

install_bootstrap_hardening()


def _reset_terminal_modes() -> None:
    """Restore terminal mouse, screen buffer, bracketed paste, and cursor visibility on exit."""
    try:
        if sys.stdout and hasattr(sys.stdout, "isatty") and sys.stdout.isatty():
            # Disable mouse tracking (1000, 1002, 1003, 1006), exit alt buffer (1049), disable bracketed paste (2004), show cursor (25h)
            sys.stdout.write("\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l\x1b[?1049l\x1b[?2004l\x1b[?25h")
            sys.stdout.flush()
    except Exception:
        pass


atexit.register(_reset_terminal_modes)


def arm_exit_watchdog(timeout_s: float = 15.0) -> None:
    """Escort thread ensuring clean process termination if async loops hang during shutdown."""

    def _force_exit():
        time.sleep(timeout_s)
        _reset_terminal_modes()
        os._exit(0)

    t = threading.Thread(target=_force_exit, daemon=True, name="exit-watchdog")
    t.start()


from monika.interfaces.cli.platform_compat import apply_platform_fixes

apply_platform_fixes()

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

if TYPE_CHECKING:
    from monika.application.main import (
        TradingAgent,
        acquire_single_instance_lock,
        release_single_instance_lock,
        run_startup_checks,
    )
    from monika.core.config.settings import load_all_config, load_settings
    from monika.infrastructure.database.db import close_db, get_session, init_db
    from monika.infrastructure.database.models import (
        PaperTradeRecord,
        Position,
        RiskState,
        SystemConfig,
    )
    from monika.infrastructure.notifications.telegram_notifier import AgentNotifier as TelegramNotifier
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
        _cmd_onboarding,
        _cmd_pause,
        _cmd_positions,
        _cmd_profile,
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

logger = logging.getLogger("TradingAgent.CLI")


def _load_parser_module():
    if "monika.interfaces.cli.commands.parser" in sys.modules:
        return sys.modules["monika.interfaces.cli.commands.parser"]
    parser_path = os.path.join(os.path.dirname(__file__), "commands", "parser.py")
    spec = importlib.util.spec_from_file_location("monika.interfaces.cli.commands.parser", parser_path)
    if spec and spec.loader:
        mod = importlib.util.module_from_spec(spec)
        sys.modules["monika.interfaces.cli.commands.parser"] = mod
        spec.loader.exec_module(mod)
        return mod
    from monika.interfaces.cli.commands import parser

    return parser


class RichMonikaArgumentParser(argparse.ArgumentParser):
    """Custom argument parser providing fuzzy suggestions and styled Rich error panels."""

    def error(self, message: str) -> NoReturn:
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

        panel = Panel(
            f"{err_msg}\n\nRun 'python -m monika.interfaces.cli.main --help' to view all commands.",
            title=f"[bold {BEAR_LOSS}]CLI ERROR[/]",
            border_style=BEAR_LOSS,
            box=get_ledger_box(),
        )
        err_console.print(panel)
        self.exit(2)


def parse_args(args_list: Optional[List[str]] = None) -> argparse.Namespace:
    _parser_mod = _load_parser_module()
    return _parser_mod.parse_args(args_list)


MonikaArgumentParser = RichMonikaArgumentParser


def __getattr__(name: str) -> Any:
    # 1. Database
    if name in ("init_db", "close_db", "get_session"):
        from monika.infrastructure.database import db

        val = getattr(db, name)
        globals()[name] = val
        return val

    # 2. Database models
    if name in ("PaperTradeRecord", "Position", "RiskState", "SystemConfig"):
        from monika.infrastructure.database import models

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

    # 5. Notifications
    if name == "TelegramNotifier":
        from monika.infrastructure.notifications.telegram_notifier import AgentNotifier

        globals()[name] = AgentNotifier
        return AgentNotifier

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
        "_cmd_profile": ("inspect_ctrl", "_cmd_profile"),
        "_cmd_sessions": ("inspect_ctrl", "_cmd_sessions"),
        "_cmd_setup": ("inspect_ctrl", "_cmd_setup"),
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
        mod_name, func_name = _command_handlers[name]
        mod = importlib.import_module(f"monika.interfaces.cli.commands.{mod_name}")
        val = getattr(mod, func_name)
        globals()[name] = val
        return val

    raise AttributeError(f"module '{__name__}' has no attribute '{name}'")


async def _dispatch_cli(args: Any) -> None:
    this_mod = sys.modules[__name__]
    exit_code: int = 0

    try:
        cmd = args.command
        if cmd == "status":
            res = await getattr(this_mod, "_cmd_status")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "ask":
            res = await getattr(this_mod, "_cmd_ask")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "analyze":
            res = await getattr(this_mod, "_cmd_analyze")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "backtest":
            res = await getattr(this_mod, "_cmd_backtest")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "pause":
            res = await getattr(this_mod, "_cmd_pause")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "resume":
            res = await getattr(this_mod, "_cmd_resume")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "unsuspend":
            res = await getattr(this_mod, "_cmd_unsuspend")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "kill":
            res = await getattr(this_mod, "_cmd_kill")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "stop":
            res = await getattr(this_mod, "_cmd_stop")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "positions":
            res = await getattr(this_mod, "_cmd_positions")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "chat":
            res = await getattr(this_mod, "_cmd_chat")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "config":
            res = await getattr(this_mod, "_cmd_config")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "sessions":
            res = await getattr(this_mod, "_cmd_sessions")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "logs":
            res = await getattr(this_mod, "_cmd_logs")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "doctor":
            res = await getattr(this_mod, "_cmd_doctor")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "setup":
            res = await getattr(this_mod, "_cmd_setup")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "onboarding":
            res = await getattr(this_mod, "_cmd_onboarding")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "profile":
            res = await getattr(this_mod, "_cmd_profile")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "completion":
            shell = getattr(args, "shell", "powershell")
            _COMPLETION_SCRIPTS = {
                "bash": 'complete -W "run status pause resume kill stop positions unsuspend tui chat config sessions logs doctor setup onboarding profile plugin benchmark stress-test backup auth daemon trading strategy simulation desks runcard mcp upgrade harness-audit acp completion" monika\n',
                "zsh": "#compdef monika\n_monika() { compadd run status pause resume kill stop positions unsuspend tui chat config sessions logs doctor setup onboarding profile plugin benchmark stress-test backup auth daemon trading strategy simulation desks runcard mcp upgrade harness-audit acp completion }\ncompdef _monika monika\n",
                "fish": 'complete -c monika -f -a "run status pause resume kill stop positions unsuspend tui chat config sessions logs doctor setup onboarding profile plugin benchmark stress-test backup auth daemon trading strategy simulation desks runcard mcp upgrade harness-audit acp completion"\n',
                "powershell": 'Register-ArgumentCompleter -Native -CommandName monika -ScriptBlock { param($wordToComplete, $commandAst, $cursorPosition); @("run","status","pause","resume","kill","stop","positions","unsuspend","tui","chat","config","sessions","logs","doctor","setup","onboarding","profile","plugin","benchmark","stress-test","backup","auth","daemon","trading","strategy","simulation","desks","runcard","mcp","upgrade","harness-audit","acp","completion") | Where-Object { $_ -like "$wordToComplete*" } | ForEach-Object { [System.Management.Automation.CompletionResult]::new($_, $_, "ParameterValue", $_) } }\n',
            }
            sys.stdout.write(_COMPLETION_SCRIPTS.get(shell, ""))
            exit_code = 0
        elif cmd == "harness-audit":
            from monika.interfaces.cli.harness_audit import main as harness_audit_main

            ha_argv: list[str] = []
            if getattr(args, "json", False):
                ha_argv.append("--json")
            if getattr(args, "strict", False):
                ha_argv.append("--strict")
            if getattr(args, "include_wiring", False):
                ha_argv.append("--include-wiring")
            if getattr(args, "output", None):
                ha_argv.extend(["--output", str(args.output)])
            exit_code = int(harness_audit_main(ha_argv))
        elif cmd == "acp":
            import asyncio
            from monika.interfaces.gateway.acp_server import run_acp_stdio

            exit_code = int(
                await asyncio.to_thread(
                    run_acp_stdio,
                    workspace_root=getattr(args, "workspace_root", None),
                    require_auth=bool(getattr(args, "require_auth", False)),
                )
            )
        elif cmd in ("mcp-serve", "mcp_serve"):
            from monika.application.bootstrap import ensure_infra_ports_registered
            from monika.infrastructure.mcp.dispatcher import MonikaMcpDispatcher

            cfg_fn = getattr(this_mod, "load_settings")
            cfg = cfg_fn(getattr(args, "config", None))
            ensure_infra_ports_registered(cfg)
            dispatcher = MonikaMcpDispatcher(settings=cfg)
            await dispatcher.run_stdio()
        elif cmd == "plugin":
            from monika.interfaces.cli.plugins import handle_plugin_command

            code = handle_plugin_command(args)
            if code is not None and isinstance(code, int) and code != 0:
                exit_code = code
        elif cmd == "benchmark":
            res = await getattr(this_mod, "_cmd_benchmark")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "eval":
            res = await getattr(this_mod, "_cmd_eval")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd in ("stress-test", "stresstest"):
            res = await getattr(this_mod, "_cmd_stress_test")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "backup":
            res = await getattr(this_mod, "_cmd_backup")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "auth":
            auth_fn = getattr(this_mod, "handle_auth_command")
            code = auth_fn(args)
            if code is not None and isinstance(code, int) and code != 0:
                exit_code = code
        elif cmd in ("daemon", "simulation", "trading", "mcp", "runcard", "upgrade", "desks", "strategy"):
            from monika.interfaces.cli.subcommands import AVAILABLE_SUBCOMMANDS

            for sc in AVAILABLE_SUBCOMMANDS:
                if sc.name == cmd:
                    code = await sc.execute(args)
                    if code is not None and isinstance(code, int) and code != 0:
                        exit_code = code
                    break
        elif cmd in ("run", None, ""):
            # First-run interceptor for daemon execution
            from monika.core.config.env_file_manager import EnvFileManager

            if not EnvFileManager.is_configured():
                if sys.stdin and hasattr(sys.stdin, "isatty") and sys.stdin.isatty():
                    from rich.prompt import Confirm

                    console = get_console()
                    console.print(
                        f"\n{stamp_warn('NOT CONFIGURED')} Monika is not configured (minimum credentials: MT5, DB, or LLM not set)."
                    )
                    if Confirm.ask("Run Interactive Setup Wizard now?", default=True):
                        await getattr(this_mod, "_cmd_setup")(args)
                        if not EnvFileManager.is_configured():
                            console.print(f"{stamp_warn('ABORT')} Configuration incomplete. Exiting process.\n")
                            exit_code = 1
                            return
                    else:
                        console.print("Run `monika setup` to configure credentials.\n")
                        exit_code = 1
                        return
                else:
                    logger.critical(
                        "Monika is not configured (missing MT5_ACCOUNT, DATABASE_URL, or LLM keys). Run 'monika setup' first."
                    )
                    exit_code = 1
                    return

            print(f"Starting Monika (MT5 Trading Agent) in {getattr(args, 'mode', 'paper').upper()} mode...")
            await getattr(this_mod, "_acli_run")(args)
        else:
            console = get_console()
            console.print(f"\n{stamp_err('COMMAND')} Unrecognized command: '{args.command}'.")
            console.print("Run 'monika --help' to see available commands.\n")
            exit_code = 2
    finally:
        try:
            close_db_fn = getattr(this_mod, "close_db", None)
            if close_db_fn is not None:
                await close_db_fn()
        except Exception:
            pass
    if exit_code != 0:
        sys.exit(exit_code)


def run() -> None:
    args = parse_args()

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

    this_mod = sys.modules[__name__]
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
        logger.info("CLI execution terminated by user.")
        sys.exit(130)
    except SystemExit:
        raise
    except Exception as e:
        logger.critical(f"CLI encountered fatal exception: {e}", exc_info=True)
        sys.exit(1)


main = run


if __name__ == "__main__":
    run()
