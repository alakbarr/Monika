"""OpenCode Anthropic Messages, Gemini generateContent, and System One decision dialect dispatchers."""

from __future__ import annotations

import asyncio
import inspect
import logging
import math
import secrets
import time
from typing import Any, Optional

from monika.core.primitives.async_locks import LoopBoundAsyncLock
from monika.core.primitives.decision_primitives import (
    normalize_decisions_questions,
    parse_decisions_json_response,
    remap_sanitized_decision_answers,
    sanitize_decision_question_map,
)
from monika.infrastructure.llm.rate_limiting.http_retry import APIStatusError, RateLimitError
from monika.infrastructure.llm.rate_limiting.streaming import (
    StreamResult,
    StreamSafetyTimeoutError,
    StreamTimeoutError,
    streaming_request,
)
from monika.infrastructure.network.http_client_factory import HttpClientFactory
from monika.infrastructure.providers.base_provider import MockBlock, MockResponse
from monika.infrastructure.providers.gemini_protocol import (
    GEMINI_THINKING_LEVEL_MAP,
    _check_gemini_block,
    _gemini_stream_parser,
    _sanitize_schema_for_gemini,
)
from monika.infrastructure.providers.opencode.models import extract_opencode_usage_metadata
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
    cache_creation_tokens = 0
    thinking_tokens = 0
    raw_cost = None
    billing_source = ""
    opencode_meta: dict[str, Any] = {}
    stop_reason = "end_turn"

    if "temperature" in req_kwargs:
        _stream_params = inspect.signature(client.messages.stream).parameters
        if "temperature" not in _stream_params and not any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in _stream_params.values()
        ):
            _eb = dict(req_kwargs.get("extra_body") or {})
            _eb["temperature"] = req_kwargs.pop("temperature")
            req_kwargs["extra_body"] = _eb

    async with asyncio.timeout(stream_cfg.safety_timeout):
        async with client.messages.stream(**req_kwargs) as stream:
            stream_iter = stream.__aiter__()
            while True:
                effective_timeout = stream_cfg.first_chunk_timeout if is_first_chunk else stream_cfg.idle_timeout
                try:
                    event = await asyncio.wait_for(stream_iter.__anext__(), timeout=effective_timeout)
                except StopAsyncIteration:
                    break
                except asyncio.TimeoutError as exc:
                    now = time.monotonic()
                    timeout_type = "first chunk" if is_first_chunk else "idle"
                    raise StreamTimeoutError(
                        f"OpenCode Anthropic streaming {timeout_type} timeout ({effective_timeout:.0f}s) "
                        f"for {provider_obj.model} after {chunks_received} events",
                        idle_seconds=now - last_event_time,
                        chunks_received=chunks_received,
                    ) from exc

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
                cache_creation_tokens = int(getattr(usage, "cache_creation_input_tokens", 0) or 0)
                oc_info = extract_opencode_usage_metadata(usage)
                raw_cost = oc_info["raw_cost"]
                billing_source = oc_info["billing_source"]
                opencode_meta = oc_info["opencode"]
                thinking_tokens = oc_info["reasoning_tokens"]
                if oc_info["cache_creation_tokens"] > cache_creation_tokens:
                    cache_creation_tokens = oc_info["cache_creation_tokens"]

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
        thinking_tokens=thinking_tokens,
        cache_creation_tokens=cache_creation_tokens,
        opencode_meta=opencode_meta or None,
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
    if res.thinking_text:
        thought_sig = str(getattr(res, "thought_signature", "") or "")
        blocks.append(
            MockBlock(
                type="thinking",
                thinking=res.thinking_text,
                text=res.thinking_text,
                signature=thought_sig or None,
                thought_signature=thought_sig or None,
            )
        )
    if res.text:
        blocks.append(MockBlock(type="text", text=res.text))
    for idx, tc in enumerate(res.tool_calls):
        tc_sig = tc.get("thoughtSignature")
        blocks.append(
            MockBlock(
                type="tool_use",
                id=f"call_{idx}_{secrets.token_hex(4)}",
                name=str(tc.get("name", "")),
                input=dict(tc.get("args", {}) or {}),
                thought_signature=str(tc_sig) if tc_sig else None,
            )
        )
    usage_meta = res.usage or {}
    in_tok = int(usage_meta.get("promptTokenCount", 0) or 0)
    out_tok = int(usage_meta.get("candidatesTokenCount", 0) or 0)
    cache_read = int(usage_meta.get("cachedContentTokenCount", 0) or 0)
    thinking_tokens = int(usage_meta.get("thoughtsTokenCount", 0) or 0)
    oc_info = extract_opencode_usage_metadata(usage_meta)
    if oc_info["reasoning_tokens"] > thinking_tokens:
        thinking_tokens = oc_info["reasoning_tokens"]
    stop_reason = "tool_use" if any(b.type == "tool_use" for b in blocks) else "end_turn"
    return await record_and_finalize_response(
        provider_obj,
        blocks,
        stop_reason,
        in_tok,
        out_tok,
        cache_read,
        oc_info["raw_cost"],
        oc_info["billing_source"],
        task_name,
        start_ts,
        thinking_tokens=thinking_tokens,
        cache_creation_tokens=oc_info["cache_creation_tokens"],
        opencode_meta=oc_info["opencode"] or None,
    )


_SYSTEMONE_PACE_LOCK = LoopBoundAsyncLock()
_SYSTEMONE_LAST_TS: list[float] = [0.0]


async def dispatch_systemone(
    provider_obj: Any,
    *,
    state: Any,
    questions: dict[str, Any],
    timeout: float = 20.0,
    task_name: str = "opencode_systemone",
    pacing_seconds: float | None = None,
) -> Any:
    """Execute OpenCode System One decision model request (keyless for jev-1.13-free)."""
    url = f"{provider_obj.base_root}/systemone/v1/systemone"
    if not provider_obj.model_spec.is_free and not provider_obj.api_key:
        raise APIStatusError(status=401, message="OPENCODE_API_KEY is missing.", url=url)

    sanitized_q, wire_to_orig = sanitize_decision_question_map(questions)
    normalized_q = normalize_decisions_questions(sanitized_q, noul_criteria_mode="preserve")
    payload: dict[str, Any] = {
        "model": provider_obj.model,
        "state": state if isinstance(state, (str, dict, list)) else str(state),
        "questions": normalized_q,
    }
    headers = {
        **provider_obj._default_headers(),
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    if provider_obj.api_key:
        headers["Authorization"] = f"Bearer {provider_obj.api_key}"

    raw_pace = pacing_seconds if pacing_seconds is not None else getattr(provider_obj, "pacing_seconds", 0.35)
    eff_pace = (
        max(0.0, float(raw_pace))
        if isinstance(raw_pace, (int, float)) and not isinstance(raw_pace, bool) and math.isfinite(float(raw_pace))
        else 0.35
    )
    if eff_pace > 0.0:
        async with _SYSTEMONE_PACE_LOCK:
            now_mono = time.monotonic()
            wait_for = max(0.0, _SYSTEMONE_LAST_TS[0] + eff_pace - now_mono)
            _SYSTEMONE_LAST_TS[0] = now_mono + wait_for
        if wait_for > 0.0:
            await asyncio.sleep(wait_for)

    start_ts = time.monotonic()
    session = await HttpClientFactory.get_instance().get_session()
    async with asyncio.timeout(timeout):
        async with session.post(url, headers=headers, json=payload) as resp:
            if resp.status != 200:
                body_text = await resp.text()
                resp_headers = getattr(resp, "headers", None) or {}
                raw_ra = resp_headers.get("Retry-After") or resp_headers.get("retry-after")
                parsed_ra: Optional[float] = None
                if raw_ra:
                    try:
                        parsed_ra = float(raw_ra)
                    except ValueError, TypeError:
                        parsed_ra = None
                if resp.status == 429:
                    raise RateLimitError(
                        f"OpenCode System One rate limited (429): {body_text}",
                        body=body_text,
                        retry_after=parsed_ra,
                        status=429,
                    )
                raise APIStatusError(
                    status=resp.status,
                    message=f"OpenCode System One failed ({resp.status}): {body_text}",
                    body=body_text,
                    url=url,
                    retry_after=parsed_ra,
                )
            data = await resp.json()

    provider_obj._touch_watchdog()
    raw_usage = data.get("usage") if isinstance(data, dict) else None
    usage: dict[str, Any] = raw_usage if isinstance(raw_usage, dict) else {}
    in_tok = int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0)
    out_tok = int(usage.get("output_tokens") or usage.get("completion_tokens") or 0)
    cache_read = int(usage.get("cache_read_input_tokens") or 0)
    oc_info = extract_opencode_usage_metadata(usage)
    if oc_info["cache_read_tokens"] > cache_read:
        cache_read = oc_info["cache_read_tokens"]

    try:
        await record_and_finalize_response(
            provider_obj,
            [],
            "end_turn",
            in_tok,
            out_tok,
            cache_read,
            oc_info["raw_cost"],
            oc_info["billing_source"],
            task_name,
            start_ts,
            thinking_tokens=oc_info["reasoning_tokens"],
            cache_creation_tokens=oc_info["cache_creation_tokens"],
            opencode_meta=oc_info["opencode"] or None,
        )
    except Exception as exc:
        logging.getLogger("TradingAgent.Providers.OpenCode").debug(
            "Non-fatal System One telemetry save failure: %s", exc
        )

    parsed = parse_decisions_json_response(data, default_model=provider_obj.model)
    return remap_sanitized_decision_answers(parsed, wire_to_orig)


__all__ = ["dispatch_generate_content", "dispatch_messages", "dispatch_systemone"]
