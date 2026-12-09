from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
import yaml

from monika.application.agent.chat.coordinator import ChatAgent
from monika.core.config.schemas import LLMConfig
from monika.core.models.schema import CapabilitiesSpec, ModelCatalogDocument, ModelSpec, ProviderSpec
from monika.interfaces.dashboard.routes import config as config_mod
from monika.interfaces.dashboard.routes import config_models as cm_mod
from monika.interfaces.dashboard.routes.ws import agent_chat as ac_mod
from monika.interfaces.dashboard.routes.ws import common as ws_common


def _seed_settings_yaml(path: Path) -> Path:
    models_path = path.parent / "models.yaml"
    models_doc = ModelCatalogDocument(
        schema_version=1,
        providers={
            "gemini": ProviderSpec(
                id="gemini", display_name="Gemini", base_url="https://generativelanguage.googleapis.com/v1beta"
            ),
            "openai": ProviderSpec(id="openai", display_name="OpenAI", base_url="https://api.openai.com/v1"),
        },
        models={
            "gemini-3.5-flash-lite": ModelSpec(
                id="gemini-3.5-flash-lite",
                provider="gemini",
                wire_model="gemini-3.5-flash-lite",
                cost_tier="free",
                capabilities=CapabilitiesSpec(
                    context_window=1_000_000, supports_tool_calling=True, supports_caching=True
                ),
            ),
            "custom/unused-model": ModelSpec(
                id="custom/unused-model",
                provider="openai",
                wire_model="gpt-custom",
                capabilities=CapabilitiesSpec(context_window=128_000),
                source="user",
            ),
            "custom/fb-single": ModelSpec(id="custom/fb-single", provider="openai", wire_model="custom/fb-single"),
            "custom/fb-list": ModelSpec(id="custom/fb-list", provider="openai", wire_model="custom/fb-list"),
            "custom/fbs": ModelSpec(id="custom/fbs", provider="openai", wire_model="custom/fbs"),
        },
    )
    models_path.write_text(yaml.safe_dump(models_doc.model_dump(mode="json"), sort_keys=False), encoding="utf-8")
    data = {
        "_config_version": 5,
        "llm": {
            "task_roles": {
                "chat_fast": {
                    "primary": "gemini-3.5-flash-lite",
                    "fallback": "custom/fb-single",
                    "fallbacks": ["custom/fbs"],
                    "max_tokens": 4096,
                    "temperature": 0.2,
                },
                "stage1_fundamental": {
                    "primary": "gemini-3.5-flash-lite",
                    "fallback": ["custom/fb-list"],
                    "max_tokens": 8192,
                    "thinking": "medium",
                },
            },
        },
    }
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


def _make_app(authenticated: bool = True, principal_id: str = "owner") -> FastAPI:
    app = FastAPI()

    @app.middleware("http")
    async def _inject_owner(request, call_next):
        request.state.authenticated = authenticated
        request.state.principal_id = principal_id if authenticated else None
        return await call_next(request)

    app.include_router(config_mod.router)
    app.include_router(cm_mod.router)
    app.include_router(ws_common.router)
    return app


def test_custom_model_spec_and_helpers() -> None:
    doc = ModelCatalogDocument(
        providers={"openai": ProviderSpec(id="openai", display_name="OpenAI")},
        models={
            "custom/alpha": ModelSpec(
                id="custom/alpha",
                provider="openai",
                wire_model="custom/alpha",
                capabilities=CapabilitiesSpec(context_window=64000),
                source="user",
            )
        },
    )
    assert LLMConfig().task_roles is None
    assert doc.models["custom/alpha"].provider == "openai"

    assert cm_mod._extract_referenced_models("not-a-dict") == set()
    refs = cm_mod._extract_referenced_models(
        {
            "primary": "m0",
            "fallback_1": "m1",
            "fallback": "m2",
            "fallbacks": ["m3", " "],
        }
    )
    assert refs == {"m0", "m1", "m2", "m3"}
    refs2 = cm_mod._extract_referenced_models({"fallback": ["m4", 123]})
    assert refs2 == {"m4"}

    tiers = ac_mod.extract_tier_models({"llm": {"task_roles": {"chat_fast": {"primary": "fast-x"}}}})
    assert tiers["fast"] == "fast-x"


def test_refresh_active_chat_agents_and_coordinator_reload() -> None:
    good_agent = MagicMock()
    bad_agent = MagicMock()
    bad_agent.reload_llm_settings.side_effect = RuntimeError("boom")
    no_hook = object()

    ac_mod._active_chat_agents.clear()
    ac_mod._active_chat_agents.update({good_agent, bad_agent, no_hook})
    try:
        refreshed = ac_mod.refresh_active_chat_agents_settings({"llm": {"task_roles": {}}})
        assert refreshed == 1
        good_agent.reload_llm_settings.assert_called_once()
    finally:
        ac_mod._active_chat_agents.clear()

    with patch(
        "monika.application.agent.chat.coordinator.get_client_for_task", side_effect=lambda role, s: f"client:{role}"
    ):
        agent = ChatAgent(settings={"llm": {}}, user_id="u1", interface="interactive")
        agent._domain_role_clients["stage1_fundamental"] = "cached"
        agent._active_session_tier = "fast"
        agent._active_session_model = "old"
        new_cfg = {"llm": {"task_roles": {"chat_fast": {"primary": "new-fast"}}}}
        agent.reload_llm_settings(new_cfg)
        assert agent.settings == new_cfg
        assert agent._client_lite == "client:chat_fast"
        assert agent._domain_role_clients == {}
        assert agent._active_session_tier is None
        assert agent._active_session_model is None


def test_config_models_crud_and_live_task_role_patch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings_path = _seed_settings_yaml(tmp_path / "settings.yaml")
    monkeypatch.setattr(config_mod, "_resolve_settings_path", lambda: str(settings_path))

    broadcast_mock = AsyncMock()
    refresh_mock = MagicMock(return_value=1)
    reload_mock = MagicMock(return_value=True)
    app = _make_app()

    with (
        patch.object(cm_mod, "broadcast_live_event", broadcast_mock),
        patch.object(cm_mod, "refresh_active_chat_agents_settings", refresh_mock),
        patch.object(config_mod, "reload_runtime_components", reload_mock),
    ):
        client = TestClient(app)

        # GET /models from file
        res_list = client.get("/api/v1/config/models")
        assert res_list.status_code == 200
        body = res_list.json()
        assert body["count"] == 5
        assert set(body["providers"]) == {"gemini", "openai"}
        by_id = {m["model_id"]: m for m in body["models"]}
        assert {"chat_fast", "stage1_fundamental"}.issubset(set(by_id["gemini-3.5-flash-lite"]["in_use_by"]))
        assert by_id["custom/unused-model"]["in_use_by"] == []

        # POST /models invalid id -> 400
        res_bad = client.post("/api/v1/config/models", json={"model_id": "bad model id!", "provider": "openai"})
        assert res_bad.status_code == 400

        # POST /models validation failure -> 422 (real LLMConfig extra='forbid' failure)
        orig_yaml = settings_path.read_text(encoding="utf-8")
        try:
            corrupted = yaml.safe_load(orig_yaml)
            corrupted["llm"]["unknown_forbidden_field"] = True
            settings_path.write_text(yaml.safe_dump(corrupted, sort_keys=False), encoding="utf-8")
            res_err = client.post("/api/v1/config/models", json={"model_id": "custom/fail", "provider": "openai"})
            assert res_err.status_code == 422
        finally:
            settings_path.write_text(orig_yaml, encoding="utf-8")

        # POST /models valid upsert -> 200 + live broadcast + active agent refresh
        res_add = client.post(
            "/api/v1/config/models",
            json={
                "model_id": "custom/my-fast-v2",
                "provider": "openai",
                "model_name": "my-fast-v2",
                "context_window": 200000,
                "supports_caching": True,
                "cost_tier": "low",
            },
        )
        assert res_add.status_code == 200
        assert res_add.json()["reloaded"] is True
        refresh_mock.assert_called()
        assert broadcast_mock.await_count == 1

        # DELETE /models missing -> 404
        res_404 = client.delete("/api/v1/config/models/does/not/exist")
        assert res_404.status_code == 404

        # DELETE /models in use -> 409
        res_409 = client.delete("/api/v1/config/models/gemini-3.5-flash-lite")
        assert res_409.status_code == 409
        assert "chat_fast" in res_409.json()["in_use_by"]

        # DELETE /models unused with slash path -> 200
        res_del = client.delete("/api/v1/config/models/custom/unused-model")
        assert res_del.status_code == 200

        # PATCH /task-roles unknown -> 400
        res_unk = client.patch("/api/v1/config/task-roles/nonexistent_role", json={"primary": "custom/my-fast-v2"})
        assert res_unk.status_code == 400

        # PATCH /task-roles empty body -> 400
        res_empty = client.patch("/api/v1/config/task-roles/chat_fast", json={})
        assert res_empty.status_code == 400

        # PATCH /task-roles schema validation error -> 422
        res_schema_err = client.patch(
            "/api/v1/config/task-roles/chat_fast",
            json={"primary": None},
        )
        assert res_schema_err.status_code == 422

        # PATCH /task-roles headroom violation -> 422 (max_tokens < thinking_budget + reserve)
        res_headroom = client.patch(
            "/api/v1/config/task-roles/stage1_fundamental",
            json={"max_tokens": 2048, "thinking": "high", "thinking_budget": 8192},
        )
        assert res_headroom.status_code == 422
        assert res_headroom.json()["status"] == "headroom_error"

        # PATCH /task-roles valid update via legacy alias + clearing optional field + list/fallback + compatibility error
        res_patch = client.patch(
            "/api/v1/config/task-roles/chat_telegram",
            json={
                "primary": "custom/my-fast-v2",
                "fallback_1": "custom/fb-single",
                "fallbacks": ["custom/fbs"],
                "temperature": 0.15,
            },
        )
        assert res_patch.status_code == 200
        pdata = res_patch.json()
        assert pdata["role"] == "chat_fast"
        assert pdata["resolved_from"] == "chat_telegram"
        assert pdata["tier_models"]["fast"] == "custom/my-fast-v2"
        last_event_payload = broadcast_mock.await_args_list[-1].args[1]
        assert last_event_payload["tier_models"]["fast"] == "custom/my-fast-v2"
        assert "chat_fast" in last_event_payload["task_roles"]

        assert (
            client.patch(
                "/api/v1/config/task-roles/chat_fast", json={"primary": "nonexistent/not-in-catalog"}
            ).status_code
            == 422
        )

    # _store_for_settings_path matching global store + POST/PATCH without existing settings.yaml + non-llm fallback
    from monika.core.models.store import ModelCatalogStore

    global_store = ModelCatalogStore.get_instance()
    assert cm_mod._store_for_settings_path(global_store.resolve_active_path().parent / "settings.yaml") is global_store

    missing_path = tmp_path / "missing_settings.yaml"
    monkeypatch.setattr(config_mod, "_resolve_settings_path", lambda: str(missing_path))
    assert cm_mod._read_raw_yaml_sync(missing_path) == {}
    with (
        patch.object(cm_mod, "broadcast_live_event", AsyncMock()),
        patch.object(cm_mod, "refresh_active_chat_agents_settings", MagicMock(return_value=0)),
        patch.object(config_mod, "reload_runtime_components", MagicMock(return_value=True)),
    ):
        assert (
            TestClient(app)
            .post("/api/v1/config/models", json={"model_id": "custom/no-settings", "provider": "openai"})
            .status_code
            == 200
        )
    with patch.object(cm_mod, "resolve_container_dependency", return_value={"other": 1}):
        res_nolim = TestClient(app).get("/api/v1/config/models")
        assert res_nolim.status_code == 200
    with patch.object(
        cm_mod, "resolve_container_dependency", return_value={"llm": {"model_catalog": {"m": {}}, "providers": {}}}
    ):
        res_fb = TestClient(app).get("/api/v1/config/models")
        assert res_fb.status_code == 200
        assert res_fb.json()["count"] == 1
    with patch.object(
        cm_mod, "resolve_container_dependency", return_value={"llm": {"model_catalog": "not-a-dict", "providers": None}}
    ):
        res_empty_cat = TestClient(app).get("/api/v1/config/models")
        assert res_empty_cat.status_code == 200
        assert res_empty_cat.json()["count"] == 0

    # Patch temperature only (no model slot candidates) & global_store path alignment
    (tmp_path / "global_cfg").mkdir(parents=True, exist_ok=True)
    settings_path_global = _seed_settings_yaml(tmp_path / "global_cfg" / "settings.yaml")
    models_path_global = settings_path_global.parent / "models.yaml"
    models_path_global.write_text((tmp_path / "models.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    global_store.configure_paths(models_path=models_path_global)
    monkeypatch.setattr(config_mod, "_resolve_settings_path", lambda: str(settings_path_global))
    try:
        with (
            patch.object(cm_mod, "broadcast_live_event", AsyncMock()),
            patch.object(cm_mod, "refresh_active_chat_agents_settings", MagicMock(return_value=0)),
            patch.object(config_mod, "reload_runtime_components", MagicMock(return_value=True)),
        ):
            r_temp = TestClient(app).patch("/api/v1/config/task-roles/chat_fast", json={"temperature": 0.2})
            assert r_temp.status_code == 200
            r_global_slot = TestClient(app).patch(
                "/api/v1/config/task-roles/chat_fast", json={"primary": "gemini-3.5-flash-lite"}
            )
            assert r_global_slot.status_code == 200
    finally:
        global_store.clear_path_overrides()


def test_session_routes_crud_and_ownership_enforcement() -> None:
    app_op = _make_app()
    client_op = TestClient(app_op)

    with (
        patch(
            "monika.application.services.session_history_service.SessionHistoryService.list_sessions",
            new_callable=AsyncMock,
        ) as m_list,
        patch(
            "monika.application.services.session_history_service.SessionHistoryService.get_session_messages",
            new_callable=AsyncMock,
        ) as m_msgs,
        patch(
            "monika.application.services.session_history_service.SessionHistoryService.rename_session",
            new_callable=AsyncMock,
        ) as m_ren,
        patch(
            "monika.application.services.session_history_service.SessionHistoryService.delete_session",
            new_callable=AsyncMock,
        ) as m_del,
    ):
        m_list.return_value = [
            {
                "session_id": "dash:operator:abc",
                "source": "dashboard",
                "channel": "web",
                "title": "My Chat",
                "message_count": 2,
                "last_active": "2026-12-04T00:00:00+00:00",
                "first_active": "2026-12-04T00:00:00+00:00",
                "last_message": "hi",
                "last_role": "user",
            }
        ]
        m_msgs.return_value = [
            {
                "id": 1,
                "session_id": "dash:operator:abc",
                "role": "user",
                "message": "hi",
                "timestamp": "2026-12-04T00:00:00+00:00",
            }
        ]
        res_list = client_op.get("/api/v1/sessions?channel=web&search=my")
        assert res_list.status_code == 200
        assert res_list.json()[0]["title"] == "My Chat"
        res_msgs = client_op.get("/api/v1/sessions/dash:operator:abc/messages")
        assert res_msgs.status_code == 200
        assert res_msgs.json()[0]["message"] == "hi"

        # Invalid session_id format -> 403; unauthenticated caller -> 401
        assert client_op.patch("/api/v1/sessions/bad!sid", json={"title": "Hijack"}).status_code == 403
        assert client_op.delete("/api/v1/sessions/bad!sid").status_code == 403
        unauth_client = TestClient(_make_app(authenticated=False))
        assert unauth_client.patch("/api/v1/sessions/dash:operator:abc", json={"title": "Hijack"}).status_code == 401
        assert unauth_client.delete("/api/v1/sessions/dash:operator:abc").status_code == 401

        # Whitespace title -> 422
        assert client_op.patch("/api/v1/sessions/dash:operator:abc", json={"title": "   "}).status_code == 422

        # Missing session -> 404
        m_ren.return_value = False
        assert client_op.patch("/api/v1/sessions/dash:operator:abc", json={"title": "Renamed"}).status_code == 404
        m_del.return_value = {"existed": False, "deleted_messages": 0}
        assert client_op.delete("/api/v1/sessions/dash:operator:abc").status_code == 404

        # Valid owner rename & delete -> 200
        m_ren.return_value = True
        r_ok = client_op.patch("/api/v1/sessions/dash:operator:abc", json={"title": "Renamed"})
        assert r_ok.status_code == 200
        assert r_ok.json()["title"] == "Renamed"

        m_del.return_value = {"existed": True, "deleted_messages": 4}
        d_ok = client_op.delete("/api/v1/sessions/dash:operator:abc")
        assert d_ok.status_code == 200
        assert d_ok.json()["deleted_messages"] == 4
