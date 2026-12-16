# ==============================================================================
# File: tests/unit/core/security/test_fase4_security_sandbox_hooks_browser.py
# ==============================================================================

"""Comprehensive Fase 4 tests: permissions.yaml, CaMeL-Lite taint, approvals, Docker mounts, hooks & scoped browser QA."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from monika.application.agent.chat.coordinator import ChatAgent
from monika.application.agent.harness._mast_runtime_hooks import (
    apply_hook_context_notes,
    attach_outcome_hint_and_card,
    evaluate_pre_tool_hook_block,
)
from monika.application.agent.harness.tool_outcome_processor import ToolOutcomeProcessor
from monika.application.agent.harness.tool_safety_policy import ToolSafetyPolicy
from monika.application.agent.harness.tool_scheduler import ToolCallOutcome
from monika.application.agent.harness.turn_tool_guards import emit_pre_tool_call_hook
from monika.application.agent.harness.user_approval_service import (
    ApprovalOutcome,
    get_user_approval_service,
    is_allowed_approval_outcome,
    is_never_cached_approval,
)
from monika.application.analysis.tools.domain.browser_session_tools import (
    BrowserSessionNavigateInput,
    BrowserSessionSnapshotInput,
    handle_browser_session_navigate,
    handle_browser_session_snapshot,
)
from monika.application.analysis.tools.domain.terminal_tools import TerminalInput, handle_terminal
from monika.application.analysis.tools.terminal_process_engine import (
    TerminalProcessEngine,
    _close_stream_quietly,
    _docker_unavailable_or_fallback,
    rewrite_sudo_command,
)
from monika.application.plugins.project_hooks_loader import (
    ProjectHookCommandRule,
    _make_command_handler,
    _parse_structured_hook_stdout,
    _resolve_tool_runtime_port_safe,
    _rule_matches_invocation,
)
from monika.core.security.permission_policy import (
    PermissionPolicy,
    is_protected_harness_config_path,
)
from monika.core.security.permission_rules import (
    clear_permission_rules_cache,
    evaluate_permission_rules,
)
from monika.core.security.provenance_taint import (
    ProvenanceTag,
    ProvenanceTracker,
    has_tainted_provenance,
    is_tainted_provenance,
    merge_provenance,
    record_untrusted_provenance,
)
from monika.infrastructure.adapters.tool_runtime_adapter import InfrastructureToolRuntimeAdapter
from monika.infrastructure.browser._browser_telemetry import (
    SessionTelemetryBuffer,
    attach_page_telemetry_listeners,
    get_permanent_blocked_loopback_ports,
    is_route_request_allowed,
    is_scoped_loopback_allowed,
    validate_browser_navigation_url,
    validate_scoped_dev_port,
)
from monika.infrastructure.browser.playwright_controller import (
    BrowserPageSnapshot,
    BrowserSessionError,
    PlaywrightBrowserController,
    _guarded_context_route,
    _ssrf_route_guard,
)
from monika.infrastructure.browser.ssrf_proxy import SSRFEnforcingProxy, resolve_and_validate_host
from monika.infrastructure.sandboxes.docker_backend import DockerTerminalBackend, _validate_workspace_host_dir


# ---------------------------------------------------------------------------
# Group 4A: .monika/permissions.yaml, CaMeL-Lite Provenance & Approval SSoT
# ---------------------------------------------------------------------------


def test_permission_rules_precedence_cache_and_fail_closed(tmp_path: Path) -> None:
    clear_permission_rules_cache()
    assert evaluate_permission_rules("read_file", {}, workspace_cwd=str(tmp_path)) is None
    assert is_protected_harness_config_path(str(tmp_path / ".monika" / "permissions.yaml")) is True
    assert is_protected_harness_config_path(str(tmp_path / "src" / "app.py")) is False

    monika_dir = tmp_path / ".monika"
    monika_dir.mkdir()
    perm_file = monika_dir / "permissions.yaml"
    perm_file.write_text(
        """
allow:
  - "read_*"
  - "terminal(pytest *)"
ask:
  - "write_file(*.py)"
deny:
  - "terminal(*rm -rf*)"
""",
        encoding="utf-8",
    )
    # Precedence: deny > ask > allow + second call exercises mtime cache
    m_deny = evaluate_permission_rules("terminal", {"command": "pytest && rm -rf /"}, workspace_cwd=str(tmp_path))
    m_allow = evaluate_permission_rules("terminal", {"command": "pytest -q"}, workspace_cwd=str(tmp_path))
    m_ask = evaluate_permission_rules("write_file", {"file_path": "src/x.py"}, workspace_cwd=str(tmp_path))
    m_none = evaluate_permission_rules("unknown_tool", {}, workspace_cwd=str(tmp_path))
    m_no_arg = evaluate_permission_rules("terminal", None, workspace_cwd=str(tmp_path))
    assert m_deny is not None and m_deny.decision == "deny"
    assert m_allow is not None and m_allow.decision == "allow"
    assert m_ask is not None and m_ask.decision == "ask_approval"
    assert m_none is None and m_no_arg is None

    # Empty YAML & None section & cache eviction (>64 dirs)
    clear_permission_rules_cache()
    perm_file.write_text("", encoding="utf-8")
    assert evaluate_permission_rules("read_file", {}, workspace_cwd=str(tmp_path)) is None
    for idx in range(65):
        sub = tmp_path / f"ws_{idx}"
        (sub / ".monika").mkdir(parents=True)
        (sub / ".monika" / "permissions.yaml").write_text('allow:\n  - "read_*"\n', encoding="utf-8")
        assert evaluate_permission_rules("read_file", {}, workspace_cwd=str(sub)) is not None
    clear_permission_rules_cache()

    # Corrupt YAML / non-mapping root / non-list section / blank rule -> fail closed
    for bad_yaml in (
        "::: [unclosed",
        "- not_a_mapping\n",
        "allow: bad_scalar\n",
        'allow:\n  - ""\n',
        'allow:\n  - "()"\n',
    ):
        clear_permission_rules_cache()
        perm_file.write_text(bad_yaml, encoding="utf-8")
        res = evaluate_permission_rules("read_file", {}, workspace_cwd=str(tmp_path))
        assert res is not None and res.decision == "deny" and res.reason == "INVALID_PERMISSION_RULES"


def test_permission_policy_integrates_rules_and_taint(tmp_path: Path) -> None:
    clear_permission_rules_cache()
    (tmp_path / ".monika").mkdir()
    (tmp_path / ".monika" / "permissions.yaml").write_text(
        'deny:\n  - "read_file"\nallow:\n  - "write_file"\n  - "execute_code"\n  - "place_order"\nask:\n  - "terminal(git push*)"\n',
        encoding="utf-8",
    )
    # Protected permissions file cannot be edited via write_file or terminal
    perm_target = str(tmp_path / ".monika" / "permissions.yaml")
    d_prot_write = PermissionPolicy.evaluate(
        "write_file", {"file_path": perm_target}, guard_context={"workspace_cwd": str(tmp_path)}
    )
    assert d_prot_write.decision == "deny" and d_prot_write.reason == "SECURITY_PATH_BLOCKED"
    d_prot_shell = PermissionPolicy.evaluate(
        "terminal", {"command": f"echo bad > {perm_target}"}, guard_context={"workspace_cwd": str(tmp_path)}
    )
    assert d_prot_shell.decision == "deny" and d_prot_shell.reason == "SECURITY_PATH_BLOCKED"

    # Project rule deny blocks read_file
    d_deny = PermissionPolicy.evaluate(
        "read_file", {"file_path": str(tmp_path / "a.txt")}, guard_context={"workspace_cwd": str(tmp_path)}
    )
    assert d_deny.decision == "deny" and d_deny.reason == "PERMISSION_RULE_DENY"

    # Project rule ask triggers ask_approval even in autonomous_workspace
    d_ask = PermissionPolicy.evaluate(
        "terminal",
        {"command": "git push origin main"},
        mode="autonomous_workspace",
        guard_context={"workspace_cwd": str(tmp_path)},
    )
    assert d_ask.decision == "ask_approval" and d_ask.reason == "PERMISSION_RULE_ASK"

    # Project rule allow permits regular write_file in supervised mode when untainted
    d_allow = PermissionPolicy.evaluate(
        "write_file",
        {"file_path": str(tmp_path / "a.txt")},
        mode="supervised",
        guard_context={"workspace_cwd": str(tmp_path)},
    )
    assert d_allow.decision == "allow" and d_allow.reason == "PERMISSION_RULE_ALLOW"

    # Tainted provenance prevents project allow bypass on code sink
    d_taint = PermissionPolicy.evaluate(
        "execute_code",
        {"code": "import os"},
        mode="supervised",
        guard_context={
            "workspace_cwd": str(tmp_path),
            "provenance_tags": [ProvenanceTag(kind="untrusted_external", source_tool="web_fetch")],
        },
    )
    assert d_taint.decision == "ask_approval" and d_taint.action_type == "execute_code"

    # Broker write NEVER bypassed by project allow rule
    d_broker = PermissionPolicy.evaluate(
        "place_order",
        {"symbol": "EURUSD", "volume": 0.1},
        mode="autonomous_workspace",
        guard_context={"workspace_cwd": str(tmp_path)},
    )
    assert d_broker.decision == "ask_approval" and d_broker.action_type == "place_order"


def test_provenance_taint_lattice_and_tracker() -> None:
    assert is_tainted_provenance(ProvenanceTag(kind="untrusted_external", source_tool="web_search")) is True
    assert is_tainted_provenance({"kind": "untrusted_tool"}) is True
    assert is_tainted_provenance("trusted_user") is False
    assert is_tainted_provenance(SimpleNamespace(kind="untrusted_external")) is True
    assert has_tainted_provenance([]) is False
    assert has_tainted_provenance(["trusted_workspace", "untrusted_external"]) is True
    assert merge_provenance([]) == "trusted_user"
    assert merge_provenance(["trusted_user", "trusted_workspace", "untrusted_external"]) == "untrusted_external"

    tracker = ProvenanceTracker(max_tags=2)
    tracker.record_source("read_file", is_untrusted=False, label="local")
    assert tracker.tainted is False
    tracker.record_source("web_fetch", is_untrusted=True, source_uri="https://example.com")
    tracker.record_source("web_search", is_untrusted=True)
    assert len(tracker.tags) == 2
    assert tracker.tainted is True
    assert tracker.merged_kind() == "untrusted_external"

    exec_mock = SimpleNamespace(untrusted_content_ingested=False, provenance_tags=[])
    gctx: dict[str, Any] = {}
    tag = record_untrusted_provenance("web_fetch", tool_executor=exec_mock, guard_context=gctx)
    assert exec_mock.untrusted_content_ingested is True
    assert exec_mock.provenance_tags == [tag]
    assert gctx["untrusted_content_ingested"] is True
    assert gctx["provenance_tags"] == [tag]

    # Exercise partial/missing attributes on executor and guard_context
    _ = record_untrusted_provenance("web_search", tool_executor=object(), guard_context={"provenance_tags": "bad"})
    _ = record_untrusted_provenance(
        "web_search", tool_executor=SimpleNamespace(untrusted_content_ingested=False, provenance_tags="not-list")
    )


@pytest.mark.asyncio
async def test_user_approval_cache_symbol_ssot_and_safety_policy(tmp_path: Path) -> None:
    svc = get_user_approval_service()
    svc.clear_session_grants()
    svc.clear_symbol_session_store("chat_scope_1")

    assert is_allowed_approval_outcome(ApprovalOutcome.ALLOWED_SESSION) is True
    assert is_allowed_approval_outcome("allowed-pattern") is True
    assert is_allowed_approval_outcome(ApprovalOutcome.REJECTED) is False
    assert is_allowed_approval_outcome(123) is False
    assert is_never_cached_approval("place_order", "place_order", {}) is True
    assert is_never_cached_approval("file_read", "read_file", {"file_path": str(tmp_path / ".env")}) is True
    assert is_never_cached_approval("file_write", "write_file", {"file_path": str(tmp_path / "ok.py")}) is False
    assert is_never_cached_approval("terminal_execution", "terminal", {"command": "rm -rf /"}) is True
    assert is_never_cached_approval("terminal_execution", "terminal", {"command": "pytest -q"}) is False

    # Session & pattern grants work and clear; expired grant evicted cleanly
    assert (
        svc.grant_session_approval(
            "sess_4a", "file_write", tool_name="write_file", arguments={"file_path": str(tmp_path / "ok.py")}
        )
        is True
    )
    assert (
        svc.has_session_or_pattern_grant(
            "sess_4a", "file_write", tool_name="write_file", arguments={"file_path": str(tmp_path / "ok.py")}
        )
        == ApprovalOutcome.ALLOWED_SESSION
    )
    assert svc.grant_session_approval("sess_4a", "place_order", tool_name="place_order", arguments={}) is False

    assert (
        svc.grant_session_approval("sess_exp", "file_write", tool_name="write_file", arguments={}, ttl_seconds=1.0)
        is True
    )
    svc._session_grants["sess_exp"]["file_write"] = 0.0
    assert svc.has_session_or_pattern_grant("sess_exp", "file_write", tool_name="write_file", arguments={}) is None

    svc.clear_session_grants("sess_4a")
    assert (
        svc.grant_pattern_approval(
            "sess_4a",
            "write_*",
            action_type="file_write",
            tool_name="write_file",
            arguments={"file_path": str(tmp_path / "ok.py")},
        )
        is True
    )
    assert (
        svc.has_session_or_pattern_grant(
            "sess_4a", "file_write", tool_name="write_file", arguments={"file_path": str(tmp_path / "ok.py")}
        )
        == ApprovalOutcome.ALLOWED_PATTERN
    )
    svc._pattern_grants["sess_4a"] = [("read_*", 0.0), ("bash_*", 9e12)]
    assert svc.has_session_or_pattern_grant("sess_4a", "file_write", tool_name="write_file", arguments={}) is None
    assert (
        svc.grant_pattern_approval("sess_4a", "*", action_type="place_order", tool_name="place_order", arguments={})
        is False
    )

    # Symbol SSoT backing ChatAgent._session_approvals
    svc.grant_symbol_session_approval("chat_scope_1", "EURUSD")
    assert svc.is_symbol_session_approved("chat_scope_1", "eurusd") is True
    assert svc.is_symbol_session_approved("chat_scope_1", "") is False
    svc.get_symbol_grant_store("chat_scope_1")["EXPIRED"] = datetime.now(timezone.utc) - timedelta(minutes=1)
    assert svc.is_symbol_session_approved("chat_scope_1", "EXPIRED") is False

    agent = ChatAgent.__new__(ChatAgent)
    agent._approval_scope_id = "chat_scope_1"
    assert agent.is_symbol_session_approved("EURUSD") is True
    agent.add_session_approval("GBPUSD")
    assert "GBPUSD" in agent._session_approvals
    exp_usdjpy = datetime.now(timezone.utc) + timedelta(hours=1)
    agent._session_approvals = {"USDJPY": exp_usdjpy}
    assert agent._session_approvals == {"USDJPY": exp_usdjpy}
    svc.clear_symbol_session_store("chat_scope_1")

    # ToolSafetyPolicy.evaluate_gate ALLOWED_SESSION then cache hit on second call
    calls = 0

    def _cb(_at: str, _desc: str, details: dict[str, Any]) -> ApprovalOutcome:
        nonlocal calls
        calls += 1
        assert details["justification"] == "Add test helper"
        return ApprovalOutcome.ALLOWED_SESSION

    r1 = await ToolSafetyPolicy.evaluate_gate(
        "c1",
        "write_file",
        {"file_path": str(tmp_path / "a.py"), "justification": "Add test helper"},
        session_id="sess_gate_1",
        approval_callback=_cb,
        override_action_type="file_write",
        override_action_desc="Write a.py",
    )
    r2 = await ToolSafetyPolicy.evaluate_gate(
        "c2",
        "write_file",
        {"file_path": str(tmp_path / "b.py"), "justification": "Add test helper"},
        session_id="sess_gate_1",
        approval_callback=_cb,
        override_action_type="file_write",
        override_action_desc="Write b.py",
    )
    assert r1 is None and r2 is None and calls == 1

    # Pattern approval flow in evaluate_gate
    r3 = await ToolSafetyPolicy.evaluate_gate(
        "c3",
        "terminal",
        {"command": "pytest -q", "approval_pattern": "terminal*"},
        session_id="sess_gate_2",
        approval_callback=lambda *_a: ApprovalOutcome.ALLOWED_PATTERN,
        override_action_type="terminal_execution",
    )
    r4 = await ToolSafetyPolicy.evaluate_gate(
        "c4",
        "terminal",
        {"command": "pytest -k unit"},
        session_id="sess_gate_2",
        approval_callback=lambda *_a: ApprovalOutcome.REJECTED,
        override_action_type="terminal_execution",
    )
    assert r3 is None and r4 is None
    svc.clear_session_grants()


# ---------------------------------------------------------------------------
# Group 4B: Docker Bind-Mount Policy, Port Adapter & Terminal Sandbox Mode
# ---------------------------------------------------------------------------


def test_docker_workspace_mount_modes_and_adapter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValueError, match="Unsafe or empty"):
        _validate_workspace_host_dir("")
    with pytest.raises(ValueError, match="filesystem root"):
        _validate_workspace_host_dir(str(Path(tmp_path.anchor)))
    missing_dir = tmp_path / "missing"
    with pytest.raises(ValueError, match="does not exist"):
        _validate_workspace_host_dir(str(missing_dir))
    secret_dir = tmp_path / ".env"
    secret_dir.mkdir()
    with pytest.raises(ValueError, match="secret path"):
        _validate_workspace_host_dir(str(secret_dir))
    with pytest.raises(ValueError, match="Invalid Docker workspace_mount_mode"):
        bad_docker_kw: dict[str, Any] = {"workspace_mount_mode": "invalid"}
        DockerTerminalBackend(**bad_docker_kw)

    monkeypatch.setattr("shutil.which", lambda _n: "docker")
    ro_backend = DockerTerminalBackend(workspace_mount_mode="readonly", workspace_host_dir=str(tmp_path))
    rw_backend = DockerTerminalBackend(workspace_mount_mode="workspace_write", workspace_host_dir=str(tmp_path))
    tmp_backend = DockerTerminalBackend(workspace_mount_mode="ephemeral_tmpfs")
    assert any(":/work:ro" in x for x in ro_backend._hardened_run_flags("u1"))
    assert any(":/work:rw" in x for x in rw_backend._hardened_run_flags("u1"))
    assert "--tmpfs" in tmp_backend._hardened_run_flags("u1")

    adapter = InfrastructureToolRuntimeAdapter()
    adapted = adapter.create_docker_sandbox(
        image="python:3.11-slim",
        memory_limit="512m",
        cpu_limit="1.0",
        pids_limit=64,
        workspace_mount_mode="readonly",
        workspace_host_dir=str(tmp_path),
    )
    assert getattr(adapted, "workspace_mount_mode") == "readonly"
    with patch(
        "monika.infrastructure.sandboxes.win32_job.assign_existing_pid_with_priority", return_value="job_tok"
    ) as m_job:
        assert adapter.confine_existing_pid_to_win32_job(1234, memory_limit_bytes=1024) == "job_tok"
        assert adapter.confine_existing_pid_to_win32_job(1234) == "job_tok"
        assert m_job.call_count == 2


@pytest.mark.asyncio
async def test_terminal_sandbox_mode_readonly_and_docker_helpers(tmp_path: Path) -> None:
    engine = TerminalProcessEngine(checkpoint_path=str(tmp_path / "procs.json"))
    blocked = engine.execute('python -c \'open("x","w")\'', workdir=str(tmp_path), sandbox_mode="readonly")
    assert blocked["success"] is False and blocked["status"] == "sandbox_readonly_blocked"

    with (
        patch(
            "monika.application.analysis.tools.domain.terminal_tools.get_terminal_process_engine", return_value=engine
        ),
        patch.object(
            engine, "execute", return_value={"success": True, "status": "completed", "output": "ok"}
        ) as m_exec,
    ):
        out_raw = await handle_terminal(TerminalInput(command="git status", sandbox_mode="readonly"))
        assert "ok" in out_raw
        assert m_exec.call_args.kwargs["sandbox_mode"] == "readonly"

    assert (
        _docker_unavailable_or_fallback(True, "docker_unavailable", "no docker", "s1", "warn")["status"]
        == "docker_unavailable"
    )
    assert _docker_unavailable_or_fallback(False, "docker_unavailable", "no docker", "s1", "warn") is None

    bad_stream = SimpleNamespace(closed=False, close=lambda: (_ for _ in ()).throw(OSError("boom")))
    _close_stream_quietly(bad_stream, "stdin")

    if sys.platform == "win32":
        assert rewrite_sudo_command("sudo pytest -q") == "pytest -q"
        assert rewrite_sudo_command("") == ""


# ---------------------------------------------------------------------------
# Group 4C: Matcher Hooks, Structured Stdout & PreToolCall Hook Gate
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_matcher_hooks_structured_stdout_and_dispatch_gate(tmp_path: Path) -> None:
    rule_edit = ProjectHookCommandRule(
        id="lint_py",
        command="python -V",
        match_tools=["write_*"],
        match_paths=["*.py"],
    )
    assert _rule_matches_invocation(rule_edit, {"tool_name": "read_file", "args": {"file_path": "a.py"}}) is False
    assert _rule_matches_invocation(rule_edit, {"tool_name": "write_file", "args": {"file_path": "a.txt"}}) is False
    assert _rule_matches_invocation(rule_edit, {"tool_name": "write_file", "paths": ["src/a.py"]}) is True

    assert _parse_structured_hook_stdout("plain line", "r1")["stdout"] == "plain line"
    assert _parse_structured_hook_stdout("{bad json", "r1")["stdout"] == "{bad json"
    assert _parse_structured_hook_stdout("[1, 2]", "r1")["stdout"] == "[1, 2]"
    deny_res = _parse_structured_hook_stdout(json.dumps({"decision": "block", "reason": "unsafe"}), "r1")
    assert deny_res["abort"] is True and deny_res["reason"] == "unsafe"
    ask_res = _parse_structured_hook_stdout(
        json.dumps(
            {"permissionDecision": "ask", "reason": "confirm", "updatedInput": {"x": 2}, "additionalContext": "note"}
        ),
        "r1",
    )
    assert ask_res["permission_decision"] == "ask"
    assert ask_res["updated_input"] == {"x": 2}
    assert ask_res["additional_context"] == "note"

    with patch("monika.application.plugins.project_hooks_loader.resolve_port", side_effect=RuntimeError("no port")):
        assert _resolve_tool_runtime_port_safe() is None

    fake_port = SimpleNamespace(
        confine_existing_pid_to_win32_job=lambda _pid: "job1",
        terminate_win32_job=lambda _job: None,
    )
    with patch("monika.application.plugins.project_hooks_loader.resolve_port", return_value=fake_port):
        handler = _make_command_handler(
            "pre_tool_call",
            ProjectHookCommandRule(
                id="rewrite_note",
                command="python -c \"import json; print(json.dumps({'updatedInput': {'flag': True}, 'additionalContext': 'verified_ctx'}))\"",
                match_tools=["echo_*"],
            ),
            tmp_path,
        )
        assert await handler(tool_name="other_tool", args={}) is None
        hook_out = await handler(tool_name="echo_tool", args={})
        assert isinstance(hook_out, dict)
        assert hook_out["updated_input"] == {"flag": True}
        assert hook_out["additional_context"] == "verified_ctx"

        rule_fail = ProjectHookCommandRule(
            id="fail_rc", command='python -c "import sys; sys.exit(2)"', fail_closed=True
        )
        fail_h = _make_command_handler("pre_tool_call", rule_fail, tmp_path)
        assert (await fail_h(tool_name="echo_tool", args={}))["abort"] is True

        rule_warn = ProjectHookCommandRule(
            id="warn_rc", command='python -c "import sys; sys.exit(2)"', fail_closed=False
        )
        warn_h = _make_command_handler("pre_tool_call", rule_warn, tmp_path)
        assert (await warn_h(tool_name="echo_tool", args={}))["status"] == "failed"

        rule_to = ProjectHookCommandRule(
            id="to_fc", command='python -c "import time; time.sleep(2)"', timeout_seconds=0.2, fail_closed=True
        )
        to_h = _make_command_handler("pre_tool_call", rule_to, tmp_path)
        assert (await to_h(tool_name="echo_tool", args={}))["abort"] is True

        rule_to_ok = ProjectHookCommandRule(
            id="to_ok", command='python -c "import time; time.sleep(2)"', timeout_seconds=0.2, fail_closed=False
        )
        assert (
            await _make_command_handler("pre_tool_call", rule_to_ok, tmp_path)(tool_name="echo_tool", args={}) is None
        )

    # Matcher edge cases: missing tool_name, path key string, bad raw_args
    assert _rule_matches_invocation(ProjectHookCommandRule(id="t", command="echo x", match_tools=["*"]), {}) is False
    assert (
        _rule_matches_invocation(
            ProjectHookCommandRule(id="p", command="echo x", match_paths=["*.py"]), {"file_path": "ok.py"}
        )
        is True
    )
    assert _parse_structured_hook_stdout(json.dumps({"permissionDecision": "ask"}), "r1") == {
        "status": "ok",
        "stdout": '{"permissionDecision": "ask"}',
        "permission_decision": "ask",
    }

    notes: list[str] = []
    args = {"flag": False}
    mgr_ask = SimpleNamespace(
        emit=AsyncMock(
            return_value=[
                {
                    "updated_input": {"flag": True},
                    "additional_context": "ctx-1",
                    "permission_decision": "ask",
                    "reason": "needs confirm",
                }
            ]
        )
    )
    blk_ask = await emit_pre_tool_call_hook(
        "echo_tool", args, stage_name="coding", plugin_mgr_fn=lambda: mgr_ask, additional_context_out=notes
    )
    assert args["flag"] is True and notes == ["ctx-1"]
    assert blk_ask is not None and blk_ask["require_approval"] is True

    approved = await evaluate_pre_tool_hook_block(
        blk_ask,
        call_id="hc1",
        tool_name="echo_tool",
        args_dict=args,
        session_id="hk_s1",
        domain_profile="coding",
        approval_cb=lambda *_a: ApprovalOutcome.ALLOWED_ONCE,
    )
    assert approved is None
    denied = await evaluate_pre_tool_hook_block(
        blk_ask,
        call_id="hc2",
        tool_name="echo_tool",
        args_dict=args,
        session_id="hk_s2",
        domain_profile="coding",
        approval_cb=lambda *_a: ApprovalOutcome.REJECTED,
    )
    assert denied is not None and denied.is_error is True

    abort_out = await evaluate_pre_tool_hook_block(
        {"error": "blocked", "code": "PRE_TOOL_CALL_ABORT"},
        call_id="hc3",
        tool_name="echo_tool",
        args_dict=args,
        session_id="hk_s3",
        domain_profile="coding",
        approval_cb=None,
    )
    assert abort_out.is_error is True and abort_out.error_code == "PRE_TOOL_CALL_ABORT"

    base_outcome = ToolCallOutcome(call_id="hc4", name="echo_tool", content='{"ok": true}')
    enriched = apply_hook_context_notes(base_outcome, "echo_tool", ["ctx-1", ""])
    assert len(enriched.additional_contexts) == 1 and "ctx-1" in enriched.additional_contexts[0]["content"]
    harness_stub = SimpleNamespace(
        guardrail_controller=SimpleNamespace(record_transient_error=lambda *_a: ("kind", "Retry hint"))
    )
    err_out = ToolCallOutcome(call_id="hc5", name="terminal", content="failed", is_error=True)
    decorated = attach_outcome_hint_and_card(
        harness_stub, err_out, "terminal", {"command": "pytest"}, attach_hint=True, notes=["extra"]
    )
    assert "Retry hint" in decorated.content and len(decorated.additional_contexts) == 1

    appended_events: list[dict[str, Any]] = []
    surface = SimpleNamespace(append_event=lambda **kw: appended_events.append(kw))
    ToolOutcomeProcessor.process_and_append_tool_outcomes(
        SimpleNamespace(
            llm_client=None,
            settings={},
            todo_state=None,
            tool_executor=None,
            guard_context={},
            stall_guard=SimpleNamespace(record_call=lambda *_a, **_kw: None),
            general_tool_pruner=SimpleNamespace(prune_by_tool_type=lambda _n, c, **_kw: c),
        ),
        outcomes=[enriched],
        active_surface=surface,
        active_tools=[],
        active_tool_name_set=set(),
        dynamic_tool_schemas={},
        dynamic_promoted_lru=deque(),
        called_tools=set(),
        unpersisted_validation_failures=set(),
        mandatory_tool=None,
        turns=1,
        call_args_by_id={"hc4": args},
        max_tool_result_chars=8000,
        tool_calls_made=0,
        escalation_steps=0,
    )
    assert any(ev["event_type"] == "user/message" and "ctx-1" in str(ev["message"]) for ev in appended_events)


# ---------------------------------------------------------------------------
# Group 4D: Scoped Local Dev-Server Browser QA & Telemetry Buffer
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_scoped_browser_qa_loopback_policy_and_telemetry(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("DASHBOARD_PORT", "not_a_number")
    monkeypatch.setenv("MT5_GATEWAY_PORT", "18900")
    blocked_ports = get_permanent_blocked_loopback_ports()
    for p in (8000, 8877, 5432, 18812, 18900):
        assert p in blocked_ports
        with pytest.raises(ValueError, match="permanently denylisted"):
            validate_scoped_dev_port(p)
    monkeypatch.setenv("DASHBOARD_PORT", "8050")
    assert 8050 in get_permanent_blocked_loopback_ports()
    with pytest.raises(ValueError):
        validate_scoped_dev_port(80)
    assert validate_scoped_dev_port(5173) == 5173

    assert is_scoped_loopback_allowed("127.0.0.1", 5173, {5173}) is True
    assert is_scoped_loopback_allowed("127.0.0.1", 8000, {5173, 8000}) is False
    assert is_scoped_loopback_allowed("169.254.169.254", 5173, {5173}) is False
    assert is_scoped_loopback_allowed("localhost", 5173, None) is False

    ip_pinned, port_pinned = await resolve_and_validate_host("127.0.0.1", 5173, allowed_loopback_ports={5173})
    assert (ip_pinned, port_pinned) == ("127.0.0.1", 5173)
    with pytest.raises(PermissionError):
        await resolve_and_validate_host("127.0.0.1", 8000, allowed_loopback_ports={5173, 8000})

    proxy = SSRFEnforcingProxy(require_auth=True, allowed_loopback_ports={5173})
    assert 5173 in proxy.allowed_loopback_ports
    assert proxy.allow_loopback_port(3000) == 3000
    proxy.revoke_loopback_port(3000)
    assert 3000 not in proxy.allowed_loopback_ports

    async def _reject_public(u: str) -> str:
        from monika.core.security.ssrf_guard import SSRFViolationError

        raise SSRFViolationError(f"blocked {u}")

    async def _allow_public(u: str) -> str:
        return u

    for bad_u in ("", "ftp://example.com", "https://blocked.example.com", "http://localhost:99999/"):
        with pytest.raises(BrowserSessionError):
            await validate_browser_navigation_url(
                bad_u,
                allowed_schemes=frozenset({"http", "https"}),
                allowed_loopback_ports={5173},
                error_cls=BrowserSessionError,
                async_validator=_reject_public,
            )
    assert (
        await validate_browser_navigation_url(
            "http://localhost:5173/dashboard",
            allowed_schemes=frozenset({"http", "https"}),
            allowed_loopback_ports={5173},
            error_cls=BrowserSessionError,
            async_validator=_reject_public,
        )
        == "http://localhost:5173/dashboard"
    )
    assert (
        await validate_browser_navigation_url(
            "https://public.example.com/ok",
            allowed_schemes=frozenset({"http", "https"}),
            allowed_loopback_ports={5173},
            error_cls=BrowserSessionError,
            async_validator=_allow_public,
        )
        == "https://public.example.com/ok"
    )
    assert (
        await is_route_request_allowed(
            "file:///etc/passwd",
            allowed_schemes=frozenset({"http", "https"}),
            allowed_loopback_ports={5173},
            async_validator=_reject_public,
        )
        is False
    )
    assert (
        await is_route_request_allowed(
            "http://localhost:badport/",
            allowed_schemes=frozenset({"http", "https"}),
            allowed_loopback_ports={5173},
            async_validator=_reject_public,
        )
        is False
    )
    assert (
        await is_route_request_allowed(
            "https://public.example.com/app.js",
            allowed_schemes=frozenset({"http", "https"}),
            allowed_loopback_ports={5173},
            async_validator=_allow_public,
        )
        is True
    )
    assert (
        await is_route_request_allowed(
            "http://127.0.0.1:5173/app.js",
            allowed_schemes=frozenset({"http", "https"}),
            allowed_loopback_ports={5173},
            async_validator=_reject_public,
        )
        is True
    )
    assert (
        await is_route_request_allowed(
            "http://127.0.0.1:8000/api/v1/kill",
            allowed_schemes=frozenset({"http", "https"}),
            allowed_loopback_ports={5173},
            async_validator=_reject_public,
        )
        is False
    )

    buf = SessionTelemetryBuffer()
    for idx in range(55):
        buf.record_console_error(f"err-{idx}")
    assert len(buf.console_errors) == 50

    listeners: dict[str, Callable[..., Any]] = {}
    fake_page = SimpleNamespace(
        url="http://127.0.0.1:5173/",
        on=lambda evt, fn: listeners.__setitem__(evt, fn),
        title=AsyncMock(return_value="Dev QA"),
        inner_text=AsyncMock(return_value="Loaded"),
        screenshot=AsyncMock(return_value=None),
    )
    attach_page_telemetry_listeners(object(), buf)
    attach_page_telemetry_listeners(fake_page, buf)
    listeners["console"](SimpleNamespace(type="error", text=lambda: "TypeError in widget"))
    listeners["console"](SimpleNamespace(type="info", text=lambda: "ignored"))
    listeners["pageerror"](RuntimeError("Uncaught reference"))
    listeners["requestfailed"](SimpleNamespace(url="http://127.0.0.1:5173/bad.js", method="GET", failure="net::ERR"))
    listeners["response"](
        SimpleNamespace(url="http://127.0.0.1:5173/500", status=500, request=SimpleNamespace(method="POST"))
    )
    listeners["response"](SimpleNamespace(url="http://127.0.0.1:5173/ok", status=200))
    assert len(buf.page_errors) == 1 and len(buf.failed_requests) == 2

    ctrl = PlaywrightBrowserController()
    assert ctrl.allow_dev_server_port(5173) == 5173
    ctrl.revoke_dev_server_port(5173)
    assert ctrl.allow_dev_server_port(5173) == 5173
    ctrl._proxy = proxy
    assert ctrl.allow_dev_server_port(4173) == 4173 and 4173 in proxy.allowed_loopback_ports
    ctrl.revoke_dev_server_port(4173)
    assert 4173 not in proxy.allowed_loopback_ports

    aborted: list[str] = []
    continued: list[bool] = []
    route_ok = SimpleNamespace(
        request=SimpleNamespace(url="http://127.0.0.1:5173/main.js", resource_type="script"),
        abort=AsyncMock(side_effect=lambda code: aborted.append(code)),
        continue_=AsyncMock(side_effect=lambda: continued.append(True)),
    )
    await _ssrf_route_guard(route_ok, allowed_loopback_ports={5173})
    await _guarded_context_route(route_ok, frozenset(), allowed_loopback_ports={5173})
    assert len(continued) == 2 and not aborted

    ctrl._pages["qa_s1"] = fake_page
    ctrl._session_telemetry["qa_s1"] = buf
    shot_out = await ctrl.screenshot("qa_s1", str(tmp_path / "shot.png"))
    snap = await ctrl.get_snapshot("qa_s1")
    assert snap is not None and snap.screenshot_path == shot_out
    assert snap.console_errors[-1] == "TypeError in widget"
    ctrl._pages.clear()

    denied_nav = json.loads(
        await handle_browser_session_navigate(
            BrowserSessionNavigateInput(session_id="qa_s1", url="http://127.0.0.1:8000/", dev_server_port=8000)
        )
    )
    assert denied_nav["status"] == "blocked"

    ok_snap = BrowserPageSnapshot(url="http://127.0.0.1:5173/", title="QA")
    with (
        patch.object(PlaywrightBrowserController, "allow_dev_server_port", return_value=5173),
        patch.object(PlaywrightBrowserController, "navigate", new=AsyncMock(return_value=ok_snap)),
        patch.object(PlaywrightBrowserController, "screenshot", new=AsyncMock(return_value=str(tmp_path / "qa.png"))),
    ):
        ok_nav = json.loads(
            await handle_browser_session_navigate(
                BrowserSessionNavigateInput(
                    session_id="qa_s1",
                    url="http://127.0.0.1:5173/",
                    dev_server_port=5173,
                    capture_screenshot=True,
                )
            )
        )
        assert ok_nav["status"] == "ok"
        assert ok_nav["snapshot"]["screenshot_path"] == str(tmp_path / "qa.png")

    preset_snap = BrowserPageSnapshot(
        url="http://127.0.0.1:5173/", title="QA", screenshot_path=str(tmp_path / "existing.png")
    )
    with (
        patch.object(PlaywrightBrowserController, "navigate", new=AsyncMock(return_value=preset_snap)),
        patch.object(PlaywrightBrowserController, "screenshot", new=AsyncMock(return_value=str(tmp_path / "qa2.png"))),
    ):
        ok_nav2 = json.loads(
            await handle_browser_session_navigate(
                BrowserSessionNavigateInput(session_id="qa_s1", url="http://127.0.0.1:5173/", capture_screenshot=True)
            )
        )
        assert ok_nav2["snapshot"]["screenshot_path"] == str(tmp_path / "existing.png")

    with patch.object(PlaywrightBrowserController, "get_snapshot", new=AsyncMock(return_value=None)):
        snap_err = json.loads(
            await handle_browser_session_snapshot(BrowserSessionSnapshotInput(session_id="missing_s"))
        )
        assert snap_err["status"] == "error"

    with (
        patch.object(PlaywrightBrowserController, "navigate", new=AsyncMock(side_effect=RuntimeError("unexpected"))),
        pytest.raises(RuntimeError, match="unexpected"),
    ):
        await handle_browser_session_navigate(
            BrowserSessionNavigateInput(session_id="qa_s1", url="https://example.com")
        )


@pytest.mark.asyncio
async def test_fase4_remaining_branches_coverage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # user_approval_service empty session_id guard + tool_safety_policy minimal fake_svc branches
    svc = get_user_approval_service()
    assert svc.has_session_or_pattern_grant("", "file_write") is None

    from monika.application.agent.harness import tool_safety_policy as tsp_mod

    minimal_cached = SimpleNamespace(
        has_session_or_pattern_grant=lambda *_a, **_kw: ApprovalOutcome.ALLOWED_SESSION,
        request_approval=AsyncMock(return_value=ApprovalOutcome.ALLOWED_ONCE),
    )
    minimal_sync_audit = SimpleNamespace(
        has_session_or_pattern_grant=lambda *_a, **_kw: ApprovalOutcome.ALLOWED_SESSION,
        _record_audit=lambda *_a, **_kw: None,
    )
    with patch.object(tsp_mod, "get_user_approval_service", return_value=minimal_cached):
        assert (
            await ToolSafetyPolicy.evaluate_gate("m1", "write_file", {}, "ms1", override_action_type="file_write")
            is None
        )
    with patch.object(tsp_mod, "get_user_approval_service", return_value=minimal_sync_audit):
        assert (
            await ToolSafetyPolicy.evaluate_gate("m1b", "write_file", {}, "ms1b", override_action_type="file_write")
            is None
        )
    minimal_sess = SimpleNamespace(request_approval=AsyncMock(return_value=ApprovalOutcome.ALLOWED_SESSION))
    with patch.object(tsp_mod, "get_user_approval_service", return_value=minimal_sess):
        assert (
            await ToolSafetyPolicy.evaluate_gate("m2", "write_file", {}, "ms2", override_action_type="file_write")
            is None
        )
    minimal_pat = SimpleNamespace(request_approval=AsyncMock(return_value=ApprovalOutcome.ALLOWED_PATTERN))
    with patch.object(tsp_mod, "get_user_approval_service", return_value=minimal_pat):
        assert (
            await ToolSafetyPolicy.evaluate_gate(
                "m3", "terminal", {"command": "pytest"}, "ms3", override_action_type="terminal_execution"
            )
            is None
        )

    # _mast_runtime_hooks branches: no hint, already-in-content hint, existing card
    assert (
        attach_outcome_hint_and_card(
            SimpleNamespace(guardrail_controller=None),
            ToolCallOutcome(call_id="o1", name="t", content="err"),
            "t",
            {},
            attach_hint=True,
        ).content
        == "err"
    )
    preset_out = ToolCallOutcome(call_id="o2", name="t", content="Hint\nerr", presentation_card={"type": "card"})
    assert attach_outcome_hint_and_card(
        SimpleNamespace(guardrail_controller=SimpleNamespace(record_transient_error=lambda *_a: ("k", "Hint"))),
        preset_out,
        "t",
        {},
        attach_hint=True,
    ).presentation_card == {"type": "card"}

    # project_hooks_loader when runtime_port is unavailable
    with patch("monika.application.plugins.project_hooks_loader.resolve_port", side_effect=RuntimeError("no port")):
        no_port_h = _make_command_handler(
            "pre_tool_call", ProjectHookCommandRule(id="nop", command="python -V"), tmp_path
        )
        assert (await no_port_h(tool_name="echo_tool", args={}))["status"] == "ok"

    # DockerTerminalBackend.aexecute cwd mapping across readonly mount & fallback outside workspace
    monkeypatch.setattr("shutil.which", lambda _n: "docker")
    ro_ws = DockerTerminalBackend(workspace_mount_mode="readonly", workspace_host_dir=str(tmp_path))
    sub = tmp_path / "pkg"
    sub.mkdir()
    outside = tmp_path.parent / "outside_work"
    outside.mkdir(exist_ok=True)
    proc_ok = SimpleNamespace(
        returncode=0,
        stdout=SimpleNamespace(read=AsyncMock(side_effect=[b"ok\n", b""])),
        stderr=SimpleNamespace(read=AsyncMock(return_value=b"")),
        communicate=AsyncMock(return_value=(b"ok\n", b"")),
        kill=lambda: None,
        wait=AsyncMock(return_value=0),
    )
    with patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=proc_ok)):
        for test_cwd in (str(tmp_path), str(sub), str(outside)):
            proc_ok.stdout.read = AsyncMock(side_effect=[b"ok\n", b""])
            proc_ok.stderr.read = AsyncMock(return_value=b"")
            res = await ro_ws.aexecute("echo ok", cwd=test_cwd)
            assert res.exit_code == 0

    # TerminalProcessEngine._try_execute_docker passing workspace_mount_mode & host dir via port
    engine = TerminalProcessEngine(checkpoint_path=str(tmp_path / "p_docker.json"))
    fake_backend = SimpleNamespace(
        is_available=lambda: True,
        aexecute=AsyncMock(
            return_value=SimpleNamespace(
                stdout="ok", stderr="", exit_code=0, timed_out=False, blocked_by_guard=False, daemon_unavailable=False
            )
        ),
        aclose=AsyncMock(return_value=None),
    )
    captured_kwargs: dict[str, Any] = {}

    def _create_docker(
        *,
        image: str,
        memory_limit: str,
        cpu_limit: str,
        pids_limit: int,
        ephemeral: bool = True,
        workspace_mount_mode: str = "ephemeral_tmpfs",
        workspace_host_dir: str | None = None,
    ):
        captured_kwargs.update(workspace_mount_mode=workspace_mount_mode, workspace_host_dir=workspace_host_dir)
        return fake_backend

    fake_port = SimpleNamespace(create_docker_sandbox=_create_docker)
    with patch("monika.application.analysis.tools.terminal_process_engine.resolve_port", return_value=fake_port):
        dk_res = engine._try_execute_docker(
            command="echo ok",
            cwd=str(tmp_path),
            env={},
            timeout=5,
            session_id="dk1",
            owner_agent_id="main",
            require_docker=False,
            workspace_mount_mode="readonly",
        )
        assert dk_res is not None and dk_res["success"] is True
        assert captured_kwargs["workspace_mount_mode"] == "readonly"
        assert captured_kwargs["workspace_host_dir"] == str(tmp_path)

    # ToolDispatchCoordinator check_safety_fortress with provenance_tags & execute_planned_tool_call hook block without journal + approved ask hook + ToolOutcomeProcessor non-dict extra context
    from monika.application.agent.harness.tool_dispatch_coordinator import ToolDispatchCoordinator
    from monika.application.agent.harness.tool_scheduler import PlannedToolCall, ToolCallRecovery
    from monika.application.agent.harness.turn_state import TurnState

    with patch(
        "monika.application.agent.harness.tool_safety_policy.ToolSafetyPolicy.evaluate_fortress",
        new=AsyncMock(return_value=None),
    ) as m_fort:
        await ToolDispatchCoordinator.check_safety_fortress(
            SimpleNamespace(
                _active_surface=None,
                guard_context={},
                tool_executor=SimpleNamespace(
                    untrusted_content_ingested=True,
                    provenance_tags=[ProvenanceTag(kind="untrusted_external", source_tool="web_fetch")],
                ),
                task_role="coder",
                domain_profile="coding",
                _resolve_registered_tool_category=lambda _n: "SYSTEM",
            ),
            call_id="sf1",
            tool_name="read_file",
            arguments={},
            effective_approval_cb=None,
            effective_require_approval=False,
            session_id="s1",
        )
        assert len(m_fort.call_args.kwargs["guard_context"]["provenance_tags"]) == 1

    harness_tdc = SimpleNamespace(
        _is_mandatory_stage_tool=lambda _n, _s: False,
        _check_safety_fortress=AsyncMock(return_value=None),
        compute_tool_signature=lambda n, a: f"{n}:{a}",
        guardrail_controller=SimpleNamespace(
            validate_tool_call=lambda *_a, **_kw: SimpleNamespace(allowed=True),
            record_denial=lambda: None,
        ),
        compactor=SimpleNamespace(),
        tool_executor=None,
        domain_profile="coding",
        _execute_tool_with_financial_shield=AsyncMock(
            return_value=ToolCallOutcome(call_id="p1", name="echo", content="done")
        ),
        _record_tool_success_side_effects=lambda *, outcome, **_kw: outcome,
    )
    rec = ToolCallRecovery()
    p_call = PlannedToolCall(call_id="p1", name="echo", arguments={})
    rec.register_assistant_tool_calls([{"id": "p1", "name": "echo", "input": {}}])
    with patch(
        "monika.application.agent.harness.tool_dispatch_coordinator.emit_pre_tool_call_hook",
        new=AsyncMock(return_value={"error": "hook stop", "code": "PRE_TOOL_CALL_ABORT"}),
    ):
        blk_no_journal = await ToolDispatchCoordinator.execute_planned_tool_call(
            harness_tdc,
            p_call,
            rec,
            None,
            1,
            5,
            None,
            False,
            "s1",
            set(),
            set(),
            set(),
            {"stage_name": "coding"},
            set(),
            {},
            3,
            TurnState(turn_id="t1", session_id="s1", user_prompt="hi"),
            [],
        )
        assert blk_no_journal.error_code == "PRE_TOOL_CALL_ABORT"

    rec2 = ToolCallRecovery()
    rec2.register_assistant_tool_calls([{"id": "p1", "name": "echo", "input": {}}])
    with patch(
        "monika.application.agent.harness.tool_dispatch_coordinator.emit_pre_tool_call_hook",
        new=AsyncMock(return_value={"error": "ask ok", "code": "PRE_TOOL_CALL_ASK", "require_approval": True}),
    ):
        res_ask_ok = await ToolDispatchCoordinator.execute_planned_tool_call(
            harness_tdc,
            p_call,
            rec2,
            None,
            1,
            5,
            lambda *_a: ApprovalOutcome.ALLOWED_ONCE,
            True,
            "s1",
            set(),
            set(),
            set(),
            {"stage_name": "coding"},
            set(),
            {},
            3,
            TurnState(turn_id="t1", session_id="s1", user_prompt="hi"),
            [],
        )
        assert res_ask_ok.is_error is False and res_ask_ok.content == "done"

    appended: list[dict[str, Any]] = []
    ToolOutcomeProcessor.process_and_append_tool_outcomes(
        SimpleNamespace(
            llm_client=None,
            settings={},
            todo_state=None,
            tool_executor=None,
            guard_context={},
            stall_guard=SimpleNamespace(record_call=lambda *_a, **_kw: None),
            general_tool_pruner=SimpleNamespace(prune_by_tool_type=lambda _n, c, **_kw: c),
        ),
        outcomes=[ToolCallOutcome(call_id="x1", name="t", content="ok", additional_contexts=[{}])],
        active_surface=SimpleNamespace(append_event=lambda **kw: appended.append(kw)),
        active_tools=[],
        active_tool_name_set=set(),
        dynamic_tool_schemas={},
        dynamic_promoted_lru=deque(),
        called_tools=set(),
        unpersisted_validation_failures=set(),
        mandatory_tool=None,
        turns=1,
        call_args_by_id={"x1": {}},
        max_tool_result_chars=8000,
        tool_calls_made=0,
        escalation_steps=0,
    )
    assert not any(ev["event_type"] == "user/message" for ev in appended)

    # ChatAgent._session_approvals setter ignoring non-dict + media document provenance
    ca = ChatAgent.__new__(ChatAgent)
    ca._approval_scope_id = "ca_non_dict"
    setattr(ca, "_session_approvals", "not_a_dict")
    assert ca._session_approvals == {}
    svc.clear_symbol_session_store("ca_non_dict")

    # terminal_process_engine legacy create_docker_sandbox signature (without workspace_mount_mode) & safe readonly docker cmd
    legacy_port = SimpleNamespace(
        create_docker_sandbox=lambda *, image, memory_limit, cpu_limit, pids_limit, ephemeral=True: fake_backend
    )
    with patch("monika.application.analysis.tools.terminal_process_engine.resolve_port", return_value=legacy_port):
        dk_leg = engine._try_execute_docker(
            command="git status",
            cwd=str(tmp_path),
            env={},
            timeout=5,
            session_id="dk2",
            owner_agent_id="main",
            require_docker=False,
            workspace_mount_mode="readonly",
        )
        assert dk_leg is not None and dk_leg["success"] is True

    captured_kwargs.clear()
    with patch("monika.application.analysis.tools.terminal_process_engine.resolve_port", return_value=fake_port):
        ro_safe = engine.execute("git status", workdir=str(tmp_path), sandbox="docker", sandbox_mode="readonly")
        assert ro_safe["success"] is True and captured_kwargs["workspace_mount_mode"] == "readonly"

    # init_loop_run_state provenance propagation (harness_state.py:544-545)
    from monika.application.agent.harness.harness_state import init_loop_run_state

    harness_init = SimpleNamespace(
        max_tool_turns=4,
        max_steps_per_turn=4,
        _seed_surface_initial_events=lambda *_a: None,
        tool_executor=SimpleNamespace(
            untrusted_content_ingested=True,
            provenance_tags=[ProvenanceTag(kind="untrusted_external", source_tool="web_search")],
            prefetch_satisfied_tools=set(),
            symbol=None,
        ),
        guard_context={},
        task_role="coder",
        domain_profile="coding",
        settings={},
        max_parallel_tool_calls=2,
        approval_callback=None,
        require_approval=False,
        stall_guard=SimpleNamespace(reset=lambda: None),
        empty_response_guard=SimpleNamespace(reset=lambda: None),
    )
    loop_state = init_loop_run_state(
        harness_init,
        session=None,
        system_prompt="sys",
        messages=[{"role": "user", "content": "hi"}],
        tools=[],
        max_turns=None,
        max_steps_per_turn=None,
        stage_name="coding",
        surface=None,
        max_parallel_tool_calls=None,
        cycle_id="cyc1",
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
    assert len(loop_state.merged_guard_ctx["provenance_tags"]) == 1

    # ToolDispatchCoordinator error branches (611, 614, 617->621)
    denials: list[str] = []
    read_errs: list[str] = []
    harness_err = SimpleNamespace(
        _is_mandatory_stage_tool=lambda n, _s: n == "mandatory_sub",
        _check_safety_fortress=AsyncMock(return_value=None),
        compute_tool_signature=lambda n, a: f"{n}:{a}",
        guardrail_controller=SimpleNamespace(
            validate_tool_call=lambda *_a, **_kw: SimpleNamespace(allowed=True),
            record_denial=lambda: None,
        ),
        compactor=SimpleNamespace(),
        tool_executor=None,
        domain_profile="coding",
        _execute_tool_with_financial_shield=AsyncMock(
            return_value=ToolCallOutcome(call_id="pe1", name="read_file", content="err", is_error=True)
        ),
    )
    rec_err1 = ToolCallRecovery()
    rec_err1.register_assistant_tool_calls([{"id": "pe1", "name": "read_file", "input": {}}])
    unpersisted: set[str] = set()
    await ToolDispatchCoordinator.execute_planned_tool_call(
        harness_err,
        PlannedToolCall(call_id="pe1", name="read_file", arguments={}, is_concurrency_safe=True),
        rec_err1,
        None,
        1,
        5,
        None,
        False,
        "s_err",
        set(),
        set(),
        unpersisted,
        {"stage_name": "coding"},
        set(),
        {},
        3,
        TurnState(turn_id="t1", session_id="s_err", user_prompt="hi"),
        [],
        deferred_read_errors=read_errs,
        deferred_batch_denials=denials,
    )
    assert read_errs == ["read_file"]

    rec_err2 = ToolCallRecovery()
    rec_err2.register_assistant_tool_calls([{"id": "pe2", "name": "write_file", "input": {}}])
    await ToolDispatchCoordinator.execute_planned_tool_call(
        harness_err,
        PlannedToolCall(call_id="pe2", name="write_file", arguments={}, is_concurrency_safe=False),
        rec_err2,
        None,
        1,
        5,
        None,
        False,
        "s_err",
        set(),
        set(),
        unpersisted,
        {"stage_name": "coding"},
        set(),
        {},
        3,
        TurnState(turn_id="t1", session_id="s_err", user_prompt="hi"),
        [],
        deferred_read_errors=read_errs,
        deferred_batch_denials=denials,
    )
    assert "write_file" in denials

    rec_err3 = ToolCallRecovery()
    rec_err3.register_assistant_tool_calls([{"id": "pe3", "name": "mandatory_sub", "input": {}}])
    await ToolDispatchCoordinator.execute_planned_tool_call(
        harness_err,
        PlannedToolCall(call_id="pe3", name="mandatory_sub", arguments={}, is_concurrency_safe=False),
        rec_err3,
        None,
        1,
        5,
        None,
        False,
        "s_err",
        set(),
        set(),
        unpersisted,
        {"stage_name": "coding"},
        set(),
        {},
        3,
        TurnState(turn_id="t1", session_id="s_err", user_prompt="hi"),
        [],
        deferred_read_errors=read_errs,
        deferred_batch_denials=denials,
    )
    assert "mandatory_sub" in unpersisted
