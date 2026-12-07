"""Unit tests for UDMC-backed candidate selection, tier grouping, and router matrix (`core/models/candidates.py`)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from monika.core.models.candidates import (
    get_candidate_models,
    get_router_matrix,
    get_tier_models,
    make_role_config,
)
from monika.core.models.schema import (
    CapabilitiesSpec,
    ModelCatalogDocument,
    ModelSpec,
    PricingSpec,
    ProviderSpec,
    ReasoningSpec,
)
from monika.core.models.store import ModelCatalogStore


def _build_store(tmp_path: Path, doc: ModelCatalogDocument) -> ModelCatalogStore:
    tmp_path.mkdir(parents=True, exist_ok=True)
    m_path = tmp_path / "models.yaml"
    m_path.write_text(yaml.safe_dump(doc.model_dump(mode="json"), sort_keys=False), encoding="utf-8")
    return ModelCatalogStore(models_path=m_path, seed_path=tmp_path / "seed.yaml")


def _prov(pid: str, **kwargs: object) -> ProviderSpec:
    defaults: dict[str, object] = {
        "id": pid,
        "display_name": pid.title(),
        "base_url": "https://api.example.com/v1",
    }
    defaults.update(kwargs)
    return ProviderSpec.model_validate(defaults)


def test_tier_matching_normalization_and_settings_overrides(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    doc = ModelCatalogDocument(
        providers={
            "ollama": _prov("ollama", base_url="http://127.0.0.1:11434/v1", allow_local_endpoint=True),
            "openai": _prov("openai"),
            "groq": _prov("groq"),
            "openrouter": _prov("openrouter"),
        },
        models={
            "inactive-m": ModelSpec(id="inactive-m", provider="openai", wire_model="inactive-m", status="deprecated"),
            "tagged-m": ModelSpec(
                id="tagged-m",
                provider="openai",
                wire_model="tagged-m",
                cost_tier="premium",
                tags=["custom_tag"],
            ),
            "qwen3": ModelSpec(
                id="qwen3",
                provider="ollama",
                wire_model="qwen3",
                cost_tier="free",
                capabilities=CapabilitiesSpec(context_window=32768),
            ),
            "ollama:llama3": ModelSpec(
                id="ollama:llama3",
                provider="ollama",
                wire_model="llama3",
                cost_tier="free",
                capabilities=CapabilitiesSpec(context_window=32768),
            ),
            "free-huge": ModelSpec(
                id="free-huge",
                provider="openai",
                wire_model="free-huge",
                cost_tier="free",
                pricing=PricingSpec(is_free=True),
                capabilities=CapabilitiesSpec(context_window=1_048_576, prompt_tier="standard"),
            ),
            "groq-cheap": ModelSpec(
                id="groq-cheap",
                provider="groq",
                wire_model="groq-cheap",
                cost_tier="cheap",
                capabilities=CapabilitiesSpec(prompt_tier="standard"),
            ),
            "embed-m": ModelSpec(
                id="embed-m",
                provider="openai",
                wire_model="embed-m",
                cost_tier="free",
                capabilities=CapabilitiesSpec(model_class="embedding", context_window=8192),
            ),
            "dec-m": ModelSpec(
                id="dec-m",
                provider="openai",
                wire_model="dec-m",
                capabilities=CapabilitiesSpec(model_class="decision"),
            ),
            "smart-cheap": ModelSpec(
                id="smart-cheap",
                provider="openai",
                wire_model="smart-cheap",
                cost_tier="balanced",
                reasoning=ReasoningSpec(supported=True),
                capabilities=CapabilitiesSpec(prompt_tier="full_frontier"),
            ),
            "custom-user": ModelSpec(
                id="custom-user",
                provider="openai",
                wire_model="custom-user",
                source="user",
                cost_tier="premium",
                capabilities=CapabilitiesSpec(prompt_tier="standard"),
            ),
        },
    )
    store = _build_store(tmp_path, doc)
    monkeypatch.setattr(ModelCatalogStore, "get_instance", classmethod(lambda cls: store))

    # Tag direct match + settings tier overrides (canonical and legacy alias)
    assert get_tier_models("custom_tag") == ["tagged-m"]
    assert get_candidate_models(
        {"benchmark": {"tiers": {"decision_model": {"models": ["m1", "  "]}}}}, "decision_model"
    ) == ["m1"]
    assert get_candidate_models({"benchmark": {"tiers": {"system_one": {"models": ["m-leg"]}}}}, "system_one") == [
        "m-leg"
    ]
    assert get_candidate_models(
        {"benchmark": {"tiers": {"decision_model": {"models": "not-list"}}}}, "decision_model"
    ) == ["dec-m"]

    # Built-in tier matchers & normalization
    small_free = get_tier_models("small_free_local")
    assert "ollama:qwen3" in small_free
    assert "ollama:llama3" in small_free
    assert "groq-cheap" in small_free
    assert "free-huge" not in small_free
    assert "embed-m" not in small_free

    assert get_tier_models("decision_model") == ["dec-m"]
    assert "groq-cheap" in get_tier_models("cheap_efficient")
    assert "smart-cheap" in get_tier_models("cheap_smart")
    hi = get_tier_models("high_intelligence")
    assert "tagged-m" in hi
    assert "smart-cheap" in hi
    assert "custom-user" in hi

    # Unknown tier falls back through _matches_tier(False) -> udmc_ids
    fallback_all = get_candidate_models(None, tier="nonexistent_tier")
    assert "qwen3" in fallback_all
    assert "inactive-m" not in fallback_all
    assert "embed-m" not in fallback_all

    # Settings with model_catalog + non-list candidates fallback
    res_catalog = get_candidate_models(
        {
            "llm": {
                "model_catalog": {
                    "bad": "not-dict",
                    "old-cat": {"provider": "openai", "deprecated": True},
                    "live-cat": {"provider": "openai"},
                }
            },
            "benchmark": {"candidates": "not-a-list"},
        }
    )
    assert "live-cat" in res_catalog
    assert "old-cat" not in res_catalog

    # Settings with explicit benchmark.candidates appends custom non-seed active models
    res_cands = get_candidate_models(
        {
            "benchmark": {
                "candidates": [
                    "bad-entry",
                    {"enabled": False, "id": "disabled-m"},
                    {"enabled": True},
                    {"id": "c-id"},
                    {"name": "c-name"},
                    {"model_id": "c-mid"},
                ]
            }
        }
    )
    assert res_cands == ["c-id", "c-name", "c-mid", "custom-user"]


def test_router_matrix_derivation_and_make_role_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Case 1: Empty router providers, empty gemini-flash/claude35 groups, single-route skip
    minimal_doc = ModelCatalogDocument(
        providers={"openai": _prov("openai")},
        models={
            "inactive-wire": ModelSpec(
                id="inactive-wire",
                provider="openai",
                wire_model="inactive-wire",
                status="deprecated",
                provider_wire_models={"openrouter": "openai/inactive-wire"},
            ),
            "single-route": ModelSpec(
                id="single-route",
                provider="openai",
                wire_model="single-route",
                provider_wire_models={},
            ),
            "dup-route": ModelSpec(
                id="dup-route",
                provider="openai",
                wire_model="dup-route",
                provider_wire_models={"openai": "dup-route"},
            ),
            "claude-3.5-sonnet": ModelSpec(
                id="claude-3.5-sonnet",
                provider="openai",
                wire_model="claude-3.5-sonnet",
                status="deprecated",
            ),
        },
    )
    store1 = _build_store(tmp_path / "s1", minimal_doc)
    monkeypatch.setattr(ModelCatalogStore, "get_instance", classmethod(lambda cls: store1))

    assert get_router_matrix({"benchmark": {"router_matrix": {"g1": ["a", "b"]}}}) == {"g1": ["a", "b"]}
    assert get_router_matrix({"benchmark": {"router_matrix": {}}}) == {}

    role_cfg = make_role_config(max_tokens=4096, task_role="debate_judge")
    assert role_cfg["max_tokens"] == 4096
    assert role_cfg["task_role"] == "debate_judge"
    assert {"openai", "9router", "ninerouter", "nine_router", "vertex"}.issubset(role_cfg["thinking"].keys())

    # Case 2: Full openrouter + ninerouter aliases, direct routes, gemini-flash, and direct claude-3.5-sonnet
    rich_doc = ModelCatalogDocument(
        providers={
            "openai": _prov("openai"),
            "gemini": _prov("gemini"),
            "anthropic": _prov("anthropic"),
            "openrouter": _prov(
                "openrouter",
                model_aliases={
                    "m-multi": "openai/m-multi",
                    "m-already": "openai/m-already",
                    "gemini-2.5-flash": "google/gemini-2.5-flash",
                    "claude-3.5-sonnet": "anthropic/claude-3.5-sonnet",
                },
            ),
            "ninerouter": _prov(
                "ninerouter",
                model_aliases={
                    "m-multi": "nr/m-multi",
                    "m-already": "nr/m-already",
                },
            ),
        },
        models={
            "m-multi": ModelSpec(
                id="m-multi",
                provider="openai",
                wire_model="m-multi",
                provider_wire_models={"ninerouter": "nr/other", "openai": "m-multi"},
            ),
            "m-already": ModelSpec(
                id="m-already",
                provider="openai",
                wire_model="m-already",
                provider_wire_models={
                    "openrouter": "openai/m-already",
                    "ninerouter": "nr/m-already",
                },
            ),
            "gemini-2.5-flash": ModelSpec(id="gemini-2.5-flash", provider="gemini", wire_model="gemini-2.5-flash"),
            "gemini-3-flash": ModelSpec(id="gemini-3-flash", provider="gemini", wire_model="gemini-3-flash"),
            "gemini-live-flash": ModelSpec(id="gemini-live-flash", provider="gemini", wire_model="gemini-live-flash"),
            "nr-gemini-flash": ModelSpec(id="nr-gemini-flash", provider="ninerouter", wire_model="nr/gemini-flash"),
            "claude-3.5-sonnet": ModelSpec(
                id="claude-3.5-sonnet",
                provider="anthropic",
                wire_model="claude-3-5-sonnet-20241022",
            ),
        },
    )
    store2 = _build_store(tmp_path / "s2", rich_doc)
    monkeypatch.setattr(ModelCatalogStore, "get_instance", classmethod(lambda cls: store2))
    matrix2 = get_router_matrix()
    assert "openai/m-multi" in ":".join(matrix2["m-multi"])
    assert "9router:nr/m-multi" in matrix2["m-multi"]
    assert "9router:nr/gemini-flash" in matrix2["gemini-flash"]
    assert "openrouter:anthropic/claude-3.5-sonnet" in matrix2["claude-3.5-sonnet"]

    # Case 3: claude-3-5-sonnet variant key inside openrouter.model_aliases (elif any branch)
    variant_doc = ModelCatalogDocument(
        providers={
            "anthropic": _prov("anthropic"),
            "openrouter": _prov(
                "openrouter",
                model_aliases={
                    "unrelated": "foo/bar",
                    "anthropic/claude-3-5-sonnet-beta": "anthropic/claude-3.5-sonnet:beta",
                },
            ),
        },
        models={
            "claude-3-5-sonnet": ModelSpec(
                id="claude-3-5-sonnet",
                provider="anthropic",
                wire_model="claude-3-5-sonnet",
            )
        },
    )
    store3 = _build_store(tmp_path / "s3", variant_doc)
    monkeypatch.setattr(ModelCatalogStore, "get_instance", classmethod(lambda cls: store3))
    matrix3 = get_router_matrix()
    assert "openrouter:anthropic/claude-3.5-sonnet:beta" in matrix3["claude-3.5-sonnet"]
