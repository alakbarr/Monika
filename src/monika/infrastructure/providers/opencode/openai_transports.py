"""OpenCode OpenAI chat-completions and responses dialect dispatchers + shared telemetry finalizer."""

from __future__ import annotations

import asyncio
import inspect
import json
import time
from typing import Any, Optional

from monika.infrastructure.llm.rate_limiting.http_retry import APIStatusError
from monika.infrastructure.llm.rate_limiting.streaming import (
    StreamSafetyTimeoutError,
    StreamTimeoutError,
)
from monika.infrastructure.providers.base_provider import MockBlock, MockResponse
from monika.infrastructure.providers.responses_protocol import (
    build_responses_payload,
    execute_responses_request,
    stream_result_to_mock_response,
)
from monika.infrastructure.providers.schema_normalizer import ToolSchemaNormalizer


async def record_and_finalize_response(
    provider_obj: Any,
    blocks: list[MockBlock],
    stop_reason: str,
    in_tok: int,
    out_tok: int,
    cache_read: int,
    raw_cost: Any,
    billing_source: str,
    task_name: str,
    start_ts: float,
    *,
    input_is_uncached: bool = False,
) -> MockResponse:
    """Compute cost telemetry, save token usage row, and return populated MockResponse."""
    paid, cost_val, cost_src = provider_obj._compute_cost_telemetry(
        {
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "cache_read_input_tokens": cache_read,
            "cost": raw_cost,
            "billing_source": billing_source,
        }
    )
    latency_ms = int((time.monotonic() - start_ts) * 1000)
    save_kwargs: dict[str, Any] = {
        "model_name": provider_obj.model,
        "task_name": task_name,
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "cached_tokens": cache_read,
        "execution_time_ms": latency_ms,
        "exact_cost": cost_val,
        "cost_source": cost_src,
        "is_paid": paid,
    }
    if input_is_uncached:
        save_kwargs["input_is_uncached"] = True
    await provider_obj._save_token_usage(**save_kwargs)
    resp = MockResponse(
        content=blocks,
        stop_reason=stop_reason,
        input_tokens=in_tok,
        output_tokens=out_tok,
        cached_tokens=cache_read,
    )
    resp.is_paid = paid
    return resp


async def _close_stream_handle(stream: Any) -> None:
    for closer in (
        getattr(getattr(stream, "response", None), "aclose", None),
        getattr(stream, "aclose", None),
        getattr(stream, "close", None),
    ):
        if callable(closer):
            try:
                res = closer()
                if inspect.isawaitable(res):
                    await res
                return
            except Exception:
                import logging as _logging

                _logging.getLogger("monika.suppressed").debug("suppressed")


async def dispatch_chat_completions(
    provider_obj: Any,
    *,
    messages: list[Any],
    system_prompt: Any = None,
    tools: Optional[list[Any]] = None,
    tool_choice: Any = None,
    response_format: Optional[dict[str, Any]] = None,
    temperature: Optional[float] = None,
    max_tokens: Optional[int] = None,
    thinking_level: Optional[str] = None,
    on_delta: Optional[Any] = None,
    task_name: str = "opencode_chat",
) -> MockResponse:
    """Execute OpenAI Chat Completions dialect streaming request for OpenCode."""
    client = provider_obj._get_openai_client()
    if client is None:
        raise APIStatusError(
            status=401, message="OPENCODE_API_KEY is missing.", url=f"{provider_obj.base_root}/openai/v1"
        )

    wire_messages = provider_obj._messages_to_openai_wire(messages, system_prompt)
    eff_max_tokens = provider_obj._effective_max_tokens(max_tokens)
    eff_thinking = thinking_level if thinking_level is not None else provider_obj.thinking_level

    req_kwargs: dict[str, Any] = {
        "model": provider_obj.model,
        "messages": wire_messages,
        "max_tokens": eff_max_tokens,
        "stream": True,
        "stream_options": {"include_usage": True},
        "extra_headers": provider_obj._default_headers(),
    }
    if provider_obj.model_spec.supports_temperature and temperature is not None:
        req_kwargs["temperature"] = float(temperature)
    elif (
        provider_obj.model_spec.supports_temperature and getattr(provider_obj, "default_temperature", None) is not None
    ):
        req_kwargs["temperature"] = float(provider_obj.default_temperature)

    if tools:
        req_kwargs["tools"] = ToolSchemaNormalizer.to_openai(tools)
        clamped_tc = provider_obj._clamp_tool_choice(tool_choice, True)
        if clamped_tc is not None:
            req_kwargs["tool_choice"] = clamped_tc

    if response_format and provider_obj.model_spec.supports_structured_output:
        req_kwargs["response_format"] = response_format

    effort = provider_obj._clamp_reasoning_effort(eff_thinking)
    if effort and provider_obj.model_spec.reasoning_style == "effort":
        req_kwargs["reasoning_effort"] = effort
    elif provider_obj.model_spec.reasoning_style == "toggle" and str(eff_thinking).lower() not in (
        "",
        "none",
        "off",
        "disabled",
    ):
        req_kwargs["extra_body"] = {"thinking": {"type": "enabled"}}

    stream_cfg = provider_obj._build_stream_config()
    start_ts = time.monotonic()
    last_event_time = start_ts
    is_first_chunk = True
    chunks_received = 0
    text_parts: list[str] = []
    reasoning_parts: list[str] = []
    tool_acc: dict[int, dict[str, str]] = {}
    finish_reason = "stop"
    in_tok = 0
    out_tok = 0
    cache_read = 0
    raw_cost = None
    billing_source = ""

    stream = await asyncio.wait_for(
        client.chat.completions.create(**req_kwargs), timeout=stream_cfg.first_chunk_timeout
    )
    stream_iter = stream.__aiter__()
    try:
        while True:
            effective_timeout = stream_cfg.first_chunk_timeout if is_first_chunk else stream_cfg.idle_timeout
            try:
                chunk = await asyncio.wait_for(stream_iter.__anext__(), timeout=effective_timeout)
            except StopAsyncIteration:
                break
            except asyncio.TimeoutError:
                now = time.monotonic()
                timeout_type = "first chunk" if is_first_chunk else "idle"
                raise StreamTimeoutError(
                    f"OpenCode streaming {timeout_type} timeout ({effective_timeout:.0f}s) "
                    f"for {provider_obj.model} after {chunks_received} chunks",
                    idle_seconds=now - last_event_time,
                    chunks_received=chunks_received,
                )

            now = time.monotonic()
            if (now - start_ts) > stream_cfg.safety_timeout:
                raise StreamSafetyTimeoutError(
                    f"OpenCode stream safety timeout {stream_cfg.safety_timeout:.0f}s exceeded for {provider_obj.model}",
                    idle_seconds=now - last_event_time,
                    chunks_received=chunks_received,
                )

            last_event_time = now
            chunks_received += 1
            is_first_chunk = False
            provider_obj._touch_watchdog()
            usage = getattr(chunk, "usage", None)
            if usage is not None:
                in_tok = int(getattr(usage, "prompt_tokens", 0) or getattr(usage, "input_tokens", 0) or in_tok)
                out_tok = int(getattr(usage, "completion_tokens", 0) or getattr(usage, "output_tokens", 0) or out_tok)
                details = getattr(usage, "prompt_tokens_details", None)
                if details is not None:
                    cache_read = int(getattr(details, "cached_tokens", 0) or cache_read)
                u_extra = getattr(usage, "model_extra", None) or {}
                c_extra = getattr(chunk, "model_extra", None) or {}
                raw_cost = getattr(usage, "cost", None)
                if raw_cost is None:
                    raw_cost = u_extra.get("cost", c_extra.get("cost", raw_cost))
                b_src = (
                    getattr(usage, "billing_source", None)
                    or u_extra.get("billing_source")
                    or c_extra.get("billing_source")
                )
                if b_src:
                    billing_source = str(b_src)

            choices = getattr(chunk, "choices", None) or []
            if not choices:
                continue
            ch0 = choices[0]
            if getattr(ch0, "finish_reason", None):
                finish_reason = str(ch0.finish_reason)
            delta = getattr(ch0, "delta", None)
            if delta is None:
                continue
            c_delta = getattr(delta, "content", None)
            if c_delta:
                text_parts.append(str(c_delta))
                if on_delta is not None:
                    on_delta(str(c_delta))
            r_delta = getattr(delta, "reasoning_content", None) or getattr(delta, "reasoning", None)
            if r_delta:
                reasoning_parts.append(str(r_delta))
            for tc in getattr(delta, "tool_calls", None) or []:
                idx = int(getattr(tc, "index", 0) or 0)
                slot = tool_acc.setdefault(idx, {"id": "", "name": "", "args": ""})
                if getattr(tc, "id", None):
                    slot["id"] = str(tc.id)
                fn = getattr(tc, "function", None)
                if fn is not None:
                    if getattr(fn, "name", None):
                        slot["name"] += str(fn.name)
                    if getattr(fn, "arguments", None):
                        slot["args"] += str(fn.arguments)
    finally:
        await _close_stream_handle(stream)

    blocks: list[MockBlock] = []
    full_reasoning = "".join(reasoning_parts)
    if full_reasoning:
        blocks.append(MockBlock(type="thinking", thinking=full_reasoning, text=full_reasoning))
    full_text = "".join(text_parts)
    if full_text:
        blocks.append(MockBlock(type="text", text=full_text))
    for idx in sorted(tool_acc.keys()):
        slot = tool_acc[idx]
        try:
            parsed_args = json.loads(slot["args"]) if slot["args"].strip() else {}
        except Exception:
            parsed_args = {}
        blocks.append(
            MockBlock(
                type="tool_use",
                id=slot["id"] or f"call_{idx}",
                name=slot["name"],
                input=parsed_args if isinstance(parsed_args, dict) else {},
            )
        )
    if any(b.type == "tool_use" for b in blocks) and finish_reason in ("stop", ""):
        finish_reason = "tool_calls"

    stop_reason = (
        "tool_use" if finish_reason == "tool_calls" else ("max_tokens" if finish_reason == "length" else "end_turn")
    )
    return await record_and_finalize_response(
        provider_obj, blocks, stop_reason, in_tok, out_tok, cache_read, raw_cost, billing_source, task_name, start_ts
    )


async def dispatch_responses(
    provider_obj: Any,
    *,
    messages: list[Any],
    system_prompt: Any = None,
    tools: Optional[list[Any]] = None,
    tool_choice: Any = None,
    response_format: Optional[dict[str, Any]] = None,
    temperature: Optional[float] = None,
    max_tokens: Optional[int] = None,
    thinking_level: Optional[str] = None,
    on_delta: Optional[Any] = None,
    task_name: str = "opencode_responses",
) -> MockResponse:
    """Execute OpenAI Responses API dialect streaming request for OpenCode."""
    if not provider_obj.api_key:
        raise APIStatusError(
            status=401,
            message="OPENCODE_API_KEY is missing.",
            url=f"{provider_obj.base_root}/openai/v1/responses",
        )
    start_ts = time.monotonic()
    clamped_tc = provider_obj._clamp_tool_choice(tool_choice, bool(tools))
    eff_max_tokens = provider_obj._effective_max_tokens(max_tokens)
    eff_thinking = thinking_level if thinking_level is not None else provider_obj.thinking_level
    effort = provider_obj._clamp_reasoning_effort(eff_thinking) or "none"
    payload = build_responses_payload(
        model=provider_obj.model,
        messages=messages,
        system_prompt=provider_obj._format_system_prompt_text(system_prompt) or None,
        tools=tools,
        tool_choice=clamped_tc,
        thinking_level=effort,
        prompt_cache_key=provider_obj.session_id,
        response_format=response_format if provider_obj.model_spec.supports_structured_output else None,
        temperature=(
            temperature
            if provider_obj.model_spec.supports_temperature and temperature is not None
            else (provider_obj.default_temperature if provider_obj.model_spec.supports_temperature else None)
        ),
        max_output_tokens=eff_max_tokens,
        is_codex_backend=False,
    )
    headers = {
        **provider_obj._default_headers(),
        "Authorization": f"Bearer {provider_obj.api_key}",
        "Accept": "text/event-stream",
        "Content-Type": "application/json",
    }
    url = f"{provider_obj.base_root}/openai/v1/responses"
    stream_res, stream_state = await execute_responses_request(
        url=url,
        headers=headers,
        payload=payload,
        stream_config=provider_obj._build_stream_config(),
        model_name=provider_obj.model,
        touch_callback=provider_obj._touch_watchdog,
        on_delta=on_delta,
    )
    usage_dict = stream_res.usage or {}
    paid, cost_val, cost_src = provider_obj._compute_cost_telemetry(usage_dict)
    resp = stream_result_to_mock_response(stream_res, stream_state=stream_state)
    resp.is_paid = paid
    latency_ms = int((time.monotonic() - start_ts) * 1000)
    await provider_obj._save_token_usage(
        model_name=provider_obj.model,
        task_name=task_name,
        input_tokens=resp.input_tokens,
        output_tokens=resp.output_tokens,
        cached_tokens=resp.cached_tokens,
        thinking_tokens=resp.thinking_tokens,
        execution_time_ms=latency_ms,
        exact_cost=cost_val,
        cost_source=cost_src,
        is_paid=paid,
    )
    return resp


__all__ = [
    "dispatch_chat_completions",
    "dispatch_responses",
    "record_and_finalize_response",
]
