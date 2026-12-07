# ==============================================================================
# File: application/agent/harness/_task_completion_verifier.py
# ==============================================================================

"""ThinkingTimeoutGuidance live hook & deterministic post-action completion verifier."""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, Optional

from monika.application.agent.harness.turn_failure_diagnostics import ThinkingTimeoutGuidance

logger = logging.getLogger("TradingAgent.AgentHarness.TaskCompletionVerifier")

_VERIFIABLE_STATE_TOOLS: frozenset[str] = frozenset(
    {
        "bind_skill_to_agents",
        "skill_manage",
        "create_skill",
        "manage_custom_indicator",
        "update_config_parameter",
        "switch_agent_model",
        "register_ai_model",
        "remove_ai_model",
        "manage_ai_provider",
        "sync_provider_models",
    }
)


def enrich_step_error_with_thinking_guidance(
    harness: Any,
    exc: Exception,
    *,
    elapsed_seconds: float,
) -> Exception:
    """Attach ThinkingTimeoutGuidance diagnostics to idle-disconnect/timeout LLM exceptions."""
    client = getattr(harness, "llm_client", None)
    raw_model = getattr(client, "model_name", None) or getattr(client, "model", None)
    model_name = str(raw_model) if isinstance(raw_model, str) and raw_model.strip() else None
    is_think, guidance = ThinkingTimeoutGuidance.detect(
        str(exc),
        model_name=model_name,
        elapsed_seconds=elapsed_seconds,
    )
    if not is_think or not guidance:
        return exc

    ctx_note = ThinkingTimeoutGuidance.format_turn_timeout_context(
        model_name=model_name or "reasoning-model",
        elapsed_seconds=elapsed_seconds,
        timeout_budget_seconds=float(getattr(harness, "per_turn_timeout_seconds", elapsed_seconds) or elapsed_seconds),
    )
    logger.warning("%s %s", ctx_note, guidance)
    return TimeoutError(f"{exc} | {guidance}")


def _outcome_signals_unverified_failure(content: str, is_error: bool) -> Optional[str]:
    if is_error:
        return content[:300]
    raw = str(content or "").strip()
    if not raw.startswith("{"):
        return None
    try:
        obj = json.loads(raw)
    except ValueError, TypeError:
        return None
    if obj.get("ok") is False:
        return str(obj.get("error") or obj.get("reason") or "ok=False returned")
    status_low = str(obj.get("status") or "").strip().lower()
    if status_low in {"error", "rejected", "validation_failed", "failed", "feasibility_stop"}:
        return str(obj.get("error") or obj.get("reason") or f"status={status_low}")
    return None


def record_turn_outcome_effect(
    turn_state: Any,
    tool_name: str,
    outcome_content: str,
    is_error: bool,
) -> None:
    """Track unresolved state-mutation failures across turns inside StopGateContext."""
    clean = (tool_name or "").strip().lower()
    if clean not in _VERIFIABLE_STATE_TOOLS and not clean.startswith("ui_"):
        return
    ctx = getattr(turn_state, "stop_gate_context", None)
    if ctx is None:
        return
    pending: Dict[str, str] = getattr(ctx, "_unverified_effect_failures", None) or {}
    setattr(ctx, "_unverified_effect_failures", pending)

    fail_reason = _outcome_signals_unverified_failure(outcome_content, is_error)
    if fail_reason is not None:
        pending[clean] = fail_reason
    else:
        pending.pop(clean, None)


def verify_turn_completion_effects(turn_state: Any, final_text: str) -> Optional[str]:
    """Block premature completion claims when state-mutating tools failed without verified recovery."""
    if not (final_text or "").strip():
        return None
    ctx = getattr(turn_state, "stop_gate_context", None) or turn_state
    if ctx is None:
        return None
    pending: Dict[str, str] = getattr(ctx, "_unverified_effect_failures", None) or {}
    if not pending:
        return None

    details = "; ".join(f"{name}: {err[:120]}" for name, err in sorted(pending.items()))
    return (
        "[POST-ACTION VERIFICATION GATE]: State-changing action(s) reported unverified failure(s) without "
        f"subsequent confirmed success ({details}). Verify/fix the failing operation or state the blocker explicitly."
    )


__all__ = [
    "enrich_step_error_with_thinking_guidance",
    "record_turn_outcome_effect",
    "verify_turn_completion_effects",
]
