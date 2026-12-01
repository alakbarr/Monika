"""
Shared Bounded State Containers, Auth Guards, Nonce Binding, and Task Tracking for Telegram.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
import functools
import logging
import secrets
import time
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)


class _BoundedChatAgentsDict(OrderedDict):
    """LRU-bounded container for per-(session, user, role) ChatAgent instances."""

    def __init__(self, maxsize: int = 100, *args: Any, **kwargs: Any) -> None:
        self.maxsize = max(1, int(maxsize))
        super().__init__(*args, **kwargs)

    def __getitem__(self, key: Any) -> Any:
        val = super().__getitem__(key)
        self.move_to_end(key)
        return val

    def get(self, key: Any, default: Any = None) -> Any:
        if key in self:
            self.move_to_end(key)
            return super().__getitem__(key)
        return default

    def __setitem__(self, key: Any, value: Any) -> None:
        if key in self:
            self.move_to_end(key)
        else:
            while len(self) >= self.maxsize:
                self.popitem(last=False)
        super().__setitem__(key, value)


_MISSING = object()


class _BoundedTTLDict(OrderedDict):
    """Bounded LRU+TTL dictionary preventing unbounded in-memory growth."""

    def __init__(self, maxsize: int = 500, default_ttl_s: float = 3600.0) -> None:
        self.maxsize = max(1, int(maxsize))
        self.default_ttl_s = float(default_ttl_s)
        self._expiries: dict[Any, float] = {}
        super().__init__()

    def prune_expired(self, now: Optional[float] = None) -> None:
        cur = time.time() if now is None else now
        expired = [k for k, exp in self._expiries.items() if exp <= cur]
        for k in expired:
            self._expiries.pop(k, None)
            super().pop(k, None)

    def __setitem__(self, key: Any, value: Any) -> None:
        now = time.time()
        self.prune_expired(now)
        raw_exp = value.get("expires") if isinstance(value, dict) else None
        exp = float(raw_exp) if isinstance(raw_exp, (int, float)) else (now + self.default_ttl_s)
        if key in self:
            self.move_to_end(key)
        else:
            while len(self) >= self.maxsize:
                evicted_k, _ = self.popitem(last=False)
                self._expiries.pop(evicted_k, None)
        self._expiries[key] = exp
        super().__setitem__(key, value)

    def get(self, key: Any, default: Any = None) -> Any:
        now = time.time()
        exp = self._expiries.get(key)
        if exp is not None and exp <= now:
            self.pop(key, None)
            return default
        if key in self:
            self.move_to_end(key)
            return super().__getitem__(key)
        return default

    def pop(self, key: Any, default: Any = _MISSING) -> Any:
        self._expiries.pop(key, None)
        if default is _MISSING:
            return super().pop(key)
        return super().pop(key, default)


def track_task(bot: Any, task: asyncio.Task[Any]) -> asyncio.Task[Any]:
    """Keep a strong reference to background tasks and log unhandled exceptions."""
    bg = getattr(bot, "_background_tasks", None)
    if not isinstance(bg, set):
        bg = set()
        bot._background_tasks = bg
    bg.add(task)

    def _on_done(done_task: asyncio.Task[Any]) -> None:
        bg.discard(done_task)
        if not done_task.cancelled():
            exc = done_task.exception()
            if exc is not None:
                logger.error("Unhandled Telegram background task error: %s", exc, exc_info=exc)

    task.add_done_callback(_on_done)
    return task


def store_nonce(
    bot: Any,
    *,
    user_id: int,
    payload: dict[str, Any],
    ttl_seconds: float = 120.0,
) -> str:
    """Issue a single-use confirmation nonce strictly bound to (user_id, nonce)."""
    nonces = getattr(bot, "_active_nonces", None)
    if not isinstance(nonces, _BoundedTTLDict):
        nonces = _BoundedTTLDict(maxsize=500, default_ttl_s=ttl_seconds)
        bot._active_nonces = nonces
    nonce = secrets.token_hex(4)
    entry = dict(payload)
    entry["user_id"] = int(user_id)
    entry["expires"] = time.time() + ttl_seconds
    nonces[nonce] = entry
    return nonce


def consume_nonce(bot: Any, nonce: str, user_id: int) -> tuple[bool, Optional[dict[str, Any]], str]:
    """Consume single-use nonce only if unexpired and bound to the initiating user_id."""
    if not nonce or not hasattr(bot, "_active_nonces"):
        return False, None, "Confirmation expired or invalid."
    stored = bot._active_nonces.get(nonce)
    if not stored:
        return False, None, "Confirmation expired or invalid."
    exp = float(stored.get("expires", 0)) if isinstance(stored, dict) else float(stored)
    if exp < time.time():
        bot._active_nonces.pop(nonce, None)
        return False, None, "Confirmation expired or invalid."
    if isinstance(stored, dict) and stored.get("user_id") is not None and int(stored["user_id"]) != int(user_id):
        return False, None, "Access denied: Confirmation token belongs to a different operator."
    bot._active_nonces.pop(nonce, None)
    return True, stored if isinstance(stored, dict) else {"expires": exp}, ""


async def check_authorized_and_admin(bot: Any, update: Any) -> bool:
    """Enforce whitelist check (silent drop) BEFORE admin check (explicit deny)."""
    if not bot._is_authorized(update):
        await bot._reject_unauthorized(update)
        return False
    if not bot._is_admin(update):
        await bot._reject_non_admin(update)
        return False
    return True


def chunk_html_for_bot(bot: Any, html_text: str, max_len: int = 4000) -> list[str]:
    """Split Telegram HTML via bot._chunk_text while tolerating legacy 1-arg test doubles."""
    try:
        return bot._chunk_text(html_text, max_len=max_len, is_html=True)
    except TypeError:
        return bot._chunk_text(html_text)


def authorized_admin_only(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Decorator enforcing _is_authorized (silent drop) before _is_admin on Telegram handlers."""

    @functools.wraps(fn)
    async def _wrapper(bot: Any, update: Any, ctx: Any) -> Any:
        if not getattr(update, "message", None):
            return None
        if not await check_authorized_and_admin(bot, update):
            return None
        return await fn(bot, update, ctx)

    return _wrapper
