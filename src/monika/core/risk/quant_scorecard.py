"""Explicit, persisted scorecard for quantitative (non-LLM) trade proposals.

The LLM path has ``confluence_score`` and ``priced_in_score``. Quantitative
strategies do not, so they must carry an equally explicit scorecard before the
RiskGate may approve an execution. The scorecard is stored inside the existing
``AssetAnalysis.confluence_factors_json`` column to avoid an unnecessary schema
migration; the value is a JSON object with a single ``quant_scorecard`` key.
"""

from __future__ import annotations

import json
import math
from typing import Any

QUANT_SCORECARD_KEY = "quant_scorecard"
QUANT_SCORECARD_VERSION = 1
MACRO_COUNCIL_SCORECARD_KEY = "macro_council_scorecard"
MACRO_COUNCIL_SCORECARD_VERSION = 1

_QUANT_DECISION_SOURCES = ("edge_registry",)
AI_DISCRETIONARY_SLOT = "ai_confluence"
MACRO_COUNCIL_SLOT = "macro_regime_council"
_AI_DECISION_SOURCES = frozenset(
    {
        "llm_stage2",
        "llm_debate",
        "langgraph_stage2",
        "ai_confluence",
        "point_in_time_pipeline",
        "ai_agent",
    }
)


def is_macro_council_source(
    source_strategy_id: str | None = None,
    decision_source: str | None = None,
) -> bool:
    """Return True when a proposal belongs to the isolated Macro-Regime Archetype Council."""
    src = str(source_strategy_id or "").strip().lower()
    dec = str(decision_source or "").strip().lower()
    return src == MACRO_COUNCIL_SLOT or dec == MACRO_COUNCIL_SLOT


def resolve_effective_strategy_slot(
    source_strategy_id: str | None,
    decision_source: str | None = None,
) -> str | None:
    """Resolve canonical slot ownership for duplicate, cooldown, and hedging guards.

    Macro-Regime Council trades resolve to their dedicated ``"macro_regime_council"``
    slot before classic ``_AI_DECISION_SOURCES`` collapse. Classic discretionary AI
    analyses map to ``"ai_confluence"``, while unknown/manual ``(None, None)`` rows
    return ``None`` so callers fail closed as a symbol-wide blocker.
    """
    if is_macro_council_source(source_strategy_id, decision_source):
        return MACRO_COUNCIL_SLOT
    dec = str(decision_source or "").strip().lower()
    if dec in _AI_DECISION_SOURCES and not is_quantitative_source(dec) and not is_concordant_source(dec):
        return AI_DISCRETIONARY_SLOT
    if isinstance(source_strategy_id, str):
        cleaned = source_strategy_id.strip()
        if cleaned:
            return cleaned
    return None


def is_ai_discretionary_source(
    source_strategy_id: str | None = None,
    decision_source: str | None = None,
) -> bool:
    """Return True strictly for the classic ``ai_confluence`` discretionary AI slot."""
    return resolve_effective_strategy_slot(source_strategy_id, decision_source) == AI_DISCRETIONARY_SLOT


def is_quant_brier_exempt_source(
    source_strategy_id: str | None = None,
    decision_source: str | None = None,
) -> bool:
    """Return True for any AI-originated slot that must never pollute Quant Brier weights."""
    slot = resolve_effective_strategy_slot(source_strategy_id, decision_source)
    return slot in (AI_DISCRETIONARY_SLOT, MACRO_COUNCIL_SLOT)


def find_conflicting_exposure_row(
    res_obj: Any,
    *,
    req_slot: str | None,
    req_direction: str | None = None,
    allow_hedging: bool = False,
) -> Any | None:
    """Inspect ``(id, source_strategy_id, direction, [decision_source])`` rows for slot/hedging conflicts."""
    req_dir = str(req_direction or "").lower().strip() or None
    rows = res_obj.all() if hasattr(res_obj, "all") else (res_obj if isinstance(res_obj, (list, tuple)) else None)
    if isinstance(rows, (list, tuple)) and rows:
        for row in rows:
            is_seq_row = isinstance(row, (tuple, list)) or hasattr(row, "_mapping")
            if not is_seq_row:
                return None if isinstance(row, bool) else row
            rid = row[0] if len(row) > 0 else row
            r_strat = row[1] if len(row) > 1 else None
            r_dir = row[2] if len(row) > 2 else None
            r_dec = row[3] if len(row) > 3 else None
            r_slot = resolve_effective_strategy_slot(r_strat, r_dec)
            if not req_slot or not r_slot or r_slot == req_slot:
                return rid
            if req_dir and r_dir and req_dir != str(r_dir).lower().strip() and not allow_hedging:
                return rid
        return None
    if isinstance(rows, (list, tuple)):
        return None
    scalar_fn = getattr(res_obj, "scalar_one_or_none", None)
    scalar_val = scalar_fn() if callable(scalar_fn) else None
    return None if isinstance(scalar_val, bool) else scalar_val


def is_quantitative_source(decision_source: str | None) -> bool:
    """Return True when a decision source is a quantitative (non-LLM) proposal.

    The LLM path carries its own scorecard (``confluence_score`` +
    ``priced_in_score``); quantitative proposals must instead carry an explicit
    ``quant_scorecard``. Detection is based on the decision source only — a
    strategy id on an LLM analysis (playbook id, concordant quant leg) must not
    downgrade the LLM scorecard requirements.
    """
    source = str(decision_source or "").strip().lower()
    if not source:
        return False
    return source in _QUANT_DECISION_SOURCES or source.startswith("quant_")


def is_concordant_source(decision_source: str | None) -> bool:
    """Return True for the concordant source (LLM and quant agreed)."""
    return str(decision_source or "").strip().lower() == "concordant"


def evaluate_analysis_scorecard(
    *,
    decision_source: str | None,
    quant_scorecard: dict[str, Any] | None,
    confluence_score: Any = None,
    priced_in_score: Any = None,
    min_confidence: float,
    min_rr_ratio: float,
    min_confluence: int,
    macro_council_scorecard: dict[str, Any] | None = None,
    source_strategy_id: str | None = None,
) -> tuple[bool, str]:
    """Single source of truth for the analysis scorecard requirement.

    * Macro-Regime Council sources must carry a verified ``macro_council_scorecard``.
    * Quantitative sources must carry an explicit, valid ``quant_scorecard``.
    * LLM sources must carry the equivalent LLM scorecard (confluence + priced-in).
    * Concordant sources accept either one, because the analysis may originate
      from the LLM leg or from the quant leg (edge-registry analyses are
      relabelled ``concordant`` by the arbitration node).
    """
    source = str(decision_source or "").strip().lower()
    label = source or "analysis"

    if is_macro_council_source(source_strategy_id, source):
        ok, reason = validate_macro_council_scorecard(
            macro_council_scorecard,
            min_rr_ratio=min_rr_ratio,
        )
        return (True, reason) if ok else (False, f"{label}: {reason}")

    if is_quantitative_source(source):
        ok, reason = validate_quant_scorecard(
            quant_scorecard,
            min_confidence=min_confidence,
            min_rr_ratio=min_rr_ratio,
        )
        return (True, reason) if ok else (False, f"{label}: {reason}")

    llm_scorecard_present = confluence_score is not None and priced_in_score is not None

    if is_concordant_source(source) and not llm_scorecard_present:
        ok, reason = validate_quant_scorecard(
            quant_scorecard,
            min_confidence=min_confidence,
            min_rr_ratio=min_rr_ratio,
        )
        return (True, reason) if ok else (False, f"{label}: {reason}")

    if confluence_score is None:
        return (
            False,
            f"confluence_score is None. Model did not fill required scorecard. Blocking execution.",
        )

    if priced_in_score is None:
        return (
            False,
            f"priced_in_score is None. Priced-in assessment not completed. Blocking execution.",
        )

    try:
        val = float(priced_in_score)
        norm_priced_in = val / 10.0 if val > 10.0 else val
    except ValueError, TypeError:
        return (False, f"priced_in_score={priced_in_score} is invalid or non-numeric.")

    if norm_priced_in >= 8.0:
        return (
            False,
            f"priced_in_score={norm_priced_in:.1f} >= 8. Event fully priced in (score >= 8) — "
            "high sell-the-news reversal risk.",
        )

    if float(confluence_score) < int(min_confluence):
        return (
            False,
            f"confluence_score={confluence_score} < {int(min_confluence)} (adaptive policy threshold).",
        )

    return (
        True,
        f"quality_scores_ok(confluence={confluence_score}, priced_in={priced_in_score}, "
        f"threshold={int(min_confluence)})",
    )


_REQUIRED_FIELDS = (
    "strategy_id",
    "direction",
    "confidence",
    "rr_ratio",
    "valid",
    "scorecard_version",
)


def _finite_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except TypeError, ValueError:
        return None
    return parsed if math.isfinite(parsed) else None


def _risk_reward(entry: Any, stop_loss: Any, take_profit: Any, direction: str | None = None) -> float | None:
    entry_f = _finite_float(entry)
    sl_f = _finite_float(stop_loss)
    tp_f = _finite_float(take_profit)
    if entry_f is None or sl_f is None or tp_f is None:
        return None

    dir_clean = str(direction or "").strip().lower()
    if dir_clean == "buy":
        if not (sl_f < entry_f < tp_f):
            return None
        risk = entry_f - sl_f
        reward = tp_f - entry_f
    elif dir_clean == "sell":
        if not (tp_f < entry_f < sl_f):
            return None
        risk = sl_f - entry_f
        reward = entry_f - tp_f
    else:
        risk = abs(entry_f - sl_f)
        reward = abs(tp_f - entry_f)

    if risk <= 0 or reward <= 0:
        return None
    return round(reward / risk, 6)


def build_quant_scorecard(
    *,
    strategy_id: str | None,
    direction: str | None,
    confidence: Any,
    entry_price: Any = None,
    stop_loss: Any = None,
    take_profit: Any = None,
    regime: str | None = None,
    evidence_status: str | None = None,
) -> dict[str, Any]:
    """Build a deterministic scorecard from the strategy's executable signal.

    Invalid or incomplete data is represented by ``valid=False``; callers must
    never treat a malformed scorecard as an approval.
    """
    normalized_direction = str(direction or "").strip().lower()
    confidence_f = _finite_float(confidence)
    rr_ratio = _risk_reward(entry_price, stop_loss, take_profit, direction=normalized_direction)
    valid = bool(
        strategy_id
        and normalized_direction in ("buy", "sell")
        and confidence_f is not None
        and 0.0 <= confidence_f <= 1.0
        and rr_ratio is not None
        and rr_ratio > 0.0
    )
    return {
        "scorecard_version": QUANT_SCORECARD_VERSION,
        "strategy_id": str(strategy_id or ""),
        "direction": normalized_direction,
        "confidence": confidence_f,
        "rr_ratio": rr_ratio,
        "valid": valid,
        "regime": str(regime or "UNKNOWN"),
        "evidence_status": str(evidence_status or "unknown"),
    }


def extract_confluence_factors(raw: Any) -> list[str]:
    """Return normalized string confluence factors from list or wrapped dict JSON."""
    if not raw:
        return []
    if isinstance(raw, str):
        try:
            parsed: Any = json.loads(raw)
        except TypeError, ValueError, json.JSONDecodeError:
            return []
    else:
        parsed = raw
    if isinstance(parsed, dict):
        parsed = parsed.get("factors")
    if not isinstance(parsed, list):
        return []
    return [item for item in parsed if isinstance(item, str)]


def attach_quant_scorecard(analysis: Any, scorecard: dict[str, Any]) -> None:
    """Persist a scorecard on an ``AssetAnalysis`` while preserving existing confluence factors."""
    if analysis is None:
        raise ValueError("analysis is required to attach a quant scorecard")
    existing_factors = extract_confluence_factors(getattr(analysis, "confluence_factors_json", None))
    payload: dict[str, Any] = {QUANT_SCORECARD_KEY: scorecard}
    if existing_factors:
        payload["factors"] = existing_factors
    analysis.confluence_factors_json = json.dumps(payload, sort_keys=True)


def extract_quant_scorecard(analysis: Any) -> dict[str, Any] | None:
    """Return the explicit scorecard, or ``None`` when it is missing/malformed."""
    if analysis is None:
        return None
    raw = getattr(analysis, "confluence_factors_json", None)
    if not raw:
        return None
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
    except TypeError, ValueError, json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None
    scorecard = parsed.get(QUANT_SCORECARD_KEY)
    return scorecard if isinstance(scorecard, dict) else None


def validate_quant_scorecard(
    scorecard: dict[str, Any] | None,
    *,
    min_confidence: float,
    min_rr_ratio: float,
) -> tuple[bool, str]:
    """Validate an explicit quant scorecard against the canonical risk contract."""
    if not isinstance(scorecard, dict):
        return False, "quant_scorecard missing or malformed; execution blocked."

    missing = [key for key in _REQUIRED_FIELDS if key not in scorecard]
    if missing:
        return False, f"quant_scorecard missing required fields: {', '.join(missing)}."

    if scorecard.get("valid") is not True:
        return False, "quant_scorecard is marked invalid; execution blocked."

    if int(scorecard.get("scorecard_version") or 0) != QUANT_SCORECARD_VERSION:
        return False, "quant_scorecard version is unsupported; execution blocked."

    if not str(scorecard.get("strategy_id") or "").strip():
        return False, "quant_scorecard has no strategy_id; execution blocked."

    if str(scorecard.get("direction") or "").lower() not in ("buy", "sell"):
        return False, "quant_scorecard has no actionable direction; execution blocked."

    confidence = _finite_float(scorecard.get("confidence"))
    if confidence is None:
        return False, "quant_scorecard confidence is missing/non-finite; execution blocked."
    if confidence < float(min_confidence):
        return (
            False,
            f"quant_scorecard confidence {confidence:.2f} < {float(min_confidence):.2f}; execution blocked.",
        )

    rr_ratio = _finite_float(scorecard.get("rr_ratio"))
    if rr_ratio is None:
        return False, "quant_scorecard R:R is missing/non-finite; execution blocked."
    if rr_ratio < float(min_rr_ratio):
        return (
            False,
            f"quant_scorecard R:R {rr_ratio:.2f} < {float(min_rr_ratio):.2f}; execution blocked.",
        )

    return True, (
        f"quant_scorecard_ok(strategy={scorecard.get('strategy_id')}, confidence={confidence:.2f}, rr={rr_ratio:.2f})"
    )


_COUNCIL_REQUIRED_FIELDS = (
    "strategy_id",
    "asset_class",
    "archetype_id",
    "direction",
    "judge_decision",
    "judge_tier",
    "judge_tier_mult",
    "rr_ratio",
    "hard_veto",
    "hallucination_count",
    "score_drift",
    "ev_positive",
    "scorecard_version",
)


def extract_macro_council_scorecard(analysis: Any) -> dict[str, Any] | None:
    """Extract persisted ``macro_council_scorecard`` dict from ``AssetAnalysis.confluence_factors_json``."""
    raw = (
        analysis.get("confluence_factors_json")
        if isinstance(analysis, dict)
        else getattr(analysis, "confluence_factors_json", None)
    )
    if isinstance(raw, dict):
        parsed: Any = raw
    elif isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except TypeError, ValueError, json.JSONDecodeError:
            return None
    else:
        return None
    if not isinstance(parsed, dict):
        return None
    sc = parsed.get(MACRO_COUNCIL_SCORECARD_KEY)
    return sc if isinstance(sc, dict) else None


def build_macro_council_scorecard(
    *,
    asset_class: str,
    archetype_id: str,
    direction: str,
    judge_decision: str,
    judge_tier: str,
    judge_tier_mult: float,
    entry_price: Any,
    stop_loss: Any,
    take_profit: Any,
    hard_veto: bool,
    hallucination_count: int,
    score_drift: int,
    ev_positive: bool,
    trailing_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Construct canonical persisted scorecard for ``macro_regime_council`` trades."""
    rr_val = _risk_reward(entry_price, stop_loss, take_profit, direction)
    payload: dict[str, Any] = {
        "strategy_id": MACRO_COUNCIL_SLOT,
        "asset_class": str(asset_class).strip(),
        "archetype_id": str(archetype_id).strip().upper(),
        "direction": str(direction).strip().lower(),
        "judge_decision": str(judge_decision).strip().upper(),
        "judge_tier": str(judge_tier).strip().upper(),
        "judge_tier_mult": round(float(judge_tier_mult), 4),
        "rr_ratio": rr_val,
        "hard_veto": bool(hard_veto),
        "hallucination_count": int(hallucination_count),
        "score_drift": int(score_drift),
        "ev_positive": bool(ev_positive),
        "scorecard_version": MACRO_COUNCIL_SCORECARD_VERSION,
    }
    if isinstance(trailing_override, dict):
        payload["trailing_override"] = dict(trailing_override)
    return payload


def validate_macro_council_scorecard(
    scorecard: dict[str, Any] | None,
    *,
    min_rr_ratio: float,
) -> tuple[bool, str]:
    """Fail-closed validation of ``macro_council_scorecard`` against zero-hallucination & EV invariants."""
    if not isinstance(scorecard, dict):
        return False, "macro_council_scorecard missing or malformed; execution blocked."
    missing = [key for key in _COUNCIL_REQUIRED_FIELDS if key not in scorecard]
    if missing:
        return False, f"macro_council_scorecard missing required fields: {', '.join(missing)}."
    if int(scorecard.get("scorecard_version") or 0) != MACRO_COUNCIL_SCORECARD_VERSION:
        return False, "macro_council_scorecard version is unsupported; execution blocked."
    if str(scorecard.get("strategy_id") or "").strip().lower() != MACRO_COUNCIL_SLOT:
        return False, "macro_council_scorecard strategy_id mismatch; execution blocked."
    if str(scorecard.get("direction") or "").strip().lower() not in ("buy", "sell"):
        return False, "macro_council_scorecard has no actionable direction; execution blocked."
    if str(scorecard.get("judge_decision") or "").strip().upper() != "EXECUTE":
        return False, "macro_council_scorecard judge_decision is not EXECUTE; execution blocked."
    if scorecard.get("hard_veto") is not False:
        return False, "macro_council_scorecard hard_veto is active; execution blocked."
    if int(scorecard.get("hallucination_count") or 0) != 0 or int(scorecard.get("score_drift") or 0) != 0:
        return False, "macro_council_scorecard failed zero-hallucination/zero-drift check; execution blocked."
    if scorecard.get("ev_positive") is not True:
        return False, "macro_council_scorecard ev_positive is not True; execution blocked."
    tier_mult = _finite_float(scorecard.get("judge_tier_mult"))
    if tier_mult is None or not (0.50 <= tier_mult <= 1.00):
        return False, "macro_council_scorecard judge_tier_mult out of bounds [0.50, 1.00]; execution blocked."
    rr_ratio = _finite_float(scorecard.get("rr_ratio"))
    if rr_ratio is None or rr_ratio < float(min_rr_ratio):
        return (
            False,
            f"macro_council_scorecard R:R {rr_ratio} < {float(min_rr_ratio):.2f}; execution blocked.",
        )
    return True, (
        f"macro_council_scorecard_ok(arch={scorecard.get('archetype_id')}, "
        f"tier={scorecard.get('judge_tier')}, rr={rr_ratio:.2f})"
    )


__all__ = [
    "AI_DISCRETIONARY_SLOT",
    "MACRO_COUNCIL_SCORECARD_KEY",
    "MACRO_COUNCIL_SCORECARD_VERSION",
    "MACRO_COUNCIL_SLOT",
    "QUANT_SCORECARD_KEY",
    "QUANT_SCORECARD_VERSION",
    "attach_quant_scorecard",
    "build_macro_council_scorecard",
    "build_quant_scorecard",
    "evaluate_analysis_scorecard",
    "extract_confluence_factors",
    "extract_macro_council_scorecard",
    "extract_quant_scorecard",
    "find_conflicting_exposure_row",
    "is_ai_discretionary_source",
    "is_concordant_source",
    "is_macro_council_source",
    "is_quant_brier_exempt_source",
    "is_quantitative_source",
    "resolve_effective_strategy_slot",
    "validate_macro_council_scorecard",
    "validate_quant_scorecard",
]
