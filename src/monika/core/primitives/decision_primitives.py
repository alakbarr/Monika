"""
Decision Model Primitives & Question Builders for Quantitative Trading Agent.

Bridges existing JSON schemas and agent workflows into structured Decision Model
primitives (Choice, Score, Noul).
"""

from collections.abc import Mapping
import logging
from typing import Any, Union

from typesafe_sdk import (
    Choice,
    ChoiceAnswer,
    Noul,
    NoulAnswer,
    Score,
    ScoreAnswer,
    SystemOneResponse as DecisionResponse,
    Usage,
)

from monika.core.primitives._decision_batch import (
    _DATA_POINT_REGEX,
    _MONIKA_ASSETS,
    classify_news_batch_with_decision_model,
)
from monika.core.primitives._decision_builders_core import (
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
from monika.core.primitives._decision_builders_risk import (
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

logger = logging.getLogger("TradingAgent.DecisionPrimitives")


def schema_to_decision_questions(schema: dict, base_prompt: str = "") -> dict[str, Union[Choice, Score, Noul]]:
    """
    Dynamically converts a JSON Schema (commonly passed to classify_json)
    into a dictionary of Decision Model Questions (Choice, Score, Noul).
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


def decision_questions_to_schema(
    questions: Mapping[str, Any],
    *,
    include_reasoning_trace: bool = False,
) -> dict:
    """
    Reverse schema synthesis: transforms a dictionary of Decision Model Questions (Choice, Score, Noul)
    into a strictly validated JSON Schema suitable for fallback Generation Models (Gemini, Groq, Anthropic).

    When include_reasoning_trace=True (used for Generation Model thinking=0 / COMPACT fallbacks),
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


def list_to_decision_questions(questions_list: list) -> dict[str, Union[Choice, Score, Noul]]:
    """Convert a list of question specifications into a dictionary of Decision Model Questions."""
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


def parse_decision_response_to_dict(
    response: DecisionResponse, schema: dict | None = None, default_confidence_threshold: float = 0.7
) -> dict[str, Any]:
    """
    Transforms a DecisionResponse into the standard dict expected by classify_json callers.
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
            min_v = prop_spec.get("minimum")
            max_v = prop_spec.get("maximum")
            legend = getattr(ans, "legend", None)
            if (
                isinstance(min_v, (int, float))
                and not isinstance(min_v, bool)
                and min_v >= 1
                and isinstance(legend, Mapping)
                and 0 in legend
            ):
                score_val = score_val + float(min_v)
                if isinstance(max_v, (int, float)) and not isinstance(max_v, bool):
                    score_val = min(float(max_v), score_val)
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
            bias_confs = [confidences.get(f"bias_{c.upper()}", 0.0) for c in bias_map]
            result["agreement_pct"] = round((sum(bias_confs) / len(bias_confs)) * 100, 1)
            result["flagged_currencies"] = [c for c in bias_map if confidences.get(f"bias_{c.upper()}", 0.0) < 0.60]

    result["_confidence"] = overall_confidence
    result["_confidences"] = confidences
    result["_probabilities"] = probabilities
    result["_is_high_confidence"] = overall_confidence >= default_confidence_threshold
    result["_decision_model"] = response.model

    return result


def _extract_noul_criteria_pair(criteria: Any) -> tuple[str | None, str | None]:
    """Extract (true_desc, false_desc) from dict or typesafe_sdk NoulCriteria safely."""
    if criteria is None:
        return None, None
    if isinstance(criteria, Mapping):
        t_val = criteria.get("true")
        f_val = criteria.get("false")
    else:
        t_val = getattr(criteria, "true", None)
        f_val = getattr(criteria, "false", None)

    def _clean(val: Any) -> str | None:
        if val is None or isinstance(val, bool):
            return None
        cls_name = type(val).__name__.lower()
        if cls_name in ("unset", "omit", "notgiven"):
            return None
        s = str(val).strip()
        return s or None

    return _clean(t_val), _clean(f_val)


def normalize_decisions_questions(
    questions: Mapping[str, Any],
    *,
    fold_noul_criteria: bool = False,
    strict: bool = False,
) -> dict[str, dict[str, Any]]:
    """Normalize TypeSafe SDK objects or dicts into wire-ready Decisions API question maps.

    When fold_noul_criteria=True (Google Gemini Decisions API), Noul true/false criteria are
    folded into `instructions` and the `criteria` field is omitted to satisfy v1beta/decisions.
    """
    normalized: dict[str, dict[str, Any]] = {}
    for q_name, q_val in questions.items():
        if isinstance(q_val, Mapping):
            raw_type = str(q_val.get("type", "noul")).strip().lower()
            instr = str(q_val.get("instructions") or q_val.get("description") or f"Evaluate {q_name}").strip()
            if raw_type == "choice":
                raw_crit = q_val.get("criteria")
                if not isinstance(raw_crit, Mapping):
                    opts = q_val.get("choices") or q_val.get("options") or []
                    crit_map = {str(c): str(c) for c in opts}
                else:
                    crit_map = {str(k): str(v) for k, v in raw_crit.items()}
                if strict and len(crit_map) < 2:
                    raise ValueError(f"Decision choice question '{q_name}' requires at least 2 criteria options.")
                normalized[q_name] = {"type": "choice", "instructions": instr, "criteria": crit_map}
            elif raw_type == "score":
                raw_crit = q_val.get("criteria")
                if isinstance(raw_crit, Mapping):
                    try:
                        ordered_items = sorted(raw_crit.items(), key=lambda kv: int(kv[0]))
                    except ValueError, TypeError:
                        ordered_items = list(raw_crit.items())
                    crit_list = [str(v).strip() for _, v in ordered_items if str(v).strip()]
                elif isinstance(raw_crit, (list, tuple)):
                    crit_list = [str(v).strip() for v in raw_crit if str(v).strip()]
                else:
                    rng = q_val.get("range")
                    if isinstance(rng, (list, tuple)) and len(rng) == 2:
                        crit_list = [f"Level {i}" for i in range(int(rng[0]), int(rng[1]) + 1)]
                    else:
                        crit_list = []
                if strict and len(crit_list) < 2:
                    raise ValueError(f"Decision score question '{q_name}' requires at least 2 rubric levels.")
                normalized[q_name] = {"type": "score", "instructions": instr, "criteria": crit_list}
            else:
                if fold_noul_criteria:
                    t_desc, f_desc = _extract_noul_criteria_pair(q_val.get("criteria"))
                    if t_desc or f_desc:
                        parts = [instr]
                        if t_desc:
                            parts.append(f"- True/Yes criteria: {t_desc}")
                        if f_desc:
                            parts.append(f"- False/No criteria: {f_desc}")
                        instr = "\n".join(parts)
                normalized[q_name] = {"type": "noul", "instructions": instr}
        elif isinstance(q_val, Choice):
            crit_map = {str(k): str(v) for k, v in (q_val.criteria or {}).items()}
            if strict and len(crit_map) < 2:
                raise ValueError(f"Decision choice question '{q_name}' requires at least 2 criteria options.")
            normalized[q_name] = {
                "type": "choice",
                "instructions": str(q_val.instructions),
                "criteria": crit_map,
            }
        elif isinstance(q_val, Score):
            raw_crit = q_val.criteria
            if isinstance(raw_crit, Mapping):
                try:
                    ordered_items = sorted(raw_crit.items(), key=lambda kv: int(kv[0]))
                except ValueError, TypeError:
                    ordered_items = list(raw_crit.items())
                crit_list = [str(v).strip() for _, v in ordered_items if str(v).strip()]
            else:
                crit_list = [str(v).strip() for v in (raw_crit or []) if str(v).strip()]
            if strict and len(crit_list) < 2:
                raise ValueError(f"Decision score question '{q_name}' requires at least 2 rubric levels.")
            normalized[q_name] = {
                "type": "score",
                "instructions": str(q_val.instructions),
                "criteria": crit_list,
            }
        elif isinstance(q_val, Noul):
            instr = str(q_val.instructions)
            if fold_noul_criteria:
                t_desc, f_desc = _extract_noul_criteria_pair(getattr(q_val, "criteria", None))
                if t_desc or f_desc:
                    parts = [instr]
                    if t_desc:
                        parts.append(f"- True/Yes criteria: {t_desc}")
                    if f_desc:
                        parts.append(f"- False/No criteria: {f_desc}")
                    instr = "\n".join(parts)
            normalized[q_name] = {"type": "noul", "instructions": instr}
        elif hasattr(q_val, "instructions"):
            q_type = str(getattr(q_val, "type", "choice" if hasattr(q_val, "criteria") else "noul")).lower()
            instr = str(getattr(q_val, "instructions", f"Evaluate {q_name}"))
            entry: dict[str, Any] = {"type": q_type, "instructions": instr}
            if q_type != "noul" and hasattr(q_val, "criteria"):
                entry["criteria"] = getattr(q_val, "criteria")
            normalized[q_name] = entry
        else:
            normalized[q_name] = {"type": "noul", "instructions": str(q_val)}
    return normalized


def parse_decisions_json_response(
    data: Mapping[str, Any],
    *,
    default_model: str,
) -> DecisionResponse:
    """Parse Google / OpenRouter Decisions API JSON into a canonical DecisionResponse."""
    raw_answers = data.get("answers")
    if not isinstance(raw_answers, Mapping):
        raise ValueError("Decisions API response missing valid 'answers' object.")

    answers: dict[str, Union[ChoiceAnswer, ScoreAnswer, NoulAnswer]] = {}
    for q_name, ans in raw_answers.items():
        if not isinstance(ans, Mapping):
            continue
        a_type = str(ans.get("type", "noul")).strip().lower()
        if a_type == "choice":
            raw_probs = ans.get("probabilities") or {}
            probs_str = {str(k): float(v) for k, v in raw_probs.items()} if isinstance(raw_probs, Mapping) else {}
            answers[str(q_name)] = ChoiceAnswer(
                choice=str(ans.get("choice", "")),
                confidence=float(ans.get("confidence", 1.0)),
                probabilities=probs_str,
            )
        elif a_type == "score":
            raw_legend = ans.get("legend") or {}
            raw_probs = ans.get("probabilities") or {}
            legend_int: dict[int, str | dict[str, Any] | list[Any]] = {}
            if isinstance(raw_legend, Mapping):
                for lk, lv in raw_legend.items():
                    try:
                        legend_int[int(lk)] = str(lv)
                    except ValueError, TypeError:
                        continue
            probs_int: dict[int, float] = {}
            if isinstance(raw_probs, Mapping):
                for pk, pv in raw_probs.items():
                    try:
                        probs_int[int(pk)] = float(pv)
                    except ValueError, TypeError:
                        continue
            answers[str(q_name)] = ScoreAnswer(
                score=float(ans.get("score", 0.0)),
                confidence=float(ans.get("confidence", 1.0)),
                legend=legend_int,
                probabilities=probs_int,
            )
        else:
            prob = float(ans.get("noul", 0.5))
            answers[str(q_name)] = NoulAnswer(noul=prob)

    usage_data = data.get("usage")
    if not isinstance(usage_data, Mapping):
        usage_data = {}
    in_tok = int(usage_data.get("total_input_tokens", usage_data.get("input_tokens", 0)) or 0)
    out_tok = int(usage_data.get("total_output_tokens", usage_data.get("output_tokens", 0)) or 0)
    return DecisionResponse(
        model=str(data.get("model") or default_model),
        answers=answers,
        usage=Usage(input_tokens=in_tok, output_tokens=out_tok),
    )


def is_high_confidence(result: dict[str, Any], min_confidence: float = 0.70) -> bool:
    """Helper to check if a Decision Model result satisfies a confidence threshold."""
    if not isinstance(result, dict):
        return False
    conf = result.get("_confidence", 1.0)
    return float(conf) >= min_confidence


__all__ = [
    "Choice",
    "ChoiceAnswer",
    "DecisionResponse",
    "Noul",
    "NoulAnswer",
    "Score",
    "ScoreAnswer",
    "Usage",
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
    "classify_news_batch_with_decision_model",
    "decision_questions_to_schema",
    "is_high_confidence",
    "list_to_decision_questions",
    "normalize_decisions_questions",
    "parse_decision_response_to_dict",
    "parse_decisions_json_response",
    "schema_to_decision_questions",
]
