"""
Decision Model Primitives & Question Builders for Quantitative Trading Agent.

Bridges existing JSON schemas and agent workflows into structured Decision Model
primitives (Choice, Score, Noul, Box).
"""

from collections.abc import Mapping, Sequence
import logging
import math
from typing import Any, Union

import msgspec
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


class BoxAnswer(msgspec.Struct, frozen=True, kw_only=True):
    """Spatial/interval bounding-box answer emitted by Jev 1.14 `box` primitive."""

    box: Any
    confidence: float = 1.0
    label: str = ""


class RichNoulAnswer(NoulAnswer, frozen=True, kw_only=True):
    """NoulAnswer extension preserving provider-native confidence when emitted."""

    confidence: float | None = None


class RichDecisionResponse(DecisionResponse, frozen=True, kw_only=True):
    """SystemOneResponse extension retaining parsed `box` primitive answers."""

    boxes: dict[str, BoxAnswer] = msgspec.field(default_factory=dict)


def safe_finite_float(value: Any) -> float | None:
    """Return finite float for numeric/string scalars while rejecting bool/NaN/Inf."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        parsed = float(value)
    except TypeError, ValueError:
        return None
    return parsed if math.isfinite(parsed) else None


def extract_binary_prob(
    result: Mapping[str, Any] | None,
    key: str,
    *,
    default_if_true: float = 0.85,
    default_if_false: float = 0.15,
) -> float | None:
    """Extract scalar probability for `key` from `_noul_probs` or fall back to boolean encoding."""
    if not isinstance(result, Mapping):
        return None
    noul_probs = result.get("_noul_probs")
    if isinstance(noul_probs, Mapping) and key in noul_probs:
        rp = noul_probs[key]
        if not isinstance(rp, bool) and isinstance(rp, (int, float)) and math.isfinite(float(rp)):
            return max(0.0, min(1.0, float(rp)))
    if key not in result or result.get(key) is None:
        return None
    val = result.get(key)
    if isinstance(val, str) and val.strip().lower() == "indeterminate":
        return 0.5
    if not isinstance(val, bool) and isinstance(val, (int, float)) and math.isfinite(float(val)):
        return max(0.0, min(1.0, float(val)))
    return default_if_true if parse_noul_bool(val, default=False) else default_if_false


def parse_noul_bool(val: Any, default: bool = False) -> bool:
    """Safely parse boolean/Noul values without treating string 'NO' as truthy."""
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        f_val = float(val)
        return (f_val >= 0.5) if math.isfinite(f_val) else default
    if isinstance(val, str):
        low = val.strip().lower()
        if low in ("true", "yes", "1", "y"):
            return True
        if low in ("false", "no", "0", "n", ""):
            return False
    return default


def shannon_entropy(probs: Sequence[float] | Mapping[Any, float]) -> float:
    """Compute base-2 Shannon entropy (bits) over a probability distribution."""
    raw_vals = list(probs.values()) if isinstance(probs, Mapping) else list(probs)
    clean_vals: list[float] = []
    for p in raw_vals:
        if isinstance(p, (int, float)) and not isinstance(p, bool) and math.isfinite(float(p)) and float(p) > 0.0:
            clean_vals.append(float(p))
    total = sum(clean_vals)
    if total <= 0.0:
        return 0.0
    h = 0.0
    for p in clean_vals:
        pn = p / total
        if pn > 1e-12:
            h -= pn * math.log2(pn)
    return h


def score_distribution_stats(probs_map: Mapping[Any, float] | None) -> tuple[float, float, bool]:
    """Compute (expected_score, std_dev, is_bimodal) from a Score probabilities map."""
    if not probs_map:
        return 0.0, 0.0, False
    items: list[tuple[float, float]] = []
    for k, v in probs_map.items():
        if isinstance(k, bool) or isinstance(v, bool):
            continue
        try:
            kf = float(k)
            vf = float(v)
        except ValueError, TypeError:
            continue
        if math.isfinite(kf) and math.isfinite(vf) and vf > 0.0:
            items.append((kf, vf))
    total = sum(p for _, p in items)
    if total <= 0.0:
        return 0.0, 0.0, False
    norm = [(x, p / total) for x, p in items]
    mean = sum(x * p for x, p in norm)
    var = sum(((x - mean) ** 2) * p for x, p in norm)
    std = math.sqrt(max(0.0, var))
    xs = [x for x, _ in norm]
    lo_x, hi_x = min(xs), max(xs)
    span = hi_x - lo_x
    p_low = sum(p for x, p in norm if x <= lo_x + 0.25 * span)
    p_high = sum(p for x, p in norm if x >= hi_x - 0.25 * span)
    is_bimodal = span >= 2.0 and p_low >= 0.25 and p_high >= 0.25
    return mean, std, is_bimodal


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
    allow_indeterminate: bool = False,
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
            if allow_indeterminate and "indeterminate" not in {str(o).lower() for o in opts}:
                opts.append("indeterminate")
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
                if allow_indeterminate and "indeterminate" not in {str(o).lower() for o in opts}:
                    opts.append("indeterminate")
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


def _record_box_answer(
    q_name: str,
    box_ans: BoxAnswer,
    result: dict[str, Any],
    confidences: dict[str, float],
    probabilities: dict[str, Any],
) -> None:
    result[q_name] = box_ans.box
    conf = float(box_ans.confidence)
    confidences[q_name] = conf
    probabilities[q_name] = {"box": box_ans.box, "confidence": conf}


def parse_decision_response_to_dict(
    response: DecisionResponse,
    schema: dict | None = None,
    default_confidence_threshold: float = 0.7,
    primary_keys: Sequence[str] | None = None,
) -> dict[str, Any]:
    """
    Transforms a DecisionResponse into the standard dict expected by classify_json callers.
    Preserves confidence scores, Noul probabilities, entropies, Score spread/bimodality,
    and optional primary_keys confidence aggregation under metadata keys.
    """
    result: dict[str, Any] = {}
    confidences: dict[str, float] = {}
    probabilities: dict[str, Any] = {}
    noul_probs: dict[str, float] = {}
    entropies: dict[str, float] = {}
    score_stds: dict[str, float] = {}
    bimodal_questions: list[str] = []
    overall_confidence: float = 0.0

    properties = (schema or {}).get("properties", {}) if isinstance(schema, dict) else {}

    for q_name, ans in response.answers.items():
        prop_spec = properties.get(q_name, {})
        prop_type = prop_spec.get("type")
        prop_enum = prop_spec.get("enum", [])

        if isinstance(ans, NoulAnswer):
            prob = float(ans.noul)
            noul_probs[q_name] = prob
            native_conf = getattr(ans, "confidence", None)
            if (
                isinstance(native_conf, (int, float))
                and not isinstance(native_conf, bool)
                and math.isfinite(float(native_conf))
            ):
                confidences[q_name] = float(native_conf)
            else:
                confidences[q_name] = prob if prob >= 0.5 else (1.0 - prob)
            probabilities[q_name] = {"true": prob, "false": 1.0 - prob}
            entropies[q_name] = shannon_entropy([prob, 1.0 - prob])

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
            probs_map = getattr(ans, "probabilities", {}) or {}
            probabilities[q_name] = probs_map
            entropies[q_name] = shannon_entropy(probs_map) if probs_map else 0.0

        elif isinstance(ans, ScoreAnswer):
            score_val = float(ans.score)
            conf = getattr(ans, "confidence", 1.0)
            confidences[q_name] = float(conf)
            probs_map = getattr(ans, "probabilities", {}) or {}
            probabilities[q_name] = probs_map
            entropies[q_name] = shannon_entropy(probs_map) if probs_map else 0.0
            _exp, std_dev, is_bimodal = score_distribution_stats(probs_map)
            score_stds[q_name] = std_dev
            if is_bimodal:
                bimodal_questions.append(q_name)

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

        elif isinstance(ans, BoxAnswer):
            _record_box_answer(q_name, ans, result, confidences, probabilities)

    extra_boxes = getattr(response, "boxes", None)
    if isinstance(extra_boxes, Mapping):
        for q_name, box_ans in extra_boxes.items():
            if isinstance(box_ans, BoxAnswer):
                _record_box_answer(str(q_name), box_ans, result, confidences, probabilities)

    if confidences:
        if primary_keys:
            pk_set = set(primary_keys)
            selected = [v for k, v in confidences.items() if k in pk_set]
            target_confs = selected if selected else list(confidences.values())
        else:
            target_confs = list(confidences.values())
        overall_confidence = min(target_confs)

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
    result["_noul_probs"] = noul_probs
    result["_entropies"] = entropies
    result["_score_stds"] = score_stds
    result["_bimodal_questions"] = bimodal_questions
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


def _with_indeterminate_option(crit_map: dict[str, str], allow_indeterminate: bool) -> dict[str, str]:
    if allow_indeterminate and "indeterminate" not in {k.lower() for k in crit_map}:
        updated = dict(crit_map)
        updated["indeterminate"] = "Evidence is genuinely ambiguous, conflicting, or insufficient to determine"
        return updated
    return crit_map


def normalize_decisions_questions(
    questions: Mapping[str, Any],
    *,
    fold_noul_criteria: bool = False,
    strict: bool = False,
    allow_indeterminate: bool = False,
) -> dict[str, dict[str, Any]]:
    """Normalize TypeSafe SDK objects or dicts into wire-ready Decisions API question maps.

    When fold_noul_criteria=True (Google Gemini Decisions API), Noul true/false criteria are
    folded into `instructions` and the `criteria` field is omitted to satisfy v1beta/decisions.
    When allow_indeterminate=True, choice questions gain an explicit `indeterminate` abstention
    option when absent to prevent forced choice collapse under ambiguity.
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
                crit_map = _with_indeterminate_option(crit_map, allow_indeterminate)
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
            crit_map = _with_indeterminate_option(
                {str(k): str(v) for k, v in (q_val.criteria or {}).items()},
                allow_indeterminate,
            )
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
                raw_obj_crit = getattr(q_val, "criteria")
                if q_type == "choice" and isinstance(raw_obj_crit, Mapping):
                    entry["criteria"] = _with_indeterminate_option(
                        {str(k): str(v) for k, v in raw_obj_crit.items()},
                        allow_indeterminate,
                    )
                else:
                    entry["criteria"] = raw_obj_crit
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
    boxes: dict[str, BoxAnswer] = {}
    for q_name, ans in raw_answers.items():
        if not isinstance(ans, Mapping):
            continue
        if "type" in ans and ans.get("type"):
            a_type = str(ans.get("type")).strip().lower()
        elif "choice" in ans:
            a_type = "choice"
        elif "score" in ans:
            a_type = "score"
        elif "box" in ans:
            a_type = "box"
        else:
            a_type = "noul"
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
        elif a_type == "box":
            boxes[str(q_name)] = BoxAnswer(
                box=ans.get("box"),
                confidence=float(ans.get("confidence", 1.0)),
                label=str(ans.get("label", "") or ""),
            )
        else:
            raw_noul = ans.get("noul", 0.5)
            if isinstance(raw_noul, (str, bool)):
                prob = 1.0 if parse_noul_bool(raw_noul, default=False) else 0.0
            else:
                prob = float(raw_noul)
            raw_conf = ans.get("confidence")
            noul_conf = (
                float(raw_conf)
                if isinstance(raw_conf, (int, float))
                and not isinstance(raw_conf, bool)
                and math.isfinite(float(raw_conf))
                else None
            )
            answers[str(q_name)] = RichNoulAnswer(noul=prob, confidence=noul_conf)

    usage_data = data.get("usage")
    if not isinstance(usage_data, Mapping):
        usage_data = {}
    in_tok = int(usage_data.get("total_input_tokens", usage_data.get("input_tokens", 0)) or 0)
    out_tok = int(usage_data.get("total_output_tokens", usage_data.get("output_tokens", 0)) or 0)
    model_str = str(data.get("model") or default_model)
    usage_obj = Usage(input_tokens=in_tok, output_tokens=out_tok)
    if boxes:
        return RichDecisionResponse(model=model_str, answers=answers, usage=usage_obj, boxes=boxes)
    return DecisionResponse(model=model_str, answers=answers, usage=usage_obj)


def is_high_confidence(result: dict[str, Any], min_confidence: float = 0.70) -> bool:
    """Helper to check if a Decision Model result satisfies a confidence threshold."""
    if not isinstance(result, dict):
        return False
    conf = result.get("_confidence", 1.0)
    return float(conf) >= min_confidence


__all__ = [
    "BoxAnswer",
    "Choice",
    "ChoiceAnswer",
    "DecisionResponse",
    "Noul",
    "NoulAnswer",
    "RichDecisionResponse",
    "RichNoulAnswer",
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
    "extract_binary_prob",
    "is_high_confidence",
    "list_to_decision_questions",
    "normalize_decisions_questions",
    "parse_decision_response_to_dict",
    "parse_decisions_json_response",
    "parse_noul_bool",
    "safe_finite_float",
    "schema_to_decision_questions",
    "score_distribution_stats",
    "shannon_entropy",
]
