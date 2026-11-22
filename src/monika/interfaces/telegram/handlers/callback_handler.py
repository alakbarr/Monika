# ==============================================================================
# File: interfaces/telegram/handlers/callback_handler.py
# ==============================================================================

"""
Inline keyboard callback query forwarding adapter for Telegram bot.
"""

from __future__ import annotations

from telegram import Update
from telegram.ext import ContextTypes

from monika.interfaces.telegram.base import _TelegramBotMixinBase
from monika.interfaces.telegram.controllers.callback_dispatch import handle_callback_query


class TelegramCallbackHandlerMixin(_TelegramBotMixinBase):
    """Thin backward-compatible forwarding mixin delegating to callback_dispatch."""

    async def _handle_callback(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        await handle_callback_query(self, update, ctx)


__all__ = ["TelegramCallbackHandlerMixin"]
