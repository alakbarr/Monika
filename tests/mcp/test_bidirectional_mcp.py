# ==============================================================================
# File: tests/mcp/test_bidirectional_mcp.py
# ==============================================================================

"""
Unit Test Suite for Stage 8:
Allowlisted Monika MCP Server & Dispatcher Protocol Compliance.
"""

import pytest

from monika.infrastructure.mcp.dispatcher import MonikaMcpDispatcher
from monika.infrastructure.mcp.protocol import LATEST_PROTOCOL_VERSION
from monika.infrastructure.mcp.server import MonikaMcpServer


@pytest.mark.asyncio
async def test_mcp_server_initialize_and_tool_list():
    server = MonikaMcpServer()

    init_req = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": LATEST_PROTOCOL_VERSION,
            "clientInfo": {"name": "test-client", "version": "1.0"},
        },
    }
    init_res = await server.handle_request(init_req)
    assert init_res is not None
    assert init_res["result"]["serverInfo"]["name"] == "monika-trading-server"
    assert "tools" in init_res["result"]["capabilities"]

    list_req = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
    list_res = await server.handle_request(list_req)
    assert list_res is not None
    tool_names = {t["name"] for t in list_res["result"]["tools"]}

    # Safe read-only market intelligence tools exposed; in-process RCE quant tool permanently removed
    assert "monika_get_status" in tool_names
    assert "monika_get_open_positions" in tool_names
    assert "monika_search_session_memory" in tool_names
    assert "monika_execute_quant_calc" not in tool_names


@pytest.mark.asyncio
async def test_mcp_server_blocks_removed_quant_calc_and_invalid_mode():
    server = MonikaMcpServer()

    call_req = {
        "jsonrpc": "2.0",
        "id": 3,
        "method": "tools/call",
        "params": {
            "name": "monika_execute_quant_calc",
            "arguments": {"code": "print(1)"},
        },
    }
    res = await server.handle_request(call_req)
    assert res is not None
    assert res["result"]["isError"] is True
    assert "Unknown MCP tool" in res["result"]["content"][0]["text"]

    dispatcher = MonikaMcpDispatcher()
    disp_res = await dispatcher.handle_request(call_req)
    assert disp_res is not None
    assert "error" in disp_res
    assert "not found or restricted" in disp_res["error"]["message"]
