from tests.conftest import create_mock_async_session

"""
Unit tests for Backtest Dashboard API endpoints (/api/backtest/*).
"""
import os
import pytest
from datetime import datetime, timezone
from fastapi.testclient import TestClient
from unittest.mock import AsyncMock, patch, MagicMock

from monika.interfaces.dashboard.api import app
from monika.infrastructure.database.models import BacktestRun, BacktestTrade

client = TestClient(app, headers={"X-API-Key": "test_adm_key"})


@pytest.fixture(autouse=True)
def _owner_api_key(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DASHBOARD_API_KEY", "test_adm_key")


def test_list_backtest_runs():
    """Verify GET /api/backtest/runs returns list of historical backtest runs."""
    mock_run = BacktestRun(
        id=1,
        mode="full",
        start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),
        end_date=datetime(2026, 2, 1, tzinfo=timezone.utc),
        step_hours=6,
        initial_equity=10000.0,
        final_equity=11250.0,
        total_trades=20,
        win_rate=65.0,
        profit_factor=2.1,
        sharpe_ratio=1.85,
        max_drawdown_pct=4.2,
        created_at=datetime(2026, 2, 2, tzinfo=timezone.utc),
    )

    mock_session = create_mock_async_session()
    mock_res = MagicMock()
    mock_res.scalars.return_value.all.return_value = [mock_run]
    mock_session.execute = AsyncMock(return_value=mock_res)

    with patch("monika.infrastructure.database.db.get_session") as mock_get_session:
        mock_get_session.return_value.__aenter__.return_value = mock_session

        resp = client.get("/api/v1/backtest/runs")
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] == 1
        assert len(data["runs"]) == 1
        assert data["runs"][0]["id"] == 1
        assert data["runs"][0]["mode"] == "full"
        assert data["runs"][0]["win_rate"] == 65.0


def test_get_backtest_run_details():
    """Verify GET /api/backtest/runs/{run_id} returns run telemetry and associated trades."""
    mock_run = BacktestRun(
        id=42,
        mode="replay",
        start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),
        end_date=datetime(2026, 2, 1, tzinfo=timezone.utc),
        step_hours=6,
        initial_equity=10000.0,
        final_equity=10500.0,
        total_trades=1,
        win_rate=100.0,
        profit_factor=99.0,
        sharpe_ratio=2.4,
        max_drawdown_pct=1.5,
        created_at=datetime(2026, 2, 2, tzinfo=timezone.utc),
    )

    mock_trade = BacktestTrade(
        id=101,
        run_id=42,
        symbol="EURUSD",
        direction="buy",
        entry_time=datetime(2026, 1, 5, tzinfo=timezone.utc),
        entry_price=1.1000,
        exit_time=datetime(2026, 1, 5, 4, tzinfo=timezone.utc),
        exit_price=1.1050,
        exit_reason="tp_hit",
        pnl_pips=50.0,
        pnl_pct=5.0,
        executed_lots=0.5,
        confidence=85.0,
        rationale="Confluence test",
    )

    mock_session = create_mock_async_session()
    mock_session.get = AsyncMock(return_value=mock_run)
    mock_res = MagicMock()
    mock_res.scalars.return_value.all.return_value = [mock_trade]
    mock_session.execute = AsyncMock(return_value=mock_res)

    with patch("monika.infrastructure.database.db.get_session") as mock_get_session:
        mock_get_session.return_value.__aenter__.return_value = mock_session

        resp = client.get("/api/v1/backtest/runs/42")
        assert resp.status_code == 200
        data = resp.json()
        assert data["run"]["id"] == 42
        assert data["trades_count"] == 1
        assert data["trades"][0]["symbol"] == "EURUSD"
        assert data["trades"][0]["pnl_pct"] == 5.0


def test_trigger_backtest_run():
    """Verify POST /api/backtest/run queues a background backtest execution."""
    with patch.dict(os.environ, {"DASHBOARD_API_KEY": "test_adm_key"}):
        with patch("fastapi.BackgroundTasks.add_task"):
            resp = client.post(
                "/api/v1/backtest/run",
                headers={"X-API-Key": "test_adm_key"},
                json={"days": 14, "mode": "full", "initial_equity": 20000.0, "step_hours": 4},
            )
            assert resp.status_code == 200
            data = resp.json()
            assert data["status"] == "queued"
            assert "14 days" in data["message"]


def test_list_and_detail_backtest_runs_with_in_progress_null_metrics():
    """Verify in-progress backtest runs with NULL metrics and open trades return HTTP 200 (never 500)."""
    in_progress_run = BacktestRun(
        id=1060,
        mode="full",
        start_date=datetime(2026, 10, 1, tzinfo=timezone.utc),
        end_date=datetime(2026, 10, 30, tzinfo=timezone.utc),
        step_hours=6,
        initial_equity=10000.0,
        final_equity=None,
        total_trades=None,
        win_rate=None,
        profit_factor=None,
        sharpe_ratio=None,
        max_drawdown_pct=None,
        created_at=datetime(2026, 10, 30, tzinfo=timezone.utc),
    )
    open_trade = BacktestTrade(
        id=202,
        run_id=1060,
        symbol="XAUUSD",
        direction="buy",
        entry_time=datetime(2026, 10, 15, tzinfo=timezone.utc),
        entry_price=2650.0,
        exit_time=None,
        exit_price=None,
        exit_reason=None,
        pnl_pips=None,
        pnl_pct=None,
        executed_lots=None,
        confidence=None,
        rationale=None,
    )

    mock_session = create_mock_async_session()
    mock_runs_res = MagicMock()
    mock_runs_res.scalars.return_value.all.return_value = [in_progress_run]
    mock_trades_res = MagicMock()
    mock_trades_res.scalars.return_value.all.return_value = [open_trade]
    mock_session.get = AsyncMock(return_value=in_progress_run)

    with patch("monika.infrastructure.database.db.get_session") as mock_get_session:
        mock_get_session.return_value.__aenter__.return_value = mock_session

        mock_session.execute = AsyncMock(return_value=mock_runs_res)
        resp_list = client.get("/api/v1/backtest/runs")
        assert resp_list.status_code == 200
        run_payload = resp_list.json()["runs"][0]
        assert run_payload["id"] == 1060
        assert run_payload["final_equity"] is None
        assert run_payload["total_trades"] is None
        assert run_payload["profit_factor"] is None
        assert run_payload["sharpe_ratio"] is None
        assert run_payload["max_drawdown_pct"] is None

        mock_session.execute = AsyncMock(return_value=mock_trades_res)
        resp_detail = client.get("/api/v1/backtest/runs/1060")
        assert resp_detail.status_code == 200
        trade_payload = resp_detail.json()["trades"][0]
        assert trade_payload["exit_price"] is None
        assert trade_payload["exit_reason"] is None
        assert trade_payload["executed_lots"] is None
