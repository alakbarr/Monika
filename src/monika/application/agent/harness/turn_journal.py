# ==============================================================================
# File: application/agent/harness/turn_journal.py
# ==============================================================================

"""
Event-Sourced Turn Journal & Anti-Orphan Crash Recovery.
Institutional-grade state durability and financial safety architecture.

Persists every turn transition, tool dispatch, and tool outcome to an
append-only SQLite WAL journal. On process restart, detects orphaned in-flight
calls and enforces fail-closed broker reconciliation before subsequent trading actions.
"""

from __future__ import annotations

import contextlib
import json
import logging
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, FrozenSet, Iterator, List, Optional

from monika.core.paths import get_data_dir
from monika.core.security.tool_classification import unwrap_deferred_tool_call

logger = logging.getLogger("TradingAgent.Harness.TurnJournal")

# Irreversible or risk-bearing actions that require strict broker state reconciliation on crash
FINANCIAL_MUTATION_TOOLS: FrozenSet[str] = frozenset(
    {
        "execute_order",
        "place_order",
        "modify_position",
        "close_position",
        "propose_trade",
        "propose_action",
        "cancel_order",
    }
)


def _default_journal_path() -> Path:
    """Resolve canonical CWD-invariant turn journal DB path via get_data_dir()."""
    return get_data_dir() / "journals" / "turn_journal.db"


class TurnJournal:
    """
    Append-only SQLite WAL event journal for agent turns and tool dispatches.
    Guarantees zero untracked mutation states across unexpected process terminations.
    """

    def __init__(self, db_path: Optional[str | Path] = None):
        resolved_path = _default_journal_path() if db_path is None else Path(db_path)
        self.db_path = ":memory:" if str(db_path) == ":memory:" else str(resolved_path)
        self._is_memory = self.db_path == ":memory:"
        if not self._is_memory:
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)

        self._lock = threading.Lock()
        self._seq_counters: Dict[str, int] = {}
        self._conn: Optional[sqlite3.Connection] = None
        self._init_db()

    def _open_connection(self, *, init_wal: bool = False) -> sqlite3.Connection:
        conn = sqlite3.connect(
            self.db_path,
            check_same_thread=False,
            timeout=30.0,
        )
        conn.row_factory = sqlite3.Row
        if not self._is_memory:
            if init_wal:
                conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA synchronous = NORMAL;")
            conn.execute("PRAGMA busy_timeout = 30000;")
        return conn

    def _get_connection(self) -> sqlite3.Connection:
        if self._conn is None:
            self._conn = self._open_connection(init_wal=True)
        return self._conn

    @contextlib.contextmanager
    def _connection_scope(self, *, init_wal: bool = False) -> Iterator[sqlite3.Connection]:
        if self._is_memory:
            yield self._get_connection()
            return
        with contextlib.closing(self._open_connection(init_wal=init_wal)) as conn:
            yield conn

    def __enter__(self) -> TurnJournal:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def _init_db(self) -> None:
        with self._lock:
            with self._connection_scope(init_wal=True) as conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS journal_entries (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        turn_id TEXT NOT NULL,
                        session_id TEXT NOT NULL,
                        sequence_num INTEGER NOT NULL,
                        event_type TEXT NOT NULL,
                        payload TEXT NOT NULL,
                        created_at REAL NOT NULL,
                        UNIQUE(turn_id, sequence_num)
                    );
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS reconciliation_locks (
                        session_id TEXT PRIMARY KEY,
                        reason TEXT NOT NULL,
                        active INTEGER NOT NULL DEFAULT 1,
                        cleared_at REAL,
                        evidence TEXT,
                        created_at REAL NOT NULL
                    );
                    """
                )
                conn.execute("CREATE INDEX IF NOT EXISTS idx_journal_session ON journal_entries(session_id);")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_journal_turn ON journal_entries(turn_id);")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_journal_event ON journal_entries(event_type);")
                conn.commit()

    def _next_sequence(self, turn_id: str, conn: Optional[sqlite3.Connection] = None) -> int:
        if turn_id not in self._seq_counters:
            if conn is not None:
                cur = conn.execute(
                    "SELECT COALESCE(MAX(sequence_num), 0) FROM journal_entries WHERE turn_id = ?",
                    (turn_id,),
                )
                row = cur.fetchone()
            else:
                with self._connection_scope() as active_conn:
                    cur = active_conn.execute(
                        "SELECT COALESCE(MAX(sequence_num), 0) FROM journal_entries WHERE turn_id = ?",
                        (turn_id,),
                    )
                    row = cur.fetchone()
            self._seq_counters[turn_id] = int(row[0]) if row else 0
        self._seq_counters[turn_id] += 1
        return self._seq_counters[turn_id]

    def record_event(
        self,
        turn_id: str,
        session_id: str,
        event_type: str,
        payload: Dict[str, Any],
    ) -> int:
        """Append an event to the journal with monotonic sequence number."""
        now_ts = time.time()
        payload_str = json.dumps(payload, default=str)
        with self._lock:
            with self._connection_scope() as conn:
                seq = self._next_sequence(turn_id, conn=conn)
                conn.execute(
                    """
                    INSERT INTO journal_entries (turn_id, session_id, sequence_num, event_type, payload, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (turn_id, session_id, seq, event_type, payload_str, now_ts),
                )
                conn.commit()
                return seq

    def record_turn_started(
        self,
        turn_id: str,
        session_id: str,
        iteration: int,
        user_prompt: str = "",
    ) -> int:
        return self.record_event(
            turn_id=turn_id,
            session_id=session_id,
            event_type="TURN_STARTED",
            payload={"iteration": iteration, "user_prompt": str(user_prompt)[:500]},
        )

    def record_tool_dispatched(
        self,
        turn_id: str,
        session_id: str,
        call_id: str,
        tool_name: str,
        tool_args: Dict[str, Any],
    ) -> int:
        eff_name, _ = unwrap_deferred_tool_call(tool_name, tool_args)
        return self.record_event(
            turn_id=turn_id,
            session_id=session_id,
            event_type="TOOL_DISPATCHED",
            payload={
                "call_id": call_id,
                "tool_name": tool_name,
                "effective_tool_name": eff_name,
                "tool_args": tool_args,
                "is_financial": eff_name in FINANCIAL_MUTATION_TOOLS,
            },
        )

    def record_tool_completed(
        self,
        turn_id: str,
        session_id: str,
        call_id: str,
        tool_name: str,
        is_error: bool,
        result_preview: Any,
    ) -> int:
        res_summary: str
        if isinstance(result_preview, dict):
            res_summary = json.dumps({k: v for k, v in result_preview.items() if k not in ("chart", "plot")})[:300]
        else:
            res_summary = str(result_preview)[:300]

        return self.record_event(
            turn_id=turn_id,
            session_id=session_id,
            event_type="TOOL_COMPLETED",
            payload={
                "call_id": call_id,
                "tool_name": tool_name,
                "is_error": is_error,
                "summary": res_summary,
            },
        )

    def record_turn_completed(
        self,
        turn_id: str,
        session_id: str,
        iteration: int,
        success: bool,
    ) -> int:
        return self.record_event(
            turn_id=turn_id,
            session_id=session_id,
            event_type="TURN_COMPLETED",
            payload={"iteration": iteration, "success": success},
        )

    def record_turn_interrupted(
        self,
        turn_id: str,
        session_id: str,
        reason: str,
    ) -> int:
        return self.record_event(
            turn_id=turn_id,
            session_id=session_id,
            event_type="TURN_INTERRUPTED",
            payload={"reason": reason},
        )

    def is_broker_reconciliation_required(self, session_id: str) -> bool:
        """Check if an active reconciliation lock is present for the given session."""
        with self._lock:
            with self._connection_scope() as conn:
                cur = conn.execute(
                    "SELECT active FROM reconciliation_locks WHERE session_id = ? AND active = 1",
                    (session_id,),
                )
                row = cur.fetchone()
                return bool(row and row[0] == 1)

    def mark_broker_reconciliation_required(self, session_id: str, reason: str) -> None:
        """Persist an active fail-closed broker reconciliation lock for `session_id`."""
        with self._lock:
            with self._connection_scope() as conn:
                conn.execute(
                    """
                    INSERT INTO reconciliation_locks (session_id, reason, active, created_at)
                    VALUES (?, ?, 1, ?)
                    ON CONFLICT(session_id) DO UPDATE SET active = 1, reason = excluded.reason
                    """,
                    (session_id, reason, time.time()),
                )
                conn.commit()
                logger.critical(f"[TurnJournal] Broker reconciliation lock set for '{session_id}': {reason}")

    def clear_broker_reconciliation(self, session_id: str, reconciliation_evidence: str) -> None:
        """Clear active reconciliation lock upon verified state reconciliation."""
        with self._lock:
            with self._connection_scope() as conn:
                conn.execute(
                    """
                    UPDATE reconciliation_locks
                    SET active = 0, cleared_at = ?, evidence = ?
                    WHERE session_id = ? AND active = 1
                    """,
                    (time.time(), reconciliation_evidence, session_id),
                )
                conn.commit()
                logger.info(
                    f"[TurnJournal] Broker reconciliation cleared for session '{session_id}': {reconciliation_evidence}"
                )

    def recover_pending_journals(self, session_id: Optional[str] = None) -> Dict[str, Any]:
        """
        Scan journal for uncompleted turns and orphaned tool calls.
        Enforces fail-closed broker reconciliation lock for unconfirmed financial actions.
        """
        with self._lock:
            with self._connection_scope() as conn:
                query = "SELECT DISTINCT turn_id, session_id FROM journal_entries WHERE 1=1"
                params: List[Any] = []
                if session_id:
                    query += " AND session_id = ?"
                    params.append(session_id)

                rows = conn.execute(query, params).fetchall()

                unreconciled_turns: List[str] = []
                orphaned_mutations: List[Dict[str, Any]] = []
                synthetic_resolutions: List[Dict[str, Any]] = []
                broker_reconciliation_required = False

                for r in rows:
                    t_id, s_id = r["turn_id"], r["session_id"]
                    entries_cur = conn.execute(
                        "SELECT * FROM journal_entries WHERE turn_id = ? AND session_id = ? ORDER BY sequence_num ASC",
                        (t_id, s_id),
                    )
                    entries = entries_cur.fetchall()

                    event_types = [e["event_type"] for e in entries]
                    has_start = "TURN_STARTED" in event_types
                    has_completed = "TURN_COMPLETED" in event_types

                    # Inspect dispatch vs completed calls and prior crash recovery markers
                    dispatched: Dict[str, Dict[str, Any]] = {}
                    completed_ids = set()
                    has_recovery_marker = False
                    has_non_recovery_interrupt = False

                    for e in entries:
                        ev_type = e["event_type"]
                        try:
                            payload = json.loads(e["payload"])
                        except Exception:
                            payload = {}

                        if ev_type == "TOOL_DISPATCHED":
                            cid = payload.get("call_id")
                            if cid:
                                dispatched[cid] = payload
                        elif ev_type == "TOOL_COMPLETED":
                            cid = payload.get("call_id")
                            if cid:
                                completed_ids.add(cid)
                        elif ev_type == "TURN_INTERRUPTED":
                            if payload.get("reason") == "process_restart_crash_recovery":
                                has_recovery_marker = True
                            else:
                                has_non_recovery_interrupt = True

                    has_terminal_end = has_completed or has_recovery_marker
                    orphaned = {cid: data for cid, data in dispatched.items() if cid not in completed_ids}

                    if not has_terminal_end and (has_start or bool(orphaned) or has_non_recovery_interrupt):
                        unreconciled_turns.append(t_id)

                        # Identify orphaned calls
                        for cid, data in orphaned.items():
                            raw_tname = str(data.get("tool_name", "") or "")
                            raw_targs = data.get("tool_args", {})
                            eff_tname, _ = unwrap_deferred_tool_call(raw_tname, raw_targs)
                            if eff_tname in FINANCIAL_MUTATION_TOOLS:
                                broker_reconciliation_required = True
                                orphaned_mutations.append(
                                    {
                                        "turn_id": t_id,
                                        "session_id": s_id,
                                        "call_id": cid,
                                        "tool_name": eff_tname,
                                        "args": raw_targs,
                                    }
                                )
                                # Set persistent reconciliation lock
                                conn.execute(
                                    """
                                    INSERT INTO reconciliation_locks (session_id, reason, active, created_at)
                                    VALUES (?, ?, 1, ?)
                                    ON CONFLICT(session_id) DO UPDATE SET active = 1, reason = excluded.reason
                                    """,
                                    (
                                        s_id,
                                        f"Orphaned financial tool '{eff_tname}' in turn '{t_id}' detected during crash recovery",
                                        time.time(),
                                    ),
                                )
                                logger.critical(
                                    f"[TurnJournal] CRITICAL: In-flight financial mutation '{eff_tname}' (call_id='{cid}') "
                                    f"in turn '{t_id}' interrupted before completion! Broker reconciliation required."
                                )
                            else:
                                # Idempotent or read tool - synthesize safe interrupted conclusion
                                synthetic_resolutions.append(
                                    {
                                        "turn_id": t_id,
                                        "session_id": s_id,
                                        "call_id": cid,
                                        "tool_name": eff_tname,
                                        "resolution": "interrupted_by_restart",
                                    }
                                )

                        # Mark turn interrupted to prevent infinite recovery loops
                        seq = self._next_sequence(t_id, conn=conn)
                        now_ts = time.time()
                        conn.execute(
                            """
                            INSERT INTO journal_entries (turn_id, session_id, sequence_num, event_type, payload, created_at)
                            VALUES (?, ?, ?, 'TURN_INTERRUPTED', ?, ?)
                            """,
                            (
                                t_id,
                                s_id,
                                seq,
                                json.dumps(
                                    {"reason": "process_restart_crash_recovery", "orphaned_count": len(orphaned)}
                                ),
                                now_ts,
                            ),
                        )

                conn.commit()
                return {
                    "unreconciled_turns": unreconciled_turns,
                    "broker_reconciliation_required": broker_reconciliation_required,
                    "orphaned_mutations": orphaned_mutations,
                    "synthetic_resolutions": synthetic_resolutions,
                }

    def close(self) -> None:
        """Close any cached database connection cleanly."""
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                except Exception as exc:
                    logger.debug("TurnJournal SQLite close skipped: %s", exc)
                self._conn = None


_GLOBAL_JOURNAL: Optional[TurnJournal] = None
_GLOBAL_JOURNAL_LOCK = threading.Lock()


def get_turn_journal(db_path: Optional[str | Path] = None) -> TurnJournal:
    """Get or initialize process singleton TurnJournal."""
    global _GLOBAL_JOURNAL
    target_path = (
        ":memory:" if str(db_path) == ":memory:" else str(_default_journal_path() if db_path is None else Path(db_path))
    )
    with _GLOBAL_JOURNAL_LOCK:
        if _GLOBAL_JOURNAL is None or _GLOBAL_JOURNAL.db_path != target_path:
            if _GLOBAL_JOURNAL is not None:
                _GLOBAL_JOURNAL.close()
            _GLOBAL_JOURNAL = TurnJournal(db_path=target_path)
        return _GLOBAL_JOURNAL


def close_turn_journal() -> None:
    """Close and clear the process singleton TurnJournal."""
    global _GLOBAL_JOURNAL
    with _GLOBAL_JOURNAL_LOCK:
        if _GLOBAL_JOURNAL is not None:
            _GLOBAL_JOURNAL.close()
            _GLOBAL_JOURNAL = None
