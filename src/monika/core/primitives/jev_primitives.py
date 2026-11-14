"""
TypeSafe Jev Primitives & Question Builders for Quantitative Trading Agent.

Bridges existing JSON schemas and agent workflows into TypeSafe Jev System One
decision primitives (Choice, Score, Noul).
"""

import logging
import re
from typing import Any, Dict, List, Optional, Union

from typesafe_sdk import Choice, ChoiceAnswer, Noul, NoulAnswer, Score, ScoreAnswer, SystemOneResponse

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
            # Build 2-5 level criteria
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
            # Simple binary confirmation
            questions[prop_name] = Noul(instructions=f"Is {desc} applicable?")

    return questions


from collections.abc import Mapping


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

            # Type coercion based on expected schema
            if prop_type == "boolean":
                result[q_name] = prob >= 0.5
            elif prop_enum and any(str(e).upper() in ("YES", "NO") for e in prop_enum):
                # Match casing of schema enum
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

    # Reassemble currency_bias dict if bias_* questions were generated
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


# ==============================================================================
# Specialized Domain Question Builders
# ==============================================================================


def build_news_classification_questions() -> dict[str, Union[Choice, Score, Noul]]:
    """
    Speculative fan-out question set for financial news categorization & market impact.
    Single parallel pass answering 4 core dimensions.
    """
    return {
        "impact": Choice(
            instructions="What is the market impact level of this financial news item for forex and commodities trading?",
            criteria={
                "BREAKING": "Immediate market-moving shock: unexpected rate hike/cut, surprise emergency central bank statement, severe geopolitical escalation, flash crash, war/sanction announcement",
                "HIGH": "Scheduled top-tier data deviating significantly from consensus (CPI, NFP, GDP), major central bank policy speech with new policy shift",
                "MEDIUM": "Moderate economic release within consensus range, secondary macroeconomic data, standard corporate or commodity news",
                "LOW": "Routine market commentary, minor statistics, expected speeches with no new policy signaling",
                "NOISE": "Opinion pieces, previews, general recaps, unrelated political commentary, or stale rehashed news",
            },
        ),
        "urgency_score": Score(
            instructions="Rate urgency for immediate trading desk response on a 5-point scale",
            criteria=[
                "No urgency — ignore or archive",
                "Low urgency — informative background context",
                "Moderate urgency — incorporate into next scheduled analysis cycle",
                "High urgency — prompt targeted re-analysis of affected currency pairs",
                "Critical emergency — immediate position protection and emergency evaluation required",
            ],
        ),
        "is_fresh_catalyst": Noul(
            instructions="Does this news introduce a genuinely new market catalyst deviating from baseline expectations?",
            criteria={
                "true": "New surprise event, escalation, unexpected data deviation, fresh policy stance",
                "false": "Repetition, stale news, opinion, preview of upcoming scheduled event, already known situation",
            },
        ),
        "is_deescalation": Noul(
            instructions="Does this news item represent a de-escalation of active market tension (e.g., ceasefire, tariff pause, diplomatic accord)?",
            criteria={
                "true": "Tension relief, ceasefire, negotiation progress, tariff exemption or rollback",
                "false": "Continuation, escalation, new dispute, or unrelated to active geopolitical/economic conflicts",
            },
        ),
    }


def build_prescreen_questions(symbol: str = "") -> dict[str, Union[Noul, Score]]:
    """
    Fast prescreen check determining whether an asset setup warrants full Stage 2 analysis.
    """
    return {
        "decision": Noul(
            instructions="Should we proceed with full Stage 2 deep analysis for the target symbol right now?",
            criteria={
                "true": "Market is open, volatility/VIX is manageable, price is near actionable support/resistance or clear technical setup exists",
                "false": "Risk is paused, market closed for this asset, ADX dead/flat, VIX extreme (>35), or no setup nearby",
            },
        ),
        "opportunity_score": Score(
            instructions="Rate the immediate setup quality and opportunity for the target symbol",
            criteria=[
                "Dead / unpromising — avoid analyzing",
                "Marginal — only analyze if spare compute available",
                "Standard — ordinary viable setup for standard cycle",
                "High priority — strong confluence near key level",
                "Exceptional — prime high-conviction setup",
            ],
        ),
    }


def build_shadow_check_questions() -> dict[str, Union[Noul, Score]]:
    """
    Shadow consistency and hallucination detection questions for Stage 1 fundamental briefs.
    Decomposes macro validity checks into atomic snap judgments.
    """
    return {
        "is_internally_consistent": Noul(
            instructions="Is the fundamental analysis free of contradictory statements between macro assumptions and conclusions?"
        ),
        "cites_specific_numbers": Noul(
            instructions="Does the brief cite specific numeric data points (GDP %, interest rates, CPI numbers)?"
        ),
        "tone_matches_data": Noul(instructions="Is the narrative tone consistent with the data direction described?"),
        "rate_direction_consistent": Noul(
            instructions="Is the stated interest rate direction consistent with the central bank stance described?"
        ),
        "has_data_hallucination": Noul(
            instructions="Does the brief cite specific macroeconomic data points, percentages, or rate numbers that contradict provided reality baseline?"
        ),
        "quality_score": Score(
            instructions="Rate overall analytic quality and reasoning coherence",
            criteria=[
                "Flawed or contradictory",
                "Acceptable but lacks grounding",
                "Sound analysis with good evidence",
                "Exceptional, rigorous macroeconomic synthesis",
            ],
        ),
    }


def build_macro_bias_questions() -> dict[str, Union[Choice, Score]]:
    """
    Directional bias snap judgment questions for currency and commodity baskets.
    Used by stage1_shadow_check and quick consistency gates.
    """
    questions: dict[str, Union[Choice, Score]] = {}
    for cur in ("USD", "EUR", "GBP", "JPY", "AUD", "XAU"):
        questions[f"bias_{cur}"] = Choice(
            instructions=f"Directional bias for {cur} based on current macroeconomic context:",
            criteria={
                "bullish": f"Bullish / Strengthening {cur}",
                "bearish": f"Bearish / Weakening {cur}",
                "neutral": f"Neutral / Ranging / Mixed {cur}",
            },
        )
    questions["confidence"] = Score(
        instructions="Rate confidence in these macroeconomic directional biases",
        criteria=[
            "Low confidence / high uncertainty",
            "Moderate confidence / mixed signals",
            "Clear directional conviction",
            "Very high conviction backed by decisive macro data",
        ],
    )
    return questions


def build_adjudication_questions() -> dict[str, Union[Choice, Noul, Score]]:
    """
    Verification questions for Stage 2 specialist debate adjudication.
    Directly aligns with ADJUDICATION_VERIFY_SCHEMA while maintaining backwards compatibility.
    """
    return {
        "adjudication_rule_correctly_applied": Noul(
            instructions="Check if the final decision respects the institutional synergy (UNCROWDED_INSTITUTIONAL_SYNERGY where Technical==Macro overrules contrarian Sentiment with 0.7x weight), anti-crowding (CROWDED_TECH_SENT_TRAP_VS_MACRO and CROWDED_UNANIMOUS_EXHAUSTION), H4 Dealing Range extremes (DISCOUNT <= 0.38 / PREMIUM >= 0.62), and execution constraints of the Adjudication Framework.",
            criteria={
                "true": "Decision properly follows framework rules (Uncrowded Institutional Synergy Technical==Macro over Sentiment valid, Crowded Tech+Sent trap vs Macro override valid, H4 Dealing Range extreme DISCOUNT <= 0.38 / PREMIUM >= 0.62 override valid, conditional wait for pullbacks/crowding/confluence valid)",
                "false": "Decision violates framework without valid synergy, dealing range extreme, or timing justification",
            },
        ),
        "expected_outcome_per_rules": Choice(
            instructions="Based on the institutional synergy rules, dealing range position, and confluence, what is the expected outcome per rules?",
            criteria={
                "buy": "Technical+Macro bullish synergy (or Discount <= 0.38 accumulation override) and confluence threshold met",
                "sell": "Technical+Macro bearish synergy (or Premium >= 0.62 distribution override) and confluence threshold met",
                "wait": "Specialists mixed/neutral, Crowded Unanimous Exhaustion, confluence below threshold, or waiting for pullback/retest",
                "avoid": "Conflicting high-conviction signals or extreme risk gate active",
                "ambiguous": "Unclear or insufficient data",
            },
        ),
        "is_conditional_wait": Noul(
            instructions="Is the final decision 'wait' specifically because price is overextended, in Crowded Unanimous Exhaustion, waiting for pullback/retest, or waiting for confluence threshold?",
            criteria={
                "true": "Decision is WAIT due to entry timing, pullback, crowd exhaustion, or confluence threshold",
                "false": "Decision is not wait, or wait is unconditional / unrelated to timing",
            },
        ),
        "verdict": Choice(
            instructions="What is the overall adjudication verdict? Note: Overruling Sentiment when Technical==Macro (UNCROWDED_INSTITUTIONAL_SYNERGY), overruling Tech+Sent against Macro (CROWDED_TECH_SENT_TRAP_VS_MACRO), or overruling stale macro at a deep H4 Dealing Range extreme (DISCOUNT <= 0.38 / PREMIUM >= 0.62) is VALID and must be CONFIRM, never CONTRADICTS_OWN_FRAMEWORK.",
            criteria={
                "CONFIRM": "Decision is consistent with rules, Uncrowded Institutional Synergy, Dealing Range extreme override, or valid conditional wait",
                "FLAG_FOR_REVIEW": "Minor discrepancy or borderline rationale",
                "CONTRADICTS_OWN_FRAMEWORK": "Direct unexplained contradiction of Technical+Macro synergy and spatial bounds without valid execution timing justification",
            },
        ),
        "mismatch_category": Choice(
            instructions="If there is a mismatch or issue, categorize it:",
            criteria={
                "none": "No mismatch, decision is confirmed",
                "directional_conflict": "Decision opposes specialist consensus",
                "ignored_risk_gate": "Risk gate or confluence threshold was ignored",
                "unjustified_thesis": "Decision introduced unmotivated counter-thesis",
            },
        ),
        # Backwards compatibility keys
        "verdict_valid": Noul(
            instructions="Does the debate adjudication appropriately synthesize specialist arguments without ignoring critical risk factors?"
        ),
        "direction_conviction": Choice(
            instructions="What is the overall directional conviction based on the debate synthesis?",
            criteria={
                "BULLISH": "Clear bullish confluence across macro and technicals with acceptable risk",
                "BEARISH": "Clear bearish confluence across macro and technicals with acceptable risk",
                "NEUTRAL_WAIT": "Conflicting signals, high uncertainty, or insufficient risk-reward ratio",
            },
        ),
        "risk_reward_score": Score(
            instructions="Rate proposed risk-reward viability and trade safety",
            criteria=[
                "Unacceptable / high risk of stop run",
                "Marginal R:R",
                "Favorable standard setup (>1.5:1 R:R)",
                "Excellent high-probability asymmetry (>2.5:1 R:R)",
            ],
        ),
    }


def build_realtime_news_questions(open_positions: list[str] | None = None) -> dict[str, Union[Score, Noul]]:
    """
    Instant news evaluation questions for active PositionGuardian & NewsWatcher protection.
    """
    symbols_text = ", ".join(open_positions) if open_positions else "any active forex or commodity pairs"
    return {
        "market_sentiment": Score(
            instructions="Rate immediate market sentiment of this breaking headline",
            criteria=[
                "Strongly Bearish / Risk-Off Panic",
                "Bearish / Risk-Off",
                "Neutral / Mixed",
                "Bullish / Risk-On",
                "Strongly Bullish / Risk-On Euphoria",
            ],
        ),
        "threatens_positions": Noul(
            instructions="Does this headline introduce immediate sharp adverse volatility threat to active open positions specified in state?"
        ),
        "requires_circuit_breaker": Noul(
            instructions="Is this an extreme systemic shock requiring emergency circuit breaker or stop tightening?"
        ),
    }


build_news_realtime_questions = build_realtime_news_questions


def build_fundamental_verifier_questions() -> dict[str, Union[Noul, Score, Choice]]:
    """
    Evaluates internal logical consistency of macro fundamental brief.
    Replaces free-text contradiction strings with 4 atomic Noul contradiction types.
    """
    return {
        "internally_consistent": Noul(
            instructions="Is the macro narrative free of internal contradictions between stated currency biases and reasoning provided?",
            criteria={
                "true": "Narrative tone, currency biases, and risk sentiment all align logically",
                "false": "Contradiction found: e.g. hawkish narrative with bearish USD bias, or risk-on with bullish XAU without specific catalyst",
            },
        ),
        "contradiction_bias_vs_narrative": Noul(
            instructions="Does the narrative tone CONTRADICT any stated currency bias? E.g. hawkish Fed language but USD listed as bearish.",
            criteria={
                "true": "Clear contradiction between narrative direction and at least one currency bias",
                "false": "Narrative tone and currency biases are aligned",
            },
        ),
        "contradiction_risk_vs_bias": Noul(
            instructions="Does the risk_sentiment CONTRADICT the currency biases? E.g. risk-on sentiment but XAU (safe haven) listed bullish without idiosyncratic reason.",
            criteria={
                "true": "Risk sentiment contradicts expected asset class behavior based on biases",
                "false": "Risk sentiment and biases are consistent",
            },
        ),
        "contradiction_confidence_vs_uncertainty": Noul(
            instructions="Is confidence > 0.7 despite the narrative describing significant uncertainty, conflicting data, or heavy hedging?",
            criteria={
                "true": "High confidence stated but narrative reveals substantial uncertainty or caveats",
                "false": "Confidence level is proportionate to narrative certainty",
            },
        ),
        "contradiction_data_vs_conclusion": Noul(
            instructions="Do any specific data points cited in the narrative contradict the directional conclusion drawn from them?",
            criteria={
                "true": "Data points cited lead to a different conclusion than what the narrative claims",
                "false": "Data points and conclusions are logically aligned",
            },
        ),
        "unjustified_confidence": Noul(
            instructions="Is the overall confidence level unjustifiably high given the uncertainty or contradictions in the analysis?",
            criteria={
                "true": "Confidence > 0.7 despite significant hedging language, data gaps, or conflicting signals",
                "false": "Confidence level is proportionate to the strength of evidence presented",
            },
        ),
        "counter_thesis_is_substantive": Noul(
            instructions="Is the strongest_counter_thesis specific, falsifiable, and non-generic?",
            criteria={
                "true": "Counter thesis references specific data threshold or event (e.g. 'If NFP > 250k')",
                "false": "Counter thesis is vague/generic (e.g. 'markets can be unpredictable', 'risks exist')",
            },
        ),
        "verdict": Choice(
            instructions="What is the overall verification verdict for this fundamental brief?",
            criteria={
                "pass": "Analysis is internally consistent, confidence justified, counter thesis is substantive",
                "flag_for_review": "Minor inconsistencies or borderline confidence justification",
                "reject": "Major internal contradiction or unjustified high confidence",
            },
        ),
        "quality_score": Score(
            instructions="Rate the overall analytical rigor and internal coherence of this fundamental brief",
            criteria=[
                "Fundamentally flawed — major contradictions or baseless claims",
                "Acceptable but with notable gaps or minor inconsistencies",
                "Solid analysis with good internal coherence and evidence-backed claims",
                "Excellent — rigorous, consistent, with well-calibrated confidence and specific counter-thesis",
            ],
        ),
    }


def build_news_classification_verify_questions() -> dict[str, Union[Choice, Noul]]:
    """
    Sub-100ms verification and calibration for classified news items.
    Handles High/Medium boundary calibration and Breaking downgrade skeptical check.
    """
    return {
        "impact_correct": Noul(
            instructions="Is the assigned impact level (BREAKING/HIGH/MEDIUM/LOW/NONE) appropriate for this news item?",
            criteria={
                "true": "Impact level matches the actual market-moving potential of this news",
                "false": "Impact level is too high or too low for this news content",
            },
        ),
        "corrected_impact": Choice(
            instructions="What should the correct impact level be?",
            criteria={
                "BREAKING": "Immediate market-moving shock: unexpected central bank action, major geopolitical escalation, black swan",
                "HIGH": "Significant scheduled data beat/miss or policy shift: NFP surprise, rate decision contrary to consensus",
                "MEDIUM": "Notable but within expected range: in-line data, expected guidance, moderate revision",
                "LOW": "Minor commentary or routine update: no immediate market impact expected",
                "NONE": "Noise, opinion, stale rehash, or non-financial content",
            },
        ),
        "currencies_relevant": Noul(instructions="Are the tagged currency pairs actually affected by this news?"),
        "breaking_verdict": Choice(
            instructions="For items classified as BREAKING: should the classification be confirmed or downgraded?",
            criteria={
                "CONFIRM": "Genuinely BREAKING — unexpected, immediate market impact, not pre-scheduled",
                "DOWNGRADE_TO_HIGH": "Important but scheduled/expected — should be HIGH not BREAKING",
                "DOWNGRADE_TO_MEDIUM": "Not market-moving enough — should be MEDIUM at most",
            },
        ),
    }


def build_digest_consistency_questions() -> dict[str, Union[Noul, Score, Choice]]:
    """
    Gating questions for News Digest internal consistency.
    Determines whether expensive LLM reconciliation is needed.
    """
    return {
        "has_contradictions": Noul(
            instructions="Does the news digest contain any internal contradictions between different sections?",
            criteria={
                "true": "Two or more sections make conflicting claims about the same topic, asset, or event",
                "false": "Digest is internally consistent across all sections",
            },
        ),
        "contradiction_severity": Choice(
            instructions="If contradictions exist, what is their severity?",
            criteria={
                "none": "No contradictions detected",
                "minor": "Minor inconsistencies that don't affect trading decisions",
                "material": "Material contradictions that could mislead trading decisions",
            },
        ),
        "captures_key_events": Noul(
            instructions="Does the digest accurately capture the most market-moving events from the news batch?"
        ),
        "bias_balanced": Noul(
            instructions="Is the digest balanced, not overweighting minor news while underweighting major catalysts?"
        ),
        "digest_quality": Score(
            instructions="Rate the overall quality and utility of this news digest for trading decisions",
            criteria=[
                "Poor — misses key events or misleading emphasis",
                "Adequate — covers main events but lacks nuance",
                "Good — accurate prioritization with actionable insights",
                "Excellent — precise, concise, and actionable",
            ],
        ),
    }


def build_position_guard_questions(symbol: str = "", direction: str = "") -> dict[str, Union[Noul, Score]]:
    """
    Real-time position threat assessment questions for PositionGuardian.
    """
    return {
        "adverse_momentum": Noul(
            instructions="Given the current market data and position details in state, is there strong adverse momentum against our open position?",
            criteria={
                "true": "Price moving sharply against position direction, volume increasing, key level broken",
                "false": "Normal fluctuation, consolidation, or favorable momentum",
            },
        ),
        "sl_threat_level": Score(
            instructions="How close is current price action to threatening the stop-loss of the open position?",
            criteria=[
                "Safe — price well within favorable zone",
                "Normal — standard volatility, no immediate concern",
                "Elevated — approaching danger zone, consider trailing stop",
                "Critical — stop-loss under immediate threat, consider defensive action",
            ],
        ),
        "should_tighten_stop": Noul(
            instructions="Based on current volatility and price structure, should the trailing stop for the position be tightened?"
        ),
    }


build_position_guardian_questions = build_position_guard_questions


def build_telegram_intent_questions() -> dict[str, Union[Choice, Noul]]:
    """
    Routes Telegram chat messages to appropriate model tier or direct handler.
    """
    return {
        "intent": Choice(
            instructions="What is the user's primary intent in this Telegram message?",
            criteria={
                "status_check": "User wants to know current system status, portfolio, or positions",
                "trade_command": "User wants to execute, modify, or close a trade",
                "analysis_request": "User wants analysis, market view, or chart review",
                "config_change": "User wants to change settings, risk parameters, or mode",
                "kill_switch": "User wants to stop/pause all trading or emergency shutdown",
                "general_question": "General question about the market or agent capabilities",
                "other": "Unrecognized or ambiguous intent",
            },
        ),
        "model_tier": Choice(
            instructions="What level of LLM processing does this message require?",
            criteria={
                "none": "Can be handled by direct code/database lookup without any LLM — e.g. status, portfolio balance, position list",
                "light": "Simple response — standard chat model sufficient",
                "medium": "Moderate complexity — needs precision for trade commands or config changes",
                "heavy": "Complex analysis or research — needs deep thinking model",
            },
        ),
        "is_urgent": Noul(instructions="Does this message convey urgency or time-sensitivity?"),
        "requires_confirmation": Noul(
            instructions="Does this action require explicit confirmation before execution (e.g., trade execution, kill switch)?"
        ),
    }


def build_risk_gate_neutral_questions(symbol: str = "", direction: str = "") -> dict[str, Union[Score, Noul, Choice]]:
    """
    System One questions for neutral/balanced risk gate evaluation.
    Replaces generative LLM with structured score & confidence gating.
    """
    return {
        "risk_reward_balance": Score(
            instructions="Rate the risk-reward balance of this proposed trade on the target symbol",
            criteria=[
                "Strongly favorable — clear asymmetric opportunity with well-defined risk",
                "Mildly favorable — reasonable setup with acceptable risk parameters",
                "Neutral — no clear edge, risk and reward roughly balanced",
                "Unfavorable — risk outweighs potential reward given current conditions",
            ],
        ),
        "position_sizing_appropriate": Noul(
            instructions="Is the proposed position size appropriate given current portfolio exposure and volatility for the target symbol?",
            criteria={
                "true": "Position size is within acceptable bounds considering portfolio diversification and current volatility",
                "false": "Position size is too large relative to portfolio, or creates dangerous concentration",
            },
        ),
        "timing_acceptable": Noul(
            instructions="Is the timing of this entry on the target symbol acceptable from a balanced risk perspective?",
            criteria={
                "true": "Entry at reasonable price level, not chasing, volatility conditions manageable",
                "false": "Chasing extended move, entering ahead of known high-impact event, or volatile conditions advise waiting",
            },
        ),
        "portfolio_correlation_safe": Noul(
            instructions="Would adding this trade maintain healthy portfolio diversification?",
            criteria={
                "true": "Low correlation with existing positions, adds diversification benefit",
                "false": "High correlation with existing positions, amplifies portfolio risk",
            },
        ),
        "overall_approval": Choice(
            instructions="What is the balanced risk assessment verdict for this proposed trade on the target symbol?",
            criteria={
                "approve": "Risk-reward acceptable, position sizing and timing appropriate — proceed",
                "approve_with_reduced_size": "Generally acceptable but recommend smaller position due to concentration or volatility",
                "reject": "Risk too high from balanced perspective — do not proceed",
                "defer": "Insufficient information or marginal case — escalate to conservative gate",
            },
        ),
    }


build_trade_risk_questions = build_risk_gate_neutral_questions


def build_risk_gate_conservative_questions(
    symbol: str = "", direction: str = ""
) -> dict[str, Union[Score, Noul, Choice]]:
    """
    System One questions for conservative risk evaluation (capital preservation priority).
    """
    return {
        "veto_trade": Noul(
            instructions="Based on worst-case downside risk and tail risk, should this trade on the target symbol be vetoed entirely?",
            criteria={
                "true": "VETO trade: excessive exposure, recent streak loss, high correlation, or extreme downside threat",
                "false": "Do not veto: downside risk is within acceptable parameters",
            },
        ),
        "risk_level": Choice(
            instructions="What is the conservative risk severity level for the proposed trade on the target symbol?",
            criteria={
                "LOW": "Low risk — standard trade with well-protected stop loss",
                "MEDIUM": "Medium risk — moderate volatility or minor concentration concern",
                "HIGH": "High risk — elevated drawdown potential or stretched conditions",
                "CRITICAL": "Critical risk — high probability of severe loss, immediate stop run danger",
            },
        ),
        "recommended_multiplier_bucket": Choice(
            instructions="What position multiplier bucket should conservative risk permit?",
            criteria={
                "ZERO": "0.0x multiplier — complete veto / no trade",
                "MINIMAL": "0.4x multiplier — minimum permitted exposure for elevated risk",
                "STANDARD": "0.7x multiplier — standard defensive sizing",
                "NORMAL": "1.0x multiplier — full normal size (only for exceptional setups)",
            },
        ),
        "capital_protection_priority": Score(
            instructions="Rate the urgency of capital preservation in current market conditions",
            criteria=[
                "Standard conditions — normal capital allocation",
                "Elevated caution — slight risk trimming",
                "Defensive posture — preserve dry powder",
                "Maximum defense — extreme preservation mode",
            ],
        ),
    }


build_conservative_risk_questions = build_risk_gate_conservative_questions


def build_risk_gate_aggressive_questions(
    symbol: str = "", direction: str = ""
) -> dict[str, Union[Score, Noul, Choice]]:
    """
    System One questions for aggressive risk persona (alpha capture & asymmetric upside).
    """
    return {
        "veto_trade": Noul(
            instructions="Is this proposed trade on the target symbol structurally flawed beyond repair?",
            criteria={
                "true": "VETO: stop loss is not beyond structure, R:R < 1.5, or trade contradicts major structural trend",
                "false": "Do not veto: setup has valid technical premise and structural edge",
            },
        ),
        "reward_asymmetry": Score(
            instructions="Rate the reward asymmetry and opportunity quality for the proposed trade on the target symbol",
            criteria=[
                "Weak asymmetry — marginal edge, skip or scale down",
                "Fair asymmetry — acceptable standard setup (R:R ~ 1.5:1)",
                "Strong asymmetry — high conviction edge with clear runway (R:R > 2.0:1)",
                "Exceptional asymmetry — prime alpha opportunity (R:R > 3.0:1)",
            ],
        ),
        "recommended_multiplier_bucket": Choice(
            instructions="What position multiplier bucket should aggressive risk recommend?",
            criteria={
                "ZERO": "0.0x multiplier — structural invalidation",
                "REDUCED": "0.75x multiplier — acceptable setup with limited upside expansion",
                "STANDARD": "1.0x multiplier — standard conviction entry",
                "AGGRESSIVE": "1.5x multiplier — strong confluence and high momentum",
                "MAXIMUM": "2.0x multiplier — exceptional asymmetric payoff setup",
            },
        ),
        "momentum_alignment": Noul(
            instructions="Does underlying higher-timeframe momentum and market structure strongly support this directional move?",
            criteria={"true": "Momentum and trend alignment verified", "false": "Counter-trend or low-momentum chop"},
        ),
    }


build_aggressive_risk_questions = build_risk_gate_aggressive_questions


def build_pattern_context_questions(
    symbol: str = "", match_date_str: str = ""
) -> dict[str, Union[Choice, Noul, Score]]:
    """
    Fast System One verification of macroeconomic comparability for historical chart pattern matches.
    """
    return {
        "relevance": Choice(
            instructions="Rate the macroeconomic relevance and comparability of the historical match period to current conditions for the target symbol:",
            criteria={
                "high": "Strongly comparable macro regime, similar monetary policy cycle, and aligned volatility",
                "medium": "Partially comparable with minor diverging drivers, but structural price dynamics hold",
                "low": "Incomparable regime: opposite interest rate cycle, unprecedented crisis, or idiosyncratic dislocation",
            },
        ),
        "is_macro_driver_similar": Noul(
            instructions="Are the underlying macroeconomic drivers for the target symbol around the historical match period structurally similar to current drivers?",
            criteria={
                "true": "Similar inflation, rate trajectory, or risk sentiment environment",
                "false": "Opposite policy direction, crisis-driven distortion, or unrelated structural regime",
            },
        ),
        "adjustment_level": Choice(
            instructions="What weight/adjustment factor should be applied to this historical pattern match?",
            criteria={
                "full_weight": "1.0 - Highly comparable, full predictive validity",
                "standard_weight": "0.8 - Moderately comparable, standard historical weight",
                "reduced_weight": "0.5 - Weak comparability, reduce influence",
                "minimal_weight": "0.2 - Poor comparability, severely discount",
            },
        ),
    }


def build_confluence_gate_questions(symbol: str = "", setup_type: str = "") -> dict[str, Union[Noul, Choice, Score]]:
    """
    Sub-100ms multi-factor confluence gate before committing compute or capital to a setup.
    """
    return {
        "confluence_passed": Noul(
            instructions="Does the proposed setup on the target symbol satisfy minimal multi-factor confluence?",
            criteria={
                "true": "Confluence satisfied: technical alignment, supportive macro/regime, acceptable risk profile",
                "false": "Confluence insufficient: isolated signal, diverging indicators, or unaligned macro",
            },
        ),
        "action": Choice(
            instructions="Recommended action for the proposed setup on the target symbol:",
            criteria={
                "PROCEED": "Execute setup as planned",
                "WAIT_PULLBACK": "Direction valid but price extended — wait for retracement",
                "REJECT": "Discard setup due to lack of confirmation",
            },
        ),
        "confluence_strength": Score(
            instructions="Rate the overall multi-factor confluence strength for the target symbol",
            criteria=[
                "Weak / Marginal — only 1 primary indicator aligned",
                "Moderate — 2-3 aligned factors across technicals and regime",
                "Strong — clear multi-timeframe and multi-model alignment",
                "Exceptional — textbook confluence across technicals, fundamentals, and sentiment",
            ],
        ),
    }


def build_session_timing_questions(
    session: str = "", minutes_to_close: int = 0
) -> dict[str, Union[Noul, Choice, Score]]:
    """
    Session timing and execution window evaluation for liquidity and slippage protection.
    """
    return {
        "timing_favorable": Noul(
            instructions="Is the current timing and time-to-close favorable for opening new positions based on session state?",
            criteria={
                "true": "Active liquid trading window with tight spreads and good market depth",
                "false": "Illiquid period, rollover spread widening, or session close chop",
            },
        ),
        "liquidity_risk": Choice(
            instructions="What is the liquidity and spread widening risk in the current session?",
            criteria={
                "LOW": "Tight spreads, deep institutional liquidity",
                "MODERATE": "Normal spreads, standard retail liquidity",
                "HIGH": "Widening spreads, reduced volume (pre-news or lunch lull)",
                "ILLIQUID": "Extreme spread widening risk (session transition, rollover, holiday)",
            },
        ),
        "session_verdict": Choice(
            instructions="Execution verdict based on timing:",
            criteria={
                "OPTIMAL_WINDOW": "Prime execution window — full size allowed",
                "CAUTION_LATE_SESSION": "Late in session — caution, avoid holding through dead zone",
                "AVOID_SPREAD_WIDENING": "Do not enter now — high risk of slippage / spread spike",
            },
        ),
    }


def build_debate_evaluator_questions() -> dict[str, Union[Noul, Choice, Score]]:
    """
    Structured System One evaluation of specialist debate coherence and consensus stability.
    """
    return {
        "consensus_reached": Noul(
            instructions="Did the specialists reach a coherent, non-contradictory consensus stance?",
            criteria={
                "true": "Specialist arguments converged logically with aligned conviction",
                "false": "Unresolved fundamental contradictions remain between specialist views",
            },
        ),
        "dominant_stance": Choice(
            instructions="What is the clear dominant direction resulting from the debate?",
            criteria={
                "BULLISH": "Bullish thesis dominated with superior evidence",
                "BEARISH": "Bearish thesis dominated with superior evidence",
                "NEUTRAL_WAIT": "Arguments balanced or inconclusive — wait for market resolution",
            },
        ),
        "debate_quality": Score(
            instructions="Rate the analytical rigor and cross-examination depth of the debate",
            criteria=[
                "Superficial or repetitive echo chamber",
                "Adequate standard review with minor critique",
                "Rigorous debate with strong challenge to initial thesis",
                "Exceptional dialectic synthesis exposing hidden risks",
            ],
        ),
    }


def build_exit_review_prescreen(
    symbol: str = "", direction: str = "", thesis: str = ""
) -> dict[str, Union[Noul, Score]]:
    """
    Pre-screen questions for PositionExitReviewer to avoid full Stage 2 runs if thesis remains intact.
    """
    return {
        "thesis_still_valid": Noul(
            instructions="Is the original trading thesis for the open position still valid given current market conditions?",
            criteria={
                "true": "Key levels holding, no major contrary catalyst, original rationale intact",
                "false": "Key invalidation level breached, major contrary catalyst occurred, or thesis premise no longer holds",
            },
        ),
        "exit_urgency": Score(
            instructions="How urgently should we consider exiting the open position on the target symbol?",
            criteria=[
                "No urgency — thesis intact, position performing well",
                "Low urgency — minor concerns but thesis holds",
                "Moderate — thesis weakening, consider partial exit or tighter stop",
                "High — thesis materially damaged, active exit planning needed",
                "Critical — immediate exit recommended to preserve capital",
            ],
        ),
    }


build_exit_prescreen_questions = build_exit_review_prescreen


def build_scenario_branch_questions() -> dict[str, Union[Choice, Score]]:
    """
    Scenario Tree branch classifier for dominant market path and conviction.
    """
    return {
        "dominant_scenario": Choice(
            instructions="Based on technical and fundamental state, which scenario is most likely for this asset?",
            criteria={
                "bull": "Bullish continuation — price likely to move higher based on structure and fundamentals",
                "bear": "Bearish continuation — price likely to move lower based on structure and fundamentals",
                "chop": "Range-bound / choppy — consolidation, no clear directional expansion",
            },
        ),
        "scenario_conviction": Score(
            instructions="How strong is the conviction for the dominant scenario?",
            criteria=[
                "Very weak — nearly equal probability across scenarios",
                "Weak — slight edge but highly uncertain",
                "Moderate — reasonable directional bias with supporting evidence",
                "Strong — clear confluence of signals supporting one direction",
                "Very strong — overwhelming evidence for directional move",
            ],
        ),
    }


def build_adversarial_check_questions(symbol: str = "") -> dict[str, Union[Choice, Noul, Score]]:
    """
    Structured System One questions for adversarial trade checks.
    Avoids free-text fields and evaluates risks via typed primitives.
    """
    return {
        "approve": Noul(
            instructions="Based on the analysis and deterministic risk flags for the target symbol, is this trade proposal approved to proceed?",
            criteria={
                "true": "Trade proposal has sound logic, acceptable risk-reward, and no fatal flaws",
                "false": "Trade proposal has major flaws, contradictions, or unacceptably elevated risk",
            },
        ),
        "overall_quality": Choice(
            instructions="What is the overall analytical quality of the trade proposal?",
            criteria={
                "high": "Rigorous thesis, clear confluence, properly bounded risk",
                "medium": "Standard acceptable setup with minor reservations",
                "low": "Weak thesis, questionable levels, or unaddressed counter-arguments",
            },
        ),
        "hard_block": Noul(
            instructions="Should this trade be HARD BLOCKED due to objective, verifiable flaws (contradictions, invalid R:R, ignored invalidation)?",
            criteria={
                "true": "Objective fatal flaw detected — must block unconditionally",
                "false": "No objective disqualifying flaw",
            },
        ),
        "recommend_block": Noul(
            instructions="Is a discretionary block recommended due to low setup quality or elevated market risk?",
            criteria={
                "true": "Setup quality is poor or risk/reward is unfavorable — recommend skip",
                "false": "Risk is manageable and within tolerable limits",
            },
        ),
        "primary_risk_category": Choice(
            instructions="What is the primary risk concern for this proposed trade?",
            criteria={
                "none": "No major concerns, setup is clean",
                "rr_unfavorable": "Risk-to-reward ratio is insufficient",
                "priced_in": "Catalyst or move is already heavily priced in",
                "technical_resistance": "Entering directly into major support/resistance or liquidity pool",
                "volatility_shock": "High event risk, upcoming news shock, or VIX extreme",
                "thesis_inconsistency": "Internal contradiction in directional reasoning",
            },
        ),
    }


def build_trigger_validator_questions(symbol: str = "", trigger_type: str = "") -> dict[str, Union[Noul, Score]]:
    """
    System One validation questions for trade triggers before execution.
    Decoupled from asset-specific dynamic variables for invariant schema caching.
    """
    return {
        "is_still_valid": Noul(
            instructions="Is this trade trigger still structurally valid and actionable given current price action and elapsed time in state?",
            criteria={
                "true": "Setup intact, price within valid entry tolerance, market structure holding",
                "false": "Invalidated by adverse price movement, elapsed time, or broken structure",
            },
        ),
        "invalidation_risk": Score(
            instructions="Rate the risk that this trigger has been invalidated by market regime change or adverse price action",
            criteria=[
                "No risk — setup intact",
                "Low risk — minor deviation",
                "Moderate risk — requires fresh check",
                "High risk — conditions severely invalidated",
            ],
        ),
    }


def build_thinking_tier_questions(symbol: str = "") -> dict[str, Union[Choice, Score]]:
    """
    Evaluates required reasoning complexity ceiling (low, medium, high)
    for the upcoming agentic analysis cycle. Instructions are completely static.
    """
    return {
        "complexity_tier": Choice(
            instructions="Determine required cognitive thinking depth ceiling for this analytical context:",
            criteria={
                "low": "Standard regime, low volatility, straightforward technical setup, no macro conflict.",
                "medium": "Elevated volatility, mixed signals, major economic release nearby, moderate structural conflict.",
                "high": "Crisis regime, extreme VIX, high CDS spread, fundamental narrative contradiction, severe conflict.",
            },
        ),
        "reasoning_budget_tokens": Score(
            instructions="Target reasoning thinking budget token ceiling (between 1000 and 16000 tokens):",
            criteria=[
                "1000 - Minimal thinking for clean clear setup",
                "4000 - Moderate thinking for standard technical/macro evaluation",
                "8000 - Deep thinking for nuanced multi-factor conflict resolution",
                "16000 - Maximum exhaustive thinking for extreme crisis volatility",
            ],
        ),
    }


_DATA_POINT_REGEX = re.compile(
    r"(?:"
    r"(?:(?:actual|reported)\s*)?[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?(?:\s*(?:bps|bp|points|[kKmMbBtT]))?"
    r"\s*(?:vs\.?|against)\s*"
    r"(?:(?:forecast|expected|consensus|prior|exp)\s*)?"
    r"[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?(?:\s*(?:bps|bp|points|[kKmMbBtT]))?(?:\s*(?:expected|forecast|consensus|prior|exp))?"
    r"|"
    r"[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?(?:\s*(?:bps|bp|points|[kKmMbBtT]))?\s*(?:expected|exp)\b"
    r"|"
    r"(?:beats|misses)(?:\s*by)?\s*[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?(?:\s*(?:bps|bp|points|[kKmMbBtT]))?"
    r")",
    re.IGNORECASE,
)

_MONIKA_ASSETS = ["USD", "EUR", "GBP", "JPY", "AUD", "XAU", "XTI", "BTC"]


async def classify_news_batch_with_jev(
    client: Any,
    batch: list,
    now_utc: Any,
    calendar_priors: dict | None = None,
    macro_context: str = "",
    min_confidence: float = 0.60,
) -> list[dict[str, Any]] | None:
    """
    Classifies a batch of NewsItem instances using TypeSafe Jev System One in parallel.
    Option C: Hybrid Jev System 1 Triage + Gemini Escalation.
    Returns list of dicts conforming to NEWS_CLASSIFICATION_SCHEMA for items meeting min_confidence.
    Returns None only if Jev is unavailable or 0 items pass (triggering full LLM fallback).
    Partial successes (e.g. 8/10 items) are returned directly so Monika micro-retry escalates
    only the omitted items to Gemini Flash Lite.
    """
    import asyncio

    try:
        import importlib

        adapters_mod = importlib.import_module("monika.infrastructure.database.adapters")
        extract_currency_tags = getattr(adapters_mod, "extract_currency_tags")
    except Exception:

        def extract_currency_tags(text: str) -> str | None:
            return None

    calendar_priors = calendar_priors or {}

    # Resolve underlying TypeSafe client / provider if wrapped (guard against mock auto-attributes)
    raw_jev = client
    client_cls = type(client)
    is_mock = client_cls.__name__ in (
        "MagicMock",
        "Mock",
        "AsyncMock",
        "NonCallableMock",
    ) or client_cls.__module__.startswith("unittest.mock")
    if not is_mock:
        try:
            if hasattr(type(client), "_get_client"):
                resolved_c = client._get_client()
                if resolved_c is not None:
                    raw_jev = resolved_c
                    if hasattr(type(raw_jev), "_get_client"):
                        further = raw_jev._get_client()
                        if further is not None:
                            raw_jev = further
            elif hasattr(client, "factory") and hasattr(client, "primary"):
                inst = client.factory._create_client_instance(
                    client.primary,
                    client.role_config,
                    slot_name="primary",
                    task_role=getattr(client, "task_role", None),
                )
                if inst:
                    raw_jev = getattr(inst, "_get_client", lambda: inst)() or inst
        except Exception as res_err:
            logger.debug(f"[classify_news_batch_with_jev] Client unwrapping bypassed: {res_err}")

    if not hasattr(raw_jev, "system_one"):
        return None

    async def _classify_item(idx: int, item: Any) -> dict[str, Any] | None:
        t_sys = round((now_utc - item.fetched_at).total_seconds() / 60) if getattr(item, "fetched_at", None) else None
        prior = calendar_priors.get(idx)

        full_text = f"{item.title or ''} {item.summary or ''}"
        tags_str = extract_currency_tags(full_text)
        detected_assets = []
        if tags_str:
            for t in tags_str.split(","):
                c_clean = t.strip().upper()
                if c_clean in _MONIKA_ASSETS and c_clean not in detected_assets:
                    detected_assets.append(c_clean)

        currencies = detected_assets if detected_assets else ["NON"]

        state = {
            "title": str(item.title or "")[:300],
            "summary": str(item.summary or "")[:1000],
            "time_in_system_minutes": t_sys,
            "calendar_prior_impact": str(prior) if prior else None,
            "macro_context": macro_context[:500] if macro_context else None,
        }

        questions: dict[str, Union[Choice, Score, Noul]] = {
            "impact": Choice(
                instructions="Classify the market impact level for financial trading (FX, Gold, Oil, Crypto, Equities):",
                criteria={
                    "BREAKING": "Immediate market-moving shock: war ultimatums/threats, unexpected rate decision, major geopolitical escalation, flash crash, emergency policy announcement",
                    "HIGH": "Important scheduled data release (CPI, NFP, GDP), major policy speech with new guidance, significant multi-asset market catalyst",
                    "MEDIUM": "Notable development within expected range: routine economic statistics, corporate earnings, single-sector/stock updates (e.g. Boeing glitch, BofA sentiment)",
                    "LOW": "Minor updates with limited market impact: minor administrative meetings, diplomatic talk without binding policy, secondary statistics",
                    "NONE": "Noise, commentary without data, procedural scheduling (e.g. remarks ended), social media banter, clickbait",
                },
            ),
            "surprise_magnitude": Choice(
                instructions="For economic data releases only, estimate actual vs forecast surprise. For non-data news, choose none:",
                criteria={
                    "none": "Non-data news (speeches, geopolitical, opinions) OR release matching expectations",
                    "small": "Minor deviation from consensus",
                    "moderate": "Notable deviation from consensus",
                    "large": "Major surprise deviation from consensus (>2 sigma)",
                },
            ),
            "cb_stance": Choice(
                instructions="What central bank monetary policy stance is conveyed by this item?",
                criteria={
                    "hawkish": "Hawkish bias: tighter policy, interest rate hike, delayed rate cuts, fighting inflation, QT",
                    "dovish": "Dovish bias: looser policy, interest rate cut, economic stimulus, easing, QE",
                    "none": "Neutral, mixed, or not related to central bank policy decisions",
                },
            ),
            "inflation_impact": Choice(
                instructions="What is the direct impact on inflation expectations?",
                criteria={
                    "inflationary": "Increases inflation pressure: CPI/PPI beat, rising wage growth, energy shock",
                    "disinflationary": "Decreases inflation pressure: CPI/PPI miss, cooling wages, falling commodities",
                    "none": "Neutral, mixed, or not related to inflation data",
                },
            ),
            "is_fresh_catalyst": Noul(
                instructions="Does this news introduce a genuinely new market catalyst not already priced in?"
            ),
            "is_deescalation": Noul(
                instructions="Does this news represent de-escalation of active market/geopolitical tension?"
            ),
            "is_risk_off": Noul(instructions="Does this news trigger risk-off flight to safety sentiment?"),
            "is_risk_on": Noul(instructions="Does this news trigger risk-on optimism in financial markets?"),
            "is_geopolitical_risk": Noul(
                instructions="Does this news indicate active geopolitical conflict, war, sanctions, or heightened geopolitical risk?"
            ),
            "key_asset_classes": Choice(
                instructions="Which asset class is MOST directly impacted by this news?",
                criteria={
                    "forex": "Major/minor currency pair directly affected — central bank, employment, inflation data",
                    "commodity": "Oil, gold, or other commodity directly mentioned or impacted",
                    "index": "Equity index directly affected — tech earnings, sector rotation, risk appetite shift",
                    "crypto": "Bitcoin or cryptocurrency markets directly affected",
                    "cross_asset": "Multiple asset classes equally impacted — e.g. broad risk-off event",
                    "none": "No clear asset class directly impacted",
                },
            ),
        }

        # Dynamic directional probing for detected assets (capped to top 5)
        for asset in detected_assets[:5]:
            questions[f"bias_{asset}"] = Choice(
                instructions=f"What is the directional price/strength impact on {asset} from this news?",
                criteria={
                    "bullish": f"Bullish / Strengthening {asset}",
                    "bearish": f"Bearish / Weakening {asset}",
                    "neutral": f"Neutral, mixed, or negligible directional bias on {asset}",
                },
            )

        try:
            resp = await raw_jev.system_one(state=state, questions=questions, timeout=15.0)

            impact_ans = resp.answers.get("impact")
            surprise_ans = resp.answers.get("surprise_magnitude")
            cb_ans = resp.answers.get("cb_stance")
            inf_ans = resp.answers.get("inflation_impact")
            fresh_ans = resp.answers.get("is_fresh_catalyst")
            deesc_ans = resp.answers.get("is_deescalation")
            risk_off_ans = resp.answers.get("is_risk_off")
            risk_on_ans = resp.answers.get("is_risk_on")
            geo_ans = resp.answers.get("is_geopolitical_risk")
            asset_class_ans = resp.answers.get("key_asset_classes")

            if not (impact_ans and surprise_ans):
                return None

            impact_val = getattr(impact_ans, "choice", "LOW")
            impact_conf = float(getattr(impact_ans, "confidence", 1.0))
            surprise_val = getattr(surprise_ans, "choice", "none")
            asset_class_val = getattr(asset_class_ans, "choice", "none") if asset_class_ans else "none"

            # Strict guardrails: if fetched > 90 mins ago, cannot be BREAKING
            if impact_val == "BREAKING" and t_sys is not None and t_sys > 90:
                impact_val = "HIGH"

            # Calendar prior enforcement
            if prior and prior.upper() == "HIGH" and impact_val in ("MEDIUM", "LOW", "NONE"):
                impact_val = "HIGH"
            elif prior and prior.upper() == "LOW" and impact_val in ("BREAKING", "HIGH"):
                impact_val = "MEDIUM"

            # Sentiments compilation
            sentiments: list[str] = []

            # 1. Asset directional biases
            for asset in detected_assets[:5]:
                bias_ans = resp.answers.get(f"bias_{asset}")
                if bias_ans:
                    b_choice = getattr(bias_ans, "choice", "").lower()
                    b_conf = float(getattr(bias_ans, "confidence", 1.0))
                    if b_conf >= 0.50:
                        if b_choice == "bullish":
                            tag = f"BULLISH_{asset}"
                            if tag not in sentiments:
                                sentiments.append(tag)
                        elif b_choice == "bearish":
                            tag = f"BEARISH_{asset}"
                            if tag not in sentiments:
                                sentiments.append(tag)

            # 2. Central bank stance
            if cb_ans:
                cb_choice = getattr(cb_ans, "choice", "").lower()
                if cb_choice == "hawkish":
                    sentiments.append("HAWKISH")
                elif cb_choice == "dovish":
                    sentiments.append("DOVISH")

            # 3. Inflation impact
            if inf_ans:
                inf_choice = getattr(inf_ans, "choice", "").lower()
                if inf_choice == "inflationary":
                    sentiments.append("INFLATIONARY")
                elif inf_choice == "disinflationary":
                    sentiments.append("DISINFLATIONARY")

            # 4. Geopolitical risk
            if geo_ans and getattr(geo_ans, "noul", 0.0) > 0.65:
                sentiments.append("GEOPOLITICAL_RISK")

            # 5. Catalyst & Relief
            if fresh_ans and getattr(fresh_ans, "noul", 0.0) > 0.65:
                sentiments.append("FRESH_CATALYST")
            if deesc_ans and getattr(deesc_ans, "noul", 0.0) > 0.65:
                sentiments.append("DEESCALATION_RELIEF")

            # 6. Risk Sentiment
            r_off = getattr(risk_off_ans, "noul", 0.0) if risk_off_ans else 0.0
            r_on = getattr(risk_on_ans, "noul", 0.0) if risk_on_ans else 0.0
            if r_off > 0.65 and r_off >= r_on:
                sentiments.append("RISK_OFF")
            elif r_on > 0.65 and r_on > r_off:
                sentiments.append("RISK_ON")

            # 7. Fallback if no sentiment tags
            if not sentiments:
                sentiments.append("NEUTRAL")

            # Key data point extraction via regex for data releases
            key_data = ""
            if surprise_val in ("small", "moderate", "large") and impact_val in ("BREAKING", "HIGH", "MEDIUM"):
                match = _DATA_POINT_REGEX.search(full_text)
                if match:
                    key_data = match.group(0).strip()[:200]

            # Structured synthetic reasoning
            reasoning = (
                f"TypeSafe Jev System One: impact={impact_val} (conf={impact_conf:.2f}), "
                f"surprise={surprise_val}, sentiments=[{', '.join(sentiments)}]"
            )
            if key_data:
                reasoning += f", data_point='{key_data}'"

            return {
                "index": idx,
                "news_id": getattr(item, "id", idx),
                "reasoning": reasoning,
                "impact": impact_val,
                "confidence": round(impact_conf, 2),
                "surprise_magnitude": surprise_val,
                "key_asset_class": asset_class_val,
                "currencies": currencies,
                "sentiments": sentiments,
                "key_data_point": key_data,
                "_is_jev": True,
            }
        except Exception as e:
            logger.debug(f"[JevNewsBatch] Item {idx} classification error: {e}")
            return None

    # Run with bounded concurrency (Semaphore 10) to prevent connection saturation
    sem = asyncio.Semaphore(10)

    async def _guarded_classify(j: int, itm: Any):
        async with sem:
            return await _classify_item(j, itm)

    tasks = [_guarded_classify(j + 1, item) for j, item in enumerate(batch)]
    results = await asyncio.gather(*tasks, return_exceptions=True)

    classified_items = []
    for r in results:
        if isinstance(r, dict) and r.get("confidence", 0) >= min_confidence:
            classified_items.append(r)
        elif isinstance(r, Exception):
            logger.debug(f"[JevNewsBatch] Item task exception: {r}")

    if not classified_items:
        logger.info(
            f"[JevNewsBatch] All items in batch failed or below min_confidence ({min_confidence}) — falling back to LLM chain"
        )
        return None

    if len(classified_items) < len(batch):
        logger.info(
            f"[JevNewsBatch] Partial Jev classification: {len(classified_items)}/{len(batch)} items passed "
            f"(remaining {len(batch) - len(classified_items)} will escalate to Gemini micro-retry)"
        )

    return classified_items
