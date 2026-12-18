"""Gemini API key rotation, cooldown isolation, RPC error classification, and lease execution."""

from __future__ import annotations

import asyncio
import logging
import random
import time
from typing import Any, Awaitable, Callable, Optional

from monika.core.security.log_redactor import mask_credential
from monika.infrastructure.providers.base_provider import resolve_provider_stream_config
from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import (
    GeminiKeyLease,
    GeminiQuotaExhaustedError,
    GeminiRateLimiter,
    canonical_gemini_model_name,
    get_model_quota,
)
from monika.infrastructure.llm.rate_limiting.http_retry import (
    APIStatusError,
    RateLimitError,
    format_api_error_summary,
)
from monika.infrastructure.llm.rate_limiting.streaming import (
    StreamConfig,
    StreamSafetyTimeoutError,
    StreamTimeoutError,
)
from monika.infrastructure.providers.gemini.rpc_error_classifier import (
    GeminiErrorKind,
    ParsedGeminiError,
    classify_gemini_rpc_error,
    parse_google_duration,
)

logger = logging.getLogger("TradingAgent.GeminiProvider")

_ORIGINAL_TRY_ACQUIRE = GeminiRateLimiter.try_acquire
_ORIGINAL_LIMITER_CLS = GeminiRateLimiter


def _state_owner_cls(provider_obj: Any) -> Any:
    """Resolve root GeminiProvider class so subclasses share key index and cooldown tables."""
    for base in provider_obj.__class__.__mro__:
        if base.__name__ == "GeminiProvider" and hasattr(base, "_key_cooldowns"):
            return base
    return provider_obj.__class__


def is_key_cooling(provider_obj: Any, api_key: Optional[str], now: float) -> bool:
    """Check model-isolated and global RPD key cooldown state."""
    if not api_key:
        return False
    cls = _state_owner_cls(provider_obj)
    canon = getattr(provider_obj, "canonical_model", None) or canonical_gemini_model_name(provider_obj.model)

    if ("FORBIDDEN", api_key) in cls._key_cooldowns:
        if cls._key_cooldowns[("FORBIDDEN", api_key)] > now:
            return True
        cls._key_cooldowns.pop(("FORBIDDEN", api_key), None)

    if ("ALL", api_key) in cls._key_cooldowns:
        if cls._key_cooldowns[("ALL", api_key)] > now:
            return True
        cls._key_cooldowns.pop(("ALL", api_key), None)

    if (canon, api_key) in cls._key_cooldowns:
        if cls._key_cooldowns[(canon, api_key)] > now:
            return True
        cls._key_cooldowns.pop((canon, api_key), None)
        if api_key in cls._cooling_models:
            cls._cooling_models[api_key].discard(canon)
            if not cls._cooling_models[api_key]:
                cls._cooling_models.pop(api_key, None)

    if api_key in cls._key_cooldowns:
        if cls._key_cooldowns[api_key] > now:
            cooling_for = cls._cooling_models.get(api_key, set())
            if cooling_for and canon not in cooling_for:
                return False
            return True
        cls._key_cooldowns.pop(api_key, None)
        cls._cooling_models.pop(api_key, None)
    return False


def is_paid_key(provider_obj: Any, api_key: Optional[str]) -> bool:
    """Return True when the given key is an explicit paid key and not in the free pool."""
    if not api_key:
        return False
    if provider_obj.paid_api_key and api_key == provider_obj.paid_api_key:
        return api_key not in provider_obj.free_api_keys
    return False


def resolve_candidate_keys(provider_obj: Any) -> tuple[list[str], str, Optional[str]]:
    """Resolve (candidate_keys, tier, preferred_key) for a GeminiProvider instance, fail-closed on budget pause."""
    try:
        from monika.infrastructure.database.cost_tracker import CostTracker

        budget_paused = bool(CostTracker.is_budget_paused_cached())
    except Exception:
        budget_paused = True

    if getattr(provider_obj, "gemini_tier", "free") == "paid":
        if budget_paused:
            logger.warning(
                f"[GeminiProvider] Global AI Budget is paused. Rejecting paid Gemini model/tier for '{provider_obj.model}'."
            )
            return ([], "paid", None)
        if getattr(provider_obj, "paid_api_key", None):
            return ([provider_obj.paid_api_key], "paid", provider_obj.paid_api_key)
        if getattr(provider_obj, "free_api_keys", None):
            return (list(provider_obj.free_api_keys), "free", getattr(provider_obj, "_sticky_session_key", None))
        return ([], "paid", None)

    free_keys = list(getattr(provider_obj, "free_api_keys", None) or [])
    if free_keys:
        return (free_keys, "free", getattr(provider_obj, "_sticky_session_key", None))

    single = getattr(provider_obj, "api_key", None)
    if single:
        is_paid = bool(provider_obj._is_paid_key(single))
        if is_paid and budget_paused:
            return ([], "paid", None)
        return ([single], "paid" if is_paid else "free", single)

    return ([], "free", None)


def get_api_key(provider_obj: Any, sticky: bool = False) -> Optional[str]:
    """Select an eligible free or paid Gemini API key, failing closed when budget is paused."""
    now = time.time()
    cls = _state_owner_cls(provider_obj)
    is_paid_request = provider_obj.gemini_tier == "paid"
    try:
        from monika.infrastructure.database.cost_tracker import CostTracker

        budget_paused = bool(CostTracker.is_budget_paused_cached())
    except Exception:
        budget_paused = True

    if is_paid_request:
        if budget_paused:
            logger.warning(
                f"[GeminiProvider] Global AI Budget is paused. Rejecting paid Gemini model/tier for '{provider_obj.model}'."
            )
            return None
        if provider_obj.paid_api_key and not provider_obj._is_key_cooling(provider_obj.paid_api_key, now):
            return provider_obj.paid_api_key
        logger.warning(
            f"Model {provider_obj.model} called but GEMINI_PAID_API_KEY is empty or cooling down. Fallback to free key."
        )

    if sticky or getattr(provider_obj, "_sticky_session_key", None):
        sticky_key = getattr(provider_obj, "_sticky_session_key", None)
        if (
            sticky_key
            and not provider_obj._is_key_cooling(sticky_key, now)
            and not (provider_obj._is_paid_key(sticky_key) and budget_paused)
            and (
                not provider_obj.free_api_keys
                or sticky_key == provider_obj.free_api_keys[cls._key_index % len(provider_obj.free_api_keys)]
            )
        ):
            return sticky_key

        if provider_obj.free_api_keys:
            for offset in range(len(provider_obj.free_api_keys)):
                candidate = provider_obj.free_api_keys[(cls._key_index + offset) % len(provider_obj.free_api_keys)]
                if not provider_obj._is_key_cooling(candidate, now):
                    cls._key_index = (cls._key_index + offset) % len(provider_obj.free_api_keys)
                    provider_obj._sticky_session_key = candidate
                    return candidate

        if (
            provider_obj.api_key
            and not provider_obj._is_key_cooling(provider_obj.api_key, now)
            and not (provider_obj._is_paid_key(provider_obj.api_key) and budget_paused)
        ):
            provider_obj._sticky_session_key = provider_obj.api_key
            return provider_obj.api_key

    if provider_obj.free_api_keys:
        for _ in range(len(provider_obj.free_api_keys)):
            key = provider_obj.free_api_keys[cls._key_index % len(provider_obj.free_api_keys)]
            cls._key_index += 1
            if not provider_obj._is_key_cooling(key, now):
                return key

    if (
        provider_obj.api_key
        and not provider_obj._is_key_cooling(provider_obj.api_key, now)
        and not (provider_obj._is_paid_key(provider_obj.api_key) and budget_paused)
    ):
        return provider_obj.api_key

    if provider_obj.free_api_keys:
        canon = getattr(provider_obj, "canonical_model", None) or canonical_gemini_model_name(provider_obj.model)
        non_forbidden = [
            k
            for k in provider_obj.free_api_keys
            if not (("FORBIDDEN", k) in cls._key_cooldowns and cls._key_cooldowns[("FORBIDDEN", k)] > now)
        ]
        if not non_forbidden:
            return None

        def _get_key_cooldown_exp(k: str) -> float:
            if ("ALL", k) in cls._key_cooldowns and cls._key_cooldowns[("ALL", k)] > now:
                return cls._key_cooldowns[("ALL", k)]
            if (canon, k) in cls._key_cooldowns and cls._key_cooldowns[(canon, k)] > now:
                return cls._key_cooldowns[(canon, k)]
            return cls._key_cooldowns.get(k, 0.0)

        return min(non_forbidden, key=_get_key_cooldown_exp)

    if (
        provider_obj.api_key
        and not (
            ("FORBIDDEN", provider_obj.api_key) in cls._key_cooldowns
            and cls._key_cooldowns[("FORBIDDEN", provider_obj.api_key)] > now
        )
        and not (provider_obj._is_paid_key(provider_obj.api_key) and (not is_paid_request or budget_paused))
    ):
        return provider_obj.api_key
    return None


def is_forbidden_key_error(error: Any) -> bool:
    """Return True when an error reflects a project/key-scoped HTTP 403 rejection."""
    status_code = getattr(error, "status", None) or getattr(error, "status_code", None)
    body = str(getattr(error, "body", "") or error)
    body_lower = body.lower()
    return bool(
        status_code == 403
        or "403" in body_lower
        or "permission_denied" in body_lower
        or "permission denied" in body_lower
        or "free tier is not available" in body_lower
        or "insufficient authentication scopes" in body_lower
    )


def mark_key_forbidden(
    provider_obj: Any,
    api_key: str,
    error: Any,
    method_name: str = "generate",
) -> None:
    """Permanently cool a 403-rejected Gemini key for 24h and sync CredentialPool."""
    if not api_key:
        return
    cls = _state_owner_cls(provider_obj)
    until = time.time() + 86400.0
    cls._key_cooldowns[("FORBIDDEN", api_key)] = until
    cls._key_cooldowns[("ALL", api_key)] = until
    cls._key_cooldowns[api_key] = until
    provider_obj._sticky_session_key = None
    cls.rotate_api_key()
    clean_msg = format_api_error_summary(403, getattr(error, "body", "") or str(error))
    logger.warning(
        f"Gemini key ({mask_credential(api_key)}) rejected with 403 / forbidden in {method_name}. "
        f"Cooling key for 24h across all Gemini models and rotating: {clean_msg}"
    )
    try:
        from monika.infrastructure.credentials.credential_pool import get_credential_pool

        pool = get_credential_pool()
        if pool is not None:
            pool.report_failure(
                "gemini",
                api_key,
                reason="project_free_tier_forbidden_403",
                is_permanent=True,
            )
    except Exception as pool_err:
        logger.debug(f"CredentialPool 403 sync non-fatal: {pool_err}")


def is_transient_error(error: Any) -> bool:
    """Return True if an error indicates transient Gemini rate-limit or capacity overload."""
    if is_forbidden_key_error(error):
        return False
    if isinstance(error, RateLimitError):
        return True
    status = getattr(error, "status", None) or getattr(error, "status_code", None)
    err_str = str(getattr(error, "body", "") or error).lower()
    if status in (400, 404, 422) or "invalid_argument" in err_str or "thought_signature" in err_str:
        return False
    if status in (429, 500, 502, 503, 504, 529):
        return True
    return any(
        k in err_str
        for k in (
            "429",
            "503",
            "502",
            "504",
            "529",
            "rate limit",
            "resource_exhausted",
            "unavailable",
            "high demand",
            "spikes in demand",
            "overloaded",
            "capacity",
            "temporarily unavailable",
            "try again later",
            "service unavailable",
        )
    )


def handle_rate_limit_error(
    cls: Any,
    api_key: str,
    error: Exception,
    method_name: str = "generate",
    model_name: str = "",
) -> None:
    """Classify Gemini 429/5xx overload or RPD errors and record model-isolated key cooldowns."""
    parsed = classify_gemini_rpc_error(error, model_name=model_name)
    canon = canonical_gemini_model_name(model_name)
    now = time.time()
    cooldown_sec = parsed.cooldown_seconds if parsed.cooldown_seconds > 0.0 else 65.0
    until = now + cooldown_sec

    if parsed.is_rpd:
        if canon:
            cls._key_cooldowns[(canon, api_key)] = until
            cls._cooling_models.setdefault(api_key, set()).add(canon)
            cls.rotate_api_key()
            logger.error(
                f"Gemini key hit RPD quota for model '{canon}' in {method_name} ({mask_credential(api_key)}). "
                f"Model cooldown {cooldown_sec / 3600.0:.1f}h until reset."
            )
        else:
            cooldown_sec = 86400.0
            until = now + cooldown_sec
            cls._key_cooldowns[api_key] = until
            cls._key_cooldowns[("ALL", api_key)] = until
            cls.rotate_api_key()
            logger.error(
                f"Gemini key hit RPD quota in {method_name} ({mask_credential(api_key)}). "
                f"Cooldown {cooldown_sec / 3600.0:.1f}h."
            )
        return

    if canon:
        cls._key_cooldowns[(canon, api_key)] = until
        cls._key_cooldowns[api_key] = until
        cls._cooling_models.setdefault(api_key, set()).add(canon)
    else:
        cls._key_cooldowns[api_key] = until
    cls.rotate_api_key()

    if parsed.kind == GeminiErrorKind.SERVER_OVERLOAD:
        logger.warning(
            f"Gemini key ({mask_credential(api_key)}) hit transient overload/high demand in {method_name} "
            f"({parsed.detail}). Cooldown {cooldown_sec:.1f}s, attempting next key/failover."
        )
    else:
        logger.warning(
            f"Gemini key ({mask_credential(api_key)}) hit RPM/TPM limit in {method_name} "
            f"({parsed.detail}). Cooldown {cooldown_sec:.1f}s."
        )


async def execute_with_gemini_lease(
    *,
    provider_obj: Optional[Any],
    model: str,
    candidate_keys: list[str],
    tier: str,
    estimated_tokens: int,
    task_role: Optional[str],
    method_name: str,
    attempt_fn: Callable[[str, GeminiKeyLease], Awaitable[tuple[Any, int, int, int, int]]],
    rate_limiter_cls: Any = GeminiRateLimiter,
    preferred_key: Optional[str] = None,
    prefer_sticky_cache: bool = False,
    timeout_seconds: Optional[float] = None,
    empty_keys_status: int = 401,
    empty_keys_message: Optional[str] = None,
    allow_cooling_sole_key: bool = False,
    on_stream_timeout: Optional[Callable[[], Awaitable[Optional[Any]]]] = None,
    legacy_max_attempts: Optional[int] = None,
    payload_fingerprint: Optional[str] = None,
    payload_pacing_seconds: Optional[float] = None,
) -> tuple[Any, str]:
    """Execute a Gemini API call under an atomic per-model, per-key lease with automatic rotation."""
    limiter = rate_limiter_cls(None)
    is_legacy = (
        (not isinstance(limiter, _ORIGINAL_LIMITER_CLS))
        or (not hasattr(limiter, "acquire_lease"))
        or (
            type(limiter) is _ORIGINAL_LIMITER_CLS
            and getattr(GeminiRateLimiter, "try_acquire", None) is not _ORIGINAL_TRY_ACQUIRE
        )
    )

    if is_legacy:
        num_free = (
            len(getattr(provider_obj, "free_api_keys", None) or []) if provider_obj is not None else len(candidate_keys)
        )
        max_legacy_attempts = legacy_max_attempts if legacy_max_attempts is not None else min(max(num_free + 2, 2), 6)
        last_legacy_err: Optional[Exception] = None
        for _legacy_attempt in range(max_legacy_attempts):
            legacy_key = (
                provider_obj._get_api_key(sticky=prefer_sticky_cache)
                if provider_obj is not None
                else (candidate_keys[0] if candidate_keys else None)
            )
            if not legacy_key:
                raise APIStatusError(
                    status=empty_keys_status,
                    message=empty_keys_message or f"No Gemini API key available for {model}.",
                )
            if not await limiter.try_acquire(model, api_key=legacy_key):
                raise RateLimitError(f"Gemini {model} quota exhausted.", status=429)
            syn_lease = GeminiKeyLease(
                api_key=legacy_key,
                key_id=GeminiRateLimiter._resolve_key_id(legacy_key),
                canon_model=canonical_gemini_model_name(model),
                lease_id="legacy",
                reserved_tokens=estimated_tokens,
                acquired_at_mono=time.monotonic(),
                is_paid=(tier == "paid"),
                synthetic=True,
            )
            try:
                res, _inp, _outp, _cached, _think = await attempt_fn(legacy_key, syn_lease)
                return (res, legacy_key)
            except asyncio.CancelledError:
                raise
            except (StreamTimeoutError, StreamSafetyTimeoutError) as exc:
                last_legacy_err = exc
                if provider_obj is not None:
                    canon_m = getattr(provider_obj, "canonical_model", None) or canonical_gemini_model_name(model)
                    provider_obj._key_cooldowns[(canon_m, legacy_key)] = time.time() + 15.0
                    if canon_m:
                        provider_obj._cooling_models.setdefault(legacy_key, set()).add(canon_m)
                if on_stream_timeout is not None:
                    fb_res = await on_stream_timeout()
                    if fb_res is not None:
                        return (fb_res, legacy_key)
                if _legacy_attempt + 1 < max_legacy_attempts:
                    continue
                raise
            except Exception as exc:
                last_legacy_err = exc
                parsed_leg = classify_gemini_rpc_error(exc, model_name=model)
                if provider_obj is not None:
                    if is_forbidden_key_error(exc):
                        provider_obj._mark_key_forbidden(legacy_key, exc, method_name=method_name)
                        continue
                    if is_transient_error(exc):
                        provider_obj._handle_rate_limit_error(
                            legacy_key, exc, method_name=method_name, model_name=model
                        )
                        provider_obj._sticky_session_key = None
                        continue
                if parsed_leg.kind == GeminiErrorKind.CLIENT_ERROR:
                    if method_name == "run_tool_agent" or isinstance(exc, APIStatusError):
                        raise
                    raise APIStatusError(
                        status=int(getattr(exc, "status", None) or getattr(exc, "status_code", None) or 400),
                        message=parsed_leg.detail or str(exc),
                        body=str(getattr(exc, "body", "") or exc),
                    ) from exc
                if _legacy_attempt + 1 < max_legacy_attempts:
                    continue
                break
        assert last_legacy_err is not None
        if isinstance(last_legacy_err, (RateLimitError, APIStatusError)):
            raise last_legacy_err
        raise APIStatusError(
            status=int(
                getattr(last_legacy_err, "status", None) or getattr(last_legacy_err, "status_code", None) or 502
            ),
            message=(
                f"Gemini API request failed for {model}: {last_legacy_err}"
                if method_name == "run_tool_agent"
                else f"Gemini {method_name} failed for {model}: {last_legacy_err}"
            ),
            body=str(getattr(last_legacy_err, "body", "") or last_legacy_err),
        ) from last_legacy_err

    if not candidate_keys:
        raise APIStatusError(
            status=empty_keys_status,
            message=empty_keys_message or f"No Gemini API key available for {model}.",
        )

    max_attempts = min(max(len(candidate_keys), 1) + 2, 32)
    tried_keys: set[str] = set()
    last_err: Optional[Exception] = None
    consecutive_zero_usage_429 = 0
    consecutive_503 = 0
    min_zero_usage_cooldown: Optional[float] = None
    logged_first_err = False
    loop_deadline = (time.monotonic() + float(timeout_seconds)) if timeout_seconds is not None else None

    effective_lease_role = task_role or (method_name if method_name == "embedding" else None)
    for _attempt in range(max_attempts):
        eff_lease_timeout = (
            min(float(timeout_seconds), max(0.05, loop_deadline - time.monotonic()))
            if loop_deadline is not None and timeout_seconds is not None
            else timeout_seconds
        )
        acquire_kwargs: dict[str, Any] = {
            "estimated_tokens": estimated_tokens,
            "task_role": effective_lease_role,
            "exclude_keys": tried_keys or None,
            "preferred_key": preferred_key,
            "prefer_sticky_cache": prefer_sticky_cache,
            "tier": tier,
            "timeout_seconds": eff_lease_timeout,
            "allow_cooling_sole_key": allow_cooling_sole_key,
        }
        if payload_fingerprint is not None:
            acquire_kwargs["payload_fingerprint"] = payload_fingerprint
            if payload_pacing_seconds is not None:
                acquire_kwargs["payload_pacing_seconds"] = payload_pacing_seconds
        lease = await limiter.acquire_lease(
            model,
            candidate_keys,
            **acquire_kwargs,
        )
        try:
            res, inp, outp, cached, think = await attempt_fn(lease.api_key, lease)
            limiter.commit_lease(
                lease,
                actual_input_tokens=inp,
                output_tokens=outp,
                cached_tokens=cached,
                thinking_tokens=think,
            )
            if provider_obj is not None and prefer_sticky_cache:
                provider_obj._sticky_session_key = lease.api_key
            return (res, lease.api_key)
        except asyncio.CancelledError:
            limiter.release_aborted(lease)
            raise
        except Exception as exc:
            last_err = exc
            parsed = classify_gemini_rpc_error(exc, model_name=model)
            limiter.release_on_error(lease, exc, parsed, method_name=method_name)
            if provider_obj is not None:
                provider_obj._sticky_session_key = None

            if not logged_first_err and parsed.kind != GeminiErrorKind.CLIENT_ERROR:
                logged_first_err = True
                logger.warning(
                    "[GeminiProvider] '%s' %s error on key %s (kind=%s, quota_id=%s, metric=%s, limit=%s, retry_delay=%s): %s",
                    model,
                    method_name,
                    mask_credential(lease.api_key),
                    parsed.kind.value,
                    parsed.quota_id or "-",
                    parsed.quota_metric or "-",
                    parsed.quota_value if parsed.quota_value is not None else "-",
                    f"{parsed.retry_delay_seconds:.1f}s" if parsed.retry_delay_seconds is not None else "-",
                    (parsed.detail or str(exc))[:200],
                )

            if parsed.kind == GeminiErrorKind.CLIENT_ERROR:
                if isinstance(exc, APIStatusError):
                    raise
                raise APIStatusError(
                    status=int(getattr(exc, "status", None) or getattr(exc, "status_code", None) or 400),
                    body=str(getattr(exc, "body", "") or exc),
                ) from exc

            if parsed.kind == GeminiErrorKind.TPM_EXHAUSTED and estimated_tokens >= int(
                get_model_quota(model, tier=tier).tpm * 0.90
            ):
                raise GeminiQuotaExhaustedError(
                    f"Gemini {model} prompt ({estimated_tokens} tok) exceeded server TPM limit",
                    model=canonical_gemini_model_name(model),
                    all_keys_exhausted=True,
                    reason="prompt_exceeds_tpm",
                    body=str(getattr(exc, "body", "") or exc),
                ) from exc

            if parsed.kind == GeminiErrorKind.STREAM_TIMEOUT:
                if on_stream_timeout is not None:
                    fb_res = await on_stream_timeout()
                    if fb_res is not None:
                        return (fb_res, lease.api_key)
                raise

            if parsed.kind == GeminiErrorKind.QPS_BURST:
                eff_qps_delay = float(parsed.retry_delay_seconds or parsed.cooldown_seconds or 5.0)
                eff_qps_cd = min(max(eff_qps_delay, 2.0), 60.0)
                if _attempt == 0 and eff_qps_delay <= 5.0:
                    if loop_deadline is None or (loop_deadline - time.monotonic()) * 0.5 > eff_qps_cd:
                        continue
                raise GeminiQuotaExhaustedError(
                    f"Gemini {model} hit upstream QPS_BURST throttle (retry_delay={eff_qps_cd:.1f}s)",
                    model=canonical_gemini_model_name(model),
                    all_keys_exhausted=True,
                    earliest_ready_in=eff_qps_cd,
                    reason="qps_burst",
                    body=str(getattr(exc, "body", "") or parsed.detail or exc),
                    retry_after=eff_qps_cd,
                ) from exc

            if (
                parsed.kind in (GeminiErrorKind.RPM_EXHAUSTED, GeminiErrorKind.TPM_EXHAUSTED)
                and getattr(lease, "prior_rpm_count", 0) == 0
            ):
                consecutive_zero_usage_429 += 1
                is_bare = bool(getattr(parsed, "is_bare_capacity_429", False))
                cd_val = (12.0 + random.uniform(1.0, 4.0)) if is_bare else float(parsed.cooldown_seconds or 30.0)
                min_zero_usage_cooldown = (
                    cd_val if min_zero_usage_cooldown is None else min(min_zero_usage_cooldown, cd_val)
                )
                if consecutive_zero_usage_429 >= 3 and len(tried_keys) + 1 < len(candidate_keys):
                    logger.warning(
                        "[GeminiProvider] Aborting key rotation for '%s' after %d consecutive zero-usage %s errors "
                        "(upstream burst/capacity or shared-project throttle). Failing over immediately.",
                        model,
                        consecutive_zero_usage_429,
                        parsed.kind.value,
                    )
                    raise GeminiQuotaExhaustedError(
                        f"Gemini {model} hit {consecutive_zero_usage_429} consecutive zero-usage {parsed.kind.value} errors",
                        model=canonical_gemini_model_name(model),
                        all_keys_exhausted=True,
                        earliest_ready_in=min_zero_usage_cooldown,
                        reason="shared_project_or_burst_429",
                        body=str(getattr(exc, "body", "") or parsed.detail or exc),
                    ) from exc
                if getattr(parsed, "is_bare_capacity_429", False) and len(tried_keys) + 1 < len(candidate_keys):
                    backoff = 0.35 * consecutive_zero_usage_429 + random.uniform(0.05, 0.15)
                    if loop_deadline is not None:
                        backoff = min(backoff, max(0.0, (loop_deadline - time.monotonic()) - 1.0))
                    if backoff > 0.0:
                        await asyncio.sleep(backoff)
            else:
                consecutive_zero_usage_429 = 0

            if parsed.kind == GeminiErrorKind.SERVER_OVERLOAD:
                consecutive_503 += 1
                if consecutive_503 >= 5:
                    logger.warning(
                        "[GeminiProvider] Aborting '%s' after %d consecutive HTTP 503 overload errors; failing over.",
                        model,
                        consecutive_503,
                    )
                    if hasattr(limiter, "mark_model_overload"):
                        limiter.mark_model_overload(model, cooldown_seconds=15.0)
                    break
                if consecutive_503 >= 2:
                    backoff = min(0.5 * (2 ** (consecutive_503 - 2)), 3.0) + random.uniform(0.0, 0.3)
                    if loop_deadline is not None:
                        rem = loop_deadline - time.monotonic()
                        if rem <= 1.5:
                            break
                        backoff = min(backoff, rem - 1.5)
                    await asyncio.sleep(backoff)
                elif (
                    loop_deadline is not None
                    and timeout_seconds is not None
                    and float(timeout_seconds) >= 2.0
                    and (loop_deadline - time.monotonic()) <= 1.5
                ):
                    break
            else:
                consecutive_503 = 0

            if len(tried_keys) + 1 < len(candidate_keys):
                tried_keys.add(lease.api_key)
            elif parsed.kind != GeminiErrorKind.SERVER_OVERLOAD:
                break
        finally:
            limiter.release_aborted(lease)

    assert last_err is not None
    if consecutive_503 > 0 and hasattr(last_err, "__dict__"):
        setattr(last_err, "model_overloaded", True)
    raise last_err


def build_stream_config(settings: Optional[dict[str, Any]], thinking_level: Any) -> StreamConfig:
    """Create StreamConfig with longer idle grace periods for thinking models."""
    default_idle = 240.0 if thinking_level not in (None, "none", "off", "") else 120.0
    cfg = resolve_provider_stream_config(settings, "gemini", default_idle=default_idle)
    provider_cfg = settings.get("llm", {}).get("providers", {}).get("gemini", {}) if isinstance(settings, dict) else {}
    stream_cfg = provider_cfg.get("streaming", {}) if isinstance(provider_cfg, dict) else {}
    if thinking_level not in (None, "none", "off", "") and "idle_timeout_seconds" not in stream_cfg:
        return StreamConfig(
            idle_timeout=240.0,
            safety_timeout=cfg.safety_timeout,
            first_chunk_timeout=cfg.first_chunk_timeout,
        )
    return cfg


def set_thinking_budget_and_level(provider_obj: Any, budget: int) -> None:
    """Set thinking budget and resolve corresponding Gemini thinking level."""
    if budget == 0:
        provider_obj.thinking_budget = 0
        provider_obj.thinking_level = "none"
        provider_obj.resolved_thinking_level = "MINIMAL"
        return
    try:
        from monika.infrastructure.llm.adaptive_thinking import QuantizedThinkingAllocator

        quantized_budget = QuantizedThinkingAllocator.quantize(budget)
    except Exception:
        quantized_budget = 4096 if budget >= 4000 else 1024
    provider_obj.thinking_budget = quantized_budget
    from monika.infrastructure.providers.gemini_protocol import resolve_gemini_thinking_level

    model_id = str(getattr(provider_obj, "resolved_model", None) or getattr(provider_obj, "model", "") or "")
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
    provider_obj.resolved_thinking_level = resolve_gemini_thinking_level(model_id, provider_obj.thinking_level)


__all__ = [
    "GeminiErrorKind",
    "ParsedGeminiError",
    "build_stream_config",
    "classify_gemini_rpc_error",
    "execute_with_gemini_lease",
    "get_api_key",
    "handle_rate_limit_error",
    "is_forbidden_key_error",
    "is_key_cooling",
    "is_paid_key",
    "is_transient_error",
    "logger",
    "mark_key_forbidden",
    "parse_google_duration",
    "resolve_candidate_keys",
    "set_thinking_budget_and_level",
]
