# ==============================================================================
# Package: monika.application.agent.harness
# File: message_budgeter.py
# ==============================================================================

"""
Deterministic Message Budgeter, Tool Result Pruner, Boundary Snapping, and Trajectory Compressor.
Handles code-point-safe head/tail pruning, Phase-1 deterministic tool deduplication,
protected Head/Middle/Tail boundary splitting along tool-call pairs, and wire transcript compaction.
"""

from __future__ import annotations

import copy
import hashlib
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("TradingAgent.ContextCompressor")

TOOL_PRUNE_MARKER: str = "\n\n[... tool result middle pruned ...]\n\n"

_TRAJECTORY_THINK_TAG_RE = re.compile(
    r"<(?:think|thought|cognitive[_-]anatomy|REASONING_SCRATCHPAD)>.*?"
    r"</(?:think|thought|cognitive[_-]anatomy|REASONING_SCRATCHPAD)>",
    re.DOTALL | re.IGNORECASE,
)


def safe_unicode_slice(text: str, max_chars: int) -> str:
    """
    Slices string by Unicode code points without corrupting multi-byte characters
    or splitting surrogate pairs.
    """
    if len(text) <= max_chars:
        return text
    clean = text.encode("utf-8", errors="surrogatepass").decode("utf-8", errors="replace")
    sub = clean[:max_chars]
    return sub.encode("utf-8", errors="replace").decode("utf-8", errors="replace")


def safe_unicode_tail(text: str, max_chars: int) -> str:
    """
    Slices string tail by Unicode code points without corrupting multi-byte characters
    or splitting surrogate pairs.
    """
    if len(text) <= max_chars:
        return text
    clean = text.encode("utf-8", errors="surrogatepass").decode("utf-8", errors="replace")
    sub = clean[-max_chars:]
    return sub.encode("utf-8", errors="replace").decode("utf-8", errors="replace")


def prune_tool_result_content(
    text: str,
    threshold_chars: int = 8192,
    head_chars: int = 4096,
    tail_chars: int = 1024,
) -> str:
    """
    Deterministic head/tail code-point-safe pruning for individual oversized tool outputs.
    Preserves setup context at head and conclusion/status at tail while trimming verbose intermediate output.
    """
    if len(text) <= threshold_chars:
        return text
    head = safe_unicode_slice(text, head_chars)
    tail = safe_unicode_tail(text, tail_chars)
    return f"{head}{TOOL_PRUNE_MARKER}{tail}"


def prune_oversized_tool_results(
    messages: List[dict],
    threshold_chars: int = 8192,
    head_chars: int = 4096,
    tail_chars: int = 1024,
) -> List[dict]:
    """
    Scans conversation messages and deterministically prunes tool results that exceed threshold_chars
    without an LLM invocation.
    """
    if not messages:
        return messages

    processed: List[dict] = []
    for msg in messages:
        content = msg.get("content")
        role = msg.get("role")

        if isinstance(content, list):
            new_blocks = []
            modified = False
            for b in content:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    res_text = str(b.get("content", ""))
                    if len(res_text) > threshold_chars:
                        pruned_text = prune_tool_result_content(
                            res_text,
                            threshold_chars=threshold_chars,
                            head_chars=head_chars,
                            tail_chars=tail_chars,
                        )
                        cloned_block = dict(b)
                        cloned_block["content"] = pruned_text
                        new_blocks.append(cloned_block)
                        modified = True
                        continue
                new_blocks.append(b)
            if modified:
                cloned_msg = dict(msg)
                cloned_msg["content"] = new_blocks
                processed.append(cloned_msg)
            else:
                processed.append(msg)
        elif isinstance(content, str) and role in ("tool", "user"):
            if role == "tool" and len(content) > threshold_chars:
                pruned_text = prune_tool_result_content(
                    content,
                    threshold_chars=threshold_chars,
                    head_chars=head_chars,
                    tail_chars=tail_chars,
                )
                cloned_msg = dict(msg)
                cloned_msg["content"] = pruned_text
                processed.append(cloned_msg)
            else:
                processed.append(msg)
        else:
            processed.append(msg)

    return processed


class MessageBudgeter:
    """Deterministic message pruning, deduplication, and tool-pair-safe boundary splitting."""

    @staticmethod
    def prune_oversized_tool_results(
        messages: List[dict],
        threshold_chars: int = 8192,
        head_chars: int = 4096,
        tail_chars: int = 1024,
    ) -> List[dict]:
        """Stage 0: Deterministic model-free pruning of individual oversized tool results."""
        return prune_oversized_tool_results(
            messages,
            threshold_chars=threshold_chars,
            head_chars=head_chars,
            tail_chars=tail_chars,
        )

    @staticmethod
    def prune_deterministic_tools(messages: List[dict]) -> List[dict]:
        """Phase 1: Deterministic Tool Pruning & Deduplication."""
        pruned_messages = copy.deepcopy(messages)

        successful_tools = set()
        for msg in reversed(pruned_messages):
            content = msg.get("content")
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        res_text = str(block.get("content", ""))
                        if '"error"' not in res_text and '"status": "error"' not in res_text:
                            tool_use_id = block.get("tool_use_id", "")
                            successful_tools.add(tool_use_id)

        for msg in pruned_messages:
            content = msg.get("content")
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        res_text = str(block.get("content", ""))
                        if ('"error"' in res_text or '"status": "error"' in res_text) and len(res_text) > 200:
                            block["content"] = "[Pruned error tool observation — superseded by subsequent retry]"
            elif isinstance(content, str) and msg.get("role") in ("user", "tool"):
                if ("Unknown tool:" in content or "validation_failed" in content) and len(content) > 300:
                    msg["content"] = "[Pruned error observation — tool was retried]"

        seen_hashes = set()
        for msg in reversed(pruned_messages):
            content = msg.get("content")
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        res_text = str(block.get("content", ""))
                        if len(res_text) > 30:
                            h = hashlib.md5(res_text.encode("utf-8")).hexdigest()[:12]
                            if h in seen_hashes:
                                block["content"] = "[Duplicate tool observation — same content as subsequent turn]"
                            else:
                                seen_hashes.add(h)
            elif isinstance(content, str) and msg.get("role") == "tool":
                if len(content) > 30:
                    h = hashlib.md5(content.encode("utf-8")).hexdigest()[:12]
                    if h in seen_hashes:
                        msg["content"] = "[Duplicate tool observation — same content as subsequent turn]"
                    else:
                        seen_hashes.add(h)

        return pruned_messages

    @staticmethod
    def distill_initial_bundle_after_turn_1(
        messages: List[dict],
        turn: int = 1,
        preserve_kv_cache: bool = False,
    ) -> List[dict]:
        """Prune verbose raw prefetch bundle from messages[0] once Turn 1 completes unless KV cache is locked."""
        if preserve_kv_cache:
            return list(messages)

        if not messages or len(messages) < 3:
            return messages

        first_msg = messages[0]
        if first_msg.get("role") != "user":
            return messages

        content = first_msg.get("content")
        if not isinstance(content, str):
            return messages

        marker = None
        for m in ("[PRE-FETCHED SYMBOL DATA]", "[PRE-FETCHED DATA]"):
            if m in content:
                marker = m
                break
        if not marker or "[PRE-FETCHED DATA DISTILLED]" in content:
            return messages

        parts = content.split(marker, 1)
        prefix = parts[0]
        bundle_body = parts[1]

        lines = bundle_body.strip().split("\n")
        retained_lines = []
        retain_keywords = (
            "regime",
            "vix",
            "dxy",
            "bias",
            "fundamental",
            "atr",
            "confluence",
            "economic calendar",
            "order block",
            "fvg",
            "support",
            "resistance",
        )
        for line in lines:
            l_lower = line.lower()
            if any(k in l_lower for k in retain_keywords):
                retained_lines.append(line)
            if len(retained_lines) >= 30:
                break

        distilled_bundle = "\n".join(retained_lines)
        new_content = (
            f"{prefix}\n\n[PRE-FETCHED DATA DISTILLED]\n"
            f"[Turn 1 ingestion complete. Detailed candlestick history & raw indicator tables pruned for token efficiency.]\n"
            f"{distilled_bundle}\n"
            f"[... Remaining raw candle arrays truncated ...]"
        )

        messages_copy = list(messages)
        new_first = dict(first_msg)
        new_first["content"] = new_content
        messages_copy[0] = new_first
        return messages_copy

    @staticmethod
    def is_balanced_tool_boundary(messages: List[dict], split_idx: int) -> bool:
        """Return True if splitting messages at split_idx keeps all tool-use/tool-result pairs intact."""
        if split_idx <= 0 or split_idx >= len(messages):
            return True

        prev_msg = messages[split_idx - 1]
        p_calls = prev_msg.get("tool_calls") or []
        p_content = prev_msg.get("content")
        has_tool_use = bool(p_calls)
        if not has_tool_use and isinstance(p_content, list):
            has_tool_use = any(isinstance(b, dict) and b.get("type") in ("tool_use", "tool_call") for b in p_content)
        if has_tool_use:
            return False

        curr_msg = messages[split_idx]
        c_role = curr_msg.get("role")
        c_content = curr_msg.get("content")
        if c_role == "tool":
            return False
        if isinstance(c_content, list) and any(
            isinstance(b, dict) and b.get("type") == "tool_result" for b in c_content
        ):
            return False

        return True

    @classmethod
    def snap_boundary(cls, messages: List[dict], split_idx: int) -> int:
        """Snap split index to prevent orphaned tool_use or tool_result blocks."""
        if split_idx <= 1 or split_idx >= len(messages):
            return split_idx

        msg = messages[split_idx]
        content = msg.get("content")
        role = msg.get("role")
        has_tool_result = False
        if role == "tool":
            has_tool_result = True
        elif isinstance(content, list):
            has_tool_result = any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content)
        elif isinstance(content, str) and role in ("tool", "user") and "tool_result" in content:
            has_tool_result = True

        if has_tool_result and split_idx > 1:
            curr = split_idx
            while curr > 1:
                prev_msg = messages[curr - 1]
                prev_role = prev_msg.get("role")
                if prev_role == "assistant":
                    res_idx = curr - 1
                    return res_idx if cls.is_balanced_tool_boundary(messages, res_idx) else max(1, res_idx - 1)
                if prev_role in ("tool", "user"):
                    curr -= 1
                else:
                    break
            res_idx = max(1, curr - 1)
            return res_idx if cls.is_balanced_tool_boundary(messages, res_idx) else max(1, res_idx - 1)

        prev_msg = messages[split_idx - 1]
        prev_content = prev_msg.get("content")
        has_tool_use = bool(prev_msg.get("tool_calls"))
        if not has_tool_use and isinstance(prev_content, list):
            has_tool_use = any(isinstance(b, dict) and b.get("type") in ("tool_use", "tool_call") for b in prev_content)
        if has_tool_use and split_idx > 1:
            res_idx = split_idx - 1
            return res_idx if cls.is_balanced_tool_boundary(messages, res_idx) else max(1, res_idx - 1)

        return split_idx

    @staticmethod
    def feasibility_skip(messages: List[dict], min_chars: int = 4000) -> bool:
        """Skip auxiliary LLM summarization when middle turns are below `min_chars`."""
        total_chars = sum(len(str(m.get("content", ""))) for m in messages)
        return total_chars < min_chars

    @classmethod
    def split_boundaries(cls, messages: List[dict], tail_turns: int = 3) -> Tuple[List[dict], List[dict], List[dict]]:
        """Phase 2: Protected Boundary Split with Warm-Prefix Preservation and Tool-Pair Snap."""
        head: List[dict] = []
        for m in messages:
            r = m.get("role")
            if r in ("system", "user") and len(head) < 2:
                head.append(m)
                if r == "user":
                    break
            else:
                break
        if not head:
            head = messages[:1]

        if len(messages) <= (tail_turns * 2) + len(head):
            return head, [], messages[len(head) :]

        assistant_indices = [i for i, m in enumerate(messages) if m.get("role") == "assistant"]
        if len(assistant_indices) >= tail_turns:
            tail_start = assistant_indices[-tail_turns]
        else:
            tail_start = max(len(head), len(messages) - (tail_turns * 2))

        tail_start = max(len(head), tail_start)
        tail_start = cls.snap_boundary(messages, tail_start)

        middle = messages[len(head) : tail_start]
        tail = messages[tail_start:]
        return head, middle, tail


class TrajectoryCompressor:
    """Multi-turn transcript compressor with boundary snapping and clean wire output."""

    def __init__(
        self,
        max_tool_output_chars: int = 400,
        preserve_recent_turns: int = 3,
        summarize_intermediate_threshold: int = 4,
    ):
        self.max_tool_output_chars = max_tool_output_chars
        self.preserve_recent_turns = preserve_recent_turns
        self.summarize_intermediate_threshold = summarize_intermediate_threshold
        self.last_tail_start_index: int = 0

    def _snap_tail_boundary(self, messages: List[Dict[str, Any]], tail_start_idx: int) -> int:
        """Snap tail boundary backward so tool responses never orphan from parent tool_calls."""
        idx = tail_start_idx
        while idx > 0:
            msg = messages[idx]
            role = msg.get("role")
            if role == "tool" or msg.get("tool_call_id"):
                idx -= 1
                continue
            if idx > 0 and messages[idx - 1].get("tool_calls"):
                idx -= 1
                continue
            break
        return max(0, idx)

    def compress_trajectory(
        self,
        messages: List[Dict[str, Any]],
        target_max_messages: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Compress transcript while preserving head anchors and atomic recent turns."""
        if not messages or len(messages) <= (self.preserve_recent_turns * 2 + 2):
            self.last_tail_start_index = 0
            return copy.deepcopy(messages)

        head_indices: set[int] = set()
        first_user_found = False
        for idx, m in enumerate(messages):
            role = m.get("role")
            if role == "system":
                head_indices.add(idx)
            elif role == "user" and not first_user_found:
                head_indices.add(idx)
                first_user_found = True
            elif first_user_found:
                break

        user_indices = [i for i, m in enumerate(messages) if m.get("role") == "user"]
        if len(user_indices) > self.preserve_recent_turns:
            raw_tail_idx = user_indices[-self.preserve_recent_turns]
        else:
            raw_tail_idx = user_indices[0] if user_indices else 0

        tail_start_idx = self._snap_tail_boundary(messages, raw_tail_idx)
        self.last_tail_start_index = tail_start_idx
        tail_indices: set[int] = set(range(tail_start_idx, len(messages)))

        compressed: List[Dict[str, Any]] = [copy.deepcopy(messages[idx]) for idx in sorted(head_indices)]

        intermediate_msgs: List[Dict[str, Any]] = []
        compacted_tools = 0
        for idx in range(len(messages)):
            if idx in head_indices or idx in tail_indices:
                continue

            m = copy.deepcopy(messages[idx])
            content = m.get("content", "")
            role = m.get("role")

            if isinstance(content, str):
                content = _TRAJECTORY_THINK_TAG_RE.sub("", content).strip()
                if role == "tool" or m.get("tool_call_id") or "Tool output:" in content:
                    compacted_tools += 1
                    if len(content) > self.max_tool_output_chars:
                        content = (
                            content[: self.max_tool_output_chars]
                            + f"\n... [Output truncated ({len(content)} chars total)]"
                        )
                m["content"] = content

            intermediate_msgs.append(m)

        if len(intermediate_msgs) >= self.summarize_intermediate_threshold:
            compressed.append(
                {
                    "role": "user",
                    "content": (
                        f"[Context Compaction Notice: Preserved {len(intermediate_msgs)} intermediate turns "
                        f"with {compacted_tools} compacted tool outputs. Recent context continues below.]"
                    ),
                }
            )

        compressed.extend(intermediate_msgs)

        for idx in sorted(tail_indices):
            compressed.append(copy.deepcopy(messages[idx]))

        logger.debug(
            f"[TrajectoryCompressor] Compressed {len(messages)} messages -> {len(compressed)} "
            f"(head: {len(head_indices)}, inter: {len(intermediate_msgs)}, tail: {len(tail_indices)})"
        )
        return compressed


__all__ = [
    "MessageBudgeter",
    "TOOL_PRUNE_MARKER",
    "TrajectoryCompressor",
    "prune_oversized_tool_results",
    "prune_tool_result_content",
    "safe_unicode_slice",
    "safe_unicode_tail",
]
