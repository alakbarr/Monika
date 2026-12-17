# ==============================================================================
# File: interfaces/cli/commands/daemon_ctrl.py
# ==============================================================================

"""
Daemon Lifecycle and Direct Control Commands for Monika.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from typing import TYPE_CHECKING, Any, List, Optional

import aiohttp

from monika.interfaces.cli.commands.daemon_positions import _cmd_chat, _cmd_positions, _cmd_status, _cmd_tui
from monika.interfaces.cli.commands.daemon_runner import _acli_run
from monika.interfaces.cli.theme import stamp_err, stamp_info, stamp_ok, stamp_warn

if TYPE_CHECKING:
    from monika.application.services.portfolio_service import PortfolioService
    from monika.application.services.trading_service import TradingService
    from monika.interfaces.cli.context import cli_main

logger = logging.getLogger("TradingAgent.CLI")


def _ensure_daemon_imported() -> None:
    if "cli_main" not in globals():
        from monika.interfaces.cli.context import cli_main

        globals()["cli_main"] = cli_main
    from monika.interfaces.cli.context import silence_cli_console_logs

    silence_cli_console_logs()
    if "PortfolioService" not in globals():
        from monika.application.services.portfolio_service import PortfolioService

        globals()["PortfolioService"] = PortfolioService
    if "TradingService" not in globals():
        from monika.application.services.trading_service import TradingService

        globals()["TradingService"] = TradingService


def __getattr__(name: str) -> Any:
    _ensure_daemon_imported()
    if name in globals():
        return globals()[name]
    raise AttributeError(f"module '{__name__}' has no attribute '{name}'")


async def _cmd_pause(args: Any) -> int:
    _ensure_daemon_imported()
    from monika.interfaces.cli.context import DEFAULT_API_URL, resolve_api_headers

    console = cli_main.get_console()
    await cli_main.init_db()
    async with cli_main.get_session() as session:
        await TradingService.pause_trading(session, reason="CLI pause command", actor="cli_admin")
    cfg_path = getattr(args, "config", None)
    settings = cli_main.load_settings(cfg_path) if cfg_path else cli_main.load_settings()
    port = settings.get("dashboard", {}).get("port", 8000) if isinstance(settings, dict) else 8000
    base_url = (getattr(args, "url", None) or f"http://127.0.0.1:{port}" or DEFAULT_API_URL).rstrip("/")
    headers = resolve_api_headers(
        getattr(args, "token", None),
        settings if isinstance(settings, dict) else None,
        api_url=base_url,
    )
    try:
        async with aiohttp.ClientSession(headers=headers) as http_sess:
            async with http_sess.post(
                f"{base_url}/api/v1/actions/pause",
                timeout=aiohttp.ClientTimeout(total=2.0),
            ) as resp:
                if resp.status in (200, 201):
                    console.print(f"{stamp_ok('FORWARD')} Signal forwarded to running Dashboard daemon API.")
                elif resp.status >= 400:
                    console.print(f"{stamp_warn('API')} Dashboard API returned HTTP {resp.status} on pause.")
    except Exception as exc:
        logger.debug("Daemon pause signal forwarding skipped: %s", exc)
    console.print(f"{stamp_ok('PAUSE')} System trading paused successfully.")
    return 0


async def _cmd_resume(args: Any) -> int:
    _ensure_daemon_imported()
    console = cli_main.get_console()
    if not getattr(args, "yes", False):
        if sys.stdin and hasattr(sys.stdin, "isatty") and sys.stdin.isatty():
            conf = await asyncio.to_thread(
                input, f"{stamp_warn('CONFIRM')} Resume trading operations and clear all pause flags? Type 'RESUME': "
            )
            if conf.strip() != "RESUME":
                console.print(f"{stamp_err('ABORT')} Operation aborted by operator.")
                return 1
        else:
            console.print(
                f"{stamp_err('FAILED')} Resume command in non-interactive environment requires '-y' / '--yes' flag."
            )
            return 1

    from monika.application.agent.estop import is_estop_active
    from monika.core import paths as core_paths

    flag_active = (core_paths.get_data_dir() / "kill_switch.flag").exists() or is_estop_active()
    if flag_active and not getattr(args, "clear_kill_switch", False):
        console.print(
            f"{stamp_err('BLOCKED')} Emergency disk kill_switch.flag or ESTOP sentinel is active. "
            "Pass '--clear-kill-switch' explicitly to clear a kill-switch halt."
        )
        return 1

    await cli_main.init_db()
    async with cli_main.get_session() as session:
        await TradingService.resume_trading(session, actor="cli_admin")

    from monika.interfaces.cli.context import DEFAULT_API_URL, resolve_api_headers

    cfg_path = getattr(args, "config", None)
    settings = cli_main.load_settings(cfg_path) if cfg_path else cli_main.load_settings()
    port = settings.get("dashboard", {}).get("port", 8000) if isinstance(settings, dict) else 8000
    base_url = (getattr(args, "url", None) or f"http://127.0.0.1:{port}" or DEFAULT_API_URL).rstrip("/")
    headers = resolve_api_headers(
        getattr(args, "token", None),
        settings if isinstance(settings, dict) else None,
        api_url=base_url,
    )
    try:
        async with aiohttp.ClientSession(headers=headers) as http_sess:
            async with http_sess.post(
                f"{base_url}/api/v1/actions/resume",
                timeout=aiohttp.ClientTimeout(total=2.0),
            ) as resp:
                if resp.status in (200, 201):
                    console.print(f"{stamp_ok('FORWARD')} Signal forwarded to running Dashboard daemon API.")
                elif resp.status >= 400:
                    console.print(f"{stamp_warn('API')} Dashboard API returned HTTP {resp.status} on resume.")
    except Exception as exc:
        logger.debug("Daemon resume signal forwarding skipped: %s", exc)
    console.print(
        f"{stamp_ok('RESUME')} System trading resumed (all pause, kill-switch, and suspension flags cleared)."
    )
    return 0


async def _cmd_unsuspend(args: Any) -> int:
    _ensure_daemon_imported()
    console = cli_main.get_console()
    is_all = bool(getattr(args, "all", False))
    raw_sym = getattr(args, "symbol", None)
    sym = raw_sym.strip().upper() if isinstance(raw_sym, str) and raw_sym.strip() else None
    if not is_all and not sym:
        console.print(
            f"{stamp_err('USAGE')} Specify a symbol ('--symbol EURUSD') or pass '--all' to unsuspend all symbols."
        )
        return 2

    await cli_main.init_db()
    cleared: List[str] = []
    ok = False
    async with cli_main.get_session() as session:
        from monika.application.analytics.paper_tracker import PaperTracker

        tracker = PaperTracker()
        if is_all or not sym:
            cleared = await tracker.unsuspend_all(session)
        else:
            ok = await tracker.unsuspend_symbol(session, sym)

    from monika.interfaces.cli.context import DEFAULT_API_URL, resolve_api_headers

    cfg_path = getattr(args, "config", None)
    settings = cli_main.load_settings(cfg_path) if cfg_path else cli_main.load_settings()
    port = settings.get("dashboard", {}).get("port", 8000) if isinstance(settings, dict) else 8000
    base_url = (getattr(args, "url", None) or f"http://127.0.0.1:{port}" or DEFAULT_API_URL).rstrip("/")
    headers = resolve_api_headers(
        getattr(args, "token", None),
        settings if isinstance(settings, dict) else None,
        api_url=base_url,
    )
    try:
        async with aiohttp.ClientSession(headers=headers) as http_sess:
            async with http_sess.post(
                f"{base_url}/api/v1/actions/unsuspend",
                json={"symbol": sym if not is_all else "ALL"},
                timeout=aiohttp.ClientTimeout(total=2.0),
            ) as resp:
                if resp.status in (200, 201):
                    console.print(f"{stamp_ok('FORWARD')} Signal forwarded to running Dashboard daemon API.")
    except Exception as exc:
        logger.debug("Daemon reload signal forwarding skipped: %s", exc)

    if is_all:
        if cleared:
            console.print(
                f"{stamp_ok('UNSUSPEND')} Successfully lifted trading suspension on all instruments: {', '.join(cleared)}"
            )
        else:
            console.print(f"{stamp_info('STATUS')} No instruments currently suspended.")
    elif ok:
        console.print(f"{stamp_ok('UNSUSPEND')} Successfully lifted trading suspension on symbol {sym}.")
    else:
        console.print(f"{stamp_info('STATUS')} Symbol {sym} not found in active suspension list.")
    return 0


async def _cmd_kill(args: Any) -> int:
    _ensure_daemon_imported()
    console = cli_main.get_console()
    if not getattr(args, "yes", False):
        if sys.stdin and hasattr(sys.stdin, "isatty") and sys.stdin.isatty():
            conf = await asyncio.to_thread(
                input, f"{stamp_warn('KILL')} CRITICAL ALERT: Trigger EMERGENCY KILL SWITCH? Type 'KILL' to confirm: "
            )
            if conf.strip() != "KILL":
                console.print(f"{stamp_err('ABORT')} Operation aborted by operator.")
                return 1
        else:
            console.print(
                f"{stamp_err('FAILED')} Kill switch command in non-interactive environment requires '-y' / '--yes' flag."
            )
            return 1

    from monika.interfaces.cli.context import DEFAULT_API_URL, latch_disk_kill_switch, resolve_api_headers

    disk_latched = await asyncio.to_thread(latch_disk_kill_switch, "CLI Emergency Kill")
    console.print(f"{stamp_err('EMERGENCY KILL SWITCH')} EMERGENCY KILL SWITCH FLAG SET TO TRUE.")
    if disk_latched:
        console.print(f"{stamp_ok('DISK FLAG')} Local kill_switch.flag latched (<5ms fail-closed).")

    cfg_path = getattr(args, "config", None)
    try:
        settings = cli_main.load_settings(cfg_path) if cfg_path else cli_main.load_settings()
    except Exception:
        settings = {}
    port = settings.get("dashboard", {}).get("port", 8000) if isinstance(settings, dict) else 8000
    base_url = (getattr(args, "url", None) or f"http://127.0.0.1:{port}" or DEFAULT_API_URL).rstrip("/")
    headers = resolve_api_headers(
        getattr(args, "token", None),
        settings if isinstance(settings, dict) else None,
        api_url=base_url,
    )

    async def _persist_db_kill() -> bool:
        async with asyncio.timeout(3.0):
            await cli_main.init_db()
            async with cli_main.get_session() as session:
                await TradingService.emergency_kill(session, reason="CLI Emergency Kill", actor="cli_admin")
            return True

    async def _notify_api_kill() -> tuple[bool, Optional[int]]:
        async with aiohttp.ClientSession(headers=headers) as http_sess:
            async with http_sess.post(
                f"{base_url}/api/v1/actions/emergency-kill",
                timeout=aiohttp.ClientTimeout(total=3.0),
            ) as resp:
                return resp.status in (200, 201), resp.status

    db_res, api_res = await asyncio.gather(_persist_db_kill(), _notify_api_kill(), return_exceptions=True)
    db_ok = db_res is True
    api_ok = isinstance(api_res, tuple) and bool(api_res[0])

    if api_ok:
        console.print(f"{stamp_ok('FORWARD')} Signal forwarded to running Dashboard daemon API.")
    elif isinstance(api_res, tuple) and api_res[1] is not None:
        console.print(f"{stamp_warn('API')} Dashboard API returned HTTP {api_res[1]} on emergency-kill.")

    if db_ok and not api_ok:
        console.print(
            f"{stamp_info('DATABASE')} Kill signal recorded in database. PositionGuardian will safely close all open positions."
        )
    elif not db_ok:
        console.print(f"{stamp_warn('DATABASE')} Could not record kill signal in DB: {db_res}")

    if not (disk_latched or db_ok or api_ok):
        console.print(f"{stamp_err('FAILED')} Emergency kill failed across disk, database, and API!")
        return 1

    console.print(f"{stamp_err('HALTED')} All trading operations permanently halted.")
    return 0


async def _cmd_stop(args: Any) -> int:
    """Stop running Monika daemon gracefully."""
    _ensure_daemon_imported()
    console = cli_main.get_console()
    force = getattr(args, "force", False)

    pid = cli_main.get_daemon_pid()
    if not pid:
        console.print(f"{stamp_info('STOP')} No active Monika daemon found running.")
        return 0

    import psutil

    console.print(f"{stamp_info('STOP')} Stopping Monika daemon (PID: {pid})...")
    try:
        from monika.application.agent.task_registry import mark_clean_shutdown

        mark_clean_shutdown()
    except Exception as exc:
        logger.debug("Clean shutdown mark write skipped during daemon stop: %s", exc)

    if not force:
        try:
            from monika.interfaces.cli.context import resolve_api_headers

            url = getattr(args, "url", cli_main.DEFAULT_API_URL).rstrip("/")
            headers = resolve_api_headers(getattr(args, "token", None), api_url=url)
            timeout = aiohttp.ClientTimeout(total=2.0)
            async with aiohttp.ClientSession(headers=headers, timeout=timeout) as session:
                async with session.post(f"{url}/api/v1/actions/shutdown"):
                    pass
        except Exception as exc:
            logger.debug("Graceful daemon HTTP shutdown request skipped: %s", exc)

    stopped = False
    try:
        if psutil.pid_exists(pid):
            proc = psutil.Process(pid)
            if not force:
                proc.terminate()
                try:
                    await asyncio.to_thread(proc.wait, timeout=5.0)
                    stopped = True
                except psutil.TimeoutExpired:
                    logger.debug("Timed out waiting for daemon PID %s process exit; checking escalation.", pid)
            if not stopped and psutil.pid_exists(pid):
                proc.kill()
                try:
                    await asyncio.to_thread(proc.wait, timeout=3.0)
                    stopped = True
                except Exception as exc:
                    logger.debug("Graceful daemon terminate wait interrupted: %s", exc)
        else:
            stopped = True
    except psutil.NoSuchProcess:
        stopped = True
    except Exception as e:
        console.print(f"{stamp_warn('STOP')} Termination notice: {e}")

    def _cleanup_pid_file_sync(path: Optional[str]) -> None:
        if stopped and path and os.path.exists(path):
            try:
                os.remove(path)
            except OSError as exc:
                logger.debug("Non-fatal PID file removal note: %s", exc)

    pid_file = cli_main.get_pid_file_path()
    await asyncio.to_thread(_cleanup_pid_file_sync, pid_file)

    if stopped:
        console.print(f"{stamp_ok('STOP')} Monika daemon (PID {pid}) stopped successfully.")
        return 0
    console.print(f"{stamp_err('STOP')} Failed to confirm termination of Monika daemon (PID {pid}).")
    return 1


__all__ = [
    "_acli_run",
    "_cmd_chat",
    "_cmd_kill",
    "_cmd_pause",
    "_cmd_positions",
    "_cmd_resume",
    "_cmd_status",
    "_cmd_stop",
    "_cmd_tui",
    "_cmd_unsuspend",
]
