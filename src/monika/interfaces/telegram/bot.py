# ==============================================================================
# File: interfaces/telegram/bot.py
# ==============================================================================

"""
Telegram Bot Interface for Monika.
Main coordinator running commands, voice notes, media processing, interactive callbacks,
and background notification queues with unbypassable administrative security gates.
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
import os
import re
import socket
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import Conflict, InvalidToken, NetworkError, TimedOut
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    TypeHandler,
    filters,
)
from monika.interfaces.telegram.base import _TelegramBotMixinBase
from monika.interfaces.telegram.chat_agent import ChatAgent
from monika.interfaces.telegram.command_router import CommandRouter
from monika.interfaces.telegram.formatters.text_builders import TelegramFormatterMixin
from monika.interfaces.telegram.handlers.admin_commands import TelegramAdminCommandsMixin
from monika.interfaces.telegram.handlers.callback_handler import TelegramCallbackHandlerMixin
from monika.interfaces.telegram.handlers.market_commands import TelegramMarketCommandsMixin
from monika.interfaces.telegram.handlers.media_handlers import TelegramMediaHandlerMixin
from monika.interfaces.telegram.handlers.system_commands import TelegramSystemCommandsMixin
from monika.interfaces.telegram.handlers.trading_commands import TelegramTradingCommandsMixin
from monika.interfaces.telegram.sanitizer import sanitize_telegram_html
from monika.interfaces.telegram.topic_manager import TopicManager
from monika.interfaces.telegram.voice_handler import VoiceHandler

logger = logging.getLogger(__name__)


class IgnoreNetworkErrorFilter(logging.Filter):
    def filter(self, record):
        if record.exc_info:
            err_type = str(record.exc_info[0])
            err_msg = str(record.exc_info[1])
            if "NetworkError" in err_type or "Bad Gateway" in err_msg:
                return False
        return True


# Suppress raw traceback dump on transient upstream network hiccups from Updater
logging.getLogger("telegram.ext.Updater").addFilter(IgnoreNetworkErrorFilter())


class _BoundedChatAgentsDict(dict):
    """Limits the number of concurrent ChatAgent instances in memory to prevent RAM exhaustion."""

    def __init__(self, maxsize: int = 100, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.maxsize = maxsize

    def __setitem__(self, key: Any, value: Any) -> None:
        if key not in self and len(self) >= self.maxsize:
            oldest_key = next(iter(self))
            self.pop(oldest_key, None)
        super().__setitem__(key, value)


class _PollingBotProxy:
    """Lightweight proxy for updater.bot that intercepts get_updates to detect network recovery."""

    def __init__(self, real_bot: Any, on_poll_success: Optional[Callable[[], None]] = None) -> None:
        self._real_bot = real_bot
        self._on_poll_success = on_poll_success

    async def get_updates(self, *args: Any, **kwargs: Any) -> Any:
        updates = await self._real_bot.get_updates(*args, **kwargs)
        if self._on_poll_success:
            try:
                self._on_poll_success()
            except Exception as e:
                logger.debug(f"[TelegramBot] on_poll_success error: {e}")
        return updates

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real_bot, name)


class TelegramBot(
    TelegramFormatterMixin,
    TelegramCallbackHandlerMixin,
    TelegramMediaHandlerMixin,
    TelegramTradingCommandsMixin,
    TelegramMarketCommandsMixin,
    TelegramSystemCommandsMixin,
    TelegramAdminCommandsMixin,
):
    """
    Main Telegram Bot Controller.
    Composes formatters, command handlers, and media/callback mixins into a single coherent interface.
    """

    def __init__(
        self,
        settings: dict,
        execution_service=None,
        cycle_scheduler=None,
    ):
        self.settings = settings
        self.execution_service = execution_service
        self.cycle_scheduler = cycle_scheduler
        self._activity_log: Optional[Any] = None
        self.task_registry: Optional[Any] = None

        self.token = os.getenv("TELEGRAM_BOT_TOKEN", "")
        self.admin_chat_id = int(os.getenv("TELEGRAM_ADMIN_CHAT_ID", 0) or 0)

        # Parse allowed users whitelist
        raw_allowed = os.getenv("TELEGRAM_ALLOWED_USERS", "")
        self.allowed_user_ids: set[int] = set()
        if raw_allowed.strip():
            for uid in raw_allowed.split(","):
                uid = uid.strip()
                if uid.isdigit() or (uid.startswith("-") and uid[1:].isdigit()):
                    self.allowed_user_ids.add(int(uid))
        if self.admin_chat_id:
            self.allowed_user_ids.add(self.admin_chat_id)

        # Per-user ChatAgent instances (lazy init)
        from monika.interfaces.telegram.chat_agent import ChatAgent
        from monika.interfaces.telegram.topic_manager import TopicManager
        from monika.interfaces.telegram.voice_handler import VoiceHandler

        self._chat_agents: dict[Any, ChatAgent] = _BoundedChatAgentsDict(maxsize=100)
        self.topic_manager = TopicManager()
        self.voice_handler = VoiceHandler(bot=self, settings=self.settings)

        from monika.interfaces.telegram.command_router import CommandRouter

        self._router = CommandRouter(
            admin_chat_id=self.admin_chat_id,
            allowed_user_ids=self.allowed_user_ids,
        )

        self._is_running: bool = False
        self._stop_event: asyncio.Event = asyncio.Event()
        self._outbound_queue: asyncio.Queue = asyncio.Queue(maxsize=1000)
        self._outbound_worker_task: Optional[asyncio.Task] = None
        self._last_send_global: float = 0.0
        self._last_send_per_chat: dict[int, float] = {}
        self._offline_queue_file: str = os.path.join("data", "telegram_offline_queue.jsonl")
        self._offline_flush_lock: asyncio.Lock = asyncio.Lock()
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self._consecutive_network_errors: int = 0

        if not self.token or self.token.startswith("your_"):
            logger.warning("TELEGRAM_BOT_TOKEN not set — bot will not connect")
            self._app = None
        else:
            tg_cfg = (self.settings or {}).get("telegram", {})
            proxy_url = os.getenv("TELEGRAM_PROXY") or tg_cfg.get("proxy_url")
            connect_timeout = float(tg_cfg.get("connect_timeout", 15.0))
            read_timeout = float(tg_cfg.get("read_timeout", 30.0))
            write_timeout = float(tg_cfg.get("write_timeout", 20.0))
            pool_timeout = float(tg_cfg.get("pool_timeout", 5.0))
            get_updates_read_timeout = float(tg_cfg.get("get_updates_read_timeout", 30.0))

            # Configure TCP socket keep-alive to prevent silent NAT/firewall drops during idle long-polling
            sock_opts: list[Any] = [(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)]
            if hasattr(socket, "TCP_KEEPIDLE"):
                sock_opts.append((socket.IPPROTO_TCP, socket.TCP_KEEPIDLE, 15))
            if hasattr(socket, "TCP_KEEPINTVL"):
                sock_opts.append((socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, 5))
            if hasattr(socket, "TCP_KEEPCNT"):
                sock_opts.append((socket.IPPROTO_TCP, socket.TCP_KEEPCNT, 3))

            builder = (
                ApplicationBuilder()
                .token(self.token)
                .connect_timeout(connect_timeout)
                .read_timeout(read_timeout)
                .write_timeout(write_timeout)
                .pool_timeout(pool_timeout)
                .get_updates_connect_timeout(connect_timeout)
                .get_updates_read_timeout(get_updates_read_timeout)
                .get_updates_write_timeout(write_timeout)
                .connection_pool_size(100)
                .socket_options(sock_opts)
                .get_updates_socket_options(sock_opts)
            )
            if proxy_url:
                builder = builder.proxy(proxy_url).get_updates_proxy(proxy_url)
                logger.info(f"[TelegramBot] Routing Telegram traffic via configured proxy: {proxy_url}")

            self._app = builder.build()
            if self._app and getattr(self._app, "updater", None) and hasattr(self._app.updater, "bot"):
                self._app.updater.bot = _PollingBotProxy(self._app.updater.bot, on_poll_success=self._on_poll_success)
            self._register_handlers()

    @property
    def is_running(self) -> bool:
        """Returns True if TelegramBot polling loop is active."""
        return self._is_running and self._app is not None

    # ------------------------------------------------------------------
    # Startup
    # ------------------------------------------------------------------

    def _register_handlers(self) -> None:
        app = self._app
        if not app:
            return
        # Global update hook (group -1) to track connection recovery
        app.add_handler(TypeHandler(Update, self._on_any_update), group=-1)
        # Direct commands
        app.add_handler(CommandHandler("start", self._cmd_start))
        app.add_handler(CommandHandler("help", self._cmd_help))
        app.add_handler(CommandHandler("status", self._cmd_status))
        app.add_handler(CommandHandler("positions", self._cmd_positions))
        app.add_handler(CommandHandler("brief", self._cmd_brief))
        app.add_handler(CommandHandler("analysis", self._cmd_analysis))
        app.add_handler(CommandHandler("pipeline", self._cmd_pipeline))
        app.add_handler(CommandHandler("history", self._cmd_history))
        app.add_handler(CommandHandler("risk", self._cmd_risk))
        app.add_handler(CommandHandler("vix", self._cmd_vix))
        app.add_handler(CommandHandler("tokens", self._cmd_tokens))
        app.add_handler(CommandHandler("report", self._cmd_report))
        app.add_handler(CommandHandler("tearsheet", self._cmd_tearsheet))
        app.add_handler(CommandHandler("stats", self._cmd_stats))
        app.add_handler(CommandHandler("cost", self._cmd_cost))
        app.add_handler(CommandHandler("credits", self._cmd_credits))
        app.add_handler(CommandHandler("edge", self._cmd_edge))
        app.add_handler(CommandHandler("calibration", self._cmd_calibration))
        app.add_handler(CommandHandler("intel", self._cmd_intel))
        app.add_handler(CommandHandler("archive_intel", self._cmd_archive_intel))
        app.add_handler(CommandHandler("regime", self._cmd_regime))
        app.add_handler(CommandHandler("audit", self._cmd_audit))
        app.add_handler(CommandHandler("pause", self._cmd_pause))
        app.add_handler(CommandHandler("resume", self._cmd_resume))
        app.add_handler(CommandHandler("suspend", self._cmd_suspend))
        app.add_handler(CommandHandler("unsuspend", self._cmd_unsuspend))
        app.add_handler(CommandHandler("kill", self._cmd_kill))
        app.add_handler(CommandHandler("emergency", self._cmd_emergency))
        app.add_handler(CommandHandler("close", self._cmd_close))
        app.add_handler(CommandHandler("closeall", self._cmd_closeall))
        app.add_handler(CommandHandler("override", self._cmd_override))
        app.add_handler(CommandHandler("run", self._cmd_run))
        app.add_handler(CommandHandler("backtest", self._cmd_backtest))
        app.add_handler(CommandHandler("approve", self._cmd_approve))
        app.add_handler(CommandHandler("reject", self._cmd_reject))
        app.add_handler(CommandHandler("steer", self._cmd_steer))
        app.add_handler(CommandHandler("interrupt", self._cmd_interrupt))
        app.add_handler(CommandHandler("resume_proposals", self._cmd_resume_proposals))
        app.add_handler(CommandHandler("calendar", self._cmd_calendar))
        app.add_handler(CommandHandler("skills", self._cmd_skills))
        app.add_handler(CommandHandler("plugins", self._cmd_plugins))
        app.add_handler(CommandHandler("plugin_catalog", self._cmd_plugin_catalog))
        app.add_handler(CommandHandler("plugin_install", self._cmd_plugin_install))
        app.add_handler(CommandHandler("plugin_uninstall", self._cmd_plugin_uninstall))
        app.add_handler(CommandHandler("plugin_toggle", self._cmd_plugin_toggle))
        app.add_handler(CommandHandler("memory", self._cmd_memory))
        app.add_handler(CommandHandler("strategies", self._cmd_strategies))
        app.add_handler(CommandHandler("profile", self._cmd_profile))
        app.add_handler(CommandHandler("risk_deep", self._cmd_risk_deep))
        app.add_handler(CommandHandler("approvals", self._cmd_approvals))
        app.add_handler(CommandHandler("trailing", self._cmd_trailing))
        app.add_handler(CommandHandler("reconcile", self._cmd_reconcile))
        app.add_handler(CommandHandler("fedwatch", self._cmd_fedwatch))
        app.add_handler(CommandHandler("yields", self._cmd_yields))
        app.add_handler(CommandHandler("macro_weekly", self._cmd_macro_weekly))
        app.add_handler(CommandHandler("weekly_macro", self._cmd_macro_weekly))
        app.add_handler(CommandHandler("fear_greed", self._cmd_fear_greed))
        app.add_handler(CommandHandler("cot", self._cmd_cot))
        app.add_handler(CommandHandler("playbooks", self._cmd_playbooks))
        app.add_handler(CommandHandler("rollback", self._cmd_rollback))
        app.add_handler(CommandHandler("crystallized", self._cmd_crystallized))
        app.add_handler(CommandHandler("cron", self._cmd_cron))
        app.add_handler(CommandHandler("counterfactual", self._cmd_counterfactual))
        app.add_handler(CommandHandler("chronicle", self._cmd_chronicle))
        app.add_handler(CommandHandler("monte_carlo", self._cmd_monte_carlo))
        app.add_handler(CommandHandler("montecarlo", self._cmd_monte_carlo))
        app.add_handler(CommandHandler("export_chat", self._cmd_export_chat))
        app.add_handler(CommandHandler("export", self._cmd_export_chat))
        app.add_handler(CommandHandler("undo", self._cmd_undo))
        app.add_handler(CommandHandler("reset", self._cmd_reset))
        app.add_handler(CommandHandler("clear_session", self._cmd_reset))
        app.add_handler(CommandHandler("new", self._cmd_reset))
        app.add_handler(CommandHandler("backup", self._cmd_backup))
        app.add_handler(CommandHandler("stress_test", self._cmd_stress_test))
        app.add_handler(CommandHandler("stresstest", self._cmd_stress_test))
        app.add_handler(CommandHandler("model", self._cmd_model))
        app.add_handler(CommandHandler("pair", self._cmd_pair))
        app.add_handler(CommandHandler("cancel", self._cmd_cancel))
        app.add_handler(CommandHandler("account", self._cmd_account))
        app.add_handler(CommandHandler("tasks", self._cmd_tasks))
        app.add_handler(CommandHandler("debate", self._cmd_debate))
        app.add_handler(CommandHandler("chart", self._cmd_chart))
        app.add_handler(CommandHandler("smc", self._cmd_smc))
        app.add_handler(CommandHandler("orders", self._cmd_orders))
        app.add_handler(CommandHandler("factors", self._cmd_factors))
        app.add_handler(CommandHandler("alpha", self._cmd_alpha))
        # Model override commands → routed to chat with prefix intact
        for cmd in ("fast", "quick", "medium", "mid", "analyze", "analisis", "research"):
            app.add_handler(CommandHandler(cmd, self._handle_chat))
        # Callback queries (inline keyboards)
        app.add_handler(CallbackQueryHandler(self._handle_callback))
        # Free-text → AI chat
        app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, self._handle_chat))
        # Photo / Image Vision → AI chat
        app.add_handler(MessageHandler(filters.PHOTO, self._handle_photo))
        # Document (PDF) auto-extraction → AI chat
        app.add_handler(MessageHandler(filters.Document.ALL, self._handle_document))
        # Voice memo & audio transcription
        if hasattr(self, "voice_handler") and self.voice_handler:
            app.add_handler(MessageHandler(filters.VOICE | filters.AUDIO, self.voice_handler.handle_voice))
        # Unknown slash command fallback with fuzzy suggestion
        app.add_handler(MessageHandler(filters.COMMAND, self._handle_unknown_command))
        # Centralized error handler
        app.add_error_handler(self._on_telegram_error)

    def _on_poll_success(self) -> None:
        """Callback invoked by _MonitoredExtBot on each successful get_updates polling cycle."""
        if self._consecutive_network_errors > 0:
            logger.info(
                f"[TelegramBot] Telegram API connection recovered successfully after "
                f"{self._consecutive_network_errors} network blips."
            )
            self._consecutive_network_errors = 0
            if self._is_running:
                task = asyncio.create_task(self._flush_offline_queue())
                self._background_tasks.add(task)
                task.add_done_callback(self._background_tasks.discard)

    async def _on_any_update(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Global interceptor to detect and log network recovery when polling resumes."""
        self._on_poll_success()

    async def _on_telegram_error(self, update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Centralized Telegram error handler with Conflict backoff recovery and tiered logging."""
        error = context.error
        if error is None:
            return
        try:
            from telegram.error import Conflict, NetworkError, TimedOut

            if isinstance(error, Conflict):
                logger.warning(
                    f"[TelegramBot] Conflict detected (another instance running with same token): {error}. "
                    "Backing off for 15 seconds to prevent polling churn."
                )
                await asyncio.sleep(15.0)
                return
            elif isinstance(error, (NetworkError, TimedOut)):
                self._consecutive_network_errors += 1
                if self._consecutive_network_errors in (3, 10, 25, 50) or (
                    self._consecutive_network_errors > 50 and self._consecutive_network_errors % 50 == 0
                ):
                    logger.warning(
                        f"[TelegramBot] Telegram API connection unreachable (consecutive failures: "
                        f"{self._consecutive_network_errors}, reason: {error}). Polling retry loop is active."
                    )
                else:
                    logger.debug(
                        f"[TelegramBot] Transient network/timeout error (attempt #{self._consecutive_network_errors}): {error}"
                    )
                return
        except Exception:
            pass
        logger.error(f"[TelegramBot] Unhandled error: {error}", exc_info=error)

    async def start(self) -> None:
        """Memulai polling Telegram dengan connection retry loop yang tangguh (blocking)."""
        if not self._app:
            logger.warning("Telegram bot not started — token missing.")
            if not hasattr(self, "_stop_event"):
                self._stop_event = asyncio.Event()
            await self._stop_event.wait()
            return

        if not hasattr(self, "_stop_event"):
            self._stop_event = asyncio.Event()
        else:
            self._stop_event.clear()

        consecutive_connect_errors = 0
        backoff = 2.0
        max_backoff = 30.0

        try:
            while not self._stop_event.is_set():
                try:
                    logger.info("Connecting to Telegram Bot (polling)...")
                    if getattr(self._app, "_initialized", False) is not True:
                        await self._app.initialize()

                    if getattr(self._app, "running", False) is not True:
                        await self._app.start()

                    updater = getattr(self._app, "updater", None)
                    if updater is not None and getattr(updater, "running", False) is not True:

                        def _error_cb(exc: Any) -> None:
                            if self._app:
                                self._app.create_task(self._app.process_error(error=exc, update=None))

                        await updater.start_polling(
                            allowed_updates=["message", "callback_query"],
                            drop_pending_updates=False,
                            error_callback=_error_cb,
                            bootstrap_retries=5,
                        )

                    try:
                        from telegram import BotCommand

                        commands = [
                            BotCommand("status", "Show agent and portfolio status"),
                            BotCommand("positions", "List open trading positions"),
                            BotCommand("brief", "Latest market intelligence macro brief"),
                            BotCommand("edge", "Statistical edge and win rate assessment"),
                            BotCommand("risk", "Current risk state and limits"),
                            BotCommand("vix", "CBOE VIX volatility gauge"),
                            BotCommand("history", "Recent trade history"),
                            BotCommand("help", "Help and command manual"),
                        ]
                        await self._app.bot.set_my_commands(commands)
                    except Exception as e:
                        logger.debug(f"Failed to set bot commands: {e}")

                    self._is_running = True
                    if consecutive_connect_errors > 0:
                        logger.info(
                            f"[TelegramBot] Telegram API connection established successfully after {consecutive_connect_errors} retry attempts."
                        )
                        consecutive_connect_errors = 0
                        backoff = 2.0

                    self._outbound_worker_task = asyncio.create_task(self._process_outbound_queue())
                    await self._flush_offline_queue()
                    logger.info(f"Telegram Bot online. Admin: {self.admin_chat_id}")

                    # Block cleanly on stop event until stopped or cancelled
                    await self._stop_event.wait()
                    break

                except InvalidToken as it:
                    logger.critical(f"[TelegramBot] Permanent token rejection: {it}. Aborting startup.")
                    raise
                except (NetworkError, TimedOut) as ne:
                    consecutive_connect_errors += 1
                    if self._stop_event.is_set():
                        break

                    if consecutive_connect_errors in (1, 2):
                        logger.warning(
                            f"[TelegramBot] Transient network error during startup: {ne}. Retrying in {backoff:.1f}s..."
                        )
                    else:
                        logger.warning(
                            f"[TelegramBot] Telegram API unreachable ({consecutive_connect_errors} attempts: {ne}). "
                            f"Retrying in {backoff:.1f}s..."
                        )

                    # Clean up partially initialized resources before next connection attempt
                    try:
                        if self._app:
                            updater = getattr(self._app, "updater", None)
                            if updater and getattr(updater, "running", False):
                                await updater.stop()
                            if getattr(self._app, "running", False):
                                await self._app.stop()
                            await self._app.shutdown()
                    except Exception as cleanup_err:
                        logger.debug(f"Intermediate cleanup note: {cleanup_err}")

                    try:
                        await asyncio.wait_for(self._stop_event.wait(), timeout=backoff)
                    except asyncio.TimeoutError:
                        pass
                    backoff = min(backoff * 1.5, max_backoff)

        except asyncio.CancelledError:
            logger.info("Stopping Telegram Bot...")
        finally:
            self._is_running = False
            if self._outbound_worker_task and not self._outbound_worker_task.done():
                self._outbound_worker_task.cancel()
                try:
                    await self._outbound_worker_task
                except asyncio.CancelledError, Exception:
                    pass
            if self._app:
                try:
                    updater = getattr(self._app, "updater", None)
                    if updater and getattr(updater, "running", False):
                        await updater.stop()
                    if getattr(self._app, "running", False):
                        await self._app.stop()
                    await self._app.shutdown()
                except Exception as e:
                    logger.debug(f"Telegram bot shutdown cleanup: {e}")

    async def stop(self) -> None:
        """Stop the telegram bot application cleanly."""
        self._is_running = False
        if hasattr(self, "_stop_event") and self._stop_event:
            self._stop_event.set()
        if self._outbound_worker_task and not self._outbound_worker_task.done():
            self._outbound_worker_task.cancel()
            try:
                await self._outbound_worker_task
            except asyncio.CancelledError, Exception:
                pass
        if self._app:
            try:
                updater = getattr(self._app, "updater", None)
                if updater and getattr(updater, "running", False):
                    await updater.stop()
                if getattr(self._app, "running", False):
                    await self._app.stop()
                await self._app.shutdown()
            except Exception as e:
                logger.debug(f"Telegram bot stop cleanup: {e}")

    async def _process_outbound_queue(self) -> None:
        """Background worker consuming outbound queue with token-bucket rate limiter and RetryAfter backoff."""
        from telegram.error import NetworkError, RetryAfter, TimedOut

        while self._is_running:
            try:
                item = await self._outbound_queue.get()
            except asyncio.CancelledError:
                break
            except Exception:
                await asyncio.sleep(0.1)
                continue

            chat_id = item.get("chat_id")
            text = item.get("text", "")
            raw_text = item.get("raw_text", text)
            parse_mode = item.get("parse_mode")
            extra_kwargs = item.get("extra_kwargs", {})
            is_critical = item.get("is_critical", False)

            # Global rate limit: 25 msgs/sec -> min interval 0.04s
            now = time.time()
            global_delta = now - self._last_send_global
            if global_delta < 0.04:
                await asyncio.sleep(0.04 - global_delta)

            # Per-chat rate limit: 1 msg/sec -> min interval 1.0s (bypassed for critical alerts)
            if chat_id is not None and not is_critical:
                chat_delta = time.time() - self._last_send_per_chat.get(chat_id, 0.0)
                if chat_delta < 1.0:
                    await asyncio.sleep(1.0 - chat_delta)

            try:
                if self._app and self._app.bot and chat_id is not None:
                    await self._app.bot.send_message(
                        chat_id=chat_id,
                        text=text,
                        parse_mode=parse_mode,
                        **extra_kwargs,
                    )
                    self._last_send_global = time.time()
                    self._last_send_per_chat[chat_id] = time.time()
            except RetryAfter as ra:
                raw_retry = getattr(ra, "retry_after", 1.0)
                if isinstance(raw_retry, timedelta):
                    retry_seconds = float(raw_retry.total_seconds())
                else:
                    try:
                        retry_seconds = float(raw_retry)
                    except TypeError, ValueError:
                        retry_seconds = 1.0
                logger.warning(f"[TelegramOutbound] FloodControl RetryAfter({retry_seconds}s). Pausing queue...")
                if is_critical:
                    self._save_to_offline_buffer(item)
                await asyncio.sleep(retry_seconds + 0.1)
                if not is_critical:
                    try:
                        self._outbound_queue.put_nowait(item)
                    except asyncio.QueueFull:
                        logger.warning("[TelegramOutbound] Queue full during FloodControl requeue; dropping item.")
            except (TimedOut, NetworkError) as net_err:
                if is_critical:
                    logger.warning(
                        f"[TelegramOutbound] Network error sending critical alert to {chat_id}: {net_err}. "
                        "Persisting to offline disk buffer."
                    )
                    self._save_to_offline_buffer(item)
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
                            await self._outbound_queue.put(item)
                        except Exception as q_err:
                            logger.error(f"[TelegramOutbound] Failed to re-queue item: {q_err}")
                    else:
                        logger.error(
                            f"[TelegramOutbound] Failed to send message to {chat_id} after {retry_count - 1} retries: {net_err}"
                        )
            except Exception as send_err:
                if "can't parse entities" in str(send_err).lower() or "parsing entity" in str(send_err).lower():
                    try:
                        if self._app and self._app.bot and chat_id is not None:
                            await self._app.bot.send_message(
                                chat_id=chat_id,
                                text=raw_text,
                                parse_mode=None,
                                **extra_kwargs,
                            )
                            self._last_send_global = time.time()
                            self._last_send_per_chat[chat_id] = time.time()
                    except Exception as plain_err:
                        logger.error(f"[TelegramOutbound] Plain text retry failed: {plain_err}")
                        if is_critical:
                            self._save_to_offline_buffer(item)
                else:
                    logger.error(f"[TelegramOutbound] Failed to send message to {chat_id}: {send_err}")
                    if is_critical:
                        self._save_to_offline_buffer(item)
            finally:
                self._outbound_queue.task_done()

    def _save_to_offline_buffer(self, item: dict) -> None:
        """Persist unsent critical alerts to disk buffer during network drop."""
        try:
            os.makedirs(os.path.dirname(self._offline_queue_file), exist_ok=True)
            with open(self._offline_queue_file, "a", encoding="utf-8") as f:
                f.write(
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
            logger.critical(f"[TelegramOutbound] Critical alert saved to offline buffer ({self._offline_queue_file})")
        except Exception as disk_err:
            logger.error(f"[TelegramOutbound] Failed to write offline buffer: {disk_err}")

    async def _flush_offline_queue(self) -> None:
        """Drain and send cached offline alerts once Telegram connection restores."""
        if not hasattr(self, "_offline_flush_lock"):
            self._offline_flush_lock = asyncio.Lock()

        async with self._offline_flush_lock:
            if not os.path.exists(self._offline_queue_file):
                return
            try:
                with open(self._offline_queue_file, "r", encoding="utf-8") as f:
                    lines = [line.strip() for line in f if line.strip()]
                if not lines:
                    return
                logger.info(f"[TelegramOutbound] Flushing {len(lines)} offline buffered messages...")
                for line in lines:
                    try:
                        entry = json.loads(line)
                        await self._outbound_queue.put(
                            {
                                "chat_id": entry.get("chat_id") or self.admin_chat_id,
                                "text": f"⚠️ [RECOVERED OFFLINE ALERT - {entry.get('timestamp')}]\n\n{entry.get('text')}",
                                "raw_text": entry.get("text"),
                                "parse_mode": None,
                                "is_critical": False,
                            }
                        )
                    except Exception:
                        pass
                os.remove(self._offline_queue_file)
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
        """Mengirim pesan notifikasi ke admin atau chat spesifik melalui outbound queue."""
        target_chat_id = chat_id or self.admin_chat_id
        critical_alert = is_critical or any(
            k in text for k in ("RiskGate", "KILL", "DARURAT", "EMERGENCY", "Breach", "Liquidation", "DRAWDOW")
        )
        if not self._app or not target_chat_id or not self._is_running:
            if critical_alert and target_chat_id:
                self._save_to_offline_buffer(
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
        chunks = self._chunk_text(text, max_len=4000, sanitize_format=False, is_html=is_html)

        for chunk in chunks:
            if not self._is_running:
                return
            extra_kwargs = {}
            if message_thread_id is not None:
                extra_kwargs["message_thread_id"] = message_thread_id
            formatted_chunk = sanitize_telegram_html(chunk) if parse_mode == ParseMode.HTML else chunk

            if (
                hasattr(self, "_outbound_queue")
                and self._outbound_queue is not None
                and self._outbound_worker_task is not None
                and not self._outbound_worker_task.done()
            ):
                payload = {
                    "chat_id": target_chat_id,
                    "text": formatted_chunk,
                    "raw_text": chunk,
                    "parse_mode": parse_mode,
                    "extra_kwargs": extra_kwargs,
                    "is_critical": critical_alert,
                }
                try:
                    self._outbound_queue.put_nowait(payload)
                except asyncio.QueueFull:
                    if critical_alert:
                        self._save_to_offline_buffer(payload)
                        logger.warning("[TelegramOutbound] Queue full; critical alert diverted to offline disk buffer.")
                    else:
                        logger.warning("[TelegramOutbound] Queue full (maxsize=1000); dropping non-critical alert.")
            else:
                try:
                    await self._app.bot.send_message(
                        chat_id=target_chat_id,
                        text=formatted_chunk,
                        parse_mode=parse_mode,
                        **extra_kwargs,
                    )
                except Exception as e:
                    logger.warning(f"Direct send notification failed: {e}")
                    if critical_alert:
                        self._save_to_offline_buffer(
                            {
                                "chat_id": target_chat_id,
                                "text": formatted_chunk,
                                "raw_text": chunk,
                                "parse_mode": parse_mode,
                            }
                        )

    async def request_fallback_consent(self, prompt_text: str, tg_event: asyncio.Event, tg_result: dict) -> None:
        """Mengirim notifikasi inline keyboard untuk fallback consent ke admin."""
        if not self._app or not self.admin_chat_id:
            return

        import uuid

        from telegram import InlineKeyboardButton, InlineKeyboardMarkup

        fallback_id = str(uuid.uuid4())[:8]

        # Simpan state untuk di-resolve oleh _handle_callback
        if not hasattr(self, "_fallback_events"):
            self._fallback_events = {}
            self._fallback_results = {}

        self._fallback_events[fallback_id] = tg_event
        self._fallback_results[fallback_id] = tg_result

        keyboard = [
            [InlineKeyboardButton("[ SATU SIKLUS ]", callback_data=f"fallback:once:{fallback_id}")],
            [InlineKeyboardButton("[ SETERUSNYA ]", callback_data=f"fallback:always:{fallback_id}")],
            [InlineKeyboardButton("[ TOLAK ]", callback_data=f"fallback:reject:{fallback_id}")],
        ]

        try:
            await self._app.bot.send_message(
                chat_id=self.admin_chat_id,
                text=f"[ PERINGATAN: FALLBACK DIPERLUKAN ]\n\n{prompt_text}",
                reply_markup=InlineKeyboardMarkup(keyboard),
                parse_mode=ParseMode.MARKDOWN,
            )
        except Exception as e:
            logger.error(f"Fallback consent prompt failed: {e}")

    def _is_authorized(self, update: Update) -> bool:
        if not update.effective_user:
            return False
        return self._router.is_authorized(update.effective_user.id)

    def _is_admin(self, update: Update) -> bool:
        if not update.effective_user:
            return False
        return self._router.is_admin(update.effective_user.id)

    async def _reject_unauthorized(self, update: Update) -> None:
        # Silent drop — don't reveal bot existence to unauthorized users
        user_id = update.effective_user.id if update.effective_user else "unknown"
        logger.warning(f"Unauthorized: user_id={user_id}")

    async def _reject_non_admin(self, update: Update) -> None:
        if update.message:
            await update.message.reply_text("[AKSES DITOLAK] Perintah ini hanya untuk admin.")
        elif update.effective_message:
            await update.effective_message.reply_text("[AKSES DITOLAK] Perintah ini hanya untuk admin.")

    async def _handle_unknown_command(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        """Handle unrecognized slash commands with fuzzy matching and recommendations."""
        if not update.message or not update.message.text:
            return
        if not self._is_authorized(update):
            return await self._reject_unauthorized(update)

        raw_cmd = update.message.text.split()[0].lstrip("/")
        from monika.interfaces.telegram.fuzzy_router import FuzzyCommandRouter

        router = FuzzyCommandRouter()
        matched_def, suggestions = router.resolve(raw_cmd)

        if matched_def:
            keyboard = [
                [InlineKeyboardButton(f"▶ Run /{matched_def.command}", callback_data=f"cmd:{matched_def.command}")]
            ]
            await update.message.reply_text(
                f"[?] Unknown command `/{raw_cmd}`.\n\nDid you mean: *{matched_def.usage}*?\n_{matched_def.description}_",
                parse_mode=ParseMode.MARKDOWN,
                reply_markup=InlineKeyboardMarkup(keyboard),
            )
        elif suggestions:
            suggest_str = ", ".join(f"`{s}`" for s in suggestions)
            keyboard = [[InlineKeyboardButton(s, callback_data=f"cmd:{s.lstrip('/')}") for s in suggestions[:3]]]
            await update.message.reply_text(
                f"[?] Unknown command `/{raw_cmd}`.\n\nDid you mean: {suggest_str}?\nType `/help` to see all available commands.",
                parse_mode=ParseMode.MARKDOWN,
                reply_markup=InlineKeyboardMarkup(keyboard),
            )
        else:
            await update.message.reply_text(
                f"[?] Unknown command `/{raw_cmd}`. Type `/help` to see all available commands.",
                parse_mode=ParseMode.MARKDOWN,
            )

    async def _monitor_pending_expiry(self, msg: Any, action_id: str, agent: Any, timeout: float = 90.0) -> None:
        """Monitors pending action expiration and revokes inline keyboard after timeout."""
        try:
            await asyncio.sleep(timeout)
            if agent is None:
                try:
                    await msg.edit_text(
                        f"⏱️ <b>[EXPIRED] Usulan Tindakan #{html.escape(str(action_id))}</b>\n\n"
                        "<i>Batas waktu konfirmasi telah berakhir. Keyboard dicabut demi keselamatan finansial.</i>",
                        parse_mode=ParseMode.HTML,
                        reply_markup=None,
                    )
                except Exception as edit_err:
                    logger.debug(f"[Bot] Could not edit expired voice/orphan action msg: {edit_err}")
                return

            if hasattr(agent, "expire_pending_action"):
                action = await agent.expire_pending_action(action_id)
            else:
                action = await agent.get_pending_action(action_id)
                if action and not getattr(action, "is_confirmed", False):
                    pending_map = getattr(agent, "_pending_actions", None)
                    if isinstance(pending_map, dict):
                        pending_map.pop(action_id, None)
                    del_fn = getattr(agent, "_delete_persisted_pending_action", None)
                    if callable(del_fn):
                        del_res = del_fn(action_id)
                        if asyncio.iscoroutine(del_res):
                            await del_res
                else:
                    action = None

            if action:
                try:
                    await msg.edit_text(
                        f"⏱️ <b>[EXPIRED] Usulan Tindakan #{action_id}</b>\n\n"
                        f"<s>{html.escape(action.description)}</s>\n\n"
                        f"<i>Batas waktu konfirmasi 90 detik telah berakhir. Keyboard dicabut demi keselamatan finansial.</i>",
                        parse_mode=ParseMode.HTML,
                        reply_markup=None,
                    )
                except Exception as edit_err:
                    logger.debug(f"[Bot] Could not edit expired action msg: {edit_err}")
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.debug(f"[Bot] Pending expiry monitor error: {e}")


# ---------------------------------------------------------------------------
# Backward-compat alias (used by existing main.py references)
# ---------------------------------------------------------------------------
TelegramController = TelegramBot

__all__ = ["TelegramBot", "TelegramController"]
