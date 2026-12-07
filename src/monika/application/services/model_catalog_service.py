# ==============================================================================
# File: application/services/model_catalog_service.py
# ==============================================================================

"""
Unified Application Gateway for 24/7 Dynamic AI Model & Provider Management.

All Web UI, CLI, Telegram, AI Grounding/HITL, and Scheduler mutations flow
through `ModelCatalogService`, enforcing:
  - Unified cross-process OS + asyncio task locking (`config_file_lock`)
  - First-write atomic bootstrap from `config/models.seed.yaml`
  - SSRF + LLM-only credential + host-binding + header safety invariants
  - Fail-closed role deletion guard + crash-safe 2-phase Replace & Delete
  - Tier-1 corroborated free-billing enforcement against LLM spoofing
  - Live snapshot hot-reload + WebSocket event broadcast without downtime
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
import copy
import logging
from pathlib import Path
from typing import Any, Optional

from monika.application.bootstrap import resolve_port
from monika.application.services._model_catalog_ops import (
    _TASK_SLOTS,
    CatalogConflictError,
    CatalogNotFoundError,
    CatalogValidationError,
    build_snapshot_from_doc,
    check_role_assignment_compatible,
    compute_discovery_diff,
    enforce_model_grounding_security,
    find_model_role_references,
    load_or_bootstrap_models_doc,
    load_settings_raw_dict,
    persist_discovery_doc,
    persist_models_doc,
    persist_settings_raw_dict,
    resolve_catalog_paths,
)
from monika.core.config.file_lock import config_file_lock
from monika.core.models.resolver import resolve_model_entry
from monika.core.models.schema import (
    CapabilitiesSpec,
    DiscoveredCatalogDocument,
    DiscoveredModelEntry as SchemaDiscoveredModelEntry,
    ModelCatalogDocument,
    ModelSpec,
    PricingSpec,
    ProviderDiscoveryRecord,
    ProviderSpec,
    ProviderTransportRateLimits,
    ReasoningSpec,
    validate_model_for_caller,
    validate_provider_for_caller,
)
from monika.core.models.store import ModelCatalogStore
from monika.core.streaming.live_event_hub import broadcast_live_event
from monika.domain.ports.model_discovery_port import (
    DiscoveredModelEntry as PortDiscoveredModelEntry,
    ModelDiscoveryPort,
    ModelProbeResult,
    ProviderDiscoveryResult,
)

logger = logging.getLogger("Monika.Application.ModelCatalogService")


async def _emit_live_catalog_event(event_type: str, payload: dict[str, Any]) -> None:
    try:
        await broadcast_live_event(event_type, payload)
    except Exception as exc:
        logger.debug("Live catalog event broadcast skipped (%s): %s", event_type, exc)


def _port_entry_to_schema(entry: PortDiscoveredModelEntry) -> SchemaDiscoveredModelEntry:
    style = entry.reasoning_style if entry.reasoning_style in ("none", "effort", "budget", "toggle") else "none"
    bmode = entry.billing_mode if entry.billing_mode in ("per_token", "free", "subscription", "local") else "per_token"
    return SchemaDiscoveredModelEntry(
        id=entry.id,
        provider=entry.provider,
        wire_model=entry.wire_model,
        display_name=entry.display_name,
        capabilities=CapabilitiesSpec(
            context_window=entry.context_window,
            max_output_tokens=entry.max_output_tokens,
            supports_tool_calling=entry.supports_tool_calling,
            supports_structured_output=entry.supports_structured_output,
            supports_json_mode=entry.supports_json_mode,
            supports_streaming=entry.supports_streaming,
            supports_vision=entry.supports_vision,
            supports_audio=entry.supports_audio,
            supports_caching=entry.supports_caching,
            zdr=entry.zdr,
            wire_dialect=entry.wire_dialect
            if entry.wire_dialect
            in (
                "chat-completions",
                "responses",
                "messages",
                "generate-content",
                "systemone",
            )
            else None,
        ),
        reasoning=ReasoningSpec(
            supported=entry.supports_reasoning,
            style=style,
            supported_efforts=entry.supported_efforts,
            default_effort=entry.default_effort,
            reasoning_field=entry.reasoning_field,
        ),
        pricing=PricingSpec(
            is_free=entry.is_free,
            free_tier_eligible=entry.free_tier_eligible,
            billing_mode=bmode,
            input_per_1m=entry.input_per_1m,
            output_per_1m=entry.output_per_1m,
            cached_read_per_1m=entry.cached_read_per_1m,
        ),
        zdr=entry.zdr,
        deprecated=entry.deprecated,
        source_kind=entry.source_kind,
    )


class ModelCatalogService:
    """Async transactional facade for dynamic AI model/provider CRUD, sync, grounding, & role assignment."""

    @staticmethod
    def list_providers(
        *,
        include_disabled: bool = True,
        store: Optional[ModelCatalogStore] = None,
    ) -> list[dict[str, Any]]:
        snap = (store or ModelCatalogStore.get_instance()).get_snapshot()
        counts: dict[str, int] = {}
        for m in snap.document.models.values():
            bp = m.provider.split("@", 1)[0].strip().lower()
            counts[bp] = counts.get(bp, 0) + 1
        out: list[dict[str, Any]] = []
        for pid in sorted(snap.document.providers):
            pspec = snap.document.providers[pid]
            if not include_disabled and not pspec.enabled:
                continue
            row = pspec.model_dump(mode="json")
            row["model_count"] = counts.get(pid, 0)
            disc_rec = snap.discovery.providers.get(pid)
            row["discovery_status"] = disc_rec.status if disc_rec else None
            row["discovered_count"] = len(disc_rec.models) if disc_rec else 0
            out.append(row)
        return out

    @staticmethod
    def get_provider(
        provider_id: str,
        *,
        store: Optional[ModelCatalogStore] = None,
    ) -> ProviderSpec:
        clean = provider_id.strip().lower()
        snap = (store or ModelCatalogStore.get_instance()).get_snapshot()
        pspec = snap.provider_index.get(clean)
        if pspec is None:
            raise CatalogNotFoundError(f"Unknown provider '{provider_id}'")
        return pspec

    @classmethod
    async def upsert_provider(
        cls,
        payload: ProviderSpec | Mapping[str, Any],
        *,
        caller_is_llm: bool = False,
        store: Optional[ModelCatalogStore] = None,
        settings_path: Optional[Path | str] = None,
    ) -> ProviderSpec:
        target_store = store or ModelCatalogStore.get_instance()
        try:
            candidate = payload if isinstance(payload, ProviderSpec) else ProviderSpec.model_validate(dict(payload))
            validated = validate_provider_for_caller(candidate, caller_is_llm=caller_is_llm)
        except Exception as exc:
            raise CatalogValidationError(str(exc)) from exc

        models_path, seed_path, _, _ = resolve_catalog_paths(store=target_store, settings_path=settings_path)
        async with config_file_lock(models_path.parent):

            def _apply_sync() -> ProviderSpec:
                doc = load_or_bootstrap_models_doc(models_path, seed_path)
                providers = dict(doc.providers)
                providers[validated.id] = validated
                updated_doc = ModelCatalogDocument(
                    schema_version=doc.schema_version,
                    providers=providers,
                    models=doc.models,
                )
                persist_models_doc(models_path, updated_doc)
                return validated

            saved = await asyncio.to_thread(_apply_sync)

        snap = target_store.reload_active()
        await _emit_live_catalog_event(
            "model_catalog_updated",
            {"action": "upsert_provider", "provider_id": saved.id, "active_version": snap.active_version},
        )
        return saved

    @classmethod
    async def delete_provider(
        cls,
        provider_id: str,
        *,
        force_cascade: bool = False,
        store: Optional[ModelCatalogStore] = None,
        settings_path: Optional[Path | str] = None,
    ) -> dict[str, Any]:
        target_store = store or ModelCatalogStore.get_instance()
        clean_id = provider_id.strip().lower()
        models_path, seed_path, _, settings_file = resolve_catalog_paths(
            store=target_store, settings_path=settings_path
        )

        async with config_file_lock(models_path.parent):

            def _apply_sync() -> tuple[int, list[str]]:
                doc = load_or_bootstrap_models_doc(models_path, seed_path)
                if clean_id not in doc.providers:
                    raise CatalogNotFoundError(f"Provider '{provider_id}' not found")

                owned = sorted(mid for mid, m in doc.models.items() if m.provider.split("@", 1)[0].lower() == clean_id)
                settings_raw = load_settings_raw_dict(settings_file)
                snap = build_snapshot_from_doc(doc, target_store.get_snapshot(refresh_if_stale=False).discovery)

                role_refs: list[dict[str, str]] = []
                for mid in owned:
                    for ref in find_model_role_references(mid, settings_raw, snap):
                        role_refs.append({"model_id": mid, **ref})

                if role_refs:
                    raise CatalogConflictError(
                        f"Cannot delete provider '{clean_id}': {len(role_refs)} active task_role slot(s) still depend on its models",
                        code="provider_in_use",
                        references=tuple(role_refs),
                    )
                if owned and not force_cascade:
                    raise CatalogConflictError(
                        f"Cannot delete provider '{clean_id}': {len(owned)} catalog model(s) still belong to it (pass force_cascade=true or migrate first)",
                        code="provider_in_use",
                        references=tuple({"model_id": mid} for mid in owned),
                    )

                next_models = {mid: m for mid, m in doc.models.items() if mid not in set(owned)}
                next_providers = {pid: p for pid, p in doc.providers.items() if pid != clean_id}
                persist_models_doc(
                    models_path,
                    ModelCatalogDocument(
                        schema_version=doc.schema_version, providers=next_providers, models=next_models
                    ),
                )
                return len(owned), owned

            removed_count, removed_models = await asyncio.to_thread(_apply_sync)

        snap = target_store.reload_active()
        await _emit_live_catalog_event(
            "model_catalog_updated",
            {"action": "delete_provider", "provider_id": clean_id, "active_version": snap.active_version},
        )
        return {"deleted_provider": clean_id, "cascade_deleted_models": removed_models, "count": removed_count}

    @staticmethod
    def list_models(
        *,
        provider: Optional[str] = None,
        tag: Optional[str] = None,
        status: Optional[str] = None,
        q: Optional[str] = None,
        only_enabled: bool = False,
        store: Optional[ModelCatalogStore] = None,
    ) -> list[dict[str, Any]]:
        snap = (store or ModelCatalogStore.get_instance()).get_snapshot()
        prov_f = provider.strip().lower() if provider else ""
        tag_f = tag.strip().lower() if tag else ""
        status_f = status.strip().lower() if status else ""
        q_f = q.strip().lower() if q else ""

        out: list[dict[str, Any]] = []
        for mid in sorted(snap.document.models):
            mspec = snap.document.models[mid]
            base_p = mspec.provider.split("@", 1)[0].strip().lower()
            pspec = snap.provider_index.get(base_p)
            if only_enabled and (mspec.status != "active" or pspec is None or not pspec.enabled):
                continue
            if prov_f and base_p != prov_f:
                continue
            if status_f and mspec.status != status_f:
                continue
            if tag_f and tag_f not in {t.strip().lower() for t in mspec.tags}:
                continue
            if (
                q_f
                and q_f not in mid.lower()
                and q_f not in (mspec.display_name or "").lower()
                and q_f not in mspec.wire_model.lower()
            ):
                continue
            row = mspec.model_dump(mode="json")
            row["provider_enabled"] = pspec.enabled if pspec is not None else False
            out.append(row)
        return out

    @staticmethod
    def get_model(
        model_id: str,
        *,
        provider_hint: Optional[str] = None,
        store: Optional[ModelCatalogStore] = None,
    ) -> ModelSpec:
        snap = (store or ModelCatalogStore.get_instance()).get_snapshot()
        _, spec = resolve_model_entry(model_id, snap, provider_hint=provider_hint)
        if spec is None:
            raise CatalogNotFoundError(f"Model '{model_id}' not found in catalog")
        return spec

    @classmethod
    async def upsert_model(
        cls,
        payload: ModelSpec | Mapping[str, Any],
        *,
        caller_is_llm: bool = False,
        store: Optional[ModelCatalogStore] = None,
        settings_path: Optional[Path | str] = None,
    ) -> ModelSpec:
        target_store = store or ModelCatalogStore.get_instance()
        try:
            candidate = payload if isinstance(payload, ModelSpec) else ModelSpec.model_validate(dict(payload))
        except Exception as exc:
            raise CatalogValidationError(str(exc)) from exc

        models_path, seed_path, _, _ = resolve_catalog_paths(store=target_store, settings_path=settings_path)
        async with config_file_lock(models_path.parent):

            def _apply_sync() -> ModelSpec:
                doc = load_or_bootstrap_models_doc(models_path, seed_path)
                base_prov = candidate.provider.split("@", 1)[0].strip().lower()
                prov_spec = doc.providers.get(base_prov)
                if prov_spec is None:
                    raise CatalogNotFoundError(f"Unknown provider '{candidate.provider}' for model '{candidate.id}'")
                try:
                    caller_checked = validate_model_for_caller(candidate, prov_spec, caller_is_llm=caller_is_llm)
                    discovery_doc = target_store.get_snapshot(refresh_if_stale=False).discovery
                    secured = enforce_model_grounding_security(
                        caller_checked, discovery_doc, caller_is_llm=caller_is_llm
                    )
                except ValueError as exc:
                    raise CatalogValidationError(str(exc)) from exc

                next_models = dict(doc.models)
                next_models[secured.id] = secured
                try:
                    persist_models_doc(
                        models_path,
                        ModelCatalogDocument(
                            schema_version=doc.schema_version, providers=doc.providers, models=next_models
                        ),
                    )
                except ValueError as val_exc:
                    raise CatalogValidationError(str(val_exc)) from val_exc
                return secured

            saved = await asyncio.to_thread(_apply_sync)

        snap = target_store.reload_active()
        await _emit_live_catalog_event(
            "model_catalog_updated",
            {
                "action": "upsert_model",
                "model_id": saved.id,
                "provider": saved.provider,
                "active_version": snap.active_version,
            },
        )
        return saved

    @classmethod
    async def delete_model(
        cls,
        model_id: str,
        *,
        replace_with: Optional[str] = None,
        store: Optional[ModelCatalogStore] = None,
        settings_path: Optional[Path | str] = None,
    ) -> dict[str, Any]:
        target_store = store or ModelCatalogStore.get_instance()
        models_path, seed_path, _, settings_file = resolve_catalog_paths(
            store=target_store, settings_path=settings_path
        )

        async with config_file_lock(models_path.parent):

            def _apply_sync() -> tuple[str, Optional[str], list[dict[str, str]]]:
                doc = load_or_bootstrap_models_doc(models_path, seed_path)
                discovery_doc = target_store.get_snapshot(refresh_if_stale=False).discovery
                snap = build_snapshot_from_doc(doc, discovery_doc)

                canon_id, target_spec = resolve_model_entry(model_id, snap)
                if target_spec is None or canon_id not in doc.models:
                    raise CatalogNotFoundError(f"Model '{model_id}' not found in catalog")

                settings_raw = load_settings_raw_dict(settings_file)
                refs = find_model_role_references(canon_id, settings_raw, snap)
                if refs and not (replace_with and replace_with.strip()):
                    raise CatalogConflictError(
                        f"Model '{canon_id}' is still used by {len(refs)} task_role slot(s); provide replace_with",
                        code="model_in_use",
                        references=tuple(refs),
                    )

                repl_id: Optional[str] = None
                if refs:
                    assert replace_with is not None
                    new_canon, new_spec = resolve_model_entry(replace_with.strip(), snap)
                    if new_spec is None or new_canon not in doc.models:
                        raise CatalogValidationError(f"Replacement model '{replace_with}' does not exist in catalog")
                    if new_canon == canon_id:
                        raise CatalogValidationError("Replacement model must differ from model being deleted")
                    repl_prov = doc.providers[new_spec.provider.split("@", 1)[0].strip().lower()]

                    updated_settings = copy.deepcopy(settings_raw)
                    llm_sec = updated_settings.setdefault("llm", {})
                    task_roles = llm_sec.setdefault("task_roles", {})
                    for ref in refs:
                        task_roles[ref["role"]][ref["slot"]] = new_canon
                        check_role_assignment_compatible(
                            new_spec,
                            repl_prov,
                            ref["role"],
                            slot=ref["slot"],
                            doc=doc,
                            updated_task_roles=task_roles,
                            base_llm_cfg=llm_sec,
                        )
                    # Ordered 2-phase crash-safe write:
                    # 1) new_canon already present in models.yaml
                    # 2) atomically rewrite settings.yaml -> new_canon
                    # 3) atomically remove canon_id from models.yaml
                    persist_settings_raw_dict(settings_file, updated_settings)
                    repl_id = new_canon

                next_models = {mid: m for mid, m in doc.models.items() if mid != canon_id}
                persist_models_doc(
                    models_path,
                    ModelCatalogDocument(
                        schema_version=doc.schema_version, providers=doc.providers, models=next_models
                    ),
                )
                return canon_id, repl_id, refs

            deleted_id, repl_id, updated_refs = await asyncio.to_thread(_apply_sync)

        snap = target_store.reload_active()
        if updated_refs:
            snap = target_store.bump_settings_version()
        await _emit_live_catalog_event(
            "model_catalog_updated",
            {
                "action": "delete_model",
                "model_id": deleted_id,
                "replaced_with": repl_id,
                "active_version": snap.active_version,
                "settings_version": snap.settings_version,
            },
        )
        return {"deleted": deleted_id, "replaced_with": repl_id, "updated_references": updated_refs}

    @classmethod
    async def assign_role_model(
        cls,
        role_name: str,
        *,
        model_id: str,
        slot: str = "primary",
        store: Optional[ModelCatalogStore] = None,
        settings_path: Optional[Path | str] = None,
    ) -> dict[str, Any]:
        clean_slot = slot.strip()
        if clean_slot not in _TASK_SLOTS:
            raise CatalogValidationError(f"Unsupported task_role slot '{slot}'; expected one of {_TASK_SLOTS}")

        target_store = store or ModelCatalogStore.get_instance()
        models_path, seed_path, _, settings_file = resolve_catalog_paths(
            store=target_store, settings_path=settings_path
        )

        async with config_file_lock(models_path.parent):

            def _apply_sync() -> tuple[str, str]:
                doc = load_or_bootstrap_models_doc(models_path, seed_path)
                snap = build_snapshot_from_doc(doc, target_store.get_snapshot(refresh_if_stale=False).discovery)
                canon_id, mspec = resolve_model_entry(model_id, snap)
                if mspec is None or canon_id not in doc.models:
                    raise CatalogNotFoundError(f"Model '{model_id}' not found in catalog")
                pspec = doc.providers[mspec.provider.split("@", 1)[0].strip().lower()]

                settings_raw = load_settings_raw_dict(settings_file)
                llm_sec = settings_raw.setdefault("llm", {})
                task_roles = llm_sec.setdefault("task_roles", {})
                role_entry = dict(task_roles.get(role_name) or {})
                role_entry[clean_slot] = canon_id
                task_roles[role_name] = role_entry
                check_role_assignment_compatible(
                    mspec,
                    pspec,
                    role_name,
                    slot=clean_slot,
                    doc=doc,
                    updated_task_roles=task_roles,
                    base_llm_cfg=llm_sec,
                )
                persist_settings_raw_dict(settings_file, settings_raw)
                return canon_id, str(mspec.provider)

            assigned_id, prov_name = await asyncio.to_thread(_apply_sync)

        snap = target_store.bump_settings_version()
        await _emit_live_catalog_event(
            "model_catalog_updated",
            {
                "action": "assign_role_model",
                "role": role_name,
                "slot": clean_slot,
                "model_id": assigned_id,
                "settings_version": snap.settings_version,
            },
        )
        return {"role": role_name, "slot": clean_slot, "model_id": assigned_id, "provider": prov_name}

    @classmethod
    async def sync_providers(
        cls,
        *,
        provider_ids: Optional[Sequence[str]] = None,
        include_cli: bool = True,
        timeout: float = 15.0,
        discovery_port: Optional[ModelDiscoveryPort] = None,
        store: Optional[ModelCatalogStore] = None,
        settings_path: Optional[Path | str] = None,
    ) -> dict[str, Any]:
        target_store = store or ModelCatalogStore.get_instance()
        port = resolve_port("model_discovery_port", ModelDiscoveryPort, explicit=discovery_port)
        targets = tuple(p.strip().lower() for p in provider_ids if p.strip()) if provider_ids else None
        results: Mapping[str, ProviderDiscoveryResult] = await port.discover_all(
            provider_ids=targets,
            include_cli=include_cli,
            timeout=timeout,
        )

        models_path, _, discovery_path, settings_file = resolve_catalog_paths(
            store=target_store, settings_path=settings_path
        )
        async with config_file_lock(models_path.parent):

            def _save_and_diff() -> dict[str, Any]:
                snap_cur = target_store.get_snapshot(refresh_if_stale=False)
                prev_disc = snap_cur.discovery
                next_providers = dict(prev_disc.providers)
                for pid, res in results.items():
                    if res.status == "ok":
                        next_providers[pid] = ProviderDiscoveryRecord(
                            status="ok",
                            error=res.error,
                            fetched_at=res.fetched_at,
                            models=[_port_entry_to_schema(m) for m in res.models],
                        )
                    else:
                        existing = prev_disc.providers.get(pid)
                        next_providers[pid] = ProviderDiscoveryRecord(
                            status=res.status,
                            error=res.error,
                            fetched_at=res.fetched_at,
                            models=list(existing.models) if existing else [],
                        )
                next_disc = DiscoveredCatalogDocument(schema_version=1, providers=next_providers)
                persist_discovery_doc(discovery_path, next_disc)
                settings_raw = load_settings_raw_dict(settings_file)
                return compute_discovery_diff(prev_disc, next_disc, snap_cur.document, settings_raw)

            diff_report = await asyncio.to_thread(_save_and_diff)

        snap_after = target_store.reload_discovery()
        await _emit_live_catalog_event(
            "model_discovery_synced",
            {"discovery_version": snap_after.discovery_version, **diff_report},
        )
        return {"discovery_version": snap_after.discovery_version, **diff_report}

    @classmethod
    async def ground_model_candidate(
        cls,
        query: str,
        *,
        provider_hint: Optional[str] = None,
        live_probe: bool = True,
        discovery_port: Optional[ModelDiscoveryPort] = None,
        store: Optional[ModelCatalogStore] = None,
        settings_path: Optional[Path | str] = None,
    ) -> dict[str, Any]:
        """Ground a model candidate using persisted catalog/discovery and official persisted endpoints only."""
        target_store = store or ModelCatalogStore.get_instance()
        snap = target_store.get_snapshot()
        clean_q = query.strip()
        canon_id, cat_spec = resolve_model_entry(clean_q, snap, provider_hint=provider_hint)

        disc_match = snap.discovered_index.get(clean_q.lower())
        if disc_match is None:
            q_tail = clean_q.split("/", 1)[-1].lower()
            for entry in snap.discovered_index.values():
                if entry.wire_model.lower() == q_tail or entry.id.lower() == clean_q.lower():
                    disc_match = entry
                    break

        if disc_match is None and live_probe and clean_q:
            probe_targets = (
                [provider_hint.strip().lower()]
                if (provider_hint and provider_hint.strip().lower() in snap.provider_index)
                else []
            )
            if not probe_targets:
                probe_targets = [
                    pid
                    for pid in ("openrouter", "opencode", "gemini", "openai", "anthropic")
                    if pid in snap.provider_index and snap.provider_index[pid].enabled
                ]
            if probe_targets:
                await cls.sync_providers(
                    provider_ids=probe_targets,
                    include_cli=False,
                    timeout=10.0,
                    discovery_port=discovery_port,
                    store=target_store,
                    settings_path=settings_path,
                )
                snap = target_store.get_snapshot()
                q_low = clean_q.lower()
                q_tail = clean_q.split("/", 1)[-1].lower()
                for entry in snap.discovered_index.values():
                    if entry.id.lower() == q_low or entry.wire_model.lower() in (q_low, q_tail):
                        disc_match = entry
                        break

        tier1_corroborated = disc_match is not None and (
            disc_match.pricing.is_free or disc_match.pricing.billing_mode in ("free", "local", "subscription")
        )
        missing_fields: list[str] = []
        if cat_spec is None and disc_match is None:
            missing_fields.extend(["provider", "wire_model", "capabilities", "pricing"])
        elif (
            disc_match is not None
            and not disc_match.pricing.is_free
            and disc_match.pricing.input_per_1m == 0.0
            and disc_match.pricing.output_per_1m == 0.0
        ):
            missing_fields.extend(["pricing.input_per_1m", "pricing.output_per_1m"])

        return {
            "query": clean_q,
            "matched_catalog_id": canon_id if cat_spec is not None else None,
            "discovered_entry": disc_match.model_dump(mode="json") if disc_match is not None else None,
            "tier1_corroborated": tier1_corroborated,
            "missing_fields": missing_fields,
        }

    @staticmethod
    async def probe_model_live(
        model_id: str,
        *,
        provider_id: Optional[str] = None,
        timeout: float = 15.0,
        discovery_port: Optional[ModelDiscoveryPort] = None,
    ) -> ModelProbeResult:
        port = resolve_port("model_discovery_port", ModelDiscoveryPort, explicit=discovery_port)
        return await port.probe_model(model_id, provider_id=provider_id, timeout=timeout)

    @classmethod
    async def update_provider_rate_limits(
        cls,
        provider_rate_limits: Mapping[str, Mapping[str, Any]],
        *,
        store: Optional[ModelCatalogStore] = None,
        settings_path: Optional[Path | str] = None,
    ) -> dict[str, dict[str, Any]]:
        """Update provider `enabled` and `rate_limits` inside `config/models.yaml` cleanly."""
        target_store = store or ModelCatalogStore.get_instance()
        models_path, seed_path, _, _ = resolve_catalog_paths(store=target_store, settings_path=settings_path)
        async with config_file_lock(models_path.parent):

            def _apply_sync() -> dict[str, dict[str, Any]]:
                doc = load_or_bootstrap_models_doc(models_path, seed_path)
                providers = dict(doc.providers)
                for raw_name, patch in provider_rate_limits.items():
                    pid = str(raw_name).strip().lower()
                    if pid not in providers or not isinstance(patch, Mapping):
                        continue
                    cur = providers[pid]
                    cur_dict = cur.model_dump(mode="python")
                    if "enabled" in patch and patch["enabled"] is not None:
                        cur_dict["enabled"] = bool(patch["enabled"])
                    rl_dict = dict(cur_dict.get("rate_limits") or {})
                    for k, v in patch.items():
                        if k != "enabled" and v is not None and k in ProviderTransportRateLimits.model_fields:
                            rl_dict[k] = v
                    cur_dict["rate_limits"] = rl_dict if rl_dict else None
                    providers[pid] = ProviderSpec.model_validate(cur_dict)
                updated_doc = ModelCatalogDocument(
                    schema_version=doc.schema_version,
                    providers=providers,
                    models=doc.models,
                )
                persist_models_doc(models_path, updated_doc)
                return {
                    pid: {
                        "provider": pid,
                        "enabled": p.enabled,
                        **(p.rate_limits.model_dump(mode="python", exclude_none=True) if p.rate_limits else {}),
                    }
                    for pid, p in sorted(providers.items())
                }

            result = await asyncio.to_thread(_apply_sync)

        target_store.reload_active()
        return result


__all__ = [
    "CatalogConflictError",
    "CatalogNotFoundError",
    "CatalogValidationError",
    "ModelCatalogService",
]
