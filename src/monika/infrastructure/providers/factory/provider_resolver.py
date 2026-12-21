"""Provider prefix parsing, compatibility checks, thinking-level & pricing resolution via UDMC."""

import logging
import os
from typing import Any, Optional

from monika.core.analytics.gemini_model_families import (
    is_gemini_decision_model,
    is_gemini_interactions_agent_model,
)
from monika.core.config.antigravity_spec import (
    base_provider_name,
    canonical_antigravity_provider,
    is_antigravity_provider,
    parse_antigravity_provider_spec,
    resolve_configured_antigravity_profiles,
)
from monika.core.config.role_profiles import LEGACY_ROLE_ALIASES
from monika.core.models.resolver import (
    is_model_compatible_with_provider as _udmc_compatible_with_provider,
    resolve_model_entry,
    resolve_reasoning_config,
    split_provider_prefix as _udmc_split_provider_prefix,
)
from monika.core.models.store import ModelCatalogStore

logger = logging.getLogger("TradingAgent.LLMFactory")

ROLE_ALIASES: dict[str, str] = LEGACY_ROLE_ALIASES

KNOWN_PROVIDER_PREFIXES: tuple[str, ...] = (
    "gemini",
    "anthropic",
    "openai",
    "openrouter",
    "deepseek",
    "groq",
    "typesafe",
    "9router",
    "ninerouter",
    "nine_router",
    "ollama",
    "openai_compatible",
    "vertex",
    "opencode",
    "opencode_go",
    "opencode-go",
    "antigravity",
    "agy",
    "zai",
    "glm",
    "z-ai",
    "z.ai",
    "codex",
    "claude_agent",
    "claude-agent",
    "ca",
)


def split_provider_prefix(model_name: str) -> tuple[Optional[str], str]:
    """Split an explicit 'provider:model_name' or subscription 'provider/model_name' prefix."""
    snap = ModelCatalogStore.get_instance().get_snapshot()
    if ":" in model_name:
        prefix, remainder = model_name.split(":", 1)
        prefix_lower = prefix.strip().lower()
        if prefix_lower.startswith(("antigravity@", "agy@")) and remainder.strip():
            _, profile_id = parse_antigravity_provider_spec(prefix_lower)
            return canonical_antigravity_provider(profile_id), remainder.strip()
        if remainder.strip() and (prefix_lower in KNOWN_PROVIDER_PREFIXES or prefix_lower in snap.provider_index):
            return prefix_lower, remainder.strip()
    elif "/" in model_name:
        prefix, remainder = model_name.split("/", 1)
        prefix_lower = prefix.strip().lower()
        if prefix_lower.startswith(("antigravity@", "agy@")) and remainder.strip():
            _, profile_id = parse_antigravity_provider_spec(prefix_lower)
            return canonical_antigravity_provider(profile_id), remainder.strip()
        if remainder.strip() and prefix_lower in (
            "antigravity",
            "agy",
            "claude_agent",
            "claude-agent",
            "ca",
            "codex",
            "opencode",
            "opencode_go",
            "opencode-go",
        ):
            return prefix_lower, remainder.strip()

    udmc_prov, udmc_rem = _udmc_split_provider_prefix(model_name, snap)
    if udmc_prov and udmc_prov != "openrouter" and udmc_rem:
        # Preserve full router-prefixed IDs (openrouter/, 9r/, kr/, etc.) for router drivers
        if f"{udmc_prov}/" == model_name[: len(udmc_prov) + 1].lower() or any(
            model_name.lower().startswith(p)
            for p in (
                "9r/",
                "9router/",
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
            )
        ):
            return None, model_name
        return udmc_prov, udmc_rem
    return None, model_name


def is_model_compatible_with_provider(
    model_name: str, provider_name: str, catalog: dict, model_info: Optional[dict] = None
) -> bool:
    """Check whether a model is compatible with a role-configured provider override."""
    prov = provider_name.strip().lower()
    explicit_prov, clean_name = split_provider_prefix(model_name)
    raw_lower = model_name.strip().lower()
    name = clean_name.strip().lower()
    snap = ModelCatalogStore.get_instance().get_snapshot()
    _, spec = resolve_model_entry(model_name, snap)
    if not catalog and model_info is None and spec is not None:
        return _udmc_compatible_with_provider(model_name, provider_name, snap)

    cat = (
        model_info
        if isinstance(model_info, dict)
        else (
            catalog.get(model_name)
            or catalog.get(clean_name)
            or ({"provider": spec.provider, "model_name": spec.wire_model} if spec else {})
        )
    )
    mapped_name = str(cat.get("model_name") or cat.get("model") or cat.get("remote_model") or "").strip().lower()
    combined_names = (name, mapped_name) if mapped_name else (name,)

    if explicit_prov in ("opencode", "opencode_go", "opencode-go") or cat.get("provider") in (
        "opencode",
        "opencode_go",
        "opencode-go",
    ):
        if prov in ("opencode", "opencode_go", "opencode-go"):
            return True

    if (
        name.startswith(("9router/", "9r/", "kr/", "if/", "oc/", "ocz/", "mmf/", "gc/", "af/", "combo/"))
        or "9router" in name
        or "ninerouter" in name
    ):
        return prov in ("9router", "ninerouter", "nine_router")

    if name.startswith("openrouter/") or name.endswith("-openrouter"):
        from monika.infrastructure.providers.capabilities import is_openrouter_native_decision_model

        if is_openrouter_native_decision_model(name):
            return prov in ("openrouter", "typesafe")
        return prov == "openrouter"

    if cat.get("provider") == "typesafe" or any(
        k in name
        for k in (
            "jev",
            "typesafe",
            "kev",
            "nanojev",
            "liquid-d1",
            "lfm-7b-d1",
            "luna-decision",
            "mercury-decide",
        )
    ):
        return prov == "typesafe"

    if is_gemini_decision_model(clean_name) or is_gemini_interactions_agent_model(clean_name):
        return prov == "gemini"

    if is_antigravity_provider(prov):
        return cat.get("provider") in ("antigravity", "agy") or any(
            any(
                k in n
                for k in (
                    "gemini",
                    "claude",
                    "opus",
                    "sonnet",
                    "gpt-oss",
                    "orchestrator",
                    "hydrogen",
                    "helium",
                    "argon",
                )
            )
            or n.startswith(("antigravity/", "antigravity:", "antigravity@", "agy/", "agy:", "agy@"))
            for n in combined_names
        )
    if prov in ("gemini", "vertex"):
        return any(
            "gemini" in n or "gemma" in n or n.startswith("google/") or is_gemini_interactions_agent_model(n)
            for n in combined_names
        )
    if prov == "anthropic":
        return any(
            any(k in n for k in ("claude", "opus", "sonnet", "haiku", "fable")) or n.startswith("anthropic/")
            for n in combined_names
        )
    if prov in ("openai", "codex"):
        return any(
            not n.startswith("groq")
            and "gpt-oss" not in n
            and (any(k in n for k in ("gpt", "o1", "o3", "o4", "codex", "chatgpt")) or n.startswith("openai/"))
            for n in combined_names
        )
    if prov == "deepseek":
        return any("deepseek" in n or "r1" in n or n.startswith("deepseek/") for n in combined_names)
    if prov in ("zai", "glm", "z-ai", "z.ai"):
        return any("glm" in n or n.startswith(("z-ai/", "zhipu/")) for n in combined_names)
    if prov == "groq":
        return cat.get("provider") == "groq" or any(
            any(k in n for k in ("groq", "qwen", "llama", "mixtral", "gemma", "whisper", "compound", "gpt-oss", "kimi"))
            for n in combined_names
        )
    if prov in ("claude_agent", "claude-agent", "ca"):
        return any(any(k in n for k in ("claude", "sonnet", "opus", "haiku", "default")) for n in combined_names)
    if prov in ("opencode", "opencode_go", "opencode-go"):
        if raw_lower.startswith(("oc/", "oc:")):
            return True
        return any(
            any(
                k in n
                for k in (
                    "contributor",
                    "opencode",
                    "glm",
                    "kimi",
                    "minimax",
                    "mimo",
                    "muse",
                    "gemini",
                    "claude",
                    "gpt",
                    "deepseek",
                    "qwen",
                    "grok",
                    "hy3",
                    "hy4",
                    "longcat",
                    "step",
                    "beam",
                    "iceman",
                    "big-pickle",
                    "flint",
                    "nemotron",
                    "seaglass",
                    "tidepool",
                    "hungerg",
                    "jev",
                    "-free",
                )
            )
            for n in combined_names
        )
    if prov in ("9router", "ninerouter", "nine_router", "openrouter", "openai_compatible"):
        return cat.get("provider") != "ollama"
    if prov == "ollama":
        return cat.get("provider") == "ollama" or "ollama" in name or "local" in name

    # Custom user-registered provider in UDMC
    return _udmc_compatible_with_provider(model_name, provider_name, snap)


def _is_prov_disabled(prov_name: str, providers_dict: dict, snap: Any) -> bool:
    base_p = base_provider_name(prov_name)
    if providers_dict:
        prov_cfg = providers_dict.get(base_p)
        if isinstance(prov_cfg, dict) and prov_cfg.get("enabled") is False:
            return True
    elif snap is not None and not snap.bootstrapped_from_seed:
        norm = "ninerouter" if base_p in ("9router", "nine_router", "9r") else base_p
        pspec = snap.provider_index.get(norm)
        if pspec is not None and not pspec.enabled:
            return True
    return False


def resolve_provider(
    model_name: str,
    catalog: dict,
    providers_dict: dict,
    role_config: Optional[dict] = None,
    slot_name: Optional[str] = None,
) -> str:
    """Resolve canonical provider identifier from model prefix, role overrides, UDMC catalog, or heuristics."""
    explicit_prefix, clean_name = split_provider_prefix(model_name)
    if explicit_prefix:
        return explicit_prefix

    if (
        model_name.strip()
        .lower()
        .startswith(
            ("9r/", "9router/", "kr/", "if/", "oc/", "ocz/", "mmf/", "gc/", "af/", "ag/", "cx/", "cc/", "gh/", "combo/")
        )
    ):
        return "9router"

    snap = ModelCatalogStore.get_instance().get_snapshot()
    model_info = catalog.get(model_name) or catalog.get(clean_name) or {}
    catalog_provider = model_info.get("provider") if isinstance(model_info, dict) else None
    if not catalog_provider:
        _, spec = resolve_model_entry(model_name, snap)
        if spec is not None and spec.provider:
            p_raw = spec.provider.strip().lower()
            if p_raw == "ninerouter":
                catalog_provider = "9router"
            elif p_raw == "opencode_go":
                catalog_provider = "opencode"
            else:
                catalog_provider = p_raw

    if catalog_provider == "typesafe":
        return "typesafe"

    if catalog_provider == "openrouter":
        from monika.infrastructure.providers.capabilities import is_openrouter_native_decision_model

        if is_openrouter_native_decision_model(model_name):
            return "typesafe"

    if is_gemini_decision_model(clean_name) or is_gemini_interactions_agent_model(clean_name):
        return "gemini"

    if isinstance(role_config, dict):
        slot_prov = role_config.get(f"{slot_name}_provider") if slot_name else None
        if not slot_prov and slot_name and isinstance(role_config.get("providers"), dict):
            slot_prov = role_config["providers"].get(slot_name)
        if not slot_prov and slot_name and isinstance(role_config.get("provider"), dict):
            slot_prov = role_config["provider"].get(slot_name)
        raw_prov = role_config.get("provider")
        default_prov = raw_prov.get("primary") if isinstance(raw_prov, dict) else raw_prov
        role_prov = slot_prov or default_prov
        if isinstance(role_prov, str) and role_prov.strip():
            role_prov_norm = role_prov.strip().lower()
            if role_prov_norm.startswith(("antigravity@", "agy@")):
                _, pid = parse_antigravity_provider_spec(role_prov_norm)
                role_prov_norm = canonical_antigravity_provider(pid)
            if not _is_prov_disabled(role_prov_norm, providers_dict, snap):
                if slot_prov:
                    if is_model_compatible_with_provider(clean_name, role_prov_norm, catalog, model_info):
                        return role_prov_norm
                elif role_prov_norm == "openrouter":
                    if catalog_provider in (None, "openrouter") or (
                        slot_name in (None, "primary")
                        and is_model_compatible_with_provider(clean_name, "openrouter", catalog, model_info)
                    ):
                        return "openrouter"
                elif is_model_compatible_with_provider(clean_name, role_prov_norm, catalog, model_info):
                    return role_prov_norm

    if catalog_provider:
        prov_str = str(catalog_provider)
        if (
            _is_prov_disabled(prov_str, providers_dict, snap)
            and not _is_prov_disabled("openrouter", providers_dict, snap)
            and prov_str in ("anthropic", "openai", "deepseek", "zai")
        ):
            return "openrouter"
        return prov_str

    name = clean_name.lower()
    if (
        name.startswith(("9router/", "9r/", "kr/", "if/", "oc/", "ocz/", "mmf/", "gc/", "af/", "combo/"))
        or "9router" in name
        or "ninerouter" in name
    ):
        return "9router"

    if any(
        k in name
        for k in (
            "jev",
            "typesafe",
            "kev",
            "nanojev",
            "liquid",
            "luna-decision",
            "luna/decision",
            "gpt-6-luna-decisions",
            "mercury",
            "google/gemini-decision-1",
            "google/gemini-decision-2",
        )
    ):
        return "typesafe"

    if "openrouter" in name or "ox-alpha" in name or name.startswith(("stealth/", "meta/")):
        return "openrouter"
    if ("contributor" in name or "opencode" in name) and not name.startswith(("oc/", "ocz/")):
        return "opencode"
    if "glm" in name or "kimi" in name or "minimax" in name or "mimo" in name or "muse" in name:
        return "openrouter"
    if name.startswith("groq"):
        return "groq"
    if "/" in name:
        return "openrouter"
    if "gemini" in name:
        return "gemini"
    if "claude" in name or "haiku" in name or "opus" in name or "sonnet" in name or "fable" in name:
        if _is_prov_disabled("anthropic", providers_dict, snap):
            if not _is_prov_disabled("openrouter", providers_dict, snap):
                return "openrouter"
        return "anthropic"
    if "gpt" in name:
        if _is_prov_disabled("openai", providers_dict, snap):
            if not _is_prov_disabled("openrouter", providers_dict, snap):
                return "openrouter"
        return "openai"
    if "deepseek" in name:
        if _is_prov_disabled("deepseek", providers_dict, snap):
            if not _is_prov_disabled("openrouter", providers_dict, snap):
                return "openrouter"
        return "deepseek"
    if "ollama" in name:
        return "ollama"
    if "grok" in name:
        return "openai_compatible"
    if "groq" in name:
        return "groq"
    return "openai_compatible"


def is_model_paid(
    model_name: str,
    catalog: dict,
    providers_dict: dict,
    role_config: Optional[dict] = None,
    slot_name: Optional[str] = "primary",
    provider: Optional[str] = None,
) -> bool:
    """Determine whether a candidate model/slot is paid or free for budget gating."""
    if not model_name:
        return False

    from monika.core.analytics.pricing import is_paid_model

    resolved_prov = provider
    if not resolved_prov:
        try:
            resolved_prov = resolve_provider(
                model_name, catalog, providers_dict, role_config=role_config, slot_name=slot_name
            )
        except Exception:
            resolved_prov = None

    is_direct_free_tier: Optional[bool] = None
    if isinstance(role_config, dict):
        slot_tier = (
            role_config.get(f"{slot_name}_gemini_tier")
            or role_config.get(f"{slot_name}_tier")
            or (role_config.get("gemini_tier") if slot_name in (None, "primary") else None)
        )
        if slot_tier == "paid":
            is_direct_free_tier = False
        elif slot_tier == "free":
            is_direct_free_tier = True

    snap = ModelCatalogStore.get_instance().get_snapshot()
    if is_direct_free_tier is None and resolved_prov == "gemini":
        gem_cfg = providers_dict.get("gemini") or {}
        cfg_tier = str(gem_cfg.get("tier") or "").strip().lower()
        if not cfg_tier and snap.provider_index.get("gemini"):
            cfg_tier = str(snap.provider_index["gemini"].features.get("tier") or "").strip().lower()
        if cfg_tier == "paid":
            is_direct_free_tier = False
        elif cfg_tier == "free":
            is_direct_free_tier = True
        else:
            try:
                from monika.core.security.credential_vault import vault

                has_paid = bool(vault.get_secret("GEMINI_PAID_API_KEY") or os.getenv("GEMINI_PAID_API_KEY"))
                has_free = bool(
                    vault.get_secret("GEMINI_API_KEYS")
                    or vault.get_secret("GEMINI_API_KEY")
                    or os.getenv("GEMINI_API_KEYS")
                    or os.getenv("GEMINI_API_KEY")
                )
                if has_paid and not has_free:
                    is_direct_free_tier = False
            except Exception as exc:
                logger.debug("OpenRouter model pricing tier check skipped: %s", exc)

    ag_auth_method: Optional[str] = None
    if resolved_prov and is_antigravity_provider(resolved_prov):
        _, ag_pid = parse_antigravity_provider_spec(resolved_prov)
        ag_profiles = resolve_configured_antigravity_profiles({"providers": providers_dict} if providers_dict else None)
        if ag_pid and ag_pid in ag_profiles:
            ag_auth_method = ag_profiles[ag_pid].auth_method

    opencode_plan: Optional[str] = None
    if resolved_prov in ("opencode", "opencode_go", "opencode-go"):
        if resolved_prov in ("opencode_go", "opencode-go") or model_name.lower().startswith(
            ("opencode_go/", "opencode_go:", "opencode-go/", "opencode-go:")
        ):
            opencode_plan = "go"
        else:
            oc_cfg = providers_dict.get("opencode")
            cat_plan = (
                snap.provider_index["opencode"].plan
                if (not snap.bootstrapped_from_seed and "opencode" in snap.provider_index)
                else None
            )
            raw_oc_plan = (
                (oc_cfg.get("plan") if isinstance(oc_cfg, dict) else None) or cat_plan or os.getenv("OPENCODE_PLAN")
            )
            if isinstance(raw_oc_plan, str) and raw_oc_plan.strip():
                opencode_plan = raw_oc_plan.strip().lower()

    return is_paid_model(
        model_name,
        provider=resolved_prov,
        is_direct_free_tier=is_direct_free_tier,
        plan=opencode_plan,
        auth_method=ag_auth_method,
    )


def resolve_thinking_level(
    model_name: str,
    role_config: dict,
    provider_name: str,
    catalog: dict,
    slot_name: Optional[str] = None,
) -> str:
    """Resolve thinking level with multi-tier granular priority."""
    _, clean_lookup_name = split_provider_prefix(model_name)
    thinking_cfg = role_config.get("thinking")

    if thinking_cfg is False or role_config.get("thinking_budget") == 0:
        return "none"

    if isinstance(thinking_cfg, dict):
        if model_name in thinking_cfg:
            return str(thinking_cfg[model_name]).lower()
        if clean_lookup_name in thinking_cfg:
            return str(thinking_cfg[clean_lookup_name]).lower()

        short_name = clean_lookup_name.split("/")[-1] if "/" in clean_lookup_name else clean_lookup_name
        if short_name in thinking_cfg:
            return str(thinking_cfg[short_name]).lower()

        base_name = short_name.split(":")[0] if ":" in short_name else short_name
        if base_name in thinking_cfg:
            return str(thinking_cfg[base_name]).lower()

        if slot_name and slot_name in thinking_cfg:
            return str(thinking_cfg[slot_name]).lower()

        if provider_name in thinking_cfg:
            return str(thinking_cfg[provider_name]).lower()
        base_prov = base_provider_name(provider_name)
        if base_prov != provider_name and base_prov in thinking_cfg:
            return str(thinking_cfg[base_prov]).lower()

    elif isinstance(thinking_cfg, str) and thinking_cfg.strip():
        return thinking_cfg.strip().lower()

    thinking_by_model = role_config.get("thinking_by_model")
    if isinstance(thinking_by_model, dict):
        if model_name in thinking_by_model:
            return str(thinking_by_model[model_name]).lower()
        if clean_lookup_name in thinking_by_model:
            return str(thinking_by_model[clean_lookup_name]).lower()
        short_name = clean_lookup_name.split("/")[-1] if "/" in clean_lookup_name else clean_lookup_name
        if short_name in thinking_by_model:
            return str(thinking_by_model[short_name]).lower()

    cat_entry = catalog.get(model_name) or catalog.get(clean_lookup_name) or {}
    if isinstance(cat_entry, dict) and "default_thinking" in cat_entry:
        return str(cat_entry["default_thinking"]).lower()

    rcfg = resolve_reasoning_config(model_name, provider_hint=base_provider_name(provider_name) or None)
    if rcfg.default_effort and rcfg.default_effort != "none":
        return rcfg.default_effort.lower()

    return "none"


__all__ = [
    "KNOWN_PROVIDER_PREFIXES",
    "ROLE_ALIASES",
    "is_model_compatible_with_provider",
    "is_model_paid",
    "resolve_provider",
    "resolve_thinking_level",
    "split_provider_prefix",
]
