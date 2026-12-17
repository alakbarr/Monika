# ==============================================================================
# File: application/agent/harness/tool_repair.py
# ==============================================================================

"""Tool name repair, argument JSON/XML recovery, canonical hashing, and diagnostic feedback."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Any, Dict, Optional

from monika.application.agent.harness.tool_argument_coercion import (
    _clamp_integer_score_field,
    coerce_tool_arguments,
)
from monika.application.agent.harness.tool_deep_repair import deep_repair_tool_arguments

logger = logging.getLogger("TradingAgent.ToolRepair")

TOOL_NAME_ALIASES: Dict[str, str] = {
    "run_shell": "terminal",
    "search": "web_search",
    "search_web": "web_search",
    "google_search": "web_search",
    "academic_search": "search_academic",
    "arxiv_search": "search_academic",
    "fetch_url": "read_url",
    "url_reader": "read_url",
    "fetch_price": "get_price_data",
    "get_prices": "get_price_data",
    "price_data": "get_price_data",
    "technical_analysis": "get_technical_analysis",
    "get_ta": "get_technical_analysis",
    "get_technical_indicator": "get_technical_indicators",
    "calculate_size": "calculate_position_size",
    "position_size": "calculate_position_size",
    "get_quote": "get_market_quote",
    "market_quote": "get_market_quote",
    "fetch_quote": "get_market_quote",
    "quote": "get_market_quote",
    "submit_analysis": "submit_asset_analysis",
    "submit_asset": "submit_asset_analysis",
    "submit_trade_analysis": "submit_asset_analysis",
    "submit_asset_analysis_schema": "submit_asset_analysis",
    "submit_brief": "submit_fundamental_brief",
    "submit_fundamental": "submit_fundamental_brief",
    "submit_fundamental_analysis": "submit_fundamental_brief",
    "submit_fundamental_brief_schema": "submit_fundamental_brief",
    "market_snapshot": "get_verified_market_snapshot",
    "verified_snapshot": "get_verified_market_snapshot",
    "ground_truth_snapshot": "get_verified_market_snapshot",
    "comprehensive_brief": "get_comprehensive_asset_brief",
    "comprehensive_asset_brief": "get_comprehensive_asset_brief",
    "asset_brief": "get_comprehensive_asset_brief",
    "get_calendar": "get_economic_calendar",
    "get_economic_calendars": "get_economic_calendar",
    "get_treasury_yield": "get_treasury_yields",
    "get_interest_rate": "get_interest_rates",
    "get_market_sessions": "get_market_session",
    "surprise_summary": "get_surprise_summary",
    "economic_surprise_summary": "get_surprise_summary",
    "get_economic_surprise_summary": "get_surprise_summary",
    "get_precomputed_cot_signal": "get_precomputed_cot_signals",
    "get_cot_signals": "get_precomputed_cot_signals",
    "cot_signals": "get_precomputed_cot_signals",
    "precomputed_cot": "get_precomputed_cot_signals",
    "get_positions": "get_open_positions",
    "get_open_position": "get_open_positions",
    "write_scratchpad": "update_scratchpad",
    "read_scratchpad": "read_scratchpad",
    "get_news_item": "get_news_items",
    "get_news": "get_news_digest",
    "save_intelligence": "save_market_intelligence",
    "save_intel": "save_market_intelligence",
    "list_intelligence": "list_active_intelligence",
    "list_intel": "list_active_intelligence",
    "archive_intel": "archive_market_intelligence",
    "analytical_query": "run_analytical_query",
    "query_analytics": "run_analytical_query",
    "get_inducement": "get_inducements",
    "inducements": "get_inducements",
    "get_breaker_block": "get_breaker_blocks",
    "breaker_blocks": "get_breaker_blocks",
    "get_equal_highs": "get_equal_highs_lows",
    "get_equal_lows": "get_equal_highs_lows",
    "equal_highs_lows": "get_equal_highs_lows",
    "judas_swing": "get_judas_swing",
    "wick_fvg": "get_wick_to_wick_fvg",
    "wick_to_wick_fvg": "get_wick_to_wick_fvg",
}


def repair_tool_name(raw_name: str) -> str:
    """Auto-repair hallucinated, aliased, or namespaced tool names."""
    if not raw_name or not isinstance(raw_name, str):
        return ""

    clean = raw_name.strip().strip("\"'` ")
    if clean.endswith("()"):
        clean = clean[:-2].strip()

    for ns in ("tools.", "functions.", "tool.", "fn.", "default.", "modules."):
        if clean.startswith(ns):
            clean = clean[len(ns) :].strip()

    for pfx in ("submit_", "get_", "load_", "calculate_"):
        double_pfx = pfx + pfx
        while clean.startswith(double_pfx):
            clean = clean[len(pfx) :]

    if clean in TOOL_NAME_ALIASES:
        repaired = TOOL_NAME_ALIASES[clean]
        logger.info(f"Auto-repaired tool name: '{raw_name}' -> '{repaired}'")
        return repaired

    try:
        from monika.application.analysis.tools.registry import default_tool_registry

        canonical = default_tool_registry.resolve_name(clean)
        if canonical != clean:
            logger.info(f"Registry resolved tool alias: '{clean}' -> '{canonical}'")
            return canonical
    except Exception as exc:
        logger.debug("Tool alias registry repair lookup skipped for %r: %s", clean, exc)

    return clean


def _parse_xml_parameters(text: str) -> Optional[Dict[str, Any]]:
    """Parse XML parameter tags into a dictionary."""
    if not isinstance(text, str):
        return None
    lower_text = text.lower()
    if "<parameter" not in lower_text and "<arg" not in lower_text:
        return None

    pattern = re.compile(
        r'<(?:parameter|arg)(?:\s+name=["\']?([^"\'\s>]+)["\']?|=\s*["\']?([^"\'\s>]+)["\']?)\s*>(.*?)(?:</(?:parameter|arg)>|(?=<(?:parameter|arg))|$)',
        re.DOTALL | re.IGNORECASE,
    )
    matches = pattern.findall(text)
    if not matches:
        return None
    res: Dict[str, Any] = {}
    for k1, k2, val in matches:
        key = (k1 or k2).strip()
        v_str = val.strip()
        try:
            res[key] = json.loads(v_str)
        except Exception:
            if v_str.lower() == "true":
                res[key] = True
            elif v_str.lower() == "false":
                res[key] = False
            elif v_str.lower() in ("null", "none"):
                res[key] = None
            else:
                res[key] = v_str
    return res


def _apply_xml_nested_values(parsed: Dict[str, Any]) -> Dict[str, Any]:
    for k, v in list(parsed.items()):
        if isinstance(v, str) and ("<parameter" in v.lower() or "<arg" in v.lower()):
            xml_p = _parse_xml_parameters(v)
            if xml_p:
                parsed[k] = xml_p
    return parsed


def repair_tool_arguments(args: Any) -> Dict[str, Any]:
    """Repair corrupted JSON arguments (trailing commas, python constants, single quotes, XML tags)."""
    if isinstance(args, dict):
        return _apply_xml_nested_values(dict(args))

    if not args:
        return {}

    if not isinstance(args, str):
        try:
            return dict(args)
        except Exception:
            return {}

    args_str = args.strip()
    if not args_str:
        return {}

    if "```" in args_str:
        fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", args_str, re.IGNORECASE)
        if fence_match:
            args_str = fence_match.group(1).strip()

    xml_dict = _parse_xml_parameters(args_str)
    if xml_dict:
        return xml_dict

    if not args_str.startswith("{") and "{" in args_str and "}" in args_str:
        fb = args_str.find("{")
        lb = args_str.rfind("}")
        if fb != -1 and lb != -1 and lb > fb:
            args_str = args_str[fb : lb + 1]

    try:
        parsed = json.loads(args_str)
        return _apply_xml_nested_values(parsed) if isinstance(parsed, dict) else parsed
    except json.JSONDecodeError as exc:
        logger.debug("JSON tool argument direct parse failed; trying repair: %s", exc)

    cleaned = re.sub(r",\s*([}\]])", r"\1", args_str)
    cleaned = re.sub(r"\bNone\b", "null", cleaned)
    cleaned = re.sub(r"\bTrue\b", "true", cleaned)
    cleaned = re.sub(r"\bFalse\b", "false", cleaned)
    cleaned = re.sub(r"(?<=[{,\s])'([a-zA-Z0-9_]+)'\s*:", r'"\1":', cleaned)
    if "'" in cleaned and '"' not in cleaned:
        cleaned = cleaned.replace("'", '"')

    try:
        parsed = json.loads(cleaned)
        return _apply_xml_nested_values(parsed) if isinstance(parsed, dict) else parsed
    except json.JSONDecodeError:
        logger.warning(f"Failed to auto-repair JSON tool arguments: '{args_str[:120]}'")
        return {}


def canonicalize_tool_arguments(value: Any) -> Any:
    """Recursively sort dictionary keys and collections for deterministic loop signatures."""
    if isinstance(value, dict):
        return {str(k): canonicalize_tool_arguments(v) for k, v in sorted(value.items(), key=lambda item: str(item[0]))}
    if isinstance(value, list):
        return [canonicalize_tool_arguments(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return sorted([canonicalize_tool_arguments(item) for item in value], key=str)
    return value


def compute_canonical_tool_signature(tool_name: str, tool_args: Any) -> str:
    """Compute a deterministic MD5 signature for tool name and normalized arguments."""
    clean_name = str(tool_name or "").strip().lower()
    parsed_args = tool_args

    if isinstance(tool_args, str):
        trimmed = tool_args.strip()
        if (trimmed.startswith("{") and trimmed.endswith("}")) or (trimmed.startswith("[") and trimmed.endswith("]")):
            try:
                parsed_args = json.loads(trimmed)
            except Exception:
                parsed_args = trimmed

    canonical = canonicalize_tool_arguments(parsed_args)
    try:
        serialized = json.dumps(canonical, sort_keys=True, separators=(",", ":"), default=str)
    except Exception:
        serialized = str(canonical)

    digest = hashlib.md5(serialized.encode("utf-8")).hexdigest()
    return f"{clean_name}:{digest}"


def _sample_value_for_prop(key: str, prop_spec: Dict[str, Any]) -> Any:
    """Return a minimal valid placeholder value conforming to a JSON Schema property spec."""
    enum_vals = prop_spec.get("enum")
    if isinstance(enum_vals, list) and enum_vals:
        return enum_vals[0]
    p_type = prop_spec.get("type")
    if isinstance(p_type, list) and p_type:
        non_null = [t for t in p_type if t != "null"]
        p_type = non_null[0] if non_null else p_type[0]
    if p_type in ("integer", "number"):
        min_val = prop_spec.get("minimum")
        max_val = prop_spec.get("maximum")
        if isinstance(min_val, (int, float)) and isinstance(max_val, (int, float)):
            mid = (min_val + max_val) / 2
            return int(mid) if p_type == "integer" else round(float(mid), 4)
        if isinstance(min_val, (int, float)):
            return int(min_val) if p_type == "integer" else float(min_val)
        return 1 if p_type == "integer" else 1.0
    if p_type == "boolean":
        return True
    if p_type == "array":
        items_spec = prop_spec.get("items")
        if isinstance(items_spec, dict):
            return [_sample_value_for_prop(f"{key}_item", items_spec)]
        return []
    if p_type == "object":
        return {}
    min_len = prop_spec.get("minLength")
    sample = f"<{key}>"
    if isinstance(min_len, int) and min_len > len(sample):
        sample = sample + ("_" * (min_len - len(sample)))
    return sample


def build_diagnostic_error_feedback(
    tool_name: str,
    tool_args: Optional[Dict[str, Any]],
    error_msg: str,
    schema: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Build structured diagnostic feedback so models can self-correct in one retry turn."""
    actual = dict(tool_args) if isinstance(tool_args, dict) else {}
    schema_dict = schema if isinstance(schema, dict) else {}
    raw_props = schema_dict.get("properties")
    props: Dict[str, Any] = raw_props if isinstance(raw_props, dict) else {}
    required = [str(k) for k in (schema_dict.get("required") or []) if isinstance(k, str)]

    failed_fields: list[str] = []
    invalid_values: Dict[str, Any] = {}
    expected_constraints: Dict[str, str] = {}

    for req_key in required:
        if req_key not in actual or actual.get(req_key) is None:
            if req_key not in failed_fields:
                failed_fields.append(req_key)

    type_map = {
        "string": str,
        "integer": int,
        "number": (int, float),
        "boolean": bool,
        "array": list,
        "object": dict,
    }
    err_lower = str(error_msg or "").lower()
    for key, prop_spec in props.items():
        if not isinstance(prop_spec, dict):
            continue
        p_type = prop_spec.get("type")
        enum_vals = prop_spec.get("enum")
        min_val = prop_spec.get("minimum")
        max_val = prop_spec.get("maximum")
        min_len = prop_spec.get("minLength")

        constraint_parts: list[str] = []
        if p_type:
            constraint_parts.append(f"type={p_type}")
        if isinstance(enum_vals, list) and enum_vals:
            constraint_parts.append(f"enum={enum_vals}")
        if min_val is not None or max_val is not None:
            constraint_parts.append(f"range=[{min_val}, {max_val}]")
        if min_len is not None:
            constraint_parts.append(f"minLength={min_len}")
        constraint_str = ", ".join(constraint_parts) if constraint_parts else "valid JSON value"

        is_failing = False
        if key in actual:
            val = actual[key]
            if isinstance(p_type, str) and p_type in type_map:
                if p_type in ("integer", "number") and isinstance(val, bool):
                    is_failing = True
                elif not isinstance(val, type_map[p_type]):
                    is_failing = True
            if isinstance(enum_vals, list) and enum_vals and val not in enum_vals:
                is_failing = True
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                if isinstance(min_val, (int, float)) and val < min_val:
                    is_failing = True
                if isinstance(max_val, (int, float)) and val > max_val:
                    is_failing = True
            if isinstance(val, str) and isinstance(min_len, int) and len(val) < min_len:
                is_failing = True
        elif f"'{key.lower()}'" in err_lower or f'"{key.lower()}"' in err_lower:
            is_failing = True

        if is_failing:
            if key not in failed_fields:
                failed_fields.append(key)
            if key in actual:
                invalid_values[key] = actual[key]
            expected_constraints[key] = constraint_str
        elif key in failed_fields:
            expected_constraints[key] = constraint_str

    minimal_valid_example: Dict[str, Any] = {}
    for key in required:
        spec = props.get(key, {}) if isinstance(props.get(key), dict) else {}
        if key in actual and key not in invalid_values and actual[key] is not None:
            minimal_valid_example[key] = actual[key]
        else:
            minimal_valid_example[key] = _sample_value_for_prop(key, spec)
    for key in failed_fields:
        if key not in minimal_valid_example:
            spec = props.get(key, {}) if isinstance(props.get(key), dict) else {}
            minimal_valid_example[key] = _sample_value_for_prop(key, spec)

    constraint_summary = "; ".join(f"{k}: {v}" for k, v in expected_constraints.items())
    hint = (
        f"Fix fields [{', '.join(failed_fields)}] for '{tool_name}'"
        + (f" ({constraint_summary})" if constraint_summary else "")
        + f". Minimal valid payload shape: {json.dumps(minimal_valid_example, ensure_ascii=False)}"
        if failed_fields
        else f"Ensure '{tool_name}' matches expected schema: {error_msg}"
    )

    return {
        "failed_fields": failed_fields,
        "invalid_values": invalid_values,
        "expected_constraints": expected_constraints,
        "minimal_valid_example": minimal_valid_example,
        "hint": hint,
    }


__all__ = [
    "TOOL_NAME_ALIASES",
    "_clamp_integer_score_field",
    "_parse_xml_parameters",
    "_sample_value_for_prop",
    "build_diagnostic_error_feedback",
    "canonicalize_tool_arguments",
    "coerce_tool_arguments",
    "compute_canonical_tool_signature",
    "deep_repair_tool_arguments",
    "repair_tool_arguments",
    "repair_tool_name",
]
