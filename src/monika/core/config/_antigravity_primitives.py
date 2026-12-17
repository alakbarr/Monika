"""Leaf Antigravity profile schemas, constants, and provider specification parsers."""

from __future__ import annotations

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
    "validate_profile_id",
]
