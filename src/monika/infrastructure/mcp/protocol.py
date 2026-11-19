# ==============================================================================
# File: infrastructure/mcp/protocol.py
# Description: Model Context Protocol (MCP) and JSON-RPC 2.0 Lightweight Transport
# Pure Python standard library implementation adhering to MCP 2024-11-05 spec.
# ==============================================================================

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
import sys
from typing import Any, Awaitable, Callable, Dict, Optional, Union

# JSON-RPC 2.0 Standard Error Codes
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

# MCP Protocol Version
LATEST_PROTOCOL_VERSION = "2024-11-05"

# Shared frame cap for stdio JSON-RPC transports
DEFAULT_MAX_STDIO_LINE_BYTES = 16 * 1024 * 1024


@dataclass
class JsonRpcRequest:
    method: str
    params: Optional[Dict[str, Any]] = None
    id: Optional[Union[str, int]] = None
    jsonrpc: str = "2.0"

    def to_dict(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {"jsonrpc": self.jsonrpc, "method": self.method}
        if self.params is not None:
            d["params"] = self.params
        if self.id is not None:
            d["id"] = self.id
        return d


@dataclass
class JsonRpcResponse:
    id: Optional[Union[str, int]]
    result: Optional[Any] = None
    error: Optional[Dict[str, Any]] = None
    jsonrpc: str = "2.0"

    def to_dict(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {"jsonrpc": self.jsonrpc, "id": self.id}
        if self.error is not None:
            d["error"] = self.error
        else:
            d["result"] = self.result if self.result is not None else {}
        return d


def make_error_response(
    req_id: Optional[Union[str, int]], code: int, message: str, data: Optional[Any] = None
) -> Dict[str, Any]:
    err: Dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


def make_result_response(req_id: Optional[Union[str, int]], result: Any) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _read_bounded_stdin_line(max_line_bytes: int) -> tuple[Optional[str], bool]:
    """Synchronously read a single newline-delimited frame from stdin with hard byte bound."""
    buf = getattr(sys.stdin, "buffer", None)
    if buf is not None:
        raw = buf.readline(max_line_bytes + 1)
        if not raw:
            return None, False
        if len(raw) > max_line_bytes:
            # Drain until newline or EOF without accumulating unbounded memory
            while raw and not raw.endswith(b"\n"):
                raw = buf.readline(65536)
            return "", True
        return raw.decode("utf-8", errors="replace"), False

    line = sys.stdin.readline(max_line_bytes + 1)
    if not line:
        return None, False
    if len(line) > max_line_bytes:
        while line and not line.endswith("\n"):
            line = sys.stdin.readline(65536)
        return "", True
    return line, False


def _write_stdout_json(payload: Dict[str, Any]) -> None:
    encoded = json.dumps(payload) + "\n"
    buf = getattr(sys.stdout, "buffer", None)
    if buf is not None:
        buf.write(encoded.encode("utf-8", errors="replace"))
        buf.flush()
    else:
        sys.stdout.write(encoded)
        sys.stdout.flush()


async def run_stdio_jsonrpc(
    handler: Callable[[Dict[str, Any]], Awaitable[Optional[Dict[str, Any]]]],
    *,
    max_line_bytes: int = DEFAULT_MAX_STDIO_LINE_BYTES,
) -> None:
    """Shared bounded JSON-RPC 2.0 stdio transport loop across all Monika MCP servers."""
    while True:
        line, too_large = await asyncio.to_thread(_read_bounded_stdin_line, max_line_bytes)
        if line is None:
            break
        if too_large:
            _write_stdout_json(make_error_response(None, INVALID_REQUEST, f"Frame exceeds {max_line_bytes} byte limit"))
            continue

        line_str = line.strip()
        if not line_str:
            continue

        try:
            req = json.loads(line_str)
        except Exception as exc:
            _write_stdout_json(make_error_response(None, PARSE_ERROR, f"Invalid JSON: {exc}"))
            continue

        if not isinstance(req, dict):
            _write_stdout_json(make_error_response(None, INVALID_REQUEST, "JSON-RPC request payload must be an object"))
            continue

        resp = await handler(req)
        if resp is not None:
            _write_stdout_json(resp)
