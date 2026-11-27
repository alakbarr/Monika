"""Comprehensive branch & statement coverage suite for analysis/debate/."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.analysis.debate.adjustment_validator import validate_and_apply_judge_adjustments
from monika.application.analysis.debate.aggressive_risk_llm import analyze_risk_aggressive_llm
from monika.application.analysis.debate.bear_analyst import generate_bear_dissent, generate_bear_rebuttal
from monika.application.analysis.debate.blackboard import DebateBlackboard
from monika.application.analysis.debate.bull_analyst import generate_bull_advocacy, generate_bull_rebuttal
from monika.application.analysis.debate.conservative_risk_llm import analyze_risk_conservative_llm
from monika.application.analysis.debate.deterministic_risk import (
    analyze_risk_aggressive,
    analyze_risk_conservative,
    analyze_risk_neutral,
    make_portfolio_decision_deterministic,
)
from monika.application.analysis.debate.exact_decimal_math import (
    exact_price_deviation_pct,
    exact_rr_ratio,
    safe_evaluate_math_expression,
    to_exact_decimal,
)
from monika.application.analysis.debate.fact_sheet import build_fact_sheet
from monika.application.analysis.debate.investment_judge import (
    compress_debate_trajectory,
    evaluate_debate,
    resolve_regime_weights,
)
from monika.application.analysis.debate.judge_harness import execute_two_phase_judge
from monika.application.analysis.debate.macro_bear_analyst import run_bear_analyst
from monika.application.analysis.debate.macro_bull_analyst import run_bull_analyst
from monika.application.analysis.debate.macro_debate_validator import normalize_winner, validate_macro_judge_output
from monika.application.analysis.debate.macro_judge import run_macro_judge
from monika.application.analysis.debate.multi_persona_risk_llm import analyze_risk_multi_persona_llm
from monika.application.analysis.debate.neutral_risk_llm import analyze_risk_neutral_llm
from monika.application.analysis.debate.portfolio_manager import evaluate_portfolio_impact, make_portfolio_decision
from monika.application.bootstrap import ensure_infra_ports_registered
from monika.domain.ports.analysis_repository import register_analysis_data_port_factory
from monika.domain.ports.macro_data_port import register_macro_data_port_factory


def _restore_infra_ports() -> None:
    ensure_infra_ports_registered()


# ---------------------------------------------------------------------------
# exact_decimal_math
# ---------------------------------------------------------------------------


def test_exact_decimal_math_all_branches() -> None:
    assert to_exact_decimal(Decimal("1.5")) == Decimal("1.5")
    with pytest.raises(ValueError):
        to_exact_decimal(None)
    with pytest.raises(ValueError):
        to_exact_decimal("not-a-number")

    assert safe_evaluate_math_expression("+2.5 - -1.5") == Decimal("4.0")
    assert safe_evaluate_math_expression("10 % 3") == Decimal("1")
    with pytest.raises(ValueError):
        safe_evaluate_math_expression("   ")
    with pytest.raises(ValueError):
        safe_evaluate_math_expression("1 +")
    with pytest.raises(ValueError):
        safe_evaluate_math_expression("True + 1")
    with pytest.raises(ValueError):
        safe_evaluate_math_expression("2 // 1")
    with pytest.raises(ValueError):
        safe_evaluate_math_expression("~1")
    with pytest.raises(ValueError):
        safe_evaluate_math_expression("foo")
    with pytest.raises(ZeroDivisionError):
        safe_evaluate_math_expression("1 / 0")

    assert exact_rr_ratio(100, 95, 110) == Decimal("2")
    with pytest.raises(ValueError):
        exact_rr_ratio(100, 100, 110)

    assert exact_price_deviation_pct(105, 100) == Decimal("5")
    with pytest.raises(ValueError):
        exact_price_deviation_pct(105, 0)


# ---------------------------------------------------------------------------
# deterministic_risk
# ---------------------------------------------------------------------------


def test_deterministic_risk_all_branches() -> None:
    c_veto = analyze_risk_conservative(
        {
            "actual_risk_state": {"daily_pnl_pct": -2.0, "open_positions": 3, "portfolio_heat_pct": 3.5},
            "confluence_score": 8,
        }
    )
    assert c_veto["veto_trade"] is True
    assert c_veto["recommended_multiplier"] == 0.0

    c_high = analyze_risk_conservative({"actual_risk_state": {}, "confluence_score": 10})
    assert c_high["veto_trade"] is False and c_high["recommended_multiplier"] == 0.9

    c_low = analyze_risk_conservative({"actual_risk_state": {"portfolio_heat_pct": 1.0}, "confluence_score": 7})
    assert c_low["recommended_multiplier"] == 0.7

    a_veto = analyze_risk_aggressive(
        {
            "actual_risk_state": {"daily_pnl_pct": -3.5, "open_positions": 5},
            "rr_ratio": 1.0,
            "sl_beyond_structure": False,
            "confluence_score": 4,
        }
    )
    assert a_veto["veto_trade"] is True and a_veto["recommended_multiplier"] == 0.0

    a_none = analyze_risk_aggressive({"rr_ratio": None, "sl_beyond_structure": True, "confluence_score": 9})
    assert a_none["veto_trade"] is True

    a_ok = analyze_risk_aggressive({"rr_ratio": 2.0, "sl_beyond_structure": True, "confluence_score": 9})
    assert a_ok["veto_trade"] is False and a_ok["recommended_multiplier"] == 1.6
    a_std = analyze_risk_aggressive({"rr_ratio": 2.0, "sl_beyond_structure": True, "confluence_score": 7})
    assert a_std["recommended_multiplier"] == 1.0

    n_veto = analyze_risk_neutral(
        {
            "actual_risk_state": {"portfolio_heat_pct": 4.5, "daily_pnl_pct": -2.0, "open_positions": 3},
            "confluence_score": 7,
            "rr_ratio": None,
        }
    )
    assert n_veto["veto_trade"] is True and n_veto["recommended_multiplier"] == 0.0

    n_ok = analyze_risk_neutral(
        {
            "actual_risk_state": {"portfolio_heat_pct": 4.5, "daily_pnl_pct": -1.2, "open_positions": 2},
            "confluence_score": 9,
            "rr_ratio": 1.8,
        }
    )
    assert n_ok["veto_trade"] is False and n_ok["recommended_multiplier"] == 0.65

    pm_cons = make_portfolio_decision_deterministic(
        {"conservative": {"veto_trade": True, "recommended_multiplier": 0.0}}
    )
    assert pm_cons["approval"] is False

    pm_two = make_portfolio_decision_deterministic(
        {
            "conservative": {"veto_trade": False, "recommended_multiplier": 0.7},
            "aggressive": {"veto_trade": True, "recommended_multiplier": 0.0},
            "neutral": {"veto_trade": True, "recommended_multiplier": 0.0},
        }
    )
    assert pm_two["approval"] is False and pm_two["recommended_risk_multiplier"] == 0.0

    pm_ok = make_portfolio_decision_deterministic(
        {
            "conservative": {"veto_trade": False, "recommended_multiplier": 0.7},
            "aggressive": {"veto_trade": False, "recommended_multiplier": 1.3},
            "neutral": {"veto_trade": False, "recommended_multiplier": 1.0},
        }
    )
    assert pm_ok["approval"] is True and pm_ok["recommended_risk_multiplier"] == 1.0


# ---------------------------------------------------------------------------
# blackboard
# ---------------------------------------------------------------------------


def test_blackboard_all_branches() -> None:
    assert DebateBlackboard.extract_claim_metadata(None) == ([], [])
    lvls, trigs = DebateBlackboard.extract_claim_metadata(
        {
            "key_levels": ["1.0800", "bad-float"],
            "invalidation_price": "1.0750",
            "falsification_triggers": ["Break 1.0750", ""],
        }
    )
    assert lvls == [1.08, 1.075]
    assert trigs == ["Break 1.0750"]

    lvls_dup, trigs_str = DebateBlackboard.extract_claim_metadata(
        {
            "key_levels": [1.08],
            "invalidation_price": "1.08",
            "invalidation_trigger": "   ",
        }
    )
    assert lvls_dup == [1.08]
    assert trigs_str == []

    _, trigs_nonempty = DebateBlackboard.extract_claim_metadata(
        {
            "invalidation_price": "bad",
            "bull_thesis": "Support at 1.0850 and 1.0850",
            "key_catalysts": ["Target 1.0950", 1234],
            "invalidation_trigger": "Close below 1.0800",
        }
    )
    assert trigs_nonempty == ["Close below 1.0800"]

    for sym, pair_b, pair_br in [
        ("USDJPY", [150.0, 151.0], [150.01]),
        ("XAUUSD", [2300.0], [2300.1]),
        ("BTCUSD", [65000.0], [65000.5]),
        ("XBRUSD", [80.0], [80.005]),
    ]:
        bb = DebateBlackboard(sym)
        assert bb.extract_sparse_contradictions() == []
        bb.add_bull_thesis("bull", claim_dict={"key_levels": pair_b, "falsification_triggers": ["b_trig"]})
        bb.add_bear_thesis("bear", claim_dict={"key_levels": pair_br, "falsification_triggers": ["br_trig"]})
        cons = bb.extract_sparse_contradictions()
        assert any(c["type"] == "contested_price_levels" for c in cons)
        summary = bb.render_sparse_summary()
        assert "CONTESTED" in summary.upper()
        assert bb.to_dict()["symbol"] == sym

    bb_bad = DebateBlackboard("EURUSD")
    bb_bad.bull_claims.append({"thesis": "t", "key_levels": ["bad", 1.1000, 1.1001], "confidence": 0.6})
    bb_bad.bear_claims.append({"thesis": "t", "key_levels": ["bad", 1.1000, 1.2500], "confidence": 0.4})
    cons_bad = bb_bad.extract_sparse_contradictions()
    assert len(cons_bad) == 2

    bb_no_match = DebateBlackboard("EURUSD")
    bb_no_match.add_bull_thesis("b", key_levels=[1.1000], confidence=0.5, falsification_triggers=[])
    bb_no_match.add_bear_thesis("br", key_levels=[1.3000], confidence=0.5, falsification_triggers=[])
    assert len(bb_no_match.extract_sparse_contradictions()) == 1


# ---------------------------------------------------------------------------
# macro_debate_validator
# ---------------------------------------------------------------------------


def test_macro_debate_validator_all_branches() -> None:
    assert normalize_winner("") == "TIE"
    assert normalize_winner("bull") == "RISK_ON_USD_BEAR"

    res_bad_vals = validate_macro_judge_output(
        {
            "winner": "BULL",
            "dxy_bias": "SIDEWAYS",
            "risk_asset_bias": "INVALID",
            "bull_arguments_score": "bad",
            "bear_arguments_score": "bad",
        }
    )
    assert res_bad_vals["dxy_bias"] == "NEUTRAL"
    assert res_bad_vals["risk_asset_bias"] == "NEUTRAL"
    assert res_bad_vals["escalation_required"] is True

    res_score_inv = validate_macro_judge_output(
        {
            "winner": "BEAR",
            "dxy_bias": "BULLISH",
            "risk_asset_bias": "BEARISH",
            "bull_arguments_score": 8,
            "bear_arguments_score": 4,
        }
    )
    assert res_score_inv["internal_hallucination_detected"] is True

    res_ro_exc = validate_macro_judge_output(
        {
            "winner": "RISK_ON_USD_BEAR",
            "dxy_bias": "BULLISH",
            "risk_asset_bias": "BULLISH",
            "bull_arguments_score": 8,
            "bear_arguments_score": 4,
            "rationale": "Strong US exceptionalism and yield spread",
        }
    )
    assert res_ro_exc["winner"] == "US_EXCEPTIONALISM"

    res_ro_inv = validate_macro_judge_output(
        {
            "winner": "RISK_ON_USD_BEAR",
            "dxy_bias": "BULLISH",
            "risk_asset_bias": "BEARISH",
            "bull_arguments_score": 8,
            "bear_arguments_score": 4,
            "rationale": "Plain rally",
        }
    )
    assert res_ro_inv["internal_hallucination_detected"] is True

    res_ro_dxy = validate_macro_judge_output(
        {
            "winner": "RISK_ON_USD_BEAR",
            "dxy_bias": "BULLISH",
            "risk_asset_bias": "NEUTRAL",
            "bull_arguments_score": 8,
            "bear_arguments_score": 4,
        }
    )
    assert res_ro_dxy["internal_hallucination_detected"] is True

    res_rf_stag = validate_macro_judge_output(
        {
            "winner": "RISK_OFF_USD_BULL",
            "dxy_bias": "BEARISH",
            "risk_asset_bias": "BEARISH",
            "bull_arguments_score": 4,
            "bear_arguments_score": 8,
            "rationale": "Global stagflation pressure",
        }
    )
    assert res_rf_stag["winner"] == "STAGFLATION"

    res_rf_inv_dxy = validate_macro_judge_output(
        {
            "winner": "RISK_OFF_USD_BULL",
            "dxy_bias": "BEARISH",
            "risk_asset_bias": "BEARISH",
            "bull_arguments_score": 4,
            "bear_arguments_score": 8,
            "rationale": "Nothing special",
        }
    )
    assert res_rf_inv_dxy["internal_hallucination_detected"] is True

    res_rf_inv = validate_macro_judge_output(
        {
            "winner": "RISK_OFF_USD_BULL",
            "dxy_bias": "BULLISH",
            "risk_asset_bias": "BULLISH",
            "bull_arguments_score": 4,
            "bear_arguments_score": 8,
        }
    )
    assert res_rf_inv["internal_hallucination_detected"] is True

    res_us_ok = validate_macro_judge_output(
        {
            "winner": "US_EXCEPTIONALISM",
            "dxy_bias": "BULLISH",
            "risk_asset_bias": "BULLISH",
            "bull_arguments_score": 7,
            "bear_arguments_score": 5,
        }
    )
    assert res_us_ok["internal_hallucination_detected"] is False

    res_st_ok = validate_macro_judge_output(
        {
            "winner": "STAGFLATION",
            "dxy_bias": "NEUTRAL",
            "risk_asset_bias": "BEARISH",
            "bull_arguments_score": 4,
            "bear_arguments_score": 8,
        }
    )
    assert res_st_ok["internal_hallucination_detected"] is False

    res_rf_dxy = validate_macro_judge_output(
        {
            "winner": "RISK_OFF_USD_BULL",
            "dxy_bias": "BEARISH",
            "risk_asset_bias": "NEUTRAL",
            "bull_arguments_score": 4,
            "bear_arguments_score": 8,
        }
    )
    assert res_rf_dxy["internal_hallucination_detected"] is True

    res_us_inv = validate_macro_judge_output(
        {
            "winner": "US_EXCEPTIONALISM",
            "dxy_bias": "BEARISH",
            "risk_asset_bias": "BULLISH",
            "bull_arguments_score": 7,
            "bear_arguments_score": 5,
        }
    )
    assert res_us_inv["internal_hallucination_detected"] is True

    res_st_inv = validate_macro_judge_output(
        {
            "winner": "STAGFLATION",
            "dxy_bias": "NEUTRAL",
            "risk_asset_bias": "BULLISH",
            "bull_arguments_score": 4,
            "bear_arguments_score": 8,
        }
    )
    assert res_st_inv["internal_hallucination_detected"] is True


# ---------------------------------------------------------------------------
# Risk LLMs & Portfolio Manager
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_risk_llms_and_pm_all_branches() -> None:
    client = MagicMock()

    # Aggressive Jev buckets
    for bucket, exp_mult, veto in [
        ("MAXIMUM", 2.0, False),
        ("AGGRESSIVE", 1.5, False),
        ("STANDARD", 1.0, False),
        ("REDUCED", 0.75, False),
        ("UNKNOWN", 1.0, False),
        ("MAXIMUM", 0.0, True),
    ]:
        client.generate_content = AsyncMock(
            return_value={
                "_decision_model": True,
                "veto_trade": veto,
                "recommended_multiplier_bucket": bucket,
                "risk_profile_assessment": "YES",
            }
        )
        out = await analyze_risk_aggressive_llm(client, "EURUSD", {"decision": "buy"})
        assert out["recommended_multiplier"] == exp_mult

    # Non-empty custom assessment + out-of-range warning + non-dict parse fail
    client.generate_content = AsyncMock(
        return_value={"_decision_model": True, "veto_trade": False, "risk_profile_assessment": "Kept text"}
    )
    assert (await analyze_risk_aggressive_llm(client, "EURUSD", {}))["risk_profile_assessment"] == "Kept text"
    client.generate_content = AsyncMock(return_value={"veto_trade": False, "recommended_multiplier": 3.0})
    assert (await analyze_risk_aggressive_llm(client, "EURUSD", {}))["recommended_multiplier"] == 3.0
    client.generate_content = AsyncMock(return_value=[1, 2])
    assert (await analyze_risk_aggressive_llm(client, "EURUSD", {}))["parse_error"] is True

    # Conservative Decision Model & fail-closed
    for resp, exp_mult, exp_veto in [
        ({"_decision_model": True, "risk_level": "CRITICAL", "veto_trade": False}, 0.0, True),
        (
            {"_decision_model": True, "recommended_multiplier_bucket": "MINIMAL", "risk_profile_assessment": "NO"},
            0.4,
            False,
        ),
        (
            {"_decision_model": True, "recommended_multiplier_bucket": "STANDARD", "risk_profile_assessment": "Valid"},
            0.7,
            False,
        ),
        ({"_decision_model": True, "recommended_multiplier_bucket": "NORMAL"}, 1.0, False),
        ({"_decision_model": True, "recommended_multiplier_bucket": "OTHER"}, 0.5, False),
        ({"veto_trade": False, "recommended_multiplier": 2.5}, 2.5, False),
    ]:
        client.generate_content = AsyncMock(return_value=resp)
        out = await analyze_risk_conservative_llm(client, "EURUSD", {})
        assert out["recommended_multiplier"] == exp_mult
        assert out["veto_trade"] is exp_veto

    for bad_resp in ["", [1, 2]]:
        client.generate_content = AsyncMock(return_value=bad_resp)
        assert (await analyze_risk_conservative_llm(client, "EURUSD", {}))["parse_error"] is True

    # Neutral Decision Model & fail-closed
    for resp, exp_mult, exp_veto in [
        (
            {
                "_decision_model": True,
                "overall_approval": "approve",
                "timing_acceptable": True,
                "position_sizing_appropriate": True,
            },
            1.0,
            False,
        ),
        (
            {
                "_decision_model": True,
                "overall_approval": "approve",
                "timing_acceptable": True,
                "position_sizing_appropriate": False,
                "risk_profile_assessment": "Custom",
            },
            0.85,
            False,
        ),
        (
            {"_decision_model": True, "overall_approval": "approve_with_reduced_size", "timing_acceptable": True},
            0.70,
            False,
        ),
        ({"_decision_model": True, "overall_approval": "defer", "timing_acceptable": True}, 0.50, False),
        ({"_decision_model": True, "overall_approval": "reject", "timing_acceptable": True}, 0.40, True),
        ({"veto_trade": False, "recommended_multiplier": 2.5}, 2.5, False),
    ]:
        client.generate_content = AsyncMock(return_value=resp)
        out = await analyze_risk_neutral_llm(client, "EURUSD", {})
        assert out["recommended_multiplier"] == exp_mult
        assert out["veto_trade"] is exp_veto

    client.generate_content = AsyncMock(return_value=[1])
    assert (await analyze_risk_neutral_llm(client, "EURUSD", {}))["parse_error"] is True

    # Multi-persona batch LLM
    client.generate_content = AsyncMock(return_value={"conservative": "not-dict", "aggressive": {"veto_trade": False}})
    mp_ok = await analyze_risk_multi_persona_llm(client, "EURUSD", {"k": 1})
    assert mp_ok["conservative"]["veto_trade"] is True
    assert mp_ok["aggressive"]["recommended_multiplier"] == 0.9

    client.generate_content = AsyncMock(
        return_value=json.dumps(
            {
                "conservative": {"veto_trade": False, "recommended_multiplier": 0.5, "risk_profile_assessment": "ok"},
                "aggressive": {"veto_trade": False, "recommended_multiplier": 1.2, "risk_profile_assessment": "ok"},
                "neutral": {"veto_trade": False, "recommended_multiplier": 0.8, "risk_profile_assessment": "ok"},
            }
        )
    )
    mp_str = await analyze_risk_multi_persona_llm(client, "EURUSD", {"k": 1})
    assert mp_str["neutral"]["recommended_multiplier"] == 0.8

    for bad_mp in [None, ["bad"]]:
        client.generate_content = AsyncMock(return_value=bad_mp)
        mp_err = await analyze_risk_multi_persona_llm(client, "EURUSD", {})
        assert mp_err["neutral"]["veto_trade"] is True and mp_err["neutral"]["recommended_multiplier"] == 0.0

    # Portfolio manager
    client.generate_content = AsyncMock(return_value={"extra": 1})
    pm_defaults = await make_portfolio_decision(client, "EURUSD", {}, None)
    assert pm_defaults["approval"] is False and pm_defaults["reason"] == "LLM portfolio decision"

    pm_impact_ok = await evaluate_portfolio_impact(client, "EURUSD")
    assert pm_impact_ok["approval"] is False

    client.generate_content = AsyncMock(return_value=None)
    pm_impact_err = await evaluate_portfolio_impact(client, {"symbol": "GBPUSD"})
    assert pm_impact_err["parse_error"] is True and "Fail-closed" in pm_impact_err["reason"]


# ---------------------------------------------------------------------------
# Bull / Bear Analysts + Macro Bull / Bear + Macro Judge + Judge Harness
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_bull_bear_and_macro_analysts_branches() -> None:
    ensure_infra_ports_registered()
    client = MagicMock()
    client.model = "gemini-3.5-flash"
    client.provider_name = "gemini"

    # Bull & Bear in SELL mode + Rebuttals (success & parse failures)
    with patch(
        "monika.application.analysis.debate.bull_analyst.invoke_validated_json_with_repair",
        new_callable=AsyncMock,
    ) as m_bull:
        m_bull.return_value = {"bull_thesis": "Counter", "strength_score": 6, "evidence_cited": ["a", "b"]}
        res_b = await generate_bull_advocacy(client, "EURUSD", {"decision": "sell"}, {"fs": 1})
        assert res_b["strength_score"] == 6

        m_bull.return_value = {"error": "bad json"}
        res_b_err = await generate_bull_advocacy(client, "EURUSD", {"decision": "sell"}, {})
        assert res_b_err["parse_error"] is True

        m_bull.return_value = {"rebuttal_thesis": "Refuted", "rebuttal_strength": 8, "rebuttal_evidence": ["x", "y"]}
        assert (await generate_bull_rebuttal(client, "EURUSD", {"decision": "buy"}, {}, {}, {}))[
            "rebuttal_strength"
        ] == 8
        m_bull.return_value = None
        assert (await generate_bull_rebuttal(client, "EURUSD", {"decision": "buy"}, {}, {}, {}))["parse_error"] is True

    with patch(
        "monika.application.analysis.debate.bear_analyst.invoke_validated_json_with_repair",
        new_callable=AsyncMock,
    ) as m_bear:
        m_bear.return_value = {"bear_dissent": "Defend", "risk_severity": 7, "evidence_cited": ["a", "b"]}
        res_br = await generate_bear_dissent(client, "EURUSD", {"decision": "sell"}, {}, {}, rebuttal={"x": 1})
        assert res_br["risk_severity"] == 7

        m_bear.return_value = {"error": "bad json"}
        assert (await generate_bear_dissent(client, "EURUSD", {"decision": "sell"}, {}, {}))["parse_error"] is True

        m_bear.return_value = {
            "rebuttal_thesis": "Short intact",
            "rebuttal_strength": 7,
            "rebuttal_evidence": ["a", "b"],
        }
        assert (await generate_bear_rebuttal(client, "EURUSD", {"decision": "sell"}, {}, {}, {}))[
            "rebuttal_strength"
        ] == 7
        m_bear.return_value = None
        assert (await generate_bear_rebuttal(client, "EURUSD", {"decision": "sell"}, {}, {}, {}))["parse_error"] is True

    # Macro Bull & Macro Bear fallback get_client + generate fallback
    macro_client = MagicMock()
    macro_client.max_tokens = 1024
    macro_client.classify_json = AsyncMock(return_value={})
    macro_client.generate = AsyncMock(return_value="Fallback prose")

    def _fallback_client(role: str, settings=None):
        if role in ("debate_bull", "debate_bear", "debate_judge"):
            raise RuntimeError("unconfigured")
        return macro_client

    with (
        patch(
            "monika.application.analysis.debate.macro_bull_analyst.get_client_for_task", side_effect=_fallback_client
        ),
        patch(
            "monika.application.analysis.debate.macro_bear_analyst.get_client_for_task", side_effect=_fallback_client
        ),
    ):
        mbull_ok = await run_bull_analyst("ctx", {})
        assert mbull_ok["degraded_fallback"] is True and mbull_ok["bull_thesis"] == "Fallback prose"
        mbear_ok = await run_bear_analyst("ctx", {})
        assert mbear_ok["degraded_fallback"] is True and mbear_ok["bear_thesis"] == "Fallback prose"

        macro_client.generate = AsyncMock(side_effect=RuntimeError("gen fail"))
        assert (await run_bull_analyst("ctx", {}))["strength_score"] == 1
        assert (await run_bear_analyst("ctx", {}))["strength_score"] == 1

    # Judge Harness all branches
    ok_client = MagicMock()
    ok_client.run_tool_agent = AsyncMock(return_value=None)
    ok_client.classify_json = AsyncMock(return_value='{"winner": "TIE", "bull_arguments_score": 5}')
    res_jh_str = await execute_two_phase_judge(
        client=ok_client,
        system_prompt="sys",
        user_prompt="usr",
        agentic_prompt="ag",
        schema={},
        required_keys=("winner", "bull_arguments_score"),
        stage_name="s",
        is_agentic=True,
        tool_executor=MagicMock(),
        tools=[{"name": "t"}],
        max_tokens=512,
    )
    assert res_jh_str == {"winner": "TIE", "bull_arguments_score": 5}

    with patch("monika.application.analysis.debate.judge_harness.UnifiedAgentLoop") as mock_loop_cls:
        inst = MagicMock()
        inst.run_loop = AsyncMock(return_value={"final_text": '{"winner": "BULL", "bull_arguments_score": 8}'})
        mock_loop_cls.return_value = inst
        mock_loop_cls._get_real_client_method = lambda c, m: getattr(c, m, None)
        res_ag_early = await execute_two_phase_judge(
            client=ok_client,
            system_prompt="sys",
            user_prompt="usr",
            agentic_prompt="ag",
            schema={},
            required_keys=("winner", "bull_arguments_score"),
            stage_name="s",
            is_agentic=True,
            tool_executor=MagicMock(),
            tools=[{"name": "t"}],
        )
        assert res_ag_early["winner"] == "BULL"

        inst.run_loop = AsyncMock(return_value={"final_text": ""})
        ok_client.classify_json = None
        ok_client.generate_content = AsyncMock(return_value={"winner": "BEAR", "bull_arguments_score": 3})
        res_gen_dict = await execute_two_phase_judge(
            client=ok_client,
            system_prompt="sys",
            user_prompt="usr",
            agentic_prompt="ag",
            schema={},
            required_keys=("winner", "bull_arguments_score"),
            stage_name="s",
            is_agentic=True,
            tool_executor=MagicMock(),
            tools=[{"name": "t"}],
            max_tokens=256,
        )
        assert res_gen_dict["winner"] == "BEAR"

        inst.run_loop = AsyncMock(side_effect=RuntimeError("loop down"))
        ok_client.generate_content = AsyncMock(side_effect=[RuntimeError("err1"), RuntimeError("err2")])
        with patch("asyncio.sleep", new_callable=AsyncMock):
            res_exhaust = await execute_two_phase_judge(
                client=ok_client,
                system_prompt="sys",
                user_prompt="usr",
                agentic_prompt="ag",
                schema={},
                required_keys=("winner",),
                stage_name="s",
                is_agentic=True,
                tool_executor=MagicMock(),
                tools=[{"name": "t"}],
                max_attempts=2,
            )
            assert res_exhaust is None

    # Macro Judge branches: skill runtime fallback + agentic + degraded + None result
    fake_skills_rt = MagicMock()
    fake_skills_rt.load_skill_content.return_value = ""
    fake_tool_exec = MagicMock()
    with (
        patch("monika.application.analysis.debate.macro_judge.get_client_for_task", side_effect=_fallback_client),
        patch(
            "monika.application.skills.unified_runtime.get_skills_runtime",
            side_effect=[fake_skills_rt, RuntimeError("no skill")],
        ),
        patch(
            "monika.application.analysis.debate.macro_judge.execute_two_phase_judge",
            new_callable=AsyncMock,
        ) as m_exec,
    ):
        m_exec.return_value = {
            "winner": "RISK_ON_USD_BEAR",
            "bull_arguments_score": 7,
            "bear_arguments_score": 4,
            "escalation_required": False,
        }
        res_mj_deg = await run_macro_judge(
            {"is_fallback": True},
            {"bear_thesis": "x"},
            "ctx",
            {"analysis": {"agentic": {"enabled": True}}},
            tool_executor=fake_tool_exec,
        )
        assert res_mj_deg["escalation_required"] is True

        m_exec.return_value = None
        res_mj_none = await run_macro_judge("bull", "bear", "ctx", {})
        assert res_mj_none["winner"] == "TIE" and res_mj_none["escalation_required"] is True


# ---------------------------------------------------------------------------
# investment_judge
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_investment_judge_all_branches() -> None:
    ensure_infra_ports_registered()
    # resolve_regime_weights nested fact_sheet + bad vix
    rw = resolve_regime_weights(
        {"vix": "bad"},
        fact_sheet={"fact_sheet": {"regime_classification": "BULLISH_IMPULSE_BREAKOUT"}},
    )
    assert rw["detected_regime"] == "trending"
    rw_un = resolve_regime_weights({})
    assert rw_un["detected_regime"] == "unknown"

    # compress_debate_trajectory & _snap_boundary punctuation + no-punct truncation
    long_punct = ("word " * 120) + ". tail content ignored here " * 20
    long_nopunct = "A" * 1200
    comp = compress_debate_trajectory(
        {"p": long_punct, "np": long_nopunct, "lst": [42], "s": "short"},
        max_text_len=800,
    )
    assert "[compacted]" in comp["p"] and "... [compacted]" in comp["np"] and comp["lst"] == [42]

    client = MagicMock()
    client.model = "gemini-3.5-flash"
    client.provider_name = "gemini"

    # Missing bull / bear / context + degraded input
    assert (await evaluate_debate(client, "EURUSD", {}, None, {}))["fail_closed_triggered"] is True
    assert (await evaluate_debate(client, "EURUSD", {"decision": "buy"}, {"ok": 1}, None))[
        "fail_closed_triggered"
    ] is True
    assert (await evaluate_debate(client, "EURUSD", {"decision": "buy"}, {"parse_error": True}, {"ok": 1}))[
        "parse_error"
    ] is True

    # Conflict adjudication + dual rebuttal dict + Brier dissenter advantage + volatile regime damped/avoid + fatal flaw override
    with (
        patch(
            "monika.application.analysis.debate.investment_judge.execute_two_phase_judge",
            new_callable=AsyncMock,
        ) as m_judge,
        patch(
            "monika.application.analysis.debate.blackboard.DebateBlackboard",
            side_effect=RuntimeError("bb fail"),
        ),
    ):
        # 1. Volatile + high threat -> avoid + fatal flaw / Brier dissenter dampened
        m_judge.return_value = {"final_decision": "sell", "risk_multiplier": 0.8, "reason": "ok"}
        res_sell_brier = await evaluate_debate(
            client,
            "EURUSD",
            {"decision": "sell", "market_regime": "volatile", "bull_brier": 0.10, "bear_brier": 0.30},
            {"strength_score": 8, "bull_thesis": "Up"},
            {"risk_severity": 6, "bear_dissent": "Down"},
            bull_rebuttal={"bull_rebuttal": {"rebuttal_strength": 5}, "bear_rebuttal": {"rebuttal_strength": 6}},
            tool_executor=MagicMock(),
        )
        assert res_sell_brier["final_decision"] == "avoid" and res_sell_brier["risk_multiplier"] == 0.0

        # 2. Volatile damped + Brier dissenter dampened on high pro strength
        m_judge.return_value = {"final_decision": "sell", "risk_multiplier": 0.8, "reason": "ok"}
        res_vol_damped = await evaluate_debate(
            client,
            "EURUSD",
            {"decision": "sell", "market_regime": "volatile", "bull_brier": 0.10, "bear_brier": 0.30},
            {"strength_score": 6, "bull_thesis": "Up"},
            {"risk_severity": 9, "bear_dissent": "Down"},
        )
        assert res_vol_damped["final_decision"] == "sell" and res_vol_damped["risk_multiplier"] == pytest.approx(0.4)

        # 3. Advocate superior Brier + non-volatile + fatal_flaw_override
        m_judge.return_value = {"final_decision": "buy", "risk_multiplier": 0.6, "reason": "ok"}
        res_adv_brier = await evaluate_debate(
            client,
            "EURUSD",
            {"decision": "buy", "market_regime": "trending", "bull_brier": 0.10, "bear_brier": 0.30},
            {"strength_score": 9, "bull_thesis": "Strong"},
            {"risk_severity": 9, "bear_dissent": "Fatal"},
        )
        assert res_adv_brier["final_decision"] == "avoid" and "[FATAL FLAW OVERRIDE]" in res_adv_brier["rationale"]

        # 4. Advocate superior Brier scaling up (< 1.0) without avoid
        m_judge.return_value = {"final_decision": "buy", "risk_multiplier": 0.6, "reason": "ok"}
        res_scale_up = await evaluate_debate(
            client,
            "EURUSD",
            {"decision": "buy", "market_regime": "trending", "bull_brier": 0.10, "bear_brier": 0.30},
            {"strength_score": 9, "bull_thesis": "Strong"},
            {"risk_severity": 5, "bear_dissent": "Minor"},
        )
        assert res_scale_up["risk_multiplier"] == pytest.approx(0.69)

        # 5. Dissenter Brier with low counter threat (< 6) + Advocate Brier with raw_multiplier=1.0
        m_judge.return_value = {"final_decision": "buy", "risk_multiplier": 1.0, "reason": "ok"}
        res_low_ct = await evaluate_debate(
            client,
            "EURUSD",
            {"decision": "buy", "market_regime": "trending", "bull_brier": 0.30, "bear_brier": 0.10},
            {"strength_score": 8, "bull_thesis": "Ok"},
            {"risk_severity": 4, "bear_dissent": "Low"},
        )
        assert res_low_ct["risk_multiplier"] == 1.0

        res_high_rm = await evaluate_debate(
            client,
            "EURUSD",
            {"decision": "buy", "market_regime": "trending", "bull_brier": 0.10, "bear_brier": 0.30},
            {"strength_score": 8, "bull_thesis": "Ok"},
            {"risk_severity": 5, "bear_dissent": "Low"},
        )
        assert res_high_rm["risk_multiplier"] == 1.0

        # 6. Volatile damped keep decision (pro_strength >= 8)
        m_judge.return_value = {"final_decision": "buy", "risk_multiplier": 0.8, "reason": "ok"}
        res_vol_keep = await evaluate_debate(
            client,
            "EURUSD",
            {"decision": "conflict_adjudication", "market_regime": "volatile"},
            {"strength_score": 9, "bull_thesis": "Strong"},
            {"risk_severity": 5, "bear_dissent": "Mild"},
        )
        assert res_vol_keep["risk_multiplier"] == pytest.approx(0.6)

        # 7. Execute returns None -> crash fail-closed fallback
        m_judge.return_value = None
        res_crash = await evaluate_debate(client, "EURUSD", {"decision": "buy"}, {"x": 1}, {"y": 1})
        assert res_crash["fail_closed_triggered"] is True and res_crash["parse_error"] is True


# ---------------------------------------------------------------------------
# adjustment_validator (real db_session + explicit AnalysisDataPort)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_adjustment_validator_all_branches(db_session) -> None:
    ensure_infra_ports_registered()
    try:
        ana = SimpleNamespace(
            symbol="EURUSD",
            decision="BUY",
            price_at_analysis=1.1000,
            stop_loss=1.0950,
            take_profit=1.1100,
            generated_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        )

        # Missing ref
        ok, msg = await validate_and_apply_judge_adjustments(
            db_session,
            SimpleNamespace(symbol="EURUSD", price_at_analysis=None, stop_loss=None, take_profit=None),
            {"adjusted_entry": 1.1},
            {},
            {},
        )
        assert not ok and "hilang" in msg

        # Bad decimal + non-positive
        ok, _ = await validate_and_apply_judge_adjustments(db_session, ana, {"adjusted_entry": "abc"}, {}, {})
        assert not ok
        ok, _ = await validate_and_apply_judge_adjustments(db_session, ana, {"adjusted_entry": -1.0}, {}, {})
        assert not ok

        # BUY TP <= Entry & SELL TP >= Entry & neutral direction zero SL dist
        ok, msg = await validate_and_apply_judge_adjustments(db_session, ana, {"adjusted_tp": 1.0990}, {}, {})
        assert not ok and "TP" in msg
        sell_ana = SimpleNamespace(
            symbol="EURUSD",
            decision="SELL",
            price_at_analysis=1.1000,
            stop_loss=1.1050,
            take_profit=1.0900,
            generated_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        )
        ok, msg = await validate_and_apply_judge_adjustments(db_session, sell_ana, {"adjusted_tp": 1.1020}, {}, {})
        assert not ok and "TP" in msg
        with patch(
            "monika.application.analysis.calculators.daily_range_calculator.compute_daily_range_context",
            new_callable=AsyncMock,
            return_value={"error": "no bars"},
        ):
            ok_sell, _ = await validate_and_apply_judge_adjustments(
                db_session, sell_ana, {"adjusted_sl": 1.1060}, {}, {}
            )
            assert ok_sell

        wait_ana = SimpleNamespace(
            symbol="EURUSD",
            decision="WAIT",
            price_at_analysis=1.1000,
            stop_loss=1.1000,
            take_profit=1.1100,
            generated_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        )
        ok, msg = await validate_and_apply_judge_adjustments(db_session, wait_ana, {"adjusted_tp": 1.1200}, {}, {})
        assert not ok and "SL distance error" in msg

        # Explicit AnalysisDataPort with ATR_14 + mocked ADR helper covering remaining branches
        class _AtrPort:
            async def get_latest_indicator(self, symbol, tf, name, as_of=None):
                return {"value_json": json.dumps({"atr": 0.0050})}

        register_analysis_data_port_factory(lambda _s: _AtrPort())
        ok, msg = await validate_and_apply_judge_adjustments(db_session, ana, {"adjusted_sl": 1.0990}, {}, {})
        assert not ok and "ATR" in msg

        class _LowAtrPort:
            async def get_latest_indicator(self, symbol, tf, name, as_of=None):
                return {"value_json": json.dumps({"atr": 0.0040})}

        register_analysis_data_port_factory(lambda _s: _LowAtrPort())
        with patch(
            "monika.application.analysis.calculators.daily_range_calculator.compute_daily_range_context",
            new_callable=AsyncMock,
            return_value={
                "adr": 0.0100,
                "band_tolerance_pct": 0.10,
                "target_sl_max_distance": 0.0060,
                "target_tp_min_distance": 0.0090,
                "target_tp_max_distance": 0.0120,
            },
        ):
            ok, msg = await validate_and_apply_judge_adjustments(
                db_session, ana, {"adjusted_sl": 1.0955, "adjusted_tp": 1.1070}, {}, {}
            )
            assert not ok and "TP distance" in msg

        register_analysis_data_port_factory(lambda _s: None)
        with patch(
            "monika.application.analysis.calculators.daily_range_calculator.compute_daily_range_context",
            new_callable=AsyncMock,
            return_value={
                "adr": 0.0100,
                "band_tolerance_pct": 0.10,
                "target_sl_max_distance": 0.0030,
                "target_tp_min_distance": 0.0040,
                "target_tp_max_distance": 0.0200,
            },
        ):
            ok, msg = await validate_and_apply_judge_adjustments(
                db_session, ana, {"adjusted_sl": 1.0900, "adjusted_tp": 1.1160}, {}, {}
            )
            assert not ok and "SL distance" in msg

        # ADR raise + original_price falsy + negative original_price + invalid original_price
        with patch(
            "monika.application.analysis.calculators.daily_range_calculator.compute_daily_range_context",
            new_callable=AsyncMock,
            side_effect=RuntimeError("adr boom"),
        ):
            no_orig = SimpleNamespace(
                symbol="EURUSD", decision="BUY", price_at_analysis=None, stop_loss=1.0900, take_profit=1.1200
            )
            ok, _ = await validate_and_apply_judge_adjustments(db_session, no_orig, {"adjusted_entry": 1.1000}, {}, {})
            assert ok

            neg_orig = SimpleNamespace(
                symbol="EURUSD", decision="BUY", price_at_analysis=-1.0, stop_loss=1.0900, take_profit=1.1200
            )
            ok, _ = await validate_and_apply_judge_adjustments(db_session, neg_orig, {"adjusted_entry": 1.1000}, {}, {})
            assert ok

            ok, _ = await validate_and_apply_judge_adjustments(
                db_session, ana, {"adjusted_entry": 1.1000}, {}, {"price": "bad"}
            )
            assert ok
    finally:
        _restore_infra_ports()


# ---------------------------------------------------------------------------
# fact_sheet (real db_session + explicit protocol ports)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fact_sheet_all_branches(db_session) -> None:
    ensure_infra_ports_registered()
    try:

        class _Port:
            def __init__(self, mode: str) -> None:
                self.mode = mode

            async def get_analysis_by_id(self, aid):
                return None

            async def get_latest_indicator(self, sym, tf, name, as_of=None):
                if self.mode == "err":
                    return {"value_json": "{bad-json"}
                return None

            async def get_active_smc_zones(self, sym, tfs, as_of=None, limit=5):
                return {
                    "fvgs": [
                        {"direction": "bullish", "gap_low": 1.090, "gap_high": 1.092},
                        {"direction": "bearish", "gap_low": 1.200, "gap_high": 1.210},
                    ],
                    "obs": [
                        {"direction": "bullish", "price_low": 1.091, "price_high": 1.093},
                        {"direction": "bearish", "price_low": 1.210, "price_high": 1.220},
                    ],
                }

            async def get_latest_fundamental_brief(self, as_of=None):
                if self.mode == "err":
                    return {"structured_json": "{bad-json"}
                return {"structured_json": json.dumps({"currency_bias": "USD Bullish"}), "confidence": 0.9}

            async def get_closed_positions(self, symbol=None, as_of=None):
                if self.mode == "ok":
                    return [{"pnl": 100.0}, {"pnl": -20.0}]
                return []

            async def get_paper_trades(self, symbol=None, status=None, as_of=None):
                if self.mode == "err":
                    raise RuntimeError("paper err")
                return [{"pnl_pct": 1.5}, {"pnl": 0.0}]

            async def get_ohlcv_bars(self, sym, tf, limit=20, as_of=None):
                if self.mode == "err":
                    raise RuntimeError("bars err")
                if self.mode == "two_bars":
                    return [
                        {"high": 1.110, "low": 1.090, "close": 1.095},
                        {"high": 1.120, "low": 1.095, "close": 1.115},
                    ]
                if self.mode == "one_bar":
                    return [{"high": 1.105, "low": 1.095, "close": 1.100}]
                if self.mode == "impulse_up":
                    return [
                        {"high": 1.100, "low": 1.090, "close": 1.092},
                        {"high": 1.110, "low": 1.095, "close": 1.105},
                        {"high": 1.160, "low": 1.100, "close": 1.150},
                    ]
                return [
                    {"high": 1.150, "low": 1.100, "close": 1.140},
                    {"high": 1.120, "low": 1.090, "close": 1.110},
                    {"high": 1.115, "low": 1.080, "close": 1.085},
                ]

            async def resolve_chart_workspace_config(self, sym):
                if self.mode == "err":
                    raise RuntimeError("ws err")
                return {}

        class _MacroPort:
            def __init__(self, mode: str) -> None:
                self.mode = mode

            async def get_latest_dxy(self, limit=5, as_of=None):
                return [{"close": 105.0}, {"close": 104.5}, {"close": 104.0}]

            async def get_latest_vix(self, as_of=None):
                if self.mode == "err":
                    raise RuntimeError("vix err")
                return {"close": 22.34}

        # Missing analysis raises ValueError
        register_analysis_data_port_factory(lambda _s: _Port("err"))
        register_macro_data_port_factory(lambda _s: _MacroPort("err"))
        with pytest.raises(ValueError):
            await build_fact_sheet(db_session, 9999)

        # Error-resilience path + bad JSON strings + premium classification + zero entry_price (effective ADR)
        bad_ana = SimpleNamespace(
            symbol="XYZUNKNOWN",
            decision="SELL",
            entry_zone="{bad-json",
            price_at_analysis=0,
            stop_loss=0,
            take_profit=0,
            confluence_factors_json="{bad-json",
            confluence_score=6,
            rationale="r",
            specialist_biases_json="{bad-json",
            generated_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        )
        with (
            patch(
                "monika.application.analysis.memory.layered_memory.LayeredMemoryManager.get_core_memory",
                new_callable=AsyncMock,
                side_effect=RuntimeError("cm"),
            ),
            patch(
                "monika.application.analysis.memory.chronicle_writer.ChronicleWriter.get_condensed_chronicle_bullets",
                new_callable=AsyncMock,
                side_effect=RuntimeError("ch"),
            ),
            patch(
                "monika.application.services.order_flow_service.fetch_latest_order_flow",
                new_callable=AsyncMock,
                side_effect=RuntimeError("of"),
            ),
            patch(
                "monika.application.analysis.calculators.daily_range_calculator.compute_daily_range_context",
                new_callable=AsyncMock,
                side_effect=RuntimeError("adr"),
            ),
            patch("monika.domain.market.session_info.get_current_market_session", side_effect=RuntimeError("sess")),
            patch(
                "monika.application.graph.nodes.debate.helpers.inject_telemetry_reliability_into_fact_sheet",
                new_callable=AsyncMock,
                side_effect=RuntimeError("tel"),
            ),
            patch(
                "monika.application.analysis.grounding.market_grounding.MarketGroundingEngine.build_grounding_table",
                new_callable=AsyncMock,
                side_effect=RuntimeError("gnd"),
            ),
        ):
            fs_err = await build_fact_sheet(db_session, bad_ana)
            assert fs_err["empirical_market_grounding"] == ""
            assert fs_err["bracket_options"] == {}

        # Happy paths exercising FVGs, OBs, historical_positions, paper_trades, flat specialist biases,
        # workspace telemetry summary, ADR valid, bracket options error, and all remaining regimes
        for mode, spec_json, exp_regime in [
            (
                "two_bars",
                json.dumps({"technical": "bullish", "sentiment": "bullish", "macro": "bearish"}),
                "CROWDED_TECH_SENT_TRAP_VS_MACRO",
            ),
            ("impulse_up", json.dumps({"biases": {"technical": "bullish"}}), "BULLISH_IMPULSE_BREAKOUT"),
            ("impulse_down", json.dumps(["not-a-dict"]), "BEARISH_IMPULSE_BREAKOUT"),
        ]:
            register_analysis_data_port_factory(lambda _s, m=mode: _Port(m))
            register_macro_data_port_factory(lambda _s: _MacroPort("ok"))
            ana_ok = SimpleNamespace(
                symbol="EURUSD",
                decision="BUY",
                entry_zone=json.dumps(
                    {"price": 1.150 if mode == "impulse_up" else (1.085 if mode == "impulse_down" else 1.115)}
                ),
                price_at_analysis=1.100,
                stop_loss=1.080,
                take_profit=1.170,
                confluence_factors_json=json.dumps(["F1"]),
                confluence_score=8,
                rationale="r",
                specialist_biases_json=spec_json,
                generated_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
            )
            fake_snap = SimpleNamespace(
                mode="LIVE", order_book_imbalance=0.3, cvd_session_delta=12.0, cvd_divergence="BULLISH"
            )
            with (
                patch(
                    "monika.application.services.order_flow_service.fetch_latest_order_flow",
                    new_callable=AsyncMock,
                    return_value=fake_snap,
                ),
                patch(
                    "monika.application.analysis.calculators.daily_range_calculator.compute_daily_range_context",
                    new_callable=AsyncMock,
                    return_value={"adr_5d": 0.015},
                ),
                patch(
                    "monika.application.services.technical_indicator_service.TechnicalIndicatorService.compute_multi_tf_workspace_summary",
                    new_callable=AsyncMock,
                    return_value={
                        "overall_bias": "bullish",
                        "formatted_report": "All bull",
                        "confluence_adjustment": 1,
                    },
                ),
            ):
                fs = await build_fact_sheet(db_session, ana_ok)
                assert fs["regime_classification"] == exp_regime
                assert fs["user_chart_workspace_bias"] == "bullish"
                assert fs["broker_spread_pips"] == pytest.approx(1.2)
                assert fs["spread_to_sl_pct"] is not None and fs["spread_to_sl_pct"] > 0.0

        # Port is None + entry_zone is None + flat bars / empty bars / None order flow
        register_analysis_data_port_factory(lambda _s: None)
        register_macro_data_port_factory(lambda _s: None)
        ana_no_port = SimpleNamespace(
            symbol="EURUSD",
            decision="BUY",
            entry_zone=None,
            price_at_analysis=1.102,
            stop_loss=1.095,
            take_profit=1.120,
            confluence_factors_json=None,
            confluence_score=8,
            rationale="r",
            specialist_biases_json=None,
            generated_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        )
        with patch(
            "monika.application.services.order_flow_service.fetch_latest_order_flow",
            new_callable=AsyncMock,
            return_value=None,
        ):
            fs_np = await build_fact_sheet(db_session, ana_no_port)
            assert fs_np["regime_classification"] == "EQUILIBRIUM_DEAD_ZONE_CHOP"

        class _FlatPort(_Port):
            async def get_ohlcv_bars(self, sym, tf, limit=20, as_of=None):
                return [
                    {"high": 1.100, "low": 1.100, "close": 1.100},
                    {"high": 1.100, "low": 1.100, "close": 1.100},
                ]

        register_analysis_data_port_factory(lambda _s: _FlatPort("flat"))
        fs_flat = await build_fact_sheet(db_session, ana_no_port)
        assert fs_flat["dealing_range_pos"] == 0.5

        # PREMIUM_DISTRIBUTION_ZONE & MID_RANGE_DIRECTIONAL_FLOW + bracket error + non-dict ADR + empty session + historical_positions
        register_analysis_data_port_factory(lambda _s: _Port("ok"))
        ana_prem = SimpleNamespace(
            symbol="EURUSD",
            decision="SELL",
            entry_zone=json.dumps({"price": 1.148}),
            price_at_analysis=1.148,
            stop_loss=1.155,
            take_profit=1.120,
            confluence_factors_json=json.dumps(["F1"]),
            confluence_score=8,
            rationale="r",
            specialist_biases_json=None,
            generated_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        )
        with (
            patch(
                "monika.application.analysis.calculators.daily_range_calculator.compute_daily_range_context",
                new_callable=AsyncMock,
                return_value="not-a-dict",
            ),
            patch(
                "monika.application.analysis.calculators.invariant_calculator.generate_concrete_bracket_options",
                side_effect=RuntimeError("bo"),
            ),
            patch("monika.domain.market.session_info.get_current_market_session", return_value={"active_sessions": []}),
            patch(
                "monika.application.services.technical_indicator_service.TechnicalIndicatorService.compute_multi_tf_workspace_summary",
                new_callable=AsyncMock,
                return_value={},
            ),
        ):
            fs_prem = await build_fact_sheet(db_session, ana_prem)
            assert fs_prem["regime_classification"] == "PREMIUM_DISTRIBUTION_ZONE"
            assert fs_prem["historical_win_rate_pct"] == 50.0

        class _MidPort(_Port):
            async def get_ohlcv_bars(self, sym, tf, limit=20, as_of=None):
                return [
                    {"high": 1.110, "low": 1.090, "close": 1.090},
                    {"high": 1.110, "low": 1.090, "close": 1.095},
                    {"high": 1.150, "low": 1.050, "close": 1.102},
                ]

        register_analysis_data_port_factory(lambda _s: _MidPort("mid"))
        ana_mid = SimpleNamespace(
            symbol="EURUSD",
            decision="BUY",
            entry_zone=json.dumps({"price": 1.102}),
            price_at_analysis=1.102,
            stop_loss=1.095,
            take_profit=1.120,
            confluence_factors_json=None,
            confluence_score=8,
            rationale="r",
            specialist_biases_json=None,
            generated_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        )
        with patch(
            "monika.application.services.technical_indicator_service.TechnicalIndicatorService.compute_multi_tf_workspace_summary",
            new_callable=AsyncMock,
            return_value={},
        ):
            fs_mid = await build_fact_sheet(db_session, ana_mid)
            assert fs_mid["regime_classification"] == "MID_RANGE_DIRECTIONAL_FLOW"

        # Single bar coverage path too
        register_analysis_data_port_factory(lambda _s: _Port("one_bar"))
        with patch(
            "monika.application.services.technical_indicator_service.TechnicalIndicatorService.compute_multi_tf_workspace_summary",
            new_callable=AsyncMock,
            return_value={},
        ):
            assert (await build_fact_sheet(db_session, ana_mid))["h4_impulse_atr"] == 0.0
    finally:
        _restore_infra_ports()
