"""Bridge routing execution-service and scheduler ticket locks to the canonical namespaced SSOT."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import inspect
from typing import Any, AsyncIterator

from monika.core.primitives.async_locks import get_shared_ticket_lock


def resolve_shared_ticket_lock(
    ticket: int,
    *,
    is_paper: bool = False,
    legacy_locks: Any = None,
) -> asyncio.Lock:
    """Return the canonical loop-bound reentrant lock namespaced by ``(is_paper, ticket)``."""
    if isinstance(legacy_locks, dict) and len(legacy_locks) >= 500:
        unlocked = [t for t, lk in legacy_locks.items() if not lk.locked()]
        for t in unlocked[:250]:
            legacy_locks.pop(t, None)
    return get_shared_ticket_lock(int(ticket), is_paper=bool(is_paper))


@asynccontextmanager
async def acquire_ticket_lock(
    service: Any,
    ticket: int,
    *,
    is_paper: bool = False,
) -> AsyncIterator[None]:
    """Acquire ``service.get_ticket_lock`` (passing ``is_paper`` when supported) or the shared SSOT lock."""
    lock_obj: Any = None
    getter = getattr(service, "get_ticket_lock", None) if service is not None else None
    if callable(getter):
        try:
            sig = inspect.signature(getter)
            accepts_paper = "is_paper" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            )
            raw_lock = getter(int(ticket), is_paper=bool(is_paper)) if accepts_paper else getter(int(ticket))
        except TypeError, ValueError, RuntimeError:
            raw_lock = None
        if raw_lock is not None and hasattr(raw_lock, "__aenter__") and hasattr(raw_lock, "__aexit__"):
            lock_obj = raw_lock
        elif asyncio.iscoroutine(raw_lock):
            raw_lock.close()
    if lock_obj is None:
        lock_obj = resolve_shared_ticket_lock(int(ticket), is_paper=bool(is_paper))
    async with lock_obj:
        yield


__all__ = ["acquire_ticket_lock", "resolve_shared_ticket_lock"]
