# ==============================================================================
# Package: monika.infrastructure.sandboxes
# File: pty_bridge.py
# ==============================================================================

"""
PTY Console Bridge & Real-Time Terminal WebSocket Coordinator.
Hardened interactive terminal session bridge enforcing strict TerminalGuard
input normalization, ANSI escape allowlisting, session caps, and `shell=False` spawns.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import logging
import os
import re
import sys
import time
from typing import Any, Dict, List, Optional, Set, Union
import uuid

from monika.core.process_compat import _PopenStdioProcess
from monika.core.security.env_sanitizer import get_sanitized_environment
from monika.core.security.terminal_guard import is_hardline_blocked_command
from monika.infrastructure.sandboxes.pty_query_responder import PtyQueryResponder

logger = logging.getLogger(__name__)

_SAFE_ANSI_CONTROL_RE = re.compile(r"^\x1b\[[0-9;]*[A-D~]$")
_FORBIDDEN_LINE_DESYNC_CHARS = ("\t", "\x00", "\x15", "\x17")
_MAX_PTY_SESSIONS = 8


@dataclass
class PtySession:
    """Represents an active interactive terminal session connected via WebSocket."""

    session_id: str
    created_at: float
    last_active: float
    cols: int = 80
    rows: int = 24
    process: Optional[Union[asyncio.subprocess.Process, _PopenStdioProcess]] = None
    query_responder: PtyQueryResponder = field(default_factory=PtyQueryResponder)
    _output_buffer: List[str] = field(default_factory=list)
    _max_buffer_lines: int = 2000
    _input_line_buffer: str = field(default="")
    is_closed: bool = False
    _h_pc: Any = None
    _pyte_screen: Any = field(default=None, init=False, repr=False)
    _pyte_stream: Any = field(default=None, init=False, repr=False)
    _bg_tasks: Set[asyncio.Task[Any]] = field(default_factory=set, init=False, repr=False)

    def __post_init__(self) -> None:
        try:
            import pyte

            self._pyte_screen = pyte.Screen(self.cols, self.rows)
            self._pyte_stream = pyte.Stream(self._pyte_screen)
        except Exception:
            self._pyte_screen = None
            self._pyte_stream = None

    def render_screen(self) -> List[str]:
        """Return rendered terminal lines from pyte screen buffer (or fallback line split)."""
        if self._pyte_screen is not None:
            return [line.rstrip() for line in self._pyte_screen.display]
        return "".join(self._output_buffer).splitlines()[-self.rows :]

    def append_output(self, data: str) -> List[bytes]:
        """Append stdout/stderr stream text and synthesize ANSI query replies."""
        if self.is_closed:
            return []

        self.last_active = time.time()
        self._output_buffer.append(data)
        if len(self._output_buffer) > self._max_buffer_lines:
            self._output_buffer = self._output_buffer[-self._max_buffer_lines :]
        if self._pyte_stream is not None:
            try:
                self._pyte_stream.feed(data)
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")
        return self.query_responder.process_output(data)

    def get_history(self) -> str:
        return "".join(self._output_buffer)

    def drain_output(self) -> str:
        self.last_active = time.time()
        out = "".join(self._output_buffer)
        self._output_buffer.clear()
        return out

    async def resize(self, cols: int, rows: int) -> None:
        self.cols = max(10, min(cols, 500))
        self.rows = max(5, min(rows, 200))
        self.last_active = time.time()
        if self._pyte_screen is not None:
            try:
                self._pyte_screen.resize(self.rows, self.cols)
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")

        if self._h_pc is not None and sys.platform == "win32":
            try:
                import ctypes
                from ctypes import wintypes

                class COORD(ctypes.Structure):
                    _fields_ = [("X", wintypes.SHORT), ("Y", wintypes.SHORT)]

                coord = COORD(self.cols, self.rows)
                ctypes.windll.kernel32.ResizePseudoConsole(self._h_pc, coord)
            except Exception as e:
                logger.debug(f"[PtySession] ResizePseudoConsole error: {e}")

    async def _log_security_violation(self, command: str, reason: str) -> None:
        """Asynchronously persist security violation audit record to database."""
        try:
            from monika.infrastructure.database.db import get_session
            from monika.infrastructure.database.repositories.activity_log_repository import ActivityLogRepository

            async with get_session() as session:
                repo = ActivityLogRepository(session)
                await repo.log_activity(
                    category="SECURITY",
                    description=f"TerminalGuard blocked prohibited command: {command[:200]} ({reason})",
                    actor=f"pty:{self.session_id[:8]}",
                )
                await session.commit()
        except Exception as log_err:
            logger.debug(f"[PtySession] Failed to log terminal security violation: {log_err}")

    def _apply_line_edit_chars(self, text: str) -> str:
        """Apply backspace/DEL locally and reject desynchronizing TAB/kill-line controls."""
        buf = list(self._input_line_buffer)
        for ch in text:
            if ch in _FORBIDDEN_LINE_DESYNC_CHARS:
                raise ValueError(f"Blocked desynchronizing control character {ch!r}")
            if ch in ("\x08", "\x7f"):
                if buf:
                    buf.pop()
            else:
                buf.append(ch)
        merged = "".join(buf)
        if len(merged) > 4096:
            merged = merged[-4096:]
        return merged

    async def write_input(self, data: str) -> None:
        """Writes sanitized user keystrokes to subprocess stdin with strict TerminalGuard verification."""
        self.last_active = time.time()
        if not self.process or not self.process.stdin or self.is_closed or not data:
            return

        # 1. Explicit safe control keys (Ctrl+C, Ctrl+D, cursor/navigation CSI only)
        if data in ("\x03", "\x04") or _SAFE_ANSI_CONTROL_RE.fullmatch(data):
            if data == "\x03":
                self._input_line_buffer = ""
            try:
                self.process.stdin.write(data.encode("utf-8"))
                await self.process.stdin.drain()
            except Exception as e:
                logger.debug(f"[PtySession] Stdin control write error: {e}")
            return

        # Reject unrecognized ESC sequences or multiline control smuggling
        if "\x1b" in data:
            logger.warning(f"[PtySession] Blocked unrecognized ESC sequence in session '{self.session_id}'")
            self._input_line_buffer = ""
            return

        # Reject line-desync characters (\t tab completion, NUL, ^U, ^W)
        if any(ch in data for ch in _FORBIDDEN_LINE_DESYNC_CHARS):
            logger.warning(f"[PtySession] Blocked tab/line-edit control byte in session '{self.session_id}'")
            self._input_line_buffer = ""
            return

        # 2. Line execution trigger (\r or \n)
        if "\r" in data or "\n" in data:
            line_ending = "\r\n" if "\r\n" in data else ("\r" if data.endswith("\r") else "\n")
            pre_enter_text = data.replace("\r", "").replace("\n", "")
            try:
                normalized_cmd = self._apply_line_edit_chars(pre_enter_text)
            except ValueError:
                self._input_line_buffer = ""
                return
            self._input_line_buffer = ""

            candidate_line = normalized_cmd.strip()
            is_blocked, reason = is_hardline_blocked_command(candidate_line)
            if is_blocked:
                logger.warning(
                    f"[PtySession] Prohibited command blocked by TerminalGuard in session '{self.session_id}': "
                    f"{candidate_line} ({reason})"
                )
                alert_banner = (
                    f"\r\n\x1b[31;1m[SECURITY ALERT] Command execution blocked by TerminalGuard:\x1b[0m\r\n"
                    f"\x1b[33mReason: {reason}\x1b[0m\r\n"
                    f"\x1b[90mCommand: {candidate_line}\x1b[0m\r\n\r\n"
                )
                self._output_buffer.append(alert_banner)
                try:
                    self.process.stdin.write(b"\x03")
                    await self.process.stdin.drain()
                except Exception as e:
                    logger.debug(f"[PtySession] Stdin abort write error: {e}")
                try:
                    task = asyncio.create_task(self._log_security_violation(candidate_line, reason))
                    self._bg_tasks.add(task)
                    task.add_done_callback(self._bg_tasks.discard)
                except RuntimeError:
                    logging.getLogger("monika.suppressed").debug("suppressed")
                return

            try:
                wire_payload = normalized_cmd + line_ending
                self.process.stdin.write(wire_payload.encode("utf-8"))
                await self.process.stdin.drain()
            except Exception as e:
                logger.debug(f"[PtySession] Stdin write error: {e}")
            return

        # 3. Buffered incremental keystroke accumulation (normalized locally)
        try:
            self._input_line_buffer = self._apply_line_edit_chars(data)
        except ValueError:
            self._input_line_buffer = ""

    async def close_process(self) -> None:
        """Terminate underlying subprocess and await background violation log tasks cleanly."""
        self.is_closed = True
        for t in list(self._bg_tasks):
            if not t.done():
                t.cancel()
        self._bg_tasks.clear()

        if self._h_pc is not None and sys.platform == "win32":
            try:
                import ctypes

                ctypes.windll.kernel32.ClosePseudoConsole(self._h_pc)
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")
            self._h_pc = None

        if self.process:
            try:
                self.process.terminate()
                await asyncio.wait_for(self.process.wait(), timeout=1.0)
            except Exception:
                try:
                    self.process.kill()
                except Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")
            self.process = None

    def close(self) -> None:
        self.is_closed = True
        self._output_buffer.clear()
        if self._h_pc is not None and sys.platform == "win32":
            try:
                import ctypes

                ctypes.windll.kernel32.ClosePseudoConsole(self._h_pc)
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")
            self._h_pc = None

        if self.process:
            try:
                self.process.terminate()
            except Exception:
                try:
                    self.process.kill()
                except Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")
            self.process = None


class PtyBridgeManager:
    """Coordinates active PTY console sessions with concurrency cap and non-blocking cleanup."""

    def __init__(self, default_idle_timeout_sec: float = 3600.0, *, max_sessions: int = _MAX_PTY_SESSIONS):
        self.default_idle_timeout_sec = default_idle_timeout_sec
        self.max_sessions = max(1, int(max_sessions))
        self._sessions: Dict[str, PtySession] = {}
        self._lock = asyncio.Lock()

    async def get_or_create_session(
        self, session_id: Optional[str] = None, cols: int = 80, rows: int = 24
    ) -> PtySession:
        """Retrieves existing active session or creates a new one."""
        sid = session_id or str(uuid.uuid4())
        async with self._lock:
            existing = self._sessions.get(sid)
            if existing and not existing.is_closed:
                return existing
        return await self.create_session(session_id=sid, cols=cols, rows=rows)

    async def create_session(self, session_id: Optional[str] = None, cols: int = 80, rows: int = 24) -> PtySession:
        """Create a new PTY session spawning a sanitized non-profile shell via exec."""
        sid = session_id or str(uuid.uuid4())

        async with self._lock:
            if sid not in self._sessions and len(self._sessions) >= self.max_sessions:
                stale_sids = [
                    k
                    for k, v in self._sessions.items()
                    if v.is_closed or (time.time() - v.last_active) > self.default_idle_timeout_sec
                ]
                for stale_k in stale_sids:
                    popped = self._sessions.pop(stale_k)
                    popped.close()
                if len(self._sessions) >= self.max_sessions:
                    raise RuntimeError(f"PTY session limit ({self.max_sessions}) exceeded.")

        now = time.time()
        shell_argv = (
            ["powershell.exe", "-NoLogo", "-NoProfile"]
            if sys.platform == "win32"
            else ["/bin/bash", "--noprofile", "--norc"]
        )
        proc = None
        try:
            env = get_sanitized_environment()
            env["TERM"] = "xterm-256color"
            env["COLORTERM"] = "truecolor"
            env["PYTHONIOENCODING"] = "utf-8"
            env["PYTHONUTF8"] = "1"
            env["COLUMNS"] = str(cols)
            env["LINES"] = str(rows)
            try:
                proc = await asyncio.create_subprocess_exec(
                    *shell_argv,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT,
                    cwd=os.getcwd(),
                    env=env,
                )
            except NotImplementedError:
                loop = asyncio.get_running_loop()
                proc = await asyncio.to_thread(
                    _PopenStdioProcess,
                    shell_argv,
                    env,
                    loop,
                    os.getcwd(),
                )
        except Exception as e:
            logger.warning(f"[PtyBridge] Failed to spawn shell '{shell_argv[0]}': {e}")

        session = PtySession(
            session_id=sid,
            created_at=now,
            last_active=now,
            cols=cols,
            rows=rows,
            process=proc,
        )
        async with self._lock:
            self._sessions[sid] = session
        logger.info(f"[PtyBridge] Created terminal session '{sid}' (PID: {proc.pid if proc else 'none'}).")
        return session

    async def get_session(self, session_id: str) -> Optional[PtySession]:
        async with self._lock:
            return self._sessions.get(session_id)

    async def close_session(self, session_id: str) -> bool:
        """Detach under lock, then terminate subprocess outside lock so other sessions never block."""
        async with self._lock:
            session = self._sessions.pop(session_id, None)
        if not session:
            return False
        await session.close_process()
        session.close()
        logger.info(f"[PtyBridge] Closed session '{session_id}'.")
        return True

    async def reap_stale_sessions(self, max_idle_sec: Optional[float] = None) -> int:
        """Collect expired sessions under lock and terminate outside lock."""
        timeout = max_idle_sec or self.default_idle_timeout_sec
        now = time.time()
        to_close: List[PtySession] = []

        async with self._lock:
            for sid in list(self._sessions.keys()):
                sess = self._sessions[sid]
                if now - sess.last_active > timeout or sess.is_closed:
                    self._sessions.pop(sid, None)
                    to_close.append(sess)

        for sess in to_close:
            try:
                await sess.close_process()
            except Exception as e:
                logger.debug(f"[PtyBridge] Error terminating process for '{sess.session_id}': {e}")
            sess.close()
            logger.debug(f"[PtyBridge] Reaped idle session '{sess.session_id}'.")

        return len(to_close)


_GLOBAL_PTY_BRIDGE = PtyBridgeManager()


def get_pty_bridge_manager() -> PtyBridgeManager:
    """Return process singleton PtyBridgeManager."""
    return _GLOBAL_PTY_BRIDGE
