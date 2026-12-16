"""Safety-net spill persistence and Post-Compaction State Restoration helpers."""

from __future__ import annotations

import hashlib
import inspect
import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

from monika.core.security.log_redactor import redact_sensitive_text

logger = logging.getLogger("Monika.Application.Agent.CompactionStateRestoration")


def save_spill_safety_net(session_id: str, tool_name: str, content: str) -> str:
    """Persist oversized unspilled tool output via SandboxAndStoragePort before pruning."""
    try:
        from monika.application.bootstrap import resolve_port
        from monika.domain.ports.sandbox_storage_port import SandboxAndStoragePort

        rec = resolve_port("sandbox_storage_port", SandboxAndStoragePort).save_spill_text(
            session_id or "harness",
            tool_name or "tool",
            content,
        )
        if rec and getattr(rec, "path", None):
            return str(rec.path)
    except Exception as port_err:
        logger.debug("[CompactionRestoration] SandboxAndStoragePort unavailable for spill: %s", port_err)

    try:
        from monika.core.paths import get_data_dir

        spill_dir = get_data_dir() / "tool_spill"
        spill_dir.mkdir(parents=True, exist_ok=True)
        redacted = redact_sensitive_text(content)
        digest = hashlib.sha256(redacted.encode("utf-8")).hexdigest()[:12]
        safe_tool = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in (tool_name or "tool"))
        target = spill_dir / f"{safe_tool}_{digest}.txt"
        if not target.exists():
            target.write_text(redacted, encoding="utf-8")
        return str(target)
    except Exception as disk_err:
        logger.debug("[CompactionRestoration] Fallback disk spill failed: %s", disk_err)
    return ""


def _collect_todo_lines(harness: Any) -> List[str]:
    todo_state = getattr(harness, "todo_state", None)
    if todo_state is None:
        return []
    raw_items = getattr(todo_state, "items", None)
    if isinstance(raw_items, list) and raw_items:
        lines: List[str] = []
        for item in raw_items[:12]:
            status = getattr(item, "status", None) or (item.get("status") if isinstance(item, dict) else "pending")
            label = (
                getattr(item, "content", None)
                or getattr(item, "title", None)
                or (item.get("content") if isinstance(item, dict) else str(item))
            )
            if isinstance(label, str) and label.strip():
                lines.append(f"- [{status}] {label.strip()[:160]}")
        return lines
    render_fn = getattr(todo_state, "render_summary", None)
    if callable(render_fn):
        rendered = render_fn()
        if isinstance(rendered, str) and rendered.strip():
            return [rendered.strip()[:600]]
    return []


def _collect_recent_files(harness: Any, guard_context: Mapping[str, Any]) -> List[str]:
    gate = getattr(harness, "fs_observation_gate", None)
    if gate is None:
        return []
    sessions = getattr(gate, "_sessions", None)
    if not isinstance(sessions, dict) or not sessions:
        return []
    sid = str(guard_context.get("session_id") or "")
    target_map = sessions.get(sid) if sid and sid in sessions else next(reversed(list(sessions.values())))
    if not isinstance(target_map, dict) or not target_map:
        return []
    recent = list(reversed(list(target_map.keys())))[:5]
    return [str(p) for p in recent if isinstance(p, str) and p]


def build_post_compaction_restoration_message(
    harness: Any,
    guard_context: Optional[Mapping[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Build structured `<post_compaction_state_restoration>` block when live execution state exists."""
    ctx_map: Mapping[str, Any] = guard_context if isinstance(guard_context, Mapping) else {}
    sections: List[str] = []

    todo_lines = _collect_todo_lines(harness)
    if todo_lines:
        sections.append("<active_todo_state>\n" + "\n".join(todo_lines) + "\n</active_todo_state>")

    recent_files = _collect_recent_files(harness, ctx_map)
    if recent_files:
        sections.append(
            "<recent_observed_files>\n" + "\n".join(f"- {p}" for p in recent_files) + "\n</recent_observed_files>"
        )

    from monika.core.security.tool_classification import is_in_plan_mode

    in_plan = bool(is_in_plan_mode(ctx_map))
    contract = ctx_map.get("mission_contract") or ctx_map.get("contract_items")
    if in_plan or contract:
        plan_lines = [f"- plan_mode_active: {in_plan}"]
        if contract:
            plan_lines.append(f"- mission_contract: {str(contract)[:500]}")
        sections.append("<plan_and_mission_state>\n" + "\n".join(plan_lines) + "\n</plan_and_mission_state>")

    ws_raw = ctx_map.get("workspace_cwd")
    if not ws_raw:
        from monika.application.analysis.tools.session_scope import get_active_workspace_cwd

        ws_raw = get_active_workspace_cwd(ctx_map)
    if isinstance(ws_raw, str) and ws_raw.strip():
        agents_md = Path(ws_raw.strip()) / "AGENTS.md"
        if agents_md.is_file():
            sections.append(f"<workspace_instructions_pointer>\n{agents_md}\n</workspace_instructions_pointer>")

    if not sections:
        return None

    body = "<post_compaction_state_restoration>\n" + "\n".join(sections) + "\n</post_compaction_state_restoration>"
    return {"role": "user", "content": body}


def resolve_ssot_compaction_engine(settings: Any = None, domain_profile: Optional[str] = None) -> Any:
    """Resolve canonical ContextCompactionEngine through AgentRuntimeOpsPort."""
    from monika.application.bootstrap import resolve_port
    from monika.domain.ports.agent_runtime_ops_port import AgentRuntimeOpsPort

    cfg = settings if isinstance(settings, dict) else {}
    return resolve_port("agent_runtime_ops_port", AgentRuntimeOpsPort).create_context_compaction_engine(
        settings=cfg,
        domain_profile=domain_profile or "trading",
    )


async def proactively_compact_surface(
    harness: Any,
    ctx: Any,
    system_prompt: Any = "",
) -> List[Dict[str, Any]]:
    """Proactively compact SessionSurface before overflow, emit telemetry, and restore working state."""
    current_messages = ctx.active_surface.derive_messages(include_system=False)
    compactor = getattr(harness, "compactor", None)
    if compactor is None or not current_messages:
        return current_messages
    try:
        raw_h_cw = getattr(harness, "context_window", 0) or getattr(harness, "model_context_window", 0)
        ctx_win = (
            int(raw_h_cw)
            if isinstance(raw_h_cw, (int, float)) and not isinstance(raw_h_cw, bool) and raw_h_cw > 0
            else 0
        )
        if ctx_win <= 0:
            client = getattr(harness, "llm_client", None)
            raw_c_cw = getattr(client, "context_window", 0)
            ctx_win = (
                int(raw_c_cw)
                if isinstance(raw_c_cw, (int, float)) and not isinstance(raw_c_cw, bool) and raw_c_cw > 0
                else 0
            )
        if ctx_win <= 0:
            from monika.domain.ports.runtime_ports import get_model_capabilities

            client = getattr(harness, "llm_client", None)
            m_id = str(getattr(client, "model_name", None) or getattr(client, "model", None) or "")
            ctx_win = int(getattr(get_model_capabilities(m_id), "context_window", 128000) or 128000)

        est_chars = len(str(system_prompt or "")) + (
            len(json.dumps(ctx.active_tools, default=str)) if getattr(ctx, "active_tools", None) else 0
        )
        for m in current_messages:
            est_chars += len(str(m.get("content", "")))
            if m.get("tool_calls"):
                est_chars += len(json.dumps(m["tool_calls"], default=str))
        est_tokens = max(len(current_messages), est_chars // 4)
        compact_trigger_tokens = min(int(ctx_win * 0.50), 28000)
        calc_fn = getattr(compactor, "calculate_history_tokens", None)
        raw_probe = calc_fn(current_messages) if callable(calc_fn) else None
        trigger_probe_tokens = (
            int(raw_probe) if isinstance(raw_probe, (int, float)) and not isinstance(raw_probe, bool) else est_tokens
        )
        if trigger_probe_tokens < compact_trigger_tokens:
            return current_messages

        domain_profile = getattr(harness, "domain_profile", None)
        active_client = getattr(harness, "llm_client", None)
        from monika.application.plugins.engine.hooks import PluginHook
        from monika.application.plugins.project_hooks_loader import emit_lifecycle_hook_safe

        await emit_lifecycle_hook_safe(
            PluginHook.PRE_COMPACT,
            session_id=str(getattr(ctx.active_surface, "session_id", None) or "harness"),
            message_count=len(current_messages),
            estimated_tokens=est_tokens,
            context_window=ctx_win,
        )
        if hasattr(compactor, "check_and_compact_async"):
            async_fn = compactor.check_and_compact_async
            compact_kw: Dict[str, Any] = {
                "context_window": ctx_win,
                "system_prompt": system_prompt,
                "tools": ctx.active_tools,
                "settings": getattr(harness, "settings", None),
                "domain_profile": domain_profile,
            }
            try:
                sig_params = inspect.signature(async_fn).parameters
                if "active_client" in sig_params or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in sig_params.values()
                ):
                    compact_kw["active_client"] = active_client
            except ValueError, TypeError:
                compact_kw["active_client"] = active_client
            compacted = await async_fn(current_messages, **compact_kw)
        elif hasattr(compactor, "check_and_compact"):
            compacted = compactor.check_and_compact(
                current_messages,
                context_window=ctx_win,
                domain_profile=domain_profile,
            )
        else:
            return current_messages

        used_emergency = False
        if (not isinstance(compacted, list) or compacted is current_messages) and hasattr(
            compactor, "emergency_compact"
        ):
            compacted = compactor.emergency_compact(
                current_messages,
                context_window=ctx_win,
                domain_profile=domain_profile,
            )
            used_emergency = isinstance(compacted, list) and compacted is not current_messages

        if (
            isinstance(compacted, list)
            and compacted is not current_messages
            and len(compacted) <= len(current_messages)
        ):
            from monika.application.agent.harness._mast_runtime_hooks import record_mast_event
            from monika.application.agent.harness.message_repair import repair_message_history

            repaired = [
                m
                for m in repair_message_history(compacted)
                if "<post_compaction_state_restoration>" not in str(m.get("content", ""))
            ]
            ctx.active_surface.replace_non_system_messages(repaired, event_type="compaction/summary")
            tier = str(getattr(compactor, "last_compaction_mode", "") or ("emergency" if used_emergency else "compact"))
            record_mast_event(
                "FM_1_4",
                source="ContextCompactionEngine",
                detail=f"Compacted history ({len(current_messages)} -> {len(repaired)} msgs via {tier})",
                prevented=(not used_emergency and tier != "emergency"),
                metadata={"tier": tier, "before_count": len(current_messages), "after_count": len(repaired)},
            )
            await emit_lifecycle_hook_safe(
                PluginHook.POST_COMPACT,
                session_id=str(getattr(ctx.active_surface, "session_id", None) or "harness"),
                before_count=len(current_messages),
                after_count=len(repaired),
            )
            restoration = build_post_compaction_restoration_message(harness, getattr(harness, "guard_context", None))
            if restoration is not None:
                ctx.active_surface.append_event(
                    event_type="user/message",
                    message=restoration,
                    surface_op="append",
                )
            try:
                from monika.application.bootstrap import resolve_port
                from monika.domain.ports.agent_runtime_ops_port import AgentRuntimeOpsPort

                caller_id = str(getattr(ctx.active_surface, "session_id", None) or "harness")
                resolve_port("agent_runtime_ops_port", AgentRuntimeOpsPort).note_cache_compaction(caller_id)
            except Exception as port_err:
                logger.debug("[CompactionRestoration] Cache compaction telemetry skipped: %s", port_err)
            return ctx.active_surface.derive_messages(include_system=False)
    except Exception as exc:
        logger.debug("[CompactionRestoration] Proactive compaction check skipped: %s", exc)
    return current_messages


__all__ = [
    "build_post_compaction_restoration_message",
    "proactively_compact_surface",
    "resolve_ssot_compaction_engine",
    "save_spill_safety_net",
]
