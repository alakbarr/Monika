# ==============================================================================
# File: infrastructure/database/repair_ledger.py
# ==============================================================================

"""Bounded Crash Repair Ledger & Session Integrity Engine backed by ORM `repair_ledger`."""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any, Dict, List, Optional

from sqlalchemy import select

from monika.infrastructure.database.models import RepairLedger as RepairLedgerRow
from monika.infrastructure.database.session_db_wal import SessionDbWal
from monika.infrastructure.database.sync_engine import ensure_tables_sync

logger = logging.getLogger("TradingAgent.Database.RepairLedger")


class RepairLedgerRunner:
    """Manages crash repair diagnostics, automatic state recovery, and persistence audits."""

    def __init__(self, db: SessionDbWal) -> None:
        self.db = db
        ensure_tables_sync(self.db.engine, ("repair_ledger",))

    def record_repair(
        self,
        session_id: Optional[str],
        issue_type: str,
        action_taken: str,
        status: str = "RESOLVED",
        details: Optional[Dict[str, Any]] = None,
    ) -> int:
        now = time.time()
        with self.db.session_factory() as sess:
            row = RepairLedgerRow(
                session_id=session_id,
                issue_type=issue_type,
                action_taken=action_taken,
                status=status,
                details_json=json.dumps(details or {}),
                created_at=now,
            )
            sess.add(row)
            sess.commit()
            return int(row.repair_id or 0)

    def cleanup_stale_lockfiles(self, max_age_seconds: float = 30.0) -> int:
        """Inspect static database lockfile without unlinking it."""
        lock_path = self.db.lock_path
        if lock_path.exists():
            try:
                age = time.time() - lock_path.stat().st_mtime
                if age > max_age_seconds:
                    logger.debug(
                        f"[RepairLedger] Static lockfile '{lock_path}' retained cleanly (age: {age:.1f}s; POSIX-safe)."
                    )
            except Exception as exc:
                logger.debug(f"[RepairLedger] Failed inspecting lockfile '{lock_path}': {exc}")
        return 0

    def detect_and_repair_orphaned_tool_calls(self, session_id: Optional[str] = None) -> int:
        """Repair unclosed assistant tool calls missing corresponding tool output messages."""
        sessions_to_check = [session_id] if session_id else self.db.list_recent_session_ids(limit=50)
        repaired_count = 0

        for s_id in sessions_to_check:
            messages = self.db.get_messages(s_id, active_only=True)
            if not messages:
                continue

            for i, msg in enumerate(messages):
                if msg.get("role") != "assistant":
                    continue
                content = msg.get("content", "")
                tool_ids = self._extract_tool_call_ids(content)
                if not tool_ids:
                    continue

                remaining = messages[i + 1 :]
                provided_ids = set()
                for r_msg in remaining:
                    if r_msg.get("role") == "tool":
                        c_marker = r_msg.get("carrier_marker") or ""
                        for tid in tool_ids:
                            if tid in c_marker or tid in r_msg.get("content", ""):
                                provided_ids.add(tid)
                    elif r_msg.get("role") == "user":
                        break

                missing_ids = [tid for tid in tool_ids if tid not in provided_ids]
                insert_after_row_id = int(msg["row_id"]) if msg.get("row_id") is not None else None
                for missing_id in missing_ids:
                    turn_ordinal = msg.get("turn_ordinal", 1)
                    synthetic_content = json.dumps(
                        {
                            "error": "Execution interrupted or aborted prior to tool completion.",
                            "status": "interrupted",
                            "tool_call_id": missing_id,
                        }
                    )
                    if insert_after_row_id is not None:
                        insert_after_row_id = self.db.insert_message_after(
                            session_id=s_id,
                            after_row_id=insert_after_row_id,
                            role="tool",
                            content=synthetic_content,
                            turn_ordinal=turn_ordinal,
                            carrier_marker=f"tool_response:{missing_id}",
                        )
                    else:
                        self.db.append_message(
                            session_id=s_id,
                            role="tool",
                            content=synthetic_content,
                            turn_ordinal=turn_ordinal,
                            carrier_marker=f"tool_response:{missing_id}",
                        )
                    repaired_count += 1
                    self.record_repair(
                        session_id=s_id,
                        issue_type="ORPHANED_TOOL_CALL",
                        action_taken=f"Injected synthetic tool resolution for '{missing_id}'",
                        status="RESOLVED",
                        details={"session_id": s_id, "tool_call_id": missing_id, "turn": turn_ordinal},
                    )
                    logger.info(
                        f"[RepairLedger] Injected synthetic resolution for orphaned tool call '{missing_id}' in session '{s_id}'."
                    )

        return repaired_count

    def _extract_tool_call_ids(self, text: str) -> List[str]:
        matches = re.findall(r'["\']id["\']:\s*["\'](call_[a-zA-Z0-9_\-]+|toolu_[a-zA-Z0-9_\-]+)["\']', text)
        return list(set(matches))

    def repair_scratchpad_artifacts(self, session_id: Optional[str] = None) -> int:
        """Detect and repair unclosed markdown code fences in persisted messages."""
        repaired_count = 0
        for row_id, sid, content in self.db.find_fence_messages(session_id=session_id):
            if content.count("```") % 2 != 0:
                self.db.update_message_content(row_id, content + "\n```")
                repaired_count += 1
                self.record_repair(
                    session_id=sid,
                    issue_type="CORRUPTED_SCRATCHPAD_FENCE",
                    action_taken=f"Closed trailing code fence on message {row_id}",
                    status="RESOLVED",
                    details={"row_id": row_id},
                )
        return repaired_count

    def run_all_repairs(self) -> Dict[str, Any]:
        stale_locks = self.cleanup_stale_lockfiles()
        orphaned_tools = self.detect_and_repair_orphaned_tool_calls()
        repaired_scratchpads = self.repair_scratchpad_artifacts()
        summary = {
            "stale_locks_cleaned": stale_locks,
            "orphaned_tools_repaired": orphaned_tools,
            "scratchpads_repaired": repaired_scratchpads,
            "total_repairs": stale_locks + orphaned_tools + repaired_scratchpads,
            "timestamp": time.time(),
        }
        logger.info(f"[RepairLedger] Diagnostics completed: {summary}")
        return summary

    def get_repair_history(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self.db.session_factory() as sess:
            rows = (
                sess.execute(select(RepairLedgerRow).order_by(RepairLedgerRow.repair_id.desc()).limit(limit))
                .scalars()
                .all()
            )
            return [
                {
                    "repair_id": int(r.repair_id),
                    "session_id": r.session_id,
                    "issue_type": str(r.issue_type),
                    "action_taken": str(r.action_taken),
                    "status": str(r.status),
                    "details": json.loads(r.details_json or "{}"),
                    "created_at": float(r.created_at),
                }
                for r in rows
            ]


__all__ = ["RepairLedgerRunner"]
