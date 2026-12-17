# ==============================================================================
# File: interfaces/telegram/bot.py
# ==============================================================================

"""
Telegram Bot Interface for Monika.
Composition-based coordinator composing outbound delivery, lifecycle, media/chat,
and command controllers with strict RBAC and bounded state.
"""

from __future__ import annotations

import asyncio
import html
import logging
import os
from typing import Any, Optional

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import ApplicationBuilder as ApplicationBuilder, ContextTypes

from monika.application.bootstrap import bootstrap_runtime as _bootstrap_runtime
from monika.core.config.settings import is_placeholder_secret, load_settings
from monika.core.models.store import ModelCatalogStore
from monika.core.streaming.bot_loop_guard import BotLoopGuard
from monika.core.streaming.message_debouncer import MessageDebouncer
from monika.core.streaming.streaming_lease import StreamWriterLeaseCoordinator
from monika.interfaces.telegram.command_router import COMMAND_REGISTRY, CommandRouter
from monika.interfaces.telegram.controllers import (
    admin_missions,
    admin_models,
    admin_ops,
    admin_plugins,
    admin_strategies,
    callback_dispatch,
    lifecycle,
    market_charts,
    market_intel,
    system_analytics,
    system_ops,
    trading_control,
    trading_orders,
    trading_overrides,
)
from monika.interfaces.telegram.controllers.common import _BoundedChatAgentsDict, _BoundedTTLDict, track_task
from monika.interfaces.telegram.controllers.lifecycle import IgnoreNetworkErrorFilter, _PollingBotProxy
from monika.interfaces.telegram.controllers.media import MediaController
from monika.interfaces.telegram.controllers.outbound import OutboundDeliveryController
from monika.interfaces.telegram.formatters.text_builders import TelegramFormatter

logger = logging.getLogger(__name__)
logging.getLogger("telegram.ext.Updater").addFilter(IgnoreNetworkErrorFilter())


class TelegramBot:
    """Main Telegram Bot Coordinator using modular composition controllers."""

    _formatter = TelegramFormatter()

    def __init__(
        self,
        settings: Optional[dict[str, Any]] = None,
        execution_service: Any = None,
        cycle_scheduler: Any = None,
    ) -> None:
        _bootstrap_runtime()
        self.settings = settings if settings is not None else {}
        self.execution_service = execution_service
        self.cycle_scheduler = cycle_scheduler
        self.macro_brief_scheduler: Optional[Any] = None
        self._formatter = TelegramFormatter(self)
        self._activity_log: Optional[Any] = None
        self.task_registry: Optional[Any] = None

        self.token = os.getenv("TELEGRAM_BOT_TOKEN", "")
        self.admin_chat_id = int(os.getenv("TELEGRAM_ADMIN_CHAT_ID", 0) or 0)

        raw_allowed = os.getenv("TELEGRAM_ALLOWED_USERS", "")
        self.allowed_user_ids: set[int] = set()
        if raw_allowed.strip():
            for uid in raw_allowed.split(","):
                uid = uid.strip()
                if uid.isdigit() or (uid.startswith("-") and uid[1:].isdigit()):
                    self.allowed_user_ids.add(int(uid))
        if self.admin_chat_id:
            self.allowed_user_ids.add(self.admin_chat_id)

        from monika.interfaces.telegram.chat_agent import ChatAgent
        from monika.application.services.topic_binding_service import TopicManager
        from monika.interfaces.telegram.voice_handler import VoiceHandler

        self._chat_agents: dict[Any, ChatAgent] = _BoundedChatAgentsDict(maxsize=100)
        self._active_nonces: _BoundedTTLDict = _BoundedTTLDict(maxsize=500, default_ttl_s=120.0)
        self._fallback_events: _BoundedTTLDict = _BoundedTTLDict(maxsize=200, default_ttl_s=300.0)
        self._fallback_results: _BoundedTTLDict = _BoundedTTLDict(maxsize=200, default_ttl_s=300.0)
        self.topic_manager = TopicManager()
        self.voice_handler = VoiceHandler(bot=self, settings=self.settings)
        self._router = CommandRouter(admin_chat_id=self.admin_chat_id, allowed_user_ids=self.allowed_user_ids)
        self._outbound = OutboundDeliveryController(self)

        self._is_running: bool = False
        self._stop_event: asyncio.Event = asyncio.Event()
        self._outbound_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=1000)
        self._outbound_worker_task: Optional[asyncio.Task[Any]] = None
        self._last_send_global: float = 0.0
        self._last_send_per_chat: dict[int, float] = {}
        self._chat_flood_until: dict[int, float] = {}
        from monika.core.paths import get_data_dir

        self._offline_queue_file: str = str(get_data_dir() / "telegram_offline_queue.jsonl")
        self._offline_flush_lock: asyncio.Lock = asyncio.Lock()
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self._consecutive_network_errors: int = 0
        self._loop_guard: BotLoopGuard = BotLoopGuard()
        debounce_win = float(((self.settings or {}).get("telegram", {}) or {}).get("debounce_window_s", 0.35))
        self._message_debouncer: MessageDebouncer[Any] = MessageDebouncer(window_s=debounce_win)
        self._stream_leases: StreamWriterLeaseCoordinator = StreamWriterLeaseCoordinator()

        if is_placeholder_secret(self.token):
            logger.warning("TELEGRAM_BOT_TOKEN not set — bot will not connect")
            self._app = None
        else:
            self._app = lifecycle.build_ptb_application(self)

        ModelCatalogStore.get_instance().subscribe("active", self._on_catalog_reloaded)

    def _on_catalog_reloaded(self, _snapshot: Any) -> None:
        """Propagate live UDMC model/provider reloads across active bot settings and all ChatAgents."""
        try:
            refreshed = load_settings()
            if isinstance(self.settings, dict):
                self.settings.clear()
                self.settings.update(refreshed)
        except (OSError, ValueError, RuntimeError) as exc:
            logger.debug("Optional Telegram settings reload skipped: %s", exc)
        active_settings = self.settings if isinstance(self.settings, dict) else {}
        for agent in list(getattr(self, "_chat_agents", {}).values()):
            if hasattr(agent, "update_settings"):
                agent.update_settings(active_settings)
            elif hasattr(agent, "settings"):
                agent.settings = active_settings

    @property
    def is_running(self) -> bool:
        return self._is_running and self._app is not None

    def _register_handlers(self) -> None:
        if self._app is not None:
            COMMAND_REGISTRY.register_ptb_handlers(self._app, self)

    def _on_poll_success(self) -> None:
        if self._consecutive_network_errors > 0:
            logger.info(
                f"[TelegramBot] Telegram API connection recovered successfully after "
                f"{self._consecutive_network_errors} network blips."
            )
            self._consecutive_network_errors = 0
            if self._is_running:
                track_task(self, asyncio.create_task(self._flush_offline_queue()))

    async def _on_any_update(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        self._on_poll_success()

    async def _on_telegram_error(self, update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        await lifecycle.handle_telegram_error(self, context.error, logger)

    async def start(self) -> None:
        await lifecycle.run_polling_lifecycle(self, logger)

    async def stop(self) -> None:
        self._is_running = False
        try:
            ModelCatalogStore.get_instance().unsubscribe("active", self._on_catalog_reloaded)
        except (ValueError, RuntimeError) as exc:
            logger.debug("ModelCatalogStore unsubscribe skipped during TelegramBot.stop(): %s", exc)
        if hasattr(self, "_message_debouncer") and self._message_debouncer:
            await self._message_debouncer.shutdown()
        if hasattr(self, "_stop_event") and self._stop_event:
            self._stop_event.set()
        await lifecycle.cleanup_runtime(self, logger)

    async def _process_outbound_queue(self) -> None:
        await self._outbound.process_outbound_queue()

    def _save_to_offline_buffer(self, item: dict[str, Any]) -> None:
        self._outbound.save_to_offline_buffer(item)

    async def _flush_offline_queue(self) -> None:
        await self._outbound.flush_offline_queue()

    async def send_notification(
        self,
        text: str,
        parse_mode: str = ParseMode.HTML,
        message_thread_id: Optional[int] = None,
        is_critical: bool = False,
        chat_id: Optional[int] = None,
    ) -> None:
        await self._outbound.send_notification(
            text, parse_mode=parse_mode, message_thread_id=message_thread_id, is_critical=is_critical, chat_id=chat_id
        )

    async def request_fallback_consent(self, prompt_text: str, tg_event: asyncio.Event, tg_result: dict) -> None:
        await self._outbound.request_fallback_consent(prompt_text, tg_event, tg_result)

    def _is_authorized(self, update: Update) -> bool:
        return bool(update.effective_user and self._router.is_authorized(update.effective_user.id))

    def _is_admin(self, update: Update) -> bool:
        return bool(update.effective_user and self._router.is_admin(update.effective_user.id))

    async def _reject_unauthorized(self, update: Update) -> None:
        user_id = update.effective_user.id if update.effective_user else "unknown"
        logger.warning(f"Unauthorized: user_id={user_id}")

    async def _reject_non_admin(self, update: Update) -> None:
        msg = update.message or update.effective_message
        if msg:
            await msg.reply_text("Access denied: This command is restricted to administrators.")

    def _get_isolated_chat_agent(self, *, user_id: int, session_scope: Optional[str], is_admin_user: bool) -> Any:
        return MediaController.get_isolated_chat_agent(
            self, user_id=user_id, session_scope=session_scope, is_admin_user=is_admin_user
        )

    async def _send_chunks(self, message: Any, reply: str, user_id: int) -> None:
        await MediaController.send_chunks(self, message, reply, user_id)

    async def _send_agent_outputs(self, update: Any, agent: Any, reply: str, pending: Any, user_id: int) -> None:
        await MediaController.send_agent_outputs(self, update, agent, reply, pending, user_id)

    async def _handle_chat(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        await MediaController.handle_chat(self, update, ctx)

    async def _send_pending_confirmation(self, update: Any, pending: Any, agent: Any) -> None:
        await MediaController.send_pending_confirmation(self, update, pending, agent)

    async def _handle_photo(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        await MediaController.handle_photo(self, update, ctx)

    async def _handle_document(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        await MediaController.handle_document(self, update, ctx)

    async def _resolve_action_agent(self, user_id: int, action_id: str, query: Any) -> Optional[Any]:
        return await MediaController.resolve_action_agent(self, user_id, action_id, query)

    async def _handle_callback(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        await callback_dispatch.handle_callback_query(self, update, ctx)

    async def _handle_unknown_command(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.message or not update.message.text:
            return
        if not self._is_authorized(update):
            return await self._reject_unauthorized(update)
        raw_cmd = update.message.text.split()[0].lstrip("/")
        from monika.interfaces.telegram.fuzzy_router import FuzzyCommandRouter

        matched_def, suggestions = FuzzyCommandRouter().resolve(raw_cmd)
        if matched_def:
            kb = [[InlineKeyboardButton(f"▸ Run /{matched_def.command}", callback_data=f"cmd:{matched_def.command}")]]
            await update.message.reply_text(
                f"<b>Unknown command</b> <code>/{html.escape(raw_cmd)}</code>.\n\n"
                f"Did you mean <b>{html.escape(matched_def.usage)}</b>?\n"
                f"<i>{html.escape(matched_def.description)}</i>",
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup(kb),
            )
        elif suggestions:
            suggest_str = ", ".join(f"<code>{html.escape(s)}</code>" for s in suggestions)
            kb = [[InlineKeyboardButton(s, callback_data=f"cmd:{s.lstrip('/')}") for s in suggestions[:3]]]
            await update.message.reply_text(
                f"<b>Unknown command</b> <code>/{html.escape(raw_cmd)}</code>.\n\n"
                f"Did you mean: {suggest_str}?\nType <code>/help</code> to see all available commands.",
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup(kb),
            )
        else:
            await update.message.reply_text(
                f"<b>Unknown command</b> <code>/{html.escape(raw_cmd)}</code>. "
                "Type <code>/help</code> to see all available commands.",
                parse_mode=ParseMode.HTML,
            )

    async def _monitor_pending_expiry(self, msg: Any, action_id: str, agent: Any, timeout: float = 300.0) -> None:
        try:
            await asyncio.sleep(timeout)
            if agent is None:
                try:
                    await msg.edit_text(
                        f"<b>● EXPIRED · Action Proposal #{html.escape(str(action_id))}</b>\n\n"
                        "<i>Confirmation window elapsed. Action buttons revoked for financial safety.</i>",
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
                raw_ttl = getattr(action, "ttl_seconds", None)
                ttl_label = (
                    int(raw_ttl)
                    if isinstance(raw_ttl, int) and not isinstance(raw_ttl, bool) and raw_ttl > 0
                    else max(1, int(round(timeout)))
                )
                try:
                    await msg.edit_text(
                        f"<b>● EXPIRED · Action Proposal #{html.escape(str(action_id))}</b>\n\n"
                        f"<s>{html.escape(action.description)}</s>\n\n"
                        f"<i>{ttl_label}-second confirmation window elapsed. Action buttons revoked for financial safety.</i>",
                        parse_mode=ParseMode.HTML,
                        reply_markup=None,
                    )
                except Exception as edit_err:
                    logger.debug(f"[Bot] Could not edit expired action msg: {edit_err}")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.debug(f"[Bot] Pending expiry monitor error: {e}")

    @staticmethod
    def _balance_markdown_chunk(chunk: str) -> str:
        return TelegramFormatter._balance_markdown_chunk(chunk)

    @staticmethod
    def _balance_html_chunk(chunk: str) -> tuple[str, str]:
        return TelegramFormatter._balance_html_chunk(chunk)

    @staticmethod
    def _chunk_text(text: str, max_len: int = 4000, sanitize_format: bool = False, is_html: bool = False) -> list[str]:
        return TelegramFormatter._chunk_text(text, max_len=max_len, sanitize_format=sanitize_format, is_html=is_html)

    def _build_plugins_text(self, plugins: list[dict]) -> str:
        return self._formatter._build_plugins_text(plugins)

    def _build_plugins_keyboard(self, plugins: list[dict]) -> InlineKeyboardMarkup:
        return self._formatter._build_plugins_keyboard(plugins)

    async def _build_stats_text(self) -> str:
        return await self._formatter._build_stats_text()

    async def _build_status_text(self) -> str:
        return await self._formatter._build_status_text()

    async def _build_positions_text(self) -> str:
        return await self._formatter._build_positions_text()

    async def _build_brief_text(self) -> str:
        return await self._formatter._build_brief_text()

    async def _build_analysis_text(self, symbol: str) -> str:
        return await self._formatter._build_analysis_text(symbol)

    async def _build_history_text(self) -> str:
        return await self._formatter._build_history_text()

    async def _build_risk_text(self) -> str:
        return await self._formatter._build_risk_text()

    async def _build_risk_deep_text(self) -> str:
        return await self._formatter._build_risk_deep_text()

    async def _build_pipeline_text(self) -> str:
        return await self._formatter._build_pipeline_text()

    async def _build_approvals_text(self) -> str:
        return await self._formatter._build_approvals_text()

    async def _build_trailing_text(self) -> str:
        return await self._formatter._build_trailing_text()

    async def _build_reconcile_text(self) -> str:
        return await self._formatter._build_reconcile_text()

    async def _build_fedwatch_text(self) -> str:
        return await self._formatter._build_fedwatch_text()

    async def _build_yields_text(self) -> str:
        return await self._formatter._build_yields_text()

    async def _build_fear_greed_text(self) -> str:
        return await self._formatter._build_fear_greed_text()

    async def _build_cot_text(self, market_code: Optional[str] = None) -> str:
        return await self._formatter._build_cot_text(market_code=market_code)

    async def _build_playbooks_text(self) -> str:
        return await self._formatter._build_playbooks_text()

    async def _build_rollback_text(self, name: str) -> str:
        return await self._formatter._build_rollback_text(name)

    async def _build_crystallized_text(self) -> str:
        return await self._formatter._build_crystallized_text()

    async def _build_vix_text(self) -> str:
        return await self._formatter._build_vix_text()

    async def _build_tokens_text(self) -> str:
        return await self._formatter._build_tokens_text()

    async def _build_credits_text(self) -> str:
        return await self._formatter._build_credits_text()

    async def _build_weekly_report(self) -> str:
        return await self._formatter._build_weekly_report()

    async def _run_cycle_and_notify(self, update: Update) -> None:
        await trading_overrides.run_cycle_and_notify(self, update)

    async def _run_backtest_and_notify(
        self, update: Update, days: int, mode: str = "full", initial_equity: float = 10000
    ) -> None:
        await market_charts.run_backtest_and_notify(self, update, days, mode=mode, initial_equity=initial_equity)

    @staticmethod
    def _parse_cron_add_args(args: list[str]) -> tuple[str, str, str]:
        return admin_ops.parse_cron_add_args(args)


def _bind_controller_commands() -> None:
    """Attach thin command forwarders on TelegramBot from modular controllers."""
    for mod in (
        trading_control,
        trading_overrides,
        trading_orders,
        market_intel,
        market_charts,
        system_ops,
        system_analytics,
        admin_ops,
        admin_models,
        admin_plugins,
        admin_strategies,
        admin_missions,
    ):
        for attr_name in dir(mod):
            if attr_name.startswith("cmd_"):
                fn = getattr(mod, attr_name)
                if callable(fn):
                    setattr(TelegramBot, f"_{attr_name}", fn)


_bind_controller_commands()

TelegramController = TelegramBot

__all__ = ["IgnoreNetworkErrorFilter", "TelegramBot", "TelegramController", "_PollingBotProxy"]

TelegramFormatterMixin = TelegramFormatter
