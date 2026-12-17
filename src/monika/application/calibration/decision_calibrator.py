"""
Model-Specific Out-of-Fold Decision Probability Calibrator.

Wraps `fit_platt_scaling`, `fit_isotonic_pav`, `calibrate_probability`, and
`evaluate_oos_brier_gate` per `(model_name, task_role, question_key)` so each
Decision Model automatically receives its empirically optimal calibration method
(e.g., Isotonic PAV for Gemini Decision 1, Platt Scaling for Jev, or raw fallback
when sample size < 20 or OOS Brier fails to improve).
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
    evaluate_oos_brier_gate,
    fit_isotonic_pav,
    fit_platt_scaling,
)
from monika.core.primitives.decision_ensemble import get_rolling_brier_tracker
from monika.domain.ports.calibration_validation_store_port import CalibrationValidationStorePort

logger = logging.getLogger("TradingAgent.DecisionCalibrator")

CalibratorMethod = Literal["raw", "platt", "isotonic_pav"]
_CONFIG_STORE_KEY = "decision_model_calibrators_v1"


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
        min_samples: int = 20,
        min_oos: int = 8,
        ece_drift_threshold: float = 0.08,
        bss_drift_threshold: float = 0.0,
    ) -> dict[str, dict[str, Any]]:
        """Refit all observation buckets meeting `min_samples` and flag calibration drift."""
        with self._lock:
            snapshot_buckets = [(k, list(buf)) for k, buf in self._observations.items()]

        report: dict[str, dict[str, Any]] = {}
        req = max(20, int(min_samples))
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
        min_samples: int = 20,
        min_oos: int = 8,
    ) -> DecisionCalibratorEntry:
        """Fit Platt Scaling & Isotonic PAV and select winner via chronological OOS Brier gate."""
        m_key, r_key, q_key = _normalize_key(model_name, task_role, question_key)
        clean_p, clean_y = _clean_finite_pairs(list(probs), list(outcomes))
        raw_metrics = compute_calibration_metrics(clean_p, clean_y)

        if len(clean_p) < max(20, int(min_samples)):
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
            )
            with self._lock:
                self._entries[(m_key, r_key, q_key)] = entry
            return entry

        oos_eval = evaluate_oos_brier_gate(clean_p, clean_y, min_oos=min_oos)
        platt_params = fit_platt_scaling(clean_p, clean_y)
        pav_bins = fit_isotonic_pav(clean_p, clean_y)

        if oos_eval.get("calibration_active") and oos_eval.get("active_method") == "isotonic_pav":
            method: CalibratorMethod = "isotonic_pav"
            cal_probs = [calibrate_probability(p, pav_bins=pav_bins) for p in clean_p]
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
            sample_size=len(clean_p),
            oos_validation=oos_eval,
            raw_brier=raw_metrics["brier"],
            raw_ece=raw_metrics["ece"],
            calibrated_brier=cal_metrics["brier"],
            calibrated_ece=cal_metrics["ece"],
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
            return calibrate_probability(rc, pav_bins=entry.pav_bins)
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
    ) -> None:
        """Persist calibrated model params into SystemConfig via CalibrationValidationStorePort."""
        repo = _resolve_store(store)
        payload = json.dumps(self.snapshot(), sort_keys=True)
        await repo.upsert_system_config_value(_CONFIG_STORE_KEY, payload, tx=session, commit=True)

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


__all__ = [
    "CalibratorMethod",
    "DecisionCalibratorEntry",
    "DecisionModelCalibrator",
    "compute_calibration_metrics",
    "get_decision_calibrator",
    "reset_decision_calibrator",
]
