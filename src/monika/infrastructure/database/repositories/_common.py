# ==============================================================================
# File: infrastructure/database/repositories/_common.py
# ==============================================================================

"""Shared transaction, UTC normalization, and coercion helpers for repositories."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any, AsyncContextManager, AsyncIterator, Callable, Optional

from monika.core.primitives.clock import ensure_utc


@asynccontextmanager
async def open_repository_tx(
    *,
    tx: Optional[object] = None,
    tx_opener: Optional[object] = None,
    default_opener: Callable[[], AsyncContextManager[Any]],
) -> AsyncIterator[Any]:
    """Open or reuse a repository async DB session using `tx` -> `tx_opener` -> `default_opener`."""
    if tx is not None:
        yield tx
        return
    opener: Any = tx_opener if callable(tx_opener) else default_opener
    async with opener() as session:
        yield session


@asynccontextmanager
async def open_owned_repository_tx(
    *,
    tx: Optional[object] = None,
    tx_opener: Optional[object] = None,
    default_opener: Callable[[], AsyncContextManager[Any]],
) -> AsyncIterator[tuple[Any, bool]]:
    """Yield `(session, owned_tx)` so callers know whether to flush or commit locally."""
    if tx is not None:
        yield tx, False
        return
    opener: Any = tx_opener if callable(tx_opener) else default_opener
    async with opener() as session:
        yield session, True


def parse_iso_datetime(val: Any) -> Optional[datetime]:
    """Parse aware/naive datetime or ISO-8601 string into UTC-aware datetime, or None on invalid input."""
    if isinstance(val, datetime):
        return ensure_utc(val)
    if isinstance(val, str):
        try:
            return ensure_utc(datetime.fromisoformat(val.replace("Z", "+00:00")))
        except ValueError:
            return None
    return None


def utc_iso(dt: Optional[datetime]) -> Optional[str]:
    """Normalize an optional datetime to UTC ISO-8601 string."""
    norm = ensure_utc(dt)
    return None if norm is None else norm.isoformat()


def to_float(val: object) -> float:
    """Coerce scalar/Decimal numeric object cleanly into float."""
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val)
    return float(str(val))


__all__ = [
    "open_owned_repository_tx",
    "open_repository_tx",
    "parse_iso_datetime",
    "to_float",
    "utc_iso",
]
