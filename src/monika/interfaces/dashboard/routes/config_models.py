# ==============================================================================
# File: interfaces/dashboard/routes/config_models.py
# Description: Model & Provider Catalog CRUD, Discovery & Task-Role Endpoints
# ==============================================================================

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import re
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import JSONResponse

from monika.application.bootstrap import ensure_infra_ports_registered
from monika.application.services._model_catalog_ops import (
    CatalogConflictError,
    CatalogNotFoundError,
    CatalogValidationError,
)
from monika.application.services.model_catalog_service import ModelCatalogService
from monika.application.services.settings_vault_service import SettingsVaultService
from monika.core.config.schemas import TradingAgentConfig
from monika.core.config.settings import load_settings
from monika.core.container import ServiceContainer
from monika.core.models.schema import RESERVED_MODEL_IDS, VALID_PROVIDER_ID_RE
from monika.core.models.store import ModelCatalogStore
from monika.interfaces.dashboard.rbac import Role, require_role, require_role_dep
from monika.interfaces.dashboard.routes._config_models_ops import (
    build_discovery_response,
    build_model_spec_from_discovered,
    build_model_spec_from_request,
    build_model_usage_index,
    build_provider_spec_payload,
    build_provider_usage_index,
    execute_task_role_patch,
    extract_referenced_models,
    model_entry_from_spec,
    provider_item_from_dict,
    read_raw_yaml_sync,
    store_for_settings_path,
)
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
    ModelDiscoverTriggerRequest,
    ModelDiscoveryResponse,
    ModelImportRequest,
    ModelImportResponse,
    ModelTestRequest,
    ModelTestResponse,
    ModelUpdateRequest,
    ProviderDetailResponse,
    ProviderListResponse,
    ProviderMutationResponse,
    ProviderProbeRequest,
    ProviderProbeResponse,
    ProviderUpsertRequest,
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
_OPTIONAL_BODY_DEP = Body(default=None)

_read_raw_yaml_sync = read_raw_yaml_sync
_extract_referenced_models = extract_referenced_models
_build_model_usage_index = build_model_usage_index
_store_for_settings_path = store_for_settings_path


async def _reload_and_broadcast(
    *,
    settings_path: Path,
    eff_container: ServiceContainer,
    config_mod: Any,
    reason: str,
    event_extra: Dict[str, Any],
) -> bool:
    updated = await asyncio.to_thread(load_settings, str(settings_path)) if settings_path.is_file() else {}
    reloaded = config_mod.reload_runtime_components(updated, container=eff_container)
    refresh_active_chat_agents_settings(updated)
    await broadcast_live_event(
        "config_updated",
        {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "reason": reason,
            "tier_models": extract_tier_models(updated),
            "task_roles": updated.get("llm", {}).get("task_roles", {}),
            "reloaded": reloaded,
            **event_extra,
        },
    )
    return bool(reloaded)


@router.get("/models", response_model=ModelCatalogResponse, tags=["Config"])
@require_role(Role.VIEWER)
async def list_model_catalog(
    request: Request,
    provider: Optional[str] = None,
    status: Optional[str] = None,
    q: Optional[str] = None,
    tag: Optional[str] = None,
    container: ServiceContainer = _CONTAINER_DEP,
) -> ModelCatalogResponse:
    """List configured LLM models in UDMC catalog with optional filters and active role usage."""
    from monika.interfaces.dashboard.routes import config as config_mod

    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    settings_path = config_mod._resolve_settings_path()
    s_path = Path(settings_path)

    if os.path.exists(settings_path):
        settings = await asyncio.to_thread(load_settings, settings_path)
    else:
        dep_settings = resolve_container_dependency(eff_container, "settings", get_dashboard_dependency)
        settings = dep_settings if isinstance(dep_settings, dict) else {}

    llm_cfg = settings.get("llm", {}) if isinstance(settings, dict) else {}
    task_roles = llm_cfg.get("task_roles", {}) if isinstance(llm_cfg, dict) else {}
    usage_index = build_model_usage_index(task_roles if isinstance(task_roles, dict) else {})

    items: List[ModelCatalogEntryItem] = []
    if not os.path.exists(settings_path) and isinstance(llm_cfg, dict) and "model_catalog" in llm_cfg:
        catalog = llm_cfg.get("model_catalog") or {}
        providers_cfg = llm_cfg.get("providers") or {}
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
        return ModelCatalogResponse(status="success", count=len(items), providers=providers, models=items)

    snap = store_for_settings_path(s_path).get_snapshot()
    prov_f = provider.strip().lower() if provider else ""
    status_f = status.strip().lower() if status else ""
    tag_f = tag.strip().lower() if tag else ""
    q_f = q.strip().lower() if q else ""

    for model_id in sorted(snap.document.models.keys()):
        spec = snap.document.models[model_id]
        base_prov = spec.provider.split("@", 1)[0].strip().lower()
        if prov_f and base_prov != prov_f:
            continue
        if status_f and spec.status != status_f:
            continue
        if tag_f and tag_f not in {t.strip().lower() for t in spec.tags}:
            continue
        if (
            q_f
            and q_f not in spec.id.lower()
            and q_f not in (spec.display_name or "").lower()
            and q_f not in spec.wire_model.lower()
        ):
            continue
        items.append(model_entry_from_spec(spec, usage_index))

    return ModelCatalogResponse(
        status="success",
        count=len(items),
        providers=sorted(snap.document.providers.keys()),
        models=items,
    )


@router.get("/models/discovery", response_model=ModelDiscoveryResponse, tags=["Config"])
@require_role(Role.VIEWER)
async def list_model_discovery(request: Request) -> ModelDiscoveryResponse:
    """Return latest upstream discovered model snapshot across providers, routers & harnesses."""
    from monika.interfaces.dashboard.routes import config as config_mod

    s_path = Path(config_mod._resolve_settings_path())
    snap = store_for_settings_path(s_path).get_snapshot()
    return build_discovery_response(snap)


@router.post("/models/discover", response_model=ModelDiscoveryResponse, tags=["Config"])
@require_role(Role.ADMIN)
async def discover_models(
    request: Request,
    payload: Optional[ModelDiscoverTriggerRequest] = _OPTIONAL_BODY_DEP,
) -> ModelDiscoveryResponse:
    """Trigger live discovery probes across all or selected providers/routers/harnesses."""
    from monika.interfaces.dashboard.routes import config as config_mod

    ensure_infra_ports_registered()
    req = payload or ModelDiscoverTriggerRequest()
    settings_path = Path(config_mod._resolve_settings_path())
    target_store = store_for_settings_path(settings_path)
    diff = await ModelCatalogService.sync_providers(
        provider_ids=req.provider_ids,
        include_cli=req.include_cli,
        timeout=req.timeout_seconds,
        store=target_store,
        settings_path=settings_path,
    )
    snap = target_store.get_snapshot()
    return build_discovery_response(snap, diff_summary=diff)


@router.post("/models/import", response_model=ModelImportResponse, tags=["Config"])
@require_role(Role.ADMIN)
async def import_models(
    payload: ModelImportRequest,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
) -> Any:
    """Bulk-import discovered or custom models into `models.yaml` with live hot-reload."""
    from monika.interfaces.dashboard.routes import config as config_mod

    if not payload.model_ids and not payload.models:
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": "Provide at least one model_id or model specification."},
        )

    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    settings_path = Path(config_mod._resolve_settings_path())
    target_store = store_for_settings_path(settings_path)

    imported: list[str] = []
    skipped: list[str] = []
    errors: list[dict[str, str]] = []

    async with _SETTINGS_FILE_LOCK:
        snap = target_store.get_snapshot()
        for raw_id in payload.model_ids:
            clean_id = raw_id.strip()
            if clean_id in snap.document.models:
                skipped.append(clean_id)
                continue
            disc = snap.discovered_index.get(clean_id.lower())
            if disc is None:
                errors.append({"model_id": clean_id, "error": "Not found in discovery catalog."})
                continue
            try:
                spec = build_model_spec_from_discovered(disc)
                await ModelCatalogService.upsert_model(spec, store=target_store, settings_path=settings_path)
                imported.append(spec.id)
            except (CatalogValidationError, CatalogNotFoundError, ValueError) as exc:
                errors.append({"model_id": clean_id, "error": str(exc)})

        for req_item in payload.models:
            clean_id = req_item.model_id.strip()
            try:
                spec = build_model_spec_from_request(req_item, model_id=clean_id)
                await ModelCatalogService.upsert_model(spec, store=target_store, settings_path=settings_path)
                imported.append(spec.id)
            except (CatalogValidationError, CatalogNotFoundError, ValueError) as exc:
                errors.append({"model_id": clean_id, "error": str(exc)})

        reloaded = False
        if imported:
            reloaded = await _reload_and_broadcast(
                settings_path=settings_path,
                eff_container=eff_container,
                config_mod=config_mod,
                reason=f"Imported {len(imported)} model(s) into catalog",
                event_extra={"imported_models": imported},
            )

    return ModelImportResponse(
        status="success" if not errors or imported else "error",
        imported=imported,
        skipped=skipped,
        errors=errors,
        count=len(imported),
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


async def _upsert_model_route_impl(
    *,
    model_id: str,
    payload: CustomModelCreateRequest | ModelUpdateRequest,
    eff_container: ServiceContainer,
    config_mod: Any,
    merge_existing: bool,
) -> Any:
    if model_id.lower() in RESERVED_MODEL_IDS or not _VALID_MODEL_ID_RE.match(model_id):
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": f"Invalid model_id format: {model_id!r}"},
        )

    settings_path = Path(config_mod._resolve_settings_path())
    target_store = store_for_settings_path(settings_path)

    try:
        async with _SETTINGS_FILE_LOCK:
            if settings_path.is_file():
                existing_cfg = await asyncio.to_thread(read_raw_yaml_sync, settings_path)
                TradingAgentConfig.model_validate(existing_cfg)
            existing_spec = target_store.get_snapshot().document.models.get(model_id) if merge_existing else None
            spec = build_model_spec_from_request(payload, model_id=model_id, existing=existing_spec)
            await ModelCatalogService.upsert_model(spec, store=target_store, settings_path=settings_path)
            reloaded = await _reload_and_broadcast(
                settings_path=settings_path,
                eff_container=eff_container,
                config_mod=config_mod,
                reason=f"Model catalog updated: {model_id}",
                event_extra={"model_id": model_id},
            )
    except (CatalogValidationError, CatalogNotFoundError, Exception) as exc:
        logger.warning("[ConfigModels] Failed saving model %s: %s", model_id, exc)
        return JSONResponse(
            status_code=422,
            content={"status": "validation_error", "message": f"Model catalog validation failed: {exc}"},
        )

    return ModelCatalogMutationResponse(
        status="success",
        model_id=model_id,
        message=f"Model '{model_id}' saved to models.yaml.",
        reloaded=reloaded,
    )


@router.post("/models", response_model=ModelCatalogMutationResponse, tags=["Config"])
@require_role(Role.ADMIN)
async def upsert_custom_model(
    payload: CustomModelCreateRequest,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
) -> Any:
    """Register or update a model entry in `models.yaml` with live hot-reload."""
    from monika.interfaces.dashboard.routes import config as config_mod

    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    return await _upsert_model_route_impl(
        model_id=payload.model_id.strip(),
        payload=payload,
        eff_container=eff_container,
        config_mod=config_mod,
        merge_existing=False,
    )


@router.put("/models/{model_id:path}", response_model=ModelCatalogMutationResponse, tags=["Config"])
@require_role(Role.ADMIN)
async def update_custom_model(
    model_id: str,
    payload: ModelUpdateRequest,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
) -> Any:
    """Update (or upsert) an existing model entry identified by slash/colon canonical ID."""
    from monika.interfaces.dashboard.routes import config as config_mod

    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    return await _upsert_model_route_impl(
        model_id=model_id.strip(),
        payload=payload,
        eff_container=eff_container,
        config_mod=config_mod,
        merge_existing=True,
    )


@router.delete("/models/{model_id:path}", response_model=ModelCatalogMutationResponse, tags=["Config"])
@require_role(Role.ADMIN)
async def delete_custom_model(
    model_id: str,
    request: Request,
    replace_with: Optional[str] = None,
    container: ServiceContainer = _CONTAINER_DEP,
) -> Any:
    """Remove a model (with optional atomic `replace_with` migration; HTTP 409 if in use without replacement)."""
    from monika.interfaces.dashboard.routes import config as config_mod

    clean_id = model_id.strip()
    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    settings_path = Path(config_mod._resolve_settings_path())
    target_store = store_for_settings_path(settings_path)

    try:
        async with _SETTINGS_FILE_LOCK:
            delete_res = await ModelCatalogService.delete_model(
                clean_id,
                replace_with=replace_with,
                store=target_store,
                settings_path=settings_path,
            )
            reloaded = await _reload_and_broadcast(
                settings_path=settings_path,
                eff_container=eff_container,
                config_mod=config_mod,
                reason=f"Model removed from catalog: {clean_id}",
                event_extra={"model_id": clean_id, "replaced_with": delete_res.get("replaced_with")},
            )
    except CatalogNotFoundError:
        return JSONResponse(
            status_code=404,
            content={"status": "not_found", "message": f"Model '{clean_id}' not found in model catalog."},
        )
    except CatalogConflictError as exc:
        in_use_by = sorted({ref.get("role", "") for ref in exc.references if ref.get("role")})
        return JSONResponse(
            status_code=409,
            content={
                "status": "conflict",
                "message": f"Model '{clean_id}' is referenced by active task roles and cannot be deleted.",
                "in_use_by": in_use_by,
            },
        )
    except CatalogValidationError as exc:
        return JSONResponse(
            status_code=422,
            content={"status": "validation_error", "message": str(exc)},
        )

    return ModelCatalogMutationResponse(
        status="success",
        model_id=delete_res["deleted"],
        message=f"Model '{clean_id}' removed from models.yaml.",
        reloaded=reloaded,
        replaced_with=delete_res.get("replaced_with"),
        updated_references=list(delete_res.get("updated_references") or []),
    )


@router.get("/providers", response_model=ProviderListResponse, tags=["Config"])
@require_role(Role.VIEWER)
async def list_providers(
    request: Request,
    include_disabled: bool = True,
) -> ProviderListResponse:
    """List all configured providers, routers, and harnesses with model & role usage counts."""
    from monika.interfaces.dashboard.routes import config as config_mod

    settings_path = Path(config_mod._resolve_settings_path())
    target_store = store_for_settings_path(settings_path)
    settings = await asyncio.to_thread(load_settings, str(settings_path)) if settings_path.is_file() else {}
    task_roles = settings.get("llm", {}).get("task_roles", {}) if isinstance(settings.get("llm"), dict) else {}
    model_usage = build_model_usage_index(task_roles if isinstance(task_roles, dict) else {})
    snap = target_store.get_snapshot()
    prov_usage = build_provider_usage_index(snap.document.models, model_usage)
    rows = ModelCatalogService.list_providers(include_disabled=include_disabled, store=target_store)
    items = [provider_item_from_dict(r, prov_usage) for r in rows]
    return ProviderListResponse(status="success", count=len(items), providers=items)


@router.get("/providers/{provider_id}", response_model=ProviderDetailResponse, tags=["Config"])
@require_role(Role.VIEWER)
async def get_provider_detail(
    provider_id: str,
    request: Request,
) -> Any:
    """Return full configuration and usage details for a single provider."""
    from monika.interfaces.dashboard.routes import config as config_mod

    settings_path = Path(config_mod._resolve_settings_path())
    target_store = store_for_settings_path(settings_path)
    rows = {r["id"]: r for r in ModelCatalogService.list_providers(include_disabled=True, store=target_store)}
    clean_id = provider_id.strip().lower()
    if clean_id not in rows:
        return JSONResponse(
            status_code=404,
            content={"status": "not_found", "message": f"Unknown provider '{provider_id}'."},
        )
    settings = await asyncio.to_thread(load_settings, str(settings_path)) if settings_path.is_file() else {}
    task_roles = settings.get("llm", {}).get("task_roles", {}) if isinstance(settings.get("llm"), dict) else {}
    model_usage = build_model_usage_index(task_roles if isinstance(task_roles, dict) else {})
    prov_usage = build_provider_usage_index(target_store.get_snapshot().document.models, model_usage)
    return ProviderDetailResponse(status="success", provider=provider_item_from_dict(rows[clean_id], prov_usage))


async def _upsert_provider_impl(
    *,
    provider_id: str,
    payload: ProviderUpsertRequest,
    eff_container: ServiceContainer,
    config_mod: Any,
    merge_existing: bool,
) -> Any:
    clean_id = provider_id.strip().lower()
    if not VALID_PROVIDER_ID_RE.fullmatch(clean_id):
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": f"Invalid provider_id format: {provider_id!r}"},
        )
    settings_path = Path(config_mod._resolve_settings_path())
    target_store = store_for_settings_path(settings_path)
    try:
        async with _SETTINGS_FILE_LOCK:
            existing_spec = target_store.get_snapshot().provider_index.get(clean_id) if merge_existing else None
            spec_payload = build_provider_spec_payload(clean_id, payload, existing=existing_spec)
            saved = await ModelCatalogService.upsert_provider(
                spec_payload,
                caller_is_llm=False,
                store=target_store,
                settings_path=settings_path,
            )
            reloaded = await _reload_and_broadcast(
                settings_path=settings_path,
                eff_container=eff_container,
                config_mod=config_mod,
                reason=f"Provider updated: {saved.id}",
                event_extra={"provider_id": saved.id},
            )
    except CatalogValidationError as exc:
        return JSONResponse(
            status_code=422,
            content={"status": "validation_error", "message": str(exc)},
        )
    return ProviderMutationResponse(
        status="success",
        provider_id=saved.id,
        message=f"Provider '{saved.id}' saved to models.yaml.",
        reloaded=reloaded,
    )


@router.post("/providers", response_model=ProviderMutationResponse, tags=["Config"])
@require_role(Role.ADMIN)
async def create_or_upsert_provider(
    payload: ProviderUpsertRequest,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
) -> Any:
    """Register or replace a provider/router/harness configuration in `models.yaml`."""
    from monika.interfaces.dashboard.routes import config as config_mod

    if not payload.id or not payload.id.strip():
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": "provider id is required."},
        )
    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    return await _upsert_provider_impl(
        provider_id=payload.id,
        payload=payload,
        eff_container=eff_container,
        config_mod=config_mod,
        merge_existing=False,
    )


@router.put("/providers/{provider_id}", response_model=ProviderMutationResponse, tags=["Config"])
@require_role(Role.ADMIN)
async def update_provider(
    provider_id: str,
    payload: ProviderUpsertRequest,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
) -> Any:
    """Update (or create) a provider/router/harness entry identified by `provider_id`."""
    from monika.interfaces.dashboard.routes import config as config_mod

    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    return await _upsert_provider_impl(
        provider_id=provider_id,
        payload=payload,
        eff_container=eff_container,
        config_mod=config_mod,
        merge_existing=True,
    )


@router.delete("/providers/{provider_id}", response_model=ProviderMutationResponse, tags=["Config"])
@require_role(Role.ADMIN)
async def delete_provider_route(
    provider_id: str,
    request: Request,
    force_cascade: bool = False,
    container: ServiceContainer = _CONTAINER_DEP,
) -> Any:
    """Delete an unused provider (HTTP 409 if catalog models or task roles still reference it)."""
    from monika.interfaces.dashboard.routes import config as config_mod

    clean_id = provider_id.strip().lower()
    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    settings_path = Path(config_mod._resolve_settings_path())
    target_store = store_for_settings_path(settings_path)
    try:
        async with _SETTINGS_FILE_LOCK:
            del_res = await ModelCatalogService.delete_provider(
                clean_id,
                force_cascade=force_cascade,
                store=target_store,
                settings_path=settings_path,
            )
            reloaded = await _reload_and_broadcast(
                settings_path=settings_path,
                eff_container=eff_container,
                config_mod=config_mod,
                reason=f"Provider deleted: {clean_id}",
                event_extra={"provider_id": clean_id},
            )
    except CatalogNotFoundError:
        return JSONResponse(
            status_code=404,
            content={"status": "not_found", "message": f"Provider '{clean_id}' not found."},
        )
    except CatalogConflictError as exc:
        in_use_by = sorted({ref.get("role", "") for ref in exc.references if ref.get("role")})
        return JSONResponse(
            status_code=409,
            content={
                "status": "conflict",
                "message": str(exc),
                "in_use_by": in_use_by,
                "references": list(exc.references),
            },
        )
    return ProviderMutationResponse(
        status="success",
        provider_id=del_res["deleted_provider"],
        message=f"Provider '{clean_id}' removed from models.yaml.",
        cascade_deleted_models=list(del_res.get("cascade_deleted_models") or []),
        reloaded=reloaded,
    )


@router.post("/providers/{provider_id}/test", response_model=ProviderProbeResponse, tags=["Config"])
@require_role(Role.ADMIN)
async def test_provider_connection(
    provider_id: str,
    request: Request,
    payload: Optional[ProviderProbeRequest] = _OPTIONAL_BODY_DEP,
) -> Any:
    """Run live discovery connectivity test against a single configured provider."""
    from monika.interfaces.dashboard.routes import config as config_mod

    ensure_infra_ports_registered()
    clean_id = provider_id.strip().lower()
    settings_path = Path(config_mod._resolve_settings_path())
    target_store = store_for_settings_path(settings_path)
    try:
        ModelCatalogService.get_provider(clean_id, store=target_store)
    except CatalogNotFoundError:
        return JSONResponse(
            status_code=404,
            content={"status": "not_found", "message": f"Provider '{provider_id}' not found."},
        )

    req = payload or ProviderProbeRequest()
    await ModelCatalogService.sync_providers(
        provider_ids=[clean_id],
        include_cli=True,
        timeout=req.timeout_seconds,
        store=target_store,
        settings_path=settings_path,
    )
    snap = target_store.get_snapshot()
    rec = snap.discovery.providers.get(clean_id)
    ok = rec is not None and rec.status == "ok"
    return ProviderProbeResponse(
        status="success",
        provider_id=clean_id,
        ok=ok,
        probe_status=rec.status if rec is not None else "error",
        fetched_at=rec.fetched_at if rec is not None else None,
        discovered_count=len(rec.models) if rec is not None else 0,
        error=rec.error if rec is not None else None,
        reloaded=False,
    )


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

    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    return await execute_task_role_patch(
        role=role,
        payload=payload,
        eff_container=eff_container,
        resolve_settings_path_fn=config_mod._resolve_settings_path,
        reload_runtime_fn=config_mod.reload_runtime_components,
        store_for_settings_path_fn=store_for_settings_path,
        refresh_chat_agents_fn=refresh_active_chat_agents_settings,
        broadcast_event_fn=broadcast_live_event,
    )


__all__ = [
    "config_models_router",
    "create_or_upsert_provider",
    "delete_custom_model",
    "delete_provider_route",
    "discover_models",
    "get_provider_detail",
    "import_models",
    "list_model_catalog",
    "list_model_discovery",
    "list_providers",
    "patch_task_role_config",
    "router",
    "test_model_connection",
    "test_provider_connection",
    "update_custom_model",
    "update_provider",
    "upsert_custom_model",
]
