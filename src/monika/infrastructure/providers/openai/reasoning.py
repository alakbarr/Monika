"""OpenAI reasoning budget quantization, effort injection, and prompt caching formatting helpers."""

from __future__ import annotations

from typing import Any, Optional

REASONING_SUBSTRINGS: tuple[str, ...] = (
    "o1",
    "o3",
    "o4",
    "gpt-5",
    "gpt-6",
    "deepseek-v4",
    "r1",
    "glm-5",
    "muse-spark",
    "kimi-k",
    "gemini-3.8",
    "gemini-4",
    "fable",
    "opus-5",
    "sonnet-5",
)


def quantize_and_set_thinking_budget(provider_obj: Any, budget: int) -> None:
    """Set thinking budget and resolve corresponding reasoning effort level."""
    if budget == 0:
        provider_obj.thinking_budget = 0
        provider_obj.thinking_level = "none"
        return

    try:
        from monika.infrastructure.llm.adaptive_thinking import QuantizedThinkingAllocator

        quantized_budget = QuantizedThinkingAllocator.quantize(budget)
    except Exception:
        quantized_budget = 4096 if budget >= 4000 else 1024
    provider_obj.thinking_budget = quantized_budget
    if quantized_budget >= 24000:
        provider_obj.thinking_level = "max"
    elif quantized_budget >= 13000:
        provider_obj.thinking_level = "xhigh"
    elif quantized_budget >= 7000:
        provider_obj.thinking_level = "high"
    elif quantized_budget >= 2500:
        provider_obj.thinking_level = "medium"
    else:
        provider_obj.thinking_level = "low"


def apply_reasoning_params(
    provider_obj: Any,
    provider_name: str,
    kwargs: dict[str, Any],
    *,
    thinking_level_override: Optional[str] = None,
    thinking_budget_override: Optional[int] = None,
) -> None:
    """Mutate completion kwargs with reasoning effort, DeepSeek thinking body, and Groq output caps."""
    from monika.infrastructure.providers.base_provider import (
        resolve_catalog_model_spec,
        resolve_provider_runtime_config,
    )

    provider_config = resolve_provider_runtime_config(provider_obj.settings, provider_name)
    supports_reasoning_effort = (
        provider_config.get("features", {}).get("reasoning_effort")
        or provider_config.get("features", {}).get("reasoning")
        or False
    )

    model_lower = provider_obj.model.lower()
    spec = resolve_catalog_model_spec(provider_obj.model, provider_hint=provider_name)
    is_reasoning_model = (
        bool(spec.reasoning.supported) if spec is not None else any(x in model_lower for x in REASONING_SUBSTRINGS)
    )
    is_strict_o_series = any(
        model_lower.startswith(prefix) or f"/{prefix}" in model_lower for prefix in ("o1", "o3", "o4")
    )
    eff_thinking_level = str(
        thinking_level_override if thinking_level_override is not None else provider_obj.thinking_level or "none"
    )
    eff_thinking_budget = (
        thinking_budget_override
        if thinking_budget_override is not None
        else getattr(provider_obj, "thinking_budget", None)
    )
    thinking_disabled = eff_thinking_level.strip().lower() in ("", "none", "off")

    kw_tok = kwargs.get("max_tokens") or kwargs.get("max_completion_tokens")
    base_self_tok = getattr(provider_obj, "_base_max_tokens", None)
    if isinstance(kw_tok, int) and not isinstance(kw_tok, bool) and kw_tok > 0:
        has_kw_tok = True
        requested_tokens = int(kw_tok)
    elif isinstance(base_self_tok, int) and not isinstance(base_self_tok, bool):
        has_kw_tok = False
        requested_tokens = int(base_self_tok)
    else:
        has_kw_tok = False
        requested_tokens = int(provider_obj.max_tokens)

    if is_strict_o_series:
        kwargs.pop("temperature", None)

    from monika.infrastructure.providers.capabilities import (
        is_max_tokens_headroom_resolved,
        map_effort_for_model,
        resolve_effective_max_tokens,
    )

    already_resolved = bool(is_max_tokens_headroom_resolved() and (has_kw_tok or base_self_tok is None))

    if not thinking_disabled:
        effort = (
            map_effort_for_model(eff_thinking_level, model_name=provider_obj.model, provider_name=provider_name)
            or "medium"
        )
        if provider_name == "deepseek":
            kwargs["extra_body"] = {"thinking": {"type": "enabled"}}
        if supports_reasoning_effort or is_strict_o_series:
            if supports_reasoning_effort:
                kwargs["reasoning_effort"] = effort
            kwargs.pop("temperature", None)

        safe_tokens = resolve_effective_max_tokens(
            model_name=provider_obj.model,
            provider_name=provider_name,
            requested_max_tokens=requested_tokens,
            thinking_budget=eff_thinking_budget,
            thinking_level=eff_thinking_level,
            settings=provider_obj.settings,
            max_tokens_includes_thinking=already_resolved,
        )
        if "max_completion_tokens" in kwargs or is_reasoning_model or supports_reasoning_effort:
            kwargs["max_completion_tokens"] = safe_tokens
            kwargs.pop("max_tokens", None)
        else:
            kwargs["max_tokens"] = safe_tokens
    else:
        from monika.core.config.antigravity_spec import is_antigravity_provider

        if is_antigravity_provider(provider_name) and supports_reasoning_effort:
            kwargs["reasoning_effort"] = "low"
        elif is_strict_o_series:
            kwargs["max_completion_tokens"] = requested_tokens
            kwargs.pop("max_tokens", None)
            kwargs.pop("temperature", None)

    if provider_name == "groq":
        if "max_tokens" in kwargs:
            kwargs["max_completion_tokens"] = kwargs.pop("max_tokens")
        tok_key = "max_completion_tokens"
        if tok_key in kwargs and kwargs[tok_key]:
            if "oss" in model_lower:
                max_limit = 65536
            elif "qwen" in model_lower or "70b" in model_lower:
                max_limit = 32768
            elif "compound" in model_lower or "8b" in model_lower:
                max_limit = 8192
            else:
                max_limit = getattr(provider_obj.capabilities, "max_output_tokens", 8192) or 8192
            kwargs[tok_key] = min(int(kwargs[tok_key]), max_limit)


def append_system_message(
    messages: list[dict[str, Any]],
    sys_text: str,
    model: str,
    provider_name: str,
    client: Any,
) -> None:
    """Append system prompt with OpenRouter Claude/Qwen ephemeral cache control when applicable."""
    if not sys_text:
        return
    is_openrouter = (
        provider_name in ("openrouter", "9router") or "openrouter" in str(getattr(client, "base_url", "")).lower()
    )
    is_claude_or_qwen = any(k in model.lower() for k in ("claude", "anthropic", "qwen"))
    if is_openrouter and is_claude_or_qwen:
        messages.append(
            {
                "role": "system",
                "content": [{"type": "text", "text": sys_text, "cache_control": {"type": "ephemeral"}}],
            }
        )
    else:
        messages.append({"role": "system", "content": sys_text})


__all__ = [
    "REASONING_SUBSTRINGS",
    "append_system_message",
    "apply_reasoning_params",
    "quantize_and_set_thinking_budget",
]
