from tests.conftest import create_mock_async_session
# ==============================================================================
# File: tests/logging_observability/test_intelligence_routes.py
# Description: Unit tests for Intelligence & Discovery API Endpoints
# ==============================================================================

import json
import pytest
from unittest.mock import patch, MagicMock, AsyncMock
from fastapi.testclient import TestClient

from monika.interfaces.dashboard.api import app
from monika.interfaces.dashboard.routes.intelligence import intelligence_router


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("DASHBOARD_API_KEYS", "admin:test_adm_key")
    return TestClient(app, headers={"X-API-Key": "test_adm_key"})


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


def test_get_calendar_events_mocked(client):
    """Test calendar events endpoint returns expected list structure."""
    mock_session = create_mock_async_session()
    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = []
    mock_session.execute.return_value = mock_result

    with patch("monika.interfaces.dashboard.routes.intelligence.AsyncSessionLocal") as mock_asl:
        mock_asl.return_value.__aenter__.return_value = mock_session
        response = client.get("/api/v1/calendar/events?days_ahead=7")
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)


def test_get_upcoming_calendar_mocked(client):
    """Test upcoming calendar events endpoint."""
    mock_session = create_mock_async_session()
    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = []
    mock_session.execute.return_value = mock_result

    with patch("monika.interfaces.dashboard.routes.intelligence.AsyncSessionLocal") as mock_asl:
        mock_asl.return_value.__aenter__.return_value = mock_session
        response = client.get("/api/v1/calendar/upcoming?hours_ahead=24")
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)


def test_get_cot_data_mocked(client):
    """Test COT data endpoint."""
    mock_session = create_mock_async_session()
    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = []
    mock_session.execute.return_value = mock_result

    with patch("monika.interfaces.dashboard.routes.intelligence.AsyncSessionLocal") as mock_asl:
        mock_asl.return_value.__aenter__.return_value = mock_session
        response = client.get("/api/v1/market/cot?symbol=EURUSD")
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)


def test_get_classified_news_mocked(client):
    """Test classified news endpoint."""
    mock_session = create_mock_async_session()
    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = []
    mock_session.execute.return_value = mock_result

    with patch("monika.interfaces.dashboard.routes.intelligence.AsyncSessionLocal") as mock_asl:
        mock_asl.return_value.__aenter__.return_value = mock_session
        response = client.get("/api/v1/news/classified?limit=10")
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)


def test_get_news_sentiment_mocked(client):
    """Test news sentiment breakdown."""
    mock_session = create_mock_async_session()
    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = []
    mock_session.execute.return_value = mock_result

    with patch("monika.interfaces.dashboard.routes.intelligence.AsyncSessionLocal") as mock_asl:
        mock_asl.return_value.__aenter__.return_value = mock_session
        response = client.get("/api/v1/news/sentiment?hours=24")
        assert response.status_code == 200
        data = response.json()
        assert "total_articles" in data
        assert "currencies" in data


def test_get_skills_endpoint(client):
    """Test /api/skills endpoint."""
    response = client.get("/api/v1/skills")
    assert response.status_code == 200
    data = response.json()
    assert "skills" in data
    assert "total" in data
    assert isinstance(data["skills"], list)


def test_get_plugins_endpoint(client):
    """Test /api/plugins endpoint."""
    response = client.get("/api/v1/plugins")
    assert response.status_code == 200
    data = response.json()
    assert "plugins" in data
    assert "total" in data
    assert isinstance(data["plugins"], list)


def test_get_latest_tearsheet_mocked(client):
    """Test /api/reports/tearsheet/latest endpoint when no outcomes exist."""
    mock_session = create_mock_async_session()
    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = []
    mock_session.execute.return_value = mock_result

    with patch("monika.interfaces.dashboard.routes.intelligence.AsyncSessionLocal") as mock_asl:
        mock_asl.return_value.__aenter__.return_value = mock_session
        response = client.get("/api/v1/reports/tearsheet/latest")
        assert response.status_code == 200
        data = response.json()
        assert "total_trades" in data
        assert data["total_trades"] == 0
        assert data["initial_equity"] == 10000.0


def test_get_market_fedwatch_mocked(client):
    """Test /api/market/fedwatch endpoint."""
    mock_session = create_mock_async_session()
    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = []
    mock_session.execute.return_value = mock_result

    with patch("monika.interfaces.dashboard.routes.intelligence.AsyncSessionLocal") as mock_asl:
        mock_asl.return_value.__aenter__.return_value = mock_session
        response = client.get("/api/v1/market/fedwatch")
        assert response.status_code == 200
        data = response.json()
        assert "fedwatch" in data
        assert "central_banks" in data
        assert isinstance(data["fedwatch"], list)
        assert isinstance(data["central_banks"], list)


def test_get_market_yields_mocked(client):
    """Test /api/market/yields endpoint."""
    mock_session = create_mock_async_session()
    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = []
    mock_session.execute.return_value = mock_result

    with patch("monika.interfaces.dashboard.routes.intelligence.AsyncSessionLocal") as mock_asl:
        mock_asl.return_value.__aenter__.return_value = mock_session
        response = client.get("/api/v1/market/yields")
        assert response.status_code == 200
        data = response.json()
        assert "treasury_yields" in data
        assert "spread_2s10s" in data
        assert "is_inverted" in data
        assert "global_bonds" in data
        assert isinstance(data["treasury_yields"], list)


def test_get_market_yields_tenor_ordering(client):
    """Verify that US Treasury yields are sorted in maturity order (1M -> 30Y) instead of alphabetically."""
    mock_session = create_mock_async_session()

    mock_yields = [
        MagicMock(tenor="10Y", yield_percent=4.25, date=None),
        MagicMock(tenor="1M", yield_percent=5.20, date=None),
        MagicMock(tenor="30Y", yield_percent=4.50, date=None),
        MagicMock(tenor="2Y", yield_percent=4.15, date=None),
        MagicMock(tenor="10Y_REAL", yield_percent=1.85, date=None),
    ]

    mock_res_yields = MagicMock()
    mock_res_yields.scalars.return_value.all.return_value = mock_yields

    mock_res_bonds = MagicMock()
    mock_res_bonds.scalars.return_value.all.return_value = []

    mock_session.execute.side_effect = [mock_res_yields, mock_res_bonds]

    with patch("monika.interfaces.dashboard.routes.intelligence.AsyncSessionLocal") as mock_asl:
        mock_asl.return_value.__aenter__.return_value = mock_session
        response = client.get("/api/v1/market/yields")
        assert response.status_code == 200
        data = response.json()
        tenors = [y["tenor"] for y in data["treasury_yields"]]
        assert tenors == ["1M", "2Y", "10Y", "30Y", "10Y_REAL"]


def test_get_market_fedwatch_reference_rate_fallback(client):
    """Verify FedWatch current_rate_ref fallback to CentralBankRateExpectation."""
    mock_session = create_mock_async_session()

    mock_fw = MagicMock(
        id=1,
        meeting_date="2026-12-16",
        probabilities_json=json.dumps({"cut": 0.25, "hold": 0.75, "current_rate_ref": 0.0}),
        fetched_at=None,
    )
    mock_cb = MagicMock(bank="FED", current_rate=4.25)

    mock_res_fw = MagicMock()
    mock_res_fw.scalars.return_value.all.return_value = [mock_fw]

    mock_res_cb = MagicMock()
    mock_res_cb.scalars.return_value.all.return_value = [mock_cb]

    mock_session.execute.side_effect = [mock_res_fw, mock_res_cb]

    with patch("monika.interfaces.dashboard.routes.intelligence.AsyncSessionLocal") as mock_asl:
        mock_asl.return_value.__aenter__.return_value = mock_session
        response = client.get("/api/v1/market/fedwatch")
        assert response.status_code == 200
        data = response.json()
        assert len(data["fedwatch"]) == 1
        probs = data["fedwatch"][0]["probabilities"]
        assert probs["current_rate_ref"] == 4.25


def test_get_market_sentiment_composite_normalized(client):
    """Verify market sentiment composite normalizes long_percent/long_pct and short_percent/short_pct."""
    mock_session = create_mock_async_session()

    mock_cfg = MagicMock(
        key="binance_sentiment_latest",
        value=json.dumps({"ratios": {"BTCUSDT": {"long_percent": 68.5, "short_percent": 31.5}}}),
    )

    mock_res_cfg = MagicMock()
    mock_res_cfg.scalars.return_value.all.return_value = [mock_cfg]

    mock_res_cot = MagicMock()
    mock_res_cot.scalars.return_value.all.return_value = []

    mock_session.execute.side_effect = [mock_res_cfg, mock_res_cot]

    with patch("monika.interfaces.dashboard.routes.intelligence.AsyncSessionLocal") as mock_asl:
        mock_asl.return_value.__aenter__.return_value = mock_session
        response = client.get("/api/v1/market/sentiment-composite")
        assert response.status_code == 200
        data = response.json()
        ratio = data["crypto"]["ratios"]["BTCUSDT"]
        assert ratio["long_pct"] == 68.5
        assert ratio["long_percent"] == 68.5
        assert ratio["short_pct"] == 31.5
        assert ratio["short_percent"] == 31.5


def test_get_market_fear_greed_mocked(client):
    """Test /api/market/fear-greed fallback default."""
    mock_session = create_mock_async_session()
    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = None
    mock_session.execute.return_value = mock_result

    with patch("monika.interfaces.dashboard.routes.intelligence.AsyncSessionLocal") as mock_asl:
        mock_asl.return_value.__aenter__.return_value = mock_session
        response = client.get("/api/v1/market/fear-greed")
        assert response.status_code == 200
        data = response.json()
        assert "current_value" in data
        assert data["current_value"] == 50
        assert data["classification"] == "Neutral"


def test_get_market_sentiment_composite_mocked(client):
    """Test /api/market/sentiment-composite endpoint."""
    mock_session = create_mock_async_session()
    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = []
    mock_session.execute.return_value = mock_result

    with patch("monika.interfaces.dashboard.routes.intelligence.AsyncSessionLocal") as mock_asl:
        mock_asl.return_value.__aenter__.return_value = mock_session
        response = client.get("/api/v1/market/sentiment-composite")
        assert response.status_code == 200
        data = response.json()
        assert "crypto" in data
        assert "forex_myfxbook" in data
        assert "forex_fxssi" in data
        assert "institutional_cot" in data
        assert "timestamp" in data


def test_get_crystallized_skills_endpoint(client):
    """Test /api/skills/crystallized endpoint."""
    mock_session = create_mock_async_session()
    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = []
    mock_session.execute.return_value = mock_result

    with patch("monika.interfaces.dashboard.routes.intelligence.AsyncSessionLocal") as mock_asl:
        mock_asl.return_value.__aenter__.return_value = mock_session
        response = client.get("/api/v1/skills/crystallized")
        assert response.status_code == 200
        data = response.json()
        assert "skills" in data
        assert "total" in data
        assert isinstance(data["skills"], list)


def test_get_skill_stats_endpoint(client):
    """Test /api/skills/{name}/stats endpoint."""
    mock_session = create_mock_async_session()
    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = None
    mock_session.execute.return_value = mock_result

    with patch("monika.interfaces.dashboard.routes.intelligence.AsyncSessionLocal") as mock_asl:
        mock_asl.return_value.__aenter__.return_value = mock_session
        response = client.get("/api/v1/skills/eurusd_trend/stats")
        assert response.status_code == 200
        data = response.json()
        assert data["skill_name"] == "eurusd_trend"
        assert data["status"] == "active"
        assert "win_rate" in data


def test_curate_skills_endpoint(client):
    """Test POST /api/skills/curate endpoint."""
    mock_session = create_mock_async_session()
    with patch("monika.interfaces.dashboard.routes.intelligence.AsyncSessionLocal") as mock_asl:
        mock_asl.return_value.__aenter__.return_value = mock_session
        with patch(
            "monika.application.analysis.memory.skill_crystallizer.SkillCrystallizer.curate_and_prune_skills",
            new_callable=AsyncMock,
            return_value=[],
        ):
            response = client.post("/api/v1/skills/curate")
            assert response.status_code == 200
            data = response.json()
            assert data["status"] == "curated"
            assert data["pruned_count"] == 0


def test_deprecate_skill_endpoint(client):
    """Test POST /api/skills/{name}/deprecate endpoint."""
    mock_session = create_mock_async_session()
    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = None
    mock_session.execute.return_value = mock_result

    with patch("monika.interfaces.dashboard.routes.intelligence.AsyncSessionLocal") as mock_asl:
        mock_asl.return_value.__aenter__.return_value = mock_session
        with patch(
            "monika.application.analysis.memory.skill_crystallizer.SkillCrystallizer.deprecate_skill", return_value=True
        ):
            response = client.post("/api/v1/skills/test_skill/deprecate", json={"reason": "Test deprecation"})
            assert response.status_code == 200
            data = response.json()
            assert data["status"] == "deprecated"
            assert data["skill_name"] == "test_skill"


def test_crystallize_skills_now_endpoint(client):
    """Test POST /api/skills/crystallize endpoint."""
    mock_session = create_mock_async_session()
    with patch("monika.interfaces.dashboard.routes.intelligence.AsyncSessionLocal") as mock_asl:
        mock_asl.return_value.__aenter__.return_value = mock_session
        with patch(
            "monika.application.analysis.memory.skill_crystallizer.SkillCrystallizer.evaluate_and_crystallize",
            new_callable=AsyncMock,
            return_value=[{"name": "test_cryst"}],
        ):
            response = client.post("/api/v1/skills/crystallize", json={"symbol": "EURUSD"})
            assert response.status_code == 200
            data = response.json()
            assert data["status"] == "crystallized"
            assert data["count"] == 1
