"""
Sandboxed Subprocess Code Execution Runner.
Executes quantitative analysis code inside an isolated Python subprocess
with strict AST module allowlisting, runtime audit-hook containment, restricted
builtins, sanitized environment variables, and sensitive output redaction.
"""

from __future__ import annotations

import ast
import logging
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Dict, FrozenSet, List, Optional, Tuple

from monika.application.analysis.tools.kernel.env_sanitizer import get_sanitized_environment
from monika.application.analysis.tools.kernel.output_spiller import truncate_and_spill_output
from monika.core.security.log_redactor import redact_sensitive_text

logger = logging.getLogger("TradingAgent.Tools.SandboxRunner")

DEFAULT_TIMEOUT_SECONDS: float = 30.0
MAX_OUTPUT_CHARS: int = 50_000

FORBIDDEN_MODULES: FrozenSet[str] = frozenset(
    {
        "ctypes",
        "importlib",
        "multiprocessing",
        "os",
        "pty",
        "shutil",
        "signal",
        "socket",
        "subprocess",
        "sys",
        "threading",
        "webbrowser",
        "winreg",
        "_winapi",
        "metatrader5",
        "mt5linux",
        "execution",
        "requests",
        "urllib",
        "httpx",
        "aiohttp",
        "pathlib",
    }
)

ALLOWED_SANDBOX_MODULES: FrozenSet[str] = frozenset(
    {
        "math",
        "cmath",
        "statistics",
        "decimal",
        "fractions",
        "random",
        "itertools",
        "functools",
        "collections",
        "operator",
        "time",
        "datetime",
        "zoneinfo",
        "calendar",
        "json",
        "csv",
        "re",
        "string",
        "typing",
        "dataclasses",
        "enum",
        "copy",
        "bisect",
        "heapq",
        "array",
        "numbers",
        "numpy",
        "np",
        "pandas",
        "pd",
        "scipy",
        "matplotlib",
        "monika_tools",
    }
)

HEAVY_OPTIONAL_MODULES: Tuple[str, ...] = ("numpy", "pandas", "scipy", "matplotlib")

FORBIDDEN_CALLS: FrozenSet[str] = frozenset(
    {
        "compile",
        "eval",
        "exec",
        "__import__",
        "open",
        "getattr",
        "setattr",
        "delattr",
        "globals",
        "locals",
        "vars",
        "breakpoint",
        "input",
    }
)

DANGEROUS_ATTRIBUTES: FrozenSet[str] = frozenset(
    {
        "system",
        "popen",
        "spawn",
        "order_send",
        "place_order",
        "close_position",
        "__subclasses__",
        "__builtins__",
        "__base__",
        "__bases__",
        "__mro__",
        "__class__",
        "__code__",
        "__closure__",
        "__globals__",
        "__dict__",
        "__getattribute__",
        "gi_frame",
        "gi_code",
        "cr_frame",
        "cr_code",
        "ag_frame",
        "ag_code",
        "f_globals",
        "f_locals",
        "f_back",
        "f_builtins",
        "tb_frame",
        "format",
        "format_map",
        "eval",
        "query",
        "read_csv",
        "read_parquet",
        "read_pickle",
        "read_json",
        "read_excel",
        "read_hdf",
        "read_feather",
        "read_sql",
        "read_table",
        "read_fwf",
        "read_xml",
        "to_csv",
        "to_parquet",
        "to_pickle",
        "to_json",
        "to_excel",
        "to_hdf",
        "to_feather",
        "to_sql",
        "fromfile",
        "tofile",
        "save",
        "savez",
        "savez_compressed",
        "load",
        "memmap",
        "loadtxt",
        "genfromtxt",
        "savetxt",
        "savefig",
        "imread",
        "imsave",
    }
)


def validate_code_ast(code: str) -> Tuple[bool, str]:
    """
    Statically inspect Python code via AST using strict module allowlisting,
    private/reflective attribute blocking, and unsafe builtin/C-IO call blocking.
    Returns: (is_safe, error_message)
    """
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return False, f"SyntaxError in code: {e}"

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                mod_root = alias.name.split(".")[0].lower()
                if mod_root in FORBIDDEN_MODULES:
                    return False, f"Security Violation: Import of restricted module '{mod_root}' is prohibited."
                if mod_root not in ALLOWED_SANDBOX_MODULES:
                    return False, f"Security Violation: Import of non-allowlisted module '{mod_root}' is prohibited."
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                mod_root = node.module.split(".")[0].lower()
                if mod_root in FORBIDDEN_MODULES:
                    return False, f"Security Violation: Import from restricted module '{mod_root}' is prohibited."
                if mod_root not in ALLOWED_SANDBOX_MODULES:
                    return (
                        False,
                        f"Security Violation: Import from non-allowlisted module '{mod_root}' is prohibited.",
                    )
            else:
                for alias in node.names:
                    imp_root = alias.name.split(".")[0].lower()
                    if imp_root in FORBIDDEN_MODULES or imp_root in {"io", "marshal", "pickle", "builtins"}:
                        return False, f"Security Violation: Import from restricted module '{imp_root}' is prohibited."
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_CALLS:
                return False, f"Security Violation: Invocation of built-in '{node.func.id}' is prohibited."
            if isinstance(node.func, ast.Attribute):
                attr = node.func.attr
                if attr in DANGEROUS_ATTRIBUTES or attr in FORBIDDEN_CALLS or attr.startswith("_"):
                    return (
                        False,
                        f"Security Violation: Invocation of dangerous attribute '{attr}' is prohibited.",
                    )
        elif isinstance(node, ast.Attribute):
            attr = node.attr
            if attr in DANGEROUS_ATTRIBUTES:
                return False, f"Security Violation: Access to reflective attribute '{attr}' is prohibited."
            if attr.startswith("_"):
                return False, f"Security Violation: Access to private attribute '{attr}' is prohibited."
        elif isinstance(node, ast.Name):
            if isinstance(node.ctx, ast.Load) and node.id in FORBIDDEN_CALLS:
                return False, f"Security Violation: Reference to built-in '{node.id}' is prohibited."
        elif isinstance(node, ast.Subscript):
            if isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
                if node.slice.value in DANGEROUS_ATTRIBUTES or node.slice.value in FORBIDDEN_CALLS:
                    return (
                        False,
                        f"Security Violation: Subscript access to restricted symbol '{node.slice.value}' is prohibited.",
                    )

    return True, ""


def _detect_preimport_modules(code: str) -> Tuple[str, ...]:
    """Return subset of heavy optional C-extension modules imported by *code*."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return ()
    found: List[str] = []
    seen = set()
    for node in ast.walk(tree):
        candidates: List[str] = []
        if isinstance(node, ast.Import):
            candidates = [a.name.split(".")[0].lower() for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            candidates = [node.module.split(".")[0].lower()]
        for mod in candidates:
            canonical = {"np": "numpy", "pd": "pandas"}.get(mod, mod)
            if canonical in HEAVY_OPTIONAL_MODULES and canonical not in seen:
                seen.add(canonical)
                found.append(canonical)
    return tuple(found)


def build_sandbox_runtime_bootstrap(
    *,
    sandbox_root: str,
    allowed_modules: FrozenSet[str] = ALLOWED_SANDBOX_MODULES,
    allowed_rpc_port: Optional[int] = None,
    preimport_modules: Tuple[str, ...] = (),
) -> str:
    """
    Generate self-contained child-process runtime lockdown code defining `_SAFE_BUILTINS`
    and installing an exact-match CPython `sys.addaudithook` barrier.
    """
    allowed_tuple = tuple(sorted(allowed_modules))
    return f"""
def _monika_init_runtime_sandbox():
    import os as _os
    import sys as _sys
    import builtins as _bi

    _sandbox_root = _os.path.realpath({sandbox_root!r})
    _os.makedirs(_os.path.join(_sandbox_root, "artifacts", "scratch"), exist_ok=True)
    _py_lib_roots = tuple(_os.path.realpath(p) for p in (_sys.prefix, _sys.base_prefix, _sys.exec_prefix) if p)
    _allowed_mods = frozenset({allowed_tuple!r})
    _allowed_rpc_port = {allowed_rpc_port!r}

    # Pre-import safe modules and requested C extensions BEFORE installing audit hook
    _base_preimports = ("math", "cmath", "statistics", "decimal", "fractions", "random", "itertools",
                        "functools", "collections", "operator", "time", "datetime", "calendar",
                        "json", "csv", "re", "string", "typing", "dataclasses", "enum",
                        "copy", "bisect", "heapq", "array", "numbers")
    for _mod_name in _base_preimports + {tuple(preimport_modules)!r}:
        try:
            __import__(_mod_name)
        except Exception:
            pass

    # Scrub sensitive environment keys in child process after startup handshake
    for _k in list(_os.environ):
        _ku = _k.upper()
        if any(s in _ku for s in ("KEY", "SECRET", "TOKEN", "PASS", "DSN", "DATABASE", "CREDENTIAL", "MT5", "PROXY", "COOKIE", "AUTH")):
            _os.environ.pop(_k, None)

    _real_import = _bi.__import__

    def _safe_import(name, globals=None, locals=None, fromlist=(), level=0):
        mod_root = (name or "").split(".")[0].lower()
        if level == 0 and mod_root not in _allowed_mods:
            raise ImportError(f"Sandbox import denied: '{{mod_root}}'")
        return _real_import(name, globals, locals, fromlist, level)

    def _norm(p):
        return _os.path.normcase(_os.path.realpath(p))

    _norm_sandbox = _norm(_sandbox_root)
    _norm_libs = tuple(_norm(r) for r in _py_lib_roots)

    def _within(p_str, root_norm):
        try:
            cand = _norm(p_str)
        except Exception:
            return False
        return cand == root_norm or cand.startswith(root_norm + _os.sep)

    def _is_bad_path(raw_path):
        if isinstance(raw_path, bytes):
            raw_path = raw_path.decode("utf-8", errors="ignore")
        s = str(raw_path).strip()
        sl = s.lower()
        if sl.startswith(("\\\\\\\\?\\\\", "\\\\\\\\.\\\\", "\\\\??\\\\", "file://", "smb://", "\\\\\\\\")):
            return True
        tail = s[2:] if len(s) >= 2 and s[1] == ":" else s
        if ":" in tail:
            return True
        base = _os.path.basename(sl)
        if base.startswith(".env") and base != ".env.example":
            return True
        if base.startswith(("settings.yaml", "settings.yml")) or base.endswith((".key", ".pem")):
            return True
        if base in (".git-credentials", ".netrc", ".pgpass", "vault.enc", "vault.key"):
            return True
        if "credentials" in base and base.endswith(".json"):
            return True
        return False

    _blocked_exact = frozenset({{"sys._getframe", "subprocess.Popen"}})
    _blocked_prefixes = (
        "os.system", "os.spawn", "os.fork", "os.exec", "os.posix_spawn",
        "os.putenv", "os.unsetenv", "os.chown", "os.chmod", "os.link", "os.symlink",
        "os.remove", "os.unlink", "os.rmdir", "os.rename", "os.replace",
        "shutil.", "ctypes.", "winreg.", "msvcrt.", "webbrowser.",
        "sys.settrace", "sys.setprofile", "sys.addaudithook", "urllib.", "http.client.",
    )

    def _audit_hook(event, args):
        if event in _blocked_exact or event.startswith(_blocked_prefixes):
            raise PermissionError(f"Sandbox audit hook blocked event: {{event}}")
        if event == "os.mkdir":
            target = args[0] if args else ""
            if _is_bad_path(target) or not _within(str(target), _norm_sandbox):
                raise PermissionError("Sandbox audit hook blocked os.mkdir outside sandbox")
            return
        if event in ("os.scandir", "os.listdir"):
            target = args[0] if args and args[0] else _sandbox_root
            if not (_within(str(target), _norm_sandbox) or any(_within(str(target), lr) for lr in _norm_libs)):
                raise PermissionError(f"Sandbox audit hook blocked directory listing: {{event}}")
            return
        if event.startswith("socket."):
            if _allowed_rpc_port is None:
                raise PermissionError(f"Sandbox audit hook blocked network event: {{event}}")
            if event == "socket.__new__":
                return
            if event == "socket.getaddrinfo" and len(args) >= 2:
                host, port = args[0], args[1]
                host_s = host.decode("ascii", errors="ignore") if isinstance(host, bytes) else str(host)
                if host_s in ("127.0.0.1", "localhost") and str(port) == str(_allowed_rpc_port):
                    return
            if event == "socket.connect" and len(args) >= 2 and isinstance(args[1], tuple) and len(args[1]) >= 2:
                addr = args[1]
                addr_h = addr[0].decode("ascii", errors="ignore") if isinstance(addr[0], bytes) else str(addr[0])
                if addr_h in ("127.0.0.1", "localhost") and int(addr[1]) == int(_allowed_rpc_port):
                    return
            raise PermissionError(f"Sandbox audit hook blocked socket event: {{event}}")
        if event == "open":
            path_or_fd = args[0] if args else None
            mode = str(args[1] if len(args) > 1 and args[1] else "r")
            if isinstance(path_or_fd, int):
                raise PermissionError("Sandbox audit hook blocked raw fd open()")
            if _is_bad_path(path_or_fd):
                raise PermissionError("Sandbox audit hook blocked restricted/secret path")
            p_str = str(path_or_fd)
            is_write = any(c in mode for c in ("w", "a", "x", "+"))
            if is_write:
                if not _within(p_str, _norm_sandbox):
                    raise PermissionError("Sandbox audit hook blocked file write outside sandbox")
            else:
                if not (_within(p_str, _norm_sandbox) or any(_within(p_str, lr) for lr in _norm_libs)):
                    raise PermissionError("Sandbox audit hook blocked file read outside sandbox")

    _safe_builtin_names = (
        "abs", "all", "any", "ascii", "bin", "bool", "bytearray", "bytes",
        "callable", "chr", "classmethod", "complex", "dict", "dir", "divmod",
        "enumerate", "filter", "float", "frozenset", "hash", "hex", "id",
        "int", "isinstance", "issubclass", "iter", "len", "list", "map", "max",
        "min", "next", "object", "oct", "ord", "pow", "print", "property",
        "range", "repr", "reversed", "round", "set", "slice", "sorted",
        "staticmethod", "str", "sum", "super", "tuple", "type", "zip",
        "__build_class__",
        "ArithmeticError", "AssertionError", "AttributeError", "BaseException",
        "BufferError", "BytesWarning", "DeprecationWarning", "EOFError",
        "Exception", "FileExistsError", "FileNotFoundError", "FloatingPointError",
        "FutureWarning", "GeneratorExit", "ImportError", "IndentationError",
        "IndexError", "InterruptedError", "IsADirectoryError", "KeyError",
        "KeyboardInterrupt", "LookupError", "MemoryError", "ModuleNotFoundError",
        "NameError", "NotADirectoryError", "NotImplemented", "NotImplementedError",
        "OSError", "OverflowError", "PendingDeprecationWarning", "PermissionError",
        "ProcessLookupError", "RecursionError", "ReferenceError", "RuntimeError",
        "RuntimeWarning", "StopAsyncIteration", "StopIteration", "SyntaxError",
        "SyntaxWarning", "SystemError", "TabError", "TimeoutError", "TypeError",
        "UnboundLocalError", "UnicodeDecodeError", "UnicodeEncodeError",
        "UnicodeError", "UnicodeTranslateError", "UnicodeWarning", "UserWarning",
        "ValueError", "Warning", "ZeroDivisionError", "True", "False", "None",
    )
    _sb = {{}}
    for _bn in _safe_builtin_names:
        if hasattr(_bi, _bn):
            _sb[_bn] = getattr(_bi, _bn)
    _sb["__import__"] = _safe_import

    _sys.addaudithook(_audit_hook)
    return _sb

_SAFE_BUILTINS = _monika_init_runtime_sandbox()
del _monika_init_runtime_sandbox
"""


class SandboxedKernel:
    """
    Subprocess sandbox runner ensuring that untrusted or generated Python code
    cannot access host memory, credentials, broker sockets, or the outer filesystem.
    """

    def __init__(self, session_id: str = "default", timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS):
        self.session_id = session_id
        self.timeout_seconds = timeout_seconds
        self.execution_count: int = 0

    def execute(
        self,
        code_str: str,
        timeout_seconds: Optional[float] = None,
        custom_env: Optional[Dict[str, str]] = None,
    ) -> Tuple[str, bool]:
        """
        Execute Python script string cleanly inside an isolated subprocess.
        Returns: (formatted_output, is_success)
        """
        self.execution_count += 1
        timeout = timeout_seconds if timeout_seconds is not None else self.timeout_seconds

        # 1. AST Static Security Check
        is_safe, sec_error = validate_code_ast(code_str)
        if not is_safe:
            logger.warning(f"[SandboxRunner] Blocked dangerous code in session '{self.session_id}': {sec_error}")
            return f"[SANDBOX ERROR]: {sec_error}", False

        # 2. Prepare sanitized environment (stripped of API keys, DB DSNs, MT5 credentials)
        clean_env = get_sanitized_environment(custom_env)
        preimports = _detect_preimport_modules(code_str)

        # 3. Write code with runtime sandbox lockdown to a temporary runner script
        temp_file: Optional[Path] = None
        sandbox_dir: Optional[Path] = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                suffix=".py",
                encoding="utf-8",
                delete=False,
            ) as tmp:
                temp_file = Path(tmp.name)
                sandbox_dir = Path(tempfile.mkdtemp(prefix=f"monika_sb_{self.session_id}_"))
                bootstrap = build_sandbox_runtime_bootstrap(
                    sandbox_root=str(sandbox_dir),
                    preimport_modules=preimports,
                )
                wrapped = (
                    f"{bootstrap}\n"
                    f"_monika_user_code = {code_str!r}\n"
                    "_monika_ns = {'__name__': '__main__', '__builtins__': _SAFE_BUILTINS}\n"
                    "exec(compile(_monika_user_code, '<sandbox_cell>', 'exec'), _monika_ns)\n"
                )
                tmp.write(wrapped)

            # 4. Execute in subprocess using isolated Python interpreter
            cmd = [sys.executable, "-I", str(temp_file)]
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout,
                env=clean_env,
                cwd=str(sandbox_dir),
            )

            stdout = proc.stdout or ""
            stderr = proc.stderr or ""
            is_success = proc.returncode == 0

            output = stdout
            if stderr:
                output += f"\n[STDERR]:\n{stderr}" if output else stderr

            if not output and is_success:
                output = "[Execution succeeded with no stdout/stderr]"

            # 5. Secret redaction + output truncation / spillover
            redacted_output = redact_sensitive_text(output)
            processed_output, _ = truncate_and_spill_output(
                redacted_output,
                tool_name=f"sandbox_{self.session_id}",
            )
            return processed_output, is_success

        except subprocess.TimeoutExpired:
            logger.warning(
                f"[SandboxRunner] Subprocess execution timed out after {timeout}s in session '{self.session_id}'"
            )
            return f"[SANDBOX TIMEOUT]: Execution exceeded deadline of {timeout}s.", False
        except Exception as e:
            logger.error(f"[SandboxRunner] Subprocess execution failed: {e}", exc_info=True)
            return f"[SANDBOX ERROR]: {redact_sensitive_text(str(e))}", False
        finally:
            if temp_file and temp_file.exists():
                try:
                    temp_file.unlink()
                except Exception as exc:
                    logger.debug("Sandbox temp file cleanup skipped for %s: %s", temp_file, exc)
            if sandbox_dir is not None:
                shutil.rmtree(sandbox_dir, ignore_errors=True)
