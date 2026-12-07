"""Tests for `ModelCatalogStore`, `resolver`, `models.seed.yaml`, `role_wall_clock`, `run_card`, and `hot_reload`."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import time

import pytest
import yaml

from monika.core.config.config_manager import ConfigManager
from monika.core.config.hot_reload import ConfigReloader
from monika.core.config.role_wall_clock import resolve_role_wall_clock_budget
from monika.core.models.resolver import (
    DEFAULT_SAFE_CAPABILITIES,
    build_router_matrix,
    get_capabilities,
    infer_opencode_dialect,
    is_model_compatible_with_provider,
    is_model_paid,
    query_models_by_tags,
    resolve_cache_config,
    resolve_effective_base_url,
    resolve_effective_context_window,
    resolve_effective_max_tokens,
    resolve_model_entry,
    resolve_pricing,
    resolve_rate_limits,
    resolve_reasoning_config,
    resolve_route,
    resolve_wire_model,
    split_provider_prefix,
)
from monika.core.models.schema import (
    CapabilitiesSpec,
    DiscoveredCatalogDocument,
    DiscoveredModelEntry,
    ModelCatalogDocument,
    ModelSpec,
    PricingSpec,
    ProviderDiscoveryRecord,
    ProviderSpec,
    RateLimitSpec,
    ReasoningSpec,
)
from monika.core.models.store import (
    ModelCatalogLoadError,
    ModelCatalogSnapshot,
    ModelCatalogStore,
    save_models_good_backup,
)
from monika.core.paths import get_models_seed_path, get_repo_root, get_runtime_models_dir, resolve_models_catalog_path
from monika.core.telemetry.run_card import RunCardGenerator
from monika.infrastructure.providers.opencode.models import _OPENCODE_MODEL_SPECS, OpenCodeModelSpec


def test_seed_catalog_roundtrip_task_roles_and_opencode_parity() -> None:
    seed_path = get_models_seed_path()
    assert seed_path.is_file()

    store = ModelCatalogStore(models_path=seed_path.parent / "nonexistent_models.yaml", seed_path=seed_path)
    snap = store.get_snapshot()
    assert snap.bootstrapped_from_seed is True
    assert len(snap.document.providers) >= 16
    assert len(snap.document.models) >= 270

    # All 47 task_roles slots in settings.example.yaml resolve cleanly
    settings_ex = yaml.safe_load((get_repo_root() / "config" / "settings.example.yaml").read_text(encoding="utf-8"))
    for role, rcfg in settings_ex["llm"]["task_roles"].items():
        for slot in ("primary", "fallback_1", "fallback_2", "fallback_3"):
            mid = rcfg.get(slot)
            if mid:
                canon_id, spec = resolve_model_entry(mid, snap)
                assert spec is not None, f"Dangling seed ref {role}.{slot}={mid}"
                assert canon_id

    # Cross-provider alias disambiguation (0 collisions)
    assert resolve_wire_model("anthropic", "claude-opus-4.8", snap) == "claude-opus-4-8"
    assert resolve_wire_model("openrouter", "claude-opus-4.8", snap) == "anthropic/claude-opus-4.8"
    assert resolve_wire_model("opencode", "muse-spark-1.3", snap) == "muse-spark-1.3"
    assert resolve_wire_model("opencode_go", "muse-spark-1.3", snap) == "muse-spark-1.3-contributor"
    assert resolve_wire_model("gemini", "text-embedding-004", snap) == "gemini-embedding-2"
    assert resolve_wire_model("9router", "9router/kr/claude-sonnet-4.5", snap) == "kr/claude-sonnet-4.5"

    # 100% 5-dialect OpenCode parity vs _OPENCODE_MODEL_SPECS
    for oc_id, legacy in _OPENCODE_MODEL_SPECS.items():
        _, spec = resolve_model_entry(oc_id, snap, provider_hint="opencode" if legacy.is_free else "opencode_go")
        assert spec is not None
        rebuilt = OpenCodeModelSpec(
            dialect=spec.capabilities.wire_dialect or "chat-completions",
            supports_temperature=spec.capabilities.supports_temperature,
            supports_top_p=spec.capabilities.supports_top_p,
            supports_structured_output=spec.capabilities.supports_structured_output,
            supported_tool_choices=spec.capabilities.supported_tool_choices,
            supports_reasoning=spec.reasoning.supported,
            reasoning_style=spec.reasoning.style,
            reasoning_efforts=spec.reasoning.supported_efforts,
            reasoning_field=spec.reasoning.reasoning_field,
            max_output_tokens=spec.capabilities.max_output_tokens,
            context_window=spec.capabilities.context_window,
            is_free=spec.pricing.is_free,
            zdr=spec.capabilities.zdr,
            deprecated=(spec.status == "deprecated"),
        )
        assert rebuilt == legacy, f"OpenCode parity drift on {oc_id}"


def test_store_recovery_lkg_backups_and_topic_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg_dir = tmp_path / "cfg"
    prof_dir = tmp_path / "profiles"
    rt_dir = tmp_path / "rt"
    cfg_dir.mkdir()
    prof_dir.mkdir()
    monkeypatch.setenv("MONIKA_CONFIG_DIR", str(cfg_dir))
    monkeypatch.setenv("MONIKA_RUNTIME_DATA_DIR", str(rt_dir))
    assert get_runtime_models_dir() == (rt_dir / "runtime_models").resolve()

    # Profile & seed path resolution branches
    seed_cfg = cfg_dir / "models.seed.yaml"
    seed_cfg.write_text("schema_version: 1\nproviders: {}\nmodels: {}\n", encoding="utf-8")
    assert get_models_seed_path() == seed_cfg.resolve()

    monkeypatch.chdir(tmp_path)
    (prof_dir / "active_profile").write_text("default\n", encoding="utf-8")
    assert resolve_models_catalog_path() == (cfg_dir / "models.yaml").resolve()

    (prof_dir / "active_profile").write_text("empty_prof\n", encoding="utf-8")
    (prof_dir / "empty_prof").mkdir()
    assert resolve_models_catalog_path() == (cfg_dir / "models.yaml").resolve()

    (prof_dir / "active_profile").unlink()
    (prof_dir / "active_profile").mkdir()  # reading directory as text raises OSError
    assert resolve_models_catalog_path() == (cfg_dir / "models.yaml").resolve()
    (prof_dir / "active_profile").rmdir()

    (prof_dir / "active_profile").write_text("scalp\n", encoding="utf-8")
    (prof_dir / "scalp").mkdir()
    (prof_dir / "scalp" / "models.yaml").write_text("schema_version: 1\nproviders: {}\nmodels: {}\n", encoding="utf-8")
    assert resolve_models_catalog_path() == (prof_dir / "scalp" / "models.yaml").resolve()
    (prof_dir / "active_profile").unlink()

    models_path = tmp_path / "models.yaml"
    seed_path = tmp_path / "models.seed.yaml"
    disc_path = tmp_path / "discovered_catalog.json"

    base_doc = ModelCatalogDocument(
        providers={
            "gemini": ProviderSpec(
                id="gemini", display_name="Gemini", base_url="https://generativelanguage.googleapis.com/v1beta"
            )
        },
        models={"gemini-1": ModelSpec(id="gemini-1", provider="gemini", wire_model="gemini-1")},
    )
    seed_path.write_text(yaml.safe_dump(base_doc.model_dump(mode="json"), sort_keys=False), encoding="utf-8")

    # Cold boot corrupt with no seed/.good -> ModelCatalogLoadError
    models_path.write_text("", encoding="utf-8")
    save_models_good_backup(models_path)  # empty file must NOT overwrite .good
    store_fail = ModelCatalogStore(models_path=models_path, seed_path=seed_path, discovery_path=disc_path)
    with pytest.raises(ModelCatalogLoadError):
        store_fail.get_snapshot()

    # Valid models.yaml -> .good backup -> corrupt reload recovers .good
    models_path.unlink()
    valid_text = yaml.safe_dump(base_doc.model_dump(mode="json"), sort_keys=False)
    models_path.write_text(valid_text, encoding="utf-8")
    save_models_good_backup(models_path)
    save_models_good_backup(models_path)  # idempotent same-hash skip branch
    save_models_good_backup(seed_path)  # seed file skipped

    active_hits: list[int] = []
    disc_hits: list[int] = []
    settings_hits: list[int] = []

    store = ModelCatalogStore(models_path=models_path, seed_path=seed_path, discovery_path=disc_path)
    store.configure_paths(models_path=models_path, seed_path=seed_path, discovery_path=disc_path)
    store.subscribe("active", lambda s: active_hits.append(s.active_version))
    store.subscribe("discovery", lambda s: disc_hits.append(s.discovery_version))
    store.subscribe("settings", lambda s: settings_hits.append(s.settings_version))
    assert store.get_snapshot().active_version == 1

    # Discovery write triggers ONLY 'discovery' & 'all', never 'active'
    disc_doc = DiscoveredCatalogDocument(
        providers={
            "gemini": ProviderDiscoveryRecord(
                status="ok",
                models=[DiscoveredModelEntry(id="gemini-new", provider="gemini", wire_model="gemini-new")],
            )
        }
    )
    disc_path.write_text(disc_doc.model_dump_json(), encoding="utf-8")
    snap_d = store.reload_discovery()
    assert snap_d.discovery_version == 1
    assert disc_hits == [1] and active_hits == []

    # Corrupt discovery JSON preserves prior discovery without crashing
    disc_path.write_text("{corrupt json", encoding="utf-8")
    assert "gemini-new" in store.reload_discovery().discovered_index

    # Settings bump triggers 'settings' only
    snap_s = store.bump_settings_version()
    assert settings_hits == [1] and snap_s.settings_version == 1 and active_hits == []

    # Corrupt models.yaml recovers via .good and archives .corrupt.*
    models_path.write_text("not: [valid: yaml", encoding="utf-8")
    snap_rec = store.reload_active()
    assert "gemini-1" in snap_rec.document.models
    assert list(tmp_path.glob("models.yaml.corrupt.*"))

    # Remove .good then write empty -> retains in-memory LKG snapshot
    (tmp_path / "models.yaml.good").unlink()
    models_path.write_text("{invalid_schema: true}", encoding="utf-8")
    snap_lkg = store.reload_active()
    assert "gemini-1" in snap_lkg.document.models

    # Unsubscribe, duplicate subscribe, multi-topic dedup, & subscriber error safety
    def _noop(_s: object) -> None:
        return None

    multi_hits: list[int] = []

    def _multi_sub(s: ModelCatalogSnapshot) -> None:
        multi_hits.append(s.active_version)

    def _raising_sub(_s: object) -> None:
        raise RuntimeError("subscriber boom")

    store.subscribe("active", _noop)
    store.subscribe("active", _noop)  # duplicate subscribe ignored
    store.subscribe("active", _multi_sub)
    store.subscribe("all", _multi_sub)  # registered on both -> invoked once per emit
    store.subscribe("active", _raising_sub)
    store.unsubscribe("active", _noop)
    store.unsubscribe("active", lambda _s: None)  # absent callback ignored

    # Mtime touch with unchanged content -> digest unchanged -> no active bump
    assert store.get_snapshot(refresh_if_stale=False).active_version == 1
    models_path.write_text(valid_text, encoding="utf-8")
    import os

    os.utime(models_path, (time.time() + 5.0, time.time() + 5.0))
    assert store.get_snapshot(refresh_if_stale=True).active_version == 1

    # Valid content update -> .good overwrite + active & all emit + single deduped _multi_sub hit
    doc_v2 = ModelCatalogDocument(
        providers=base_doc.providers,
        models={
            "gemini-1": ModelSpec(id="gemini-1", provider="gemini", wire_model="gemini-1"),
            "gemini-2": ModelSpec(id="gemini-2", provider="gemini", wire_model="gemini-2"),
        },
    )
    models_path.write_text(yaml.safe_dump(doc_v2.model_dump(mode="json"), sort_keys=False), encoding="utf-8")
    save_models_good_backup(models_path)
    snap_v2 = store.reload_active()
    assert snap_v2.active_version == 2
    assert "gemini-2" in snap_v2.document.models
    assert len(multi_hits) == 1

    # External edit detected directly by get_snapshot(refresh_if_stale=True) emits topics
    doc_v3 = ModelCatalogDocument(
        providers=base_doc.providers,
        models={
            "gemini-1": ModelSpec(id="gemini-1", provider="gemini", wire_model="gemini-1"),
            "gemini-2": ModelSpec(id="gemini-2", provider="gemini", wire_model="gemini-2"),
            "gemini-3": ModelSpec(id="gemini-3", provider="gemini", wire_model="gemini-3"),
        },
    )
    models_path.write_text(yaml.safe_dump(doc_v3.model_dump(mode="json"), sort_keys=False), encoding="utf-8")
    save_models_good_backup(models_path)
    assert store.get_snapshot(refresh_if_stale=True).active_version == 3
    assert len(multi_hits) == 2

    # YAML root list (not dict) + corrupt .good + cold corrupt discovery
    list_models = tmp_path / "list_models.yaml"
    list_models.write_text("- item1\n", encoding="utf-8")
    bad_disc = tmp_path / "bad_disc.json"
    bad_disc.write_text("{bad json", encoding="utf-8")
    store_list = ModelCatalogStore(
        models_path=list_models, seed_path=tmp_path / "no_seed.yaml", discovery_path=bad_disc
    )
    with pytest.raises(ModelCatalogLoadError):
        store_list.get_snapshot()

    corrupt_m = tmp_path / "both_bad.yaml"
    corrupt_m.write_text("not_a_catalog: 1", encoding="utf-8")
    Path(f"{corrupt_m}.good").write_text("{corrupt_good", encoding="utf-8")
    store_both_bad = ModelCatalogStore(
        models_path=corrupt_m, seed_path=tmp_path / "no_seed.yaml", discovery_path=bad_disc
    )
    assert store_both_bad._load_discovery_safe()[0].providers == {}
    with pytest.raises(ModelCatalogLoadError):
        store_both_bad.get_snapshot()

    # reload_active / reload_discovery called before get_snapshot & no-op reload_discovery
    store_pre = ModelCatalogStore(
        models_path=models_path, seed_path=seed_path, discovery_path=tmp_path / "absent_disc.json"
    )
    assert store_pre.reload_active().active_version == 1
    store_pre2 = ModelCatalogStore(
        models_path=models_path, seed_path=seed_path, discovery_path=tmp_path / "absent_disc.json"
    )
    assert store_pre2.reload_discovery().discovery_version == 0
    assert store_pre2.reload_discovery().discovery_version == 0  # missing file stays no-op

    # Empty store with no active and no seed
    store_empty = ModelCatalogStore(models_path=tmp_path / "m_none.yaml", seed_path=tmp_path / "s_none.yaml")
    assert store_empty.get_snapshot().models_catalog_hash == hashlib.sha256(b"{}").hexdigest()


def test_resolver_routes_pricing_capabilities_and_throughput(monkeypatch: pytest.MonkeyPatch) -> None:
    doc = ModelCatalogDocument(
        providers={
            "openrouter": ProviderSpec(
                id="openrouter",
                display_name="OR",
                kind="router",
                prefixes=["openrouter/"],
                base_url="https://openrouter.ai/api/v1",
                model_aliases={
                    "alias-only": "custom/or-model",
                    "or-g4": "google/gemini-4-argon",
                    "or-cross": "gemini-4-argon",
                },
            ),
            "anthropic": ProviderSpec(
                id="anthropic",
                display_name="Anthropic",
                kind="direct",
                protocol="anthropic_messages",
                prefixes=["myanth"],
                base_url="https://api.anthropic.com",
            ),
            "gemini": ProviderSpec(
                id="gemini",
                display_name="Gemini",
                kind="direct",
                protocol="google_gemini",
                prefixes=["gemini:", "google/"],
                base_url="https://generativelanguage.googleapis.com/v1beta",
                default_context_window=1048576,
            ),
            "antigravity": ProviderSpec(
                id="antigravity",
                display_name="Antigravity",
                kind="harness",
                protocol="antigravity_acp",
                allow_local_endpoint=True,
                base_url="http://127.0.0.1:8877/v1",
                base_url_env="ANTIGRAVITY_BRIDGE_URL",
                prefixes=["antigravity/", "agy/"],
            ),
            "opencode": ProviderSpec(
                id="opencode",
                display_name="OpenCode",
                kind="harness",
                protocol="opencode_harness",
                enabled=False,
            ),
        },
        models={
            "gemini-4-argon": ModelSpec(
                id="gemini-4-argon",
                provider="gemini",
                wire_model="gemini-4-argon",
                aliases=["g4a"],
                provider_wire_models={"openrouter": "google/gemini-4-argon"},
                capabilities=CapabilitiesSpec(
                    context_window=1048576,
                    max_output_tokens=65536,
                    supports_caching=True,
                    prompt_cache_strategy="gemini_context",
                    min_cache_tokens=4096,
                ),
                reasoning=ReasoningSpec(
                    supported=True, style="budget", supported_efforts=("low", "high"), default_effort="high"
                ),
                pricing=PricingSpec(
                    is_free=False,
                    free_tier_eligible=True,
                    billing_mode="per_token",
                    input_per_1m=4.0,
                    output_per_1m=20.0,
                ),
                rate_limits=RateLimitSpec(rpm=60, rpd=1000),
                tags=["deep", "reasoning"],
            ),
            "openrouter/free": ModelSpec(
                id="openrouter/free",
                provider="openrouter",
                wire_model="openrouter/free",
                capabilities=CapabilitiesSpec(context_window=32768, max_output_tokens=4096),
                pricing=PricingSpec(is_free=True, free_tier_eligible=True, billing_mode="free"),
                tags=["free", "fast"],
            ),
            "opencode/disabled-test": ModelSpec(
                id="opencode/disabled-test",
                provider="opencode",
                wire_model="disabled-test",
                tags=["disabled_tag"],
            ),
            "gemini-retired": ModelSpec(
                id="gemini-retired",
                provider="gemini",
                wire_model="gemini-retired",
                status="deprecated",
                protocol="openai_responses",
                base_url="https://generativelanguage.googleapis.com/custom",
                extra_headers={"X-Custom-Header": "1"},
                tags=["retired_tag", "fast"],
            ),
        },
    )
    store = ModelCatalogStore(models_path=Path("nonexistent_test_file.yaml"))
    store.configure_paths()
    from monika.core.models.store import ModelCatalogSnapshot, build_catalog_indexes

    pi, mi, ci, pwi, pci, gi = build_catalog_indexes(doc)
    snap = ModelCatalogSnapshot(
        document=doc,
        discovery=DiscoveredCatalogDocument(),
        active_version=1,
        discovery_version=0,
        settings_version=0,
        models_catalog_hash="abc",
        bootstrapped_from_seed=False,
        provider_index=pi,
        model_index=mi,
        canonical_id_by_lower=ci,
        provider_wire_index=pwi,
        provider_canonical_index=pci,
        global_alias_index=gi,
    )

    assert split_provider_prefix("", snap) == (None, "")
    assert split_provider_prefix("antigravity@work/gemini-4-argon", snap) == ("antigravity@work", "gemini-4-argon")
    assert split_provider_prefix("gemini:gemini-4-argon", snap) == ("gemini", "gemini-4-argon")
    assert split_provider_prefix("myanth/claude-sonnet-4-5", snap) == ("anthropic", "claude-sonnet-4-5")
    assert split_provider_prefix("myanth:claude-sonnet-4-5", snap) == ("anthropic", "claude-sonnet-4-5")

    # Alias + provider_wire_models resolution + empty/prefix/wire fallback
    assert resolve_model_entry("", snap) == ("", None)
    assert resolve_model_entry("g4a", snap)[0] == "gemini-4-argon"
    assert resolve_model_entry("or-g4", snap, provider_hint="openrouter")[0] == "gemini-4-argon"
    assert resolve_model_entry("or-cross", snap, provider_hint="openrouter")[0] == "gemini-4-argon"
    assert resolve_model_entry("alias-only", snap, provider_hint="openrouter") == ("alias-only", None)
    assert resolve_model_entry("anthropic/gemini-4-argon", snap)[0] == "gemini-4-argon"
    assert resolve_wire_model("google", "gemini-4-argon", snap) == "gemini-4-argon"
    assert resolve_wire_model("claude", "claude-sonnet-4-5", snap) == "claude-sonnet-4-5"
    assert resolve_wire_model("openrouter", "gemini-4-argon", snap) == "google/gemini-4-argon"
    assert resolve_wire_model("openrouter", "g4a", snap) == "google/gemini-4-argon"
    assert resolve_wire_model("anthropic", "g4a", snap) == "gemini-4-argon"
    assert resolve_wire_model("openrouter", "alias-only", snap) == "custom/or-model"
    assert resolve_wire_model("unknown", "custom-wire", snap) == "custom-wire"

    # 9Router sub-prefix preservation when uncataloged
    niner_doc = ModelCatalogDocument(
        providers={
            "ninerouter": ProviderSpec(id="ninerouter", display_name="9R", kind="router", prefixes=["9router/"])
        },
        models={},
    )
    pi_nr, mi_nr, ci_nr, pwi_nr, pci_nr, gi_nr = build_catalog_indexes(niner_doc)
    snap_nr = ModelCatalogSnapshot(
        document=niner_doc,
        discovery=DiscoveredCatalogDocument(),
        active_version=1,
        discovery_version=0,
        settings_version=0,
        models_catalog_hash="nr",
        bootstrapped_from_seed=False,
        provider_index=pi_nr,
        model_index=mi_nr,
        canonical_id_by_lower=ci_nr,
        provider_wire_index=pwi_nr,
        provider_canonical_index=pci_nr,
        global_alias_index=gi_nr,
    )
    assert resolve_wire_model("9router", "9router/kr/unlisted", snap_nr) == "kr/unlisted"

    # Route enabled vs fail-closed disabled provider + hints + overrides
    r_ok = resolve_route("gemini-4-argon", snap)
    assert r_ok.enabled is True and r_ok.protocol == "google_gemini"
    r_dis = resolve_route("opencode/disabled-test", snap)
    assert r_dis.enabled is False and r_dis.provider_enabled is False
    assert resolve_route("unknown-m", snap, task_role_provider="gemini").provider_id == "gemini"
    assert resolve_route("unknown-m", snap, provider_hint="gemini").provider_id == "gemini"
    assert resolve_route("unknown-m", snap).provider_id == "openrouter"
    assert resolve_route("antigravity@work/unknown-m", snap).antigravity_profile_id == "work"
    assert resolve_route("unknown-m", snap, provider_hint="unregistered").enabled is False
    r_ret = resolve_route("gemini-retired", snap)
    assert r_ret.protocol == "openai_responses" and r_ret.extra_headers["X-Custom-Header"] == "1"

    # Env override base_url, model base_url override, None provider, fallback without env
    assert (
        resolve_effective_base_url(snap.provider_index["gemini"], snap.model_index["gemini-retired"])
        == "https://generativelanguage.googleapis.com/custom"
    )
    assert resolve_effective_base_url(None) is None
    monkeypatch.delenv("ANTIGRAVITY_BRIDGE_URL", raising=False)
    assert resolve_effective_base_url(snap.provider_index["antigravity"]) == "http://127.0.0.1:8877/v1"
    monkeypatch.setenv("ANTIGRAVITY_BRIDGE_URL", "http://127.0.0.1:9988/v1")
    assert resolve_effective_base_url(snap.provider_index["antigravity"]) == "http://127.0.0.1:9988/v1"

    # OpenCode fallback dialect rules
    assert infer_opencode_dialect("jev-1.15") == "systemone"
    assert infer_opencode_dialect("gemini-5") == "generate-content"
    assert infer_opencode_dialect("claude-6") == "messages"
    assert infer_opencode_dialect("gpt-6-mini") == "responses"
    assert infer_opencode_dialect("some-oss-model") == "chat-completions"

    # Compatibility, context window, max tokens, pricing, cache, rate limits, tags, router matrix
    assert is_model_compatible_with_provider("gemini-4-argon", "openrouter", snap) is True
    assert is_model_compatible_with_provider("gemini-4-argon", "gemini", snap) is True
    assert is_model_compatible_with_provider("gemini:gemini-4-argon", "gemini", snap) is True
    assert is_model_compatible_with_provider("gemini:gemini-4-argon", "openrouter", snap) is True
    assert is_model_compatible_with_provider("gemini:gemini-4-argon", "anthropic", snap) is False
    assert is_model_compatible_with_provider("g4a", "openrouter", snap) is True
    assert is_model_compatible_with_provider("g4a", "anthropic", snap) is False
    assert is_model_compatible_with_provider("unknown-x", "openrouter", snap) is True
    assert is_model_compatible_with_provider("unknown-x", "gemini", snap) is False
    assert is_model_compatible_with_provider("gemini-4-argon", "missing", snap) is False
    assert resolve_effective_context_window("gemini-4-argon", snap) == 1048576
    assert resolve_effective_context_window("unknown", snap) == DEFAULT_SAFE_CAPABILITIES.context_window
    assert resolve_effective_context_window("unknown", snap, provider_name="unregistered") == (
        DEFAULT_SAFE_CAPABILITIES.context_window
    )
    assert resolve_effective_context_window("unknown", snap, provider_name="gemini") == 1048576
    assert resolve_effective_context_window("unknown", snap, proxy_limit=50000) == 50000
    assert (
        resolve_effective_max_tokens("gemini-4-argon", snap, requested_max_tokens=16384, thinking_budget=16384) == 20480
    )
    assert resolve_effective_max_tokens("unknown", snap) == DEFAULT_SAFE_CAPABILITIES.max_output_tokens

    assert is_model_paid("gemini-4-argon", "gemini", is_direct_free_tier=True, snapshot=snap) is False
    assert is_model_paid("gemini-4-argon", "gemini", is_direct_free_tier=False, snapshot=snap) is True
    assert is_model_paid("gemini-4-argon", "antigravity", auth_method="oauth-personal", snapshot=snap) is False
    assert is_model_paid("gemini-4-argon", "antigravity", auth_method="gemini-api-key", snapshot=snap) is True
    assert is_model_paid("gemini-4-argon", "antigravity", auth_method="custom-auth", snapshot=snap) is True
    assert is_model_paid("x", "opencode", plan="go", snapshot=snap) is False
    assert is_model_paid("x", "opencode", plan="zen", snapshot=snap) is True
    assert is_model_paid("openrouter/free", "openrouter", snapshot=snap) is False
    assert is_model_paid("vendor/x:free", "openrouter", snapshot=snap) is False
    assert is_model_paid("", snapshot=snap) is False
    assert resolve_pricing("unknown", snap).is_free is False
    assert resolve_reasoning_config("unknown", snap).supported is False
    assert resolve_rate_limits("gemini-4-argon", snap).rpm == 60
    assert resolve_rate_limits("unknown", snap).rpm is None
    assert resolve_cache_config("gemini-4-argon", snap) == (True, "gemini_context", 4096, False)
    assert resolve_cache_config("unknown", snap) == (False, "none", None, False)
    assert [m.id for m in query_models_by_tags(["fast"], snap)] == ["openrouter/free"]
    assert [m.id for m in query_models_by_tags(["retired_tag"], snap, only_enabled=False)] == ["gemini-retired"]
    assert query_models_by_tags(["retired_tag"], snap, only_enabled=True) == []
    matrix = build_router_matrix(snap, only_enabled_providers=True)
    assert "gemini-4-argon" in matrix["deep"] and "openrouter/free" in matrix["free"]
    matrix_all = build_router_matrix(snap, only_enabled_providers=False)
    assert "openrouter/free" in matrix_all["fast"]

    # Throughput guard: 100k catalog evaluations in < 15s (AGENTS.md §5.6)
    t0 = time.monotonic()
    for _ in range(25000):
        get_capabilities("gemini-4-argon", snap)
        resolve_route("gemini-4-argon", snap)
        resolve_wire_model("openrouter", "gemini-4-argon", snap)
        is_model_paid("gemini-4-argon", "gemini", is_direct_free_tier=False, snapshot=snap)
    assert time.monotonic() - t0 < 15.0


def test_phase1_hot_reload_role_wall_clock_and_run_card(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # role_wall_clock catalog default thinking fallback (dynamic reasoning model defaults to high -> 480s!)
    dyn_models = tmp_path / "dyn_models.yaml"
    dyn_doc = ModelCatalogDocument(
        providers={"gemini": ProviderSpec(id="gemini", display_name="Gemini")},
        models={
            "custom-think-high": ModelSpec(
                id="custom-think-high",
                provider="gemini",
                wire_model="custom-think-high",
                reasoning=ReasoningSpec(
                    supported=True, style="budget", supported_efforts=("low", "high"), default_effort="high"
                ),
            ),
            "custom-no-think": ModelSpec(
                id="custom-no-think",
                provider="gemini",
                wire_model="custom-no-think",
                reasoning=ReasoningSpec(supported=False),
            ),
        },
    )
    dyn_models.write_text(yaml.safe_dump(dyn_doc.model_dump(mode="json"), sort_keys=False), encoding="utf-8")
    store = ModelCatalogStore.get_instance()
    store.configure_paths(models_path=dyn_models)
    try:
        cfg = {
            "llm": {
                "task_roles": {
                    "stage1_fundamental": {"primary": "custom-think-high", "max_turn_cost_usd": 2.5},
                    "fast_role": {"primary": "custom-no-think"},
                }
            }
        }
        assert resolve_role_wall_clock_budget(cfg, "trading", "stage1_fundamental") == (2.5, 480.0)
        assert resolve_role_wall_clock_budget(cfg, "trading", "fast_role")[0] == pytest.approx(1.5)
        assert resolve_role_wall_clock_budget(cfg, "trading", "")[0] == pytest.approx(1.5)
    finally:
        store.clear_path_overrides()

    # run_card includes models_catalog_hash & passes verify()
    card = RunCardGenerator.generate(settings={"trading": {"risk": {"risk_percent_per_trade": 1.0}}})
    assert "models_catalog_hash" in card["config_fingerprint"]
    assert RunCardGenerator.verify(card)[0] is True

    # ConfigReloader & ConfigManager watch models.yaml + safely handle corrupt models.yaml error path
    s_path = tmp_path / "settings.yaml"
    m_path = tmp_path / "models.yaml"
    s_path.write_text("app_name: Monika\npaper_trading:\n  enabled: true\n", encoding="utf-8")
    m_path.write_text("schema_version: 1\nproviders: {}\nmodels: {}\n", encoding="utf-8")
    reloader = ConfigReloader(str(s_path))
    m_path.write_text("schema_version: 1\nproviders: {}\nmodels: {}\n# touched\n", encoding="utf-8")
    future_ts = time.time() + 10.0
    import os

    os.utime(m_path, (future_ts, future_ts))
    assert reloader.check_and_reload() is True

    bad_m = tmp_path / "bad_hot_models.yaml"
    bad_m.write_text("- corrupt", encoding="utf-8")
    store.configure_paths(
        models_path=bad_m, seed_path=tmp_path / "no_seed.yaml", discovery_path=tmp_path / "no_disc.json"
    )
    try:
        os.utime(m_path, (future_ts + 5.0, future_ts + 5.0))
        assert reloader.check_and_reload() is True

        cm_bad = ConfigManager(config_paths=[str(s_path), str(bad_m)])
        os.utime(s_path, (future_ts + 10.0, future_ts + 10.0))
        reloaded = cm_bad.check_for_updates()
        assert reloaded.get("app_name") == "Monika"
    finally:
        store.clear_path_overrides()

    # ConfigManager watches models.yaml when present
    monkeypatch.setenv("MONIKA_CONFIG_DIR", str(tmp_path))
    cm = ConfigManager()
    assert any(p.endswith("models.yaml") for p in cm.config_paths)
