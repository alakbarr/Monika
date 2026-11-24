from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from monika.application.agent.estop import disarm_estop
from monika.interfaces.dashboard import api as api_mod
from monika.interfaces.dashboard.routes import common as common_mod
from monika.interfaces.dashboard.routes.trading_endpoints import market_data as md_mod


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    for var in ("DASHBOARD_API_KEY", "DASHBOARD_API_KEYS", "SETTINGS_PATH", "MONIKA_ORDER_SIGNING_SECRET"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("SETTINGS_PATH", str(tmp_path / "settings.yaml"))
    common_mod._dependencies.clear()
    disarm_estop()
    yield
    common_mod._dependencies.clear()
    disarm_estop()


async def test_trading_actions_all_branches(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DASHBOARD_API_KEYS", "admin:adm_k,operator:ops_k")
    transport = ASGITransport(app=api_mod.app, client=("127.0.0.1", 50000))
    async with AsyncClient(transport=transport, base_url="http://test", headers={"X-API-Key": "adm_k"}) as client:
        # trigger-cycle with symbol/context (success & failing tactical directive)
        sched = MagicMock()
        sched._cycle_lock = MagicMock()
        sched._cycle_lock.locked.return_value = False
        sched.run_once = AsyncMock(return_value={"status": "ok"})
        common_mod.set_dashboard_dependencies(cycle_scheduler=sched)

        with (
            patch(
                "monika.interfaces.dashboard.routes.trading_endpoints.actions.DashboardTradingService.record_tactical_directive",
                new_callable=AsyncMock,
            ) as mock_dir,
            patch(
                "monika.interfaces.dashboard.routes.trading_endpoints.actions.DashboardQueryService.record_activity",
                new_callable=AsyncMock,
            ),
        ):
            r1 = await client.post("/api/v1/actions/trigger-cycle", json={"symbol": "EURUSD", "context": "CPI"})
            assert r1.status_code == 200
            mock_dir.assert_awaited_once()

            mock_dir.side_effect = RuntimeError("db err")
            r2 = await client.post("/api/v1/actions/trigger-cycle", json={"symbol": "GBPUSD"})
            assert r2.status_code == 200

        # steer failure 500
        with patch(
            "monika.interfaces.dashboard.routes.trading_endpoints.actions.DashboardTradingService.record_tactical_directive",
            new_callable=AsyncMock,
            side_effect=RuntimeError("db down"),
        ):
            r_steer_err = await client.post("/api/v1/actions/steer", json={"message": "hold", "mode": "follow_up"})
            assert r_steer_err.status_code == 500

        # kill-symbol: 503 when unbound, 200 when bound
        common_mod._dependencies.clear()
        assert (await client.post("/api/v1/actions/kill-symbol/EURUSD")).status_code == 503

        fake_em = MagicMock()
        fake_em.close_positions_batch = AsyncMock(return_value={"closed": 1})
        common_mod.set_dashboard_dependencies(emergency_manager=fake_em)
        r_ks = await client.post("/api/v1/actions/kill-symbol/EURUSD")
        assert r_ks.status_code == 200 and r_ks.json()["symbol"] == "EURUSD"

        # emergency-kill unbound (503) & timed_out (504)
        with patch(
            "monika.interfaces.dashboard.routes.trading_endpoints.actions.RiskControlService.emergency_kill",
            new_callable=AsyncMock,
            return_value=SimpleNamespace(executed=True, unbound_executor=True, timed_out=False, liquidation_result={}),
        ):
            assert (await client.post("/api/v1/kill")).status_code == 503
        with patch(
            "monika.interfaces.dashboard.routes.trading_endpoints.actions.RiskControlService.emergency_kill",
            new_callable=AsyncMock,
            return_value=SimpleNamespace(executed=True, unbound_executor=False, timed_out=True, liquidation_result={}),
        ):
            assert (await client.post("/api/v1/kill")).status_code == 504

        # resume (success & fail) & pause & unsuspend (valid & invalid JSON)
        class _DummySessionCtx:
            async def __aenter__(self):
                return MagicMock()

            async def __aexit__(self, exc_type, exc, tb):
                return None

        with (
            patch(
                "monika.interfaces.dashboard.routes.trading_endpoints.actions.OnboardingService.get_async_session_factory",
                return_value=lambda: _DummySessionCtx(),
            ),
            patch(
                "monika.interfaces.dashboard.routes.trading_endpoints.actions.RiskControlService.resume_trading",
                new_callable=AsyncMock,
                return_value={"success": True},
            ),
        ):
            assert (await client.post("/api/v1/actions/resume")).status_code == 200

        with (
            patch(
                "monika.interfaces.dashboard.routes.trading_endpoints.actions.OnboardingService.get_async_session_factory",
                return_value=lambda: _DummySessionCtx(),
            ),
            patch(
                "monika.interfaces.dashboard.routes.trading_endpoints.actions.RiskControlService.resume_trading",
                new_callable=AsyncMock,
                return_value={"success": False, "message": "failed"},
            ),
        ):
            assert (await client.post("/api/v1/actions/resume")).status_code == 500

        with (
            patch(
                "monika.interfaces.dashboard.routes.trading_endpoints.actions.OnboardingService.get_async_session_factory",
                return_value=lambda: _DummySessionCtx(),
            ),
            patch(
                "monika.interfaces.dashboard.routes.trading_endpoints.actions.RiskControlService.pause_trading",
                new_callable=AsyncMock,
            ),
        ):
            assert (await client.post("/api/v1/actions/pause")).status_code == 200

        with patch(
            "monika.interfaces.dashboard.routes.trading_endpoints.actions.DashboardTradingService.unsuspend_symbols",
            new_callable=AsyncMock,
            return_value=["EURUSD"],
        ):
            assert (await client.post("/api/v1/actions/unsuspend", json={"symbol": "EURUSD"})).status_code == 200
            assert (
                await client.post(
                    "/api/v1/actions/unsuspend",
                    content=b"{bad",
                    headers={"Content-Type": "application/json"},
                )
            ).status_code == 200


async def test_trading_analysis_overview_and_market_data(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DASHBOARD_API_KEYS", "admin:adm_k")

    # Exercise get_db_session generator
    async def _fake_get_db():
        yield "fake_sess"

    with patch.object(md_mod.OnboardingService, "get_db", _fake_get_db):
        got = [s async for s in md_mod.get_db_session()]
        assert got == ["fake_sess"]

    transport = ASGITransport(app=api_mod.app, client=("127.0.0.1", 50000))
    async with AsyncClient(transport=transport, base_url="http://test", headers={"X-API-Key": "adm_k"}) as client:
        # analysis endpoints
        with (
            patch(
                "monika.interfaces.dashboard.routes.trading_endpoints.analysis.DashboardAnalysisService.get_decision_dossier",
                new_callable=AsyncMock,
                return_value=None,
            ),
            patch(
                "monika.interfaces.dashboard.routes.trading_endpoints.analysis.DashboardAnalysisService.get_decision_distribution",
                new_callable=AsyncMock,
                return_value={},
            ),
            patch(
                "monika.interfaces.dashboard.routes.trading_endpoints.analysis.DashboardAnalysisService.get_debate_outcomes",
                new_callable=AsyncMock,
                return_value={"total": 0, "items": []},
            ),
            patch(
                "monika.interfaces.dashboard.routes.trading_endpoints.analysis.DashboardAnalysisService.get_mt5_signals",
                new_callable=AsyncMock,
                return_value={"total": 0, "executed_count": 0, "items": []},
            ),
            patch(
                "monika.interfaces.dashboard.routes.trading_endpoints.analysis.DashboardAnalysisService.get_trade_triggers",
                new_callable=AsyncMock,
                return_value={"total": 0, "items": []},
            ),
        ):
            assert (await client.get("/api/v1/analysis/decision-dossier/missing")).status_code == 404
            assert (await client.get("/api/v1/decision-distribution")).status_code == 200
            assert (await client.get("/api/v1/debate-outcomes")).status_code == 200
            assert (await client.get("/api/v1/signals/mt5")).status_code == 200
            assert (await client.get("/api/v1/triggers")).status_code == 200

        # overview endpoints
        with (
            patch(
                "monika.interfaces.dashboard.routes.trading_endpoints.overview.DashboardQueryService.get_overview",
                new_callable=AsyncMock,
                return_value={"agent_status": "active", "open_positions_count": 0},
            ),
            patch(
                "monika.interfaces.dashboard.routes.trading_endpoints.overview.DashboardQueryService.get_paper_trading_stats",
                new_callable=AsyncMock,
                return_value={"total_trades": 0},
            ),
            patch(
                "monika.interfaces.dashboard.routes.trading_endpoints.overview.DashboardQueryService.get_activity",
                new_callable=AsyncMock,
                return_value=[],
            ),
            patch(
                "monika.interfaces.dashboard.routes.trading_endpoints.overview.DashboardQueryService.get_factor_analysis",
                new_callable=AsyncMock,
                return_value={},
            ),
            patch(
                "monika.interfaces.dashboard.routes.trading_endpoints.overview.DashboardQueryService.get_edge_metrics",
                new_callable=AsyncMock,
                return_value={"edge_metrics": {}, "alert": False, "timestamp": "2026-01-01T00:00:00Z"},
            ),
            patch(
                "monika.interfaces.dashboard.routes.trading_endpoints.overview.DashboardQueryService.get_analysis_quality_realtime",
                new_callable=AsyncMock,
                return_value={},
            ),
            patch(
                "monika.interfaces.dashboard.routes.trading_endpoints.overview.DashboardQueryService.get_ssvp_health",
                new_callable=AsyncMock,
                return_value={"status": "healthy", "timestamp": "2026-01-01T00:00:00Z"},
            ),
        ):
            assert (await client.get("/api/v1/overview")).status_code == 200
            assert (await client.get("/api/v1/paper-trading")).status_code == 200
            assert (await client.get("/api/v1/activity")).status_code == 200
            assert (await client.get("/api/v1/factor-analysis")).status_code == 200
            assert (await client.get("/api/v1/edge-metrics")).status_code == 200
            assert (await client.get("/api/v1/analysis-quality-realtime")).status_code == 200
            assert (await client.get("/api/v1/ssvp-health")).status_code == 200

        # market_data error branch on chart-workspace
        api_mod.app.dependency_overrides[md_mod.get_db_session] = lambda: "fake_sess"
        try:
            with patch(
                "monika.interfaces.dashboard.routes.trading_endpoints.market_data.MarketWorkspaceService.get_chart_workspace",
                new_callable=AsyncMock,
                side_effect=ValueError("invalid symbol"),
            ):
                assert (await client.get("/api/v1/market/chart-workspace/BAD")).status_code == 400
        finally:
            api_mod.app.dependency_overrides.pop(md_mod.get_db_session, None)


async def test_trading_orders_positions_and_risk(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DASHBOARD_API_KEYS", "admin:adm_k,operator:ops_k")
    transport = ASGITransport(app=api_mod.app, client=("127.0.0.1", 50000))
    async with AsyncClient(transport=transport, base_url="http://test", headers={"X-API-Key": "adm_k"}) as client:
        # GET /orders
        with patch(
            "monika.interfaces.dashboard.routes.trading_endpoints.orders.DashboardTradingService.get_orders",
            new_callable=AsyncMock,
            return_value=[],
        ):
            assert (await client.get("/api/v1/orders")).status_code == 200

        # orders/preview branches
        assert (
            await client.post("/api/v1/orders/preview", json={"symbol": "EURUSD", "direction": "buy"})
        ).status_code == 422

        common_mod._dependencies.clear()
        assert (
            await client.post("/api/v1/orders/preview", json={"symbol": "EURUSD", "direction": "buy", "volume": 0.1})
        ).status_code == 422

        fake_mt5 = MagicMock()
        fake_mt5.get_current_price = AsyncMock(side_effect=[None, {"ask": 1.10, "bid": 1.09}])
        common_mod.set_dashboard_dependencies(mt5_client=fake_mt5, settings={"paper_trading": {"enabled": True}})
        assert (
            await client.post("/api/v1/orders/preview", json={"symbol": "EURUSD", "direction": "buy", "volume": 0.1})
        ).status_code == 422

        common_mod._dependencies.clear()
        common_mod.set_dashboard_dependencies(mt5_client=fake_mt5)
        with (
            patch("monika.core.config.settings.load_settings", side_effect=RuntimeError("no cfg")),
            patch(
                "monika.interfaces.dashboard.routes.trading_endpoints.orders.DashboardTradingService.preview_manual_order",
                new_callable=AsyncMock,
                side_effect=ValueError("bad sl"),
            ),
        ):
            r_pv_val = await client.post(
                "/api/v1/orders/preview", json={"symbol": "EURUSD", "direction": "buy", "volume": 0.1}
            )
            assert r_pv_val.status_code == 422

        fake_mt5.get_current_price = AsyncMock(side_effect=RuntimeError("mt5 down"))
        with patch("monika.core.config.settings.load_settings", return_value={"paper_trading": {"enabled": True}}):
            r_no_px = await client.post(
                "/api/v1/orders/preview", json={"symbol": "EURUSD", "direction": "buy", "volume": 0.1}
            )
            assert r_no_px.status_code == 422

        # orders/submit branches
        common_mod._dependencies.clear()
        assert (
            await client.post("/api/v1/orders/submit", json={"symbol": "EURUSD", "direction": "buy"})
        ).status_code == 422

        with patch("monika.core.config.settings.load_settings", side_effect=RuntimeError("no cfg")):
            assert (
                await client.post("/api/v1/orders/submit", json={"symbol": "EURUSD", "direction": "buy", "volume": 0.1})
            ).status_code == 503

        fake_rg = MagicMock()
        common_mod.set_dashboard_dependencies(
            risk_gate=fake_rg,
            mt5_client=fake_mt5,
            settings={"paper_trading": {"enabled": True}},
        )
        assert (
            await client.post(
                "/api/v1/orders/submit",
                json={"symbol": "EURUSD", "direction": "buy", "volume": 0.1, "is_paper": False},
            )
        ).status_code == 403

        common_mod.set_dashboard_dependencies(
            risk_gate=fake_rg,
            mt5_client=fake_mt5,
            settings={"paper_trading": {"enabled": False}, "trading": {"paper_trading": {"enabled": False}}},
        )
        assert (
            await client.post(
                "/api/v1/orders/submit",
                headers={"X-API-Key": "ops_k"},
                json={"symbol": "EURUSD", "direction": "buy", "volume": 0.1, "is_paper": False},
            )
        ).status_code == 403

        # quote error -> 422, quote None -> 422
        assert (
            await client.post(
                "/api/v1/orders/submit", json={"symbol": "EURUSD", "direction": "buy", "volume": 0.1, "sl": 1.08}
            )
        ).status_code == 422
        fake_mt5.get_current_price = AsyncMock(return_value=None)
        assert (
            await client.post(
                "/api/v1/orders/submit", json={"symbol": "EURUSD", "direction": "buy", "volume": 0.1, "sl": 1.08}
            )
        ).status_code == 422

        # quote success -> missing sl -> missing preview token
        fake_mt5.get_current_price = AsyncMock(return_value={"ask": 1.10, "bid": 1.09})
        assert (
            await client.post("/api/v1/orders/submit", json={"symbol": "EURUSD", "direction": "buy", "volume": 0.1})
        ).status_code == 422
        assert (
            await client.post(
                "/api/v1/orders/submit", json={"symbol": "EURUSD", "direction": "buy", "volume": 0.1, "sl": 1.08}
            )
        ).status_code == 422

        for err_msg, expected_code in [
            ("Invalid preview token", 403),
            ("RiskGate blocked", 400),
            ("broker timeout", 500),
        ]:
            with patch(
                "monika.interfaces.dashboard.routes.trading_endpoints.orders.DashboardTradingService.submit_manual_order",
                new_callable=AsyncMock,
                return_value=SimpleNamespace(success=False, error_message=err_msg),
            ):
                r_fail = await client.post(
                    "/api/v1/orders/submit",
                    json={
                        "symbol": "EURUSD",
                        "direction": "buy",
                        "volume": 0.1,
                        "price": 1.10,
                        "sl": 1.08,
                        "preview_token": "tok",
                        "token_expires_at": 9999999999.0,
                    },
                )
                assert r_fail.status_code == expected_code

        with patch(
            "monika.interfaces.dashboard.routes.trading_endpoints.orders.DashboardTradingService.submit_manual_order",
            new_callable=AsyncMock,
            return_value=SimpleNamespace(success=True, ticket=777, price=1.10, volume=0.1, is_paper=False),
        ):
            r_ok = await client.post(
                "/api/v1/orders/submit",
                json={
                    "symbol": "EURUSD",
                    "direction": "buy",
                    "volume": 0.1,
                    "price": 1.10,
                    "sl": 1.08,
                    "preview_token": "tok",
                    "token_expires_at": 9999999999.0,
                },
            )
            assert r_ok.status_code == 200 and r_ok.json()["result"]["ticket"] == 777

        # positions branches
        with patch(
            "monika.interfaces.dashboard.routes.trading_endpoints.positions.DashboardTradingService.get_positions",
            new_callable=AsyncMock,
            return_value=[],
        ):
            assert (await client.get("/api/v1/positions")).status_code == 200

        with patch(
            "monika.interfaces.dashboard.routes.trading_endpoints.positions.DashboardTradingService.close_position",
            new_callable=AsyncMock,
            return_value=(404, {"status": "error"}),
        ):
            assert (await client.post("/api/v1/actions/close-position", json={"ticket": 1})).status_code == 404

        with patch(
            "monika.interfaces.dashboard.routes.trading_endpoints.positions.DashboardTradingService.breakeven_position",
            new_callable=AsyncMock,
            side_effect=[
                (404, {"status": "error"}),
                (200, {"body": {"status": "success"}}),
                (200, {"body": {"status": "success"}, "event_payload": {"ticket": 1}}),
            ],
        ):
            assert (await client.post("/api/v1/positions/1/breakeven")).status_code == 404
            assert (await client.post("/api/v1/positions/1/breakeven")).status_code == 200
            assert (await client.post("/api/v1/positions/1/breakeven")).status_code == 200

        with patch(
            "monika.interfaces.dashboard.routes.trading_endpoints.positions.DashboardTradingService.bulk_breakeven",
            new_callable=AsyncMock,
            return_value={"updated": 0},
        ):
            assert (await client.post("/api/v1/actions/bulk-breakeven", json={"only_profit": True})).status_code == 200

        with patch(
            "monika.interfaces.dashboard.routes.trading_endpoints.positions.DashboardTradingService.set_trailing_override",
            new_callable=AsyncMock,
            side_effect=[False, True, True],
        ):
            assert (
                await client.post("/api/v1/positions/1/trailing", json={"reset_to_default": True})
            ).status_code == 404
            assert (
                await client.post(
                    "/api/v1/positions/1/trailing",
                    json={"enabled": False, "trailing_pips": 15.0, "breakeven_pips": 10.0, "trail_atr_multiple": 1.5},
                )
            ).status_code == 200
            assert (await client.post("/api/v1/positions/1/trailing", json={"enabled": True})).status_code == 200

        with patch(
            "monika.interfaces.dashboard.routes.trading_endpoints.positions.DashboardTradingService.close_batch",
            new_callable=AsyncMock,
            return_value=(400, {"status": "error"}),
        ):
            assert (await client.post("/api/v1/actions/close-batch", json={"tickets": []})).status_code == 400

        assert (await client.post("/api/v1/positions/1/modify", json={})).status_code == 422
        assert (await client.post("/api/v1/positions/1/modify", json={"sl": -1.0})).status_code == 422
        assert (await client.post("/api/v1/positions/1/modify", json={"tp": -1.0})).status_code == 422
        with patch(
            "monika.interfaces.dashboard.routes.trading_endpoints.positions.DashboardTradingService.modify_position",
            new_callable=AsyncMock,
            return_value=(404, {"status": "error"}),
        ):
            assert (await client.post("/api/v1/positions/1/modify", json={"sl": 1.05})).status_code == 404

        # risk branches
        with (
            patch(
                "monika.interfaces.dashboard.routes.trading_endpoints.risk.DashboardTradingService.get_risk",
                new_callable=AsyncMock,
                return_value={"date": "2026-01-01", "daily_pnl": 0.0, "current_drawdown": 0.0, "trading_paused": False},
            ),
            patch(
                "monika.interfaces.dashboard.routes.trading_endpoints.risk.DashboardTradingService.get_risk_scorecard",
                new_callable=AsyncMock,
                return_value={"symbol": "EURUSD"},
            ),
            patch(
                "monika.interfaces.dashboard.routes.trading_endpoints.risk.DashboardTradingService.get_risk_correlation_matrix",
                new_callable=AsyncMock,
                return_value={"timestamp": "2026-01-01T00:00:00Z"},
            ),
        ):
            assert (await client.get("/api/v1/risk")).status_code == 200
            assert (await client.get("/api/v1/risk/scorecard")).status_code == 200
            assert (await client.get("/api/v1/risk/correlation-matrix")).status_code == 200

        class _DummyRiskCtx:
            async def __aenter__(self):
                return MagicMock()

            async def __aexit__(self, exc_type, exc, tb):
                return None

        with (
            patch(
                "monika.interfaces.dashboard.routes.trading_endpoints.risk.OnboardingService.get_async_session_factory",
                return_value=lambda: _DummyRiskCtx(),
            ),
            patch(
                "monika.interfaces.dashboard.routes.trading_endpoints.risk.RiskControlService.apply_risk_override",
                new_callable=AsyncMock,
                side_effect=[
                    {"message": "ok", "updated": {"clear_max_risk_usd_cap": True}, "current_overrides": {}},
                    {"message": "ok", "updated": {"risk_percent_per_trade": 1.5}, "current_overrides": {}},
                    ValueError("bad"),
                ],
            ),
        ):
            assert (await client.post("/api/v1/actions/override-risk", json={})).status_code == 400
            assert (
                await client.post("/api/v1/actions/override-risk", json={"clear_max_risk_usd_cap": True})
            ).status_code == 200
            assert (
                await client.post("/api/v1/actions/override-risk", json={"risk_percent_per_trade": 1.5})
            ).status_code == 200
            assert (
                await client.post("/api/v1/actions/override-risk", json={"risk_percent_per_trade": 1.5})
            ).status_code == 422
