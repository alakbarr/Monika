# ==============================================================================
# File: tests/test_fase0_critical_fixes.py
# Description: Unit tests for Fase 0 Critical Bug Fixes & Integrations
# ==============================================================================

import datetime
import os
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from fastapi.testclient import TestClient

from tests.conftest import create_mock_async_session
from monika.interfaces.dashboard.api import app, set_dashboard_dependencies
from monika.interfaces.dashboard.rbac import Role
from monika.domain.risk.approval_hub import ApprovalHub
from monika.interfaces.telegram.bot import TelegramBot


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def test_backtest_rbac_protection(client):
    """Verify that backtest routes enforce RBAC Role permissions."""
    env = {
        "DASHBOARD_API_KEYS": "admin:adm_key,operator:ops_key,viewer:view_key",
        "DASHBOARD_API_KEY": "",
    }
    with patch.dict(os.environ, env):
        # 1. Viewer trying operator action (trigger backtest) -> 403
        res = client.post(
            "/api/v1/backtest/run",
            headers={"X-API-Key": "view_key"},
            json={"days": 7, "mode": "full", "initial_equity": 10000.0, "step_hours": 6},
        )
        assert res.status_code == 403
        assert "operator" in res.json()["detail"].lower()

        # 2. Operator role CAN trigger backtest POST
        with patch("monika.interfaces.dashboard.routes.backtest._execute_background_backtest"):
            res_post_ok = client.post(
                "/api/v1/backtest/run",
                headers={"X-API-Key": "ops_key"},
                json={"days": 7, "mode": "full", "initial_equity": 10000.0, "step_hours": 6},
            )
            assert res_post_ok.status_code == 200
            assert res_post_ok.json()["status"] == "queued"

        # 3. Viewer CAN access read endpoints
        with patch("monika.interfaces.dashboard.routes.backtest.get_session") as mock_get_sess:
            mock_sess = create_mock_async_session()
            mock_get_sess.return_value.__aenter__.return_value = mock_sess

            res_get = client.get("/api/v1/backtest/runs", headers={"X-API-Key": "view_key"})
            assert res_get.status_code == 200


@pytest.mark.asyncio
async def test_trade_confirm_approval_hub_synchronization():
    """Verify ApprovalHub request creation, rejection, and one-shot approval."""
    hub = ApprovalHub.get_instance()
    hub._requests.clear()

    req = hub.create_request(
        request_id="req_place_1",
        action="PLACE_ORDER",
        symbol="EURUSD",
        details={"symbol": "EURUSD", "volume": 0.1, "direction": "BUY"},
        ttl_seconds=60.0,
    )
    assert req.request_id in hub._requests
    assert req.status == "pending"

    ok_rej, _ = await hub.reject(req.request_id, operator="user", reason="Cancelled")
    assert ok_rej is True
    assert req.status == "rejected"

    req2 = hub.create_request(
        request_id="req_close_2",
        action="CLOSE_POSITION",
        symbol="GBPUSD",
        details={"ticket": 12345, "symbol": "GBPUSD"},
        ttl_seconds=60.0,
    )
    ok_app, _ = await hub.approve(req2.request_id, operator="dashboard")
    assert ok_app is True
    assert req2.status == "approved"


def test_telegram_dead_commands_registered():
    """Verify that override, regime, audit, and closeall are registered CommandHandlers."""
    bot = TelegramBot(settings={})
    app_mock = MagicMock()
    bot._app = app_mock

    bot._register_handlers()

    # Collect registered command names
    registered_cmds = []
    for call in app_mock.add_handler.call_args_list:
        handler = call[0][0]
        if hasattr(handler, "commands"):
            registered_cmds.extend(list(handler.commands))

    for cmd in ("override", "regime", "audit", "closeall"):
        assert cmd in registered_cmds, f"Command '{cmd}' not found in registered Telegram handlers"


@patch("monika.infrastructure.database.db.AsyncSessionLocal")
def test_get_risk_enriched_fields(mock_session_local, client):
    """Verify that /api/risk returns enriched metrics."""
    mock_session = create_mock_async_session()
    mock_session_local.return_value.__aenter__.return_value = mock_session

    mock_res_risk = MagicMock()
    r = MagicMock()
    r.date = datetime.datetime.now(datetime.timezone.utc)
    r.daily_pnl = 150.0
    r.daily_pnl_pct = 1.5
    r.current_drawdown = 0.5
    r.trading_paused = False
    r.reason = None
    mock_res_risk.scalar_one_or_none.return_value = r

    mock_res_closed = MagicMock()
    mock_res_closed.all.return_value = []

    mock_res_open = MagicMock()
    mock_res_open.scalars.return_value.all.return_value = []

    mock_session.execute = AsyncMock(side_effect=[mock_res_risk, mock_res_closed, mock_res_open])

    set_dashboard_dependencies(
        settings={"trading": {"risk": {"risk_percent_per_trade": 1.5, "max_concurrent_positions": 4}}},
    )

    with patch("monika.interfaces.dashboard.rbac.resolve_role", return_value=Role.VIEWER):
        res = client.get("/api/v1/risk")
        assert res.status_code == 200
        data = res.json()
        assert "margin_usage_pct" in data
        assert "total_open_risk_pct" in data
        assert "consecutive_losses" in data
        assert "max_consecutive_losses" in data
        assert "max_risk_pct" in data
        assert data["max_risk_pct"] == 1.5
        assert data["max_positions"] == 4
        assert "is_weekend" in data
