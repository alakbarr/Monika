"""Session surface maintaining an append-only event log and KV-cache-preserving active nodes.

Provides the core KV-cache-preserving session surface architecture:
- Append-only event log with active node pointers.
- Strictly validated rewrite assertions for system prompts and tool results.
- Efficient incremental derivation of model messages.
- Stable projections for system prompt updates, runtime context reminders, and throttled time.
"""

from __future__ import annotations

import asyncio
import copy
from dataclasses import dataclass, field
from datetime import UTC, datetime
import hashlib
import json
import os
from pathlib import Path
import sys
from typing import Any, Literal, TypedDict

from pydantic import BaseModel, Field

SurfaceEventType = Literal[
    "system/message",
    "developer/message",
    "user/message",
    "assistant/message",
    "tool/result",
    "assistant/attempt",
    "tool/call",
    "turn/start",
    "turn/end",
    "step/start",
    "step/end",
    "compaction/prune",
    "compaction/summary",
]

SURFACE_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "system/message",
        "developer/message",
        "user/message",
        "assistant/message",
        "tool/result",
    }
)


class ReplaceOp(TypedDict):
    op: Literal["replace"]
    start_seq: int
    end_seq: int


SurfaceOp = Literal["append"] | ReplaceOp


def deep_freeze_message(msg: dict[str, Any]) -> dict[str, Any]:
    """Return a deep-copied message dict so caller mutations cannot corrupt stored surface messages."""
    return copy.deepcopy(msg)


@dataclass(frozen=True, slots=True)
class SurfaceEvent:
    seq: int
    event_type: SurfaceEventType
    message: dict[str, Any] | None
    surface_op: str | dict[str, Any] | None
    source_event_seqs: tuple[int, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)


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
    ]
    surface_op: Literal["append", "compact", "offload", "repair"] = "append"
    source_event_seqs: list[int] = Field(default_factory=list)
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


def _append_jsonl_sync(path: Path, lines: list[str]) -> list[int]:
    """Synchronously append JSONL lines with O_CREAT|O_WRONLY|O_APPEND, 0o600, and fsync."""
    flags = os.O_CREAT | os.O_WRONLY | os.O_APPEND
    fd = os.open(str(path), flags, 0o600)
    offsets: list[int] = []
    try:
        if sys.platform != "win32":
            try:
                os.chmod(path, 0o600)
            except OSError:
                import logging as _logging

                _logging.getLogger("monika.suppressed").debug("suppressed")
        for line in lines:
            offset = os.lseek(fd, 0, os.SEEK_END)
            offsets.append(offset)
            data = (line + "\n").encode("utf-8")
            os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    return offsets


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
            except Exception:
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


class SessionSurface:
    """Append-only session surface with KV-cache-preserving active node list."""

    def __init__(
        self,
        session_id: str | None = None,
        epoch: int = 1,
        persist_dir: Path | None = None,
    ) -> None:
        self.session_id = session_id
        self.epoch = epoch
        self.persist_dir = persist_dir
        self._pending_disk_events: list[SessionEvent] = []
        self._log: list[SurfaceEvent] = []
        self._nodes: list[int] = []
        self._event_by_seq: dict[int, SurfaceEvent] = {}
        self.replace_generation: int = 0
        self.content_generation: int = 0
        self._cached_messages: list[dict[str, Any]] = []
        self._cached_content_generation: int = -1
        self._cached_derived_count: int = 0
        self._cached_prefix_hash: str | None = None
        self._cached_prefix_hash_generation: int = -1
        self._cached_prefix_hash_node_count: int = -1

    @property
    def prefix_hash(self) -> str:
        """Cached SHA-256 hash of derived messages, updated on surface edits."""
        if (
            self._cached_prefix_hash is not None
            and self._cached_prefix_hash_generation == self.content_generation
            and self._cached_prefix_hash_node_count == len(self._nodes)
        ):
            return self._cached_prefix_hash
        import json

        payload = json.dumps(self.derive_messages(include_system=True), sort_keys=True, default=str)
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        self._cached_prefix_hash = digest
        self._cached_prefix_hash_generation = self.content_generation
        self._cached_prefix_hash_node_count = len(self._nodes)
        return digest

    @property
    def log(self) -> list[SurfaceEvent]:
        return list(self._log)

    @property
    def nodes(self) -> list[int]:
        return list(self._nodes)

    _EVENT_KIND_MAP: dict[
        str,
        Literal[
            "request_header",
            "user_delta",
            "assistant_msg",
            "tool_call",
            "tool_result",
            "compaction_summary",
            "image_offload",
            "turn_end",
        ],
    ] = {
        "system/message": "request_header",
        "developer/message": "request_header",
        "user/message": "user_delta",
        "assistant/message": "assistant_msg",
        "assistant/attempt": "assistant_msg",
        "tool/call": "tool_call",
        "tool/result": "tool_result",
        "compaction/summary": "compaction_summary",
        "compaction/prune": "compaction_summary",
        "turn/end": "turn_end",
    }

    def _record_for_disk(self, event: SurfaceEvent) -> None:
        if not self.session_id:
            return
        kind = self._EVENT_KIND_MAP.get(event.event_type)
        if kind is None:
            return
        turn_id = str(event.metadata.get("turn_id") or event.metadata.get("turn") or "turn_0")
        step_id = str(event.metadata.get("step_id") or event.metadata.get("step") or "step_0")
        op: Literal["append", "compact", "offload", "repair"] = "append"
        if event.event_type.startswith("compaction/"):
            op = "compact"
        raw_payload: dict[str, Any] = {
            "event_type": event.event_type,
            "message": event.message,
            "metadata": event.metadata,
        }
        redacted = _redact_payload(raw_payload)
        self._pending_disk_events.append(
            SessionEvent(
                seq=event.seq,
                epoch=self.epoch,
                session_id=self.session_id,
                turn_id=turn_id,
                step_id=step_id,
                kind=kind,
                surface_op=op,
                source_event_seqs=list(event.source_event_seqs),
                payload=redacted if isinstance(redacted, dict) else {"data": redacted},
            )
        )

    async def flush_to_disk(self, index_in_db: bool = False) -> list[tuple[SessionEvent, int]]:
        """Flush buffered SessionEvents to JSONL atomically via per-session asyncio.Lock + fsync."""
        if not self.session_id or not self._pending_disk_events:
            return []
        batch = list(self._pending_disk_events)
        self._pending_disk_events.clear()
        lines = [ev.model_dump_json() for ev in batch]
        path = _resolve_session_jsonl_path(self.session_id, persist_dir=self.persist_dir)
        lock = _get_session_lock(self.session_id)
        async with lock:
            offsets = await asyncio.to_thread(_append_jsonl_sync, path, lines)

        pairs = list(zip(batch, offsets))
        if index_in_db and pairs:
            try:
                from monika.application.bootstrap import resolve_port
                from monika.domain.ports.agent_runtime_store_port import AgentRuntimeStorePort

                entries = [
                    {
                        "session_id": ev.session_id,
                        "seq": ev.seq,
                        "turn_id": ev.turn_id,
                        "byte_offset": off,
                        "epoch": ev.epoch,
                        "kind": ev.kind,
                    }
                    for ev, off in pairs
                ]
                await resolve_port("agent_runtime_store", AgentRuntimeStorePort).record_session_stream_index_batch(
                    entries
                )
            except Exception:
                import logging as _logging

                _logging.getLogger("monika.suppressed").debug("suppressed")
        return pairs

    def get_event(self, seq: int) -> SurfaceEvent | None:
        return self._event_by_seq.get(seq)

    def append_event(
        self,
        event_type: SurfaceEventType,
        message: dict[str, Any] | None = None,
        surface_op: str | dict[str, Any] | None = "append",
        source_event_seqs: tuple[int, ...] = (),
        metadata: dict[str, Any] | None = None,
    ) -> SurfaceEvent:
        seq = len(self._log) + 1
        frozen_msg = deep_freeze_message(message) if message is not None else None
        meta = dict(metadata) if metadata is not None else {}

        # Non-surface events never enter active nodes and carry surface_op=None
        if event_type not in SURFACE_EVENT_TYPES:
            event = SurfaceEvent(
                seq=seq,
                event_type=event_type,
                message=frozen_msg,
                surface_op=None,
                source_event_seqs=source_event_seqs,
                metadata=meta,
            )
            self._log.append(event)
            self._event_by_seq[seq] = event
            self._record_for_disk(event)
            return event

        if surface_op == "append" or surface_op is None:
            event = SurfaceEvent(
                seq=seq,
                event_type=event_type,
                message=frozen_msg,
                surface_op="append",
                source_event_seqs=source_event_seqs,
                metadata=meta,
            )
            self._log.append(event)
            self._event_by_seq[seq] = event
            self._nodes.append(seq)
            self._record_for_disk(event)
            return event

        if isinstance(surface_op, dict) and surface_op.get("op") == "replace":
            start_seq_val = surface_op.get("start_seq")
            end_seq_val = surface_op.get("end_seq")
            if not isinstance(start_seq_val, int) or not isinstance(end_seq_val, int):
                raise ValueError("Replace operation must define integer start_seq and end_seq.")

            if start_seq_val not in self._nodes:
                raise ValueError(f"start_seq {start_seq_val} is not an active surface node.")
            if end_seq_val not in self._nodes:
                raise ValueError(f"end_seq {end_seq_val} is not an active surface node.")

            start_idx = self._nodes.index(start_seq_val)
            end_idx = self._nodes.index(end_seq_val)
            if start_idx > end_idx:
                raise ValueError(
                    f"Invalid replace range: start_seq {start_seq_val} appears after end_seq {end_seq_val}."
                )

            # Enforce assert_system_head_rewrite:
            # if nodes[0] is a system/message, any replace covering nodes[0] MUST be a system/message
            # replacing nodes[0] alone (start_seq == end_seq == nodes[0]).
            node_0_seq = self._nodes[0]
            node_0_event = self._event_by_seq[node_0_seq]
            if node_0_event.event_type == "system/message":
                if start_idx == 0:
                    if event_type != "system/message":
                        raise ValueError(
                            f"Invalid surface rewrite: node 0 is a system/message and cannot be replaced by '{event_type}'."
                        )
                    if start_seq_val != node_0_seq or end_seq_val != node_0_seq:
                        raise ValueError(
                            "Invalid surface rewrite: system/message head replace must replace node 0 alone (start_seq == end_seq == nodes[0])."
                        )

            # Enforce assert_tool_result_rewrite:
            # if event_type == "tool/result" with op == "replace", it must replace a single tool/result node (start_seq == end_seq).
            if event_type == "tool/result":
                if start_seq_val != end_seq_val:
                    raise ValueError(
                        "Invalid surface rewrite: tool/result replacement must target a single node (start_seq == end_seq)."
                    )
                target_event = self._event_by_seq[start_seq_val]
                if target_event.event_type != "tool/result":
                    raise ValueError(
                        f"Invalid surface rewrite: tool/result cannot replace a node of type '{target_event.event_type}'."
                    )

            event = SurfaceEvent(
                seq=seq,
                event_type=event_type,
                message=frozen_msg,
                surface_op=surface_op,
                source_event_seqs=source_event_seqs,
                metadata=meta,
            )
            self._log.append(event)
            self._event_by_seq[seq] = event
            self._nodes[start_idx : end_idx + 1] = [seq]
            self.replace_generation += 1
            self.content_generation += 1
            self._record_for_disk(event)
            return event

        raise ValueError(f"Unsupported surface_op: {surface_op}")

    def derive_messages(self, include_system: bool = False) -> list[dict[str, Any]]:
        """Incrementally derive model-visible messages in O(new nodes) when content_generation hasn't changed."""
        if self.content_generation != self._cached_content_generation:
            self._cached_messages = []
            for node_seq in self._nodes:
                ev = self._event_by_seq[node_seq]
                if ev.message is not None:
                    self._cached_messages.append(ev.message)
            self._cached_content_generation = self.content_generation
            self._cached_derived_count = len(self._nodes)
        else:
            if len(self._nodes) > self._cached_derived_count:
                for node_seq in self._nodes[self._cached_derived_count :]:
                    ev = self._event_by_seq[node_seq]
                    if ev.message is not None:
                        self._cached_messages.append(ev.message)
                self._cached_derived_count = len(self._nodes)

        out: list[dict[str, Any]] = []
        for msg in self._cached_messages:
            if not include_system and msg.get("role") == "system":
                continue
            out.append(copy.deepcopy(msg))
        return out

    def replace_non_system_messages(
        self,
        messages: list[dict[str, Any]],
        *,
        event_type: SurfaceEventType = "compaction/summary",
        metadata: dict[str, Any] | None = None,
    ) -> None:
        """Replace non-system surface nodes atomically with compacted history preserving node 0."""
        non_sys = [dict(m) for m in messages if isinstance(m, dict) and m.get("role") != "system"]
        replace_meta = dict(metadata) if metadata is not None else {}
        if event_type not in SURFACE_EVENT_TYPES:
            replace_meta.setdefault("compaction_kind", event_type)
        if not self._nodes:
            for idx, msg in enumerate(non_sys):
                ev_type = self._map_role_to_event_type(msg.get("role"), fallback="user/message")
                self.append_event(
                    event_type=ev_type,
                    message=msg,
                    surface_op="append",
                    metadata=replace_meta if idx == 0 else metadata,
                )
            return

        node_0_ev = self._event_by_seq.get(self._nodes[0])
        start_idx = (
            1 if (node_0_ev is not None and node_0_ev.event_type in ("system/message", "developer/message")) else 0
        )
        if start_idx >= len(self._nodes):
            return
        if not non_sys:
            return
        start_seq = self._nodes[start_idx]
        end_seq = self._nodes[-1]
        head_event_type = self._map_role_to_event_type(non_sys[0].get("role"), fallback="user/message")
        self.append_event(
            event_type=head_event_type,
            message=non_sys[0],
            surface_op={"op": "replace", "start_seq": start_seq, "end_seq": end_seq},
            metadata=replace_meta,
        )
        for msg in non_sys[1:]:
            self.append_event(
                event_type=self._map_role_to_event_type(msg.get("role"), fallback="user/message"),
                message=msg,
                surface_op="append",
                metadata=metadata,
            )

    @staticmethod
    def _map_role_to_event_type(role: Any, *, fallback: SurfaceEventType = "user/message") -> SurfaceEventType:
        r = str(role or "").lower()
        if r == "assistant":
            return "assistant/message"
        if r == "tool":
            return "tool/result"
        return fallback


class SystemPromptProjection:
    """Manages system/message placement on SessionSurface preserving KV cache prefixes."""

    def __init__(
        self,
        surface: SessionSurface,
        starts_series: bool = False,
        in_history: bool = True,
    ) -> None:
        self.surface = surface
        self.starts_series = starts_series
        self.in_history = in_history

    def update_system_prompt(
        self,
        content: str | dict[str, Any],
        metadata: dict[str, Any] | None = None,
    ) -> SurfaceEvent:
        if isinstance(content, str):
            msg = {"role": "system", "content": content}
        else:
            msg = dict(content)

        active_nodes = self.surface.nodes
        has_node_0 = len(active_nodes) > 0
        if has_node_0:
            node_0_seq = active_nodes[0]
            node_0_ev = self.surface.get_event(node_0_seq)
            is_node_0_system = node_0_ev is not None and node_0_ev.event_type == "system/message"
        else:
            node_0_seq = None
            is_node_0_system = False

        if is_node_0_system and self.in_history and not self.starts_series:
            # Mid-session system prompt update: append at tail to preserve KV cache prefix
            return self.surface.append_event(
                event_type="system/message",
                message=msg,
                surface_op="append",
                metadata=metadata,
            )
        elif is_node_0_system and (self.starts_series or not self.in_history) and node_0_seq is not None:
            # Rewrite Node 0
            return self.surface.append_event(
                event_type="system/message",
                message=msg,
                surface_op={"op": "replace", "start_seq": node_0_seq, "end_seq": node_0_seq},
                metadata=metadata,
            )
        else:
            return self.surface.append_event(
                event_type="system/message",
                message=msg,
                surface_op="append",
                metadata=metadata,
            )


class RuntimeContextProjection:
    """Renders dynamic runtime context sections into a tail user message with SHA-1 deduplication."""

    def __init__(self) -> None:
        self.retained_digest: str | None = None
        self.retained_text: str | None = None
        self._last_replace_generation: int = 0

    def project(self, sections: dict[str, str]) -> dict[str, Any] | None:
        non_empty = {k: v.strip() for k, v in sorted(sections.items()) if v and v.strip()}
        if not non_empty:
            return None

        lines = ['<system-reminder type="runtime-context">']
        for k, v in non_empty.items():
            lines.append(f"<{k}>\n{v}\n</{k}>")
        lines.append("</system-reminder>")
        rendered_text = "\n".join(lines)

        digest = hashlib.sha1(rendered_text.encode("utf-8")).hexdigest()
        if digest == self.retained_digest:
            return None

        self.retained_digest = digest
        self.retained_text = rendered_text
        return {"role": "user", "content": rendered_text}

    def reset_on_compaction(self, replace_generation: int) -> None:
        """Clear retained digest when compaction replaces nodes so next step re-emits context if needed."""
        if replace_generation > self._last_replace_generation:
            self.retained_digest = None
            self.retained_text = None
            self._last_replace_generation = replace_generation


class ThrottledTimeContext:
    """Throttles wall-clock time snapshots to avoid unnecessary KV cache invalidations."""

    def __init__(self, refresh_interval_seconds: float = 600.0) -> None:
        self.refresh_interval_seconds = refresh_interval_seconds
        self.last_injection_ts: float | None = None

    def project(
        self,
        now_ts: float | None = None,
        as_of_iso: str | None = None,
    ) -> dict[str, Any] | None:
        current_ts = datetime.now(UTC).timestamp() if now_ts is None else now_ts
        if self.last_injection_ts is not None and (current_ts - self.last_injection_ts) < self.refresh_interval_seconds:
            return None

        self.last_injection_ts = current_ts
        if as_of_iso is None:
            as_of_iso = datetime.fromtimestamp(current_ts, tz=UTC).isoformat()

        return {
            "role": "user",
            "content": f'<system-reminder type="time-context">Current time: {as_of_iso}</system-reminder>',
        }
