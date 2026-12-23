# ==============================================================================
# Package: monika.application.agent
# File: chat_compaction.py
# ==============================================================================

"""
Micro-Compaction for Cognitive Chat Sessions.

Key invariant: User messages are NEVER summarized (prevents goal drift).
Only assistant responses are compressed into summary markers.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional

from monika.core.primitives import estimate_tokens

logger = logging.getLogger("Monika.Application.ChatCompaction")


class ChatMicroCompactor:
    """Per-turn micro-compaction for unlimited chat conversations."""

    COMPACTION_THRESHOLD = 0.65  # Start compacting at 65% of budget
    ASSISTANT_SUMMARY_MAX_CHARS = 300  # Max chars for compacted assistant turn
    MIN_MESSAGES_TO_COMPACT = 6  # Don't compact if fewer messages

    def __init__(
        self,
        max_history_tokens: int = 12000,
        evict_older_turns: bool = False,
        domain_profile: Optional[str] = None,
    ):
        self.max_history_tokens = max_history_tokens
        self.evict_older_turns = evict_older_turns
        self.domain_profile = domain_profile

    def compact_history(
        self,
        messages: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """
        Compact chat history, preserving all user messages verbatim.

        Strategy:
        1. Calculate total token usage
        2. If over threshold and evict_older_turns is True, compact older assistant turns in-place
           to concise summaries, monotonically shrinking token consumption while preserving role alternation.
        3. If evict_older_turns is False, append a single summary boundary turn (Option A).
        """
        if len(messages) < self.MIN_MESSAGES_TO_COMPACT:
            return messages

        total_tokens = sum(estimate_tokens(str(m.get("content", ""))) for m in messages)
        threshold = int(self.max_history_tokens * self.COMPACTION_THRESHOLD)

        if total_tokens <= threshold:
            return messages

        result = [dict(m) for m in messages]

        if self.evict_older_turns:
            # Active Eviction Mode: Compress older assistant turns to shrink token usage monotonically
            assistant_indices = [
                idx for idx, m in enumerate(result) if m.get("role") == "assistant" and not m.get("_compacted")
            ]
            # Preserve the most recent assistant message (Tail) uncompacted
            compactable_indices = assistant_indices[:-1] if len(assistant_indices) > 1 else assistant_indices

            compacted_any = False
            for idx in compactable_indices:
                content = str(result[idx].get("content", ""))
                if estimate_tokens(content) > 50:
                    summary = self._summarize_assistant(content)
                    result[idx]["content"] = f"[Ringkasan respons sebelumnya: {summary}]"
                    result[idx]["_compacted"] = True
                    compacted_any = True

            if compacted_any:
                tokens_after = sum(estimate_tokens(str(m.get("content", ""))) for m in result)
                logger.info(
                    f"Chat in-place micro-compaction: reduced tokens from {total_tokens} to {tokens_after} "
                    f"({(total_tokens - tokens_after) / max(total_tokens, 1):.1%} reduction)"
                )
            return result

        # Option A: Append-only summary boundary.
        # Do NOT mutate historical assistant turns in-place (maintains KV prompt-cache invariance).
        # Check if an append-only summary boundary has already been injected.
        if any(
            m.get("_summary_boundary") or "[Ringkasan respons sebelumnya:" in str(m.get("content", "")) for m in result
        ):
            return result

        # Summarize older assistant turns into a single append-only summary boundary
        assistant_contents = [
            str(m.get("content", ""))
            for m in result
            if m.get("role") == "assistant" and estimate_tokens(str(m.get("content", ""))) > 50
        ]

        if assistant_contents:
            combined = "\n".join(assistant_contents)
            summary = self._summarize_assistant(combined)
            # Never emit a trailing model/assistant turn (rejected with HTTP 400 on Gemini 3.5+);
            # keep boundary as "system" so verbatim user message count remains invariant.
            summary_msg = {
                "role": "system",
                "content": f"[Ringkasan respons sebelumnya: {summary}]",
                "_compacted": True,
                "_summary_boundary": True,
            }
            result.append(summary_msg)
            logger.info(
                f"Chat append-only compaction: appended summary turn, "
                f"preserved {len(messages)} historical turns byte-identical"
            )

        return result

    async def check_and_compact_async(
        self,
        messages: List[Dict[str, Any]],
        context_window: int = 128000,
        settings: Optional[dict] = None,
        domain_profile: Optional[str] = None,
        active_client: Optional[Any] = None,
    ) -> List[Dict[str, Any]]:
        """Thin delegation to canonical ContextCompactionEngine via AgentRuntimeOpsPort."""
        from monika.application.agent.harness._compaction_state_restoration import resolve_ssot_compaction_engine

        engine = resolve_ssot_compaction_engine(settings=settings, domain_profile=domain_profile)
        return await engine.check_and_compact_async(
            messages,
            context_window=context_window,
            settings=settings,
            domain_profile=domain_profile,
            active_client=active_client,
        )

    def _summarize_assistant(self, content: str) -> str:
        """Extract key information and deterministic financial anchors for compact summary."""
        from monika.application.agent.harness.context_compressor import FinancialAnchorExtractor

        anchor_extractor = FinancialAnchorExtractor()
        anchor_extractor.extract_anchors(content)
        anchor_block = anchor_extractor.render_anchor_block()

        lines = content.split("\n")
        key_lines = []
        is_coding_or_research = self.domain_profile in ("coding", "research", "general_coding_research")
        anchor_re = (
            r"(?:src|tests|config|scripts|docs)/[\w./\-]+\.\w+|\b(?:def|class)\s+\w+|"
            r"\b\d+\s+(?:passed|failed)\b|Error|Exception|Traceback|"
            r"\d+\.\d+|buy|sell|hold|bullish|bearish|support|resistance|"
            r"stop.?loss|take.?profit|ATR|RSI|trend|breakout|consolidat"
        )
        for line in lines:
            line_stripped = line.strip()
            if not line_stripped:
                continue
            if re.search(anchor_re, line_stripped, re.IGNORECASE) or (
                is_coding_or_research and ("`" in line_stripped or "pytest" in line_stripped.lower())
            ):
                key_lines.append(line_stripped)

        summary = " | ".join(key_lines[:5])
        if anchor_block:
            compact_anchors = " ".join(line.strip() for line in anchor_block.splitlines() if line.strip())
            summary = f"{compact_anchors} | {summary}" if summary else compact_anchors
        if len(summary) > self.ASSISTANT_SUMMARY_MAX_CHARS:
            summary = summary[: self.ASSISTANT_SUMMARY_MAX_CHARS] + "..."
        return summary or (content[:200] + "...")
