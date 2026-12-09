# ==============================================================================
# File: tests/integration/interfaces/dashboard/test_dashboard_memory_routes.py
# Description: Integration tests for dashboard memory browsing endpoints
# ==============================================================================

from __future__ import annotations

from datetime import datetime, timezone

from httpx import AsyncClient
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from monika.infrastructure.database.models import (
    CandidateLesson,
    DecisionReflection,
    PlaybookRuleAttribution,
)


@pytest.fixture(autouse=True)
def _owner_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DASHBOARD_API_KEY", "test_adm_key")


_OWNER_HEADERS = {"X-API-Key": "test_adm_key"}


class TestDashboardMemoryRoutes:
    async def test_get_reflections(self, dashboard_async_client: AsyncClient, db_session: AsyncSession):
        db_session.add(
            DecisionReflection(
                symbol="XAUUSD",
                decision="buy",
                confidence=0.85,
                confluence_score=7,
                rationale_summary="Bullish momentum on 4H",
                outcome_pnl_usd=150.50,
                holding_hours=4.2,
                exit_reason="take_profit",
                was_profitable=True,
                reflection_text="Good entry timing",
                next_trade_adjustment="Trail stop earlier",
                specific_lesson="Hold winners during London open",
                lesson_tags='["momentum", "london"]',
                alpha_return=0.015,
                process_was_sound=True,
                outcome_process_classification="good_process_good_outcome",
                macro_thesis_correct=True,
                debate_verdict="confirmed",
                debate_summary="Debate agreed on bullish trend",
                is_paper_whatif=False,
                whatif_reason=None,
                status="resolved",
            )
        )
        await db_session.commit()

        assert (
            await dashboard_async_client.get("/api/v1/memory/reflections?symbol=XAUUSD&limit=10")
        ).status_code == 401
        res = await dashboard_async_client.get(
            "/api/v1/memory/reflections?symbol=XAUUSD&limit=10", headers=_OWNER_HEADERS
        )
        assert res.status_code == 200
        data = res.json()
        assert isinstance(data, list)
        assert len(data) == 1
        assert data[0]["symbol"] == "XAUUSD"
        assert data[0]["was_profitable"] is True
        assert data[0]["outcome_pnl_usd"] == 150.50

    async def test_get_lessons(self, dashboard_async_client: AsyncClient, db_session: AsyncSession):
        db_session.add(
            CandidateLesson(
                symbol="EURUSD",
                lesson_text="Never enter right before US CPI",
                status="shadow",
                evaluated_trades_count=5,
                win_rate_delta=0.05,
                sharpe_delta=0.2,
                condition_tags="cpi,high_impact_news",
            )
        )
        await db_session.commit()

        res = await dashboard_async_client.get("/api/v1/memory/lessons?status=shadow", headers=_OWNER_HEADERS)
        assert res.status_code == 200
        data = res.json()
        assert isinstance(data, list)
        assert len(data) == 1
        assert data[0]["symbol"] == "EURUSD"
        assert data[0]["status"] == "shadow"
        assert "CPI" in data[0]["lesson_text"]

    async def test_get_playbooks(self, dashboard_async_client: AsyncClient, db_session: AsyncSession):
        db_session.add(
            PlaybookRuleAttribution(
                rule_hash="abc123hash",
                symbol="EURUSD",
                rule_text="Wait for NY session liquidity sweep",
                status="active",
                times_triggered=5,
                wins_count=3,
                losses_count=2,
                total_pnl=150.0,
                win_rate=0.6,
                promoted_at=datetime.now(timezone.utc),
            )
        )
        await db_session.commit()

        res = await dashboard_async_client.get("/api/v1/memory/playbooks", headers=_OWNER_HEADERS)
        assert res.status_code == 200
        data = res.json()
        assert isinstance(data, list)
        assert len(data) == 1
        assert data[0]["rule_hash"] == "abc123hash"

    async def test_search_memory(self, dashboard_async_client: AsyncClient, db_session: AsyncSession):
        db_session.add(
            DecisionReflection(
                symbol="GBPUSD",
                decision="sell",
                confidence=0.72,
                outcome_pnl_usd=-50.0,
                reflection_text="Loss due to BOE rate spike",
                specific_lesson="Beware BOE rate surprise",
                next_trade_adjustment="Wait 30m post announcement",
                was_profitable=False,
                status="resolved",
            )
        )
        db_session.add(
            CandidateLesson(
                symbol="GBPUSD",
                lesson_text="BOE spike rule: abstain",
                status="promoted",
                win_rate_delta=0.08,
            )
        )
        await db_session.commit()

        res = await dashboard_async_client.post(
            "/api/v1/memory/search", json={"query": "BOE", "limit": 10}, headers=_OWNER_HEADERS
        )
        assert res.status_code == 200
        data = res.json()
        assert data["query"] == "BOE"
        assert data["total_matches"] == 2
        assert len(data["reflections"]) == 1
        assert len(data["lessons"]) == 1
