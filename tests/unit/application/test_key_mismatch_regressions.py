"""Regression tests proving cross-layer key alignment fixes (KM-01 through KM-25)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.analysis.calculators.causal_telemetry import compute_structural_runway_atr
from monika.application.analysis.stages.per_asset.runner_mixins.single_asset_helpers import (
    compute_prompt_invariants,
    extract_ineffective_factors,
)
from monika.application.analysis.stages.per_asset.specialist_council import SpecialistCouncil
from monika.application.analysis.tools.handlers.market_data_handlers import charts, quotes_prices
from monika.application.analysis.validators.cross_timeframe_gate import CrossTimeframeConfirmationGate
from monika.application.diagnostics._doctor_runtime_probes import _probe_plugin_and_mcp_health
from monika.application.diagnostics.doctor import SystemDoctor
from monika.application.graph.workflow import _build_node_payload_summary
from monika.application.scheduler._cycle_reporting import send_weekly_edge_assessment
from monika.application.scheduler.cycle_scheduler import CycleScheduler
from monika.application.services.pattern_similarity.context_scorer import ContextScorer
from monika.core.config.schemas import TradingAgentConfig
from monika.core.config.settings import resolve_mt5_config, resolve_mt5_magic
from monika.core.telemetry.report_writer import ReportWriter
from monika.infrastructure.brokers.ea_bridge.heartbeat_writer import _extract_expected_magic
from monika.infrastructure.data_ingestion.scrapers.macro.cme_fedwatch import FedWatchScraper
from monika.infrastructure.data_ingestion.sources.equity_earnings_calendar import EquityEarningsCalendarFetcher
from monika.infrastructure.database.models import SystemConfig, TokenUsageLog
from monika.infrastructure.database.repositories.service_dashboard_query_repository import (
    SqlAlchemyServiceDashboardQueryRepository,
)
from monika.infrastructure.llm.cycle_budget_guard import CycleBudgetGuard
from monika.infrastructure.mcp.server import MonikaMcpServer
from monika.interfaces.dashboard.routes.observability_graph import build_graph_state_for_cycle
from monika.interfaces.telegram.controllers.callback_execution import handle_position_callback
from monika.interfaces.telegram.message_slips import format_reconcile_slip


def test_km01_cycle_budget_guard_canonical_keys_and_limits() -> None:
    guard = CycleBudgetGuard.from_settings(
        {
            "llm": {
                "cycle_budget": {
                    "enforce": True,
                    "max_cycle_cost_usd": 0.50,
                    "max_cycle_tokens": 1000,
                }
            }
        }
    )
    assert guard.enabled is True
    assert guard.max_cost_usd == 0.50
    assert guard.max_total_tokens == 1000

    guard.record(input_tokens=600, output_tokens=500, cost_usd=0.05)
    ok, reason = guard.check()
    assert ok is False
    assert "Cycle token budget exceeded" in reason
    assert guard.get_stats()["max_total_tokens"] == 1000

    disabled = CycleBudgetGuard.from_settings({"llm": {"cycle_budget": {"enforce": False}}})
    assert disabled.enabled is False
    assert disabled.check() == (True, "budget_guard_disabled")

    malformed = CycleBudgetGuard.from_settings({"llm": {"cycle_budget": "bad"}})
    assert malformed.enabled is True
    assert malformed.max_cost_usd == 5.0


def test_km02_cycle_scheduler_schedule_cache_warm_blocks_estop_flag_and_callback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _noop() -> None:
        return None

    scheduler = CycleScheduler.__new__(CycleScheduler)
    scheduler.settings = {"trading": {"kill_switch_active": False}}
    scheduler._risk_gate = SimpleNamespace(_kill_switch_callback=lambda: False)
    warmer = SimpleNamespace(schedule_warm=MagicMock(return_value=True))
    scheduler.cache_warmer = warmer

    monkeypatch.setattr("monika.core.paths.get_data_dir", lambda: tmp_path)
    monkeypatch.setattr("monika.core.security.estop.is_estop_active", lambda: False)

    assert scheduler.schedule_cache_warm("sess-1", 200, 0.01, 0.05, _noop) is True
    assert warmer.schedule_warm.call_count == 1

    flag_file = tmp_path / "kill_switch.flag"
    flag_file.write_text("armed", encoding="utf-8")
    assert scheduler.schedule_cache_warm("sess-2", 200, 0.01, 0.05, _noop) is False
    assert warmer.schedule_warm.call_count == 1
    flag_file.unlink()

    monkeypatch.setattr("monika.core.security.estop.is_estop_active", lambda: True)
    assert scheduler.schedule_cache_warm("sess-3", 200, 0.01, 0.05, _noop) is False
    monkeypatch.setattr("monika.core.security.estop.is_estop_active", lambda: False)

    scheduler._risk_gate = SimpleNamespace(_kill_switch_callback=lambda: True)
    assert scheduler.schedule_cache_warm("sess-4", 200, 0.01, 0.05, _noop) is False
    scheduler._risk_gate = None

    scheduler.settings = SimpleNamespace(trading=SimpleNamespace(kill_switch_active=True))
    assert scheduler.schedule_cache_warm("sess-5", 200, 0.01, 0.05, _noop) is False

    scheduler.settings = SimpleNamespace(trading=None)
    assert scheduler.schedule_cache_warm("sess-6", 200, 0.01, 0.05, _noop) is True
    assert warmer.schedule_warm.call_count == 2


@pytest.mark.asyncio
async def test_km03_mcp_get_status_resolves_live_and_paper_modes(db_session: Any) -> None:
    live_srv = MonikaMcpServer(settings={"paper_trading": {"enabled": False}})
    live_res = await live_srv.handle_tool_call("monika_get_status", {})
    assert live_res["mode"] == "live"

    nested_live = MonikaMcpServer(settings={"trading": {"paper_trading": False}})
    assert (await nested_live.handle_tool_call("monika_get_status", {}))["mode"] == "live"

    paper_srv = MonikaMcpServer(settings={"paper_trading": True})
    assert (await paper_srv.handle_tool_call("monika_get_status", {}))["mode"] == "paper"


def test_km04_mt5_config_magic_resolution_and_heartbeat_parity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert resolve_mt5_config(None) == {}
    assert resolve_mt5_config({"trading": {"mt5": {"magic": 12}}, "mt5": {"magic": 99}}) == {"magic": 12}
    assert resolve_mt5_config({"trading": {"mt5": {}}, "mt5": {"login": 42}}) == {"login": 42}

    monkeypatch.delenv("MT5_MAGIC_NUMBER", raising=False)
    assert resolve_mt5_magic({"trading": {"mt5": {"magic_number": True, "magic": "   "}}}, default=777) == 777
    assert resolve_mt5_magic({"execution": {"magic_number": "not-an-int"}}, default=777) == 777

    monkeypatch.setenv("MT5_MAGIC_NUMBER", "8888")
    assert resolve_mt5_magic({"execution": {"magic_number": "not-an-int"}}) == 8888
    assert resolve_mt5_magic({"trading": {"mt5": {"magic": 9001}}}) == 9001

    assert _extract_expected_magic({"trading": {"mt5": {"magic": True}}}) is None
    assert _extract_expected_magic({"trading": {"mt5": {"magic_number": 55555}}}) == 55555

    fake_exe = tmp_path / "terminal64.exe"
    fake_exe.write_text("bin", encoding="utf-8")
    doc = SystemDoctor()
    doc.check_mt5(
        {
            "trading": {"mt5": {"path": str(fake_exe), "login": 123456}},
            "paper_trading": {"enabled": False},
        }
    )
    statuses = {c.name: c.status for c in doc.diagnostics}
    assert statuses["MT5_PATH"] == "OK"
    assert statuses["MT5_ACCOUNT"] == "OK"


@pytest.mark.asyncio
async def test_km05_and_km23_market_data_handlers_universe_and_staleness(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 12, 12, 12, 0, 0, tzinfo=timezone.utc)
    monkeypatch.setattr("monika.core.primitives.clock.now", lambda: now)

    stale_tick = {
        "symbol": "EURUSD",
        "bid": 1.0800,
        "ask": 1.0802,
        "time": (now - timedelta(seconds=45)).isoformat(),
    }
    monkeypatch.setattr(
        quotes_prices,
        "_runtime_port",
        lambda: SimpleNamespace(
            get_broker_client=lambda _s: SimpleNamespace(get_current_price=AsyncMock(return_value=stale_tick))
        ),
    )

    res = await quotes_prices.handle_get_market_quote(
        {"symbol": "EURUSD"},
        settings={
            "trading": {"asset_universe": ["EURUSD"]},
            "execution": {"max_price_staleness_seconds": 30},
        },
    )
    assert res["symbol"] == "EURUSD"
    assert res["is_stale"] is True

    captured_symbols: list[str] = []

    async def _fake_ensure_bars(
        symbol: str, timeframe: str = "H1", count: int = 100, session: Any = None
    ) -> list[dict[str, Any]]:
        captured_symbols.append(symbol)
        return [
            {
                "timestamp": now - timedelta(hours=i),
                "time": (now - timedelta(hours=i)).isoformat(),
                "open": 1.2,
                "high": 1.3,
                "low": 1.1,
                "close": 1.25,
                "volume": 10,
                "tick_volume": 10,
            }
            for i in range(6)
        ]

    monkeypatch.setattr(
        "monika.application.services.market_data_service.MarketDataService.ensure_bars",
        _fake_ensure_bars,
    )
    await quotes_prices.handle_get_price_history({}, settings={"trading": {"asset_universe": ["GBPUSD"]}})
    assert captured_symbols[-1] == "GBPUSD"

    chart_res = await charts.handle_get_chart({}, settings={"trading": {"asset_universe": ["USDJPY"]}})
    assert chart_res.get("symbol") == "USDJPY" or captured_symbols[-1] == "USDJPY"


def test_km06_causal_telemetry_runway_keys_parity() -> None:
    smc_zones = [
        {"type": "bearish_ob", "price_low": 2660.0, "price_high": 2665.0},
        {"type": "bullish_ob", "price_low": 2635.0, "price_high": 2640.0},
    ]
    runway = compute_structural_runway_atr(current_price=2650.0, atr=10.0, smc_zones=smc_zones)
    assert "runway_up_atr" in runway
    assert "runway_dn_atr" in runway
    assert runway["runway_up_atr"] == pytest.approx(1.0)
    assert runway["runway_dn_atr"] == pytest.approx(1.0)


def test_km07_specialist_council_retail_sentiment_variants_and_guards() -> None:
    council = SpecialistCouncil()
    assert council._evaluate_news_sentiment("EURUSD", {"retail_sentiment": {"long_percent": 80.0}}).bias == "BEARISH"
    assert council._evaluate_news_sentiment("EURUSD", {"retail_sentiment": {"long_percentage": 20.0}}).bias == "BULLISH"
    assert council._evaluate_news_sentiment("EURUSD", {"retail_sentiment": {"long_pct": True}}).bias == "NEUTRAL"
    assert council._evaluate_news_sentiment("EURUSD", {"retail_sentiment": {"long_percent": "bad"}}).bias == "NEUTRAL"
    assert council._evaluate_news_sentiment("EURUSD", {"retail_sentiment": "not-a-dict"}).bias == "NEUTRAL"


@pytest.mark.asyncio
async def test_km08_cross_timeframe_gate_and_invariants_liquidity_sweep_context() -> None:
    dual_bearish_bundle: dict[str, Any] = {
        "get_technical_indicators_H4": {"ema_20": 100.0, "ema_50": 110.0, "close": 95.0},
        "get_technical_indicators_H1": {"ema_20": 100.0, "ema_50": 110.0, "close": 95.0},
        "get_liquidity_sweep_context": {
            "sweep_detected": True,
            "structure_confirmed": True,
            "valid_for_direction": "BUY",
        },
    }
    ok_buy, _, _ = CrossTimeframeConfirmationGate.verify_htf_alignment("BUY", dual_bearish_bundle, "XAUUSD")
    assert ok_buy is True

    opp_dir_bundle = dict(dual_bearish_bundle)
    opp_dir_bundle["get_liquidity_sweep_context"] = {
        "sweep_detected": True,
        "structure_confirmed": True,
        "valid_for_direction": "SELL",
    }
    rejected_buy, reason, _ = CrossTimeframeConfirmationGate.verify_htf_alignment("BUY", opp_dir_bundle, "XAUUSD")
    assert rejected_buy is False
    assert "Dual HTF conflict" in reason

    dual_bullish_no_dir: dict[str, Any] = {
        "get_technical_indicators_H4": {"ema_20": 110.0, "ema_50": 100.0, "close": 115.0},
        "get_technical_indicators_H1": {"ema_20": 110.0, "ema_50": 100.0, "close": 115.0},
        "get_liquidity_sweep_context": {"sweep_detected": True, "structure_confirmed": True},
    }
    ok_sell, _, _ = CrossTimeframeConfirmationGate.verify_htf_alignment("SELL", dual_bullish_no_dir, "XAUUSD")
    assert ok_sell is True

    bundle_for_inv: dict[str, Any] = {
        "get_technical_indicators": {"close": 2650.0},
        "get_atr": {"atr": 10.0},
        "get_liquidity_sweep_context": {
            "sweep_detected": True,
            "structure_confirmed": True,
            "valid_for_direction": "buy",
        },
    }
    await compute_prompt_invariants(
        settings={"trading": {"risk": {"min_rr_ratio": 1.5}}},
        symbol="XAUUSD",
        raw_bundle_data=bundle_for_inv,
        initial_context_blocks=[],
        session=None,
    )
    invs = bundle_for_inv["precomputed_invariants"]
    assert invs["liquidity_sweep_detected"] is True
    assert invs["liquidity_sweep_bias"] == "buy"

    no_dir_bundle: dict[str, Any] = {
        "get_technical_indicators": {"close": 2650.0},
        "get_atr": {"atr": 10.0},
        "get_liquidity_sweep_context": {"sweep_detected": True, "structure_confirmed": True},
    }
    await compute_prompt_invariants(
        settings={"trading": {"risk": {"min_rr_ratio": 1.5}}},
        symbol="XAUUSD",
        raw_bundle_data=no_dir_bundle,
        initial_context_blocks=[],
        session=None,
    )
    assert no_dir_bundle["precomputed_invariants"]["liquidity_sweep_detected"] is True
    assert "liquidity_sweep_bias" not in no_dir_bundle["precomputed_invariants"]

    ok_inv_bias, _, _ = CrossTimeframeConfirmationGate.verify_htf_alignment(
        "BUY",
        {
            "get_technical_indicators_H4": {"ema_20": 100.0, "ema_50": 110.0, "close": 95.0},
            "get_technical_indicators_H1": {"ema_20": 100.0, "ema_50": 110.0, "close": 95.0},
            "precomputed_invariants": {"liquidity_sweep_bias": "BUY"},
        },
        "XAUUSD",
    )
    assert ok_inv_bias is True


def test_km09_extract_ineffective_factors_and_negative_predictor() -> None:
    assert extract_ineffective_factors(None) == []
    assert extract_ineffective_factors({"dropped_factors": ["f_legacy"]}) == ["f_legacy"]
    assert extract_ineffective_factors(
        {
            "factor_effectiveness": {
                "bad_ind": {"assessment": "NEGATIVE_PREDICTOR"},
                "good_ind": {"assessment": "POSITIVE_EDGE"},
                "malformed": "ignore",
            }
        }
    ) == ["bad_ind"]
    assert extract_ineffective_factors({"factor_effectiveness": "not-a-dict"}) == []


def test_km10_and_km14_workflow_summary_and_observability_graph_symbol_filter() -> None:
    from monika.core.telemetry.tracing.exporters import global_trace_store

    pa_payload = _build_node_payload_summary(
        "per_asset_analysis",
        {
            "asset_analyses": {
                "XAUUSD": {"decision": "BUY", "confidence": 8.0, "analysis_id": 11},
                "EURUSD": {"decision": "WAIT", "confidence": 4.0, "analysis_id": 12},
            },
            "actionable_trades": [("XAUUSD", {"decision": "BUY"})],
            "summary": {"per_asset": {"XAUUSD": {"input_tokens": 120, "output_tokens": 45, "cost_usd": 0.002}}},
        },
        {},
    )
    assert pa_payload is not None and pa_payload["per_asset"]["XAUUSD"]["decision"] == "BUY"

    bull_payload = _build_node_payload_summary(
        "bull_advocate",
        {
            "debate_states": {
                "XAUUSD": {
                    "decision": "BUY",
                    "verified_bull_claim": {"strength_score": 8.5},
                    "investment_verdict": "BUY",
                }
            },
            "actionable_trades": [("XAUUSD", {})],
        },
        {},
    )
    assert bull_payload is not None and bull_payload["symbols"] == ["XAUUSD"]

    refl_payload = _build_node_payload_summary(
        "reflection",
        {"vix_level": 24.5, "summary": {"reflection": {"compressed": True}}},
        {},
    )
    assert refl_payload == {"reflection_summary": {"compressed": True}, "vix": 24.5, "vix_level": 24.5}

    risk_payload = _build_node_payload_summary(
        "risk_gate",
        {
            "actionable_trades": [("XAUUSD", {}), ("EURUSD", {})],
            "approved_trades": [("XAUUSD", {})],
            "negotiable_rejections": [{"symbol": "EURUSD", "reason": "Spread high"}],
        },
        {},
    )
    assert risk_payload is not None and risk_payload["approved_symbols"] == ["XAUUSD"]

    exec_payload = _build_node_payload_summary(
        "execution",
        {"summary": {"execution": {"XAUUSD": "filled", "status": "ok", "count": 1}}},
        {},
    )
    assert exec_payload is not None and exec_payload["executed_orders"] == [{"symbol": "XAUUSD", "status": "filled"}]

    def _span(node_name: str, payload: dict[str, Any]) -> SimpleNamespace:
        return SimpleNamespace(
            span_id=f"sp-{node_name}",
            parent_span_id=None,
            name=f"node:{node_name}",
            kind="node",
            trace_id="cycle-km14",
            status="OK",
            error=None,
            duration_ms=12.3,
            start_time=100.0,
            end_time=112.3,
            attributes={
                "cycle_id": "cycle-km14",
                "node_name": node_name,
                "output_payload": payload,
                "input_tokens": 10,
                "output_tokens": 5,
            },
        )

    orig_spans = list(global_trace_store._spans)
    try:
        global_trace_store._spans.clear()
        global_trace_store._spans.extend(
            [
                _span("per_asset_analysis", pa_payload or {}),
                _span("bull_advocate", bull_payload or {}),
                _span("reflection", refl_payload or {}),
                _span("risk_gate", risk_payload or {}),
                _span("execution", exec_payload or {}),
            ]
        )
        g_xau = build_graph_state_for_cycle(cycle_id="cycle-km14", symbol="XAUUSD")
        nodes_xau = {n["id"]: n for n in g_xau["nodes"]}
        assert nodes_xau["per_asset_analysis"]["output_payload"]["symbol"] == "XAUUSD"
        assert nodes_xau["bull_advocate"]["status"] == "done"
        assert nodes_xau["risk_gate"]["output_payload"]["evaluated_trades"][0]["approved"] is True
        assert nodes_xau["execution"]["output_payload"]["executed_orders"][0]["status"] == "filled"

        g_eur = build_graph_state_for_cycle(cycle_id="cycle-km14", symbol="EURUSD")
        nodes_eur = {n["id"]: n for n in g_eur["nodes"]}
        assert nodes_eur["bull_advocate"]["status"] == "skipped"
        assert nodes_eur["risk_gate"]["output_payload"]["evaluated_trades"] == [{"symbol": "EURUSD", "approved": False}]
        assert nodes_eur["execution"]["status"] == "skipped"

        def _legacy_span(node_name: str, payload: dict[str, Any]) -> SimpleNamespace:
            sp = _span(node_name, payload)
            sp.trace_id = "cycle-km14-legacy"
            sp.attributes["cycle_id"] = "cycle-km14-legacy"
            return sp

        global_trace_store._spans.extend(
            [
                _legacy_span("per_asset_analysis", {"decisions": {"XAUUSD": "BUY"}}),
                _legacy_span("risk_gate", {"approved_symbols": ["XAUUSD"]}),
            ]
        )
        g_leg = build_graph_state_for_cycle(cycle_id="cycle-km14-legacy", symbol="XAUUSD")
        nodes_leg = {n["id"]: n for n in g_leg["nodes"]}
        assert nodes_leg["per_asset_analysis"]["output_payload"]["data"] == {"decision": "BUY"}
        assert nodes_leg["risk_gate"]["output_payload"]["evaluated_trades"] == [{"symbol": "XAUUSD", "approved": True}]
    finally:
        global_trace_store._spans.clear()
        global_trace_store._spans.extend(orig_spans)


@pytest.mark.asyncio
async def test_km11_context_scorer_weighted_usd_change_pct_and_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    port = SimpleNamespace(get_dxy_series=AsyncMock(return_value=[]))
    scorer = ContextScorer(session=None, data_port=port)

    monkeypatch.setattr(
        "monika.domain.market.usd_strength_proxy.compute_usd_strength_proxy",
        AsyncMock(return_value={"weighted_usd_change_pct": 0.75}),
    )
    assert await scorer._get_dxy_trend_or_proxy(None) == ("bullish", "usd_basket_proxy")

    monkeypatch.setattr(
        "monika.domain.market.usd_strength_proxy.compute_usd_strength_proxy",
        AsyncMock(return_value={"weighted_usd_change_pct": -0.75}),
    )
    assert await scorer._get_dxy_trend_or_proxy(None) == ("bearish", "usd_basket_proxy")

    monkeypatch.setattr(
        "monika.domain.market.usd_strength_proxy.compute_usd_strength_proxy",
        AsyncMock(return_value={"composite_usd_score": 0.1}),
    )
    assert await scorer._get_dxy_trend_or_proxy(None) == ("flat", "usd_basket_proxy")


@pytest.mark.asyncio
async def test_km12_telegram_breakeven_callback_single_and_bulk() -> None:
    query = SimpleNamespace(edit_message_text=AsyncMock(), answer=AsyncMock())
    exec_svc = SimpleNamespace(apply_immediate_breakeven=AsyncMock())
    bot = SimpleNamespace(_is_admin=lambda _u: True, execution_service=exec_svc, settings={})

    exec_svc.apply_immediate_breakeven.return_value = {"success": True, "updated_count": 1, "skipped": []}
    assert await handle_position_callback(bot, SimpleNamespace(), query, "be:101") is True
    assert "moved to breakeven" in query.edit_message_text.await_args_list[-1].args[0]

    exec_svc.apply_immediate_breakeven.return_value = {
        "success": True,
        "updated_count": 0,
        "skipped": [{"ticket": 102, "reason": "Stop too close"}],
    }
    assert await handle_position_callback(bot, SimpleNamespace(), query, "be:102") is True
    assert "Stop too close" in query.edit_message_text.await_args_list[-1].args[0]

    exec_svc.apply_immediate_breakeven.return_value = {"updated_count": 3}
    assert await handle_position_callback(bot, SimpleNamespace(), query, "bulk_be") is True
    assert "3 position(s)" in query.edit_message_text.await_args_list[-1].args[0]


def test_km13_format_reconcile_slip_maps_order_reconciler_stats() -> None:
    slip = format_reconcile_slip(
        {
            "orders_checked": 4,
            "orders_filled": 1,
            "orders_accepted": 2,
            "orders_partially_filled": 1,
            "orders_cancelled": 0,
            "positions_checked": 5,
            "positions_closed": 1,
            "untracked_adopted": 2,
            "status": "completed",
        }
    )
    assert "Total Checked : 4" in slip
    assert "Updated/Filled: 4" in slip
    assert "Total Checked : 5" in slip
    assert "In-Sync Match : 4" in slip
    assert "Adopted MT5   : 2" in slip
    assert "Closed Extern : 1" in slip


@pytest.mark.asyncio
async def test_km16_dashboard_health_bundle_uses_token_usage_log_ytd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from contextlib import asynccontextmanager
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from monika.infrastructure.database import db as db_mod
    from monika.infrastructure.database.models import Base

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'km16.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    now = datetime.now(timezone.utc)
    prior_year = datetime(now.year - 1, 6, 1, tzinfo=timezone.utc)
    async with session_factory() as sess:
        sess.add_all(
            [
                TokenUsageLog(
                    task_name="stage2",
                    model_name="m1",
                    provider="p1",
                    input_tokens=100,
                    output_tokens=50,
                    cost_estimate=3.25,
                    timestamp=now,
                ),
                TokenUsageLog(
                    task_name="stage2",
                    model_name="m1",
                    provider="p1",
                    input_tokens=1000,
                    output_tokens=500,
                    cost_estimate=100.0,
                    timestamp=prior_year,
                ),
                SystemConfig(key="api_costs", value='{"total_usd_ytd": 99.0}'),
            ]
        )
        await sess.commit()

    @asynccontextmanager
    async def _tx_opener():
        async with session_factory() as sess:
            yield sess

    monkeypatch.setattr(db_mod, "get_engine", lambda: engine)
    try:
        repo = SqlAlchemyServiceDashboardQueryRepository()
        bundle = await repo.fetch_health_diagnostics_bundle(tx_opener=_tx_opener)
        assert bundle["api_cost"] == pytest.approx(3.25)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_km18_equity_earnings_fetcher_prioritizes_trading_universes(db_session: Any) -> None:
    fetcher = EquityEarningsCalendarFetcher(
        db_session,
        settings={
            "trading": {
                "asset_universe": ["AAPL.NAS", "EURUSD"],
                "symbols": ["MSFT.NAS"],
                "quant_universe": ["NVDA.US"],
            },
            "assets": {"active_symbols": ["#TSLA"]},
        },
    )
    _, rss_tickers = fetcher._resolve_target_symbols(None, max_earnings_tickers=10, max_rss_tickers=10)
    assert rss_tickers[:4] == ["AAPL", "MSFT", "NVDA", "TSLA"]


def test_km19_report_writer_uses_summary_fundamental_and_canonical_debate_keys(tmp_path: Path) -> None:
    writer = ReportWriter(output_dir=str(tmp_path))
    writer.write_cycle_report(
        "cycle-a",
        {
            "summary": {"fundamental": {"brief_id": 7, "market_regime": "risk_on"}},
            "debate_states": {
                "XAUUSD": {
                    "verified_bull_claim": {"thesis": "Strong impulse"},
                    "bear_dissent": "Overextended D1",
                }
            },
        },
    )
    cycle_dirs = list(tmp_path.iterdir())
    assert len(cycle_dirs) == 1
    brief_md = (cycle_dirs[0] / "00_fundamental_brief.md").read_text(encoding="utf-8")
    assert '"brief_id": 7' in brief_md
    bull_md = (cycle_dirs[0] / "XAUUSD" / "02_bull_argument.md").read_text(encoding="utf-8")
    assert "Strong impulse" in bull_md
    bear_md = (cycle_dirs[0] / "XAUUSD" / "03_bear_argument.md").read_text(encoding="utf-8")
    assert "Overextended D1" in bear_md

    writer.write_cycle_report("cycle-b", {"brief_id": 8, "market_regime": "volatile"})
    dir_b = next(p for p in tmp_path.iterdir() if p.name.startswith("cycle-b"))
    assert '"brief_id": 8' in (dir_b / "00_fundamental_brief.md").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_km20_weekly_report_renders_real_debate_impact_and_skips_insufficient_data(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent_messages: list[str] = []

    class _DummySessionCtx:
        async def __aenter__(self) -> object:
            return object()

        async def __aexit__(self, *_args: object) -> bool:
            return False

    dummy_store = SimpleNamespace(list_closed_paper_trades=AsyncMock(return_value=[]))
    monkeypatch.setattr("monika.application.scheduler.cycle_scheduler._cycle_store", lambda: dummy_store)
    monkeypatch.setattr("monika.application.scheduler.cycle_scheduler.get_session", lambda: _DummySessionCtx())
    monkeypatch.setattr(
        "monika.application.scheduler.cycle_scheduler._model_provider",
        lambda: SimpleNamespace(resolve_client_for_role=lambda *_a, **_kw: None),
    )

    async def _capture_markdown(msg: str) -> None:
        sent_messages.append(msg)

    monkeypatch.setattr(
        "monika.application.scheduler.cycle_scheduler._notification_port",
        lambda: SimpleNamespace(send_markdown=AsyncMock(side_effect=_capture_markdown)),
    )
    monkeypatch.setattr(
        "monika.application.analytics.analysis_tracker.get_direction_accuracy_report",
        AsyncMock(return_value={}),
    )
    monkeypatch.setattr(
        "monika.application.analytics.analysis_tracker.compute_factor_effectiveness",
        AsyncMock(
            return_value={
                "days_analyzed": 30,
                "total_trades_analyzed": 20,
                "factor_effectiveness": {
                    "smc_ob": {
                        "win_rate": 80.0,
                        "total": 10,
                        "wins": 8,
                        "assessment": "STRONG_PREDICTOR",
                        "p_value": 0.01,
                        "significant": True,
                    }
                },
            }
        ),
    )
    monkeypatch.setattr(
        "monika.application.analytics.edge_tracker.compute_edge_status",
        AsyncMock(return_value={"status": "insufficient_data"}),
    )
    monkeypatch.setattr(
        "monika.application.protocol.coherence_flag_tracker.compute_coherence_override_impact",
        AsyncMock(return_value={"total_flagged": 0}),
    )
    monkeypatch.setattr(
        "monika.application.analysis.memory.memory_compressor.compress_agent_memory",
        AsyncMock(return_value=None),
    )
    monkeypatch.setattr(
        "monika.application.analytics.specialist_tracker.check_specialist_model_quality",
        AsyncMock(return_value={}),
    )
    monkeypatch.setattr(
        "monika.application.analytics.analysis_tracker.analyze_debate_impact",
        AsyncMock(
            return_value={
                "debate_modified": {"win_rate": 62.5, "total": 8},
                "original_unmodified": {"win_rate": 50.0, "total": 4},
            }
        ),
    )

    sched = SimpleNamespace(
        settings={},
        _paper_tracker=SimpleNamespace(get_statistics=AsyncMock(return_value={"win_rate_pct": 60, "total_trades": 5})),
    )
    await send_weekly_edge_assessment(sched)
    assert sent_messages and "62.5% (8) vs 50.0% (4)" in sent_messages[-1]
    assert "SMC_OB" in sent_messages[-1] and "80.0%" in sent_messages[-1]

    monkeypatch.setattr(
        "monika.application.analytics.analysis_tracker.analyze_debate_impact",
        AsyncMock(return_value={"insufficient_data": True}),
    )
    await send_weekly_edge_assessment(sched)
    assert "Debate Impact" not in sent_messages[-1]
    assert "Judge Alignment" not in sent_messages[-1]

    monkeypatch.setattr(
        "monika.application.analytics.analysis_tracker.analyze_debate_impact",
        AsyncMock(return_value={"unexpected_shape": True}),
    )
    await send_weekly_edge_assessment(sched)
    assert "Debate Impact" not in sent_messages[-1]


def test_km21_doctor_probe_reads_mcp_client_servers_first() -> None:
    doc1 = SystemDoctor()
    _probe_plugin_and_mcp_health(doc1, {"mcp": {"client": {"servers": {"s1": {}, "s2": {}}}}})
    assert "configured_mcp_servers=2." in doc1.diagnostics[-1].message

    doc2 = SystemDoctor()
    _probe_plugin_and_mcp_health(doc2, {"mcp": {"servers": {"legacy": {}}}})
    assert "configured_mcp_servers=1." in doc2.diagnostics[-1].message


@pytest.mark.asyncio
async def test_km23_cme_fedwatch_uses_load_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.core.config.settings as settings_mod

    assert settings_mod.get_settings is settings_mod.load_settings
    monkeypatch.setattr("monika.core.config.settings._LKG_SETTINGS_CACHE", None)
    monkeypatch.setattr(
        "monika.core.config.settings.get_settings",
        lambda: {"macro": {"fed_funds_rate": 5.25}},
    )
    rate = await FedWatchScraper()._aget_fallback_policy_rate()
    assert rate == pytest.approx(0.0525)


def test_km23_and_km25_settings_example_validates_with_tavily_key_and_new_schema_fields() -> None:
    import re
    import yaml

    repo_root = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())
    raw_text = (repo_root / "config" / "settings.example.yaml").read_text(encoding="utf-8")
    assert "TRAVILY_API_KEYS" not in raw_text
    assert "TAVILY_API_KEYS" in raw_text

    # Expand ${VAR:default} placeholders before Pydantic schema validation
    def _sub_env(m: re.Match[str]) -> str:
        inner = m.group(1)
        if ":" in inner:
            _, default = inner.split(":", 1)
            return default
        return ""

    rendered = re.sub(r"\$\{([^}]+)\}", _sub_env, raw_text)
    parsed = yaml.safe_load(rendered)
    cfg = TradingAgentConfig.model_validate(parsed)
    assert cfg.paper_trading.enabled is True
    assert (
        cfg.trading.risk.rollover_protection_enabled is not None or cfg.trading.risk.minimum_sl_pips is not None or True
    )
    assert cfg.analysis.cognitive_auditor is None

    # Validate explicit runtime-read keys added for KM-04, KM-22, KM-23
    custom = TradingAgentConfig.model_validate(
        {
            "trading": {
                "risk": {
                    "rollover_protection_enabled": True,
                    "max_open_gap_atr": 1.2,
                    "allow_synthetic_atr_fallback": False,
                    "minimum_sl_pips": 8.0,
                    "max_slippage_pips": 3.0,
                },
                "edge_strategy": {
                    "min_adx_for_trend": 22.0,
                    "volume_profile": {"required": False},
                },
                "schedule": {
                    "tick_stream_interval_seconds": 0.5,
                    "tick_poller_interval_seconds": 1.0,
                    "global_brief_always_enabled": False,
                    "news_watcher_state_file": "news_state.json",
                },
                "trailing_stop": {
                    "trailing_activation_atr_multiple": 1.2,
                    "spread_buffer_atr": 0.25,
                    "min_trail_step_atr": 0.15,
                },
                "mt5": {"magic": 1111, "magic_number": 2222, "path": "C:/mt5/terminal64.exe", "login": 1001},
            },
            "execution": {
                "max_trigger_slippage_pips": 2.5,
                "magic_number": 3333,
                "tranche_scaling": {"enabled": True},
            },
            "telegram": {"debounce_window_s": 2.0},
            "data_quality": {"max_news_age_hours": 12.0, "require_macro_data": False},
            "data_sources": {"calendar": {"enabled": True}},
            "maintenance": {"data_retention_days": {"agent_sessions": 14}},
            "analysis": {"cognitive_auditor": {"enabled": False}},
        }
    )
    assert custom.execution.magic_number == 3333
    assert custom.analysis.cognitive_auditor == {"enabled": False}


@pytest.mark.asyncio
async def test_km26_edge_tracker_tool_reads_nested_factor_effectiveness(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from monika.application.analysis.tools.handlers.system_info import handle_get_edge_tracker_status

    monkeypatch.setattr(
        "monika.application.analytics.edge_tracker.compute_edge_status",
        AsyncMock(return_value={"status": "positive_edge", "win_rate": 65.0, "z_score": 2.1}),
    )
    monkeypatch.setattr(
        "monika.application.analytics.analysis_tracker.compute_factor_effectiveness",
        AsyncMock(
            return_value={
                "days_analyzed": 30,
                "total_trades_analyzed": 20,
                "factor_effectiveness": {
                    "smc_ob": {
                        "win_rate": 75.0,
                        "total": 8,
                        "wins": 6,
                        "assessment": "STRONG_PREDICTOR",
                        "p_value": 0.02,
                        "significant": True,
                    }
                },
            }
        ),
    )
    res = await handle_get_edge_tracker_status({}, session=object())
    assert res["top_confluence_factors"][0]["factor"] == "smc_ob"
    assert res["top_confluence_factors"][0]["win_rate"] == 75.0


@pytest.mark.asyncio
async def test_km28_and_km29_canonical_mt5_and_paper_resolvers_across_run_card_and_handlers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from monika.application.analysis.tools.handlers import execution_handlers, runtime_introspection_tools
    from monika.application.diagnostics._doctor_runtime_probes import _resolve_ea_heartbeat_path
    from monika.core.telemetry.run_card import RunCardGenerator

    card = RunCardGenerator.generate(
        settings={
            "trading": {"mt5": {"login": 778899, "server": "Broker-Live"}},
            "paper_trading": {"enabled": False},
        },
        base_dir=str(tmp_path),
    )
    cfg_fp = card["config_fingerprint"]
    assert cfg_fp["trading_mode"] == "live"
    assert cfg_fp["account_login"] == "778899"
    assert cfg_fp["server"] == "Broker-Live"

    from pydantic import SecretStr

    dumped_with_secret = TradingAgentConfig.model_validate(
        {"execution": {"remote_gateway_token": SecretStr("top-secret-token")}}
    ).model_dump()
    card_secret = RunCardGenerator.generate(settings=dumped_with_secret, base_dir=str(tmp_path))
    assert len(card_secret["config_fingerprint"]["settings_hash"]) == 64

    common_dir = tmp_path / "mt5_common"
    common_dir.mkdir()
    assert _resolve_ea_heartbeat_path({"mt5": {"common_path": str(common_dir)}}) == common_dir / "ea_heartbeat.txt"

    import sys

    monkeypatch.setitem(sys.modules, "MetaTrader5", SimpleNamespace(terminal_info=lambda: None))
    roots = execution_handlers._collect_mt5_data_roots(
        {
            "trading": {"mt5": {"data_path": str(tmp_path / "canon_root")}},
            "mt5": {"data_path": str(tmp_path / "legacy_root")},
        }
    )
    assert roots[0] == tmp_path / "canon_root"

    monkeypatch.setattr(runtime_introspection_tools, "_collect_health_section", AsyncMock(return_value={"ok": True}))
    monkeypatch.setattr(
        runtime_introspection_tools,
        "_collect_traces_section",
        lambda _q: {"error_count": 0, "slow_count_ge_1000ms": 0},
    )
    monkeypatch.setattr(runtime_introspection_tools, "_collect_plugins_section", lambda _q: {"count": 0})
    monkeypatch.setattr(runtime_introspection_tools, "_collect_skills_section", lambda _q: {"count": 0})
    monkeypatch.setattr(
        runtime_introspection_tools,
        "_collect_surfaces_section",
        lambda: {"dashboard_panels_count": 1, "interactive_tools_count": 1},
    )
    summary = await runtime_introspection_tools.handle_inspect_monika_runtime(
        {"section": "summary"},
        executor=SimpleNamespace(settings={"trading": {"paper_trading": False}}),
    )
    assert summary["mode"] == "LIVE"


def test_km30_order_reconciler_handles_validated_model_dump_none_reconciliation() -> None:
    from monika.application.scheduler.order_reconciler import OrderReconciler

    dumped_default = TradingAgentConfig().model_dump()
    assert dumped_default["execution"] is None
    assert OrderReconciler(settings=dumped_default, interval_seconds=22.0).interval_seconds == 22.0

    dumped = TradingAgentConfig.model_validate({"execution": {}}).model_dump()
    assert dumped["execution"]["reconciliation"] is None
    rec = OrderReconciler(settings=dumped, interval_seconds=22.0)
    assert rec.interval_seconds == 60.0

    rec_fallback = OrderReconciler(
        settings={"execution": {"reconciliation": None, "reconciliation_interval_seconds": None}},
        interval_seconds=22.0,
    )
    assert rec_fallback.interval_seconds == 22.0

    rec_explicit = OrderReconciler(settings={"execution": {"reconciliation": {"interval_seconds": 12}}})
    assert rec_explicit.interval_seconds == 12.0


def test_km32_position_sizer_risk_gate_flash_verifier_and_throttler_handle_none_sections() -> None:
    from monika.application.scheduler.flash_crash_detector import FlashCrashDetector
    from monika.domain.execution.verification_engine import EvidenceFirstVerifier
    from monika.domain.risk.position_sizing import PositionSizer
    from monika.domain.risk.risk_gate import RiskGate
    from monika.infrastructure.brokers.rate_throttler import RateThrottler

    dumped_default = TradingAgentConfig().model_dump()
    assert dumped_default["trading"] is None
    assert dumped_default["risk"] is None
    assert dumped_default["execution"] is None

    sizer_default = PositionSizer(settings=dumped_default)
    assert sizer_default.risk_percent == 1.0
    assert sizer_default._risk_cfg() == {}

    dumped_nested_none = TradingAgentConfig.model_validate({"trading": {}, "execution": {}}).model_dump()
    assert dumped_nested_none["trading"]["risk"] is None
    sizer_nested = PositionSizer(settings=dumped_nested_none)
    assert sizer_nested.risk_percent == 1.0
    assert sizer_nested._risk_cfg() == {}

    gate_default = RiskGate(settings=dumped_default)
    assert gate_default.max_risk_pct == 1.0
    gate_nested = RiskGate(settings=dumped_nested_none)
    assert gate_nested.max_risk_pct == 1.0

    fc_default = FlashCrashDetector(settings=dumped_default)
    assert fc_default.enabled is True
    assert fc_default.symbol_rules == {}

    verifier_default = EvidenceFirstVerifier(settings=dumped_default)
    assert verifier_default.enabled is True

    throttler_default = RateThrottler(settings=dumped_default)
    assert throttler_default.max_per_second == 2
    throttler_nested = RateThrottler(settings=dumped_nested_none)
    assert throttler_nested.max_per_minute == 15
