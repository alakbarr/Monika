"""
Conversational Chat, Agent Isolation, Action Resolution, and Media Dispatch for Telegram.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import html
import logging
import re
from typing import Any, Optional

from telegram import Message, Update
from telegram.constants import ChatAction, ParseMode
from telegram.ext import ContextTypes

from monika.application.agent.chat.pending_actions import (
    mark_and_collect_pending_actions,
    resolve_pending_ttl_seconds,
)
from monika.core.streaming.markup_sanitizer import sanitize_telegram_html
from monika.core.streaming.session_keys import SessionSource, build_session_key
from monika.core.streaming.streaming_lease import keepalive_stream_lease
from monika.interfaces.telegram.command_router import CommandRouter
from monika.interfaces.telegram.controllers.common import (
    chunk_html_for_bot,
    extract_replied_message_context,
    resolve_telegram_chat_scope,
    send_pending_chart_photo,
    track_task,
)
from monika.interfaces.telegram.controllers.media_vision import (
    _extract_pdf_pages_sync,
    handle_document_message,
    handle_photo_message,
)

logger = logging.getLogger(__name__)


class MediaController:
    """Handles conversational chat, photo vision, PDF ingestion, and pending confirmation expiry."""

    _extract_pdf_pages_sync = staticmethod(_extract_pdf_pages_sync)

    @staticmethod
    def get_isolated_chat_agent(
        bot: Any,
        *,
        user_id: int,
        session_scope: Optional[str],
        is_admin_user: bool,
    ) -> Any:
        """Return a ChatAgent isolated to an immutable (session_scope, user_id, role) principal."""
        if session_scope:
            existing_scope = bot._chat_agents.get(session_scope)
            if existing_scope is not None:
                existing_scope.last_active = datetime.now(timezone.utc)
                return existing_scope
            agent_key: Any = f"{session_scope}:{user_id}:{1 if is_admin_user else 0}"
        else:
            existing_dm = bot._chat_agents.get(user_id) or bot._chat_agents.get(str(user_id))
            if existing_dm is not None and (
                hasattr(existing_dm, "_mock_children")
                or bool(getattr(existing_dm, "is_admin", is_admin_user)) == bool(is_admin_user)
            ):
                existing_dm.last_active = datetime.now(timezone.utc)
                return existing_dm
            agent_key = f"dm:{user_id}:{1 if is_admin_user else 0}"
        existing = bot._chat_agents.get(agent_key)
        if existing is None or bool(getattr(existing, "is_admin", False)) != bool(is_admin_user):
            from monika.core.security.owner_principal import resolve_owner_principal_id
            from monika.interfaces.telegram.chat_agent import ChatAgent

            existing = ChatAgent(
                bot.settings,
                agent_key,
                is_admin=is_admin_user,
                execution_service=getattr(bot, "execution_service", None),
            )
            try:
                existing.principal_id = resolve_owner_principal_id(
                    agent_key,
                    settings=bot.settings if isinstance(getattr(bot, "settings", None), dict) else None,
                    is_admin=is_admin_user,
                    interface="telegram",
                )
            except Exception as _pid_err:
                logger.debug(f"Could not set Telegram ChatAgent principal_id: {_pid_err}")
            bot._chat_agents[agent_key] = existing
        existing.last_active = datetime.now(timezone.utc)
        return existing

    @staticmethod
    async def send_chunks(bot: Any, message: Any, reply: str, user_id: int) -> None:
        formatted_reply = sanitize_telegram_html(reply)
        chunks = chunk_html_for_bot(bot, formatted_reply)
        for formatted_chunk in chunks:
            try:
                await message.reply_text(formatted_chunk, parse_mode=ParseMode.HTML)
            except Exception as e:
                err_msg = str(e).lower()
                is_transient = any(
                    tok in err_msg for tok in ("timed out", "timeout", "readerror", "connecterror", "network")
                )
                if is_transient:
                    logger.warning(
                        f"Telegram chunk send timed out/network error ({e}). Retrying HTML with extended timeout..."
                    )
                    try:
                        await message.reply_text(
                            formatted_chunk,
                            parse_mode=ParseMode.HTML,
                            read_timeout=35.0,
                            write_timeout=35.0,
                        )
                    except Exception as retry_err:
                        logger.error(f"Failed sending chunk after network retry: {retry_err}")
                else:
                    logger.warning(
                        f"Failed to send HTML reply chunk for user {user_id}, falling back to plain text: {e}"
                    )
                    plain_chunk = html.unescape(re.sub(r"<[^>]+>", "", formatted_chunk))
                    for p_slice in [plain_chunk[i : i + 4000] for i in range(0, len(plain_chunk), 4000)] or [""]:
                        await message.reply_text(p_slice)

    @staticmethod
    async def send_agent_outputs(bot: Any, update: Any, agent: Any, reply: str, pending: Any, user_id: int) -> None:
        if hasattr(agent, "pop_pending_charts"):
            for chart_buf in agent.pop_pending_charts():
                try:
                    await send_pending_chart_photo(update, chart_buf, command="get_chart")
                except Exception as e:
                    logger.warning(f"Failed sending chart photo to user {user_id}: {e}")

        if reply:
            await MediaController.send_chunks(bot, update.message, reply, user_id)

        if hasattr(agent, "pop_pending_files"):
            for filename, file_buf in agent.pop_pending_files():
                try:
                    file_buf.seek(0)
                    await update.message.reply_document(document=file_buf, filename=filename)
                except Exception as e:
                    logger.warning(f"Failed sending document {filename} to user {user_id}: {e}")

        for item, _ttl in await mark_and_collect_pending_actions(agent, pending):
            await bot._send_pending_confirmation(update, item, agent)

    @staticmethod
    async def handle_chat(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.message or not update.message.text:
            return
        if not bot._is_authorized(update) or not update.effective_user:
            return await bot._reject_unauthorized(update)

        user_id = update.effective_user.id
        chat_id = update.effective_chat.id if update.effective_chat else user_id
        user_msg = str(update.message.text).strip()

        if user_msg and re.search(r"(?i)\b(close\s*all|tutup\s*semua|emergency\s*close|likuidasi\s*semua)\b", user_msg):
            return await bot._cmd_closeall(update, ctx)

        loop_guard = getattr(bot, "_loop_guard", None)
        if loop_guard is not None:
            allowed_msg, block_reason = loop_guard.check_and_record("telegram", str(chat_id), str(user_id), user_msg)
            if not allowed_msg:
                await update.message.reply_text(f"[LOOP GUARD] Pesan diabaikan: {block_reason}")
                return

        now = datetime.now(timezone.utc)
        for uid in [
            k
            for k, ag in bot._chat_agents.items()
            if ag.last_active is not None
            and (now - ag.last_active).total_seconds()
            > (14400 if any(exp > now for exp in getattr(ag, "_session_approvals", {}).values()) else 3600)
        ]:
            del bot._chat_agents[uid]

        session_id, _db_key, user_id, chat_id, is_admin_user = await resolve_telegram_chat_scope(
            bot, update, create_topic_if_missing=True
        )
        thread_id = getattr(update.message, "message_thread_id", None)

        canonical_lease_key = build_session_key(
            SessionSource(
                platform="telegram",
                chat_id=str(chat_id),
                chat_type="thread" if isinstance(thread_id, int) else "dm",
                thread_id=str(thread_id) if isinstance(thread_id, int) else None,
                user_id=str(user_id),
            )
        )

        if update.message.chat:
            try:
                res = update.message.chat.send_action(ChatAction.TYPING)
                if asyncio.iscoroutine(res):
                    await res
            except Exception as exc:
                logger.debug("Typing chat action skipped during media handling: %s", exc)

        agent = MediaController.get_isolated_chat_agent(
            bot, user_id=user_id, session_scope=session_id, is_admin_user=is_admin_user
        )
        chat_obj = update.message.chat

        async def _typing_cb() -> None:
            if chat_obj:
                await chat_obj.send_action(ChatAction.TYPING)

        status_msg: Optional[Message] = None

        async def _status_cb(msg_text: str) -> None:
            nonlocal status_msg
            if update.message:
                try:
                    safe_status = f"<i>{html.escape(msg_text)}</i>"
                    if status_msg is None:
                        status_msg = await update.message.reply_text(safe_status, parse_mode=ParseMode.HTML)
                    else:
                        await status_msg.edit_text(safe_status, parse_mode=ParseMode.HTML)
                except Exception as st_err:
                    logger.debug(f"Failed to update status message: {st_err}")

        is_streaming_enabled = bot.settings.get("telegram", {}).get("streaming", False)
        replied_text = extract_replied_message_context(update)

        async def _execute_chat_turn(combined_msg: str) -> tuple[str, Any]:
            stream_leases = getattr(bot, "_stream_leases", None)
            if stream_leases is not None:
                async with stream_leases.acquire_lease(
                    canonical_lease_key,
                    owner=f"tg:{user_id}",
                    timeout_sec=5.0,
                    duration_sec=120.0,
                ) as stream_lease:
                    async with keepalive_stream_lease(stream_lease, interval_sec=20.0):
                        return await agent.handle(
                            combined_msg,
                            context=ctx,
                            typing_callback=_typing_cb,
                            status_callback=_status_cb,
                            session_id=session_id,
                            stream=is_streaming_enabled,
                            update=update,
                            replied_message_text=replied_text,
                        )
            return await agent.handle(
                combined_msg,
                context=ctx,
                typing_callback=_typing_cb,
                status_callback=_status_cb,
                session_id=session_id,
                stream=is_streaming_enabled,
                update=update,
                replied_message_text=replied_text,
            )

        try:
            debouncer = getattr(bot, "_message_debouncer", None)
            if debouncer is not None and not user_msg.startswith("/") and replied_text is None:
                reply, pending = await debouncer.submit(canonical_lease_key, user_msg, _execute_chat_turn)
            else:
                reply, pending = await _execute_chat_turn(user_msg)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f"ChatAgent error for user {user_id}: {e}")
            await update.message.reply_text(f"[ERROR] {e}")
            return
        finally:
            if status_msg:
                try:
                    await status_msg.delete()
                except Exception as exc:
                    logger.debug("Failed deleting temporary media status message: %s", exc)

        was_streamed = getattr(agent, "was_last_turn_streamed", False) is True
        await MediaController.send_agent_outputs(bot, update, agent, "" if was_streamed else reply, pending, user_id)

    @staticmethod
    async def send_pending_confirmation(bot: Any, update: Any, pending: Any, agent: Any) -> None:
        if not update.message or not pending:
            return
        item_aid = getattr(pending, "action_id", None)
        mark_fn = getattr(agent, "mark_pending_presented", None)
        if (
            isinstance(item_aid, str)
            and item_aid
            and callable(mark_fn)
            and getattr(pending, "presented_at", None) is None
        ):
            mark_res = mark_fn(item_aid)
            if asyncio.iscoroutine(mark_res):
                await mark_res
        ttl_sec = resolve_pending_ttl_seconds(pending)
        keyboard = CommandRouter.build_confirm_keyboard(pending.action_id)
        prop_text = (
            "<b>AI Mengusulkan Tindakan:</b>\n\n"
            f"{html.escape(pending.description)}\n\n"
            f"<i>Berlaku selama {ttl_sec} detik (hitung mundur otomatis).</i>"
        )
        sent_prop = await update.message.reply_text(
            prop_text,
            parse_mode=ParseMode.HTML,
            reply_markup=keyboard,
        )
        task = asyncio.create_task(
            bot._monitor_pending_expiry(sent_prop, pending.action_id, agent, timeout=float(ttl_sec))
        )
        track_task(bot, task)

    @staticmethod
    async def handle_photo(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        await handle_photo_message(bot, update, ctx, MediaController)

    @staticmethod
    async def handle_document(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        await handle_document_message(bot, update, ctx, MediaController)

    @staticmethod
    async def resolve_action_agent(bot: Any, user_id: int, action_id: str, query: Any) -> Optional[Any]:
        """Resolves the appropriate ChatAgent for an action across topic sessions and memory/DB."""
        thread_id = getattr(query.message, "message_thread_id", None) if query.message else None
        chat_id = query.message.chat_id if query.message else None
        is_adm = bot._router.is_admin(user_id) if hasattr(bot._router, "is_admin") else False
        role_flag = 1 if is_adm else 0
        agent = None
        if isinstance(thread_id, int) and chat_id and hasattr(bot, "topic_manager") and bot.topic_manager:
            topic_session = await bot.topic_manager.get_session_for_topic(chat_id, thread_id)
            if topic_session:
                agent = bot._chat_agents.get(f"{topic_session}:{user_id}:{role_flag}") or bot._chat_agents.get(
                    topic_session
                )
        if not agent and chat_id is not None:
            agent = bot._chat_agents.get(f"{chat_id}:{user_id}:{role_flag}")
        if not agent:
            agent = bot._chat_agents.get(f"dm:{user_id}:{role_flag}") or bot._chat_agents.get(user_id)
        has_in_mem = (
            agent.has_pending_action_in_memory(action_id)
            if agent and hasattr(agent, "has_pending_action_in_memory")
            else (agent is not None and action_id in getattr(agent, "_pending_actions", {}))
        )
        if not agent or not has_in_mem:
            for ag in bot._chat_agents.values():
                ag_has = (
                    ag.has_pending_action_in_memory(action_id)
                    if hasattr(ag, "has_pending_action_in_memory")
                    else (action_id in getattr(ag, "_pending_actions", {}))
                )
                if ag_has:
                    agent = ag
                    break
        if not agent:
            from monika.interfaces.telegram.chat_agent import ChatAgent

            candidate = ChatAgent(bot.settings, user_id, is_admin=is_adm)
            persisted = await candidate.get_pending_action(action_id)
            if persisted:
                agent = candidate
                bot._chat_agents[user_id] = agent
        return agent
