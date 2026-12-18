# ==============================================================================
# File: domain/ports/runtime_stores_port.py
# ==============================================================================

"""Pure typed domain ports for Wave 4 unified runtime stores (Cron, TurnJournal, TaskBoard)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional, Protocol, Sequence, Union, runtime_checkable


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
class CronJobDTO:
    """Persistent cron schedule job payload."""

    job_id: str
    schedule_expression: str
    prompt: str
    name: str = ""
    target_delivery: str = "session"
    target_destination: Optional[str] = None
    workdir: Optional[str] = None
    monitor_script: Optional[str] = None
    last_monitor_hash: Optional[str] = None
    next_run_at: float = 0.0
    last_run_at: Optional[float] = None
    last_exit_code: Optional[int] = None
    last_output: Optional[str] = None
    is_active: bool = True
    no_agent: bool = False
    pending_slot: bool = False
    timeout_seconds: float = 300.0
    metadata_json: str = "{}"


@dataclass(frozen=True)
class TurnJournalRecordDTO:
    """Single durable turn journal event entry."""

    turn_id: str
    session_id: str
    sequence_num: int
    event_type: str
    payload: dict[str, object]
    created_at: float


@dataclass(frozen=True)
class BoardTaskDTO:
    """Persistent shared task board record with optimistic CAS revision."""

    task_id: str
    title: str
    description: str
    status: str
    owner_agent_id: Optional[str]
    revision: int
    dependencies: list[str] = field(default_factory=list)
    write_scope_paths: list[str] = field(default_factory=list)
    lease_expires_at: Optional[float] = None
    result_summary: Optional[str] = None
    created_at: float = 0.0
    updated_at: float = 0.0


@runtime_checkable
class CronStorePort(Protocol):
    """Persistence contract for cron jobs and transactional outbox deliveries."""

    def ensure_store(self, db_path: Optional[Union[str, Path]] = None) -> None:
        """Idempotently ensure cron storage schema exists."""
        ...

    def upsert_job(
        self,
        job: CronJobDTO,
        *,
        db_path: Optional[Union[str, Path]] = None,
    ) -> None:
        """Insert or replace a cron job record."""
        ...

    def delete_job(
        self,
        job_id: str,
        *,
        db_path: Optional[Union[str, Path]] = None,
    ) -> bool:
        """Delete a cron job by ID, returning True if deleted."""
        ...

    def get_job(
        self,
        job_id: str,
        *,
        db_path: Optional[Union[str, Path]] = None,
    ) -> Optional[CronJobDTO]:
        """Fetch a cron job by ID."""
        ...

    def list_jobs(
        self,
        *,
        active_only: bool = False,
        db_path: Optional[Union[str, Path]] = None,
    ) -> list[CronJobDTO]:
        """List scheduled cron jobs ordered by next_run_at."""
        ...

    def get_nearest_due_time(
        self,
        *,
        db_path: Optional[Union[str, Path]] = None,
    ) -> Optional[float]:
        """Return minimum next_run_at among active un-leased jobs."""
        ...

    def claim_due_jobs(
        self,
        *,
        now_ts: float,
        compute_next_run: Callable[[str, float, str], float],
        db_path: Optional[Union[str, Path]] = None,
        misfire_grace_seconds: float = 0.0,
    ) -> tuple[list[CronJobDTO], list[tuple[str, str]]]:
        """Atomically claim due jobs (setting pending_slot=1) and return skipped/invalid ones."""
        ...

    def enqueue_outbox_delivery(
        self,
        *,
        delivery_id: str,
        job_id: str,
        channel: str,
        destination: Optional[str],
        payload: str,
        now_ts: float,
        db_path: Optional[Union[str, Path]] = None,
    ) -> str:
        """Persist a new pending outbox delivery."""
        ...

    def acquire_outbox_lease(
        self,
        *,
        now_ts: float,
        batch_size: int = 10,
        lease_seconds: float = 300.0,
        db_path: Optional[Union[str, Path]] = None,
    ) -> list[dict[str, object]]:
        """Atomically lease pending or expired-lease failed outbox deliveries."""
        ...

    def mark_outbox_sent(
        self,
        *,
        delivery_id: str,
        now_ts: float,
        db_path: Optional[Union[str, Path]] = None,
    ) -> None:
        """Mark an outbox delivery SENT."""
        ...

    def mark_outbox_failed(
        self,
        *,
        delivery_id: str,
        error_message: str,
        now_ts: float,
        db_path: Optional[Union[str, Path]] = None,
    ) -> None:
        """Mark an outbox delivery FAILED with incremented retry count."""
        ...

    def release_pending_slot(
        self,
        *,
        job_id: str,
        exit_code: int,
        output: Optional[str],
        monitor_hash: Optional[str] = None,
        db_path: Optional[Union[str, Path]] = None,
    ) -> None:
        """Release job execution slot and persist run metadata."""
        ...

    def mark_hung_jobs(
        self,
        *,
        job_ids: Sequence[str],
        db_path: Optional[Union[str, Path]] = None,
    ) -> None:
        """Release pending slots and mark timed-out jobs."""
        ...

    def prune_outbox(
        self,
        *,
        cutoff_ts: float,
        db_path: Optional[Union[str, Path]] = None,
    ) -> int:
        """Delete old SENT/FAILED outbox deliveries prior to cutoff_ts."""
        ...

    def checkpoint_and_close(
        self,
        *,
        db_path: Optional[Union[str, Path]] = None,
    ) -> None:
        """Flush and release backing store handles."""
        ...


@runtime_checkable
class TurnJournalStorePort(Protocol):
    """Persistence contract for append-only TurnJournal and crash-recovery locks."""

    def ensure_store(self, db_path: Optional[Union[str, Path]] = None) -> None:
        """Ensure turn_journals storage exists."""
        ...

    def get_max_sequence(
        self,
        turn_id: str,
        *,
        db_path: Optional[Union[str, Path]] = None,
    ) -> int:
        """Return highest persisted sequence number for `turn_id`."""
        ...

    def append_event(
        self,
        *,
        turn_id: str,
        session_id: str,
        sequence_num: int,
        event_type: str,
        payload_json: str,
        created_at: float,
        db_path: Optional[Union[str, Path]] = None,
    ) -> None:
        """Append one durable journal event."""
        ...

    def has_turn_completed(
        self,
        turn_id: str,
        *,
        db_path: Optional[Union[str, Path]] = None,
    ) -> bool:
        """Return True if a TURN_COMPLETED entry exists for `turn_id`."""
        ...

    def is_reconciliation_required(
        self,
        session_id: Optional[str] = None,
        *,
        db_path: Optional[Union[str, Path]] = None,
    ) -> bool:
        """Return True if an active crash-recovery broker reconciliation lock exists."""
        ...

    def mark_reconciliation_required(
        self,
        session_id: str,
        reason: str,
        *,
        created_at: float,
        db_path: Optional[Union[str, Path]] = None,
    ) -> None:
        """Activate crash-recovery broker reconciliation lock for `session_id`."""
        ...

    def clear_reconciliation_lock(
        self,
        session_id: Optional[str] = None,
        *,
        db_path: Optional[Union[str, Path]] = None,
        evidence: str = "",
        cleared_at: Optional[float] = None,
    ) -> None:
        """Deactivate broker reconciliation lock(s)."""
        ...

    def list_incomplete_turns(
        self,
        session_id: Optional[str] = None,
        *,
        db_path: Optional[Union[str, Path]] = None,
    ) -> list[tuple[str, str]]:
        """Return `(turn_id, session_id)` pairs started/dispatched without completion or interruption."""
        ...

    def list_turn_entries(
        self,
        turn_id: str,
        *,
        session_id: Optional[str] = None,
        db_path: Optional[Union[str, Path]] = None,
    ) -> list[dict[str, object]]:
        """Return ordered journal entries for `turn_id`."""
        ...

    def mark_turns_interrupted(
        self,
        entries: Sequence[tuple[str, str, int, str, float]],
        locks: Sequence[tuple[str, str, float]],
        *,
        db_path: Optional[Union[str, Path]] = None,
    ) -> None:
        """Atomically record TURN_INTERRUPTED events and reconciliation locks."""
        ...

    def close(self, *, db_path: Optional[Union[str, Path]] = None) -> None:
        """Close backing store handles if isolated."""
        ...


@runtime_checkable
class TaskBoardStorePort(Protocol):
    """Persistence contract for multi-agent DAG SharedTaskBoard operations."""

    def ensure_store(self, db_path: Optional[Union[str, Path]] = None) -> None:
        """Ensure shared_tasks and task_history storage exist."""
        ...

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
        """Create a task atomically after cycle check."""
        ...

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
        """Replace dependencies of a task after DAG cycle check."""
        ...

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
        """Atomically claim a task with CAS revision, dependency, and write-scope checks."""
        ...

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
        """Atomically update task status and propagate cascading failure blocks."""
        ...

    def get_task(
        self,
        *,
        session_id: str,
        team_id: str,
        task_id: str,
        db_path: Optional[Union[str, Path]] = None,
    ) -> Optional[BoardTaskDTO]:
        """Fetch one task record."""
        ...

    def list_tasks(
        self,
        *,
        session_id: str,
        team_id: str,
        status: Optional[str] = None,
        owner_agent_id: Optional[str] = None,
        db_path: Optional[Union[str, Path]] = None,
    ) -> list[BoardTaskDTO]:
        """List task records in scope."""
        ...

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
        """Update task metadata/description payload atomically."""
        ...

    def delete_task(
        self,
        *,
        session_id: str,
        team_id: str,
        task_id: str,
        db_path: Optional[Union[str, Path]] = None,
    ) -> bool:
        """Delete a task record from scope; return True if deleted."""
        ...

    def close(self, *, db_path: Optional[Union[str, Path]] = None) -> None:
        """Close backing store handles if isolated."""
        ...


__all__ = [
    "BoardError",
    "BoardTaskDTO",
    "CASConflictError",
    "CronJobDTO",
    "CronStorePort",
    "CycleDependencyError",
    "TaskBoardStorePort",
    "TaskDependencyUnsatisfiedError",
    "TaskNotFoundError",
    "TurnJournalRecordDTO",
    "TurnJournalStorePort",
    "WriteScopeConflictError",
]
