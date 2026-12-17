# ==============================================================================
# File: infrastructure/database/session_db_wal.py
# ==============================================================================

"""
Unified Session Storage & WAL Manager (`session_wal_entries` ORM Table).
Supports canonical SQLite/PostgreSQL 16 persistence via SQLAlchemy while
preserving synchronous/isolated-path compatibility for harness & repair tests.
"""

from __future__ import annotations

from contextlib import contextmanager
import json
import logging
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any, ContextManager, Dict, Generator, List, Optional, Tuple

from sqlalchemy import delete, func, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from monika.core.paths import get_data_dir, get_session_db_path
from monika.core.primitives.file_lock import FileLockGuard
from monika.infrastructure.database.models import SessionWalEntry
from monika.infrastructure.database.sync_engine import (
    create_sync_session_factory,
    ensure_tables_sync,
    get_sync_engine,
)

logger = logging.getLogger("TradingAgent.Database.SessionDbWal")

DEFAULT_SESSION_DB_PATH = get_session_db_path()
_SESSION_WAL_TABLES = ("session_wal_entries", "repair_ledger")


def check_fd_headroom(reserve: int = 64) -> bool:
    """Return True if process file-descriptor headroom is healthy or unconstrained."""
    import sys

    if sys.platform != "win32":
        try:
            import resource

            soft_limit, _ = resource.getrlimit(resource.RLIMIT_NOFILE)
            if soft_limit != resource.RLIM_INFINITY:
                fd_dir = Path("/proc/self/fd")
                if fd_dir.exists():
                    open_count = len(list(fd_dir.iterdir()))
                    return (soft_limit - open_count) > reserve
        except Exception:
            return True
    return True


class SessionDbReadPool:
    """Compatibility wrapper over SQLAlchemy engine connection pool for read callers."""

    def __init__(self, db_path: Path, max_connections: int = 8) -> None:
        self.db_path = Path(db_path)
        self.max_connections = max(1, int(max_connections))
        self._closed = False
        self._engine = get_sync_engine(self.db_path, isolated=True)
        self._conns_lock = threading.RLock()
        self._active_conns: set[Any] = set()
        self._semaphore = threading.BoundedSemaphore(self.max_connections)

    @contextmanager
    def acquire_reader(self, timeout: float = 5.0) -> Generator[Any, None, None]:
        """Acquire a DBAPI reader connection managed by SQLAlchemy."""
        if self._closed:
            raise RuntimeError("SessionDbReadPool is closed.")
        if not self._semaphore.acquire(timeout=max(0.0, float(timeout))):
            raise TimeoutError(f"Timed out waiting for SQLite reader connection ({timeout}s).")
        raw: Any = None
        try:
            raw = self._engine.raw_connection()
            drv = getattr(raw, "driver_connection", raw)
            if isinstance(drv, sqlite3.Connection):
                drv.row_factory = sqlite3.Row
            with self._conns_lock:
                self._active_conns.add(raw)
            yield drv
        finally:
            if raw is not None:
                with self._conns_lock:
                    self._active_conns.discard(raw)
                try:
                    raw.close()
                except Exception as exc:
                    logger.debug("[SessionDbReadPool] Reader close skipped: %s", exc)
            self._semaphore.release()

    def close(self) -> None:
        self._closed = True
        with self._conns_lock:
            conns = list(self._active_conns)
            self._active_conns.clear()
        for c in conns:
            try:
                c.close()
            except Exception as exc:
                logger.debug("[SessionDbReadPool] Active close skipped: %s", exc)
        try:
            self._engine.dispose()
        except Exception as exc:
            logger.debug("[SessionDbReadPool] Engine dispose skipped: %s", exc)


class SessionDbWal:
    """Unified session history, message, and tool execution store backed by `session_wal_entries`."""

    def __init__(self, db_path: Optional[Path] = None, enable_read_pool: bool = True) -> None:
        self._explicit_db_path = Path(db_path) if db_path is not None else None
        if self._explicit_db_path is not None:
            self.db_path = self._explicit_db_path
        else:
            from monika.infrastructure.database.db import get_canonical_db_path

            self.db_path = get_canonical_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.lock_path = self.db_path.with_suffix(".lock")
        self._lock = threading.RLock()
        self._raw_conns_lock = threading.RLock()
        self._raw_conns: list[Any] = []
        self._enable_read_pool = enable_read_pool
        self._read_pool: Optional[SessionDbReadPool] = (
            SessionDbReadPool(self.db_path) if (enable_read_pool and self._explicit_db_path is not None) else None
        )
        self._engine: Engine = get_sync_engine(self._explicit_db_path, isolated=self._explicit_db_path is not None)
        ensure_tables_sync(self._engine, _SESSION_WAL_TABLES)
        self._factory: sessionmaker[Session] = create_sync_session_factory(self._engine)

    @property
    def engine(self) -> Engine:
        return self._engine

    @property
    def session_factory(self) -> sessionmaker[Session]:
        return self._factory

    def get_connection(self) -> Any:
        """Return a raw DBAPI connection for FTS5 or SQLite maintenance helpers."""
        raw = self._engine.raw_connection()
        drv = getattr(raw, "driver_connection", raw)
        if isinstance(drv, sqlite3.Connection):
            drv.row_factory = sqlite3.Row
        with self._raw_conns_lock:
            self._raw_conns.append(raw)
        return raw

    def acquire_reader(self) -> ContextManager[Any]:
        if self._read_pool is not None:
            return self._read_pool.acquire_reader()

        @contextmanager
        def _fallback() -> Generator[Any, None, None]:
            conn = self.get_connection()
            try:
                yield getattr(conn, "driver_connection", conn)
            finally:
                try:
                    conn.close()
                except Exception as exc:
                    logger.debug("[SessionDbWal] Reader close skipped: %s", exc)

        return _fallback()

    @contextmanager
    def _session_scope(self) -> Generator[Session, None, None]:
        with self._lock, self._factory() as sess:
            try:
                yield sess
                sess.commit()
            except Exception:
                sess.rollback()
                raise

    @staticmethod
    def _parse_session_meta(row: SessionWalEntry) -> Dict[str, Any]:
        raw = json.loads(row.payload_json or "{}") if row.payload_json else {}
        return dict(raw) if isinstance(raw, dict) else {}

    def touch_session(self, session_id: str) -> None:
        now = time.time()
        with self._session_scope() as sess:
            existing = sess.execute(
                select(SessionWalEntry).where(
                    SessionWalEntry.entry_kind == "session",
                    SessionWalEntry.session_id == session_id,
                )
            ).scalar_one_or_none()
            if existing is not None:
                existing.updated_at = now
                return
            meta = {
                "title": "Session",
                "parent_session_id": None,
                "root_session_id": session_id,
                "end_reason": None,
                "total_tokens": 0,
                "metadata_json": "{}",
            }
            sess.add(
                SessionWalEntry(
                    entry_kind="session",
                    session_id=session_id,
                    turn_ordinal=0,
                    sequence_order=0.0,
                    payload_json=json.dumps(meta),
                    created_at=now,
                    updated_at=now,
                )
            )

    def create_or_touch_session(
        self,
        session_id: str,
        title: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        parent_session_id: Optional[str] = None,
        root_session_id: Optional[str] = None,
        end_reason: Optional[str] = None,
    ) -> None:
        now = time.time()
        serialized_meta = json.dumps(metadata) if metadata is not None else None
        with self._session_scope() as sess:
            existing = sess.execute(
                select(SessionWalEntry).where(
                    SessionWalEntry.entry_kind == "session",
                    SessionWalEntry.session_id == session_id,
                )
            ).scalar_one_or_none()
            if existing is None:
                payload = {
                    "title": title or "Session",
                    "parent_session_id": parent_session_id,
                    "root_session_id": root_session_id or session_id,
                    "end_reason": end_reason,
                    "total_tokens": 0,
                    "metadata_json": serialized_meta if serialized_meta is not None else "{}",
                }
                sess.add(
                    SessionWalEntry(
                        entry_kind="session",
                        session_id=session_id,
                        turn_ordinal=0,
                        sequence_order=0.0,
                        payload_json=json.dumps(payload),
                        created_at=now,
                        updated_at=now,
                    )
                )
                return
            cur = self._parse_session_meta(existing)
            if title is not None:
                cur["title"] = title
            if parent_session_id is not None:
                cur["parent_session_id"] = parent_session_id
            if root_session_id is not None:
                cur["root_session_id"] = root_session_id
            if end_reason is not None:
                cur["end_reason"] = end_reason
            if serialized_meta is not None:
                cur["metadata_json"] = serialized_meta
            existing.payload_json = json.dumps(cur)
            existing.updated_at = now

    def append_message(
        self,
        session_id: str,
        role: str,
        content: str,
        turn_ordinal: int,
        carrier_marker: Optional[str] = None,
        active: int = 1,
        created_at: Optional[float] = None,
    ) -> int:
        self.touch_session(session_id)
        now = float(created_at) if created_at is not None else time.time()
        with self._session_scope() as sess:
            max_seq = sess.execute(
                select(func.coalesce(func.max(SessionWalEntry.sequence_order), 0.0)).where(
                    SessionWalEntry.entry_kind == "message",
                    SessionWalEntry.session_id == session_id,
                )
            ).scalar_one_or_none()
            next_seq = float(max_seq or 0.0) + 1.0
            row = SessionWalEntry(
                entry_kind="message",
                session_id=session_id,
                turn_ordinal=int(turn_ordinal),
                sequence_order=next_seq,
                role=role,
                content=content,
                carrier_marker=carrier_marker,
                active=int(active),
                is_error=0,
                has_side_effects=0,
                created_at=now,
                updated_at=now,
            )
            sess.add(row)
            sess.flush()
            return int(row.id)

    def insert_message_after(
        self,
        session_id: str,
        after_row_id: int,
        role: str,
        content: str,
        turn_ordinal: int,
        carrier_marker: Optional[str] = None,
        active: int = 1,
    ) -> int:
        """Insert a message immediately after `after_row_id` in canonical turn/sequence order."""
        self.touch_session(session_id)
        now = time.time()
        with self._session_scope() as sess:
            anchor = sess.get(SessionWalEntry, after_row_id)
            anchor_seq = float(anchor.sequence_order) if anchor is not None else float(after_row_id)
            following = sess.execute(
                select(SessionWalEntry.sequence_order)
                .where(
                    SessionWalEntry.entry_kind == "message",
                    SessionWalEntry.session_id == session_id,
                    SessionWalEntry.sequence_order > anchor_seq,
                )
                .order_by(SessionWalEntry.sequence_order.asc())
                .limit(1)
            ).scalar_one_or_none()
            new_seq = (anchor_seq + float(following)) / 2.0 if following is not None else (anchor_seq + 0.5)
            row = SessionWalEntry(
                entry_kind="message",
                session_id=session_id,
                turn_ordinal=int(turn_ordinal),
                sequence_order=new_seq,
                role=role,
                content=content,
                carrier_marker=carrier_marker,
                active=int(active),
                is_error=0,
                has_side_effects=0,
                created_at=now,
                updated_at=now,
            )
            sess.add(row)
            sess.flush()
            return int(row.id)

    def record_tool_execution(
        self,
        session_id: str,
        turn_ordinal: int,
        tool_name: str,
        arguments: Dict[str, Any] | str,
        output: str,
        is_error: bool = False,
        has_side_effects: bool = False,
        created_at: Optional[float] = None,
    ) -> int:
        now = float(created_at) if created_at is not None else time.time()
        args_str = arguments if isinstance(arguments, str) else json.dumps(arguments)
        with self._session_scope() as sess:
            row = SessionWalEntry(
                entry_kind="tool_record",
                session_id=session_id,
                turn_ordinal=int(turn_ordinal),
                sequence_order=0.0,
                tool_name=tool_name,
                payload_json=args_str,
                content=output,
                is_error=1 if is_error else 0,
                has_side_effects=1 if has_side_effects else 0,
                created_at=now,
                updated_at=now,
            )
            sess.add(row)
            sess.flush()
            return int(row.id)

    def get_messages(self, session_id: str, active_only: bool = True) -> List[Dict[str, Any]]:
        with self._session_scope() as sess:
            stmt = select(SessionWalEntry).where(
                SessionWalEntry.entry_kind == "message",
                SessionWalEntry.session_id == session_id,
            )
            if active_only:
                stmt = stmt.where(SessionWalEntry.active == 1)
            stmt = stmt.order_by(
                SessionWalEntry.turn_ordinal.asc(),
                SessionWalEntry.sequence_order.asc(),
                SessionWalEntry.id.asc(),
            )
            rows = sess.execute(stmt).scalars().all()
            return [
                {
                    "row_id": int(r.id),
                    "session_id": str(r.session_id),
                    "role": str(r.role or ""),
                    "content": str(r.content or ""),
                    "carrier_marker": r.carrier_marker,
                    "created_at": float(r.created_at),
                    "turn_ordinal": int(r.turn_ordinal),
                    "active": int(r.active),
                }
                for r in rows
            ]

    def deactivate_turns_above(self, session_id: str, turn_ordinal: int) -> int:
        now = time.time()
        with self._session_scope() as sess:
            res = sess.execute(
                update(SessionWalEntry)
                .where(
                    SessionWalEntry.entry_kind == "message",
                    SessionWalEntry.session_id == session_id,
                    SessionWalEntry.turn_ordinal > int(turn_ordinal),
                    SessionWalEntry.active == 1,
                )
                .values(active=0, updated_at=now)
            )
            affected = int(getattr(res, "rowcount", 0) or 0)
            sess.execute(
                update(SessionWalEntry)
                .where(SessionWalEntry.entry_kind == "session", SessionWalEntry.session_id == session_id)
                .values(updated_at=now)
            )
            logger.info(
                f"[SessionDbWal] Deactivated {affected} messages in session '{session_id}' above turn {turn_ordinal}."
            )
            return affected

    def get_tool_records(self, session_id: str, turn_ordinal: Optional[int] = None) -> List[Dict[str, Any]]:
        with self._session_scope() as sess:
            stmt = select(SessionWalEntry).where(
                SessionWalEntry.entry_kind == "tool_record",
                SessionWalEntry.session_id == session_id,
            )
            if turn_ordinal is not None:
                stmt = stmt.where(SessionWalEntry.turn_ordinal == int(turn_ordinal))
            stmt = stmt.order_by(SessionWalEntry.id.asc())
            rows = sess.execute(stmt).scalars().all()
            return [
                {
                    "id": int(r.id),
                    "session_id": str(r.session_id),
                    "turn_ordinal": int(r.turn_ordinal),
                    "tool_name": str(r.tool_name or ""),
                    "arguments_json": r.payload_json,
                    "output_text": r.content,
                    "is_error": int(r.is_error),
                    "has_side_effects": int(r.has_side_effects),
                    "created_at": float(r.created_at),
                }
                for r in rows
            ]

    def get_session(self, session_id: str) -> Optional[Dict[str, Any]]:
        with self._session_scope() as sess:
            row = sess.execute(
                select(SessionWalEntry).where(
                    SessionWalEntry.entry_kind == "session",
                    SessionWalEntry.session_id == session_id,
                )
            ).scalar_one_or_none()
            if row is None:
                return None
            meta = self._parse_session_meta(row)
            return {
                "session_id": str(row.session_id),
                "title": meta.get("title", "Session"),
                "created_at": float(row.created_at),
                "updated_at": float(row.updated_at or row.created_at),
                "parent_session_id": meta.get("parent_session_id"),
                "root_session_id": meta.get("root_session_id", row.session_id),
                "end_reason": meta.get("end_reason"),
                "total_tokens": int(meta.get("total_tokens", 0)),
                "metadata_json": meta.get("metadata_json", "{}"),
            }

    def list_recent_session_ids(self, limit: int = 50) -> List[str]:
        with self._session_scope() as sess:
            rows = (
                sess.execute(
                    select(SessionWalEntry.session_id)
                    .where(SessionWalEntry.entry_kind == "session")
                    .order_by(SessionWalEntry.updated_at.desc())
                    .limit(limit)
                )
                .scalars()
                .all()
            )
            return [str(s) for s in rows]

    def find_fence_messages(self, session_id: Optional[str] = None) -> List[Tuple[int, str, str]]:
        with self._session_scope() as sess:
            stmt = select(SessionWalEntry.id, SessionWalEntry.session_id, SessionWalEntry.content).where(
                SessionWalEntry.entry_kind == "message",
                SessionWalEntry.content.like("%```%"),
            )
            if session_id:
                stmt = stmt.where(SessionWalEntry.session_id == session_id)
            rows = sess.execute(stmt).all()
            return [(int(r[0]), str(r[1]), str(r[2] or "")) for r in rows]

    def update_message_content(self, row_id: int, content: str) -> None:
        now = time.time()
        with self._session_scope() as sess:
            sess.execute(
                update(SessionWalEntry)
                .where(SessionWalEntry.id == int(row_id), SessionWalEntry.entry_kind == "message")
                .values(content=content, updated_at=now)
            )

    def has_financial_side_effects(self, session_id: str, min_turn_ordinal: int) -> bool:
        with self._session_scope() as sess:
            cnt = sess.execute(
                select(func.count(SessionWalEntry.id)).where(
                    SessionWalEntry.entry_kind == "tool_record",
                    SessionWalEntry.session_id == session_id,
                    SessionWalEntry.turn_ordinal >= int(min_turn_ordinal),
                    SessionWalEntry.has_side_effects == 1,
                )
            ).scalar_one_or_none()
            return int(cnt or 0) > 0

    def mark_messages_carrier(self, session_id: str, min_turn_ordinal: int, carrier_marker: str) -> int:
        now = time.time()
        with self._session_scope() as sess:
            res = sess.execute(
                update(SessionWalEntry)
                .where(
                    SessionWalEntry.entry_kind == "message",
                    SessionWalEntry.session_id == session_id,
                    SessionWalEntry.turn_ordinal >= int(min_turn_ordinal),
                )
                .values(carrier_marker=carrier_marker, updated_at=now)
            )
            return int(getattr(res, "rowcount", 0) or 0)

    def delete_messages_from_row(self, session_id: str, min_row_id: int) -> int:
        with self._session_scope() as sess:
            res = sess.execute(
                delete(SessionWalEntry).where(
                    SessionWalEntry.entry_kind == "message",
                    SessionWalEntry.session_id == session_id,
                    SessionWalEntry.id >= int(min_row_id),
                )
            )
            return int(getattr(res, "rowcount", 0) or 0)

    def insert_system_message(
        self,
        session_id: str,
        content: str,
        turn_ordinal: int,
        created_at: Optional[float] = None,
    ) -> int:
        return self.append_message(
            session_id=session_id,
            role="system",
            content=content,
            turn_ordinal=turn_ordinal,
            created_at=created_at,
        )

    def update_session_metadata(
        self,
        session_id: str,
        *,
        metadata_json: Optional[str] = None,
        end_reason: Optional[str] = None,
    ) -> None:
        now = time.time()
        with self._session_scope() as sess:
            row = sess.execute(
                select(SessionWalEntry).where(
                    SessionWalEntry.entry_kind == "session",
                    SessionWalEntry.session_id == session_id,
                )
            ).scalar_one_or_none()
            if row is None:
                return
            cur = self._parse_session_meta(row)
            if metadata_json is not None:
                cur["metadata_json"] = metadata_json
            if end_reason is not None:
                cur["end_reason"] = end_reason
            row.payload_json = json.dumps(cur)
            row.updated_at = now

    def wal_checkpoint(self, mode: str = "PASSIVE") -> Tuple[int, int, int]:
        valid_modes = {"PASSIVE", "FULL", "RESTART", "TRUNCATE"}
        target_mode = mode.upper()
        if target_mode not in valid_modes:
            raise ValueError(f"Invalid WAL checkpoint mode: {mode}")
        if self._engine.dialect.name != "sqlite":
            return (0, 0, 0)
        with FileLockGuard(self.lock_path), self._engine.begin() as conn:
            res = conn.exec_driver_sql(f"PRAGMA wal_checkpoint({target_mode});").fetchone()
            return (int(res[0]), int(res[1]), int(res[2])) if res else (0, 0, 0)

    def vacuum_into(self, destination: Path) -> None:
        import os
        import uuid

        if self._engine.dialect.name != "sqlite":
            raise RuntimeError("vacuum_into is supported only on SQLite backends.")
        dest = Path(destination).resolve()
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp_dest = dest.parent / f".vacuum_{uuid.uuid4().hex}_{dest.name}"
        with FileLockGuard(self.lock_path):
            try:
                tmp_str = str(tmp_dest).replace("'", "''")
                with self._engine.connect() as conn:
                    conn.exec_driver_sql(f"VACUUM INTO '{tmp_str}';")
                os.replace(tmp_dest, dest)
            finally:
                if tmp_dest.exists():
                    try:
                        tmp_dest.unlink()
                    except OSError as exc:
                        logger.debug("[SessionDbWal] Temp export file unlink failed: %s", exc)

    def close(self) -> None:
        if self._read_pool is not None:
            self._read_pool.close()
            self._read_pool = None
        with self._raw_conns_lock:
            for c in list(self._raw_conns):
                try:
                    c.close()
                except Exception as exc:
                    logger.debug("[SessionDbWal] Raw conn close skipped: %s", exc)
            self._raw_conns.clear()
        if self._explicit_db_path is not None:
            try:
                self._engine.dispose()
            except Exception as exc:
                logger.debug("[SessionDbWal] Engine dispose skipped: %s", exc)


_GLOBAL_SESSION_DB_WAL: Optional[SessionDbWal] = None
_GLOBAL_SESSION_DB_WAL_LOCK = threading.RLock()


def get_session_db_wal(db_path: Optional[Path] = None) -> SessionDbWal:
    global _GLOBAL_SESSION_DB_WAL
    with _GLOBAL_SESSION_DB_WAL_LOCK:
        if _GLOBAL_SESSION_DB_WAL is None:
            _GLOBAL_SESSION_DB_WAL = SessionDbWal(db_path=db_path)
    return _GLOBAL_SESSION_DB_WAL


def close_session_db_wal() -> None:
    global _GLOBAL_SESSION_DB_WAL
    with _GLOBAL_SESSION_DB_WAL_LOCK:
        if _GLOBAL_SESSION_DB_WAL is not None:
            _GLOBAL_SESSION_DB_WAL.close()
            _GLOBAL_SESSION_DB_WAL = None


__all__ = [
    "DEFAULT_SESSION_DB_PATH",
    "SessionDbReadPool",
    "SessionDbWal",
    "check_fd_headroom",
    "close_session_db_wal",
    "get_session_db_wal",
]
