# ==============================================================================
# File: cli/chat/commands.py
# Description: Slash Command Router for Monika CLI Chat
# ==============================================================================

"""
Slash command parser and dispatcher for Monika Interactive CLI Chat.
Handles local actions (/help, /model, /theme, /status, /positions, /clear, /export,
/allow, /deny, /session, /exit) with rich institutional formatting.
"""

import json
import logging
import os
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import aiohttp
from rich import box
from rich.table import Table
from rich.text import Text

from monika.interfaces.cli.chat.prompt import ChatPromptManager
from monika.interfaces.cli.chat.renderer import ChatRenderer
from monika.interfaces.cli.chat.theme import (
    GLYPH_AGENT,
    GLYPH_ARROW_RIGHT,
    GLYPH_DOT,
    GLYPH_ERROR,
    GLYPH_SUCCESS,
    GLYPH_WARN,
    ChatPalette,
)
from monika.interfaces.cli.theme import (
    THEMES,
    stamp_err,
    stamp_info,
    stamp_ok,
    stamp_warn,
)

AVAILABLE_THEMES = list(THEMES.keys())

logger = logging.getLogger("TradingAgent.CLI.Chat.Commands")


def _load_model_aliases() -> Dict[str, str]:
    """
    Dynamically loads model tiers and aliases from configured task_roles in settings.yaml.
    Does not hardcode fixed models; resolves 'fast', 'balanced', 'reasoning', 'pro', etc.
    directly from task_roles definitions.
    """
    aliases: Dict[str, str] = {"auto": "auto"}
    try:
        from monika.core.config.settings import load_settings

        settings = load_settings()
        task_roles = settings.get("llm", {}).get("task_roles", {})

        # 1. Resolve tiers from task_roles
        tier_candidates = {
            "fast": ["chat_interactive_fast", "chat_fast", "chat_telegram", "stage1_shadow_check"],
            "balanced": ["chat_interactive_balanced", "chat_balanced", "chat_telegram_medium"],
            "reasoning": ["chat_interactive_reasoning", "chat_reasoning", "chat_telegram_complex", "deep_research"],
            "pro": ["chat_interactive_pro", "chat_pro"],
        }
        for tier_name, role_list in tier_candidates.items():
            for role_name in role_list:
                role_cfg = task_roles.get(role_name)
                if isinstance(role_cfg, dict) and role_cfg.get("primary"):
                    aliases[tier_name] = role_cfg["primary"]
                    break

        # 2. Register every task_role name directly as an alias (e.g. /model chat_telegram)
        for role_name, role_cfg in task_roles.items():
            if isinstance(role_cfg, dict) and role_cfg.get("primary"):
                aliases[role_name.lower()] = role_cfg["primary"]
                if role_name.startswith("chat_interactive_"):
                    short_tier = role_name.replace("chat_interactive_", "").lower()
                    aliases[short_tier] = role_cfg["primary"]

        # 3. Register models from model_catalog and router_matrix
        for k in settings.get("llm", {}).get("model_catalog", {}).keys():
            aliases[k.lower()] = k

        for k, v in settings.get("llm", {}).get("router_matrix", {}).items():
            if isinstance(v, list) and v:
                aliases[k.lower()] = v[0]
            elif isinstance(v, str):
                aliases[k.lower()] = v
    except Exception as e:
        logger.debug(f"Failed loading model aliases from settings: {e}")

    # Fallback to sensible safe models only if settings were entirely unparseable
    if "fast" not in aliases:
        aliases["fast"] = "gemini-3.5-flash-lite"
    if "balanced" not in aliases:
        aliases["balanced"] = "gemini-3.7-flash"
    if "reasoning" not in aliases:
        aliases["reasoning"] = "gemini-3.8-flash"
    if "pro" not in aliases:
        aliases["pro"] = "gemini-3.1-pro-preview"

    return aliases


MODEL_ALIASES: Dict[str, str] = _load_model_aliases()


@dataclass
class CommandResult:
    """Outcome of a slash command evaluation."""

    handled: bool
    should_exit: bool = False
    action_payload: Optional[Dict[str, Any]] = None
    output_message: Optional[str] = None


class ChatCommandRouter:
    """Dispatches CLI slash commands and renders local desk telemetry."""

    def __init__(
        self,
        renderer: ChatRenderer,
        prompt_manager: ChatPromptManager,
        api_url: str = "http://127.0.0.1:8000",
        api_key: Optional[str] = None,
        session_id: str = "cli:repl_user",
    ):
        self.renderer = renderer
        self.prompt_manager = prompt_manager
        self.api_url = api_url.rstrip("/")
        self.api_key = api_key or os.getenv("DASHBOARD_API_KEY", "")
        self.session_id = session_id

    def _build_headers(self) -> Dict[str, str]:
        """Build authenticated HTTP headers for daemon API calls."""
        headers: Dict[str, str] = {}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
            headers["X-API-Key"] = self.api_key
        return headers

    async def handle(
        self,
        input_text: str,
        pending_action_id: Optional[str] = None,
        history_records: Optional[List[Dict[str, Any]]] = None,
    ) -> CommandResult:
        """
        Evaluate user input for slash command syntax.
        Returns CommandResult indicating whether input was handled.
        """
        stripped = input_text.strip()
        if not stripped.startswith("/"):
            return CommandResult(handled=False)

        parts = stripped.split(maxsplit=1)
        cmd = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""

        if cmd in ("/exit", "/quit", "/q"):
            self.renderer.render_notice("Terminating interactive chat session. Disconnected.", level="info")
            return CommandResult(handled=True, should_exit=True)

        if cmd == "/help":
            self._render_help_catalog()
            return CommandResult(handled=True)

        if cmd == "/clear":
            self.renderer.console.clear()
            return CommandResult(handled=True)

        if cmd in ("/reset", "/new"):
            await self._handle_reset_command()
            return CommandResult(handled=True)

        if cmd == "/theme":
            self._handle_theme_switch(arg)
            return CommandResult(handled=True)

        if cmd == "/model":
            self._handle_model_switch(arg)
            return CommandResult(handled=True)

        if cmd == "/status":
            await self._handle_status_query()
            return CommandResult(handled=True)

        if cmd == "/positions":
            await self._handle_positions_query()
            return CommandResult(handled=True)

        if cmd in ("/allow", "/yes"):
            target_id = arg or pending_action_id
            if not target_id:
                self.renderer.render_notice("No pending trade authorization proposal to approve.", level="warn")
                return CommandResult(handled=True)
            return CommandResult(
                handled=True,
                action_payload={"type": "approval_response", "action_id": target_id, "decision": "allow_once"},
            )

        if cmd in ("/session", "/allow_session"):
            target_id = arg or pending_action_id
            if not target_id:
                self.renderer.render_notice(
                    "No pending trade authorization proposal to approve for session.", level="warn"
                )
                return CommandResult(handled=True)
            return CommandResult(
                handled=True,
                action_payload={"type": "approval_response", "action_id": target_id, "decision": "allow_session"},
            )

        if cmd in ("/deny", "/no"):
            target_id = arg or pending_action_id
            if not target_id:
                self.renderer.render_notice("No pending trade authorization proposal to reject.", level="warn")
                return CommandResult(handled=True)
            return CommandResult(
                handled=True,
                action_payload={"type": "approval_response", "action_id": target_id, "decision": "deny"},
            )

        if cmd == "/mode":
            await self._handle_mode_command(arg)
            return CommandResult(handled=True)

        if cmd == "/close":
            await self._handle_close_command(arg)
            return CommandResult(handled=True)

        if cmd == "/be":
            await self._handle_be_command(arg)
            return CommandResult(handled=True)

        if cmd in ("/unsuspend", "/resume"):
            await self._handle_unsuspend_command()
            return CommandResult(handled=True)

        if cmd == "/cycle":
            await self._handle_cycle_command(arg)
            return CommandResult(handled=True)

        if cmd == "/export":
            self._handle_export(arg, history_records or [])
            return CommandResult(handled=True)

        if cmd == "/cron":
            self._handle_cron(arg)
            return CommandResult(handled=True)

        # Unrecognized slash command
        self.renderer.render_notice(
            f"Unrecognized command '{cmd}'. Type [bold]/help[/] for command catalog.",
            level="warn",
        )
        return CommandResult(handled=True)

    def _render_help_catalog(self) -> None:
        """Render comprehensive command & keybinding table."""
        p = self.renderer.palette
        console = self.renderer.console

        table = Table(
            title=f"[bold {p.primary}]{GLYPH_AGENT} MONIKA INTERACTIVE COMMAND REFERENCE[/]",
            box=box.ROUNDED,
            border_style=p.border,
            header_style=f"bold {p.accent}",
            expand=True,
        )
        table.add_column("Command", style=f"bold {p.text}", width=18)
        table.add_column("Arguments", style=f"dim {p.muted}", width=22)
        table.add_column("Description", style=f"{p.text}")

        commands_info = [
            ("/help", "None", "Display this interactive command catalog"),
            ("/model", "[name | alias]", "Switch LLM routing tier (e.g. /model fast, /model reasoning)"),
            ("/theme", "[theme_name]", "Switch UI color palette (retro_vintage, cyberpunk_neon, etc.)"),
            ("/status", "None", "Display live system health, DB connection & MT5 status"),
            ("/positions", "None", "List current open trading positions with PnL & targets"),
            ("/mode", "[paper | live]", "Inspect or toggle trading desk execution mode"),
            ("/close", "[ticket | all | symbol]", "Close specific position ticket, symbol or all positions"),
            ("/be", "[ticket | all]", "Move stop loss to breakeven for ticket or all profitable trades"),
            ("/unsuspend", "None", "Resume trading operations and clear emergency kill-switch / pause"),
            ("/cycle", "[symbol?]", "Trigger manual analysis & trading cycle immediately"),
            ("/allow", "[action_id?]", "Authorize proposed trade execution (single-trade)"),
            ("/session", "[action_id?]", "Grant 4-hour trade execution window for active session"),
            ("/deny", "[action_id?]", "Reject proposed trade execution"),
            ("/cron", "[list|add|remove]", "View and manage autonomous background cron jobs"),
            ("/export", "[filepath?]", "Export conversation transcript to Markdown or JSON"),
            ("/clear", "None", "Clear terminal screen display"),
            ("/reset", "None", "Reset conversation history and in-memory session memory"),
            ("/exit, /quit", "None", "Terminate interactive session and disconnect"),
        ]

        for c, a, d in commands_info:
            table.add_row(c, a, d)

        console.print()
        console.print(table)

        # Keybinding shortcuts panel
        kb_table = Table(
            title=f"[bold {p.accent}]TERMINAL SHORTCUTS & KEYBINDINGS[/]",
            box=box.SIMPLE,
            border_style=p.thinking_border,
            header_style=f"bold {p.muted}",
        )
        kb_table.add_column("Shortcut", style=f"bold {p.accent}", width=18)
        kb_table.add_column("Function", style=f"{p.text}")

        shortcuts = [
            ("Enter", "Submit prompt query or execute command"),
            ("Shift+Enter / Alt+Enter", "Insert multi-line newline without submitting"),
            ("Ctrl+C", "Interrupt active generation turn / Cancel prompt input"),
            ("Ctrl+L", "Clear screen buffer"),
            ("Tab", "Trigger command auto-completion"),
        ]
        for k, f in shortcuts:
            kb_table.add_row(k, f)

        console.print(kb_table)
        console.print()

    async def _handle_reset_command(self) -> None:
        """Reset conversation history and in-memory state for current CLI session."""
        from monika.core.config.settings import load_settings
        from monika.application.agent.chat_agent import ChatAgent

        self.renderer.console.clear()
        try:
            settings = load_settings()
            agent = ChatAgent(settings=settings, user_id=self.session_id, interface="cli")
            deleted = await agent.reset(self.session_id)
            self.renderer.render_notice(
                f"Conversation session reset. {deleted} message(s) cleared from memory.",
                level="success",
            )
        except Exception as err:
            logger.debug(f"[ChatCommandRouter] Reset session failed: {err}")
            self.renderer.render_notice("Conversation session reset (display cleared).", level="info")

    def _handle_theme_switch(self, theme_name: str) -> None:
        """Switch palette across renderer and prompt manager."""
        p = self.renderer.palette
        console = self.renderer.console

        if not theme_name:
            available = ", ".join([f"[bold {p.accent}]{t}[/]" for t in AVAILABLE_THEMES])
            console.print(f"Current theme: [bold {p.primary}]{self.renderer.theme_name}[/]")
            console.print(f"Available themes: {available}")
            console.print(f"[dim {p.muted}]Usage: /theme <theme_name>[/]\n")
            return

        target_theme = theme_name.strip().lower()
        if target_theme not in AVAILABLE_THEMES:
            self.renderer.render_notice(
                f"Unknown theme '{target_theme}'. Available: {', '.join(AVAILABLE_THEMES)}",
                level="warn",
            )
            return

        self.renderer.set_theme(target_theme)
        self.prompt_manager.set_theme(target_theme)
        self.renderer.render_notice(f"Theme switched to '{target_theme}'.", level="success")

    def _handle_model_switch(self, model_arg: str) -> None:
        """Switch active model routing tier."""
        p = self.renderer.palette
        console = self.renderer.console

        current_aliases = _load_model_aliases()
        if not model_arg:
            aliases_fmt = ", ".join([f"[bold {p.accent}]{k}[/]" for k in sorted(current_aliases.keys())])
            console.print(f"Active model: [bold {p.primary}]{self.prompt_manager.active_model}[/]")
            console.print(f"Available tiers / aliases: {aliases_fmt}")
            console.print(f"[dim {p.muted}]Usage: /model <tier_or_name> (e.g. /model fast, /model reasoning)[/]\n")
            return

        target_alias = model_arg.strip().lower()
        resolved_model = current_aliases.get(target_alias, model_arg.strip())

        self.prompt_manager.update_telemetry(model=resolved_model)
        self.renderer.render_notice(
            f"Active model routed to '[bold]{resolved_model}[/]'.",
            level="success",
        )

    async def _handle_status_query(self) -> None:
        """Query live system health and telemetry from daemon API or local fallback."""
        p = self.renderer.palette
        console = self.renderer.console

        health_data: Optional[Dict[str, Any]] = None
        url = f"{self.api_url}/api/v1/health"
        headers = self._build_headers()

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
            uptime_s = health_data.get("uptime_seconds", 0)
            hours, remainder = divmod(uptime_s, 3600)
            mins, secs = divmod(remainder, 60)
            uptime_str = f"{hours}h {mins}m {secs}s"

            table.add_row("Daemon Gateway", f"[bold {p.success}]ONLINE[/] ({self.api_url})")
            table.add_row("Database Engine", db_status)
            table.add_row("MetaTrader 5 Bridge", mt5_status)
            table.add_row("Daemon Uptime", uptime_str)
        else:
            table.add_row("Daemon Gateway", f"[{p.warning}]UNREACHABLE / OFFLINE[/]")
            table.add_row("Execution Mode", f"[{p.accent}]LOCAL FALLBACK ENGINE[/]")

        table.add_row("Active Model", f"[{p.primary}]{self.prompt_manager.active_model}[/]")
        table.add_row("Trading Desk Mode", f"[{p.accent}]{self.prompt_manager.active_mode}[/]")
        table.add_row("Session Identifier", f"[dim {p.muted}]{self.session_id}[/]")
        table.add_row("Timestamp", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"))

        console.print()
        console.print(table)
        console.print()

    async def _handle_positions_query(self) -> None:
        """Fetch and render open positions table."""
        p = self.renderer.palette
        console = self.renderer.console

        positions_raw: Any = []
        url = f"{self.api_url}/api/v1/positions?status=open"
        headers = self._build_headers()

        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=2.5)) as session:
                async with session.get(url, headers=headers) as resp:
                    if resp.status == 200:
                        positions_raw = await resp.json()
        except Exception as e:
            logger.debug(f"Failed to fetch /api/v1/positions: {e}")

        positions: List[Dict[str, Any]] = []
        if isinstance(positions_raw, list):
            positions = [p for p in positions_raw if isinstance(p, dict)]
        elif isinstance(positions_raw, dict):
            extracted = positions_raw.get("positions") or positions_raw.get("data") or []
            if isinstance(extracted, list):
                positions = [p for p in extracted if isinstance(p, dict)]

        if not positions:
            self.renderer.render_notice("No open positions found or gateway unreachable.", level="info")
            return

        from monika.interfaces.cli.width_budget import ColumnSpec, build_responsive_table

        specs = [
            ColumnSpec("ticket", "Ticket", min_width=7, max_width=14, priority=2, flex=1),
            ColumnSpec("symbol", "Symbol", min_width=7, max_width=12, priority=1, flex=1),
            ColumnSpec("direction", "Direction", min_width=5, max_width=10, priority=1, flex=1),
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

            pnl = pos.get("pnl")
            if pnl is not None:
                pnl_num = float(pnl)
                pnl_style = f"bold {p.success}" if pnl_num >= 0 else f"bold {p.danger}"
                pnl_str = f"[{pnl_style}]{pnl_num:+.2f}[/]"
            else:
                pnl_str = "[dim]---[/]"

            rows.append(
                {
                    "ticket": str(pos.get("mt5_ticket") or pos.get("id", "N/A")),
                    "symbol": str(pos.get("symbol", "N/A")),
                    "direction": f"[{dir_style}]{direction}[/]",
                    "volume": str(pos.get("volume", "0.0")),
                    "entry": str(pos.get("entry_price", "0.0")),
                    "sl": str(pos.get("sl", "---")),
                    "tp": str(pos.get("tp", "---")),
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

    def _handle_export(self, filepath: str, history: List[Dict[str, Any]]) -> None:
        """Export session transcript to markdown or json safely with secret redaction."""
        if not history:
            self.renderer.render_notice("Transcript is empty; nothing to export.", level="warn")
            return

        from pathlib import Path
        from rich.markup import escape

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
                self.renderer.render_notice(escape(str(path_err)), level="error")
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
                    f.write(f"Session: `{self.session_id}` | Date: {datetime.now(timezone.utc).isoformat()}\n\n---\n\n")
                    for entry in safe_history:
                        sender = entry["sender"]
                        text = entry["text"]
                        f.write(f"### {sender.upper()}\n\n{text}\n\n")

            self.renderer.render_notice(
                f"Transcript exported successfully to [bold]{escape(str(out_path))}[/].", level="success"
            )
        except Exception as e:
            self.renderer.render_notice(f"Failed to export transcript: {escape(str(e))}", level="error")

    def _handle_cron(self, arg: str) -> None:
        """Inspect and manage dynamic recurring cron schedules."""
        p = self.renderer.palette
        console = self.renderer.console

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
                    table.add_row(j.name, j.cron_expression, st, j.instruction[:80])

                console.print()
                console.print(table)
                console.print(f"[dim {p.muted}]Usage: /cron add <name> <expr> <prompt> | /cron remove <name>[/]\n")
            elif subcmd == "remove" and len(parts) > 1:
                name = parts[1].strip()
                ok = registry.remove_job(name)
                if ok:
                    self.renderer.render_notice(f"Cron schedule '{name}' successfully removed.", level="info")
                else:
                    self.renderer.render_notice(f"Cron schedule '{name}' not found.", level="warn")
            elif subcmd == "add" and len(parts) >= 3:
                name = parts[1].strip()
                rest = parts[2].strip().split(maxsplit=1)
                expr = rest[0].strip()
                prompt = rest[1].strip() if len(rest) > 1 else ""
                if not prompt:
                    self.renderer.render_notice("Usage: /cron add <name> <expr> <prompt>", level="warn")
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
                self.renderer.render_notice(f"Cron schedule '{name}' ('{expr}') registered.", level="info")
            else:
                self.renderer.render_notice(
                    "Usage: /cron [list | add <name> <expr> <prompt> | remove <name>]", level="info"
                )
        except Exception as exc:
            self.renderer.render_notice(f"Error managing cron schedules: {exc}", level="error")

    async def _post_api(self, endpoint: str, payload: Optional[Dict[str, Any]] = None) -> Tuple[bool, str]:
        """Send HTTP POST request to dashboard API."""
        url = f"{self.api_url}{endpoint}"
        headers = self._build_headers()
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4.0)) as session:
                async with session.post(url, json=payload or {}, headers=headers) as resp:
                    try:
                        data = await resp.json()
                        msg = data.get("message") or data.get("detail") or f"HTTP {resp.status}"
                    except Exception:
                        msg = await resp.text() or f"HTTP {resp.status}"
                    return resp.status < 400, str(msg)
        except Exception as e:
            return False, str(e)

    async def _handle_mode_command(self, arg: str) -> None:
        """Inspect or switch trading execution mode (PAPER vs LIVE)."""
        tokens = arg.strip().lower().split()
        if not tokens:
            current = self.prompt_manager.active_mode.upper()
            self.renderer.render_notice(
                f"Current execution mode: [bold]{current}[/]. Use '/mode paper' or '/mode live confirm' to switch.",
                level="info",
            )
            return

        target_mode = tokens[0]
        if target_mode not in ("paper", "live"):
            self.renderer.render_notice("Usage: /mode [paper | live confirm]", level="warn")
            return

        if target_mode == "live" and (len(tokens) < 2 or tokens[1] != "confirm"):
            self.renderer.render_notice(
                "Switching to LIVE mode requires explicit confirmation: type '/mode live confirm' (or '/mode live confirm --force <reason>' for audited override).",
                level="warn",
            )
            return

        force_override = "--force" in tokens
        override_reason = ""
        if force_override:
            force_idx = tokens.index("--force")
            raw_tokens = arg.strip().split()
            if force_idx + 1 < len(raw_tokens):
                override_reason = " ".join(raw_tokens[force_idx + 1 :]).strip()
            if len(override_reason) < 5:
                self.renderer.render_notice(
                    "Audited override requires a reason (min 5 chars): /mode live confirm --force <reason>",
                    level="error",
                )
                return

        mode_upper = target_mode.upper()
        headers = self._build_headers()
        payload: dict[str, Any] = {
            "settings": {
                "paper_trading": {"enabled": (mode_upper == "PAPER")},
                "trading": {"paper_trading": {"enabled": (mode_upper == "PAPER")}},
            }
        }
        if force_override:
            payload["force_graduation_override"] = True
            payload["override_reason"] = override_reason
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3.0)) as session:
                async with session.put(
                    f"{self.api_url}/api/v1/config/settings",
                    json=payload,
                    headers=headers,
                ) as resp:
                    if resp.status >= 400:
                        err_body = await resp.text()
                        self.renderer.render_notice(
                            f"Failed to switch mode to {mode_upper} (HTTP {resp.status}): {err_body[:200]}",
                            level="error",
                        )
                        return
        except Exception as exc:
            self.renderer.render_notice(f"Failed to reach Dashboard API for mode switch: {exc}", level="error")
            return

        self.prompt_manager.update_telemetry(mode=mode_upper)
        self.renderer.render_notice(f"Trading execution mode switched to [bold]{mode_upper}[/].", level="success")

    async def _handle_close_command(self, arg: str) -> None:
        """Close specific position ticket, all positions, or positions for a symbol."""
        target = arg.strip()
        if not target:
            self.renderer.render_notice("Usage: /close <ticket | all | SYMBOL>", level="warn")
            return

        if target.lower() == "all":
            ok, msg = await self._post_api("/api/v1/actions/close-batch", {"reason": "Manual close all from CLI"})
            if ok:
                self.renderer.render_notice("All active positions queued for closure.", level="success")
            else:
                self.renderer.render_notice(f"Failed to close all positions: {msg}", level="error")
        elif target.isdigit():
            ticket = int(target)
            ok, msg = await self._post_api(
                "/api/v1/actions/close-position", {"ticket": ticket, "reason": "Manual close from CLI"}
            )
            if ok:
                self.renderer.render_notice(f"Position ticket #{ticket} closed successfully.", level="success")
            else:
                self.renderer.render_notice(f"Failed to close ticket #{ticket}: {msg}", level="error")
        else:
            symbol = target.upper()
            ok, msg = await self._post_api(f"/api/v1/actions/kill-symbol/{symbol}", {})
            if ok:
                self.renderer.render_notice(f"All positions for {symbol} liquidated.", level="success")
            else:
                self.renderer.render_notice(f"Failed to close positions for {symbol}: {msg}", level="error")

    async def _handle_be_command(self, arg: str) -> None:
        """Apply breakeven stop loss for ticket or all profitable positions."""
        target = arg.strip()
        if not target or target.lower() == "all":
            ok, msg = await self._post_api("/api/v1/actions/bulk-breakeven", {"only_profit": True})
            if ok:
                self.renderer.render_notice("Bulk breakeven applied to all profitable positions.", level="success")
            else:
                self.renderer.render_notice(f"Bulk breakeven failed: {msg}", level="error")
        elif target.isdigit():
            ticket = int(target)
            ok, msg = await self._post_api(f"/api/v1/positions/{ticket}/breakeven", {})
            if ok:
                self.renderer.render_notice(f"Stop loss moved to breakeven for ticket #{ticket}.", level="success")
            else:
                self.renderer.render_notice(f"Breakeven failed for ticket #{ticket}: {msg}", level="error")
        else:
            self.renderer.render_notice("Usage: /be [ticket | all]", level="warn")

    async def _handle_unsuspend_command(self) -> None:
        """Resume trading operations and clear emergency kill/pause flags."""
        ok, msg = await self._post_api("/api/v1/actions/resume", {})
        if ok:
            self.renderer.render_notice("Trading desk resumed. Emergency pause/kill flags cleared.", level="success")
        else:
            self.renderer.render_notice(f"Failed to resume trading desk: {msg}", level="error")

    async def _handle_cycle_command(self, arg: str) -> None:
        """Trigger immediate analysis and trading cycle."""
        symbol = arg.strip().upper() if arg.strip() else None
        payload: Dict[str, Any] = {
            "forced": True,
            "reason": "Triggered via CLI /cycle",
            "context": "Triggered via CLI /cycle",
        }
        if symbol:
            payload["symbol"] = symbol
        ok, msg = await self._post_api("/api/v1/actions/trigger-cycle", payload)
        if ok:
            sym_desc = f" for {symbol}" if symbol else ""
            self.renderer.render_notice(f"Analysis & trading cycle triggered{sym_desc}.", level="success")
        else:
            self.renderer.render_notice(f"Failed to trigger cycle: {msg}", level="error")
