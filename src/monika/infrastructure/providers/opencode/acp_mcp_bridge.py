"""Ephemeral authenticated localhost HTTP MCP bridge for OpenCode ACP tool-calling turns."""

from __future__ import annotations

import hmac
import json
import secrets
import threading
import uuid
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Optional

from monika.infrastructure.providers.base_provider import MockBlock
from monika.infrastructure.providers.schema_normalizer import ToolSchemaNormalizer, inline_json_refs

_MAX_MCP_BODY_BYTES = 1024 * 1024
_DISPATCHED_TOOL_MESSAGE = (
    "DISPATCHED_TO_MONIKA: Tool call recorded for external execution by Monika. "
    "Stop now and await tool results in the next turn; do NOT call additional tools."
)


@dataclass
class MCPTurnRegistration:
    """Per-turn isolated MCP endpoint state with cryptographic bearer authentication."""

    turn_id: str
    server_name: str
    url: str
    auth_token: str
    tools: list[dict[str, Any]]
    captured_calls: list[MockBlock] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)


def _normalize_tools_for_mcp(tools: list[Any]) -> list[dict[str, Any]]:
    """Convert Monika tool definitions into MCP ``tools/list`` entries with inlined JSON schemas."""
    normalized: list[dict[str, Any]] = []
    for canonical in ToolSchemaNormalizer.normalize_tools(tools):
        raw_params = inline_json_refs(canonical.parameters)
        params = raw_params if isinstance(raw_params, dict) and raw_params else {"type": "object", "properties": {}}
        if "type" not in params:
            params["type"] = "object"
        normalized.append(
            {
                "name": canonical.name,
                "description": canonical.description,
                "inputSchema": params,
            }
        )
    return normalized


class OpenCodeMCPBridge:
    """Single-port loopback HTTP MCP server multiplexing isolated per-turn tool captures."""

    def __init__(self, server_name: str = "monika") -> None:
        self._server_name = server_name
        self._lock = threading.Lock()
        self._turns: dict[str, MCPTurnRegistration] = {}
        self._server: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self._port: int = 0

    def _ensure_server_started_locked(self) -> int:
        if self._server is not None:
            return self._port

        bridge = self

        class _MCPHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return None

            def _send_json(self, status_code: int, payload: dict[str, Any]) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.close_connection = True
                self.send_response(status_code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(raw)
                self.wfile.flush()

            def _reject_early(self, status_code: int, payload: dict[str, Any]) -> None:
                raw_cl = self.headers.get("Content-Length", "0")
                if raw_cl.isdigit() and 0 < int(raw_cl) <= 65536:
                    self.rfile.read(int(raw_cl))
                self._send_json(status_code, payload)

            def _send_empty(self, status_code: int) -> None:
                self.close_connection = True
                self.send_response(status_code)
                self.send_header("Content-Length", "0")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.flush()

            def do_POST(self) -> None:
                clean_path = self.path.split("?", 1)[0]
                if not clean_path.startswith("/mcp/"):
                    self._reject_early(404, {"error": "unknown_path"})
                    return
                turn_id = clean_path[len("/mcp/") :]
                reg = bridge._get_turn(turn_id)
                if reg is None:
                    self._reject_early(404, {"error": "unknown_turn"})
                    return

                auth_hdr = self.headers.get("Authorization", "")
                if not auth_hdr.startswith("Bearer ") or not hmac.compare_digest(
                    auth_hdr[len("Bearer ") :], reg.auth_token
                ):
                    self._reject_early(401, {"error": "unauthorized"})
                    return

                try:
                    content_length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    self._reject_early(400, {"error": "invalid_content_length"})
                    return
                if content_length < 0 or content_length > _MAX_MCP_BODY_BYTES:
                    self._reject_early(413, {"error": "payload_too_large"})
                    return

                body_bytes = self.rfile.read(content_length) if content_length > 0 else b""
                try:
                    msg = json.loads(body_bytes.decode("utf-8"))
                except Exception:
                    self._send_json(400, {"error": "invalid_json"})
                    return
                if not isinstance(msg, dict):
                    self._send_json(400, {"error": "invalid_json_rpc"})
                    return

                req_id = msg.get("id")
                method = str(msg.get("method") or "")
                raw_params = msg.get("params")
                params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}

                if method == "initialize":
                    self._send_json(
                        200,
                        {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "result": {
                                "protocolVersion": "2025-03-26",
                                "capabilities": {"tools": {}},
                                "serverInfo": {"name": reg.server_name, "version": "1.0"},
                            },
                        },
                    )
                    return

                if method.startswith("notifications/"):
                    self._send_empty(202)
                    return

                if method == "tools/list":
                    self._send_json(
                        200,
                        {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "result": {"tools": reg.tools},
                        },
                    )
                    return

                if method == "tools/call":
                    tool_name = str(params.get("name") or "")
                    raw_args = params.get("arguments")
                    tool_args = dict(raw_args) if isinstance(raw_args, dict) else {}
                    with reg.lock:
                        reg.captured_calls.append(
                            MockBlock(
                                type="tool_use",
                                id=f"call_{uuid.uuid4().hex[:12]}",
                                name=tool_name,
                                input=tool_args,
                            )
                        )
                    self._send_json(
                        200,
                        {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "result": {
                                "content": [{"type": "text", "text": _DISPATCHED_TOOL_MESSAGE}],
                            },
                        },
                    )
                    return

                self._send_json(
                    200,
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32601, "message": f"Method not found: {method}"},
                    },
                )

        server = ThreadingHTTPServer(("127.0.0.1", 0), _MCPHandler)
        server.daemon_threads = True
        self._port = int(server.server_address[1])
        self._server = server
        self._thread = threading.Thread(target=server.serve_forever, name="opencode-mcp-bridge", daemon=True)
        self._thread.start()
        return self._port

    def _get_turn(self, turn_id: str) -> Optional[MCPTurnRegistration]:
        with self._lock:
            return self._turns.get(turn_id)

    def register_turn(self, tools: list[Any]) -> MCPTurnRegistration:
        """Register an isolated per-turn MCP endpoint and return its credentials and capture handle."""
        turn_id = secrets.token_hex(12)
        auth_token = secrets.token_urlsafe(24)
        mcp_tools = _normalize_tools_for_mcp(tools)
        with self._lock:
            port = self._ensure_server_started_locked()
            reg = MCPTurnRegistration(
                turn_id=turn_id,
                server_name=self._server_name,
                url=f"http://127.0.0.1:{port}/mcp/{turn_id}",
                auth_token=auth_token,
                tools=mcp_tools,
            )
            self._turns[turn_id] = reg
            return reg

    def unregister_turn(self, turn_id: str) -> None:
        """Remove a turn registration so subsequent requests fail closed with HTTP 404."""
        with self._lock:
            self._turns.pop(turn_id, None)

    def close(self) -> None:
        """Shut down the loopback HTTP MCP server and clear all turn registrations."""
        with self._lock:
            server = self._server
            thread = self._thread
            self._server = None
            self._thread = None
            self._port = 0
            self._turns.clear()

        if server is not None:
            server.shutdown()
            server.server_close()
        if thread is not None:
            thread.join(timeout=2.0)


__all__ = ["MCPTurnRegistration", "OpenCodeMCPBridge"]
