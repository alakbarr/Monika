# ==============================================================================
# File: interfaces/dashboard/routes/_config_models_ops.py
# Description: Conversion, Indexing & Reload Helpers for Model/Provider Routes
# ==============================================================================

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
import copy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi.responses import JSONResponse
import yaml

from monika.application.bootstrap import ensure_infra_ports_registered
from monika.core.config.atomic_writer import AtomicConfigWriter
from monika.core.config.model_role_compatibility import validate_model_role_compatibility
from monika.core.config.role_profiles import ALL_TASK_ROLES, resolve_canonical_task_role
from monika.core.config.schemas import TradingAgentConfig
from monika.core.config.settings import load_settings
from monika.core.container import ServiceContainer
from monika.core.models.schema import (
    CapabilitiesSpec,
    CostTierType,
    DiscoveredModelEntry,
    ModelSpec,
    PricingSpec,
    ProviderSpec,
    RateLimitSpec,
    ReasoningSpec,
)
from monika.core.models.store import ModelCatalogSnapshot, ModelCatalogStore
from monika.domain.ports.runtime_ports import validate_role_token_headroom
from monika.interfaces.dashboard.routes.config_profiles import _SETTINGS_FILE_LOCK
from monika.interfaces.dashboard.routes.ws.agent_chat import extract_tier_models
from monika.interfaces.dashboard.schemas import (
    CustomModelCreateRequest,
    ModelCatalogEntryItem,
    ModelDiscoveryEntryItem,
    ModelDiscoveryResponse,
    ModelUpdateRequest,
    ProviderDiscoveryStatusItem,
    ProviderSpecItem,
    ProviderUpsertRequest,
    TaskRolePatchRequest,
    TaskRoleUpdateResponse,
)

_CANONICAL_ROLE_SET = frozenset(ALL_TASK_ROLES)

_COST_TIER_MAP: dict[str, CostTierType] = {
    "free": "free",
    "cheap": "cheap",
    "balanced": "balanced",
    "standard": "balanced",
    "paid": "balanced",
    "premium": "premium",
    "subscription": "subscription",
}
_YAML_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def read_raw_yaml_sync(settings_path: Path) -> Dict[str, Any]:
    if not settings_path.exists():
        return {}
    loaded = yaml.load(settings_path.read_text(encoding="utf-8"), Loader=_YAML_LOADER)
    return loaded if isinstance(loaded, dict) else {}


def extract_referenced_models(role_cfg: Any) -> set[str]:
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


def build_model_usage_index(task_roles: Dict[str, Any]) -> Dict[str, List[str]]:
    usage: Dict[str, List[str]] = {}
    for role_name, role_cfg in sorted(task_roles.items()):
        for model_id in extract_referenced_models(role_cfg):
            usage.setdefault(model_id, []).append(str(role_name))
    return usage


def build_provider_usage_index(
    models: Mapping[str, ModelSpec],
    model_usage: Mapping[str, List[str]],
) -> Dict[str, List[str]]:
    prov_roles: dict[str, set[str]] = {}
    for mid, mspec in models.items():
        roles = model_usage.get(mid)
        if roles:
            base_prov = mspec.provider.split("@", 1)[0].strip().lower()
            prov_roles.setdefault(base_prov, set()).update(roles)
    return {pid: sorted(rset) for pid, rset in prov_roles.items()}


def store_for_settings_path(settings_path: Path) -> ModelCatalogStore:
    global_store = ModelCatalogStore.get_instance()
    sibling_models = settings_path.parent / "models.yaml"
    if sibling_models.resolve() == global_store.resolve_active_path().resolve():
        return global_store
    return ModelCatalogStore(models_path=sibling_models)


def model_entry_from_spec(
    spec: ModelSpec,
    usage_index: Mapping[str, List[str]],
) -> ModelCatalogEntryItem:
    return ModelCatalogEntryItem(
        model_id=spec.id,
        provider=spec.provider,
        model_name=spec.wire_model,
        wire_model=spec.wire_model,
        display_name=spec.display_name,
        context_window=spec.capabilities.context_window,
        max_output_tokens=spec.capabilities.max_output_tokens,
        supports_tool_calling=bool(spec.capabilities.supports_tool_calling),
        supports_caching=bool(spec.capabilities.supports_caching),
        supports_vision=bool(spec.capabilities.supports_vision),
        supports_structured_output=bool(spec.capabilities.supports_structured_output),
        supports_json_mode=bool(spec.capabilities.supports_json_mode),
        supports_streaming=bool(spec.capabilities.supports_streaming),
        cost_tier=spec.cost_tier,
        default_thinking=spec.reasoning.default_effort if spec.reasoning.default_effort != "none" else None,
        deprecated=(spec.status != "active"),
        status=spec.status,
        source=spec.source,
        tier1_corroborated=bool(spec.tier1_corroborated),
        base_url=spec.base_url,
        api_key_env=spec.api_key_env,
        protocol=spec.protocol,
        aliases=list(spec.aliases),
        tags=list(spec.tags),
        pricing=spec.pricing.model_dump(mode="json"),
        reasoning=spec.reasoning.model_dump(mode="json"),
        capabilities=spec.capabilities.model_dump(mode="json"),
        rate_limits=spec.rate_limits.model_dump(mode="json", exclude_none=True),
        extra_headers=dict(spec.extra_headers),
        extra_body=dict(spec.extra_body),
        custom=(spec.source != "seed"),
        in_use_by=list(usage_index.get(spec.id, [])),
    )


def provider_item_from_dict(
    row: Mapping[str, Any],
    provider_usage: Mapping[str, List[str]],
) -> ProviderSpecItem:
    pid = str(row.get("id", ""))
    return ProviderSpecItem(
        id=pid,
        display_name=str(row.get("display_name") or pid),
        kind=str(row.get("kind") or "direct"),
        protocol=str(row.get("protocol") or "openai_chat"),
        api_style=str(row.get("api_style") or "openai_compatible"),
        enabled=bool(row.get("enabled", True)),
        base_url=row.get("base_url"),
        base_url_env=row.get("base_url_env"),
        allow_local_endpoint=bool(row.get("allow_local_endpoint", False)),
        auth_mode=str(row.get("auth_mode") or "api_key"),
        api_key_env=row.get("api_key_env"),
        fallback_api_key_envs=list(row.get("fallback_api_key_envs") or []),
        api_key_rotation=bool(row.get("api_key_rotation", False)),
        prefixes=list(row.get("prefixes") or []),
        probe_model=row.get("probe_model"),
        model_aliases=dict(row.get("model_aliases") or {}),
        default_headers=dict(row.get("default_headers") or {}),
        timeout_seconds=float(row.get("timeout_seconds") or 180.0),
        max_retries=int(row.get("max_retries") or 0),
        max_concurrent=row.get("max_concurrent"),
        default_context_window=int(row.get("default_context_window") or 32768),
        default_max_output_tokens=int(row.get("default_max_output_tokens") or 4096),
        streaming=dict(row.get("streaming") or {}),
        rate_limits=dict(row["rate_limits"]) if isinstance(row.get("rate_limits"), dict) else None,
        features=dict(row.get("features") or {}),
        discovery=dict(row.get("discovery") or {}),
        plan=row.get("plan"),
        transport=row.get("transport"),
        cli_path=row.get("cli_path"),
        zdr_only=row.get("zdr_only"),
        profiles=dict(row.get("profiles") or {}),
        model_count=int(row.get("model_count") or 0),
        discovery_status=row.get("discovery_status"),
        discovered_count=int(row.get("discovered_count") or 0),
        in_use_by=list(provider_usage.get(pid.lower(), [])),
    )


def build_model_spec_from_request(
    payload: CustomModelCreateRequest | ModelUpdateRequest,
    *,
    model_id: str,
    existing: Optional[ModelSpec] = None,
) -> ModelSpec:
    fset = payload.model_fields_set
    data: dict[str, Any] = (
        existing.model_dump(mode="python")
        if existing is not None
        else {
            "id": model_id,
            "wire_model": model_id,
            "source": "user",
            "capabilities": CapabilitiesSpec(context_window=32768, max_output_tokens=4096).model_dump(mode="python"),
            "reasoning": ReasoningSpec().model_dump(mode="python"),
            "pricing": PricingSpec().model_dump(mode="python"),
            "rate_limits": RateLimitSpec().model_dump(mode="python"),
        }
    )
    data["id"] = model_id
    if existing is None:
        data["source"] = "user"

    if payload.provider is not None:
        data["provider"] = payload.provider.strip()
    elif existing is None:
        raise ValueError("provider is required when registering a new model")

    wire = (payload.wire_model or payload.model_name or "").strip()
    if wire:
        data["wire_model"] = wire
    if payload.display_name is not None:
        data["display_name"] = payload.display_name.strip() or None

    if payload.cost_tier is not None:
        data["cost_tier"] = _COST_TIER_MAP.get(payload.cost_tier.strip().lower(), "balanced")

    caps = dict(data["capabilities"])
    for c_key, c_val in (
        ("context_window", payload.context_window),
        ("max_output_tokens", payload.max_output_tokens),
        ("supports_tool_calling", payload.supports_tool_calling),
        ("supports_caching", payload.supports_caching),
        ("supports_vision", payload.supports_vision),
        ("supports_structured_output", payload.supports_structured_output),
        ("supports_json_mode", payload.supports_json_mode),
        ("supports_streaming", payload.supports_streaming),
        ("wire_dialect", payload.wire_dialect),
    ):
        if c_val is not None:
            caps[c_key] = c_val
    data["capabilities"] = caps

    reas = dict(data["reasoning"])
    if payload.default_thinking is not None:
        dt = payload.default_thinking.strip().lower()
        reas["default_effort"] = dt
        reas["supported"] = dt != "none" and bool(dt)
    if payload.reasoning_style is not None:
        reas["style"] = payload.reasoning_style.strip().lower()
    if payload.reasoning_levels is not None:
        reas["supported_efforts"] = tuple(payload.reasoning_levels)
    data["reasoning"] = reas

    pricing = dict(data["pricing"])
    for p_key, p_val in (
        ("input_per_1m", payload.input_per_1m),
        ("output_per_1m", payload.output_per_1m),
        ("cached_read_per_1m", payload.cached_read_per_1m),
        ("is_free", payload.is_free),
        ("free_tier_eligible", payload.free_tier_eligible),
        ("billing_mode", payload.billing_mode),
    ):
        if p_val is not None:
            pricing[p_key] = p_val
    data["pricing"] = pricing

    for null_key, null_val in (
        ("base_url", payload.base_url),
        ("api_key_env", payload.api_key_env),
        ("protocol", payload.protocol),
    ):
        if null_key in fset:
            data[null_key] = null_val
    for col_key, col_val in (
        ("aliases", payload.aliases),
        ("tags", payload.tags),
        ("extra_headers", payload.extra_headers),
        ("extra_body", payload.extra_body),
        ("rate_limits", payload.rate_limits),
    ):
        if col_key in fset and col_val is not None:
            data[col_key] = col_val

    if payload.deprecated is True:
        data["status"] = "deprecated"
    elif payload.status is not None:
        data["status"] = payload.status.strip()
    elif payload.deprecated is False and "deprecated" in fset:
        data["status"] = "active"

    return ModelSpec.model_validate(data)


def build_model_spec_from_discovered(entry: DiscoveredModelEntry) -> ModelSpec:
    tier1_free = bool(entry.pricing.is_free or entry.pricing.billing_mode in ("free", "local", "subscription"))
    return ModelSpec(
        id=entry.id,
        provider=entry.provider,
        wire_model=entry.wire_model,
        display_name=entry.display_name,
        cost_tier="free" if tier1_free else "balanced",
        capabilities=entry.capabilities,
        reasoning=entry.reasoning,
        pricing=entry.pricing,
        rate_limits=entry.rate_limits,
        status="deprecated" if entry.deprecated else "active",
        source="discovered",
        tier1_corroborated=tier1_free,
    )


def build_provider_spec_payload(
    provider_id: str,
    payload: ProviderUpsertRequest,
    *,
    existing: Optional[ProviderSpec] = None,
) -> dict[str, Any]:
    clean_id = provider_id.strip().lower()
    data: dict[str, Any] = existing.model_dump(mode="python") if existing is not None else {"id": clean_id}
    patch = payload.model_dump(exclude_unset=True, exclude_none=True)
    data.update(patch)
    data["id"] = clean_id
    if not data.get("display_name"):
        data["display_name"] = clean_id
    return data


def build_discovery_response(
    snap: ModelCatalogSnapshot,
    *,
    diff_summary: Optional[Dict[str, Any]] = None,
) -> ModelDiscoveryResponse:
    providers_out: dict[str, ProviderDiscoveryStatusItem] = {}
    total = 0
    for pid, rec in sorted(snap.discovery.providers.items()):
        entries: list[ModelDiscoveryEntryItem] = []
        for m in rec.models:
            entries.append(
                ModelDiscoveryEntryItem(
                    id=m.id,
                    provider=m.provider,
                    wire_model=m.wire_model,
                    display_name=m.display_name,
                    context_window=m.capabilities.context_window,
                    max_output_tokens=m.capabilities.max_output_tokens,
                    supports_tool_calling=m.capabilities.supports_tool_calling,
                    supports_vision=m.capabilities.supports_vision,
                    supports_caching=m.capabilities.supports_caching,
                    supports_structured_output=m.capabilities.supports_structured_output,
                    input_per_1m=m.pricing.input_per_1m,
                    output_per_1m=m.pricing.output_per_1m,
                    is_free=m.pricing.is_free,
                    free_tier_eligible=m.pricing.free_tier_eligible,
                    billing_mode=m.pricing.billing_mode,
                    already_in_catalog=(m.id in snap.document.models),
                    deprecated=m.deprecated,
                    wire_dialect=m.capabilities.wire_dialect,
                    reasoning_style=m.reasoning.style if m.reasoning.style != "none" else None,
                    source_kind=m.source_kind,
                )
            )
        total += len(entries)
        providers_out[pid] = ProviderDiscoveryStatusItem(
            provider_id=pid,
            status=rec.status,
            error=rec.error,
            fetched_at=rec.fetched_at,
            model_count=len(entries),
            models=entries,
        )
    return ModelDiscoveryResponse(
        status="success",
        discovery_version=snap.discovery_version,
        total_discovered=total,
        providers=providers_out,
        diff_summary=dict(diff_summary or {}),
    )


async def execute_task_role_patch(
    *,
    role: str,
    payload: TaskRolePatchRequest,
    eff_container: ServiceContainer,
    resolve_settings_path_fn: Callable[[], Any],
    reload_runtime_fn: Callable[..., Any],
    store_for_settings_path_fn: Callable[[Path], ModelCatalogStore],
    refresh_chat_agents_fn: Callable[[dict[str, Any]], Any],
    broadcast_event_fn: Callable[[str, dict[str, Any]], Awaitable[Any]],
) -> Any:
    """Validate, atomically persist, hot-reload, and broadcast a single task-role patch."""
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

    settings_path = Path(resolve_settings_path_fn())
    ensure_infra_ports_registered()

    async with _SETTINGS_FILE_LOCK:
        existing = await asyncio.to_thread(read_raw_yaml_sync, settings_path)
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

        slot_candidates: list[tuple[str, Any]] = []
        for field_name, field_value in patch_fields.items():
            if field_value is None:
                continue
            if field_name == "primary":
                slot_candidates.append(("primary", field_value))
            elif field_name == "fallbacks":
                for idx, fb_item in enumerate(field_value):
                    slot_candidates.append((f"fallbacks[{idx}]", fb_item))
            elif field_name.startswith("fallback"):
                slot_candidates.append((field_name, field_value))
        local_static_catalog: dict[str, dict[str, Any]] | None = None
        if slot_candidates:
            target_store = store_for_settings_path_fn(settings_path)
            if target_store is not ModelCatalogStore.get_instance():
                snap_models = target_store.get_snapshot().document.models
                local_static_catalog = {
                    mid: {"provider": ms.provider, **ms.capabilities.model_dump(mode="python")}
                    for mid, ms in snap_models.items()
                }
        for slot_name, candidate_model in slot_candidates:
            compat = validate_model_role_compatibility(
                str(candidate_model),
                canonical_role,
                slot=slot_name,
                settings=merged,
                static_catalog=local_static_catalog,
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
        reloaded = reload_runtime_fn(updated, container=eff_container)
        refresh_chat_agents_fn(updated)

    tier_models = extract_tier_models(updated)
    updated_role_cfg = dict(updated.get("llm", {}).get("task_roles", {}).get(canonical_role, role_cfg))
    await broadcast_event_fn(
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
