# ==============================================================================
# File: domain/indicators/custom_indicator_validator.py
# ==============================================================================

"""
Custom Indicator Quantitative Fortress (Dual Invariance & Statistical Honesty).

Pure domain module (zero infrastructure/application/interface dependencies):
- Re-exports AST/symtable guard & fresh-namespace isolation from `_custom_indicator_ast.py`.
- Dual Invariance Anti-Lookahead Proof (dense tail truncation + multi-pivot OHLCV future shock).
- 3-Way Split + Walk-Forward + Minimum Signal Support + Wilson 95% CI Lower Bound + Brier/ECE
  + Honest Feasibility Stop when all-bar accuracy cannot clear target threshold honestly.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
import math
from typing import Any

import numpy as np
import pandas as pd

from monika.domain.indicators._custom_indicator_ast import (
    ALLOWED_INDICATOR_IMPORTS,
    FORBIDDEN_DATAFRAME_METHODS,
    FORBIDDEN_INDICATOR_CALLS,
    FRAME_ESCAPE_ATTRS,
    MAX_INDICATOR_CODE_BYTES,
    _restricted_import,
    execute_custom_indicator_fresh,
    normalize_indicator_output,
    normalize_ohlcv_frame,
    validate_custom_indicator_ast,
)

_WILSON_Z_95 = 1.959963984540054


@dataclass(frozen=True)
class DualInvarianceResult:
    """Result of Dual Invariance (truncation + future shock) and determinism verification."""

    passed: bool
    reason: str
    truncated_cutoffs_checked: int = 0
    future_shock_pivots_checked: int = 0
    finite_bars: int = 0
    max_truncation_diff: float = 0.0
    max_shock_diff: float = 0.0
    unit_bounded: bool = False


def verify_dual_invariance(
    code_str: str,
    df: pd.DataFrame,
    *,
    require_unit_bounds: bool = False,
    min_finite_bars: int = 20,
    runner_fn: Callable[[pd.DataFrame], dict[str, np.ndarray]] | None = None,
) -> DualInvarianceResult:
    """Prove strict causality, determinism, and [0,1] bounds via Dual Invariance checks."""
    clean_df = normalize_ohlcv_frame(df)
    n = len(clean_df)
    if n < max(40, min_finite_bars + 10):
        return DualInvarianceResult(
            passed=False,
            reason=f"Insufficient OHLCV bars for Dual Invariance ({n} < {max(40, min_finite_bars + 10)}).",
        )

    exec_fn = runner_fn or (
        lambda sub_df: execute_custom_indicator_fresh(code_str, sub_df, require_unit_bounds=require_unit_bounds)
    )
    try:
        full_1 = exec_fn(clean_df.copy(deep=True))
        full_2 = exec_fn(clean_df.copy(deep=True))
    except Exception as exc:
        return DualInvarianceResult(passed=False, reason=str(exc))

    base_vals = full_1["values"]
    if not np.allclose(base_vals, full_2["values"], rtol=1e-9, atol=1e-9, equal_nan=True):
        return DualInvarianceResult(passed=False, reason="Non-deterministic output detected across fresh invocations.")

    finite_count = int(np.sum(np.isfinite(base_vals)))
    if finite_count < min_finite_bars:
        return DualInvarianceResult(
            passed=False,
            reason=f"Insufficient finite bars ({finite_count} < minimum {min_finite_bars}).",
            finite_bars=finite_count,
        )

    # 1. Dense Tail Truncation + Midpoint Truncation
    mid_cut = max(min_finite_bars, n // 2)
    tail_cuts = [max(min_finite_bars, n - k) for k in range(1, min(12, max(2, n // 4)) + 1)]
    cutoffs = sorted({mid_cut, min(n - 1, mid_cut + 1), *tail_cuts})

    max_trunc_diff = 0.0
    for cut in cutoffs:
        sub_df = clean_df.iloc[:cut].copy(deep=True)
        try:
            trunc_out = exec_fn(sub_df)
        except Exception as exc:
            return DualInvarianceResult(passed=False, reason=f"Truncation execution failed at n={cut}: {exc}")
        t_last = cut - 1
        a = float(base_vals[t_last])
        b = float(trunc_out["values"][t_last])
        if math.isfinite(a) != math.isfinite(b):
            return DualInvarianceResult(
                passed=False,
                reason=f"LOOKAHEAD_TRUNCATION_DRIFT: NaN/finite mismatch at bar {t_last} under n={cut}.",
                finite_bars=finite_count,
            )
        if math.isfinite(a) and math.isfinite(b):
            diff = abs(a - b)
            max_trunc_diff = max(max_trunc_diff, diff)
            if diff > 1e-6 * max(1.0, abs(a)):
                return DualInvarianceResult(
                    passed=False,
                    reason=f"LOOKAHEAD_TRUNCATION_DRIFT at bar {t_last} (n={cut}): diff={diff:.3e}.",
                    truncated_cutoffs_checked=len(cutoffs),
                    finite_bars=finite_count,
                    max_truncation_diff=max_trunc_diff,
                )

    # 2. Same-Length Multi-Pivot Future-Shock Perturbation (multiplicative + additive + index shift)
    pivots = sorted({mid_cut - 1, max(min_finite_bars, n - 25)})
    max_shock_diff = 0.0
    for pivot in pivots:
        shocked = clean_df.copy(deep=True)
        sl = slice(pivot + 1, None)
        shocked.iloc[sl, shocked.columns.get_loc("open")] = shocked["open"].iloc[sl] * 1.35 + 0.025
        shocked.iloc[sl, shocked.columns.get_loc("high")] = shocked["high"].iloc[sl] * 1.45 + 0.05
        shocked.iloc[sl, shocked.columns.get_loc("low")] = np.maximum(1e-6, shocked["low"].iloc[sl] * 0.65 - 0.015)
        shocked.iloc[sl, shocked.columns.get_loc("close")] = shocked["close"].iloc[sl] * 1.30 + 0.02
        shocked.iloc[sl, shocked.columns.get_loc("volume")] = (shocked["volume"].iloc[sl] + 150.0) * 5.0
        if isinstance(shocked.index, pd.DatetimeIndex):
            new_idx = list(shocked.index)
            for j in range(pivot + 1, len(new_idx)):
                new_idx[j] = new_idx[j] + pd.Timedelta(hours=6)
            shocked.index = pd.DatetimeIndex(new_idx)

        try:
            shock_out = exec_fn(shocked)
        except Exception as exc:
            return DualInvarianceResult(passed=False, reason=f"Future-shock execution failed at pivot={pivot}: {exc}")

        pref_base = base_vals[: pivot + 1]
        pref_shock = shock_out["values"][: pivot + 1]
        if not np.array_equal(np.isfinite(pref_base), np.isfinite(pref_shock)):
            return DualInvarianceResult(
                passed=False,
                reason=f"LOOKAHEAD_FUTURE_SHOCK_LEAK: NaN mask changed in prefix <= {pivot}.",
                truncated_cutoffs_checked=len(cutoffs),
                finite_bars=finite_count,
            )
        mask = np.isfinite(pref_base)
        if np.any(mask):
            diffs = np.abs(pref_base[mask] - pref_shock[mask])
            local_max = float(np.max(diffs))
            max_shock_diff = max(max_shock_diff, local_max)
            tols = 1e-6 * np.maximum(1.0, np.abs(pref_base[mask]))
            if bool(np.any(diffs > tols)):
                return DualInvarianceResult(
                    passed=False,
                    reason=f"LOOKAHEAD_FUTURE_SHOCK_LEAK in prefix <= {pivot}: max_diff={local_max:.3e}.",
                    truncated_cutoffs_checked=len(cutoffs),
                    future_shock_pivots_checked=len(pivots),
                    finite_bars=finite_count,
                    max_truncation_diff=max_trunc_diff,
                    max_shock_diff=max_shock_diff,
                )

    finite_base = base_vals[np.isfinite(base_vals)]
    is_unit = bool(float(np.min(finite_base)) >= 0.0 and float(np.max(finite_base)) <= 1.0)
    return DualInvarianceResult(
        passed=True,
        reason="Dual Invariance, Determinism, and Anti-Mutation verified.",
        truncated_cutoffs_checked=len(cutoffs),
        future_shock_pivots_checked=len(pivots),
        finite_bars=finite_count,
        max_truncation_diff=max_trunc_diff,
        max_shock_diff=max_shock_diff,
        unit_bounded=is_unit,
    )


def wilson_lower_bound(wins: int, n: int, z: float = _WILSON_Z_95) -> float:
    """Compute exact 95% Wilson score confidence interval lower bound; fail-closed 0.0 if n <= 0."""
    if n <= 0 or wins < 0:
        return 0.0
    clipped_wins = min(wins, n)
    p_hat = clipped_wins / float(n)
    z2 = z * z
    denom = 1.0 + z2 / float(n)
    center = p_hat + z2 / (2.0 * float(n))
    rad = z * math.sqrt((p_hat * (1.0 - p_hat) + z2 / (4.0 * float(n))) / float(n))
    return max(0.0, min(1.0, (center - rad) / denom))


def compute_brier_and_ece(
    probs: Sequence[float] | np.ndarray,
    outcomes: Sequence[float] | np.ndarray,
    *,
    n_bins: int = 10,
) -> tuple[float, float]:
    """Compute Brier Score and Expected Calibration Error across binary outcomes."""
    p_arr = np.asarray(probs, dtype=np.float64)
    y_arr = np.asarray(outcomes, dtype=np.float64)
    mask = np.isfinite(p_arr) & np.isfinite(y_arr)
    if not np.any(mask):
        return 1.0, 1.0
    p_clean = np.clip(p_arr[mask], 0.0, 1.0)
    y_clean = np.clip(y_arr[mask], 0.0, 1.0)
    brier = float(np.mean((p_clean - y_clean) ** 2))
    edges = np.linspace(0.0, 1.0, n_bins + 1)
    ece = 0.0
    total = float(len(p_clean))
    for idx in range(n_bins):
        lo, hi = float(edges[idx]), float(edges[idx + 1])
        in_bin = (p_clean >= lo) & (p_clean <= hi if idx == n_bins - 1 else p_clean < hi)
        cnt = int(np.sum(in_bin))
        if cnt > 0:
            ece += (cnt / total) * abs(float(np.mean(y_clean[in_bin])) - float(np.mean(p_clean[in_bin])))
    return brier, float(ece)


@dataclass(frozen=True)
class QuantFortressReport:
    """Complete verification scorecard for custom indicators."""

    passed_security_and_causality: bool
    validation_status: str  # "validated" | "feasibility_stop" | "rejected"
    honest_feasibility_stop: bool
    reason: str
    total_bars: int = 0
    oos_signals: int = 0
    holdout_signals: int = 0
    oos_accuracy: float = 0.0
    holdout_accuracy: float = 0.0
    wilson_lcb_95: float = 0.0
    brier_score: float = 1.0
    ece: float = 1.0
    selective_signals: int = 0
    selective_accuracy: float | None = None
    selective_wilson_lcb: float | None = None
    walk_forward_accuracies: list[float] = field(default_factory=list)
    dual_invariance: DualInvarianceResult | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed_security_and_causality": self.passed_security_and_causality,
            "validation_status": self.validation_status,
            "honest_feasibility_stop": self.honest_feasibility_stop,
            "reason": self.reason,
            "total_bars": self.total_bars,
            "oos_signals": self.oos_signals,
            "holdout_signals": self.holdout_signals,
            "oos_accuracy": round(self.oos_accuracy, 4),
            "holdout_accuracy": round(self.holdout_accuracy, 4),
            "wilson_lcb_95": round(self.wilson_lcb_95, 4),
            "brier_score": round(self.brier_score, 4),
            "ece": round(self.ece, 4),
            "selective_signals": self.selective_signals,
            "selective_accuracy": round(self.selective_accuracy, 4) if self.selective_accuracy is not None else None,
            "selective_wilson_lcb": round(self.selective_wilson_lcb, 4)
            if self.selective_wilson_lcb is not None
            else None,
            "walk_forward_accuracies": [round(a, 4) for a in self.walk_forward_accuracies],
        }


def _to_probability_scale(vals: np.ndarray) -> np.ndarray:
    finite = vals[np.isfinite(vals)]
    if len(finite) == 0:
        return np.full_like(vals, 0.5, dtype=np.float64)
    lo, hi = float(np.min(finite)), float(np.max(finite))
    if lo >= 0.0 and hi <= 1.0:
        return vals
    if lo >= -1.0 and hi <= 1.0:
        return 0.5 + 0.5 * vals
    # Bounded monotonic compression onto (0, 1) using centered z-scale within evaluated slice
    mean_v = float(np.mean(finite))
    std_v = float(np.std(finite))
    z = (vals - mean_v) / (std_v if std_v > 1e-9 else 1.0)
    return 1.0 / (1.0 + np.exp(-np.clip(z, -20.0, 20.0)))


def evaluate_custom_indicator_quant_fortress(
    code_str: str,
    df: pd.DataFrame,
    *,
    horizon_bars: int = 5,
    target_accuracy: float = 0.80,
    min_signals: int = 20,
    require_unit_bounds: bool = False,
    runner_fn: Callable[[pd.DataFrame], dict[str, np.ndarray]] | None = None,
) -> QuantFortressReport:
    """Run AST + Dual Invariance + 3-Way Split + Walk-Forward + Wilson CI + Brier + Honest Feasibility Stop."""
    clean_df = normalize_ohlcv_frame(df)
    n = len(clean_df)
    horizon = max(1, min(48, int(horizon_bars)))
    min_required = max(80, min_signals * 2 + horizon + 10)
    if n < min_required:
        return QuantFortressReport(
            passed_security_and_causality=False,
            validation_status="rejected",
            honest_feasibility_stop=False,
            reason=f"Minimal {min_required} bar OHLCV dibutuhkan untuk validasi 3-way & holdout (tersedia {n}).",
            total_bars=n,
        )

    exec_fn = runner_fn or (
        lambda sub_df: execute_custom_indicator_fresh(code_str, sub_df, require_unit_bounds=require_unit_bounds)
    )
    inv = verify_dual_invariance(
        code_str,
        clean_df,
        require_unit_bounds=require_unit_bounds,
        min_finite_bars=min_signals,
        runner_fn=exec_fn,
    )
    if not inv.passed:
        return QuantFortressReport(
            passed_security_and_causality=False,
            validation_status="rejected",
            honest_feasibility_stop=False,
            reason=inv.reason,
            total_bars=n,
            dual_invariance=inv,
        )

    out_full = exec_fn(clean_df.copy(deep=True))
    raw_vals = out_full["values"]
    probs_all = _to_probability_scale(raw_vals)

    closes = clean_df["close"].to_numpy(dtype=np.float64)
    y_up = np.full(n, np.nan, dtype=np.float64)
    y_up[: n - horizon] = (closes[horizon:] > closes[: n - horizon]).astype(np.float64)

    n_train = int(n * 0.50)
    n_val = int(n * 0.75)

    def _score_slice(start: int, end: int) -> tuple[int, int, float, float, float]:
        p_sl = probs_all[start:end]
        y_sl = y_up[start:end]
        valid = np.isfinite(p_sl) & np.isfinite(y_sl)
        if not np.any(valid):
            return 0, 0, 0.0, 1.0, 1.0
        pv = p_sl[valid]
        yv = y_sl[valid]
        pred = (pv >= 0.5).astype(np.float64)
        wins = int(np.sum(pred == yv))
        cnt = int(len(yv))
        brier, ece = compute_brier_and_ece(pv, yv)
        return wins, cnt, wins / float(cnt), brier, ece

    oos_wins, oos_cnt, oos_acc, _, _ = _score_slice(n_train, n - horizon)
    ho_wins, ho_cnt, ho_acc, ho_brier, ho_ece = _score_slice(n_val, n - horizon)
    _ = oos_wins

    wf_accs: list[float] = []
    for frac_s, frac_e in ((0.50, 0.65), (0.65, 0.80), (0.80, 1.0)):
        s_i = max(0, int(n * frac_s))
        e_i = min(n - horizon, int(n * frac_e))
        if e_i > s_i:
            _, cnt_wf, acc_wf, _, _ = _score_slice(s_i, e_i)
            if cnt_wf > 0:
                wf_accs.append(acc_wf)

    if oos_cnt < min_signals or ho_cnt < max(10, min_signals // 2):
        return QuantFortressReport(
            passed_security_and_causality=True,
            validation_status="feasibility_stop",
            honest_feasibility_stop=True,
            reason=(
                f"Honest Feasibility Stop: dukungan sinyal OOS/Holdout belum mencukupi "
                f"(oos={oos_cnt}, holdout={ho_cnt}, minimum={min_signals})."
            ),
            total_bars=n,
            oos_signals=oos_cnt,
            holdout_signals=ho_cnt,
            oos_accuracy=oos_acc,
            holdout_accuracy=ho_acc,
            wilson_lcb_95=wilson_lower_bound(ho_wins, ho_cnt),
            brier_score=ho_brier,
            ece=ho_ece,
            walk_forward_accuracies=wf_accs,
            dual_invariance=inv,
        )

    lcb = wilson_lower_bound(ho_wins, ho_cnt)

    # Optional selective high-conviction regime metrics inside OOS window (>= min_signals support)
    p_oos = probs_all[n_train : n - horizon]
    y_oos = y_up[n_train : n - horizon]
    sel_mask = np.isfinite(p_oos) & np.isfinite(y_oos) & ((p_oos >= 0.70) | (p_oos <= 0.30))
    sel_cnt = int(np.sum(sel_mask))
    sel_acc: float | None = None
    sel_lcb: float | None = None
    if sel_cnt >= min_signals:
        sel_wins = int(np.sum((p_oos[sel_mask] >= 0.5).astype(np.float64) == y_oos[sel_mask]))
        sel_acc = sel_wins / float(sel_cnt)
        sel_lcb = wilson_lower_bound(sel_wins, sel_cnt)

    meets_target = lcb >= float(target_accuracy)
    if meets_target:
        return QuantFortressReport(
            passed_security_and_causality=True,
            validation_status="validated",
            honest_feasibility_stop=False,
            reason=(
                f"Tervalidasi penuh: Holdout acc={ho_acc:.1%} (Wilson 95% LCB={lcb:.1%} >= {target_accuracy:.0%}, "
                f"n={ho_cnt}), Brier={ho_brier:.3f}, ECE={ho_ece:.3f}."
            ),
            total_bars=n,
            oos_signals=oos_cnt,
            holdout_signals=ho_cnt,
            oos_accuracy=oos_acc,
            holdout_accuracy=ho_acc,
            wilson_lcb_95=lcb,
            brier_score=ho_brier,
            ece=ho_ece,
            selective_signals=sel_cnt,
            selective_accuracy=sel_acc,
            selective_wilson_lcb=sel_lcb,
            walk_forward_accuracies=wf_accs,
            dual_invariance=inv,
        )

    sel_note = (
        f" Mode selektif >=0.70/<=0.30 (n={sel_cnt}): akurasi {sel_acc:.1%} (Wilson LCB={sel_lcb:.1%})."
        if sel_acc is not None and sel_lcb is not None
        else ""
    )
    return QuantFortressReport(
        passed_security_and_causality=True,
        validation_status="feasibility_stop",
        honest_feasibility_stop=True,
        reason=(
            f"Honest Feasibility Stop: bebas look-ahead, namun akurasi all-bar Holdout={ho_acc:.1%} "
            f"(Wilson 95% LCB={lcb:.1%}, n={ho_cnt}) berada di bawah target {target_accuracy:.0%}; "
            f"Brier={ho_brier:.3f}, ECE={ho_ece:.3f}.{sel_note}"
        ),
        total_bars=n,
        oos_signals=oos_cnt,
        holdout_signals=ho_cnt,
        oos_accuracy=oos_acc,
        holdout_accuracy=ho_acc,
        wilson_lcb_95=lcb,
        brier_score=ho_brier,
        ece=ho_ece,
        selective_signals=sel_cnt,
        selective_accuracy=sel_acc,
        selective_wilson_lcb=sel_lcb,
        walk_forward_accuracies=wf_accs,
        dual_invariance=inv,
    )


__all__ = [
    "ALLOWED_INDICATOR_IMPORTS",
    "FORBIDDEN_DATAFRAME_METHODS",
    "FORBIDDEN_INDICATOR_CALLS",
    "FRAME_ESCAPE_ATTRS",
    "MAX_INDICATOR_CODE_BYTES",
    "DualInvarianceResult",
    "QuantFortressReport",
    "_restricted_import",
    "compute_brier_and_ece",
    "evaluate_custom_indicator_quant_fortress",
    "execute_custom_indicator_fresh",
    "normalize_indicator_output",
    "normalize_ohlcv_frame",
    "validate_custom_indicator_ast",
    "verify_dual_invariance",
    "wilson_lower_bound",
]
