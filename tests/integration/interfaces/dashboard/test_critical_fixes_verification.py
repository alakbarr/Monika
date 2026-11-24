# ==============================================================================
# File: tests/integration/interfaces/dashboard/test_critical_fixes_verification.py
# Description: Integration tests for Fase 0 Critical Bug Fixes & Integrations
# ==============================================================================

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from monika.domain.risk.approval_hub import ApprovalHub
from monika.infrastructure.database.models import RiskState
from monika.interfaces.dashboard.api import set_dashboard_dependencies
from monika.interfaces.telegram.bot import TelegramBot


async def test_backtest_rbac_protection(dashboard_async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch):
    """Verify that backtest routes enforce RBAC Role permissions."""
    monkeypatch.setenv("DASHBOARD_API_KEYS", "admin:adm_key,operator:ops_key,viewer:view_key")
    monkeypatch.setenv("DASHBOARD_API_KEY", "")

    res = await dashboard_async_client.post(
        "/api/v1/backtest/run",
        headers={"X-API-Key": "view_key"},
        json={"days": 7, "mode": "full", "initial_equity": 10000.0, "step_hours": 6},
    )
    assert res.status_code == 403
    assert "operator" in res.json()["detail"].lower()

    with patch("fastapi.BackgroundTasks.add_task"):
        res_post_ok = await dashboard_async_client.post(
            "/api/v1/backtest/run",
            headers={"X-API-Key": "ops_key"},
            json={"days": 7, "mode": "full", "initial_equity": 10000.0, "step_hours": 6},
        )
        assert res_post_ok.status_code == 200
        assert res_post_ok.json()["status"] == "queued"

    res_get = await dashboard_async_client.get("/api/v1/backtest/runs", headers={"X-API-Key": "view_key"})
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

    registered_cmds = []
    for call in app_mock.add_handler.call_args_list:
        handler = call[0][0]
        if hasattr(handler, "commands"):
            registered_cmds.extend(list(handler.commands))

    for cmd in ("override", "regime", "audit", "closeall"):
        assert cmd in registered_cmds, f"Command '{cmd}' not found in registered Telegram handlers"


async def test_get_risk_enriched_fields(
    dashboard_async_client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
):
    """Verify that /api/risk returns enriched metrics from real SQLite DB."""
    monkeypatch.setenv("DASHBOARD_API_KEYS", "viewer:view_key")
    db_session.add(
        RiskState(
            date=datetime.now(timezone.utc),
            daily_pnl=150.0,
            current_drawdown=0.5,
            starting_equity=10000.0,
            trading_paused=False,
            reason=None,
        )
    )
    await db_session.commit()

    set_dashboard_dependencies(
        settings={"trading": {"risk": {"risk_percent_per_trade": 1.5, "max_concurrent_positions": 4}}},
    )

    res = await dashboard_async_client.get("/api/v1/risk", headers={"X-API-Key": "view_key"})
    assert res.status_code == 200
    data = res.json()
    assert "margin_usage_pct" in data
    assert "total_open_risk_pct" in data
    assert "consecutive_losses" in data
    assert "max_consecutive_losses" in data
    assert data["max_risk_pct"] == 1.5
    assert data["max_positions"] == 4
    assert "is_weekend" in data
