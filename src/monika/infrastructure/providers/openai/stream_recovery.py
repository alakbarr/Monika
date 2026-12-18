"""OpenAI-compatible URL validation, stream consumption, recovery retries, and usage extraction."""

from __future__ import annotations

import asyncio
import inspect
import ipaddress
import json
import logging
import re
import time
from types import SimpleNamespace
from typing import Any, Optional

import httpx

from monika.core.llm.upstream_banner_guard import UpstreamBannerError
from monika.core.primitives.liveness_context import advance_active_turn_generation
from monika.infrastructure.llm.rate_limiting.streaming import (
    StreamConfig,
    StreamSafetyTimeoutError,
    StreamTimeoutError,
)

logger = logging.getLogger("monika.infrastructure.providers.openai_provider")

_BLOCKED_METADATA_HOSTS: frozenset[str] = frozenset(
    {"169.254.169.254", "169.254.170.2", "metadata.google.internal", "100.100.100.200", "fd00:ec2::254"}
)

_INTERNAL_CALL_KWARGS: frozenset[str] = frozenset(
    {
        "prefix_hash",
        "sub_task",
        "task_name",
        "task_role",
        "subsystem",
        "symbol",
        "domain_profile",
        "priority_names",
    }
)


def _sanitize_completions_kwargs(create_fn: Any, raw_kwargs: dict[str, Any]) -> dict[str, Any]:
    """Strip internal Monika metadata keys and unsupported SDK arguments before completions.create()."""
    cleaned = {k: v for k, v in raw_kwargs.items() if k not in _INTERNAL_CALL_KWARGS}
    try:
        params = inspect.signature(create_fn).parameters
        has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        if not has_var_kw:
            dropped = [k for k in cleaned if k not in params]
            if dropped:
                logger.debug("Stripping unsupported chat.completions.create kwargs: %s", dropped)
                cleaned = {k: v for k, v in cleaned.items() if k in params}
    except (TypeError, ValueError) as exc:
        logger.debug("chat.completions.create signature inspection skipped: %s", exc)
    return cleaned


def validate_provider_base_url(raw_url: str) -> str:
    """Validate LLM provider base URL against unsafe schemes, metadata endpoints, and cleartext public HTTP."""
    cleaned = str(raw_url or "").strip()
    if not cleaned:
        raise ValueError("Provider base_url must not be empty.")
    try:
        parsed = httpx.URL(cleaned)
    except Exception as exc:
        raise ValueError(f"Invalid provider base_url: {exc}") from exc
    scheme = (parsed.scheme or "").lower()
    host = (parsed.host or "").strip().lower()
    if scheme not in ("http", "https") or not host:
        raise ValueError(f"Unsupported or empty host in provider base_url scheme '{scheme}'.")
    if host in _BLOCKED_METADATA_HOSTS:
        raise ValueError("Provider base_url points to blocked cloud metadata endpoint.")
    try:
        ip_obj = ipaddress.ip_address(host.strip("[]"))
        if ip_obj.is_link_local:
            raise ValueError("Provider base_url points to link-local address.")
        is_local_or_lan = ip_obj.is_loopback or ip_obj.is_private
    except ValueError as ve:
        if "link-local" in str(ve):
            raise
        is_local_or_lan = host in ("localhost", "localhost.localdomain") or host.endswith(".local")
    if scheme == "http" and not is_local_or_lan:
        raise ValueError("Provider base_url must use https:// for non-local hosts.")
    return cleaned.rstrip("/")


def build_stream_config(settings: Optional[dict[str, Any]], provider_name: str) -> StreamConfig:
    """Build StreamConfig defaults tailored to provider settings."""
    from monika.infrastructure.providers.base_provider import resolve_provider_stream_config

    default_idle = 30.0 if provider_name == "groq" else 120.0
    default_first = 60.0 if provider_name == "groq" else 300.0
    return resolve_provider_stream_config(
        settings,
        provider_name,
        default_idle=default_idle,
        default_first=default_first,
        default_safety=1200.0,
    )


async def _close_stream_handle(stream: Any) -> None:
    """Best-effort close of OpenAI streaming response handles."""
    resp = getattr(stream, "response", None)
    for target, method_name in ((resp, "aclose"), (stream, "aclose"), (stream, "close")):
        closer = getattr(target, method_name, None)
        if not callable(closer):
            continue
        try:
            res = closer()
            if inspect.isawaitable(res):
                await res
        except Exception as exc:
            logger.debug("OpenAI stream close error ignored: %s", exc)
        return


async def consume_openai_stream(
    provider_obj: Any,
    stream: Any,
    config: Optional[StreamConfig] = None,
) -> SimpleNamespace:
    """Consume AsyncStream[ChatCompletionChunk] with idle-timeout tracking into a ChatCompletion-like object."""
    active_config: StreamConfig = config if config is not None else provider_obj._build_stream_config()

    start_time = time.monotonic()
    last_event_time = start_time
    is_first_chunk = True
    chunks_received = 0

    content = ""
    reasoning = ""
    tool_calls_dict: dict[int, dict[str, str]] = {}
    finish_reason = None
    usage = None
    served_model = None
    extra_fields: dict[str, Any] = {}

    stream_iter = stream.__aiter__()
    try:
        while True:
            effective_timeout = active_config.first_chunk_timeout if is_first_chunk else active_config.idle_timeout
            try:
                chunk = await asyncio.wait_for(stream_iter.__anext__(), timeout=effective_timeout)
            except StopAsyncIteration:
                break
            except asyncio.TimeoutError as exc:
                now = time.monotonic()
                timeout_type = "first chunk" if is_first_chunk else "idle"
                raise StreamTimeoutError(
                    f"OpenAI streaming {timeout_type} timeout ({effective_timeout:.0f}s) "
                    f"for {provider_obj.model} after {chunks_received} chunks",
                    idle_seconds=now - last_event_time,
                    chunks_received=chunks_received,
                ) from exc

            now = time.monotonic()
            if (now - start_time) > active_config.safety_timeout:
                raise StreamSafetyTimeoutError(
                    f"OpenAI stream safety timeout {active_config.safety_timeout:.0f}s exceeded for {provider_obj.model}",
                    idle_seconds=now - last_event_time,
                    chunks_received=chunks_received,
                )

            last_event_time = now
            chunks_received += 1
            is_first_chunk = False

            advance_active_turn_generation(provider_obj, 1)

            raw_err = getattr(chunk, "error", None)
            if raw_err is None:
                c_extra = getattr(chunk, "model_extra", None)
                if isinstance(c_extra, dict):
                    raw_err = c_extra.get("error")
            if raw_err is not None:
                if isinstance(raw_err, dict):
                    err_msg = str(raw_err.get("message") or raw_err)
                    raw_code = raw_err.get("code")
                    err_code = int(raw_code) if isinstance(raw_code, int) and 100 <= raw_code < 600 else 502
                    raw_ra = raw_err.get("retry_after")
                    err_ra = int(raw_ra) if isinstance(raw_ra, (int, float)) and raw_ra > 0 else None
                    err_body = json.dumps(raw_err)
                else:
                    err_msg = str(raw_err)
                    err_code = 502
                    err_ra = None
                    err_body = err_msg
                raise UpstreamBannerError(
                    err_msg,
                    status_code=err_code,
                    retry_after=err_ra,
                    banner_kind="sse_stream_error",
                    body=err_body,
                )

            if hasattr(chunk, "usage") and chunk.usage:
                usage = chunk.usage
            if hasattr(chunk, "model") and chunk.model:
                served_model = chunk.model

            for choice in getattr(chunk, "choices", None) or []:
                delta = getattr(choice, "delta", None)
                if delta:
                    if getattr(delta, "content", None):
                        content += delta.content
                    if getattr(delta, "reasoning_content", None):
                        reasoning += delta.reasoning_content
                    elif getattr(delta, "reasoning", None):
                        reasoning += delta.reasoning

                    for key in ("thought_signature", "thought", "reasoning_details", "extra_content"):
                        val = getattr(delta, key, None)
                        if val:
                            if key == "reasoning_details" and isinstance(val, list):
                                existing_rd = extra_fields.get("reasoning_details")
                                if isinstance(existing_rd, list):
                                    existing_rd.extend(val)
                                else:
                                    extra_fields[key] = list(val)
                            else:
                                extra_fields[key] = val

                    for tc in getattr(delta, "tool_calls", None) or []:
                        idx = getattr(tc, "index", 0)
                        if idx not in tool_calls_dict:
                            tool_calls_dict[idx] = {
                                "id": getattr(tc, "id", "") or "",
                                "name": getattr(getattr(tc, "function", None), "name", "") or "",
                                "arguments": "",
                            }
                        fn = getattr(tc, "function", None)
                        if fn and getattr(fn, "arguments", None):
                            tool_calls_dict[idx]["arguments"] += fn.arguments
                        if getattr(tc, "id", None) and not tool_calls_dict[idx]["id"]:
                            tool_calls_dict[idx]["id"] = tc.id
                        if fn and getattr(fn, "name", None) and not tool_calls_dict[idx]["name"]:
                            tool_calls_dict[idx]["name"] = fn.name

                if getattr(choice, "finish_reason", None):
                    finish_reason = choice.finish_reason
    finally:
        await _close_stream_handle(stream)

    tool_calls_objs = [
        SimpleNamespace(
            id=tool_calls_dict[idx]["id"] or f"call_{idx}",
            type="function",
            function=SimpleNamespace(name=tool_calls_dict[idx]["name"], arguments=tool_calls_dict[idx]["arguments"]),
        )
        for idx in sorted(tool_calls_dict.keys())
    ]

    msg_obj = SimpleNamespace(
        content=content if content else None,
        reasoning=reasoning if reasoning else None,
        reasoning_content=reasoning if reasoning else None,
        tool_calls=tool_calls_objs if tool_calls_objs else None,
        **extra_fields,
    )
    choice_obj = SimpleNamespace(
        message=msg_obj,
        finish_reason=finish_reason or ("tool_calls" if tool_calls_objs else "stop"),
    )
    return SimpleNamespace(choices=[choice_obj], usage=usage, model=served_model)


async def call_chat_completions_with_recovery(
    provider_obj: Any,
    target_kwargs: Optional[dict[str, Any]] = None,
    **kwargs: Any,
) -> Any:
    """Execute chat.completions.create with parameter-mismatch auto-recovery."""
    client = provider_obj.client
    if client is None:
        logger.error(f"[{provider_obj.model}] OpenAI client is not initialized.")
        return None
    raw_kwargs = dict(target_kwargs) if target_kwargs is not None else dict(kwargs)
    current_kwargs = _sanitize_completions_kwargs(client.chat.completions.create, raw_kwargs)
    for _attempt in range(3):
        try:
            return await client.chat.completions.create(**current_kwargs)
        except Exception as exc:
            err_str = str(exc).lower()

            if "prompt_cache_key" in err_str and "prompt_cache_key" in current_kwargs:
                provider_obj._prompt_cache_key_supported = False
                prov = provider_obj._get_provider_name()
                model_id = str(getattr(provider_obj, "model", "")).strip()
                if model_id:
                    provider_obj._UNSUPPORTED_PROMPT_CACHE_MODELS.add(model_id)
                    provider_obj._UNSUPPORTED_PROMPT_CACHE_MODELS.add(f"{prov}:{model_id}")
                logger.info(
                    f"[{provider_obj.model}] prompt_cache_key not supported by {prov} endpoint; disabling for future requests and retrying."
                )
                current_kwargs.pop("prompt_cache_key", None)
                continue

            match = re.search(
                r"(?:less than or equal to|must be <=|maximum value (?:for \w+ )?is)\s*[`'\"]?(\d+)",
                err_str,
            )
            if match and ("max_completion_tokens" in err_str or "max_tokens" in err_str or "token" in err_str):
                limit = int(match.group(1))
                token_key = "max_completion_tokens" if "max_completion_tokens" in current_kwargs else "max_tokens"
                old_val = current_kwargs.get(token_key)
                if old_val and old_val > limit:
                    logger.warning(
                        f"[{provider_obj.model}] Token ceiling clamp: {token_key}={old_val} exceeds model limit {limit}. Auto-recovering with {limit}."
                    )
                    current_kwargs[token_key] = limit
                    provider_obj.max_tokens = min(provider_obj.max_tokens, limit)
                    continue

            if ("max_tokens is not supported" in err_str or "use max_completion_tokens" in err_str) and (
                "max_tokens" in current_kwargs
            ):
                logger.warning(f"[{provider_obj.model}] Swapping deprecated max_tokens to max_completion_tokens.")
                current_kwargs["max_completion_tokens"] = current_kwargs.pop("max_tokens")
                continue

            if (
                "unsupported parameter: max_completion_tokens" in err_str or "extra inputs are not permitted" in err_str
            ) and "max_completion_tokens" in current_kwargs:
                logger.warning(
                    f"[{provider_obj.model}] Swapping max_completion_tokens to max_tokens for compatible proxy."
                )
                current_kwargs["max_tokens"] = current_kwargs.pop("max_completion_tokens")
                continue

            if (
                "tool_choice" in err_str or "tool choice" in err_str or "unsupported parameter: tool_choice" in err_str
            ) and "tool_choice" in current_kwargs:
                logger.warning(
                    f"[{provider_obj.model}] tool_choice parameter not supported by endpoint; auto-recovering without tool_choice."
                )
                current_kwargs.pop("tool_choice", None)
                continue

            extra_body = current_kwargs.get("extra_body")
            if "reasoning" in err_str and isinstance(extra_body, dict) and "reasoning" in extra_body:
                logger.warning(
                    f"[{provider_obj.model}] extra_body.reasoning rejected by endpoint; stripping reasoning parameter and retrying."
                )
                cleaned_extra = dict(extra_body)
                cleaned_extra.pop("reasoning", None)
                current_kwargs["extra_body"] = cleaned_extra
                continue

            raise
    return None


def _get_field(obj: Any, key: str, default: Any = 0) -> Any:
    return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)


def extract_usage(usage: Any) -> tuple[int, int, int, int, Optional[float], int]:
    """Extract (input_tokens, output_tokens, cached_tokens, thinking_tokens, exact_cost, cache_creation_tokens)."""
    if not usage:
        return 0, 0, 0, 0, None, 0

    raw_inp = _get_field(usage, "prompt_tokens", 0)
    raw_out = _get_field(usage, "completion_tokens", 0)
    inp = int(raw_inp) if isinstance(raw_inp, (int, float)) else 0
    outp = int(raw_out) if isinstance(raw_out, (int, float)) else 0

    details = _get_field(usage, "prompt_tokens_details", None)
    raw_cached = _get_field(details, "cached_tokens", 0) if details else 0
    cached = int(raw_cached) if isinstance(raw_cached, (int, float)) else 0
    if not cached:
        raw_hit = _get_field(usage, "prompt_cache_hit_tokens", 0)
        cached = int(raw_hit) if isinstance(raw_hit, (int, float)) else 0

    raw_cc = _get_field(details, "cache_creation_tokens", 0) if details else 0
    cache_creation = int(raw_cc) if isinstance(raw_cc, (int, float)) else 0

    comp_details = _get_field(usage, "completion_tokens_details", None)
    raw_think = _get_field(comp_details, "reasoning_tokens", 0) if comp_details else 0
    thinking_tokens = int(raw_think) if isinstance(raw_think, (int, float)) else 0

    c_cost = _get_field(usage, "total_cost", None) or _get_field(usage, "cost", None)
    if c_cost is None:
        model_extra = _get_field(usage, "model_extra", None)
        if isinstance(model_extra, dict):
            c_cost = model_extra.get("cost") or model_extra.get("total_cost")
    exact_cost = float(c_cost) if isinstance(c_cost, (int, float)) and c_cost >= 0 else None
    return inp, outp, cached, thinking_tokens, exact_cost, cache_creation


async def record_response_usage(
    provider_obj: Any,
    response: Any,
    default_task: str,
    *,
    call_task_name: Any = None,
    call_task_role: Any = None,
    call_subsystem: Any = None,
    call_symbol: Any = None,
    call_prefix_hash: Any = None,
) -> None:
    """Persist token usage and cost metadata extracted from an OpenAI-style response."""
    if not (hasattr(response, "usage") and response.usage):
        return
    inp, outp, cached, thinking_tokens, exact_cost, cache_creation = provider_obj._extract_usage(response.usage)
    kw: dict[str, Any] = {}
    if cached > 0:
        kw["cached_tokens"] = cached
    if cache_creation > 0:
        kw["cache_creation_tokens"] = cache_creation
    if thinking_tokens > 0:
        kw["thinking_tokens"] = thinking_tokens
    if exact_cost is not None:
        kw["exact_cost"] = exact_cost
        kw["cost_source"] = "openrouter_exact"
        kw["is_paid"] = exact_cost > 0.0
    if call_task_role:
        kw["task_role"] = call_task_role
    if call_subsystem:
        kw["subsystem"] = call_subsystem
    if call_symbol:
        kw["symbol"] = call_symbol
    if call_prefix_hash:
        kw["prefix_hash"] = call_prefix_hash
    await provider_obj._save_token_usage(provider_obj.model, call_task_name or default_task, inp, outp, **kw)


__all__ = [
    "_BLOCKED_METADATA_HOSTS",
    "build_stream_config",
    "call_chat_completions_with_recovery",
    "consume_openai_stream",
    "extract_usage",
    "logger",
    "record_response_usage",
    "validate_provider_base_url",
]
