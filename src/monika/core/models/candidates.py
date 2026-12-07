"""UDMC-backed benchmark candidate selection, tier grouping, and router matrix helpers."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Optional

from monika.core.config.role_profiles import resolve_benchmark_tier_name
from monika.core.models.schema import ModelSpec
from monika.core.models.store import ModelCatalogSnapshot, ModelCatalogStore


def _normalize_candidate_id(model_id: str, spec: ModelSpec) -> str:
    if spec.provider == "ollama" and not model_id.startswith(("ollama:", "ollama/")):
        return f"ollama:{model_id}"
    return model_id


def _matches_tier(model_id: str, spec: ModelSpec, canonical_tier: str) -> bool:
    if spec.status != "active":
        return False
    tags = {t.strip().lower() for t in spec.tags}
    if canonical_tier in tags:
        return True
    if canonical_tier == "small_free_local":
        is_free_small = (
            spec.cost_tier == "free" or spec.pricing.billing_mode == "free" or spec.pricing.is_free
        ) and spec.capabilities.context_window <= 262_144
        return spec.capabilities.model_class == "generation" and (
            spec.provider == "ollama"
            or model_id == "openrouter/free"
            or ":free" in model_id
            or is_free_small
            or (spec.provider == "groq" and spec.cost_tier in ("free", "cheap"))
        )
    if canonical_tier == "decision_model":
        return spec.capabilities.model_class == "decision" or spec.capabilities.supports_native_decisions
    if canonical_tier == "cheap_efficient":
        return (
            spec.capabilities.model_class == "generation"
            and spec.cost_tier in ("free", "cheap")
            and spec.capabilities.prompt_tier != "full_frontier"
        )
    if canonical_tier == "cheap_smart":
        return (
            spec.capabilities.model_class == "generation"
            and spec.cost_tier in ("free", "cheap", "balanced")
            and spec.reasoning.supported
        )
    if canonical_tier == "high_intelligence":
        return spec.capabilities.model_class == "generation" and (
            spec.capabilities.prompt_tier == "full_frontier" or spec.cost_tier == "premium"
        )
    return False


def get_candidate_models(
    settings: Optional[Mapping[str, Any]] = None,
    tier: Optional[str] = None,
) -> list[str]:
    """Return active candidate models from settings overrides or UDMC ModelCatalogStore."""
    canonical_tier = resolve_benchmark_tier_name(tier)
    if isinstance(settings, Mapping):
        bench_cfg = settings.get("benchmark")
        tiers_cfg = bench_cfg.get("tiers") if isinstance(bench_cfg, Mapping) else None
        if canonical_tier and isinstance(tiers_cfg, Mapping):
            tier_cfg = tiers_cfg.get(canonical_tier)
            if not isinstance(tier_cfg, Mapping) and tier and tier != canonical_tier:
                tier_cfg = tiers_cfg.get(tier)
            if isinstance(tier_cfg, Mapping) and isinstance(tier_cfg.get("models"), (list, tuple)):
                return [str(m) for m in tier_cfg["models"] if str(m).strip()]

    snap = ModelCatalogStore.get_instance().get_snapshot()
    if canonical_tier:
        tier_models = [
            _normalize_candidate_id(mid, spec)
            for mid, spec in snap.document.models.items()
            if _matches_tier(mid, spec, canonical_tier)
        ]
        if tier_models:
            return list(dict.fromkeys(tier_models))

    udmc_ids = [
        mid
        for mid, spec in snap.document.models.items()
        if spec.status == "active" and spec.capabilities.model_class in ("generation", "decision")
    ]
    if not isinstance(settings, Mapping):
        return list(dict.fromkeys(udmc_ids))

    bench_cfg = settings.get("benchmark")
    llm_cfg = settings.get("llm")
    catalog = llm_cfg.get("model_catalog") if isinstance(llm_cfg, Mapping) else None
    catalog_ids: list[str] = []
    if isinstance(catalog, Mapping):
        for model_id, entry in catalog.items():
            if isinstance(entry, Mapping) and not entry.get("deprecated", False):
                catalog_ids.append(str(model_id))

    cand_models: list[str] = []
    candidates_raw = bench_cfg.get("candidates") if isinstance(bench_cfg, Mapping) else None
    if isinstance(candidates_raw, (list, tuple)):
        for cand in candidates_raw:
            if isinstance(cand, Mapping) and cand.get("enabled", True):
                name = cand.get("id") or cand.get("name") or cand.get("model_id")
                if name:
                    cand_models.append(str(name))

    if cand_models:
        custom_active_ids = [
            mid
            for mid, spec in snap.document.models.items()
            if spec.status == "active"
            and spec.source != "seed"
            and spec.capabilities.model_class in ("generation", "decision")
        ]
        return list(dict.fromkeys([*cand_models, *custom_active_ids, *catalog_ids]))
    return list(dict.fromkeys([*udmc_ids, *catalog_ids]))


def get_tier_models(tier_name: str, settings: Optional[Mapping[str, Any]] = None) -> list[str]:
    """Return candidate models for a specific benchmark tier."""
    return get_candidate_models(settings, tier=tier_name)


def _derive_router_matrix_from_snapshot(snap: ModelCatalogSnapshot) -> dict[str, list[str]]:
    matrix: dict[str, list[str]] = {}
    or_prov = snap.provider_index.get("openrouter")
    nr_prov = snap.provider_index.get("ninerouter")
    or_aliases = or_prov.model_aliases if or_prov is not None else {}
    nr_aliases = nr_prov.model_aliases if nr_prov is not None else {}

    for mid, spec in snap.document.models.items():
        if spec.status != "active" or not spec.provider_wire_models:
            continue
        routes: list[str] = [f"{spec.provider}:{spec.wire_model}"]
        for target_prov, wire_name in spec.provider_wire_models.items():
            prov_label = "9router" if target_prov in ("ninerouter", "nine_router") else target_prov
            routes.append(f"{prov_label}:{wire_name}")
        if mid in or_aliases and f"openrouter:{or_aliases[mid]}" not in routes:
            routes.append(f"openrouter:{or_aliases[mid]}")
        if mid in nr_aliases and f"9router:{nr_aliases[mid]}" not in routes:
            routes.append(f"9router:{nr_aliases[mid]}")
        deduped = list(dict.fromkeys(routes))
        if len(deduped) > 1:
            matrix[mid] = deduped

    # Build normalized multi-provider comparison groups (e.g. gemini-flash) from catalog
    gemini_flash_routes: list[str] = []
    for mid, spec in snap.document.models.items():
        if spec.status != "active":
            continue
        low = mid.lower()
        if spec.provider == "gemini" and "flash" in low and "live" not in low:
            gemini_flash_routes.append(f"gemini:{spec.wire_model}")
            if mid in or_aliases:
                gemini_flash_routes.append(f"openrouter:{or_aliases[mid]}")
        elif spec.provider in ("ninerouter", "9router") and "gemini" in low and "flash" in low:
            gemini_flash_routes.append(f"9router:{spec.wire_model}")
    if gemini_flash_routes:
        matrix.setdefault("gemini-flash", list(dict.fromkeys(gemini_flash_routes)))

    claude35_routes: list[str] = []
    for mid, spec in snap.document.models.items():
        if spec.status != "active":
            continue
        low = mid.lower()
        if "claude-3-5-sonnet" in low or "claude-3.5-sonnet" in low:
            claude35_routes.append(f"{spec.provider}:{spec.wire_model}")
    if "claude-3.5-sonnet" in or_aliases:
        claude35_routes.append(f"openrouter:{or_aliases['claude-3.5-sonnet']}")
    elif any("claude-3-5-sonnet" in k or "claude-3.5-sonnet" in k for k in or_aliases):
        for k, v in or_aliases.items():
            if "claude-3-5-sonnet" in k or "claude-3.5-sonnet" in k:
                claude35_routes.append(f"openrouter:{v}")
    if claude35_routes:
        matrix.setdefault("claude-3.5-sonnet", list(dict.fromkeys(claude35_routes)))

    return matrix


def get_router_matrix(settings: Optional[Mapping[str, Any]] = None) -> dict[str, list[str]]:
    """Return cross-provider comparison matrix from settings override or UDMC catalog."""
    if isinstance(settings, Mapping):
        bench_cfg = settings.get("benchmark")
        matrix = bench_cfg.get("router_matrix") if isinstance(bench_cfg, Mapping) else None
        if isinstance(matrix, Mapping) and matrix:
            return {str(k): list(v) for k, v in matrix.items() if isinstance(v, (list, tuple))}
    snap = ModelCatalogStore.get_instance().get_snapshot()
    return _derive_router_matrix_from_snapshot(snap)


def make_role_config(
    max_tokens: int = 8192,
    max_tool_turns: int = 10,
    temperature: float = 0.0,
    thinking: str = "medium",
    seed: int = 42,
    task_role: str = "",
) -> dict[str, Any]:
    """Generic benchmark role_config accepted by create_client(), dynamically listing active providers."""
    snap = ModelCatalogStore.get_instance().get_snapshot()
    provider_ids = set(snap.document.providers.keys()) | {"9router", "ninerouter", "nine_router", "vertex"}
    return {
        "max_tokens": max_tokens,
        "max_tool_turns": max_tool_turns,
        "temperature": temperature,
        "seed": seed,
        "thinking": {p: thinking for p in sorted(provider_ids)},
        "task_role": task_role,
        "_benchmark_mode": True,
    }


__all__ = [
    "get_candidate_models",
    "get_router_matrix",
    "get_tier_models",
    "make_role_config",
]
