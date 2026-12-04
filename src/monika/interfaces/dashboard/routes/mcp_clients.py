# ==============================================================================
# File: interfaces/dashboard/routes/mcp_clients.py
# Description: MCP Client Servers Configuration, Validation, Reload & Probe Routes
# ==============================================================================

from __future__ import annotations

from datetime import datetime, timezone
import logging
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from monika.application.services.settings_vault_service import SettingsVaultService
from monika.core.container import ServiceContainer
from monika.interfaces.dashboard.rbac import Role, require_role, require_role_dep
from monika.interfaces.dashboard.routes.common import (
    _CONTAINER_DEP,
    broadcast_live_event,
    get_dashboard_dependency,
    resolve_container_dependency,
    resolve_dashboard_container,
    resolve_optional_container_port,
)
from monika.interfaces.dashboard.schemas import (
    McpClientMutationResponse,
    McpClientServerUpsertRequest,
    McpClientsListResponse,
    McpClientTestResponse,
)

logger = logging.getLogger("TradingAgent.DashboardAPI.McpClients")

router = APIRouter(
    prefix="/api/v1/mcp/clients",
    tags=["Model Context Protocol"],
    dependencies=[Depends(require_role_dep(Role.ADMIN))],
)
mcp_clients_router = router


@router.get("", response_model=McpClientsListResponse)
@require_role(Role.ADMIN)
async def list_mcp_clients(
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
) -> McpClientsListResponse:
    """List external MCP client servers from settings with masked tokens/env and live status."""
    from monika.interfaces.dashboard.routes import config as config_mod

    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    dep_settings = resolve_container_dependency(eff_container, "settings", get_dashboard_dependency)
    fallback_settings = dep_settings if isinstance(dep_settings, dict) else {}

    res = await SettingsVaultService.list_mcp_clients(
        settings_path=config_mod._resolve_settings_path(),
        fallback_settings=fallback_settings,
        runtime_ops=resolve_optional_container_port(eff_container, "settings_runtime_ops"),
    )
    return McpClientsListResponse(**res)


async def _handle_upsert(
    server_name: str,
    payload: McpClientServerUpsertRequest,
    container: Any,
) -> Any:
    from monika.interfaces.dashboard.routes import config as config_mod

    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    try:
        _updated, reloaded = await SettingsVaultService.upsert_mcp_client(
            name=server_name,
            payload=payload.model_dump(),
            settings_path=config_mod._resolve_settings_path(),
            on_reloaded=lambda upd: config_mod.reload_runtime_components(upd, container=eff_container),
            runtime_ops=resolve_optional_container_port(eff_container, "settings_runtime_ops"),
        )
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"status": "validation_error", "message": str(exc)})

    await broadcast_live_event(
        "config_updated",
        {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "reason": f"MCP client '{server_name.strip()}' updated",
            "section": "mcp_clients",
            "server": server_name.strip(),
            "reloaded": reloaded,
        },
    )
    return McpClientMutationResponse(
        status="success",
        name=server_name.strip(),
        reloaded=reloaded,
        message=f"MCP client '{server_name.strip()}' saved and reloaded.",
    )


@router.post("", response_model=McpClientMutationResponse)
@require_role(Role.ADMIN)
async def create_or_update_mcp_client(
    payload: McpClientServerUpsertRequest,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
) -> Any:
    """Create or update an external MCP client server configuration."""
    return await _handle_upsert(payload.name, payload, container)


@router.put("/{name}", response_model=McpClientMutationResponse)
@require_role(Role.ADMIN)
async def put_mcp_client(
    name: str,
    payload: McpClientServerUpsertRequest,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
) -> Any:
    """Update a named external MCP client server configuration."""
    return await _handle_upsert(name, payload, container)


@router.delete("/{name}", response_model=McpClientMutationResponse)
@require_role(Role.ADMIN)
async def delete_mcp_client(
    name: str,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
) -> Any:
    """Delete an external MCP client server configuration and reset live client pool."""
    from monika.interfaces.dashboard.routes import config as config_mod

    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    try:
        _updated, reloaded = await SettingsVaultService.delete_mcp_client(
            name=name,
            settings_path=config_mod._resolve_settings_path(),
            on_reloaded=lambda upd: config_mod.reload_runtime_components(upd, container=eff_container),
            runtime_ops=resolve_optional_container_port(eff_container, "settings_runtime_ops"),
        )
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"status": "validation_error", "message": str(exc)})
    except KeyError:
        return JSONResponse(
            status_code=404, content={"status": "not_found", "message": f"MCP server '{name}' not found."}
        )

    await broadcast_live_event(
        "config_updated",
        {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "reason": f"MCP client '{name.strip()}' deleted",
            "section": "mcp_clients",
            "server": name.strip(),
            "reloaded": reloaded,
        },
    )
    return McpClientMutationResponse(
        status="success",
        name=name.strip(),
        reloaded=reloaded,
        message=f"MCP client '{name.strip()}' removed.",
    )


@router.post("/{name}/test", response_model=McpClientTestResponse)
@require_role(Role.ADMIN)
async def test_mcp_client(
    name: str,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
) -> Any:
    """Perform an isolated startup & tools/list connectivity check on a configured MCP client."""
    from monika.interfaces.dashboard.routes import config as config_mod

    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    dep_settings = resolve_container_dependency(eff_container, "settings", get_dashboard_dependency)
    fallback_settings = dep_settings if isinstance(dep_settings, dict) else {}

    try:
        res = await SettingsVaultService.test_mcp_client(
            name=name,
            settings_path=config_mod._resolve_settings_path(),
            fallback_settings=fallback_settings,
            runtime_ops=resolve_optional_container_port(eff_container, "settings_runtime_ops"),
        )
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"status": "validation_error", "message": str(exc)})
    except KeyError:
        return JSONResponse(
            status_code=404, content={"status": "not_found", "message": f"MCP server '{name}' not found."}
        )

    return McpClientTestResponse(**res)


__all__ = [
    "create_or_update_mcp_client",
    "delete_mcp_client",
    "list_mcp_clients",
    "mcp_clients_router",
    "put_mcp_client",
    "router",
    "test_mcp_client",
]
