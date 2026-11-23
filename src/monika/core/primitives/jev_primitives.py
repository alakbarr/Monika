"""
TypeSafe Jev Primitives & Question Builders for Quantitative Trading Agent.

Bridges existing JSON schemas and agent workflows into TypeSafe Jev System One
decision primitives (Choice, Score, Noul).
"""

from collections.abc import Mapping
import logging
from typing import Any, Union

from typesafe_sdk import Choice, ChoiceAnswer, Noul, NoulAnswer, Score, ScoreAnswer, SystemOneResponse

from monika.core.primitives._jev_batch import (
    _DATA_POINT_REGEX,
    _MONIKA_ASSETS,
    classify_news_batch_with_jev,
)
from monika.core.primitives._jev_builders_core import (
    build_adjudication_questions,
    build_digest_consistency_questions,
    build_fundamental_verifier_questions,
    build_macro_bias_questions,
    build_news_classification_questions,
    build_news_classification_verify_questions,
    build_news_realtime_questions,
    build_position_guard_questions,
    build_position_guardian_questions,
    build_prescreen_questions,
    build_realtime_news_questions,
    build_shadow_check_questions,
    build_telegram_intent_questions,
)
from monika.core.primitives._jev_builders_risk import (
    build_adversarial_check_questions,
    build_aggressive_risk_questions,
    build_confluence_gate_questions,
    build_conservative_risk_questions,
    build_debate_evaluator_questions,
    build_exit_prescreen_questions,
    build_exit_review_prescreen,
    build_pattern_context_questions,
    build_risk_gate_aggressive_questions,
    build_risk_gate_conservative_questions,
    build_risk_gate_neutral_questions,
    build_scenario_branch_questions,
    build_session_timing_questions,
    build_thinking_tier_questions,
    build_trade_risk_questions,
    build_trigger_validator_questions,
)

logger = logging.getLogger("TradingAgent.JevPrimitives")


def schema_to_jev_questions(schema: dict, base_prompt: str = "") -> dict[str, Union[Choice, Score, Noul]]:
    """
    Dynamically converts a JSON Schema (commonly passed to classify_json)
    into a dictionary of TypeSafe Jev Questions (Choice, Score, Noul).
    """
    questions: dict[str, Union[Choice, Score, Noul]] = {}
    if not isinstance(schema, dict):
        return questions

    properties = schema.get("properties", {})
    if not properties and schema.get("type") == "object":
        properties = {k: v for k, v in schema.items() if isinstance(v, dict)}
    elif not properties and schema.get("type") == "array":
        properties = schema.get("items", {}).get("properties", {})

    for prop_name, prop_def in properties.items():
        if not isinstance(prop_def, dict):
            continue

        desc = prop_def.get("description") or f"Evaluate {prop_name}"
        prop_type = prop_def.get("type", "string")
        enum_vals = prop_def.get("enum")

        # 0. Specialized macro currency bias map
        if prop_name == "currency_bias":
            for cur in ("USD", "EUR", "GBP", "JPY", "AUD", "XAU"):
                questions[f"bias_{cur}"] = Choice(
                    instructions=f"Directional bias for {cur} based on current macroeconomic context:",
                    criteria={
                        "bullish": f"Bullish / Strengthening {cur}",
                        "bearish": f"Bearish / Weakening {cur}",
                        "neutral": f"Neutral / Ranging / Mixed {cur}",
                    },
                )
            continue

        # 1. Binary yes/no decisions
        if prop_type == "boolean":
            questions[prop_name] = Noul(
                instructions=desc,
                criteria={"true": f"{prop_name} is true / satisfied", "false": f"{prop_name} is false / not satisfied"},
            )
            continue

        if enum_vals and len(enum_vals) == 2:
            upper_enums = [str(e).strip().upper() for e in enum_vals]
            if set(upper_enums) in ({"YES", "NO"}, {"TRUE", "FALSE"}, {"1", "0"}):
                true_val = "YES" if "YES" in upper_enums else "TRUE"
                questions[prop_name] = Noul(
                    instructions=desc, criteria={"true": f"Return {true_val}", "false": f"Do not return {true_val}"}
                )
                continue

        # 2. Ordered scale / score
        if prop_type in ("integer", "number") and ("minimum" in prop_def or "maximum" in prop_def):
            min_val = prop_def.get("minimum", 1)
            max_val = prop_def.get("maximum", 5)
            steps = int(max_val - min_val) + 1
            if 2 <= steps <= 10:
                criteria = [f"Level {i} ({desc})" for i in range(int(min_val), int(max_val) + 1)]
                questions[prop_name] = Score(instructions=desc, criteria=criteria)
                continue

        # 3. Categorical choice
        if enum_vals:
            criteria_dict = {}
            for opt in enum_vals:
                opt_str = str(opt)
                criteria_dict[opt_str] = f"Option {opt_str}"
            questions[prop_name] = Choice(instructions=desc, criteria=criteria_dict)
            continue

        # 4. Fallback for string without enum: default to Noul if looks like a condition
        if prop_type == "string" and any(k in prop_name.lower() for k in ("valid", "check", "approve", "pass", "ok")):
            questions[prop_name] = Noul(instructions=desc)
        else:
            questions[prop_name] = Noul(instructions=f"Is {desc} applicable?")

    return questions


def jev_questions_to_schema(
    questions: Mapping[str, Any],
    *,
    include_reasoning_trace: bool = False,
) -> dict:
    """
    Reverse schema synthesis: transforms a dictionary of TypeSafe Jev Questions (Choice, Score, Noul)
    into a strictly validated JSON Schema suitable for fallback LLMs (Gemini, Groq, Anthropic).

    When include_reasoning_trace=True (used for non-TypeSafe thinking=0 / COMPACT fallbacks),
    prepends an `evidence_trace` array field before boolean/enum decision fields so models cite
    verified observations before committing to a verdict.
    """
    properties: dict[str, Any] = {}
    required: list[str] = []
    if not isinstance(questions, dict):
        return {"type": "object", "properties": properties, "required": required}

    if include_reasoning_trace and "evidence_trace" not in questions:
        properties["evidence_trace"] = {
            "type": "array",
            "items": {"type": "string"},
            "description": (
                "Cite concise step-by-step factual observations from the input evidence BEFORE "
                "deciding any boolean, score, or choice fields below."
            ),
        }

    for q_name, q_obj in questions.items():
        required.append(q_name)
        if isinstance(q_obj, Noul):
            properties[q_name] = {
                "type": "boolean",
                "description": getattr(q_obj, "instructions", f"Is {q_name} true?"),
            }
        elif isinstance(q_obj, Choice):
            criteria = getattr(q_obj, "criteria", {}) or {}
            opts = list(criteria.keys()) if isinstance(criteria, dict) else list(criteria)
            properties[q_name] = {
                "type": "string",
                "enum": opts,
                "description": getattr(q_obj, "instructions", f"Select {q_name}"),
            }
        elif isinstance(q_obj, Score):
            criteria = getattr(q_obj, "criteria", None)
            max_val = len(criteria) if criteria else 5
            properties[q_name] = {
                "type": "integer",
                "minimum": 1,
                "maximum": max_val,
                "description": getattr(q_obj, "instructions", f"Rate {q_name}"),
            }
        elif isinstance(q_obj, dict):
            t = str(q_obj.get("type", "noul")).lower()
            desc = q_obj.get("instructions") or q_obj.get("description", f"Evaluate {q_name}")
            if t == "choice":
                opts = list((q_obj.get("options") or q_obj.get("criteria") or {}).keys())
                properties[q_name] = {"type": "string", "enum": opts, "description": desc}
            elif t == "score":
                rng = q_obj.get("range", [1, 5])
                properties[q_name] = {"type": "integer", "minimum": rng[0], "maximum": rng[1], "description": desc}
            else:
                properties[q_name] = {"type": "boolean", "description": desc}

    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}


def list_to_jev_questions(questions_list: list) -> dict[str, Union[Choice, Score, Noul]]:
    """Convert a list of question specifications into a dictionary of Jev Questions."""
    q_dict: dict[str, Union[Choice, Score, Noul]] = {}
    if not isinstance(questions_list, list):
        return q_dict

    for q in questions_list:
        if not isinstance(q, dict):
            continue
        name = q.get("name")
        if not name:
            continue
        qtype = str(q.get("type", "Noul")).strip()
        desc = q.get("instructions") or q.get("description") or f"Evaluate {name}"
        if qtype.lower() == "score":
            rng = q.get("range", [1, 5])
            criteria = [f"Level {i}" for i in range(rng[0], rng[1] + 1)]
            q_dict[name] = Score(instructions=desc, criteria=criteria)
        elif qtype.lower() == "choice":
            opts = q.get("options") or q.get("criteria") or {}
            if isinstance(opts, list):
                opts = {opt: f"Option {opt}" for opt in opts}
            q_dict[name] = Choice(instructions=desc, criteria=opts)
        else:
            q_dict[name] = Noul(instructions=desc)

    return q_dict


def parse_jev_response_to_dict(
    response: SystemOneResponse, schema: dict | None = None, default_confidence_threshold: float = 0.7
) -> dict[str, Any]:
    """
    Transforms a Jev SystemOneResponse into the standard dict expected by classify_json callers.
    Preserves confidence scores and probabilities under metadata keys.
    """
    result: dict[str, Any] = {}
    confidences: dict[str, float] = {}
    probabilities: dict[str, Any] = {}
    overall_confidence: float = 0.0

    properties = (schema or {}).get("properties", {}) if isinstance(schema, dict) else {}

    for q_name, ans in response.answers.items():
        prop_spec = properties.get(q_name, {})
        prop_type = prop_spec.get("type")
        prop_enum = prop_spec.get("enum", [])

        if isinstance(ans, NoulAnswer):
            prob = float(ans.noul)
            confidences[q_name] = prob if prob >= 0.5 else (1.0 - prob)
            probabilities[q_name] = {"true": prob, "false": 1.0 - prob}

            if prop_type == "boolean":
                result[q_name] = prob >= 0.5
            elif prop_enum and any(str(e).upper() in ("YES", "NO") for e in prop_enum):
                yes_token = next((e for e in prop_enum if str(e).upper() == "YES"), "YES")
                no_token = next((e for e in prop_enum if str(e).upper() == "NO"), "NO")
                result[q_name] = yes_token if prob >= 0.5 else no_token
            elif prop_type in ("number", "float"):
                result[q_name] = prob
            else:
                result[q_name] = "YES" if prob >= 0.5 else "NO"

        elif isinstance(ans, ChoiceAnswer):
            result[q_name] = ans.choice
            conf = getattr(ans, "confidence", 1.0)
            confidences[q_name] = float(conf)
            probabilities[q_name] = getattr(ans, "probabilities", {})

        elif isinstance(ans, ScoreAnswer):
            score_val = float(ans.score)
            conf = getattr(ans, "confidence", 1.0)
            confidences[q_name] = float(conf)
            probabilities[q_name] = getattr(ans, "probabilities", {})
            if prop_type == "integer":
                result[q_name] = round(score_val)
            else:
                result[q_name] = score_val

    if confidences:
        overall_confidence = min(confidences.values())

    bias_map = {}
    for k, v in list(result.items()):
        if k.startswith("bias_"):
            cur = k.replace("bias_", "").upper()
            bias_map[cur] = str(v).lower()
    if bias_map:
        result["currency_bias"] = bias_map
        if "agreement_pct" not in result:
            if confidences:
                bias_confs = [confidences.get(f"bias_{c.upper()}", 0.0) for c in bias_map]
                result["agreement_pct"] = round((sum(bias_confs) / len(bias_confs)) * 100, 1)
                result["flagged_currencies"] = [c for c in bias_map if confidences.get(f"bias_{c.upper()}", 0.0) < 0.60]
            else:
                result["agreement_pct"] = 0.0
                result["flagged_currencies"] = list(bias_map.keys())

    result["_confidence"] = overall_confidence
    result["_confidences"] = confidences
    result["_probabilities"] = probabilities
    result["_is_high_confidence"] = overall_confidence >= default_confidence_threshold
    result["_jev_model"] = response.model

    return result


def is_high_confidence(result: dict[str, Any], min_confidence: float = 0.70) -> bool:
    """Helper to check if a Jev result satisfies a confidence threshold."""
    if not isinstance(result, dict):
        return False
    conf = result.get("_confidence", 1.0)
    return float(conf) >= min_confidence


__all__ = [
    "Choice",
    "ChoiceAnswer",
    "Noul",
    "NoulAnswer",
    "Score",
    "ScoreAnswer",
    "SystemOneResponse",
    "_DATA_POINT_REGEX",
    "_MONIKA_ASSETS",
    "build_adjudication_questions",
    "build_adversarial_check_questions",
    "build_aggressive_risk_questions",
    "build_confluence_gate_questions",
    "build_conservative_risk_questions",
    "build_debate_evaluator_questions",
    "build_digest_consistency_questions",
    "build_exit_prescreen_questions",
    "build_exit_review_prescreen",
    "build_fundamental_verifier_questions",
    "build_macro_bias_questions",
    "build_news_classification_questions",
    "build_news_classification_verify_questions",
    "build_news_realtime_questions",
    "build_pattern_context_questions",
    "build_position_guard_questions",
    "build_position_guardian_questions",
    "build_prescreen_questions",
    "build_realtime_news_questions",
    "build_risk_gate_aggressive_questions",
    "build_risk_gate_conservative_questions",
    "build_risk_gate_neutral_questions",
    "build_scenario_branch_questions",
    "build_session_timing_questions",
    "build_shadow_check_questions",
    "build_telegram_intent_questions",
    "build_thinking_tier_questions",
    "build_trade_risk_questions",
    "build_trigger_validator_questions",
    "classify_news_batch_with_jev",
    "is_high_confidence",
    "jev_questions_to_schema",
    "list_to_jev_questions",
    "parse_jev_response_to_dict",
    "schema_to_jev_questions",
]
