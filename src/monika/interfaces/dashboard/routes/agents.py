# ==============================================================================
# File: interfaces/dashboard/routes/agents.py
# Description: Hierarchical Sub-Agent Rooms REST & WebSocket Endpoints
# ==============================================================================

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
import os
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse

from monika.application.services.agent_interrupt_registry import CriticalExecutionLockedError
from monika.application.services.agent_room_service import AgentRoomService
from monika.core.config.settings import load_settings
from monika.core.container import ServiceContainer
from monika.core.security.http_auth import resolve_client_locality
from monika.domain.agents.hierarchy import FastReflexChatBlockedError, HierarchyViolationError
from monika.interfaces.dashboard.auth import require_owner_dep
from monika.interfaces.dashboard.routes.common import (
    _CONTAINER_DEP,
    _active_websockets,
    broadcast_live_event,
    get_dashboard_dependency,
    resolve_container_dependency,
    resolve_dashboard_container,
)
from monika.interfaces.dashboard.routes.ws.common import (
    MAX_ACTIVE_WEBSOCKETS,
    close_ws_safely,
    is_origin_allowed,
    resolve_ws_pre_accept_auth,
)
from monika.interfaces.dashboard.schemas import (
    AgentGroupChatRequest,
    AgentGroupChatResponse,
    AgentGroupMessagesResponse,
    AgentHierarchyResponse,
    AgentInterruptClearResponse,
    AgentInterruptRequest,
    AgentInterruptResponse,
    AgentTaskReportsResponse,
)

logger = logging.getLogger("TradingAgent.DashboardAPI.Agents")

agents_router = APIRouter(tags=["Agents"])


async def _load_effective_settings(container: Optional[ServiceContainer]) -> dict[str, Any]:
    from monika.interfaces.dashboard.routes import config as config_mod

    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    settings_path = config_mod._resolve_settings_path()
    if await asyncio.to_thread(os.path.exists, settings_path):
        return await asyncio.to_thread(load_settings, settings_path)
    dep_settings = resolve_container_dependency(eff_container, "settings", get_dashboard_dependency)
    return dep_settings if isinstance(dep_settings, dict) else {}


@agents_router.get(
    "/api/v1/agents/hierarchy",
    response_model=AgentHierarchyResponse,
    dependencies=[Depends(require_owner_dep)],
)
async def get_agents_hierarchy(
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
) -> dict[str, Any]:
    """Return Orchestration + 7 Agent Groups enriched with configured models and interrupt status."""
    settings = await _load_effective_settings(container)
    return await AgentRoomService.get_hierarchy_snapshot(settings=settings)


@agents_router.get(
    "/api/v1/agents/groups/{group_id}/messages",
    response_model=AgentGroupMessagesResponse,
    dependencies=[Depends(require_owner_dep)],
)
async def get_agent_group_messages(
    group_id: str,
    request: Request,
    limit: int = Query(default=100, ge=1, le=500),
    before_id: Optional[int] = Query(default=None, ge=1),
) -> dict[str, Any]:
    """Retrieve chronological messages for an agent group room."""
    try:
        msgs = await AgentRoomService.list_group_messages(group_id=group_id, limit=limit, before_id=before_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"group_id": group_id, "count": len(msgs), "messages": msgs}


@agents_router.get(
    "/api/v1/agents/groups/{group_id}/reports",
    response_model=AgentTaskReportsResponse,
    dependencies=[Depends(require_owner_dep)],
)
async def get_agent_group_reports(
    group_id: str,
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    """Retrieve structured completion reports emitted by an agent group."""
    try:
        reports = await AgentRoomService.list_group_reports(group_id=group_id, limit=limit)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"group_id": group_id, "count": len(reports), "reports": reports}


@agents_router.post(
    "/api/v1/agents/groups/{group_id}/chat",
    response_model=AgentGroupChatResponse,
    dependencies=[Depends(require_owner_dep)],
)
async def post_agent_group_chat(
    group_id: str,
    payload: AgentGroupChatRequest,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
) -> Any:
    """Send a hierarchical message inside an agent room (blocks cross-group and FAST-REFLEX free-form chat)."""
    settings = await _load_effective_settings(container)
    try:
        result = await AgentRoomService.send_room_chat(
            group_id=group_id,
            content=payload.content,
            target_role=payload.target_role,
            sender_role=payload.sender_role,
            settings=settings,
            broadcast_fn=broadcast_live_event,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (FastReflexChatBlockedError, HierarchyViolationError, ValueError) as exc:
        return JSONResponse(status_code=400, content={"status": "error", "message": str(exc)})
    return {"status": "success", **result}


@agents_router.post(
    "/api/v1/agents/groups/{group_id}/interrupt",
    response_model=AgentInterruptResponse,
    dependencies=[Depends(require_owner_dep)],
)
async def post_agent_group_interrupt(
    group_id: str,
    request: Request,
    payload: Optional[AgentInterruptRequest] = None,
) -> Any:
    """Issue a cooperative stage-boundary interrupt for a group (HTTP 409 if active order execution is locked)."""
    actor = str(getattr(request.state, "principal_id", "owner") or "owner")
    reason = payload.reason if payload is not None else "Operator requested cooperative interrupt"
    try:
        return await AgentRoomService.interrupt_group(
            group_id=group_id,
            reason=reason,
            requested_by=actor,
            broadcast_fn=broadcast_live_event,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except CriticalExecutionLockedError as exc:
        return JSONResponse(status_code=409, content={"status": "execution_locked", "message": str(exc)})


@agents_router.delete(
    "/api/v1/agents/groups/{group_id}/interrupt",
    response_model=AgentInterruptClearResponse,
    dependencies=[Depends(require_owner_dep)],
)
async def delete_agent_group_interrupt(
    group_id: str,
    request: Request,
) -> dict[str, Any]:
    """Clear an active cooperative interrupt token and resume the target agent room."""
    actor = str(getattr(request.state, "principal_id", "owner") or "owner")
    try:
        return await AgentRoomService.clear_group_interrupt(
            group_id=group_id,
            cleared_by=actor,
            broadcast_fn=broadcast_live_event,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@agents_router.websocket("/ws/agents")
async def websocket_agents_room(websocket: WebSocket) -> None:
    """Live WebSocket channel delivering agent room messages, reports, interrupts, and config updates."""
    direct_host = websocket.client.host if websocket.client else "127.0.0.1"
    client_host, is_localhost = resolve_client_locality(direct_host, websocket.headers)

    if not is_origin_allowed(websocket, is_localhost):
        await websocket.close(code=1008, reason="Forbidden: Origin not allowed")
        return

    should_abort, _principal_uid, _device_id, authenticated = await resolve_ws_pre_accept_auth(
        websocket,
        client_host=client_host,
        is_localhost=is_localhost,
        ws_logger=logger,
        log_prefix="[Agents WS]",
    )
    if should_abort:
        return
    if not authenticated:
        await close_ws_safely(websocket, code=1008, reason="Unauthorized: Owner authentication required")
        return

    from monika.interfaces.dashboard.routes.ws.common import (
        promote_ws_reservation,
        release_ws_reservation,
        try_reserve_ws_slot,
    )

    if not try_reserve_ws_slot(websocket, _active_websockets, limit=MAX_ACTIVE_WEBSOCKETS):
        await websocket.close(code=1013, reason="Server busy: WebSocket connection limit reached")
        return

    promoted = False
    try:
        await websocket.accept()
        promote_ws_reservation(websocket, _active_websockets)
        promoted = True
    finally:
        if not promoted:
            release_ws_reservation(websocket)
    try:
        await websocket.send_json(
            {
                "type": "agents_connected",
                "authenticated": True,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
        )
        while True:
            raw = await websocket.receive_text()
            if raw == "ping":
                await websocket.send_text("pong")
    except WebSocketDisconnect:
        logger.debug("[Agents WS] Client disconnected")
    except asyncio.CancelledError:
        raise
    finally:
        _active_websockets.discard(websocket)


__all__ = [
    "agents_router",
    "delete_agent_group_interrupt",
    "get_agent_group_messages",
    "get_agent_group_reports",
    "get_agents_hierarchy",
    "post_agent_group_chat",
    "post_agent_group_interrupt",
    "websocket_agents_room",
]
