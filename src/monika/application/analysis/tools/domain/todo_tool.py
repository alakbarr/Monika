# ==============================================================================
# File: analysis/tools/domain/todo_tool.py
# ==============================================================================

"""
Structured Task & Checklist Tracking Tool for Complex Plans.
Enables Monika to maintain an explicit, stateful task list during multi-step
workflows, code refactors, trading strategy research, and general problem solving.
"""

from __future__ import annotations

from collections import OrderedDict
import inspect
import json
import logging
import os
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from monika.application.agent.harness.interactive_todo import VALID_STATUSES, TodoItem, TodoListState
from monika.application.analysis.tools.unified_registry import unified_tool_registry

logger = logging.getLogger("TradingAgent.Tools.Todo")

DEFAULT_TODO_FILE = "data/todos.json"


class TodoActionInput(BaseModel):
    """Schema for managing task checklist items."""

    action: str = Field(..., description="Action to perform: 'add', 'list', 'update', or 'clear'.")
    title: Optional[str] = Field(None, description="Title/description of the task (required for 'add').")
    task_id: Optional[int] = Field(None, description="Numeric ID of the task (required for 'update').")
    status: Optional[str] = Field(
        None, description="New status for 'update': 'pending', 'in_progress', 'completed', or 'cancelled'."
    )
    priority: Optional[str] = Field("medium", description="Priority level: 'low', 'medium', 'high', or 'critical'.")


class TodoTracker:
    """Manages persistent checklist items synchronized through `TodoListState`."""

    def __init__(self, file_path: Optional[str] = None):
        if file_path is None:
            from monika.core.paths import get_data_dir

            file_path = str(get_data_dir() / "todos.json")
        self.file_path = file_path
        self._state = TodoListState()
        self._todos: Dict[int, TodoItem] = {}
        self._next_id = 1
        self._load()

    def _sync_state(self) -> None:
        self._state.todos = sorted(self._todos.values(), key=lambda x: x.id)

    def _load(self) -> None:
        if os.path.exists(self.file_path):
            try:
                with open(self.file_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    for item in data:
                        t = TodoItem(**item)
                        self._todos[t.id] = t
                        if t.id >= self._next_id:
                            self._next_id = t.id + 1
                self._sync_state()
            except Exception as e:
                logger.debug(f"[TodoTracker] Could not load todos: {e}")

    def _save(self) -> None:
        self._sync_state()
        try:
            os.makedirs(os.path.dirname(os.path.abspath(self.file_path)), exist_ok=True)
            with open(self.file_path, "w", encoding="utf-8") as f:
                json.dump([asdict(t) for t in self._todos.values()], f, indent=2)
        except Exception as e:
            logger.debug(f"[TodoTracker] Could not save todos: {e}")

    def add(self, title: str, priority: str = "medium") -> TodoItem:
        item = TodoItem(
            id=self._next_id,
            title=title,
            status="pending",
            priority=priority.lower(),
            created_at=time.time(),
            updated_at=time.time(),
        )
        self._todos[item.id] = item
        self._next_id += 1
        self._save()
        return item

    def list_items(self, status: Optional[str] = None) -> List[TodoItem]:
        items = list(self._state.todos or self._todos.values())
        if status:
            s_clean = status.lower().strip()
            items = [i for i in items if i.status == s_clean]
        items.sort(key=lambda x: x.id)
        return items

    def update(self, task_id: int, status: str) -> Optional[TodoItem]:
        item = self._todos.get(task_id)
        if not item:
            return None
        s_clean = status.lower().strip()
        if s_clean not in VALID_STATUSES:
            raise ValueError(f"Invalid todo status '{status}'. Must be one of: {', '.join(sorted(VALID_STATUSES))}.")
        item.status = s_clean
        item.updated_at = time.time()
        self._save()
        return item

    def clear_completed(self) -> int:
        to_delete = [t.id for t in self._todos.values() if t.status in ("completed", "cancelled")]
        for tid in to_delete:
            del self._todos[tid]
        self._save()
        return len(to_delete)


MAX_SESSION_TRACKERS = 256
_default_tracker: Optional[TodoTracker] = None
_session_trackers: OrderedDict[str, TodoTracker] = OrderedDict()


def _get_default_tracker() -> TodoTracker:
    global _default_tracker
    if _default_tracker is None:
        _default_tracker = TodoTracker()
    return _default_tracker


def _resolve_todo_tracker(context: Optional[Any] = None) -> TodoTracker:
    if context is None:
        return _get_default_tracker()
    sid = context.get("session_id") if isinstance(context, dict) else getattr(context, "session_id", None)
    if not sid or not str(sid).strip():
        return _get_default_tracker()
    clean_sid = "".join(c if (c.isalnum() or c in "-_") else "_" for c in str(sid).strip())[:64]
    if clean_sid in _session_trackers:
        _session_trackers.move_to_end(clean_sid)
        return _session_trackers[clean_sid]
    from monika.core.paths import get_data_dir

    file_path = str(get_data_dir() / f"todos_{clean_sid}.json")
    tracker = TodoTracker(file_path=file_path)
    _session_trackers[clean_sid] = tracker
    if len(_session_trackers) > MAX_SESSION_TRACKERS:
        _session_trackers.popitem(last=False)
    return tracker


async def handle_todo_write(
    payload: Dict[str, Any],
    executor: Optional[Any] = None,
    context: Optional[Any] = None,
) -> Dict[str, Any]:
    """Record and update multi-step task planning checklist."""
    exec_obj = executor or context
    exec_method = getattr(exec_obj, "_tool_todo_write", None) if exec_obj is not None else None
    if callable(exec_method):
        res = exec_method(payload)
        if inspect.isawaitable(res):
            res = await res
        if isinstance(res, dict):
            return res
        return {"status": "error", "message": "Invalid _tool_todo_write response."}

    from monika.application.agent.harness.interactive_todo import TodoListState

    todo_state = getattr(exec_obj, "todo_state", None) if exec_obj is not None else None
    if todo_state is None:
        todo_state = TodoListState()
        if exec_obj is not None:
            try:
                setattr(exec_obj, "todo_state", todo_state)
            except (AttributeError, TypeError) as exc:
                logger.debug("Could not cache todo_state on executor %s: %s", type(exec_obj).__name__, exc)
    raw_todos = payload.get("todos", []) if isinstance(payload, dict) else []
    success, message = todo_state.update_todos(raw_todos)
    in_prog = todo_state.get_in_progress_task()
    return {
        "status": "success" if success else "error",
        "message": message,
        "todos": todo_state.to_dict_list(),
        "in_progress_task": in_prog.to_dict() if in_prog else None,
        "all_completed": todo_state.all_completed(),
    }


def _register_todo_write_tool() -> None:
    from monika.core.security.tool_classification import ToolCapability

    unified_tool_registry.register_tool(
        name="todo_write",
        category="TASK_MANAGEMENT",
        handler=handle_todo_write,
        description="Record and update a structured task checklist to plan multi-step work and track execution progress.",
        is_async=True,
        parallel_safe=False,
        capability=ToolCapability.WORKSPACE_WRITE,
    )


_register_todo_write_tool()


@unified_tool_registry.register(
    name="manage_todo",
    category="TASK_MANAGEMENT",
    input_model=TodoActionInput,
)
async def handle_manage_todo(
    params: TodoActionInput,
    context: Optional[Any] = None,
) -> Dict[str, Any]:
    """Manages the agent's active plan checklist and task statuses."""
    act = params.action.lower().strip()
    active_tracker = _resolve_todo_tracker(context)

    if act == "add":
        if not params.title:
            return {"success": False, "error": "Title is required to add a todo item."}
        item = active_tracker.add(params.title, priority=params.priority or "medium")
        return {
            "success": True,
            "message": f"Added task #{item.id}: '{item.title}'",
            "task": asdict(item),
        }

    elif act == "list":
        items = active_tracker.list_items(status=params.status)
        return {
            "success": True,
            "total": len(items),
            "tasks": [asdict(i) for i in items],
        }

    elif act == "update":
        if params.task_id is None:
            return {"success": False, "error": "task_id is required to update a task."}
        if not params.status:
            return {"success": False, "error": "status is required to update a task."}

        item = active_tracker.update(params.task_id, params.status)
        if not item:
            return {"success": False, "error": f"Task #{params.task_id} not found."}
        return {
            "success": True,
            "message": f"Task #{item.id} updated to status '{item.status}'",
            "task": asdict(item),
        }

    elif act == "clear":
        cleared_count = active_tracker.clear_completed()
        return {
            "success": True,
            "message": f"Cleared {cleared_count} completed/cancelled tasks.",
        }

    return {"success": False, "error": f"Unknown action '{act}'. Use 'add', 'list', 'update', or 'clear'."}
