"""Deterministic numeric precheck + pure-semantic Asymmetric Ensemble v2 Debate Evidence Auditor & Telemetry Cascade."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
import json
from typing import Any, Optional

from monika.application.analysis.validators._decision_validator_helpers import (
    _create_secondary_client,
    _is_calibration_enabled,
    _resolve_model_name,
    extract_binary_prob,
    resolve_native_decision_client,
)
from monika.application.calibration.decision_calibrator import get_decision_calibrator
from monika.core.primitives.decision_ensemble import (
    resolve_ensemble_config,
    run_decision_ensemble,
)
from monika.core.primitives.decision_primitives import (
    Noul,
    normalize_decisions_questions,
    safe_finite_float as _finite_float,
)

_PRIMARY_AUDIT_KEYS: tuple[str, str] = (
    "has_factual_fabrication",
    "has_unaddressed_structural_veto",
)
_CONFLICT_KEY = "has_unresolved_conflict_or_ambiguity"


def _lookup_metric(evidence: Mapping[str, Any], *keys: str) -> Any:
    sources: list[Mapping[str, Any]] = [evidence]
    for nested_key in ("fact_sheet", "grounding", "market_microstructure", "original_context"):
        nested = evidence.get(nested_key)
        if isinstance(nested, Mapping):
            sources.append(nested)
    for src in sources:
        for key in keys:
            if key in src and src[key] is not None:
                return src[key]
    return None


def run_deterministic_debate_precheck(evidence: Mapping[str, Any]) -> tuple[bool, list[str]]:
    """0ms numeric/structural precheck protecting Decision Models from crowding/lexical traps."""
    reasons: list[str] = []

    if _lookup_metric(evidence, "news_blackout_4h") is True:
        reasons.append("news_blackout_4h")

    mins = _finite_float(_lookup_metric(evidence, "minutes_to_event", "minutes_to_next_high_impact_event"))
    if mins is not None and mins <= 30.0:
        reasons.append("imminent_tier1_event_le_30m")

    spread_ratio = _finite_float(_lookup_metric(evidence, "spread_ratio"))
    if spread_ratio is not None and spread_ratio >= 2.5:
        reasons.append("spread_toxicity_ge_2_5x")

    vpin = _finite_float(_lookup_metric(evidence, "vpin"))
    if vpin is not None and vpin >= 0.80:
        reasons.append("vpin_toxicity_ge_0_80")

    priced_in = _finite_float(_lookup_metric(evidence, "priced_in_score"))
    priced_override = bool(_lookup_metric(evidence, "priced_in_override_confirmed", "post_release_sweep_confirmed"))
    if priced_in is not None and priced_in >= 9.0 and not priced_override:
        reasons.append("priced_in_exhaustion_ge_9")

    ema_dist = _finite_float(_lookup_metric(evidence, "distance_from_ema20_atr"))
    if ema_dist is not None and abs(ema_dist) >= 2.2:
        reasons.append("ema20_overextension_ge_2_2_atr")

    crowding_same = _finite_float(_lookup_metric(evidence, "retail_same_side_crowding_pct"))
    if crowding_same is not None and crowding_same >= 80.0:
        reasons.append("retail_same_side_crowding_ge_80pct")

    return (len(reasons) > 0), reasons


def build_debate_evidence_audit_questions() -> dict[str, Noul]:
    """Pure semantic Decision Model audit questions free of thresholded numbers."""
    return {
        "has_factual_fabrication": Noul(
            instructions=(
                "Does any advocate claim or cited evidence fabricate, misquote, or directly contradict "
                "established grounding prices, macro readings, or allowed telemetry facts?"
            ),
            criteria={
                "true": "Factual contradiction or fabricated price/metric detected against grounding packet",
                "false": "All cited evidence aligns cleanly with established grounding facts",
            },
        ),
        "has_unaddressed_structural_veto": Noul(
            instructions=(
                "Did the dissenting side identify a concrete unrefuted structural defect or invalidation risk "
                "that the trade proponent failed to rebut with factual support?"
            ),
            criteria={
                "true": "Unrefuted concrete structural defect or broken setup invalidation present",
                "false": "All dissenting critiques are minor, addressed, or refuted by verifiable evidence",
            },
        ),
        _CONFLICT_KEY: Noul(
            instructions=(
                "Does the debate evidence remain genuinely ambiguous, balanced in uncertainty, or "
                "internally conflicted such that deeper System-2 deliberation is warranted?"
            ),
            criteria={
                "true": "Meaningful unresolved ambiguity warrants full System-2 debate reasoning",
                "false": "Evidence clarity is high with unambiguous directional/structural conclusion",
            },
        ),
    }


def classify_telemetry_cascade(
    *,
    det_veto: bool,
    p_ens: float,
    p_conflict: float,
    jsd: float,
    reject_threshold: float = 0.72,
    low_thinking_threshold: float = 0.30,
    jsd_threshold: float = 0.15,
    conflict_low_thinking_cap: float = 0.55,
) -> str:
    """Route verified debate payloads across FAST_REJECT / LOW_THINKING / HIGH_THINKING tiers."""
    if det_veto or p_ens >= reject_threshold:
        return "FAST_REJECT"
    if p_ens <= low_thinking_threshold and jsd <= jsd_threshold and p_conflict < conflict_low_thinking_cap:
        return "LOW_THINKING"
    return "HIGH_THINKING"


def _resolve_auditor_config(settings: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    analysis_cfg = settings.get("analysis") if isinstance(settings, Mapping) else None
    raw = analysis_cfg.get("debate_evidence_auditor") if isinstance(analysis_cfg, Mapping) else None
    cfg = raw if isinstance(raw, Mapping) else {}
    return {
        "enabled": bool(cfg.get("enabled", True)),
        "use_ensemble": bool(cfg.get("use_ensemble", True)),
        "reject_threshold": float(cfg.get("reject_threshold", 0.72)),
        "low_thinking_threshold": float(cfg.get("low_thinking_threshold", 0.30)),
        "jsd_threshold": float(cfg.get("jsd_threshold", 0.15)),
        "conflict_low_thinking_cap": float(cfg.get("conflict_low_thinking_cap", 0.55)),
    }


def _resolve_auditor_client(
    *,
    settings: Optional[Mapping[str, Any]],
    model_gateway: Any = None,
    primary_client: Any = None,
) -> Any:
    return resolve_native_decision_client(
        settings=settings,
        model_gateway=model_gateway,
        primary_client=primary_client,
        gateway_role="adjudication_verifier",
        task_role="adjudication_verifier",
        require_vision=False,
    )


def _max_defect_prob(res: Optional[Mapping[str, Any]]) -> Optional[float]:
    if not isinstance(res, Mapping):
        return None
    probs: list[float] = []
    for k in _PRIMARY_AUDIT_KEYS:
        p = extract_binary_prob(res, k)
        if p is not None:
            probs.append(p)
    if not probs:
        return None
    return max(probs)


def _calibrate_defect(
    prob: float,
    *,
    calibrator: Any,
    model_name: str,
    task_role: str = "adjudication_verifier",
) -> float:
    if calibrator is None:
        return prob
    return float(calibrator.calibrate(model_name, task_role, "debate_defect", prob))


async def audit_debate_evidence(
    evidence: Mapping[str, Any],
    *,
    settings: Optional[Mapping[str, Any]] = None,
    model_gateway: Any = None,
    primary_client: Any = None,
    secondary_client: Any = None,
) -> dict[str, Any]:
    """Run 0ms deterministic precheck + optional Asymmetric Ensemble v2 semantic audit."""
    cfg = _resolve_auditor_config(settings)
    if not cfg["enabled"]:
        return {
            "enabled": False,
            "cascade_tier": "HIGH_THINKING",
            "approved": True,
            "deterministic_veto": False,
            "veto_reasons": [],
            "p_ens": 0.0,
            "p_conflict": 0.0,
            "jsd": 0.0,
            "escalate_to_system2": False,
            "audit_source": "disabled",
        }

    det_veto, veto_reasons = run_deterministic_debate_precheck(evidence)
    if det_veto:
        return {
            "enabled": True,
            "cascade_tier": "FAST_REJECT",
            "approved": False,
            "deterministic_veto": True,
            "veto_reasons": veto_reasons,
            "p_ens": 1.0,
            "p_conflict": 0.0,
            "jsd": 0.0,
            "escalate_to_system2": False,
            "audit_source": "deterministic_precheck",
        }

    client = _resolve_auditor_client(
        settings=settings,
        model_gateway=model_gateway,
        primary_client=primary_client,
    )
    if client is None:
        return {
            "enabled": True,
            "cascade_tier": "HIGH_THINKING",
            "approved": True,
            "deterministic_veto": False,
            "veto_reasons": [],
            "p_ens": 0.0,
            "p_conflict": 0.0,
            "jsd": 0.0,
            "escalate_to_system2": False,
            "audit_source": "no_decision_client_fallback",
        }

    questions = build_debate_evidence_audit_questions()
    norm_q = (
        normalize_decisions_questions(questions, noul_criteria_mode="preserve", allow_indeterminate=True)
        if getattr(client, "supports_native_decisions", False) is True
        else questions
    )
    payload_str = json.dumps(evidence, ensure_ascii=False, sort_keys=True, default=str)[:12000]

    async def _primary_call() -> Optional[dict[str, Any]]:
        res = await client.classify_json(
            prompt="",
            state=payload_str,
            decision_questions=norm_q,
            task_role="adjudication_verifier",
        )
        return res if isinstance(res, dict) else None

    ens_cfg = resolve_ensemble_config(settings)
    llm_ens = (
        (settings.get("llm") or {}).get("decision_ensemble")
        if isinstance(settings, Mapping) and isinstance(settings.get("llm"), Mapping)
        else None
    )
    if not (isinstance(llm_ens, Mapping) and "mode" in llm_ens):
        ens_cfg = replace(ens_cfg, mode="always_on")
    sec = secondary_client
    if sec is None and cfg["use_ensemble"] and ens_cfg.enabled:
        sec = _create_secondary_client(settings, client, "adjudication_verifier", ens_cfg.secondary_model)

    calibrator = get_decision_calibrator() if _is_calibration_enabled(settings) else None
    primary_model = _resolve_model_name(client, "gemini-decision-2")

    if sec is not None and callable(getattr(sec, "classify_json", None)):
        sec_q = (
            normalize_decisions_questions(questions, noul_criteria_mode="preserve", allow_indeterminate=True)
            if getattr(sec, "supports_native_decisions", False) is True
            else questions
        )

        async def _secondary_call() -> Optional[dict[str, Any]]:
            res = await sec.classify_json(
                prompt="",
                state=payload_str,
                decision_questions=sec_q,
                task_role="adjudication_verifier",
            )
            return res if isinstance(res, dict) else None

        verdict = await run_decision_ensemble(
            primary_call=_primary_call,
            secondary_call=_secondary_call,
            extract_prob=_max_defect_prob,
            config=ens_cfg,
            primary_calibrator=lambda p: _calibrate_defect(p, calibrator=calibrator, model_name=primary_model),
            secondary_calibrator=lambda p: _calibrate_defect(
                p, calibrator=calibrator, model_name=ens_cfg.secondary_model
            ),
            primary_model=primary_model,
            secondary_model=ens_cfg.secondary_model,
            task_role="adjudication_verifier",
            positive_is_hazard=True,
        )
        raw_primary = verdict.primary_result
        p_ens = float(verdict.p_fused)
        jsd = float(verdict.jsd)
        escalate_sys2 = bool(verdict.escalate_to_system2)
        if verdict.primary_available and verdict.secondary_available:
            audit_source = "ensemble:primary+secondary"
        elif verdict.primary_available:
            audit_source = "ensemble:primary_only"
        else:
            audit_source = "ensemble:secondary_only"
    else:
        raw_primary = await _primary_call()
        p_raw = _max_defect_prob(raw_primary)
        if p_raw is None:
            return {
                "enabled": True,
                "cascade_tier": "HIGH_THINKING",
                "approved": True,
                "deterministic_veto": False,
                "veto_reasons": [],
                "p_ens": 0.5,
                "p_conflict": 0.5,
                "jsd": 0.0,
                "escalate_to_system2": True,
                "audit_source": "primary_empty_escalate",
            }
        p_ens = _calibrate_defect(p_raw, calibrator=calibrator, model_name=primary_model)
        jsd = 0.0
        escalate_sys2 = False
        audit_source = f"primary:{primary_model or 'decision'}"

    p_conflict_raw = extract_binary_prob(raw_primary, _CONFLICT_KEY)
    p_conflict = 0.5 if p_conflict_raw is None else float(p_conflict_raw)
    if escalate_sys2 and p_ens < cfg["reject_threshold"]:
        cascade_tier = "HIGH_THINKING"
    else:
        cascade_tier = classify_telemetry_cascade(
            det_veto=False,
            p_ens=p_ens,
            p_conflict=p_conflict,
            jsd=jsd,
            reject_threshold=cfg["reject_threshold"],
            low_thinking_threshold=cfg["low_thinking_threshold"],
            jsd_threshold=cfg["jsd_threshold"],
            conflict_low_thinking_cap=cfg["conflict_low_thinking_cap"],
        )

    sem_reasons: list[str] = []
    if cascade_tier == "FAST_REJECT" and isinstance(raw_primary, Mapping):
        for k in _PRIMARY_AUDIT_KEYS:
            kp = extract_binary_prob(raw_primary, k)
            if kp is not None and kp >= cfg["reject_threshold"]:
                sem_reasons.append(k)
        if not sem_reasons:
            sem_reasons.append("semantic_ensemble_defect")

    return {
        "enabled": True,
        "cascade_tier": cascade_tier,
        "approved": cascade_tier != "FAST_REJECT",
        "deterministic_veto": False,
        "veto_reasons": sem_reasons,
        "p_ens": round(p_ens, 4),
        "p_conflict": round(p_conflict, 4),
        "jsd": round(jsd, 4),
        "escalate_to_system2": escalate_sys2,
        "audit_source": audit_source,
    }


__all__ = [
    "audit_debate_evidence",
    "build_debate_evidence_audit_questions",
    "classify_telemetry_cascade",
    "run_deterministic_debate_precheck",
]
