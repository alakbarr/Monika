"""Backward-compatible re-export facade delegating to `monika.core.errors.taxonomy.classifier`."""

from monika.core.errors.taxonomy.classifier import (
    logger,
    _extract_retry_after,
    _COMPLETION_CEILING_PATTERNS,
    _HARD_QUOTA_PATTERNS,
    _OVERFLOW_PATTERNS,
    ErrorClassifier,
)

__all__ = [
    "logger",
    "_extract_retry_after",
    "_COMPLETION_CEILING_PATTERNS",
    "_HARD_QUOTA_PATTERNS",
    "_OVERFLOW_PATTERNS",
    "ErrorClassifier",
]
