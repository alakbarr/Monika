# ==============================================================================
# File: application/analysis/council/cognitive_strategy_auditor.py
# ==============================================================================

"""Role-Calibrated Inline Cognitive & Multi-TF Visual Auditor for S1-S5 Alpha Sleeves.

Strict invariants:
- ZERO hardcoded model names: resolves EVERY role exclusively through
  ``ModelProviderGatewayPort.resolve_client_with_fallback(task_role, settings=settings)``.
- Two-Track Routing:
  * Track 1 (`connors_rsi2_equity`, `index_ibs_pullback`, `equity_intraday_gap_fade`):
    text-only corporate poison, `EQ_EARN`, Stage 1 Global Macro Brief & numerical telemetry.
    Never renders dip-panic charts that falsely veto statistical mean-reversion winners.
  * Track 2 (`metals_donchian_trend`, `crypto_donchian_h4`):
    multimodal 4-panel (D1 + H4 + H1 + M15) chart verification + physics-grounded prompt.
- Honors ``ZomaVisualAuditorConfig.visual_conviction_sizing_mode``:
  ``"shadow_telemetry"`` (default) logs calibrated multiplier cleanly without altering risk sizing;
  ``"soft_sizing"`` bounds conviction sizing multiplier strictly within ``[0.75, 1.20]``
  without weakening Stop Loss or R:R >= 1.50 invariants.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from datetime import datetime
import json
import logging
from typing import Any, Literal, Optional

import pandas as pd

from monika.application.analysis.validators.multi_tf_chart_renderer import render_multi_tf_chart_png
from monika.core.config.role_profiles import resolve_canonical_task_role
from monika.domain.ports.model_provider_port import ModelProviderGatewayPort

logger = logging.getLogger("TradingAgent.CognitiveStrategyAuditor")

_TRACK1_MEAN_REVERSION_STRATEGIES: frozenset[str] = frozenset(
    {
        "connors_rsi2_equity",
        "index_ibs_pullback",
        "equity_intraday_gap_fade",
    }
)
_TRACK2_BREAKOUT_STRATEGIES: frozenset[str] = frozenset(
    {
        "metals_donchian_trend",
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
    canonical = resolve_canonical_task_role(task_role, warn=False)
    try:
        client = model_gateway.resolve_client_with_fallback(canonical, settings=dict(settings) if settings else None)
    except Exception as exc:
        logger.debug(f"[CognitiveAuditor] No client for role '{canonical}': {exc}")
        return None
    if client is None:
        return None
    if require_vision and not getattr(client, "supports_vision", True):
        logger.debug(
            f"[CognitiveAuditor] Client for '{canonical}' lacks vision capability; skipping multimodal payload."
        )
        return None
    try:
        async with asyncio.timeout(timeout_secs):
            if blocks is not None and hasattr(client, "classify_json"):
                res = await client.classify_json(prompt=prompt, system_prompt=system, schema=schema, state=blocks)
                return res if isinstance(res, dict) else None
            if hasattr(client, "generate_json"):
                res = await client.generate_json(prompt=prompt, system=system, schema=schema)
                return res if isinstance(res, dict) else None
            return None
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning(f"[CognitiveAuditor] Role '{canonical}' call failed ({type(exc).__name__}): {exc}")
        return None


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


def _compute_conviction_multiplier(tier: str, confidence: float, approved: bool) -> float:
    if not approved:
        return 0.0
    upper_tier = tier.strip().upper()
    if upper_tier == "HIGH" and confidence >= 0.78:
        return 1.15
    if upper_tier == "CAUTIOUS" or confidence < 0.55:
        return 0.80
    return 1.0


async def audit_edge_candidate(
    candidate: Mapping[str, Any],
    *,
    settings: Optional[Mapping[str, Any]] = None,
    model_gateway: Optional[ModelProviderGatewayPort] = None,
    macro_brief: Optional[Mapping[str, Any]] = None,
    bars_by_tf: Optional[Mapping[str, Sequence[Mapping[str, Any]] | pd.DataFrame]] = None,
    telemetry: Optional[Mapping[str, Any]] = None,
    as_of: Optional[datetime] = None,
    require_cognitive_approval: bool = False,
) -> dict[str, Any]:
    """Run full-role cognitive audit (Track 1 text or Track 2 Multi-TF visual) on an S1-S5 candidate."""
    strat = str(candidate.get("strategy_id") or "")
    sym = str(candidate.get("symbol") or "UNKNOWN")
    track = resolve_cognitive_track(strat)
    sizing_mode = _resolve_sizing_mode(settings)

    chart_b64: Optional[str] = None
    manifest: dict[str, Any] = {}
    if track == "track2_multimodal" and isinstance(bars_by_tf, Mapping) and bars_by_tf:
        chart_b64, manifest = render_multi_tf_chart_png(
            sym,
            bars_by_tf=bars_by_tf,
            direction=str(candidate.get("direction") or ""),
            entry_price=candidate.get("entry_price"),
            stop_loss=candidate.get("stop_loss"),
            take_profit=candidate.get("take_profit"),
            blocking_sr_level=candidate.get("blocking_sr_level"),
            as_of=as_of,
            telemetry_summary=telemetry,
        )

    if model_gateway is None:
        approved = not require_cognitive_approval
        return {
            "status": "skipped_no_gateway",
            "track": track,
            "approved": approved,
            "sizing_multiplier": 1.0 if approved else 0.0,
            "shadow_visual_conviction_multiplier": 1.0,
            "visual_conviction_sizing_mode": sizing_mode,
            "chart_manifest": manifest,
        }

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

    primary_eval = await _invoke_role_safe(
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
    if _has_distinct_secondary_role(settings):
        secondary_eval = await _invoke_role_safe(
            model_gateway,
            "stage2_per_asset_secondary",
            prompt=usr_text,
            system=sys_p,
            schema=_COGNITIVE_VERDICT_SCHEMA,
            settings=settings,
        )

    bull_task = _invoke_role_safe(
        model_gateway,
        "debate_bull",
        prompt=f"{usr_text}\nArgue BULL case for {sym}.",
        system=f"{sys_p} Present concise BULL case with risk_flags.",
        schema=_DEBATE_ROLE_SCHEMA,
        settings=settings,
    )
    bear_task = _invoke_role_safe(
        model_gateway,
        "debate_bear",
        prompt=f"{usr_text}\nArgue BEAR / FALSIFICATION case for {sym}.",
        system=f"{sys_p} Present concise BEAR / falsification case.",
        schema=_DEBATE_ROLE_SCHEMA,
        settings=settings,
    )
    bull_case, bear_case = await asyncio.gather(bull_task, bear_task)

    judge_input = (
        f"{usr_text}\n\n"
        f"PRIMARY_EVAL={json.dumps(primary_eval, default=str)}\n"
        f"SECONDARY_EVAL={json.dumps(secondary_eval, default=str)}\n"
        f"BULL={json.dumps(bull_case, default=str)}\n"
        f"BEAR={json.dumps(bear_case, default=str)}"
    )
    judge_res = await _invoke_role_safe(
        model_gateway,
        "debate_judge",
        prompt=judge_input,
        system=sys_p,
        schema=_COGNITIVE_VERDICT_SCHEMA,
        settings=settings,
    )

    effective_res = judge_res or primary_eval or secondary_eval
    if effective_res is None:
        approved = not require_cognitive_approval
        return {
            "status": "fallback_deterministic" if approved else "failed_closed_no_llm",
            "track": track,
            "approved": approved,
            "sizing_multiplier": 1.0 if approved else 0.0,
            "shadow_visual_conviction_multiplier": 1.0,
            "visual_conviction_sizing_mode": sizing_mode,
            "chart_manifest": manifest,
        }

    verdict = str(effective_res.get("verdict") or "APPROVE").strip().upper()
    approved = verdict != "VETO"
    conf = float(effective_res.get("confidence") or 0.70)
    tier = str(effective_res.get("conviction_tier") or "STANDARD")
    shadow_mult = _compute_conviction_multiplier(tier, conf, approved=approved)
    eff_mult = shadow_mult if (approved and sizing_mode == "soft_sizing") else (1.0 if approved else 0.0)

    return {
        "status": "audited",
        "track": track,
        "approved": approved,
        "verdict": verdict,
        "confidence": conf,
        "conviction_tier": tier,
        "poison_or_defect_flags": list(effective_res.get("poison_or_defect_flags") or []),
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
    }


__all__ = ["audit_edge_candidate", "resolve_cognitive_track"]
