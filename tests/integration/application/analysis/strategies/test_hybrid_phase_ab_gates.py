"""Regression tests for Commit 2: Phase A (Evidence/Degridlock) & Phase B (Slot SSoT/Confluence/Hedging)."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import monika.core.primitives.clock as clock
from monika.application.analysis.strategies.base_strategy import EdgeSignal, StrategyTier
from monika.application.analysis.strategies.decay_monitor import (
    StrategyDecayMonitor,
    get_strategy_decay_monitor,
)
from monika.application.analysis.strategies.evidence_store import (
    RegimeEvidence,
    StrategyEvidence,
    StrategyEvidenceStore,
)
from monika.application.analysis.strategies.registry import StrategyRegistry
from monika.application.bootstrap import ensure_risk_ports_registered
from monika.application.execution.service.base import find_open_symbol_conflict
from monika.core.risk.quant_scorecard import AI_DISCRETIONARY_SLOT
from monika.domain.entities.order_status import OrderStatus
from monika.domain.risk.risk_gate import RiskGate
from monika.infrastructure.database.models import (
    AssetAnalysis,
    Order,
    Position,
    TechnicalIndicator,
)
from tests.conftest import create_mock_async_session


@pytest.fixture(autouse=True)
def _reset_singletons():
    StrategyRegistry.invalidate_tier_cache()
    StrategyDecayMonitor.reset()
    yield
    StrategyRegistry.invalidate_tier_cache()
    StrategyDecayMonitor.reset()


def test_evidence_store_multi_wildcard_strict_symbol_and_unconditional_metrics(tmp_path):
    store = StrategyEvidenceStore(file_path=tmp_path / "ev.json")
    store._store.clear()
    for ev_item in (
        StrategyEvidence(
            strategy_id="multi_ok",
            symbol="MULTI(2)",
            timeframe="H1",
            data_window_end="2026-11-17",
            gross_return=0.25,
            total_trades=40,
            avg_position_size=1.0,
            max_concurrent_positions=1,
            breakeven_bps=12.0,
            regime_breakdown={
                "ALL": RegimeEvidence(
                    regime="ALL",
                    sharpe_ratio=1.5,
                    win_rate=0.58,
                    profit_factor=1.45,
                    trade_count=40,
                    max_drawdown_pct=4.0,
                    t_statistic=2.2,
                    is_reliable=True,
                )
            },
        ),
        StrategyEvidence(
            strategy_id="wildcard_unreliable",
            symbol="*",
            timeframe="H1",
            data_window_end="2026-11-17",
            gross_return=0.10,
            total_trades=12,
            avg_position_size=1.0,
            max_concurrent_positions=1,
            breakeven_bps=10.0,
            regime_breakdown={
                "ALL": RegimeEvidence(
                    regime="ALL",
                    sharpe_ratio=0.9,
                    win_rate=0.50,
                    profit_factor=1.10,
                    trade_count=12,
                    max_drawdown_pct=5.0,
                    t_statistic=1.1,
                    is_reliable=False,
                )
            },
        ),
        StrategyEvidence(
            strategy_id="xau_only",
            symbol="XAUUSD",
            timeframe="H1",
            data_window_end="2026-11-17",
            gross_return=0.45,
            total_trades=60,
            avg_position_size=1.0,
            max_concurrent_positions=1,
            breakeven_bps=15.0,
            regime_breakdown={
                "ALL": RegimeEvidence(
                    regime="ALL",
                    sharpe_ratio=1.8,
                    win_rate=0.55,
                    profit_factor=1.50,
                    trade_count=60,
                    max_drawdown_pct=6.0,
                    t_statistic=2.5,
                    is_reliable=True,
                )
            },
        ),
    ):
        store._index_evidence(ev_item)

    assert store.is_strategy_eligible_to_trade("multi_ok", symbol="EURUSD")[0] is True
    assert store.is_strategy_eligible_to_trade("multi_ok", symbol="GBPUSD")[0] is True

    ok_wild, reason_wild = store.is_strategy_eligible_to_trade("wildcard_unreliable", symbol="EURUSD")
    assert ok_wild is False
    assert "unreliable" in reason_wild

    assert store.is_strategy_eligible_to_trade("xau_only", symbol="XAUUSD")[0] is True
    ok_sym, reason_sym = store.is_strategy_eligible_to_trade("xau_only", symbol="EURUSD")
    assert ok_sym is False
    assert "not EURUSD" in reason_sym


def test_decay_monitor_is_tradeable_does_not_downgrade_cold_start_validated_tier():
    mon = get_strategy_decay_monitor()
    assert mon.is_tradeable("asia_brk_metals") is True
    assert mon.is_monitored("asia_brk_metals") is False
    assert StrategyRegistry.get_tier("asia_brk_metals", symbol="XAUUSD") == StrategyTier.VALIDATED


@pytest.mark.asyncio
async def test_quant_arbitration_drops_toxic_and_unvalidated_and_unblocks_validated_core(db_session):
    from monika.application.graph.nodes.risk.quant_arbitration import run_quant_arbitration

    @asynccontextmanager
    async def _sess_ctx():
        yield db_session

    mock_sched = MagicMock()
    mock_sched.settings = {"trading": {"decision_mode": "hybrid"}}

    actionable = [
        (
            "EURUSD",
            {
                "symbol": "EURUSD",
                "decision": "buy",
                "confidence": 0.78,
                "entry_price": 1.09,
                "stop_loss": 1.085,
                "take_profit": 1.10,
                "decision_source": "llm_stage2",
                "source_strategy_id": AI_DISCRETIONARY_SLOT,
                "success": True,
            },
        )
    ]
    asset_analyses = {
        "EURUSD": actionable[0][1],
        "XAUUSD": {
            "symbol": "XAUUSD",
            "decision": "wait",
            "confidence": 0.50,
            "success": True,
        },
    }
    state = {"brief_id": 7, "asset_analyses": dict(asset_analyses)}

    toxic_sig = EdgeSignal(
        strategy_id="liquidity_sweep",
        symbol="EURUSD",
        direction="buy",
        valid=True,
        confidence=0.92,
        entry_price=1.09,
        stop_loss=1.085,
        take_profit=1.10,
    )
    unval_sig = EdgeSignal(
        strategy_id="tsm_momentum",
        symbol="EURUSD",
        direction="buy",
        valid=True,
        confidence=0.90,
        entry_price=1.09,
        stop_loss=1.085,
        take_profit=1.10,
    )
    valid_gold_sig = EdgeSignal(
        strategy_id="asia_brk_metals",
        symbol="XAUUSD",
        direction="buy",
        valid=True,
        confidence=0.82,
        entry_price=2650.0,
        stop_loss=2635.0,
        take_profit=2680.0,
        meta={"macro_gate_exempt": True, "pretrade_profile": "metals_m15_brk"},
    )

    # Even after 1 closed paper trade (<15 MIN_INCUBATION_TRADES), validated orthogonal core stays tradeable
    mon = get_strategy_decay_monitor()
    mon.record_trade_outcome("asia_brk_metals", win=True, is_paper=True, profit=1.5)
    assert mon.is_monitored("asia_brk_metals") is True
    assert mon.is_live_ready("asia_brk_metals") is False

    async def _eval_all(session, symbol, settings, current_regime=None):
        if symbol == "EURUSD":
            return [toxic_sig, unval_sig]
        if symbol == "XAUUSD":
            return [valid_gold_sig]
        return []

    with (
        patch("monika.infrastructure.database.db.get_session", _sess_ctx),
        patch("monika.application.analysis.strategies.registry.StrategyRegistry.evaluate_all", _eval_all),
        patch(
            "monika.infrastructure.ml.timesfm_engine.TimesFMEngine.get_latest_forecast",
            AsyncMock(return_value={"quantile_skew": 0.0}),
        ),
        patch(
            "monika.application.analysis.calculators.technical_regime_calculator.classify_market_regime",
            AsyncMock(return_value={"regime": "TRENDING"}),
        ),
    ):
        filtered, _ = await run_quant_arbitration(
            scheduler=mock_sched,
            actionable=actionable,
            asset_analyses=asset_analyses,
            state=state,
        )

    by_sym = dict(filtered)
    # EURUSD keeps AI source — never overwritten to concordant with liquidity_sweep or tsm_momentum
    assert by_sym["EURUSD"]["decision_source"] == "llm_stage2"
    assert by_sym["EURUSD"]["source_strategy_id"] == AI_DISCRETIONARY_SLOT

    # XAUUSD cold-start/incubating-trade#1 validated core promoted even on LLM WAIT & neutral TimesFM skew=0.0
    assert by_sym["XAUUSD"]["decision"] == "buy"
    assert by_sym["XAUUSD"]["decision_source"] == "quant_asia_brk_metals"
    assert by_sym["XAUUSD"]["source_strategy_id"] == "asia_brk_metals"


@pytest.mark.asyncio
async def test_signal_arbitrator_brier_excludes_ai_confluence():
    from monika.application.analysis.arbitration.signal_arbitrator import compute_empirical_arbitrator_weights

    # 10 losing AI rows where source_strategy_id="ai_confluence" must NEVER poison Quant Brier weights.
    ai_rows = [
        (
            SimpleNamespace(
                symbol="XAUUSD",
                exit_reason="sl_hit",
                pnl_pct=-1.0,
                decision_source="llm_stage2",
                confidence=0.95,
            ),
            SimpleNamespace(
                source_strategy_id=AI_DISCRETIONARY_SLOT,
                confidence=0.50,
                strategy_confidence=0.95,
            ),
        )
        for _ in range(10)
    ]
    mock_session = create_mock_async_session()
    mock_res = MagicMock()
    mock_res.all.return_value = ai_rows
    mock_session.execute = AsyncMock(return_value=mock_res)

    w_q, w_l = await compute_empirical_arbitrator_weights(mock_session, symbol="XAUUSD")
    # LLM Brier=0.25 * 0.88 streak = 0.66, while unpoisoned Quant stays at neutral 0.75 -> w_q > 0.50 (never crushed to 0.20)
    assert w_q > 0.50
    assert w_l < 0.50


@pytest.mark.asyncio
async def test_stage2_submission_canonicalizes_actionable_ai_and_passes_evidence_gate(db_session):
    from monika.application.analysis.tools.tool_executor import ToolExecutor

    now = clock.now()
    db_session.add(
        TechnicalIndicator(
            symbol="XAUUSD",
            timeframe="H4",
            indicator_name="ATR_14",
            value_json="15.0",
            timestamp=now,
        )
    )
    await db_session.commit()

    tool = ToolExecutor(
        session=db_session,
        settings={
            "trading": {
                "auto_execute_min_confluence": 10,
                "edge_strategy": {"macro_bias": {"enabled": False}},
                "risk": {"min_rr_ratio": 1.3, "intraday_range_strategy_enabled": False},
            }
        },
        symbol="XAUUSD",
    )
    tool.called_tools.update(["get_price_history", "get_technical_indicators", "calculate_position_size"])

    inp = {
        "symbol": "XAUUSD",
        "decision": "buy",
        "confidence": 0.85,
        "entry_price": 2650.0,
        "stop_loss": 2630.0,
        "take_profit": 2690.0,
        "confluence_score": 11,
        "confluence_factors": [
            "fundamental_bias",
            "d1_trend",
            "near_fvg",
            "breakout_expansion",
            "volume_expansion",
            "dxy_confirms",
        ],
        "priced_in_score": 3,
        "invalidation": "H4 close below 2628",
        "invalidation_price": 2628.0,
        "invalidation_direction": "below",
        "rationale": "Strong London breakout structure.",
        "playbook_id": "xauusd_london_expansion_playbook",
    }

    with (
        patch.object(tool, "_cross_validate_priced_in", AsyncMock(return_value=(inp["rationale"], None))),
        patch.object(tool, "_cross_validate_directional_coherence", AsyncMock(return_value=inp["rationale"])),
        patch.object(tool, "_validate_ssvp_and_context_drift", AsyncMock(return_value=("snap_x", 0.9))),
        patch.object(tool, "_validate_smc_entry_proximity", AsyncMock(return_value=[])),
        patch(
            "monika.application.analysis.calculators.confluence_calculator.calculate_confluence",
            AsyncMock(return_value={"computed_score": 11}),
        ),
        patch(
            "monika.application.analysis.calculators.unified_threshold_calculator.compute_unified_confluence_threshold",
            AsyncMock(return_value=(10, "ssot_10")),
        ),
    ):
        res = await tool.execute("submit_asset_analysis", inp)

    assert res.get("status") == "saved"
    assert res.get("decision") == "buy"
    saved = await db_session.get(AssetAnalysis, res["analysis_id"])
    assert saved is not None
    assert saved.decision_source == "llm_stage2"
    assert saved.source_strategy_id == AI_DISCRETIONARY_SLOT
    assert "[Playbook: xauusd_london_expansion_playbook]" in saved.rationale

    gate = RiskGate({"trading": {"risk": {}}})
    ev_ok, ev_reason = await gate._check_evidence_gate(db_session, "XAUUSD", saved, is_backtest=False)
    assert ev_ok is True, ev_reason

    # Unknown unvalidated quant source still fails closed
    bad_quant = SimpleNamespace(
        symbol="XAUUSD",
        decision_source="edge_registry",
        source_strategy_id="unproven_alpha",
        market_regime="TRENDING",
    )
    bad_ok, bad_reason = await gate._check_evidence_gate(db_session, "XAUUSD", bad_quant, is_backtest=False)
    assert bad_ok is False
    assert "EvidenceStore rejected trade" in bad_reason


@pytest.mark.asyncio
async def test_slot_scoping_and_netting_across_order_position_and_paper(db_session):
    gate = RiskGate({"trading": {"allow_hedging": False, "risk": {"max_concurrent_positions": 8}}})

    # Seed legacy AI position on XAUUSD BUY with source_strategy_id=None, decision_source='llm_stage2'
    ai_pos = Position(
        symbol="XAUUSD",
        direction="BUY",
        volume=0.1,
        entry_price=2650.0,
        status="open",
        is_paper=True,
        source_strategy_id=None,
        decision_source="llm_stage2",
    )
    db_session.add(ai_pos)
    await db_session.commit()

    # Orthogonal Quant BUY on XAUUSD -> ALLOWED
    ok_q_buy, _ = await gate._check_no_duplicate(
        db_session,
        "XAUUSD",
        is_paper=True,
        direction="buy",
        source_strategy_id="asia_brk_metals",
        decision_source="edge_registry",
    )
    assert ok_q_buy is True

    # Same AI slot BUY on XAUUSD -> BLOCKED
    ok_ai_dup, _ = await gate._check_no_duplicate(
        db_session,
        "XAUUSD",
        is_paper=True,
        direction="buy",
        source_strategy_id=AI_DISCRETIONARY_SLOT,
        decision_source="llm_stage2",
    )
    assert ok_ai_dup is False

    # Orthogonal Quant SELL on XAUUSD with allow_hedging=False -> BLOCKED
    ok_q_sell, _ = await gate._check_no_duplicate(
        db_session,
        "XAUUSD",
        is_paper=True,
        direction="sell",
        source_strategy_id="asia_brk_metals",
        decision_source="edge_registry",
    )
    assert ok_q_sell is False

    # Shared pre-MT5 mutex helper matches identically
    assert (
        await find_open_symbol_conflict(
            db_session,
            symbol="XAUUSD",
            req_slot="asia_brk_metals",
            direction="buy",
            is_paper=True,
            settings={"trading": {"allow_hedging": False}},
        )
        is None
    )
    assert (
        await find_open_symbol_conflict(
            db_session,
            symbol="XAUUSD",
            req_slot="asia_brk_metals",
            direction="sell",
            is_paper=True,
            settings={"trading": {"allow_hedging": False}},
        )
        == ai_pos.id
    )

    # Pending Order opposite direction blocks too when allow_hedging=False
    db_session.add(
        Order(
            client_order_id="ORD_TEST_HEDGE_1",
            symbol="XAGUSD",
            order_type="MARKET",
            direction="BUY",
            requested_price=30.0,
            requested_volume=0.1,
            status=OrderStatus.SUBMITTED,
            is_paper=True,
            source_strategy_id=AI_DISCRETIONARY_SLOT,
            decision_source="llm_stage2",
        )
    )
    await db_session.commit()

    ok_ord_opp, _ = await gate._check_no_duplicate(
        db_session,
        "XAGUSD",
        is_paper=True,
        direction="sell",
        source_strategy_id="asia_brk_metals",
        decision_source="edge_registry",
    )
    assert ok_ord_opp is False


@pytest.mark.asyncio
async def test_factor_exposure_isolates_ai_discretionary_from_metals_trend(db_session):
    gate = RiskGate({"trading": {"risk": {"max_concurrent_positions": 8, "metals_trend_max_concurrent": 1}}})
    sim_positions = [
        SimpleNamespace(
            symbol="XAUUSD",
            source_strategy_id="london_gold_breakout",
            decision_source="edge_registry",
        )
    ]
    ai_proposal = SimpleNamespace(
        symbol="EURUSD",
        source_strategy_id=AI_DISCRETIONARY_SLOT,
        decision_source="llm_stage2",
    )
    ok_ai, _ = await gate._check_strategy_factor_exposure(
        db_session, ai_proposal, simulated_positions=sim_positions, is_paper=True
    )
    assert ok_ai is True

    metals_trend_2 = SimpleNamespace(
        symbol="XAGUSD",
        source_strategy_id="metals_donchian_trend",
        decision_source="edge_registry",
    )
    ok_m2, _ = await gate._check_strategy_factor_exposure(
        db_session, metals_trend_2, simulated_positions=sim_positions, is_paper=True
    )
    assert ok_m2 is False


@pytest.mark.asyncio
async def test_reactive_graph_and_execution_node_withhold_discount_and_forward_trailing(db_session):
    from monika.application.graph.nodes.execution_node import execution_node
    from monika.application.graph.reactive_graph import confluence_filter_node, reactive_execution_node

    ana_ai = AssetAnalysis(
        symbol="EURUSD",
        decision="buy",
        confidence=0.85,
        confluence_score=8,
        priced_in_score=2,
        decision_source="llm_stage2",
        source_strategy_id=AI_DISCRETIONARY_SLOT,
        generated_at=clock.now(),
    )
    db_session.add(ana_ai)
    await db_session.commit()

    @asynccontextmanager
    async def _rg_ctx():
        yield db_session

    mock_sched = MagicMock()
    mock_sched.settings = {
        "trading": {
            "auto_execute": True,
            "auto_execute_min_confluence": 10,
            "auto_execute_min_confidence": 0.60,
        }
    }

    with (
        patch("monika.application.graph.reactive_graph.get_session", _rg_ctx),
        patch(
            "monika.application.analysis.calculators.unified_threshold_calculator.compute_unified_confluence_threshold",
            AsyncMock(return_value=(10, "ssot_10")),
        ),
        patch(
            "monika.application.calibration.confidence_calibrator.get_calibrated_confidence",
            AsyncMock(return_value=0.85),
        ),
    ):
        rg_res = await confluence_filter_node(
            {
                "actionable_trades": [
                    (
                        "EURUSD",
                        {
                            "analysis_id": ana_ai.id,
                            "decision_source": "llm_stage2",
                            "source_strategy_id": AI_DISCRETIONARY_SLOT,
                        },
                    )
                ]
            },
            config={"configurable": {"scheduler": mock_sched}},
        )
    # 8 < 10 must be filtered out even though source_strategy_id is non-None ('ai_confluence')
    assert rg_res["actionable_trades"] == []
    assert len(rg_res["confluence_filtered_trades"]) == 1

    # Single-leg ReactiveGraph forwards trailing_override_json & _trade_meta onto ana_target
    captured: list[AssetAnalysis] = []

    async def _fake_execute(session, ana, equity):
        captured.append(ana)
        return MagicMock(executed=True, risk_approved=True, summary=lambda: "ok")

    mock_exec_svc = MagicMock()
    mock_exec_svc.execute_analysis = _fake_execute
    mock_sched.execution_service = mock_exec_svc
    mock_sched._execution_service = mock_exec_svc
    mock_sched._mt5 = None

    trail_obj = {"mode": "ai_r_ratchet", "be_trigger_r": 0.85}
    await reactive_execution_node(
        {
            "actionable_trades": [
                ("EURUSD", {"analysis_id": ana_ai.id, "trailing_override": trail_obj, "custom_tag": 42})
            ],
            "summary": {},
            "event_data": {},
        },
        config={"configurable": {"scheduler": mock_sched, "analyses": [ana_ai], "session": db_session}},
    )
    assert len(captured) == 1
    assert json.loads(getattr(captured[0], "_trailing_override_json"))["mode"] == "ai_r_ratchet"
    assert getattr(captured[0], "_trade_meta")["custom_tag"] == 42

    # execution_node likewise refuses edge bypass to 'ai_confluence' with confluence=8 < 10
    mock_sched._mt5 = MagicMock()
    mock_sched._mt5.get_account_info = AsyncMock(return_value={"equity": 10000.0})
    mock_sched.execution_service = MagicMock(execute_analysis=AsyncMock())
    mock_sched._execution_service = mock_sched.execution_service
    mock_sched._get_symbol_paper_stats = AsyncMock(return_value={"blocked": False})

    fixed_active_utc = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
    with (
        patch("monika.application.graph.nodes.execution_node.get_session", _rg_ctx),
        patch("monika.application.graph.nodes.execution_node.clock.now", return_value=fixed_active_utc),
        patch(
            "monika.application.analysis.calculators.unified_threshold_calculator.compute_unified_confluence_threshold",
            AsyncMock(return_value=(10, "ssot_10")),
        ),
        patch(
            "monika.application.calibration.confidence_calibrator.get_calibrated_confidence",
            AsyncMock(return_value=0.85),
        ),
        patch(
            "monika.application.graph.nodes.risk.proposal_notifier.send_proposal_notifications",
            AsyncMock(),
        ),
    ):
        exec_out = await execution_node(
            {
                "approved_trades": [
                    (
                        "EURUSD",
                        {
                            "analysis_id": ana_ai.id,
                            "decision": "buy",
                            "confidence": 0.85,
                            "decision_source": "llm_stage2",
                            "source_strategy_id": AI_DISCRETIONARY_SLOT,
                        },
                    )
                ],
                "summary": {},
            },
            config={"configurable": {"scheduler": mock_sched}},
        )
    assert exec_out["summary"]["execution"]["EURUSD"] == "skipped_low_confluence_8"
    mock_sched.execution_service.execute_analysis.assert_not_awaited()


@pytest.mark.asyncio
async def test_risk_gate_uses_registered_unified_threshold_calculator_port(db_session):
    ensure_risk_ports_registered()
    gate = RiskGate({"trading": {"auto_execute_min_confluence": 7, "auto_execute_min_confidence": 0.6}})
    ana = SimpleNamespace(
        symbol="EURUSD",
        decision_source="llm_stage2",
        source_strategy_id=AI_DISCRETIONARY_SLOT,
        confidence=0.80,
        confluence_score=7,
        priced_in_score=2,
    )
    with (
        patch(
            "monika.application.analysis.calculators.adaptive_policy.AdaptiveRiskPolicy.get_effective_threshold",
            AsyncMock(return_value=(7, "base")),
        ),
        patch(
            "monika.application.analysis.calculators.technical_regime_calculator.classify_market_regime",
            AsyncMock(return_value={"regime": "CHOPPY", "composite_quality": 0.2, "threshold_modifier": 1}),
        ),
    ):
        passed, reason = await gate._check_analysis_quality_scores(
            ana, session=db_session, as_of=datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
        )
    assert passed is False
    assert "confluence" in reason.lower()
