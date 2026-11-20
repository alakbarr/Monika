"""Gemini run_tool_agent HTTP/SSE transport loop and MockResponse serialization."""

from __future__ import annotations

import functools
import time
import uuid
from typing import Any, Optional

from monika.core.security.log_redactor import mask_credential
from monika.infrastructure.database.db import get_session
from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import (
    GeminiRateLimiter,
    canonical_gemini_model_name,
)
from monika.infrastructure.llm.rate_limiting.http_retry import (
    APIStatusError,
    RateLimitError,
    fetch_with_retry,
    format_api_error_summary,
)
from monika.infrastructure.llm.rate_limiting.streaming import (
    StreamSafetyTimeoutError,
    StreamTimeoutError,
    streaming_request,
)
from monika.infrastructure.providers.base_provider import MockBlock, MockResponse
from monika.infrastructure.providers.gemini.auth_cooldown import logger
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
    """Execute Gemini run_tool_agent call with key rotation and streaming/non-streaming fallback."""
    provider_cfg = (provider_obj.settings or {}).get("llm", {}).get("providers", {}).get("gemini", {})
    use_streaming = provider_cfg.get("streaming", {}).get("enabled", bool(provider_obj.settings))
    endpoint = "streamGenerateContent?alt=sse" if use_streaming else "generateContent"
    url = f"{provider_obj.BASE_URL}/{provider_obj.resolved_model}:{endpoint}"

    get_sess_fn = _facade_attr("get_session", get_session)
    rate_limiter_cls = _facade_attr("GeminiRateLimiter", GeminiRateLimiter)
    stream_req_fn = _facade_attr("streaming_request", streaming_request)
    fetch_fn = _facade_attr("fetch_with_retry", fetch_with_retry)
    check_block_fn = _facade_attr("_check_gemini_block", _check_gemini_block)
    stream_parser_fn = _facade_attr("_gemini_stream_parser", _gemini_stream_parser)

    preselected_key = provider_obj._get_api_key(sticky=True)
    async with get_sess_fn() as session:
        if not await rate_limiter_cls(session).try_acquire(provider_obj.model, api_key=preselected_key):
            raise RateLimitError(f"Gemini {provider_obj.model} quota exhausted.", status=429)

    data: Optional[dict[str, Any]] = None
    stream_res: Optional[Any] = None
    last_req_err: Any = None
    api_key = ""
    stream_config = provider_obj._build_stream_config()
    headers: dict[str, str] = {}
    timeout_sec = float(provider_cfg.get("timeout_seconds", 360.0))
    max_attempts = min(max(len(provider_obj.free_api_keys) if provider_obj.free_api_keys else 1, 1), 5)

    for attempt in range(max_attempts):
        api_key = preselected_key if attempt == 0 and preselected_key else provider_obj._get_api_key(sticky=True)
        if not api_key:
            break
        try:
            headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
            active_wd = getattr(provider_obj, "_active_watchdog", None)
            adv_fn = getattr(active_wd, "advance_generation", None)
            touch_cb = functools.partial(adv_fn, 1) if callable(adv_fn) else None
            if use_streaming:
                stream_res = await stream_req_fn(
                    url,
                    payload=payload,
                    headers=headers,
                    config=stream_config,
                    parser=stream_parser_fn,
                    model_name=provider_obj.model,
                    touch_callback=touch_cb,
                )
                break
            data = await fetch_fn(
                url,
                method="POST",
                json=payload,
                headers=headers,
                timeout=int(timeout_sec),
                max_retries=1,
                raise_on_429=True,
                use_circuit_breaker=False,
            )
            if data and isinstance(data, dict):
                block = check_block_fn(data)
                if block:
                    logger.warning(f"Gemini {provider_obj.model} run_tool_agent blocked/empty: {block}")
                    continue
                break
            last_req_err = "Empty/failed response from Gemini API"
        except RateLimitError as exc:
            provider_obj._handle_rate_limit_error(api_key, exc, "run_tool_agent", model_name=provider_obj.model)
            provider_obj._sticky_session_key = None
            last_req_err = exc
        except (StreamTimeoutError, StreamSafetyTimeoutError) as exc:
            logger.warning(f"Gemini run_tool_agent streaming timeout on {provider_obj.model}: {exc}")
            canon_m = getattr(provider_obj, "canonical_model", None) or canonical_gemini_model_name(provider_obj.model)
            provider_obj._key_cooldowns[(canon_m, api_key)] = time.time() + 15.0
            if canon_m:
                provider_obj._cooling_models.setdefault(api_key, set()).add(canon_m)
            last_req_err = exc
            if use_streaming:
                try:
                    logger.info(f"Gemini {provider_obj.model} attempting non-streaming fallback for run_tool_agent...")
                    fb_url = f"{provider_obj.BASE_URL}/{provider_obj.resolved_model}:generateContent"
                    data = await fetch_fn(
                        fb_url,
                        method="POST",
                        json=payload,
                        headers=headers,
                        timeout=int(timeout_sec),
                        max_retries=1,
                        raise_on_429=True,
                        use_circuit_breaker=False,
                    )
                    if data and isinstance(data, dict):
                        use_streaming = False
                        break
                except Exception as fb_err:
                    logger.warning(f"Gemini run_tool_agent non-streaming fallback failed: {fb_err}")
            if attempt + 1 < max_attempts:
                continue
            raise
        except Exception as exc:
            last_req_err = exc
            if provider_obj._is_transient_error(exc):
                provider_obj._handle_rate_limit_error(api_key, exc, "run_tool_agent", model_name=provider_obj.model)
                provider_obj._sticky_session_key = None
                continue
            status_code = getattr(exc, "status", None) or getattr(exc, "status_code", None)
            err_lower = str(getattr(exc, "body", "") or exc).lower()
            clean_msg = format_api_error_summary(getattr(exc, "status", 500), getattr(exc, "body", "") or str(exc))
            logger.warning(
                f"Gemini run_tool_agent attempt {attempt + 1} failed with key ({mask_credential(api_key)}): {clean_msg}"
            )
            if status_code in (400, 404, 422) or "invalid_argument" in err_lower or "thought_signature" in err_lower:
                raise

    if use_streaming:
        if stream_res is None:
            if isinstance(last_req_err, (RateLimitError, APIStatusError)):
                raise last_req_err
            raise APIStatusError(
                status=502,
                message=f"Gemini API streaming request failed for {provider_obj.model}: {last_req_err or 'all attempts failed'}",
                status_name="Bad Gateway",
            )
        return _stream_result_to_mock(provider_obj, stream_res, eff_max_tokens, api_key)

    if not data or not isinstance(data, dict):
        if isinstance(last_req_err, (RateLimitError, APIStatusError)):
            raise last_req_err
        raise APIStatusError(
            status=502,
            message=f"Gemini API request failed for {provider_obj.model}: {last_req_err or 'all attempts failed'}",
            status_name="Bad Gateway",
        )
    return _json_response_to_mock(provider_obj, data, eff_max_tokens, api_key, check_block_fn)


__all__ = ["execute_tool_agent_loop"]
