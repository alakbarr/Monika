"""Comprehensive tests for P3-B: bind_skill_to_agents, Tier-2 prompt injection, and 3 Deep Research profiles."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.agent.chat import _tier_deep_research as deep_mod
from monika.application.analysis.prompt import prompt_compiler as pc_mod
from monika.application.analysis.prompt.prompt_compiler import PromptCompiler, compile_four_block_prompt
from monika.application.analysis.subagent_spawner import DynamicSubagentPool
from monika.application.analysis.tools.definitions.system import BIND_SKILL_TO_AGENTS_TOOL
from monika.application.analysis.tools.domain import skill_tools as domain_skill_tools
from monika.application.analysis.tools.handlers import skills_tools
from monika.application.skills.consumer_cache import SkillConsumerCache, get_skill_consumer_cache
from monika.application.skills.unified_runtime import UnifiedSkillsRuntime, get_skills_runtime
from monika.core.security.tool_classification import (
    ToolCapability,
    classify_extended_hitl_tool,
    is_autonomous_cron_safe_tool,
    resolve_tool_capability,
)


def _write_runtime_skill(
    rt_dir: Path, slug: str, *, category: str = "trading", body: str = "Rule 1: Wait spring."
) -> None:
    target_dir = rt_dir / category / slug
    target_dir.mkdir(parents=True, exist_ok=True)
    content = (
        f"---\n"
        f"name: {slug}\n"
        f'description: "Runtime skill {slug}"\n'
        f"version: 1.0.0\n"
        f"category: {category.upper()}\n"
        f"tags: [{category}, test]\n"
        f"---\n\n"
        f"# {slug}\n\n"
        f"## Core Rules\n{body}\n"
    )
    (target_dir / "SKILL.md").write_text(content, encoding="utf-8")


def test_consumer_cache_runtime_persistence_and_role_lookup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("monika.application.skills.consumer_cache.get_runtime_skills_dir", lambda: tmp_path)
    cache = SkillConsumerCache()

    assert cache.get_bound_skills_for_role("") == []
    assert cache.get_bound_skills_for_role("specialist_technical") == []

    # Invalid/malformed runtime bindings file is safely ignored
    bindings_file = tmp_path / "consumer_bindings.json"
    bindings_file.write_text("{bad-json", encoding="utf-8")
    assert cache.get_bound_skills_for_role("specialist_technical") == []

    cache.clear()
    bindings_file.write_text('["not-a-dict"]', encoding="utf-8")
    assert cache.snapshot() == {}

    cache.clear()
    bindings_file.write_text(
        json.dumps(
            {
                "wyckoff-accumulation": ["specialist_technical", ""],
                "empty-roles": ["   "],
                "bad-entry": "not-list",
            }
        ),
        encoding="utf-8",
    )
    assert cache.get_bound_skills_for_role("specialist_technical") == ["wyckoff-accumulation"]
    assert cache.is_allowed_for_role("wyckoff-accumulation", "specialist_technical") is True
    assert cache.is_allowed_for_role("wyckoff-accumulation", "specialist_macro") is False

    # Already non-empty cache skips re-hydrating when runtime dir changes without clear()
    other_dir = tmp_path / "other"
    other_dir.mkdir()
    monkeypatch.setattr("monika.application.skills.consumer_cache.get_runtime_skills_dir", lambda: other_dir)
    assert cache.get_bound_skills_for_role("specialist_technical") == ["wyckoff-accumulation"]

    # File read_text OSError on empty cache -> ignored cleanly
    cache.clear()
    (other_dir / "consumer_bindings.json").write_text("{}", encoding="utf-8")
    with patch("pathlib.Path.read_text", side_effect=OSError("perm denied")):
        assert cache.get_bound_skills_for_role("specialist_technical") == []

    monkeypatch.setattr("monika.application.skills.consumer_cache.get_runtime_skills_dir", lambda: tmp_path)
    cache.clear()
    bindings_file.write_text(
        json.dumps({"wyckoff-accumulation": ["specialist_technical", ""]}),
        encoding="utf-8",
    )
    cache.get_bound_skills_for_role("specialist_technical")

    # Persist failure handled cleanly + empty role removal via remove_skill
    cache.set_consumers("wyckoff-accumulation", ["specialist_technical", "deep_research"])
    cache.set_consumers("temp-skill", ["risk_officer"])
    assert cache.get_consumers("temp-skill") == ["risk_officer"]
    cache.remove_skill("temp-skill")
    assert cache.get_consumers("temp-skill") == []
    with patch("monika.application.skills.consumer_cache.atomic_write_text", side_effect=OSError("disk full")):
        cache.persist_runtime_bindings()

    cache.persist_runtime_bindings()
    assert "wyckoff-accumulation" in cache.snapshot()
    persisted = json.loads(bindings_file.read_text(encoding="utf-8"))
    assert persisted["wyckoff-accumulation"] == ["deep_research", "specialist_technical"]


def test_unified_runtime_tier2_prompt_and_prompt_compiler_injection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("monika.application.skills.consumer_cache.get_runtime_skills_dir", lambda: tmp_path)
    monkeypatch.setattr("monika.application.skills.loader.get_runtime_skills_dir", lambda: tmp_path)
    monkeypatch.setattr("monika.application.skills.skills_hub.get_runtime_skills_dir", lambda: tmp_path)

    UnifiedSkillsRuntime.reset()
    cache = get_skill_consumer_cache()
    cache.clear()
    try:
        _write_runtime_skill(
            tmp_path,
            "a-wyckoff-accumulation",
            category="trading",
            body="Spring below support + secondary test with declining volume.\n" + ("Detail line.\n" * 40),
        )
        _write_runtime_skill(
            tmp_path,
            "b-extra-playbook",
            category="trading",
            body="Confirm regime alignment before entry.",
        )
        _write_runtime_skill(
            tmp_path,
            "second-playbook",
            category="general",
            body="Always verify primary documentation.",
        )

        rt = UnifiedSkillsRuntime(search_directories=[str(tmp_path)])
        assert rt.get_bound_skills_tier2_prompt(task_role="") == ""
        assert rt.get_bound_skills_tier2_prompt(task_role="specialist_technical") == ""

        cache.set_consumers("a-wyckoff-accumulation", ["specialist_technical"])
        cache.set_consumers("b-extra-playbook", ["specialist_technical"])
        cache.set_consumers("second-playbook", ["specialist_technical"])

        # Trading skill skipped for coding domain; general skill kept
        coding_tier2 = rt.get_bound_skills_tier2_prompt(task_role="specialist_technical", domain_profile="coding")
        assert "second-playbook" in coding_tier2
        assert "a-wyckoff-accumulation" not in coding_tier2

        # Budget truncation branch + max_skills=1 cap break branch (stops before 2nd & 3rd)
        one_capped = rt.get_bound_skills_tier2_prompt(
            task_role="specialist_technical",
            domain_profile="trading",
            max_skills=1,
            max_total_chars=5000,
        )
        assert "a-wyckoff-accumulation" in one_capped and "second-playbook" not in one_capped

        short_tier2 = rt.get_bound_skills_tier2_prompt(
            task_role="specialist_technical",
            domain_profile="trading",
            max_skills=2,
            max_total_chars=300,
        )
        assert "[Truncated]" in short_tier2

        tiny_tier2 = rt.get_bound_skills_tier2_prompt(
            task_role="specialist_technical",
            domain_profile="trading",
            max_total_chars=128,
        )
        assert isinstance(tiny_tier2, str)

        # Missing skill slug bound -> skipped cleanly -> empty prompt
        cache.set_consumers("a-wyckoff-accumulation", [])
        cache.set_consumers("second-playbook", [])
        cache.set_consumers("nonexistent-skill-slug", ["macro_analyst"])
        assert rt.get_bound_skills_tier2_prompt(task_role="macro_analyst") == ""

        # Bind a-wyckoff-accumulation to specialist_technical and test PromptCompiler end-to-end
        cache.set_consumers("a-wyckoff-accumulation", ["specialist_technical"])
        with patch("monika.application.skills.unified_runtime.get_skills_runtime", return_value=rt):
            compiled = compile_four_block_prompt(
                task_role="specialist_technical",
                domain_profile="trading",
                role_directive="Analyze technical structure.",
                include_skills_index=False,
                include_workspace_instructions=False,
                inject_cache_anchor=False,
            )
            assert compiled.skills_index_included is True
            assert "Bound Specialization Skills (Tier 2" in compiled.system_prompt
            assert "a-wyckoff-accumulation" in compiled.system_prompt
            assert "Spring below support" in compiled.system_prompt

            compiled_no_bound = compile_four_block_prompt(
                task_role="specialist_technical",
                domain_profile="trading",
                role_directive="Analyze technical structure.",
                include_skills_index=False,
                include_bound_skills=False,
                include_workspace_instructions=False,
                inject_cache_anchor=False,
            )
            assert "Bound Specialization Skills (Tier 2" not in compiled_no_bound.system_prompt

            # Idempotency: calling append_bound_skills_tier2 twice doesn't duplicate
            once = PromptCompiler.append_bound_skills_tier2("Base role prompt", task_role="specialist_technical")
            twice = PromptCompiler.append_bound_skills_tier2(once, task_role="specialist_technical")
            assert once == twice
            assert PromptCompiler.append_bound_skills_tier2("Base", task_role="") == "Base"

            # Compact / force_anchor_for_capable / fallback_padded_prompt paths all inject Tier-2 bound skills
            compact = PromptCompiler.compile_role_system_prompt(
                "Tech role",
                task_role="specialist_technical",
                client=SimpleNamespace(model_name="openrouter/free", provider_name="openrouter"),
            )
            assert "a-wyckoff-accumulation" in compact

            fallback_res = PromptCompiler.compile_role_system_prompt(
                "Tech role",
                task_role="specialist_technical",
                fallback_padded_prompt="Padded prompt base",
            )
            assert "a-wyckoff-accumulation" in fallback_res

            capable_res = PromptCompiler.compile_role_system_prompt(
                "Tech role",
                task_role="specialist_technical",
                force_anchor_for_capable=True,
                settings={},
            )
            assert "a-wyckoff-accumulation" in capable_res

            from monika.domain.ports.runtime_ports import get_cache_breakpoint_manager

            anchor_prefixed = get_cache_breakpoint_manager().CANONICAL_TIER0_ANCHOR.strip() + "\n\nTechnical mandate."
            anchored_res = PromptCompiler.compile_role_system_prompt(
                anchor_prefixed,
                task_role="specialist_technical",
                force_anchor_for_capable=True,
                settings={},
            )
            assert "a-wyckoff-accumulation" in anchored_res

        # Exception paths in compiler fail open without breaking compilation
        with patch(
            "monika.application.skills.unified_runtime.get_skills_runtime",
            side_effect=RuntimeError("skills broken"),
        ):
            assert PromptCompiler.append_bound_skills_tier2("Base", task_role="specialist_technical") == "Base"
            safe_compiled = compile_four_block_prompt(
                task_role="specialist_technical",
                include_skills_index=False,
                include_workspace_instructions=False,
                inject_cache_anchor=False,
            )
            assert isinstance(safe_compiled.system_prompt, str)
    finally:
        cache.clear()
        UnifiedSkillsRuntime.reset()


@pytest.mark.asyncio
async def test_bind_skill_to_agents_and_runtime_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("monika.application.skills.consumer_cache.get_runtime_skills_dir", lambda: tmp_path)
    monkeypatch.setattr("monika.application.skills.loader.get_runtime_skills_dir", lambda: tmp_path)
    monkeypatch.setattr("monika.application.skills.skills_hub.get_runtime_skills_dir", lambda: tmp_path)
    monkeypatch.setattr(
        "monika.application.analysis.tools.handlers.skills_tools.get_runtime_skills_dir", lambda: tmp_path
    )

    cache = get_skill_consumer_cache()
    cache.clear()
    UnifiedSkillsRuntime.reset()
    try:
        # Security classification parity
        assert BIND_SKILL_TO_AGENTS_TOOL["name"] == "bind_skill_to_agents"
        assert resolve_tool_capability("bind_skill_to_agents") == ToolCapability.ADMIN_CONTROL
        assert is_autonomous_cron_safe_tool("bind_skill_to_agents") is False
        assert classify_extended_hitl_tool("bind_skill_to_agents", {"skill_name": "x"})[0] == "hitl_tool_execution"

        # create_skill persists to tmp_path (.runtime/skills), never tracked skills/
        created = await skills_tools.handle_create_skill(
            {
                "skill_name": "wyckoff_test_playbook",
                "category": "trading",
                "description": "Wyckoff accumulation playbook",
                "content": (
                    "# Wyckoff Playbook\n\n"
                    "## Entry Criteria\n- Confirm Spring + Test below trading range support.\n\n"
                    "## Invalidation / Stop Loss\n- Close below Spring low invalidates setup.\n\n"
                    "## Risk Management\n- Risk max 1% per trade.\n"
                ),
            }
        )
        assert created["status"] == "success", created
        assert (tmp_path / "trading" / "wyckoff_test_playbook" / "SKILL.md").exists()

        # Validation error branches for bind_skill_to_agents
        assert (await skills_tools.handle_bind_skill_to_agents({}))["status"] == "error"
        assert (await skills_tools.handle_bind_skill_to_agents({"skill_name": "missing_xyz"}))["status"] == "error"
        assert (
            await skills_tools.handle_bind_skill_to_agents(
                {"skill_name": "wyckoff_test_playbook", "agent_roles": ["specialist_technical"], "mode": "bogus"}
            )
        )["status"] == "error"
        assert (
            await skills_tools.handle_bind_skill_to_agents(
                {"skill_name": "wyckoff_test_playbook", "agent_roles": ["unknown_agent_xyz"]}
            )
        )["status"] == "error"
        assert (
            await skills_tools.handle_bind_skill_to_agents({"skill_name": "wyckoff_test_playbook", "agent_roles": 123})
        )["status"] == "error"

        # Fallback assertions covering _extract_summary & handle_skill_view non-dir path
        with (
            patch("monika.application.analysis.tools.handlers.skills_tools.load_skill", side_effect=OSError("io")),
            patch.object(get_skills_runtime().hub, "get_skill", return_value=None),
        ):
            assert "Fallback Skill" in skills_tools._extract_summary("fallback_skill")
        with (
            patch("monika.application.analysis.tools.handlers.skills_tools.load_skill", return_value="content"),
            patch.object(get_skills_runtime().hub, "get_skill", return_value=None),
            patch(
                "monika.application.analysis.tools.handlers.skills_tools._resolve_skill_dir",
                return_value=tmp_path / "missing_dir",
            ),
        ):
            view_res = await skills_tools.handle_skill_view({"skill_name": "wyckoff_test_playbook"})
            assert view_res["status"] == "success"

        # Add mode via comma-separated string with duplicate role (offline sidecar fallback)
        res_add = await skills_tools.BindSkillToAgentsHandler().execute(
            {
                "skill_name": "wyckoff_test_playbook",
                "agent_roles": "specialist_technical, deep_research, specialist_technical",
            }
        )
        assert res_add["status"] == "success"
        assert res_add["db_persisted"] is False
        assert res_add["bound_agents"] == ["deep_research", "specialist_technical"]
        assert (tmp_path / "consumer_bindings.json").exists()

        # _skill_exists fallback when skill is resolved via loader instead of hub cache
        with patch.object(get_skills_runtime().hub, "get_skill", return_value=None):
            assert skills_tools._skill_exists("wyckoff_test_playbook") is True

        # Remove mode
        res_rm = await skills_tools.handle_bind_skill_to_agents(
            {"skill_name": "wyckoff_test_playbook", "agent_roles": ["deep_research"], "mode": "remove"}
        )
        assert res_rm["bound_agents"] == ["specialist_technical"]

        # Replace mode via domain unified tool wrapper + mocked DB success
        with patch(
            "monika.application.services.skill_workspace_service.SkillWorkspaceService.update_consumers",
            AsyncMock(return_value={"status": "ok", "consumers": ["monika", "specialist_macro"]}),
        ):
            out_json = await domain_skill_tools.handle_bind_skill_to_agents_tool(
                domain_skill_tools.BindSkillToAgentsInput(
                    skill_name="wyckoff_test_playbook",
                    agent_roles=["monika", "specialist_macro"],
                    mode="replace",
                )
            )
            parsed = json.loads(out_json)
            assert parsed["db_persisted"] is True
            assert parsed["bound_agents"] == ["monika", "specialist_macro"]
    finally:
        cache.clear()
        UnifiedSkillsRuntime.reset()


@pytest.mark.asyncio
async def test_deep_research_three_dynamic_profiles(monkeypatch: pytest.MonkeyPatch) -> None:
    assert deep_mod.resolve_research_profile("audit codebase", domain_profile="coding") == "general"
    assert deep_mod.resolve_research_profile("Investigasi mendalam prospek XAUUSD") == "macro"
    assert (
        deep_mod.resolve_research_profile("Cari jurnal arXiv tentang Wyckoff lalu buatkan skill") == "knowledge_skill"
    )
    assert deep_mod.resolve_research_profile("Buat strategi backtest RSI walk-forward XAUUSD") == "quant_build"

    pool = DynamicSubagentPool(settings={})
    tools = [
        {"name": "search_academic"},
        {"name": "web_search"},
        {"name": "read_url"},
        {"name": "skills_list"},
        {"name": "skill_view"},
        {"name": "create_skill"},
        {"name": "bind_skill_to_agents"},
        {"name": "run_strategy_backtest"},
        {"name": "run_walk_forward_analysis"},
        {"name": "execute_analysis_code"},
    ]
    ks_specs = pool.decompose_research_query(
        query="Riset Wyckoff dari arXiv & buat skill",
        available_tools=tools,
        research_profile="knowledge_skill",
    )
    assert [s.worker_id for s in ks_specs] == ["worker_literature", "worker_skill_architect"]

    qb_specs = pool.decompose_research_query(
        query="Buat strategi mean reversion backtest",
        available_tools=tools,
        research_profile="quant_build",
    )
    assert [s.worker_id for s in qb_specs] == ["worker_quant_theory", "worker_quant_backtest"]

    class _FakePool:
        def __init__(self, **_kw) -> None:
            pass

        def decompose_research_query(self, **kw):
            self.last_kw = kw
            return [SimpleNamespace(role="researcher")]

        async def run_parallel(self, **_kw):
            return [
                SimpleNamespace(
                    role="researcher",
                    success=True,
                    content="Verified finding.",
                    error="",
                    input_tokens=5,
                    output_tokens=5,
                    tool_calls_made=1,
                )
            ]

    captured_calls: list[dict[str, object]] = []
    fake_store = SimpleNamespace(save_deep_research_intel=AsyncMock())

    async def _fake_harness(**kw):
        captured_calls.append(kw)
        return {"reply": "Synthesized result", "input_tokens": 10, "output_tokens": 10, "tool_calls_made": 1}

    fake_agent = SimpleNamespace(
        settings={},
        user_id="owner",
        _client_research=object(),
        _client_medium=object(),
        _client_lite=object(),
        _client_deep=object(),
        _inject_macro_playbooks=lambda sys_p, user_query="": sys_p,
        _is_macro_event_query=lambda msg: True,
        _execute_tier_via_harness=_fake_harness,
    )
    monkeypatch.setattr("monika.application.analysis.subagent_spawner.DynamicSubagentPool", _FakePool)
    monkeypatch.setattr("monika.application.agent.chat._tier_deep_research._get_chat_store", lambda: fake_store)

    res_ks = await deep_mod.run_tier_deep_research(
        fake_agent,
        "Base",
        [],
        "Cari jurnal arXiv Wyckoff dan buatkan skill",
        domain_profile="trading",
    )
    assert res_ks["reply"] == "Synthesized result"
    assert "Knowledge & Skill Synthesis Architect" in str(captured_calls[0]["system_prompt"])
    assert any(t.get("name") == "bind_skill_to_agents" for t in captured_calls[0]["tools"])
    assert fake_store.save_deep_research_intel.await_count == 0

    res_qb = await deep_mod.run_tier_deep_research(
        fake_agent,
        "Base",
        [],
        "Buat strategi backtest momentum Monte Carlo",
        domain_profile="trading",
    )
    assert res_qb["reply"] == "Synthesized result"
    assert "Principal Quantitative Strategist" in str(captured_calls[1]["system_prompt"])
    assert any(t.get("name") == "run_strategy_backtest" for t in captured_calls[1]["tools"])
    assert fake_store.save_deep_research_intel.await_count == 0
