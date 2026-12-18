# ==============================================================================
# File: application/agent/harness/tool_deep_repair.py
# ==============================================================================

"""Self-healing JSON-Schema error repair for malformed LLM tool arguments."""

from __future__ import annotations

import re
from typing import Any, Dict, Optional

from monika.application.agent.harness.tool_argument_coercion import coerce_tool_arguments


def _repair_missing_property(
    tool_name: str,
    args: Dict[str, Any],
    props: Dict[str, Any],
    missing_prop: str,
    repaired_fields: list[str],
    assistant_text: str,
    strict_validation: bool,
    default_symbol: Optional[str],
) -> Optional[bool]:
    """Handle missing required properties; returns False on fail-closed hard reject, True/None otherwise."""
    if missing_prop == "macro_narrative":
        if assistant_text and len(assistant_text.strip()) > 30:
            args["macro_narrative"] = assistant_text.strip()
        elif strict_validation:
            return False
        else:
            args["macro_narrative"] = (
                "Macro fundamental overview synthesized from pre-fetched market indicators, "
                "yield differentials, and monetary policy stances."
            )
    elif missing_prop == "risk_sentiment":
        t_low = (assistant_text or "").lower()
        if "risk-on" in t_low or "risk on" in t_low:
            args["risk_sentiment"] = "risk-on"
        elif "risk-off" in t_low or "risk off" in t_low:
            args["risk_sentiment"] = "risk-off"
        elif strict_validation:
            return False
        else:
            args["risk_sentiment"] = "mixed"
    elif missing_prop == "macro_regime":
        if strict_validation:
            return False
        args["macro_regime"] = "mixed"
    elif missing_prop == "confidence":
        args["confidence"] = 0.0
        if str(args.get("decision", "")).lower() in ("buy", "sell"):
            args["decision"] = "wait"
            args["rationale"] = (
                str(args.get("rationale") or "")
                + " [FAIL-CLOSED]: Proposal forced to WAIT due to omitted confidence score."
            ).strip()
    elif missing_prop == "type":
        if "entry_condition" in args and isinstance(args["entry_condition"], dict):
            ec = args["entry_condition"]
            if not ec.get("type"):
                ec["type"] = "limit" if ec.get("price") is not None else "market"
            if not ec.get("detail"):
                ec["detail"] = str(ec.get("price") or "Institutional entry condition")
        if "reevaluation_trigger" in args and isinstance(args["reevaluation_trigger"], dict):
            rt = args["reevaluation_trigger"]
            if not rt.get("type"):
                rt["type"] = "time"
            if not rt.get("detail"):
                rt["detail"] = "Reevaluate upon next session open or structural breakout."
    elif missing_prop == "detail":
        if "entry_condition" in args and isinstance(args["entry_condition"], dict):
            ec = args["entry_condition"]
            if not ec.get("detail"):
                ec["detail"] = str(ec.get("price") or ec.get("type") or "Institutional entry execution")
        if "reevaluation_trigger" in args and isinstance(args["reevaluation_trigger"], dict):
            rt = args["reevaluation_trigger"]
            if not rt.get("detail"):
                rt["detail"] = "Reevaluate upon next session open or structural breakout."
    elif missing_prop == "checklist":
        return False
    elif missing_prop == "reevaluation_trigger":
        args["reevaluation_trigger"] = {
            "type": "time",
            "detail": "Immediate reevaluation required due to missing model trigger.",
        }
    elif missing_prop == "entry_condition":
        args["entry_condition"] = {
            "type": "market",
            "detail": "Execution held pending valid institutional entry condition.",
        }
        if str(args.get("decision", "")).lower() in ("buy", "sell"):
            args["decision"] = "wait"
            args["rationale"] = (
                str(args.get("rationale") or "")
                + " [FAIL-CLOSED]: Proposal forced to WAIT due to omitted entry condition."
            ).strip()
    elif missing_prop == "rationale":
        if assistant_text:
            args["rationale"] = assistant_text[:500]
        elif strict_validation:
            return False
        else:
            args["rationale"] = "Model rationale omitted; evaluated under fail-closed safety policy."
    elif missing_prop == "confluence_score":
        args["confluence_score"] = 0
        if str(args.get("decision", "")).lower() in ("buy", "sell"):
            args["decision"] = "wait"
            args["rationale"] = (
                str(args.get("rationale") or "")
                + " [FAIL-CLOSED]: Proposal forced to WAIT due to omitted confluence score."
            ).strip()
    elif missing_prop == "priced_in_score":
        args["priced_in_score"] = 1
        if str(args.get("decision", "")).lower() in ("buy", "sell"):
            args["decision"] = "wait"
            args["rationale"] = (
                str(args.get("rationale") or "")
                + " [FAIL-CLOSED]: Proposal forced to WAIT due to omitted priced-in score."
            ).strip()
    elif missing_prop in ("override_reason", "why_stage1_wrong", "post_event_evidence"):
        dec_low = str(args.get("decision") or "").strip().lower()
        raw_pi = args.get("priced_in_score")
        pi_high = isinstance(raw_pi, (int, float)) and not isinstance(raw_pi, bool) and raw_pi >= 8
        cur_ov = args.get("priced_in_override_justification")
        has_substantive_partial = isinstance(cur_ov, dict) and any(
            isinstance(v, str) and bool(v.strip()) for v in cur_ov.values()
        )
        if dec_low in ("buy", "sell") and pi_high and has_substantive_partial:
            return False
        args["priced_in_override_justification"] = None
    elif missing_prop == "conflict_detected":
        args["specialist_adjudication"] = None
    elif missing_prop == "symbol" and tool_name == "submit_asset_analysis":
        if default_symbol and isinstance(default_symbol, str) and not default_symbol.startswith("<"):
            args["symbol"] = str(default_symbol).strip().upper()
        else:
            sym_match = re.search(
                r"\b(EURUSD|GBPUSD|USDJPY|AUDUSD|XAUUSD|BTCUSD|XTIUSD|XBRUSD|ETHUSD|SOLUSD|NZDUSD|USDCAD|USDCHF|[A-Z0-9]{3,8}|[A-Z]{3}/[A-Z]{3})\b",
                assistant_text or "",
            )
            if sym_match:
                args["symbol"] = sym_match.group(1).replace("/", "").upper()
            else:
                return None
    elif missing_prop in ("reasoning_summary", "cot_bias") and strict_validation:
        return False
    elif missing_prop in props and "default" in props[missing_prop]:
        args[missing_prop] = props[missing_prop]["default"]
    else:
        return None

    if missing_prop not in repaired_fields:
        repaired_fields.append(missing_prop)
    return True


def deep_repair_tool_arguments(
    tool_name: str,
    args: Dict[str, Any],
    schema: Dict[str, Any],
    error_msg: str,
    assistant_text: str = "",
    strict_validation: bool = False,
    default_symbol: Optional[str] = None,
) -> bool:
    """
    Attempt intelligent, self-healing repair of tool arguments when jsonschema.validate() fails.
    Returns True if successfully repaired and validated, False otherwise.
    """
    if not isinstance(args, dict) or not isinstance(schema, dict):
        return False

    import jsonschema

    props = schema.get("properties", {})
    repaired_fields: list[str] = args.setdefault("_repaired_missing_fields", [])

    req_match = re.search(r"['\"]([^'\"]+)['\"]\s+is a required property", error_msg)
    if req_match:
        res = _repair_missing_property(
            tool_name,
            args,
            props,
            req_match.group(1),
            repaired_fields,
            assistant_text,
            strict_validation,
            default_symbol,
        )
        if res is False:
            return False

    bounds_match = re.search(
        r"['\"]?(\d+(?:\.\d+)?)['\"]?\s+is (greater than the maximum|less than the minimum) of\s+['\"]?(\d+(?:\.\d+)?)['\"]?",
        error_msg,
    )
    if bounds_match:
        direction = bounds_match.group(2)
        bound_limit = int(float(bounds_match.group(3)))
        for score_key in ("confluence_score", "priced_in_score"):
            if score_key in args and isinstance(args[score_key], (int, float)):
                if "greater than" in direction and args[score_key] > bound_limit:
                    args[score_key] = bound_limit
                    if score_key not in repaired_fields:
                        repaired_fields.append(score_key)
                elif "less than" in direction and args[score_key] < bound_limit:
                    args[score_key] = bound_limit
                    if score_key not in repaired_fields:
                        repaired_fields.append(score_key)

    enum_match = re.search(r"['\"]([^'\"]+)['\"]\s+is not one of\s+\[(.*?)\]", error_msg)
    if enum_match:
        invalid_val = enum_match.group(1)
        allowed_enums = [x.strip().strip("'\"") for x in enum_match.group(2).split(",")]
        enum_lookup = {e.lower(): e for e in allowed_enums}
        norm_val = invalid_val.strip().lower()

        matched = enum_lookup.get(norm_val)
        if not matched:
            synonyms = {
                "bull": "bullish",
                "bear": "bearish",
                "long": "bullish",
                "short": "bearish",
                "up": "above",
                "down": "below",
                "price": "price_level",
                "level": "price_level",
            }
            cand = synonyms.get(norm_val)
            if cand in enum_lookup:
                matched = enum_lookup[cand]

        if matched:
            _replace_enum_value(args, invalid_val, matched)

    coerce_tool_arguments(args, schema)
    if "_repaired_missing_fields" in args and not args["_repaired_missing_fields"]:
        args.pop("_repaired_missing_fields", None)

    try:
        clean_args = {k: v for k, v in args.items() if not k.startswith("_")}
        jsonschema.validate(instance=clean_args, schema=schema)
        return True
    except Exception:
        return False


def _replace_enum_value(node: Any, invalid_val: str, matched: str) -> None:
    if isinstance(node, dict):
        for k, v in list(node.items()):
            if v == invalid_val:
                node[k] = matched
            elif isinstance(v, (dict, list)):
                _replace_enum_value(v, invalid_val, matched)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            if v == invalid_val:
                node[i] = matched
            elif isinstance(v, (dict, list)):
                _replace_enum_value(v, invalid_val, matched)
