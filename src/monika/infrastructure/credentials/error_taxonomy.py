"""
Monika Unified Error Taxonomy & Recovery Strategy Assignment.
Facade delegating to `monika.infrastructure.credentials.taxonomy`.
"""

from monika.infrastructure.credentials.taxonomy import (
    ClassifiedError,
    ErrorCategory,
    ErrorClassifier,
    FailoverReason,
    RecoveryAction,
    SURROGATE_PATTERN,
    _COMPLETION_CEILING_PATTERNS,
    _HARD_QUOTA_PATTERNS,
    _NO_FAILOVER_REASONS,
    _OVERFLOW_PATTERNS,
    _TRADING_DOMAIN_REASONS,
    _extract_retry_after,
    fallback_multimodal_to_text,
    sanitize_unicode_surrogates,
)

__all__ = [
    "ClassifiedError",
    "ErrorCategory",
    "ErrorClassifier",
    "FailoverReason",
    "RecoveryAction",
    "SURROGATE_PATTERN",
    "_COMPLETION_CEILING_PATTERNS",
    "_HARD_QUOTA_PATTERNS",
    "_NO_FAILOVER_REASONS",
    "_OVERFLOW_PATTERNS",
    "_TRADING_DOMAIN_REASONS",
    "_extract_retry_after",
    "fallback_multimodal_to_text",
    "sanitize_unicode_surrogates",
]
