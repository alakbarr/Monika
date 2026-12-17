import asyncio
import logging
import os
from pathlib import Path
import sqlite3
import threading
from typing import Any, Dict, Optional, Sequence
from weakref import WeakKeyDictionary

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import ChannelVersions, Checkpoint, CheckpointMetadata
from langgraph.checkpoint.memory import InMemorySaver

from monika.core.paths import get_base_dir, get_checkpoints_db_path, get_data_dir
from monika.infrastructure.database.sqlite_wal import (
    apply_sqlite_pragmas_async,
    apply_sqlite_pragmas_sync,
    migrate_legacy_sqlite_file,
)

try:
    import aiosqlite
except ImportError:
    aiosqlite = None

logger = logging.getLogger("TradingAgent.SqliteCheckpointer")


class SqliteCheckpointSaver(InMemorySaver):
    """Local SQLite checkpointer providing crash-safe state persistence across restarts.

    Serves as an autonomous tier between PostgreSQL and volatile MemorySaver (M-5).
    """

    def __init__(self, db_path: Optional[str] = None, load_limit: int = 2):
        super().__init__()
        self._put_counter: int = 0
        self.load_limit: int = max(1, int(load_limit))
        self._state_lock = threading.RLock()
        self._async_locks: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = WeakKeyDictionary()
        if db_path is None:
            canonical = get_checkpoints_db_path()
            migrated = migrate_legacy_sqlite_file(
                canonical,
                [
                    get_data_dir() / "checkpoints.sqlite",
                    get_base_dir() / ".agent_state" / "checkpoints.sqlite",
                ],
            )
            self.db_path = str(migrated)
        else:
            self.db_path = db_path
        self._init_db()

    def _get_connection(self) -> sqlite3.Connection:
        """Create a hardened SQLite connection with canonical WAL and FK pragmas."""
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        apply_sqlite_pragmas_sync(conn, busy_timeout_ms=30000)
        return conn

    def _init_db(self) -> None:
        os.makedirs(os.path.dirname(os.path.abspath(self.db_path)), exist_ok=True)
        conn = self._get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("PRAGMA quick_check")
            integrity = cursor.fetchone()
            if integrity and integrity[0] != "ok":
                logger.error(
                    f"[SqliteCheckpointer] DB integrity failure: {integrity[0]}. Running self-healing REINDEX."
                )
                conn.execute("REINDEX")

            conn.execute("""
                CREATE TABLE IF NOT EXISTS checkpoints (
                    thread_id TEXT,
                    checkpoint_ns TEXT,
                    checkpoint_id TEXT,
                    parent_checkpoint_id TEXT,
                    checkpoint_type TEXT,
                    checkpoint_blob BLOB,
                    metadata_type TEXT,
                    metadata_blob BLOB,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id)
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS writes (
                    thread_id TEXT,
                    checkpoint_ns TEXT,
                    checkpoint_id TEXT,
                    task_id TEXT,
                    idx INTEGER,
                    channel TEXT,
                    value_type TEXT,
                    value_blob BLOB,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id, task_id, idx)
                )
            """)
            try:
                conn.execute("ALTER TABLE checkpoints ADD COLUMN created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP")
            except Exception as exc:
                logger.debug("[SqliteCheckpointer] checkpoints.created_at column migration note: %s", exc)
            try:
                conn.execute("ALTER TABLE writes ADD COLUMN created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP")
            except Exception as exc:
                logger.debug("[SqliteCheckpointer] writes.created_at column migration note: %s", exc)
            conn.commit()
        finally:
            conn.close()
        self._load_from_sqlite()

    def prune_disk_checkpoints(self, max_threads: int = 50, retention_days: Optional[int] = 3) -> int:
        """Prune checkpoints and writes older than retention_days or exceeding max_threads from SQLite database."""
        deleted_count = 0
        conn = self._get_connection()
        try:
            cursor = conn.cursor()
            if retention_days is not None and retention_days > 0:
                cursor.execute(
                    "DELETE FROM checkpoints WHERE created_at < datetime('now', '-' || ? || ' days')",
                    (retention_days,),
                )
                deleted_count += cursor.rowcount

            if max_threads is not None and max_threads > 0:
                cursor.execute(
                    """
                    DELETE FROM checkpoints WHERE thread_id NOT IN (
                        SELECT thread_id FROM checkpoints
                        GROUP BY thread_id
                        ORDER BY MAX(rowid) DESC
                        LIMIT ?
                    )
                    """,
                    (max_threads,),
                )
                deleted_count += cursor.rowcount

            cursor.execute(
                """
                DELETE FROM writes WHERE thread_id NOT IN (
                    SELECT DISTINCT thread_id FROM checkpoints
                )
                """
            )
            deleted_count += cursor.rowcount
            conn.commit()

            try:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except Exception as exc:
                logger.debug("[SqliteCheckpointer] Pre-prune WAL checkpoint note: %s", exc)

            if deleted_count > 0:
                logger.info(f"[SqliteCheckpointer] Pruned {deleted_count} stale checkpoint/write entries from disk.")
        except Exception as e:
            logger.warning(f"[SqliteCheckpointer] Failed to prune disk checkpoints: {e}")
        finally:
            conn.close()
        return deleted_count

    def _get_async_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        with self._state_lock:
            lock = self._async_locks.get(loop)
            if lock is None:
                lock = asyncio.Lock()
                self._async_locks[loop] = lock
            return lock

    async def aprune_disk_checkpoints(self, max_threads: int = 50, retention_days: Optional[int] = 3) -> int:
        """Asynchronously prune checkpoints and writes from SQLite disk database."""
        async with self._get_async_lock():
            return await asyncio.to_thread(self.prune_disk_checkpoints, max_threads, retention_days)

    def _prune_memory_cache(self, max_threads: int = 3) -> None:
        """Limit in-memory cache to the most recent active threads to prevent memory leak."""
        with self._state_lock:
            if len(self.storage) > max_threads:
                excess = len(self.storage) - max_threads
                threads_to_evict = list(self.storage.keys())[:excess]
                for t_id in threads_to_evict:
                    self.storage.pop(t_id, None)
                    write_keys = [k for k in self.writes if k[0] == t_id]
                    for wk in write_keys:
                        self.writes.pop(wk, None)
                    blobs_dict = getattr(self, "blobs", None)
                    if isinstance(blobs_dict, dict):
                        blob_keys = [bk for bk in blobs_dict if isinstance(bk, tuple) and len(bk) > 0 and bk[0] == t_id]
                        for bk in blob_keys:
                            blobs_dict.pop(bk, None)

            blobs_dict = getattr(self, "blobs", None)
            if isinstance(blobs_dict, dict):
                active_threads = set(self.storage.keys())
                orphan_keys = [
                    bk for bk in blobs_dict if isinstance(bk, tuple) and len(bk) > 0 and bk[0] not in active_threads
                ]
                for ok in orphan_keys:
                    blobs_dict.pop(ok, None)
                if len(blobs_dict) > max_threads * 20:
                    excess_blobs = len(blobs_dict) - (max_threads * 20)
                    for bk in list(blobs_dict.keys())[:excess_blobs]:
                        blobs_dict.pop(bk, None)

    def _load_from_sqlite(self) -> None:
        """Restore most recent threads up to ``self.load_limit`` into memory state."""
        try:
            limit = max(1, int(self.load_limit))
            conn = self._get_connection()
            try:
                cursor = conn.cursor()
                cursor.execute(
                    """
                    SELECT thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id,
                           checkpoint_type, checkpoint_blob, metadata_type, metadata_blob
                    FROM checkpoints
                    WHERE thread_id IN (
                        SELECT thread_id FROM checkpoints
                        GROUP BY thread_id
                        ORDER BY MAX(rowid) DESC
                        LIMIT ?
                    )
                    """,
                    (limit,),
                )
                rows = cursor.fetchall()
                cursor.execute(
                    """
                    SELECT thread_id, checkpoint_ns, checkpoint_id, task_id, idx, channel, value_type, value_blob
                    FROM writes
                    WHERE thread_id IN (
                        SELECT thread_id FROM checkpoints
                        GROUP BY thread_id
                        ORDER BY MAX(rowid) DESC
                        LIMIT ?
                    )
                    """,
                    (limit,),
                )
                write_rows = cursor.fetchall()
            finally:
                conn.close()

            with self._state_lock:
                for t_id, ns, c_id, p_id, c_type, c_blob, m_type, m_blob in rows:
                    if t_id not in self.storage:
                        self.storage[t_id] = {}
                    if ns not in self.storage[t_id]:
                        self.storage[t_id][ns] = {}

                    self.storage[t_id][ns][c_id] = (
                        (str(c_type), bytes(c_blob)),
                        (str(m_type), bytes(m_blob)),
                        str(p_id) if p_id is not None else None,
                    )
                for t_id, ns, c_id, task_id, idx, channel, v_type, v_blob in write_rows:
                    outer_key = (t_id, ns, c_id)
                    inner_key = (task_id, idx)
                    self.writes[outer_key][inner_key] = (
                        task_id,
                        channel,
                        (str(v_type), bytes(v_blob)),
                        "",
                    )
                logger.debug(
                    f"[SqliteCheckpointer] Loaded {len(rows)} checkpoints and {len(write_rows)} writes from {self.db_path}"
                )
        except Exception as e:
            logger.warning(f"[SqliteCheckpointer] Failed loading checkpoints from SQLite: {e}")

    def _serialize_checkpoint(self, checkpoint: Checkpoint, metadata: CheckpointMetadata) -> tuple[str, Any, str, Any]:
        serde: Any = getattr(self, "serde", None)
        if hasattr(serde, "dumps_typed"):
            type_chk, c_blob = serde.dumps_typed(checkpoint)
            type_meta, m_blob = serde.dumps_typed(metadata)
        elif hasattr(serde, "dumps"):
            type_chk, c_blob = ("json", serde.dumps(checkpoint))
            type_meta, m_blob = ("json", serde.dumps(metadata))
        else:
            type_chk, c_blob = ("json", b"")
            type_meta, m_blob = ("json", b"")
        return str(type_chk), c_blob, str(type_meta), m_blob

    def _persist_checkpoint_sync(
        self,
        thread_id: str,
        checkpoint_ns: str,
        checkpoint_id: str,
        parent_checkpoint_id: Any,
        type_chk: str,
        c_blob: Any,
        type_meta: str,
        m_blob: Any,
    ) -> None:
        conn = self._get_connection()
        try:
            conn.execute(
                """
                INSERT OR REPLACE INTO checkpoints
                (thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id, checkpoint_type, checkpoint_blob, metadata_type, metadata_blob)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id, type_chk, c_blob, type_meta, m_blob),
            )
            conn.commit()
        finally:
            conn.close()

    def put(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: Optional[ChannelVersions] = None,
    ) -> RunnableConfig:
        cfg: Dict[str, Any] = getattr(config, "get", lambda k, d=None: {})("configurable", {}) or {}
        thread_id = str(cfg.get("thread_id", ""))
        checkpoint_ns = str(cfg.get("checkpoint_ns", ""))
        checkpoint_id = str(checkpoint["id"])
        parent_checkpoint_id = cfg.get("checkpoint_id")

        type_chk, c_blob, type_meta, m_blob = self._serialize_checkpoint(checkpoint, metadata)
        # Persist durably BEFORE mutating in-memory storage
        self._persist_checkpoint_sync(
            thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id, type_chk, c_blob, type_meta, m_blob
        )

        versions: ChannelVersions = new_versions or {}
        with self._state_lock:
            res = super().put(config, checkpoint, metadata, new_versions=versions)
            self._prune_memory_cache(3)
            self._put_counter += 1
            should_prune_disk = self._put_counter % 100 == 0

        if should_prune_disk:
            try:
                self.prune_disk_checkpoints(max_threads=20, retention_days=2)
            except Exception as e:
                logger.debug(f"[SqliteCheckpointer] Auto disk pruning error: {e}")
        return res

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: Optional[ChannelVersions] = None,
    ) -> RunnableConfig:
        cfg: Dict[str, Any] = getattr(config, "get", lambda k, d=None: {})("configurable", {}) or {}
        thread_id = str(cfg.get("thread_id", ""))
        checkpoint_ns = str(cfg.get("checkpoint_ns", ""))
        checkpoint_id = str(checkpoint["id"])
        parent_checkpoint_id = cfg.get("checkpoint_id")

        type_chk, c_blob, type_meta, m_blob = self._serialize_checkpoint(checkpoint, metadata)

        # Persist durably BEFORE mutating in-memory storage
        async with self._get_async_lock():
            if aiosqlite is not None:
                async with aiosqlite.connect(self.db_path, timeout=30.0) as conn:
                    await apply_sqlite_pragmas_async(conn, busy_timeout_ms=30000)
                    await conn.execute(
                        """
                        INSERT OR REPLACE INTO checkpoints
                        (thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id, checkpoint_type, checkpoint_blob, metadata_type, metadata_blob)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            thread_id,
                            checkpoint_ns,
                            checkpoint_id,
                            parent_checkpoint_id,
                            type_chk,
                            c_blob,
                            type_meta,
                            m_blob,
                        ),
                    )
                    await conn.commit()
            else:
                await asyncio.to_thread(
                    self._persist_checkpoint_sync,
                    thread_id,
                    checkpoint_ns,
                    checkpoint_id,
                    parent_checkpoint_id,
                    type_chk,
                    c_blob,
                    type_meta,
                    m_blob,
                )

            versions: ChannelVersions = new_versions or {}
            with self._state_lock:
                res = super().put(config, checkpoint, metadata, new_versions=versions)
                self._prune_memory_cache(3)
                self._put_counter += 1
                should_prune_disk = self._put_counter % 100 == 0

        if should_prune_disk:
            try:
                await self.aprune_disk_checkpoints(max_threads=20, retention_days=2)
            except Exception as e:
                logger.debug(f"[SqliteCheckpointer] Auto disk pruning error: {e}")
        return res

    def _serialize_writes(
        self, thread_id: str, checkpoint_ns: str, checkpoint_id: str, writes: Sequence[tuple[str, Any]], task_id: str
    ) -> list[tuple[str, str, str, str, int, str, str, bytes]]:
        serde: Any = getattr(self, "serde", None)
        rows = []
        for idx, (channel, value) in enumerate(writes):
            if hasattr(serde, "dumps_typed"):
                v_type, v_blob = serde.dumps_typed(value)
            elif hasattr(serde, "dumps"):
                v_type, v_blob = ("json", serde.dumps(value))
            else:
                v_type, v_blob = ("json", b"")
            rows.append(
                (thread_id, checkpoint_ns, checkpoint_id, task_id, idx, str(channel), str(v_type), bytes(v_blob))
            )
        return rows

    def _persist_writes_sync(self, rows: list[tuple[Any, ...]]) -> None:
        conn = self._get_connection()
        try:
            conn.executemany(
                """
                INSERT OR REPLACE INTO writes
                (thread_id, checkpoint_ns, checkpoint_id, task_id, idx, channel, value_type, value_blob)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
            conn.commit()
        finally:
            conn.close()

    def put_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        cfg = getattr(config, "get", lambda k, d=None: {})("configurable", {}) or {}
        thread_id = str(cfg.get("thread_id", ""))
        checkpoint_ns = str(cfg.get("checkpoint_ns", ""))
        checkpoint_id = str(cfg.get("checkpoint_id", ""))
        rows = self._serialize_writes(thread_id, checkpoint_ns, checkpoint_id, writes, task_id)

        self._persist_writes_sync(rows)
        with self._state_lock:
            super().put_writes(config, writes, task_id, task_path=task_path)
            if len(self.writes) > 200:
                self._prune_memory_cache(3)

    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        cfg = getattr(config, "get", lambda k, d=None: {})("configurable", {}) or {}
        thread_id = str(cfg.get("thread_id", ""))
        checkpoint_ns = str(cfg.get("checkpoint_ns", ""))
        checkpoint_id = str(cfg.get("checkpoint_id", ""))
        rows = self._serialize_writes(thread_id, checkpoint_ns, checkpoint_id, writes, task_id)

        async with self._get_async_lock():
            if aiosqlite is not None:
                async with aiosqlite.connect(self.db_path, timeout=30.0) as conn:
                    await apply_sqlite_pragmas_async(conn, busy_timeout_ms=30000)
                    await conn.executemany(
                        """
                        INSERT OR REPLACE INTO writes
                        (thread_id, checkpoint_ns, checkpoint_id, task_id, idx, channel, value_type, value_blob)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        rows,
                    )
                    await conn.commit()
            else:
                await asyncio.to_thread(self._persist_writes_sync, rows)

            with self._state_lock:
                super().put_writes(config, writes, task_id, task_path=task_path)
                if len(self.writes) > 200:
                    self._prune_memory_cache(3)

    def _load_thread_from_sqlite(self, thread_id: str) -> None:
        """Load a specific thread's checkpoints and writes from SQLite into memory on cache miss."""
        if not thread_id:
            return
        try:
            conn = self._get_connection()
            try:
                cursor = conn.cursor()
                cursor.execute(
                    """
                    SELECT thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id,
                           checkpoint_type, checkpoint_blob, metadata_type, metadata_blob
                    FROM checkpoints
                    WHERE thread_id = ?
                    """,
                    (thread_id,),
                )
                rows = cursor.fetchall()
                cursor.execute(
                    """
                    SELECT thread_id, checkpoint_ns, checkpoint_id, task_id, idx, channel, value_type, value_blob
                    FROM writes
                    WHERE thread_id = ?
                    """,
                    (thread_id,),
                )
                write_rows = cursor.fetchall()
            finally:
                conn.close()

            with self._state_lock:
                for t_id, ns, c_id, p_id, c_type, c_blob, m_type, m_blob in rows:
                    if t_id not in self.storage:
                        self.storage[t_id] = {}
                    if ns not in self.storage[t_id]:
                        self.storage[t_id][ns] = {}

                    self.storage[t_id][ns][c_id] = (
                        (str(c_type), bytes(c_blob)),
                        (str(m_type), bytes(m_blob)),
                        str(p_id) if p_id is not None else None,
                    )

                for t_id, ns, c_id, task_id, idx, channel, v_type, v_blob in write_rows:
                    outer_key = (t_id, ns, c_id)
                    inner_key = (task_id, idx)
                    self.writes[outer_key][inner_key] = (
                        task_id,
                        channel,
                        (str(v_type), bytes(v_blob)),
                        "",
                    )
        except Exception as e:
            logger.warning(f"[SqliteCheckpointer] Failed loading thread {thread_id} from SQLite: {e}")

    def _needs_sqlite_load_unlocked(
        self,
        thread_id: str,
        checkpoint_ns: str = "",
        checkpoint_id: Optional[str] = None,
    ) -> bool:
        if not thread_id:
            return False
        thread_buckets = self.storage.get(thread_id)
        if thread_buckets is None:
            return True
        return bool(checkpoint_id and checkpoint_id not in thread_buckets.get(checkpoint_ns, {}))

    def get_tuple(self, config: RunnableConfig) -> Optional[Any]:
        cfg = getattr(config, "get", lambda k, d=None: {})("configurable", {}) or {}
        thread_id = str(cfg.get("thread_id", ""))
        checkpoint_ns = str(cfg.get("checkpoint_ns", ""))
        checkpoint_id = cfg.get("checkpoint_id")
        with self._state_lock:
            if self._needs_sqlite_load_unlocked(
                thread_id, checkpoint_ns, str(checkpoint_id) if checkpoint_id else None
            ):
                self._load_thread_from_sqlite(thread_id)
            return super().get_tuple(config)

    async def aget_tuple(self, config: RunnableConfig) -> Optional[Any]:
        cfg = getattr(config, "get", lambda k, d=None: {})("configurable", {}) or {}
        thread_id = str(cfg.get("thread_id", ""))
        checkpoint_ns = str(cfg.get("checkpoint_ns", ""))
        checkpoint_id = cfg.get("checkpoint_id")
        async with self._get_async_lock():
            with self._state_lock:
                needs_load = self._needs_sqlite_load_unlocked(
                    thread_id, checkpoint_ns, str(checkpoint_id) if checkpoint_id else None
                )
            if needs_load:
                await asyncio.to_thread(self._load_thread_from_sqlite, thread_id)
            with self._state_lock:
                return super().get_tuple(config)
