"""
Unit, edge-case, and Hypothesis property tests for Phase 1 Asymmetric Brier-Weighted
Decision Ensemble (`decision_ensemble.py`), Model-Specific OOF Calibrator (`decision_calibrator.py`),
and Decision Primitive enhancements (`decision_primitives.py`).
"""

from __future__ import annotations

import asyncio
import json
import math
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

from hypothesis import given, settings as hyp_settings, strategies as st
import pytest
from typesafe_sdk import ChoiceAnswer, NoulAnswer, ScoreAnswer, Usage

from monika.application.calibration.decision_calibrator import (
    DecisionCalibratorEntry,
    DecisionModelCalibrator,
    compute_calibration_metrics,
    get_decision_calibrator,
    reset_decision_calibrator,
)
from monika.core.primitives.decision_ensemble import (
    DecisionEnsembleRuntimeConfig,
    RollingBrierTracker,
    compute_dynamic_brier_weights,
    fuse_binary_probabilities,
    get_rolling_brier_tracker,
    js_divergence,
    resolve_ensemble_config,
    run_decision_ensemble,
    temperature_smooth_probs,
)
from monika.core.primitives.decision_primitives import (
    BoxAnswer,
    Choice,
    Noul,
    RichDecisionResponse,
    RichNoulAnswer,
    Score,
    decision_questions_to_schema,
    normalize_decisions_questions,
    parse_decision_response_to_dict,
    parse_decisions_json_response,
    parse_noul_bool,
    score_distribution_stats,
    shannon_entropy,
)


def test_decision_primitives_phase1_helpers() -> None:
    """Verify parse_noul_bool, shannon_entropy, score_distribution_stats, BoxAnswer, and primary_keys."""
    assert parse_noul_bool(True) is True
    assert parse_noul_bool(False) is False
    assert parse_noul_bool(0.75) is True
    assert parse_noul_bool(0.25) is False
    assert parse_noul_bool(float("nan"), default=True) is True
    assert parse_noul_bool("YES") is True
    assert parse_noul_bool("NO") is False
    assert parse_noul_bool("indeterminate", default=True) is True
    assert parse_noul_bool(object(), default=False) is False

    assert shannon_entropy([]) == 0.0
    assert shannon_entropy([0.0, float("nan")]) == 0.0
    assert shannon_entropy([1.0, 1e-15]) == pytest.approx(0.0)
    assert math.isclose(shannon_entropy({"a": 0.5, "b": 0.5}), 1.0, rel_tol=1e-6)

    assert score_distribution_stats(None) == (0.0, 0.0, False)
    assert score_distribution_stats({True: 1.0, "bad": "x", "1": float("nan"), "2": 0.0}) == (0.0, 0.0, False)
    mean, std, bimodal = score_distribution_stats({"0": 0.5, "3": 0.5})
    assert math.isclose(mean, 1.5, rel_tol=1e-6)
    assert math.isclose(std, 1.5, rel_tol=1e-6)
    assert bimodal is True

    mean_uni, std_uni, bimodal_uni = score_distribution_stats({"2": 0.9, "3": 0.1})
    assert mean_uni < 2.2 and std_uni < 0.5 and bimodal_uni is False


def test_parse_decisions_json_and_primary_keys_collapse_fix() -> None:
    """Verify native Noul confidence preservation, box parsing, indeterminate schema, and primary_keys min()."""
    raw = {
        "model": "typesafe/jev-1.14",
        "usage": {"input_tokens": 20, "output_tokens": 0},
        "answers": {
            "primary_q": {"noul": "YES", "confidence": 0.91},
            "secondary_q": {"choice": "low", "confidence": 0.25, "probabilities": {"low": 0.95, "high": 0.05}},
            "urgent_s": {
                "score": 1,
                "confidence": 0.88,
                "probabilities": {"0": 0.40, "1": 0.10, "3": 0.50},
            },
            "box_q": {"type": "box", "box": "buy_zone", "confidence": 0.80, "label": "zone"},
        },
    }
    resp = parse_decisions_json_response(raw, default_model="fallback")
    assert isinstance(resp, RichDecisionResponse)
    assert isinstance(resp.answers["primary_q"], RichNoulAnswer)
    assert isinstance(resp.answers["primary_q"], NoulAnswer)
    assert math.isclose(resp.answers["primary_q"].confidence, 0.91, rel_tol=1e-6)
    assert isinstance(resp.boxes["box_q"], BoxAnswer)
    assert resp.boxes["box_q"].box == "buy_zone"
    assert resp.boxes["box_q"].label == "zone"

    parsed_all = parse_decision_response_to_dict(resp)
    assert parsed_all["_confidence"] == pytest.approx(0.25)

    parsed_pk = parse_decision_response_to_dict(resp, primary_keys=["primary_q"])
    assert parsed_pk["_confidence"] == pytest.approx(0.91)
    assert parsed_pk["_noul_probs"]["primary_q"] == pytest.approx(1.0)
    assert "urgent_s" in parsed_pk["_bimodal_questions"]
    assert parsed_pk["box_q"] == "buy_zone"

    # primary_keys matching no keys falls back to min(all confidences)
    parsed_miss = parse_decision_response_to_dict(resp, primary_keys=["missing_key"])
    assert parsed_miss["_confidence"] == pytest.approx(0.25)

    # BoxAnswer directly inside DecisionResponse.answers
    resp_box_direct = parse_decisions_json_response(
        {"model": "m", "answers": {"bx": {"type": "box", "box": "ok", "confidence": 0.7}, "bx_inf": {"box": "zone2"}}},
        default_model="m",
    )
    resp_box_direct.answers["bx_direct"] = BoxAnswer(box="top", confidence=0.66)
    resp_box_direct.boxes["not_a_box"] = "ignore"
    out_bx = parse_decision_response_to_dict(resp_box_direct)
    assert out_bx["bx_direct"] == "top" and out_bx["bx_inf"] == "zone2"
    assert parse_decisions_json_response({"answers": {"n1": {"type": "noul", "noul": 0.4}}}, default_model="m").answers[
        "n1"
    ].noul == pytest.approx(0.4)

    q_dict = {
        "verdict": Choice(instructions="Judge", criteria={"YES": "ok", "NO": "bad"}),
        "verdict2": Choice(instructions="Already", criteria={"yes": "y", "indeterminate": "unsure"}),
        "flag": Noul(instructions="Valid?", criteria={"true": "yes", "false": "no"}),
        "risk": Score(instructions="Risk", criteria=["low", "high"]),
        "d_choice": {"type": "choice", "options": {"a": "1", "indeterminate": "u"}},
        "d_choice_add": {"type": "choice", "options": {"a": "1", "b": "2"}},
        "d_score_bad": {"type": "score", "instructions": "bad"},
        "obj_choice": SimpleNamespace(instructions="ObjC", type="choice", criteria={"a": "1", "b": "2"}),
        "obj_score": SimpleNamespace(instructions="ObjS", type="score", criteria=["l1", "l2"]),
        "plain_str": "Evaluate plain",
    }
    norm = normalize_decisions_questions(q_dict, allow_indeterminate=True, strict=False)
    assert "indeterminate" in norm["verdict"]["criteria"]
    assert norm["plain_str"]["instructions"] == "Evaluate plain"
    sch = decision_questions_to_schema(q_dict, allow_indeterminate=True)
    assert "indeterminate" in sch["properties"]["verdict"]["enum"]
    assert "indeterminate" in sch["properties"]["d_choice"]["enum"]
    assert "indeterminate" in sch["properties"]["d_choice_add"]["enum"]

    # ScoreAnswer bimodal inside parse_decision_response_to_dict
    score_bimod = parse_decisions_json_response(
        {
            "model": "m",
            "answers": {
                "sc": {"type": "score", "score": 1, "confidence": 0.8, "probabilities": {"0": 0.5, "3": 0.5}},
                "n_bool": {"noul": False, "confidence": 0.9},
            },
        },
        default_model="m",
    )
    out_sc = parse_decision_response_to_dict(score_bimod)
    assert "sc" in out_sc["_bimodal_questions"] and out_sc["n_bool"] == "NO"


def test_decision_ensemble_math_and_tracker() -> None:
    """Verify ensemble config, temperature smoothing, JSD, Brier weighting, tracker, and fusion branches."""
    assert resolve_ensemble_config(None).enabled is True
    assert resolve_ensemble_config({"llm": "bad"}).enabled is True
    assert resolve_ensemble_config({"llm": {"decision_ensemble": "bad"}}).enabled is True
    cfg = resolve_ensemble_config(
        {
            "llm": {
                "decision_ensemble": {
                    "enabled": False,
                    "primary_weight": 0.72,
                    "secondary_weight": 0.28,
                    "smoothing_alpha": 0.05,
                    "secondary_model": "opencode/jev-1.13-free",
                    "secondary_timeout_seconds": 0.5,
                    "jsd_escalation_threshold": 0.15,
                }
            }
        }
    )
    assert cfg.enabled is False and cfg.secondary_timeout_seconds == 0.5

    assert temperature_smooth_probs({}) == {}
    assert temperature_smooth_probs({"a": 0.0, "b": 0.0}, alpha=0.0) == {"a": 0.5, "b": 0.5}
    sm = temperature_smooth_probs({"pos": 1.0, "neg": 0.0}, alpha=0.05)
    assert sm["pos"] == pytest.approx(0.975) and sm["neg"] == pytest.approx(0.025)

    assert js_divergence({}, {}) == 0.0
    assert js_divergence({"pos": 0.8, "neg": 0.2}, {"pos": 0.8, "neg": 0.2}) == pytest.approx(0.0, abs=1e-9)
    assert js_divergence({"pos": 0.99, "neg": 0.01}, {"pos": 0.01, "neg": 0.99}) > 0.7

    w_def = compute_dynamic_brier_weights(None, None)
    assert w_def == (0.72, 0.28)
    w_dyn = compute_dynamic_brier_weights(0.02, 0.08)
    assert w_dyn == (0.8, 0.2)
    w_clipped = compute_dynamic_brier_weights(0.0001, 1.0)
    assert w_clipped == (0.85, 0.15)
    assert compute_dynamic_brier_weights(0.1, float("nan")) == (0.72, 0.28)

    tracker = RollingBrierTracker(max_samples=15)
    tracker.record("gemini-decision-1", "debate", True, 1)  # bool prob ignored
    tracker.record("gemini-decision-1", "debate", float("nan"), 1)  # nan ignored
    for _ in range(9):
        tracker.record("gemini-decision-1", "debate", 0.9, 1)
    assert tracker.get_brier("gemini-decision-1", "debate", min_samples=10) is None
    tracker.record("gemini-decision-1", "debate", 0.9, True)
    assert tracker.get_brier("gemini-decision-1", "debate", min_samples=10) == pytest.approx(0.01)
    tracker.clear()
    assert tracker.get_brier("gemini-decision-1", "debate", min_samples=1) is None
    assert get_rolling_brier_tracker() is get_rolling_brier_tracker()

    # Fusion cases: disagree->escalate, primary-only, secondary-only, both-None fail-closed
    v_dis = fuse_binary_probabilities(0.90, 0.0)
    assert v_dis.disagreement is True and v_dis.escalate_to_system2 is True and v_dis.flagged is True
    v_p = fuse_binary_probabilities(0.20, None)
    assert v_p.primary_available is True and v_p.secondary_available is False and v_p.flagged is False
    v_s = fuse_binary_probabilities(None, 0.95)
    assert v_s.primary_available is False and v_s.secondary_available is True and v_s.flagged is True
    v_fail = fuse_binary_probabilities(None, None)
    assert v_fail.p_fused == 1.0 and v_fail.escalate_to_system2 is True and v_fail.flagged is True


@pytest.mark.asyncio
async def test_run_decision_ensemble_parallel_timeout_and_fallback() -> None:
    """Verify TaskGroup parallel execution, 1.2s secondary timeout cap, exception fallback, and calibration."""
    cfg = DecisionEnsembleRuntimeConfig(enabled=True, secondary_timeout_seconds=0.2)

    async def _fast_primary() -> dict[str, Any]:
        return {"prob": 0.90}

    async def _slow_secondary() -> dict[str, Any]:
        await asyncio.sleep(2.0)
        return {"prob": 0.10}

    verdict_to = await run_decision_ensemble(
        primary_call=_fast_primary,
        secondary_call=_slow_secondary,
        extract_prob=lambda d: float(d["prob"]),
        config=cfg,
        task_role="test_timeout",
    )
    assert verdict_to.primary_available is True
    assert verdict_to.secondary_available is False
    assert verdict_to.p_fused == pytest.approx(0.90)

    async def _fail_primary() -> dict[str, Any]:
        raise RuntimeError("primary boom")

    async def _fail_secondary() -> dict[str, Any]:
        raise RuntimeError("secondary boom")

    verdict_fail = await run_decision_ensemble(
        primary_call=_fail_primary,
        secondary_call=_fail_secondary,
        extract_prob=lambda d: float(d["prob"]),
        config=cfg,
        task_role="test_both_fail",
    )
    assert verdict_fail.primary_available is False and verdict_fail.secondary_available is False
    assert verdict_fail.escalate_to_system2 is True and verdict_fail.flagged is True

    async def _ok_secondary() -> dict[str, Any]:
        return {"prob": 0.80}

    tracker = RollingBrierTracker()
    for _ in range(10):
        tracker.record("gemini-decision-1", "eval", 0.95, 1)
        tracker.record("opencode/jev-1.13-free", "eval", 0.70, 1)

    verdict_ok = await run_decision_ensemble(
        primary_call=_fast_primary,
        secondary_call=_ok_secondary,
        extract_prob=lambda d: float(d["prob"]),
        config=cfg,
        primary_calibrator=lambda p: p * 0.9,
        secondary_calibrator=lambda p: p,
        task_role="eval",
        tracker=tracker,
    )
    assert verdict_ok.primary_available and verdict_ok.secondary_available
    assert verdict_ok.w_primary > 0.75

    # Disabled config runs primary only without invoking secondary task
    sec_called = False

    async def _never_sec() -> dict[str, Any]:
        nonlocal sec_called
        sec_called = True
        return {"prob": 0.1}

    verdict_disabled = await run_decision_ensemble(
        primary_call=_fast_primary,
        secondary_call=_never_sec,
        extract_prob=lambda d: float(d["prob"]),
        config=DecisionEnsembleRuntimeConfig(enabled=False),
        task_role="disabled_test",
    )
    assert sec_called is False and verdict_disabled.primary_available is True


@given(
    p=st.one_of(st.none(), st.floats(allow_nan=True, allow_infinity=True)),
    s=st.one_of(st.none(), st.floats(allow_nan=True, allow_infinity=True)),
)
@hyp_settings(max_examples=80)
def test_ensemble_property_bounds(p: float | None, s: float | None) -> None:
    """Hypothesis property check: fusion always produces finite probabilities in [0, 1] and valid JSD."""
    verdict = fuse_binary_probabilities(p, s)
    assert 0.0 <= verdict.p_fused <= 1.0
    assert 0.0 <= verdict.jsd <= 1.0
    if (p is None or not math.isfinite(p)) and (s is None or not math.isfinite(s)):
        assert verdict.flagged is True and verdict.escalate_to_system2 is True


@pytest.mark.asyncio
async def test_decision_calibrator_oos_selection_and_store_roundtrip() -> None:
    """Verify OOF calibrator auto-selects PAV/Platt/raw, fails closed on NaN/bool, and persists via store."""
    assert compute_calibration_metrics([], []) == {"brier": 1.0, "ece": 1.0, "brier_skill_score": 0.0}
    m_deg = compute_calibration_metrics([0.2, 0.2, 0.2], [1, 1, 1])
    assert m_deg["brier_skill_score"] == 0.0

    reset_decision_calibrator()
    cal = get_decision_calibrator()
    # < 20 samples -> conservative raw fallback
    small_entry = cal.fit("gemini-decision-1", "s6", "q1", [0.8] * 10, [1] * 10)
    assert small_entry.active_method == "raw"

    # Overconfident miscalibrated Gemini-style data (>= 24 samples, clear monotonic improvement)
    probs = [0.95] * 8 + [0.90] * 6 + [0.85] * 6 + [0.20] * 6 + [0.10] * 6
    outcomes = [1, 0, 1, 0, 1, 1, 0, 1, 1, 0, 1, 0, 1, 1, 0, 1, 0, 1, 0, 1, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0]
    entry = cal.fit("gemini-decision-1", "s6", "*", probs, outcomes, min_samples=20, min_oos=8)
    assert entry.active_method in ("isotonic_pav", "platt", "raw")
    assert 0.0 <= cal.calibrate("gemini-decision-1", "s6", "any_q", 0.90) <= 1.0

    # Non-improvable constant-probability data -> raw OOS fallback
    flat_p = [0.5] * 28
    flat_y = [1] * 14 + [0] * 14
    flat_entry = cal.fit("jev-1.13", "s6", "q_flat", flat_p, flat_y, min_samples=20, min_oos=8)
    assert flat_entry.active_method == "raw"

    # Train/test OOS gate selecting Platt directly inside fit()
    from unittest.mock import patch as _patch

    platt_p = [0.05 if y == 0 else 0.95 for y in ([1, 0] * 15)]
    with _patch(
        "monika.application.calibration.decision_calibrator.evaluate_oos_brier_gate",
        return_value={"calibration_active": True, "active_method": "platt"},
    ):
        platt_fit = cal.fit("m_platt", "s6", "q_platt", platt_p, [1, 0] * 15, min_samples=20, min_oos=8)
    assert platt_fit.active_method == "platt"

    with _patch(
        "monika.application.calibration.decision_calibrator.evaluate_oos_brier_gate",
        return_value={"calibration_active": True, "active_method": "isotonic_pav"},
    ):
        pav_fit = cal.fit("m_pav", "s6", "q_pav", platt_p, [1, 0] * 15, min_samples=20, min_oos=8)
    assert pav_fit.active_method == "isotonic_pav"

    # Explicit Platt + PAV entry deserialization and edge calibrate branches
    pav_e = DecisionCalibratorEntry.from_dict(
        {
            "model_name": "m1",
            "task_role": "r1",
            "question_key": "k1",
            "active_method": "isotonic_pav",
            "pav_bins": [{"min_x": 0.0, "max_x": 1.0, "calibrated_prob": 0.42}],
        }
    )
    platt_e = DecisionCalibratorEntry.from_dict(
        {
            "model_name": "m2",
            "task_role": "r2",
            "question_key": "k2",
            "active_method": "platt",
            "platt_params": [1.2, -0.3],
        }
    )
    assert "k1" in json.dumps(pav_e.to_dict())
    loaded = cal.load_snapshot({"bad": "skip", "1": pav_e.to_dict(), "2": platt_e.to_dict(), "3": {}})
    assert loaded == 2
    assert cal.calibrate("m1", "r1", "k1", 0.5) == pytest.approx(0.42)
    assert 0.0 <= cal.calibrate("m2", "r2", "k2", 0.5) <= 1.0
    bool_input: Any = True
    assert cal.calibrate("m1", "r1", "k1", bool_input) == 0.0
    assert cal.calibrate("m1", "r1", "k1", float("nan")) == 0.0
    assert cal.calibrate("unknown", "r", "k", 0.77) == pytest.approx(0.77)

    # Empty PAV fallback guard -> returns rounded rc
    cal.load_snapshot(
        {
            "broken_pav": {
                "model_name": "m3",
                "task_role": "r3",
                "question_key": "k3",
                "active_method": "isotonic_pav",
                "pav_bins": [],
            }
        }
    )
    assert cal.calibrate("m3", "r3", "k3", 0.61) == pytest.approx(0.61)

    stored: dict[str, str] = {}
    mock_store = SimpleNamespace(
        upsert_system_config_value=AsyncMock(side_effect=lambda k, v, **_kw: stored.__setitem__(k, v)),
        get_system_config_value=AsyncMock(side_effect=lambda k, **_kw: stored.get(k)),
    )
    await cal.save_to_store(None, store=mock_store)
    cal.clear()
    assert await cal.load_from_store(None, store=mock_store) >= 3

    empty_store = SimpleNamespace(get_system_config_value=AsyncMock(side_effect=[None, "[]"]))
    assert await cal.load_from_store(None, store=empty_store) == 0
    assert await cal.load_from_store(None, store=empty_store) == 0


def test_build_rich_decision_models_supports_pydantic_sdk_v07_bases() -> None:
    """Verify RichNoulAnswer & RichDecisionResponse build cleanly over Pydantic v2 bases (typesafe-sdk >= 0.7)."""
    from pydantic import BaseModel
    from monika.core.primitives.decision_primitives import BoxAnswer, _build_rich_decision_models

    class _FakePydanticNoul(BaseModel):
        noul: float

    class _FakePydanticResp(BaseModel):
        model: str
        answers: dict[str, Any] = {}
        usage: Any = None

    PydRichNoul, PydRichResp = _build_rich_decision_models(_FakePydanticNoul, _FakePydanticResp)
    ans = PydRichNoul(noul=0.82, confidence=0.91)
    assert isinstance(ans, _FakePydanticNoul)
    assert ans.confidence == pytest.approx(0.91)

    bx = BoxAnswer(box="buy_zone", confidence=0.75, label="zone")
    resp = PydRichResp(model="jev-latest", answers={"q": ans}, usage=None, boxes={"b": bx})
    assert isinstance(resp, _FakePydanticResp)
    assert resp.boxes["b"] == bx
    resp_empty = PydRichResp(model="jev-latest")
    assert resp_empty.boxes == {}
