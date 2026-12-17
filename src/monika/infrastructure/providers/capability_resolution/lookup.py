# ==============================================================================
# File: infrastructure/providers/capability_resolution/lookup.py
# ==============================================================================

"""Dynamic model capability lookup, prefix normalization, and Decision Model aliases over UDMC."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Optional

from monika.core.models.resolver import resolve_model_entry, split_provider_prefix
from monika.core.models.schema import ModelSpec
from monika.core.models.store import ModelCatalogStore


@dataclass(frozen=True)
class ModelCapabilities:
    """Declarative capability flags for a model or family of models."""

    supports_tool_choice: bool = True
    supports_json_mode: bool = True
    supports_structured_output: bool = True
    supports_streaming: bool = True
    requires_reasoning_roundtrip: bool = False
    requires_reasoning_split: bool = False
    max_output_tokens: int = 4096
    context_window: int = 32768
    prompt_cache_strategy: str = "none"
    supports_caching: bool = False
    normalize_content: bool = False
    supports_native_thinking: bool = False
    supports_native_decisions: bool = False
    supports_vision: bool = False
    model_class: str = ""

    @property
    def supports_tool_calling(self) -> bool:
        """Backward/catalog alias for supports_tool_choice."""
        return self.supports_tool_choice

    @property
    def supports_structured_outputs(self) -> bool:
        """Plural alias matching startup_checks / catalog naming."""
        return self.supports_structured_output


DEFAULT_CAPABILITIES = ModelCapabilities()

DECISION_MODEL_OPENROUTER_ALIASES: dict[str, str] = {
    "kev": "jaredpalmer/kev-4b",
    "kev-4b": "jaredpalmer/kev-4b",
    "jaredpalmer/kev-4b": "jaredpalmer/kev-4b",
    "jev-1.14": "typesafe/jev-1.14",
    "typesafe/jev-1.14": "typesafe/jev-1.14",
    "jev-1.13": "typesafe/jev-1.13",
    "typesafe/jev-1.13": "typesafe/jev-1.13",
    "google/gemini-decision-1": "google/gemini-decision-1",
    "google/gemini-decision-2": "google/gemini-decision-2",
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

OPENROUTER_NATIVE_DECISION_MODELS: frozenset[str] = frozenset(
    {
        "typesafe/jev-1.14",
        "typesafe/jev-1.13",
        "typesafe/jev-latest",
        "jev-latest",
        "jev-1.14",
        "jev-1.13",
        "google/gemini-decision-1",
        "google/gemini-decision-2",
        "openai/gpt-6-luna-decisions",
    }
)


def is_openrouter_native_decision_model(model_name: Optional[str]) -> bool:
    """Return True when model_name targets an OpenRouter /api/alpha/decisions engine."""
    clean = (model_name or "").strip().lower()
    if clean.startswith("openrouter/"):
        clean = clean[len("openrouter/") :]
    return clean in OPENROUTER_NATIVE_DECISION_MODELS


def _capabilities_from_spec(spec: ModelSpec) -> ModelCapabilities:
    c = spec.capabilities
    r = spec.reasoning
    return ModelCapabilities(
        supports_tool_choice=c.supports_tool_calling,
        supports_json_mode=c.supports_json_mode,
        supports_structured_output=c.supports_structured_output,
        supports_streaming=c.supports_streaming,
        requires_reasoning_roundtrip=r.requires_roundtrip,
        requires_reasoning_split=r.requires_split,
        max_output_tokens=c.max_output_tokens,
        context_window=c.context_window,
        prompt_cache_strategy=c.prompt_cache_strategy,
        supports_caching=c.supports_caching,
        normalize_content=c.normalize_content,
        supports_native_thinking=r.supported,
        supports_native_decisions=c.supports_native_decisions,
        supports_vision=c.supports_vision,
        model_class=c.model_class,
    )


def normalize_decision_model_alias(
    model_name: str,
    *,
    strip_openrouter_prefix: bool = True,
    route_typesafe_to_openrouter: bool = False,
) -> str:
    """Normalize Decision Model aliases via UDMC catalog + OpenRouter slug fallback."""
    clean = (model_name or "").strip()
    if strip_openrouter_prefix and clean.lower().startswith("openrouter/"):
        clean = clean[len("openrouter/") :]
    lowered = clean.lower()
    if lowered in DECISION_MODEL_OPENROUTER_ALIASES:
        return DECISION_MODEL_OPENROUTER_ALIASES[lowered]
    if route_typesafe_to_openrouter:
        if lowered in ("jev-latest", "typesafe/jev-latest"):
            return "typesafe/jev-1.14"
        if lowered in ("jev-router", "typesafe/jev-router"):
            return "typesafe/jev-router"
        snap = ModelCatalogStore.get_instance().get_snapshot()
        _, spec = resolve_model_entry(clean, snap, provider_hint="openrouter")
        if spec is not None and spec.capabilities.model_class == "decision":
            return spec.provider_wire_models.get("openrouter") or spec.wire_model or clean
    return clean


def _heuristic_fallback_capabilities(clean_name: str, raw_clean: str, after_vendor: str) -> ModelCapabilities:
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
    if "gemini-decision" in clean_name:
        return ModelCapabilities(
            supports_tool_choice=False,
            supports_json_mode=True,
            supports_structured_output=True,
            supports_streaming=False,
            max_output_tokens=4096,
            context_window=262144,
            supports_caching=False,
            supports_native_thinking=False,
            supports_native_decisions=True,
            supports_vision=True,
            model_class="decision",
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
    if (
        "deepseek-r1" in clean_name
        or "deepseek-reasoner" in clean_name
        or bool(re.search(r"(?:^|[-_/:])r1(?:$|[-_/:])", clean_name))
    ):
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
        return ModelCapabilities(
            max_output_tokens=4096,
            context_window=32768,
            supports_caching=False,
        )
    return DEFAULT_CAPABILITIES


def get_model_capabilities(model_name: Optional[str]) -> ModelCapabilities:
    """
    Look up capabilities from UDMC catalog snapshot (`ModelCatalogStore`) with prefix/suffix
    normalization, substring match across active entries, and conservative heuristic fallback.
    """
    if not model_name:
        return DEFAULT_CAPABILITIES

    snap = ModelCatalogStore.get_instance().get_snapshot()
    raw_clean = model_name.strip().lower()
    _, spec = resolve_model_entry(raw_clean, snap)
    if spec is not None:
        return _capabilities_from_spec(spec)

    # Peel configured prefixes + arbitrary vendor namespace segments (e.g. 'my-proxy/anthropic/opus-5.5')
    split_prov, clean_name = split_provider_prefix(raw_clean, snap)
    if split_prov:
        _, spec = resolve_model_entry(clean_name, snap, provider_hint=split_prov.split("@", 1)[0])
        if spec is not None:
            return _capabilities_from_spec(spec)

    work = clean_name.lower()
    for _ in range(4):
        if "/" not in work:
            break
        work = work.split("/", 1)[1]
        _, spec = resolve_model_entry(work, snap)
        if spec is not None:
            return _capabilities_from_spec(spec)

    after_vendor = work
    suffixes = (":free", "-free", "-preview", "-thinking", "-contributor", "-opencode", "-openrouter")
    changed = True
    while changed:
        changed = False
        for s in suffixes:
            if work.endswith(s):
                work = work[: -len(s)]
                changed = True
                break
    work = re.sub(r"-\d{4,8}$", "", work)

    _, spec = resolve_model_entry(work, snap)
    if spec is not None:
        return _capabilities_from_spec(spec)

    # Longest catalog ID substring match (excluding short generic tokens like 'free')
    matching_keys = [k for k in snap.model_index if k != "free" and len(k) >= 6 and (k in after_vendor or k in work)]
    if matching_keys:
        best_key = max(matching_keys, key=len)
        return _capabilities_from_spec(snap.model_index[best_key])

    return _heuristic_fallback_capabilities(work, raw_clean, after_vendor)


get_capabilities = get_model_capabilities

__all__ = [
    "DECISION_MODEL_OPENROUTER_ALIASES",
    "DEFAULT_CAPABILITIES",
    "OPENROUTER_NATIVE_DECISION_MODELS",
    "ModelCapabilities",
    "get_capabilities",
    "get_model_capabilities",
    "is_openrouter_native_decision_model",
    "normalize_decision_model_alias",
]
