# ==============================================================================
# File: application/services/agent_room_service.py
# ==============================================================================

"""
Hierarchical Sub-Agent Rooms Service (Orchestration + 8 Domain Groups).

Coordinates:
- Live hierarchy snapshots enriched with configured LLM models & interrupt state
- Auto-report hooks and universal Layer-A/B activity & obstacle streams
- Mirroring Lead reports, obstacles, delegations & feedback to `orchestration`
- Tool-capable isolated room chat turns via `AgentOrchestrationHub`
- Cooperative interrupt & resume dispatch honoring the critical broker execution lock
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import logging
from typing import Any, Awaitable, Callable, Dict, List, Optional

from monika.application.services.agent_interrupt_registry import get_agent_interrupt_registry
from monika.application.services.agent_memory_service import AgentMemoryService
from monika.application.services.agent_orchestration_hub import (
    AgentOrchestrationHub,
    _extract_response_text as _extract_llm_response_text,
)
from monika.application.services.executive_feedback_evaluator import get_executive_feedback_evaluator
from monika.application.services.role_activity_bridge import get_role_activity_bridge
from monika.core.container import get_container, resolve_port
from monika.core.streaming.live_event_hub import broadcast_live_event
from monika.domain.agents.hierarchy import (
    MONIKA_AGENT_ID,
    ORCHESTRATION_GROUP_ID,
    get_group_spec,
    is_fast_reflex_role,
    list_agent_groups,
    validate_room_chat,
)
from monika.domain.ports.agent_chat_runtime_port import AgentChatRuntimePort
from monika.domain.ports.agent_workspace_ports import AgentRoomStorePort

logger = logging.getLogger("TradingAgent.Services.AgentRoom")

BroadcastFn = Callable[[str, Dict[str, Any]], Awaitable[None]]
_DEFAULT_BROADCAST: Any = object()
_ORCHESTRATION_MIRROR_TYPES: frozenset[str] = frozenset(
    {"delegation", "report", "obstacle", "feedback", "proposal", "interrupt", "resume"}
)


def _room_store() -> AgentRoomStorePort:
    return resolve_port("agent_room_store", AgentRoomStorePort)


def _chat_runtime() -> AgentChatRuntimePort:
    return resolve_port("agent_chat_runtime_port", AgentChatRuntimePort)


def _resolve_broadcast_fn(broadcast_fn: Any) -> Optional[BroadcastFn]:
    if broadcast_fn is _DEFAULT_BROADCAST:
        return broadcast_live_event
    return broadcast_fn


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

        directives_by_group: dict[str, int] = {}
        open_incidents_by_group: dict[str, int] = {}
        if get_container().has("orchestration_store"):
            try:
                from monika.domain.ports.orchestration_store_port import OrchestrationStorePort

                orch_store = resolve_port("orchestration_store", OrchestrationStorePort)
                active_dirs = await orch_store.list_directives(limit=100, tx_opener=session_factory)
                for d in active_dirs:
                    if str(d.get("status") or "") in ("pending", "running"):
                        gid = str(d.get("group_id") or "")
                        directives_by_group[gid] = directives_by_group.get(gid, 0) + 1
                open_incs = await orch_store.list_incidents(status="open", limit=100, tx_opener=session_factory)
                for inc in open_incs:
                    comp = str(inc.get("component") or "")
                    gid = comp.split("/", 1)[0] if "/" in comp else ORCHESTRATION_GROUP_ID
                    open_incidents_by_group[gid] = open_incidents_by_group.get(gid, 0) + 1
            except Exception as exc:
                logger.debug("[AgentRoom] Optional orchestration counters skipped: %s", exc)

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
                    "active_directives_count": (
                        sum(directives_by_group.values())
                        if spec.is_orchestration
                        else directives_by_group.get(spec.group_id, 0)
                    ),
                    "open_incidents_count": (
                        sum(open_incidents_by_group.values())
                        if spec.is_orchestration
                        else open_incidents_by_group.get(spec.group_id, 0)
                    ),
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
    async def _mirror_to_orchestration(
        cls,
        *,
        store: AgentRoomStorePort,
        source_group_id: str,
        sender_role: str,
        sender_type: str,
        message_type: str,
        content: str,
        target_role: Optional[str] = None,
        metadata_json: Optional[str] = None,
        cycle_id: Optional[str] = None,
        effective_broadcast: Optional[BroadcastFn] = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> None:
        if source_group_id == ORCHESTRATION_GROUP_ID or message_type not in _ORCHESTRATION_MIRROR_TYPES:
            return
        mirrored = await store.append_group_message(
            group_id=ORCHESTRATION_GROUP_ID,
            sender_role=sender_role,
            sender_type=sender_type,
            target_role=target_role,
            message_type=message_type,
            content=f"[{source_group_id}] {content}",
            metadata_json=metadata_json,
            cycle_id=cycle_id,
            tx_opener=session_factory,
        )
        if effective_broadcast is not None:
            await effective_broadcast(
                "agent_room_event",
                {
                    "event": "message_mirrored",
                    "group_id": ORCHESTRATION_GROUP_ID,
                    "source_group_id": source_group_id,
                    "message": dict(mirrored),
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                },
            )

    @classmethod
    async def post_room_activity(
        cls,
        *,
        group_id: str,
        sender_role: str,
        content: str,
        message_type: str = "activity",
        target_role: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        cycle_id: Optional[str] = None,
        broadcast_fn: Any = _DEFAULT_BROADCAST,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        """Post system/agent activity, obstacle, proposal, delegation, or feedback to a room."""
        spec = get_group_spec(group_id)
        if spec is None:
            raise KeyError(f"Unknown agent group: {group_id!r}")
        if message_type != "activity":
            get_role_activity_bridge().mark_rich_report(spec.group_id, sender_role)
        sender_type = (
            "orchestrator"
            if sender_role == MONIKA_AGENT_ID
            else (
                "user"
                if sender_role in ("user", "owner", "admin")
                else ("lead" if sender_role == spec.lead_role else "subagent")
            )
        )
        meta_json = json.dumps(metadata, default=str) if metadata is not None else None
        store = _room_store()
        msg = await store.append_group_message(
            group_id=spec.group_id,
            sender_role=sender_role,
            sender_type=sender_type,
            target_role=target_role,
            message_type=message_type,
            content=content,
            metadata_json=meta_json,
            cycle_id=cycle_id,
            tx_opener=session_factory,
        )
        effective_bc = _resolve_broadcast_fn(broadcast_fn)
        if effective_bc is not None:
            await effective_bc(
                "agent_room_event",
                {
                    "event": f"{message_type}_posted",
                    "group_id": spec.group_id,
                    "message": dict(msg),
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                },
            )
        if sender_role == spec.lead_role or message_type in ("obstacle", "feedback", "proposal"):
            await cls._mirror_to_orchestration(
                store=store,
                source_group_id=spec.group_id,
                sender_role=sender_role,
                sender_type=sender_type,
                message_type=message_type,
                content=content,
                target_role=target_role,
                metadata_json=meta_json,
                cycle_id=cycle_id,
                effective_broadcast=effective_bc,
                session_factory=session_factory,
            )
        return dict(msg)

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
        broadcast_fn: Any = _DEFAULT_BROADCAST,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        """Auto-report hook called by scheduled Lead/domain pipelines upon completion."""
        spec = get_group_spec(group_id)
        if spec is None:
            raise KeyError(f"Unknown agent group: {group_id!r}")

        get_role_activity_bridge().mark_rich_report(spec.group_id, agent_role)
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
        msg_type = "obstacle" if status in ("failed", "error", "obstacle", "timeout", "blocked") else "report"
        sender_type = "lead" if agent_role == spec.lead_role else "subagent"
        msg = await store.append_group_message(
            group_id=spec.group_id,
            sender_role=agent_role,
            sender_type=sender_type,
            message_type=msg_type,
            content=f"**{title}**\n{summary}",
            metadata_json=payload_json,
            cycle_id=cycle_id,
            tx_opener=session_factory,
        )
        effective_bc = _resolve_broadcast_fn(broadcast_fn)
        if effective_bc is not None:
            await effective_bc(
                "agent_room_event",
                {
                    "event": "report_created",
                    "group_id": spec.group_id,
                    "report": dict(report),
                    "message": dict(msg),
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                },
            )
        if agent_role == spec.lead_role or msg_type == "obstacle":
            await cls._mirror_to_orchestration(
                store=store,
                source_group_id=spec.group_id,
                sender_role=agent_role,
                sender_type=sender_type,
                message_type=msg_type,
                content=f"**{title}** — {summary[:300]}",
                metadata_json=payload_json,
                cycle_id=cycle_id,
                effective_broadcast=effective_bc,
                session_factory=session_factory,
            )
        if msg_type == "obstacle":
            try:
                from monika.core.primitives.event_bus import AgentObstacleReportedEvent, get_event_bus

                bus = get_event_bus()
                if bus.get_subscribers(AgentObstacleReportedEvent):
                    await bus.publish(
                        AgentObstacleReportedEvent(
                            group_id=spec.group_id,
                            agent_role=agent_role,
                            component=spec.group_id,
                            error_summary=f"{title}: {summary}"[:400],
                            severity="P1",
                        )
                    )
            except Exception as exc:
                logger.debug("[AgentRoom] Obstacle event emit skipped: %s", exc)
        else:
            evaluator = get_executive_feedback_evaluator()
            if evaluator.is_started:
                raw_report_id = report.get("id")
                await evaluator.evaluate_submission(
                    group_id=spec.group_id,
                    target_role=agent_role,
                    status=status,
                    summary=f"{title}: {summary}",
                    message_type="report",
                    report_id=raw_report_id if isinstance(raw_report_id, int) else None,
                )
        return {"report": dict(report), "message": dict(msg)}

    @classmethod
    async def emit_domain_report_safe(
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
    ) -> None:
        """Best-effort rich domain report hook safe for pipelines and unit tests."""
        if not get_container().has("agent_room_store"):
            return
        try:
            await cls.record_pipeline_report(
                group_id=group_id,
                agent_role=agent_role,
                title=title,
                summary=summary,
                payload=payload,
                status=status,
                symbol=symbol,
                cycle_id=cycle_id,
                duration_ms=duration_ms,
            )
        except Exception as exc:
            logger.debug("[AgentRoom] Domain report hook skipped (%s/%s): %s", group_id, agent_role, exc)

    @classmethod
    async def send_room_chat(
        cls,
        *,
        group_id: str,
        content: str,
        target_role: Optional[str] = None,
        sender_role: str = "user",
        settings: Optional[Dict[str, Any]] = None,
        broadcast_fn: Any = _DEFAULT_BROADCAST,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        """Validate strict hierarchy, persist inbound message, invoke isolated/tool turn, and persist reply."""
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

        await AgentMemoryService.list_memories(agent_id=norm_target, session_factory=session_factory)
        memory_block = AgentMemoryService.format_agent_memory_notes(norm_target)
        recent = await store.list_group_messages(group_id=spec.group_id, limit=12, tx_opener=session_factory)
        history_lines = [f"[{m.get('sender_role')}] {str(m.get('content') or '')[:400]}" for m in recent[:-1]]

        llm_role = "chat_medium" if norm_target == MONIKA_AGENT_ID else norm_target
        reply_text = ""
        model_used: Optional[str] = None
        effective_bc = _resolve_broadcast_fn(broadcast_fn)
        try:
            client: object = _chat_runtime().get_client_for_task(llm_role, settings=settings)
            reply_text, model_used = await AgentOrchestrationHub.execute_agent_turn(
                spec=spec,
                sender_role=norm_sender,
                target_role=norm_target,
                content=clean_content,
                client=client,
                history_lines=history_lines,
                memory_block=memory_block,
                settings=settings,
                broadcast_fn=effective_bc,
                session_factory=session_factory,
            )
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

        if effective_bc is not None:
            await effective_bc(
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
        broadcast_fn: Any = _DEFAULT_BROADCAST,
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
        store = _room_store()
        msg = await store.append_group_message(
            group_id=spec.group_id,
            sender_role=requested_by,
            sender_type="user",
            target_role=spec.lead_role,
            message_type="interrupt",
            content=f"[COOPERATIVE INTERRUPT] {token.reason}",
            tx_opener=session_factory,
        )
        effective_bc = _resolve_broadcast_fn(broadcast_fn)
        if effective_bc is not None:
            await effective_bc(
                "agent_interrupt",
                {
                    "group_id": spec.group_id,
                    "interrupted": True,
                    "reason": token.reason,
                    "requested_by": token.requested_by,
                    "requested_at": token.requested_at,
                    "message": dict(msg),
                },
            )
        await cls._mirror_to_orchestration(
            store=store,
            source_group_id=spec.group_id,
            sender_role=requested_by,
            sender_type="user",
            message_type="interrupt",
            content=f"[COOPERATIVE INTERRUPT] {token.reason}",
            target_role=spec.lead_role,
            effective_broadcast=effective_bc,
            session_factory=session_factory,
        )
        return {
            "status": "interrupted",
            "group_id": spec.group_id,
            "reason": token.reason,
            "requested_by": token.requested_by,
            "requested_at": token.requested_at,
            "message": dict(msg),
        }

    @classmethod
    async def clear_group_interrupt(
        cls,
        *,
        group_id: str,
        cleared_by: str = "operator",
        broadcast_fn: Any = _DEFAULT_BROADCAST,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        """Clear an active cooperative interrupt token and announce room resumption."""
        spec = get_group_spec(group_id)
        if spec is None:
            raise KeyError(f"Unknown agent group: {group_id!r}")

        was_active = get_agent_interrupt_registry().clear_interrupt(spec.group_id)
        store = _room_store()
        msg = await store.append_group_message(
            group_id=spec.group_id,
            sender_role=cleared_by,
            sender_type="user",
            target_role=spec.lead_role,
            message_type="resume",
            content=f"[GROUP RESUMED] Interrupt cleared by {cleared_by}.",
            tx_opener=session_factory,
        )
        effective_bc = _resolve_broadcast_fn(broadcast_fn)
        if effective_bc is not None:
            await effective_bc(
                "agent_interrupt",
                {
                    "group_id": spec.group_id,
                    "interrupted": False,
                    "cleared_by": cleared_by,
                    "message": dict(msg),
                },
            )
        await cls._mirror_to_orchestration(
            store=store,
            source_group_id=spec.group_id,
            sender_role=cleared_by,
            sender_type="user",
            message_type="resume",
            content=f"[GROUP RESUMED] Interrupt cleared by {cleared_by}.",
            target_role=spec.lead_role,
            effective_broadcast=effective_bc,
            session_factory=session_factory,
        )
        return {
            "status": "resumed",
            "group_id": spec.group_id,
            "was_interrupted": was_active,
            "cleared_by": cleared_by,
            "message": dict(msg),
        }


__all__ = ["AgentRoomService", "_extract_llm_response_text", "_extract_role_model_meta"]
