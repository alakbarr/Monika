"""Lightweight runtime MAST telemetry, mid-batch steering, and snapshot hooks for AgentHarness."""

from __future__ import annotations

import asyncio
from dataclasses import replace
import json
import logging
import os
from typing import Any, Dict, List, Optional

from monika.core.security.tool_classification import unwrap_deferred_tool_call

logger = logging.getLogger("Monika.Application.Agent.MastRuntimeHooks")


def record_mast_event(
    mode_name: str,
    source: str,
    detail: str,
    *,
    prevented: bool = True,
    metadata: Optional[Dict[str, Any]] = None,
) -> None:
    """Safely record a runtime MAST telemetry failure/prevention event without interrupting execution."""
    try:
        from monika.application.evals.mast_telemetry import MastFailureMode, get_mast_telemetry_collector

        mode = MastFailureMode[mode_name] if isinstance(mode_name, str) else mode_name
        get_mast_telemetry_collector().record(
            mode,
            source=source,
            detail=str(detail)[:300],
            prevented=prevented,
            metadata=dict(metadata) if metadata else None,
        )
    except Exception as exc:
        logger.debug("MAST hook telemetry recording skipped: %s", exc)


def has_pending_steering(harness: Any, steering_queue: Any = None) -> bool:
    """Return True when harness or external steering queue holds unread mid-batch steering messages."""
    if bool(getattr(harness, "_steering_queue", None)):
        return True
    if steering_queue is None:
        return False
    if hasattr(steering_queue, "steering_queue"):
        return bool(getattr(steering_queue, "steering_queue"))
    if hasattr(steering_queue, "empty"):
        return not bool(steering_queue.empty())
    return bool(steering_queue)


async def maybe_capture_interactive_workspace_snapshot(
    tool_name: str,
    tool_args: Dict[str, Any],
    merged_guard_ctx: Optional[Dict[str, Any]],
    turn_state: Any = None,
) -> Optional[str]:
    """Non-fatally capture a shadow WorkspaceSnapshot before the first interactive file mutation of a turn."""
    if not isinstance(merged_guard_ctx, dict) or merged_guard_ctx.get("interactive_chat") is not True:
        return None
    from monika.application.agent.harness.turn_tool_guards import MUTATION_FILE_TOOLS, _extract_mutation_target_paths

    eff_name, eff_args = unwrap_deferred_tool_call(tool_name, tool_args)
    if eff_name not in MUTATION_FILE_TOOLS:
        return None
    meta = getattr(turn_state, "metadata", None)
    if isinstance(meta, dict) and meta.get("_interactive_snapshot_id"):
        return str(meta["_interactive_snapshot_id"])

    def _resolve_ws_dir_sync(raw_cwd: Any) -> Optional[str]:
        cwd = raw_cwd
        if not cwd:
            paths, _ = _extract_mutation_target_paths(eff_name, eff_args)
            cwd = os.path.dirname(os.path.abspath(paths[0])) if paths else None
        if not cwd or not os.path.isdir(str(cwd)):
            return None
        return str(cwd)

    ws_cwd = await asyncio.to_thread(_resolve_ws_dir_sync, merged_guard_ctx.get("workspace_cwd"))
    if not ws_cwd:
        return None
    try:
        from monika.core.primitives.workspace_snapshot import WorkspaceSnapshot

        turn_id = str(getattr(turn_state, "turn_id", "") or "turn")
        snap = WorkspaceSnapshot(str(ws_cwd), snapshot_dir=merged_guard_ctx.get("snapshot_dir"))
        sid = await snap.capture_snapshot_async(f"interactive-pre-edit:{turn_id}:{eff_name}")
        if sid and isinstance(meta, dict):
            meta["_interactive_snapshot_id"] = sid
        return sid
    except Exception as exc:
        logger.debug("[InteractiveSnapshot] Non-fatal snapshot capture skipped for %s: %s", eff_name, exc)
        return None


async def emit_turn_pre_execute_event(ctx: Any, tool_calls: list[dict[str, Any]]) -> None:
    """Emit non-fatal agent.turn.pre_execute event before dispatching a tool batch."""
    if ctx.session is None:
        return
    try:
        from monika.application.bootstrap import resolve_port
        from monika.domain.ports.agent_runtime_store_port import AgentRuntimeStorePort

        await resolve_port("agent_runtime_store", AgentRuntimeStorePort).emit_trading_event(
            tx=ctx.session,
            event_type="agent.turn.pre_execute",
            payload={"turn_index": ctx.turns, "tool_calls": tool_calls},
            correlation_id=ctx.cycle_id or "system",
        )
    except Exception as emit_err:
        logger.warning(f"[UnifiedAgentLoop] pre_execute event emit failed: {emit_err}")


async def evaluate_pre_tool_hook_block(
    hook_block: Dict[str, Any],
    *,
    call_id: str,
    tool_name: str,
    args_dict: Dict[str, Any],
    session_id: str,
    domain_profile: str,
    approval_cb: Any,
) -> Any:
    """Resolve a PRE_TOOL_CALL hook block: escalate `require_approval` via SafetyFortress or return error outcome."""
    from monika.application.agent.harness.tool_safety_policy import ToolSafetyPolicy
    from monika.application.agent.harness.tool_scheduler import ToolCallOutcome

    if hook_block.get("require_approval"):
        return await ToolSafetyPolicy.evaluate_gate(
            call_id=call_id,
            tool_name=tool_name,
            arguments=args_dict,
            session_id=session_id,
            domain_profile=domain_profile,
            require_approval=True,
            approval_callback=approval_cb,
            override_action_type="pre_tool_call_hook",
            override_action_desc=str(hook_block.get("error") or f"Hook confirmation for {tool_name}"),
        )
    return ToolCallOutcome(
        call_id=call_id,
        name=tool_name,
        content=json.dumps(hook_block),
        is_error=True,
        error_code=str(hook_block.get("code") or "PRE_TOOL_CALL_ABORT"),
    )


def apply_hook_context_notes(outcome: Any, tool_name: str, notes: List[str]) -> Any:
    """Attach PRE_TOOL_CALL additional_context notes onto ToolCallOutcome.additional_contexts."""
    clean = [str(n).strip() for n in notes if n and str(n).strip()]
    if not clean:
        return outcome
    ctx_msg = {"role": "user", "content": f"[Hook context for {tool_name}]: " + " | ".join(clean)}
    existing = list(getattr(outcome, "additional_contexts", None) or ())
    return replace(outcome, additional_contexts=[*existing, ctx_msg])


def attach_outcome_hint_and_card(
    harness: Any,
    outcome: Any,
    tool_name: str,
    args_dict: Dict[str, Any],
    *,
    attach_hint: bool = False,
    notes: Optional[List[str]] = None,
) -> Any:
    """Attach transient-error hint (optional), presentation card, and hook context notes to an outcome."""
    if attach_hint:
        rec_trans = getattr(getattr(harness, "guardrail_controller", None), "record_transient_error", None)
        if callable(rec_trans):
            raw_tr = rec_trans(tool_name, args_dict)
            hint = raw_tr[1] if isinstance(raw_tr, tuple) and len(raw_tr) == 2 else None
            if hint and isinstance(hint, str) and hint not in outcome.content:
                outcome = replace(outcome, content=f"{hint}\n{outcome.content}")
    if getattr(outcome, "presentation_card", None) is None:
        try:
            from monika.application.analysis.tools.tool_presentation import (
                build_presentation_card,
                wrap_presentation_card,
            )

            card = build_presentation_card(tool_name, args_dict, outcome.content)
            if card is not None:
                outcome = replace(outcome, presentation_card=wrap_presentation_card(card))
        except Exception as exc:
            logger.debug("Tool presentation card build skipped for %s: %s", tool_name, exc)
    return apply_hook_context_notes(outcome, tool_name, notes or [])
