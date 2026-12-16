"""CaMeL-Lite Provenance Tagging & Monotone Taint Tracking."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, List, Literal, Mapping, Optional, Sequence

ProvenanceKind = Literal["trusted_user", "trusted_workspace", "untrusted_external", "untrusted_tool"]

TAINTED_PROVENANCE_KINDS: frozenset[str] = frozenset({"untrusted_external", "untrusted_tool"})

_PROVENANCE_RANK: dict[str, int] = {
    "trusted_user": 0,
    "trusted_workspace": 1,
    "untrusted_tool": 2,
    "untrusted_external": 3,
}


@dataclass(frozen=True, slots=True)
class ProvenanceTag:
    """Immutable CaMeL-Lite provenance metadata attached to tool outputs and context."""

    kind: ProvenanceKind
    source_tool: str = ""
    source_uri: str = ""
    label: str = ""


def _extract_kind(tag: Any) -> str:
    if isinstance(tag, ProvenanceTag):
        return tag.kind
    if isinstance(tag, Mapping):
        return str(tag.get("kind") or "")
    if isinstance(tag, str):
        return tag.strip()
    return str(getattr(tag, "kind", "") or "")


def is_tainted_provenance(tag: Any) -> bool:
    """Return True if a provenance tag represents untrusted external or opaque tool data."""
    return _extract_kind(tag) in TAINTED_PROVENANCE_KINDS


def has_tainted_provenance(tags: Optional[Sequence[Any]]) -> bool:
    """Return True if any provenance tag in `tags` carries untrusted taint."""
    if not tags:
        return False
    return any(is_tainted_provenance(tag) for tag in tags)


_CANONICAL_KINDS: dict[str, ProvenanceKind] = {
    "trusted_user": "trusted_user",
    "trusted_workspace": "trusted_workspace",
    "untrusted_tool": "untrusted_tool",
    "untrusted_external": "untrusted_external",
}


def merge_provenance(tags: Sequence[Any]) -> ProvenanceKind:
    """Combine multiple provenance tags using the monotone taint join lattice."""
    if not tags:
        return "trusted_user"
    highest_kind: ProvenanceKind = "trusted_user"
    highest_rank = -1
    for tag in tags:
        kind = _extract_kind(tag)
        rank = _PROVENANCE_RANK.get(kind, 2)
        if rank > highest_rank:
            highest_rank = rank
            highest_kind = _CANONICAL_KINDS.get(kind, "untrusted_tool")
    return highest_kind


@dataclass
class ProvenanceTracker:
    """Session-scoped provenance accumulator propagating untrusted external taint monotonically."""

    max_tags: int = 128
    tags: List[ProvenanceTag] = field(default_factory=list)

    def record(self, tag: ProvenanceTag) -> None:
        """Append a provenance tag while preserving bounded FIFO capacity."""
        self.tags.append(tag)
        if len(self.tags) > self.max_tags:
            self.tags = self.tags[-self.max_tags :]

    def record_source(
        self,
        source_tool: str,
        *,
        is_untrusted: bool = True,
        source_uri: str = "",
        label: str = "",
    ) -> ProvenanceTag:
        """Record a provenance tag derived from a tool or data boundary."""
        kind: ProvenanceKind = "untrusted_external" if is_untrusted else "trusted_workspace"
        tag = ProvenanceTag(kind=kind, source_tool=source_tool, source_uri=source_uri, label=label)
        self.record(tag)
        return tag

    @property
    def tainted(self) -> bool:
        """Return True if any recorded provenance tag is tainted."""
        return has_tainted_provenance(self.tags)

    def merged_kind(self) -> ProvenanceKind:
        """Return the lattice-joined provenance level across all recorded tags."""
        return merge_provenance(self.tags)


def record_untrusted_provenance(
    source_tool: str,
    *,
    tool_executor: Any = None,
    guard_context: Optional[dict[str, Any]] = None,
    source_uri: str = "",
) -> ProvenanceTag:
    """Attach an untrusted external provenance tag across active executor and guard contexts."""
    tag = ProvenanceTag(kind="untrusted_external", source_tool=source_tool, source_uri=source_uri)
    if tool_executor is not None:
        if hasattr(tool_executor, "untrusted_content_ingested"):
            setattr(tool_executor, "untrusted_content_ingested", True)
        exec_tags = getattr(tool_executor, "provenance_tags", None)
        if isinstance(exec_tags, list):
            exec_tags.append(tag)
    if isinstance(guard_context, dict):
        guard_context["untrusted_content_ingested"] = True
        ctx_tags = guard_context.setdefault("provenance_tags", [])
        if isinstance(ctx_tags, list):
            ctx_tags.append(tag)
    return tag


__all__ = [
    "ProvenanceKind",
    "ProvenanceTag",
    "ProvenanceTracker",
    "TAINTED_PROVENANCE_KINDS",
    "has_tainted_provenance",
    "is_tainted_provenance",
    "merge_provenance",
    "record_untrusted_provenance",
]
