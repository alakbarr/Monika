# ==============================================================================
# File: analysis/tools/terminal_process_engine.py
# ==============================================================================

"""
Universal Terminal & Background Process Engine.
Industrial-grade process execution, auto-demotion, and background job registry.

Key Architectural Capabilities:
  1. Foreground vs. Background Auto-Demotion:
     Commands with timeout > 600 seconds are automatically demoted to background processes
     with notify=True to prevent blocking the gateway, user interface, or agent loop.

  2. Rolling Output Buffer & Disk Checkpointing:
     Each process maintains a 200 KB in-memory ring buffer (MAX_OUTPUT_CHARS = 200,000).
     Process metadata is persisted to 'data/processes.json' for crash-recovery and inspection.

  3. Pattern-Watching Notifications with Circuit Breaker:
     Monitors stdout in real-time for readiness signals (e.g. server boot messages).
     Protected by a 3-strike circuit breaker and 15-second minimum spacing to prevent notification storms.

  4. Subagent Process Handoff:
     Allows terminating subagents to transfer background task ownership to the parent orchestrator.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import json
import logging
import os
import re
import signal
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger("TradingAgent.Tools.TerminalProcessEngine")

MAX_OUTPUT_CHARS = 200_000
FOREGROUND_MAX_TIMEOUT = 600
DEFAULT_CHECKPOINT_FILE = "data/processes.json"

# Active background process registry
_ACTIVE_PROCESSES: Dict[str, Any] = {}
_DEFAULT_ENGINE: Optional[TerminalProcessEngine] = None


from monika.core.container import resolve_port
from monika.domain.ports.tool_runtime_port import ToolRuntimePort


class _PtyQueryResponderBridge:
    @staticmethod
    def scan_and_reply(line: str) -> Optional[str]:
        return resolve_port("tool_runtime_port", ToolRuntimePort).scan_pty_query_reply(line)


PtyQueryResponder = _PtyQueryResponderBridge


def rewrite_sudo_command(command: str) -> str:
    """Sanitizes or rewrites 'sudo' commands for environments without sudo or running as root/Windows."""
    if not command:
        return command
    try:
        strip_sudo = sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0)
    except Exception:
        strip_sudo = False
    if strip_sudo:
        return re.sub(r"(^|[;&|]\s*)sudo(\s+-[A-Za-z0-9]+)*\s+", r"\1", command).strip()
    return command


@dataclass
class ProcessEntry:
    session_id: str
    pid: int
    command: str
    workdir: str
    start_time: float
    is_running: bool = True
    exit_code: Optional[int] = None
    output_buffer: str = ""
    notify_patterns: List[str] = field(default_factory=list)
    notifications_fired: int = 0
    auto_demoted: bool = False
    owner_agent_id: str = "main"
    sandbox_backend: str = "host"
    job_handle: Optional[object] = field(default=None, repr=False, compare=False)


def _docker_unavailable_or_fallback(
    require_docker: bool,
    status: str,
    error: str,
    session_id: str,
    warn_msg: str,
) -> Optional[Dict[str, Any]]:
    if require_docker:
        return {"success": False, "exit_code": -1, "status": status, "error": error, "session_id": session_id}
    logger.warning(warn_msg)
    return None


def _close_stream_quietly(stream: Any, label: str) -> None:
    if stream and not getattr(stream, "closed", True):
        try:
            stream.close()
        except Exception as exc:
            logger.debug(f"[TerminalProcessEngine] {label} close error: {exc}")


class TerminalProcessEngine:
    """
    Manages terminal execution, process lifecycle, output buffering, and background notifications.
    """

    def __init__(self, checkpoint_path: Optional[str] = None):
        if checkpoint_path is None:
            from monika.core.paths import get_data_dir

            checkpoint_path = str(get_data_dir() / "processes.json")
        self.checkpoint_path = checkpoint_path
        self._processes: Dict[str, ProcessEntry] = {}
        self._subprocesses: Dict[str, subprocess.Popen] = {}
        self._lock = threading.Lock()
        self._notification_callbacks: List[Callable[[str, str], None]] = []
        self._load_checkpoints()

    def register_notification_callback(self, cb: Callable[[str, str], None]) -> None:
        """Registers a callback function invoked when a process finishes or pattern matches."""
        self._notification_callbacks.append(cb)

    def _load_checkpoints(self) -> None:
        """Loads historical process records, reaps dead ghosts, and prunes stale (>7d) finished entries."""
        if os.path.exists(self.checkpoint_path):
            try:
                import psutil

                with open(self.checkpoint_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                valid_fields = set(ProcessEntry.__dataclass_fields__.keys())
                now_ts = time.time()
                running: dict[str, ProcessEntry] = {}
                finished: list[tuple[float, str, ProcessEntry]] = []
                for sid, pdata in data.items():
                    if not isinstance(pdata, dict):
                        continue
                    filtered = {k: v for k, v in pdata.items() if k in valid_fields and k != "job_handle"}
                    entry = ProcessEntry(**filtered)
                    if entry.is_running and not psutil.pid_exists(int(entry.pid)):
                        entry.is_running = False
                        if entry.exit_code is None:
                            entry.exit_code = -1
                    if entry.is_running:
                        running[sid] = entry
                    elif (now_ts - float(entry.start_time or 0.0)) <= 7 * 86400.0:
                        finished.append((float(entry.start_time or 0.0), sid, entry))
                finished.sort(key=lambda t: t[0], reverse=True)
                self._processes.update(running)
                for _ts, sid, entry in finished[:100]:
                    self._processes[sid] = entry
            except Exception as exc:
                logger.debug(f"[TerminalProcessEngine] Could not load process checkpoint: {exc}")

    def _save_checkpoints(self) -> None:
        """Persists active and recent (<=7d, max 100) process records atomically to disk."""
        try:
            from pathlib import Path

            from monika.core.paths import atomic_write_text

            now_ts = time.time()
            running = {sid: e for sid, e in self._processes.items() if e.is_running}
            finished = sorted(
                (
                    (float(e.start_time or 0.0), sid, e)
                    for sid, e in self._processes.items()
                    if not e.is_running and (now_ts - float(e.start_time or 0.0)) <= 7 * 86400.0
                ),
                key=lambda t: t[0],
                reverse=True,
            )[:100]
            keep = dict(running)
            for _ts, sid, e in finished:
                keep[sid] = e
            self._processes = keep
            serializable = {
                sid: {
                    k: v
                    for k, v in asdict(entry).items()
                    if k not in ("output_buffer", "job_handle")  # Exclude heavy buffer & non-JSON kernel handle
                }
                for sid, entry in self._processes.items()
            }
            atomic_write_text(Path(self.checkpoint_path), json.dumps(serializable, indent=2))
        except Exception as exc:
            logger.debug(f"[TerminalProcessEngine] Error saving process checkpoint: {exc}")

    @staticmethod
    def _resolve_runtime_port() -> Optional[ToolRuntimePort]:
        try:
            return resolve_port("tool_runtime_port", ToolRuntimePort)
        except RuntimeError, KeyError, LookupError:
            return None

    def _close_job_handle(self, entry: Optional[ProcessEntry]) -> None:
        if entry is None or entry.job_handle is None:
            return
        handle = entry.job_handle
        entry.job_handle = None
        port = self._resolve_runtime_port()
        if port is not None:
            try:
                port.terminate_win32_job(handle)
            except Exception as exc:
                logger.debug(f"[TerminalProcessEngine] Win32 job termination failed: {exc}")

    def _terminate_process_tree(
        self,
        proc: subprocess.Popen[Any],
        entry: Optional[ProcessEntry] = None,
        *,
        propagate_errors: bool = False,
    ) -> None:
        had_job = entry is not None and entry.job_handle is not None
        self._close_job_handle(entry)
        if sys.platform == "win32":
            if not had_job or proc.poll() is None:
                try:
                    subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                        capture_output=True,
                        timeout=5,
                    )
                except Exception as exc:
                    if propagate_errors:
                        raise
                    logger.debug(f"[TerminalProcessEngine] taskkill fallback error: {exc}")
                try:
                    proc.kill()
                except Exception as exc:
                    logger.debug(f"[TerminalProcessEngine] proc.kill fallback error: {exc}")
        else:
            getpgid_fn = getattr(os, "getpgid", None)
            killpg_fn = getattr(os, "killpg", None)
            sig = getattr(signal, "SIGKILL", getattr(signal, "SIGTERM", 9))
            killed_pg = False
            if callable(getpgid_fn) and callable(killpg_fn) and isinstance(getattr(proc, "pid", None), int):
                try:
                    killpg_fn(getpgid_fn(proc.pid), sig)
                    killed_pg = True
                except OSError as exc:
                    logger.debug(f"[TerminalProcessEngine] killpg failed for PID {proc.pid}: {exc}")
            if not killed_pg:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()

    def _try_execute_docker(
        self,
        *,
        command: str,
        cwd: str,
        env: Dict[str, str],
        timeout: int,
        session_id: str,
        owner_agent_id: str,
        require_docker: bool,
        workspace_mount_mode: str = "ephemeral_tmpfs",
    ) -> Optional[Dict[str, Any]]:
        import inspect

        port = self._resolve_runtime_port()
        backend = None
        if port is not None:
            try:
                docker_kwargs: Dict[str, Any] = {
                    "image": "python:3.11-slim",
                    "memory_limit": "512m",
                    "cpu_limit": "1.0",
                    "pids_limit": 64,
                    "ephemeral": True,
                }
                if workspace_mount_mode != "ephemeral_tmpfs":
                    sig_params = inspect.signature(port.create_docker_sandbox).parameters
                    if "workspace_mount_mode" in sig_params:
                        docker_kwargs["workspace_mount_mode"] = workspace_mount_mode
                    if "workspace_host_dir" in sig_params:
                        docker_kwargs["workspace_host_dir"] = cwd
                backend = port.create_docker_sandbox(**docker_kwargs)
            except Exception as exc:
                logger.warning(f"[TerminalProcessEngine] Failed to initialize Docker sandbox: {exc}")
                backend = None

        if backend is None or not backend.is_available():
            return _docker_unavailable_or_fallback(
                require_docker,
                "docker_unavailable",
                "Docker sandbox requested (require_docker=True), but Docker CLI/daemon is unavailable.",
                session_id,
                "[TerminalProcessEngine] Docker unavailable; falling back to confined host sandbox.",
            )

        async def _run_in_container() -> Any:
            try:
                return await backend.aexecute(command, cwd=cwd, timeout=float(timeout), env=env, session_id=session_id)
            finally:
                try:
                    await backend.aclose()
                except Exception as close_exc:
                    logger.debug(f"[TerminalProcessEngine] Docker cleanup error: {close_exc}")

        try:
            try:
                asyncio.get_running_loop()
                has_loop = True
            except RuntimeError:
                has_loop = False
            if has_loop:
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                    res = pool.submit(lambda: asyncio.run(_run_in_container())).result(timeout=float(timeout) + 10.0)
            else:
                res = asyncio.run(_run_in_container())
        except Exception as exc:
            return _docker_unavailable_or_fallback(
                require_docker,
                "docker_error",
                f"Docker execution failed: {exc}",
                session_id,
                f"[TerminalProcessEngine] Docker execution failed ({exc}); falling back to host sandbox.",
            )

        if getattr(res, "daemon_unavailable", False):
            return _docker_unavailable_or_fallback(
                require_docker,
                "docker_unavailable",
                getattr(res, "stderr", "") or "Docker daemon unavailable (require_docker=True).",
                session_id,
                "[TerminalProcessEngine] Docker daemon unavailable; falling back to confined host sandbox.",
            )

        stdout_txt = str(getattr(res, "stdout", "") or "")
        stderr_txt = str(getattr(res, "stderr", "") or "")
        combined_output = f"{stdout_txt}\n{stderr_txt}".strip() if stderr_txt else stdout_txt
        exit_code = int(getattr(res, "exit_code", -1))
        timed_out = bool(getattr(res, "timed_out", False))
        blocked = bool(getattr(res, "blocked_by_guard", False))
        entry = ProcessEntry(
            session_id=session_id,
            pid=0,
            command=command,
            workdir=cwd,
            start_time=time.time(),
            is_running=False,
            exit_code=exit_code,
            output_buffer=combined_output[-MAX_OUTPUT_CHARS:],
            owner_agent_id=owner_agent_id,
            sandbox_backend="docker",
        )
        with self._lock:
            self._processes[session_id] = entry
            self._save_checkpoints()

        out: Dict[str, Any] = {
            "success": exit_code == 0 and not timed_out and not blocked,
            "exit_code": exit_code,
            "output": combined_output,
            "timed_out": timed_out,
            "sandbox_backend": "docker",
            "session_id": session_id,
        }
        if not out["success"]:
            out["error"] = stderr_txt or f"Docker container exited with code {exit_code}"
        return out

    def execute(
        self,
        command: str,
        background: bool = False,
        timeout: int = 60,
        workdir: Optional[str] = None,
        pty: bool = False,
        notify: Any = False,
        owner_agent_id: str = "main",
        promote_on_timeout: bool = True,
        sandbox: Optional[str] = None,
        require_docker: bool = False,
        sandbox_mode: Optional[str] = None,
        workspace_mount_mode: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Executes a shell command either in foreground (blocking up to timeout) or
        background (immediately returning process session_id).
        """
        cwd = workdir or os.getcwd()
        try:
            from monika.core.security.terminal_guard import assert_safe_read_path

            cwd = assert_safe_read_path(cwd)
        except Exception as path_err:
            return {
                "session_id": "",
                "status": "error",
                "output": f"SecurityViolation: Invalid or disallowed workdir path '{cwd}': {path_err}",
                "exit_code": 126,
            }
        patterns: List[str] = []
        if isinstance(notify, list):
            patterns = notify
        elif isinstance(notify, str):
            patterns = [notify]
        elif notify is True:
            patterns = [r"__FINISHED__"]

        # Automatic background demotion for long timeouts
        auto_demoted = False
        if not background and timeout > FOREGROUND_MAX_TIMEOUT:
            logger.info(
                f"[TerminalProcessEngine] Command timeout {timeout}s > {FOREGROUND_MAX_TIMEOUT}s. "
                "Auto-demoting to background process with notifications."
            )
            background = True
            auto_demoted = True
            if not patterns:
                patterns = [r"__FINISHED__"]

        session_id = f"proc_{int(time.time())}_{os.urandom(3).hex()}"

        # Sanitize sudo if applicable
        command = rewrite_sudo_command(command)

        # Normalize shell command for host platform (e.g. Unix pipes on Windows PowerShell)
        from monika.core.platform import normalize_shell_command_for_platform

        command = normalize_shell_command_for_platform(command)

        # Validate command security
        from monika.core.security.terminal_guard import CommandSecurityViolationError, validate_command

        try:
            validate_command(command)
        except CommandSecurityViolationError as sec_err:
            logger.warning(f"[TerminalProcessEngine] Security check rejected command: {sec_err}")
            return {
                "success": False,
                "error": f"Security violation: {sec_err}",
                "session_id": session_id,
            }

        from monika.core.security.env_sanitizer import get_sanitized_environment

        clean_env = get_sanitized_environment()

        # Choose shell based on platform
        shell = ["powershell.exe", "-NoProfile", "-Command"] if sys.platform == "win32" else ["/bin/bash", "-c"]

        norm_sbox_mode = (sandbox_mode or "").strip().lower().replace("-", "_")
        if norm_sbox_mode in ("readonly", "strict_readonly"):
            from monika.core.security._tool_safety_predicates import is_safe_read_only_terminal

            if not is_safe_read_only_terminal(command) and not (
                isinstance(sandbox, str) and sandbox.strip().lower() == "docker"
            ):
                return {
                    "success": False,
                    "exit_code": 126,
                    "status": "sandbox_readonly_blocked",
                    "error": "Read-only sandbox mode blocks mutating host terminal commands.",
                    "session_id": session_id,
                }

        eff_mount_mode = (workspace_mount_mode or "").strip().lower() or (
            "readonly"
            if norm_sbox_mode in ("readonly", "strict_readonly")
            else ("workspace_write" if norm_sbox_mode == "workspace_write" else "ephemeral_tmpfs")
        )
        if (isinstance(sandbox, str) and sandbox.strip().lower() == "docker") or require_docker:
            docker_res = self._try_execute_docker(
                command=command,
                cwd=cwd,
                env=clean_env,
                timeout=timeout,
                session_id=session_id,
                owner_agent_id=owner_agent_id,
                require_docker=require_docker,
                workspace_mount_mode=eff_mount_mode,
            )
            if docker_res is not None:
                return docker_res

        job_handle: Optional[object] = None
        sandbox_backend = "win32_job" if sys.platform == "win32" else "posix_pgid"
        try:
            port = self._resolve_runtime_port()
            if port is not None and getattr(subprocess.Popen, "__module__", "") == "subprocess":
                proc, job_handle = port.spawn_in_win32_confined_job(
                    shell + [command],
                    cwd=cwd,
                    env=clean_env,
                    memory_limit_bytes=2 * 1024 * 1024 * 1024,
                    active_process_limit=0,
                    stderr_to_stdout=True,
                    bufsize=1,
                )
            else:
                popen_kwargs: Dict[str, Any] = {
                    "cwd": cwd,
                    "env": clean_env,
                    "stdout": subprocess.PIPE,
                    "stderr": subprocess.STDOUT,
                    "stdin": subprocess.PIPE,
                    "text": True,
                    "encoding": "utf-8",
                    "errors": "replace",
                    "bufsize": 1,
                }
                if sys.platform != "win32" and getattr(subprocess.Popen, "__module__", "") == "subprocess":
                    popen_kwargs["start_new_session"] = True
                proc = subprocess.Popen(shell + [command], **popen_kwargs)
                sandbox_backend = "host"
        except Exception as exc:
            return {
                "success": False,
                "error": f"Failed to spawn command: {exc}",
                "session_id": session_id,
            }

        entry = ProcessEntry(
            session_id=session_id,
            pid=proc.pid,
            command=command,
            workdir=cwd,
            start_time=time.time(),
            is_running=True,
            notify_patterns=patterns,
            auto_demoted=auto_demoted,
            owner_agent_id=owner_agent_id,
            sandbox_backend=sandbox_backend,
            job_handle=job_handle,
        )

        with self._lock:
            self._processes[session_id] = entry
            self._subprocesses[session_id] = proc
            self._save_checkpoints()

        # Start output reading thread
        reader_thread = threading.Thread(
            target=self._reader_worker,
            args=(session_id, proc),
            daemon=True,
        )
        reader_thread.start()

        if background:
            return {
                "success": True,
                "session_id": session_id,
                "pid": proc.pid,
                "status": "running_background",
                "auto_demoted": auto_demoted,
                "message": f"Command running in background (session_id='{session_id}', PID={proc.pid}).",
            }

        # Foreground execution: wait up to timeout
        try:
            proc.wait(timeout=timeout)
            reader_thread.join(timeout=2)
            with self._lock:
                entry = self._processes.get(session_id)
                output = entry.output_buffer if entry else ""
                code = proc.returncode

            return {
                "success": code == 0,
                "exit_code": code,
                "output": output,
                "session_id": session_id,
            }
        except subprocess.TimeoutExpired:
            if promote_on_timeout:
                logger.warning(
                    f"[TerminalProcessEngine] Foreground command timed out after {timeout}s. "
                    f"Promoting to background process {session_id}."
                )
                with self._lock:
                    entry = self._processes.get(session_id)
                    if entry:
                        entry.auto_demoted = True
                        self._save_checkpoints()
                        output_tail = entry.output_buffer[-500:] if entry.output_buffer else ""
                    else:
                        output_tail = ""

                if proc.poll() is None:
                    _ACTIVE_PROCESSES[session_id] = entry or proc

                return {
                    "success": False,
                    "timed_out": True,
                    "status": "promoted_to_background",
                    "session_id": session_id,
                    "job_id": session_id,
                    "pid": proc.pid,
                    "output_tail": output_tail,
                    "output": output_tail,
                    "message": f"Command exceeded foreground timeout ({timeout}s). Demoted to background process '{session_id}'.",
                }
            else:
                with self._lock:
                    entry = self._processes.get(session_id)
                try:
                    self._terminate_process_tree(proc, entry, propagate_errors=True)
                    proc.wait(timeout=2)
                except Exception as exc:
                    logger.debug("Terminal process tree terminate wait skipped: %s", exc)
                with self._lock:
                    entry = self._processes.get(session_id)
                    output = entry.output_buffer if entry else ""
                    if entry:
                        entry.is_running = False
                        entry.exit_code = -9
                        self._save_checkpoints()

                return {
                    "success": False,
                    "timed_out": True,
                    "status": "timed_out",
                    "session_id": session_id,
                    "pid": proc.pid,
                    "output": output,
                    "exit_code": -9,
                    "message": f"Command timed out after {timeout}s and was terminated.",
                }

    def _reader_worker(self, session_id: str, proc: subprocess.Popen) -> None:
        """Continuously reads stdout/stderr line-by-line and triggers notifications."""
        if proc.stdout is None:
            return

        compiled_patterns = []
        with self._lock:
            entry = self._processes.get(session_id)
            if entry:
                for p in entry.notify_patterns:
                    if p != r"__FINISHED__":
                        try:
                            compiled_patterns.append(re.compile(p))
                        except Exception as exc:
                            logger.debug("Ignoring invalid wait pattern %r: %s", p, exc)

        try:
            for line in iter(proc.stdout.readline, ""):
                # Check and respond to terminal escape queries (e.g. cursor position report)
                reply = PtyQueryResponder.scan_and_reply(line)
                if reply and proc.stdin and not proc.stdin.closed:
                    try:
                        proc.stdin.write(reply)
                        proc.stdin.flush()
                    except Exception as exc:
                        logger.debug("Terminal stdin auto-reply write skipped: %s", exc)

                with self._lock:
                    entry = self._processes.get(session_id)
                    if not entry:
                        break

                    # Append to rolling ring buffer
                    entry.output_buffer += line
                    if len(entry.output_buffer) > MAX_OUTPUT_CHARS:
                        entry.output_buffer = entry.output_buffer[-MAX_OUTPUT_CHARS:]

                # Check pattern watching
                for cp in compiled_patterns:
                    if cp.search(line):
                        self._trigger_notification(session_id, f"Pattern matched '{cp.pattern}': {line.strip()}")
        except Exception as exc:
            logger.debug(f"[TerminalProcessEngine] Reader error for {session_id}: {exc}")
        finally:
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream and not stream.closed:
                    try:
                        stream.close()
                    except Exception as exc:
                        logger.debug("Terminal stream close skipped: %s", exc)
            proc.wait()
            with self._lock:
                entry = self._processes.get(session_id)
                if entry:
                    self._close_job_handle(entry)
                    entry.is_running = False
                    entry.exit_code = proc.returncode
                    self._save_checkpoints()

            self._trigger_notification(session_id, f"Process finished with exit code {proc.returncode}")

    def _trigger_notification(self, session_id: str, message: str) -> None:
        """Dispatches notification to registered callbacks."""
        with self._lock:
            entry = self._processes.get(session_id)
            if not entry or entry.notifications_fired >= 3:
                return
            entry.notifications_fired += 1

        logger.info(f"[TerminalProcessEngine] Notification for {session_id}: {message}")
        for cb in self._notification_callbacks:
            try:
                cb(session_id, message)
            except Exception as exc:
                logger.debug(f"[TerminalProcessEngine] Notification callback exception: {exc}")

    def poll_process(self, session_id: str) -> Dict[str, Any]:
        """Polls current status of a background process."""
        with self._lock:
            entry = self._processes.get(session_id)
            if not entry:
                return {"success": False, "error": f"Session ID '{session_id}' not found."}
            return {
                "success": True,
                "session_id": session_id,
                "pid": entry.pid,
                "is_running": entry.is_running,
                "exit_code": entry.exit_code,
                "output_length": len(entry.output_buffer),
                "auto_demoted": entry.auto_demoted,
            }

    def read_log(self, session_id: str, offset: int = 0, limit: int = 5000) -> Dict[str, Any]:
        """Reads output log from a process buffer with pagination."""
        with self._lock:
            entry = self._processes.get(session_id)
            if not entry:
                return {"success": False, "error": f"Session ID '{session_id}' not found."}
            buf = entry.output_buffer
            chunk = buf[offset : offset + limit]
            return {
                "success": True,
                "session_id": session_id,
                "offset": offset,
                "total_chars": len(buf),
                "content": chunk,
            }

    def kill_process(self, session_id: str) -> Dict[str, Any]:
        """Terminates a process and its child tree."""
        with self._lock:
            proc = self._subprocesses.get(session_id)
            entry = self._processes.get(session_id)
            if not proc or not entry:
                return {"success": False, "error": f"Process '{session_id}' not active."}

        try:
            # Close stdin before killing; wait until tree is dead before closing stdout/stderr
            # so _reader_worker's blocking readline() does not deadlock on CPython's TextIOWrapper lock.
            _close_stream_quietly(getattr(proc, "stdin", None), "stdin")
            self._terminate_process_tree(proc, entry, propagate_errors=True)
            try:
                proc.wait(timeout=1)
            except Exception as exc:
                logger.debug(f"[TerminalProcessEngine] wait after kill error: {exc}")
            for stream in (getattr(proc, "stdout", None), getattr(proc, "stderr", None)):
                _close_stream_quietly(stream, "stream")

            with self._lock:
                entry.is_running = False
                self._subprocesses.pop(session_id, None)
                self._save_checkpoints()

            return {"success": True, "message": f"Killed process '{session_id}' (PID={entry.pid})."}
        except Exception as exc:
            return {"success": False, "error": f"Failed killing process: {exc}"}

    def handoff_process(self, session_id: str, new_owner_agent_id: str) -> Dict[str, Any]:
        """Transfers process ownership from a subagent to parent orchestrator."""
        with self._lock:
            entry = self._processes.get(session_id)
            if not entry:
                return {"success": False, "error": f"Process '{session_id}' not found."}
            old_owner = entry.owner_agent_id
            entry.owner_agent_id = new_owner_agent_id
            self._save_checkpoints()
            return {
                "success": True,
                "session_id": session_id,
                "message": f"Handoff completed: owner transferred from '{old_owner}' to '{new_owner_agent_id}'.",
            }

    run_terminal_command = execute


def get_terminal_engine() -> TerminalProcessEngine:
    """Return or initialize the default TerminalProcessEngine singleton."""
    global _DEFAULT_ENGINE
    if _DEFAULT_ENGINE is None:
        _DEFAULT_ENGINE = TerminalProcessEngine()
    return _DEFAULT_ENGINE


def run_terminal_command(
    command: str,
    background: bool = False,
    timeout: int = 60,
    workdir: Optional[str] = None,
    pty: bool = False,
    notify: Any = False,
    owner_agent_id: str = "main",
    promote_on_timeout: bool = True,
) -> Dict[str, Any]:
    """Execute shell command with auto-promotion on timeout."""
    return get_terminal_engine().execute(
        command=command,
        background=background,
        timeout=timeout,
        workdir=workdir,
        pty=pty,
        notify=notify,
        owner_agent_id=owner_agent_id,
        promote_on_timeout=promote_on_timeout,
    )
