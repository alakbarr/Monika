# ==============================================================================
# File: infrastructure/graph/checkpointers/sqlite_checkpointer.py
# ==============================================================================

"""Durable SQLAlchemy checkpoint saver backed by `session_wal_blobs` (SQLite + PostgreSQL 16)."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
import threading
import time
from typing import Any, Dict, Optional, Sequence
from weakref import WeakKeyDictionary

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import ChannelVersions, Checkpoint, CheckpointMetadata
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import delete, func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from monika.infrastructure.database.models import SessionWalBlob
from monika.infrastructure.database.sync_engine import (
    create_sync_session_factory,
    ensure_tables_sync,
    get_sync_engine,
)

logger = logging.getLogger("TradingAgent.SqliteCheckpointer")

_BLOB_TABLES = ("session_wal_blobs",)


class SqliteCheckpointSaver(InMemorySaver):
    """Durable SQLAlchemy checkpointer backed by canonical DB (`session_wal_blobs`) or explicit `db_path`."""

    def __init__(self, db_path: Optional[str | Path] = None, load_limit: int = 2) -> None:
        super().__init__()
        self._put_counter: int = 0
        self.load_limit: int = max(1, int(load_limit))
        self._state_lock = threading.RLock()
        self._async_locks: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = WeakKeyDictionary()
        self._explicit_db_path = Path(db_path) if (db_path is not None and str(db_path) != ":memory:") else db_path
        if self._explicit_db_path is None:
            from monika.infrastructure.database.db import get_canonical_db_path

            self.db_path = str(get_canonical_db_path())
        else:
            self.db_path = str(self._explicit_db_path)
        self._engine: Engine = get_sync_engine(self._explicit_db_path, isolated=self._explicit_db_path is not None)
        ensure_tables_sync(self._engine, _BLOB_TABLES)
        self._factory: sessionmaker[Session] = create_sync_session_factory(self._engine)
        self._run_startup_integrity_check()
        self._load_from_sqlite()

    def _run_startup_integrity_check(self) -> None:
        if self._engine.dialect.name != "sqlite":
            return
        try:
            with self._engine.begin() as conn:
                integrity = conn.exec_driver_sql("PRAGMA quick_check").fetchone()
                if integrity and integrity[0] != "ok":
                    logger.error(
                        f"[SqliteCheckpointer] DB integrity failure: {integrity[0]}. Running self-healing REINDEX."
                    )
                    conn.exec_driver_sql("REINDEX")
        except Exception as exc:
            logger.debug("[SqliteCheckpointer] Quick check note: %s", exc)

    def _get_async_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        with self._state_lock:
            lock = self._async_locks.get(loop)
            if lock is None:
                lock = asyncio.Lock()
                self._async_locks[loop] = lock
            return lock

    def prune_disk_checkpoints(self, max_threads: int = 50, retention_days: Optional[int] = 3) -> int:
        deleted_count = 0
        try:
            with self._factory() as sess:
                if retention_days is not None and retention_days > 0:
                    cutoff_ts = time.time() - (int(retention_days) * 86400.0)
                    res = sess.execute(
                        delete(SessionWalBlob).where(
                            SessionWalBlob.record_kind == "checkpoint",
                            SessionWalBlob.created_at < cutoff_ts,
                        )
                    )
                    deleted_count += int(getattr(res, "rowcount", 0) or 0)

                if max_threads is not None and max_threads > 0:
                    keep_threads = [
                        r[0]
                        for r in sess.execute(
                            select(SessionWalBlob.thread_id)
                            .where(SessionWalBlob.record_kind == "checkpoint")
                            .group_by(SessionWalBlob.thread_id)
                            .order_by(func.max(SessionWalBlob.id).desc())
                            .limit(int(max_threads))
                        ).all()
                    ]
                    if keep_threads:
                        res = sess.execute(
                            delete(SessionWalBlob).where(
                                SessionWalBlob.record_kind == "checkpoint",
                                SessionWalBlob.thread_id.notin_(keep_threads),
                            )
                        )
                        deleted_count += int(getattr(res, "rowcount", 0) or 0)
                    else:
                        res = sess.execute(delete(SessionWalBlob).where(SessionWalBlob.record_kind == "checkpoint"))
                        deleted_count += int(getattr(res, "rowcount", 0) or 0)

                active_threads = (
                    select(SessionWalBlob.thread_id).where(SessionWalBlob.record_kind == "checkpoint").distinct()
                )
                res_w = sess.execute(
                    delete(SessionWalBlob).where(
                        SessionWalBlob.record_kind == "write",
                        SessionWalBlob.thread_id.notin_(active_threads),
                    )
                )
                deleted_count += int(getattr(res_w, "rowcount", 0) or 0)
                sess.commit()
            if deleted_count >= 10 and self._engine.dialect.name == "sqlite":
                try:
                    with self._engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                        conn.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)")
                        conn.exec_driver_sql("VACUUM")
                except Exception as vac_err:
                    logger.debug(f"[SqliteCheckpointer] WAL truncate/VACUUM skipped: {vac_err}")
            if deleted_count > 0:
                logger.info(f"[SqliteCheckpointer] Pruned {deleted_count} stale checkpoint/write entries from store.")
        except Exception as e:
            logger.warning(f"[SqliteCheckpointer] Failed to prune checkpoints: {e}")
        return deleted_count

    async def aprune_disk_checkpoints(self, max_threads: int = 50, retention_days: Optional[int] = 3) -> int:
        async with self._get_async_lock():
            return await asyncio.to_thread(self.prune_disk_checkpoints, max_threads, retention_days)

    def _prune_memory_cache(self, max_threads: int = 3) -> None:
        with self._state_lock:
            if len(self.storage) > max_threads:
                excess = len(self.storage) - max_threads
                for t_id in list(self.storage.keys())[:excess]:
                    self.storage.pop(t_id, None)
                    for wk in [k for k in self.writes if k[0] == t_id]:
                        self.writes.pop(wk, None)
                    blobs_dict = getattr(self, "blobs", None)
                    if isinstance(blobs_dict, dict):
                        for bk in [bk for bk in blobs_dict if isinstance(bk, tuple) and len(bk) > 0 and bk[0] == t_id]:
                            blobs_dict.pop(bk, None)

            blobs_dict = getattr(self, "blobs", None)
            if isinstance(blobs_dict, dict):
                active_threads = set(self.storage.keys())
                for ok in [
                    bk for bk in blobs_dict if isinstance(bk, tuple) and len(bk) > 0 and bk[0] not in active_threads
                ]:
                    blobs_dict.pop(ok, None)
                if len(blobs_dict) > max_threads * 20:
                    excess_blobs = len(blobs_dict) - (max_threads * 20)
                    for bk in list(blobs_dict.keys())[:excess_blobs]:
                        blobs_dict.pop(bk, None)

    def _hydrate_rows_unlocked(self, ckpts: Sequence[SessionWalBlob], writes: Sequence[SessionWalBlob]) -> None:
        for row in ckpts:
            t_id, ns, c_id = str(row.thread_id), str(row.checkpoint_ns), str(row.checkpoint_id)
            p_id = str(row.parent_checkpoint_id) if row.parent_checkpoint_id is not None else None
            if t_id not in self.storage:
                self.storage[t_id] = {}
            if ns not in self.storage[t_id]:
                self.storage[t_id][ns] = {}
            self.storage[t_id][ns][c_id] = (
                (str(row.data_type), bytes(row.data_blob)),
                (str(row.metadata_type or "json"), bytes(row.metadata_blob or b"")),
                p_id,
            )
        for row in writes:
            outer_key = (str(row.thread_id), str(row.checkpoint_ns), str(row.checkpoint_id))
            inner_key = (str(row.task_id), int(row.idx))
            self.writes[outer_key][inner_key] = (
                str(row.task_id),
                str(row.channel or ""),
                (str(row.data_type), bytes(row.data_blob)),
                "",
            )

    def _load_from_sqlite(self) -> None:
        try:
            limit = max(1, int(self.load_limit))
            with self._factory() as sess:
                recent_threads = [
                    r[0]
                    for r in sess.execute(
                        select(SessionWalBlob.thread_id)
                        .where(SessionWalBlob.record_kind == "checkpoint")
                        .group_by(SessionWalBlob.thread_id)
                        .order_by(func.max(SessionWalBlob.id).desc())
                        .limit(limit)
                    ).all()
                ]
                if not recent_threads:
                    return
                ckpts = (
                    sess.execute(
                        select(SessionWalBlob).where(
                            SessionWalBlob.record_kind == "checkpoint",
                            SessionWalBlob.thread_id.in_(recent_threads),
                        )
                    )
                    .scalars()
                    .all()
                )
                writes = (
                    sess.execute(
                        select(SessionWalBlob).where(
                            SessionWalBlob.record_kind == "write",
                            SessionWalBlob.thread_id.in_(recent_threads),
                        )
                    )
                    .scalars()
                    .all()
                )
            with self._state_lock:
                self._hydrate_rows_unlocked(ckpts, writes)
                logger.debug(f"[SqliteCheckpointer] Loaded {len(ckpts)} checkpoints and {len(writes)} writes.")
        except Exception as e:
            logger.warning(f"[SqliteCheckpointer] Failed loading checkpoints: {e}")

    def _serialize_checkpoint(
        self, checkpoint: Checkpoint, metadata: CheckpointMetadata
    ) -> tuple[str, bytes, str, bytes]:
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
        return str(type_chk), bytes(c_blob), str(type_meta), bytes(m_blob)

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
        now_ts = time.time()
        p_str = str(parent_checkpoint_id) if parent_checkpoint_id is not None else None
        with self._factory() as sess:
            existing = sess.execute(
                select(SessionWalBlob).where(
                    SessionWalBlob.record_kind == "checkpoint",
                    SessionWalBlob.thread_id == thread_id,
                    SessionWalBlob.checkpoint_ns == checkpoint_ns,
                    SessionWalBlob.checkpoint_id == checkpoint_id,
                    SessionWalBlob.task_id == "",
                    SessionWalBlob.idx == 0,
                )
            ).scalar_one_or_none()
            if existing is None:
                sess.add(
                    SessionWalBlob(
                        record_kind="checkpoint",
                        thread_id=thread_id,
                        checkpoint_ns=checkpoint_ns,
                        checkpoint_id=checkpoint_id,
                        parent_checkpoint_id=p_str,
                        task_id="",
                        idx=0,
                        channel=None,
                        data_type=type_chk,
                        data_blob=bytes(c_blob),
                        metadata_type=type_meta,
                        metadata_blob=bytes(m_blob),
                        created_at=now_ts,
                    )
                )
            else:
                existing.parent_checkpoint_id = p_str
                existing.data_type = type_chk
                existing.data_blob = bytes(c_blob)
                existing.metadata_type = type_meta
                existing.metadata_blob = bytes(m_blob)
                existing.created_at = now_ts
            sess.commit()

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
        async with self._get_async_lock():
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
        now_ts = time.time()
        with self._factory() as sess:
            for t_id, ns, c_id, task_id, idx, channel, v_type, v_blob in rows:
                existing = sess.execute(
                    select(SessionWalBlob).where(
                        SessionWalBlob.record_kind == "write",
                        SessionWalBlob.thread_id == str(t_id),
                        SessionWalBlob.checkpoint_ns == str(ns),
                        SessionWalBlob.checkpoint_id == str(c_id),
                        SessionWalBlob.task_id == str(task_id),
                        SessionWalBlob.idx == int(idx),
                    )
                ).scalar_one_or_none()
                if existing is None:
                    sess.add(
                        SessionWalBlob(
                            record_kind="write",
                            thread_id=str(t_id),
                            checkpoint_ns=str(ns),
                            checkpoint_id=str(c_id),
                            parent_checkpoint_id=None,
                            task_id=str(task_id),
                            idx=int(idx),
                            channel=str(channel),
                            data_type=str(v_type),
                            data_blob=bytes(v_blob),
                            metadata_type=None,
                            metadata_blob=None,
                            created_at=now_ts,
                        )
                    )
                else:
                    existing.channel = str(channel)
                    existing.data_type = str(v_type)
                    existing.data_blob = bytes(v_blob)
                    existing.created_at = now_ts
            sess.commit()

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
            await asyncio.to_thread(self._persist_writes_sync, rows)
            with self._state_lock:
                super().put_writes(config, writes, task_id, task_path=task_path)
                if len(self.writes) > 200:
                    self._prune_memory_cache(3)

    def _load_thread_from_sqlite(self, thread_id: str) -> None:
        if not thread_id:
            return
        try:
            with self._factory() as sess:
                ckpts = (
                    sess.execute(
                        select(SessionWalBlob).where(
                            SessionWalBlob.record_kind == "checkpoint",
                            SessionWalBlob.thread_id == thread_id,
                        )
                    )
                    .scalars()
                    .all()
                )
                writes = (
                    sess.execute(
                        select(SessionWalBlob).where(
                            SessionWalBlob.record_kind == "write",
                            SessionWalBlob.thread_id == thread_id,
                        )
                    )
                    .scalars()
                    .all()
                )
            with self._state_lock:
                self._hydrate_rows_unlocked(ckpts, writes)
        except Exception as e:
            logger.warning(f"[SqliteCheckpointer] Failed loading thread {thread_id}: {e}")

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

    def close(self) -> None:
        if self._explicit_db_path is not None:
            try:
                self._engine.dispose()
            except Exception as exc:
                logger.debug("[SqliteCheckpointer] Engine dispose skipped: %s", exc)
