# ==============================================================================
# File: tests/unit/application/agent/harness/test_shared_task_board_cas.py
# ==============================================================================

"""
Unit tests for Multi-Agent Shared Task Board with CAS Concurrency & Dependency DAG (Phase 5).
Verifies:
- Optimistic Concurrency Control (Compare-And-Swap) using integer revisions
- Cycle-free DAG task dependency resolution with Kahn's algorithm
- File-level write scope conflict detection and mutual exclusion
- Cascading failure propagation
- Multi-agent domain tools integration
"""

import json
import pytest

from pathlib import Path

from monika.application.agent.harness.shared_task_board import (
    CASConflictError,
    CycleDependencyError,
    SharedTaskBoard,
    TaskDependencyUnsatisfiedError,
    WriteScopeConflictError,
    get_shared_task_board,
)
from monika.application.analysis.tools.domain.task_board_tools import (
    ClaimBoardTaskInput,
    CompleteBoardTaskInput,
    CreateBoardTaskInput,
    ListBoardTasksInput,
    handle_claim_board_task,
    handle_complete_board_task,
    handle_create_board_task,
    handle_list_board_tasks,
)


def test_board_dag_cycle_detection():
    """Verify cycle detection rejects circular dependency graphs."""
    board = SharedTaskBoard(db_path=":memory:")
    try:
        # Create Task A
        board.create_task("task_a", "Task A", "First task")

        # Create Task B depending on A
        board.create_task("task_b", "Task B", "Second task", dependencies=["task_a"])

        # Create Task C depending on B
        board.create_task("task_c", "Task C", "Third task", dependencies=["task_b"])

        # Attempt to make Task A depend on Task C (A -> C -> B -> A) -> Cycle!
        with pytest.raises(CycleDependencyError):
            board.update_dependencies("task_a", dependencies=["task_c"])

        # Direct self cycle
        with pytest.raises(CycleDependencyError):
            board.create_task("task_self_cycle", "Self cycle", "Loops on itself", dependencies=["task_self_cycle"])
    finally:
        board.close()


def test_board_cas_optimistic_concurrency():
    """Verify Compare-And-Swap (CAS) prevents race conditions between parallel workers."""
    board = SharedTaskBoard(db_path=":memory:")
    try:
        board.create_task("task_parallel", "Work item", "Do calculation")
        task = board.get_task("task_parallel")
        assert task is not None
        assert task.revision == 1

        # Worker 1 claims task at rev 1 -> succeeds
        claimed = board.claim_task("task_parallel", agent_id="worker_1", expected_revision=1)
        assert claimed.status == "in_progress"
        assert claimed.revision == 2
        assert claimed.owner_agent_id == "worker_1"

        # Worker 2 attempts to claim task at rev 1 -> fails with CASConflictError!
        with pytest.raises(CASConflictError):
            board.claim_task("task_parallel", agent_id="worker_2", expected_revision=1)

        # Worker 1 completes task at rev 2 -> succeeds
        done = board.update_task_status(
            "task_parallel", agent_id="worker_1", new_status="completed", expected_revision=2, result_summary="Done"
        )
        assert done.status == "completed"
        assert done.revision == 3
    finally:
        board.close()


def test_board_dependency_gating():
    """Verify dependent tasks cannot be claimed until all prerequisite tasks are completed."""
    board = SharedTaskBoard(db_path=":memory:")
    try:
        board.create_task("fetch_data", "Fetch data", "Download bars")
        board.create_task("train_model", "Train model", "Run ML fit", dependencies=["fetch_data"])

        # Attempt to claim train_model before fetch_data is done -> rejected
        with pytest.raises(TaskDependencyUnsatisfiedError):
            board.claim_task("train_model", agent_id="worker_ml", expected_revision=1)

        # Worker claims and completes fetch_data
        board.claim_task("fetch_data", agent_id="worker_data", expected_revision=1)
        board.update_task_status("fetch_data", agent_id="worker_data", new_status="completed", expected_revision=2)

        # Now claiming train_model succeeds!
        claimed_ml = board.claim_task("train_model", agent_id="worker_ml", expected_revision=1)
        assert claimed_ml.status == "in_progress"
    finally:
        board.close()


def test_board_write_scope_conflict_detection():
    """Verify mutual exclusion prevents concurrent workers from holding overlapping file write scopes."""
    board = SharedTaskBoard(db_path=":memory:")
    try:
        board.create_task(
            "refactor_engine",
            "Refactor engine",
            "Edit engine",
            write_scope_paths=["src/monika/core/engine.py", "src/monika/core/config.py"],
        )
        board.create_task(
            "tweak_config",
            "Tweak config",
            "Edit config",
            write_scope_paths=["src/monika/core/config.py"],
        )

        # Worker 1 claims refactor_engine (locking engine.py and config.py)
        board.claim_task("refactor_engine", agent_id="worker_1", expected_revision=1, lease_ttl_seconds=180.0)

        # Worker 2 attempts to claim tweak_config which overlaps on config.py -> blocked!
        with pytest.raises(WriteScopeConflictError):
            board.claim_task("tweak_config", agent_id="worker_2", expected_revision=1)

        # Worker 1 finishes refactor_engine
        board.update_task_status("refactor_engine", agent_id="worker_1", new_status="completed", expected_revision=2)

        # Now Worker 2 can claim tweak_config!
        claimed = board.claim_task("tweak_config", agent_id="worker_2", expected_revision=1)
        assert claimed.status == "in_progress"
    finally:
        board.close()


def test_board_cascading_failure_propagation():
    """Verify failing a parent task cascades 'blocked' status to all downstream dependent tasks."""
    board = SharedTaskBoard(db_path=":memory:")
    try:
        board.create_task("step_1", "Step 1", "Root step")
        board.create_task("step_2", "Step 2", "Depends on 1", dependencies=["step_1"])

        board.claim_task("step_1", agent_id="w1", expected_revision=1)
        # Step 1 fails
        board.update_task_status(
            "step_1", agent_id="w1", new_status="failed", expected_revision=2, result_summary="Data source unreachable"
        )

        # Step 2 must be automatically blocked
        step2 = board.get_task("step_2")
        assert step2 is not None
        assert step2.status == "blocked"
        assert "Blocked by failure of prerequisite 'step_1'" in (step2.result_summary or "")
    finally:
        board.close()


@pytest.mark.asyncio
async def test_task_board_domain_tools_integration(tmp_path: Path):
    """Verify tool handlers for create, claim, complete, and list."""
    board = get_shared_task_board(db_path=tmp_path / "domain_tools_board.db")
    try:
        # 1. Create task via tool
        res_create = await handle_create_board_task(
            CreateBoardTaskInput(
                task_id="tool_task_1",
                title="Tool test",
                description="Testing via tool handler",
                dependencies=[],
                write_scope_paths=["src/test_file.py"],
            )
        )
        data_create = json.loads(res_create)
        assert data_create["status"] == "created"
        assert data_create["task"]["task_id"] == "tool_task_1"
        assert data_create["task"]["revision"] == 1

        # 2. Claim task via tool
        res_claim = await handle_claim_board_task(
            ClaimBoardTaskInput(
                task_id="tool_task_1",
                agent_id="test_worker_tool",
                expected_revision=1,
                lease_ttl_seconds=60.0,
            )
        )
        data_claim = json.loads(res_claim)
        assert data_claim["status"] == "claimed"
        assert data_claim["task"]["revision"] == 2
        assert data_claim["task"]["owner_agent_id"] == "test_worker_tool"

        # 3. List tasks via tool
        res_list = await handle_list_board_tasks(ListBoardTasksInput(status="in_progress"))
        data_list = json.loads(res_list)
        assert data_list["count"] >= 1
        assert any(t["task_id"] == "tool_task_1" for t in data_list["tasks"])

        # 4. Complete task via tool
        res_comp = await handle_complete_board_task(
            CompleteBoardTaskInput(
                task_id="tool_task_1",
                agent_id="test_worker_tool",
                status="completed",
                expected_revision=2,
                result_summary="Completed successfully.",
            )
        )
        data_comp = json.loads(res_comp)
        assert data_comp["status"] == "updated"
        assert data_comp["task"]["status"] == "completed"
        assert data_comp["task"]["revision"] == 3
    finally:
        board.close()
