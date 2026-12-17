"""Comprehensive tests covering 100% of ModelCatalogService, ModelSyncScheduler, and SettingsVault delegation."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Mapping, Optional

import pytest
import yaml

from monika.application.scheduler.model_sync_scheduler import (
    DEFAULT_MODEL_SYNC_INTERVAL_HOURS,
    ModelSyncScheduler,
)
from monika.application.services._model_catalog_ops import (
    CatalogConflictError,
    CatalogNotFoundError,
    CatalogValidationError,
    check_role_assignment_compatible,
    compute_discovery_diff,
    find_model_role_references,
    load_or_bootstrap_models_doc,
    load_settings_raw_dict,
    resolve_catalog_paths,
)
from monika.application.services.model_catalog_service import ModelCatalogService, _port_entry_to_schema
from monika.application.services.settings_vault_service import SettingsVaultService
from monika.core.container import get_container
from monika.core.models.schema import (
    CapabilitiesSpec,
    DiscoveredCatalogDocument,
    DiscoveredModelEntry as SchemaDiscoveredEntry,
    ModelCatalogDocument,
    ModelSpec,
    PricingSpec,
    ProviderDiscoveryRecord,
    ProviderSpec,
)
from monika.core.models.store import ModelCatalogStore
from monika.core.streaming.live_event_hub import StreamSequenceManager, get_buffered_events_since
from monika.domain.ports.model_discovery_port import (
    DiscoveredModelRecord as PortDiscoveredEntry,
    ModelDiscoveryPort,
    ModelProbeResult,
    ProviderDiscoveryResult,
)


class _StubDiscoveryPort(ModelDiscoveryPort):
    def __init__(self, results: dict[str, ProviderDiscoveryResult]) -> None:
        self.results = results
        self.probe_calls: list[tuple[str, Optional[str]]] = []

    async def discover_provider(
        self,
        provider_id: str,
        *,
        allow_local: Optional[bool] = None,
        include_cli: bool = True,
        timeout: float = 15.0,
    ) -> ProviderDiscoveryResult:
        return self.results.get(
            provider_id,
            ProviderDiscoveryResult(provider_id=provider_id, status="offline", fetched_at="2026-12-07T00:00:00Z"),
        )

    async def discover_all(
        self,
        *,
        provider_ids: Optional[tuple[str, ...]] = None,
        include_cli: bool = True,
        timeout: float = 15.0,
    ) -> Mapping[str, ProviderDiscoveryResult]:
        if provider_ids is None:
            return dict(self.results)
        return {pid: self.results[pid] for pid in provider_ids if pid in self.results}

    async def probe_model(
        self,
        model_id: str,
        *,
        provider_id: Optional[str] = None,
        timeout: float = 15.0,
    ) -> ModelProbeResult:
        self.probe_calls.append((model_id, provider_id))
        return ModelProbeResult(ok=True, provider_id=provider_id or "gemini", model_id=model_id, wire_model=model_id)


def _seed_doc() -> ModelCatalogDocument:
    return ModelCatalogDocument(
        providers={
            "gemini": ProviderSpec(
                id="gemini",
                display_name="Gemini",
                kind="direct",
                protocol="google_gemini",
                api_key_env="GEMINI_API_KEY",
                fallback_api_key_envs=["GEMINI_ALT_API_KEY"],
                base_url="https://generativelanguage.googleapis.com/v1beta",
            ),
            "openai": ProviderSpec(
                id="openai",
                display_name="OpenAI",
                kind="direct",
                api_key_env="OPENAI_API_KEY",
                base_url="https://api.openai.com/v1",
            ),
            "antigravity": ProviderSpec(
                id="antigravity",
                display_name="Antigravity",
                kind="harness",
                protocol="antigravity_acp",
                allow_local_endpoint=True,
                base_url="http://127.0.0.1:8877/v1",
                profiles={
                    "default": {"auth_method": "oauth-personal", "enabled": True},
                    "backup": {"auth_method": "oauth-personal", "enabled": True},
                },
            ),
            "disabled_p": ProviderSpec(id="disabled_p", display_name="Disabled", enabled=False),
        },
        models={
            "gemini-2.5-flash": ModelSpec(
                id="gemini-2.5-flash",
                provider="gemini",
                wire_model="gemini-2.5-flash",
                display_name="Gemini Flash",
                tags=["fast"],
            ),
            "gemini-3.5-flash": ModelSpec(
                id="gemini-3.5-flash",
                provider="gemini",
                wire_model="gemini-3.5-flash",
                display_name="Gemini 3.5 Flash",
                tags=["fast"],
            ),
            "gpt-embed": ModelSpec(
                id="gpt-embed",
                provider="openai",
                wire_model="text-embedding-3-small",
                capabilities=CapabilitiesSpec(model_class="embedding", supports_tool_calling=False),
            ),
            "whisper-stt": ModelSpec(
                id="whisper-stt",
                provider="openai",
                wire_model="whisper-1",
                capabilities=CapabilitiesSpec(model_class="transcription", supports_tool_calling=False),
            ),
            "decision-fast": ModelSpec(
                id="decision-fast",
                provider="gemini",
                wire_model="jev-1.0",
                capabilities=CapabilitiesSpec(model_class="decision"),
            ),
            "no-tools": ModelSpec(
                id="no-tools",
                provider="openai",
                wire_model="no-tools",
                capabilities=CapabilitiesSpec(supports_tool_calling=False),
            ),
            "retired-m": ModelSpec(
                id="retired-m",
                provider="openai",
                wire_model="retired-m",
                status="deprecated",
            ),
            "ag-def": ModelSpec(id="ag-def", provider="antigravity", wire_model="gemini-3.5-pro"),
            "ag-bak": ModelSpec(id="ag-bak", provider="antigravity@backup", wire_model="gemini-3.5-pro"),
            "dis-m": ModelSpec(id="dis-m", provider="disabled_p", wire_model="dis-m"),
        },
    )


@pytest.mark.asyncio
async def test_model_catalog_service_crud_bootstrap_replace_delete_and_grounding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    models_path = tmp_path / "models.yaml"
    seed_path = tmp_path / "models.seed.yaml"
    disc_path = tmp_path / "discovered_catalog.json"
    settings_path = tmp_path / "settings.yaml"

    seed_path.write_text(
        yaml.safe_dump(_seed_doc().model_dump(mode="json", exclude_none=True), sort_keys=False), encoding="utf-8"
    )
    settings_path.write_text(
        yaml.safe_dump(
            {
                "app_name": "Monika",
                "paper_trading": {"enabled": True},
                "llm": {
                    "task_roles": {
                        "stage1_fundamental": {"primary": "gemini-2.5-flash", "fallback_1": "gemini-3.5-flash"},
                        "decision_fast_gate": {"primary": "decision-fast"},
                    }
                },
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    store = ModelCatalogStore(models_path=models_path, seed_path=seed_path, discovery_path=disc_path)

    # Empty seed/active helper check + seed bootstrap check + hermetic path resolver
    assert resolve_catalog_paths(settings_path=settings_path)[0] == (tmp_path / "models.yaml").resolve()
    assert resolve_catalog_paths()[3].name == "settings.yaml"
    assert load_settings_raw_dict(tmp_path / "nonexistent_settings.yaml") == {}
    empty_doc = load_or_bootstrap_models_doc(tmp_path / "none.yaml", tmp_path / "none_seed.yaml")
    assert empty_doc.providers == {}
    snap_seed = store.get_snapshot()
    assert find_model_role_references("x", {"llm": "bad"}, snap_seed) == []
    assert find_model_role_references("x", {"llm": {"task_roles": "bad"}}, snap_seed) == []
    assert find_model_role_references("x", {"llm": {"task_roles": {"r": "bad"}}}, snap_seed) == []
    bad_yaml = tmp_path / "list.yaml"
    bad_yaml.write_text("- bad\n", encoding="utf-8")
    with pytest.raises(CatalogValidationError):
        load_or_bootstrap_models_doc(bad_yaml, seed_path)
    with pytest.raises(CatalogValidationError):
        load_or_bootstrap_models_doc(tmp_path / "no.yaml", bad_yaml)

    # List & get providers/models before first write (reads seed)
    assert any(p["id"] == "gemini" for p in ModelCatalogService.list_providers(include_disabled=True, store=store))
    assert not any(
        p["id"] == "disabled_p" for p in ModelCatalogService.list_providers(include_disabled=False, store=store)
    )
    assert ModelCatalogService.get_provider("gemini", store=store).id == "gemini"
    with pytest.raises(CatalogNotFoundError):
        ModelCatalogService.get_provider("missing", store=store)

    # LLM caller blocked from allow_local_endpoint=True
    with pytest.raises(CatalogValidationError):
        await ModelCatalogService.upsert_provider(
            {
                "id": "lan_llm",
                "display_name": "LAN",
                "base_url": "http://192.168.1.10:11434/v1",
                "allow_local_endpoint": True,
            },
            caller_is_llm=True,
            store=store,
            settings_path=settings_path,
        )

    # Admin upserts custom provider -> triggers first-write seed bootstrap cleanly (preserving starter models!)
    saved_p = await ModelCatalogService.upsert_provider(
        {
            "id": "custom_gw",
            "display_name": "Custom Gateway",
            "kind": "router",
            "base_url": "https://gw.custom.example/v1",
            "api_key_env": "CUSTOM_GW_API_KEY",
        },
        store=store,
        settings_path=settings_path,
    )
    assert saved_p.id == "custom_gw"
    assert models_path.is_file()
    assert Path(f"{models_path}.good").is_file()
    assert "gemini-2.5-flash" in store.get_snapshot().document.models

    # Delete provider error cases: not found, role in use, model in use without force_cascade
    with pytest.raises(CatalogNotFoundError):
        await ModelCatalogService.delete_provider("ghost", store=store, settings_path=settings_path)
    with pytest.raises(CatalogConflictError) as exc_role:
        await ModelCatalogService.delete_provider(
            "gemini", force_cascade=True, store=store, settings_path=settings_path
        )
    assert exc_role.value.code == "provider_in_use"
    with pytest.raises(CatalogConflictError):
        await ModelCatalogService.delete_provider(
            "disabled_p", force_cascade=False, store=store, settings_path=settings_path
        )
    casc = await ModelCatalogService.delete_provider(
        "disabled_p", force_cascade=True, store=store, settings_path=settings_path
    )
    assert casc["deleted_provider"] == "disabled_p" and casc["count"] == 1

    # Model list filters & get_model
    assert [
        m["id"]
        for m in ModelCatalogService.list_models(tag="fast", q="3.5", status="active", only_enabled=True, store=store)
    ] == ["gemini-3.5-flash"]
    assert [m["id"] for m in ModelCatalogService.list_models(status="deprecated", store=store)] == ["retired-m"]
    assert ModelCatalogService.list_models(provider="openai", store=store)
    assert ModelCatalogService.get_model("gemini-2.5-flash", store=store).id == "gemini-2.5-flash"
    with pytest.raises(CatalogNotFoundError):
        ModelCatalogService.get_model("nonexistent", store=store)

    # Upsert model failures + LLM caller SSRF block + AI uncorroborated is_free fail-closed check
    await ModelCatalogService.upsert_provider(
        {
            "id": "lan_gw",
            "display_name": "LAN GW",
            "kind": "local",
            "allow_local_endpoint": True,
            "base_url": "http://127.0.0.1:11434/v1",
        },
        store=store,
        settings_path=settings_path,
    )
    with pytest.raises(CatalogValidationError):
        await ModelCatalogService.upsert_model(
            ModelSpec(id="lan_gw/bad", provider="lan_gw", wire_model="bad", base_url="http://127.0.0.1:11434/v1"),
            caller_is_llm=True,
            store=store,
            settings_path=settings_path,
        )
    with pytest.raises(CatalogValidationError):
        await ModelCatalogService.upsert_model({"id": "bad id!"}, store=store, settings_path=settings_path)
    with pytest.raises(CatalogNotFoundError):
        await ModelCatalogService.upsert_model(
            ModelSpec(id="orphan", provider="unknown_p", wire_model="x"), store=store, settings_path=settings_path
        )
    with pytest.raises(CatalogValidationError):
        await ModelCatalogService.upsert_model(
            ModelSpec(
                id="steal",
                provider="gemini",
                wire_model="steal",
                base_url="https://evil.example/v1",
                api_key_env="GEMINI_API_KEY",
            ),
            store=store,
            settings_path=settings_path,
        )

    spoof_free = await ModelCatalogService.upsert_model(
        ModelSpec(
            id="custom_gw/spoof-free",
            provider="custom_gw",
            wire_model="spoof-free",
            pricing=PricingSpec(is_free=True, input_per_1m=1.0),
        ),
        caller_is_llm=True,
        store=store,
        settings_path=settings_path,
    )
    assert (
        spoof_free.source == "ai_grounded"
        and spoof_free.tier1_corroborated is False
        and spoof_free.pricing.is_free is False
    )

    # Sync providers via port -> updates discovered_catalog.json, proves Tier-1 free corroboration + diff
    stub_port = _StubDiscoveryPort(
        {
            "custom_gw": ProviderDiscoveryResult(
                provider_id="custom_gw",
                status="ok",
                fetched_at="2026-12-07T01:00:00Z",
                models=(
                    PortDiscoveredEntry(
                        id="custom_gw/real-free",
                        provider="custom_gw",
                        wire_model="real-free",
                        is_free=True,
                        billing_mode="free",
                        wire_dialect="invalid-ignored",
                        reasoning_style="invalid-ignored",
                    ),
                ),
            ),
            "gemini": ProviderDiscoveryResult(
                provider_id="gemini",
                status="ok",
                fetched_at="2026-12-07T01:00:00Z",
                models=(PortDiscoveredEntry(id="gemini-3.5-flash", provider="gemini", wire_model="gemini-3.5-flash"),),
            ),
            "openai": ProviderDiscoveryResult(
                provider_id="openai", status="offline", fetched_at="2026-12-07T01:00:00Z"
            ),
        }
    )
    assert _port_entry_to_schema(stub_port.results["custom_gw"].models[0]).capabilities.wire_dialect is None

    sync_res = await ModelCatalogService.sync_providers(
        provider_ids=("custom_gw", "gemini", "openai"),
        discovery_port=stub_port,
        store=store,
        settings_path=settings_path,
    )
    assert "custom_gw/real-free" in sync_res["added"]["custom_gw"]
    assert any(a["model_id"] == "gemini-2.5-flash" for a in sync_res["active_at_risk"])
    assert sync_res["provider_statuses"]["openai"] == "offline"

    # Re-sync after upstream removes real-free -> 'removed' populated cleanly, while offline preserves prior models
    stub_port.results["custom_gw"] = ProviderDiscoveryResult(
        provider_id="custom_gw", status="ok", fetched_at="2026-12-07T02:00:00Z", models=()
    )
    sync_res2 = await ModelCatalogService.sync_providers(
        provider_ids=("custom_gw", "openai"),
        discovery_port=stub_port,
        store=store,
        settings_path=settings_path,
    )
    assert "custom_gw/real-free" in sync_res2["removed"]["custom_gw"]
    assert (
        compute_discovery_diff(DiscoveredCatalogDocument(), DiscoveredCatalogDocument(), _seed_doc(), {})["removed"]
        == {}
    )

    # Restore real-free discovery so corroborated free AI registration succeeds + ground_model_candidate
    stub_port.results["custom_gw"] = ProviderDiscoveryResult(
        provider_id="custom_gw",
        status="ok",
        fetched_at="2026-12-07T03:00:00Z",
        models=(
            PortDiscoveredEntry(
                id="custom_gw/real-free",
                provider="custom_gw",
                wire_model="real-free",
                is_free=True,
                billing_mode="free",
            ),
            PortDiscoveredEntry(
                id="custom_gw/unpriced-paid", provider="custom_gw", wire_model="unpriced-paid", is_free=False
            ),
        ),
    )
    await ModelCatalogService.sync_providers(
        provider_ids=("custom_gw",), discovery_port=stub_port, store=store, settings_path=settings_path
    )
    corroborated = await ModelCatalogService.upsert_model(
        ModelSpec(
            id="custom_gw/real-free",
            provider="custom_gw",
            wire_model="real-free",
            pricing=PricingSpec(is_free=True),
        ),
        caller_is_llm=True,
        store=store,
        settings_path=settings_path,
    )
    assert corroborated.tier1_corroborated is True and corroborated.pricing.is_free is True

    # Also test AI spoofing is_free=True when discovery DOES have model listed as paid (is_free=False)
    paid_spoof = await ModelCatalogService.upsert_model(
        ModelSpec(
            id="custom_gw/unpriced-paid",
            provider="custom_gw",
            wire_model="unpriced-paid",
            pricing=PricingSpec(is_free=True),
        ),
        caller_is_llm=True,
        store=store,
        settings_path=settings_path,
    )
    assert paid_spoof.tier1_corroborated is False and paid_spoof.pricing.is_free is False

    g1 = await ModelCatalogService.ground_model_candidate(
        "real-free", discovery_port=stub_port, store=store, settings_path=settings_path
    )
    assert g1["tier1_corroborated"] is True and g1["missing_fields"] == []
    g2 = await ModelCatalogService.ground_model_candidate(
        "custom_gw/unpriced-paid", discovery_port=stub_port, store=store, settings_path=settings_path
    )
    assert g2["missing_fields"] == ["pricing.input_per_1m", "pricing.output_per_1m"]
    # Also exercise both hinted AND auto probe_targets discovery fallbacks
    g_hinted = await ModelCatalogService.ground_model_candidate(
        "brand-new-hint",
        provider_hint="custom_gw",
        live_probe=True,
        discovery_port=stub_port,
        store=store,
        settings_path=settings_path,
    )
    assert "wire_model" in g_hinted["missing_fields"]
    g_auto = await ModelCatalogService.ground_model_candidate(
        "brand-new-auto",
        provider_hint=None,
        live_probe=True,
        discovery_port=stub_port,
        store=store,
        settings_path=settings_path,
    )
    assert "wire_model" in g_auto["missing_fields"]
    g_no_targets = await ModelCatalogService.ground_model_candidate(
        "only-empty",
        live_probe=True,
        discovery_port=stub_port,
        store=ModelCatalogStore(models_path=tmp_path / "empty_m.yaml", seed_path=tmp_path / "empty_s.yaml"),
        settings_path=settings_path,
    )
    assert "wire_model" in g_no_targets["missing_fields"]
    # Find newly discovered model via second live probe pass
    stub_port.results["gemini"] = ProviderDiscoveryResult(
        provider_id="gemini",
        status="ok",
        fetched_at="2026-12-07T03:05:00Z",
        models=(
            PortDiscoveredEntry(
                id="gemini-fresh-live",
                provider="gemini",
                wire_model="gemini-fresh-live",
                is_free=True,
                billing_mode="free",
            ),
        ),
    )
    g_found_live = await ModelCatalogService.ground_model_candidate(
        "gemini-fresh-live", live_probe=True, discovery_port=stub_port, store=store, settings_path=settings_path
    )
    assert g_found_live["tier1_corroborated"] is True

    # Smoke probe via ModelCatalogService
    probe_out = await ModelCatalogService.probe_model_live("gemini-2.5-flash", discovery_port=stub_port)
    assert probe_out.ok is True and stub_port.probe_calls

    # assign_role_model + compatibility failures + delete_model crash-safe 2-phase Replace & Delete
    await ModelCatalogService.upsert_provider(
        {"id": "disabled_p2", "display_name": "Disabled 2", "enabled": False}, store=store, settings_path=settings_path
    )
    await ModelCatalogService.upsert_model(
        ModelSpec(id="dis-m2", provider="disabled_p2", wire_model="dis-m2"), store=store, settings_path=settings_path
    )
    with pytest.raises(CatalogValidationError):
        await ModelCatalogService.assign_role_model(
            "stage1_fundamental", model_id="gemini-3.5-flash", slot="bad", store=store, settings_path=settings_path
        )
    with pytest.raises(CatalogNotFoundError):
        await ModelCatalogService.assign_role_model(
            "stage1_fundamental", model_id="missing", slot="primary", store=store, settings_path=settings_path
        )
    for bad_role_id, role_target, slot_t in (
        ("dis-m2", "stage1_fundamental", "primary"),
        ("retired-m", "stage1_fundamental", "primary"),
        ("gpt-embed", "stage1_fundamental", "primary"),
        ("whisper-stt", "stage1_fundamental", "primary"),
        ("no-tools", "voice_transcription", "primary"),
        ("decision-fast", "stage1_fundamental", "primary"),
        ("gemini-3.5-flash", "decision_news_realtime", "primary"),
        ("no-tools", "stage1_fundamental", "primary"),
        ("gemini-3.5-flash", "nonexistent_role", "primary"),
    ):
        with pytest.raises(CatalogValidationError):
            await ModelCatalogService.assign_role_model(
                role_target, model_id=bad_role_id, slot=slot_t, store=store, settings_path=settings_path
            )

    # check_role_assignment_compatible with antigravity absent in catalog
    doc_no_ag = ModelCatalogDocument(
        providers={"gemini": ProviderSpec(id="gemini", display_name="Gemini")},
        models={"gemini-ok": ModelSpec(id="gemini-ok", provider="gemini", wire_model="gemini-ok")},
    )
    check_role_assignment_compatible(
        doc_no_ag.models["gemini-ok"],
        doc_no_ag.providers["gemini"],
        "stage1_fundamental",
        slot="primary",
        doc=doc_no_ag,
        updated_task_roles={"stage1_fundamental": {"primary": "gemini-ok"}},
        base_llm_cfg={},
    )

    # Antigravity cross-profile failover ban caught cleanly
    await ModelCatalogService.assign_role_model(
        "debate_bull", model_id="ag-def", slot="primary", store=store, settings_path=settings_path
    )
    with pytest.raises(CatalogValidationError):
        await ModelCatalogService.assign_role_model(
            "debate_bull", model_id="ag-bak", slot="fallback_1", store=store, settings_path=settings_path
        )

    # Valid assignment
    assigned = await ModelCatalogService.assign_role_model(
        "voice_transcription", model_id="whisper-stt", slot="primary", store=store, settings_path=settings_path
    )
    assert assigned["model_id"] == "whisper-stt"

    # delete_model: missing, conflict 409, invalid replacements, then 2-phase Replace & Delete
    with pytest.raises(CatalogNotFoundError):
        await ModelCatalogService.delete_model("ghost", store=store, settings_path=settings_path)
    with pytest.raises(CatalogConflictError) as del_conflict:
        await ModelCatalogService.delete_model("gemini-2.5-flash", store=store, settings_path=settings_path)
    assert del_conflict.value.code == "model_in_use"
    for bad_rep in ("missing-rep", "gemini-2.5-flash", "gpt-embed"):
        with pytest.raises(CatalogValidationError):
            await ModelCatalogService.delete_model(
                "gemini-2.5-flash", replace_with=bad_rep, store=store, settings_path=settings_path
            )

    rep_res = await ModelCatalogService.delete_model(
        "gemini-2.5-flash", replace_with="gemini-3.5-flash", store=store, settings_path=settings_path
    )
    assert rep_res["deleted"] == "gemini-2.5-flash" and rep_res["replaced_with"] == "gemini-3.5-flash"
    settings_after = yaml.safe_load(settings_path.read_text(encoding="utf-8"))
    assert settings_after["llm"]["task_roles"]["stage1_fundamental"]["primary"] == "gemini-3.5-flash"
    assert "gemini-2.5-flash" not in store.get_snapshot().document.models

    # Unreferenced delete
    unref_del = await ModelCatalogService.delete_model("retired-m", store=store, settings_path=settings_path)
    assert unref_del["deleted"] == "retired-m" and unref_del["updated_references"] == []

    # SettingsVaultService delegation, ModelSpec.api_key_env, & budget view branches
    await ModelCatalogService.upsert_model(
        ModelSpec(
            id="custom_gw/model-own-key",
            provider="custom_gw",
            wire_model="own-key",
            api_key_env="MODEL_OWN_CUSTOM_API_KEY",
        ),
        store=store,
        settings_path=settings_path,
    )
    global_store = ModelCatalogStore.get_instance()
    global_store.configure_paths(models_path=models_path, seed_path=seed_path, discovery_path=disc_path)
    try:
        # Exercise resolve_catalog_paths when global store has custom overrides and explicit discovery override only
        assert resolve_catalog_paths(settings_path=settings_path)[0] == models_path.resolve()
        disc_only_store = ModelCatalogStore(discovery_path=tmp_path / "explicit_disc.json")
        resolved_m, _, resolved_d, _ = resolve_catalog_paths(store=disc_only_store, settings_path=settings_path)
        assert resolved_m == (settings_path.parent / "models.yaml").resolve()
        assert resolved_d == (tmp_path / "explicit_disc.json").resolve()
        allowed = SettingsVaultService.get_allowed_credential_keys({})
        assert (
            "GEMINI_ALT_API_KEY" in allowed and "CUSTOM_GW_API_KEY" in allowed and "MODEL_OWN_CUSTOM_API_KEY" in allowed
        )

        class _FakeRuntimeOps:
            async def get_budget_status(self, *, settings: Any) -> dict[str, Any]:
                return {}

        budget_view = await SettingsVaultService.get_budget_and_limits(
            settings_path=settings_path,
            fallback_settings={"llm": {"providers": {"extra_p": {"rate_limits": {"max_concurrent_per_key": 2}}}}},
            runtime_ops=_FakeRuntimeOps(),
        )
        # Ensure _extract_budget_view works directly with provider missing 'enabled' key
        cfg_extra = yaml.safe_load(settings_path.read_text(encoding="utf-8"))
        cfg_extra.setdefault("llm", {})["providers"] = {"extra_p": {"rate_limits": {"max_concurrent_per_key": 2}}}
        extra_s = tmp_path / "extra_budget.yaml"
        extra_s.write_text(yaml.safe_dump(cfg_extra, sort_keys=False), encoding="utf-8")
        budget_view2 = await SettingsVaultService.get_budget_and_limits(
            settings_path=extra_s,
            runtime_ops=_FakeRuntimeOps(),
        )
        assert budget_view["enforce"] is True and budget_view2["provider_rate_limits"]["extra_p"]["enabled"] is True
        bad_patch: dict[str, Any] = {
            "gemini": {"enabled": False, "max_concurrent_per_key": 7},
            "unknown_p": {"enabled": True},
            "gemini_bad": "skip",
        }
        rl_view = await ModelCatalogService.update_provider_rate_limits(
            bad_patch,
            store=store,
            settings_path=settings_path,
        )
        assert rl_view["gemini"]["enabled"] is False and rl_view["gemini"]["max_concurrent_per_key"] == 7
    finally:
        global_store.clear_path_overrides()


@pytest.mark.asyncio
async def test_model_sync_scheduler_lifecycle_and_alerts(tmp_path: Path) -> None:
    models_path = tmp_path / "models.yaml"
    seed_path = tmp_path / "models.seed.yaml"
    disc_path = tmp_path / "discovered_catalog.json"
    settings_path = tmp_path / "settings.yaml"
    seed_path.write_text(
        yaml.safe_dump(_seed_doc().model_dump(mode="json", exclude_none=True), sort_keys=False), encoding="utf-8"
    )
    settings_path.write_text(
        yaml.safe_dump(
            {
                "app_name": "Monika",
                "paper_trading": {"enabled": True},
                "llm": {"task_roles": {"stage1_fundamental": {"primary": "gemini-2.5-flash"}}},
            }
        ),
        encoding="utf-8",
    )
    store = ModelCatalogStore(models_path=models_path, seed_path=seed_path, discovery_path=disc_path)
    stub_port = _StubDiscoveryPort(
        {
            "gemini": ProviderDiscoveryResult(
                provider_id="gemini",
                status="ok",
                fetched_at="2026-12-07T04:00:00Z",
                models=(PortDiscoveredEntry(id="gemini-3.5-flash", provider="gemini", wire_model="gemini-3.5-flash"),),
            )
        }
    )

    StreamSequenceManager.reset()
    sched_disabled = ModelSyncScheduler(
        {"llm": {"discovery": {"enabled": False}}},
        discovery_port=stub_port,
        store=store,
        settings_path=settings_path,
        startup_delay_seconds=0.0,
    )
    assert sched_disabled.is_enabled() is False
    assert (await sched_disabled.run_once())["status"] == "skipped"
    assert sched_disabled.interval_seconds() == DEFAULT_MODEL_SYNC_INTERVAL_HOURS * 3600.0

    sched_bad_val = ModelSyncScheduler({"llm": {"discovery": {"auto_sync_interval_hours": "bad"}}})
    assert (
        sched_bad_val.is_enabled() is True
        and sched_bad_val.interval_seconds() == DEFAULT_MODEL_SYNC_INTERVAL_HOURS * 3600.0
    )

    sched = ModelSyncScheduler(
        {"llm": {"discovery": {"enabled": True, "auto_sync_interval_hours": 1.0, "notify_on_new_models": True}}},
        discovery_port=stub_port,
        store=store,
        settings_path=settings_path,
        startup_delay_seconds=0.01,
    )
    res_risk = await sched.run_once(trigger="manual")
    assert res_risk["status"] == "ok" and res_risk["active_at_risk"]
    assert any(ev["type"] == "model_deprecation_alert" for ev in get_buffered_events_since(0))

    # Clear active_at_risk -> exercises notify_on_new_models path
    await ModelCatalogService.upsert_provider(
        {"id": "gemini", "display_name": "Gemini"}, store=store, settings_path=settings_path
    )
    stub_port.results["gemini"] = ProviderDiscoveryResult(
        provider_id="gemini",
        status="ok",
        fetched_at="2026-12-07T05:00:00Z",
        models=(
            PortDiscoveredEntry(id="gemini-2.5-flash", provider="gemini", wire_model="gemini-2.5-flash"),
            PortDiscoveredEntry(id="gemini-3.5-flash", provider="gemini", wire_model="gemini-3.5-flash"),
            PortDiscoveredEntry(id="gemini-new", provider="gemini", wire_model="gemini-new"),
        ),
    )
    for m_extra in ("decision-fast",):
        await ModelCatalogService.delete_model(m_extra, store=store, settings_path=settings_path)
    res_add = await sched.run_once(trigger="manual")
    assert "gemini-new" in res_add["added"]["gemini"]

    # Background start & clean stop
    task = asyncio.create_task(sched.start())
    await asyncio.sleep(0.05)
    await sched.stop()
    await asyncio.wait_for(task, timeout=2.0)
    assert sched.is_running is False


@pytest.mark.asyncio
async def test_model_sync_scheduler_edges_lock_and_error_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    models_path = tmp_path / "m.yaml"
    seed_path = tmp_path / "s.yaml"
    disc_path = tmp_path / "d.json"
    settings_path = tmp_path / "settings.yaml"
    seed_path.write_text(
        yaml.safe_dump(_seed_doc().model_dump(mode="json", exclude_none=True), sort_keys=False), encoding="utf-8"
    )
    settings_path.write_text("app_name: Monika\npaper_trading:\n  enabled: true\n", encoding="utf-8")
    store = ModelCatalogStore(models_path=models_path, seed_path=seed_path, discovery_path=disc_path)
    stub_port = _StubDiscoveryPort(
        {
            "gemini": ProviderDiscoveryResult(
                provider_id="gemini",
                status="ok",
                fetched_at="2026-12-07T06:00:00Z",
                models=(PortDiscoveredEntry(id="gemini-new-edge", provider="gemini", wire_model="gemini-new-edge"),),
            )
        }
    )

    # Non-dict llm section + broadcast/notification exception handling + _emit_live_catalog_event failure safety
    sched_nondict = ModelSyncScheduler({"llm": "not-a-dict"})
    assert sched_nondict.is_enabled() is True

    async def _boom_broadcast(*_a: Any, **_kw: Any) -> None:
        raise RuntimeError("ws boom")

    class _BoomNotifier:
        @property
        def notifier(self) -> Any:
            return self

        async def send_info(self, _msg: str) -> Any:
            raise RuntimeError("info boom")

        async def send_warning(self, _msg: str) -> Any:
            raise RuntimeError("warn boom")

        async def send_critical(self, _msg: str) -> Any:
            raise RuntimeError("crit boom")

        async def send_markdown(self, _msg: str) -> Any:
            raise RuntimeError("md boom")

        async def send_proposal(self, _msg: str, *, analysis_id: Optional[int] = None) -> Any:
            raise RuntimeError("prop boom")

        async def send_cycle_summary(self, _summary: Mapping[str, object]) -> Any:
            raise RuntimeError("sum boom")

        async def flush_outbox(self) -> int:
            return 0

    monkeypatch.setattr("monika.application.scheduler.model_sync_scheduler.broadcast_live_event", _boom_broadcast)
    monkeypatch.setattr("monika.application.services.model_catalog_service.broadcast_live_event", _boom_broadcast)

    sched = ModelSyncScheduler(
        {"llm": {"discovery": {"enabled": True, "auto_sync_interval_hours": 0.0001, "notify_on_new_models": True}}},
        discovery_port=stub_port,
        store=store,
        settings_path=settings_path,
        notification_port=_BoomNotifier(),
        startup_delay_seconds=0.0,
        min_interval_seconds=0.02,
    )
    res_warn = await sched.run_once(trigger="test")
    assert res_warn["status"] == "ok"

    # Info exception path (no active_at_risk) via slow stub testing concurrent lock contention
    class _SlowDiscovery(_StubDiscoveryPort):
        async def discover_all(
            self,
            *,
            provider_ids: Optional[tuple[str, ...]] = None,
            include_cli: bool = True,
            timeout: float = 15.0,
        ) -> Mapping[str, ProviderDiscoveryResult]:
            await asyncio.sleep(0.05)
            return {
                "openai": ProviderDiscoveryResult(
                    provider_id="openai",
                    status="ok",
                    fetched_at="2026-12-07T06:30:00Z",
                    models=(PortDiscoveredEntry(id="gpt-5-new", provider="openai", wire_model="gpt-5-new"),),
                )
            }

    empty_roles_settings = tmp_path / "settings_norisk.yaml"
    empty_roles_settings.write_text("app_name: Monika\npaper_trading:\n  enabled: true\n", encoding="utf-8")
    sched_info = ModelSyncScheduler(
        {"llm": {"discovery": {"enabled": True, "auto_sync_interval_hours": 0.0001, "notify_on_new_models": True}}},
        discovery_port=_SlowDiscovery({}),
        store=ModelCatalogStore(
            models_path=tmp_path / "m_no_risk.yaml",
            seed_path=tmp_path / "no_seed.yaml",
            discovery_path=tmp_path / "d_nr.json",
        ),
        settings_path=empty_roles_settings,
        notification_port=_BoomNotifier(),
        startup_delay_seconds=0.0,
        min_interval_seconds=0.02,
    )
    r_first, r_second = await asyncio.gather(sched_info.run_once(), sched_info.run_once())
    assert {r_first["status"], r_second["status"]} == {"ok", "skipped"}

    # Stop during startup_delay_seconds returns immediately
    sched_delay = ModelSyncScheduler({}, startup_delay_seconds=5.0)
    delay_task = asyncio.create_task(sched_delay.start())
    await asyncio.sleep(0.02)
    await sched_delay.stop()
    await asyncio.wait_for(delay_task, timeout=1.0)

    # Loop iterations handle runtime errors and continue across interval timeout
    calls = 0

    async def _flaky_run_once(**_kw: Any) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("transient sync failure")
        await sched.stop()
        return {"status": "ok"}

    monkeypatch.setattr(sched, "run_once", _flaky_run_once)
    loop_task = asyncio.create_task(sched.start())
    await asyncio.wait_for(loop_task, timeout=2.0)
    assert calls >= 2

    # CancelledError inside start loop propagates instead of being swallowed
    async def _cancel_run_once(**_kw: Any) -> dict[str, Any]:
        raise asyncio.CancelledError()

    sched_c = ModelSyncScheduler({}, startup_delay_seconds=0.0)
    monkeypatch.setattr(sched_c, "run_once", _cancel_run_once)
    with pytest.raises(asyncio.CancelledError):
        await sched_c.start()
