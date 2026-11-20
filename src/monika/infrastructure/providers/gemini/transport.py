"""Gemini generate / generateContent HTTP/SSE transport loop with MAX_TOKENS auto-recovery."""

from __future__ import annotations

import sys
import time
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
from monika.infrastructure.providers.gemini.auth_cooldown import logger
from monika.infrastructure.providers.gemini_protocol import _check_gemini_block, _gemini_stream_parser


def _facade_attr(name: str, default: Any) -> Any:
    """Resolve attribute from gemini_provider facade so test @patch bindings remain active."""
    facade = sys.modules.get("monika.infrastructure.providers.gemini_provider")
    return getattr(facade, name, default) if facade is not None else default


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
    """Execute Gemini generate/generateContent HTTP call with key rotation and MAX_TOKENS recovery."""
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
            logger.warning(f"Gemini {provider_obj.model} quota exhausted.")
            raise RateLimitError(f"Gemini {provider_obj.model} quota exhausted.", status=429)

    stream_config = provider_obj._build_stream_config()
    timeout_sec = float(provider_cfg.get("timeout_seconds", 360.0))
    num_free = len(provider_obj.free_api_keys) if provider_obj.free_api_keys else 0
    max_attempts = min(max(num_free + 2, 2), 6)
    task_name = kwargs.get("task_name", "generate")
    resolved_role = kwargs.get("task_role") or getattr(provider_obj, "role", None)
    last_err: Optional[Exception] = None

    for attempt in range(max_attempts):
        api_key = preselected_key if attempt == 0 and preselected_key else provider_obj._get_api_key(sticky=True)
        if not api_key:
            logger.error("No Gemini API key available.")
            raise APIStatusError(
                status=401, message=f"No Gemini API key available for {provider_obj.model}.", status_name="Unauthorized"
            )
        headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
        try:
            if use_streaming:
                stream_res = await stream_req_fn(
                    url,
                    payload=payload,
                    headers=headers,
                    config=stream_config,
                    parser=stream_parser_fn,
                    model_name=provider_obj.model,
                )
                outp, thoughts = await _record_gemini_usage(
                    provider_obj, stream_res.usage or {}, task_name=task_name, task_role=resolved_role, api_key=api_key
                )
                if stream_res.finish_reason == "MAX_TOKENS":
                    logger.warning(
                        f"Gemini {provider_obj.model} output truncated by token limit "
                        f"(finishReason=MAX_TOKENS, maxOutputTokens={eff_max_tokens}, outp={outp}, think={thoughts})"
                    )
                    if provider_obj.resolved_thinking_level != "MINIMAL":
                        recovery_payload = _build_recovery_payload(provider_obj, payload, max_tokens)
                        try:
                            rec_res = await stream_req_fn(
                                url,
                                payload=recovery_payload,
                                headers=headers,
                                config=stream_config,
                                parser=stream_parser_fn,
                                model_name=provider_obj.model,
                            )
                            if rec_res and rec_res.text:
                                await _record_gemini_usage(
                                    provider_obj,
                                    rec_res.usage or {},
                                    task_name=task_name,
                                    task_role=resolved_role,
                                    api_key=api_key,
                                )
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
                        logger.warning(f"Gemini {provider_obj.model} generate blocked/empty: {block}")
                        continue
                    outp, thoughts = await _record_gemini_usage(
                        provider_obj,
                        data.get("usageMetadata", {}),
                        task_name=task_name,
                        task_role=resolved_role,
                        api_key=api_key,
                    )
                    candidates = data.get("candidates", [])
                    if candidates and candidates[0].get("finishReason", "") == "MAX_TOKENS":
                        logger.warning(
                            f"Gemini {provider_obj.model} output truncated by token limit "
                            f"(finishReason=MAX_TOKENS, maxOutputTokens={eff_max_tokens}, outp={outp}, think={thoughts})"
                        )
                        if provider_obj.resolved_thinking_level != "MINIMAL":
                            recovery_payload = _build_recovery_payload(provider_obj, payload, max_tokens)
                            try:
                                rec_data = await fetch_fn(
                                    url,
                                    method="POST",
                                    json=recovery_payload,
                                    headers=headers,
                                    timeout=int(timeout_sec),
                                    max_retries=1,
                                    raise_on_429=True,
                                    use_circuit_breaker=False,
                                )
                                if rec_data and isinstance(rec_data, dict):
                                    rec_text = _extract_text_from_parts(rec_data)
                                    if rec_text is not None:
                                        return rec_text
                            except Exception as rec_err:
                                logger.warning(f"Gemini auto-recovery failed: {rec_err}")
                    extracted = _extract_text_from_parts(data)
                    if extracted is not None:
                        return extracted
        except RateLimitError as exc:
            last_err = exc
            provider_obj._sticky_session_key = None
            provider_obj._handle_rate_limit_error(api_key, exc, "generate", model_name=provider_obj.model)
            continue
        except (StreamTimeoutError, StreamSafetyTimeoutError) as exc:
            last_err = exc
            logger.warning(f"Gemini generate streaming timeout on {provider_obj.model}: {exc}")
            canon_m = getattr(provider_obj, "canonical_model", None) or canonical_gemini_model_name(provider_obj.model)
            provider_obj._key_cooldowns[(canon_m, api_key)] = time.time() + 15.0
            if canon_m:
                provider_obj._cooling_models.setdefault(api_key, set()).add(canon_m)
            if use_streaming:
                try:
                    logger.info(f"Gemini {provider_obj.model} attempting non-streaming fallback for generate...")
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
                        extracted = _extract_text_from_parts(data)
                        if extracted is not None:
                            return extracted
                except Exception as fb_err:
                    logger.warning(f"Gemini generate non-streaming fallback failed: {fb_err}")
            if attempt + 1 < max_attempts:
                continue
            raise
        except Exception as exc:
            last_err = exc
            if provider_obj._is_transient_error(exc):
                provider_obj._handle_rate_limit_error(api_key, exc, "generate", model_name=provider_obj.model)
                continue
            err_str = str(exc)
            status_code = getattr(exc, "status", None)
            if (
                status_code == 403
                or "403" in err_str
                or "PERMISSION_DENIED" in err_str
                or "insufficient authentication scopes" in err_str
            ) and api_key:
                clean_msg = format_api_error_summary(403, getattr(exc, "body", "") or err_str)
                logger.warning(
                    f"Gemini key ({mask_credential(api_key)}) rejected with 403 / insufficient scopes in generate. Cooling key for 24h and failing over to next pool key: {clean_msg}"
                )
                provider_obj._key_cooldowns[api_key] = time.time() + 86400.0
                provider_obj.rotate_api_key()
                continue
            clean_msg = format_api_error_summary(getattr(exc, "status", 500), getattr(exc, "body", "") or err_str)
            logger.warning(
                f"Gemini generate attempt {attempt + 1} failed with key ({mask_credential(api_key)}): {clean_msg}"
            )
            err_lower = (getattr(exc, "body", "") or err_str).lower()
            if status_code in (400, 404, 422) or "invalid_argument" in err_lower or "thought_signature" in err_lower:
                if isinstance(exc, (RateLimitError, APIStatusError)):
                    raise
                raise APIStatusError(
                    status=int(status_code or 400), message=clean_msg, body=getattr(exc, "body", "") or err_str
                ) from exc

    if last_err is not None:
        if isinstance(last_err, (RateLimitError, APIStatusError)):
            raise last_err
        raise APIStatusError(
            status=int(getattr(last_err, "status", None) or getattr(last_err, "status_code", None) or 502),
            message=f"Gemini generate failed for {provider_obj.model}: {last_err}",
            body=getattr(last_err, "body", "") or str(last_err),
        ) from last_err
    raise APIStatusError(
        status=502,
        message=f"Gemini generate failed or returned empty candidates for {provider_obj.model}.",
        status_name="Bad Gateway",
    )


__all__ = ["_facade_attr", "execute_generate_loop"]
