"""Backward-compatible re-export facade delegating to `monika.core.errors.taxonomy`."""

from monika.core.errors.taxonomy import (
    ErrorClassifier,
    _COMPLETION_CEILING_PATTERNS,
    _HARD_QUOTA_PATTERNS,
    _OVERFLOW_PATTERNS,
    _extract_retry_after,
    ClassifiedError,
    ErrorCategory,
    RecoveryAction,
    SURROGATE_PATTERN,
    fallback_multimodal_to_text,
    sanitize_unicode_surrogates,
    FailoverReason,
    _NO_FAILOVER_REASONS,
    _TRADING_DOMAIN_REASONS,
)

__all__ = [
    "ErrorClassifier",
    "_COMPLETION_CEILING_PATTERNS",
    "_HARD_QUOTA_PATTERNS",
    "_OVERFLOW_PATTERNS",
    "_extract_retry_after",
    "ClassifiedError",
    "ErrorCategory",
    "RecoveryAction",
    "SURROGATE_PATTERN",
    "fallback_multimodal_to_text",
    "sanitize_unicode_surrogates",
    "FailoverReason",
    "_NO_FAILOVER_REASONS",
    "_TRADING_DOMAIN_REASONS",
]
