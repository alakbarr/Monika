# ==============================================================================
# File: application/agent/harness/shared_task_board.py
# ==============================================================================

"""
Multi-Agent Shared Task Board with CAS Concurrency & Dependency DAG.
Institutional-grade multi-agent collaboration architecture.

Enforces:
- Optimistic Concurrency Control (Compare-And-Swap) using integer revisions
- Cycle-free DAG task dependency resolution with Kahn's algorithm
- File-level write scope conflict detection and mutual exclusion
- 180s lease TTL with automatic stale worker reclamation
- Cascading failure propagation across downstream dependent tasks
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

logger = logging.getLogger("TradingAgent.Harness.SharedTaskBoard")

_FALLBACK_BOARD_DIR = Path("data/task_board")
_DEFAULT_BOARD_DIR = _FALLBACK_BOARD_DIR
_DEFAULT_BOARD_FILE = _DEFAULT_BOARD_DIR / "shared_tasks.db"


class BoardError(Exception):
    """Base error for shared task board operations."""


class CASConflictError(BoardError):
    """Raised when an update fails due to an unexpected revision number."""


class CycleDependencyError(BoardError):
    """Raised when adding a dependency introduces a circular graph cycle."""


class WriteScopeConflictError(BoardError):
    """Raised when claiming a task whose write paths overlap with another active leased task."""


class TaskNotFoundError(BoardError):
    """Raised when the specified task_id does not exist."""


class TaskDependencyUnsatisfiedError(BoardError):
    """Raised when claiming a task whose prerequisite dependencies are not yet completed."""


@dataclass
class TaskRecord:
    task_id: str
    title: str
    description: str
    status: str  # "todo", "in_progress", "completed", "failed", "blocked"
    owner_agent_id: Optional[str]
    revision: int
    dependencies: List[str]
    write_scope_paths: List[str]
    lease_expires_at: Optional[float]
    result_summary: Optional[str]
    created_at: float
    updated_at: float

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class SharedTaskBoard:
    """
    Append-only SQLite WAL-backed task board with CAS locking and DAG dependency validation.
    """

    def __init__(
        self,
        db_path: Optional[str | Path] = None,
        session_id: str = "default",
        team_id: str = "default",
    ):
        self.session_id = session_id or "default"
        self.team_id = team_id or "default"
        if db_path is None:
            if _DEFAULT_BOARD_DIR != _FALLBACK_BOARD_DIR:
                board_dir = _DEFAULT_BOARD_DIR
                board_file = _DEFAULT_BOARD_FILE
            else:
                from monika.core.paths import get_data_dir

                board_dir = get_data_dir() / "task_board"
                board_file = board_dir / "shared_tasks.db"
            board_dir.mkdir(parents=True, exist_ok=True)
            self.db_path = str(board_file)
        else:
            self.db_path = str(db_path)
            if self.db_path != ":memory:":
                Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)

        self._lock = threading.Lock()
        self._conn: Optional[sqlite3.Connection] = None
        self._init_db()

    def _get_connection(self) -> sqlite3.Connection:
        if self._conn is None:
            self._conn = sqlite3.connect(
                self.db_path,
                check_same_thread=False,
                timeout=30.0,
            )
            self._conn.row_factory = sqlite3.Row
            if self.db_path != ":memory:":
                self._conn.execute("PRAGMA journal_mode = WAL;")
                self._conn.execute("PRAGMA synchronous = NORMAL;")
        return self._conn

    def _init_db(self) -> None:
        with self._lock:
            conn = self._get_connection()
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS board_tasks (
                    session_id TEXT NOT NULL DEFAULT 'default',
                    team_id TEXT NOT NULL DEFAULT 'default',
                    task_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    description TEXT NOT NULL,
                    status TEXT NOT NULL,
                    owner_agent_id TEXT,
                    revision INTEGER NOT NULL DEFAULT 1,
                    dependencies TEXT NOT NULL,
                    write_scope_paths TEXT NOT NULL,
                    lease_expires_at REAL,
                    result_summary TEXT,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (session_id, team_id, task_id)
                );
                """
            )
            cols = {row["name"] for row in conn.execute("PRAGMA table_info(board_tasks)").fetchall()}
            if "session_id" not in cols:
                conn.execute("ALTER TABLE board_tasks ADD COLUMN session_id TEXT NOT NULL DEFAULT 'default';")
            if "team_id" not in cols:
                conn.execute("ALTER TABLE board_tasks ADD COLUMN team_id TEXT NOT NULL DEFAULT 'default';")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS task_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT NOT NULL,
                    actor_agent_id TEXT NOT NULL,
                    from_status TEXT,
                    to_status TEXT,
                    revision INTEGER NOT NULL,
                    action_details TEXT,
                    timestamp REAL NOT NULL
                );
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_status ON board_tasks(status);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_owner ON board_tasks(owner_agent_id);")
            conn.commit()

    def _row_to_record(self, row: sqlite3.Row) -> TaskRecord:
        deps = json.loads(row["dependencies"]) if row["dependencies"] else []
        scopes = json.loads(row["write_scope_paths"]) if row["write_scope_paths"] else []
        return TaskRecord(
            task_id=row["task_id"],
            title=row["title"],
            description=row["description"],
            status=row["status"],
            owner_agent_id=row["owner_agent_id"],
            revision=row["revision"],
            dependencies=deps,
            write_scope_paths=scopes,
            lease_expires_at=row["lease_expires_at"],
            result_summary=row["result_summary"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def _canonicalize_paths(self, paths: List[str]) -> List[str]:
        canon: List[str] = []
        for p in paths:
            if p and str(p).strip():
                canon.append(os.path.normcase(os.path.abspath(str(p).strip())))
        return canon

    def _check_cycle(self, new_task_id: str, new_deps: List[str], conn: sqlite3.Connection) -> None:
        """Kahn's topological sort cycle check on the scoped (session_id, team_id) dependency graph."""
        rows = conn.execute(
            "SELECT task_id, dependencies FROM board_tasks WHERE session_id = ? AND team_id = ?",
            (self.session_id, self.team_id),
        ).fetchall()
        graph: Dict[str, List[str]] = {}
        for r in rows:
            t_id = r["task_id"]
            d_list = json.loads(r["dependencies"]) if r["dependencies"] else []
            graph[t_id] = d_list
        graph[new_task_id] = list(new_deps)

        # Kahn's algorithm: edges dep -> node
        all_nodes: Set[str] = set(graph.keys())
        for deps in graph.values():
            all_nodes.update(deps)

        in_degree: Dict[str, int] = {node: 0 for node in all_nodes}
        dependents: Dict[str, List[str]] = {node: [] for node in all_nodes}
        for node, deps in graph.items():
            for dep in set(deps):
                dependents[dep].append(node)
                in_degree[node] += 1

        queue: List[str] = [n for n, deg in in_degree.items() if deg == 0]
        visited_count = 0
        while queue:
            curr = queue.pop(0)
            visited_count += 1
            for nxt in dependents.get(curr, []):
                in_degree[nxt] -= 1
                if in_degree[nxt] == 0:
                    queue.append(nxt)

        if visited_count != len(all_nodes):
            raise CycleDependencyError(
                f"Circular dependency detected involving task '{new_task_id}' and dependency path."
            )

    def create_task(
        self,
        task_id: str,
        title: str,
        description: str,
        dependencies: Optional[List[str]] = None,
        write_scope_paths: Optional[List[str]] = None,
    ) -> TaskRecord:
        """Create a new task in the board, verifying DAG cycle-free invariants."""
        deps = dependencies or []
        scopes = self._canonicalize_paths(write_scope_paths or [])
        now_ts = time.time()

        with self._lock:
            conn = self._get_connection()
            # Check existence within (session_id, team_id)
            existing = conn.execute(
                "SELECT task_id FROM board_tasks WHERE session_id = ? AND team_id = ? AND task_id = ?",
                (self.session_id, self.team_id, task_id),
            ).fetchone()
            if existing:
                raise BoardError(f"Task with ID '{task_id}' already exists.")

            # Cycle detection
            self._check_cycle(task_id, deps, conn)

            conn.execute(
                """
                INSERT INTO board_tasks (
                    session_id, team_id, task_id, title, description, status, owner_agent_id, revision,
                    dependencies, write_scope_paths, lease_expires_at, result_summary,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, 'todo', NULL, 1, ?, ?, NULL, NULL, ?, ?)
                """,
                (
                    self.session_id,
                    self.team_id,
                    task_id,
                    title,
                    description,
                    json.dumps(deps),
                    json.dumps(scopes),
                    now_ts,
                    now_ts,
                ),
            )
            conn.execute(
                """
                INSERT INTO task_history (task_id, actor_agent_id, from_status, to_status, revision, action_details, timestamp)
                VALUES (?, 'system', NULL, 'todo', 1, 'Task created', ?)
                """,
                (task_id, now_ts),
            )
            conn.commit()

            return TaskRecord(
                task_id=task_id,
                title=title,
                description=description,
                status="todo",
                owner_agent_id=None,
                revision=1,
                dependencies=deps,
                write_scope_paths=scopes,
                lease_expires_at=None,
                result_summary=None,
                created_at=now_ts,
                updated_at=now_ts,
            )

    def update_dependencies(self, task_id: str, dependencies: List[str]) -> TaskRecord:
        """Update dependencies of a task, verifying cycle-free invariants."""
        with self._lock:
            conn = self._get_connection()
            row = conn.execute(
                "SELECT * FROM board_tasks WHERE task_id = ? AND session_id = ? AND team_id = ?",
                (task_id, self.session_id, self.team_id),
            ).fetchone()
            if not row:
                raise TaskNotFoundError(f"Task '{task_id}' was not found.")

            self._check_cycle(task_id, dependencies, conn)
            now_ts = time.time()
            conn.execute(
                "UPDATE board_tasks SET dependencies = ?, updated_at = ? WHERE task_id = ? AND session_id = ? AND team_id = ?",
                (json.dumps(dependencies), now_ts, task_id, self.session_id, self.team_id),
            )
            conn.commit()
            updated_row = conn.execute(
                "SELECT * FROM board_tasks WHERE task_id = ? AND session_id = ? AND team_id = ?",
                (task_id, self.session_id, self.team_id),
            ).fetchone()
            return self._row_to_record(updated_row)

    def claim_task(
        self,
        task_id: str,
        agent_id: str,
        expected_revision: int,
        lease_ttl_seconds: float = 180.0,
    ) -> TaskRecord:
        """
        Claim a task atomically using Compare-And-Swap (CAS) revision matching.
        Validates dependency completion and file write scope mutual exclusion.
        """
        now_ts = time.time()
        with self._lock:
            conn = self._get_connection()
            row = conn.execute(
                "SELECT * FROM board_tasks WHERE task_id = ? AND session_id = ? AND team_id = ?",
                (task_id, self.session_id, self.team_id),
            ).fetchone()
            if not row:
                raise TaskNotFoundError(f"Task '{task_id}' was not found.")

            actual_rev = int(row["revision"])
            if actual_rev != expected_revision:
                raise CASConflictError(
                    f"CAS revision mismatch for task '{task_id}': expected {expected_revision}, found {actual_rev}."
                )

            cur_status = row["status"]
            lease_exp = row["lease_expires_at"]

            # Allow claiming if todo, or if in_progress but lease expired
            is_stale_lease = cur_status == "in_progress" and lease_exp is not None and lease_exp < now_ts
            if cur_status not in ("todo", "in_progress") or (cur_status == "in_progress" and not is_stale_lease):
                if cur_status == "in_progress":
                    raise BoardError(
                        f"Task '{task_id}' is actively owned by '{row['owner_agent_id']}' until {lease_exp}."
                    )
                raise BoardError(f"Task '{task_id}' cannot be claimed in status '{cur_status}'.")

            # Check prerequisite dependencies
            deps = json.loads(row["dependencies"]) if row["dependencies"] else []
            for dep_id in deps:
                dep_row = conn.execute(
                    "SELECT status FROM board_tasks WHERE task_id = ? AND session_id = ? AND team_id = ?",
                    (dep_id, self.session_id, self.team_id),
                ).fetchone()
                if not dep_row:
                    raise TaskDependencyUnsatisfiedError(f"Prerequisite task '{dep_id}' does not exist.")
                if dep_row["status"] != "completed":
                    raise TaskDependencyUnsatisfiedError(
                        f"Prerequisite task '{dep_id}' is not completed (status='{dep_row['status']}')."
                    )

            # Check write scopes
            scopes = json.loads(row["write_scope_paths"]) if row["write_scope_paths"] else []
            if scopes:
                canon_scopes = set(scopes)
                active_rows = conn.execute(
                    "SELECT task_id, owner_agent_id, write_scope_paths FROM board_tasks WHERE session_id = ? AND team_id = ? AND status = 'in_progress' AND lease_expires_at > ? AND task_id != ?",
                    (self.session_id, self.team_id, now_ts, task_id),
                ).fetchall()
                for a_r in active_rows:
                    other_scopes = json.loads(a_r["write_scope_paths"]) if a_r["write_scope_paths"] else []
                    overlap = canon_scopes.intersection(set(other_scopes))
                    if overlap:
                        raise WriteScopeConflictError(
                            f"Write scope conflict: file(s) {list(overlap)} are actively locked by task '{a_r['task_id']}' (owner='{a_r['owner_agent_id']}')."
                        )

            new_rev = actual_rev + 1
            new_lease = now_ts + lease_ttl_seconds
            conn.execute(
                """
                UPDATE board_tasks
                SET owner_agent_id = ?, status = 'in_progress', revision = ?, lease_expires_at = ?, updated_at = ?
                WHERE task_id = ? AND session_id = ? AND team_id = ? AND revision = ?
                """,
                (agent_id, new_rev, new_lease, now_ts, task_id, self.session_id, self.team_id, actual_rev),
            )
            conn.execute(
                """
                INSERT INTO task_history (task_id, actor_agent_id, from_status, to_status, revision, action_details, timestamp)
                VALUES (?, ?, ?, 'in_progress', ?, ?, ?)
                """,
                (task_id, agent_id, cur_status, new_rev, f"Claimed by {agent_id} (TTL={lease_ttl_seconds}s)", now_ts),
            )
            conn.commit()

            return TaskRecord(
                task_id=task_id,
                title=row["title"],
                description=row["description"],
                status="in_progress",
                owner_agent_id=agent_id,
                revision=new_rev,
                dependencies=deps,
                write_scope_paths=scopes,
                lease_expires_at=new_lease,
                result_summary=row["result_summary"],
                created_at=row["created_at"],
                updated_at=now_ts,
            )

    def update_task_status(
        self,
        task_id: str,
        agent_id: str,
        new_status: str,
        expected_revision: int,
        result_summary: Optional[str] = None,
    ) -> TaskRecord:
        """
        Update task status (e.g. 'completed', 'failed', 'blocked') with CAS revision validation.
        Propagates cascading block to downstream dependent tasks if new_status is 'failed'.
        """
        valid_statuses = {"todo", "in_progress", "completed", "failed", "blocked"}
        if new_status not in valid_statuses:
            raise ValueError(f"Invalid status '{new_status}'. Allowed: {sorted(valid_statuses)}")

        now_ts = time.time()
        with self._lock:
            conn = self._get_connection()
            row = conn.execute(
                "SELECT * FROM board_tasks WHERE task_id = ? AND session_id = ? AND team_id = ?",
                (task_id, self.session_id, self.team_id),
            ).fetchone()
            if not row:
                raise TaskNotFoundError(f"Task '{task_id}' was not found.")

            actual_rev = int(row["revision"])
            if actual_rev != expected_revision:
                raise CASConflictError(
                    f"CAS revision mismatch for task '{task_id}': expected {expected_revision}, found {actual_rev}."
                )

            new_rev = actual_rev + 1
            cur_status = row["status"]

            conn.execute(
                """
                UPDATE board_tasks
                SET status = ?, revision = ?, lease_expires_at = NULL, result_summary = ?, updated_at = ?
                WHERE task_id = ? AND session_id = ? AND team_id = ? AND revision = ?
                """,
                (new_status, new_rev, result_summary, now_ts, task_id, self.session_id, self.team_id, actual_rev),
            )
            conn.execute(
                """
                INSERT INTO task_history (task_id, actor_agent_id, from_status, to_status, revision, action_details, timestamp)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task_id,
                    agent_id,
                    cur_status,
                    new_status,
                    new_rev,
                    result_summary or f"Status set to {new_status}",
                    now_ts,
                ),
            )

            # Cascading failure propagation: if failed, mark all dependent tasks blocked
            if new_status == "failed":
                all_tasks = conn.execute(
                    "SELECT task_id, dependencies, revision FROM board_tasks WHERE session_id = ? AND team_id = ? AND status = 'todo'",
                    (self.session_id, self.team_id),
                ).fetchall()
                for at in all_tasks:
                    d_list = json.loads(at["dependencies"]) if at["dependencies"] else []
                    if task_id in d_list:
                        dep_rev = int(at["revision"]) + 1
                        conn.execute(
                            """
                            UPDATE board_tasks
                            SET status = 'blocked', revision = ?, result_summary = ?, updated_at = ?
                            WHERE task_id = ? AND session_id = ? AND team_id = ?
                            """,
                            (
                                dep_rev,
                                f"Blocked by failure of prerequisite '{task_id}'",
                                now_ts,
                                at["task_id"],
                                self.session_id,
                                self.team_id,
                            ),
                        )
                        conn.execute(
                            """
                            INSERT INTO task_history (task_id, actor_agent_id, from_status, to_status, revision, action_details, timestamp)
                            VALUES (?, 'system', 'todo', 'blocked', ?, 'Cascading block from parent failure', ?)
                            """,
                            (at["task_id"], dep_rev, now_ts),
                        )

            conn.commit()

            deps = json.loads(row["dependencies"]) if row["dependencies"] else []
            scopes = json.loads(row["write_scope_paths"]) if row["write_scope_paths"] else []

            return TaskRecord(
                task_id=task_id,
                title=row["title"],
                description=row["description"],
                status=new_status,
                owner_agent_id=row["owner_agent_id"],
                revision=new_rev,
                dependencies=deps,
                write_scope_paths=scopes,
                lease_expires_at=None,
                result_summary=result_summary,
                created_at=row["created_at"],
                updated_at=now_ts,
            )

    def get_task(self, task_id: str) -> Optional[TaskRecord]:
        with self._lock:
            conn = self._get_connection()
            row = conn.execute(
                "SELECT * FROM board_tasks WHERE session_id = ? AND team_id = ? AND task_id = ?",
                (self.session_id, self.team_id, task_id),
            ).fetchone()
            if not row:
                return None
            return self._row_to_record(row)

    def list_tasks(
        self,
        status: Optional[str] = None,
        owner_agent_id: Optional[str] = None,
    ) -> List[TaskRecord]:
        with self._lock:
            conn = self._get_connection()
            query = "SELECT * FROM board_tasks WHERE session_id = ? AND team_id = ?"
            params: List[Any] = [self.session_id, self.team_id]
            if status:
                query += " AND status = ?"
                params.append(status)
            if owner_agent_id:
                query += " AND owner_agent_id = ?"
                params.append(owner_agent_id)
            query += " ORDER BY created_at ASC"

            rows = conn.execute(query, params).fetchall()
            return [self._row_to_record(r) for r in rows]

    async def aclaim_task(
        self,
        task_id: str,
        agent_id: str,
        expected_revision: int,
        lease_ttl_seconds: float = 180.0,
    ) -> TaskRecord:
        """Asynchronously claim a task without blocking the event loop."""
        return await asyncio.to_thread(
            self.claim_task,
            task_id=task_id,
            agent_id=agent_id,
            expected_revision=expected_revision,
            lease_ttl_seconds=lease_ttl_seconds,
        )

    async def aupdate_task_status(
        self,
        task_id: str,
        agent_id: str,
        new_status: str,
        expected_revision: int,
        result_summary: Optional[str] = None,
    ) -> TaskRecord:
        """Asynchronously update task status without blocking the event loop."""
        return await asyncio.to_thread(
            self.update_task_status,
            task_id=task_id,
            agent_id=agent_id,
            new_status=new_status,
            expected_revision=expected_revision,
            result_summary=result_summary,
        )

    async def aget_task(self, task_id: str) -> Optional[TaskRecord]:
        """Asynchronously fetch a task record."""
        return await asyncio.to_thread(self.get_task, task_id)

    async def alist_tasks(
        self,
        status: Optional[str] = None,
        owner_agent_id: Optional[str] = None,
    ) -> List[TaskRecord]:
        """Asynchronously list task records."""
        return await asyncio.to_thread(self.list_tasks, status=status, owner_agent_id=owner_agent_id)

    def close(self) -> None:
        with self._lock:
            if self._conn:
                try:
                    self._conn.close()
                except Exception as exc:
                    logger.debug("SharedTaskBoard SQLite close skipped: %s", exc)
                self._conn = None


_GLOBAL_BOARD: Optional[SharedTaskBoard] = None
_GLOBAL_BOARD_LOCK = threading.Lock()


def get_shared_task_board(
    db_path: Optional[str | Path] = None,
    session_id: str = "default",
    team_id: str = "default",
) -> SharedTaskBoard:
    """Get or initialize SharedTaskBoard (scoped when session_id/team_id are non-default)."""
    global _GLOBAL_BOARD
    if session_id != "default" or team_id != "default":
        return SharedTaskBoard(db_path=db_path, session_id=session_id, team_id=team_id)
    with _GLOBAL_BOARD_LOCK:
        if _GLOBAL_BOARD is None or db_path is not None:
            _GLOBAL_BOARD = SharedTaskBoard(db_path=db_path, session_id=session_id, team_id=team_id)
        return _GLOBAL_BOARD
