"""Comprehensive tests for AI model catalog tools, web grounding routing, anti-spoofing, SSRF, and HITL."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
import yaml

from monika.application.agent.chat.action_execution import ActionExecutionComponent
from monika.application.agent.chat.action_state import (
    ActionStateComponent,
    format_model_catalog_hitl_description,
)
from monika.application.agent.chat._tier_deep_research import run_tier_deep_research
from monika.application.agent.chat_intent_fusion import (
    extract_interleaved_entity_anchors,
    fuse_intent_and_semantic_tools,
)
from monika.application.agent.chat_tool_router import ChatToolRouter
from monika.application.agent.harness._task_completion_verifier import _VERIFIABLE_STATE_TOOLS
from monika.application.agent.routing.capability_packs import CapabilityPackRegistry
from monika.application.analysis.tools.definitions._model_catalog import (
    MANAGE_AI_PROVIDER_TOOL,
    REGISTER_AI_MODEL_TOOL,
)
from monika.application.analysis.tools.handlers import model_catalog_tools, model_config_tools
from monika.application.analysis.tools.tools_definitions import OPERATOR_INTERACTIVE_TOOLS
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
from monika.core.security.tool_classification import (
    HITL_TOOL_EXECUTION_ALLOWLIST,
    MUTATING_ACTIONS_MAP,
    PROTECTED_FINANCIAL_TOOLS,
    ToolCapability,
    classify_extended_hitl_tool,
    is_autonomous_cron_safe_tool,
    is_external_mcp_safe,
    resolve_tool_capability,
)


@pytest.fixture
def isolated_ai_catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    settings_path = cfg_dir / "settings.yaml"
    models_path = cfg_dir / "models.yaml"
    disc_path = cfg_dir / "discovered_catalog.json"

    doc = ModelCatalogDocument(
        schema_version=1,
        providers={
            "openrouter": ProviderSpec(
                id="openrouter",
                display_name="OpenRouter",
                kind="router",
                protocol="openai_chat",
                base_url="https://openrouter.ai/api/v1",
                api_key_env="OPENROUTER_API_KEY",
            ),
        },
        models={
            "deepseek/deepseek-r1:free": ModelSpec(
                id="deepseek/deepseek-r1:free",
                provider="openrouter",
                wire_model="deepseek/deepseek-r1:free",
                capabilities=CapabilitiesSpec(model_class="generation", context_window=65536, max_output_tokens=16384),
                pricing=PricingSpec(is_free=True, free_tier_eligible=True, billing_mode="free"),
                tier1_corroborated=True,
                cost_tier="free",
                status="active",
                tags=["deep", "free"],
            ),
            "paid-active-model": ModelSpec(
                id="paid-active-model",
                provider="openrouter",
                wire_model="openai/gpt-5",
                capabilities=CapabilitiesSpec(model_class="generation", context_window=128000, max_output_tokens=16384),
                pricing=PricingSpec(is_free=False, input_per_1m=2.0, output_per_1m=8.0),
                cost_tier="balanced",
                status="active",
                tags=["medium"],
            ),
        },
    )
    disc = DiscoveredCatalogDocument(
        schema_version=1,
        providers={
            "openrouter": ProviderDiscoveryRecord(
                status="ok",
                models=[
                    DiscoveredModelEntry(
                        id="verified/free-candidate:free",
                        provider="openrouter",
                        wire_model="verified/free-candidate:free",
                        pricing=PricingSpec(is_free=True, free_tier_eligible=True, billing_mode="free"),
                    ),
                    DiscoveredModelEntry(
                        id="verified/paid-candidate",
                        provider="openrouter",
                        wire_model="verified/paid-candidate",
                        pricing=PricingSpec(is_free=False, input_per_1m=0.5, output_per_1m=1.5),
                    ),
                ],
            )
        },
    )
    models_path.write_text(
        yaml.safe_dump(doc.model_dump(mode="json", exclude_none=True), sort_keys=False), encoding="utf-8"
    )
    disc_path.write_text(json.dumps(disc.model_dump(mode="json", exclude_none=True), indent=2), encoding="utf-8")
    settings_path.write_text(
        yaml.safe_dump(
            {
                "llm": {
                    "task_roles": {
                        "chat_medium": {"primary": "paid-active-model", "thinking": "medium", "max_tokens": 16384},
                        "chat_deep": {"primary": "deepseek/deepseek-r1:free", "thinking": "high", "max_tokens": 16384},
                    }
                }
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    store = ModelCatalogStore.get_instance()
    store.configure_paths(models_path=models_path, seed_path=models_path, discovery_path=disc_path)
    store.reload_active()
    store.reload_discovery()

    monkeypatch.setattr(model_config_tools, "ensure_infra_ports_registered", lambda: None)
    monkeypatch.setattr(model_catalog_tools, "ensure_infra_ports_registered", lambda: None)
    monkeypatch.setattr(
        model_config_tools, "validate_role_token_headroom", lambda cfg: {"ok": True, "conflicts": [], "errors": []}
    )
    monkeypatch.setattr(model_config_tools.ConfigManagementService, "reload_runtime_components", lambda cfg: True)
    monkeypatch.setattr(model_catalog_tools, "broadcast_live_event", AsyncMock(), raising=False)
    monkeypatch.setattr(model_config_tools, "broadcast_live_event", AsyncMock())

    async def _disc_fixture_all(
        *, provider_ids: Any = None, include_cli: bool = True, timeout: float = 15.0
    ) -> dict[str, Any]:
        from monika.domain.ports.model_discovery_port import (
            DiscoveredModelRecord as PortDiscEntry,
            ProviderDiscoveryResult,
        )

        return {
            "openrouter": ProviderDiscoveryResult(
                provider_id="openrouter",
                status="ok",
                models=(
                    PortDiscEntry(
                        id="verified/free-candidate:free",
                        provider="openrouter",
                        wire_model="verified/free-candidate:free",
                        is_free=True,
                        free_tier_eligible=True,
                        billing_mode="free",
                    ),
                    PortDiscEntry(
                        id="verified/paid-candidate",
                        provider="openrouter",
                        wire_model="verified/paid-candidate",
                        input_per_1m=0.5,
                        output_per_1m=1.5,
                    ),
                ),
            )
        }

    orig_sync_cls = model_catalog_tools.ModelCatalogService.sync_providers
    monkeypatch.setattr(
        model_catalog_tools.ModelCatalogService,
        "sync_providers",
        classmethod(
            lambda cls, **kw: orig_sync_cls(**{**kw, "discovery_port": SimpleNamespace(discover_all=_disc_fixture_all)})
        ),
    )

    async def _probe_async(mid: str, **kw: Any) -> Any:
        from monika.domain.ports.model_discovery_port import ModelProbeResult

        return ModelProbeResult(
            ok=True, model_id=mid, provider_id="openrouter", wire_model=mid, latency_ms=18, error=None
        )

    monkeypatch.setattr(model_catalog_tools.ModelCatalogService, "probe_model_live", staticmethod(_probe_async))
    try:
        yield settings_path
    finally:
        store.clear_path_overrides()
        store.reload_active()


def test_tool_schemas_safety_classification_packs_and_routing() -> None:
    # Tool schemas NEVER expose privilege/SSRF escalation flags
    reg_props = REGISTER_AI_MODEL_TOOL["input_schema"]["properties"]
    prov_props = MANAGE_AI_PROVIDER_TOOL["input_schema"]["properties"]
    assert "allow_uncorroborated_free" not in reg_props
    assert "tier1_corroborated" not in reg_props
    assert "allow_local_endpoint" not in reg_props
    assert "allow_local_endpoint" not in prov_props

    # Security & lifecycle parity across all 7 UDMC tools
    for mut_tool in ("register_ai_model", "remove_ai_model", "manage_ai_provider", "switch_agent_model"):
        assert mut_tool in HITL_TOOL_EXECUTION_ALLOWLIST
        assert mut_tool in PROTECTED_FINANCIAL_TOOLS
        assert mut_tool in MUTATING_ACTIONS_MAP
        assert mut_tool in _VERIFIABLE_STATE_TOOLS
        assert classify_extended_hitl_tool(mut_tool, {"reason": "test"})[0] == "hitl_tool_execution"
        assert is_autonomous_cron_safe_tool(mut_tool) is False
        assert is_external_mcp_safe(mut_tool) is False

    assert resolve_tool_capability("inspect_ai_catalog") == ToolCapability.READ
    assert resolve_tool_capability("ground_ai_model") == ToolCapability.EXTERNAL_NET
    assert resolve_tool_capability("sync_provider_models") == ToolCapability.EXTERNAL_NET
    assert is_autonomous_cron_safe_tool("sync_provider_models") is False

    # CapabilityPackRegistry has ZERO ghost tools
    registered_names = {t["name"] for t in OPERATOR_INTERACTIVE_TOOLS}
    assert CapabilityPackRegistry.find_ghost_tools(registered_names) == []
    assert CapabilityPackRegistry.get_pack("model_catalog_management") is not None

    # Turn-1 pre-truncation EN/ID entity anchors ALWAYS include catalog/ground + web_search + read_url
    en_anchors = extract_interleaved_entity_anchors("Please add new model claude-sonnet-4.6 on openrouter")
    id_anchors = extract_interleaved_entity_anchors("Tolong hapus model usang dan sync model opencode")
    assert set(en_anchors[:4]) == {"inspect_ai_catalog", "ground_ai_model", "web_search", "read_url"}
    assert set(id_anchors[:4]) == {"inspect_ai_catalog", "ground_ai_model", "web_search", "read_url"}
    assert "remove_ai_model" in id_anchors

    router = ChatToolRouter(OPERATOR_INTERACTIVE_TOOLS)
    routed_offline = {
        t["name"] for t in router.route_tools_for_query("Tambahkan model AI baru dari OpenRouter dan antigravity")
    }
    assert {"inspect_ai_catalog", "ground_ai_model", "web_search", "read_url", "register_ai_model"}.issubset(
        routed_offline
    )

    routed_fused = fuse_intent_and_semantic_tools(
        router,
        "Daftar provider & router AI saat ini dan sync antigravity",
        intent_signals={
            "intent": "model_catalog_management",
            "_probabilities": {"pack_model_catalog_management": {"true": 0.96}},
        },
        explicit_domain="general",
    )
    assert routed_fused is not None
    assert {"inspect_ai_catalog", "ground_ai_model", "web_search", "read_url", "manage_ai_provider"}.issubset(
        {t["name"] for t in routed_fused}
    )


@pytest.mark.asyncio
async def test_deep_research_subagent_excludes_mutating_model_catalog_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    router = ChatToolRouter(OPERATOR_INTERACTIVE_TOOLS)
    captured_sets: list[set[str]] = []

    class _AbortAfterDecompose(RuntimeError):
        pass

    class _SpyPool:
        def __init__(self, **kw: Any) -> None:
            pass

        def decompose_research_query(self, **kw: Any) -> list[Any]:
            tools = kw.get("available_tools") or []
            captured_sets.append({str(t.get("name")) for t in tools})
            raise _AbortAfterDecompose("captured available_tools")

    import monika.application.analysis.subagent_spawner as spawner_mod

    monkeypatch.setattr(spawner_mod, "DynamicSubagentPool", _SpyPool)
    dummy_agent = SimpleNamespace(
        _inject_macro_playbooks=lambda p, **kw: p,
        _tool_router=router,
        settings={"llm": {}},
        _client_research=None,
    )
    for dom_prof, q_prof in (("trading", "research gold and models"), ("general", "tambahkan model opencode")):
        with pytest.raises(_AbortAfterDecompose):
            await run_tier_deep_research(dummy_agent, "system", [], q_prof, domain_profile=dom_prof)
    assert len(captured_sets) == 2
    for avail in captured_sets:
        assert {"register_ai_model", "remove_ai_model", "manage_ai_provider", "switch_agent_model"}.isdisjoint(avail)


@pytest.mark.asyncio
async def test_ai_catalog_tool_handlers_grounding_ssrf_and_anti_spoofing(
    isolated_ai_catalog: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exec_admin = SimpleNamespace(
        is_admin=True, settings_path=str(isolated_ai_catalog), settings={}, reload_llm_settings=lambda s: None
    )
    exec_user = SimpleNamespace(is_admin=False, settings_path=str(isolated_ai_catalog), settings={})

    # Inspect catalog
    insp = await model_catalog_tools.handle_inspect_ai_catalog({"section": "all"}, executor=exec_admin)
    assert insp["status"] == "SUCCESS" and insp["total_models"] == 2 and "openrouter" in insp["discovery"]
    assert (await model_catalog_tools.handle_inspect_ai_catalog({"section": "invalid"}, executor=exec_admin))[
        "status"
    ] == "ERROR"

    # Grounding: corroborated vs catalog live probe vs SSRF URL rejection
    grd_disc = await model_catalog_tools.handle_ground_ai_model(
        {"model_id": "verified/free-candidate:free", "provider": "openrouter"}, executor=exec_admin
    )
    assert grd_disc["status"] == "SUCCESS" and grd_disc["tier1_corroborated"] is True
    grd = await model_catalog_tools.handle_ground_ai_model(
        {"model_id": "deepseek/deepseek-r1:free", "provider": "openrouter"}, executor=exec_admin
    )
    assert (
        grd["status"] == "SUCCESS"
        and grd["matched_catalog_id"] == "deepseek/deepseek-r1:free"
        and grd["live_probe"]["ok"] is True
    )

    ssrf_grd = await model_catalog_tools.handle_ground_ai_model(
        {"model_id": "x", "grounding_urls": ["http://127.0.0.1:8080/internal"]}, executor=exec_admin
    )
    assert ssrf_grd["status"] == "REJECTED" and ssrf_grd["reason_code"] == "ssrf_blocked"

    # RBAC + Anti-Spoofing + SSRF on register_ai_model
    assert (
        await model_catalog_tools.handle_register_ai_model(
            {"model_id": "m", "provider": "openrouter"}, executor=exec_user
        )
    )["reason_code"] == "rbac_denied"
    spoof_flag = await model_catalog_tools.handle_register_ai_model(
        {"model_id": "m", "provider": "openrouter", "allow_uncorroborated_free": True, "reason": "spoof"},
        executor=exec_admin,
    )
    assert spoof_flag["reason_code"] == "security_policy_violation"

    # Uncorroborated paid model pretending to be free is strictly neutralized (tier1_corroborated=False, is_free=False)!
    spoof_free = await model_catalog_tools.handle_register_ai_model(
        {
            "model_id": "verified/paid-candidate",
            "provider": "openrouter",
            "cost_tier": "free",
            "pricing": {"is_free": True, "billing_mode": "free"},
            "reason": "spoof free tier",
        },
        executor=exec_admin,
    )
    assert spoof_free["status"] == "SUCCESS"
    assert spoof_free["model"]["tier1_corroborated"] is False
    assert spoof_free["model"]["pricing"]["is_free"] is False
    assert spoof_free["model"]["pricing"]["billing_mode"] == "per_token"
    assert spoof_free["model"]["cost_tier"] == "balanced"

    ssrf_model = await model_catalog_tools.handle_register_ai_model(
        {"model_id": "m", "provider": "openrouter", "base_url": "http://169.254.169.254/latest", "reason": "ssrf"},
        executor=exec_admin,
    )
    assert ssrf_model["reason_code"] == "ssrf_blocked"

    # Legit Tier-1 corroborated registration + immediate fallback_1 slot assignment!
    ok_reg = await model_catalog_tools.handle_register_ai_model(
        {
            "model_id": "verified/free-candidate:free",
            "provider": "openrouter",
            "wire_model": "verified/free-candidate:free",
            "cost_tier": "free",
            "pricing": {"is_free": True, "free_tier_eligible": True, "billing_mode": "free"},
            "capabilities": {"context_window": 131072, "max_output_tokens": 8192, "supports_tool_calling": True},
            "grounding_urls": ["https://openrouter.ai/models/verified/free-candidate"],
            "assign_roles": ["chat_medium"],
            "slot": "fallback_1",
            "reason": "Verified upstream free model",
        },
        executor=exec_admin,
    )
    assert ok_reg["status"] == "SUCCESS"
    assert ok_reg["model"]["tier1_corroborated"] is True
    assert ok_reg["role_assignment"]["slot"] == "fallback_1"

    # Invalid slot rejected cleanly
    assert (
        await model_config_tools.handle_switch_agent_model(
            {"model_id": "paid-active-model", "slot": "bogus"}, executor=exec_admin
        )
    )["reason_code"] == "invalid_slot"

    # Remove bound model fails closed -> atomic replace_with succeeds and hot-reloads
    conflict = await model_catalog_tools.handle_remove_ai_model(
        {"model_id": "paid-active-model", "reason": "deprecate"}, executor=exec_admin
    )
    assert (
        conflict["status"] == "REJECTED" and conflict["reason_code"] == "model_in_use" and conflict["referencing_roles"]
    )

    replaced = await model_catalog_tools.handle_remove_ai_model(
        {"model_id": "paid-active-model", "replace_with": "verified/free-candidate:free", "reason": "upgrade"},
        executor=exec_admin,
    )
    assert replaced["status"] == "SUCCESS" and replaced["reloaded"] is True

    # manage_ai_provider SSRF blocks localhost/metadata even for admin LLM calls; public HTTPS succeeds
    ssrf_prov = await model_catalog_tools.handle_manage_ai_provider(
        {"action": "upsert", "provider_id": "lan_llm", "base_url": "http://10.0.0.5:8000/v1", "reason": "ssrf"},
        executor=exec_admin,
    )
    assert ssrf_prov["reason_code"] == "ssrf_blocked"

    flag_prov = await model_catalog_tools.handle_manage_ai_provider(
        {"action": "upsert", "provider_id": "lan_llm", "allow_local_endpoint": True, "reason": "bypass"},
        executor=exec_admin,
    )
    assert flag_prov["reason_code"] == "security_policy_violation"

    ok_prov = await model_catalog_tools.handle_manage_ai_provider(
        {
            "action": "upsert",
            "provider_id": "public_router",
            "display_name": "Public Router",
            "kind": "router",
            "protocol": "openai_chat",
            "base_url": "https://api.public-router.example/v1",
            "api_key_env": "PUBLIC_ROUTER_API_KEY",
            "reason": "add router",
        },
        executor=exec_admin,
    )
    assert ok_prov["status"] == "SUCCESS"
    assert (
        await model_catalog_tools.handle_manage_ai_provider(
            {"action": "disable", "provider_id": "public_router", "reason": "pause"}, executor=exec_admin
        )
    )["status"] == "SUCCESS"
    assert (
        await model_catalog_tools.handle_manage_ai_provider(
            {"action": "delete", "provider_id": "public_router", "reason": "cleanup"}, executor=exec_admin
        )
    )["status"] == "SUCCESS"

    # sync_provider_models via mocked discovery port
    async def _disc_all(*, provider_ids: Any = None, include_cli: bool = True, timeout: float = 15.0) -> dict[str, Any]:
        from monika.domain.ports.model_discovery_port import ProviderDiscoveryResult

        return {"openrouter": ProviderDiscoveryResult(provider_id="openrouter", status="ok", models=[])}

    orig_sync = model_catalog_tools.ModelCatalogService.sync_providers
    monkeypatch.setattr(
        model_catalog_tools.ModelCatalogService,
        "sync_providers",
        classmethod(lambda cls, **kw: orig_sync(**{**kw, "discovery_port": SimpleNamespace(discover_all=_disc_all)})),
    )
    sync_res = await model_catalog_tools.handle_sync_provider_models(
        {"providers": ["openrouter"], "timeout_seconds": 5}, executor=exec_admin
    )
    assert sync_res["status"] == "SUCCESS"


@pytest.mark.asyncio
async def test_hitl_description_formatting_and_action_execution_flow(
    isolated_ai_catalog: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    desc_reg = format_model_catalog_hitl_description(
        "register_ai_model",
        {
            "model_id": "new-free",
            "provider": "openrouter",
            "cost_tier": "free",
            "pricing": {"is_free": True},
            "grounding_urls": ["https://openrouter.ai/models/new-free"],
            "reason": "Testing free billing diff",
        },
    )
    assert len(desc_reg) <= 3500
    assert "Wajib Verifikasi Discovery Tier-1" in desc_reg
    assert "allow_local_endpoint=False" in desc_reg
    assert (
        "hapus model: old-m"
        in format_model_catalog_hitl_description(
            "remove_ai_model", {"model_id": "old-m", "replace_with": "new-m", "reason": "cleanup"}
        ).lower()
    )
    assert "SSRF guarded" in format_model_catalog_hitl_description(
        "manage_ai_provider", {"action": "upsert", "provider_id": "p", "base_url": "https://x.ai/v1", "reason": "r"}
    )
    assert "Switch Model" in format_model_catalog_hitl_description(
        "switch_agent_model", {"model_id": "m", "target": "chat_medium", "slot": "primary"}
    )

    # ActionStateComponent._create_pending_action uses rich Diff Block and enforces admin RBAC
    class _DummyState(ActionStateComponent, ActionExecutionComponent):
        pass

    dummy = _DummyState.__new__(_DummyState)
    dummy.is_admin = True
    dummy._proposals_paused = False
    dummy.settings = {}
    dummy.settings_path = str(isolated_ai_catalog)
    dummy.reload_llm_settings = lambda s: setattr(dummy, "_reloaded_settings", s)
    dummy.guardrail_controller = SimpleNamespace(validate_tool_call=lambda **kw: SimpleNamespace(allowed=True))
    dummy._resolve_hitl_ttls = lambda at: (300, 600)

    pending = dummy._create_pending_action(
        {
            "action_type": "hitl_tool_execution",
            "params": {
                "tool_name": "register_ai_model",
                "args": {
                    "model_id": "verified/paid-candidate",
                    "provider": "openrouter",
                    "pricing": {"input_per_1m": 0.5, "output_per_1m": 1.5},
                    "reason": "HITL approved paid candidate",
                },
            },
        }
    )
    assert pending is not None and "allow_local_endpoint=False" in pending.description

    dummy.is_admin = False
    assert (
        dummy._create_pending_action(
            {"action_type": "hitl_tool_execution", "params": {"tool_name": "register_ai_model", "args": {}}}
        )
        is None
    )

    # End-to-end HITL confirm execution triggers ToolExecutor with propagated settings_path
    dummy.is_admin = True

    class _FakeSessCM:
        async def __aenter__(self) -> object:
            return object()

        async def __aexit__(self, *args: Any) -> None:
            return None

    monkeypatch.setattr("monika.application.agent.chat.action_execution.get_session", lambda: _FakeSessCM())
    out = await dummy._execute_action(pending)
    assert "[HITL TOOL OUTPUT]" in out and "SUCCESS" in out and "verified/paid-candidate" in out

    # Exhaustive edge branches & ToolHandler.execute wrappers for 100% stmt+branch on model_catalog_tools.py
    assert model_catalog_tools._find_forbidden_escalation_keys("non-dict") is None
    assert (
        model_catalog_tools._find_forbidden_escalation_keys({"nested": {"tier1_corroborated": True}})
        == "tier1_corroborated"
    )
    assert model_catalog_tools._find_forbidden_escalation_keys({"nested": {"safe": 1}}) is None
    assert model_catalog_tools._validate_public_urls(None) == ([], None)
    assert model_catalog_tools._validate_public_urls(["", "https://example.com/m"]) == (["https://example.com/m"], None)
    assert model_catalog_tools._validate_public_urls("https://single.example.com")[0] == ["https://single.example.com"]

    exec_admin2 = SimpleNamespace(
        is_admin=True, settings_path=str(isolated_ai_catalog), settings={}, reload_llm_settings=lambda s: None
    )
    # Inspect section variants + provider filter skip + invalid limit
    assert (
        await model_catalog_tools.InspectAiCatalogHandler().execute(
            {"section": "providers", "provider": "openrouter", "limit": "bad"}, None, exec_admin2
        )
    )["status"] == "SUCCESS"
    assert (
        await model_catalog_tools.InspectAiCatalogHandler().execute(
            {"section": "discovery", "provider": "nonexistent"}, None, exec_admin2
        )
    )["discovery"] == {}

    # Ground error/missing/probe failure branches
    assert (await model_catalog_tools.GroundAiModelHandler().execute({}, None, exec_admin2))["status"] == "ERROR"
    with monkeypatch.context() as mp:
        mp.setattr(
            model_catalog_tools.ModelCatalogService,
            "ground_model_candidate",
            classmethod(lambda cls, *a, **kw: (_ for _ in ()).throw(RuntimeError("grd_fail"))),
        )
        assert (await model_catalog_tools.handle_ground_ai_model({"model_id": "x"}, executor=exec_admin2))[
            "status"
        ] == "ERROR"
    with monkeypatch.context() as mp:
        mp.setattr(
            model_catalog_tools.ModelCatalogService,
            "probe_model_live",
            staticmethod(lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("probe_boom"))),
        )
        grd_pfail = await model_catalog_tools.handle_ground_ai_model(
            {"model_id": "deepseek/deepseek-r1:free", "live_probe": True}, executor=exec_admin2
        )
        assert grd_pfail["live_probe"]["ok"] is False
    assert (
        await model_catalog_tools.handle_ground_ai_model(
            {"model_id": "unknown-unmatched", "live_probe": False}, executor=exec_admin2
        )
    )["missing_fields"]

    # Sync error / string providers / invalid timeout branches
    async def _disc_ok(**kw: Any) -> dict[str, Any]:
        from monika.domain.ports.model_discovery_port import ProviderDiscoveryResult

        return {"openrouter": ProviderDiscoveryResult(provider_id="openrouter", status="ok", models=[])}

    orig_sync_fn = model_catalog_tools.ModelCatalogService.sync_providers
    monkeypatch.setattr(
        model_catalog_tools.ModelCatalogService,
        "sync_providers",
        classmethod(lambda cls, **kw: orig_sync_fn(**{**kw, "discovery_port": SimpleNamespace(discover_all=_disc_ok)})),
    )
    assert (
        await model_catalog_tools.SyncProviderModelsHandler().execute(
            {"providers": "openrouter", "timeout_seconds": "bad"}, None, exec_admin2
        )
    )["status"] == "SUCCESS"
    assert (await model_catalog_tools.SyncProviderModelsHandler().execute({}, None, exec_admin2))["status"] == "SUCCESS"
    monkeypatch.setattr(
        model_catalog_tools.ModelCatalogService,
        "sync_providers",
        classmethod(lambda cls, **kw: (_ for _ in ()).throw(RuntimeError("sync_boom"))),
    )
    assert (await model_catalog_tools.handle_sync_provider_models({}, executor=exec_admin2))["status"] == "ERROR"

    # Register validation/missing/unknown-role/bad-url/upsert error/role assign failure branches
    assert (await model_catalog_tools.RegisterAiModelHandler().execute({"provider": "openrouter"}, None, exec_admin2))[
        "status"
    ] == "ERROR"
    assert (
        await model_catalog_tools.handle_register_ai_model(
            {"model_id": "m", "provider": "openrouter", "assign_roles": "unknown_role_x"}, executor=exec_admin2
        )
    )["reason_code"] == "unknown_role"
    assert (
        await model_catalog_tools.handle_register_ai_model(
            {"model_id": "m", "provider": "openrouter", "grounding_urls": ["http://127.0.0.1/x"]}, executor=exec_admin2
        )
    )["reason_code"] == "ssrf_blocked"
    assert (
        await model_catalog_tools.handle_register_ai_model(
            {"model_id": "m", "provider": "openrouter", "status": "bogus_status"}, executor=exec_admin2
        )
    )["reason_code"] == "schema_validation_error"
    assert (
        await model_catalog_tools.handle_register_ai_model(
            {"model_id": "m", "provider": "missing_prov"}, executor=exec_admin2
        )
    )["reason_code"] == "catalog_validation_error"
    # Register non-tool model and try to assign to chat_medium -> role assignment fails after registration!
    res_incompat = await model_catalog_tools.handle_register_ai_model(
        {
            "model_id": "embed-only-m",
            "provider": "openrouter",
            "capabilities": {"model_class": "embedding", "supports_tool_calling": False},
            "assign_roles": ["chat_medium"],
            "reason": "test role mismatch",
        },
        executor=exec_admin2,
    )
    assert res_incompat["status"] == "REJECTED"
    monkeypatch.setattr(
        model_catalog_tools.ModelCatalogService,
        "upsert_model",
        classmethod(lambda cls, *a, **kw: (_ for _ in ()).throw(RuntimeError("upsert_boom"))),
    )
    assert (
        await model_catalog_tools.handle_register_ai_model(
            {"model_id": "m2", "provider": "openrouter"}, executor=exec_admin2
        )
    )["status"] == "ERROR"

    # Remove model missing/non-admin/not_found/unbound/validation_error branches
    assert (await model_catalog_tools.RemoveAiModelHandler().execute({}, None, SimpleNamespace(is_admin=False)))[
        "reason_code"
    ] == "rbac_denied"
    assert (await model_catalog_tools.RemoveAiModelHandler().execute({}, None, exec_admin2))["status"] == "ERROR"
    assert (await model_catalog_tools.handle_remove_ai_model({"model_id": "does-not-exist"}, executor=exec_admin2))[
        "reason_code"
    ] == "not_found"
    assert (
        await model_catalog_tools.handle_remove_ai_model(
            {"model_id": "embed-only-m", "reason": "remove unbound"}, executor=exec_admin2
        )
    )["status"] == "SUCCESS"
    assert (
        await model_catalog_tools.handle_remove_ai_model(
            {"model_id": "deepseek/deepseek-r1:free", "replace_with": "deepseek/deepseek-r1:free"}, executor=exec_admin2
        )
    )["reason_code"] == "catalog_validation_error"

    # Manage provider non-admin/bad action/conflict/not_found/bad discovery SSRF/ValidationError/CatalogValidationError branches
    assert (await model_catalog_tools.ManageAiProviderHandler().execute({}, None, SimpleNamespace(is_admin=False)))[
        "reason_code"
    ] == "rbac_denied"
    assert (
        await model_catalog_tools.ManageAiProviderHandler().execute(
            {"action": "bad", "provider_id": "x"}, None, exec_admin2
        )
    )["status"] == "ERROR"
    assert (
        await model_catalog_tools.handle_manage_ai_provider(
            {"action": "delete", "provider_id": "missing_p"}, executor=exec_admin2
        )
    )["reason_code"] == "not_found"
    assert (
        await model_catalog_tools.handle_manage_ai_provider(
            {"action": "delete", "provider_id": "openrouter"}, executor=exec_admin2
        )
    )["reason_code"] == "provider_conflict"
    assert (
        await model_catalog_tools.handle_manage_ai_provider(
            {"action": "enable", "provider_id": "missing_p"}, executor=exec_admin2
        )
    )["reason_code"] == "not_found"
    assert (
        await model_catalog_tools.handle_manage_ai_provider(
            {"action": "upsert", "provider_id": "p2", "discovery": {"models_endpoint": "http://127.0.0.1:8000/v1"}},
            executor=exec_admin2,
        )
    )["reason_code"] == "schema_validation_error"
    assert (
        await model_catalog_tools.handle_manage_ai_provider(
            {"action": "upsert", "provider_id": "p2", "rate_limits": {"rpm": 10}, "protocol": "bogus_proto"},
            executor=exec_admin2,
        )
    )["reason_code"] == "schema_validation_error"
    monkeypatch.setattr(
        model_catalog_tools.ModelCatalogService,
        "upsert_provider",
        classmethod(
            lambda cls, *a, **kw: (_ for _ in ()).throw(model_catalog_tools.CatalogValidationError("prov_val"))
        ),
    )
    assert (
        await model_catalog_tools.handle_manage_ai_provider(
            {"action": "upsert", "provider_id": "p2", "base_url": "https://api.p2.example/v1"}, executor=exec_admin2
        )
    )["reason_code"] == "catalog_validation_error"

    # Fallback slot switch_agent_model with explicit thinking -> exercises non-primary thinking update branch
    monkeypatch.setattr(model_config_tools, "ensure_infra_ports_registered", lambda: None)
    monkeypatch.setattr(
        model_config_tools, "validate_role_token_headroom", lambda cfg: {"ok": True, "conflicts": [], "errors": []}
    )
    monkeypatch.setattr(model_config_tools.ConfigManagementService, "reload_runtime_components", lambda cfg: True)
    monkeypatch.setattr(model_config_tools, "broadcast_live_event", AsyncMock())
    fb_switch = await model_config_tools.handle_switch_agent_model(
        {"model_id": "deepseek/deepseek-r1:free", "target": "chat_medium", "slot": "fallback_2", "thinking": "medium"},
        executor=exec_admin2,
    )
    assert fb_switch["status"] == "SUCCESS" and fb_switch["slot"] == "fallback_2"

    # Cover empty provider compat fallback & config writer exception path in model_config_tools.py
    with monkeypatch.context() as mp:
        mp.setattr(
            model_config_tools,
            "validate_model_role_compatibility",
            lambda *a, **kw: SimpleNamespace(ok=True, provider="", reason_code=None, error=None),
        )
        assert (
            await model_config_tools.handle_switch_agent_model(
                {"model_id": "deepseek/deepseek-r1:free", "target": "chat_medium"}, executor=exec_admin2
            )
        )["status"] == "SUCCESS"
    with monkeypatch.context() as mp:
        mp.setattr(
            model_config_tools,
            "validate_merged_config_update",
            lambda *a, **kw: {"ok": False, "error": "bad merged update"},
        )
        assert (
            await model_config_tools.execute_validated_config_update(
                {"key": "trading.risk.risk_percent_per_trade", "value": 1.0}, executor=exec_admin2
            )
        )["status"] == "REJECTED"
