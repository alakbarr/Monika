# ==============================================================================
# File: infrastructure/providers/capabilities.py
# ==============================================================================

"""
Declarative Model Capabilities Resolver.
Centralizes LLM feature flags (tool choice, structured output, caching, reasoning)
to eliminate scattered ad-hoc if/else branching across providers.
"""

import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Dict, Iterator, List, Optional

from monika.infrastructure.providers.capabilities_catalog import (
    DEFAULT_CAPABILITIES,
    MODEL_CAPABILITIES,
    ModelCapabilities,
)

__all__ = [
    "DEFAULT_CAPABILITIES",
    "EFFORT_TO_BUDGET",
    "EFFORT_TO_MAX_TOKENS_FLOOR",
    "MODEL_CAPABILITIES",
    "SYSTEM_ONE_OPENROUTER_ALIASES",
    "EffectiveRoleParams",
    "ModelCapabilities",
    "budget_to_thinking_level",
    "clamp_reasoning_effort",
    "effort_to_thinking_budget",
    "get_model_capabilities",
    "headroom_already_resolved",
    "is_max_tokens_headroom_resolved",
    "map_effort_for_model",
    "normalize_system_one_model_alias",
    "resolve_effective_context_window",
    "resolve_effective_max_tokens",
    "resolve_effective_role_params",
    "resolve_stale_timeout_floor",
    "validate_role_token_headroom",
]

# Single Source of Truth mapping qualitative effort/thinking levels to token budgets.
EFFORT_TO_BUDGET: dict[str, int] = {
    "none": 0,
    "off": 0,
    "minimal": 1024,
    "low": 2048,
    "medium": 4096,
    "high": 8192,
    "xhigh": 16384,
    "extended": 16384,
    "max": 32768,
}

# Total output-token floor when callers invoke provider reasoning helpers without max_tokens.
EFFORT_TO_MAX_TOKENS_FLOOR: dict[str, int] = dict(EFFORT_TO_BUDGET)

_MAX_TOKENS_HEADROOM_RESOLVED: ContextVar[bool] = ContextVar("monika_max_tokens_headroom_resolved", default=False)


def is_max_tokens_headroom_resolved() -> bool:
    """Return True when an outer call frame has already resolved thinking headroom on max_tokens."""
    return bool(_MAX_TOKENS_HEADROOM_RESOLVED.get())


@contextmanager
def headroom_already_resolved(enabled: bool = True) -> Iterator[None]:
    """Scoped ContextVar guard preventing double/triple thinking headroom addition across call layers."""
    token = _MAX_TOKENS_HEADROOM_RESOLVED.set(bool(enabled))
    try:
        yield
    finally:
        _MAX_TOKENS_HEADROOM_RESOLVED.reset(token)


def effort_to_thinking_budget(
    thinking_level: Optional[str],
    *,
    quantized: bool = False,
    default: int = 0,
) -> int:
    """Resolve a qualitative thinking level to a token budget using the canonical SSoT table."""
    lvl = thinking_level.strip().lower() if isinstance(thinking_level, str) else "none"
    if lvl in ("none", "off", ""):
        return 0
    raw = EFFORT_TO_BUDGET.get(lvl, default)
    if not quantized or raw <= 0:
        return raw
    from monika.infrastructure.llm.adaptive_thinking import QuantizedThinkingAllocator

    return QuantizedThinkingAllocator.quantize(raw)


def budget_to_thinking_level(budget: Optional[int | float]) -> str:
    """Map a numeric thinking token budget back to a qualitative effort level."""
    if not isinstance(budget, (int, float)) or isinstance(budget, bool) or budget <= 0:
        return "none"
    val = int(budget)
    if val <= 1024:
        return "minimal"
    if val <= 2048:
        return "low"
    if val <= 6999:
        return "medium"
    if val <= 12999:
        return "high"
    if val <= 23999:
        return "xhigh"
    return "max"


@dataclass(frozen=True)
class EffectiveRoleParams:
    """Resolved base/effective max_tokens and quantized thinking configuration for a role slot."""

    raw_max_tokens: int
    effective_max_tokens: int
    thinking_level: str
    thinking_budget: int
    canonical_role: str


def get_model_capabilities(model_name: Optional[str]) -> ModelCapabilities:
    """
    Look up capabilities for a model with prefix/substring matching and graceful default fallback.
    Supports comprehensive canonicalization across all routing prefixes, vendor slugs, and feature suffixes.
    """
    if not model_name:
        return DEFAULT_CAPABILITIES

    raw_clean = model_name.strip().lower()
    if raw_clean in MODEL_CAPABILITIES:
        return MODEL_CAPABILITIES[raw_clean]

    clean_name = raw_clean

    # Repeatedly strip known router and vendor prefixes
    router_prefixes = (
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
    )
    vendor_prefixes = (
        "anthropic/",
        "google/",
        "openai/",
        "deepseek/",
        "z-ai/",
        "zhipu/",
        "meta/",
        "meta-llama/",
        "mistralai/",
        "qwen/",
        "moonshotai/",
        "moonshot/",
        "minimax/",
        "nvidia/",
        "cohere/",
        "poolside/",
        "thinkingmachines/",
        "liquid/",
        "openrouter/",
        "typesafe/",
        "jaredpalmer/",
        "dots-studio/",
        "ollama:",
        "groq:",
        "groq/",
    )
    suffixes = (":free", "-free", "-preview", "-thinking", "-contributor", "-opencode", "-openrouter")

    # Stage 1: Strip router prefixes first (so provider-qualified keys like 'openrouter/free' or 'groq/compound' match)
    changed = True
    while changed:
        changed = False
        for p in router_prefixes:
            if clean_name.startswith(p):
                clean_name = clean_name[len(p) :]
                changed = True
                break

    if clean_name in MODEL_CAPABILITIES:
        return MODEL_CAPABILITIES[clean_name]

    # Stage 2: Strip vendor / local-runtime prefixes while preserving ':free' / ':8b' tags for exact lookup
    changed = True
    while changed:
        changed = False
        for p in router_prefixes:
            if clean_name.startswith(p):
                clean_name = clean_name[len(p) :]
                changed = True
                break
        for v in vendor_prefixes:
            if clean_name.startswith(v):
                clean_name = clean_name[len(v) :]
                changed = True
                break

    after_vendor = clean_name
    if after_vendor in MODEL_CAPABILITIES:
        return MODEL_CAPABILITIES[after_vendor]

    # Stage 3: Strip known suffixes and trailing date stamps
    changed = True
    while changed:
        changed = False
        for s in suffixes:
            if clean_name.endswith(s):
                clean_name = clean_name[: -len(s)]
                changed = True
                break

    clean_name = re.sub(r"-\d{4,8}$", "", clean_name)

    # 1. Exact match in canonical registry
    if clean_name in MODEL_CAPABILITIES:
        return MODEL_CAPABILITIES[clean_name]

    # 2. Substring / longest matching key lookup across vendor-stripped and suffix-stripped names
    # Avoid matching the ultra-short generic 'free' key unless explicitly free-suffixed/prefixed
    matching_keys = [k for k in MODEL_CAPABILITIES if k != "free" and (k in after_vendor or k in clean_name)]
    if matching_keys:
        best_key = max(matching_keys, key=len)
        return MODEL_CAPABILITIES[best_key]

    # 3. Comprehensive family heuristics fallbacks
    if "whisper" in clean_name:
        return ModelCapabilities(
            supports_tool_choice=False,
            supports_streaming=False,
            supports_json_mode=False,
            supports_structured_output=False,
            max_output_tokens=448,
            context_window=16000,
        )
    if "haiku" in clean_name:
        return ModelCapabilities(
            supports_caching=True,
            supports_structured_output=True,
            max_output_tokens=8192,
            context_window=200000,
            prompt_cache_strategy="anthropic_system_and_3",
            supports_native_thinking=False,
        )
    if any(k in clean_name for k in ("claude", "sonnet", "opus")):
        return ModelCapabilities(
            supports_caching=True,
            supports_structured_output=True,
            max_output_tokens=64000,
            context_window=200000,
            prompt_cache_strategy="anthropic_system_and_3",
            supports_native_thinking=True,
        )
    if any(k in clean_name for k in ("gemini", "argon")):
        if "transcribe" in clean_name:
            toks = 4096
        elif "live" in clean_name and "extended" not in clean_name:
            toks = 8192
        else:
            toks = 65536
        return ModelCapabilities(
            supports_caching=True,
            supports_structured_output=True,
            max_output_tokens=toks,
            context_window=1048576,
            prompt_cache_strategy="gemini_context",
            supports_native_thinking=True,
        )
    if any(k in clean_name for k in ("gpt-5.6", "gpt-6", "luna", "sol", "astra", "terra", "gpt-oss")):
        return ModelCapabilities(
            supports_caching=True,
            supports_structured_output=True,
            max_output_tokens=65536,
            context_window=200000,
            supports_native_thinking=True,
        )
    if any(k in clean_name for k in ("gpt-5.4", "gpt-5.5", "gpt-5")):
        toks = 16384 if "nano" in clean_name else 32768
        return ModelCapabilities(
            supports_caching=True,
            supports_structured_output=True,
            max_output_tokens=toks,
            context_window=128000,
            supports_native_thinking=True,
        )
    if "deepseek-r1" in clean_name or bool(re.search(r"(?:^|[-_/:])r1(?:$|[-_/:])", clean_name)):
        return ModelCapabilities(
            supports_caching=True,
            supports_structured_output=True,
            supports_tool_choice=False,
            requires_reasoning_roundtrip=True,
            max_output_tokens=65536,
            context_window=128000,
            supports_native_thinking=True,
        )
    if "deepseek-v4" in clean_name or "deepseek-4" in clean_name:
        return ModelCapabilities(
            supports_caching=True,
            supports_structured_output=True,
            max_output_tokens=32768,
            context_window=128000,
            supports_native_thinking=True,
        )
    if "deepseek" in clean_name:
        return ModelCapabilities(
            supports_caching=True,
            supports_structured_output=True,
            max_output_tokens=16384,
            context_window=128000,
        )
    if any(k in clean_name for k in ("qwen3", "smart-code")):
        is_small_param = bool(re.search(r"[:\-_](?:0\.5|1\.5|3|4|7|8|9|14)b\b", after_vendor))
        return ModelCapabilities(
            supports_caching=not is_small_param,
            supports_structured_output=True,
            max_output_tokens=4096 if is_small_param else 32768,
            context_window=32768 if is_small_param else 128000,
            supports_native_thinking=not is_small_param,
        )
    if any(k in clean_name for k in ("glm-5", "grok", "kimi", "minimax")):
        return ModelCapabilities(
            supports_caching=True,
            supports_structured_output=True,
            max_output_tokens=32768,
            context_window=128000,
            supports_native_thinking=True,
        )
    if any(k in clean_name for k in ("nemotron-3-ultra", "nemotron-3-super", "reasoning")):
        return ModelCapabilities(
            supports_caching=True,
            supports_structured_output=True,
            max_output_tokens=32768,
            context_window=128000,
            supports_native_thinking=True,
        )
    if any(
        k in clean_name
        for k in (
            "nemotron",
            "gemma",
            "mimo",
            "laguna",
            "inkling",
            "lfm",
            "liquid",
            "muse",
            "north",
            "step-5",
            "ling",
            "union",
            "ox-alpha",
        )
    ):
        return ModelCapabilities(
            supports_caching=True,
            supports_structured_output=True,
            max_output_tokens=16384,
            context_window=64000,
        )
    if any(k in clean_name for k in ("jev", "kev", "typesafe")):
        return ModelCapabilities(
            supports_tool_choice=False,
            supports_json_mode=True,
            supports_structured_output=True,
            supports_streaming=False,
            max_output_tokens=8192,
            context_window=64000,
            supports_caching=False,
            supports_native_thinking=False,
        )

    if ":free" in raw_clean or raw_clean.endswith("-free") or clean_name == "free":
        return MODEL_CAPABILITIES["free"]

    return DEFAULT_CAPABILITIES


get_capabilities = get_model_capabilities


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

    # Tier 2: Settings override
    if isinstance(settings, dict):
        llm_cfg = settings.get("llm", {})
        if isinstance(llm_cfg, dict):
            # Model-specific config
            models_cfg = llm_cfg.get("models", {})
            if isinstance(models_cfg, dict) and clean_model in models_cfg:
                m_entry = models_cfg[clean_model]
                if isinstance(m_entry, dict) and "context_window" in m_entry:
                    return int(m_entry["context_window"])
            # Provider-specific config
            provs_cfg = llm_cfg.get("providers", {})
            if isinstance(provs_cfg, dict) and clean_prov in provs_cfg:
                p_entry = provs_cfg[clean_prov]
                if isinstance(p_entry, dict) and "context_window" in p_entry:
                    return int(p_entry["context_window"])
        # Global fallback in settings
        if "context_window" in settings and isinstance(settings["context_window"], int):
            return int(settings["context_window"])

    # Tier 3: ModelCapabilities table lookup
    if clean_model:
        caps = get_model_capabilities(clean_model)
        if caps and caps.context_window and caps.context_window != DEFAULT_CAPABILITIES.context_window:
            return caps.context_window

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
    # 1. Dynamic capability: explicit thinking level or thinking budget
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

    # Generic reasoning/thinking suffixes or tags used across providers
    if any(k in clean for k in ("reasoning", "reasoner", "thinking", "thought")):
        return max(default_timeout, 360.0)

    # Common frontier reasoning architectures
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

    # Models supporting only low / medium or fixed
    if "o3-mini" in clean:
        return effort  # supports low, medium, high
    if "o1-mini" in clean:
        return "medium"  # o1-mini doesn't support custom effort levels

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

    if clean_prov == "anthropic":
        return {"minimal": "low"}.get(lvl, lvl if lvl in ("low", "medium", "high", "xhigh", "max") else "medium")

    if clean_prov in ("openrouter", "9router"):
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
                "gemini-4",
                "argon",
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

    if clean_prov in ("antigravity", "agy"):
        if "hydrogen" in clean_model:
            return {"minimal": "low", "max": "xhigh"}.get(
                lvl, lvl if lvl in ("low", "medium", "high", "xhigh") else "medium"
            )
        return {"minimal": "low", "xhigh": "high", "max": "high"}.get(
            lvl, lvl if lvl in ("low", "medium", "high") else "medium"
        )

    return {"minimal": "low", "xhigh": "high", "max": "high"}.get(
        lvl, lvl if lvl in ("low", "medium", "high") else "medium"
    )


def resolve_effective_max_tokens(
    model_name: Optional[str],
    provider_name: Optional[str] = None,
    requested_max_tokens: Optional[int] = None,
    thinking_budget: Optional[int] = None,
    thinking_level: Optional[str] = None,
    settings: Optional[dict] = None,
    min_answer_headroom: int = 4096,
    max_tokens_includes_thinking: bool = False,
) -> int:
    """
    Multi-Tier Max Output Tokens Resolution Cascade:
    1. Explicit settings override (llm.models.<model>.max_tokens or llm.providers.<prov>.max_tokens).
    2. Provider strict hardware/API ceilings (Groq, DeepSeek Direct).
    3. ModelCapabilities table lookup with prefix/suffix normalization.
    4. Thinking-aware auto-expansion: if thinking is active, ensures
       effective_max_tokens >= thinking_budget + min_answer_headroom (capped at model ceiling).
    5. Respect caller requested_max_tokens when larger, clamped to hard ceiling.
    6. Safe lower bound default.
    """
    clean_model = str(model_name).strip().lower() if isinstance(model_name, str) else ""
    clean_prov = str(provider_name).strip().lower() if isinstance(provider_name, str) else ""

    # Tier 1: Settings override (feeds into ceiling & headroom computation rather than bypassing Tier 5)
    settings_max_tokens: Optional[int] = None
    if isinstance(settings, dict):
        llm_cfg = settings.get("llm", {})
        if isinstance(llm_cfg, dict):
            models_cfg = llm_cfg.get("models", {})
            if isinstance(models_cfg, dict) and clean_model in models_cfg:
                m_entry = models_cfg[clean_model]
                if isinstance(m_entry, dict) and "max_tokens" in m_entry:
                    settings_max_tokens = int(m_entry["max_tokens"])
            if settings_max_tokens is None:
                provs_cfg = llm_cfg.get("providers", {})
                if isinstance(provs_cfg, dict) and clean_prov in provs_cfg:
                    p_entry = provs_cfg[clean_prov]
                    if isinstance(p_entry, dict) and "max_tokens" in p_entry:
                        settings_max_tokens = int(p_entry["max_tokens"])

    # Tier 2 & 3: ModelCapabilities lookup
    caps = get_model_capabilities(clean_model)
    model_ceiling = caps.max_output_tokens if caps and caps.max_output_tokens else 8192

    # Provider strict hardware / API policy ceilings
    if "groq" in clean_prov or "groq" in clean_model:
        if "oss" in clean_model:
            model_ceiling = min(model_ceiling, 65536)
        elif "qwen" in clean_model or "70b" in clean_model:
            model_ceiling = min(model_ceiling, 32768)
        else:
            model_ceiling = min(model_ceiling, 8192)
    elif clean_prov == "deepseek" and "openrouter" not in clean_prov:
        # Official direct DeepSeek API enforces 8,192 max completion
        model_ceiling = min(model_ceiling, 8192)
    elif ("openrouter" in clean_prov or "openrouter" in clean_model) and "deepseek" in clean_model:
        # OpenRouter third-party host ceiling
        model_ceiling = max(model_ceiling, 32768)
    elif "claude-3-7" in clean_model or "claude-3.7" in clean_model:
        model_ceiling = max(model_ceiling, 64000)
    elif any(k in clean_model for k in ("gemini-2.0", "gemini-2.5", "gemini-3")):
        model_ceiling = max(model_ceiling, 65536)
    elif any(k in clean_model for k in ("o1", "o3")):
        model_ceiling = max(model_ceiling, 65536)

    # Tier 4: Thinking Budget Resolution
    if isinstance(thinking_level, str):
        lvl = thinking_level.strip().lower()
    else:
        lvl = "none"
    resolved_budget = (
        int(thinking_budget)
        if isinstance(thinking_budget, (int, float)) and not isinstance(thinking_budget, bool) and thinking_budget > 0
        else EFFORT_TO_BUDGET.get(lvl, 0)
    )

    eff_requested = (
        requested_max_tokens
        if (
            isinstance(requested_max_tokens, (int, float))
            and not isinstance(requested_max_tokens, bool)
            and requested_max_tokens > 0
        )
        else settings_max_tokens
    )

    # Tier 5: Compute Effective Max Tokens (fail-closed anti-starvation guarantee)
    if (
        max_tokens_includes_thinking
        and isinstance(eff_requested, (int, float))
        and not isinstance(eff_requested, bool)
        and eff_requested > 0
    ):
        if resolved_budget > 0:
            min_viable = min(resolved_budget + 1024, model_ceiling)
            effective = max(int(eff_requested), min_viable)
            return min(effective, model_ceiling)
        return min(int(eff_requested), model_ceiling)

    if resolved_budget > 0:
        needed = resolved_budget + min_answer_headroom
        if isinstance(eff_requested, (int, float)) and not isinstance(eff_requested, bool) and eff_requested > 0:
            needed = max(needed, int(eff_requested) + resolved_budget)
        elif model_ceiling >= 32768:
            needed = max(needed, resolved_budget + 16384)
        effective = min(needed, model_ceiling)
        effective = max(effective, min(min_answer_headroom, model_ceiling))
    else:
        if isinstance(eff_requested, (int, float)) and not isinstance(eff_requested, bool) and eff_requested > 0:
            effective = min(int(eff_requested), model_ceiling)
        else:
            effective = min(8192, model_ceiling)

    return effective


def resolve_effective_role_params(
    *,
    task_role: Optional[str],
    model_name: str,
    provider_name: str,
    role_config: Dict[str, Any],
    thinking_level: Optional[str],
    settings: Optional[dict] = None,
    min_answer_tokens: int = 1024,
) -> EffectiveRoleParams:
    """Resolve canonical role thinking level, quantized budget, and single-pass effective max_tokens."""
    from monika.core.config.role_profiles import resolve_canonical_task_role
    from monika.infrastructure.llm.adaptive_thinking import (
        PerSymbolAdaptiveThinkingAllocator,
        QuantizedThinkingAllocator,
        clamp_thinking_budget_to_answer_room,
    )

    canonical_role = resolve_canonical_task_role(task_role or "", warn=False)
    raw_val = role_config.get("max_tokens", 8192)
    raw_max_tokens = (
        int(raw_val)
        if isinstance(raw_val, (int, float)) and not isinstance(raw_val, bool) and int(raw_val) > 0
        else 8192
    )

    is_zero_role = canonical_role.lower() in PerSymbolAdaptiveThinkingAllocator.ZERO_THINKING_ROLES
    explicit_zero = role_config.get("thinking_budget") == 0
    is_disabled = is_zero_role or explicit_zero or str(thinking_level or "none").strip().lower() in ("none", "off", "")

    if is_disabled:
        eff_max = resolve_effective_max_tokens(
            model_name=model_name,
            provider_name=provider_name,
            requested_max_tokens=raw_max_tokens,
            thinking_budget=0,
            thinking_level="none",
            settings=settings,
        )
        return EffectiveRoleParams(
            raw_max_tokens=raw_max_tokens,
            effective_max_tokens=eff_max,
            thinking_level="none",
            thinking_budget=0,
            canonical_role=canonical_role,
        )

    eff_level = str(thinking_level or "medium").strip().lower()
    base_b = effort_to_thinking_budget(eff_level, quantized=True, default=4096)
    adaptive_budget = PerSymbolAdaptiveThinkingAllocator.get_thinking_budget_for_task(
        canonical_role, base_budget=base_b
    )
    if adaptive_budget <= 0:
        eff_max = resolve_effective_max_tokens(
            model_name=model_name,
            provider_name=provider_name,
            requested_max_tokens=raw_max_tokens,
            thinking_budget=0,
            thinking_level="none",
            settings=settings,
        )
        return EffectiveRoleParams(
            raw_max_tokens=raw_max_tokens,
            effective_max_tokens=eff_max,
            thinking_level="none",
            thinking_budget=0,
            canonical_role=canonical_role,
        )

    eff_max = resolve_effective_max_tokens(
        model_name=model_name,
        provider_name=provider_name,
        requested_max_tokens=raw_max_tokens,
        thinking_budget=adaptive_budget,
        thinking_level=eff_level,
        settings=settings,
    )
    clamped_budget = adaptive_budget
    if isinstance(eff_max, int) and eff_max > min_answer_tokens:
        clamped_budget = clamp_thinking_budget_to_answer_room(
            adaptive_budget, max_tokens=eff_max, min_answer_tokens=min_answer_tokens
        )
    quantized_budget = QuantizedThinkingAllocator.quantize(clamped_budget) if clamped_budget > 0 else 0
    return EffectiveRoleParams(
        raw_max_tokens=raw_max_tokens,
        effective_max_tokens=eff_max,
        thinking_level=eff_level if quantized_budget > 0 else "none",
        thinking_budget=quantized_budget,
        canonical_role=canonical_role,
    )


def validate_role_token_headroom(
    settings: Optional[Dict[str, Any]],
    default_min_output_reserve: int = 1024,
) -> Dict[str, Any]:
    """Validate task_roles token budgets against thinking_budget + min_output_reserve invariant."""
    level_budgets = EFFORT_TO_BUDGET
    coding_or_analysis_hints = (
        "coding",
        "code_",
        "plan_",
        "research",
        "cua_",
        "stage",
        "specialist",
        "judge",
        "adjudicat",
    )
    errors: List[str] = []
    conflicts: List[Dict[str, Any]] = []

    llm_cfg = settings.get("llm", {}) if isinstance(settings, dict) else {}
    task_roles = llm_cfg.get("task_roles", {}) if isinstance(llm_cfg, dict) else {}
    if not isinstance(task_roles, dict):
        return {"ok": True, "errors": [], "conflicts": []}

    for role_name, role_cfg in task_roles.items():
        if not isinstance(role_cfg, dict):
            continue
        max_tok = role_cfg.get("max_tokens")
        if max_tok is not None and (not isinstance(max_tok, int) or isinstance(max_tok, bool) or max_tok <= 0):
            errors.append(f"task_roles.{role_name}.max_tokens must be a positive int, got {max_tok!r}")
            continue

        min_reserve = (
            max(2048, default_min_output_reserve)
            if any(h in str(role_name).lower() for h in coding_or_analysis_hints)
            else default_min_output_reserve
        )
        raw_tb = role_cfg.get("thinking_budget")
        raw_thinking = role_cfg.get("thinking")
        pairs: List[tuple[str, str]] = []
        if isinstance(raw_thinking, str):
            pairs.append(("default", raw_thinking))
        elif isinstance(raw_thinking, dict):
            for prov_key, lvl_val in raw_thinking.items():
                if isinstance(lvl_val, str):
                    pairs.append((str(prov_key), lvl_val))

        if max_tok is not None:
            for slot_key, lvl_str in pairs:
                budget = (
                    raw_tb
                    if isinstance(raw_tb, int) and not isinstance(raw_tb, bool) and raw_tb > 0
                    else level_budgets.get(lvl_str.strip().lower(), 0)
                )
                if budget > 0 and max_tok < budget + min_reserve:
                    conflicts.append(
                        {
                            "role": role_name,
                            "slot": slot_key,
                            "max_tokens": max_tok,
                            "thinking": lvl_str,
                            "thinking_budget": budget,
                            "required_min_max_tokens": budget + min_reserve,
                            "min_output_reserve": min_reserve,
                        }
                    )

    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "conflicts": conflicts,
    }


# Canonical OpenRouter slug mapping for System One decision models (SSoT).
# Keeps distinct models separate (e.g. gpt-6-luna-decision stays separate from luna-decision).
SYSTEM_ONE_OPENROUTER_ALIASES: dict[str, str] = {
    "kev": "jaredpalmer/kev-4b",
    "kev-4b": "jaredpalmer/kev-4b",
    "jaredpalmer/kev-4b": "jaredpalmer/kev-4b",
    "liquid-d1": "liquid/lfm-2.5-2.6b:free",
    "lfm-7b-d1": "liquid/lfm-2.5-2.6b:free",
    "liquid/lfm-7b-d1": "liquid/lfm-2.5-2.6b:free",
    "lfm-2.5-2.6b:free": "liquid/lfm-2.5-2.6b:free",
    "liquid/lfm-2.5-2.6b:free": "liquid/lfm-2.5-2.6b:free",
    "luna-decision": "openai/gpt-6-luna-decisions",
    "luna/decision": "openai/gpt-6-luna-decisions",
    "gpt-6-luna-decisions": "openai/gpt-6-luna-decisions",
    "openai/gpt-6-luna-decisions": "openai/gpt-6-luna-decisions",
    "mercury-decide": "inception/mercury-2.5",
    "mercury/decide": "inception/mercury-2.5",
    "inception/mercury-2.5": "inception/mercury-2.5",
}


def normalize_system_one_model_alias(
    model_name: str,
    *,
    strip_openrouter_prefix: bool = True,
    route_jev_to_openrouter: bool = False,
) -> str:
    """Normalize System One model aliases to canonical OpenRouter IDs across all layers."""
    clean = (model_name or "").strip()
    if strip_openrouter_prefix and clean.lower().startswith("openrouter/"):
        clean = clean[len("openrouter/") :]
    lowered = clean.lower()
    if lowered in SYSTEM_ONE_OPENROUTER_ALIASES:
        return SYSTEM_ONE_OPENROUTER_ALIASES[lowered]
    if route_jev_to_openrouter and lowered in (
        "jev-latest",
        "jev-router",
        "typesafe/jev-latest",
        "typesafe/jev-router",
    ):
        return "typesafe/jev-router"
    return clean
