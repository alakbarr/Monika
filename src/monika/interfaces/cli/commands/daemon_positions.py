"""
Status, Positions Table, TUI, and Chat CLI Command Implementations.
"""

from __future__ import annotations

import json as _json
import logging
from typing import Any, Dict

from monika.interfaces.cli.formatters import fmt_lots, fmt_price, fmt_side, fmt_usd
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


def _cli_main_mod() -> Any:
    from monika.interfaces.cli.context import cli_main

    return cli_main


async def _cmd_status(args: Any) -> int:
    from rich.panel import Panel
    from rich.table import Table
    from monika.application.services.cli_runtime_service import CliRuntimeService
    from monika.interfaces.cli.context import silence_cli_console_logs

    cli_main = _cli_main_mod()
    silence_cli_console_logs()
    logging.getLogger("monika.infrastructure.database.db").setLevel(logging.WARNING)
    logging.getLogger("alembic").setLevel(logging.WARNING)
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
    console = cli_main.get_console()

    snap = await CliRuntimeService.get_daemon_status_snapshot()
    cfg_map = snap["cfg_map"]
    open_real = snap["open_real"]
    open_paper = snap["open_paper"]

    susp_raw = cfg_map.get("suspended_symbols") or "[]"
    try:
        susp_data = _json.loads(susp_raw)
        susp_list = [str(s["symbol"]) for s in susp_data if isinstance(s, dict) and s.get("symbol")]
        susp_str = ", ".join(susp_list) if susp_list else "NONE"
    except Exception:
        susp_str = "NONE"

    is_live = str(cfg_map.get("trading_mode") or "").lower() == "live"
    mode_badge = "[bold #C59B27]■ LIVE EXECUTION[/]" if is_live else f"[bold {PAPER}]◆ PAPER SIMULATION[/]"
    is_killed = str(cfg_map.get("kill_switch") or "").lower() == "true"
    kill_badge = f"[bold {BEAR_LOSS}]■ HALTED[/]" if is_killed else f"[bold {BULL_PROFIT}]ARMED (NOMINAL)[/]"

    if snap.get("current_equity") is not None:
        equity_str = fmt_usd(snap["current_equity"], signed=False)
        daily_pnl_raw = snap.get("daily_pnl")
        daily_pnl = float(daily_pnl_raw or 0.0)
        pnl_color = BULL_PROFIT if daily_pnl >= 0 else BEAR_LOSS
        pnl_str = f"[{pnl_color}]{fmt_usd(daily_pnl, signed=True)}[/]"
        snapshot_info = f"Equity: [bold {PAPER}]{equity_str}[/] · Daily P&L: {pnl_str}"
    else:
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

    def _flag_row(param: str, raw_val: Any, is_danger_when_true: bool = True) -> None:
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
    return 0


def _render_positions_table(
    console: Any,
    *,
    title: str,
    header_color: str,
    positions: list[Any],
    include_ticket: bool,
) -> None:
    from monika.interfaces.cli.width_budget import ColumnSpec, build_responsive_table

    specs = [
        ColumnSpec("id", "ID", min_width=4, max_width=8, priority=3, flex=1),
        *([ColumnSpec("ticket", "Ticket", min_width=8, max_width=14, priority=2, flex=1)] if include_ticket else []),
        ColumnSpec("symbol", "Symbol", min_width=7, max_width=12, priority=1, flex=1),
        ColumnSpec("side", "Side", min_width=6, max_width=9, priority=1, flex=1),
        ColumnSpec("volume", "Lots", min_width=5, max_width=9, priority=1, flex=1),
        ColumnSpec("price", "Entry Price", min_width=8, max_width=14, priority=1, flex=1),
        ColumnSpec("sl", "Stop Loss", min_width=7, max_width=14, priority=2, flex=1),
        ColumnSpec("tp", "Take Profit", min_width=7, max_width=14, priority=3, flex=1),
    ]
    rows: list[Dict[str, object]] = []
    for p in positions:
        direction = str(getattr(p, "direction", "")).upper()
        side_color = BULL_PROFIT if direction in ("BUY", "LONG") else BEAR_LOSS
        sym = str(getattr(p, "symbol", "N/A"))
        row: Dict[str, object] = {
            "id": str(getattr(p, "id", None) or "-"),
            "symbol": sym,
            "side": f"[bold {side_color}]{fmt_side(direction)}[/]",
            "volume": fmt_lots(getattr(p, "volume", None)),
            "price": fmt_price(getattr(p, "entry_price", None), sym),
            "sl": fmt_price(getattr(p, "sl", None), sym) if getattr(p, "sl", None) else "-",
            "tp": fmt_price(getattr(p, "tp", None), sym) if getattr(p, "tp", None) else "-",
        }
        if include_ticket:
            row["ticket"] = str(getattr(p, "mt5_ticket", "N/A"))
        rows.append(row)

    style_map: Dict[str, str] = {"id": MUTED, "symbol": f"bold {PHOSPHOR_AMBER}"}
    if include_ticket:
        style_map["ticket"] = f"bold {PAPER}"

    tbl = build_responsive_table(
        title,
        specs,
        rows,
        console_width=getattr(console, "width", None),
        justify_map={"side": "center", "volume": "right", "price": "right", "sl": "right", "tp": "right"},
        style_map=style_map,
        box_style=get_ledger_box(),
        header_style=f"bold {header_color}",
    )
    console.print(tbl)


async def _cmd_positions(args: Any) -> int:
    from monika.application.services.portfolio_service import PortfolioService
    from monika.interfaces.cli.context import silence_cli_console_logs

    cli_main = _cli_main_mod()
    silence_cli_console_logs()
    logging.getLogger("monika.infrastructure.database.db").setLevel(logging.WARNING)
    logging.getLogger("alembic").setLevel(logging.WARNING)
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
    console = cli_main.get_console()
    paper_only = bool(getattr(args, "paper", False))

    await cli_main.init_db()
    async with cli_main.get_session() as session:
        open_real = [] if paper_only else await PortfolioService.get_open_positions(session, is_paper=False)
        open_paper = await PortfolioService.get_open_positions(session, is_paper=True)

        console.print()
        if not paper_only:
            if open_real:
                _render_positions_table(
                    console,
                    title=f"[{PHOSPHOR_AMBER}]OPEN REAL POSITIONS[/]",
                    header_color=PHOSPHOR_AMBER,
                    positions=open_real,
                    include_ticket=True,
                )
            else:
                console.print(
                    f"[{MUTED}]--- OPEN REAL POSITIONS: No active positions — Ledger clear (0 open exposure). ---[/]"
                )
            console.print()

        if open_paper:
            _render_positions_table(
                console,
                title=f"[{BRASS}]OPEN PAPER POSITIONS[/]",
                header_color=BRASS,
                positions=open_paper,
                include_ticket=False,
            )
        else:
            console.print(
                f"[{MUTED}]--- OPEN PAPER POSITIONS: No active positions — Ledger clear (0 open exposure). ---[/]"
            )
        console.print()
    return 0


async def _cmd_tui(args: Any) -> int:
    """Launch rich Textual terminal dashboard."""
    from monika.interfaces.cli.tui import run_tui

    cli_main = _cli_main_mod()
    run_tui(
        api_url=getattr(args, "url", cli_main.DEFAULT_API_URL),
        api_key=getattr(args, "token", None),
        refresh_interval=getattr(args, "refresh", 5),
        theme_name=getattr(args, "theme", None),
    )
    return 0


async def _cmd_chat(args: Any) -> int:
    """Launch interactive REPL chat with agent."""
    from monika.interfaces.cli.tui_chat import run_cli_chat

    cli_main = _cli_main_mod()
    await run_cli_chat(
        api_url=getattr(args, "url", cli_main.DEFAULT_API_URL),
        api_key=getattr(args, "token", None),
        session_id=getattr(args, "session_id", None),
        offline=getattr(args, "offline", False),
        model=getattr(args, "model", "auto"),
    )
    return 0
