# ==============================================================================
# File: application/agent/harness/turn_journal.py
# ==============================================================================

"""
Event-Sourced Turn Journal & Anti-Orphan Crash Recovery.
Persists turn transitions, tool dispatches, and reconciliation locks through
`TurnJournalStorePort` (canonical SQLAlchemy SQLite/PostgreSQL backend).
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
import threading
import time
from typing import Any, Dict, FrozenSet, List, Optional

from monika.application.bootstrap import resolve_port
from monika.core.security.tool_classification import unwrap_deferred_tool_call
from monika.domain.ports.runtime_stores_port import TurnJournalStorePort

logger = logging.getLogger("TradingAgent.Harness.TurnJournal")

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


class TurnJournal:
    """Append-only event journal for agent turns and tool dispatches backed by TurnJournalStorePort."""

    def __init__(
        self,
        db_path: Optional[str | Path] = None,
        store: Optional[TurnJournalStorePort] = None,
    ) -> None:
        self._explicit_store = store
        if db_path is None:
            self.db_path: Optional[str] = None
        elif str(db_path) == ":memory:":
            self.db_path = ":memory:"
        else:
            p = Path(db_path)
            p.parent.mkdir(parents=True, exist_ok=True)
            self.db_path = str(p)
        self._is_memory = self.db_path == ":memory:"
        self._lock = threading.Lock()
        self._seq_counters: Dict[str, int] = {}
        self._init_db()

    def _get_store(self) -> TurnJournalStorePort:
        return resolve_port("turn_journal_store", TurnJournalStorePort, explicit=self._explicit_store)

    def __enter__(self) -> TurnJournal:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def _init_db(self) -> None:
        with self._lock:
            self._get_store().ensure_store(self.db_path)

    def _next_sequence(self, turn_id: str) -> int:
        if turn_id not in self._seq_counters:
            self._seq_counters[turn_id] = self._get_store().get_max_sequence(turn_id, db_path=self.db_path)
        self._seq_counters[turn_id] += 1
        return self._seq_counters[turn_id]

    def record_event(
        self,
        turn_id: str,
        session_id: str,
        event_type: str,
        payload: Dict[str, Any],
    ) -> int:
        now_ts = time.time()
        payload_str = json.dumps(payload, default=str)
        with self._lock:
            seq = self._next_sequence(turn_id)
            self._get_store().append_event(
                turn_id=turn_id,
                session_id=session_id,
                sequence_num=seq,
                event_type=event_type,
                payload_json=payload_str,
                created_at=now_ts,
                db_path=self.db_path,
            )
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
        with self._lock:
            return self._get_store().is_reconciliation_required(session_id, db_path=self.db_path)

    def mark_broker_reconciliation_required(self, session_id: str, reason: str) -> None:
        with self._lock:
            self._get_store().mark_reconciliation_required(
                session_id, reason, created_at=time.time(), db_path=self.db_path
            )
            logger.critical(f"[TurnJournal] Broker reconciliation lock set for '{session_id}': {reason}")

    def clear_broker_reconciliation(self, session_id: str, reconciliation_evidence: str) -> None:
        with self._lock:
            self._get_store().clear_reconciliation_lock(
                session_id,
                db_path=self.db_path,
                evidence=reconciliation_evidence,
                cleared_at=time.time(),
            )
            logger.info(
                f"[TurnJournal] Broker reconciliation cleared for session '{session_id}': {reconciliation_evidence}"
            )

    def get_turn_entries(self, turn_id: str, session_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """Return ordered recorded events for `turn_id`."""
        with self._lock:
            return self._get_store().list_turn_entries(turn_id, session_id=session_id, db_path=self.db_path)

    def recover_pending_journals(self, session_id: Optional[str] = None) -> Dict[str, Any]:
        """Scan journal for uncompleted turns and enforce fail-closed broker reconciliation locks."""
        with self._lock:
            store = self._get_store()
            turns = store.list_incomplete_turns(session_id=session_id, db_path=self.db_path)

            unreconciled_turns: List[str] = []
            orphaned_mutations: List[Dict[str, Any]] = []
            synthetic_resolutions: List[Dict[str, Any]] = []
            broker_reconciliation_required = False
            pending_interrupts: List[tuple[str, str, int, str, float]] = []
            pending_locks: List[tuple[str, str, float]] = []

            for t_id, s_id in turns:
                entries = store.list_turn_entries(t_id, session_id=s_id, db_path=self.db_path)
                event_types = [e["event_type"] for e in entries]
                has_start = "TURN_STARTED" in event_types
                has_completed = "TURN_COMPLETED" in event_types

                dispatched: Dict[str, Dict[str, Any]] = {}
                completed_ids: set[str] = set()
                has_recovery_marker = False
                has_non_recovery_interrupt = False

                for e in entries:
                    ev_type = str(e["event_type"])
                    try:
                        payload = json.loads(str(e["payload"]))
                    except Exception:
                        payload = {}

                    if ev_type == "TOOL_DISPATCHED":
                        cid = payload.get("call_id")
                        if cid:
                            dispatched[str(cid)] = payload
                    elif ev_type == "TOOL_COMPLETED":
                        cid = payload.get("call_id")
                        if cid:
                            completed_ids.add(str(cid))
                    elif ev_type == "TURN_INTERRUPTED":
                        if payload.get("reason") == "process_restart_crash_recovery":
                            has_recovery_marker = True
                        else:
                            has_non_recovery_interrupt = True

                has_terminal_end = has_completed or has_recovery_marker
                orphaned = {cid: data for cid, data in dispatched.items() if cid not in completed_ids}

                if not has_terminal_end and (has_start or bool(orphaned) or has_non_recovery_interrupt):
                    unreconciled_turns.append(t_id)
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
                            pending_locks.append(
                                (
                                    s_id,
                                    f"Orphaned financial tool '{eff_tname}' in turn '{t_id}' detected during crash recovery",
                                    time.time(),
                                )
                            )
                            logger.critical(
                                f"[TurnJournal] CRITICAL: In-flight financial mutation '{eff_tname}' (call_id='{cid}') "
                                f"in turn '{t_id}' interrupted before completion! Broker reconciliation required."
                            )
                        else:
                            synthetic_resolutions.append(
                                {
                                    "turn_id": t_id,
                                    "session_id": s_id,
                                    "call_id": cid,
                                    "tool_name": eff_tname,
                                    "resolution": "interrupted_by_restart",
                                }
                            )

                    seq = self._next_sequence(t_id)
                    pending_interrupts.append(
                        (
                            t_id,
                            s_id,
                            seq,
                            json.dumps({"reason": "process_restart_crash_recovery", "orphaned_count": len(orphaned)}),
                            time.time(),
                        )
                    )

            if pending_interrupts or pending_locks:
                store.mark_turns_interrupted(pending_interrupts, pending_locks, db_path=self.db_path)

            return {
                "unreconciled_turns": unreconciled_turns,
                "broker_reconciliation_required": broker_reconciliation_required,
                "orphaned_mutations": orphaned_mutations,
                "synthetic_resolutions": synthetic_resolutions,
            }

    async def arecord_event(
        self,
        turn_id: str,
        session_id: str,
        event_type: str,
        payload: Dict[str, Any],
    ) -> int:
        return await asyncio.to_thread(self.record_event, turn_id, session_id, event_type, payload)

    async def arecord_turn_started(self, turn_id: str, session_id: str, iteration: int, user_prompt: str = "") -> int:
        return await asyncio.to_thread(self.record_turn_started, turn_id, session_id, iteration, user_prompt)

    async def arecord_tool_dispatched(
        self, turn_id: str, session_id: str, call_id: str, tool_name: str, tool_args: Dict[str, Any]
    ) -> int:
        return await asyncio.to_thread(self.record_tool_dispatched, turn_id, session_id, call_id, tool_name, tool_args)

    async def arecord_tool_completed(
        self, turn_id: str, session_id: str, call_id: str, tool_name: str, is_error: bool, result_preview: Any
    ) -> int:
        return await asyncio.to_thread(
            self.record_tool_completed, turn_id, session_id, call_id, tool_name, is_error, result_preview
        )

    async def arecord_turn_completed(self, turn_id: str, session_id: str, iteration: int, success: bool) -> int:
        return await asyncio.to_thread(self.record_turn_completed, turn_id, session_id, iteration, success)

    async def ais_broker_reconciliation_required(self, session_id: str) -> bool:
        return await asyncio.to_thread(self.is_broker_reconciliation_required, session_id)

    async def amark_broker_reconciliation_required(self, session_id: str, reason: str) -> None:
        await asyncio.to_thread(self.mark_broker_reconciliation_required, session_id, reason)

    async def aclear_broker_reconciliation(self, session_id: str, reconciliation_evidence: str) -> None:
        await asyncio.to_thread(self.clear_broker_reconciliation, session_id, reconciliation_evidence)

    async def arecover_pending_journals(self, session_id: Optional[str] = None) -> Dict[str, Any]:
        return await asyncio.to_thread(self.recover_pending_journals, session_id)

    def close(self) -> None:
        with self._lock:
            try:
                self._get_store().close(db_path=self.db_path)
            except Exception as exc:
                logger.debug("TurnJournal store close skipped: %s", exc)


_GLOBAL_JOURNAL: Optional[TurnJournal] = None
_GLOBAL_JOURNAL_LOCK = threading.Lock()


def get_turn_journal(db_path: Optional[str | Path] = None) -> TurnJournal:
    global _GLOBAL_JOURNAL
    target_path = None if db_path is None else (":memory:" if str(db_path) == ":memory:" else str(Path(db_path)))
    with _GLOBAL_JOURNAL_LOCK:
        if _GLOBAL_JOURNAL is None or _GLOBAL_JOURNAL.db_path != target_path:
            if _GLOBAL_JOURNAL is not None:
                _GLOBAL_JOURNAL.close()
            _GLOBAL_JOURNAL = TurnJournal(db_path=target_path)
        return _GLOBAL_JOURNAL


def close_turn_journal() -> None:
    global _GLOBAL_JOURNAL
    with _GLOBAL_JOURNAL_LOCK:
        if _GLOBAL_JOURNAL is not None:
            _GLOBAL_JOURNAL.close()
            _GLOBAL_JOURNAL = None
