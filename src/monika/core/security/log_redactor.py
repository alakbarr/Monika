# ==============================================================================
# Package: monika.core.security
# File: log_redactor.py
# ==============================================================================

"""
Log Redaction Utility (H7).
Strips API keys, tokens, passwords, and sensitive URLs from log strings.
"""

from __future__ import annotations

import logging
import re
import traceback
from typing import Any, Callable, List, Tuple

_logger = logging.getLogger(__name__)

# Pre-compiled redaction patterns
REDACTION_PATTERNS: List[Tuple[re.Pattern, str]] = [
    # Anthropic API Key
    (re.compile(r"(?<![A-Za-z0-9_])sk-ant-[a-zA-Z0-9_\-]{20,}"), "[REDACTED_ANTHROPIC_KEY]"),
    # DeepSeek API Key (32-hex character sk- format, prioritized before generic OpenAI)
    (re.compile(r"(?<![A-Za-z0-9_])sk-[a-f0-9]{32}"), "[REDACTED_DEEPSEEK_KEY]"),
    # OpenAI API Key
    (re.compile(r"(?<![A-Za-z0-9_])sk-[a-zA-Z0-9_\-]{24,}"), "[REDACTED_OPENAI_KEY]"),
    # Google AI / Gemini API Key
    (re.compile(r"AIza[0-9A-Za-z\-_]{35}"), "[REDACTED_GEMINI_KEY]"),
    # Groq API Key
    (re.compile(r"gsk_[a-zA-Z0-9_\-]{20,}"), "[REDACTED_GROQ_KEY]"),
    # Tavily API Key
    (re.compile(r"tvly-[a-zA-Z0-9_\-]{20,}|\btvly-key-[a-zA-Z0-9_\-]{16,}"), "[REDACTED_TAVILY_KEY]"),
    # FRED API Key
    (re.compile(r"(?i)\b(?:fred_api_key|api_key)\s*[:=]\s*([a-f0-9]{32})\b"), "fred_api_key=[REDACTED_FRED_KEY]"),
    # Finnhub API Key
    (re.compile(r"(?i)\b(?:finnhub_api_key|token)\s*[:=]\s*([a-zA-Z0-9]{20,})\b"), "token=[REDACTED_FINNHUB_KEY]"),
    # Telegram Bot Token (standalone or in https://api.telegram.org/bot<token> URLs)
    (re.compile(r"(?:(?<=bot)|\b)[0-9]{8,10}:[a-zA-Z0-9_\-]{35}\b"), "[REDACTED_TELEGRAM_TOKEN]"),
    # Authorization: Bearer
    (re.compile(r"(?i)\bBearer\s+[a-zA-Z0-9_\-\.]{20,}\b"), "Bearer [REDACTED_BEARER_TOKEN]"),
    # Database URI password: postgresql://user:password@host
    (re.compile(r"(://[^:\s]+):([^@\s]+)@"), r"\1:[REDACTED_PASSWORD]@"),
    # PEM Private Keys
    (
        re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"),
        "[REDACTED_PRIVATE_KEY]",
    ),
    # Generic credential assignment in text/JSON/YAML/URL query (skipping already-redacted tags & printf placeholders)
    (
        re.compile(
            r"""(?i)(["']?(?:password|passwd|secret|api_key|token|access_token|client_secret)["']?\s*[:=]\s*["']?)(?!\[REDACTED|%(?:\([^)]+\))?[#0\- +]*(?:\d+|\*)?(?:\.\d+)?[hlL]?[diouxXeEfFgGcrs](?=["'\r\n\s,}&]|$))([^"'\r\n\s,}&]+)(["']?)"""
        ),
        r"\1[REDACTED]\3",
    ),
]


def _build_static_prefilter() -> re.Pattern[str]:
    """Compile one combined alternation regex covering all static redaction patterns."""
    parts = [
        f"(?i:{pat.pattern[4:]})" if pat.pattern.startswith("(?i)") else f"(?:{pat.pattern})"
        for pat, _ in REDACTION_PATTERNS
    ]
    return re.compile("|".join(parts))


_STATIC_PREFILTER_RE: re.Pattern[str] = _build_static_prefilter()


def redact_sensitive_text(text: str) -> str:
    """Sanitize string by masking known secret patterns and registered vault secrets."""
    if not isinstance(text, str):
        return text
    sanitized = text
    if _STATIC_PREFILTER_RE.search(sanitized):
        for pattern, replacement in REDACTION_PATTERNS:
            sanitized = pattern.sub(replacement, sanitized)
    try:
        from monika.core.security.credential_vault import vault

        sanitized = vault.redact(sanitized)
    except Exception as vault_err:
        _logger.warning(
            "Vault dynamic redaction unavailable; regex redaction preserved: %s",
            type(vault_err).__name__,
        )
    return sanitized


_SENSITIVE_DICT_KEYS = frozenset(
    {
        "password",
        "passwd",
        "pwd",
        "secret",
        "secret_key",
        "api_key",
        "apikey",
        "fred_api_key",
        "finnhub_api_key",
        "token",
        "access_token",
        "refresh_token",
        "client_secret",
        "authorization",
        "private_key",
    }
)


def redact_value_with(value: Any, redact_fn: Callable[[str], str]) -> Any:
    """Recursively redact strings and sensitive dict entries using `redact_fn` while preserving numbers."""
    if isinstance(value, str):
        return redact_fn(value)
    if isinstance(value, dict):
        redacted: dict[Any, Any] = {}
        for k, v in value.items():
            clean_k = redact_value_with(k, redact_fn) if isinstance(k, str) else k
            if isinstance(k, str) and k.strip().lower() in _SENSITIVE_DICT_KEYS and isinstance(v, str) and v:
                val_redacted = redact_fn(v)
                redacted[clean_k] = val_redacted if val_redacted != v else "[REDACTED]"
            else:
                redacted[clean_k] = redact_value_with(v, redact_fn)
        return redacted
    if isinstance(value, tuple):
        return tuple(redact_value_with(item, redact_fn) for item in value)
    if isinstance(value, list):
        return [redact_value_with(item, redact_fn) for item in value]
    return value


def _redact_arg(value: Any) -> Any:
    """Recursively redact strings and sensitive dict entries in logging args while preserving numbers."""
    return redact_value_with(value, redact_sensitive_text)


class SensitiveDataFilter(logging.Filter):
    """Logging filter that automatically redacts secrets in log records."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            if isinstance(record.msg, str):
                record.msg = redact_sensitive_text(record.msg)
            if record.args:
                record.args = _redact_arg(record.args)
            if isinstance(record.exc_text, str):
                record.exc_text = redact_sensitive_text(record.exc_text)
            elif isinstance(record.exc_info, tuple) and len(record.exc_info) == 3 and record.exc_info[0] is not None:
                tb_text = "".join(traceback.format_exception(*record.exc_info)).rstrip("\n")
                record.exc_text = redact_sensitive_text(tb_text)
            if isinstance(record.stack_info, str):
                record.stack_info = redact_sensitive_text(record.stack_info)
        except Exception:
            record.msg = "[REDACTED: log filter error]"
            record.args = ()
            record.exc_info = None
            record.exc_text = None
            record.stack_info = None
        return True


class RedactingFormatter(logging.Formatter):
    """Logging formatter that redacts sensitive credentials from rendered records and cached tracebacks."""

    def formatException(self, ei: Any) -> str:
        return redact_sensitive_text(super().formatException(ei))

    def formatStack(self, stack_info: str) -> str:
        return redact_sensitive_text(super().formatStack(stack_info))

    def format(self, record: logging.LogRecord) -> str:
        if isinstance(record.exc_text, str):
            record.exc_text = redact_sensitive_text(record.exc_text)
        original = super().format(record)
        if isinstance(record.exc_text, str):
            record.exc_text = redact_sensitive_text(record.exc_text)
        return redact_sensitive_text(original)


def mask_credential(key: str | None) -> str:
    """
    Mask a sensitive credential to its trailing 4 characters (...xxxx).
    Never leaks key prefixes or tokens.
    """
    if not key:
        return "[NONE]"
    clean = str(key).strip()
    if len(clean) <= 4:
        return "[PROTECTED]"
    return f"...{clean[-4:]}"


__all__ = [
    "REDACTION_PATTERNS",
    "redact_sensitive_text",
    "mask_credential",
    "SensitiveDataFilter",
    "RedactingFormatter",
]
