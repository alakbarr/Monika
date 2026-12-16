"""Wave 3C-2a Group 3 tests: 100% statement + branch coverage for tool parsing, repair, policy, and scheduler."""

from __future__ import annotations

import asyncio
from collections import deque
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from monika.application.agent.harness import (
    pseudo_tool_parser,
    tool_argument_coercion,
    tool_batch_executor,
    tool_deep_repair,
    tool_outcome_processor,
    tool_repair,
    tool_safety_policy,
    tool_scheduler,
    tool_shield_executor,
)
from monika.application.agent.harness.user_approval_service import ApprovalOutcome
from monika.application.agent.harness.verification_evidence_ledger import VerificationEvidenceLedger


# ---------------------------------------------------------------------------
# pseudo_tool_parser.py
# ---------------------------------------------------------------------------


def test_pseudo_tool_parser_all_branches() -> None:
    ext = pseudo_tool_parser.extract_pseudo_tool_calls
    non_str: Any = 123
    assert ext("") == []
    assert ext(non_str) == []
    assert ext("   ") == []

    # 1. XML named
    xml_named = (
        '<tool_call name="unknown_tool">{"a": 1}</tool_call><tool_call name="read_file">{"path": "a.py"}</tool_call>'
    )
    res1 = ext(xml_named, available_tool_names={"read_file"})
    assert len(res1) == 1 and res1[0]["name"] == "read_file"

    # 1b. XML generic (dict with arguments, non-dict parsed)
    xml_gen = '<tool_call>[1, 2]</tool_call><tool_call>not-json</tool_call><tool_call>{"name": "read_file", "arguments": "raw_str"}</tool_call>'
    res1b = ext(xml_gen, available_tool_names={"read_file"})
    assert len(res1b) == 1 and res1b[0]["name"] == "read_file"

    # 2. Markdown code fences (including mandatory mismatches & unknown mandatory tool)
    fence_text = (
        '```json\nnot braces\n```\n```json\n{bad json}\n```\n```json\n{"name": "ping", "parameters": {"x": 1}}\n```\n'
    )
    res2a = ext(fence_text, available_tool_names={"ping"})
    assert len(res2a) == 1 and res2a[0]["input"] == {"x": 1}
    assert (
        ext(
            '```json\n{"unrelated": 1}\n```',
            available_tool_names={"submit_asset_analysis"},
            mandatory_tool="submit_asset_analysis",
        )
        == []
    )
    assert (
        ext(
            '```json\n{"unrelated": 1}\n```',
            available_tool_names={"submit_fundamental_brief"},
            mandatory_tool="submit_fundamental_brief",
        )
        == []
    )
    assert ext('```json\n{"unrelated": 1}\n```', available_tool_names={"other_tool"}, mandatory_tool="other_tool") == []
    assert ext('```json\n{"decision": "buy", "symbol": "EURUSD"}\n```', available_tool_names={"other"}) == []

    # 2b. Mandatory submit_asset_analysis & submit_fundamental_brief inside fence
    fence_asset = '```json\n{"decision": "buy", "rationale": "strong break"}\n```'
    res2b = ext(fence_asset, available_tool_names={"submit_asset_analysis"}, mandatory_tool="submit_asset_analysis")
    assert len(res2b) == 1 and res2b[0]["name"] == "submit_asset_analysis"

    fence_brief = '```json\n{"macro_narrative": "USD bid", "risk_sentiment": "risk-off"}\n```'
    res2c = ext(
        fence_brief, available_tool_names={"submit_fundamental_brief"}, mandatory_tool="submit_fundamental_brief"
    )
    assert len(res2c) == 1 and res2c[0]["name"] == "submit_fundamental_brief"

    # 3. Direct JSON root without fences (wrapper, mandatory asset, mandatory brief, empty/unmatched)
    res3a = ext('{"name": "ping", "input": {"k": 1}}', available_tool_names={"ping"})
    assert res3a[0]["name"] == "ping"

    res3a_bad = ext("{bad json: 1,}", available_tool_names={"ping"})
    assert res3a_bad == []

    res3b = ext(
        '{"decision": "wait", "symbol": "EURUSD"}',
        available_tool_names={"submit_asset_analysis"},
        mandatory_tool="submit_asset_analysis",
    )
    assert len(res3b) == 1 and res3b[0]["name"] == "submit_asset_analysis"

    res3c = ext(
        '{"currency_bias": {"USD": "bullish"}}',
        available_tool_names={"submit_fundamental_brief"},
        mandatory_tool="submit_fundamental_brief",
    )
    assert len(res3c) == 1 and res3c[0]["name"] == "submit_fundamental_brief"

    assert ext('{"foo": "bar"}', mandatory_tool="other_tool") == []
    assert (
        ext('{"foo": "bar"}', available_tool_names={"submit_asset_analysis"}, mandatory_tool="submit_asset_analysis")
        == []
    )
    assert (
        ext(
            '{"foo": "bar"}',
            available_tool_names={"submit_fundamental_brief"},
            mandatory_tool="submit_fundamental_brief",
        )
        == []
    )
    assert ext('{"foo": "bar"}') == []


# ---------------------------------------------------------------------------
# tool_repair.py & tool_argument_coercion.py & tool_deep_repair.py
# ---------------------------------------------------------------------------


def test_tool_repair_and_coercion_and_deep_repair(monkeypatch: pytest.MonkeyPatch) -> None:
    non_str: Any = None
    assert tool_repair.repair_tool_name(non_str) == ""
    assert tool_repair.repair_tool_name("tools.get_get_quote()") == "get_market_quote"
    assert tool_repair.repair_tool_name("functions.unknown_tool_xyz") == "unknown_tool_xyz"

    # Registry resolve_name hit & exception
    monkeypatch.setattr(
        "monika.application.analysis.tools.registry.default_tool_registry.resolve_name",
        lambda n: "canonical_x" if n == "alias_x" else n,
    )
    assert tool_repair.repair_tool_name("alias_x") == "canonical_x"
    monkeypatch.setattr(
        "monika.application.analysis.tools.registry.default_tool_registry.resolve_name",
        lambda _n: (_ for _ in ()).throw(RuntimeError("reg err")),
    )
    assert tool_repair.repair_tool_name("plain_tool") == "plain_tool"

    # _parse_xml_parameters
    assert tool_repair._parse_xml_parameters(non_str) is None
    assert tool_repair._parse_xml_parameters("no tags") is None
    assert tool_repair._parse_xml_parameters("<parameter>bad</parameter>") is None
    xml = (
        '<parameter name="a">TRUE</parameter>'
        '<parameter name="b">FALSE</parameter>'
        '<parameter name="c">None</parameter>'
        '<parameter name="d">42</parameter>'
        '<arg name="e">plain_str</arg>'
    )
    parsed_xml = tool_repair._parse_xml_parameters(xml)
    assert parsed_xml == {"a": True, "b": False, "c": None, "d": 42, "e": "plain_str"}

    # repair_tool_arguments
    assert tool_repair.repair_tool_arguments({"k": '<arg name="z">1</arg>', "u": "<arg>bad</arg>"}) == {
        "k": {"z": 1},
        "u": "<arg>bad</arg>",
    }
    assert tool_repair.repair_tool_arguments("") == {}
    assert tool_repair.repair_tool_arguments("   ") == {}
    assert tool_repair.repair_tool_arguments([("a", 1)]) == {"a": 1}
    assert tool_repair.repair_tool_arguments(12345) == {}
    assert tool_repair.repair_tool_arguments("```unclosed") == {}
    assert tool_repair.repair_tool_arguments("a } b { c") == {}
    assert tool_repair.repair_tool_arguments('prefix ```json\n{"a": 1}\n``` suffix') == {"a": 1}
    assert tool_repair.repair_tool_arguments('<arg name="a">1</arg>') == {"a": 1}
    assert tool_repair.repair_tool_arguments("prefix {'a': True, 'b': None, 'c': False,} suffix") == {
        "a": True,
        "b": None,
        "c": False,
    }
    assert tool_repair.repair_tool_arguments("['x', 'y']") == ["x", "y"]
    assert tool_repair.repair_tool_arguments("{unrepairable") == {}

    # canonicalize_tool_arguments & compute_canonical_tool_signature
    canon = tool_repair.canonicalize_tool_arguments({"b": [1, {2}], "a": frozenset({"z", "a"})})
    assert canon["a"] == ["a", "z"]
    sig1 = tool_repair.compute_canonical_tool_signature("Tool", '{"b": 2, "a": 1}')
    sig2 = tool_repair.compute_canonical_tool_signature("tool", "{bad json}")
    sig3 = tool_repair.compute_canonical_tool_signature("tool", "plain_non_json_arg")
    assert sig1.startswith("tool:") and sig2.startswith("tool:") and sig3.startswith("tool:")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(json, "dumps", lambda *_a, **_kw: (_ for _ in ()).throw(TypeError("no")))
        sig3 = tool_repair.compute_canonical_tool_signature("tool", {"a": 1})
        assert sig3.startswith("tool:")

    # _sample_value_for_prop & build_diagnostic_error_feedback
    assert tool_repair._sample_value_for_prop("k", {"enum": ["A", "B"]}) == "A"
    assert tool_repair._sample_value_for_prop("k", {"type": ["integer", "null"], "minimum": 1, "maximum": 5}) == 3
    assert tool_repair._sample_value_for_prop("k", {"type": "number", "minimum": 2.0}) == 2.0
    assert tool_repair._sample_value_for_prop("k", {"type": "integer"}) == 1
    assert tool_repair._sample_value_for_prop("k", {"type": "number"}) == 1.0
    assert tool_repair._sample_value_for_prop("k", {"type": "boolean"}) is True
    assert tool_repair._sample_value_for_prop("k", {"type": "array", "items": {"type": "string", "minLength": 10}})
    assert tool_repair._sample_value_for_prop("k", {"type": "array"}) == []
    assert tool_repair._sample_value_for_prop("k", {"type": "object"}) == {}

    diag_schema = {
        "required": ["req_missing", "req_missing", "req_ok", "req_bad"],
        "properties": {
            "bad_spec": "not-dict",
            "no_type": {"minimum": 1},
            "multi_type": {"type": ["string", "null"]},
            "req_missing": {"type": "string", "minLength": 5},
            "req_ok": {"type": "string"},
            "req_bad": {"type": "integer", "minimum": 1, "maximum": 10},
            "low_num": {"type": "number", "minimum": 5},
            "high_num": {"type": "number", "maximum": 10},
            "short_str": {"type": "string", "minLength": 5},
            "wrong_type": {"type": "string"},
            "flag": {"type": "boolean"},
            "num": {"type": "number", "enum": [1, 2]},
            "mention_only": {"type": "string"},
        },
    }
    fb = tool_repair.build_diagnostic_error_feedback(
        "test_tool",
        {
            "req_ok": "valid",
            "req_bad": True,
            "multi_type": "ok",
            "low_num": 1,
            "high_num": 50,
            "short_str": "x",
            "wrong_type": 9,
            "flag": "bad",
            "num": 9,
            "req_missing": None,
        },
        "error on 'mention_only'",
        diag_schema,
    )
    assert "req_missing" in fb["failed_fields"] and "req_bad" in fb["failed_fields"]
    assert "mention_only" in fb["failed_fields"]
    fb_ok = tool_repair.build_diagnostic_error_feedback(
        "test_tool", {"a": "ok"}, "generic", {"properties": {"a": {"type": "string"}}}
    )
    assert fb_ok["failed_fields"] == []

    # tool_argument_coercion
    assert tool_argument_coercion._clamp_integer_score_field("other", 99) == 99
    assert tool_argument_coercion.coerce_tool_arguments(non_str, {}) is non_str
    assert tool_argument_coercion.coerce_tool_arguments({}, {"properties": "bad"}) == {}

    full_schema = {
        "required": [
            "symbol",
            "with_default",
            "confidence",
            "macro_regime",
            "timeframe",
            "key_data_points_used",
            "checklist",
            "priced_in_assessment",
            "strongest_counter_thesis",
            "risk_sentiment",
            "reevaluation_trigger",
            "entry_condition",
            "rationale",
            "invalidation",
            "confluence_score",
            "priced_in_score",
        ],
        "properties": {
            "symbol": {"type": "string"},
            "with_default": {"type": "string", "default": "DEF"},
            "confidence": {"type": "number"},
            "macro_regime": {
                "type": "string",
                "enum": ["risk_on", "risk_off", "stagflation", "disinflation", "transition", "mixed"],
            },
            "timeframe": {"type": "string", "enum": ["H1", "H4", "D1"]},
            "key_data_points_used": {"type": "object"},
            "checklist": {"type": "object"},
            "priced_in_assessment": {"type": "object"},
            "strongest_counter_thesis": {"type": "string"},
            "risk_sentiment": {"type": "string", "enum": ["risk-on", "risk-off", "mixed"]},
            "reevaluation_trigger": {"type": "object"},
            "entry_condition": {"type": "object"},
            "rationale": {"type": "string"},
            "invalidation": {"type": "string"},
            "confluence_score": {"type": "integer"},
            "priced_in_score": {"type": "integer"},
            "invalidation_direction": {"type": "string", "enum": ["above", "below"]},
            "trigger_type": {"type": "string", "enum": ["price_level", "indicator", "time", "news"]},
            "entry_type": {"type": "string", "enum": ["market", "limit", "trigger"]},
            "direction": {"type": "string", "enum": ["buy", "sell"]},
            "currency_bias": {"type": "object"},
            "confluence_factors": {"type": "array"},
            "empty_arr": {"type": "array"},
            "str_arr": {"type": "array"},
            "bad_json_arr": {"type": "array"},
            "flag": {"type": "boolean"},
            "str_field": {"type": "string"},
            "num_field": {"type": "number"},
            "int_field": {"type": "integer"},
            "specialist_adjudication": {"type": "object"},
            "priced_in_override_justification": {"type": "object"},
            "bias_continuity_justification": {"type": "object"},
            "not_dict_prop": "ignore",
        },
    }
    coerced = tool_argument_coercion.coerce_tool_arguments(
        {
            "decision": "buy",
            "stop_loss": 1.08,
            "direction": "long",
            "currency_confidence": {"USD": 0.8},
            "currency_bias": {"USD": "STRONG_BULLISH"},
            "confluence_factors": '["microstructure", "pattern"]',
            "empty_arr": "none",
            "str_arr": "single_item",
            "bad_json_arr": "[bad",
            "flag": "yes",
            "str_field": 123,
            "num_field": "$1,234.50",
            "int_field": "5.0",
            "invalidation_direction": "up",
            "trigger_type": "rsi",
            "entry_type": "limit_order",
            "extra_unknown": 1,
        },
        full_schema,
        default_symbol="eurusd",
    )
    assert coerced["symbol"] == "EURUSD"
    assert coerced["decision"] == "wait"
    assert coerced["flag"] is True and coerced["num_field"] == 1234.5 and coerced["int_field"] == 5

    # Test additional enum/object branches in tool_argument_coercion
    coerced2 = tool_argument_coercion.coerce_tool_arguments(
        {
            "risk_sentiment": "cautious",
            "macro_regime": "crisis",
            "timeframe": "15m",
            "invalidation_direction": "down",
            "trigger_type": "fomc",
            "entry_type": "stop_order",
            "direction": "short",
            "flag": "false",
            "int_field": 7.0,
            "num_field": "bad",
            "specialist_adjudication": "no conflict",
            "priced_in_override_justification": "not required",
            "bias_continuity_justification": "USD sticky due to NFP",
            "reevaluation_trigger": "check at close",
            "entry_condition": "enter on pullbacks",
        },
        full_schema,
    )
    assert coerced2["risk_sentiment"] == "mixed"
    assert coerced2["macro_regime"] == "risk_off"
    assert coerced2["timeframe"] == "H1"
    assert coerced2["specialist_adjudication"] is None

    coerced3 = tool_argument_coercion.coerce_tool_arguments(
        {
            "risk_sentiment": "bullish_on",
            "macro_regime": "stagflation",
            "timeframe": "H4",
            "trigger_type": "price",
            "entry_type": "now",
            "specialist_adjudication": "USD conflict with DXY",
            "priced_in_override_justification": "Massive NFP surprise invalidated stage1",
            "bias_continuity_justification": "none",
            "int_field": "bad",
            "key_data_points_used": '{"cpi": 3.1}',
        },
        full_schema,
    )
    assert coerced3["specialist_adjudication"]["conflict_detected"] is True
    assert coerced3["priced_in_override_justification"]["override_reason"]

    # More coercion coverage: all remaining enum, type, XML/JSON object, and error branches
    full_schema["properties"]["null_prop"] = {"type": "null"}
    for rs_in, mr_in in [
        ("risk_off", "expansion"),
        ("unknown", "disinflation_regime"),
        ("risk-on", "transition_phase"),
        ("risk off foo", "stagflation_bias"),
        ("x", "weird"),
    ]:
        tool_argument_coercion.coerce_tool_arguments(
            {
                "risk_sentiment": rs_in,
                "macro_regime": mr_in,
                "trigger_type": "timer",
                "invalidation_direction": 123,
                "specialist_adjudication": {},
                "priced_in_override_justification": {"not_applicable": True},
                "priced_in_assessment": "not-json",
                "key_data_points_used": "{bad json",
            },
            full_schema,
        )
    tool_argument_coercion.coerce_tool_arguments(
        {
            "decision": "buy",
            "timeframe": "1h",
            "invalidation_direction": "sideways",
            "trigger_type": "other",
            "entry_type": "unknown",
            "direction": "sideways",
            "flag": True,
            "num_field": 1.5,
            "int_field": True,
            "bad_json_arr": "[bad]",
            "str_arr": ["already"],
            "not_dict_prop": 1,
            "null_prop": None,
            "priced_in_override_justification": "short",
            "key_data_points_used": '<arg name="k">1</arg>',
            "checklist": "{bad_obj}",
        },
        full_schema,
    )
    tool_argument_coercion.coerce_tool_arguments(
        {"decision": "buy", "int_field": "1.5", "flag": "maybe", "timeframe": "W1"},
        full_schema,
    )
    tool_argument_coercion.coerce_tool_arguments(
        {"int_field": 10**400},
        full_schema,
    )
    tool_argument_coercion.coerce_tool_arguments(
        {"int_field": 1.5},
        full_schema,
    )
    tool_argument_coercion.coerce_tool_arguments(
        {"decision": "buy"},
        {"required": ["rationale"], "properties": {"rationale": {"type": "string"}}},
    )
    tool_argument_coercion.coerce_tool_arguments(
        {"other_enum": "gamma"},
        {"properties": {"other_enum": {"type": "string", "enum": ["alpha", "beta"]}}},
    )

    # deep_repair_tool_arguments
    assert tool_deep_repair.deep_repair_tool_arguments("t", non_str, {}, "err") is False
    dr_schema = {
        "type": "object",
        "required": [
            "macro_narrative",
            "risk_sentiment",
            "macro_regime",
            "confidence",
            "rationale",
            "confluence_score",
            "priced_in_score",
            "symbol",
        ],
        "properties": {
            "macro_narrative": {"type": "string"},
            "risk_sentiment": {"type": "string", "enum": ["risk-on", "risk-off", "mixed"]},
            "macro_regime": {"type": "string"},
            "confidence": {"type": "number"},
            "rationale": {"type": "string"},
            "confluence_score": {"type": "integer", "minimum": 0, "maximum": 100},
            "priced_in_score": {"type": "integer", "minimum": 1, "maximum": 10},
            "symbol": {"type": "string"},
            "direction": {"type": "string", "enum": ["bullish", "bearish"]},
            "type": {"type": "string"},
            "detail": {"type": "string"},
            "entry_condition": {"type": "object"},
            "reevaluation_trigger": {"type": "object"},
            "checklist": {"type": "object"},
            "with_def": {"type": "string", "default": "ok"},
        },
    }
    # Strict failures
    assert (
        tool_deep_repair.deep_repair_tool_arguments(
            "t", {}, dr_schema, "'macro_narrative' is a required property", strict_validation=True
        )
        is False
    )
    assert (
        tool_deep_repair.deep_repair_tool_arguments(
            "t", {}, dr_schema, "'risk_sentiment' is a required property", strict_validation=True
        )
        is False
    )
    assert (
        tool_deep_repair.deep_repair_tool_arguments(
            "t", {}, dr_schema, "'macro_regime' is a required property", strict_validation=True
        )
        is False
    )
    assert (
        tool_deep_repair.deep_repair_tool_arguments("t", {}, dr_schema, "'checklist' is a required property") is False
    )
    assert (
        tool_deep_repair.deep_repair_tool_arguments(
            "t", {}, dr_schema, "'rationale' is a required property", strict_validation=True
        )
        is False
    )
    assert (
        tool_deep_repair.deep_repair_tool_arguments(
            "t", {}, dr_schema, "'reasoning_summary' is a required property", strict_validation=True
        )
        is False
    )

    # Missing property repairs
    for prop, extra in [
        ("macro_narrative", {"assistant_text": "Long macro analysis text exceeding thirty characters."}),
        ("risk_sentiment", {"assistant_text": "Market is risk-on today"}),
        ("risk_sentiment", {"assistant_text": "Market is risk-off today"}),
        ("confidence", {"args": {"decision": "buy"}}),
        ("type", {"args": {"entry_condition": {"price": 1.1}, "reevaluation_trigger": {}}}),
        ("detail", {"args": {"entry_condition": {"type": "market"}, "reevaluation_trigger": {}}}),
        ("reevaluation_trigger", {}),
        ("entry_condition", {"args": {"decision": "sell"}}),
        ("rationale", {"assistant_text": "Good rationale"}),
        ("confluence_score", {"args": {"decision": "buy"}}),
        ("priced_in_score", {"args": {"decision": "sell"}}),
        ("override_reason", {}),
        ("conflict_detected", {}),
        ("symbol", {"tool_name": "submit_asset_analysis", "assistant_text": "Check XAUUSD setup"}),
        ("symbol", {"tool_name": "submit_asset_analysis", "assistant_text": ""}),
        ("with_def", {}),
        ("unknown_prop", {}),
    ]:
        t_name = extra.get("tool_name", "t")
        a = dict(extra.get("args", {}))
        tool_deep_repair.deep_repair_tool_arguments(
            t_name,
            a,
            {"type": "object", "properties": dr_schema["properties"]},
            f"'{prop}' is a required property",
            assistant_text=extra.get("assistant_text", ""),
        )

    # Bounds + enum synonym replacement
    a_bounds = {"confluence_score": 150, "priced_in_score": 0, "direction": "long", "nested": [{"x": "long"}]}
    tool_deep_repair.deep_repair_tool_arguments(
        "t",
        a_bounds,
        {"type": "object", "properties": dr_schema["properties"]},
        "'150' is greater than the maximum of '100'",
    )
    tool_deep_repair.deep_repair_tool_arguments(
        "t",
        a_bounds,
        {"type": "object", "properties": dr_schema["properties"]},
        "'0' is less than the minimum of '1'",
    )
    tool_deep_repair.deep_repair_tool_arguments(
        "t",
        a_bounds,
        {"type": "object", "properties": dr_schema["properties"]},
        "'long' is not one of ['bullish', 'bearish']",
    )
    a_bull = {"direction": "bull"}
    tool_deep_repair.deep_repair_tool_arguments(
        "t",
        a_bull,
        {"type": "object", "properties": dr_schema["properties"]},
        "'bull' is not one of ['bullish', 'bearish']",
    )
    assert a_bounds["confluence_score"] == 20 and a_bounds["priced_in_score"] == 1 and a_bull["direction"] == "bullish"

    # Extra deep_repair branches: non-strict missing defaults, wait decisions, already-repaired, list enums, fresh min bound
    for prop, extra in [
        ("macro_narrative", {"assistant_text": ""}),
        ("risk_sentiment", {"assistant_text": "neutral"}),
        ("macro_regime", {}),
        ("confidence", {"args": {"decision": "wait"}}),
        (
            "type",
            {
                "args": {
                    "entry_condition": {"type": "market", "detail": "ok"},
                    "reevaluation_trigger": {"type": "time", "detail": "ok"},
                }
            },
        ),
        ("type", {}),
        ("detail", {"args": {"entry_condition": {"detail": "ok"}, "reevaluation_trigger": {"detail": "ok"}}}),
        ("detail", {}),
        ("entry_condition", {"args": {"decision": "wait"}}),
        ("rationale", {"args": {"_repaired_missing_fields": ["rationale"]}, "assistant_text": ""}),
        ("confluence_score", {"args": {"decision": "wait"}}),
        ("priced_in_score", {"args": {"decision": "wait"}}),
        ("symbol", {"tool_name": "submit_asset_analysis", "default_symbol": "usdjpy"}),
    ]:
        t_name = extra.get("tool_name", "t")
        a = dict(extra.get("args", {}))
        tool_deep_repair.deep_repair_tool_arguments(
            t_name,
            a,
            {"type": "object", "properties": dr_schema["properties"]},
            f"'{prop}' is a required property",
            assistant_text=extra.get("assistant_text", ""),
            strict_validation=False,
            default_symbol=extra.get("default_symbol"),
        )
    fresh_min = {"priced_in_score": 0, "confluence_score": 5}
    tool_deep_repair.deep_repair_tool_arguments(
        "t",
        fresh_min,
        {"type": "object", "properties": dr_schema["properties"]},
        "'0' is less than the minimum of '1'",
    )
    assert fresh_min["priced_in_score"] == 1
    tool_deep_repair.deep_repair_tool_arguments(
        "t",
        {
            "confluence_score": 150,
            "priced_in_score": "not-num",
            "_repaired_missing_fields": ["confluence_score", "priced_in_score"],
        },
        {"type": "object", "properties": dr_schema["properties"]},
        "'150' is greater than the maximum of '100'",
    )
    tool_deep_repair.deep_repair_tool_arguments(
        "t",
        {"priced_in_score": 0, "_repaired_missing_fields": ["priced_in_score"]},
        {"type": "object", "properties": dr_schema["properties"]},
        "'0' is less than the minimum of '1'",
    )
    tool_deep_repair.deep_repair_tool_arguments(
        "t",
        {"direction": "Bullish"},
        {"type": "object", "properties": dr_schema["properties"]},
        "'Bullish' is not one of ['bullish', 'bearish']",
    )
    tool_deep_repair.deep_repair_tool_arguments(
        "t",
        {"direction": "unknown_val"},
        {"type": "object", "properties": dr_schema["properties"]},
        "'unknown_val' is not one of ['bullish', 'bearish']",
    )
    list_enum_args: Dict[str, Any] = {"items": ["bull", "keep", ["bull"], {"sub": "bull"}]}
    tool_deep_repair._replace_enum_value(list_enum_args["items"], "bull", "bullish")
    tool_deep_repair._replace_enum_value("scalar", "bull", "bullish")
    assert list_enum_args["items"][0] == "bullish" and list_enum_args["items"][2][0] == "bullish"


# ---------------------------------------------------------------------------
# tool_batch_executor.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tool_batch_executor_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    PBE = tool_batch_executor.PersistBeforeExecuteBarrier
    assert await PBE.persist_or_abort(None, []) == (True, None)

    async def _fail_persist(_p: List[Dict[str, Any]]) -> bool:
        return False

    async def _err_persist(_p: List[Dict[str, Any]]) -> bool:
        raise RuntimeError("disk full")

    assert (await PBE.persist_or_abort(_fail_persist, []))[0] is False
    assert (await PBE.persist_or_abort(_err_persist, []))[0] is False

    # ESTOP active before round
    monkeypatch.setattr(tool_batch_executor, "is_estop_active", lambda: True)
    monkeypatch.setattr(tool_batch_executor, "get_estop_details", lambda: {"reason": "manual halt"})
    coord = tool_batch_executor.TurnToolRoundCoordinator(valid_tool_names={"get_price", "place_order", "custom_op"})
    v_estop = await coord.execute_tool_round([], lambda _n, _a: asyncio.sleep(0))
    assert v_estop.action == "break" and "manual halt" in (v_estop.halt_reason or "")

    # Clear ESTOP; test invalid-only batch (dup, unknown, bad JSON)
    monkeypatch.setattr(tool_batch_executor, "is_estop_active", lambda: False)
    v_inv = await coord.execute_tool_round(
        [
            {"id": "1", "function": {"name": "get_price", "arguments": "{}"}},
            {"id": "2", "function": {"name": "get_price", "arguments": "{}"}},  # duplicate if valid; wait 1st is valid!
        ],
        lambda _n, _a: asyncio.sleep(0, result={"ok": True}),
    )
    assert v_inv.action == "continue"

    v_only_inv = await coord.execute_tool_round(
        [
            {"id": "1", "function": {"name": "bogus", "arguments": "{}"}},
            {"id": "2", "function": {"name": "get_price", "arguments": "{bad"}},
        ],
        lambda _n, _a: asyncio.sleep(0),
    )
    assert v_only_inv.action == "continue" and len(v_only_inv.tool_results) == 2

    # Persist failure
    coord_fail_p = tool_batch_executor.TurnToolRoundCoordinator(persist_callback=_fail_persist)
    v_pf = await coord_fail_p.execute_tool_round(
        [{"id": "1", "function": {"name": "get_price", "arguments": {"s": "EURUSD"}}}],
        lambda _n, _a: asyncio.sleep(0),
    )
    assert v_pf.persistence_failed is True

    # Read + mutation + trade_ + error + media_blocks + mid-batch ESTOP
    calls_made = 0

    async def _exec(name: str, _args: Dict[str, Any]) -> Any:
        nonlocal calls_made
        calls_made += 1
        if name == "custom_op":
            raise RuntimeError("tool boom")
        if name == "get_price":
            return {"content_blocks": [{"type": "image", "source": {"data": "abc"}}], "ok": True}
        return "ok"

    async def _ok_persist(_p: List[Dict[str, Any]]) -> bool:
        return True

    coord_ok = tool_batch_executor.TurnToolRoundCoordinator(
        persist_callback=_ok_persist,
        valid_tool_names={"get_price", "place_order", "trade_check", "custom_op"},
    )
    estop_seq = iter([False, False, True])
    monkeypatch.setattr(tool_batch_executor, "is_estop_active", lambda: next(estop_seq, True))
    v_mix = await coord_ok.execute_tool_round(
        [
            {"id": "r1", "function": {"name": "get_price", "arguments": "{}"}},
            {"id": "m1", "function": {"name": "custom_op", "arguments": "{}"}},
            {"id": "m2", "function": {"name": "trade_check", "arguments": "{}"}},
        ],
        _exec,
    )
    assert any("media_blocks" in r for r in v_mix.tool_results)
    assert any("ESTOP" in r["content"] for r in v_mix.tool_results)

    # Empty string raw_arguments, mutation-only batch with mutation verb (no read calls)
    coord_mut = tool_batch_executor.TurnToolRoundCoordinator(
        persist_callback=_ok_persist,
        valid_tool_names={"execute_trade_step"},
    )
    monkeypatch.setattr(tool_batch_executor, "is_estop_active", lambda: False)
    v_mut_only = await coord_mut.execute_tool_round(
        [{"id": "e1", "function": {"name": "execute_trade_step", "arguments": ""}}],
        _exec,
    )
    assert v_mut_only.action == "continue" and len(v_mut_only.tool_results) == 1


# ---------------------------------------------------------------------------
# tool_safety_policy.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tool_safety_policy_all_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    TSP = tool_safety_policy.ToolSafetyPolicy
    # classify_action_type
    assert TSP.classify_action_type("terminal", {"command": "pytest"})[0] == "execute_terminal_command"
    assert TSP.classify_action_type("terminal", {"command": "git status"}) == (None, None)
    assert TSP.classify_action_type("computer_use", {"action": "click"})[0] == "desktop_gui_action"
    assert TSP.classify_action_type("computer_use", {"action": "screenshot"})[0] == "desktop_gui_action"
    assert TSP.classify_action_type(
        "computer_use",
        {"action": "screenshot"},
        guard_context={"allow_unprompted_screenshot": True},
    ) == (None, None)
    assert TSP.classify_action_type("mcp_mt5_place_order", {})[0] == "mcp_write"
    assert (
        TSP.classify_action_type("write_file", {}, domain_profile="chat", scoped_deliverable_allowed=False)[0]
        == "file_write"
    )
    assert (
        TSP.classify_action_type("exit_plan_mode", {}, guard_context={"interactive_chat": True})[0] == "exit_plan_mode"
    )
    assert TSP.classify_action_type("place_order", {}, require_approval=True)[0] == "place_order"

    # evaluate_gate
    assert await TSP.evaluate_gate("c1", "write_file", {}, "s1", require_approval=False) is None
    assert await TSP.evaluate_gate("c1", "get_tick", {}, "s1", require_approval=True) is None

    async def _cb_enum(_t: str, _d: str, _det: Dict[str, Any]) -> ApprovalOutcome:
        return ApprovalOutcome.ALLOWED_ONCE

    assert (
        await TSP.evaluate_gate("c1", "write_file", {}, "s1", require_approval=True, approval_callback=_cb_enum) is None
    )
    assert (
        await TSP.evaluate_gate(
            "c1", "write_file", {}, "s1", require_approval=True, approval_callback=lambda *_a: "yes"
        )
        is None
    )
    assert (
        await TSP.evaluate_gate("c1", "write_file", {}, "s1", require_approval=True, approval_callback=lambda *_a: True)
        is None
    )
    assert (
        await TSP.evaluate_gate("c1", "write_file", {}, "s1", require_approval=True, approval_callback=lambda *_a: 123)
    ).error_code == "APPROVAL_REQUIRED"
    assert (
        await TSP.evaluate_gate(
            "c1",
            "write_file",
            {},
            "s1",
            require_approval=True,
            approval_callback=lambda *_a: (_ for _ in ()).throw(RuntimeError("cb")),
        )
    ).error_code == "APPROVAL_REQUIRED"

    fake_svc = SimpleNamespace(request_approval=lambda **_kw: asyncio.sleep(0, result=ApprovalOutcome.REJECTED))
    monkeypatch.setattr(tool_safety_policy, "get_user_approval_service", lambda: fake_svc)
    assert (
        await TSP.evaluate_gate("c1", "write_file", {}, "s1", require_approval=True)
    ).error_code == "APPROVAL_REQUIRED"

    # evaluate_fortress role profiles
    from monika.core.config import role_profiles

    monkeypatch.setattr(
        role_profiles,
        "ROLE_CAPABILITY_PROFILES",
        {
            **role_profiles.ROLE_CAPABILITY_PROFILES,
            "empty_role": SimpleNamespace(
                allowed_tool_categories=frozenset(),
                allow_cua=False,
                allow_filesystem_write=False,
                allow_deliverable_write=False,
                allow_broker_write=False,
            ),
            "no_fs_role": SimpleNamespace(
                allowed_tool_categories=frozenset({"GENERAL", "SYSTEM"}),
                allow_cua=False,
                allow_filesystem_write=False,
                allow_deliverable_write=True,
                allow_broker_write=False,
            ),
        },
    )
    monkeypatch.setattr(
        role_profiles, "get_role_capability_profile", lambda r: role_profiles.ROLE_CAPABILITY_PROFILES[r]
    )
    monkeypatch.setattr(role_profiles, "resolve_canonical_task_role", lambda r, warn=False: r)

    out_empty = await TSP.evaluate_fortress(
        call_id="1",
        tool_name="read_file",
        arguments={},
        effective_approval_cb=None,
        effective_require_approval=False,
        session_id="s1",
        guard_context=None,
        task_role="empty_role",
        domain_profile="coding",
        resolve_tool_category_fn=lambda _n: "GENERAL",
    )
    assert out_empty and out_empty.error_code == "ROLE_CAPABILITY_DENIED"

    out_cat = await TSP.evaluate_fortress(
        call_id="1",
        tool_name="place_order",
        arguments={},
        effective_approval_cb=None,
        effective_require_approval=False,
        session_id="s1",
        guard_context=None,
        task_role="no_fs_role",
        domain_profile="trading",
        resolve_tool_category_fn=lambda _n: "TRADING",
    )
    assert out_cat and out_cat.error_code == "ROLE_CAPABILITY_DENIED"

    out_cua = await TSP.evaluate_fortress(
        call_id="1",
        tool_name="computer_use",
        arguments={"action": "click"},
        effective_approval_cb=None,
        effective_require_approval=False,
        session_id="s1",
        guard_context=None,
        task_role="no_fs_role",
        domain_profile="cua",
        resolve_tool_category_fn=lambda _n: "GENERAL",
    )
    assert out_cua and out_cua.error_code == "ROLE_CAPABILITY_DENIED"

    out_fs = await TSP.evaluate_fortress(
        call_id="1",
        tool_name="write_file",
        arguments={"path": "src/a.py"},
        effective_approval_cb=None,
        effective_require_approval=False,
        session_id="s1",
        guard_context=None,
        task_role="no_fs_role",
        domain_profile="coding",
        resolve_tool_category_fn=lambda _n: "GENERAL",
    )
    assert out_fs and out_fs.error_code == "ROLE_CAPABILITY_DENIED"

    out_brk = await TSP.evaluate_fortress(
        call_id="1",
        tool_name="place_order",
        arguments={},
        effective_approval_cb=None,
        effective_require_approval=False,
        session_id="s1",
        guard_context=None,
        task_role="no_fs_role",
        domain_profile="trading",
        resolve_tool_category_fn=lambda _n: "GENERAL",
    )
    assert out_brk and out_brk.error_code == "ROLE_CAPABILITY_DENIED"

    # guard_context allow_broker_write=False, hardline terminal, write path violation, read path violation
    out_ctx_brk = await TSP.evaluate_fortress(
        call_id="1",
        tool_name="place_order",
        arguments={},
        effective_approval_cb=None,
        effective_require_approval=False,
        session_id="s1",
        guard_context={"allow_broker_write": False},
        task_role=None,
        domain_profile="trading",
        resolve_tool_category_fn=lambda _n: "GENERAL",
    )
    assert out_ctx_brk and out_ctx_brk.error_code == "ROLE_CAPABILITY_DENIED"

    out_term = await TSP.evaluate_fortress(
        call_id="1",
        tool_name="terminal",
        arguments={"command": "rm -rf /"},
        effective_approval_cb=None,
        effective_require_approval=False,
        session_id="s1",
        guard_context=None,
        task_role=None,
        domain_profile="coding",
        resolve_tool_category_fn=lambda _n: "GENERAL",
    )
    assert out_term and out_term.error_code == "SECURITY_BLOCKLIST"

    out_wpath = await TSP.evaluate_fortress(
        call_id="1",
        tool_name="write_file",
        arguments={"path": ".env"},
        effective_approval_cb=None,
        effective_require_approval=False,
        session_id="s1",
        guard_context=None,
        task_role=None,
        domain_profile="coding",
        resolve_tool_category_fn=lambda _n: "GENERAL",
    )
    assert out_wpath and out_wpath.error_code == "SECURITY_PATH_VIOLATION"

    out_rpath = await TSP.evaluate_fortress(
        call_id="1",
        tool_name="read_file",
        arguments={"path": ".env"},
        effective_approval_cb=None,
        effective_require_approval=False,
        session_id="s1",
        guard_context=None,
        task_role=None,
        domain_profile="coding",
        resolve_tool_category_fn=lambda _n: "GENERAL",
    )
    assert out_rpath and out_rpath.error_code == "SECURITY_PATH_VIOLATION"

    # Cover cap_profile=None, scoped_deliverable_allowed=True on no_fs_role, safe terminal, safe write_file
    monkeypatch.setattr(
        role_profiles, "get_role_capability_profile", lambda r: role_profiles.ROLE_CAPABILITY_PROFILES.get(r)
    )
    assert (
        await TSP.evaluate_fortress(
            call_id="1",
            tool_name="terminal",
            arguments={"command": "echo ok"},
            effective_approval_cb=None,
            effective_require_approval=False,
            session_id="s1",
            guard_context=None,
            task_role="unknown_role",
            domain_profile="coding",
            resolve_tool_category_fn=lambda _n: "GENERAL",
        )
    ) is None
    monkeypatch.setenv("MONIKA_WRITE_SAFE_ROOT", str(tmp_path))
    assert (
        await TSP.evaluate_fortress(
            call_id="1",
            tool_name="write_file",
            arguments={"path": str(tmp_path / "reports" / "ok.md")},
            effective_approval_cb=None,
            effective_require_approval=False,
            session_id="s1",
            guard_context=None,
            task_role="no_fs_role",
            domain_profile="coding",
            resolve_tool_category_fn=lambda _n: "GENERAL",
        )
    ) is None

    # Happy pass through evaluate_fortress
    assert (
        await TSP.evaluate_fortress(
            call_id="1",
            tool_name="read_file",
            arguments={"path": str(tmp_path / "ok.txt")},
            effective_approval_cb=None,
            effective_require_approval=False,
            session_id="s1",
            guard_context=None,
            task_role=None,
            domain_profile="coding",
            resolve_tool_category_fn=lambda _n: "GENERAL",
        )
    ) is None
    assert tool_safety_policy.is_scoped_deliverable_write_allowed("write_file", {}, {"is_cron": True}) is False


# ---------------------------------------------------------------------------
# tool_scheduler.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tool_scheduler_all_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # normalize_tool_outcome
    to = tool_scheduler.ToolOutcome(output="done")
    assert tool_scheduler.normalize_tool_outcome(to) is to
    assert tool_scheduler.normalize_tool_outcome({"output": "x", "is_error": True}).is_error is True
    assert tool_scheduler.normalize_tool_outcome({"status": "error"}).is_error is True
    assert tool_scheduler.normalize_tool_outcome(None).output == ""
    assert tool_scheduler.normalize_tool_outcome("[ERROR] bad").is_error is True

    # extract_media_blocks_from_tool_result
    assert tool_scheduler.extract_media_blocks_from_tool_result("plain")[1] == []
    assert tool_scheduler.extract_media_blocks_from_tool_result("{bad")[1] == []
    assert tool_scheduler.extract_media_blocks_from_tool_result("[1, 2]")[1] == []
    assert tool_scheduler.extract_media_blocks_from_tool_result(123)[1] == []
    assert tool_scheduler.extract_media_blocks_from_tool_result('{"ok": true}')[0] == '{"ok": true}'
    assert (
        tool_scheduler.extract_media_blocks_from_tool_result(
            {"content_blocks": [{"type": "text", "text": "only text"}]}
        )[1]
        == []
    )

    img_res = {
        "content_blocks": [
            {"type": "image", "source": {"data": ""}},
            {"type": "image", "source": {"data": "AAAA"}},
            {"type": "image_url", "image_url": "not-data-uri"},
            {"type": "image_url", "image_url": "data:image/png;base64,"},
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,BBBB"}},
            {"type": "text", "text": "keep"},
            "non-dict",
        ],
        "image_data_uri": "data:image/png;base64,CCCC",
    }
    cleaned, blocks = tool_scheduler.extract_media_blocks_from_tool_result(img_res)
    assert len(blocks) == 2 and cleaned["image_data_uri"].startswith("[image attached")
    assert tool_scheduler.extract_media_blocks_from_tool_result({"image_data_uri": "data:image/png;base64,"})[1] == []

    # Visual file path: non-image suffix, empty 0-byte png, valid small, >256KB clamped + octet-stream/clamp err
    txt_file = tmp_path / "note.txt"
    txt_file.write_text("hi", encoding="utf-8")
    assert (
        tool_scheduler.extract_media_blocks_from_tool_result(
            {"file_path": str(txt_file)}, tool_name="plot_price_chart"
        )[1]
        == []
    )
    empty_png = tmp_path / "empty.png"
    empty_png.write_bytes(b"")
    assert (
        tool_scheduler.extract_media_blocks_from_tool_result(
            {"file_path": str(empty_png)}, tool_name="plot_price_chart"
        )[1]
        == []
    )

    _, blocks_uri = tool_scheduler.extract_media_blocks_from_tool_result(
        '{"image_data_uri": "data:image/png;base64,DDDD"}'
    )
    assert len(blocks_uri) == 1

    # Visual file path small + >256KB clamped + clamp exception
    img_file = tmp_path / "chart.png"
    img_file.write_bytes(b"pngbytes")
    _, f_blocks = tool_scheduler.extract_media_blocks_from_tool_result(
        {"file_path": str(img_file)}, tool_name="plot_price_chart"
    )
    assert len(f_blocks) == 1

    big_file = tmp_path / "big.png"
    big_file.write_bytes(b"x" * (260 * 1024))
    monkeypatch.setattr(
        "monika.application.analysis.tools.domain.multimodal_tools.VisionImageProcessor.clamp_image_to_budget",
        lambda _b: (b"clamped", "image/webp"),
    )
    _, big_blocks = tool_scheduler.extract_media_blocks_from_tool_result(
        {"file_path": str(big_file)}, tool_name="plot_price_chart"
    )
    assert big_blocks[0]["source"]["media_type"] == "image/webp"

    monkeypatch.setattr(
        "monika.application.analysis.tools.domain.multimodal_tools.VisionImageProcessor.clamp_image_to_budget",
        lambda _b: (b"clamped", "application/octet-stream"),
    )
    _, big_blocks_oct = tool_scheduler.extract_media_blocks_from_tool_result(
        {"file_path": str(big_file)}, tool_name="plot_price_chart"
    )
    assert big_blocks_oct[0]["source"]["media_type"] == "image/png"

    monkeypatch.setattr(
        "monika.application.analysis.tools.domain.multimodal_tools.VisionImageProcessor.clamp_image_to_budget",
        lambda _b: (_ for _ in ()).throw(RuntimeError("pil err")),
    )
    _, big_blocks_err = tool_scheduler.extract_media_blocks_from_tool_result(
        {"file_path": str(big_file)}, tool_name="plot_price_chart"
    )
    assert len(big_blocks_err) == 1

    # ToolCallRecovery
    rec = tool_scheduler.ToolCallRecovery()
    rec.register_assistant_tool_calls(
        [
            tool_scheduler.PlannedToolCall("c1", "t1", {"a": 1}),
            {"id": "c2", "function": {"name": "t2", "arguments": '{"b": 2}'}},
            {"id": "c3", "function": {"name": "t3", "arguments": "{bad"}},
            {"id": "c4", "function": {"name": "t4", "arguments": {"d": 4}}},
            {"id": "c5", "function": {"name": "t5", "arguments": 123}},
            {"id": "c6", "name": "t6", "arguments": {"e": 5}},
            "not-a-call",
            {"name": "no_id"},
        ]
    )
    rec.mark_dispatched("c1")
    rec.mark_dispatched("missing")
    rec.mark_completed("c2")
    rec.mark_completed("missing")
    synth_abort = rec.synthesize_missing_results(aborted=True)
    assert any(s.error_code == "TOOL_OUTCOME_UNKNOWN" for s in synth_abort)
    assert any(s.error_code == "ABORTED_BEFORE_DISPATCH" for s in synth_abort)

    rec2 = tool_scheduler.ToolCallRecovery()
    rec2.register_assistant_tool_calls([tool_scheduler.PlannedToolCall("c7", "t7", {})])
    assert rec2.synthesize_missing_results(aborted=False)[0].error_code == "TOOL_NOT_STARTED"

    # OrderedToolScheduler
    sched = tool_scheduler.OrderedToolScheduler(max_parallel_tool_calls=2)
    with pytest.raises(ValueError):
        await sched.execute_batch([])
    assert (
        await sched.execute_batch(
            [], execute_fn=lambda _c: asyncio.sleep(0, result=tool_scheduler.ToolCallOutcome("1", "t", "ok"))
        )
        == []
    )

    # Mixed parallel + serial + prepare_fn + commit_fn + exception in worker & serial
    async def _prep(c: tool_scheduler.PlannedToolCall) -> None:
        await asyncio.sleep(0)

    async def _commit(_o: tool_scheduler.ToolCallOutcome) -> None:
        await asyncio.sleep(0)

    async def _exec_call(c: tool_scheduler.PlannedToolCall) -> tool_scheduler.ToolCallOutcome:
        if c.call_id in ("p2", "s1"):
            raise RuntimeError("boom")
        return tool_scheduler.ToolCallOutcome(c.call_id, c.name, "ok")

    batch = [
        tool_scheduler.PlannedToolCall("p1", "r1", {}, is_concurrency_safe=True),
        tool_scheduler.PlannedToolCall("p2", "r2", {}, is_concurrency_safe=True),
        tool_scheduler.PlannedToolCall("s1", "w1", {}, is_concurrency_safe=False),
    ]
    outs = await sched.execute_batch(batch, prepare_fn=_prep, execute_fn=_exec_call, commit_fn=_commit)
    assert (
        len(outs) == 3 and outs[1].error_code == "EXECUTION_EXCEPTION" and outs[2].error_code == "EXECUTION_EXCEPTION"
    )

    # Cancellation before group & mid-prepare & inside parallel & serial
    ev_pre = asyncio.Event()
    ev_pre.set()
    outs_pre = await sched.execute_batch(
        batch, prepare_fn=_prep, execute_fn=_exec_call, commit_fn=_commit, cancel_event=ev_pre
    )
    assert all(o.error_code == "CANCELLED" for o in outs_pre)

    ev_mid = asyncio.Event()

    def _prep_sets_cancel(c: tool_scheduler.PlannedToolCall) -> None:
        if c.call_id == "p1":
            ev_mid.set()

    outs_mid = await sched.execute_batch(
        batch, prepare_fn=_prep_sets_cancel, execute_fn=_exec_call, cancel_event=ev_mid
    )
    assert all(o.error_code == "CANCELLED" for o in outs_mid)

    # Worker CancelledError & BaseException cleanup
    async def _exec_cancel(c: tool_scheduler.PlannedToolCall) -> tool_scheduler.ToolCallOutcome:
        if c.call_id == "p1":
            raise asyncio.CancelledError()
        await asyncio.sleep(5)
        return tool_scheduler.ToolCallOutcome(c.call_id, c.name, "ok")

    with pytest.raises(asyncio.CancelledError):
        await sched.execute_batch(batch[:2], execute_fn=_exec_cancel)

    # Also sync prepare_fn & sync commit_fn, serial pre-set cancel_event, and parallel task cancellation on BaseException
    await sched.execute_batch(
        batch,
        prepare_fn=lambda _c: None,
        execute_fn=_exec_call,
        commit_fn=lambda _o: None,
    )
    preset_cancel = asyncio.Event()
    preset_cancel.set()
    ser_only = [tool_scheduler.PlannedToolCall("s_can", "w_can", {}, is_concurrency_safe=False)]
    ser_can_out = await sched.execute_batch(ser_only, execute_fn=_exec_call, cancel_event=preset_cancel)
    assert ser_can_out[0].error_code == "CANCELLED"

    # Mid-serial cancel via prepare_fn: prepare sets cancel_event so serial execute checks cancel_event.is_set()
    mid_cancel = asyncio.Event()
    mid_ser = [
        tool_scheduler.PlannedToolCall("s_first", "w1", {}, is_concurrency_safe=False),
    ]
    mid_out = await sched.execute_batch(
        mid_ser,
        prepare_fn=lambda _c: mid_cancel.set(),
        execute_fn=_exec_call,
        cancel_event=mid_cancel,
    )
    assert mid_out[0].error_code == "CANCELLED"

    # commit_fn raises on idx=0 while idx=1 is still running -> pending sibling task cancelled
    async def _exec_slow_second(c: tool_scheduler.PlannedToolCall) -> tool_scheduler.ToolCallOutcome:
        if c.call_id == "p1":
            return tool_scheduler.ToolCallOutcome(c.call_id, c.name, "ok")
        await asyncio.sleep(5)
        return tool_scheduler.ToolCallOutcome(c.call_id, c.name, "ok")

    def _boom_commit(_o: tool_scheduler.ToolCallOutcome) -> None:
        raise RuntimeError("commit failed")

    with pytest.raises(RuntimeError, match="commit failed"):
        await sched.execute_batch(batch[:2], execute_fn=_exec_slow_second, commit_fn=_boom_commit)

    # None slot fallback when worker doesn't set slot (e.g. BaseException) + pending sibling cancelled
    class _WeirdErr(BaseException):
        pass

    async def _exec_base(c: tool_scheduler.PlannedToolCall) -> tool_scheduler.ToolCallOutcome:
        if c.call_id == "p1":
            await asyncio.sleep(0)
            raise _WeirdErr()
        await asyncio.sleep(5)
        return tool_scheduler.ToolCallOutcome(c.call_id, c.name, "ok")

    with pytest.raises(_WeirdErr):
        await sched.execute_batch(batch[:2], execute_fn=_exec_base)


# ---------------------------------------------------------------------------
# tool_shield_executor.py & tool_outcome_processor.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tool_shield_executor_and_outcome_processor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ledger = VerificationEvidenceLedger()
    fake_harness = SimpleNamespace(
        tool_executor=None,
        verification_ledger=ledger,
        settings={},
        guardrail_controller=SimpleNamespace(
            record_tool_call=lambda *_a: None,
            record_success=lambda: None,
            record_denial=lambda: None,
        ),
        fs_observation_gate=None,
        _extract_target_paths=lambda _n, _a: [str(tmp_path / "a.py")],
        _is_mandatory_stage_tool=lambda n, _s: n == "submit_asset_analysis",
        stall_guard=SimpleNamespace(record_call=lambda *_a, **_kw: None, check_stall=lambda: (False, False, None)),
        general_tool_pruner=SimpleNamespace(prune_by_tool_type=lambda _n, c, max_chars=100: c),
        _filter_loaded_tools_for_role=lambda _cat, schemas: schemas,
        _schema_tool_name=lambda s: s.get("name", ""),
        _promote_dynamic_tools_with_lru=lambda active, names, newly, lru: newly,
        _maybe_extend_elastic_turns=lambda **_kw: (_kw["effective_max_turns"], _kw["max_total_steps"]),
        _follow_up_queue=[],
        _append_follow_up_event=lambda *_a: None,
        todo_state=None,
        _evaluate_anti_slop_retry=lambda **_kw: (False, _kw["final_text"], True),
    )

    # recalculate_proposal_sizing_if_needed
    await tool_shield_executor.ToolShieldExecutor.recalculate_proposal_sizing_if_needed(
        fake_harness, None, {"decision": "wait"}
    )
    await tool_shield_executor.ToolShieldExecutor.recalculate_proposal_sizing_if_needed(
        fake_harness, None, {"decision": "buy", "symbol": "EURUSD", "entry_price": "bad"}
    )

    monkeypatch.setattr(
        "monika.application.bootstrap.resolve_port",
        lambda _n, _c: SimpleNamespace(get_latest_close_price=lambda **_kw: asyncio.sleep(0, result=1.0850)),
    )
    monkeypatch.setattr(
        "monika.domain.risk.position_sizing.calculate_lot_size",
        lambda **_kw: asyncio.sleep(0, result={"recommended_lots": 0.1, "is_valid": True}),
    )
    args_buy: Dict[str, Any] = {"decision": "buy", "symbol": "EURUSD", "stop_loss": 1.0800, "take_profit": 1.0950}
    await tool_shield_executor.ToolShieldExecutor.recalculate_proposal_sizing_if_needed(
        fake_harness, SimpleNamespace(session=object(), symbol="EURUSD"), args_buy
    )
    assert args_buy["lot_size"] == 0.1

    monkeypatch.setattr(
        "monika.domain.risk.position_sizing.calculate_lot_size",
        lambda **_kw: (_ for _ in ()).throw(RuntimeError("sizing err")),
    )
    await tool_shield_executor.ToolShieldExecutor.recalculate_proposal_sizing_if_needed(
        fake_harness,
        SimpleNamespace(session=object(), symbol="EURUSD"),
        {"decision": "sell", "symbol": "GBPUSD", "stop_loss": 1.25},
    )

    # execute_tool_with_financial_shield variants
    class _ExecWithSess:
        async def execute(self, name: str, args: Dict[str, Any], session: Any = None) -> Dict[str, Any]:
            return {"ok": True}

    class _ExecNoSess:
        async def execute(self, name: str, args: Dict[str, Any]) -> str:
            return "plain"

    assert (
        await tool_shield_executor.ToolShieldExecutor.execute_tool_with_financial_shield(
            fake_harness, "1", "ping", {}, session="s", loop_executor=_ExecWithSess()
        )
    ).is_error is False
    assert (
        await tool_shield_executor.ToolShieldExecutor.execute_tool_with_financial_shield(
            fake_harness, "1", "ping", {}, loop_executor=_ExecNoSess()
        )
    ).content == "plain"
    assert (
        await tool_shield_executor.ToolShieldExecutor.execute_tool_with_financial_shield(
            fake_harness, "1", "ping", {}, loop_executor=lambda _n, _a: "sync"
        )
    ).content == "sync"
    assert (
        await tool_shield_executor.ToolShieldExecutor.execute_tool_with_financial_shield(
            fake_harness, "1", "ping", {}, loop_executor=None
        )
    ).is_error is True

    # session ToolExecutor & propose_action fallback
    monkeypatch.setattr(
        "monika.application.analysis.tools.tool_executor.ToolExecutor",
        lambda _s: SimpleNamespace(execute=lambda _n, _a: asyncio.sleep(0, result={"ok": True})),
    )
    fake_harness_noexec = SimpleNamespace(**{**fake_harness.__dict__, "tool_executor": None})
    assert (
        await tool_shield_executor.ToolShieldExecutor.execute_tool_with_financial_shield(
            fake_harness_noexec, "1", "ping", {}, session=SimpleNamespace()
        )
    ).is_error is False

    monkeypatch.setattr(
        "monika.application.analysis.tools.handlers.position_mgmt.handle_propose_action",
        lambda _a, session=None: asyncio.sleep(0, result={"status": "proposed"}),
    )
    assert (
        await tool_shield_executor.ToolShieldExecutor.execute_tool_with_financial_shield(
            fake_harness_noexec, "1", "propose_action", {}
        )
    ).is_error is False

    # CancelledError & Exception
    interrupted: List[Dict[str, Any]] = []
    with pytest.raises(asyncio.CancelledError):
        await tool_shield_executor.ToolShieldExecutor.execute_tool_with_financial_shield(
            fake_harness,
            "1",
            "place_order",
            {},
            interrupted_tracker=interrupted,
            loop_executor=lambda _n, _a: (_ for _ in ()).throw(asyncio.CancelledError()),
        )
    assert len(interrupted) == 1

    err_out = await tool_shield_executor.ToolShieldExecutor.execute_tool_with_financial_shield(
        fake_harness, "1", "ping", {}, loop_executor=lambda _n, _a: (_ for _ in ()).throw(RuntimeError("ex"))
    )
    assert err_out.error_code == "EXECUTION_EXCEPTION"

    # record_tool_success_side_effects
    ts = SimpleNamespace(
        session_id="s1",
        stop_gate_context=SimpleNamespace(
            mutated_files=[],
            has_unverified_file_edits=False,
            verification_commands_run=[],
            proposed_actions=[],
            has_unregistered_trade_proposals=True,
        ),
    )
    seen: set[str] = set()
    counts: Dict[str, int] = {}
    out_adv = tool_shield_executor.ToolShieldExecutor.record_tool_success_side_effects(
        fake_harness,
        tool_scheduler.ToolCallOutcome("1", "write_file", "{bad json"),
        tool_scheduler.PlannedToolCall("1", "write_file", {"path": str(tmp_path / "a.py")}),
        ts,
        seen,
        counts,
        "sig1",
        2,
        4,
    )
    assert "ADVISORY REMINDER" in out_adv.content and ts.stop_gate_context.has_unverified_file_edits is True

    tool_shield_executor.ToolShieldExecutor.record_tool_success_side_effects(
        fake_harness,
        tool_scheduler.ToolCallOutcome("2", "terminal", '{"returncode": 0, "exit_code": 0}'),
        tool_scheduler.PlannedToolCall("2", "terminal", {"command": "pytest tests/"}),
        ts,
        seen,
        counts,
        "sig2",
        1,
        4,
    )
    assert ts.stop_gate_context.has_unverified_file_edits is False

    tool_shield_executor.ToolShieldExecutor.record_tool_success_side_effects(
        fake_harness,
        tool_scheduler.ToolCallOutcome("3", "submit_asset_analysis", '{"decision": "buy"}'),
        tool_scheduler.PlannedToolCall("3", "submit_asset_analysis", {"decision": "buy"}),
        ts,
        seen,
        counts,
        "sig3",
        1,
        4,
    )
    assert ts.stop_gate_context.has_unregistered_trade_proposals is False

    # validate_schema_and_repair
    class _SchemaExec:
        async def get_tool_schema(self, name: str) -> Dict[str, Any]:
            return {
                "function": {
                    "parameters": {"type": "object", "required": ["x"], "properties": {"x": {"type": "integer"}}}
                }
            }

    assert (
        await tool_shield_executor.ToolShieldExecutor.validate_schema_and_repair(
            fake_harness,
            tool_scheduler.PlannedToolCall("1", "t", {"x": "5"}),
            {"x": "5"},
            _SchemaExec(),
            None,
            1,
            "coding",
            set(),
            tool_scheduler.ToolCallRecovery(),
            "",
            None,
        )
    ) is None

    # Dynamic schema fallback + invalid schema error + mandatory failure
    unpersisted: set[str] = set()
    dyn_schemas = {
        "submit_asset_analysis": {
            "parameters": {
                "type": "object",
                "required": ["custom_req"],
                "properties": {"custom_req": {"type": "integer"}},
            }
        }
    }
    v_err = await tool_shield_executor.ToolShieldExecutor.validate_schema_and_repair(
        fake_harness,
        tool_scheduler.PlannedToolCall("1", "submit_asset_analysis", {"custom_req": "not_int"}),
        {"custom_req": "not_int"},
        None,
        dyn_schemas,
        1,
        "trading",
        unpersisted,
        tool_scheduler.ToolCallRecovery(),
        "",
        None,
    )
    assert v_err and v_err.error_code == "SCHEMA_VALIDATION_ERROR" and "submit_asset_analysis" in unpersisted

    # Non-mandatory failure & missing schema
    assert (
        await tool_shield_executor.ToolShieldExecutor.validate_schema_and_repair(
            fake_harness,
            tool_scheduler.PlannedToolCall("1", "other", {}),
            {},
            None,
            None,
            1,
            "coding",
            set(),
            tool_scheduler.ToolCallRecovery(),
            "",
            None,
        )
    ) is None
    v_nonmand = await tool_shield_executor.ToolShieldExecutor.validate_schema_and_repair(
        fake_harness,
        tool_scheduler.PlannedToolCall("1", "other", {}),
        {},
        None,
        {"other": {"type": "object", "required": ["req"], "properties": {"req": {"type": "string"}}}},
        1,
        "coding",
        set(),
        tool_scheduler.ToolCallRecovery(),
        "",
        None,
    )
    assert v_nonmand and v_nonmand.is_error is True

    # Extra ToolShieldExecutor branches:
    # 1) recalculate_proposal_sizing_if_needed with entry_price provided, get_latest_close_price->None, is_valid->False, integrity->False
    await tool_shield_executor.ToolShieldExecutor.recalculate_proposal_sizing_if_needed(
        fake_harness,
        SimpleNamespace(session=None, symbol="EURUSD"),
        {"decision": "buy", "symbol": "EURUSD", "entry_price": 1.0850, "stop_loss": 1.0800},
    )
    monkeypatch.setattr(
        "monika.application.bootstrap.resolve_port",
        lambda _n, _c: SimpleNamespace(get_latest_close_price=lambda **_kw: asyncio.sleep(0, result=None)),
    )
    await tool_shield_executor.ToolShieldExecutor.recalculate_proposal_sizing_if_needed(
        fake_harness,
        SimpleNamespace(session=object(), symbol="EURUSD"),
        {"decision": "buy", "symbol": "EURUSD", "stop_loss": 1.0800},
    )
    monkeypatch.setattr(
        "monika.application.bootstrap.resolve_port",
        lambda _n, _c: SimpleNamespace(get_latest_close_price=lambda **_kw: asyncio.sleep(0, result=1.0850)),
    )
    monkeypatch.setattr(
        "monika.domain.risk.position_sizing.calculate_lot_size",
        lambda **_kw: asyncio.sleep(0, result={"is_valid": False}),
    )
    await tool_shield_executor.ToolShieldExecutor.recalculate_proposal_sizing_if_needed(
        fake_harness,
        SimpleNamespace(session=object(), symbol="EURUSD"),
        {"decision": "buy", "symbol": "EURUSD", "stop_loss": 1.0800},
    )
    monkeypatch.setattr(
        "monika.domain.risk.position_sizing.calculate_lot_size",
        lambda **_kw: asyncio.sleep(0, result={"recommended_lots": 0.2, "is_valid": True}),
    )
    bad_ledger_h = SimpleNamespace(
        **{
            **fake_harness.__dict__,
            "verification_ledger": SimpleNamespace(
                record_tool_execution=lambda *_a: None,
                verify_proposal_integrity=lambda *_a, **_kw: (False, "mismatch"),
            ),
        }
    )
    await tool_shield_executor.ToolShieldExecutor.recalculate_proposal_sizing_if_needed(
        bad_ledger_h,
        SimpleNamespace(session=object(), symbol="EURUSD"),
        {"decision": "buy", "symbol": "EURUSD", "stop_loss": 1.0800},
    )

    # 2) execute_tool_with_financial_shield: non-callable/non-execute active_exec, submit_asset_analysis path, CancelledError with tracker=None
    assert (
        await tool_shield_executor.ToolShieldExecutor.execute_tool_with_financial_shield(
            fake_harness, "1", "ping", {}, loop_executor=object()
        )
    ).is_error is True
    assert (
        await tool_shield_executor.ToolShieldExecutor.execute_tool_with_financial_shield(
            fake_harness,
            "1",
            "submit_asset_analysis",
            {"decision": "wait"},
            loop_executor=lambda _n, _a: {"status": "saved"},
        )
    ).is_error is False
    with pytest.raises(asyncio.CancelledError):
        await tool_shield_executor.ToolShieldExecutor.execute_tool_with_financial_shield(
            fake_harness,
            "1",
            "ping",
            {},
            interrupted_tracker=None,
            loop_executor=lambda _n, _a: (_ for _ in ()).throw(asyncio.CancelledError()),
        )

    # 3) record_tool_success_side_effects: empty content, duplicate target path, no mutated_paths on file tool, failed verification rc
    empty_ts = SimpleNamespace(
        session_id="s2",
        stop_gate_context=SimpleNamespace(
            mutated_files=[str(tmp_path / "a.py")],
            has_unverified_file_edits=False,
            verification_commands_run=[],
            proposed_actions=[],
            has_unregistered_trade_proposals=False,
        ),
    )
    dup_path_h = SimpleNamespace(
        **{
            **fake_harness.__dict__,
            "fs_observation_gate": SimpleNamespace(record_mutation=lambda *_a, **_kw: None),
            "_extract_target_paths": lambda _n, _a: [str(tmp_path / "a.py"), str(tmp_path / "extra.py")],
        }
    )
    monkeypatch.setattr(
        tool_shield_executor,
        "record_observed_state_side_effect",
        lambda *_a, **_kw: [str(tmp_path / "a.py")],
    )
    tool_shield_executor.ToolShieldExecutor.record_tool_success_side_effects(
        dup_path_h,
        tool_scheduler.ToolCallOutcome("10", "write_file", ""),
        tool_scheduler.PlannedToolCall("10", "write_file", {"path": str(tmp_path / "a.py")}),
        empty_ts,
        set(),
        {},
        "sig_empty",
        1,
        4,
    )
    no_path_h = SimpleNamespace(**{**fake_harness.__dict__, "_extract_target_paths": lambda _n, _a: []})
    monkeypatch.setattr(tool_shield_executor, "record_observed_state_side_effect", lambda *_a, **_kw: [])
    tool_shield_executor.ToolShieldExecutor.record_tool_success_side_effects(
        no_path_h,
        tool_scheduler.ToolCallOutcome("11", "write_file", "{}"),
        tool_scheduler.PlannedToolCall("11", "write_file", {}),
        empty_ts,
        set(),
        {},
        "sig_empty2",
        1,
        4,
    )
    tool_shield_executor.ToolShieldExecutor.record_tool_success_side_effects(
        fake_harness,
        tool_scheduler.ToolCallOutcome("12", "terminal", '{"returncode": 1}'),
        tool_scheduler.PlannedToolCall("12", "terminal", {"command": "pytest tests/"}),
        empty_ts,
        set(),
        {},
        "sig_fail_rc",
        1,
        4,
    )

    # 4) validate_schema_and_repair: sync get_tool_schema, input_schema key, ImportError jsonschema fallback, deep_repair -> True
    sync_exec = SimpleNamespace(
        get_tool_schema=lambda _n: {
            "input_schema": {"type": "object", "required": ["x"], "properties": {"x": {"type": "string"}}}
        }
    )
    assert (
        await tool_shield_executor.ToolShieldExecutor.validate_schema_and_repair(
            fake_harness,
            tool_scheduler.PlannedToolCall("s1", "sync_tool", {"x": "ok"}),
            {"x": "ok"},
            sync_exec,
            None,
            1,
            "coding",
            set(),
            tool_scheduler.ToolCallRecovery(),
            "",
            None,
        )
    ) is None
    # Non-strict deep repair succeeds (missing symbol repaired by deep_repair, NOT coerce)
    repair_exec = SimpleNamespace(
        get_tool_schema=lambda _n: {
            "type": "object",
            "required": ["symbol"],
            "properties": {"symbol": {"type": "string"}},
        }
    )
    assert (
        await tool_shield_executor.ToolShieldExecutor.validate_schema_and_repair(
            fake_harness,
            tool_scheduler.PlannedToolCall("s2", "submit_asset_analysis", {}),
            {},
            repair_exec,
            None,
            1,
            "trading",
            set(),
            tool_scheduler.ToolCallRecovery(),
            "Buy XAUUSD setup",
            None,
        )
    ) is None
    # jsonschema ImportError fallback (both missing & satisfied & non-list required)
    import sys

    monkeypatch.setitem(sys.modules, "jsonschema", None)
    monkeypatch.setattr(tool_shield_executor, "deep_repair_tool_arguments", lambda *_a, **_kw: False)
    assert (
        await tool_shield_executor.ToolShieldExecutor.validate_schema_and_repair(
            fake_harness,
            tool_scheduler.PlannedToolCall("s3", "sync_tool", {"x": "ok"}),
            {"x": "ok"},
            sync_exec,
            None,
            1,
            "coding",
            set(),
            tool_scheduler.ToolCallRecovery(),
            "",
            None,
        )
    ) is None
    nonlist_req_exec = SimpleNamespace(
        get_tool_schema=lambda _n: {"input_schema": {"type": "object", "required": "bad"}}
    )
    assert (
        await tool_shield_executor.ToolShieldExecutor.validate_schema_and_repair(
            fake_harness,
            tool_scheduler.PlannedToolCall("s3b", "sync_tool", {}),
            {},
            nonlist_req_exec,
            None,
            1,
            "coding",
            set(),
            tool_scheduler.ToolCallRecovery(),
            "",
            None,
        )
    ) is None
    imp_err = await tool_shield_executor.ToolShieldExecutor.validate_schema_and_repair(
        fake_harness,
        tool_scheduler.PlannedToolCall("s4", "sync_tool", {}),
        {},
        sync_exec,
        None,
        1,
        "coding",
        set(),
        tool_scheduler.ToolCallRecovery(),
        "",
        None,
    )
    assert imp_err and imp_err.error_code == "SCHEMA_VALIDATION_ERROR"
    monkeypatch.undo()

    from monika.application.agent.harness import tool_safety_policy as _tsp

    assert _tsp.ToolSafetyPolicy.classify_action_type(
        "write_file", {}, domain_profile="trading", guard_context={}, require_approval=False
    ) == (None, None)

    # ToolOutcomeProcessor
    events: List[tuple[str, Any]] = []
    surface = SimpleNamespace(append_event=lambda **kw: events.append((kw["event_type"], kw)))
    active_tools: List[Dict[str, Any]] = []
    active_names: set[str] = set()
    dyn_map: Dict[str, Dict[str, Any]] = {}
    lru: deque[str] = deque(["ping"])
    called: set[str] = set()
    unpersisted2 = {"submit_asset_analysis"}

    monkeypatch.setattr(
        tool_outcome_processor.PromptInjectionScanner,
        "sanitize_or_block",
        staticmethod(lambda txt, source="": txt),
    )
    outcomes = [
        tool_scheduler.ToolCallOutcome("1", "ping", "ok", media_blocks=[{"type": "image", "source": {"data": "A"}}]),
        tool_scheduler.ToolCallOutcome("2", "submit_asset_analysis", '{"status": "saved"}'),
        tool_scheduler.ToolCallOutcome(
            "3",
            "load_tool_category",
            json.dumps({"category": "market", "schemas": [{"name": "new_t"}, "bad"]}),
        ),
        tool_scheduler.ToolCallOutcome("4", "load_tool_category", "{bad json"),
        tool_scheduler.ToolCallOutcome("5", "web_search", "search text"),
        tool_scheduler.ToolCallOutcome("6", "err_tool", "err", is_error=True),
    ]
    made, esc = tool_outcome_processor.ToolOutcomeProcessor.process_and_append_tool_outcomes(
        fake_harness,
        outcomes=outcomes,
        active_surface=surface,
        active_tools=active_tools,
        active_tool_name_set=active_names,
        dynamic_tool_schemas=dyn_map,
        dynamic_promoted_lru=lru,
        called_tools=called,
        unpersisted_validation_failures=unpersisted2,
        mandatory_tool="submit_asset_analysis",
        turns=1,
        call_args_by_id={},
        max_tool_result_chars=1000,
        tool_calls_made=0,
        escalation_steps=0,
    )
    assert made == 6 and esc == 1 and "new_t" in dyn_map

    # Scanner exception path
    monkeypatch.setattr(
        tool_outcome_processor.PromptInjectionScanner,
        "sanitize_or_block",
        staticmethod(lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("scan err"))),
    )
    tool_outcome_processor.ToolOutcomeProcessor.process_and_append_tool_outcomes(
        fake_harness,
        outcomes=[tool_scheduler.ToolCallOutcome("7", "web_search", "unsafe")],
        active_surface=surface,
        active_tools=active_tools,
        active_tool_name_set=active_names,
        dynamic_tool_schemas=dyn_map,
        dynamic_promoted_lru=lru,
        called_tools=called,
        unpersisted_validation_failures=unpersisted2,
        mandatory_tool=None,
        turns=1,
        call_args_by_id={},
        max_tool_result_chars=1000,
        tool_calls_made=0,
        escalation_steps=0,
    )
    assert any("quarantined" in str(e[1]["message"]["content"]) for e in events)

    # synthesize_recovery_results
    rec_top = tool_scheduler.ToolCallRecovery()
    rec_top.register_assistant_tool_calls([tool_scheduler.PlannedToolCall("c9", "t9", {})])
    tool_outcome_processor.ToolOutcomeProcessor.synthesize_recovery_results(surface, rec_top, aborted=True)

    # evaluate_stall_and_completion
    ctx = SimpleNamespace(
        stall_reminders_sent=0,
        active_surface=surface,
        base_max_turns=5,
        turns=2,
        total_steps=2,
        effective_max_turns=5,
        elastic_max_turns_ceiling=8,
        max_total_steps=10,
        unpersisted_validation_failures=set(),
        turn_state=SimpleNamespace(stop_gate_context=SimpleNamespace(has_unverified_file_edits=False)),
        dedup_refunds_used=0,
        prefetch_tools={"get_tick"},
        final_text="done",
        slop_retry_done=False,
        stage_name="trading",
    )
    # Normal return None
    assert (
        tool_outcome_processor.ToolOutcomeProcessor.evaluate_stall_and_completion(
            fake_harness, ctx, [tool_scheduler.ToolCallOutcome("1", "get_tick", "ok")], None
        )
        is None
    )

    # should_abort
    fake_harness.stall_guard = SimpleNamespace(check_stall=lambda: (False, True, "aborted"))
    assert (
        tool_outcome_processor.ToolOutcomeProcessor.evaluate_stall_and_completion(fake_harness, ctx, [], None)[0]
        == "break"
    )

    # is_stalled reminder < 3 and >= 3
    fake_harness.stall_guard = SimpleNamespace(check_stall=lambda: (True, False, "stalled"))
    tool_outcome_processor.ToolOutcomeProcessor.evaluate_stall_and_completion(fake_harness, ctx, [], None)
    assert ctx.stall_reminders_sent == 1
    ctx.stall_reminders_sent = 3
    assert (
        tool_outcome_processor.ToolOutcomeProcessor.evaluate_stall_and_completion(fake_harness, ctx, [], None)[0]
        == "break"
    )

    # mandatory tool persisted: follow_up_queue, todo_audit, slop_retry, clean break
    fake_harness.stall_guard = SimpleNamespace(check_stall=lambda: (False, False, None))
    mand_out = [tool_scheduler.ToolCallOutcome("1", "submit_asset_analysis", '{"status": "saved"}')]

    fake_harness._follow_up_queue = ["next"]
    ctx.turns = 1
    ctx.effective_max_turns = 5
    assert (
        tool_outcome_processor.ToolOutcomeProcessor.evaluate_stall_and_completion(
            fake_harness, ctx, mand_out, "submit_asset_analysis"
        )[0]
        == "continue"
    )
    ctx.turns = 5
    ctx.effective_max_turns = 5
    assert (
        tool_outcome_processor.ToolOutcomeProcessor.evaluate_stall_and_completion(
            fake_harness, ctx, mand_out, "submit_asset_analysis"
        )[0]
        == "continue"
    )
    assert ctx.effective_max_turns == 6

    # Cover empty/non-list schemas & already-registered schema & non-dict payload in handle_dynamic_tool_load
    tool_outcome_processor.ToolOutcomeProcessor.handle_dynamic_tool_load(
        fake_harness,
        tool_scheduler.ToolCallOutcome("d1", "load_tool_category", json.dumps({"schemas": "not-list"})),
        surface,
        active_tools,
        active_names,
        dyn_map,
        lru,
    )
    active_names.add("already_t")
    tool_outcome_processor.ToolOutcomeProcessor.handle_dynamic_tool_load(
        fake_harness,
        tool_scheduler.ToolCallOutcome(
            "d2", "load_tool_category", json.dumps({"schemas": [{"not_name": 1}, {"name": "already_t"}]})
        ),
        surface,
        active_tools,
        active_names,
        dyn_map,
        lru,
    )

    fake_harness._follow_up_queue = []
    fake_harness.todo_state = SimpleNamespace(has_items=lambda: True, audit_completion=lambda: (False, "todo left"))
    ctx.turns = 2
    assert (
        tool_outcome_processor.ToolOutcomeProcessor.evaluate_stall_and_completion(
            fake_harness, ctx, mand_out, "submit_asset_analysis"
        )[0]
        == "continue"
    )
    ctx.turns = ctx.effective_max_turns
    assert tool_outcome_processor.ToolOutcomeProcessor.evaluate_stall_and_completion(
        fake_harness, ctx, mand_out, "submit_asset_analysis"
    ) == ("break", None, "completed", True)

    fake_harness.todo_state = None
    fake_harness._evaluate_anti_slop_retry = lambda **_kw: (True, "retry", True)
    assert (
        tool_outcome_processor.ToolOutcomeProcessor.evaluate_stall_and_completion(
            fake_harness, ctx, mand_out, "submit_asset_analysis"
        )[0]
        == "continue"
    )

    fake_harness._evaluate_anti_slop_retry = lambda **_kw: (False, "clean", True)
    res_clean = tool_outcome_processor.ToolOutcomeProcessor.evaluate_stall_and_completion(
        fake_harness, ctx, mand_out, "submit_asset_analysis"
    )
    assert res_clean == ("break", None, "completed", True)
