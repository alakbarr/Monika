# ==============================================================================
# File: application/services/_model_catalog_ops.py
# ==============================================================================

"""
Transactional file, validation, role-compatibility, and discovery-diff helpers
backing `ModelCatalogService`.
"""

from __future__ import annotations

from collections.abc import Mapping
import copy
import hashlib
import json
from pathlib import Path
from typing import Any, Optional

import yaml

from monika.core.config.antigravity_spec import validate_antigravity_role_policies
from monika.core.config.atomic_writer import AtomicConfigWriter
from monika.core.config.profile_applicator import ALL_TASK_ROLES
from monika.core.config.role_profiles import (
    _DECISION_MODEL_ROLES,
    get_role_capability_profile,
    resolve_canonical_task_role,
)

_CANONICAL_ROLE_SET: frozenset[str] = frozenset(ALL_TASK_ROLES)
from monika.core.models.resolver import resolve_model_entry
from monika.core.models.schema import (
    DiscoveredCatalogDocument,
    ModelCatalogDocument,
    ModelSpec,
    ProviderSpec,
)
from monika.core.models.store import (
    ModelCatalogLoadError,
    ModelCatalogSnapshot,
    ModelCatalogStore,
    build_catalog_indexes,
    parse_catalog_document_cached,
    save_models_good_backup,
)
from monika.core.paths import get_config_dir, get_runtime_models_dir, resolve_config_path

_YAML_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

_TASK_SLOTS: tuple[str, ...] = ("primary", "fallback_1", "fallback_2", "fallback_3")
_DECISION_COMPAT_ROLES: frozenset[str] = frozenset(_DECISION_MODEL_ROLES) | frozenset(
    {
        "decision_fast_gate",
        "fast_decision",
        "regime_gate",
        "trigger_classifier",
    }
)


class CatalogConflictError(ValueError):
    """Raised (HTTP 409) when delete/mutate violates referential integrity."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "conflict",
        references: tuple[dict[str, str], ...] = (),
    ) -> None:
        super().__init__(message)
        self.code = code
        self.references = references


class CatalogNotFoundError(LookupError):
    """Raised (HTTP 404) when provider or model does not exist."""


class CatalogValidationError(ValueError):
    """Raised (HTTP 422) on schema, SSRF, role-compatibility, or policy violation."""


def resolve_catalog_paths(
    *,
    store: Optional[ModelCatalogStore] = None,
    settings_path: Optional[Path | str] = None,
) -> tuple[Path, Path, Path, Path]:
    """Resolve `(models_path, seed_path, discovery_path, settings_file)` hermetically."""
    target_store = store or ModelCatalogStore.get_instance()
    models_path = target_store.resolve_active_path()
    seed_path = target_store.resolve_seed_path()
    discovery_path = target_store.resolve_discovery_path()
    if settings_path is not None:
        settings_file = Path(settings_path).resolve()
        if (
            getattr(target_store, "_explicit_models_path", None) is None
            and settings_file.parent != get_config_dir().resolve()
        ):
            models_path = settings_file.parent / "models.yaml"
            if getattr(target_store, "_explicit_discovery_path", None) is None:
                discovery_path = settings_file.parent / "discovered_catalog.json"
    else:
        settings_file = resolve_config_path("settings.yaml").resolve()
    return models_path, seed_path, discovery_path, settings_file


def load_or_bootstrap_models_doc(models_path: Path, seed_path: Path) -> ModelCatalogDocument:
    """Load `models.yaml`, atomically bootstrapping from `models.seed.yaml` on first write."""
    if models_path.is_file():
        try:
            return parse_catalog_document_cached(models_path)
        except (ModelCatalogLoadError, ValueError, yaml.YAMLError) as exc:
            raise CatalogValidationError(f"Invalid catalog '{models_path}': {exc}") from exc

    if seed_path.is_file():
        try:
            doc = parse_catalog_document_cached(seed_path)
        except (ModelCatalogLoadError, ValueError, yaml.YAMLError) as exc:
            raise CatalogValidationError(f"Invalid seed catalog '{seed_path}': {exc}") from exc
        AtomicConfigWriter.write(
            models_path,
            doc.model_dump(mode="json", exclude_none=True),
            create_backup=False,
            preserve_comments=False,
        )
        save_models_good_backup(models_path)
        return doc

    return ModelCatalogDocument(schema_version=1, providers={}, models={})


def persist_models_doc(models_path: Path, doc: ModelCatalogDocument) -> Path:
    """Validate full document invariants, write `models.yaml` atomically, and update `.good`."""
    validated = ModelCatalogDocument.model_validate(doc.model_dump(mode="python"))
    payload = validated.model_dump(mode="json", exclude_none=True)
    written = AtomicConfigWriter.write(models_path, payload, create_backup=True, preserve_comments=False)
    save_models_good_backup(written)
    return written


def load_settings_raw_dict(settings_file: Path) -> dict[str, Any]:
    """Read raw `settings.yaml` mapping cleanly (preserving env placeholders untouched)."""
    if not settings_file.is_file():
        return {}
    raw = yaml.load(settings_file.read_text(encoding="utf-8"), Loader=_YAML_LOADER)
    return dict(raw) if isinstance(raw, dict) else {}


def persist_settings_raw_dict(settings_file: Path, data: Mapping[str, Any]) -> Path:
    """Atomically write raw `settings.yaml` with backup rotation."""
    return AtomicConfigWriter.write(settings_file, dict(data), create_backup=True)


def persist_discovery_doc(discovery_path: Path, doc: DiscoveredCatalogDocument) -> Path:
    """Persist `discovered_catalog.json` atomically without touching `models.yaml`."""
    discovery_path.parent.mkdir(parents=True, exist_ok=True)
    from monika.core.paths import atomic_write_text

    encoded = json.dumps(doc.model_dump(mode="json"), indent=2, sort_keys=False) + "\n"
    atomic_write_text(discovery_path, encoded, fsync=True)
    return discovery_path


def build_snapshot_from_doc(
    doc: ModelCatalogDocument,
    discovery: Optional[DiscoveredCatalogDocument] = None,
) -> ModelCatalogSnapshot:
    """Build an in-memory snapshot over a candidate `ModelCatalogDocument`."""
    pi, mi, ci, pwi, pci, gi = build_catalog_indexes(doc)
    digest = hashlib.sha256(
        json.dumps(doc.model_dump(mode="json"), sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return ModelCatalogSnapshot(
        document=doc,
        discovery=discovery or DiscoveredCatalogDocument(),
        active_version=1,
        discovery_version=0,
        settings_version=0,
        models_catalog_hash=digest,
        bootstrapped_from_seed=False,
        provider_index=pi,
        model_index=mi,
        canonical_id_by_lower=ci,
        provider_wire_index=pwi,
        provider_canonical_index=pci,
        global_alias_index=gi,
    )


def find_model_role_references(
    model_id: str,
    settings: Mapping[str, Any],
    snap: ModelCatalogSnapshot,
) -> list[dict[str, str]]:
    """Return every `(role, slot)` reference in `settings.llm.task_roles` matching `model_id`."""
    target_canon, _ = resolve_model_entry(model_id, snap)
    target_keys = {model_id.strip().lower(), target_canon.strip().lower()}
    llm_sec = settings.get("llm")
    if not isinstance(llm_sec, Mapping):
        return []
    task_roles = llm_sec.get("task_roles")
    if not isinstance(task_roles, Mapping):
        return []

    refs: list[dict[str, str]] = []
    for role_name in sorted(task_roles):
        role_cfg = task_roles[role_name]
        if not isinstance(role_cfg, Mapping):
            continue
        for slot in _TASK_SLOTS:
            val = role_cfg.get(slot)
            if not isinstance(val, str) or not val.strip():
                continue
            ref_canon, _ = resolve_model_entry(val, snap)
            if val.strip().lower() in target_keys or ref_canon.strip().lower() in target_keys:
                refs.append({"role": str(role_name), "slot": slot, "configured_value": val.strip()})
    return refs


def check_role_assignment_compatible(
    spec: ModelSpec,
    prov_spec: ProviderSpec,
    role_name: str,
    *,
    slot: str,
    doc: ModelCatalogDocument,
    updated_task_roles: Mapping[str, Any],
    base_llm_cfg: Mapping[str, Any],
) -> None:
    """Fail closed if `spec` is incompatible with `role_name` (`slot`) or Antigravity policies."""
    if not prov_spec.enabled:
        raise CatalogValidationError(
            f"Provider '{prov_spec.id}' is disabled; cannot assign model '{spec.id}' to '{role_name}.{slot}'"
        )
    if spec.status != "active":
        raise CatalogValidationError(
            f"Model '{spec.id}' has status='{spec.status}' (must be 'active') for role '{role_name}.{slot}'"
        )

    canon_role = resolve_canonical_task_role((role_name or "").strip(), warn=False)
    if canon_role not in _CANONICAL_ROLE_SET:
        raise CatalogValidationError(f"Unknown canonical task role '{role_name}'")

    caps = spec.capabilities
    m_class = caps.model_class
    if m_class == "embedding":
        raise CatalogValidationError(f"Embedding model '{spec.id}' cannot be assigned to task role '{canon_role}'")
    if canon_role == "voice_transcription":
        is_gemini_audio = m_class == "generation" and ("gemini" in spec.id.lower() or prov_spec.id == "gemini")
        if m_class != "transcription" and not is_gemini_audio:
            raise CatalogValidationError(
                f"Model '{spec.id}' (class={m_class}) is incompatible with 'voice_transcription'"
            )
    elif m_class == "transcription":
        raise CatalogValidationError(
            f"Transcription model '{spec.id}' can only be assigned to 'voice_transcription', not '{canon_role}'"
        )

    if m_class == "decision" and canon_role not in _DECISION_COMPAT_ROLES:
        raise CatalogValidationError(
            f"Decision-only model '{spec.id}' is incompatible with generation role '{canon_role}'"
        )
    if canon_role in _DECISION_MODEL_ROLES and slot == "primary" and m_class != "decision":
        raise CatalogValidationError(
            f"Generation model '{spec.id}' cannot replace decision-class model on '{canon_role}.primary'"
        )

    profile = get_role_capability_profile(canon_role)
    if (
        slot == "primary"
        and profile.allowed_tool_categories
        and canon_role != "adversarial_check"
        and not caps.supports_tool_calling
    ):
        raise CatalogValidationError(
            f"Model '{spec.id}' has supports_tool_calling=False, incompatible with tool-enabled '{canon_role}'"
        )

    # Verify Antigravity profile/failover policy across full candidate task_roles
    ag_prov = doc.providers.get("antigravity")
    combined_llm = copy.deepcopy(dict(base_llm_cfg))
    combined_providers = dict(combined_llm.get("providers") or {})
    if ag_prov is not None:
        combined_providers["antigravity"] = ag_prov.model_dump(mode="python")
    combined_llm["providers"] = combined_providers
    combined_llm["task_roles"] = copy.deepcopy(dict(updated_task_roles))
    combined_llm["model_catalog"] = {
        mid: {"provider": m.provider, **m.capabilities.model_dump(mode="python")} for mid, m in doc.models.items()
    }
    try:
        validate_antigravity_role_policies(combined_llm)
    except ValueError as exc:
        raise CatalogValidationError(str(exc)) from exc


def is_tier1_corroborated_free(spec: ModelSpec, discovery: DiscoveredCatalogDocument) -> bool:
    """Return True strictly when a persisted healthy Tier-1 probe confirms `spec` is free."""
    base_prov = spec.provider.split("@", 1)[0].strip().lower()
    target_keys = {spec.id.lower(), spec.wire_model.lower()}
    rec = discovery.providers.get(base_prov)
    if rec is not None and rec.status == "ok":
        for entry in rec.models:
            if entry.id.lower() in target_keys or entry.wire_model.lower() in target_keys:
                if entry.pricing.is_free or entry.pricing.billing_mode in ("free", "local", "subscription"):
                    return True
    return False


def enforce_model_grounding_security(
    spec: ModelSpec,
    discovery: DiscoveredCatalogDocument,
    *,
    caller_is_llm: bool,
) -> ModelSpec:
    """Recompute `tier1_corroborated` strictly from persisted probe state before persistence."""
    corroborated = is_tier1_corroborated_free(spec, discovery)
    updates: dict[str, object] = {"tier1_corroborated": corroborated}
    if caller_is_llm:
        updates["source"] = "ai_grounded"
    raw = spec.model_dump(mode="python")
    raw.update(updates)
    return ModelSpec.model_validate(raw)


def compute_discovery_diff(
    prev_doc: DiscoveredCatalogDocument,
    new_doc: DiscoveredCatalogDocument,
    active_doc: ModelCatalogDocument,
    settings: Mapping[str, Any],
) -> dict[str, Any]:
    """Compare previous vs new discovery records strictly for `status=='ok'` providers."""
    snap = build_snapshot_from_doc(active_doc, new_doc)
    added: dict[str, list[str]] = {}
    removed: dict[str, list[str]] = {}
    active_at_risk: list[dict[str, object]] = []
    provider_statuses: dict[str, str] = {}

    for pid in sorted(new_doc.providers):
        new_rec = new_doc.providers[pid]
        provider_statuses[pid] = new_rec.status
        if new_rec.status != "ok":
            continue
        prev_rec = prev_doc.providers.get(pid)
        new_ids = {m.wire_model.lower(): m.id for m in new_rec.models}
        prev_ids = {m.wire_model.lower(): m.id for m in prev_rec.models} if prev_rec is not None else {}

        new_added = sorted(new_ids[k] for k in new_ids.keys() - prev_ids.keys())
        if new_added:
            added[pid] = new_added

        vanished = sorted(prev_ids[k] for k in prev_ids.keys() - new_ids.keys()) if prev_rec is not None else []
        if vanished:
            removed[pid] = vanished

        # Check active catalog models belonging to `pid` against fresh upstream wire list
        for mid, mspec in sorted(active_doc.models.items()):
            base_p = mspec.provider.split("@", 1)[0].strip().lower()
            if base_p != pid or mspec.status != "active":
                continue
            if mspec.wire_model.lower() not in new_ids and mid.lower() not in {x.lower() for x in new_ids.values()}:
                roles = find_model_role_references(mid, settings, snap)
                active_at_risk.append({"model_id": mid, "provider": pid, "roles": roles})

    return {
        "added": added,
        "removed": removed,
        "active_at_risk": active_at_risk,
        "provider_statuses": provider_statuses,
    }
