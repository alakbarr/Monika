"""
Outbound Queue, Rate-Limited Delivery, Offline Buffer, and Fallback Consent Controller.
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
import os
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode

from monika.core.streaming.markup_sanitizer import sanitize_telegram_html, split_telegram_html
from monika.interfaces.telegram.controllers.common import _BoundedTTLDict, track_task

logger = logging.getLogger(__name__)


def _write_offline_line(path: str, payload_line: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(payload_line)


def _read_and_clear_offline_lines(path: str) -> list[str]:
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        lines = [line.strip() for line in f if line.strip()]
    os.remove(path)
    return lines


class OutboundDeliveryController:
    """Manages Telegram outbound rate limiting, FloodControl retries, and offline disk buffering."""

    def __init__(self, bot: Any) -> None:
        self.bot = bot

    async def _record_delivered_outbound(
        self,
        chat_id: Any,
        text: Any,
        *,
        is_critical: bool = False,
        source: str = "outbound_queue",
    ) -> None:
        if chat_id is None or not str(text or "").strip():
            return
        try:
            from monika.application.services.telegram_command_service import TelegramCommandService

            await TelegramCommandService.record_outbound_delivery(
                platform="telegram",
                recipient_id=str(chat_id),
                text=str(text),
                metadata={"source": source, "critical": bool(is_critical)},
            )
        except Exception as exc:
            logger.debug(f"[TelegramOutbound] Outbound ledger record skipped: {exc}")

    async def process_outbound_queue(self) -> None:
        """Background worker consuming outbound queue with token-bucket rate limiter and RetryAfter backoff."""
        from telegram.error import NetworkError, RetryAfter, TimedOut

        bot = self.bot
        while bot._is_running:
            try:
                item = await bot._outbound_queue.get()
            except asyncio.CancelledError:
                raise
            except Exception:
                await asyncio.sleep(0.1)
                continue

            try:
                await self._deliver_queue_item(item, NetworkError, RetryAfter, TimedOut)
            finally:
                bot._outbound_queue.task_done()

    async def _deliver_queue_item(
        self,
        item: dict[str, Any],
        NetworkError: type[Exception],
        RetryAfter: type[Exception],
        TimedOut: type[Exception],
    ) -> None:
        bot = self.bot
        chat_id = item.get("chat_id")
        text = item.get("text", "")
        raw_text = item.get("raw_text", text)
        parse_mode = item.get("parse_mode")
        extra_kwargs = item.get("extra_kwargs", {})
        is_critical = item.get("is_critical", False)

        def _schedule_delayed_requeue(payload_item: dict[str, Any], delay_s: float) -> None:
            async def _delayed_put() -> None:
                try:
                    await asyncio.sleep(max(0.01, delay_s))
                    if bot._is_running:
                        bot._outbound_queue.put_nowait(payload_item)
                except asyncio.CancelledError:
                    raise
                except asyncio.QueueFull:
                    return

            track_task(bot, asyncio.create_task(_delayed_put()))

        if isinstance(chat_id, int):
            flood_until = getattr(bot, "_chat_flood_until", {}).get(chat_id, 0.0)
            rem_flood = flood_until - time.monotonic()
            if rem_flood > 0.0 and not is_critical:
                _schedule_delayed_requeue(item, rem_flood)
                return

        now = time.time()
        global_delta = now - bot._last_send_global
        if global_delta < 0.04:
            await asyncio.sleep(0.04 - global_delta)

        if chat_id is not None and not is_critical:
            chat_delta = time.time() - bot._last_send_per_chat.get(chat_id, 0.0)
            if chat_delta < 1.0:
                await asyncio.sleep(1.0 - chat_delta)

        try:
            if bot._app and bot._app.bot and chat_id is not None:
                async with asyncio.timeout(25.0):
                    await bot._app.bot.send_message(
                        chat_id=chat_id,
                        text=text,
                        parse_mode=parse_mode,
                        **extra_kwargs,
                    )
                bot._last_send_global = time.time()
                bot._last_send_per_chat[chat_id] = time.time()
                record_text = item["ledger_record_text"] if "ledger_record_text" in item else raw_text
                await self._record_delivered_outbound(chat_id, record_text, is_critical=is_critical)
        except RetryAfter as ra:
            raw_retry = getattr(ra, "retry_after", 1.0)
            if isinstance(raw_retry, timedelta):
                retry_seconds = float(raw_retry.total_seconds())
            else:
                try:
                    retry_seconds = float(raw_retry)
                except TypeError, ValueError:
                    retry_seconds = 1.0
            logger.warning(
                f"[TelegramOutbound] FloodControl RetryAfter({retry_seconds}s) for chat={chat_id}. Deferring per-chat..."
            )
            if isinstance(chat_id, int):
                if not hasattr(bot, "_chat_flood_until"):
                    bot._chat_flood_until = _BoundedTTLDict(maxsize=500, default_ttl_s=900.0)
                bot._chat_flood_until[chat_id] = time.monotonic() + retry_seconds + 0.05
            if is_critical:
                await self.save_to_offline_buffer_async(item)
            else:
                _schedule_delayed_requeue(item, retry_seconds + 0.05)
        except (TimedOut, NetworkError) as net_err:
            if is_critical:
                logger.warning(
                    f"[TelegramOutbound] Network error sending critical alert to {chat_id}: {net_err}. "
                    "Persisting to offline disk buffer."
                )
                await self.save_to_offline_buffer_async(item)
            else:
                retry_count = int(item.get("retry_count", 0)) + 1
                item["retry_count"] = retry_count
                if retry_count <= 3:
                    backoff = min(10.0, 1.5 * retry_count)
                    logger.warning(
                        f"[TelegramOutbound] Transient network error sending to {chat_id}: {net_err}. "
                        f"Re-queuing (attempt {retry_count}/3) in {backoff:.1f}s..."
                    )
                    await asyncio.sleep(backoff)
                    try:
                        await bot._outbound_queue.put(item)
                    except Exception as q_err:
                        logger.error(f"[TelegramOutbound] Failed to re-queue item: {q_err}")
                else:
                    logger.error(
                        f"[TelegramOutbound] Failed to send message to {chat_id} after {retry_count - 1} retries: {net_err}"
                    )
        except Exception as send_err:
            if "can't parse entities" in str(send_err).lower() or "parsing entity" in str(send_err).lower():
                try:
                    if bot._app and bot._app.bot and chat_id is not None:
                        async with asyncio.timeout(25.0):
                            await bot._app.bot.send_message(
                                chat_id=chat_id,
                                text=raw_text,
                                parse_mode=None,
                                **extra_kwargs,
                            )
                        bot._last_send_global = time.time()
                        bot._last_send_per_chat[chat_id] = time.time()
                        record_text = item["ledger_record_text"] if "ledger_record_text" in item else raw_text
                        await self._record_delivered_outbound(chat_id, record_text, is_critical=is_critical)
                except Exception as plain_err:
                    logger.error(f"[TelegramOutbound] Plain text retry failed: {plain_err}")
                    if is_critical:
                        await self.save_to_offline_buffer_async(item)
            else:
                logger.error(f"[TelegramOutbound] Failed to send message to {chat_id}: {send_err}")
                if is_critical:
                    await self.save_to_offline_buffer_async(item)

    def save_to_offline_buffer(self, item: dict[str, Any]) -> None:
        """Persist unsent critical alerts to disk buffer synchronously (for sync callers)."""
        try:
            line = (
                json.dumps(
                    {
                        "chat_id": item.get("chat_id"),
                        "text": item.get("raw_text") or item.get("text"),
                        "parse_mode": item.get("parse_mode"),
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    }
                )
                + "\n"
            )
            _write_offline_line(self.bot._offline_queue_file, line)
            logger.critical(
                f"[TelegramOutbound] Critical alert saved to offline buffer ({self.bot._offline_queue_file})"
            )
        except Exception as disk_err:
            logger.error(f"[TelegramOutbound] Failed to write offline buffer: {disk_err}")

    async def save_to_offline_buffer_async(self, item: dict[str, Any]) -> None:
        """Non-blocking wrapper saving unsent critical alerts to disk buffer."""
        await asyncio.to_thread(self.save_to_offline_buffer, item)

    async def flush_offline_queue(self) -> None:
        """Drain and send cached offline alerts once Telegram connection restores."""
        bot = self.bot
        if not hasattr(bot, "_offline_flush_lock"):
            bot._offline_flush_lock = asyncio.Lock()

        async with bot._offline_flush_lock:
            try:
                lines = await asyncio.to_thread(_read_and_clear_offline_lines, bot._offline_queue_file)
                if not lines:
                    return
                logger.info(f"[TelegramOutbound] Flushing {len(lines)} offline buffered messages...")
                for line in lines:
                    try:
                        entry = json.loads(line)
                        await bot._outbound_queue.put(
                            {
                                "chat_id": entry.get("chat_id") or bot.admin_chat_id,
                                "text": f"⚠️ [RECOVERED OFFLINE ALERT - {entry.get('timestamp')}]\n\n{entry.get('text')}",
                                "raw_text": entry.get("text"),
                                "parse_mode": None,
                                "is_critical": False,
                            }
                        )
                    except Exception as exc:
                        logger.debug("Deferred outbound queue item enqueue skipped: %s", exc)
            except Exception as flush_err:
                logger.error(f"[TelegramOutbound] Error flushing offline queue: {flush_err}")

    async def send_notification(
        self,
        text: str,
        parse_mode: str = ParseMode.HTML,
        message_thread_id: Optional[int] = None,
        is_critical: bool = False,
        chat_id: Optional[int] = None,
    ) -> None:
        """Queue or deliver notification message safely with HTML sanitization and offline fallback."""
        bot = self.bot
        target_chat_id = chat_id or bot.admin_chat_id
        critical_alert = is_critical or any(
            k in text for k in ("RiskGate", "KILL", "DARURAT", "EMERGENCY", "Breach", "Liquidation", "DRAWDOW")
        )
        if not bot._app or not target_chat_id or not bot._is_running:
            if critical_alert and target_chat_id:
                await self.save_to_offline_buffer_async(
                    {
                        "chat_id": target_chat_id,
                        "text": text,
                        "parse_mode": parse_mode,
                        "message_thread_id": message_thread_id,
                        "is_critical": True,
                        "enqueued_at": time.time(),
                    }
                )
            return

        is_html = parse_mode == ParseMode.HTML
        prepared_text = sanitize_telegram_html(text) if is_html else text
        raw_chunks = bot._chunk_text(prepared_text, max_len=4000, sanitize_format=False, is_html=is_html)
        chunks: list[str] = []
        for c in raw_chunks:
            if len(c) > 4096 and is_html:
                chunks.extend(split_telegram_html(c, max_len=4096))
            elif len(c) > 4096:
                chunks.extend([c[i : i + 4000] for i in range(0, len(c), 4000)])
            else:
                chunks.append(c)

        direct_sent = False
        for chunk_idx, chunk in enumerate(chunks):
            if not bot._is_running:
                break
            extra_kwargs: dict[str, Any] = {}
            if message_thread_id is not None:
                extra_kwargs["message_thread_id"] = message_thread_id
            formatted_chunk = chunk

            if (
                hasattr(bot, "_outbound_queue")
                and bot._outbound_queue is not None
                and bot._outbound_worker_task is not None
                and not bot._outbound_worker_task.done()
            ):
                payload = {
                    "chat_id": target_chat_id,
                    "text": formatted_chunk,
                    "raw_text": chunk,
                    "parse_mode": parse_mode,
                    "extra_kwargs": extra_kwargs,
                    "is_critical": critical_alert,
                    "ledger_record_text": prepared_text if chunk_idx == 0 else None,
                }
                try:
                    bot._outbound_queue.put_nowait(payload)
                except asyncio.QueueFull:
                    if critical_alert:
                        await self.save_to_offline_buffer_async(payload)
                        logger.warning("[TelegramOutbound] Queue full; critical alert diverted to offline disk buffer.")
                    else:
                        logger.warning("[TelegramOutbound] Queue full (maxsize=1000); dropping non-critical alert.")
            else:
                try:
                    async with asyncio.timeout(25.0):
                        await bot._app.bot.send_message(
                            chat_id=target_chat_id,
                            text=formatted_chunk,
                            parse_mode=parse_mode,
                            **extra_kwargs,
                        )
                    direct_sent = True
                except Exception as e:
                    err_low = str(e).lower()
                    if is_html and (
                        "can't parse entities" in err_low or "parsing entity" in err_low or "too long" in err_low
                    ):
                        try:
                            plain_fb = html.unescape(re.sub(r"<[^>]+>", "", formatted_chunk))
                            for p_slice in [plain_fb[i : i + 4000] for i in range(0, len(plain_fb), 4000)] or [""]:
                                async with asyncio.timeout(25.0):
                                    await bot._app.bot.send_message(
                                        chat_id=target_chat_id,
                                        text=p_slice,
                                        parse_mode=None,
                                        **extra_kwargs,
                                    )
                            direct_sent = True
                            continue
                        except Exception as fb_err:
                            logger.warning(f"Direct plain-text fallback failed: {fb_err}")
                    logger.warning(f"Direct send notification failed: {e}")
                    if critical_alert:
                        await self.save_to_offline_buffer_async(
                            {
                                "chat_id": target_chat_id,
                                "text": formatted_chunk,
                                "raw_text": chunk,
                                "parse_mode": parse_mode,
                            }
                        )
        if direct_sent:
            await self._record_delivered_outbound(
                target_chat_id,
                prepared_text,
                is_critical=critical_alert,
                source="outbound_direct",
            )

    async def request_fallback_consent(self, prompt_text: str, tg_event: asyncio.Event, tg_result: dict) -> None:
        """Send inline consent prompt to admin using bounded TTL fallback tracking."""
        bot = self.bot
        if not bot._app or not bot.admin_chat_id:
            return

        fallback_id = str(uuid.uuid4())[:8]
        if not isinstance(getattr(bot, "_fallback_events", None), _BoundedTTLDict):
            bot._fallback_events = _BoundedTTLDict(maxsize=256, default_ttl_s=600.0)
        if not isinstance(getattr(bot, "_fallback_results", None), _BoundedTTLDict):
            bot._fallback_results = _BoundedTTLDict(maxsize=256, default_ttl_s=600.0)

        bot._fallback_events[fallback_id] = tg_event
        bot._fallback_results[fallback_id] = tg_result

        keyboard = [
            [InlineKeyboardButton("Allow Once (This Cycle)", callback_data=f"fallback:once:{fallback_id}")],
            [InlineKeyboardButton("Allow Permanently", callback_data=f"fallback:always:{fallback_id}")],
            [InlineKeyboardButton("Decline", callback_data=f"fallback:reject:{fallback_id}")],
        ]

        try:
            async with asyncio.timeout(15.0):
                await bot._app.bot.send_message(
                    chat_id=bot.admin_chat_id,
                    text=sanitize_telegram_html(f"<b>▲ FALLBACK CONSENT REQUIRED</b>\n\n{prompt_text}"),
                    reply_markup=InlineKeyboardMarkup(keyboard),
                    parse_mode=ParseMode.HTML,
                )
        except Exception as e:
            logger.error(f"Fallback consent prompt failed: {e}")
