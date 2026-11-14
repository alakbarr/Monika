"""P4 tests: Tool Registry consolidation, dual-profile context compression, and unified subagent lifecycle."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from monika.application.agent.harness.context_compressor import (
    GENERAL_CODING_RESEARCH_SECTIONS,
    TRADING_SUMMARY_SECTIONS,
    ContextCompressor,
    normalize_compression_profile,
)
from monika.application.agent.harness.subagent_coordinator import SubagentCoordinator
from monika.application.agent.three_part_context_compressor import ThreePartContextCompressor
from monika.application.agent.trajectory_compressor import InvariantTrajectoryCompressor
from monika.application.analysis.subagent.isolated_harness import (
    IsolatedSubagentRunner,
    _subagent_depth,
)
from monika.application.analysis.subagent_spawner import (
    DynamicSubagentPool,
    SubagentSpec,
    SubagentWorker,
)
from monika.application.analysis.tools.domain.delegate_tool import (
    DelegateTaskInput,
    _RegistrySubagentToolExecutor,
    _resolve_delegate_role_profile,
    handle_delegate_task,
)
from monika.application.analysis.tools.domain.tool_search_tools import (
    DescribeToolInput,
    ToolSearchInput,
    get_tool_search_engine,
    handle_describe_tool,
    handle_tool_search,
)
from monika.application.analysis.tools.registry import default_tool_registry
from monika.application.analysis.tools.tool_registry import default_registry
from monika.application.analysis.tools.unified_registry import (
    TOOLSETS,
    UnifiedToolRegistry,
    unified_tool_registry,
)
from monika.infrastructure.llm.context_compaction import (
    CODING_RESEARCH_COMPACTION_SYSTEM_PROMPT,
    ContextCompactionEngine,
)
from monika.infrastructure.llm.context_compressor import (
    ContextCompressorRuntime,
    compress_context,
    get_context_compressor,
)


class _ScriptedSubagentClient:
    """Real tool-agent client stub supporting UnifiedAgentLoop end-to-end."""

    def __init__(self, responses: List[Dict[str, Any]], provider: str = "openai", model: str = "gpt-5-mini") -> None:
        self._responses = list(responses)
        self.calls: List[Dict[str, Any]] = []
        self.provider = provider
        self.model = model
        self.provider_name = provider
        self.model_name = model

    async def run_tool_agent(
        self,
        messages: list,
        tools: list,
        system_prompt: Any,
        tool_choice: Optional[Any] = None,
    ) -> Dict[str, Any]:
        self.calls.append(
            {
                "messages": list(messages),
                "tools": list(tools),
                "system_prompt": system_prompt,
                "tool_choice": tool_choice,
            }
        )
        if not self._responses:
            return {
                "content": "Completed subtask verification.",
                "tool_calls": [],
                "usage": {"input_tokens": 12, "output_tokens": 8},
            }
        return self._responses.pop(0)


class _RecordingExecutor:
    """Async tool executor capturing invoked tool names and arguments."""

    def __init__(self, outputs: Optional[Dict[str, Any]] = None) -> None:
        self.outputs = dict(outputs or {})
        self.executed: List[tuple[str, Dict[str, Any]]] = []

    async def execute(self, tool_name: str, arguments: Dict[str, Any], session: Any = None) -> Dict[str, Any]:
        self.executed.append((tool_name, dict(arguments)))
        return self.outputs.get(tool_name, {"status": "ok", "tool": tool_name})


# ---------------------------------------------------------------------------
# P4.1: Unified Tool Registry Consolidation & Alias Hygiene
# ---------------------------------------------------------------------------


def test_p4_1_toolsets_have_zero_missing_tools_and_canonical_skills(caplog: pytest.LogCaptureFixture) -> None:
    """All TOOLSETS members resolve to registered tools without mutual recursion."""
    with caplog.at_level(logging.WARNING):
        names = unified_tool_registry.list_tool_names(only_available=False)
        entries = unified_tool_registry.list_entries(only_available=False)
        tools = unified_tool_registry.list_tools(only_available=False)

    assert len(names) >= 200
    assert len(names) == len(entries) == len(tools)
    assert "RecursionError" not in caplog.text

    for ts_name, ts_members in TOOLSETS.items():
        missing = [t for t in ts_members if unified_tool_registry.get_tool(t) is None]
        assert missing == [], f"Phantom tools in TOOLSET[{ts_name}]: {missing}"

    assert "skills_list" in TOOLSETS["RESEARCH"]
    assert "skill_view" in TOOLSETS["RESEARCH"]
    assert "search_academic" in TOOLSETS["RESEARCH"]
    assert "skills_list_tool" not in TOOLSETS["RESEARCH"]
    assert "skill_view_tool" not in TOOLSETS["RESEARCH"]

    assert unified_tool_registry.resolve_name("skills_list_tool") == "skills_list"
    assert unified_tool_registry.resolve_name("skill_view_tool") == "skill_view"
    assert unified_tool_registry.resolve_name("execute_analysis_code") == "execute_code"
    assert unified_tool_registry.resolve_name("todo_write") == "manage_todo"
    assert default_tool_registry.resolve_name("available_skills") == "skills_list"


def test_p4_1_progressive_bridge_and_isolated_registry_registration() -> None:
    """Progressive registry bridges onto unified tools and supports custom aliases cleanly."""
    assert default_registry.get_tool("skills_list") is not None
    assert default_registry.get_tool("apply_file_patch") is not None
    prog_hits = [r["name"] for r in default_registry.search_tools("skills_list", limit=10)]
    assert "skills_list" in prog_hits

    local_reg = UnifiedToolRegistry(load_builtins_on_demand=False)

    def _echo_handler(value: str = "") -> str:
        return value

    local_reg.register_tool(
        name="custom_probe",
        category="SYSTEM",
        handler=_echo_handler,
        aliases=["probe_alias"],
        parallel_safe=True,
    )
    assert local_reg.resolve_name("probe_alias") == "custom_probe"
    resolved_entry = local_reg.get_tool("probe_alias")
    assert resolved_entry is not None
    assert resolved_entry.name == "custom_probe"
    assert resolved_entry.parallel_safe is True


@pytest.mark.asyncio
async def test_p4_1_tool_search_indexes_full_union_and_resolves_aliases() -> None:
    """tool_search indexes the full bridged catalog and describe_tool resolves compatibility aliases."""
    engine = get_tool_search_engine()
    assert len(engine._tools) >= 200

    search_out = json.loads(await handle_tool_search(ToolSearchInput(query="get_market_quote", limit=5)))
    assert any(item["name"] == "get_market_quote" for item in search_out)

    desc_out = json.loads(await handle_describe_tool(DescribeToolInput(tool_name="skills_list_tool")))
    assert desc_out["name"] == "skills_list"


# ---------------------------------------------------------------------------
# P4.2: Dual-Profile Context Compression & Compressor Consolidation
# ---------------------------------------------------------------------------


def _build_coding_research_messages(pad_chars: int = 2500) -> List[Dict[str, Any]]:
    filler = "x" * pad_chars
    return [
        {"role": "system", "content": "You are Monika's coding and research assistant."},
        {
            "role": "user",
            "content": "Fix failing test in src/monika/core/foo.py and verify https://docs.python.org/3/library/asyncio.html",
        },
        {
            "role": "assistant",
            "content": "<plan-mode>Step 1: inspect src/monika/core/foo.py</plan-mode>\n[in_progress] Patch foo.py",
            "tool_calls": [
                {
                    "id": "call_r1",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": '{"path": "src/monika/core/foo.py"}'},
                },
                {
                    "id": "call_w1",
                    "type": "function",
                    "function": {"name": "patch", "arguments": '{"path": "src/monika/core/bar.py"}'},
                },
                {
                    "id": "call_t1",
                    "type": "function",
                    "function": {"name": "terminal", "arguments": '{"command": "pytest tests/unit/test_foo.py -q"}'},
                },
            ],
        },
        {
            "role": "tool",
            "tool_call_id": "call_r1",
            "content": f"Read file src/monika/core/foo.py successfully. {filler}",
        },
        {
            "role": "tool",
            "tool_call_id": "call_w1",
            "content": "Patched src/monika/core/bar.py cleanly.",
        },
        {
            "role": "tool",
            "tool_call_id": "call_t1",
            "content": (
                "FAILED tests/unit/test_foo.py::test_edge_case - AssertionError: expected 42\n"
                "src/monika/core/bar.py:12: F401 unused import\n"
                "Command exited with code 1.\n"
                "Reference: doi:10.1000/j.quant.2025.001 arXiv:2501.01234 "
                "https://arxiv.org/abs/2501.01234\n"
                "Finding: Root cause is missing null check.\n"
                f"Next step: Re-run pytest after fixing edge case. {filler}"
            ),
        },
        {"role": "assistant", "content": "Reviewing next verification step."},
        {"role": "user", "content": "Proceed with fix."},
        {"role": "assistant", "content": "Ready to verify fix."},
    ]


def test_p4_2_profile_normalization_and_inference() -> None:
    """Compression profiles distinguish trading from coding/research/auto trajectories."""
    assert normalize_compression_profile("trading") == "trading"
    assert normalize_compression_profile("coding") == "general_coding_research"
    assert normalize_compression_profile("research") == "general_coding_research"
    assert normalize_compression_profile("general_coding_research") == "general_coding_research"
    coding_msgs = _build_coding_research_messages(pad_chars=50)
    assert normalize_compression_profile("auto", messages=coding_msgs) == "general_coding_research"
    assert len(GENERAL_CODING_RESEARCH_SECTIONS) == 8
    assert len(TRADING_SUMMARY_SECTIONS) == 8


@pytest.mark.asyncio
async def test_p4_2_context_compressor_general_coding_research_preserves_anchors() -> None:
    """General coding/research compression retains files, exit codes, failures, URLs/DOIs, and plan state."""
    msgs = _build_coding_research_messages(pad_chars=3000)
    compressor = ContextCompressor(settings={}, domain_profile="general_coding_research")

    compressed = await compressor.compress(msgs, max_context_chars=1500, tail_turns=1)
    assert len(compressed) < len(msgs)
    joined = "\n".join(str(m.get("content", "")) for m in compressed)
    assert "src/monika/core/foo.py" in joined
    assert "src/monika/core/bar.py" in joined
    assert "exit_code=1" in joined
    assert "FAILED tests/unit/test_foo.py::test_edge_case" in joined
    assert "https://arxiv.org/abs/2501.01234" in joined
    assert "doi:10.1000/j.quant.2025.001" in joined
    assert "arXiv:2501.01234" in joined
    assert "<read-files>" in joined
    assert "<modified-files>" in joined

    recovered, stage = await compressor.recover_from_overflow_4stage(msgs, max_context_chars=1800)
    assert stage >= 1
    assert ContextCompressor.is_balanced_tool_boundary(recovered, len(recovered)) is True


@pytest.mark.asyncio
async def test_p4_2_trading_profile_and_consolidated_wrappers_preserve_contract() -> None:
    """Trading profile, facade runtime, ThreePart, Trajectory, and CompactionEngine stay aligned."""
    trading_msgs = [
        {"role": "system", "content": "Trading analyst system prompt."},
        {"role": "user", "content": "Analyze EURUSD M15."},
        {
            "role": "assistant",
            "content": "EURUSD price: 1.0850 DXY: 104.2 ATR_14: 0.0045 Stop Loss: 1.0810 Take Profit: 1.0930 bias: bullish "
            + ("data " * 600),
        },
        {"role": "user", "content": "Continue."},
        {"role": "assistant", "content": "Checking confluence."},
        {"role": "user", "content": "Finalize."},
        {"role": "assistant", "content": "Ready."},
    ]
    ContextCompressorRuntime.reset()
    facade = get_context_compressor(domain_profile="trading")
    assert facade.domain_profile == "trading"
    out_trading = await compress_context(trading_msgs, max_context_chars=900, tail_turns=1, domain_profile="trading")
    trading_text = "\n".join(str(m.get("content", "")) for m in out_trading)
    assert "<established_levels>" in trading_text or "1.0850" in trading_text

    # ThreePart + Trajectory + CompactionEngine coding/research alignment
    coding_msgs = _build_coding_research_messages(pad_chars=300)
    three = ThreePartContextCompressor(
        protect_first_n=1, protect_last_n=1, max_tool_output_chars=120, domain_profile="coding"
    )
    tp_out = three.compact(coding_msgs, force=True, domain_profile="coding")
    tp_text = "\n".join(str(m.get("content", "")) for m in tp_out)
    assert "src/monika/core/foo.py" in tp_text

    traj = InvariantTrajectoryCompressor(domain_profile="research")
    tr_out = traj.compress(
        coding_msgs + [{"role": "user", "content": "<mechanical-invariants>RiskGate=STRICT</mechanical-invariants>"}],
        mode="semantic",
        summarizer_fn=lambda _: "Summarized session.",
        force=True,
    )
    tr_text = "\n".join(str(m.get("content", "")) for m in tr_out)
    assert "RiskGate=STRICT" in tr_text
    assert "arXiv:2501.01234" in tr_text

    engine = ContextCompactionEngine(settings={}, domain_profile="coding")
    emerg = engine.emergency_compact(coding_msgs, target_reduction=0.6)
    emerg_text = "\n".join(str(m.get("content", "")) for m in emerg)
    assert "<compacted-summary>" in emerg_text
    assert "src/monika/core/bar.py" in emerg_text
    assert "task_goal_and_plan" in CODING_RESEARCH_COMPACTION_SYSTEM_PROMPT


# ---------------------------------------------------------------------------
# P4.3: Subagent Lifecycle Unification (UnifiedAgentLoop + SubagentCoordinator)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_p4_3_subagent_worker_uses_unified_loop_blocks_broker_writes_and_tracks_wal(tmp_path: Path) -> None:
    """SubagentWorker runs through UnifiedAgentLoop + coordinator WAL and blocks broker-write tools."""
    db_path = tmp_path / "subagent_p4.db"
    coordinator = SubagentCoordinator(max_concurrent_llm_calls=2, max_depth=3, db_path=db_path)

    # LLM tries to invoke both a safe read tool and a forbidden broker write tool
    scripted = _ScriptedSubagentClient(
        [
            {
                "content": "",
                "tool_calls": [
                    {"id": "tc_1", "name": "propose_action", "arguments": {"symbol": "EURUSD", "action": "BUY"}},
                    {"id": "tc_2", "name": "read_file", "arguments": {"path": "README.md"}},
                ],
                "usage": {"input_tokens": 50, "output_tokens": 20},
            },
            {
                "content": "Completed code read safely; broker mutation was blocked.",
                "tool_calls": [],
                "usage": {"input_tokens": 60, "output_tokens": 25},
            },
        ]
    )
    executor = _RecordingExecutor(outputs={"read_file": {"content": "README content"}})

    spec = SubagentSpec(
        worker_id="sub_p4_unified_1",
        role="code_auditor",
        system_prompt="Audit README.md cleanly.",
        query="Inspect README.md and return findings.",
        tools=[
            {
                "name": "read_file",
                "description": "Read a file",
                "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
            },
            {
                "name": "propose_action",
                "description": "Submit order proposal",
                "parameters": {"type": "object", "properties": {}},
            },
        ],
        task_role="coding",
        tool_executor=executor,
        coordinator=coordinator,
        parent_session_id="parent_sess_p4",
        allow_broker_write=False,
    )

    res = await SubagentWorker(spec=spec, client=scripted).run()
    assert res.success is True
    assert "Completed code read safely" in res.content

    # Schema filtering stripped propose_action before client ever saw it, AND runtime fortress blocks it too
    sent_tool_names = [
        (t.get("function", {}).get("name") if isinstance(t.get("function"), dict) else t.get("name"))
        for t in scripted.calls[0]["tools"]
    ]
    assert "read_file" in sent_tool_names
    assert "propose_action" not in sent_tool_names

    # Compiled 4-block prompt used inside UnifiedAgentLoop
    sys_sent = str(scripted.calls[0]["system_prompt"])
    assert "SYSTEM CONSTITUTION" in sys_sent or "ROLE DIRECTIVE" in sys_sent

    executed_names = [name for name, _ in executor.executed]
    assert "propose_action" not in executed_names
    assert "read_file" in executed_names

    row = coordinator.get_run("sub_p4_unified_1")
    assert row is not None
    assert row["status"] == "completed"
    assert row["parent_session_id"] == "parent_sess_p4"


@pytest.mark.asyncio
async def test_p4_3_nested_subagents_no_deadlock_under_single_slot_and_depth_limit(tmp_path: Path) -> None:
    """Parent -> child -> grandchild completes under max_concurrent_llm_calls=1 and depth>=3 fails closed."""
    coordinator = SubagentCoordinator(max_concurrent_llm_calls=1, max_depth=3, db_path=tmp_path / "nested.db")
    pool = DynamicSubagentPool(max_concurrency=1, max_spawn_depth=3, coordinator=coordinator)
    runner = IsolatedSubagentRunner(settings={}, coordinator=coordinator)

    async def _run_nested() -> str:
        async with coordinator.llm_slot():
            # Depth 0 -> pool depth 1 (waiting inside parent llm_slot)
            spec1 = SubagentSpec(
                worker_id="nested_d1",
                role="research",
                system_prompt="Research step 1",
                query="Step 1",
                spawn_depth=0,
                coordinator=coordinator,
            )
            r1 = await pool.spawn_worker(spec1, client=_ScriptedSubagentClient([]))
            assert r1.success is True

            # Depth 1 -> runner depth 2 -> reject at depth 3 inside grandchild
            tok1 = _subagent_depth.set(1)
            try:
                iso_ok = await runner.run_isolated(
                    role_name="coding",
                    llm_client=_ScriptedSubagentClient([]),
                    system_prompt="Step 2",
                    messages=[{"role": "user", "content": "Inspect code"}],
                    tools=[],
                    timeout=5,
                )
                assert iso_ok["success"] is True

                tok2 = _subagent_depth.set(3)
                try:
                    iso_blocked = await runner.run_isolated(
                        role_name="coding",
                        llm_client=_ScriptedSubagentClient([]),
                        system_prompt="Step 4",
                        messages=[{"role": "user", "content": "Should block"}],
                        tools=[],
                        timeout=5,
                    )
                    assert iso_blocked["success"] is False
                    assert "depth" in iso_blocked["error"].lower()
                finally:
                    _subagent_depth.reset(tok2)
            finally:
                _subagent_depth.reset(tok1)
            return "no_deadlock"

    outcome = await asyncio.wait_for(_run_nested(), timeout=5.0)
    assert outcome == "no_deadlock"


@pytest.mark.asyncio
async def test_p4_3_legacy_mock_deprecation_and_delegate_tool_guards(tmp_path: Path) -> None:
    """Clients lacking UnifiedAgentLoop interfaces fail closed while delegate_task enforces depth & safety."""

    class _IncompatibleClient:
        pass

    coordinator = SubagentCoordinator(max_concurrent_llm_calls=2, max_depth=3, db_path=tmp_path / "legacy.db")
    spec = SubagentSpec(
        worker_id="legacy_mock_1",
        role="risk",
        system_prompt="Audit",
        query="Check risk",
        timeout_seconds=5.0,
        coordinator=coordinator,
    )
    res = await SubagentWorker(spec=spec, client=_IncompatibleClient()).run()

    assert res.success is False
    assert "UnifiedAgentLoop" in (res.error or "")
    row = coordinator.get_run("legacy_mock_1")
    assert row is not None and row["status"] == "failed"

    # Delegate tool role profile + broker-write fail-closed check
    task_role, domain, toolset = _resolve_delegate_role_profile("code_auditor")
    assert (task_role, domain, toolset) == ("code_reviewer", "coding", "DEVELOPER")
    dev_role, dev_domain, dev_toolset = _resolve_delegate_role_profile("python_developer")
    assert (dev_role, dev_domain, dev_toolset) == ("coding_agent", "coding", "DEVELOPER")
    quant_role, quant_domain, quant_toolset = _resolve_delegate_role_profile("quant_researcher")
    assert (quant_role, quant_domain, quant_toolset) == ("deep_research", "research", "RESEARCH")
    safe_exec = _RegistrySubagentToolExecutor()
    blocked_msg = await safe_exec.execute("propose_action", {"symbol": "EURUSD"})
    assert "BLOCKED" in blocked_msg

    # Delegate depth cap fail-closed check
    tok = _subagent_depth.set(3)
    try:
        denied = await handle_delegate_task(
            DelegateTaskInput(task="Nested task", role="code_auditor", isolated_worktree=False)
        )
        assert "Maximum subagent delegation depth" in denied
    finally:
        _subagent_depth.reset(tok)
