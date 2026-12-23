"""Pure deterministic OOS graduation evaluator for visual conviction sizing.

Locked to ``shadow_telemetry`` unless sample-size, calibration, skill, rank-IC,
and owner-approval gates all pass. Applies hysteresis revert once ``active``
and fails closed on missing, non-finite, bool, fractional, or negative inputs.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Optional

SHADOW_MODE = "shadow_telemetry"
ACTIVE_MODE = "active"
MIN_TRACK_N = 100
MIN_SLEEVE_N = 25
PROMOTE_MAX_ECE = 0.06
PROMOTE_MIN_BSS_LOWER_CI = 0.0
PROMOTE_MIN_RANK_IC_60D = 0.0
REVERT_MAX_ECE = 0.08
REVERT_MIN_BSS_LOWER_CI = -0.01
REVERT_MIN_RANK_IC_60D = -0.01


@dataclass(frozen=True)
class VisualGraduationResult:
    """Immutable decision payload returned by ``evaluate_visual_graduation``."""

    mode: str
    promoted: bool
    reverted: bool
    reasons: tuple[str, ...]


def _parse_nonneg_int(raw: Any) -> Optional[int]:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    fval = float(raw)
    if not math.isfinite(fval) or fval < 0.0 or not fval.is_integer():
        return None
    return int(fval)


def _parse_finite_float(raw: Any) -> Optional[float]:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    fval = float(raw)
    return fval if math.isfinite(fval) else None


def _validate_metrics(
    metrics: Mapping[str, Any],
) -> tuple[Optional[tuple[int, int, float, float, float]], tuple[str, ...]]:
    errors: list[str] = []
    track_n = _parse_nonneg_int(metrics.get("track_n"))
    sleeve_n = _parse_nonneg_int(metrics.get("sleeve_n"))
    ece = _parse_finite_float(metrics.get("ece"))
    bss_lower_ci = _parse_finite_float(metrics.get("bss_lower_ci"))
    rank_ic_60d = _parse_finite_float(metrics.get("rank_ic_60d"))
    if track_n is None:
        errors.append("invalid_track_n")
    if sleeve_n is None:
        errors.append("invalid_sleeve_n")
    if ece is None or ece < 0.0:
        errors.append("invalid_ece")
    if bss_lower_ci is None:
        errors.append("invalid_bss_lower_ci")
    if rank_ic_60d is None:
        errors.append("invalid_rank_ic_60d")
    if errors:
        return None, tuple(errors)
    assert track_n is not None and sleeve_n is not None
    assert ece is not None and bss_lower_ci is not None and rank_ic_60d is not None
    return (track_n, sleeve_n, ece, bss_lower_ci, rank_ic_60d), ()


def _shadow(reverted: bool, reasons: tuple[str, ...]) -> VisualGraduationResult:
    return VisualGraduationResult(mode=SHADOW_MODE, promoted=False, reverted=reverted, reasons=reasons)


def evaluate_visual_graduation(
    metrics: Optional[Mapping[str, Any]],
    *,
    current_mode: str = SHADOW_MODE,
    visual_conviction_auto_promote_approved: bool = False,
) -> VisualGraduationResult:
    """Evaluate whether visual conviction sizing may operate in ``active`` mode."""
    is_active = str(current_mode or "").strip().lower() == ACTIVE_MODE
    if visual_conviction_auto_promote_approved is not True:
        return _shadow(is_active, ("owner_approval_required",))
    if not isinstance(metrics, Mapping):
        return _shadow(is_active, ("metrics_missing",))
    parsed, errors = _validate_metrics(metrics)
    if parsed is None:
        return _shadow(is_active, errors)

    track_n, sleeve_n, ece, bss_lower_ci, rank_ic_60d = parsed
    sample_failures: list[str] = []
    if track_n < MIN_TRACK_N:
        sample_failures.append("insufficient_track_n")
    if sleeve_n < MIN_SLEEVE_N:
        sample_failures.append("insufficient_sleeve_n")
    if sample_failures:
        return _shadow(is_active, tuple(sample_failures))

    if is_active:
        breaches: list[str] = []
        if ece > REVERT_MAX_ECE:
            breaches.append("ece_hysteresis_breach")
        if bss_lower_ci <= REVERT_MIN_BSS_LOWER_CI:
            breaches.append("bss_lower_ci_hysteresis_breach")
        if rank_ic_60d <= REVERT_MIN_RANK_IC_60D:
            breaches.append("rank_ic_60d_hysteresis_breach")
        if breaches:
            return _shadow(True, tuple(breaches))
        return VisualGraduationResult(mode=ACTIVE_MODE, promoted=True, reverted=False, reasons=("hysteresis_hold",))

    failures: list[str] = []
    if ece > PROMOTE_MAX_ECE:
        failures.append("ece_above_threshold")
    if bss_lower_ci <= PROMOTE_MIN_BSS_LOWER_CI:
        failures.append("bss_lower_ci_non_positive")
    if rank_ic_60d <= PROMOTE_MIN_RANK_IC_60D:
        failures.append("rank_ic_60d_non_positive")
    if failures:
        return _shadow(False, tuple(failures))
    return VisualGraduationResult(mode=ACTIVE_MODE, promoted=True, reverted=False, reasons=("oos_graduation_passed",))
