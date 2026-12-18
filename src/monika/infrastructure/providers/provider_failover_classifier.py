"""
Structured Error Classification Pipeline.

Maps raw provider exceptions into actionable FailoverReasons.
Each reason carries:
  - should_failover: whether to try next model or recover in-place
  - should_compress: whether to compact context instead of failover
  - backoff_seconds: recommended wait before retry
  - max_retries: max same-model retries for this error class
"""

from __future__ import annotations

import logging
import re
from typing import Tuple

from monika.core.security.log_redactor import redact_sensitive_text
from monika.core.errors.taxonomy import FailoverReason

logger = logging.getLogger(__name__)

__all__ = [
    "FailoverReason",
    "classify_error",
    "extract_completion_ceiling",
]

# Pre-compiled patterns with word boundaries to avoid false positives on prices/IDs
_COMPLETION_CEILING_PATTERNS = re.compile(
    r"max_(?:completion_)?tokens.?is.?too.?large|"
    r"completion.?tokens.?exceed|"
    r"maximum.?completion.?tokens|"
    r"max_(?:completion_)?tokens.?cannot.?exceed|"
    r"cannot.?be.?greater.?than.*max_(?:completion_)?tokens|"
    r"max_(?:completion_)?tokens.*(?:must be |cannot be )?(?:less than or equal to|<=|greater than|exceeds|too large)|"
    r"(?:must be |cannot be )?(?:less than or equal to|<=).*max_(?:completion_)?tokens|"
    r"max_completion_tokens.?exceeded|"
    r"max_(?:completion_)?tokens\s*:\s*\d+\s*>\s*\d+",
    re.IGNORECASE,
)
_HARD_QUOTA_PATTERNS = re.compile(
    r"insufficient_quota|"
    r"exceeded.?your.?current.?quota|"
    r"quota.?exceeded|"
    r"credit.?balance.?is.?too.?low|"
    r"account.?has.?run.?out.?of.?credits|"
    r"monthly.?quota.?reached|"
    r"check.?your.?plan.?and.?billing",
    re.IGNORECASE,
)
_OVERFLOW_PATTERNS = re.compile(
    r"context.?length|maximum context|prompt.?is.?too.?long|"
    r"(?<!per\s)(?<!minute\s)\btoken.?limit\b(?!.*(?:per\s+minute|rate\s+limit|\bTPM\b))|"
    r"content.?too.?large|exceeds.?the.?model|exceeds.?the.?maximum.?number.?of.?tokens|"
    r"request.?too.?large|request entity too large|payload too large|"
    r"(?:\bhttp\b|\bstatus\b|\berror\b|[:=\s])\b413\b|max_tokens_exceeded",
    re.IGNORECASE,
)
_AUTH_PATTERNS = re.compile(
    r"\b401\b|unauthorized|invalid.?api.?key|invalid.?x-api-key|authentication|"
    r"api.?key.?(?:not.?set|missing|not.?configured|uninitialized)",
    re.IGNORECASE,
)
_BILLING_PATTERNS = re.compile(
    r"\b402\b|insufficient.?quota|billing|credit|payment.?required",
    re.IGNORECASE,
)
_UPSTREAM_RATE_PATTERNS = re.compile(
    r"upstream.?(?:\b429\b|rate.?limit|rate|quota|throttl)|"
    r"openrouter.?(?:provider.?rate|upstream.*(?:\b429\b|rate|limit|quota|throttl))",
    re.IGNORECASE,
)
_RATE_PATTERNS = re.compile(
    r"\b429\b|rate.?limit|too.?many.?requests|resource.?exhausted|"
    r"requests.?per.?minute|tokens.?per.?minute|\bRPM\b|\bTPM\b",
    re.IGNORECASE,
)
_MARGIN_PATTERNS = re.compile(r"margin.?call|insufficient.?margin|not.?enough.?money|no.?money", re.IGNORECASE)
_INVALID_REQ_PATTERNS = re.compile(
    r"\b400\b|bad.?request|invalid.?request|schema.?validation.?failed|missingsessionid",
    re.IGNORECASE,
)
_OPENCODE_MODEL_UNAVAILABLE_PATTERNS = re.compile(
    r"provider\.invalid-request.*model\s+is\s+unavailable",
    re.IGNORECASE,
)
_NOT_FOUND_PATTERNS = re.compile(
    r"\b404\b|model.?not.?found|does.?not.?exist|not_found_error|"
    r"unknown\s+model(?:\s+id)?|invalid\s+model(?:\s+id)?|unsupported\s+model(?:\s+id)?",
    re.IGNORECASE,
)
_OVERLOAD_PATTERNS = re.compile(
    r"overloaded|server_is_overloaded|\b503\b|\b529\b|service.?unavailable|capacity|"
    r"selected model is at capacity|model_at_capacity|high.?demand|spikes.?in.?demand|"
    r"temporarily.?unavailable|model.?unavailable|unavailable",
    re.IGNORECASE,
)
_FILTER_PATTERNS = re.compile(r"content.?filter|content.?policy|safety|blocked|harmful", re.IGNORECASE)
_TIMEOUT_PATTERNS = re.compile(r"timeout|timed.?out|deadline.?exceeded", re.IGNORECASE)
_CONN_PATTERNS = re.compile(r"connection.?(?:refused|reset|error|closed)|broken.?pipe|\beof\b", re.IGNORECASE)
_SERVER_PATTERNS = re.compile(
    r"\b500\b|\b502\b|\b504\b|internal.?server.?error|bad.?gateway|"
    r"acp\s+upstream\s+error|process\s+serving\s+this\s+session\s+exited|"
    r"worker\s+exited|stream\s+closed\s+unexpectedly",
    re.IGNORECASE,
)
_WAF_PATTERNS = re.compile(
    r"cloudflare|just\s+a\s+moment|access\s+denied|cf-ray|blocked\s+by\s+waf|"
    r"403\s+forbidden|\b403\b",
    re.IGNORECASE,
)
_ROLE_ALT_PATTERNS = re.compile(
    r"role\s+alternation|consecutive\s+(?:user|assistant)|messages\s+must\s+alternate",
    re.IGNORECASE,
)
_THINKING_PATTERNS = re.compile(r"thinking\s+signature|thought\s+signature|invalid\s+thought", re.IGNORECASE)
_ENTITLEMENT_PATTERNS = re.compile(
    r"not\s+entitled|does\s+not\s+have\s+access|permission[\s_]+denied|tier\s+required|"
    r"free\s+tier\s+is\s+not\s+available|model_entitlement|region.*(?:global|not\s+supported)|"
    r"training\s+opt.?in|workspace.*(?:403|restrict)",
    re.IGNORECASE,
)
_OPENCODE_ENTITLEMENT_PATTERNS = re.compile(
    r"freeusagelimiterror|provider\.free-limit|freetiererror|entitlementerror|"
    r"free\s+models\s+work\s+in\s+opencode|free\s+tier\s+can\s+only\s+be\s+used\s+from\s+within\s+opencode|"
    r"opencode\s+go\s+subscription\s+required|blocked\s+by\s+zdr_only",
    re.IGNORECASE,
)
_SUB_QUOTA_PATTERNS = re.compile(
    r"usage_limit_reached|weekly_limit_reached|five_hour_limit|seven_day_limit",
    re.IGNORECASE,
)
_IMAGE_LARGE_PATTERNS = re.compile(r"image\s+too\s+large|maximum\s+image\s+size|exceeds\s+image\s+limit", re.IGNORECASE)
_IMAGE_CORRUPT_PATTERNS = re.compile(
    r"cannot\s+decode\s+image|invalid\s+image\s+data|unsupported\s+image",
    re.IGNORECASE,
)


def extract_completion_ceiling(error: Exception | str) -> int | None:
    """
    Extract allowed completion token ceiling from provider error message.
    e.g. 'max_tokens is too large: 32000 > 8192' -> 8192
    'max_tokens must be less than or equal to 4096' -> 4096
    """
    msg = str(error)
    m = re.search(r"\d+\s*>\s*(\d+)", msg)
    if m:
        return int(m.group(1))
    m = re.search(
        r"(?:less than or equal to|cannot exceed|maximum allowed is|limit is|must be <=)\s*[`'\"]?(\d+)",
        msg,
        re.IGNORECASE,
    )
    if m:
        return int(m.group(1))
    return None


def _extract_http_status(error: Exception) -> int | None:
    for attr in ("status_code", "status", "code"):
        val = getattr(error, attr, None)
        if isinstance(val, int) and not isinstance(val, bool) and 100 <= val < 600:
            return val
    return None


def classify_error(error: Exception) -> Tuple[FailoverReason, str]:
    """
    Classify a provider exception into a structured FailoverReason.

    Returns:
        (reason, human_readable_detail)
    """
    msg = str(error)
    error_type = type(error).__name__
    status_code = _extract_http_status(error)
    raw_body = getattr(error, "body", "") or ""
    body = raw_body if isinstance(raw_body, str) else str(raw_body)
    full_text = f"{msg} {body}" if (body and body not in msg) else msg

    if getattr(error, "all_keys_exhausted", False):
        ex_reason = getattr(error, "exhaustion_reason", "")
        if ex_reason == "server_overload":
            return FailoverReason.MODEL_OVERLOADED, "Gemini model in transient 503 overload shield"
        if ex_reason == "qps_burst":
            return FailoverReason.RATE_LIMIT_MODEL, "Gemini model in upstream QPS burst cooldown"
        return FailoverReason.RATE_LIMIT_MODEL, "Gemini multi-key pool exhausted for model"

    # 0. Completion ceiling limit (must check before overflow / 400)
    if _COMPLETION_CEILING_PATTERNS.search(msg):
        return FailoverReason.COMPLETION_CEILING_EXCEEDED, "Completion token limit exceeded model maximum"

    # 0b. OpenCode v2 entitlement / free-tier gate / ZDR blocks (must precede delay-hint & generic 429)
    if _OPENCODE_ENTITLEMENT_PATTERNS.search(full_text):
        return FailoverReason.MODEL_ENTITLEMENT, "OpenCode model entitlement, free-tier, or ZDR policy restriction"

    # 0c. Local Antigravity ACP bridge contention (must precede generic model/retry_after regex)
    if "antigravity_bridge_busy" in full_text.lower():
        return FailoverReason.TRANSIENT_RATE_LIMIT, "Antigravity local bridge busy serving another turn"

    # 1. Explicit TPM/RPM or 429 rate-limit signals checked BEFORE token_limit overflow regex
    has_delay_hint = bool(
        re.search(r'"retrydelay":\s*"[\d\.]+s"', full_text, re.IGNORECASE)
        or re.search(r"try again in [\d\.]+s", full_text, re.IGNORECASE)
        or re.search(r"retry.?after", full_text, re.IGNORECASE)
        or re.search(r"requests.?per.?minute|tokens.?per.?minute|\bRPM\b|\bTPM\b", full_text, re.IGNORECASE)
        or re.search(r"generaterequestsperminute|per_minute", full_text, re.IGNORECASE)
        or getattr(error, "retry_after", None)
    )
    if has_delay_hint:
        if re.search(r"retry.?after|model|provider", full_text, re.IGNORECASE) and not re.search(
            r"requests.?per.?minute|tokens.?per.?minute|\bRPM\b|\bTPM\b|retrydelay", full_text, re.IGNORECASE
        ):
            return FailoverReason.RATE_LIMIT_MODEL, "Model-level rate limit"
        return FailoverReason.TRANSIENT_RATE_LIMIT, "Transient rate limit (RPM/TPM with delay hint)"

    # 2. HTTP 413 / Context overflow (before generic 4xx)
    if status_code == 413 or _OVERFLOW_PATTERNS.search(msg):
        return FailoverReason.CONTEXT_OVERFLOW, "Context window exceeded"

    # 3. Broker margin call
    if _MARGIN_PATTERNS.search(msg):
        return FailoverReason.BROKER_MARGIN_CALL, "Broker margin call or insufficient margin"

    # 3b. Upstream account verification challenge (check BEFORE generic _AUTH_PATTERNS)
    full_lower = full_text.lower()
    if (
        "validation_required" in full_lower
        or "verification required" in full_lower
        or "account verification" in full_lower
    ):
        return FailoverReason.AUTH_PERMANENT, "Account verification required (403 VALIDATION_REQUIRED)"

    # 4. Auth (status 401 or pattern)
    if status_code == 401 or _AUTH_PATTERNS.search(msg):
        if re.search(r"expired|refresh|rotate", msg, re.IGNORECASE):
            return FailoverReason.AUTH_TRANSIENT, "Auth token expired — refreshable"
        return FailoverReason.AUTH_PERMANENT, "API key permanently invalid"

    # 5. Subscription / Hard Quota / Billing
    is_gemini_rate_limit = status_code == 429 or any(
        tok in full_lower
        for tok in (
            "resource_exhausted",
            "generativelanguage.googleapis.com",
            "generaterequestsperday",
            "generaterequestsperminute",
            "generatecontentinputtokens",
        )
    )
    if _SUB_QUOTA_PATTERNS.search(full_text):
        if re.search(r"resets_at|resets_in_seconds|retry.?after", full_text, re.IGNORECASE) or getattr(
            error, "retry_after", None
        ):
            return FailoverReason.RATE_LIMIT_MODEL, "Subscription usage limit reached with reset window"
        return FailoverReason.BILLING_EXHAUSTED, "Subscription quota exhausted"
    if not is_gemini_rate_limit and _HARD_QUOTA_PATTERNS.search(msg):
        return FailoverReason.HARD_QUOTA_EXHAUSTED, "Hard quota / credits depleted for provider"
    if status_code == 402 or (not is_gemini_rate_limit and _BILLING_PATTERNS.search(msg)):
        return FailoverReason.BILLING_EXHAUSTED, "Credits/quota depleted"

    # 6. Rate limits (status 429 or pattern)
    if _UPSTREAM_RATE_PATTERNS.search(msg):
        return FailoverReason.UPSTREAM_RATE_LIMIT, "Upstream provider rate limit"
    if status_code == 429 or _RATE_PATTERNS.search(msg):
        if re.search(
            r"retry.?after|model|provider|per.?day|daily|rpd|generaterequestsperday", full_text, re.IGNORECASE
        ):
            return FailoverReason.RATE_LIMIT_MODEL, "Model-level rate limit"
        return FailoverReason.RATE_LIMIT_API, "API gateway rate limit"

    # 7. Entitlement / 403 WAF
    if _ENTITLEMENT_PATTERNS.search(full_text):
        return FailoverReason.MODEL_ENTITLEMENT, "Account lacks access, region, or opt-in entitlement for model"
    if status_code == 403 or _WAF_PATTERNS.search(msg):
        return FailoverReason.UPSTREAM_BLOCKED, "Upstream WAF / Cloudflare block (403)"

    # 8. Specific payload issues before generic 400
    if _IMAGE_LARGE_PATTERNS.search(msg):
        return FailoverReason.IMAGE_TOO_LARGE, "Attached chart image exceeds model size limits"
    if _IMAGE_CORRUPT_PATTERNS.search(msg):
        return FailoverReason.IMAGE_CORRUPT, "Attached chart image corrupt or undecodable"
    if _ROLE_ALT_PATTERNS.search(msg):
        return FailoverReason.ROLE_ALTERNATION, "Provider rejected turn due to consecutive same-role messages"
    if _THINKING_PATTERNS.search(msg):
        return FailoverReason.THINKING_SIGNATURE, "Provider failed reasoning/thinking signature validation"

    # 8b. OpenCode upstream model unavailable inside provider.invalid-request (precedes generic 400)
    if _OPENCODE_MODEL_UNAVAILABLE_PATTERNS.search(full_text):
        return FailoverReason.MODEL_NOT_FOUND, f"OpenCode upstream model unavailable: {error_type}"

    # 9. Invalid request / Schema failure (status 400 or 422)
    if status_code in (400, 422) or _INVALID_REQ_PATTERNS.search(msg):
        return FailoverReason.INVALID_REQUEST, f"Invalid request / schema validation failed: {error_type}"

    # 10. Model not found (status 404)
    if status_code == 404 or _NOT_FOUND_PATTERNS.search(msg):
        return FailoverReason.MODEL_NOT_FOUND, f"Model not found: {error_type}"

    # 11. Overloaded (status 503/529)
    if status_code in (503, 529) or _OVERLOAD_PATTERNS.search(msg):
        return FailoverReason.MODEL_OVERLOADED, "Model overloaded — short backoff"

    # 12. Content filtered
    if _FILTER_PATTERNS.search(msg):
        return FailoverReason.CONTENT_FILTERED, "Content safety filter triggered"

    # 13. Timeout
    if _TIMEOUT_PATTERNS.search(msg) or "TimeoutError" in error_type:
        return FailoverReason.NETWORK_TIMEOUT, "Request timed out"

    # 14. Connection
    if _CONN_PATTERNS.search(msg) or "ConnectionError" in error_type:
        return FailoverReason.NETWORK_CONNECTION, "Network connection failed"

    # 15. Server error (status 500/502/504)
    if status_code in (500, 502, 504) or _SERVER_PATTERNS.search(msg):
        return FailoverReason.SERVER_ERROR, "Provider server error"

    safe_msg = redact_sensitive_text(msg)[:120]
    if status_code is None and isinstance(error, (TypeError, AttributeError, NameError)):
        return FailoverReason.INTERNAL_CLIENT_ERROR, f"Internal client/adapter bug ({error_type}): {safe_msg}"

    return FailoverReason.UNKNOWN, f"Unclassified {error_type}: {safe_msg}"
