"""Full statement and branch coverage tests for infrastructure.graph.checkpointers.sqlite_checkpointer."""

from __future__ import annotations

import asyncio
import importlib
import sqlite3
import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

import monika.infrastructure.graph.checkpointers.sqlite_checkpointer as sc_mod
from monika.infrastructure.graph.checkpointers import SqliteCheckpointSaver


def _make_checkpoint(cid: str, step: int = 1) -> dict[str, object]:
    return {
        "id": cid,
        "ts": "2026-11-24T00:00:00Z",
        "channel_values": {"step": step},
        "channel_versions": {"step": step},
        "versions_seen": {},
    }


def _make_config(thread_id: str, checkpoint_ns: str = "", checkpoint_id: str | None = None) -> dict[str, object]:
    cfg: dict[str, object] = {"thread_id": thread_id, "checkpoint_ns": checkpoint_ns}
    if checkpoint_id is not None:
        cfg["checkpoint_id"] = checkpoint_id
    return {"configurable": cfg}


def test_default_db_path_and_integrity_reindex(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MONIKA_BASE_DIR", str(tmp_path))
    saver = SqliteCheckpointSaver(db_path=None, load_limit=0)
    assert saver.load_limit == 1
    assert Path(saver.db_path).exists()

    # Re-open on same file exercises ALTER TABLE except branches
    saver2 = SqliteCheckpointSaver(db_path=saver.db_path)
    assert saver2.db_path == saver.db_path

    # Exercise integrity failure -> REINDEX branch
    db_corrupt = tmp_path / "corrupt_check.sqlite"
    orig_connect = sqlite3.connect

    class _WrappedConn:
        def __init__(self, real: sqlite3.Connection) -> None:
            self._real = real
            self.reindexed = False

        def cursor(self) -> object:
            real_cur = self._real.cursor()

            class _WrappedCursor:
                def execute(self_cur, sql: str, *args: object) -> object:
                    return real_cur.execute(sql, *args)

                def fetchone(self_cur) -> tuple[str]:
                    return ("corrupt_page",)

                def fetchall(self_cur) -> list[object]:
                    return real_cur.fetchall()

            return _WrappedCursor()

        def execute(self, sql: str, *args: object) -> object:
            if sql.strip().upper() == "REINDEX":
                self.reindexed = True
            return self._real.execute(sql, *args)

        def commit(self) -> None:
            self._real.commit()

        def close(self) -> None:
            self._real.close()

    wrapped_instances: list[_WrappedConn] = []

    def _fake_connect(path: str, *args: object, **kwargs: object) -> _WrappedConn:
        w = _WrappedConn(orig_connect(path, *args, **kwargs))
        wrapped_instances.append(w)
        return w

    with (
        patch.object(sc_mod.sqlite3, "connect", _fake_connect),
        patch.object(sc_mod, "apply_sqlite_pragmas_sync"),
    ):
        SqliteCheckpointSaver(db_path=str(db_corrupt))

    assert any(w.reindexed for w in wrapped_instances)


def test_prune_disk_and_memory_branches(tmp_path: Path) -> None:
    db_file = tmp_path / "prune.sqlite"
    saver = SqliteCheckpointSaver(db_path=str(db_file), load_limit=2)

    # Add 5 threads so memory cache (>3) and blobs eviction execute
    saver.blobs = {}
    for idx in range(5):
        tid = f"t_{idx}"
        cfg = _make_config(tid, "ns", f"p_{idx}")
        saver.put(cfg, _make_checkpoint(f"c_{idx}", idx), {"source": "loop", "step": idx, "writes": {}})
        saver.put_writes(_make_config(tid, "ns", f"c_{idx}"), [("ch", f"v_{idx}")], task_id=f"task_{idx}")
        saver.blobs[(tid, "ns", "ch", str(idx))] = ("json", b"{}")

    # Add orphan blob and >60 blobs to exercise both orphan removal and excess blob trimming
    saver.blobs[("orphan_thread", "ns", "ch", "0")] = ("json", b"{}")
    saver.blobs["non_tuple_key"] = ("json", b"{}")
    active_tid = next(iter(saver.storage.keys()))
    for b_idx in range(70):
        saver.blobs[(active_tid, "ns", f"ch_{b_idx}", "v")] = ("json", b"{}")

    saver._prune_memory_cache(max_threads=3)
    assert ("orphan_thread", "ns", "ch", "0") not in saver.blobs
    assert len(saver.blobs) <= 60

    # When blobs is None, _prune_memory_cache handles it cleanly
    orig_blobs = saver.blobs
    saver.blobs = None
    saver.storage["extra_t"] = {}
    saver.writes[("extra_t", "ns", "c")] = {}
    saver._prune_memory_cache(max_threads=1)
    saver.blobs = orig_blobs

    # Trigger disk pruning with deletion + wal_checkpoint exception + outer exception
    conn = sqlite3.connect(str(db_file))
    conn.execute("UPDATE checkpoints SET created_at = '2020-01-01 00:00:00' WHERE thread_id = 't_0'")
    conn.commit()
    conn.close()

    deleted = saver.prune_disk_checkpoints(max_threads=2, retention_days=1)
    assert deleted >= 1

    # No-op branch (retention_days=None, max_threads=None, deleted_count=0)
    assert saver.prune_disk_checkpoints(max_threads=0, retention_days=None) == 0

    # Exception during PRAGMA wal_checkpoint(TRUNCATE)
    real_get_conn = saver._get_connection

    class _WalFailConn:
        def __init__(self) -> None:
            self._real = real_get_conn()

        def cursor(self) -> sqlite3.Cursor:
            return self._real.cursor()

        def execute(self, sql: str, *args: object) -> object:
            if "wal_checkpoint" in sql:
                raise sqlite3.OperationalError("wal locked")
            return self._real.execute(sql, *args)

        def commit(self) -> None:
            self._real.commit()

        def close(self) -> None:
            self._real.close()

    with patch.object(sc_mod.sqlite3, "connect", return_value=_WalFailConn()):
        saver.prune_disk_checkpoints(max_threads=None, retention_days=None)

    # Outer exception in prune_disk_checkpoints
    broken_conn = MagicMock()
    broken_conn.cursor.side_effect = RuntimeError("db error")
    with patch.object(sc_mod.sqlite3, "connect", return_value=broken_conn):
        assert saver.prune_disk_checkpoints() == 0
    broken_conn.close.assert_called_once()


def test_serialize_variants_auto_prune_and_load_errors(tmp_path: Path) -> None:
    db_file = tmp_path / "serde.sqlite"
    saver = SqliteCheckpointSaver(db_path=str(db_file))

    # Serde with only dumps()
    class _DumpsOnly:
        def dumps(self, obj: object) -> bytes:
            return b"raw"

    saver.serde = _DumpsOnly()
    t1, b1, t2, b2 = saver._serialize_checkpoint(_make_checkpoint("c1"), {"step": 1})
    assert (t1, b1, t2, b2) == ("json", b"raw", "json", b"raw")
    w_rows = saver._serialize_writes("t", "ns", "c1", [("ch", 1)], "tsk")
    assert w_rows[0][6:] == ("json", b"raw")

    # Serde with neither dumps_typed nor dumps
    saver.serde = object()
    assert saver._serialize_checkpoint(_make_checkpoint("c1"), {"step": 1}) == ("json", b"", "json", b"")
    assert saver._serialize_writes("t", "ns", "c1", [("ch", 1)], "tsk")[0][6:] == ("json", b"")

    # Restore real serde
    saver2 = SqliteCheckpointSaver(db_path=str(db_file))

    # Trigger _put_counter % 100 == 0 auto disk pruning & exception swallow
    saver2._put_counter = 99
    with patch.object(saver2, "prune_disk_checkpoints", side_effect=RuntimeError("prune failed")) as mock_prune:
        saver2.put(_make_config("t_auto"), _make_checkpoint("c_auto"), {"step": 1})
    mock_prune.assert_called_once()

    # Trigger len(self.writes) > 200 prune in put_writes (must have >3 threads in storage)
    for idx in range(5):
        saver2.storage[f"bulk_{idx}"] = {}
        saver2.writes[(f"bulk_{idx}", "ns", "c")] = {}
    for idx in range(5, 205):
        saver2.writes[(f"bulk_{idx}", "ns", "c")] = {}
    saver2.put_writes(_make_config("t_auto", "ns", "c_auto"), [("ch", "val")], "tsk1")
    assert ("bulk_0", "ns", "c") not in saver2.writes

    # Fresh saver loading existing checkpoints and writes from SQLite
    saver_reloaded = SqliteCheckpointSaver(db_path=str(db_file), load_limit=10)
    assert "t_auto" in saver_reloaded.storage

    # _load_from_sqlite failure path
    with patch.object(sc_mod.sqlite3, "connect", side_effect=RuntimeError("load boom")):
        saver2._load_from_sqlite()

    # _load_from_sqlite with existing thread/ns in storage
    saver2.put(_make_config("t_exist", "ns"), _make_checkpoint("c_e1"), {"step": 1})
    saver2.put(_make_config("t_exist", "ns"), _make_checkpoint("c_e2"), {"step": 2})
    saver2._load_from_sqlite()

    # _load_thread_from_sqlite: empty thread_id, cache miss on get_tuple, existing storage, and exception
    saver2._load_thread_from_sqlite("")
    saver2.storage.pop("t_exist", None)
    tup = saver2.get_tuple(_make_config("t_exist", "ns", "c_e2"))
    assert tup is not None

    # Existing thread/ns during _load_thread_from_sqlite + writes
    saver2.put_writes(_make_config("t_exist", "ns", "c_e2"), [("ch", "v")], "tsk_e")
    saver2._load_thread_from_sqlite("t_exist")

    with patch.object(sc_mod.sqlite3, "connect", side_effect=RuntimeError("thread load boom")):
        saver2._load_thread_from_sqlite("t_exist")


@pytest.mark.asyncio
async def test_async_paths_aiosqlite_and_fallback(tmp_path: Path) -> None:
    db_file = tmp_path / "async.sqlite"
    saver = SqliteCheckpointSaver(db_path=str(db_file))

    cfg = _make_config("t_async", "ns", "c0")
    chk = _make_checkpoint("c1", 1)
    meta = {"source": "loop", "step": 1, "writes": {}}

    # Normal aiosqlite path without auto disk prune (put_counter=0) + with auto disk prune error
    await saver.aput(cfg, chk, meta)
    saver._put_counter = 99
    with patch.object(saver, "aprune_disk_checkpoints", side_effect=RuntimeError("async prune boom")) as mock_aprune:
        await saver.aput(cfg, chk, meta)
    mock_aprune.assert_called_once()

    # Normal aprune_disk_checkpoints call
    deleted = await saver.aprune_disk_checkpoints(max_threads=5, retention_days=5)
    assert deleted == 0

    # Normal aput_writes with <=200 writes (hits 479->exit) and >200 writes triggering _prune_memory_cache
    await saver.aput_writes(_make_config("t_async", "ns", "c1"), [("ch", "v0")], "tsk_0")
    for idx in range(5):
        saver.storage[f"ab_{idx}"] = {}
        saver.writes[(f"ab_{idx}", "ns", "c")] = {}
    for idx in range(5, 205):
        saver.writes[(f"ab_{idx}", "ns", "c")] = {}
    await saver.aput_writes(_make_config("t_async", "ns", "c1"), [("ch", "v1")], "tsk_a")
    assert ("ab_0", "ns", "c") not in saver.writes

    # Fallback when aiosqlite is None
    with patch.object(sc_mod, "aiosqlite", None):
        await saver.aput(_make_config("t_fallback", "ns"), _make_checkpoint("cf1"), meta)
        await saver.aput_writes(_make_config("t_fallback", "ns", "cf1"), [("ch", "vf")], "tsk_f")

    # aget_tuple cache miss (loads from SQLite), async cache hit, and sync get_tuple cache hit
    saver.storage.pop("t_fallback", None)
    res_miss = await saver.aget_tuple(_make_config("t_fallback", "ns", "cf1"))
    assert res_miss is not None
    res_hit = await saver.aget_tuple(_make_config("t_fallback", "ns", "cf1"))
    assert res_hit is not None
    res_sync_hit = saver.get_tuple(_make_config("t_fallback", "ns", "cf1"))
    assert res_sync_hit is not None


@pytest.mark.asyncio
async def test_sqlite_checkpointer_concurrent_coroutines_no_deadlock(tmp_path: Path) -> None:
    """50 concurrent coroutines running aput/aput_writes/aget_tuple/aprune must complete without deadlock."""
    saver = SqliteCheckpointSaver(db_path=str(tmp_path / "concurrent.sqlite"), load_limit=5)
    meta = {"source": "loop", "step": 1, "writes": {}}

    async def _worker(idx: int) -> Any:
        tid = f"conc_{idx % 10}"
        cid = f"cp_{idx:03d}"
        cfg = _make_config(tid, "ns", cid)
        await saver.aput(cfg, _make_checkpoint(cid, idx), meta)
        await saver.aput_writes(cfg, [("ch", idx)], f"task_{idx}")
        return await saver.aget_tuple(_make_config(tid, "ns", cid))

    results = await asyncio.gather(*(_worker(i) for i in range(50)))
    assert all(r is not None for r in results)
    assert await saver.aget_tuple({"configurable": {"thread_id": ""}}) is None
    pruned = await saver.aprune_disk_checkpoints(max_threads=50, retention_days=7)
    assert pruned >= 0

    # Exercise ImportError fallback for aiosqlite at module import time
    with patch.dict(sys.modules, {"aiosqlite": None}):
        reloaded = importlib.reload(sc_mod)
        assert reloaded.aiosqlite is None
    importlib.reload(sc_mod)
