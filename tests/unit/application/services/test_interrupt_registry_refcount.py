"""Tests for per-group concurrent AgentInterruptRegistry ref-counting and Kanban-SSOT SharedTaskBoard."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from monika.application.agent.harness.shared_task_board import SharedTaskBoard
from monika.application.analysis.tools.domain import kanban_tools
from monika.application.services.agent_interrupt_registry import AgentInterruptRegistry


@pytest.mark.asyncio
async def test_interrupt_registry_concurrent_task_set_refcounting_and_clear() -> None:
    reg = AgentInterruptRegistry()
    ev1 = asyncio.Event()
    ev2 = asyncio.Event()

    t1 = asyncio.create_task(ev1.wait())
    t2 = asyncio.create_task(ev2.wait())
    reg.register_running_task("macro", t1)
    reg.register_running_task("macro", t2)
    assert "macro" in reg.status_snapshot()["running_groups"]

    # Faster task finishes -> group must REMAIN running until second task unregisters!
    ev1.set()
    await t1
    reg.unregister_running_task("macro", t1)
    assert "macro" in reg.status_snapshot()["running_groups"]

    # Clearing nonexistent interrupt returns False; active interrupt returns True
    assert reg.clear_interrupt("macro") is False
    reg.request_interrupt("macro", reason="operator pause", requested_by="owner")
    assert reg.is_interrupted("macro") is True
    assert reg.clear_interrupt("macro") is True
    assert reg.is_interrupted("macro") is False

    # Wait for running task release timeout & completion paths
    assert await reg.wait_for_running_task_release("macro", timeout_seconds=0.02) is False
    ev2.set()
    assert await reg.wait_for_running_task_release("macro", timeout_seconds=1.0) is True
    reg.unregister_running_task("macro", t2)
    assert "macro" not in reg.status_snapshot()["running_groups"]

    # Backward-compatible whole-group unregister without task arg + unregister empty group
    reg.unregister_running_task("never_registered", t1)
    t3 = asyncio.create_task(asyncio.sleep(0))
    reg.register_running_task("news", t3)
    reg.unregister_running_task("news")
    assert "news" not in reg.status_snapshot()["running_groups"]
    await t3


@pytest.mark.asyncio
async def test_kanban_ssot_migrates_legacy_json_and_uses_shared_task_board(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    legacy = tmp_path / "kanban_board.json"
    legacy.write_text(
        json.dumps(
            {
                "backlog": [{"id": "task_leg1", "title": "Legacy Item", "priority": "high", "notes": "old note"}],
                "done": [],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(kanban_tools, "_KANBAN_DIR", tmp_path)
    monkeypatch.setattr(kanban_tools, "_KANBAN_FILE", legacy)

    listed = await kanban_tools.handle_manage_kanban_board(kanban_tools.KanbanBoardInput(action="list"))
    assert "Legacy Item" in listed
    assert (tmp_path / "kanban_board.json.migrated").exists()
    assert not legacy.exists()

    # Add in non-backlog column directly hits update_task_status branch
    added = await kanban_tools.handle_manage_kanban_board(
        kanban_tools.KanbanBoardInput(action="add", title="New Done Item", column="done", priority="urgent", notes="n2")
    )
    tid = added.split("'")[1]
    listed2 = await kanban_tools.handle_manage_kanban_board(kanban_tools.KanbanBoardInput(action="list"))
    assert "New Done Item" in listed2 and "Notes: n2" in listed2

    # Legacy migration handles non-dict/missing-id items, already existing migrated file & DB path default
    assert kanban_tools._resolve_board_db_path() == tmp_path / "kanban_board.db"
    monkeypatch.setattr(kanban_tools, "_KANBAN_FILE", None)
    assert kanban_tools._resolve_board_db_path() == tmp_path / "kanban_board.db"
    monkeypatch.setattr(kanban_tools, "_KANBAN_DIR", None)
    assert kanban_tools._resolve_board_db_path() is None
    monkeypatch.setattr(kanban_tools, "_KANBAN_DIR", tmp_path)
    monkeypatch.setattr(kanban_tools, "_KANBAN_FILE", legacy)

    # Re-write legacy with duplicate/bad items while .json.migrated already exists
    legacy.write_text(
        json.dumps(
            {
                "weird_col": [{"id": "task_leg1", "title": "Dup Item"}, {"title": "Missing ID"}, "not_a_dict"],
                "in_progress": [],
            }
        ),
        encoding="utf-8",
    )
    listed_dup = await kanban_tools.handle_manage_kanban_board(kanban_tools.KanbanBoardInput(action="list"))
    assert "Legacy Item" in listed_dup

    # Exercise OSError branch when legacy rename fails
    migrated_p = tmp_path / "kanban_board.json.migrated"
    if migrated_p.exists():
        migrated_p.unlink()

    def _fail_rename(self: Path, target: Path) -> Path:
        raise OSError("locked by external reader")

    monkeypatch.setattr(Path, "rename", _fail_rename)
    listed_rename_err = await kanban_tools.handle_manage_kanban_board(kanban_tools.KanbanBoardInput(action="list"))
    assert "Legacy Item" in listed_rename_err
    monkeypatch.undo()
    monkeypatch.setattr(kanban_tools, "_KANBAN_DIR", tmp_path)
    monkeypatch.setattr(kanban_tools, "_KANBAN_FILE", legacy)

    # Direct _decode_meta fallback on malformed JSON and non-dict JSON
    fake_bad = kanban_tools.TaskRecord(
        task_id="x1",
        title="Bad",
        description="{broken_json",
        status="todo",
        owner_agent_id=None,
        revision=1,
        dependencies=[],
        write_scope_paths=[],
        lease_expires_at=None,
        result_summary=None,
        created_at=0.0,
        updated_at=0.0,
    )
    assert kanban_tools._decode_meta(fake_bad) == ("backlog", "medium", "{broken_json")
    fake_list = kanban_tools.TaskRecord(
        task_id="x2",
        title="List",
        description="[]",
        status="in_progress",
        owner_agent_id=None,
        revision=1,
        dependencies=[],
        write_scope_paths=[],
        lease_expires_at=None,
        result_summary=None,
        created_at=0.0,
        updated_at=0.0,
    )
    assert kanban_tools._decode_meta(fake_list) == ("in_progress", "medium", "")
    fake_bad_col = kanban_tools.TaskRecord(
        task_id="x3",
        title="BadCol",
        description='{"column":"bogus","priority":"high","notes":"ok"}',
        status="todo",
        owner_agent_id=None,
        revision=1,
        dependencies=[],
        write_scope_paths=[],
        lease_expires_at=None,
        result_summary=None,
        created_at=0.0,
        updated_at=0.0,
    )
    assert kanban_tools._decode_meta(fake_bad_col) == ("backlog", "high", "ok")

    # Add in backlog (todo branch) then delete
    board = SharedTaskBoard(db_path=tmp_path / "kanban_board.db", session_id="default", team_id="kanban")
    added_bl = await kanban_tools.handle_manage_kanban_board(
        kanban_tools.KanbanBoardInput(action="add", title="Backlog Only")
    )
    tid_bl = added_bl.split("'")[1]
    assert board.delete_task(tid_bl) is True

    # SharedTaskBoard direct update_task_description & delete_task
    assert board.get_task(tid) is not None
    assert board.delete_task(tid) is True
    assert board.delete_task("missing") is False
