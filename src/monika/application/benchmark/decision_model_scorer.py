"""
Deterministic scorer for Decision Models — evaluates accuracy, latency, calibration, and schema adherence.
Zero Generation Model Judge cost — 100% reproducible and fast.
"""

from collections.abc import Mapping
from typing import Any, Dict, List, Optional

from monika.application.benchmark.config import (
    DECISION_LATENCY_CEILING_MS,
    DECISION_LATENCY_TARGET_MS,
    DECISION_WEIGHT_ACCURACY,
    DECISION_WEIGHT_CALIBRATION,
    DECISION_WEIGHT_LATENCY,
    DECISION_WEIGHT_SCHEMA,
)
from monika.core.primitives.decision_primitives import safe_finite_float, shannon_entropy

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


def _resolve_output_confidence(output: Mapping[str, Any], base_key: str) -> float:
    """Resolve confidence for `base_key`, checking `_confidences[base_key]` first (BUG-6 fix)."""
    conf_map = output.get("_confidences")
    raw_conf: Any = None
    if isinstance(conf_map, Mapping) and base_key in conf_map:
        raw_conf = conf_map.get(base_key)
    if raw_conf is None:
        noul_map = output.get("_noul_probs")
        if isinstance(noul_map, Mapping) and base_key in noul_map:
            p_true = safe_finite_float(noul_map.get(base_key))
            if p_true is not None:
                raw_conf = max(p_true, 1.0 - p_true)
    if raw_conf is None:
        prob_map = output.get("_probabilities")
        dist = prob_map.get(base_key) if isinstance(prob_map, Mapping) else None
        if isinstance(dist, Mapping) and dist:
            vals = [v for v in (safe_finite_float(x) for x in dist.values()) if v is not None]
            if vals:
                raw_conf = max(vals)
    if raw_conf is None:
        raw_conf = output.get(f"{base_key}_confidence", output.get("confidence", 1.0))
    parsed = safe_finite_float(raw_conf)
    if parsed is None:
        return 0.5
    return max(0.0, min(1.0, parsed))


def _compute_ece_and_bss(pairs: list[tuple[float, float]], n_bins: int = 10) -> tuple[float, float, float]:
    """Compute (mean_brier, expected_calibration_error, brier_skill_score)."""
    if not pairs:
        return 0.0, 0.0, 0.0
    n = float(len(pairs))
    mean_brier = sum((p - y) ** 2 for p, y in pairs) / n
    y_bar = sum(y for _, y in pairs) / n
    brier_ref = y_bar * (1.0 - y_bar)
    bss = 1.0 - (mean_brier / brier_ref) if brier_ref > 1e-12 else 0.0

    bins: list[list[tuple[float, float]]] = [[] for _ in range(n_bins)]
    for p, y in pairs:
        idx = min(n_bins - 1, max(0, int(p * n_bins)))
        bins[idx].append((p, y))
    ece = 0.0
    for bucket in bins:
        if not bucket:
            continue
        b_len = float(len(bucket))
        avg_p = sum(p for p, _ in bucket) / b_len
        avg_y = sum(y for _, y in bucket) / b_len
        ece += (b_len / n) * abs(avg_p - avg_y)
    return round(mean_brier, 4), round(ece, 4), round(bss, 4)


def _compute_entropy_and_abstention(
    output: Mapping[str, Any],
    expected: Mapping[str, Any],
    questions: Optional[List[Dict[str, Any]]],
) -> tuple[float, float]:
    """Compute mean response entropy across probabilities and abstention/indeterminate rate."""
    ent_values: list[float] = []
    ent_map = output.get("_entropies")
    if isinstance(ent_map, Mapping):
        for val in ent_map.values():
            parsed = safe_finite_float(val)
            if parsed is not None:
                ent_values.append(parsed)
    if not ent_values:
        prob_map = output.get("_probabilities")
        if isinstance(prob_map, Mapping):
            for dist in prob_map.values():
                if isinstance(dist, Mapping) and dist:
                    ent_values.append(shannon_entropy(dist))

    eval_keys: list[str] = []
    if questions:
        for q in questions:
            q_name = q.get("name") if isinstance(q, dict) else str(q)
            if q_name:
                eval_keys.append(q_name)
    else:
        for k in expected:
            if not k.endswith("_confidence_min") and not k.endswith("_tolerance"):
                eval_keys.append(k)

    abstained = 0
    for k in eval_keys:
        val = output.get(k)
        if val is None or (isinstance(val, str) and val.strip().lower() == "indeterminate"):
            abstained += 1
    mean_ent = round(sum(ent_values) / len(ent_values), 4) if ent_values else 0.0
    abst_rate = round(abstained / len(eval_keys), 4) if eval_keys else 0.0
    return mean_ent, abst_rate


def _is_expected_match(out_val: Any, exp_val: Any) -> bool:
    if isinstance(out_val, str) and isinstance(exp_val, str):
        return out_val.strip().lower() == exp_val.strip().lower()
    return out_val == exp_val


def _calibration_pairs(output: Dict[str, Any], expected: Dict[str, Any]) -> list[tuple[float, float]]:
    pairs: list[tuple[float, float]] = []
    for key in expected:
        if not key.endswith("_confidence_min"):
            continue
        base_key = key.replace("_confidence_min", "")
        pairs.append(
            (
                _resolve_output_confidence(output, base_key),
                1.0 if _is_expected_match(output.get(base_key), expected.get(base_key)) else 0.0,
            )
        )
    if not pairs:
        for key, exp_val in expected.items():
            if (
                key in ("meta", "notes", "expected_answers")
                or key.endswith("_confidence_min")
                or key.endswith("_tolerance")
            ):
                continue
            pairs.append(
                (_resolve_output_confidence(output, key), 1.0 if _is_expected_match(output.get(key), exp_val) else 0.0)
            )
    return pairs


def _score_calibration(output: Dict[str, Any], expected: Dict[str, Any]) -> float:
    """
    Evaluates confidence calibration (0.0 - 10.0).
    Rewards high confidence when correct, penalizes overconfidence on incorrect predictions.
    """
    if not output or not expected:
        return 0.0

    pairs = _calibration_pairs(output, expected)
    if not pairs:
        return 10.0  # No explicit calibration requirements

    mean_brier, _, _ = _compute_ece_and_bss(pairs)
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

    cal_pairs = _calibration_pairs(output, expected) if output and expected else []
    mean_brier, ece, bss = _compute_ece_and_bss(cal_pairs)
    mean_entropy, abstention_rate = _compute_entropy_and_abstention(output or {}, expected or {}, questions)

    return {
        "accuracy_score": acc,
        "exact_accuracy_score": exact_acc,
        "ordinal_tier_distance": ord_dist,
        "is_exact_match": (exact_acc == 10.0),
        "is_adjacent_match": (ord_dist <= 1),
        "latency_score": lat,
        "calibration_score": cal,
        "mean_brier": mean_brier,
        "ece": ece,
        "brier_skill_score": bss,
        "mean_entropy": mean_entropy,
        "abstention_rate": abstention_rate,
        "schema_score": sch,
        "overall_score": round(overall, 2),
        "latency_ms": round(latency_s * 1000.0, 1),
        "target_latency_ms": target_latency_ms,
        "ceiling_latency_ms": ceiling_latency_ms,
    }
