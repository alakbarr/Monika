"""
WebSocket & Standalone CLI Chat Helpers for `interfaces/cli/tui_chat.py`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from typing import Any, List, Optional

import aiohttp
from rich.console import Console
from rich.markup import escape

from monika.core.config.settings import load_settings
from monika.interfaces.cli.chat.session_artifacts import receive_filtered_approval_reply
from monika.interfaces.cli.formatters import rich_escape_brackets
from monika.interfaces.cli.theme import PHOSPHOR_AMBER

logger = logging.getLogger("TradingAgent.TUI.Chat")


def get_prompt_session() -> Any:
    """Safely initialize prompt_toolkit PromptSession with fallback for Windows non-console."""
    try:
        from prompt_toolkit import PromptSession
        from prompt_toolkit.history import InMemoryHistory

        return PromptSession(history=InMemoryHistory())
    except Exception as e:
        logger.debug(f"Falling back from standard prompt_toolkit: {e}")
        try:
            from prompt_toolkit import PromptSession
            from prompt_toolkit.data_structures import Size
            from prompt_toolkit.history import InMemoryHistory
            from prompt_toolkit.output.vt100 import Vt100_Output

            out = Vt100_Output(sys.stdout, lambda: Size(rows=24, columns=80))
            return PromptSession(output=out, history=InMemoryHistory())
        except Exception:
            return None


async def submit_cli_decision(ws: Any, local_agent: Any, action_id: str, decision: str, console: Console) -> None:
    """Submit approval decision in CLI REPL."""
    if ws and not ws.closed:
        await ws.send_json(
            {
                "type": "approval_response",
                "action_id": action_id,
                "decision": decision,
            }
        )
        msg = await receive_filtered_approval_reply(ws, action_id=action_id, timeout_s=5.0)
        reply = escape(str(msg.get("text") or msg.get("message") or "Decision processed."))
        console.print(f"[bold {PHOSPHOR_AMBER}]Monika:[/] {reply}\n")
    else:
        if local_agent is None:
            from monika.application.agent.chat_agent import ChatAgent

            settings = load_settings()
            local_agent = ChatAgent(settings=settings, user_id="cli:repl_user", interface="cli")
        if decision == "allow_once":
            _ok, res = await local_agent.confirm_action(action_id)
        elif decision == "allow_session":
            _ok, res = await local_agent.approve_for_session(action_id)
        else:
            res = await local_agent.reject_action(action_id)
        console.print(f"[bold {PHOSPHOR_AMBER}]Monika:[/] {escape(str(res))}\n")


async def run_ws_chat_turn(screen: Any, text: str, transcript: Any, StaticCls: Any) -> None:
    """Execute WebSocket turn inside Textual ChatScreen with auto-reconnect and Rich escaping."""
    if not await screen._ensure_ws() or screen._ws is None:
        transcript.write("[dim yellow]\\[INFO] WebSocket disconnected. Falling back to local engine...[/]\n")
        await screen._run_local_turn(text)
        return

    ws = screen._ws
    try:
        await ws.send_json({"type": "message", "text": text})
    except (aiohttp.ClientError, ConnectionResetError, OSError) as send_err:
        logger.warning(f"[TUI Chat] WebSocket send error ({send_err}), reconnecting...")
        if await screen._connect_ws() and screen._ws is not None:
            ws = screen._ws
            try:
                await ws.send_json({"type": "message", "text": text})
            except Exception as retry_err:
                logger.error(f"[TUI Chat] WebSocket retry failed: {retry_err}")
                transcript.write("[dim yellow]\\[INFO] WebSocket disconnected. Falling back to local engine...[/]\n")
                await screen._run_local_turn(text)
                return
        else:
            transcript.write("[dim yellow]\\[INFO] WebSocket reconnection failed. Falling back to local engine...[/]\n")
            await screen._run_local_turn(text)
            return

    response_chunks: List[str] = []
    while True:
        try:
            msg = await asyncio.wait_for(ws.receive(), timeout=60.0)
        except asyncio.TimeoutError:
            logger.warning("[TUI Chat] WebSocket stream receive timeout after 60s")
            transcript.write("[bold red]\\[ERROR] WebSocket stream timed out after 60s.[/]\n")
            break
        except (aiohttp.ClientError, ConnectionResetError, OSError) as recv_err:
            logger.warning(f"[TUI Chat] WebSocket stream receive error: {recv_err}")
            transcript.write("[bold red]\\[ERROR] WebSocket connection dropped while receiving response stream.[/]\n")
            break

        if msg.type != aiohttp.WSMsgType.TEXT:
            break

        try:
            data = json.loads(msg.data)
        except Exception as exc:
            logger.debug("Ignoring invalid JSON WebSocket frame in TUI chat: %s", exc)
            continue

        etype = data.get("type")
        if etype == "connection_established":
            continue
        if etype == "delta":
            delta_text = str(data.get("text", ""))
            response_chunks.append(delta_text)
            accum = escape("".join(response_chunks))
            try:
                screen.query_one("#streaming_output", StaticCls).update(f"[bold cyan]Agent:[/] {accum}▌")
            except Exception as exc:
                logger.debug("TUI streaming output widget update skipped: %s", exc)
        elif etype == "tool_start":
            tool = escape(str(data.get("tool", "")))
            transcript.write(f"[dim cyan]\\[TOOL] Invoking tool:[/] [white]{tool}[/]")
        elif etype == "tool_result":
            tool = escape(str(data.get("tool", "")))
            summary = escape(str(data.get("summary", "")))
            transcript.write(f"[dim green]\\[OK] Tool {tool}:[/] [dim]{summary}[/]")
        elif etype == "approval_request":
            action = data.get("action", {})
            action_id = str(action.get("action_id") or action.get("id") or "")
            screen._pending_action_id = action_id or None
            desc = str(action.get("description", "Proposed trade action"))
            transcript.write(
                f"\n[bold yellow]\\[WARNING] APPROVAL REQUIRED:[/] {rich_escape_brackets(desc)}\n"
                f"[dim]Modal prompt active or type [bold green]/allow[/], [bold cyan]/session[/], or [bold red]/deny[/].[/]\n"
            )
            try:
                from monika.interfaces.cli.overlays.approval_modal import ApprovalModalScreen

                def _on_modal_result(decision: Optional[str]) -> None:
                    if decision:
                        task = asyncio.create_task(screen._handle_approval_decision(action_id, decision))
                        screen._background_tasks.add(task)
                        task.add_done_callback(screen._background_tasks.discard)

                if hasattr(screen, "app") and screen.app:
                    screen.app.push_screen(ApprovalModalScreen(action), callback=_on_modal_result)
            except Exception as modal_err:
                logger.debug(f"[TUI Chat] Could not push ApprovalModalScreen: {modal_err}")
        elif etype == "complete":
            try:
                screen.query_one("#streaming_output", StaticCls).update("")
            except Exception as exc:
                logger.debug("TUI streaming clear skipped on complete: %s", exc)
            full_reply = escape(str(data.get("text") or "".join(response_chunks)))
            transcript.write(f"[bold cyan]Agent:[/] {full_reply}\n")
            break
        elif etype in ("error", "interrupted"):
            try:
                screen.query_one("#streaming_output", StaticCls).update("")
            except Exception as exc:
                logger.debug("TUI streaming clear skipped on %s: %s", etype, exc)
            if etype == "error":
                transcript.write(f"[bold red]\\[ERROR] Error:[/] {escape(str(data.get('message', 'Unknown error')))}\n")
            else:
                transcript.write("[yellow]Turn was interrupted by operator.[/]\n")
            break
