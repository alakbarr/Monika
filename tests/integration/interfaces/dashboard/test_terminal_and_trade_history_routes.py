"""Integration tests for Fase 4A Terminal & Trade History HTTP API routes."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from monika.core.primitives import clock
from monika.domain.risk.risk_gate import RiskGate
from monika.infrastructure.database.models import (
    AssetAnalysis,
    DXYData,
    NewsItem,
    PaperTradeRecord,
    Position,
    PriceOHLCV,
    TechnicalIndicator,
    TreasuryYield,
    VIXData,
)
from monika.infrastructure.database.repositories.risk_repository import SqlAlchemyRiskRepository
from monika.interfaces.dashboard.api import app, set_dashboard_dependencies


@pytest.fixture(autouse=True)
def _freeze_weekday_market_clock():
    """Keep RiskGate weekday/session guards deterministic even when CI runs on weekends."""
    with clock.simulated_clock(datetime(2026, 6, 3, 14, 0, tzinfo=timezone.utc)):
        yield


@pytest.fixture
async def operator_client(real_db_factory, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DASHBOARD_API_KEYS", "operator:op-key,viewer:view-key,admin:admin-key")
    monkeypatch.setenv("MONIKA_ORDER_SIGNING_SECRET", "fase4-route-signing-secret")
    settings = {
        "paper_trading": {"enabled": True, "initial_balance": 10000.0},
        "trading": {
            "symbol": "EURUSD",
            "permitted_assets": ["EURUSD", "XAUUSD"],
            "risk": {
                "risk_percent_per_trade": 1.0,
                "max_daily_drawdown_percent": 5.0,
                "max_concurrent_positions": 4,
                "max_portfolio_heat_pct": 4.0,
                "min_risk_reward_ratio": 1.0,
                "cooldown_after_consecutive_losses": 99,
            },
        },
        "risk": {"max_portfolio_heat_pct": 4.0, "max_concurrent_positions": 4},
    }
    rg = RiskGate(settings=settings, data_provider=SqlAlchemyRiskRepository(settings=settings))
    mt5 = SimpleNamespace(get_current_price=AsyncMock(return_value={"bid": 1.0898, "ask": 1.0900}))
    set_dashboard_dependencies(settings=settings, risk_gate=rg, mt5_client=mt5)
    transport = ASGITransport(app=app, client=("127.0.0.1", 50000))
    async with AsyncClient(transport=transport, base_url="http://test", headers={"X-API-Key": "op-key"}) as ac:
        yield ac


@pytest.mark.asyncio
async def test_chart_drawings_routes_crud_and_rbac(operator_client: AsyncClient) -> None:
    # Viewer cannot mutate drawings
    resp_forbidden = await operator_client.post(
        "/api/v1/market/drawings/EURUSD",
        json={"timeframe": "H1", "drawing_type": "trendline", "points": [{"time": 1700000000, "price": 1.09}]},
        headers={"X-API-Key": "view-key"},
    )
    assert resp_forbidden.status_code == 403

    # Validation error returns 422
    resp_bad = await operator_client.post(
        "/api/v1/market/drawings/EURUSD",
        json={"timeframe": "BADTF", "drawing_type": "trendline", "points": [{"time": 1700000000, "price": 1.09}]},
    )
    assert resp_bad.status_code == 422

    # Create
    resp_create = await operator_client.post(
        "/api/v1/market/drawings/EURUSD",
        json={
            "timeframe": "H1",
            "drawing_type": "fib",
            "points": [{"time": 1700000000, "price": 1.08}, {"time": 1700007200, "price": 1.095}],
            "style": {"color": "#945700"},
            "label": "London Fib",
        },
    )
    assert resp_create.status_code == 200
    drawing_id = resp_create.json()["drawing"]["id"]

    # List as viewer
    resp_list = await operator_client.get(
        "/api/v1/market/drawings/EURUSD?timeframe=H1", headers={"X-API-Key": "view-key"}
    )
    assert resp_list.status_code == 200
    assert len(resp_list.json()["items"]) == 1

    # Update + 404 + 422
    resp_upd = await operator_client.put(
        f"/api/v1/market/drawings/{drawing_id}",
        json={"label": "Updated Fib", "style": {"color": "#11663E"}},
    )
    assert resp_upd.status_code == 200 and resp_upd.json()["drawing"]["label"] == "Updated Fib"
    assert (
        await operator_client.put(f"/api/v1/market/drawings/{drawing_id}", json={"timeframe": "Z9"})
    ).status_code == 422
    assert (await operator_client.put("/api/v1/market/drawings/missing", json={"label": "x"})).status_code == 404

    # Delete + 404
    resp_del = await operator_client.delete(f"/api/v1/market/drawings/{drawing_id}")
    assert resp_del.status_code == 200 and resp_del.json()["deleted"] is True
    assert (await operator_client.delete(f"/api/v1/market/drawings/{drawing_id}")).status_code == 404


@pytest.mark.asyncio
async def test_pending_orders_routes_e2e(operator_client: AsyncClient, db_session: AsyncSession) -> None:
    now = clock.now()
    db_session.add_all(
        [
            VIXData(date=now - timedelta(days=2), close=15.5),
            DXYData(date=now - timedelta(days=2), close=99.5),
            TreasuryYield(tenor="10Y_REAL", yield_percent=1.6, date=now - timedelta(days=2)),
            NewsItem(
                source="rss_reuters",
                title="Calm macro",
                url="https://example.com/news",
                fetched_at=now - timedelta(minutes=5),
                published_at=now - timedelta(minutes=5),
                currency_tags="EUR,USD",
                impact="LOW",
            ),
            AssetAnalysis(
                symbol="EURUSD",
                decision="BUY",
                confidence=84.0,
                confluence_score=16,
                priced_in_score=20.0,
                decision_source="ai_confluence",
                generated_at=now - timedelta(minutes=5),
            ),
            *[
                PriceOHLCV(
                    symbol="EURUSD",
                    timeframe=tf,
                    timestamp=now - timedelta(minutes=5),
                    canonical_timestamp=now - timedelta(minutes=5),
                    open=1.09,
                    high=1.091,
                    low=1.089,
                    close=1.09,
                    volume=1000.0,
                )
                for tf in ("M15", "H1", "H4", "D1")
            ],
            *[
                TechnicalIndicator(
                    symbol="EURUSD",
                    timeframe=tf,
                    timestamp=now - timedelta(minutes=5),
                    indicator_name="RSI_14",
                    value_json='{"rsi": 52.0}',
                )
                for tf in ("H1", "H4", "D1")
            ],
        ]
    )
    await db_session.commit()
    future_z = (datetime.now(timezone.utc) + timedelta(hours=8)).strftime("%Y-%m-%dT%H:%M:%SZ")

    # Preview
    prev = await operator_client.post(
        "/api/v1/orders/preview",
        json={
            "symbol": "EURUSD",
            "direction": "buy",
            "order_type": "buy_limit",
            "price": 1.0840,
            "sl": 1.0800,
            "tp": 1.0950,
            "volume": 0.1,
            "expiration_utc": future_z,
        },
    )
    assert prev.status_code == 200
    pj = prev.json()
    assert pj["risk_gate_allowed"] is True and pj["order_type"] == "buy_limit"

    # Submit pending without trigger price rejects 422
    no_px = await operator_client.post(
        "/api/v1/orders/submit",
        json={
            "symbol": "EURUSD",
            "direction": "buy",
            "order_type": "buy_limit",
            "volume": 0.1,
            "sl": 1.0800,
            "preview_token": pj["preview_token"],
            "token_expires_at": pj["expires_at"],
        },
    )
    assert no_px.status_code == 422

    # Submit pending order cleanly
    sub = await operator_client.post(
        "/api/v1/orders/submit",
        json={
            "symbol": "EURUSD",
            "direction": "buy",
            "order_type": "buy_limit",
            "price": 1.0840,
            "sl": 1.0800,
            "tp": 1.0950,
            "volume": 0.1,
            "expiration_utc": future_z,
            "preview_token": pj["preview_token"],
            "token_expires_at": pj["expires_at"],
        },
    )
    assert sub.status_code == 200
    sj = sub.json()
    ticket = sj["ticket"]
    assert ticket is not None and sj["result"]["order_type"] == "buy_limit"

    # No open positions yet
    assert (await db_session.execute(select(Position))).scalars().all() == []
    await db_session.rollback()

    # List active pending orders
    listed = await operator_client.get("/api/v1/orders/pending?symbol=EURUSD", headers={"X-API-Key": "view-key"})
    assert listed.status_code == 200 and listed.json()["total"] == 1

    # Modify valid
    mod = await operator_client.put(
        f"/api/v1/orders/pending/{ticket}",
        json={"trigger_price": 1.0835, "sl": 1.0805, "tp": 1.0960, "clear_expiration": True},
    )
    assert mod.status_code == 200 and mod.json()["order"]["trigger_price"] == 1.0835

    # Modify rejecting oversized SL via RiskGate
    mod_bad_risk = await operator_client.put(
        f"/api/v1/orders/pending/{ticket}",
        json={"trigger_price": 1.0835, "sl": 0.5000},
    )
    assert mod_bad_risk.status_code == 400

    # Non-finite modify rejected 422 & missing 404
    mod_inf = await operator_client.put(f"/api/v1/orders/pending/{ticket}", json={"trigger_price": "inf"})
    assert mod_inf.status_code == 422
    assert (
        await operator_client.put("/api/v1/orders/pending/missing-id", json={"trigger_price": 1.08})
    ).status_code == 404

    # Cancel
    cancelled = await operator_client.delete(f"/api/v1/orders/pending/{ticket}?reason=CancelTest")
    assert cancelled.status_code == 200 and cancelled.json()["order"]["status"] == "cancelled"
    assert (await operator_client.delete(f"/api/v1/orders/pending/{ticket}")).status_code == 404


@pytest.mark.asyncio
async def test_trade_history_routes_and_csv_export(operator_client: AsyncClient, db_session: AsyncSession) -> None:
    now = datetime.now(timezone.utc)
    db_session.add(
        PaperTradeRecord(
            symbol="=SUM(1,2)",
            direction="buy",
            entry_price=1.08,
            exit_price=1.086,
            stop_loss=1.075,
            take_profit=1.086,
            pnl_pct=1.2,
            status="closed",
            accounting_status="ok",
            decision_source="manual",
            opened_at=now - timedelta(hours=2),
            closed_at=now - timedelta(minutes=20),
        )
    )
    await db_session.commit()

    resp = await operator_client.get(
        "/api/v1/trades/history?mode=paper&source=manual&limit=10&offset=0",
        headers={"X-API-Key": "view-key"},
    )
    assert resp.status_code == 200 and resp.json()["total"] == 1

    bad_date = await operator_client.get("/api/v1/trades/history?date_from=not-iso")
    assert bad_date.status_code == 422

    csv_resp = await operator_client.get("/api/v1/trades/history/export?mode=paper")
    assert csv_resp.status_code == 200
    assert "text/csv" in csv_resp.headers["content-type"]
    assert "'=SUM(1,2)" in csv_resp.text
    assert (await operator_client.get("/api/v1/trades/history/export?date_from=bad")).status_code == 422
