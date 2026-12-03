# ==============================================================================
# File: application/agent/chat/history.py
# ==============================================================================

"""
Conversation history persistence, session timeout pruning, and failed turn closure.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, AsyncContextManager, Optional, Union

from monika.application.agent.chat.base import _ChatAgentBase, _get_chat_store, logger
from monika.application.agent.chat.constants import (
    HISTORY_WINDOW,
    MAX_HISTORY_CHARS,
    SESSION_TIMEOUT_HOURS,
)


def get_session() -> AsyncContextManager[Any]:
    """Open a managed persistence transaction via AgentChatStorePort."""
    return _get_chat_store().open_tx()


_UNTRUSTED_TOOL_NAMES = frozenset(
    {
        "web_search",
        "read_url",
        "web_fetch",
        "browser",
        "browser_session_navigate",
        "browser_session_snapshot",
        "search_academic",
        "search_social_sentiment",
    }
)


class HistoryComponent(_ChatAgentBase):
    """Mixin managing database persistence and context window history loading."""

    async def _close_durable_failed_turn(
        self, session_id: Optional[str] = None, reason: str = "Turn aborted before completion"
    ) -> None:
        """Appends a synthetic assistant boundary to session messages in DB if the last message was from user, preserving role alternation."""
        try:
            async with get_session() as session:
                history = await self._load_history(session, session_id=session_id)
                if history and history[-1].get("role") == "user":
                    notice = f"[System Notice: {reason}]"
                    await self._save_message(session, "assistant", notice, session_id=session_id)
                    logger.debug(
                        f"[ChatAgent] Sealed durable failed turn with synthetic assistant boundary for session: {session_id}"
                    )
        except Exception as e:
            logger.warning(f"[ChatAgent] Failed to close durable failed turn: {e}")

    async def _save_message(self, session: Any, role: str, message: str, session_id: Optional[str] = None) -> None:
        """Simpan obrolan ke DB (single-SSoT agent_session_messages dengan fallback kompatibel)."""
        try:
            uid_str = str(session_id) if session_id else str(self.user_id)
            caller_uid = str(getattr(self, "user_id", uid_str) or uid_str)
            platform = str(getattr(self, "interface", "telegram") or "telegram").strip().lower()
            store = _get_chat_store()
            if hasattr(store, "append_session_message"):
                try:
                    await store.append_session_message(
                        tx=session,
                        session_id=uid_str,
                        user_id=caller_uid,
                        role=role,
                        content=message,
                        platform=platform,
                    )
                    return
                except Exception as ledger_err:
                    logger.debug("append_session_message fell back to save_conversation_message: %s", ledger_err)
            await store.save_conversation_message(
                tx=session,
                user_id=uid_str,
                role=role,
                message=message,
            )
        except Exception as e:
            logger.debug(f"Save message failed (non-fatal): {e}")

    async def _save_tool_digests(
        self,
        session_id: Optional[str],
        tool_evidence: list[dict[str, Any]],
    ) -> None:
        """Persist compact factual digests of trusted internal tool calls in a short standalone transaction."""
        if not tool_evidence:
            return
        store = _get_chat_store()
        if not hasattr(store, "record_session_tool_digest"):
            return
        sid = str(session_id) if session_id else str(self.user_id)
        try:
            async with get_session() as digest_tx:
                for idx, ev in enumerate(tool_evidence[:16]):
                    if not isinstance(ev, dict):
                        continue
                    t_name = str(ev.get("tool") or ev.get("tool_name") or "").strip()
                    if not t_name or t_name in _UNTRUSTED_TOOL_NAMES or t_name.startswith("mcp_"):
                        continue
                    summary_txt = str(ev.get("content") or ev.get("summary") or "")
                    if "<untrusted_external_content" in summary_txt or "<untrusted_document" in summary_txt:
                        continue
                    await store.record_session_tool_digest(
                        tx=digest_tx,
                        session_id=sid,
                        turn_ordinal=idx,
                        tool_name=t_name,
                        arguments_json=None,
                        output_text=summary_txt[:1600],
                        is_error=bool(ev.get("is_error", False)),
                        has_side_effects=False,
                    )
        except Exception as exc:
            logger.debug("Save tool digests skipped (non-fatal): %s", exc)

    async def reset_session(self, session_id: Optional[Union[str, int]] = None, hard_delete: bool = True) -> int:
        """Membersihkan atau mereset riwayat percakapan sesi dari basis data dan cache memori beku."""
        uid_str = str(session_id) if session_id is not None else str(self.user_id)
        deleted_count = 0
        try:
            async with get_session() as session:
                if hard_delete:
                    store = _get_chat_store()
                    deleted_count = await store.purge_conversation_messages(
                        tx=session,
                        user_id=uid_str,
                    )
                    if hasattr(store, "delete_pending_action"):
                        for aid in list(getattr(self, "_pending_actions", {}).keys()):
                            await store.delete_pending_action(tx=session, action_id=aid)
                    logger.info(f"[ChatAgent] Purged {deleted_count} messages for session '{uid_str}' from database.")
        except Exception as e:
            logger.error(f"[ChatAgent] Failed resetting session '{uid_str}' in database: {e}")

        # Clear frozen memory snapshot cache so cross-session curated notes reload cleanly on next turn
        frozen_cache = getattr(self, "_frozen_memory_snapshots", None)
        if isinstance(frozen_cache, dict):
            frozen_cache.clear()

        from monika.application.analysis.memory.working_scratchpad import WorkingScratchpad
        from monika.application.planning.session_plan import SessionPlan

        SessionPlan.clear_session(uid_str)
        scratch_symbol = uid_str.strip().upper().replace("/", "")[:20] or "SESSION"
        WorkingScratchpad.clear(scratch_symbol)

        # Close/reset in SessionDbWal & SessionLifecycle if active
        try:
            await _get_chat_store().mark_session_wal_closed(user_id=uid_str, reason="user_reset")
        except Exception as wal_err:
            logger.debug(f"[ChatAgent] SessionDbWal reset notification skipped: {wal_err}")

        return deleted_count

    async def _load_history(self, session: Any, session_id: Optional[str] = None) -> list[dict]:
        """Muat obrolan terakhir dalam format message list dengan session timeout dan truncation terbaru."""
        uid_str = str(session_id) if session_id else str(self.user_id)
        store = _get_chat_store()
        rows: list[Any] = []
        if hasattr(store, "list_session_messages"):
            try:
                ledger_rows = await store.list_session_messages(
                    tx=session,
                    session_id=uid_str,
                    limit=HISTORY_WINDOW,
                    include_tool_digests=False,
                )
                if ledger_rows:
                    rows = [
                        type(
                            "_LedgerRow",
                            (),
                            {"role": r.role, "message": r.content, "timestamp": r.created_at},
                        )()
                        for r in ledger_rows
                    ]
            except Exception as ledger_err:
                logger.debug("list_session_messages fallback to telegram_conversations: %s", ledger_err)

        if not rows:
            rows = await store.list_recent_conversation_messages(
                tx=session,
                user_id=uid_str,
                limit=HISTORY_WINDOW,
            )

        if not rows:
            return []

        # Filter time decay: jika ada jeda waktu > SESSION_TIMEOUT_HOURS antar pesan berurutan, putus history
        valid_rows = []
        now = datetime.now(timezone.utc)
        last_ts = now

        for r in rows:
            r_ts = r.timestamp
            if r_ts is not None:
                if r_ts.tzinfo is None:
                    r_ts = r_ts.replace(tzinfo=timezone.utc)
                diff_hours = (last_ts - r_ts).total_seconds() / 3600.0
                if diff_hours > SESSION_TIMEOUT_HOURS:
                    break
                last_ts = r_ts
            valid_rows.append(r)

        # Akumulasi karakter dari pesan terbaru ke pesan lama
        selected_rows = []
        total_chars = 0
        history_truncated = False
        for row in valid_rows:
            content = row.message or ""
            # Bersihkan footer model lama dari teks riwayat
            cleaned_content = re.sub(
                r"(\n\n_?\[?[\w\.\-:]+\s*\|\s*\d+\s*in,\s*\d+\s*out\]?_?|\n\n_?\[?[\w\.\-:]+\]?_?)$", "", content
            ).strip()
            if not cleaned_content:
                continue
            if total_chars + len(cleaned_content) > MAX_HISTORY_CHARS:
                history_truncated = True
                break
            selected_rows.append((row.role, cleaned_content))
            total_chars += len(cleaned_content)

        # Balik ke urutan kronologis (oldest -> newest)
        selected_rows = list(reversed(selected_rows))

        messages = [{"role": role, "content": content} for role, content in selected_rows]
        if history_truncated and messages:
            messages.insert(
                0,
                {
                    "role": "user",
                    "content": "[HISTORY TRUNCATED: Earlier turns exceeded session history budget and were omitted.]",
                },
            )
        from monika.application.agent.chat_compaction import ChatMicroCompactor

        compactor = ChatMicroCompactor(max_history_tokens=MAX_HISTORY_CHARS // 4, evict_older_turns=False)
        messages = compactor.compact_history(messages)
        return messages


HistoryMixin = HistoryComponent
