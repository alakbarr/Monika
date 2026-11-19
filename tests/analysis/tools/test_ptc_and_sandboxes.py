# ==============================================================================
# File: tests/analysis/tools/test_ptc_and_sandboxes.py
# ==============================================================================

"""
Unit Test Suite for Phase 2:
Programmatic Tool Calling (PTC), Persistent Session Kernel, Multi-Backend Sandbox,
Allowlisted MCP Dispatcher, OAuth Storage, and Interactive Tools.
"""

import json
import socket
import tempfile
from pathlib import Path
import pytest

from monika.application.analysis.tools.kernel.code_execution_rpc import (
    CodeExecutionRpcServer,
    generate_monika_tools_client_code,
)
from monika.application.analysis.tools.kernel.persistent_session_kernel import PersistentSessionKernel
from monika.application.analysis.tools.domain.code_execution_tool import (
    ExecuteCodeInput,
    handle_execute_code,
)
from monika.infrastructure.sandboxes.local_backend import LocalTerminalBackend
from monika.infrastructure.mcp.dispatcher import MonikaMcpDispatcher
from monika.application.analysis.tools.domain.clarify_tool import ClarifyInput, handle_clarify_with_user
from monika.application.analysis.tools.domain.kanban_tools import KanbanBoardInput, handle_manage_kanban_board
from monika.application.analysis.tools.domain.computer_use_tool import ComputerUseInput, handle_computer_use
from monika.application.analysis.tools.unified_registry import unified_tool_registry


# ==============================================================================
# 1. CodeExecutionRpcServer Tests
# ==============================================================================


def test_code_execution_rpc_lifecycle_and_auth():
    def mock_dispatch(name, args):
        return f"MOCK_RESULT_{name}_{args.get('val', '')}"

    server = CodeExecutionRpcServer(
        allowed_tools={"mock_tool"},
        max_tool_calls=5,
        dispatch_fn=mock_dispatch,
    )
    port = server.start()
    try:
        assert port > 0

        def send_rpc(payload: dict) -> str:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.connect(("127.0.0.1", port))
            s.sendall((json.dumps(payload) + "\n").encode("utf-8"))
            resp = s.recv(4096).decode("utf-8").strip()
            s.close()
            return resp

        valid_payload = {"token": server.rpc_token, "tool": "mock_tool", "args": {"val": 123}}
        assert send_rpc(valid_payload) == "MOCK_RESULT_mock_tool_123"

        invalid_payload = {"token": "wrong_token", "tool": "mock_tool", "args": {}}
        resp_err = json.loads(send_rpc(invalid_payload))
        assert "Unauthorized" in resp_err.get("error", "")

        disallowed_payload = {"token": server.rpc_token, "tool": "forbidden_tool", "args": {}}
        resp_disallowed = json.loads(send_rpc(disallowed_payload))
        assert "not allowed" in resp_disallowed.get("error", "")
    finally:
        server.stop()


def test_monika_tools_client_code_generation():
    client_code = generate_monika_tools_client_code(
        port=12345,
        token="test_token_abc",
        allowed_tools={"get_market_quote", "read_database_records"},
    )
    assert "_RPC_PORT = 12345" in client_code
    assert '_RPC_TOKEN = "test_token_abc"' in client_code
    assert "def call_tool(" in client_code
    assert "def get_market_quote(" in client_code


# ==============================================================================
# 2. PersistentSessionKernel Tests
# ==============================================================================


def test_persistent_session_kernel_state_retention():
    kernel = PersistentSessionKernel(session_id="test_persistence", timeout_seconds=15.0)
    try:
        code1 = """
a = 100
b = 250
def calculate_sum(x, y):
    return x + y
print(f"CELL1_INIT: a={a}, b={b}")
"""
        out1, success1 = kernel.execute(code1)
        assert success1
        assert "CELL1_INIT: a=100, b=250" in out1

        code2 = """
result = calculate_sum(a, b)
print(f"CELL2_SUM={result}")
"""
        out2, success2 = kernel.execute(code2)
        assert success2
        assert "CELL2_SUM=350" in out2

        reset_msg, reset_ok = kernel.reset()
        assert reset_ok

        out3, success3 = kernel.execute("print(a)")
        assert not success3
        assert "NameError" in out3
    finally:
        kernel.terminate()


# ==============================================================================
# 3. Domain Code Execution Tool Tests
# ==============================================================================


@pytest.mark.asyncio
async def test_handle_execute_code_domain_tool():
    from monika.application.analysis.tools.domain.code_execution_tool import shutdown_all_kernels

    try:
        input_params = ExecuteCodeInput(
            code="nums = [1, 2, 3, 4, 5]\nprint(f'SUM={sum(nums)}')",
            reset=True,
            timeout=10.0,
            session_id="test_domain_exec",
        )
        result = await handle_execute_code(input_params)
        assert "[SUCCESS]" in result
        assert "SUM=15" in result
    finally:
        shutdown_all_kernels()


# ==============================================================================
# 4. LocalTerminalBackend Tests
# ==============================================================================


def test_local_terminal_backend():
    backend = LocalTerminalBackend()
    assert backend.is_alive()

    stdout, stderr, code = backend.execute("echo HELLO_MONIKA", timeout=10.0)
    assert code == 0
    assert "HELLO_MONIKA" in stdout

    with tempfile.TemporaryDirectory() as tmp_dir:
        test_file = Path(tmp_dir) / "test_io.txt"
        assert backend.write_file(str(test_file), "Content Line 1\nContent Line 2\n")
        read_content = backend.read_file(str(test_file))
        assert "Content Line 1" in read_content


# ==============================================================================
# 5. Canonical MCP Dispatcher Allowlist Protocol Tests
# ==============================================================================


@pytest.mark.asyncio
async def test_mcp_server_dispatcher_protocol():
    dispatcher = MonikaMcpDispatcher(name="test-monika-mcp")

    # 1. Initialize
    init_resp = await dispatcher.handle_request({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init_resp is not None
    assert init_resp["id"] == 1
    assert init_resp["result"]["serverInfo"]["name"] == "test-monika-mcp"
    assert "tools" in init_resp["result"]["capabilities"]

    # 2. Tools list exposes safe READ/PURE_COMPUTE tools and denies dangerous / mutating tools
    list_resp = await dispatcher.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    assert list_resp is not None
    assert list_resp["id"] == 2
    tools = list_resp["result"]["tools"]
    assert len(tools) > 0
    tool_names = {t["name"] for t in tools}
    assert "monika_get_status" in tool_names
    assert "execute_code" not in tool_names
    assert "monika_execute_quant_calc" not in tool_names
    assert "propose_action" not in tool_names
    assert "terminal_interactive_open" not in tool_names

    # 3. Ping
    ping_resp = await dispatcher.handle_request({"jsonrpc": "2.0", "id": 3, "method": "ping", "params": {}})
    assert ping_resp is not None
    assert ping_resp["id"] == 3
    assert ping_resp["result"] == {}


# ==============================================================================
# 6. Interactive Tools Tests (Clarify, Kanban, ComputerUse)
# ==============================================================================


@pytest.mark.asyncio
async def test_clarify_tool():
    params = ClarifyInput(
        question="Select risk tolerance level?",
        options=["conservative", "moderate", "aggressive"],
        default_choice="moderate",
        urgency="medium",
    )
    result_str = await handle_clarify_with_user(params)
    parsed = json.loads(result_str)
    assert parsed["type"] == "clarification_request"
    assert parsed["question"] == "Select risk tolerance level?"
    assert "moderate" in parsed["options"]


@pytest.mark.asyncio
async def test_kanban_tool():
    add_param = KanbanBoardInput(
        action="add",
        title="Analyze EURUSD Liquidity Sweeps",
        column="backlog",
        priority="high",
        notes="Inspect 4H fair value gaps",
    )
    add_resp = await handle_manage_kanban_board(add_param)
    assert "successfully added" in add_resp

    list_param = KanbanBoardInput(action="list")
    list_resp = await handle_manage_kanban_board(list_param)
    assert "# Kanban Board Status" in list_resp
    assert "Analyze EURUSD Liquidity Sweeps" in list_resp


@pytest.mark.asyncio
async def test_computer_use_safeguards():
    from unittest.mock import AsyncMock, patch

    params = ComputerUseInput(action="mouse_move", coordinate=[-100, 999999])
    with patch(
        "monika.domain.risk.approval_hub.ApprovalHub.await_decision",
        new=AsyncMock(return_value=(True, "test-approved")),
    ):
        resp = await handle_computer_use(params)
    assert "out of screen bounds" in resp.lower() or "gui automation unavailable" in resp.lower()


def test_persistent_session_kernel_ast_sandbox_blocks_restricted_code():
    """Verify PersistentSessionKernel statically blocks restricted modules and calls via AST."""
    kernel = PersistentSessionKernel(session_id="test_security_sandbox", timeout_seconds=10.0)
    try:
        out_sub, ok_sub = kernel.execute("import subprocess\nsubprocess.run(['dir'])")
        assert not ok_sub
        assert "Security Violation" in out_sub
        assert "subprocess" in out_sub

        out_sock, ok_sock = kernel.execute("import socket\ns = socket.socket()")
        assert not ok_sock
        assert "Security Violation" in out_sock
        assert "socket" in out_sock

        out_eval, ok_eval = kernel.execute("eval('1 + 1')")
        assert not ok_eval
        assert "Security Violation" in out_eval
    finally:
        kernel.terminate()
