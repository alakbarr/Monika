"""Phase 2 verification suite: Durable Tree-DAG SessionSurface, Unified Auto-Spill, SSoT Compaction & Telemetry."""

from __future__ import annotations

from collections import deque
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from monika.application.agent.chat_compaction import ChatMicroCompactor
from monika.application.agent.harness import _compaction_state_restoration as csr_mod
from monika.application.agent.harness.context_budget_manager import ContextBudgetManager
from monika.application.agent.harness.context_compressor import ContextCompressor
from monika.application.agent.harness.fs_observation_policy import ObservedStateGate
from monika.application.agent.harness.general_tool_pruner import GeneralToolPruner
from monika.application.agent.harness.session_surface import SessionSurface, _resolve_session_jsonl_path
from monika.application.agent.harness.stream_relay import StreamRelay
from monika.application.agent.harness.tool_outcome_processor import ToolOutcomeProcessor
from monika.application.agent.harness.tool_scheduler import ToolCallOutcome
from monika.domain.ports.sandbox_storage_port import SpillArtifactRecord
from monika.infrastructure.adapters.agent_runtime_ops_adapter import InfrastructureAgentRuntimeOpsAdapter
from monika.infrastructure.llm.cache_miss_detector import global_cache_miss_detector
from monika.infrastructure.llm.compaction.engine import ContextCompactionEngine
from monika.infrastructure.llm.tool_condenser import ToolObservationCondenser
from monika.infrastructure.providers.openai_provider import OpenAIProvider


@pytest.mark.asyncio
async def test_session_surface_tree_dag_crash_wal_and_flush_nonfatal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    surf = SessionSurface(session_id="tree-wal-1", persist_dir=tmp_path)
    e_sys = surf.append_event("system/message", {"role": "system", "content": "SYS"})
    e_u1 = surf.append_event("user/message", {"role": "user", "content": "main q1"})
    e_a1 = surf.append_event("assistant/message", {"role": "assistant", "content": "main a1"})
    assert e_a1.parent_seq == e_u1.seq
    assert e_a1.branch_id == "main"

    # Fork from e_u1 into alt_a and append branch-specific message
    assert surf.fork_branch(e_u1.seq, "alt_a") == "alt_a"
    e_alt = surf.append_event("assistant/message", {"role": "assistant", "content": "alt branch answer"})
    assert e_alt.branch_id == "alt_a"
    assert [m["content"] for m in surf.derive_messages(include_system=False)] == ["main q1", "alt branch answer"]

    # Switch back to main and verify main branch isolation + branches property
    main_nodes = surf.switch_branch("main")
    assert main_nodes == [e_sys.seq, e_u1.seq, e_a1.seq]
    assert [m["content"] for m in surf.derive_messages(include_system=False)] == ["main q1", "main a1"]
    assert set(surf.branches.keys()) == {"main", "alt_a"}

    # Fork from a seq on another branch via parent_seq ancestry walk
    surf.fork_branch(e_alt.seq, "alt_b")
    assert [m["content"] for m in surf.derive_messages(include_system=False)] == ["main q1", "alt branch answer"]
    surf.switch_branch("main")

    # Guard errors
    with pytest.raises(ValueError, match="non-empty"):
        surf.fork_branch(e_u1.seq, "  ")
    with pytest.raises(ValueError, match="already exists"):
        surf.fork_branch(e_u1.seq, "alt_a")
    with pytest.raises(ValueError, match="unknown seq"):
        surf.fork_branch(9999, "bad_seq")
    with pytest.raises(ValueError, match="Unknown branch"):
        surf.switch_branch("missing_branch")

    # Flush WAL to disk, inject truncated corrupt crash tail, and recover cleanly
    pairs = await surf.flush_to_disk(index_in_db=False)
    assert len(pairs) > 0
    wal_path = _resolve_session_jsonl_path("tree-wal-1", persist_dir=tmp_path)
    with open(wal_path, "ab") as fh:
        fh.write(b'{"seq": 999, "truncated_crash_tail": ')

    recovered = SessionSurface.load_or_create("tree-wal-1", persist_dir=tmp_path)
    assert recovered.last_corrupt_tail_count == 1
    assert recovered.active_branch == "main"
    assert set(recovered.branches.keys()) == {"main", "alt_a", "alt_b"}
    assert [m["content"] for m in recovered.derive_messages(include_system=False)] == ["main q1", "main a1"]
    assert [
        m["content"] for m in (recovered.switch_branch("alt_a") and recovered.derive_messages(include_system=False))
    ] == [
        "main q1",
        "alt branch answer",
    ]

    # Empty WAL load_or_create + flush_nonfatal resilience
    fresh = SessionSurface.load_or_create("brand-new", persist_dir=tmp_path)
    assert fresh.nodes == []
    await fresh.flush_nonfatal()
    fresh.append_event("user/message", {"role": "user", "content": "x"})
    monkeypatch.setattr(fresh, "flush_to_disk", AsyncMock(side_effect=RuntimeError("disk err")))
    await fresh.flush_nonfatal()


@pytest.mark.asyncio
async def test_unified_auto_spill_covers_medium_outputs_str_and_safety_net(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("monika.core.paths.get_data_dir", lambda: tmp_path)
    monkeypatch.setattr("monika.infrastructure.llm.compaction.spill.get_data_dir", lambda: tmp_path)

    # 1. ToolCondenser with session=None MUST persist medium 5K-24K payloads (previously dropped!)
    condenser = ToolObservationCondenser(settings={"context_compaction": {"tool_condense_threshold_tokens": 1000}})
    medium_payload = "\n".join(f"line {i}: important diagnostic output payload value={i * 2}" for i in range(180))
    assert 5000 < len(medium_payload) < 24000
    condensed = await condenser.condense_observation(
        tool_name="terminal",
        tool_output=medium_payload,
        session=None,
    )
    assert "spill" in condensed or "spilled to disk" in condensed
    spill_files = list((tmp_path / "spill").glob("terminal_*.json"))
    assert len(spill_files) == 1
    assert "important diagnostic output payload" in spill_files[0].read_text(encoding="utf-8")

    # Non-JSON plain text disk receipt parser fallback branch in ToolCondenser
    plain_spill = await condenser.condense_observation(
        tool_name="web_search",
        tool_output="Plain unformatted log entry " * 300,
        session=None,
    )
    assert "preserved at" in plain_spill or "spilled to disk" in plain_spill

    # 2. _executor_dispatch invokes condenser even when raw result is a `str` (real read_file tool on tmp file)
    from monika.application.analysis.tools.executor import ToolExecutor

    big_log = tmp_path / "sample.log"
    big_log.write_text("\n".join(f"line {i}: long diagnostic payload text" for i in range(400)), encoding="utf-8")
    fake_sub_rt = SimpleNamespace(condense_tool_observation=AsyncMock(return_value="condensed str receipt -> disk_ref"))
    monkeypatch.setattr(
        "monika.core.container.resolve_port",
        lambda name, _proto: (
            fake_sub_rt if name == "tool_submission_runtime_port" else (_ for _ in ()).throw(KeyError(name))
        ),
    )
    te = ToolExecutor(None, settings={})
    out_str = await te.execute("read_file", {"path": str(big_log), "offset": 1, "limit": 500})
    fake_sub_rt.condense_tool_observation.assert_awaited_once()
    assert out_str == "condensed str receipt -> disk_ref"

    # 3. ToolOutcomeProcessor safety-net auto-spill BEFORE GeneralToolPruner destroys 30KB subagent output
    surface = SessionSurface(session_id="sub-spill-1", persist_dir=tmp_path)
    harness = SimpleNamespace(
        stall_guard=SimpleNamespace(record_call=lambda *_a, **_kw: None),
        general_tool_pruner=GeneralToolPruner(),
        llm_client=None,
        guard_context={},
        _active_surface=surface,
    )
    port_calls: list[str] = []
    fake_port = SimpleNamespace(
        save_spill_text=lambda sid, tname, content: (
            port_calls.append(tname)
            or SpillArtifactRecord(
                artifact_id="sp1",
                path=str(tmp_path / "canonical_spill.txt"),
                preview=content[:80],
                byte_size=len(content),
            )
        )
    )
    monkeypatch.setattr(
        "monika.core.container.resolve_port",
        lambda name, _proto: fake_port if name == "sandbox_storage_port" else (_ for _ in ()).throw(KeyError(name)),
    )
    active_tools: list[dict] = []
    active_names: set[str] = set()
    outcome_big = ToolCallOutcome(
        call_id="call_big",
        name="terminal",
        content=("Detailed stacktrace frame end_marker_xyz\n" * 900),
        is_error=False,
    )
    ToolOutcomeProcessor.process_and_append_tool_outcomes(
        harness,
        outcomes=[outcome_big],
        active_surface=surface,
        active_tools=active_tools,
        active_tool_name_set=active_names,
        dynamic_tool_schemas={},
        dynamic_promoted_lru=deque(),
        called_tools=set(),
        unpersisted_validation_failures=set(),
        mandatory_tool=None,
        turns=1,
        call_args_by_id={"call_big": {}},
        max_tool_result_chars=600,
        tool_calls_made=0,
        escalation_steps=0,
    )
    assert port_calls == ["terminal"]
    appended_msg = surface.derive_messages(include_system=False)[-1]["content"]
    assert "canonical_spill.txt" in appended_msg

    # Unregistered port falls back cleanly to local get_data_dir() / tool_spill in save_spill_safety_net
    monkeypatch.setattr(
        "monika.core.container.resolve_port",
        lambda *_a: (_ for _ in ()).throw(RuntimeError("no container")),
    )
    fb_path = csr_mod.save_spill_safety_net("s1", "bash", "secret api_key=sk-1234567890abcdef1234567890abcdef " * 20)
    assert Path(fb_path).exists()
    assert "sk-1234567890" not in Path(fb_path).read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_60_turn_compaction_tools_disabled_restoration_and_telemetry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "AGENTS.md").write_text("# Workspace rules", encoding="utf-8")
    surface = SessionSurface(session_id="sim-60-turns", persist_dir=tmp_path)
    surface.append_event("system/message", {"role": "system", "content": "SYS PROMPT"})

    seen_tools_in_summary: list[object] = []
    compacted_calls: list[int] = []

    class _ActiveClient:
        model = "gpt-5"

        async def run_tool_agent(self, messages, tools, system_prompt, **_kw):
            seen_tools_in_summary.append(tools)
            compacted_calls.append(len(messages))
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(content="<compacted-summary>Progress preserved</compacted-summary>")
                    )
                ]
            )

    class _TodoFake:
        items = [{"status": "in_progress", "content": "Implement Phase 2 telemetry"}]

    fs_gate = ObservedStateGate()
    demo_file = tmp_path / "watched.py"
    demo_file.write_text("x = 1", encoding="utf-8")
    fs_gate.record_read(str(demo_file), session_id="sim-60-turns")

    engine = ContextCompactionEngine(settings={}, domain_profile="coding")
    ops_adapter = InfrastructureAgentRuntimeOpsAdapter()
    monkeypatch.setattr(
        "monika.core.container.resolve_port",
        lambda name, _proto: ops_adapter if name == "agent_runtime_ops_port" else (_ for _ in ()).throw(KeyError(name)),
    )

    client = _ActiveClient()
    harness = SimpleNamespace(
        compactor=engine,
        model_context_window=128000,
        llm_client=client,
        settings={},
        domain_profile="coding",
        todo_state=_TodoFake(),
        fs_observation_gate=fs_gate,
        guard_context={
            "is_plan_mode": True,
            "workspace_cwd": str(tmp_path),
            "mission_contract": ["C1: durable WAL"],
            "session_id": "sim-60-turns",
        },
        _active_surface=surface,
        _next_turn_tool_choice=None,
        _active_max_tokens=None,
        _active_temperature=None,
        _active_response_schema=None,
        _active_on_text_delta=None,
        _get_real_client_method=lambda obj, name: getattr(obj, name, None),
    )
    ctx = SimpleNamespace(active_surface=surface, active_tools=[{"name": "read_file", "description": "Read"}])

    peak_tokens = 0
    for turn in range(60):
        surface.append_event("user/message", {"role": "user", "content": f"Turn {turn}: implement step"})
        surface.append_event(
            "assistant/message",
            {
                "role": "assistant",
                "content": "Working " + ("A" * 1800),
                "tool_calls": [
                    {
                        "id": f"tc_{turn}",
                        "type": "function",
                        "function": {"name": "terminal", "arguments": '{"command": "pytest"}'},
                    }
                ],
            },
        )
        surface.append_event(
            "tool/result",
            {"role": "tool", "tool_call_id": f"tc_{turn}", "content": "Result payload " + ("B" * 2400)},
        )
        msgs = await ContextBudgetManager.maybe_proactively_compact_surface(harness, ctx, system_prompt="SYS")
        peak_tokens = max(peak_tokens, engine.calculate_history_tokens(msgs))

    assert compacted_calls, "60-turn simulation must trigger SSoT compaction cleanly"
    assert all(t == [] for t in seen_tools_in_summary), "Summarization must strictly enforce tools=[]"
    assert peak_tokens < 32000, f"Peak tokens leaked to {peak_tokens}"
    derived = surface.derive_messages(include_system=False)
    restoration_text = "\n".join(str(m.get("content", "")) for m in derived)
    assert "<post_compaction_state_restoration>" in restoration_text
    assert "Implement Phase 2 telemetry" in restoration_text
    assert "watched.py" in restoration_text
    assert "AGENTS.md" in restoration_text

    # KV-cache telemetry: StreamRelay forwards prefix_hash & note_cache_compaction resets CacheMissDetector
    global_cache_miss_detector.note_compaction("reset-probe")
    captured_step_kwargs: list[dict] = []

    class _ProbeClient:
        async def run_tool_agent(self, messages, tools, system_prompt, **kwargs):
            captured_step_kwargs.append(kwargs)
            return SimpleNamespace(content="ok")

    probe_h = SimpleNamespace(
        llm_client=_ProbeClient(),
        _active_surface=surface,
        _next_turn_tool_choice="auto",
        _active_max_tokens=100,
        _active_temperature=0.0,
        _active_response_schema=None,
        _active_on_text_delta=None,
        _prefer_native_stream=False,
        _get_real_client_method=lambda obj, name: getattr(obj, name, None),
    )
    await StreamRelay.invoke_llm_step(probe_h, [{"role": "user", "content": "hi"}], [], "sys")
    assert captured_step_kwargs and captured_step_kwargs[0]["prefix_hash"] == surface.prefix_hash

    # StreamRelay.save_token_usage forwards prefix_hash only when accepted by target signature
    saved_with_kw: list[dict] = []

    async def _save_with_kw(**kw):
        saved_with_kw.append(kw)

    probe_h.task_role = "stage1_fundamental"
    probe_h.llm_client = SimpleNamespace(model="gpt-4o", _save_token_usage=_save_with_kw)
    await StreamRelay.save_token_usage(
        harness=probe_h,
        session=None,
        stage_name="stage1_fundamental",
        total_input_tokens=10,
        total_output_tokens=5,
        total_thinking_tokens=0,
        total_cached_tokens=0,
    )
    assert saved_with_kw and saved_with_kw[0].get("prefix_hash") == surface.prefix_hash

    saved_strict: list[tuple] = []

    async def _save_strict(
        model_name,
        task_name,
        input_tokens,
        output_tokens,
        session,
        task_role,
        cached_tokens,
        thinking_tokens,
        from_agent_harness,
    ):
        saved_strict.append((model_name, task_name, input_tokens, output_tokens, from_agent_harness))

    probe_h.llm_client = SimpleNamespace(model="gpt-4o", _save_token_usage=_save_strict)
    await StreamRelay.save_token_usage(
        harness=probe_h,
        session=None,
        stage_name="stage1_fundamental",
        total_input_tokens=10,
        total_output_tokens=5,
        total_thinking_tokens=0,
        total_cached_tokens=0,
    )
    assert saved_strict and saved_strict[0][0] == "gpt-4o"

    # Uninspectable callable falls back without prefix_hash safely
    probe_h.llm_client = SimpleNamespace(model="gpt-4o", _save_token_usage=AsyncMock())
    with patch("monika.application.agent.harness.stream_relay.inspect.signature", side_effect=ValueError("no sig")):
        await StreamRelay.save_token_usage(
            harness=probe_h,
            session=None,
            stage_name="stage1_fundamental",
            total_input_tokens=10,
            total_output_tokens=5,
            total_thinking_tokens=0,
            total_cached_tokens=0,
        )
    assert probe_h.llm_client._save_token_usage.called
    assert "prefix_hash" not in probe_h.llm_client._save_token_usage.call_args.kwargs

    # Summary LLM failure falls back deterministically to emergency_compact when above trigger_tokens
    bad_engine = ContextCompactionEngine(settings={}, domain_profile="coding")
    huge_hist = [{"role": "system", "content": "sys"}] + [
        {"role": "user" if i % 2 == 0 else "assistant", "content": f"step {i} " + ("Z" * 1600)} for i in range(10)
    ]
    with patch.object(bad_engine, "compact_with_summary_model", AsyncMock(return_value=huge_hist)):
        fallback_res = await bad_engine.check_and_compact_async(huge_hist, context_window=2000)
    assert len(fallback_res) < len(huge_hist)

    # Legacy compactors expose SSoT check_and_compact_async delegation cleanly
    monkeypatch.setattr("monika.core.container.resolve_port", lambda *_a: ops_adapter)
    cc_out = await ContextCompressor(settings={}).check_and_compact_async(huge_hist, context_window=2000)
    assert len(cc_out) < len(huge_hist)
    chat_out = await ChatMicroCompactor().check_and_compact_async(huge_hist, context_window=2000)
    assert len(chat_out) < len(huge_hist)


@pytest.mark.asyncio
async def test_deepseek_v32_reasoning_content_hygiene_and_openai_prefix_hash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    oai = OpenAIProvider(model="deepseek-reasoner", api_key="test-key")
    oai.client = SimpleNamespace(base_url="https://api.deepseek.com")

    raw_msgs = [
        {"role": "user", "content": "Turn 1"},
        {"role": "assistant", "content": "Answer 1", "reasoning_content": "stale old turn thought"},
        {"role": "user", "content": "Turn 2"},
        {
            "role": "assistant",
            "content": "",
            "reasoning_content": "active tool step reasoning",
            "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "terminal", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "c1", "name": "terminal", "content": "ok"},
    ]
    norm = oai._normalize_messages(raw_msgs)
    assert "reasoning_content" not in norm[1], "Prior completed user turn reasoning_content must be pruned"
    assert norm[3]["reasoning_content"] == "active tool step reasoning", (
        "Active user turn reasoning_content must remain"
    )

    captured_call: list[dict] = []

    async def _fake_create(call_kwargs: dict):
        captured_call.append(dict(call_kwargs))
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="done", tool_calls=None))])

    monkeypatch.setattr(oai, "_create_chat_completion", _fake_create)
    monkeypatch.setattr(oai, "_attach_pseudo_tool_calls_if_needed", lambda resp, _tools: resp)
    await oai.run_tool_agent(
        messages=[{"role": "user", "content": "hi"}],
        tools=[],
        system_prompt="sys",
        prefix_hash="sha_test_1234",
    )
    assert captured_call and "prefix_hash" not in captured_call[0]

    # Empty choices & tool_calls present on OpenAI response skip banner scan cleanly
    async def _fake_empty_choices(_kw: dict):
        return SimpleNamespace(choices=[])

    monkeypatch.setattr(oai, "_create_chat_completion", _fake_empty_choices)
    res_empty = await oai.run_tool_agent(messages=[{"role": "user", "content": "hi"}], tools=[], system_prompt="sys")
    assert res_empty.choices == []

    async def _fake_tc_choices(_kw: dict):
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="x", tool_calls=[{"id": "1"}]))]
        )

    monkeypatch.setattr(oai, "_create_chat_completion", _fake_tc_choices)
    res_tc = await oai.run_tool_agent(messages=[{"role": "user", "content": "hi"}], tools=[], system_prompt="sys")
    assert res_tc.choices[0].message.tool_calls == [{"id": "1"}]

    # Empty model name native tool-calling fallback + upstream HTML banner guard raise
    empty_m = OpenAIProvider(model="", api_key="test-key")
    assert empty_m._supports_native_tool_calling() is True

    from monika.core.llm.upstream_banner_guard import UpstreamBannerError

    async def _fake_banner(_kw: dict):
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content="<html><title>502 Bad Gateway</title><body>502 Bad Gateway</body></html>",
                        tool_calls=None,
                    )
                )
            ]
        )

    monkeypatch.setattr(oai, "_create_chat_completion", _fake_banner)
    with pytest.raises(UpstreamBannerError):
        await oai.run_tool_agent(messages=[{"role": "user", "content": "hi"}], tools=[], system_prompt="sys")


@pytest.mark.asyncio
async def test_compaction_state_restoration_and_wal_edge_branches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("monika.core.paths.get_data_dir", lambda: tmp_path)

    # save_spill_safety_net: port returns empty path -> fallback write + second dedup write -> mkdir error -> ""
    empty_port = SimpleNamespace(
        save_spill_text=lambda *_a: SpillArtifactRecord(artifact_id="e", path="", preview="", byte_size=0)
    )
    monkeypatch.setattr("monika.core.container.resolve_port", lambda *_a: empty_port)
    p1 = csr_mod.save_spill_safety_net("s1", "toolA", "payload dedup check")
    p2 = csr_mod.save_spill_safety_net("s1", "toolA", "payload dedup check")
    assert Path(p1).exists() and p1 == p2

    monkeypatch.setattr(Path, "mkdir", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("ro fs")))
    assert csr_mod.save_spill_safety_net("s1", "toolA", "cannot write") == ""
    monkeypatch.undo()

    # build_post_compaction_restoration_message branches
    class _TodoBlankAndRender:
        items = [{"status": "done", "content": "   "}]

    class _TodoRenderOnly:
        def render_summary(self) -> str:
            return "- [in_progress] custom rendered todo"

    class _TodoEmptyRender:
        def render_summary(self) -> str:
            return "   "

    h_blank = SimpleNamespace(
        todo_state=_TodoBlankAndRender(),
        fs_observation_gate=SimpleNamespace(_sessions={}),
    )
    empty_dir = tmp_path / "no_agents_md"
    empty_dir.mkdir()
    assert (
        csr_mod.build_post_compaction_restoration_message(
            h_blank, {"workspace_cwd": str(empty_dir), "is_plan_mode": False}
        )
        is None
    )

    h_render = SimpleNamespace(
        todo_state=_TodoRenderOnly(),
        fs_observation_gate=SimpleNamespace(_sessions={"s1": {}}),
    )
    msg_render = csr_mod.build_post_compaction_restoration_message(
        h_render, {"is_plan_mode": True, "workspace_cwd": str(empty_dir)}
    )
    assert msg_render is not None and "custom rendered todo" in msg_render["content"]
    assert "mission_contract" not in msg_render["content"]

    h_empty_r = SimpleNamespace(todo_state=_TodoEmptyRender(), fs_observation_gate=None)
    assert csr_mod.build_post_compaction_restoration_message(h_empty_r, {"workspace_cwd": str(empty_dir)}) is None
    h_no_render = SimpleNamespace(todo_state=SimpleNamespace(), fs_observation_gate=None)
    assert csr_mod.build_post_compaction_restoration_message(h_no_render, {"workspace_cwd": str(empty_dir)}) is None

    # proactively_compact_surface: compactor without active_client, broken inspect.signature, and port failure
    surf = SessionSurface(session_id="pc-edge", persist_dir=tmp_path)
    surf.append_event("user/message", {"role": "user", "content": "U " * 1500})
    surf.append_event("assistant/message", {"role": "assistant", "content": "A " * 1500})

    class _NoActiveClientCompactor:
        async def check_and_compact_async(
            self,
            messages: list,
            context_window: int = 128000,
            system_prompt: object = None,
            tools: object = None,
            settings: object = None,
            domain_profile: object = None,
        ) -> list:
            return [{"role": "user", "content": f"compacted {len(messages)}"}]

    monkeypatch.setattr(
        "monika.core.container.resolve_port",
        lambda *_a: (_ for _ in ()).throw(RuntimeError("telemetry port down")),
    )
    h_no_ac = SimpleNamespace(
        compactor=_NoActiveClientCompactor(),
        model_context_window=2000,
        llm_client=SimpleNamespace(model="gpt-5"),
        settings={},
        domain_profile="coding",
        guard_context={"workspace_cwd": str(empty_dir)},
    )
    ctx_no_ac = SimpleNamespace(active_surface=surf, active_tools=[])
    res_no_ac = await csr_mod.proactively_compact_surface(h_no_ac, ctx_no_ac, system_prompt="sys")
    assert res_no_ac and res_no_ac[0]["content"].startswith("compacted")

    # Signature raising TypeError in inspect.signature
    class _OpaqueCallable:
        __signature__ = 123

        async def __call__(self, messages: list, **_kw: object) -> list:
            return [{"role": "user", "content": "opaque compacted"}]

    surf.append_event("user/message", {"role": "user", "content": "U2 " * 2500})
    h_opaque = SimpleNamespace(
        compactor=SimpleNamespace(check_and_compact_async=_OpaqueCallable()),
        model_context_window=2000,
        llm_client=None,
        settings={},
        domain_profile="coding",
        guard_context={"workspace_cwd": str(empty_dir)},
    )
    res_opaque = await csr_mod.proactively_compact_surface(
        h_opaque, SimpleNamespace(active_surface=surf, active_tools=[])
    )
    assert res_opaque and res_opaque[0]["content"] == "opaque compacted"

    # WAL tolerant reader skipping blank lines
    wal = tmp_path / "blank_lines.events.jsonl"
    wal.write_text(
        '\n  \n{"seq": 0, "epoch": 1, "session_id": "b", "turn_id": "t", "step_id": "s", "kind": "user_delta", "surface_op": "append", "payload": {"event_type": "user/message", "message": {"role": "user", "content": "ok"}}}\n\n',
        encoding="utf-8",
    )
    from monika.application.agent.harness._session_surface_wal import load_valid_events_tolerant

    ev_list, bad_cnt = load_valid_events_tolerant(wal)
    assert bad_cnt == 0 and len(ev_list) == 1


def test_session_surface_tree_branch_ancestry_and_wal_edge_recovery(tmp_path: Path) -> None:
    # Ephemeral session_id == "" skips _record_branch_event cleanly
    ephem = SessionSurface(session_id="")
    e_ephem = ephem.append_event("user/message", {"role": "user", "content": "u"})
    ephem.fork_branch(e_ephem.seq, "b1")
    ephem.switch_branch("main")

    # Tree ancestry walk across non-SURFACE turn/start event + orphaned parent_seq gap
    tree = SessionSurface(session_id="ancestry-edge", persist_dir=tmp_path)
    e_u = tree.append_event("user/message", {"role": "user", "content": "root"}, surface_op="append")
    e_meta = tree.append_event("turn/start", metadata={"turn": 1}, parent_seq=e_u.seq)
    e_a = tree.append_event("assistant/message", {"role": "assistant", "content": "ans"}, parent_seq=999999)
    tree.fork_branch(e_u.seq, "other")
    # Now e_a (and e_meta) are NOT in self._nodes -> fork walks e_meta / broken parent_seq cleanly
    tree.fork_branch(e_meta.seq, "from_meta")
    tree.fork_branch(e_a.seq, "from_broken_parent")
    assert [m["content"] for m in tree.derive_messages(include_system=False)] == ["ans"]

    # load_or_create edge lines: invalid fork, unknown switch, cross-branch event switch, legacy missing surface_op, seq mismatch
    crafted = _resolve_session_jsonl_path("crafted-wal", persist_dir=tmp_path)
    lines = [
        {
            "seq": 0,
            "epoch": 1,
            "session_id": "crafted-wal",
            "turn_id": "t0",
            "step_id": "s0",
            "kind": "user_delta",
            "branch_id": "main",
            "payload": {"event_type": "user/message", "message": {"role": "user", "content": "u0"}},
        },
        {
            "seq": 1,
            "epoch": 1,
            "session_id": "crafted-wal",
            "turn_id": "branch_op",
            "step_id": "branch_op",
            "kind": "branch_meta",
            "branch_id": "bad_fork",
            "payload": {"action": "fork", "branch_id": "bad_fork", "from_seq": 999},
        },
        {
            "seq": 2,
            "epoch": 1,
            "session_id": "crafted-wal",
            "turn_id": "branch_op",
            "step_id": "branch_op",
            "kind": "branch_meta",
            "branch_id": "ghost",
            "payload": {"action": "switch", "branch_id": "ghost"},
        },
        {
            "seq": 3,
            "epoch": 1,
            "session_id": "crafted-wal",
            "turn_id": "branch_op",
            "step_id": "branch_op",
            "kind": "branch_meta",
            "branch_id": "side",
            "payload": {"action": "fork", "branch_id": "side", "from_seq": 0},
        },
        {
            "seq": 9,
            "epoch": 1,
            "session_id": "crafted-wal",
            "turn_id": "t1",
            "step_id": "s1",
            "kind": "assistant_msg",
            "branch_id": "main",
            "payload": {"event_type": "assistant/message", "message": {"role": "assistant", "content": "back on main"}},
        },
    ]
    crafted.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    loaded = SessionSurface.load_or_create("crafted-wal", persist_dir=tmp_path)
    assert loaded.active_branch == "main"
    assert [m["content"] for m in loaded.derive_messages(include_system=False)] == ["u0", "back on main"]

    # replace_non_system_messages edge branches: non-SURFACE event_type on empty nodes, and system-only nodes
    surf_r = SessionSurface(session_id="")
    surf_r.replace_non_system_messages([{"role": "user", "content": "x"}], event_type="turn/end")
    surf_r.replace_non_system_messages([{"role": "user", "content": "y"}], event_type="user/message")
    surf_sys_only = SessionSurface(session_id="")
    surf_sys_only.append_event("system/message", {"role": "system", "content": "SYS ONLY"})
    surf_sys_only.replace_non_system_messages([{"role": "user", "content": "ignored"}])
    assert len(surf_sys_only.nodes) == 1


@pytest.mark.asyncio
async def test_chat_compaction_evict_and_legacy_compactor_edge_branches() -> None:
    # ChatMicroCompactor with evict_older_turns=True + financial anchor lines
    comp = ChatMicroCompactor(max_history_tokens=160, evict_older_turns=True)
    msgs = [
        {"role": "user", "content": "Analyze EURUSD"},
        {
            "role": "assistant",
            "content": (
                "EURUSD buy setup near support 1.0850 with stop loss 1.0800 take profit 1.0950 RSI 58 bullish.\n"
                + ("Extra market analysis narrative block for token count threshold. " * 6)
            ),
        },
        {"role": "user", "content": "Check GBPUSD"},
        {"role": "assistant", "content": "Short reply"},
        {"role": "user", "content": "Continue"},
        {"role": "assistant", "content": "Latest tail message"},
    ]
    out = comp.compact_history(msgs)
    assert out[1].get("_compacted") is True
    assert "EURUSD" in out[1]["content"] or "1.0850" in out[1]["content"]

    # ContextCompressor Stage 4 overflow recovery: no plain user msg + halving break guard
    cc = ContextCompressor(settings={})
    tiny_msgs = [{"role": "user", "content": "[OVERFLOW RECOVERY seed]"}] + [
        {"role": "assistant", "content": "X" * 30} for _ in range(4)
    ]
    recovered, stage = await cc.recover_from_overflow_4stage(tiny_msgs, max_context_chars=80)
    assert stage == 4 and len(recovered) >= 2

    # ContextCompactionEngine: compact_with_summary_model short-circuit & check_and_compact_async emergency_compact path
    eng = ContextCompactionEngine(settings={}, domain_profile="coding")
    short = [{"role": "user", "content": "hi"}]
    assert await eng.compact_with_summary_model(short, context_window=2000) is short
    mid_msgs = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"M{i} " + ("K" * 4700)} for i in range(10)]
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(eng, "compact_with_summary_model", AsyncMock(return_value=mid_msgs))
        res_em = await eng.check_and_compact_async(mid_msgs, context_window=20000)
    assert len(res_em) < len(mid_msgs)


@pytest.mark.asyncio
async def test_executor_dispatch_rbac_validation_and_spill_edge_branches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3
    from monika.application.analysis.tools.executor import ToolExecutor
    from monika.application.analysis.tools._registry_schema_views import ToolArgumentValidationError

    te = ToolExecutor(None, settings={})
    te.is_admin = False
    search_res = await te.execute("search_tools", {"query": "quote", "limit": 2})
    assert search_res["status"] == "success"

    # submit_asset_analysis hold branch + adopted_bracket bypass branch
    te.called_tools.add("get_price_history")
    te.technical_handlers = SimpleNamespace(
        submit_asset_analysis=AsyncMock(return_value={"status": "ok", "decision": "hold"})
    )
    assert (await te.execute("submit_asset_analysis", {"decision": "hold"}))["status"] == "ok"
    assert (await te.execute("submit_asset_analysis", {"decision": "buy", "adopted_bracket": "LONG_OPTION_A"}))[
        "status"
    ] == "ok"

    # Spill detection branches on result payload & retrieve_spilled_context validation error
    recorded: list[tuple[str, str]] = []
    te.record_spilled_blob = lambda blob_id, tool_name="": recorded.append((blob_id, tool_name))
    te.list_spilled_blobs = lambda: ["blob_known_1"]

    async def _db_spill(**_kw: object) -> dict:
        return {"text": "see db://spill/abc123 for details"}

    async def _ref_spill(**_kw: object) -> str:
        return "output omitted _spill_ref: file_ref_99 ]"

    async def _dict_spill(**_kw: object) -> dict:
        return {"blob_id": "dict_blob_1", "items": [1]}

    async def _raise_val(**_kw: object) -> dict:
        raise ToolArgumentValidationError("missing offset")

    async def _raise_sqlite(**_kw: object) -> dict:
        raise sqlite3.OperationalError("locked test error")

    async def _raise_inactive(**_kw: object) -> dict:
        raise RuntimeError("generic failure on inactive session")

    async def _return_none(**_kw: object) -> None:
        return None

    te.technical_handlers = SimpleNamespace(
        tool_db_spill=_db_spill,
        tool_ref_spill=_ref_spill,
        tool_dict_spill=_dict_spill,
        tool_none=_return_none,
        tool_other_val=_raise_val,
        retrieve_spilled_context=_raise_val,
        tool_sqlite_err=_raise_sqlite,
        tool_inactive_err=_raise_inactive,
    )
    await te.execute("tool_db_spill", {})
    await te.execute("tool_ref_spill", {})
    await te.execute("tool_dict_spill", {})
    await te.execute("tool_none", {})
    assert any(b == "abc123" for b, _ in recorded)
    assert any(b == "file_ref_99" for b, _ in recorded)
    assert any(b == "dict_blob_1" for b, _ in recorded)

    other_val_err = await te.execute("tool_other_val", {})
    assert other_val_err["validation_error"] is True and "available_blob_ids" not in other_val_err
    val_err = await te.execute("retrieve_spilled_context", {})
    assert val_err["validation_error"] is True and val_err["available_blob_ids"] == ["blob_known_1"]
    te.list_spilled_blobs = None
    val_err_nolist = await te.execute("retrieve_spilled_context", {})
    assert val_err_nolist["validation_error"] is True and "available_blob_ids" not in val_err_nolist

    te.session = SimpleNamespace(is_active=True, rollback=AsyncMock())
    res_sql = await te.execute("tool_sqlite_err", {})
    assert res_sql["error_type"] == "OperationalError"
    te.session.rollback.assert_awaited()

    te.session = SimpleNamespace(is_active=False, rollback=AsyncMock())
    res_inact = await te.execute("tool_inactive_err", {})
    assert res_inact["error_type"] == "RuntimeError"
    te.session.rollback.assert_awaited()


def test_tool_outcome_vision_catalog_and_plan_sync_edge_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    from monika.application.agent.harness.tool_outcome_processor import client_supports_vision

    # Catalog entry non-dict, catalog missing supports_vision, UDMC raises -> token heuristics
    settings = {"llm": {"model_catalog": {"skip": "not-dict", "custom-text": {"model_name": "deepseek-chat"}}}}
    monkeypatch.setattr(
        "monika.core.models.store.ModelCatalogStore.get_instance",
        lambda: (_ for _ in ()).throw(RuntimeError("udmc unavailable")),
    )
    assert client_supports_vision(SimpleNamespace(model=""), settings) is True
    assert client_supports_vision(SimpleNamespace(model="deepseek-chat"), settings) is False
    assert client_supports_vision(SimpleNamespace(model="claude-3-5-sonnet"), settings) is True

    # _sync_plan_and_todo_state when plan_mode lacks is_plan_mode and guard_context is None
    h = SimpleNamespace(guardrail_controller=SimpleNamespace(plan_mode=SimpleNamespace()), guard_context=None)
    ToolOutcomeProcessor._sync_plan_and_todo_state(
        harness=h, tool_name="enter_plan_mode", payload="{}", merged_guard_ctx=None
    )


@pytest.mark.asyncio
async def test_turn_runner_todo_and_mandatory_grace_turn_edge_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    from monika.application.agent.harness.interactive_todo import TodoListState
    from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop as AgentHarness

    # Case 1: exit via max_turns right after tool batch triggers TurnRunner L726 grace turn + todo_state sync from tool_executor
    call_idx = 0

    class _GraceClient:
        model = "test-model"
        provider_name = "openai"

        async def run_tool_agent(self, *_a: object, **_kw: object):
            nonlocal call_idx
            call_idx += 1
            if call_idx <= 2:
                tc = SimpleNamespace(
                    id=f"tc_{call_idx}",
                    type="function",
                    function=SimpleNamespace(name="get_price_history", arguments="{}"),
                )
                return SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            message=SimpleNamespace(content="", tool_calls=[tc], reasoning=None),
                            finish_reason="tool_calls",
                        )
                    ],
                    usage=None,
                )
            tc = SimpleNamespace(
                id="tc_sub",
                type="function",
                function=SimpleNamespace(
                    name="submit_asset_analysis",
                    arguments='{"symbol":"EURUSD","decision":"wait","confidence":0.5,"rationale":"ok"}',
                ),
            )
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(content="", tool_calls=[tc], reasoning=None), finish_reason="tool_calls"
                    )
                ],
                usage=None,
            )

    todo = TodoListState()
    exec_stub = SimpleNamespace(
        todo_state=todo,
        execute=AsyncMock(return_value={"status": "success"}),
    )
    harness = AgentHarness(llm_client=_GraceClient(), tool_executor=exec_stub, settings={}, max_tool_turns=2)
    harness.todo_state = None
    tools = [{"name": "get_price_history"}, {"name": "submit_asset_analysis"}]
    res = await harness.run_agent(
        session=None,
        system_prompt="sys",
        user_message="Analyze EURUSD",
        tools=tools,
        stage_name="per_asset_EURUSD",
        timeout_seconds=120.0,
    )
    assert harness.todo_state is todo
    assert call_idx >= 3

    # Case 2: audit_err at final max turn triggers TurnRunner L682-685 grace turn
    idx2 = 0

    class _AuditGraceClient:
        model = "test-model"
        provider_name = "openai"

        async def run_tool_agent(self, *_a: object, **_kw: object):
            nonlocal idx2
            idx2 += 1
            if idx2 == 1:
                tc = SimpleNamespace(
                    id="tc_1",
                    type="function",
                    function=SimpleNamespace(name="get_price_history", arguments="{}"),
                )
                return SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            message=SimpleNamespace(content="", tool_calls=[tc], reasoning=None),
                            finish_reason="tool_calls",
                        )
                    ],
                    usage=None,
                )
            if idx2 == 2:
                return SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            message=SimpleNamespace(
                                content="Final narrative without tool", tool_calls=None, reasoning=None
                            ),
                            finish_reason="stop",
                        )
                    ],
                    usage=None,
                )
            tc = SimpleNamespace(
                id="tc_sub2",
                type="function",
                function=SimpleNamespace(
                    name="submit_asset_analysis",
                    arguments='{"symbol":"EURUSD","decision":"wait","confidence":0.5,"rationale":"grace"}',
                ),
            )
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(content="", tool_calls=[tc], reasoning=None), finish_reason="tool_calls"
                    )
                ],
                usage=None,
            )

    harness2 = AgentHarness(llm_client=_AuditGraceClient(), tool_executor=exec_stub, settings={}, max_tool_turns=2)
    harness2.todo_state = TodoListState()
    res2 = await harness2.run_agent(
        session=None,
        system_prompt="sys",
        user_message="Analyze EURUSD",
        tools=tools,
        stage_name="per_asset_EURUSD",
        timeout_seconds=120.0,
    )
    assert res2["success"] is True and idx2 >= 3


def test_context_budget_fallback_watchdog_and_condenser_adapter_edges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from monika.core.primitives.liveness_context import bind_active_turn_watchdog, reset_active_turn_watchdog

    # ContextBudgetManager.try_fallback_swap with active_wd present but target lacking set_active_watchdog
    c1 = SimpleNamespace(model="gpt-5", provider="openai")
    c2 = SimpleNamespace(model="gpt-5-mini", provider="openai")
    h = SimpleNamespace(
        _fallback_used=False,
        llm_client=c1,
        fallback_client=c2,
        _active_surface=None,
        _adapt_surface_and_tools_for_client=lambda **_kw: None,
    )
    tok = bind_active_turn_watchdog(SimpleNamespace())
    try:
        assert ContextBudgetManager.try_fallback_swap(h, "general") is True
    finally:
        reset_active_turn_watchdog(tok)

    # ToolObservationCondenser: spill returns raw_str unchanged + plain receipt without pointer marker
    import asyncio

    cond = ToolObservationCondenser(settings={"context_compaction": {"tool_condense_threshold_tokens": 200}})
    monkeypatch.setattr(
        "monika.infrastructure.llm.tool_condenser.spill_tool_output",
        lambda raw, **_kw: raw,
    )
    out_unchanged = asyncio.run(cond.condense_observation("terminal", "A " * 600, session=None))
    assert out_unchanged

    monkeypatch.setattr(
        "monika.infrastructure.llm.tool_condenser.spill_tool_output",
        lambda _raw, **_kw: "truncated without marker header",
    )
    out_nomark = asyncio.run(cond.condense_observation("terminal", "B " * 600, session=None))
    assert "in-memory" in out_nomark or len(out_nomark) > 0

    # InfrastructureAgentRuntimeOpsAdapter.get_groq_model_aliases when provider_index lacks groq + active model has aliases
    fake_spec = SimpleNamespace(provider="groq", status="active", wire_model="llama-3.3-70b", aliases=("l33",))
    fake_snap = SimpleNamespace(
        provider_index={},
        document=SimpleNamespace(models={"groq-llama": fake_spec}),
    )
    monkeypatch.setattr(
        "monika.core.models.store.ModelCatalogStore.get_instance",
        lambda: SimpleNamespace(get_snapshot=lambda: fake_snap),
    )
    aliases = InfrastructureAgentRuntimeOpsAdapter().get_groq_model_aliases()
    assert aliases["groq-llama"] == "llama-3.3-70b" and aliases["l33"] == "llama-3.3-70b"
