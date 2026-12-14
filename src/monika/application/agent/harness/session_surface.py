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
import logging
import os
from pathlib import Path
import sys
from typing import Any, Literal, TypedDict

from monika.application.agent.harness._session_surface_wal import (
    CrashRepairAction as CrashRepairAction,
    SessionEvent as SessionEvent,
    _get_session_lock as _get_session_lock,
    _redact_payload as _redact_payload,
    _resolve_session_jsonl_path as _resolve_session_jsonl_path,
    load_valid_events_tolerant,
    read_session_events_since as read_session_events_since,
    recover_session as recover_session,
)

logger = logging.getLogger("TradingAgent.Agent.Harness.SessionSurface")


def _append_jsonl_sync(path: Path, lines: list[str]) -> list[int]:
    """Synchronously append JSONL lines with O_CREAT|O_WRONLY|O_APPEND, 0o600, and fsync."""
    flags = os.O_CREAT | os.O_WRONLY | os.O_APPEND
    fd = os.open(str(path), flags, 0o600)
    offsets: list[int] = []
    try:
        if sys.platform != "win32":
            try:
                os.chmod(path, 0o600)
            except OSError as exc:
                logger.debug("[SessionSurface] chmod 0600 warning for %s: %s", path, exc)
        for line in lines:
            offset = os.lseek(fd, 0, os.SEEK_END)
            offsets.append(offset)
            data = (line + "\n").encode("utf-8")
            os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    return offsets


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
    parent_seq: int | None = None
    branch_id: str = "main"


# Extract WAL helpers moved to _session_surface_wal and re-exported above.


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
        self.active_branch: str = "main"
        self._pending_disk_events: list[SessionEvent] = []
        self._log: list[SurfaceEvent] = []
        self._nodes: list[int] = []
        self._branches: dict[str, list[int]] = {"main": self._nodes}
        self._last_seq_by_branch: dict[str, int | None] = {"main": None}
        self._event_by_seq: dict[int, SurfaceEvent] = {}
        self.replace_generation: int = 0
        self.content_generation: int = 0
        self._cached_messages: list[dict[str, Any]] = []
        self._cached_content_generation: int = -1
        self._cached_derived_count: int = 0
        self._cached_prefix_hash: str | None = None
        self._cached_prefix_hash_generation: int = -1
        self._cached_prefix_hash_node_count: int = -1
        self.last_corrupt_tail_count: int = 0

    @property
    def branches(self) -> dict[str, list[int]]:
        """Return shallow copy of all branch node sequences."""
        out = {b: list(nodes) for b, nodes in self._branches.items()}
        out[self.active_branch] = list(self._nodes)
        return out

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
        op: Literal["append", "compact", "offload", "repair", "branch"] = "append"
        if event.event_type.startswith("compaction/"):
            op = "compact"
        raw_payload: dict[str, Any] = {
            "event_type": event.event_type,
            "surface_op": event.surface_op,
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
                parent_seq=event.parent_seq,
                branch_id=event.branch_id,
                payload=redacted if isinstance(redacted, dict) else {"data": redacted},
            )
        )

    def _record_branch_event(self, payload: dict[str, Any], *, branch_id: str, parent_seq: int | None) -> None:
        if not self.session_id:
            return
        self._pending_disk_events.append(
            SessionEvent(
                seq=len(self._log),
                epoch=self.epoch,
                session_id=self.session_id,
                turn_id="branch_op",
                step_id="branch_op",
                kind="branch_meta",
                surface_op="branch",
                source_event_seqs=[],
                parent_seq=parent_seq,
                branch_id=branch_id,
                payload=payload,
            )
        )

    def fork_branch(self, from_seq: int, branch_id: str) -> str:
        """Fork a new conversation branch from `from_seq` and switch active branch to it."""
        clean_id = (branch_id or "").strip()
        if not clean_id:
            raise ValueError("branch_id must be non-empty.")
        if clean_id in self._branches or clean_id == self.active_branch:
            raise ValueError(f"Branch '{clean_id}' already exists.")
        if from_seq not in self._event_by_seq:
            raise ValueError(f"Cannot fork from unknown seq {from_seq}.")

        self._branches[self.active_branch] = list(self._nodes)
        if from_seq in self._nodes:
            fork_nodes = list(self._nodes[: self._nodes.index(from_seq) + 1])
        else:
            ancestry: list[int] = []
            cur: int | None = from_seq
            seen: set[int] = set()
            while cur is not None and cur not in seen:
                seen.add(cur)
                ev = self._event_by_seq.get(cur)
                if ev is None:
                    break
                if ev.event_type in SURFACE_EVENT_TYPES:
                    ancestry.append(ev.seq)
                cur = ev.parent_seq
            ancestry.reverse()
            fork_nodes = ancestry

        self._branches[clean_id] = fork_nodes
        self.active_branch = clean_id
        self._nodes = fork_nodes
        self._last_seq_by_branch[clean_id] = from_seq
        self.content_generation += 1
        self._record_branch_event(
            {"action": "fork", "branch_id": clean_id, "from_seq": from_seq},
            branch_id=clean_id,
            parent_seq=from_seq,
        )
        return clean_id

    def switch_branch(self, branch_id: str) -> list[int]:
        """Switch active node pointer to an existing branch and return its active sequence list."""
        clean_id = (branch_id or "").strip()
        if clean_id != self.active_branch and clean_id not in self._branches:
            raise ValueError(f"Unknown branch '{clean_id}'.")
        self._branches[self.active_branch] = list(self._nodes)
        target_nodes = list(self._branches[clean_id])
        self.active_branch = clean_id
        self._nodes = target_nodes
        self._branches[clean_id] = target_nodes
        self._last_seq_by_branch[clean_id] = target_nodes[-1] if target_nodes else None
        self.content_generation += 1
        self._record_branch_event(
            {"action": "switch", "branch_id": clean_id},
            branch_id=clean_id,
            parent_seq=self._last_seq_by_branch[clean_id],
        )
        return list(target_nodes)

    @classmethod
    def load_or_create(
        cls,
        session_id: str,
        *,
        epoch: int = 1,
        persist_dir: Path | None = None,
    ) -> SessionSurface:
        """Load persisted JSONL WAL tolerating corrupt/truncated crash tails, or create a fresh surface."""
        surface = cls(session_id=session_id, epoch=epoch, persist_dir=persist_dir)
        path = _resolve_session_jsonl_path(session_id, persist_dir=persist_dir)
        events, corrupt_count = load_valid_events_tolerant(path)
        surface.last_corrupt_tail_count = corrupt_count
        if not events:
            return surface

        kind_fallback: dict[str, SurfaceEventType] = {
            "request_header": "system/message",
            "user_delta": "user/message",
            "assistant_msg": "assistant/message",
            "tool_call": "tool/call",
            "tool_result": "tool/result",
            "compaction_summary": "compaction/summary",
            "turn_end": "turn/end",
        }
        for ev in events:
            surface.epoch = max(surface.epoch, ev.epoch)
            if ev.kind == "branch_meta":
                action = str(ev.payload.get("action") or "")
                target_branch = str(ev.payload.get("branch_id") or ev.branch_id or "main")
                if action == "fork":
                    from_seq = int(ev.payload.get("from_seq") or 0)
                    if from_seq in surface._event_by_seq and target_branch not in surface._branches:
                        surface.fork_branch(from_seq, target_branch)
                elif action == "switch" and target_branch in surface._branches:
                    surface.switch_branch(target_branch)
                continue

            target_branch = str(ev.branch_id or "main")
            if target_branch != surface.active_branch and target_branch in surface._branches:
                surface.switch_branch(target_branch)

            raw_type = ev.payload.get("event_type") or kind_fallback.get(ev.kind, "user/message")
            ev_type: SurfaceEventType = raw_type
            raw_msg = ev.payload.get("message")
            msg_dict = raw_msg if isinstance(raw_msg, dict) else None
            raw_meta = ev.payload.get("metadata")
            meta_dict = raw_meta if isinstance(raw_meta, dict) else {}
            sop = ev.payload.get("surface_op")
            if sop is None and ev_type in SURFACE_EVENT_TYPES:
                sop = "append"
            restored = surface.append_event(
                event_type=ev_type,
                message=msg_dict,
                surface_op=sop,
                source_event_seqs=tuple(ev.source_event_seqs),
                metadata=meta_dict,
                parent_seq=ev.parent_seq,
                branch_id=target_branch,
            )
            if ev.seq != restored.seq:
                surface._event_by_seq[ev.seq] = restored

        surface._pending_disk_events.clear()
        surface.content_generation += 1
        return surface

    async def flush_nonfatal(self, *, index_in_db: bool = False) -> None:
        """Persist queued WAL events at turn boundaries without failing the active agent turn."""
        if not self.session_id or not self._pending_disk_events:
            return
        try:
            await self.flush_to_disk(index_in_db=index_in_db)
        except Exception as exc:
            logger.warning("[SessionSurface] Non-fatal WAL flush failure for '%s': %s", self.session_id, exc)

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
        parent_seq: int | None = None,
        branch_id: str | None = None,
    ) -> SurfaceEvent:
        seq = len(self._log) + 1
        frozen_msg = deep_freeze_message(message) if message is not None else None
        meta = dict(metadata) if metadata is not None else {}
        eff_branch = (branch_id or self.active_branch or "main").strip() or "main"
        eff_parent = parent_seq if parent_seq is not None else self._last_seq_by_branch.get(eff_branch)

        # Non-surface events never enter active nodes and carry surface_op=None
        if event_type not in SURFACE_EVENT_TYPES:
            event = SurfaceEvent(
                seq=seq,
                event_type=event_type,
                message=frozen_msg,
                surface_op=None,
                source_event_seqs=source_event_seqs,
                metadata=meta,
                parent_seq=eff_parent,
                branch_id=eff_branch,
            )
            self._log.append(event)
            self._event_by_seq[seq] = event
            self._last_seq_by_branch[eff_branch] = seq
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
                parent_seq=eff_parent,
                branch_id=eff_branch,
            )
            self._log.append(event)
            self._event_by_seq[seq] = event
            self._nodes.append(seq)
            self._branches[self.active_branch] = self._nodes
            self._last_seq_by_branch[eff_branch] = seq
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
                parent_seq=eff_parent,
                branch_id=eff_branch,
            )
            self._log.append(event)
            self._event_by_seq[seq] = event
            self._nodes[start_idx : end_idx + 1] = [seq]
            self._branches[self.active_branch] = self._nodes
            self._last_seq_by_branch[eff_branch] = seq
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
