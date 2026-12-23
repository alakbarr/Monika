"""
Shared Decision Model evaluation, Noul boolean parsing, calibration, and optional
Asymmetric Ensemble v2 execution helpers for Stage 1/2/Risk validators.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
import math
from typing import Any

from monika.application.calibration.decision_calibrator import get_decision_calibrator
from monika.core.primitives.decision_ensemble import (
    BinaryEnsembleVerdict,
    resolve_ensemble_config,
    run_decision_ensemble,
)
from monika.core.primitives.decision_primitives import (
    extract_binary_prob,
    normalize_decisions_questions,
    parse_noul_bool,
)
from monika.domain.ports.runtime_ports import (
    resolve_native_decision_client,
    resolve_secondary_decision_client,
)


def _is_calibration_enabled(settings: Mapping[str, Any] | None) -> bool:
    if not isinstance(settings, Mapping):
        return False
    if "confidence_calibration" not in settings or settings.get("confidence_calibration") is None:
        return True
    cal_cfg = settings.get("confidence_calibration")
    if not isinstance(cal_cfg, Mapping):
        return False
    val = cal_cfg.get("decision_model_calibration_enabled")
    return True if val is None else bool(val)


def eval_noul_flag(
    result: Mapping[str, Any],
    key: str,
    *,
    threshold: float = 0.5,
    strict: bool = False,
    default: bool = False,
    indeterminate_default: bool = True,
) -> bool:
    """Safely evaluate a boolean/Noul/numeric field using `_noul_probs` when available."""
    val = result.get(key)
    if isinstance(val, str) and val.strip().lower() == "indeterminate":
        return indeterminate_default

    noul_probs = result.get("_noul_probs")
    if isinstance(noul_probs, Mapping) and key in noul_probs:
        raw_prob = noul_probs[key]
        if not isinstance(raw_prob, bool) and isinstance(raw_prob, (int, float)):
            p = float(raw_prob)
            if math.isfinite(p):
                return (p > threshold) if strict else (p >= threshold)

    if key not in result or val is None:
        return default
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        fv = float(val)
        if not math.isfinite(fv):
            return default
        return (fv > threshold) if strict else (fv >= threshold)
    if isinstance(val, str):
        return parse_noul_bool(val, default=default)
    return default


def has_indeterminate_field(result: Mapping[str, Any], keys: tuple[str, ...]) -> bool:
    """Return True if any listed field in a Decision result is `indeterminate`."""
    return any(isinstance(result.get(k), str) and str(result.get(k)).strip().lower() == "indeterminate" for k in keys)


def _resolve_model_name(client: Any, fallback: str = "") -> str:
    raw = getattr(client, "model", None) or getattr(client, "model_name", None) or fallback
    return str(raw or "").strip()


def _create_secondary_client(
    settings: Mapping[str, Any] | None,
    primary_client: Any,
    task_role: str,
    secondary_model: str,
) -> Any | None:
    return resolve_secondary_decision_client(
        settings=settings,
        primary_client=primary_client,
        task_role=task_role,
        secondary_model=secondary_model,
    )


def prepare_decision_questions_for_client(
    client: Any,
    questions: dict[str, Any],
    *,
    allow_indeterminate: bool = True,
) -> dict[str, Any]:
    """Attach `indeterminate` Choice criterion only when dispatching to native Decision Models."""
    if getattr(client, "supports_native_decisions", False) is True and allow_indeterminate:
        return normalize_decisions_questions(questions, allow_indeterminate=True)
    return questions


async def invoke_validator_with_optional_ensemble(
    *,
    primary_client: Any,
    primary_call: Callable[[], Awaitable[dict[str, Any] | None]],
    settings: Mapping[str, Any] | None,
    task_role: str,
    prompt: str,
    system_prompt: str,
    schema: dict[str, Any],
    decision_questions: dict[str, Any],
    prob_key: str,
    temperature: float = 0.0,
    positive_is_hazard: bool = True,
    is_multimodal: bool = False,
) -> tuple[dict[str, Any] | None, BinaryEnsembleVerdict | None]:
    """Execute validator natively and fuse with Selective/Asymmetric Ensemble when configured."""
    if getattr(primary_client, "supports_native_decisions", False) is not True:
        return await primary_call(), None

    cfg = resolve_ensemble_config(settings)
    secondary_client = (
        _create_secondary_client(settings, primary_client, task_role, cfg.secondary_model) if cfg.enabled else None
    )
    calibrator = get_decision_calibrator() if _is_calibration_enabled(settings) else None
    primary_model = _resolve_model_name(primary_client, "gemini-decision-2")

    if secondary_client is None:
        primary_res = await primary_call()
        if isinstance(primary_res, dict) and calibrator is not None:
            raw_p = extract_binary_prob(primary_res, prob_key)
            if raw_p is not None:
                noul_map = dict(primary_res.get("_noul_probs") or {})
                noul_map[prob_key] = calibrator.calibrate(primary_model, task_role, prob_key, raw_p)
                primary_res = {**primary_res, "_noul_probs": noul_map}
        return primary_res, None

    sec_questions = normalize_decisions_questions(
        decision_questions, noul_criteria_mode="preserve", allow_indeterminate=True
    )
    secondary_supports_vision = getattr(secondary_client, "supports_vision", False) is True

    async def _secondary_call() -> dict[str, Any] | None:
        return await secondary_client.classify_json(
            prompt=prompt,
            system_prompt=system_prompt,
            schema=schema,
            decision_questions=sec_questions,
            temperature=temperature,
        )

    verdict = await run_decision_ensemble(
        primary_call=primary_call,
        secondary_call=_secondary_call,
        extract_prob=lambda res: extract_binary_prob(res, prob_key),
        config=cfg,
        primary_calibrator=(
            (lambda p: calibrator.calibrate(primary_model, task_role, prob_key, p)) if calibrator is not None else None
        ),
        secondary_calibrator=(
            (lambda p: calibrator.calibrate(cfg.secondary_model, task_role, prob_key, p))
            if calibrator is not None
            else None
        ),
        primary_model=primary_model,
        secondary_model=cfg.secondary_model,
        task_role=task_role,
        positive_is_hazard=positive_is_hazard,
        is_multimodal=is_multimodal,
        secondary_supports_vision=secondary_supports_vision,
    )

    chosen: dict[str, Any] | None = None
    if isinstance(verdict.primary_result, dict):
        chosen = dict(verdict.primary_result)
    elif isinstance(verdict.secondary_result, dict):
        chosen = dict(verdict.secondary_result)

    if chosen is None:
        return None, verdict

    noul_map = dict(chosen.get("_noul_probs") or {})
    noul_map[prob_key] = round(float(verdict.p_fused), 4)
    chosen["_noul_probs"] = noul_map

    ens_meta = {
        "p_fused": verdict.p_fused,
        "p_primary": verdict.p_primary,
        "p_secondary": verdict.p_secondary,
        "jsd": verdict.jsd,
        "disagreement": verdict.disagreement,
        "escalate_to_system2": verdict.escalate_to_system2,
        "flagged": verdict.flagged,
        "primary_available": verdict.primary_available,
        "secondary_available": verdict.secondary_available,
        "positive_is_hazard": positive_is_hazard,
    }
    chosen["_ensemble"] = ens_meta
    chosen["_ensemble_verdict"] = ens_meta
    if calibrator is not None and hasattr(calibrator, "record_observation"):
        eff_raw_p = verdict.p_primary if verdict.p_primary is not None else verdict.p_fused
        calibrator.record_observation(
            model_name=primary_model,
            task_role=task_role,
            question_key=prob_key,
            raw_prob=float(eff_raw_p),
            outcome=bool(verdict.flagged),
        )
    return chosen, verdict


__all__ = [
    "eval_noul_flag",
    "extract_binary_prob",
    "has_indeterminate_field",
    "invoke_validator_with_optional_ensemble",
    "prepare_decision_questions_for_client",
    "resolve_native_decision_client",
]
