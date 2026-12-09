from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI, WebSocketDisconnect
from fastapi.testclient import TestClient
import pytest

from monika.application.services.agent_interrupt_registry import CriticalExecutionLockedError
from monika.application.services.agent_memory_service import AgentMemoryValidationError
from monika.application.services.skill_workspace_service import SkillWorkspaceError
from monika.domain.agents.hierarchy import FastReflexChatBlockedError, HierarchyViolationError
from monika.interfaces.dashboard.routes import agents as agents_mod
from monika.interfaces.dashboard.routes import common as common_mod
from monika.interfaces.dashboard.routes import config as config_mod
from monika.interfaces.dashboard.routes import intelligence as intel_mod
from monika.interfaces.dashboard.routes import memory as mem_mod


def _make_app(authenticated: bool = True) -> FastAPI:
    app = FastAPI()

    @app.middleware("http")
    async def _inject_owner(request, call_next):
        request.state.authenticated = authenticated
        request.state.principal_id = "owner" if authenticated else None
        return await call_next(request)

    app.include_router(agents_mod.agents_router)
    app.include_router(mem_mod.memory_router)
    app.include_router(intel_mod.intelligence_router)
    return app


def test_agents_rest_routes_hierarchy_chat_reports_and_interrupts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _make_app()
    client = TestClient(app)

    # Test both missing settings file fallback and existing settings file path
    missing = tmp_path / "missing.yaml"
    monkeypatch.setattr(config_mod, "_resolve_settings_path", lambda: str(missing))

    with (
        patch.object(agents_mod.AgentRoomService, "get_hierarchy_snapshot", new_callable=AsyncMock) as m_hier,
        patch.object(agents_mod.AgentRoomService, "list_group_messages", new_callable=AsyncMock) as m_msgs,
        patch.object(agents_mod.AgentRoomService, "list_group_reports", new_callable=AsyncMock) as m_reps,
        patch.object(agents_mod.AgentRoomService, "send_room_chat", new_callable=AsyncMock) as m_chat,
        patch.object(agents_mod.AgentRoomService, "interrupt_group", new_callable=AsyncMock) as m_int,
    ):
        m_hier.return_value = {
            "status": "success",
            "critical_execution_locked": False,
            "critical_reason": None,
            "groups": [],
        }
        assert client.get("/api/v1/agents/hierarchy").status_code == 200

        existing = tmp_path / "settings.yaml"
        existing.write_text("llm:\n  task_roles: {}\n", encoding="utf-8")
        monkeypatch.setattr(config_mod, "_resolve_settings_path", lambda: str(existing))
        assert client.get("/api/v1/agents/hierarchy").status_code == 200

        # Messages: 200 & 404
        m_msgs.return_value = [
            {
                "id": 1,
                "group_id": "macro",
                "sender_role": "user",
                "sender_type": "user",
                "message_type": "chat",
                "content": "hi",
            }
        ]
        assert client.get("/api/v1/agents/groups/macro/messages").json()["count"] == 1
        m_msgs.side_effect = KeyError("unknown")
        assert client.get("/api/v1/agents/groups/nope/messages").status_code == 404

        # Reports: 200 & 404
        m_reps.return_value = [
            {"id": 1, "group_id": "macro", "agent_role": "stage1_fundamental", "title": "Brief", "summary": "OK"}
        ]
        assert client.get("/api/v1/agents/groups/macro/reports").json()["count"] == 1
        m_reps.side_effect = KeyError("unknown")
        assert client.get("/api/v1/agents/groups/nope/reports").status_code == 404

        # Chat: 200, 400 (FAST-REFLEX), 400 (hierarchy), 404 (unknown)
        m_chat.return_value = {
            "group_id": "macro",
            "target_role": "stage1_fundamental",
            "model_used": "gemini-test",
            "user_message": {"id": 1, "group_id": "macro", "sender_role": "user", "content": "hi"},
            "agent_message": {"id": 2, "group_id": "macro", "sender_role": "stage1_fundamental", "content": "hello"},
        }
        assert client.post("/api/v1/agents/groups/macro/chat", json={"content": "hi"}).status_code == 200
        m_chat.side_effect = FastReflexChatBlockedError("fast reflex blocked")
        assert (
            client.post(
                "/api/v1/agents/groups/portfolio_manager/chat",
                json={"content": "hi", "target_role": "decision_position_guard"},
            ).status_code
            == 400
        )
        m_chat.side_effect = HierarchyViolationError("cross-group blocked")
        assert client.post("/api/v1/agents/groups/judge/chat", json={"content": "hi"}).status_code == 400
        m_chat.side_effect = KeyError("unknown")
        assert client.post("/api/v1/agents/groups/nope/chat", json={"content": "hi"}).status_code == 404

        # Interrupt: 200, 409 (execution locked), 404
        m_int.return_value = {
            "status": "interrupted",
            "group_id": "macro",
            "reason": "Pause",
            "requested_by": "operator",
            "requested_at": "2026-12-04T00:00:00+00:00",
            "message": {
                "id": 3,
                "group_id": "macro",
                "sender_role": "operator",
                "message_type": "interrupt",
                "content": "Pause",
            },
        }
        assert client.post("/api/v1/agents/groups/macro/interrupt", json={"reason": "Pause"}).status_code == 200
        m_int.side_effect = CriticalExecutionLockedError("execution active")
        assert client.post("/api/v1/agents/groups/macro/interrupt").status_code == 409
        m_int.side_effect = KeyError("unknown")
        assert client.post("/api/v1/agents/groups/nope/interrupt").status_code == 404


@pytest.mark.asyncio
async def test_agents_websocket_endpoint_lifecycle() -> None:
    class _FakeWS:
        def __init__(self, *, headers: dict[str, str] | None = None, incoming: list[object] | None = None):
            self.headers = headers or {}
            self.query_params: dict[str, str] = {}
            self.cookies: dict[str, str] = {}
            self.client = SimpleNamespace(host="127.0.0.1")
            self._incoming = list(incoming or [])
            self.sent_json: list[dict] = []
            self.sent_text: list[str] = []
            self.closed: list[tuple[int, str]] = []
            self.accepted = False

        async def accept(self) -> None:
            self.accepted = True

        async def close(self, code: int = 1000, reason: str = "") -> None:
            self.closed.append((code, reason))

        async def send_json(self, data: dict) -> None:
            self.sent_json.append(data)

        async def send_text(self, text: str) -> None:
            self.sent_text.append(text)

        async def receive_text(self) -> str:
            if not self._incoming:
                raise WebSocketDisconnect(code=1000)
            nxt = self._incoming.pop(0)
            if isinstance(nxt, BaseException):
                raise nxt
            return str(nxt)

    common_mod._active_websockets.clear()
    try:
        # Bad origin rejected
        ws_bad: Any = _FakeWS(headers={"origin": "https://evil.example"})
        await agents_mod.websocket_agents_room(ws_bad)
        assert ws_bad.closed[0][0] == 1008

        # Pre-accept auth abort
        ws_abort: Any = _FakeWS()
        with patch.object(
            agents_mod, "resolve_ws_pre_accept_auth", new_callable=AsyncMock, return_value=(True, None, None, False)
        ):
            await agents_mod.websocket_agents_room(ws_abort)
            assert ws_abort.accepted is False

        # Unauthenticated after pre-accept check -> closed with 1008
        ws_unauth: Any = _FakeWS()
        with patch.object(
            agents_mod,
            "resolve_ws_pre_accept_auth",
            new_callable=AsyncMock,
            return_value=(False, None, None, False),
        ):
            await agents_mod.websocket_agents_room(ws_unauth)
            assert ws_unauth.closed[0][0] == 1008

        # Connection limit reached
        ws_limit: Any = _FakeWS()
        with (
            patch.object(
                agents_mod,
                "resolve_ws_pre_accept_auth",
                new_callable=AsyncMock,
                return_value=(False, "owner", None, True),
            ),
            patch.object(agents_mod, "MAX_ACTIVE_WEBSOCKETS", 0),
        ):
            await agents_mod.websocket_agents_room(ws_limit)
            assert ws_limit.closed[0][0] == 1013

        # Happy path: connect -> ping -> pong -> non-ping -> disconnect
        ws_ok: Any = _FakeWS(incoming=["ping", "noop"])
        with patch.object(
            agents_mod,
            "resolve_ws_pre_accept_auth",
            new_callable=AsyncMock,
            return_value=(False, "owner", None, True),
        ):
            await agents_mod.websocket_agents_room(ws_ok)
            assert ws_ok.accepted is True
            assert ws_ok.sent_json[0]["type"] == "agents_connected"
            assert ws_ok.sent_json[0]["authenticated"] is True
            assert ws_ok.sent_text == ["pong"]

        # CancelledError propagates
        ws_cancel: Any = _FakeWS(incoming=[asyncio.CancelledError()])
        with patch.object(
            agents_mod,
            "resolve_ws_pre_accept_auth",
            new_callable=AsyncMock,
            return_value=(False, "owner", None, True),
        ):
            with pytest.raises(asyncio.CancelledError):
                await agents_mod.websocket_agents_room(ws_cancel)
    finally:
        common_mod._active_websockets.clear()


def test_memory_agent_and_core_layers_routes() -> None:
    app = _make_app()
    client = TestClient(app)

    with (
        patch.object(mem_mod.AgentMemoryService, "get_core_memory_layers", new_callable=AsyncMock) as m_layers,
        patch.object(mem_mod.AgentMemoryService, "list_memories", new_callable=AsyncMock) as m_list,
        patch.object(mem_mod.AgentMemoryService, "upsert_memory", new_callable=AsyncMock) as m_upsert,
        patch.object(mem_mod.AgentMemoryService, "update_memory", new_callable=AsyncMock) as m_upd,
        patch.object(mem_mod.AgentMemoryService, "delete_memory", new_callable=AsyncMock) as m_del,
    ):
        m_layers.return_value = {
            "trading_soul": {"filename": "TRADING_SOUL.md", "read_only": True, "exists": True, "content": "Soul"},
            "macro_reality": {"filename": "MACRO_REALITY.md", "read_only": False, "exists": True, "content": "Macro"},
            "market_chronicle": [],
        }
        assert client.get("/api/v1/memory/core-layers").status_code == 200

        m_list.return_value = [{"id": 1, "agent_id": "monika", "category": "general", "key": "k", "value": "v"}]
        assert client.get("/api/v1/memory/agents/monika").json()["count"] == 1
        assert client.get("/api/v1/memory/agents/unknown_xyz").status_code == 400

        m_upsert.return_value = {"id": 1, "agent_id": "monika", "category": "general", "key": "k", "value": "v"}
        assert client.post("/api/v1/memory/agents/monika", json={"key": "k", "value": "v"}).status_code == 200
        m_upsert.side_effect = AgentMemoryValidationError("blocked")
        assert client.post("/api/v1/memory/agents/monika", json={"key": "k", "value": "v"}).status_code == 400

        m_upd.return_value = {"id": 1, "agent_id": "monika", "category": "general", "key": "k", "value": "v2"}
        assert client.put("/api/v1/memory/agents/monika/1", json={"value": "v2"}).status_code == 200
        m_upd.return_value = None
        assert client.put("/api/v1/memory/agents/monika/99", json={"value": "v2"}).status_code == 404
        m_upd.side_effect = AgentMemoryValidationError("bad")
        assert client.put("/api/v1/memory/agents/monika/1", json={"value": "v2"}).status_code == 400

        m_del.return_value = True
        assert client.delete("/api/v1/memory/agents/monika/1").status_code == 200
        m_del.return_value = False
        assert client.delete("/api/v1/memory/agents/monika/99").status_code == 404
        assert client.delete("/api/v1/memory/agents/unknown_xyz/1").status_code == 400


def test_intelligence_skills_crud_and_static_route_precedence() -> None:
    app = _make_app()
    client = TestClient(app)

    detail_payload = {
        "slug": "my-skill",
        "name": "my-skill",
        "description": "desc",
        "category": "general",
        "tags": ["a"],
        "content": "# Skill",
        "is_protected": False,
        "is_runtime": True,
        "consumers": ["monika"],
    }

    with (
        patch.object(intel_mod.IntelligenceQueryService, "get_crystallized_skills", new_callable=AsyncMock) as m_cryst,
        patch.object(
            intel_mod.SkillWorkspaceService,
            "hydrate_consumer_cache",
            new_callable=AsyncMock,
            side_effect=RuntimeError("no db"),
        ),
        patch.object(
            intel_mod.SkillWorkspaceService, "create_skill", new_callable=AsyncMock, return_value=detail_payload
        ) as m_create,
        patch.object(
            intel_mod.SkillWorkspaceService, "get_skill_detail", new_callable=AsyncMock, return_value=detail_payload
        ) as m_detail,
        patch.object(
            intel_mod.SkillWorkspaceService, "update_skill", new_callable=AsyncMock, return_value=detail_payload
        ) as m_upd,
        patch.object(
            intel_mod.SkillWorkspaceService,
            "delete_skill",
            new_callable=AsyncMock,
            return_value={"status": "ok", "skill_name": "my-skill", "success": True},
        ) as m_del,
        patch.object(
            intel_mod.SkillWorkspaceService,
            "update_consumers",
            new_callable=AsyncMock,
            return_value={"status": "ok", "slug": "my-skill", "consumers": ["monika"], "count": 1},
        ) as m_cons,
    ):
        # Verify static /skills/crystallized is NOT shadowed by /skills/{slug}!
        m_cryst.return_value = {"skills": [], "total": 0}
        res_cryst = client.get("/api/v1/skills/crystallized")
        assert res_cryst.status_code == 200
        m_cryst.assert_awaited_once()
        m_detail.assert_not_awaited()

        # GET /api/v1/skills works gracefully even if consumer DB hydration is skipped
        assert client.get("/api/v1/skills").status_code == 200

        # CRUD happy paths
        assert client.post("/api/v1/skills", json={"slug": "my-skill", "content": "# Skill"}).status_code == 200
        assert client.get("/api/v1/skills/my-skill").status_code == 200
        assert client.put("/api/v1/skills/my-skill", json={"content": "# Updated"}).status_code == 200
        assert client.put("/api/v1/skills/my-skill/consumers", json={"agent_roles": ["monika"]}).status_code == 200
        assert client.delete("/api/v1/skills/my-skill").status_code == 200

        # Error status propagation
        m_create.side_effect = SkillWorkspaceError("conflict", status_code=409)
        assert client.post("/api/v1/skills", json={"slug": "my-skill", "content": "# Skill"}).status_code == 409
        m_detail.side_effect = SkillWorkspaceError("missing", status_code=404)
        assert client.get("/api/v1/skills/missing").status_code == 404
        m_upd.side_effect = SkillWorkspaceError("protected", status_code=403)
        assert client.put("/api/v1/skills/smc_ict_playbook", json={"content": "# X"}).status_code == 403
        m_del.side_effect = SkillWorkspaceError("protected", status_code=403)
        assert client.delete("/api/v1/skills/smc_ict_playbook").status_code == 403
        m_cons.side_effect = SkillWorkspaceError("bad role", status_code=400)
        assert client.put("/api/v1/skills/my-skill/consumers", json={"agent_roles": ["bad"]}).status_code == 400
