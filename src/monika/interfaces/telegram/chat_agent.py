# ==============================================================================
# File: telegram_bot/chat_agent.py
# Monika Telegram Presentation Adapter & Streaming Interface
# ==============================================================================

"""
Telegram Chat Agent Adapter — Presentation & Streaming Interface via Telegram.

Subclasses CoreChatAgent from agent.chat_agent and handles:
1. Telegram Update unpacking and inline keyboard confirmation cards.
2. Real-time response streaming via OmnichannelStreamer to Telegram message bubbles.
3. Telegram-specific error handling and text length chunking (TELEGRAM_MAX_CHARS = 4096).
4. Full backward-compatible exports and transparent test patch synchronization.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, Optional, Union

try:
    from telegram.error import BadRequest, RetryAfter
except ImportError:

    class _FallbackRetryAfter(Exception):
        retry_after = 1.0

    class _FallbackBadRequest(Exception):
        pass

    RetryAfter = _FallbackRetryAfter
    BadRequest = _FallbackBadRequest

from monika.application.agent.chat_agent import (
    HISTORY_WINDOW,
    MAX_HISTORY_CHARS,
    SESSION_TIMEOUT_HOURS,
    PendingAction,
    _sanitize_chat_format,
    get_client_for_task,
    get_session,
)
from monika.application.agent.chat_agent import (
    ChatAgent as CoreChatAgent,
)

logger = logging.getLogger("TradingAgent.TelegramChatAgent")

TELEGRAM_MAX_CHARS = 4096
_sanitize_telegram_format = _sanitize_chat_format


class TelegramChatAgent(CoreChatAgent):
    """
    Telegram-specialized ChatAgent presentation adapter.
    Enriches CoreChatAgent with Telegram-specific message streaming,
    live bubble updates, and interactive inline confirmation cards.
    """

    async def _handle_streaming(
        self,
        update: Any,
        context: Any,
        user_message: str,
        session_id: Optional[str] = None,
        typing_callback: Optional[Any] = None,
        status_callback: Optional[Any] = None,
        replied_message_text: Optional[str] = None,
    ) -> tuple[str, Optional[PendingAction]]:
        """Handle chat turn with unified tool-aware execution and real-time Telegram streaming."""
        raw_pref = self._detect_model_preference(user_message) or "auto"
        clean_message = self._strip_tier_command_prefix(user_message, raw_pref)
        preference = self._normalize_tier_preference(raw_pref)

        explicit_domain = "research" if re.match(r"^\s*/research\b", user_message, re.IGNORECASE) else None
        domain_profile, _domain_task_role = self._resolve_domain_intent(
            clean_message,
            explicit_domain=explicit_domain,
        )
        if domain_profile in ("trading", "general"):
            preference = await self._resolve_tier_with_sticky(clean_message, preference)
        elif preference == "auto":
            preference = "tier_deep"

        delta_queue: asyncio.Queue[Optional[str]] = asyncio.Queue()
        pushed_deltas = False

        async def _on_delta(text_chunk: str) -> None:
            nonlocal pushed_deltas
            if text_chunk:
                pushed_deltas = True
                await delta_queue.put(text_chunk)

        async def _delta_gen():
            while True:
                chunk = await delta_queue.get()
                if chunk is None:
                    break
                yield chunk

        async def _run_and_signal() -> tuple[str, Optional[PendingAction]]:
            prev_cb = getattr(self, "_active_stream_delta_cb", None)
            self._active_stream_delta_cb = _on_delta
            try:
                reply, pending = await self._handle_internal(
                    user_message=clean_message,
                    session_id=session_id,
                    typing_callback=typing_callback,
                    status_callback=status_callback,
                    explicit_preference=preference,
                    replied_message_text=replied_message_text,
                )
            finally:
                self._active_stream_delta_cb = prev_cb
            if not pushed_deltas and reply:
                await delta_queue.put(reply)
            await delta_queue.put(None)
            return reply, pending

        async with asyncio.TaskGroup() as tg:
            internal_task = tg.create_task(_run_and_signal())
            stream_task = tg.create_task(self._stream_response(update, context, _delta_gen()))

        reply, pending = internal_task.result()
        streamed_res = stream_task.result()
        has_visible_stream = bool(streamed_res and streamed_res.strip())
        self._last_turn_streamed = has_visible_stream
        self.was_last_turn_streamed = has_visible_stream
        if (
            streamed_res
            and reply
            and reply.startswith(streamed_res)
            and re.fullmatch(r"\s*_\[[^|\]]+\]_\s*", reply[len(streamed_res) :])
        ):
            return streamed_res, pending
        return (reply or streamed_res), pending

    async def _stream_response(
        self,
        update: Any,
        context: Any,
        response_generator: Any,
    ) -> str:
        """Stream LLM tokens via OmnichannelStreamer with adaptive throttle, 3-strikes 429 flood control, and splitting."""
        import html as _html

        from monika.core.streaming.omnichannel_streamer import OmnichannelStreamer
        from monika.core.streaming.markup_sanitizer import sanitize_telegram_html, split_telegram_html

        initial_msg: Optional[Any] = None
        if hasattr(update, "message") and update.message:
            try:
                initial_msg = await update.message.reply_text("Thinking...")
            except Exception as exc:
                logger.debug("Failed sending initial message reply placeholder: %s", exc)
        elif hasattr(update, "reply_text"):
            try:
                initial_msg = await update.reply_text("Thinking...")
            except Exception as exc:
                logger.debug("Failed sending initial reply_text placeholder: %s", exc)

        async def _send_next_bubble(txt: str) -> Any:
            display = sanitize_telegram_html(txt)
            parts = split_telegram_html(display, max_len=4096) if len(display) > 4096 else [display]
            last_msg = None
            target = update.message if (hasattr(update, "message") and update.message) else update
            if not hasattr(target, "reply_text"):
                return None
            for part in parts:
                try:
                    last_msg = await target.reply_text(part, parse_mode="HTML")
                except BadRequest as br_err:
                    err_l = str(br_err).lower()
                    if "can't parse entities" in err_l or "parsing entity" in err_l or "too long" in err_l:
                        plain_p = _html.unescape(re.sub(r"<[^>]+>", "", part))[:4096]
                        last_msg = await target.reply_text(plain_p)
                    else:
                        raise
            return last_msg

        async def _edit_bubble(msg: Any, txt: str) -> None:
            display = sanitize_telegram_html(txt)
            head_part = split_telegram_html(display, max_len=4096)[0] if len(display) > 4096 else display
            try:
                await msg.edit_text(head_part, parse_mode="HTML")
            except BadRequest as br_err:
                err_l = str(br_err).lower()
                if "can't parse entities" in err_l or "parsing entity" in err_l:
                    plain_h = _html.unescape(re.sub(r"<[^>]+>", "", head_part))[:4096]
                    await msg.edit_text(plain_h)
                else:
                    raise

        streamer = OmnichannelStreamer(
            send_message_fn=_send_next_bubble,
            edit_message_fn=_edit_bubble,
            initial_interval=1.2,
            max_interval=4.0,
            max_chars_per_message=3850,
        )
        if initial_msg is not None:
            streamer._active_message = initial_msg

        async for delta in response_generator:
            text_chunk = delta if isinstance(delta, str) else getattr(delta, "text", str(delta))
            await streamer.feed_token(text_chunk)

        final_buffer = await streamer.finish()
        return final_buffer


# Backward-compatible alias
ChatAgent = TelegramChatAgent

__all__ = [
    "ChatAgent",
    "TelegramChatAgent",
    "PendingAction",
    "TELEGRAM_MAX_CHARS",
    "HISTORY_WINDOW",
    "MAX_HISTORY_CHARS",
    "SESSION_TIMEOUT_HOURS",
    "_sanitize_telegram_format",
    "get_client_for_task",
    "get_session",
]
