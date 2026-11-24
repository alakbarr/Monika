"""Honest full-coverage tests for application/analysis/subagent modules."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from monika.application.analysis.subagent import IsolatedSubagentRunner
from monika.application.analysis.subagent import isolated_harness as ih_mod
from monika.application.analysis.subagent.adhoc_manager import (
    AdHocInvestigationVerdict,
    AdHocSubagentManager,
    get_adhoc_manager,
)
from monika.application.analysis.subagent.spawner_models import SubagentSpec
from monika.application.analysis.subagent.isolated_harness import (
    TreeBudgetTracker,
    _extract_and_validate,
    extract_completed_turn_prefix,
)
from monika.application.analysis.subagent.spawner_general import build_general_subagent_specs
from monika.application.analysis.subagent.spawner_models import _extract_tool_name
from monika.application.analysis.subagent.spawner_research import build_trading_research_specs
from monika.application.analysis.subagent.spawner_worker import SubagentWorker as DirectWorker


@pytest.mark.asyncio
async def test_adhoc_manager_and_spawner_models_general_research(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _extract_tool_name({"name": "direct_tool"}) == "direct_tool"
    assert _extract_tool_name(SimpleNamespace(name="attr_tool")) == "attr_tool"
    assert _extract_tool_name(123) == ""

    AdHocSubagentManager.reset()
    mgr = get_adhoc_manager({"env": "test"})
    assert mgr.get_latest_verdict("EURUSD") is None

    # Expired & invalid created_at fallback in get_latest_verdict
    v_stale = AdHocInvestigationVerdict(
        "id1", "EURUSD", "topic", False, 0.5, "monitor", "ok", created_at="2020-01-01T00:00:00+00:00"
    )
    mgr._verdicts["EURUSD"] = v_stale
    assert v_stale.to_dict()["symbol"] == "EURUSD"
    assert mgr.get_latest_verdict("EURUSD", max_age_seconds=60) is None

    v_bad_ts = AdHocInvestigationVerdict("id2", "EURUSD", "topic", False, 0.5, "monitor", "ok", created_at="not-iso")
    mgr._verdicts["EURUSD"] = v_bad_ts
    assert mgr.get_latest_verdict("EURUSD") is v_bad_ts

    # Missing client fail-closed halt
    monkeypatch.setattr("monika.application.analysis.subagent.adhoc_manager.get_client_for_task", lambda r, s: None)
    v_halt = await mgr.run_investigation("EURUSD", "spread spike", {"vix": 20})
    assert v_halt.recommendation == "halt"

    # Client returning plain text without JSON, then fenced JSON, then raising exception
    class _FakeAdhocClient:
        def __init__(self, mode: str):
            self._mode = mode

        async def generate(self, **kwargs):
            if self._mode == "plain":
                return SimpleNamespace(content="No structured braces at all")
            if self._mode == "fenced":
                return SimpleNamespace(
                    content='```json\n{"anomaly_detected": true, "confidence": 0.9, "recommendation": "halt", "findings": "shock"}\n```'
                )
            raise RuntimeError("llm failure")

    monkeypatch.setattr(
        "monika.application.analysis.subagent.adhoc_manager.get_client_for_task",
        lambda r, s: _FakeAdhocClient("plain"),
    )
    v_plain = await mgr.run_investigation("EURUSD", "plain", {})
    assert v_plain.recommendation == "monitor"

    monkeypatch.setattr(
        "monika.application.analysis.subagent.adhoc_manager.get_client_for_task",
        lambda r, s: _FakeAdhocClient("fenced"),
    )
    task = await mgr.investigate_async("GBPUSD", "news shock", {"k": 1}, timeout=10)
    v_fenced = await task
    assert v_fenced.anomaly_detected is True and v_fenced.recommendation == "halt"

    monkeypatch.setattr(
        "monika.application.analysis.subagent.adhoc_manager.get_client_for_task",
        lambda r, s: _FakeAdhocClient("err"),
    )
    v_err = await mgr.run_investigation("XAUUSD", "err", {})
    assert v_err.confidence == 0.0 and "failed" in v_err.findings.lower()
    AdHocSubagentManager.reset()

    # build_general_subagent_specs: trading returns None, non-trading handles mutating/safe/no-tool/is_agentic=False
    fake_pool = SimpleNamespace(default_timeout=120.0)
    assert (
        build_general_subagent_specs(
            fake_pool,
            query="q",
            base_system_prompt="",
            tools_by_name={},
            tool_executor=None,
            norm_domain="trading",
            is_agentic=True,
        )
        is None
    )

    mixed_tools = {
        "read_file": {"function": {"name": "read_file"}},
        "web_search": {"function": {"name": "web_search"}},
        "get_system_health": {"function": {"name": "get_system_health"}},
        "write_file": {"function": {"name": "write_file"}},
        "alias_write": {"function": {"name": "write_file"}},
        "place_order": {"function": {"name": "place_order"}},
    }
    gen_specs = build_general_subagent_specs(
        fake_pool,
        query="audit repo",
        base_system_prompt="base",
        tools_by_name=mixed_tools,
        tool_executor=None,
        norm_domain="coding",
        is_agentic=True,
    )
    assert gen_specs is not None and len(gen_specs) == 3

    gen_no_tools = build_general_subagent_specs(
        fake_pool,
        query="plain query",
        base_system_prompt="",
        tools_by_name={},
        tool_executor=None,
        norm_domain="general",
        is_agentic=False,
    )
    assert gen_no_tools is not None and all(s.query for s in gen_no_tools)
    gen_no_tools_agentic = build_general_subagent_specs(
        fake_pool,
        query="plain agentic",
        base_system_prompt="",
        tools_by_name={},
        tool_executor=None,
        norm_domain="general",
        is_agentic=True,
    )
    assert gen_no_tools_agentic is not None

    # build_trading_research_specs: anchored prefix, non-agentic, failing skills runtime, news drift path
    from monika.domain.ports.runtime_ports import get_cache_breakpoint_manager

    anchor = get_cache_breakpoint_manager().CANONICAL_TIER0_ANCHOR.strip()
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            "monika.application.skills.unified_runtime.get_skills_runtime",
            lambda: (_ for _ in ()).throw(RuntimeError("no skills")),
        )
        res_news = build_trading_research_specs(
            fake_pool,
            query="geopolitical oil headline news conflict drift",
            base_system_prompt=anchor + "\nextra",
            tools_by_name={},
            tool_executor=None,
            is_agentic=False,
        )
        assert any(s.worker_id == "worker_news_drift" for s in res_news)


@pytest.mark.asyncio
async def test_spawner_worker_all_branches(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    class _StubClient:
        model_name = "custom/model:free"
        provider_name = "ollama"
        thinking_level = "high"
        thinking_budget = 1024
        capabilities = SimpleNamespace(supports_native_thinking=True)

        def __init__(self, reply_text: str = "Valid final result", *, sleep_s: float = 0.0, raise_err: bool = False):
            self._reply_text = reply_text
            self._sleep_s = sleep_s
            self._raise_err = raise_err

        async def generate_with_tools(self, **kwargs):
            if self._sleep_s > 0:
                await asyncio.sleep(self._sleep_s)
            if self._raise_err:
                raise RuntimeError("provider crash")
            return {"content": self._reply_text, "tool_calls": [], "input_tokens": 10, "output_tokens": 5}

    # steer before start + during run + empty steer
    spec_steer = SubagentSpec(
        worker_id="w_steer",
        role="research",
        system_prompt="=== ROLE DIRECTIVE === custom prompt",
        query="analyze gold",
        allow_broker_write=True,
        metadata={"workspace_cwd": str(tmp_path)},
        max_distilled_tokens=5,
        timeout_seconds=12.0,
    )
    w = DirectWorker(spec_steer, client=_StubClient(" ".join(f"tok{i}" for i in range(60))))
    assert w.steer("   ") is False
    assert w.steer("focus on D1") is True
    assert w.steer("also check H4") is True
    res_ok = await w.run()
    assert res_ok.success is True

    # steer while _active_harness present
    class _ActiveHarness:
        def __init__(self):
            self.notes = []

        def enqueue_steering(self, note, sender="", mode=""):
            self.notes.append((note, sender, mode))

    w._active_harness = _ActiveHarness()
    assert w.steer("live guidance") is True and len(w._active_harness.notes) == 1
    w._active_harness = None

    # Client lookup fallbacks & missing client
    def _fail_first_ok_second(role: str, settings):
        if role != "deep_research":
            raise RuntimeError("no role client")
        return _StubClient("resolved ok")

    monkeypatch.setattr(
        "monika.application.analysis.subagent.spawner_worker.get_client_for_task", _fail_first_ok_second
    )
    w_fallback = DirectWorker(SubagentSpec("wf", "r", "sys", "q", task_role="unknown_role"), client=None)
    assert w_fallback._get_client() is not None

    monkeypatch.setattr(
        "monika.application.analysis.subagent.spawner_worker.get_client_for_task",
        lambda role, settings: (_ for _ in ()).throw(RuntimeError("down")),
    )
    w_none = DirectWorker(SubagentSpec("wn", "r", "sys", "q", task_role="unknown_role"), client=None)
    assert w_none._get_client() is None
    res_noclient = await w_none.run()
    assert res_noclient.success is False and "No LLM client" in (res_noclient.error or "")

    # Depth / leaf restriction guards
    res_depth = await DirectWorker(SubagentSpec("wd", "r", "sys", "q", spawn_depth=10), client=_StubClient()).run()
    assert res_depth.success is False and "depth" in (res_depth.error or "").lower()

    res_leaf = await DirectWorker(
        SubagentSpec("wl", "r", "sys", "q", spawn_depth=1, can_spawn=False),
        client=_StubClient(),
    ).run()
    assert res_leaf.success is False and "restricted" in (res_leaf.error or "").lower()

    # Client lacking unified interface -> RuntimeError caught by outer except Exception
    res_bad_iface = await DirectWorker(
        SubagentSpec("wbi", "r", "sys", "q", timeout_seconds=5.0),
        client=SimpleNamespace(model_name="m", provider_name="p"),
    ).run()
    assert res_bad_iface.success is False

    # Timeout path using short timeout and async sleep
    res_to = await DirectWorker(
        SubagentSpec("wto", "r", "sys", "q", timeout_seconds=0.01),
        client=_StubClient(sleep_s=0.2),
    ).run()
    assert res_to.success is False and "Timeout" in (res_to.error or "")

    # Custom coordinator paths: non-dict raw_res + dict error + dict status="rejected" + empty response + plain timeout_seconds>=10 without thinking
    class _CoordCustom:
        max_depth = 3

        def record_run_start(self, **kwargs):
            return "r_custom"

        def record_run_finish(self, **kwargs):
            return None

        def llm_slot(self):
            class _CM:
                async def __aenter__(self):
                    return None

                async def __aexit__(self, *a):
                    return False

            return _CM()

        def __init__(self, override):
            self._override = override

        async def wait_subagent(self, coro):
            await coro
            return self._override

    plain_client = SimpleNamespace(
        model_name="plain",
        provider_name="openai",
        generate_with_tools=_StubClient("ok").generate_with_tools,
    )
    res_nondict = await DirectWorker(
        SubagentSpec("wc1", "r", "sys", "q", coordinator=_CoordCustom("plain string"), timeout_seconds=12.0),
        client=plain_client,
    ).run()
    assert res_nondict.success is True and res_nondict.content == "plain string"

    res_err_key = await DirectWorker(
        SubagentSpec("wc2", "r", "sys", "q", coordinator=_CoordCustom({"error": "upstream err", "reply": "x"})),
        client=_StubClient(),
    ).run()
    assert res_err_key.success is False and res_err_key.error == "upstream err"

    res_status_fail = await DirectWorker(
        SubagentSpec("wc3", "r", "sys", "q", coordinator=_CoordCustom({"status": "rejected", "reply": "x"})),
        client=_StubClient(),
    ).run()
    assert res_status_fail.success is False and res_status_fail.error == "rejected"

    res_empty_txt = await DirectWorker(
        SubagentSpec("wc4", "r", "sys", "q", coordinator=_CoordCustom({"reply": "   "})),
        client=_StubClient(),
    ).run()
    assert res_empty_txt.success is False and res_empty_txt.error == "empty response"


@pytest.mark.asyncio
async def test_isolated_harness_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    TreeBudgetTracker.reset()
    assert extract_completed_turn_prefix([]) == []

    # OpenAI tool_calls & Anthropic tool_use / tool_result parsing + unanswered fallback returning []
    unanswered_msgs = [{"role": "assistant", "tool_calls": [{"id": "t1"}]}]
    assert extract_completed_turn_prefix(unanswered_msgs) == []

    complete_msgs = [
        {"role": "assistant", "tool_calls": [{"id": "c1"}, {"name": "missing_id"}]},
        {"role": "tool", "tool_call_id": "c1", "content": "ok"},
        {"role": "model", "content": [{"type": "tool_use", "id": "c2"}, {"type": "tool_use"}, "raw_str"]},
        {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": "c2", "content": "done"}, {"type": "tool_result"}],
        },
    ]
    assert len(extract_completed_turn_prefix(complete_msgs)) == 4

    # _extract_and_validate fallback brace parsing, non-dict JSON, bad JSON, schema validation errors
    assert _extract_and_validate('{"a": 1}', {"required": ["a"]}, None)[1] is None
    assert _extract_and_validate("prefix {bad json} suffix", {})[0] is None
    assert _extract_and_validate("no json here", {})[0] is None
    assert _extract_and_validate("[1, 2, 3]", {})[1] == "Output is not a JSON dictionary"
    assert _extract_and_validate('prefix {"a": 1} suffix', {"required": ["b"]})[0] is None
    import jsonschema

    assert (
        _extract_and_validate(
            '{"a": "not_int"}', {"type": "object", "properties": {"a": {"type": "integer"}}}, jsonschema
        )[0]
        is None
    )

    # run_isolated full paths: heartbeat, tool schema stripping, forked context, auto-correction (success/fail/error), ImportError jsonschema, failure, cancel, timeout, exc, run_parallel_isolated
    monkeypatch.setattr(ih_mod, "HEARTBEAT_INTERVAL", 0.005)
    runner = IsolatedSubagentRunner()

    class _FakeHarness:
        calls = 0

        def __init__(self, **kwargs):
            pass

        async def run_agent_from_messages(self, **kwargs):
            await asyncio.sleep(0.015)
            stage = kwargs.get("stage_name", "")
            if "correction" in stage:
                if _FakeHarness.mode == "corr_ok":
                    return {"success": True, "final_text": '{"a": 1}', "turns": 1}
                if _FakeHarness.mode == "corr_bad":
                    return {"success": True, "final_text": '{"bad": 1}', "turns": 1}
                raise RuntimeError("correction crash")
            if _FakeHarness.mode == "fail":
                return {"success": False, "error": "agent failed", "turns": 1}
            if _FakeHarness.mode == "cancel":
                raise asyncio.CancelledError()
            if _FakeHarness.mode == "timeout":
                await asyncio.sleep(0.2)
            if _FakeHarness.mode == "boom":
                raise RuntimeError("unexpected crash")
            return {"success": True, "final_text": "not json at all", "turns": 1}

    monkeypatch.setattr("monika.application.agent.harness.unified_agent_loop.UnifiedAgentLoop", _FakeHarness)

    _FakeHarness.mode = "corr_ok"
    res_corr_ok = await runner.run_isolated(
        role_name="tech",
        llm_client=None,
        system_prompt="sys",
        messages=[{"role": "user", "content": [{"type": "text", "text": "check"}]}],
        tools=[{"name": "delegate_specialist_analysis"}, {"name": "read_file"}],
        keep_tool_schema_invariant=False,
        fork_parent_context=True,
        parent_messages=[{"role": "user", "content": "hi"}],
        output_schema={"type": "object", "required": ["a"], "properties": {"a": {"type": "integer"}}},
    )
    assert res_corr_ok.get("schema_valid") is True

    _FakeHarness.mode = "corr_bad"
    res_corr_bad = await runner.run_isolated(
        role_name="tech",
        llm_client=None,
        system_prompt="sys",
        messages=[
            {"role": "assistant", "content": "ignored"},
            {"role": "user", "content": 123},
            {"role": "user", "content": "x"},
        ],
        tools=[{"name": "delegate_specialist_analysis"}, {"name": "read_file"}, {"name": "place_order"}],
        keep_tool_schema_invariant=False,
        fork_parent_context=False,
        output_schema={"type": "object", "required": ["a"]},
    )
    assert res_corr_bad.get("schema_valid") is False

    res_fork_str = await runner.run_isolated(
        role_name="tech",
        llm_client=None,
        system_prompt="sys",
        messages=[
            {"role": "assistant", "content": "skip"},
            {"role": "user", "content": 123},
            {"role": "user", "content": "str_task"},
        ],
        tools=[],
        fork_parent_context=True,
        parent_messages=[{"role": "user", "content": "hi"}],
        output_schema={"type": "object", "required": ["a"]},
    )
    assert res_fork_str.get("schema_valid") is False

    _FakeHarness.mode = "corr_fail_flag"
    orig_run_from_msgs = _FakeHarness.run_agent_from_messages

    async def _run_corr_fail_flag(self, **kwargs):
        if "correction" in kwargs.get("stage_name", "") and _FakeHarness.mode == "corr_fail_flag":
            return {"success": False, "final_text": "", "turns": 1}
        return await orig_run_from_msgs(self, **kwargs)

    monkeypatch.setattr(_FakeHarness, "run_agent_from_messages", _run_corr_fail_flag)
    res_corr_flag = await runner.run_isolated(
        role_name="tech",
        llm_client=None,
        system_prompt="sys",
        messages=[{"role": "user", "content": "x"}],
        tools=[],
        output_schema={"type": "object", "required": ["a"]},
    )
    assert res_corr_flag.get("schema_valid") is None

    _FakeHarness.mode = "corr_boom"
    with pytest.MonkeyPatch.context() as mp:
        mp.setitem(sys.modules, "jsonschema", None)
        res_corr_exc = await runner.run_isolated(
            role_name="tech",
            llm_client=None,
            system_prompt="sys",
            messages=[{"role": "user", "content": "x"}],
            tools=[],
            output_schema={"type": "object", "required": ["a"]},
        )
        assert res_corr_exc.get("schema_valid") is False

    _FakeHarness.mode = "fail"
    res_fail = await runner.run_isolated("tech", None, "sys", [{"role": "user", "content": "x"}], [])
    assert res_fail["success"] is False

    _FakeHarness.mode = "timeout"
    res_to = await runner.run_isolated("tech", None, "sys", [{"role": "user", "content": "x"}], [], timeout=0.01)
    assert res_to["success"] is False and "timed out" in res_to["error"].lower()

    _FakeHarness.mode = "boom"
    res_boom = await runner.run_isolated("tech", None, "sys", [{"role": "user", "content": "x"}], [])
    assert res_boom["success"] is False and "unexpected crash" in res_boom["error"]

    _FakeHarness.mode = "cancel"
    with pytest.raises(asyncio.CancelledError):
        await runner.run_isolated("tech", None, "sys", [{"role": "user", "content": "x"}], [])

    # run_parallel_isolated with one async exception and one success
    _FakeHarness.mode = "corr_ok"
    orig_run_isolated = runner.run_isolated

    async def _wrapped_run_isolated(*, role_name: str, **kwargs):
        if role_name == "bad":
            raise RuntimeError("parallel task error")
        return await orig_run_isolated(role_name=role_name, **kwargs)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(runner, "run_isolated", _wrapped_run_isolated)
        par_res = await runner.run_parallel_isolated(
            specs=[
                {
                    "role_name": "ok",
                    "llm_client": None,
                    "system_prompt": "s",
                    "messages": [{"role": "user", "content": "x"}],
                    "tools": [],
                },
                {
                    "role_name": "bad",
                    "llm_client": None,
                    "system_prompt": "s",
                    "messages": [{"role": "user", "content": "x"}],
                    "tools": [],
                },
            ],
            timeout=5,
        )
    assert len(par_res) == 2 and par_res[0].get("success") is True and par_res[1]["success"] is False
    TreeBudgetTracker.reset()
