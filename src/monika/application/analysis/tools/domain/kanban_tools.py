# ==============================================================================
# File: analysis/tools/domain/kanban_tools.py
# ==============================================================================

"""
Autonomous Kanban Task Board Management Tool backed by SharedTaskBoard (SSOT).

Stores session-isolated Kanban tasks inside the canonical `shared_tasks` SQL
table via `SharedTaskBoard(team_id="kanban")` while preserving one-time legacy
JSON migration and test path isolation (`_KANBAN_DIR` / `_KANBAN_FILE`).
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
from pathlib import Path
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from monika.application.agent.harness.shared_task_board import SharedTaskBoard, TaskRecord
from monika.application.analysis.tools.session_scope import resolve_tool_session_id
from monika.application.analysis.tools.unified_registry import unified_tool_registry
from monika.core.paths import get_data_dir

logger = logging.getLogger("TradingAgent.Tools.Kanban")

_KANBAN_DIR: Optional[Path] = None
_KANBAN_FILE: Optional[Path] = None

VALID_COLUMNS = frozenset({"backlog", "in_progress", "review", "done"})
_COLUMN_TO_STATUS: dict[str, str] = {
    "backlog": "todo",
    "in_progress": "in_progress",
    "review": "in_progress",
    "done": "completed",
}


class KanbanBoardInput(BaseModel):
    """Schema for managing autonomous kanban board tasks."""

    action: str = Field(..., description="Action to perform: 'list', 'add', 'move', or 'delete'.")
    task_id: Optional[str] = Field(
        default=None, description="Unique identifier of the task (required for 'move' and 'delete')."
    )
    title: Optional[str] = Field(default=None, description="Short summary or title of the task (required for 'add').")
    column: Optional[str] = Field(
        default="backlog", description="Column target: 'backlog', 'in_progress', 'review', or 'done'."
    )
    priority: Optional[str] = Field(default="medium", description="Priority: 'low', 'medium', 'high', or 'urgent'.")
    notes: Optional[str] = Field(default=None, description="Detailed description, checklist, or findings.")


def _resolve_kanban_dir() -> Path:
    return _KANBAN_DIR if _KANBAN_DIR is not None else get_data_dir()


def _resolve_kanban_file(context: Optional[Any] = None) -> Path:
    """Resolve legacy session-scoped Kanban JSON path for one-time migration."""
    kanban_dir = _resolve_kanban_dir()
    sid = resolve_tool_session_id(context=context)
    if not sid or sid == "default":
        return _KANBAN_FILE if _KANBAN_FILE is not None else (kanban_dir / "kanban_board.json")
    return kanban_dir / f"kanban_board_{sid}.json"


def _load_board(board_file: Optional[Path] = None) -> Dict[str, List[Dict[str, Any]]]:
    """Load legacy Kanban JSON snapshot safely (used by one-time SSOT migrator)."""
    target = board_file or (_KANBAN_FILE if _KANBAN_FILE is not None else (_resolve_kanban_dir() / "kanban_board.json"))
    if not target.exists():
        return {col: [] for col in VALID_COLUMNS}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        for col in VALID_COLUMNS:
            if col not in data:
                data[col] = []
        return data
    except Exception as e:
        logger.warning(f"[KanbanTool] Failed to read legacy board JSON, returning empty: {e}")
        return {col: [] for col in VALID_COLUMNS}


def _resolve_board_db_path() -> Optional[Path]:
    if _KANBAN_FILE is not None:
        return _KANBAN_FILE.parent / "kanban_board.db"
    if _KANBAN_DIR is not None:
        return _KANBAN_DIR / "kanban_board.db"
    return None


def _encode_meta(*, column: str, priority: str, notes: str) -> str:
    return json.dumps({"column": column, "priority": priority, "notes": notes}, ensure_ascii=False)


def _decode_meta(rec: TaskRecord) -> tuple[str, str, str]:
    col = "done" if rec.status == "completed" else ("in_progress" if rec.status == "in_progress" else "backlog")
    priority = "medium"
    notes = ""
    try:
        parsed = json.loads(rec.description or "{}")
        if isinstance(parsed, dict):
            raw_col = str(parsed.get("column") or col).lower().strip()
            if raw_col in VALID_COLUMNS:
                col = raw_col
            priority = str(parsed.get("priority") or "medium").lower().strip()
            notes = str(parsed.get("notes") or "")
    except Exception:
        notes = rec.description or ""
    return col, priority, notes


def _open_kanban_board(context: Optional[Any] = None) -> SharedTaskBoard:
    sid = resolve_tool_session_id(context=context) or "default"
    db_path = _resolve_board_db_path()
    board = SharedTaskBoard(db_path=db_path, session_id=sid, team_id="kanban")
    legacy_file = _resolve_kanban_file(context)
    if legacy_file.exists():
        legacy = _load_board(legacy_file)
        for col, tasks in legacy.items():
            target_col = col if col in VALID_COLUMNS else "backlog"
            for item in tasks if isinstance(tasks, list) else []:
                if not isinstance(item, dict) or not item.get("id") or not item.get("title"):
                    continue
                tid = str(item["id"])
                if board.get_task(tid) is not None:
                    continue
                _ = board.create_task(
                    task_id=tid,
                    title=str(item["title"]).strip(),
                    description=_encode_meta(
                        column=target_col,
                        priority=str(item.get("priority") or "medium").lower().strip(),
                        notes=str(item.get("notes") or ""),
                    ),
                )
        migrated_path = legacy_file.with_suffix(".json.migrated")
        try:
            if not migrated_path.exists():
                legacy_file.rename(migrated_path)
        except OSError as exc:
            logger.debug("Skipping legacy kanban file rename (%s): %s", legacy_file, exc)
    return board


@unified_tool_registry.register(
    name="manage_kanban_board",
    category="TASK_MANAGEMENT",
    input_model=KanbanBoardInput,
)
async def handle_manage_kanban_board(
    params: KanbanBoardInput,
    context: Optional[Any] = None,
) -> str:
    """Execute Kanban board state manipulation against SharedTaskBoard SSOT."""
    action = params.action.lower().strip()
    board = await asyncio.to_thread(_open_kanban_board, context)

    if action == "list":
        records = await asyncio.to_thread(board.list_tasks)
        grouped: dict[str, list[tuple[TaskRecord, str, str]]] = {col: [] for col in VALID_COLUMNS}
        for rec in records:
            col, prio, notes = _decode_meta(rec)
            grouped[col].append((rec, prio, notes))
        lines = ["# Kanban Board Status\n"]
        for col in ["backlog", "in_progress", "review", "done"]:
            tasks = grouped.get(col, [])
            lines.append(f"## {col.upper()} ({len(tasks)})")
            if not tasks:
                lines.append("  *(empty)*")
            for rec, prio, notes in tasks:
                lines.append(f"- `[{rec.task_id}]` **{rec.title}** (Priority: {prio})")
                if notes:
                    lines.append(f"  Notes: {notes}")
            lines.append("")
        return "\n".join(lines)

    if action == "add":
        if not params.title:
            return "Error: 'title' is required when adding a new task."
        target_col = (params.column or "backlog").lower().strip()
        if target_col not in VALID_COLUMNS:
            return f"Error: Invalid column '{target_col}'. Must be one of {sorted(VALID_COLUMNS)}"

        task_id = f"task_{secrets.token_hex(3)}"
        desc = _encode_meta(
            column=target_col,
            priority=(params.priority or "medium").lower().strip(),
            notes=params.notes or "",
        )
        created = await asyncio.to_thread(board.create_task, task_id, params.title.strip(), desc)
        target_status = _COLUMN_TO_STATUS[target_col]
        if target_status != "todo":
            await asyncio.to_thread(board.update_task_status, task_id, "kanban", target_status, created.revision)
        return f"Task '{task_id}' successfully added to column '{target_col}': {params.title}"

    if action == "move":
        if not params.task_id:
            return "Error: 'task_id' is required to move a task."
        target_col = (params.column or "done").lower().strip()
        if target_col not in VALID_COLUMNS:
            return f"Error: Invalid column '{target_col}'. Must be one of {sorted(VALID_COLUMNS)}"

        existing = await asyncio.to_thread(board.get_task, params.task_id)
        if existing is None:
            return f"Error: Task with ID '{params.task_id}' was not found on the board."

        _old_col, prio, old_notes = _decode_meta(existing)
        new_notes = f"{old_notes}\n[Update]: {params.notes}".strip() if params.notes else old_notes
        updated = await asyncio.to_thread(
            board.update_task_description,
            params.task_id,
            _encode_meta(column=target_col, priority=prio, notes=new_notes),
        )
        await asyncio.to_thread(
            board.update_task_status,
            params.task_id,
            "kanban",
            _COLUMN_TO_STATUS[target_col],
            updated.revision,
        )
        return f"Task '{params.task_id}' ('{existing.title}') moved to '{target_col}'."

    if action == "delete":
        if not params.task_id:
            return "Error: 'task_id' is required to delete a task."
        deleted = await asyncio.to_thread(board.delete_task, params.task_id)
        if not deleted:
            return f"Error: Task with ID '{params.task_id}' not found."
        return f"Task '{params.task_id}' deleted from kanban board."

    return f"Error: Unknown action '{action}'. Supported: 'list', 'add', 'move', 'delete'."


__all__ = [
    "KanbanBoardInput",
    "VALID_COLUMNS",
    "_load_board",
    "_resolve_kanban_dir",
    "_resolve_kanban_file",
    "handle_manage_kanban_board",
]
