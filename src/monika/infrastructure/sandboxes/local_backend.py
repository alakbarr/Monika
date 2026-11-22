# ==============================================================================
# File: infrastructure/sandboxes/local_backend.py
# ==============================================================================

"""
Local Host Terminal Execution Backend.
Executes commands on the host with atomic suspended Win32 Job Object confinement
(or POSIX setsid groups), strict environment sanitization, zero `shell=True`,
and confined file reads/writes.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
import shlex
import shutil
import signal
import subprocess
import sys
from typing import Any, Optional

from monika.core.security.env_sanitizer import DANGEROUS_INJECTION_KEYS, SENSITIVE_PATTERNS, get_sanitized_environment
from monika.core.security.terminal_guard import (
    assert_safe_read_path,
    assert_safe_write_path,
    is_hardline_blocked_command,
)
from monika.infrastructure.sandboxes.base import BaseTerminalBackend
from monika.infrastructure.sandboxes.win32_job import (
    DEFAULT_JOB_MEMORY_LIMIT_BYTES,
    spawn_in_confined_job,
    terminate_and_close_job,
)

logger = logging.getLogger(__name__)

_IS_WINDOWS = sys.platform == "win32"
_WINDOWS_POWERSHELL_BUILTINS = frozenset({"ls", "cat", "pwd", "head", "tail", "wc", "which", "grep", "ps", "kill"})
MAX_OUTPUT_CHARS = 2_000_000


class LocalTerminalBackend(BaseTerminalBackend):
    """Hardened local OS execution backend using shell=False + suspended Win32 Job confinement."""

    def __init__(
        self,
        default_cwd: str | None = None,
        *,
        workspace_root: str | None = None,
        memory_limit_bytes: Optional[int] = DEFAULT_JOB_MEMORY_LIMIT_BYTES,
    ):
        self.default_cwd = default_cwd or os.getcwd()
        self.workspace_root = str(Path(workspace_root).resolve()) if workspace_root else None
        self.memory_limit_bytes = memory_limit_bytes

    @staticmethod
    def _build_command_argv(cmd: str, target_cwd: str) -> list[str]:
        has_shell_meta = any(ch in cmd for ch in ("|", "&", "<", ">", ";", "\n", "%", "$", "`"))
        if has_shell_meta:
            if _IS_WINDOWS:
                ps_bin = shutil.which("powershell.exe") or "powershell.exe"
                return [ps_bin, "-NoProfile", "-NonInteractive", "-Command", cmd]
            sh_bin = shutil.which("sh") or "/bin/sh"
            return [sh_bin, "-c", cmd]

        args = shlex.split(cmd, posix=(not _IS_WINDOWS))
        if _IS_WINDOWS:
            args = [a.strip('"') if (len(a) >= 2 and a.startswith('"') and a.endswith('"')) else a for a in args]
            if args and shutil.which(args[0]) is None and not (Path(target_cwd) / args[0]).exists():
                if args[0].lower() in _WINDOWS_POWERSHELL_BUILTINS and shutil.which("powershell.exe"):
                    return ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", cmd]
                if shutil.which("cmd.exe"):
                    return ["cmd.exe", "/d", "/c", cmd]
        return args or [cmd]

    @staticmethod
    def _merge_sanitized_env(caller_env: dict[str, str] | None) -> dict[str, str]:
        sanitized_env = get_sanitized_environment()
        if not caller_env:
            return sanitized_env
        for raw_k, raw_v in caller_env.items():
            k = str(raw_k).strip()
            k_upper = k.upper()
            if k_upper in DANGEROUS_INJECTION_KEYS or any(pat in k_upper for pat in SENSITIVE_PATTERNS):
                continue
            sanitized_env[k] = str(raw_v)
        return sanitized_env

    def execute(
        self,
        cmd: str,
        cwd: str | None = None,
        timeout: float = 60.0,
        env: dict[str, str] | None = None,
    ) -> tuple[str, str, int]:
        is_blocked, reason = is_hardline_blocked_command(cmd)
        if is_blocked:
            logger.warning(f"[LocalBackend] Security violation blocked: {cmd[:100]} ({reason})")
            return "", f"Security Violation: {reason}", -1

        target_cwd = cwd or self.default_cwd
        argv = self._build_command_argv(cmd, target_cwd)
        sanitized_env = self._merge_sanitized_env(env)

        h_job: Optional[int] = None
        proc: Optional[subprocess.Popen[Any]] = None
        try:
            proc, h_job = spawn_in_confined_job(
                argv,
                cwd=target_cwd,
                env=sanitized_env,
                memory_limit_bytes=self.memory_limit_bytes,
                active_process_limit=16,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            stdout, stderr = proc.communicate(timeout=timeout)
            if len(stdout) > MAX_OUTPUT_CHARS:
                stdout = stdout[:MAX_OUTPUT_CHARS] + "\n... [TRUNCATED DUE TO SIZE LIMIT]"
            if len(stderr) > MAX_OUTPUT_CHARS:
                stderr = stderr[:MAX_OUTPUT_CHARS] + "\n... [TRUNCATED DUE TO SIZE LIMIT]"
            return stdout, stderr, int(proc.returncode or 0)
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
                terminate_and_close_job(h_job)

    def _kill_process_tree(self, proc: subprocess.Popen[Any], h_job: Optional[int] = None) -> None:
        """Kill the process and all its descendants."""
        try:
            if h_job:
                terminate_and_close_job(h_job)
            if _IS_WINDOWS:
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5.0,
                    check=False,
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
                logging.getLogger("monika.suppressed").debug("suppressed")

    def read_file(self, path: str, offset: int = 0, limit: int = -1) -> str:
        safe_path = assert_safe_read_path(path, safe_root=self.workspace_root)
        p = Path(safe_path)
        if not p.is_file():
            raise FileNotFoundError(f"File not found: {path}")
        if p.stat().st_size > MAX_OUTPUT_CHARS * 4:
            raise ValueError(f"File exceeds safe read size cap: {path}")
        text = p.read_text(encoding="utf-8", errors="replace")
        if offset > 0:
            text = text[offset:]
        if limit >= 0:
            text = text[:limit]
        return text

    def write_file(self, path: str, content: str, append: bool = False) -> bool:
        safe_path = assert_safe_write_path(path, safe_root=self.workspace_root)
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
