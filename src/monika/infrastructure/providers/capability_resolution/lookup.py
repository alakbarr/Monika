# ==============================================================================
# File: infrastructure/providers/capability_resolution/lookup.py
# ==============================================================================

"""Model capability lookup, prefix normalization, and Decision Model aliases."""

import re
from typing import Optional

from monika.infrastructure.providers.capabilities_catalog import (
    DEFAULT_CAPABILITIES,
    MODEL_CAPABILITIES,
    ModelCapabilities,
)

# Canonical OpenRouter slug mapping for Decision Model variants (SSoT).
# Keeps distinct models separate (e.g. gpt-6-luna-decision stays separate from luna-decision).
DECISION_MODEL_OPENROUTER_ALIASES: dict[str, str] = {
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


def normalize_decision_model_alias(
    model_name: str,
    *,
    strip_openrouter_prefix: bool = True,
    route_typesafe_to_openrouter: bool = False,
) -> str:
    """Normalize Decision Model aliases to canonical OpenRouter IDs across all layers."""
    clean = (model_name or "").strip()
    if strip_openrouter_prefix and clean.lower().startswith("openrouter/"):
        clean = clean[len("openrouter/") :]
    lowered = clean.lower()
    if lowered in DECISION_MODEL_OPENROUTER_ALIASES:
        return DECISION_MODEL_OPENROUTER_ALIASES[lowered]
    if route_typesafe_to_openrouter and lowered in (
        "jev-latest",
        "jev-router",
        "typesafe/jev-latest",
        "typesafe/jev-router",
    ):
        return "typesafe/jev-router"
    return clean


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
    if clean_name.startswith(("antigravity:", "antigravity/", "antigravity@", "agy:", "agy/", "agy@")):
        if ":" in clean_name:
            clean_name = clean_name.split(":", 1)[1].strip()
        elif "/" in clean_name:
            clean_name = clean_name.split("/", 1)[1].strip()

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
            supports_native_decisions=("kev" not in clean_name),
        )

    if ":free" in raw_clean or raw_clean.endswith("-free") or clean_name == "free":
        return MODEL_CAPABILITIES["free"]

    return DEFAULT_CAPABILITIES


get_capabilities = get_model_capabilities

__all__ = [
    "DECISION_MODEL_OPENROUTER_ALIASES",
    "get_capabilities",
    "get_model_capabilities",
    "normalize_decision_model_alias",
]
