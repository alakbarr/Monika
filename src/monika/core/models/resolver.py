# ==============================================================================
# File: core/models/resolver.py
# ==============================================================================

"""
Canonical pure-logic resolver over `ModelCatalogSnapshot` for prefixes, aliases, routes,
capabilities, pricing, reasoning efforts, rate limits, prompt caching, and router matrices.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from typing import Optional

from monika.core.config._antigravity_primitives import (
    PAID_ANTIGRAVITY_AUTH_METHODS,
    parse_antigravity_provider_spec,
)
from monika.core.models.schema import (
    CapabilitiesSpec,
    ModelSpec,
    OpenCodeDialect,
    PricingSpec,
    ProtocolDriver,
    ProviderSpec,
    RateLimitSpec,
    ReasoningSpec,
)
from monika.core.models.store import ModelCatalogSnapshot, ModelCatalogStore

DEFAULT_SAFE_CAPABILITIES = CapabilitiesSpec()
DEFAULT_SAFE_REASONING = ReasoningSpec()
DEFAULT_SAFE_PRICING = PricingSpec()


@dataclass(frozen=True)
class ResolvedModelRoute:
    """Resolved runtime execution route for a `(model_id, provider)` pair."""

    canonical_model_id: str
    provider_id: str
    base_provider_id: str
    antigravity_profile_id: Optional[str]
    wire_model: str
    protocol: ProtocolDriver
    base_url: Optional[str]
    api_key_env: Optional[str]
    fallback_api_key_envs: tuple[str, ...]
    extra_headers: dict[str, str]
    extra_body: dict[str, object]
    enabled: bool
    provider_enabled: bool
    model_enabled: bool
    model_spec: Optional[ModelSpec]
    provider_spec: Optional[ProviderSpec]


def _get_snapshot(snapshot: Optional[ModelCatalogSnapshot]) -> ModelCatalogSnapshot:
    return snapshot if snapshot is not None else ModelCatalogStore.get_instance().get_snapshot()


def _normalize_provider_alias(raw_provider: Optional[str]) -> str:
    clean = str(raw_provider or "").strip().lower()
    if not clean:
        return ""
    if clean in ("9router", "nine_router", "9r"):
        return "ninerouter"
    if clean in ("opencode-go", "opencode_go"):
        return "opencode_go"
    if clean in ("google",):
        return "gemini"
    if clean in ("claude",):
        return "anthropic"
    ag_base, ag_prof = parse_antigravity_provider_spec(clean)
    if ag_prof is not None:
        return f"antigravity@{ag_prof}" if ag_prof != "default" else "antigravity"
    return ag_base


def split_provider_prefix(
    model_name: str,
    snapshot: Optional[ModelCatalogSnapshot] = None,
) -> tuple[Optional[str], str]:
    """Split an explicit provider/profile prefix from a model reference using catalog prefixes."""
    clean = str(model_name or "").strip()
    if not clean:
        return None, ""
    snap = _get_snapshot(snapshot)
    low = clean.lower()

    # Handle Antigravity profile prefixes explicitly (`antigravity@work/model` or `antigravity:model`)
    for sep in ("/", ":"):
        if sep in low:
            head, tail = clean.split(sep, 1)
            head_low = head.strip().lower()
            _, ag_prof = parse_antigravity_provider_spec(head_low)
            if ag_prof is not None and tail.strip():
                canon = f"antigravity@{ag_prof}" if ag_prof != "default" else "antigravity"
                return canon, tail.strip()

    # Check longest configured provider prefix first (keeping full wire ID if model matches exact key later)
    prefix_pairs: list[tuple[str, str]] = []
    for pid, pspec in snap.provider_index.items():
        canon_pid = pspec.id
        prefix_pairs.append((f"{pid}:", canon_pid))
        prefix_pairs.append((f"{pid}/", canon_pid))
        for pfx in pspec.prefixes:
            p_clean = pfx.strip().lower()
            if not p_clean.endswith(("/", ":")):
                prefix_pairs.append((f"{p_clean}/", canon_pid))
                prefix_pairs.append((f"{p_clean}:", canon_pid))
            else:
                prefix_pairs.append((p_clean, canon_pid))

    prefix_pairs.sort(key=lambda item: len(item[0]), reverse=True)
    for pfx, owner_pid in prefix_pairs:
        if low.startswith(pfx) and len(clean) > len(pfx):
            rem = clean[len(pfx) :].strip()
            # Keep router sub-prefixes (like openrouter org/model or 9router kr/model) when needed
            return owner_pid, rem

    return None, clean


def resolve_model_entry(
    model_name: Optional[str],
    snapshot: Optional[ModelCatalogSnapshot] = None,
    *,
    provider_hint: Optional[str] = None,
) -> tuple[str, Optional[ModelSpec]]:
    """Resolve a raw model identifier or alias against the catalog snapshot."""
    clean = str(model_name or "").strip()
    if not clean:
        return "", None
    snap = _get_snapshot(snapshot)
    low = clean.lower()

    explicit_prov, bare = split_provider_prefix(clean, snap)
    eff_prov = _normalize_provider_alias(provider_hint) or (explicit_prov.split("@", 1)[0] if explicit_prov else "")
    bare_low = bare.lower()

    # Check provider-scoped resolution FIRST when caller specified a provider or prefix
    if eff_prov and (eff_prov, bare_low) in snap.provider_canonical_index:
        canon_id = snap.provider_canonical_index[(eff_prov, bare_low)]
        return canon_id, snap.model_index[canon_id.lower()]

    if eff_prov and f"{eff_prov}/{bare_low}" in snap.model_index:
        cid = f"{eff_prov}/{bare_low}"
        return snap.canonical_id_by_lower[cid], snap.model_index[cid]

    if eff_prov and (eff_prov, bare_low) in snap.provider_wire_index:
        wire = snap.provider_wire_index[(eff_prov, bare_low)].lower()
        if (eff_prov, wire) in snap.provider_canonical_index:
            canon_id = snap.provider_canonical_index[(eff_prov, wire)]
            return canon_id, snap.model_index[canon_id.lower()]
        if wire in snap.model_index:
            return snap.canonical_id_by_lower[wire], snap.model_index[wire]

    if low in snap.model_index:
        return snap.canonical_id_by_lower[low], snap.model_index[low]

    if bare_low in snap.model_index:
        return snap.canonical_id_by_lower[bare_low], snap.model_index[bare_low]

    if bare_low in snap.global_alias_index:
        canon_id = snap.global_alias_index[bare_low]
        return canon_id, snap.model_index[canon_id.lower()]

    return clean, None


def infer_opencode_dialect(wire_model: str) -> OpenCodeDialect:
    """Fallback dialect rule for newly discovered/uncataloged OpenCode wire models."""
    low = wire_model.strip().lower()
    if low.startswith("jev-") or low.endswith("-decision"):
        return "systemone"
    if low.startswith("gemini-"):
        return "generate-content"
    if low.startswith("claude-"):
        return "messages"
    if low.startswith(("gpt-", "grok-", "muse-")):
        return "responses"
    return "chat-completions"


def resolve_wire_model(
    provider_id: str,
    model_id: str,
    snapshot: Optional[ModelCatalogSnapshot] = None,
) -> str:
    """Resolve provider-specific upstream wire model name cleanly across 39+ overlapping aliases."""
    snap = _get_snapshot(snapshot)
    norm_prov = _normalize_provider_alias(provider_id)
    base_prov = norm_prov.split("@", 1)[0]
    clean_model = str(model_id or "").strip()
    _, bare = split_provider_prefix(clean_model, snap)
    low_clean = clean_model.lower()
    low_bare = bare.lower()

    if (base_prov, low_clean) in snap.provider_wire_index:
        return snap.provider_wire_index[(base_prov, low_clean)]
    if (base_prov, low_bare) in snap.provider_wire_index:
        return snap.provider_wire_index[(base_prov, low_bare)]

    _, spec = resolve_model_entry(clean_model, snap, provider_hint=base_prov)
    if spec is not None:
        if base_prov in spec.provider_wire_models:
            return spec.provider_wire_models[base_prov]
        return spec.wire_model

    # 9Router preserves sub-prefixes such as kr/, gc/, oc/, etc.; strip only 9router/ itself
    if base_prov == "ninerouter" and low_clean.startswith(("9router/", "9router:", "9r/", "9r:")):
        return bare
    return bare or clean_model


def resolve_effective_base_url(
    provider_spec: Optional[ProviderSpec],
    model_spec: Optional[ModelSpec] = None,
) -> Optional[str]:
    """Resolve effective base_url respecting safe env override (`base_url_env`), model override, then provider."""
    if model_spec is not None and model_spec.base_url:
        return model_spec.base_url
    if provider_spec is None:
        return None
    if provider_spec.base_url_env:
        env_val = os.environ.get(provider_spec.base_url_env, "").strip()
        if env_val:
            return env_val
    return provider_spec.base_url


def resolve_route(
    model_name: str,
    snapshot: Optional[ModelCatalogSnapshot] = None,
    *,
    provider_hint: Optional[str] = None,
    task_role_provider: Optional[str] = None,
) -> ResolvedModelRoute:
    """Resolve full execution route, enforcing provider/model enabled invariants fail-closed."""
    snap = _get_snapshot(snapshot)
    explicit_prov, bare = split_provider_prefix(model_name, snap)
    norm_explicit = _normalize_provider_alias(explicit_prov) if explicit_prov else ""
    norm_role_prov = _normalize_provider_alias(task_role_provider)
    norm_hint = _normalize_provider_alias(provider_hint)

    canon_id, model_spec = resolve_model_entry(
        model_name,
        snap,
        provider_hint=norm_explicit or norm_role_prov or norm_hint,
    )
    if norm_explicit:
        chosen_prov = norm_explicit
    elif norm_role_prov:
        chosen_prov = norm_role_prov
    elif model_spec is not None:
        chosen_prov = _normalize_provider_alias(model_spec.provider)
    elif norm_hint:
        chosen_prov = norm_hint
    else:
        chosen_prov = "openrouter"

    base_prov = chosen_prov.split("@", 1)[0]
    ag_prof: Optional[str] = None
    if base_prov == "antigravity":
        ag_prof = chosen_prov.split("@", 1)[1] if "@" in chosen_prov else "default"

    provider_spec = snap.provider_index.get(base_prov)
    wire = resolve_wire_model(chosen_prov, model_name, snap)

    protocol: ProtocolDriver = "openai_chat"
    if model_spec is not None and model_spec.protocol is not None:
        protocol = model_spec.protocol
    elif provider_spec is not None:
        protocol = provider_spec.protocol

    headers = dict(provider_spec.default_headers) if provider_spec else {}
    if model_spec is not None and model_spec.extra_headers:
        headers.update(model_spec.extra_headers)

    body = dict(model_spec.extra_body) if model_spec else {}
    api_key_env = (model_spec.api_key_env if model_spec and model_spec.api_key_env else None) or (
        provider_spec.api_key_env if provider_spec else None
    )
    fallback_envs = tuple(provider_spec.fallback_api_key_envs) if provider_spec else ()
    prov_enabled = provider_spec.enabled if provider_spec is not None else False
    mod_enabled = (model_spec.status == "active") if model_spec is not None else True

    return ResolvedModelRoute(
        canonical_model_id=canon_id or bare or model_name,
        provider_id=chosen_prov,
        base_provider_id=base_prov,
        antigravity_profile_id=ag_prof,
        wire_model=wire,
        protocol=protocol,
        base_url=resolve_effective_base_url(provider_spec, model_spec),
        api_key_env=api_key_env,
        fallback_api_key_envs=fallback_envs,
        extra_headers=headers,
        extra_body=body,
        enabled=bool(prov_enabled and mod_enabled),
        provider_enabled=prov_enabled,
        model_enabled=mod_enabled,
        model_spec=model_spec,
        provider_spec=provider_spec,
    )


def is_model_compatible_with_provider(
    model_name: str,
    provider_id: str,
    snapshot: Optional[ModelCatalogSnapshot] = None,
) -> bool:
    """Determine whether `model_name` can legally route through `provider_id` using catalog data."""
    snap = _get_snapshot(snapshot)
    norm_prov = _normalize_provider_alias(provider_id).split("@", 1)[0]
    prov_spec = snap.provider_index.get(norm_prov)
    if prov_spec is None:
        return False

    explicit_prov, bare = split_provider_prefix(model_name, snap)
    if explicit_prov:
        explicit_base = explicit_prov.split("@", 1)[0]
        if explicit_base == norm_prov:
            return True
        if prov_spec.kind == "router":
            return True
        return False

    low_bare = bare.lower()
    if (norm_prov, low_bare) in snap.provider_wire_index:
        return True

    _, spec = resolve_model_entry(model_name, snap, provider_hint=norm_prov)
    if spec is not None:
        spec_base = _normalize_provider_alias(spec.provider).split("@", 1)[0]
        if spec_base == norm_prov or norm_prov in spec.provider_wire_models:
            return True
        # Gemini direct-only endpoints (decision/interaction) must never hijack into routers or local ACP bridges
        if spec_base == "gemini" and (
            spec.capabilities.model_class in ("decision", "interaction")
            or low_bare.startswith(("gemini-decision", "antigravity-preview-"))
        ):
            return False
    return prov_spec.kind in ("router", "local")


def get_capabilities(
    model_name: Optional[str],
    snapshot: Optional[ModelCatalogSnapshot] = None,
    *,
    provider_hint: Optional[str] = None,
) -> CapabilitiesSpec:
    """Return catalog CapabilitiesSpec or fail-closed conservative `DEFAULT_SAFE_CAPABILITIES`."""
    snap = _get_snapshot(snapshot)
    _, spec = resolve_model_entry(model_name, snap, provider_hint=provider_hint)
    if spec is not None:
        return spec.capabilities
    return DEFAULT_SAFE_CAPABILITIES


def resolve_effective_context_window(
    model_name: Optional[str],
    snapshot: Optional[ModelCatalogSnapshot] = None,
    *,
    provider_name: Optional[str] = None,
    proxy_limit: Optional[int] = None,
) -> int:
    """Resolve context window: proxy limit -> model spec -> provider default -> fail-closed 32768."""
    if proxy_limit is not None and proxy_limit > 0:
        return int(proxy_limit)
    snap = _get_snapshot(snapshot)
    _, spec = resolve_model_entry(model_name, snap, provider_hint=provider_name)
    if spec is not None:
        return spec.capabilities.context_window
    if provider_name:
        base_p = _normalize_provider_alias(provider_name).split("@", 1)[0]
        pspec = snap.provider_index.get(base_p)
        if pspec is not None:
            return pspec.default_context_window
    return DEFAULT_SAFE_CAPABILITIES.context_window


def resolve_effective_max_tokens(
    model_name: Optional[str],
    snapshot: Optional[ModelCatalogSnapshot] = None,
    *,
    provider_name: Optional[str] = None,
    requested_max_tokens: Optional[int] = None,
    thinking_budget: int = 0,
    min_answer_headroom: int = 4096,
) -> int:
    """Resolve output token ceiling clamping requested/thinking budget safely against catalog ceiling."""
    caps = get_capabilities(model_name, snapshot, provider_hint=provider_name)
    ceiling = caps.max_output_tokens
    if requested_max_tokens is None or requested_max_tokens <= 0:
        base = min(ceiling, max(min_answer_headroom, 4096))
    else:
        base = min(ceiling, int(requested_max_tokens))
    if thinking_budget > 0 and caps.context_window > ceiling:
        needed = int(thinking_budget) + min(ceiling, min_answer_headroom)
        return min(ceiling, max(base, needed))
    return base


def resolve_pricing(
    model_name: Optional[str],
    snapshot: Optional[ModelCatalogSnapshot] = None,
    *,
    provider_hint: Optional[str] = None,
) -> PricingSpec:
    """Return catalog PricingSpec for a model (defaults fail-closed to non-free per-token $0 unknown)."""
    snap = _get_snapshot(snapshot)
    _, spec = resolve_model_entry(model_name, snap, provider_hint=provider_hint)
    if spec is not None:
        return spec.pricing
    return DEFAULT_SAFE_PRICING


def is_model_paid(
    model_name: Optional[str],
    provider: Optional[str] = None,
    is_direct_free_tier: Optional[bool] = None,
    *,
    plan: Optional[str] = None,
    auth_method: Optional[str] = None,
    snapshot: Optional[ModelCatalogSnapshot] = None,
) -> bool:
    """Determine whether invoking `model_name` incurs marginal USD cost."""
    clean = str(model_name or "").strip().lower()
    if not clean:
        return False
    snap = _get_snapshot(snapshot)
    norm_p = _normalize_provider_alias(provider)
    base_p = norm_p.split("@", 1)[0]

    if base_p == "antigravity" or auth_method:
        if auth_method in PAID_ANTIGRAVITY_AUTH_METHODS:
            return True
        if auth_method in ("oauth-personal", "oauth-business"):
            return False

    if base_p in ("opencode", "opencode_go"):
        if plan and plan.strip().lower() in ("go", "free"):
            return False

    pricing = resolve_pricing(clean, snap, provider_hint=base_p or None)
    if pricing.is_free or pricing.billing_mode in ("free", "local", "subscription"):
        return False
    if clean.endswith(":free") or clean == "openrouter/free":
        return False
    if is_direct_free_tier and pricing.free_tier_eligible:
        return False
    return True


def resolve_reasoning_config(
    model_name: Optional[str],
    snapshot: Optional[ModelCatalogSnapshot] = None,
    *,
    provider_hint: Optional[str] = None,
) -> ReasoningSpec:
    """Return declarative reasoning capability specification."""
    snap = _get_snapshot(snapshot)
    _, spec = resolve_model_entry(model_name, snap, provider_hint=provider_hint)
    if spec is not None:
        return spec.reasoning
    return DEFAULT_SAFE_REASONING


def resolve_rate_limits(
    model_name: Optional[str],
    snapshot: Optional[ModelCatalogSnapshot] = None,
    *,
    provider_hint: Optional[str] = None,
) -> RateLimitSpec:
    """Return model-level rate limits from catalog snapshot."""
    snap = _get_snapshot(snapshot)
    _, spec = resolve_model_entry(model_name, snap, provider_hint=provider_hint)
    if spec is not None:
        return spec.rate_limits
    return RateLimitSpec()


def resolve_cache_config(
    model_name: Optional[str],
    snapshot: Optional[ModelCatalogSnapshot] = None,
    *,
    provider_hint: Optional[str] = None,
) -> tuple[bool, str, Optional[int], bool]:
    """Return `(supports_caching, prompt_cache_strategy, min_cache_tokens, is_zero_roi_free)`."""
    snap = _get_snapshot(snapshot)
    _, spec = resolve_model_entry(model_name, snap, provider_hint=provider_hint)
    if spec is None:
        return False, "none", None, False
    is_zero_roi = spec.pricing.is_free or spec.pricing.billing_mode == "free"
    return (
        spec.capabilities.supports_caching,
        spec.capabilities.prompt_cache_strategy,
        spec.capabilities.min_cache_tokens,
        is_zero_roi,
    )


def query_models_by_tags(
    tags: set[str] | tuple[str, ...] | list[str],
    snapshot: Optional[ModelCatalogSnapshot] = None,
    *,
    only_enabled: bool = True,
) -> list[ModelSpec]:
    """Query active catalog models containing ALL requested tags."""
    snap = _get_snapshot(snapshot)
    required = {t.strip().lower() for t in tags if t.strip()}
    out: list[ModelSpec] = []
    for mid in sorted(snap.document.models):
        spec = snap.document.models[mid]
        if only_enabled and spec.status != "active":
            continue
        spec_tags = {t.strip().lower() for t in spec.tags}
        if required.issubset(spec_tags):
            out.append(spec)
    return out


def canonical_gemini_model_name(model_name: str) -> str:
    """Normalize Gemini model name to canonical form (strip provider prefixes, -high, resolve aliases)."""
    if not model_name:
        return ""
    m = model_name.strip()
    prefixes = ("models/", "gc/", "ag/", "google/", "gemini:")
    changed = True
    while changed:
        changed = False
        for prefix in prefixes:
            if m.startswith(prefix):
                m = m[len(prefix) :]
                changed = True
    if m.endswith("-high"):
        m = m[:-5]
    try:
        snap = ModelCatalogStore.get_instance().get_snapshot()
        resolved = resolve_wire_model("gemini", m, snap)
        return resolved or m
    except OSError, ValueError, RuntimeError:
        return m


def build_router_matrix(
    snapshot: Optional[ModelCatalogSnapshot] = None,
    *,
    only_enabled_providers: bool = True,
) -> dict[str, list[str]]:
    """Build deterministic tier -> active model list matrix purely from catalog tags."""
    snap = _get_snapshot(snapshot)
    matrix: dict[str, list[str]] = {"fast": [], "medium": [], "deep": [], "free": []}
    for mid in sorted(snap.document.models):
        spec = snap.document.models[mid]
        if spec.status != "active":
            continue
        base_p = spec.provider.split("@", 1)[0].strip().lower()
        pspec = snap.provider_index.get(base_p)
        if only_enabled_providers and (pspec is None or not pspec.enabled):
            continue
        tags = {t.strip().lower() for t in spec.tags}
        for tier in matrix:
            if tier in tags or (tier == "free" and spec.pricing.is_free):
                matrix[tier].append(mid)
    return matrix


__all__ = [
    "DEFAULT_SAFE_CAPABILITIES",
    "DEFAULT_SAFE_PRICING",
    "DEFAULT_SAFE_REASONING",
    "ResolvedModelRoute",
    "build_router_matrix",
    "canonical_gemini_model_name",
    "get_capabilities",
    "infer_opencode_dialect",
    "is_model_compatible_with_provider",
    "is_model_paid",
    "query_models_by_tags",
    "resolve_cache_config",
    "resolve_effective_base_url",
    "resolve_effective_context_window",
    "resolve_effective_max_tokens",
    "resolve_model_entry",
    "resolve_pricing",
    "resolve_rate_limits",
    "resolve_reasoning_config",
    "resolve_route",
    "resolve_wire_model",
    "split_provider_prefix",
]
