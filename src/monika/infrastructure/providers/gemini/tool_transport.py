"""Gemini run_tool_agent HTTP/SSE transport loop and MockResponse serialization."""

from __future__ import annotations

import asyncio
import functools
import time
import uuid
from typing import Any, Optional

from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import (
    GeminiRateLimiter,
    estimate_gemini_payload_tokens,
)
from monika.infrastructure.llm.rate_limiting.http_retry import (
    APIStatusError,
    fetch_with_retry,
)
from monika.infrastructure.llm.rate_limiting.streaming import (
    StreamSafetyTimeoutError,
    StreamTimeoutError,
    streaming_request,
)
from monika.infrastructure.providers.base_provider import (
    MockBlock,
    MockResponse,
    resolve_provider_runtime_config,
    resolve_streaming_enabled,
)
from monika.infrastructure.providers.gemini.auth_cooldown import (
    execute_with_gemini_lease,
    logger,
    resolve_candidate_keys,
)
from monika.infrastructure.providers.gemini.transport import _facade_attr
from monika.infrastructure.providers.gemini_protocol import _check_gemini_block, _gemini_stream_parser


def _stream_result_to_mock(provider_obj: Any, stream_res: Any, eff_max_tokens: int, api_key: str) -> MockResponse:
    blocks: list[MockBlock] = []
    stop_reason = "end_turn"
    if stream_res.finish_reason == "MAX_TOKENS":
        logger.warning(
            f"Gemini {provider_obj.model} run_tool_agent output truncated by token limit (finishReason=MAX_TOKENS, maxOutputTokens={eff_max_tokens})"
        )
        stop_reason = "max_tokens"
    if stream_res.thinking_text:
        sig = getattr(stream_res, "thought_signature", "") or ""
        blocks.append(
            MockBlock(
                type="thinking",
                thinking=stream_res.thinking_text,
                text=stream_res.thinking_text,
                thought=True,
                signature=sig,
                thought_signature=sig,
                thoughtSignature=sig,
            )
        )
    if stream_res.text:
        blocks.append(MockBlock(type="text", text=stream_res.text))
    for tc in stream_res.tool_calls:
        ts = tc.get("thoughtSignature") or f"gemini_tool_fallback_{uuid.uuid4().hex[:8]}"
        blk = MockBlock(type="tool_use", name=tc["name"], input=tc.get("args", {}), id=ts)
        if tc.get("thoughtSignature"):
            setattr(blk, "thoughtSignature", tc["thoughtSignature"])
            setattr(blk, "thought_signature", tc["thoughtSignature"])
        blocks.append(blk)
        stop_reason = "tool_use"
    usage = stream_res.usage or {}
    resp = MockResponse(
        content=blocks,
        stop_reason=stop_reason,
        input_tokens=usage.get("promptTokenCount", 0),
        output_tokens=usage.get("candidatesTokenCount", 0),
        thinking_tokens=usage.get("thoughtsTokenCount", 0) or 0,
        cached_tokens=usage.get("cachedContentTokenCount", 0) or 0,
    )
    resp.is_paid = provider_obj._is_paid_key(api_key)
    return resp


def _json_response_to_mock(
    provider_obj: Any, data: dict[str, Any], eff_max_tokens: int, api_key: str, check_block_fn: Any
) -> MockResponse:
    candidates = data.get("candidates", [])
    if not candidates:
        block_info = check_block_fn(data) or "unknown"
        raise Exception(f"Gemini returned empty candidates (block_info={block_info}). Full response: {data}")
    parts = candidates[0].get("content", {}).get("parts", [])
    blocks: list[MockBlock] = []
    stop_reason = "end_turn"
    if candidates[0].get("finishReason", "") == "MAX_TOKENS":
        logger.warning(
            f"Gemini {provider_obj.model} run_tool_agent output truncated by token limit (finishReason=MAX_TOKENS, maxOutputTokens={eff_max_tokens})"
        )
        stop_reason = "max_tokens"
    for part in parts:
        if "text" in part:
            ts = part.get("thoughtSignature") or part.get("thought_signature")
            if part.get("thought") is True:
                blocks.append(
                    MockBlock(
                        type="thinking", text=part["text"], thought=True, thought_signature=ts, thoughtSignature=ts
                    )
                )
            else:
                blocks.append(MockBlock(type="text", text=part["text"]))
        elif "functionCall" in part:
            fc = part["functionCall"]
            ts = (
                part.get("thoughtSignature")
                or part.get("thought_signature")
                or fc.get("id")
                or f"gemini_tool_fallback_{uuid.uuid4().hex[:8]}"
            )
            blk = MockBlock(type="tool_use", name=fc["name"], input=fc.get("args", {}), id=ts)
            if "thoughtSignature" in part or "thought_signature" in part:
                setattr(blk, "thoughtSignature", ts)
                setattr(blk, "thought_signature", ts)
            blocks.append(blk)
            stop_reason = "tool_use"
    usage = data.get("usageMetadata", {})
    resp = MockResponse(
        content=blocks,
        stop_reason=stop_reason,
        input_tokens=usage.get("promptTokenCount", 0),
        output_tokens=usage.get("candidatesTokenCount", 0),
        thinking_tokens=usage.get("thoughtsTokenCount", 0) or 0,
        cached_tokens=usage.get("cachedContentTokenCount", 0) or 0,
    )
    resp.is_paid = provider_obj._is_paid_key(api_key)
    return resp


async def execute_tool_agent_loop(provider_obj: Any, payload: dict[str, Any], eff_max_tokens: int) -> MockResponse:
    """Execute Gemini run_tool_agent call with leased key rotation and streaming/non-streaming fallback."""
    provider_cfg = resolve_provider_runtime_config(provider_obj.settings, "gemini")
    use_streaming = resolve_streaming_enabled(provider_obj.settings, "gemini")
    endpoint = "streamGenerateContent?alt=sse" if use_streaming else "generateContent"
    url = f"{provider_obj.BASE_URL}/{provider_obj.resolved_model}:{endpoint}"
    fb_url = f"{provider_obj.BASE_URL}/{provider_obj.resolved_model}:generateContent"

    rate_limiter_cls = _facade_attr("GeminiRateLimiter", GeminiRateLimiter)
    stream_req_fn = _facade_attr("streaming_request", streaming_request)
    fetch_fn = _facade_attr("fetch_with_retry", fetch_with_retry)
    check_block_fn = _facade_attr("_check_gemini_block", _check_gemini_block)
    stream_parser_fn = _facade_attr("_gemini_stream_parser", _gemini_stream_parser)

    stream_config = provider_obj._build_stream_config()
    timeout_sec = float(provider_cfg.get("timeout_seconds", 360.0))
    resolved_role = getattr(provider_obj, "role", None)

    candidate_keys, tier, preferred_key = resolve_candidate_keys(provider_obj)
    est_tokens = estimate_gemini_payload_tokens(payload)

    async def _run_non_streaming(api_key: str) -> tuple[dict[str, Any], int, int, int, int]:
        headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
        data = await fetch_fn(
            fb_url if use_streaming else url,
            method="POST",
            json=payload,
            headers=headers,
            timeout=int(timeout_sec),
            max_retries=1,
            raise_on_429=True,
            return_error_info=True,
            use_circuit_breaker=False,
            use_public_session=False,
        )
        if isinstance(data, dict) and data.get("_error"):
            raise APIStatusError(
                status=int(data.get("_status") or 502),
                message=f"Gemini run_tool_agent error ({data.get('_status')}): {data.get('_body')}",
                body=str(data.get("_body") or ""),
                retry_after=data.get("_retry_after"),
            )
        if not isinstance(data, dict):
            raise APIStatusError(
                status=502,
                message=f"Gemini API request failed for {provider_obj.model}: empty response",
            )
        block = check_block_fn(data)
        if block:
            raise APIStatusError(
                status=502, message=f"Gemini {provider_obj.model} run_tool_agent blocked/empty: {block}"
            )
        usage = data.get("usageMetadata", {}) or {}
        return (
            data,
            int(usage.get("promptTokenCount", 0) or 0),
            int(usage.get("candidatesTokenCount", 0) or 0),
            int(usage.get("cachedContentTokenCount", 0) or 0),
            int(usage.get("thoughtsTokenCount", 0) or 0),
        )

    async def _attempt_primary(api_key: str, _lease: Any) -> tuple[tuple[Any, bool], int, int, int, int]:
        if use_streaming:
            headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
            active_wd = getattr(provider_obj, "_active_watchdog", None)
            adv_fn = getattr(active_wd, "advance_generation", None)
            touch_cb = functools.partial(adv_fn, 1) if callable(adv_fn) else None
            stream_res = await stream_req_fn(
                url,
                payload=payload,
                headers=headers,
                config=stream_config,
                parser=stream_parser_fn,
                model_name=provider_obj.model,
                touch_callback=touch_cb,
            )
            usage = stream_res.usage or {}
            return (
                (stream_res, True),
                int(usage.get("promptTokenCount", 0) or 0),
                int(usage.get("candidatesTokenCount", 0) or 0),
                int(usage.get("cachedContentTokenCount", 0) or 0),
                int(usage.get("thoughtsTokenCount", 0) or 0),
            )
        data, inp, outp, cached, think = await _run_non_streaming(api_key)
        return ((data, False), inp, outp, cached, think)

    t_call_start = time.monotonic()

    async def _on_stream_timeout() -> Optional[tuple[Any, bool]]:
        try:
            rem_timeout = min(120.0, max(15.0, timeout_sec - (time.monotonic() - t_call_start)))
            logger.info(
                f"Gemini {provider_obj.model} attempting non-streaming fallback for run_tool_agent (timeout={rem_timeout:.0f}s)..."
            )

            async def _attempt_fb(api_key: str, _lease: Any) -> tuple[dict[str, Any], int, int, int, int]:
                async with asyncio.timeout(rem_timeout):
                    return await _run_non_streaming(api_key)

            fb_data, _fb_key = await execute_with_gemini_lease(
                provider_obj=provider_obj,
                model=provider_obj.model,
                candidate_keys=candidate_keys,
                tier=tier,
                estimated_tokens=est_tokens,
                task_role=resolved_role,
                method_name="run_tool_agent_fallback",
                attempt_fn=_attempt_fb,
                rate_limiter_cls=rate_limiter_cls,
                preferred_key=preferred_key,
                prefer_sticky_cache=True,
                timeout_seconds=rem_timeout,
                empty_keys_status=502,
                allow_cooling_sole_key=(len(candidate_keys) == 1),
            )
            return (fb_data, False)
        except Exception as fb_err:
            logger.warning(f"Gemini run_tool_agent non-streaming fallback failed: {fb_err}")
            return None

    num_free = len(getattr(provider_obj, "free_api_keys", None) or [])
    legacy_max = min(max(num_free if num_free else 1, 1), 5)

    (res_obj, was_stream), used_key = await execute_with_gemini_lease(
        provider_obj=provider_obj,
        model=provider_obj.model,
        candidate_keys=candidate_keys,
        tier=tier,
        estimated_tokens=est_tokens,
        task_role=resolved_role,
        method_name="run_tool_agent",
        attempt_fn=_attempt_primary,
        rate_limiter_cls=rate_limiter_cls,
        preferred_key=preferred_key,
        prefer_sticky_cache=True,
        timeout_seconds=timeout_sec,
        empty_keys_status=502,
        empty_keys_message=(
            f"Gemini API {'streaming ' if use_streaming else ''}request failed "
            f"for {provider_obj.model}: all attempts failed"
        ),
        on_stream_timeout=_on_stream_timeout if use_streaming else None,
        legacy_max_attempts=legacy_max,
    )

    if was_stream:
        return _stream_result_to_mock(provider_obj, res_obj, eff_max_tokens, used_key)
    return _json_response_to_mock(provider_obj, res_obj, eff_max_tokens, used_key, check_block_fn)


__all__ = ["execute_tool_agent_loop"]
