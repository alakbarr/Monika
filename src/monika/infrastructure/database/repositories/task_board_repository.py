# ==============================================================================
# File: infrastructure/database/repositories/task_board_repository.py
# ==============================================================================

"""SQLAlchemy repository implementing `TaskBoardStorePort` across SQLite and PostgreSQL 16."""

from __future__ import annotations

from collections import deque
from contextlib import contextmanager
import json
import logging
import os
from pathlib import Path
import threading
from typing import Iterator, Optional, Sequence, Union

from sqlalchemy import select, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from monika.domain.ports.runtime_stores_port import (
    BoardError,
    BoardTaskDTO,
    CASConflictError,
    CycleDependencyError,
    TaskBoardStorePort,
    TaskDependencyUnsatisfiedError,
    TaskNotFoundError,
    WriteScopeConflictError,
)
from monika.infrastructure.database.models import SharedTask, TaskHistory
from monika.infrastructure.database.sync_engine import (
    create_sync_session_factory,
    ensure_tables_sync,
    get_sync_engine,
)

logger = logging.getLogger("TradingAgent.Infrastructure.TaskBoardRepository")

_BOARD_TABLES = ("shared_tasks", "task_history")
_VALID_STATUSES = frozenset({"todo", "in_progress", "completed", "failed", "blocked"})


def _canonicalize_paths(paths: Sequence[str]) -> list[str]:
    canon: list[str] = []
    for p in paths:
        if p and str(p).strip():
            canon.append(os.path.normcase(os.path.abspath(str(p).strip())))
    return canon


def _to_dto(row: SharedTask) -> BoardTaskDTO:
    deps = json.loads(row.dependencies) if row.dependencies else []
    scopes = json.loads(row.write_scope_paths) if row.write_scope_paths else []
    return BoardTaskDTO(
        task_id=str(row.task_id),
        title=str(row.title),
        description=str(row.description or ""),
        status=str(row.status),
        owner_agent_id=row.owner_agent_id,
        revision=int(row.revision),
        dependencies=[str(d) for d in deps],
        write_scope_paths=[str(s) for s in scopes],
        lease_expires_at=float(row.lease_expires_at) if row.lease_expires_at is not None else None,
        result_summary=row.result_summary,
        created_at=float(row.created_at),
        updated_at=float(row.updated_at),
    )


def _check_cycle_in_session(
    sess: Session,
    session_id: str,
    team_id: str,
    new_task_id: str,
    new_deps: Sequence[str],
) -> None:
    rows = sess.execute(
        select(SharedTask.task_id, SharedTask.dependencies).where(
            SharedTask.session_id == session_id,
            SharedTask.team_id == team_id,
        )
    ).all()
    graph: dict[str, list[str]] = {}
    for t_id, raw_deps in rows:
        graph[str(t_id)] = json.loads(raw_deps) if raw_deps else []
    graph[new_task_id] = list(new_deps)

    all_nodes: set[str] = set(graph.keys())
    for deps in graph.values():
        all_nodes.update(deps)

    in_degree: dict[str, int] = {node: 0 for node in all_nodes}
    dependents: dict[str, list[str]] = {node: [] for node in all_nodes}
    for node, deps in graph.items():
        for dep in set(deps):
            dependents[dep].append(node)
            in_degree[node] += 1

    queue = deque([n for n, deg in in_degree.items() if deg == 0])
    visited_count = 0
    while queue:
        curr = queue.popleft()
        visited_count += 1
        for nxt in dependents.get(curr, ()):
            in_degree[nxt] -= 1
            if in_degree[nxt] == 0:
                queue.append(nxt)

    if visited_count != len(all_nodes):
        raise CycleDependencyError(f"Circular dependency detected involving task '{new_task_id}' and dependency path.")


class SqlAlchemyTaskBoardRepository(TaskBoardStorePort):
    """Unified SQLAlchemy persistence for SharedTask DAGs and TaskHistory audit logs."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._isolated_engines: dict[str, Engine] = {}
        self._factories: dict[str, sessionmaker[Session]] = {}

    def _resolve_factory(self, db_path: Optional[Union[str, Path]] = None) -> tuple[Engine, sessionmaker[Session]]:
        key = "__canonical__" if db_path is None else str(db_path)
        with self._lock:
            if key in self._isolated_engines:
                return self._isolated_engines[key], self._factories[key]
            is_mem = db_path is not None and str(db_path) == ":memory:"
            eng = get_sync_engine(db_path, isolated=is_mem or db_path is not None)
            ensure_tables_sync(eng, _BOARD_TABLES)
            factory = create_sync_session_factory(eng)
            if db_path is not None:
                self._isolated_engines[key] = eng
                self._factories[key] = factory
            return eng, factory

    @contextmanager
    def _session_scope(self, db_path: Optional[Union[str, Path]] = None) -> Iterator[Session]:
        _, factory = self._resolve_factory(db_path)
        with factory() as sess:
            try:
                yield sess
                sess.commit()
            except Exception:
                sess.rollback()
                raise

    def ensure_store(self, db_path: Optional[Union[str, Path]] = None) -> None:
        self._resolve_factory(db_path)

    def create_task(
        self,
        *,
        session_id: str,
        team_id: str,
        task_id: str,
        title: str,
        description: str,
        dependencies: Sequence[str],
        write_scope_paths: Sequence[str],
        now_ts: float,
        db_path: Optional[Union[str, Path]] = None,
    ) -> BoardTaskDTO:
        deps = list(dependencies)
        scopes = _canonicalize_paths(write_scope_paths)
        with self._lock, self._session_scope(db_path) as sess:
            existing = sess.get(SharedTask, (session_id, team_id, task_id))
            if existing is not None:
                raise BoardError(f"Task with ID '{task_id}' already exists.")
            _check_cycle_in_session(sess, session_id, team_id, task_id, deps)
            task = SharedTask(
                session_id=session_id,
                team_id=team_id,
                task_id=task_id,
                title=title,
                description=description,
                status="todo",
                owner_agent_id=None,
                revision=1,
                dependencies=json.dumps(deps),
                write_scope_paths=json.dumps(scopes),
                lease_expires_at=None,
                result_summary=None,
                created_at=now_ts,
                updated_at=now_ts,
            )
            sess.add(task)
            sess.add(
                TaskHistory(
                    session_id=session_id,
                    team_id=team_id,
                    task_id=task_id,
                    actor_agent_id="system",
                    from_status=None,
                    to_status="todo",
                    revision=1,
                    action_details="Task created",
                    timestamp=now_ts,
                )
            )
            return _to_dto(task)

    def update_dependencies(
        self,
        *,
        session_id: str,
        team_id: str,
        task_id: str,
        dependencies: Sequence[str],
        now_ts: float,
        db_path: Optional[Union[str, Path]] = None,
    ) -> BoardTaskDTO:
        deps = list(dependencies)
        with self._lock, self._session_scope(db_path) as sess:
            row = sess.get(SharedTask, (session_id, team_id, task_id))
            if row is None:
                raise TaskNotFoundError(f"Task '{task_id}' was not found.")
            _check_cycle_in_session(sess, session_id, team_id, task_id, deps)
            row.dependencies = json.dumps(deps)
            row.updated_at = now_ts
            return _to_dto(row)

    def claim_task(
        self,
        *,
        session_id: str,
        team_id: str,
        task_id: str,
        agent_id: str,
        expected_revision: int,
        lease_ttl_seconds: float,
        now_ts: float,
        db_path: Optional[Union[str, Path]] = None,
    ) -> BoardTaskDTO:
        with self._lock, self._session_scope(db_path) as sess:
            row = sess.get(SharedTask, (session_id, team_id, task_id))
            if row is None:
                raise TaskNotFoundError(f"Task '{task_id}' was not found.")

            actual_rev = int(row.revision)
            if actual_rev != expected_revision:
                raise CASConflictError(
                    f"CAS revision mismatch for task '{task_id}': expected {expected_revision}, found {actual_rev}."
                )

            cur_status = str(row.status)
            lease_exp = float(row.lease_expires_at) if row.lease_expires_at is not None else None
            is_stale_lease = cur_status == "in_progress" and lease_exp is not None and lease_exp < now_ts
            if cur_status not in ("todo", "in_progress") or (cur_status == "in_progress" and not is_stale_lease):
                if cur_status == "in_progress":
                    raise BoardError(f"Task '{task_id}' is actively owned by '{row.owner_agent_id}' until {lease_exp}.")
                raise BoardError(f"Task '{task_id}' cannot be claimed in status '{cur_status}'.")

            deps = json.loads(row.dependencies) if row.dependencies else []
            for dep_id in deps:
                dep_row = sess.get(SharedTask, (session_id, team_id, str(dep_id)))
                if dep_row is None:
                    raise TaskDependencyUnsatisfiedError(f"Prerequisite task '{dep_id}' does not exist.")
                if dep_row.status != "completed":
                    raise TaskDependencyUnsatisfiedError(
                        f"Prerequisite task '{dep_id}' is not completed (status='{dep_row.status}')."
                    )

            scopes = json.loads(row.write_scope_paths) if row.write_scope_paths else []
            if scopes:
                canon_scopes = set(scopes)
                active_rows = (
                    sess.execute(
                        select(SharedTask).where(
                            SharedTask.session_id == session_id,
                            SharedTask.team_id == team_id,
                            SharedTask.status == "in_progress",
                            SharedTask.lease_expires_at > now_ts,
                            SharedTask.task_id != task_id,
                        )
                    )
                    .scalars()
                    .all()
                )
                for other in active_rows:
                    other_scopes = json.loads(other.write_scope_paths) if other.write_scope_paths else []
                    overlap = canon_scopes.intersection(set(other_scopes))
                    if overlap:
                        raise WriteScopeConflictError(
                            f"Write scope conflict: file(s) {list(overlap)} are actively locked by task '{other.task_id}' (owner='{other.owner_agent_id}')."
                        )

            new_rev = actual_rev + 1
            new_lease = now_ts + lease_ttl_seconds
            upd = sess.execute(
                update(SharedTask)
                .where(
                    SharedTask.session_id == session_id,
                    SharedTask.team_id == team_id,
                    SharedTask.task_id == task_id,
                    SharedTask.revision == actual_rev,
                )
                .values(
                    owner_agent_id=agent_id,
                    status="in_progress",
                    revision=new_rev,
                    lease_expires_at=new_lease,
                    updated_at=now_ts,
                )
            )
            if not getattr(upd, "rowcount", 0):
                raise CASConflictError(f"CAS revision mismatch for task '{task_id}' during update.")

            sess.add(
                TaskHistory(
                    session_id=session_id,
                    team_id=team_id,
                    task_id=task_id,
                    actor_agent_id=agent_id,
                    from_status=cur_status,
                    to_status="in_progress",
                    revision=new_rev,
                    action_details=f"Claimed by {agent_id} (TTL={lease_ttl_seconds}s)",
                    timestamp=now_ts,
                )
            )
            sess.expire(row)
            return _to_dto(sess.get(SharedTask, (session_id, team_id, task_id)) or row)

    def update_task_status(
        self,
        *,
        session_id: str,
        team_id: str,
        task_id: str,
        agent_id: str,
        new_status: str,
        expected_revision: int,
        result_summary: Optional[str],
        now_ts: float,
        db_path: Optional[Union[str, Path]] = None,
    ) -> BoardTaskDTO:
        if new_status not in _VALID_STATUSES:
            raise ValueError(f"Invalid status '{new_status}'. Allowed: {sorted(_VALID_STATUSES)}")

        with self._lock, self._session_scope(db_path) as sess:
            row = sess.get(SharedTask, (session_id, team_id, task_id))
            if row is None:
                raise TaskNotFoundError(f"Task '{task_id}' was not found.")
            actual_rev = int(row.revision)
            if actual_rev != expected_revision:
                raise CASConflictError(
                    f"CAS revision mismatch for task '{task_id}': expected {expected_revision}, found {actual_rev}."
                )

            new_rev = actual_rev + 1
            cur_status = str(row.status)
            upd = sess.execute(
                update(SharedTask)
                .where(
                    SharedTask.session_id == session_id,
                    SharedTask.team_id == team_id,
                    SharedTask.task_id == task_id,
                    SharedTask.revision == actual_rev,
                )
                .values(
                    status=new_status,
                    revision=new_rev,
                    lease_expires_at=None,
                    result_summary=result_summary,
                    updated_at=now_ts,
                )
            )
            if not getattr(upd, "rowcount", 0):
                raise CASConflictError(f"CAS revision mismatch for task '{task_id}' during status update.")

            sess.add(
                TaskHistory(
                    session_id=session_id,
                    team_id=team_id,
                    task_id=task_id,
                    actor_agent_id=agent_id,
                    from_status=cur_status,
                    to_status=new_status,
                    revision=new_rev,
                    action_details=result_summary or f"Status set to {new_status}",
                    timestamp=now_ts,
                )
            )

            if new_status == "failed":
                todo_tasks = (
                    sess.execute(
                        select(SharedTask).where(
                            SharedTask.session_id == session_id,
                            SharedTask.team_id == team_id,
                            SharedTask.status == "todo",
                        )
                    )
                    .scalars()
                    .all()
                )
                for dep_task in todo_tasks:
                    d_list = json.loads(dep_task.dependencies) if dep_task.dependencies else []
                    if task_id in d_list:
                        dep_rev = int(dep_task.revision) + 1
                        dep_task.status = "blocked"
                        dep_task.revision = dep_rev
                        dep_task.result_summary = f"Blocked by failure of prerequisite '{task_id}'"
                        dep_task.updated_at = now_ts
                        sess.add(
                            TaskHistory(
                                session_id=session_id,
                                team_id=team_id,
                                task_id=dep_task.task_id,
                                actor_agent_id="system",
                                from_status="todo",
                                to_status="blocked",
                                revision=dep_rev,
                                action_details="Cascading block from parent failure",
                                timestamp=now_ts,
                            )
                        )

            sess.expire(row)
            return _to_dto(sess.get(SharedTask, (session_id, team_id, task_id)) or row)

    def get_task(
        self,
        *,
        session_id: str,
        team_id: str,
        task_id: str,
        db_path: Optional[Union[str, Path]] = None,
    ) -> Optional[BoardTaskDTO]:
        with self._lock, self._session_scope(db_path) as sess:
            row = sess.get(SharedTask, (session_id, team_id, task_id))
            return _to_dto(row) if row is not None else None

    def list_tasks(
        self,
        *,
        session_id: str,
        team_id: str,
        status: Optional[str] = None,
        owner_agent_id: Optional[str] = None,
        db_path: Optional[Union[str, Path]] = None,
    ) -> list[BoardTaskDTO]:
        with self._lock, self._session_scope(db_path) as sess:
            stmt = select(SharedTask).where(
                SharedTask.session_id == session_id,
                SharedTask.team_id == team_id,
            )
            if status:
                stmt = stmt.where(SharedTask.status == status)
            if owner_agent_id:
                stmt = stmt.where(SharedTask.owner_agent_id == owner_agent_id)
            stmt = stmt.order_by(SharedTask.created_at.asc())
            rows = sess.execute(stmt).scalars().all()
            return [_to_dto(r) for r in rows]

    def update_task_description(
        self,
        *,
        session_id: str,
        team_id: str,
        task_id: str,
        description: str,
        now_ts: float,
        db_path: Optional[Union[str, Path]] = None,
    ) -> BoardTaskDTO:
        with self._lock, self._session_scope(db_path) as sess:
            row = sess.get(SharedTask, (session_id, team_id, task_id))
            if row is None:
                raise TaskNotFoundError(f"Task '{task_id}' was not found.")
            row.description = description
            row.updated_at = now_ts
            row.revision = int(row.revision) + 1
            return _to_dto(row)

    def delete_task(
        self,
        *,
        session_id: str,
        team_id: str,
        task_id: str,
        db_path: Optional[Union[str, Path]] = None,
    ) -> bool:
        with self._lock, self._session_scope(db_path) as sess:
            row = sess.get(SharedTask, (session_id, team_id, task_id))
            if row is None:
                return False
            sess.delete(row)
            return True

    def close(self, *, db_path: Optional[Union[str, Path]] = None) -> None:
        with self._lock:
            key = "__canonical__" if db_path is None else str(db_path)
            eng = self._isolated_engines.pop(key, None)
            self._factories.pop(key, None)
            if eng is not None:
                try:
                    eng.dispose()
                except Exception as exc:
                    logger.debug("SharedTaskBoard engine dispose skipped: %s", exc)


__all__ = ["SqlAlchemyTaskBoardRepository"]
