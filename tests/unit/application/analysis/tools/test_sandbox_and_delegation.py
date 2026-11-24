# ==============================================================================
# File: tests/analysis/tools/test_phase3_sandbox_and_delegation.py
# Description: Unit tests for Tier3 persistent Docker sandbox and Subagent delegation tool
# ==============================================================================

import asyncio
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from monika.application.analysis.tools.environments.tier3_docker import (
    Tier3DockerEnvironment,
    Tier3DockerContainerEnvironment,
)
from monika.application.analysis.tools.domain.delegate_tool import (
    handle_delegate_task,
    DelegateTaskInput,
    _ACTIVE_SUBAGENTS,
)


@pytest.mark.asyncio
async def test_tier3_docker_persistent_container_logic():
    mock_fallback = MagicMock()
    mock_fallback.run_command = AsyncMock(return_value=MagicMock(exit_code=0, stdout="fallback_ok", stderr=""))

    # Default Zero-Trust contract: allow_fallback=False fails closed when Docker CLI is absent
    env_closed = Tier3DockerEnvironment(fallback_tier=mock_fallback)
    assert Tier3DockerContainerEnvironment is Tier3DockerEnvironment
    with patch.object(env_closed, "is_available", return_value=False):
        res_closed = await env_closed.run_command("echo 123", session_id="test_sess_closed")
        assert res_closed.exit_code == -1
        assert "disabled" in res_closed.stderr.lower()
        mock_fallback.run_command.assert_not_awaited()

    # Explicit opt-in allow_fallback=True falls back when CLI or pre-flight daemon probe is unavailable
    env = Tier3DockerEnvironment(fallback_tier=mock_fallback, allow_fallback=True)
    with patch.object(env, "is_available", return_value=False):
        res = await env.run_command("echo 123", session_id="test_sess_1")
        assert res.stdout == "fallback_ok"
        mock_fallback.run_command.assert_awaited_once()

    # Container stderr containing daemon-like error text MUST NEVER trigger host fallback
    mock_fallback.run_command.reset_mock()
    env._backend._docker_bin = "docker"
    with patch.object(env, "is_available", return_value=True):
        with patch("asyncio.create_subprocess_exec") as mock_exec:

            def _make_wait_proc(rc: int = 0):
                p = MagicMock()
                p.returncode = rc
                p.wait = AsyncMock(return_value=rc)
                p.communicate = AsyncMock(return_value=(b"", b""))
                return p

            def _make_stream_proc(out: bytes, err: bytes, rc: int = 0):
                p = MagicMock()
                p.returncode = rc
                p.stdout = MagicMock()
                p.stdout.read = AsyncMock(side_effect=[out, b""])
                p.stderr = MagicMock()
                p.stderr.read = AsyncMock(side_effect=[err, b""])
                p.wait = AsyncMock(return_value=rc)
                return p

            mock_exec.side_effect = [
                _make_wait_proc(0),  # aexecute -> aprobe_daemon
                _make_wait_proc(0),  # get_or_create -> aprobe_daemon
                _make_wait_proc(0),  # get_or_create -> rm -f
                _make_wait_proc(0),  # get_or_create -> docker run -d
                _make_stream_proc(b"", b"Cannot connect to the Docker daemon\n", rc=1),
            ]
            spoof_res = await env.run_command("echo spoof", session_id="session_spoof")
            assert spoof_res.exit_code == 1
            mock_fallback.run_command.assert_not_awaited()

    # Hardened container execution & cleanup delegation
    env._active_containers.clear()
    with patch.object(env, "is_available", return_value=True):
        with patch("asyncio.create_subprocess_exec") as mock_exec:

            def _make_wait_proc2(rc: int = 0):
                p = MagicMock()
                p.returncode = rc
                p.wait = AsyncMock(return_value=rc)
                p.communicate = AsyncMock(return_value=(b"container_id_123\n", b""))
                return p

            def _make_exec_proc(out: bytes, rc: int = 0):
                p = MagicMock()
                p.returncode = rc
                p.stdout = MagicMock()
                p.stdout.read = AsyncMock(side_effect=[out, b""])
                p.stderr = MagicMock()
                p.stderr.read = AsyncMock(side_effect=[b""])
                p.wait = AsyncMock(return_value=rc)
                return p

            mock_exec.side_effect = [
                _make_wait_proc2(0),  # aexecute -> aprobe_daemon
                _make_wait_proc2(0),  # get_or_create -> aprobe_daemon
                _make_wait_proc2(0),  # get_or_create -> rm -f
                _make_wait_proc2(0),  # get_or_create -> docker run -d
                _make_exec_proc(b"result_inside_container\n", rc=0),
                _make_wait_proc2(0),  # stop_container -> rm -f
            ]

            outcome = await env.run_command("python test.py", session_id="session_alpha")
            assert outcome.exit_code == 0
            assert "result_inside_container" in outcome.stdout
            assert "session_alpha" in env._active_containers
            # Verify hardened Docker flags were passed to run -d
            run_args = mock_exec.call_args_list[3][0]
            assert "--network=none" in run_args
            assert "--read-only" in run_args
            assert "--cap-drop=ALL" in run_args
            assert "--security-opt=no-new-privileges:true" in run_args

            await env.stop_container("session_alpha")
            assert "session_alpha" not in env._active_containers
            env.cleanup()


@pytest.mark.asyncio
async def test_delegate_tool_lifecycle():
    from monika.application.analysis.subagent.spawner_models import SubagentResult
    from monika.application.analysis.tools.domain.delegate_tool import SubagentWorker

    _ACTIVE_SUBAGENTS.clear()

    async def _fake_worker_run(self):
        return SubagentResult(
            worker_id=self.spec.worker_id,
            role=self.spec.role,
            success=True,
            content="EURUSD trend momentum audited (mocked LLM boundary).",
        )

    # 1. Spawn a subagent (mock SubagentWorker.run to prevent live LLM calls when .env keys exist)
    spawn_input = DelegateTaskInput(
        task="Audit EURUSD trend momentum",
        role="quant_researcher",
        action="spawn",
        isolated_worktree=False,
    )
    with patch.object(SubagentWorker, "run", _fake_worker_run):
        spawn_res = await handle_delegate_task(spawn_input)
    assert "[SUBAGENT EXECUTION COMPLETE]" in spawn_res
    assert "Role: quant_researcher" in spawn_res

    # Extract subagent ID
    sub_id = None
    for line in spawn_res.splitlines():
        if line.startswith("Subagent ID:"):
            sub_id = line.split(":", 1)[1].strip()
            break
    assert sub_id is not None
    assert sub_id in _ACTIVE_SUBAGENTS

    # 2. List subagents
    list_input = DelegateTaskInput(
        task="",
        action="list",
    )
    list_res = await handle_delegate_task(list_input)
    assert "[SUBAGENT REGISTRY" in list_res
    assert sub_id in list_res

    # 3. Status check
    status_input = DelegateTaskInput(
        task="",
        action="status",
        subagent_id=sub_id,
    )
    status_res = await handle_delegate_task(status_input)
    assert "[SUBAGENT STATUS]" in status_res
    assert f"ID: {sub_id}" in status_res

    # 4. Steer subagent
    steer_input = DelegateTaskInput(
        task="Focus on 4H support levels",
        action="steer",
        subagent_id=sub_id,
        steer_message="Focus on 4H support levels",
    )
    steer_res = await handle_delegate_task(steer_input)
    assert "[SUBAGENT STEERED]" in steer_res
    assert "Focus on 4H support levels" in steer_res

    # 5. Cancel subagent
    cancel_input = DelegateTaskInput(
        task="",
        action="cancel",
        subagent_id=sub_id,
    )
    cancel_res = await handle_delegate_task(cancel_input)
    assert "[SUBAGENT CANCELLED]" in cancel_res
    assert _ACTIVE_SUBAGENTS[sub_id]["status"] == "cancelled"
