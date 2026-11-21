# ==============================================================================
# File: interfaces/cli/commands/inspect_ctrl.py
# ==============================================================================

"""
Inspection, Diagnostics, and Session Commands for Monika.
Handles sessions, logs, doctor, setup, and profile management.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from typing import TYPE_CHECKING, Any, Dict, List, Optional

import aiohttp
from rich.table import Table

from monika.interfaces.cli.theme import (
    BRASS,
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
    from sqlalchemy import desc, func, select

    from monika.infrastructure.database.models import ActivityLog, TelegramConversation
    from monika.interfaces.cli.context import cli_main


def _ensure_inspect_imported() -> None:
    if "cli_main" not in globals():
        from monika.interfaces.cli.context import cli_main

        globals()["cli_main"] = cli_main
    from monika.interfaces.cli.context import silence_cli_console_logs

    silence_cli_console_logs()
    if "select" not in globals():
        import sqlalchemy

        globals()["select"] = sqlalchemy.select
        globals()["desc"] = sqlalchemy.desc
        globals()["func"] = sqlalchemy.func
    if "ActivityLog" not in globals():
        from monika.infrastructure.database.models import ActivityLog, TelegramConversation

        globals()["ActivityLog"] = ActivityLog
        globals()["TelegramConversation"] = TelegramConversation


def __getattr__(name: str) -> Any:
    _ensure_inspect_imported()
    if name in globals():
        return globals()[name]
    raise AttributeError(f"module '{__name__}' has no attribute '{name}'")


async def _cmd_sessions(args: Any) -> None:
    """List conversation sessions with metadata."""
    _ensure_inspect_imported()
    console = cli_main.get_console()

    url = getattr(args, "url", cli_main.DEFAULT_API_URL)
    token = getattr(args, "token", None) or os.getenv("DASHBOARD_API_KEY", "")
    source = getattr(args, "source", "all")
    limit = getattr(args, "limit", 20)

    sessions_data: Optional[List[Dict[str, Any]]] = None
    if not os.environ.get("PYTEST_CURRENT_TEST"):
        try:
            headers = {"X-API-Key": token} if token else {}
            timeout = aiohttp.ClientTimeout(total=2.0)
            async with aiohttp.ClientSession(headers=headers, timeout=timeout) as sess:
                q = f"?limit={limit}"
                if source != "all":
                    q += f"&source={source}"
                res = await sess.get(f"{url.rstrip('/')}/api/v1/sessions{q}")
                if res.status == 200:
                    sessions_data = await res.json()
        except Exception:
            sessions_data = None

    if sessions_data is None:
        await cli_main.init_db()
        async with cli_main.get_session() as session:
            query = (
                select(
                    TelegramConversation.telegram_user_id,
                    func.count(TelegramConversation.id).label("message_count"),
                    func.max(TelegramConversation.timestamp).label("last_active"),
                )
                .group_by(TelegramConversation.telegram_user_id)
                .order_by(desc("last_active"))
                .limit(limit)
            )
            if source == "dashboard":
                query = query.where(TelegramConversation.telegram_user_id.like("dash%"))
            elif source == "cli":
                query = query.where(TelegramConversation.telegram_user_id.like("cli%"))
            elif source == "telegram":
                query = query.where(
                    ~TelegramConversation.telegram_user_id.like("dash%"),
                    ~TelegramConversation.telegram_user_id.like("cli%"),
                )

            db_rows = (await session.execute(query)).all()
            sessions_data = []
            for r in db_rows:
                uid = str(r.telegram_user_id)
                latest = (
                    await session.execute(
                        select(TelegramConversation.message)
                        .where(TelegramConversation.telegram_user_id == uid)
                        .order_by(TelegramConversation.timestamp.desc())
                        .limit(1)
                    )
                ).first()
                sessions_data.append(
                    {
                        "session_id": uid,
                        "source": "dashboard"
                        if uid.startswith("dash")
                        else ("cli" if uid.startswith("cli") else "telegram"),
                        "message_count": r.message_count,
                        "last_active": r.last_active.isoformat() if r.last_active else "N/A",
                        "last_message": latest[0][:80] if latest else "",
                    }
                )

    from monika.interfaces.cli.width_budget import ColumnSpec, build_responsive_table

    if not sessions_data:
        console.print(f"[{MUTED}]No active conversation sessions found.[/]")
        return

    specs = [
        ColumnSpec("session_id", "Session ID", min_width=14, max_width=32, priority=1, flex=2),
        ColumnSpec("source", "Source", min_width=8, max_width=12, priority=1, flex=1),
        ColumnSpec("message_count", "Messages", min_width=6, max_width=10, priority=1, flex=1),
        ColumnSpec("last_active", "Last Active", min_width=12, max_width=19, priority=2, flex=1),
        ColumnSpec("last_message", "Last Message", min_width=16, max_width=60, priority=3, flex=3),
    ]
    rows: List[Dict[str, object]] = []
    for s in sessions_data:
        src = str(s.get("source", "unknown")).upper()
        if src == "DASHBOARD":
            src_badge = stamp_ok("DASHBOARD")
        elif src == "CLI":
            src_badge = stamp_exec("CLI")
        else:
            src_badge = stamp_info("TELEGRAM")

        rows.append(
            {
                "session_id": str(s.get("session_id", "N/A")),
                "source": src_badge,
                "message_count": str(s.get("message_count", 0)),
                "last_active": str(s.get("last_active", "N/A"))[:19].replace("T", " "),
                "last_message": str(s.get("last_message", "")),
            }
        )

    table = build_responsive_table(
        f"[{PHOSPHOR_AMBER}]Conversation Sessions[/]",
        specs,
        rows,
        console_width=getattr(console, "width", None),
        justify_map={"source": "center", "message_count": "right"},
        style_map={"session_id": PAPER, "message_count": f"bold {BRASS}", "last_active": MUTED, "last_message": PAPER},
        box_style=get_ledger_box(),
        header_style=f"bold {PHOSPHOR_AMBER}",
    )

    console.print()
    console.print(table)
    console.print()


async def _cmd_logs(args: Any) -> None:
    """Stream or tail live activity logs from DB or redacted runtime log file."""
    _ensure_inspect_imported()
    from rich.markup import escape
    from monika.application.services.log_stream_service import LogStreamService

    console = cli_main.get_console()

    lines = getattr(args, "lines", 20)
    follow = getattr(args, "follow", False)
    category = getattr(args, "category", None)
    severity = getattr(args, "severity", None)
    source = str(getattr(args, "source", "db") or "db").lower()

    if source == "file":
        filename = getattr(args, "file", "monika.log") or "monika.log"
        min_level = (severity or "INFO").upper()
        try:
            snapshot = await LogStreamService.read_recent_lines(
                filename=filename,
                min_level=min_level,
                limit=int(lines or 50),
            )
        except (PermissionError, ValueError) as path_err:
            console.print(f"{stamp_err('SECURITY')} {escape(str(path_err))}")
            return
        line_entries = snapshot.get("lines")
        if isinstance(line_entries, list):
            for entry in line_entries:
                if isinstance(entry, dict):
                    lvl = str(entry.get("level", "INFO"))
                    txt = str(entry.get("line", ""))
                    console.print(f"[{MUTED}]{escape(lvl)}[/] [{PAPER}]{escape(txt)}[/]")
        if not follow:
            return
        console.print(f"[{MUTED}]Tailing redacted log file '{escape(filename)}' (Press Ctrl+C to stop)...[/]")
        streamer = LogStreamService.create_streamer(filename=filename, min_level=min_level)
        try:
            async for redacted_line in streamer.tail(poll_interval_seconds=0.5):
                console.print(f"[{PAPER}]{escape(redacted_line)}[/]")
        except KeyboardInterrupt, asyncio.CancelledError:
            streamer.stop()
        return

    await cli_main.init_db()

    def _render_log(log_item: Dict[str, Any]):
        ts = log_item.get("timestamp") or ""
        if "T" in ts:
            ts = ts.split("T")[1][:8]
        cat = str(log_item.get("category", "system")).lower()
        actor = str(log_item.get("actor", "agent"))
        desc = str(log_item.get("description", ""))

        if cat in ("error", "critical"):
            cat_badge = stamp_err("ERROR")
        elif cat in ("warn", "warning", "risk"):
            cat_badge = stamp_warn("RISK")
        elif cat in ("trade", "trading", "order"):
            cat_badge = stamp_exec("TRADE")
        elif cat in ("analysis", "debate"):
            cat_badge = stamp_info("ANALYSIS")
        else:
            cat_badge = f"[{MUTED}][ SYSTEM ][/]"

        console.print(f"[{MUTED}]{ts}[/] {cat_badge} [bold {BRASS}]{actor}:[/] [{PAPER}]{desc}[/]")

    last_seen_id = 0
    async with cli_main.get_session() as session:
        q = select(ActivityLog).order_by(ActivityLog.timestamp.desc()).limit(lines)
        if category:
            q = q.where(ActivityLog.category == category)
        if severity:
            sev_lower = severity.lower()
            q = q.where(ActivityLog.category.ilike(f"%{sev_lower}%") | ActivityLog.description.ilike(f"%{sev_lower}%"))
        items = (await session.execute(q)).scalars().all()
        for item in reversed(items):
            last_seen_id = max(last_seen_id, item.id)
            _render_log(
                {
                    "id": item.id,
                    "timestamp": item.timestamp.isoformat() if item.timestamp else "",
                    "category": item.category,
                    "actor": item.actor,
                    "description": item.description,
                }
            )

    if not follow:
        return

    console.print(f"[{MUTED}]Streaming real-time system activity logs (Press Ctrl+C to terminate)...[/]")
    try:
        while True:
            await asyncio.sleep(1.5)
            async with cli_main.get_session() as session:
                q = select(ActivityLog).where(ActivityLog.id > last_seen_id).order_by(ActivityLog.timestamp.asc())
                if category:
                    q = q.where(ActivityLog.category == category)
                if severity:
                    sev_lower = severity.lower()
                    q = q.where(
                        ActivityLog.category.ilike(f"%{sev_lower}%") | ActivityLog.description.ilike(f"%{sev_lower}%")
                    )
                new_items = (await session.execute(q)).scalars().all()
                for item in new_items:
                    last_seen_id = max(last_seen_id, item.id)
                    _render_log(
                        {
                            "id": item.id,
                            "timestamp": item.timestamp.isoformat() if item.timestamp else "",
                            "category": item.category,
                            "actor": item.actor,
                            "description": item.description,
                        }
                    )
    except KeyboardInterrupt:
        return


async def _cmd_doctor(args: Any) -> int:
    from monika.interfaces.cli.context import silence_cli_console_logs
    from monika.interfaces.cli.doctor import SystemDoctor

    silence_cli_console_logs()
    logging.getLogger("monika.infrastructure.database.db").setLevel(logging.WARNING)

    live_flag = getattr(args, "live", False)
    offline_flag = getattr(args, "offline", False)
    doc = SystemDoctor(
        fix=getattr(args, "fix", False),
        live_probes=True if live_flag else (not offline_flag),
        verbose=getattr(args, "verbose", False),
    )
    await doc.run_diagnostics()
    return doc.render_report(json_output=getattr(args, "json", False))


async def _cmd_setup(args: Any) -> int:
    from monika.interfaces.cli.setup_wizard import SetupWizard

    wizard = SetupWizard(settings_path=getattr(args, "config", None))
    section = getattr(args, "section", "all")
    quick = getattr(args, "quick", False)
    ok = await asyncio.to_thread(wizard.run_wizard, section=section, quick=quick)
    return 0 if ok else 1


async def _cmd_profile(args: Any) -> int:
    from rich.markup import escape
    from monika.interfaces.cli.profile_manager import ProfileManager

    pm = ProfileManager()
    console = cli_main.get_console()
    action = getattr(args, "profile_action", "list") or "list"

    if action == "list":
        profiles = pm.list_profiles()
        if getattr(args, "json", False):
            import json

            sys.stdout.write(
                json.dumps(
                    [
                        {
                            "name": p.name,
                            "is_active": p.is_active,
                            "path": p.path,
                            "has_settings": p.has_settings,
                            "has_env": p.has_env,
                            "has_data": p.has_data,
                        }
                        for p in profiles
                    ],
                    indent=2,
                )
                + "\n"
            )
            return 0
        tbl = Table(
            title=f"[{PHOSPHOR_AMBER}]MONIKA PROFILES[/]",
            box=get_ledger_box(),
            header_style=f"bold {PHOSPHOR_AMBER}",
        )
        tbl.add_column("Profile", style=f"bold {BRASS}")
        tbl.add_column("Status", justify="center")
        tbl.add_column("Config Path", style=PAPER)

        for p in profiles:
            status = stamp_ok("ACTIVE") if p.is_active else f"[{MUTED}]STANDBY[/]"
            tbl.add_row(escape(p.name), status, escape(p.path))
        console.print()
        console.print(tbl)
        console.print()
        return 0
    elif action == "use":
        name = getattr(args, "name", "default")
        try:
            pm.set_active_profile(name)
            console.print(f"{stamp_ok('PROFILE')} Switched active profile to: [bold {BRASS}]{escape(str(name))}[/]")
            return 0
        except Exception as e:
            console.print(f"{stamp_err('PROFILE')} Failed to switch profile: {escape(str(e))}")
            return 1
    elif action == "create":
        name = getattr(args, "name", "")
        clone = getattr(args, "clone", None)
        try:
            p_dir = pm.create_profile(name, clone_from=clone)
            console.print(
                f"{stamp_ok('PROFILE')} Created profile [bold {BRASS}]{escape(str(name))}[/] at {escape(p_dir)}"
            )
            return 0
        except Exception as e:
            console.print(f"{stamp_err('PROFILE')} Failed to create profile: {escape(str(e))}")
            return 1
    elif action == "delete":
        name = getattr(args, "name", "")
        try:
            pm.delete_profile(name)
            console.print(f"{stamp_ok('PROFILE')} Deleted profile [bold {BRASS}]{escape(str(name))}[/]")
            return 0
        except Exception as e:
            console.print(f"{stamp_err('PROFILE')} Failed to delete profile: {escape(str(e))}")
            return 1
    elif action == "export":
        name = getattr(args, "name", "")
        zip_path = getattr(args, "zip_path", f"{name}.zip")
        try:
            out_path = pm.export_profile(name, zip_path)
            console.print(
                f"{stamp_ok('PROFILE')} Exported profile [bold {BRASS}]{escape(str(name))}[/] to {escape(out_path)}"
            )
            return 0
        except Exception as e:
            console.print(f"{stamp_err('PROFILE')} Failed to export profile: {escape(str(e))}")
            return 1
    elif action == "import":
        zip_path = getattr(args, "zip_path", "")
        name = getattr(args, "name", None)
        try:
            target_dir = pm.import_profile(zip_path, new_name=name)
            console.print(f"{stamp_ok('PROFILE')} Imported profile to {escape(target_dir)}")
            return 0
        except Exception as e:
            console.print(f"{stamp_err('PROFILE')} Failed to import profile: {escape(str(e))}")
            return 1
    return 2
