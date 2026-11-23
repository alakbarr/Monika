# ==============================================================================
# File: tests/analysis/harness/test_tool_batch_and_repair.py
# ==============================================================================

import pytest
from monika.application.agent.harness.tool_batch_planner import ToolBatchPlanner
from monika.core.config.risk_defaults import DEFAULT_MAX_CONFLUENCE_SCORE
from monika.application.agent.harness.tool_repair import (
    repair_tool_name,
    repair_tool_arguments,
    coerce_tool_arguments,
    deep_repair_tool_arguments,
)


def test_tool_name_auto_repair():
    """Verify repair of hallucinated, namespaced, and prefixed tool names."""
    assert repair_tool_name("run_shell") == "terminal"
    assert repair_tool_name("tools.get_price_data") == "get_price_data"
    assert repair_tool_name("functions.get_bond_yield_spreads()") == "get_bond_yield_spreads"
    assert repair_tool_name("submit_submit_asset_analysis") == "submit_asset_analysis"
    assert repair_tool_name("fetch_price") == "get_price_data"
    assert repair_tool_name("calculate_size") == "calculate_position_size"
    assert repair_tool_name("market_snapshot") == "get_verified_market_snapshot"


def test_tool_arguments_auto_repair():
    """Verify repair of broken JSON, trailing commas, and python booleans."""
    # Valid dict
    assert repair_tool_arguments({"symbol": "EURUSD"}) == {"symbol": "EURUSD"}

    # Trailing commas
    bad_json = '{"symbol": "EURUSD", "timeframe": "H1",}'
    repaired = repair_tool_arguments(bad_json)
    assert repaired == {"symbol": "EURUSD", "timeframe": "H1"}

    # Python booleans & None
    py_json = '{"symbol": "XAUUSD", "is_prime": True, "filter": None}'
    repaired_py = repair_tool_arguments(py_json)
    assert repaired_py == {"symbol": "XAUUSD", "is_prime": True, "filter": None}


def test_tool_batch_segmented_planning():
    """Verify planning splits parallel tools and barriers into alternating segments."""
    planner = ToolBatchPlanner()

    tool_calls = [
        {"name": "get_price_data", "input": {"symbol": "EURUSD"}},
        {"name": "get_technical_analysis", "input": {"symbol": "EURUSD"}},
        {"name": "submit_asset_analysis", "input": {"symbol": "EURUSD", "decision": "buy"}},
        {"name": "get_news_items", "input": {"symbol": "EURUSD"}},
        {"name": "get_bond_yield_spreads", "input": {}},
    ]

    segments = planner.plan_segments(tool_calls)
    assert len(segments) == 3

    # Segment 1: Parallel (get_price_data, get_technical_analysis)
    assert segments[0][0] == "parallel"
    assert len(segments[0][1]) == 2

    # Segment 2: Sequential Barrier (submit_asset_analysis)
    assert segments[1][0] == "sequential"
    assert len(segments[1][1]) == 1
    assert segments[1][1][0]["name"] == "submit_asset_analysis"

    # Segment 3: Parallel (get_news_items, get_bond_yield_spreads)
    assert segments[2][0] == "parallel"
    assert len(segments[2][1]) == 2


def test_coerce_tool_arguments():
    """Verify coercion of stringified numbers, booleans, and floats to match JSON schema types."""
    schema = {
        "type": "object",
        "properties": {
            "symbol": {"type": "string"},
            "timeframe": {"type": "string"},
            "limit": {"type": "integer"},
            "threshold": {"type": "number"},
            "as_csv": {"type": "boolean"},
        },
    }

    # Test '20' string -> 20 integer (exact BTCUSD issue)
    args = {"symbol": "BTCUSD", "timeframe": "M15", "limit": "20", "threshold": "1.234", "as_csv": "true"}
    coerced = coerce_tool_arguments(args, schema)
    assert coerced["limit"] == 20
    assert isinstance(coerced["limit"], int)
    assert coerced["threshold"] == 1.234
    assert isinstance(coerced["threshold"], float)
    assert coerced["as_csv"] is True

    # Test float with .0 -> integer
    args2 = {"limit": 50.0, "as_csv": "false"}
    coerced2 = coerce_tool_arguments(args2, schema)
    assert coerced2["limit"] == 50
    assert isinstance(coerced2["limit"], int)
    assert coerced2["as_csv"] is False

    # Test invalid string stays un-coerced for jsonschema to report
    args3 = {"limit": "not_an_int"}
    coerced3 = coerce_tool_arguments(args3, schema)
    assert coerced3["limit"] == "not_an_int"


def test_coerce_xml_parameter_to_object():
    """Verify XML parameter tag string is parsed into an object for object-type fields."""
    schema = {
        "type": "object",
        "properties": {
            "symbol": {"type": "string"},
            "reevaluation_trigger": {"type": ["object", "null"]},
        },
    }
    raw_xml = '<parameter name="type">\nprice_level</parameter>'
    args = {"symbol": "AUDUSD", "reevaluation_trigger": raw_xml}
    coerced = coerce_tool_arguments(args, schema)
    assert isinstance(coerced["reevaluation_trigger"], dict)
    assert coerced["reevaluation_trigger"]["type"] == "price_level"


def test_coerce_string_to_array():
    """Verify string is coerced into an array of strings for array-type fields."""
    schema = {
        "type": "object",
        "properties": {
            "key_news_events_considered": {"type": ["array", "null"], "items": {"type": "string"}},
        },
    }
    args = {"key_news_events_considered": "No major news in last 6 hours. Economic calendar clear for AUD/USD."}
    coerced = coerce_tool_arguments(args, schema)
    assert isinstance(coerced["key_news_events_considered"], list)
    assert coerced["key_news_events_considered"] == [
        "No major news in last 6 hours. Economic calendar clear for AUD/USD."
    ]


def test_coerce_missing_timeframe_default():
    """Verify missing required timeframe is auto-injected with default H1."""
    schema = {
        "type": "object",
        "properties": {
            "symbol": {"type": "string"},
            "timeframe": {"type": "string", "enum": ["M15", "H1", "H4", "D1"], "default": "H1"},
        },
        "required": ["symbol", "timeframe"],
    }
    args = {"symbol": "XBRUSD"}
    coerced = coerce_tool_arguments(args, schema)
    assert coerced["timeframe"] == "H1"


def test_coerce_timeframe_m15_to_h1():
    """Verify M15 timeframe is coerced to H1 when tool only supports ['H1', 'H4', 'D1']."""
    schema = {
        "type": "object",
        "properties": {
            "symbol": {"type": "string"},
            "timeframe": {"type": "string", "enum": ["H1", "H4", "D1"]},
        },
        "required": ["symbol", "timeframe"],
    }
    args = {"symbol": "BTCUSD", "timeframe": "M15"}
    coerced = coerce_tool_arguments(args, schema)
    assert coerced["timeframe"] == "H1"


def test_xml_parameter_repair_mimo_format():
    """Verify repair of MiMo v2.6 Pro <parameter=key>value</parameter> format."""
    xml_str = (
        "<parameter=macro_narrative>US inflation cooling steadily.</parameter>\n"
        '<parameter=checklist>{"bias_vs_narrative_match": true, "contradiction_existed": false}</parameter>\n'
        "<parameter=confidence>0.85</parameter>\n"
        "<parameter=risk_sentiment>risk-on</parameter>"
    )
    repaired = repair_tool_arguments(xml_str)
    assert repaired["macro_narrative"] == "US inflation cooling steadily."
    assert isinstance(repaired["checklist"], dict)
    assert repaired["checklist"]["bias_vs_narrative_match"] is True
    assert repaired["confidence"] == 0.85
    assert repaired["risk_sentiment"] == "risk-on"


def test_xml_arg_tag_repair():
    """Verify repair of <arg name="key">value</arg> format."""
    xml_str = '<arg name="symbol">EURUSD</arg><arg name="timeframe">H4</arg>'
    repaired = repair_tool_arguments(xml_str)
    assert repaired["symbol"] == "EURUSD"
    assert repaired["timeframe"] == "H4"


def test_coerce_tool_arguments_scores_clamping():
    """Verify confluence_score (0-20 SSoT) and priced_in_score (1-10) are clamped appropriately."""
    schema = {
        "type": "object",
        "properties": {
            "confluence_score": {"type": "integer"},
            "priced_in_score": {"type": "integer"},
        },
    }
    args = {"confluence_score": 16, "priced_in_score": 15}
    coerced = coerce_tool_arguments(args, schema)
    assert coerced["confluence_score"] == 16
    assert coerced["priced_in_score"] == 10

    args_high = {"confluence_score": DEFAULT_MAX_CONFLUENCE_SCORE + 5, "priced_in_score": 12}
    coerced_high = coerce_tool_arguments(args_high, schema)
    assert coerced_high["confluence_score"] == DEFAULT_MAX_CONFLUENCE_SCORE
    assert coerced_high["priced_in_score"] == 10

    args_low = {"confluence_score": -2, "priced_in_score": 0}
    coerced_low = coerce_tool_arguments(args_low, schema)
    assert coerced_low["confluence_score"] == 0
    assert coerced_low["priced_in_score"] == 1


def test_coerce_tool_arguments_object_resilience():
    """Verify specialist_adjudication and priced_in_override_justification resilience."""
    schema = {
        "type": "object",
        "properties": {
            "specialist_adjudication": {"type": "object"},
            "priced_in_override_justification": {"type": "object"},
        },
    }

    # Non-conflict string coerces to None
    args1 = {"specialist_adjudication": "no conflict"}
    coerce_tool_arguments(args1, schema)
    assert args1["specialist_adjudication"] is None

    # Empty dict or not applicable flags coerce to None
    args2 = {"priced_in_override_justification": {"not_applicable": True}}
    coerce_tool_arguments(args2, schema)
    assert args2["priced_in_override_justification"] is None

    # All-null dict coerces to None
    args3 = {
        "priced_in_override_justification": {
            "override_reason": None,
            "why_stage1_wrong": None,
            "post_event_evidence": None,
        }
    }
    coerce_tool_arguments(args3, schema)
    assert args3["priced_in_override_justification"] is None


def test_deep_repair_tool_arguments_enhanced_recovery():
    """Verify deep repair handles missing override_reason, conflict_detected, symbol, and bounds."""
    schema = {
        "type": "object",
        "properties": {
            "symbol": {"type": "string"},
            "confluence_score": {"type": "integer"},
            "priced_in_override_justification": {"type": ["object", "null"]},
            "specialist_adjudication": {"type": ["object", "null"]},
        },
    }

    # Bounds violation
    args_bounds = {"confluence_score": 16}
    assert deep_repair_tool_arguments(
        "submit_asset_analysis", args_bounds, schema, "'16' is greater than the maximum of 14"
    )
    assert args_bounds["confluence_score"] == 14

    # Missing override_reason in child object -> set override to None
    args_override = {"priced_in_override_justification": {}}
    assert deep_repair_tool_arguments(
        "submit_asset_analysis", args_override, schema, "'override_reason' is a required property"
    )
    assert args_override["priced_in_override_justification"] is None

    # Missing conflict_detected in child object -> set adjudication to None
    args_conflict = {"specialist_adjudication": {}}
    assert deep_repair_tool_arguments(
        "submit_asset_analysis", args_conflict, schema, "'conflict_detected' is a required property"
    )
    assert args_conflict["specialist_adjudication"] is None

    # Missing symbol recovered from assistant text
    args_sym = {}
    assert deep_repair_tool_arguments(
        "submit_asset_analysis",
        args_sym,
        schema,
        "'symbol' is a required property",
        assistant_text="Based on current momentum, we recommend waiting on EURUSD until session opens.",
    )
    assert args_sym["symbol"] == "EURUSD"


def test_coerce_tool_arguments_default_symbol_injection():
    """Verify missing required symbol is auto-injected from default_symbol."""
    schema = {
        "type": "object",
        "properties": {
            "symbol": {"type": "string"},
            "decision": {"type": "string"},
        },
        "required": ["symbol", "decision"],
    }
    args = {"decision": "wait"}
    coerced = coerce_tool_arguments(args, schema, default_symbol="XBRUSD")
    assert coerced["symbol"] == "XBRUSD"


def test_deep_repair_tool_arguments_default_symbol_empty_assistant_text():
    """Verify deep repair injects default_symbol when assistant_text is empty."""
    schema = {
        "type": "object",
        "properties": {
            "symbol": {"type": "string"},
            "decision": {"type": "string"},
        },
        "required": ["symbol", "decision"],
    }
    args = {"decision": "wait"}
    healed = deep_repair_tool_arguments(
        "submit_asset_analysis",
        args,
        schema,
        "'symbol' is a required property",
        assistant_text="",
        default_symbol="XBRUSD",
    )
    assert healed is True
    assert args["symbol"] == "XBRUSD"
