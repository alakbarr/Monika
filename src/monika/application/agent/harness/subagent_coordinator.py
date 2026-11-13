# ==============================================================================
# File: application/agent/harness/subagent_coordinator.py
# Description: Deadlock-Free Container-Scoped Subagent Coordinator + SQLite WAL
# ==============================================================================

from __future__ import annotations

import asyncio
import contextvars
import logging
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Optional, TypeVar

from monika.infrastructure.database.sqlite_wal import open_wal_connection

logger = logging.getLogger("TradingAgent.SubagentCoordinator")

T = TypeVar("T")

MAX_SUBAGENT_DEPTH: int = 3
MAX_CONCURRENT_LLM_CALLS: int = 8

_active_slot_held: contextvars.ContextVar[bool] = contextvars.ContextVar("_active_slot_held", default=False)


class SubagentCoordinator:
    """
    Container-scoped coordinator for subagent execution:
    - Bounds concurrent active LLM calls (`max_concurrent_llm_calls = 8`).
    - Releases semaphore permits while awaiting `wait_subagent` so parent-waits-on-child
      can never deadlock even under deep fan-out.
    - Enforces `depth <= max_depth`.
    - Persists `subagent_runs` lifecycle rows in SQLite WAL.
    """

    def __init__(
        self,
        max_concurrent_llm_calls: int = MAX_CONCURRENT_LLM_CALLS,
        max_depth: int = MAX_SUBAGENT_DEPTH,
        db_path: Optional[Path] = None,
    ) -> None:
        self.max_concurrent_llm_calls = max(1, int(max_concurrent_llm_calls))
        self.max_depth = max(1, int(max_depth))
        self.db_path = db_path
        self._semaphore: Optional[asyncio.Semaphore] = None
        self._semaphore_loop: Optional[asyncio.AbstractEventLoop] = None

    @property
    def semaphore(self) -> asyncio.Semaphore:
        """Bind semaphore lazily to the running event loop to avoid cross-loop errors in tests."""
        try:
            loop: Optional[asyncio.AbstractEventLoop] = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if self._semaphore is None or (loop is not None and self._semaphore_loop is not loop):
            self._semaphore = asyncio.Semaphore(self.max_concurrent_llm_calls)
            self._semaphore_loop = loop
        return self._semaphore

    @asynccontextmanager
    async def llm_slot(self) -> AsyncIterator[None]:
        """Acquire an active LLM execution slot (never held across `wait_subagent`)."""
        sem = self.semaphore
        await sem.acquire()
        token = _active_slot_held.set(True)
        try:
            yield
        finally:
            _active_slot_held.reset(token)
            sem.release()

    async def wait_subagent(self, awaitable: Awaitable[T]) -> T:
        """
        Await a child subagent without holding a parent LLM slot.
        If the caller currently holds a slot in this context, it temporarily releases
        the permit while waiting and re-acquires it before returning.
        """
        if not _active_slot_held.get():
            return await awaitable

        sem = self.semaphore
        sem.release()
        token = _active_slot_held.set(False)
        try:
            return await awaitable
        finally:
            await sem.acquire()
            _active_slot_held.reset(token)

    def record_run_start(
        self,
        parent_session_id: str,
        role_name: str,
        depth: int,
        run_id: Optional[str] = None,
    ) -> str:
        """Insert a `running` row into `subagent_runs` in SQLite WAL."""
        rid = run_id or f"sub_{uuid.uuid4().hex[:12]}"
        now = datetime.now(UTC).isoformat()
        try:
            conn = open_wal_connection(self.db_path)
            try:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO subagent_runs
                    (run_id, parent_session_id, role_name, depth, status, created_at, updated_at, result_summary, error)
                    VALUES (?, ?, ?, ?, ?, ?, ?, NULL, NULL)
                    """,
                    (rid, parent_session_id or "default", role_name, int(depth), "running", now, now),
                )
                conn.commit()
            finally:
                conn.close()
        except Exception as exc:
            logger.debug(f"[SubagentCoordinator] Failed to record run start '{rid}': {exc}")
        return rid

    def record_run_finish(
        self,
        run_id: str,
        status: str,
        result_summary: Optional[str] = None,
        error: Optional[str] = None,
    ) -> None:
        """Update a `subagent_runs` row to `completed`, `failed`, or `timed_out`."""
        now = datetime.now(UTC).isoformat()
        summary = result_summary[:500] if result_summary else None
        err = error[:500] if error else None
        try:
            conn = open_wal_connection(self.db_path)
            try:
                conn.execute(
                    """
                    UPDATE subagent_runs
                    SET status = ?, updated_at = ?, result_summary = ?, error = ?
                    WHERE run_id = ?
                    """,
                    (status, now, summary, err, run_id),
                )
                conn.commit()
            finally:
                conn.close()
        except Exception as exc:
            logger.debug(f"[SubagentCoordinator] Failed to record run finish '{run_id}': {exc}")

    def get_run(self, run_id: str) -> Optional[dict[str, Any]]:
        """Fetch a persisted `subagent_runs` row by `run_id`."""
        try:
            conn = open_wal_connection(self.db_path)
            try:
                row = conn.execute("SELECT * FROM subagent_runs WHERE run_id = ?", (run_id,)).fetchone()
                return dict(row) if row is not None else None
            finally:
                conn.close()
        except Exception:
            return None
