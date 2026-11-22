"""Backward-compatible re-export facade delegating to `monika.core.errors.taxonomy.models`."""

from monika.core.errors.taxonomy.models import (
    SURROGATE_PATTERN,
    sanitize_unicode_surrogates,
    fallback_multimodal_to_text,
    ErrorCategory,
    RecoveryAction,
    ClassifiedError,
)

__all__ = [
    "SURROGATE_PATTERN",
    "sanitize_unicode_surrogates",
    "fallback_multimodal_to_text",
    "ErrorCategory",
    "RecoveryAction",
    "ClassifiedError",
]
