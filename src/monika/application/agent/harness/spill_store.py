"""Creation-time output spill store and spill policy.

Provides creation-time output spill storage and truncation policy:
- Safe path segment encoding preventing directory traversal.
- Exclusive file creation and session isolation.
- Token-budgeted 50/50 head/tail truncation with gap markers and omission notices.
"""

from __future__ import annotations

import math
from typing import Any

from monika.application.bootstrap import resolve_port
from monika.core.security.log_redactor import redact_sensitive_text
from monika.domain.ports.agent_runtime_ops_port import AgentRuntimeOpsPort
from monika.domain.ports.sandbox_storage_port import SandboxAndStoragePort

_SPILL_STORE_EXPORTS: frozenset[str] = frozenset(
    {"SpillRef", "SpillStore", "encode_safe_segment", "get_default_spill_dir"}
)


def _get_agent_runtime_ops() -> AgentRuntimeOpsPort:
    return resolve_port("agent_runtime_ops_port", AgentRuntimeOpsPort)


def __getattr__(name: str) -> Any:
    if name in _SPILL_STORE_EXPORTS:
        return _get_agent_runtime_ops().get_spill_store_symbol(name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


class SpillPolicy:
    """Enforces token budgets by spilling oversized tool outputs and generating head/tail excerpts."""

    GAP = "\n\n[...]\n\n"

    def __init__(
        self,
        store: Any,
        max_inline_tokens: int = 8000,
        exempt_tools: frozenset[str] | None = None,
    ) -> None:
        self.store = store
        self.max_inline_tokens = max_inline_tokens
        if exempt_tools is None:
            self.exempt_tools = frozenset({"read_file", "read", "view_file_outline", "read_spill"})
        else:
            self.exempt_tools = exempt_tools

    def estimate_tokens(self, content: str) -> int:
        return math.ceil(len(content) / 4) + 4

    def apply(self, session_id: str, tool_name: str, content: str) -> tuple[str, Any]:
        redacted = redact_sensitive_text(content)
        est_tokens = self.estimate_tokens(redacted)
        if est_tokens <= self.max_inline_tokens or tool_name in self.exempt_tools:
            return redacted, None

        spill_ref = self.store.save_text(session_id, tool_name, redacted)
        content_bytes = redacted.encode("utf-8")
        bytes_total = len(content_bytes)
        content = redacted

        # Budget calculation: approx 4 chars per token
        total_char_budget = self.max_inline_tokens * 4
        # Reserve room for GAP and footer notice
        sample_notice = (
            f"\n\n(Omitted {bytes_total} bytes. Full formatted result stored at: {spill_ref.locator}. "
            f"Use read_file with offset/limit or grep_search to search within it.)"
        )
        reserved_overhead = len(self.GAP) + len(sample_notice)
        remaining_budget = max(0, total_char_budget - reserved_overhead)
        half_budget = remaining_budget // 2

        # 50% head budget without splitting high surrogate
        head_chars = min(half_budget, len(content))
        if head_chars > 0 and 0xD800 <= ord(content[head_chars - 1]) <= 0xDBFF:
            head_chars -= 1
        head_text = content[:head_chars]

        # 50% tail budget without splitting low surrogate
        tail_chars = min(half_budget, len(content) - head_chars)
        tail_start = len(content) - tail_chars
        if tail_start < len(content) and 0xDC00 <= ord(content[tail_start]) <= 0xDFFF:
            tail_start += 1
        tail_text = content[tail_start:]

        head_bytes_len = len(head_text.encode("utf-8"))
        tail_bytes_len = len(tail_text.encode("utf-8"))
        omitted_bytes = max(0, bytes_total - head_bytes_len - tail_bytes_len)

        footer = (
            f"\n\n(Omitted {omitted_bytes} bytes. Full formatted result stored at: {spill_ref.locator}. "
            f"Use read_file with offset/limit or grep_search to search within it.)"
        )
        combined_text = f"{head_text}{self.GAP}{tail_text}{footer}"

        final_ref = _get_agent_runtime_ops().create_spill_ref(
            locator=spill_ref.locator,
            bytes_total=bytes_total,
            omitted_bytes=omitted_bytes,
            retrieval_hint=spill_ref.retrieval_hint,
        )
        return combined_text, final_ref


def reap_expired_spills(max_age_seconds: int = 86400) -> int:
    """Reap and purge expired spill files older than max_age_seconds across all sessions."""
    return resolve_port("sandbox_storage_port", SandboxAndStoragePort).cleanup_expired_spills(
        max_age_seconds=max_age_seconds
    )
