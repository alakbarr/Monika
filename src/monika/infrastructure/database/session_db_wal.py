# ==============================================================================
# File: database/session_db_wal.py
# ==============================================================================

"""
High-Performance SQLite WAL Session Database with Bounded Read Pool & Lock Guards.
Institutional-grade state and turn persistence architecture.

Provides low-latency, zero-contention session storage for chat interactions,
turns, and tool call logs with WAL (Write-Ahead Logging) mode, bounded connection
read pooling, file descriptor headroom protection, and cross-platform file locking.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import queue
import sqlite3
import sys
import threading
import time
from pathlib import Path
from typing import Any, ContextManager, Dict, Generator, List, Optional, Tuple

logger = logging.getLogger("TradingAgent.Database.SessionDbWal")

from monika.core.paths import get_data_dir, get_session_db_path
from monika.core.primitives.file_lock import FileLockGuard
from monika.infrastructure.database.sqlite_wal import apply_sqlite_pragmas_sync, migrate_legacy_sqlite_file

DEFAULT_SESSION_DB_PATH = get_session_db_path()

# Pool limits
_READ_POOL_MAX_PER_INSTANCE = 8
_READ_POOL_PROCESS_MAX = 24
_FD_RESERVE_HEADROOM = 64

# Global process-wide connection counter
_PROCESS_ACTIVE_READERS_LOCK = threading.Lock()
_PROCESS_ACTIVE_READERS = 0


def check_fd_headroom(reserve: int = _FD_RESERVE_HEADROOM) -> bool:
    """
    Check if the host operating system has enough file descriptor headroom.
    Returns True if headroom is sufficient or cannot be determined.
    """
    if sys.platform != "win32":
        try:
            import resource

            soft_limit, _ = resource.getrlimit(resource.RLIMIT_NOFILE)
            if soft_limit != resource.RLIM_INFINITY:
                # Approximate open FDs by listing /proc/self/fd if available
                fd_dir = Path("/proc/self/fd")
                if fd_dir.exists():
                    open_count = len(list(fd_dir.iterdir()))
                    return (soft_limit - open_count) > reserve
        except Exception:
            return True
    return True


# FileLockGuard moved to monika.core.primitives.file_lock (re-exported here for callers).


class SessionDbReadPool:
    """
    Bounded thread-safe read pool for SQLite WAL database.
    Prevents thread exhaustion and file descriptor leaks under high read concurrency.
    """

    def __init__(self, db_path: Path, max_connections: int = _READ_POOL_MAX_PER_INSTANCE):
        self.db_path = db_path
        self.max_connections = max_connections
        self._pool: queue.Queue[sqlite3.Connection] = queue.Queue(maxsize=max_connections)
        self._allocated = 0
        self._lock = threading.RLock()
        self._closed = False
        self._all_conns: set[sqlite3.Connection] = set()

    def _create_connection(self) -> sqlite3.Connection:
        global _PROCESS_ACTIVE_READERS
        with _PROCESS_ACTIVE_READERS_LOCK:
            if _PROCESS_ACTIVE_READERS >= _READ_POOL_PROCESS_MAX:
                raise RuntimeError(
                    f"[SessionDbReadPool] Process-wide reader ceiling ({_READ_POOL_PROCESS_MAX}) reached."
                )
            if not check_fd_headroom():
                logger.warning("[SessionDbReadPool] FD headroom critical; reader connection might fail.")
            _PROCESS_ACTIVE_READERS += 1

        try:
            conn = sqlite3.connect(
                str(self.db_path),
                timeout=30.0,
                check_same_thread=False,
            )
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only = ON;")
            conn.execute("PRAGMA busy_timeout = 30000;")
            conn.execute("PRAGMA synchronous = NORMAL;")
            with self._lock:
                self._all_conns.add(conn)
            return conn
        except Exception:
            with _PROCESS_ACTIVE_READERS_LOCK:
                _PROCESS_ACTIVE_READERS = max(0, _PROCESS_ACTIVE_READERS - 1)
            raise

    @contextlib.contextmanager
    def acquire_reader(self, timeout: float = 5.0) -> Generator[sqlite3.Connection, None, None]:
        """Acquire a read-only connection from the bounded pool."""
        if self._closed:
            raise RuntimeError("SessionDbReadPool is closed.")

        conn: Optional[sqlite3.Connection] = None
        try:
            conn = self._pool.get_nowait()
        except queue.Empty:
            can_allocate = False
            with self._lock:
                if self._allocated < self.max_connections:
                    can_allocate = True
            if can_allocate:
                try:
                    conn = self._create_connection()
                    with self._lock:
                        self._allocated += 1
                except RuntimeError as limit_err:
                    logger.debug(f"[SessionDbReadPool] {limit_err}; waiting for pooled reader release.")

        if conn is None:
            try:
                conn = self._pool.get(timeout=timeout)
            except queue.Empty as exc:
                raise TimeoutError(f"Timed out waiting for reader connection after {timeout}s") from exc

        try:
            yield conn
        finally:
            if not self._closed:
                try:
                    self._pool.put_nowait(conn)
                except queue.Full:
                    self._close_conn(conn)
            else:
                self._close_conn(conn)

    def _close_conn(self, conn: sqlite3.Connection) -> None:
        global _PROCESS_ACTIVE_READERS
        with self._lock:
            already_tracked = conn in self._all_conns
            if not already_tracked:
                return
            self._all_conns.discard(conn)
            self._allocated = max(0, self._allocated - 1)
        try:
            conn.close()
        except Exception as exc:
            logger.debug("[SessionDbReadPool] Reader connection close skipped: %s", exc)
        with _PROCESS_ACTIVE_READERS_LOCK:
            _PROCESS_ACTIVE_READERS = max(0, _PROCESS_ACTIVE_READERS - 1)

    def close(self) -> None:
        """Close all connections in the read pool."""
        self._closed = True
        with self._lock:
            while True:
                try:
                    conn = self._pool.get_nowait()
                    self._close_conn(conn)
                except queue.Empty:
                    break
            for conn in list(self._all_conns):
                self._close_conn(conn)
            self._all_conns.clear()
            self._allocated = 0


class SessionDbWal:
    """Thread-safe SQLite database manager running in WAL mode with read pooling."""

    def __init__(self, db_path: Optional[Path] = None, enable_read_pool: bool = True):
        if db_path is not None:
            self.db_path = Path(db_path)
        else:
            canonical = get_session_db_path()
            self.db_path = migrate_legacy_sqlite_file(canonical, [get_data_dir() / "session_db.sqlite"])
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.lock_path = self.db_path.with_suffix(".lock")
        self._local = threading.local()
        self._all_conns: set[sqlite3.Connection] = set()
        self._conns_lock = threading.RLock()
        self._enable_read_pool = enable_read_pool
        self._read_pool: Optional[SessionDbReadPool] = None
        if self._enable_read_pool:
            self._read_pool = SessionDbReadPool(self.db_path)
        self._init_db()

    def get_connection(self) -> sqlite3.Connection:
        """Get thread-local SQLite read-write connection with optimized WAL pragmas."""
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            try:
                _ = conn.total_changes
            except sqlite3.ProgrammingError:
                conn = None
                self._local.conn = None

        if conn is None:
            conn = sqlite3.connect(
                str(self.db_path),
                timeout=30.0,
                check_same_thread=False,
            )
            conn.row_factory = sqlite3.Row
            # Configure high-performance WAL pragmas via canonical helper
            apply_sqlite_pragmas_sync(conn, busy_timeout_ms=30000)
            conn.execute("PRAGMA cache_size = -4000;")  # 4MB page cache
            if sys.platform == "darwin":
                try:
                    conn.execute("PRAGMA fullfsync = ON;")
                except sqlite3.OperationalError as exc:
                    logger.debug("[SessionDbWal] PRAGMA fullfsync unsupported on darwin: %s", exc)
            try:
                conn.execute("PRAGMA mmap_size = 0;")  # Disable 256MB mmap bloat
            except sqlite3.OperationalError as exc:
                logger.debug("[SessionDbWal] PRAGMA mmap_size=0 skipped: %s", exc)
            self._local.conn = conn
            with self._conns_lock:
                self._all_conns.add(conn)
        return conn

    def acquire_reader(self) -> ContextManager[sqlite3.Connection]:
        """Context manager for obtaining a read-only pooled connection."""
        if self._read_pool is not None:
            return self._read_pool.acquire_reader()
        else:

            @contextlib.contextmanager
            def _fallback():
                yield self.get_connection()

            return _fallback()

    def _init_db(self) -> None:
        """Initialize schema tables and lineage metadata."""
        conn = self.get_connection()
        with conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS sessions (
                    session_id TEXT PRIMARY KEY,
                    title TEXT,
                    created_at REAL,
                    updated_at REAL,
                    parent_session_id TEXT,
                    root_session_id TEXT,
                    end_reason TEXT,
                    total_tokens INTEGER DEFAULT 0,
                    metadata_json TEXT
                );

                CREATE TABLE IF NOT EXISTS session_messages (
                    row_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    carrier_marker TEXT,
                    created_at REAL NOT NULL,
                    turn_ordinal INTEGER NOT NULL,
                    active INTEGER DEFAULT 1,
                    FOREIGN KEY (session_id) REFERENCES sessions(session_id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_session_msg_lookup
                ON session_messages(session_id, turn_ordinal);

                CREATE TABLE IF NOT EXISTS tool_records (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    turn_ordinal INTEGER NOT NULL,
                    tool_name TEXT NOT NULL,
                    arguments_json TEXT,
                    output_text TEXT,
                    is_error INTEGER DEFAULT 0,
                    has_side_effects INTEGER DEFAULT 0,
                    created_at REAL NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_tool_lookup
                ON tool_records(session_id, turn_ordinal);
            """)

            # Schema evolution: ensure active column exists in legacy databases
            try:
                conn.execute("ALTER TABLE session_messages ADD COLUMN active INTEGER DEFAULT 1;")
            except sqlite3.OperationalError as exc:
                logger.debug("[SessionDbWal] Legacy active column check: %s", exc)

    def touch_session(self, session_id: str) -> None:
        """Update session updated_at timestamp without altering existing title or metadata_json."""
        conn = self.get_connection()
        now = time.time()
        with conn:
            conn.execute(
                """
                INSERT INTO sessions (session_id, title, created_at, updated_at, root_session_id, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    updated_at = excluded.updated_at;
                """,
                (session_id, "Session", now, now, session_id, "{}"),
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
        conn = self.get_connection()
        now = time.time()
        serialized_meta = json.dumps(metadata) if metadata is not None else None
        with conn:
            conn.execute(
                """
                INSERT INTO sessions (
                    session_id, title, created_at, updated_at,
                    parent_session_id, root_session_id, end_reason, metadata_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    updated_at = excluded.updated_at,
                    title = CASE WHEN ? IS NOT NULL THEN excluded.title ELSE sessions.title END,
                    parent_session_id = COALESCE(excluded.parent_session_id, sessions.parent_session_id),
                    root_session_id = COALESCE(excluded.root_session_id, sessions.root_session_id),
                    end_reason = COALESCE(excluded.end_reason, sessions.end_reason),
                    metadata_json = CASE WHEN ? IS NOT NULL THEN excluded.metadata_json ELSE sessions.metadata_json END;
            """,
                (
                    session_id,
                    title or "Session",
                    now,
                    now,
                    parent_session_id,
                    root_session_id or session_id,
                    end_reason,
                    serialized_meta if serialized_meta is not None else "{}",
                    title,
                    serialized_meta,
                ),
            )

    def append_message(
        self,
        session_id: str,
        role: str,
        content: str,
        turn_ordinal: int,
        carrier_marker: Optional[str] = None,
        active: int = 1,
    ) -> int:
        self.touch_session(session_id)
        conn = self.get_connection()
        now = time.time()
        with conn:
            cursor = conn.execute(
                """
                INSERT INTO session_messages (session_id, role, content, carrier_marker, created_at, turn_ordinal, active)
                VALUES (?, ?, ?, ?, ?, ?, ?);
            """,
                (session_id, role, content, carrier_marker, now, turn_ordinal, active),
            )
            return cursor.lastrowid or 0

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
        """Insert a message immediately after `after_row_id` in canonical (turn_ordinal, row_id) order."""
        self.touch_session(session_id)
        conn = self.get_connection()
        now = time.time()
        with conn:
            rows = conn.execute(
                "SELECT row_id FROM session_messages WHERE row_id > ? ORDER BY row_id DESC;",
                (after_row_id,),
            ).fetchall()
            for row in rows:
                old_id = int(row[0])
                conn.execute(
                    "UPDATE session_messages SET row_id = ? WHERE row_id = ?;",
                    (old_id + 1, old_id),
                )
            target_row_id = after_row_id + 1
            conn.execute(
                """
                INSERT INTO session_messages (
                    row_id, session_id, role, content, carrier_marker, created_at, turn_ordinal, active
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?);
            """,
                (target_row_id, session_id, role, content, carrier_marker, now, turn_ordinal, active),
            )
            return target_row_id

    def record_tool_execution(
        self,
        session_id: str,
        turn_ordinal: int,
        tool_name: str,
        arguments: Dict[str, Any],
        output: str,
        is_error: bool = False,
        has_side_effects: bool = False,
    ) -> int:
        conn = self.get_connection()
        now = time.time()
        with conn:
            cursor = conn.execute(
                """
                INSERT INTO tool_records (session_id, turn_ordinal, tool_name, arguments_json, output_text, is_error, has_side_effects, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?);
            """,
                (
                    session_id,
                    turn_ordinal,
                    tool_name,
                    json.dumps(arguments),
                    output,
                    1 if is_error else 0,
                    1 if has_side_effects else 0,
                    now,
                ),
            )
            return cursor.lastrowid or 0

    def get_messages(self, session_id: str, active_only: bool = True) -> List[Dict[str, Any]]:
        """Fetch messages for session, optionally filtering for active turns only."""
        where_clause = (
            "WHERE session_id = ? AND (active IS NULL OR active = 1)" if active_only else "WHERE session_id = ?"
        )
        sql = f"""
            SELECT row_id, session_id, role, content, carrier_marker, created_at, turn_ordinal, active
            FROM session_messages
            {where_clause}
            ORDER BY turn_ordinal ASC, row_id ASC;
        """
        if self._read_pool:
            with self._read_pool.acquire_reader() as conn:
                cursor = conn.execute(sql, (session_id,))
                return [dict(row) for row in cursor.fetchall()]
        else:
            conn = self.get_connection()
            cursor = conn.execute(sql, (session_id,))
            return [dict(row) for row in cursor.fetchall()]

    def deactivate_turns_above(self, session_id: str, turn_ordinal: int) -> int:
        """Soft-deactivates all messages in turns above turn_ordinal (active=0)."""
        conn = self.get_connection()
        now = time.time()
        with conn:
            cursor = conn.execute(
                """
                UPDATE session_messages
                SET active = 0
                WHERE session_id = ? AND turn_ordinal > ? AND (active IS NULL OR active = 1);
            """,
                (session_id, turn_ordinal),
            )
            affected = cursor.rowcount
            conn.execute("UPDATE sessions SET updated_at = ? WHERE session_id = ?;", (now, session_id))
            logger.info(
                f"[SessionDbWal] Deactivated {affected} messages in session '{session_id}' above turn {turn_ordinal}."
            )
            return affected

    def get_tool_records(self, session_id: str, turn_ordinal: Optional[int] = None) -> List[Dict[str, Any]]:
        """Fetch tool execution records for session."""
        sql = """
            SELECT id, session_id, turn_ordinal, tool_name, arguments_json, output_text, is_error, has_side_effects, created_at
            FROM tool_records
            WHERE session_id = ?
        """
        params: List[Any] = [session_id]
        if turn_ordinal is not None:
            sql += " AND turn_ordinal = ?"
            params.append(turn_ordinal)
        sql += " ORDER BY id ASC;"

        if self._read_pool:
            with self._read_pool.acquire_reader() as conn:
                cursor = conn.execute(sql, params)
                return [dict(row) for row in cursor.fetchall()]
        else:
            conn = self.get_connection()
            cursor = conn.execute(sql, params)
            return [dict(row) for row in cursor.fetchall()]

    def get_session(self, session_id: str) -> Optional[Dict[str, Any]]:
        """Fetch session metadata."""
        sql = "SELECT * FROM sessions WHERE session_id = ?;"
        if self._read_pool:
            with self._read_pool.acquire_reader() as conn:
                cursor = conn.execute(sql, (session_id,))
                row = cursor.fetchone()
                return dict(row) if row else None
        else:
            conn = self.get_connection()
            cursor = conn.execute(sql, (session_id,))
            row = cursor.fetchone()
            return dict(row) if row else None

    def wal_checkpoint(self, mode: str = "PASSIVE") -> Tuple[int, int, int]:
        """
        Execute WAL checkpoint (PASSIVE, FULL, RESTART, TRUNCATE) with file lock protection.
        Returns (busy, log, checkpointed) page counts.
        """
        valid_modes = {"PASSIVE", "FULL", "RESTART", "TRUNCATE"}
        target_mode = mode.upper()
        if target_mode not in valid_modes:
            raise ValueError(f"Invalid WAL checkpoint mode: {mode}")

        with FileLockGuard(self.lock_path):
            conn = self.get_connection()
            cursor = conn.execute(f"PRAGMA wal_checkpoint({target_mode});")
            res = cursor.fetchone()
            return (int(res[0]), int(res[1]), int(res[2])) if res else (0, 0, 0)

    def vacuum_into(self, destination: Path) -> None:
        """Atomic hot backup to a standalone SQLite database file via staging file and os.replace."""
        import uuid

        dest = Path(destination).resolve()
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp_dest = dest.parent / f".vacuum_{uuid.uuid4().hex}_{dest.name}"
        with FileLockGuard(self.lock_path):
            try:
                conn = self.get_connection()
                tmp_str = str(tmp_dest).replace("'", "''")
                conn.execute(f"VACUUM INTO '{tmp_str}';")
                os.replace(tmp_dest, dest)
            finally:
                if tmp_dest.exists():
                    try:
                        tmp_dest.unlink()
                    except OSError as exc:
                        logger.debug("[SessionDbWal] Temp export file unlink failed: %s", exc)

    def close(self) -> None:
        """Close connection and connection pool."""
        if self._read_pool is not None:
            self._read_pool.close()
            self._read_pool = None

        with self._conns_lock:
            for conn in list(self._all_conns):
                try:
                    conn.close()
                except Exception as exc:
                    logger.debug("[SessionDbWal] Shutdown connection close skipped: %s", exc)
            self._all_conns.clear()

        if hasattr(self._local, "conn"):
            self._local.conn = None


_GLOBAL_SESSION_DB_WAL: Optional[SessionDbWal] = None
_GLOBAL_SESSION_DB_WAL_LOCK = threading.RLock()


def get_session_db_wal(db_path: Optional[Path] = None) -> SessionDbWal:
    """Retrieve or initialize the global shared SessionDbWal instance."""
    global _GLOBAL_SESSION_DB_WAL
    with _GLOBAL_SESSION_DB_WAL_LOCK:
        if _GLOBAL_SESSION_DB_WAL is None:
            _GLOBAL_SESSION_DB_WAL = SessionDbWal(db_path=db_path)
    return _GLOBAL_SESSION_DB_WAL


def close_session_db_wal() -> None:
    """Close and reset the global shared SessionDbWal instance."""
    global _GLOBAL_SESSION_DB_WAL
    with _GLOBAL_SESSION_DB_WAL_LOCK:
        if _GLOBAL_SESSION_DB_WAL is not None:
            _GLOBAL_SESSION_DB_WAL.close()
            _GLOBAL_SESSION_DB_WAL = None
