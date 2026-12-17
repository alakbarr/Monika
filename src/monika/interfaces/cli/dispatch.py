"""
Asynchronous CLI Command Dispatcher for Monika.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from typing import Any

logger = logging.getLogger("TradingAgent.CLI")


async def dispatch_cli_command(args: Any, main_mod: Any) -> None:
    """Route parsed CLI arguments to the appropriate controller via lazy module lookup."""
    exit_code: int = 0

    try:
        cmd = args.command
        if cmd == "status":
            res = await getattr(main_mod, "_cmd_status")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "ask":
            res = await getattr(main_mod, "_cmd_ask")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "analyze":
            res = await getattr(main_mod, "_cmd_analyze")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "backtest":
            res = await getattr(main_mod, "_cmd_backtest")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "pause":
            res = await getattr(main_mod, "_cmd_pause")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "resume":
            res = await getattr(main_mod, "_cmd_resume")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "unsuspend":
            res = await getattr(main_mod, "_cmd_unsuspend")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "kill":
            res = await getattr(main_mod, "_cmd_kill")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "stop":
            res = await getattr(main_mod, "_cmd_stop")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "positions":
            res = await getattr(main_mod, "_cmd_positions")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "chat":
            res = await getattr(main_mod, "_cmd_chat")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "config":
            res = await getattr(main_mod, "_cmd_config")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "sessions":
            res = await getattr(main_mod, "_cmd_sessions")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "logs":
            res = await getattr(main_mod, "_cmd_logs")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "doctor":
            res = await getattr(main_mod, "_cmd_doctor")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "setup":
            res = await getattr(main_mod, "_cmd_setup")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "sync-ea":
            res = await getattr(main_mod, "_cmd_sync_ea")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "onboarding":
            res = await getattr(main_mod, "_cmd_onboarding")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "profile":
            res = await getattr(main_mod, "_cmd_profile")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "models":
            res = await getattr(main_mod, "_cmd_models")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "providers":
            res = await getattr(main_mod, "_cmd_providers")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "completion":
            from monika.interfaces.cli.completion import emit_completion_script

            exit_code = emit_completion_script(getattr(args, "shell", "powershell"))
        elif cmd == "harness-audit":
            from monika.interfaces.cli.harness_audit import async_main as harness_audit_async_main

            ha_argv: list[str] = []
            if getattr(args, "json", False):
                ha_argv.append("--json")
            if getattr(args, "strict", False):
                ha_argv.append("--strict")
            if getattr(args, "include_wiring", False):
                ha_argv.append("--include-wiring")
            if getattr(args, "include_sandboxed", False):
                ha_argv.append("--include-sandboxed")
            if getattr(args, "output", None):
                ha_argv.extend(["--output", str(args.output)])
            exit_code = int(await harness_audit_async_main(ha_argv))
        elif cmd == "acp":
            from monika.application.services.acp_service import run_acp_stdio

            exit_code = int(
                await asyncio.to_thread(
                    run_acp_stdio,
                    workspace_root=getattr(args, "workspace_root", None),
                    require_auth=bool(getattr(args, "require_auth", False)),
                )
            )
        elif cmd in ("mcp-serve", "mcp_serve"):
            from monika.application.services.onboarding_service import OnboardingService

            cfg_fn = getattr(main_mod, "load_settings")
            cfg = cfg_fn(getattr(args, "config", None))
            await OnboardingService.run_mcp_stdio(cfg)
        elif cmd == "plugin":
            from monika.interfaces.cli.plugins import handle_plugin_command

            code = handle_plugin_command(args)
            if code is not None and isinstance(code, int) and code != 0:
                exit_code = code
        elif cmd == "benchmark":
            res = await getattr(main_mod, "_cmd_benchmark")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "eval":
            res = await getattr(main_mod, "_cmd_eval")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd in ("stress-test", "stresstest"):
            res = await getattr(main_mod, "_cmd_stress_test")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "backup":
            res = await getattr(main_mod, "_cmd_backup")(args)
            exit_code = int(res) if isinstance(res, int) else 0
        elif cmd == "auth":
            auth_fn = getattr(main_mod, "handle_auth_command")
            code = auth_fn(args)
            if code is not None and isinstance(code, int) and code != 0:
                exit_code = code
        elif cmd in ("daemon", "simulation", "trading", "mcp", "runcard", "upgrade", "desks", "strategy", "missions"):
            from monika.interfaces.cli.subcommands import AVAILABLE_SUBCOMMANDS

            for sc in AVAILABLE_SUBCOMMANDS:
                if sc.name == cmd:
                    code = await sc.execute(args)
                    if code is not None and isinstance(code, int) and code != 0:
                        exit_code = code
                    break
        elif cmd in ("run", None, ""):
            from monika.core.config.env_file_manager import EnvFileManager

            allow_onboarding = (
                bool(getattr(args, "allow_onboarding", False)) and getattr(args, "mode", "paper") != "live"
            )
            if not allow_onboarding and not EnvFileManager.is_configured():
                if sys.stdin and hasattr(sys.stdin, "isatty") and sys.stdin.isatty():
                    from rich.prompt import Confirm

                    console = getattr(main_mod, "get_console")()
                    console.print(
                        f"\n{getattr(main_mod, 'stamp_warn')('NOT CONFIGURED')} Monika is not configured (minimum credentials: MT5, DB, or LLM not set)."
                    )
                    if Confirm.ask("Run Interactive Setup Wizard now?", default=True):
                        await getattr(main_mod, "_cmd_setup")(args)
                        if not EnvFileManager.is_configured():
                            console.print(
                                f"{getattr(main_mod, 'stamp_warn')('ABORT')} Configuration incomplete. Exiting process.\n"
                            )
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
            await getattr(main_mod, "_acli_run")(args)
        else:
            console = getattr(main_mod, "get_console")()
            console.print(f"\n{getattr(main_mod, 'stamp_err')('COMMAND')} Unrecognized command: '{args.command}'.")
            console.print("Run 'monika --help' to see available commands.\n")
            exit_code = 2
    finally:
        try:
            close_db_fn = getattr(main_mod, "close_db", None)
            if close_db_fn is not None:
                await close_db_fn()
        except Exception as exc:
            logger.debug("CLI database cleanup skipped on shutdown: %s", exc)
    if exit_code != 0:
        sys.exit(exit_code)
