"""Modular three-layer context compaction package."""

from monika.infrastructure.llm.compaction.engine import ContextCompactionEngine
from monika.infrastructure.llm.compaction.spill import (
    CODING_RESEARCH_COMPACTION_SYSTEM_PROMPT,
    COMPACTION_SYSTEM_PROMPT,
    PRUNE_HEAD_CHARS,
    PRUNE_MARKER,
    PRUNE_TAIL_CHARS,
    PRUNE_THRESHOLD_CHARS,
    _estimate_image_block_tokens,
    find_tool_pairing_balanced_cut,
    prune_session_tool_results,
    prune_tool_result_text,
    spill_tool_output,
)

__all__ = [
    "CODING_RESEARCH_COMPACTION_SYSTEM_PROMPT",
    "COMPACTION_SYSTEM_PROMPT",
    "ContextCompactionEngine",
    "PRUNE_HEAD_CHARS",
    "PRUNE_MARKER",
    "PRUNE_TAIL_CHARS",
    "PRUNE_THRESHOLD_CHARS",
    "_estimate_image_block_tokens",
    "find_tool_pairing_balanced_cut",
    "prune_session_tool_results",
    "prune_tool_result_text",
    "spill_tool_output",
]
