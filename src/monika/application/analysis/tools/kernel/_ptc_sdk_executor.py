# ==============================================================================
# File: analysis/tools/kernel/_ptc_sdk_executor.py
# ==============================================================================

"""
Programmatic Tool Calling (PTC) SDK stub generator, client stub generator,
AST security validator, and subprocess PTCExecutor.
"""

from __future__ import annotations

import ast
import asyncio
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import TYPE_CHECKING, Any, Dict, FrozenSet, List, Optional, Set

if TYPE_CHECKING:
    from monika.application.analysis.tools.kernel.code_execution_rpc import CodeExecutionRpcServer

logger = logging.getLogger("TradingAgent.Tools.CodeExecutionRpc")

_INSPECT_FUNCTION_CODE = '''def inspect(*values: Any, max_depth: int = 2, max_items: int = 20, max_chars: int = 1000) -> str:
    """
    Compact, depth-limited value inspector for programmatic tool calling.
    Safely summarizes nested structures without overflowing terminal or context buffers.
    """
    def _summarize(val: Any, depth: int) -> str:
        if depth > max_depth:
            return f"<{type(val).__name__} ...>"
        if isinstance(val, (int, float, bool, type(None))):
            return repr(val)
        if isinstance(val, (str, bytes)):
            s = repr(val)
            if len(s) > 120:
                return s[:115] + "...'"
            return s
        if isinstance(val, list):
            if not val:
                return "[]"
            items = [_summarize(x, depth + 1) for x in val[:max_items]]
            more = f", ... +{len(val) - max_items} more" if len(val) > max_items else ""
            return f"[{', '.join(items)}{more}] (len={len(val)})"
        if isinstance(val, dict):
            if not val:
                return "{}"
            entries = []
            for i, (k, v) in enumerate(val.items()):
                if i >= max_items:
                    entries.append(f"... +{len(val) - max_items} more keys")
                    break
                entries.append(f"{repr(k)}: {_summarize(v, depth + 1)}")
            return "{" + ", ".join(entries) + f"}} (keys={len(val)})"
        if isinstance(val, (set, tuple)):
            prefix, suffix = ("set([", "])") if isinstance(val, set) else ("(", ")")
            val_l = list(val)
            items = [_summarize(x, depth + 1) for x in val_l[:max_items]]
            more = f", ... +{len(val_l) - max_items} more" if len(val_l) > max_items else ""
            return f"{prefix}{', '.join(items)}{more}{suffix} (len={len(val)})"
        return f"<{type(val).__name__} {str(val)[:80]}>"

    formatted = []
    for v in values:
        s = _summarize(v, depth=0)
        if len(s) > max_chars:
            s = s[: max_chars - 20] + f"... [truncated at {max_chars} chars]"
        formatted.append(s)
    out = " ".join(formatted)
    print(out)
    return out'''


def generate_monika_tools_client_code(
    port: int,
    token: str,
    allowed_tools: Set[str] | FrozenSet[str],
    tool_schemas: Optional[List[Dict[str, Any]]] = None,
) -> str:
    """
    Generate client stub script to be injected into the execution sandbox environment.
    Provides persistent connection loopback RPC, dynamic tool stubs, and inspect() utility.
    """
    tools_list_repr = repr(list(sorted(allowed_tools)))

    schema_map: Dict[str, Dict[str, Any]] = {}
    if tool_schemas:
        for sch in tool_schemas:
            fn_data = sch.get("function", sch)
            name = fn_data.get("name")
            if name:
                schema_map[name] = fn_data

    try:
        from monika.application.analysis.tools.unified_registry import unified_tool_registry

        for t_name in allowed_tools:
            if t_name not in schema_map:
                entry = unified_tool_registry.get_tool(t_name)
                if entry:
                    schema_map[t_name] = {
                        "name": t_name,
                        "description": entry.description,
                        "parameters": entry.get_parameters_schema(),
                    }
    except Exception as exc:
        logger.debug("PTC SDK tool schema collection skipped: %s", exc)

    type_mapping = {
        "string": "str",
        "integer": "int",
        "number": "float",
        "boolean": "bool",
        "array": "list",
        "object": "dict",
    }

    stub_functions: List[str] = []
    for tool_name in sorted(allowed_tools):
        fn_data = schema_map.get(tool_name, {})
        description = fn_data.get("description", "").strip()
        first_line_desc = (
            description.splitlines()[0].replace('"', '\\"')
            if description
            else f"Invoke '{tool_name}' via loopback RPC."
        )
        params = fn_data.get("parameters", {})
        properties = params.get("properties", {})
        required = set(params.get("required", []))

        if tool_name == "calculate_position_size":
            stub = f'''def calculate_position_size(symbol: str, entry_price: float = 0.0, stop_loss: float = 0.0, risk_pct: float = 1.0, **kwargs) -> str:
    """{first_line_desc}"""
    return call_tool("calculate_position_size", symbol=symbol, entry_price=entry_price, stop_loss=stop_loss, risk_pct=risk_pct, **kwargs)'''
        elif tool_name == "get_market_quote":
            stub = f'''def get_market_quote(symbol: str, **kwargs) -> str:
    """{first_line_desc}"""
    return call_tool("get_market_quote", symbol=symbol, **kwargs)'''
        elif tool_name == "search_historical_memories":
            stub = f'''def search_historical_memories(query: str, top_k: int = 5, **kwargs) -> str:
    """{first_line_desc}"""
    return call_tool("search_historical_memories", query=query, top_k=top_k, **kwargs)'''
        elif tool_name == "read_database_records":
            stub = f'''def read_database_records(table_name: str, limit: int = 50, **kwargs) -> str:
    """{first_line_desc}"""
    return call_tool("read_database_records", table_name=table_name, limit=limit, **kwargs)'''
        elif properties:
            req_params: List[str] = []
            opt_params: List[str] = []
            for p_name, p_def in properties.items():
                if not str(p_name).isidentifier():
                    continue
                raw_type = p_def.get("type", "") if isinstance(p_def, dict) else ""
                if isinstance(raw_type, list):
                    non_null = [t for t in raw_type if t != "null"]
                    raw_type = non_null[0] if non_null else "any"
                py_t = type_mapping.get(str(raw_type), "Any")
                if p_name in required:
                    req_params.append(f"{p_name}: {py_t}")
                else:
                    opt_params.append(f"{p_name}: {py_t} = None")
            all_sig_params = req_params + opt_params + ["**kwargs"]
            sig_str = ", ".join(all_sig_params)
            stub = f'''def {tool_name}({sig_str}) -> str:
    """{first_line_desc}"""
    _k = {{k: v for k, v in locals().items() if k not in ('kwargs', '_k') and v is not None}}
    _k.update(kwargs)
    return call_tool("{tool_name}", **_k)'''
        else:
            stub = f'''def {tool_name}(**kwargs) -> str:
    """{first_line_desc}"""
    return call_tool("{tool_name}", **kwargs)'''
        stub_functions.append(stub)

    stubs_code = "\n\n".join(stub_functions)

    return f'''# Auto-generated Monika Programmatic Tool Calling (PTC) Client
import json
import socket
from typing import Any, Dict, List, Optional

_RPC_HOST = "127.0.0.1"
_RPC_PORT = {port}
_RPC_TOKEN = "{token}"
_ALLOWED_TOOLS = set({tools_list_repr})
_SESSION_SOCKET: Optional[socket.socket] = None

def _get_socket() -> socket.socket:
    global _SESSION_SOCKET
    if _SESSION_SOCKET is not None:
        return _SESSION_SOCKET
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(60.0)
    sock.connect((_RPC_HOST, _RPC_PORT))
    _SESSION_SOCKET = sock
    return _SESSION_SOCKET

def close_session() -> None:
    """Close the active persistent RPC socket connection if open."""
    global _SESSION_SOCKET
    if _SESSION_SOCKET is not None:
        try:
            _SESSION_SOCKET.close()
        except Exception:
            pass
        _SESSION_SOCKET = None

def call_tool(tool_name: str, **kwargs) -> str:
    """Invoke a registered Monika tool directly via loopback RPC with persistent connection."""
    if tool_name not in _ALLOWED_TOOLS:
        raise ValueError(f"Tool '{{tool_name}}' is not allowed in sandbox. Allowed: {{sorted(_ALLOWED_TOOLS)}}")

    payload = {{
        "token": _RPC_TOKEN,
        "tool": tool_name,
        "args": kwargs,
    }}
    req_bytes = (json.dumps(payload) + "\\n").encode("utf-8")

    global _SESSION_SOCKET
    for attempt in range(2):
        try:
            s = _get_socket()
            s.sendall(req_bytes)

            response_buf = bytearray()
            while True:
                chunk = s.recv(65536)
                if not chunk:
                    raise ConnectionResetError("Connection closed by RPC server")
                response_buf.extend(chunk)
                if b"\\n" in chunk:
                    break
            res_str = response_buf.decode("utf-8").strip()
            try:
                parsed = json.loads(res_str)
                if isinstance(parsed, dict) and "error" in parsed:
                    return f"Error: {{parsed['error']}}"
                return res_str
            except Exception:
                return res_str
        except (ConnectionResetError, BrokenPipeError, OSError):
            close_session()
            if attempt == 1:
                raise
    return ""

{_INSPECT_FUNCTION_CODE}

# Export helper functions for allowed tools
{stubs_code}
'''


def render_tools_sdk_py(tool_schemas: List[Dict[str, Any]]) -> str:
    """
    Generate clean Python TypedDict and Tools(Protocol) type stub documentation
    from tool JSON schemas for read-only/analysis tools.
    """
    lines: List[str] = [
        '"""',
        "Auto-generated Monika Tools SDK type definitions.",
        "Provides TypedDict argument interfaces and Protocol method signatures.",
        '"""',
        "",
        "from __future__ import annotations",
        "",
        "from typing import Any, Dict, List, Optional, Protocol, TypedDict",
        "",
    ]

    type_mapping = {
        "string": "str",
        "integer": "int",
        "number": "float",
        "boolean": "bool",
        "array": "List[Any]",
        "object": "Dict[str, Any]",
    }

    protocol_methods: List[str] = []

    for tool in tool_schemas:
        fn_data = tool.get("function", tool)
        name = fn_data.get("name", "")
        if not name:
            continue
        description = fn_data.get("description", "")
        params = fn_data.get("parameters", {})
        properties = params.get("properties", {})
        required = set(params.get("required", []))

        pascal_name = "".join(part.capitalize() for part in name.split("_"))
        typed_dict_name = f"{pascal_name}Args"

        lines.append(f"class {typed_dict_name}(TypedDict, total=False):")
        if description:
            first_line = description.strip().splitlines()[0]
            lines.append(f'    """{first_line}"""')

        if not properties:
            lines.append("    pass")
        else:
            for prop_name, prop_def in properties.items():
                p_type_raw = prop_def.get("type", "any")
                py_type = type_mapping.get(p_type_raw, "Any")
                if prop_name not in required:
                    py_type = f"Optional[{py_type}]"
                p_desc = prop_def.get("description", "")
                comment = f"  # {p_desc}" if p_desc else ""
                lines.append(f"    {prop_name}: {py_type}{comment}")

        lines.append("")

        param_sigs = ["self"]
        for prop_name, prop_def in properties.items():
            p_type_raw = prop_def.get("type", "any")
            py_type = type_mapping.get(p_type_raw, "Any")
            if prop_name not in required:
                param_sigs.append(f"{prop_name}: Optional[{py_type}] = None")
            else:
                param_sigs.append(f"{prop_name}: {py_type}")
        param_sigs.append("**kwargs: Any")

        method_doc = f'        """{description.strip()}"""' if description else '        """Execute tool."""'
        sig_str = ", ".join(param_sigs)
        protocol_methods.append(f"    def {name}({sig_str}) -> str:")
        protocol_methods.append(method_doc)
        protocol_methods.append("        ...")
        protocol_methods.append("")

    lines.append("class Tools(Protocol):")
    lines.append('    """Protocol defining available Monika analysis and research tools."""')
    lines.append("")
    if not protocol_methods:
        lines.append("    pass")
    else:
        lines.extend(protocol_methods)

    return "\n".join(lines) + "\n"


_BLOCKED_PTC_MODULES = frozenset(
    {
        "os",
        "subprocess",
        "sys",
        "socket",
        "http",
        "urllib",
        "requests",
        "aiohttp",
        "httpx",
        "ctypes",
        "importlib",
        "shutil",
        "pathlib",
        "MetaTrader5",
        "mt5",
        "execution",
        "builtins",
        "pickle",
        "shelve",
        "signal",
        "multiprocessing",
        "threading",
    }
)
_BLOCKED_PTC_CALLS = frozenset(
    {
        "eval",
        "exec",
        "compile",
        "__import__",
        "open",
        "system",
        "popen",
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
_BLOCKED_PTC_ATTRS = frozenset(
    {
        "__class__",
        "__subclasses__",
        "__bases__",
        "__mro__",
        "__globals__",
        "__builtins__",
        "__code__",
        "__closure__",
        "system",
        "popen",
    }
)


class PTCExecutor:
    """Canonical PTC 2.0 executor backed by AST safety validation, CodeExecutionRpcServer, and `-I -B` subprocess."""

    def __init__(self, tool_executor: Any = None, settings: Optional[Dict[str, Any]] = None) -> None:
        self.tool_executor = tool_executor
        self.settings = settings or {}

    @staticmethod
    def _validate_code_ast(code: str) -> tuple[bool, str]:
        from monika.application.analysis.tools.kernel.sandbox_runner import (
            ALLOWED_SANDBOX_MODULES,
            DANGEROUS_ATTRIBUTES,
        )

        try:
            tree = ast.parse(code)
        except SyntaxError as exc:
            return False, f"SyntaxError in PTC code: {exc.msg}"

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root_mod = alias.name.split(".")[0]
                    root_low = root_mod.lower()
                    if root_mod in _BLOCKED_PTC_MODULES or "execution" in alias.name or "mt5" in alias.name.lower():
                        return (
                            False,
                            f"SecurityViolation: Blocked restricted module '{root_low}' in PTC sandbox",
                        )
                    if root_low not in ALLOWED_SANDBOX_MODULES:
                        return (
                            False,
                            f"SecurityViolation: Blocked non-allowlisted module '{root_low}' in PTC sandbox",
                        )
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                root_mod = mod.split(".")[0]
                root_low = root_mod.lower()
                if root_mod in _BLOCKED_PTC_MODULES or "execution" in mod or "mt5" in mod.lower():
                    return False, f"SecurityViolation: Blocked restricted module '{root_low}' in PTC sandbox"
                if mod and root_low not in ALLOWED_SANDBOX_MODULES:
                    return False, f"SecurityViolation: Blocked non-allowlisted module '{root_low}' in PTC sandbox"
                if not mod:
                    for alias in node.names:
                        imp_root = alias.name.split(".")[0]
                        imp_low = imp_root.lower()
                        if imp_root in _BLOCKED_PTC_MODULES or "execution" in alias.name or "mt5" in alias.name.lower():
                            return (
                                False,
                                f"SecurityViolation: Blocked restricted module '{imp_low}' in PTC sandbox",
                            )
                        if imp_low not in ALLOWED_SANDBOX_MODULES:
                            return (
                                False,
                                f"SecurityViolation: Blocked non-allowlisted module '{imp_low}' in PTC sandbox",
                            )
            elif isinstance(node, ast.Attribute):
                if node.attr.startswith("_") or node.attr in _BLOCKED_PTC_ATTRS or node.attr in DANGEROUS_ATTRIBUTES:
                    return False, f"SecurityViolation: Blocked dangerous attribute '{node.attr}' in PTC sandbox"
            elif isinstance(node, ast.Name):
                if node.id.startswith("_") or node.id in _BLOCKED_PTC_CALLS:
                    return False, f"SecurityViolation: Blocked restricted identifier '{node.id}' in PTC sandbox"
            elif isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name) and (
                    node.func.id in _BLOCKED_PTC_CALLS or node.func.id.startswith("_")
                ):
                    return False, f"SecurityViolation: Blocked builtin call '{node.func.id}' in PTC sandbox"
                if isinstance(node.func, ast.Attribute) and (
                    node.func.attr in _BLOCKED_PTC_CALLS
                    or node.func.attr in DANGEROUS_ATTRIBUTES
                    or node.func.attr.startswith("_")
                ):
                    return False, f"SecurityViolation: Blocked dangerous attribute '{node.func.attr}' in PTC sandbox"
        return True, ""

    async def _start_tool_rpc_server(
        self, allowed_tools: Optional[List[str]] = None
    ) -> tuple[CodeExecutionRpcServer, int]:
        """Start a loopback CodeExecutionRpcServer bound to this executor."""
        import monika.application.analysis.tools.kernel.code_execution_rpc as _rpc_mod

        parent_loop = asyncio.get_running_loop()

        def _sync_dispatch(tool_name: str, tool_args: Dict[str, Any]) -> str:
            if allowed_tools is not None and tool_name not in allowed_tools:
                return json.dumps({"error": f"Tool '{tool_name}' is not in allowed_tools for this PTC call."})
            if self.tool_executor is None:
                return json.dumps({"error": "No tool_executor configured."})
            res = self.tool_executor.execute(tool_name, tool_args)
            if asyncio.iscoroutine(res):
                fut = asyncio.run_coroutine_threadsafe(res, parent_loop)
                res = fut.result(timeout=30.0)
            return res if isinstance(res, str) else json.dumps(res, default=str)

        rpc_server = _rpc_mod.CodeExecutionRpcServer(
            allowed_tools=frozenset(allowed_tools) if allowed_tools is not None else None,
            dispatch_fn=_sync_dispatch,
            loop=parent_loop,
        )
        port = rpc_server.start()
        return rpc_server, port

    async def execute(self, code: str, allowed_tools: Optional[List[str]] = None) -> Dict[str, Any]:
        import shutil
        from monika.application.analysis.tools.kernel.sandbox_runner import (
            _detect_preimport_modules,
            build_sandbox_runtime_bootstrap,
        )
        from monika.core.security.env_sanitizer import get_sanitized_environment
        from monika.core.security.log_redactor import redact_sensitive_text

        is_safe, err = self._validate_code_ast(code)
        if not is_safe:
            return {"status": "error", "error": err, "stdout": "", "stderr": err}

        rpc_server, port = await self._start_tool_rpc_server(allowed_tools=allowed_tools)
        ptc_sandbox_dir = Path(tempfile.mkdtemp(prefix="monika_ptc_root_"))
        try:
            bootstrap = build_sandbox_runtime_bootstrap(
                sandbox_root=str(ptc_sandbox_dir),
                allowed_rpc_port=port,
                preimport_modules=_detect_preimport_modules(code),
            )
            script_body = (
                "import json, math, statistics, datetime\n"
                "def _init_ptc_tools():\n"
                "    import os, socket, json as _j\n"
                "    _port = int(os.environ.pop('MONIKA_RPC_PORT'))\n"
                "    _token = os.environ.pop('MONIKA_RPC_TOKEN')\n"
                "    def _call(name, **kwargs):\n"
                "        payload = (_j.dumps({'token': _token, 'tool': name, 'args': kwargs}) + '\\n').encode('utf-8')\n"
                "        with socket.create_connection(('127.0.0.1', _port), timeout=30.0) as sock:\n"
                "            sock.sendall(payload)\n"
                "            buf = bytearray()\n"
                "            while True:\n"
                "                chunk = sock.recv(65536)\n"
                "                if not chunk:\n"
                "                    break\n"
                "                buf.extend(chunk)\n"
                "                if b'\\n' in chunk:\n"
                "                    break\n"
                "        raw = buf.decode('utf-8').strip()\n"
                "        try:\n"
                "            return _j.loads(raw)\n"
                "        except Exception:\n"
                "            return raw\n"
                "    class _ToolsProxy:\n"
                "        def call_tool(self, name, **kwargs):\n"
                "            return _call(name, **kwargs)\n"
                "        def __getattr__(self, name):\n"
                "            if name.startswith('_'):\n"
                "                raise AttributeError(f'Private attribute {name} blocked in PTC sandbox')\n"
                "            return lambda **kw: _call(name, **kw)\n"
                "    return _ToolsProxy()\n"
                "tools = _init_ptc_tools()\n"
                "del _init_ptc_tools\n" + bootstrap + f"\n_monika_ptc_code = {code!r}\n"
                "_monika_ptc_ns = {'__name__': '__main__', '__builtins__': _SAFE_BUILTINS, 'tools': tools, 'json': json, 'math': math, 'statistics': statistics, 'datetime': datetime}\n"
                "exec(compile(_monika_ptc_code, '<ptc_cell>', 'exec'), _monika_ptc_ns)\n"
            )
            with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, encoding="utf-8") as tmp:
                tmp.write(script_body)
                tmp_path = tmp.name

            env = get_sanitized_environment()
            env["MONIKA_RPC_PORT"] = str(port)
            env["MONIKA_RPC_TOKEN"] = rpc_server.rpc_token
            env["PYTHONPATH"] = await asyncio.to_thread(lambda: str(Path(__file__).resolve().parents[4]))

            def _run() -> subprocess.CompletedProcess[str]:
                import signal

                flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
                popen_kwargs: Dict[str, Any] = {
                    "stdout": subprocess.PIPE,
                    "stderr": subprocess.PIPE,
                    "text": True,
                    "env": env,
                    "cwd": str(ptc_sandbox_dir),
                    "creationflags": flags,
                }
                if sys.platform != "win32":
                    popen_kwargs["start_new_session"] = True
                child = subprocess.Popen([sys.executable, "-I", "-B", tmp_path], **popen_kwargs)
                try:
                    out, err = child.communicate(timeout=30.0)
                    return subprocess.CompletedProcess(child.args, child.returncode, out, err)
                except subprocess.TimeoutExpired as timeout_exc:
                    if sys.platform == "win32":
                        subprocess.run(
                            ["taskkill", "/F", "/T", "/PID", str(child.pid)],
                            capture_output=True,
                            creationflags=flags,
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
                    out, err = child.communicate()
                    raise subprocess.TimeoutExpired(child.args, 30.0, output=out, stderr=err) from timeout_exc

            try:
                proc = await asyncio.to_thread(_run)
            finally:
                try:
                    os.remove(tmp_path)
                except OSError as exc:
                    logger.debug("Temp PTC script cleanup failed for %s: %s", tmp_path, exc)

            return {
                "status": "success" if proc.returncode == 0 else "error",
                "returncode": proc.returncode,
                "stdout": redact_sensitive_text(proc.stdout or ""),
                "stderr": redact_sensitive_text(proc.stderr or ""),
                "tool_calls_made": rpc_server.tool_call_counter[0],
            }
        finally:
            rpc_server.stop()
            shutil.rmtree(ptc_sandbox_dir, ignore_errors=True)
