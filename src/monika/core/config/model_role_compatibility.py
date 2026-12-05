"""
Model-to-Role Compatibility Guard (Single Source of Truth in core.config).

Enforces explicit model class boundaries (``decision`` vs ``generation`` vs
``transcription`` vs ``embedding``), fail-closed catalog verification across
``settings.llm.model_catalog`` and ``capabilities_catalog.json``, semantic role
aliases, thinking defaults/inheritance, and tool-calling capability checks.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path
from typing import Any, Mapping, Optional

from monika.core.config.profile_applicator import ALL_TASK_ROLES
from monika.core.config.role_profiles import (
    _DECISION_MODEL_ROLES,
    get_role_capability_profile,
    resolve_canonical_task_role,
)
from monika.core.paths import get_repo_root

_VALID_MODEL_CLASSES: frozenset[str] = frozenset({"decision", "generation", "transcription", "embedding"})
_VALID_THINKING_LEVELS: tuple[str, ...] = ("none", "minimal", "low", "medium", "high", "max")

_ROUTER_PREFIXES: tuple[str, ...] = (
    "openrouter/",
    "9router/",
    "9r/",
    "kr/",
    "if/",
    "oc/",
    "ocz/",
    "mmf/",
    "gc/",
    "af/",
    "ag/",
    "cx/",
    "cc/",
    "gh/",
    "combo/",
    "opencode/",
)
_VENDOR_PREFIXES: tuple[str, ...] = (
    "anthropic/",
    "google/",
    "openai/",
    "deepseek/",
    "groq/",
    "meta-llama/",
    "qwen/",
    "mistralai/",
    "z-ai/",
    "nvidia/",
    "cohere/",
    "inception/",
    "liquid/",
    "jaredpalmer/",
    "typesafe/",
)

_DECISION_MODEL_ALIASES: dict[str, str] = {
    "kev": "kev-4b",
    "kev-4b": "kev-4b",
    "jaredpalmer/kev-4b": "kev-4b",
    "liquid-d1": "liquid-d1",
    "lfm-7b-d1": "lfm-2.5-2.6b",
    "lfm-2.5-2.6b": "lfm-2.5-2.6b",
    "luna-decision": "luna-decision",
    "luna/decision": "luna-decision",
    "gpt-6-luna-decision": "gpt-6-luna-decision",
    "gpt-6-luna-decisions": "gpt-6-luna-decision",
    "mercury-decide": "mercury-decide",
    "mercury/decide": "mercury-decide",
    "mercury-2.5": "mercury-decide",
    "gemini-decision-1": "gemini-decision-1",
    "jev-latest": "jev-latest",
    "jev-1.13": "jev-1.13",
    "jev-1.13-free": "jev-1.13-free",
    "jev-router": "jev-latest",
}

_DECISION_ONLY_MODELS: frozenset[str] = frozenset(
    {
        "gemini-decision-1",
        "jev-latest",
        "jev-1.13",
        "jev-1.13-free",
        "luna-decision",
        "gpt-6-luna-decision",
        "gpt-6-luna-decisions",
        "mercury-decide",
        "mercury-2.5",
        "liquid-d1",
        "lfm-2.5-2.6b",
        "kev",
        "kev-4b",
    }
)

_TRANSCRIPTION_MODELS: frozenset[str] = frozenset(
    {
        "whisper-large-v3",
        "whisper-large-v3-turbo",
        "gemini-3.5-transcribe-live",
    }
)

_DECISION_COMPATIBLE_ROLES: frozenset[str] = frozenset(_DECISION_MODEL_ROLES) | frozenset(
    {
        "stage1_shadow_check",
        "stage2_prescreen",
        "news_classification",
        "news_classification_verifier",
        "fundamental_verifier",
        "adjudication_verifier",
        "pattern_context_verifier",
        "adversarial_check",
    }
)

_SEMANTIC_ROLE_ALIASES: dict[str, tuple[str, ...]] = {
    "modelmu": ("chat_medium", "chat_deep"),
    "chat": ("chat_medium", "chat_deep"),
    "chat_model": ("chat_medium", "chat_deep"),
    "interactive": ("chat_medium", "chat_deep"),
    "kamu": ("chat_medium", "chat_deep"),
    "chat_fast": ("chat_fast",),
    "chat fast": ("chat_fast",),
    "quick": ("chat_fast",),
    "chat_medium": ("chat_medium",),
    "chat medium": ("chat_medium",),
    "balanced": ("chat_medium",),
    "chat_deep": ("chat_deep",),
    "chat deep": ("chat_deep",),
    "deep": ("chat_deep",),
    "agen fundamental": ("stage1_fundamental",),
    "fundamental": ("stage1_fundamental",),
    "stage1": ("stage1_fundamental",),
    "per asset": ("stage2_per_asset_primary",),
    "per_asset": ("stage2_per_asset_primary",),
    "stage2": ("stage2_per_asset_primary",),
    "debate": ("debate_judge",),
    "judge": ("debate_judge",),
    "coding": ("coding_agent",),
    "research": ("deep_research",),
    "voice": ("voice_transcription",),
    "transcribe": ("voice_transcription",),
    "stt": ("voice_transcription",),
}

_CANONICAL_ROLE_SET: frozenset[str] = frozenset(ALL_TASK_ROLES)


@dataclass(frozen=True)
class ModelCompatibilityResult:
    """Typed outcome of validating a model assignment against a Monika task role."""

    ok: bool
    reason_code: str
    canonical_role: str
    raw_model_id: str
    canonical_model_id: str
    model_class: str = "generation"
    provider: str = ""
    supports_tool_calling: bool = True
    supports_vision: bool = False
    recommended_thinking: Optional[str] = None
    error: Optional[str] = None


@lru_cache(maxsize=1)
def load_static_capabilities_catalog() -> dict[str, dict[str, Any]]:
    """Read static model capability entries from ``capabilities_catalog.json`` without outer imports."""
    catalog_path = get_repo_root() / "src" / "monika" / "infrastructure" / "providers" / "capabilities_catalog.json"
    if not catalog_path.is_file():
        return {}
    raw = json.loads(catalog_path.read_text(encoding="utf-8"))
    models = raw.get("models") if isinstance(raw, dict) else None
    if not isinstance(models, dict):
        return {}
    return {str(k).lower(): dict(v) for k, v in models.items() if isinstance(v, dict)}


def normalize_model_identifier(raw_model: str, *, explicit_provider: str = "") -> tuple[str, str, str]:
    """Normalize provider prefixes/tags and return ``(raw_clean, canonical_id, inferred_provider)``."""
    raw_clean = (raw_model or "").strip()
    inferred_provider = (explicit_provider or "").strip().lower()
    if not raw_clean:
        return "", "", inferred_provider

    work = raw_clean.lower()
    for prefix in ("antigravity@", "agy@"):
        if work.startswith(prefix):
            inferred_provider = inferred_provider or "antigravity"
            _, _, remainder = work.partition(":")
            if remainder:
                work = remainder.strip()
            break
    for prefix, prov in (
        ("antigravity:", "antigravity"),
        ("antigravity/", "antigravity"),
        ("agy:", "antigravity"),
        ("agy/", "antigravity"),
        ("openrouter/", "openrouter"),
    ):
        if work.startswith(prefix):
            inferred_provider = inferred_provider or prov
            work = work[len(prefix) :].strip()
            break

    changed = True
    while changed:
        changed = False
        for rp in _ROUTER_PREFIXES:
            if rp == "openrouter/":
                continue
            if work.startswith(rp):
                inferred_provider = inferred_provider or "ninerouter"
                work = work[len(rp) :].strip()
                changed = True
                break

    for suffix in (":free", ":thinking"):
        if work.endswith(suffix):
            work = work[: -len(suffix)]
    if "@" in work and not work.startswith("@"):
        work, _, route_hint = work.partition("@")
        inferred_provider = inferred_provider or route_hint

    vendor_stripped = work
    for vp in _VENDOR_PREFIXES:
        if vendor_stripped.startswith(vp):
            inferred_provider = inferred_provider or vp.rstrip("/")
            vendor_stripped = vendor_stripped[len(vp) :]
            break

    alias_target = _DECISION_MODEL_ALIASES.get(work) or _DECISION_MODEL_ALIASES.get(vendor_stripped)
    canonical = alias_target or vendor_stripped
    return raw_clean, canonical, inferred_provider


def determine_model_class(model_id: str, catalog_entry: Mapping[str, Any]) -> str:
    """Resolve explicit model class: ``decision`` | ``transcription`` | ``embedding`` | ``generation``."""
    explicit = str(catalog_entry.get("model_class") or "").strip().lower()
    if explicit in _VALID_MODEL_CLASSES:
        return explicit
    _, canonical, _ = normalize_model_identifier(model_id)
    raw_low = model_id.strip().lower()
    if (
        catalog_entry.get("supports_native_decisions") is True
        or canonical in _DECISION_ONLY_MODELS
        or raw_low in _DECISION_ONLY_MODELS
    ):
        return "decision"
    if canonical in _TRANSCRIPTION_MODELS or "whisper" in canonical or "transcribe" in canonical:
        return "transcription"
    if "embedding" in canonical or canonical.startswith("embed-"):
        return "embedding"
    return "generation"


def _lookup_catalog_entry(
    raw_model: str,
    *,
    settings: Optional[Mapping[str, Any]] = None,
    static_catalog: Optional[Mapping[str, Mapping[str, Any]]] = None,
) -> tuple[Optional[dict[str, Any]], str]:
    raw_clean, canonical, inferred_provider = normalize_model_identifier(raw_model)
    raw_low = raw_clean.lower()

    llm_cfg = settings.get("llm") if isinstance(settings, Mapping) else None
    runtime_catalog = llm_cfg.get("model_catalog") if isinstance(llm_cfg, Mapping) else None
    if isinstance(runtime_catalog, Mapping):
        for key, entry in runtime_catalog.items():
            if not isinstance(entry, Mapping):
                continue
            key_str = str(key).strip()
            key_norm = normalize_model_identifier(key_str)[1]
            entry_model = str(entry.get("model_name") or "").strip()
            entry_norm = normalize_model_identifier(entry_model)[1] if entry_model else ""
            if raw_low == key_str.lower() or (canonical and (canonical == key_norm or canonical == entry_norm)):
                resolved = dict(entry)
                prov = str(resolved.get("provider") or inferred_provider or "")
                return resolved, prov

    static = static_catalog if static_catalog is not None else load_static_capabilities_catalog()
    for probe in (raw_low, canonical):
        if probe and probe in static:
            return dict(static[probe]), inferred_provider

    # Check stripped raw path without leading router prefix (e.g. google/gemma-4-31b:free)
    for key_id, entry in static.items():
        if normalize_model_identifier(key_id)[1] == canonical and canonical:
            return dict(entry), inferred_provider

    return None, inferred_provider


def resolve_semantic_target_roles(target: str) -> list[str]:
    """Resolve user-friendly target role aliases (e.g. ``modelmu``, ``agen fundamental``) to canonical roles."""
    clean = (target or "").strip()
    if not clean:
        return []
    lowered = clean.lower()
    if lowered in _SEMANTIC_ROLE_ALIASES:
        return list(_SEMANTIC_ROLE_ALIASES[lowered])
    canonical = resolve_canonical_task_role(clean, warn=False)
    if canonical in _CANONICAL_ROLE_SET:
        return [canonical]
    return []


def resolve_effective_thinking(
    role_name: str,
    *,
    requested_thinking: Optional[str] = None,
    existing_role_cfg: Optional[Mapping[str, Any]] = None,
    model_caps: Optional[Mapping[str, Any]] = None,
) -> Optional[str]:
    """Determine valid thinking level via explicit arg -> role inheritance -> catalog default -> safe tier."""
    if requested_thinking is not None:
        clean_req = requested_thinking.strip().lower()
        return clean_req if clean_req in _VALID_THINKING_LEVELS else "medium"
    if isinstance(existing_role_cfg, Mapping):
        existing_val = existing_role_cfg.get("thinking")
        if isinstance(existing_val, str) and existing_val.strip().lower() in _VALID_THINKING_LEVELS:
            return existing_val.strip().lower()
        if isinstance(existing_val, Mapping):
            primary_val = existing_val.get("primary")
            if isinstance(primary_val, str) and primary_val.strip().lower() in _VALID_THINKING_LEVELS:
                return primary_val.strip().lower()
    if isinstance(model_caps, Mapping):
        cat_think = model_caps.get("default_thinking")
        if isinstance(cat_think, str) and cat_think.strip().lower() in _VALID_THINKING_LEVELS:
            return cat_think.strip().lower()
    profile = get_role_capability_profile(role_name)
    if profile.default_thinking_budget == 0:
        return "none"
    return "medium"


def validate_model_role_compatibility(
    model_id: str,
    role_name: str,
    *,
    slot: str = "primary",
    settings: Optional[Mapping[str, Any]] = None,
    static_catalog: Optional[Mapping[str, Mapping[str, Any]]] = None,
    allow_uncataloged: bool = False,
) -> ModelCompatibilityResult:
    """Enforce fail-closed model-to-role compatibility rules across tools and HTTP endpoints."""
    raw_clean, canonical_model, inferred_provider = normalize_model_identifier(model_id)
    canonical_role = resolve_canonical_task_role((role_name or "").strip(), warn=False)
    if canonical_role not in _CANONICAL_ROLE_SET:
        return ModelCompatibilityResult(
            ok=False,
            reason_code="unknown_role",
            canonical_role=canonical_role,
            raw_model_id=raw_clean,
            canonical_model_id=canonical_model,
            error=f"Unknown canonical task role '{role_name}'.",
        )

    if not raw_clean:
        return ModelCompatibilityResult(
            ok=False,
            reason_code="empty_model",
            canonical_role=canonical_role,
            raw_model_id=raw_clean,
            canonical_model_id=canonical_model,
            error="Model identifier cannot be empty.",
        )

    entry, provider = _lookup_catalog_entry(
        raw_clean,
        settings=settings,
        static_catalog=static_catalog,
    )
    if entry is None:
        if not allow_uncataloged:
            return ModelCompatibilityResult(
                ok=False,
                reason_code="uncataloged_model",
                canonical_role=canonical_role,
                raw_model_id=raw_clean,
                canonical_model_id=canonical_model,
                provider=provider or inferred_provider,
                error=(
                    f"Model '{raw_clean}' is not in the model catalog (fail-closed). "
                    "Register it first in llm.model_catalog or pass auto_catalog=True with provider metadata."
                ),
            )
        entry = {}

    model_class = determine_model_class(raw_clean, entry)
    supports_tool_calling = bool(entry.get("supports_tool_calling", entry.get("supports_tool_choice", True)))
    supports_vision = bool(entry.get("supports_vision", False))
    role_cfg = None
    if isinstance(settings, Mapping):
        role_cfg = ((settings.get("llm") or {}).get("task_roles") or {}).get(canonical_role)
    recommended_thinking = resolve_effective_thinking(
        canonical_role,
        existing_role_cfg=role_cfg if isinstance(role_cfg, Mapping) else None,
        model_caps=entry,
    )

    if model_class == "embedding":
        return ModelCompatibilityResult(
            ok=False,
            reason_code="class_mismatch_embedding",
            canonical_role=canonical_role,
            raw_model_id=raw_clean,
            canonical_model_id=canonical_model,
            model_class=model_class,
            provider=provider,
            supports_tool_calling=supports_tool_calling,
            supports_vision=supports_vision,
            recommended_thinking=recommended_thinking,
            error=f"Embedding model '{raw_clean}' cannot be assigned to task role '{canonical_role}'.",
        )

    if canonical_role == "voice_transcription":
        is_audio_gemini = model_class == "generation" and "gemini" in canonical_model
        if model_class != "transcription" and not is_audio_gemini:
            return ModelCompatibilityResult(
                ok=False,
                reason_code="class_mismatch_transcription_role",
                canonical_role=canonical_role,
                raw_model_id=raw_clean,
                canonical_model_id=canonical_model,
                model_class=model_class,
                provider=provider,
                supports_tool_calling=supports_tool_calling,
                supports_vision=supports_vision,
                recommended_thinking=recommended_thinking,
                error=(
                    f"Model '{raw_clean}' (class={model_class}) is incompatible with speech-to-text role "
                    "'voice_transcription'."
                ),
            )
    elif model_class == "transcription":
        return ModelCompatibilityResult(
            ok=False,
            reason_code="class_mismatch_transcription_model",
            canonical_role=canonical_role,
            raw_model_id=raw_clean,
            canonical_model_id=canonical_model,
            model_class=model_class,
            provider=provider,
            supports_tool_calling=supports_tool_calling,
            supports_vision=supports_vision,
            recommended_thinking=recommended_thinking,
            error=(
                f"Transcription model '{raw_clean}' can only be assigned to 'voice_transcription', "
                f"not '{canonical_role}'."
            ),
        )

    if model_class == "decision" and canonical_role not in _DECISION_COMPATIBLE_ROLES:
        return ModelCompatibilityResult(
            ok=False,
            reason_code="class_mismatch_decision_to_generation",
            canonical_role=canonical_role,
            raw_model_id=raw_clean,
            canonical_model_id=canonical_model,
            model_class=model_class,
            provider=provider,
            supports_tool_calling=supports_tool_calling,
            supports_vision=supports_vision,
            recommended_thinking=recommended_thinking,
            error=(
                f"Decision-only model '{raw_clean}' is incompatible with generation/reasoning role '{canonical_role}'."
            ),
        )

    if canonical_role in _DECISION_MODEL_ROLES and slot == "primary" and model_class != "decision":
        return ModelCompatibilityResult(
            ok=False,
            reason_code="class_mismatch_generation_to_decision",
            canonical_role=canonical_role,
            raw_model_id=raw_clean,
            canonical_model_id=canonical_model,
            model_class=model_class,
            provider=provider,
            supports_tool_calling=supports_tool_calling,
            supports_vision=supports_vision,
            recommended_thinking=recommended_thinking,
            error=(
                f"Generation model '{raw_clean}' cannot replace decision-class model on low-latency role "
                f"'{canonical_role}' primary slot."
            ),
        )

    profile = get_role_capability_profile(canonical_role)
    if (
        slot == "primary"
        and profile.allowed_tool_categories
        and canonical_role != "adversarial_check"
        and not supports_tool_calling
    ):
        return ModelCompatibilityResult(
            ok=False,
            reason_code="missing_tool_calling",
            canonical_role=canonical_role,
            raw_model_id=raw_clean,
            canonical_model_id=canonical_model,
            model_class=model_class,
            provider=provider,
            supports_tool_calling=supports_tool_calling,
            supports_vision=supports_vision,
            recommended_thinking=recommended_thinking,
            error=(
                f"Model '{raw_clean}' has supports_tool_calling=False, which is incompatible with "
                f"tool-enabled role '{canonical_role}'."
            ),
        )

    return ModelCompatibilityResult(
        ok=True,
        reason_code="compatible",
        canonical_role=canonical_role,
        raw_model_id=raw_clean,
        canonical_model_id=canonical_model,
        model_class=model_class,
        provider=provider,
        supports_tool_calling=supports_tool_calling,
        supports_vision=supports_vision,
        recommended_thinking=recommended_thinking,
    )


__all__ = [
    "ModelCompatibilityResult",
    "determine_model_class",
    "load_static_capabilities_catalog",
    "normalize_model_identifier",
    "resolve_effective_thinking",
    "resolve_semantic_target_roles",
    "validate_model_role_compatibility",
]
