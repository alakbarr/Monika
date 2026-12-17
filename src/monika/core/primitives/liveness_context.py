# ==============================================================================
# Package: monika.core.primitives
# File: liveness_context.py
# ==============================================================================

"""Task-local ContextVar storage for TurnLivenessWatchdog across concurrent turns."""

from __future__ import annotations

from contextlib import suppress
from contextvars import ContextVar, Token
import logging
from typing import Any, Optional

_ACTIVE_TURN_WATCHDOG: ContextVar[Any] = ContextVar("_active_turn_watchdog", default=None)


def bind_active_turn_watchdog(watchdog: Any) -> Token[Any]:
    """Bind the active TurnLivenessWatchdog to the current async task ContextVar."""
    return _ACTIVE_TURN_WATCHDOG.set(watchdog)


def reset_active_turn_watchdog(token: Token[Any]) -> None:
    """Restore previous task-local TurnLivenessWatchdog ContextVar safely."""
    with suppress(ValueError, RuntimeError):
        _ACTIVE_TURN_WATCHDOG.reset(token)


def get_active_turn_watchdog(fallback_owner: Optional[Any] = None) -> Any:
    """Resolve the active watchdog, preferring the task-local ContextVar over a shared client attribute."""
    ctx_wd = _ACTIVE_TURN_WATCHDOG.get()
    if ctx_wd is not None:
        return ctx_wd
    if fallback_owner is not None:
        return getattr(fallback_owner, "_active_watchdog", None)
    return None


def advance_active_turn_generation(fallback_owner: Optional[Any] = None, count: int = 1) -> bool:
    """Advance generation counter on the task-local or fallback watchdog if present."""
    wd = get_active_turn_watchdog(fallback_owner)
    adv_fn = getattr(wd, "advance_generation", None)
    if not callable(adv_fn):
        return False
    try:
        adv_fn(count)
        return True
    except Exception as exc:
        logging.getLogger(__name__).debug("Optional liveness callback failed: %s", exc)
        return False


__all__ = [
    "advance_active_turn_generation",
    "bind_active_turn_watchdog",
    "get_active_turn_watchdog",
    "reset_active_turn_watchdog",
]
