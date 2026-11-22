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
from typing import List, Tuple

# Pre-compiled redaction patterns
REDACTION_PATTERNS: List[Tuple[re.Pattern, str]] = [
    # Anthropic API Key
    (re.compile(r"sk-ant-[a-zA-Z0-9_\-]{20,}"), "[REDACTED_ANTHROPIC_KEY]"),
    # DeepSeek API Key (32-hex character sk- format, prioritized before generic OpenAI)
    (re.compile(r"sk-[a-f0-9]{32}"), "[REDACTED_DEEPSEEK_KEY]"),
    # OpenAI API Key
    (re.compile(r"sk-[a-zA-Z0-9_\-]{24,}"), "[REDACTED_OPENAI_KEY]"),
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
    # Generic credential assignment in text/JSON/YAML (quoted or unquoted, skipping already-redacted tags & printf placeholders)
    (
        re.compile(
            r"""(?i)(["']?(?:password|passwd|secret|api_key|token|access_token|client_secret)["']?\s*[:=]\s*["']?)(?!\[REDACTED|%(?:\([^)]+\))?[#0\- +]*(?:\d+|\*)?(?:\.\d+)?[hlL]?[diouxXeEfFgGcrs](?=["'\r\n\s,}]|$))([^"'\r\n\s,}]+)(["']?)"""
        ),
        r"\1[REDACTED]\3",
    ),
]


def redact_sensitive_text(text: str) -> str:
    """Sanitize string by masking known secret patterns and registered vault secrets."""
    if not isinstance(text, str):
        return text
    sanitized = text
    for pattern, replacement in REDACTION_PATTERNS:
        sanitized = pattern.sub(replacement, sanitized)
    try:
        from monika.core.security.credential_vault import vault

        sanitized = vault.redact(sanitized)
    except Exception:
        logging.getLogger("monika.suppressed").debug("suppressed")
    return sanitized


class SensitiveDataFilter(logging.Filter):
    """Logging filter that automatically redacts secrets in log records."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_sensitive_text(record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {k: redact_sensitive_text(v) if isinstance(v, str) else v for k, v in record.args.items()}
            elif isinstance(record.args, tuple):
                record.args = tuple(redact_sensitive_text(arg) if isinstance(arg, str) else arg for arg in record.args)
        return True


class RedactingFormatter(logging.Formatter):
    """Logging formatter that redacts sensitive credentials from rendered records."""

    def format(self, record: logging.LogRecord) -> str:
        original = super().format(record)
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
