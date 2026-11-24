# ==============================================================================
# File: tests/integration/interfaces/dashboard/test_dashboard_action_endpoints.py
# Description: Integration tests for Interactive 2-Way Dashboard Control Endpoints
# ==============================================================================

from __future__ import annotations

import json
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pandas as pd
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from monika.infrastructure.database.models import AssetAnalysis, FundamentalBrief, TradeTrigger
from monika.interfaces.dashboard.api import app, set_dashboard_dependencies


@pytest.fixture
async def client(real_db_factory, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DASHBOARD_API_KEY", "test_admin_key")
    monkeypatch.setenv("MONIKA_ORDER_SIGNING_SECRET", "test_live_signing_secret")
    transport = ASGITransport(app=app, client=("127.0.0.1", 50000))
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
        headers={"X-API-Key": "test_admin_key"},
    ) as ac:
        yield ac


async def test_trigger_cycle_success(client: AsyncClient):
    """Verify POST /api/v1/actions/trigger-cycle dispatches cycle when scheduler ready."""
    mock_cycle_sched = MagicMock()
    mock_cycle_sched._cycle_lock = MagicMock()
    mock_cycle_sched._cycle_lock.locked.return_value = False
    mock_cycle_sched.run_once = AsyncMock(return_value={"status": "executed"})
    set_dashboard_dependencies(cycle_scheduler=mock_cycle_sched)

    resp = await client.post("/api/v1/actions/trigger-cycle", json={"forced": True, "reason": "Operator request"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "triggered"
    assert data["forced"] is True


async def test_trigger_cycle_already_running(client: AsyncClient):
    """Verify POST /api/v1/actions/trigger-cycle returns 409 Conflict if cycle lock is held."""
    mock_cycle_sched = MagicMock()
    mock_cycle_sched._cycle_lock = MagicMock()
    mock_cycle_sched._cycle_lock.locked.return_value = True
    set_dashboard_dependencies(cycle_scheduler=mock_cycle_sched)

    resp = await client.post("/api/v1/actions/trigger-cycle", json={"forced": True})
    assert resp.status_code == 409
    assert "already actively executing" in resp.json()["message"]


async def test_trigger_cycle_unavailable(client: AsyncClient):
    """Verify POST /api/v1/actions/trigger-cycle returns 503 if cycle scheduler is not registered."""
    resp = await client.post("/api/v1/actions/trigger-cycle", json={"forced": True})
    assert resp.status_code == 503


async def test_override_risk_parameters(client: AsyncClient):
    """Verify POST /api/v1/actions/override-risk updates SystemConfig in real DB and runtime settings."""
    settings = {"trading": {"risk": {"risk_percent_per_trade": 1.0}}}
    set_dashboard_dependencies(settings=settings)

    payload = {
        "risk_percent_per_trade": 0.5,
        "max_daily_drawdown_percent": 2.5,
        "max_concurrent_positions": 3,
    }
    resp = await client.post("/api/v1/actions/override-risk", json=payload)
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "success"
    assert data["updated"]["risk_percent_per_trade"] == 0.5
    assert data["updated"]["max_concurrent_positions"] == 3
    assert settings["trading"]["risk"]["risk_percent_per_trade"] == 0.5


async def test_override_risk_empty_payload(client: AsyncClient):
    """Verify POST /api/v1/actions/override-risk rejects empty payload with 400."""
    resp = await client.post("/api/v1/actions/override-risk", json={})
    assert resp.status_code == 400


async def test_close_position_by_ticket(client: AsyncClient):
    """Verify POST /api/v1/actions/close-position closes position via ExecutionService."""
    mock_exec_svc = MagicMock()
    mock_exec_svc.close_position_by_ticket = AsyncMock(return_value={"success": True, "profit": 150.0})
    set_dashboard_dependencies(execution_service=mock_exec_svc)

    resp = await client.post("/api/v1/actions/close-position", json={"ticket": 123456, "reason": "Take Profit"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "success"
    assert data["ticket"] == 123456
    mock_exec_svc.close_position_by_ticket.assert_awaited_once_with(
        ticket=123456,
        requested_by="dashboard",
        reason="Take Profit",
    )


async def test_close_position_missing_identifier(client: AsyncClient):
    """Verify POST /api/v1/actions/close-position returns 400 if neither ticket nor position_id provided."""
    resp = await client.post("/api/v1/actions/close-position", json={"reason": "Manual"})
    assert resp.status_code == 400


async def test_approve_trade_trigger(client: AsyncClient, db_session: AsyncSession):
    """Verify POST /api/v1/actions/approve-trade/{id} approves a real TradeTrigger."""
    analysis = AssetAnalysis(id=1, symbol="EURUSD", decision="buy", confidence=0.8)
    trigger = TradeTrigger(
        id=99,
        asset_analysis_id=1,
        trigger_type="limit_order",
        condition_json="{}",
        status="pending",
    )
    db_session.add(analysis)
    db_session.add(trigger)
    await db_session.commit()

    resp = await client.post("/api/v1/actions/approve-trade/99")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "success"
    assert data["type"] == "TradeTrigger"
    await db_session.refresh(trigger)
    assert trigger.status == "approved"


async def test_approve_trade_not_found(client: AsyncClient):
    """Verify POST /api/v1/actions/approve-trade/{id} returns 404 if ID does not match any record."""
    resp = await client.post("/api/v1/actions/approve-trade/99999")
    assert resp.status_code == 404


async def test_batch_close_positions(client: AsyncClient):
    """Verify POST /api/v1/actions/close-batch liquidates tickets."""
    mock_emergency = MagicMock()
    mock_emergency.close_positions_batch = AsyncMock(return_value={"closed": [101, 102], "success": True})
    set_dashboard_dependencies(emergency_manager=mock_emergency)

    payload = {"tickets": [101, 102], "reason": "Test emergency liquidation"}
    resp = await client.post("/api/v1/actions/close-batch", json=payload)
    assert resp.status_code == 200
    assert resp.json()["status"] == "success"
    mock_emergency.close_positions_batch.assert_awaited_once_with(
        tickets=[101, 102],
        requested_by="dashboard_batch_close",
        reason="Test emergency liquidation",
    )


async def test_manual_order_preview(client: AsyncClient):
    """Verify POST /api/v1/orders/preview returns risk and RR calculation."""
    payload = {
        "symbol": "EURUSD",
        "direction": "buy",
        "price": 1.0850,
        "sl": 1.0825,
        "tp": 1.0900,
        "volume": 0.2,
    }
    resp = await client.post("/api/v1/orders/preview", json=payload)
    assert resp.status_code == 200
    data = resp.json()
    assert data["symbol"] == "EURUSD"
    assert data["direction"] == "buy"
    assert data["volume"] == 0.2
    assert data["sl_distance_pips"] == 25.0
    assert data["tp_distance_pips"] == 50.0
    assert data["rr_ratio"] == 2.0


async def test_manual_order_submit(client: AsyncClient):
    """Verify POST /api/v1/orders/submit executes order to MT5 with HMAC preview token and logs position."""
    mock_mt5 = MagicMock()
    mock_mt5.get_account_info = AsyncMock(
        return_value={"equity": 10000.0, "balance": 10000.0, "is_cent_account": False}
    )
    mock_mt5.place_order = AsyncMock(return_value={"success": True, "ticket": 888777, "price": 1.0850})

    mock_verdict = MagicMock()
    mock_verdict.approved = True
    mock_risk_gate = MagicMock()
    mock_risk_gate.evaluate_proposal = AsyncMock(return_value=mock_verdict)

    live_settings = {"paper_trading": {"enabled": False}, "trading": {"paper_trading": {"enabled": False}}}
    set_dashboard_dependencies(mt5_client=mock_mt5, risk_gate=mock_risk_gate, settings=live_settings)

    preview_resp = await client.post(
        "/api/v1/orders/preview",
        json={
            "symbol": "EURUSD",
            "direction": "buy",
            "volume": 0.1,
            "price": 1.0850,
            "sl": 1.0800,
            "tp": 1.0950,
        },
    )
    assert preview_resp.status_code == 200
    preview_data = preview_resp.json()

    payload = {
        "symbol": "EURUSD",
        "direction": "buy",
        "order_type": "buy",
        "volume": 0.1,
        "price": 1.0850,
        "sl": 1.0800,
        "tp": 1.0950,
        "comment": "Test:manual",
        "is_paper": False,
        "preview_token": preview_data["preview_token"],
        "token_expires_at": preview_data["expires_at"],
    }
    resp = await client.post("/api/v1/orders/submit", json=payload)
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "success"
    assert data["result"]["ticket"] == 888777
    assert data["is_paper"] is False
    mock_mt5.place_order.assert_awaited_once()


async def test_manual_order_submit_paper(client: AsyncClient):
    """Verify POST /api/v1/orders/submit in paper mode isolates from MT5 broker."""
    mock_mt5 = MagicMock()
    mock_mt5.place_order = AsyncMock()

    mock_verdict = MagicMock()
    mock_verdict.approved = True
    mock_risk_gate = MagicMock()
    mock_risk_gate.evaluate_proposal = AsyncMock(return_value=mock_verdict)

    set_dashboard_dependencies(mt5_client=mock_mt5, risk_gate=mock_risk_gate)

    preview_resp = await client.post(
        "/api/v1/orders/preview",
        json={
            "symbol": "EURUSD",
            "direction": "buy",
            "volume": 0.1,
            "price": 1.0850,
            "sl": 1.0800,
            "tp": 1.0950,
        },
    )
    assert preview_resp.status_code == 200
    preview_data = preview_resp.json()

    payload = {
        "symbol": "EURUSD",
        "direction": "buy",
        "order_type": "buy",
        "volume": 0.1,
        "price": 1.0850,
        "sl": 1.0800,
        "tp": 1.0950,
        "comment": "Test:paper",
        "is_paper": True,
        "preview_token": preview_data["preview_token"],
        "token_expires_at": preview_data["expires_at"],
    }
    resp = await client.post("/api/v1/orders/submit", json=payload)
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "success"
    assert data["is_paper"] is True
    assert data["result"]["is_paper"] is True
    mock_mt5.place_order.assert_not_awaited()


async def test_market_candles_endpoint(client: AsyncClient):
    """Verify GET /api/v1/market/candles/{symbol} fails closed without synthetic bars and serves live bars."""
    resp = await client.get("/api/v1/market/candles/EURUSD?timeframe=H4&count=20")
    assert resp.status_code == 200
    data = resp.json()
    assert data["symbol"] == "EURUSD"
    assert data["timeframe"] == "H4"
    assert data["status"] == "unavailable"
    assert data["is_synthetic"] is False
    assert data["candles"] == []

    mock_mt5 = MagicMock(spec=["get_ohlcv"])
    mock_mt5.get_ohlcv = AsyncMock(
        return_value=pd.DataFrame(
            [
                {
                    "time": 1700000000 + i * 14400,
                    "open": 1.08,
                    "high": 1.09,
                    "low": 1.07,
                    "close": 1.085,
                    "volume": 100.0,
                }
                for i in range(20)
            ]
        )
    )
    set_dashboard_dependencies(mt5_client=mock_mt5)
    live_resp = await client.get("/api/v1/market/candles/EURUSD?timeframe=H4&count=20")
    assert live_resp.status_code == 200
    live_data = live_resp.json()
    assert live_data["status"] == "ok"
    assert live_data["is_synthetic"] is False
    assert len(live_data["candles"]) == 20


async def test_market_structure_with_timesfm(client: AsyncClient):
    """Verify GET /api/v1/market/structure/{symbol} returns structure levels and timesfm cone."""
    with patch(
        "monika.infrastructure.ml.timesfm_engine.TimesFMEngine.get_latest_forecast",
        new_callable=AsyncMock,
    ) as mock_fc:
        mock_fc.return_value = {
            "generated_at": "2026-10-06T12:00:00Z",
            "quantiles": {"q50": [1.086, 1.087]},
            "horizon_steps": 12,
        }
        resp = await client.get("/api/v1/market/structure/EURUSD?timeframe=H4")
        assert resp.status_code == 200
        data = resp.json()
        assert data["symbol"] == "EURUSD"
        assert data["timesfm_cone"]["quantiles"]["q50"] == [1.086, 1.087]


async def test_decision_dossier_endpoint(client: AsyncClient, db_session: AsyncSession):
    """Verify GET /api/v1/analysis/decision-dossier/{analysis_id} returns 5-stage audit lineage from real DB."""
    analysis = AssetAnalysis(
        id=42,
        symbol="XAUUSD",
        decision="buy",
        confidence=0.85,
        entry_zone="2650.5",
        stop_loss=2640.0,
        take_profit=2675.0,
        invalidation="2638.0",
        invalidation_price=2638.0,
        price_at_analysis=2652.0,
        rationale="Bullish liquidity sweep and FVG tap",
        confluence_score=82,
        priced_in_score=25,
        ssvp_cds_score_at_analysis=78.5,
        was_ssvp_suppressed=False,
        market_regime_at_analysis="trending_bullish",
        execution_status="approved",
        execution_notes="RiskGate passed position sizing",
        confluence_factors_json=json.dumps(["FVG", "OB_H4", "RSI_DIV"]),
        debate_verdict="buy",
        debate_bull_thesis="Strong structure",
        debate_bear_dissent="Overbought condition",
        debate_reason="Risk-reward asymmetry in favor of longs",
        generated_at=datetime.now(timezone.utc),
    )
    db_session.add(analysis)
    await db_session.commit()

    resp = await client.get("/api/v1/analysis/decision-dossier/42")
    assert resp.status_code == 200
    dossier = resp.json()
    assert dossier["status"] == "success"
    assert dossier["analysis_id"] == 42
    assert dossier["symbol"] == "XAUUSD"
    assert dossier["decision"] == "buy"
    assert dossier["stage1_macro"]["risk_sentiment"] is not None
    assert dossier["stage2_tactical"]["confluence_score"] == 82
    assert dossier["stage3_debate"]["judge_verdict"] == "buy"
    assert dossier["stage4_riskgate"]["execution_status"] == "approved"
    assert dossier["stage5_execution"]["integrity_valid"] is True


async def test_get_decision_dossier_untruncated_summary_and_json_thesis(client: AsyncClient, db_session: AsyncSession):
    """Verify decision-dossier preserves full summary (>400 chars) and deserializes JSON debate theses."""
    long_summary = "A" * 550
    brief = FundamentalBrief(
        id=10,
        content_markdown=long_summary,
        risk_sentiment="neutral",
        generated_at=datetime.now(timezone.utc),
    )
    analysis = AssetAnalysis(
        id=99,
        brief_id=10,
        symbol="EURUSD",
        decision="sell",
        confidence=0.90,
        entry_zone="1.0850",
        stop_loss=1.0900,
        take_profit=1.0750,
        invalidation="2638.0",
        invalidation_price=1.0910,
        price_at_analysis=1.0845,
        rationale="B" * 500,
        confluence_score=90,
        priced_in_score=15,
        ssvp_cds_score_at_analysis=80.0,
        was_ssvp_suppressed=False,
        market_regime_at_analysis="trending_bullish",
        execution_status="approved",
        execution_notes="Ok",
        confluence_factors_json=json.dumps(["SMC"]),
        debate_bull_thesis=json.dumps({"thesis": "Bull counter", "strength_score": 7}),
        debate_bear_dissent=json.dumps({"thesis": "Bear primary", "risk_severity": 8}),
        debate_reason="Bear thesis dominates",
        was_debate_modified=False,
        brief_age_at_analysis_hours=1.5,
        generated_at=datetime.now(timezone.utc),
    )
    db_session.add(brief)
    db_session.add(analysis)
    await db_session.commit()

    resp = await client.get("/api/v1/analysis/decision-dossier/99")
    assert resp.status_code == 200
    dossier = resp.json()
    assert dossier["stage1_macro"]["summary"] == long_summary
    assert len(dossier["stage1_macro"]["summary"]) == 550
    assert dossier["stage3_debate"]["bull_thesis"]["thesis"] == "Bull counter"
    assert dossier["stage3_debate"]["bear_dissent"]["risk_severity"] == 8


async def test_get_analysis_untruncated_rationale(client: AsyncClient, db_session: AsyncSession):
    """Verify /api/v1/analysis returns full rationale (>300 chars) without truncation."""
    long_rationale = "R" * 450
    db_session.add(
        AssetAnalysis(
            id=101,
            symbol="GBPUSD",
            decision="buy",
            confidence=0.88,
            confluence_score=75,
            entry_zone="1.2900",
            stop_loss=1.2850,
            take_profit=1.3000,
            rationale=long_rationale,
            invalidation="None",
            confluence_factors_json="[]",
            market_regime_at_analysis="trending",
            execution_status="approved",
            priced_in_score=10,
            ssvp_cds_score_at_analysis=70.0,
            was_ssvp_suppressed=False,
            generated_at=datetime.now(timezone.utc),
        )
    )
    await db_session.commit()

    resp = await client.get("/api/v1/analysis?limit=5")
    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 1
    assert data[0]["rationale"] == long_rationale
    assert len(data[0]["rationale"]) == 450


async def test_shutdown_action_endpoint(client: AsyncClient):
    """Verify POST /api/v1/actions/shutdown initiates graceful shutdown."""
    import asyncio

    ev = asyncio.Event()
    fake_server = MagicMock()
    fake_server.should_exit = False
    app.state.shutdown_event = ev
    app.state.server = fake_server
    try:
        resp = await client.post("/api/v1/actions/shutdown")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "shutting_down"
        assert "initiated" in data["message"].lower()
        await asyncio.sleep(0.55)
        assert ev.is_set()
        assert fake_server.should_exit is True
    finally:
        app.state.shutdown_event = None
        app.state.server = None
