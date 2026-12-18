"""
Telegram Bot Application Builder, Polling Loop, and Network Recovery Lifecycle Controller.
"""

from __future__ import annotations

import asyncio
import logging
import os
import socket
from typing import Any, Callable, Optional

from telegram import Update
from telegram.error import Conflict, InvalidToken, NetworkError, TimedOut
from telegram.ext import (
    ApplicationBuilder,
    CallbackQueryHandler,
    MessageHandler,
    TypeHandler,
    filters,
)

from monika.core.primitives.async_tasks import cancel_and_await_task
from monika.interfaces.telegram.command_router import COMMAND_REGISTRY
from monika.interfaces.telegram.controllers.common import track_task

logger = logging.getLogger(__name__)


class IgnoreNetworkErrorFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if record.exc_info:
            err_type = str(record.exc_info[0])
            err_msg = str(record.exc_info[1])
            if "NetworkError" in err_type or "Bad Gateway" in err_msg:
                return False
        return True


class _PollingBotProxy:
    """Lightweight proxy for updater.bot intercepting get_updates to detect network recovery."""

    def __init__(self, real_bot: Any, on_poll_success: Optional[Callable[[], None]] = None) -> None:
        self._real_bot = real_bot
        self._on_poll_success = on_poll_success

    async def get_updates(self, *args: Any, **kwargs: Any) -> Any:
        updates = await self._real_bot.get_updates(*args, **kwargs)
        if self._on_poll_success:
            try:
                self._on_poll_success()
            except Exception as exc:
                logger.debug("Telegram poll success callback failed: %s", exc)
        return updates

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real_bot, name)


def build_ptb_application(bot: Any) -> Any:
    """Build configured python-telegram-bot Application and register handlers."""
    tg_cfg = (bot.settings or {}).get("telegram", {})
    proxy_url = os.getenv("TELEGRAM_PROXY") or tg_cfg.get("proxy_url")
    connect_timeout = float(tg_cfg.get("connect_timeout", 15.0))
    read_timeout = float(tg_cfg.get("read_timeout", 30.0))
    write_timeout = float(tg_cfg.get("write_timeout", 20.0))
    pool_timeout = float(tg_cfg.get("pool_timeout", 5.0))
    get_updates_read_timeout = float(tg_cfg.get("get_updates_read_timeout", 30.0))

    sock_opts: list[Any] = [(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)]
    if hasattr(socket, "TCP_KEEPIDLE"):
        sock_opts.append((socket.IPPROTO_TCP, socket.TCP_KEEPIDLE, 15))
    if hasattr(socket, "TCP_KEEPINTVL"):
        sock_opts.append((socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, 5))
    if hasattr(socket, "TCP_KEEPCNT"):
        sock_opts.append((socket.IPPROTO_TCP, socket.TCP_KEEPCNT, 3))

    import sys

    bot_mod = sys.modules.get("monika.interfaces.telegram.bot")
    builder_cls = (
        getattr(bot_mod, "ApplicationBuilder", ApplicationBuilder) if bot_mod is not None else ApplicationBuilder
    )
    builder = (
        builder_cls()
        .token(bot.token)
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

    app = builder.build()
    updater = getattr(app, "updater", None) if app else None
    if updater is not None and getattr(updater, "bot", None) is not None:
        setattr(updater, "bot", _PollingBotProxy(updater.bot, on_poll_success=bot._on_poll_success))
    if app:
        app.add_handler(TypeHandler(Update, bot._on_any_update), group=-1)
        bot._app = app
        if hasattr(bot, "_register_handlers"):
            bot._register_handlers()
        else:
            COMMAND_REGISTRY.register_ptb_handlers(app, bot)
        app.add_handler(CallbackQueryHandler(bot._handle_callback))
        app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, bot._handle_chat))
        app.add_handler(MessageHandler(filters.PHOTO, bot._handle_photo))
        app.add_handler(MessageHandler(filters.Document.ALL, bot._handle_document))
        if hasattr(bot, "voice_handler") and bot.voice_handler:
            app.add_handler(MessageHandler(filters.VOICE | filters.AUDIO, bot.voice_handler.handle_voice))
        app.add_handler(MessageHandler(filters.COMMAND, bot._handle_unknown_command))
        app.add_error_handler(bot._on_telegram_error)
    return app


async def handle_telegram_error(bot: Any, error: Optional[BaseException], bot_logger: logging.Logger) -> None:
    if error is None:
        return
    if isinstance(error, Conflict):
        bot_logger.warning(f"[TelegramBot] Conflict detected: {error}. Backing off 15s.")
        await asyncio.sleep(15.0)
        return
    if isinstance(error, (NetworkError, TimedOut)):
        bot._consecutive_network_errors += 1
        if bot._consecutive_network_errors in (3, 10, 25, 50) or (
            bot._consecutive_network_errors > 50 and bot._consecutive_network_errors % 50 == 0
        ):
            bot_logger.warning(
                f"[TelegramBot] Telegram API connection unreachable (consecutive failures: "
                f"{bot._consecutive_network_errors}, reason: {error}). Polling retry loop is active."
            )
        else:
            bot_logger.debug(f"[TelegramBot] Transient network error #{bot._consecutive_network_errors}: {error}")
        return
    bot_logger.error(f"[TelegramBot] Unhandled error: {error}", exc_info=error)


def _is_polling_enabled(bot: Any) -> bool:
    explicit = getattr(bot, "polling_enabled", None)
    if explicit is not None:
        return bool(explicit)
    settings = getattr(bot, "settings", None)
    if isinstance(settings, dict):
        tg_cfg = settings.get("telegram")
        if isinstance(tg_cfg, dict) and tg_cfg.get("polling_enabled") is not None:
            return bool(tg_cfg.get("polling_enabled"))
    return True


_EMERGENCY_COMMANDS = frozenset({"/kill", "/estop", "/pause", "/stop", "/cancel"})


def is_stale_non_emergency_update(
    update: Any,
    *,
    now_utc: Any = None,
    max_age_seconds: float = 300.0,
) -> bool:
    """Return True if an incoming Telegram update is stale (>max_age_seconds) and NOT an emergency stop command."""
    from datetime import datetime, timezone

    msg = getattr(update, "effective_message", None)
    if msg is None:
        return False
    text = str(getattr(msg, "text", None) or "").strip()
    cmd = text.split()[0].lower().split("@")[0] if text else ""
    if cmd in _EMERGENCY_COMMANDS:
        return False
    msg_date = getattr(msg, "date", None)
    if not isinstance(msg_date, datetime):
        return False
    ref_now = now_utc if isinstance(now_utc, datetime) else datetime.now(timezone.utc)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    msg_utc = msg_date.replace(tzinfo=timezone.utc) if msg_date.tzinfo is None else msg_date.astimezone(timezone.utc)
    return (ref_now - msg_utc).total_seconds() > max_age_seconds


async def _stale_update_guard(update: Any, _context: Any) -> None:
    if is_stale_non_emergency_update(update):
        from telegram.ext import ApplicationHandlerStop

        logging.getLogger("TradingAgent.Telegram").info(
            "[Telegram] Dropping stale (>300s) non-emergency queued update after downtime."
        )
        raise ApplicationHandlerStop


async def run_polling_lifecycle(bot: Any, bot_logger: logging.Logger) -> None:
    if not bot._app:
        bot_logger.warning("Telegram bot not started — token missing.")
        if not hasattr(bot, "_stop_event"):
            bot._stop_event = asyncio.Event()
        await bot._stop_event.wait()
        return

    if not getattr(bot, "_stale_guard_registered", False) and hasattr(bot._app, "add_handler"):
        try:
            from telegram import Update
            from telegram.ext import TypeHandler

            bot._app.add_handler(TypeHandler(Update, _stale_update_guard), group=-1)
            bot._stale_guard_registered = True
        except Exception as guard_err:
            bot_logger.debug("Telegram stale update guard registration skipped: %s", guard_err)

    if not hasattr(bot, "_stop_event"):
        bot._stop_event = asyncio.Event()
    else:
        bot._stop_event.clear()

    consecutive_connect_errors = 0
    backoff = 2.0
    polling_enabled = _is_polling_enabled(bot)
    try:
        while not bot._stop_event.is_set():
            try:
                bot_logger.info(
                    "Connecting to Telegram Bot (%s)...",
                    "polling" if polling_enabled else "outbound-only",
                )
                if getattr(bot._app, "_initialized", False) is not True:
                    await bot._app.initialize()
                if getattr(bot._app, "running", False) is not True:
                    await bot._app.start()

                updater = getattr(bot._app, "updater", None)
                if polling_enabled and updater is not None and getattr(updater, "running", False) is not True:

                    def _error_cb(exc: Any) -> None:
                        if bot._app:
                            track_task(bot, bot._app.create_task(bot._app.process_error(error=exc, update=None)))

                    await updater.start_polling(
                        allowed_updates=["message", "callback_query"],
                        drop_pending_updates=False,
                        error_callback=_error_cb,
                        bootstrap_retries=5,
                    )

                if polling_enabled:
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
                        async with asyncio.timeout(15.0):
                            await bot._app.bot.set_my_commands(commands)
                    except Exception as e:
                        bot_logger.debug(f"Failed to set bot commands: {e}")
                else:
                    bot_logger.info(
                        "[TelegramBot] Incoming polling disabled (telegram.polling_enabled=false); "
                        "outbound alerts remain active."
                    )

                bot._is_running = True
                if consecutive_connect_errors > 0:
                    bot_logger.info(
                        f"[TelegramBot] Telegram API connection established after {consecutive_connect_errors} retries."
                    )
                    consecutive_connect_errors = 0
                    backoff = 2.0

                bot._outbound_worker_task = track_task(bot, asyncio.create_task(bot._process_outbound_queue()))
                await bot._flush_offline_queue()
                bot_logger.info(f"Telegram Bot online. Admin: {bot.admin_chat_id}")
                await bot._stop_event.wait()
                break
            except InvalidToken as it:
                bot_logger.critical(f"[TelegramBot] Permanent token rejection: {it}. Aborting startup.")
                raise
            except (NetworkError, TimedOut) as ne:
                consecutive_connect_errors += 1
                if bot._stop_event.is_set():
                    break
                bot_logger.warning(
                    f"[TelegramBot] Startup network error #{consecutive_connect_errors}: {ne}. Retry in {backoff:.1f}s"
                )
                await cleanup_app_resources(bot, bot_logger)
                try:
                    await asyncio.wait_for(bot._stop_event.wait(), timeout=backoff)
                except asyncio.TimeoutError:
                    bot_logger.debug("[TelegramBot] Retry backoff %ss elapsed; retrying startup.", backoff)
                backoff = min(backoff * 1.5, 30.0)
    except asyncio.CancelledError:
        bot_logger.info("Stopping Telegram Bot...")
        raise
    finally:
        await cleanup_runtime(bot, bot_logger)


async def cleanup_app_resources(bot: Any, bot_logger: logging.Logger) -> None:
    if not bot._app:
        return
    try:
        updater = getattr(bot._app, "updater", None)
        if updater and getattr(updater, "running", False):
            await updater.stop()
        if getattr(bot._app, "running", False):
            await bot._app.stop()
        await bot._app.shutdown()
    except Exception as e:
        bot_logger.debug(f"Telegram bot app cleanup: {e}")


async def cleanup_runtime(bot: Any, bot_logger: logging.Logger) -> None:
    bot._is_running = False
    await cancel_and_await_task(bot._outbound_worker_task, name="telegram.outbound_worker", logger=bot_logger)
    await cleanup_app_resources(bot, bot_logger)
