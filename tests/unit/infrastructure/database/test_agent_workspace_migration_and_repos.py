from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from importlib.util import module_from_spec, spec_from_file_location
import io
from pathlib import Path
from typing import Any
from unittest.mock import patch

from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from monika.application.services.session_history_service import SessionHistoryService
from monika.domain.ports.agent_workspace_ports import (
    AgentMemoryStorePort,
    AgentRoomStorePort,
    SkillBindingStorePort,
)
from monika.infrastructure.database import db as db_mod
from monika.infrastructure.database.models import (
    AgentSession,
    AgentSessionMessage,
    Base,
    TelegramConversation,
)
from monika.infrastructure.database.repositories import (
    _session_history_queries as shq_mod,
)
from monika.infrastructure.database.repositories.agent_workspace_repositories import (
    SqlAlchemyAgentMemoryRepository,
    SqlAlchemyAgentRoomRepository,
    SqlAlchemySkillBindingRepository,
)
from monika.infrastructure.database.repositories.service_operator_store_repository import (
    SqlAlchemyServiceOperatorStoreRepository,
)


def _load_migration_0004() -> Any:
    mig_path = (
        Path(__file__).resolve().parents[4]
        / "src"
        / "monika"
        / "infrastructure"
        / "database"
        / "migrations"
        / "versions"
        / "0004_agent_rooms_memories_skills.py"
    )
    spec = spec_from_file_location("mig_0004_test", str(mig_path))
    assert spec is not None and spec.loader is not None
    mod = module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_migration_0004_online_idempotent_and_offline_sql(tmp_path: Path) -> None:
    mig = _load_migration_0004()
    db_file = tmp_path / "mig0004.db"
    engine = sa.create_engine(f"sqlite:///{db_file.as_posix()}")

    try:
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                # Downgrade when tables do not exist yet (no-op idempotent branch)
                mig.downgrade()
                # First upgrade creates all 4 tables + indexes
                mig.upgrade()
                # Second upgrade is a clean idempotent no-op
                mig.upgrade()

            insp = sa.inspect(conn)
            tables = set(insp.get_table_names())
            assert {
                "agent_group_messages",
                "agent_task_reports",
                "agent_memories",
                "skill_consumer_bindings",
            }.issubset(tables)

            with Operations.context(ctx):
                # Drop one index beforehand to cover the idempotent missing-index branch in downgrade()
                op_drop_conn = conn.execute(sa.text("DROP INDEX idx_scb_role_enabled"))
                assert op_drop_conn is not None
                mig.downgrade()
                mig.downgrade()

            remaining = set(sa.inspect(conn).get_table_names())
            assert remaining.isdisjoint(
                {
                    "agent_group_messages",
                    "agent_task_reports",
                    "agent_memories",
                    "skill_consumer_bindings",
                }
            )
    finally:
        engine.dispose()

    # Offline --sql mode for upgrade & downgrade
    buf = io.StringIO()
    offline_ctx = MigrationContext.configure(
        dialect_name="sqlite",
        opts={"as_sql": True, "output_buffer": buf},
    )
    with Operations.context(offline_ctx):
        mig.upgrade()
        mig.downgrade()

    joined = buf.getvalue()
    assert "CREATE TABLE agent_group_messages" in joined
    assert "CREATE TABLE agent_memories" in joined
    assert "DROP TABLE skill_consumer_bindings" in joined


@pytest.mark.asyncio
async def test_agent_workspace_repositories_crud_and_protocols() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    @asynccontextmanager
    async def tx_opener():
        async with factory() as sess:
            yield sess

    room_repo = SqlAlchemyAgentRoomRepository()
    mem_repo = SqlAlchemyAgentMemoryRepository()
    skill_repo = SqlAlchemySkillBindingRepository()

    assert isinstance(room_repo, AgentRoomStorePort)
    assert isinstance(mem_repo, AgentMemoryStorePort)
    assert isinstance(skill_repo, SkillBindingStorePort)

    try:
        # Room messages + pagination + default AsyncSessionLocal path
        m1 = await room_repo.append_group_message(
            group_id="macro",
            sender_role="user",
            sender_type="user",
            target_role="stage1_fundamental",
            message_type="chat",
            content="Check FOMC rate path",
            metadata_json='{"k": 1}',
            cycle_id="cyc_1",
            tx_opener=tx_opener,
        )
        m2 = await room_repo.append_group_message(
            group_id="macro",
            sender_role="stage1_fundamental",
            sender_type="lead",
            content="Fed pricing 25bp cut",
            cycle_id="cyc_1",
            tx_opener=tx_opener,
        )
        all_msgs = await room_repo.list_group_messages(group_id="macro", limit=10, tx_opener=tx_opener)
        assert [m["id"] for m in all_msgs] == [m1["id"], m2["id"]]
        older = await room_repo.list_group_messages(
            group_id="macro", limit=10, before_id=int(str(m2["id"])), tx_opener=tx_opener
        )
        assert [m["id"] for m in older] == [m1["id"]]

        # Reports with filters
        r1 = await room_repo.create_task_report(
            group_id="macro",
            agent_role="stage1_fundamental",
            title="Macro Brief Ready",
            summary="USD slightly soft",
            payload_json='{"bias": "neutral"}',
            status="completed",
            symbol="EURUSD",
            cycle_id="cyc_1",
            duration_ms=420,
            tx_opener=tx_opener,
        )
        assert r1["title"] == "Macro Brief Ready"
        assert len(await room_repo.list_task_reports(tx_opener=tx_opener)) == 1
        assert (
            len(
                await room_repo.list_task_reports(
                    group_id="macro", agent_role="stage1_fundamental", tx_opener=tx_opener
                )
            )
            == 1
        )
        assert await room_repo.list_task_reports(group_id="news", tx_opener=tx_opener) == []

        # Default db_mod.AsyncSessionLocal branch
        with patch.object(db_mod, "AsyncSessionLocal", factory):
            via_default = await room_repo.list_group_messages(group_id="macro", limit=5)
            assert len(via_default) == 2

        # Memories CRUD + upsert + inactive filter + category filter
        mem1 = await mem_repo.upsert_agent_memory(
            agent_id="monika",
            category="preference",
            key="risk_tone",
            value="conservative",
            source="user",
            confidence=0.9,
            tx_opener=tx_opener,
        )
        mem1_upd = await mem_repo.upsert_agent_memory(
            agent_id="monika",
            category="preference",
            key="risk_tone",
            value="balanced",
            source="monika",
            confidence=0.95,
            tx_opener=tx_opener,
        )
        assert mem1_upd["id"] == mem1["id"]
        assert mem1_upd["value"] == "balanced"

        mem2 = await mem_repo.upsert_agent_memory(
            agent_id="stage1_fundamental",
            category="macro_note",
            key="boj",
            value="watch yield curve",
            is_active=False,
            tx_opener=tx_opener,
        )
        assert (
            len(await mem_repo.list_agent_memories(agent_id="monika", category="preference", tx_opener=tx_opener)) == 1
        )
        assert (
            await mem_repo.list_agent_memories(
                agent_id="stage1_fundamental", include_inactive=False, tx_opener=tx_opener
            )
            == []
        )
        assert (
            len(
                await mem_repo.list_agent_memories(
                    agent_id="stage1_fundamental", include_inactive=True, tx_opener=tx_opener
                )
            )
            == 1
        )
        assert len(await mem_repo.list_all_active_memories(tx_opener=tx_opener)) == 1

        assert (
            await mem_repo.update_agent_memory(memory_id=9999, agent_id="monika", value="x", tx_opener=tx_opener)
            is None
        )
        # Partial update (all None stays intact) and full update
        unchanged = await mem_repo.update_agent_memory(
            memory_id=int(str(mem2["id"])),
            agent_id="stage1_fundamental",
            tx_opener=tx_opener,
        )
        assert unchanged is not None and unchanged["value"] == "watch yield curve"
        changed = await mem_repo.update_agent_memory(
            memory_id=int(str(mem2["id"])),
            agent_id="stage1_fundamental",
            value="hawkish pivot",
            category="central_bank",
            key="boj_policy",
            confidence=0.85,
            is_active=True,
            tx_opener=tx_opener,
        )
        assert changed is not None and changed["key"] == "boj_policy" and changed["is_active"] is True
        assert (
            await mem_repo.delete_agent_memory(
                memory_id=int(str(mem2["id"])), agent_id="stage1_fundamental", tx_opener=tx_opener
            )
            is True
        )
        assert (
            await mem_repo.delete_agent_memory(
                memory_id=int(str(mem2["id"])), agent_id="stage1_fundamental", tx_opener=tx_opener
            )
            is False
        )

        # Skill consumer bindings
        bound = await skill_repo.replace_skill_consumers(
            skill_slug="smc-orderblock",
            agent_roles=["stage2_per_asset_primary", " ", "debate_judge", "debate_judge"],
            updated_by="admin",
            tx_opener=tx_opener,
        )
        assert [b["agent_role"] for b in bound] == ["debate_judge", "stage2_per_asset_primary"]
        assert len(await skill_repo.list_skill_consumers(skill_slug="smc-orderblock", tx_opener=tx_opener)) == 2
        assert len(await skill_repo.list_all_skill_bindings(tx_opener=tx_opener)) == 2
        replaced = await skill_repo.replace_skill_consumers(
            skill_slug="smc-orderblock",
            agent_roles=["stage1_fundamental"],
            tx_opener=tx_opener,
        )
        assert [b["agent_role"] for b in replaced] == ["stage1_fundamental"]
        assert await skill_repo.delete_skill_bindings(skill_slug="smc-orderblock", tx_opener=tx_opener) == 1
        assert await skill_repo.list_skill_consumers(skill_slug="smc-orderblock", tx_opener=tx_opener) == []
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_unified_session_history_canonical_and_legacy_crud() -> None:
    # Direct helper branch coverage
    assert shq_mod.normalize_session_source(None) is None
    assert shq_mod.normalize_session_source("all") is None
    assert shq_mod.normalize_session_source("web") == "dashboard"
    assert shq_mod.normalize_session_source("cli") == "cli"
    assert shq_mod.classify_session_source("x", "interactive") == "dashboard"
    assert shq_mod.classify_session_source("x", "cli") == "cli"
    assert shq_mod.classify_session_source("x", "telegram") == "telegram"
    assert shq_mod.classify_session_source("dash:admin:1") == "dashboard"
    assert shq_mod.classify_session_source("cli_1") == "cli"
    assert shq_mod.classify_session_source("12345") == "telegram"

    assert SessionHistoryService._normalize_source_filter(None, None) is None
    assert SessionHistoryService._normalize_source_filter("all", None) is None
    assert SessionHistoryService._normalize_source_filter(None, "web") == "dashboard"
    assert SessionHistoryService._normalize_source_filter("cli", None) == "cli"

    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    @asynccontextmanager
    async def tx_opener():
        async with factory() as sess:
            yield sess

    now = datetime.now(timezone.utc)
    try:
        async with factory() as sess:
            sess.add_all(
                [
                    AgentSession(
                        id="dash:admin:s1",
                        user_id="dash_admin",
                        platform="interactive",
                        title="Gold Review",
                        created_at=now - timedelta(minutes=10),
                        updated_at=now - timedelta(minutes=2),
                    ),
                    AgentSession(
                        id="cli_sess_1",
                        user_id="cli_user",
                        platform="cli",
                        title="CLI Empty Canon",
                        created_at=now - timedelta(minutes=20),
                        updated_at=now - timedelta(minutes=20),
                    ),
                    AgentSessionMessage(
                        session_id="dash:admin:s1",
                        role="user",
                        content="Analyze XAUUSD",
                        active=1,
                        created_at=now - timedelta(minutes=5),
                    ),
                    AgentSessionMessage(
                        session_id="dash:admin:s1",
                        role="assistant",
                        content="XAUUSD bullish bias",
                        active=1,
                        created_at=now - timedelta(minutes=4),
                    ),
                    TelegramConversation(
                        telegram_user_id="cli_sess_1",
                        role="user",
                        message="Legacy CLI message",
                        timestamp=now - timedelta(minutes=15),
                    ),
                    TelegramConversation(
                        telegram_user_id="dash:admin:s1",
                        role="user",
                        message="Legacy shadow message",
                        timestamp=now - timedelta(minutes=30),
                    ),
                    TelegramConversation(
                        telegram_user_id="tg_999",
                        role="user",
                        message="Hello from Telegram",
                        timestamp=now - timedelta(minutes=1),
                    ),
                ]
            )
            await sess.commit()

        repo = SqlAlchemyServiceOperatorStoreRepository()

        with patch("monika.application.services.session_history_service.resolve_port", return_value=repo):
            all_sessions = await SessionHistoryService.list_sessions(session_factory=tx_opener)
            assert len(all_sessions) == 3
            by_id = {s["session_id"]: s for s in all_sessions}
            assert by_id["dash:admin:s1"]["title"] == "Gold Review"
            assert by_id["dash:admin:s1"]["channel"] == "web"
            assert by_id["dash:admin:s1"]["message_count"] == 2
            assert by_id["cli_sess_1"]["message_count"] == 1
            assert by_id["cli_sess_1"]["last_message"] == "Legacy CLI message"

            web_only = await SessionHistoryService.list_sessions(channel="web", session_factory=tx_opener)
            assert [s["session_id"] for s in web_only] == ["dash:admin:s1"]

            searched = await SessionHistoryService.list_sessions(search="gold", session_factory=tx_opener)
            assert [s["session_id"] for s in searched] == ["dash:admin:s1"]

            # Messages: canonical first, legacy fallback second
            canon_msgs = await SessionHistoryService.get_session_messages(
                session_id="dash:admin:s1", session_factory=tx_opener
            )
            assert [m["message"] for m in canon_msgs] == ["Analyze XAUUSD", "XAUUSD bullish bias"]
            legacy_msgs = await SessionHistoryService.get_session_messages(
                session_id="tg_999", session_factory=tx_opener
            )
            assert [m["message"] for m in legacy_msgs] == ["Hello from Telegram"]

            # Rename canonical, rename legacy (promotes anchor), rename missing
            assert (
                await SessionHistoryService.rename_session(
                    session_id="dash:admin:s1", title="Gold Setup v2", session_factory=tx_opener
                )
                is True
            )
            assert (
                await SessionHistoryService.rename_session(
                    session_id="tg_999", title="Telegram Main", session_factory=tx_opener
                )
                is True
            )
            assert (
                await SessionHistoryService.rename_session(
                    session_id="missing_999", title="Nope", session_factory=tx_opener
                )
                is False
            )

            # Delete removes BOTH canonical and legacy rows
            deleted = await SessionHistoryService.delete_session(session_id="dash:admin:s1", session_factory=tx_opener)
            assert deleted["existed"] is True
            assert deleted["deleted_messages"] == 3
            missing_del = await SessionHistoryService.delete_session(
                session_id="dash:admin:s1", session_factory=tx_opener
            )
            assert missing_del == {"existed": False, "deleted_messages": 0}
    finally:
        await engine.dispose()
