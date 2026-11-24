"""Honest full-coverage tests for application/analysis/schemas modules."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Literal, Optional

import pytest
from pydantic import BaseModel, ValidationError

from monika.application.analysis.schemas import (
    AssetMacroContext,
    ChecklistVerification,
    ConfidenceLevel,
    EntryCondition,
    FundamentalBriefSchema,
    KeyDataPointsUsed,
    MacroRegime,
    PricedInAssessment,
    PricedInOverrideJustification,
    ReevaluationTrigger,
    SentimentAnalysisSchema,
    SentimentBand,
    SpecialistAdjudication,
    SubmitAssetAnalysisSchema,
    SubmitFundamentalBriefSchema,
    UpcomingRiskEvent,
    _inline_refs,
    coerce_float,
    coerce_int,
    coerce_string_list,
    get_tool_schema,
    make_openai_strict_schema,
)


def test_common_coercions_and_strict_schema_full_coverage() -> None:
    assert coerce_string_list(None, default=["d"]) == ["d"]
    assert coerce_string_list("none", default=["d"]) == ["d"]
    assert coerce_string_list("none") == []
    assert coerce_string_list("real item, , 2. next") == ["real item", "next"]
    assert coerce_string_list(["  ", "valid", {"foo": "bar", "skip": None}, ""]) == ["valid", "foo: bar"]

    class _EmptyStr:
        def __str__(self) -> str:
            return "   "

    assert coerce_string_list([{"a": None, "b": "  "}, _EmptyStr()]) == []
    assert coerce_string_list({"x": 1, "y": None}) == ["x: 1"]
    assert coerce_string_list(123) == ["123"]

    assert coerce_float("1,234,567") == 1234567.0
    assert coerce_float("12,345") == 12345.0
    assert coerce_float("1,085") == 1.085
    assert coerce_float("1e999999", default=-1.0) == -1.0
    assert coerce_float(object(), default=0.5) == 0.5
    assert coerce_int("1" + "0" * 400, default=-1) == -1
    assert coerce_int(object(), default=-1) == -1

    # strict_schema: non-dict, nested list/dict/anyOf/type-list/$ref
    not_dict: Any = "not_dict"
    assert make_openai_strict_schema(not_dict) == "not_dict"
    s_in = {
        "type": "object",
        "default": {},
        "required": ["req_anyof", "req_list", "req_ref", "req_scalar"],
        "properties": {
            "opt_anyof": {"anyOf": [{"type": "string"}]},
            "opt_anyof_null": {"anyOf": [{"type": "string"}, {"type": "null"}]},
            "opt_type_list": {"type": ["integer"], "default": 1},
            "opt_type_list_null": {"type": ["integer", "null"]},
            "opt_type_null": {"type": "null"},
            "opt_enum_only": {"enum": ["a"]},
            "opt_ref": {"$ref": "#/$defs/Sub"},
            "req_anyof": {"anyOf": [{"type": "string"}]},
            "req_list": {"type": ["integer"]},
            "req_ref": {"$ref": "#/$defs/Sub"},
            "req_scalar": "non_dict_prop",
        },
        "allOf": [
            {"type": "object", "properties": {"nested": {"type": "number"}}},
            "non_dict_allof_item",
        ],
        "$defs": {"Sub": {"type": "object", "properties": {"a": {"type": "string"}}}},
    }
    strict_out = make_openai_strict_schema(s_in)
    assert strict_out["additionalProperties"] is False
    assert "null" in [x.get("type") for x in strict_out["properties"]["opt_ref"]["anyOf"]]
    assert len(strict_out["properties"]["req_anyof"]["anyOf"]) == 1

    assert _inline_refs("scalar") == "scalar"
    assert _inline_refs({"$ref": "#/$defs/Missing"}) == {"$ref": "#/$defs/Missing"}
    assert _inline_refs({"$ref": "#/$defs/Known", "title": "T", "$defs": {"Known": {"type": "string"}}})["title"] == "T"
    inlined_multi = _inline_refs(
        {
            "default": None,
            "anyOf": [{"type": "string"}, {"type": "integer"}, {"type": "null"}],
        }
    )
    assert "default" not in inlined_multi and len(inlined_multi["anyOf"]) == 3

    inlined_type_list = _inline_refs(
        {
            "anyOf": [{"type": ["string", "integer"]}, {"type": "null"}],
        }
    )
    assert "null" in inlined_type_list["type"]

    inlined_no_type = _inline_refs(
        {
            "$defs": {"E": {"enum": ["a", "b"]}},
            "anyOf": [{"$ref": "#/$defs/E"}, {"type": "null"}],
        }
    )
    assert "anyOf" in inlined_no_type
    assert "null" in _inline_refs({"anyOf": [{"type": ["string", "null"]}, {"type": "null"}]})["type"]
    assert len(_inline_refs({"anyOf": ["raw_str_branch", {"type": "null"}]})["anyOf"]) == 2
    assert len(_inline_refs({"anyOf": [{"type": "string"}, {"type": "integer"}]})["anyOf"]) == 2
    assert "default" in _inline_refs(
        {"anyOf": [{"type": "string"}, {"type": "integer"}, {"type": "null"}], "description": "multi"}
    ) or "anyOf" in _inline_refs(
        {"anyOf": [{"type": "string"}, {"type": "integer"}, {"type": "null"}], "description": "multi"}
    )
    assert "default" not in _inline_refs({"type": "string", "default": None})

    class _NestedModel(BaseModel):
        sub: Optional[ChecklistVerification] = None
        tag: Optional[Literal["x", "y"]] = None

    tool_schema = get_tool_schema(_NestedModel)
    assert "properties" in tool_schema


def test_sub_models_full_coverage() -> None:
    # FundamentalBriefSchema validators
    assert FundamentalBriefSchema.harmonize_from_submit_brief(123) == 123
    fb_auto = FundamentalBriefSchema(
        macro_bias="bull",
        macro_narrative="Preset narrative",
        key_data_points_used={"dxy": "up"},
        key_upcoming_risks="Single risk string",
        macro_regime="risk_on",
        risk_sentiment="unclear",
        currency_bias={"eur": "mild bull", "gbp": "mild bear"},
    )
    assert fb_auto.macro_regime == MacroRegime.RISK_ON and fb_auto.risk_sentiment == "mixed"
    assert (
        FundamentalBriefSchema(macro_bias="bull", key_data_points_used="non_dict", macro_regime=123).macro_regime
        == MacroRegime.MIXED
    )
    fb = FundamentalBriefSchema(
        macro_bias="bull",
        key_data_points_used={"dxy": "up"},
        key_upcoming_risks=[{"event": "CPI"}, "FOMC"],
        macro_regime="INVALID_REGIME",
        risk_sentiment="risk off extreme",
        currency_bias={"eur": "strong bullish", "gbp": "mild bear", "jpy": "flat", "aud": 123},
        key_drivers="Driver 1",
    )
    assert fb.macro_regime == MacroRegime.MIXED and fb.risk_sentiment == "risk-off"
    assert FundamentalBriefSchema(risk_sentiment="always on").risk_sentiment == "risk-on"
    assert FundamentalBriefSchema(risk_sentiment="risk-on").risk_sentiment == "risk-on"
    assert FundamentalBriefSchema(risk_sentiment=object()).risk_sentiment == "mixed"
    assert FundamentalBriefSchema(currency_bias="bad").currency_bias == {}
    assert FundamentalBriefSchema(macro_regime=MacroRegime.RISK_ON).macro_regime == MacroRegime.RISK_ON

    # SentimentAnalysisSchema validators
    sa_enum = SentimentAnalysisSchema(
        overall_band=SentimentBand.BULLISH,
        overall_score="bad",
        confidence=ConfidenceLevel.HIGH,
        narrative=123,
        retail_vs_institutional=["a", "b"],
    )
    assert (
        sa_enum.overall_score == 5.0
        and sa_enum.confidence == ConfidenceLevel.HIGH
        and sa_enum.overall_band == SentimentBand.BULLISH
    )
    sa_str = SentimentAnalysisSchema(
        overall_band="bullish",
        overall_score="8.0",
        confidence="unknown_conf",
        narrative="x",
        retail_vs_institutional="y",
    )
    assert sa_str.overall_band == SentimentBand.BULLISH and sa_str.confidence == ConfidenceLevel.MEDIUM
    assert (
        SentimentAnalysisSchema(
            overall_band="flat", overall_score="8.0", confidence=123, narrative="x", retail_vs_institutional="y"
        ).overall_band
        == SentimentBand.NEUTRAL
    )
    assert (
        SentimentAnalysisSchema(
            overall_band="very bull", overall_score="8.0", confidence="high", narrative="x", retail_vs_institutional="y"
        ).overall_band
        == SentimentBand.BULLISH
    )

    # SpecialistAdjudication & EntryCondition edge branches
    assert SpecialistAdjudication.coerce_specialist_adjudication(123) == 123
    assert (
        SpecialistAdjudication(conflict_reason="divergence", resolution_justification="why").resolution_path
        == "cancel_setup"
    )
    assert SpecialistAdjudication(conflict_detected=False).resolution_path is None
    assert EntryCondition.coerce_entry_condition(123) == 123
    ec_xml_only = EntryCondition.model_validate('<parameter name="other">val</parameter>')
    assert ec_xml_only.type == "market"
    ec_xml_full = EntryCondition.model_validate(
        '<parameter name="type">limit</parameter><parameter name="detail">kept detail</parameter>'
    )
    assert ec_xml_full.type == "limit" and ec_xml_full.detail == "kept detail"
    assert EntryCondition.model_validate({"type": "limit", "price_low": "1.08", "detail": "d"}).price == 1.08
    with pytest.raises(ValidationError):
        EntryCondition.model_validate({"type": "custom_unk", "detail": "d"})
    assert (
        SentimentAnalysisSchema(
            overall_band="bear vibe", overall_score=2, confidence="unknown", narrative="x", retail_vs_institutional="y"
        ).overall_band
        == SentimentBand.BEARISH
    )
    assert (
        SentimentAnalysisSchema(
            overall_band=object(),
            overall_score=1,
            confidence=ConfidenceLevel.LOW,
            narrative="x",
            retail_vs_institutional="y",
        ).overall_band
        == SentimentBand.NEUTRAL
    )

    # SpecialistAdjudication validators
    sa1 = SpecialistAdjudication.model_validate("  no conflict  ")
    assert sa1.conflict_detected is False
    sa2 = SpecialistAdjudication.model_validate("D1 trend vs macro rate divergence")
    assert sa2.conflict_detected is True and sa2.resolution_path == "cancel_setup"
    sa3 = SpecialistAdjudication.model_validate({"conflict_detected": "true", "resolution_path": "invalid"})
    assert sa3.conflict_detected is True and sa3.resolution_path == "cancel_setup"

    # EntryCondition validators
    ec_xml = EntryCondition.model_validate(
        '<parameter name="type">limit</parameter><parameter name="price">1.105</parameter>'
    )
    assert ec_xml.price == 1.105 and ec_xml.type == "limit"
    ec_bad_px = EntryCondition.model_validate({"type": "trigger", "price_low": "bad", "detail": ""})
    assert ec_bad_px.type == "trigger" and ec_bad_px.price is None
    ec_empty_type = EntryCondition.model_validate({"type": "", "price": 1.2})
    assert ec_empty_type.type == "market"

    # ReevaluationTrigger validators (xml, plain string, dict missing detail, custom type fallback, below price extraction, non-dict)
    assert ReevaluationTrigger.coerce_reevaluation_trigger(123) == 123
    assert ReevaluationTrigger.model_validate("plain time text").type == "time"
    rt_xml = ReevaluationTrigger.model_validate('<parameter name="type">news</parameter>')
    assert rt_xml.type == "news"
    assert ReevaluationTrigger.model_validate({"type": "news"}).detail == "news"
    assert ReevaluationTrigger.model_validate({"type": "rsi", "detail": "RSI shift"}).type == "indicator"
    assert ReevaluationTrigger.model_validate({"type": "", "detail": "Wait cycle"}).type == "time"
    with pytest.raises(ValidationError):
        ReevaluationTrigger.model_validate({"type": "custom_unk", "detail": "d"})
    assert (
        ReevaluationTrigger.model_validate(
            {"type": "price_level", "price": 1.1, "direction": "ABOVE level", "detail": ""}
        ).direction
        == "above"
    )
    assert ReevaluationTrigger.model_validate({"type": "price_level", "detail": "drops below 1.0800"}).price == 1.08
    rt_bad_above = ReevaluationTrigger.model_validate({"type": "price_level", "detail": "breaks above , soon"})
    assert rt_bad_above.type == "time"
    rt_bad_below = ReevaluationTrigger.model_validate({"type": "price_level", "detail": "drops below , soon"})
    assert rt_bad_below.type == "time"

    # PricedInOverrideJustification & UpcomingRiskEvent edge branches
    assert PricedInOverrideJustification.coerce_override_justification(123) == 123
    with pytest.raises(ValueError):
        PricedInOverrideJustification.model_validate("too short")
    pio = PricedInOverrideJustification.model_validate("Strong post-FOMC repricing breaks resistance")
    assert "post-FOMC" in pio.override_reason
    with pytest.raises(ValueError):
        PricedInOverrideJustification.model_validate({"reason": ""})

    assert UpcomingRiskEvent.coerce_risk_event(123) == 123
    assert UpcomingRiskEvent.model_validate("Medium speech").expected_impact == "medium"
    assert UpcomingRiskEvent.model_validate("High impact NFP").expected_impact == "high"
    assert UpcomingRiskEvent.model_validate("Low impact speech").expected_impact == "low"
    assert (
        UpcomingRiskEvent.model_validate({"name": "ECB", "date": "14:00", "severity": "moderate"}).expected_impact
        == "medium"
    )
    assert UpcomingRiskEvent.model_validate({"event": "GDP", "time": "12:30", "expected_impact": "high"}).event == "GDP"

    # PricedInAssessment
    assert (
        PricedInAssessment(dominant_driver="Fed", priced_in_score="7.8", sell_the_news_risk="").sell_the_news_risk
        == "not_applicable"
    )
    assert (
        PricedInAssessment(dominant_driver="Fed", priced_in_score=50, sell_the_news_risk="N/A").sell_the_news_risk
        == "not_applicable"
    )
    assert (
        PricedInAssessment(
            dominant_driver="Fed", priced_in_score=5, sell_the_news_risk="Elevated high risk"
        ).sell_the_news_risk
        == "high"
    )
    assert (
        PricedInAssessment(dominant_driver="Fed", priced_in_score=5, sell_the_news_risk="Very low").sell_the_news_risk
        == "low"
    )
    assert (
        PricedInAssessment(
            dominant_driver="Fed", priced_in_score=5, sell_the_news_risk="Moderate med"
        ).sell_the_news_risk
        == "medium"
    )
    assert (
        PricedInAssessment(dominant_driver="Fed", priced_in_score=5, sell_the_news_risk="strange").sell_the_news_risk
        == "not_applicable"
    )
    assert PricedInAssessment(
        dominant_driver="Fed", priced_in_score=5, sell_the_news_risk="low", key_unpriced_drivers="surprise"
    ).key_unpriced_drivers == ["surprise"]
    with pytest.raises(ValueError):
        PricedInAssessment(dominant_driver="Fed", priced_in_score="not_num", sell_the_news_risk="low")

    # ChecklistVerification & AssetMacroContext
    assert (
        ChecklistVerification(bias_vs_narrative_match=1, contradiction_existed="false").bias_vs_narrative_match is True
    )
    amc = AssetMacroContext(
        directional_bias=123,
        structural_driver="Yields",
        tactical_catalyst="NY",
        invalidation_level="Above 1.12",
        confidence=80,
    )
    assert amc.directional_bias == "neutral" and amc.confidence == 0.8
    assert (
        AssetMacroContext(
            directional_bias="mild bull",
            structural_driver="s",
            tactical_catalyst="t",
            invalidation_level="i",
            confidence="bad",
        ).confidence
        == 0.70
    )
    assert (
        AssetMacroContext(
            directional_bias="mild bear", structural_driver="s", tactical_catalyst="t", invalidation_level="i"
        ).directional_bias
        == "bearish"
    )
    assert (
        AssetMacroContext(
            directional_bias="sideways", structural_driver="s", tactical_catalyst="t", invalidation_level="i"
        ).directional_bias
        == "neutral"
    )


def test_analysis_schemas_and_brief_schemas_full_coverage() -> None:
    # Non-dict input to model_validate hits early non-dict return before pydantic rejects it
    with pytest.raises(ValidationError):
        SubmitAssetAnalysisSchema.model_validate("not_a_dict")

    base_buy = {
        "pair": "eur/usd",
        "decision": "buy",
        "confidence": 0.80,
        "rationale": "Strong discount setup",
        "invalidation": "D1 below 1.07",
        "invalidation_price": 1.07,
        "invalidation_direction": "above_level",
        "priced_in_score": 49,
        "confluence_score": 15,
        "confluence_factors": ["uncrowded_synergy_bonus", "d1_trend"],
        "entry": 1.085,
        "sl": 1.080,
        "tp": 1.095,
        "playbook_id": {"name": "none"},
        "specialist_adjudication": "no conflict needed",
        "priced_in_override_justification": {"override_needed": False},
    }
    valid_buy = SubmitAssetAnalysisSchema(**base_buy)
    assert valid_buy.symbol == "EURUSD" and valid_buy.playbook_id is None and valid_buy.priced_in_score == 5

    # Validator helper calls for playbook_id, invalidation_direction, specialist_adjudication, override_justification, confidence
    assert SubmitAssetAnalysisSchema.validate_playbook_id_field(None) is None
    assert SubmitAssetAnalysisSchema.validate_playbook_id_field({}) is None
    assert SubmitAssetAnalysisSchema.validate_playbook_id_field("none_selected") is None
    assert SubmitAssetAnalysisSchema.validate_playbook_id_field("PB-1 extra text") == "PB-1"
    assert SubmitAssetAnalysisSchema.validate_playbook_id_field("@special!") == "@special!"
    assert SubmitAssetAnalysisSchema.validate_playbook_id_field(999) == "999"
    assert SubmitAssetAnalysisSchema.validate_prices(-5.0) is None
    assert SubmitAssetAnalysisSchema.validate_invalidation_direction("breakout over top") == "above"
    assert SubmitAssetAnalysisSchema.validate_invalidation_direction("drop under low") == "below"
    assert SubmitAssetAnalysisSchema.validate_invalidation_direction("sideways") is None
    assert SubmitAssetAnalysisSchema.validate_specialist_adjudication_field(None) is None
    assert SubmitAssetAnalysisSchema.validate_specialist_adjudication_field({}) is None
    assert SubmitAssetAnalysisSchema.validate_specialist_adjudication_field("has conflict") == "has conflict"
    assert SubmitAssetAnalysisSchema.validate_override_justification_field(123) == 123
    assert SubmitAssetAnalysisSchema.validate_override_justification_field({}) is None
    assert SubmitAssetAnalysisSchema.validate_override_justification_field({"a": "none", "b": ""}) is None
    assert SubmitAssetAnalysisSchema.validate_override_justification_field(
        {"override_reason": "Valid long reason"}
    ) == {"override_reason": "Valid long reason"}
    assert (
        SubmitAssetAnalysisSchema.validate_override_justification_field("Substantive override justification")
        == "Substantive override justification"
    )
    with pytest.raises(ValueError):
        SubmitAssetAnalysisSchema.validate_asset_confidence(1.5)

    # Non-directional auto-invalidation & override cleanup for short string
    avoid_res = SubmitAssetAnalysisSchema(
        symbol="GBPUSD",
        decision="avoid",
        confidence=0.4,
        rationale="Avoid",
        priced_in_override_justification="too short",
    )
    assert "avoided" in avoid_res.invalidation and avoid_res.priced_in_override_justification is None
    wait_res = SubmitAssetAnalysisSchema(
        symbol="GBPUSD",
        decision="wait",
        confidence=0.5,
        rationale="Wait",
        invalidation_direction="higher",
        priced_in_override_justification="Substantive post-FOMC divergence keeps entry paused cleanly",
    )
    assert wait_res.invalidation_direction == "above" and wait_res.priced_in_override_justification is not None

    # normalize_and_alias_fields non-str symbol & empty decision + entry_condition/reevaluation_trigger missing + non-finite SL + valid score>=8
    norm_empty = SubmitAssetAnalysisSchema.normalize_and_alias_fields({})
    assert norm_empty == {}
    norm_extra = SubmitAssetAnalysisSchema.normalize_and_alias_fields({"symbol": 123, "decision": ""})
    assert norm_extra["symbol"] == 123
    with pytest.raises(ValueError):
        SubmitAssetAnalysisSchema(
            symbol="EURUSD",
            decision="buy",
            confidence=0.8,
            rationale="r",
            invalidation="i",
            invalidation_price=1.07,
            invalidation_direction="below",
            priced_in_score=4,
            confluence_score=15,
            take_profit=1.095,
        )
    mc_no_trig = SubmitAssetAnalysisSchema.model_construct(
        symbol="EURUSD",
        decision="buy",
        confidence=0.8,
        rationale="r",
        stop_loss=1.08,
        take_profit=1.095,
        entry_condition={"type": "market", "detail": "m"},
        reevaluation_trigger=None,
        confluence_score=15,
        priced_in_score=9,
        priced_in_override_justification="Substantive post-FOMC repricing breaks resistance",
        invalidation_price=1.07,
        invalidation_direction="below",
        invalidation="D1 close below 1.07",
    )
    with pytest.raises(ValueError):
        mc_no_trig.validate_trade_parameters()
    mc_neg_sl = SubmitAssetAnalysisSchema.model_construct(
        symbol="EURUSD",
        decision="buy",
        confidence=0.8,
        rationale="r",
        stop_loss=-1.0,
        take_profit=1.095,
        entry_condition={"type": "market", "detail": "m"},
        reevaluation_trigger={"type": "time", "detail": "4h"},
        confluence_score=15,
        priced_in_score=4,
        invalidation_price=1.07,
        invalidation_direction="below",
        invalidation="D1 close below 1.07",
    )
    with pytest.raises(ValueError):
        mc_neg_sl.validate_trade_parameters()

    # Missing required buy/sell field checks & geometry checks
    req_fields = (
        "stop_loss",
        "take_profit",
        "confluence_score",
        "priced_in_score",
        "invalidation_price",
        "invalidation_direction",
        "invalidation",
    )
    for missing_key in req_fields:
        bad_payload = {
            "symbol": "EURUSD",
            "decision": "buy",
            "confidence": 0.8,
            "rationale": "r",
            "invalidation": "" if missing_key == "invalidation" else "D1 close below 1.07",
            "invalidation_price": 1.07,
            "invalidation_direction": "below",
            "priced_in_score": 4,
            "confluence_score": 15,
            "entry_condition": {"type": "limit", "price": 1.085, "detail": "lmt"},
            "stop_loss": 1.080,
            "take_profit": 1.095,
            "reevaluation_trigger": {"type": "time", "detail": "4h"},
        }
        if missing_key != "invalidation":
            bad_payload.pop(missing_key, None)
        with pytest.raises(ValueError):
            SubmitAssetAnalysisSchema(**bad_payload)

    # priced_in_score >= 8 without override
    with pytest.raises(ValueError):
        SubmitAssetAnalysisSchema(
            **{
                **base_buy,
                "priced_in_score": 9,
                "priced_in_override_justification": None,
            }
        )

    # adopted_bracket without entry + bad entry price (-1) + bad BUY/SELL geometries
    with pytest.raises(ValueError):
        SubmitAssetAnalysisSchema(
            symbol="EURUSD",
            decision="buy",
            confidence=0.8,
            rationale="r",
            invalidation="inv",
            invalidation_price=1.07,
            invalidation_direction="below",
            priced_in_score=4,
            confluence_score=15,
            adopted_bracket="LONG_OPTION_A",
            stop_loss=1.095,
            take_profit=1.080,
        )
    with pytest.raises(ValueError):
        SubmitAssetAnalysisSchema(
            symbol="EURUSD",
            decision="sell",
            confidence=0.8,
            rationale="r",
            invalidation="inv",
            invalidation_price=1.12,
            invalidation_direction="above",
            priced_in_score=4,
            confluence_score=15,
            adopted_bracket="SHORT_OPTION_B",
            stop_loss=1.080,
            take_profit=1.095,
        )
    for e_px, dec, sl_px, tp_px in (
        (-1.0, "buy", 1.08, 1.09),
        (1.085, "buy", 1.090, 1.095),
        (1.085, "sell", 1.080, 1.075),
    ):
        with pytest.raises(ValueError):
            SubmitAssetAnalysisSchema(
                symbol="EURUSD",
                decision=dec,
                confidence=0.8,
                rationale="r",
                invalidation="inv",
                invalidation_price=1.07,
                invalidation_direction="below",
                priced_in_score=4,
                confluence_score=15,
                entry_condition={"type": "limit", "price": e_px, "detail": "d"},
                stop_loss=sl_px,
                take_profit=tp_px,
            )

    # SubmitFundamentalBriefSchema full branches
    with pytest.raises(ValidationError):
        SubmitFundamentalBriefSchema.model_validate("not_dict")

    brief_data = {
        "invalidation_conditions": None,
        "currency_confidence": None,
        "bias_continuity_justification": None,
        "bias_change_justification": None,
        "key_drivers": "Single driver",
        "narrative": "VIX at 18.4 with bullish macro DXY expansion.",
        "market_sentiment": "risk off",
        "macro_regime": "disinflation",
        "priced_in_assessment": "not valid json",
        "checklist": "{bad json",
        "key_data_points_used": {"vix_close": 18.4},
        "yield_curve_regime": "",
        "systemic_liquidity_trend": "",
        "currency_bias": '{"GOLD": "bullish", "WTI": "bearish", "BITCOIN": "bullish", "USDJPY": "bearish"}',
        "per_asset_macro_matrix": {"EURUSD": "bullish", "GBPUSD": "bearish", "AUDUSD": "neutral", "XAUUSD": "bullish"},
        "asset_priced_in_scores": None,
        "strongest_counter_thesis": "X" * 55,
        "confidence": 75,
        "key_upcoming_risks": "NFP release high impact",
    }
    # Expect PricedInAssessment error on unparsed str after harmonize finishes -> verify all harmonize branches!
    with pytest.raises(ValidationError):
        SubmitFundamentalBriefSchema(**brief_data)

    # Valid brief covering usd_votes majority/tie, pair reverse mapping, XTI/XBR symmetry, and field_validators directly
    valid_brief = SubmitFundamentalBriefSchema(
        macro_narrative="Yields rise while VIX=18.0 and bullish DXY momentum continues.",
        macro_regime="crisis",
        risk_sentiment="always on",
        priced_in_assessment={"dominant_driver": "Fed", "priced_in_score": 5, "sell_the_news_risk": "low"},
        strongest_counter_thesis="Soft payrolls reverse USD strength immediately below 102.00 support.",
        currency_bias={},
        per_asset_macro_matrix={
            "EURUSD": {"directional_bias": "bullish"},
            "GBPUSD": "strong_bearish",
            "AUDUSD": 123,
            "XTIUSD": {"macro_bias": "unknown_str"},
        },
        asset_priced_in_scores={"XTIUSD": 7},
        confidence=7.5,
    )
    assert valid_brief.macro_regime == MacroRegime.RISK_OFF and valid_brief.confidence == 0.75
    assert valid_brief.asset_priced_in_scores["XBRUSD"] == 7

    valid_brief2 = SubmitFundamentalBriefSchema(
        macro_narrative="Transition regime brief",
        macro_regime="transition",
        risk_sentiment="strange",
        priced_in_assessment={"dominant_driver": "Fed", "priced_in_score": 5, "sell_the_news_risk": "low"},
        strongest_counter_thesis="Z" * 55,
        currency_bias={
            "EURUSD": "bearish",
            "USDJPY": "bullish",
            "AUDUSD": "bullish",
            "DXY": "bullish",
            "GBPUSD": "bullish",
        },
        per_asset_macro_matrix={"EURUSD": "strong_bullish", "USDJPY": "bullish"},
        asset_priced_in_scores={"XBRUSD": 8},
        confidence=0.8,
        currency_confidence={"USD": 8.0, "EUR": 85},
    )
    assert valid_brief2.asset_priced_in_scores["XTIUSD"] == 8 and valid_brief2.currency_confidence["USD"] == 0.8

    # Exercise remaining brief_schemas harmonize & field_validator edge branches
    h_full = SubmitFundamentalBriefSchema.harmonize_counter_thesis_and_primitives(
        {
            "key_data_points_used": {"dxy_trend_5d": "up"},
            "currency_bias": {"OIL": "bullish", "BTC": "neutral", "USDJPY": "bullish", "JPY": "bearish"},
            "per_asset_macro_matrix": {
                "EURUSD": "bearish",
                "GBPUSD": "bearish",
                "USDJPY": 123,
                "XAUUSD": "very bull",
                "AUDUSD": "very bear",
                "XTIUSD": SimpleNamespace(directional_bias="bullish"),
            },
            "asset_priced_in_scores": None,
            "priced_in_assessment": 6.0,
        }
    )
    assert h_full["currency_bias"]["USD"] == "bullish" and h_full["asset_priced_in_scores"]["EURUSD"] == 6

    h_bears_win = SubmitFundamentalBriefSchema.harmonize_counter_thesis_and_primitives(
        {
            "currency_bias": {},
            "per_asset_macro_matrix": {"EURUSD": "bullish", "GBPUSD": "bullish"},
        }
    )
    assert h_bears_win["currency_bias"]["USD"] == "bearish"

    h_empty_votes = SubmitFundamentalBriefSchema.harmonize_counter_thesis_and_primitives(
        {
            "currency_bias": {},
            "per_asset_macro_matrix": {"EURUSD": 123},
        }
    )
    assert "USD" not in h_empty_votes["currency_bias"]

    h_usdjpy_nonbias = SubmitFundamentalBriefSchema.harmonize_counter_thesis_and_primitives(
        {
            "currency_bias": {},
            "per_asset_macro_matrix": {"USDJPY": 123},
        }
    )
    assert "JPY" not in h_usdjpy_nonbias["currency_bias"]

    h_bulls_win = SubmitFundamentalBriefSchema.harmonize_counter_thesis_and_primitives(
        {
            "currency_bias": {},
            "per_asset_macro_matrix": {"EURUSD": "bearish", "GBPUSD": "bearish"},
        }
    )
    assert h_bulls_win["currency_bias"]["USD"] == "bullish"

    h_empty_cb = SubmitFundamentalBriefSchema.harmonize_counter_thesis_and_primitives(
        {
            "currency_bias": {},
            "per_asset_macro_matrix": {},
        }
    )
    assert h_empty_cb["currency_bias"] == {}

    for mr in ("stagflation_risk", "transition_shift", "unknown_regime", ""):
        res_h = SubmitFundamentalBriefSchema.harmonize_counter_thesis_and_primitives(
            {
                "macro_regime": mr,
                "priced_in_assessment": '{"dominant_driver": "d", "priced_in_score": 4, "sell_the_news_risk": "low"}',
                "checklist": '{"bias_vs_narrative_match": true, "contradiction_existed": false}',
                "currency_bias": "not json",
                "per_asset_macro_matrix": {"EURUSD": "bullish", "GBPUSD": "bearish"},
                "currency_confidence": {"USD": "invalid_str"},
                "confidence": 0.7,
            }
        )
        assert res_h["currency_bias"]["USD"] == "neutral"

    # Direct calls to field_validators on SubmitFundamentalBriefSchema
    assert SubmitFundamentalBriefSchema.validate_macro_regime_sfbs(MacroRegime.STAGFLATION) == MacroRegime.STAGFLATION
    for reg_in in ("energy_drag", "geopolitical", "risk_on_rally", "soft_landing", "plateau", "unrecognized_str", 123):
        SubmitFundamentalBriefSchema.validate_macro_regime_sfbs(reg_in)
    for ycr in ("bull_steepener", "bull steep", "bear steep", "bull flat", "bear flat", "neutral_curve", 123):
        SubmitFundamentalBriefSchema.validate_yield_curve_regime(ycr)
    for slt in ("expanding", "loose", "tight", "other_liq", 123):
        SubmitFundamentalBriefSchema.validate_systemic_liquidity_trend(slt)
    for rs in ("risk-on", "on", "off", "other_sent", 123):
        SubmitFundamentalBriefSchema.validate_risk_sentiment_sfbs(rs)

    assert SubmitFundamentalBriefSchema.validate_currency_bias_sfbs('{"USDJPY": "bullish"}')["USD"] == "bullish"
    assert SubmitFundamentalBriefSchema.validate_currency_bias_sfbs("bad json") == {}
    assert SubmitFundamentalBriefSchema.validate_currency_bias_sfbs(123) == {}
    mapped_cb = SubmitFundamentalBriefSchema.validate_currency_bias_sfbs(
        '{"GOLD": "strong-bullish", "WTI": "mild-bear", "BITCOIN": "flat", "EURUSD": "bull", "GBPUSD": "bear", "AUDUSD": "neutral", "DXY": "bull", "USDJPY": "bullish", "CHF": 99}'
    )
    assert mapped_cb["XAU"] == "strong_bullish" and mapped_cb["JPY"] == "bearish"

    pi_from_str = SubmitFundamentalBriefSchema.validate_asset_pi_scores("bad json")
    assert pi_from_str["EURUSD"] == 5
    pi_xbr = SubmitFundamentalBriefSchema.validate_asset_pi_scores({"XBRUSD": 6})
    assert pi_xbr["XTIUSD"] == 6
    assert SubmitFundamentalBriefSchema.validate_asset_pi_scores(123)["EURUSD"] == 5

    assert SubmitFundamentalBriefSchema.validate_confidence(80) == 0.8
    with pytest.raises(ValueError):
        SubmitFundamentalBriefSchema.validate_confidence("invalid")
    assert SubmitFundamentalBriefSchema.validate_currency_confidence("not dict") == {}
    assert SubmitFundamentalBriefSchema.validate_currency_confidence({"USD": 90})["USD"] == 0.9
    with pytest.raises(ValueError):
        SubmitFundamentalBriefSchema.validate_currency_confidence({"USD": "bad"})
    assert SubmitFundamentalBriefSchema.validate_upcoming_risks(None) is None
    assert SubmitFundamentalBriefSchema.validate_upcoming_risks(["a", None]) == ["a"]
    assert SubmitFundamentalBriefSchema.validate_upcoming_risks(123) is None
    assert SubmitFundamentalBriefSchema.validate_string_dicts("not_dict") == {}
