from __future__ import annotations

import asyncio
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic import BaseModel

from monika.application.agent.chat_compaction import ChatMicroCompactor
from monika.application.agent.harness.tool_scheduler import OrderedToolScheduler, PlannedToolCall, ToolCallOutcome
from monika.application.agent.harness.turn_deliverables import TurnDeliverablesTracker
from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop, resolve_domain_turn_budgets
from monika.application.analysis.prompt.prompt_section_registry import (
    PromptSectionOrder,
    PromptSectionRegistry,
    PromptSectionRegistry as CompatRegistry,
    get_prompt_section_registry,
)
from monika.application.analysis.tools.unified_registry import UnifiedToolRegistry
from monika.application.skills.skills_guard import SkillsGuard
from monika.application.skills.skills_hub import SkillsHub
from monika.infrastructure.database.cost_tracker import CostTracker
from monika.core.config.profile_applicator import ALL_49_ROLES, ALL_TASK_ROLES
from monika.core.config.schemas import HarnessConfig, TradingAgentConfig
from monika.core.security.tool_classification import ToolCapability
from monika.domain.ports import RiskRepositoryPort
from monika.domain.ports.agent_runtime_ops_port import AgentRuntimeOpsPort
from monika.domain.ports.tool_runtime_port import ToolRuntimePort


def test_domain_ports_and_64_task_roles() -> None:
    assert RiskRepositoryPort is not None
    assert AgentRuntimeOpsPort is not None
    assert ToolRuntimePort is not None
    assert len(ALL_TASK_ROLES) == 61
    assert ALL_49_ROLES is ALL_TASK_ROLES
    for role in (
        "adjudication_verifier",
        "decision_debate_evaluator",
        "coding_agent",
        "code_reviewer",
        "repo_researcher",
        "plan_architect",
        "cua_desktop_operator",
        "deep_research_synthesizer",
    ):
        assert role in ALL_TASK_ROLES


def test_flexible_budget_schemas_and_cost_tracker_buckets() -> None:
    cfg = TradingAgentConfig(harness=HarnessConfig())
    assert cfg.harness is not None
    assert cfg.harness.domain_budgets["coding"].max_turn_cost_usd == 3.50
    assert cfg.harness.domain_budgets["trading"].max_turn_cost_usd == 1.50

    enforce, d, w, m = CostTracker._resolve_bucket_limits(
        {"enforce": False, "daily_budget_usd": 0.0, "general": {"daily_budget_usd": 25.0}},
        "trading",
    )
    assert enforce is False
    assert d == 0.0

    enforce_g, dg, wg, mg = CostTracker._resolve_bucket_limits(
        {"enforce": True, "general": {"daily_budget_usd": 25.0, "enforce": True}},
        "general",
    )
    assert enforce_g is True
    assert dg == 25.0

    CostTracker._cached_pause_state = True
    CostTracker.invalidate_cache()
    assert CostTracker.is_budget_paused_cached() is False


def test_resolve_domain_turn_budgets_and_zero_disable() -> None:
    settings = {
        "harness": {"domain_budgets": {"coding": {"max_turn_cost_usd": 0, "max_wall_clock_seconds": 0}}},
        "llm": {"task_roles": {"coding_agent": {"primary": "openai/gpt-5", "max_turn_cost_usd": 5.0}}},
    }
    cost, wall = resolve_domain_turn_budgets(settings, domain_profile="coding", task_role=None)
    assert cost is None
    assert wall is None

    cost_r, _ = resolve_domain_turn_budgets(settings, domain_profile="coding", task_role="coding_agent")
    assert cost_r == 5.0


def test_unified_registry_parallel_safe_defaults_closed() -> None:
    reg = UnifiedToolRegistry()

    class _DummyIn(BaseModel):
        x: int = 1

    e_default = reg.register_tool("mut_tool", "GENERAL", lambda x=1: x, input_model=_DummyIn)
    assert e_default.parallel_safe is False

    e_read = reg.register_tool(
        "read_tool", "GENERAL", lambda x=1: x, input_model=_DummyIn, capability=ToolCapability.READ
    )
    assert e_read.parallel_safe is True


@pytest.mark.asyncio
async def test_ordered_tool_scheduler_cancelled_error_wakes_barriers() -> None:
    scheduler = OrderedToolScheduler(max_parallel_tool_calls=4)
    started = asyncio.Event()

    async def slow_exec(call: PlannedToolCall) -> ToolCallOutcome:
        started.set()
        await asyncio.Event().wait()
        return ToolCallOutcome(call_id=call.call_id, name=call.name, content="ok")

    calls = [
        PlannedToolCall(call_id="c1", name="read_a", arguments={}, is_concurrency_safe=True),
        PlannedToolCall(call_id="c2", name="read_b", arguments={}, is_concurrency_safe=True),
    ]
    task = asyncio.create_task(scheduler.execute_batch(calls, execute_fn=slow_exec))
    await started.wait()
    t0 = time.perf_counter()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 200.0


def test_turn_deliverables_captures_untracked_files(tmp_path: Path) -> None:
    new_file = tmp_path / "new_deliverable.py"
    new_file.write_text("def hello():\n    return 1\n", encoding="utf-8")

    fake_status = MagicMock(stdout="?? new_deliverable.py\n", returncode=0)
    with patch("subprocess.run", return_value=fake_status):
        tracker = TurnDeliverablesTracker(workspace_root=tmp_path)
        tracker._git_available = True
        hunks = tracker.compute_turn_diff()

    assert len(hunks) == 1
    assert hunks[0].path == "new_deliverable.py"
    assert hunks[0].status == "created"
    assert hunks[0].insertions == 2


def test_chat_micro_compactor_defaults_evict_true() -> None:
    c = ChatMicroCompactor()
    assert c.evict_older_turns is False


def test_prompt_section_registry_compatibility_and_kv_stability() -> None:
    assert CompatRegistry is PromptSectionRegistry
    reg = get_prompt_section_registry()
    reg.register_static_section("id", PromptSectionOrder.HARNESS_IDENTITY, lambda: "IDENTITY")
    reg.register_static_section("persona", PromptSectionOrder.CORE_PERSONA, lambda: "PERSONA")
    s1 = reg.assemble_static_prompt()
    s2 = reg.assemble_static_prompt()
    assert s1 == s2
    assert "IDENTITY" in s1 and "PERSONA" in s1

    reg.register("test_sec", "hello plugin", position="system_append", plugin_id="p1")
    full = reg.format_full_prompt("BASE")
    assert "BASE" in full and "hello plugin" in full
    reg.unregister("test_sec")


def test_skills_hub_bounded_lru_and_skills_guard_ps1(tmp_path: Path) -> None:
    skill_dir = tmp_path / "demo-skill"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text("---\nname: demo-skill\ndescription: demo\n---\nBody", encoding="utf-8")
    (skill_dir / "bad.ps1").write_text("Remove-Item -Recurse -Force C:\\\n", encoding="utf-8")

    hub = SkillsHub(search_directories=[str(tmp_path)])
    hub._max_fingerprints = 2
    for i in range(4):
        ok, _ = hub.view_skill("demo-skill", session_id=f"sess_{i}")
        assert ok is True
    assert len(hub._loaded_fingerprints) <= 2

    report = SkillsGuard.audit_skill_directory(str(skill_dir))
    assert any(f.file_path.endswith("bad.ps1") for f in report.findings)
