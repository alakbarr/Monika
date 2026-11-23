# ==============================================================================
# File: analysis/tools/domain/terminal_interactive_tool.py
# ==============================================================================

"""
Persistent Interactive PTY Terminal Domain Tools.
Provides full interactive shell streaming, REPL driving, and terminal signal management:
  - terminal_interactive_open: Spawns or registers a persistent interactive shell session.
  - terminal_interactive_send: Sends keystrokes, commands, or interactive prompt answers.
  - terminal_interactive_read: Reads screen output with ANSI code stripping.
  - terminal_interactive_signal: Sends interrupt signals (Ctrl+C / Ctrl+D) to active processes.
  - terminal_interactive_close: Closes session and cleans up OS handles.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

from monika.application.analysis.tools.unified_registry import unified_tool_registry
from monika.application.bootstrap import resolve_port
from monika.domain.ports.tool_runtime_port import ToolRuntimePort

logger = logging.getLogger("TradingAgent.Tools.TerminalInteractive")


def get_pty_bridge_manager() -> Any:
    return resolve_port("tool_runtime_port", ToolRuntimePort).get_pty_bridge_manager()


_ANSI_ESCAPE_RE = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")


def strip_ansi(text: str) -> str:
    """Strips terminal ANSI color and cursor escape codes."""
    return _ANSI_ESCAPE_RE.sub("", text)


class TerminalInteractiveOpenInput(BaseModel):
    session_id: Optional[str] = Field(
        None, description="Optional custom identifier for the session. If omitted, a unique ID is generated."
    )
    cols: int = Field(80, ge=10, le=500, description="Terminal width in columns.")
    rows: int = Field(24, ge=5, le=200, description="Terminal height in rows.")


class TerminalInteractiveSendInput(BaseModel):
    session_id: str = Field(..., description="Unique identifier of the target terminal session.")
    input_text: str = Field(..., description="Text string or keystrokes to deliver to the terminal stdin.")
    submit: bool = Field(True, description="If True, appends Enter newline to execute the command/input.")


class TerminalInteractiveReadInput(BaseModel):
    session_id: str = Field(..., description="Unique identifier of the target terminal session.")
    drain: bool = Field(
        False, description="If True, drains unread output buffer. If False, returns accumulated history."
    )
    max_lines: int = Field(100, ge=1, le=500, description="Maximum number of trailing lines to return.")
    strip_ansi_codes: bool = Field(True, description="If True, strips ANSI color and escape codes for clean reading.")


class TerminalInteractiveSignalInput(BaseModel):
    session_id: str = Field(..., description="Unique identifier of the target terminal session.")
    signal: Literal["SIGINT", "SIGTERM", "SIGKILL", "EOF"] = Field(
        "SIGINT", description="Control signal to send: 'SIGINT' (Ctrl+C), 'EOF' (Ctrl+D), 'SIGTERM', or 'SIGKILL'."
    )


class TerminalInteractiveCloseInput(BaseModel):
    session_id: str = Field(..., description="Unique identifier of the target terminal session to terminate.")


@unified_tool_registry.register(
    name="terminal_interactive_open",
    category="SYSTEM",
    input_model=TerminalInteractiveOpenInput,
)
async def handle_terminal_interactive_open(
    params: TerminalInteractiveOpenInput,
    context: Optional[Any] = None,
) -> str:
    """Open or connect to a persistent interactive PTY terminal session."""
    manager = get_pty_bridge_manager()
    await manager.reap_stale_sessions(max_idle_sec=1800.0)
    session = await manager.get_or_create_session(
        session_id=params.session_id,
        cols=params.cols,
        rows=params.rows,
    )
    return json.dumps(
        {
            "status": "ok",
            "session_id": session.session_id,
            "cols": session.cols,
            "rows": session.rows,
            "is_closed": session.is_closed,
            "message": f"Interactive terminal session '{session.session_id}' is ready.",
        },
        indent=2,
    )


@unified_tool_registry.register(
    name="terminal_interactive_send",
    category="SYSTEM",
    input_model=TerminalInteractiveSendInput,
)
async def handle_terminal_interactive_send(
    params: TerminalInteractiveSendInput,
    context: Optional[Any] = None,
) -> str:
    """Send text, commands, or interactive replies to the terminal session stdin."""
    manager = get_pty_bridge_manager()
    session = await manager.get_session(params.session_id)
    if not session or session.is_closed:
        return json.dumps(
            {
                "status": "error",
                "session_id": params.session_id,
                "error": f"Terminal session '{params.session_id}' not found or already closed.",
            },
            indent=2,
        )

    payload = params.input_text
    if params.submit and not payload.endswith("\n") and not payload.endswith("\r"):
        payload += "\r\n"

    await session.write_input(payload)
    return json.dumps(
        {
            "status": "ok",
            "session_id": session.session_id,
            "bytes_sent": len(payload),
            "submitted": params.submit,
        },
        indent=2,
    )


@unified_tool_registry.register(
    name="terminal_interactive_read",
    category="SYSTEM",
    input_model=TerminalInteractiveReadInput,
)
async def handle_terminal_interactive_read(
    params: TerminalInteractiveReadInput,
    context: Optional[Any] = None,
) -> str:
    """Read terminal screen output from the interactive session buffer."""
    manager = get_pty_bridge_manager()
    session = await manager.get_session(params.session_id)
    if not session:
        return json.dumps(
            {
                "status": "error",
                "session_id": params.session_id,
                "error": f"Terminal session '{params.session_id}' not found.",
            },
            indent=2,
        )

    # If subprocess has stdout available, drain chunk to buffer
    if session.process and session.process.stdout and not session.is_closed:
        try:
            while True:
                try:
                    chunk = await asyncio.wait_for(session.process.stdout.read(4096), timeout=0.05)
                    if chunk:
                        text = chunk.decode("utf-8", errors="replace")
                        responses = session.append_output(text)
                        for resp in responses:
                            if session.process and session.process.stdin:
                                session.process.stdin.write(resp)
                                await session.process.stdin.drain()
                    else:
                        break
                except asyncio.TimeoutError:
                    break
                except Exception:
                    break
        except Exception as read_err:
            logger.debug(f"[TerminalInteractive] Drain error: {read_err}")

    raw_output = session.drain_output() if params.drain else session.get_history()
    if params.strip_ansi_codes:
        raw_output = strip_ansi(raw_output)

    lines = raw_output.splitlines()
    truncated = False
    if len(lines) > params.max_lines:
        lines = lines[-params.max_lines :]
        truncated = True

    rendered_output = "\n".join(lines)
    return json.dumps(
        {
            "status": "ok",
            "session_id": session.session_id,
            "output": rendered_output,
            "total_lines": len(lines),
            "truncated": truncated,
            "is_closed": session.is_closed,
        },
        indent=2,
    )


@unified_tool_registry.register(
    name="terminal_interactive_signal",
    category="SYSTEM",
    input_model=TerminalInteractiveSignalInput,
)
async def handle_terminal_interactive_signal(
    params: TerminalInteractiveSignalInput,
    context: Optional[Any] = None,
) -> str:
    """Send control signal (Ctrl+C, Ctrl+D, SIGKILL) to the interactive terminal session."""
    manager = get_pty_bridge_manager()
    session = await manager.get_session(params.session_id)
    if not session or session.is_closed:
        return json.dumps(
            {
                "status": "error",
                "session_id": params.session_id,
                "error": f"Terminal session '{params.session_id}' not found or already closed.",
            },
            indent=2,
        )

    if params.signal == "SIGINT":
        # Send Ctrl+C byte
        await session.write_input("\x03")
    elif params.signal == "EOF":
        # Send Ctrl+D byte
        await session.write_input("\x04")
    elif params.signal in ("SIGTERM", "SIGKILL"):
        if session.process:
            try:
                session.process.kill()
            except Exception as kill_err:
                logger.debug(f"[TerminalInteractive] Kill signal error: {kill_err}")

    return json.dumps(
        {
            "status": "ok",
            "session_id": session.session_id,
            "signal": params.signal,
            "message": f"Signal '{params.signal}' delivered to session.",
        },
        indent=2,
    )


@unified_tool_registry.register(
    name="terminal_interactive_close",
    category="SYSTEM",
    input_model=TerminalInteractiveCloseInput,
)
async def handle_terminal_interactive_close(
    params: TerminalInteractiveCloseInput,
    context: Optional[Any] = None,
) -> str:
    """Close and terminate an interactive terminal session cleanly."""
    manager = get_pty_bridge_manager()
    closed = await manager.close_session(params.session_id)
    return json.dumps(
        {
            "status": "ok" if closed else "not_found",
            "session_id": params.session_id,
            "closed": closed,
            "message": f"Terminal session '{params.session_id}' terminated and cleaned up."
            if closed
            else "Session not found.",
        },
        indent=2,
    )
