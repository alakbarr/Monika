"""
Asymmetric Brier-Weighted Decision Ensemble with Temperature Smoothing & JSD Escalation.

Runs primary (`gemini-decision-1`) and secondary (`opencode/jev-1.13-free`) Decision Models
concurrently via `asyncio.TaskGroup` with a strict secondary tail-timeout cap (1.2s) so
secondary tail latency never degrades primary responsiveness.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict, deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
import logging
import math
import threading
from typing import Any, Literal

logger = logging.getLogger("TradingAgent.DecisionEnsemble")


@dataclass(frozen=True, slots=True)
class DecisionEnsembleRuntimeConfig:
    """Configuration governing Asymmetric Brier-Weighted Decision Model fusion."""

    enabled: bool = True
    mode: Literal["selective_uncertainty", "always_on"] = "selective_uncertainty"
    uncertainty_band_low: float = 0.10
    uncertainty_band_high: float = 0.90
    primary_weight: float = 0.75
    secondary_weight: float = 0.25
    smoothing_alpha: float = 0.05
    secondary_model: str = "opencode/jev-1.13-free"
    secondary_timeout_seconds: float = 1.2
    jsd_escalation_threshold: float = 0.12
    primary_positive_threshold: float = 0.58
    secondary_positive_threshold: float = 0.65
    fused_positive_threshold: float = 0.55
    brier_window_min_samples: int = 10
    brier_window_max_samples: int = 200


@dataclass(frozen=True, slots=True)
class BinaryEnsembleVerdict:
    """Calibrated outcome of Asymmetric Brier-Weighted binary decision fusion."""

    p_primary: float | None
    p_secondary: float | None
    p_secondary_smoothed: float | None
    p_fused: float
    jsd: float
    disagreement: bool
    escalate_to_system2: bool
    flagged: bool
    w_primary: float
    w_secondary: float
    primary_available: bool
    secondary_available: bool
    primary_result: dict[str, Any] | None = None
    secondary_result: dict[str, Any] | None = None


def resolve_ensemble_config(settings: Mapping[str, Any] | None) -> DecisionEnsembleRuntimeConfig:
    """Resolve `DecisionEnsembleRuntimeConfig` safely from settings mapping."""
    if not isinstance(settings, Mapping):
        return DecisionEnsembleRuntimeConfig()
    llm_cfg = settings.get("llm")
    if not isinstance(llm_cfg, Mapping):
        return DecisionEnsembleRuntimeConfig()
    raw = llm_cfg.get("decision_ensemble")
    if not isinstance(raw, Mapping):
        return DecisionEnsembleRuntimeConfig()
    raw_mode = str(raw.get("mode") or "selective_uncertainty").strip().lower()
    mode: Literal["selective_uncertainty", "always_on"] = (
        "always_on" if raw_mode == "always_on" else "selective_uncertainty"
    )
    band_low = _clamp_prob(float(raw.get("uncertainty_band_low", 0.10)))
    band_high = _clamp_prob(float(raw.get("uncertainty_band_high", 0.90)))
    if band_low > band_high:
        band_low, band_high = 0.10, 0.90
    return DecisionEnsembleRuntimeConfig(
        enabled=bool(raw.get("enabled", True)),
        mode=mode,
        uncertainty_band_low=band_low,
        uncertainty_band_high=band_high,
        primary_weight=float(raw.get("primary_weight", 0.75)),
        secondary_weight=float(raw.get("secondary_weight", 0.25)),
        smoothing_alpha=float(raw.get("smoothing_alpha", 0.05)),
        secondary_model=str(raw.get("secondary_model") or "opencode/jev-1.13-free"),
        secondary_timeout_seconds=max(0.2, float(raw.get("secondary_timeout_seconds", 1.2))),
        jsd_escalation_threshold=float(raw.get("jsd_escalation_threshold", 0.12)),
        primary_positive_threshold=float(raw.get("primary_positive_threshold", 0.58)),
        secondary_positive_threshold=float(raw.get("secondary_positive_threshold", 0.65)),
        fused_positive_threshold=float(raw.get("fused_positive_threshold", 0.55)),
        brier_window_min_samples=max(1, int(raw.get("brier_window_min_samples", 10))),
        brier_window_max_samples=max(10, int(raw.get("brier_window_max_samples", 200))),
    )


def _clamp_prob(val: float) -> float:
    return max(0.0, min(1.0, float(val))) if math.isfinite(float(val)) else 0.5


def temperature_smooth_probs(probs: Mapping[str, float], alpha: float = 0.05) -> dict[str, float]:
    """Smooth quantized 0/1 probabilities (e.g., Jev Choice/Noul) toward uniform by alpha."""
    if not probs:
        return {}
    raw_alpha = float(alpha)
    clamped_alpha = max(0.0, min(1.0, raw_alpha)) if math.isfinite(raw_alpha) else 0.02
    k = len(probs)
    uniform = 1.0 / k
    out: dict[str, float] = {}
    for key, val in probs.items():
        clean_v = max(0.0, float(val)) if math.isfinite(float(val)) else 0.0
        out[key] = (1.0 - clamped_alpha) * clean_v + clamped_alpha * uniform
    total = sum(out.values())
    if total <= 0.0:
        return {key: uniform for key in probs}
    return {key: val / total for key, val in out.items()}


def js_divergence(p_dist: Mapping[str, float], q_dist: Mapping[str, float], eps: float = 1e-6) -> float:
    """Epsilon-smoothed base-2 Jensen-Shannon divergence bounded in [0.0, 1.0]."""
    keys = sorted(set(p_dist.keys()) | set(q_dist.keys()))
    if not keys:
        return 0.0

    def _safe_mass(raw: Any) -> float:
        if isinstance(raw, bool):
            return 0.0
        fv = float(raw)
        return max(0.0, fv) if math.isfinite(fv) else 0.0

    p_raw = [_safe_mass(p_dist.get(k, 0.0)) + eps for k in keys]
    q_raw = [_safe_mass(q_dist.get(k, 0.0)) + eps for k in keys]
    sp = sum(p_raw)
    sq = sum(q_raw)
    p = [x / sp for x in p_raw]
    q = [x / sq for x in q_raw]
    m = [0.5 * (pi + qi) for pi, qi in zip(p, q)]
    kl_pm = sum(pi * math.log2(pi / mi) for pi, mi in zip(p, m))
    kl_qm = sum(qi * math.log2(qi / mi) for qi, mi in zip(q, m))
    return max(0.0, min(1.0, 0.5 * (kl_pm + kl_qm)))


def compute_dynamic_brier_weights(
    primary_brier: float | None,
    secondary_brier: float | None,
    *,
    default_primary_weight: float = 0.72,
    default_secondary_weight: float = 0.28,
) -> tuple[float, float]:
    """Compute bounded asymmetric inverse-Brier fusion weights when rolling telemetry exists."""
    if (
        primary_brier is not None
        and secondary_brier is not None
        and math.isfinite(primary_brier)
        and math.isfinite(secondary_brier)
        and primary_brier >= 0.0
        and secondary_brier >= 0.0
    ):
        inv_p = 1.0 / max(1e-4, primary_brier)
        inv_s = 1.0 / max(1e-4, secondary_brier)
        raw_p = inv_p / (inv_p + inv_s)
        w_p = max(0.50, min(0.85, raw_p))
        w_s = 1.0 - w_p
        return round(w_p, 4), round(w_s, 4)

    total = max(1e-9, default_primary_weight + default_secondary_weight)
    w_p_def = default_primary_weight / total
    w_s_def = default_secondary_weight / total
    return round(w_p_def, 4), round(w_s_def, 4)


class RollingBrierTracker:
    """Thread-safe bounded rolling Brier tracker keyed by (model_name, task_role)."""

    def __init__(self, max_samples: int = 200) -> None:
        self._lock = threading.Lock()
        self._max_samples = max(10, int(max_samples))
        self._records: dict[tuple[str, str], deque[tuple[float, int]]] = defaultdict(
            lambda: deque(maxlen=self._max_samples)
        )

    def record(self, model_name: str, task_role: str, prob: float, outcome: int | bool) -> None:
        """Record one observed probability and binary outcome (0 or 1)."""
        if isinstance(prob, bool) or not isinstance(prob, (int, float)) or not math.isfinite(float(prob)):
            return
        p = _clamp_prob(float(prob))
        y = 1 if (outcome is True or (not isinstance(outcome, bool) and float(outcome) >= 0.5)) else 0
        key = (model_name.strip().lower(), task_role.strip().lower())
        with self._lock:
            self._records[key].append((p, y))

    def get_brier(self, model_name: str, task_role: str, *, min_samples: int = 10) -> float | None:
        """Return rolling Brier score if at least `min_samples` observations exist."""
        key = (model_name.strip().lower(), task_role.strip().lower())
        with self._lock:
            buf = self._records.get(key)
            if not buf or len(buf) < min_samples:
                return None
            return sum((p - float(y)) ** 2 for p, y in buf) / len(buf)

    def clear(self) -> None:
        """Clear all recorded rolling observations."""
        with self._lock:
            self._records.clear()

    def get_samples(self, model_name: str, task_role: str) -> tuple[list[float], list[int]]:
        """Return `(probs, outcomes)` lists for a `(model_name, task_role)` bucket."""
        key = (model_name.strip().lower(), task_role.strip().lower())
        with self._lock:
            buf = self._records.get(key)
            if not buf:
                return [], []
            return [p for p, _ in buf], [y for _, y in buf]

    def snapshot(self) -> dict[str, list[list[float | int]]]:
        """Serialize rolling Brier buffers keyed by `model|role` for persistence."""
        with self._lock:
            return {
                f"{m}|{r}": [[round(p, 6), int(y)] for p, y in buf]
                for (m, r), buf in sorted(self._records.items())
                if buf
            }

    def load_snapshot(self, payload: Mapping[str, Any]) -> int:
        """Restore rolling Brier buffers from persisted snapshot; returns observation count loaded."""
        if not isinstance(payload, Mapping):
            return 0
        loaded = 0
        with self._lock:
            for raw_key, items in payload.items():
                if not isinstance(raw_key, str) or "|" not in raw_key or not isinstance(items, list):
                    continue
                model_name, task_role = raw_key.split("|", 1)
                m_clean = model_name.strip().lower()
                r_clean = task_role.strip().lower()
                if not m_clean or not r_clean:
                    continue
                buf = self._records[(m_clean, r_clean)]
                for pair in items[-self._max_samples :]:
                    if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                        continue
                    raw_p, raw_y = pair[0], pair[1]
                    if isinstance(raw_p, bool) or not isinstance(raw_p, (int, float)):
                        continue
                    pf = float(raw_p)
                    if not math.isfinite(pf):
                        continue
                    p = _clamp_prob(pf)
                    y = 1 if (raw_y is True or (not isinstance(raw_y, bool) and float(raw_y) >= 0.5)) else 0
                    buf.append((p, y))
                    loaded += 1
        return loaded


_DEFAULT_ROLLING_TRACKER = RollingBrierTracker()


def get_rolling_brier_tracker() -> RollingBrierTracker:
    """Return process-wide RollingBrierTracker singleton."""
    return _DEFAULT_ROLLING_TRACKER


def fuse_binary_probabilities(
    p_primary: float | None,
    p_secondary: float | None,
    *,
    config: DecisionEnsembleRuntimeConfig | None = None,
    primary_brier: float | None = None,
    secondary_brier: float | None = None,
    primary_result: dict[str, Any] | None = None,
    secondary_result: dict[str, Any] | None = None,
    positive_is_hazard: bool = True,
) -> BinaryEnsembleVerdict:
    """Fuse primary and secondary binary probabilities with smoothing and JSD disagreement escalation.

    When both models fail to emit finite probabilities, fails closed according to
    `positive_is_hazard`: hazard keys default to `p_fused=1.0, flagged=True`; positive
    approval/consistency keys (`positive_is_hazard=False`) default to `p_fused=0.0, flagged=False`
    with `escalate_to_system2=True`.
    """
    cfg = config or DecisionEnsembleRuntimeConfig()
    w_p, w_s = compute_dynamic_brier_weights(
        primary_brier,
        secondary_brier,
        default_primary_weight=cfg.primary_weight,
        default_secondary_weight=cfg.secondary_weight,
    )

    has_p = p_primary is not None and not isinstance(p_primary, bool) and math.isfinite(float(p_primary))
    has_s = p_secondary is not None and not isinstance(p_secondary, bool) and math.isfinite(float(p_secondary))

    if p_primary is not None and p_secondary is not None and has_p and has_s:
        pp = _clamp_prob(float(p_primary))
        ps = _clamp_prob(float(p_secondary))
        sm_map = temperature_smooth_probs({"pos": ps, "neg": 1.0 - ps}, alpha=cfg.smoothing_alpha)
        ps_sm = sm_map["pos"]
        p_fused = _clamp_prob(w_p * pp + w_s * ps_sm)
        jsd = js_divergence({"pos": pp, "neg": 1.0 - pp}, {"pos": ps_sm, "neg": 1.0 - ps_sm})
        disagreement = (pp >= cfg.primary_positive_threshold) != (ps >= cfg.secondary_positive_threshold)
        escalate = disagreement and jsd >= cfg.jsd_escalation_threshold
        flagged = p_fused >= cfg.fused_positive_threshold
        return BinaryEnsembleVerdict(
            p_primary=pp,
            p_secondary=ps,
            p_secondary_smoothed=ps_sm,
            p_fused=p_fused,
            jsd=jsd,
            disagreement=disagreement,
            escalate_to_system2=escalate,
            flagged=flagged,
            w_primary=w_p,
            w_secondary=w_s,
            primary_available=True,
            secondary_available=True,
            primary_result=primary_result,
            secondary_result=secondary_result,
        )

    if p_primary is not None and has_p:
        pp = _clamp_prob(float(p_primary))
        return BinaryEnsembleVerdict(
            p_primary=pp,
            p_secondary=None,
            p_secondary_smoothed=None,
            p_fused=pp,
            jsd=0.0,
            disagreement=False,
            escalate_to_system2=False,
            flagged=pp >= cfg.primary_positive_threshold,
            w_primary=1.0,
            w_secondary=0.0,
            primary_available=True,
            secondary_available=False,
            primary_result=primary_result,
            secondary_result=secondary_result,
        )

    if p_secondary is not None and has_s:
        ps = _clamp_prob(float(p_secondary))
        sm_map = temperature_smooth_probs({"pos": ps, "neg": 1.0 - ps}, alpha=cfg.smoothing_alpha)
        ps_sm = sm_map["pos"]
        return BinaryEnsembleVerdict(
            p_primary=None,
            p_secondary=ps,
            p_secondary_smoothed=ps_sm,
            p_fused=ps_sm,
            jsd=0.0,
            disagreement=False,
            escalate_to_system2=False,
            flagged=ps >= cfg.secondary_positive_threshold,
            w_primary=0.0,
            w_secondary=1.0,
            primary_available=False,
            secondary_available=True,
            primary_result=primary_result,
            secondary_result=secondary_result,
        )

    # Fail-closed when both primary and secondary fail to produce finite probabilities
    fail_p = 1.0 if positive_is_hazard else 0.0
    return BinaryEnsembleVerdict(
        p_primary=None,
        p_secondary=None,
        p_secondary_smoothed=None,
        p_fused=fail_p,
        jsd=0.0,
        disagreement=False,
        escalate_to_system2=True,
        flagged=bool(positive_is_hazard),
        w_primary=0.0,
        w_secondary=0.0,
        primary_available=False,
        secondary_available=False,
        primary_result=primary_result,
        secondary_result=secondary_result,
    )


async def run_decision_ensemble(
    *,
    primary_call: Callable[[], Awaitable[dict[str, Any] | None]],
    secondary_call: Callable[[], Awaitable[dict[str, Any] | None]] | None,
    extract_prob: Callable[[dict[str, Any]], float | None],
    config: DecisionEnsembleRuntimeConfig | None = None,
    primary_calibrator: Callable[[float], float] | None = None,
    secondary_calibrator: Callable[[float], float] | None = None,
    primary_model: str = "gemini-decision-2",
    secondary_model: str = "opencode/jev-1.13-free",
    task_role: str = "default",
    tracker: RollingBrierTracker | None = None,
    positive_is_hazard: bool = True,
    is_multimodal: bool = False,
    secondary_supports_vision: bool = False,
) -> BinaryEnsembleVerdict:
    """Execute Decision fusion (Selective-Uncertainty or Always-On) with vision guard & Brier weighting."""
    cfg = config or DecisionEnsembleRuntimeConfig()
    primary_res: dict[str, Any] | None = None
    secondary_res: dict[str, Any] | None = None
    can_run_secondary = secondary_call is not None and cfg.enabled and (not is_multimodal or secondary_supports_vision)

    async def _run_primary() -> None:
        nonlocal primary_res
        try:
            primary_res = await primary_call()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug(f"[DecisionEnsemble] Primary model call failed ({task_role}): {exc}")
            primary_res = None

    async def _run_secondary() -> None:
        nonlocal secondary_res
        assert secondary_call is not None
        try:
            async with asyncio.timeout(cfg.secondary_timeout_seconds):
                secondary_res = await secondary_call()
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            logger.debug(
                f"[DecisionEnsemble] Secondary model timed out after {cfg.secondary_timeout_seconds:.2f}s ({task_role})"
            )
            secondary_res = None
        except Exception as exc:
            logger.debug(f"[DecisionEnsemble] Secondary model failed ({task_role}): {exc}")
            secondary_res = None

    if cfg.mode == "always_on":
        async with asyncio.TaskGroup() as tg:
            tg.create_task(_run_primary())
            if can_run_secondary:
                tg.create_task(_run_secondary())
        raw_p = extract_prob(primary_res) if isinstance(primary_res, dict) else None
        p_cal = primary_calibrator(raw_p) if (raw_p is not None and primary_calibrator is not None) else raw_p
    else:
        await _run_primary()
        raw_p = extract_prob(primary_res) if isinstance(primary_res, dict) else None
        p_cal = primary_calibrator(raw_p) if (raw_p is not None and primary_calibrator is not None) else raw_p
        in_uncertain_band = p_cal is None or (cfg.uncertainty_band_low <= float(p_cal) <= cfg.uncertainty_band_high)
        if can_run_secondary and in_uncertain_band:
            await _run_secondary()

    raw_s = extract_prob(secondary_res) if isinstance(secondary_res, dict) else None
    s_cal = secondary_calibrator(raw_s) if (raw_s is not None and secondary_calibrator is not None) else raw_s

    active_tracker = tracker or _DEFAULT_ROLLING_TRACKER
    p_brier = active_tracker.get_brier(primary_model, task_role, min_samples=cfg.brier_window_min_samples)
    s_brier = active_tracker.get_brier(secondary_model, task_role, min_samples=cfg.brier_window_min_samples)

    return fuse_binary_probabilities(
        p_cal,
        s_cal,
        config=cfg,
        primary_brier=p_brier,
        secondary_brier=s_brier,
        primary_result=primary_res,
        secondary_result=secondary_res,
        positive_is_hazard=positive_is_hazard,
    )


FACTUAL_HAZARD_DECISION_KEYS: frozenset[str] = frozenset(
    {
        "has_corporate_poison",
        "has_earnings_shock_conflict",
        "has_systemic_crash_veto",
        "contains_prompt_manipulation",
        "has_short_squeeze_catalyst",
        "has_execution_trap",
        "sr_wall_blocking",
        "sl_wick_trap",
        "severe_chop_whipsaw",
        "has_fatal_flaw",
    }
)
OUTCOME_HAZARD_DECISION_KEYS: frozenset[str] = frozenset(
    {
        "needs_system2_debate",
        "needs_system2_review",
        "is_counter_trend_trap",
        "thesis_invalidated",
    }
)


def resolve_calibration_target(question_key: str, y_win: int) -> int | None:
    """Map trade outcome y_win to a valid calibration target, skipping factual event detectors."""
    key = str(question_key or "").strip()
    if key in FACTUAL_HAZARD_DECISION_KEYS:
        return None
    if key in OUTCOME_HAZARD_DECISION_KEYS:
        return 1 - int(y_win)
    return int(y_win)


__all__ = [
    "BinaryEnsembleVerdict",
    "DecisionEnsembleRuntimeConfig",
    "FACTUAL_HAZARD_DECISION_KEYS",
    "OUTCOME_HAZARD_DECISION_KEYS",
    "RollingBrierTracker",
    "compute_dynamic_brier_weights",
    "fuse_binary_probabilities",
    "get_rolling_brier_tracker",
    "js_divergence",
    "resolve_calibration_target",
    "resolve_ensemble_config",
    "run_decision_ensemble",
    "temperature_smooth_probs",
]
