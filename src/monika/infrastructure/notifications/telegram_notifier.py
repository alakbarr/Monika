# ==============================================================================
# Package: monika.infrastructure.notifications
# File: telegram_notifier.py
# ==============================================================================

"""
Telegram Notification Engine & Persistent Outbox Queue.
Sends administrative notifications, trade proposals, and critical system alerts
via Telegram Bot API with persistent file-backed retry outbox.
"""

from __future__ import annotations

import asyncio
import html
import inspect
import json
import logging
import os
import re
import time
from collections import deque
from datetime import timedelta
from pathlib import Path
from typing import Any, ClassVar, Optional
from urllib.parse import urlparse

import aiohttp
from telegram import Bot
from telegram.error import BadRequest, Forbidden, NetworkError, RetryAfter, TelegramError, TimedOut

from monika.core.config.settings import is_placeholder_secret
from monika.core.paths import atomic_write_text, get_data_dir
from monika.core.security.log_redactor import redact_sensitive_text
from monika.core.streaming.sanitizer import render_unicode_table, sanitize_telegram_html, split_telegram_html
from monika.core.telemetry.activity_logger import get_activity_logger
from monika.domain.ports import NotifierPort
from monika.domain.ports.delivery_ledger_port import (
    classify_outbound_category,
    compute_idempotency_key,
    html_to_plain_summary,
)

logger = logging.getLogger("TradingAgent.Notifier")

_TELEGRAM_MAX_LEN = 4096
_DISCORD_ALLOWED_HOSTS: frozenset[str] = frozenset(
    {"discord.com", "discordapp.com", "ptb.discord.com", "canary.discord.com"}
)
_SLACK_ALLOWED_HOSTS: frozenset[str] = frozenset({"hooks.slack.com", "hooks.slack-gov.com"})


def validate_notifier_webhook_url(raw_url: str, allowed_hosts: frozenset[str]) -> Optional[str]:
    """Validate an outbound Discord/Slack webhook URL against strict HTTPS + host allowlist (anti-SSRF)."""
    clean = (raw_url or "").strip()
    if not clean:
        return None
    parsed = urlparse(clean)
    if parsed.scheme.lower() != "https" or parsed.username or parsed.password:
        return None
    host = (parsed.hostname or "").lower()
    if host not in allowed_hosts:
        return None
    return clean


def _get_outbox_file() -> Path:
    return get_data_dir() / "notifier_outbox.json"


def _clamp_telegram_message(text: str, max_len: int = _TELEGRAM_MAX_LEN) -> str:
    if len(text) <= max_len:
        return text
    suffix = "\n...[truncated]"
    return text[: max_len - len(suffix)] + suffix


def _html_to_clean_plain(clean_html: str) -> str:
    """Strip HTML tags and decode entities from already-sanitized Telegram HTML for BadRequest fallback."""
    return html.unescape(re.sub(r"<[^>]+>", "", clean_html))


class AgentNotifier(NotifierPort):
    """Mengirim notifikasi atau alert kritis ke admin via Telegram dengan Outbox Retry Queue persisten."""

    _outbox: ClassVar[deque] = deque(maxlen=50)
    _loaded_from_disk: ClassVar[bool] = False
    _flush_lock: ClassVar[Optional[asyncio.Lock]] = None
    _flush_lock_loop: ClassVar[Optional[asyncio.AbstractEventLoop]] = None

    def __init__(self, settings: Optional[dict[str, Any]] = None):
        from monika.core.container import get_container

        self.settings: dict[str, Any] = settings if isinstance(settings, dict) else {}
        raw_token = os.getenv("TELEGRAM_BOT_TOKEN")
        self.token = None if is_placeholder_secret(raw_token) else (raw_token or "").strip()
        self.admin_id = os.getenv("TELEGRAM_ADMIN_CHAT_ID") or None
        if self.token:
            container = get_container()
            cached = container.get("notifier_telegram_bot")
            if not isinstance(cached, tuple) or len(cached) != 2 or cached[0] != self.token:
                cached = (self.token, Bot(token=self.token))
                container.register("notifier_telegram_bot", cached)
            self.bot = cached[1]
        else:
            self.bot = None
        self._ensure_loaded()

    @classmethod
    def _get_flush_lock(cls) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if cls._flush_lock is None or cls._flush_lock_loop is not loop:
            cls._flush_lock = asyncio.Lock()
            cls._flush_lock_loop = loop
        return cls._flush_lock

    @classmethod
    def _ensure_loaded(cls):
        if cls._loaded_from_disk:
            return
        cls._loaded_from_disk = True
        try:
            outbox_file = _get_outbox_file()
            if outbox_file.exists():
                raw = outbox_file.read_text(encoding="utf-8")
                items = json.loads(raw)
                if isinstance(items, list):
                    fallback_ts = float(outbox_file.stat().st_mtime)
                    for item in items:
                        if isinstance(item, dict) and "text" in item:
                            if "queued_at" not in item:
                                item = {**item, "queued_at": fallback_ts}
                            cls._outbox.append(item)
        except Exception as e:
            logger.debug(f"Could not load notifier outbox from disk: {e}")

    @classmethod
    def _save_outbox_to_disk(cls):
        try:
            outbox_file = _get_outbox_file()
            outbox_file.parent.mkdir(parents=True, exist_ok=True)
            payload = list(cls._outbox)
            atomic_write_text(outbox_file, json.dumps(payload, indent=2))
        except Exception as e:
            logger.debug(f"Could not save notifier outbox to disk: {e}")

    @classmethod
    def _enqueue_outbox_item(cls, text: str, prefix: str = "", *, critical: bool = False) -> None:
        redacted = redact_sensitive_text(text)
        item = {
            "text": _clamp_telegram_message(redacted),
            "prefix": prefix,
            "critical": critical,
            "queued_at": time.time(),
        }
        if critical:
            if len(cls._outbox) >= (cls._outbox.maxlen or 50):
                # Evict lowest-priority non-critical item first so critical alerts are preserved
                evicted = False
                for existing in list(cls._outbox):
                    if not existing.get("critical"):
                        cls._outbox.remove(existing)
                        evicted = True
                        break
                if not evicted:
                    cls._outbox.pop()
            cls._outbox.appendleft(item)
        else:
            cls._outbox.append(item)

    async def flush_outbox(self) -> int:
        """Mencoba mengirim ulang pesan-pesan yang tertunda di outbox secara thread/async-safe."""
        self._ensure_loaded()
        if not self.bot or not self.admin_id or not self._outbox:
            return 0

        sent_count = 0
        async with self._get_flush_lock():
            # Prioritize critical queued notifications first while keeping relative order
            if any(it.get("critical") for it in self._outbox):
                crit_items = [it for it in self._outbox if it.get("critical")]
                other_items = [it for it in self._outbox if not it.get("critical")]
                self._outbox.clear()
                self._outbox.extend(crit_items + other_items)

            while self._outbox:
                item = self._outbox[0]
                is_crit = bool(item.get("critical"))
                raw_q = item.get("queued_at")
                age_sec = (
                    max(0.0, time.time() - float(raw_q))
                    if isinstance(raw_q, (int, float)) and not isinstance(raw_q, bool)
                    else 0.0
                )
                ttl_sec = 7 * 86400.0 if is_crit else 4 * 3600.0
                if age_sec > ttl_sec:
                    self._outbox.popleft()
                    await asyncio.to_thread(self._save_outbox_to_disk)
                    logger.info(
                        "[AgentNotifier] Dropped expired outbox item (critical=%s, age=%.0fs > %.0fs).",
                        is_crit,
                        age_sec,
                        ttl_sec,
                    )
                    continue
                msg_text = redact_sensitive_text(str(item.get("text", "")))
                if age_sec > 600.0:
                    delay_label = f"{int(age_sec // 3600)}j" if age_sec >= 3600.0 else f"{int(age_sec // 60)}m"
                    msg_text = _clamp_telegram_message(f"[TERTUNDA {delay_label} lalu] {msg_text}")
                try:
                    clean_html = sanitize_telegram_html(msg_text)
                    chunks = split_telegram_html(clean_html, max_len=_TELEGRAM_MAX_LEN) or [
                        _clamp_telegram_message(msg_text)
                    ]
                    for chunk in chunks:
                        try:
                            async with asyncio.timeout(10.0):
                                await self.bot.send_message(chat_id=self.admin_id, text=chunk, parse_mode="HTML")
                        except BadRequest:
                            plain_text = _clamp_telegram_message(_html_to_clean_plain(chunk))
                            async with asyncio.timeout(10.0):
                                await self.bot.send_message(chat_id=self.admin_id, text=plain_text)
                    self._outbox.popleft()
                    sent_count += 1
                    await asyncio.to_thread(self._save_outbox_to_disk)
                    outbox_ledger = self._get_delivery_ledger()
                    if outbox_ledger is not None:
                        try:
                            prefix_val = str(item.get("prefix", ""))
                            title, plain = html_to_plain_summary(msg_text)
                            category = classify_outbound_category(plain, prefix=prefix_val)
                            rec_coro = outbox_ledger.record_delivered_message(
                                platform="telegram",
                                recipient_id=str(self.admin_id),
                                category=category,
                                title=title,
                                plain_text=plain,
                                metadata={"prefix": prefix_val, "source": "outbox_flush"},
                            )
                            if inspect.isawaitable(rec_coro):
                                await rec_coro
                        except Exception as rec_err:
                            logger.debug(f"Outbox ledger recording skipped: {rec_err}")
                except (BadRequest, Forbidden) as poison_err:
                    # Drop deterministic 4xx poison-pill payloads so queue never head-of-line deadlocks
                    logger.error(f"Dropping unsendable poison-pill outbox alert: {poison_err}")
                    self._outbox.popleft()
                    await asyncio.to_thread(self._save_outbox_to_disk)
                except Exception as e:
                    logger.debug(f"Outbox retry deferred (transient): {e}")
                    break
        if sent_count > 0:
            logger.info(f"Successfully flushed {sent_count} pending alerts from outbox.")
        return sent_count

    async def flush_outbox_loop(self, interval_seconds: int = 60):
        """Background coroutine to periodically retry flushing pending outbox alerts."""
        while True:
            try:
                await asyncio.sleep(interval_seconds)
                await self.flush_outbox()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.debug(f"Periodic outbox flusher encountered non-fatal error: {e}")

    async def _forward_discord(self, full_msg: str) -> None:
        raw_discord = os.getenv("DISCORD_WEBHOOK_URL", "").strip()
        if not raw_discord:
            notif_cfg = getattr(self, "settings", {})
            disc_cfg = (notif_cfg.get("notifications") or {}).get("discord") if isinstance(notif_cfg, dict) else None
            if isinstance(disc_cfg, dict) and disc_cfg.get("enabled"):
                raw_discord = str(disc_cfg.get("webhook_url") or "").strip()
        discord_url = validate_notifier_webhook_url(raw_discord, _DISCORD_ALLOWED_HOSTS)
        if not discord_url:
            if raw_discord:
                logger.warning("[Notifier] Blocked DISCORD_WEBHOOK_URL failing strict HTTPS allowlist check.")
            return
        try:
            from monika.infrastructure.network.http_client_factory import HttpClientFactory

            plain_content = redact_sensitive_text(re.sub(r"<[^>]+>", "", full_msg))[:2000]
            session = await HttpClientFactory.get_instance().get_session()
            async with asyncio.timeout(5.0):
                async with session.post(
                    discord_url,
                    json={"content": plain_content},
                    headers={"User-Agent": "Monika-Notifier/1.0"},
                    timeout=aiohttp.ClientTimeout(total=5.0),
                ) as resp:
                    if resp.status >= 400:
                        logger.debug(f"Discord webhook returned HTTP {resp.status}")
        except asyncio.CancelledError:
            raise
        except Exception as d_err:
            logger.debug(f"Discord webhook dispatch non-fatal error: {d_err}")

    async def _forward_slack(self, full_msg: str) -> None:
        slack_url = validate_notifier_webhook_url(os.getenv("SLACK_WEBHOOK_URL", ""), _SLACK_ALLOWED_HOSTS)
        if not slack_url:
            if os.getenv("SLACK_WEBHOOK_URL", "").strip():
                logger.warning("[Notifier] Blocked SLACK_WEBHOOK_URL failing strict HTTPS allowlist check.")
            return
        try:
            from monika.infrastructure.network.http_client_factory import HttpClientFactory

            plain_text = redact_sensitive_text(re.sub(r"<[^>]+>", "", full_msg))[:3500]
            session = await HttpClientFactory.get_instance().get_session()
            async with asyncio.timeout(5.0):
                async with session.post(
                    slack_url,
                    json={"text": plain_text},
                    headers={"User-Agent": "Monika-Notifier/1.0"},
                    timeout=aiohttp.ClientTimeout(total=5.0),
                ) as resp:
                    if resp.status >= 400:
                        logger.debug(f"Slack webhook returned HTTP {resp.status}")
        except asyncio.CancelledError:
            raise
        except Exception as s_err:
            logger.debug(f"Slack webhook dispatch non-fatal error: {s_err}")

    def _get_delivery_ledger(self) -> Any:
        try:
            from monika.infrastructure.database.repositories.delivery_ledger_repo import (
                SqlAlchemyDeliveryLedgerRepository,
            )

            return SqlAlchemyDeliveryLedgerRepository()
        except Exception:
            return None

    async def _dispatch_html_chunk(self, html_chunk: str, *, reply_markup: Any = None) -> None:
        """
        Send a single sanitized HTML chunk preserving HTML formatting across transient
        network/timeout retries. Only falls back to clean plain text on BadRequest entity errors.
        """
        assert self.bot is not None and self.admin_id is not None
        max_network_attempts = 3
        attempt = 0
        while True:
            attempt += 1
            try:
                async with asyncio.timeout(10.0):
                    if reply_markup is not None:
                        await self.bot.send_message(
                            chat_id=self.admin_id,
                            text=html_chunk,
                            parse_mode="HTML",
                            reply_markup=reply_markup,
                        )
                    else:
                        await self.bot.send_message(
                            chat_id=self.admin_id,
                            text=html_chunk,
                            parse_mode="HTML",
                        )
                return
            except RetryAfter:
                raise
            except Forbidden:
                raise
            except BadRequest as parse_err:
                logger.warning(f"HTML parse/bad-request on Telegram notification ({parse_err}), retrying plain text...")
                plain_text = _clamp_telegram_message(_html_to_clean_plain(html_chunk))
                async with asyncio.timeout(10.0):
                    if reply_markup is not None:
                        await self.bot.send_message(
                            chat_id=self.admin_id,
                            text=plain_text,
                            reply_markup=reply_markup,
                        )
                    else:
                        await self.bot.send_message(
                            chat_id=self.admin_id,
                            text=plain_text,
                        )
                return
            except (NetworkError, TimedOut, TelegramError) as net_err:
                if attempt >= max_network_attempts:
                    raise
                backoff_s = 0.5 * attempt
                logger.warning(
                    f"Transient Telegram network error ({net_err}); retrying HTML send "
                    f"(attempt {attempt + 1}/{max_network_attempts}) in {backoff_s:.1f}s..."
                )
                await asyncio.sleep(backoff_s)

    async def _send(self, message: str, prefix: str = "", reply_markup=None, *, critical: bool = False):
        redacted_msg = redact_sensitive_text(message)
        full_msg = f"{prefix}\n{redacted_msg}" if prefix else redacted_msg

        # Forward to Discord and Slack independently of Telegram credentials if configured
        await self._forward_discord(full_msg)
        await self._forward_slack(full_msg)

        if not self.bot or not self.admin_id:
            logger.debug(f"Notifier skipping Telegram dispatch (no token/admin): {redacted_msg}")
            return

        ledger = self._get_delivery_ledger()
        idem_key = compute_idempotency_key("telegram", str(self.admin_id), full_msg)
        ledger_registered = False
        if ledger is not None:
            try:
                title, plain_summary = html_to_plain_summary(full_msg)
                category = classify_outbound_category(plain_summary, prefix=prefix)
                is_new, _rec = await ledger.register_intent(
                    idem_key,
                    "telegram",
                    str(self.admin_id),
                    {
                        "prefix": prefix,
                        "len": len(full_msg),
                        "category": category,
                        "title": title,
                        "plain_text": plain_summary,
                    },
                )
                ledger_registered = True
                if not is_new and not critical:
                    logger.debug("[Notifier] Skipping duplicate already-delivered Telegram notification.")
                    return
            except Exception as ledger_err:
                logger.debug(f"Delivery ledger registration skipped: {ledger_err}")

        await self.flush_outbox()
        clamped_raw = _clamp_telegram_message(full_msg)

        try:
            clean_html = sanitize_telegram_html(full_msg)
            chunks = split_telegram_html(clean_html, max_len=_TELEGRAM_MAX_LEN) or [_clamp_telegram_message(full_msg)]
            for idx, chunk in enumerate(chunks):
                chunk_markup = reply_markup if idx == len(chunks) - 1 else None
                await self._dispatch_html_chunk(chunk, reply_markup=chunk_markup)

            if ledger_registered and ledger is not None:
                try:
                    await ledger.mark_delivered(idem_key)
                except Exception as exc:
                    logger.debug("Delivery ledger mark_delivered failed for %s: %s", idem_key, exc)

            try:
                clean_msg = redact_sensitive_text(re.sub(r"<[^>]+>", "", clamped_raw))
                await get_activity_logger().telegram(clean_msg[:500], actor="system")
            except Exception as log_err:
                logger.debug(f"Failed to record Telegram activity log: {log_err}")

        except asyncio.CancelledError:
            raise
        except RetryAfter as flood_err:
            raw_retry = getattr(flood_err, "retry_after", 30.0)
            wait_s = float(raw_retry.total_seconds()) if isinstance(raw_retry, timedelta) else float(raw_retry or 30.0)
            if ledger_registered and ledger is not None:
                try:
                    await ledger.mark_flood_delayed(idem_key, wait_s)
                except Exception as exc:
                    logger.debug("Delivery ledger mark_flood_delayed failed for %s: %s", idem_key, exc)
            logger.warning(f"Telegram flood control RetryAfter({wait_s}s); enqueuing to outbox.")
            self._enqueue_outbox_item(clamped_raw, prefix=prefix, critical=critical)
            await asyncio.to_thread(self._save_outbox_to_disk)
        except (BadRequest, Forbidden) as client_err:
            if ledger_registered and ledger is not None:
                try:
                    await ledger.mark_failed(idem_key, str(client_err))
                except Exception as exc:
                    logger.debug("Delivery ledger mark_failed(client_err) failed for %s: %s", idem_key, exc)
            logger.error(f"Dropping rejected Telegram notification (non-retryable {client_err})")
        except Exception as e:
            err_desc = f"{type(e).__name__}: {e}" if str(e) else type(e).__name__
            if ledger_registered and ledger is not None:
                try:
                    await ledger.mark_failed(idem_key, err_desc)
                except Exception as exc:
                    logger.debug("Delivery ledger mark_failed failed for %s: %s", idem_key, exc)
            logger.error(f"Failed to send Telegram notification: {err_desc}. Enqueuing to outbox.")
            self._enqueue_outbox_item(clamped_raw, prefix=prefix, critical=critical)
            await asyncio.to_thread(self._save_outbox_to_disk)

    async def send_critical(self, message):
        msg_str = str(message) if not isinstance(message, str) else message
        await self._send(msg_str, prefix="<b>● CRITICAL · SYSTEM ALERT</b>", critical=True)

    async def send_warning(self, message):
        msg_str = str(message) if not isinstance(message, str) else message
        await self._send(msg_str, prefix="<b>▲ WARNING</b>")

    async def send_info(self, message, reply_markup=None):
        msg_str = str(message) if not isinstance(message, str) else message
        await self._send(msg_str, prefix="<b>● INFO</b>", reply_markup=reply_markup)

    async def send_proposal(self, message: str, reply_markup=None):
        """Send actionable trade proposal with interactive inline keyboard confirmation buttons."""
        msg_str = str(message) if not isinstance(message, str) else message
        await self._send(msg_str, prefix="", reply_markup=reply_markup)

    async def send_markdown(self, message):
        msg_str = str(message) if not isinstance(message, str) else message
        await self._send(msg_str, prefix="")

    async def send(self, message: str):
        """Send a custom-formatted message directly without adding a redundant prefix."""
        msg_str = str(message) if not isinstance(message, str) else message
        await self._send(msg_str, prefix="")

    async def send_message(self, message: str):
        """Alias for send()."""
        await self.send(message)

    async def send_alert(self, message: str):
        """Send a system warning or degradation alert."""
        await self.send_warning(message)

    async def send_cycle_summary(self, summary: dict):
        lines = ["<b>● CYCLE COMPLETE · EXECUTION SUMMARY</b>"]
        meta_parts: list[str] = []
        if "elapsed_total_s" in summary:
            meta_parts.append(f"Duration: <code>{summary['elapsed_total_s']:.1f}s</code>")
        if "api_cost_usd" in summary:
            meta_parts.append(f"API Cost: <code>${summary['api_cost_usd']:.4f}</code>")
        if meta_parts:
            lines.append(" · ".join(meta_parts))

        assets = summary.get("per_asset", {})
        if assets:
            rows: list[list[str]] = []
            for sym, r in assets.items():
                if isinstance(r, dict):
                    decision = str(r.get("decision", "unknown")).upper()
                    conf = float(r.get("confidence", 0) or 0)
                    if decision == "SKIP":
                        reason = (
                            "cooldown"
                            if r.get("skipped_by_cooldown")
                            else "prescreen"
                            if r.get("skipped_by_prescreen")
                            else "data_quality"
                            if r.get("skipped_by_data_quality")
                            else "weekend"
                            if r.get("skipped_by_weekend_guard")
                            else "stale_brief"
                            if r.get("skipped_by_brief_staleness")
                            else "no_brief"
                            if r.get("skipped_no_brief")
                            else "bypassed"
                        )
                        rows.append([str(sym), "SKIP", reason])
                    else:
                        rows.append([str(sym), decision, f"{conf:.2f}"])
            if rows:
                table = render_unicode_table(["Asset", "Action", "Conf / Reason"], rows, align=["l", "l", "r"])
                lines.append(f"\n<b>Asset Decisions</b>\n<pre>{table}</pre>")

        await self._send("\n".join(lines))

    @staticmethod
    def build_confirm_keyboard(action_id: str):
        """Create inline keyboard for AI action proposal confirmation (3-Tier Session Gate)."""
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup

        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("Allow Once", callback_data=f"confirm:{action_id}"),
                    InlineKeyboardButton("Allow for Session (4h)", callback_data=f"allow_session:{action_id}"),
                ],
                [
                    InlineKeyboardButton("Deny", callback_data=f"reject:{action_id}"),
                ],
            ]
        )

    @staticmethod
    def build_trade_proposal_keyboard(analysis_id: Any):
        """Create clean inline keyboard with Approve and Reject buttons for trade proposals."""
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup

        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("Approve (Execute)", callback_data=f"confirm:{analysis_id}"),
                    InlineKeyboardButton("Reject (Skip)", callback_data=f"reject:{analysis_id}"),
                ]
            ]
        )


def get_notifier() -> AgentNotifier:
    """Helper factory function to get an AgentNotifier instance."""
    return AgentNotifier()


__all__ = [
    "AgentNotifier",
    "get_notifier",
]
