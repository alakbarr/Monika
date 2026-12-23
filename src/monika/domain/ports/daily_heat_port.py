"""Pure domain protocol for daily new-entry risk heat aggregation."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class DailyNewEntryHeatPort(Protocol):
    """Domain port for retrieving correlated daily new-entry risk heat percentage."""

    async def get_daily_new_entry_heat_pct(
        self,
        is_paper: bool,
        today_start: datetime,
        session: Any | None = None,
        track: str | None = None,
    ) -> float | None:
        """Return total new-entry risk % opened since `today_start`, or None if unverifiable (fail-closed)."""
        ...


__all__ = ["DailyNewEntryHeatPort"]
