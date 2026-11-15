# ==============================================================================
# File: execution/backends/local_backend.py
# ==============================================================================

"""
Local Host Terminal Execution Backend.
Institutional-grade engine turn protection architecture.

Executes shell commands directly on the host with process group isolation,
environment variable sanitization, and robust timeout termination for Windows and POSIX.
"""

from __future__ import annotations

import logging
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

from monika.core.security.env_sanitizer import get_sanitized_environment
from monika.core.security.terminal_guard import assert_safe_read_path, assert_safe_write_path
from monika.infrastructure.sandboxes.base import BaseTerminalBackend

logger = logging.getLogger(__name__)

_IS_WINDOWS = sys.platform == "win32"
_WINDOWS_POWERSHELL_BUILTINS = frozenset({"ls", "cat", "pwd", "head", "tail", "wc", "which", "grep", "ps", "kill"})
MAX_OUTPUT_CHARS = 2_000_000

if _IS_WINDOWS:
    import ctypes
    from ctypes import wintypes

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_uint64),
            ("WriteOperationCount", ctypes.c_uint64),
            ("OtherOperationCount", ctypes.c_uint64),
            ("ReadTransferCount", ctypes.c_uint64),
            ("WriteTransferCount", ctypes.c_uint64),
            ("OtherTransferCount", ctypes.c_uint64),
        ]

    class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", ctypes.c_uint32),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", ctypes.c_uint32),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", ctypes.c_uint32),
            ("SchedulingClass", ctypes.c_uint32),
        ]

    class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
    _JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK = 0x00001000
    _JobObjectExtendedLimitInformation = 9

    def _create_confined_job_object() -> Any:
        """Create a Win32 Job Object with KILL_ON_JOB_CLOSE to eliminate orphan processes."""
        try:
            h_job = ctypes.windll.kernel32.CreateJobObjectW(None, None)
            if not h_job:
                return None
            info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | 0x00000008
            info.BasicLimitInformation.ActiveProcessLimit = 4
            ctypes.windll.kernel32.SetInformationJobObject(
                h_job,
                _JobObjectExtendedLimitInformation,
                ctypes.byref(info),
                ctypes.sizeof(info),
            )
            return h_job
        except Exception as exc:
            logger.debug(f"[LocalBackend] Win32 Job Object creation failed: {exc}")
            return None

    def _assign_process_to_job(h_job: Any, proc: subprocess.Popen[Any]) -> bool:
        """Assign Popen process handle to Win32 Job Object."""
        try:
            handle = getattr(proc, "_handle", None)
            if handle is not None and h_job:
                return bool(ctypes.windll.kernel32.AssignProcessToJobObject(h_job, wintypes.HANDLE(int(handle))))
            return False
        except Exception:
            return False

    def _terminate_and_close_job(h_job: Any) -> None:
        """Terminate all processes in the job object and close the handle."""
        if h_job:
            try:
                ctypes.windll.kernel32.TerminateJobObject(h_job, 1)
            except Exception:
                pass
            try:
                ctypes.windll.kernel32.CloseHandle(h_job)
            except Exception:
                pass
else:

    def _create_confined_job_object() -> Any:
        return None

    def _assign_process_to_job(h_job: Any, proc: subprocess.Popen[Any]) -> bool:
        return False

    def _terminate_and_close_job(h_job: Any) -> None:
        pass


class LocalTerminalBackend(BaseTerminalBackend):
    """Local OS execution backend."""

    def __init__(self, default_cwd: str | None = None):
        self.default_cwd = default_cwd or os.getcwd()

    def execute(
        self,
        cmd: str,
        cwd: str | None = None,
        timeout: float = 60.0,
        env: dict[str, str] | None = None,
    ) -> tuple[str, str, int]:
        from monika.core.security.terminal_guard import is_hardline_blocked_command

        is_blocked, reason = is_hardline_blocked_command(cmd)
        if is_blocked:
            logger.warning(f"[LocalBackend] Security violation blocked: {cmd[:100]} ({reason})")
            return "", f"Security Violation: {reason}", -1

        target_cwd = cwd or self.default_cwd
        sanitized_env = get_sanitized_environment()
        if env:
            sanitized_env.update(env)

        creationflags = 0
        preexec_fn = None
        if sys.platform == "win32":
            creationflags = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            preexec_fn = getattr(os, "setsid", None)

        h_job = _create_confined_job_object() if _IS_WINDOWS else None
        proc: subprocess.Popen[str] | None = None
        try:
            import shlex

            has_shell_meta = any(ch in cmd for ch in ("|", "&", "<", ">", ";", "\n", "%", "$", "`"))
            if not has_shell_meta:
                args = shlex.split(cmd, posix=(sys.platform != "win32"))
                if sys.platform == "win32":
                    args = [
                        a.strip('"') if (len(a) >= 2 and a.startswith('"') and a.endswith('"')) else a for a in args
                    ]
                    if args and shutil.which(args[0]) is None and not (Path(target_cwd) / args[0]).exists():
                        if args[0].lower() in _WINDOWS_POWERSHELL_BUILTINS and shutil.which("powershell.exe"):
                            args = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", cmd]
                        elif shutil.which("cmd.exe"):
                            args = ["cmd.exe", "/d", "/c", cmd]
                proc = subprocess.Popen(
                    args,
                    shell=False,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    cwd=target_cwd,
                    env=sanitized_env,
                    creationflags=creationflags,
                    preexec_fn=preexec_fn,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                )
            else:
                proc = subprocess.Popen(
                    cmd,
                    shell=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    cwd=target_cwd,
                    env=sanitized_env,
                    creationflags=creationflags,
                    preexec_fn=preexec_fn,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                )
            if h_job and proc is not None:
                _assign_process_to_job(h_job, proc)

            stdout, stderr = proc.communicate(timeout=timeout)
            if len(stdout) > MAX_OUTPUT_CHARS:
                stdout = stdout[:MAX_OUTPUT_CHARS] + "\n... [TRUNCATED DUE TO SIZE LIMIT]"
            if len(stderr) > MAX_OUTPUT_CHARS:
                stderr = stderr[:MAX_OUTPUT_CHARS] + "\n... [TRUNCATED DUE TO SIZE LIMIT]"
            return stdout, stderr, proc.returncode
        except subprocess.TimeoutExpired:
            logger.warning(f"[LocalBackend] Command timed out after {timeout}s: {cmd[:60]}")
            if proc is not None:
                self._kill_process_tree(proc, h_job=h_job)
            return "", f"Command timed out after {timeout} seconds.", -1
        except Exception as exc:
            logger.error(f"[LocalBackend] Execution failed: {exc}")
            if proc is not None:
                self._kill_process_tree(proc, h_job=h_job)
            return "", str(exc), -1
        finally:
            if h_job:
                _terminate_and_close_job(h_job)

    def _kill_process_tree(self, proc: subprocess.Popen[Any], h_job: Any = None) -> None:
        """Kill the process and all its descendants."""
        try:
            if h_job:
                _terminate_and_close_job(h_job)
            if sys.platform == "win32":
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5.0,
                )
            else:
                sig_kill = getattr(signal, "SIGKILL", getattr(signal, "SIGTERM", 9))
                killpg = getattr(os, "killpg", None)
                getpgid = getattr(os, "getpgid", None)
                if callable(killpg) and callable(getpgid):
                    killpg(getpgid(proc.pid), sig_kill)
                else:
                    proc.kill()
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def read_file(self, path: str, offset: int = 0, limit: int = -1) -> str:
        safe_path = assert_safe_read_path(path)
        p = Path(safe_path)
        if not p.is_file():
            raise FileNotFoundError(f"File not found: {path}")
        text = p.read_text(encoding="utf-8", errors="replace")
        if offset > 0:
            text = text[offset:]
        if limit >= 0:
            text = text[:limit]
        return text

    def write_file(self, path: str, content: str, append: bool = False) -> bool:
        safe_path = assert_safe_write_path(path)
        p = Path(safe_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        mode = "a" if append else "w"
        with open(p, mode, encoding="utf-8", errors="replace") as f:
            f.write(content)
        return True

    def is_alive(self) -> bool:
        return True

    def close(self) -> None:
        pass
