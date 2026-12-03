# ==============================================================================
# File: telegram_bot/voice_handler.py
# ==============================================================================

"""
Voice memo transcription pipeline for Telegram.
"""

from __future__ import annotations

import asyncio
import html
import logging
import re
import uuid
from typing import Any, Optional

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from monika.core.streaming.markup_sanitizer import sanitize_telegram_html, split_telegram_html
from monika.interfaces.telegram.command_router import CommandRouter
from monika.interfaces.telegram.controllers.common import chunk_html_for_bot, track_task
from monika.interfaces.telegram.voice_transcribe import transcribe_audio_bytes

logger = logging.getLogger("TradingAgent.VoiceHandler")


class VoiceHandler:
    """Handles Telegram voice notes and audio files with multi-provider transcription."""

    def __init__(
        self,
        chat_agent: Optional[Any] = None,
        bot: Optional[Any] = None,
        settings: Optional[dict] = None,
    ):
        self.chat_agent = chat_agent
        self.bot = bot
        self.settings = settings or {}

    async def handle_voice(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Handle incoming voice note or audio clip."""
        if not update.message:
            return

        if self.bot and hasattr(self.bot, "_is_authorized"):
            if not self.bot._is_authorized(update):
                if hasattr(self.bot, "_reject_unauthorized"):
                    await self.bot._reject_unauthorized(update)
                return

        voice = update.message.voice or update.message.audio
        if not voice:
            return

        status_msg = None
        try:
            status_msg = await update.message.reply_text("Transcribing voice message...")
        except Exception as e:
            logger.debug(f"[VoiceHandler] Failed to send initial transcribing message: {e}")

        try:
            async with asyncio.timeout(25.0):
                tg_file = await voice.get_file()
                audio_bytes = await tg_file.download_as_bytearray()
            mime_type = getattr(voice, "mime_type", "audio/ogg") or "audio/ogg"

            transcript = await self._transcribe(bytes(audio_bytes), mime_type=mime_type)
            if not transcript or not transcript.strip():
                if status_msg:
                    await status_msg.edit_text("Unable to recognize speech in the voice message.")
                return

            transcript = transcript.strip()
            from monika.interfaces.telegram.voice_safety_gate import VoiceSafetyGate

            proposal = VoiceSafetyGate.extract_trade_intent(transcript, strict=True)
            if proposal.is_trade_command:
                if proposal.error:
                    if status_msg:
                        await status_msg.edit_text(f'Voice transcript: "{transcript}"\n\nWarning: {proposal.error}')
                    return

                from monika.domain.risk.approval_hub import ApprovalHub

                req_id = f"voice_{uuid.uuid4().hex[:8]}"
                hub = ApprovalHub.get_instance()
                hub.create_request(
                    request_id=req_id,
                    symbol=proposal.symbol or "UNKNOWN",
                    action=proposal.action or "ORDER",
                    request_type="trade_proposal",
                    details={
                        "lots": proposal.lots,
                        "stop_loss": proposal.stop_loss,
                        "take_profit": proposal.take_profit,
                        "transcript": transcript,
                    },
                    ttl_minutes=3,
                )

                escaped_transcript = html.escape(transcript)
                sl_str = f" · SL: <code>{proposal.stop_loss}</code>" if proposal.stop_loss else ""
                tp_str = f" · TP: <code>{proposal.take_profit}</code>" if proposal.take_profit else ""
                kb = InlineKeyboardMarkup(
                    [
                        [
                            InlineKeyboardButton(
                                f"Execute {proposal.action} {proposal.lots} {proposal.symbol}",
                                callback_data=f"confirm:{req_id}",
                            ),
                            InlineKeyboardButton("Cancel", callback_data=f"reject:{req_id}"),
                        ]
                    ]
                )
                card_text = (
                    f"<b>● VOICE ORDER DETECTED</b>\n"
                    f'• <b>Transcript:</b> <i>"{escaped_transcript}"</i>\n'
                    f"• <b>Action:</b> <code>{html.escape(str(proposal.action))}</code> <b>{html.escape(str(proposal.symbol))}</b>\n"
                    f"• <b>Volume:</b> <code>{proposal.lots} L</code>{sl_str}{tp_str}\n\n"
                    f"<i>Select an option below to approve or cancel order execution.</i>"
                )
                sent_card = (
                    await status_msg.edit_text(card_text, parse_mode=ParseMode.HTML, reply_markup=kb)
                    if status_msg
                    else await update.message.reply_text(card_text, parse_mode=ParseMode.HTML, reply_markup=kb)
                )
                if self.bot and hasattr(self.bot, "_monitor_pending_expiry") and sent_card:
                    task = asyncio.create_task(self.bot._monitor_pending_expiry(sent_card, req_id, None, timeout=180.0))
                    track_task(self.bot, task)
                return

            ack_text = f'Voice: "{transcript}"'
            if status_msg:
                try:
                    await status_msg.edit_text(ack_text)
                except Exception as e:
                    logger.debug(f"[VoiceHandler] Failed to edit status msg: {e}")

            agent = self.chat_agent
            session_id = None
            if self.bot:
                thread_id = getattr(update.message, "message_thread_id", None)
                chat_id = (
                    update.effective_chat.id
                    if update.effective_chat
                    else (update.effective_user.id if update.effective_user else 0)
                )
                if isinstance(thread_id, int) and hasattr(self.bot, "topic_manager") and self.bot.topic_manager:
                    session_id = await self.bot.topic_manager.get_session_for_topic(chat_id, thread_id)
                    if not session_id:
                        session_id = await self.bot.topic_manager.create_topic_session(
                            chat_id, thread_id, topic_name=f"Topic-{thread_id}"
                        )
                    agent_key = session_id
                else:
                    agent_key = update.effective_user.id if update.effective_user else chat_id

                if hasattr(self.bot, "_chat_agents"):
                    if agent_key not in self.bot._chat_agents:
                        from monika.interfaces.telegram.chat_agent import ChatAgent

                        self.bot._chat_agents[agent_key] = ChatAgent(self.bot.settings, agent_key)
                    agent = self.bot._chat_agents[agent_key]
                elif hasattr(self.bot, "chat_agent"):
                    agent = self.bot.chat_agent

            if agent and hasattr(agent, "handle"):
                is_streaming = bool(
                    self.bot
                    and hasattr(self.bot, "settings")
                    and self.bot.settings.get("telegram", {}).get("streaming", False)
                )
                reply, pending = await agent.handle(
                    update,
                    context,
                    override_text=transcript,
                    session_id=session_id,
                    stream=is_streaming,
                    update=update,
                )

                if not is_streaming and reply:
                    formatted_reply = sanitize_telegram_html(reply)
                    chunks = (
                        chunk_html_for_bot(self.bot, formatted_reply)
                        if (self.bot and hasattr(self.bot, "_chunk_text"))
                        else split_telegram_html(formatted_reply, max_len=4000)
                    )
                    for formatted in chunks:
                        try:
                            await update.message.reply_text(formatted, parse_mode=ParseMode.HTML)
                        except Exception:
                            plain_chunk = html.unescape(re.sub(r"<[^>]+>", "", formatted))
                            for p_slice in [plain_chunk[i : i + 4000] for i in range(0, len(plain_chunk), 4000)] or [
                                ""
                            ]:
                                await update.message.reply_text(p_slice)

                if hasattr(agent, "pop_pending_charts"):
                    for chart_buf in agent.pop_pending_charts():
                        try:
                            await update.message.reply_photo(photo=chart_buf)
                        except Exception as e:
                            logger.warning(f"[VoiceHandler] Failed sending chart photo: {e}")

                from monika.application.agent.chat.pending_actions import mark_and_collect_pending_actions

                for item, ttl_sec in await mark_and_collect_pending_actions(agent, pending):
                    keyboard = CommandRouter.build_confirm_keyboard(item.action_id)
                    sent_msg = await update.message.reply_text(
                        sanitize_telegram_html(
                            f"<b>● AI ACTION PROPOSAL</b>\n\n{html.escape(str(item.description or ''))}\n\n"
                            f"<i>Expires in {ttl_sec} seconds.</i>"
                        ),
                        parse_mode=ParseMode.HTML,
                        reply_markup=keyboard,
                    )
                    if self.bot and hasattr(self.bot, "_monitor_pending_expiry") and sent_msg:
                        task = asyncio.create_task(
                            self.bot._monitor_pending_expiry(sent_msg, item.action_id, agent, timeout=float(ttl_sec))
                        )
                        track_task(self.bot, task)
            elif self.bot and hasattr(self.bot, "_handle_chat"):
                update.message.text = transcript
                await self.bot._handle_chat(update, context)

        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f"[VoiceHandler] Error handling voice memo: {e}", exc_info=True)
            if status_msg:
                try:
                    await status_msg.edit_text(f"Transcription failed: {e}")
                except Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")

    async def _transcribe(self, audio: bytes, mime_type: str = "audio/ogg") -> str:
        return await transcribe_audio_bytes(self.settings, audio, mime_type=mime_type)
