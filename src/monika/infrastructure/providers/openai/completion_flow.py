"""OpenAI request preparation, chat completion dispatch, and 402 credit-clamp recovery helpers."""

from __future__ import annotations

import hashlib
import os
import re
from typing import Any, Optional

from monika.core.config.antigravity_spec import base_provider_name
from monika.core.llm.upstream_banner_guard import UpstreamBannerError, detect_client_upstream_banner
from monika.infrastructure.providers.base_provider import (
    _flatten_system_prompt,
    resolve_catalog_wire_model,
    resolve_provider_runtime_config,
    resolve_streaming_enabled,
)
from monika.infrastructure.providers.openai.reasoning import append_system_message
from monika.infrastructure.providers.openai.stream_recovery import (
    logger,
    record_response_usage,
    validate_provider_base_url,
)
from monika.infrastructure.providers.openai_protocol import _extract_message_text, inspect_choice_text


def init_openai_provider_state(
    provider_obj: Any,
    model: str,
    api_key: Optional[str],
    settings: Optional[dict[str, Any]],
    init_client: bool,
    kwargs: dict[str, Any],
) -> None:
    """Initialize API keys, base URLs, retry limits, and the AsyncOpenAI client."""
    target_prov = provider_obj.provider_name
    allow_env_fallback = bool(
        kwargs.get("resolve_openai_env_key", getattr(provider_obj, "_allow_openai_env_fallback", True))
    )
    if api_key:
        provider_obj.api_key = api_key
    elif allow_env_fallback and target_prov in ("openai", "openrouter", "groq", "deepseek"):
        from monika.core.security.credential_vault import vault

        provider_obj.api_key = vault.get_secret("OPENAI_API_KEY") or os.getenv("OPENAI_API_KEY")
    else:
        provider_obj.api_key = None

    provider_obj.role = kwargs.get("role", getattr(provider_obj, "role", model))
    provider_obj.kwargs = kwargs
    provider_obj.last_served_model = None
    provider_obj._bg_close_tasks = set()
    cfg_prov = base_provider_name(str(target_prov))
    provider_obj._prompt_cache_key_supported = cfg_prov not in provider_obj._UNSUPPORTED_PROMPT_CACHE_PROVIDERS

    default_headers = kwargs.get("default_headers")
    provider_obj._default_headers = (
        dict(default_headers) if isinstance(default_headers, dict) and default_headers else None
    )

    provider_cfg = resolve_provider_runtime_config(settings, cfg_prov, "openai" if cfg_prov == "openai" else "")
    explicit_retries = kwargs.get("max_retries")
    provider_obj._configured_max_retries = (
        explicit_retries if explicit_retries is not None else provider_cfg.get("max_retries", 0)
    )
    raw_base_url = kwargs.get("base_url") or provider_cfg.get("base_url")
    provider_obj._configured_base_url = validate_provider_base_url(str(raw_base_url)) if raw_base_url else None

    if not init_client or (not allow_env_fallback and not provider_obj.api_key):
        provider_obj.client = None
        return
    try:
        from openai import AsyncOpenAI

        timeout_sec = float(provider_cfg.get("timeout_seconds", 360.0))
        client_kwargs: dict[str, Any] = {
            "api_key": provider_obj.api_key,
            "max_retries": provider_obj._configured_max_retries,
            "timeout": timeout_sec,
        }
        if provider_obj._configured_base_url:
            client_kwargs["base_url"] = provider_obj._configured_base_url
        if provider_obj._default_headers:
            client_kwargs["default_headers"] = dict(provider_obj._default_headers)
        provider_obj.client = AsyncOpenAI(**client_kwargs) if provider_obj.api_key else None
    except ImportError:
        logger.warning("OpenAI package not installed. Run `pip install openai`.")
        provider_obj.client = None


def resolve_direct_model_name(cls_name: str, model: str, target_prov: str) -> str:
    """Resolve OpenAI direct model alias via UDMC catalog when target provider is openai/codex."""
    if cls_name in ("OpenAIProvider", "CodexProvider") and target_prov in ("openai", "codex"):
        clean_m = model[len("openai/") :] if model.lower().startswith("openai/") else model
        return resolve_catalog_wire_model("openai", clean_m, default_model=clean_m)
    return model


async def create_chat_completion(provider_obj: Any, kwargs: dict[str, Any]) -> Any:
    """Attach session affinity headers and prompt cache keys, then dispatch completion."""
    if not provider_obj.client:
        raise RuntimeError("OpenAI API client not initialized")

    provider_name = provider_obj._get_provider_name()
    affinity_headers = provider_obj._get_session_affinity_headers()
    if affinity_headers:
        extra_headers = kwargs.get("extra_headers") or {}
        kwargs["extra_headers"] = {**affinity_headers, **extra_headers}

    kwargs.pop("prefix_hash", None)
    sub = getattr(provider_obj, "sub_task", None) or kwargs.pop("sub_task", None)
    if "prompt_cache_key" not in kwargs and provider_obj._supports_prompt_cache_key(provider_name):
        base_role = getattr(provider_obj, "role", None) or getattr(provider_obj, "task_role", "default")
        role_part = f"{base_role}:{sub}" if sub else base_role
        raw_key = getattr(provider_obj, "session_id", None) or f"monika_{role_part}"
        key_str = str(raw_key).strip()
        if not key_str.startswith("monika_"):
            key_str = f"monika_{key_str}"
        kwargs["prompt_cache_key"] = key_str[:64]

    cfg_prov_lookup = base_provider_name(str(provider_name))
    use_streaming = resolve_streaming_enabled(provider_obj.settings, cfg_prov_lookup)

    if not use_streaming:
        return await provider_obj._call_chat_completions_with_recovery(kwargs)

    call_kwargs = dict(kwargs)
    call_kwargs["stream"] = True
    call_kwargs["stream_options"] = {"include_usage": True}
    raw_response = await provider_obj._call_chat_completions_with_recovery(call_kwargs)
    if raw_response is None:
        return None
    if hasattr(raw_response, "choices") and raw_response.choices:
        return raw_response
    if hasattr(raw_response, "__aiter__"):
        return await provider_obj._consume_openai_stream(raw_response)
    return raw_response


def prepare_generation_inputs(
    provider_obj: Any,
    user_message: str,
    system_prompt: Any,
    temperature: Optional[float],
    max_tokens: Optional[int],
    kwargs: dict[str, Any],
    *,
    flatten_system: bool,
) -> tuple[str, list[dict[str, Any]], float, int, dict[str, Any]]:
    """Build formatted messages, effective temperature/max_tokens, and usage context."""
    provider_name = provider_obj._get_provider_name()
    messages: list[dict[str, Any]] = []
    if flatten_system:
        static_sys, dynamic_sys = (
            (system_prompt[0], str(system_prompt[1]).strip() if system_prompt[1] else "")
            if isinstance(system_prompt, tuple) and len(system_prompt) >= 2
            else (system_prompt, "")
        )
        eff_sys = _flatten_system_prompt(static_sys)
    else:
        dynamic_sys = ""
        eff_sys = system_prompt

    if isinstance(eff_sys, str) and eff_sys:
        from monika.infrastructure.llm.prompt_tiers import compile_system_prompt_for_capacity

        eff_sys = compile_system_prompt_for_capacity(
            eff_sys,
            model_name=provider_obj.model,
            provider_name=provider_name,
            settings=provider_obj.settings,
            max_tokens=max_tokens,
        )
    append_system_message(messages, str(eff_sys or ""), provider_obj.model, provider_name, provider_obj.client)
    actual_prompt = f"{user_message}\n\n{dynamic_sys}" if dynamic_sys else user_message
    messages.append({"role": "user", "content": actual_prompt})

    eff_temp = (
        temperature
        if temperature is not None
        else provider_obj.kwargs.get("temperature", provider_obj.default_temperature)
    )
    from monika.infrastructure.providers.capabilities import (
        is_max_tokens_headroom_resolved,
        resolve_effective_max_tokens,
    )

    has_explicit_max = isinstance(max_tokens, int) and not isinstance(max_tokens, bool) and max_tokens > 0
    base_self_tok = getattr(provider_obj, "_base_max_tokens", None)
    base_tok = (
        max_tokens
        if max_tokens is not None
        else (
            base_self_tok
            if isinstance(base_self_tok, int) and not isinstance(base_self_tok, bool)
            else provider_obj.max_tokens
        )
    )
    max_tok = resolve_effective_max_tokens(
        model_name=provider_obj.model,
        provider_name=provider_name,
        requested_max_tokens=base_tok,
        thinking_budget=getattr(provider_obj, "thinking_budget", None),
        thinking_level=provider_obj.thinking_level,
        settings=provider_obj.settings,
        max_tokens_includes_thinking=bool(is_max_tokens_headroom_resolved() and has_explicit_max),
    )
    usage_ctx = {
        "call_task_name": kwargs.get("task_name"),
        "call_task_role": kwargs.get("task_role"),
        "call_subsystem": kwargs.get("subsystem"),
        "call_symbol": kwargs.get("symbol"),
        "call_prefix_hash": kwargs.get("prefix_hash")
        or (hashlib.sha256(str(eff_sys).encode("utf-8")).hexdigest()[:16] if eff_sys else None),
    }
    return provider_name, messages, eff_temp, max_tok, usage_ctx


async def try_credit_clamp_retry(
    provider_obj: Any,
    exc: Exception,
    call_kwargs: dict[str, Any],
    default_task: str,
    usage_ctx: dict[str, Any],
    *,
    empty_response_return: Optional[str],
) -> tuple[bool, Optional[str]]:
    """Handle OpenRouter 402 insufficient-credit / can-only-afford recovery retries."""
    err_str = str(exc).lower()
    if "prompt tokens limit exceeded" in err_str or "insufficient credits" in err_str:
        logger.warning(
            f"OpenRouter 402: prompt tokens exceed credit balance in {default_task} for {provider_obj.model} ({exc}). Fail-fast to fallback."
        )
        raise exc
    if "402" in err_str or "fewer max_tokens" in err_str or "can only afford" in err_str:
        match = re.search(r"can only afford (\d+)", str(exc))
        if match:
            affordable = max(512, int(match.group(1)) - 64)
            logger.warning(
                f"OpenRouter 402 credit clamp in {default_task} for {provider_obj.model}: retrying with max_tokens={affordable}"
            )
            call_kwargs["max_tokens"] = affordable
            response = await provider_obj._create_chat_completion(call_kwargs)
            if not response:
                return True, empty_response_return
            await record_response_usage(provider_obj, response, default_task, **usage_ctx)
            return True, _extract_message_text(response.choices[0]) if response.choices else ""
        return False, None
    return False, None


async def extract_choice_text_with_recovery(
    provider_obj: Any,
    choice: Any,
    call_kwargs: dict[str, Any],
    method_label: str,
    usage_ctx: dict[str, Any],
) -> str:
    """Extract choice text and perform a bounded 1-shot recovery when reasoning consumes all tokens."""
    text, reasoning_exhausted, content_chars, reasoning_chars = inspect_choice_text(choice)
    provider_name = provider_obj._get_provider_name()
    banner_err = detect_client_upstream_banner(text, provider_name=provider_name)
    if banner_err is not None:
        raise banner_err
    if getattr(choice, "finish_reason", None) == "length":
        served = getattr(provider_obj, "last_served_model", None) or provider_obj.model
        max_lim = call_kwargs.get("max_tokens") or call_kwargs.get("max_completion_tokens")
        logger.warning(
            f"[{provider_obj.model}] {method_label}: response truncated by token limit "
            f"(finish_reason='length', max_tokens={max_lim}, served_model={served}, "
            f"content_chars={content_chars}, reasoning_chars={reasoning_chars})"
        )
    if not (reasoning_exhausted and reasoning_chars > 0):
        return text

    retry_kwargs = dict(call_kwargs)
    extra_raw = retry_kwargs.get("extra_body")
    extra_body = dict(extra_raw) if isinstance(extra_raw, dict) else {}
    if provider_name in ("openrouter", "9router") and extra_body.get("reasoning") != {"enabled": False}:
        extra_body["reasoning"] = {"enabled": False}
        retry_kwargs["extra_body"] = extra_body
        reason_tag = "reasoning_disabled"
    else:
        tok_key = "max_completion_tokens" if "max_completion_tokens" in retry_kwargs else "max_tokens"
        cur_tok = int(retry_kwargs.get(tok_key) or 4096)
        new_tok = min(max(cur_tok * 2, 8192), 16384)
        retry_kwargs[tok_key] = new_tok
        reason_tag = f"max_tokens={new_tok}"

    logger.warning(
        f"[{provider_obj.model}] {method_label}: reasoning consumed token budget ({reasoning_chars} chars, 0 content); "
        f"retrying 1-shot ({reason_tag})."
    )
    try:
        retry_resp = await provider_obj._create_chat_completion(retry_kwargs)
        if retry_resp:
            if getattr(retry_resp, "model", None):
                provider_obj.last_served_model = retry_resp.model
            await record_response_usage(provider_obj, retry_resp, method_label, **usage_ctx)
            if getattr(retry_resp, "choices", None):
                r_text, r_exhausted, _, _ = inspect_choice_text(retry_resp.choices[0])
                retry_banner_err = detect_client_upstream_banner(r_text, provider_name=provider_name)
                if retry_banner_err is not None:
                    raise retry_banner_err
                if not r_exhausted and r_text.strip():
                    return r_text
    except UpstreamBannerError:
        raise
    except Exception as retry_exc:
        logger.warning(f"[{provider_obj.model}] {method_label} reasoning-exhaustion 1-shot retry failed: {retry_exc}")

    logger.warning(
        f"[{provider_obj.model}] {method_label}: reasoning still exhausted after 1-shot recovery; failing closed with empty text."
    )
    return ""


__all__ = [
    "create_chat_completion",
    "extract_choice_text_with_recovery",
    "init_openai_provider_state",
    "prepare_generation_inputs",
    "resolve_direct_model_name",
    "try_credit_clamp_retry",
]
