"""Lightweight runtime MAST telemetry, mid-batch steering, and snapshot hooks for AgentHarness."""

from __future__ import annotations

import logging
import os
from typing import Any, Dict, Optional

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
    except Exception:
        logging.getLogger("monika.suppressed").debug("suppressed")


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
    ws_cwd = merged_guard_ctx.get("workspace_cwd")
    if not ws_cwd:
        paths, _ = _extract_mutation_target_paths(eff_name, eff_args)
        ws_cwd = os.path.dirname(os.path.abspath(paths[0])) if paths else None
    if not ws_cwd or not os.path.isdir(str(ws_cwd)):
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
