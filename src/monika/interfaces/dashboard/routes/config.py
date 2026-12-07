# ==============================================================================
# File: logging_observability/dashboard/routes/config.py
# Description: Configuration Management Endpoints (View, Schema, Hot-Update)
# ==============================================================================

import asyncio
from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import sys
from typing import Any, Dict, Optional
import uuid

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError

from monika.core.config.file_lock import config_file_lock
from monika.core.container import ServiceContainer
from monika.core.models.store import ModelCatalogStore
from monika.interfaces.dashboard.rbac import Role, require_role, require_role_dep
from monika.interfaces.dashboard.routes.common import (
    _get_settings_path as default_get_settings_path,
)
from monika.interfaces.dashboard.routes.common import (
    _CONTAINER_DEP,
    broadcast_live_event,
    get_dashboard_dependency,
    resolve_container_dependency,
    resolve_dashboard_container,
)
from monika.interfaces.dashboard.routes.config_profiles import (
    StrategyProfileSelectRequest,
    StrategyToggleRequest,
    _read_text_sync,
    list_strategy_profiles_impl,
    rollback_strategy_profile_impl,
    select_strategy_profile_impl,
    toggle_strategy_state_impl,
)
from monika.interfaces.dashboard.routes.config_redaction import (
    NON_SENSITIVE_KEYS,
    SENSITIVE_KEY_PATTERN,
    is_sensitive_key as _is_sensitive_key,
    mask_sensitive_data as _mask_sensitive_data,
    mask_yaml_text as _mask_yaml_text,
    redact_string_secrets as _redact_string_secrets,
)
from monika.interfaces.dashboard.schemas import (
    ConfigSettingsResponse,
    ConfigUpdateResponse,
    StrategyProfileRollbackResponse,
    StrategyProfileSelectResponse,
    StrategyProfilesResponse,
    StrategyToggleResponse,
    UiPreferencesResponse,
    UiPreferencesUpdateRequest,
)

logger = logging.getLogger("TradingAgent.DashboardAPI.Config")

router = APIRouter(
    prefix="/api/v1/config",
    tags=["Config"],
    dependencies=[Depends(require_role_dep(Role.VIEWER))],
)
config_router = router


def _resolve_settings_path() -> str:
    """Resolve settings path, preferring patched api._get_settings_path if available."""
    api_mod = sys.modules.get("monika.interfaces.dashboard.api")
    if api_mod is not None and hasattr(api_mod, "_get_settings_path"):
        try:
            return api_mod._get_settings_path()
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")
    return default_get_settings_path()


class ConfigUpdateRequest(BaseModel):
    settings: Dict[str, Any] = Field(description="Full settings dictionary to validate and persist")
    reason: Optional[str] = Field(default="Config updated via Dashboard", description="Reason for activity audit log")
    force_graduation_override: bool = Field(
        default=False,
        description="Explicit audited Admin override to bypass FR-5.3 Paper Graduation Gate",
    )
    override_reason: Optional[str] = Field(
        default=None,
        description="Mandatory audit justification when force_graduation_override=True",
    )


def reload_runtime_components(
    merged_settings: Dict[str, Any],
    *,
    container: Optional[ServiceContainer] = None,
) -> bool:
    """Shared hot-reload helper syncing RiskGate, reloader, ConfigManager, and dashboard runtime settings."""
    reloaded = False
    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    reloader = resolve_container_dependency(eff_container, "risk_parameter_reloader", get_dashboard_dependency)
    if reloader and hasattr(reloader, "check_and_reload"):
        try:
            reloaded = bool(reloader.check_and_reload())
        except Exception as e:
            logger.warning(f"Reloader trigger failed: {e}")

    risk_gate = resolve_container_dependency(eff_container, "risk_gate", get_dashboard_dependency)
    if risk_gate and hasattr(risk_gate, "update_parameters"):
        try:
            risk_gate.update_parameters(merged_settings)
            reloaded = True
        except Exception as e:
            logger.warning(f"Risk gate parameter update failed: {e}")

    runtime_settings = resolve_container_dependency(eff_container, "settings", get_dashboard_dependency)
    if runtime_settings is not None and isinstance(runtime_settings, dict):
        if runtime_settings is not merged_settings:
            runtime_settings.clear()
            runtime_settings.update(merged_settings)
        reloaded = True

    try:
        from monika.core.config.config_manager import ConfigManager

        ConfigManager.get_instance().check_for_updates()
        reloaded = True
    except Exception as e:
        logger.debug(f"ConfigManager check_for_updates failed: {e}")

    try:
        from monika.application.analysis.strategies.registry import StrategyRegistry

        StrategyRegistry.invalidate_tier_cache()
    except Exception:
        logging.getLogger("monika.suppressed").debug("suppressed")

    return reloaded


@router.get("/settings", response_model=ConfigSettingsResponse, tags=["Config"])
@require_role(Role.VIEWER)
async def get_config_settings(request: Request):
    """Return full settings.yaml as structured JSON along with raw YAML text with secrets masked."""
    from monika.core.config.settings import load_settings

    settings_path = _resolve_settings_path()
    settings = await asyncio.to_thread(load_settings, settings_path)
    raw_yaml = ""
    if os.path.exists(settings_path):
        try:
            raw_yaml = await asyncio.to_thread(_read_text_sync, settings_path)
        except Exception as e:
            logger.warning(f"Failed reading raw settings yaml from {settings_path}: {e}")

    return {
        "status": "success",
        "settings": _mask_sensitive_data(settings),
        "raw_yaml": _mask_yaml_text(raw_yaml),
        "file_path": settings_path,
    }


@router.get("/schema", response_model=Dict[str, Any], tags=["Config"])
@require_role(Role.VIEWER)
async def get_config_schema(request: Request):
    """Return Pydantic TradingAgentConfig as JSON Schema for form rendering."""
    try:
        from monika.core.config.schemas import TradingAgentConfig

        return TradingAgentConfig.model_json_schema()
    except Exception as e:
        err_id = uuid.uuid4().hex[:8]
        logger.error(f"Failed generating TradingAgentConfig JSON schema [ErrorID: {err_id}]: {e}")
        return JSONResponse(
            status_code=500, content={"status": "error", "message": "Failed to generate schema", "error_id": err_id}
        )


@router.get("/plugins/schemas", response_model=Dict[str, Any], tags=["Config"])
@require_role(Role.VIEWER)
async def get_all_plugin_config_schemas(request: Request):
    """Return dictionary of plugin_id -> JSON Schema for registered plugins."""
    from monika.application.plugins.engine.engine import get_plugin_engine

    engine = get_plugin_engine()
    schemas: Dict[str, Any] = {}
    if engine:
        for pid, plugin in engine.plugins.items():
            cfg_model = getattr(plugin, "config_model", None)
            if cfg_model is not None:
                try:
                    schemas[pid] = cfg_model.model_json_schema()
                    continue
                except Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")
            schemas[pid] = {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "title": f"{pid.capitalize()}Config",
                "type": "object",
                "properties": {"enabled": {"type": "boolean", "default": True}},
                "additionalProperties": True,
            }
    return schemas


@router.get("/plugins/{plugin_id}/schema", response_model=Dict[str, Any], tags=["Config"])
@require_role(Role.VIEWER)
async def get_plugin_config_schema(plugin_id: str, request: Request):
    """Return JSON Schema for a specific plugin configuration if available."""
    from monika.application.plugins.engine.engine import get_plugin_engine

    engine = get_plugin_engine()
    if engine and plugin_id in engine.plugins:
        cfg_model = getattr(engine.plugins[plugin_id], "config_model", None)
        if cfg_model is not None:
            try:
                return cfg_model.model_json_schema()
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")
    return {
        "$schema": "http://json-schema.org/draft-07/schema#",
        "title": f"{plugin_id.capitalize()}Config",
        "type": "object",
        "properties": {"enabled": {"type": "boolean", "default": True}},
        "additionalProperties": True,
    }


@router.put("/settings", response_model=ConfigUpdateResponse, tags=["Config"])
@require_role(Role.ADMIN)
async def update_config_settings(
    payload: ConfigUpdateRequest,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
):
    """Validate payload, enforce FR-5.3 Paper Graduation Gate, rotate backups, write settings.yaml, and reload."""
    from monika.application.services.config_management_service import (
        ConfigManagementService,
        PaperGraduationGateError,
    )
    from monika.application.services.onboarding_service import OnboardingService

    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    settings_path = _resolve_settings_path()
    reload_deps = {
        "risk_parameter_reloader": resolve_container_dependency(
            eff_container, "risk_parameter_reloader", get_dashboard_dependency
        ),
        "risk_gate": resolve_container_dependency(eff_container, "risk_gate", get_dashboard_dependency),
        "settings": resolve_container_dependency(eff_container, "settings", get_dashboard_dependency),
    }
    try:
        async with config_file_lock(Path(settings_path).parent):
            res = await ConfigManagementService.update_settings(
                settings_path=settings_path,
                incoming_settings=payload.settings,
                reason=payload.reason or "Config updated via Dashboard",
                actor="dashboard_admin",
                force_graduation_override=bool(payload.force_graduation_override),
                override_reason=payload.override_reason,
                session_factory=OnboardingService.get_async_session_factory(),
                reload_deps=reload_deps,
            )
    except PaperGraduationGateError as grad_err:
        return JSONResponse(
            status_code=403,
            content={
                "status": "graduation_blocked",
                "message": str(grad_err),
                "closed_trades": grad_err.closed_trades,
                "win_rate_pct": grad_err.win_rate_pct,
            },
        )
    except Exception as e:
        err_id = uuid.uuid4().hex[:8]
        ve = (
            e if isinstance(e, ValidationError) else (e.__cause__ if isinstance(e.__cause__, ValidationError) else None)
        )
        if ve is not None:
            logger.warning(f"[ConfigUpdate] Schema validation failed [ErrorID: {err_id}]: {ve}")
            field_errors = [
                {
                    "path": ".".join(str(part) for part in err.get("loc", ())),
                    "message": _redact_string_secrets(str(err.get("msg", "Invalid value"))),
                }
                for err in ve.errors()
            ]
            return JSONResponse(
                status_code=422,
                content={
                    "status": "validation_error",
                    "message": "Configuration validation failed",
                    "error_id": err_id,
                    "validation_errors": field_errors,
                },
            )
        logger.warning(f"[ConfigUpdate] Validation failed [ErrorID: {err_id}]: {e}")
        return JSONResponse(
            status_code=422,
            content={"status": "validation_error", "message": "Configuration validation failed", "error_id": err_id},
        )

    from monika.interfaces.dashboard.routes.ws.agent_chat import (
        extract_tier_models,
        refresh_active_chat_agents_settings,
    )

    merged_after = res.get("merged_settings")
    ModelCatalogStore.get_instance().bump_settings_version()
    if isinstance(merged_after, dict):
        refresh_active_chat_agents_settings(merged_after)
    await broadcast_live_event(
        "config_updated",
        {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "reason": payload.reason,
            "reloaded": res["reloaded"],
            "paper_trading_enabled": res["paper_trading_enabled"],
            "tier_models": extract_tier_models(merged_after) if isinstance(merged_after, dict) else {},
        },
    )
    return {
        "status": "success",
        "message": res["message"],
        "backup_path": res["backup_path"],
        "timestamped_backup": res["timestamped_backup"],
        "reloaded": res["reloaded"],
        "paper_trading_enabled": res["paper_trading_enabled"],
        "warnings": res.get("warnings", []),
    }


@router.get("/strategy-profiles", response_model=StrategyProfilesResponse, tags=["Config"])
@require_role(Role.VIEWER)
async def list_strategy_profiles(
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
):
    """List selectable strategy profiles, active profile/mode, paper guard status, and strategy flags."""
    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    return await list_strategy_profiles_impl(_resolve_settings_path(), container=eff_container)


@router.post("/strategy-profile", response_model=StrategyProfileSelectResponse, tags=["Config"])
@require_role(Role.ADMIN)
async def select_strategy_profile(
    payload: StrategyProfileSelectRequest,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
):
    """Switch active strategy profile atomically while strictly preserving paper_trading.enabled."""
    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    return await select_strategy_profile_impl(
        payload,
        _resolve_settings_path(),
        lambda s: reload_runtime_components(s, container=eff_container),
    )


@router.post("/strategy-profile/rollback", response_model=StrategyProfileRollbackResponse, tags=["Config"])
@require_role(Role.ADMIN)
async def rollback_strategy_profile(
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
):
    """Roll back to the previous strategy profile while preserving paper_trading.enabled."""
    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    return await rollback_strategy_profile_impl(
        _resolve_settings_path(),
        lambda s: reload_runtime_components(s, container=eff_container),
    )


@router.post("/strategy-toggle", response_model=StrategyToggleResponse, tags=["Config"])
@require_role(Role.ADMIN)
async def toggle_strategy_state(
    payload: StrategyToggleRequest,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
):
    """Enable or disable a single strategy in settings.yaml while preserving paper_trading.enabled."""
    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    return await toggle_strategy_state_impl(
        payload,
        Path(_resolve_settings_path()),
        lambda s: reload_runtime_components(s, container=eff_container),
    )


@router.get("/ui-preferences", response_model=UiPreferencesResponse, tags=["Config"])
@require_role(Role.VIEWER)
async def get_ui_preferences(request: Request):
    """Return persisted dashboard UI preferences (theme, active tab, chart view, indicators)."""
    from monika.interfaces.dashboard.ui_bridge_adapter import load_persisted_ui_preferences

    prefs = await asyncio.to_thread(load_persisted_ui_preferences, Path(_resolve_settings_path()))
    return {"status": "success", "preferences": prefs, "ws_dispatched": 0}


@router.put("/ui-preferences", response_model=UiPreferencesResponse, tags=["Config"])
@require_role(Role.ADMIN)
async def update_ui_preferences(payload: UiPreferencesUpdateRequest, request: Request):
    """Persist dashboard UI preferences atomically and broadcast real-time sync to active browser WS."""
    from monika.interfaces.dashboard.routes.ws.agent_chat import dispatch_ui_command_to_ws
    from monika.interfaces.dashboard.ui_bridge_adapter import (
        VALID_DASHBOARD_TABS,
        save_persisted_ui_preferences,
    )

    updates = payload.model_dump(exclude_unset=True, exclude_none=True)
    if "active_tab" in updates and str(updates["active_tab"]) not in VALID_DASHBOARD_TABS:
        return JSONResponse(
            status_code=422,
            content={"status": "validation_error", "message": f"Invalid active_tab '{updates['active_tab']}'."},
        )
    try:
        saved = await save_persisted_ui_preferences(updates, Path(_resolve_settings_path()))
    except Exception as exc:
        err_id = uuid.uuid4().hex[:8]
        logger.warning(f"[UiPreferences] Validation/save failed [ErrorID: {err_id}]: {exc}")
        return JSONResponse(
            status_code=422,
            content={"status": "validation_error", "message": "Invalid UI preferences payload", "error_id": err_id},
        )
    sent, _ = await dispatch_ui_command_to_ws(
        {"command_id": f"prefs-{uuid.uuid4().hex[:8]}", "action": "hydrate_preferences", "preferences": saved},
        await_ack=False,
    )
    return {"status": "success", "preferences": saved, "ws_dispatched": sent}


__all__ = [
    "NON_SENSITIVE_KEYS",
    "SENSITIVE_KEY_PATTERN",
    "ConfigUpdateRequest",
    "StrategyProfileSelectRequest",
    "StrategyToggleRequest",
    "_is_sensitive_key",
    "_mask_sensitive_data",
    "_mask_yaml_text",
    "_redact_string_secrets",
    "config_router",
    "get_all_plugin_config_schemas",
    "get_config_schema",
    "get_config_settings",
    "get_plugin_config_schema",
    "get_ui_preferences",
    "list_strategy_profiles",
    "reload_runtime_components",
    "rollback_strategy_profile",
    "router",
    "select_strategy_profile",
    "toggle_strategy_state",
    "update_config_settings",
    "update_ui_preferences",
]
