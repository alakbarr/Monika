"""Structured Google Gemini RPC / HTTP / stream error classification."""

from __future__ import annotations

import json
import random
import re
from dataclasses import dataclass
from enum import Enum
from typing import Any, Optional

import aiohttp

from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import seconds_until_midnight_pt
from monika.infrastructure.llm.rate_limiting.http_retry import RateLimitError, format_api_error_summary
from monika.infrastructure.llm.rate_limiting.streaming import StreamSafetyTimeoutError, StreamTimeoutError

_DURATION_RE = re.compile(r"^(?:(\d+(?:\.\d+)?)m)?(?:(\d+(?:\.\d+)?)s)?$")


class GeminiErrorKind(str, Enum):
    KEY_FORBIDDEN = "key_forbidden"
    KEY_INVALID = "key_invalid"
    CLIENT_ERROR = "client_error"
    STREAM_TIMEOUT = "stream_timeout"
    NETWORK_ERROR = "network_error"
    TIER_LIMIT_ZERO = "tier_limit_zero"
    RPD_EXHAUSTED = "rpd_exhausted"
    TPM_EXHAUSTED = "tpm_exhausted"
    RPM_EXHAUSTED = "rpm_exhausted"
    QPS_BURST = "qps_burst"
    SERVER_OVERLOAD = "server_overload"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class ParsedGeminiError:
    kind: GeminiErrorKind
    cooldown_seconds: float
    retry_delay_seconds: Optional[float] = None
    quota_id: Optional[str] = None
    quota_metric: Optional[str] = None
    quota_value: Optional[int] = None
    is_rpd: bool = False
    is_key_permanent: bool = False
    should_rotate_key: bool = True
    should_rollback_usage: bool = True
    is_bare_capacity_429: bool = False
    detail: str = ""


def parse_google_duration(raw: str) -> Optional[float]:
    """Parse Google RPC duration strings like '42s', '42.5s', '1m30s', '2m'."""
    if not raw or not isinstance(raw, str):
        return None
    s = raw.strip().lower()
    if not s:
        return None
    m = _DURATION_RE.match(s)
    if not m or (m.group(1) is None and m.group(2) is None):
        return None
    mins = float(m.group(1)) if m.group(1) is not None else 0.0
    secs = float(m.group(2)) if m.group(2) is not None else 0.0
    return mins * 60.0 + secs


def _extract_rpc_details(body: str) -> tuple[list[dict[str, Any]], Optional[float], Optional[str]]:
    """Extract QuotaFailure violations, RetryInfo delay, and ErrorInfo reason from JSON body."""
    violations: list[dict[str, Any]] = []
    retry_info_sec: Optional[float] = None
    error_info_reason: Optional[str] = None

    if not body:
        return (violations, retry_info_sec, error_info_reason)

    parsed_obj: Any = None
    stripped = body.strip()
    if stripped.startswith("{") or stripped.startswith("["):
        try:
            parsed_obj = json.loads(stripped)
        except Exception:
            parsed_obj = None
    if parsed_obj is None:
        brace_idx = body.find("{")
        if brace_idx >= 0:
            try:
                parsed_obj = json.loads(body[brace_idx:])
            except Exception:
                parsed_obj = None

    if isinstance(parsed_obj, list) and parsed_obj:
        parsed_obj = parsed_obj[0]
    if not isinstance(parsed_obj, dict):
        return (violations, retry_info_sec, error_info_reason)

    err_obj = parsed_obj.get("error", parsed_obj)
    if not isinstance(err_obj, dict):
        return (violations, retry_info_sec, error_info_reason)

    details = err_obj.get("details")
    if not isinstance(details, list):
        return (violations, retry_info_sec, error_info_reason)

    for det in details:
        if not isinstance(det, dict):
            continue
        type_str = str(det.get("@type") or "")
        if "QuotaFailure" in type_str or isinstance(det.get("violations"), list):
            for v in det.get("violations") or []:
                if isinstance(v, dict):
                    qval: Optional[int] = None
                    raw_val = v.get("quotaValue")
                    if raw_val is not None:
                        try:
                            qval = int(str(raw_val))
                        except ValueError, TypeError:
                            qval = None
                    violations.append(
                        {
                            "quota_id": str(v.get("quotaId") or ""),
                            "quota_metric": str(v.get("quotaMetric") or ""),
                            "quota_value": qval,
                        }
                    )
        if "RetryInfo" in type_str or "retryDelay" in det:
            rd = parse_google_duration(str(det.get("retryDelay") or ""))
            if rd is not None:
                retry_info_sec = rd
        if "ErrorInfo" in type_str or "reason" in det:
            rsn = det.get("reason")
            if isinstance(rsn, str) and rsn.strip():
                error_info_reason = rsn.strip()

    return (violations, retry_info_sec, error_info_reason)


def classify_gemini_rpc_error(error: Any, *, model_name: str = "") -> ParsedGeminiError:
    """Classify Gemini HTTP/RPC/stream error with strict precedence and accurate cooldowns."""
    status = getattr(error, "status", None) or getattr(error, "status_code", None)
    body = str(getattr(error, "body", "") or error)
    body_l = body.lower()

    violations, retry_info_sec, error_info_reason = _extract_rpc_details(body)
    err_retry_after = getattr(error, "retry_after", None)
    text_delay: Optional[float] = None
    m_try = re.search(r"try again in ([\d\.]+)\s*s", body_l) or re.search(r"retry after (\d+)", body_l)
    if m_try:
        try:
            text_delay = float(m_try.group(1))
        except ValueError, TypeError:
            text_delay = None

    raw_delay = (
        retry_info_sec
        if retry_info_sec is not None
        else (err_retry_after if err_retry_after is not None else text_delay)
    )
    retry_delay: Optional[float] = None
    if raw_delay is not None:
        try:
            retry_delay = max(1.0, float(raw_delay))
        except ValueError, TypeError:
            retry_delay = None

    clean_detail = format_api_error_summary(int(status) if isinstance(status, int) else 0, body)

    if (
        status == 403
        or error_info_reason == "PERMISSION_DENIED"
        or "permission_denied" in body_l
        or "permission denied" in body_l
        or "insufficient authentication scopes" in body_l
    ):
        return ParsedGeminiError(
            kind=GeminiErrorKind.KEY_FORBIDDEN,
            cooldown_seconds=86400.0,
            retry_delay_seconds=retry_delay,
            is_key_permanent=True,
            should_rotate_key=True,
            should_rollback_usage=True,
            detail=clean_detail,
        )

    if (
        status == 401
        or error_info_reason == "API_KEY_INVALID"
        or "api key not valid" in body_l
        or "api_key_invalid" in body_l
    ):
        return ParsedGeminiError(
            kind=GeminiErrorKind.KEY_INVALID,
            cooldown_seconds=86400.0,
            retry_delay_seconds=retry_delay,
            is_key_permanent=True,
            should_rotate_key=True,
            should_rollback_usage=True,
            detail=clean_detail,
        )

    if status in (400, 404, 422) or "invalid_argument" in body_l or "thought_signature" in body_l:
        return ParsedGeminiError(
            kind=GeminiErrorKind.CLIENT_ERROR,
            cooldown_seconds=0.0,
            retry_delay_seconds=retry_delay,
            should_rotate_key=False,
            should_rollback_usage=True,
            detail=clean_detail,
        )

    if isinstance(error, (StreamTimeoutError, StreamSafetyTimeoutError)):
        chunks = int(getattr(error, "chunks_received", 0) or 0)
        return ParsedGeminiError(
            kind=GeminiErrorKind.STREAM_TIMEOUT,
            cooldown_seconds=15.0,
            retry_delay_seconds=retry_delay,
            should_rotate_key=True,
            should_rollback_usage=(chunks == 0),
            detail=clean_detail,
        )

    if isinstance(error, (aiohttp.ClientError, ConnectionError, TimeoutError)):
        return ParsedGeminiError(
            kind=GeminiErrorKind.NETWORK_ERROR,
            cooldown_seconds=10.0,
            retry_delay_seconds=retry_delay,
            should_rotate_key=True,
            should_rollback_usage=True,
            detail=clean_detail,
        )

    if status in (429, None) and (
        status == 429
        or isinstance(error, RateLimitError)
        or "resource_exhausted" in body_l
        or "rate limit" in body_l
        or bool(violations)
    ):
        zero_v = next((v for v in violations if v["quota_value"] == 0), None)
        if zero_v or re.search(r"limit:\s*0\b", body_l) or "free tier is not available" in body_l:
            return ParsedGeminiError(
                kind=GeminiErrorKind.TIER_LIMIT_ZERO,
                cooldown_seconds=seconds_until_midnight_pt() + random.uniform(30.0, 90.0),
                retry_delay_seconds=retry_delay,
                quota_id=zero_v["quota_id"] if zero_v else None,
                quota_metric=zero_v["quota_metric"] if zero_v else None,
                quota_value=0,
                is_rpd=True,
                should_rotate_key=True,
                should_rollback_usage=True,
                detail=clean_detail,
            )

        rpd_v = next(
            (
                v
                for v in violations
                if "perday" in v["quota_id"].lower()
                or "daily" in v["quota_id"].lower()
                or "perday" in v["quota_metric"].lower()
                or "daily" in v["quota_metric"].lower()
            ),
            None,
        )
        rpd_text = any(
            k in body_l
            for k in (
                "requests per day",
                "per day",
                "daily quota",
                "daily limit",
                "exceeded your daily",
                "generaterequestsperday",
            )
        ) or bool(re.search(r"\brpd\b", body_l))
        if rpd_v or rpd_text:
            return ParsedGeminiError(
                kind=GeminiErrorKind.RPD_EXHAUSTED,
                cooldown_seconds=seconds_until_midnight_pt() + random.uniform(30.0, 90.0),
                retry_delay_seconds=retry_delay,
                quota_id=rpd_v["quota_id"] if rpd_v else None,
                quota_metric=rpd_v["quota_metric"] if rpd_v else None,
                quota_value=rpd_v["quota_value"] if rpd_v else None,
                is_rpd=True,
                should_rotate_key=True,
                should_rollback_usage=True,
                detail=clean_detail,
            )

        tpm_v = next(
            (
                v
                for v in violations
                if "tokensperminute" in v["quota_id"].lower()
                or "inputtokens" in v["quota_id"].lower()
                or "tokensperminute" in v["quota_metric"].lower()
                or "inputtokens" in v["quota_metric"].lower()
            ),
            None,
        )
        tpm_text = "tokens per minute" in body_l or bool(re.search(r"\btpm\b", body_l))
        if tpm_v or tpm_text:
            return ParsedGeminiError(
                kind=GeminiErrorKind.TPM_EXHAUSTED,
                cooldown_seconds=max(retry_delay or 62.0, 15.0) + random.uniform(1.0, 3.0),
                retry_delay_seconds=retry_delay,
                quota_id=tpm_v["quota_id"] if tpm_v else None,
                quota_metric=tpm_v["quota_metric"] if tpm_v else None,
                quota_value=tpm_v["quota_value"] if tpm_v else None,
                should_rotate_key=True,
                should_rollback_usage=True,
                detail=clean_detail,
            )

        if (
            "identical or near-identical" in body_l
            or "near-identical request payloads" in body_l
            or "query-per-second (qps) limit" in body_l
        ):
            burst_cd = min(max(retry_delay or 5.0, 2.0), 60.0)
            return ParsedGeminiError(
                kind=GeminiErrorKind.QPS_BURST,
                cooldown_seconds=burst_cd,
                retry_delay_seconds=retry_delay,
                should_rotate_key=False,
                should_rollback_usage=True,
                detail=clean_detail,
            )

        rpm_v = violations[0] if violations else None
        has_explicit_rpm_hint = any(
            hint in body_l
            for hint in (
                "per minute",
                "requests per minute",
                "generaterequestsperminute",
                "quotaid",
                "quotametric",
            )
        ) or bool(re.search(r"\brpm\b", body_l))
        is_bare_capacity_429 = (
            not violations
            and retry_delay is None
            and not has_explicit_rpm_hint
            and ("resource has been exhausted" in body_l or "resource_exhausted" in body_l)
        )
        return ParsedGeminiError(
            kind=GeminiErrorKind.RPM_EXHAUSTED,
            cooldown_seconds=max(retry_delay or 62.0, 1.0) + random.uniform(1.0, 3.0),
            retry_delay_seconds=retry_delay,
            quota_id=rpm_v["quota_id"] if rpm_v else None,
            quota_metric=rpm_v["quota_metric"] if rpm_v else None,
            quota_value=rpm_v["quota_value"] if rpm_v else None,
            should_rotate_key=True,
            should_rollback_usage=True,
            is_bare_capacity_429=is_bare_capacity_429,
            detail=clean_detail,
        )

    if status in (500, 502, 503, 504, 529) or any(
        k in body_l
        for k in (
            "503",
            "502",
            "504",
            "529",
            "unavailable",
            "high demand",
            "spikes in demand",
            "overloaded",
            "capacity",
        )
    ):
        cd = min(max(retry_delay or 28.0, 5.0), 30.0) + random.uniform(0.5, 2.5)
        return ParsedGeminiError(
            kind=GeminiErrorKind.SERVER_OVERLOAD,
            cooldown_seconds=cd,
            retry_delay_seconds=retry_delay,
            should_rotate_key=True,
            should_rollback_usage=True,
            detail=clean_detail,
        )

    return ParsedGeminiError(
        kind=GeminiErrorKind.UNKNOWN,
        cooldown_seconds=0.0,
        retry_delay_seconds=retry_delay,
        should_rotate_key=True,
        should_rollback_usage=True,
        detail=clean_detail,
    )


__all__ = [
    "GeminiErrorKind",
    "ParsedGeminiError",
    "classify_gemini_rpc_error",
    "parse_google_duration",
]
