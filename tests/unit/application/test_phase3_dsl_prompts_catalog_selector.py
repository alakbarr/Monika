"""Phase 3 Unit Tests: Parametric Factor-DSL, V5.1 Discovery Prompts, CatalogStore & 2-Stage Selector (100% branch cov)."""

from __future__ import annotations

import numpy as np
import pytest
from pydantic import ValidationError

from monika.application.analysis.strategies.adaptive_selector import (
    CandidateTradeSignal,
    arbitrate_symbol_signals,
    evaluate_graceful_drain,
    materialize_orthogonal_roster,
)
from monika.application.analysis.strategies.catalog_store import (
    CatalogEntry,
    CatalogLifecycleState,
    PaperIncubationTelemetry,
    StrategyCatalogStore,
    TrialLedgerState,
    can_transition_state,
    compute_abs_return_corr,
    evaluate_paper_promotion_gate,
)
from monika.application.analysis.strategies.discovery_prompts import (
    QUANT_DISCOVERY_SYSTEM_PROMPT_V51,
    build_discovery_pre_backtest_questions,
    build_discovery_user_prompt,
    evaluate_atomic_discovery_verdict,
    format_grounded_manifest_lines,
)
from monika.domain.risk.umre_regime import build_umre_snapshot
from monika.domain.strategies.parametric_blueprint import (
    BLUEPRINT_RESPONSE_SCHEMA,
    FactorRule,
    ParametricStrategyBlueprint,
    apply_causal_factor_transform,
    evaluate_blueprint_rules_at_bar,
)


def _valid_bp_dict() -> dict[str, object]:
    return {
        "economic_mechanism": "Forced CTA deleveraging creates persistent directional flow during vol expansion.",
        "orthogonality_justification": "Uses microstructure shadow asymmetry on metals, uncorrelated to Core JPY carry.",
        "falsification_criteria": "OOS PF_2x < 1.20 or DSR < 0.90 across 25+ trades disproves thesis.",
        "target_regimes": ["TREND_BULL", "VOL_COMPRESSION"],
        "toxic_regimes": ["VOL_SHOCK", "CRISIS_LIQUIDATION"],
        "strategy_id": "sat_metals_squeeze_d1",
        "family": "sat_squeeze",
        "asset_basket": ["XAUUSD", "XAUEUR", "XAUGBP"],
        "timeframe": "D1",
        "direction_mode": "LONG_ONLY",
        "payoff_profile": "HIGH_SKEW_TREND",
        "crisis_hedge": False,
        "entry_rules": [
            {"factor_name": "qlib158_roc20", "transform": "zscore_60", "operator": ">", "threshold": 0.5},
            {"factor_name": "qlib158_std20", "transform": "pctile_120", "operator": "<=", "threshold": 40.0},
        ],
        "sl_atr_mult": 2.0,
        "tp_atr_mult": 4.5,
        "exit_style": "metals_ema20_trail",
        "max_hold_bars": 20,
        "max_friction_sl_ratio": 0.25,
    }


def test_parametric_blueprint_validation_and_causal_eval() -> None:
    bp = ParametricStrategyBlueprint.model_validate(_valid_bp_dict())
    assert len(bp.blueprint_hash()) == 16
    assert "max_hold_bars" in BLUEPRINT_RESPONSE_SCHEMA["properties"]

    # Reject extra keys (injection), non-finite / out-of-range thresholds, bad R:R, overlapping regimes, dup factors
    with pytest.raises(ValidationError):
        ParametricStrategyBlueprint.model_validate({**_valid_bp_dict(), "evil": "os.system('x')"})
    with pytest.raises(ValidationError):
        FactorRule(factor_name="f1", transform="zscore_60", operator=">", threshold=float("nan"))
    with pytest.raises(ValidationError):
        FactorRule(factor_name="f1", transform="zscore_60", operator=">", threshold=5.0)
    with pytest.raises(ValidationError):
        FactorRule(factor_name="f1", transform="pctile_120", operator="<", threshold=99.5)
    with pytest.raises(ValidationError):
        ParametricStrategyBlueprint.model_validate({**_valid_bp_dict(), "sl_atr_mult": 2.0, "tp_atr_mult": 2.5})
    with pytest.raises(ValidationError):
        ParametricStrategyBlueprint.model_validate(
            {**_valid_bp_dict(), "target_regimes": ["TREND_BULL"], "toxic_regimes": ["TREND_BULL"]}
        )
    with pytest.raises(ValidationError):
        ParametricStrategyBlueprint.model_validate(
            {
                **_valid_bp_dict(),
                "entry_rules": [
                    {"factor_name": "f_dup", "transform": "zscore_60", "operator": ">", "threshold": 0.5},
                    {"factor_name": "f_dup", "transform": "pctile_120", "operator": "<", "threshold": 50.0},
                ],
            }
        )

    # Causal transforms (empty, zscore_60, pctile_120 with NaNs)
    assert apply_causal_factor_transform(np.array([]), "zscore_60").size == 0
    arr = np.linspace(1.0, 200.0, 150)
    arr[70] = np.nan
    z = apply_causal_factor_transform(arr, "zscore_60")
    p = apply_causal_factor_transform(arr, "pctile_120")
    assert np.isfinite(z[-1]) and np.isfinite(p[-1]) and np.isnan(p[70])
    # Short finite window in pctile_120 (< 30 finite values) stays NaN
    mostly_nan = np.full(80, np.nan)
    mostly_nan[75] = 1.0
    assert np.isnan(apply_causal_factor_transform(mostly_nan, "pctile_120")[75])

    # Evaluate rules at bar (covers bar<=0, missing factor, NaN, all 4 operators >, >=, <, <=, and True!)
    bp_all_ops = ParametricStrategyBlueprint.model_validate(
        {
            **_valid_bp_dict(),
            "entry_rules": [
                {"factor_name": "f1", "transform": "zscore_60", "operator": ">", "threshold": 0.5},
                {"factor_name": "f2", "transform": "zscore_60", "operator": ">=", "threshold": 0.5},
                {"factor_name": "f3", "transform": "pctile_120", "operator": "<", "threshold": 50.0},
                {"factor_name": "f4", "transform": "pctile_120", "operator": "<=", "threshold": 50.0},
            ],
        }
    )
    assert evaluate_blueprint_rules_at_bar(bp_all_ops, {}, 0) is False
    assert evaluate_blueprint_rules_at_bar(bp_all_ops, {}, 2) is False
    assert evaluate_blueprint_rules_at_bar(bp_all_ops, {"f1": np.array([np.nan])}, 1) is False
    assert evaluate_blueprint_rules_at_bar(bp_all_ops, {"f1": np.array([0.1])}, 1) is False
    assert evaluate_blueprint_rules_at_bar(bp_all_ops, {"f1": np.array([1.0]), "f2": np.array([0.1])}, 1) is False
    assert (
        evaluate_blueprint_rules_at_bar(
            bp_all_ops, {"f1": np.array([1.0]), "f2": np.array([0.5]), "f3": np.array([60.0])}, 1
        )
        is False
    )
    assert (
        evaluate_blueprint_rules_at_bar(
            bp_all_ops,
            {"f1": np.array([1.0]), "f2": np.array([0.5]), "f3": np.array([40.0]), "f4": np.array([60.0])},
            1,
        )
        is False
    )
    assert (
        evaluate_blueprint_rules_at_bar(
            bp_all_ops,
            {"f1": np.array([1.0]), "f2": np.array([0.5]), "f3": np.array([40.0]), "f4": np.array([50.0])},
            1,
        )
        is True
    )


def test_discovery_prompts_and_atomic_skeptic() -> None:
    assert "HYPOTHESIS-FIRST" in QUANT_DISCOVERY_SYSTEM_PROMPT_V51
    lines = format_grounded_manifest_lines(
        [
            {"name": "alpha101_006", "category": "volume", "description": "vol"},
            {"name": "qlib158_roc20", "category": "momentum", "description": "roc"},
            {"name": "academic_mkt_rf", "category": "momentum", "description": "mkt"},
        ]
    )
    assert any("academic_mkt_rf" in ln for ln in lines)
    p1 = build_discovery_user_prompt(
        objective="Build squeeze",
        basket_hint="XAUUSD, XAUEUR",
        portfolio_gap_brief="Gap",
        trial_ledger_status="N=10",
        failure_memory=["RSI(14) clone"],
        grounded_manifest_lines=lines,
        pivot_feedback="Pivot away from Core S2",
    )
    assert "[SKEPTIC GATE STRUCTURAL PIVOT REQUIRED]" in p1
    p2 = build_discovery_user_prompt(
        objective="Build squeeze",
        basket_hint="XAUUSD, XAUEUR",
        portfolio_gap_brief="Gap",
        trial_ledger_status="N=10",
        failure_memory=[],
        grounded_manifest_lines=lines,
    )
    assert "(none)" in p2
    qs = build_discovery_pre_backtest_questions()
    assert "has_coherent_economic_mechanism" in qs
    assert (
        evaluate_atomic_discovery_verdict(p_mechanism=0.85, p_duplicate=0.10, p_regime_honest=0.95)
        == "APPROVE_FOR_BACKTEST"
    )
    assert (
        evaluate_atomic_discovery_verdict(p_mechanism=0.80, p_duplicate=0.90, p_regime_honest=0.95)
        == "REJECT_CLONE_OR_NOISE"
    )
    assert (
        evaluate_atomic_discovery_verdict(p_mechanism=0.50, p_duplicate=0.30, p_regime_honest=0.60)
        == "REQUEST_STRUCTURAL_PIVOT"
    )


def test_catalog_store_lifecycle_welford_and_clone_dedup() -> None:
    assert can_transition_state(CatalogLifecycleState.DRAFT, CatalogLifecycleState.IS_CERTIFIED) is True
    assert can_transition_state(CatalogLifecycleState.DRAFT, CatalogLifecycleState.ACTIVE_TIER1) is False
    assert can_transition_state(CatalogLifecycleState.RETIRED, CatalogLifecycleState.ACTIVE_TIER1) is False

    # Welford ledger
    lg = TrialLedgerState(family="sat_trend")
    assert lg.empirical_sr_std() == 0.04
    lg.record_trial(float("nan"))
    lg.record_trial(0.10)
    lg.record_trial(0.30)
    assert lg.cumulative_trials == 2 and lg.empirical_sr_std() > 0.04

    # Paper promotion gate (Core FR-5.3 exempt + all failure branches + pass)
    ok_c, _ = evaluate_paper_promotion_gate("fx_yield_carry_jpy", PaperIncubationTelemetry(0, 0, 99.0, 1.0, 0.0, 5))
    assert ok_c is True
    assert evaluate_paper_promotion_gate("sat_1", PaperIncubationTelemetry(20, 30, 3.0, 3.0, 1.2, 1))[0] is False
    assert evaluate_paper_promotion_gate("sat_1", PaperIncubationTelemetry(5, 10, 3.0, 3.0, 1.2, 0))[0] is False
    assert evaluate_paper_promotion_gate("sat_1", PaperIncubationTelemetry(20, 30, 3.0, 0.0, 1.2, 0))[0] is False
    assert evaluate_paper_promotion_gate("sat_1", PaperIncubationTelemetry(20, 30, 6.0, 3.0, 1.2, 0))[0] is False
    assert evaluate_paper_promotion_gate("sat_1", PaperIncubationTelemetry(20, 30, 3.0, 3.0, 0.70, 0))[0] is False
    assert evaluate_paper_promotion_gate("sat_1", PaperIncubationTelemetry(20, 30, 3.5, 3.0, 1.15, 0))[0] is True

    # Correlation edge cases
    assert compute_abs_return_corr([1.0, 2.0], [1.0, 2.0]) == 0.0
    assert compute_abs_return_corr([np.nan] * 6, [1.0] * 6) == 0.0
    assert compute_abs_return_corr([1.0] * 10, [2.0] * 10) == 0.0

    # Store registration, clone rejection, clone replacement, lifecycle transitions, promote_from_paper, snapshot
    store = StrategyCatalogStore(clone_corr_threshold=0.75)
    store.record_discovery_trial("sat_trend", 0.25)
    assert store.get_ledger("sat_trend").cumulative_trials == 1
    vec = (0.1, -0.2, 0.3, 0.4, -0.1, 0.2, 0.5, -0.3)
    e1 = CatalogEntry("sat_a", "sat_trend", CatalogLifecycleState.PAPER_INCUBATING, 0.96, 1.50, return_vector=vec)
    assert store.register_certified_candidate(e1)[0] is True
    # Identical clone with lower PF rejected
    e_dup = CatalogEntry("sat_a_dup", "sat_trend", CatalogLifecycleState.IS_CERTIFIED, 0.96, 1.52, return_vector=vec)
    assert store.register_certified_candidate(e_dup)[0] is False
    # Superior clone (> 1.05x PF) replaces e1 (retires e1!)
    e_sup = CatalogEntry("sat_a_v2", "sat_trend", CatalogLifecycleState.PAPER_INCUBATING, 0.98, 1.90, return_vector=vec)
    ok_rep, r_rep = store.register_certified_candidate(e_sup)
    assert ok_rep is True and "replaced_clone" in r_rep
    sat_a = store.get("sat_a")
    assert sat_a is not None and sat_a.state == CatalogLifecycleState.RETIRED

    # Retired entry ignored in subsequent dedup check
    e_new = CatalogEntry(
        "sat_b",
        "sat_mr",
        CatalogLifecycleState.DRAFT,
        0.95,
        1.60,
        return_vector=(0.5, 0.5, -0.5, -0.5, 0.5, -0.5, 0.5, 0.5),
    )
    assert store.register_certified_candidate(e_new)[0] is True
    assert store.transition("missing", CatalogLifecycleState.RETIRED)[0] is False
    assert store.transition("sat_b", CatalogLifecycleState.ACTIVE_TIER1)[0] is False
    assert store.transition("sat_b", CatalogLifecycleState.IS_CERTIFIED)[0] is True
    assert store.promote_from_paper("missing", PaperIncubationTelemetry(20, 30, 3.0, 3.0, 1.2, 0))[0] is False
    assert store.promote_from_paper("sat_b", PaperIncubationTelemetry(20, 30, 3.0, 3.0, 1.2, 0))[0] is False
    assert store.promote_from_paper("sat_a_v2", PaperIncubationTelemetry(2, 2, 3.0, 3.0, 1.2, 0))[0] is False
    assert store.promote_from_paper("sat_a_v2", PaperIncubationTelemetry(20, 30, 3.0, 3.0, 1.2, 0))[0] is True
    assert len(store.list_by_states([CatalogLifecycleState.ACTIVE_TIER1])) == 1
    snap = store.snapshot()
    assert snap["total"] == 3 and "sat_trend" in snap["ledgers"]


def test_adaptive_selector_arbitration_and_graceful_drain() -> None:
    snap = build_umre_snapshot(adx=28.0, trend_slope=0.5, vol_ratio=1.0, vix=16.0)
    rng = np.random.default_rng(7)
    v1 = tuple(float(x) for x in rng.normal(0, 1, 30))
    v2 = tuple(float(x) for x in rng.normal(0, 1, 30))
    v3 = tuple(float(x) for x in rng.normal(0, 1, 30))
    cat = [
        CatalogEntry("sat_draft", "sat_trend", CatalogLifecycleState.DRAFT, 0.99, 2.5, return_vector=v1),
        CatalogEntry(
            "sat_hedge1",
            "sat_crisis_hedge",
            CatalogLifecycleState.ACTIVE_TIER1,
            0.97,
            1.8,
            crisis_hedge=True,
            return_vector=v1,
            regime_cells={"TREND_BULL": (20, 1.1)},
        ),
        CatalogEntry(
            "sat_t1",
            "sat_trend",
            CatalogLifecycleState.ACTIVE_TIER1,
            0.98,
            2.0,
            return_vector=v2,
            regime_cells={"TREND_BULL": (20, 1.2)},
        ),
        CatalogEntry(
            "sat_t1_corr",
            "sat_trend",
            CatalogLifecycleState.ACTIVE_TIER1,
            0.95,
            1.7,
            return_vector=v2,
            regime_cells={"TREND_BULL": (20, 1.1)},
        ),
        CatalogEntry(
            "sat_prob",
            "sat_mr",
            CatalogLifecycleState.PROBATION_HALF,
            0.95,
            1.6,
            return_vector=v3,
            regime_cells={"TREND_BULL": (20, 1.0)},
        ),
    ]
    roster = materialize_orthogonal_roster(cat, snap, top_k=2, max_pair_corr=0.40, min_crisis_hedges=1)
    ids = [r.entry.strategy_id for r in roster]
    assert len(roster) == 2 and "sat_hedge1" in ids and "sat_t1" in ids and "sat_t1_corr" not in ids
    # With top_k=5, correlated sat_t1_corr is explicitly skipped by orthogonality check while sat_prob is admitted
    roster_wide = materialize_orthogonal_roster(cat, snap, top_k=5, max_pair_corr=0.40, min_crisis_hedges=1)
    wide_ids = [r.entry.strategy_id for r in roster_wide]
    assert "sat_t1_corr" not in wide_ids and "sat_prob" in wide_ids

    # Degraded snapshot filters non-crisis to weight 0.0
    snap_deg = build_umre_snapshot(adx=None, trend_slope=None, vol_ratio=None, vix=None, stale_feed=True)
    roster_deg = materialize_orthogonal_roster(cat, snap_deg, top_k=5, min_crisis_hedges=2)
    assert [r.entry.strategy_id for r in roster_deg] == ["sat_hedge1"]

    # Stage 2 Conflict Arbitration
    assert arbitrate_symbol_signals([]).action == "NO_SIGNAL"
    b1 = CandidateTradeSignal("s1", "XAUUSD", "BUY", 1.2)
    s1 = CandidateTradeSignal("s2", "XAUUSD", "SELL", 1.1)
    s_strong = CandidateTradeSignal("s3", "XAUUSD", "SELL", 2.5)
    assert arbitrate_symbol_signals([b1]).action == "EXECUTE"
    assert arbitrate_symbol_signals([s1]).action == "EXECUTE"
    assert arbitrate_symbol_signals([b1, s1], dominance_gap=0.15).action == "CANCEL_CONFLICT"
    res_win = arbitrate_symbol_signals([b1, s_strong], dominance_gap=0.15)
    assert res_win.action == "EXECUTE" and res_win.winner is not None and res_win.winner.strategy_id == "s3"
    res_buy_win = arbitrate_symbol_signals([CandidateTradeSignal("b_big", "XAUUSD", "BUY", 3.0), s1])
    assert res_buy_win.action == "EXECUTE" and res_buy_win.winner is not None and res_buy_win.winner.direction == "BUY"

    # Graceful Drain
    d_ok = evaluate_graceful_drain(
        position_r=0.5, asset_regime="TREND_BULL", macro_stress="CALM", regime_is_toxic=False
    )
    assert d_ok.allow_new_entries is True and d_ok.trail_multiplier == 1.0
    d_tox = evaluate_graceful_drain(
        position_r=0.9, asset_regime="VOL_SHOCK", macro_stress="CRISIS", regime_is_toxic=True
    )
    assert d_tox.allow_new_entries is False and d_tox.move_sl_to_breakeven is True and d_tox.trail_multiplier == 0.75
    d_mild = evaluate_graceful_drain(
        position_r=0.2, asset_regime="RANGE_NEUTRAL", macro_stress="CALM", regime_is_toxic=True
    )
    assert d_mild.allow_new_entries is False and d_mild.move_sl_to_breakeven is False and d_mild.trail_multiplier == 1.0
