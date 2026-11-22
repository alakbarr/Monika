"""Backward-compatible re-export facade delegating to `monika.core.errors.taxonomy.reasons`."""

from monika.core.errors.taxonomy.reasons import (
    FailoverReason,
    _TRADING_DOMAIN_REASONS,
    _NO_FAILOVER_REASONS,
)

__all__ = [
    "FailoverReason",
    "_TRADING_DOMAIN_REASONS",
    "_NO_FAILOVER_REASONS",
]
