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
from monika.interfaces.dashboard.rbac import Role, require_role, require_role_dep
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
    is_origin_allowed,
    resolve_ws_pre_accept_auth,
)
from monika.interfaces.dashboard.schemas import (
    AgentGroupChatRequest,
    AgentGroupChatResponse,
    AgentGroupMessagesResponse,
    AgentHierarchyResponse,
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
    if os.path.exists(settings_path):
        return await asyncio.to_thread(load_settings, settings_path)
    dep_settings = resolve_container_dependency(eff_container, "settings", get_dashboard_dependency)
    return dep_settings if isinstance(dep_settings, dict) else {}


@agents_router.get(
    "/api/v1/agents/hierarchy",
    response_model=AgentHierarchyResponse,
    dependencies=[Depends(require_role_dep(Role.VIEWER))],
)
@require_role(Role.VIEWER)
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
    dependencies=[Depends(require_role_dep(Role.VIEWER))],
)
@require_role(Role.VIEWER)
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
    dependencies=[Depends(require_role_dep(Role.VIEWER))],
)
@require_role(Role.VIEWER)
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
    dependencies=[Depends(require_role_dep(Role.OPERATOR))],
)
@require_role(Role.OPERATOR)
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
    dependencies=[Depends(require_role_dep(Role.OPERATOR))],
)
@require_role(Role.OPERATOR)
async def post_agent_group_interrupt(
    group_id: str,
    request: Request,
    payload: Optional[AgentInterruptRequest] = None,
) -> Any:
    """Issue a cooperative stage-boundary interrupt for a group (HTTP 409 if active order execution is locked)."""
    role_val = getattr(request.state, "role", Role.OPERATOR)
    actor = role_val.value if isinstance(role_val, Role) else str(role_val)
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


@agents_router.websocket("/ws/agents")
async def websocket_agents_room(websocket: WebSocket) -> None:
    """Live WebSocket channel delivering agent room messages, reports, interrupts, and config updates."""
    direct_host = websocket.client.host if websocket.client else "127.0.0.1"
    client_host, is_localhost = resolve_client_locality(direct_host, websocket.headers)

    if not is_origin_allowed(websocket, is_localhost):
        await websocket.close(code=1008, reason="Forbidden: Origin not allowed")
        return

    should_abort, role, _principal_uid, _authenticated = await resolve_ws_pre_accept_auth(
        websocket,
        client_host=client_host,
        is_localhost=is_localhost,
        ws_logger=logger,
        log_prefix="[Agents WS]",
    )
    if should_abort:
        return

    if len(_active_websockets) >= MAX_ACTIVE_WEBSOCKETS:
        await websocket.close(code=1013, reason="Server busy: WebSocket connection limit reached")
        return

    await websocket.accept()
    _active_websockets.add(websocket)
    try:
        await websocket.send_json(
            {
                "type": "agents_connected",
                "role": role.value if role else "viewer",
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
    "get_agent_group_messages",
    "get_agent_group_reports",
    "get_agents_hierarchy",
    "post_agent_group_chat",
    "post_agent_group_interrupt",
    "websocket_agents_room",
]
