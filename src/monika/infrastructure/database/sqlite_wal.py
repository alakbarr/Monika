# ==============================================================================
# File: infrastructure/database/sqlite_wal.py
# Description: Shared SQLite WAL Connection & Harness State Schema Helper
# ==============================================================================

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Optional

from monika.core.paths import get_data_dir


def get_default_harness_db_path() -> Path:
    """Return canonical SQLite WAL database path for harness runtime state."""
    state_dir = get_data_dir() / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    return state_dir / "harness_state.db"


def open_wal_connection(db_path: Optional[Path] = None) -> sqlite3.Connection:
    """
    Open a SQLite connection configured with WAL journaling, NORMAL sync,
    foreign keys enabled, and a 5-second busy timeout.
    """
    target = Path(db_path) if db_path is not None else get_default_harness_db_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), timeout=5.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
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
