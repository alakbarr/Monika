# ==============================================================================
# Package: monika.core.llm
# File: upstream_banner_guard.py
# ==============================================================================

"""
Centralized upstream system-banner and WAF HTML interstitial guard.

Detects short upstream gateway/CLI system messages (such as Google Antigravity's
``⚠ Verification Required``, ``Individual quota reached``, ``Authentication required``,
capacity banners, and Cloudflare/502/503 HTML interstitials) that leak over HTTP 200
so neither ACP bridge nor provider clients treat them as valid JSON or trading prose.
"""

from __future__ import annotations

import json
import re
from typing import Any, Optional

_LEADING_WARN_RE = re.compile(r"^(?:\u26a0\ufe0f?\s*)+")
_MARKDOWN_DECOR_RE = re.compile(r"^[\*_`#\s]+|[\*_`#\s]+$")
_INLINE_MARKDOWN_RE = re.compile(r"(?:\*+|`+|#+|(?<!\w)_+|_+(?!\w))")
_RESET_IN_RE = re.compile(r"resets\s+in\s+(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?", re.IGNORECASE)

_VERIFICATION_HEAD_RE = re.compile(
    r"^(?:error:\s*)?(?:account\s+)?(?:verification|validation)[\s_]+required(?:\s*[:.!—–-]|$)",
    re.IGNORECASE,
)
_VERIFICATION_STANDALONE_RE = re.compile(
    r"^(?:please\s+)?(?:verify\s+your\s+account|complete\s+(?:account\s+|human\s+)?verification)\b",
    re.IGNORECASE,
)
_AUTH_HEAD_RE = re.compile(
    r"^(?:error:\s*)?(?:authentication\s+required|not\s+logged\s+in|"
    r"(?:please\s+)?sign\s+in\s+(?:to\s+continue|required)|"
    r"login\s+required|session\s+expired|re-?authenticate(?:\s+your\s+account)?)(?:\s*[:.!—–-]|$)",
    re.IGNORECASE,
)
_QUOTA_HEAD_RE = re.compile(
    r"^(?:error:\s*)?(?:individual\s+quota\s+reached(?:\s*$|\s*[.!:]|\s+for\b|\s*[\n\r])|"
    r"you\s+have\s+reached\s+your\s+(?:individual|daily|weekly|hourly|usage|model|message)\s+(?:quota|limit)\b|"
    r"model\s+quota\s+(?:reached|exhausted|exceeded)\b)",
    re.IGNORECASE,
)
_QUOTA_BODY_CONFIRM_RE = re.compile(
    r"(?:upgrade\s+your\s+subscription|resets?\s+in\s+\d|try\s+again\s+(?:in|after)\s+\d|"
    r"individual\s+quota\s+reached\s*(?:$|[.!:]|for\s+(?:gemini|claude|gpt|model)))",
    re.IGNORECASE,
)
_CAPACITY_HEAD_RE = re.compile(
    r"^(?:error:\s*)?(?:selected\s+model\s+is\s+at\s+capacity|"
    r"model\s+is\s+currently\s+(?:at\s+capacity|unavailable|overloaded)(?:\s*[.!]\s*(?:please\s+)?try\s+again\s+later)?\s*[.!]?$)",
    re.IGNORECASE,
)
_HTML_INTERSTITIAL_RE = re.compile(
    r"^\s*(?:<!doctype\s+html\b|<html\b).*(?:just\s+a\s+moment|cloudflare|cf-ray|"
    r"access\s+denied|attention\s+required|403\s+forbidden|502\s+bad\s+gateway|"
    r"503\s+service\s+(?:temporarily\s+)?unavailable|504\s+gateway\s+time)",
    re.IGNORECASE | re.DOTALL,
)


class UpstreamBannerError(RuntimeError):
    """Typed error raised when an HTTP 200 LLM body is actually an upstream system or WAF banner."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int,
        retry_after: Optional[int] = None,
        banner_kind: str = "upstream_banner",
        body: str = "",
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after
        self.banner_kind = banner_kind
        self.body = body


def parse_reset_seconds(text: str, default_sec: int = 120) -> int:
    """Parse ``resets in <H>h<M>m<S>s`` strings into bounded seconds [30, 1800]."""
    match = _RESET_IN_RE.search(text or "")
    if not match:
        return default_sec
    hours = int(match.group(1) or 0)
    minutes = int(match.group(2) or 0)
    seconds = int(match.group(3) or 0)
    total = hours * 3600 + minutes * 60 + seconds
    return max(30, min(total, 1800))


def _strip_banner_header_line(text: str) -> tuple[bool, str, str]:
    """Return ``(has_warning_emoji, clean_first_line, body_without_leading_warn)``."""
    stripped = (text or "").strip()
    has_warn = bool(_LEADING_WARN_RE.match(stripped))
    no_warn = _LEADING_WARN_RE.sub("", stripped, count=1).strip()
    first_line_raw = no_warn.splitlines()[0].strip() if no_warn else ""
    first_line = _INLINE_MARKDOWN_RE.sub("", first_line_raw).strip()
    return has_warn, first_line, no_warn


def _is_structured_payload(stripped: str) -> bool:
    if stripped.startswith(("{", "[")) and stripped.endswith(("}", "]")):
        try:
            json.loads(stripped)
            return True
        except ValueError:
            return False
    return "```tool_call" in stripped


def classify_acp_system_banner(
    text: str,
    usage: Optional[dict[str, Any]] = None,
) -> Optional[tuple[int, str, Optional[int], bool, bool]]:
    """
    Strictly anchored system-banner classifier for `agy acp` and OpenAI-compatible proxies.

    Returns ``(http_status, message, retry_after, mark_unauth, trip_auth_halt)`` or ``None``.
    """
    stripped = (text or "").strip()
    if not stripped or len(stripped) > 1200 or _is_structured_payload(stripped):
        return None

    has_warn, first_line, no_warn = _strip_banner_header_line(stripped)
    if not first_line:
        return None

    if _VERIFICATION_HEAD_RE.match(first_line) or (
        (has_warn or len(no_warn) <= 220) and _VERIFICATION_STANDALONE_RE.match(first_line)
    ):
        return (
            403,
            "403 unauthorized: Antigravity account VALIDATION_REQUIRED — complete verification in Antigravity CLI/browser",
            None,
            True,
            True,
        )

    if _AUTH_HEAD_RE.match(first_line) and (has_warn or len(no_warn) <= 200):
        return (
            401,
            "401 unauthorized: Antigravity CLI session unauthenticated",
            None,
            True,
            False,
        )

    if (_QUOTA_HEAD_RE.match(first_line) and (has_warn or _QUOTA_BODY_CONFIRM_RE.search(no_warn))) or (
        has_warn and _QUOTA_BODY_CONFIRM_RE.search(no_warn)
    ):
        return (
            429,
            "429 rate limit: Antigravity upstream model cooldown active",
            parse_reset_seconds(stripped, default_sec=180),
            False,
            False,
        )

    if _CAPACITY_HEAD_RE.match(first_line) and (has_warn or len(no_warn) <= 180):
        return (
            503,
            "503 unavailable: Antigravity upstream model at capacity",
            30,
            False,
            False,
        )

    return None


def detect_client_upstream_banner(
    text: str,
    *,
    provider_name: str = "",
) -> Optional[UpstreamBannerError]:
    """Client-side defense-in-depth detector for HTTP 200 upstream banners and HTML WAF pages."""
    stripped = (text or "").strip()
    if not stripped:
        return None

    if _HTML_INTERSTITIAL_RE.search(stripped):
        low = stripped.lower()
        if any(tok in low for tok in ("502 bad gateway", "503 service", "504 gateway")):
            code = 502 if "502" in low else (503 if "503" in low else 504)
            return UpstreamBannerError(
                f"{code} upstream HTML error page received with HTTP 200",
                status_code=code,
                banner_kind="html_gateway_error",
                body=stripped[:300],
            )
        return UpstreamBannerError(
            "403 upstream WAF/Cloudflare HTML interstitial received with HTTP 200",
            status_code=403,
            banner_kind="html_waf_interstitial",
            body=stripped[:300],
        )

    banner = classify_acp_system_banner(stripped)
    if banner is not None:
        http_status, msg, retry_after, _, _ = banner
        return UpstreamBannerError(
            msg,
            status_code=http_status,
            retry_after=retry_after,
            banner_kind=f"system_banner:{provider_name or 'unknown'}",
            body=stripped[:300],
        )
    return None


def is_potential_banner_prefix(combined_content: str) -> bool:
    """Return True while streamed prefix chunks could still resolve into an upstream system banner."""
    trimmed = (combined_content or "").lstrip()
    if not trimmed or trimmed.startswith("\u26a0"):
        return True
    clean = _MARKDOWN_DECOR_RE.sub("", trimmed).lower()
    if not clean:
        return True
    if len(clean) < 64:
        prefixes = (
            "verification required",
            "account verification required",
            "validation_required",
            "validation required",
            "verify your account",
            "please verify your account",
            "complete verification",
            "complete account verification",
            "individual quota reached",
            "you have reached your",
            "model quota",
            "authentication required",
            "not logged in",
            "sign in",
            "please sign in",
            "login required",
            "session expired",
            "selected model is at capacity",
            "model is currently",
            "error: verification",
            "error: authentication",
            "<!doctype html",
            "<html",
        )
        for prefix in prefixes:
            if prefix.startswith(clean) or clean.startswith(prefix):
                return True
    return False


__all__ = [
    "UpstreamBannerError",
    "classify_acp_system_banner",
    "detect_client_upstream_banner",
    "is_potential_banner_prefix",
    "parse_reset_seconds",
]
