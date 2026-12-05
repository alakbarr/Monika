# ==============================================================================
# File: interfaces/dashboard/routes/config_models.py
# Description: Model Catalog CRUD & Live Task-Role Model Assignment Endpoints
# ==============================================================================

from __future__ import annotations

import asyncio
import copy
from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import re
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
import yaml

from monika.application.bootstrap import ensure_infra_ports_registered
from monika.application.services.settings_vault_service import SettingsVaultService
from monika.core.config.atomic_writer import AtomicConfigWriter
from monika.core.config.model_role_compatibility import validate_model_role_compatibility
from monika.core.config.role_profiles import ALL_TASK_ROLES, resolve_canonical_task_role
from monika.core.config.schemas import CustomModelSpec, TradingAgentConfig
from monika.core.config.settings import load_settings
from monika.core.container import ServiceContainer
from monika.domain.ports.runtime_ports import validate_role_token_headroom
from monika.interfaces.dashboard.rbac import Role, require_role, require_role_dep
from monika.interfaces.dashboard.routes.common import (
    _CONTAINER_DEP,
    broadcast_live_event,
    get_dashboard_dependency,
    resolve_container_dependency,
    resolve_dashboard_container,
    resolve_optional_container_port,
)
from monika.interfaces.dashboard.routes.config_profiles import _SETTINGS_FILE_LOCK
from monika.interfaces.dashboard.routes.ws.agent_chat import (
    extract_tier_models,
    refresh_active_chat_agents_settings,
)
from monika.interfaces.dashboard.schemas import (
    CustomModelCreateRequest,
    ModelCatalogEntryItem,
    ModelCatalogMutationResponse,
    ModelCatalogResponse,
    ModelTestRequest,
    ModelTestResponse,
    TaskRolePatchRequest,
    TaskRoleUpdateResponse,
)

logger = logging.getLogger("TradingAgent.DashboardAPI.ConfigModels")

router = APIRouter(
    prefix="/api/v1/config",
    tags=["Config"],
    dependencies=[Depends(require_role_dep(Role.VIEWER))],
)
config_models_router = router

_VALID_MODEL_ID_RE = re.compile(r"^[a-zA-Z0-9._:/@-]{1,160}$")
_CANONICAL_ROLE_SET = frozenset(ALL_TASK_ROLES)


def _read_raw_yaml_sync(settings_path: Path) -> Dict[str, Any]:
    if not settings_path.exists():
        return {}
    with open(settings_path, "r", encoding="utf-8") as fh:
        loaded = yaml.safe_load(fh)
    return loaded if isinstance(loaded, dict) else {}


def _extract_referenced_models(role_cfg: Any) -> set[str]:
    if not isinstance(role_cfg, dict):
        return set()
    refs: set[str] = set()
    for slot in (
        "primary",
        "fallback_1",
        "fallback_2",
        "fallback_3",
        "fallback_4",
        "fallback_5",
        "fallback_6",
        "fallback_7",
        "fallback_8",
    ):
        val = role_cfg.get(slot)
        if isinstance(val, str) and val.strip():
            refs.add(val.strip())
    fb_single = role_cfg.get("fallback")
    if isinstance(fb_single, str) and fb_single.strip():
        refs.add(fb_single.strip())
    elif isinstance(fb_single, list):
        for item in fb_single:
            if isinstance(item, str) and item.strip():
                refs.add(item.strip())
    fb_list = role_cfg.get("fallbacks")
    if isinstance(fb_list, list):
        for item in fb_list:
            if isinstance(item, str) and item.strip():
                refs.add(item.strip())
    return refs


def _build_model_usage_index(task_roles: Dict[str, Any]) -> Dict[str, List[str]]:
    usage: Dict[str, List[str]] = {}
    for role_name, role_cfg in sorted(task_roles.items()):
        for model_id in _extract_referenced_models(role_cfg):
            usage.setdefault(model_id, []).append(str(role_name))
    return usage


def _persist_and_reload_sync(settings_path: Path, merged: Dict[str, Any]) -> Dict[str, Any]:
    TradingAgentConfig.model_validate(merged)
    written = AtomicConfigWriter.write(settings_path, merged, create_backup=True)
    return load_settings(str(written))


@router.get("/models", response_model=ModelCatalogResponse, tags=["Config"])
@require_role(Role.VIEWER)
async def list_model_catalog(
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
) -> ModelCatalogResponse:
    """List all configured LLM models in llm.model_catalog with active role usage."""
    from monika.interfaces.dashboard.routes import config as config_mod

    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    settings_path = config_mod._resolve_settings_path()
    if os.path.exists(settings_path):
        settings = await asyncio.to_thread(load_settings, settings_path)
    else:
        dep_settings = resolve_container_dependency(eff_container, "settings", get_dashboard_dependency)
        settings = dep_settings if isinstance(dep_settings, dict) else {}

    llm_cfg = settings.get("llm", {}) if isinstance(settings, dict) else {}
    catalog = llm_cfg.get("model_catalog", {}) if isinstance(llm_cfg, dict) else {}
    task_roles = llm_cfg.get("task_roles", {}) if isinstance(llm_cfg, dict) else {}
    providers_cfg = llm_cfg.get("providers", {}) if isinstance(llm_cfg, dict) else {}

    usage_index = _build_model_usage_index(task_roles if isinstance(task_roles, dict) else {})
    items: List[ModelCatalogEntryItem] = []
    if isinstance(catalog, dict):
        for model_id in sorted(catalog.keys()):
            raw = catalog[model_id]
            entry = raw if isinstance(raw, dict) else {}
            items.append(
                ModelCatalogEntryItem(
                    model_id=str(model_id),
                    provider=str(entry.get("provider") or "openai"),
                    model_name=entry.get("model_name"),
                    context_window=entry.get("context_window"),
                    max_output_tokens=entry.get("max_output_tokens"),
                    supports_tool_calling=bool(entry.get("supports_tool_calling", True)),
                    supports_caching=bool(entry.get("supports_caching", False)),
                    supports_vision=bool(entry.get("supports_vision", False)),
                    cost_tier=entry.get("cost_tier"),
                    default_thinking=entry.get("default_thinking"),
                    deprecated=bool(entry.get("deprecated", False)),
                    base_url=entry.get("base_url"),
                    api_key_env=entry.get("api_key_env"),
                    custom=bool(entry.get("custom", False)),
                    in_use_by=usage_index.get(str(model_id), []),
                )
            )
    providers = sorted(str(k) for k in providers_cfg.keys()) if isinstance(providers_cfg, dict) else []
    return ModelCatalogResponse(
        status="success",
        count=len(items),
        providers=providers,
        models=items,
    )


@router.post("/models", response_model=ModelCatalogMutationResponse, tags=["Config"])
@require_role(Role.ADMIN)
async def upsert_custom_model(
    payload: CustomModelCreateRequest,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
) -> Any:
    """Register or update a custom model entry in llm.model_catalog with live hot-reload."""
    from monika.interfaces.dashboard.routes import config as config_mod

    model_id = payload.model_id.strip()
    if not _VALID_MODEL_ID_RE.match(model_id):
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": f"Invalid model_id format: {model_id!r}"},
        )

    spec = CustomModelSpec(
        provider=payload.provider.strip(),
        model_name=payload.model_name.strip() if payload.model_name else None,
        context_window=payload.context_window,
        max_output_tokens=payload.max_output_tokens,
        supports_tool_calling=payload.supports_tool_calling,
        supports_caching=payload.supports_caching,
        supports_vision=payload.supports_vision,
        cost_tier=payload.cost_tier,
        default_thinking=payload.default_thinking,
        deprecated=payload.deprecated,
        base_url=payload.base_url,
        api_key_env=payload.api_key_env,
        rate_limits=payload.rate_limits,
        custom=True,
    )
    entry_dict = {k: v for k, v in spec.model_dump().items() if v is not None}

    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    settings_path = Path(config_mod._resolve_settings_path())

    try:
        async with _SETTINGS_FILE_LOCK:
            existing = await asyncio.to_thread(_read_raw_yaml_sync, settings_path)
            merged = copy.deepcopy(existing)
            llm_sec = merged.setdefault("llm", {})
            catalog = llm_sec.setdefault("model_catalog", {})
            catalog[model_id] = entry_dict
            updated = await asyncio.to_thread(_persist_and_reload_sync, settings_path, merged)
            reloaded = config_mod.reload_runtime_components(updated, container=eff_container)
            refresh_active_chat_agents_settings(updated)
    except Exception as exc:
        logger.warning("[ConfigModels] Failed saving model %s: %s", model_id, exc)
        return JSONResponse(
            status_code=422,
            content={"status": "validation_error", "message": f"Model catalog validation failed: {exc}"},
        )

    await broadcast_live_event(
        "config_updated",
        {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "reason": f"Model catalog updated: {model_id}",
            "model_id": model_id,
            "tier_models": extract_tier_models(updated),
            "task_roles": updated.get("llm", {}).get("task_roles", {}),
            "reloaded": reloaded,
        },
    )
    return ModelCatalogMutationResponse(
        status="success",
        model_id=model_id,
        message=f"Model '{model_id}' saved to llm.model_catalog.",
        reloaded=reloaded,
    )


@router.delete("/models/{model_id:path}", response_model=ModelCatalogMutationResponse, tags=["Config"])
@require_role(Role.ADMIN)
async def delete_custom_model(
    model_id: str,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
) -> Any:
    """Remove an unused model from llm.model_catalog (HTTP 409 if referenced by any active task role)."""
    from monika.interfaces.dashboard.routes import config as config_mod

    clean_id = model_id.strip()
    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    settings_path = Path(config_mod._resolve_settings_path())

    async with _SETTINGS_FILE_LOCK:
        existing = await asyncio.to_thread(_read_raw_yaml_sync, settings_path)
        llm_sec = existing.get("llm", {}) if isinstance(existing, dict) else {}
        catalog = llm_sec.get("model_catalog", {}) if isinstance(llm_sec, dict) else {}
        if not isinstance(catalog, dict) or clean_id not in catalog:
            return JSONResponse(
                status_code=404,
                content={"status": "not_found", "message": f"Model '{clean_id}' not found in model_catalog."},
            )
        task_roles = llm_sec.get("task_roles", {}) if isinstance(llm_sec, dict) else {}
        usage = _build_model_usage_index(task_roles if isinstance(task_roles, dict) else {})
        referencing_roles = usage.get(clean_id, [])
        if referencing_roles:
            return JSONResponse(
                status_code=409,
                content={
                    "status": "conflict",
                    "message": f"Model '{clean_id}' is referenced by active task roles and cannot be deleted.",
                    "in_use_by": referencing_roles,
                },
            )

        merged = copy.deepcopy(existing)
        del merged["llm"]["model_catalog"][clean_id]
        updated = await asyncio.to_thread(_persist_and_reload_sync, settings_path, merged)
        reloaded = config_mod.reload_runtime_components(updated, container=eff_container)
        refresh_active_chat_agents_settings(updated)

    await broadcast_live_event(
        "config_updated",
        {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "reason": f"Model removed from catalog: {clean_id}",
            "model_id": clean_id,
            "tier_models": extract_tier_models(updated),
            "task_roles": updated.get("llm", {}).get("task_roles", {}),
            "reloaded": reloaded,
        },
    )
    return ModelCatalogMutationResponse(
        status="success",
        model_id=clean_id,
        message=f"Model '{clean_id}' removed from llm.model_catalog.",
        reloaded=reloaded,
    )


@router.post("/models/test", response_model=ModelTestResponse, tags=["Config"])
@require_role(Role.ADMIN)
async def test_model_connection(
    payload: ModelTestRequest,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
) -> Any:
    """Run a short live connectivity & latency probe against a configured LLM model."""
    from monika.interfaces.dashboard.routes import config as config_mod

    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    dep_settings = resolve_container_dependency(eff_container, "settings", get_dashboard_dependency)
    fallback_settings = dep_settings if isinstance(dep_settings, dict) else {}

    try:
        result = await SettingsVaultService.test_model(
            model_id=payload.model_id,
            settings_path=config_mod._resolve_settings_path(),
            fallback_settings=fallback_settings,
            timeout_seconds=payload.timeout_seconds,
            runtime_ops=resolve_optional_container_port(eff_container, "settings_runtime_ops"),
        )
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"status": "error", "message": str(exc)})
    return ModelTestResponse(**result)


@router.patch("/task-roles/{role}", response_model=TaskRoleUpdateResponse, tags=["Config"])
@require_role(Role.ADMIN)
async def patch_task_role_config(
    role: str,
    payload: TaskRolePatchRequest,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
) -> Any:
    """Update a single canonical LLM task role with headroom validation, hot-reload, and live WS broadcast."""
    from monika.interfaces.dashboard.routes import config as config_mod

    raw_role = role.strip()
    canonical_role = resolve_canonical_task_role(raw_role, warn=False)
    if canonical_role not in _CANONICAL_ROLE_SET:
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": f"Unknown task role: {raw_role!r}"},
        )

    patch_fields = payload.model_dump(exclude_unset=True, exclude={"reason"})
    if not patch_fields:
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": "At least one task role field must be provided."},
        )

    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    settings_path = Path(config_mod._resolve_settings_path())

    ensure_infra_ports_registered()

    async with _SETTINGS_FILE_LOCK:
        existing = await asyncio.to_thread(_read_raw_yaml_sync, settings_path)
        merged = copy.deepcopy(existing)
        llm_sec = merged.setdefault("llm", {})
        task_roles = llm_sec.setdefault("task_roles", {})
        role_cfg = dict(task_roles.get(canonical_role) or {})
        for field_name, field_value in patch_fields.items():
            if field_value is None:
                role_cfg.pop(field_name, None)
            else:
                role_cfg[field_name] = field_value
        task_roles[canonical_role] = role_cfg

        # Anti-backdoor Model-to-Role Compatibility Guard (SSOT shared with switch_agent_model)
        slot_candidates: list[tuple[str, Any]] = []
        for field_name, field_value in patch_fields.items():
            if field_value is None:
                continue
            if field_name == "primary":
                slot_candidates.append(("primary", field_value))
            elif field_name.startswith("fallback") and isinstance(field_value, str):
                slot_candidates.append((field_name, field_value))
            elif field_name in ("fallback", "fallbacks") and isinstance(field_value, list):
                for idx, fb_item in enumerate(field_value):
                    if isinstance(fb_item, str):
                        slot_candidates.append((f"{field_name}[{idx}]", fb_item))
        for slot_name, candidate_model in slot_candidates:
            compat = validate_model_role_compatibility(
                str(candidate_model),
                canonical_role,
                slot=slot_name,
                settings=merged,
            )
            if not compat.ok:
                return JSONResponse(
                    status_code=422,
                    content={
                        "status": "compatibility_error",
                        "reason_code": compat.reason_code,
                        "message": compat.error or f"Model '{candidate_model}' incompatible with '{canonical_role}'.",
                        "role": canonical_role,
                        "slot": slot_name,
                    },
                )

        try:
            TradingAgentConfig.model_validate(merged)
        except Exception as exc:
            return JSONResponse(
                status_code=422,
                content={"status": "validation_error", "message": f"Task role config invalid: {exc}"},
            )

        headroom = validate_role_token_headroom(merged)
        role_conflicts = [c for c in headroom.get("conflicts", []) if c.get("role") == canonical_role]
        if not headroom.get("ok", True) or role_conflicts:
            return JSONResponse(
                status_code=422,
                content={
                    "status": "headroom_error",
                    "message": f"Token headroom invariant violated for role '{canonical_role}'.",
                    "errors": headroom.get("errors", []),
                    "conflicts": role_conflicts,
                },
            )

        written = await asyncio.to_thread(AtomicConfigWriter.write, settings_path, merged, create_backup=True)
        updated = await asyncio.to_thread(load_settings, str(written))
        reloaded = config_mod.reload_runtime_components(updated, container=eff_container)
        refresh_active_chat_agents_settings(updated)

    tier_models = extract_tier_models(updated)
    updated_role_cfg = dict(updated.get("llm", {}).get("task_roles", {}).get(canonical_role, role_cfg))
    await broadcast_live_event(
        "config_updated",
        {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "reason": payload.reason or f"Task role '{canonical_role}' updated",
            "updated_role": canonical_role,
            "tier_models": tier_models,
            "task_roles": updated.get("llm", {}).get("task_roles", {}),
            "reloaded": reloaded,
        },
    )
    return TaskRoleUpdateResponse(
        status="success",
        role=canonical_role,
        resolved_from=raw_role if raw_role != canonical_role else None,
        config=updated_role_cfg,
        tier_models=tier_models,
        reloaded=reloaded,
        message=f"Task role '{canonical_role}' updated and hot-reloaded.",
    )


__all__ = [
    "config_models_router",
    "delete_custom_model",
    "list_model_catalog",
    "patch_task_role_config",
    "router",
    "test_model_connection",
    "upsert_custom_model",
]
