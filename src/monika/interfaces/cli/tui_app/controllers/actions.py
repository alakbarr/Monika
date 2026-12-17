# ==============================================================================
# File: interfaces/cli/tui_app/controllers/actions.py
# Description: TUI command bar, circuit breakers & Command Palette dispatcher
# ==============================================================================

from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

import aiohttp
from rich.markup import escape
from textual.widgets import Input, RichLog, TabbedContent

from monika.core.config.settings import load_settings
from monika.interfaces.cli.busy_input import InputDelivery
from monika.interfaces.cli.theme import THEMES
from monika.interfaces.cli.tui_app.controllers.navigation import TAB_ORDER
from monika.interfaces.cli.tui_app.widgets import KillConfirmModalScreen

logger = logging.getLogger("TradingAgent.TUI")


class TuiActionDispatcher:
    """Handles user keybindings, pause/kill circuit breakers, command bar, and palette."""

    def __init__(self, app: Any) -> None:
        self.app = app
        self._http_session: Optional[aiohttp.ClientSession] = None

    def _resolve_api_base_url(self) -> str:
        raw = getattr(self.app, "api_url", None)
        if isinstance(raw, str) and raw.strip():
            return raw.strip().rstrip("/")
        try:
            settings = getattr(self.app, "settings", None) or load_settings()
            dash = (settings.get("dashboard") or {}) if isinstance(settings, dict) else {}
            url = dash.get("url") or dash.get("base_url")
            if isinstance(url, str) and url.strip():
                return url.strip().rstrip("/")
            port = dash.get("port")
            if port:
                return f"http://127.0.0.1:{int(port)}"
        except Exception as exc:
            logger.debug("Dashboard port settings lookup fell back to default URL: %s", exc)
        from monika.interfaces.cli.tui_app.constants import DEFAULT_API_URL

        return DEFAULT_API_URL.rstrip("/")

    async def _get_http_session(self) -> aiohttp.ClientSession:
        if self._http_session is None or self._http_session.closed:
            self._http_session = aiohttp.ClientSession()
        return self._http_session

    async def close(self) -> None:
        if self._http_session is not None and not self._http_session.closed:
            await self._http_session.close()
        self._http_session = None

    def safe_write_log(self, message: str, selector: str = "#activity_log") -> None:
        ws_client = getattr(self.app, "ws_client", None)
        if ws_client is not None:
            ws_client.safe_write_log(message, selector=selector)
            return
        try:
            screen_stack = getattr(self.app, "screen_stack", None)
            target_screen = screen_stack[0] if screen_stack else self.app
            target_screen.query_one(selector, RichLog).write(message)
        except Exception as exc:
            logger.debug("TUI log widget write skipped (%s): %s", selector, exc)

    async def dispatch_steer(self, msg: str, mode: str = "steer") -> None:
        base_url = self._resolve_api_base_url()
        dispatched = False
        if not self.app.standalone:
            try:
                from monika.interfaces.cli.context import resolve_api_headers

                headers = resolve_api_headers(token=getattr(self.app, "api_key", None), api_url=base_url)
                http_sess = await self._get_http_session()
                async with http_sess.post(
                    f"{base_url}/api/v1/actions/steer",
                    json={"message": msg, "mode": mode},
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(total=2.0),
                ) as res:
                    if res.status == 200:
                        dispatched = True
            except Exception as exc:
                logger.debug("TUI remote dispatch failed: %s", exc)
        if not dispatched:
            try:
                from monika.application.services.cli_runtime_service import CliRuntimeService

                await CliRuntimeService.inject_tui_steer(msg, mode)
                dispatched = True
            except Exception as dbe:
                logger.debug("[TUI] DB steer fallback error: %s", dbe)
        self.safe_write_log(f"[bold green]\\[OK] Steer Dispatched ({mode}):[/] {escape(msg)}", "#analysis_detail_log")
        self.safe_write_log(f"[bold {self.app.theme_pack.accent}]⟳ Mid-stream steer injected:[/] {escape(msg)}")

    async def action_pause(self, force_hotkey: bool = False) -> None:
        if not force_hotkey and self.app._is_input_focused():
            return
        self.safe_write_log("[bold yellow]\\[PAUSED] Pausing system trading...[/]")
        from monika.application.services.cli_runtime_service import CliRuntimeService
        from monika.interfaces.cli.context import resolve_api_headers

        is_standalone = bool(getattr(self.app, "standalone", False))

        async def _db_pause() -> bool:
            async with asyncio.timeout(3.0):
                await CliRuntimeService.pause_trading(reason="TUI Pause Action", actor="tui_operator")
                return True

        async def _api_pause() -> tuple[bool, Optional[int]]:
            base_url = self._resolve_api_base_url()
            headers = resolve_api_headers(token=getattr(self.app, "api_key", None), api_url=base_url)
            http_sess = await self._get_http_session()
            async with http_sess.post(
                f"{base_url}/api/v1/actions/pause",
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=2.0),
            ) as resp:
                return resp.status < 400, resp.status

        tasks = [_db_pause()] + ([] if is_standalone else [_api_pause()])
        results = await asyncio.gather(*tasks, return_exceptions=True)
        db_ok = results[0] is True
        api_res = results[1] if len(results) > 1 else None
        api_ok = isinstance(api_res, tuple) and bool(api_res[0])
        if isinstance(api_res, tuple) and not api_ok and api_res[1] is not None:
            self.safe_write_log(f"[bold red]\\[ERROR] Pause API returned HTTP {api_res[1]}[/]")
        if not db_ok:
            self.safe_write_log(f"[bold red]\\[ERROR] DB pause failed: {results[0]}[/]")
        if not db_ok and not api_ok:
            try:
                self.app.notify("PAUSE FAILED across DB and API!", severity="error")
            except Exception as exc:
                logger.debug("TUI notify skipped after pause failure: %s", exc)
        await self.app.refresh_data()

    def action_kill(self, force_hotkey: bool = False) -> None:
        if not force_hotkey and self.app._is_input_focused():
            return

        def handle_decision(confirmed: Optional[bool]) -> None:
            if confirmed:
                self.app._track_task(asyncio.create_task(self.execute_kill()))

        self.app.push_screen(KillConfirmModalScreen(), handle_decision)

    async def execute_kill(self) -> None:
        from monika.application.services.cli_runtime_service import CliRuntimeService
        from monika.interfaces.cli.context import latch_disk_kill_switch, resolve_api_headers

        disk_ok = await asyncio.to_thread(latch_disk_kill_switch, "TUI Emergency Kill")
        self.safe_write_log("[bold red]\\[EMERGENCY] TRIGGERING EMERGENCY KILL SWITCH...[/]")
        if disk_ok:
            self.safe_write_log("[bold green]\\[OK] Disk kill_switch.flag latched.[/]")

        async def _db_kill() -> bool:
            async with asyncio.timeout(3.0):
                await CliRuntimeService.emergency_kill(reason="TUI Emergency Kill", actor="tui_operator")
                return True

        async def _api_kill() -> tuple[bool, Optional[int]]:
            base_url = self._resolve_api_base_url()
            headers = resolve_api_headers(token=getattr(self.app, "api_key", None), api_url=base_url)
            http_sess = await self._get_http_session()
            async with http_sess.post(
                f"{base_url}/api/v1/kill",
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=3.0),
            ) as resp:
                return resp.status < 300, resp.status

        is_standalone = bool(getattr(self.app, "standalone", False))
        tasks = [_db_kill()] + ([] if is_standalone else [_api_kill()])
        results = await asyncio.gather(*tasks, return_exceptions=True)
        db_ok = results[0] is True
        api_res = results[1] if len(results) > 1 else None
        api_ok = isinstance(api_res, tuple) and bool(api_res[0])
        if isinstance(api_res, tuple) and not api_ok and api_res[1] is not None:
            self.safe_write_log(f"[bold red]\\[ERROR] Kill API returned HTTP {api_res[1]}[/]")
        if not db_ok:
            self.safe_write_log(f"[bold yellow]\\[WARNING] DB kill persistence error: {results[0]}[/]")
        if not (disk_ok or db_ok or api_ok):
            self.safe_write_log("[bold red]\\[CRITICAL] EMERGENCY KILL FAILED ACROSS ALL LAYERS![/]")
            try:
                self.app.notify("EMERGENCY KILL FAILED! Check logs immediately.", severity="error")
            except Exception as exc:
                logger.debug("TUI notify skipped after emergency kill failure: %s", exc)
        await self.app.refresh_data()

    async def execute_palette_command(self, cmd: Optional[str]) -> None:
        """Execute Command Palette choice directly instead of dumping into STEER input."""
        if not cmd:
            return
        norm = cmd.strip().lower().lstrip(":")
        tab_target = f"tab_{norm}"
        if tab_target in TAB_ORDER:
            self.app.nav_ctrl.switch_to(tab_target, force=True)
            return
        if norm == "pause":
            await self.action_pause(force_hotkey=True)
        elif norm == "resume":
            await self._resume_trading()
        elif norm == "kill":
            self.action_kill(force_hotkey=True)
        elif norm == "refresh":
            await self.app.refresh_data()
        elif norm == "help":
            self.app.action_help()
        elif norm == "quit":
            self.app.exit()
        elif norm == "theme":
            try:
                inp = self.app.query_one("#cmd_input", Input)
                inp.value = "theme "
                inp.focus()
            except Exception as exc:
                logger.debug("TUI cmd_input theme prefix focus skipped: %s", exc)

    async def _resume_trading(self) -> None:
        self.safe_write_log("[bold green]▶ Resuming system trading...[/]")
        from monika.application.services.cli_runtime_service import CliRuntimeService

        await CliRuntimeService.resume_trading(actor="tui_operator")
        if not self.app.standalone:
            try:
                from monika.interfaces.cli.context import resolve_api_headers

                base_url = self._resolve_api_base_url()
                headers = resolve_api_headers(token=getattr(self.app, "api_key", None), api_url=base_url)
                http_sess = await self._get_http_session()
                async with http_sess.post(
                    f"{base_url}/api/v1/actions/resume",
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(total=1.0),
                ) as _resp:
                    pass
            except Exception as exc:
                logger.debug("TUI analyze trigger HTTP request failed: %s", exc)
        await self.app.refresh_data()

    async def send_inline_chat(self, prompt: str) -> None:
        try:
            inline_log = self.app.query_one("#inline_chat_log", RichLog)
            inline_log.write(f"[bold {self.app.theme_pack.text}]Operator:[/] {escape(prompt)}")
            inline_log.write(f"[dim {self.app.theme_pack.muted}]Thinking...[/]")
            if self.app._inline_chat_agent is None:
                from monika.application.agent.chat_agent import ChatAgent

                settings = getattr(self.app, "settings", None) or await asyncio.to_thread(load_settings)
                self.app._inline_chat_agent = ChatAgent(settings=settings, user_id="cli:tui_inline", interface="cli")
            reply_text, pending = await self.app._inline_chat_agent.handle(prompt)
            inline_log.write(f"[bold {self.app.theme_pack.accent}]Monika:[/] {escape(str(reply_text))}\n")
            if pending:
                inline_log.write(
                    f"\n[bold yellow]\\[WARNING] APPROVAL REQUIRED:[/] {escape(str(pending.description))}\n"
                    f"[dim]Press 'c' to enter interactive console and approve/reject.[/]\n"
                )
        except Exception as e:
            self.safe_write_log(f"[bold red]\\[ERROR] Chat Error:[/] {escape(str(e))}", "#inline_chat_log")

    async def handle_input_submitted(self, event: Input.Submitted) -> None:
        cmd_text = event.value.strip()
        event.input.value = ""
        if not cmd_text:
            return
        parts = cmd_text.split()
        cmd = parts[0].lower().lstrip(":")
        if cmd in ("help", "h", "?"):
            self.app.action_help()
            return

        reserved = {
            "q",
            "quit",
            "exit",
            "p",
            "pause",
            "res",
            "resume",
            "k",
            "kill",
            "r",
            "refresh",
            "clear",
            "cls",
            "theme",
            "help",
            "h",
            "?",
            "status",
            "s",
            "steer",
            "queue",
            "dequeue",
            "config",
            "sessions",
            "logs",
        }
        try:
            active_tab = self.app.query_one("#main_tabs", TabbedContent).active
            if active_tab == "tab_chat" and cmd not in reserved:
                self.app._track_task(asyncio.create_task(self.send_inline_chat(cmd_text)))
                return
        except Exception as exc:
            logger.debug("TUI active tab inline chat dispatch check skipped: %s", exc)

        if cmd in ("q", "quit", "exit"):
            self.app.exit()
        elif cmd in ("p", "pause"):
            await self.action_pause(force_hotkey=True)
        elif cmd in ("res", "resume"):
            await self._resume_trading()
        elif cmd in ("k", "kill"):
            self.action_kill(force_hotkey=True)
        elif cmd in ("c", "chat"):
            if len(parts) > 1:
                self.app.nav_ctrl.switch_to("tab_chat", force=True)
                self.app._track_task(asyncio.create_task(self.send_inline_chat(" ".join(parts[1:]))))
            else:
                await self.app.action_chat()
        elif cmd in ("r", "refresh"):
            await self.app.refresh_data()
        elif cmd in ("clear", "cls"):
            try:
                log = self.app.query_one("#activity_log", RichLog)
                log.clear()
                log.write("[dim]Activity log cleared.[/]")
            except Exception as exc:
                logger.debug("TUI activity_log widget clear skipped: %s", exc)
        elif cmd in ("status", "s"):
            self.safe_write_log(
                f"[bold white]Status:[/] PnL=${self.app.daily_pnl:.2f}, "
                f"KillSwitch={self.app.kill_switch}, Paused={self.app.system_paused}, VIX={self.app.vix}"
            )
        elif cmd == "theme":
            if len(parts) > 1:
                target_theme = parts[1].lower()
                if self.app.set_theme(target_theme):
                    self.safe_write_log(f"[bold {self.app.theme_pack.accent}] Active theme set to:[/] {target_theme}")
                else:
                    self.safe_write_log(
                        f"[yellow]Unknown theme '{escape(target_theme)}'. Options: {list(THEMES.keys())}[/]"
                    )
            else:
                self.safe_write_log(
                    f"[cyan]Current theme: {self.app.theme_pack.name}. Available: {list(THEMES.keys())}[/]"
                )
        elif cmd == "steer":
            msg = " ".join(parts[1:])
            self.app.busy_buffer.submit(msg, InputDelivery.STEER)
            self.safe_write_log(f"[bold {self.app.theme_pack.accent}]⟳ Steer directive queued:[/] {escape(msg)}")
            self.app._refresh_status_bar()
        elif cmd in ("queue", "followup"):
            msg = " ".join(parts[1:])
            self.app.busy_buffer.submit(msg, InputDelivery.FOLLOW_UP)
            self.safe_write_log(f"[bold {self.app.theme_pack.warning}]▷ Follow-up directive queued:[/] {escape(msg)}")
            self.app._refresh_status_bar()
        elif cmd == "dequeue":
            restored = self.app.busy_buffer.dequeue_all()
            self.safe_write_log(f"[cyan]Restored {len(restored)} message(s) from buffer.[/]")
            self.app._refresh_status_bar()
        else:
            await self._handle_misc_command(cmd, parts, cmd_text)

    async def _handle_misc_command(self, cmd: str, parts: list[str], raw_text: str) -> None:
        if cmd == "config":
            await self._cmd_config(parts[1] if len(parts) > 1 else None)
        elif cmd == "sessions":
            from monika.application.services.cli_runtime_service import CliRuntimeService

            try:
                rows = await CliRuntimeService.get_tui_active_sessions_summary(limit=5)
                msg = (
                    ", ".join(f"{r['session_id']} ({r['count']} msgs)" for r in rows) if rows else "No active sessions."
                )
                self.safe_write_log(f"[bold cyan]Active Sessions:[/] {escape(msg)}")
            except Exception as e:
                self.safe_write_log(f"[yellow]Sessions lookup: {escape(str(e))}[/]")
        elif cmd == "logs":
            self.safe_write_log("[cyan]Triggered activity log refresh...[/]")
            await self.app.refresh_data()
        elif cmd in ("plugin", "plugins"):
            self.app.action_tab_plugins()
        else:
            self.app.busy_buffer.submit(raw_text, InputDelivery.STEER)
            self.safe_write_log(f"[bold {self.app.theme_pack.accent}]⟳ Steer directive queued:[/] {escape(raw_text)}")
            self.app._refresh_status_bar()

    async def _cmd_config(self, section_arg: Optional[str]) -> None:
        try:
            import yaml
            from monika.interfaces.cli.commands.config_ctrl import _mask_config_secrets

            cfg = _mask_config_secrets(await asyncio.to_thread(load_settings))
            if section_arg:
                for p in section_arg.split("."):
                    cfg = cfg[p] if isinstance(cfg, dict) and p in cfg else f"Path '{section_arg}' not found."
            preview = yaml.dump(cfg, default_flow_style=False, sort_keys=False)[:600]
            self.safe_write_log(f"[bold cyan]Config ({escape(section_arg or 'all')}):[/]\n{escape(preview)}")
        except Exception as e:
            self.safe_write_log(f"[red]Failed reading config: {escape(str(e))}[/]")
