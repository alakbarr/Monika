# ==============================================================================
# File: tests/unit/application/analysis/test_ptc_dynamic_sdk_and_inspect.py
# ==============================================================================

"""
Unit tests for Programmatic Tool Calling (PTC) Engine enhancements:
- Dynamic SDK stub generation
- Persistent loopback socket framing
- Compact value inspector (inspect)
- 8KB context compaction integration
"""

import json
import socket
from typing import Any, Dict

import pytest

from monika.application.agent.harness.context_compressor import TOOL_PRUNE_MARKER
from monika.application.analysis.tools.kernel.code_execution_rpc import (
    CodeExecutionRpcServer,
    generate_monika_tools_client_code,
)


def test_ptc_client_code_dynamic_generation():
    """Verify dynamic stub generation and inspect helper injection."""
    allowed = {"get_market_quote", "calculate_position_size", "custom_analysis_tool"}
    client_code = generate_monika_tools_client_code(
        port=9999,
        token="test_tok_123",
        allowed_tools=allowed,
    )

    assert "_RPC_PORT = 9999" in client_code
    assert '_RPC_TOKEN = "test_tok_123"' in client_code
    assert "_SESSION_SOCKET" in client_code
    assert "def _get_socket()" in client_code
    assert "def close_session()" in client_code
    assert "def inspect(" in client_code
    assert "def call_tool(" in client_code

    # Stubs
    assert "def get_market_quote(" in client_code
    assert "def calculate_position_size(" in client_code
    assert "def custom_analysis_tool(" in client_code


def test_ptc_client_inspect_execution():
    """Verify inspect function behaves correctly on complex nested structures."""
    client_code = generate_monika_tools_client_code(
        port=8888,
        token="tok",
        allowed_tools={"get_market_quote"},
    )
    # Execute code in a sandboxed namespace to test inspect() directly
    ns: Dict[str, Any] = {}
    exec(client_code, ns)

    inspect_fn = ns["inspect"]

    # Test nested dict
    nested = {"level1": {"level2": {"level3": {"deep": "value"}}}}
    res1 = inspect_fn(nested, max_depth=2)
    assert "<dict ...>" in res1

    # Test list truncation
    long_list = list(range(100))
    res2 = inspect_fn(long_list, max_items=5)
    assert "+95 more" in res2
    assert "len=100" in res2

    # Test max_chars truncation
    huge_str = "x" * 2000
    res3 = inspect_fn(huge_str, max_chars=100)
    assert "truncated at 100 chars" in res3


def test_ptc_server_persistent_connection():
    """Verify CodeExecutionRpcServer serves multiple requests over a single persistent socket."""

    def mock_dispatcher(tool: str, args: Dict[str, Any]) -> str:
        return json.dumps({"echo_tool": tool, "arg_val": args.get("val")})

    server = CodeExecutionRpcServer(
        allowed_tools={"tool_a", "tool_b"},
        dispatch_fn=mock_dispatcher,
    )
    port = server.start()

    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(5.0)
        sock.connect(("127.0.0.1", port))

        # Request 1
        req1 = json.dumps({"token": server.rpc_token, "tool": "tool_a", "args": {"val": 42}}) + "\n"
        sock.sendall(req1.encode("utf-8"))
        resp1_raw = b""
        while b"\n" not in resp1_raw:
            chunk = sock.recv(4096)
            resp1_raw += chunk
        resp1 = json.loads(resp1_raw.decode("utf-8").strip())
        assert resp1["echo_tool"] == "tool_a"
        assert resp1["arg_val"] == 42

        # Request 2 on the SAME socket
        req2 = json.dumps({"token": server.rpc_token, "tool": "tool_b", "args": {"val": 99}}) + "\n"
        sock.sendall(req2.encode("utf-8"))
        resp2_raw = b""
        while b"\n" not in resp2_raw:
            chunk = sock.recv(4096)
            resp2_raw += chunk
        resp2 = json.loads(resp2_raw.decode("utf-8").strip())
        assert resp2["echo_tool"] == "tool_b"
        assert resp2["arg_val"] == 99

        sock.close()
    finally:
        server.stop()


def test_context_compaction_pruning_threshold():
    """Verify prune_tool_result_content compresses outputs exceeding 8KB."""
    from monika.application.agent.harness.context_compressor import prune_tool_result_content

    small_text = "OK: small result"
    assert prune_tool_result_content(small_text, threshold_chars=8192) == small_text

    large_text = "HEAD_" + ("A" * 10000) + "_TAIL"
    pruned = prune_tool_result_content(large_text, threshold_chars=8192, head_chars=100, tail_chars=50)
    assert TOOL_PRUNE_MARKER in pruned
    assert pruned.startswith("HEAD_")
    assert pruned.endswith("_TAIL")
    assert len(pruned) < len(large_text)
