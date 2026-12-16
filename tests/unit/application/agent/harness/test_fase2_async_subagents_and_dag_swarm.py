"""Comprehensive unit & regression tests for Fase 2: Async Subagents, Cache-Shared Fork & DAG Swarm."""

from __future__ import annotations

import asyncio
from pathlib import Path
import subprocess
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from monika.application.agent.harness.dag_swarm_driver import DagNodeSpec, DagSwarmDriver
from monika.application.agent.harness.harness_state import (
    HarnessState,
    SteeringMessage,
    push_steering_message,
)
from monika.application.agent.harness.shared_task_board import CycleDependencyError, SharedTaskBoard
from monika.application.agent.harness.tool_shield_executor import ToolShieldExecutor
from monika.application.agent.team.team_messaging import TeamMessageType, TeamMessagingRouter
from monika.application.analysis.subagent.spawner_models import SubagentResult, SubagentSpec
from monika.application.analysis.subagent.spawner_worker import SubagentWorker
from monika.application.analysis.tools.domain import delegate_tool
from monika.application.analysis.tools.domain.delegate_tool import (
    DelegateTaskInput,
    _call_worktree_op,
    handle_delegate_task,
)
from monika.core.primitives.worktree import _GIT_SAFE_CONFIG_FLAGS, SubagentWorktree, _git_cmd


def _init_repo(repo: Path) -> None:
    subprocess.run(["git", "init"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@monika.local"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Monika"], cwd=str(repo), check=True, capture_output=True)
    (repo / "main.py").write_text("VALUE = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "main.py"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)


@pytest.mark.asyncio
async def test_worktree_anti_filter_flags_and_async_wrappers(tmp_path: Path) -> None:
    cmd = _git_cmd("status", "--porcelain")
    assert cmd[:1] == ["git"] and list(_GIT_SAFE_CONFIG_FLAGS) == cmd[1 : 1 + len(_GIT_SAFE_CONFIG_FLAGS)]
    assert "core.fsmonitor=false" in cmd and "filter.clean=" in cmd

    repo = tmp_path / "wt_repo"
    repo.mkdir()
    _init_repo(repo)

    wt = SubagentWorktree(subagent_id="f2_async_wt", base_dir=repo, use_git=True, auto_cleanup=False)
    wt_path = await wt.asetup()
    (wt_path / "main.py").write_text("VALUE = 99\n", encoding="utf-8")
    diff_txt = await wt.aget_diff()
    assert "+VALUE = 99" in diff_txt

    land_res = await wt.aland_changes(apply=True)
    assert land_res["applied"] is True
    assert (repo / "main.py").read_text(encoding="utf-8") == "VALUE = 99\n"

    await wt.acleanup()
    assert not wt_path.exists()

    # _call_worktree_op handles sync method returning awaitable coroutine cleanly
    async def _ret_coro() -> str:
        return "awaited_sync_stub"

    stub = SimpleNamespace(setup=lambda: _ret_coro())
    assert await _call_worktree_op(stub, "asetup", "setup") == "awaited_sync_stub"


@pytest.mark.asyncio
async def test_subagent_worker_explicit_timeout_model_tier_and_prefix_fork(monkeypatch: pytest.MonkeyPatch) -> None:
    observed_loop_args: list[dict] = []

    class _ThinkingClient:
        model_name = "gemini-3.5-pro"
        provider_name = "google"
        thinking_level = "high"
        capabilities = SimpleNamespace(supports_native_thinking=True)

        async def generate_with_tools(self, **_kw):
            return {"text": "done"}

    class _PlainClient:
        model_name = "gpt-5-mini"
        provider_name = "openai"

        async def generate_with_tools(self, **_kw):
            return {"text": "done"}

    # 1. Explicit timeout_seconds=15.0 MUST NOT be overridden to 360/600 even on thinking clients (P20C)
    w_explicit = SubagentWorker(
        SubagentSpec("w_exp", "coder", "=== ROLE DIRECTIVE === custom", "fix bug", timeout_seconds=15.0),
        client=_ThinkingClient(),
    )
    assert w_explicit._resolve_effective_timeout(_ThinkingClient()) == 15.0

    # 2. Omitted timeout_seconds upgrades thinking->600s and plain->360s
    w_default = SubagentWorker(
        SubagentSpec("w_def", "coder", "=== ROLE DIRECTIVE === custom", "fix bug"),
        client=_ThinkingClient(),
    )
    assert w_default._resolve_effective_timeout(_ThinkingClient()) == 600.0
    assert w_default._resolve_effective_timeout(_PlainClient()) == 360.0

    # 3. model_tier resolution ('fast'/'balanced'/'deep') + None skip + deep_research terminal role
    resolved_roles: list[str] = []

    def _fake_get_client(role: str, _settings):
        resolved_roles.append(role)
        if role == "chat_fast":
            return None
        if role == "chat_medium":
            return _PlainClient()
        if role == "custom_fail":
            raise RuntimeError("unconfigured")
        return _ThinkingClient()

    monkeypatch.setattr("monika.application.analysis.subagent.spawner_worker.get_client_for_task", _fake_get_client)
    assert isinstance(
        SubagentWorker(
            SubagentSpec("wt1", "r", "sys", "q", task_role="deep_research", model_tier="fast")
        )._get_client(),
        _ThinkingClient,
    )
    assert resolved_roles == ["chat_fast", "deep_research"]

    resolved_roles.clear()
    assert isinstance(
        SubagentWorker(
            SubagentSpec("wt2", "r", "sys", "q", task_role="custom_fail", model_tier="balanced")
        )._get_client(),
        _PlainClient,
    )
    assert SubagentWorker(SubagentSpec("wt3", "r", "sys", "q", task_role="custom_fail"))._get_client() is not None

    # 4. fork_parent_context injects extract_completed_turn_prefix() and skips when prefix incomplete
    class _SpyLoop:
        def __init__(self, **_kw) -> None:
            pass

        async def run_loop(self, **kwargs):
            observed_loop_args.append(kwargs)
            return {"success": True, "final_text": "forked_ok", "input_tokens": 5, "output_tokens": 5}

    completed_msgs = [
        {"role": "user", "content": "check a.py"},
        {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "read_file", "input": {}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]},
    ]
    incomplete_only = [
        {"role": "assistant", "content": [{"type": "tool_use", "id": "t_open", "name": "read_file", "input": {}}]},
    ]

    with patch("monika.application.agent.harness.unified_agent_loop.UnifiedAgentLoop", _SpyLoop):
        _SpyLoop._get_client_str_attr = staticmethod(lambda c, *attrs: str(getattr(c, attrs[0], "m")))
        _SpyLoop._get_real_client_method = staticmethod(lambda c, m: getattr(c, m, None))
        w_fork = SubagentWorker(
            SubagentSpec(
                "w_fk",
                "repo_researcher",
                "=== ROLE DIRECTIVE === custom",
                "summarize findings",
                timeout_seconds=18.0,
                fork_parent_context=True,
                parent_messages=completed_msgs,
            ),
            client=_PlainClient(),
        )
        res_fork = await w_fork.run()
        assert res_fork.success is True and len(observed_loop_args[-1]["messages"]) == 4
        assert observed_loop_args[-1]["timeout_seconds"] == 18.0

        w_empty_fork = SubagentWorker(
            SubagentSpec(
                "w_efk",
                "repo_researcher",
                "=== ROLE DIRECTIVE === custom",
                "fresh prompt",
                fork_parent_context=True,
                parent_messages=incomplete_only,
            ),
            client=_PlainClient(),
        )
        res_efk = await w_empty_fork.run()
        assert res_efk.success is True and len(observed_loop_args[-1]["messages"]) == 1


@pytest.mark.asyncio
async def test_team_messaging_steering_bridge_and_shield_ref() -> None:
    msg = SteeringMessage(content="steer test", sender="w1", source_channel="team")
    assert push_steering_message(None, msg) is False

    h_state = HarnessState()
    assert push_steering_message(h_state, msg) is True and len(h_state.steering_queue) == 1

    loop_received: list[tuple[str, str, str]] = []

    class _LoopTarget:
        def enqueue_steering(self, content: str, sender: str = "operator", mode: str = "immediate") -> None:
            loop_received.append((content, sender, mode))

    assert push_steering_message(_LoopTarget(), msg) is True and loop_received[0][0] == "steer test"

    sig_err_received: list[object] = []

    class _BadSigTarget:
        def enqueue_steering(self, x):
            sig_err_received.append(x)

    with patch("monika.application.agent.harness.harness_state.inspect.signature", side_effect=ValueError("cfunc")):
        assert push_steering_message(_BadSigTarget(), msg) is True and sig_err_received == [msg]

    q_ok: asyncio.Queue[str] = asyncio.Queue(maxsize=1)
    assert push_steering_message(q_ok, msg) is True
    assert push_steering_message(q_ok, msg) is False  # QueueFull
    raw_list: list[SteeringMessage] = []
    assert push_steering_message(raw_list, msg) is True and raw_list == [msg]
    assert push_steering_message(SimpleNamespace(), msg) is False

    # TeamMessagingRouter steering_queue bridge
    router = TeamMessagingRouter()
    router.attach_steering_queue("   ", h_state)
    router.attach_steering_queue("lead", None)
    router.attach_steering_queue("lead", h_state)
    await router.register_agent("lead")
    await router.register_agent("worker_a")
    await router.send_message("worker_a", "lead", "milestone done", message_type=TeamMessageType.DIRECT)
    assert any("milestone done" in m.content for m in h_state.steering_queue)
    await router.send_message("worker_a", "all", "broadcast hello", message_type=TeamMessageType.BROADCAST)
    assert any("broadcast hello" in m.content for m in h_state.steering_queue)
    router.detach_steering_queue("lead")
    before_len = len(h_state.steering_queue)
    await router.send_message("worker_a", "lead", "after detach")
    assert len(h_state.steering_queue) == before_len

    # ToolShieldExecutor binds _active_harness_ref & _active_surface_ref for delegate_task cleanly
    class _FrozenExec:
        def __setattr__(self, name: str, val: object) -> None:
            if name in ("_active_harness_ref", "_active_surface_ref"):
                raise RuntimeError("locked attr")
            object.__setattr__(self, name, val)

        async def execute(self, *_args, **_kw):
            return {"status": "ok"}

    fake_harness = SimpleNamespace(
        guard_context={},
        tool_executor=None,
        verification_ledger=SimpleNamespace(record_tool_execution=lambda *_a: None),
        _active_surface=SimpleNamespace(derive_messages=lambda **_kw: []),
    )
    out = await ToolShieldExecutor.execute_tool_with_financial_shield(
        fake_harness,
        "call_1",
        "delegate_task",
        {"task": "x"},
        loop_executor=_FrozenExec(),
    )
    assert not out.is_error

    class _MutableExec:
        async def execute(self, *_args, **_kw):
            return {"status": "ok"}

    mut_exec = _MutableExec()
    out_mut = await ToolShieldExecutor.execute_tool_with_financial_shield(
        fake_harness,
        "call_2",
        "delegate_task",
        {"task": "y"},
        loop_executor=mut_exec,
    )
    assert not out_mut.is_error and mut_exec._active_harness_ref is fake_harness

    # Direct submit_asset_analysis lot recalculation + init_loop_run_state untrusted_content_ingested propagation
    async def _fake_recalc(_h, _e, eff_args: dict) -> None:
        eff_args["lot_size"] = 0.05

    with patch.object(ToolShieldExecutor, "recalculate_proposal_sizing_if_needed", side_effect=_fake_recalc):
        submit_args = {"symbol": "EURUSD", "lot_size": 0.99}
        out_sub = await ToolShieldExecutor.execute_tool_with_financial_shield(
            fake_harness, "call_3", "submit_asset_analysis", submit_args, loop_executor=mut_exec
        )
        assert not out_sub.is_error and submit_args["lot_size"] == 0.05

    from monika.application.agent.harness.harness_state import init_loop_run_state
    from monika.application.agent.harness.session_surface import SessionSurface

    untrusted_harness = SimpleNamespace(
        settings={},
        guard_context={},
        tool_executor=SimpleNamespace(untrusted_content_ingested=True, symbol=None, prefetch_satisfied_tools=set()),
        llm_client=SimpleNamespace(model_name="gpt-5", provider_name="openai"),
        max_tool_turns=5,
        max_steps_per_turn=5,
        max_parallel_tool_calls=2,
        approval_callback=None,
        require_approval=False,
        task_role="coding_agent",
        domain_profile="coding",
        stage_name="test",
        _active_tools_ref=[],
        stall_guard=None,
        empty_response_guard=SimpleNamespace(reset=lambda: None),
        _seed_surface_initial_events=lambda *_a, **_kw: None,
        _active_surface=SessionSurface(session_id="u1"),
    )
    untrusted_state = init_loop_run_state(
        untrusted_harness,
        session=None,
        system_prompt="SYS",
        messages=[{"role": "user", "content": "hi"}],
        tools=[],
        max_turns=None,
        max_steps_per_turn=None,
        stage_name="test",
        surface=untrusted_harness._active_surface,
        max_parallel_tool_calls=None,
        cycle_id="c_unt",
        guard_context=None,
        approval_callback=None,
        require_approval=None,
        response_schema=None,
        temperature=None,
        max_tokens=None,
        tool_choice=None,
        on_text_delta=None,
        cancel_event=None,
    )
    assert untrusted_state.merged_guard_ctx["untrusted_content_ingested"] is True


@pytest.mark.asyncio
async def test_delegate_task_background_send_message_and_permission_policy() -> None:
    snap_sub = dict(delegate_tool._ACTIVE_SUBAGENTS)
    delegate_tool._ACTIVE_SUBAGENTS.clear()
    try:
        h_state = HarnessState()
        fake_coord = SimpleNamespace(max_depth=3, wait_subagent=lambda coro: coro)
        fake_tracker = SimpleNamespace(coordinator=fake_coord)
        captured_specs: list[SubagentSpec] = []
        steered_live: list[tuple[str, str]] = []

        class _MockWorker:
            def __init__(self, spec: SubagentSpec) -> None:
                self.spec = spec
                captured_specs.append(spec)

            def steer(self, msg: str, *, sender: str = "lead") -> bool:
                steered_live.append((sender, msg))
                return True

            async def run(self) -> SubagentResult:
                await asyncio.sleep(0.02)
                return SubagentResult(worker_id=self.spec.worker_id, role=self.spec.role, success=True, content="bg_ok")

        sample_tools = [
            {"name": "read_file"},
            {"name": "place_order"},
            {"name": "write_file"},
            {"name": "terminal"},
            {"name": "run_strategy_backtest"},
            {"name": "audit_candidate_on_sealed_holdout"},
        ]

        surf_msgs = [
            {"role": "user", "content": "Inspect"},
            {"role": "assistant", "content": "Inspected"},
        ]
        obj_context = SimpleNamespace(
            interface="cli",
            _active_harness_ref=SimpleNamespace(guard_context={}, enqueue_steering=h_state.enqueue_steering),
            _active_surface_ref=SimpleNamespace(derive_messages=lambda **_kw: surf_msgs),
        )

        with (
            patch(
                "monika.application.analysis.subagent.isolated_harness.TreeBudgetTracker.get_instance",
                return_value=fake_tracker,
            ),
            patch.object(delegate_tool, "SubagentWorker", _MockWorker),
            patch(
                "monika.application.analysis.tools.unified_registry.unified_tool_registry.get_toolset",
                return_value=sample_tools,
            ),
        ):
            # 1. Background spawn with fork_parent_context=True & model_tier='fast' under CLI autonomy_mode
            spawn_out = await handle_delegate_task(
                DelegateTaskInput(
                    task="Run background review",
                    role="quant_research",
                    isolated_worktree=False,
                    background=True,
                    fork_parent_context=True,
                    model_tier="fast",
                    session_id="sess_bg",
                ),
                context=obj_context,
            )
            assert "[SUBAGENT BACKGROUND SPAWNED]" in spawn_out
            sub_id = spawn_out.split("Subagent ID: ")[1].splitlines()[0].strip()

            # 2. send_message action (empty validation, direct worker steer, broadcast)
            empty_msg = await handle_delegate_task(
                DelegateTaskInput(task=" ", action="send_message", subagent_id=sub_id)
            )
            assert "[SUBAGENT ERROR]" in empty_msg

            sent_direct = await handle_delegate_task(
                DelegateTaskInput(
                    task="", action="send_message", subagent_id=sub_id, steer_message="check tests", session_id="lead"
                )
            )
            assert "[SUBAGENT MESSAGE SENT]" in sent_direct
            assert ("lead", "check tests") in steered_live

            # Broadcast ("all") + entry without worker.steer hit remaining send_message branches cleanly
            delegate_tool._ACTIVE_SUBAGENTS["no_worker_sub"] = {"worker": SimpleNamespace()}
            await handle_delegate_task(
                DelegateTaskInput(task="", action="send_message", subagent_id="no_worker_sub", steer_message="ping")
            )
            await handle_delegate_task(
                DelegateTaskInput(task="", action="send_message", subagent_id="all", steer_message="sync all")
            )

            # Background spawn with context=None covers steer_target is None branch
            bg_no_ctx = await handle_delegate_task(
                DelegateTaskInput(task="No parent steer", isolated_worktree=False, background=True),
                context=None,
            )
            bg_no_id = bg_no_ctx.split("Subagent ID: ")[1].splitlines()[0].strip()
            await asyncio.wait_for(delegate_tool._ACTIVE_SUBAGENTS[bg_no_id]["async_task"], timeout=2.0)

            # Wait for background completion and verify reactive wakeup onto parent HarnessState.steering_queue
            bg_task = delegate_tool._ACTIVE_SUBAGENTS[sub_id]["async_task"]
            await asyncio.wait_for(bg_task, timeout=2.0)
            assert any(sub_id in m.content and "bg_ok" in m.content for m in h_state.steering_queue)
            assert captured_specs[0].model_tier == "fast" and captured_specs[0].parent_messages == surf_msgs

            # Autonomous workspace allows write_file/terminal while blocking place_order and audit_candidate_on_sealed_holdout
            cli_names = [t["name"] for t in captured_specs[0].tools]
            assert "write_file" in cli_names and "place_order" not in cli_names
            assert "audit_candidate_on_sealed_holdout" not in cli_names

            # 3. Supervised interactive chat allows SANDBOXED_QUANT_SUBAGENT_TOOLS for quant_research, strips write_file
            await handle_delegate_task(
                DelegateTaskInput(task="Quant research", role="quant_research", isolated_worktree=False),
                context={"interactive_chat": True, "task_role": "chat_medium"},
            )
            sup_names = [t["name"] for t in captured_specs[-1].tools]
            assert "run_strategy_backtest" in sup_names and "write_file" not in sup_names

            # 4. strict_readonly strips even SANDBOXED_QUANT_SUBAGENT_TOOLS mutating ops safely
            await handle_delegate_task(
                DelegateTaskInput(task="Read only audit", role="quant_research", isolated_worktree=False),
                context={"autonomy_mode": "strict_readonly"},
            )
            ro_names = [t["name"] for t in captured_specs[-1].tools]
            assert "read_file" in ro_names and "terminal" not in ro_names
    finally:
        delegate_tool._ACTIVE_SUBAGENTS.clear()
        delegate_tool._ACTIVE_SUBAGENTS.update(snap_sub)


@pytest.mark.asyncio
async def test_dag_swarm_driver_kahn_mutex_stale_lease_cascade_and_cancel(tmp_path: Path) -> None:
    # 1. Cycle detection via SharedTaskBoard Kahn DAG
    board_cyc = SharedTaskBoard(db_path=tmp_path / "cyc.db", session_id="s1", team_id="t1")
    drv_cyc = DagSwarmDriver(board=board_cyc)
    with pytest.raises(CycleDependencyError):
        drv_cyc.enqueue_nodes(
            [
                DagNodeSpec("a", "Task A", "desc A", dependencies=("a",)),
            ]
        )
    board_cyc.close()

    # 2. Diamond DAG + write_scope_paths mutual exclusion + steering_queue notification
    board_ok = SharedTaskBoard(db_path=tmp_path / "ok.db", session_id="s2", team_id="t2")
    h_state = HarnessState()
    active_shared: list[str] = []
    overlap_seen = False

    async def _diamond_exec(task, _wid: str) -> tuple[bool, str]:
        nonlocal overlap_seen
        if task.task_id in ("t_b", "t_c"):
            if active_shared:
                overlap_seen = True
            active_shared.append(task.task_id)
            await asyncio.sleep(0.03)
            active_shared.remove(task.task_id)
        return True, f"done:{task.task_id}"

    drv_ok = DagSwarmDriver(
        board=board_ok,
        executor_fn=_diamond_exec,
        max_concurrency=2,
        steering_queue=h_state,
    )
    out_ok = await drv_ok.run(
        [
            DagNodeSpec("t_a", "Root", "root work"),
            DagNodeSpec(
                "t_b", "Mod B", "mod shared", dependencies=("t_a",), write_scope_paths=(str(tmp_path / "shared.py"),)
            ),
            DagNodeSpec(
                "t_c", "Mod C", "mod shared 2", dependencies=("t_a",), write_scope_paths=(str(tmp_path / "shared.py"),)
            ),
            DagNodeSpec("t_e", "Side E", "parallel leaf", dependencies=("t_a",)),
            DagNodeSpec("t_f", "Side F", "hits max_concurrency", dependencies=("t_a",)),
            DagNodeSpec("t_d", "Join", "final verify", dependencies=("t_b", "t_c", "t_e", "t_f")),
        ]
    )
    assert out_ok.completed is True and set(out_ok.succeeded_ids) == {"t_a", "t_b", "t_c", "t_e", "t_f", "t_d"}
    assert overlap_seen is False
    assert any("DAG SWARM COMPLETE" in m.content for m in h_state.steering_queue)
    board_ok.close()

    # 3. Stale lease reclamation + upstream failure cascading + executor exception -> BoardError safe fallback
    board_fail = SharedTaskBoard(db_path=tmp_path / "fail.db", session_id="s3", team_id="t3")
    stale = board_fail.create_task("t_stale", "Stale", "expired lease")
    claimed_stale = board_fail.claim_task("t_stale", "dead_worker", stale.revision, lease_ttl_seconds=-10.0)
    assert claimed_stale.status == "in_progress"
    board_fail.create_task("t_root_fail", "FailRoot", "will fail")
    board_fail.create_task("t_child", "Child", "blocked child", dependencies=["t_root_fail"])
    board_fail.create_task("t_grandchild", "Grandchild", "cascaded block", dependencies=["t_child"])

    async def _mixed_exec(task, _wid: str) -> tuple[bool, str]:
        if task.task_id == "t_root_fail":
            # Force revision bump internally so outer exception catcher exercises BoardError safely
            raise RuntimeError("boom root")
        return True, "reclaimed_ok"

    drv_fail = DagSwarmDriver(board=board_fail, executor_fn=_mixed_exec, max_concurrency=2)
    out_fail = await drv_fail.run()
    assert out_fail.completed is False
    assert "t_stale" in out_fail.succeeded_ids
    assert "t_root_fail" in out_fail.failed_ids
    assert set(out_fail.blocked_ids) == {"t_child", "t_grandchild"}

    # Force BoardError branch inside exception handler
    from unittest.mock import AsyncMock

    from monika.application.agent.harness.shared_task_board import BoardError

    board_berr = SharedTaskBoard(db_path=tmp_path / "berr.db", session_id="sb", team_id="tb")
    board_berr.create_task("t_berr", "Err", "bad rev on exc")

    async def _crash_stale_rev(task, _wid: str) -> tuple[bool, str]:
        raise RuntimeError("late crash")

    drv_berr = DagSwarmDriver(board=board_berr, executor_fn=_crash_stale_rev)
    with patch.object(board_berr, "aupdate_task_status", AsyncMock(side_effect=BoardError("stale rev"))):
        res_berr = await drv_berr.run()
    assert res_berr.results["t_berr"].status == "failed"
    board_fail.close()
    board_berr.close()

    # 4. Default isolated SubagentWorktree + workspace_root=None no-diff SubagentWorker execution path
    repo = tmp_path / "dag_repo"
    repo.mkdir()
    _init_repo(repo)
    board_def = SharedTaskBoard(db_path=tmp_path / "def.db", session_id="s4", team_id="t4")
    board_noroot = SharedTaskBoard(db_path=tmp_path / "noroot.db", session_id="s4b", team_id="t4b")

    class _FakeDagWorker:
        def __init__(self, spec: SubagentSpec) -> None:
            self.spec = spec

        async def run(self) -> SubagentResult:
            ws_str = self.spec.metadata.get("workspace_cwd")
            if ws_str:
                (Path(ws_str) / "main.py").write_text("VALUE = 777\n", encoding="utf-8")
                return SubagentResult(
                    worker_id=self.spec.worker_id, role=self.spec.role, success=True, content="landed_777"
                )
            return SubagentResult(
                worker_id=self.spec.worker_id, role=self.spec.role, success=False, content="", error="plain fail"
            )

    drv_def = DagSwarmDriver(board=board_def, workspace_root=repo)
    drv_noroot = DagSwarmDriver(board=board_noroot, workspace_root=None)
    with patch("monika.application.analysis.subagent.spawner_worker.SubagentWorker", _FakeDagWorker):
        out_def = await drv_def.run([DagNodeSpec("t_def", "Default Worker", "update main.py")])
        out_noroot = await drv_noroot.run([DagNodeSpec("t_nr", "No Root", "run without worktree")])
    assert out_def.completed is True and out_noroot.completed is False
    assert (repo / "main.py").read_text(encoding="utf-8") == "VALUE = 777\n"
    board_def.close()
    board_noroot.close()

    # 5. CancelledError cleanup propagates cleanly (both with and without in_flight tasks)
    board_can = SharedTaskBoard(db_path=tmp_path / "can.db", session_id="s5", team_id="t5")

    async def _slow_exec(_task, _wid: str) -> tuple[bool, str]:
        await asyncio.sleep(5.0)
        return True, "never"

    drv_can = DagSwarmDriver(board=board_can, executor_fn=_slow_exec)
    task_run = asyncio.create_task(drv_can.run([DagNodeSpec("t_slow", "Slow", "sleep")]))
    await asyncio.sleep(0.03)
    task_run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task_run

    with patch.object(board_can, "alist_tasks", AsyncMock(side_effect=asyncio.CancelledError())):
        with pytest.raises(asyncio.CancelledError):
            await drv_can.run()
    board_can.close()
