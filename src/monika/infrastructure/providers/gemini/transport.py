"""Gemini generate / generateContent HTTP/SSE transport loop with MAX_TOKENS auto-recovery."""

from __future__ import annotations

import asyncio
from contextlib import suppress
import functools
import inspect
import sys
import time
from typing import Any, Optional

from monika.core.primitives.liveness_context import advance_active_turn_generation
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
    resolve_provider_runtime_config,
    resolve_streaming_enabled,
)
from monika.infrastructure.providers.gemini.auth_cooldown import (
    execute_with_gemini_lease,
    logger,
    resolve_candidate_keys,
)
from monika.infrastructure.providers.gemini_protocol import _check_gemini_block, _gemini_stream_parser


def _facade_attr(name: str, default: Any) -> Any:
    """Resolve attribute from gemini_provider facade so test @patch bindings remain active."""
    facade = sys.modules.get("monika.infrastructure.providers.gemini_provider")
    return getattr(facade, name, default) if facade is not None else default


async def invoke_gemini_stream_request(
    stream_req_fn: Any,
    provider_obj: Any,
    url: str,
    *,
    payload: dict[str, Any],
    headers: dict[str, str],
    stream_config: Any,
    parser: Any,
) -> Any:
    """Invoke streaming_request, passing touch_callback only when supported by fn or its mock side_effect."""
    target = getattr(stream_req_fn, "side_effect", None)
    sig_fn = target if callable(target) else stream_req_fn
    accepts_touch = True
    with suppress(TypeError, ValueError):
        params = inspect.signature(sig_fn).parameters
        accepts_touch = "touch_callback" in params or any(
            p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
        )
    kwargs: dict[str, Any] = {
        "payload": payload,
        "headers": headers,
        "config": stream_config,
        "parser": parser,
        "model_name": provider_obj.model,
    }
    if accepts_touch:
        kwargs["touch_callback"] = functools.partial(advance_active_turn_generation, provider_obj, 1)
    return await stream_req_fn(url, **kwargs)


async def _record_gemini_usage(
    provider_obj: Any,
    usage_meta: dict[str, Any],
    *,
    task_name: str,
    task_role: Any,
    api_key: str,
) -> tuple[int, int]:
    """Persist token usage metrics for both streaming and non-streaming Gemini calls."""
    inp = usage_meta.get("promptTokenCount", 0)
    outp = usage_meta.get("candidatesTokenCount", 0)
    cached = usage_meta.get("cachedContentTokenCount", 0) or 0
    thoughts = usage_meta.get("thoughtsTokenCount", 0) or 0
    is_paid = provider_obj._is_paid_key(api_key)
    is_free = not is_paid
    if inp > 0 or outp > 0:
        await provider_obj._save_token_usage(
            provider_obj.model,
            task_name,
            inp,
            outp,
            task_role=task_role,
            cached_tokens=cached,
            thinking_tokens=thoughts,
            is_direct_free_tier=is_free,
            is_paid=is_paid,
            cost_source="gemini_paid_exact" if is_paid else "gemini_free_tier",
            exact_cost=0.0 if is_free else None,
        )
    return outp, thoughts


def _build_recovery_payload(provider_obj: Any, payload: dict[str, Any], max_tokens: Optional[int]) -> dict[str, Any]:
    is_v25 = "2.5" in str(provider_obj.model).lower()
    rec_thinking = {"thinkingBudget": 0} if is_v25 else {"thinkingLevel": "MINIMAL"}
    logger.info(
        f"Gemini {provider_obj.model} attempting auto-recovery retry with {rec_thinking} (output truncated by token limit)..."
    )
    recovery_payload = dict(payload)
    recovery_payload["generationConfig"] = dict(payload["generationConfig"])
    recovery_payload["generationConfig"]["thinkingConfig"] = rec_thinking
    recovery_payload["generationConfig"]["maxOutputTokens"] = provider_obj._resolve_recovery_max_tokens(
        max_tokens, is_v25
    )
    return recovery_payload


def _extract_text_from_parts(data: dict[str, Any]) -> Optional[str]:
    candidates = data.get("candidates", [])
    if not candidates:
        return None
    for part in candidates[0].get("content", {}).get("parts", []):
        if "text" in part and part.get("thought") is not True:
            return part["text"]
    return None


async def execute_generate_loop(
    provider_obj: Any,
    payload: dict[str, Any],
    eff_max_tokens: int,
    max_tokens: Optional[int],
    kwargs: dict[str, Any],
) -> Optional[str]:
    """Execute Gemini generate/generateContent HTTP call with leased key rotation and MAX_TOKENS recovery."""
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
    task_name = kwargs.get("task_name", "generate")
    resolved_role = kwargs.get("task_role") or getattr(provider_obj, "role", None)

    candidate_keys, tier, preferred_key = resolve_candidate_keys(provider_obj)
    est_tokens = estimate_gemini_payload_tokens(payload)

    async def _run_non_streaming(
        api_key: str, req_payload: dict[str, Any]
    ) -> tuple[dict[str, Any], int, int, int, int]:
        headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
        data = await fetch_fn(
            fb_url if use_streaming else url,
            method="POST",
            json=req_payload,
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
                message=f"Gemini generate error ({data.get('_status')}): {data.get('_body')}",
                body=str(data.get("_body") or ""),
                retry_after=data.get("_retry_after"),
            )
        if not isinstance(data, dict):
            raise APIStatusError(status=502, message=f"Gemini generate failed for {provider_obj.model}: empty response")
        block = check_block_fn(data)
        if block:
            raise APIStatusError(status=502, message=f"Gemini {provider_obj.model} generate blocked/empty: {block}")
        if _extract_text_from_parts(data) is None:
            raise APIStatusError(
                status=502,
                message=f"Gemini generate failed or returned empty candidates for {provider_obj.model}.",
            )
        usage = data.get("usageMetadata", {}) or {}
        outp, thoughts = await _record_gemini_usage(
            provider_obj, usage, task_name=task_name, task_role=resolved_role, api_key=api_key
        )
        return (
            data,
            int(usage.get("promptTokenCount", 0) or 0),
            outp,
            int(usage.get("cachedContentTokenCount", 0) or 0),
            thoughts,
        )

    async def _attempt_primary(api_key: str, _lease: Any) -> tuple[tuple[Any, bool], int, int, int, int]:
        if use_streaming:
            headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
            stream_res = await invoke_gemini_stream_request(
                stream_req_fn,
                provider_obj,
                url,
                payload=payload,
                headers=headers,
                stream_config=stream_config,
                parser=stream_parser_fn,
            )
            usage = stream_res.usage or {}
            outp, thoughts = await _record_gemini_usage(
                provider_obj, usage, task_name=task_name, task_role=resolved_role, api_key=api_key
            )
            return (
                (stream_res, True),
                int(usage.get("promptTokenCount", 0) or 0),
                outp,
                int(usage.get("cachedContentTokenCount", 0) or 0),
                thoughts,
            )
        data, inp, outp, cached, thoughts = await _run_non_streaming(api_key, payload)
        return ((data, False), inp, outp, cached, thoughts)

    t_call_start = time.monotonic()

    async def _on_stream_timeout() -> Optional[tuple[Any, bool]]:
        try:
            rem_timeout = min(120.0, max(15.0, timeout_sec - (time.monotonic() - t_call_start)))
            logger.info(
                f"Gemini {provider_obj.model} attempting non-streaming fallback for generate (timeout={rem_timeout:.0f}s)..."
            )

            async def _attempt_fb(api_key: str, _lease: Any) -> tuple[dict[str, Any], int, int, int, int]:
                async with asyncio.timeout(rem_timeout):
                    return await _run_non_streaming(api_key, payload)

            fb_data, _fb_key = await execute_with_gemini_lease(
                provider_obj=provider_obj,
                model=provider_obj.model,
                candidate_keys=candidate_keys,
                tier=tier,
                estimated_tokens=est_tokens,
                task_role=resolved_role,
                method_name="generate_fallback",
                attempt_fn=_attempt_fb,
                rate_limiter_cls=rate_limiter_cls,
                preferred_key=preferred_key,
                timeout_seconds=rem_timeout,
                allow_cooling_sole_key=(len(candidate_keys) == 1),
            )
            return (fb_data, False)
        except Exception as fb_err:
            logger.warning(f"Gemini generate non-streaming fallback failed: {fb_err}")
            return None

    (res_obj, was_stream), _used_key = await execute_with_gemini_lease(
        provider_obj=provider_obj,
        model=provider_obj.model,
        candidate_keys=candidate_keys,
        tier=tier,
        estimated_tokens=est_tokens,
        task_role=resolved_role,
        method_name="generate",
        attempt_fn=_attempt_primary,
        rate_limiter_cls=rate_limiter_cls,
        preferred_key=preferred_key,
        prefer_sticky_cache=True,
        timeout_seconds=timeout_sec,
        on_stream_timeout=_on_stream_timeout if use_streaming else None,
    )

    if was_stream:
        stream_res = res_obj
        if stream_res.finish_reason == "MAX_TOKENS":
            usage = stream_res.usage or {}
            outp = int(usage.get("candidatesTokenCount", 0) or 0)
            thoughts = int(usage.get("thoughtsTokenCount", 0) or 0)
            logger.warning(
                f"Gemini {provider_obj.model} output truncated by token limit "
                f"(finishReason=MAX_TOKENS, maxOutputTokens={eff_max_tokens}, outp={outp}, think={thoughts})"
            )
            if provider_obj.resolved_thinking_level != "MINIMAL":
                recovery_payload = _build_recovery_payload(provider_obj, payload, max_tokens)
                rec_tokens = estimate_gemini_payload_tokens(recovery_payload)
                try:

                    async def _attempt_rec_stream(api_key: str, _lease: Any) -> tuple[Any, int, int, int, int]:
                        headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
                        rec_res = await stream_req_fn(
                            url,
                            payload=recovery_payload,
                            headers=headers,
                            config=stream_config,
                            parser=stream_parser_fn,
                            model_name=provider_obj.model,
                        )
                        r_usage = rec_res.usage or {}
                        r_outp, r_thoughts = await _record_gemini_usage(
                            provider_obj, r_usage, task_name=task_name, task_role=resolved_role, api_key=api_key
                        )
                        return (
                            rec_res,
                            int(r_usage.get("promptTokenCount", 0) or 0),
                            r_outp,
                            int(r_usage.get("cachedContentTokenCount", 0) or 0),
                            r_thoughts,
                        )

                    rec_res, _rec_key = await execute_with_gemini_lease(
                        provider_obj=provider_obj,
                        model=provider_obj.model,
                        candidate_keys=candidate_keys,
                        tier=tier,
                        estimated_tokens=rec_tokens,
                        task_role=resolved_role,
                        method_name="generate_recovery",
                        attempt_fn=_attempt_rec_stream,
                        rate_limiter_cls=rate_limiter_cls,
                        preferred_key=preferred_key,
                        timeout_seconds=timeout_sec,
                    )
                    if rec_res and rec_res.text:
                        return rec_res.text
                except Exception as rec_err:
                    logger.warning(f"Gemini auto-recovery failed: {rec_err}")
            elif outp > 0 and stream_res.text:
                logger.warning(
                    f"Gemini {provider_obj.model} partial output returned (think={thoughts}, outp={outp}). Recovery not applicable."
                )
                return stream_res.text
        if stream_res.text:
            return stream_res.text
    else:
        data = res_obj
        candidates = data.get("candidates", [])
        if candidates and candidates[0].get("finishReason", "") == "MAX_TOKENS":
            usage = data.get("usageMetadata", {}) or {}
            outp = int(usage.get("candidatesTokenCount", 0) or 0)
            thoughts = int(usage.get("thoughtsTokenCount", 0) or 0)
            logger.warning(
                f"Gemini {provider_obj.model} output truncated by token limit "
                f"(finishReason=MAX_TOKENS, maxOutputTokens={eff_max_tokens}, outp={outp}, think={thoughts})"
            )
            if provider_obj.resolved_thinking_level != "MINIMAL":
                recovery_payload = _build_recovery_payload(provider_obj, payload, max_tokens)
                rec_tokens = estimate_gemini_payload_tokens(recovery_payload)
                try:

                    async def _attempt_rec_json(api_key: str, _lease: Any) -> tuple[dict[str, Any], int, int, int, int]:
                        return await _run_non_streaming(api_key, recovery_payload)

                    rec_data, _rec_key = await execute_with_gemini_lease(
                        provider_obj=provider_obj,
                        model=provider_obj.model,
                        candidate_keys=candidate_keys,
                        tier=tier,
                        estimated_tokens=rec_tokens,
                        task_role=resolved_role,
                        method_name="generate_recovery",
                        attempt_fn=_attempt_rec_json,
                        rate_limiter_cls=rate_limiter_cls,
                        preferred_key=preferred_key,
                        timeout_seconds=timeout_sec,
                    )
                    return _extract_text_from_parts(rec_data) or ""
                except Exception as rec_err:
                    logger.warning(f"Gemini auto-recovery failed: {rec_err}")
        return _extract_text_from_parts(data) or ""

    raise APIStatusError(
        status=502,
        message=f"Gemini generate failed or returned empty candidates for {provider_obj.model}.",
        status_name="Bad Gateway",
    )


__all__ = ["_facade_attr", "execute_generate_loop"]
