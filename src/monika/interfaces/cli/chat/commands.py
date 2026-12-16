# ==============================================================================
# File: cli/chat/commands.py
# Description: Slash Command Router for Monika CLI Chat
# ==============================================================================

"""
Slash command parser and dispatcher for Monika Interactive CLI Chat.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from rich import box
from rich.markup import escape
from rich.table import Table

from monika.interfaces.cli.chat.command_actions import (
    handle_be_command,
    handle_close_command,
    handle_cycle_command,
    handle_mode_command,
    handle_unsuspend_command,
    post_api,
)
from monika.interfaces.cli.chat.command_queries import (
    handle_cron,
    handle_export,
    handle_history_query,
    handle_positions_query,
    handle_status_query,
)
from monika.interfaces.cli.chat.prompt import ChatPromptManager
from monika.interfaces.cli.chat.renderer import ChatRenderer
from monika.interfaces.cli.chat.theme import GLYPH_AGENT
from monika.interfaces.cli.theme import THEMES

AVAILABLE_THEMES = list(THEMES.keys())

logger = logging.getLogger("TradingAgent.CLI.Chat.Commands")


def _load_model_aliases() -> Dict[str, str]:
    """Dynamically loads model tiers and aliases from configured task_roles and UDMC catalog."""
    aliases: Dict[str, str] = {"auto": "auto"}
    try:
        from monika.core.config.settings import load_settings

        settings = load_settings()
        task_roles = settings.get("llm", {}).get("task_roles", {})

        tier_candidates = {
            "fast": ["chat_fast", "chat_interactive_fast", "chat_telegram", "stage1_shadow_check"],
            "medium": ["chat_medium", "chat_interactive_balanced", "chat_telegram_medium"],
            "balanced": ["chat_medium", "chat_interactive_balanced", "chat_telegram_medium"],
            "deep": ["chat_deep", "chat_interactive_reasoning", "chat_telegram_complex", "deep_research"],
            "reasoning": ["chat_deep", "chat_interactive_reasoning", "chat_telegram_complex", "deep_research"],
            "pro": ["deep_research", "chat_deep", "chat_interactive_pro"],
        }
        for tier_name, role_list in tier_candidates.items():
            for role_name in role_list:
                role_cfg = task_roles.get(role_name)
                if isinstance(role_cfg, dict) and role_cfg.get("primary"):
                    aliases[tier_name] = role_cfg["primary"]
                    break

        for role_name, role_cfg in task_roles.items():
            if isinstance(role_cfg, dict) and role_cfg.get("primary"):
                aliases[role_name.lower()] = role_cfg["primary"]
                if role_name.startswith("chat_interactive_"):
                    short_tier = role_name.replace("chat_interactive_", "").lower()
                    aliases[short_tier] = role_cfg["primary"]

        router_matrix = settings.get("benchmark", {}).get("router_matrix") or settings.get("llm", {}).get(
            "router_matrix", {}
        )
        for k, v in router_matrix.items():
            if isinstance(v, list) and v:
                aliases[k.lower()] = v[0]
            elif isinstance(v, str):
                aliases[k.lower()] = v
    except Exception as e:
        logger.debug(f"Failed loading model aliases from settings: {e}")

    try:
        from monika.core.models.candidates import get_tier_models
        from monika.core.models.resolver import build_router_matrix
        from monika.core.models.store import ModelCatalogStore

        snap = ModelCatalogStore.get_instance().get_snapshot()
        for mid, spec in snap.document.models.items():
            if spec.status == "active":
                aliases.setdefault(mid.lower(), mid)
                for a in spec.aliases:
                    aliases.setdefault(a.lower(), mid)
        for mk, mv in build_router_matrix(snap).items():
            if mv:
                aliases.setdefault(mk.lower(), mv[0])
        for tier_key in ("fast", "medium", "balanced", "deep", "reasoning", "pro"):
            if tier_key not in aliases:
                cands = get_tier_models(tier_key)
                if cands:
                    aliases[tier_key] = cands[0]
    except (OSError, ValueError, RuntimeError) as exc:
        logger.debug("Optional UDMC chat model alias lookup skipped: %s", exc)

    aliases.setdefault("analyze", aliases.get("reasoning", aliases.get("medium", "auto")))
    aliases.setdefault("research", aliases.get("pro", aliases.get("deep", "auto")))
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
        reset_callback: Optional[Callable[[], Awaitable[None]]] = None,
        workspace_root: Optional[Path] = None,
        snapshot_dir: Optional[Path] = None,
        surface: Optional[Any] = None,
        surface_dir: Optional[Path] = None,
    ):
        self.renderer = renderer
        self.prompt_manager = prompt_manager
        self.api_url = api_url.rstrip("/")
        self.api_key = api_key or os.getenv("DASHBOARD_API_KEY", "")
        self.session_id = session_id
        self.reset_callback = reset_callback
        self.workspace_root = workspace_root
        self.snapshot_dir = snapshot_dir
        self.surface = surface
        self.surface_dir = surface_dir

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
        """Evaluate user input for slash command syntax."""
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

        if cmd == "/history":
            handle_history_query(self, history_records or [])
            return CommandResult(handled=True)

        if cmd == "/theme":
            self._handle_theme_switch(arg)
            return CommandResult(handled=True)

        if cmd == "/model":
            self._handle_model_switch(arg)
            return CommandResult(handled=True)

        if cmd in ("/fast", "/analyze", "/research"):
            tier = cmd.lstrip("/")
            self._handle_model_switch(tier)
            if arg:
                return CommandResult(handled=False, output_message=arg)
            return CommandResult(handled=True)

        if cmd == "/status":
            await handle_status_query(self)
            return CommandResult(handled=True)

        if cmd == "/positions":
            await handle_positions_query(self)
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
            await handle_mode_command(self, arg)
            return CommandResult(handled=True)

        if cmd == "/close":
            await handle_close_command(self, arg)
            return CommandResult(handled=True)

        if cmd == "/be":
            await handle_be_command(self, arg)
            return CommandResult(handled=True)

        if cmd in ("/unsuspend", "/resume"):
            await handle_unsuspend_command(self)
            return CommandResult(handled=True)

        if cmd == "/cycle":
            await handle_cycle_command(self, arg)
            return CommandResult(handled=True)

        if cmd == "/export":
            handle_export(self, arg, history_records or [])
            return CommandResult(handled=True)

        if cmd == "/cron":
            handle_cron(self, arg)
            return CommandResult(handled=True)

        if cmd == "/undo":
            await self._handle_undo_command(arg)
            return CommandResult(handled=True)

        if cmd == "/tree":
            self._handle_tree_command()
            return CommandResult(handled=True)

        if cmd == "/branch":
            await self._handle_branch_command(arg)
            return CommandResult(handled=True)

        if cmd == "/checkout":
            await self._handle_checkout_command(arg)
            return CommandResult(handled=True)

        self.renderer.render_notice(
            f"Unrecognized command '{escape(cmd)}'. Type [bold]/help[/] for command catalog.",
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
            ("/model", "[name | alias]", "Switch LLM routing tier (fast, medium, analyze, research)"),
            ("/fast, /analyze, /research", "[prompt?]", "Quick-switch tier and optionally execute prompt"),
            ("/theme", "[theme_name]", "Switch UI color palette (obsidian, alabaster, high_contrast, no_color)"),
            ("/status", "None", "Display live system health, DB connection & MT5 status"),
            ("/positions", "None", "List current open trading positions with PnL & targets"),
            ("/history", "None", "Show recent turns in the current chat session"),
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
            ("/undo", "[list | snapshot_id?]", "Revert workspace files to latest/selected shadow snapshot"),
            ("/tree", "None", "Display conversation DAG branches and node counts"),
            ("/branch", "[branch_id] [seq?]", "Create a new conversation branch from latest or given seq"),
            ("/checkout", "<branch_id>", "Switch active conversation head to an existing branch"),
            ("/clear", "None", "Clear terminal screen display"),
            ("/reset, /new", "None", "Reset conversation history and in-memory session memory"),
            ("/exit, /quit", "None", "Terminate interactive session and disconnect"),
        ]
        for c, a, d in commands_info:
            table.add_row(c, a, d)

        console.print()
        console.print(table)

        kb_table = Table(
            title=f"[bold {p.accent}]TERMINAL SHORTCUTS & KEYBINDINGS[/]",
            box=box.SIMPLE,
            border_style=p.thinking_border,
            header_style=f"bold {p.muted}",
        )
        kb_table.add_column("Shortcut", style=f"bold {p.accent}", width=18)
        kb_table.add_column("Function", style=f"{p.text}")
        for k, f in [
            ("Enter", "Submit prompt query or execute command"),
            ("Shift+Enter / Alt+Enter", "Insert multi-line newline without submitting"),
            ("Ctrl+C", "Interrupt active generation turn / Cancel prompt input"),
            ("Ctrl+L", "Clear screen buffer"),
            ("Tab", "Trigger command auto-completion"),
        ]:
            kb_table.add_row(k, f)

        console.print(kb_table)
        console.print()

    async def _handle_reset_command(self) -> None:
        """Reset conversation history and in-memory state for current CLI session."""
        if self.reset_callback is not None:
            await self.reset_callback()
            return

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
            console.print(f"Current theme: [bold {p.primary}]{escape(self.renderer.theme_name)}[/]")
            console.print(f"Available themes: {available}")
            console.print(f"[dim {p.muted}]Usage: /theme <theme_name>[/]\n")
            return

        target_theme = theme_name.strip().lower()
        if target_theme not in AVAILABLE_THEMES:
            self.renderer.render_notice(
                f"Unknown theme '{escape(target_theme)}'. Available: {', '.join(AVAILABLE_THEMES)}",
                level="warn",
            )
            return

        self.renderer.set_theme(target_theme)
        self.prompt_manager.set_theme(target_theme)
        self.renderer.render_notice(f"Theme switched to '{escape(target_theme)}'.", level="success")

    def _handle_model_switch(self, model_arg: str) -> None:
        """Switch active model routing tier."""
        p = self.renderer.palette
        console = self.renderer.console

        current_aliases = _load_model_aliases()
        if not model_arg:
            aliases_fmt = ", ".join([f"[bold {p.accent}]{k}[/]" for k in sorted(current_aliases.keys())])
            console.print(f"Active model: [bold {p.primary}]{escape(self.prompt_manager.active_model)}[/]")
            console.print(f"Available tiers / aliases: {aliases_fmt}")
            console.print(f"[dim {p.muted}]Usage: /model <tier_or_name> (e.g. /model fast, /model reasoning)[/]\n")
            return

        target_alias = model_arg.strip().lower()
        resolved_model = current_aliases.get(target_alias, model_arg.strip())

        self.prompt_manager.update_telemetry(model=resolved_model)
        self.renderer.render_notice(
            f"Active model routed to '[bold]{escape(resolved_model)}[/]'.",
            level="success",
        )

    async def _post_api(self, endpoint: str, payload: Optional[Dict[str, Any]] = None) -> Tuple[bool, str]:
        return await post_api(self, endpoint, payload)

    async def _handle_mode_command(self, arg: str) -> None:
        await handle_mode_command(self, arg)

    async def _handle_close_command(self, arg: str) -> None:
        await handle_close_command(self, arg)

    async def _handle_be_command(self, arg: str) -> None:
        await handle_be_command(self, arg)

    async def _handle_unsuspend_command(self) -> None:
        await handle_unsuspend_command(self)

    async def _handle_cycle_command(self, arg: str) -> None:
        await handle_cycle_command(self, arg)

    def _handle_export(self, filepath: str, history: List[Dict[str, Any]]) -> None:
        handle_export(self, filepath, history)

    def _handle_cron(self, arg: str) -> None:
        handle_cron(self, arg)

    async def _handle_undo_command(self, arg: str) -> None:
        """List or revert workspace shadow snapshots without touching .git history."""
        from monika.core.primitives.workspace_snapshot import WorkspaceSnapshot

        ws_root = self.workspace_root if self.workspace_root is not None else Path.cwd()
        snap = WorkspaceSnapshot(ws_root, snapshot_dir=self.snapshot_dir)
        sub_arg = arg.strip()
        if sub_arg.lower() == "list":
            records = await snap.list_snapshots_async(limit=10)
            if not records:
                self.renderer.render_notice("No workspace snapshots available.", level="info")
                return
            for rec in records:
                self.renderer.console.print(f"- {rec.snapshot_id[:10]} | {rec.label} | {rec.created_at}")
            return

        target_id = sub_arg
        if not target_id:
            records = await snap.list_snapshots_async(limit=1)
            if not records:
                self.renderer.render_notice("No workspace snapshot available to revert.", level="warn")
                return
            target_id = records[0].snapshot_id

        ok = await snap.revert_to_async(target_id)
        if ok:
            self.renderer.render_notice(
                f"Workspace reverted to snapshot '{escape(target_id[:12])}'.",
                level="success",
            )
        else:
            self.renderer.render_notice(
                f"Failed to revert workspace to snapshot '{escape(target_id)}'.",
                level="warn",
            )

    def _resolve_surface(self) -> Any:
        """Return active SessionSurface, lazily loading persisted WAL when needed."""
        if self.surface is None:
            from monika.application.agent.harness.session_surface import SessionSurface

            self.surface = SessionSurface.load_or_create(self.session_id, persist_dir=self.surface_dir)
        return self.surface

    def _handle_tree_command(self) -> None:
        """Render SessionSurface branch DAG summary in a compact table."""
        surface = self._resolve_surface()
        branches = surface.branches
        active = getattr(surface, "active_branch", "main")
        p = self.renderer.palette
        table = Table(
            title=f"[bold {p.primary}]SESSION BRANCH TREE ({escape(self.session_id)})[/]",
            box=box.SIMPLE,
            border_style=p.border,
            header_style=f"bold {p.accent}",
        )
        table.add_column("Active", width=6)
        table.add_column("Branch", style=f"bold {p.text}")
        table.add_column("Nodes", justify="right")
        table.add_column("Head Seq", justify="right")
        for b_name, nodes in branches.items():
            mark = "*" if b_name == active else ""
            head_seq = str(nodes[-1]) if nodes else "-"
            table.add_row(mark, b_name, str(len(nodes)), head_seq)
        self.renderer.console.print(table)

    async def _handle_branch_command(self, arg: str) -> None:
        """List branches or fork a new branch on SessionSurface."""
        clean = arg.strip()
        if not clean:
            self._handle_tree_command()
            return
        parts = clean.split(maxsplit=1)
        branch_id = parts[0].strip()
        surface = self._resolve_surface()
        from_seq: Optional[int] = None
        if len(parts) > 1:
            try:
                from_seq = int(parts[1].strip())
            except ValueError:
                self.renderer.render_notice(f"Invalid seq '{escape(parts[1])}'. Expected integer.", level="warn")
                return
        elif surface.nodes:
            from_seq = int(surface.nodes[-1])
        if from_seq is None:
            self.renderer.render_notice("Cannot fork an empty session; send at least one message first.", level="warn")
            return
        try:
            created = surface.fork_branch(from_seq, branch_id)
            await surface.flush_nonfatal(index_in_db=False)
            self.renderer.render_notice(f"Branched '{escape(created)}' at seq {from_seq}.", level="success")
        except ValueError as exc:
            self.renderer.render_notice(escape(str(exc)), level="warn")

    async def _handle_checkout_command(self, arg: str) -> None:
        """Switch active SessionSurface branch head."""
        branch_id = arg.strip()
        if not branch_id:
            self.renderer.render_notice("Usage: /checkout <branch_id>", level="warn")
            return
        surface = self._resolve_surface()
        try:
            nodes = surface.switch_branch(branch_id)
            await surface.flush_nonfatal(index_in_db=False)
            self.renderer.render_notice(
                f"Checked out branch '{escape(branch_id)}' ({len(nodes)} nodes).",
                level="success",
            )
        except ValueError as exc:
            self.renderer.render_notice(escape(str(exc)), level="warn")

    async def _handle_status_query(self) -> None:
        await handle_status_query(self)

    async def _handle_positions_query(self) -> None:
        await handle_positions_query(self)
