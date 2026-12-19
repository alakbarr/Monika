# ==============================================================================
# File: cli/chat/session.py
# Description: Interactive REPL Execution Session for Monika CLI Chat
# ==============================================================================

"""
Core REPL session manager for Monika Interactive CLI Trading Desk.
Coordinates prompt input, slash commands, WebSocket streaming, local fallback engine,
thinking scrubber, tool tree cards, and single-turn interrupt handling.
"""

import asyncio
import logging
import os
import time
from typing import Any, Dict, List, Optional

import aiohttp

from monika.core.config.settings import load_settings
from monika.interfaces.cli.chat.commands import ChatCommandRouter, CommandResult
from monika.interfaces.cli.chat.prompt import ChatPromptManager
from monika.interfaces.cli.chat.renderer import ChatRenderer

from monika.core.endpoints import resolve_dashboard_api_url
from monika.core.paths import get_data_dir

logger = logging.getLogger("TradingAgent.CLI.Chat.Session")

DEFAULT_API_URL = resolve_dashboard_api_url()


def _is_ws_alive(ws: Optional[aiohttp.ClientWebSocketResponse]) -> bool:
    """Check if a ClientWebSocketResponse is open and transport is writable."""
    if ws is None or ws.closed:
        return False
    writer = getattr(ws, "_writer", None)
    if writer:
        transport = getattr(writer, "transport", None)
        if transport is None or transport.is_closing():
            return False
    return True


def acquire_cli_session_lock(session_id: str) -> Optional[int]:
    """Ensure only one CLI chat session runs with this session_id.

    Returns existing PID if locked by another active process, or None if lock acquired.
    """
    import atexit
    import re

    import psutil

    from monika.core.primitives.file_lock import FileLockGuard

    safe_id = re.sub(r"[^a-zA-Z0-9_\-]", "_", session_id)
    locks_dir = get_data_dir() / "locks"
    lock_file = locks_dir / f"cli_chat_{safe_id}.pid"
    mutex_file = locks_dir / f"cli_chat_{safe_id}.lock"
    current_pid = os.getpid()

    try:
        with FileLockGuard(mutex_file, timeout=2.0):
            if lock_file.exists():
                try:
                    content = lock_file.read_text(encoding="utf-8").strip()
                    if content:
                        existing_pid = int(content)
                        if existing_pid != current_pid and psutil.pid_exists(existing_pid):
                            try:
                                proc = psutil.Process(existing_pid)
                                if proc.is_running() and "python" in proc.name().lower():
                                    return existing_pid
                            except (psutil.NoSuchProcess, psutil.AccessDenied) as exc:
                                logger.debug("Stale CLI chat session PID %s check skipped: %s", existing_pid, exc)
                except Exception as exc:
                    logger.debug("CLI chat session lock read skipped: %s", exc)

            lock_file.parent.mkdir(parents=True, exist_ok=True)
            lock_file.write_text(str(current_pid), encoding="utf-8")

        def _cleanup():
            try:
                with FileLockGuard(mutex_file, timeout=1.0):
                    if lock_file.exists():
                        c = lock_file.read_text(encoding="utf-8").strip()
                        if c == str(current_pid):
                            lock_file.unlink(missing_ok=True)
            except Exception as exc:
                logger.debug("Failed removing stale CLI chat session lock: %s", exc)

        atexit.register(_cleanup)
        return None
    except Exception:
        return None


def release_cli_session_lock(session_id: str) -> None:
    """Release the CLI chat session lockfile."""
    import re

    from monika.core.primitives.file_lock import FileLockGuard

    safe_id = re.sub(r"[^a-zA-Z0-9_\-]", "_", session_id)
    locks_dir = get_data_dir() / "locks"
    lock_file = locks_dir / f"cli_chat_{safe_id}.pid"
    mutex_file = locks_dir / f"cli_chat_{safe_id}.lock"
    try:
        with FileLockGuard(mutex_file, timeout=1.0):
            if lock_file.exists():
                c = lock_file.read_text(encoding="utf-8").strip()
                if c == str(os.getpid()):
                    lock_file.unlink(missing_ok=True)
    except Exception as exc:
        logger.debug("Failed releasing owned CLI chat lock file: %s", exc)


class ChatReplSession:
    """Institutional-grade CLI Chat REPL session for Monika Trading Desk."""

    def __init__(
        self,
        api_url: str = DEFAULT_API_URL,
        api_key: Optional[str] = None,
        session_id: Optional[str] = None,
        offline: bool = False,
        model: str = "auto",
        theme: str = "swiss_precision",
    ):
        self.api_url = api_url.rstrip("/")
        self.api_key = api_key or os.getenv("DASHBOARD_API_KEY", "")
        self.session_id = session_id or "cli:repl_user"
        self.offline = offline
        self.initial_model = model
        self.theme = theme

        # Presentation and Input Managers
        self.renderer = ChatRenderer(theme_name=theme)
        self.prompt_manager = ChatPromptManager(
            theme_name=theme,
            interrupt_callback=self._handle_interrupt,
        )
        self.prompt_manager.update_telemetry(model=model)

        self.command_router = ChatCommandRouter(
            renderer=self.renderer,
            prompt_manager=self.prompt_manager,
            api_url=self.api_url,
            api_key=self.api_key,
            session_id=self.session_id,
            reset_callback=self._handle_reset_session,
        )

        # Connection & Engine states
        self.ws: Optional[aiohttp.ClientWebSocketResponse] = None
        self.http_session: Optional[aiohttp.ClientSession] = None
        self.local_agent: Optional[Any] = None

        # Turn lifecycle states
        self.pending_action_id: Optional[str] = None
        self.current_turn_task: Optional[asyncio.Task] = None
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self.is_interrupted: bool = False
        self.history: List[Dict[str, Any]] = []

    def _handle_interrupt(self) -> None:
        """Single-turn interrupt callback triggered by prompt_manager on Ctrl+C."""
        self.is_interrupted = True
        self.prompt_manager.update_telemetry(is_generating=False)

        if self.ws and not self.ws.closed:
            try:
                loop = asyncio.get_event_loop()
                if loop.is_running():
                    task = asyncio.create_task(self.ws.send_json({"type": "interrupt"}))
                    self._background_tasks.add(task)
                    task.add_done_callback(self._background_tasks.discard)
            except Exception as exc:
                logger.debug("Failed sending websocket interrupt signal: %s", exc)

        if self.local_agent and hasattr(self.local_agent, "interrupt"):
            try:
                self.local_agent.interrupt("Turn interrupted by CLI operator.")
            except Exception as exc:
                logger.debug("Local chat agent interrupt notification skipped: %s", exc)

        # Cancel active turn task
        if self.current_turn_task and not self.current_turn_task.done():
            self.current_turn_task.cancel()

    async def _connect_ws(self) -> bool:
        """Establish WebSocket connection with dashboard gateway."""
        if self.offline:
            return False

        ws_url = (
            self.api_url.replace("http://", "ws://").replace("https://", "wss://")
            + f"/ws/agent-chat?session_id={self.session_id}"
        )
        ws_headers = {"X-API-Key": self.api_key} if self.api_key else {}

        try:
            if self.http_session is None or self.http_session.closed:
                self.http_session = aiohttp.ClientSession(headers=ws_headers, timeout=aiohttp.ClientTimeout(total=4.0))

            self.ws = await asyncio.wait_for(
                self.http_session.ws_connect(ws_url, headers=ws_headers, heartbeat=25.0),
                timeout=3.0,
            )

            # Drain initial welcome / open_approvals packets
            for _ in range(2):
                try:
                    init_msg = await asyncio.wait_for(self.ws.receive_json(), timeout=0.4)
                except asyncio.TimeoutError:
                    break
                if init_msg.get("type") == "open_approvals":
                    requests = init_msg.get("requests", [])
                    if requests:
                        first_req = requests[0]
                        self.pending_action_id = first_req.get("action_id") or first_req.get("id")
                        self.renderer.render_approval_card(first_req)

            self.prompt_manager.update_telemetry(status="ONLINE")
            return True
        except Exception as e:
            logger.debug(f"WebSocket gateway connection failed: {e}")
            if self.ws and not self.ws.closed:
                await self.ws.close()
            self.ws = None
            self.prompt_manager.update_telemetry(status="LOCAL ENGINE")
            return False

    def _ensure_local_agent(self) -> bool:
        """Lazily initialize local ChatAgent engine if not already active."""
        if self.local_agent is not None:
            return True
        try:
            from monika.application.agent.chat_agent import ChatAgent

            from monika.core.config.trading_mode import resolve_trading_mode

            _loader = getattr(self, "_settings_loader", None) or load_settings
            settings = _loader()
            # Set mode telemetry based on paper trading setting
            mode_str = "PAPER" if resolve_trading_mode(settings).is_paper else "LIVE"
            self.prompt_manager.update_telemetry(mode=mode_str)

            self.local_agent = ChatAgent(
                settings=settings,
                user_id=self.session_id,
                is_admin=True,
                interface="cli",
            )

            # Instrument tool listener
            async def _local_tool_hook(event_type: str, data: dict):
                if event_type == "start":
                    self.renderer.render_tool_start(data.get("tool", "tool"), data.get("input", {}))
                elif event_type == "result":
                    self.renderer.render_tool_result(
                        data.get("tool", "tool"),
                        summary=str(data.get("summary", "")),
                        duration_ms=0.0,
                    )

            self.local_agent.set_tool_event_listener(_local_tool_hook)
            return True
        except Exception as e:
            self.renderer.render_notice(f"Failed to initialize local ChatAgent: {e}", level="error")
            return False

    async def run(self) -> None:
        """Run the interactive chat REPL loop."""
        # 0. Check lock-twin: prevent concurrent overlapping instances on same session
        existing_pid = acquire_cli_session_lock(self.session_id)
        if existing_pid:
            self.renderer.render_notice(
                f"Another CLI Chat session (PID: {existing_pid}) is actively using session '{self.session_id}'.\n"
                f"Please terminate PID {existing_pid} or pass --session-id to start an isolated session.",
                level="error",
            )
            return

        # 1. Attempt connection
        is_connected = await self._connect_ws()
        if not is_connected:
            self._ensure_local_agent()

        # 2. Render institutional header banner
        self.renderer.render_banner(
            model_name=self.prompt_manager.active_model,
            mode=self.prompt_manager.active_mode,
            session_id=self.session_id,
            is_live_service=(self.ws is not None),
        )

        # 3. Main prompt loop
        while True:
            self.prompt_manager.update_telemetry(is_generating=False)
            user_input = await self.prompt_manager.prompt_async()

            if user_input is None:
                # Ctrl+C at empty prompt or EOF
                self.renderer.render_notice("Session terminated by operator.", level="info")
                break

            clean_text = user_input.strip()
            if not clean_text:
                continue

            # Check for slash commands
            cmd_result: CommandResult = await self.command_router.handle(
                clean_text,
                pending_action_id=self.pending_action_id,
                history_records=self.history,
            )

            if cmd_result.handled:
                if cmd_result.should_exit:
                    break
                if cmd_result.action_payload:
                    await self._submit_decision(cmd_result.action_payload)
                continue
            if cmd_result.output_message:
                clean_text = cmd_result.output_message

            # Support single-key quick decisions when pending trade authorization is active
            if self.pending_action_id:
                choice = clean_text.lower()
                if choice in ("1", "o", "allow", "yes", "y"):
                    await self._submit_decision(
                        {
                            "type": "approval_response",
                            "action_id": self.pending_action_id,
                            "decision": "allow_once",
                        }
                    )
                    continue
                elif choice in ("2", "s", "session"):
                    await self._submit_decision(
                        {
                            "type": "approval_response",
                            "action_id": self.pending_action_id,
                            "decision": "allow_session",
                        }
                    )
                    continue
                elif choice in ("3", "d", "deny", "no", "n"):
                    await self._submit_decision(
                        {
                            "type": "approval_response",
                            "action_id": self.pending_action_id,
                            "decision": "deny",
                        }
                    )
                    continue

            # Standard chat message turn
            self.history.append({"sender": "user", "text": clean_text})
            self.renderer.render_user_prompt(clean_text)

            # Execute turn in managed task with interrupt safety
            self.is_interrupted = False
            self.prompt_manager.update_telemetry(is_generating=True)
            self.current_turn_task = asyncio.create_task(self._execute_turn(clean_text))

            try:
                await self.current_turn_task
            except asyncio.CancelledError:
                self.renderer.render_notice("Turn interrupted by operator.", level="warn")
            except Exception as e:
                self.renderer.render_notice(f"Error during response generation: {e}", level="error")
            finally:
                self.prompt_manager.update_telemetry(is_generating=False)
                self.current_turn_task = None

        # Clean teardown
        await self._teardown()

    async def _execute_turn(self, text: str) -> None:
        """Execute a single query turn against WebSocket or local engine."""
        t0 = time.time()
        active_model = self.prompt_manager.active_model

        # Ensure active connection
        if not self.offline and not _is_ws_alive(self.ws):
            await self._connect_ws()

        if _is_ws_alive(self.ws):
            await self._execute_ws_turn(text, active_model, t0)
        else:
            self._ensure_local_agent()
            await self._execute_local_turn(text, active_model, t0)

    async def _execute_ws_turn(self, text: str, model: str, t0: float) -> None:
        """Stream turn from daemon WebSocket."""
        from monika.interfaces.cli.chat.session_ws import execute_ws_turn

        await execute_ws_turn(self, text, model, t0)

    async def _execute_local_turn(self, text: str, model: str, t0: float) -> None:
        """Stream or execute turn using local ChatAgent engine."""
        from monika.interfaces.cli.chat.session_local import execute_local_turn

        await execute_local_turn(self, text, model, t0)

    async def _submit_decision(self, payload: Dict[str, Any]) -> None:
        """Submit HITL approval decision to daemon or local agent."""
        from monika.interfaces.cli.chat.session_artifacts import submit_approval_decision

        await submit_approval_decision(self, payload, _is_ws_alive)

    async def _handle_reset_session(self) -> None:
        """Reset conversation history and in-memory state across WebSocket or local engine."""
        from monika.interfaces.cli.chat.session_artifacts import reset_ws_chat_session

        self.history.clear()
        self.pending_action_id = None
        self.command_router.surface = None
        self.renderer.console.clear()

        if self.ws is not None and _is_ws_alive(self.ws):
            ok, deleted, err_msg = await reset_ws_chat_session(self.ws)
            if self.local_agent is not None and hasattr(self.local_agent, "reset_state"):
                self.local_agent.reset_state()
            if ok:
                self.renderer.render_notice(
                    f"Conversation session reset. {deleted} message(s) cleared from memory.",
                    level="success",
                )
                return
            if "forbidden" in err_msg.lower():
                self.renderer.render_notice(err_msg, level="error")
                return
            logger.debug(f"[ChatReplSession] WS reset failed, falling back locally: {err_msg}")

        try:
            if self.local_agent is not None:
                deleted = await self.local_agent.reset(self.session_id)
            else:
                from monika.application.agent.chat_agent import ChatAgent

                agent = ChatAgent(settings=load_settings(), user_id=self.session_id, interface="cli")
                deleted = await agent.reset(self.session_id)
            self.renderer.render_notice(
                f"Conversation session reset. {deleted} message(s) cleared from memory.",
                level="success",
            )
        except Exception as err:
            logger.debug(f"[ChatReplSession] Reset session failed: {err}")
            self.renderer.render_notice("Conversation session reset (display cleared).", level="info")

    async def _teardown(self) -> None:
        """Cleanly close active sessions and network sockets."""
        if self.ws and not self.ws.closed:
            try:
                await self.ws.close()
            except Exception as exc:
                logger.debug("CLI chat websocket close error ignored: %s", exc)
        self.ws = None

        if self.http_session and not self.http_session.closed:
            try:
                await self.http_session.close()
            except Exception as exc:
                logger.debug("CLI chat HTTP session close error ignored: %s", exc)
        self.http_session = None

        # Release session lockfile
        release_cli_session_lock(self.session_id)
