"""Singleflight loop-bound locking and freshness helpers for FundamentalBrief writes."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone
import math
from typing import Any, AsyncIterator, Optional

import monika.core.primitives.clock as clock
from monika.core.primitives.async_locks import LoopBoundAsyncLock
from monika.domain.ports.runtime_ports import get_db_session_scope

_FUNDAMENTAL_BRIEF_LOCK = LoopBoundAsyncLock()


def get_fundamental_brief_lock() -> LoopBoundAsyncLock:
    """Return the process-wide loop-bound singleflight lock for FundamentalBrief mutations."""
    return _FUNDAMENTAL_BRIEF_LOCK


@asynccontextmanager
async def fundamental_brief_singleflight() -> AsyncIterator[None]:
    """Serialize FundamentalBrief generation and ``patch_brief()`` deltas on the current event loop."""
    async with _FUNDAMENTAL_BRIEF_LOCK:
        yield


@asynccontextmanager
async def open_short_tx(session_override: Any = None) -> AsyncIterator[Any]:
    """Yield ``session_override`` if caller supplied one, else open and close a short DB session scope."""
    if session_override is not None:
        yield session_override
        return
    async with get_db_session_scope() as tx:
        yield tx


def resolve_brief_reuse_hours(settings: Optional[dict[str, Any]], *, default: float = 2.0) -> float:
    """Resolve ``brief_reuse_hours`` from trading/schedule config (fail-safe to ``default`` on invalid values)."""
    if not isinstance(settings, dict):
        return default
    trading_cfg = settings.get("trading")
    raw: Any = None
    if isinstance(trading_cfg, dict):
        sched_cfg = trading_cfg.get("schedule")
        if isinstance(sched_cfg, dict):
            raw = sched_cfg.get("brief_reuse_hours")
        if raw is None:
            raw = trading_cfg.get("brief_reuse_hours")
    if raw is None:
        sched_top = settings.get("schedule")
        if isinstance(sched_top, dict):
            raw = sched_top.get("brief_reuse_hours")
    if raw is None:
        return default
    try:
        val = float(raw)
    except TypeError, ValueError:
        return default
    if not math.isfinite(val) or val <= 0.0:
        return default
    return val


def is_brief_fresh(
    brief: Any,
    max_age_hours: float,
    *,
    now: Optional[datetime] = None,
) -> bool:
    """Return True iff ``brief`` has a valid timestamp within ``max_age_hours`` (fail-closed)."""
    if brief is None or not math.isfinite(max_age_hours) or max_age_hours <= 0.0:
        return False
    gen_at: Any = brief.get("generated_at") if isinstance(brief, dict) else getattr(brief, "generated_at", None)
    if isinstance(gen_at, str):
        try:
            gen_at = datetime.fromisoformat(gen_at.replace("Z", "+00:00"))
        except ValueError:
            return False
    if not isinstance(gen_at, datetime):
        return False
    if gen_at.tzinfo is None:
        gen_at = gen_at.replace(tzinfo=timezone.utc)
    ref_now = now if now is not None else clock.now()
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    age_seconds = (ref_now - gen_at).total_seconds()
    if age_seconds < -300.0:
        return False
    return max(0.0, age_seconds) / 3600.0 <= max_age_hours


__all__ = [
    "fundamental_brief_singleflight",
    "get_fundamental_brief_lock",
    "is_brief_fresh",
    "open_short_tx",
    "resolve_brief_reuse_hours",
]
