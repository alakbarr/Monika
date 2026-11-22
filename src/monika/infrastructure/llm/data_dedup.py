"""Backward-compatible re-export facade delegating to `monika.core.llm.data_dedup`."""

from monika.core.llm.data_dedup import (
    logger,
    DataFetchDeduplicator,
)

__all__ = [
    "logger",
    "DataFetchDeduplicator",
]
