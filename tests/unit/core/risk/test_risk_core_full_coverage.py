"""Full statement and branch coverage tests for monika.core.risk."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from monika.core.risk.quant_scorecard import (
    AI_DISCRETIONARY_SLOT,
    attach_quant_scorecard,
    build_quant_scorecard,
    evaluate_analysis_scorecard,
    extract_quant_scorecard,
    find_conflicting_exposure_row,
    is_ai_discretionary_source,
    is_concordant_source,
    is_quantitative_source,
    resolve_effective_strategy_slot,
    validate_quant_scorecard,
)
from monika.core.risk.trailing_math import compute_r_ratchet_stop, parse_trailing_override


def test_quant_scorecard_all_branches() -> None:
    assert resolve_effective_strategy_slot("s1", "llm_stage2") == AI_DISCRETIONARY_SLOT
    assert resolve_effective_strategy_slot("orb_m15", "edge_registry") == "orb_m15"
    assert resolve_effective_strategy_slot(None, None) is None
    assert resolve_effective_strategy_slot(123, None) is None  # non-str -> line 51
    assert resolve_effective_strategy_slot("   ", None) is None
    assert is_ai_discretionary_source(None, "llm_stage2") is True
    assert is_ai_discretionary_source("quant_a", "edge_registry") is False

    assert is_quantitative_source(None) is False
    assert is_quantitative_source("edge_registry") is True
    assert is_quantitative_source("quant_momentum") is True
    assert is_concordant_source("CONCORDANT") is True

    # find_conflicting_exposure_row branches
    assert find_conflicting_exposure_row([], req_slot="a") is None
    assert find_conflicting_exposure_row(SimpleNamespace(all=lambda: []), req_slot="a") is None
    assert find_conflicting_exposure_row([True], req_slot="a") is None
    assert find_conflicting_exposure_row([42], req_slot="a") == 42
    assert find_conflicting_exposure_row([(7, "s1", "BUY", "edge_registry")], req_slot="s1") == 7
    assert (
        find_conflicting_exposure_row(
            [(8, "s2", "SELL", "edge_registry")], req_slot="s1", req_direction="BUY", allow_hedging=False
        )
        == 8
    )
    assert (
        find_conflicting_exposure_row(
            [(9, "s2", "SELL", "edge_registry")], req_slot="s1", req_direction="BUY", allow_hedging=True
        )
        is None
    )
    assert find_conflicting_exposure_row(SimpleNamespace(scalar_one_or_none=lambda: True), req_slot="s1") is None
    assert find_conflicting_exposure_row(SimpleNamespace(scalar_one_or_none=lambda: 11), req_slot="s1") == 11

    # build / attach / extract / validate quant scorecard
    sc_buy = build_quant_scorecard(
        strategy_id="strat1", direction="BUY", confidence=0.8, entry_price=100.0, stop_loss=95.0, take_profit=110.0
    )
    assert sc_buy["valid"] is True and sc_buy["rr_ratio"] == 2.0
    sc_sell = build_quant_scorecard(
        strategy_id="strat1", direction="SELL", confidence=0.8, entry_price=100.0, stop_loss=105.0, take_profit=90.0
    )
    assert sc_sell["valid"] is True
    sc_bad_buy = build_quant_scorecard(
        strategy_id="strat1", direction="BUY", confidence=True, entry_price=100.0, stop_loss=105.0, take_profit=110.0
    )
    assert sc_bad_buy["valid"] is False and sc_bad_buy["confidence"] is None
    sc_bad_sell = build_quant_scorecard(
        strategy_id="strat1", direction="SELL", confidence="nan", entry_price=100.0, stop_loss=95.0, take_profit=90.0
    )
    assert sc_bad_sell["valid"] is False
    sc_other = build_quant_scorecard(
        strategy_id="strat1", direction="OTHER", confidence=0.9, entry_price=100.0, stop_loss=95.0, take_profit=110.0
    )
    assert sc_other["rr_ratio"] == 2.0 and sc_other["valid"] is False
    sc_zero_risk = build_quant_scorecard(
        strategy_id="strat1", direction="OTHER", confidence=0.9, entry_price=100.0, stop_loss=100.0, take_profit=110.0
    )
    assert sc_zero_risk["rr_ratio"] is None

    with pytest.raises(ValueError, match="analysis is required"):
        attach_quant_scorecard(None, sc_buy)

    analysis = SimpleNamespace(confluence_factors_json=None)
    attach_quant_scorecard(analysis, sc_buy)
    assert extract_quant_scorecard(analysis) == sc_buy
    assert extract_quant_scorecard(None) is None
    assert extract_quant_scorecard(SimpleNamespace(confluence_factors_json="")) is None
    assert extract_quant_scorecard(SimpleNamespace(confluence_factors_json="{bad_json")) is None
    assert extract_quant_scorecard(SimpleNamespace(confluence_factors_json='["not_dict"]')) is None

    # validate_quant_scorecard failure modes
    assert validate_quant_scorecard(None, min_confidence=0.5, min_rr_ratio=1.0)[0] is False
    assert validate_quant_scorecard({}, min_confidence=0.5, min_rr_ratio=1.0)[0] is False
    assert validate_quant_scorecard({**sc_buy, "valid": False}, min_confidence=0.5, min_rr_ratio=1.0)[0] is False
    assert (
        validate_quant_scorecard({**sc_buy, "scorecard_version": 99}, min_confidence=0.5, min_rr_ratio=1.0)[0] is False
    )
    assert validate_quant_scorecard({**sc_buy, "strategy_id": ""}, min_confidence=0.5, min_rr_ratio=1.0)[0] is False
    assert validate_quant_scorecard({**sc_buy, "direction": "hold"}, min_confidence=0.5, min_rr_ratio=1.0)[0] is False
    assert validate_quant_scorecard({**sc_buy, "confidence": None}, min_confidence=0.5, min_rr_ratio=1.0)[0] is False
    assert validate_quant_scorecard({**sc_buy, "confidence": 0.2}, min_confidence=0.5, min_rr_ratio=1.0)[0] is False
    assert validate_quant_scorecard({**sc_buy, "rr_ratio": None}, min_confidence=0.5, min_rr_ratio=1.0)[0] is False
    assert validate_quant_scorecard({**sc_buy, "rr_ratio": 0.5}, min_confidence=0.5, min_rr_ratio=1.0)[0] is False
    assert validate_quant_scorecard(sc_buy, min_confidence=0.5, min_rr_ratio=1.0)[0] is True

    # evaluate_analysis_scorecard all paths
    assert (
        evaluate_analysis_scorecard(
            decision_source="edge_registry",
            quant_scorecard=sc_buy,
            min_confidence=0.5,
            min_rr_ratio=1.0,
            min_confluence=7,
        )[0]
        is True
    )
    assert (
        evaluate_analysis_scorecard(
            decision_source="edge_registry",
            quant_scorecard=None,
            min_confidence=0.5,
            min_rr_ratio=1.0,
            min_confluence=7,
        )[0]
        is False
    )
    assert (
        evaluate_analysis_scorecard(
            decision_source="concordant", quant_scorecard=None, min_confidence=0.5, min_rr_ratio=1.0, min_confluence=7
        )[0]
        is False
    )
    assert (
        evaluate_analysis_scorecard(
            decision_source="llm_stage2",
            quant_scorecard=None,
            confluence_score=None,
            priced_in_score=2,
            min_confidence=0.5,
            min_rr_ratio=1.0,
            min_confluence=7,
        )[0]
        is False
    )
    assert (
        evaluate_analysis_scorecard(
            decision_source="llm_stage2",
            quant_scorecard=None,
            confluence_score=8,
            priced_in_score=None,
            min_confidence=0.5,
            min_rr_ratio=1.0,
            min_confluence=7,
        )[0]
        is False
    )
    assert (
        evaluate_analysis_scorecard(
            decision_source="llm_stage2",
            quant_scorecard=None,
            confluence_score=8,
            priced_in_score="bad",
            min_confidence=0.5,
            min_rr_ratio=1.0,
            min_confluence=7,
        )[0]
        is False
    )
    assert (
        evaluate_analysis_scorecard(
            decision_source="llm_stage2",
            quant_scorecard=None,
            confluence_score=8,
            priced_in_score=85,
            min_confidence=0.5,
            min_rr_ratio=1.0,
            min_confluence=7,
        )[0]
        is False
    )
    assert (
        evaluate_analysis_scorecard(
            decision_source="llm_stage2",
            quant_scorecard=None,
            confluence_score=5,
            priced_in_score=3,
            min_confidence=0.5,
            min_rr_ratio=1.0,
            min_confluence=7,
        )[0]
        is False
    )
    assert (
        evaluate_analysis_scorecard(
            decision_source="llm_stage2",
            quant_scorecard=None,
            confluence_score=8,
            priced_in_score=3,
            min_confidence=0.5,
            min_rr_ratio=1.0,
            min_confluence=7,
        )[0]
        is True
    )


def test_trailing_math_remaining_branches() -> None:
    assert parse_trailing_override({"mode": "ai_r_ratchet"}) == {"mode": "ai_r_ratchet"}
    assert parse_trailing_override('{"be_trigger_r": 0.5}') == {"be_trigger_r": 0.5}
    assert parse_trailing_override("[1, 2]") == {}
    assert parse_trailing_override("{bad_json") == {}
    assert parse_trailing_override(None) == {}

    # Missing preset & missing triggers -> (None, "")
    assert compute_r_ratchet_stop(
        direction="BUY", entry_price=100.0, initial_sl=90.0, current_sl=None, favorable_price=120.0, override_cfg={}
    ) == (None, "")

    # Bool / bad numeric / non-positive prices -> _opt_float returns None -> fail closed
    bool_entry: object = True
    bad_entry: object = "bad"
    assert compute_r_ratchet_stop(
        direction="BUY",
        entry_price=bool_entry,
        initial_sl=90.0,
        current_sl=None,
        favorable_price=120.0,
        override_cfg={"mode": "ai_r_ratchet"},
    ) == (None, "")
    assert compute_r_ratchet_stop(
        direction="BUY",
        entry_price=bad_entry,
        initial_sl=90.0,
        current_sl=None,
        favorable_price=120.0,
        override_cfg={"mode": "ai_r_ratchet"},
    ) == (None, "")
    assert compute_r_ratchet_stop(
        direction="BUY",
        entry_price=0.0,
        initial_sl=90.0,
        current_sl=None,
        favorable_price=120.0,
        override_cfg={"mode": "ai_r_ratchet"},
    ) == (None, "")
    assert compute_r_ratchet_stop(
        direction="BUY",
        entry_price=100.0,
        initial_sl=100.0,
        current_sl=None,
        favorable_price=120.0,
        override_cfg={"mode": "ai_r_ratchet"},
    ) == (None, "")

    # Invalid direction
    assert compute_r_ratchet_stop(
        direction="HOLD",
        entry_price=100.0,
        initial_sl=90.0,
        current_sl=None,
        favorable_price=120.0,
        override_cfg={"mode": "ai_r_ratchet"},
    ) == (None, "")

    # Insufficient favorable move & negative target SL
    assert compute_r_ratchet_stop(
        direction="BUY",
        entry_price=100.0,
        initial_sl=90.0,
        current_sl=None,
        favorable_price=101.0,
        override_cfg={"mode": "ai_r_ratchet"},
    ) == (None, "")

    # Buy & sell loosening prevention
    assert compute_r_ratchet_stop(
        direction="BUY",
        entry_price=100.0,
        initial_sl=90.0,
        current_sl=105.0,
        favorable_price=114.0,
        override_cfg={"mode": "ai_r_ratchet"},
    ) == (None, "")
    assert compute_r_ratchet_stop(
        direction="SELL",
        entry_price=100.0,
        initial_sl=110.0,
        current_sl=90.0,
        favorable_price=82.0,
        override_cfg={"mode": "ai_r_ratchet"},
    ) == (None, "")

    # Triggered buy BE & sell ratchet (AI_R_RATCHET_MODE: 1.35R->+0.25R, 1.75R->+1.00R)
    new_sl, lbl = compute_r_ratchet_stop(
        direction="SELL",
        entry_price=100.0,
        initial_sl=110.0,
        current_sl=105.0,
        favorable_price=80.0,
        override_cfg={"mode": "ai_r_ratchet"},
    )
    assert new_sl == 90.0 and "r_ratchet" in lbl
    be_sl, be_lbl = compute_r_ratchet_stop(
        direction="BUY",
        entry_price=100.0,
        initial_sl=90.0,
        current_sl=None,
        favorable_price=114.0,
        override_cfg={"mode": "ai_r_ratchet"},
    )
    assert be_sl == 102.5 and "be_triggered" in be_lbl
