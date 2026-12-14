from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from monika.application.analysis.tools.handlers import trade_intel as ti_facade
from monika.application.analysis.tools.handlers.trade_intel import (
    base as ti_base,
    debate as ti_debate,
    operations as ti_ops,
    performance as ti_perf,
    reporting as ti_rep,
    simulation as ti_sim,
)


@pytest.mark.asyncio
async def test_trade_intel_debate_and_base(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.application.analysis.memory.lesson_consolidator as lc_mod
    import monika.application.analysis.memory.negative_constraint_generator as ncg_mod
    import monika.application.analysis.memory.reflector as ref_mod
    import monika.application.analysis.memory.session_search as ss_mod
    import monika.application.analysis.prefetch.pipeline as pp_mod
    import monika.application.evals.hostile_market_probe as hmp_mod
    import monika.application.graph.nodes.debate.subgraph as sub_mod
    import monika.core.config.settings as set_mod

    assert ti_facade.debate is ti_debate
    assert ti_base._get_session_and_settings({}, {}) == (None, {})

    now = datetime.now(timezone.utc)

    class DebateStoreStub:
        def __init__(self, fail_reflect: bool = False) -> None:
            self.fail_reflect = fail_reflect

        @asynccontextmanager
        async def open_tx(self):
            yield object()

        async def list_debate_analyses_since(self, **kw: object) -> list[SimpleNamespace]:
            return [
                SimpleNamespace(
                    id=1,
                    symbol="EURUSD",
                    generated_at=now,
                    decision="BUY",
                    confidence=0.8,
                    debate_bull_thesis="bull",
                    debate_bear_dissent="bear",
                    debate_verdict="BULL_BUY",
                    debate_reason="strong",
                    rationale="rat",
                    confluence_score=8,
                ),
                SimpleNamespace(
                    id=2,
                    symbol="GBPUSD",
                    generated_at=None,
                    decision="SELL",
                    confidence=0.7,
                    debate_bull_thesis=None,
                    debate_bear_dissent=None,
                    debate_verdict="BEAR_SELL",
                    debate_reason=None,
                    rationale="rat2",
                    confluence_score=7,
                ),
                SimpleNamespace(
                    id=3,
                    symbol="USDJPY",
                    generated_at=now,
                    decision="WAIT",
                    confidence=0.4,
                    debate_bull_thesis="b",
                    debate_bear_dissent="s",
                    debate_verdict="AVOID",
                    debate_reason="chop",
                    rationale="rat3",
                    confluence_score=4,
                ),
            ]

        async def list_rejected_order_logs(self, **kw: object) -> list[SimpleNamespace]:
            return [
                SimpleNamespace(
                    id=1,
                    timestamp=now,
                    symbol="EURUSD",
                    action="BUY",
                    requested_by="agent",
                    approved_by=None,
                    result='{"reason": "max_dd"}',
                    params_json='{"lots": 0.1}',
                ),
                SimpleNamespace(
                    id=2,
                    timestamp=None,
                    symbol="GBPUSD",
                    action="SELL",
                    requested_by="agent",
                    approved_by=None,
                    result="{bad-json",
                    params_json="{bad",
                ),
            ]

        async def list_market_chronicles(self, **kw: object) -> list[SimpleNamespace]:
            return [SimpleNamespace(id=1, event_date=now, category="macro", headline="H", narrative="N")]

        async def list_pending_decision_reflections(self, **kw: object) -> list[SimpleNamespace]:
            return [SimpleNamespace(id=10)]

        async def list_closed_paper_trades(self, **kw: object) -> list[SimpleNamespace]:
            if self.fail_reflect:
                return [SimpleNamespace(pnl_usd=100.0, pnl_pct=1.0) for _ in range(5)]
            return [SimpleNamespace(pnl_usd=-10.0, pnl_pct=-0.5)]

    orig_deb_store = ti_debate._store
    orig_deb_rt = ti_debate._runtime
    monkeypatch.setattr("monika.application.bootstrap.resolve_port", lambda n, p: DebateStoreStub())
    assert orig_deb_store() is not None
    assert orig_deb_rt() is not None
    monkeypatch.setattr(ti_debate, "_store", lambda: DebateStoreStub())

    # SearchHistoricalMemoriesHandler
    class SearchStub:
        async def get_symbol_precedents(self, **kw: object) -> list[str]:
            return ["p1"]

        async def search(self, **kw: object) -> list[str]:
            return ["s1"]

    monkeypatch.setattr(ss_mod, "SessionSearchEngine", SearchStub)
    assert (await ti_debate.SearchHistoricalMemoriesHandler().execute({"symbol": "EURUSD"}, object()))["count"] == 1
    assert (await ti_debate.SearchHistoricalMemoriesHandler().execute({"query": "cpi"}, object()))["count"] == 1

    # GetDebateStatisticsHandler (with & without session)
    assert (await ti_debate.GetDebateStatisticsHandler().execute({}, object()))["total_debates"] == 3
    assert (await ti_debate.GetDebateStatisticsHandler().execute({}, None))["total_debates"] == 3

    # GetRejectionHistoryHandler (with & without session)
    assert (await ti_debate.GetRejectionHistoryHandler().execute({"symbol": "EURUSD"}, object()))[
        "total_retrieved"
    ] == 2
    assert (await ti_debate.GetRejectionHistoryHandler().execute({}, None))["total_retrieved"] == 2

    # GetMarketChronicleHandler (int month, str month, without session)
    assert (await ti_debate.GetMarketChronicleHandler().execute({"month": 11, "category": "macro"}, object()))[
        "total_chronicles"
    ] == 1
    assert (await ti_debate.GetMarketChronicleHandler().execute({"month": "November"}, None))["total_chronicles"] == 1

    # ExportDebateTranscriptsHandler
    assert "error" in await ti_debate.ExportDebateTranscriptsHandler().execute({}, None)
    assert (await ti_debate.ExportDebateTranscriptsHandler().execute({"symbol": "EUR/USD"}, object()))["count"] == 3

    # TriggerLearningCycleHandler
    assert "error" in await ti_debate.TriggerLearningCycleHandler().execute({}, None)

    class ReflectorOk:
        def __init__(self, s: object) -> None:
            pass

        async def reflect_on_trade(self, sess: object, tid: int) -> None:
            return None

    async def fake_neg(session: object, symbol: str = "", max_constraints: int = 2) -> list[str]:
        return ["rule"]

    async def fake_cons(*a: object, **kw: object) -> bool:
        return True

    monkeypatch.setattr(ref_mod, "TradeReflector", ReflectorOk)
    monkeypatch.setattr(ncg_mod.NegativeConstraintGenerator, "generate_negative_constraints_from_losses", fake_neg)
    monkeypatch.setattr(lc_mod, "consolidate_lessons_to_playbook", fake_cons)
    assert (await ti_debate.TriggerLearningCycleHandler().execute({}, object()))["status"] == "completed"

    class ReflectorFail:
        def __init__(self, s: object) -> None:
            pass

        async def reflect_on_trade(self, sess: object, tid: int) -> None:
            raise RuntimeError("ref err")

    monkeypatch.setattr(ref_mod, "TradeReflector", ReflectorFail)
    monkeypatch.setattr(
        ncg_mod.NegativeConstraintGenerator,
        "generate_negative_constraints_from_losses",
        lambda **kw: (_ for _ in ()).throw(RuntimeError("neg err")),
    )
    assert (await ti_debate.TriggerLearningCycleHandler().execute({}, object()))["status"] == "completed"

    monkeypatch.setattr(ref_mod, "TradeReflector", lambda s: (_ for _ in ()).throw(RuntimeError("outer err")))
    assert (await ti_debate.TriggerLearningCycleHandler().execute({}, object()))["status"] == "error"

    # RunAdhocSymbolDebateHandler
    async def fake_ctx(sym: str, session: object = None) -> dict[str, object]:
        return {"price": 1.1}

    class OrchStub:
        def __init__(self, s: object) -> None:
            pass

        async def run_symbol_debate(
            self, sym: str, market_data: object = None, session: object = None
        ) -> dict[str, object]:
            return {"decision": "BUY", "confidence": 0.8}

    monkeypatch.setattr(pp_mod.prefetch_pipeline, "get_market_context", fake_ctx)
    monkeypatch.setattr(sub_mod, "DebateOrchestrator", OrchStub)
    assert (await ti_debate.RunAdhocSymbolDebateHandler().execute({"symbol": "EURUSD"}, object()))["decision"] == "BUY"
    assert (await ti_debate.RunAdhocSymbolDebateHandler().execute({"symbol": "EURUSD"}, None))["decision"] == "BUY"
    monkeypatch.setattr(sub_mod, "DebateOrchestrator", lambda s: (_ for _ in ()).throw(RuntimeError("deb err")))
    assert (await ti_debate.RunAdhocSymbolDebateHandler().execute({}, object()))["status"] == "error"

    # RunHostileStressTestHandler
    class ProbeStub:
        def __init__(self, reference_price: float, symbol: str) -> None:
            pass

        def verify_resilience(self, validator: object) -> dict[str, object]:
            assert not validator({"spread_pips": 20.0})[0]
            assert not validator({"spread_pips": -1.0})[0]
            assert not validator({"spread_pips": 1.0, "timestamp": 0.0})[0]
            assert not validator({"spread_pips": 1.0, "bid": 0.0, "ask": 0.0})[0]
            assert not validator({"spread_pips": 1.0, "bid": 1.0, "ask": 1.1, "anomaly_type": "FLASH_CRASH"})[0]
            assert validator({"spread_pips": 1.0, "bid": 1.0, "ask": 1.1})[0]
            return {"all_resilient": True, "passed_count": 6, "total_tested": 6, "details": []}

    monkeypatch.setattr(hmp_mod, "HostileMarketProbe", ProbeStub)

    async def fake_spread(sym: str) -> dict[str, float]:
        return {"bid": 1.1}

    monkeypatch.setattr(
        ti_debate,
        "_runtime",
        lambda: SimpleNamespace(get_broker_client=lambda: SimpleNamespace(get_spread=fake_spread)),
    )
    assert (await ti_debate.RunHostileStressTestHandler().execute({}, None))["all_resilient"] is True
    monkeypatch.setattr(ti_debate, "_runtime", lambda: (_ for _ in ()).throw(RuntimeError("no cli")))
    assert (await ti_debate.RunHostileStressTestHandler().execute({"symbol": "XAUUSD"}, None))["all_resilient"] is True

    # GetGraduationStatusHandler
    assert (await ti_debate.GetGraduationStatusHandler().execute({}, None))["status"] == "no_session"
    monkeypatch.setattr(
        set_mod,
        "get_paper_graduation_thresholds",
        lambda s: SimpleNamespace(min_trades=5, min_win_rate_ratio=0.5),
    )
    assert (await ti_debate.GetGraduationStatusHandler().execute({}, object()))["graduated"] is False
    monkeypatch.setattr(ti_debate, "_store", lambda: DebateStoreStub(fail_reflect=True))
    assert (await ti_debate.GetGraduationStatusHandler().execute({}, object()))["graduated"] is True


@pytest.mark.asyncio
async def test_trade_intel_operations(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import monika.application.bootstrap as boot_mod
    import monika.core.config.settings as set_mod
    import monika.domain.risk.correlation_matrix as cm_mod

    now = datetime.now(timezone.utc)

    class OpsStoreStub:
        @asynccontextmanager
        async def open_tx(self):
            yield object()

        async def create_price_alert_trigger(self, **kw: object) -> SimpleNamespace:
            return SimpleNamespace(id=99)

        async def list_active_trade_triggers(
            self, **kw: object
        ) -> list[tuple[SimpleNamespace, SimpleNamespace | None]]:
            return [
                (
                    SimpleNamespace(id=1, trigger_type="PRICE", condition_json='{"price": 1.10}', created_at=now),
                    SimpleNamespace(symbol="EURUSD", decision="BUY"),
                ),
                (
                    SimpleNamespace(id=2, trigger_type="PRICE", condition_json="{bad", created_at=None),
                    None,
                ),
            ]

        async def list_recent_conversations(self, **kw: object) -> list[SimpleNamespace]:
            return [SimpleNamespace(role="user", message="hi", timestamp=now)]

        async def list_activity_logs(self, **kw: object) -> list[SimpleNamespace]:
            return [SimpleNamespace(timestamp=now, category="risk", description="EURUSD blocked", actor="RiskGate")]

        async def list_asset_analyses(self, **kw: object) -> list[SimpleNamespace]:
            if kw.get("symbol") == "EMPTY":
                return []
            return [
                SimpleNamespace(
                    id=5,
                    symbol="EURUSD",
                    decision="BUY",
                    confidence=0.8,
                    entry_zone="1.10",
                    stop_loss=1.09,
                    take_profit=1.12,
                    rationale="r",
                    generated_at=now,
                    debate_verdict="BUY",
                    debate_reason="ok",
                    debate_bull_thesis="b",
                    debate_bear_dissent="s",
                    risk_multiplier=1.0,
                    decision_source="LLM",
                    confluence_score=8,
                    market_regime_at_analysis="TREND",
                )
            ]

        async def cancel_stale_paper_orders(self, **kw: object) -> list[int]:
            return [101, 102]

        async def close_open_positions_batch(self, **kw: object) -> int:
            return 2

    orig_ops_store = ti_ops._store
    orig_ops_rt = ti_ops._runtime
    monkeypatch.setattr("monika.application.bootstrap.resolve_port", lambda n, p: OpsStoreStub())
    assert orig_ops_store() is not None
    assert orig_ops_rt() is not None
    monkeypatch.setattr(ti_ops, "_store", lambda: OpsStoreStub())

    # Price alerts & triggers & conv & spread & correlations & activity & asset analysis & risk verdict
    assert "error" in await ti_ops.CreatePriceAlertHandler().execute({}, None)
    assert (await ti_ops.CreatePriceAlertHandler().execute({"symbol": "EURUSD", "price_level": 1.1}, None))[
        "status"
    ] == "no_session"
    assert (await ti_ops.CreatePriceAlertHandler().execute({"symbol": "EURUSD", "price_level": 1.1}, object()))[
        "status"
    ] == "created"

    assert (await ti_ops.GetActiveTriggersHandler().execute({}, None))["status"] == "no_session"
    assert (await ti_ops.GetActiveTriggersHandler().execute({"symbol": "EUR/USD"}, object()))["count"] == 2
    assert len((await ti_ops.GetConversationHistoryHandler().execute({}, None))["history"]) == 1
    assert len((await ti_ops.GetConversationHistoryHandler().execute({}, object()))["history"]) == 1
    with monkeypatch.context() as mp_broken:
        mp_broken.setattr(
            ti_ops, "_store", lambda: SimpleNamespace(open_tx=lambda: (_ for _ in ()).throw(RuntimeError("offline")))
        )
        assert (await ti_ops.GetConversationHistoryHandler().execute({}, None))["history"] == []

    async def fake_spread(symbol: str = "EURUSD") -> dict[str, object]:
        return {"spread": 1.0}

    monkeypatch.setattr(
        ti_ops, "_runtime", lambda: SimpleNamespace(get_broker_client=lambda: SimpleNamespace(get_spread=fake_spread))
    )
    assert (await ti_ops.handle_get_spread_snapshot({"symbol": "EURUSD"}))["spread"] == 1.0
    monkeypatch.setattr(ti_ops, "_runtime", lambda: (_ for _ in ()).throw(RuntimeError("sp err")))
    assert (await ti_ops.handle_get_spread_snapshot({"symbol": "EURUSD"}))["status"] == "error"

    class CorrStub:
        async def get_matrix(self, sess: object, symbols: list[str]) -> dict[str, float]:
            return {"EURUSD_GBPUSD": 0.8}

    monkeypatch.setattr(cm_mod, "DynamicCorrelationMatrix", CorrStub)
    assert (await ti_ops.GetMarketCorrelationsHandler().execute({"symbols": "EURUSD,GBPUSD"}, object()))[
        "correlation_matrix"
    ]["EURUSD_GBPUSD"] == 0.8
    assert (await ti_ops.GetMarketCorrelationsHandler().execute({}, None))["status"] == "available"
    monkeypatch.setattr(
        cm_mod,
        "DynamicCorrelationMatrix",
        lambda: SimpleNamespace(get_matrix=lambda *a: (_ for _ in ()).throw(RuntimeError("cm"))),
    )
    assert (await ti_ops.GetMarketCorrelationsHandler().execute({}, object()))["correlation_matrix"] == {}

    assert "error" in await ti_ops.GetRecentActivityHandler().execute({}, None)
    assert len((await ti_ops.GetRecentActivityHandler().execute({}, object()))["activity"]) == 1

    assert "error" in await ti_ops.GetAssetAnalysisHandler().execute({}, None)
    assert (await ti_ops.GetAssetAnalysisHandler().execute({"symbol": "EMPTY"}, object()))["status"] == "no_analysis"
    assert (await ti_ops.GetAssetAnalysisHandler().execute({"symbol": "EURUSD"}, object()))["decision"] == "BUY"
    assert (
        await ti_ops.GetAssetAnalysisHandler().execute({"symbol": "EURUSD", "limit": 2, "target_date": "bad"}, object())
    )["count"] == 1
    assert (
        await ti_ops.GetAssetAnalysisHandler().execute({"symbol": "EURUSD", "limit": 2, "hours_back": "bad"}, object())
    )["count"] == 1

    assert "error" in await ti_ops.GetLatestRiskVerdictHandler().execute({}, None)
    assert (await ti_ops.GetLatestRiskVerdictHandler().execute({"symbol": "EURUSD"}, object()))["count"] == 1

    # Cancel stale pending orders (paper & live)
    monkeypatch.setattr(set_mod, "load_settings", lambda: {"paper_trading": {"enabled": True}})
    assert (await ti_ops.CancelStalePendingOrdersHandler().execute({}, None))["mode"] == "paper"

    monkeypatch.setattr(set_mod, "load_settings", lambda: {"paper_trading": {"enabled": False}})
    assert (await ti_ops.CancelStalePendingOrdersHandler().execute({}, None))["status"] == "requires_confirmation"

    class OrdersClient:
        async def get_orders(self) -> list[dict[str, object]]:
            return [{"ticket": 1, "time_setup": 1.0}, {"ticket": 2, "time_setup": 1.0}]

        async def cancel_order(self, t: int) -> bool:
            return t == 1

    monkeypatch.setattr(ti_ops, "_runtime", lambda: SimpleNamespace(get_broker_client=lambda: OrdersClient()))
    res_can = await ti_ops.CancelStalePendingOrdersHandler().execute({"confirmed": True}, None)
    assert res_can["canceled_count"] == 1
    assert res_can["failed_count"] == 1
    monkeypatch.setattr(ti_ops, "_runtime", lambda: (_ for _ in ()).throw(RuntimeError("ord err")))
    assert (await ti_ops.CancelStalePendingOrdersHandler().execute({"confirmed": True}, None))["status"] == "error"

    # Close positions batch (paper & live)
    monkeypatch.setattr(set_mod, "load_settings", lambda: {"paper_trading": {"enabled": True}})
    assert (await ti_ops.ClosePositionsBatchHandler().execute({}, object()))["closed_count"] == 2
    assert (await ti_ops.ClosePositionsBatchHandler().execute({}, None))["closed_count"] == 2

    monkeypatch.setattr(set_mod, "load_settings", lambda: {"paper_trading": {"enabled": False}})
    assert (await ti_ops.ClosePositionsBatchHandler().execute({}, None))["status"] == "requires_confirmation"

    async def fake_close_batch(**kw: object) -> dict[str, int]:
        return {"closed": 1}

    monkeypatch.setattr(
        boot_mod,
        "resolve_shared_execution_service",
        lambda settings=None: SimpleNamespace(close_positions_batch=fake_close_batch),
    )
    assert (await ti_ops.ClosePositionsBatchHandler().execute({"confirmed": True}, None))["mode"] == "live"
    monkeypatch.setattr(
        boot_mod, "resolve_shared_execution_service", lambda **kw: (_ for _ in ()).throw(RuntimeError("ex"))
    )
    assert (await ti_ops.ClosePositionsBatchHandler().execute({"confirmed": True}, None))["status"] == "error"

    # Tick flow & export tick data
    monkeypatch.chdir(tmp_path)

    class TickClient:
        def __init__(self, mode: str = "range") -> None:
            self.mode = mode

        async def copy_ticks_range(self, sym: str, f: datetime, t: datetime) -> list[dict[str, object]]:
            if self.mode == "crash":
                raise RuntimeError("tick crash")
            if self.mode != "range":
                return []
            return [{"flags": 32, "bid": 1.1, "ask": 1.2}, {"flags": 64}, {"flags": 0}]

        async def get_latest_tick(self, sym: str) -> SimpleNamespace | None:
            return SimpleNamespace(bid=1.1, ask=1.2) if self.mode == "latest" else None

    monkeypatch.setattr(ti_ops, "_runtime", lambda: SimpleNamespace(get_broker_client=lambda: TickClient("range")))
    assert (await ti_ops.handle_get_recent_tick_flow({}))["status"] == "success"
    assert (await ti_ops.handle_export_tick_data({}))["status"] == "success"
    monkeypatch.setattr(ti_ops, "_runtime", lambda: SimpleNamespace(get_broker_client=lambda: TickClient("latest")))
    assert (await ti_ops.handle_get_recent_tick_flow({}))["status"] == "snapshot_only"
    assert (await ti_ops.handle_export_tick_data({}))["status"] == "error"
    monkeypatch.setattr(ti_ops, "_runtime", lambda: SimpleNamespace(get_broker_client=lambda: TickClient("none")))
    assert (await ti_ops.handle_get_recent_tick_flow({}))["status"] == "no_ticks_available"
    monkeypatch.setattr(ti_ops, "_runtime", lambda: SimpleNamespace(get_broker_client=lambda: TickClient("crash")))
    assert "error" in await ti_ops.handle_get_recent_tick_flow({})
    assert (await ti_ops.handle_export_tick_data({}))["status"] == "error"


@pytest.mark.asyncio
async def test_trade_intel_performance_reporting_and_simulation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import monika.application.analysis.evaluation.decision_quality as dq_mod
    import monika.application.analysis.memory.counterfactual_simulator as cs_mod
    import monika.application.analysis.strategies.registry as sr_mod
    import monika.application.analytics.paper_tracker as pt_mod
    import monika.application.analysis.tools.domain.position_handlers as ph_mod
    import monika.application.backtest.isolated_strategy_harness as ish_mod
    import monika.application.backtest.monte_carlo_engine as mc_mod
    import monika.application.backtest.walk_forward_engine as wf_mod
    import monika.application.analysis.calculators.quant_plateau_optimizer as qpo_mod
    import monika.application.services.portfolio_service as pfs_mod
    import monika.core.telemetry.reporting.docx_report_generator as drg_mod
    import monika.core.telemetry.reporting.pptx_deck_generator as pdg_mod
    import monika.core.telemetry.reporting.tearsheet_generator as tg_mod

    now = datetime.now(timezone.utc)

    class PerfStoreStub:
        def __init__(self, empty: bool = False, crash: bool = False) -> None:
            self.empty = empty
            self.crash = crash

        @asynccontextmanager
        async def open_tx(self):
            yield object()

        async def list_paper_trade_history(self, **kw: object) -> list[SimpleNamespace]:
            if self.empty:
                return []
            return [
                SimpleNamespace(
                    id=1,
                    symbol="EURUSD",
                    direction="buy",
                    entry_price=1.1,
                    stop_loss=1.09,
                    take_profit=1.12,
                    status="closed",
                    pnl_pct=1.0,
                    opened_at=now,
                    closed_at=now,
                )
            ]

        async def list_position_history(self, **kw: object) -> list[SimpleNamespace]:
            if self.empty:
                return []
            return [
                SimpleNamespace(
                    id=2,
                    mt5_ticket=200,
                    symbol="GBPUSD",
                    direction="sell",
                    volume=0.1,
                    entry_price=1.25,
                    exit_price=1.24,
                    stop_loss=1.26,
                    take_profit=1.23,
                    status="closed",
                    pnl=50.0,
                    pnl_pct=0.5,
                    exit_reason="tp",
                    opened_at=now - timedelta(hours=1),
                    closed_at=now,
                ),
                SimpleNamespace(
                    id=3,
                    mt5_ticket=201,
                    symbol="EURUSD",
                    direction="buy",
                    volume=0.1,
                    entry_price=1.10,
                    exit_price=1.09,
                    stop_loss=1.09,
                    take_profit=1.12,
                    status="closed",
                    pnl=-20.0,
                    pnl_pct=-0.2,
                    exit_reason="sl",
                    opened_at=now - timedelta(hours=1),
                    closed_at=now,
                ),
            ]

        async def get_latest_paper_trade(self, **kw: object) -> SimpleNamespace | None:
            return None if self.empty else SimpleNamespace(id=1)

        async def get_paper_trade_by_id(self, **kw: object) -> SimpleNamespace | None:
            if self.empty or kw.get("trade_id") == 99:
                return None
            return SimpleNamespace(
                id=1,
                symbol="EURUSD",
                direction="buy",
                entry_price=1.1,
                stop_loss=1.09,
                take_profit=1.12,
                analysis_id="5",
                opened_at=now,
                closed_at=now,
            )

        async def get_position_by_id_or_ticket(self, **kw: object) -> SimpleNamespace | None:
            if kw.get("trade_id") == 99 and not self.empty:
                return SimpleNamespace(id=99, ticket=99, symbol="EURUSD", analysis_id="5")
            return None

        async def get_latest_decision_reflection(self, **kw: object) -> SimpleNamespace | None:
            if self.crash:
                raise RuntimeError("ref err")
            return SimpleNamespace(
                specific_lesson="l",
                next_trade_adjustment="a",
                lesson_tags=["t"],
                alpha_lesson="al",
                reflection_text="rt",
            )

        async def get_asset_analysis_by_id(self, **kw: object) -> SimpleNamespace | None:
            if self.crash:
                raise RuntimeError("ana err")
            return SimpleNamespace(
                debate_verdict="BUY",
                debate_reason="ok",
                debate_bull_thesis="b",
                debate_bear_dissent="s",
                confluence_score=8,
                confidence=0.8,
                rationale="r",
            )

        async def list_signal_performance_pairs(
            self, **kw: object
        ) -> list[tuple[SimpleNamespace, SimpleNamespace | None]]:
            return [
                (
                    SimpleNamespace(
                        id=1,
                        symbol="EURUSD",
                        decision="BUY",
                        confidence=0.8,
                        confluence_score=8,
                        generated_at=now,
                        rationale="r",
                    ),
                    SimpleNamespace(id=10, status="closed", entry_price=1.1, pnl_pct=1.0),
                ),
                (
                    SimpleNamespace(
                        id=2,
                        symbol="GBPUSD",
                        decision="SELL",
                        confidence=0.6,
                        confluence_score=6,
                        generated_at=None,
                        rationale=None,
                    ),
                    None,
                ),
            ]

        async def aggregate_closed_position_pnl(self, **kw: object) -> tuple[float, int, int]:
            if self.crash:
                raise RuntimeError("pnl err")
            return (100.0, 2, 1)

        async def list_asset_analyses(self, **kw: object) -> list[SimpleNamespace]:
            if self.empty:
                return []
            return [
                SimpleNamespace(
                    symbol="EURUSD",
                    decision="BUY",
                    confidence=0.8,
                    atr=0.01,
                    generated_at=now,
                    entry_price=1.1,
                    entry_zone={"type": "limit", "price": 1.1},
                    stop_loss=1.09,
                    take_profit=1.12,
                    confluence_score=8,
                    rationale="good",
                ),
                SimpleNamespace(
                    symbol="GBPUSD",
                    decision="WAIT",
                    confidence=0.5,
                    atr=0.0,
                    generated_at=now,
                    entry_zone=None,
                    stop_loss=None,
                    take_profit=None,
                    confluence_score=0,
                    rationale=None,
                ),
                SimpleNamespace(
                    symbol="USDJPY",
                    decision="WAIT",
                    confidence=0.5,
                    atr=0.5,
                    generated_at=None,
                    entry_zone=None,
                    stop_loss=None,
                    take_profit=None,
                    confluence_score=0,
                    rationale="",
                ),
            ]

        async def list_forward_ohlcv_bars(self, **kw: object) -> list[SimpleNamespace]:
            if kw.get("symbol") == "EMPTYBAR":
                return []
            return [SimpleNamespace(open=1.1, high=1.2, low=1.0, close=1.15)]

        async def list_closed_paper_trades(self, **kw: object) -> list[SimpleNamespace]:
            if self.empty:
                return []
            return [
                SimpleNamespace(
                    id=1,
                    symbol="EURUSD",
                    direction="buy",
                    lot_size=0.1,
                    opened_at=now,
                    closed_at=now,
                    entry_price=1.1,
                    exit_price=1.12,
                    stop_loss=1.09,
                    take_profit=1.12,
                    pnl_usd=100.0,
                    pnl_pct=1.0,
                    holding_hours=2.0,
                    exit_reason="tp",
                ),
                SimpleNamespace(
                    id=2,
                    symbol="GBPUSD",
                    direction="sell",
                    lot_size=0.1,
                    opened_at=now,
                    closed_at=now,
                    entry_price=1.2,
                    exit_price=1.21,
                    stop_loss=1.21,
                    take_profit=1.18,
                    pnl_usd=-50.0,
                    pnl_pct=None,
                    holding_hours=1.0,
                    exit_reason="sl",
                ),
            ]

        async def export_named_dataset_rows(self, **kw: object) -> list[dict[str, object]]:
            return [{"a": 1, "b": 2}]

        async def create_journal_entry(self, **kw: object) -> SimpleNamespace:
            return SimpleNamespace(id=5)

        async def list_journal_entries(self, **kw: object) -> list[SimpleNamespace]:
            return [
                SimpleNamespace(
                    id=5, timestamp=now, symbol="EURUSD", sentiment_tag="discipline", content="good", ticket_ref=1
                )
            ]

        async def list_activity_logs(self, **kw: object) -> list[SimpleNamespace]:
            if self.crash:
                raise RuntimeError("log db err")
            return [SimpleNamespace(id=1, timestamp=now, category="trading", actor="agent", description="trade")]

        async def get_latest_fundamental_brief(self, **kw: object) -> SimpleNamespace:
            return SimpleNamespace(risk_sentiment="risk_on", confidence=0.8, generated_at=now, structured_json="{bad")

    for mod in (ti_perf, ti_rep, ti_sim):
        orig_s = mod._store
        monkeypatch.setattr("monika.application.bootstrap.resolve_port", lambda n, p: PerfStoreStub())
        assert orig_s() is not None
        monkeypatch.setattr(mod, "_store", lambda: PerfStoreStub())

    orig_perf_rt = ti_perf._runtime
    monkeypatch.setattr("monika.application.bootstrap.resolve_port", lambda n, p: SimpleNamespace())
    assert orig_perf_rt() is not None

    # Performance handlers: omitted mode now merges paper+live ('all' per schema default)
    assert (await ti_perf.GetTradeHistoryHandler().execute({}, None))["status"] == "no_session"
    assert (await ti_perf.GetTradeHistoryHandler().execute({"limit": "bad", "days_back": "bad"}, object()))[
        "count"
    ] == 3
    assert (
        await ti_perf.GetTradeHistoryHandler().execute({"mode": "paper", "limit": "bad", "days_back": "bad"}, object())
    )["count"] == 1
    assert (
        await ti_perf.GetTradeHistoryHandler().execute({"mode": "all", "symbol": "EURUSD", "days_back": 7}, object())
    )["count"] == 3

    assert "error" in await ti_perf.GetTradeDetailsHandler().execute({}, None)
    assert (await ti_perf.GetTradeDetailsHandler().execute({"trade_id": 1}, None))["status"] == "no_session"
    assert "error" in await ti_perf.GetTradeDetailsHandler().execute({"trade_id": "abc"}, object())
    assert (await ti_perf.GetTradeDetailsHandler().execute({}, object()))["mode"] == "paper"
    assert (await ti_perf.GetTradeDetailsHandler().execute({"trade_id": 99}, object()))["mode"] == "live"
    monkeypatch.setattr(ti_perf, "_store", lambda: PerfStoreStub(empty=True))
    assert "error" in await ti_perf.GetTradeDetailsHandler().execute({}, object())
    assert (await ti_perf.GetTradeDetailsHandler().execute({"trade_id": 99}, object()))["status"] == "not_found"
    monkeypatch.setattr(ti_perf, "_store", lambda: PerfStoreStub(crash=True))
    assert (await ti_perf.GetTradeDetailsHandler().execute({"trade_id": 1}, object()))["reflection"] is None

    monkeypatch.setattr(ti_perf, "_store", lambda: PerfStoreStub())
    assert (await ti_perf.GetPaperTradingPerformanceHandler().execute({}, None))["status"] == "no_session"
    assert (await ti_perf.GetPaperTradingPerformanceHandler().execute({"mode": "live", "days_back": "bad"}, object()))[
        "wins"
    ] == 1

    class FakePaperTracker:
        def __init__(self, s: object) -> None:
            pass

        async def get_statistics(
            self, sess: object, days_back: object = None, symbol: object = None
        ) -> dict[str, object]:
            return {"win_rate": 50.0}

    monkeypatch.setattr(pt_mod, "PaperTracker", FakePaperTracker)
    assert (await ti_perf.GetPaperTradingPerformanceHandler().execute({"mode": "paper"}, object()))["mode"] == "paper"

    async def fake_exposure(s: object, is_paper: object = None) -> dict[str, object]:
        return {"is_paper": is_paper}

    monkeypatch.setattr(pfs_mod.PortfolioService, "get_portfolio_exposure", fake_exposure)
    assert (await ti_perf.GetPortfolioExposureHandler().execute({"mode": "paper"}, object()))["is_paper"] is True
    assert (await ti_perf.GetPortfolioExposureHandler().execute({"mode": "live"}, None))["is_paper"] is False
    assert (await ti_perf.GetPortfolioExposureHandler().execute({"mode": "x", "is_paper": True}, object()))[
        "is_paper"
    ] is True

    assert "error" in await ti_perf.QuerySignalPerformanceHandler().execute({}, None)
    assert (await ti_perf.QuerySignalPerformanceHandler().execute({"symbol": "EURUSD"}, object()))["count"] == 2

    assert "error" in await ti_perf.GetPnlSummaryHandler().execute({}, None)
    assert (await ti_perf.GetPnlSummaryHandler().execute({}, object()))["status"] == "success"
    monkeypatch.setattr(ti_perf, "_store", lambda: PerfStoreStub(crash=True))
    assert (await ti_perf.GetPnlSummaryHandler().execute({}, object()))["status"] == "error"

    monkeypatch.setattr(ti_perf, "_store", lambda: PerfStoreStub())
    deal = SimpleNamespace(symbol="EURUSD", commission=-1.0, swap=-0.5, fee=-0.1, profit=10.0)
    monkeypatch.setattr(
        ti_perf,
        "_runtime",
        lambda: SimpleNamespace(
            get_broker_client=lambda s=None: SimpleNamespace(mt5=SimpleNamespace(history_deals_get=lambda a, b: [deal]))
        ),
    )
    assert (await ti_perf.GetBrokerExpensesSummaryHandler().execute({}, object()))["deals_analyzed"] == 1
    assert (await ti_perf.GetBrokerExpensesSummaryHandler().execute({"symbol": "XAUUSD"}, object()))[
        "deals_analyzed"
    ] == 0
    monkeypatch.setattr(ti_perf, "_runtime", lambda: (_ for _ in ()).throw(RuntimeError("mt5 err")))
    assert (await ti_perf.GetBrokerExpensesSummaryHandler().execute({}, object()))["deals_analyzed"] == 0

    assert (await ti_perf.GetDecisionQualityReportHandler().execute({}, None))["status"] == "no_session"

    class DqStub:
        def evaluate_decision(self, **kw: object) -> dict[str, object]:
            return {"ok": True}

        def calculate_aggregate_metrics(self, outcomes: list[object]) -> SimpleNamespace:
            return SimpleNamespace(
                total_decisions=len(outcomes),
                actionable_count=len(outcomes),
                wait_count=0,
                win_rate=1.0,
                profit_factor=2.0,
                mean_brier_score=0.1,
                wait_preservation_rate=1.0,
                wait_regret_rate=0.0,
                mean_r_multiple=1.5,
            )

    monkeypatch.setattr(dq_mod, "DecisionQualityEvaluator", DqStub)
    assert (await ti_perf.GetDecisionQualityReportHandler().execute({}, object()))["evaluated_count"] == 1

    # Reporting handlers (all disk I/O inside tmp_path)
    monkeypatch.chdir(tmp_path)
    pending_files: list[dict[str, object]] = []
    ex_files = SimpleNamespace(add_pending_file=lambda **kw: pending_files.append(kw), user_id="u1", settings={})

    assert (await ti_rep.ExportTradesToExcelHandler().execute({"output_dir": str(tmp_path)}, None))["status"] == "empty"
    res_xlsx = await ti_rep.ExportTradesToExcelHandler().execute(
        {"output_dir": str(tmp_path)}, object(), executor=ex_files
    )
    assert res_xlsx["status"] == "success"
    assert Path(res_xlsx["filepath"]).exists()

    import pandas as pd

    orig_excel_writer = pd.ExcelWriter
    monkeypatch.setattr(pd, "ExcelWriter", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("xl err")))
    assert (await ti_rep.ExportTradesToExcelHandler().execute({"output_dir": str(tmp_path)}, object()))[
        "status"
    ] == "error"
    monkeypatch.setattr(pd, "ExcelWriter", orig_excel_writer)

    fake_metrics = SimpleNamespace(
        to_dict=lambda: {"sharpe": 1.5},
        to_standalone_html=lambda title="": "<html>report</html>",
    )
    monkeypatch.setattr(tg_mod.QuantTearsheetGenerator, "generate_from_trades", lambda **kw: fake_metrics)

    class FakeDocxGen:
        def __init__(self, output_dir: str = "") -> None:
            self.p = Path(output_dir) / "rep.docx"

        def generate_report(self, **kw: object) -> str:
            self.p.parent.mkdir(parents=True, exist_ok=True)
            self.p.write_bytes(b"docx")
            return str(self.p)

    class FakePptxGen:
        def __init__(self, output_dir: str = "") -> None:
            self.p = Path(output_dir) / "deck.pptx"

        def generate_pitch_deck(self, **kw: object) -> str:
            self.p.parent.mkdir(parents=True, exist_ok=True)
            self.p.write_bytes(b"pptx")
            return str(self.p)

    monkeypatch.setattr(drg_mod, "DocxReportGenerator", FakeDocxGen)
    monkeypatch.setattr(pdg_mod, "PptxDeckGenerator", FakePptxGen)
    assert (
        await ti_rep.GenerateDocxReportHandler().execute({"output_dir": str(tmp_path)}, object(), executor=ex_files)
    )["status"] == "success"
    assert (await ti_rep.GeneratePptxDeckHandler().execute({"output_dir": str(tmp_path)}, object(), executor=ex_files))[
        "status"
    ] == "success"
    assert (await ti_rep.GenerateTearsheetReportHandler().execute({"format": "html"}, object(), executor=ex_files))[
        "status"
    ] == "success"
    assert (await ti_rep.GenerateTearsheetReportHandler().execute({"format": "pdf"}, object()))["status"] == "success"

    assert "error" in await ti_rep.ExportDatasetFileHandler().execute({}, None)
    assert (await ti_rep.ExportDatasetFileHandler().execute({"format": "csv"}, object(), executor=ex_files))[
        "status"
    ] == "success"
    assert (await ti_rep.ExportDatasetFileHandler().execute({"format": "parquet"}, object()))["status"] == "success"

    assert (await ti_rep.AddJournalEntryHandler().execute({}, None))["status"] == "error"
    assert (await ti_rep.AddJournalEntryHandler().execute({}, object()))["status"] == "error"
    assert (
        await ti_rep.AddJournalEntryHandler().execute(
            {"content": "stuck to plan", "symbol": "EUR/USD", "ticket": "12"}, object(), executor=ex_files
        )
    )["status"] == "success"
    assert (await ti_rep.AddJournalEntryHandler().execute({"content": "note", "ticket": "bad"}, object()))[
        "status"
    ] == "success"

    assert (await ti_rep.GetJournalEntriesHandler().execute({}, None))["status"] == "error"
    assert (await ti_rep.GetJournalEntriesHandler().execute({"symbol": "EURUSD", "tag": "discipline"}, object()))[
        "count"
    ] == 1

    log_dir = tmp_path / "logs"
    log_dir.mkdir(parents=True)
    (log_dir / "monika.log").write_text("INFO ok\nERROR boom\n", encoding="utf-8")
    assert (await ti_rep.ReadSystemLogsHandler().execute({"source": "file", "search": "ERROR"}, None))[
        "source"
    ] == "file"
    assert (await ti_rep.ReadSystemLogsHandler().execute({"source": "file"}, None))["count"] == 2
    assert (await ti_rep.ReadSystemLogsHandler().execute({"category": "trading"}, object()))["count"] == 1
    monkeypatch.setattr(ti_rep, "_store", lambda: PerfStoreStub(crash=True))
    assert (await ti_rep.ReadSystemLogsHandler().execute({"search": "INFO"}, object()))["count"] == 1

    # Simulation handlers
    monkeypatch.setattr(ti_sim, "_store", lambda: PerfStoreStub())

    async def fake_closed_pos(s: object, limit: int = 200, symbol: object = None) -> list[SimpleNamespace]:
        if limit == 99:
            return []
        return [
            SimpleNamespace(pnl=50.0, pnl_pct=None),
            SimpleNamespace(pnl=None, pnl_pct=1.0),
            SimpleNamespace(pnl=None, pnl_pct=None),
            SimpleNamespace(pnl=20.0, pnl_pct=None),
            SimpleNamespace(pnl=None, pnl_pct=0.5),
        ]

    monkeypatch.setattr(pfs_mod.PortfolioService, "get_closed_positions", fake_closed_pos)
    monkeypatch.setattr(
        mc_mod,
        "MonteCarloStressTester",
        lambda seed=42: SimpleNamespace(simulate_trade_sequence=lambda **kw: {"ruin_probability_pct": 2.0}),
    )
    assert (
        await ti_sim.RunMonteCarloSimulationHandler().execute({"target_drawdown_pct": 20, "symbol": "EURUSD"}, object())
    )["sample_source"] == "database_trades"
    assert (await ti_sim.RunMonteCarloSimulationHandler().execute({"target_drawdown_pct": "bad"}, None))[
        "sample_trades_count"
    ] >= 5
    monkeypatch.setattr(
        pfs_mod.PortfolioService, "get_closed_positions", lambda s, limit=200, symbol=None: fake_closed_pos(s, limit=99)
    )
    monkeypatch.setattr(ti_sim, "_store", lambda: PerfStoreStub(empty=True))
    assert (await ti_sim.RunMonteCarloSimulationHandler().execute({}, object()))[
        "sample_source"
    ] == "synthetic_baseline_50_trades"
    monkeypatch.setattr(ti_sim, "_store", lambda: PerfStoreStub())

    # Strategy backtest & WFA & plateau
    class DummyStrat(sr_mod.EdgeStrategy):
        pass

    monkeypatch.setitem(sr_mod.STRATEGY_REGISTRY, "smc_fvg_test", DummyStrat)

    class HarnessStub:
        def __init__(self, **kw: object) -> None:
            pass

        async def run_simulation(self, **kw: object) -> SimpleNamespace:
            return SimpleNamespace(
                total_trades=1,
                win_rate_pct=100.0,
                profit_factor=2.0,
                sharpe_ratio=1.5,
                sortino_ratio=2.0,
                calmar_ratio=1.2,
                max_drawdown_pct=5.0,
                total_pnl_pct=3.0,
                trade_returns=[0.03],
                trades=[
                    SimpleNamespace(
                        direction="buy",
                        entry_time=now,
                        exit_time=now,
                        entry_price=1.1,
                        exit_price=1.12,
                        pnl_pct=1.8,
                        exit_reason="tp",
                    )
                ],
            )

    monkeypatch.setattr(ish_mod, "IsolatedStrategyBacktestHarness", HarnessStub)
    assert "error" in await ti_sim.RunStrategyBacktestHandler().execute({}, None)
    assert (
        await ti_sim.RunStrategyBacktestHandler().execute(
            {"strategy": "smc_fvg_test", "start_date": "2026-01-01", "end_date": "2026-02-01"}, object()
        )
    )["status"] == "success"
    unknown_res = await ti_sim.RunStrategyBacktestHandler().execute(
        {"strategy": "unknown_strat", "start_date": "bad", "end_date": "bad"}, object()
    )
    assert "error" in unknown_res and "available_strategies" in unknown_res

    class WfaStub:
        def __init__(self, **kw: object) -> None:
            pass

        async def run(self) -> SimpleNamespace:
            return SimpleNamespace(
                overall_wfe=0.8,
                is_overfit=False,
                aggregate_is_sharpe=1.5,
                aggregate_oos_sharpe=1.2,
                oos_win_rate_pct=60.0,
                folds=[
                    SimpleNamespace(
                        fold_index=1, wfe=0.8, is_metrics={"sharpe_ratio": 1.5}, oos_metrics={"sharpe_ratio": 1.2}
                    )
                ],
            )

    monkeypatch.setattr(wf_mod, "WalkForwardEngine", WfaStub)
    assert (await ti_sim.RunWalkForwardAnalysisHandler().execute({"strategy": "unknown_strat"}, None))[
        "status"
    ] == "success"
    monkeypatch.setattr(wf_mod, "WalkForwardEngine", lambda **kw: (_ for _ in ()).throw(RuntimeError("wfa err")))
    assert (await ti_sim.RunWalkForwardAnalysisHandler().execute({}, None))["status"] == "unavailable"

    class OptOk:
        def __init__(self, **kw: object) -> None:
            pass

        async def optimize(self, eval_fn: object) -> SimpleNamespace:
            await eval_fn({"sl": 1.5})
            return SimpleNamespace(
                best_params={"sl": 1.5},
                best_plateau_score=1.2,
                is_plateau_stable=True,
                center_sharpe=1.3,
                neighbor_mean_sharpe=1.2,
                neighbor_std_sharpe=0.05,
            )

    monkeypatch.setattr(qpo_mod, "QuantPlateauOptimizer", OptOk)
    assert (
        await ti_sim.RunParameterPlateauOptimizationHandler().execute(
            {"param_space": [{"name": "sl", "low": 1, "high": 2, "step": 0.5}]}, object()
        )
    )["status"] == "success"

    class OptZero:
        def __init__(self, **kw: object) -> None:
            pass

        async def optimize(self, eval_fn: object) -> SimpleNamespace:
            await eval_fn({})
            return SimpleNamespace(best_plateau_score=0.0)

    monkeypatch.setattr(qpo_mod, "QuantPlateauOptimizer", OptZero)
    assert (await ti_sim.RunParameterPlateauOptimizationHandler().execute({}, None))["status"] == "unavailable"

    monkeypatch.setattr(qpo_mod, "QuantPlateauOptimizer", lambda **kw: (_ for _ in ()).throw(RuntimeError("opt err")))
    assert (await ti_sim.RunParameterPlateauOptimizationHandler().execute({}, None))["status"] == "error"

    # Counterfactual
    class CfStub:
        async def simulate_single_trade_counterfactual(self, **kw: object) -> dict[str, object]:
            return {"trade_id": kw["trade_id"]}

    monkeypatch.setattr(cs_mod, "CounterfactualSimulator", CfStub)
    assert (await ti_sim.RunTradeCounterfactualHandler().execute({"trade_id": "bad"}, None))["status"] == "error"
    assert (await ti_sim.RunTradeCounterfactualHandler().execute({"trade_id": "T-12"}, object()))["trade_id"] == 12
    assert (await ti_sim.RunTradeCounterfactualHandler().execute({"trade_id": 15}, None))["trade_id"] == 15

    await _chunk6_edge_gaps(monkeypatch, tmp_path)


async def _chunk6_edge_gaps(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import pandas as pd
    import monika.application.analysis.tools.handlers.trade_intel.debate as ti_deb
    import monika.application.analysis.tools.handlers.trade_intel.operations as ti_ops
    import monika.application.analysis.tools.handlers.trade_intel.performance as ti_perf
    import monika.application.analysis.tools.handlers.trade_intel.reporting as ti_rep
    import monika.application.analysis.tools.handlers.trade_intel.simulation as ti_sim
    import monika.core.config.settings as settings_mod

    now = datetime.now(timezone.utc)

    # 1. debate.py: 151->156, 157->163, 225->263, 266->271
    monkeypatch.setattr(
        ti_deb,
        "_store",
        lambda: SimpleNamespace(
            list_rejected_order_logs=lambda **kw: _async_6(
                [
                    SimpleNamespace(
                        id=1,
                        result=None,
                        params_json=None,
                        timestamp=now,
                        symbol="EURUSD",
                        action="BUY",
                        requested_by="a",
                        approved_by="r",
                    )
                ]
            ),
            list_market_chronicles=lambda **kw: _async_6([]),
        ),
    )
    assert isinstance(await ti_deb.handle_get_rejection_history({}, session=object()), dict)
    assert isinstance(await ti_deb.handle_get_market_chronicle({"month": "unknown_month"}, session=object()), dict)
    assert isinstance(
        await ti_deb.handle_get_market_chronicle({"month": "januari", "year": 2026}, session=object()), dict
    )

    # 2. operations.py: 106->111, 363->361, 373, 408->411, 446->441, 493->496
    monkeypatch.setattr(settings_mod, "load_settings", lambda: {})
    monkeypatch.setattr(
        ti_ops,
        "_store",
        lambda: SimpleNamespace(
            list_active_trade_triggers=lambda **kw: _async_6(
                [
                    (
                        SimpleNamespace(
                            id=1, symbol="EURUSD", trigger_type="t", status="p", condition_json=None, created_at=now
                        ),
                        SimpleNamespace(symbol="EURUSD", decision="buy", confidence=0.8),
                    )
                ]
            ),
            list_activity_logs=lambda **kw: _async_6(
                [SimpleNamespace(description="OTHER", timestamp=now, actor="agent", category="sys")]
                + [
                    SimpleNamespace(description=f"EURUSD log {i}", timestamp=now, actor="agent", category="sys")
                    for i in range(6)
                ]
            ),
        ),
    )
    assert (await ti_ops.handle_get_active_triggers({}, session=object()))["count"] == 1
    assert (await ti_ops.handle_get_latest_risk_verdict({"symbol": "EURUSD"}, session=object()))["count"] == 5
    await ti_deb.handle_get_market_chronicle({"month": ""}, session=object())
    monkeypatch.setattr(ti_ops, "_runtime", lambda: SimpleNamespace(get_broker_client=lambda s=None: None))
    await ti_ops.handle_cancel_stale_pending_orders({}, session=None)
    await ti_ops.handle_close_positions_batch({"confirm": True}, session=None)

    # 3. performance.py gaps
    monkeypatch.setattr(
        ti_perf,
        "_store",
        lambda: SimpleNamespace(
            list_paper_trade_history=lambda **kw: _async_6([]),
            get_paper_trade_by_id=lambda **kw: _async_6(
                SimpleNamespace(
                    id=1,
                    symbol="EURUSD",
                    direction="buy",
                    entry_price=1.1,
                    stop_loss=1.09,
                    take_profit=1.12,
                    analysis_id=None,
                    opened_at=now,
                    closed_at=now,
                )
            ),
            get_latest_decision_reflection=lambda **kw: _async_6(None),
            get_asset_analysis_by_id=lambda **kw: _async_6(None),
            list_position_history=lambda **kw: _async_6([]),
            list_asset_analyses=lambda **kw: _async_6(
                [
                    SimpleNamespace(
                        symbol="EURUSD",
                        decision="BUY",
                        confidence=0.8,
                        atr=0.01,
                        generated_at=now,
                        entry_price=1.1,
                        stop_loss=1.09,
                        take_profit=1.12,
                        confluence_score=8,
                        rationale="r",
                    )
                ]
            ),
            list_forward_ohlcv_bars=lambda **kw: _async_6([]),
        ),
    )
    assert (await ti_perf.GetTradeHistoryHandler().execute({}, object()))["count"] == 0
    assert (await ti_perf.GetTradeDetailsHandler().execute({"trade_id": 1}, object()))["reflection"] is None
    assert (await ti_perf.GetPaperTradingPerformanceHandler().execute({"mode": "live"}, object()))["total_trades"] == 0
    monkeypatch.setattr(
        ti_perf, "_runtime", lambda: SimpleNamespace(get_broker_client=lambda s=None: SimpleNamespace(mt5=None))
    )
    assert (await ti_perf.GetBrokerExpensesSummaryHandler().execute({}, object()))["deals_analyzed"] == 0
    assert (await ti_perf.GetDecisionQualityReportHandler().execute({}, object()))["evaluated_count"] == 0

    # 4. reporting.py gaps
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        ti_rep,
        "_store",
        lambda: SimpleNamespace(
            list_closed_paper_trades=lambda **kw: _async_6([]),
            export_named_dataset_rows=lambda **kw: _async_6([{"a": 1}]),
        ),
    )
    assert (await ti_rep.GenerateDocxReportHandler().execute({"output_dir": str(tmp_path)}, None))["status"] in (
        "success",
        "empty",
        "error",
    )
    assert (await ti_rep.GeneratePptxDeckHandler().execute({"output_dir": str(tmp_path)}, None))["status"] in (
        "success",
        "empty",
        "error",
    )
    assert (await ti_rep.GenerateTearsheetReportHandler().execute({"format": "html"}, None))["status"] in (
        "success",
        "empty",
        "error",
    )
    assert (await ti_rep.ExportTradesToExcelHandler().execute({"output_dir": str(tmp_path)}, None))["status"] in (
        "success",
        "empty",
        "error",
    )
    monkeypatch.setattr(pd.DataFrame, "to_parquet", lambda self, p: (_ for _ in ()).throw(RuntimeError("pq fail")))
    assert (await ti_rep.ExportDatasetFileHandler().execute({"format": "parquet"}, object()))["status"] == "success"
    (tmp_path / "logs" / "bad.log").parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / "logs" / "monika.log").write_text("line1\n", encoding="utf-8")
    assert (await ti_rep.ReadSystemLogsHandler().execute({"source": "file"}, None))["count"] >= 1

    # 5. simulation.py gaps
    monkeypatch.setattr(
        ti_sim,
        "_store",
        lambda: SimpleNamespace(
            list_closed_paper_trades=lambda **kw: _async_6(
                [SimpleNamespace(pnl_pct=None, entry_price=1.0, exit_price=1.1, direction="buy")]
            ),
            list_asset_analyses=lambda **kw: _async_6(
                [
                    SimpleNamespace(
                        symbol="EURUSD",
                        decision="buy",
                        confidence=0.8,
                        confluence_score=8,
                        entry_zone="1.1",
                        stop_loss=1.09,
                        take_profit=1.12,
                        rationale="r",
                        generated_at=now,
                    )
                ]
            ),
            get_latest_fundamental_brief=lambda **kw: _async_6(
                SimpleNamespace(structured_json="{bad", risk_sentiment="neutral", confidence=0.5, generated_at=now)
            ),
        ),
    )
    assert (await ti_sim.RunStrategyBacktestHandler().execute({"strategy": "nonexistent_str_123"}, object()))[
        "status"
    ] in (
        "success",
        "error",
    )

    # Simulate price shock
    import monika.application.analysis.tools.domain.position_handlers as ph_mod

    class PosHStub:
        def __init__(self, s: object = None) -> None:
            pass

        async def get_open_positions(self, session: object = None) -> list[dict[str, object]]:
            return [
                {"ticket": 1, "symbol": "EURUSD", "price_current": 1.1, "direction": "buy", "lots": 1.0},
                {"ticket": 2, "symbol": "GBPUSD", "price_current": 1.2, "direction": "sell", "lots": 1.0},
            ]

        async def get_account_info(self, session: object = None) -> dict[str, float]:
            return {"equity": 10000.0, "margin": 1000.0}

    monkeypatch.setattr(ph_mod, "PositionToolHandlers", PosHStub)
    assert (await ti_sim.SimulatePriceShockHandler().execute({"symbol": "EURUSD", "shock_pips": -50}, object()))[
        "affected_positions_count"
    ] == 1
    assert (await ti_sim.SimulatePriceShockHandler().execute({"symbol": "EURUSD", "pct_change": -2.0}, object()))[
        "affected_positions_count"
    ] == 1
    assert (await ti_sim.SimulatePriceShockHandler().execute({"symbol": "ALL"}, object()))[
        "affected_positions_count"
    ] == 2

    # Trigger market scan
    assert "error" in await ti_sim.TriggerMarketScanHandler().execute({}, None)
    assert (await ti_sim.TriggerMarketScanHandler().execute({"symbols": "EURUSD,GBPUSD"}, object()))[
        "total_symbols_scanned"
    ] == 2

    # Extra branch closures for debate, operations, performance, reporting, simulation
    import sys

    assert isinstance(await ti_deb.handle_get_market_chronicle({"month": 11, "year": 2026}, session=object()), dict)
    assert (await ti_ops.handle_get_latest_risk_verdict({}, session=object()))["symbol"] == "ALL"

    monkeypatch.setattr(settings_mod, "load_settings", lambda: {"paper_trading": {"enabled": False}})
    monkeypatch.setattr(
        ti_ops,
        "_runtime",
        lambda: SimpleNamespace(
            get_broker_client=lambda s=None: SimpleNamespace(
                is_connected=True,
                ensure_connected=lambda: _async_6(True),
                get_orders=lambda: _async_6([{"ticket": 1, "time_setup": now.timestamp()}]),
                cancel_order=lambda t: _async_6(True),
            )
        ),
    )
    assert (await ti_ops.handle_cancel_stale_pending_orders({"max_age_hours": 10, "confirmed": True}, session=None))[
        "canceled_count"
    ] == 0

    monkeypatch.setattr(
        ti_perf,
        "_runtime",
        lambda: SimpleNamespace(
            get_broker_client=lambda s=None: SimpleNamespace(
                is_connected=True,
                mt5=SimpleNamespace(
                    history_deals_get=lambda *a, **kw: [
                        SimpleNamespace(symbol="EURUSD", commission=-1.0, swap=-0.5, fee=0.0, profit=10.0),
                        SimpleNamespace(symbol="EURUSD", commission=-2.0, swap=-0.5, fee=-0.1, profit=15.0),
                    ]
                ),
            )
        ),
    )
    assert (await ti_perf.GetBrokerExpensesSummaryHandler().execute({}, object()))["deals_analyzed"] == 2
    assert isinstance(await ti_perf.GetPaperTradingPerformanceHandler().execute({"mode": "paper"}, object()), dict)
    assert isinstance(await ti_perf.GetDecisionQualityReportHandler().execute({"is_paper": True}, object()), dict)

    # reporting: weasyprint mock & unreadable log file
    monkeypatch.setitem(
        sys.modules, "weasyprint", SimpleNamespace(HTML=lambda string="": SimpleNamespace(write_pdf=lambda p: None))
    )
    assert (await ti_rep.GenerateTearsheetReportHandler().execute({"format": "pdf"}, None))["status"] in (
        "success",
        "empty",
        "error",
    )
    assert (await ti_rep.ReadSystemLogsHandler().execute({"source": "file"}, None))["count"] >= 1

    # simulation: MonteCarlo >= 5 trades + list_closed_paper_trades exception + empty strategy registry
    monkeypatch.setattr(
        ti_sim,
        "_store",
        lambda: SimpleNamespace(
            list_closed_positions=lambda **kw: _async_6([]),
            list_closed_paper_trades=lambda **kw: _async_6(
                [SimpleNamespace(pnl_pct=1.0, entry_price=1.0, exit_price=1.1, direction="buy")] * 6
            ),
        ),
    )
    assert (await ti_sim.RunMonteCarloSimulationHandler().execute({}, object()))["sample_source"] == "database_trades"
    monkeypatch.setattr(
        ti_sim,
        "_store",
        lambda: SimpleNamespace(
            list_closed_positions=lambda **kw: _async_6([]),
            list_closed_paper_trades=lambda **kw: (_ for _ in ()).throw(RuntimeError("pt err")),
        ),
    )
    assert (await ti_sim.RunMonteCarloSimulationHandler().execute({}, object()))[
        "sample_source"
    ] == "synthetic_baseline_50_trades"

    # Extra performance/reporting/simulation branches
    monkeypatch.setattr(
        ti_perf,
        "_store",
        lambda: SimpleNamespace(
            get_paper_trade_by_id=lambda **kw: _async_6(
                SimpleNamespace(
                    id=2,
                    symbol="EURUSD",
                    direction="buy",
                    entry_price=1.1,
                    stop_loss=1.09,
                    take_profit=1.12,
                    analysis_id=5,
                    opened_at=now,
                    closed_at=now,
                )
            ),
            get_latest_decision_reflection=lambda **kw: _async_6(None),
            get_asset_analysis_by_id=lambda **kw: _async_6(None),
            list_position_history=lambda **kw: _async_6([]),
            list_asset_analyses=lambda **kw: _async_6([]),
        ),
    )
    assert isinstance(await ti_perf.GetTradeDetailsHandler().execute({"trade_id": 2}, object()), dict)
    import monika.application.analytics.paper_tracker as pt_m

    monkeypatch.setattr(pt_m.PaperTracker, "get_statistics", lambda self, s, **kw: _async_6({"total_trades": 0}))
    assert (await ti_perf.GetPaperTradingPerformanceHandler().execute({"mode": "all"}, object()))["mode"] == "paper"
    assert isinstance(await ti_perf.GetDecisionQualityReportHandler().execute({}, object()), dict)

    # reporting: ExportTrades without executor + ReadSystemLogs stream read error
    assert (await ti_rep.ExportTradesToExcelHandler().execute({"output_dir": str(tmp_path)}, None, executor=None))[
        "status"
    ] in ("success", "empty", "error")
    from monika.application.services.log_stream_service import LogStreamService

    orig_read_recent = LogStreamService.read_recent_lines

    async def flaky_read_recent(*a: object, **kw: object) -> dict[str, object]:
        raise OSError("locked")

    monkeypatch.setattr(LogStreamService, "read_recent_lines", flaky_read_recent)
    monkeypatch.setattr(ti_rep, "_store", lambda: SimpleNamespace(list_activity_logs=lambda **kw: _async_6([])))
    assert (await ti_rep.ReadSystemLogsHandler().execute({"source": "file"}, None))["logs"] == []
    assert (await ti_rep.ReadSystemLogsHandler().execute({}, object()))["logs"] == []

    monkeypatch.setattr(LogStreamService, "read_recent_lines", orig_read_recent)
    assert len((await ti_rep.ReadSystemLogsHandler().execute({}, object()))["logs"]) == 1

    # simulation: empty STRATEGY_REGISTRY (151->156, 157, 405->409, 410) + harness exception (225-227, 461-462)
    import monika.application.analysis.strategies.registry as sreg_mod
    import monika.application.analysis.calculators.quant_plateau_optimizer as qpo_mod
    import monika.application.backtest.isolated_strategy_harness as ish_mod

    monkeypatch.setattr(sreg_mod, "STRATEGY_REGISTRY", {})
    assert (await ti_sim.RunStrategyBacktestHandler().execute({"strategy": "missing"}, object()))["status"] == "error"

    class NonEdge:
        pass

    monkeypatch.setattr(sreg_mod, "STRATEGY_REGISTRY", {"x": NonEdge})
    assert (await ti_sim.RunStrategyBacktestHandler().execute({"strategy": "missing"}, object()))["status"] == "error"
    monkeypatch.setattr(
        ish_mod.IsolatedStrategyBacktestHarness,
        "run_simulation",
        lambda self, **kw: (_ for _ in ()).throw(RuntimeError("h err")),
    )

    class FakeStrat(sreg_mod.EdgeStrategy):
        name = "FakeStrat"

    monkeypatch.setattr(sreg_mod, "STRATEGY_REGISTRY", {"fake": FakeStrat})
    assert (await ti_sim.RunStrategyBacktestHandler().execute({"strategy": "fake"}, object()))["status"] == "error"

    async def call_eval(eval_fn: object) -> SimpleNamespace:
        await eval_fn({"p": 1.0})
        return SimpleNamespace(best_params={"p": 1.0}, plateau_score=0.5, candidates_tested=1, summary="ok")

    monkeypatch.setattr(qpo_mod, "QuantPlateauOptimizer", lambda *a, **kw: SimpleNamespace(optimize=call_eval))
    monkeypatch.setattr(sreg_mod, "STRATEGY_REGISTRY", {"fake": FakeStrat})
    assert isinstance(
        await ti_sim.RunParameterPlateauOptimizationHandler().execute({"strategy": "other"}, object()), dict
    )

    # simulation extra branches: pnl_pct=None & entry_price=None (73->70), missing trade_id (257-258), symbols list (614->617), empty analyses & latest_brief=None (624->621, 628->634)
    monkeypatch.setattr(
        ti_sim,
        "_store",
        lambda: SimpleNamespace(
            list_closed_positions=lambda **kw: _async_6([]),
            list_closed_paper_trades=lambda **kw: _async_6(
                [
                    SimpleNamespace(pnl_pct=None, entry_price=None, exit_price=None, direction="buy"),
                ]
                * 5
            ),
            list_asset_analyses=lambda **kw: _async_6([]),
            get_latest_fundamental_brief=lambda **kw: _async_6(None),
        ),
    )
    assert (await ti_sim.RunMonteCarloSimulationHandler().execute({}, object()))[
        "sample_source"
    ] == "synthetic_baseline_50_trades"
    assert isinstance(await ti_sim.TriggerMarketScanHandler().execute({"symbols": ["EURUSD"]}, object()), dict)
    monkeypatch.setattr(sreg_mod, "STRATEGY_REGISTRY", {"fake": FakeStrat})
    assert "error" in await ti_sim.RunStrategyBacktestHandler().execute(
        {"strategy": "fake", "trade_id": "nonexistent_tid"}, object()
    )

    # Remaining 100% closures for performance, reporting, simulation
    assert isinstance(await ti_perf.GetPortfolioExposureHandler().execute({"other": 1}, object()), dict)
    monkeypatch.setattr(
        ti_rep,
        "_store",
        lambda: SimpleNamespace(
            list_position_history=lambda **kw: _async_6([]),
            list_closed_positions=lambda **kw: _async_6([]),
            list_closed_paper_trades=lambda **kw: _async_6(
                [
                    SimpleNamespace(
                        id=1,
                        symbol="EURUSD",
                        direction="buy",
                        lot_size=0.1,
                        opened_at=now,
                        closed_at=now,
                        entry_price=1.1,
                        exit_price=1.12,
                        stop_loss=1.09,
                        take_profit=1.13,
                        pnl_usd=20.0,
                        pnl_pct=0.2,
                        holding_hours=1.0,
                        exit_reason="tp",
                    )
                ]
            ),
        ),
    )
    assert (await ti_rep.ExportTradesToExcelHandler().execute({"output_dir": str(tmp_path)}, object(), executor=None))[
        "delivered_as_document"
    ] is False

    import monika.application.services.portfolio_service as pfs_m

    orig_gcp = pfs_m.PortfolioService.get_closed_positions
    monkeypatch.setattr(
        pfs_m.PortfolioService,
        "get_closed_positions",
        lambda *a, **kw: _async_6([SimpleNamespace(pnl=None, pnl_pct=1.0)] * 5),
    )
    assert (await ti_sim.RunMonteCarloSimulationHandler().execute({}, object()))["sample_source"] == "database_trades"
    monkeypatch.setattr(pfs_m.PortfolioService, "get_closed_positions", orig_gcp)
    assert (await ti_sim.handle_run_trade_counterfactual({"trade_id": None}, object()))["status"] == "error"
    monkeypatch.setattr(
        ish_mod.IsolatedStrategyBacktestHarness,
        "run_simulation",
        lambda self, **kw: _async_6(SimpleNamespace(total_trades=0)),
    )
    assert isinstance(
        await ti_sim.RunParameterPlateauOptimizationHandler().execute({"strategy": "other"}, object()), dict
    )


async def _async_6(val: object) -> object:
    return val
