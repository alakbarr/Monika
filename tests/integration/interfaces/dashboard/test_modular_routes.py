# ==============================================================================
# File: tests/integration/interfaces/dashboard/test_modular_routes.py
# Description: Tests for Modular Dashboard Routers Structure & Integration
# ==============================================================================

from __future__ import annotations

from datetime import date, datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from monika.infrastructure.database.models import Position
from monika.interfaces.dashboard.api import app, resolve_dashboard_container
from monika.interfaces.dashboard.routes import (
    ClosePositionRequest,
    OverrideRiskRequest,
    TriggerCycleRequest,
    _safe_json,
    agents_router,
    all_routers,
    backtest_router,
    benchmark_actions_router,
    benchmark_router,
    config_budget_router,
    config_models_router,
    config_router,
    credentials_router,
    custom_backtest_router,
    custom_indicators_router,
    get_dashboard_dependency,
    intelligence_router,
    mcp_clients_router,
    mcp_router,
    memory_router,
    missions_router,
    observability_router,
    onboarding_router,
    orchestration_router,
    plugins_router,
    remote_devices_router,
    set_dashboard_dependencies,
    system_router,
    tokens_router,
    trace_search_router,
    trading_router,
    uploads_router,
    websocket_router,
)
from monika.interfaces.dashboard.routes.system import _parse_iso_datetime, get_health_diagnostics


_OWNER_HEADERS = {"X-API-Key": "test_adm_key"}


@pytest.fixture(autouse=True)
def _owner_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DASHBOARD_API_KEY", "test_adm_key")


def test_modular_routers_exported_and_mounted():
    """Verify all 26 routers are properly populated and included in all_routers."""
    assert len(all_routers) == 26
    assert orchestration_router in all_routers
    assert custom_indicators_router in all_routers
    assert missions_router in all_routers
    assert system_router in all_routers
    assert tokens_router in all_routers
    assert config_router in all_routers
    assert config_budget_router in all_routers
    assert config_models_router in all_routers
    assert agents_router in all_routers
    assert trading_router in all_routers
    assert observability_router in all_routers
    assert websocket_router in all_routers
    assert trace_search_router in all_routers
    assert backtest_router in all_routers
    assert custom_backtest_router in all_routers
    assert memory_router in all_routers
    assert intelligence_router in all_routers
    assert plugins_router in all_routers
    assert benchmark_router in all_routers
    assert benchmark_actions_router in all_routers
    assert mcp_router in all_routers
    assert mcp_clients_router in all_routers
    assert credentials_router in all_routers
    assert uploads_router in all_routers
    assert onboarding_router in all_routers
    assert remote_devices_router in all_routers


def test_dependency_injection_registry():
    """Verify dashboard dependency registration and retrieval via app.state.container (zero global dict)."""
    from monika.core.container import ServiceContainer

    mock_obj = object()
    set_dashboard_dependencies(test_dep=mock_obj)
    assert isinstance(app.state.container, ServiceContainer)
    assert app.state.container.get("test_dep") is mock_obj
    assert resolve_dashboard_container(app) is app.state.container
    assert get_dashboard_dependency("test_dep") is mock_obj
    assert get_dashboard_dependency("non_existent") is None


def test_safe_json_utility():
    """Verify _safe_json parses valid json and safely returns string or None."""
    assert _safe_json(None) is None
    assert _safe_json('{"key": "value"}') == {"key": "value"}
    assert _safe_json("[1, 2, 3]") == [1, 2, 3]
    assert _safe_json("invalid-json{") == "invalid-json{"


def test_request_models_validation():
    """Verify TriggerCycleRequest, OverrideRiskRequest, ClosePositionRequest instantiation."""
    cycle_req = TriggerCycleRequest(forced=True, reason="Unit test")
    assert cycle_req.forced is True
    assert cycle_req.reason == "Unit test"

    risk_req = OverrideRiskRequest(risk_percent_per_trade=1.5, max_daily_drawdown_percent=5.0)
    assert risk_req.risk_percent_per_trade == 1.5
    assert risk_req.max_daily_drawdown_percent == 5.0

    close_req = ClosePositionRequest(ticket=12345, reason="Testing close")
    assert close_req.ticket == 12345
    assert close_req.reason == "Testing close"


async def test_ping_endpoint_via_async_client(dashboard_async_client: AsyncClient):
    """Verify /api/v1/ping responds via AsyncClient."""
    response = await dashboard_async_client.get("/api/v1/ping")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "pong"
    assert "timestamp" in data


async def test_context_tracker_endpoint(dashboard_async_client: AsyncClient):
    """Verify /api/v1/tokens/context-tracker responds with accumulator metrics."""
    assert (await dashboard_async_client.get("/api/v1/tokens/context-tracker")).status_code == 401
    response = await dashboard_async_client.get("/api/v1/tokens/context-tracker", headers=_OWNER_HEADERS)
    assert response.status_code == 200
    data = response.json()
    assert "used_tokens" in data
    assert "max_context_window" in data
    assert "utilization_ratio" in data


async def test_steer_endpoint(dashboard_async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch):
    """Verify /api/actions/steer accepts SteerRequest and persists directive to real DB."""
    monkeypatch.setenv("DASHBOARD_API_KEY", "test_adm_key")
    response = await dashboard_async_client.post(
        "/api/v1/actions/steer",
        headers={"X-API-Key": "test_adm_key"},
        json={"message": "Focus on DXY correlation during NFP", "mode": "steer", "symbols": ["EURUSD"]},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "steered"
    assert data["mode"] == "steer"


async def test_calendar_upcoming_endpoint(dashboard_async_client: AsyncClient):
    """Verify /api/calendar/upcoming responds with event list."""
    response = await dashboard_async_client.get("/api/v1/calendar/upcoming", headers=_OWNER_HEADERS)
    assert response.status_code == 200
    assert isinstance(response.json(), list)


async def test_skills_catalog_endpoint(dashboard_async_client: AsyncClient):
    """Verify /api/skills responds with skills list."""
    with (
        patch("monika.interfaces.dashboard.routes.intelligence.list_skills", return_value=["test_skill"]),
        patch(
            "monika.interfaces.dashboard.routes.intelligence.get_skill_metadata", return_value={"description": "Test"}
        ),
    ):
        response = await dashboard_async_client.get("/api/v1/skills", headers=_OWNER_HEADERS)
        assert response.status_code == 200
        data = response.json()
        assert "skills" in data
        assert data["total"] == 1


def test_modify_position_request_model():
    """Verify ModifyPositionRequest instantiation."""
    from monika.interfaces.dashboard.routes import ModifyPositionRequest

    req = ModifyPositionRequest(sl=1.0550, tp=1.0850, comment="Test update")
    assert req.sl == 1.0550
    assert req.tp == 1.0850
    assert req.comment == "Test update"


async def test_modify_position_endpoint(
    dashboard_async_client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
):
    """Verify POST /api/positions/{ticket}/modify updates real Position SL/TP in SQLite."""
    monkeypatch.setenv("DASHBOARD_API_KEY", "test_adm_key")
    pos = Position(
        mt5_ticket=99999,
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.0500,
        sl=1.0500,
        tp=1.0800,
        status="open",
        is_paper=True,
    )
    db_session.add(pos)
    await db_session.commit()

    response = await dashboard_async_client.post(
        "/api/v1/positions/99999/modify",
        headers={"X-API-Key": "test_adm_key"},
        json={"sl": 1.0550, "tp": 1.0850, "comment": "Tighter SL"},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "success"
    await db_session.refresh(pos)
    assert pos.sl == 1.0550
    assert pos.tp == 1.0850


async def test_market_indicators_endpoint(dashboard_async_client: AsyncClient):
    """Verify GET /api/market/indicators/{symbol} returns snapshot."""
    with patch(
        "monika.application.services.technical_indicator_service.TechnicalIndicatorService.get_snapshot",
        return_value={"RSI_14": 55.4},
    ):
        response = await dashboard_async_client.get(
            "/api/v1/market/indicators/EURUSD?timeframe=H1", headers=_OWNER_HEADERS
        )
        assert response.status_code == 200
        data = response.json()
        assert data["symbol"] == "EURUSD"
        assert data["timeframe"] == "H1"
        assert "indicators" in data


async def test_market_structure_endpoint(dashboard_async_client: AsyncClient):
    """Verify GET /api/market/structure/{symbol} returns structure levels."""
    response = await dashboard_async_client.get("/api/v1/market/structure/EURUSD?timeframe=H4", headers=_OWNER_HEADERS)
    assert response.status_code == 200
    data = response.json()
    assert data["symbol"] == "EURUSD"
    assert data["timeframe"] == "H4"
    assert "order_blocks" in data
    assert "structure_breaks" in data
    assert "fair_value_gaps" in data


async def test_trade_trajectories_endpoint(dashboard_async_client: AsyncClient):
    """Verify GET /api/observability/trajectories returns records from TradeTrajectoryLogger."""
    with patch(
        "monika.application.benchmark.trade_trajectory_logger.TradeTrajectoryLogger.load_recent_trajectories",
        return_value=[{"symbol": "EURUSD", "decision": "BUY", "ticket": 12345, "timestamp": "2026-09-24T00:00:00Z"}],
    ):
        response = await dashboard_async_client.get(
            "/api/v1/observability/trajectories?limit=10", headers=_OWNER_HEADERS
        )
        assert response.status_code == 200
        data = response.json()
        assert data["total"] == 1
        assert len(data["trajectories"]) == 1
        assert data["trajectories"][0]["symbol"] == "EURUSD"


async def test_cycle_decision_lineage_endpoint(dashboard_async_client: AsyncClient):
    """Verify GET /api/observability/cycles/{cycle_id}/lineage returns event provenance and integrity."""
    mock_event_log = MagicMock()
    mock_event_log.reconstruct_cycle.return_value = {
        "cycle_id": "cycle-test-1",
        "total_events": 2,
        "events": [
            {"seq": 1, "event_type": "cycle/start", "chain_hash": "hash1"},
            {"seq": 2, "event_type": "order/fill", "chain_hash": "hash2", "source_event_seqs": [1]},
        ],
        "start_time": "2026-09-24T00:00:00Z",
        "end_time": "2026-09-24T00:05:00Z",
    }
    mock_event_log.verify_cycle_integrity.return_value = (True, None)
    mock_event_log.trace_decision_lineage.return_value = []

    with patch("monika.core.telemetry.trading_cycle_event_log.get_cycle_event_log", return_value=mock_event_log):
        response = await dashboard_async_client.get(
            "/api/v1/observability/cycles/cycle-test-1/lineage?target_seq=2", headers=_OWNER_HEADERS
        )
        assert response.status_code == 200
        data = response.json()
        assert data["cycle_id"] == "cycle-test-1"
        assert data["integrity_valid"] is True
        assert data["total_events"] == 2


def test_parse_iso_datetime_helper():
    """Verify _parse_iso_datetime handles strings, dates, datetimes, and None safely."""
    assert _parse_iso_datetime(None) is None
    assert _parse_iso_datetime("invalid-date") is None

    dt1 = _parse_iso_datetime("2026-10-09 03:00:09.291433")
    assert dt1 is not None
    assert dt1.year == 2026 and dt1.month == 10 and dt1.day == 9
    assert dt1.tzinfo == timezone.utc

    dt2 = _parse_iso_datetime("2026-10-09T03:00:09Z")
    assert dt2 is not None
    assert dt2.tzinfo == timezone.utc

    d = date(2026, 10, 8)
    dt3 = _parse_iso_datetime(d)
    assert dt3 is not None
    assert dt3.date() == d

    now = datetime(2026, 10, 9, 12, 0, 0)
    dt4 = _parse_iso_datetime(now)
    assert dt4 is not None
    assert dt4.tzinfo == timezone.utc


@pytest.mark.asyncio
async def test_health_diagnostics_with_raw_string_timestamps():
    """Verify get_health_diagnostics succeeds without AttributeError when DB returns raw strings."""
    mock_conn = AsyncMock()

    class FakeScalarResult:
        def __init__(self, val):
            self._val = val

        def scalar_one_or_none(self):
            return self._val

    async def fake_execute(stmt):
        sql = str(stmt)
        if "activity_log" in sql and "analysis" in sql:
            return FakeScalarResult("2026-10-03 02:46:16.850621")
        if "activity_log" in sql and "scraping" in sql:
            return FakeScalarResult("2026-10-03 02:30:00.000000")
        if "news_items" in sql:
            return FakeScalarResult("2026-10-09 03:00:09.291433")
        if "economic_calendar" in sql:
            return FakeScalarResult("2026-10-09 03:05:00.000000")
        if "vix_data" in sql:
            return FakeScalarResult("2026-10-08 00:00:00.000000")
        if "cot_report" in sql:
            return FakeScalarResult("2026-09-29 00:00:00.000000")
        if "system_config" in sql:
            return FakeScalarResult('{"total_usd_ytd": 12.34}')
        return FakeScalarResult(1)

    mock_conn.execute.side_effect = fake_execute

    mock_engine = MagicMock()
    mock_engine.connect.return_value.__aenter__.return_value = mock_conn

    with patch("monika.infrastructure.database.db.get_engine", return_value=mock_engine):
        diag = await get_health_diagnostics()
        assert diag["status"] == "ok"
        assert diag["last_analysis_cycle"] is not None
        assert "2026-10-03" in diag["last_analysis_cycle"]
        assert diag["last_scraper_run"] is not None
        assert "2026-10-03" in diag["last_scraper_run"]
        assert diag["data_freshness"]["news_hours_old"] is not None
        assert diag["data_freshness"]["calendar_hours_old"] is not None
        assert diag["data_freshness"]["vix_days_old"] is not None
        assert diag["data_freshness"]["cot_days_old"] is not None
        assert diag["api_cost_ytd_usd"] == 12.34
