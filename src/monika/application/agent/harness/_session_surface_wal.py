"""Durable JSONL WAL serialization, secret redaction, and crash recovery helpers for SessionSurface."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
import logging
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

logger = logging.getLogger("TradingAgent.Agent.Harness.SessionSurfaceWAL")


class SessionEvent(BaseModel):
    """Durable crash-safe JSONL record for SessionSurface."""

    seq: int
    epoch: int = 1
    session_id: str
    turn_id: str
    step_id: str
    kind: Literal[
        "request_header",
        "user_delta",
        "assistant_msg",
        "tool_call",
        "tool_result",
        "compaction_summary",
        "image_offload",
        "turn_end",
        "branch_meta",
    ]
    surface_op: Literal["append", "compact", "offload", "repair", "branch"] = "append"
    source_event_seqs: list[int] = Field(default_factory=list)
    parent_seq: int | None = None
    branch_id: str = "main"
    created_at_utc: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    payload: dict[str, Any] = Field(default_factory=dict)


def _redact_payload(obj: Any) -> Any:
    """Recursively redact secrets in payload before flushing to disk."""
    from monika.core.security.log_redactor import redact_sensitive_text

    if isinstance(obj, str):
        return redact_sensitive_text(obj)
    if isinstance(obj, dict):
        return {k: _redact_payload(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_redact_payload(v) for v in obj]
    return obj


_SESSION_FILE_LOCKS: dict[str, asyncio.Lock] = {}


def _get_session_lock(session_id: str) -> asyncio.Lock:
    lock = _SESSION_FILE_LOCKS.get(session_id)
    if lock is None:
        lock = asyncio.Lock()
        _SESSION_FILE_LOCKS[session_id] = lock
    return lock


def _resolve_session_jsonl_path(session_id: str, persist_dir: Path | None = None) -> Path:
    from monika.core.paths import get_data_dir

    safe_id = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in session_id)
    base_dir = persist_dir if persist_dir is not None else (get_data_dir() / "sessions")
    base_dir.mkdir(parents=True, exist_ok=True)
    return base_dir / f"{safe_id}.events.jsonl"


def load_valid_events_tolerant(path: Path) -> tuple[list[SessionEvent], int]:
    """Load JSONL SessionEvents from disk, skipping corrupt/truncated crash-tail lines safely."""
    if not path.is_file():
        return [], 0
    events: list[SessionEvent] = []
    corrupt_count = 0
    with open(path, "rb") as fh:
        for line_no, raw_line in enumerate(fh, start=1):
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                events.append(SessionEvent.model_validate_json(line))
            except Exception as exc:
                corrupt_count += 1
                logger.warning(
                    "[SessionSurfaceWAL] Skipping corrupt/truncated WAL line %d in %s: %s",
                    line_no,
                    path,
                    exc,
                )
    return events, corrupt_count


def read_session_events_since(
    session_id: str,
    since_seq: int = 0,
    start_byte_offset: int = 0,
    persist_dir: Path | None = None,
) -> list[SessionEvent]:
    """Read persisted SessionEvent rows from JSONL starting at byte_offset and filtering seq > since_seq."""
    path = _resolve_session_jsonl_path(session_id, persist_dir=persist_dir)
    if not path.is_file():
        return []
    events: list[SessionEvent] = []
    with open(path, "rb") as fh:
        if start_byte_offset > 0:
            fh.seek(start_byte_offset)
        for raw_line in fh:
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                evt = SessionEvent.model_validate_json(line)
            except Exception as exc:
                logger.debug("[SessionSurfaceWAL] Ignoring invalid event line: %s", exc)
                continue
            if evt.seq > since_seq:
                events.append(evt)
    return events


@dataclass(frozen=True, slots=True)
class CrashRepairAction:
    """Deterministic startup repair outcome for an interrupted session."""

    session_id: str
    last_marker: str
    tool_capability: str
    outcome_code: str
    reconciliation_required: bool = False
    retry_recommended: bool = False
    halt_turn: bool = False
    synthetic_tool_result: dict[str, Any] | None = None


def recover_session(
    last_marker: str | None,
    tool_capability: str = "READ",
    session_id: str = "",
    tool_call_id: str = "recovered_call",
) -> CrashRepairAction:
    """Apply the Phase 1 crash-repair decision table deterministically."""
    marker = (last_marker or "").upper().strip()
    cap = (tool_capability or "READ").upper().strip()

    if marker == "INTENT_LOGGED":
        return CrashRepairAction(
            session_id=session_id,
            last_marker=marker,
            tool_capability=cap,
            outcome_code="TOOL_NOT_STARTED",
            reconciliation_required=False,
            retry_recommended=False,
            halt_turn=False,
            synthetic_tool_result={
                "role": "tool",
                "tool_call_id": tool_call_id,
                "content": "[RECOVERY: TOOL_NOT_STARTED] Tool execution did not dispatch before interruption (cancelled=True).",
            },
        )

    if marker == "ABORTED_BEFORE_DISPATCH":
        return CrashRepairAction(
            session_id=session_id,
            last_marker=marker,
            tool_capability=cap,
            outcome_code="ABORTED_BEFORE_DISPATCH",
            reconciliation_required=False,
            retry_recommended=False,
            halt_turn=True,
            synthetic_tool_result={
                "role": "tool",
                "tool_call_id": tool_call_id,
                "content": "[RECOVERY: ABORTED_BEFORE_DISPATCH] Turn halted before dispatch without retry.",
            },
        )

    if marker == "DISPATCHED":
        if cap == "BROKER_WRITE":
            return CrashRepairAction(
                session_id=session_id,
                last_marker=marker,
                tool_capability=cap,
                outcome_code="BROKER_RECONCILIATION_REQUIRED",
                reconciliation_required=True,
                retry_recommended=False,
                halt_turn=True,
                synthetic_tool_result={
                    "role": "tool",
                    "tool_call_id": tool_call_id,
                    "content": (
                        "[RECOVERY: BROKER_RECONCILIATION_REQUIRED] Broker write was dispatched before crash. "
                        "Further trading is blocked until order_reconciler.reconcile_once() resolves state."
                    ),
                },
            )
        return CrashRepairAction(
            session_id=session_id,
            last_marker=marker,
            tool_capability=cap,
            outcome_code="TOOL_OUTCOME_UNKNOWN",
            reconciliation_required=False,
            retry_recommended=(cap == "READ"),
            halt_turn=False,
            synthetic_tool_result={
                "role": "tool",
                "tool_call_id": tool_call_id,
                "content": (
                    f"[RECOVERY: TOOL_OUTCOME_UNKNOWN] Tool ({cap}) was dispatched before crash; "
                    f"retry_recommended={cap == 'READ'}."
                ),
            },
        )

    return CrashRepairAction(
        session_id=session_id,
        last_marker=marker or "CLEAN",
        tool_capability=cap,
        outcome_code="CLEAN",
    )


__all__ = [
    "CrashRepairAction",
    "SessionEvent",
    "_get_session_lock",
    "_redact_payload",
    "_resolve_session_jsonl_path",
    "load_valid_events_tolerant",
    "read_session_events_since",
    "recover_session",
]
