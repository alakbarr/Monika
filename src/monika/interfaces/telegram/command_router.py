# ==============================================================================
# File: interfaces/telegram/command_router.py
# Description: SSOT CommandRegistry, Auth Wrappers, Help Builder & Keyboards
# ==============================================================================

"""Single Source of Truth for Telegram commands, authorization guards, /help text, and keyboards."""

from __future__ import annotations

import inspect
import logging
import os
from collections.abc import Callable, Coroutine
from functools import wraps
from typing import Any, Optional

from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import CommandHandler, ContextTypes

from monika.interfaces.telegram.command_specs import (
    DEFAULT_COMMAND_SPECS,
    CommandSpec,
    CommandType,
)

logger = logging.getLogger("TradingAgent.CommandRouter")


class CommandRegistry:
    """Central SSOT registry producing PTB handlers, /help docs, BotCommand menus, and auth wrappers."""

    def __init__(self, specs: tuple[CommandSpec, ...]) -> None:
        self._specs: tuple[CommandSpec, ...] = specs
        self._by_name: dict[str, CommandSpec] = {}
        for spec in specs:
            self._by_name[spec.name] = spec
            for alias in spec.aliases:
                self._by_name[alias] = spec

    @property
    def specs(self) -> tuple[CommandSpec, ...]:
        return self._specs

    def get(self, name: str) -> Optional[CommandSpec]:
        return self._by_name.get(name.lower().lstrip("/"))

    def build_direct_commands_map(self) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for name, spec in self._by_name.items():
            out[name] = {
                "type": spec.command_type,
                "admin_only": spec.admin_only,
                "bypass_guards": spec.bypass_guards,
            }
        return out

    def build_command_help_map(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for spec in self._specs:
            if spec.help_text:
                out[spec.name] = spec.help_text
        out["(any text)"] = "[Chat] Diskusi dengan asisten AI terkait pasar dan trading"
        return out

    def build_bot_commands(self) -> list[BotCommand]:
        cmds: list[BotCommand] = []
        for spec in self._specs:
            if spec.menu_description:
                cmds.append(BotCommand(spec.name, spec.menu_description[:256]))
        return cmds

    @staticmethod
    def wrap_handler(
        bot: Any,
        spec: CommandSpec,
        raw_handler: Callable[[Update, ContextTypes.DEFAULT_TYPE], Coroutine[Any, Any, Any]],
    ) -> Callable[[Update, ContextTypes.DEFAULT_TYPE], Coroutine[Any, Any, Any]]:
        """Enforce authorization & admin RBAC automatically around every registered handler."""

        @wraps(raw_handler)
        async def _guarded(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> Any:
            if not spec.allow_unauthorized:
                is_auth_fn = getattr(bot, "_is_authorized", None)
                if callable(is_auth_fn) and not is_auth_fn(update):
                    reject_fn = getattr(bot, "_reject_unauthorized", None)
                    if callable(reject_fn):
                        maybe_coro = reject_fn(update)
                        if inspect.isawaitable(maybe_coro):
                            return await maybe_coro
                    return None
                if spec.admin_only:
                    is_admin_fn = getattr(bot, "_is_admin", None)
                    if callable(is_admin_fn) and not is_admin_fn(update):
                        msg = getattr(update, "effective_message", None) or getattr(update, "message", None)
                        if msg is not None:
                            await msg.reply_text("Forbidden: Perintah ini khusus Administrator.")
                        return None
            return await raw_handler(update, ctx)

        return _guarded

    def register_ptb_handlers(self, app: Any, bot: Any) -> int:
        """Register every CommandSpec and alias onto the PTB Application with RBAC wrappers."""
        registered = 0
        for spec in self._specs:
            raw_handler = getattr(bot, spec.handler_attr, None)
            if raw_handler is None:
                logger.warning("[CommandRegistry] Missing handler '%s' on %s", spec.handler_attr, type(bot).__name__)
                continue
            wrapped = self.wrap_handler(bot, spec, raw_handler)
            for cmd_name in (spec.name, *spec.aliases):
                app.add_handler(CommandHandler(cmd_name, wrapped))
                registered += 1
        return registered


COMMAND_REGISTRY = CommandRegistry(DEFAULT_COMMAND_SPECS)
DIRECT_COMMANDS: dict[str, dict[str, Any]] = {
    **COMMAND_REGISTRY.build_direct_commands_map(),
    "fuzzy_suggest": {"type": CommandType.DIRECT, "admin_only": False, "bypass_guards": False},
}
COMMAND_HELP: dict[str, str] = COMMAND_REGISTRY.build_command_help_map()


class CommandRouter:
    """Authorization guard, SSOT help renderer, and Telegram inline keyboard factory."""

    def __init__(
        self,
        admin_chat_id: Optional[int] = None,
        allowed_user_ids: Optional[set[int]] = None,
    ) -> None:
        raw_admin = admin_chat_id or os.getenv("TELEGRAM_ADMIN_CHAT_ID")
        self.admin_chat_id: Optional[int] = int(raw_admin) if raw_admin else None

        raw_allowed = allowed_user_ids
        if raw_allowed is None:
            env_val = os.getenv("TELEGRAM_ALLOWED_USERS", "")
            if env_val.strip():
                raw_allowed = {int(x.strip()) for x in env_val.split(",") if x.strip()}
            else:
                raw_allowed = set()
        self.allowed_user_ids: set[int] = raw_allowed

        if self.admin_chat_id and not self.allowed_user_ids:
            self.allowed_user_ids = {self.admin_chat_id}

    def is_authorized(self, user_id: int) -> bool:
        """Return True if user_id is in whitelist or completed out-of-band pairing."""
        if self.allowed_user_ids and user_id in self.allowed_user_ids:
            return True
        try:
            from monika.application.services.pairing_service import get_pairing_manager

            if get_pairing_manager().is_user_paired("telegram", str(user_id)):
                return True
        except Exception as exc:
            logger.debug("Telegram pairing authorization check skipped for user %s: %s", user_id, exc)
        return False

    def is_admin(self, user_id: int) -> bool:
        """Return True if user_id matches TELEGRAM_ADMIN_CHAT_ID."""
        return self.admin_chat_id is not None and user_id == self.admin_chat_id

    @staticmethod
    def build_help_text() -> str:
        from monika.interfaces.telegram.message_formatter import format_help_slip

        return format_help_slip(COMMAND_HELP)

    @staticmethod
    def build_confirm_keyboard(action_id: str) -> InlineKeyboardMarkup:
        """Create inline keyboard for AI action proposal confirmation (3-Tier Session Gate)."""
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
    def build_trade_proposal_keyboard(analysis_id: Any) -> InlineKeyboardMarkup:
        """Create clean inline keyboard with Approve and Reject buttons for trade proposals."""
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("Approve (Execute)", callback_data=f"confirm:{analysis_id}"),
                    InlineKeyboardButton("Reject (Skip)", callback_data=f"reject:{analysis_id}"),
                ]
            ]
        )

    @staticmethod
    def build_close_keyboard(ticket: int, volume: Optional[float] = None) -> InlineKeyboardMarkup:
        """Create inline keyboard for position closure confirmation."""
        cb_data = f"close:{ticket}:{volume}" if volume is not None else f"close:{ticket}"
        btn_text = f"Close #{ticket} ({volume} L)" if volume is not None else f"Close #{ticket}"
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(btn_text, callback_data=cb_data),
                    InlineKeyboardButton("Cancel", callback_data="cancel"),
                ]
            ]
        )


__all__ = [
    "COMMAND_HELP",
    "COMMAND_REGISTRY",
    "CommandRegistry",
    "CommandRouter",
    "CommandSpec",
    "CommandType",
    "DEFAULT_COMMAND_SPECS",
    "DIRECT_COMMANDS",
]
