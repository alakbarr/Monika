import pytest
from unittest import mock
from datetime import datetime, timezone

from typesafe_sdk import SystemOneResponse as DecisionResponse, ChoiceAnswer, NoulAnswer, ScoreAnswer, Usage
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
    score_map_sdk = Score(instructions="Rate", criteria={"alpha": "First", "beta": "Second"})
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
