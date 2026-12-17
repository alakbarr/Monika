"""Recursive redaction helpers shared across CredentialVault and LogRedactor."""

from __future__ import annotations

from typing import Any, Callable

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


__all__ = ["_SENSITIVE_DICT_KEYS", "redact_value_with"]
