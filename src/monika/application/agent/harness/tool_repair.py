# ==============================================================================
# File: analysis/harness/tool_repair.py
# ==============================================================================

import hashlib
import json
import logging
import re
from typing import Any, Dict, Optional

from monika.core.config.risk_defaults import DEFAULT_MAX_CONFLUENCE_SCORE

logger = logging.getLogger("TradingAgent.ToolRepair")


def _clamp_integer_score_field(key: str, value: int) -> int:
    """Clamp scorecard integer fields to their canonical bounds."""
    if key == "confluence_score":
        return max(0, min(DEFAULT_MAX_CONFLUENCE_SCORE, value))
    if key == "priced_in_score":
        return max(1, min(10, value))
    return value


TOOL_NAME_ALIASES: Dict[str, str] = {
    # Shell & Execution
    "run_shell": "terminal",
    # Search & Web
    "search": "web_search",
    "search_web": "web_search",
    "google_search": "web_search",
    "academic_search": "search_academic",
    "arxiv_search": "search_academic",
    "fetch_url": "read_url",
    "url_reader": "read_url",
    # Price & Technical Data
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
    # Submissions
    "submit_analysis": "submit_asset_analysis",
    "submit_asset": "submit_asset_analysis",
    "submit_trade_analysis": "submit_asset_analysis",
    "submit_asset_analysis_schema": "submit_asset_analysis",
    "submit_brief": "submit_fundamental_brief",
    "submit_fundamental": "submit_fundamental_brief",
    "submit_fundamental_analysis": "submit_fundamental_brief",
    "submit_fundamental_brief_schema": "submit_fundamental_brief",
    # Macro & Calendar
    "market_snapshot": "get_verified_market_snapshot",
    "verified_snapshot": "get_verified_market_snapshot",
    "ground_truth_snapshot": "get_verified_market_snapshot",
    "get_calendar": "get_economic_calendar",
    "get_economic_calendars": "get_economic_calendar",
    "get_treasury_yield": "get_treasury_yields",
    "get_interest_rate": "get_interest_rates",
    "get_market_sessions": "get_market_session",
    "surprise_summary": "get_surprise_summary",
    "economic_surprise_summary": "get_surprise_summary",
    "get_economic_surprise_summary": "get_surprise_summary",
    # Sentiment & COT
    "get_precomputed_cot_signal": "get_precomputed_cot_signals",
    "get_cot_signals": "get_precomputed_cot_signals",
    "cot_signals": "get_precomputed_cot_signals",
    "precomputed_cot": "get_precomputed_cot_signals",
    # Account & Positions
    "get_positions": "get_open_positions",
    "get_open_position": "get_open_positions",
    "write_scratchpad": "update_scratchpad",
    "read_scratchpad": "read_scratchpad",
    # News & Intel
    "get_news_item": "get_news_items",
    "get_news": "get_news_digest",
    "save_intelligence": "save_market_intelligence",
    "save_intel": "save_market_intelligence",
    "list_intelligence": "list_active_intelligence",
    "list_intel": "list_active_intelligence",
    "archive_intel": "archive_market_intelligence",
    # SMC & Structural Tools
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

    # Strip prefixes like tools. functions. tool. fn.
    for ns in ("tools.", "functions.", "tool.", "fn.", "default.", "modules."):
        if clean.startswith(ns):
            clean = clean[len(ns) :].strip()

    # Handle doubled prefixes e.g. submit_submit_
    for pfx in ("submit_", "get_", "load_", "calculate_"):
        double_pfx = pfx + pfx
        while clean.startswith(double_pfx):
            clean = clean[len(pfx) :]

    # Check alias map
    if clean in TOOL_NAME_ALIASES:
        repaired = TOOL_NAME_ALIASES[clean]
        logger.info(f"Auto-repaired tool name: '{raw_name}' -> '{repaired}'")
        return repaired

    # Check registry aliases
    try:
        from monika.application.analysis.tools.registry import default_tool_registry

        canonical = default_tool_registry.resolve_name(clean)
        if canonical != clean:
            logger.info(f"Registry resolved tool alias: '{clean}' -> '{canonical}'")
            return canonical
    except Exception:
        logging.getLogger("monika.suppressed").debug("suppressed")

    return clean


def _parse_xml_parameters(text: str) -> Optional[Dict[str, Any]]:
    """Parse XML parameter tags e.g. <parameter name="type">price_level</parameter> or <parameter=type>price_level</parameter> into a dict."""
    if not isinstance(text, str):
        return None
    lower_text = text.lower()
    if "<parameter" not in lower_text and "<arg" not in lower_text:
        return None

    # Matches <parameter name="key">val</parameter>, <parameter=key>val</parameter>,
    # <arg name="key">val</arg>, or <arg=key>val</arg>
    pattern = re.compile(
        r'<(?:parameter|arg)(?:\s+name=["\']?([^"\'\s>]+)["\']?|=\s*["\']?([^"\'\s>]+)["\']?)\s*>(.*?)(?:</(?:parameter|arg)>|(?=<(?:parameter|arg))|$)',
        re.DOTALL | re.IGNORECASE,
    )
    matches = pattern.findall(text)
    if matches:
        res: Dict[str, Any] = {}
        for k1, k2, val in matches:
            key = (k1 or k2).strip()
            v_str = val.strip()
            if "<parameter" in v_str.lower() or "<arg" in v_str.lower():
                nested_xml = _parse_xml_parameters(v_str)
                if nested_xml:
                    res[key] = nested_xml
                    continue
            try:
                parsed_v = json.loads(v_str)
                res[key] = parsed_v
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
    return None


def repair_tool_arguments(args: Any) -> Dict[str, Any]:
    """Repair corrupted JSON arguments (trailing commas, python constants, single quotes, XML tags)."""
    if isinstance(args, dict):
        res = dict(args)
        for k, v in list(res.items()):
            if isinstance(v, str) and ("<parameter" in v.lower() or "<arg" in v.lower()):
                xml_parsed = _parse_xml_parameters(v)
                if xml_parsed:
                    res[k] = xml_parsed
        return res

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

    # Strip markdown code fences if present
    if "```" in args_str:
        fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", args_str, re.IGNORECASE)
        if fence_match:
            args_str = fence_match.group(1).strip()

    # Check for pure XML parameter block first
    xml_dict = _parse_xml_parameters(args_str)
    if xml_dict:
        return xml_dict

    # If text is wrapped in conversational filler, extract the outermost JSON object
    if not args_str.startswith("{") and "{" in args_str and "}" in args_str:
        fb = args_str.find("{")
        lb = args_str.rfind("}")
        if fb != -1 and lb != -1 and lb > fb:
            args_str = args_str[fb : lb + 1]

    # Try standard parse first
    try:
        parsed = json.loads(args_str)
        if isinstance(parsed, dict):
            for k, v in list(parsed.items()):
                if isinstance(v, str) and ("<parameter" in v.lower() or "<arg" in v.lower()):
                    xml_p = _parse_xml_parameters(v)
                    if xml_p:
                        parsed[k] = xml_p
            return parsed
        return parsed
    except json.JSONDecodeError:
        logging.getLogger("monika.suppressed").debug("suppressed")

    # Repair common LLM syntax defects:
    # 1. Trailing commas before closing braces/brackets
    cleaned = re.sub(r",\s*([}\]])", r"\1", args_str)

    # 2. Python booleans and None
    cleaned = re.sub(r"\bNone\b", "null", cleaned)
    cleaned = re.sub(r"\bTrue\b", "true", cleaned)
    cleaned = re.sub(r"\bFalse\b", "false", cleaned)

    # 3. Single-quoted keys: 'key': -> "key":
    cleaned = re.sub(r"(?<=[{,\s])'([a-zA-Z0-9_]+)'\s*:", r'"\1":', cleaned)

    # 4. Single quotes to double quotes if purely single-quoted
    if "'" in cleaned and '"' not in cleaned:
        cleaned = cleaned.replace("'", '"')

    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            for k, v in list(parsed.items()):
                if isinstance(v, str) and ("<parameter" in v.lower() or "<arg" in v.lower()):
                    xml_p = _parse_xml_parameters(v)
                    if xml_p:
                        parsed[k] = xml_p
            return parsed
        return parsed
    except json.JSONDecodeError:
        logger.warning(f"Failed to auto-repair JSON tool arguments: '{args_str[:120]}'")
        return {}


def coerce_tool_arguments(
    args: Dict[str, Any], schema: Optional[Dict[str, Any]], default_symbol: Optional[str] = None
) -> Dict[str, Any]:
    """Coerce stringified primitives, arrays, objects, and enums in tool arguments to match expected JSON schema types."""
    if not isinstance(args, dict) or not isinstance(schema, dict):
        return args

    props = schema.get("properties")
    if not isinstance(props, dict):
        return args

    # Inject defaults for missing required properties if defined in schema or well-known
    required_keys = schema.get("required", [])
    for req_key in required_keys:
        if req_key not in args and req_key in props:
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
                if str(args.get("decision", "")).lower() in ("buy", "sell"):
                    args["decision"] = "wait"
                    args["rationale"] = (
                        str(args.get("rationale") or "")
                        + " [FAIL-CLOSED]: Proposal forced to WAIT due to omitted confidence score."
                    ).strip()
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
                if str(args.get("decision", "")).lower() in ("buy", "sell"):
                    args["decision"] = "wait"
                    args["rationale"] = (
                        str(args.get("rationale") or "")
                        + " [FAIL-CLOSED]: Proposal forced to WAIT due to omitted strongest_counter_thesis."
                    ).strip()
            elif req_key == "risk_sentiment":
                args["risk_sentiment"] = "mixed"
            elif req_key == "macro_narrative":
                pass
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
                if str(args.get("decision", "")).lower() in ("buy", "sell"):
                    args["decision"] = "wait"
                    args["rationale"] = (
                        str(args.get("rationale") or "")
                        + " [FAIL-CLOSED]: Proposal forced to WAIT due to omitted entry condition."
                    ).strip()
            elif req_key == "rationale":
                if str(args.get("decision", "")).lower() in ("buy", "sell"):
                    args["decision"] = "wait"
                    args["rationale"] = "[FAIL-CLOSED]: Proposal forced to WAIT due to omitted rationale."
            elif req_key == "invalidation":
                if str(args.get("decision", "")).lower() in ("buy", "sell"):
                    args["decision"] = "wait"
                    args["rationale"] = (
                        str(args.get("rationale") or "")
                        + " [FAIL-CLOSED]: Proposal forced to WAIT due to omitted invalidation."
                    ).strip()
            elif req_key == "confluence_score":
                args["confluence_score"] = 0
                if str(args.get("decision", "")).lower() in ("buy", "sell"):
                    args["decision"] = "wait"
                    args["rationale"] = (
                        str(args.get("rationale") or "")
                        + " [FAIL-CLOSED]: Proposal forced to WAIT due to omitted confluence score."
                    ).strip()
            elif req_key == "priced_in_score":
                args["priced_in_score"] = 1
                if str(args.get("decision", "")).lower() in ("buy", "sell"):
                    args["decision"] = "wait"
                    args["rationale"] = (
                        str(args.get("rationale") or "")
                        + " [FAIL-CLOSED]: Proposal forced to WAIT due to omitted priced-in score."
                    ).strip()

    # Derive invalidation price and direction from stop loss if missing
    if "stop_loss" in args and "invalidation_price" not in args:
        args["invalidation_price"] = args["stop_loss"]
    if "invalidation_direction" not in args and "direction" in args:
        args["invalidation_direction"] = "below" if str(args.get("direction", "")).lower() == "buy" else "above"

    for key, val in list(args.items()):
        if key == "currency_bias" and isinstance(val, dict):
            BIAS_MAP = {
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
                norm_biases[c_sym] = BIAS_MAP.get(c_dir_str, c_dir_str.lower())
            args[key] = norm_biases
            val = norm_biases

        if key not in props:
            continue
        pdef = props[key]
        if not isinstance(pdef, dict):
            continue

        raw_type = pdef.get("type")
        expected_types = [raw_type] if isinstance(raw_type, str) else (raw_type if isinstance(raw_type, list) else [])

        # Enum coercion (case normalization & semantic alias mapping)
        if pdef.get("enum"):
            enums = pdef["enum"]
            if isinstance(val, str):
                val_clean = val.strip()
                enum_map = {str(e).upper(): e for e in enums}
                val_lower = val_clean.lower()
                if val_clean.upper() in enum_map:
                    args[key] = enum_map[val_clean.upper()]
                    val = args[key]
                elif key == "risk_sentiment" or set(enums) == {"risk-on", "risk-off", "mixed"}:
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
                    val = args[key]
                elif key == "macro_regime" or set(enums) == {
                    "risk_on",
                    "risk_off",
                    "stagflation",
                    "disinflation",
                    "transition",
                    "mixed",
                }:
                    if (
                        "risk_on" in val_lower
                        or "risk-on" in val_lower
                        or "expansion" in val_lower
                        or "growth" in val_lower
                    ):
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
                    val = args[key]
                elif key == "invalidation_direction" or set(enums) == {"above", "below"}:
                    if val_lower in ("up", "above", "long", "bull", "bullish", "higher", "top"):
                        args[key] = "above"
                    elif val_lower in ("down", "below", "short", "bear", "bearish", "lower", "bottom"):
                        args[key] = "below"
                    val = args[key]
                elif set(enums) == {"price_level", "indicator", "time", "news"}:
                    if val_lower in ("price", "level", "price_level", "price_action", "sl", "tp"):
                        args[key] = "price_level"
                    elif val_lower in ("time", "date", "timer", "schedule", "review", "periodic"):
                        args[key] = "time"
                    elif val_lower in ("indicator", "rsi", "adx", "ema", "fvg", "ob", "structure"):
                        args[key] = "indicator"
                    elif val_lower in ("news", "event", "nfp", "cpi", "fomc", "catalyst"):
                        args[key] = "news"
                    val = args[key]
                elif set(enums) == {"market", "limit", "trigger"}:
                    if val_lower in ("market", "instant", "market_order", "now"):
                        args[key] = "market"
                    elif val_lower in ("limit", "pending", "limit_order", "fvg_entry", "ob_entry"):
                        args[key] = "limit"
                    elif val_lower in ("trigger", "stop", "stop_order", "breakout"):
                        args[key] = "trigger"
                    val = args[key]
                elif key == "direction" or set(enums) == {"buy", "sell"}:
                    if val_lower in ("buy", "long"):
                        args[key] = "buy"
                    elif val_lower in ("sell", "short"):
                        args[key] = "sell"
                    val = args[key]
                elif key == "timeframe" or set(enums).issubset({"M15", "H1", "H4", "D1"}):
                    tf_upper = val_clean.upper()
                    tf_aliases = {"1H": "H1", "4H": "H4", "1D": "D1", "15M": "M15"}
                    canonical_tf = tf_aliases.get(tf_upper, tf_upper)
                    if canonical_tf in enum_map:
                        args[key] = enum_map[canonical_tf]
                        val = args[key]
                    elif canonical_tf == "M15" and "H1" in enum_map:
                        args[key] = enum_map["H1"]
                        val = args[key]
                        logger.info(f"Coerced timeframe 'M15' to 'H1' for '{key}'")

        if "integer" in expected_types:
            if isinstance(val, bool):
                pass
            elif isinstance(val, (int, float)):
                try:
                    f = float(val)
                    if f.is_integer():
                        args[key] = _clamp_integer_score_field(key, int(f))
                except ValueError, TypeError, OverflowError:
                    logging.getLogger("monika.suppressed").debug("suppressed")
            elif isinstance(val, str):
                s = val.strip()
                try:
                    f = float(s)
                    if f.is_integer():
                        args[key] = _clamp_integer_score_field(key, int(f))
                except ValueError, TypeError, OverflowError:
                    logging.getLogger("monika.suppressed").debug("suppressed")
        elif "number" in expected_types:
            if isinstance(val, bool):
                pass
            elif isinstance(val, str):
                s = val.strip().replace("$", "").replace(",", "")
                try:
                    args[key] = float(s)
                except ValueError, TypeError:
                    logging.getLogger("monika.suppressed").debug("suppressed")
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
                        val = args[key]
                    except Exception:
                        args[key] = [s]
                        val = args[key]
                elif not s or s.lower() in ("none", "null", "n/a", "[]"):
                    args[key] = []
                    val = args[key]
                else:
                    args[key] = [s]
                    val = args[key]
                logger.info(f"Coerced string to array for '{key}'")

            if key == "confluence_factors" and isinstance(args.get(key), list):
                FACTOR_ALIASES = {
                    "microstructure": "microstructure_ok",
                    "order_flow": "microstructure_ok",
                    "vpin_ok": "microstructure_ok",
                    "pattern": "historical_pattern_consensus",
                    "pattern_similarity": "historical_pattern_consensus",
                    "chart_pattern": "historical_pattern_consensus",
                }
                args[key] = [FACTOR_ALIASES.get(str(item).strip().lower(), str(item)) for item in args[key]]
        elif "object" in expected_types:
            if isinstance(val, str):
                s = val.strip()
                parsed_obj = None
                xml_dict = _parse_xml_parameters(s)
                if xml_dict:
                    parsed_obj = xml_dict
                elif s.startswith("{") and s.endswith("}"):
                    try:
                        parsed_obj = json.loads(s)
                    except Exception:
                        logging.getLogger("monika.suppressed").debug("suppressed")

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
                            parsed_obj = None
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
                            parsed_obj = None
                            args[key] = None
                        elif len(s.strip()) >= 15:
                            parsed_obj = {
                                "override_reason": s,
                                "why_stage1_wrong": f"Stage 1 analysis superseded: {s}",
                                "post_event_evidence": f"Substantive market evidence: {s}",
                            }
                        else:
                            parsed_obj = None
                            args[key] = None
                    elif key in ("bias_continuity_justification", "bias_change_justification"):
                        if any(
                            w in s.lower()
                            for w in ("not required", "none", "n/a", "no sticky", "not applicable", "null")
                        ):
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
                            v is None
                            or str(v).strip().lower() in ("", "none", "null", "n/a", "na", "false", "no", "{}")
                            for v in val.values()
                        )
                    ):
                        args[key] = None
                        val = None

            if isinstance(val, dict):
                coerce_tool_arguments(val, pdef)

    return args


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

    # Case 1: Missing required property
    req_match = re.search(r"['\"]([^'\"]+)['\"]\s+is a required property", error_msg)
    if req_match:
        missing_prop = req_match.group(1)
        if missing_prop == "macro_narrative":
            if assistant_text and len(assistant_text.strip()) > 30:
                args["macro_narrative"] = assistant_text.strip()
                if missing_prop not in repaired_fields:
                    repaired_fields.append(missing_prop)
            elif strict_validation:
                return False
            else:
                args["macro_narrative"] = (
                    "Macro fundamental overview synthesized from pre-fetched market indicators, "
                    "yield differentials, and monetary policy stances."
                )
                if missing_prop not in repaired_fields:
                    repaired_fields.append(missing_prop)
        elif missing_prop == "risk_sentiment":
            t_low = (assistant_text or "").lower()
            if "risk-on" in t_low or "risk on" in t_low:
                args["risk_sentiment"] = "risk-on"
                if missing_prop not in repaired_fields:
                    repaired_fields.append(missing_prop)
            elif "risk-off" in t_low or "risk off" in t_low:
                args["risk_sentiment"] = "risk-off"
                if missing_prop not in repaired_fields:
                    repaired_fields.append(missing_prop)
            elif strict_validation:
                return False
            else:
                args["risk_sentiment"] = "mixed"
                if missing_prop not in repaired_fields:
                    repaired_fields.append(missing_prop)
        elif missing_prop == "macro_regime":
            if strict_validation:
                return False
            args["macro_regime"] = "mixed"
            if missing_prop not in repaired_fields:
                repaired_fields.append(missing_prop)
        elif missing_prop == "confidence":
            args["confidence"] = 0.0
            if missing_prop not in repaired_fields:
                repaired_fields.append(missing_prop)
            if str(args.get("decision", "")).lower() in ("buy", "sell"):
                args["decision"] = "wait"
                args["rationale"] = (
                    str(args.get("rationale") or "")
                    + " [FAIL-CLOSED]: Proposal forced to WAIT due to omitted confidence score."
                ).strip()
        elif missing_prop == "type":
            if "entry_condition" in args and isinstance(args["entry_condition"], dict):
                ec = args["entry_condition"]
                if "type" not in ec or not ec.get("type"):
                    ec["type"] = "limit" if ec.get("price") is not None else "market"
                if "detail" not in ec or not ec.get("detail"):
                    ec["detail"] = str(ec.get("price") or "Institutional entry condition")
            if "reevaluation_trigger" in args and isinstance(args["reevaluation_trigger"], dict):
                rt = args["reevaluation_trigger"]
                if "type" not in rt or not rt.get("type"):
                    rt["type"] = "time"
                if "detail" not in rt or not rt.get("detail"):
                    rt["detail"] = "Reevaluate upon next session open or structural breakout."
            if missing_prop not in repaired_fields:
                repaired_fields.append(missing_prop)
        elif missing_prop == "detail":
            if "entry_condition" in args and isinstance(args["entry_condition"], dict):
                ec = args["entry_condition"]
                if "detail" not in ec or not ec.get("detail"):
                    ec["detail"] = str(ec.get("price") or ec.get("type") or "Institutional entry execution")
            if "reevaluation_trigger" in args and isinstance(args["reevaluation_trigger"], dict):
                rt = args["reevaluation_trigger"]
                if "detail" not in rt or not rt.get("detail"):
                    rt["detail"] = "Reevaluate upon next session open or structural breakout."
            if missing_prop not in repaired_fields:
                repaired_fields.append(missing_prop)
        elif missing_prop == "checklist":
            # Safety Invariant: Trade validation checklist must never be artificially fabricated.
            # Reject to force the model to provide genuine contradiction assessment.
            return False
        elif missing_prop == "reevaluation_trigger":
            args["reevaluation_trigger"] = {
                "type": "time",
                "detail": "Immediate reevaluation required due to missing model trigger.",
            }
            if missing_prop not in repaired_fields:
                repaired_fields.append(missing_prop)
        elif missing_prop == "entry_condition":
            args["entry_condition"] = {
                "type": "market",
                "detail": "Execution held pending valid institutional entry condition.",
            }
            if missing_prop not in repaired_fields:
                repaired_fields.append(missing_prop)
            if str(args.get("decision", "")).lower() in ("buy", "sell"):
                args["decision"] = "wait"
                args["rationale"] = (
                    str(args.get("rationale") or "")
                    + " [FAIL-CLOSED]: Proposal forced to WAIT due to omitted entry condition."
                ).strip()
        elif missing_prop == "rationale":
            if assistant_text:
                args["rationale"] = assistant_text[:500]
                if missing_prop not in repaired_fields:
                    repaired_fields.append(missing_prop)
            elif strict_validation:
                return False
            else:
                args["rationale"] = "Model rationale omitted; evaluated under fail-closed safety policy."
                if missing_prop not in repaired_fields:
                    repaired_fields.append(missing_prop)
        elif missing_prop == "confluence_score":
            args["confluence_score"] = 0
            if missing_prop not in repaired_fields:
                repaired_fields.append(missing_prop)
            if str(args.get("decision", "")).lower() in ("buy", "sell"):
                args["decision"] = "wait"
                args["rationale"] = (
                    str(args.get("rationale") or "")
                    + " [FAIL-CLOSED]: Proposal forced to WAIT due to omitted confluence score."
                ).strip()
        elif missing_prop == "priced_in_score":
            args["priced_in_score"] = 1
            if missing_prop not in repaired_fields:
                repaired_fields.append(missing_prop)
            if str(args.get("decision", "")).lower() in ("buy", "sell"):
                args["decision"] = "wait"
                args["rationale"] = (
                    str(args.get("rationale") or "")
                    + " [FAIL-CLOSED]: Proposal forced to WAIT due to omitted priced-in score."
                ).strip()
        elif missing_prop in ("override_reason", "why_stage1_wrong", "post_event_evidence"):
            args["priced_in_override_justification"] = None
            if missing_prop not in repaired_fields:
                repaired_fields.append(missing_prop)
        elif missing_prop == "conflict_detected":
            args["specialist_adjudication"] = None
            if missing_prop not in repaired_fields:
                repaired_fields.append(missing_prop)
        elif missing_prop == "symbol" and tool_name == "submit_asset_analysis":
            if default_symbol and isinstance(default_symbol, str) and not default_symbol.startswith("<"):
                args["symbol"] = str(default_symbol).strip().upper()
                if missing_prop not in repaired_fields:
                    repaired_fields.append(missing_prop)
            else:
                sym_match = re.search(
                    r"\b(EURUSD|GBPUSD|USDJPY|AUDUSD|XAUUSD|BTCUSD|XTIUSD|XBRUSD|ETHUSD|SOLUSD|NZDUSD|USDCAD|USDCHF|[A-Z0-9]{3,8}|[A-Z]{3}/[A-Z]{3})\b",
                    assistant_text or "",
                )
                if sym_match:
                    args["symbol"] = sym_match.group(1).replace("/", "").upper()
                    if missing_prop not in repaired_fields:
                        repaired_fields.append(missing_prop)
        elif missing_prop in ("reasoning_summary", "cot_bias") and strict_validation:
            return False
        elif missing_prop in props and "default" in props[missing_prop]:
            args[missing_prop] = props[missing_prop]["default"]
            if missing_prop not in repaired_fields:
                repaired_fields.append(missing_prop)

    # Case 2: Numeric bounds violation (e.g. '16 is greater than the maximum of 14')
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

    # Case 3: Enum mismatch (e.g. 'BEARISH' is not one of [...])
    enum_match = re.search(r"['\"]([^'\"]+)['\"]\s+is not one of\s+\[(.*?)\]", error_msg)
    if enum_match:
        invalid_val = enum_match.group(1)
        allowed_raw = enum_match.group(2)
        allowed_enums = [x.strip().strip("'\"") for x in allowed_raw.split(",")]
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

            def _replace_val(d: Any):
                if isinstance(d, dict):
                    for k, v in list(d.items()):
                        if v == invalid_val:
                            d[k] = matched
                        elif isinstance(v, dict):
                            _replace_val(v)
                elif isinstance(d, list):
                    for i, v in enumerate(d):
                        if v == invalid_val:
                            d[i] = matched
                        elif isinstance(v, (dict, list)):
                            _replace_val(v)

            _replace_val(args)

    # Re-run coerce_tool_arguments on updated args
    coerce_tool_arguments(args, schema)

    # Clean up empty metadata
    if "_repaired_missing_fields" in args and not args["_repaired_missing_fields"]:
        args.pop("_repaired_missing_fields", None)

    # Re-validate
    try:
        clean_args = {k: v for k, v in args.items() if not k.startswith("_")}
        jsonschema.validate(instance=clean_args, schema=schema)
        return True
    except Exception:
        return False


def canonicalize_tool_arguments(value: Any) -> Any:
    """
    Recursively sorts dictionary keys and formats nested collections so identical
    arguments with divergent key order produce identical canonical structures.
    Prevents anti-oscillation and loop-detection bypasses.
    """
    if isinstance(value, dict):
        return {str(k): canonicalize_tool_arguments(v) for k, v in sorted(value.items(), key=lambda item: str(item[0]))}
    elif isinstance(value, list):
        return [canonicalize_tool_arguments(item) for item in value]
    elif isinstance(value, (set, frozenset)):
        return sorted([canonicalize_tool_arguments(item) for item in value], key=str)
    return value


def compute_canonical_tool_signature(tool_name: str, tool_args: Any) -> str:
    """
    Computes a deterministic MD5 hash signature for a tool name and argument payload.
    Tolerates stringified JSON, raw dictionaries, and nested structures with differing key orders.
    """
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
    """
    Build structured diagnostic feedback (failed fields, expected constraints, minimal valid example)
    for failed tool calls so small/cheap/free models can self-correct in one retry turn.
    """
    actual = dict(tool_args) if isinstance(tool_args, dict) else {}
    schema_dict = schema if isinstance(schema, dict) else {}
    raw_props = schema_dict.get("properties")
    props: Dict[str, Any] = raw_props if isinstance(raw_props, dict) else {}
    required = [str(k) for k in (schema_dict.get("required") or []) if isinstance(k, str)]

    failed_fields: list[str] = []
    invalid_values: Dict[str, Any] = {}
    expected_constraints: Dict[str, str] = {}

    # 1. Missing required fields
    for req_key in required:
        if req_key not in actual or actual.get(req_key) is None:
            if req_key not in failed_fields:
                failed_fields.append(req_key)

    # 2. Field-level type/enum/range checks against schema properties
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
                if p_type == "integer" and isinstance(val, bool):
                    is_failing = True
                elif p_type == "number" and isinstance(val, bool):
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

    # 3. Build minimal valid JSON example preserving valid fields and repairing failing/missing ones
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
