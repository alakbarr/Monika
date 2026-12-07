"""Phase P2 regression suite: 64-role SSoT bijection, RoleCapabilityProfile enforcement,
acyclic legacy aliases, zero-thinking invariance, YAML non-starvation, and live G9 routing.
"""

from __future__ import annotations

import asyncio
from copy import deepcopy
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock
import warnings

import pytest
import yaml

from monika.application.agent.chat.coordinator import ChatAgent
from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
from monika.application.agent.startup_checks import StartupChecker
from monika.core.config.profile_applicator import ALL_TASK_ROLES, PROFILE_METADATA, ProfileApplicator
from monika.core.config.role_profiles import (
    LEGACY_ROLE_ALIASES,
    ROLE_CAPABILITY_PROFILES,
    _ZERO_THINKING_SET,
    get_role_capability_profile,
    resolve_canonical_task_role,
    validate_all_role_profiles,
)
from monika.core.config.settings import load_settings
from monika.infrastructure.llm.adaptive_thinking import (
    PerSymbolAdaptiveThinkingAllocator,
    resolve_turn_thinking_budget,
)
from monika.infrastructure.providers.base_provider import prepare_provider_call
from monika.infrastructure.providers.capabilities import validate_role_token_headroom
from monika.infrastructure.providers.fallback_wrapper import FallbackClientWrapper
from monika.infrastructure.providers.llm_factory import ROLE_ALIASES, LLMFactory


def _load_example_settings() -> dict[str, Any]:
    raw = Path("config/settings.example.yaml").read_text(encoding="utf-8")
    return yaml.safe_load(raw)


def test_p2_64_role_ssot_bijection_and_partition() -> None:
    cfg = _load_example_settings()
    yaml_roles = set(cfg["llm"]["task_roles"].keys())
    canonical = set(ALL_TASK_ROLES)

    assert len(ALL_TASK_ROLES) == 47
    assert len(canonical) == 47, "Duplicate roles detected in ALL_TASK_ROLES"
    assert "adjudication_verifier" in canonical
    assert "decision_chat_intent" in canonical
    assert "stage2_adjudicator" not in canonical
    assert "decision_debate_evaluator" not in canonical
    for g9_role in (
        "coding_agent",
        "code_reviewer",
        "repo_researcher",
        "plan_architect",
        "cua_desktop_operator",
        "deep_research_synthesizer",
    ):
        assert g9_role in canonical
        assert g9_role in yaml_roles

    profiles = validate_all_role_profiles()
    assert set(profiles.keys()) == canonical
    assert yaml_roles == canonical

    zero_roles = set(PerSymbolAdaptiveThinkingAllocator.ZERO_THINKING_ROLES)
    budget_roles = set(PerSymbolAdaptiveThinkingAllocator.ROLE_BASE_BUDGETS.keys())
    assert zero_roles == set(_ZERO_THINKING_SET)
    assert budget_roles.isdisjoint(zero_roles), f"Overlap: {sorted(budget_roles & zero_roles)}"
    assert (budget_roles | zero_roles) == canonical

    for role in canonical:
        profile = profiles[role]
        assert profile.allow_broker_write is False
        expected_budget = 0 if role in zero_roles else PerSymbolAdaptiveThinkingAllocator.ROLE_BASE_BUDGETS[role]
        assert profile.default_thinking_budget == expected_budget, (
            f"Budget drift on {role}: profile={profile.default_thinking_budget} vs allocator={expected_budget}"
        )


def test_p2_profile_applicator_covers_all_64_roles_across_profiles() -> None:
    canonical = set(ALL_TASK_ROLES)
    for profile_key in PROFILE_METADATA:
        built = ProfileApplicator.build_task_roles_config(profile_key, {"gemini": True, "openrouter": True})
        assert set(built.keys()) == canonical


def test_p2_legacy_role_aliases_acyclic_and_warns() -> None:
    assert ROLE_ALIASES is LEGACY_ROLE_ALIASES
    canonical = set(ALL_TASK_ROLES)
    assert set(LEGACY_ROLE_ALIASES.keys()).isdisjoint(canonical)
    assert set(LEGACY_ROLE_ALIASES.values()).issubset(canonical)

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        assert resolve_canonical_task_role("bull_analyst", warn=True) == "debate_bull"
        assert resolve_canonical_task_role("code_modification", warn=True) == "coding_agent"
    assert len(caught) >= 2
    assert any(issubclass(w.category, DeprecationWarning) for w in caught)

    with warnings.catch_warnings(record=True) as clean_caught:
        warnings.simplefilter("always")
        assert resolve_canonical_task_role("stage1_fundamental", warn=True) == "stage1_fundamental"
    assert not [w for w in clean_caught if issubclass(w.category, DeprecationWarning)]


def test_p2_specialist_isolation_and_cua_capabilities() -> None:
    tech = get_role_capability_profile("specialist_technical")
    sent = get_role_capability_profile("specialist_sentiment")
    macro = get_role_capability_profile("specialist_macro")
    assert tech.allowed_tool_categories == ("CORE", "TECHNICAL")
    assert "SENTIMENT" not in tech.allowed_tool_categories
    assert "MACRO" not in tech.allowed_tool_categories
    assert "TECHNICAL" not in sent.allowed_tool_categories
    assert macro.allowed_tool_categories == ("CORE", "MACRO")

    cua = get_role_capability_profile("cua_desktop_operator")
    assert cua.allow_cua is True
    assert cua.allow_filesystem_write is True
    assert cua.allow_broker_write is False

    reviewer = get_role_capability_profile("code_reviewer")
    assert reviewer.allow_filesystem_write is False
    assert reviewer.allow_broker_write is False


def test_p2_yaml_zero_starvation_and_zero_thinking_consistency() -> None:
    cfg = _load_example_settings()
    report = validate_role_token_headroom(cfg)
    assert report["ok"] is True
    assert report["errors"] == []
    assert report["conflicts"] == [], f"Unexpected headroom conflicts: {report['conflicts'][:5]}"

    task_roles = cfg["llm"]["task_roles"]
    for zero_role in PerSymbolAdaptiveThinkingAllocator.ZERO_THINKING_ROLES:
        rc = task_roles[zero_role]
        th = rc.get("thinking", "none")
        if isinstance(th, str):
            assert th.lower() in ("none", "off")
        elif isinstance(th, dict):
            for slot, val in th.items():
                assert str(val).lower() in ("none", "off"), f"{zero_role}.{slot} thinking={val} should be none"

    assert task_roles["news_digest_verifier"]["max_tokens"] >= 1024
    assert task_roles["portfolio_synthesis"]["max_tokens"] >= 4096


def test_p2_legacy_settings_backfills_new_canonical_roles() -> None:
    base_cfg = _load_example_settings()
    stale_cfg = deepcopy(base_cfg)
    for role in ("adjudication_verifier", "decision_chat_intent", "coding_agent", "plan_architect"):
        stale_cfg["llm"]["task_roles"].pop(role, None)

    reloaded = load_settings(stale_cfg)
    for role in ALL_TASK_ROLES:
        assert role in reloaded["llm"]["task_roles"]


def test_p2_zero_thinking_and_prepared_call_enforced_across_stack() -> None:
    prep_zero = prepare_provider_call(
        "anthropic",
        "claude-sonnet-4-6",
        task_role="summarizer",
        requested_budget=8192,
        max_tokens=2048,
    )
    assert prep_zero.thinking_budget == 0
    assert prep_zero.thinking_enabled is False

    prep_verifier = prepare_provider_call(
        "anthropic",
        "claude-sonnet-4-6",
        task_role="adjudication_verifier",
        requested_budget=1024,
        max_tokens=4096,
    )
    assert prep_verifier.thinking_budget == 1024
    assert prep_verifier.thinking_enabled is True
    assert prep_zero.allow_broker_write is False

    prep_code = prepare_provider_call(
        "anthropic",
        "claude-sonnet-4-6",
        task_role="code_modification",
        max_tokens=4096,
    )
    assert prep_code.task_role == "coding_agent"
    assert prep_code.thinking_enabled is True
    assert prep_code.thinking_budget >= 4096
    assert prep_code.max_tokens >= prep_code.thinking_budget + 2048
    assert prep_code.temperature == 1.0
    assert prep_code.allow_filesystem_write is True
    assert prep_code.allow_broker_write is False

    assert (
        resolve_turn_thinking_budget(
            turn=3,
            called_tools={"get_price_data", "get_candles"},
            base_thinking="high",
            is_agentic=True,
            task_role="summarizer",
        )
        == 0
    )


def test_p2_llm_factory_zero_thinking_and_startup_checker() -> None:
    cfg = _load_example_settings()
    checker = StartupChecker(cfg)
    ok, warnings_list = checker._check_task_roles()
    assert ok is True
    assert warnings_list == []

    factory = LLMFactory(cfg)
    for role in ("chat_fast", "context_compaction"):
        client = factory.get_client_for_task(role)
        assert getattr(client, "thinking_budget", 0) == 0
    for role in ("adjudication_verifier", "news_digest_verifier"):
        client = factory.get_client_for_task(role)
        assert getattr(client, "thinking_budget", 0) == 1024


@pytest.mark.asyncio
async def test_p2_fallback_wrapper_applies_prepared_call_without_singleton_mutation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _load_example_settings()
    cfg["llm"].setdefault("providers", {})["anthropic"] = {"enabled": True}
    cfg["llm"].setdefault("model_catalog", {})["claude-sonnet-4-6"] = {"provider": "anthropic"}
    factory = LLMFactory(cfg)

    observed_kwargs: list[dict[str, Any]] = []

    async def fake_generate(**kwargs: Any) -> dict[str, Any]:
        observed_kwargs.append(dict(kwargs))
        return {"ok": True}

    inner = MagicMock()
    inner.provider_name = "anthropic"
    inner.model_name = "claude-sonnet-4-6"
    inner.max_tokens = 4096
    inner.thinking_budget = 10000
    inner.thinking_level = "high"
    inner.temperature = 0.0
    inner.generate_content = AsyncMock(side_effect=fake_generate)

    FallbackClientWrapper._shared_role_slot_cooldowns.pop("coding_agent", None)
    FallbackClientWrapper._shared_role_backoff.pop("coding_agent", None)
    wrapper = FallbackClientWrapper(
        factory,
        primary="claude-sonnet-4-6",
        fallbacks=[],
        role_config=cfg["llm"]["task_roles"]["coding_agent"],
        task_role="coding_agent",
    )
    monkeypatch.setattr(factory, "_create_client_instance", lambda *a, **kw: inner)

    res = await wrapper.generate_content(prompt="Implement feature", max_tokens=2048)
    assert isinstance(res, dict) and res.get("ok") is True
    assert len(observed_kwargs) == 1
    assert observed_kwargs[0]["temperature"] == 1.0
    assert observed_kwargs[0]["max_tokens"] >= 6144
    assert inner.max_tokens == 4096


@pytest.mark.asyncio
async def test_p2_unified_loop_enforces_role_capability_profile_fail_closed() -> None:
    mock_client = MagicMock()
    mock_executor = MagicMock()
    loop_code = UnifiedAgentLoop(
        llm_client=mock_client,
        tool_executor=mock_executor,
        domain_profile="coding",
        task_role="coding_agent",
    )
    blocked_broker = await loop_code._check_safety_fortress(
        call_id="c1",
        tool_name="place_order",
        arguments={"symbol": "EURUSD"},
        effective_approval_cb=lambda *_a: True,
        effective_require_approval=False,
        session_id="s1",
    )
    assert blocked_broker is not None
    assert blocked_broker.error_code == "ROLE_CAPABILITY_DENIED"

    blocked_cua = await loop_code._check_safety_fortress(
        call_id="c2",
        tool_name="computer_use",
        arguments={"action": "click"},
        effective_approval_cb=lambda *_a: True,
        effective_require_approval=False,
        session_id="s1",
    )
    assert blocked_cua is not None
    assert blocked_cua.error_code == "ROLE_CAPABILITY_DENIED"

    loop_reviewer = UnifiedAgentLoop(
        llm_client=mock_client,
        tool_executor=mock_executor,
        domain_profile="coding",
        task_role="code_reviewer",
    )
    blocked_fs = await loop_reviewer._check_safety_fortress(
        call_id="c3",
        tool_name="write_file",
        arguments={"path": "src/a.py", "content": "x"},
        effective_approval_cb=lambda *_a: True,
        effective_require_approval=False,
        session_id="s1",
    )
    assert blocked_fs is not None
    assert blocked_fs.error_code == "ROLE_CAPABILITY_DENIED"


def test_p2_chat_coordinator_resolves_g9_domain_roles(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _load_example_settings()
    resolved_calls: list[str] = []

    def fake_get_client(role: str, _settings: Any = None) -> MagicMock:
        resolved_calls.append(role)
        m = MagicMock()
        m.task_role = role
        return m

    monkeypatch.setattr("monika.application.agent.chat.coordinator.get_client_for_task", fake_get_client)
    coord = ChatAgent(cfg, user_id="cli_user", interface="cli")
    assert coord.resolve_domain_task_role("coding") == "coding_agent"
    assert coord.resolve_domain_task_role("coding", plan_mode=True) == "plan_architect"
    assert coord.resolve_domain_task_role("code_review") == "code_reviewer"
    assert coord.resolve_domain_task_role("repo_research") == "repo_researcher"
    assert coord.resolve_domain_task_role("cua") == "cua_desktop_operator"
    assert coord.resolve_domain_task_role("deep_research_synthesis") == "deep_research_synthesizer"

    for intent in ("coding", "code_review", "plan", "repo_research", "cua", "deep_research_synthesis"):
        c = coord.get_domain_client(intent)
        assert c.task_role in ALL_TASK_ROLES
    for expected in (
        "coding_agent",
        "code_reviewer",
        "plan_architect",
        "repo_researcher",
        "cua_desktop_operator",
        "deep_research_synthesizer",
    ):
        assert expected in resolved_calls
