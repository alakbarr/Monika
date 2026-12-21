# ==============================================================================
# File: analysis/tools/environments/tier2_kernel.py
# ==============================================================================

"""
Tier 2: Host Operating System Guarded Kernel Execution.
Institutional-grade execution isolation architecture.

Runs local subprocesses and Python scripts protected by NT-guard path filters,
Terminal Guard command blocks, environment variable scrubbing, and strict timeouts.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Dict, Optional, Tuple

from monika.application.analysis.tools.environments.base_environment import (
    BaseExecutionEnvironment,
    ExecutionOutcome,
)
from monika.core.security.env_sanitizer import DANGEROUS_INJECTION_KEYS, get_sanitized_environment
from monika.core.security.nt_guard import sanitize_path
from monika.core.security.terminal_guard import CommandSecurityViolationError, validate_command

logger = logging.getLogger("TradingAgent.Analysis.Tools.Environments.Tier2Kernel")


class Tier2HostKernelEnvironment(BaseExecutionEnvironment):
    """Executes commands and Python scripts as guarded host subprocesses."""

    def __init__(self, safe_work_dir: Optional[Path] = None):
        self.safe_work_dir = safe_work_dir or Path(os.environ.get("MONIKA_WRITE_SAFE_ROOT") or Path.cwd())

    def is_available(self) -> bool:
        return True

    def _prepare_sanitized_env(self, extra_env: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        env = get_sanitized_environment()
        if extra_env:
            for ek, ev in extra_env.items():
                ek_upper = ek.upper()
                if ek_upper in DANGEROUS_INJECTION_KEYS or any(
                    bad in ek_upper
                    for bad in ("KEY", "SECRET", "TOKEN", "PASSWORD", "PASSWD", "CREDENTIAL", "DATABASE_URL")
                ):
                    logger.warning(f"[Tier2Kernel] Blocked sensitive or dangerous extra_env key: {ek}")
                    continue
                env[ek] = ev
        return env

    async def run_command(
        self,
        command: str,
        cwd: Optional[str] = None,
        timeout_seconds: float = 30.0,
        env_vars: Optional[Dict[str, str]] = None,
    ) -> ExecutionOutcome:
        start_time = time.perf_counter()

        # Step 1: Validate command security
        try:
            validate_command(command)
        except CommandSecurityViolationError as sec_err:
            logger.error(f"[Tier2Kernel] Security check rejected command: {sec_err}")
            return ExecutionOutcome(
                exit_code=126,
                stdout="",
                stderr=f"Security Violation: {sec_err}",
                execution_time_ms=(time.perf_counter() - start_time) * 1000.0,
            )

        # Step 2: Sanitize working directory
        work_dir = cwd or str(self.safe_work_dir)
        try:
            sanitized_cwd = sanitize_path(work_dir)
        except Exception as pe:
            return ExecutionOutcome(
                exit_code=1,
                stdout="",
                stderr=f"Path Security Violation: {pe}",
                execution_time_ms=(time.perf_counter() - start_time) * 1000.0,
            )

        # Step 3: Run subprocess via threadpool for cross-platform event loop immunity
        sanitized_env = self._prepare_sanitized_env(env_vars)

        def _sync_exec() -> Tuple[int, str, str, bool]:
            import signal
            import subprocess
            import sys

            if sys.platform == "win32":
                argv = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command]
                creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                new_session = False
            else:
                argv = ["/bin/sh", "-c", command]
                creation_flags = 0
                new_session = True

            child: Optional[subprocess.Popen[bytes]] = None
            try:
                proc = subprocess.Popen(
                    argv,
                    shell=False,
                    cwd=str(sanitized_cwd),
                    env=sanitized_env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    creationflags=creation_flags,
                    start_new_session=new_session,
                )
                child = proc
                out_b, err_b = proc.communicate(timeout=timeout_seconds)
                return (
                    int(proc.returncode or 0),
                    out_b.decode("utf-8", errors="replace"),
                    err_b.decode("utf-8", errors="replace"),
                    False,
                )
            except subprocess.TimeoutExpired as te:
                if child is not None:
                    if sys.platform == "win32":
                        subprocess.run(
                            ["taskkill", "/F", "/T", "/PID", str(child.pid)],
                            capture_output=True,
                            check=False,
                        )
                    else:
                        try:
                            pgid = os.getpgid(child.pid)
                            if pgid > 0 and pgid != os.getpgrp():
                                os.killpg(pgid, signal.SIGKILL)
                            else:
                                child.kill()
                        except OSError:
                            child.kill()
                    try:
                        child.communicate(timeout=2.0)
                    except Exception as exc:
                        logger.debug("Tier2 kernel timeout cleanup communicate failed: %s", exc)
                stdout_str = te.stdout.decode("utf-8", errors="replace") if te.stdout else ""
                stderr_str = (
                    te.stderr.decode("utf-8", errors="replace")
                    if te.stderr
                    else f"Command timed out after {timeout_seconds} seconds."
                )
                return (-1, stdout_str, stderr_str, True)
            except Exception as e:
                return (1, "", f"Execution error: {type(e).__name__}: {e}", False)

        try:
            exit_code, stdout_str, stderr_str, is_timeout = await asyncio.to_thread(_sync_exec)
            elapsed_ms = (time.perf_counter() - start_time) * 1000.0
            return ExecutionOutcome(
                exit_code=exit_code,
                stdout=stdout_str,
                stderr=stderr_str,
                execution_time_ms=elapsed_ms,
                is_timeout=is_timeout,
            )
        except Exception as exc:
            elapsed_ms = (time.perf_counter() - start_time) * 1000.0
            return ExecutionOutcome(
                exit_code=1,
                stdout="",
                stderr=f"Execution error: {type(exc).__name__}: {exc}",
                execution_time_ms=elapsed_ms,
            )

    async def run_python_code(
        self,
        code: str,
        timeout_seconds: float = 30.0,
    ) -> ExecutionOutcome:
        """Writes code to a temporary script file and runs via python executable."""
        with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, encoding="utf-8") as tmp:
            tmp.write(code)
            tmp_path = Path(tmp.name)

        try:
            py_executable = sys.executable
            cmd = f'"{py_executable}" "{tmp_path}"'
            return await self.run_command(cmd, timeout_seconds=timeout_seconds)
        finally:

            def _unlink_tmp_sync() -> None:
                try:
                    if tmp_path.exists():
                        tmp_path.unlink()
                except OSError as exc:
                    logger.debug("Non-fatal Tier2 temp script cleanup skipped: %s", exc)

            await asyncio.to_thread(_unlink_tmp_sync)

    def cleanup(self) -> None:
        pass
