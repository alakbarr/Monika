# ==============================================================================
# File: interfaces/cli/commands/daemon_ctrl.py
# ==============================================================================

"""
Daemon Lifecycle and Direct Control Commands for Monika.
Handles run, stop, pause, resume, unsuspend, kill, status, positions, tui, and chat.
"""

import argparse
import asyncio
import logging
import os
import sys
from typing import TYPE_CHECKING, Any, Dict, List, Optional

import aiohttp

from monika.interfaces.cli.theme import (
    BEAR_LOSS,
    BRASS,
    BULL_PROFIT,
    MUTED,
    PAPER,
    PHOSPHOR_AMBER,
    get_ledger_box,
    stamp_err,
    stamp_exec,
    stamp_info,
    stamp_ok,
    stamp_warn,
)

if TYPE_CHECKING:
    from monika.application.services.portfolio_service import PortfolioService
    from monika.application.services.trading_service import TradingService
    from monika.infrastructure.database.repositories.system_config_repository import SystemConfigRepository
    from monika.interfaces.cli.context import cli_main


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
    if "SystemConfigRepository" not in globals():
        from monika.infrastructure.database.repositories.system_config_repository import SystemConfigRepository

        globals()["SystemConfigRepository"] = SystemConfigRepository


def __getattr__(name: str) -> Any:
    _ensure_daemon_imported()
    if name in globals():
        return globals()[name]
    raise AttributeError(f"module '{__name__}' has no attribute '{name}'")


logger = logging.getLogger("TradingAgent.CLI")


async def _cmd_status(args: Any) -> None:
    _ensure_daemon_imported()
    cli_main.silence_cli_console_logs()
    logging.getLogger("monika.infrastructure.database.db").setLevel(logging.WARNING)
    logging.getLogger("alembic").setLevel(logging.WARNING)
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
    console = cli_main.get_console()
    await cli_main.init_db()
    async with cli_main.get_session() as session:
        # 1. System configs
        cfg_repo = SystemConfigRepository(session)
        cfgs = await cfg_repo.get_all()
        cfg_map = {c.key: c.value for c in cfgs}

        # 2. Positions
        open_real = await PortfolioService.get_open_positions(session, is_paper=False)
        open_paper = await PortfolioService.get_open_positions(session, is_paper=True)

        susp_raw = cfg_map.get("suspended_symbols") or "[]"
        import json as _json

        try:
            susp_data = _json.loads(susp_raw)
            susp_list = [str(s["symbol"]) for s in susp_data if isinstance(s, dict) and s.get("symbol")]
            susp_str = ", ".join(susp_list) if susp_list else "NONE"
        except Exception:
            susp_str = "NONE"

        from rich.panel import Panel
        from rich.table import Table

        # L0 Safety Hero Telemetry
        is_live = str(cfg_map.get("trading_mode") or "").lower() == "live"
        mode_badge = f"[bold #C59B27]■ LIVE EXECUTION[/]" if is_live else f"[bold {PAPER}]◆ PAPER SIMULATION[/]"
        is_killed = str(cfg_map.get("kill_switch") or "").lower() == "true"
        kill_badge = f"[bold {BEAR_LOSS}]■ HALTED[/]" if is_killed else f"[bold {BULL_PROFIT}]ARMED (NOMINAL)[/]"

        try:
            from sqlalchemy import select

            from monika.infrastructure.database.models import RiskState

            res = await session.execute(select(RiskState).order_by(RiskState.id.desc()).limit(1))
            risk_state = res.scalar_one_or_none()
            if risk_state and risk_state.current_equity is not None:
                equity_str = f"${float(risk_state.current_equity):,.2f}"
                daily_pnl = float(getattr(risk_state, "daily_pnl", 0.0) or 0.0)
                pnl_color = BULL_PROFIT if daily_pnl >= 0 else BEAR_LOSS
                pnl_prefix = "+" if daily_pnl >= 0 else ""
                pnl_str = f"[{pnl_color}]{pnl_prefix}${daily_pnl:,.2f}[/]"
                snapshot_info = f"Equity: [bold {PAPER}]{equity_str}[/] · Daily P&L: {pnl_str}"
            else:
                snapshot_info = f"[{MUTED}]UNVERIFIED · NO SNAPSHOT[/]"
        except Exception:
            snapshot_info = f"[{MUTED}]UNVERIFIED · NO SNAPSHOT[/]"

        hero_text = f"Mode: {mode_badge}   Kill Switch: {kill_badge}   {snapshot_info}"
        console.print()
        console.print(
            Panel(
                hero_text,
                title=f"[{PHOSPHOR_AMBER}]AI TRADING AGENT STATUS[/]",
                border_style=PHOSPHOR_AMBER,
                box=get_ledger_box(),
            )
        )

        tbl = Table(
            title=f"[{PHOSPHOR_AMBER}]AI TRADING AGENT STATUS[/]",
            box=get_ledger_box(),
            header_style=f"bold {PHOSPHOR_AMBER}",
        )
        tbl.add_column("Parameter", style=f"bold {BRASS}")
        tbl.add_column("State", style=PAPER)
        tbl.add_column("Indicator", justify="center")

        def _flag_row(param: str, raw_val: Any, is_danger_when_true: bool = True):
            val_bool = str(raw_val).lower() == "true"
            if val_bool:
                badge = stamp_err("ACTIVE") if is_danger_when_true else stamp_ok("ACTIVE")
                state_str = f"[bold {'#8B261E' if is_danger_when_true else '#2D5A27'}]TRUE[/]"
            else:
                badge = stamp_ok("INACTIVE") if is_danger_when_true else stamp_info("STANDBY")
                state_str = f"[{MUTED}]FALSE[/]"
            tbl.add_row(param, state_str, badge)

        _flag_row("Emergency Kill Switch", cfg_map.get("kill_switch"), is_danger_when_true=True)
        _flag_row("System Paused", cfg_map.get("system_paused"), is_danger_when_true=True)
        _flag_row("Budget Paused", cfg_map.get("budget_pause"), is_danger_when_true=True)
        _flag_row("Auto-Execute Mode", cfg_map.get("auto_execute"), is_danger_when_true=False)
        tbl.add_row("Suspended Symbols", susp_str, stamp_warn("SUSPENDED") if susp_str != "NONE" else stamp_ok("CLEAR"))
        tbl.add_row(
            "Open Real Positions",
            str(len(open_real)),
            stamp_exec(f"{len(open_real)} LOT") if open_real else f"[{MUTED}][ 0 ][/]",
        )
        tbl.add_row(
            "Open Paper Positions",
            str(len(open_paper)),
            stamp_info(f"{len(open_paper)} POS") if open_paper else f"[{MUTED}][ 0 ][/]",
        )

        console.print(tbl)
        console.print()


async def _cmd_pause(args: Any) -> None:
    _ensure_daemon_imported()
    console = cli_main.get_console()
    await cli_main.init_db()
    async with cli_main.get_session() as session:
        await TradingService.pause_trading(session, reason="CLI pause command", actor="cli_admin")
    try:
        import aiohttp

        settings = cli_main.load_settings()
        port = settings.get("dashboard", {}).get("port", 8000)
        async with aiohttp.ClientSession() as http_sess:
            async with http_sess.post(
                f"http://127.0.0.1:{port}/api/v1/actions/pause",
                timeout=aiohttp.ClientTimeout(total=2.0),
            ) as resp:
                if resp.status in (200, 201):
                    console.print(f"{stamp_ok('FORWARD')} Signal forwarded to running Dashboard daemon API.")
    except Exception:
        pass
    console.print(f"{stamp_ok('PAUSE')} System trading paused successfully.")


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

    settings = (
        cli_main.load_settings(getattr(args, "config", None))
        if getattr(args, "config", None)
        else cli_main.load_settings()
    )
    port = settings.get("dashboard", {}).get("port", 8000) if isinstance(settings, dict) else 8000
    base_url = (getattr(args, "url", None) or f"http://127.0.0.1:{port}" or DEFAULT_API_URL).rstrip("/")
    headers = resolve_api_headers(
        getattr(args, "token", None),
        settings if isinstance(settings, dict) else None,
        api_url=base_url,
    )
    try:
        import aiohttp

        async with aiohttp.ClientSession(headers=headers) as http_sess:
            async with http_sess.post(
                f"{base_url}/api/v1/actions/resume",
                timeout=aiohttp.ClientTimeout(total=2.0),
            ) as resp:
                if resp.status in (200, 201):
                    console.print(f"{stamp_ok('FORWARD')} Signal forwarded to running Dashboard daemon API.")
                elif resp.status >= 400:
                    console.print(f"{stamp_warn('API')} Dashboard API returned HTTP {resp.status} on resume.")
    except Exception:
        pass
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

    settings = (
        cli_main.load_settings(getattr(args, "config", None))
        if getattr(args, "config", None)
        else cli_main.load_settings()
    )
    port = settings.get("dashboard", {}).get("port", 8000) if isinstance(settings, dict) else 8000
    base_url = (getattr(args, "url", None) or f"http://127.0.0.1:{port}" or DEFAULT_API_URL).rstrip("/")
    headers = resolve_api_headers(
        getattr(args, "token", None),
        settings if isinstance(settings, dict) else None,
        api_url=base_url,
    )
    try:
        import aiohttp

        async with aiohttp.ClientSession(headers=headers) as http_sess:
            async with http_sess.post(
                f"{base_url}/api/v1/actions/unsuspend",
                json={"symbol": sym if not is_all else "ALL"},
                timeout=aiohttp.ClientTimeout(total=2.0),
            ) as resp:
                if resp.status in (200, 201):
                    console.print(f"{stamp_ok('FORWARD')} Signal forwarded to running Dashboard daemon API.")
    except Exception:
        pass

    if is_all:
        if cleared:
            console.print(
                f"{stamp_ok('UNSUSPEND')} Successfully lifted trading suspension on all instruments: {', '.join(cleared)}"
            )
        else:
            console.print(f"{stamp_info('STATUS')} No instruments currently suspended.")
    else:
        if ok:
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

    # Step 1 (<5ms): Latch disk kill_switch.flag and in-memory ESTOP FIRST, never blocked by DB/network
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
        import aiohttp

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

    # Mark clean shutdown flag so auto-restart loop scripts won't loop
    try:
        from monika.application.agent.task_registry import mark_clean_shutdown

        mark_clean_shutdown()
    except Exception:
        pass

    # Try API shutdown first if API is up
    if not force:
        try:
            from monika.interfaces.cli.context import resolve_api_headers

            url = getattr(args, "url", cli_main.DEFAULT_API_URL).rstrip("/")
            headers = resolve_api_headers(getattr(args, "token", None))
            timeout = aiohttp.ClientTimeout(total=2.0)
            async with aiohttp.ClientSession(headers=headers, timeout=timeout) as session:
                async with session.post(f"{url}/api/v1/actions/shutdown"):
                    pass
        except Exception:
            pass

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
                    pass
            if not stopped and psutil.pid_exists(pid):
                proc.kill()
                try:
                    await asyncio.to_thread(proc.wait, timeout=3.0)
                    stopped = True
                except Exception:
                    pass
        else:
            stopped = True
    except psutil.NoSuchProcess:
        stopped = True
    except Exception as e:
        console.print(f"{stamp_warn('STOP')} Termination notice: {e}")

    pid_file = cli_main.get_pid_file_path()
    if stopped and pid_file and os.path.exists(pid_file):
        try:
            os.remove(pid_file)
        except Exception:
            pass

    if stopped:
        console.print(f"{stamp_ok('STOP')} Monika daemon (PID {pid}) stopped successfully.")
        return 0
    console.print(f"{stamp_err('STOP')} Failed to confirm termination of Monika daemon (PID {pid}).")
    return 1


async def _cmd_positions(args: Any) -> None:
    _ensure_daemon_imported()
    cli_main.silence_cli_console_logs()
    logging.getLogger("monika.infrastructure.database.db").setLevel(logging.WARNING)
    logging.getLogger("alembic").setLevel(logging.WARNING)
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
    console = cli_main.get_console()
    await cli_main.init_db()
    async with cli_main.get_session() as session:
        open_real = await PortfolioService.get_open_positions(session, is_paper=False)
        open_paper = await PortfolioService.get_open_positions(session, is_paper=True)

        from monika.interfaces.cli.width_budget import ColumnSpec, build_responsive_table

        console.print()
        if open_real:
            real_specs = [
                ColumnSpec("id", "ID", min_width=4, max_width=8, priority=3, flex=1),
                ColumnSpec("ticket", "Ticket", min_width=8, max_width=14, priority=2, flex=1),
                ColumnSpec("symbol", "Symbol", min_width=7, max_width=12, priority=1, flex=1),
                ColumnSpec("side", "Side", min_width=5, max_width=8, priority=1, flex=1),
                ColumnSpec("volume", "Lots", min_width=5, max_width=8, priority=1, flex=1),
                ColumnSpec("price", "Open Price", min_width=8, max_width=14, priority=1, flex=1),
                ColumnSpec("sl", "Stop Loss", min_width=7, max_width=14, priority=2, flex=1),
                ColumnSpec("tp", "Take Profit", min_width=7, max_width=14, priority=3, flex=1),
            ]
            real_rows = [
                {
                    "id": str(p.id or "-"),
                    "ticket": str(getattr(p, "mt5_ticket", "N/A")),
                    "symbol": str(p.symbol),
                    "side": (
                        f"[bold {BULL_PROFIT}]BUY[/]" if p.direction.upper() == "BUY" else f"[bold {BEAR_LOSS}]SELL[/]"
                    ),
                    "volume": f"{float(p.volume):.2f}",
                    "price": str(p.entry_price),
                    "sl": str(p.sl or "-"),
                    "tp": str(p.tp or "-"),
                }
                for p in open_real
            ]
            tbl_real = build_responsive_table(
                f"[{PHOSPHOR_AMBER}]OPEN REAL POSITIONS[/]",
                real_specs,
                real_rows,
                console_width=getattr(console, "width", None),
                justify_map={"side": "center", "volume": "right", "price": "right", "sl": "right", "tp": "right"},
                style_map={"id": MUTED, "ticket": f"bold {PAPER}", "symbol": f"bold {PHOSPHOR_AMBER}"},
                box_style=get_ledger_box(),
                header_style=f"bold {PHOSPHOR_AMBER}",
            )
            console.print(tbl_real)
        else:
            console.print(
                f"[{MUTED}]--- OPEN REAL POSITIONS: No active positions — Ledger clear (0 open exposure). ---[/]"
            )

        console.print()
        if open_paper:
            paper_specs = [
                ColumnSpec("id", "ID", min_width=4, max_width=8, priority=3, flex=1),
                ColumnSpec("symbol", "Symbol", min_width=7, max_width=12, priority=1, flex=1),
                ColumnSpec("side", "Side", min_width=5, max_width=8, priority=1, flex=1),
                ColumnSpec("volume", "Lots/Risk", min_width=6, max_width=10, priority=1, flex=1),
                ColumnSpec("price", "Entry Price", min_width=8, max_width=14, priority=1, flex=1),
                ColumnSpec("sl", "Stop Loss", min_width=7, max_width=14, priority=2, flex=1),
                ColumnSpec("tp", "Take Profit", min_width=7, max_width=14, priority=3, flex=1),
            ]
            paper_rows = [
                {
                    "id": str(p.id or "-"),
                    "symbol": str(p.symbol),
                    "side": (
                        f"[bold {BULL_PROFIT}]BUY[/]" if p.direction.upper() == "BUY" else f"[bold {BEAR_LOSS}]SELL[/]"
                    ),
                    "volume": f"{float(p.volume):.2f}" if isinstance(p.volume, (int, float)) else str(p.volume),
                    "price": str(p.entry_price),
                    "sl": str(p.sl or "-"),
                    "tp": str(p.tp or "-"),
                }
                for p in open_paper
            ]
            tbl_paper = build_responsive_table(
                f"[{BRASS}]OPEN PAPER POSITIONS[/]",
                paper_specs,
                paper_rows,
                console_width=getattr(console, "width", None),
                justify_map={"side": "center", "volume": "right", "price": "right", "sl": "right", "tp": "right"},
                style_map={"id": MUTED, "symbol": f"bold {PHOSPHOR_AMBER}"},
                box_style=get_ledger_box(),
                header_style=f"bold {BRASS}",
            )
            console.print(tbl_paper)
        else:
            console.print(
                f"[{MUTED}]--- OPEN PAPER POSITIONS: No active positions — Ledger clear (0 open exposure). ---[/]"
            )
        console.print()


async def _acli_run(args: Any) -> None:
    """Asynchronous CLI execution pipeline."""
    _ensure_daemon_imported()
    if not cli_main.acquire_single_instance_lock():
        logger.error("Another TradingAgent instance is currently active. Aborting.")
        sys.exit(1)

    # 1. Load config
    if getattr(args, "config", None):
        if not os.path.exists(args.config):
            logger.critical(f"Config file not found at: {args.config}")
            raise FileNotFoundError(f"Custom configuration file not found: {args.config}")
        settings = cli_main.load_all_config(settings_path=args.config)
    else:
        settings = cli_main.load_all_config()

    # 2. Configure Trading Mode & Tier
    mode = getattr(args, "mode", "paper")
    is_dry_run = mode == "paper"

    from monika.core.config.settings import get_installation_tier

    active_tier = get_installation_tier(settings)
    if active_tier == "trial" and mode != "live":
        from pathlib import Path

        data_dir = Path.cwd() / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        db_path = (data_dir / "monika.db").resolve()
        os.environ["MONIKA_TIER"] = "trial"
        os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{db_path.as_posix()}"
        os.environ["PAPER_TRADING_MODE"] = "true"

    if mode == "live":
        if active_tier == "trial":
            logger.critical(
                "Live capital execution is blocked on 'trial' tier. Run 'monika upgrade' to upgrade to PostgreSQL Full tier."
            )
            sys.exit(1)
        if not getattr(args, "confirm_live", False):
            if sys.stdin and hasattr(sys.stdin, "isatty") and sys.stdin.isatty():
                confirmation = await asyncio.to_thread(
                    input,
                    "CRITICAL WARNING: Live capital execution deployment requested. Type 'CONFIRM_LIVE' to proceed: ",
                )
                if confirmation.strip() != "CONFIRM_LIVE":
                    logger.warning("Live capital execution cancelled by operator. Aborting.")
                    sys.exit(0)
            else:
                logger.critical(
                    "Live capital execution requires explicit operator confirmation or '--confirm-live' flag. Aborting."
                )
                sys.exit(1)
        settings.setdefault("paper_trading", {})["enabled"] = False
        settings.setdefault("trading", {}).setdefault("paper_trading", {})["enabled"] = False
        if getattr(args, "auto_execute", False):
            settings.setdefault("trading", {})["auto_execute"] = True
        logger.warning("[WARNING] Starting in LIVE execution mode. Real capital will be traded via MT5.")
    else:
        settings.setdefault("paper_trading", {})["enabled"] = True
        settings.setdefault("trading", {}).setdefault("paper_trading", {})["enabled"] = True
        logger.info(f"Starting in PAPER trading mode (simulation) [Tier: {active_tier.upper()}].")

    # Configure Gemini Rate Limiter limits from settings
    from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import configure_from_settings

    configure_from_settings(settings)

    # Auto-detect and spawn Antigravity Bridge Server in a separate terminal if needed
    try:
        from monika.infrastructure.auth.antigravity_bridge import (
            ensure_antigravity_bridge_running,
            is_antigravity_needed_in_settings,
        )

        if is_antigravity_needed_in_settings(settings):
            logger.info(
                "[Antigravity] Detected 'provider: antigravity' in settings.yaml. Ensuring Antigravity Bridge is running..."
            )
            await asyncio.to_thread(ensure_antigravity_bridge_running)
    except Exception as exc:
        logger.warning("[Antigravity] Notice while checking Antigravity Bridge: %s", exc)

    # Auto-detect and spawn TimesFM 3.0 Sidecar if configured in settings
    try:
        from monika.core.config.settings import get_timesfm_config
        from monika.infrastructure.ml.timesfm_engine import ensure_timesfm_sidecar_running

        tfm_cfg = get_timesfm_config(settings)
        if tfm_cfg.get("enabled", True) and tfm_cfg.get("mode", "sidecar") == "sidecar":
            logger.info("[TimesFM] Ensuring TimesFM 3.0 Sidecar is running...")
            await asyncio.to_thread(
                ensure_timesfm_sidecar_running,
                sidecar_url=str(tfm_cfg.get("sidecar_url", "http://127.0.0.1:8002")),
                device=str(tfm_cfg.get("device", "cpu")),
                model_id=str(tfm_cfg.get("model_id", "google/timesfm-3.0-pytorch")),
            )
    except Exception as exc:
        logger.warning("[TimesFM] Notice while checking TimesFM Sidecar: %s", exc)

    # 3. Init DB & Health Checks
    from monika.application.agent.monitors.startup_watchdog import global_startup_watchdog
    from monika.application.bootstrap import bootstrap_application
    from monika.interfaces.runtime_wiring import build_interface_overrides

    global_startup_watchdog.report_progress("container_bootstrap", lease_seconds=60.0)
    container = bootstrap_application(
        settings=settings,
        overrides=build_interface_overrides(is_dry_run=is_dry_run),
    )

    global_startup_watchdog.report_progress("database_initialization", lease_seconds=60.0)
    logger.info("Initializing database...")
    await cli_main.init_db()

    global_startup_watchdog.report_progress("startup_health_checks", lease_seconds=120.0)
    logger.info("Running startup health checks...")
    checks_ok = await cli_main.run_startup_checks(settings)
    if not checks_ok:
        logger.critical("Startup checks failed. Aborting.")
        await cli_main.close_db()
        sys.exit(1)

    # 4. Instantiate & Start Agent
    global_startup_watchdog.report_progress("agent_instantiation", lease_seconds=60.0)
    agent = cli_main.TradingAgent(settings=settings, dry_run=is_dry_run, container=container)
    try:
        global_startup_watchdog.report_progress("agent_lifecycle_start", lease_seconds=90.0)
        await agent.start()
    finally:
        await cli_main.close_db()


async def _cmd_tui(args: Any) -> None:
    """Launch rich Textual terminal dashboard."""
    from monika.interfaces.cli.tui import run_tui

    run_tui(
        api_url=getattr(args, "url", cli_main.DEFAULT_API_URL),
        api_key=getattr(args, "token", None),
        refresh_interval=getattr(args, "refresh", 5),
    )


async def _cmd_chat(args: Any) -> None:
    """Launch interactive REPL chat with agent."""
    from monika.interfaces.cli.tui_chat import run_cli_chat

    await run_cli_chat(
        api_url=getattr(args, "url", cli_main.DEFAULT_API_URL),
        api_key=getattr(args, "token", None),
        session_id=getattr(args, "session_id", None),
        offline=getattr(args, "offline", False),
        model=getattr(args, "model", "auto"),
    )
