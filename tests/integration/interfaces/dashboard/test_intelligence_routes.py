# ==============================================================================
# File: tests/integration/interfaces/dashboard/test_intelligence_routes.py
# Description: Integration tests for Intelligence & Discovery API Endpoints
# ==============================================================================

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from monika.infrastructure.database.models import (
    CentralBankRateExpectation,
    FedWatchProbability,
    SystemConfig,
    TreasuryYield,
)
from monika.interfaces.dashboard.api import app
from monika.interfaces.dashboard.routes.intelligence import intelligence_router


@pytest.fixture
async def client(real_db_factory, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DASHBOARD_API_KEY", "test_adm_key")
    transport = ASGITransport(app=app, client=("127.0.0.1", 50000))
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
        headers={"X-API-Key": "test_adm_key"},
    ) as ac:
        yield ac


def test_intelligence_router_routes_registered():
    """Verify all intelligence endpoints exist in the router."""
    routes = [r.path for r in intelligence_router.routes]
    assert "/api/v1/calendar/events" in routes
    assert "/api/v1/calendar/upcoming" in routes
    assert "/api/v1/market/cot" in routes
    assert "/api/v1/news/classified" in routes
    assert "/api/v1/news/sentiment" in routes
    assert "/api/v1/skills" in routes
    assert "/api/v1/reports/tearsheet/latest" in routes
    assert "/api/v1/market/fedwatch" in routes
    assert "/api/v1/market/yields" in routes
    assert "/api/v1/market/fear-greed" in routes
    assert "/api/v1/market/sentiment-composite" in routes


async def test_get_calendar_events_real_db(client: AsyncClient):
    """Test calendar events endpoint returns expected list structure."""
    response = await client.get("/api/v1/calendar/events?days_ahead=7")
    assert response.status_code == 200
    assert isinstance(response.json(), list)


async def test_get_upcoming_calendar_real_db(client: AsyncClient):
    """Test upcoming calendar events endpoint."""
    response = await client.get("/api/v1/calendar/upcoming?hours_ahead=24")
    assert response.status_code == 200
    assert isinstance(response.json(), list)


async def test_get_cot_data_real_db(client: AsyncClient):
    """Test COT data endpoint."""
    response = await client.get("/api/v1/market/cot?symbol=EURUSD")
    assert response.status_code == 200
    assert isinstance(response.json(), list)


async def test_get_classified_news_real_db(client: AsyncClient):
    """Test classified news endpoint."""
    response = await client.get("/api/v1/news/classified?limit=10")
    assert response.status_code == 200
    assert isinstance(response.json(), list)


async def test_get_news_sentiment_real_db(client: AsyncClient):
    """Test news sentiment breakdown."""
    response = await client.get("/api/v1/news/sentiment?hours=24")
    assert response.status_code == 200
    data = response.json()
    assert "total_articles" in data
    assert "currencies" in data


async def test_get_skills_endpoint(client: AsyncClient):
    """Test /api/skills endpoint."""
    response = await client.get("/api/v1/skills")
    assert response.status_code == 200
    data = response.json()
    assert "skills" in data
    assert "total" in data
    assert isinstance(data["skills"], list)


async def test_get_plugins_endpoint(client: AsyncClient):
    """Test /api/plugins endpoint."""
    response = await client.get("/api/v1/plugins")
    assert response.status_code == 200
    data = response.json()
    assert "plugins" in data
    assert "total" in data
    assert isinstance(data["plugins"], list)


async def test_get_latest_tearsheet_real_db(client: AsyncClient):
    """Test /api/reports/tearsheet/latest endpoint when no outcomes exist."""
    response = await client.get("/api/v1/reports/tearsheet/latest")
    assert response.status_code == 200
    data = response.json()
    assert "total_trades" in data
    assert data["total_trades"] == 0
    assert data["initial_equity"] == 10000.0


async def test_get_market_fedwatch_real_db(client: AsyncClient):
    """Test /api/market/fedwatch endpoint."""
    response = await client.get("/api/v1/market/fedwatch")
    assert response.status_code == 200
    data = response.json()
    assert "fedwatch" in data
    assert "central_banks" in data
    assert isinstance(data["fedwatch"], list)
    assert isinstance(data["central_banks"], list)


async def test_get_market_yields_real_db(client: AsyncClient):
    """Test /api/market/yields endpoint."""
    response = await client.get("/api/v1/market/yields")
    assert response.status_code == 200
    data = response.json()
    assert "treasury_yields" in data
    assert "spread_2s10s" in data
    assert "is_inverted" in data
    assert "global_bonds" in data
    assert isinstance(data["treasury_yields"], list)


async def test_get_market_yields_tenor_ordering(client: AsyncClient, db_session: AsyncSession):
    """Verify that US Treasury yields are sorted in maturity order (1M -> 30Y) instead of alphabetically."""
    now = datetime.now(timezone.utc)
    for tenor, yld in [("10Y", 4.25), ("1M", 5.20), ("30Y", 4.50), ("2Y", 4.15), ("10Y_REAL", 1.85)]:
        db_session.add(TreasuryYield(tenor=tenor, yield_percent=yld, date=now))
    await db_session.commit()

    response = await client.get("/api/v1/market/yields")
    assert response.status_code == 200
    data = response.json()
    tenors = [y["tenor"] for y in data["treasury_yields"]]
    assert tenors == ["1M", "2Y", "10Y", "30Y", "10Y_REAL"]


async def test_get_market_fedwatch_reference_rate_fallback(client: AsyncClient, db_session: AsyncSession):
    """Verify FedWatch current_rate_ref fallback to CentralBankRateExpectation."""
    upcoming_meeting = (datetime.now(timezone.utc) + timedelta(days=30)).strftime("%Y-%m-%d")
    db_session.add(
        FedWatchProbability(
            meeting_date=upcoming_meeting,
            probabilities_json=json.dumps({"cut": 0.25, "hold": 0.75, "current_rate_ref": 0.0}),
            fetched_at=datetime.now(timezone.utc),
        )
    )
    db_session.add(
        CentralBankRateExpectation(
            bank="FED",
            meeting_date=upcoming_meeting,
            current_rate=4.25,
            fetched_at=datetime.now(timezone.utc),
        )
    )
    await db_session.commit()

    response = await client.get("/api/v1/market/fedwatch")
    assert response.status_code == 200
    data = response.json()
    assert len(data["fedwatch"]) == 1
    probs = data["fedwatch"][0]["probabilities"]
    assert probs["current_rate_ref"] == 4.25


async def test_get_market_sentiment_composite_normalized(client: AsyncClient, db_session: AsyncSession):
    """Verify market sentiment composite normalizes long_percent/long_pct and short_percent/short_pct."""
    db_session.add(
        SystemConfig(
            key="binance_sentiment_latest",
            value=json.dumps({"ratios": {"BTCUSDT": {"long_percent": 68.5, "short_percent": 31.5}}}),
        )
    )
    await db_session.commit()

    response = await client.get("/api/v1/market/sentiment-composite")
    assert response.status_code == 200
    data = response.json()
    ratio = data["crypto"]["ratios"]["BTCUSDT"]
    assert ratio["long_pct"] == 68.5
    assert ratio["long_percent"] == 68.5
    assert ratio["short_pct"] == 31.5
    assert ratio["short_percent"] == 31.5


async def test_get_market_fear_greed_real_db(client: AsyncClient):
    """Test /api/market/fear-greed fallback default."""
    response = await client.get("/api/v1/market/fear-greed")
    assert response.status_code == 200
    data = response.json()
    assert data["current_value"] == 50
    assert data["classification"] == "Neutral"


async def test_get_market_sentiment_composite_real_db(client: AsyncClient):
    """Test /api/market/sentiment-composite endpoint."""
    response = await client.get("/api/v1/market/sentiment-composite")
    assert response.status_code == 200
    data = response.json()
    assert "crypto" in data
    assert "forex_myfxbook" in data
    assert "forex_fxssi" in data
    assert "institutional_cot" in data
    assert "timestamp" in data


async def test_get_crystallized_skills_endpoint(client: AsyncClient):
    """Test /api/skills/crystallized endpoint."""
    response = await client.get("/api/v1/skills/crystallized")
    assert response.status_code == 200
    data = response.json()
    assert "skills" in data
    assert "total" in data
    assert isinstance(data["skills"], list)


async def test_get_skill_stats_endpoint(client: AsyncClient):
    """Test /api/skills/{name}/stats endpoint."""
    response = await client.get("/api/v1/skills/eurusd_trend/stats")
    assert response.status_code == 200
    data = response.json()
    assert data["skill_name"] == "eurusd_trend"
    assert data["status"] == "active"
    assert "win_rate" in data


async def test_curate_skills_endpoint(client: AsyncClient):
    """Test POST /api/skills/curate endpoint."""
    with patch(
        "monika.application.analysis.memory.skill_crystallizer.SkillCrystallizer.curate_and_prune_skills",
        new_callable=AsyncMock,
        return_value=[],
    ):
        response = await client.post("/api/v1/skills/curate")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "curated"
        assert data["pruned_count"] == 0


async def test_deprecate_skill_endpoint(client: AsyncClient):
    """Test POST /api/skills/{name}/deprecate endpoint."""
    with patch(
        "monika.application.analysis.memory.skill_crystallizer.SkillCrystallizer.deprecate_skill",
        return_value=True,
    ):
        response = await client.post("/api/v1/skills/test_skill/deprecate", json={"reason": "Test deprecation"})
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "deprecated"
        assert data["skill_name"] == "test_skill"


async def test_crystallize_skills_now_endpoint(client: AsyncClient):
    """Test POST /api/skills/crystallize endpoint."""
    with patch(
        "monika.application.analysis.memory.skill_crystallizer.SkillCrystallizer.evaluate_and_crystallize",
        new_callable=AsyncMock,
        return_value=[{"name": "test_cryst"}],
    ):
        response = await client.post("/api/v1/skills/crystallize", json={"symbol": "EURUSD"})
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "crystallized"
        assert data["count"] == 1
