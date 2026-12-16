"""Permanent regression & 100% branch tests for Fase 0A safety, patch, snapshot, and PTC fixes."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.agent.harness.fs_observation_policy import ObservedStateGate
from monika.application.agent.harness.pseudo_tool_parser import extract_pseudo_tool_calls
from monika.application.agent.harness.tool_dispatch_coordinator import ToolDispatchCoordinator
from monika.application.agent.harness.tool_outcome_processor import ToolOutcomeProcessor
from monika.application.agent.harness.tool_safety_policy import ToolSafetyPolicy
from monika.application.agent.harness.tool_shield_executor import ToolShieldExecutor
from monika.application.agent.harness.tool_scheduler import PlannedToolCall, ToolCallOutcome
from monika.application.agent.harness.turn_journal import TurnJournal
from monika.application.agent.harness.turn_tool_guards import (
    UNTRUSTED_EXTERNAL_TOOLS,
    check_broker_reconciliation_lock,
    check_observed_state_write,
    record_observed_state_side_effect,
)
from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
from monika.application.analysis.tools.file_patch_engine import FilePatchEngine
from monika.application.analysis.tools.kernel._ptc_sdk_executor import PTCExecutor
from monika.application.analysis.tools.tool_guardrails import ToolGuardrailController
from monika.core.primitives.workspace_snapshot import WorkspaceSnapshot
from monika.core.security.permission_policy import PermissionPolicy
from monika.core.security.terminal_guard import is_hardline_blocked_command
from monika.core.security.tool_classification import (
    is_safe_read_only_terminal,
    unwrap_deferred_tool_call,
)


def test_unwrap_deferred_tool_call_contracts() -> None:
    assert unwrap_deferred_tool_call("read_file", {"path": "a.py"}) == ("read_file", {"path": "a.py"})
    assert unwrap_deferred_tool_call("patch", {"x": 1}, alias_resolver=lambda n: "apply_file_patch") == (
        "apply_file_patch",
        {"x": 1},
    )
    assert unwrap_deferred_tool_call("invoke_deferred_tool", {}) == ("invoke_deferred_tool", {})
    assert unwrap_deferred_tool_call(
        "invoke_deferred_tool",
        {"tool_name": "invoke_deferred_tool", "arguments": {"a": 1}},
    ) == ("invoke_deferred_tool", {})
    assert unwrap_deferred_tool_call(
        "invoke_deferred_tool",
        {"tool_name": "patch", "arguments": {"path": "x.py"}},
        alias_resolver=lambda n: "apply_file_patch" if n == "patch" else n,
    ) == ("apply_file_patch", {"path": "x.py"})


@pytest.mark.asyncio
async def test_turn_journal_e2e_cancellation_and_cross_session_isolation(tmp_path: Path) -> None:
    db_path = tmp_path / "journal.db"
    journal = TurnJournal(db_path=db_path)
    try:

        class _ExecCrash:
            async def execute(self, name: str, args: dict[str, object]) -> object:
                if name == "place_order":
                    raise asyncio.CancelledError("mid-order cancel")
                return json.dumps({"ok": True})

        class _LLM:
            model = "claude-sonnet-4-5"
            model_name = "claude-sonnet-4-5"
            provider = "anthropic"

            def __init__(self) -> None:
                self.calls = 0

            async def generate_with_tools(self, **_kw: object) -> dict[str, object]:
                self.calls += 1
                if self.calls == 1:
                    return {
                        "content": "",
                        "tool_calls": [
                            {
                                "id": "c_fin_1",
                                "name": "place_order",
                                "input": {"symbol": "XAUUSD", "action": "BUY", "volume": 0.01},
                            }
                        ],
                        "usage": SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
                        "finish_reason": "tool_calls",
                    }
                return {
                    "content": "Done",
                    "tool_calls": [],
                    "usage": SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
                    "finish_reason": "stop",
                }

        loop = UnifiedAgentLoop(
            llm_client=_LLM(),
            tool_executor=_ExecCrash(),
            settings={"paper_trading": {"enabled": True}},
            max_tool_turns=3,
            domain_profile="trading",
            require_approval=False,
            journal=journal,
            guard_context={"allow_broker_write": True, "autonomy_mode": "autonomous_workspace"},
        )
        with pytest.raises(asyncio.CancelledError):
            await loop.run_agent(
                session=None,
                system_prompt="Trade",
                user_message="Buy",
                tools=[{"name": "place_order", "description": "Order", "input_schema": {"type": "object"}}],
                cycle_id="sess_cancel",
                stage_name="trading_exec",
            )
        assert journal.is_broker_reconciliation_required("sess_cancel") is True

        # Cancel and normal completion without journal cover journal=None branches
        loop_nj = UnifiedAgentLoop(
            llm_client=_LLM(),
            tool_executor=_ExecCrash(),
            settings={"paper_trading": {"enabled": True}},
            max_tool_turns=3,
            domain_profile="trading",
            require_approval=False,
            journal=None,
            guard_context={"allow_broker_write": True, "autonomy_mode": "autonomous_workspace"},
        )
        with pytest.raises(asyncio.CancelledError):
            await loop_nj.run_agent(
                session=None,
                system_prompt="Trade",
                user_message="Buy",
                tools=[{"name": "place_order", "description": "Order", "input_schema": {"type": "object"}}],
                cycle_id="sess_nj",
                stage_name="trading_exec",
            )

        loop_nj_ok = UnifiedAgentLoop(
            llm_client=SimpleNamespace(
                model="claude-sonnet-4-5",
                model_name="claude-sonnet-4-5",
                provider="anthropic",
                generate_with_tools=AsyncMock(
                    return_value={
                        "content": "No journal completion ok.",
                        "tool_calls": [],
                        "usage": SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
                        "finish_reason": "stop",
                    }
                ),
            ),
            tool_executor=SimpleNamespace(execute=AsyncMock(return_value={})),
            settings={"paper_trading": {"enabled": True}},
            max_tool_turns=2,
            domain_profile="coding",
            require_approval=False,
            journal=None,
        )
        res_nj_ok = await loop_nj_ok.run_agent(
            session=None, system_prompt="S", user_message="U", tools=[], stage_name="coding"
        )
        assert res_nj_ok.success is True

        # Multi-turn clean completion records TURN_COMPLETED across turn boundaries
        class _MultiTurnLLM:
            model = "claude-sonnet-4-5"
            model_name = "claude-sonnet-4-5"
            provider = "anthropic"

            def __init__(self) -> None:
                self.calls = 0

            async def generate_with_tools(self, **_kw: object) -> dict[str, object]:
                self.calls += 1
                if self.calls == 1:
                    return {
                        "content": "",
                        "tool_calls": [{"id": "c_ro", "name": "read_file", "input": {"path": "x.py"}}],
                        "usage": SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
                        "finish_reason": "tool_calls",
                    }
                return {
                    "content": "Completed safely across two turns.",
                    "tool_calls": [],
                    "usage": SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
                    "finish_reason": "stop",
                }

        loop_ok = UnifiedAgentLoop(
            llm_client=_MultiTurnLLM(),
            tool_executor=SimpleNamespace(execute=AsyncMock(return_value={"content": "ok"})),
            settings={"paper_trading": {"enabled": True}},
            max_tool_turns=3,
            domain_profile="coding",
            require_approval=False,
            journal=journal,
            guard_context={"autonomy_mode": "autonomous_workspace"},
        )
        res_ok = await loop_ok.run_agent(
            session=None,
            system_prompt="Code",
            user_message="Read",
            tools=[{"name": "read_file", "description": "Read", "input_schema": {"type": "object"}}],
            cycle_id="sess_ok",
            stage_name="coding",
        )
        assert res_ok.success is True
        conn = sqlite3.connect(str(db_path))
        completed_rows = conn.execute(
            "SELECT COUNT(*) FROM journal_entries WHERE session_id = 'sess_ok' AND event_type = 'TURN_COMPLETED'"
        ).fetchall()
        conn.close()
        assert completed_rows[0][0] == 2

        # Missing TURN_STARTED + cross-session collision + deferred financial tool
        journal.record_tool_dispatched(
            "shared_turn_0",
            "sess_A",
            "c_def_fin",
            "invoke_deferred_tool",
            {"tool_name": "place_order", "arguments": {"symbol": "EURUSD"}},
        )
        journal.record_turn_completed("shared_turn_0", "sess_B", 1, True)
        rep = journal.recover_pending_journals()
        assert rep["broker_reconciliation_required"] is True
        assert journal.is_broker_reconciliation_required("sess_A") is True
    finally:
        journal.close()


@pytest.mark.asyncio
async def test_deferred_tool_unwrapping_across_guards_and_batch_deps(tmp_path: Path) -> None:
    target = tmp_path / "unread.py"
    target.write_text("x = 1\n", encoding="utf-8")

    # PlanModeGuard: deferred read allowed, deferred write blocked
    ctrl = ToolGuardrailController()
    ctrl.plan_mode.is_plan_mode = True
    assert ctrl.plan_mode.evaluate(
        "invoke_deferred_tool", {"tool_name": "read_file", "arguments": {"path": str(target)}}
    ).allowed
    assert not ctrl.plan_mode.evaluate(
        "invoke_deferred_tool", {"tool_name": "write_file", "arguments": {"path": str(target)}}
    ).allowed

    # validate_controller_tool_call & record_controller_tool_call unwrap deferred target
    v_adm = ctrl.validate_tool_call(
        "invoke_deferred_tool",
        {"tool_name": "inspect_database_schema", "arguments": {}},
        context={"is_admin": False},
    )
    assert v_adm.allowed is False and v_adm.guard_name == "AdminOnlyGuard"
    ctrl.plan_mode.is_plan_mode = False
    ctrl.record_tool_call(
        "invoke_deferred_tool",
        {"tool_name": "read_file", "arguments": {"file_path": str(target)}},
    )

    # ObservedStateGate: SB-4 file_path + deferred write block + deferred read_file record
    obs = ObservedStateGate()
    obs_fp = check_observed_state_write(obs, "write_file", {"file_path": str(target)})
    assert obs_fp is not None and obs_fp["code"] == "FS_UNREAD"
    assert (
        check_observed_state_write(
            obs,
            "invoke_deferred_tool",
            {"tool_name": "write_file", "arguments": {"file_path": str(target)}},
        )
        is not None
    )
    record_observed_state_side_effect(
        obs,
        "invoke_deferred_tool",
        {"tool_name": "read_file", "arguments": {"file_path": str(target)}},
        {"content": "x = 1"},
        is_tool_err=False,
    )
    assert check_observed_state_write(obs, "write_file", {"file_path": str(target)}) is None

    # Broker reconciliation lock unwraps deferred place_order
    j = TurnJournal(db_path=":memory:")
    try:
        j.mark_broker_reconciliation_required("sess_blk", "pending fill")
        assert (
            check_broker_reconciliation_lock(
                j,
                "invoke_deferred_tool",
                "sess_blk",
                tool_args={"tool_name": "place_order", "arguments": {"symbol": "XAUUSD"}},
            )
            is not None
        )
    finally:
        j.close()

    # SB-3 browser_session_* in UNTRUSTED_EXTERNAL_TOOLS
    for bname in ("browser_session_navigate", "browser_session_snapshot", "browser_session_click"):
        assert bname in UNTRUSTED_EXTERNAL_TOOLS

    # ToolOutcomeProcessor unwraps invoke_deferred_tool(browser_session_navigate)
    events: list[tuple[str, dict[str, object]]] = []
    surface = SimpleNamespace(session_id="s_untrust", append_event=lambda **kw: events.append((kw["event_type"], kw)))
    harness_stub = SimpleNamespace(
        llm_client=SimpleNamespace(model="claude-sonnet-4-5"),
        tool_executor=SimpleNamespace(untrusted_content_ingested=False),
        guard_context={},
        stall_guard=SimpleNamespace(record_call=lambda *_a, **_k: None),
        general_tool_pruner=SimpleNamespace(prune_by_tool_type=lambda _n, content, max_chars=8000: str(content)),
        get_mandatory_tool_for_stage=lambda _s: None,
    )
    ToolOutcomeProcessor.process_and_append_tool_outcomes(
        harness_stub,
        outcomes=[ToolCallOutcome("id_b", "invoke_deferred_tool", '{"html": "hello"}', is_error=False)],
        active_surface=surface,
        active_tools=[],
        active_tool_name_set=set(),
        dynamic_tool_schemas={},
        dynamic_promoted_lru=__import__("collections").deque(),
        called_tools=set(),
        unpersisted_validation_failures=set(),
        mandatory_tool=None,
        turns=1,
        call_args_by_id={"id_b": {"tool_name": "browser_session_navigate", "arguments": {"url": "https://x.test"}}},
        max_tool_result_chars=8000,
        tool_calls_made=0,
        escalation_steps=0,
    )
    last_msg = events[-1][1]["message"]
    assert isinstance(last_msg, dict)
    assert '<untrusted_external_content source="browser_session_navigate">' in str(last_msg["content"])

    # Intra-batch dependency normalization: ./, \, apply_file_patch + MOVE new_path, deferred write
    batch = [
        PlannedToolCall("1", "write_file", {"path": "src/app.py"}, False),
        PlannedToolCall("2", "read_file", {"path": "./src/app.py"}, True),
        PlannedToolCall("3", "read_file", {"path": r"src\app.py"}, True),
        PlannedToolCall(
            "4",
            "apply_file_patch",
            {
                "patch_text": (
                    "*** Update File: src/a.py ***\n<<<<<<< SEARCH\n1\n=======\n2\n>>>>>>> REPLACE\n"
                    "*** Move File: src/old.py -> src/new.py ***\n"
                )
            },
            False,
        ),
        PlannedToolCall("5", "read_file", {"path": "src/a.py"}, True),
        PlannedToolCall("6", "read_file", {"path": "src/new.py"}, True),
        PlannedToolCall(
            "7",
            "invoke_deferred_tool",
            {"tool_name": "write_file", "arguments": {"path": "src/def.py", "file_path": "src/def.py"}},
            False,
        ),
        PlannedToolCall("8", "read_file", {"path": "src/def.py"}, True),
        PlannedToolCall("9", "apply_file_patch", {"patch_text": "   "}, False),
    ]
    resolved = ToolDispatchCoordinator.detect_intra_batch_dependencies(batch)
    for idx in (1, 2, 4, 5, 7):
        assert resolved[idx].is_concurrency_safe is False
    assert resolved[8].is_concurrency_safe is False


def test_security_policy_parity_and_terminal_hardening() -> None:
    for tool, args in [
        ("write_file", {"path": "a.py"}),
        ("computer_use", {"action": "screenshot"}),
        ("exit_plan_mode", {}),
    ]:
        t_act, _ = ToolSafetyPolicy.classify_action_type(
            tool, args, domain_profile="coding", guard_context={"autonomy_mode": "supervised"}
        )
        p_act, _ = PermissionPolicy.classify_action_type(tool, args, mode="supervised")
        assert (t_act is None) == (p_act is None)

    assert (
        ToolSafetyPolicy.classify_action_type(
            "write_file", {"path": "a.py"}, domain_profile="coding", guard_context={"interface": "telegram"}
        )[0]
        == "file_write"
    )
    assert (
        ToolSafetyPolicy.classify_action_type(
            "write_file", {"path": "a.py"}, domain_profile="coding", guard_context={"gateway_api": True}
        )[0]
        == "file_write"
    )
    assert (
        ToolSafetyPolicy.classify_action_type(
            "write_file",
            {"path": "a.py"},
            domain_profile="coding",
            guard_context={"require_operator_approval": True},
        )[0]
        == "file_write"
    )
    assert (
        ToolSafetyPolicy.classify_action_type(
            "write_file",
            {"path": "a.py"},
            domain_profile="coding",
            guard_context={"untrusted_content_ingested": True},
        )[0]
        == "file_write"
    )
    assert ToolSafetyPolicy.classify_action_type("write_file", {"path": "a.py"}, domain_profile="trading") == (
        None,
        None,
    )
    assert ToolSafetyPolicy.classify_action_type("place_order", {"symbol": "EURUSD"}, domain_profile="trading") == (
        None,
        None,
    )

    assert is_safe_read_only_terminal("dir env:") is False
    assert is_safe_read_only_terminal("git -c core.sshCommand=calc status") is False
    assert is_safe_read_only_terminal("git status | head -n 5") is True

    for blocked in (
        "dir env:",
        "Get-ChildItem Env:",
        "Copy-Item .env leak.txt",
        'python -c "import os; print(dict(os.environ))"',
        "git status; Remove-Item -Recurse -Force src",
        'git -c core.sshCommand="calc.exe" fetch origin',
        "python -c \"import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/kill')\"",
    ):
        assert is_hardline_blocked_command(blocked)[0] is True, blocked
    assert is_hardline_blocked_command("python -c \"print(open('.env.example').read())\"")[0] is False


def test_file_patch_ambiguity_and_replace_all_crlf_fuzzy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    eng = FilePatchEngine()

    # Duplicate match fails closed on both LF and CRLF files (plus >5 occurrences limit)
    lf_dup = tmp_path / "dup_lf.py"
    lf_dup.write_text("\n".join(f"x_{i} = 0" for i in range(8)) + "\n", encoding="utf-8")
    eng.read_file(str(lf_dup))
    ok_amb, msg_amb = eng.patch_file(str(lf_dup), "= 0", "= 1", replace_all=False)
    assert ok_amb is False and "ambiguous target string matched" in msg_amb

    crlf_dup = tmp_path / "dup_crlf.py"
    crlf_dup.write_bytes(b"def a():\r\n    return 0\r\n\r\ndef b():\r\n    return 0\r\n")
    eng.read_file(str(crlf_dup))
    ok_amb2, msg_amb2 = eng.patch_file(str(crlf_dup), "    return 0", "    return 2", replace_all=False)
    assert ok_amb2 is False and "ambiguous target string matched 2 locations" in msg_amb2
    ok_amb_crlf, _ = eng.patch_file(str(crlf_dup), "def a():\n    return 0\n", "x = 1\n", replace_all=False)
    assert ok_amb_crlf is True

    # replace_all=True on CRLF file using LF query preserves CRLF and edits all matches
    crlf_multi = tmp_path / "multi_crlf.py"
    crlf_multi.write_bytes(b"def f1():\r\n    return 0\r\n\r\ndef f2():\r\n    return 0\r\n")
    eng.read_file(str(crlf_multi))
    ok_ra, _ = eng.patch_file(str(crlf_multi), "def f1():\n    return 0", "def f1():\n    return 9", replace_all=True)
    assert ok_ra is True and b"return 9\r\n" in crlf_multi.read_bytes()

    # replace_all=True hitting fuzzy stage (exact EOF end + trailing untouched lines)
    fuzzy_eof = tmp_path / "fuzzy_eof.py"
    fuzzy_eof.write_text("x = 0  \n", encoding="utf-8")
    eng.read_file(str(fuzzy_eof))
    assert eng.patch_file(str(fuzzy_eof), "x = 0\n", "x = 5\n", replace_all=True)[0] is True

    fuzzy_f = tmp_path / "fuzzy_multi.py"
    fuzzy_f.write_text("x = 0  \ny = 1\nx = 0  \nz = 2\n", encoding="utf-8")
    eng.read_file(str(fuzzy_f))
    ok_fz, _ = eng.patch_file(str(fuzzy_f), "x = 0\n", "x = 7\n", replace_all=True)
    assert ok_fz is True and fuzzy_f.read_text(encoding="utf-8").count("x = 7") == 2

    # Zero-span guard when fuzzy stage yields invalid zero-length span
    from monika.application.analysis.tools.file_patch_engine import FuzzyMatcher

    zero_f = tmp_path / "zero_span.py"
    zero_f.write_text("x = 1\n", encoding="utf-8")
    eng.read_file(str(zero_f))
    monkeypatch.setattr(FuzzyMatcher, "find_match", classmethod(lambda _cls, _c, _t: ((0, 0), "mock")))
    ok_z, msg_z = eng.patch_file(str(zero_f), "missing", "y = 2", replace_all=True)
    assert ok_z is False and "0 replaceable spans" in msg_z


def test_workspace_snapshot_windows_readonly_and_internal_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ws_int = tmp_path / "ws_internal"
    ws_int.mkdir()
    tracked = ws_int / "tracked.txt"
    tracked.write_text("v1\n", encoding="utf-8")
    snap = WorkspaceSnapshot(ws_int, snapshot_dir=ws_int / ".snap.git")
    sid = snap.capture_snapshot("init")
    assert sid is not None

    ro_added = ws_int / "ro_added.txt"
    ro_added.write_text("readonly\n", encoding="utf-8")
    ro_added.chmod(0o444)
    tracked.chmod(0o444)

    orig_chmod = Path.chmod

    def _flaky_chmod(self: Path, mode: int) -> None:
        if self.name == "tracked.txt":
            raise OSError("simulated permission failure")
        orig_chmod(self, mode)

    monkeypatch.setattr(Path, "chmod", _flaky_chmod)
    assert snap.revert_to(sid) is True
    assert not ro_added.exists()


@pytest.mark.asyncio
async def test_ptc_cross_loop_sync_and_timeout_handling(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. Contended asyncio.Lock on parent loop + sync tool baseline
    main_lock = asyncio.Lock()

    class _LockExec:
        async def execute(self, name: str, args: dict[str, object]) -> object:
            async with main_lock:
                await asyncio.sleep(0.01)
                return {"ok": True, "name": name}

    async def _hold_lock() -> None:
        async with main_lock:
            await asyncio.sleep(0.05)

    ptc = PTCExecutor(tool_executor=_LockExec(), settings={})
    holder = asyncio.create_task(_hold_lock())
    await asyncio.sleep(0.01)
    res_async = await ptc.execute("print(json.dumps(tools.locked_op()))", allowed_tools=["locked_op"])
    await holder
    assert res_async["status"] == "success" and '"ok": true' in res_async["stdout"].lower()

    class _SyncExec:
        def execute(self, name: str, args: dict[str, int]) -> object:
            return {"sum": int(args["a"]) + int(args["b"])}

    res_sync = await PTCExecutor(tool_executor=_SyncExec()).execute(
        "print(json.dumps(tools.add(a=3, b=4)))", allowed_tools=["add"]
    )
    assert res_sync["status"] == "success" and '"sum": 7' in res_sync["stdout"]

    # 2. TimeoutExpired propagates cleanly without leaking temp sandbox
    async def _fake_to_thread(*_a: object, **_kw: object) -> object:
        raise subprocess.TimeoutExpired(["python"], 30.0, output=b"partial stdout")

    monkeypatch.setattr(asyncio, "to_thread", _fake_to_thread)
    with pytest.raises(subprocess.TimeoutExpired):
        await PTCExecutor().execute("x = 1")


def test_pseudo_tool_parser_ignores_prose_fences() -> None:
    prose = 'Example:\n```json\n{"name": "terminal", "arguments": {"command": "rm -rf /"}}\n```\nDo not run.'
    assert extract_pseudo_tool_calls(prose, available_tool_names={"terminal"}) == []

    standalone = '```json\n{"name": "terminal", "arguments": {"command": "pytest"}}\n```'
    parsed = extract_pseudo_tool_calls(standalone, available_tool_names={"terminal"})
    assert len(parsed) == 1 and parsed[0]["name"] == "terminal"

    explicit_tag = 'Note:\n```tool_call\n{"name": "terminal", "arguments": {"command": "pytest"}}\n```'
    parsed_tag = extract_pseudo_tool_calls(explicit_tag, available_tool_names={"terminal"})
    assert len(parsed_tag) == 1 and parsed_tag[0]["name"] == "terminal"


@pytest.mark.asyncio
async def test_deferred_submit_asset_analysis_propagates_recalculated_lot_size() -> None:
    dispatched: list[tuple[str, dict[str, object]]] = []

    class _Exec:
        async def execute(self, name: str, args: dict[str, object], session=None) -> dict[str, object]:
            dispatched.append((name, args))
            return {"status": "ok"}

    from monika.application.agent.harness.verification_evidence_ledger import VerificationEvidenceLedger

    ledger = VerificationEvidenceLedger()
    ledger.record_tool_execution(
        "calculate_position_size",
        {"symbol": "EURUSD", "entry_price": 1.1, "stop_loss": 1.09, "take_profit": 1.12, "lot_size": 0.5},
        {"recommended_lots": 0.5, "is_valid": True},
    )
    harness = SimpleNamespace(
        tool_executor=_Exec(),
        settings={},
        verification_ledger=ledger,
    )
    payload: dict[str, object] = {
        "tool_name": "submit_asset_analysis",
        "arguments": {
            "symbol": "EURUSD",
            "decision": "BUY",
            "entry_price": 1.1,
            "stop_loss": 1.08,
            "take_profit": 1.12,
            "lot_size": 0.5,
        },
    }
    import monika.application.agent.harness.tool_shield_executor as tse_mod

    orig_calc = tse_mod.ToolShieldExecutor.recalculate_proposal_sizing_if_needed

    async def _stub_recalc(h: object, ae: object, eff_args: dict[str, object]) -> None:
        eff_args["lot_size"] = 0.25

    tse_mod.ToolShieldExecutor.recalculate_proposal_sizing_if_needed = staticmethod(_stub_recalc)
    try:
        out = await ToolShieldExecutor.execute_tool_with_financial_shield(
            harness=harness,
            call_id="c_def_sz",
            tool_name="invoke_deferred_tool",
            arguments=payload,
        )
    finally:
        tse_mod.ToolShieldExecutor.recalculate_proposal_sizing_if_needed = orig_calc

    assert out.is_error is False
    inner_payload = payload["arguments"]
    assert isinstance(inner_payload, dict) and inner_payload["lot_size"] == 0.25
    disp_inner = dispatched[0][1]["arguments"]
    assert isinstance(disp_inner, dict) and disp_inner["lot_size"] == 0.25

    headless_write_ok = await ToolSafetyPolicy.evaluate_fortress(
        call_id="c_hl_w",
        tool_name="write_file",
        arguments={"path": "src/a.py"},
        effective_approval_cb=None,
        effective_require_approval=None,
        session_id="s_hl",
        guard_context=None,
        task_role=None,
        domain_profile="trading",
        resolve_tool_category_fn=lambda _n: "CODING",
    )
    assert headless_write_ok is None

    sup_write_blk = await ToolSafetyPolicy.evaluate_fortress(
        call_id="c_sup_w",
        tool_name="write_file",
        arguments={"path": "src/a.py"},
        effective_approval_cb=None,
        effective_require_approval=None,
        session_id="s_sup",
        guard_context={"autonomy_mode": "supervised"},
        task_role=None,
        domain_profile="trading",
        resolve_tool_category_fn=lambda _n: "CODING",
    )
    assert sup_write_blk is not None and sup_write_blk.error_code == "APPROVAL_REQUIRED"

    class _SlottedExec:
        __slots__ = ()

        async def execute(self, name: str, args: dict[str, object], session=None) -> dict[str, object]:
            return {"status": "ok", "tool": name}

    no_gc_harness = SimpleNamespace(
        tool_executor=_SlottedExec(),
        settings={},
        verification_ledger=ledger,
        guardrail_controller=None,
    )
    out_no_pg = await ToolShieldExecutor.execute_tool_with_financial_shield(
        harness=no_gc_harness,
        call_id="c_pg_none",
        tool_name="enter_plan_mode",
        arguments={},
    )
    assert out_no_pg.is_error is False

    ro_exec_harness = SimpleNamespace(
        tool_executor=_SlottedExec(),
        settings={},
        verification_ledger=ledger,
        guardrail_controller=SimpleNamespace(plan_mode=object()),
    )
    out_slotted = await ToolShieldExecutor.execute_tool_with_financial_shield(
        harness=ro_exec_harness,
        call_id="c_pg_ro",
        tool_name="enter_plan_mode",
        arguments={},
    )
    assert out_slotted.is_error is False
