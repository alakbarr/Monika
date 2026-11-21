# ==============================================================================
# File: agent/trajectory_compressor.py
# ==============================================================================

"""
Trajectory Compressor & Context Compaction Engine for Monika.
Implements dual-mode trajectory compression with Semantic LLM summarization as default,
deterministic mechanical fallback, and strict preservation of mechanical invariants
and tool-call pairing integrity.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from monika.application.agent.harness.context_compressor import (
    ContextCompressor,
    FinancialAnchorExtractor,
    normalize_compression_profile,
)
from monika.application.agent.three_part_context_compressor import ThreePartContextCompressor

logger = logging.getLogger("TradingAgent.Agent.TrajectoryCompressor")

INVARIANT_PATTERN = re.compile(r"<mechanical-invariants>.*?</mechanical-invariants>", re.DOTALL | re.IGNORECASE)


class InvariantTrajectoryCompressor:
    """
    Unified Trajectory Compression Engine.

    Modes:
      - 'semantic' (Default): Uses an auxiliary lightweight LLM to summarize middle conversation turns
        while preserving technical precision, domain thesis/files/failures, and mechanical invariants.
      - 'fast': Purely mechanical/deterministic truncation of historical tool outputs without LLM overhead.
    """

    def __init__(
        self,
        default_mode: str = "semantic",
        threshold_tokens: int = 32000,
        protect_first_n: int = 2,
        protect_last_n: int = 8,
        max_tool_chars: int = 600,
        domain_profile: Optional[str] = None,
    ):
        self.default_mode = default_mode
        self.threshold_tokens = threshold_tokens
        self.protect_first_n = protect_first_n
        self.protect_last_n = protect_last_n
        self.max_tool_chars = max_tool_chars
        self.domain_profile = domain_profile
        self._canonical_compressor = ContextCompressor(domain_profile=domain_profile)
        self._inner_compressor = ThreePartContextCompressor(
            protect_first_n=protect_first_n,
            protect_last_n=protect_last_n,
            max_tool_output_chars=max_tool_chars,
            compression_threshold_tokens=threshold_tokens,
            domain_profile=domain_profile,
        )

    def extract_mechanical_invariants(self, messages: List[Dict[str, Any]]) -> List[str]:
        """Extracts any protected <mechanical-invariants> tags and critical trading epistemic anchors across messages."""
        invariants: List[str] = []
        epistemic_anchors: List[str] = []
        anchor_extractor = FinancialAnchorExtractor()
        _epistemic_re = re.compile(
            r"(?:invalidation_price|strongest_counter_thesis|priced_in_score|confluence_score|\bvix\b|\bdxy\b|\batr\b)\s*[:=]\s*[^\n,;]{1,120}",
            re.IGNORECASE,
        )
        for m in messages:
            content = m.get("content")
            if isinstance(content, str):
                matches = INVARIANT_PATTERN.findall(content)
                invariants.extend(matches)
                anchor_extractor.extract_anchors(content)
                for ep_m in _epistemic_re.findall(content):
                    clean_ep = ep_m.strip()
                    if clean_ep and clean_ep not in epistemic_anchors:
                        epistemic_anchors.append(clean_ep)
        rendered_financial = anchor_extractor.render_anchor_block()
        if rendered_financial:
            invariants.append(rendered_financial)
        if epistemic_anchors:
            invariants.append(
                "<mechanical-invariants>\n" + "\n".join(epistemic_anchors[:20]) + "\n</mechanical-invariants>"
            )
        return list(dict.fromkeys(invariants))  # Preserve order, unique

    def compress(
        self,
        messages: List[Dict[str, Any]],
        mode: Optional[str] = None,
        summarizer_fn: Optional[Callable[[str], str]] = None,
        force: bool = False,
        domain_profile: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Compresses conversation trajectory.

        Args:
            messages: Full list of message dictionaries.
            mode: 'semantic' (default) or 'fast'.
            summarizer_fn: Callable auxiliary summarizer for semantic mode.
            force: Force compaction regardless of token threshold.
            domain_profile: Optional domain profile ('trading', 'coding', 'research', 'general_coding_research', etc.).

        Returns:
            Compacted list of messages conforming to provider schema requirements.
        """
        selected_mode = (mode or self.default_mode).lower().strip()
        resolved_profile = normalize_compression_profile(
            domain_profile if domain_profile is not None else self.domain_profile,
            messages=messages,
        )
        extracted_invariants = self.extract_mechanical_invariants(messages)
        domain_anchors: List[str] = []
        if resolved_profile == "general_coding_research":
            domain_anchors = self._canonical_compressor._extract_deterministic_facts(
                messages, domain_profile=resolved_profile
            )

        if selected_mode == "semantic" and summarizer_fn is not None:
            # Semantic Mode: Wrap summarizer to ensure mechanical invariants & domain anchors are never lost
            def protected_summarizer(corpus: str) -> str:
                base_summary = summarizer_fn(corpus)
                if extracted_invariants:
                    inv_block = "\n".join(extracted_invariants)
                    if "<mechanical-invariants>" not in base_summary:
                        base_summary += f"\n\n[Preserved Mechanical Invariants]:\n{inv_block}"
                if domain_anchors:
                    anchor_lines = "\n".join(f"- {a}" for a in domain_anchors[:15])
                    if (
                        "<compacted-summary>" not in base_summary
                        and "[Preserved Coding/Research Anchors]" not in base_summary
                    ):
                        base_summary += f"\n\n[Preserved Coding/Research Anchors]:\n{anchor_lines}"
                return base_summary

            compacted = self._inner_compressor.compact(
                messages=messages,
                summarizer_fn=protected_summarizer,
                force=force,
                domain_profile=resolved_profile,
            )
        else:
            # Fast Mode: Deterministic pruning only
            compacted = self._inner_compressor.compact(
                messages=messages,
                summarizer_fn=None,
                force=force,
                domain_profile=resolved_profile,
            )

        # Enforce Tool Call / Tool Result Pairing Integrity
        return self._sanitize_tool_pairing(compacted)

    def _sanitize_tool_pairing(self, messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        Ensures that assistant messages with tool_calls have corresponding tool response messages,
        and that orphaned tool responses without prior assistant tool_calls are removed.
        Prevents API 400 Bad Request errors from Anthropic and OpenAI.
        """
        sanitized: List[Dict[str, Any]] = []
        registered_call_ids = set()

        for msg in messages:
            msg_copy = dict(msg)
            role = msg_copy.get("role")

            if role == "assistant" and msg_copy.get("tool_calls"):
                for tc in msg_copy["tool_calls"]:
                    if isinstance(tc, dict) and "id" in tc:
                        registered_call_ids.add(tc["id"])
                sanitized.append(msg_copy)
            elif role == "tool" or msg_copy.get("tool_call_id"):
                tc_id = msg_copy.get("tool_call_id")
                # If tool response references a known call, or no id check possible, keep it
                if not tc_id or tc_id in registered_call_ids:
                    sanitized.append(msg_copy)
                else:
                    logger.debug(f"[TrajectoryCompressor] Evicted orphaned tool response: {tc_id}")
            else:
                sanitized.append(msg_copy)

        return sanitized


# Backward-compatible alias
TrajectoryCompressor = InvariantTrajectoryCompressor
