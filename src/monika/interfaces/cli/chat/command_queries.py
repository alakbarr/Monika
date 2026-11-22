"""
API & Query Command Handlers for Monika CLI Chat Router.
"""

from __future__ import annotations

import json
import logging
import math
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import aiohttp
from rich import box
from rich.markup import escape
from rich.table import Table

from monika.interfaces.cli.chat.theme import (
    GLYPH_AGENT,
    GLYPH_ERROR,
    GLYPH_SUCCESS,
    GLYPH_WARN,
)
from monika.interfaces.cli.formatters import fmt_lots, fmt_price, fmt_side

logger = logging.getLogger("TradingAgent.CLI.Chat.Commands")


async def handle_status_query(router: Any) -> None:
    """Query live system health and telemetry from daemon API or local fallback."""
    p = router.renderer.palette
    console = router.renderer.console

    health_data: Optional[Dict[str, Any]] = None
    url = f"{router.api_url}/api/v1/health"
    headers = router._build_headers()

    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=2.0)) as session:
            async with session.get(url, headers=headers) as resp:
                if resp.status == 200:
                    health_data = await resp.json()
    except Exception as e:
        logger.debug(f"Failed to query /api/v1/health: {e}")

    table = Table(
        title=f"[bold {p.primary}]{GLYPH_AGENT} SYSTEM TELEMETRY & HEALTH STATUS[/]",
        box=box.ROUNDED,
        border_style=p.border,
        header_style=f"bold {p.accent}",
    )
    table.add_column("Parameter", style=f"dim {p.muted}", width=24)
    table.add_column("Status / Value", style=f"bold {p.text}")

    if health_data:
        db_status = (
            f"[bold {p.success}]{GLYPH_SUCCESS} CONNECTED[/]"
            if health_data.get("db_connected")
            else f"[bold {p.danger}]{GLYPH_ERROR} DISCONNECTED[/]"
        )
        mt5_status = (
            f"[bold {p.success}]{GLYPH_SUCCESS} ACTIVE[/]"
            if health_data.get("mt5_connected")
            else f"[bold {p.warning}]{GLYPH_WARN} NO HEARTBEAT[/]"
        )
        uptime_s = int(health_data.get("uptime_seconds", 0) or 0)
        hours, remainder = divmod(uptime_s, 3600)
        mins, secs = divmod(remainder, 60)
        uptime_str = f"{hours}h {mins}m {secs}s"

        table.add_row("Daemon Gateway", f"[bold {p.success}]ONLINE[/] ({escape(router.api_url)})")
        table.add_row("Database Engine", db_status)
        table.add_row("MetaTrader 5 Bridge", mt5_status)
        table.add_row("Daemon Uptime", uptime_str)
    else:
        table.add_row("Daemon Gateway", f"[{p.warning}]UNREACHABLE / OFFLINE[/]")
        table.add_row("Execution Mode", f"[{p.accent}]LOCAL FALLBACK ENGINE[/]")

    table.add_row("Active Model", f"[{p.primary}]{escape(str(router.prompt_manager.active_model))}[/]")
    table.add_row("Trading Desk Mode", f"[{p.accent}]{escape(str(router.prompt_manager.active_mode))}[/]")
    table.add_row("Session Identifier", f"[dim {p.muted}]{escape(str(router.session_id))}[/]")
    table.add_row("Timestamp", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"))

    console.print()
    console.print(table)
    console.print()


async def handle_positions_query(router: Any) -> None:
    """Fetch and render open positions table."""
    p = router.renderer.palette
    console = router.renderer.console

    positions_raw: Any = []
    url = f"{router.api_url}/api/v1/positions?status=open"
    headers = router._build_headers()

    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=2.5)) as session:
            async with session.get(url, headers=headers) as resp:
                if resp.status == 200:
                    positions_raw = await resp.json()
    except Exception as e:
        logger.debug(f"Failed to fetch /api/v1/positions: {e}")

    positions: List[Dict[str, Any]] = []
    if isinstance(positions_raw, list):
        positions = [pos for pos in positions_raw if isinstance(pos, dict)]
    elif isinstance(positions_raw, dict):
        extracted = positions_raw.get("positions") or positions_raw.get("data") or []
        if isinstance(extracted, list):
            positions = [pos for pos in extracted if isinstance(pos, dict)]

    if not positions:
        router.renderer.render_notice("No open positions found or gateway unreachable.", level="info")
        return

    from monika.interfaces.cli.width_budget import ColumnSpec, build_responsive_table

    specs = [
        ColumnSpec("ticket", "Ticket", min_width=7, max_width=14, priority=2, flex=1),
        ColumnSpec("symbol", "Symbol", min_width=7, max_width=12, priority=1, flex=1),
        ColumnSpec("direction", "Direction", min_width=6, max_width=10, priority=1, flex=1),
        ColumnSpec("volume", "Volume", min_width=5, max_width=9, priority=1, flex=1),
        ColumnSpec("entry", "Entry Price", min_width=8, max_width=14, priority=1, flex=1),
        ColumnSpec("sl", "SL", min_width=7, max_width=13, priority=2, flex=1),
        ColumnSpec("tp", "TP", min_width=7, max_width=13, priority=3, flex=1),
        ColumnSpec("pnl", "PnL ($)", min_width=7, max_width=12, priority=1, flex=1),
    ]
    rows: List[Dict[str, object]] = []
    for pos in positions:
        direction = str(pos.get("direction", "")).upper()
        dir_style = f"bold {p.success}" if direction in ("BUY", "LONG") else f"bold {p.danger}"
        sym = str(pos.get("symbol", "N/A"))

        pnl_raw = pos.get("pnl")
        pnl_num: Optional[float] = None
        if pnl_raw is not None and not isinstance(pnl_raw, bool) and str(pnl_raw).strip() != "":
            try:
                parsed = float(pnl_raw)
                if math.isfinite(parsed):
                    pnl_num = parsed
            except TypeError, ValueError:
                pnl_num = None
        if pnl_num is not None:
            pnl_style = f"bold {p.success}" if pnl_num >= 0 else f"bold {p.danger}"
            pnl_str = f"[{pnl_style}]{pnl_num:+.2f}[/]"
        else:
            pnl_str = "[dim]UNVERIFIED[/]"

        rows.append(
            {
                "ticket": escape(str(pos.get("mt5_ticket") or pos.get("id", "N/A"))),
                "symbol": escape(sym),
                "direction": f"[{dir_style}]{fmt_side(direction)}[/]",
                "volume": fmt_lots(pos.get("volume")),
                "entry": fmt_price(pos.get("entry_price"), sym),
                "sl": fmt_price(pos.get("sl"), sym) if pos.get("sl") else "---",
                "tp": fmt_price(pos.get("tp"), sym) if pos.get("tp") else "---",
                "pnl": pnl_str,
            }
        )

    table = build_responsive_table(
        f"[bold {p.primary}]{GLYPH_AGENT} OPEN TRADING POSITIONS[/]",
        specs,
        rows,
        console_width=getattr(console, "width", None),
        justify_map={"volume": "right", "entry": "right", "sl": "right", "tp": "right", "pnl": "right"},
        style_map={"ticket": f"dim {p.muted}", "symbol": f"bold {p.text}"},
        box_style=box.ROUNDED,
        header_style=f"bold {p.accent}",
    )

    console.print()
    console.print(table)
    console.print()


def handle_history_query(router: Any, history_records: List[Dict[str, Any]]) -> None:
    """Render recent conversation turns from the active session."""
    p = router.renderer.palette
    console = router.renderer.console
    if not history_records:
        router.renderer.render_notice("No conversation history in this session yet.", level="info")
        return

    table = Table(
        title=f"[bold {p.primary}]SESSION HISTORY ({len(history_records)} turns)[/]",
        box=box.ROUNDED,
        border_style=p.border,
        header_style=f"bold {p.accent}",
        expand=True,
    )
    table.add_column("#", width=4, justify="right", style=f"dim {p.muted}")
    table.add_column("Sender", width=10)
    table.add_column("Excerpt", style=f"{p.text}")
    for idx, entry in enumerate(history_records[-15:], 1):
        sender = escape(str(entry.get("sender", "unknown")).upper())
        snippet = escape(str(entry.get("text", "")).replace("\n", " ")[:120])
        table.add_row(str(idx), sender, snippet)
    console.print()
    console.print(table)
    console.print()


def handle_export(router: Any, filepath: str, history: List[Dict[str, Any]]) -> None:
    """Export session transcript to markdown or json safely with secret redaction."""
    if not history:
        router.renderer.render_notice("Transcript is empty; nothing to export.", level="warn")
        return

    from monika.core.security.log_redactor import redact_sensitive_text
    from monika.interfaces.cli.context import validate_cli_export_path

    raw_name = filepath.strip()
    if not raw_name:
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        out_path = Path(f"monika_chat_export_{timestamp}.md")
    else:
        try:
            out_path = validate_cli_export_path(raw_name)
        except ValueError as path_err:
            router.renderer.render_notice(escape(str(path_err)), level="error")
            return

    safe_history = [
        {
            "sender": entry.get("sender", "Unknown"),
            "text": redact_sensitive_text(str(entry.get("text", ""))),
        }
        for entry in history
    ]

    try:
        if str(out_path).endswith(".json"):
            with open(out_path, "w", encoding="utf-8") as f:
                json.dump(safe_history, f, indent=2)
        else:
            with open(out_path, "w", encoding="utf-8") as f:
                f.write("# Monika Chat Transcript Export\n")
                f.write(f"Session: `{router.session_id}` | Date: {datetime.now(timezone.utc).isoformat()}\n\n---\n\n")
                for entry in safe_history:
                    f.write(f"### {str(entry['sender']).upper()}\n\n{entry['text']}\n\n")

        router.renderer.render_notice(
            f"Transcript exported successfully to [bold]{escape(str(out_path))}[/].", level="success"
        )
    except Exception as e:
        router.renderer.render_notice(f"Failed to export transcript: {escape(str(e))}", level="error")


def handle_cron(router: Any, arg: str) -> None:
    """Inspect and manage dynamic recurring cron schedules."""
    p = router.renderer.palette
    console = router.renderer.console
    try:
        from monika.application.analysis.tools.domain.cron_tool import (
            DEFAULT_CRON_FILE,
            CronJobRecord,
            CronRegistry,
        )

        registry = CronRegistry(DEFAULT_CRON_FILE)
        parts = arg.split(maxsplit=2) if arg else []
        subcmd = parts[0].lower() if parts else "list"

        if subcmd == "list":
            jobs = registry.list_jobs()
            if not jobs:
                console.print(f"[{p.muted}]No dynamic cron schedules currently registered.[/{p.muted}]\n")
                return

            table = Table(
                title=f"[bold {p.primary}]DYNAMIC CRON SCHEDULES ({len(jobs)} Active)[/]",
                box=box.ROUNDED,
                border_style=p.border,
                header_style=f"bold {p.accent}",
                expand=True,
            )
            table.add_column("Name", style=f"bold {p.text}", width=20)
            table.add_column("Expression", style=f"{p.accent}", width=15)
            table.add_column("Status", width=10)
            table.add_column("Instruction", style=f"dim {p.muted}")

            for j in jobs:
                st = f"[bold {p.success}]ACTIVE[/]" if j.enabled else f"[{p.muted}]PAUSED[/]"
                table.add_row(escape(j.name), escape(j.cron_expression), st, escape(j.instruction[:80]))

            console.print()
            console.print(table)
            console.print(f"[dim {p.muted}]Usage: /cron add <name> <expr> <prompt> | /cron remove <name>[/]\n")
        elif subcmd == "remove" and len(parts) > 1:
            name = parts[1].strip()
            ok = registry.remove_job(name)
            if ok:
                router.renderer.render_notice(f"Cron schedule '{escape(name)}' successfully removed.", level="info")
            else:
                router.renderer.render_notice(f"Cron schedule '{escape(name)}' not found.", level="warn")
        elif subcmd == "add" and len(parts) >= 3:
            name = parts[1].strip()
            rest = parts[2].strip().split(maxsplit=1)
            expr = rest[0].strip()
            prompt = rest[1].strip() if len(rest) > 1 else ""
            if not prompt:
                router.renderer.render_notice("Usage: /cron add <name> <expr> <prompt>", level="warn")
                return
            job = CronJobRecord(
                name=name,
                cron_expression=expr,
                instruction=prompt,
                description=f"CLI: {prompt[:40]}",
                enabled=True,
                created_at=time.time(),
            )
            registry.add_job(job)
            router.renderer.render_notice(
                f"Cron schedule '{escape(name)}' ('{escape(expr)}') registered.", level="info"
            )
        else:
            router.renderer.render_notice(
                "Usage: /cron [list | add <name> <expr> <prompt> | remove <name>]", level="info"
            )
    except Exception as exc:
        router.renderer.render_notice(f"Error managing cron schedules: {escape(str(exc))}", level="error")
