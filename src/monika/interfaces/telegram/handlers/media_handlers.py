# ==============================================================================
# File: interfaces/telegram/handlers/media_handlers.py
# ==============================================================================

"""
Media, document, photo, and conversational chat forwarding adapter for Telegram bot.
"""

from __future__ import annotations

from typing import Any, Optional

from telegram import Update
from telegram.ext import ContextTypes

from monika.interfaces.telegram.base import _TelegramBotMixinBase
from monika.interfaces.telegram.controllers.media import MediaController


class TelegramMediaHandlerMixin(_TelegramBotMixinBase):
    """Thin backward-compatible forwarding mixin delegating to MediaController."""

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


__all__ = ["TelegramMediaHandlerMixin"]
