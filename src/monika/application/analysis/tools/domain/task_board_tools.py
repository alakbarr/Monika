# ==============================================================================
# File: analysis/tools/domain/task_board_tools.py
# ==============================================================================

"""
Multi-Agent Shared Task Board Domain Tools.
Institutional-grade multi-agent collaboration architecture.

Enables autonomous agents to:
- Declare tasks with dependencies and file write-scopes (DAG validation)
- Claim tasks with Compare-And-Swap (CAS) revision locking
- Mark tasks completed or failed with result summaries and cascading blocks
- Inspect the active task board topology
"""

from __future__ import annotations

import json
import logging
from typing import Any, List, Optional

from pydantic import BaseModel, Field

from monika.application.agent.harness.shared_task_board import (
    BoardError,
    CASConflictError,
    CycleDependencyError,
    SharedTaskBoard,
    TaskDependencyUnsatisfiedError,
    TaskNotFoundError,
    WriteScopeConflictError,
    get_shared_task_board,
)
from monika.application.analysis.tools.session_scope import resolve_tool_session_id
from monika.application.analysis.tools.unified_registry import unified_tool_registry

logger = logging.getLogger("TradingAgent.Tools.TaskBoard")


def _resolve_board_for_context(context: Optional[Any]) -> tuple[Any, bool]:
    """Return (board, should_close_after) scoped to the active tool context."""
    sid = resolve_tool_session_id(context=context) or "default"
    raw_tid = context.get("team_id") if isinstance(context, dict) else getattr(context, "team_id", None)
    tid = str(raw_tid or "").strip() or "default"
    board = get_shared_task_board(session_id=sid, team_id=tid)
    is_scoped_instance = (sid != "default" or tid != "default") and isinstance(board, SharedTaskBoard)
    return board, is_scoped_instance


class CreateBoardTaskInput(BaseModel):
    task_id: str = Field(..., description="Unique alphanumeric identifier for the task.")
    title: str = Field(..., description="Short summary of the task.")
    description: str = Field(..., description="Detailed instructions, deliverables, and acceptance criteria.")
    dependencies: Optional[List[str]] = Field(
        default=None, description="List of task_ids that must be completed before this task can start."
    )
    write_scope_paths: Optional[List[str]] = Field(
        default=None, description="List of file paths this task plans to mutate (for mutual exclusion)."
    )


class ClaimBoardTaskInput(BaseModel):
    task_id: str = Field(..., description="Unique identifier of the task to claim.")
    agent_id: str = Field(..., description="Identifier of the claiming agent worker.")
    expected_revision: int = Field(..., description="Expected task revision for Compare-And-Swap (CAS) matching.")
    lease_ttl_seconds: Optional[float] = Field(
        default=180.0, description="Lease duration in seconds before worker is deemed stalled."
    )


class CompleteBoardTaskInput(BaseModel):
    task_id: str = Field(..., description="Unique identifier of the task.")
    agent_id: str = Field(..., description="Identifier of the agent updating the task.")
    status: str = Field(..., description="Target status: 'completed' or 'failed'.")
    expected_revision: int = Field(..., description="Expected task revision for Compare-And-Swap (CAS) matching.")
    result_summary: Optional[str] = Field(
        default=None, description="Summary of work performed, test evidence, or failure reason."
    )


class ListBoardTasksInput(BaseModel):
    status: Optional[str] = Field(
        default=None, description="Filter by status: 'todo', 'in_progress', 'completed', 'failed', 'blocked'."
    )
    owner_agent_id: Optional[str] = Field(default=None, description="Filter by assigned agent ID.")


@unified_tool_registry.register(
    name="create_board_task",
    category="MULTI_AGENT",
    input_model=CreateBoardTaskInput,
)
async def handle_create_board_task(
    params: CreateBoardTaskInput,
    context: Optional[Any] = None,
) -> str:
    """Create a new task on the shared multi-agent board, enforcing DAG cycle-free invariants."""
    board, should_close = _resolve_board_for_context(context)
    try:
        task = board.create_task(
            task_id=params.task_id,
            title=params.title,
            description=params.description,
            dependencies=params.dependencies,
            write_scope_paths=params.write_scope_paths,
        )
        return json.dumps(
            {
                "status": "created",
                "task": task.to_dict(),
            },
            indent=2,
        )
    except CycleDependencyError as e:
        return json.dumps({"status": "rejected", "error": f"CycleDependencyError: {e}"})
    except BoardError as e:
        return json.dumps({"status": "rejected", "error": f"BoardError: {e}"})
    finally:
        if should_close:
            board.close()


@unified_tool_registry.register(
    name="claim_board_task",
    category="MULTI_AGENT",
    input_model=ClaimBoardTaskInput,
)
async def handle_claim_board_task(
    params: ClaimBoardTaskInput,
    context: Optional[Any] = None,
) -> str:
    """Claim a task using Compare-And-Swap (CAS) revision matching and write-scope validation."""
    board, should_close = _resolve_board_for_context(context)
    try:
        task = board.claim_task(
            task_id=params.task_id,
            agent_id=params.agent_id,
            expected_revision=params.expected_revision,
            lease_ttl_seconds=params.lease_ttl_seconds or 180.0,
        )
        return json.dumps(
            {
                "status": "claimed",
                "task": task.to_dict(),
            },
            indent=2,
        )
    except CASConflictError as e:
        return json.dumps({"status": "conflict", "error": f"CASConflictError: {e}"})
    except WriteScopeConflictError as e:
        return json.dumps({"status": "scope_conflict", "error": f"WriteScopeConflictError: {e}"})
    except TaskDependencyUnsatisfiedError as e:
        return json.dumps({"status": "dependencies_unsatisfied", "error": f"TaskDependencyUnsatisfiedError: {e}"})
    except (TaskNotFoundError, BoardError) as e:
        return json.dumps({"status": "error", "error": str(e)})
    finally:
        if should_close:
            board.close()


@unified_tool_registry.register(
    name="complete_board_task",
    category="MULTI_AGENT",
    input_model=CompleteBoardTaskInput,
)
async def handle_complete_board_task(
    params: CompleteBoardTaskInput,
    context: Optional[Any] = None,
) -> str:
    """Mark a task completed or failed with CAS verification and failure cascading."""
    board, should_close = _resolve_board_for_context(context)
    try:
        task = board.update_task_status(
            task_id=params.task_id,
            agent_id=params.agent_id,
            new_status=params.status.lower().strip(),
            expected_revision=params.expected_revision,
            result_summary=params.result_summary,
        )
        return json.dumps(
            {
                "status": "updated",
                "task": task.to_dict(),
            },
            indent=2,
        )
    except CASConflictError as e:
        return json.dumps({"status": "conflict", "error": f"CASConflictError: {e}"})
    except (TaskNotFoundError, BoardError, ValueError) as e:
        return json.dumps({"status": "error", "error": str(e)})
    finally:
        if should_close:
            board.close()


@unified_tool_registry.register(
    name="list_board_tasks",
    category="MULTI_AGENT",
    input_model=ListBoardTasksInput,
)
async def handle_list_board_tasks(
    params: ListBoardTasksInput,
    context: Optional[Any] = None,
) -> str:
    """List tasks on the shared board filtered by status or owner."""
    board, should_close = _resolve_board_for_context(context)
    try:
        tasks = board.list_tasks(status=params.status, owner_agent_id=params.owner_agent_id)
        return json.dumps(
            {
                "count": len(tasks),
                "tasks": [t.to_dict() for t in tasks],
            },
            indent=2,
        )
    finally:
        if should_close:
            board.close()
