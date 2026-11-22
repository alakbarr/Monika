# ==============================================================================
# File: analysis/tools/kernel/code_execution_rpc.py
# ==============================================================================

"""
Host-side RPC Server for Programmatic Tool Calling (PTC).
Institutional-grade engine turn protection architecture.

Enforces per-call token authentication, strict tool allowlisting, call budgets,
persistent loopback TCP framing, and thread-safe async dispatching via UnifiedToolRegistry.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
import secrets
import socket
import threading
import time
from typing import Any, Callable, Dict, FrozenSet, List, Optional, Set

logger = logging.getLogger("TradingAgent.Tools.CodeExecutionRpc")

# Blocked parameters from sandbox scripts to prevent daemon leakage or hangs
BLOCKED_TOOL_PARAMS = frozenset({"background", "is_daemon", "interactive", "wait_for_input"})

DEFAULT_MAX_TOOL_CALLS = 50
PTC_ALLOWED_CAPABILITIES = frozenset({"READ", "PURE_COMPUTE"})


def _reject_invalid_json_number(token: str) -> Any:
    raise ValueError(f"PTC_INVALID_NUMBER: non-finite JSON constant '{token}' is forbidden")


def _parse_rpc_json_strict(raw_text: str) -> Dict[str, Any]:
    parsed = json.loads(raw_text, parse_constant=_reject_invalid_json_number)
    if not isinstance(parsed, dict):
        raise ValueError("RPC request payload must be a JSON object")
    return parsed


# Default tools accessible within the sandbox environment
DEFAULT_SANDBOX_TOOLS = frozenset(
    {
        "get_market_quote",
        "get_chart",
        "get_multi_timeframe_summary",
        "get_spread_snapshot",
        "get_central_bank_expectations",
        "get_bond_yield_spreads",
        "get_market_correlations",
        "get_eia_oil_inventory",
        "get_timesfm_forecast",
        "calculate_position_size",
        "search_historical_memories",
        "inspect_database_schema",
        "read_database_records",
        "web_search",
        "list_active_intelligence",
    }
)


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
    import sys as _sys
    _sys.stdout.write(out + "\\n")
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

    # Map schemas by name
    schema_map: Dict[str, Dict[str, Any]] = {}
    if tool_schemas:
        for sch in tool_schemas:
            fn_data = sch.get("function", sch)
            name = fn_data.get("name")
            if name:
                schema_map[name] = fn_data

    # For tools not in tool_schemas, attempt to inspect unified_tool_registry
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
    except Exception:
        logging.getLogger("monika.suppressed").debug("suppressed")

    type_mapping = {
        "string": "str",
        "integer": "int",
        "number": "float",
        "boolean": "bool",
        "array": "list",
        "object": "dict",
    }

    # Generate stubs for each allowed tool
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

        # Check known signatures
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


class CodeExecutionRpcServer:
    """
    Host-side Loopback TCP RPC Server for Programmatic Tool Calling.
    Supports persistent connection framing, per-token authentication,
    and concurrent client worker threads.
    """

    def __init__(
        self,
        allowed_tools: Optional[FrozenSet[str] | Set[str]] = None,
        max_tool_calls: int = DEFAULT_MAX_TOOL_CALLS,
        dispatch_fn: Optional[Callable[[str, Dict[str, Any]], str]] = None,
        loop: Optional[asyncio.AbstractEventLoop] = None,
    ):
        self.allowed_tools: FrozenSet[str] = frozenset(allowed_tools or DEFAULT_SANDBOX_TOOLS)
        self.max_tool_calls = max_tool_calls
        self.tool_call_counter = [0]
        self.tool_call_log: List[Dict[str, Any]] = []
        self.rpc_token: str = secrets.token_hex(16)
        self.stop_event = threading.Event()
        self.server_sock: Optional[socket.socket] = None
        self.port: int = 0
        self.dispatch_fn = dispatch_fn
        self.loop = loop
        self._thread: Optional[threading.Thread] = None
        self.semaphore = threading.Semaphore(10)  # max_parallel_sub_calls = 10
        self._client_threads: List[threading.Thread] = []
        self._threads_lock = threading.Lock()

    @property
    def token(self) -> str:
        """Alias for rpc_token."""
        return self.rpc_token

    @property
    def _server(self) -> Optional[socket.socket]:
        """Alias for underlying listening socket."""
        return self.server_sock

    def close(self) -> None:
        """Synchronous close alias for stop()."""
        self.stop()

    async def wait_closed(self) -> None:
        """Async wait_closed compatibility helper."""
        return None

    def start(self) -> int:
        """Bind to ephemeral loopback port and start background listener thread."""
        self.server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server_sock.bind(("127.0.0.1", 0))
        self.port = self.server_sock.getsockname()[1]
        self.server_sock.listen(10)
        self.server_sock.settimeout(0.2)

        self._thread = threading.Thread(
            target=self._server_loop,
            name=f"monika-rpc-{self.port}",
            daemon=True,
        )
        self._thread.start()
        logger.debug(
            f"[CodeExecutionRPC] Server listening on 127.0.0.1:{self.port} with {len(self.allowed_tools)} tools."
        )
        return self.port

    def stop(self) -> None:
        """Stop server, close socket, and clean up active client threads."""
        self.stop_event.set()
        if self.server_sock:
            try:
                self.server_sock.close()
            except OSError:
                logging.getLogger("monika.suppressed").debug("suppressed")
        with self._threads_lock:
            threads = list(self._client_threads)
        for t in threads:
            if t.is_alive():
                t.join(timeout=0.5)
        with self._threads_lock:
            self._client_threads.clear()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        logger.debug("[CodeExecutionRPC] Server stopped.")

    def _default_dispatch(self, tool_name: str, tool_args: Dict[str, Any]) -> str:
        """Default dispatch using Monika UnifiedToolRegistry."""
        from monika.application.analysis.tools.unified_registry import unified_tool_registry

        # Strip blocked params
        for p in BLOCKED_TOOL_PARAMS:
            tool_args.pop(p, None)

        loop = self.loop
        if loop is None:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                loop = None

        if loop and loop.is_running():
            future = asyncio.run_coroutine_threadsafe(
                unified_tool_registry.dispatch(tool_name, tool_args),
                loop,
            )
            return future.result(timeout=60.0)
        else:
            # Fallback to new event loop runner
            return asyncio.run(unified_tool_registry.dispatch(tool_name, tool_args))

    def _handle_request(self, request: Dict[str, Any]) -> str:
        token = request.get("token", "")
        if not self.rpc_token or not secrets.compare_digest(str(token), self.rpc_token):
            return json.dumps({"error": "Unauthorized RPC request: invalid token"})

        tool_name = request.get("tool", "")
        tool_args = request.get("args", {}) or {}

        from monika.core.security.tool_classification import is_broker_write_tool

        if is_broker_write_tool(str(tool_name)):
            return json.dumps(
                {"error": f"PTC_CAPABILITY_DENIED: Broker-write tool '{tool_name}' is forbidden in PTC / execute_code."}
            )

        if tool_name not in self.allowed_tools:
            return json.dumps(
                {
                    "error": f"Tool '{tool_name}' is not allowed (forbidden in PTC / execute_code). "
                    f"Allowed: {', '.join(sorted(self.allowed_tools))}"
                }
            )

        if self.dispatch_fn is None:
            from monika.application.analysis.tools.unified_registry import unified_tool_registry
            from monika.core.security.tool_classification import (
                PTC_ALLOWED_CAPABILITIES,
                ToolCapability,
                is_broker_write_tool,
            )

            if is_broker_write_tool(str(tool_name)):
                return json.dumps(
                    {"error": f"PTC_CAPABILITY_DENIED: Broker-write tool '{tool_name}' is forbidden in execute_code."}
                )
            entry = unified_tool_registry.get_tool(str(tool_name))
            if entry is not None:
                cap = getattr(entry, "capability", ToolCapability.READ)
                if cap not in PTC_ALLOWED_CAPABILITIES:
                    return json.dumps(
                        {
                            "error": f"PTC_CAPABILITY_DENIED: Tool '{tool_name}' capability "
                            f"'{cap.value}' is not in {sorted(c.value for c in PTC_ALLOWED_CAPABILITIES)}."
                        }
                    )

        if self.tool_call_counter[0] >= self.max_tool_calls:
            return json.dumps(
                {"error": f"Tool call budget exceeded ({self.max_tool_calls}). No more tool calls permitted."}
            )

        start_time = time.monotonic()
        dispatcher = self.dispatch_fn or self._default_dispatch

        try:
            result = dispatcher(tool_name, tool_args)
        except Exception as exc:
            logger.error(f"[CodeExecutionRPC] Error executing tool '{tool_name}': {exc}", exc_info=True)
            result = f"Error executing tool '{tool_name}': {exc}"

        duration = round(time.monotonic() - start_time, 3)
        self.tool_call_counter[0] += 1
        if len(self.tool_call_log) >= 200:
            self.tool_call_log = self.tool_call_log[-100:]
        self.tool_call_log.append(
            {
                "tool": tool_name,
                "args_preview": str(tool_args)[:100],
                "duration": duration,
            }
        )
        return result

    def _server_loop(self) -> None:
        """Accept loopback connections and spawn concurrent client workers gated by semaphore."""
        if not self.server_sock:
            return
        while not self.stop_event.is_set():
            try:
                conn, _ = self.server_sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break

            worker_thread = threading.Thread(
                target=self._client_worker,
                args=(conn,),
                daemon=True,
            )
            with self._threads_lock:
                self._client_threads.append(worker_thread)
            worker_thread.start()

    def _client_worker(self, conn: socket.socket) -> None:
        cur_thread = threading.current_thread()
        try:
            with self.semaphore:
                self._handle_client(conn)
        finally:
            with self._threads_lock:
                if cur_thread in self._client_threads:
                    self._client_threads.remove(cur_thread)

    def _handle_client(self, conn: socket.socket) -> None:
        try:
            conn.settimeout(60.0)
            buf = bytearray()
            while not self.stop_event.is_set():
                try:
                    chunk = conn.recv(65536)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if not chunk:
                    break
                buf.extend(chunk)
                if len(buf) > 5 * 1024 * 1024:
                    conn.sendall(json.dumps({"error": "Payload exceeds 5MB limit"}).encode("utf-8") + b"\n")
                    return
                while b"\n" in buf:
                    line_end = buf.index(b"\n")
                    line_bytes = buf[:line_end]
                    del buf[: line_end + 1]
                    line = line_bytes.decode("utf-8").strip()
                    if not line:
                        continue
                    try:
                        req_data = _parse_rpc_json_strict(line)
                        resp_str = self._handle_request(req_data)
                    except Exception as e:
                        resp_str = json.dumps({"error": f"Invalid RPC payload: {e}"})
                    conn.sendall((resp_str + "\n").encode("utf-8"))
        except Exception as e:
            logger.debug(f"[CodeExecutionRPC] Connection error: {e}")
        finally:
            try:
                conn.close()
            except OSError:
                logging.getLogger("monika.suppressed").debug("suppressed")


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
        import ast

        try:
            tree = ast.parse(code)
        except SyntaxError as exc:
            return False, f"SyntaxError in PTC code: {exc.msg}"

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root_mod = alias.name.split(".")[0]
                    if root_mod in _BLOCKED_PTC_MODULES or "execution" in alias.name or "mt5" in alias.name.lower():
                        return (
                            False,
                            f"SecurityViolation: Blocked restricted module '{root_mod.lower()}' in PTC sandbox",
                        )
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                root_mod = mod.split(".")[0]
                if root_mod in _BLOCKED_PTC_MODULES or "execution" in mod or "mt5" in mod.lower():
                    return False, f"SecurityViolation: Blocked restricted module '{root_mod.lower()}' in PTC sandbox"
            elif isinstance(node, ast.Attribute):
                if node.attr.startswith("_") or node.attr in _BLOCKED_PTC_ATTRS:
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
                    node.func.attr in _BLOCKED_PTC_CALLS or node.func.attr.startswith("_")
                ):
                    return False, f"SecurityViolation: Blocked dangerous attribute '{node.func.attr}' in PTC sandbox"
        return True, ""

    async def _start_tool_rpc_server(
        self, allowed_tools: Optional[List[str]] = None
    ) -> tuple[CodeExecutionRpcServer, int]:
        """Start a loopback CodeExecutionRpcServer bound to this executor."""
        import asyncio

        def _sync_dispatch(tool_name: str, tool_args: Dict[str, Any]) -> str:
            if allowed_tools is not None and tool_name not in allowed_tools:
                return json.dumps({"error": f"Tool '{tool_name}' is not in allowed_tools for this PTC call."})
            if self.tool_executor is None:
                return json.dumps({"error": "No tool_executor configured."})
            res = self.tool_executor.execute(tool_name, tool_args)
            if asyncio.iscoroutine(res):
                try:
                    running = asyncio.get_running_loop()
                    fut = asyncio.run_coroutine_threadsafe(res, running)
                    res = fut.result(timeout=30.0)
                except RuntimeError:
                    res = asyncio.run(res)
            return res if isinstance(res, str) else json.dumps(res, default=str)

        rpc_server = CodeExecutionRpcServer(
            allowed_tools=frozenset(allowed_tools) if allowed_tools is not None else None,
            dispatch_fn=_sync_dispatch,
        )
        port = rpc_server.start()
        return rpc_server, port

    async def execute(self, code: str, allowed_tools: Optional[List[str]] = None) -> Dict[str, Any]:
        import asyncio
        import subprocess
        import sys
        import tempfile

        from monika.core.security.env_sanitizer import get_sanitized_environment

        is_safe, err = self._validate_code_ast(code)
        if not is_safe:
            return {"status": "error", "error": err, "stdout": "", "stderr": err}

        rpc_server, port = await self._start_tool_rpc_server(allowed_tools=allowed_tools)
        try:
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
                "del _init_ptc_tools\n" + code + "\n"
            )
            with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, encoding="utf-8") as tmp:
                tmp.write(script_body)
                tmp_path = tmp.name

            env = get_sanitized_environment()
            env["MONIKA_RPC_PORT"] = str(port)
            env["MONIKA_RPC_TOKEN"] = rpc_server.rpc_token
            env["PYTHONPATH"] = str(Path(__file__).resolve().parents[4])

            def _run() -> subprocess.CompletedProcess[str]:
                import signal

                flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
                popen_kwargs: Dict[str, Any] = {
                    "stdout": subprocess.PIPE,
                    "stderr": subprocess.PIPE,
                    "text": True,
                    "env": env,
                    "creationflags": flags,
                }
                if sys.platform != "win32":
                    popen_kwargs["start_new_session"] = True
                child = subprocess.Popen([sys.executable, "-I", "-B", tmp_path], **popen_kwargs)
                try:
                    out, err = child.communicate(timeout=30.0)
                    return subprocess.CompletedProcess(child.args, child.returncode, out, err)
                except subprocess.TimeoutExpired:
                    if sys.platform == "win32":
                        subprocess.run(
                            ["taskkill", "/F", "/T", "/PID", str(child.pid)],
                            capture_output=True,
                            creationflags=flags,
                            check=False,
                        )
                    else:
                        try:
                            os.killpg(os.getpgid(child.pid), signal.SIGKILL)
                        except OSError:
                            child.kill()
                    out, err = child.communicate()
                    raise subprocess.TimeoutExpired(child.args, 30.0, output=out, stderr=err)

            try:
                proc = await asyncio.to_thread(_run)
            finally:
                try:
                    os.remove(tmp_path)
                except OSError:
                    logging.getLogger("monika.suppressed").debug("suppressed")

            return {
                "status": "success" if proc.returncode == 0 else "error",
                "returncode": proc.returncode,
                "stdout": proc.stdout,
                "stderr": proc.stderr,
                "tool_calls_made": rpc_server.tool_call_counter[0],
            }
        finally:
            rpc_server.stop()
