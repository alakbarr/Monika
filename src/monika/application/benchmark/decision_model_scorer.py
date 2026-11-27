"""
Deterministic scorer for Decision Models — evaluates accuracy, latency, calibration, and schema adherence.
Zero Generation Model Judge cost — 100% reproducible and fast.
"""

from typing import Any, Dict, List, Optional

from monika.application.benchmark.config import (
    DECISION_LATENCY_CEILING_MS,
    DECISION_LATENCY_TARGET_MS,
    DECISION_WEIGHT_ACCURACY,
    DECISION_WEIGHT_CALIBRATION,
    DECISION_WEIGHT_LATENCY,
    DECISION_WEIGHT_SCHEMA,
)

IMPACT_ORDINAL_RANKS = {
    "BREAKING": 4,
    "HIGH": 3,
    "MEDIUM": 2,
    "LOW": 1,
    "NONE": 0,
}


def _score_accuracy(
    output: Dict[str, Any],
    expected: Dict[str, Any],
    questions: Optional[List[Dict[str, Any]]],
    allow_ordinal_grace: bool = True,
) -> float:
    """Calculates accuracy (0.0 - 10.0) based on exact/directional matches against expected answers."""
    if not output or not expected:
        return 0.0

    matches = 0.0
    total_checks = 0

    for key, exp_val in expected.items():
        if key.endswith("_confidence_min") or key.endswith("_tolerance"):
            continue

        total_checks += 1
        out_val = output.get(key)
        if out_val is None:
            continue

        # Exact match (bool, str enum, int score)
        if out_val == exp_val:
            matches += 1.0
        elif isinstance(exp_val, str) and isinstance(out_val, str) and exp_val.lower() == out_val.lower():
            matches += 1.0
        elif (
            allow_ordinal_grace
            and isinstance(exp_val, str)
            and isinstance(out_val, str)
            and exp_val.upper() in IMPACT_ORDINAL_RANKS
            and out_val.upper() in IMPACT_ORDINAL_RANKS
        ):
            diff = abs(IMPACT_ORDINAL_RANKS[exp_val.upper()] - IMPACT_ORDINAL_RANKS[out_val.upper()])
            if diff == 1:
                # 75% credit for adjacent tier on ordinal impact scale
                matches += 0.75
        elif isinstance(exp_val, (int, float)) and isinstance(out_val, (int, float)):
            tol = expected.get(f"{key}_tolerance", 0.0)
            if abs(out_val - exp_val) <= tol:
                matches += 1.0

    return round((matches / total_checks) * 10.0, 2) if total_checks > 0 else 0.0


def _score_latency(
    latency_s: float, target_ms: float = DECISION_LATENCY_TARGET_MS, ceiling_ms: float = DECISION_LATENCY_CEILING_MS
) -> float:
    """
    Evaluates sub-second latency performance (0.0 - 10.0).
    <= target_ms -> 10.0
    >= ceiling_ms -> 0.0
    Linear decay between target and ceiling.
    """
    latency_ms = latency_s * 1000.0
    if latency_ms <= target_ms:
        return 10.0
    if latency_ms >= ceiling_ms:
        return 0.0
    decay_range = ceiling_ms - target_ms
    score = 10.0 * (1.0 - (latency_ms - target_ms) / decay_range)
    return round(max(0.0, min(10.0, score)), 2)


def _score_calibration(output: Dict[str, Any], expected: Dict[str, Any]) -> float:
    """
    Evaluates confidence calibration (0.0 - 10.0).
    Rewards high confidence when correct, penalizes overconfidence on incorrect predictions.
    """
    if not output or not expected:
        return 0.0

    brier_terms = []
    for key, exp_val in expected.items():
        if key.endswith("_confidence_min"):
            base_key = key.replace("_confidence_min", "")
            out_conf = output.get(f"{base_key}_confidence", output.get("confidence", 1.0))
            try:
                out_conf = float(out_conf)
            except ValueError, TypeError:
                out_conf = 0.5
            out_conf = max(0.0, min(1.0, out_conf))

            # Did the model match the expected target?
            out_val = output.get(base_key)
            exp_val = expected.get(base_key)
            if isinstance(out_val, str) and isinstance(exp_val, str):
                is_correct = out_val.strip().lower() == exp_val.strip().lower()
            else:
                is_correct = out_val == exp_val
            outcome = 1.0 if is_correct else 0.0
            brier_terms.append((out_conf - outcome) ** 2)

    if not brier_terms:
        return 10.0  # No explicit calibration requirements

    mean_brier = sum(brier_terms) / len(brier_terms)
    # Brier score ranges from 0.0 (perfect) to 1.0 (completely miscalibrated)
    cal_score = max(0.0, (1.0 - mean_brier) * 10.0)
    return round(cal_score, 2)


def _score_schema(output: Dict[str, Any], questions: Optional[List[Dict[str, Any]]]) -> float:
    """Evaluates strict adherence to structured types and zero prose leakage (0.0 - 10.0)."""
    if not isinstance(output, dict) or not output:
        return 0.0

    score = 10.0
    # Deduct for missing questions
    if questions:
        for q in questions:
            q_name = q.get("name") if isinstance(q, dict) else str(q)
            if q_name and q_name not in output:
                score -= 2.5

    # Check for unwanted raw text dumps / prose leakage
    raw_text = str(output)
    if "```" in raw_text or "Here is the analysis" in raw_text:
        score -= 3.0

    return max(0.0, round(score, 2))


def score_decision_model(
    output: Dict[str, Any],
    expected: Dict[str, Any],
    latency_s: float,
    questions: Optional[List[Dict[str, Any]]] = None,
    target_latency_ms: float = DECISION_LATENCY_TARGET_MS,
    ceiling_latency_ms: float = DECISION_LATENCY_CEILING_MS,
    allow_ordinal_grace: bool = True,
) -> Dict[str, Any]:
    """
    Complete composite evaluation for Decision Model outputs.
    """
    acc = _score_accuracy(output, expected, questions, allow_ordinal_grace=allow_ordinal_grace)
    exact_acc = _score_accuracy(output, expected, questions, allow_ordinal_grace=False)
    lat = _score_latency(latency_s, target_ms=target_latency_ms, ceiling_ms=ceiling_latency_ms)
    cal = _score_calibration(output, expected)
    sch = _score_schema(output, questions)

    overall = (
        DECISION_WEIGHT_ACCURACY * acc
        + DECISION_WEIGHT_LATENCY * lat
        + DECISION_WEIGHT_CALIBRATION * cal
        + DECISION_WEIGHT_SCHEMA * sch
    )

    # Compute ordinal tier distance if applicable
    ord_dist = 0
    exp_impact = expected.get("impact")
    out_impact = output.get("impact")
    if (
        isinstance(exp_impact, str)
        and isinstance(out_impact, str)
        and exp_impact.upper() in IMPACT_ORDINAL_RANKS
        and out_impact.upper() in IMPACT_ORDINAL_RANKS
    ):
        ord_dist = abs(IMPACT_ORDINAL_RANKS[exp_impact.upper()] - IMPACT_ORDINAL_RANKS[out_impact.upper()])

    return {
        "accuracy_score": acc,
        "exact_accuracy_score": exact_acc,
        "ordinal_tier_distance": ord_dist,
        "is_exact_match": (exact_acc == 10.0),
        "is_adjacent_match": (ord_dist <= 1),
        "latency_score": lat,
        "calibration_score": cal,
        "schema_score": sch,
        "overall_score": round(overall, 2),
        "latency_ms": round(latency_s * 1000.0, 1),
        "target_latency_ms": target_latency_ms,
        "ceiling_latency_ms": ceiling_latency_ms,
    }
