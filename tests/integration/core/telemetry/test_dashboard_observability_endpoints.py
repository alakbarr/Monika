# ==============================================================================
# File: tests/logging_observability/test_dashboard_observability_endpoints.py
# ==============================================================================

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import monika.infrastructure.database.db as database_db
from monika.core.telemetry.tracing.exporters import global_trace_store
from monika.infrastructure.database.models import PlaybookRuleAttribution, TokenUsageLog
from monika.interfaces.dashboard.api import app

client = TestClient(app, headers={"X-API-Key": "test_default_owner_key"})


@pytest.fixture(autouse=True)
def _default_dashboard_owner_key(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DASHBOARD_API_KEY", "test_default_owner_key")


@pytest.fixture
def real_db_factory(db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch):
    """Bind dashboard DB accessors to the test's real in-memory SQLite session factory."""
    factory = async_sessionmaker(db_session.bind, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(database_db, "AsyncSessionLocal", factory)
    monkeypatch.setattr(database_db, "get_sessionmaker", lambda: factory)
    monkeypatch.setattr(database_db, "get_engine", lambda: db_session.bind)
    monkeypatch.setattr(database_db, "engine", db_session.bind)
    return factory


@pytest_asyncio.fixture
async def async_client(real_db_factory):
    transport = ASGITransport(app=app, client=("127.0.0.1", 50000))
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
        headers={"X-API-Key": "test_default_owner_key"},
    ) as ac:
        yield ac


class TestObservabilityEndpoints:
    @pytest.mark.asyncio
    async def test_get_playbook_tree(self, db_session: AsyncSession, async_client: AsyncClient):
        db_session.add(
            PlaybookRuleAttribution(
                rule_hash="abc123456789",
                symbol="XAUUSD",
                rule_text="Bullish breakout above 2500",
                status="active",
                times_triggered=10,
                wins_count=7,
                losses_count=3,
                win_rate=70.0,
                total_pnl=15.5,
            )
        )
        await db_session.commit()

        response = await async_client.get("/api/v1/observability/playbook-tree")
        assert response.status_code == 200
        data = response.json()
        assert data["name"] == "Trading Playbooks"
        assert "children" in data
        assert any(c["name"] == "XAUUSD" for c in data["children"])

    @pytest.mark.asyncio
    async def test_get_prompt_cache_metrics(self, db_session: AsyncSession, async_client: AsyncClient):
        db_session.add(
            TokenUsageLog(
                provider="claude",
                model_name="claude-3-5",
                task_name="test_task",
                cycle_id="cycle-2026-09-07-001",
                cached_tokens=4000,
                input_tokens=5000,
                cache_creation_tokens=1000,
                output_tokens=500,
            )
        )
        await db_session.commit()

        response = await async_client.get("/api/v1/observability/prompt-cache-metrics?limit=10")
        assert response.status_code == 200
        data = response.json()
        assert "overall_hit_rate_pct" in data
        assert data["overall_hit_rate_pct"] == 80.0
        assert data["total_cached_tokens"] == 4000
        assert data["total_input_tokens"] == 5000
        assert len(data["cycles"]) >= 1
        assert data["cycles"][0]["hit_rate_pct"] == 80.0

    def test_get_tool_latencies(self):
        from monika.core.telemetry.tracing.exporters import TraceRecord

        rec = TraceRecord(
            trace_id="test-trace",
            span_id="test-span",
            parent_span_id=None,
            name="get_price_history",
            kind="tool",
            start_time="2026-09-07T12:00:00Z",
            end_time="2026-09-07T12:00:00.120Z",
            duration_ms=120.0,
            status="OK",
        )
        global_trace_store.record_span(rec)

        response = client.get("/api/v1/observability/tool-latencies")
        assert response.status_code == 200
        data = response.json()
        assert "total_tool_calls" in data
        assert "tools" in data
        assert any(t["tool_name"] == "get_price_history" for t in data["tools"])
        tool = next(t for t in data["tools"] if t["tool_name"] == "get_price_history")
        assert tool["buckets"]["50-200ms"] >= 1
