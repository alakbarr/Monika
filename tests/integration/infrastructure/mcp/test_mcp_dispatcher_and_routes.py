# ==============================================================================
# File: tests/analysis/mcp/test_mcp_dispatcher_and_routes.py
# ==============================================================================

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from httpx import AsyncClient, ASGITransport
from tests.conftest import create_mock_async_session
from monika.infrastructure.mcp.dispatcher import MonikaMcpDispatcher
from monika.interfaces.cli.subcommands.mcp import McpSubcommand
from monika.interfaces.dashboard.api import app


@pytest.fixture(autouse=True)
def mock_mcp_db_session():
    with patch("monika.infrastructure.database.db.get_session") as mock_get_session:
        mock_sess = create_mock_async_session()
        mock_sess.execute = AsyncMock(
            return_value=MagicMock(scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[]))))
        )
        mock_get_session.return_value.__aenter__.return_value = mock_sess
        yield mock_sess


@pytest.mark.asyncio
async def test_mcp_dispatcher_tool_list():
    dispatcher = MonikaMcpDispatcher()
    tools = dispatcher.get_tool_list()
    assert len(tools) > 0

    tool_names = {t["name"] for t in tools}
    # Verify built-in quant tools are included
    assert "monika_get_status" in tool_names
    assert "monika_get_open_positions" in tool_names
    assert "monika_get_macro_regime" in tool_names


@pytest.mark.asyncio
async def test_mcp_dispatcher_quant_call():
    dispatcher = MonikaMcpDispatcher()
    req = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "monika_get_status",
            "arguments": {},
        },
    }
    resp = await dispatcher.handle_request(req)
    assert resp is not None
    assert resp["id"] == 1
    assert "result" in resp
    content = resp["result"]["content"]
    assert "kill_switch" in content[0]["text"]
    assert "mode" in content[0]["text"]


@pytest.mark.asyncio
async def test_mcp_cli_subcommand_instantiation():
    subcmd = McpSubcommand()
    assert subcmd.name == "mcp"


@pytest.mark.asyncio
async def test_dashboard_mcp_routes(monkeypatch):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        # Unauthenticated / VIEWER access must be denied (fail-closed RBAC)
        denied_resp = await ac.get("/api/v1/mcp/tools")
        assert denied_resp.status_code in (401, 403)

        monkeypatch.setenv("DASHBOARD_API_KEY", "test-mcp-admin-key")
        auth_headers = {"X-API-Key": "test-mcp-admin-key"}

        # Test tools listing with ADMIN credentials
        resp = await ac.get("/api/v1/mcp/tools", headers=auth_headers)
        assert resp.status_code == 200
        data = resp.json()
        assert "tools" in data
        assert data["count"] > 0

        # Test JSON-RPC direct POST message with ADMIN credentials
        rpc_req = {
            "jsonrpc": "2.0",
            "id": 42,
            "method": "initialize",
            "params": {},
        }
        post_resp = await ac.post("/api/v1/mcp/messages", json=rpc_req, headers=auth_headers)
        assert post_resp.status_code == 200
        body = post_resp.json()
        assert body["id"] == 42
        assert body["result"]["serverInfo"]["name"] == "monika-agent"
