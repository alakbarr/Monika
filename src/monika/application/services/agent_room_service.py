# ==============================================================================
# File: application/services/agent_room_service.py
# ==============================================================================

"""
Hierarchical Sub-Agent Rooms Service (Orchestration + 7 Domain Groups).

Coordinates:
- Live hierarchy snapshots enriched with configured LLM models & interrupt state
- Auto-report hooks emitted by scheduled Lead Agent pipelines
- Isolated interactive room chat turns enforcing strict hierarchy & FAST-REFLEX rules
- Cooperative interrupt dispatch honoring the critical broker execution lock
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import logging
from typing import Any, Awaitable, Callable, Dict, List, Optional, Protocol, runtime_checkable

from monika.application.bootstrap import resolve_port
from monika.application.services.agent_interrupt_registry import (
    get_agent_interrupt_registry,
)
from monika.application.services.agent_memory_service import AgentMemoryService
from monika.domain.agents.hierarchy import (
    MONIKA_AGENT_ID,
    get_group_spec,
    is_fast_reflex_role,
    list_agent_groups,
    validate_room_chat,
)
from monika.domain.ports.agent_chat_runtime_port import AgentChatRuntimePort
from monika.domain.ports.agent_workspace_ports import AgentRoomStorePort

logger = logging.getLogger("TradingAgent.Services.AgentRoom")

BroadcastFn = Callable[[str, Dict[str, Any]], Awaitable[None]]


@runtime_checkable
class _GenerateResponseClient(Protocol):
    async def generate_response(self, *, system_prompt: str, user_message: str) -> object: ...


@runtime_checkable
class _GeneratePromptClient(Protocol):
    async def generate(self, *, prompt: str) -> object: ...


def _room_store() -> AgentRoomStorePort:
    return resolve_port("agent_room_store", AgentRoomStorePort)


def _chat_runtime() -> AgentChatRuntimePort:
    return resolve_port("agent_chat_runtime_port", AgentChatRuntimePort)


def _extract_role_model_meta(role: str, task_roles: Dict[str, Any], catalog: Dict[str, Any]) -> Dict[str, Any]:
    effective_role = "chat_medium" if role == MONIKA_AGENT_ID else role
    cfg = task_roles.get(effective_role)
    role_cfg = cfg if isinstance(cfg, dict) else {}
    primary = str(role_cfg.get("primary") or "")
    cat_entry = catalog.get(primary) if isinstance(catalog, dict) else None
    provider = role_cfg.get("provider")
    if isinstance(provider, dict):
        provider = provider.get("primary")
    if not provider and isinstance(cat_entry, dict):
        provider = cat_entry.get("provider")
    if not provider and primary:
        try:
            from monika.core.models.resolver import resolve_model_entry
            from monika.core.models.store import ModelCatalogStore

            _, spec = resolve_model_entry(primary, ModelCatalogStore.get_instance().get_snapshot())
            if spec is not None:
                provider = spec.provider
        except (OSError, ValueError, RuntimeError) as exc:
            logger.debug("Optional UDMC agent room role meta lookup skipped: %s", exc)
    fast_reflex = is_fast_reflex_role(role)
    ordered_fallbacks: List[str] = []
    for idx in range(1, 9):
        fb_val = str(role_cfg.get(f"fallback_{idx}") or "").strip()
        if fb_val and fb_val not in ordered_fallbacks:
            ordered_fallbacks.append(fb_val)
    raw_list_fbs = role_cfg.get("fallbacks")
    if isinstance(raw_list_fbs, list):
        for item in raw_list_fbs:
            fb_str = str(item or "").strip()
            if fb_str and fb_str not in ordered_fallbacks:
                ordered_fallbacks.append(fb_str)
    fallback_1 = ordered_fallbacks[0] if ordered_fallbacks else None
    return {
        "role": role,
        "effective_config_role": effective_role,
        "primary_model": primary or None,
        "fallback_1": fallback_1,
        "fallbacks": ordered_fallbacks,
        "provider": str(provider) if provider else None,
        "thinking": role_cfg.get("thinking"),
        "temperature": role_cfg.get("temperature"),
        "max_tokens": role_cfg.get("max_tokens"),
        "is_fast_reflex": fast_reflex,
        "chat_allowed": not fast_reflex,
    }


def _extract_llm_response_text(response: Any) -> str:
    if isinstance(response, str):
        return response.strip()
    if isinstance(response, dict):
        for key in ("content", "text", "response", "message"):
            val = response.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    content_attr = getattr(response, "content", None)
    if isinstance(content_attr, str) and content_attr.strip():
        return content_attr.strip()
    return str(response).strip()


class AgentRoomService:
    """Application service for Workspace 1 Sub-Agents hierarchy, rooms, reports, and interrupts."""

    @classmethod
    async def get_hierarchy_snapshot(
        cls,
        *,
        settings: Optional[Dict[str, Any]] = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        cfg = settings if isinstance(settings, dict) else {}
        llm_cfg = cfg.get("llm", {}) if isinstance(cfg.get("llm"), dict) else {}
        task_roles = llm_cfg.get("task_roles", {}) if isinstance(llm_cfg.get("task_roles"), dict) else {}
        catalog = llm_cfg.get("model_catalog", {}) if isinstance(llm_cfg.get("model_catalog"), dict) else {}
        if not catalog:
            try:
                from monika.core.models.store import ModelCatalogStore

                snap = ModelCatalogStore.get_instance().get_snapshot()
                catalog = {mid: {"provider": spec.provider} for mid, spec in snap.document.models.items()}
            except OSError, ValueError, RuntimeError:
                catalog = {}

        registry = get_agent_interrupt_registry()
        int_state = registry.status_snapshot()
        active_interrupts = int_state["active_interrupts"]
        running_groups = set(int_state["running_groups"])

        recent_reports = await _room_store().list_task_reports(limit=100, tx_opener=session_factory)
        reports_by_group: dict[str, list[dict[str, object]]] = {}
        for rep in recent_reports:
            reports_by_group.setdefault(str(rep["group_id"]), []).append(rep)

        groups_out: List[Dict[str, Any]] = []
        for spec in list_agent_groups():
            grp_reports = reports_by_group.get(spec.group_id, [])
            latest = grp_reports[0] if grp_reports else None
            groups_out.append(
                {
                    "group_id": spec.group_id,
                    "label": spec.label,
                    "description": spec.description,
                    "is_orchestration": spec.is_orchestration,
                    "lead": _extract_role_model_meta(spec.lead_role, task_roles, catalog),
                    "subagents": [_extract_role_model_meta(sub, task_roles, catalog) for sub in spec.subagent_roles],
                    "interrupted": spec.group_id in active_interrupts,
                    "interrupt_info": active_interrupts.get(spec.group_id),
                    "running": spec.group_id in running_groups,
                    "report_count": len(grp_reports),
                    "latest_report_at": latest.get("created_at") if latest else None,
                    "latest_report_title": latest.get("title") if latest else None,
                }
            )

        return {
            "status": "success",
            "critical_execution_locked": bool(int_state["critical_execution_locked"]),
            "critical_reason": int_state["critical_reason"],
            "groups": groups_out,
        }

    @classmethod
    async def list_group_messages(
        cls,
        *,
        group_id: str,
        limit: int = 100,
        before_id: Optional[int] = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> List[Dict[str, Any]]:
        spec = get_group_spec(group_id)
        if spec is None:
            raise KeyError(f"Unknown agent group: {group_id!r}")
        rows = await _room_store().list_group_messages(
            group_id=spec.group_id,
            limit=limit,
            before_id=before_id,
            tx_opener=session_factory,
        )
        return [dict(r) for r in rows]

    @classmethod
    async def list_group_reports(
        cls,
        *,
        group_id: str,
        limit: int = 50,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> List[Dict[str, Any]]:
        spec = get_group_spec(group_id)
        if spec is None:
            raise KeyError(f"Unknown agent group: {group_id!r}")
        rows = await _room_store().list_task_reports(
            group_id=None if spec.is_orchestration else spec.group_id,
            limit=limit,
            tx_opener=session_factory,
        )
        return [dict(r) for r in rows]

    @classmethod
    async def record_pipeline_report(
        cls,
        *,
        group_id: str,
        agent_role: str,
        title: str,
        summary: str,
        payload: Optional[Dict[str, Any]] = None,
        status: str = "completed",
        symbol: Optional[str] = None,
        cycle_id: Optional[str] = None,
        duration_ms: Optional[int] = None,
        broadcast_fn: Optional[BroadcastFn] = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        """Auto-report hook called by scheduled Lead pipelines upon task completion."""
        spec = get_group_spec(group_id)
        if spec is None:
            raise KeyError(f"Unknown agent group: {group_id!r}")

        payload_json = json.dumps(payload, default=str) if payload is not None else None
        store = _room_store()
        report = await store.create_task_report(
            group_id=spec.group_id,
            agent_role=agent_role,
            title=title[:255],
            summary=summary,
            payload_json=payload_json,
            status=status,
            symbol=symbol,
            cycle_id=cycle_id,
            duration_ms=duration_ms,
            tx_opener=session_factory,
        )
        msg = await store.append_group_message(
            group_id=spec.group_id,
            sender_role=agent_role,
            sender_type="lead" if agent_role == spec.lead_role else "subagent",
            message_type="report",
            content=f"**{title}**\n{summary}",
            metadata_json=payload_json,
            cycle_id=cycle_id,
            tx_opener=session_factory,
        )
        if broadcast_fn is not None:
            await broadcast_fn(
                "agent_room_event",
                {
                    "event": "report_created",
                    "group_id": spec.group_id,
                    "report": dict(report),
                    "message": dict(msg),
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                },
            )
        return {"report": dict(report), "message": dict(msg)}

    @classmethod
    async def send_room_chat(
        cls,
        *,
        group_id: str,
        content: str,
        target_role: Optional[str] = None,
        sender_role: str = "user",
        settings: Optional[Dict[str, Any]] = None,
        broadcast_fn: Optional[BroadcastFn] = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        """Validate strict hierarchy, persist inbound message, invoke isolated LLM turn, and persist reply."""
        spec, norm_sender, norm_target = validate_room_chat(
            group_id=group_id,
            sender_role=sender_role,
            target_role=target_role,
        )
        clean_content = content.strip()
        if not clean_content:
            raise ValueError("Message content cannot be empty.")

        sender_type = (
            "user"
            if norm_sender == "user"
            else (
                "orchestrator"
                if norm_sender == MONIKA_AGENT_ID
                else ("lead" if norm_sender == spec.lead_role else "subagent")
            )
        )
        store = _room_store()
        inbound = await store.append_group_message(
            group_id=spec.group_id,
            sender_role=norm_sender,
            sender_type=sender_type,
            target_role=norm_target,
            message_type="delegation" if norm_sender == MONIKA_AGENT_ID else "chat",
            content=clean_content,
            tx_opener=session_factory,
        )

        # Ensure target agent's isolated memory notes are loaded into read-through cache
        await AgentMemoryService.list_memories(agent_id=norm_target, session_factory=session_factory)
        memory_block = AgentMemoryService.format_agent_memory_notes(norm_target)
        recent = await store.list_group_messages(group_id=spec.group_id, limit=12, tx_opener=session_factory)

        history_lines = [f"[{m.get('sender_role')}] {str(m.get('content') or '')[:400]}" for m in recent[:-1]]
        system_prompt = (
            f"You are Monika role '{norm_target}' inside room '{spec.label}' ({spec.description}). "
            f"Stay strictly within your group hierarchy ({', '.join(spec.members)}). "
            "Never claim order execution directly — all orders pass deterministic RiskGate."
        )
        user_parts = []
        if memory_block:
            user_parts.append(memory_block)
        if history_lines:
            user_parts.append("Recent room context:\n" + "\n".join(history_lines))
        user_parts.append(f"Direct message from {norm_sender}:\n{clean_content}")
        user_prompt = "\n\n".join(user_parts)

        llm_role = "chat_medium" if norm_target == MONIKA_AGENT_ID else norm_target
        reply_text = ""
        model_used: Optional[str] = None
        try:
            client: object = _chat_runtime().get_client_for_task(llm_role, settings=settings)
            model_used = getattr(client, "model_name", None) or getattr(client, "model", None)
            async with asyncio.timeout(45.0):
                if isinstance(client, _GenerateResponseClient):
                    raw_res = await client.generate_response(
                        system_prompt=system_prompt,
                        user_message=user_prompt,
                    )
                elif isinstance(client, _GeneratePromptClient):
                    raw_res = await client.generate(prompt=f"{system_prompt}\n\n{user_prompt}")
                else:
                    raise RuntimeError(f"LLM client for '{llm_role}' lacks generate_response/generate method.")
            reply_text = _extract_llm_response_text(raw_res) or f"[{norm_target}] Acknowledged."
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("[AgentRoom] Turn failed for %s/%s: %s", spec.group_id, norm_target, exc)
            reply_text = (
                f"[{norm_target}] Message recorded in '{spec.label}', but live LLM reply could not be generated: {exc}"
            )

        reply_sender_type = (
            "orchestrator"
            if norm_target == MONIKA_AGENT_ID
            else ("lead" if norm_target == spec.lead_role else "subagent")
        )
        outbound = await store.append_group_message(
            group_id=spec.group_id,
            sender_role=norm_target,
            sender_type=reply_sender_type,
            target_role=norm_sender,
            message_type="chat",
            content=reply_text,
            metadata_json=json.dumps({"model": model_used}) if model_used else None,
            tx_opener=session_factory,
        )

        if broadcast_fn is not None:
            await broadcast_fn(
                "agent_room_event",
                {
                    "event": "chat_turn",
                    "group_id": spec.group_id,
                    "user_message": dict(inbound),
                    "agent_message": dict(outbound),
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                },
            )

        return {
            "group_id": spec.group_id,
            "target_role": norm_target,
            "model_used": model_used,
            "user_message": dict(inbound),
            "agent_message": dict(outbound),
        }

    @classmethod
    async def interrupt_group(
        cls,
        *,
        group_id: str,
        reason: str = "Operator requested cooperative interrupt",
        requested_by: str = "operator",
        broadcast_fn: Optional[BroadcastFn] = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        """Issue cooperative interrupt token for a group unless critical broker execution is locked."""
        spec = get_group_spec(group_id)
        if spec is None:
            raise KeyError(f"Unknown agent group: {group_id!r}")

        token = get_agent_interrupt_registry().request_interrupt(
            spec.group_id,
            reason=reason,
            requested_by=requested_by,
        )
        msg = await _room_store().append_group_message(
            group_id=spec.group_id,
            sender_role=requested_by,
            sender_type="user",
            target_role=spec.lead_role,
            message_type="interrupt",
            content=f"[COOPERATIVE INTERRUPT] {token.reason}",
            tx_opener=session_factory,
        )
        if broadcast_fn is not None:
            await broadcast_fn(
                "agent_interrupt",
                {
                    "group_id": spec.group_id,
                    "reason": token.reason,
                    "requested_by": token.requested_by,
                    "requested_at": token.requested_at,
                    "message": dict(msg),
                },
            )
        return {
            "status": "interrupted",
            "group_id": spec.group_id,
            "reason": token.reason,
            "requested_by": token.requested_by,
            "requested_at": token.requested_at,
            "message": dict(msg),
        }


__all__ = ["AgentRoomService"]
