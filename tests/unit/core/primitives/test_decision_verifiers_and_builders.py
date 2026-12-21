import pytest
from unittest import mock
from datetime import datetime, timezone

from typesafe_sdk import SystemOneResponse as DecisionResponse, ChoiceAnswer, NoulAnswer, Usage
from monika.core.primitives.decision_primitives import (
    parse_decision_response_to_dict,
    build_fundamental_verifier_questions,
    build_news_classification_verify_questions,
    build_digest_consistency_questions,
    build_position_guard_questions,
    build_telegram_intent_questions,
    build_risk_gate_neutral_questions,
    build_exit_review_prescreen,
    build_scenario_branch_questions,
    build_adversarial_check_questions,
    build_shadow_check_questions,
    build_adjudication_questions,
    classify_news_batch_with_decision_model,
)


def test_all_new_question_builders():
    """Verify all newly created Decision Model question builders construct expected primitives."""
    fund_q = build_fundamental_verifier_questions()
    assert "internally_consistent" in fund_q
    assert "contradiction_bias_vs_narrative" in fund_q
    assert "contradiction_risk_vs_bias" in fund_q
    assert "contradiction_confidence_vs_uncertainty" in fund_q
    assert "contradiction_data_vs_conclusion" in fund_q
    assert "verdict" in fund_q
    assert "quality_score" in fund_q

    news_v_q = build_news_classification_verify_questions()
    assert "impact_correct" in news_v_q
    assert "corrected_impact" in news_v_q
    assert "currencies_relevant" in news_v_q
    assert "breaking_verdict" in news_v_q

    digest_q = build_digest_consistency_questions()
    assert "has_contradictions" in digest_q
    assert "contradiction_severity" in digest_q
    assert "digest_quality" in digest_q

    pos_guard_q = build_position_guard_questions("XAUUSD", "buy")
    assert "adverse_momentum" in pos_guard_q
    assert "sl_threat_level" in pos_guard_q
    assert "should_tighten_stop" in pos_guard_q

    tel_q = build_telegram_intent_questions()
    assert "intent" in tel_q
    assert "model_tier" in tel_q
    assert "is_urgent" in tel_q

    risk_neu_q = build_risk_gate_neutral_questions("EURUSD", "sell")
    assert "overall_approval" in risk_neu_q
    assert "risk_reward_balance" in risk_neu_q
    assert "timing_acceptable" in risk_neu_q

    exit_q = build_exit_review_prescreen("GBPUSD", "buy")
    assert "thesis_still_valid" in exit_q
    assert "exit_urgency" in exit_q

    scenario_q = build_scenario_branch_questions()
    assert "dominant_scenario" in scenario_q
    assert "scenario_conviction" in scenario_q

    adv_q = build_adversarial_check_questions("USDJPY")
    assert "approve" in adv_q
    assert "overall_quality" in adv_q
    assert "hard_block" in adv_q
    assert "primary_risk_category" in adv_q


def test_shadow_and_adjudication_updated_builders():
    """Verify shadow check and adjudication builders have both atomic and legacy keys."""
    shadow_q = build_shadow_check_questions()
    assert "is_internally_consistent" in shadow_q
    assert "cites_specific_numbers" in shadow_q
    assert "tone_matches_data" in shadow_q
    assert "rate_direction_consistent" in shadow_q
    assert "has_data_hallucination" in shadow_q

    adj_q = build_adjudication_questions()
    assert "adjudication_rule_correctly_applied" in adj_q
    assert "expected_outcome_per_rules" in adj_q
    assert "is_conditional_wait" in adj_q
    assert "verdict" in adj_q
    assert "mismatch_category" in adj_q
    assert "verdict_valid" in adj_q


def test_dynamic_agreement_pct_not_hardcoded():
    """Verify agreement_pct is computed dynamically from confidence distribution, not hardcoded 85.0."""
    resp = DecisionResponse(
        model="jev-1.13.0",
        usage=Usage(input_tokens=100, output_tokens=0),
        answers={
            "bias_USD": ChoiceAnswer(choice="bullish", confidence=0.50, probabilities={"bullish": 0.50}),
            "bias_EUR": ChoiceAnswer(choice="bearish", confidence=0.40, probabilities={"bearish": 0.40}),
            "bias_GBP": ChoiceAnswer(choice="neutral", confidence=0.60, probabilities={"neutral": 0.60}),
        },
    )
    result = parse_decision_response_to_dict(resp)
    assert "currency_bias" in result
    assert result["currency_bias"]["USD"] == "bullish"
    # Average of (0.50 + 0.40 + 0.60) / 3 = 0.50 -> 50.0%
    assert result["agreement_pct"] == 50.0
    assert "USD" in result["flagged_currencies"]
    assert "EUR" in result["flagged_currencies"]
    assert "GBP" not in result["flagged_currencies"]


@pytest.mark.asyncio
async def test_classify_news_batch_with_key_asset_classes():
    """Verify news batch classifier extracts key_asset_class from parallel questions."""
    mock_item = mock.MagicMock()
    mock_item.id = 42
    mock_item.title = "Federal Reserve cuts interest rates unexpectedly"
    mock_item.summary = "Federal Open Market Committee moves target rate down 50bps."
    mock_item.fetched_at = datetime.now(timezone.utc)

    mock_client = mock.AsyncMock()
    mock_client.decide.return_value = DecisionResponse(
        model="jev-1.13.0",
        usage=Usage(input_tokens=80, output_tokens=0),
        answers={
            "impact": ChoiceAnswer(choice="BREAKING", confidence=0.95, probabilities={"BREAKING": 0.95}),
            "surprise_magnitude": ChoiceAnswer(choice="large", confidence=0.90, probabilities={"large": 0.90}),
            "is_fresh_catalyst": NoulAnswer(noul=0.92),
            "is_deescalation": NoulAnswer(noul=0.05),
            "is_risk_off": NoulAnswer(noul=0.10),
            "is_risk_on": NoulAnswer(noul=0.88),
            "key_asset_classes": ChoiceAnswer(choice="forex", confidence=0.92, probabilities={"forex": 0.92}),
        },
    )

    results = await classify_news_batch_with_decision_model(
        client=mock_client, batch=[mock_item], now_utc=datetime.now(timezone.utc)
    )

    assert results is not None
    assert len(results) == 1
    item_res = results[0]
    assert item_res["impact"] == "BREAKING"
    assert item_res["key_asset_class"] == "forex"
    assert "RISK_ON" in item_res["sentiments"]
    assert item_res["_is_decision_model"] is True


@pytest.mark.asyncio
async def test_position_guardian_decision_threat():
    """Verify PositionGuardian evaluate_position_threat_with_decision_model evaluates threat without errors."""
    from monika.application.scheduler.position_guardian import PositionGuardian

    settings = {
        "llm": {
            "task_roles": {
                "decision_position_guard": {
                    "primary": "jev-latest",
                    "fallback_1": "gemini-3.5-flash-lite",
                }
            }
        }
    }
    guardian = PositionGuardian(settings=settings)

    mock_pos = mock.MagicMock()
    mock_pos.symbol = "XAUUSD"
    mock_pos.direction = "buy"
    mock_pos.entry_price = 2650.0
    mock_pos.sl = 2640.0
    mock_pos.tp = 2680.0
    mock_pos.volume = 0.1

    with mock.patch("monika.infrastructure.providers.llm_factory.get_client_for_task") as mock_factory:
        mock_client = mock.AsyncMock()
        mock_client.classify_json.return_value = {
            "adverse_momentum": False,
            "sl_threat_level": 1,
            "should_tighten_stop": False,
        }
        mock_factory.return_value = mock_client

        threat = await guardian.evaluate_position_threat_with_decision_model(mock_pos, current_price=2655.0)
        assert threat.get("adverse_momentum") is False
        assert threat.get("sl_threat_level") == 1
        assert threat.get("should_tighten_stop") is False


def test_decision_primitives_normalization_parsing_and_criteria_edge_cases():
    """Cover criteria extraction, strict normalization validation, score bounds, and response parsing fallbacks."""
    from types import SimpleNamespace

    from monika.core.primitives.decision_primitives import (
        Choice,
        DecisionResponse,
        Noul,
        Score,
        ScoreAnswer,
        Usage,
        _extract_noul_criteria_pair,
        normalize_decisions_questions,
        parse_decision_response_to_dict,
        parse_decisions_json_response,
    )

    class _Omit:
        pass

    # Rename class dynamically so type(val).__name__.lower() == "omit"
    _Omit.__name__ = "Omit"
    assert _extract_noul_criteria_pair(SimpleNamespace(true=True, false=_Omit())) == (None, None)

    # Dict score with non-int mapping keys and list/tuple range
    norm_dict = normalize_decisions_questions(
        {
            "score_bad_keys": {"type": "score", "instructions": "Rate", "criteria": {"high": "Strong", "low": "Weak"}},
            "score_range": {"type": "score", "instructions": "Band", "range": [1, 3]},
            "noul_no_fold": {"type": "noul", "instructions": "No fold"},
        },
        fold_noul_criteria=False,
    )
    assert norm_dict["score_bad_keys"]["criteria"] == ["Strong", "Weak"]
    assert norm_dict["score_range"]["criteria"] == ["Level 1", "Level 2", "Level 3"]
    assert norm_dict["noul_no_fold"] == {"type": "noul", "instructions": "No fold"}

    # Folded noul criteria combinations + duck-typed object without non-noul criteria
    norm_folded = normalize_decisions_questions(
        {
            "noul_none": {"type": "noul", "instructions": "No crit"},
            "noul_false_only": {"type": "noul", "instructions": "Only false", "criteria": {"false": "Invalid"}},
            "noul_true_only": {"type": "noul", "instructions": "Only true", "criteria": {"true": "Valid"}},
            "sdk_noul_true": Noul(instructions="SDK T", criteria={"true": "Yes T"}),
            "sdk_noul_false": Noul(instructions="SDK F", criteria={"false": "No F"}),
            "duck_noul": SimpleNamespace(instructions="Duck", type="noul", criteria={"true": "Ignored"}),
        },
        fold_noul_criteria=True,
    )
    assert norm_folded["noul_none"]["instructions"] == "No crit"
    assert "False/No criteria: Invalid" in norm_folded["noul_false_only"]["instructions"]
    assert "True/Yes criteria: Valid" in norm_folded["noul_true_only"]["instructions"]
    assert "True/Yes criteria: Yes T" in norm_folded["sdk_noul_true"]["instructions"]
    assert "False/No criteria: No F" in norm_folded["sdk_noul_false"]["instructions"]
    assert norm_folded["duck_noul"] == {"type": "noul", "instructions": "Duck"}

    # Strict validation for Choice and Score SDK primitives + non-int Score criteria mapping
    with pytest.raises(ValueError, match="at least 2 criteria options"):
        normalize_decisions_questions({"bad_c": Choice(instructions="Pick", criteria={"a": "only"})}, strict=True)
    with pytest.raises(ValueError, match="at least 2 rubric levels"):
        normalize_decisions_questions({"bad_s": Score(instructions="Rate", criteria=["only"])}, strict=True)
    score_ctor = getattr(Score, "model_construct", Score)
    score_map_sdk = score_ctor(instructions="Rate", criteria={"alpha": "First", "beta": "Second"})
    assert normalize_decisions_questions({"s_map": score_map_sdk})["s_map"]["criteria"] == ["First", "Second"]

    # Score offset without maximum bound in schema
    resp = DecisionResponse(
        model="gemini-decision-1",
        answers={
            "conviction": ScoreAnswer(
                score=2.0, confidence=0.88, legend={0: "low", 1: "high"}, probabilities={0: 0.1, 1: 0.9}
            ),
        },
        usage=Usage(input_tokens=10, output_tokens=1),
    )
    parsed_dict = parse_decision_response_to_dict(
        resp,
        schema={"type": "object", "properties": {"conviction": {"type": "number", "minimum": 1}}},
    )
    assert parsed_dict["conviction"] == pytest.approx(3.0)

    # Raw JSON response error & fallback branches
    with pytest.raises(ValueError, match="missing valid 'answers'"):
        parse_decisions_json_response({"answers": "bad"}, default_model="fallback-m")

    parsed_json = parse_decisions_json_response(
        {
            "answers": {
                "skip_me": "not-a-dict",
                "s_nonmap": {"type": "score", "score": 1.0, "confidence": 0.9, "legend": "bad", "probabilities": "bad"},
                "s_badkeys": {
                    "type": "score",
                    "score": 2.0,
                    "confidence": 0.75,
                    "legend": {"bad": "x", "1": "ok"},
                    "probabilities": {"bad": 0.2, "1": 0.8},
                },
            },
            "usage": "not-a-mapping",
        },
        default_model="fallback-m",
    )
    assert isinstance(parsed_json.answers["s_badkeys"], ScoreAnswer)
    assert parsed_json.answers["s_badkeys"].legend == {1: "ok"}
    assert parsed_json.answers["s_badkeys"].probabilities == {1: 0.8}
    assert parsed_json.usage.input_tokens == 0


def test_evaluate_impact_confidence_asymmetric_and_fail_closed():
    """Verify asymmetric tail acceptance for LOW/NONE and strict fail-closed bounds for urgent mass."""
    from monika.core.primitives._decision_batch import _evaluate_impact_confidence

    # 1. Non-dict & malformed numeric values safely ignored
    assert _evaluate_impact_confidence("LOW", 0.50, None, 0.60) == (False, 0.50, "LOW@0.50")
    assert _evaluate_impact_confidence("LOW", 0.50, {"LOW": "bad", "NONE": 0.5}, 0.60) == (
        False,
        0.50,
        "LOW@0.50",
    )

    # 2. Raw confidence >= min_confidence passes (when urgent tail not triggered)
    assert _evaluate_impact_confidence("HIGH", 0.65, {"HIGH": 0.65, "MEDIUM": 0.35}, 0.60) == (True, 0.65, "")

    # 3. Non-urgent label with P(HIGH)+P(BREAKING) >= 0.25 fails closed
    passed, conf, note = _evaluate_impact_confidence(
        "MEDIUM", 0.62, {"MEDIUM": 0.62, "HIGH": 0.20, "BREAKING": 0.08}, 0.60
    )
    assert passed is False
    assert conf == pytest.approx(0.62)
    assert "urgent_tail=0.28" in note

    # 4. Split LOW/NONE tail with P(LOW)+P(NONE) >= 0.80 and P(HIGH)+P(BREAKING) < 0.10 passes
    passed_tail, conf_tail, note_tail = _evaluate_impact_confidence(
        "LOW", 0.48, {"LOW": 0.48, "NONE": 0.40, "MEDIUM": 0.10, "HIGH": 0.02, "BREAKING": 0.0}, 0.60
    )
    assert passed_tail is True
    assert conf_tail == pytest.approx(0.88)
    assert "tail_low_none=0.88" in note_tail

    # 5. Split LOW/NONE with >= 0.10 urgent risk still rejected
    passed_risky, _, _ = _evaluate_impact_confidence("NONE", 0.45, {"NONE": 0.45, "LOW": 0.40, "HIGH": 0.12}, 0.60)
    assert passed_risky is False

    # 6. BREAKING/HIGH/MEDIUM below min_confidence rejected even with high aggregate probability
    assert _evaluate_impact_confidence("BREAKING", 0.55, {"BREAKING": 0.55, "HIGH": 0.40}, 0.60)[0] is False
    assert _evaluate_impact_confidence("MEDIUM", 0.50, {"MEDIUM": 0.50, "LOW": 0.48}, 0.60)[0] is False


@pytest.mark.asyncio
async def test_decision_batch_diagnostics_tail_pass_and_concurrency_clamp(caplog: pytest.LogCaptureFixture):
    """Verify DecisionNewsBatch separates empty/error/low_conf/tail-passed items and logs error warnings."""
    import logging
    from types import SimpleNamespace

    now = datetime.now(timezone.utc)
    items = [
        SimpleNamespace(id=1, title="Routine diplomatic greeting", summary="No policy action.", fetched_at=now),
        SimpleNamespace(id=2, title="Mixed economic forecast", summary="Uncertain outlook.", fetched_at=now),
        SimpleNamespace(id=3, title="Missing answers item", summary="Partial response.", fetched_at=now),
        SimpleNamespace(id=4, title="Upstream error item", summary="Raises error.", fetched_at=now),
    ]

    tail_resp = DecisionResponse(
        model="gemini-decision-1",
        usage=Usage(input_tokens=50, output_tokens=0),
        answers={
            "impact": ChoiceAnswer(
                choice="LOW", confidence=0.48, probabilities={"LOW": 0.48, "NONE": 0.40, "MEDIUM": 0.10, "HIGH": 0.02}
            ),
            "surprise_magnitude": ChoiceAnswer(choice="none", confidence=0.95, probabilities={"none": 0.95}),
        },
    )
    low_resp = DecisionResponse(
        model="gemini-decision-1",
        usage=Usage(input_tokens=50, output_tokens=0),
        answers={
            "impact": ChoiceAnswer(
                choice="MEDIUM", confidence=0.52, probabilities={"MEDIUM": 0.52, "HIGH": 0.25, "LOW": 0.23}
            ),
            "surprise_magnitude": ChoiceAnswer(choice="none", confidence=0.90, probabilities={"none": 0.90}),
        },
    )
    empty_resp = DecisionResponse(model="gemini-decision-1", usage=Usage(input_tokens=10, output_tokens=0), answers={})

    async def _decide_side_effect(state, questions, timeout=15.0):
        title = state["title"]
        if "Routine" in title:
            return tail_resp
        if "Mixed" in title:
            return low_resp
        if "Missing" in title:
            return empty_resp
        raise RuntimeError("simulated RPC error")

    mock_client = mock.AsyncMock()
    mock_client.supports_native_decisions = True
    mock_client.decide = mock.AsyncMock(side_effect=_decide_side_effect)

    with caplog.at_level(logging.INFO, logger="TradingAgent.DecisionPrimitives"):
        partial = await classify_news_batch_with_decision_model(
            client=mock_client, batch=items, now_utc=now, min_confidence=0.60, max_concurrency=99
        )

    assert partial is not None and len(partial) == 1
    assert partial[0]["impact"] == "LOW"
    assert partial[0]["confidence"] == pytest.approx(0.88)
    assert "tail_low_none=0.88" in partial[0]["reasoning"]
    assert "item decision call(s) failed: RuntimeError: simulated RPC error" in caplog.text
    assert "low_conf=1, errors=1, empty=1" in caplog.text

    # When 0 items pass (only low_conf/empty/errors), full fallback diagnostic includes low_conf summary
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="TradingAgent.DecisionPrimitives"):
        full_fb = await classify_news_batch_with_decision_model(
            client=mock_client, batch=items[1:], now_utc=now, min_confidence=0.60, max_concurrency=0
        )
    assert full_fb is None
    assert "0/3 items passed (low_conf=1" in caplog.text
    assert "errors=1, empty=1, min_conf=0.60" in caplog.text

    # Without low_conf items (errors/empty only), low_summary bracket is omitted cleanly
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="TradingAgent.DecisionPrimitives"):
        no_low = await classify_news_batch_with_decision_model(
            client=mock_client, batch=items[2:], now_utc=now, min_confidence=0.60, max_concurrency=2
        )
    assert no_low is None
    assert "0/2 items passed (low_conf=0, errors=1, empty=1, min_conf=0.60)" in caplog.text
