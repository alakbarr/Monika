"""Domain port protocol for VIX / VIX3M term-structure lookups."""

from __future__ import annotations

from datetime import datetime
from typing import Protocol, runtime_checkable


@runtime_checkable
class VixTermStructurePort(Protocol):
    """Typed port returning ``(vix, vix3m, nyse_trading_days_age)`` with fail-closed None sentinels."""

    async def get_recent_vix_term_structure(
        self,
        session: object = None,
        as_of: datetime | None = None,
    ) -> tuple[float | None, float | None, int | None]: ...


__all__ = ["VixTermStructurePort"]
