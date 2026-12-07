"""Canonical Antigravity multi-profile configuration specs, parsers, and ToS policy validators."""

from __future__ import annotations

from collections.abc import Mapping
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from monika.core.security.env_sanitizer import DANGEROUS_INJECTION_KEYS

DEFAULT_ANTIGRAVITY_PROFILE = "default"
DEFAULT_ANTIGRAVITY_GEMINI_API_KEY_ENV = "ANTIGRAVITY_GEMINI_API_KEY"
PROFILE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
API_KEY_ENV_RE = re.compile(r"^(?:GEMINI|GOOGLE|ANTIGRAVITY|AGY)_[A-Z0-9_]{1,48}$")
FORBIDDEN_API_KEY_ENVS: frozenset[str] = frozenset({"GOOGLE_APPLICATION_CREDENTIALS"})
FORBIDDEN_SECRET_PREFIXES: tuple[str, ...] = ("aiza", "ya29.", "sk-", "bearer ")

AntigravityAuthMethod = Literal["oauth-personal", "oauth-business", "gemini-api-key", "agent-platform"]
AntigravityStorageMode = Literal["isolated_file"]

PAID_ANTIGRAVITY_AUTH_METHODS: frozenset[str] = frozenset({"gemini-api-key", "agent-platform"})


class AntigravityProfileConfig(BaseModel):
    """Strict configuration schema for an isolated Antigravity ACP profile."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    auth_method: AntigravityAuthMethod = "oauth-personal"
    storage_mode: AntigravityStorageMode = "isolated_file"
    api_key_env: str | None = None
    gcp_project: str | None = None
    gcp_location: str | None = None
    enabled: bool = True

    def __getitem__(self, key: str) -> Any:
        return getattr(self, key)

    def get(self, key: str, default: Any = None) -> Any:
        return getattr(self, key, default)

    @field_validator("api_key_env")
    @classmethod
    def _validate_api_key_env(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        lowered = cleaned.lower()
        if lowered.startswith(FORBIDDEN_SECRET_PREFIXES):
            raise ValueError("api_key_env must be an environment variable name, not a literal secret")
        if not API_KEY_ENV_RE.fullmatch(cleaned):
            raise ValueError(
                f"api_key_env '{cleaned}' must match ^(?:GEMINI|GOOGLE|ANTIGRAVITY|AGY)_[A-Z0-9_]{{1,48}}$"
            )
        if cleaned in FORBIDDEN_API_KEY_ENVS or cleaned in DANGEROUS_INJECTION_KEYS:
            raise ValueError(f"api_key_env '{cleaned}' is forbidden for Antigravity subprocesses")
        return cleaned

    @model_validator(mode="after")
    def _validate_auth_requirements(self) -> AntigravityProfileConfig:
        if self.auth_method == "gemini-api-key" and not self.api_key_env:
            raise ValueError("auth_method 'gemini-api-key' requires 'api_key_env'")
        if self.auth_method == "oauth-business" and not (self.gcp_project and self.gcp_location):
            raise ValueError("auth_method 'oauth-business' requires both 'gcp_project' and 'gcp_location'")
        if self.auth_method == "agent-platform":
            has_gcp = bool(self.gcp_project and self.gcp_location)
            if not (has_gcp or self.api_key_env):
                raise ValueError(
                    "auth_method 'agent-platform' requires either ('gcp_project' and 'gcp_location') or 'api_key_env'"
                )
        return self


def validate_profile_id(raw: str) -> str:
    """Validate and normalize an Antigravity profile identifier."""
    cleaned = (raw or "").strip().lower()
    if not PROFILE_ID_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid Antigravity profile ID: {raw!r}")
    return cleaned


def parse_antigravity_provider_spec(raw: str) -> tuple[str, str | None]:
    """Parse provider string into `(base_provider, profile_id)` where `profile_id` is None for non-Antigravity."""
    if not isinstance(raw, str):
        return "", None
    cleaned = raw.strip().lower()
    if cleaned == "antigravity":
        return "antigravity", DEFAULT_ANTIGRAVITY_PROFILE
    if cleaned == "agy":
        return "agy", DEFAULT_ANTIGRAVITY_PROFILE
    if cleaned.startswith(("antigravity@", "agy@")):
        _, raw_profile = cleaned.split("@", 1)
        return "antigravity", validate_profile_id(raw_profile)
    return cleaned, None


def base_provider_name(raw: str) -> str:
    """Return canonical base provider name (`antigravity` for any Antigravity profile spec)."""
    base, profile_id = parse_antigravity_provider_spec(raw)
    if profile_id is not None:
        return "antigravity"
    return base


def is_antigravity_provider(raw: str) -> bool:
    """Return True if `raw` denotes Antigravity (`antigravity`, `agy`, or `@<profile>`)."""
    return parse_antigravity_provider_spec(raw)[1] is not None


def canonical_antigravity_provider(profile_id: str | None) -> str:
    """Format canonical provider identifier for a given Antigravity profile ID."""
    if not profile_id:
        return "antigravity"
    pid = validate_profile_id(profile_id)
    if pid == DEFAULT_ANTIGRAVITY_PROFILE:
        return "antigravity"
    return f"antigravity@{pid}"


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
