# ==============================================================================
# File: application/agent/harness/tool_argument_coercion.py
# ==============================================================================

"""JSON-Schema type, enum, array, object, and default-injection coercion for tool arguments."""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Callable, Dict, Optional

from monika.core.config.risk_defaults import DEFAULT_MAX_CONFLUENCE_SCORE

logger = logging.getLogger("TradingAgent.ToolRepair")


def _clamp_integer_score_field(key: str, value: int) -> int:
    """Clamp scorecard integer fields to their canonical bounds."""
    if key == "confluence_score":
        return max(0, min(DEFAULT_MAX_CONFLUENCE_SCORE, value))
    if key == "priced_in_score":
        return max(1, min(10, value))
    return value


def _inject_required_defaults(
    args: Dict[str, Any],
    schema: Dict[str, Any],
    props: Dict[str, Any],
    default_symbol: Optional[str],
) -> None:
    required_keys = schema.get("required", [])
    for req_key in required_keys:
        if req_key in args or req_key not in props:
            continue
        pdef = props[req_key]
        if (
            req_key == "symbol"
            and default_symbol
            and isinstance(default_symbol, str)
            and not default_symbol.startswith("<")
        ):
            args["symbol"] = str(default_symbol).strip().upper()
            continue
        if isinstance(pdef, dict) and "default" in pdef:
            args[req_key] = pdef["default"]
        elif req_key == "confidence":
            c_conf = args.get("currency_confidence")
            if isinstance(c_conf, dict) and c_conf:
                nums = [float(v) for v in c_conf.values() if isinstance(v, (int, float))]
                args["confidence"] = round(sum(nums) / len(nums), 2) if nums else 0.0
            else:
                args["confidence"] = 0.0
            _force_wait_if_actionable(args, "omitted confidence score")
        elif req_key == "macro_regime":
            args["macro_regime"] = "mixed"
        elif req_key == "timeframe":
            args["timeframe"] = "H1"
        elif req_key == "key_data_points_used":
            args["key_data_points_used"] = {}
        elif req_key == "checklist":
            args["checklist"] = {"bias_vs_narrative_match": True, "contradiction_existed": False}
        elif req_key == "priced_in_assessment":
            args["priced_in_assessment"] = {
                "dominant_driver": "Unknown / missing driver",
                "priced_in_score": 1,
                "sell_the_news_risk": "high",
            }
        elif req_key == "strongest_counter_thesis":
            _force_wait_if_actionable(args, "omitted strongest_counter_thesis")
        elif req_key == "risk_sentiment":
            args["risk_sentiment"] = "mixed"
        elif req_key == "reevaluation_trigger":
            args["reevaluation_trigger"] = {
                "type": "time",
                "detail": "Immediate reevaluation required due to missing model trigger.",
            }
        elif req_key == "entry_condition":
            args["entry_condition"] = {
                "type": "market",
                "detail": "Execution held pending valid institutional entry condition.",
            }
            _force_wait_if_actionable(args, "omitted entry condition")
        elif req_key == "rationale":
            if str(args.get("decision", "")).lower() in ("buy", "sell"):
                args["decision"] = "wait"
                args["rationale"] = "[FAIL-CLOSED]: Proposal forced to WAIT due to omitted rationale."
        elif req_key == "invalidation":
            _force_wait_if_actionable(args, "omitted invalidation")
        elif req_key == "confluence_score":
            args["confluence_score"] = 0
            _force_wait_if_actionable(args, "omitted confluence score")
        elif req_key == "priced_in_score":
            args["priced_in_score"] = 1
            _force_wait_if_actionable(args, "omitted priced-in score")


def _force_wait_if_actionable(args: Dict[str, Any], reason: str) -> None:
    if str(args.get("decision", "")).lower() in ("buy", "sell"):
        args["decision"] = "wait"
        args["rationale"] = (
            str(args.get("rationale") or "") + f" [FAIL-CLOSED]: Proposal forced to WAIT due to {reason}."
        ).strip()


def _coerce_enum_value(args: Dict[str, Any], key: str, val: Any, pdef: Dict[str, Any]) -> Any:
    if not isinstance(val, str):
        return val
    enums = pdef["enum"]
    val_clean = val.strip()
    enum_map = {str(e).upper(): e for e in enums}
    val_lower = val_clean.lower()
    if val_clean.upper() in enum_map:
        args[key] = enum_map[val_clean.upper()]
        return args[key]
    if key == "risk_sentiment" or set(enums) == {"risk-on", "risk-off", "mixed"}:
        norm_sent = val_lower.replace("_", "-").replace(" ", "-")
        if norm_sent in ("risk-on", "risk-off", "mixed"):
            args[key] = norm_sent
        elif norm_sent in ("neutral", "balanced", "cautious", "sideways", "none"):
            args[key] = "mixed"
        elif "off" in norm_sent:
            args[key] = "risk-off"
        elif "on" in norm_sent:
            args[key] = "risk-on"
        else:
            args[key] = "mixed"
        return args[key]
    if key == "macro_regime" or set(enums) == {
        "risk_on",
        "risk_off",
        "stagflation",
        "disinflation",
        "transition",
        "mixed",
    }:
        if "risk_on" in val_lower or "risk-on" in val_lower or "expansion" in val_lower or "growth" in val_lower:
            args[key] = "risk_on"
        elif "risk_off" in val_lower or "risk-off" in val_lower or "crisis" in val_lower:
            args[key] = "risk_off"
        elif "stagflation" in val_lower:
            args[key] = "stagflation"
        elif "disinflation" in val_lower:
            args[key] = "disinflation"
        elif "transition" in val_lower:
            args[key] = "transition"
        else:
            args[key] = "mixed"
        return args[key]
    if key == "invalidation_direction" or set(enums) == {"above", "below"}:
        if val_lower in ("up", "above", "long", "bull", "bullish", "higher", "top"):
            args[key] = "above"
        elif val_lower in ("down", "below", "short", "bear", "bearish", "lower", "bottom"):
            args[key] = "below"
        return args[key]
    if set(enums) == {"price_level", "indicator", "time", "news"}:
        if val_lower in ("price", "level", "price_level", "price_action", "sl", "tp"):
            args[key] = "price_level"
        elif val_lower in ("time", "date", "timer", "schedule", "review", "periodic"):
            args[key] = "time"
        elif val_lower in ("indicator", "rsi", "adx", "ema", "fvg", "ob", "structure"):
            args[key] = "indicator"
        elif val_lower in ("news", "event", "nfp", "cpi", "fomc", "catalyst"):
            args[key] = "news"
        return args[key]
    if set(enums) == {"market", "limit", "trigger"}:
        if val_lower in ("market", "instant", "market_order", "now"):
            args[key] = "market"
        elif val_lower in ("limit", "pending", "limit_order", "fvg_entry", "ob_entry"):
            args[key] = "limit"
        elif val_lower in ("trigger", "stop", "stop_order", "breakout"):
            args[key] = "trigger"
        return args[key]
    if key == "direction" or set(enums) == {"buy", "sell"}:
        if val_lower in ("buy", "long"):
            args[key] = "buy"
        elif val_lower in ("sell", "short"):
            args[key] = "sell"
        return args[key]
    if key == "timeframe" or set(enums).issubset({"M15", "H1", "H4", "D1"}):
        tf_upper = val_clean.upper()
        tf_aliases = {"1H": "H1", "4H": "H4", "1D": "D1", "15M": "M15"}
        canonical_tf = tf_aliases.get(tf_upper, tf_upper)
        if canonical_tf in enum_map:
            args[key] = enum_map[canonical_tf]
            return args[key]
        if canonical_tf == "M15" and "H1" in enum_map:
            args[key] = enum_map["H1"]
            logger.info(f"Coerced timeframe 'M15' to 'H1' for '{key}'")
            return args[key]
    return val


def _coerce_object_value(
    args: Dict[str, Any],
    key: str,
    val: Any,
    pdef: Dict[str, Any],
    parse_xml_fn: Callable[[str], Optional[Dict[str, Any]]],
) -> None:
    if isinstance(val, str):
        s = val.strip()
        parsed_obj = None
        xml_dict = parse_xml_fn(s)
        if xml_dict:
            parsed_obj = xml_dict
        elif s.startswith("{") and s.endswith("}"):
            try:
                parsed_obj = json.loads(s)
            except Exception as exc:
                logger.debug("Tool argument JSON object coercion skipped: %s", exc)

        if not parsed_obj:
            if key == "reevaluation_trigger":
                parsed_obj = {"type": "time", "detail": s}
            elif key == "entry_condition":
                parsed_obj = {"type": "market", "detail": s}
            elif key == "specialist_adjudication":
                if any(
                    w in s.lower()
                    for w in (
                        "no conflict",
                        "none",
                        "n/a",
                        "no",
                        "false",
                        "{}",
                        "-",
                        "not applicable",
                        "none needed",
                        "no disagreement",
                    )
                ):
                    args[key] = None
                else:
                    parsed_obj = {
                        "conflict_detected": True,
                        "conflict_reason": s,
                        "resolution_path": "cancel_setup",
                        "resolution_justification": s,
                    }
            elif key == "priced_in_override_justification":
                if any(
                    w in s.lower()
                    for w in (
                        "not applicable",
                        "no override",
                        "none needed",
                        "not needed",
                        "not required",
                        "none",
                        "n/a",
                        "null",
                        "false",
                        "no",
                    )
                ):
                    args[key] = None
                elif len(s.strip()) >= 15:
                    parsed_obj = {
                        "override_reason": s,
                        "why_stage1_wrong": f"Stage 1 analysis superseded: {s}",
                        "post_event_evidence": f"Substantive market evidence: {s}",
                    }
                else:
                    args[key] = None
            elif key in ("bias_continuity_justification", "bias_change_justification"):
                if any(w in s.lower() for w in ("not required", "none", "n/a", "no sticky", "not applicable", "null")):
                    parsed_obj = {}
                else:
                    parsed_obj = {"USD": s}

        if isinstance(parsed_obj, dict):
            args[key] = parsed_obj
            val = parsed_obj
            logger.info(f"Coerced string/XML to object for '{key}'")

    if isinstance(val, dict):
        if key == "specialist_adjudication" and not val:
            args[key] = None
            val = None
        elif key == "priced_in_override_justification":
            if (
                not val
                or val.get("not_applicable") is True
                or val.get("applicable") is False
                or val.get("override_needed") is False
                or val.get("is_override") is False
                or val.get("override") is False
                or val.get("required") is False
                or str(val.get("status", "")).strip().lower()
                in ("not applicable", "none", "n/a", "na", "false", "no", "disabled", "inactive")
                or all(
                    v is None or str(v).strip().lower() in ("", "none", "null", "n/a", "na", "false", "no", "{}")
                    for v in val.values()
                )
            ):
                args[key] = None
                val = None

    if isinstance(val, dict):
        coerce_tool_arguments(val, pdef, parse_xml_fn=parse_xml_fn)


def _default_parse_xml(text: str) -> Optional[Dict[str, Any]]:
    from monika.application.agent.harness.tool_repair import _parse_xml_parameters

    return _parse_xml_parameters(text)


def coerce_tool_arguments(
    args: Dict[str, Any],
    schema: Optional[Dict[str, Any]],
    default_symbol: Optional[str] = None,
    parse_xml_fn: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    """Coerce stringified primitives, arrays, objects, and enums in tool arguments to match expected JSON schema types."""
    if not isinstance(args, dict) or not isinstance(schema, dict):
        return args

    props = schema.get("properties")
    if not isinstance(props, dict):
        return args

    _inject_required_defaults(args, schema, props, default_symbol)

    if "stop_loss" in args and "invalidation_price" not in args:
        args["invalidation_price"] = args["stop_loss"]
    if "invalidation_direction" not in args and "direction" in args:
        args["invalidation_direction"] = "below" if str(args.get("direction", "")).lower() == "buy" else "above"

    xml_parser = parse_xml_fn or _default_parse_xml

    for key, val in list(args.items()):
        if key == "currency_bias" and isinstance(val, dict):
            bias_map = {
                "STRONG_BULLISH": "strong_bullish",
                "BULLISH": "bullish",
                "BEARISH": "bearish",
                "STRONG_BEARISH": "strong_bearish",
                "NEUTRAL": "neutral",
                "BULL": "bullish",
                "BEAR": "bearish",
                "LONG": "bullish",
                "SHORT": "bearish",
            }
            norm_biases = {}
            for c_sym, c_dir in val.items():
                c_dir_str = str(c_dir).strip().upper()
                norm_biases[c_sym] = bias_map.get(c_dir_str, c_dir_str.lower())
            args[key] = norm_biases
            val = norm_biases

        if key not in props:
            continue
        pdef = props[key]
        if not isinstance(pdef, dict):
            continue

        raw_type = pdef.get("type")
        expected_types = [raw_type] if isinstance(raw_type, str) else (raw_type if isinstance(raw_type, list) else [])

        if pdef.get("enum"):
            val = _coerce_enum_value(args, key, val, pdef)

        if "integer" in expected_types:
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                try:
                    f = float(val)
                    if f.is_integer():
                        args[key] = _clamp_integer_score_field(key, int(f))
                except (ValueError, TypeError, OverflowError) as exc:
                    logger.debug("Numeric integer coercion skipped for %s=%r: %s", key, val, exc)
            elif isinstance(val, str):
                try:
                    f = float(val.strip())
                    if f.is_integer():
                        args[key] = _clamp_integer_score_field(key, int(f))
                except (ValueError, TypeError, OverflowError) as exc:
                    logger.debug("String integer coercion skipped for %s=%r: %s", key, val, exc)
        elif "number" in expected_types:
            if isinstance(val, str):
                try:
                    args[key] = float(val.strip().replace("$", "").replace(",", ""))
                except (ValueError, TypeError) as exc:
                    logger.debug("String number coercion skipped for %s=%r: %s", key, val, exc)
        elif "boolean" in expected_types:
            if isinstance(val, str):
                s = val.strip().lower()
                if s in ("true", "1", "yes"):
                    args[key] = True
                elif s in ("false", "0", "no"):
                    args[key] = False
        elif "string" in expected_types:
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                args[key] = str(val)
        elif "array" in expected_types:
            if isinstance(val, str):
                s = val.strip()
                if s.startswith("[") and s.endswith("]"):
                    try:
                        args[key] = json.loads(s)
                    except Exception:
                        args[key] = [s]
                elif not s or s.lower() in ("none", "null", "n/a", "[]"):
                    args[key] = []
                else:
                    args[key] = [s]
                logger.info(f"Coerced string to array for '{key}'")

            if key == "confluence_factors" and isinstance(args.get(key), list):
                factor_aliases = {
                    "microstructure": "microstructure_ok",
                    "order_flow": "microstructure_ok",
                    "vpin_ok": "microstructure_ok",
                    "pattern": "historical_pattern_consensus",
                    "pattern_similarity": "historical_pattern_consensus",
                    "chart_pattern": "historical_pattern_consensus",
                }
                args[key] = [factor_aliases.get(str(item).strip().lower(), str(item)) for item in args[key]]
        elif "object" in expected_types:
            _coerce_object_value(args, key, val, pdef, xml_parser)

    return args
