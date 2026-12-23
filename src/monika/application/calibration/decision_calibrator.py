"""
Model-Specific Out-of-Fold Decision Probability Calibrator.

Wraps `fit_platt_scaling`, `fit_isotonic_pav`, `calibrate_probability`, and
`evaluate_oos_brier_gate` per `(model_name, task_role, question_key)` so each
Decision Model automatically receives its empirically optimal calibration method
(e.g., Isotonic PAV for Gemini Decision 1, Platt Scaling for Jev, or raw fallback
when sample size < 50 or OOS Brier fails to improve).
"""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
import json
import logging
import math
import threading
from typing import Any, Literal, Optional

from monika.application.calibration.confidence_calibrator import (
    _clean_finite_pairs,
    _resolve_store,
    calibrate_probability,
    fit_isotonic_pav,
    fit_platt_scaling,
)
from monika.core.primitives.decision_ensemble import (
    RollingBrierTracker,
    get_rolling_brier_tracker,
    resolve_calibration_target,
)
from monika.domain.ports.calibration_validation_store_port import CalibrationValidationStorePort

logger = logging.getLogger("TradingAgent.DecisionCalibrator")

CalibratorMethod = Literal["raw", "platt", "isotonic_pav"]
_CONFIG_STORE_KEY = "decision_model_calibrators_v1"
_MIN_CALIBRATION_SAMPLES = 50
_MIN_PER_CLASS_SAMPLES = 10
_SHRINKAGE_PRIOR_N = 50.0


def _shrink_platt_params(
    a: float, b: float, n_samples: int, prior_n: float = _SHRINKAGE_PRIOR_N
) -> tuple[float, float]:
    """Shrink Platt scaling parameters toward identity `(1.0, 0.0)` with Bayesian prior weight."""
    n_pos = max(0.0, float(n_samples))
    w = n_pos / (n_pos + max(1e-9, float(prior_n)))
    return (1.0 + w * (float(a) - 1.0), w * float(b))


def _shrink_pav_prob(raw_prob: float, pav_prob: float, shrinkage_weight: float) -> float:
    """Blend PAV-calibrated probability toward raw probability by `shrinkage_weight` in `[0, 1]`."""
    w = max(0.0, min(1.0, float(shrinkage_weight)))
    blended = w * float(pav_prob) + (1.0 - w) * float(raw_prob)
    return round(max(0.0, min(1.0, blended)), 4)


def _evaluate_shrunk_oos_brier_gate(
    confidences: Sequence[float],
    outcomes: Sequence[int],
    *,
    min_samples: int = _MIN_CALIBRATION_SAMPLES,
    min_per_class: int = _MIN_PER_CLASS_SAMPLES,
    min_oos: int = 10,
    prior_n: float = _SHRINKAGE_PRIOR_N,
) -> dict[str, Any]:
    """Chronological 60/40 shrunk-in-fold OOS Brier gate requiring N>=50 and >=10 positives/negatives."""
    confs, outs = _clean_finite_pairs(list(confidences), list(outcomes))
    req_samples = max(_MIN_CALIBRATION_SAMPLES, int(min_samples))
    split_idx = int(len(confs) * 0.6)
    oos_c, oos_y = confs[split_idx:], outs[split_idx:]
    if len(confs) < req_samples or len(oos_c) < max(1, int(min_oos)):
        return {
            "calibration_active": False,
            "active_method": "conservative_fallback",
            "reason": "insufficient_samples",
            "baseline_brier": None,
            "platt_oos_brier": None,
            "pav_oos_brier": None,
        }

    train_c, train_y = confs[:split_idx], outs[:split_idx]
    pos_tr = sum(1 for y in train_y if y == 1)
    neg_tr = len(train_y) - pos_tr
    req_class = max(1, int(min_per_class))
    if pos_tr < req_class or neg_tr < req_class:
        return {
            "calibration_active": False,
            "active_method": "conservative_fallback",
            "reason": "degenerate_class_balance",
            "baseline_brier": None,
            "platt_oos_brier": None,
            "pav_oos_brier": None,
        }

    n_tr = len(train_c)
    w_tr = n_tr / (n_tr + max(1e-9, float(prior_n)))
    raw_a, raw_b = fit_platt_scaling(train_c, train_y)
    sh_a, sh_b = _shrink_platt_params(raw_a, raw_b, n_tr, prior_n=prior_n)
    t_pav = fit_isotonic_pav(train_c, train_y)

    n_oos = len(oos_c)
    baseline_brier = round(sum((c - float(y)) ** 2 for c, y in zip(oos_c, oos_y)) / n_oos, 6)
    platt_oos_brier = round(
        sum((calibrate_probability(c, platt_params=(sh_a, sh_b)) - float(y)) ** 2 for c, y in zip(oos_c, oos_y))
        / n_oos,
        6,
    )
    pav_oos_brier = round(
        sum(
            (_shrink_pav_prob(c, calibrate_probability(c, pav_bins=t_pav), w_tr) - float(y)) ** 2
            for c, y in zip(oos_c, oos_y)
        )
        / n_oos,
        6,
    )
    best_method, best_brier = min(
        (("isotonic_pav", pav_oos_brier), ("platt", platt_oos_brier)),
        key=lambda kv: kv[1],
    )
    active = best_brier < baseline_brier
    return {
        "calibration_active": active,
        "active_method": best_method if active else "conservative_fallback",
        "baseline_brier": baseline_brier,
        "platt_oos_brier": platt_oos_brier,
        "pav_oos_brier": pav_oos_brier,
        "fold_shrinkage_weight": round(w_tr, 6),
    }


def compute_calibration_metrics(
    probs: Sequence[float],
    outcomes: Sequence[int],
    n_bins: int = 5,
) -> dict[str, float]:
    """Compute Brier score, Expected Calibration Error (ECE), and Brier Skill Score."""
    clean_p, clean_y = _clean_finite_pairs(list(probs), list(outcomes))
    if not clean_p:
        return {"brier": 1.0, "ece": 1.0, "brier_skill_score": 0.0}
    n = len(clean_p)
    brier = sum((p - float(y)) ** 2 for p, y in zip(clean_p, clean_y)) / n
    base_rate = sum(clean_y) / n
    climatology_brier = sum((base_rate - float(y)) ** 2 for y in clean_y) / n
    bss = 1.0 - (brier / climatology_brier) if climatology_brier > 1e-12 else 0.0

    bins = max(1, int(n_bins))
    ece = 0.0
    for b in range(bins):
        lo = b / bins
        hi = (b + 1) / bins
        idxs = [i for i, p in enumerate(clean_p) if (lo <= p < hi) or (b == bins - 1 and p == 1.0)]
        if not idxs:
            continue
        avg_p = sum(clean_p[i] for i in idxs) / len(idxs)
        avg_y = sum(clean_y[i] for i in idxs) / len(idxs)
        ece += (len(idxs) / n) * abs(avg_p - avg_y)

    return {
        "brier": round(brier, 6),
        "ece": round(ece, 6),
        "brier_skill_score": round(bss, 6),
    }


@dataclass(frozen=True, slots=True)
class DecisionCalibratorEntry:
    """Persisted calibration profile for a `(model_name, task_role, question_key)` triple."""

    model_name: str
    task_role: str
    question_key: str
    active_method: CalibratorMethod
    platt_params: tuple[float, float] | None
    pav_bins: list[dict[str, float]]
    sample_size: int
    oos_validation: dict[str, Any]
    raw_brier: float
    raw_ece: float
    calibrated_brier: float
    calibrated_ece: float
    shrinkage_weight: float = 1.0

    def to_dict(self) -> dict[str, Any]:
        """Serialize entry into JSON-safe dict."""
        data = asdict(self)
        if self.platt_params is not None:
            data["platt_params"] = [self.platt_params[0], self.platt_params[1]]
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DecisionCalibratorEntry:
        """Hydrate entry from serialized dict."""
        raw_platt = data.get("platt_params")
        platt_tuple = (
            (float(raw_platt[0]), float(raw_platt[1]))
            if isinstance(raw_platt, (list, tuple)) and len(raw_platt) == 2
            else None
        )
        raw_method = str(data.get("active_method") or "raw")
        if raw_method == "isotonic_pav":
            method: CalibratorMethod = "isotonic_pav"
        elif raw_method == "platt":
            method = "platt"
        else:
            method = "raw"
        return cls(
            model_name=str(data.get("model_name") or "").strip().lower(),
            task_role=str(data.get("task_role") or "").strip().lower(),
            question_key=str(data.get("question_key") or "").strip().lower(),
            active_method=method,
            platt_params=platt_tuple,
            pav_bins=list(data.get("pav_bins") or []),
            sample_size=int(data.get("sample_size") or 0),
            oos_validation=dict(data.get("oos_validation") or {}),
            raw_brier=float(data.get("raw_brier", 1.0)),
            raw_ece=float(data.get("raw_ece", 1.0)),
            calibrated_brier=float(data.get("calibrated_brier", 1.0)),
            calibrated_ece=float(data.get("calibrated_ece", 1.0)),
            shrinkage_weight=max(0.0, min(1.0, float(data.get("shrinkage_weight", 1.0)))),
        )


def _normalize_key(model_name: str, task_role: str, question_key: str) -> tuple[str, str, str]:
    return (
        str(model_name or "").strip().lower(),
        str(task_role or "").strip().lower(),
        str(question_key or "").strip().lower(),
    )


class DecisionModelCalibrator:
    """Registry of OOS-validated probability calibrators per `(model_name, task_role, question_key)`."""

    def __init__(self, *, max_observations: int = 250) -> None:
        self._lock = threading.RLock()
        self._max_observations = max(20, int(max_observations))
        self._entries: dict[tuple[str, str, str], DecisionCalibratorEntry] = {}
        self._observations: dict[tuple[str, str, str], deque[tuple[float, int]]] = {}

    def record_observation(
        self,
        model_name: str,
        task_role: str,
        question_key: str,
        raw_prob: float,
        outcome: int | bool,
    ) -> bool:
        """Append one labeled probability observation into the bounded per-bucket ring buffer."""
        if isinstance(raw_prob, bool) or not isinstance(raw_prob, (int, float)):
            return False
        rp = float(raw_prob)
        if not math.isfinite(rp):
            return False
        clamped_p = max(0.0, min(1.0, rp))
        y = 1 if (outcome is True or (not isinstance(outcome, bool) and float(outcome) >= 0.5)) else 0
        key = _normalize_key(model_name, task_role, question_key)
        if not all(key):
            return False
        with self._lock:
            buf = self._observations.get(key)
            if buf is None:
                buf = deque(maxlen=self._max_observations)
                self._observations[key] = buf
            buf.append((clamped_p, y))
        return True

    def refit_all_from_observations(
        self,
        *,
        min_samples: int = _MIN_CALIBRATION_SAMPLES,
        min_oos: int = 10,
        ece_drift_threshold: float = 0.08,
        bss_drift_threshold: float = 0.0,
    ) -> dict[str, dict[str, Any]]:
        """Refit all observation buckets meeting `min_samples` and flag calibration drift."""
        with self._lock:
            snapshot_buckets = [(k, list(buf)) for k, buf in self._observations.items()]

        report: dict[str, dict[str, Any]] = {}
        req = max(_MIN_CALIBRATION_SAMPLES, int(min_samples))
        for (m_key, r_key, q_key), pairs in snapshot_buckets:
            if len(pairs) < req:
                continue
            probs = [p for p, _ in pairs]
            outcomes = [y for _, y in pairs]
            entry = self.fit(m_key, r_key, q_key, probs, outcomes, min_samples=req, min_oos=min_oos)
            cal_probs = [self.calibrate(m_key, r_key, q_key, p) for p in probs]
            post = compute_calibration_metrics(cal_probs, outcomes)
            drifted = post["ece"] > float(ece_drift_threshold) or post["brier_skill_score"] < float(bss_drift_threshold)
            report[f"{m_key}|{r_key}|{q_key}"] = {
                "method": entry.active_method,
                "samples": len(probs),
                "raw_brier": entry.raw_brier,
                "calibrated_brier": entry.calibrated_brier,
                "calibrated_ece": post["ece"],
                "brier_skill_score": post["brier_skill_score"],
                "drifted": drifted,
            }
        return report

    def fit(
        self,
        model_name: str,
        task_role: str,
        question_key: str,
        probs: Sequence[float],
        outcomes: Sequence[int],
        *,
        min_samples: int = _MIN_CALIBRATION_SAMPLES,
        min_oos: int = 10,
        min_per_class: int = _MIN_PER_CLASS_SAMPLES,
        shrinkage_prior_n: float = _SHRINKAGE_PRIOR_N,
    ) -> DecisionCalibratorEntry:
        """Fit shrunk Platt Scaling & Isotonic PAV and select winner via N>=50 shrunk-in-fold OOS Brier gate."""
        m_key, r_key, q_key = _normalize_key(model_name, task_role, question_key)
        clean_p, clean_y = _clean_finite_pairs(list(probs), list(outcomes))
        raw_metrics = compute_calibration_metrics(clean_p, clean_y)

        req_activation = max(_MIN_CALIBRATION_SAMPLES, int(min_samples))
        if len(clean_p) < req_activation:
            entry = DecisionCalibratorEntry(
                model_name=m_key,
                task_role=r_key,
                question_key=q_key,
                active_method="raw",
                platt_params=None,
                pav_bins=[],
                sample_size=len(clean_p),
                oos_validation={"calibration_active": False, "active_method": "conservative_fallback"},
                raw_brier=raw_metrics["brier"],
                raw_ece=raw_metrics["ece"],
                calibrated_brier=raw_metrics["brier"],
                calibrated_ece=raw_metrics["ece"],
                shrinkage_weight=0.0,
            )
            with self._lock:
                self._entries[(m_key, r_key, q_key)] = entry
            return entry

        oos_eval = _evaluate_shrunk_oos_brier_gate(
            clean_p,
            clean_y,
            min_samples=req_activation,
            min_per_class=min_per_class,
            min_oos=min_oos,
            prior_n=shrinkage_prior_n,
        )
        n_full = len(clean_p)
        w_full = n_full / (n_full + max(1e-9, float(shrinkage_prior_n)))
        raw_a, raw_b = fit_platt_scaling(clean_p, clean_y)
        platt_params = _shrink_platt_params(raw_a, raw_b, n_full, prior_n=shrinkage_prior_n)
        pav_bins = fit_isotonic_pav(clean_p, clean_y)

        if oos_eval.get("calibration_active") and oos_eval.get("active_method") == "isotonic_pav":
            method: CalibratorMethod = "isotonic_pav"
            cal_probs = [_shrink_pav_prob(p, calibrate_probability(p, pav_bins=pav_bins), w_full) for p in clean_p]
        elif oos_eval.get("calibration_active") and oos_eval.get("active_method") == "platt":
            method = "platt"
            cal_probs = [calibrate_probability(p, platt_params=platt_params) for p in clean_p]
        else:
            method = "raw"
            cal_probs = list(clean_p)

        cal_metrics = compute_calibration_metrics(cal_probs, clean_y)
        entry = DecisionCalibratorEntry(
            model_name=m_key,
            task_role=r_key,
            question_key=q_key,
            active_method=method,
            platt_params=platt_params,
            pav_bins=pav_bins,
            sample_size=n_full,
            oos_validation=oos_eval,
            raw_brier=raw_metrics["brier"],
            raw_ece=raw_metrics["ece"],
            calibrated_brier=cal_metrics["brier"],
            calibrated_ece=cal_metrics["ece"],
            shrinkage_weight=round(w_full, 6),
        )
        with self._lock:
            self._entries[(m_key, r_key, q_key)] = entry
        return entry

    def get_entry(
        self,
        model_name: str,
        task_role: str,
        question_key: str,
    ) -> DecisionCalibratorEntry | None:
        """Retrieve fitted calibrator entry (exact match, falling back to wildcard `*` question key)."""
        m_key, r_key, q_key = _normalize_key(model_name, task_role, question_key)
        with self._lock:
            exact = self._entries.get((m_key, r_key, q_key))
            if exact is not None:
                return exact
            return self._entries.get((m_key, r_key, "*"))

    def calibrate(
        self,
        model_name: str,
        task_role: str,
        question_key: str,
        raw_prob: float,
    ) -> float:
        """Calibrate raw Decision probability; fails closed to 0.0 on invalid/non-finite inputs."""
        if isinstance(raw_prob, bool) or not isinstance(raw_prob, (int, float)):
            return 0.0
        rc = float(raw_prob)
        if not math.isfinite(rc):
            return 0.0
        rc = max(0.0, min(1.0, rc))

        entry = self.get_entry(model_name, task_role, question_key)
        if entry is None or entry.active_method == "raw":
            return round(rc, 4)
        if entry.active_method == "isotonic_pav" and entry.pav_bins:
            pav_p = calibrate_probability(rc, pav_bins=entry.pav_bins)
            return _shrink_pav_prob(rc, pav_p, entry.shrinkage_weight)
        if entry.active_method == "platt" and entry.platt_params is not None:
            return calibrate_probability(rc, platt_params=entry.platt_params)
        return round(rc, 4)

    def snapshot(self) -> dict[str, Any]:
        """Serialize registered calibrators, observation ring buffers, and rolling Brier state."""
        with self._lock:
            out: dict[str, Any] = {
                f"{k[0]}|{k[1]}|{k[2]}": entry.to_dict() for k, entry in sorted(self._entries.items())
            }
            if self._observations:
                out["__observations__"] = {
                    f"{k[0]}|{k[1]}|{k[2]}": [[round(p, 6), int(y)] for p, y in buf]
                    for k, buf in sorted(self._observations.items())
                    if buf
                }
            brier_snap = get_rolling_brier_tracker().snapshot()
            if brier_snap:
                out["__rolling_brier__"] = brier_snap
            return out

    def load_snapshot(self, payload: Mapping[str, Any]) -> int:
        """Load calibrator entries, observations, and rolling Brier state; returns entry count loaded."""
        loaded = 0
        with self._lock:
            raw_obs = payload.get("__observations__")
            if isinstance(raw_obs, Mapping):
                for obs_key, pairs in raw_obs.items():
                    if not isinstance(obs_key, str) or obs_key.count("|") < 2 or not isinstance(pairs, list):
                        continue
                    parts = obs_key.split("|", 2)
                    norm_k = _normalize_key(parts[0], parts[1], parts[2])
                    if not all(norm_k):
                        continue
                    for pair in pairs[-self._max_observations :]:
                        if isinstance(pair, (list, tuple)) and len(pair) == 2:
                            self.record_observation(norm_k[0], norm_k[1], norm_k[2], pair[0], pair[1])
            raw_brier = payload.get("__rolling_brier__")
            if isinstance(raw_brier, Mapping):
                get_rolling_brier_tracker().load_snapshot(raw_brier)
            for key_str, val in payload.items():
                if str(key_str).startswith("__") or not isinstance(val, dict):
                    continue
                entry = DecisionCalibratorEntry.from_dict(val)
                if entry.model_name and entry.task_role and entry.question_key:
                    self._entries[(entry.model_name, entry.task_role, entry.question_key)] = entry
                    loaded += 1
        return loaded

    async def save_to_store(
        self,
        session: Any,
        *,
        store: Optional[CalibrationValidationStorePort] = None,
        commit: bool = True,
    ) -> None:
        """Persist calibrated model params into SystemConfig via CalibrationValidationStorePort."""
        repo = _resolve_store(store)
        payload = json.dumps(self.snapshot(), sort_keys=True)
        await repo.upsert_system_config_value(_CONFIG_STORE_KEY, payload, tx=session, commit=commit)

    async def load_from_store(
        self,
        session: Any,
        *,
        store: Optional[CalibrationValidationStorePort] = None,
    ) -> int:
        """Load persisted calibrator params from SystemConfig via CalibrationValidationStorePort."""
        repo = _resolve_store(store)
        raw = await repo.get_system_config_value(_CONFIG_STORE_KEY, tx=session)
        if not raw:
            return 0
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            return 0
        return self.load_snapshot(parsed)

    def clear(self) -> None:
        """Clear all cached calibrator entries and observation ring buffers."""
        with self._lock:
            self._entries.clear()
            self._observations.clear()


_DEFAULT_CALIBRATOR = DecisionModelCalibrator()


def get_decision_calibrator() -> DecisionModelCalibrator:
    """Return process-wide DecisionModelCalibrator singleton."""
    return _DEFAULT_CALIBRATOR


def reset_decision_calibrator() -> None:
    """Reset process-wide DecisionModelCalibrator singleton (primarily for tests)."""
    _DEFAULT_CALIBRATOR.clear()


def record_closed_trade_decision_outcomes(
    cal: DecisionModelCalibrator,
    brier_tr: RollingBrierTracker,
    trade_record: Mapping[str, Any],
    *,
    y_win: int,
) -> bool:
    """Record uncalibrated (or legacy) decision probabilities for non-factual questions."""
    task_role = str(trade_record.get("decision_task_role") or "stage2_prescreen")
    recorded = False
    raw_probs = trade_record.get("decision_raw_probs")
    if isinstance(raw_probs, Mapping) and raw_probs:
        for model_id, q_map in raw_probs.items():
            if not isinstance(q_map, Mapping):
                continue
            for qk, pv in q_map.items():
                if isinstance(pv, bool) or not isinstance(pv, (int, float)) or not math.isfinite(float(pv)):
                    continue
                target = resolve_calibration_target(str(qk), y_win)
                if target is None:
                    continue
                cal.record_observation(str(model_id), task_role, str(qk), float(pv), target)
                brier_tr.record(str(model_id), task_role, float(pv), target)
                recorded = True
        return recorded

    mod_name = str(trade_record.get("decision_model") or "gemini-decision-2")
    dec_probs = trade_record.get("decision_probs")
    if isinstance(dec_probs, Mapping):
        for qk, pv in dec_probs.items():
            if isinstance(pv, bool) or not isinstance(pv, (int, float)) or not math.isfinite(float(pv)):
                continue
            target = resolve_calibration_target(str(qk), y_win)
            if target is None:
                continue
            cal.record_observation(mod_name, task_role, str(qk), float(pv), target)
            brier_tr.record(mod_name, task_role, float(pv), target)
            recorded = True
    return recorded


async def record_live_closed_position_learning(
    session: object,
    related_analysis: Any,
    db_pos: Any,
    *,
    claimed_close: bool,
) -> None:
    """Update StrategyDecayMonitor and live decision calibration/Brier on reconciled closes."""
    if not claimed_close or getattr(db_pos, "accounting_status", None) != "ok":
        return
    pnl_raw = getattr(db_pos, "pnl", None)
    if isinstance(pnl_raw, bool) or not isinstance(pnl_raw, (int, float)) or not math.isfinite(float(pnl_raw)):
        return
    pnl_val = float(pnl_raw)
    strat_id = getattr(related_analysis, "source_strategy_id", None) if related_analysis else None
    if strat_id:
        try:
            from monika.application.analysis.strategies.decay_monitor import get_strategy_decay_monitor

            decay_mon = get_strategy_decay_monitor()
            is_paper = bool(getattr(db_pos, "is_paper", False))
            pos_id = getattr(db_pos, "id", None)
            ticket = getattr(db_pos, "mt5_ticket", None)
            trade_key = (
                f"pos:{pos_id if pos_id is not None else ticket}"
                if (pos_id is not None or ticket is not None)
                else None
            )
            from monika.application.analysis.strategies.decay_monitor import safe_call_decay

            safe_call_decay(
                decay_mon.record_trade_outcome,
                strategy_id=str(strat_id),
                win=pnl_val > 0.0,
                is_paper=is_paper,
                profit=pnl_val,
                trade_key=trade_key,
            )
            await decay_mon.save_to_db(session)
        except Exception as decay_err:
            logger.debug("StrategyDecayMonitor record error: %s", decay_err)

    raw_biases = getattr(related_analysis, "specialist_biases_json", None) if related_analysis else None
    if not raw_biases:
        return
    try:
        biases = json.loads(raw_biases) if isinstance(raw_biases, str) else raw_biases
        cog = biases.get("cognitive_audit") if isinstance(biases, Mapping) else None
        if not isinstance(cog, Mapping):
            return
        cal = get_decision_calibrator()
        brier_tr = get_rolling_brier_tracker()
        if record_closed_trade_decision_outcomes(cal, brier_tr, cog, y_win=1 if float(pnl_raw) > 0.0 else 0):
            cal.refit_all_from_observations()
            await cal.save_to_store(session, commit=False)
    except Exception as cal_err:
        logger.debug("Live decision calibrator observation skipped: %s", cal_err)


__all__ = [
    "CalibratorMethod",
    "DecisionCalibratorEntry",
    "DecisionModelCalibrator",
    "compute_calibration_metrics",
    "get_decision_calibrator",
    "record_closed_trade_decision_outcomes",
    "record_live_closed_position_learning",
    "reset_decision_calibrator",
]
