# ==============================================================================
# File: infrastructure/database/webhook_nonce_store.py
# ==============================================================================

"""Durable SQLite WAL store for webhook replay-protection nonces."""

from __future__ import annotations

import contextlib
from pathlib import Path
import sqlite3
from typing import Union


class SqliteWebhookNonceStore:
    """Thread-safe SQLite WAL nonce store with cutoff pruning."""

    def __init__(self, db_path: Union[str, Path]) -> None:
        self._db_path = Path(db_path)
        self._initialized = False

    def check_and_record(self, nonce: str, now: float, cutoff: float) -> bool:
        """Return True if nonce is fresh and newly recorded; False if duplicate."""
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.closing(sqlite3.connect(str(self._db_path), timeout=5.0)) as conn:
            if not self._initialized:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS webhook_nonces (nonce TEXT PRIMARY KEY, seen_at REAL NOT NULL)"
                )
                self._initialized = True
            conn.execute("DELETE FROM webhook_nonces WHERE seen_at < ?", (cutoff,))
            cur = conn.execute("SELECT 1 FROM webhook_nonces WHERE nonce = ?", (nonce,))
            if cur.fetchone() is not None:
                return False
            conn.execute("INSERT INTO webhook_nonces (nonce, seen_at) VALUES (?, ?)", (nonce, now))
            conn.commit()
        return True
