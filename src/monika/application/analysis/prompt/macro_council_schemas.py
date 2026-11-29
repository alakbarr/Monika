"""Isolated Gemini structured-output schemas, prompt builders, and zero-hallucination guard.

Decoupled from legacy ``caveman_mode`` and ``stage1_self_consistency_enabled``.
Split TW (Tailwind) and RK (Risk) tag enums prevent cross-contamination and enable
deterministic zero-hallucination / zero-score-drift verification on every LLM payload.
"""

from __future__ import annotations

from collections.abc import Mapping
import json
from typing import Any

TAILWIND_TAG_ENUM: tuple[str, ...] = (
    "TW_LIQUIDITY_EXPANDING",
    "TW_CREDIT_STABLE",
    "TW_VOL_CONTANGO",
    "TW_USD_SOFTENING",
    "TW_EQUITY_RISK_ON",
    "TW_CRYPTO_FEAR_EXTREME",
    "TW_COT_NET_LONG",
)

RISK_TAG_ENUM: tuple[str, ...] = (
    "RK_LIQUIDITY_CONTRACTING",
    "RK_CREDIT_STRESS",
    "RK_VOL_BACKWARDATION",
    "RK_USD_SURGE",
    "RK_EQUITY_DRAWDOWN",
    "RK_CRYPTO_EUPHORIA",
    "RK_COT_CROWDED_SHORT",
)

JUDGE_TIER_MULTIPLIERS: dict[str, float] = {
    "HIGH": 1.00,
    "STANDARD": 0.85,
    "CAUTIOUS": 0.65,
}

STAGE1_REGIME_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "macro_regime": {"type": "string", "enum": ["RISK_ON", "NEUTRAL", "RISK_OFF"]},
        "cited_tw_tags": {"type": "array", "items": {"type": "string", "enum": list(TAILWIND_TAG_ENUM)}},
        "cited_rk_tags": {"type": "array", "items": {"type": "string", "enum": list(RISK_TAG_ENUM)}},
        "macro_tailwind_score": {"type": "integer"},
        "macro_risk_score": {"type": "integer"},
        "summary": {"type": "string"},
    },
    "required": [
        "macro_regime",
        "cited_tw_tags",
        "cited_rk_tags",
        "macro_tailwind_score",
        "macro_risk_score",
        "summary",
    ],
}

SPECIALIST_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "symbol": {"type": "string"},
        "archetype_id": {"type": "string"},
        "direction": {"type": "string", "enum": ["BUY", "SELL"]},
        "stance": {"type": "string", "enum": ["SUPPORT", "NEUTRAL", "OPPOSE"]},
        "cited_tw_tags": {"type": "array", "items": {"type": "string", "enum": list(TAILWIND_TAG_ENUM)}},
        "cited_rk_tags": {"type": "array", "items": {"type": "string", "enum": list(RISK_TAG_ENUM)}},
        "rationale": {"type": "string"},
    },
    "required": ["symbol", "archetype_id", "direction", "stance", "cited_tw_tags", "cited_rk_tags", "rationale"],
}

ADJUDICATOR_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "symbol": {"type": "string"},
        "archetype_id": {"type": "string"},
        "direction": {"type": "string", "enum": ["BUY", "SELL"]},
        "proceed_to_debate": {"type": "boolean"},
        "cited_tw_tags": {"type": "array", "items": {"type": "string", "enum": list(TAILWIND_TAG_ENUM)}},
        "cited_rk_tags": {"type": "array", "items": {"type": "string", "enum": list(RISK_TAG_ENUM)}},
        "macro_tailwind_score": {"type": "integer"},
        "macro_risk_score": {"type": "integer"},
        "synthesis": {"type": "string"},
    },
    "required": [
        "symbol",
        "archetype_id",
        "direction",
        "proceed_to_debate",
        "cited_tw_tags",
        "cited_rk_tags",
        "macro_tailwind_score",
        "macro_risk_score",
        "synthesis",
    ],
}

DEBATE_ADVOCATE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "symbol": {"type": "string"},
        "archetype_id": {"type": "string"},
        "direction": {"type": "string", "enum": ["BUY", "SELL"]},
        "side": {"type": "string", "enum": ["BULL", "BEAR"]},
        "cited_tw_tags": {"type": "array", "items": {"type": "string", "enum": list(TAILWIND_TAG_ENUM)}},
        "cited_rk_tags": {"type": "array", "items": {"type": "string", "enum": list(RISK_TAG_ENUM)}},
        "key_points": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["symbol", "archetype_id", "direction", "side", "cited_tw_tags", "cited_rk_tags", "key_points"],
}

JUDGE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "symbol": {"type": "string"},
        "archetype_id": {"type": "string"},
        "direction": {"type": "string", "enum": ["BUY", "SELL"]},
        "judge_decision": {"type": "string", "enum": ["APPROVE", "REJECT"]},
        "judge_tier": {"type": "string", "enum": ["HIGH", "STANDARD", "CAUTIOUS"]},
        "cited_tw_tags": {"type": "array", "items": {"type": "string", "enum": list(TAILWIND_TAG_ENUM)}},
        "cited_rk_tags": {"type": "array", "items": {"type": "string", "enum": list(RISK_TAG_ENUM)}},
        "macro_tailwind_score": {"type": "integer"},
        "macro_risk_score": {"type": "integer"},
        "key_evidence": {"type": "array", "items": {"type": "string"}},
        "rationale": {"type": "string"},
    },
    "required": [
        "symbol",
        "archetype_id",
        "direction",
        "judge_decision",
        "judge_tier",
        "cited_tw_tags",
        "cited_rk_tags",
        "macro_tailwind_score",
        "macro_risk_score",
        "key_evidence",
        "rationale",
    ],
}

_COUNCIL_SYS_GUARD = (
    "You are an institutional Macro-Regime Archetype Council agent. "
    "You MUST cite ONLY exact TW/RK tags and numeric scores present in the server grounding JSON. "
    "Never invent tags, alter scores, or modify server entry/SL/TP coordinates. Return valid JSON only."
)


def build_stage1_macro_prompt(grounding: Mapping[str, Any]) -> tuple[str, str]:
    """Build isolated system & user prompt for Stage 1 Macro Regime Synthesizer."""
    payload = {
        "macro_regime": grounding["macro_regime"],
        "macro_tailwind_score": grounding["macro_tailwind_score"],
        "macro_risk_score": grounding["macro_risk_score"],
        "allowed_tw_tags": grounding["allowed_tw_tags"],
        "allowed_rk_tags": grounding["allowed_rk_tags"],
        "vix_spot": grounding.get("vix_spot"),
    }
    return (
        _COUNCIL_SYS_GUARD,
        f"Synthesize the 6h macro regime strictly from this grounding packet:\n{json.dumps(payload)}",
    )


def build_specialist_prompt(role: str, grounding: Mapping[str, Any], stage1: Mapping[str, Any]) -> tuple[str, str]:
    """Build isolated prompt for technical/sentiment/macro specialist."""
    body = {"role": role, "grounding": dict(grounding), "stage1_regime": dict(stage1)}
    return _COUNCIL_SYS_GUARD, f"Evaluate setup as {role} strictly from grounded facts:\n{json.dumps(body)}"


def build_adjudicator_prompt(
    grounding: Mapping[str, Any],
    stage1: Mapping[str, Any],
    specialists: Mapping[str, Mapping[str, Any]],
) -> tuple[str, str]:
    """Build isolated prompt for Stage 2 Pre-Debate Adjudicator."""
    body = {
        "grounding": dict(grounding),
        "stage1_regime": dict(stage1),
        "specialists": {k: dict(v) for k, v in specialists.items()},
    }
    return _COUNCIL_SYS_GUARD, f"Adjudicate whether setup advances to Bull/Bear debate:\n{json.dumps(body)}"


def build_debate_prompt(
    side: str,
    grounding: Mapping[str, Any],
    adjudicator: Mapping[str, Any],
) -> tuple[str, str]:
    """Build isolated prompt for Bull or Bear debate advocate."""
    body = {"side": side, "grounding": dict(grounding), "adjudicator": dict(adjudicator)}
    return _COUNCIL_SYS_GUARD, f"Present the {side} debate case using ONLY grounded tags:\n{json.dumps(body)}"


def build_judge_prompt(
    grounding: Mapping[str, Any],
    adjudicator: Mapping[str, Any],
    bull: Mapping[str, Any],
    bear: Mapping[str, Any],
) -> tuple[str, str]:
    """Build isolated prompt for Final Council Judge (APPROVE/REJECT + tier)."""
    body = {
        "grounding": dict(grounding),
        "adjudicator": dict(adjudicator),
        "bull_case": dict(bull),
        "bear_case": dict(bear),
    }
    return (
        _COUNCIL_SYS_GUARD,
        f"Deliver final APPROVE or REJECT verdict and judge_tier (HIGH/STANDARD/CAUTIOUS):\n{json.dumps(body)}",
    )


def validate_zero_hallucination_payload(
    grounding: Mapping[str, Any],
    payload: Mapping[str, Any] | None,
    *,
    check_symbol_fields: bool = True,
    check_scores: bool = False,
) -> tuple[bool, int, int, str]:
    """Verify strict zero-hallucination and zero-score-drift against server grounding."""
    if not isinstance(payload, Mapping):
        return False, 1, 0, "payload_not_mapping"

    hallucinations = 0
    score_drift = 0
    allowed_tw = set(grounding.get("allowed_tw_tags") or [])
    allowed_rk = set(grounding.get("allowed_rk_tags") or [])

    cited_tw = payload.get("cited_tw_tags")
    cited_rk = payload.get("cited_rk_tags")
    if not isinstance(cited_tw, list) or not isinstance(cited_rk, list):
        return False, 1, 0, "missing_tag_lists"

    for tag in cited_tw:
        if tag not in allowed_tw:
            hallucinations += 1
    for tag in cited_rk:
        if tag not in allowed_rk:
            hallucinations += 1

    if check_symbol_fields:
        if str(payload.get("symbol") or "").upper() != str(grounding.get("symbol") or "").upper():
            hallucinations += 1
        if str(payload.get("archetype_id") or "") != str(grounding.get("archetype_id") or ""):
            hallucinations += 1
        if str(payload.get("direction") or "").upper() != str(grounding.get("direction") or "").upper():
            hallucinations += 1

    if check_scores:
        exp_tw = int(grounding.get("macro_tailwind_score", 0))
        exp_rk = int(grounding.get("macro_risk_score", 0))
        got_tw = payload.get("macro_tailwind_score")
        got_rk = payload.get("macro_risk_score")
        if (
            isinstance(got_tw, bool)
            or not isinstance(got_tw, int)
            or isinstance(got_rk, bool)
            or not isinstance(got_rk, int)
        ):
            return False, hallucinations + 1, 1, "invalid_score_types"
        score_drift = abs(got_tw - exp_tw) + abs(got_rk - exp_rk)

    if hallucinations > 0 or score_drift > 0:
        return False, hallucinations, score_drift, f"hallucinations={hallucinations},score_drift={score_drift}"
    return True, 0, 0, "ok"
