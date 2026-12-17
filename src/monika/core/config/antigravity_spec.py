"""Canonical Antigravity multi-profile configuration specs, parsers, and ToS policy validators."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from monika.core.config._antigravity_primitives import (
    API_KEY_ENV_RE,
    AntigravityAuthMethod,
    AntigravityProfileConfig,
    AntigravityStorageMode,
    DEFAULT_ANTIGRAVITY_GEMINI_API_KEY_ENV,
    DEFAULT_ANTIGRAVITY_PROFILE,
    FORBIDDEN_API_KEY_ENVS,
    FORBIDDEN_SECRET_PREFIXES,
    PAID_ANTIGRAVITY_AUTH_METHODS,
    PROFILE_ID_RE,
    base_provider_name,
    canonical_antigravity_provider,
    is_antigravity_provider,
    parse_antigravity_provider_spec,
    validate_profile_id,
)


def resolve_configured_antigravity_profiles(
    llm_cfg: Mapping[str, Any] | None,
) -> dict[str, AntigravityProfileConfig]:
    """Validate and resolve configured Antigravity profiles, always including `default` first."""
    has_explicit_providers = isinstance(llm_cfg, Mapping) and "providers" in llm_cfg
    providers = (llm_cfg or {}).get("providers") or {}
    ag_cfg = providers.get("antigravity") or providers.get("agy") or {}
    raw_profiles = ag_cfg.get("profiles") if isinstance(ag_cfg, Mapping) else None
    if raw_profiles is not None and not isinstance(raw_profiles, Mapping):
        raise ValueError("llm.providers.antigravity.profiles must be a mapping")

    parsed: dict[str, AntigravityProfileConfig] = {}
    if isinstance(raw_profiles, Mapping):
        for key, val in raw_profiles.items():
            pid = validate_profile_id(str(key))
            parsed[pid] = AntigravityProfileConfig.model_validate(val or {})
    elif not has_explicit_providers:
        try:
            from monika.core.models.store import ModelCatalogStore

            snap = ModelCatalogStore.get_instance().get_snapshot()
            ag_spec = snap.provider_index.get("antigravity")
            if ag_spec is not None and ag_spec.profiles:
                for pid_raw, prof_spec in ag_spec.profiles.items():
                    pid = validate_profile_id(str(pid_raw))
                    parsed[pid] = AntigravityProfileConfig.model_validate(prof_spec.model_dump())
        except (OSError, ValueError, RuntimeError) as exc:
            import logging as _logging

            _logging.getLogger(__name__).debug("Optional Antigravity catalog lookup skipped: %s", exc)

    if DEFAULT_ANTIGRAVITY_PROFILE not in parsed:
        parsed[DEFAULT_ANTIGRAVITY_PROFILE] = AntigravityProfileConfig(
            auth_method="oauth-personal",
            storage_mode="isolated_file",
        )

    ordered: dict[str, AntigravityProfileConfig] = {DEFAULT_ANTIGRAVITY_PROFILE: parsed[DEFAULT_ANTIGRAVITY_PROFILE]}
    for pid, spec in parsed.items():
        if pid != DEFAULT_ANTIGRAVITY_PROFILE:
            ordered[pid] = spec
    return ordered


def _extract_slot_provider(
    slot_key: str,
    model_str: str,
    role_cfg: Mapping[str, Any],
    catalog: Mapping[str, Any],
    default_provider: str,
) -> str:
    """Determine effective provider string for a single task-role slot."""
    m = model_str.strip()
    if ":" in m:
        pfx, rem = m.split(":", 1)
        if rem.strip() and is_antigravity_provider(pfx):
            return pfx.strip().lower()
    elif "/" in m:
        pfx, rem = m.split("/", 1)
        if rem.strip() and is_antigravity_provider(pfx):
            return pfx.strip().lower()

    role_prov = role_cfg.get("provider")
    if isinstance(role_prov, Mapping):
        slot_prov = role_prov.get(slot_key)
        if isinstance(slot_prov, str) and slot_prov.strip():
            return slot_prov.strip().lower()
    elif isinstance(role_prov, str) and role_prov.strip():
        return role_prov.strip().lower()

    clean_m = m.split(":", 1)[-1]
    cat_entry = catalog.get(m) or catalog.get(clean_m) or {}
    if isinstance(cat_entry, Mapping):
        cat_prov = cat_entry.get("provider")
        if isinstance(cat_prov, str) and cat_prov.strip():
            return cat_prov.strip().lower()

    if not catalog:
        try:
            from monika.core.models.resolver import resolve_model_entry

            _, spec = resolve_model_entry(m)
            if spec is not None and spec.provider.strip():
                return spec.provider.strip().lower()
        except (OSError, ValueError, RuntimeError) as exc:
            import logging as _logging

            _logging.getLogger(__name__).debug("Optional slot provider catalog lookup skipped: %s", exc)

    return default_provider


def validate_antigravity_role_policies(llm_cfg: Mapping[str, Any]) -> None:
    """Enforce profile existence and forbid automated failover across distinct `oauth-personal` profiles."""
    profiles = resolve_configured_antigravity_profiles(llm_cfg)
    task_roles = llm_cfg.get("task_roles") or {}
    if not isinstance(task_roles, Mapping):
        return
    default_provider = str(llm_cfg.get("default_provider") or "").strip().lower()
    catalog = llm_cfg.get("model_catalog") or {}
    if not isinstance(catalog, Mapping):
        catalog = {}

    for role_name, role_cfg in task_roles.items():
        if not isinstance(role_cfg, Mapping):
            continue
        slots: list[tuple[str, str]] = []
        primary = role_cfg.get("primary")
        if isinstance(primary, str) and primary.strip():
            slots.append(("primary", primary))
        for idx in range(1, 9):
            key = f"fallback_{idx}"
            val = role_cfg.get(key)
            if isinstance(val, str) and val.strip():
                slots.append((key, val))
        for list_key in ("fallback", "fallbacks"):
            val = role_cfg.get(list_key)
            if isinstance(val, str) and val.strip():
                slots.append((list_key, val))
            elif isinstance(val, list):
                for item in val:
                    if isinstance(item, str) and item.strip():
                        slots.append((list_key, item))

        personal_profiles: set[str] = set()
        for slot_key, model_str in slots:
            prov = _extract_slot_provider(slot_key, model_str, role_cfg, catalog, default_provider)
            if not is_antigravity_provider(prov):
                continue
            _, profile_id = parse_antigravity_provider_spec(prov)
            assert profile_id is not None
            if profile_id not in profiles:
                raise ValueError(
                    f"Task role '{role_name}' slot '{slot_key}' references undefined Antigravity profile '{profile_id}'"
                )
            if profiles[profile_id].auth_method == "oauth-personal":
                personal_profiles.add(profile_id)

        if len(personal_profiles) > 1:
            raise ValueError(
                f"Task role '{role_name}' chains multiple distinct 'oauth-personal' Antigravity profiles "
                f"({sorted(personal_profiles)}). Automated failover across personal Google accounts is forbidden; "
                "use a single personal profile or fail over to 'oauth-business', 'agent-platform', "
                "'gemini-api-key', 'gemini', or 'openrouter'."
            )


__all__ = [
    "API_KEY_ENV_RE",
    "AntigravityAuthMethod",
    "AntigravityProfileConfig",
    "AntigravityStorageMode",
    "DEFAULT_ANTIGRAVITY_GEMINI_API_KEY_ENV",
    "DEFAULT_ANTIGRAVITY_PROFILE",
    "FORBIDDEN_API_KEY_ENVS",
    "FORBIDDEN_SECRET_PREFIXES",
    "PAID_ANTIGRAVITY_AUTH_METHODS",
    "PROFILE_ID_RE",
    "base_provider_name",
    "canonical_antigravity_provider",
    "is_antigravity_provider",
    "parse_antigravity_provider_spec",
    "resolve_configured_antigravity_profiles",
    "validate_antigravity_role_policies",
    "validate_profile_id",
]
