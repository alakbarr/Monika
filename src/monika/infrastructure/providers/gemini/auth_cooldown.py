"""Gemini API key rotation, cooldown isolation, error classification, and stream configuration."""

from __future__ import annotations

import logging
import re
import time
from typing import Any, Optional

from monika.core.security.log_redactor import mask_credential
from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import (
    canonical_gemini_model_name,
    seconds_until_midnight_pt,
)
from monika.infrastructure.llm.rate_limiting.http_retry import RateLimitError, format_api_error_summary
from monika.infrastructure.llm.rate_limiting.streaming import StreamConfig

logger = logging.getLogger("TradingAgent.GeminiProvider")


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
    """Classify Gemini 429/5xx overload or RPD errors and record key/model cooldowns."""
    body = getattr(error, "body", "") or str(error)
    body_lower = body.lower()
    status = getattr(error, "status", None) or getattr(error, "status_code", None)
    canon = canonical_gemini_model_name(model_name)
    now = time.time()

    is_rpd = any(
        k in body_lower
        for k in (
            "requests per day",
            "per day",
            "rpd",
            "daily quota",
            "daily limit",
            "generatecontent requests per day",
            "exceeded your daily",
        )
    )
    if is_rpd:
        retry_after = getattr(error, "retry_after", None)
        m_retry_delay = re.search(r'"retrydelay":\s*"([\d\.]+)s"', body_lower)
        if m_retry_delay:
            try:
                cooldown_sec = float(m_retry_delay.group(1)) + 2.0
            except ValueError, TypeError:
                cooldown_sec = (seconds_until_midnight_pt() + 60.0) if canon else 86400.0
        elif retry_after is not None and retry_after > 0:
            cooldown_sec = float(retry_after) + 2.0
        elif canon:
            cooldown_sec = seconds_until_midnight_pt() + 60.0
        else:
            cooldown_sec = 86400.0

        until = now + cooldown_sec
        if canon:
            cls._key_cooldowns[(canon, api_key)] = until
            cls._key_cooldowns[api_key] = until
            cls._cooling_models.setdefault(api_key, set()).add(canon)
            cls.rotate_api_key()
            logger.error(
                f"Gemini key hit RPD quota for model '{canon}' in {method_name} ({mask_credential(api_key)}). "
                f"Model cooldown {cooldown_sec / 3600.0:.1f}h until reset."
            )
        else:
            cls._key_cooldowns[api_key] = until
            cls._key_cooldowns[("ALL", api_key)] = until
            cls.rotate_api_key()
            logger.error(
                f"Gemini key hit RPD quota in {method_name} ({mask_credential(api_key)}). "
                f"Cooldown {cooldown_sec / 3600.0:.1f}h."
            )
        return

    is_overload = status in (500, 502, 503, 504, 529) or any(
        k in body_lower
        for k in (
            "503",
            "502",
            "504",
            "529",
            "unavailable",
            "high demand",
            "spikes in demand",
            "overloaded",
            "service unavailable",
            "temporarily unavailable",
            "capacity",
        )
    )

    retry_after = getattr(error, "retry_after", None)
    m_retry_delay = re.search(r'"retrydelay":\s*"([\d\.]+)s"', body_lower)
    if m_retry_delay:
        try:
            cooldown_sec = float(m_retry_delay.group(1)) + 2.0
        except ValueError, TypeError:
            cooldown_sec = 65.0
    elif retry_after is not None and retry_after > 0:
        cooldown_sec = float(retry_after) + 2.0
    else:
        match = re.search(r"try again in ([\d\.]+)s", body_lower) or re.search(r"retry after (\d+)", body_lower)
        if match:
            try:
                cooldown_sec = float(match.group(1)) + 2.0
            except ValueError, TypeError:
                cooldown_sec = 30.0 if is_overload else 65.0
        elif is_overload:
            cooldown_sec = 30.0
        else:
            cooldown_sec = 65.0

    until = now + cooldown_sec
    if canon:
        cls._key_cooldowns[(canon, api_key)] = until
        cls._key_cooldowns[api_key] = until
        cls._cooling_models.setdefault(api_key, set()).add(canon)
    else:
        cls._key_cooldowns[api_key] = until
    cls.rotate_api_key()

    clean_detail = format_api_error_summary(status or (503 if is_overload else 429), body)
    if is_overload:
        logger.warning(
            f"Gemini key ({mask_credential(api_key)}) hit transient overload/high demand in {method_name} "
            f"({clean_detail}). Cooldown {cooldown_sec:.1f}s, attempting next key/failover."
        )
    else:
        logger.warning(
            f"Gemini key ({mask_credential(api_key)}) hit RPM/TPM limit in {method_name} "
            f"({clean_detail}). Cooldown {cooldown_sec:.1f}s."
        )


def build_stream_config(settings: Optional[dict[str, Any]], thinking_level: Any) -> StreamConfig:
    """Create StreamConfig with longer idle grace periods for thinking models."""
    provider_cfg = (settings or {}).get("llm", {}).get("providers", {}).get("gemini", {})
    stream_cfg = provider_cfg.get("streaming", {})
    default_idle = 240.0 if thinking_level not in (None, "none", "off", "") else 120.0
    return StreamConfig(
        idle_timeout=float(stream_cfg.get("idle_timeout_seconds", default_idle)),
        safety_timeout=float(stream_cfg.get("safety_timeout_seconds", 1200.0)),
        first_chunk_timeout=float(stream_cfg.get("first_chunk_timeout_seconds", 300.0)),
    )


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
    if quantized_budget >= 24000:
        provider_obj.resolved_thinking_level = "HIGH"
        provider_obj.thinking_level = "max"
    elif quantized_budget >= 13000:
        provider_obj.resolved_thinking_level = "HIGH"
        provider_obj.thinking_level = "xhigh"
    elif quantized_budget >= 7000:
        provider_obj.resolved_thinking_level = "HIGH"
        provider_obj.thinking_level = "high"
    elif quantized_budget >= 2500:
        provider_obj.resolved_thinking_level = "MEDIUM"
        provider_obj.thinking_level = "medium"
    else:
        provider_obj.resolved_thinking_level = "LOW"
        provider_obj.thinking_level = "low"


__all__ = [
    "build_stream_config",
    "get_api_key",
    "handle_rate_limit_error",
    "is_forbidden_key_error",
    "is_key_cooling",
    "is_paid_key",
    "is_transient_error",
    "logger",
    "mark_key_forbidden",
    "set_thinking_budget_and_level",
]
