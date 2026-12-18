# ==============================================================================
# File: application/agent/harness/shared_task_board.py
# ==============================================================================

"""
Multi-Agent Shared Task Board with CAS Concurrency & Dependency DAG.
Delegates durable persistence to `TaskBoardStorePort` (SQLite / PostgreSQL 16).
"""

from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass
import logging
from pathlib import Path
import threading
import time
from typing import Any, Dict, List, Optional

from monika.core.container import resolve_port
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

logger = logging.getLogger("TradingAgent.Harness.SharedTaskBoard")

_FALLBACK_BOARD_DIR = Path("data/task_board")
_DEFAULT_BOARD_DIR = _FALLBACK_BOARD_DIR
_DEFAULT_BOARD_FILE = _DEFAULT_BOARD_DIR / "shared_tasks.db"


@dataclass
class TaskRecord:
    task_id: str
    title: str
    description: str
    status: str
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


def _dto_to_record(dto: BoardTaskDTO) -> TaskRecord:
    return TaskRecord(
        task_id=dto.task_id,
        title=dto.title,
        description=dto.description,
        status=dto.status,
        owner_agent_id=dto.owner_agent_id,
        revision=dto.revision,
        dependencies=list(dto.dependencies),
        write_scope_paths=list(dto.write_scope_paths),
        lease_expires_at=dto.lease_expires_at,
        result_summary=dto.result_summary,
        created_at=dto.created_at,
        updated_at=dto.updated_at,
    )


class SharedTaskBoard:
    """DAG-validated task board delegating CAS persistence to `TaskBoardStorePort`."""

    def __init__(
        self,
        db_path: Optional[str | Path] = None,
        session_id: str = "default",
        team_id: str = "default",
        store: Optional[TaskBoardStorePort] = None,
    ) -> None:
        self.session_id = session_id or "default"
        self.team_id = team_id or "default"
        self._explicit_store = store
        if db_path is not None:
            self.db_path: Optional[str] = ":memory:" if str(db_path) == ":memory:" else str(Path(db_path))
        elif _DEFAULT_BOARD_DIR != _FALLBACK_BOARD_DIR:
            self.db_path = str(_DEFAULT_BOARD_FILE)
        else:
            self.db_path = None
        if self.db_path and self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_db()

    def _get_store(self) -> TaskBoardStorePort:
        return resolve_port("task_board_store", TaskBoardStorePort, explicit=self._explicit_store)

    def _init_db(self) -> None:
        with self._lock:
            self._get_store().ensure_store(self.db_path)

    def create_task(
        self,
        task_id: str,
        title: str,
        description: str,
        dependencies: Optional[List[str]] = None,
        write_scope_paths: Optional[List[str]] = None,
    ) -> TaskRecord:
        now_ts = time.time()
        with self._lock:
            dto = self._get_store().create_task(
                session_id=self.session_id,
                team_id=self.team_id,
                task_id=task_id,
                title=title,
                description=description,
                dependencies=dependencies or [],
                write_scope_paths=write_scope_paths or [],
                now_ts=now_ts,
                db_path=self.db_path,
            )
            return _dto_to_record(dto)

    def update_dependencies(self, task_id: str, dependencies: List[str]) -> TaskRecord:
        now_ts = time.time()
        with self._lock:
            dto = self._get_store().update_dependencies(
                session_id=self.session_id,
                team_id=self.team_id,
                task_id=task_id,
                dependencies=dependencies,
                now_ts=now_ts,
                db_path=self.db_path,
            )
            return _dto_to_record(dto)

    def claim_task(
        self,
        task_id: str,
        agent_id: str,
        expected_revision: int,
        lease_ttl_seconds: float = 180.0,
    ) -> TaskRecord:
        now_ts = time.time()
        with self._lock:
            dto = self._get_store().claim_task(
                session_id=self.session_id,
                team_id=self.team_id,
                task_id=task_id,
                agent_id=agent_id,
                expected_revision=expected_revision,
                lease_ttl_seconds=lease_ttl_seconds,
                now_ts=now_ts,
                db_path=self.db_path,
            )
            return _dto_to_record(dto)

    def update_task_status(
        self,
        task_id: str,
        agent_id: str,
        new_status: str,
        expected_revision: int,
        result_summary: Optional[str] = None,
    ) -> TaskRecord:
        now_ts = time.time()
        with self._lock:
            dto = self._get_store().update_task_status(
                session_id=self.session_id,
                team_id=self.team_id,
                task_id=task_id,
                agent_id=agent_id,
                new_status=new_status,
                expected_revision=expected_revision,
                result_summary=result_summary,
                now_ts=now_ts,
                db_path=self.db_path,
            )
            return _dto_to_record(dto)

    def get_task(self, task_id: str) -> Optional[TaskRecord]:
        with self._lock:
            dto = self._get_store().get_task(
                session_id=self.session_id,
                team_id=self.team_id,
                task_id=task_id,
                db_path=self.db_path,
            )
            return _dto_to_record(dto) if dto is not None else None

    def list_tasks(
        self,
        status: Optional[str] = None,
        owner_agent_id: Optional[str] = None,
    ) -> List[TaskRecord]:
        with self._lock:
            dtos = self._get_store().list_tasks(
                session_id=self.session_id,
                team_id=self.team_id,
                status=status,
                owner_agent_id=owner_agent_id,
                db_path=self.db_path,
            )
            return [_dto_to_record(d) for d in dtos]

    def update_task_description(self, task_id: str, description: str) -> TaskRecord:
        now_ts = time.time()
        with self._lock:
            dto = self._get_store().update_task_description(
                session_id=self.session_id,
                team_id=self.team_id,
                task_id=task_id,
                description=description,
                now_ts=now_ts,
                db_path=self.db_path,
            )
            return _dto_to_record(dto)

    def delete_task(self, task_id: str) -> bool:
        with self._lock:
            return bool(
                self._get_store().delete_task(
                    session_id=self.session_id,
                    team_id=self.team_id,
                    task_id=task_id,
                    db_path=self.db_path,
                )
            )

    async def aclaim_task(
        self,
        task_id: str,
        agent_id: str,
        expected_revision: int,
        lease_ttl_seconds: float = 180.0,
    ) -> TaskRecord:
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
        return await asyncio.to_thread(
            self.update_task_status,
            task_id=task_id,
            agent_id=agent_id,
            new_status=new_status,
            expected_revision=expected_revision,
            result_summary=result_summary,
        )

    async def aget_task(self, task_id: str) -> Optional[TaskRecord]:
        return await asyncio.to_thread(self.get_task, task_id)

    async def alist_tasks(
        self,
        status: Optional[str] = None,
        owner_agent_id: Optional[str] = None,
    ) -> List[TaskRecord]:
        return await asyncio.to_thread(self.list_tasks, status=status, owner_agent_id=owner_agent_id)

    def close(self) -> None:
        with self._lock:
            try:
                self._get_store().close(db_path=self.db_path)
            except Exception as exc:
                logger.debug("SharedTaskBoard store close skipped: %s", exc)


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


__all__ = [
    "BoardError",
    "CASConflictError",
    "CycleDependencyError",
    "SharedTaskBoard",
    "TaskDependencyUnsatisfiedError",
    "TaskNotFoundError",
    "TaskRecord",
    "WriteScopeConflictError",
    "get_shared_task_board",
]
