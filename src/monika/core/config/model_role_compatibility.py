"""
Model-to-Role Compatibility Guard (Single Source of Truth in core.config).

Enforces explicit model class boundaries (``decision`` vs ``generation`` vs
``transcription`` vs ``embedding``), fail-closed catalog verification over the
Unified Dynamic Model & Provider Catalog (UDMC), semantic role aliases,
thinking defaults/inheritance, and tool-calling capability checks.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Optional

from monika.core.config.antigravity_spec import is_antigravity_provider
from monika.core.config.profile_applicator import ALL_TASK_ROLES
from monika.core.config.role_profiles import (
    _DECISION_MODEL_ROLES,
    get_role_capability_profile,
    resolve_canonical_task_role,
)
from monika.core.models.resolver import resolve_model_entry, split_provider_prefix
from monika.core.models.schema import ModelSpec
from monika.core.models.store import ModelCatalogStore

_VALID_MODEL_CLASSES: frozenset[str] = frozenset({"decision", "generation", "transcription", "embedding"})
_VALID_THINKING_LEVELS: tuple[str, ...] = ("none", "minimal", "low", "medium", "high", "max")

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


def _spec_to_catalog_dict(spec: ModelSpec) -> dict[str, Any]:
    return {
        "provider": spec.provider,
        "model_name": spec.wire_model,
        "model_class": spec.capabilities.model_class,
        "context_window": spec.capabilities.context_window,
        "max_output_tokens": spec.capabilities.max_output_tokens,
        "supports_tool_calling": spec.capabilities.supports_tool_calling,
        "supports_caching": spec.capabilities.supports_caching,
        "supports_vision": spec.capabilities.supports_vision,
        "supports_native_decisions": spec.capabilities.supports_native_decisions,
        "default_thinking": spec.reasoning.default_effort,
        "cost_tier": spec.cost_tier,
        "deprecated": spec.status in ("deprecated", "disabled"),
    }


def _strip_route_tags(work: str) -> tuple[str, str]:
    for suffix in (":free", ":thinking"):
        if work.endswith(suffix):
            work = work[: -len(suffix)]
    route_hint = ""
    if "@" in work and not work.startswith("@"):
        head_ag, _, tail_ag = work.partition("@")
        if ":" not in tail_ag and "/" not in tail_ag and is_antigravity_provider(work):
            return "antigravity", ""
        if not is_antigravity_provider(head_ag):
            work = head_ag
            route_hint = tail_ag
    return work, route_hint


def normalize_model_identifier(raw_model: str, *, explicit_provider: str = "") -> tuple[str, str, str]:
    """Normalize provider prefixes/tags using UDMC catalog and return ``(raw_clean, canonical_id, inferred_provider)``."""
    raw_clean = (raw_model or "").strip()
    inferred_provider = (explicit_provider or "").strip().lower()
    if not raw_clean:
        return "", "", inferred_provider

    work, route_hint = _strip_route_tags(raw_clean.lower())
    if work == "antigravity" and is_antigravity_provider(raw_clean.lower()):
        return raw_clean, "antigravity", inferred_provider or "antigravity"

    snap = ModelCatalogStore.get_instance().get_snapshot()
    split_prov, bare = split_provider_prefix(work, snap)
    if split_prov:
        base_split = split_prov.split("@", 1)[0]
        inferred_provider = inferred_provider or ("ninerouter" if base_split == "ninerouter" else base_split)
        work = bare

    # Strip secondary vendor namespace (e.g. openrouter/anthropic/claude-opus-5.5 -> claude-opus-5.5)
    resolved_id, spec = resolve_model_entry(work, snap, provider_hint=inferred_provider or None)
    if spec is None and "/" in work:
        vendor_head, vendor_tail = work.split("/", 1)
        if not inferred_provider:
            inferred_provider = vendor_head
        resolved_tail, tail_spec = resolve_model_entry(vendor_tail, snap, provider_hint=inferred_provider or None)
        canonical = resolved_tail.lower() if tail_spec is not None else vendor_tail
        return raw_clean, canonical, inferred_provider or route_hint

    if spec is not None:
        return (
            raw_clean,
            work if work in snap.model_index else resolved_id.lower(),
            inferred_provider or spec.provider.split("@", 1)[0] or route_hint,
        )
    return raw_clean, work, inferred_provider or route_hint


def determine_model_class(model_id: str, catalog_entry: Mapping[str, Any]) -> str:
    """Resolve explicit model class: ``decision`` | ``transcription`` | ``embedding`` | ``generation``."""
    explicit = str(catalog_entry.get("model_class") or "").strip().lower()
    if explicit in _VALID_MODEL_CLASSES:
        return explicit
    _, canonical, _ = normalize_model_identifier(model_id)
    if (
        catalog_entry.get("supports_native_decisions") is True
        or canonical.endswith("-decision")
        or canonical.startswith("decision-")
    ):
        return "decision"
    if "whisper" in canonical or "transcribe" in canonical:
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
    _ = settings
    raw_clean, canonical, inferred_provider = normalize_model_identifier(raw_model)
    raw_low = raw_clean.lower()

    if static_catalog is not None:
        norm_static = {str(k).lower(): dict(v) for k, v in static_catalog.items() if isinstance(v, Mapping)}
        for probe in (raw_low, canonical):
            if probe and probe in norm_static:
                entry = norm_static[probe]
                prov = str(entry.get("provider") or inferred_provider or "")
                return entry, prov
        for key_id, entry in norm_static.items():
            if normalize_model_identifier(key_id)[1] == canonical and canonical:
                prov = str(entry.get("provider") or inferred_provider or "")
                return dict(entry), prov
        return None, inferred_provider

    snap = ModelCatalogStore.get_instance().get_snapshot()
    _, spec = resolve_model_entry(raw_clean, snap, provider_hint=inferred_provider or None)
    if spec is None and canonical and canonical != raw_low:
        _, spec = resolve_model_entry(canonical, snap, provider_hint=inferred_provider or None)
    if spec is not None:
        return _spec_to_catalog_dict(spec), inferred_provider or spec.provider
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
                    f"Model '{raw_clean}' is not in the UDMC catalog (fail-closed). "
                    "Register it first via 'monika models add' or /api/v1/config/models."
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
            error=f"Decision-only model '{raw_clean}' is incompatible with generation/reasoning role '{canonical_role}'.",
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
    "normalize_model_identifier",
    "resolve_effective_thinking",
    "resolve_semantic_target_roles",
    "validate_model_role_compatibility",
]
