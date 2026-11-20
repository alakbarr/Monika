"""Modular error taxonomy package for credential failover, harness routing, and trading recovery."""

from monika.infrastructure.credentials.taxonomy.classifier import (
    ErrorClassifier,
    _COMPLETION_CEILING_PATTERNS,
    _HARD_QUOTA_PATTERNS,
    _OVERFLOW_PATTERNS,
    _extract_retry_after,
)
from monika.infrastructure.credentials.taxonomy.models import (
    ClassifiedError,
    ErrorCategory,
    RecoveryAction,
    SURROGATE_PATTERN,
    fallback_multimodal_to_text,
    sanitize_unicode_surrogates,
)
from monika.infrastructure.credentials.taxonomy.reasons import (
    FailoverReason,
    _NO_FAILOVER_REASONS,
    _TRADING_DOMAIN_REASONS,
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
