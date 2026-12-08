"""Scalar/boolean parsing and uncertainty statistics for Decision Model primitives."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import math
from typing import Any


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


__all__ = [
    "extract_binary_prob",
    "parse_noul_bool",
    "safe_finite_float",
    "score_distribution_stats",
    "shannon_entropy",
]
