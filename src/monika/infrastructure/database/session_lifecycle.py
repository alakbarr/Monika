# ==============================================================================
# File: infrastructure/database/session_lifecycle.py
# ==============================================================================

"""
Session Lifecycle, Lineage Tracking & Portable State Portability Engine.
Operates cleanly over SessionDbWal (`session_wal_entries`) on SQLite and PostgreSQL.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import logging
import re
import time
from typing import Any, Dict, List, Optional
import uuid

from monika.infrastructure.database.session_db_wal import SessionDbWal

logger = logging.getLogger("TradingAgent.Database.SessionLifecycle")

EXPORT_SCHEMA_VERSION = "1.0.0"


@dataclass
class SessionExportBundle:
    schema_version: str = EXPORT_SCHEMA_VERSION
    exported_at: float = field(default_factory=time.time)
    session: Dict[str, Any] = field(default_factory=dict)
    messages: List[Dict[str, Any]] = field(default_factory=list)
    tool_records: List[Dict[str, Any]] = field(default_factory=list)


def derive_session_title(messages: List[Dict[str, Any]]) -> str:
    """Derive a concise session title from the first meaningful user message."""
    for msg in messages:
        if msg.get("role") == "user":
            content = msg.get("content", "").strip()
            cleaned = re.sub(r"^/[a-zA-Z0-9_\-]+\s*", "", content).strip()
            first_line = cleaned.split("\n")[0].strip()
            first_line = re.sub(r"^[#*>\-\s]+", "", first_line)
            if first_line:
                return (first_line[:47] + "...") if len(first_line) > 50 else first_line
    return "New Agent Session"


class SessionLifecycleManager:
    """Manages session branching, lineage, soft-rewind, and JSON portability."""

    def __init__(self, db: SessionDbWal) -> None:
        self.db = db

    def fork_session(
        self,
        source_session_id: str,
        up_to_turn: Optional[int] = None,
        new_session_id: Optional[str] = None,
        title: Optional[str] = None,
    ) -> str:
        source_sess = self.db.get_session(source_session_id)
        if not source_sess:
            raise ValueError(f"Source session '{source_session_id}' not found.")

        target_id = new_session_id or f"fork_{uuid.uuid4().hex[:12]}"
        root_id = source_sess.get("root_session_id") or source_session_id

        all_messages = self.db.get_messages(source_session_id)
        forked_messages = (
            [m for m in all_messages if m.get("turn_ordinal", 0) <= up_to_turn]
            if up_to_turn is not None
            else all_messages
        )

        new_title = title or f"Fork: {source_sess.get('title', 'Session')}"
        meta = json.loads(source_sess.get("metadata_json") or "{}")
        meta["forked_from"] = source_session_id
        meta["forked_at_turn"] = up_to_turn

        self.db.create_or_touch_session(
            session_id=target_id,
            title=new_title,
            metadata=meta,
            parent_session_id=source_session_id,
            root_session_id=root_id,
            end_reason=None,
        )

        for m in forked_messages:
            self.db.append_message(
                session_id=target_id,
                role=m["role"],
                content=m["content"],
                turn_ordinal=m.get("turn_ordinal", 1),
                carrier_marker=m.get("carrier_marker"),
                created_at=m.get("created_at", time.time()),
            )

        tools = self.db.get_tool_records(source_session_id)
        if up_to_turn is not None:
            tools = [t for t in tools if t.get("turn_ordinal", 0) <= up_to_turn]

        for t in tools:
            self.db.record_tool_execution(
                session_id=target_id,
                turn_ordinal=t["turn_ordinal"],
                tool_name=t["tool_name"],
                arguments=t.get("arguments_json") or "{}",
                output=t.get("output_text") or "",
                is_error=bool(t.get("is_error", 0)),
                has_side_effects=bool(t.get("has_side_effects", 0)),
                created_at=t.get("created_at", time.time()),
            )

        logger.info(
            f"[SessionLifecycle] Forked session '{source_session_id}' -> '{target_id}' ({len(forked_messages)} msgs)"
        )
        return target_id

    def get_session_lineage(self, session_id: str) -> List[Dict[str, Any]]:
        lineage: List[Dict[str, Any]] = []
        curr_id: Optional[str] = session_id
        visited: set[str] = set()
        while curr_id and curr_id not in visited:
            visited.add(curr_id)
            sess = self.db.get_session(curr_id)
            if not sess:
                break
            lineage.append(
                {
                    "session_id": sess["session_id"],
                    "title": sess.get("title"),
                    "parent_session_id": sess.get("parent_session_id"),
                    "root_session_id": sess.get("root_session_id"),
                    "created_at": sess.get("created_at"),
                    "end_reason": sess.get("end_reason"),
                }
            )
            curr_id = sess.get("parent_session_id")
        return lineage

    def mark_session_closed(self, session_id: str, reason: str = "user_exit") -> None:
        self.db.update_session_metadata(session_id, end_reason=reason)

    def rewind_session(
        self,
        session_id: str,
        target_turn: int,
        preserve_carrier: bool = True,
    ) -> int:
        sess = self.db.get_session(session_id)
        if not sess:
            raise ValueError(f"Session '{session_id}' not found.")

        all_msgs = self.db.get_messages(session_id, active_only=False)
        rewound_carrier = None
        for m in all_msgs:
            if m.get("turn_ordinal", 0) > target_turn and m.get("carrier_marker"):
                rewound_carrier = m.get("carrier_marker")

        deactivated_count = self.db.deactivate_turns_above(session_id, target_turn)
        meta = json.loads(sess.get("metadata_json") or "{}")
        rewind_history = meta.get("rewind_history", [])
        rewind_history.append(
            {
                "target_turn": target_turn,
                "deactivated_count": deactivated_count,
                "rewound_carrier": rewound_carrier,
                "timestamp": time.time(),
            }
        )
        meta["rewind_history"] = rewind_history
        meta["last_active_turn"] = target_turn
        self.db.update_session_metadata(session_id, metadata_json=json.dumps(meta))

        logger.info(
            f"[SessionLifecycle] Soft-rewound session '{session_id}' to turn {target_turn} "
            f"({deactivated_count} messages deactivated)."
        )
        return deactivated_count

    def export_session_json(self, session_id: str) -> Dict[str, Any]:
        sess = self.db.get_session(session_id)
        if not sess:
            raise ValueError(f"Session '{session_id}' not found.")
        messages = self.db.get_messages(session_id)
        tools = self.db.get_tool_records(session_id)
        return asdict(
            SessionExportBundle(
                schema_version=EXPORT_SCHEMA_VERSION,
                exported_at=time.time(),
                session=sess,
                messages=messages,
                tool_records=tools,
            )
        )

    def import_session_json(
        self,
        data: Dict[str, Any],
        override_session_id: Optional[str] = None,
    ) -> str:
        if data.get("schema_version") != EXPORT_SCHEMA_VERSION:
            logger.warning(
                f"[SessionLifecycle] Importing bundle with schema version {data.get('schema_version')} "
                f"(expected {EXPORT_SCHEMA_VERSION}). Proceeding with best-effort parsing."
            )

        raw_session = data.get("session") or {}
        raw_messages = data.get("messages") or []
        raw_tools = data.get("tool_records") or []

        imported_id = override_session_id or raw_session.get("session_id") or f"import_{uuid.uuid4().hex[:12]}"
        metadata = raw_session.get("metadata_json")
        if isinstance(metadata, str):
            try:
                metadata_dict = json.loads(metadata)
            except Exception:
                metadata_dict = {}
        else:
            metadata_dict = metadata or {}

        self.db.create_or_touch_session(
            session_id=imported_id,
            title=raw_session.get("title") or derive_session_title(raw_messages),
            metadata=metadata_dict,
            parent_session_id=raw_session.get("parent_session_id"),
            root_session_id=raw_session.get("root_session_id") or imported_id,
            end_reason=raw_session.get("end_reason"),
        )

        for m in raw_messages:
            self.db.append_message(
                session_id=imported_id,
                role=m.get("role", "user"),
                content=m.get("content", ""),
                turn_ordinal=m.get("turn_ordinal", 1),
                carrier_marker=m.get("carrier_marker"),
                created_at=m.get("created_at", time.time()),
            )

        for t in raw_tools:
            args = t.get("arguments_json")
            args_json = json.dumps(args) if isinstance(args, dict) else (str(args) if args is not None else "{}")
            self.db.record_tool_execution(
                session_id=imported_id,
                turn_ordinal=t.get("turn_ordinal", 1),
                tool_name=t.get("tool_name", "unknown_tool"),
                arguments=args_json,
                output=t.get("output_text", ""),
                is_error=bool(t.get("is_error", 0)),
                has_side_effects=bool(t.get("has_side_effects", 0)),
                created_at=t.get("created_at", time.time()),
            )

        logger.info(f"[SessionLifecycle] Successfully imported session '{imported_id}' ({len(raw_messages)} msgs)")
        return imported_id


__all__ = [
    "EXPORT_SCHEMA_VERSION",
    "SessionExportBundle",
    "SessionLifecycleManager",
    "derive_session_title",
]
