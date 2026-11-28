"""Hermetic loopback tests for OpenCodeMCPBridge per-turn authentication and tool-call capture."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any

from monika.infrastructure.providers.opencode.acp_mcp_bridge import OpenCodeMCPBridge, _MAX_MCP_BODY_BYTES


def _post_raw(
    url: str,
    body: bytes,
    *,
    headers: dict[str, str] | None = None,
) -> tuple[int, str]:
    req = urllib.request.Request(url, data=body, headers=headers or {}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return int(resp.status), resp.read().decode("utf-8")
    except urllib.error.HTTPError as err:
        return int(err.code), err.read().decode("utf-8")


def test_mcp_bridge_full_lifecycle_security_and_parallel_capture() -> None:
    bridge = OpenCodeMCPBridge()
    try:
        tools: list[Any] = [
            {
                "name": "get_quote",
                "description": "Fetch symbol quote",
                "input_schema": {
                    "$defs": {"Sym": {"type": "string"}},
                    "properties": {"symbol": {"$ref": "#/$defs/Sym"}},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "calc_rr",
                    "description": "Compute risk/reward",
                    "parameters": {},
                },
            },
        ]
        reg = bridge.register_turn(tools)
        reg2 = bridge.register_turn([])
        # Second registration reuses same running server port
        assert reg.url.rsplit("/", 1)[0] == reg2.url.rsplit("/", 1)[0]
        base_server = reg.url.split("/mcp/")[0]

        auth_hdr = {"Authorization": f"Bearer {reg.auth_token}", "Content-Type": "application/json"}

        # 1. Invalid path & unknown turn -> 404
        st, _ = _post_raw(f"{base_server}/other", b"{}", headers=auth_hdr)
        assert st == 404
        st, _ = _post_raw(f"{base_server}/mcp/nonexistent", b"{}", headers=auth_hdr)
        assert st == 404

        # 2. Missing / wrong auth header -> 401
        st, _ = _post_raw(reg.url, b"{}", headers={"Content-Type": "application/json"})
        assert st == 401
        st, _ = _post_raw(reg.url, b"{}", headers={"Authorization": "Bearer wrong-token"})
        assert st == 401

        # 3. Invalid Content-Length (non-int -> 400; negative & >1MiB -> 413)
        st, _ = _post_raw(reg.url, b"", headers={**auth_hdr, "Content-Length": "abc"})
        assert st == 400
        st, _ = _post_raw(reg.url, b"", headers={**auth_hdr, "Content-Length": "-1"})
        assert st == 413
        st, _ = _post_raw(reg.url, b"", headers={**auth_hdr, "Content-Length": str(_MAX_MCP_BODY_BYTES + 1)})
        assert st == 413

        # 4. Invalid JSON & non-object JSON -> 400
        st, _ = _post_raw(reg.url, b"{not-json", headers=auth_hdr)
        assert st == 400
        st, _ = _post_raw(reg.url, b"[1, 2, 3]", headers=auth_hdr)
        assert st == 400

        # 5. initialize
        st, raw = _post_raw(
            reg.url,
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}).encode("utf-8"),
            headers=auth_hdr,
        )
        assert st == 200
        init_res = json.loads(raw)
        assert init_res["result"]["protocolVersion"] == "2025-03-26"
        assert init_res["result"]["serverInfo"]["name"] == "monika"

        # 6. notifications/initialized -> 202 empty
        st, raw = _post_raw(
            reg.url,
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode("utf-8"),
            headers=auth_hdr,
        )
        assert st == 202 and raw == ""

        # 7. tools/list returns inlined JSON schemas with explicit object type
        st, raw = _post_raw(
            reg.url,
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}).encode("utf-8"),
            headers=auth_hdr,
        )
        assert st == 200
        listed = json.loads(raw)["result"]["tools"]
        assert len(listed) == 2
        assert listed[0]["name"] == "get_quote"
        assert listed[0]["inputSchema"]["type"] == "object"
        assert listed[0]["inputSchema"]["properties"]["symbol"]["type"] == "string"
        assert listed[1]["inputSchema"] == {"type": "object", "properties": {}}

        # 8. tools/call captures parallel calls + non-dict arguments fallback
        st1, raw1 = _post_raw(
            reg.url,
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "get_quote", "arguments": {"symbol": "XAUUSD"}},
                }
            ).encode("utf-8"),
            headers=auth_hdr,
        )
        st2, raw2 = _post_raw(
            reg.url,
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {"name": "calc_rr", "arguments": "not-a-dict"},
                }
            ).encode("utf-8"),
            headers=auth_hdr,
        )
        assert st1 == 200 and "DISPATCHED_TO_MONIKA" in json.loads(raw1)["result"]["content"][0]["text"]
        assert st2 == 200 and len(reg.captured_calls) == 2
        assert reg.captured_calls[0].name == "get_quote"
        assert reg.captured_calls[0].input == {"symbol": "XAUUSD"}
        assert reg.captured_calls[1].name == "calc_rr"
        assert reg.captured_calls[1].input == {}

        # 9. Unknown RPC method -> JSON-RPC -32601
        st, raw = _post_raw(
            reg.url,
            json.dumps({"jsonrpc": "2.0", "id": 5, "method": "resources/list"}).encode("utf-8"),
            headers=auth_hdr,
        )
        assert st == 200 and json.loads(raw)["error"]["code"] == -32601

        # 10. Unregister turn -> subsequent calls fail closed 404
        bridge.unregister_turn(reg.turn_id)
        st, _ = _post_raw(reg.url, b"{}", headers=auth_hdr)
        assert st == 404
    finally:
        bridge.close()
        # Idempotent second close
        bridge.close()
