# ==============================================================================
# File: tests/gateway/test_gateway_and_api_server.py
# ==============================================================================

"""
Unit Test Suite for Phase 5:
OpenAI-Compatible Chat Completions API Server (/v1/chat/completions) & Security.
"""

from unittest.mock import AsyncMock, MagicMock, patch

from httpx import ASGITransport, AsyncClient
import pytest

from monika.interfaces.gateway.api_server import app as api_server_app


@pytest.mark.asyncio
async def test_api_server_health_and_models():
    transport = ASGITransport(app=api_server_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res_health = await client.get("/health")
        assert res_health.status_code == 200
        health_data = res_health.json()
        assert health_data["status"] == "healthy"
        assert health_data["two_plane_fortress"] == "active"

        res_models = await client.get("/v1/models")
        assert res_models.status_code == 200
        models_data = res_models.json()
        assert models_data["object"] == "list"
        model_ids = {m["id"] for m in models_data["data"]}
        assert "monika-trader" in model_ids
        assert "claude-sonnet-5" in model_ids
        assert "gemini-3.8-flash" in model_ids


@pytest.mark.asyncio
async def test_api_server_chat_completions_non_streaming():
    transport = ASGITransport(app=api_server_app)
    mock_agent = MagicMock()
    mock_agent.handle = AsyncMock(return_value=("Monika Trading Intelligence: USDJPY Analisis complete.", None))
    with (
        patch.dict("os.environ", {"DASHBOARD_API_KEY": "test-gw-key"}),
        patch("monika.interfaces.gateway.api_server.get_default_chat_agent", return_value=mock_agent),
    ):
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            req_body = {
                "model": "monika-trader",
                "messages": [
                    {"role": "system", "content": "You are Monika AI trading system."},
                    {"role": "user", "content": "Analyze USDJPY liquidity levels."},
                ],
                "stream": False,
            }
            res = await client.post("/v1/chat/completions", json=req_body, headers={"X-API-Key": "test-gw-key"})
            assert res.status_code == 200
            data = res.json()
            assert data["object"] == "chat.completion"
            assert data["model"] == "monika-trader"
            assert len(data["choices"]) == 1
            assert len(data["choices"][0]["message"]["content"]) > 0
            content = data["choices"][0]["message"]["content"]
            assert "Monika Trading Intelligence" in content or "USDJPY" in content or "Analisis" in content
            assert "usage" in data


@pytest.mark.asyncio
async def test_api_server_chat_completions_streaming():
    transport = ASGITransport(app=api_server_app)
    mock_agent = MagicMock()
    mock_agent.handle = AsyncMock(return_value=("Monika Trading Intelligence: Streamed market overview.", None))
    with (
        patch.dict("os.environ", {"DASHBOARD_API_KEY": "test-gw-key"}),
        patch("monika.interfaces.gateway.api_server.get_default_chat_agent", return_value=mock_agent),
    ):
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            req_body = {
                "model": "monika-trader",
                "messages": [
                    {"role": "user", "content": "Stream market overview."},
                ],
                "stream": True,
            }
            res = await client.post("/v1/chat/completions", json=req_body, headers={"X-API-Key": "test-gw-key"})
            assert res.status_code == 200
            assert "text/event-stream" in res.headers["content-type"]

            text_content = res.text
            lines = [line.strip() for line in text_content.split("\n") if line.strip()]
            assert any(line.startswith("data: {") for line in lines)
            assert "data: [DONE]" in lines


@pytest.mark.asyncio
async def test_api_server_custom_runner_dispatch():
    from monika.interfaces.gateway.api_server import set_agent_runner

    async def mock_pipeline(session_id: str, user_text: str, metadata: dict) -> str:
        return f"Custom pipeline answered: {user_text}"

    set_agent_runner(mock_pipeline)
    try:
        transport = ASGITransport(app=api_server_app)
        with patch.dict("os.environ", {"DASHBOARD_API_KEY": "test-gw-key"}):
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                req_body = {
                    "model": "monika-trader",
                    "messages": [{"role": "user", "content": "Hello Monika"}],
                    "stream": False,
                }
                res = await client.post("/v1/chat/completions", json=req_body, headers={"X-API-Key": "test-gw-key"})
                assert res.status_code == 200
                data = res.json()
                assert data["choices"][0]["message"]["content"] == "Custom pipeline answered: Hello Monika"
    finally:
        set_agent_runner(None)


@pytest.mark.asyncio
async def test_api_server_chat_completions_api_key_auth(monkeypatch):
    monkeypatch.setenv("DASHBOARD_API_KEY", "secret-test-key-12345")
    mock_agent = MagicMock()
    mock_agent.handle = AsyncMock(return_value=("Authenticated response.", None))

    with patch("monika.interfaces.gateway.api_server.get_default_chat_agent", return_value=mock_agent):
        transport = ASGITransport(app=api_server_app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            req_body = {
                "model": "monika-trader",
                "messages": [{"role": "user", "content": "Ping with key"}],
            }

            res_fail = await client.post("/v1/chat/completions", json=req_body)
            assert res_fail.status_code == 401
            assert "Unauthorized" in res_fail.json()["detail"]

            res_ok = await client.post(
                "/v1/chat/completions",
                json=req_body,
                headers={"Authorization": "Bearer secret-test-key-12345"},
            )
            assert res_ok.status_code == 200
            assert "Authenticated response." in res_ok.json()["choices"][0]["message"]["content"]


def test_dashboard_ws_terminal_security_and_gateway_isolation(monkeypatch: pytest.MonkeyPatch):
    from starlette.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    from monika.interfaces.dashboard.api import app as dashboard_app
    from monika.interfaces.dashboard.ws_ticket import get_ws_ticket_manager

    # Standalone gateway app must NOT expose fake /ws/terminal
    assert "/ws/terminal" not in {getattr(r, "path", "") for r in api_server_app.routes}

    client = TestClient(dashboard_app)
    monkeypatch.delenv("MONIKA_ENABLE_WEB_PTY", raising=False)
    ticket_disabled = get_ws_ticket_manager().create_ticket(role="admin")
    with pytest.raises(WebSocketDisconnect) as exc_disabled:
        with client.websocket_connect("/ws/terminal", headers={"X-WS-Ticket": ticket_disabled}):
            pass
    assert exc_disabled.value.code == 1008

    monkeypatch.setenv("MONIKA_ENABLE_WEB_PTY", "true")
    with pytest.raises(WebSocketDisconnect) as exc_origin:
        with client.websocket_connect("/ws/terminal", headers={"origin": "http://malicious-site.com"}):
            pass
    assert exc_origin.value.code == 1008

    with pytest.raises(WebSocketDisconnect) as exc_no_auth:
        with client.websocket_connect("/ws/terminal"):
            pass
    assert exc_no_auth.value.code == 1008
