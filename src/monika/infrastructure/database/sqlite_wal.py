# ==============================================================================
# File: infrastructure/database/sqlite_wal.py
# Description: Shared SQLite WAL Connection & Harness State Schema Helper
# ==============================================================================

from __future__ import annotations

from contextlib import closing
import logging
import os
from pathlib import Path
import sqlite3
from typing import Any, Optional, Sequence
import uuid

from monika.core.paths import get_harness_state_db_path

logger = logging.getLogger("TradingAgent.Database.SqliteWal")

SQLITE_PRAGMA_STATEMENTS: tuple[str, ...] = (
    "PRAGMA foreign_keys=ON",
    "PRAGMA journal_mode=WAL",
    "PRAGMA synchronous=NORMAL",
    "PRAGMA temp_store=MEMORY",
    "PRAGMA journal_size_limit=67108864",
)


def apply_sqlite_pragmas_sync(conn: sqlite3.Connection, busy_timeout_ms: int = 30000) -> None:
    """Apply standardized WAL, foreign key, and busy timeout PRAGMAs on a sync SQLite connection."""
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
    conn.execute("PRAGMA temp_store=MEMORY")
    conn.execute("PRAGMA journal_size_limit=67108864")


async def apply_sqlite_pragmas_async(conn: Any, busy_timeout_ms: int = 30000) -> None:
    """Apply standardized WAL, foreign key, and busy timeout PRAGMAs on an async aiosqlite connection."""
    await conn.execute("PRAGMA foreign_keys=ON")
    await conn.execute("PRAGMA journal_mode=WAL")
    await conn.execute("PRAGMA synchronous=NORMAL")
    await conn.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
    await conn.execute("PRAGMA temp_store=MEMORY")
    await conn.execute("PRAGMA journal_size_limit=67108864")


def migrate_legacy_sqlite_file(target: Path, legacy_candidates: Sequence[Path]) -> Path:
    """
    Perform a one-time WAL-safe online backup from the first existing legacy SQLite file
    to ``target`` if ``target`` does not already exist.
    """
    target_path = Path(target)
    if target_path.exists():
        return target_path

    for legacy in legacy_candidates:
        legacy_path = Path(legacy)
        if not legacy_path.exists() or legacy_path.resolve() == target_path.resolve():
            continue
        target_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target_path.parent / f".migrate_{uuid.uuid4().hex}_{target_path.name}"
        try:
            with closing(sqlite3.connect(str(legacy_path), timeout=15.0)) as src:
                try:
                    src.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                except sqlite3.OperationalError as exc:
                    logger.debug("[SqliteWal] Pre-migration WAL checkpoint note: %s", exc)
                with closing(sqlite3.connect(str(tmp_path), timeout=15.0)) as dst:
                    src.backup(dst)
                    dst.commit()
            os.replace(tmp_path, target_path)
            logger.info(f"[ADR-004] Migrated legacy SQLite state DB '{legacy_path}' -> '{target_path}'.")
            return target_path
        except Exception as e:
            logger.warning(f"[ADR-004] Legacy SQLite migration failed ({legacy_path} -> {target_path}): {e}")
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError as exc:
                    logger.debug("[SqliteWal] Temp migration file unlink failed: %s", exc)
    return target_path


def get_default_harness_db_path() -> Path:
    """Return canonical SQLite WAL database path for harness runtime state."""
    return get_harness_state_db_path()


def open_wal_connection(db_path: Optional[Path] = None) -> sqlite3.Connection:
    """
    Open a SQLite connection configured with WAL journaling, NORMAL sync,
    foreign keys enabled, and a 5-second busy timeout.
    """
    target = Path(db_path) if db_path is not None else get_default_harness_db_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), timeout=5.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    apply_sqlite_pragmas_sync(conn, busy_timeout_ms=5000)
    ensure_harness_wal_schema(conn)
    return conn


def ensure_harness_wal_schema(conn: sqlite3.Connection) -> None:
    """Create subagent_runs, task_board, and cron_deliveries tables idempotently."""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS subagent_runs (
            run_id TEXT PRIMARY KEY,
            parent_session_id TEXT NOT NULL,
            role_name TEXT NOT NULL,
            depth INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            result_summary TEXT,
            error TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_subagent_runs_parent
            ON subagent_runs (parent_session_id, created_at);

        CREATE TABLE IF NOT EXISTS task_board (
            session_id TEXT NOT NULL,
            team_id TEXT NOT NULL,
            task_id TEXT NOT NULL,
            title TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending',
            owner TEXT,
            depends_on_json TEXT NOT NULL DEFAULT '[]',
            revision INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (session_id, team_id, task_id)
        );

        CREATE TABLE IF NOT EXISTS cron_deliveries (
            delivery_id TEXT PRIMARY KEY,
            job_id TEXT NOT NULL,
            target_session_id TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL,
            delivered_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_cron_deliveries_session
            ON cron_deliveries (target_session_id, status, created_at);
        """
    )
    conn.commit()


def shrink_memory_sync(db_path: Optional[Path] = None) -> bool:
    """Execute PRAGMA shrink_memory synchronously on target SQLite WAL database."""
    target = Path(db_path) if db_path is not None else get_default_harness_db_path()
    if not target.exists():
        return False
    try:
        with closing(sqlite3.connect(str(target), timeout=5.0)) as conn:
            conn.execute("PRAGMA shrink_memory;")
        return True
    except sqlite3.Error as exc:
        logger.debug("SQLite PRAGMA shrink_memory skipped for %s: %s", target, exc)
        return False


async def shrink_memory(db_path: Optional[Path] = None) -> bool:
    """Execute PRAGMA shrink_memory off the asyncio event loop."""
    import asyncio

    return await asyncio.to_thread(shrink_memory_sync, db_path)


__all__ = [
    "SQLITE_PRAGMA_STATEMENTS",
    "apply_sqlite_pragmas_sync",
    "apply_sqlite_pragmas_async",
    "migrate_legacy_sqlite_file",
    "get_default_harness_db_path",
    "open_wal_connection",
    "ensure_harness_wal_schema",
    "shrink_memory_sync",
    "shrink_memory",
]
