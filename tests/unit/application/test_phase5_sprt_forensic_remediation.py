"""Phase 5 Unit Tests: Two-Speed Trend-Aware SPRT, Post-Trade Forensic V5 & Remediation Skeptic Gate (100% branch cov)."""

from __future__ import annotations

from monika.application.analysis.strategies.catalog_store import CatalogEntry, CatalogLifecycleState
from monika.application.analysis.strategies.sprt_remediation import (
    QUANT_FAILURE_TAXONOMY,
    QUANT_POST_TRADE_FORENSIC_PROMPT_V5,
    QUANT_REMEDIATION_AGENT_PROMPT_V51,
    REMEDIATION_RESPONSE_SCHEMA,
    SprtStrategyState,
    build_quant_post_trade_audit_questions,
    build_remediation_skeptic_questions,
    evaluate_remediation_skeptic_verdict,
    select_reserve_replacement,
    update_trend_aware_sprt,
)


def test_trend_aware_sprt_and_reserve_swap() -> None:
    # Core HF9 is NEVER retired by SPRT (FR-5.3)
    core_st = SprtStrategyState(strategy_id="fx_yield_carry_jpy", payoff_profile="HIGH_SKEW_TREND")
    for _ in range(15):
        breached, reason = update_trend_aware_sprt(core_st, -1.0)
        assert breached is False and "core_hf9_fr53_protected" in reason

    # Non-finite R ignored cleanly
    sat_tr = SprtStrategyState(strategy_id="sat_metals_1", payoff_profile="HIGH_SKEW_TREND", certified_mean_r=0.25)
    assert update_trend_aware_sprt(sat_tr, float("nan")) == (False, "non_finite_r_ignored")
    assert sat_tr.min_trades == 12 and sat_tr.threshold == 7.2

    # Trend strategy needs >= 12 trades AND cusum >= 7.2
    for _ in range(11):
        assert update_trend_aware_sprt(sat_tr, -1.0)[0] is False
    breached_12, r12 = update_trend_aware_sprt(sat_tr, -1.0)
    assert breached_12 is True and "sprt_breach" in r12

    # MR strategy breaches faster (N>=8, cusum>=5.5)
    sat_mr = SprtStrategyState(strategy_id="sat_eq_mr", payoff_profile="HIGH_WR_MR", certified_mean_r=0.20)
    assert sat_mr.min_trades == 8 and sat_mr.threshold == 5.5
    for _ in range(7):
        assert update_trend_aware_sprt(sat_mr, -1.0)[0] is False
    assert update_trend_aware_sprt(sat_mr, -1.0)[0] is True

    # Reserve replacement selection (empty, same-family priority, cross-family fallback)
    assert select_reserve_replacement([], retiring_family="sat_trend") is None
    r_other = CatalogEntry("sat_res_mr", "sat_mr", CatalogLifecycleState.RESERVE_TIER2, 0.96, 1.80)
    r_same = CatalogEntry("sat_res_tr", "sat_trend", CatalogLifecycleState.RESERVE_TIER2, 0.97, 1.65)
    assert select_reserve_replacement([r_other], retiring_family="sat_trend") == r_other
    assert select_reserve_replacement([r_other, r_same], retiring_family="sat_trend") == r_same


def test_forensic_prompts_and_5stage_remediation_skeptic() -> None:
    assert "normal_statistical_variance" in QUANT_FAILURE_TAXONOMY
    assert "NO_ACTION_NORMAL_VARIANCE" in QUANT_POST_TRADE_FORENSIC_PROMPT_V5
    assert "ZERO LIVE HOT-PATCHING" in QUANT_REMEDIATION_AGENT_PROMPT_V51
    assert "remediation_action" in REMEDIATION_RESPONSE_SCHEMA["properties"]
    assert "is_hindsight_curve_fitting" in build_quant_post_trade_audit_questions()
    assert "weakens_risk_gate_or_rr" in build_remediation_skeptic_questions()

    clean_edit = {
        "remediation_action": "TIGHTEN_REGIME_MASK_TOXIC_CELL",
        "graceful_drain_required": True,
        "requires_full_wfo_and_dsr": True,
        "requires_paper_incubation": True,
        "preserves_constant_dollar_risk_and_rr_min_1_50": True,
        "touches_sealed_holdout": False,
    }
    assert evaluate_remediation_skeptic_verdict(
        plan=clean_edit, p_holdout_leak=0.02, p_weakens_risk=0.01, p_bypass_gate=0.01
    ) == (True, [])

    clean_swap = {
        "remediation_action": "RETIRE_AND_SWAP_RESERVE",
        "graceful_drain_required": True,
        "requires_full_wfo_and_dsr": False,
        "requires_paper_incubation": False,
        "preserves_constant_dollar_risk_and_rr_min_1_50": True,
        "touches_sealed_holdout": False,
    }
    assert evaluate_remediation_skeptic_verdict(
        plan=clean_swap, p_holdout_leak=0.01, p_weakens_risk=0.01, p_bypass_gate=0.01
    ) == (True, [])

    # Non-finite probs fail-closed
    assert (
        evaluate_remediation_skeptic_verdict(
            plan=clean_edit, p_holdout_leak=float("nan"), p_weakens_risk=0.0, p_bypass_gate=0.0
        )[0]
        is False
    )

    # All unsafe flags + D2 flags caught
    bad_plan = {
        "remediation_action": "TIGHTEN_FRICTION_AND_SL_FILTER",
        "graceful_drain_required": False,
        "requires_full_wfo_and_dsr": False,
        "requires_paper_incubation": False,
        "preserves_constant_dollar_risk_and_rr_min_1_50": False,
        "touches_sealed_holdout": True,
    }
    ok_b, reasons_b = evaluate_remediation_skeptic_verdict(
        plan=bad_plan, p_holdout_leak=0.95, p_weakens_risk=0.92, p_bypass_gate=0.98
    )
    assert ok_b is False and len(reasons_b) == 7
