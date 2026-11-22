# ==============================================================================
# File: logging_observability/dashboard/routes/plugins.py
# Description: Plugin Marketplace, Lifecycle & ON/OFF Management Endpoints
# ==============================================================================

import asyncio
import logging
import uuid
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from monika.application.plugins.engine.installer import (
    get_community_catalog,
    list_all_plugins_status,
    run_pip_install,
    run_pip_uninstall,
    toggle_plugin_state,
    validate_package_spec,
)
from monika.interfaces.dashboard.rbac import Role, require_role, require_role_dep
from monika.interfaces.dashboard.routes.common import (
    _get_settings_path,
    broadcast_live_event,
)
from monika.interfaces.dashboard.schemas import (
    PluginCatalogResponse,
    PluginInstallResponse,
    PluginsResponse,
    PluginToggleResponse,
)

logger = logging.getLogger("TradingAgent.DashboardAPI.Plugins")

router = APIRouter(
    prefix="/api/v1/plugins",
    tags=["Plugins"],
    dependencies=[Depends(require_role_dep(Role.VIEWER))],
)
plugins_router = router


class PluginToggleRequest(BaseModel):
    plugin_id: str = Field(description="Unique ID of the plugin to toggle")
    category: str = Field(default="custom", description="Plugin category (e.g. analysis_pipeline, broker, scheduler)")
    enabled: bool = Field(description="Desired activation state")


class PluginInstallRequest(BaseModel):
    package_name: str = Field(description="Pip package name, GitHub URL, or .whl path")


class PluginUninstallRequest(BaseModel):
    package_name: str = Field(description="Package name to uninstall via pip")


@router.get("", response_model=PluginsResponse)
@router.get("/", response_model=PluginsResponse)
@require_role(Role.VIEWER)
async def get_plugins(request: Request) -> Dict[str, Any]:
    """Retrieve full list of registered, installed, and discovered plugins with current status."""
    try:
        plugins = list_all_plugins_status()
        return {
            "status": "ok",
            "count": len(plugins),
            "total": len(plugins),
            "plugins": plugins,
        }
    except Exception as e:
        err_id = uuid.uuid4().hex[:8]
        logger.error(f"Error fetching plugins list [ErrorID: {err_id}]: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to retrieve plugins (error_id={err_id})")


@router.get("/catalog", response_model=PluginCatalogResponse)
@require_role(Role.VIEWER)
async def get_plugin_catalog(request: Request) -> Dict[str, Any]:
    """Retrieve curated marketplace catalog of official and community plugins."""
    try:
        catalog = get_community_catalog()
        return {
            "status": "ok",
            "count": len(catalog),
            "catalog": catalog,
        }
    except Exception as e:
        err_id = uuid.uuid4().hex[:8]
        logger.error(f"Error fetching plugin catalog [ErrorID: {err_id}]: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to retrieve plugin catalog (error_id={err_id})")


@router.post("/toggle", response_model=PluginToggleResponse)
@require_role(Role.ADMIN)
async def toggle_plugin(request: Request, body: PluginToggleRequest) -> Dict[str, Any]:
    """Dynamically enable or disable a plugin in settings.yaml and runtime."""
    success, msg = toggle_plugin_state(body.plugin_id, body.category, body.enabled)
    if not success:
        return {"status": "error", "message": msg}

    # Broadcast event to WebSocket subscribers
    try:
        await broadcast_live_event(
            "plugin_state_changed",
            {
                "plugin_id": body.plugin_id,
                "category": body.category,
                "enabled": body.enabled,
            },
        )
    except Exception as e:
        logger.debug(f"Broadcast error on plugin toggle: {e}")

    return {
        "status": "ok",
        "message": msg,
        "plugin_id": body.plugin_id,
        "enabled": body.enabled,
        "plugins": list_all_plugins_status(),
    }


@router.post("/install", response_model=PluginInstallResponse)
@require_role(Role.ADMIN)
async def install_plugin(request: Request, body: PluginInstallRequest) -> Dict[str, Any]:
    """Execute asynchronous pip install inside Monika's virtualenv."""
    is_valid, err_msg = validate_package_spec(body.package_name)
    if not is_valid:
        raise HTTPException(status_code=400, detail=err_msg)

    # Run pip install in worker thread to prevent blocking event loop
    success, output = await asyncio.to_thread(run_pip_install, body.package_name)

    # Broadcast install completion event
    try:
        await broadcast_live_event(
            "plugin_installed",
            {
                "package_name": body.package_name,
                "success": success,
            },
        )
    except Exception as e:
        logger.debug(f"Broadcast error on plugin install: {e}")

    return {
        "status": "ok" if success else "error",
        "package_name": body.package_name,
        "output": output,
        "plugins": list_all_plugins_status(),
    }


@router.post("/uninstall", response_model=PluginInstallResponse)
@require_role(Role.ADMIN)
async def uninstall_plugin(request: Request, body: PluginUninstallRequest) -> Dict[str, Any]:
    """Execute asynchronous pip uninstall."""
    is_valid, err_msg = validate_package_spec(body.package_name, require_catalog=False, require_integrity=False)
    if not is_valid:
        raise HTTPException(status_code=400, detail=err_msg)

    success, output = await asyncio.to_thread(run_pip_uninstall, body.package_name)

    try:
        await broadcast_live_event(
            "plugin_uninstalled",
            {
                "package_name": body.package_name,
                "success": success,
            },
        )
    except Exception as e:
        logger.debug(f"Broadcast error on plugin uninstall: {e}")

    return {
        "status": "ok" if success else "error",
        "package_name": body.package_name,
        "output": output,
        "plugins": list_all_plugins_status(),
    }
