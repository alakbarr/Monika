"""OpenCode Anthropic Messages and Gemini generateContent dialect dispatchers."""

from __future__ import annotations

import asyncio
import secrets
import time
from typing import Any, Optional

from monika.infrastructure.llm.rate_limiting.http_retry import APIStatusError
from monika.infrastructure.llm.rate_limiting.streaming import (
    StreamResult,
    StreamSafetyTimeoutError,
    StreamTimeoutError,
    streaming_request,
)
from monika.infrastructure.providers.base_provider import MockBlock, MockResponse
from monika.infrastructure.providers.gemini_protocol import (
    GEMINI_THINKING_LEVEL_MAP,
    _check_gemini_block,
    _gemini_stream_parser,
    _sanitize_schema_for_gemini,
)
from monika.infrastructure.providers.opencode.openai_transports import record_and_finalize_response
from monika.infrastructure.providers.schema_normalizer import ToolSchemaNormalizer


async def dispatch_messages(
    provider_obj: Any,
    *,
    messages: list[Any],
    system_prompt: Any = None,
    tools: Optional[list[Any]] = None,
    tool_choice: Any = None,
    temperature: Optional[float] = None,
    max_tokens: Optional[int] = None,
    thinking_level: Optional[str] = None,
    on_delta: Optional[Any] = None,
    task_name: str = "opencode_messages",
) -> MockResponse:
    """Execute Anthropic Messages dialect streaming request for OpenCode."""
    client = provider_obj._get_anthropic_client()
    if client is None:
        raise APIStatusError(
            status=401, message="OPENCODE_API_KEY is missing.", url=f"{provider_obj.base_root}/anthropic/v1/messages"
        )

    wire_messages = provider_obj._messages_to_anthropic_wire(messages)
    eff_max_tokens = provider_obj._effective_max_tokens(max_tokens)
    eff_thinking = thinking_level if thinking_level is not None else provider_obj.thinking_level

    req_kwargs: dict[str, Any] = {
        "model": provider_obj.model,
        "messages": wire_messages,
        "max_tokens": eff_max_tokens,
        "extra_headers": provider_obj._default_headers(),
    }
    formatted_sys = provider_obj._format_anthropic_system_payload(system_prompt)
    if formatted_sys:
        req_kwargs["system"] = formatted_sys
    effort = provider_obj._clamp_reasoning_effort(eff_thinking)
    if effort and provider_obj.model_spec.supports_reasoning:
        budget = {"low": 2048, "medium": 4096, "high": 10000, "xhigh": 16000, "max": 32000}.get(effort, 4096)
        req_kwargs["thinking"] = {"type": "enabled", "budget_tokens": budget}
        req_kwargs["max_tokens"] = min(max(eff_max_tokens, budget + 1024), provider_obj.model_spec.max_output_tokens)
    elif provider_obj.model_spec.supports_temperature and temperature is not None:
        req_kwargs["temperature"] = float(temperature)
    elif (
        provider_obj.model_spec.supports_temperature and getattr(provider_obj, "default_temperature", None) is not None
    ):
        req_kwargs["temperature"] = float(provider_obj.default_temperature)

    if tools:
        req_kwargs["tools"] = ToolSchemaNormalizer.to_anthropic(tools)
        clamped_tc = provider_obj._clamp_tool_choice(tool_choice, True)
        if clamped_tc in ("auto", "none"):
            req_kwargs["tool_choice"] = {"type": clamped_tc}
        elif clamped_tc == "required":
            req_kwargs["tool_choice"] = {"type": "any"}
        elif isinstance(clamped_tc, dict):
            req_kwargs["tool_choice"] = clamped_tc

    stream_cfg = provider_obj._build_stream_config()
    start_ts = time.monotonic()
    last_event_time = start_ts
    is_first_chunk = True
    chunks_received = 0
    blocks: list[MockBlock] = []
    reasoning_parts: list[str] = []
    in_tok = 0
    out_tok = 0
    cache_read = 0
    raw_cost = None
    billing_source = ""
    stop_reason = "end_turn"

    async with asyncio.timeout(stream_cfg.safety_timeout):
        async with client.messages.stream(**req_kwargs) as stream:
            stream_iter = stream.__aiter__()
            while True:
                effective_timeout = stream_cfg.first_chunk_timeout if is_first_chunk else stream_cfg.idle_timeout
                try:
                    event = await asyncio.wait_for(stream_iter.__anext__(), timeout=effective_timeout)
                except StopAsyncIteration:
                    break
                except asyncio.TimeoutError:
                    now = time.monotonic()
                    timeout_type = "first chunk" if is_first_chunk else "idle"
                    raise StreamTimeoutError(
                        f"OpenCode Anthropic streaming {timeout_type} timeout ({effective_timeout:.0f}s) "
                        f"for {provider_obj.model} after {chunks_received} events",
                        idle_seconds=now - last_event_time,
                        chunks_received=chunks_received,
                    )

                now = time.monotonic()
                if (now - start_ts) > stream_cfg.safety_timeout:
                    raise StreamSafetyTimeoutError(
                        f"OpenCode Anthropic stream safety timeout {stream_cfg.safety_timeout:.0f}s exceeded for {provider_obj.model}",
                        idle_seconds=now - last_event_time,
                        chunks_received=chunks_received,
                    )
                last_event_time = now
                chunks_received += 1
                is_first_chunk = False
                provider_obj._touch_watchdog()
                if getattr(event, "type", "") == "content_block_delta":
                    delta = getattr(event, "delta", None)
                    dtype = getattr(delta, "type", "") if delta is not None else ""
                    if dtype == "text_delta":
                        txt = str(getattr(delta, "text", ""))
                        if txt and on_delta is not None:
                            on_delta(txt)
                    elif dtype == "thinking_delta":
                        thk = str(getattr(delta, "thinking", ""))
                        if thk:
                            reasoning_parts.append(thk)
            final_msg = await asyncio.wait_for(stream.get_final_message(), timeout=stream_cfg.idle_timeout)
            stop_reason = str(getattr(final_msg, "stop_reason", None) or "end_turn")
            has_thinking_blk = False
            for blk in getattr(final_msg, "content", []) or []:
                btype = getattr(blk, "type", "")
                if btype == "thinking":
                    thk_txt = str(getattr(blk, "thinking", "") or "")
                    if thk_txt:
                        has_thinking_blk = True
                        blocks.append(
                            MockBlock(
                                type="thinking",
                                thinking=thk_txt,
                                text=thk_txt,
                                signature=str(getattr(blk, "signature", "") or ""),
                            )
                        )
                elif btype == "text":
                    blocks.append(MockBlock(type="text", text=str(getattr(blk, "text", ""))))
                elif btype == "tool_use":
                    blocks.append(
                        MockBlock(
                            type="tool_use",
                            id=str(getattr(blk, "id", "")),
                            name=str(getattr(blk, "name", "")),
                            input=dict(getattr(blk, "input", {}) or {}),
                        )
                    )
            if not has_thinking_blk and reasoning_parts:
                full_thk = "".join(reasoning_parts)
                blocks.insert(0, MockBlock(type="thinking", thinking=full_thk, text=full_thk))
            usage = getattr(final_msg, "usage", None)
            if usage is not None:
                in_tok = int(getattr(usage, "input_tokens", 0) or 0)
                out_tok = int(getattr(usage, "output_tokens", 0) or 0)
                cache_read = int(getattr(usage, "cache_read_input_tokens", 0) or 0)
                raw_cost = getattr(usage, "cost", None)
                billing_source = str(getattr(usage, "billing_source", "") or "")

    return await record_and_finalize_response(
        provider_obj,
        blocks,
        stop_reason,
        in_tok,
        out_tok,
        cache_read,
        raw_cost,
        billing_source,
        task_name,
        start_ts,
        input_is_uncached=True,
    )


async def dispatch_generate_content(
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
    task_name: str = "opencode_gemini",
) -> MockResponse:
    """Execute Google Gemini generateContent SSE dialect request for OpenCode."""
    if not provider_obj.api_key:
        raise APIStatusError(
            status=401,
            message="OPENCODE_API_KEY is missing.",
            url=f"{provider_obj.base_root}/google/v1beta/models/{provider_obj.model}:streamGenerateContent",
        )

    contents = provider_obj._messages_to_gemini_wire(messages)
    eff_max_tokens = provider_obj._effective_max_tokens(max_tokens)
    eff_thinking = thinking_level if thinking_level is not None else provider_obj.thinking_level

    gen_config: dict[str, Any] = {"maxOutputTokens": eff_max_tokens}
    if provider_obj.model_spec.supports_temperature and temperature is not None:
        gen_config["temperature"] = float(temperature)
    elif (
        provider_obj.model_spec.supports_temperature and getattr(provider_obj, "default_temperature", None) is not None
    ):
        gen_config["temperature"] = float(provider_obj.default_temperature)
    effort = provider_obj._clamp_reasoning_effort(eff_thinking)
    if effort:
        gen_config["thinkingConfig"] = {"thinkingLevel": GEMINI_THINKING_LEVEL_MAP.get(effort, "MEDIUM")}
    if response_format and provider_obj.model_spec.supports_structured_output:
        gen_config["responseMimeType"] = "application/json"
        schema = response_format.get("json_schema", {}).get("schema") if isinstance(response_format, dict) else None
        if isinstance(schema, dict):
            gen_config["responseSchema"] = _sanitize_schema_for_gemini(schema)

    payload: dict[str, Any] = {"contents": contents, "generationConfig": gen_config}
    sys_text = provider_obj._format_system_prompt_text(system_prompt)
    if sys_text:
        payload["systemInstruction"] = {"parts": [{"text": sys_text}]}
    if tools:
        payload["tools"] = ToolSchemaNormalizer.to_gemini(tools)
        clamped_tc = provider_obj._clamp_tool_choice(tool_choice, True)
        if clamped_tc in ("auto", "none", "required"):
            mode_map = {"auto": "AUTO", "none": "NONE", "required": "ANY"}
            payload["toolConfig"] = {"functionCallingConfig": {"mode": mode_map[clamped_tc]}}

    url = f"{provider_obj.base_root}/google/v1beta/models/{provider_obj.model}:streamGenerateContent?alt=sse"
    headers = {
        **provider_obj._default_headers(),
        "x-goog-api-key": provider_obj.api_key,
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
    }

    last_block_err: Optional[str] = None

    def _parse(chunk: dict, result: StreamResult) -> bool:
        nonlocal last_block_err
        block_err = _check_gemini_block(chunk)
        if block_err and block_err != "empty_candidates":
            last_block_err = block_err
        prev_len = len(result.text)
        done = _gemini_stream_parser(chunk, result)
        provider_obj._touch_watchdog()
        if on_delta is not None and len(result.text) > prev_len:
            on_delta(result.text[prev_len:])
        return done

    start_ts = time.monotonic()
    res = await streaming_request(
        url=url,
        headers=headers,
        payload=payload,
        parser=_parse,
        config=provider_obj._build_stream_config(),
        model_name=provider_obj.model,
        touch_callback=provider_obj._touch_watchdog,
    )
    if last_block_err and not res.text and not res.tool_calls:
        raise APIStatusError(status=400, message=f"Gemini stream blocked: {last_block_err}", url=url)

    blocks: list[MockBlock] = []
    if res.text:
        blocks.append(MockBlock(type="text", text=res.text))
    for idx, tc in enumerate(res.tool_calls):
        blocks.append(
            MockBlock(
                type="tool_use",
                id=f"call_{idx}_{secrets.token_hex(4)}",
                name=str(tc.get("name", "")),
                input=dict(tc.get("args", {}) or {}),
            )
        )
    usage_meta = res.usage or {}
    in_tok = int(usage_meta.get("promptTokenCount", 0) or 0)
    out_tok = int(usage_meta.get("candidatesTokenCount", 0) or 0)
    cache_read = int(usage_meta.get("cachedContentTokenCount", 0) or 0)
    stop_reason = "tool_use" if any(b.type == "tool_use" for b in blocks) else "end_turn"
    return await record_and_finalize_response(
        provider_obj,
        blocks,
        stop_reason,
        in_tok,
        out_tok,
        cache_read,
        usage_meta.get("cost"),
        str(usage_meta.get("billing_source", "")),
        task_name,
        start_ts,
    )


__all__ = ["dispatch_generate_content", "dispatch_messages"]
