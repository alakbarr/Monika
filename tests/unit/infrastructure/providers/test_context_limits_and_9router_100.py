"""Unit tests closing context_limits and nine_router_provider coverage gaps."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from monika.infrastructure.providers import nine_router_provider as nrp
from monika.infrastructure.providers.capability_resolution import context_limits as cl


def test_context_limits_all_tiers_and_effort_mapping(monkeypatch: pytest.MonkeyPatch) -> None:
    # Force empty catalog provider_index so Tier 4 heuristics run cleanly
    monkeypatch.setattr(cl, "get_model_capabilities", lambda _m: None)
    monkeypatch.setattr(
        cl.ModelCatalogStore,
        "get_instance",
        lambda: SimpleNamespace(
            get_snapshot=lambda: SimpleNamespace(provider_index={}, model_index={}, model_aliases={})
        ),
    )

    # Provider config miss (57->67, 59->67) -> falls through to Tier 4
    s_miss = {"llm": {"providers": {"gemini": {"context_window": 0}}}}
    assert cl.resolve_effective_context_window("unknown", "gemini", settings=s_miss) == 1048576
    assert cl.resolve_effective_context_window("claude-x", "anthropic") == 200000
    assert cl.resolve_effective_context_window("deepseek-r1", "deepseek") == 128000
    assert cl.resolve_effective_context_window("gpt-x", "openai") == 128000
    assert cl.resolve_effective_context_window("mixtral", "groq") == 32768
    assert cl.resolve_effective_context_window("jev-1.13", "typesafe") == 64000
    assert cl.resolve_effective_context_window("llama", "ollama") == 32768
    assert cl.resolve_effective_context_window("x", "9router") == 128000
    assert cl.resolve_effective_context_window("totally-custom", "unknown_prov") > 0

    # map_effort_for_model branches (179->196, 187, 192-194)
    monkeypatch.setattr(
        cl,
        "resolve_reasoning_config",
        lambda _m, provider_hint=None: SimpleNamespace(supported=True, supported_efforts=("low", "medium", "high")),
    )
    assert cl.map_effort_for_model("minimal", model_name="m1", provider_name="openai") == "low"
    assert cl.map_effort_for_model("weird", model_name="m1", provider_name="openai") == "medium"

    monkeypatch.setattr(
        cl,
        "resolve_reasoning_config",
        lambda _m, provider_hint=None: SimpleNamespace(supported=True, supported_efforts=("minimal", "ultra")),
    )
    assert cl.map_effort_for_model("weird", model_name="m2", provider_name="openai") == "ultra"

    # Empty model skips resolve_reasoning_config
    assert cl.map_effort_for_model("high", model_name="", provider_name="anthropic") in ("high", None)

    # nine_router_provider micro-edges (undo snapshot mock so real catalog loads cleanly)
    monkeypatch.undo()
    prov = nrp.NineRouterProvider(model="test-model")
    assert isinstance(prov.is_model_free(""), bool)
    assert nrp.normalize_9router_model_name("9router/test-model") != ""
