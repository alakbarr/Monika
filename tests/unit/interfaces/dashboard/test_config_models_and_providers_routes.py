"""Unit tests for UDMC Dashboard REST endpoints (`/api/v1/config/{models,providers}*`) & route policy."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
import yaml

from monika.core.models.schema import (
    CapabilitiesSpec,
    DiscoveredCatalogDocument,
    DiscoveredModelEntry,
    ModelCatalogDocument,
    ModelSpec,
    PricingSpec,
    ProviderDiscoveryRecord,
    ProviderSpec,
)
from monika.core.models.store import ModelCatalogStore
from monika.core.security.api_route_policy import (
    API_CLASS_HARD_DENIED,
    API_CLASS_MUTATE_HITL,
    API_CLASS_READ_SAFE,
    canonicalize_api_request_path,
    classify_api_route,
)
from monika.domain.ports.model_discovery_port import (
    DiscoveredModelEntry as PortDiscoveredEntry,
    ModelDiscoveryPort,
    ProviderDiscoveryResult,
)
from monika.interfaces.dashboard.rbac import Role
from monika.interfaces.dashboard.routes import config as config_mod
from monika.interfaces.dashboard.routes import config_models as cm_mod


def _make_admin_app(settings_path: Path) -> tuple[FastAPI, ModelCatalogStore]:
    app = FastAPI()

    @app.middleware("http")
    async def _inject_admin_role(request, call_next):
        request.state.role = Role.ADMIN
        return await call_next(request)

    app.include_router(cm_mod.config_models_router)
    models_path = settings_path.parent / "models.yaml"
    disc_path = settings_path.parent / "discovered_catalog.json"

    doc = ModelCatalogDocument(
        schema_version=1,
        providers={
            "openai": ProviderSpec(id="openai", display_name="OpenAI", kind="direct", protocol="openai_chat"),
            "openrouter": ProviderSpec(
                id="openrouter",
                display_name="OpenRouter",
                kind="router",
                protocol="openai_chat",
                base_url="https://openrouter.ai/api/v1",
            ),
        },
        models={
            "openai/gpt-4o": ModelSpec(
                id="openai/gpt-4o",
                provider="openai",
                wire_model="gpt-4o",
                tags=["fast"],
                capabilities=CapabilitiesSpec(context_window=128000, max_output_tokens=16384),
                source="user",
            ),
            "meta-llama/llama-3.3-70b-instruct:free": ModelSpec(
                id="meta-llama/llama-3.3-70b-instruct:free",
                provider="openrouter",
                wire_model="meta-llama/llama-3.3-70b-instruct:free",
                tags=["free"],
                cost_tier="free",
                pricing=PricingSpec(is_free=True, billing_mode="free"),
                source="seed",
            ),
        },
    )
    models_path.write_text(
        yaml.safe_dump(doc.model_dump(mode="json", exclude_none=True), sort_keys=False), encoding="utf-8"
    )
    settings_path.write_text(
        yaml.safe_dump(
            {
                "_config_version": 5,
                "app_name": "Monika",
                "paper_trading": {"enabled": True},
                "llm": {"task_roles": {"chat_fast": {"primary": "openai/gpt-4o"}}},
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    disc_doc = DiscoveredCatalogDocument(
        schema_version=1,
        providers={
            "openrouter": ProviderDiscoveryRecord(
                status="ok",
                fetched_at="2026-12-07T02:00:00Z",
                models=[
                    DiscoveredModelEntry(
                        id="qwen/qwen-3-32b:free",
                        provider="openrouter",
                        wire_model="qwen/qwen-3-32b:free",
                        pricing=PricingSpec(is_free=True, billing_mode="free"),
                    )
                ],
            ),
            "orphan_prov": ProviderDiscoveryRecord(
                status="ok",
                fetched_at="2026-12-07T02:00:00Z",
                models=[
                    DiscoveredModelEntry(
                        id="orphan/disc",
                        provider="orphan_prov",
                        wire_model="orphan/disc",
                    )
                ],
            ),
        },
    )
    disc_path.write_text(disc_doc.model_dump_json(indent=2), encoding="utf-8")
    return app, ModelCatalogStore(models_path=models_path, discovery_path=disc_path)


def test_api_route_policy_udmc_models_and_providers() -> None:
    assert classify_api_route("GET", "/api/v1/config/models").policy_class == API_CLASS_READ_SAFE
    assert classify_api_route("GET", "/api/v1/config/models/discovery").policy_class == API_CLASS_READ_SAFE
    assert classify_api_route("GET", "/api/v1/config/providers").policy_class == API_CLASS_READ_SAFE
    assert classify_api_route("GET", "/api/v1/config/providers/openrouter").policy_class == API_CLASS_READ_SAFE

    assert classify_api_route("POST", "/api/v1/config/models/discover").policy_class == API_CLASS_MUTATE_HITL
    assert classify_api_route("POST", "/api/v1/config/models/import").policy_class == API_CLASS_MUTATE_HITL

    ok, canon, _ = canonicalize_api_request_path("/api/v1/config/models/meta-llama%2Fllama-3.3-70b-instruct%3Afree")
    assert ok and canon == "/api/v1/config/models/meta-llama/llama-3.3-70b-instruct:free"
    assert classify_api_route("PUT", canon).policy_class == API_CLASS_MUTATE_HITL
    assert classify_api_route("DELETE", canon).policy_class == API_CLASS_MUTATE_HITL

    # Reserved endpoints must NEVER collide with {model_id} wildcard regex
    assert classify_api_route("DELETE", "/api/v1/config/models/test").policy_class != API_CLASS_MUTATE_HITL
    assert classify_api_route("PUT", "/api/v1/config/models/discover").policy_class != API_CLASS_MUTATE_HITL
    assert classify_api_route("POST", "/api/v1/config/models/test").policy_class == API_CLASS_HARD_DENIED
    assert classify_api_route("POST", "/api/v1/config/providers").policy_class == API_CLASS_HARD_DENIED
    assert classify_api_route("PUT", "/api/v1/config/providers/openrouter").policy_class == API_CLASS_HARD_DENIED
    assert classify_api_route("DELETE", "/api/v1/config/providers/openrouter").policy_class == API_CLASS_HARD_DENIED
    assert classify_api_route("POST", "/api/v1/config/providers/openrouter/test").policy_class == API_CLASS_HARD_DENIED


def test_config_models_and_providers_full_crud_discovery_and_replace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    settings_path = tmp_path / "settings.yaml"
    app, sibling_store = _make_admin_app(settings_path)
    monkeypatch.setattr(config_mod, "_resolve_settings_path", lambda: str(settings_path))

    class _StubPort(ModelDiscoveryPort):
        async def discover_provider(self, provider_id: str, *, timeout: float = 15.0) -> ProviderDiscoveryResult:
            return ProviderDiscoveryResult(provider_id=provider_id, status="ok", fetched_at="2026-12-07T03:00:00Z")

        async def discover_all(
            self,
            *,
            provider_ids: tuple[str, ...] | None = None,
            include_cli: bool = True,
            timeout: float = 15.0,
        ) -> dict[str, ProviderDiscoveryResult]:
            target = (provider_ids or ("openrouter",))[0]
            return {
                target: ProviderDiscoveryResult(
                    provider_id=target,
                    status="ok",
                    fetched_at="2026-12-07T03:00:00Z",
                    models=(
                        PortDiscoveredEntry(
                            id="qwen/qwen-3-32b:free",
                            provider="openrouter",
                            wire_model="qwen/qwen-3-32b:free",
                            is_free=True,
                            billing_mode="free",
                        ),
                    ),
                )
            }

        async def probe_model(self, model_id: str, *, provider_id: str | None = None, timeout: float = 15.0):
            raise NotImplementedError

    from monika.core.container import ServiceContainer, get_container

    get_container().register_instance("model_discovery_port", _StubPort())
    request.addfinalizer(ServiceContainer.reset)

    with (
        patch.object(cm_mod, "ensure_infra_ports_registered", MagicMock()),
        patch.object(cm_mod, "broadcast_live_event", AsyncMock()),
        patch.object(cm_mod, "refresh_active_chat_agents_settings", MagicMock(return_value=1)),
        patch.object(config_mod, "reload_runtime_components", MagicMock(return_value=True)),
        patch.object(cm_mod, "store_for_settings_path", return_value=sibling_store),
    ):
        client = TestClient(app)

        # Filtered GET /models
        assert client.get("/api/v1/config/models?provider=openrouter").json()["count"] == 1
        assert client.get("/api/v1/config/models?status=deprecated").json()["count"] == 0
        assert client.get("/api/v1/config/models?tag=free").json()["count"] == 1
        assert client.get("/api/v1/config/models?q=llama").json()["count"] == 1

        # Discovery snapshot + trigger sync + bulk import
        assert client.get("/api/v1/config/models/discovery").json()["total_discovered"] == 2
        assert client.post("/api/v1/config/models/discover", json={"provider_ids": ["openrouter"]}).status_code == 200
        assert client.post("/api/v1/config/models/import", json={}).status_code == 400
        imp = client.post(
            "/api/v1/config/models/import",
            json={
                "model_ids": ["qwen/qwen-3-32b:free", "openai/gpt-4o", "missing/disc", "orphan/disc"],
                "models": [
                    {
                        "model_id": "custom/import-full",
                        "provider": "openai",
                        "wire_model": "gpt-custom",
                        "display_name": "Custom Imp",
                        "default_thinking": "high",
                        "reasoning_style": "effort",
                        "reasoning_levels": ["low", "high"],
                        "input_per_1m": 1.2,
                        "output_per_1m": 3.4,
                        "is_free": False,
                        "base_url": None,
                        "aliases": ["imp-alias"],
                        "tags": ["research"],
                        "deprecated": False,
                    },
                    {"model_id": "custom/orphan", "provider": "nonexistent_p"},
                ],
            },
        )
        assert imp.status_code == 200 and imp.json()["count"] == 2
        assert "openai/gpt-4o" in imp.json()["skipped"]
        assert len(imp.json()["errors"]) == 3
        assert (
            client.post("/api/v1/config/models/import", json={"model_ids": ["missing/only"]}).json()["status"]
            == "error"
        )

        # PUT /models/{model_id:path} with slash+colon, reserved rejection, missing provider error, and deprecation
        assert client.put("/api/v1/config/models/test", json={"display_name": "bad"}).status_code == 400
        assert (
            client.put("/api/v1/config/models/brand-new/no-prov", json={"display_name": "no-prov"}).status_code == 422
        )
        upd = client.put(
            "/api/v1/config/models/meta-llama/llama-3.3-70b-instruct:free",
            json={"display_name": "Llama Free Updated", "deprecated": True},
        )
        assert upd.status_code == 200
        assert (
            client.put(
                "/api/v1/config/models/meta-llama/llama-3.3-70b-instruct:free",
                json={"status": "unavailable_upstream"},
            ).status_code
            == 200
        )
        assert (
            client.put(
                "/api/v1/config/models/meta-llama/llama-3.3-70b-instruct:free", json={"deprecated": False}
            ).status_code
            == 200
        )

        # DELETE with replace_with: invalid replacement -> 422, valid atomic replace -> 200
        assert client.delete("/api/v1/config/models/openai/gpt-4o?replace_with=does-not-exist").status_code == 422
        del_rep = client.delete(
            "/api/v1/config/models/openai/gpt-4o?replace_with=meta-llama/llama-3.3-70b-instruct:free"
        )
        assert (
            del_rep.status_code == 200 and del_rep.json()["replaced_with"] == "meta-llama/llama-3.3-70b-instruct:free"
        )

        # Providers CRUD + probe
        provs = client.get("/api/v1/config/providers").json()["providers"]
        assert any(p["id"] == "openrouter" for p in provs)
        assert client.get("/api/v1/config/providers/openrouter").status_code == 200
        assert client.get("/api/v1/config/providers/unknown_p").status_code == 404

        assert client.post("/api/v1/config/providers", json={"display_name": "No ID"}).status_code == 400
        assert client.post("/api/v1/config/providers", json={"id": "BAD ID!"}).status_code == 400
        assert (
            client.post(
                "/api/v1/config/providers",
                json={"id": "bad_ssrf", "base_url": "http://192.168.1.20:8000/v1", "allow_local_endpoint": False},
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/v1/config/providers",
                json={
                    "id": "lan_vllm",
                    "kind": "local",
                    "base_url": "http://192.168.1.20:8000/v1",
                    "allow_local_endpoint": True,
                },
            ).status_code
            == 200
        )
        assert client.put("/api/v1/config/providers/lan_vllm", json={"display_name": "Updated LAN"}).status_code == 200

        assert client.post("/api/v1/config/providers/ghost/test").status_code == 404
        pr = client.post("/api/v1/config/providers/openrouter/test")
        assert pr.status_code == 200 and pr.json()["ok"] is True

        assert client.delete("/api/v1/config/providers/ghost").status_code == 404
        assert client.delete("/api/v1/config/providers/openrouter").status_code == 409
        assert client.delete("/api/v1/config/providers/lan_vllm?force_cascade=true").status_code == 200
