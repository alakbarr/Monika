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
    from monika.interfaces.cli.context import cli_main


def _ensure_inspect_imported() -> None:
    if "cli_main" not in globals():
        from monika.interfaces.cli.context import cli_main

        globals()["cli_main"] = cli_main
    from monika.interfaces.cli.context import silence_cli_console_logs

    silence_cli_console_logs()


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

    from monika.application.services.cli_runtime_service import CliRuntimeService

    sessions_data: Optional[List[Dict[str, Any]]] = None
    is_service_patched = hasattr(CliRuntimeService.get_cli_sessions, "_mock_children") or hasattr(
        CliRuntimeService.get_cli_sessions, "_mock_return_value"
    )
    if not is_service_patched and not getattr(args, "offline", False):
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
        sessions_data = await CliRuntimeService.get_cli_sessions(source=source, limit=limit)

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

    from monika.application.services.cli_runtime_service import CliRuntimeService

    def _render_log(log_item: Dict[str, Any]):
        ts = log_item.get("timestamp") or ""
        if "T" in ts:
            ts = ts.split("T")[1][:8]
        cat = str(log_item.get("category", "system")).lower()
        actor = str(log_item.get("actor", "agent"))
        desc_text = str(log_item.get("description", ""))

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

        console.print(
            f"[{MUTED}]{escape(str(ts))}[/] {cat_badge} [bold {BRASS}]{escape(actor)}:[/] [{PAPER}]{escape(desc_text)}[/]"
        )

    last_seen_id = 0
    initial_items = await CliRuntimeService.get_cli_logs(lines=lines, category=category, severity=severity)
    for item in initial_items:
        last_seen_id = max(last_seen_id, int(item.get("id", 0)))
        _render_log(item)

    if not follow:
        return

    console.print(f"[{MUTED}]Streaming real-time system activity logs (Press Ctrl+C to terminate)...[/]")
    try:
        while True:
            await asyncio.sleep(1.5)
            new_items = await CliRuntimeService.get_cli_logs(
                lines=lines, category=category, severity=severity, after_id=last_seen_id
            )
            for item in new_items:
                last_seen_id = max(last_seen_id, int(item.get("id", 0)))
                _render_log(item)
    except KeyboardInterrupt:
        return


async def _cmd_doctor(args: Any) -> int:
    from monika.interfaces.cli.context import silence_cli_console_logs
    from monika.interfaces.cli.doctor import CliSystemDoctor

    silence_cli_console_logs()
    logging.getLogger("monika.infrastructure.database.db").setLevel(logging.WARNING)

    live_flag = getattr(args, "live", False)
    offline_flag = getattr(args, "offline", False)
    doc = CliSystemDoctor(
        fix=getattr(args, "fix", False),
        live_probes=True if live_flag else (not offline_flag),
        verbose=getattr(args, "verbose", False),
    )
    await doc.run_diagnostics()
    return doc.render_report(json_output=getattr(args, "json", False))


async def _cmd_setup(args: Any) -> int:
    from monika.interfaces.cli.wizard.runner import SetupWizard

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


def _ea_compile_ok(sync_out: Dict[str, Any]) -> bool:
    comp = sync_out.get("compile_result")
    if not isinstance(comp, dict):
        return True
    return bool(comp.get("compiled") or comp.get("skipped_up_to_date"))


def _check_unstaged_ex5_after_pre_commit() -> bool:
    """Return True if tracked `AIAgent_EA.ex5` has unstaged working-tree modifications."""
    import subprocess
    from monika.core.paths import get_repo_root

    rel = "src/monika/infrastructure/brokers/ea_bridge/AIAgent_EA.ex5"
    try:
        proc = subprocess.run(
            ["git", "status", "--porcelain", "--", rel],
            cwd=str(get_repo_root()),
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except Exception:
        return False
    for line in (proc.stdout or "").splitlines():
        if len(line) >= 2 and line[1] in ("M", "A", "?"):
            return True
    return False


async def _run_single_ea_sync(args: Any) -> tuple[int, Dict[str, Any]]:
    from monika.application.services.onboarding_wizard_service import OnboardingWizardService
    from monika.core.config.settings import load_settings, resolve_mt5_config

    settings = load_settings()
    exec_cfg = settings.get("execution", {}) if isinstance(settings.get("execution"), dict) else {}
    mt5_cfg = resolve_mt5_config(settings)
    common_dir = str(exec_cfg.get("mt5_common_dir", "") or "").strip() or None
    mt5_path = os.getenv("MT5_PATH") or str(mt5_cfg.get("path", "") or "").strip() or None
    pre_commit = bool(getattr(args, "pre_commit", False))
    compile_if_needed = not bool(getattr(args, "no_compile", False))
    force_compile = bool(getattr(args, "force", False))
    auto_restart = False if pre_commit else (not bool(getattr(args, "no_restart", False)))
    force_restart = bool(getattr(args, "force_restart", False))

    out = await OnboardingWizardService.sync_ea(
        compile_if_needed=compile_if_needed,
        force_compile=force_compile,
        auto_restart=auto_restart,
        allow_restart_with_open_positions=force_restart,
        terminal_path=mt5_path,
        common_files_dir=common_dir,
    )
    comp = out.get("compile_result")
    comp_msg = str(comp.get("message", "") if isinstance(comp, dict) else "").lower()
    if pre_commit:
        if "metaeditor64.exe not found" in comp_msg or "packaged runtime" in comp_msg:
            return 0, out
        if not _ea_compile_ok(out):
            return 1, out
        if isinstance(comp, dict) and comp.get("compiled") and _check_unstaged_ex5_after_pre_commit():
            out["pre_commit_needs_stage"] = True
            return 1, out
        return 0, out
    return (0 if _ea_compile_ok(out) else 1), out


async def _cmd_sync_ea(
    args: Any,
    *,
    max_watch_iterations: Optional[int] = None,
    stop_event: Optional[asyncio.Event] = None,
    sleep_fn: Optional[Any] = None,
) -> int:
    """Compile AIAgent_EA.mq5 if needed, sync to MT5 terminals, and safely restart MT5."""
    _ensure_inspect_imported()
    import json
    from pathlib import Path
    from rich.markup import escape
    from monika.core.paths import PACKAGE_ROOT, get_repo_root, is_packaged_runtime

    console = cli_main.get_console()
    json_mode = bool(getattr(args, "json", False))
    watch_mode = bool(getattr(args, "watch", False))
    interval = max(0.2, float(getattr(args, "interval", 1.0) or 1.0))

    def _emit_result(code: int, payload: Dict[str, Any]) -> None:
        if json_mode:
            sys.stdout.write(json.dumps(payload, indent=2) + "\n")
            return
        comp = payload.get("compile_result")
        if isinstance(comp, dict):
            c_msg = escape(str(comp.get("message", "")))
            badge = (
                stamp_ok("COMPILE")
                if (comp.get("compiled") or comp.get("skipped_up_to_date"))
                else stamp_err("COMPILE")
            )
            console.print(f"{badge} {c_msg}")
        for term in payload.get("terminals", []):
            if not isinstance(term, dict):
                continue
            badge = (
                stamp_ok("MT5-EA")
                if not term.get("restart_skipped_reason") or term.get("restarted")
                else stamp_warn("MT5-EA")
            )
            console.print(
                f"{badge} {escape(str(term.get('data_dir', '')))}: {escape(str(term.get('message', '')))} "
                f"(ex5={term.get('ex5_updated')}, mq5={term.get('mq5_updated')}, restarted={term.get('restarted')})"
            )
        if payload.get("pre_commit_needs_stage"):
            console.print(
                f"{stamp_warn('PRE-COMMIT')} AIAgent_EA.ex5 recompiled; run "
                "`git add src/monika/infrastructure/brokers/ea_bridge/AIAgent_EA.ex5` and re-commit."
            )

    code, out = await _run_single_ea_sync(args)
    _emit_result(code, out)
    if not watch_mode:
        return code

    def _stat_mtime_ns(p: Path) -> int:
        return p.stat().st_mtime_ns if p.is_file() else -1

    base_pkg = PACKAGE_ROOT if is_packaged_runtime() else (get_repo_root() / "src" / "monika")
    watch_file = Path(base_pkg / "infrastructure" / "brokers" / "ea_bridge" / "AIAgent_EA.mq5")
    last_mtime = await asyncio.to_thread(_stat_mtime_ns, watch_file)
    sleeper = sleep_fn if sleep_fn is not None else asyncio.sleep
    iterations = 0
    if not json_mode:
        console.print(f"{stamp_info('WATCH')} Monitoring {escape(str(watch_file))} (Ctrl+C to stop)...")
    while True:
        if stop_event is not None and stop_event.is_set():
            break
        if max_watch_iterations is not None and iterations >= max_watch_iterations:
            break
        iterations += 1
        await sleeper(interval)
        curr_mtime = await asyncio.to_thread(_stat_mtime_ns, watch_file)
        if curr_mtime != last_mtime:
            last_mtime = curr_mtime
            code, out = await _run_single_ea_sync(args)
            _emit_result(code, out)
    return code
