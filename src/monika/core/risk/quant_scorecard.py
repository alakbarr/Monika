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

_QUANT_DECISION_SOURCES = ("edge_registry",)
AI_DISCRETIONARY_SLOT = "ai_confluence"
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


def resolve_effective_strategy_slot(
    source_strategy_id: str | None,
    decision_source: str | None = None,
) -> str | None:
    """Resolve canonical slot ownership for duplicate, cooldown, and hedging guards.

    Discretionary AI analyses map to the single canonical ``"ai_confluence"``
    slot even when historical DB rows left ``source_strategy_id=None`` or stored
    an arbitrary playbook label, while unknown/manual ``(None, None)`` rows
    return ``None`` so callers fail closed as a symbol-wide blocker.
    """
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
    """Return True when the trade resolves to the canonical AI discretionary slot."""
    return resolve_effective_strategy_slot(source_strategy_id, decision_source) == AI_DISCRETIONARY_SLOT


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
) -> tuple[bool, str]:
    """Single source of truth for the analysis scorecard requirement.

    * Quantitative sources must carry an explicit, valid ``quant_scorecard``.
    * LLM sources must carry the equivalent LLM scorecard (confluence + priced-in).
    * Concordant sources accept either one, because the analysis may originate
      from the LLM leg or from the quant leg (edge-registry analyses are
      relabelled ``concordant`` by the arbitration node).
    """
    source = str(decision_source or "").strip().lower()
    label = source or "analysis"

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


__all__ = [
    "AI_DISCRETIONARY_SLOT",
    "QUANT_SCORECARD_KEY",
    "QUANT_SCORECARD_VERSION",
    "attach_quant_scorecard",
    "build_quant_scorecard",
    "evaluate_analysis_scorecard",
    "extract_confluence_factors",
    "extract_quant_scorecard",
    "find_conflicting_exposure_row",
    "is_ai_discretionary_source",
    "is_concordant_source",
    "is_quantitative_source",
    "resolve_effective_strategy_slot",
    "validate_quant_scorecard",
]
