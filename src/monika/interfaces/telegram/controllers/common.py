"""
Shared Bounded State Containers, Auth Guards, Nonce Binding, and Task Tracking for Telegram.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
import functools
import html
import logging
import re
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


async def resolve_telegram_chat_scope(
    bot: Any,
    update: Any,
    *,
    create_topic_if_missing: bool = False,
) -> tuple[Optional[str], str, int, int, bool]:
    """Resolve (topic_session, db_session_key, user_id, chat_id, is_admin_user) for Telegram updates."""
    eff_user = getattr(update, "effective_user", None)
    eff_chat = getattr(update, "effective_chat", None)
    msg = getattr(update, "message", None)
    user_id = int(eff_user.id) if eff_user is not None else 0
    chat_id = int(eff_chat.id) if eff_chat is not None else user_id
    thread_id = getattr(msg, "message_thread_id", None) if msg is not None else None
    is_admin_fn = getattr(bot, "_is_admin", None)
    is_admin_user = bool(is_admin_fn(update)) if callable(is_admin_fn) else False
    role_flag = 1 if is_admin_user else 0

    topic_session: Optional[str] = None
    topic_mgr = getattr(bot, "topic_manager", None)
    if isinstance(thread_id, int) and topic_mgr is not None:
        topic_session = await topic_mgr.get_session_for_topic(chat_id, thread_id)
        if not topic_session and create_topic_if_missing:
            topic_session = await topic_mgr.create_topic_session(chat_id, thread_id, topic_name=f"Topic-{thread_id}")
        db_session_key = topic_session or f"tg_topic_{chat_id}_{thread_id}"
    else:
        db_session_key = f"dm:{user_id}:{role_flag}"
    return topic_session, db_session_key, user_id, chat_id, is_admin_user


def lookup_cached_chat_agent(
    bot: Any,
    *,
    topic_session: Optional[str],
    db_session_key: str,
    user_id: int,
    is_admin_user: bool,
) -> Optional[Any]:
    """Look up an active cached ChatAgent matching a resolved Telegram scope."""
    agents = getattr(bot, "_chat_agents", None)
    if not isinstance(agents, dict):
        return None
    role_flag = 1 if is_admin_user else 0
    if topic_session is not None or db_session_key.startswith("tg_topic_"):
        scope = topic_session or db_session_key
        return agents.get(f"{scope}:{user_id}:{role_flag}") or agents.get(scope)
    return agents.get(f"dm:{user_id}:{role_flag}") or agents.get(user_id) or agents.get(str(user_id))


def extract_replied_message_context(update: Any, *, max_chars: int = 2500) -> Optional[str]:
    """Safely extract, redact, and injection-scan text/caption from a Telegram replied-to message."""
    msg = getattr(update, "message", None)
    reply_msg = getattr(msg, "reply_to_message", None) if msg is not None else None
    if reply_msg is None:
        return None
    raw_t = getattr(reply_msg, "text", None)
    raw_c = getattr(reply_msg, "caption", None)
    raw_text = (
        raw_t.strip() if isinstance(raw_t, str) and raw_t.strip() else (raw_c.strip() if isinstance(raw_c, str) else "")
    )
    if not raw_text:
        return None
    try:
        from monika.core.security.log_redactor import redact_sensitive_text
        from monika.core.security.prompt_injection_scanner import PromptInjectionScanner

        cleaned = redact_sensitive_text(raw_text)[:max_chars]
        scan_res = PromptInjectionScanner.scan(cleaned, threshold=0.75)
        if not scan_res.is_safe:
            return "[Replied message content redacted by security scanner due to prompt injection risk]"
        if scan_res.sanitized_text and scan_res.threat_score > 0.0:
            return str(scan_res.sanitized_text)[:max_chars]
        return cleaned
    except Exception:
        return raw_text[:max_chars]


async def record_command_reply_outbound(
    update: Any,
    *,
    command: str,
    text: str,
    category: Optional[str] = None,
    metadata: Optional[dict[str, Any]] = None,
) -> None:
    """Non-fatally record an informational slash-command reply into DeliveryLedger for later chat recall."""
    if not str(text or "").strip():
        return
    eff_chat = getattr(update, "effective_chat", None)
    eff_user = getattr(update, "effective_user", None)
    chat_id = getattr(eff_chat, "id", None) if eff_chat is not None else None
    if chat_id is None and eff_user is not None:
        chat_id = getattr(eff_user, "id", None)
    if chat_id is None:
        return
    try:
        from monika.application.services.telegram_command_service import TelegramCommandService

        meta: dict[str, Any] = {"command": command, "source": "telegram_command"}
        if metadata:
            meta.update(metadata)
        await TelegramCommandService.record_outbound_delivery(
            platform="telegram",
            recipient_id=str(chat_id),
            text=str(text),
            prefix=f"/{command}",
            category=category,
            metadata=meta,
        )
    except Exception as exc:
        logger.debug(f"Command outbound ledger record skipped (/{command}): {exc}")


async def send_pending_chart_photo(update: Any, chart_buf: Any, *, command: str = "get_chart") -> None:
    """Seek and send a chart buffer with optional HTML caption, BadRequest fallback, and ledger record."""
    from telegram.constants import ParseMode
    from telegram.error import BadRequest

    if hasattr(chart_buf, "seek"):
        chart_buf.seek(0)
    raw_cap = getattr(chart_buf, "caption", None)
    caption_txt = str(raw_cap).strip()[:1024] if isinstance(raw_cap, str) and raw_cap.strip() else None
    if caption_txt:
        try:
            await update.message.reply_photo(
                photo=chart_buf,
                caption=caption_txt,
                parse_mode=ParseMode.HTML,
            )
        except BadRequest:
            if hasattr(chart_buf, "seek"):
                chart_buf.seek(0)
            plain_cap = html.unescape(re.sub(r"<[^>]+>", "", caption_txt))[:1024]
            await update.message.reply_photo(photo=chart_buf, caption=plain_cap)
        await record_command_reply_outbound(
            update,
            command=command,
            text=caption_txt,
            category="chart_artifact",
            metadata={"manifest": getattr(chart_buf, "manifest", {})},
        )
    else:
        await update.message.reply_photo(photo=chart_buf)
