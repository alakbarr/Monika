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
import secrets
import socket
import threading
import time
from typing import Any, Callable, Dict, FrozenSet, List, Optional, Set

from monika.application.analysis.tools.kernel._ptc_sdk_executor import (
    _BLOCKED_PTC_ATTRS,
    _BLOCKED_PTC_CALLS,
    _BLOCKED_PTC_MODULES,
    _INSPECT_FUNCTION_CODE,
    PTCExecutor,
    generate_monika_tools_client_code,
    render_tools_sdk_py,
)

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
        "get_price_history",
        "get_technical_indicators",
        "get_chart",
        "get_multi_timeframe_summary",
        "get_spread_snapshot",
        "get_central_bank_expectations",
        "get_bond_yield_spreads",
        "get_market_correlations",
        "get_eia_oil_inventory",
        "get_timesfm_forecast",
        "get_atr",
        "get_smc_zones",
        "get_sr_zones",
        "get_liquidity_zones",
        "get_fvg_zones",
        "get_order_blocks",
        "run_strategy_backtest",
        "run_monte_carlo_simulation",
        "evaluate_custom_indicator",
        "list_strategy_indicators",
        "calculate_position_size",
        "search_historical_memories",
        "inspect_database_schema",
        "read_database_records",
        "web_search",
        "list_active_intelligence",
        "get_trade_history",
        "get_trade_details",
        "get_open_positions",
        "get_account_info",
        "get_pending_orders",
        "get_broker_expenses_summary",
        "get_mt5_terminal_info",
        "get_mt5_broker_logs",
        "get_mt5_deal_history",
        "get_mt5_order_history",
        "monika_api",
    }
)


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
            except OSError as exc:
                logger.debug("CodeExecutionRpc server socket close skipped: %s", exc)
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

        if str(tool_name) == "monika_api":
            req_action = str(tool_args.get("action") or "call").strip().lower()
            req_method = str(tool_args.get("method") or "GET").strip().upper()
            if req_action != "discover" and req_method != "GET":
                return json.dumps(
                    {
                        "error": (
                            f"PTC_CAPABILITY_DENIED: monika_api method '{req_method}' is forbidden "
                            "in execute_code sandbox (read-only GET/discover only)."
                        )
                    }
                )

        if self.dispatch_fn is None:
            from monika.application.analysis.tools.unified_registry import unified_tool_registry
            from monika.core.security.tool_classification import (
                PTC_ALLOWED_CAPABILITIES,
                ToolCapability,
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
            except OSError as exc:
                logger.debug("CodeExecutionRpc client connection close skipped: %s", exc)


__all__ = [
    "BLOCKED_TOOL_PARAMS",
    "CodeExecutionRpcServer",
    "DEFAULT_MAX_TOOL_CALLS",
    "DEFAULT_SANDBOX_TOOLS",
    "PTCExecutor",
    "PTC_ALLOWED_CAPABILITIES",
    "_BLOCKED_PTC_ATTRS",
    "_BLOCKED_PTC_CALLS",
    "_BLOCKED_PTC_MODULES",
    "_INSPECT_FUNCTION_CODE",
    "_parse_rpc_json_strict",
    "_reject_invalid_json_number",
    "generate_monika_tools_client_code",
    "render_tools_sdk_py",
]
