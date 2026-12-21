# ==============================================================================
# File: analysis/tools/kernel/persistent_session_kernel.py
# ==============================================================================

"""
Persistent Session Python Kernel for Programmatic Tool Calling.
Institutional-grade engine turn protection architecture.

Maintains an isolated, persistent Python subprocess per conversation/task session.
State (imports, variables, dataframes, user-defined functions) persists across
subsequent cell executions while isolating host memory and sensitive credentials.
Subprocesses are guarded by OS-level parent watchdogs on both Windows and POSIX
to guarantee clean termination without leaving dangling background processes.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import secrets
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from monika.application.analysis.tools.kernel.code_execution_rpc import (
    CodeExecutionRpcServer,
    generate_monika_tools_client_code,
)
from monika.core.security.env_sanitizer import get_sanitized_environment
from monika.application.analysis.tools.kernel.output_spiller import truncate_and_spill_output
from monika.application.analysis.tools.kernel.sandbox_runner import (
    ALLOWED_SANDBOX_MODULES,
    DANGEROUS_ATTRIBUTES,
    FORBIDDEN_CALLS,
    build_sandbox_runtime_bootstrap,
    validate_code_ast,
)
from monika.core.security.log_redactor import redact_sensitive_text

logger = logging.getLogger("TradingAgent.Tools.PersistentSessionKernel")

_IS_WINDOWS = sys.platform == "win32"
_DEFAULT_TIMEOUT = 120.0
_MAX_CAPTURE_BYTES = 100_000

# Subprocess runner script template executed inside the child process
_RUNNER_CODE = r"""
import contextlib
import io
import json
import os
import sys
import threading
import traceback

_SENTINEL = os.environ.pop("MONIKA_KERNEL_SENTINEL", "")
_CAPTURE_LIMIT = 500000

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

def _clip(text):
    if len(text) <= _CAPTURE_LIMIT:
        return text, False
    return text[:_CAPTURE_LIMIT], True

def _start_watchdog_windows():
    raw_pid = os.environ.get("MONIKA_PARENT_PID", "")
    raw_handle = os.environ.get("MONIKA_PARENT_HANDLE", "")
    try:
        import ctypes
        h_process = None
        SYNCHRONIZE = 0x00100000
        if raw_pid:
            h_process = ctypes.windll.kernel32.OpenProcess(SYNCHRONIZE, False, int(raw_pid))
        elif raw_handle:
            h_process = int(raw_handle)
        if not h_process:
            return
        def _wait():
            # WAIT_OBJECT_0 is 0. Only exit when the parent has truly terminated.
            res = ctypes.windll.kernel32.WaitForSingleObject(h_process, 0xFFFFFFFF)
            if res == 0:
                os._exit(0)
        t = threading.Thread(target=_wait, name="monika-parent-watchdog", daemon=True)
        t.start()
    except Exception:
        pass

def _start_watchdog_posix():
    raw_fd = os.environ.get("MONIKA_PARENT_DEATH_FD", "")
    if not raw_fd:
        return
    try:
        fd = int(raw_fd)
        def _wait():
            try:
                while os.read(fd, 1):
                    pass
            except OSError:
                pass
            os._exit(0)
        t = threading.Thread(target=_wait, name="monika-parent-watchdog", daemon=True)
        t.start()
    except Exception:
        pass

if sys.platform == "win32":
    _start_watchdog_windows()
else:
    _start_watchdog_posix()

__MONIKA_RUNTIME_SANDBOX_BOOTSTRAP__

GLOBALS = {"__name__": "__main__", "__builtins__": _SAFE_BUILTINS}

def _handle_matplotlib_figures():
    saved = []
    if "matplotlib" in sys.modules:
        try:
            import matplotlib.pyplot as plt
            fignums = plt.get_fignums()
            if fignums:
                os.makedirs("artifacts/scratch", exist_ok=True)
                import time as _t
                ts = int(_t.time() * 1000)
                for i, num in enumerate(fignums):
                    fig = plt.figure(num)
                    filepath = os.path.abspath(f"artifacts/scratch/plot_{ts}_{i+1}.png")
                    fig.savefig(filepath, bbox_inches="tight", dpi=150)
                    saved.append(filepath)
                plt.close("all")
        except Exception:
            pass
    return saved

_CELL_ALLOWED_MODS = __MONIKA_ALLOWED_MODS__
_CELL_FORBIDDEN_CALLS = __MONIKA_FORBIDDEN_CALLS__
_CELL_DANGEROUS_ATTRS = __MONIKA_DANGEROUS_ATTRS__


def run_cell(code):
    out_buf, err_buf = io.StringIO(), io.StringIO()
    status, trace = "ok", ""
    try:
        import ast
        tree = ast.parse(code)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    mod_root = alias.name.split(".")[0].lower()
                    if mod_root not in _CELL_ALLOWED_MODS:
                        raise PermissionError(f"Non-allowlisted module '{mod_root}' blocked by AST sandbox")
            elif isinstance(node, ast.ImportFrom) and node.module:
                mod_root = node.module.split(".")[0].lower()
                if mod_root not in _CELL_ALLOWED_MODS:
                    raise PermissionError(f"Non-allowlisted module '{mod_root}' blocked by AST sandbox")
            elif isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name) and node.func.id in _CELL_FORBIDDEN_CALLS:
                    raise PermissionError(f"Restricted builtin '{node.func.id}' blocked by AST sandbox")
                if isinstance(node.func, ast.Attribute) and (
                    node.func.attr in _CELL_DANGEROUS_ATTRS
                    or node.func.attr in _CELL_FORBIDDEN_CALLS
                    or node.func.attr.startswith("_")
                ):
                    raise PermissionError(f"Restricted attribute call '{node.func.attr}' blocked by AST sandbox")
            elif isinstance(node, ast.Attribute):
                if node.attr in _CELL_DANGEROUS_ATTRS or node.attr.startswith("_"):
                    raise PermissionError(f"Restricted attribute '{node.attr}' blocked by AST sandbox")
        with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
            compiled = compile(code, "<monika_cell>", "exec")
            exec(compiled, GLOBALS)
    except SystemExit as exc:
        status, trace = "exit", f"SystemExit: {exc.code}"
    except BaseException:
        status, trace = "error", traceback.format_exc()

    saved_figs = _handle_matplotlib_figures()
    if saved_figs:
        for f in saved_figs:
            out_buf.write("\n[Generated plot: " + str(f) + "]\n")

    stdout_txt, stdout_clipped = _clip(out_buf.getvalue())
    stderr_txt, stderr_clipped = _clip(err_buf.getvalue())
    return {
        "status": status,
        "stdout": stdout_txt,
        "stderr": stderr_txt,
        "traceback": trace,
        "stdout_clipped": stdout_clipped,
        "stderr_clipped": stderr_clipped,
        "saved_figures": saved_figs,
    }

# Main request loop
while True:
    try:
        line = sys.stdin.readline()
        if not line:
            break
        req = json.loads(line)
        if req.get("action") == "reset":
            GLOBALS.clear()
            GLOBALS.update({"__name__": "__main__", "__builtins__": _SAFE_BUILTINS})
            payload = {"status": "ok", "stdout": "[Kernel state reset]", "stderr": "", "traceback": ""}
        else:
            payload = run_cell(req.get("code", ""))

        json_bytes = json.dumps(payload).encode("utf-8")
        frame_header = (_SENTINEL + " " + str(len(json_bytes)) + "\n").encode("utf-8")
        sys.stdout.buffer.write(frame_header + json_bytes + b"\n")
        sys.stdout.buffer.flush()
    except Exception as exc:
        err_payload = {"status": "error", "traceback": f"Runner loop error: {exc}", "stdout": "", "stderr": ""}
        json_bytes = json.dumps(err_payload).encode("utf-8")
        frame_header = (_SENTINEL + " " + str(len(json_bytes)) + "\n").encode("utf-8")
        sys.stdout.buffer.write(frame_header + json_bytes + b"\n")
        sys.stdout.buffer.flush()
"""


class PersistentSessionKernel:
    """
    Manages a persistent Python execution subprocess for a single session.
    """

    def __init__(
        self,
        session_id: str = "default",
        timeout_seconds: float = _DEFAULT_TIMEOUT,
        rpc_server: Optional[CodeExecutionRpcServer] = None,
        working_dir: Optional[str] = None,
    ):
        self.session_id = session_id
        self.timeout_seconds = timeout_seconds
        self.rpc_server = rpc_server
        self.sentinel = f"MKA_{secrets.token_hex(8)}"
        self._temp_dir: Optional[tempfile.TemporaryDirectory] = None
        self.cwd = Path(working_dir) if working_dir else None
        self.proc: Optional[subprocess.Popen] = None
        self.lock = threading.Lock()
        self.execution_count: int = 0
        self._is_alive: bool = False

    def _ensure_started(self) -> None:
        """Spawn persistent runner subprocess if not already running."""
        if self.proc and self.proc.poll() is None:
            return

        if not self.cwd:
            self._temp_dir = tempfile.TemporaryDirectory(
                prefix=f"monika_kernel_{self.session_id}_",
                ignore_cleanup_errors=True,
            )
            self.cwd = Path(self._temp_dir.name)

        # Inject monika_tools.py into session CWD if RPC server is present
        rpc_port: Optional[int] = None
        preimports: Tuple[str, ...] = ("numpy", "pandas", "scipy.stats")
        if self.rpc_server and self.rpc_server.port > 0:
            rpc_port = self.rpc_server.port
            client_code = generate_monika_tools_client_code(
                port=rpc_port,
                token=self.rpc_server.rpc_token,
                allowed_tools=self.rpc_server.allowed_tools,
            )
            stub_path = self.cwd / "monika_tools.py"
            stub_path.write_text(client_code, encoding="utf-8")
            preimports = ("numpy", "pandas", "scipy.stats", "monika_tools")

        bootstrap_code = build_sandbox_runtime_bootstrap(
            sandbox_root=str(self.cwd),
            allowed_rpc_port=rpc_port,
            preimport_modules=preimports,
        )
        runner_script = (
            _RUNNER_CODE.replace("__MONIKA_RUNTIME_SANDBOX_BOOTSTRAP__", bootstrap_code)
            .replace("__MONIKA_ALLOWED_MODS__", repr(tuple(sorted(ALLOWED_SANDBOX_MODULES))))
            .replace("__MONIKA_FORBIDDEN_CALLS__", repr(tuple(sorted(FORBIDDEN_CALLS))))
            .replace("__MONIKA_DANGEROUS_ATTRS__", repr(tuple(sorted(DANGEROUS_ATTRIBUTES))))
        )

        # Prepare runner script
        runner_path = self.cwd / "_runner.py"
        runner_path.write_text(runner_script, encoding="utf-8")

        child_env = get_sanitized_environment()
        child_env["MONIKA_KERNEL_SENTINEL"] = self.sentinel
        child_env["PYTHONUNBUFFERED"] = "1"
        child_env["PYTHONIOENCODING"] = "utf-8"

        # Setup OS watchdog handle/pipe
        pass_fds = []
        r_fd_parent: Optional[int] = None
        if sys.platform == "win32":
            child_env["MONIKA_PARENT_PID"] = str(os.getpid())
            import ctypes
            import ctypes.wintypes

            windll = getattr(ctypes, "windll", None)
            if windll:
                SYNCHRONIZE = 0x00100000
                kernel32 = windll.kernel32
                kernel32.DuplicateHandle.argtypes = [
                    ctypes.wintypes.HANDLE,
                    ctypes.wintypes.HANDLE,
                    ctypes.wintypes.HANDLE,
                    ctypes.POINTER(ctypes.wintypes.HANDLE),
                    ctypes.wintypes.DWORD,
                    ctypes.wintypes.BOOL,
                    ctypes.wintypes.DWORD,
                ]
                kernel32.DuplicateHandle.restype = ctypes.wintypes.BOOL
                kernel32.GetCurrentProcess.restype = ctypes.wintypes.HANDLE

                current_proc = kernel32.GetCurrentProcess()
                target_proc_handle = ctypes.wintypes.HANDLE()
                success = kernel32.DuplicateHandle(
                    current_proc,
                    current_proc,
                    current_proc,
                    ctypes.byref(target_proc_handle),
                    SYNCHRONIZE,
                    True,  # bInheritHandle
                    0,
                )
                if success and target_proc_handle.value is not None:
                    child_env["MONIKA_PARENT_HANDLE"] = str(int(target_proc_handle.value))
        else:
            r_fd, w_fd = os.pipe()
            os.set_inheritable(r_fd, True)
            os.set_inheritable(w_fd, False)
            child_env["MONIKA_PARENT_DEATH_FD"] = str(r_fd)
            pass_fds.append(r_fd)
            r_fd_parent = r_fd
            self._death_w_fd = w_fd

        cmd = [sys.executable, "-I", "-B", str(runner_path)]
        try:
            self.proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=str(self.cwd),
                env=child_env,
                pass_fds=pass_fds if pass_fds else (),
                bufsize=0,
            )
        finally:
            if r_fd_parent is not None:
                try:
                    os.close(r_fd_parent)
                except OSError as exc:
                    logger.debug("Persistent session parent death-pipe read end close skipped: %s", exc)
        if _IS_WINDOWS:
            try:
                from monika.core.container import resolve_port
                from monika.domain.ports.tool_runtime_port import ToolRuntimePort

                rt = resolve_port("tool_runtime_port", ToolRuntimePort)
                h_job = rt.create_win32_confined_job()
                if h_job:
                    if rt.assign_process_to_win32_job(h_job, self.proc):
                        self._h_job = h_job
                    else:
                        rt.terminate_win32_job(h_job)
            except Exception as exc:
                logger.debug(f"[PersistentKernel] Win32 Job attachment skipped: {exc}")
        self._is_alive = True

        def _drain_stderr():
            try:
                while self.proc and self.proc.stderr:
                    chunk = self.proc.stderr.read(4096)
                    if not chunk:
                        break
            except Exception as exc:
                logger.debug("Persistent session stderr drain stopped: %s", exc)

        threading.Thread(target=_drain_stderr, daemon=True).start()
        logger.debug(f"[PersistentSessionKernel] Spawned runner PID {self.proc.pid} for session {self.session_id}")

    def execute(self, code_str: str, timeout_seconds: Optional[float] = None) -> Tuple[str, bool]:
        """
        Send code cell to persistent kernel, wait for framed sentinel response.
        Returns: (formatted_output, is_success)
        """
        is_safe, sec_err = validate_code_ast(code_str)
        if not is_safe:
            return f"Security Violation: {sec_err}", False

        timeout = timeout_seconds or self.timeout_seconds
        with self.lock:
            self._ensure_started()
            self.execution_count += 1

            req_payload = {"action": "run", "code": code_str}
            req_line = json.dumps(req_payload) + "\n"

            if not self.proc or not self.proc.stdin:
                return "Execution failed: Kernel process not initialized", False

            try:
                self.proc.stdin.write(req_line.encode("utf-8"))
                self.proc.stdin.flush()
            except (BrokenPipeError, OSError) as e:
                self.terminate()
                return f"Execution failed: Kernel process died before writing ({e})", False

            # Read framed response: <SENTINEL> <length>\n<json>
            try:
                response = self._read_framed_response(timeout=timeout)
            except TimeoutError:
                self.terminate()
                return f"Execution timed out after {timeout} seconds. Kernel was terminated to prevent hangs.", False
            except Exception as e:
                self.terminate()
                return f"Kernel communication error: {e}", False

            status = response.get("status", "error")
            stdout_txt = response.get("stdout", "")
            stderr_txt = response.get("stderr", "")
            traceback_txt = response.get("traceback", "")

            output_parts = []
            if stdout_txt:
                output_parts.append(stdout_txt)
            if stderr_txt:
                output_parts.append(f"[STDERR]:\n{stderr_txt}")
            if traceback_txt and status != "ok":
                output_parts.append(f"[TRACEBACK]:\n{traceback_txt}")

            full_output = redact_sensitive_text("\n".join(output_parts).strip())
            if not full_output:
                full_output = "[Execution succeeded with no output]"

            # Spilling / truncation safety
            truncated_output, _ = truncate_and_spill_output(full_output, tool_name=f"ptc_{self.session_id}")
            return truncated_output, (status == "ok")

    def reset(self) -> Tuple[str, bool]:
        """Reset globals inside kernel without killing subprocess."""
        with self.lock:
            if not self.proc or not self.proc.stdin or self.proc.poll() is not None:
                return "Kernel was not running. Resetting.", True

            req_payload = {"action": "reset"}
            try:
                self.proc.stdin.write((json.dumps(req_payload) + "\n").encode("utf-8"))
                self.proc.stdin.flush()
                res = self._read_framed_response(timeout=5.0)
                return res.get("stdout", "Kernel reset"), True
            except Exception as e:
                self.terminate()
                return f"Reset failed, killed kernel: {e}", False

    def _read_framed_response(self, timeout: float) -> Dict[str, Any]:
        """Read sentinel frame from stdout within timeout."""
        import queue
        import threading

        if not self.proc or not self.proc.stdout:
            raise RuntimeError("Kernel process stdout not available.")
        proc_stdout = self.proc.stdout

        result_queue: queue.Queue[Tuple[bool, Any]] = queue.Queue()

        def _reader() -> None:
            line_buf = bytearray()
            try:
                while True:
                    char = proc_stdout.read(1)
                    if not char:
                        result_queue.put((False, RuntimeError("Kernel process exited prematurely.")))
                        return
                    if char == b"\n":
                        line = line_buf.decode("utf-8", errors="replace").strip()
                        if line.startswith(self.sentinel):
                            parts = line.split(" ", 1)
                            if len(parts) == 2 and parts[1].isdigit():
                                length = int(parts[1])
                                json_bytes = proc_stdout.read(length)
                                result_queue.put((True, json.loads(json_bytes.decode("utf-8"))))
                                return
                        line_buf.clear()
                    else:
                        line_buf.extend(char)
            except Exception as e:
                result_queue.put((False, e))

        t = threading.Thread(target=_reader, daemon=True)
        t.start()

        try:
            success, res = result_queue.get(timeout=timeout)
            if success:
                return res
            raise res
        except queue.Empty as exc:
            raise TimeoutError("Kernel response wait timeout") from exc

    def terminate(self) -> None:
        """Kill the kernel subprocess and clean up temporary directory."""
        if self.proc:
            try:
                if self.proc.stdin:
                    try:
                        self.proc.stdin.close()
                    except Exception as exc:
                        logger.debug("Persistent session stdin close skipped: %s", exc)
                self.proc.kill()
                self.proc.wait(timeout=2.0)
            except Exception as exc:
                logger.debug("Persistent session process kill/wait skipped: %s", exc)
            # Close stdout/stderr after the child exits so _drain_stderr never deadlocks on BufferedReader lock.
            if self.proc.stdout:
                try:
                    self.proc.stdout.close()
                except Exception as exc:
                    logger.debug("Persistent session stdout close skipped: %s", exc)
            if self.proc.stderr:
                try:
                    self.proc.stderr.close()
                except Exception as exc:
                    logger.debug("Persistent session stderr close skipped: %s", exc)
            self.proc = None
        if hasattr(self, "_h_job") and self._h_job is not None:
            try:
                from monika.core.container import resolve_port
                from monika.domain.ports.tool_runtime_port import ToolRuntimePort

                resolve_port("tool_runtime_port", ToolRuntimePort).terminate_win32_job(self._h_job)
            except Exception as exc:
                logger.debug("Persistent session Win32 job termination skipped: %s", exc)
            self._h_job = None
        if hasattr(self, "_death_w_fd") and self._death_w_fd is not None:
            try:
                os.close(self._death_w_fd)
            except Exception as exc:
                logger.debug("Persistent session death pipe close skipped: %s", exc)
            self._death_w_fd = None
        self._is_alive = False

        if self._temp_dir:
            try:
                self._temp_dir.cleanup()
            except Exception as exc:
                logger.debug("Persistent session tempdir cleanup skipped: %s", exc)
            self._temp_dir = None
