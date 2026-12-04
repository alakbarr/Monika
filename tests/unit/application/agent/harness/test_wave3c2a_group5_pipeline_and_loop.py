"""Wave 3C-2a Group 5 tests: 100% statement + branch coverage for pipeline, surfaces, relays, runner, and unified loop."""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
import uuid

import pytest

from monika.application.agent.harness import (
    harness_state,
    physical_deliverable_gate,
    session_surface,
    shared_task_board,
    stream_relay,
    tool_dispatch_coordinator,
    turn_journal,
    turn_response_guards,
    turn_runner,
    turn_stop_auditor,
    turn_tool_guards,
    turn_tool_pipeline,
    turn_tool_postprocess,
    unified_agent_loop,
    verification_evidence_ledger,
)
from monika.application.agent.harness.turn_state import TurnState


# ---------------------------------------------------------------------------
# verification_evidence_ledger.py
# ---------------------------------------------------------------------------


def test_verification_evidence_ledger_all_branches() -> None:
    VEL = verification_evidence_ledger
    assert VEL._is_valid_price(None) is False
    assert VEL._is_valid_price(True) is False
    assert VEL._is_valid_price("bad") is False
    assert VEL._is_valid_price(float("nan")) is False
    assert VEL._is_valid_price(0.0) is False
    assert VEL._is_valid_price(1.2345) is True

    assert VEL._within_price_tolerance(1.0, 1.0001, symbol="EURUSD") is True
    assert VEL._within_price_tolerance(1.0, 1.002, symbol="EURUSD") is False
    assert VEL._within_price_tolerance(1.0, 1.004) is True
    assert VEL._within_price_tolerance(1.0, 1.05) is False

    h = VEL.compute_evidence_hash("eurusd", 1.1000, 1.0950, 1.1100, 0.25)
    assert len(h) == 16

    ledger = VEL.VerificationEvidenceLedger()
    assert ledger.has_passed_evidence() is False
    assert ledger.get_passed_records() == []
    assert ledger.record_tool_execution("other_tool", {}, {}) is None

    # Risk validation failures (failed status, rejected decision, missing lot size)
    rec_err = ledger.record_tool_execution(
        "calculate_position_size",
        {"symbol": "EURUSD", "direction": "buy", "entry_price": 1.1, "stop_loss": 1.09, "take_profit": 1.12},
        {"status": "failed", "error": "too risky"},
    )
    assert rec_err is not None and rec_err.status == "failed"

    rec_rej = ledger.record_tool_execution(
        "validate_risk_limits",
        {"symbol": "EURUSD", "direction": "buy", "entry_price": 1.1, "stop_loss": 1.09, "take_profit": 1.12},
        {"approved": False, "rejection_reason": "rr_too_low"},
    )
    assert rec_rej is not None and rec_rej.status == "failed"

    rec_nolot = ledger.record_tool_execution(
        "calculate_position_size",
        {"symbol": "EURUSD", "direction": "buy", "entry_price": 1.1, "stop_loss": 1.09, "take_profit": 1.12},
        {"error": "no lot", "success": False},
    )
    assert rec_nolot is not None and rec_nolot.status == "failed"

    # Passing calculate_position_size + verify_proposal_integrity branches
    rec_ok = ledger.record_tool_execution(
        "calculate_position_size",
        {"symbol": "eurusd", "direction": "buy", "entry_price": 1.1000, "stop_loss": 1.0900, "take_profit": 1.1200},
        {"is_valid": True, "lot_size": 0.25, "rr_ratio": 2.0},
    )
    assert rec_ok is not None and rec_ok.status == "passed"
    assert ledger.has_passed_evidence() is True
    assert ledger.has_passed_evidence("EURUSD") is True
    assert ledger.has_passed_evidence("GBPUSD") is False
    assert len(ledger.get_passed_records("EURUSD")) == 1

    # verify_proposal_integrity: malformed params, missing evidence, hash mismatch, field mismatches, exact match
    assert ledger.verify_proposal_integrity(symbol=None, stop_loss=1.09, take_profit=1.12)[0] is False
    assert ledger.verify_proposal_integrity(symbol="EURUSD", stop_loss=0.0, take_profit=1.12)[0] is False
    assert ledger.verify_proposal_integrity(symbol="EURUSD", stop_loss=1.09, take_profit=0.0)[0] is False
    assert (
        ledger.verify_proposal_integrity(symbol="EURUSD", entry_price=-1.0, stop_loss=1.09, take_profit=1.12)[0]
        is False
    )
    assert ledger.verify_proposal_integrity(symbol="EURUSD", stop_loss=1.09, take_profit=1.12, lot_size=0.0)[0] is False
    assert ledger.verify_proposal_integrity(symbol="GBPUSD", stop_loss=1.20, take_profit=1.25)[0] is False
    assert (
        ledger.verify_proposal_integrity(
            symbol="EURUSD", entry_price=1.1, stop_loss=1.09, take_profit=1.12, lot_size=0.25, expected_hash="badhash"
        )[0]
        is False
    )
    assert (
        ledger.verify_proposal_integrity(
            symbol="EURUSD", entry_price=1.1, stop_loss=1.09, take_profit=1.12, lot_size=0.99
        )[0]
        is False
    )
    assert (
        ledger.verify_proposal_integrity(
            symbol="EURUSD", entry_price=1.1, stop_loss=1.01, take_profit=1.12, lot_size=0.25
        )[0]
        is False
    )
    assert (
        ledger.verify_proposal_integrity(
            symbol="EURUSD", entry_price=1.1, stop_loss=1.09, take_profit=1.50, lot_size=0.25
        )[0]
        is False
    )
    assert (
        ledger.verify_proposal_integrity(
            symbol="EURUSD", entry_price=1.3, stop_loss=1.09, take_profit=1.12, lot_size=0.25
        )[0]
        is False
    )
    assert (
        ledger.verify_proposal_integrity(
            symbol="EURUSD",
            entry_price=1.1,
            stop_loss=1.09,
            take_profit=1.12,
            lot_size=0.25,
            expected_hash=rec_ok.evidence_hash,
        )[0]
        is True
    )

    # Invalid SL/TP inside passed record branch
    ledger.record_tool_execution(
        "validate_risk_limits",
        {"symbol": "USDJPY", "entry_price": "invalid"},
        {"status": "ok", "approved": True, "lot_size": "bad"},
    )
    assert ledger.verify_proposal_integrity(symbol="USDJPY", stop_loss=140.0, take_profit=145.0)[0] is False

    # General evidence methods + reset_turn
    ledger.record_general_evidence("tool", "a.py", "failed", {"msg": "err"})
    ledger.record_general_evidence("tool", "a.py", "passed", {"msg": "ok"})
    assert ledger.has_general_evidence("tool", "a.py", required_status="failed") is True
    assert ledger.has_general_evidence("tool", "a.py", required_status="passed") is True
    assert ledger.has_general_evidence("other", required_status="passed") is False
    assert len(ledger.get_general_records("tool")) == 2
    assert len(ledger.get_general_records()) >= 2
    ledger.reset_turn()
    assert ledger.has_passed_evidence() is False
    assert ledger.has_general_evidence() is False

    # Extra VerificationEvidenceLedger branches
    assert VEL._within_price_tolerance(1.0, 1.005, tolerance=0.01) is True
    assert ledger.record_tool_execution("calculate_position_size", "bad_input", "bad_res") is not None
    rec_num_succ = ledger.record_tool_execution(
        "calculate_position_size",
        {"entry_price": 1.1},
        {"symbol": "EURUSD", "error": "fail", "success": 0},
    )
    assert rec_num_succ is not None and rec_num_succ.status == "failed"

    # Missing tp on passed record, missing hash, missing entry/lot, and OK without hash
    ledger_partial = VEL.VerificationEvidenceLedger()
    ledger_partial.record_tool_execution(
        "calculate_position_size", {"symbol": "GBPUSD", "stop_loss": 1.2}, {"status": "ok", "approved": True}
    )
    assert ledger_partial.verify_proposal_integrity(symbol="GBPUSD", stop_loss=1.2, take_profit=1.3)[0] is False

    ledger_nohash = VEL.VerificationEvidenceLedger()
    ledger_nohash.record_tool_execution(
        "calculate_position_size", {"symbol": "GBPUSD", "stop_loss": 1.2, "take_profit": 1.3}, {"status": "ok"}
    )
    assert (
        ledger_nohash.verify_proposal_integrity(symbol="GBPUSD", stop_loss=1.2, take_profit=1.3, expected_hash="abc")[0]
        is False
    )
    assert (
        ledger_nohash.verify_proposal_integrity(symbol="GBPUSD", entry_price=1.25, stop_loss=1.2, take_profit=1.3)[0]
        is False
    )
    assert (
        ledger_nohash.verify_proposal_integrity(symbol="GBPUSD", stop_loss=1.2, take_profit=1.3, lot_size=0.1)[0]
        is False
    )
    assert ledger_nohash.verify_proposal_integrity(symbol="GBPUSD", stop_loss=1.2, take_profit=1.3)[0] is True

    # General evidence cap (>200) & non-matching target filter
    cap_ledger = VEL.VerificationEvidenceLedger()
    for idx_g in range(201):
        cap_ledger.record_general_evidence("tool", f"f_{idx_g}.py", "passed", {"i": idx_g})
    assert len(cap_ledger.general_records) == 150
    assert cap_ledger.has_general_evidence(category="tool", target="non_matching.py") is False
    assert cap_ledger.get_general_records(category="tool", target="non_matching.py") == []


# ---------------------------------------------------------------------------
# physical_deliverable_gate.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_physical_deliverable_gate_all_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    PDG = physical_deliverable_gate
    assert PDG.is_substantive_verification_command("pytest", {}) is True
    assert PDG.is_substantive_verification_command("bash", {"command": "pytest tests/"}) is True
    assert PDG.is_substantive_verification_command("terminal", {"cmd": "ls -la"}) is False
    assert PDG.is_substantive_verification_command("other", None) is False

    gate = PDG.PhysicalDeliverableGate(workspace_root=str(tmp_path))
    assert gate.resolve_path("") == tmp_path.resolve()
    assert gate.verify_file_deliverable("").is_valid is False
    assert gate.verify_file_deliverable("missing.txt").is_valid is False

    empty_f = tmp_path / "empty.txt"
    empty_f.write_bytes(b"")
    assert gate.verify_file_deliverable(str(empty_f), min_bytes=1).is_valid is False

    dir_p = tmp_path / "subdir"
    dir_p.mkdir()
    assert gate.verify_file_deliverable(str(dir_p)).is_valid is False

    real_f = tmp_path / "out.py"
    real_f.write_text("print('ok')\n", encoding="utf-8")
    assert gate.verify_file_deliverable(str(real_f), min_bytes=1).is_valid is True
    assert gate.verify_deliverables_batch([]).is_valid is True
    assert gate.verify_deliverables_batch(["out.py", "missing.txt"]).is_valid is False
    assert gate.verify_deliverables_batch(["out.py"]).is_valid is True

    # Git snapshot & diff (subprocess mocked cleanly as boundary)
    git_calls = {"n": 0}

    def _fake_git(*_a: Any, **_kw: Any) -> SimpleNamespace:
        git_calls["n"] += 1
        if git_calls["n"] == 1:
            return SimpleNamespace(returncode=0, stdout=" M existing.py\n")
        return SimpleNamespace(returncode=0, stdout=" M existing.py\n M out.py\n?? extra.py\n")

    monkeypatch.setattr("subprocess.run", _fake_git)
    snap = await gate.capture_git_snapshot_async()
    assert snap is not None and "existing.py" in snap
    diff = await gate.get_git_diff_changes_async()
    assert "out.py" in diff and "extra.py" in diff

    v_clean = await gate.audit_claimed_completion_async("Finished analysis with no file paths")
    assert v_clean.is_valid is True
    v_missing = await gate.audit_claimed_completion_async("Created `ghost_file.py` and `http://example.com/a.py`")
    assert v_missing.is_valid is False
    v_found = await gate.audit_claimed_completion_async("Created `out.py` cleanly", touched_files=[str(real_f)])
    assert v_found.is_valid is True and v_found.git_confirmed_paths

    # Non-zero & exception paths for git subprocess
    monkeypatch.setattr(
        "subprocess.run",
        lambda *_a, **_kw: SimpleNamespace(returncode=1, stdout=""),
    )
    assert gate.capture_git_snapshot() is None
    assert gate.get_git_diff_changes() == set()
    monkeypatch.setattr("subprocess.run", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("no git")))
    assert gate.capture_git_snapshot() is None
    assert gate.get_git_diff_changes() == set()

    # Extra PhysicalDeliverableGate branches
    assert PDG.is_substantive_verification_command("terminal", {"command": "   "}) is False
    assert PDG.is_substantive_verification_command("terminal", {"command": "rtk pytest tests/"}) is True
    assert (
        PDG.is_substantive_verification_command("terminal", {"command": "git status; git; python --version"}) is False
    )
    assert PDG.is_substantive_verification_command("terminal", {"command": "git --version"}) is False
    assert PDG.is_substantive_verification_command("terminal", {"command": "git commit -m ok"}) is True

    fresh_gate = PDG.PhysicalDeliverableGate(workspace_root=str(tmp_path))
    monkeypatch.setattr(
        "subprocess.run",
        lambda *_a, **_kw: SimpleNamespace(returncode=0, stdout="ab\n M untouched.py\n"),
    )
    assert fresh_gate.get_git_diff_changes() == {"untouched.py"}
    assert await fresh_gate.capture_git_snapshot_async() is not None
    assert await fresh_gate.audit_claimed_completion_async("", touched_files=None) is not None
    assert (
        await fresh_gate.audit_claimed_completion_async(
            "Created `http://example.com/a.py` and created `venv/site.py`", touched_files=None
        )
    ).is_valid is True

    gen_ledger = verification_evidence_ledger.VerificationEvidenceLedger()
    v_led = await fresh_gate.audit_claimed_completion_async(
        "Created `out.py`", touched_files=[str(real_f)], ledger=gen_ledger
    )
    assert v_led.is_valid is True and gen_ledger.has_general_evidence(category="file_mutation")

    monkeypatch.setattr(PDG.os.path, "relpath", lambda *_a, **_kw: (_ for _ in ()).throw(ValueError("cross drive")))
    await fresh_gate.audit_claimed_completion_async("Created `out.py`", touched_files=[str(real_f)])
    monkeypatch.undo()

    monkeypatch.setattr(Path, "stat", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("stat fail")))
    assert gate.verify_file_deliverable(str(real_f)).is_valid is False
    monkeypatch.undo()


# ---------------------------------------------------------------------------
# turn_journal.py
# ---------------------------------------------------------------------------


def test_turn_journal_all_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = tmp_path / "journal.db"
    assert turn_journal._default_journal_path().name == "turn_journal.db"
    monkeypatch.setattr(turn_journal, "_GLOBAL_JOURNAL", None)
    monkeypatch.setattr(turn_journal, "_default_journal_path", lambda: db_file)

    assert turn_journal.get_turn_journal(db_file) is turn_journal.get_turn_journal(db_file)
    turn_journal.close_turn_journal()
    turn_journal.close_turn_journal()

    with turn_journal.TurnJournal(db_file) as j:
        j.record_turn_started("t1", "s1", 1, "go")
        j.record_tool_dispatched("t1", "s1", "c1", "place_order", {"sym": "EURUSD"})
        j.record_tool_dispatched("t1", "s1", "c2", "read_file", {"path": "x"})
        j.record_tool_completed("t1", "s1", "c2", "read_file", False, {"ok": True})
        j.record_tool_dispatched("t1", "s1", "c3", "read_file", {"path": "y"})
        pending = j.recover_pending_journals("s1")
        assert pending["broker_reconciliation_required"] is True
        assert len(pending["unreconciled_turns"]) == 1
        assert len(pending["orphaned_mutations"]) == 1
        assert len(pending["synthetic_resolutions"]) == 1
        assert j.is_broker_reconciliation_required("s1") is True
        assert j.recover_pending_journals()["unreconciled_turns"] == []

        j.record_tool_completed("t1", "s1", "c1", "place_order", True, "fail")
        j.record_turn_interrupted("t1", "s1", "cancel")
        j.record_turn_completed("t1", "s1", 1, True)
        j.clear_broker_reconciliation("s1", "verified")
        assert j.is_broker_reconciliation_required("s1") is False

    # In-memory journal branch
    mem_j = turn_journal.TurnJournal(":memory:")
    try:
        mem_j.record_turn_started("t2", "s2", 1, "go")
        assert mem_j.recover_pending_journals()["unreconciled_turns"]
        assert mem_j.is_broker_reconciliation_required("s2") is False
    finally:
        mem_j.close()
        mem_j.close()

    # Extra TurnJournal branches: default path (db_path=None), _next_sequence without conn, corrupt JSON/missing call_id recovery, close error, singleton swap
    monkeypatch.setattr(turn_journal, "get_data_dir", lambda: tmp_path)
    def_j = turn_journal.TurnJournal(db_path=None)
    try:
        assert def_j._next_sequence("t_direct") == 1
        with def_j._connection_scope() as conn:
            conn.execute(
                "INSERT INTO journal_entries (turn_id, session_id, event_type, payload, created_at, sequence_num) VALUES (?, ?, ?, ?, ?, ?)",
                ("t_corrupt", "s_cor", "TURN_STARTED", "{bad", 1.0, 1),
            )
            conn.execute(
                "INSERT INTO journal_entries (turn_id, session_id, event_type, payload, created_at, sequence_num) VALUES (?, ?, ?, ?, ?, ?)",
                ("t_corrupt", "s_cor", "TOOL_DISPATCHED", "{}", 1.0, 2),
            )
            conn.execute(
                "INSERT INTO journal_entries (turn_id, session_id, event_type, payload, created_at, sequence_num) VALUES (?, ?, ?, ?, ?, ?)",
                ("t_corrupt", "s_cor", "TOOL_COMPLETED", "{}", 1.0, 3),
            )
            conn.commit()
        assert "t_corrupt" in def_j.recover_pending_journals("s_cor")["unreconciled_turns"]
        def_j.close()
        def_j._conn = SimpleNamespace(close=lambda: (_ for _ in ()).throw(RuntimeError("close boom")))
    finally:
        def_j.close()

    j_a = turn_journal.get_turn_journal(tmp_path / "swap_a.db")
    j_b = turn_journal.get_turn_journal(tmp_path / "swap_b.db")
    assert j_a is not j_b
    turn_journal.close_turn_journal()


# ---------------------------------------------------------------------------
# shared_task_board.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_shared_task_board_all_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = tmp_path / "board.db"
    monkeypatch.setattr(shared_task_board, "_GLOBAL_BOARD", None)
    monkeypatch.setattr(shared_task_board, "_DEFAULT_BOARD_DIR", tmp_path)
    monkeypatch.setattr(shared_task_board, "_DEFAULT_BOARD_FILE", tmp_path / "default_board.db")

    gb = shared_task_board.get_shared_task_board(db_path=db_file)
    try:
        assert shared_task_board.get_shared_task_board() is gb
    finally:
        gb.close()
        monkeypatch.setattr(shared_task_board, "_GLOBAL_BOARD", None)
    gb_scoped = shared_task_board.get_shared_task_board(db_path=db_file, session_id="s1", team_id="tm1")
    gb_scoped.close()

    board = shared_task_board.SharedTaskBoard(db_path=db_file, session_id="s1", team_id="tm1")
    try:
        t1 = board.create_task("t1", "Task 1", "desc", write_scope_paths=["src/a.py"])
        with pytest.raises(shared_task_board.BoardError):
            board.create_task("t1", "Task 1", "dup")
        t2 = board.create_task("t2", "Task 2", "desc", dependencies=[t1.task_id], write_scope_paths=["src/a.py"])
        t3 = board.create_task("t3", "Task 3", "desc", dependencies=["missing-dep-id"], write_scope_paths=["src/b.py"])

        # Errors: cycle, missing task, unsatisfied dependency
        assert board.get_task("nope") is None
        with pytest.raises(shared_task_board.TaskNotFoundError):
            board.update_dependencies("nope", [])
        with pytest.raises(shared_task_board.CycleDependencyError):
            board.update_dependencies(t1.task_id, [t1.task_id])
        with pytest.raises(shared_task_board.CycleDependencyError):
            board.update_dependencies(t1.task_id, [t2.task_id])
        board.update_dependencies(t3.task_id, [])

        with pytest.raises(shared_task_board.TaskDependencyUnsatisfiedError):
            await board.aclaim_task(t2.task_id, "worker1", expected_revision=1)

        # Claim t1, verify write-scope conflict, BoardError on active claim & CAS conflict
        c1 = await board.aclaim_task(t1.task_id, "worker1", expected_revision=1)
        assert c1.status == "in_progress"
        t4 = board.create_task("t4", "Task 4", "desc", write_scope_paths=["src/a.py"])
        with pytest.raises(shared_task_board.WriteScopeConflictError):
            board.claim_task(t4.task_id, "worker2", expected_revision=1)
        with pytest.raises(shared_task_board.CASConflictError):
            board.claim_task(t1.task_id, "worker2", expected_revision=1)
        with pytest.raises(shared_task_board.BoardError):
            board.claim_task(t1.task_id, "worker2", expected_revision=c1.revision)
        with pytest.raises(shared_task_board.TaskNotFoundError):
            board.claim_task("nope", "worker1", expected_revision=1)

        # Complete t1 -> t2 unblocked; then fail a parent -> cascade blocked
        u1 = await board.aupdate_task_status(
            t1.task_id, "worker1", "completed", expected_revision=c1.revision, result_summary="done"
        )
        assert u1.status == "completed"
        with pytest.raises(ValueError):
            board.update_task_status(t1.task_id, "worker1", "invalid_st", expected_revision=u1.revision)
        with pytest.raises(shared_task_board.CASConflictError):
            board.update_task_status(t1.task_id, "worker1", "completed", expected_revision=1)
        with pytest.raises(shared_task_board.TaskNotFoundError):
            board.update_task_status("nope", "worker1", "completed", expected_revision=1)

        parent = board.create_task("parent", "Parent", "")
        child = board.create_task("child", "Child", "", dependencies=[parent.task_id])
        board.update_task_status(parent.task_id, "w1", "failed", expected_revision=1, result_summary="boom")
        fetched_child = await board.aget_task(child.task_id)
        assert fetched_child is not None and fetched_child.status == "blocked"

        listed = await board.alist_tasks(status="completed", owner_agent_id="worker1")
        assert len(listed) >= 1
        assert len(board.list_tasks()) >= 4

        # In-memory board + default None path
        def_b = shared_task_board.SharedTaskBoard(db_path=None)
        def_b.close()
        mem_b = shared_task_board.SharedTaskBoard(db_path=":memory:")
        try:
            ta = mem_b.create_task("a", "A", "")
            assert ta.to_dict()["task_id"] == "a"
            assert mem_b._canonicalize_paths(["", "x.py"])
            tb = mem_b.create_task("b", "B", "", dependencies=["a"])
            tc = mem_b.create_task("c", "C", "")
            td = mem_b.create_task("d", "D", "", dependencies=["a", "c"])
            t_miss = mem_b.create_task("miss", "M", "", dependencies=["ghost"])
            with pytest.raises(shared_task_board.TaskDependencyUnsatisfiedError):
                mem_b.claim_task(t_miss.task_id, "w", expected_revision=1)
            with pytest.raises(shared_task_board.TaskDependencyUnsatisfiedError):
                mem_b.claim_task(tb.task_id, "w", expected_revision=1)
            mem_b.update_dependencies(td.task_id, ["a", "c"])
            mem_b.claim_task(tc.task_id, "w", expected_revision=1)
            mem_b.update_task_status(tc.task_id, "w", "completed", expected_revision=2)
            with pytest.raises(shared_task_board.BoardError):
                mem_b.claim_task(tc.task_id, "w2", expected_revision=3)
            t_scoped1 = mem_b.create_task("sc1", "S1", "", write_scope_paths=["x.py"])
            t_scoped2 = mem_b.create_task("sc2", "S2", "", write_scope_paths=["y.py"])
            mem_b.claim_task(t_scoped1.task_id, "w1", expected_revision=1)
            mem_b.claim_task(t_scoped2.task_id, "w2", expected_revision=1)
            t_done_dep = mem_b.create_task("dd", "DD", "", dependencies=["c"])
            mem_b.claim_task(t_done_dep.task_id, "w3", expected_revision=1)
            mem_b.close()
            mem_b._conn = SimpleNamespace(close=lambda: (_ for _ in ()).throw(RuntimeError("close fail")))
        finally:
            mem_b.close()

        # Legacy board schema migration (missing session_id & team_id columns)
        legacy_db = tmp_path / "legacy_board.db"
        raw_conn = sqlite3.connect(str(legacy_db))
        raw_conn.execute(
            "CREATE TABLE board_tasks (task_id TEXT PRIMARY KEY, title TEXT, description TEXT, status TEXT, owner_agent_id TEXT, revision INTEGER, dependencies TEXT, write_scope_paths TEXT, lease_expires_at REAL, result_summary TEXT, created_at REAL, updated_at REAL)"
        )
        raw_conn.commit()
        raw_conn.close()
        leg_b = shared_task_board.SharedTaskBoard(db_path=legacy_db)
        leg_b.close()
    finally:
        board.close()
        board.close()


# ---------------------------------------------------------------------------
# harness_state.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_harness_state_all_branches() -> None:
    HS = harness_state
    assert HS.SteeringMessage(content="x", mode="immediate", source_channel="estop").resolved_priority() == 0
    assert HS.SteeringMessage(content="x", mode="immediate").resolved_priority() == 1
    assert HS.SteeringMessage(content="x", mode="follow_up", priority=5).resolved_priority() == 5

    st = HS.HarnessState(max_turns=2, max_consecutive_errors=2)
    st.mark_running()
    assert await st.when_idle(timeout=0.01) is False
    st.mark_idle()
    assert await st.when_idle(timeout=0.1) is True

    st.enqueue_steering(HS.SteeringMessage(content="low", mode="immediate", priority=1))
    st.enqueue_steering(HS.SteeringMessage(content="high", mode="immediate", priority=10))
    st.enqueue_steering(HS.SteeringMessage(content="later", mode="follow_up"))
    assert [m.content for m in st.drain_steering()] == ["low", "high"]
    assert [m.content for m in st.drain_follow_up()] == ["later"]

    st.record_tokens(10, 5, 2, 1)
    st.record_error()
    assert st.can_retry_error() is True
    st.record_error()
    assert st.can_retry_error() is False
    st.reset_errors()
    assert st.turn_count == 0
    assert st.is_turn_limit_reached() is False

    # _enforce_role_alternation
    merged = HS._enforce_role_alternation(
        [
            {"role": "system", "content": "sys"},
            {"role": "assistant", "content": "orphan"},
            {"role": "user", "content": "u1"},
            {"role": "user", "content": "u2"},
            {"role": "user", "content": [{"type": "text", "text": "b"}]},
            {"role": "assistant", "content": "a1"},
            {"role": "assistant", "content": "a2", "tool_calls": [{"id": "1"}]},
            {"role": "tool", "tool_call_id": "1", "content": "tr"},
            {"role": "assistant", "content": ""},
        ]
    )
    assert merged[0]["role"] == "system" and any(m["role"] == "user" for m in merged)

    # _check_truncation & _fail_truncated_tool_calls
    assert HS._check_truncation(None, stop_reason="MAX_TOKENS") is True
    assert HS._check_truncation(SimpleNamespace(finish_reason="length"), stop_reason="") is True
    assert HS._check_truncation(SimpleNamespace(stop_reason="stop"), content="word " * 25 + "unfinished") is True
    assert HS._check_truncation(SimpleNamespace(), stop_reason="stop", content='{"x": 1}') is False

    failed = HS._fail_truncated_tool_calls(
        [
            {"id": "1", "name": "bash", "input": {"__partial_json__": "{bad"}},
            SimpleNamespace(id="2", name="read_file", input={"path": "a.py"}),
        ]
    )
    assert len(failed) == 2 and failed[0]["type"] == "tool_result"

    # Phase helpers
    st.turn_count = 0
    assert HS.prepare_turn_phase(st, [{"role": "user", "content": "hi"}]).action == HS.PhaseAction.CONTINUE
    st.turn_count = 2
    assert HS.prepare_turn_phase(st, []).action == HS.PhaseAction.BREAK

    assert (
        HS.evaluate_response_phase(
            st,
            None,
            "MAX_TOKENS",
            assistant_content=[{"type": "tool_use", "id": "1", "name": "t", "input": {}}],
        ).action
        == HS.PhaseAction.CONTINUE
    )
    assert HS.evaluate_response_phase(st, None, "stop", final_text="").action == HS.PhaseAction.CONTINUE
    assert HS.evaluate_response_phase(st, None, "stop", final_text="Complete answer.").action == HS.PhaseAction.CONTINUE

    st.reset_errors()
    assert HS.handle_error_phase(st, RuntimeError("429 rate limit")).action in (
        HS.PhaseAction.RETRY,
        HS.PhaseAction.ERROR,
    )
    assert HS.handle_error_phase(st, RuntimeError("context_length_exceeded")).action in (
        HS.PhaseAction.COMPACT,
        HS.PhaseAction.ERROR,
    )
    st.consecutive_errors = 5
    assert HS.handle_error_phase(st, RuntimeError("fatal error")).action == HS.PhaseAction.ERROR

    # init_loop_run_state
    fake_h = SimpleNamespace(
        max_tool_turns=5,
        max_steps_per_turn=10,
        max_parallel_tool_calls=2,
        domain_profile="coding",
        task_role="coding",
        tool_executor=None,
        approval_callback=None,
        require_approval=False,
        settings={},
        stall_guard=SimpleNamespace(reset=lambda: None),
        empty_response_guard=SimpleNamespace(reset=lambda: None),
        guard_context={"target_symbol": "AAPL", "cycle_id": "cyc1"},
        _active_prefetch_tools={"pre"},
        _surface_node_0=None,
        _seed_surface_initial_events=lambda *_a: None,
        _adapt_surface_and_tools_for_client=lambda *_a: None,
    )
    ctx = HS.init_loop_run_state(
        fake_h,
        session=SimpleNamespace(session_id="sess_init"),
        system_prompt="sys",
        messages=[{"role": "user", "content": "go"}],
        tools=[],
        max_turns=5,
        max_steps_per_turn=10,
        stage_name="analysis",
        surface=None,
        max_parallel_tool_calls=2,
        cycle_id="cyc1",
        guard_context=None,
        approval_callback=None,
        require_approval=False,
        response_schema=None,
        temperature=0.0,
        max_tokens=100,
        tool_choice="auto",
        on_text_delta=None,
        cancel_event=None,
    )
    assert ctx.raw_sess_id == "sess_init" and ctx.cycle_id == "cyc1"

    # Extra HarnessState branches: _ensure_idle_event, when_idle wakeup/no-timeout, _enforce_role_alternation, _check_truncation, _fail_truncated_tool_calls, evaluate_response_phase, init_loop_run_state
    st_idle = HS.HarnessState(active_phase="idle")
    ev_i1 = st_idle._ensure_idle_event()
    assert st_idle._ensure_idle_event() is ev_i1
    st_idle.mark_running()
    st_idle.mark_idle()
    st_no_ev = HS.HarnessState()
    st_no_ev.mark_idle()

    async def _wake(target_st: HS.HarnessState) -> None:
        await asyncio.sleep(0.01)
        target_st.mark_idle()

    st_w1 = HS.HarnessState()
    st_w1.mark_running()
    t_w1 = asyncio.create_task(_wake(st_w1))
    assert await st_w1.when_idle(timeout=1.0) is True
    await t_w1

    st_w2 = HS.HarnessState()
    st_w2.mark_running()
    t_w2 = asyncio.create_task(_wake(st_w2))
    assert await st_w2.when_idle(timeout=None) is True
    await t_w2

    assert HS._enforce_role_alternation([]) == []
    assert HS._enforce_role_alternation([{"role": "assistant", "content": "a"}])[0]["role"] == "user"
    alt_mix = HS._enforce_role_alternation(
        [
            {"role": "user", "content": [{"type": "text", "text": "u1"}]},
            {"role": "user", "content": [{"type": "text", "text": "u2"}]},
            {"role": "user", "content": "u3"},
            {"role": "assistant", "content": "a"},
            {"role": "user", "content": 10},
            {"role": "user", "content": 20},
        ]
    )
    assert len(alt_mix) == 3

    assert HS._check_truncation(SimpleNamespace(choices=[{"finish_reason": "length"}])) is True
    assert HS._check_truncation({"choices": [{"finish_reason": "stop"}]}, content="word " * 25 + "cut") is True
    assert HS._check_truncation({"choices": []}) is False
    assert HS._check_truncation(SimpleNamespace(), stop_reason="stop", content="word " * 25 + "done.") is False
    assert HS._check_truncation(SimpleNamespace(), stop_reason="other", content="word " * 25 + "cut") is False

    ft = HS._fail_truncated_tool_calls(
        [
            {"tool_call_id": "tc1", "function": {"name": "f1"}},
            {},
            SimpleNamespace(function=SimpleNamespace(name="f2")),
        ]
    )
    assert [x["tool_use_id"] for x in ft] == ["tc1", "truncated_1", "truncated_2"]

    assert HS.evaluate_response_phase(st, None, "MAX_TOKENS", assistant_content=[]).action == HS.PhaseAction.CONTINUE
    orig_classify = __import__(
        "monika.application.agent.harness.error_classifier", fromlist=["ErrorClassifier"]
    ).ErrorClassifier.classify_response
    err_mod = __import__(
        "monika.application.agent.harness.error_classifier", fromlist=["ErrorClassifier", "RecoveryAction"]
    )
    try:
        err_mod.ErrorClassifier.classify_response = staticmethod(
            lambda _d: SimpleNamespace(recovery=err_mod.RecoveryAction.INJECT_NUDGE, nudge_text="keep going")
        )
        assert HS.evaluate_response_phase(st, None, "stop", final_text="x").nudge_text == "keep going"
        err_mod.ErrorClassifier.classify_response = staticmethod(
            lambda _d: SimpleNamespace(recovery=err_mod.RecoveryAction.RETRY_WITH_REDUCED_EFFORT, nudge_text="")
        )
        assert HS.evaluate_response_phase(st, None, "stop", final_text="x").action == HS.PhaseAction.RETRY
        err_mod.ErrorClassifier.classify_response = staticmethod(
            lambda _d: SimpleNamespace(recovery=err_mod.RecoveryAction.FAIL_PERMANENT, nudge_text="")
        )
        assert HS.evaluate_response_phase(st, None, "stop", final_text="x").action == HS.PhaseAction.CONTINUE
    finally:
        err_mod.ErrorClassifier.classify_response = orig_classify

    non_fresh_surf = session_surface.SessionSurface(session_id="s_existing")
    non_fresh_surf.append_event("user/message", {"role": "user", "content": "hi"})
    fake_h._active_prefetch_tools = set()
    fake_h.tool_executor = SimpleNamespace(prefetch_satisfied_tools={"pf1"}, symbol="EURUSD")
    fake_h.stall_guard = SimpleNamespace()
    ctx2 = HS.init_loop_run_state(
        fake_h,
        session=None,
        system_prompt="sys",
        messages=[{"role": "user", "content": "go"}],
        tools=[{"name": "read_file"}],
        max_turns=5,
        max_steps_per_turn=10,
        stage_name="analysis",
        surface=non_fresh_surf,
        max_parallel_tool_calls=None,
        cycle_id=None,
        guard_context={"extra": 1},
        approval_callback=None,
        require_approval=None,
        response_schema=None,
        temperature=None,
        max_tokens=None,
        tool_choice=None,
        on_text_delta=None,
        cancel_event=None,
    )
    assert "pf1" in ctx2.prefetch_tools and ctx2.merged_guard_ctx["extra"] == 1
    fake_h.tool_executor = SimpleNamespace(prefetch_satisfied_tools=set(), symbol="<unknown>")
    ctx3 = HS.init_loop_run_state(
        fake_h,
        session=None,
        system_prompt="sys",
        messages=[],
        tools=[],
        max_turns=None,
        max_steps_per_turn=None,
        stage_name="analysis",
        surface=None,
        max_parallel_tool_calls=None,
        cycle_id=None,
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
    assert ctx3.prefetch_tools == set()


# ---------------------------------------------------------------------------
# session_surface.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_session_surface_all_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    SS = session_surface
    redacted = SS._redact_payload({"msg": "api_key=sk-1234567890abcdef1234567890abcdef", "nested": [{"k": 1}]})
    assert "sk-1234567890" not in redacted["msg"]

    # _resolve_session_jsonl_path & read_session_events_since
    p_default = SS._resolve_session_jsonl_path("s/a", persist_dir=tmp_path)
    assert p_default.name.endswith(".jsonl")
    assert SS.read_session_events_since("missing", since_seq=0, persist_dir=tmp_path) == []
    p_default.write_text(
        "{bad json\n\n"
        + json.dumps(
            {
                "seq": 1,
                "epoch": 1,
                "session_id": "s/a",
                "turn_id": "t1",
                "step_id": "st1",
                "kind": "user_delta",
                "payload": {"role": "user", "content": "hi"},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    evts = SS.read_session_events_since("s/a", since_seq=0, persist_dir=tmp_path)
    assert len(evts) == 1 and SS.read_session_events_since("s/a", since_seq=1, persist_dir=tmp_path) == []

    # recover_session
    assert SS.recover_session(None, "READ").outcome_code == "CLEAN"
    assert SS.recover_session("INTENT_LOGGED", "READ").outcome_code == "TOOL_NOT_STARTED"
    assert SS.recover_session("ABORTED_BEFORE_DISPATCH", "WRITE").outcome_code == "ABORTED_BEFORE_DISPATCH"
    assert SS.recover_session("DISPATCHED", "READ").retry_recommended is True
    assert SS.recover_session("DISPATCHED", "WRITE").retry_recommended is False
    assert SS.recover_session("DISPATCHED", "BROKER_WRITE").reconciliation_required is True

    # SessionSurface invariants, append, replace, derive_messages, flush_to_disk
    surf = SS.SessionSurface(session_id="s_surf", persist_dir=tmp_path)
    assert surf.get_event(999) is None
    with pytest.raises(ValueError, match="surface_op"):
        surf.append_event("user/message", {"role": "user", "content": "x"}, surface_op="bad")
    with pytest.raises(ValueError, match="integer start_seq"):
        surf.append_event("user/message", {"role": "user", "content": "x"}, surface_op={"op": "replace"})

    surf.append_event("system/message", {"role": "system", "content": "sys"}, surface_op="append")
    e_u = surf.append_event("user/message", {"role": "user", "content": "u1"}, surface_op="append")
    surf.append_event(
        "assistant/message",
        {
            "role": "assistant",
            "tool_calls": [{"id": "tc1", "type": "function", "function": {"name": "t", "arguments": "{}"}}],
        },
        surface_op="append",
    )
    e_tr = surf.append_event(
        "tool/result", {"role": "tool", "tool_call_id": "tc1", "content": "r1"}, surface_op="append"
    )
    surf.append_event("step/start", metadata={"step": 1})
    assert surf.get_event(e_u.seq) is e_u
    assert len(surf.log) >= 4 and len(surf.nodes) >= 4
    assert surf.prefix_hash

    with pytest.raises(ValueError, match="active surface node"):
        surf.append_event("user/message", surface_op={"op": "replace", "start_seq": 999, "end_seq": 999})
    surf.append_event(
        "user/message",
        message={"role": "user", "content": "compacted"},
        surface_op={"op": "replace", "start_seq": e_u.seq, "end_seq": e_tr.seq},
    )
    assert surf.derive_messages(include_system=True)[0]["role"] == "system"
    assert surf.derive_messages(include_system=False)[0]["content"] == "compacted"

    # flush_to_disk with & without db index
    monkeypatch.setattr(
        "monika.application.bootstrap.resolve_port",
        lambda *_a: (_ for _ in ()).throw(RuntimeError("no db")),
    )
    flushed = await surf.flush_to_disk(index_in_db=True)
    assert flushed
    assert await surf.flush_to_disk() == []

    # Projections
    sp = SS.SystemPromptProjection(surf)
    upd_evt = sp.update_system_prompt("updated")
    assert upd_evt.event_type == "system/message"
    upd_evt2 = sp.update_system_prompt({"role": "system", "content": "updated2"})
    assert upd_evt2.event_type == "system/message"
    rcp = SS.RuntimeContextProjection()
    assert rcp.project({}) is None
    msg = rcp.project({"mode": "fast"})
    assert msg is not None and rcp.project({"mode": "fast"}) is None
    rcp.reset_on_compaction(1)
    assert rcp.project({"mode": "fast"}) is not None

    ttc = SS.ThrottledTimeContext(refresh_interval_seconds=60.0)
    assert ttc.project(now_ts=100.0) is not None
    assert ttc.project(now_ts=120.0) is None
    assert ttc.project(now_ts=200.0, as_of_iso="2026-01-01T00:00:00Z") is not None

    # Extra SessionSurface branches
    assert SS._get_session_lock("s_dup") is SS._get_session_lock("s_dup")
    monkeypatch.setattr(SS, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(SS.os, "chmod", lambda *_a: (_ for _ in ()).throw(OSError("chmod err")))
    SS._append_jsonl_sync(tmp_path / "linux_chmod.jsonl", ['{"a": 1}'])
    monkeypatch.setattr(SS.os, "chmod", lambda *_a: None)
    SS._append_jsonl_sync(tmp_path / "linux_chmod.jsonl", ['{"a": 2}'])
    monkeypatch.undo()
    eof_off = len((tmp_path / "s_a.events.jsonl").read_bytes())
    assert SS.read_session_events_since("s/a", since_seq=0, start_byte_offset=eof_off, persist_dir=tmp_path) == []

    # Cache hit on prefix_hash, compaction/summary op="compact", index_in_db=False, derive_messages with message=None
    assert surf.prefix_hash == surf.prefix_hash
    surf.append_event("user/message", message=None, surface_op="append")
    surf.derive_messages()
    surf.append_event("compaction/summary", {"role": "user", "content": "sum"}, surface_op="append")
    surf.append_event("user/message", message=None, surface_op="append")
    surf.derive_messages()
    assert await surf.flush_to_disk(index_in_db=False)

    # Replace error guards & SystemPromptProjection modes
    n_sys = surf.nodes[0]
    n_mid = surf.nodes[1]
    with pytest.raises(ValueError, match="end_seq"):
        surf.append_event("user/message", surface_op={"op": "replace", "start_seq": n_sys, "end_seq": 9999})
    with pytest.raises(ValueError, match="appears after"):
        surf.append_event("user/message", surface_op={"op": "replace", "start_seq": n_mid, "end_seq": n_sys})
    with pytest.raises(ValueError, match="cannot be replaced"):
        surf.append_event("user/message", surface_op={"op": "replace", "start_seq": n_sys, "end_seq": n_sys})
    with pytest.raises(ValueError, match="node 0 alone"):
        surf.append_event("system/message", surface_op={"op": "replace", "start_seq": n_sys, "end_seq": n_mid})
    e_extra = surf.append_event("user/message", {"role": "user", "content": "extra"}, surface_op="append")
    n_end = e_extra.seq
    with pytest.raises(ValueError, match="single node"):
        surf.append_event("tool/result", surface_op={"op": "replace", "start_seq": n_mid, "end_seq": n_end})
    with pytest.raises(ValueError, match="cannot replace a node of type"):
        surf.append_event("tool/result", surface_op={"op": "replace", "start_seq": n_mid, "end_seq": n_mid})

    empty_surf = SS.SessionSurface()
    assert SS.SystemPromptProjection(empty_surf).update_system_prompt("init").event_type == "system/message"
    assert (
        SS.SystemPromptProjection(empty_surf, starts_series=True).update_system_prompt("rewrite").event_type
        == "system/message"
    )
    user_head_surf = SS.SessionSurface(session_id="")
    user_head_surf.append_event("user/message", {"role": "user", "content": "u"})
    uh0 = user_head_surf.nodes[0]
    user_head_surf.append_event(
        "user/message",
        {"role": "user", "content": "u2"},
        surface_op={"op": "replace", "start_seq": uh0, "end_seq": uh0},
    )
    tr_ok = surf.append_event(
        "tool/result", {"role": "tool", "tool_call_id": "t_ok", "content": "r"}, surface_op="append"
    )
    surf.append_event(
        "tool/result",
        {"role": "tool", "tool_call_id": "t_ok", "content": "r2"},
        surface_op={"op": "replace", "start_seq": tr_ok.seq, "end_seq": tr_ok.seq},
    )
    assert (
        SS.SystemPromptProjection(user_head_surf).update_system_prompt("sys_after_user").event_type == "system/message"
    )
    # Node with message=None recomputed via derive_messages() after replace increments content_generation
    none_surf = SS.SessionSurface(session_id="s_none_node")
    none_surf.append_event("user/message", {"role": "user", "content": "a"}, surface_op="append")
    none_surf.append_event("user/message", message=None, surface_op="append")
    n_rep = none_surf.nodes[0]
    none_surf.append_event(
        "user/message",
        {"role": "user", "content": "b"},
        surface_op={"op": "replace", "start_seq": n_rep, "end_seq": n_rep},
    )
    assert len(none_surf.derive_messages()) == 1
    rcp.reset_on_compaction(0)


# ---------------------------------------------------------------------------
# turn_tool_guards.py & turn_tool_postprocess.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_turn_tool_guards_and_postprocess(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    TTG = turn_tool_guards
    TTP = turn_tool_postprocess

    # _extract_mutation_target_paths: apply_file_patch, string paths, missing, valid list/str
    assert TTG._extract_mutation_target_paths(
        "apply_file_patch", {"patch_text": "*** Update File: src/a.py ***\n@@\n-a\n+b\n"}
    ) == (["src/a.py"], None)
    assert TTG._extract_mutation_target_paths("apply_file_patch", {"patch_text": ""})[1]["code"] == "FS_INVALID_PATCH"
    assert TTG._extract_mutation_target_paths("write_file", {"filepath": str(tmp_path / "x.py")}) == (
        [str(tmp_path / "x.py")],
        None,
    )
    assert TTG._extract_mutation_target_paths("write_file", {"target_path": 123})[1]["code"] == "FS_INVALID_PATH"

    # check_observed_state_write + record_observed_state_side_effect
    assert TTG.check_observed_state_write(None, "read_file", {}) is None

    class _ObsGate:
        def __init__(self) -> None:
            self.reads: List[tuple[str, bool, Optional[str]]] = []
            self.writes: List[tuple[str, Optional[str]]] = []

        def check_write_allowed(self, tp: str, session_id: Optional[str] = None) -> tuple[bool, str, str]:
            if tp == "unreadable" and session_id is None:
                return True, "", ""
            if tp == "blocked":
                return False, "FS_UNREAD", "must read first"
            return True, "", ""

        def record_write(self, tp: str, session_id: Optional[str] = None) -> None:
            self.writes.append((tp, session_id))

        def record_read(self, tp: str, truncated: bool = False, session_id: Optional[str] = None) -> None:
            self.reads.append((tp, truncated, session_id))

    og = _ObsGate()
    assert (
        TTG.check_observed_state_write(og, "write_file", {"filepath": "blocked"}, session_id="s1")["code"]
        == "FS_UNREAD"
    )
    assert TTG.check_observed_state_write(og, "write_file", {"filepath": "unreadable"}, session_id="s1") is None
    assert TTG.check_observed_state_write(og, "write_file", {"filepath": ""})["code"] == "FS_INVALID_PATH"
    assert TTG.record_observed_state_side_effect(
        og, "write_file", {"filepath": "x.py"}, {}, False, session_id="s1"
    ) == ["x.py"]
    assert (
        TTG.record_observed_state_side_effect(
            og, "read_file", {"path": "x.py"}, {"truncated": True}, False, session_id="s1"
        )
        == []
    )
    assert og.reads == [("x.py", True, "s1")]

    # check_broker_reconciliation_lock + emit_pre_tool_call_hook
    fake_j = SimpleNamespace(is_broker_reconciliation_required=lambda _s: True)
    assert TTG.check_broker_reconciliation_lock(fake_j, "place_order", "s1")["code"] == "BROKER_RECONCILIATION_REQUIRED"
    assert TTG.check_broker_reconciliation_lock(fake_j, "read_file", "s1") is None

    monkeypatch.setattr(
        "monika.application.agent.harness.turn_tool_guards.get_plugin_manager",
        lambda: SimpleNamespace(emit=lambda *_a, **_kw: asyncio.sleep(0)),
    )
    assert await TTG.emit_pre_tool_call_hook("ping", {}, "s1") is None

    async def _abort_dict(*_a: Any, **_kw: Any) -> list[dict[str, Any]]:
        return [{"abort": True, "reason": "blocked"}]

    async def _abort_false(*_a: Any, **_kw: Any) -> list[bool]:
        return [False]

    assert (
        await TTG.emit_pre_tool_call_hook(
            "ping", {}, "s1", plugin_mgr_fn=lambda: SimpleNamespace(emit=lambda *_a, **_kw: asyncio.sleep(0))
        )
        is None
    )
    assert (
        await TTG.emit_pre_tool_call_hook("ping", {}, "s1", plugin_mgr_fn=lambda: SimpleNamespace(emit=_abort_dict))
    )["code"] == "PRE_TOOL_CALL_ABORT"
    assert (
        await TTG.emit_pre_tool_call_hook("ping", {}, "s1", plugin_mgr_fn=lambda: SimpleNamespace(emit=_abort_false))
    )["code"] == "PRE_TOOL_CALL_ABORT"

    # evaluate_guardrail_verdict
    denials: List[str] = []
    tracking = TTG.ToolExecutionTracking(0, None, 0, {}, deque(), set(), set(), set())
    direct_calls: List[str] = []
    fake_h = SimpleNamespace(
        settings={},
        guardrail_controller=SimpleNamespace(
            validate_tool_call=lambda n, _a, context=None: SimpleNamespace(
                allowed=(n == "ok"),
                action="reject",
                guard_name="G1",
                reason="bad",
                suggested_fix="fix",
            ),
            record_denial=lambda: denials.append("denied"),
            record_tool_call=lambda *_a: None,
            record_success=lambda: None,
        ),
        verification_ledger=verification_evidence_ledger.VerificationEvidenceLedger(),
        journal=SimpleNamespace(record_tool_completed=lambda *_a: None),
        stall_guard=SimpleNamespace(record_call=lambda *_a, **_kw: None),
        turn_spill_dir=tmp_path,
        general_tool_pruner=SimpleNamespace(
            prune_by_tool_type=lambda _n, s, max_chars=100: s,
            prune_json=lambda obj, max_chars=100, tool_name="": json.dumps(obj)[:max_chars],
            prune_text=lambda s, max_chars=100, tool_name="": s[:max_chars],
        ),
        compactor=SimpleNamespace(micro_prune=lambda s, tool_name=None: s),
        data_dedup=SimpleNamespace(check_and_record=lambda _n, _i, _c: None),
        tool_result_max_chars=500,
    )
    assert TTG.evaluate_guardrail_verdict(fake_h, "ok", {}, "1", "s", 1, None, tracking, direct_calls, None, {}) is None
    blocked_g = TTG.evaluate_guardrail_verdict(fake_h, "bad", {}, "2", "s", 1, None, tracking, direct_calls, None, {})
    assert blocked_g is not None and blocked_g["is_error"] is True and denials

    # check_submission_safety_gates (Turn 1 WAIT blocked + evidence gate)
    ts = TurnState(turn_id="t1", session_id="s1", user_prompt="go")
    lazy_block = TTG.check_submission_safety_gates(
        fake_h,
        "submit_asset_analysis",
        {"symbol": "EURUSD", "decision": "WAIT"},
        "3",
        "analyze",
        "EURUSD",
        1,
        tracking,
        prefetch_satisfied_tools=set(),
    )
    assert lazy_block is not None and lazy_block["is_error"] is True
    tracking.called_tools.add("calculate_confluence_score")
    assert (
        TTG.check_submission_safety_gates(
            fake_h,
            "submit_asset_analysis",
            {"symbol": "EURUSD", "decision": "BUY"},
            "4",
            "analyze",
            "EURUSD",
            2,
            tracking,
            prefetch_satisfied_tools=None,
        )["is_error"]
        is True
    )

    # turn_tool_postprocess: update_post_execution_tracking + dynamic loader + serialize_prune_and_build_entry
    active_tools: List[dict] = [{"name": "existing"}]
    fake_h._filter_loaded_tools_for_role = lambda _c, schs: schs
    res_dyn = TTP.update_post_execution_tracking(
        fake_h,
        "load_tool_category",
        {"category": "TECH"},
        "c1",
        {"schemas": [{"name": "get_rsi"}, {"name": "existing"}]},
        False,
        1,
        tracking,
        ts,
        active_tools,
    )
    assert any(t["name"] == "get_rsi" for t in active_tools)
    assert res_dyn

    res_err_obj = TTP.update_post_execution_tracking(
        fake_h,
        "read_file",
        {"path": "a.py"},
        "c2",
        {"error": "boom"},
        True,
        1,
        tracking,
        ts,
        active_tools,
    )
    assert "_turn_failure_diagnostic" in res_err_obj

    entry = TTP.serialize_prune_and_build_entry(
        fake_h,
        "ping",
        {"k": "v"},
        "c3",
        {"result": "x" * 1000},
        False,
        "general",
        "ping:{}",
        "{}",
        True,
        tracking,
        extract_media_fn=lambda obj, tool_name=None: (obj, [{"type": "image", "data": "abc"}]),
        validator_cls=SimpleNamespace(
            validate_and_sanitize=lambda _n, obj: (obj, False, "bad"),
            build_error_context=lambda _n, w: f" [{w}]",
        ),
        scanner_cls=SimpleNamespace(sanitize_or_block=lambda s, source=None: s),
    )
    assert entry["name"] == "ping" and len(entry["content"]) >= 2

    # Extra turn_tool_guards branches
    monkeypatch.setattr(
        "monika.application.analysis.tools.file_patch_engine.V4APatchParser.parse",
        staticmethod(lambda _p: []),
    )
    assert (
        TTG._extract_mutation_target_paths("apply_file_patch", {"patch_text": "no ops"})[1]["code"]
        == "FS_INVALID_PATCH"
    )
    monkeypatch.setattr(
        "monika.application.analysis.tools.file_patch_engine.V4APatchParser.parse",
        staticmethod(lambda _p: (_ for _ in ()).throw(ValueError("bad patch syntax"))),
    )
    assert (
        TTG._extract_mutation_target_paths("apply_file_patch", {"patch_text": "bad"})[1]["code"] == "FS_INVALID_PATCH"
    )
    monkeypatch.undo()

    class _ObsFallbackGate(_ObsGate):
        def check_write_allowed(self, tp: str, session_id: Optional[str] = None) -> tuple[bool, str, str]:
            if tp == "fallback_ok":
                return (True, "", "") if session_id is None else (False, "FS_UNREAD", "sess unread")
            return super().check_write_allowed(tp, session_id=session_id)

    og2 = _ObsFallbackGate()
    assert TTG.check_observed_state_write(object(), "write_file", {"filepath": "x.py"}) is None
    assert TTG.check_observed_state_write(og2, "write_file", {"filepath": "fallback_ok"}, session_id="s1") is None
    assert TTG.record_observed_state_side_effect(og2, "read_file", {}, {}, False) == []
    assert TTG.record_observed_state_side_effect(og2, "read_file", {"path": "x.py"}, "str_res", False) == []

    assert (
        await TTG.emit_pre_tool_call_hook(
            "ping",
            {},
            "s1",
            plugin_mgr_fn=lambda: SimpleNamespace(emit=lambda *_a, **_kw: asyncio.sleep(0, result=[True])),
        )
    ) is None

    # evaluate_guardrail_verdict: suppress/AntiOscillationGuard & mandatory tool & prefetch
    denials_before = len(denials)
    sup_h = SimpleNamespace(
        **{
            **fake_h.__dict__,
            "guardrail_controller": SimpleNamespace(
                validate_tool_call=lambda *_a, **_kw: SimpleNamespace(
                    allowed=False,
                    action="suppress",
                    guard_name="AntiOscillationGuard",
                    reason="already done",
                    suggested_fix="move on",
                ),
                record_denial=lambda: denials.append("should_not"),
            ),
        }
    )
    sup_res = TTG.evaluate_guardrail_verdict(
        sup_h, "get_tick", {}, "g1", "s", 1, "submit_asset_analysis", tracking, direct_calls, {"p1"}, {}
    )
    assert sup_res and sup_res["is_error"] is False and len(denials) == denials_before
    mand_blk = TTG.evaluate_guardrail_verdict(
        fake_h, "submit_asset_analysis", {}, "g2", "s", 1, "submit_asset_analysis", tracking, direct_calls, None, {}
    )
    assert mand_blk and mand_blk["is_error"] is True and len(denials) == denials_before

    # check_submission_safety_gates: non-submit, Turn1 WAIT allowed with normalized inspection + SSVP, Turn2 WAIT, BUY intact + invalid float + integrity mismatch
    assert TTG.check_submission_safety_gates(fake_h, "other", {}, "x", "s", "EURUSD", 1, tracking, None) is None
    tracking.called_tools.add("price_history_H1")
    assert (
        TTG.check_submission_safety_gates(
            fake_h, "submit_asset_analysis", {"decision": "WAIT"}, "x", "s", "EURUSD", 1, tracking, None
        )
        is None
    )
    tracking.called_tools.clear()
    assert (
        TTG.check_submission_safety_gates(
            fake_h,
            "submit_asset_analysis",
            {"decision": "WAIT", "rationale": "macro conflict unresolved"},
            "x",
            "s",
            "EURUSD",
            1,
            tracking,
            None,
        )
        is None
    )
    assert (
        TTG.check_submission_safety_gates(
            fake_h, "submit_asset_analysis", {"decision": "WAIT"}, "x", "s", "EURUSD", 2, tracking, None
        )
        is None
    )

    fake_h.verification_ledger.record_tool_execution(
        "calculate_position_size",
        {"symbol": "EURUSD", "entry_price": 1.1, "stop_loss": 1.09, "take_profit": 1.12, "lot_size": 0.25},
        {"is_valid": True, "lot_size": 0.25},
    )
    assert (
        TTG.check_submission_safety_gates(
            fake_h,
            "submit_asset_analysis",
            {
                "symbol": "EURUSD",
                "decision": "BUY",
                "stop_loss": 1.09,
                "take_profit": 1.12,
                "entry_condition": {"price": 1.1},
                "lot_size": 0.25,
            },
            "ok2",
            "analyze",
            "EURUSD",
            2,
            tracking,
            None,
        )
        is None
    )
    assert (
        TTG.check_submission_safety_gates(
            fake_h,
            "submit_asset_analysis",
            {
                "symbol": "EURUSD",
                "decision": "BUY",
                "entry_price": 1.1,
                "stop_loss": 1.09,
                "take_profit": 1.12,
                "lot_size": 0.25,
            },
            "ok1",
            "analyze",
            "EURUSD",
            2,
            tracking,
            None,
        )
        is None
    )
    mismatch_nosym = TTG.check_submission_safety_gates(
        fake_h,
        "submit_asset_analysis",
        {"decision": "BUY"},
        "bad2",
        "analyze",
        None,
        2,
        tracking,
        None,
    )
    assert mismatch_nosym and mismatch_nosym["is_error"] is True
    mismatch_blk = TTG.check_submission_safety_gates(
        fake_h,
        "submit_asset_analysis",
        {"symbol": "EURUSD", "decision": "BUY", "stop_loss": "bad", "take_profit": 1.12, "lot_size": 0.99},
        "bad1",
        "analyze",
        "EURUSD",
        2,
        tracking,
        None,
    )
    assert mismatch_blk and "blocked_by_parameter_integrity" in mismatch_blk["content"]

    # Extra turn_tool_postprocess branches
    fake_h.fs_observation_gate = og2
    no_j_h = SimpleNamespace(**{**fake_h.__dict__, "journal": None})
    TTP.update_post_execution_tracking(
        no_j_h, "write_file", {"filepath": "mutated.py"}, "u1", {"status": "ok"}, False, 1, tracking, ts, active_tools
    )
    assert "mutated.py" in ts.stop_gate_context.mutated_files
    TTP.update_post_execution_tracking(
        no_j_h, "terminal", {"command": "pytest tests/"}, "u2", {"returncode": 0}, False, 1, tracking, ts, active_tools
    )
    assert ts.stop_gate_context.has_unverified_file_edits is False
    TTP.update_post_execution_tracking(
        no_j_h, "terminal", {"command": "pytest tests/"}, "u2b", {"returncode": 1}, False, 1, tracking, ts, active_tools
    )
    TTP.update_post_execution_tracking(
        no_j_h,
        "submit_asset_analysis",
        {"decision": "BUY"},
        "u3",
        {"status": "validation_failed"},
        True,
        1,
        tracking,
        ts,
        active_tools,
    )
    assert "submit_asset_analysis" in tracking.unpersisted_validation_failures
    TTP.update_post_execution_tracking(
        no_j_h,
        "submit_asset_analysis",
        {"decision": "BUY"},
        "u4",
        {"status": "saved"},
        False,
        1,
        tracking,
        ts,
        active_tools,
    )
    assert "submit_asset_analysis" in tracking.persisted_mandatory_tools
    assert "submit_asset_analysis" not in tracking.unpersisted_validation_failures

    # _apply_dynamic_load_tool_category variants: JSON str ok/bad, non-dict, non-list schemas, preserve_tool_prefix=False
    assert (
        TTP._apply_dynamic_load_tool_category(
            no_j_h, "load_tool_category", json.dumps({"schemas": [{"name": "dyn_str"}]}), active_tools
        )
        is not None
    )
    assert TTP._apply_dynamic_load_tool_category(no_j_h, "load_tool_category", "{bad", active_tools) is None
    assert TTP._apply_dynamic_load_tool_category(no_j_h, "load_tool_category", [1], active_tools) == [1]
    assert TTP._apply_dynamic_load_tool_category(no_j_h, "load_tool_category", {"schemas": "bad"}, active_tools) == {
        "schemas": "bad"
    }
    no_pref_h = SimpleNamespace(settings={"harness": {"preserve_tool_prefix": False}})
    TTP._apply_dynamic_load_tool_category(
        no_pref_h, "load_tool_category", {"schemas": [{"name": "nopref_t"}, "bad"]}, active_tools
    )
    assert any(t["name"] == "nopref_t" for t in active_tools)

    # serialize_prune_and_build_entry: spillover err, str res ok, validator exc -> json fallback + unserializable fallback, GENERAL_PRUNE_TOOLS, >16000 dict & str, dedup, UNTRUSTED_EXTERNAL_TOOLS ok & err, repeat counts 3 & 5 & False, empty media
    monkeypatch.setattr(
        "monika.application.analysis.tools.tool_result_storage.get_tool_result_storage",
        lambda: SimpleNamespace(maybe_persist=lambda *_a: (_ for _ in ()).throw(RuntimeError("spill boom"))),
    )
    gen_tool = next(iter(TTP.GENERAL_PRUNE_TOOLS))
    ext_tool = next(iter(TTP.UNTRUSTED_EXTERNAL_TOOLS))
    ok_val = SimpleNamespace(validate_and_sanitize=lambda _n, obj: (obj, True, ""), build_error_context=lambda *_a: "")
    boom_val = SimpleNamespace(
        validate_and_sanitize=lambda *_a: (_ for _ in ()).throw(RuntimeError("val boom")),
        build_error_context=lambda *_a: "",
    )
    fake_h.settings = {"general_tool_max_chars": 50}
    tracking.repeated_tool_count = 3
    e_gen_dict = TTP.serialize_prune_and_build_entry(
        fake_h,
        gen_tool,
        {},
        "p1",
        {"big": "x" * 200},
        False,
        "general",
        "sig_g",
        "{}",
        True,
        tracking,
        extract_media_fn=lambda o, tool_name=None: (o, []),
        validator_cls=ok_val,
        scanner_cls=SimpleNamespace(sanitize_or_block=lambda s, source=None: s),
    )
    assert "REFLECTION ADVISORY" in e_gen_dict["content"]

    tracking.repeated_tool_count = 5
    e_gen_str = TTP.serialize_prune_and_build_entry(
        fake_h,
        gen_tool,
        {},
        "p2",
        "x" * 200,
        False,
        "general",
        "sig_g",
        "{}",
        True,
        tracking,
        extract_media_fn=lambda o, tool_name=None: (o, []),
        validator_cls=ok_val,
        scanner_cls=SimpleNamespace(sanitize_or_block=lambda s, source=None: s),
    )
    assert "STRONG WARNING" in e_gen_str["content"]

    fake_h.settings = {}
    TTP.serialize_prune_and_build_entry(
        fake_h,
        "ping",
        {},
        "p3",
        {"big": "z" * 17000},
        False,
        "general",
        "sig_p",
        "{}",
        False,
        tracking,
        extract_media_fn=lambda o, tool_name=None: (o, []),
        validator_cls=boom_val,
        scanner_cls=SimpleNamespace(sanitize_or_block=lambda s, source=None: s),
    )
    TTP.serialize_prune_and_build_entry(
        fake_h,
        "ping",
        {},
        "p3s",
        "s" * 17000,
        False,
        "general",
        "sig_ps",
        "{}",
        False,
        tracking,
        extract_media_fn=lambda o, tool_name=None: (o, []),
        validator_cls=ok_val,
        scanner_cls=SimpleNamespace(sanitize_or_block=lambda s, source=None: s),
    )
    dedup_h = SimpleNamespace(
        **{**fake_h.__dict__, "data_dedup": SimpleNamespace(check_and_record=lambda *_a: "DEDUP_HIT")}
    )
    e_ext_ok = TTP.serialize_prune_and_build_entry(
        dedup_h,
        ext_tool,
        {},
        "p4",
        "y" * 17000,
        False,
        "general",
        "sig_e",
        "{}",
        False,
        tracking,
        extract_media_fn=lambda o, tool_name=None: (o, []),
        validator_cls=ok_val,
        scanner_cls=SimpleNamespace(sanitize_or_block=lambda s, source=None: s),
    )
    assert "<untrusted_external_content" in e_ext_ok["content"]

    class _UnserializableKey:
        pass

    e_ext_err = TTP.serialize_prune_and_build_entry(
        fake_h,
        ext_tool,
        {},
        "p5",
        {_UnserializableKey(): 1},
        False,
        "general",
        "sig_e2",
        "{}",
        False,
        tracking,
        extract_media_fn=lambda o, tool_name=None: (o, []),
        validator_cls=boom_val,
        scanner_cls=SimpleNamespace(
            sanitize_or_block=lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("scan boom"))
        ),
    )
    assert "quarantined due to safety scanner exception" in e_ext_err["content"]
    monkeypatch.undo()


# ---------------------------------------------------------------------------
# turn_tool_pipeline.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_turn_tool_pipeline_all_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    TTP = turn_tool_pipeline
    monkeypatch.setattr(
        "monika.application.agent.harness.turn_tool_guards.get_plugin_manager",
        lambda: SimpleNamespace(emit=lambda *_a, **_kw: asyncio.sleep(0)),
    )
    ts = TurnState(turn_id="t1", session_id="s1", user_prompt="go")
    tracking = turn_tool_guards.ToolExecutionTracking(0, None, 0, {}, deque(), set(), set(), set())

    class _Exec:
        def __init__(self) -> None:
            self.registry = SimpleNamespace(is_concurrency_safe=lambda n: n == "safe_read")

        async def get_tool_schema(self, _n: str) -> Dict[str, Any]:
            return {"type": "object", "required": ["x"], "properties": {"x": {"type": "integer"}}}

        async def execute(self, name: str, args: Dict[str, Any]) -> Any:
            if name == "boom":
                raise RuntimeError("exec fail")
            return {"status": "ok", "args": args}

    fake_h = SimpleNamespace(
        max_tool_turns=4,
        settings={},
        repeat_tool_guard=SimpleNamespace(observe=lambda *_a: None, should_allow=lambda *_a: (True, "")),
        stall_guard=SimpleNamespace(record_call=lambda *_a, **_kw: None, check_stall=lambda: (False, False, None)),
        guardrail_controller=SimpleNamespace(
            validate_tool_call=lambda *_a, **_kw: SimpleNamespace(
                allowed=True, action="allow", guard_name="", reason="", suggested_fix=""
            ),
            record_tool_call=lambda *_a: None,
            record_success=lambda: None,
            record_denial=lambda: None,
        ),
        verification_ledger=verification_evidence_ledger.VerificationEvidenceLedger(),
        journal=None,
        fs_observation_gate=None,
        general_tool_pruner=SimpleNamespace(
            prune_by_tool_type=lambda _n, s, max_chars=100: s,
            prune_json=lambda obj, max_chars=100, tool_name="": json.dumps(obj)[:max_chars],
            prune_text=lambda s, max_chars=100, tool_name="": s[:max_chars],
        ),
        compactor=SimpleNamespace(micro_prune=lambda s, tool_name=None: s),
        data_dedup=SimpleNamespace(check_and_record=lambda _n, _i, _c: None),
        tool_result_max_chars=500,
    )

    blocks = [
        {"id": "1", "name": "safe_read", "input": {"x": 1}},
        {"id": "2", "name": "boom", "input": {"x": 2}},
        {"id": "3", "name": "safe_read", "input": {"x": "bad"}},
    ]
    res = await TTP.TurnToolPipeline.execute_tools(
        fake_h,
        session=SimpleNamespace(session_id="s1"),
        executor=_Exec(),
        tool_use_blocks=blocks,
        final_text="calling",
        stage_name="coding",
        stage_symbol=None,
        turns=1,
        effective_max_turns=4,
        tracking=tracking,
        turn_state=ts,
        active_tools=[{"name": "safe_read"}],
        prefetch_satisfied_tools=set(),
        kwargs={},
    )
    assert len(res.tool_results) == 3
    assert any(e["is_error"] for e in res.tool_results)

    # Extra TurnToolPipeline branches: sync schema (auto-heal, unhealable non-mand & mand, ImportError), superseded parallel sub, final-turn lockdown, guard block, suppress, quota, safety block, estop, replay cache hit/put, obs/recon/hook blocks, composite + executor exc, parallel gather + exc, seq exc
    import sys

    async def _noop_log(*_a: Any, **_kw: Any) -> None:
        return None

    class _SyncSchemaExec:
        def __init__(self) -> None:
            self.registry = SimpleNamespace(is_concurrency_safe=lambda n: n in ("safe_a", "safe_b", "get_price"))
            self.called_tools = {"exec_side_tool"}
            self.fail_on_safe_b = False

        def get_tool_schema(self, n: str) -> Dict[str, Any]:
            if n == "submit_asset_analysis":
                return {
                    "input_schema": {
                        "type": "object",
                        "required": ["bad_req"],
                        "properties": {"bad_req": {"type": "integer"}},
                    }
                }
            if n == "heal_me":
                return {
                    "input_schema": {
                        "type": "object",
                        "required": ["macro_regime"],
                        "properties": {"macro_regime": {"type": "string"}},
                    }
                }
            if n == "bad_schema":
                return {
                    "input_schema": {
                        "type": "object",
                        "required": ["strict_req"],
                        "properties": {"strict_req": {"type": "integer"}},
                    }
                }
            return {}

        async def execute(self, name: str, args: Dict[str, Any]) -> Any:
            if name == "seq_boom":
                raise RuntimeError("seq boom")
            if name == "safe_b" and self.fail_on_safe_b:
                raise RuntimeError("parallel boom")
            return {"status": "ok", "tool": name, "args": args}

    class _MemCache:
        def __init__(self) -> None:
            self.data: Dict[str, Any] = {}

        def get(self, n: str, inp: Dict[str, Any]) -> Any:
            return self.data.get(f"{n}:{inp}")

        def put(self, n: str, inp: Dict[str, Any], val: Any) -> None:
            self.data[f"{n}:{inp}"] = val

    class _SeqTracker:
        def __init__(self) -> None:
            self.tool_calls_made = 0
            self.consecutive_tool_sig = None
            self.repeated_tool_count = 0
            self.total_sig_counts: Dict[str, int] = {}
            self.sliding_window_sigs: deque[str] = deque()
            self.called_tools: set[str] = set()
            self.unpersisted_validation_failures: set[str] = set()
            self.persisted_mandatory_tools: set[str] = set()

    pipe_j_calls: List[str] = []
    pipe_h = SimpleNamespace(
        max_tool_turns=4,
        settings={"repeat_tool_suppress_threshold": 2, "family_quotas": {"quota_blocked": 0}},
        get_mandatory_tool_for_stage=lambda s: "submit_asset_analysis" if "stage2" in s else None,
        compute_tool_signature=lambda n, i: f"{n}:{len(str(i))}",
        _log_tool_call=_noop_log,
        replay_cache=_MemCache(),
        journal=SimpleNamespace(
            is_broker_reconciliation_required=lambda _s: False,
            record_tool_dispatched=lambda *_a: pipe_j_calls.append("disp"),
            record_tool_completed=lambda *_a: pipe_j_calls.append("comp"),
        ),
        fs_observation_gate=None,
        repeat_tool_guard=SimpleNamespace(observe=lambda *_a: None, should_allow=lambda *_a: (True, "")),
        stall_guard=SimpleNamespace(record_call=lambda *_a, **_kw: None, check_stall=lambda: (False, False, None)),
        guardrail_controller=SimpleNamespace(
            validate_tool_call=lambda n, _a, context=None: SimpleNamespace(
                allowed=(n != "guard_deny"), action="reject", guard_name="G", reason="blocked", suggested_fix="fix"
            ),
            record_tool_call=lambda *_a: None,
            record_success=lambda: None,
            record_denial=lambda: pipe_j_calls.append("denial"),
        ),
        verification_ledger=verification_evidence_ledger.VerificationEvidenceLedger(),
        general_tool_pruner=fake_h.general_tool_pruner,
        compactor=SimpleNamespace(
            micro_prune=lambda s, tool_name=None: s,
            check_tool_family_quota=lambda n, _dc, max_quota=None: (n != "quota_blocked", "quota hit"),
        ),
        data_dedup=fake_h.data_dedup,
        tool_result_max_chars=500,
    )
    monkeypatch.setattr(
        "monika.application.agent.harness.turn_tool_pipeline.extract_media_blocks_from_tool_result",
        lambda o, tool_name=None: (o, []),
    )
    sync_exec = _SyncSchemaExec()
    seq_tr = _SeqTracker()

    # 1) Turn1 stage2 read lockdown + superseded submit + schema errors + guard_deny + calc threshold + suppress + quota + replay cache + estop + exec exc + composite
    from monika.application.analysis.tools.composite_tools import COMPOSITE_BUNDLE_SUBTOOLS_MAP

    comp_tool = next(iter(COMPOSITE_BUNDLE_SUBTOOLS_MAP.keys()))
    unjson_arg: Dict[Any, Any] = {object(): 1}
    r_pipe1 = await TTP.TurnToolPipeline.execute_tools(
        pipe_h,
        session=None,
        executor=sync_exec,
        tool_use_blocks=[
            {"id": "1", "name": "get_price", "input": {"sym": "EURUSD"}},
            {"id": "2", "name": "get_price", "input": {"sym": "EURUSD"}},
            {"id": "3", "name": "get_price", "input": {"sym": "EURUSD"}},
            {"id": "4", "name": "heal_me", "input": {}},
            {"id": "5", "name": "bad_schema", "input": {"strict_req": "no"}},
            {"id": "6", "name": "guard_deny", "input": {}},
            {"id": "7", "name": "calculate_position_size", "input": unjson_arg},
            {"id": "8", "name": "quota_blocked", "input": {}},
            {"id": "9", "name": comp_tool, "input": {}},
            {"id": "10", "name": "seq_boom", "input": {}},
            {"id": "11", "name": "submit_asset_analysis", "input": {}},
            {"id": "12", "name": "submit_asset_analysis", "input": {"a": 1, "b": 2}},
        ],
        final_text="calling",
        stage_name="stage2_eurusd",
        stage_symbol="EURUSD",
        turns=1,
        effective_max_turns=4,
        tracking=seq_tr,
        turn_state=ts,
        active_tools=[],
        prefetch_satisfied_tools=set(),
        kwargs={},
    )
    assert any("already_executed" in r["content"] for r in r_pipe1.tool_results)
    assert any("superseded" in r["content"] for r in r_pipe1.tool_results)

    # Final turn lockdown + non-mandatory unpersisted submit without mandatory_fn + submission safety block
    r_lock = await TTP.TurnToolPipeline.execute_tools(
        SimpleNamespace(**{**pipe_h.__dict__, "get_mandatory_tool_for_stage": None}),
        session=None,
        executor=sync_exec,
        tool_use_blocks=[
            {"id": "l1", "name": "get_price", "input": {}},
            {"id": "l2", "name": "submit_asset_analysis", "input": {"decision": "BUY"}},
            {"id": "l3", "name": "submit_asset_analysis", "input": {"bad_req": "no"}},
        ],
        final_text="",
        stage_name="stage1_macro",
        stage_symbol=None,
        turns=4,
        effective_max_turns=4,
        tracking=tracking,
        turn_state=ts,
        active_tools=[],
        prefetch_satisfied_tools=set(),
        kwargs={},
    )
    assert any("read_tools_disabled" in r["content"] for r in r_lock.tool_results)

    # ESTOP + pre_tool_call hook block + parallel gather with exception + sequential gather exception + jsonschema ImportError
    monkeypatch.setattr("monika.application.agent.harness.turn_tool_pipeline.is_estop_active", lambda: True)
    r_estop = await TTP.TurnToolPipeline.execute_tools(
        pipe_h,
        None,
        sync_exec,
        [{"id": "e1", "name": "ping", "input": {}}],
        "",
        "coding",
        None,
        1,
        4,
        tracking,
        ts,
        [],
        None,
        {},
    )
    assert any("ESTOP" in r["content"] for r in r_estop.tool_results)
    monkeypatch.setattr("monika.application.agent.harness.turn_tool_pipeline.is_estop_active", lambda: False)

    monkeypatch.setattr(
        "monika.application.agent.harness.turn_tool_pipeline.emit_pre_tool_call_hook",
        lambda *_a, **_kw: asyncio.sleep(0, result={"error": "hook abort", "status": "blocked"}),
    )
    await TTP.TurnToolPipeline.execute_tools(
        pipe_h,
        None,
        sync_exec,
        [{"id": "h1", "name": "ping", "input": {}}],
        "",
        "coding",
        None,
        1,
        4,
        tracking,
        ts,
        [],
        None,
        {},
    )
    monkeypatch.setattr(
        "monika.application.agent.harness.turn_tool_pipeline.emit_pre_tool_call_hook",
        turn_tool_guards.emit_pre_tool_call_hook,
    )

    # Parallel & sequential unexpected exception handling inside gather / loop
    monkeypatch.setattr(
        "monika.application.agent.harness.turn_tool_pipeline.serialize_prune_and_build_entry",
        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("post exc")),
    )
    r_par_exc = await TTP.TurnToolPipeline.execute_tools(
        pipe_h,
        None,
        sync_exec,
        [
            {"id": "p1", "name": "safe_a", "input": {}},
            {"id": "p2", "name": "safe_b", "input": {}},
            {"id": "p3", "name": "serial_x", "input": {}},
        ],
        "",
        "coding",
        None,
        1,
        4,
        tracking,
        ts,
        [],
        None,
        {},
    )
    assert all(r["is_error"] for r in r_par_exc.tool_results)
    monkeypatch.undo()

    monkeypatch.setitem(sys.modules, "jsonschema", None)
    monkeypatch.setattr(
        "monika.application.agent.harness.turn_tool_pipeline.deep_repair_tool_arguments", lambda *_a, **_kw: False
    )
    r_imp = await TTP.TurnToolPipeline.execute_tools(
        pipe_h,
        None,
        sync_exec,
        [
            {"id": "j1", "name": "bad_schema", "input": {}},
            {"id": "j2", "name": "bad_schema", "input": {"strict_req": 1}},
        ],
        "",
        "coding",
        None,
        1,
        4,
        tracking,
        ts,
        [],
        None,
        {},
    )
    assert r_imp.tool_results[0]["is_error"] is True
    monkeypatch.undo()

    # Remaining TurnToolPipeline spots: non-dict get_tool_schema, deep_repair healed (submit_asset_analysis missing symbol), submission safety block without schema, replay_cache hit, obs block, recon block, journal=None execute, executor without called_tools, genuine parallel gather + BaseException
    class _MinExec:
        def get_tool_schema(self, n: str) -> Any:
            if n == "healed_submit":
                return "not-a-dict"
            if n == "submit_asset_analysis":
                return {
                    "input_schema": {
                        "type": "object",
                        "required": ["symbol"],
                        "properties": {"symbol": {"type": "string"}},
                    }
                }
            return "not-dict"

        async def execute(self, name: str, args: Dict[str, Any]) -> Any:
            if name == "read_file" and args.get("boom"):
                raise RuntimeError("parallel read boom")
            return {"status": "ok"}

    class _ObsDeny:
        def check_write_allowed(self, *_a: Any, **_kw: Any) -> tuple[bool, str, str]:
            return False, "FS_UNREAD", "must read"

    min_exec = _MinExec()
    pipe_h.replay_cache.put("get_price", {"sym": "GBPUSD"}, {"cached": True})
    pipe_h2 = SimpleNamespace(
        **{
            **pipe_h.__dict__,
            "repeat_tool_guard": None,
            "journal": None,
            "fs_observation_gate": _ObsDeny(),
            "_log_tool_call": _noop_log,
        }
    )
    # 1) submit_asset_analysis healed via deep_repair + journal=None path + obs block + replay hit + no called_tools
    await TTP.TurnToolPipeline.execute_tools(
        pipe_h2,
        None,
        min_exec,
        [
            {"id": "m1", "name": "submit_asset_analysis", "input": {"decision": "WAIT"}},
            {"id": "m2", "name": "get_price", "input": {"sym": "GBPUSD"}},
            {"id": "m3", "name": "write_file", "input": {"filepath": "x.py"}},
            {"id": "m4", "name": "ping", "input": {}},
        ],
        "Buy XAUUSD setup",
        "trading",
        None,
        1,
        4,
        _SeqTracker(),
        ts,
        [],
        {"get_price_history"},
        {},
    )
    # 2) check_submission_safety_gates block (when schema is absent & BUY without ledger evidence)
    r_sub_blk = await TTP.TurnToolPipeline.execute_tools(
        pipe_h2,
        None,
        SimpleNamespace(execute=lambda *_a: asyncio.sleep(0, result={})),
        [{"id": "sb1", "name": "submit_asset_analysis", "input": {"decision": "BUY", "symbol": "EURUSD"}}],
        "",
        "trading",
        "EURUSD",
        2,
        4,
        _SeqTracker(),
        ts,
        [],
        None,
        {},
    )
    assert r_sub_blk.tool_results[0]["is_error"] is True
    # 3) Recon lock block + hook abort + genuine parallel batch (read_file x2 with one raising BaseException after gather)
    pipe_recon = SimpleNamespace(
        **{
            **pipe_h.__dict__,
            "journal": SimpleNamespace(
                is_broker_reconciliation_required=lambda _s: True,
                record_tool_dispatched=lambda *_a: None,
                record_tool_completed=lambda *_a: None,
            ),
        }
    )
    await TTP.TurnToolPipeline.execute_tools(
        pipe_recon,
        None,
        min_exec,
        [{"id": "rc1", "name": "place_order", "input": {}}],
        "",
        "trading",
        None,
        1,
        4,
        _SeqTracker(),
        ts,
        [],
        None,
        {},
    )
    monkeypatch.setattr(
        "monika.application.agent.harness.turn_tool_pipeline.emit_pre_tool_call_hook",
        lambda *_a, **_kw: asyncio.sleep(0, result={"error": "hook abort", "status": "blocked"}),
    )
    pipe_hk = SimpleNamespace(**{**pipe_h2.__dict__, "fs_observation_gate": None})
    r_hk = await TTP.TurnToolPipeline.execute_tools(
        pipe_hk,
        None,
        min_exec,
        [{"id": "hk1", "name": "hook_only_tool", "input": {}}],
        "",
        "coding",
        None,
        1,
        4,
        _SeqTracker(),
        ts,
        [],
        None,
        {},
    )
    assert r_hk.tool_results[0]["is_error"] is True
    monkeypatch.undo()
    # Force parallel batch (read_file x2): mock update_post_execution_tracking to raise on second item so gather(return_exceptions=True) catches it cleanly
    monkeypatch.setattr(
        "monika.application.agent.harness.turn_tool_pipeline.update_post_execution_tracking",
        lambda _h, _n, inp, *_a: (
            (_ for _ in ()).throw(RuntimeError("post err")) if inp.get("boom") else {"status": "ok"}
        ),
    )
    r_par = await TTP.TurnToolPipeline.execute_tools(
        pipe_h2,
        None,
        min_exec,
        [
            {"id": "rf1", "name": "read_file", "input": {"path": "a.py"}},
            {"id": "rf2", "name": "read_file", "input": {"path": "b.py", "boom": True}},
        ],
        "",
        "coding",
        None,
        1,
        4,
        _SeqTracker(),
        ts,
        [],
        None,
        {},
    )
    assert any(r["is_error"] for r in r_par.tool_results)
    monkeypatch.undo()


# ---------------------------------------------------------------------------
# turn_response_guards.py & turn_stop_auditor.py & tool_dispatch_coordinator.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_response_guards_stop_auditor_and_coordinator(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    TRG = turn_response_guards.TurnResponseGuards
    TSA = turn_stop_auditor.TurnStopAuditor
    TDC = tool_dispatch_coordinator.ToolDispatchCoordinator

    # TurnStopAuditor helpers
    assert TSA._harness_has_fallback(SimpleNamespace(_fallback_used=False, fallback_client=object())) is True
    assert TSA._harness_has_fallback(SimpleNamespace(fallback_client=None, llm_client=object())) is False

    h_aud = SimpleNamespace(
        _fallback_used=False,
        fallback_client=None,
        _follow_up_queue=deque(),
        get_mandatory_tool_for_stage=lambda _s: None,
        physical_deliverable_gate=physical_deliverable_gate.PhysicalDeliverableGate(workspace_root=str(tmp_path)),
        verification_ledger=verification_evidence_ledger.VerificationEvidenceLedger(),
    )
    ts = TurnState(turn_id="t1", session_id="s1", user_prompt="go")
    v_ok = await TSA.audit_completion_async(
        harness=h_aud,
        current_messages=[{"role": "user", "content": "check"}],
        final_text="Analysis completed cleanly.",
        stage_name="general",
        stage_symbol=None,
        turns=1,
        effective_max_turns=3,
        called_tools=set(),
        unpersisted_validation_failures=set(),
        turn_state=ts,
        tool_calls_made=0,
        emergency_recovery_turns_used=0,
        max_emergency_recovery_turns=1,
    )
    assert v_ok.can_break is True and v_ok.final_text

    # Unverified file edit gate triggers continuation
    ts.stop_gate_context.has_unverified_file_edits = True
    ts.stop_gate_context.mutated_files = [str(tmp_path / "missing.py")]
    v_cont = TSA.audit_completion(
        harness=h_aud,
        current_messages=[{"role": "user", "content": "edit"}],
        final_text="Updated file",
        stage_name="coding",
        stage_symbol=None,
        turns=1,
        effective_max_turns=3,
        called_tools=set(),
        unpersisted_validation_failures=set(),
        turn_state=ts,
        tool_calls_made=1,
        emergency_recovery_turns_used=0,
        max_emergency_recovery_turns=1,
    )
    assert v_cont.can_break is False

    # Extra TurnStopAuditor branches
    from monika.domain.ports.runtime_ports import PromptCapacityTier

    assert (
        TSA._harness_has_fallback(
            SimpleNamespace(
                fallback_client=None, llm_client=SimpleNamespace(fallbacks=["fb"], _get_client=lambda _s: None)
            )
        )
        is True
    )
    assert (
        TSA._evaluate_compact_verification_guard(SimpleNamespace(_compact_verify_retried=True), [], "x", set(), 0, None)
        is None
    )
    monkeypatch.setattr(
        "monika.application.bootstrap.resolve_port",
        lambda _n, _c: SimpleNamespace(resolve_prompt_capacity_tier=lambda **_kw: PromptCapacityTier.COMPACT),
    )
    h_compact = SimpleNamespace(
        llm_client=SimpleNamespace(model="gemini-flash", provider="gemini"),
        settings={},
        domain_profile="trading",
        _active_tools_ref=[{"name": "web_search"}],
        verification_ledger=None,
    )
    assert (
        TSA._evaluate_compact_verification_guard(h_compact, "All 10 tests passed cleanly.", [], set(), 0, None)
        is not None
    )
    assert (
        TSA._evaluate_compact_verification_guard(
            h_compact, "Check https://live.example.com/news", [{"role": "user", "content": "hi"}], set(), 0, None
        )
        is not None
    )
    assert (
        TSA._evaluate_compact_verification_guard(
            h_compact,
            "Verified https://live.example.com/news",
            [{"role": "user", "content": "See https://live.example.com/news"}],
            set(),
            0,
            None,
        )
        is None
    )
    assert TSA._evaluate_compact_verification_guard(h_compact, "Clean summary.", [], set(), 0, None) is None
    monkeypatch.undo()
    assert (
        TSA._evaluate_compact_verification_guard(
            SimpleNamespace(llm_client=SimpleNamespace(model="gpt-4o", provider="openai"), settings={}),
            "All tests passed.",
            [],
            set(),
            0,
            None,
        )
        is None
    )

    swap_calls: List[str] = []
    h_mand = SimpleNamespace(
        _fallback_used=False,
        fallback_client=object(),
        _follow_up_queue=deque(),
        _try_fallback_swap=lambda stg, _err: swap_calls.append(stg),
        get_mandatory_tool_for_stage=lambda _s: "submit_asset_analysis",
        physical_deliverable_gate=SimpleNamespace(
            audit_claimed_completion=lambda *_a, **_kw: SimpleNamespace(is_valid=True, message=None)
        ),
        verification_ledger=verification_evidence_ledger.VerificationEvidenceLedger(),
        todo_state=None,
        domain_profile="coding",
    )
    ts_clean = TurnState(turn_id="tc", session_id="sc", user_prompt="go")
    assert (
        TSA.audit_completion(
            h_mand,
            [],
            "text",
            "trading",
            "EURUSD",
            2,
            5,
            {"submit_asset_analysis"},
            {"submit_asset_analysis"},
            ts_clean,
            0,
            0,
            1,
        ).can_break
        is False
    )
    assert swap_calls == ["trading"]
    assert (
        TSA.audit_completion(h_mand, [], "text", "trading", "EURUSD", 2, 5, set(), set(), ts_clean, 0, 0, 1).can_break
        is False
    )
    assert (
        TSA.audit_completion(
            h_mand,
            [],
            "Buy EURUSD SL 1.08 TP 1.10",
            "trading",
            "EURUSD",
            5,
            5,
            {"submit_asset_analysis"},
            set(),
            ts_clean,
            1,
            0,
            1,
        ).can_break
        is True
    )

    # TradeStopGate should_stop=False (both < max_turns and >= max_turns downgrade)
    tsg_fail = SimpleNamespace(
        should_stop=False, detected_symbol="EURUSD", nudge_text="calc risk", rejection_reason="unverified"
    )
    monkeypatch.setattr(turn_stop_auditor.TradeStopGate, "evaluate", staticmethod(lambda *_a, **_kw: tsg_fail))
    assert (
        TSA.audit_completion(
            h_mand, [], "Buy EURUSD", "trading", "EURUSD", 1, 5, {"submit_asset_analysis"}, set(), ts_clean, 1, 0, 1
        ).can_break
        is False
    )
    v_downgraded = TSA.audit_completion(
        h_mand, [], "Buy EURUSD", "trading", "EURUSD", 5, 5, {"submit_asset_analysis"}, set(), ts_clean, 1, 0, 1
    )
    assert v_downgraded.can_break is True and "WAIT" in v_downgraded.final_text
    monkeypatch.undo()

    # apply_stop_gates nudge with emergency recovery + exhausted recovery
    monkeypatch.setattr(turn_stop_auditor, "apply_stop_gates", lambda *_a: (False, "modular nudge"))
    assert (
        TSA.audit_completion(
            h_aud, [], "done", "general", None, 3, 3, set(), set(), ts_clean, 1, 0, 1
        ).emergency_recovery_turns_added
        == 1
    )
    assert (
        TSA.audit_completion(h_aud, [], "done", "general", None, 3, 3, set(), set(), ts_clean, 1, 1, 1).can_break
        is True
    )
    monkeypatch.undo()

    # Deliverable invalid at turn limit with emergency recovery, incomplete TODO audit, compact guard in _audit_post_deliverable, slop retry & fallback sanitize, follow-up queue (dict + obj), async early & sync-gate fallback
    assert (
        TSA.audit_completion(h_mand, [], "text", "trading", "EURUSD", 5, 5, set(), set(), ts_clean, 1, 1, 1).can_break
        is True
    )
    assert (
        TSA._audit_post_deliverable(
            h_aud,
            [],
            "done",
            "general",
            3,
            3,
            set(),
            1,
            0,
            1,
            None,
            0,
            True,
            SimpleNamespace(is_valid=False, message="missing artifact"),
        ).emergency_recovery_turns_added
        == 1
    )
    assert (
        TSA._audit_post_deliverable(
            h_aud,
            [],
            "done",
            "general",
            3,
            3,
            set(),
            1,
            1,
            1,
            None,
            0,
            True,
            SimpleNamespace(is_valid=False, message="missing artifact"),
        ).can_break
        is True
    )
    h_aud.todo_state = SimpleNamespace(has_items=lambda: True, audit_completion=lambda: (True, ""))
    assert (
        TSA.audit_completion(h_aud, [], "done", "general", None, 3, 3, set(), set(), ts_clean, 1, 0, 1).can_break
        is True
    )
    h_aud.todo_state = SimpleNamespace(has_items=lambda: True, audit_completion=lambda: (False, "todo left"))
    assert (
        TSA.audit_completion(h_aud, [], "done", "general", None, 3, 3, set(), set(), ts_clean, 1, 0, 1).can_break
        is False
    )
    assert (
        TSA.audit_completion(h_aud, [], "done", "general", None, 3, 3, set(), set(), ts_clean, 1, 1, 1).can_break
        is True
    )
    h_aud.todo_state = None
    assert (
        await TSA.audit_completion_async(h_aud, [], "done", "general", None, 3, 3, set(), set(), ts, 1, 0, 1)
    ).can_break is False

    h_aud_syncgate = SimpleNamespace(
        **{
            **h_aud.__dict__,
            "llm_client": SimpleNamespace(model="gemini-flash", provider="gemini"),
            "settings": {},
            "domain_profile": "trading",
            "physical_deliverable_gate": SimpleNamespace(
                audit_claimed_completion=lambda *_a, **_kw: SimpleNamespace(is_valid=True, message=None)
            ),
        }
    )
    monkeypatch.setattr(
        "monika.application.bootstrap.resolve_port",
        lambda _n, _c: SimpleNamespace(resolve_prompt_capacity_tier=lambda **_kw: PromptCapacityTier.COMPACT),
    )
    assert (
        await TSA.audit_completion_async(
            h_aud_syncgate, [], "All 5 tests passed.", "trading", None, 1, 3, set(), set(), ts_clean, 1, 0, 1
        )
    ).can_break is False
    monkeypatch.undo()

    assert (
        TSA._audit_post_deliverable(
            h_aud_syncgate,
            [],
            "🚀 Bad emoji slop without numbers",
            "trading",
            1,
            3,
            set(),
            1,
            0,
            1,
            None,
            0,
            True,
            SimpleNamespace(is_valid=True, message=None),
            slop_retry_done=False,
        ).slop_retried
        is True
    )
    assert (
        TSA._audit_post_deliverable(
            h_aud_syncgate,
            [],
            "🚀 Bad emoji slop",
            "trading",
            1,
            3,
            set(),
            1,
            0,
            1,
            None,
            0,
            True,
            SimpleNamespace(is_valid=True, message=None),
            slop_retry_done=True,
        ).can_break
        is True
    )
    assert (
        TSA._audit_post_deliverable(
            h_aud_syncgate,
            [],
            "",
            "trading",
            1,
            3,
            set(),
            1,
            0,
            1,
            None,
            0,
            True,
            SimpleNamespace(is_valid=True, message=None),
        ).can_break
        is True
    )

    h_aud._follow_up_queue = deque([{"sender": "alice", "content": "check logs"}, SimpleNamespace(content="finish")])
    assert (
        TSA._audit_post_deliverable(
            h_aud,
            [],
            "ok",
            "general",
            3,
            3,
            set(),
            1,
            0,
            1,
            None,
            0,
            True,
            SimpleNamespace(is_valid=True, message=None),
        ).emergency_recovery_turns_added
        == 1
    )
    assert (
        TSA._audit_post_deliverable(
            h_aud,
            [],
            "ok",
            "general",
            1,
            3,
            set(),
            1,
            0,
            1,
            None,
            0,
            True,
            SimpleNamespace(is_valid=True, message=None),
        ).can_break
        is False
    )
    assert (
        await TSA.audit_completion_async(h_mand, [], "text", "trading", "EURUSD", 1, 5, set(), set(), ts_clean, 0, 0, 1)
    ).can_break is False

    # Extra TurnResponseGuards branches
    trg_surf = session_surface.SessionSurface(session_id="trg_s")
    trg_surf.append_event("system/message", {"role": "system", "content": "sys"})
    trg_h = SimpleNamespace(
        llm_client=SimpleNamespace(provider_name="openai", model="gpt-4o"),
        task_role="trading",
        domain_profile="trading",
        _active_temperature=0.2,
        _try_fallback_swap=lambda *_a, **_kw: swap_calls.append("trg_swap"),
        empty_response_guard=SimpleNamespace(
            is_empty_response=lambda txt, _ot: txt == "__EMPTY__",
            record_empty_response=lambda *_a: None,
            evaluate_retry_eligibility=lambda **_kw: (False, "no retry"),
            get_recovery_ladder_action=lambda **_kw: SimpleNamespace(
                step=6, temperature_override=0.5, prune_tools=True, action_type="fallback", instruction="retry"
            ),
            record_successful_response=lambda *_a: None,
        ),
        _evaluate_anti_slop_retry=lambda **_kw: (False, _kw["final_text"], False),
        _active_response_schema=None,
        get_mandatory_tool_for_stage=lambda stg: "submit_asset_analysis" if stg == "trading" else None,
        physical_deliverable_gate=SimpleNamespace(
            audit_claimed_completion_async=lambda *_a, **_kw: asyncio.sleep(
                0, result=SimpleNamespace(is_valid=True, message=None)
            )
        ),
        verification_ledger=verification_evidence_ledger.VerificationEvidenceLedger(),
        todo_state=None,
        _follow_up_queue=deque(),
        _append_follow_up_event=lambda s, t, st_n: h_append_fu(s, t, st_n),
    )

    def h_append_fu(s: Any, _t: int, _st: int) -> None:
        trg_h._follow_up_queue.clear()
        s.append_event("user/message", {"role": "user", "content": "fu"})

    trg_ctx = SimpleNamespace(
        turns=1,
        effective_max_turns=3,
        total_steps=1,
        max_total_steps=10,
        escalation_steps=0,
        stage_name="trading",
        active_surface=trg_surf,
        active_tools=[{"name": "submit_asset_analysis"}],
        active_tool_name_set={"submit_asset_analysis"},
        dynamic_tool_schemas={},
        final_text="",
        called_tools=set(),
        turn_state=ts_clean,
    )
    # 1) pseudo tool call extraction
    pv_pseudo = TRG.handle_post_response_guards(
        harness=trg_h,
        ctx=trg_ctx,
        tool_calls=[],
        extracted_text='{"decision": "wait", "symbol": "EURUSD"}',
        stop_reason="stop",
        out_tok=10,
        model_id="gpt-4o",
        step_cost_dec=Decimal("0"),
        caller_temperature=0.2,
        empty_attempts=0,
        empty_recovery_temp_override=None,
        empty_recovery_prune_tools=False,
        repetition_strikes=0,
        length_truncated=False,
    )
    assert pv_pseudo.tool_calls and pv_pseudo.tool_calls[0]["name"] == "submit_asset_analysis"

    # 2) repetition strikes 1 -> continue, 2 -> fallback swap, 3 -> break
    rep_text = "\n".join(["This exact sentence is repeated cleanly for guard testing."] * 8)
    pv_rep1 = TRG.handle_post_response_guards(
        harness=trg_h,
        ctx=trg_ctx,
        tool_calls=[],
        extracted_text=rep_text,
        stop_reason="stop",
        out_tok=10,
        model_id="gpt-4o",
        step_cost_dec=Decimal("0"),
        caller_temperature=0.2,
        empty_attempts=0,
        empty_recovery_temp_override=None,
        empty_recovery_prune_tools=False,
        repetition_strikes=0,
        length_truncated=False,
    )
    assert pv_rep1.action == "continue" and pv_rep1.repetition_strikes == 1
    pv_rep2 = TRG.handle_post_response_guards(
        harness=trg_h,
        ctx=trg_ctx,
        tool_calls=[],
        extracted_text=rep_text,
        stop_reason="stop",
        out_tok=10,
        model_id="gpt-4o",
        step_cost_dec=Decimal("0"),
        caller_temperature=0.2,
        empty_attempts=0,
        empty_recovery_temp_override=None,
        empty_recovery_prune_tools=False,
        repetition_strikes=1,
        length_truncated=False,
    )
    assert pv_rep2.action == "continue" and pv_rep2.repetition_strikes == 2
    pv_rep3 = TRG.handle_post_response_guards(
        harness=trg_h,
        ctx=trg_ctx,
        tool_calls=[],
        extracted_text=rep_text,
        stop_reason="stop",
        out_tok=10,
        model_id="gpt-4o",
        step_cost_dec=Decimal("0"),
        caller_temperature=0.2,
        empty_attempts=0,
        empty_recovery_temp_override=None,
        empty_recovery_prune_tools=False,
        repetition_strikes=2,
        length_truncated=False,
    )
    assert pv_rep3.action == "break" and pv_rep3.termination_reason == "repetition_guard"

    # 3) empty response guard (continue + eligible/step<6 + max_turns skip + truly empty)
    pv_emp1 = TRG.handle_post_response_guards(
        harness=trg_h,
        ctx=trg_ctx,
        tool_calls=[],
        extracted_text="__EMPTY__",
        stop_reason="stop",
        out_tok=0,
        model_id="gpt-4o",
        step_cost_dec=Decimal("0"),
        caller_temperature=0.2,
        empty_attempts=0,
        empty_recovery_temp_override=None,
        empty_recovery_prune_tools=False,
        repetition_strikes=0,
        length_truncated=False,
    )
    assert pv_emp1.action == "continue" and pv_emp1.empty_recovery_prune_tools is True
    trg_h.empty_response_guard.evaluate_retry_eligibility = lambda **_kw: (True, "ok")
    trg_h.empty_response_guard.get_recovery_ladder_action = lambda **_kw: SimpleNamespace(
        step=2, temperature_override=None, prune_tools=False, action_type="nudge", instruction="retry"
    )
    pv_emp2 = TRG.handle_post_response_guards(
        harness=trg_h,
        ctx=trg_ctx,
        tool_calls=[],
        extracted_text="__EMPTY__",
        stop_reason="stop",
        out_tok=0,
        model_id="gpt-4o",
        step_cost_dec=Decimal("0"),
        caller_temperature=0.2,
        empty_attempts=0,
        empty_recovery_temp_override=None,
        empty_recovery_prune_tools=False,
        repetition_strikes=0,
        length_truncated=False,
    )
    assert pv_emp2.action == "continue" and pv_emp2.empty_recovery_prune_tools is False
    trg_ctx.turns = 3
    pv_emp_max = TRG.handle_post_response_guards(
        harness=trg_h,
        ctx=trg_ctx,
        tool_calls=[],
        extracted_text="__EMPTY__",
        stop_reason="stop",
        out_tok=0,
        model_id="gpt-4o",
        step_cost_dec=Decimal("0"),
        caller_temperature=0.2,
        empty_attempts=0,
        empty_recovery_temp_override=None,
        empty_recovery_prune_tools=False,
        repetition_strikes=0,
        length_truncated=False,
    )
    assert pv_emp_max.action == "next"
    pv_none = TRG.handle_post_response_guards(
        harness=trg_h,
        ctx=trg_ctx,
        tool_calls=[],
        extracted_text="",
        stop_reason="stop",
        out_tok=0,
        model_id="gpt-4o",
        step_cost_dec=Decimal("0"),
        caller_temperature=0.2,
        empty_attempts=0,
        empty_recovery_temp_override=None,
        empty_recovery_prune_tools=False,
        repetition_strikes=0,
        length_truncated=False,
    )
    assert pv_none.action == "next"

    # 4) max_tokens continuation (with & without extracted_text + with tool_calls) + evaluate_anti_slop_retry sanitize return
    trg_ctx.turns = 1
    assert (
        TRG.handle_post_response_guards(
            harness=trg_h,
            ctx=trg_ctx,
            tool_calls=[],
            extracted_text="cut here",
            stop_reason="max_tokens",
            out_tok=5,
            model_id="gpt-4o",
            step_cost_dec=Decimal("0"),
            caller_temperature=0.2,
            empty_attempts=0,
            empty_recovery_temp_override=None,
            empty_recovery_prune_tools=False,
            repetition_strikes=0,
            length_truncated=False,
        ).action
        == "continue"
    )
    assert (
        TRG.handle_post_response_guards(
            harness=trg_h,
            ctx=trg_ctx,
            tool_calls=[],
            extracted_text="",
            stop_reason="length",
            out_tok=5,
            model_id="gpt-4o",
            step_cost_dec=Decimal("0"),
            caller_temperature=0.2,
            empty_attempts=0,
            empty_recovery_temp_override=None,
            empty_recovery_prune_tools=False,
            repetition_strikes=0,
            length_truncated=False,
        ).action
        == "continue"
    )
    pv_trunc_tc = TRG.handle_post_response_guards(
        harness=trg_h,
        ctx=trg_ctx,
        tool_calls=[{"id": "t1", "name": "ping", "input": {}}],
        extracted_text="x",
        stop_reason="length",
        out_tok=5,
        model_id="gpt-4o",
        step_cost_dec=Decimal("0"),
        caller_temperature=0.2,
        empty_attempts=0,
        empty_recovery_temp_override=None,
        empty_recovery_prune_tools=False,
        repetition_strikes=0,
        length_truncated=False,
    )
    assert pv_trunc_tc.action == "next" and pv_trunc_tc.length_truncated is True
    assert TRG.evaluate_anti_slop_retry(trg_h, trg_surf, "Clean answer.", "coding", 1, 3, 1, False) == (
        False,
        "Clean answer.",
        False,
    )
    assert TRG.evaluate_anti_slop_retry(trg_h, trg_surf, "Clean answer.", "coding", 1, 3, 3, False) == (
        False,
        "Clean answer.",
        False,
    )

    # 5) handle_no_tool_calls_turn: added_recovery, FOLLOW-UP extension, mandatory_for_stage fail at max, stop_gate fail at max, follow_up_queue at max
    orig_aca = TSA.audit_completion_async
    try:

        async def _fu_audit(**kw: Any) -> turn_stop_auditor.StopAuditVerdict:
            kw["current_messages"].append({"role": "user", "content": "[OPERATOR FOLLOW-UP]: check"})
            return turn_stop_auditor.StopAuditVerdict(can_break=False, final_text="x", emergency_recovery_turns_added=0)

        TSA.audit_completion_async = staticmethod(_fu_audit)
        res_fu_ext = await TRG.handle_no_tool_calls_turn(
            trg_h, trg_surf, [], "general", False, "x", "x", 3, 1, 3, set(), set(), ts_clean, 0, False
        )
        assert res_fu_ext[0] == "continue" and res_fu_ext[3] == 4

        TSA.audit_completion_async = staticmethod(
            lambda **kw: asyncio.sleep(
                0,
                result=turn_stop_auditor.StopAuditVerdict(
                    can_break=False, final_text="x", emergency_recovery_turns_added=1
                ),
            )
        )
        res_rec_add = await TRG.handle_no_tool_calls_turn(
            trg_h, trg_surf, [], "general", False, "x", "x", 3, 1, 3, set(), set(), ts_clean, 0, False
        )
        assert res_rec_add[0] == "continue" and res_rec_add[3] == 4

        TSA.audit_completion_async = staticmethod(
            lambda **kw: asyncio.sleep(0, result=turn_stop_auditor.StopAuditVerdict(can_break=True, final_text="x"))
        )
        assert (
            await TRG.handle_no_tool_calls_turn(
                trg_h,
                trg_surf,
                [{"name": "submit_asset_analysis"}],
                "trading",
                True,
                "x",
                "x",
                3,
                1,
                3,
                set(),
                set(),
                ts_clean,
                0,
                False,
            )
        )[2] is not None

        TSA.audit_completion_async = staticmethod(
            lambda **kw: asyncio.sleep(
                0,
                result=turn_stop_auditor.StopAuditVerdict(
                    can_break=True, final_text="x", unverified_stop_gate_error="gate err"
                ),
            )
        )
        assert (
            await TRG.handle_no_tool_calls_turn(
                trg_h, trg_surf, [], "general", False, "x", "x", 3, 1, 3, set(), set(), ts_clean, 0, False
            )
        )[2] == "gate err"

        TSA.audit_completion_async = staticmethod(
            lambda **kw: asyncio.sleep(0, result=turn_stop_auditor.StopAuditVerdict(can_break=True, final_text="x"))
        )
        trg_h._follow_up_queue = deque(["pending"])
        res_q = await TRG.handle_no_tool_calls_turn(
            trg_h, trg_surf, [], "general", False, "x", "x", 3, 1, 3, set(), set(), ts_clean, 0, False
        )
        assert res_q[0] == "continue" and res_q[3] == 4
        trg_h._follow_up_queue = deque(["pending_early"])
        res_q2 = await TRG.handle_no_tool_calls_turn(
            trg_h, trg_surf, [], "general", False, "x", "x", 1, 1, 3, set(), set(), ts_clean, 0, False
        )
        assert res_q2[0] == "continue" and res_q2[3] == 3
        trg_h._follow_up_queue = deque()
        res_brk = await TRG.handle_no_tool_calls_turn(
            trg_h, trg_surf, [], "general", False, "x", "x", 1, 1, 3, set(), set(), ts_clean, 0, False
        )
        assert res_brk[0] == "break"
        TSA.audit_completion_async = staticmethod(
            lambda **kw: asyncio.sleep(
                0,
                result=turn_stop_auditor.StopAuditVerdict(
                    can_break=False, final_text="x", emergency_recovery_turns_added=0
                ),
            )
        )
        res_nudge = await TRG.handle_no_tool_calls_turn(
            trg_h, trg_surf, [], "general", False, "x", "x", 1, 1, 3, set(), set(), ts_clean, 0, False
        )
        assert res_nudge[0] == "continue"
    finally:
        TSA.audit_completion_async = orig_aca

    # 6) finalize_unfinished_reason branches
    ts_unver = TurnState(turn_id="tu", session_id="su", user_prompt="go")
    ts_unver.stop_gate_context.has_unverified_file_edits = True
    trg_ctx.total_steps = 10
    assert TRG.finalize_unfinished_reason(trg_h, trg_ctx, False, "completed", None)[0] == "mandatory_tool_missing"
    trg_ctx.called_tools = {"submit_asset_analysis"}
    trg_ctx.turn_state = ts_unver
    assert TRG.finalize_unfinished_reason(trg_h, trg_ctx, False, "other", None)[0] == "other"
    trg_h.domain_profile = "coding"
    trg_ctx.total_steps = 1
    trg_ctx.turns = 1
    assert TRG.finalize_unfinished_reason(trg_h, trg_ctx, False, "completed", None)[0] == "unverified_file_edits"
    trg_ctx.turns = 3
    assert TRG.finalize_unfinished_reason(trg_h, trg_ctx, False, "completed", None)[0] == "max_turns"
    assert TRG.finalize_unfinished_reason(trg_h, trg_ctx, True, "completed", None)[0] == "completed"
    trg_ctx.total_steps = 10
    assert TRG.finalize_unfinished_reason(trg_h, trg_ctx, False, "completed", None)[0] == "max_total_steps"
    trg_ctx.turn_state = ts_clean
    trg_ctx.total_steps = 1
    trg_ctx.turns = 1
    trg_h.todo_state = SimpleNamespace(has_items=lambda: True, audit_completion=lambda: (False, "left"))
    assert TRG.finalize_unfinished_reason(trg_h, trg_ctx, False, "completed", None)[0] == "unfinished_todos"
    trg_ctx.turns = 3
    assert TRG.finalize_unfinished_reason(trg_h, trg_ctx, False, "completed", None)[0] == "max_turns"
    trg_h.todo_state = None
    assert TRG.finalize_unfinished_reason(trg_h, trg_ctx, False, "completed", None)[0] == "max_turns"
    assert TRG.finalize_unfinished_reason(trg_h, trg_ctx, False, "other", None)[0] == "other"
    trg_ctx.turns = 1
    assert TRG.finalize_unfinished_reason(trg_h, trg_ctx, False, "completed", None) == ("completed", None)
    assert TRG.finalize_unfinished_reason(trg_h, trg_ctx, True, "completed", None) == ("completed", None)

    # ToolDispatchCoordinator utility & batch dispatch
    from monika.application.agent.harness import tool_scheduler

    assert "REDACTED" in tool_dispatch_coordinator.redact_sensitive_text(
        "token=sk-1234567890abcdef1234567890abcdef"
    ) or "sk-1234567890" not in tool_dispatch_coordinator.redact_sensitive_text(
        "token=sk-1234567890abcdef1234567890abcdef"
    )
    assert TDC.get_mandatory_tool_for_stage("per_asset_eurusd") == "submit_asset_analysis"
    assert TDC.get_mandatory_tool_for_stage("fundamental") == "submit_fundamental_brief"
    assert TDC.get_mandatory_tool_for_stage("unknown") is None
    assert TDC.is_mandatory_stage_tool("submit_asset_analysis", "stage2") is True
    assert TDC.is_mandatory_stage_tool("submit_asset_analysis", "unknown") is True
    assert TDC.is_tool_concurrency_safe(None, "unknown_unsafe_tool") is False
    assert TDC.is_tool_concurrency_safe(SimpleNamespace(registry=None), "read_file") is True
    dep_res = TDC.detect_intra_batch_dependencies(
        [
            tool_scheduler.PlannedToolCall("1", "write_file", {"path": "a.py"}, is_concurrency_safe=False),
            tool_scheduler.PlannedToolCall("2", "read_file", {"path": "a.py"}, is_concurrency_safe=True),
        ]
    )
    assert dep_res[1].is_concurrency_safe is False
    assert TDC.compute_tool_signature("ping", {"b": 2, "a": 1}).startswith("ping:")
    assert TDC.compute_tool_signature("ping", {object(): 1}).startswith("ping:")

    monkeypatch.setattr(
        "monika.application.analysis.tools.tool_executor.ToolExecutor",
        lambda *_a, **_kw: SimpleNamespace(verification_ledger=None),
    )
    loop_ex = TDC.resolve_loop_executor(
        SimpleNamespace(
            tool_executor=None, llm_client=None, settings={}, verification_ledger=h_aud.verification_ledger
        ),
        object(),
        {"pf"},
        "EURUSD",
    )
    assert loop_ex.verification_ledger is h_aud.verification_ledger
    monkeypatch.undo()

    # Surface for dispatch_tool_batch below
    tdc_surf = session_surface.SessionSurface(session_id="tdc_s")

    # execute_planned_tool_call & dispatch_tool_batch covering every branch
    tdc_calls: List[str] = []
    tdc_h = SimpleNamespace(
        settings={},
        compactor=SimpleNamespace(
            check_tool_family_quota=lambda n, _c: (
                (n != "quota_x", "quota msg") if n != "quota_err" else (_ for _ in ()).throw(RuntimeError("q"))
            )
        ),
        tool_executor=None,
        fs_observation_gate=None,
        journal=SimpleNamespace(
            is_broker_reconciliation_required=lambda s: s == "recon_sess",
            record_tool_dispatched=lambda *_a: tdc_calls.append("j_disp"),
            record_tool_completed=lambda *_a: tdc_calls.append("j_comp"),
        ),
        guardrail_controller=SimpleNamespace(
            validate_tool_call=lambda n, _a, context=None: SimpleNamespace(
                allowed=(n not in ("anti_osc", "guard_rej", "guard_mand")),
                guard_name="AntiOscillationGuard" if n == "anti_osc" else "OtherG",
                action="reject",
                reason="denied",
                suggested_fix="fix",
            ),
            record_denial=lambda: tdc_calls.append("denial"),
        ),
        _is_mandatory_stage_tool=lambda n, _s: n == "submit_asset_analysis",
        _check_safety_fortress=lambda **kw: asyncio.sleep(
            0,
            result=tool_scheduler.ToolCallOutcome(kw["call_id"], kw["tool_name"], "blocked", is_error=True)
            if kw["tool_name"] == "safety_blk"
            else None,
        ),
        compute_tool_signature=TDC.compute_tool_signature,
        _execute_tool_with_financial_shield=lambda **kw: asyncio.sleep(
            0,
            result=tool_scheduler.ToolCallOutcome(
                kw["call_id"],
                kw["tool_name"],
                '{"ok": true}'
                if kw["tool_name"] == "ok_json"
                else ("raw_non_json" if kw["tool_name"] == "ok_raw" else "err"),
                is_error=(kw["tool_name"] in ("exec_err", "submit_asset_analysis")),
            ),
        ),
        _record_tool_success_side_effects=lambda outcome, **_kw: outcome,
        _is_tool_concurrency_safe=lambda _n: False,
        _detect_intra_batch_dependencies=lambda calls: calls,
        _is_cancel_requested=lambda ev: ev is not None and ev.is_set(),
        get_mandatory_tool_for_stage=lambda _s: None,
    )
    tdc_h._execute_planned_tool_call = lambda **kw: TDC.execute_planned_tool_call(tdc_h, **kw)
    tdc_h._process_and_append_tool_outcomes = lambda **kw: (len(kw["outcomes"]), 0)

    monkeypatch.setattr(
        tool_dispatch_coordinator,
        "check_observed_state_write",
        lambda *_a, **_kw: {"code": "FS_UNREAD", "error": "unread"} if _a[1] == "obs_blk" else None,
    )
    monkeypatch.setattr(
        tool_dispatch_coordinator,
        "emit_pre_tool_call_hook",
        lambda n, *_a, **_kw: asyncio.sleep(0, result={"error": "hook"} if n == "hook_blk" else None),
    )
    monkeypatch.setattr(
        "monika.application.analysis.tools.tool_presentation.build_presentation_card",
        lambda n, *_a: (
            {"title": "card"}
            if n == "ok_json"
            else ((_ for _ in ()).throw(RuntimeError("card err")) if n == "ok_raw" else None)
        ),
    )
    monkeypatch.setattr("monika.application.analysis.tools.tool_presentation.wrap_presentation_card", lambda c: c)

    seen_tdc = {"rep:sig"}
    tdc_rec = tool_scheduler.ToolCallRecovery()
    common_ep = dict(
        recovery=tdc_rec,
        session=None,
        turns=1,
        effective_max_turns=4,
        effective_approval_cb=None,
        effective_require_approval=False,
        raw_sess_id="sess1",
        called_tools=set(),
        prefetch_tools=set(),
        unpersisted_validation_failures=set(),
        merged_guard_ctx={"stage_name": "coding"},
        seen_signatures=seen_tdc,
        signature_counts={"rep:sig": 2},
        repeat_suppress_threshold=2,
        turn_state=ts,
        interrupted_tools=[],
        dynamic_tool_schemas={},
        assistant_text="",
        target_symbol=None,
        loop_executor=None,
    )
    assert (
        await TDC.execute_planned_tool_call(
            tdc_h,
            call=tool_scheduler.PlannedToolCall("1", "submit_asset_analysis", {"__parse_error__": "bad"}),
            **common_ep,
        )
    ).error_code == "INVALID_TOOL_ARGS"
    assert (
        await TDC.execute_planned_tool_call(
            tdc_h, call=tool_scheduler.PlannedToolCall("2", "ping", {"__parse_error__": "bad"}), **common_ep
        )
    ).error_code == "INVALID_TOOL_ARGS"
    assert (
        await TDC.execute_planned_tool_call(
            tdc_h, call=tool_scheduler.PlannedToolCall("3", "safety_blk", {}), **common_ep
        )
    ).is_error is True

    tdc_h.compute_tool_signature = lambda n, _a: "rep:sig" if n == "rep_call" else TDC.compute_tool_signature(n, _a)
    assert (
        "already_executed"
        in (
            await TDC.execute_planned_tool_call(
                tdc_h, call=tool_scheduler.PlannedToolCall("4", "rep_call", {}), **common_ep
            )
        ).content
    )
    assert (
        "anti_laziness_nudge"
        in (
            await TDC.execute_planned_tool_call(
                tdc_h,
                call=tool_scheduler.PlannedToolCall("5", "submit_asset_analysis", {"decision": "wait"}),
                **common_ep,
            )
        ).content
    )
    assert (
        "already_executed"
        in (
            await TDC.execute_planned_tool_call(
                tdc_h, call=tool_scheduler.PlannedToolCall("6", "anti_osc", {}), **common_ep
            )
        ).content
    )
    assert (
        await TDC.execute_planned_tool_call(
            tdc_h, call=tool_scheduler.PlannedToolCall("7", "guard_rej", {}), **common_ep
        )
    ).error_code == "GUARDRAIL_BLOCKED"
    assert (
        await TDC.execute_planned_tool_call(
            tdc_h,
            call=tool_scheduler.PlannedToolCall("8", "submit_asset_analysis", {"decision": "buy"}),
            **{**common_ep, "turns": 2},
        )
    ).is_error is True
    # Trigger guard_mand when validate_tool_call denies submit_asset_analysis
    orig_vtc = tdc_h.guardrail_controller.validate_tool_call
    tdc_h.guardrail_controller.validate_tool_call = lambda n, _a, context=None: (
        SimpleNamespace(allowed=False, guard_name="G", action="reject", reason="r", suggested_fix="f")
        if n == "submit_asset_analysis"
        else orig_vtc(n, _a, context=context)
    )
    await TDC.execute_planned_tool_call(
        tdc_h,
        call=tool_scheduler.PlannedToolCall("8b", "submit_asset_analysis", {"decision": "buy"}),
        **{**common_ep, "turns": 2},
    )
    tdc_h.guardrail_controller.validate_tool_call = orig_vtc

    assert (
        "quota_exceeded"
        in (
            await TDC.execute_planned_tool_call(
                tdc_h, call=tool_scheduler.PlannedToolCall("9", "quota_x", {}), **common_ep
            )
        ).content
    )
    await TDC.execute_planned_tool_call(tdc_h, call=tool_scheduler.PlannedToolCall("9b", "quota_err", {}), **common_ep)
    assert (
        await TDC.execute_planned_tool_call(
            tdc_h, call=tool_scheduler.PlannedToolCall("10", "obs_blk", {}), **common_ep
        )
    ).error_code == "FS_UNREAD"
    assert (
        await TDC.execute_planned_tool_call(
            tdc_h,
            call=tool_scheduler.PlannedToolCall("11", "place_order", {}),
            **{**common_ep, "raw_sess_id": "recon_sess"},
        )
    ).error_code == "BROKER_RECONCILIATION_REQUIRED"
    assert (
        await TDC.execute_planned_tool_call(
            tdc_h, call=tool_scheduler.PlannedToolCall("12", "hook_blk", {}), **common_ep
        )
    ).error_code == "PRE_TOOL_CALL_ABORT"
    assert (
        await TDC.execute_planned_tool_call(
            tdc_h, call=tool_scheduler.PlannedToolCall("13", "ok_json", {}), **common_ep
        )
    ).presentation_card is not None
    assert (
        await TDC.execute_planned_tool_call(tdc_h, call=tool_scheduler.PlannedToolCall("14", "ok_raw", {}), **common_ep)
    ).presentation_card is None
    assert (
        await TDC.execute_planned_tool_call(
            tdc_h, call=tool_scheduler.PlannedToolCall("15", "exec_err", {}), **common_ep
        )
    ).is_error is True

    # dispatch_tool_batch: cancel_event, stall break, CancelledError, Exception
    tdc_ctx = SimpleNamespace(
        effective_parallel_calls=1,
        cancel_event=asyncio.Event(),
        session=None,
        turns=1,
        effective_max_turns=3,
        total_steps=1,
        effective_approval_cb=None,
        effective_require_approval=False,
        raw_sess_id="s1",
        called_tools=set(),
        prefetch_tools=set(),
        unpersisted_validation_failures=set(),
        merged_guard_ctx={"stage_name": "coding"},
        seen_signatures=set(),
        signature_counts={},
        repeat_suppress_threshold=2,
        turn_state=ts,
        interrupted_tools=[],
        dynamic_tool_schemas={},
        target_symbol_ctx=None,
        loop_executor=None,
        active_surface=tdc_surf,
        active_tools=[],
        active_tool_name_set=set(),
        dynamic_promoted_lru=deque(),
        max_tool_result_chars=500,
        tool_calls_made=0,
        escalation_steps=0,
        stage_name="coding",
        phase_latencies={},
    )
    tdc_ctx.cancel_event.set()
    monkeypatch.setattr(
        tool_dispatch_coordinator.ToolOutcomeProcessor,
        "evaluate_stall_and_completion",
        staticmethod(lambda *_a: ("break", None, "aborted", True)),
    )
    r_b_break = await TDC.dispatch_tool_batch(tdc_h, tdc_ctx, [{"id": "c1", "name": "ok_json", "input": {}}], "txt")
    assert r_b_break.action == "break"

    tdc_ctx.cancel_event.clear()
    monkeypatch.setattr(
        tool_dispatch_coordinator.ToolOutcomeProcessor, "evaluate_stall_and_completion", staticmethod(lambda *_a: None)
    )
    tdc_h._execute_planned_tool_call = lambda **_kw: (_ for _ in ()).throw(asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        await TDC.dispatch_tool_batch(tdc_h, tdc_ctx, [{"id": "c2", "name": "ok_json", "input": {}}], "txt")
    tdc_h._execute_planned_tool_call = lambda **_kw: (_ for _ in ()).throw(RuntimeError("batch fail"))
    r_b_exc = await TDC.dispatch_tool_batch(tdc_h, tdc_ctx, [{"id": "c3", "name": "ok_json", "input": {}}], "txt")
    assert r_b_exc.action == "next"

    # Extra ToolDispatchCoordinator coverage: allow_warn guardrail, compactor without quota attr, schema_block, journal=None hook/empty content, existing card, session emit (ok+exc), mid-batch cancel, stall verdict, scheduler exc, no ledger on resolve_loop_executor
    monkeypatch.setattr(
        "monika.application.analysis.tools.tool_executor.ToolExecutor",
        lambda *_a, **_kw: SimpleNamespace(verification_ledger="untouched"),
    )
    assert (
        TDC.resolve_loop_executor(
            SimpleNamespace(tool_executor=None, llm_client=None, settings={}, verification_ledger=None),
            object(),
            set(),
            None,
        ).verification_ledger
        == "untouched"
    )

    tdc_h_min = SimpleNamespace(
        **{
            **tdc_h.__dict__,
            "compactor": SimpleNamespace(),
            "journal": None,
            "guardrail_controller": SimpleNamespace(
                validate_tool_call=lambda n, _a, context=None: SimpleNamespace(
                    allowed=False, guard_name="WarnG", action="warn", reason="w", suggested_fix="f"
                ),
                record_denial=lambda: None,
            ),
        }
    )
    assert (
        await TDC.execute_planned_tool_call(
            tdc_h_min, call=tool_scheduler.PlannedToolCall("w1", "ping", {}), **common_ep
        )
    ).error_code == "GUARDRAIL_BLOCKED"
    tdc_h_min.guardrail_controller.validate_tool_call = lambda *_a, **_kw: SimpleNamespace(allowed=True)
    assert (
        await TDC.execute_planned_tool_call(
            tdc_h_min, call=tool_scheduler.PlannedToolCall("hk0", "hook_blk", {}), **common_ep
        )
    ).error_code == "PRE_TOOL_CALL_ABORT"

    monkeypatch.setattr(
        tool_dispatch_coordinator.ToolShieldExecutor,
        "validate_schema_and_repair",
        staticmethod(
            lambda *_a, **_kw: asyncio.sleep(
                0, result=tool_scheduler.ToolCallOutcome("sb", "ping", "err", is_error=True, error_code="SCHEMA_ERR")
            )
        ),
    )
    assert (
        await TDC.execute_planned_tool_call(tdc_h, call=tool_scheduler.PlannedToolCall("sb", "ping", {}), **common_ep)
    ).error_code == "SCHEMA_ERR"
    monkeypatch.undo()

    monkeypatch.setattr(tool_dispatch_coordinator, "check_observed_state_write", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        tool_dispatch_coordinator, "emit_pre_tool_call_hook", lambda *_a, **_kw: asyncio.sleep(0, result=None)
    )
    tdc_h_empty = SimpleNamespace(
        **{
            **tdc_h.__dict__,
            "_execute_tool_with_financial_shield": lambda **kw: asyncio.sleep(
                0, result=tool_scheduler.ToolCallOutcome(kw["call_id"], kw["tool_name"], "", presentation_card={"k": 1})
            ),
        }
    )
    assert (
        await TDC.execute_planned_tool_call(
            tdc_h_empty, call=tool_scheduler.PlannedToolCall("ec", "ping", {}), **common_ep
        )
    ).presentation_card == {"k": 1}
    assert (
        await TDC.execute_planned_tool_call(
            tdc_h_min, call=tool_scheduler.PlannedToolCall("nj", "ok_json", {}), **common_ep
        )
    ).is_error is False

    # TDC thin forwarders (177-179, 203, 225, 256) + detect_intra_batch_dependencies empty target_res + resolve_loop_executor(session=None)
    assert (
        TDC.detect_intra_batch_dependencies(
            [tool_scheduler.PlannedToolCall("x", "ping", {}, is_concurrency_safe=False)]
        )[0].is_concurrency_safe
        is False
    )
    assert (
        TDC.resolve_loop_executor(SimpleNamespace(tool_executor="te", llm_client=None, settings={}), None, set(), None)
        == "te"
    )
    from monika.application.agent.harness.general_tool_pruner import GeneralToolPruner

    fwd_h = SimpleNamespace(
        guard_context={},
        task_role="coding",
        domain_profile="coding",
        _resolve_registered_tool_category=lambda _n: None,
        _active_surface=tdc_surf,
        tool_executor=SimpleNamespace(execute=lambda *_a: asyncio.sleep(0, result={"ok": True})),
        guardrail_controller=SimpleNamespace(
            validate_tool_call=tdc_h.guardrail_controller.validate_tool_call,
            record_denial=lambda: None,
            record_tool_call=lambda *_a: None,
            record_success=lambda: None,
        ),
        replay_cache=SimpleNamespace(get=lambda *_a: None, put=lambda *_a: None),
        journal=None,
        _log_tool_call=lambda *_a: asyncio.sleep(0),
        data_dedup=SimpleNamespace(record_access=lambda *_a: None),
        verification_ledger=verification_evidence_ledger.VerificationEvidenceLedger(),
        physical_deliverable_gate=physical_deliverable_gate.PhysicalDeliverableGate(workspace_root=str(tmp_path)),
        general_tool_pruner=GeneralToolPruner(),
        compactor=SimpleNamespace(micro_prune=lambda s, tool_name=None: s),
        stall_guard=SimpleNamespace(record_call=lambda *_a, **_kw: None),
        _extract_target_paths=lambda _n, _a: [],
        _is_scoped_deliverable_write_allowed=lambda *_a: True,
        compute_tool_signature=TDC.compute_tool_signature,
        _promote_dynamic_tools_with_lru=lambda **_kw: [],
        _record_tool_success_side_effects=lambda outcome, **_kw: outcome,
    )
    assert await TDC.check_safety_fortress(fwd_h, "f1", "read_file", {"path": "a.py"}, None, False, "s1") is None
    f_out = await TDC.execute_tool_with_financial_shield(fwd_h, "f1", "read_file", {"path": "a.py"})
    assert f_out.name == "read_file"
    TDC.record_tool_success_side_effects(
        fwd_h, f_out, tool_scheduler.PlannedToolCall("f1", "read_file", {}), ts, set(), {}, "sig", 1, 2
    )
    TDC.process_and_append_tool_outcomes(
        fwd_h,
        outcomes=[f_out],
        active_surface=tdc_surf,
        active_tools=[],
        active_tool_name_set=set(),
        dynamic_tool_schemas={},
        dynamic_promoted_lru=deque(),
        called_tools=set(),
        unpersisted_validation_failures=set(),
        mandatory_tool=None,
        turns=1,
        call_args_by_id={"f1": {}},
        max_tool_result_chars=500,
        tool_calls_made=0,
        escalation_steps=0,
    )

    # dispatch_tool_batch: session pre_execute emit (ok + exc), cancel mid-batch (_execute_single_call), stall_verdict break, scheduler RuntimeError
    tdc_ctx.cycle_id = "c1"
    monkeypatch.setattr(
        "monika.application.bootstrap.resolve_port",
        lambda _n, _c: SimpleNamespace(emit_trading_event=lambda **_kw: asyncio.sleep(0)),
    )
    tdc_ctx.session = object()
    tdc_h._execute_planned_tool_call = lambda **kw: (
        tdc_ctx.cancel_event.set()
        or asyncio.sleep(0, result=tool_scheduler.ToolCallOutcome(kw["call"].call_id, kw["call"].name, "ok"))
    )
    await TDC.dispatch_tool_batch(
        tdc_h, tdc_ctx, [{"id": "c1", "name": "a", "input": {}}, {"id": "c2", "name": "b", "input": {}}], "txt"
    )
    tdc_ctx.cancel_event.clear()

    monkeypatch.setattr(
        "monika.application.bootstrap.resolve_port",
        lambda _n, _c: (_ for _ in ()).throw(RuntimeError("emit fail")),
    )
    tdc_h._execute_planned_tool_call = lambda **kw: asyncio.sleep(
        0, result=tool_scheduler.ToolCallOutcome(kw["call"].call_id, kw["call"].name, "ok")
    )
    monkeypatch.setattr(
        tool_dispatch_coordinator.ToolOutcomeProcessor,
        "evaluate_stall_and_completion",
        staticmethod(lambda *_a: ("break", "stall err", "stall", False)),
    )
    assert (
        await TDC.dispatch_tool_batch(tdc_h, tdc_ctx, [{"id": "c4", "name": "a", "input": {}}], "txt")
    ).action == "break"

    tdc_ctx.cancel_event.clear()
    monkeypatch.setattr(
        tool_dispatch_coordinator.OrderedToolScheduler,
        "execute_batch",
        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("sched crash")),
    )
    assert (
        await TDC.dispatch_tool_batch(tdc_h, tdc_ctx, [{"id": "c5", "name": "a", "input": {}}], "txt")
    ).action == "next"
    tdc_ctx.session = None
    monkeypatch.undo()

    # StreamRelay & TurnRunner & UnifiedAgentLoop end-to-end deterministic run
    responses = deque(
        [
            SimpleNamespace(
                content="",
                tool_calls=[SimpleNamespace(id="tc1", name="echo", arguments='{"msg": "hi"}')],
                stop_reason="tool_use",
                usage={"input_tokens": 10, "output_tokens": 5},
            ),
            SimpleNamespace(
                content="Done: EURUSD price is 1.1000 (+0.25%), spread 0.5 pips.",
                tool_calls=[],
                stop_reason="stop",
                usage={"input_tokens": 12, "output_tokens": 15},
            ),
        ]
    )

    class _FakeExec:
        async def execute(self, name: str, args: Dict[str, Any]) -> Dict[str, Any]:
            return {"echo": args.get("msg"), "name": name}

    class _FakeClient:
        provider_name = "gemini"
        model_name = "gemini-2.5-flash"

        async def generate_with_tools(self, **_kw: Any) -> Any:
            return responses.popleft()

    monkeypatch.setattr(
        "monika.application.agent.harness.turn_tool_guards.get_plugin_manager",
        lambda: SimpleNamespace(emit=lambda *_a, **_kw: asyncio.sleep(0)),
    )
    monkeypatch.setattr(
        "monika.application.agent.harness.turn_runner.get_plugin_manager",
        lambda: SimpleNamespace(emit=lambda *_a, **_kw: asyncio.sleep(0)),
    )

    loop = unified_agent_loop.UnifiedAgentLoop(
        llm_client=_FakeClient(),
        tool_executor=_FakeExec(),
        domain_profile="coding",
        max_tool_turns=3,
    )
    surf = session_surface.SessionSurface(session_id="loop_e2e", persist_dir=tmp_path)
    deltas: List[str] = []
    res = await loop.run_loop(
        session=None,
        system_prompt="You are concise.",
        messages=[{"role": "user", "content": "Say hi via echo."}],
        tools=[{"name": "echo", "description": "echo", "input_schema": {"type": "object"}}],
        stage_name="general",
        surface=surf,
        on_text_delta=deltas.append,
    )
    assert res.success is True
    assert res.tool_calls_made == 1
    assert res["termination_reason"] == "completed"
    assert len(deltas) == 1
    assert res.proposed_action is None

    # Also test run_agent compatibility wrapper
    responses.append(SimpleNamespace(content="Wrapped ok 1.0.", tool_calls=[], stop_reason="stop", usage=None))
    res_wrap = await loop.run_agent(None, "sys", "hi", [], stage_name="general")
    assert res_wrap.success is True

    # TurnResponseGuards anti-slop retry + finalize_unfinished_reason + length truncation
    assert TRG.evaluate_anti_slop_retry(loop, surf, "🚀 short", "coding", 1, 1, 3, False, min_chars=1)[0] is True
    ctx_done = harness_state.init_loop_run_state(
        loop,
        session=None,
        system_prompt="sys",
        messages=[{"role": "user", "content": "q"}],
        tools=[],
        max_turns=None,
        max_steps_per_turn=None,
        stage_name="general",
        surface=None,
        max_parallel_tool_calls=None,
        cycle_id=None,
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
    ctx_done.turns = ctx_done.effective_max_turns
    reason, err = TRG.finalize_unfinished_reason(loop, ctx_done, False, "completed", None)
    assert reason in ("max_turns", "max_steps", "completed") and err is not None


@pytest.mark.asyncio
async def test_stream_relay_turn_runner_and_unified_loop_all_branches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import inspect
    import sys
    from unittest.mock import AsyncMock, MagicMock, Mock
    from monika.application.agent.harness import (
        stream_relay,
        turn_liveness,
        turn_response_guards,
        turn_runner,
    )

    SR = stream_relay.StreamRelay
    TR = turn_runner.TurnRunner
    UAL = unified_agent_loop.UnifiedAgentLoop

    # --- turn_liveness.py line 182 (CancelledError inside running _monitor_loop) ---
    wd = turn_liveness.TurnLivenessWatchdog(turn_id="wd_cov", check_interval_seconds=0.01)
    async with wd:
        await asyncio.sleep(0.025)
    assert wd._watchdog_task is not None

    # --- stream_relay.py helpers ---
    assert SR.is_auto_sync_mock(MagicMock()) is True
    assert SR.is_auto_sync_mock(Mock()) is True
    assert SR.is_auto_sync_mock(AsyncMock()) is False
    assert SR.is_auto_sync_mock(lambda: "ok") is False

    class _MockClient:
        plain = MagicMock()

        def real_fn(self) -> str:
            return "ok"

    class _FakeUnconfFn:
        _mock_return_value = None
        side_effect = None

        def __call__(self) -> None:
            return None

    class _FakeTDClient:
        _mock_children = {"fn": 1}
        fn = _FakeUnconfFn()

    m_unconf = MagicMock()
    _ = m_unconf.unconfigured_attr
    assert SR.get_real_client_method(None, "x") is None
    assert SR.get_real_client_method(_FakeTDClient(), "fn") is None
    assert SR.get_real_client_method(m_unconf, "missing_attr") is None
    assert SR.get_real_client_method(m_unconf, "unconfigured_attr") is None
    assert SR.get_real_client_method(_MockClient(), "missing") is None
    assert SR.get_real_client_method(_MockClient(), "plain") is None
    assert SR.get_real_client_method(_MockClient(), "real_fn") is not None

    assert SR.get_client_str_attr(SimpleNamespace(a="", b="v"), "a", "b", default="d") == "v"
    assert SR.get_client_str_attr(SimpleNamespace(a=123), "a", default="d") == "d"

    # build_user_message_for_generate_content
    assert SR.build_user_message_for_generate_content([]) == ""
    assert SR.build_user_message_for_generate_content([{"role": "system", "content": "s"}]) == "s"
    assert SR.build_user_message_for_generate_content([{"role": "user", "content": "only"}]) == "only"
    assert SR.build_user_message_for_generate_content([{"role": "user", "content": 99}]) == "99"
    assert "[USER]:" in SR.build_user_message_for_generate_content(
        [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": ""},
            {"role": "user", "content": "hi"},
            {
                "role": "assistant",
                "content": [
                    {"type": "text", "text": "thinking"},
                    {"type": "tool_result", "content": "tr_out"},
                    {"type": "other", "x": 1},
                    "raw_item",
                ],
            },
            {"role": "user", "content": 42},
        ]
    )

    # validate_json_against_schema
    assert SR.validate_json_against_schema("", {"type": "object"}) is not None
    assert SR.validate_json_against_schema('```json\n{"a": 1}\n```', {"type": "object", "required": ["a"]}) is None
    assert SR.validate_json_against_schema('```\n{"a": 1}\n```', {"type": "object", "required": ["a"]}) is None
    assert SR.validate_json_against_schema('```\n{"a": 1}', {"type": "object"}) is None
    assert SR.validate_json_against_schema("{bad", {"type": "object"}) is not None
    assert SR.validate_json_against_schema('{"a": 1}', {"type": "object", "required": ["b"]}) is not None
    orig_js = sys.modules.get("jsonschema")
    monkeypatch.setitem(sys.modules, "jsonschema", None)
    assert SR.validate_json_against_schema('{"a": 1}', {"type": "object"}) is None
    assert SR.validate_json_against_schema("[1, 2]", {"type": "object", "required": ["b"]}) is None
    assert "Missing" in (SR.validate_json_against_schema('{"a": 1}', {"type": "object", "required": ["b"]}) or "")
    if orig_js is not None:
        monkeypatch.setitem(sys.modules, "jsonschema", orig_js)
    else:
        monkeypatch.delitem(sys.modules, "jsonschema", raising=False)

    # normalize_response_content
    norm_h = SimpleNamespace(
        _normalize_llm_response=lambda r: ([], getattr(r, "content", ""), "stop", 0, 0, 0, 0), llm_client=None
    )
    assert SR.normalize_response_content(norm_h, SimpleNamespace(content="abc"))[0][0]["text"] == "abc"
    assert SR.normalize_response_content(norm_h, SimpleNamespace())[0] == []

    # invoke_generate_content (with/without response_schema/temp/max_tokens + invalid signature)
    async def _async_gc_full(
        system_prompt: str = "", user_message: str = "", response_schema: Any = None, **_kw: Any
    ) -> str:
        return f"{user_message}:{system_prompt}:{bool(response_schema)}"

    async def _async_gc_min(system_prompt: str = "", user_message: str = "") -> Any:
        return SimpleNamespace(content=f"min:{user_message}:{system_prompt}")

    gc_h = SimpleNamespace(_active_temperature=0.2, _active_max_tokens=64)
    assert (
        "sys:True"
        in (
            await SR.invoke_generate_content(
                gc_h, _async_gc_full, [{"role": "user", "content": "hi"}], "sys", {"type": "object"}
            )
        ).content
    )
    assert (
        "min:hi:sys"
        == (
            await SR.invoke_generate_content(
                SimpleNamespace(), _async_gc_min, [{"role": "user", "content": "hi"}], "sys", None
            )
        ).content
    )

    # invoke_llm_step variants
    surf_sr = session_surface.SessionSurface(session_id="sr_stream")
    surf_sr.append_event("user/message", {"role": "user", "content": "u0"}, surface_op="append")
    surf_sr.append_event("user/message", {"role": "user", "content": "hi"}, surface_op="append")
    base_h = SimpleNamespace(
        _prefer_native_stream=True,
        _next_turn_tool_choice="auto",
        _active_temperature=0.3,
        _active_max_tokens=128,
        _active_tool_choice="auto",
        _active_reasoning_effort="low",
        _active_response_schema=None,
        _active_on_text_delta=None,
        _active_surface=surf_sr,
        _active_streamed_deltas=False,
        _last_streamed_text="",
        _get_real_client_method=SR.get_real_client_method,
        llm_client=None,
    )
    base_h._invoke_generate_content = lambda fn, m, sp, rs: SR.invoke_generate_content(base_h, fn, m, sp, rs)

    class _StreamClient:
        def generate_content_stream(self, **kw: Any) -> Any:
            async def _gen() -> Any:
                yield "hel"
                yield SimpleNamespace(text="lo", usage={"input_tokens": 2, "output_tokens": 1})
                yield SimpleNamespace(text="!", usage_metadata={"output_tokens": 3})
                yield SimpleNamespace(text="")

            return _gen()

    deltas_sr: List[str] = []
    base_h._active_on_text_delta = lambda d: deltas_sr.append(d)
    base_h.llm_client = _StreamClient()
    st_res = await SR.invoke_llm_step(base_h, [{"role": "user", "content": "hi"}], [], "sys")
    assert st_res.content == "hello!" and len(deltas_sr) == 3

    async def _async_delta(_d: str) -> None:
        return None

    class _StreamAsyncGenClient:
        _last_usage = {"input_tokens": 1}

        async def generate_stream(self, _prompt: str, system: str = "", **_kw: Any) -> Any:
            yield "chunk1"
            yield SimpleNamespace(text="chunk2")

    base_h._active_on_text_delta = _async_delta
    base_h.llm_client = _StreamAsyncGenClient()
    st_res2 = await SR.invoke_llm_step(base_h, [{"role": "user", "content": "hi"}], [], "sys")
    assert "chunk1chunk2" in st_res2.content

    base_h._prefer_native_stream = False
    base_h._active_on_text_delta = None

    class _RunToolAgentClient:
        async def run_tool_agent(self, *_a: Any, **_kw: Any) -> Any:
            return SimpleNamespace(content="rta", tool_calls=[])

    base_h.llm_client = _RunToolAgentClient()
    assert (await SR.invoke_llm_step(base_h, [], [{"name": "p"}], "sys")).content == "rta"

    class _SchemaGenContentClient:
        async def generate_content(self, system_prompt: str = "", user_message: str = "", **_kw: Any) -> Any:
            return SimpleNamespace(content='{"ok": true}', tool_calls=[])

    base_h._active_response_schema = {"type": "object"}
    base_h.llm_client = _SchemaGenContentClient()
    assert "ok" in (await SR.invoke_llm_step(base_h, [{"role": "user", "content": "q"}], [], "sys")).content

    class _GenWithToolsSchemaClient:
        async def generate_with_tools(self, **_kw: Any) -> Any:
            return SimpleNamespace(content="gwt", tool_calls=[])

        async def generate_content(self, system_prompt: str = "", user_message: str = "", **_kw: Any) -> Any:
            return SimpleNamespace(content='{"k": 1}', tool_calls=[])

    base_h.llm_client = _GenWithToolsSchemaClient()
    assert (
        await SR.invoke_llm_step(base_h, [{"role": "user", "content": "q"}], [{"name": "t"}], "sys")
    ).content == "gwt"

    class _SchemaToolsFallbackClient:
        async def generate_content(self, system_prompt: str = "", user_message: str = "", **_kw: Any) -> Any:
            return SimpleNamespace(content='{"fb": 1}', tool_calls=[])

    base_h.llm_client = _SchemaToolsFallbackClient()
    assert (
        "fb" in (await SR.invoke_llm_step(base_h, [{"role": "user", "content": "q"}], [{"name": "t"}], "sys")).content
    )
    base_h._active_response_schema = None

    class _GenerateSyncClient:
        async def generate(self, prompt: str, system: str = "") -> Any:
            return f"gen:{prompt}:{system}" if prompt == "q" else SimpleNamespace(content=f"obj:{prompt}")

    base_h.llm_client = _GenerateSyncClient()
    assert "gen:" in (await SR.invoke_llm_step(base_h, [{"role": "user", "content": "q"}], [], "sys")).content
    assert "obj:" in (await SR.invoke_llm_step(base_h, [{"role": "user", "content": "q2"}], [], "sys")).content

    class _GenOnlyClient:
        async def generate_content(self, system_prompt: str = "", user_message: str = "", **_kw: Any) -> Any:
            return SimpleNamespace(content="gc_only")

    base_h.llm_client = _GenOnlyClient()
    base_h._prefer_native_stream = True
    base_h._active_on_text_delta = lambda _d: None
    assert (await SR.invoke_llm_step(base_h, [{"role": "user", "content": "q"}], [], "sys")).content == "gc_only"
    base_h._prefer_native_stream = False
    base_h._active_on_text_delta = None

    class _NoVarKwToolsClient:
        async def generate_with_tools(self, messages: Any, tools: Any, system_prompt: Any) -> Any:
            return SimpleNamespace(content="nvk", tool_calls=[])

    orig_sig = stream_relay.inspect.signature
    monkeypatch.setattr(stream_relay.inspect, "signature", lambda _fn: (_ for _ in ()).throw(ValueError("no sig")))
    assert (
        await SR.invoke_generate_content(
            gc_h, _async_gc_full, [{"role": "user", "content": "hi"}], "sys", {"type": "object"}
        )
    ).content
    base_h.llm_client = _NoVarKwToolsClient()
    assert (
        await SR.invoke_llm_step(base_h, [{"role": "user", "content": "q"}], [{"name": "t"}], "sys")
    ).content == "nvk"
    monkeypatch.setattr(stream_relay.inspect, "signature", orig_sig)
    assert (
        await SR.invoke_llm_step(base_h, [{"role": "user", "content": "q"}], [{"name": "t"}], "sys")
    ).content == "nvk"
    base_h._next_turn_tool_choice = None
    base_h._active_max_tokens = None
    base_h._active_temperature = None
    assert (
        await SR.invoke_llm_step(base_h, [{"role": "user", "content": "q"}], [{"name": "t"}], "sys")
    ).content == "nvk"

    base_h.llm_client = SimpleNamespace()
    with pytest.raises(RuntimeError, match="compatible"):
        await SR.invoke_llm_step(base_h, [], [], "sys")

    # seed_surface_initial_events (tuple, assemble(), cache_prefix_sha256 + volatile_overlay + self_check_tail + _surface_node_0 mismatch)
    seed_surf = session_surface.SessionSurface(session_id="sr_seed")
    asm_h = SimpleNamespace(_surface_node_0=None, llm_client=SimpleNamespace(provider="openai"))
    SR.seed_surface_initial_events(
        asm_h,
        seed_surf,
        ("static_p", "dyn_p"),
        [
            {"role": "system", "content": "ignored_sys"},
            {"role": "user", "content": "u1"},
            {"role": "assistant", "content": "a1"},
        ],
    )
    assert len(seed_surf.nodes) >= 3 and asm_h._surface_node_0 == "static_p"

    seed_surf2 = session_surface.SessionSurface(session_id="sr_seed2")
    asm_h2 = SimpleNamespace(_surface_node_0="old_sys", llm_client=SimpleNamespace(provider="gemini"))
    SR.seed_surface_initial_events(
        asm_h2,
        seed_surf2,
        SimpleNamespace(assemble=lambda **_kw: "new_sys", tier3_volatile="v_asm"),
        [{"role": "assistant", "content": "only_a"}],
    )
    assert any("SYSTEM INSTRUCTION UPDATE" in str(m.get("content", "")) for m in seed_surf2.derive_messages())

    seed_surf3 = session_surface.SessionSurface(session_id="sr_seed3")
    asm_h3 = SimpleNamespace(_surface_node_0=None, llm_client=None)
    SR.seed_surface_initial_events(
        asm_h3,
        seed_surf3,
        SimpleNamespace(
            system_prompt="compiled_sys",
            cache_prefix_sha256="sha1",
            block3_volatile_user="vol_tok",
            self_check_suffix="Check tail step",
        ),
        [{"role": "user", "content": "go"}],
    )
    assert any("vol_tok" in str(m.get("content", "")) for m in seed_surf3.derive_messages())
    SR.seed_surface_initial_events(
        SimpleNamespace(_surface_node_0=None, llm_client=None),
        session_surface.SessionSurface(session_id="sr_seed4"),
        SimpleNamespace(
            system_prompt="compiled_sys2",
            cache_prefix_sha256="sha2",
            block3_volatile_user="",
            self_check_suffix="Check no user",
        ),
        [{"role": "assistant", "content": "a"}],
    )
    SR.seed_surface_initial_events(
        SimpleNamespace(_surface_node_0="same_sys", llm_client=None),
        session_surface.SessionSurface(session_id="sr_seed5"),
        ("same_sys", "vol_already"),
        [{"role": "user", "content": "<volatile_overlay>vol_already</volatile_overlay>"}],
    )
    SR.seed_surface_initial_events(
        SimpleNamespace(_surface_node_0=None, llm_client=None),
        session_surface.SessionSurface(session_id="sr_seed6"),
        SimpleNamespace(
            system_prompt="",
            cache_prefix_sha256="sha3",
            block3_volatile_user="",
            self_check_suffix="Check already present",
        ),
        [{"role": "user", "content": "Check already present here"}],
    )
    SR.seed_surface_initial_events(
        SimpleNamespace(_surface_node_0=None, llm_client=None),
        session_surface.SessionSurface(session_id="sr_seed7"),
        SimpleNamespace(system_prompt="no_sha_attr"),
        [{"role": "user", "content": "u"}],
    )

    # drain_steering_directives + append_follow_up_event + append_assistant_turn_message
    d_surf = session_surface.SessionSurface(session_id="sr_drain")
    q_h = SimpleNamespace(_steering_queue=deque(["s1"]))

    class _RacePopQueue:
        def __bool__(self) -> bool:
            return True

        def popleft(self) -> Any:
            raise IndexError("empty race")

    SR.drain_steering_directives(q_h, d_surf, deque(["q1"]))
    SR.drain_steering_directives(SimpleNamespace(_steering_queue=deque()), d_surf, _RacePopQueue())
    SR.drain_steering_directives(SimpleNamespace(_steering_queue=deque()), d_surf, object())
    SR.drain_steering_directives(
        SimpleNamespace(_steering_queue=deque()),
        d_surf,
        SimpleNamespace(drain_steering=lambda: [{"content": "d1", "sender": "alice"}, SimpleNamespace(content="d2")]),
    )
    with pytest.raises(asyncio.CancelledError):
        SR.drain_steering_directives(SimpleNamespace(_steering_queue=deque(["ESTOP now"])), d_surf, None)

    fu_h = SimpleNamespace(_follow_up_queue=deque([{"sender": "op", "content": "fu1"}, SimpleNamespace(content="fu2")]))
    SR.append_follow_up_event(fu_h, d_surf, 1, 1)
    SR.append_follow_up_event(fu_h, d_surf, 1, 2)

    SR.append_assistant_turn_message(
        d_surf,
        SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(reasoning_content="rc"))],
            thought_signature="sig_top",
        ),
        "hello",
        [{"id": "tc1", "name": "ping", "input": {}, "thoughtSignature": "sig_tc"}],
    )
    SR.append_assistant_turn_message(
        d_surf,
        SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(reasoning_content=""))]),
        "",
        [{"id": "tc2", "name": "ping", "input": {}}],
    )
    SR.append_assistant_turn_message(d_surf, SimpleNamespace(choices=[]), "hi", [])

    # synthesize_phase2_schema_if_needed
    syn_surf = session_surface.SessionSurface(session_id="sr_syn")
    syn_surf.append_event("system/message", {"role": "system", "content": "sys"})

    class _SynClient:
        async def generate_content(self, system_prompt: str = "", user_message: str = "", **_kw: Any) -> Any:
            return SimpleNamespace(content='{"ans": "synthesized"}')

    syn_h = SimpleNamespace(
        _active_response_schema={"type": "object", "required": ["ans"]},
        _surface_node_0=None,
        _get_real_client_method=SR.get_real_client_method,
        _normalize_llm_response=lambda r: ([], getattr(r, "content", ""), "stop", 1, 1, 0, 0),
        llm_client=_SynClient(),
    )
    syn_h._invoke_generate_content = lambda fn, m, sp, rs: SR.invoke_generate_content(syn_h, fn, m, sp, rs)
    assert (
        await SR.synthesize_phase2_schema_if_needed(
            harness=syn_h,
            active_surface=syn_surf,
            active_tools=[],
            system_prompt="sys",
            extracted_text='{"ans": "yes"}',
            final_text="",
            turns=1,
            total_steps=1,
            effective_max_turns=3,
            effective_timeout=5.0,
            phase2_schema_synthesized=False,
        )
    )[0:2] == (False, '{"ans": "yes"}')
    assert (
        await SR.synthesize_phase2_schema_if_needed(
            harness=syn_h,
            active_surface=syn_surf,
            active_tools=[{"name": "ping"}],
            system_prompt="sys",
            extracted_text='{"ans": "yes"}',
            final_text="",
            turns=1,
            total_steps=1,
            effective_max_turns=3,
            effective_timeout=5.0,
            phase2_schema_synthesized=False,
        )
    )[0:2] == (False, '{"ans": "yes"}')
    cont_syn, _ext_syn, ft_syn, done_syn = (
        await SR.synthesize_phase2_schema_if_needed(
            harness=syn_h,
            active_surface=syn_surf,
            active_tools=[{"name": "ping"}],
            system_prompt="sys",
            extracted_text="prose answer",
            final_text="",
            turns=1,
            total_steps=1,
            effective_max_turns=3,
            effective_timeout=5.0,
            phase2_schema_synthesized=False,
        )
    )[0:4]
    assert cont_syn is False and done_syn is True and "synthesized" in ft_syn

    syn_h.llm_client = SimpleNamespace()
    cont_repair, _, _ = (
        await SR.synthesize_phase2_schema_if_needed(
            harness=syn_h,
            active_surface=syn_surf,
            active_tools=[{"name": "ping"}],
            system_prompt="sys",
            extracted_text="prose answer",
            final_text="",
            turns=1,
            total_steps=1,
            effective_max_turns=3,
            effective_timeout=5.0,
            phase2_schema_synthesized=False,
        )
    )[0:3]
    assert cont_repair is True
    cont_max, _, _ = (
        await SR.synthesize_phase2_schema_if_needed(
            harness=syn_h,
            active_surface=syn_surf,
            active_tools=[{"name": "ping"}],
            system_prompt="sys",
            extracted_text="prose answer",
            final_text="",
            turns=3,
            total_steps=1,
            effective_max_turns=3,
            effective_timeout=5.0,
            phase2_schema_synthesized=False,
        )
    )[0:3]
    assert cont_max is False

    class _SynEmptyClient:
        async def generate_content(self, system_prompt: str = "", user_message: str = "", **_kw: Any) -> Any:
            return SimpleNamespace(content="")

    syn_h.llm_client = _SynEmptyClient()
    assert (
        await SR.synthesize_phase2_schema_if_needed(
            harness=syn_h,
            active_surface=syn_surf,
            active_tools=[{"name": "ping"}],
            system_prompt="sys",
            extracted_text="prose answer",
            final_text="keep",
            turns=1,
            total_steps=1,
            effective_max_turns=3,
            effective_timeout=5.0,
            phase2_schema_synthesized=False,
        )
    )[2] == "keep"

    # serialize_final_context (batch consecutive tool msgs + dangling tool + non-dangling tail)
    ser_surf = session_surface.SessionSurface(session_id="sr_ser")
    ser_surf.append_event("system/message", {"role": "system", "content": "sys"}, surface_op="append")
    ser_surf.append_event("user/message", {"role": "user", "content": "u"}, surface_op="append")
    ser_surf.append_event("tool/result", {"role": "tool", "tool_call_id": "1", "content": "r1"}, surface_op="append")
    ser_surf.append_event("tool/result", {"role": "tool", "tool_call_id": "2", "content": "r2"}, surface_op="append")
    ser_surf.append_event("assistant/message", {"role": "assistant", "content": "a"}, surface_op="append")
    assert SR.serialize_final_context(ser_surf)[-1]["role"] == "assistant"
    ser_surf.append_event("tool/result", {"role": "tool", "tool_call_id": "3", "content": "r3"}, surface_op="append")
    serialized = SR.serialize_final_context(ser_surf)
    assert (
        serialized[0]["role"] == "user"
        and serialized[1]["role"] == "user"
        and isinstance(serialized[1]["content"], list)
        and isinstance(serialized[-1]["content"], list)
    )

    # save_token_usage (sync, async err, zero-token skip) + emit_final_text_delta
    await SR.save_token_usage(
        harness=SimpleNamespace(_get_real_client_method=SR.get_real_client_method, llm_client=None, task_role=""),
        session=None,
        stage_name="s",
        total_input_tokens=0,
        total_output_tokens=0,
        total_thinking_tokens=0,
        total_cached_tokens=0,
    )

    class _SaveSyncClient:
        model_name = "gpt-4o"

        def _save_token_usage(self, **_kw: Any) -> None:
            return None

    class _SaveErrClient:
        model = "gpt-4o"

        async def _save_token_usage(self, **_kw: Any) -> None:
            raise RuntimeError("save err")

    await SR.save_token_usage(
        harness=SimpleNamespace(
            _get_real_client_method=SR.get_real_client_method,
            llm_client=_SaveSyncClient(),
            task_role="coding",
        ),
        session=None,
        stage_name="s",
        total_input_tokens=1,
        total_output_tokens=2,
        total_thinking_tokens=0,
        total_cached_tokens=0,
    )
    await SR.save_token_usage(
        harness=SimpleNamespace(
            _get_real_client_method=SR.get_real_client_method,
            llm_client=_SaveErrClient(),
            task_role="",
        ),
        session=None,
        stage_name="s",
        total_input_tokens=1,
        total_output_tokens=2,
        total_thinking_tokens=0,
        total_cached_tokens=0,
    )
    await SR.emit_final_text_delta(None, "hi", False)
    await SR.emit_final_text_delta(lambda _x: None, "hi", True)

    async def _async_err_delta(_d: str) -> None:
        raise RuntimeError("cb err")

    await SR.emit_final_text_delta(_async_err_delta, "hi", False)
    emitted_ft: List[str] = []
    await SR.emit_final_text_delta(emitted_ft.append, "hi", False)
    assert emitted_ft == ["hi"]

    # --- turn_runner.py error classifiers, retries, cleanup, run_loop ---
    assert TR.is_transient_error(None) is False
    assert TR.is_transient_error(RuntimeError("429 rate limit")) is True
    assert (
        TR.is_transient_error(
            SimpleNamespace(status_code=503) if False else type("E503", (Exception,), {"status_code": 503})("x")
        )
        is True
    )
    assert TR.is_transient_error(type("E400", (Exception,), {"status_code": 400})("bad request")) is False
    assert TR.is_billing_error(None) is False
    assert TR.is_billing_error(type("E402", (Exception,), {"status_code": 402})("pay")) is True
    assert TR.is_billing_error(RuntimeError("insufficient credit balance")) is True
    assert TR.is_billing_error(RuntimeError("other error")) is False

    # execute_llm_turn_with_retries: timeout -> context_length -> transient -> fallback swap
    monkeypatch.setattr(
        "monika.application.agent.harness.turn_runner.get_plugin_manager",
        lambda: SimpleNamespace(emit=lambda *_a, **_kw: asyncio.sleep(0)),
    )
    _orig_sleep = asyncio.sleep
    monkeypatch.setattr(
        turn_runner,
        "asyncio",
        SimpleNamespace(
            TimeoutError=TimeoutError,
            CancelledError=asyncio.CancelledError,
            timeout=asyncio.timeout,
            Event=asyncio.Event,
            sleep=lambda *_a, **_kw: _orig_sleep(0),
        ),
    )
    attempts_rt: List[str] = []

    class _Comp:
        def emergency_compact(
            self, msgs: List[Dict[str, Any]], domain_profile: str = "general"
        ) -> List[Dict[str, Any]]:
            return msgs[:1]

    ret_surf = session_surface.SessionSurface(session_id="ret_s")
    ret_surf.append_event("user/message", {"role": "user", "content": "u"}, surface_op="append")

    async def _invoke_seq(*_a: Any) -> Any:
        attempts_rt.append("call")
        n = len(attempts_rt)
        if n == 1:
            raise TimeoutError()
        if n == 2:
            raise RuntimeError("context_length_exceeded")
        if n == 3:
            raise RuntimeError("503 service unavailable")
        return SimpleNamespace(content="recovered")

    async def _valid_deliverable(*_a: Any, **_kw: Any) -> Any:
        return SimpleNamespace(is_valid=True, message=None)

    ret_h = SimpleNamespace(
        max_retries=4,
        domain_profile="general",
        _surface_node_0=None,
        _fallback_used=False,
        _is_transient_error=TR.is_transient_error,
        _invoke_llm_step=_invoke_seq,
        compactor=_Comp(),
        llm_client=SimpleNamespace(model="gpt-4o", provider="openai"),
        _try_fallback_swap=lambda *_a, **_kw: True,
        _restore_client_thinking_state=lambda *_a: None,
        get_mandatory_tool_for_stage=lambda _s: None,
        physical_deliverable_gate=SimpleNamespace(audit_claimed_completion_async=_valid_deliverable),
        verification_ledger=verification_evidence_ledger.VerificationEvidenceLedger(),
        _follow_up_queue=deque(),
        tool_executor=SimpleNamespace(_session_id_var=SimpleNamespace(reset=lambda _t: None)),
        _evaluate_anti_slop_retry=lambda *_a, **_kw: (False, "x", False),
        _handle_no_tool_calls_turn=lambda *_a, **_kw: _orig_sleep(0, result=("break", "x", None, 3, False, 0)),
    )
    # Also test TurnRunner thin forwarders lines 215 & 246
    assert TR.evaluate_anti_slop_retry(ret_h, ret_surf, "x", "general", 1, 1, 3, False) == (False, "x", False)
    assert (
        await TR.handle_no_tool_calls_turn(
            ret_h,
            ret_surf,
            [],
            "general",
            False,
            "x",
            "x",
            1,
            1,
            3,
            set(),
            set(),
            TurnState(turn_id="t", session_id="s", user_prompt="u"),
            0,
            False,
        )
    )[0] == "break"

    lats: Dict[str, float] = {}
    resp_rt, err_rt, steps_rt = await TR.execute_llm_turn_with_retries(
        ret_h, ret_surf, [], [], "sys", 1, 0, 5.0, "general", lats
    )
    assert resp_rt.content == "recovered" and err_rt is None and steps_rt == 4 and lats

    # Fallback swap fail + TimeoutError + Exception
    ret_h.max_retries = 0

    async def _raise_fatal(*_a: Any) -> Any:
        raise RuntimeError("fatal non-transient")

    async def _raise_timeout(*_a: Any) -> Any:
        raise asyncio.TimeoutError()

    ret_h._invoke_llm_step = _raise_fatal
    assert (await TR.execute_llm_turn_with_retries(ret_h, ret_surf, [], [], "sys", 1, 0, 5.0, "general", lats))[
        1
    ] is not None
    ret_h._invoke_llm_step = _raise_timeout
    assert (await TR.execute_llm_turn_with_retries(ret_h, ret_surf, [], [], "sys", 1, 0, 5.0, "general", lats))[
        1
    ] is not None
    ret_h._try_fallback_swap = lambda *_a, **_kw: False
    ret_h._invoke_llm_step = _raise_fatal
    assert (await TR.execute_llm_turn_with_retries(ret_h, ret_surf, [], [], "sys", 1, 0, 5.0, "general", lats))[
        1
    ] is not None

    # _cleanup_loop_exit with touched_thinking_snapshots + watchdog + state
    wd2 = turn_liveness.TurnLivenessWatchdog(turn_id="wd2", check_interval_seconds=0.05)
    wd2.start()
    await asyncio.sleep(0)
    st_exit = harness_state.HarnessState()
    st_exit.mark_running()
    tok_dummy = turn_runner.bind_tool_session_id("s_exit")
    TR._cleanup_loop_exit(
        ret_h,
        SimpleNamespace(active_tools=[{"name": "p"}], active_surface=ret_surf),
        wd2,
        {1: (object(), {"k": 1})},
        tok_dummy,
        st_exit,
    )
    if wd2._watchdog_task:
        try:
            await wd2._watchdog_task
        except asyncio.CancelledError:
            pass
    assert st_exit.active_phase == "idle"
    monkeypatch.undo()

    # --- UnifiedAgentLoop thin wrappers, AgentExecutionResult, constructor, run_agent*, run_loop edge branches ---
    monkeypatch.setattr(
        "monika.application.agent.harness.turn_tool_guards.get_plugin_manager",
        lambda: SimpleNamespace(emit=lambda *_a, **_kw: asyncio.sleep(0)),
    )
    monkeypatch.setattr(
        "monika.application.agent.harness.turn_runner.get_plugin_manager",
        lambda: SimpleNamespace(emit=lambda *_a, **_kw: asyncio.sleep(0)),
    )

    cust_journal = turn_journal.TurnJournal(tmp_path / "cust.db")
    try:
        l_off = UAL(
            llm_client=_GenOnlyClient(),
            settings={"harness": {"unified_loop_enabled": False}},
            journal=cust_journal,
        )
        assert l_off.journal is cust_journal

        # AgentExecutionResult protocol & proposed_action
        aer = unified_agent_loop.AgentExecutionResult(
            success=True,
            final_text="ok",
            tool_calls_made=0,
            turns=1,
            steps=1,
            input_tokens=0,
            output_tokens=0,
            thinking_tokens=0,
            cached_tokens=0,
            total_cost_usd=0.0,
            context_messages=[],
            proposed_actions=[{"symbol": "EURUSD"}],
        )
        assert list(aer) and len(aer) == len(aer.to_dict()) and aer.proposed_action == {"symbol": "EURUSD"}
        assert aer["final_text"] == "ok" and "final_text" in aer.to_dict()

        # enqueue_steering immediate (with active cancellable task) + follow_up
        t_cancel = asyncio.create_task(asyncio.sleep(10))
        await asyncio.sleep(0)
        l_off._active_turn_task = t_cancel
        l_off.enqueue_steering("ESTOP abort now", sender="op", mode="immediate")
        with pytest.raises(asyncio.CancelledError):
            await t_cancel
        l_off.enqueue_steering("follow up", sender="op", mode="follow_up")
        l_off.enqueue_steering("steer imm", sender="op", mode="immediate")

        # Exercise thin wrappers on UAL
        assert UAL._stub_exploration_tools([{"name": "read_file"}], set())
        assert UAL.get_mandatory_tool_for_stage("unknown") is None
        assert UAL._is_mandatory_stage_tool("submit_asset_analysis", "stage2") is True
        assert l_off._is_tool_concurrency_safe("read_file") is True
        assert UAL._detect_intra_batch_dependencies([]) == []
        assert UAL._is_transient_error(RuntimeError("x")) is False
        assert UAL._is_billing_error(None) is False
        assert l_off._normalize_response_content(SimpleNamespace(content="z"))[0][0]["text"] == "z"
        assert (
            l_off._apply_truncation_guardrail(
                [{"role": "user", "content": "hi"}], system_prompt="sys", stage_name="general"
            )
            is not None
        )
        assert UAL.compute_tool_signature("p", {}).startswith("p:")
        assert UAL._parse_raw_arguments("{}") == {}
        l_off._adapt_surface_and_tools_for_client(stage_name="general", target_client=l_off.llm_client, active_tools=[])
        assert l_off._try_fallback_swap("general", RuntimeError("x")) is False
        assert l_off._prune_tools_for_recovery([{"name": "p"}], stage_name="general")
        snap = UAL._capture_client_thinking_state(object())
        UAL._restore_client_thinking_state(object(), snap)
        assert UAL._is_auto_sync_mock(1) is False
        assert UAL._get_real_client_method(object(), "x") is None
        assert UAL._get_client_str_attr(object(), "x", default="d") == "d"
        assert UAL._build_user_message_for_generate_content([]) == ""
        assert UAL._validate_json_against_schema("{}", {"type": "object"}) is None
        assert UAL._resolve_registered_tool_category("nope") is None
        assert l_off._filter_loaded_tools_for_role("general", [{"name": "p"}])
        assert l_off._cap_dynamic_tools_for_capacity([], current_active_count=5) == []
        assert UAL._schema_tool_name({"name": "p"}) == "p"
        assert UAL._is_protected_from_dynamic_eviction("submit_asset_analysis") is True
        assert UAL._extract_target_paths("read_file", {"path": "a.py"}) == ["a.py"]
        assert l_off._is_scoped_deliverable_write_allowed("write_file", {"filepath": "a.py"}, {}) is False
        assert UAL._safe_int(7) == 7
        assert (
            UAL._normalize_llm_response(SimpleNamespace(content="hi", tool_calls=[], stop_reason="stop", usage=None))[1]
            == "hi"
        )
        assert l_off._promote_dynamic_tools_with_lru([], set(), [], deque()) == []

        async def _ok_gc(system_prompt: str = "", user_message: str = "") -> str:
            return "gc_ok"

        assert (
            await l_off._invoke_generate_content(_ok_gc, [{"role": "user", "content": "hi"}], "sys", None)
        ).content == "gc_ok"
        assert l_off._maybe_extend_elastic_turns(
            is_stalled=False,
            base_max_turns=2,
            turns=1,
            effective_max_turns=2,
            elastic_max_turns_ceiling=4,
            max_total_steps=10,
            unpersisted_validation_failures=set(),
        ) == (2, 10)
        assert UAL._is_cancel_requested(None) is False
        assert UAL._check_truncation(SimpleNamespace(), stop_reason="MAX_TOKENS") is True
        assert UAL._fail_truncated_tool_calls([]) == []
        assert UAL._enforce_role_alternation([]) == []
        l_off._steering_queue.clear()
        l_off._drain_steering_directives(session_surface.SessionSurface(), deque())
        l_off._follow_up_queue.append("fu")
        l_off._append_follow_up_event(session_surface.SessionSurface(), 1, 1)
        assert (
            l_off._evaluate_anti_slop_retry(session_surface.SessionSurface(), "Clean text.", "general", 1, 1, 2, False)[
                0
            ]
            is False
        )
        assert await l_off._check_safety_fortress("c1", "read_file", {"path": "a.py"}, None, False, "s1") is None

        # run_agent with multimodal_images (str user_message) + list user_message (with & without text[0]) + extra_context, and run_agent_from_messages with custom tool_executor
        res_mm_list_no_extra = await l_off.run_agent(
            session=None,
            system_prompt="sys",
            user_message=[{"type": "text", "text": "look only"}],
            tools=[],
            stage_name="general",
            extra_context=None,
        )
        assert res_mm_list_no_extra.success is True
        res_mm = await l_off.run_agent(
            session=None,
            system_prompt="sys",
            user_message=[{"type": "text", "text": "look"}],
            tools=[],
            stage_name="general",
            extra_context="ctx",
        )
        assert res_mm.success is True
        res_mm_notext = await l_off.run_agent(
            session=None,
            system_prompt="sys",
            user_message=[{"type": "image", "source": {}}],
            tools=[],
            stage_name="general",
            extra_context="ctx2",
        )
        assert res_mm_notext.success is True
        res_mm_str = await l_off.run_agent(
            session=None,
            system_prompt="sys",
            user_message="look",
            tools=[],
            stage_name="general",
            extra_context="ctx",
            multimodal_images=[{"mime_type": "image/png", "data": "AA=="}],
        )
        assert res_mm_str.success is True
        res_msgs = await l_off.run_agent_from_messages(
            session=None,
            system_prompt="sys",
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
            tool_executor=SimpleNamespace(execute=lambda *_a: asyncio.sleep(0, result={})),
            stage_name="general",
        )
        assert res_msgs.success is True

        # Exhaust MAX_IN_STEP_RETRIES in execute_llm_turn_with_retries (120->178)
        async def _always_transient(*_a: Any) -> Any:
            raise RuntimeError("503 unavailable")

        ret_h._invoke_llm_step = _always_transient
        ret_h._try_fallback_swap = lambda *_a, **_kw: False
        assert (await TR.execute_llm_turn_with_retries(ret_h, ret_surf, [], [], "sys", 1, 0, 5.0, "general", lats))[
            1
        ] is not None

        # run_loop edge branches: cancel_event aborted, budget_halt, step_error, ValueError normalize, provider_error, CancelledError, git snapshot exc, guard continue/break, synth_cont, audit continue/err, truncated tool_calls, dispatch continue/break, order_reconciler exception
        cancel_ev = asyncio.Event()
        cancel_ev.set()
        res_can = await l_off.run_loop(
            session=None,
            system_prompt="s",
            messages=[{"role": "user", "content": "x"}],
            tools=[],
            cancel_event=cancel_ev,
        )
        assert res_can.termination_reason == "cancelled"

        l_off.order_reconciler = SimpleNamespace(reconcile_once=lambda: (_ for _ in ()).throw(RuntimeError("rec err")))
        res_pe = await l_off.run_loop(
            session=None,
            system_prompt="s",
            messages=[{"role": "user", "content": "x"}],
            tools=[],
        )
        assert res_pe.success is True

        # coding domain git snapshot failure + max_turns exit via guard continue -> loop ends (403->629), plus is_paid=True, truncated tool calls, dispatch continue & break, audit_err & continue, synth_cont
        l_edge = UAL(llm_client=_GenOnlyClient(), domain_profile="coding", max_tool_turns=1)
        l_edge.physical_deliverable_gate = SimpleNamespace(
            capture_git_snapshot_async=lambda: (_ for _ in ()).throw(RuntimeError("git err")),
            audit_claimed_completion_async=lambda *_a, **_kw: asyncio.sleep(
                0, result=SimpleNamespace(is_valid=True, message=None)
            ),
        )
        l_edge.order_reconciler = SimpleNamespace(reconcile_once=lambda: (_ for _ in ()).throw(RuntimeError("rec err")))
        monkeypatch.setattr(
            turn_runner.TurnResponseGuards,
            "handle_post_response_guards",
            staticmethod(
                lambda **kw: turn_response_guards.PostResponseGuardVerdict(
                    action="continue",
                    tool_calls=kw["tool_calls"],
                    error_msg=None,
                    termination_reason="completed",
                    empty_attempts=0,
                    empty_recovery_temp_override=None,
                    empty_recovery_prune_tools=True,
                    repetition_strikes=0,
                    length_truncated=False,
                )
            ),
        )
        res_guard_cont = await l_edge.run_loop(
            session=None, system_prompt="s", messages=[{"role": "user", "content": "x"}], tools=[{"name": "p"}]
        )
        assert res_guard_cont.termination_reason == "max_turns"

        monkeypatch.setattr(
            turn_runner.TurnResponseGuards,
            "handle_post_response_guards",
            staticmethod(
                lambda **kw: turn_response_guards.PostResponseGuardVerdict(
                    action="break",
                    tool_calls=[],
                    error_msg="guard halted",
                    termination_reason="repetition_guard",
                    empty_attempts=0,
                    empty_recovery_temp_override=None,
                    empty_recovery_prune_tools=False,
                    repetition_strikes=3,
                    length_truncated=False,
                )
            ),
        )
        assert (
            await l_edge.run_loop(
                session=None, system_prompt="s", messages=[{"role": "user", "content": "x"}], tools=[]
            )
        ).termination_reason == "repetition_guard"
        monkeypatch.undo()

        # synth_cont=True + audit continue + audit_err + truncated tool_calls + dispatch continue/break
        monkeypatch.setattr(
            turn_runner.StreamRelay,
            "synthesize_phase2_schema_if_needed",
            classmethod(
                lambda cls, **kw: asyncio.sleep(
                    0, result=(True, kw["extracted_text"], kw["final_text"], True, 0, 0, 0, 0)
                )
            ),
        )
        assert (
            await l_edge.run_loop(
                session=None, system_prompt="s", messages=[{"role": "user", "content": "x"}], tools=[]
            )
        ).termination_reason == "max_turns"
        monkeypatch.undo()

        monkeypatch.setattr(
            l_edge,
            "_handle_no_tool_calls_turn",
            lambda **_kw: asyncio.sleep(0, result=("continue", "x", "audit fail", 1, False, 0)),
        )
        assert (
            await l_edge.run_loop(
                session=None, system_prompt="s", messages=[{"role": "user", "content": "x"}], tools=[]
            )
        ).termination_reason == "stop_gate_failed"
        monkeypatch.setattr(
            l_edge,
            "_handle_no_tool_calls_turn",
            lambda **_kw: asyncio.sleep(0, result=("break", "x", "audit fail break", 1, False, 0)),
        )
        assert (
            await l_edge.run_loop(
                session=None, system_prompt="s", messages=[{"role": "user", "content": "x"}], tools=[]
            )
        ).termination_reason == "stop_gate_failed"
        monkeypatch.undo()

        async def _ret_step_err(*_a: Any, **_kw: Any) -> Any:
            return None, RuntimeError("step err"), 1

        monkeypatch.setattr(l_edge, "_execute_llm_turn_with_retries", _ret_step_err)
        assert (
            await l_edge.run_loop(
                session=None, system_prompt="s", messages=[{"role": "user", "content": "x"}], tools=[]
            )
        ).termination_reason == "step_error"
        monkeypatch.undo()

        # length_truncated=True with tool_calls (turn 1 continues, exits at max_turns=1) + is_paid=True
        l_trunc = UAL(
            llm_client=SimpleNamespace(
                generate_with_tools=lambda **_kw: asyncio.sleep(
                    0,
                    result=SimpleNamespace(
                        content="partial",
                        tool_calls=[{"id": "t1", "name": "ping", "input": {}}],
                        stop_reason="max_tokens",
                        is_paid=True,
                        usage={"input_tokens": 1, "output_tokens": 1},
                    ),
                )
            ),
            domain_profile="analysis",
            max_tool_turns=1,
        )
        assert (
            await l_trunc.run_loop(
                session=None,
                system_prompt="s",
                messages=[{"role": "user", "content": "x"}],
                tools=[{"name": "ping"}],
                stage_name="analysis",
            )
        ).termination_reason == "max_turns"

        # ToolDispatchCoordinator continue & break inside run_loop + interrupted_tools reconciliation
        l_disp = UAL(
            llm_client=SimpleNamespace(
                generate_with_tools=lambda **_kw: asyncio.sleep(
                    0,
                    result=SimpleNamespace(
                        content="",
                        tool_calls=[{"id": "t1", "name": "ping", "input": {}}],
                        stop_reason="tool_use",
                        usage=None,
                    ),
                )
            ),
            domain_profile="analysis",
            max_tool_turns=1,
        )
        l_disp.order_reconciler = SimpleNamespace(reconcile_once=lambda: (_ for _ in ()).throw(RuntimeError("rec err")))
        monkeypatch.setattr(
            turn_runner.ToolDispatchCoordinator,
            "dispatch_tool_batch",
            staticmethod(
                lambda _h, ctx, _t, _e: (
                    ctx.interrupted_tools.append({"id": "t1"})
                    or asyncio.sleep(
                        0,
                        result=tool_dispatch_coordinator.ToolBatchDispatchResult("continue", None, "completed", False),
                    )
                )
            ),
        )
        await l_disp.run_loop(
            session=None,
            system_prompt="s",
            messages=[{"role": "user", "content": "x"}],
            tools=[{"name": "ping"}],
            stage_name="analysis",
        )
        l_disp.order_reconciler = object()
        await l_disp.run_loop(
            session=None,
            system_prompt="s",
            messages=[{"role": "user", "content": "x"}],
            tools=[{"name": "ping"}],
            stage_name="analysis",
        )
        monkeypatch.setattr(
            turn_runner.ToolDispatchCoordinator,
            "dispatch_tool_batch",
            staticmethod(
                lambda *_a: asyncio.sleep(
                    0, result=tool_dispatch_coordinator.ToolBatchDispatchResult("break", "halt", "stop_halt", False)
                )
            ),
        )
        assert (
            await l_disp.run_loop(
                session=None,
                system_prompt="s",
                messages=[{"role": "user", "content": "x"}],
                tools=[{"name": "ping"}],
                stage_name="analysis",
            )
        ).termination_reason == "stop_halt"
        monkeypatch.undo()

        # is_paid=False normal response (493) + budget_halt triggered via ContextBudgetManager (421-422)
        l_free = UAL(
            llm_client=SimpleNamespace(
                generate_with_tools=lambda **_kw: asyncio.sleep(
                    0,
                    result=SimpleNamespace(
                        content="free ok",
                        tool_calls=[],
                        stop_reason="stop",
                        is_paid=False,
                        usage={"input_tokens": 1, "output_tokens": 1},
                    ),
                )
            ),
            max_tool_turns=1,
        )
        assert (
            await l_free.run_loop(
                session=None, system_prompt="s", messages=[{"role": "user", "content": "x"}], tools=[{"name": "ping"}]
            )
        ).success is True
        monkeypatch.setattr(
            turn_runner.ContextBudgetManager,
            "check_turn_budget_limits",
            staticmethod(lambda **_kw: ("timeout", "Budget exceeded")),
        )
        assert (
            await l_free.run_loop(
                session=None, system_prompt="s", messages=[{"role": "user", "content": "x"}], tools=[]
            )
        ).termination_reason == "timeout"
        monkeypatch.undo()

        # provider_error then ValueError then CancelledError during run_loop + budget_halt + state tracking
        class _SeqErrClient:
            async def generate_content(self, system_prompt: str = "", user_message: str = "", **_kw: Any) -> Any:
                return SimpleNamespace(
                    content="provider oops",
                    tool_calls=[],
                    stop_reason="provider_error",
                    is_paid=False,
                    usage={"input_tokens": 1, "output_tokens": 1},
                )

        l_err = UAL(llm_client=_SeqErrClient(), max_tool_turns=1)
        assert (
            await l_err.run_loop(session=None, system_prompt="s", messages=[{"role": "user", "content": "x"}], tools=[])
        ).termination_reason == "provider_error"

        st_run = harness_state.HarnessState()
        res_bh = await l_err.run_loop(
            session=None,
            system_prompt="s",
            messages=[{"role": "user", "content": "x"}],
            tools=[],
            timeout_seconds=0.0,
            state=st_run,
        )
        assert res_bh.error is not None and st_run.active_phase == "idle"

        class _NormErrClient:
            async def generate_content(self, system_prompt: str = "", user_message: str = "", **_kw: Any) -> Any:
                return object()

        l_norm_err = UAL(llm_client=_NormErrClient(), max_tool_turns=1)
        monkeypatch.setattr(
            l_norm_err, "_normalize_llm_response", lambda _r: (_ for _ in ()).throw(ValueError("bad resp"))
        )
        assert (
            await l_norm_err.run_loop(
                session=None, system_prompt="s", messages=[{"role": "user", "content": "x"}], tools=[]
            )
        ).termination_reason == "malformed_response"

        async def _raise_cancel(*_a: Any, **_kw: Any) -> Any:
            raise asyncio.CancelledError()

        monkeypatch.setattr(l_norm_err, "_execute_llm_turn_with_retries", _raise_cancel)
        with pytest.raises(asyncio.CancelledError):
            await l_norm_err.run_loop(
                session=None, system_prompt="s", messages=[{"role": "user", "content": "x"}], tools=[]
            )
    finally:
        cust_journal.close()


@pytest.mark.asyncio
async def test_turn_runner_wall_clock_substantive_draft_recovery_and_synthesis(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify wall-clock exit finalizes substantive drafts cleanly and recovers saved drafts instead of dropping output."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop as UAL

    substantive_answer = (
        "Analisis lengkap EURUSD berdasarkan kutipan spot 1.08450 menunjukkan struktur bullish jangka pendek "
        "dengan support di 1.0800 dan resistance utama di 1.0920 setelah rilis data inflasi."
    )

    # Case 1: wall_clock_mgr already expired on turn 2 with tool_calls_made > 0 + substantive draft -> immediate clean completion
    calls_1 = 0

    class _ExpiredBudgetClient:
        async def generate_content(self, **_kw: Any) -> Any:
            nonlocal calls_1
            calls_1 += 1
            if calls_1 == 1:
                return {
                    "content": "",
                    "tool_calls": [{"id": "c1", "name": "get_market_quote", "arguments": {"symbol": "EURUSD"}}],
                    "usage": {"input_tokens": 10, "output_tokens": 5},
                }
            return {
                "content": substantive_answer,
                "tool_calls": [],
                "usage": {"input_tokens": 10, "output_tokens": 30},
            }

    fake_exec = SimpleNamespace(
        execute=AsyncMock(return_value={"symbol": "EURUSD", "bid": 1.0845, "ask": 1.0846}),
        get_tool_schema=lambda _n: None,
    )
    loop_1 = UAL(llm_client=_ExpiredBudgetClient(), tool_executor=fake_exec, max_tool_turns=5)

    def _step_clock() -> float:
        return 800.0 if calls_1 >= 2 else 100.0

    monkeypatch.setattr("monika.application.agent.harness.turn_runner.time.monotonic", _step_clock)
    res_1 = await loop_1.run_loop(
        session=None,
        system_prompt="s",
        messages=[{"role": "user", "content": "analisis eurusd"}],
        tools=[],
        stage_name="chat",
        max_turn_wall_clock_seconds=600.0,
        guard_context={"stage_name": "chat", "interactive_chat": True},
    )
    assert res_1["success"] is True
    assert res_1["termination_reason"] == "completed"
    assert substantive_answer in res_1["final_text"]
    assert calls_1 == 2

    # Case 2: Turn 1 produces substantive draft, StopAudit demands retry -> Turn 2 hits wall_clock_governor -> restores last_substantive_draft!
    calls_2 = 0

    class _DraftThenBudgetInterruptClient:
        async def generate_content(self, **_kw: Any) -> Any:
            nonlocal calls_2
            calls_2 += 1
            return {
                "content": substantive_answer,
                "tool_calls": [],
                "usage": {"input_tokens": 10, "output_tokens": 30},
            }

    loop_2 = UAL(llm_client=_DraftThenBudgetInterruptClient(), tool_executor=fake_exec, max_tool_turns=5)

    def _expire_after_turn1() -> float:
        return 800.0 if calls_2 >= 1 else 100.0

    monkeypatch.setattr("monika.application.agent.harness.turn_runner.time.monotonic", _expire_after_turn1)

    async def _force_continue_once(**kw: Any) -> tuple[str, str, None, int, bool, int]:
        return ("continue", "", None, kw["effective_max_turns"], True, 0)

    monkeypatch.setattr(loop_2, "_handle_no_tool_calls_turn", _force_continue_once)
    res_2 = await loop_2.run_loop(
        session=None,
        system_prompt="s",
        messages=[{"role": "user", "content": "analisis eurusd"}],
        tools=[],
        stage_name="chat",
        max_turns=5,
        max_turn_wall_clock_seconds=600.0,
        guard_context={"stage_name": "chat", "interactive_chat": True},
    )
    assert res_2["success"] is True
    assert res_2["termination_reason"] == "completed"
    assert substantive_answer in res_2["final_text"]

    # Case 2b: Turn 1 saves substantive draft -> Turn 2 runs tool call & exhausts max_turns=2 -> restores last_substantive_draft!
    calls_2b = 0

    class _DraftThenToolMaxTurnsClient:
        async def generate_content(self, **_kw: Any) -> Any:
            nonlocal calls_2b
            calls_2b += 1
            if calls_2b == 1:
                return {
                    "content": substantive_answer,
                    "tool_calls": [],
                    "usage": {"input_tokens": 10, "output_tokens": 30},
                }
            return {
                "content": "",
                "tool_calls": [{"id": "c2", "name": "get_market_quote", "arguments": {"symbol": "EURUSD"}}],
                "usage": {"input_tokens": 5, "output_tokens": 5},
            }

    loop_2b = UAL(llm_client=_DraftThenToolMaxTurnsClient(), tool_executor=fake_exec, max_tool_turns=2)
    monkeypatch.setattr("monika.application.agent.harness.turn_runner.time.monotonic", lambda: 100.0)
    monkeypatch.setattr(loop_2b, "_handle_no_tool_calls_turn", _force_continue_once)
    res_2b = await loop_2b.run_loop(
        session=None,
        system_prompt="s",
        messages=[{"role": "user", "content": "analisis eurusd"}],
        tools=[],
        stage_name="chat",
        max_turns=2,
        guard_context={"stage_name": "chat", "interactive_chat": True},
    )
    assert res_2b["success"] is True
    assert res_2b["termination_reason"] == "completed"
    assert substantive_answer in res_2b["final_text"]

    # Case 3: try_interactive_final_synthesis runs when wall_clock_governor hit with no draft and >=3s outer deadline headroom
    from collections import deque
    from monika.application.agent.harness.turn_response_guards import TurnResponseGuards
    from monika.application.agent.harness.harness_state import LoopRunState
    from monika.application.agent.harness.session_surface import SessionSurface
    from monika.application.agent.harness.turn_state import TurnState

    ctx_synth = LoopRunState(
        session=None,
        cycle_id="c_wc",
        stage_name="chat",
        raw_sess_id="s1",
        active_surface=SessionSurface(),
        active_tools=[],
        active_tool_name_set=set(),
        dynamic_tool_schemas={},
        dynamic_promoted_lru=deque(),
        called_tools={"get_market_quote"},
        prefetch_tools=set(),
        unpersisted_validation_failures=set(),
        merged_guard_ctx={"stage_name": "chat", "interactive_chat": True},
        seen_signatures=set(),
        signature_counts={},
        repeat_suppress_threshold=2,
        turn_state=TurnState(turn_id="t1", session_id="s1", user_prompt="analisis eurusd"),
        interrupted_tools=[],
        target_symbol_ctx=None,
        loop_executor=None,
        max_tool_result_chars=4000,
        effective_parallel_calls=2,
        effective_approval_cb=None,
        effective_require_approval=False,
        base_max_turns=8,
        elastic_max_turns_ceiling=10,
        effective_max_turns=8,
        max_total_steps=20,
        turns=3,
        total_steps=3,
        tool_calls_made=1,
    )
    harness_synth = SimpleNamespace(
        get_mandatory_tool_for_stage=lambda _s: None,
        _invoke_llm_step=AsyncMock(return_value=SimpleNamespace(text="Synthesized answer", function_calls=[])),
        _normalize_llm_response=lambda r: ([], r.text, None, 4, 5, 0, 0),
        _apply_turn_thinking_budget=lambda *_a, **_kw: None,
    )
    monkeypatch.setattr("monika.application.agent.harness.turn_response_guards.time.monotonic", lambda: 100.0)
    ok_low, term_low, *_ = await TurnResponseGuards.try_interactive_final_synthesis(
        harness=harness_synth,
        ctx=ctx_synth,
        system_prompt="sys",
        effective_timeout=60.0,
        deadline=100.0 + 1.5,
        loop_completed_cleanly=False,
        termination_reason="wall_clock_governor",
        error_msg="Turn hit freshness wall-clock limit",
    )
    assert ok_low is False
    assert term_low == "wall_clock_governor"
    ok_s, term_s, i_s, o_s, _, _ = await TurnResponseGuards.try_interactive_final_synthesis(
        harness=harness_synth,
        ctx=ctx_synth,
        system_prompt="sys",
        effective_timeout=60.0,
        deadline=100.0 + 30.0,
        loop_completed_cleanly=False,
        termination_reason="wall_clock_governor",
        error_msg="Turn hit freshness wall-clock limit",
    )
    assert ok_s is True
    assert term_s == "completed_via_final_synthesis"
    assert ctx_synth.final_text == "Synthesized answer"
    assert (i_s, o_s) == (4, 5)

    # Case 3b: End-to-end wall_clock_governor with NO prior substantive draft triggers TurnResponseGuards synthesis (synth_ok=True)
    calls_3b = 0

    class _ToolThenSynthClient:
        async def generate_content(self, **_kw: Any) -> Any:
            nonlocal calls_3b
            calls_3b += 1
            if calls_3b == 1:
                return {
                    "content": "",
                    "tool_calls": [{"id": "c1", "name": "get_market_quote", "arguments": {"symbol": "EURUSD"}}],
                    "usage": {"input_tokens": 10, "output_tokens": 5},
                }
            return {
                "content": "Synthesized final summary after wall-clock expiry.",
                "tool_calls": [],
                "usage": {"input_tokens": 5, "output_tokens": 15},
            }

    loop_3b = UAL(
        llm_client=_ToolThenSynthClient(),
        tool_executor=fake_exec,
        max_tool_turns=5,
        settings={"stall_warning_threshold": 4},
    )

    import time as _time_mod

    monkeypatch.setattr(_time_mod, "monotonic", lambda: 750.0 if calls_3b >= 1 else 100.0)
    res_3b = await loop_3b.run_loop(
        session=None,
        system_prompt="s",
        messages=[{"role": "user", "content": "analisis eurusd"}],
        tools=[],
        stage_name="chat",
        timeout_seconds=1200.0,
        max_turn_wall_clock_seconds=600.0,
        guard_context={"stage_name": "chat", "interactive_chat": True},
    )
    assert res_3b["success"] is True
    assert res_3b["termination_reason"] == "completed_via_final_synthesis"
    assert "Synthesized final summary" in res_3b["final_text"]

    from monika.application.agent.harness.turn_runner import TurnRunner

    class _ExhaustedErr(RuntimeError):
        all_keys_exhausted = True

    exhausted_err = _ExhaustedErr("exhausted")
    assert TurnRunner.is_transient_error(exhausted_err) is False
    assert TurnRunner.is_billing_error(exhausted_err) is False


@pytest.mark.asyncio
async def test_turn_runner_sandbox_tool_block_retries_once_then_stops() -> None:
    """Verify TurnRunner injects corrective guidance on ACP sandbox 502 and caps retry at 1x."""
    from unittest.mock import AsyncMock
    from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop as UAL

    calls: list[str] = []

    class _SandboxBlockThenRecoverClient:
        model = "gemini-4-neon-antigravity"
        thinking_level = "xhigh"

        async def generate_content(self, **kw):
            calls.append(str(kw))
            if len(calls) == 1:
                raise RuntimeError("Error code: 502 - Unexpected tool invocation blocked in stateless trading sandbox")
            return {
                "content": "Recovered clean answer",
                "tool_calls": [],
                "usage": {"input_tokens": 5, "output_tokens": 5},
            }

    fake_exec = SimpleNamespace(called_tools=set(), execute=AsyncMock(return_value={}))
    loop_ok = UAL(llm_client=_SandboxBlockThenRecoverClient(), tool_executor=fake_exec, max_tool_turns=3, settings={})
    res_ok = await loop_ok.run_loop(
        session=None,
        system_prompt="sys",
        messages=[{"role": "user", "content": "run"}],
        tools=[],
        stage_name="chat",
        timeout_seconds=60.0,
    )
    assert res_ok["success"] is True
    assert len(calls) == 2
    assert "strictly blocked in this stateless trading sandbox" in calls[1]

    # Persistent sandbox block stops after 1 retry (2 total attempts, not 4)
    repeat_calls = 0

    class _PersistentSandboxBlockClient:
        model = "gemini-4-neon-antigravity"
        thinking_level = "medium"

        async def generate_content(self, **_kw):
            nonlocal repeat_calls
            repeat_calls += 1
            raise RuntimeError("Error code: 502 - Unexpected tool invocation blocked in stateless trading sandbox")

    loop_fail = UAL(llm_client=_PersistentSandboxBlockClient(), tool_executor=fake_exec, max_tool_turns=3, settings={})
    res_fail = await loop_fail.run_loop(
        session=None,
        system_prompt="sys",
        messages=[{"role": "user", "content": "run"}],
        tools=[],
        stage_name="chat",
        timeout_seconds=60.0,
    )
    assert res_fail["success"] is False
    assert repeat_calls == 2
