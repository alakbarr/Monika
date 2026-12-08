"""Comprehensive Phase 2 tests for DebateEvidenceAuditor cascade & 4-Chart Packed ZOMA."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.analysis.council.macro_council_runner import MacroCouncilRunner
from monika.application.analysis.debate.investment_judge import evaluate_debate
from monika.application.analysis.validators.chart_visual_auditor import (
    _score_chart_answers,
    audit_charts_batch,
    render_zoma_chart_png,
)
from monika.application.analysis.validators.debate_evidence_auditor import (
    _max_defect_prob,
    audit_debate_evidence,
    build_debate_evidence_audit_questions,
    classify_telemetry_cascade,
    run_deterministic_debate_precheck,
)
from monika.core.primitives.decision_primitives import safe_finite_float


def _sample_ohlcv(
    n: int = 60, *, direction: str = "BUY", pierce_sl: bool = False, sl: float = 1.08
) -> list[dict[str, Any]]:
    start = datetime(2026, 6, 1, 0, 0, tzinfo=timezone.utc)
    bars: list[dict[str, Any]] = []
    px = 1.090
    for i in range(n):
        step = 0.0005 if direction == "BUY" else -0.0005
        o = px
        c = px + step
        h = max(o, c) + 0.001
        l = min(o, c) - 0.001
        if pierce_sl and i >= n - 5:
            if direction == "BUY":
                l = sl - 0.0015
            else:
                h = sl + 0.0015
        bars.append(
            {"timestamp": start + timedelta(hours=i), "open": o, "high": h, "low": l, "close": c, "volume": 100.0}
        )
        px = c
    return bars


def test_deterministic_debate_precheck_and_cascade_thresholds() -> None:
    assert safe_finite_float(True) is None
    assert safe_finite_float("bad") is None
    assert safe_finite_float(float("nan")) is None
    assert _max_defect_prob(None) is None

    clean = {
        "news_blackout_4h": False,
        "minutes_to_event": 90,
        "spread_ratio": 1.1,
        "vpin": 0.40,
        "priced_in_score": 5.0,
        "distance_from_ema20_atr": 0.8,
        "retail_same_side_crowding_pct": 18.0,
        "retail_opposing_crowding_pct": 88.0,  # contrarian signal must NEVER trigger FPR!
    }
    assert run_deterministic_debate_precheck(clean) == (False, [])

    veto_cases = [
        {"news_blackout_4h": True},
        {"minutes_to_event": 25},
        {"spread_ratio": 2.6},
        {"vpin": 0.82},
        {"priced_in_score": 9.5},
        {"distance_from_ema20_atr": -2.3},
        {"retail_same_side_crowding_pct": 84.0},
    ]
    for case in veto_cases:
        veto, reasons = run_deterministic_debate_precheck({"fact_sheet": case})
        assert veto is True and len(reasons) == 1

    # Priced-in override bypasses priced-in veto
    assert run_deterministic_debate_precheck({"priced_in_score": 9.2, "post_release_sweep_confirmed": True}) == (
        False,
        [],
    )

    qs = build_debate_evidence_audit_questions()
    assert set(qs.keys()) == {
        "has_factual_fabrication",
        "has_unaddressed_structural_veto",
        "has_unresolved_conflict_or_ambiguity",
    }

    assert classify_telemetry_cascade(det_veto=True, p_ens=0.1, p_conflict=0.1, jsd=0.0) == "FAST_REJECT"
    assert classify_telemetry_cascade(det_veto=False, p_ens=0.75, p_conflict=0.1, jsd=0.0) == "FAST_REJECT"
    assert classify_telemetry_cascade(det_veto=False, p_ens=0.15, p_conflict=0.20, jsd=0.05) == "LOW_THINKING"
    assert classify_telemetry_cascade(det_veto=False, p_ens=0.45, p_conflict=0.20, jsd=0.05) == "HIGH_THINKING"


@pytest.mark.asyncio
async def test_audit_debate_evidence_ensemble_and_gateway_paths() -> None:
    # Disabled via YAML
    disabled = await audit_debate_evidence(
        {"vpin": 0.99}, settings={"analysis": {"debate_evidence_auditor": {"enabled": False}}}
    )
    assert disabled["cascade_tier"] == "HIGH_THINKING" and disabled["approved"] is True

    # Deterministic veto (0 ms)
    det = await audit_debate_evidence({"retail_same_side_crowding_pct": 85.0})
    assert det["cascade_tier"] == "FAST_REJECT" and det["deterministic_veto"] is True

    # No client fallback
    nocli = await audit_debate_evidence({"vpin": 0.3})
    assert nocli["audit_source"] == "no_decision_client_fallback"

    # Primary only -> FAST_REJECT / LOW_THINKING / empty primary
    pri = SimpleNamespace(supports_native_decisions=True, model="gemini-decision-1", classify_json=AsyncMock())
    pri.classify_json.return_value = {
        "_noul_probs": {
            "has_factual_fabrication": 0.85,
            "has_unaddressed_structural_veto": 0.10,
            "has_unresolved_conflict_or_ambiguity": 0.15,
        }
    }
    res_rej = await audit_debate_evidence(
        {"symbol": "EURUSD"},
        primary_client=pri,
        settings={"confidence_calibration": {"decision_model_calibration_enabled": True}},
    )
    assert res_rej["cascade_tier"] == "FAST_REJECT" and "has_factual_fabrication" in res_rej["veto_reasons"]

    # Primary high prob ONLY crosses FAST_REJECT when calibrated upward -> triggers semantic_ensemble_defect tag
    pri.classify_json.return_value = {
        "_noul_probs": {
            "has_factual_fabrication": 0.60,
            "has_unaddressed_structural_veto": 0.60,
            "has_unresolved_conflict_or_ambiguity": 0.10,
        }
    }
    mock_cal = MagicMock()
    mock_cal.calibrate.return_value = 0.78
    with patch(
        "monika.application.analysis.validators.debate_evidence_auditor.get_decision_calibrator",
        return_value=mock_cal,
    ):
        res_gen_tag = await audit_debate_evidence(
            {"symbol": "EURUSD"},
            primary_client=pri,
            settings={
                "analysis": {"debate_evidence_auditor": {"reject_threshold": 0.72}},
                "confidence_calibration": {"decision_model_calibration_enabled": True},
            },
        )
    assert "semantic_ensemble_defect" in res_gen_tag["veto_reasons"]

    # Ensemble primary_only & secondary_only outcomes
    pri.classify_json.return_value = {
        "_noul_probs": {
            "has_factual_fabrication": 0.1,
            "has_unaddressed_structural_veto": 0.1,
            "has_unresolved_conflict_or_ambiguity": 0.1,
        }
    }
    sec_err = SimpleNamespace(supports_native_decisions=True, classify_json=AsyncMock(return_value=None))
    ens_pri_only = await audit_debate_evidence({"symbol": "EURUSD"}, primary_client=pri, secondary_client=sec_err)
    assert ens_pri_only["audit_source"] == "ensemble:primary_only"

    pri_err = SimpleNamespace(supports_native_decisions=True, classify_json=AsyncMock(return_value=None))
    sec_only = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(
            return_value={"_noul_probs": {"has_factual_fabrication": 0.2, "has_unaddressed_structural_veto": 0.2}}
        ),
    )
    ens_sec_only = await audit_debate_evidence({"symbol": "EURUSD"}, primary_client=pri_err, secondary_client=sec_only)
    assert ens_sec_only["audit_source"] == "ensemble:secondary_only"

    # Gateway without resolve_client_for_role & task client without supports_native_decisions
    gw_non_callable = SimpleNamespace(resolve_client_with_fallback=lambda *_a, **_k: pri)
    assert (await audit_debate_evidence({"symbol": "EURUSD"}, model_gateway=gw_non_callable))[
        "cascade_tier"
    ] == "LOW_THINKING"
    non_native = SimpleNamespace(supports_native_decisions=False, classify_json=AsyncMock())
    with patch(
        "monika.application.analysis.validators._decision_validator_helpers.get_llm_client_for_task",
        return_value=non_native,
    ):
        assert (await audit_debate_evidence({"symbol": "EURUSD"}, settings={"llm": {"default_model": "x"}}))[
            "audit_source"
        ] == "no_decision_client_fallback"

    pri.classify_json.return_value = {"other": 1}
    assert (await audit_debate_evidence({"symbol": "EURUSD"}, primary_client=pri))[
        "audit_source"
    ] == "primary_empty_escalate"

    # Asymmetric Ensemble v2: primary clean (0.05) + secondary disagrees strongly (0.95) -> JSD escalation -> HIGH_THINKING
    pri.classify_json.return_value = {
        "_noul_probs": {
            "has_factual_fabrication": 0.05,
            "has_unaddressed_structural_veto": 0.05,
            "has_unresolved_conflict_or_ambiguity": 0.10,
        }
    }
    sec = SimpleNamespace(
        supports_native_decisions=True,
        model="opencode/jev-1.13-free",
        classify_json=AsyncMock(
            return_value={
                "_noul_probs": {
                    "has_factual_fabrication": 0.95,
                    "has_unaddressed_structural_veto": 0.10,
                    "has_unresolved_conflict_or_ambiguity": 0.10,
                }
            }
        ),
    )
    ens_res = await audit_debate_evidence(
        {"symbol": "EURUSD"},
        primary_client=pri,
        secondary_client=sec,
        settings={"confidence_calibration": {"decision_model_calibration_enabled": False}},
    )
    assert ens_res["escalate_to_system2"] is True
    assert ens_res["cascade_tier"] == "HIGH_THINKING"

    # Gateway & task-role client resolution paths
    gw_err = MagicMock()
    gw_err.resolve_client_for_role.side_effect = KeyError("missing")
    gw_err.resolve_client_with_fallback.return_value = pri
    res_gw = await audit_debate_evidence({"symbol": "EURUSD"}, model_gateway=gw_err)
    assert res_gw["cascade_tier"] == "LOW_THINKING"

    with patch(
        "monika.application.analysis.validators._decision_validator_helpers.get_llm_client_for_task",
        return_value=pri,
    ):
        res_task = await audit_debate_evidence({"symbol": "EURUSD"}, settings={"llm": {"default_model": "x"}})
        assert res_task["cascade_tier"] == "LOW_THINKING"

    with patch(
        "monika.application.analysis.validators._decision_validator_helpers.get_llm_client_for_task",
        side_effect=RuntimeError("no role"),
    ):
        assert (await audit_debate_evidence({"symbol": "EURUSD"}, settings={"llm": {"default_model": "x"}}))[
            "audit_source"
        ] == "no_decision_client_fallback"


def test_zoma_renderer_and_score_answers() -> None:
    assert (
        render_zoma_chart_png([], symbol="EURUSD", direction="BUY", entry_price=None, stop_loss=1.0, take_profit=1.2)[0]
        is None
    )
    assert (
        render_zoma_chart_png(
            [{"close": 1.1}], symbol="EURUSD", direction="BUY", entry_price=1.1, stop_loss=1.0, take_profit=1.2
        )[0]
        is None
    )
    assert (
        render_zoma_chart_png(
            [{"open": 1.1, "high": 1.1, "low": 1.1, "close": 1.1}],
            symbol="EURUSD",
            direction="BUY",
            entry_price=1.1,
            stop_loss=1.0,
            take_profit=1.2,
        )[0]
        is None
    )

    bars_buy = _sample_ohlcv(95, direction="BUY", pierce_sl=True, sl=1.125)
    b64_buy, meta_buy = render_zoma_chart_png(
        bars_buy,
        symbol="EURUSD",
        direction="BUY",
        entry_price=1.132,
        stop_loss=1.125,
        take_profit=1.150,
        blocking_sr_level=1.135,
    )
    assert b64_buy is not None and len(b64_buy) > 1000
    assert meta_buy["recent_22bar_wick_pierces_beyond_sl"] >= 1
    assert meta_buy["n_bars"] == 80

    bars_clean = _sample_ohlcv(50, direction="BUY", pierce_sl=False, sl=1.08)
    b64_clean, meta_clean = render_zoma_chart_png(
        bars_clean,
        symbol="EURUSD",
        direction="BUY",
        entry_price=1.115,
        stop_loss=1.080,
        take_profit=1.145,
    )
    assert b64_clean is not None and meta_clean["recent_22bar_wick_pierces_beyond_sl"] == 0

    bars_sell = _sample_ohlcv(55, direction="SELL", pierce_sl=True, sl=1.072)
    b64_sell, meta_sell = render_zoma_chart_png(
        bars_sell,
        symbol="GBPUSD",
        direction="SELL",
        entry_price=1.064,
        stop_loss=1.072,
        take_profit=1.045,
        blocking_sr_level=1.060,
    )
    assert b64_sell is not None
    assert meta_sell["recent_22bar_wick_pierces_beyond_sl"] >= 1

    assert (
        _score_chart_answers(
            None, prefix="c1_", threshold=0.65, advisory_mode="veto", down_weight_mult=0.5, telemetry={}
        )["status"]
        == "no_response"
    )
    assert (
        _score_chart_answers(
            {"_noul_probs": {"c1_sr_wall": 0.85}},
            prefix="c1_",
            threshold=0.65,
            advisory_mode="down_weight",
            down_weight_mult=0.45,
            telemetry={},
        )["recommended_risk_multiplier"]
        == 0.45
    )


@pytest.mark.asyncio
async def test_audit_charts_batch_packed_and_single_qps_fallback() -> None:
    bars = _sample_ohlcv(50, direction="BUY", pierce_sl=False, sl=1.08)
    items = [
        {"symbol": s, "direction": "BUY", "entry_price": 1.115, "stop_loss": 1.105, "take_profit": 1.135, "bars": bars}
        for s in ("EURUSD", "XAUUSD", "GBPUSD", "BTCUSD")
    ]
    assert await audit_charts_batch(items, settings={"analysis": {"zoma_visual_auditor": {"enabled": False}}}) == {}
    bad_only = await audit_charts_batch(
        [{"symbol": "BAD", "direction": "BUY", "entry_price": 1.0, "stop_loss": 0.9, "take_profit": 1.2, "bars": []}]
    )
    assert bad_only["BAD"]["status"].startswith("skipped_")

    no_vis = await audit_charts_batch(items[:1])
    assert no_vis["EURUSD"]["status"] == "skipped_no_vision_client"

    # Packed 4-chart success: XAUUSD flagged veto, others pass!
    packed_client = SimpleNamespace(
        supports_native_decisions=True,
        supports_vision=True,
        classify_json=AsyncMock(
            return_value={
                "_noul_probs": {
                    "c1_sr_wall": 0.1,
                    "c1_sl_wick": 0.1,
                    "c1_chop": 0.1,
                    "c2_sr_wall": 0.88,
                    "c2_sl_wick": 0.1,
                    "c2_chop": 0.1,
                    "c3_sr_wall": 0.1,
                    "c3_sl_wick": 0.1,
                    "c3_chop": 0.1,
                    "c4_sr_wall": 0.1,
                    "c4_sl_wick": 0.1,
                    "c4_chop": 0.1,
                }
            }
        ),
    )
    packed_out = await audit_charts_batch(items, vision_client=packed_client)
    assert packed_client.classify_json.await_count == 1
    assert packed_out["XAUUSD"]["visual_defect_flagged"] is True and packed_out["XAUUSD"]["advisory_action"] == "veto"
    assert packed_out["EURUSD"]["visual_defect_flagged"] is False and packed_out["EURUSD"]["mode"] == "packed_batch"

    # Packed raises -> single QPS-paced fallback (0s delay for test speed, plus tiny sleep exercised)
    call_idx = 0

    async def _packed_then_single(**kwargs: Any) -> dict[str, Any]:
        nonlocal call_idx
        call_idx += 1
        if call_idx == 1:
            raise RuntimeError("413 payload error")
        if call_idx == 2:
            return {"_noul_probs": {"s_EURUSD_0_sr_wall": 0.80, "s_EURUSD_0_sl_wick": 0.1, "s_EURUSD_0_chop": 0.1}}
        raise RuntimeError("single timeout")

    fallback_client = SimpleNamespace(
        supports_native_decisions=True, supports_vision=True, classify_json=AsyncMock(side_effect=_packed_then_single)
    )
    qps_out = await audit_charts_batch(
        items[:2],
        vision_client=fallback_client,
        settings={"analysis": {"zoma_visual_auditor": {"single_chart_qps_seconds": 0.001}}},
    )
    assert qps_out["EURUSD"]["mode"] == "single_paced_fallback" and qps_out["EURUSD"]["advisory_action"] == "veto"
    assert qps_out["XAUUSD"]["status"] == "no_response"

    # Empty dict response on packed triggers single fallback; non-vision client rejected cleanly
    empty_cli = SimpleNamespace(
        supports_native_decisions=True, supports_vision=True, classify_json=AsyncMock(return_value={})
    )
    empty_out = await audit_charts_batch(
        items[:1],
        vision_client=empty_cli,
        settings={"analysis": {"zoma_visual_auditor": {"single_chart_qps_seconds": 0.0}}},
    )
    assert empty_out["EURUSD"]["status"] == "no_response"

    # Gateway & task-role fallback + supports_vision=False rejection
    gw_no_vis = SimpleNamespace(
        resolve_client_with_fallback=lambda *_a, **_k: SimpleNamespace(
            supports_native_decisions=True, supports_vision=False, classify_json=AsyncMock()
        )
    )
    assert (await audit_charts_batch(items[:1], model_gateway=gw_no_vis))["EURUSD"][
        "status"
    ] == "skipped_no_vision_client"
    gw = MagicMock()
    gw.resolve_client_for_role.side_effect = KeyError("missing")
    gw.resolve_client_with_fallback.return_value = packed_client
    assert (await audit_charts_batch(items[:1], model_gateway=gw))["EURUSD"]["status"] == "audited"
    gw_non_call = SimpleNamespace(resolve_client_with_fallback=lambda *_a, **_k: packed_client)
    assert (await audit_charts_batch(items[:1], model_gateway=gw_non_call))["EURUSD"]["status"] == "audited"
    with patch(
        "monika.application.analysis.validators._decision_validator_helpers.get_llm_client_for_task",
        return_value=packed_client,
    ):
        assert (await audit_charts_batch(items[:1], settings={"llm": {"default_model": "x"}}))["EURUSD"][
            "status"
        ] == "audited"
    with patch(
        "monika.application.analysis.validators._decision_validator_helpers.get_llm_client_for_task",
        return_value=SimpleNamespace(supports_native_decisions=False),
    ):
        assert (await audit_charts_batch(items[:1], settings={"llm": {"default_model": "x"}}))["EURUSD"][
            "status"
        ] == "skipped_no_vision_client"
    with patch(
        "monika.application.analysis.validators._decision_validator_helpers.get_llm_client_for_task",
        side_effect=RuntimeError("none"),
    ):
        assert (await audit_charts_batch(items[:1], settings={"llm": {"default_model": "x"}}))["EURUSD"][
            "status"
        ] == "skipped_no_vision_client"


@pytest.mark.asyncio
async def test_macro_council_and_investment_judge_phase2_wiring() -> None:
    # 1. evaluate_debate FAST_REJECT via deterministic crowding check (0ms, no judge LLM call!)
    judge_cli = SimpleNamespace(generate_content=AsyncMock())
    fast_rej = await evaluate_debate(
        judge_cli,
        "EURUSD",
        {"decision": "buy", "retail_same_side_crowding_pct": 89.0},
        {"strength_score": 8},
        {"risk_severity": 4},
    )
    assert fast_rej["final_decision"] == "avoid"
    assert fast_rej["cascade_tier"] == "FAST_REJECT"
    judge_cli.generate_content.assert_not_awaited()

    # 2. evaluate_debate LOW_THINKING branch attaches telemetry & forwards clean verdict
    judge_cli.generate_content = AsyncMock(
        return_value='{"final_decision": "buy", "risk_multiplier": 0.8, "reason": "Clean trend"}'
    )
    with patch(
        "monika.application.analysis.debate.investment_judge.audit_debate_evidence",
        AsyncMock(return_value={"cascade_tier": "LOW_THINKING", "approved": True, "p_ens": 0.1, "jsd": 0.02}),
    ):
        low_res = await evaluate_debate(
            judge_cli,
            "EURUSD",
            {"decision": "buy"},
            {"strength_score": 8},
            {"risk_severity": 3},
        )
    assert low_res["cascade_tier"] == "LOW_THINKING" and low_res["final_decision"] == "buy"

    # 3. MacroCouncilRunner ZOMA veto, down_weight & DebateEvidenceAuditor FAST_REJECT / LOW_THINKING
    runner = MacroCouncilRunner(
        settings={"trading": {"risk": {"ai_council_max_concurrent": 8}}},
        model_gateway=MagicMock(),
        analysis_data=MagicMock(),
        macro_data=MagicMock(),
    )
    base_g = {
        "symbol": "DE30",
        "asset_class": "Indices",
        "archetype_id": "A1",
        "direction": "BUY",
        "entry_price": 20000.0,
        "stop_loss": 19800.0,
        "take_profit": 20300.0,
        "p_cal": 0.65,
        "ev_positive": True,
        "macro_regime": "RISK_ON",
        "macro_tailwind_score": 3,
        "macro_risk_score": 1,
        "allowed_tw_tags": ["TW_LIQUIDITY_EXPANDING"],
        "allowed_rk_tags": [],
        "trailing_override": {"mode": "fixed_horizon"},
    }
    now = datetime(2026, 8, 1, 12, 0, tzinfo=timezone.utc)
    z_veto = await runner.evaluate_candidate(
        {**base_g, "_zoma_audit": {"advisory_action": "veto"}}, decision_time_utc=now
    )
    assert z_veto["approved"] is False and z_veto["reason"] == "zoma_visual_defect_veto"

    # Debate FAST_REJECT after adjudicator approve
    with (
        patch.object(runner, "_get_or_compute_stage1", AsyncMock(return_value={"regime": "RISK_ON"})),
        patch.object(
            runner,
            "_invoke_role_json",
            AsyncMock(side_effect=[{"ok": 1}, {"ok": 2}, {"ok": 3}, {"proceed_to_debate": True}]),
        ),
        patch(
            "monika.application.analysis.council.macro_council_runner.validate_zero_hallucination_payload",
            return_value=(True, 0, 0, "ok"),
        ),
    ):
        rej_fast = await runner.evaluate_candidate({**base_g, "vpin": 0.92}, decision_time_utc=now)
    assert rej_fast["approved"] is False and "debate_auditor_fast_reject:vpin_toxicity_ge_0_80" == rej_fast["reason"]

    # ZOMA down_weight + LOW_THINKING approval path
    with (
        patch.object(runner, "_get_or_compute_stage1", AsyncMock(return_value={"regime": "RISK_ON"})),
        patch.object(
            runner,
            "_invoke_role_json",
            AsyncMock(
                side_effect=[
                    {"ok": 1},
                    {"ok": 2},
                    {"ok": 3},
                    {"proceed_to_debate": True},
                    {"side": "BULL"},
                    {"side": "BEAR"},
                    {"judge_decision": "APPROVE", "judge_tier": "HIGH", "key_evidence": ["A", "B"], "rationale": "Go"},
                ]
            ),
        ),
        patch(
            "monika.application.analysis.council.macro_council_runner.validate_zero_hallucination_payload",
            return_value=(True, 0, 0, "ok"),
        ),
        patch(
            "monika.application.analysis.council.macro_council_runner.audit_debate_evidence",
            AsyncMock(return_value={"cascade_tier": "LOW_THINKING", "approved": True}),
        ),
    ):
        dw_ok = await runner.evaluate_candidate(
            {**base_g, "_zoma_audit": {"advisory_action": "down_weight", "recommended_risk_multiplier": 0.4}},
            decision_time_utc=now,
        )
    assert dw_ok["approved"] is True and dw_ok["judge_tier_mult"] == 0.4

    with (
        patch.object(runner, "_get_or_compute_stage1", AsyncMock(return_value={"regime": "RISK_ON"})),
        patch.object(
            runner,
            "_invoke_role_json",
            AsyncMock(
                side_effect=[
                    {"ok": 1},
                    {"ok": 2},
                    {"ok": 3},
                    {"proceed_to_debate": True},
                    {"side": "BULL"},
                    {"side": "BEAR"},
                    {"judge_decision": "APPROVE", "judge_tier": "HIGH", "key_evidence": ["A", "B"], "rationale": "Go"},
                ]
            ),
        ),
        patch(
            "monika.application.analysis.council.macro_council_runner.validate_zero_hallucination_payload",
            return_value=(True, 0, 0, "ok"),
        ),
        patch(
            "monika.application.analysis.council.macro_council_runner.audit_debate_evidence",
            AsyncMock(return_value={"cascade_tier": "LOW_THINKING", "approved": True}),
        ),
    ):
        dw_invalid = await runner.evaluate_candidate(
            {**base_g, "_zoma_audit": {"advisory_action": "down_weight", "recommended_risk_multiplier": None}},
            decision_time_utc=now,
        )
    assert dw_invalid["approved"] is True and dw_invalid["judge_tier_mult"] == 1.0

    # run_cycle bar fetch exception + ZOMA batch integration success & fallback
    runner.analysis_data.get_ohlcv_bars = AsyncMock(side_effect=RuntimeError("bar err"))
    with (
        patch(
            "monika.application.analysis.council.macro_council_runner.build_grounding_packet",
            AsyncMock(
                side_effect=[
                    {**base_g, "hard_veto": True},
                    {**base_g, "symbol": "XAUUSD"},
                    {**base_g, "symbol": "GBPUSD"},
                    {**base_g, "symbol": "USDJPY"},
                    {**base_g, "symbol": "EURUSD"},
                    {**base_g, "symbol": "AUDUSD"},
                ]
            ),
        ),
        patch.object(
            runner, "evaluate_candidate", AsyncMock(return_value={**base_g, "approved": False, "reason": "test"})
        ),
    ):
        cyc = await runner.run_cycle(symbols=["A", "B", "C", "D", "E", "F"], decision_time_utc=now)
    assert cyc["status"] == "completed"

    runner.analysis_data.get_ohlcv_bars = AsyncMock(return_value=_sample_ohlcv(5))
    five_pkts = [{**base_g, "symbol": s} for s in ("XAUUSD", "EURUSD", "GBPUSD", "USDJPY", "AUDUSD")]
    with (
        patch(
            "monika.application.analysis.council.macro_council_runner.build_grounding_packet",
            AsyncMock(side_effect=five_pkts),
        ),
        patch(
            "monika.application.analysis.council.macro_council_runner.audit_charts_batch",
            AsyncMock(return_value={"XAUUSD": {"advisory_action": "pass"}}),
        ) as mock_zoma,
        patch.object(
            runner, "evaluate_candidate", AsyncMock(return_value={**base_g, "approved": False, "reason": "ok"})
        ),
    ):
        cyc_z = await runner.run_cycle(symbols=[p["symbol"] for p in five_pkts], decision_time_utc=now)
    assert cyc_z["status"] == "completed"
    assert len(mock_zoma.call_args[0][0]) == 4
