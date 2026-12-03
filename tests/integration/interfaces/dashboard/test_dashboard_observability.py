# ==============================================================================
# File: tests/integration/interfaces/dashboard/test_dashboard_observability.py
# Description: Integration tests for RBAC, Config Editor, Sessions, and WebSockets
# ==============================================================================

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import starlette.websockets
from fastapi.testclient import TestClient
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.websockets import WebSocketDisconnect

from monika.infrastructure.database.models import TelegramConversation
from monika.interfaces.dashboard.api import app, set_dashboard_dependencies
from monika.interfaces.dashboard.rbac import Role, resolve_role


@pytest.fixture
def ws_client():
    return TestClient(app)


# ---------------------------------------------------------------------------
# Subphase 2A: RBAC Tests
# ---------------------------------------------------------------------------


def test_resolve_role_multi_keys(monkeypatch: pytest.MonkeyPatch):
    """Verify resolve_role parses DASHBOARD_API_KEYS correctly."""
    monkeypatch.setenv("DASHBOARD_API_KEYS", "admin:adm_key_123,operator:ops_key_456,viewer:view_key_789")
    monkeypatch.setenv("DASHBOARD_API_KEY", "")
    assert resolve_role("adm_key_123") == Role.ADMIN
    assert resolve_role("ops_key_456") == Role.OPERATOR
    assert resolve_role("view_key_789") == Role.VIEWER

    with pytest.raises(PermissionError):
        resolve_role("wrong_key")


def test_resolve_role_single_key_backward_compat(monkeypatch: pytest.MonkeyPatch):
    """Verify singular DASHBOARD_API_KEY maps to Role.ADMIN."""
    monkeypatch.setenv("DASHBOARD_API_KEYS", "")
    monkeypatch.setenv("DASHBOARD_API_KEY", "legacy_admin_key")
    assert resolve_role("legacy_admin_key") == Role.ADMIN
    with pytest.raises(PermissionError):
        resolve_role("bad_key")


def test_resolve_role_localhost_fallback(monkeypatch: pytest.MonkeyPatch):
    """Verify localhost viewer fallback fails closed unless MONIKA_ALLOW_LOCALHOST_VIEWER=true."""
    monkeypatch.setenv("DASHBOARD_API_KEYS", "")
    monkeypatch.setenv("DASHBOARD_API_KEY", "")
    monkeypatch.setenv("MONIKA_ALLOW_LOCALHOST_VIEWER", "false")
    with pytest.raises(PermissionError):
        resolve_role("", is_localhost=True)

    monkeypatch.setenv("MONIKA_ALLOW_LOCALHOST_VIEWER", "true")
    assert resolve_role("", is_localhost=True) == Role.VIEWER
    with pytest.raises(PermissionError):
        resolve_role("", is_localhost=False)


async def test_rbac_endpoint_enforcement(dashboard_async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch):
    """Verify endpoints enforce minimum role levels (viewer < operator < admin) against real DB."""
    monkeypatch.setenv("DASHBOARD_API_KEYS", "admin:adm_key,operator:ops_key,viewer:view_key")
    monkeypatch.setenv("DASHBOARD_API_KEY", "")

    res = await dashboard_async_client.post(
        "/api/v1/actions/trigger-cycle", headers={"X-API-Key": "view_key"}, json={"forced": True}
    )
    assert res.status_code == 403
    assert "operator" in res.json()["detail"].lower()

    res = await dashboard_async_client.post(
        "/api/v1/actions/trigger-cycle", headers={"X-API-Key": "ops_key"}, json={"forced": True}
    )
    assert res.status_code != 403

    res = await dashboard_async_client.post(
        "/api/v1/actions/override-risk", headers={"X-API-Key": "ops_key"}, json={"risk_percent_per_trade": 1.5}
    )
    assert res.status_code == 403
    assert "admin" in res.json()["detail"].lower()

    res = await dashboard_async_client.post(
        "/api/v1/actions/override-risk", headers={"X-API-Key": "adm_key"}, json={"risk_percent_per_trade": 1.5}
    )
    assert res.status_code == 200
    assert res.json()["status"] == "success"


# ---------------------------------------------------------------------------
# Subphase 2B: Config Management Tests
# ---------------------------------------------------------------------------


async def test_get_config_settings(
    dashboard_async_client: AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Verify GET /api/v1/config/settings returns valid settings dictionary and raw YAML."""
    cfg_file = tmp_path / "settings.yaml"
    cfg_file.write_text(
        "paper_trading:\n  enabled: true\ntrading:\n  risk:\n    max_daily_drawdown_percent: 3.0\n", encoding="utf-8"
    )
    monkeypatch.setenv("SETTINGS_PATH", str(cfg_file))

    res = await dashboard_async_client.get("/api/v1/config/settings")
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "success"
    assert isinstance(data["settings"], dict)
    assert "file_path" in data


async def test_get_config_schema(dashboard_async_client: AsyncClient):
    """Verify GET /api/v1/config/schema returns JSON schema for TradingAgentConfig."""
    res = await dashboard_async_client.get("/api/v1/config/schema")
    assert res.status_code == 200
    data = res.json()
    assert "properties" in data
    assert "trading" in data["properties"] or "risk" in data["properties"]


async def test_put_config_settings_validation_failure(
    dashboard_async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
):
    """Verify PUT /api/v1/config/settings rejects invalid configuration with 422."""
    monkeypatch.setenv("DASHBOARD_API_KEYS", "admin:adm_key")
    monkeypatch.setenv("DASHBOARD_API_KEY", "")

    invalid_payload = {
        "settings": {"trading": {"risk": {"max_daily_drawdown_percent": 99.0}}},
        "reason": "Test invalid config",
    }
    res = await dashboard_async_client.put(
        "/api/v1/config/settings", headers={"X-API-Key": "adm_key"}, json=invalid_payload
    )
    assert res.status_code == 422
    assert res.json()["status"] == "validation_error"


async def test_put_config_settings_success(
    dashboard_async_client: AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Verify PUT /api/v1/config/settings saves config, creates .bak, logs audit in real DB, and hot-reloads."""
    dummy_yaml = tmp_path / "settings.yaml"
    dummy_yaml.write_text("trading:\n  risk:\n    max_daily_drawdown_percent: 3.0\n", encoding="utf-8")

    mock_reloader = MagicMock()
    mock_reloader.check_and_reload.return_value = True
    set_dashboard_dependencies(risk_parameter_reloader=mock_reloader)

    monkeypatch.setenv("DASHBOARD_API_KEYS", "admin:adm_key")
    monkeypatch.setenv("DASHBOARD_API_KEY", "")
    monkeypatch.setenv("SETTINGS_PATH", str(dummy_yaml))

    valid_payload = {
        "settings": {
            "trading": {
                "risk": {
                    "max_daily_drawdown_percent": 4.0,
                    "max_weekly_drawdown_percent": 8.0,
                    "max_concurrent_positions": 5,
                }
            }
        },
        "reason": "Adjust drawdown limits",
    }

    res = await dashboard_async_client.put(
        "/api/v1/config/settings", headers={"X-API-Key": "adm_key"}, json=valid_payload
    )
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "success"
    assert data["reloaded"] is True
    assert os.path.exists(str(dummy_yaml) + ".bak")


async def test_put_config_settings_role_forbidden(dashboard_async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch):
    """Verify operator or viewer cannot edit configuration (Admin required)."""
    monkeypatch.setenv("DASHBOARD_API_KEYS", "admin:adm_key,operator:ops_key,viewer:view_key")
    res = await dashboard_async_client.put(
        "/api/v1/config/settings", headers={"X-API-Key": "ops_key"}, json={"settings": {}}
    )
    assert res.status_code == 403


# ---------------------------------------------------------------------------
# Subphase 2D: Sessions & Transcript Tests
# ---------------------------------------------------------------------------


async def test_list_sessions(dashboard_async_client: AsyncClient, db_session: AsyncSession):
    """Verify GET /api/v1/sessions queries and formats sessions from real DB."""
    now = datetime.now(timezone.utc)
    for i in range(4):
        db_session.add(
            TelegramConversation(
                telegram_user_id="dash:operator",
                role="user",
                message=f"msg {i}",
                timestamp=now,
            )
        )
    db_session.add(
        TelegramConversation(
            telegram_user_id="dash:operator",
            role="user",
            message="Hello agent",
            timestamp=datetime(2099, 1, 1, tzinfo=timezone.utc),
        )
    )
    await db_session.commit()

    res = await dashboard_async_client.get("/api/v1/sessions")
    assert res.status_code == 200
    items = res.json()
    assert len(items) == 1
    assert items[0]["session_id"] == "dash:operator"
    assert items[0]["source"] == "dashboard"
    assert items[0]["message_count"] == 5
    assert items[0]["last_message"] == "Hello agent"
    assert items[0]["last_role"] == "user"


async def test_get_session_messages(dashboard_async_client: AsyncClient, db_session: AsyncSession):
    """Verify GET /api/v1/sessions/{session_id}/messages returns transcript from real DB."""
    db_session.add(
        TelegramConversation(
            telegram_user_id="dash:admin",
            role="user",
            message="cek status",
            timestamp=datetime.now(timezone.utc),
        )
    )
    await db_session.commit()

    res = await dashboard_async_client.get("/api/v1/sessions/dash:admin/messages")
    assert res.status_code == 200
    msgs = res.json()
    assert len(msgs) == 1
    assert msgs[0]["message"] == "cek status"
    assert msgs[0]["role"] == "user"


async def test_get_auth_role(dashboard_async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch):
    """Verify GET /api/v1/auth/role returns resolved caller role."""
    monkeypatch.setenv("DASHBOARD_API_KEYS", "operator:ops_123")
    res = await dashboard_async_client.get("/api/v1/auth/role", headers={"X-API-Key": "ops_123"})
    assert res.status_code == 200
    assert res.json()["role"] == "operator"


# ---------------------------------------------------------------------------
# Subphase 2C: WebSocket Agent Chat Tests
# ---------------------------------------------------------------------------


def test_websocket_agent_chat_auth_and_messaging(ws_client: TestClient, monkeypatch: pytest.MonkeyPatch):
    """Verify /ws/agent-chat authentication and bidirectional interaction."""
    monkeypatch.setenv("DASHBOARD_API_KEYS", "operator:ops_key")
    monkeypatch.setenv("DASHBOARD_API_KEY", "")

    with pytest.raises(starlette.websockets.WebSocketDisconnect) as exc:
        with ws_client.websocket_connect("/ws/agent-chat", headers={"X-API-Key": "bad_key"}):
            pass
    assert exc.value.code == 1008

    with pytest.raises(starlette.websockets.WebSocketDisconnect) as exc_qp:
        with ws_client.websocket_connect("/ws/agent-chat?token=ops_key"):
            pass
    assert exc_qp.value.code == 1008

    with ws_client.websocket_connect("/ws/agent-chat", headers={"X-API-Key": "ops_key"}) as ws:
        init_msg = ws.receive_json()
        assert init_msg["type"] == "connection_established"
        assert init_msg["role"] == "operator"
        ws.send_text("ping")
        assert ws.receive_text() == "pong"


def test_websocket_handshake_authentication(ws_client: TestClient, monkeypatch: pytest.MonkeyPatch):
    """Verify WebSocket endpoints accept authentication via initial handshake message (H-13)."""
    monkeypatch.setenv("DASHBOARD_API_KEYS", "operator:ops_key")
    monkeypatch.setenv("DASHBOARD_API_KEY", "")

    with ws_client.websocket_connect("/ws/live-feed") as ws:
        ws.send_json({"type": "authenticate", "token": "ops_key"})
        init_msg = ws.receive_json()
        assert init_msg["type"] == "connection_established"
        assert init_msg["status"] == "connected"

    with ws_client.websocket_connect("/ws/agent-chat") as ws:
        ws.send_json({"type": "authenticate", "token": "ops_key"})
        init_msg = ws.receive_json()
        assert init_msg["type"] == "connection_established"
        assert init_msg["role"] == "operator"


def test_websocket_agent_chat_rbac_enforcement(ws_client: TestClient, monkeypatch: pytest.MonkeyPatch):
    """Verify viewer cannot send messages to agent chat (requires Operator/Admin) (H-12)."""
    monkeypatch.setenv("DASHBOARD_API_KEYS", "viewer:view_key,operator:ops_key")
    monkeypatch.setenv("DASHBOARD_API_KEY", "")

    with ws_client.websocket_connect("/ws/agent-chat", headers={"X-API-Key": "view_key"}) as ws:
        init_msg = ws.receive_json()
        assert init_msg["type"] == "connection_established"
        assert init_msg["role"] == "viewer"

        ws.send_json({"type": "message", "text": "hello agent"})
        err_msg = ws.receive_json()
        assert err_msg["type"] == "error"
        assert "Forbidden" in err_msg["message"]


async def test_override_risk_validation_bounds(dashboard_async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch):
    """Verify OverrideRiskRequest enforces ge/le bounds on risk parameters (H-15)."""
    monkeypatch.setenv("DASHBOARD_API_KEYS", "operator:ops_key")
    monkeypatch.setenv("DASHBOARD_API_KEY", "")

    for bad_payload in (
        {"risk_percent_per_trade": 10.0},
        {"risk_percent_per_trade": 0.05},
        {"max_daily_drawdown_percent": 25.0},
        {"max_daily_drawdown_percent": 0.2},
    ):
        res = await dashboard_async_client.post(
            "/api/v1/actions/override-risk", headers={"X-API-Key": "ops_key"}, json=bad_payload
        )
        assert res.status_code == 422


def test_websocket_agent_chat_disconnect_during_handshake_clean(ws_client: TestClient):
    """Verify client disconnecting during /ws/agent-chat handshake exits gracefully without ASGI exception."""
    with ws_client.websocket_connect("/ws/agent-chat") as ws:
        ws.close(1000)
    health_res = ws_client.get("/api/v1/health")
    assert health_res.status_code == 200


def test_websocket_live_feed_disconnect_during_handshake_clean(ws_client: TestClient):
    """Verify client disconnecting during /ws/live-feed handshake exits gracefully without ASGI exception."""
    from monika.interfaces.dashboard.routes.common import _active_websockets, _client_queues

    before_count = len(_active_websockets)
    before_queues = len(_client_queues)
    with ws_client.websocket_connect("/ws/live-feed") as ws:
        ws.close(1000)
    assert len(_active_websockets) <= before_count
    assert len(_client_queues) <= before_queues
    health_res = ws_client.get("/api/v1/health")
    assert health_res.status_code == 200


def test_websocket_ticket_query_param_instant_auth(ws_client: TestClient, monkeypatch: pytest.MonkeyPatch):
    """Verify ephemeral tickets passed via query param authenticate both WS feeds immediately."""
    monkeypatch.setenv("DASHBOARD_API_KEYS", "admin:adm_key,operator:ops_key")
    monkeypatch.setenv("DASHBOARD_API_KEY", "")

    res_ticket = ws_client.post("/api/v1/ws/ticket", headers={"X-API-Key": "adm_key"})
    assert res_ticket.status_code == 200
    ticket1 = res_ticket.json()["ticket"]

    with ws_client.websocket_connect(f"/ws/live-feed?ticket={ticket1}") as ws:
        init_msg = ws.receive_json()
        assert init_msg["type"] == "connection_established"
        assert init_msg["status"] == "connected"

    res_ticket2 = ws_client.post("/api/v1/ws/ticket", headers={"X-API-Key": "adm_key"})
    assert res_ticket2.status_code == 200
    ticket2 = res_ticket2.json()["ticket"]

    with ws_client.websocket_connect(f"/ws/agent-chat?ticket={ticket2}") as ws:
        init_msg2 = ws.receive_json()
        assert init_msg2["type"] == "connection_established"
        assert init_msg2["role"] == "admin"


def test_websocket_handshake_error_formatting_on_timeout(
    ws_client: TestClient, caplog, monkeypatch: pytest.MonkeyPatch
):
    """Verify that handshake timeout logs contain explicit error detail rather than empty string."""
    monkeypatch.setenv("DASHBOARD_API_KEYS", "admin:adm_key")
    monkeypatch.setenv("DASHBOARD_API_KEY", "")

    async def _fake_wait_for(fut, timeout=None):
        if asyncio.iscoroutine(fut):
            fut.close()
        raise asyncio.TimeoutError()

    with patch("asyncio.wait_for", side_effect=_fake_wait_for):
        with caplog.at_level(logging.WARNING):
            with contextlib.suppress(WebSocketDisconnect):
                with ws_client.websocket_connect("/ws/live-feed"):
                    pass

            assert any("timed out waiting for authenticate message" in record.message for record in caplog.records)


def test_websocket_expired_ticket_rejected_immediately_without_timeout(
    ws_client: TestClient, caplog, monkeypatch: pytest.MonkeyPatch
):
    """Expired or replayed ?ticket= without fallback credentials rejects 1008 pre-accept (no 10s timeout)."""
    monkeypatch.setenv("DASHBOARD_API_KEYS", "admin:adm_key")
    monkeypatch.setenv("DASHBOARD_API_KEY", "")

    for ep in ("/ws/live-feed?ticket=expired_or_invalid", "/ws/agent-chat?ticket=expired_or_invalid"):
        with caplog.at_level(logging.WARNING):
            with pytest.raises(starlette.websockets.WebSocketDisconnect) as exc:
                with ws_client.websocket_connect(ep):
                    pass
            assert exc.value.code == 1008
    assert not any("timed out waiting for authenticate message" in r.message for r in caplog.records)
