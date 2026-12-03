"""Regression tests for ChatAgent reset completeness, SessionPlan/WorkingScratchpad cleanup, and SSoT ledger undo/export."""

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from monika.application.agent.chat.pending_actions import PendingAction
from monika.application.agent.chat_agent import ChatAgent
from monika.application.analysis.memory.working_scratchpad import WorkingScratchpad
from monika.application.planning.session_plan import SessionPlan
from monika.infrastructure.database import db as db_mod
from monika.infrastructure.database.models import (
    AgentSession,
    AgentSessionMessage,
    Base,
    SessionToolRecord,
    SystemConfig,
    TelegramConversation,
)
from monika.infrastructure.database.repositories.agent_chat_repository import SqlAlchemyAgentChatRepository
from monika.infrastructure.database.repositories.service_trading_store_repository import (
    SqlAlchemyServiceTradingStoreRepository,
)


@pytest.fixture
async def mem_session_factory():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    yield maker
    await engine.dispose()


@pytest.mark.asyncio
async def test_chat_agent_reset_clears_plan_scratchpad_pending_and_orphan_ledger(mem_session_factory) -> None:
    @asynccontextmanager
    async def _open_mem_tx():
        async with mem_session_factory() as sess:
            yield sess

    repo = SqlAlchemyAgentChatRepository()
    sid = "dm:12345:1"

    async with _open_mem_tx() as sess:
        await repo.append_session_message(
            tx=sess,
            session_id=sid,
            user_id=sid,
            role="user",
            content="Analyze XAUUSD",
            platform="telegram",
        )
        await repo.append_session_message(
            tx=sess,
            session_id=sid,
            user_id=sid,
            role="assistant",
            content="XAUUSD bullish",
            platform="telegram",
        )
        sess.add(TelegramConversation(telegram_user_id="12345", role="user", message="legacy msg"))
        await sess.commit()

    SessionPlan.clear_session(sid)
    WorkingScratchpad.clear("DM:12345:1")
    plan = SessionPlan.get_or_create(sid, goal="Old goal")
    plan.add_task("Old task")
    scratch_sym = sid.strip().upper().replace("/", "")[:20]
    WorkingScratchpad.update_scratchpad(scratch_sym, {"notes": "Old note"})

    with (
        patch("monika.application.agent.chat_agent.get_client_for_task", return_value=MagicMock()),
        patch("monika.application.agent.chat_agent.get_session", side_effect=_open_mem_tx),
    ):
        agent = ChatAgent(settings={}, user_id=sid, is_admin=True)
        pending = PendingAction("act_reset_1", "place_order", {"symbol": "XAUUSD"}, "Buy XAUUSD")
        agent._pending_actions[pending.action_id] = pending
        agent._turn_pending_actions.append(pending)
        agent._last_turn_extra_pendings.append(pending)
        agent._last_turn_context[sid] = {"k": "v"}
        agent._active_turn_session_key = sid
        agent._interrupt_message = "stop"

        async with _open_mem_tx() as sess:
            await repo.upsert_pending_action(
                tx=sess,
                action_id=pending.action_id,
                payload_json="{}",
                description="desc",
            )

        deleted = await agent.reset()
        assert deleted == 3  # 2 SSoT ledger rows + 1 legacy DM row
        assert agent._turn_pending_actions == []
        assert agent._last_turn_extra_pendings == []
        assert agent._last_turn_context == {}
        assert agent._active_turn_session_key is None
        assert agent._interrupt_message is None
        assert sid not in SessionPlan._store
        assert scratch_sym not in WorkingScratchpad._global_store
        assert "[SESSION PLAN]" not in agent._augment_with_session_plan(sid, "Fresh turn")

        async with _open_mem_tx() as sess:
            assert await repo.get_pending_action_payload(tx=sess, action_id=pending.action_id) is None

    # Orphan AgentSession + SessionToolRecord without AgentSessionMessage still purged cleanly
    async with _open_mem_tx() as sess:
        sess.add(AgentSession(id="orphan_sess", user_id="u1", platform="cli"))
        await sess.flush()
        sess.add(
            SessionToolRecord(
                session_id="orphan_sess",
                turn_ordinal=0,
                tool_name="get_quote",
                output_text="ok",
                created_at=1.0,
            )
        )
        await sess.commit()
        purged_orphan = await repo.purge_conversation_messages(tx=sess, user_id="orphan_sess")
        assert purged_orphan == 0
        assert await repo.purge_conversation_messages(tx=sess, user_id="dm:") == 0
        assert await sess.get(AgentSession, "orphan_sess") is None

    # Fake store without delete_pending_action attribute is tolerated safely during reset
    fake_store = SimpleNamespace(
        open_tx=_open_mem_tx,
        purge_conversation_messages=repo.purge_conversation_messages,
        mark_session_wal_closed=repo.mark_session_wal_closed,
    )
    fake_runtime = SimpleNamespace(get_client_for_task=lambda *_a, **_kw: MagicMock())
    with (
        patch("monika.application.agent.chat_agent.get_client_for_task", return_value=MagicMock()),
        patch(
            "monika.application.bootstrap.resolve_port",
            lambda name, _cls: fake_store if name == "agent_chat_store" else fake_runtime,
        ),
        patch("monika.application.agent.chat_agent.get_session", side_effect=_open_mem_tx),
    ):
        agent2 = ChatAgent(settings={}, user_id="dm:no_del:0")
        agent2._pending_actions["act_fake"] = PendingAction("act_fake", "order", {}, "desc")
        assert await agent2.reset_session(hard_delete=True) == 0


@pytest.mark.asyncio
async def test_service_trading_store_ssot_export_and_undo_with_legacy_fallback(
    mem_session_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    @asynccontextmanager
    async def _open_mem_tx():
        async with mem_session_factory() as sess:
            yield sess

    monkeypatch.setattr(db_mod, "get_session", _open_mem_tx)
    chat_repo = SqlAlchemyAgentChatRepository()
    trading_repo = SqlAlchemyServiceTradingStoreRepository()

    # 1. SSoT agent_session_messages take precedence and ignore tool rows
    async with _open_mem_tx() as sess:
        await chat_repo.append_session_message(
            tx=sess, session_id="dm:777:1", user_id="dm:777:1", role="user", content="u1", platform="telegram"
        )
        await chat_repo.append_session_message(
            tx=sess, session_id="dm:777:1", user_id="dm:777:1", role="assistant", content="a1", platform="telegram"
        )
        await chat_repo.append_session_message(
            tx=sess, session_id="dm:777:1", user_id="dm:777:1", role="tool", content="t1", platform="telegram"
        )

    exported = await trading_repo.export_user_chat("dm:777:1", limit=10)
    assert exported == [{"role": "user", "content": "u1"}, {"role": "assistant", "content": "a1"}]

    deleted = await trading_repo.delete_recent_user_chat_messages("dm:777:1", limit=2)
    assert deleted == 2
    assert await trading_repo.export_user_chat("dm:777:1", limit=10) == []

    # 2. Legacy DM fallback matches raw user_id in TelegramConversation when ledger is empty
    async with _open_mem_tx() as sess:
        sess.add(TelegramConversation(telegram_user_id="888", role="user", message="legacy_u"))
        sess.add(TelegramConversation(telegram_user_id="888", role="assistant", message="legacy_a"))
        await sess.commit()

    assert await trading_repo.export_user_chat("dm:888:0", limit=10) == [
        {"role": "user", "content": "legacy_u"},
        {"role": "assistant", "content": "legacy_a"},
    ]
    assert await trading_repo.delete_recent_user_chat_messages("dm:888:0", limit=2) == 2
    assert await trading_repo.delete_recent_user_chat_messages("dm:888:0", limit=2) == 0
    assert await trading_repo.export_user_chat("dm:", limit=5) == []
