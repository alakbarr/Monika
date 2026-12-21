# ==============================================================================
# File: infrastructure/providers/capability_resolution/context_limits.py
# ==============================================================================

"""Context window cascades, stale timeout floors, and reasoning effort mapping."""

from typing import Optional

from monika.core.models.resolver import resolve_reasoning_config
from monika.core.models.store import ModelCatalogStore
from monika.infrastructure.providers.capability_resolution.lookup import DEFAULT_CAPABILITIES, get_model_capabilities


def resolve_effective_context_window(
    model_name: Optional[str],
    provider_name: Optional[str] = None,
    settings: Optional[dict] = None,
    proxy_limit: Optional[int] = None,
) -> int:
    """
    Multi-Tier Context Window Resolution Cascade:
    1. Explicit proxy_limit parameter (if passed by proxy / gateway / router).
    2. settings.yaml override (llm.models.<model>.context_window or llm.providers.<provider>.context_window).
    3. ModelCapabilities table (MODEL_CAPABILITIES[model_name].context_window).
    4. Provider default heuristic (gemini: 1M, anthropic: 200k, deepseek/openai: 128k, groq: 32k).
    5. Safe fallback lower bound (32768).
    """
    # Tier 1: Explicit proxy limit
    if proxy_limit is not None and proxy_limit > 0:
        return int(proxy_limit)

    clean_model = str(model_name).strip().lower() if isinstance(model_name, str) else ""
    clean_prov = str(provider_name).strip().lower() if isinstance(provider_name, str) else ""

    # Tier 2: Explicit runtime settings context_window + UDMC catalog lookup
    from monika.core.config.antigravity_spec import base_provider_name

    clean_prov_lookup = base_provider_name(clean_prov) if clean_prov else ""
    if isinstance(settings, dict):
        if isinstance(settings.get("context_window"), int) and settings["context_window"] > 0:
            return int(settings["context_window"])
        llm_cfg = settings.get("llm")
        if isinstance(llm_cfg, dict):
            for section_key in ("models", "model_catalog"):
                section = llm_cfg.get(section_key)
                if isinstance(section, dict) and clean_model:
                    bare_m = clean_model.split(":", 1)[-1].split("/", 1)[-1]
                    for cand_m in (str(model_name or "").strip(), clean_model, bare_m):
                        entry = section.get(cand_m)
                        if (
                            isinstance(entry, dict)
                            and isinstance(entry.get("context_window"), int)
                            and entry["context_window"] > 0
                        ):
                            return int(entry["context_window"])
            provs_cfg = llm_cfg.get("providers")
            if isinstance(provs_cfg, dict) and clean_prov_lookup:
                p_entry = provs_cfg.get(clean_prov_lookup) or provs_cfg.get(clean_prov)
                if (
                    isinstance(p_entry, dict)
                    and isinstance(p_entry.get("context_window"), int)
                    and p_entry["context_window"] > 0
                ):
                    return int(p_entry["context_window"])

    # Tier 3: UDMC catalog model capabilities / provider default
    if clean_model:
        caps = get_model_capabilities(clean_model)
        if caps and caps.context_window and caps.context_window != DEFAULT_CAPABILITIES.context_window:
            return caps.context_window
    if clean_prov_lookup:
        snap = ModelCatalogStore.get_instance().get_snapshot()
        pspec = snap.provider_index.get(clean_prov_lookup)
        if pspec is not None and pspec.default_context_window > 0:
            return pspec.default_context_window

    # Tier 4: Provider heuristics
    if "gemini" in clean_model or clean_prov == "gemini":
        return 1048576
    if "claude" in clean_model or clean_prov == "anthropic":
        return 200000
    if "deepseek" in clean_model or clean_prov == "deepseek":
        return 128000
    if "gpt" in clean_model or "o1" in clean_model or "o3" in clean_model or clean_prov == "openai":
        return 128000
    if "groq" in clean_model or clean_prov == "groq":
        return 32768
    if "jev" in clean_model or clean_prov == "typesafe":
        return 64000
    if clean_prov == "ollama":
        return 32768
    if clean_prov in ("9router", "ninerouter", "nine_router"):
        return 128000

    # Tier 5: Safe lower bound default
    return DEFAULT_CAPABILITIES.context_window if DEFAULT_CAPABILITIES.context_window > 0 else 32768


def resolve_stale_timeout_floor(
    model_name: Optional[str] = None,
    default_timeout: float = 30.0,
    thinking_level: Optional[str] = None,
    thinking_budget: Optional[int] = None,
    supports_native_thinking: Optional[bool] = None,
) -> float:
    """
    Enforces minimum timeout floors for reasoning models to prevent premature disconnects.
    Evaluates thinking_level, thinking_budget, and native thinking capabilities dynamically,
    making timeout allocation future-proof and model-agnostic across any provider.
    """
    if thinking_level and str(thinking_level).lower() not in ("none", "off", ""):
        lvl = str(thinking_level).lower()
        if lvl in ("high", "max", "extended", "xhigh"):
            return max(default_timeout, 600.0)
        return max(default_timeout, 360.0)

    if thinking_budget is not None and thinking_budget > 0:
        if thinking_budget >= 8192:
            return max(default_timeout, 600.0)
        return max(default_timeout, 360.0)

    if supports_native_thinking:
        return max(default_timeout, 360.0)

    if not model_name:
        return default_timeout

    clean = model_name.strip().lower()

    if any(k in clean for k in ("reasoning", "reasoner", "thinking", "thought")):
        return max(default_timeout, 360.0)

    if any(k in clean for k in ("o1", "o3", "o4", "r1", "argon")):
        return max(default_timeout, 360.0)

    return default_timeout


def clamp_reasoning_effort(
    model_name: str,
    requested_effort: str,
) -> str:
    """
    Maps requested reasoning effort ('high', 'medium', 'low') to the closest supported
    effort level for the specified model family without raising schema errors.
    """
    effort = (requested_effort or "medium").strip().lower()
    valid_levels = ("low", "medium", "high")

    if effort not in valid_levels:
        effort = "medium"

    clean = model_name.strip().lower()

    if "o3-mini" in clean:
        return effort
    if "o1-mini" in clean:
        return "medium"

    return effort


def map_effort_for_model(
    thinking_level: Optional[str],
    *,
    model_name: str = "",
    provider_name: str = "",
) -> Optional[str]:
    """Map canonical Monika effort levels to the highest vendor-accepted effort string."""
    lvl = str(thinking_level or "none").strip().lower()
    if lvl in ("", "none", "off", "disabled"):
        return None
    if lvl == "extended":
        lvl = "xhigh"

    clean_prov = str(provider_name or "").strip().lower()
    clean_model = str(model_name or "").strip().lower()

    if clean_model:
        eff_lvl = "xhigh" if (lvl == "max" and clean_prov in ("openai", "openai_codex", "codex")) else lvl
        rcfg = resolve_reasoning_config(clean_model, provider_hint=clean_prov or None)
        if rcfg.supported and rcfg.supported_efforts:
            efforts = tuple(e.lower() for e in rcfg.supported_efforts)
            if eff_lvl in efforts:
                return eff_lvl
            if eff_lvl == "minimal" and "low" in efforts:
                return "low"
            if eff_lvl in ("max", "extended", "xhigh"):
                for pref in ("max", "xhigh", "high"):
                    if pref in efforts:
                        return pref
            if "medium" in efforts:
                return "medium"
            return efforts[-1]

    if clean_prov == "anthropic":
        return {"minimal": "low"}.get(lvl, lvl if lvl in ("low", "medium", "high", "xhigh", "max") else "medium")

    if clean_prov in ("openrouter", "9router", "ninerouter"):
        if "gemini-4-hydrogen" in clean_model or "gemini-4-neon" in clean_model or "helium" in clean_model:
            return {
                "minimal": "minimal",
                "low": "low",
                "medium": "medium",
                "high": "high",
                "xhigh": "xhigh",
                "max": "xhigh",
            }.get(lvl, "medium")
        supports_max = any(
            k in clean_model
            for k in (
                "claude",
                "opus-4",
                "opus-5",
                "sonnet-4",
                "sonnet-5",
                "gpt-5",
                "gpt-6",
                "gpt-oss",
                "grok-4",
            )
        )
        if supports_max:
            return lvl if lvl in ("minimal", "low", "medium", "high", "xhigh", "max") else "medium"
        return {"minimal": "low", "xhigh": "high", "max": "high"}.get(
            lvl, lvl if lvl in ("low", "medium", "high") else "medium"
        )

    if clean_prov in ("openai", "openai_codex", "codex"):
        supports_xhigh = any(
            k in clean_model for k in ("gpt-5", "gpt-6", "luna", "sol", "astra", "terra", "gpt-oss", "codex")
        )
        if supports_xhigh:
            return {
                "minimal": "minimal",
                "low": "low",
                "medium": "medium",
                "high": "high",
                "xhigh": "xhigh",
                "max": "xhigh",
            }.get(lvl, "medium")
        return {"minimal": "low", "xhigh": "high", "max": "high"}.get(
            lvl, lvl if lvl in ("low", "medium", "high") else "medium"
        )

    from monika.core.config.antigravity_spec import is_antigravity_provider

    if is_antigravity_provider(clean_prov) or clean_prov == "gemini":
        if "hydrogen" in clean_model or "neon" in clean_model or "helium" in clean_model:
            return {"minimal": "low", "max": "xhigh"}.get(
                lvl, lvl if lvl in ("low", "medium", "high", "xhigh") else "medium"
            )
        return {"minimal": "low", "xhigh": "high", "max": "high"}.get(
            lvl, lvl if lvl in ("low", "medium", "high") else "medium"
        )

    return {"minimal": "low", "xhigh": "high", "max": "high"}.get(
        lvl, lvl if lvl in ("low", "medium", "high") else "medium"
    )


__all__ = [
    "clamp_reasoning_effort",
    "map_effort_for_model",
    "resolve_effective_context_window",
    "resolve_stale_timeout_floor",
]
