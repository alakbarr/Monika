# ==============================================================================
# File: application/analysis/council/cognitive_strategy_auditor.py
# ==============================================================================

"""Role-Calibrated Inline Cognitive & Multi-TF Visual Auditor for 5-Strategy Multi-Asset Core.

Strict invariants:
- ZERO hardcoded model names: resolves EVERY role exclusively through
  ``ModelProviderGatewayPort.resolve_client_with_fallback(task_role, settings=settings)``.
- Two-Track Routing:
  * Track 1 (`connors_rsi2_equity`, `index_ibs_pullback`, `equity_intraday_gap_fade`):
    text-only corporate poison, `EQ_EARN`, Stage 1 Global Macro Brief, bounded 48h symbol news & telemetry.
    Never renders dip-panic charts that falsely veto statistical mean-reversion winners.
  * Track 2 (`metals_donchian_trend`, `london_gold_breakout`, `crypto_donchian_h4`):
    multimodal 4-panel (D1 + H4 + H1 + M15) chart verification + physics-grounded prompt.
- Honors ``ZomaVisualAuditorConfig.visual_conviction_sizing_mode``:
  ``"shadow_telemetry"`` (default) logs calibrated multiplier cleanly without altering risk sizing;
  ``"soft_sizing"`` bounds conviction sizing multiplier strictly within ``[0.85, 1.15]``
  without weakening Stop Loss or R:R >= 1.50 invariants.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
import json
import logging
import math
import time
from typing import Any, Literal, Optional
from zoneinfo import ZoneInfo

import pandas as pd

import monika.core.primitives.clock as clock

from monika.application.analysis.council._track1_decision_cascade import (
    run_track1_decision_cascade as _run_track1_decision_cascade_impl,
)
from monika.application.analysis.validators.chart_visual_auditor import audit_charts_batch
from monika.application.analysis.validators.multi_tf_chart_renderer import render_multi_tf_chart_png
from monika.core.config.role_profiles import resolve_canonical_task_role
from monika.core.primitives.decision_primitives import safe_finite_float
from monika.domain.ports.model_provider_port import ModelProviderGatewayPort

logger = logging.getLogger("TradingAgent.CognitiveStrategyAuditor")

_TRACK1_MEAN_REVERSION_STRATEGIES: frozenset[str] = frozenset(
    {
        "connors_rsi2_equity",
        "index_ibs_pullback",
        "equity_intraday_gap_fade",
        "equity_gap_fade_bear_short",
    }
)
_TRACK2_BREAKOUT_STRATEGIES: frozenset[str] = frozenset(
    {
        "metals_donchian_trend",
        "london_gold_breakout",
        "crypto_donchian_h4",
    }
)

_COGNITIVE_VERDICT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["APPROVE", "VETO"]},
        "confidence": {"type": "number"},
        "conviction_tier": {"type": "string", "enum": ["HIGH", "STANDARD", "CAUTIOUS"]},
        "poison_or_defect_flags": {"type": "array", "items": {"type": "string"}},
        "rationale": {"type": "string"},
    },
    "required": ["verdict", "confidence", "conviction_tier", "poison_or_defect_flags", "rationale"],
}

_DEBATE_ROLE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "side": {"type": "string", "enum": ["BULL", "BEAR"]},
        "key_points": {"type": "array", "items": {"type": "string"}},
        "risk_flags": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["side", "key_points", "risk_flags"],
}

_DEBATE_JUDGE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["APPROVE", "VETO"]},
        "confidence": {"type": "number"},
        "conviction_tier": {"type": "string", "enum": ["HIGH", "STANDARD", "CAUTIOUS"]},
        "poison_or_defect_flags": {"type": "array", "items": {"type": "string"}},
        "rationale": {"type": "string"},
        "win_probability": {"type": "number", "minimum": 0.0, "maximum": 1.0},
        "fatal_flaw": {"type": "boolean"},
        "fatal_flaw_reason": {"type": "string"},
    },
    "required": ["verdict", "confidence", "conviction_tier", "poison_or_defect_flags", "rationale"],
}

STRATEGY_BASE_WR: dict[str, float] = {
    "connors_rsi2_equity": 0.72,
    "index_ibs_pullback": 0.70,
    "metals_donchian_trend": 0.50,
    "london_gold_breakout": 0.54,
    "equity_intraday_gap_fade": 0.60,
    "equity_gap_fade_bear_short": 0.558,
}


def resolve_cognitive_track(strategy_id: str) -> Literal["track1_text", "track2_multimodal"]:
    """Route S1/S2/S5 to Track 1 text-only audit and S3/S4 to Track 2 multimodal multi-TF audit."""
    clean = str(strategy_id or "").strip().lower()
    if clean in _TRACK2_BREAKOUT_STRATEGIES:
        return "track2_multimodal"
    return "track1_text"


def _resolve_sizing_mode(settings: Optional[Mapping[str, Any]]) -> str:
    analysis_cfg = settings.get("analysis") if isinstance(settings, Mapping) else None
    zoma_cfg = analysis_cfg.get("zoma_visual_auditor") if isinstance(analysis_cfg, Mapping) else None
    raw = (
        str(zoma_cfg.get("visual_conviction_sizing_mode") or "shadow_telemetry").strip().lower()
        if isinstance(zoma_cfg, Mapping)
        else "shadow_telemetry"
    )
    return "soft_sizing" if raw == "soft_sizing" else "shadow_telemetry"


def _has_distinct_secondary_role(settings: Optional[Mapping[str, Any]]) -> bool:
    llm_cfg = settings.get("llm") if isinstance(settings, Mapping) else None
    task_roles = llm_cfg.get("task_roles") if isinstance(llm_cfg, Mapping) else None
    if not isinstance(task_roles, Mapping):
        return False
    prim = task_roles.get("stage2_per_asset_primary")
    sec = task_roles.get("stage2_per_asset_secondary")
    if not isinstance(sec, Mapping) or not str(sec.get("primary") or "").strip():
        return False
    prim_model = str(prim.get("primary") or "").strip() if isinstance(prim, Mapping) else ""
    return str(sec.get("primary") or "").strip() != prim_model


def _resolve_outage_fallback_multiplier(settings: Optional[Mapping[str, Any]]) -> float:
    analysis_cfg = settings.get("analysis") if isinstance(settings, Mapping) else None
    zoma_cfg = analysis_cfg.get("zoma_visual_auditor") if isinstance(analysis_cfg, Mapping) else None
    raw = zoma_cfg.get("llm_outage_fallback_multiplier", 0.50) if isinstance(zoma_cfg, Mapping) else 0.50
    parsed = safe_finite_float(raw)
    if parsed is None:
        return 0.50
    return max(0.0, min(1.0, parsed))


def _resolve_down_weight_multiplier(settings: Optional[Mapping[str, Any]]) -> float:
    analysis_cfg = settings.get("analysis") if isinstance(settings, Mapping) else None
    zoma_cfg = analysis_cfg.get("zoma_visual_auditor") if isinstance(analysis_cfg, Mapping) else None
    raw = zoma_cfg.get("down_weight_multiplier", 0.50) if isinstance(zoma_cfg, Mapping) else 0.50
    parsed = safe_finite_float(raw)
    if parsed is None or parsed <= 0.0:
        return 0.50
    return min(1.0, parsed)


def _clamp_confidence(raw: Any, default: float = 0.70) -> float:
    parsed = safe_finite_float(raw)
    if parsed is None:
        return default
    return max(0.0, min(1.0, parsed))


async def _invoke_role_with_model(
    model_gateway: ModelProviderGatewayPort,
    task_role: str,
    *,
    prompt: str,
    system: str,
    schema: dict[str, Any],
    settings: Optional[Mapping[str, Any]],
    blocks: Optional[list[dict[str, Any]]] = None,
    require_vision: bool = False,
    timeout_secs: float = 45.0,
) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    canonical = resolve_canonical_task_role(task_role, warn=False)
    try:
        client = model_gateway.resolve_client_with_fallback(canonical, settings=dict(settings) if settings else None)
    except Exception as exc:
        logger.debug(f"[CognitiveAuditor] No client for role '{canonical}': {exc}")
        return None, None
    if client is None:
        return None, None
    model_id = str(getattr(client, "resolved_model", None) or getattr(client, "model", None) or "").strip() or None
    eff_blocks = blocks
    if eff_blocks is not None and not getattr(client, "supports_vision", True):
        logger.warning(
            "[CognitiveAuditor] Client for '%s' (%s) lacks vision capability; stripping image blocks for text-only fallback.",
            canonical,
            model_id or "unknown",
        )
        eff_blocks = None
    try:
        async with asyncio.timeout(timeout_secs):
            if eff_blocks is not None and hasattr(client, "classify_json"):
                res = await client.classify_json(prompt=prompt, system_prompt=system, schema=schema, state=eff_blocks)
                return (res if isinstance(res, dict) else None), model_id
            if hasattr(client, "generate_json"):
                res = await client.generate_json(prompt=prompt, system=system, schema=schema)
                return (res if isinstance(res, dict) else None), model_id
            if hasattr(client, "classify_json"):
                res = await client.classify_json(prompt=prompt, system_prompt=system, schema=schema)
                return (res if isinstance(res, dict) else None), model_id
            return None, model_id
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning(f"[CognitiveAuditor] Role '{canonical}' call failed ({type(exc).__name__}): {exc}")
        return None, model_id


async def _invoke_role_safe(
    model_gateway: ModelProviderGatewayPort,
    task_role: str,
    *,
    prompt: str,
    system: str,
    schema: dict[str, Any],
    settings: Optional[Mapping[str, Any]],
    blocks: Optional[list[dict[str, Any]]] = None,
    require_vision: bool = False,
    timeout_secs: float = 45.0,
) -> Optional[dict[str, Any]]:
    res, _ = await _invoke_role_with_model(
        model_gateway,
        task_role,
        prompt=prompt,
        system=system,
        schema=schema,
        settings=settings,
        blocks=blocks,
        require_vision=require_vision,
        timeout_secs=timeout_secs,
    )
    return res


def _build_audit_prompts(
    *,
    candidate: Mapping[str, Any],
    track: Literal["track1_text", "track2_multimodal"],
    macro_brief: Optional[Mapping[str, Any]],
    telemetry: Optional[Mapping[str, Any]],
    manifest: Optional[Mapping[str, Any]],
) -> tuple[str, str]:
    sym = str(candidate.get("symbol") or "UNKNOWN")
    strat = str(candidate.get("strategy_id") or "")
    track_rule = (
        "TRACK 1 (Mean-Reversion / Pullback Corporate & Macro Poison Audit): "
        "Statistically calibrated short-term oversold pullbacks look ugly on candlestick charts. "
        "Approve normal healthy dips unless concrete corporate poison exists (active EQ_EARN window, SEC halt, "
        "accounting fraud, bankruptcy risk, acute idiosyncratic shock, or severe Stage 1 systemic crash veto)."
        if track == "track1_text"
        else "TRACK 2 (Multi-TF D1+H4+H1+M15 Breakout Physics Audit): "
        "Inspect the 4-panel chart AND numeric telemetry. Approve clean coil breakouts aligned with D1/H4 trend. "
        "Only VETO on verified structural exhaustion climax (parabolic climax wick slamming directly into blocking S/R "
        "resistance wall or severe erratic whipsaw trapping breakout)."
    )
    payload = {
        "symbol": sym,
        "strategy_id": strat,
        "direction": str(candidate.get("direction") or "").upper(),
        "entry_price": candidate.get("entry_price"),
        "stop_loss": candidate.get("stop_loss"),
        "take_profit": candidate.get("take_profit"),
        "macro_brief_summary": {
            "macro_regime": (macro_brief or {}).get("macro_regime") or (macro_brief or {}).get("risk_sentiment"),
            "currency_bias": (macro_brief or {}).get("currency_bias"),
            "key_drivers": (macro_brief or {}).get("key_drivers"),
        },
        "telemetry": dict(telemetry or {}),
        "chart_manifest": dict(manifest or {}),
    }
    sys_prompt = (
        "You are Monika's Role-Calibrated Cognitive Risk Auditor. "
        f"{track_rule} NEVER widen SL or lower R:R < 1.50. Return valid JSON only."
    )
    return sys_prompt, f"Evaluate candidate strictly from grounded evidence:\n{json.dumps(payload, default=str)}"


def _compute_conviction_multiplier(
    tier: str,
    confidence: float,
    approved: bool,
    *,
    win_probability: Optional[float] = None,
    strategy_id: str = "",
) -> float:
    """Compute bounded shadow/soft conviction sizing multiplier strictly within [0.85, 1.15]."""
    if not approved:
        return 0.0
    if win_probability is not None and math.isfinite(win_probability) and 0.0 <= win_probability <= 1.0:
        base_wr = STRATEGY_BASE_WR.get(strategy_id.strip().lower(), 0.60)
        return round(max(0.85, min(1.15, 1.0 + 0.75 * (win_probability - base_wr))), 4)
    upper_tier = tier.strip().upper()
    if upper_tier == "HIGH" and confidence >= 0.78:
        return 1.15
    if upper_tier == "CAUTIOUS" or confidence < 0.55:
        return 0.85
    return 1.0


def _should_probe_cascade_role(settings: Optional[Mapping[str, Any]], role: str) -> bool:
    llm_cfg = settings.get("llm") if isinstance(settings, Mapping) else None
    task_roles = llm_cfg.get("task_roles") if isinstance(llm_cfg, Mapping) else None
    if isinstance(task_roles, Mapping) and task_roles and role not in task_roles:
        return False
    return True


async def _run_track1_decision_cascade(
    *,
    candidate: Mapping[str, Any],
    settings: Optional[Mapping[str, Any]],
    model_gateway: ModelProviderGatewayPort,
    macro_brief: Optional[Mapping[str, Any]],
    telemetry: Optional[Mapping[str, Any]],
    sizing_mode: str,
    recent_symbol_news: Optional[Sequence[Mapping[str, Any]]] = None,
    as_of: Optional[datetime] = None,
    enforce_nyse_deadline: bool = False,
) -> Optional[dict[str, Any]]:
    return await _run_track1_decision_cascade_impl(
        candidate=candidate,
        settings=settings,
        model_gateway=model_gateway,
        macro_brief=macro_brief,
        telemetry=telemetry,
        sizing_mode=sizing_mode,
        recent_symbol_news=recent_symbol_news,
        should_probe_fn=_should_probe_cascade_role,
        as_of=as_of,
        enforce_nyse_deadline=enforce_nyse_deadline,
    )


def _format_zoma_fast_outcome(
    z_out: Mapping[str, Any],
    *,
    track: str,
    sizing_mode: str,
    manifest: dict[str, Any],
    settings: Optional[Mapping[str, Any]],
) -> Optional[dict[str, Any]]:
    """Map non-degraded ZOMA v2 route (down_weight / FAST_VETO / FAST_APPROVE) to audit payload."""
    route = str(z_out.get("route") or "")
    z_model = z_out.get("decision_model")
    z_role = str(z_out.get("decision_task_role") or "track2_zoma_visual")
    raw_probs = z_out.get("decision_probs")
    z_probs = dict(raw_probs) if isinstance(raw_probs, Mapping) else {}
    if str(z_out.get("advisory_action") or "").strip().lower() == "down_weight":
        raw_rec = safe_finite_float(z_out.get("recommended_risk_multiplier"))
        eff_dw = (
            raw_rec
            if raw_rec is not None and math.isfinite(raw_rec) and 0.0 < raw_rec <= 1.0
            else _resolve_down_weight_multiplier(settings)
        )
        return {
            "status": "zoma_down_weight",
            "track": track,
            "approved": True,
            "verdict": "DOWN_WEIGHT",
            "confidence": _clamp_confidence(z_out.get("p_max"), default=0.65),
            "conviction_tier": "CAUTIOUS",
            "poison_or_defect_flags": ["zoma_visual_defect"],
            "rationale": f"ZOMA v2 Track 2 advisory down-weight (p_max={z_out.get('p_max')}, mult={eff_dw:.2f})",
            "sizing_multiplier": eff_dw,
            "shadow_visual_conviction_multiplier": eff_dw,
            "visual_conviction_sizing_mode": sizing_mode,
            "chart_manifest": manifest,
            "roles_invoked": {"zoma_visual_decision": True},
            "decision_model": z_model,
            "decision_task_role": z_role,
            "decision_probs": z_probs,
        }
    if route == "FAST_VETO":
        return {
            "status": "zoma_fast_veto",
            "track": track,
            "approved": False,
            "verdict": "VETO",
            "confidence": _clamp_confidence(z_out.get("p_max"), default=0.85),
            "conviction_tier": "CAUTIOUS",
            "poison_or_defect_flags": ["zoma_visual_defect"],
            "rationale": f"ZOMA v2 Track 2 fast veto (p_max={z_out.get('p_max')})",
            "sizing_multiplier": 0.0,
            "shadow_visual_conviction_multiplier": 0.0,
            "visual_conviction_sizing_mode": sizing_mode,
            "chart_manifest": manifest,
            "roles_invoked": {"zoma_visual_decision": True},
            "decision_model": z_model,
            "decision_task_role": z_role,
            "decision_probs": z_probs,
        }
    if route == "FAST_APPROVE":
        shadow_z = safe_finite_float(z_out.get("shadow_visual_conviction_multiplier")) or 1.0
        eff_z = shadow_z if sizing_mode == "soft_sizing" else 1.0
        p_max_z = safe_finite_float(z_out.get("p_max")) or 0.0
        return {
            "status": "zoma_fast_approve",
            "track": track,
            "approved": True,
            "verdict": "APPROVE",
            "confidence": _clamp_confidence(1.0 - p_max_z, default=0.80),
            "conviction_tier": "HIGH" if shadow_z > 1.0 else "STANDARD",
            "poison_or_defect_flags": [],
            "rationale": f"ZOMA v2 Track 2 fast approve (p_max={z_out.get('p_max')})",
            "sizing_multiplier": eff_z,
            "shadow_visual_conviction_multiplier": shadow_z,
            "visual_conviction_sizing_mode": sizing_mode,
            "chart_manifest": manifest,
            "roles_invoked": {"zoma_visual_decision": True},
            "decision_model": z_model,
            "decision_task_role": z_role,
            "decision_probs": z_probs,
        }
    return None


_NY_TZ = ZoneInfo("America/New_York")


async def _enforce_e8_track1_fail_closed(
    *,
    candidate: Mapping[str, Any],
    settings: Optional[Mapping[str, Any]],
    model_gateway: Optional[ModelProviderGatewayPort],
    macro_brief: Optional[Mapping[str, Any]],
    telemetry: Optional[Mapping[str, Any]],
    sizing_mode: str,
    recent_symbol_news: Optional[Sequence[Mapping[str, Any]]],
    manifest: dict[str, Any],
    as_of: Optional[datetime],
) -> dict[str, Any]:
    """Fail-closed Track 1 gate for E8 enforcing 09:38 ET cutoff both pre- and post-await."""

    def _veto(reason: str) -> dict[str, Any]:
        return {
            "status": "e8_track1_fail_closed_veto",
            "track": "track1_text",
            "approved": False,
            "verdict": "VETO",
            "confidence": 1.0,
            "conviction_tier": "CAUTIOUS",
            "poison_or_defect_flags": [reason],
            "rationale": f"E8 Track 1 fail-closed veto: {reason}",
            "sizing_multiplier": 0.0,
            "shadow_visual_conviction_multiplier": 0.0,
            "visual_conviction_sizing_mode": sizing_mode,
            "chart_manifest": manifest,
            "decision_model": None,
            "decision_task_role": "track1_quant_audit",
            "decision_probs": {},
        }

    et_pre = (clock.ensure_utc(as_of) or clock.now()).astimezone(_NY_TZ)
    if (et_pre.hour, et_pre.minute, et_pre.second) > (9, 37, 30):
        return _veto("cutoff_exceeded_pre_audit")
    if model_gateway is None:
        return _veto("no_model_gateway")
    t0_mono = time.monotonic()
    t1_res = await _run_track1_decision_cascade(
        candidate=candidate,
        settings=settings,
        model_gateway=model_gateway,
        macro_brief=macro_brief,
        telemetry=telemetry,
        sizing_mode=sizing_mode,
        recent_symbol_news=recent_symbol_news,
        as_of=as_of,
        enforce_nyse_deadline=True,
    )
    elapsed_mono = max(0.0, time.monotonic() - t0_mono)
    post_base = clock.ensure_utc(as_of)
    post_utc = (post_base + timedelta(seconds=elapsed_mono)) if post_base is not None else clock.now()
    et_post = post_utc.astimezone(_NY_TZ)
    if (et_post.hour, et_post.minute, et_post.second) > (9, 37, 30):
        return _veto("cutoff_exceeded_post_audit")
    if t1_res is None:
        return _veto("track1_unavailable_or_uncertain")
    return t1_res


def _maybe_render_track2_chart(
    *,
    track: str,
    sym: str,
    strat: str,
    candidate: Mapping[str, Any],
    bars_by_tf: Optional[Mapping[str, Sequence[Mapping[str, Any]] | pd.DataFrame]],
    as_of: Optional[datetime],
    telemetry: Optional[Mapping[str, Any]],
) -> tuple[Optional[str], dict[str, Any]]:
    if not (track == "track2_multimodal" and isinstance(bars_by_tf, Mapping) and bars_by_tf):
        return None, {}
    raw_cand_meta = candidate.get("meta")
    cand_meta: Mapping[str, Any] = raw_cand_meta if isinstance(raw_cand_meta, Mapping) else {}
    bo_time = candidate.get("breakout_bar_time") or cand_meta.get("breakout_bar_time")
    return render_multi_tf_chart_png(
        sym,
        bars_by_tf=bars_by_tf,
        direction=str(candidate.get("direction") or ""),
        entry_price=candidate.get("entry_price"),
        stop_loss=candidate.get("stop_loss"),
        take_profit=candidate.get("take_profit"),
        blocking_sr_level=candidate.get("blocking_sr_level"),
        as_of=as_of,
        telemetry_summary=telemetry,
        strategy_id=strat or None,
        breakout_bar_time=bo_time,
    )


async def audit_edge_candidate(
    candidate: Mapping[str, Any],
    *,
    settings: Optional[Mapping[str, Any]] = None,
    model_gateway: Optional[ModelProviderGatewayPort] = None,
    macro_brief: Optional[Mapping[str, Any]] = None,
    bars_by_tf: Optional[Mapping[str, Sequence[Mapping[str, Any]] | pd.DataFrame]] = None,
    telemetry: Optional[Mapping[str, Any]] = None,
    recent_symbol_news: Optional[Sequence[Mapping[str, Any]]] = None,
    as_of: Optional[datetime] = None,
    require_cognitive_approval: bool = False,
) -> dict[str, Any]:
    """Run full-role cognitive audit (Track 1 text or Track 2 Multi-TF visual) on an S1-S5 candidate."""
    strat = str(candidate.get("strategy_id") or "")
    sym = str(candidate.get("symbol") or "UNKNOWN")
    track = resolve_cognitive_track(strat)
    sizing_mode = _resolve_sizing_mode(settings)
    outage_mult = _resolve_outage_fallback_multiplier(settings)

    chart_b64, manifest = _maybe_render_track2_chart(
        track=track,
        sym=sym,
        strat=strat,
        candidate=candidate,
        bars_by_tf=bars_by_tf,
        as_of=as_of,
        telemetry=telemetry,
    )

    if strat == "equity_gap_fade_bear_short":
        return await _enforce_e8_track1_fail_closed(
            candidate=candidate,
            settings=settings,
            model_gateway=model_gateway,
            macro_brief=macro_brief,
            telemetry=telemetry,
            sizing_mode=sizing_mode,
            recent_symbol_news=recent_symbol_news,
            manifest=manifest,
            as_of=as_of,
        )

    if model_gateway is None:
        approved = not require_cognitive_approval
        return {
            "status": "skipped_no_gateway",
            "track": track,
            "approved": approved,
            "sizing_multiplier": outage_mult if approved else 0.0,
            "shadow_visual_conviction_multiplier": 1.0,
            "visual_conviction_sizing_mode": sizing_mode,
            "chart_manifest": manifest,
            "decision_model": None,
            "decision_task_role": f"{track}_outage",
            "decision_probs": {},
        }

    # Dual-Process Cascade (System-1 / ZOMA v2 fast path before System-2 debate)
    if track == "track1_text":
        t1_fast = await _run_track1_decision_cascade(
            candidate=candidate,
            settings=settings,
            model_gateway=model_gateway,
            macro_brief=macro_brief,
            telemetry=telemetry,
            sizing_mode=sizing_mode,
            recent_symbol_news=recent_symbol_news,
        )
        if t1_fast is not None:
            return t1_fast
    elif chart_b64 is not None and _should_probe_cascade_role(settings, "pattern_context_verifier"):
        zoma_outcomes = await audit_charts_batch(
            [
                {
                    **dict(candidate),
                    "symbol": sym,
                    "bars_by_tf": bars_by_tf,
                    "pre_rendered_b64": chart_b64,
                    "pre_rendered_manifest": manifest,
                }
            ],
            settings=settings,
            model_gateway=model_gateway,
        )
        z_out = zoma_outcomes.get(sym)
        if isinstance(z_out, Mapping) and not z_out.get("audit_degraded"):
            z_mapped = _format_zoma_fast_outcome(
                z_out,
                track=track,
                sizing_mode=sizing_mode,
                manifest=manifest,
                settings=settings,
            )
            if z_mapped is not None:
                return z_mapped

    sys_p, usr_text = _build_audit_prompts(
        candidate=candidate,
        track=track,
        macro_brief=macro_brief,
        telemetry=telemetry,
        manifest=manifest,
    )
    vision_blocks: Optional[list[dict[str, Any]]] = (
        [{"type": "text", "text": usr_text}, {"type": "image", "data": chart_b64, "mime_type": "image/png"}]
        if chart_b64 is not None
        else None
    )

    primary_eval, primary_model = await _invoke_role_with_model(
        model_gateway,
        "stage2_per_asset_primary",
        prompt=usr_text,
        system=sys_p,
        schema=_COGNITIVE_VERDICT_SCHEMA,
        settings=settings,
        blocks=vision_blocks,
        require_vision=chart_b64 is not None,
    )
    secondary_eval: Optional[dict[str, Any]] = None
    secondary_model: Optional[str] = None
    if _has_distinct_secondary_role(settings):
        secondary_eval, secondary_model = await _invoke_role_with_model(
            model_gateway,
            "stage2_per_asset_secondary",
            prompt=usr_text,
            system=sys_p,
            schema=_COGNITIVE_VERDICT_SCHEMA,
            settings=settings,
            blocks=vision_blocks,
            require_vision=chart_b64 is not None,
        )

    bull_task = _invoke_role_with_model(
        model_gateway,
        "debate_bull",
        prompt=f"{usr_text}\nArgue BULL case for {sym}.",
        system=f"{sys_p} Present concise BULL case with risk_flags.",
        schema=_DEBATE_ROLE_SCHEMA,
        settings=settings,
        blocks=vision_blocks,
        require_vision=chart_b64 is not None,
    )
    bear_task = _invoke_role_with_model(
        model_gateway,
        "debate_bear",
        prompt=f"{usr_text}\nArgue BEAR / FALSIFICATION case for {sym}.",
        system=f"{sys_p} Present concise BEAR / falsification case.",
        schema=_DEBATE_ROLE_SCHEMA,
        settings=settings,
        blocks=vision_blocks,
        require_vision=chart_b64 is not None,
    )
    (bull_case, _), (bear_case, _) = await asyncio.gather(bull_task, bear_task)

    judge_input = (
        f"{usr_text}\n\n"
        f"PRIMARY_EVAL={json.dumps(primary_eval, default=str)}\n"
        f"SECONDARY_EVAL={json.dumps(secondary_eval, default=str)}\n"
        f"BULL={json.dumps(bull_case, default=str)}\n"
        f"BEAR={json.dumps(bear_case, default=str)}"
    )
    judge_res, judge_model = await _invoke_role_with_model(
        model_gateway,
        "debate_judge",
        prompt=judge_input,
        system=f"{sys_p} Also estimate win_probability in [0.0, 1.0] and set fatal_flaw=true if an unmitigated fatal flaw vetoes entry.",
        schema=_DEBATE_JUDGE_SCHEMA,
        settings=settings,
        blocks=vision_blocks,
        require_vision=chart_b64 is not None,
    )

    effective_res = judge_res or primary_eval or secondary_eval
    effective_model = (
        judge_model if judge_res is not None else (primary_model if primary_eval is not None else secondary_model)
    )
    if effective_res is None:
        approved = not require_cognitive_approval
        return {
            "status": "fallback_deterministic" if approved else "failed_closed_no_llm",
            "track": track,
            "approved": approved,
            "sizing_multiplier": outage_mult if approved else 0.0,
            "shadow_visual_conviction_multiplier": 1.0,
            "visual_conviction_sizing_mode": sizing_mode,
            "chart_manifest": manifest,
            "decision_model": effective_model,
            "decision_task_role": f"{track}_outage",
            "decision_probs": {},
        }

    raw_verdict = str(effective_res.get("verdict") or "APPROVE").strip().upper()
    fatal_flaw = effective_res.get("fatal_flaw") is True
    verdict = "VETO" if (raw_verdict == "VETO" or fatal_flaw) else raw_verdict
    approved = verdict != "VETO"
    conf = _clamp_confidence(effective_res.get("confidence"), default=0.70)
    raw_wp = safe_finite_float(effective_res.get("win_probability"))
    win_prob = raw_wp if (raw_wp is not None and 0.0 <= raw_wp <= 1.0) else None
    tier = str(effective_res.get("conviction_tier") or "STANDARD")
    shadow_mult = _compute_conviction_multiplier(
        tier, conf, approved=approved, win_probability=win_prob, strategy_id=strat
    )
    eff_mult = shadow_mult if (approved and sizing_mode == "soft_sizing") else (1.0 if approved else 0.0)
    flags = list(effective_res.get("poison_or_defect_flags") or [])
    fatal_reason = str(effective_res.get("fatal_flaw_reason") or "").strip()
    if fatal_flaw and "fatal_flaw" not in flags:
        flags.append(f"fatal_flaw:{fatal_reason}" if fatal_reason else "fatal_flaw")

    from monika.application.services.agent_room_service import AgentRoomService

    await AgentRoomService.emit_domain_report_safe(
        group_id="judge",
        agent_role="debate_judge",
        title=f"Cognitive Audit {sym} ({verdict})",
        summary=f"strategy={strat or 'edge'} track={track} verdict={verdict} conf={conf:.2f} mult={eff_mult:.2f}",
        payload={"verdict": verdict, "confidence": conf, "approved": approved, "strategy_id": strat},
        status="completed",
        symbol=sym,
    )

    return {
        "status": "audited",
        "track": track,
        "approved": approved,
        "verdict": verdict,
        "confidence": conf,
        "win_probability": win_prob,
        "fatal_flaw": fatal_flaw,
        "fatal_flaw_reason": fatal_reason,
        "conviction_tier": tier,
        "poison_or_defect_flags": flags,
        "rationale": str(effective_res.get("rationale") or ""),
        "sizing_multiplier": eff_mult,
        "shadow_visual_conviction_multiplier": shadow_mult,
        "visual_conviction_sizing_mode": sizing_mode,
        "chart_manifest": manifest,
        "roles_invoked": {
            "primary": primary_eval is not None,
            "secondary": secondary_eval is not None,
            "debate_bull": bull_case is not None,
            "debate_bear": bear_case is not None,
            "debate_judge": judge_res is not None,
        },
        "decision_model": effective_model,
        "decision_task_role": f"{track}_system2_debate",
        "decision_probs": {"approved_confidence": round(win_prob if win_prob is not None else conf, 4)},
    }


__all__ = ["STRATEGY_BASE_WR", "audit_edge_candidate", "resolve_cognitive_track"]
