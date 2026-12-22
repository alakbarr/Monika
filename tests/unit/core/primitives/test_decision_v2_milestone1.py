"""Milestone 1 regression, contract, and property-based tests for Decision Fabric v2."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import math
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from hypothesis import given, settings as hyp_settings, strategies as st
import pytest
from typesafe_sdk import Noul, NoulAnswer, Score, ScoreAnswer, SystemOneResponse, Usage

from monika.application.calibration.decision_calibrator import (
    get_decision_calibrator,
    reset_decision_calibrator,
)
from monika.core.primitives._decision_parsing import BoxAnswer
from monika.core.primitives.decision_ensemble import (
    RollingBrierTracker,
    fuse_binary_probabilities,
    js_divergence,
    resolve_ensemble_config,
    run_decision_ensemble,
    temperature_smooth_probs,
)
from monika.core.primitives.decision_primitives import (
    decision_questions_to_schema,
    is_score_uncertain,
    normalize_decisions_questions,
    parse_decision_response_to_dict,
    remap_sanitized_decision_answers,
    sanitize_decision_question_key,
    sanitize_decision_question_map,
)
from monika.domain.ports.runtime_ports import resolve_native_decision_client
from monika.infrastructure.llm.compaction.summary import score_turns_salience_with_decision_model
from monika.infrastructure.providers.gemini.decision_provider import GeminiDecisionProvider


def test_noul_criteria_modes_zero_based_score_and_key_sanitizer() -> None:
    """Verify D1 (noul_criteria_mode), D10 (0-based Score + spread conf), and 64-char ASCII key sanitizer."""
    q_noul = Noul(instructions="Toxic setup?", criteria={"true": "Corporate fraud", "false": "Routine dip"})
    g_native = normalize_decisions_questions({"q": q_noul}, noul_criteria_mode="google_native")
    assert g_native["q"]["criteria"] == {"true_description": "Corporate fraud", "false_description": "Routine dip"}
    p_mode = normalize_decisions_questions({"q": q_noul}, noul_criteria_mode="preserve")
    assert p_mode["q"]["criteria"] == {"true": "Corporate fraud", "false": "Routine dip"}
    f_mode = normalize_decisions_questions({"q": q_noul}, noul_criteria_mode="fold")
    assert "criteria" not in f_mode["q"] and "Corporate fraud" in f_mode["q"]["instructions"]
    o_mode = normalize_decisions_questions({"q": q_noul}, noul_criteria_mode="omit")
    assert o_mode["q"] == {"type": "noul", "instructions": "Toxic setup?"}

    # 0-based Score schema parity + rubric descriptions
    schema = decision_questions_to_schema(
        {
            "urg": Score(instructions="Urgency", criteria=["Noise", "Low", "High", "Critical"]),
            "urg_d": {"type": "score", "instructions": "Severity", "criteria": ["Safe", "Bad", "Worst"]},
        },
        zero_based_score=True,
    )
    assert schema["properties"]["urg"]["minimum"] == 0
    assert schema["properties"]["urg"]["maximum"] == 3
    assert "0=Noise" in schema["properties"]["urg"]["description"]
    assert schema["properties"]["urg_d"]["minimum"] == 0
    assert schema["properties"]["urg_d"]["maximum"] == 2

    # Score spread confidence extraction & uncertainty helper
    resp = SystemOneResponse(
        model="gemini-decision-2",
        answers={
            "urg": ScoreAnswer(
                score=2.0, confidence=0.31, legend={0: "A", 1: "B", 2: "C"}, probabilities={0: 0.2, 1: 0.2, 2: 0.6}
            ),
        },
        usage=Usage(input_tokens=40, output_tokens=0),
    )
    parsed = parse_decision_response_to_dict(resp)
    assert parsed["_score_spread_confidences"]["urg"] == pytest.approx(0.31)
    assert is_score_uncertain(parsed, "urg", min_spread_confidence=0.50) is True
    assert is_score_uncertain(None, "urg") is True

    # 64-char ASCII key sanitizer + roundtrip remap
    long_orig = "tool_0__mcp.tradingview.super_long_chart_overlay_drawing_persistence_manager_v2.extra"
    used: set[str] = set()
    w1 = sanitize_decision_question_key(long_orig, used)
    w2 = sanitize_decision_question_key(long_orig, used)
    assert len(w1) <= 64 and len(w2) <= 64 and w1 != w2
    assert "." not in w1 and "." not in w2
    assert sanitize_decision_question_key("!!!", set()) == "q_key"

    s_map, w2o = sanitize_decision_question_map({long_orig: q_noul, "clean_k": q_noul})
    fake_dict = {
        next(k for k, v in w2o.items() if v == long_orig): "YES",
        "clean_k": "NO",
        "_noul_probs": {next(k for k, v in w2o.items() if v == long_orig): 0.91},
    }
    remapped = remap_sanitized_decision_answers(fake_dict, w2o)
    assert remapped[long_orig] == "YES"
    assert remapped["_noul_probs"][long_orig] == pytest.approx(0.91)


@pytest.mark.asyncio
async def test_selective_uncertainty_vision_guard_and_positive_orientation() -> None:
    """Verify D5 fixes: positive_is_hazard=False fail-closed, selective band, and multimodal vision guard."""
    # Both fail with positive_is_hazard=False -> p_fused=0.0, flagged=False, escalate=True (fail-closed approval!)
    v_pos_fail = fuse_binary_probabilities(None, None, positive_is_hazard=False)
    assert v_pos_fail.p_fused == 0.0
    assert v_pos_fail.flagged is False
    assert v_pos_fail.escalate_to_system2 is True

    # Selective-uncertainty skips secondary when primary is outside [0.10, 0.90]
    cfg = resolve_ensemble_config(
        {
            "llm": {
                "decision_ensemble": {
                    "mode": "selective_uncertainty",
                    "uncertainty_band_low": 0.10,
                    "uncertainty_band_high": 0.90,
                }
            }
        }
    )
    assert cfg.mode == "selective_uncertainty" and cfg.primary_weight == pytest.approx(0.75)

    sec_calls = 0

    async def _sec() -> dict[str, float]:
        nonlocal sec_calls
        sec_calls += 1
        return {"p": 0.50}

    v_confident = await run_decision_ensemble(
        primary_call=AsyncMock(return_value={"p": 0.02}),
        secondary_call=_sec,
        extract_prob=lambda d: float(d["p"]),
        config=cfg,
        task_role="triage",
    )
    assert sec_calls == 0 and v_confident.p_fused == pytest.approx(0.02)

    # Multimodal vision guard skips text-only secondary even inside uncertain band
    v_mm = await run_decision_ensemble(
        primary_call=AsyncMock(return_value={"p": 0.52}),
        secondary_call=_sec,
        extract_prob=lambda d: float(d["p"]),
        config=cfg,
        is_multimodal=True,
        secondary_supports_vision=False,
        task_role="zoma",
    )
    assert sec_calls == 0 and v_mm.secondary_available is False


@given(
    p=st.one_of(st.none(), st.floats(allow_nan=True, allow_infinity=True)),
    s=st.one_of(st.none(), st.floats(allow_nan=True, allow_infinity=True)),
    hazard=st.booleans(),
)
@hyp_settings(max_examples=80)
def test_ensemble_property_positive_and_hazard_bounds(p: float | None, s: float | None, hazard: bool) -> None:
    """Hypothesis check across extremes/NaN/Inf for both positive and hazard polarity."""
    v = fuse_binary_probabilities(p, s, positive_is_hazard=hazard)
    assert math.isfinite(v.p_fused) and 0.0 <= v.p_fused <= 1.0
    assert math.isfinite(v.jsd) and 0.0 <= v.jsd <= 1.0
    assert math.isfinite(js_divergence({"a": 0.0, "b": 1.0}, {"a": float("nan"), "b": 0.0}))
    assert sum(temperature_smooth_probs({"a": float("nan"), "b": 1.0}, alpha=0.02).values()) == pytest.approx(1.0)


@pytest.mark.asyncio
async def test_compaction_d7_fallback_role_d3_and_calibrator_d6_closed_loop() -> None:
    """Verify D7 index bug fix, D3 fallback_decision_role revival, and D6 closed-loop calibration & drift."""
    # D7: turn[1] has empty content -> turn[2] is idx=2 ('keep__t3') with critical risk rule
    turns = [
        {"role": "user", "content": "Halo Monika"},
        {"role": "assistant", "content": "   "},
        {"role": "user", "content": "ATURAN KERAS: Jangan pernah entry XAUUSD saat spread > 2x"},
    ]
    fake_client = MagicMock()
    fake_client.supports_native_decisions = True
    fake_client.classify_json = AsyncMock(
        return_value={
            "keep__t1": 0.0,
            "keep__t3": 2.9,
            "_score_spread_confidences": {"keep__t1": 0.95, "keep__t3": 0.92},
            "_bimodal_questions": [],
        }
    )
    scored = await score_turns_salience_with_decision_model(turns, client=fake_client, settings={"llm": {}})
    by_idx = {row["index"]: row for row in scored}
    assert by_idx[2]["score"] >= 2.9 and by_idx[2]["preserve_critical_state"] is True
    assert by_idx[0]["score"] == 0.0

    # D3: fallback_decision_role resolves when primary generative role isn't native
    native_cli = SimpleNamespace(supports_native_decisions=True, supports_vision=True, classify_json=AsyncMock())
    gen_cli = SimpleNamespace(supports_native_decisions=False, generate=AsyncMock())
    gw = SimpleNamespace(
        resolve_client_for_role=lambda role, settings=None: gen_cli if role == "portfolio_synthesis" else native_cli
    )
    resolved = resolve_native_decision_client(
        settings={"llm": {}},
        model_gateway=gw,
        gateway_role="portfolio_synthesis",
        task_role="portfolio_synthesis",
        fallback_decision_role="decision_trigger_validator",
    )
    assert resolved is native_cli

    # D6: Closed-loop observation recording -> OOS refit -> drift telemetry -> RollingBrier snapshot roundtrip
    reset_decision_calibrator()
    cal = get_decision_calibrator()
    tracker = RollingBrierTracker()
    base_samples = [
        (0.95, 1),
        (0.94, 0),
        (0.93, 1),
        (0.92, 0),
        (0.91, 1),
        (0.90, 0),
        (0.89, 1),
        (0.88, 0),
        (0.87, 1),
        (0.86, 0),
        (0.15, 0),
        (0.14, 0),
        (0.13, 0),
        (0.12, 0),
        (0.11, 0),
        (0.10, 0),
        (0.09, 0),
        (0.08, 0),
        (0.07, 0),
        (0.06, 0),
        (0.85, 1),
        (0.84, 1),
        (0.20, 0),
        (0.19, 0),
    ]
    for p, y in base_samples:
        assert cal.record_observation("gemini-decision-2", "stage2_prescreen", "decision", p, y) is True
        tracker.record("gemini-decision-2", "stage2_prescreen", p, y)
    assert cal.record_observation("gemini-decision-2", "r", "k", float("nan"), 1) is False
    bucket_key = "gemini-decision-2|stage2_prescreen|decision"
    # Floor min_samples=50 rejects 24-sample buckets
    assert bucket_key not in cal.refit_all_from_observations(min_samples=20, ece_drift_threshold=0.05)
    for p, y in (base_samples * 2)[:30]:
        assert cal.record_observation("gemini-decision-2", "stage2_prescreen", "decision", p, y) is True
        tracker.record("gemini-decision-2", "stage2_prescreen", p, y)
    rep = cal.refit_all_from_observations(min_samples=50, ece_drift_threshold=0.05)
    assert bucket_key in rep and rep[bucket_key]["samples"] == 54
    snap = cal.snapshot()
    cal.clear()
    assert cal.load_snapshot(snap) >= 1

    brier_snap = tracker.snapshot()
    tracker2 = RollingBrierTracker()
    assert tracker2.load_snapshot(brier_snap) == 54


@pytest.mark.asyncio
async def test_gemini_decision_provider_adaptive_pacing_and_default_model() -> None:
    """Verify GeminiDecisionProvider defaults to gemini-decision-2, uses google_native, and adaptive pacing."""
    p_def = GeminiDecisionProvider(free_api_keys=["AIzaKeyA1234567890"])
    assert p_def.model == "gemini-decision-2"

    keys_4 = [f"AIzaPoolKey{i:02d}1234567890" for i in range(4)]
    p_pool = GeminiDecisionProvider(
        free_api_keys=keys_4,
        settings={
            "llm": {
                "decision_ensemble": {
                    "payload_qps_pacing_seconds": 1.5,
                    "multi_key_payload_qps_pacing_seconds": 0.25,
                    "multi_key_pacing_min_keys": 4,
                }
            }
        },
    )
    p_pool._save_token_usage = AsyncMock()
    seen_pacing: list[float] = []
    sent_payloads: list[dict] = []

    class _FakeResp:
        def __init__(self, wire_q_key: str) -> None:
            self.status = 200
            self._wire_q_key = wire_q_key

        async def text(self) -> str:
            return json.dumps(
                {
                    "answers": {self._wire_q_key: {"type": "noul", "noul": 0.92, "confidence": 0.92}},
                    "usage": {"total_input_tokens": 20, "total_output_tokens": 0},
                }
            )

        async def __aenter__(self) -> "_FakeResp":
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

    class _FakeSession:
        def post(self, _url: str, *, headers=None, json=None, timeout=None) -> _FakeResp:
            del headers, timeout
            sent_payloads.append(json)
            wire_k = next(iter(json["questions"].keys()))
            return _FakeResp(wire_k)

    async def _passthru_lease(**kw):
        seen_pacing.append(float(kw["payload_pacing_seconds"]))
        res, *_ = await kw["attempt_fn"](keys_4[0], None)
        return res, keys_4[0]

    long_key = "mcp.server.super_long_question_name_over_64_characters_limit_validation_check"
    with (
        patch(
            "monika.infrastructure.providers.gemini.decision_provider.HttpClientFactory.get_instance",
            return_value=SimpleNamespace(get_session=AsyncMock(return_value=_FakeSession())),
        ),
        patch(
            "monika.infrastructure.providers.gemini.decision_provider.execute_with_gemini_lease",
            side_effect=_passthru_lease,
        ),
    ):
        out = await p_pool.decide(
            "test",
            {long_key: Noul(instructions="Valid?", criteria={"true": "Yes", "false": "No"})},
        )
    assert seen_pacing == [0.25]
    assert long_key in out.answers
    wire_q = next(iter(sent_payloads[0]["questions"].values()))
    assert wire_q["criteria"] == {"true_description": "Yes", "false_description": "No"}


def test_m1_parsing_primitives_and_ensemble_edge_branches() -> None:
    """Close remaining edge branches in _decision_parsing, decision_primitives, and decision_ensemble."""
    score_ctor = getattr(Score, "model_construct", Score)
    assert (
        decision_questions_to_schema({"r": score_ctor(instructions="Rate?", criteria=[])}, zero_based_score=True)[
            "properties"
        ]["r"]["maximum"]
        == 4
    )

    only_t = normalize_decisions_questions(
        {"q": Noul(instructions="Only T", criteria={"true": "Yes"})},
        noul_criteria_mode="google_native",
    )
    assert only_t["q"]["criteria"] == {"true_description": "Yes"}
    only_f_nat = normalize_decisions_questions(
        {"q": Noul(instructions="Only F", criteria={"false": "No"})},
        noul_criteria_mode="google_native",
    )
    assert only_f_nat["q"]["criteria"] == {"false_description": "No"}
    only_t_pres = normalize_decisions_questions(
        {"q": Noul(instructions="Only T", criteria={"true": "Yes"})},
        noul_criteria_mode="preserve",
    )
    assert only_t_pres["q"]["criteria"] == {"true": "Yes"}
    only_f = normalize_decisions_questions(
        {"q": Noul(instructions="Only F", criteria={"false": "No"})},
        noul_criteria_mode="preserve",
    )
    assert only_f["q"]["criteria"] == {"false": "No"}

    remapped_dict = remap_sanitized_decision_answers(
        {"w0": True, "_bimodal_questions": ["w0"], "_custom_meta": {"raw": 1}},
        {"w0": "orig.key"},
    )
    assert remapped_dict["_bimodal_questions"] == ["orig.key"]
    assert remapped_dict["_custom_meta"] == {"raw": 1}
    assert (
        remap_sanitized_decision_answers({"w0": True, "_bimodal_questions": "raw_scalar"}, {"w0": "orig.key"})[
            "_bimodal_questions"
        ]
        == "raw_scalar"
    )

    resp_with_box = SimpleNamespace(
        model="gemini-decision-2",
        answers={"w0": NoulAnswer(noul=0.8)},
        boxes={"w0": BoxAnswer(box=[0.1, 0.1, 0.5, 0.5])},
        usage=None,
    )
    restored = remap_sanitized_decision_answers(resp_with_box, {"w0": "orig.key"})
    assert "orig.key" in restored.answers
    assert "orig.key" in restored.boxes
    assert remap_sanitized_decision_answers(12345, {"w0": "orig.key"}) == 12345

    assert is_score_uncertain({"_bimodal_questions": ["s"]}, "s") is True
    assert is_score_uncertain({"_confidences": "bad"}, "s") is True
    assert is_score_uncertain({"_confidences": {"s": float("nan")}}, "s") is True

    clamped = resolve_ensemble_config(
        {"llm": {"decision_ensemble": {"uncertainty_band_low": 0.9, "uncertainty_band_high": 0.2}}}
    )
    assert (clamped.uncertainty_band_low, clamped.uncertainty_band_high) == (0.10, 0.90)
    assert 0.0 <= js_divergence({"a": True}, {"a": 1.0}) <= 1.0

    tracker = RollingBrierTracker()
    assert tracker.get_samples("m", "r") == ([], [])
    non_map_snap: Any = []
    assert tracker.load_snapshot(non_map_snap) == 0
    tracker.record("m", "r", 0.7, 1)
    assert tracker.get_samples("m", "r") == ([0.7], [1])
    bad_snap: dict[str, Any] = {
        "no_pipe": [[0.5, 1]],
        " | ": [[0.5, 1]],
        "m|r": [[0.5], [True, 1], [float("nan"), 1], [0.8, 0]],
    }
    assert tracker.load_snapshot(bad_snap) == 1

    reset_decision_calibrator()
    cal = get_decision_calibrator()
    assert cal.record_observation("m", "r", "q", True, 1) is False
    assert cal.record_observation("", "r", "q", 0.5, 1) is False
    cal.record_observation("m", "r", "q", 0.6, 1)
    assert cal.refit_all_from_observations(min_samples=20) == {}
    from monika.core.primitives.decision_ensemble import get_rolling_brier_tracker

    rbt = get_rolling_brier_tracker()
    rbt.clear()
    rbt.record("m", "r", 0.8, 1)
    full_snap = cal.snapshot()
    assert "__rolling_brier__" in full_snap
    cal.load_snapshot(full_snap)
    rbt.clear()
    cal.load_snapshot({"__observations__": "bad"})
    cal.load_snapshot({"__observations__": {"bad_key": [[0.5, 1]], " | | ": [[0.5, 1]], "m|r|q": ["bad_pair"]}})
    reset_decision_calibrator()


@pytest.mark.asyncio
async def test_m1_ensemble_cancel_and_always_on_single_secondary_skip() -> None:
    """Propagate CancelledError and support always_on without eligible secondary."""
    cfg_sel = resolve_ensemble_config(
        {"llm": {"decision_ensemble": {"mode": "selective_uncertainty", "enabled": True}}}
    )
    cfg_always = resolve_ensemble_config({"llm": {"decision_ensemble": {"mode": "always_on", "enabled": True}}})

    async def _pri_cancel() -> dict[str, Any]:
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await run_decision_ensemble(
            primary_call=_pri_cancel,
            secondary_call=None,
            task_role="adversarial_check",
            primary_model="gemini-decision-2",
            secondary_model="opencode/jev-1.13-free",
            extract_prob=lambda d: d.get("_noul_probs", {}).get("approve"),
            config=cfg_sel,
        )

    async def _sec_cancel() -> dict[str, Any]:
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await run_decision_ensemble(
            primary_call=AsyncMock(return_value={"approve": False, "_noul_probs": {"approve": 0.45}}),
            secondary_call=_sec_cancel,
            task_role="adversarial_check",
            primary_model="gemini-decision-2",
            secondary_model="opencode/jev-1.13-free",
            extract_prob=lambda d: d.get("_noul_probs", {}).get("approve"),
            config=cfg_sel,
        )

    v_single = await run_decision_ensemble(
        primary_call=AsyncMock(return_value={"approve": True, "_noul_probs": {"approve": 0.85}}),
        secondary_call=None,
        task_role="adversarial_check",
        primary_model="gemini-decision-2",
        secondary_model="opencode/jev-1.13-free",
        extract_prob=lambda d: d.get("_noul_probs", {}).get("approve"),
        config=cfg_always,
    )
    assert v_single.primary_available is True and v_single.secondary_available is False


@pytest.mark.asyncio
async def test_m1_provider_error_headers_and_multimodal_validation() -> None:
    """Exercise GeminiDecisionProvider unsupported resolution, text spacer, single block, and 429 headers."""
    from monika.infrastructure.llm.rate_limiting.http_retry import RateLimitError
    from monika.infrastructure.providers.gemini.decision_provider import GeminiDecisionProvider

    prov = GeminiDecisionProvider(model="gemini-decision-2", api_key="k1")
    with pytest.raises(ValueError, match="Unsupported image resolution"):
        await prov.decide(
            [{"type": "image", "source": {"type": "base64", "data": "abc"}, "resolution": "ultra"}],
            {"q": Noul(instructions="Ok?")},
        )

    class _FakeResp429:
        def __init__(self, ra: str) -> None:
            self.status = 429
            self.headers = {"Retry-After": ra}

        async def text(self) -> str:
            return '{"error":{"message":"rate limit"}}'

        async def __aenter__(self) -> "_FakeResp429":
            return self

        async def __aexit__(self, *_a: object) -> None:
            return None

    class _FakeSession:
        def __init__(self) -> None:
            self.calls: list[dict] = []
            self.ra = "not-a-number"

        def post(self, _u: str, *, headers=None, json=None, timeout=None) -> _FakeResp429:
            del headers, timeout
            self.calls.append(json)
            return _FakeResp429(self.ra)

    sess = _FakeSession()

    async def _passthru_lease(**kw):
        res, *_ = await kw["attempt_fn"]("k1", None)
        return res, "k1"

    with (
        patch(
            "monika.infrastructure.providers.gemini.decision_provider.HttpClientFactory.get_instance",
            return_value=SimpleNamespace(get_session=AsyncMock(return_value=sess)),
        ),
        patch(
            "monika.infrastructure.providers.gemini.decision_provider.execute_with_gemini_lease",
            side_effect=_passthru_lease,
        ),
    ):
        with pytest.raises(RateLimitError) as exc_bad:
            await prov.decide(
                [{"type": "text", "text": "hello"}, {"type": "text", "text": "world"}],
                {"q": Noul(instructions="Ok?")},
            )
        assert exc_bad.value.retry_after is None
        assert sess.calls[0]["input"] == [
            {"type": "text", "text": "hello"},
            {"type": "text", "text": "\n"},
            {"type": "text", "text": "world"},
        ]

        sess.ra = "2.5"
        with pytest.raises(RateLimitError) as exc_ok:
            await prov.decide(
                [{"type": "text", "text": "single"}],
                {"q": Noul(instructions="Ok?")},
            )
        assert exc_ok.value.retry_after == pytest.approx(2.5)
        assert sess.calls[1]["input"] == [{"type": "text", "text": "single"}]


@pytest.mark.asyncio
async def test_m1_runtime_ports_validators_portfolio_startup_and_cycle_hooks(db_session: Any) -> None:
    """Cover runtime_ports gateway skip, adversarial outage, debate mode, portfolio crowding, startup & cycle hooks."""
    gateway = SimpleNamespace(resolve_client_for_role=MagicMock(return_value=None))
    with patch(
        "monika.domain.ports.runtime_ports.get_llm_client_for_task",
        side_effect=lambda _r, _s: SimpleNamespace(classify_json=AsyncMock(), supports_native_decisions=True),
    ):
        resolved = resolve_native_decision_client(
            settings={"llm": {}},
            model_gateway=gateway,
            gateway_role="gw_only",
            task_role="task_role",
            fallback_decision_role="fb_role",
        )
        assert resolved is not None

    from monika.application.analysis.validators.adversarial_check import run_adversarial_check
    from monika.application.analysis.validators.debate_evidence_auditor import audit_debate_evidence

    ana = SimpleNamespace(
        id=991,
        symbol="XAUUSD",
        direction="buy",
        decision="buy",
        confidence=0.82,
        entry_price=2650.0,
        entry_zone=None,
        price_at_analysis=2650.0,
        stop_loss=2630.0,
        take_profit=2700.0,
        confluence_score=7,
        priced_in_score=3,
        invalidation_price=2628.0,
        invalidation_direction="below",
        invalidation="below 2628",
        rationale="Breakout",
        source_strategy_id=None,
        decision_source=None,
    )
    dec_pri = SimpleNamespace(supports_native_decisions=True, model="gemini-decision-2")
    with (
        patch("monika.application.analysis.validators.adversarial_check.get_analysis_data_port", return_value=None),
        patch("monika.application.analysis.debate.fact_sheet.build_fact_sheet", new=AsyncMock(return_value="ok")),
        patch("monika.application.analysis.validators.adversarial_check.get_client_for_task", return_value=dec_pri),
        patch(
            "monika.application.analysis.validators.adversarial_check.invoke_validated_json_with_repair",
            new=AsyncMock(
                return_value={
                    "hard_block": False,
                    "recommend_block": False,
                    "approve": False,
                    "_noul_probs": {"approve": 0.45},
                    "overall_quality": "high",
                }
            ),
        ),
    ):
        res_ok = await run_adversarial_check(
            session=db_session,
            analysis=ana,
            settings={"llm": {"decision_ensemble": {"enabled": False}}},
        )
        assert res_ok["approve"] is False

    dec_sec = SimpleNamespace(
        supports_native_decisions=True,
        model="opencode/jev-1.13-free",
        classify_json=AsyncMock(side_effect=RuntimeError("sec down")),
    )
    with (
        patch("monika.application.analysis.validators.adversarial_check.get_analysis_data_port", return_value=None),
        patch("monika.application.analysis.debate.fact_sheet.build_fact_sheet", new=AsyncMock(return_value="ok")),
        patch("monika.application.analysis.validators.adversarial_check.get_client_for_task", return_value=dec_pri),
        patch(
            "monika.application.analysis.validators.adversarial_check.invoke_validated_json_with_repair",
            new=AsyncMock(side_effect=RuntimeError("pri down")),
        ),
        patch("monika.domain.ports.runtime_ports.create_llm_client", return_value=dec_sec),
        patch("asyncio.sleep", new=AsyncMock(return_value=None)),
    ):
        outage_res = await run_adversarial_check(
            session=db_session,
            analysis=ana,
            settings={
                "adversarial_check": {"fail_closed": True},
                "llm": {
                    "decision_ensemble": {
                        "enabled": True,
                        "mode": "always_on",
                        "secondary_model": "opencode/jev-1.13-free",
                    }
                },
            },
        )
        assert outage_res["hard_block"] is True

    deb_res = await audit_debate_evidence(
        {
            "direction": "BUY",
            "confidence": 0.8,
            "risk_reward": 2.0,
            "support": 1.09,
            "resistance": 1.12,
            "bull_thesis": "bull",
            "bear_thesis": "bear",
        },
        primary_client=SimpleNamespace(
            supports_native_decisions=True,
            model="gemini-decision-2",
            classify_json=AsyncMock(
                return_value={
                    "adjudication_rule_correctly_applied": True,
                    "hallucinated_claim_detected": False,
                    "risk_reward_arithmetically_sound": True,
                    "unresolved_factual_contradiction": False,
                    "_noul_probs": {
                        "adjudication_rule_correctly_applied": 0.99,
                        "hallucinated_claim_detected": 0.01,
                    },
                }
            ),
        ),
        settings={"llm": {"decision_ensemble": {"mode": "selective_uncertainty", "enabled": False}}},
    )
    assert deb_res["approved"] is True

    from monika.application.graph.nodes.risk.portfolio_synthesis import ai_portfolio_synthesis

    graph_store_mock = SimpleNamespace(
        get_latest_fundamental_brief=AsyncMock(return_value=SimpleNamespace(risk_sentiment="neutral", confidence=0.7)),
        get_latest_vix_close=AsyncMock(return_value=18.0),
    )
    crowding_dec = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(
            return_value={
                "has_hidden_thematic_crowding": True,
                "dominant_crowded_factor": "usd_beta",
                "crowding_scale_tier": 3,
                "_noul_probs": {"has_hidden_thematic_crowding": 0.88},
            }
        ),
    )
    synth_llm = SimpleNamespace(
        classify_json=AsyncMock(
            return_value={
                "recommendation": "proceed_all",
                "size_adjustments": {"EURUSD": 1.0, "GBPUSD": 1.0},
                "rationale": "looks fine",
            }
        )
    )
    with (
        patch(
            "monika.domain.market.dynamic_correlation.get_rolling_correlation",
            AsyncMock(return_value=(0.82, "ewma")),
        ),
        patch("monika.core.container.resolve_port", return_value=graph_store_mock),
        patch(
            "monika.application.graph.nodes.risk.portfolio_synthesis.resolve_native_decision_client",
            return_value=crowding_dec,
        ),
        patch("monika.application.graph.nodes.risk.portfolio_synthesis.get_client_for_task", return_value=synth_llm),
    ):
        syn = await ai_portfolio_synthesis(
            [("EURUSD", {"decision": "buy", "confidence": 0.85}), ("GBPUSD", {"decision": "buy", "confidence": 0.8})],
            session=None,
            settings={"llm": {}},
        )
    assert syn["recommendation"] == "reduce"
    assert syn["size_adjustments"]["EURUSD"] == pytest.approx(0.5)

    crowding_bad = SimpleNamespace(
        supports_native_decisions=True, classify_json=AsyncMock(side_effect=RuntimeError("down"))
    )
    with (
        patch(
            "monika.domain.market.dynamic_correlation.get_rolling_correlation",
            AsyncMock(return_value=(0.2, "ewma")),
        ),
        patch("monika.core.container.resolve_port", return_value=graph_store_mock),
        patch(
            "monika.application.graph.nodes.risk.portfolio_synthesis.resolve_native_decision_client",
            return_value=crowding_bad,
        ),
        patch("monika.application.graph.nodes.risk.portfolio_synthesis.get_client_for_task", return_value=synth_llm),
    ):
        syn2 = await ai_portfolio_synthesis(
            [("EURUSD", {"decision": "buy", "confidence": 0.85}), ("GBPUSD", {"decision": "buy", "confidence": 0.8})],
            session=None,
            settings={"llm": {}},
        )
    assert "hidden_crowding_triage" not in syn2

    crowding_empty = SimpleNamespace(supports_native_decisions=True, classify_json=AsyncMock(return_value=None))
    with (
        patch(
            "monika.domain.market.dynamic_correlation.get_rolling_correlation",
            AsyncMock(return_value=(0.2, "ewma")),
        ),
        patch("monika.core.container.resolve_port", return_value=graph_store_mock),
        patch(
            "monika.application.graph.nodes.risk.portfolio_synthesis.resolve_native_decision_client",
            return_value=crowding_empty,
        ),
        patch("monika.application.graph.nodes.risk.portfolio_synthesis.get_client_for_task", return_value=synth_llm),
    ):
        syn3 = await ai_portfolio_synthesis(
            [("EURUSD", {"decision": "buy", "confidence": 0.85}), ("GBPUSD", {"decision": "buy", "confidence": 0.8})],
            session=None,
            settings={"llm": {}},
        )
    assert "hidden_crowding_triage" not in syn3

    crowding_false = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(
            return_value={
                "has_hidden_thematic_crowding": False,
                "dominant_crowded_factor": "independent_diverse",
                "crowding_scale_tier": 0,
                "_noul_probs": {"has_hidden_thematic_crowding": 0.12},
            }
        ),
    )
    with (
        patch(
            "monika.domain.market.dynamic_correlation.get_rolling_correlation",
            AsyncMock(return_value=(0.1, "ewma")),
        ),
        patch("monika.core.container.resolve_port", return_value=graph_store_mock),
        patch(
            "monika.application.graph.nodes.risk.portfolio_synthesis.resolve_native_decision_client",
            return_value=crowding_false,
        ),
        patch("monika.application.graph.nodes.risk.portfolio_synthesis.get_client_for_task", return_value=synth_llm),
    ):
        syn4 = await ai_portfolio_synthesis(
            [("EURUSD", {"decision": "buy", "confidence": 0.85}), ("GBPUSD", {"decision": "buy", "confidence": 0.8})],
            session=None,
            settings={"llm": {}},
        )
    assert syn4["hidden_crowding_triage"]["has_hidden_thematic_crowding"] is False

    from monika.application.orchestrator._standby_helpers import initialize_startup_subsystems

    with patch("monika.core.container.resolve_port", side_effect=RuntimeError("no store")):
        assert await initialize_startup_subsystems({}) == 0

    cal_store = SimpleNamespace()
    rt_ctx = MagicMock()
    rt_ctx.__aenter__ = AsyncMock(return_value=object())
    rt_ctx.__aexit__ = AsyncMock(return_value=None)
    rt_store = SimpleNamespace(open_tx=MagicMock(return_value=rt_ctx))
    with (
        patch("monika.core.container.resolve_port", side_effect=[cal_store, rt_store]),
        patch.object(get_decision_calibrator(), "load_from_store", AsyncMock(return_value=2)),
    ):
        assert await initialize_startup_subsystems({}) == 2
    with (
        patch("monika.core.container.resolve_port", side_effect=[cal_store, rt_store]),
        patch.object(get_decision_calibrator(), "load_from_store", AsyncMock(return_value=0)),
    ):
        assert await initialize_startup_subsystems({}) == 0
    with (
        patch("monika.core.container.resolve_port", side_effect=[cal_store, rt_store]),
        patch.object(get_decision_calibrator(), "load_from_store", AsyncMock(side_effect=asyncio.CancelledError)),
    ):
        with pytest.raises(asyncio.CancelledError):
            await initialize_startup_subsystems({})

    from monika.application.analytics.news_classification_tracker import resolve_pending_news_outcomes

    fake_rec = SimpleNamespace(
        outcome_id="o1",
        classified_at=datetime.now(timezone.utc) - timedelta(hours=3),
        price_at_classification=100.0,
        symbol_checked="XAUUSD",
        classified_impact="HIGH",
        confidence=0.85,
        model_name="gemini-decision-2",
    )
    repo_mock = SimpleNamespace(
        list_pending_news_outcomes=AsyncMock(return_value=[fake_rec]),
        get_news_window_price_extrema=AsyncMock(return_value=(105.0, 99.0, 102.0)),
        get_latest_atr_json=AsyncMock(return_value=None),
        get_latest_h4_atr_json=AsyncMock(return_value=None),
        get_latest_symbol_atr=AsyncMock(return_value=1.0),
        get_latest_symbol_close=AsyncMock(return_value=100.0),
        resolve_news_outcome=AsyncMock(),
        commit_tx=AsyncMock(),
    )
    reset_decision_calibrator()
    assert await resolve_pending_news_outcomes(None, store=repo_mock) == 1
    with patch(
        "monika.application.calibration.decision_calibrator.get_decision_calibrator",
        side_effect=RuntimeError("cal error"),
    ):
        assert await resolve_pending_news_outcomes(None, store=repo_mock) == 1

    from monika.application.scheduler._graph_cycle_maintenance import run_post_cycle_housekeeping

    store_hk = SimpleNamespace(
        record_cycle_run=AsyncMock(),
        cleanup_old_records=AsyncMock(),
        save_checkpoint=AsyncMock(),
    )
    notif_hk = SimpleNamespace(send_warning=AsyncMock(), notify_daily_summary=AsyncMock())
    sess_ctx = MagicMock()
    sess_ctx.__aenter__ = AsyncMock(return_value=object())
    sess_ctx.__aexit__ = AsyncMock(return_value=None)
    sched_hk = SimpleNamespace(
        settings={
            "confidence_calibration": {
                "check_interval_cycles": 1,
                "decision_model_calibration_enabled": True,
                "decision_min_samples": 20,
            }
        },
        _cycle_count=0,
        _log_summary=AsyncMock(),
        _check_system_health_trend=AsyncMock(),
    )
    cal = get_decision_calibrator()
    for i in range(22):
        cal.record_observation(
            "gemini-decision-2",
            "news_classification",
            "impact",
            0.99 if i % 2 == 0 else 0.01,
            0 if i % 2 == 0 else 1,
        )

    async def _cal_with_settings(session: Any, settings: Any = None) -> dict[str, Any]:
        del session, settings
        return {"confidence_is_calibrated": True, "total_analyzed": 0}

    drift_payload = {
        "gemini-decision-2|news_classification|impact": {
            "method": "platt",
            "samples": 22,
            "raw_brier": 0.28,
            "calibrated_brier": 0.27,
            "calibrated_ece": 0.12,
            "brier_skill_score": -0.04,
            "drifted": True,
        }
    }
    with (
        patch(
            "monika.application.scheduler.graph_cycle_scheduler.resolve_port",
            side_effect=lambda name, *_a: store_hk if name == "scheduler_cycle_store" else notif_hk,
        ),
        patch("monika.application.scheduler.graph_cycle_scheduler.get_session", return_value=sess_ctx),
        patch(
            "monika.application.calibration.confidence_calibrator.compute_confidence_calibration",
            new=_cal_with_settings,
        ),
        patch.object(cal, "refit_all_from_observations", return_value=drift_payload),
        patch.object(cal, "save_to_store", AsyncMock()),
    ):
        await run_post_cycle_housekeeping(
            sched_hk,
            {"summary": {"api_cost_usd": 0.0}, "approved_trades": []},
            {"cycle_number": 1},
            datetime.now(timezone.utc),
            1.0,
            "c1",
            {},
        )
    assert notif_hk.send_warning.await_count >= 1

    sched_hk_disabled = SimpleNamespace(
        settings={
            "confidence_calibration": {
                "check_interval_cycles": 2,
                "decision_model_calibration_enabled": False,
            }
        },
        _cycle_count=2,
        _log_summary=AsyncMock(),
        _check_system_health_trend=AsyncMock(),
    )
    sched_hk_skip = SimpleNamespace(
        settings={"confidence_calibration": {"check_interval_cycles": 2}},
        _cycle_count=1,
        _log_summary=AsyncMock(),
        _check_system_health_trend=AsyncMock(),
    )
    reset_decision_calibrator()
    with (
        patch(
            "monika.application.scheduler.graph_cycle_scheduler.resolve_port",
            side_effect=lambda name, *_a: store_hk if name == "scheduler_cycle_store" else notif_hk,
        ),
        patch("monika.application.scheduler.graph_cycle_scheduler.get_session", return_value=sess_ctx),
        patch(
            "monika.application.calibration.confidence_calibrator.compute_confidence_calibration",
            AsyncMock(return_value={"confidence_is_calibrated": True, "total_analyzed": 0}),
        ),
        patch.object(cal, "save_to_store", AsyncMock()),
    ):
        await run_post_cycle_housekeeping(
            sched_hk_disabled,
            {"summary": {"api_cost_usd": 0.0}, "approved_trades": []},
            {"cycle_number": 2},
            datetime.now(timezone.utc),
            1.0,
            "c2",
            {},
        )
        await run_post_cycle_housekeeping(
            sched_hk_skip,
            {"summary": {"api_cost_usd": 0.0}, "approved_trades": []},
            {"cycle_number": 1},
            datetime.now(timezone.utc),
            1.0,
            "c3",
            {},
        )
        sched_hk_clean = SimpleNamespace(
            settings={
                "confidence_calibration": {"check_interval_cycles": 2, "decision_model_calibration_enabled": True}
            },
            _cycle_count=2,
            _log_summary=AsyncMock(),
            _check_system_health_trend=AsyncMock(),
        )
        await run_post_cycle_housekeeping(
            sched_hk_clean,
            {"summary": {"api_cost_usd": 0.0}, "approved_trades": []},
            {"cycle_number": 2},
            datetime.now(timezone.utc),
            1.0,
            "c4",
            {},
        )
    reset_decision_calibrator()
