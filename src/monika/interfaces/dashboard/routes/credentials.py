# ==============================================================================
# File: interfaces/dashboard/routes/credentials.py
# Description: Hardened Masked Credential Vault (.env) & Cookie Sessions API
# ==============================================================================

from __future__ import annotations

import logging
from typing import Any, Optional

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse

from monika.application.services.cookie_vault_service import CookieVaultService
from monika.application.services.settings_vault_service import SettingsVaultService
from monika.core.container import ServiceContainer
from monika.interfaces.dashboard.rbac import Role, require_role, require_role_dep
from monika.interfaces.dashboard.routes.common import (
    _CONTAINER_DEP,
    get_dashboard_dependency,
    resolve_container_dependency,
    resolve_dashboard_container,
    resolve_optional_container_port,
)
from monika.interfaces.dashboard.schemas import (
    CookieSessionActionResponse,
    CookieSessionsListResponse,
    CookieSessionTestResponse,
    CookieSessionUploadRequest,
    CredentialEnvListResponse,
    CredentialEnvMutationResponse,
    CredentialEnvUpdateRequest,
)

logger = logging.getLogger("TradingAgent.DashboardAPI.Credentials")

router = APIRouter(
    prefix="/api/v1/credentials",
    tags=["Credentials"],
    dependencies=[Depends(require_role_dep(Role.ADMIN))],
)
credentials_router = router


@router.get("/env", response_model=CredentialEnvListResponse)
@require_role(Role.ADMIN)
async def list_env_credentials(
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
) -> CredentialEnvListResponse:
    """Return masked status & category metadata for allowlisted .env credential keys."""
    from monika.interfaces.dashboard.routes import config as config_mod

    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    dep_settings = resolve_container_dependency(eff_container, "settings", get_dashboard_dependency)
    fallback_settings = dep_settings if isinstance(dep_settings, dict) else {}

    res = await SettingsVaultService.list_env_credentials(
        settings_path=config_mod._resolve_settings_path(),
        fallback_settings=fallback_settings,
    )
    return CredentialEnvListResponse(**res)


@router.put("/env", response_model=CredentialEnvMutationResponse)
@require_role(Role.ADMIN)
async def upsert_env_credentials(
    payload: CredentialEnvUpdateRequest,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
) -> Any:
    """Persist allowlisted credential updates atomically to .env and refresh LLM runtime caches."""
    from monika.interfaces.dashboard.routes import config as config_mod

    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    dep_settings = resolve_container_dependency(eff_container, "settings", get_dashboard_dependency)
    fallback_settings = dep_settings if isinstance(dep_settings, dict) else {}

    try:
        res = await SettingsVaultService.upsert_env_credentials(
            entries=payload.entries,
            settings_path=config_mod._resolve_settings_path(),
            fallback_settings=fallback_settings,
            runtime_ops=resolve_optional_container_port(eff_container, "settings_runtime_ops"),
        )
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"status": "validation_error", "message": str(exc)})
    except OSError as exc:
        return JSONResponse(status_code=500, content={"status": "error", "message": str(exc)})
    return CredentialEnvMutationResponse(**res)


@router.delete("/env/{key}", response_model=CredentialEnvMutationResponse)
@require_role(Role.ADMIN)
async def delete_env_credential(
    key: str,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
) -> Any:
    """Delete an allowlisted credential key from .env and os.environ and refresh runtime caches."""
    from monika.interfaces.dashboard.routes import config as config_mod

    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    dep_settings = resolve_container_dependency(eff_container, "settings", get_dashboard_dependency)
    fallback_settings = dep_settings if isinstance(dep_settings, dict) else {}

    try:
        res = await SettingsVaultService.delete_env_credential(
            key=key,
            settings_path=config_mod._resolve_settings_path(),
            fallback_settings=fallback_settings,
            runtime_ops=resolve_optional_container_port(eff_container, "settings_runtime_ops"),
        )
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"status": "validation_error", "message": str(exc)})
    except OSError as exc:
        return JSONResponse(status_code=500, content={"status": "error", "message": str(exc)})
    return CredentialEnvMutationResponse(**res)


@router.get("/sessions", response_model=CookieSessionsListResponse)
@require_role(Role.ADMIN)
async def list_cookie_sessions(
    request: Request, container: ServiceContainer = _CONTAINER_DEP
) -> CookieSessionsListResponse:
    """List Playwright cookie session metadata in data/sessions without exposing cookie secrets."""
    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    res = CookieVaultService.list_cookie_sessions(
        runtime_ops=resolve_optional_container_port(eff_container, "settings_runtime_ops"),
    )
    return CookieSessionsListResponse(**res)


@router.post("/sessions", response_model=CookieSessionActionResponse)
@require_role(Role.ADMIN)
async def upload_cookie_session(
    payload: CookieSessionUploadRequest,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
) -> Any:
    """Validate, normalize, and store an encrypted-at-rest Playwright cookie session file."""
    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    try:
        res = CookieVaultService.upload_cookie_session(
            name=payload.name,
            platform=payload.platform,
            cookies_json=payload.cookies_json,
            runtime_ops=resolve_optional_container_port(eff_container, "settings_runtime_ops"),
        )
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"status": "validation_error", "message": str(exc)})
    return CookieSessionActionResponse(**res)


@router.delete("/sessions/{name}", response_model=CookieSessionActionResponse)
@require_role(Role.ADMIN)
async def delete_cookie_session(name: str, request: Request) -> Any:
    """Delete a stored cookie session file under data/sessions and prune its quarantine entry."""
    try:
        res = CookieVaultService.delete_cookie_session(name=name)
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"status": "validation_error", "message": str(exc)})
    except FileNotFoundError:
        return JSONResponse(
            status_code=404,
            content={"status": "not_found", "message": f"Cookie session '{name}' not found."},
        )
    return CookieSessionActionResponse(**res)


@router.post("/sessions/clear-quarantine", response_model=CookieSessionActionResponse)
@require_role(Role.ADMIN)
async def clear_twitter_session_quarantine(
    request: Request,
    name: Optional[str] = Query(default=None, description="Optional specific Twitter session filename/slug"),
) -> Any:
    """Clear Twitter cookie quarantine flags (matching both full path and filename keys)."""
    try:
        res = CookieVaultService.clear_twitter_quarantine(name=name)
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"status": "validation_error", "message": str(exc)})
    return CookieSessionActionResponse(**res)


@router.post("/sessions/{name}/test", response_model=CookieSessionTestResponse)
@require_role(Role.ADMIN)
async def test_cookie_session(
    name: str,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
) -> Any:
    """Inspect cookie session validity, domain coverage, auth cookie presence & quarantine state."""
    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    try:
        res = CookieVaultService.test_cookie_session(
            name=name,
            runtime_ops=resolve_optional_container_port(eff_container, "settings_runtime_ops"),
        )
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"status": "validation_error", "message": str(exc)})
    return CookieSessionTestResponse(**res)


__all__ = [
    "clear_twitter_session_quarantine",
    "credentials_router",
    "delete_cookie_session",
    "delete_env_credential",
    "list_cookie_sessions",
    "list_env_credentials",
    "router",
    "test_cookie_session",
    "upload_cookie_session",
    "upsert_env_credentials",
]
