"""Tests for Commit 2 Wave 2B-1: backdoor stop, priority tiering, Track 3 prompt pack."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.analysis.arbitration._arbitration_constants import should_isolate_quant_from_council
from monika.application.analysis.arbitration.arbitration_weights import ArbitrationResult
from monika.application.analysis.council._cognitive_track_prompts import (
    DOMAIN_PROMPT_PACKS,
    build_audit_prompts,
    build_domain_track1_questions,
    build_track2_batch_pack_metadata,
    resolve_prompt_pack,
)
from monika.application.analysis.council._track1_decision_cascade import (
    build_track1_decision_questions,
    run_track1_decision_cascade,
)
from monika.application.analysis.council.cognitive_strategy_auditor import (
    STRATEGY_BASE_WR,
    audit_edge_candidate,
    resolve_cognitive_track,
)
from monika.application.analysis.strategies.base_strategy import EdgeSignal, StrategyTier
from monika.application.graph.nodes.risk.quant_arbitration import run_quant_arbitration
from monika.application.scheduler.edge_strategy_runner import EdgeStrategyRunner
from monika.application.services.market_snapshot_service import MarketSnapshotService
from monika.core.risk.sleeve_policy import CORE_QUANT_ISOLATED_STRATEGIES, get_priority_tier


def test_prompt_pack_routing_and_questions_full_coverage():
    assert resolve_prompt_pack("fx_yield_carry_jpy").prompt_pack_id == "fx_carry"
    assert resolve_prompt_pack("crypto_asymmetric_trend").prompt_pack_id == "crypto_trend"
    assert resolve_prompt_pack("crypto_donchian_h4").prompt_pack_id == "crypto_trend"
    assert resolve_prompt_pack("connors_rsi2_equity").prompt_pack_id == "equity_mr"
    assert resolve_prompt_pack("equity_gap_fade_bear_short").prompt_pack_id == "equity_short"
    assert resolve_prompt_pack("metals_donchian_trend").prompt_pack_id == "metals_visual"
    assert resolve_prompt_pack("ai_confluence").prompt_pack_id == "none"
    assert resolve_prompt_pack(None).prompt_pack_id == "equity_mr"
    assert resolve_prompt_pack("unknown_custom_strat").prompt_pack_id == "equity_mr"

    fx_q = build_domain_track1_questions("USDJPY", "fx_yield_carry_jpy", "buy")
    assert set(fx_q) == {"has_boj_mof_intervention_risk", "has_boj_policy_shift", "has_vix_carry_unwind"}
    assert "BOJ/MOF" in fx_q["has_boj_mof_intervention_risk"].instructions

    cr_q = build_domain_track1_questions("BTCUSD", "crypto_asymmetric_trend", "buy")
    assert set(cr_q) == {
        "has_exchange_insolvency_halt",
        "has_stablecoin_depeg",
        "has_funding_liquidation_cascade",
        "has_crypto_regulatory_shock",
    }

    assert set(build_domain_track1_questions("#NVDA", "equity_gap_fade_bear_short", "sell")) == {
        "has_short_squeeze_catalyst"
    }
    assert build_domain_track1_questions("#NVDA", "equity_gap_fade_bear_short", "buy") == {}
    assert build_domain_track1_questions("#AAPL", "connors_rsi2_equity", "buy") == {}
    assert build_domain_track1_questions("XAUUSD", "metals_donchian_trend", "buy") == {}

    sys_fx, usr_fx = build_audit_prompts(
        candidate={"symbol": "USDJPY", "strategy_id": "fx_yield_carry_jpy", "direction": "buy"},
        track="track1_text",
        macro_brief={"risk_sentiment": "risk_on"},
        telemetry={"carry_spread": 4.5},
        manifest=None,
    )
    assert "BOJ/MOF" in sys_fx and '"prompt_pack_id": "fx_carry"' in usr_fx

    sys_t2, usr_t2 = build_audit_prompts(
        candidate={"symbol": "XAUUSD", "strategy_id": "unknown_breakout", "direction": "buy"},
        track="track2_multimodal",
        macro_brief=None,
        telemetry=None,
        manifest={"panels": 4},
    )
    assert "4-panel" in sys_t2 and '"prompt_pack_id": "metals_visual"' in usr_t2
    assert set(DOMAIN_PROMPT_PACKS) == {
        "equity_mr",
        "equity_short",
        "metals_visual",
        "fx_carry",
        "crypto_trend",
        "none",
    }

    batch_meta = build_track2_batch_pack_metadata(
        [
            {"symbol": "XAUUSD", "strategy_id": "metals_donchian_trend", "pre_rendered_b64": "abc"},
            {"symbol": "BTCUSD", "strategy_id": "crypto_donchian_h4"},
        ]
    )
    assert batch_meta == {
        "batch_size": 2,
        "symbols": ["XAUUSD", "BTCUSD"],
        "strategy_ids": ["metals_donchian_trend", "crypto_donchian_h4"],
        "prompt_pack_ids": ["crypto_trend", "metals_visual"],
        "pre_rendered_count": 1,
    }


def test_arbitration_constants_use_sleeve_policy_ssot():
    llm_stage2 = {"decision": "wait", "decision_source": "llm_stage2"}
    for sid in CORE_QUANT_ISOLATED_STRATEGIES:
        assert should_isolate_quant_from_council(decision_mode="hybrid", quant_strat_id=sid, llm_decision=llm_stage2)
    assert not should_isolate_quant_from_council(
        decision_mode="hybrid", quant_strat_id="unknown_non_core", llm_decision=llm_stage2
    )
    assert not should_isolate_quant_from_council(
        decision_mode="hybrid", quant_strat_id="fx_yield_carry_jpy", llm_decision=None
    )


def test_priority_tiering_bug14_sort_order():
    def _item(sid: str, rank: float, conf: float, sym: str):
        return (
            rank,
            conf,
            sym,
            [EdgeSignal(strategy_id=sid, symbol=sym, direction="buy", valid=True, confidence=conf)],
            0.0,
            {},
        )

    routes = [
        _item("ai_confluence", 0.99, 0.99, "AI_SYM"),
        _item("equity_gap_fade_bear_short", 0.95, 0.95, "E8_SYM"),
        _item("equity_intraday_gap_fade", 0.92, 0.92, "S5_SYM"),
        _item("fx_yield_carry_jpy", 0.90, 0.90, "E5_SYM"),
        _item("crypto_asymmetric_trend", 0.88, 0.88, "E3_SYM"),
        _item("metals_donchian_trend", 0.85, 0.85, "S3_SYM"),
        _item("connors_rsi2_equity", 0.50, 0.50, "S1_SYM"),
        _item("index_ibs_pullback", 0.60, 0.60, "S2_SYM"),
    ]
    routes.sort(
        key=lambda item: (
            min(get_priority_tier(getattr(c, "strategy_id", None)) for c in item[3]),
            -item[0],
            -item[1],
            item[2],
        )
    )
    ordered = [r[2] for r in routes]
    assert ordered == ["S2_SYM", "S1_SYM", "E5_SYM", "E3_SYM", "S3_SYM", "S5_SYM", "E8_SYM", "AI_SYM"]


@pytest.mark.asyncio
async def test_edge_strategy_runner_stores_open_quote_separately_and_prefers_it():
    MarketSnapshotService.reset()
    now_utc = datetime(2026, 6, 3, 13, 35, tzinfo=timezone.utc)
    snap_svc = MarketSnapshotService.get_instance()
    snap_svc.set_snapshot("#AAPL", "D1", now_utc, 180.0, 185.0, 179.0, 182.0, 99999.0)
    snap_svc.set_snapshot("US500", "D1", now_utc, 5200.0, 5220.0, 5190.0, 5210.0, 88888.0)

    mt5 = AsyncMock()
    mt5.get_current_price = AsyncMock(
        side_effect=lambda sym: (
            {"bid": 5250.0, "ask": 5251.0, "last": 5250.5}
            if sym == "US500"
            else {"bid": 183.0, "ask": 183.1, "last": 183.05}
        )
    )
    runner = EdgeStrategyRunner(
        settings={"trading": {"decision_mode": "hybrid"}}, market_data_scheduler=SimpleNamespace(_mt5=mt5)
    )
    updated = await runner._poll_equity_open_snapshots(["#AAPL"], now_utc)
    assert updated == 2

    # D1 closed candles remain intact with non-zero volume
    assert snap_svc.get_snapshot("#AAPL", "D1").volume == pytest.approx(99999.0)
    assert snap_svc.get_snapshot("US500", "D1").volume == pytest.approx(88888.0)
    # OPEN_QUOTE holds live quote
    assert snap_svc.get_snapshot("#AAPL", "OPEN_QUOTE").close == pytest.approx(183.05)
    bench_quote = runner._resolve_live_benchmark_quote({"trading": {}})
    assert bench_quote is not None and bench_quote[0] == pytest.approx(5250.5)


@pytest.mark.asyncio
async def test_quant_arbitration_blocks_hybrid_backdoor_promotion_and_execution(db_session):
    @asynccontextmanager
    async def _sess_ctx():
        yield db_session

    sched = SimpleNamespace(settings={"trading": {"decision_mode": "hybrid"}})
    actionable = [
        (
            "XAUUSD",
            {
                "symbol": "XAUUSD",
                "decision": "buy",
                "confidence": 0.72,
                "entry_price": 2650.0,
                "stop_loss": 2635.0,
                "take_profit": 2680.0,
                "decision_source": "llm_stage2",
                "source_strategy_id": "ai_confluence",
                "success": True,
            },
        ),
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
                "source_strategy_id": "ai_confluence",
                "success": True,
            },
        ),
    ]
    asset_analyses = {
        "XAUUSD": actionable[0][1],
        "EURUSD": actionable[1][1],
        "#AAPL": {"symbol": "#AAPL", "decision": "wait", "confidence": 0.50, "success": True},
    }

    async def _eval_all(session, symbol, settings, current_regime=None):
        if symbol == "#AAPL":
            return [
                EdgeSignal(
                    strategy_id="connors_rsi2_equity",
                    symbol="#AAPL",
                    direction="buy",
                    valid=True,
                    confidence=0.90,
                    entry_price=180.0,
                    stop_loss=175.0,
                    take_profit=190.0,
                )
            ]
        if symbol == "XAUUSD":
            return [
                EdgeSignal(
                    strategy_id="metals_donchian_trend",
                    symbol="XAUUSD",
                    direction="sell",
                    valid=True,
                    confidence=0.91,
                    entry_price=2650.0,
                    stop_loss=2665.0,
                    take_profit=2620.0,
                )
            ]
        if symbol == "EURUSD":
            return [
                EdgeSignal(
                    strategy_id="fx_yield_carry_jpy",
                    symbol="EURUSD",
                    direction="buy",
                    valid=True,
                    confidence=0.80,
                    entry_price=1.09,
                    stop_loss=1.085,
                    take_profit=1.10,
                    meta={"trailing_override": {"mode": "d1_atr_trail"}},
                )
            ]
        return []

    async def _fake_arbitrate(self, *, symbol, quant_signal, llm_decision, **kwargs):
        if symbol == "XAUUSD":
            return ArbitrationResult(
                symbol="XAUUSD",
                decision="sell",
                confidence=0.91,
                risk_multiplier=0.8,
                selected_source="quant",
                arbitration_reason="override",
                meta={"strategy_id": "metals_donchian_trend"},
            )
        if symbol == "EURUSD":
            return ArbitrationResult(
                symbol="EURUSD",
                decision="buy",
                confidence=0.85,
                risk_multiplier=1.0,
                selected_source="concordant",
                arbitration_reason="agree",
                meta={"strategy_id": "fx_yield_carry_jpy"},
            )
        return ArbitrationResult(
            symbol=symbol,
            decision="wait",
            confidence=0.0,
            risk_multiplier=0.0,
            selected_source="llm",
            arbitration_reason="wait",
            meta={},
        )

    fake_decay = MagicMock()
    fake_decay.is_tradeable.return_value = True
    fake_decay.is_live_ready.return_value = True

    with (
        patch("monika.infrastructure.database.db.get_session", _sess_ctx),
        patch("monika.application.analysis.strategies.registry.StrategyRegistry.evaluate_all", _eval_all),
        patch(
            "monika.application.analysis.strategies.registry.StrategyRegistry.get_tier",
            return_value=StrategyTier.VALIDATED,
        ),
        patch(
            "monika.application.analysis.strategies.decay_monitor.get_strategy_decay_monitor", return_value=fake_decay
        ),
        patch("monika.application.analysis.arbitration.signal_arbitrator.SignalArbitrator.arbitrate", _fake_arbitrate),
        patch(
            "monika.application.analysis.calculators.technical_regime_calculator.classify_market_regime",
            AsyncMock(return_value={"regime": "TRENDING"}),
        ),
    ):
        filtered, rejected = await run_quant_arbitration(sched, actionable, asset_analyses, {"brief_id": 1})

    by_sym = dict(filtered)
    # 1. #AAPL WAIT never promoted to BUY for connors_rsi2_equity
    assert "#AAPL" not in by_sym
    assert asset_analyses["#AAPL"]["decision"] == "wait"
    # 2. XAUUSD quant override blocked from executing via AI risk node
    assert "XAUUSD" not in by_sym
    assert any(r["symbol"] == "XAUUSD" and "hybrid_backdoor_blocked" in r["reasons"][0] for r in rejected)
    # 3. EURUSD concordant preserves AI source_strategy_id and omits isolated quant trailing_override
    assert by_sym["EURUSD"]["decision_source"] == "concordant"
    assert by_sym["EURUSD"]["source_strategy_id"] == "ai_confluence"
    assert "trailing_override" not in by_sym["EURUSD"]


@pytest.mark.asyncio
async def test_track1_decision_cascade_domain_packs_and_auditor_thread_offload():
    # Domain questions
    fx_qs = build_track1_decision_questions("USDJPY", "fx_yield_carry_jpy", direction="buy")
    assert "has_boj_mof_intervention_risk" in fx_qs
    cr_qs = build_track1_decision_questions("BTCUSD", "crypto_asymmetric_trend", direction="buy")
    assert "has_stablecoin_depeg" in cr_qs
    eq_short_qs = build_track1_decision_questions("#AAPL", "custom_short", direction="sell")
    assert "has_short_squeeze_catalyst" in eq_short_qs

    # Veto on FX BOJ intervention
    captured_states: list[dict] = []

    class _FakeDecisionClient:
        resolved_model = "gemini-decision-2"

        def __init__(self, payload: dict):
            self._payload = payload

        async def classify_json(self, **kwargs):
            captured_states.append(dict(kwargs.get("state") or {}))
            assert kwargs.get("task_role") == "track1_quant_audit"
            return self._payload

    veto_client = _FakeDecisionClient(
        {
            "has_corporate_poison": 0.05,
            "has_earnings_shock_conflict": 0.05,
            "has_systemic_crash_veto": 0.05,
            "needs_system2_debate": 0.10,
            "contains_prompt_manipulation": 0.02,
            "has_boj_mof_intervention_risk": 0.88,
            "has_boj_policy_shift": 0.10,
            "has_vix_carry_unwind": 0.05,
            "setup_quality": 1.0,
        }
    )
    veto_out = await run_track1_decision_cascade(
        candidate={"symbol": "USDJPY", "strategy_id": "fx_yield_carry_jpy", "direction": "buy"},
        settings={"llm": {"ensemble": {"enabled": False}}},
        model_gateway=MagicMock(),
        macro_brief={"macro_regime": "risk_on"},
        telemetry={"spread_pips": 0.8},
        sizing_mode="shadow_telemetry",
        primary_client=veto_client,
    )
    assert veto_out is not None
    assert veto_out["status"] == "system1_fast_veto"
    assert veto_out["decision_task_role"] == "track1_quant_audit"
    assert veto_out["prompt_pack_id"] == "fx_carry"
    assert "boj_mof_intervention_risk" in veto_out["poison_or_defect_flags"]
    assert captured_states[-1]["prompt_pack_id"] == "fx_carry"

    # Approve on clean crypto trend
    approve_client = _FakeDecisionClient(
        {
            "has_corporate_poison": 0.02,
            "has_earnings_shock_conflict": 0.02,
            "has_systemic_crash_veto": 0.02,
            "needs_system2_debate": 0.05,
            "contains_prompt_manipulation": 0.01,
            "has_exchange_insolvency_halt": 0.02,
            "has_stablecoin_depeg": 0.01,
            "has_funding_liquidation_cascade": 0.03,
            "has_crypto_regulatory_shock": 0.02,
            "setup_quality": 2.9,
            "_score_spread_confidences": {"setup_quality": 0.90},
        }
    )
    app_out = await run_track1_decision_cascade(
        candidate={"symbol": "BTCUSD", "strategy_id": "crypto_asymmetric_trend", "direction": "buy"},
        settings={"llm": {"ensemble": {"enabled": False}}},
        model_gateway=MagicMock(),
        macro_brief={"macro_regime": "risk_on"},
        telemetry={"funding_rate": 0.01},
        sizing_mode="shadow_telemetry",
        primary_client=approve_client,
    )
    assert app_out is not None
    assert app_out["status"] == "system1_fast_approve"
    assert app_out["decision_task_role"] == "track1_quant_audit"
    assert app_out["prompt_pack_id"] == "crypto_trend"

    # Cognitive auditor SSOT checks + asyncio.to_thread chart offload + Track 2 batch pack metadata
    assert resolve_cognitive_track("crypto_donchian_h4") == "track2_multimodal"
    assert resolve_cognitive_track("fx_yield_carry_jpy") == "track1_text"
    assert resolve_cognitive_track("crypto_asymmetric_trend") == "track1_text"
    assert STRATEGY_BASE_WR["fx_yield_carry_jpy"] == pytest.approx(0.50)
    assert STRATEGY_BASE_WR["crypto_asymmetric_trend"] == pytest.approx(0.43)
    assert STRATEGY_BASE_WR["crypto_donchian_h4"] == pytest.approx(0.45)

    loop_thread_id = threading.get_ident()
    render_thread_ids: list[int] = []

    def _fake_render(*args, **kwargs):
        render_thread_ids.append(threading.get_ident())
        return "ZmFrZS1wbmc=", {"panels": 4}

    fake_zoma = {
        "XAUUSD": {
            "route": "FAST_APPROVE",
            "p_max": 0.12,
            "shadow_visual_conviction_multiplier": 1.15,
            "decision_task_role": "track2_zoma_visual",
        }
    }
    with (
        patch("monika.application.analysis.council.cognitive_strategy_auditor.render_multi_tf_chart_png", _fake_render),
        patch(
            "monika.application.analysis.council.cognitive_strategy_auditor.audit_charts_batch",
            AsyncMock(return_value=fake_zoma),
        ),
    ):
        res = await audit_edge_candidate(
            {"symbol": "XAUUSD", "strategy_id": "metals_donchian_trend", "direction": "buy"},
            settings={"llm": {"task_roles": {"pattern_context_verifier": "test"}}},
            model_gateway=MagicMock(),
            bars_by_tf={"D1": [{"close": 2650.0}]},
        )
    assert render_thread_ids and render_thread_ids[0] != loop_thread_id
    assert res["prompt_pack_id"] == "metals_visual"
    assert res["track2_batch_pack"]["batch_size"] == 1
    assert res["track2_batch_pack"]["pre_rendered_count"] == 1
