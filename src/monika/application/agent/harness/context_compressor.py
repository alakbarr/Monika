# ==============================================================================
# File: analysis/harness/context_compressor.py
# ==============================================================================

"""
Multi-Phase Hierarchical Context Compressor (HIGH-4).
Replaces crude static truncation with an intelligent 4-phase pipeline:
1. Deterministic Tool Pruning (strips failed/superseded tool retries and duplicate observations).
2. Protected Boundary Split (preserves initial prompt Head and last 3 turns Tail).
3. Auxiliary Model Summarization (cheap gemini-3.5-flash-lite / rule fallback).
4. Assembly (Head + [Condensed Summary] + Tail).
"""

import copy
import hashlib
import inspect
import json
import logging
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from monika.core.primitives.compaction import infer_compression_profile, normalize_compression_profile

logger = logging.getLogger("TradingAgent.ContextCompressor")
TRADING_SUMMARY_SECTIONS: List[str] = [
    "market_regime",
    "technical_structure",
    "liquidity_pois",
    "intermarket_sentiment",
    "active_hypotheses",
    "established_levels",
    "risk_constraints",
    "completed_actions_evidence",
]

# 8-section standardized general coding/research domain summary schema (P4.2)
GENERAL_CODING_RESEARCH_SECTIONS: List[str] = [
    "task_goal_and_plan",
    "read_files",
    "modified_files",
    "commands_and_exit_codes",
    "test_lint_failures",
    "research_citations_urls",
    "key_findings_decisions",
    "next_steps_pending",
]

_TICKET_REGEX = re.compile(r"\b(?:ticket|order|position)\s*(?:#|id|no\.?)?\s*([0-9]{4,10})\b", re.IGNORECASE)
_SL_TP_REGEX = re.compile(r"\b(SL|TP|Stop\s*Loss|Take\s*Profit)\s*(?:@|:|at|=)?\s*([0-9]+\.[0-9]+)\b", re.IGNORECASE)
_LOT_REGEX = re.compile(r"\b([0-9]+(?:\.[0-9]+)?)\s*(?:lots?|volume)\b", re.IGNORECASE)
_PERCENT_RISK_REGEX = re.compile(r"\b([0-9]+(?:\.[0-9]+)?)\s*%\s*(?:risk|drawdown|equity)\b", re.IGNORECASE)


class FinancialAnchorExtractor:
    """Extracts and preserves deterministic numeric constraints (tickets, SL/TP lists, lots, risk %) across turns."""

    def __init__(self) -> None:
        self._anchors: Dict[str, Any] = {}

    def extract_anchors(self, text: str) -> Dict[str, Any]:
        if not text:
            return {}
        found: Dict[str, Any] = {}
        tickets = sorted({m.group(1) for m in _TICKET_REGEX.finditer(text)})
        if tickets:
            found["tickets"] = tickets

        price_levels: Dict[str, List[float]] = {}
        for m in _SL_TP_REGEX.finditer(text):
            tag = "SL" if "sl" in m.group(1).lower() or "stop" in m.group(1).lower() else "TP"
            try:
                val = float(m.group(2))
                bucket = price_levels.setdefault(tag, [])
                if val not in bucket:
                    bucket.append(val)
            except ValueError:
                logging.getLogger("monika.suppressed").debug("suppressed")
        if price_levels:
            found["price_levels"] = price_levels

        lots: List[float] = []
        for m in _LOT_REGEX.finditer(text):
            try:
                lots.append(float(m.group(1)))
            except ValueError:
                logging.getLogger("monika.suppressed").debug("suppressed")
        if lots:
            found["lots"] = sorted(set(lots))

        risks: List[float] = []
        for m in _PERCENT_RISK_REGEX.finditer(text):
            try:
                risks.append(float(m.group(1)))
            except ValueError:
                logging.getLogger("monika.suppressed").debug("suppressed")
        if risks:
            found["risk_percentages"] = sorted(set(risks))

        for k, v in found.items():
            if isinstance(v, dict):
                dst = self._anchors.setdefault(k, {})
                for sub_k, sub_vals in v.items():
                    merged = dst.setdefault(sub_k, [])
                    for sv in sub_vals:
                        if sv not in merged:
                            merged.append(sv)
            elif isinstance(v, list):
                existing = set(self._anchors.setdefault(k, []))
                existing.update(v)
                self._anchors[k] = sorted(existing)
        return found

    def get_anchors(self) -> Dict[str, Any]:
        return dict(self._anchors)

    def render_anchor_block(self) -> str:
        if not self._anchors:
            return ""
        lines = ["<mechanical-invariants>"]
        if "tickets" in self._anchors:
            lines.append(f"  ACTIVE_TICKETS: {', '.join(str(t) for t in self._anchors['tickets'])}")
        if "price_levels" in self._anchors:
            parts = [f"{k}={','.join(str(x) for x in vals)}" for k, vals in self._anchors["price_levels"].items()]
            lines.append(f"  PRICE_CONSTRAINTS: {', '.join(parts)}")
        if "lots" in self._anchors:
            lines.append(f"  POSITION_SIZING: {', '.join(str(x) + ' lots' for x in self._anchors['lots'])}")
        if "risk_percentages" in self._anchors:
            lines.append(f"  RISK_BOUNDS: {', '.join(str(x) + '%' for x in self._anchors['risk_percentages'])}")
        lines.append("</mechanical-invariants>")
        return "\n".join(lines)

    def clear(self) -> None:
        self._anchors.clear()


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


TOOL_PRUNE_MARKER: str = "\n\n[... tool result middle pruned ...]\n\n"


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

    processed = []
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


def offload_historical_charts(messages: List[dict], retain_recent_turns: int = 2) -> List[dict]:
    """
    Strips heavy base64 image / chart payloads from turns older than `retain_recent_turns`
    assistant turns, replacing them with a compact text description to avoid multimodal context sinks.
    """
    if not messages:
        return messages

    assistant_indices = [i for i, m in enumerate(messages) if m.get("role") == "assistant"]
    cutoff_idx = assistant_indices[-retain_recent_turns] if len(assistant_indices) >= retain_recent_turns else 0

    processed = []
    for i, msg in enumerate(messages):
        if i >= cutoff_idx:
            processed.append(msg)
            continue

        content = msg.get("content")
        if isinstance(content, list):
            new_blocks = []
            has_image = False
            for b in content:
                if isinstance(b, dict) and (b.get("type") in ("image", "image_url") or "inline_data" in b):
                    has_image = True
                    new_blocks.append(
                        {
                            "type": "text",
                            "text": "[CHART/IMAGE OFFLOADED: Historical technical chart visual offloaded to conserve token budget]",
                        }
                    )
                else:
                    new_blocks.append(b)
            if has_image:
                cloned = dict(msg)
                cloned["content"] = new_blocks
                processed.append(cloned)
            else:
                processed.append(msg)
        else:
            processed.append(msg)

    return processed


class ContextCompressor:
    """Multi-Phase Hierarchical Context Compressor for multi-turn LLM ReAct loops."""

    def __init__(
        self,
        settings: Optional[dict] = None,
        aux_client: Optional[Any] = None,
        domain_profile: Optional[str] = None,
    ):
        self.settings = settings or {}
        self.aux_client = aux_client
        self.domain_profile = domain_profile if domain_profile is not None else self.settings.get("domain_profile")
        self._ineffective_compression_count: int = 0
        self._locked_until: float = 0.0
        self.cooldown_seconds: float = float(self.settings.get("compaction_cooldown_seconds", 120.0))

    def _resolve_profile(
        self,
        domain_profile: Optional[str] = None,
        messages: Optional[List[dict]] = None,
    ) -> str:
        effective = domain_profile if domain_profile is not None else self.domain_profile
        return normalize_compression_profile(effective, messages=messages)

    def prune_oversized_tool_results(
        self,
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

    def prune_deterministic_tools(self, messages: List[dict]) -> List[dict]:
        """Phase 1: Deterministic Tool Pruning & Deduplication.

        Identifies tool observations that failed or encountered errors that were
        subsequently retried successfully, prunes redundant bodies, and deduplicates
        identical observations across turns with Unicode code-point safety.
        """
        pruned_messages = copy.deepcopy(messages)

        # Track tools that eventually succeeded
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

        # Prune earlier error messages if superseded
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

        # Deduplicate identical tool observations (preserving newest copy, stubbing older duplicates)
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

    @classmethod
    def distill_initial_bundle_after_turn_1(
        cls,
        messages: List[dict],
        turn: int = 1,
        preserve_kv_cache: bool = False,
    ) -> List[dict]:
        """
        P0 Token Optimization: Prunes the verbose 50k character raw prefetch bundle
        from messages[0] once Turn 1 has completed.
        Retains core anchors, regime, and macro bias while compressing thousands of raw candle rows.
        If preserve_kv_cache is True, returns messages unmodified to prevent invalidating
        server-side KV-cache at token 0.
        """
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
        if not marker:
            return messages

        if "[PRE-FETCHED DATA DISTILLED]" in content:
            return messages

        # Split before and after marker
        parts = content.split(marker, 1)
        prefix = parts[0]
        bundle_body = parts[1]

        # Extract essential summary lines (regime, bias, ATR, fundamental brief)
        lines = bundle_body.strip().split("\n")
        retained_lines = []
        for line in lines:
            l_lower = line.lower()
            if any(
                k in l_lower
                for k in (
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
            ):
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
        """
        Verifies whether splitting messages at split_idx keeps all tool-use/tool-result pairs balanced.
        Returns True if no step is severed across the boundary.
        """
        if split_idx <= 0 or split_idx >= len(messages):
            return True

        # Preceding message has open tool_calls/tool_use but next message is not yet included
        prev_msg = messages[split_idx - 1]
        p_calls = prev_msg.get("tool_calls") or []
        p_content = prev_msg.get("content")
        has_tool_use = bool(p_calls)
        if not has_tool_use and isinstance(p_content, list):
            has_tool_use = any(isinstance(b, dict) and b.get("type") in ("tool_use", "tool_call") for b in p_content)

        if has_tool_use:
            return False

        # Current message is a tool result, which means preceding assistant was before the split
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

    def _snap_boundary(self, messages: List[dict], split_idx: int) -> int:
        """Snaps split index to ensure tool-pair integrity (prevents orphaned tool_use or tool_result)."""
        if split_idx <= 1 or split_idx >= len(messages):
            return split_idx

        # If split_idx lands on a message containing tool_result or role=="tool",
        # walk back to include the initiating assistant turn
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
                    return res_idx if self.is_balanced_tool_boundary(messages, res_idx) else max(1, res_idx - 1)
                elif prev_role in ("tool", "user"):
                    curr -= 1
                else:
                    break
            res_idx = max(1, curr - 1)
            return res_idx if self.is_balanced_tool_boundary(messages, res_idx) else max(1, res_idx - 1)

        # If preceding message has tool_use or tool_calls, shift back to keep pair intact
        prev_msg = messages[split_idx - 1]
        prev_content = prev_msg.get("content")
        has_tool_use = False
        if "tool_calls" in prev_msg and prev_msg["tool_calls"]:
            has_tool_use = True
        elif isinstance(prev_content, list):
            has_tool_use = any(isinstance(b, dict) and b.get("type") in ("tool_use", "tool_call") for b in prev_content)
        if has_tool_use and split_idx > 1:
            res_idx = split_idx - 1
            return res_idx if self.is_balanced_tool_boundary(messages, res_idx) else max(1, res_idx - 1)

        return split_idx

    def _feasibility_skip(self, messages: List[dict], min_chars: int = 4000) -> bool:
        """Skip expensive auxiliary LLM summarization if middle turns are small (< 4000 chars / 1000 tokens)."""
        total_chars = sum(len(str(m.get("content", ""))) for m in messages)
        return total_chars < min_chars

    def _extract_existing_summary(self, middle_messages: List[dict]) -> Tuple[Optional[str], List[dict]]:
        """Extract existing condensed summary to chain iteratively across long multi-turn runs."""
        existing_summary = None
        filtered = []
        for m in middle_messages:
            cnt = str(m.get("content", ""))
            if "<compacted-summary>" in cnt:
                match = re.search(r"<compacted-summary>(.*?)</compacted-summary>", cnt, re.DOTALL)
                if match:
                    existing_summary = match.group(1).strip()
                else:
                    filtered.append(m)
            elif "[CONDENSED CONTEXT SUMMARY" in cnt:
                match = re.search(r"\[CONDENSED CONTEXT SUMMARY —.*?\]\n(.*?)\n\[END SUMMARY", cnt, re.DOTALL)
                if match:
                    existing_summary = match.group(1).strip()
                else:
                    filtered.append(m)
            else:
                filtered.append(m)
        return existing_summary, filtered

    def split_boundaries(self, messages: List[dict], tail_turns: int = 3) -> Tuple[List[dict], List[dict], List[dict]]:
        """Phase 2: Protected Boundary Split with Warm-Prefix Preservation and Tool-Pair Snap.

        Preserves:
        - Head: Leading invariant turns (initial system prompt AND initial user task instruction).
        - Tail: Last `tail_turns` assistant turns + their tool observations (snapped).
        - Middle: The intermediate exploration history to be compressed.
        """
        # Warm-Prefix Preservation: Preserve initial system prompt AND initial user instruction
        head = []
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

        # Find starting index for Tail (last tail_turns assistant messages)
        assistant_indices = [i for i, m in enumerate(messages) if m.get("role") == "assistant"]

        if len(assistant_indices) >= tail_turns:
            tail_start = assistant_indices[-tail_turns]
        else:
            tail_start = max(len(head), len(messages) - (tail_turns * 2))

        tail_start = max(len(head), tail_start)
        # Snap boundary to guarantee tool-use / tool-result pair integrity
        tail_start = self._snap_boundary(messages, tail_start)

        middle = messages[len(head) : tail_start]
        tail = messages[tail_start:]

        return head, middle, tail

    def _extract_structured_trading_sections(self, messages: List[dict]) -> Dict[str, List[str]]:
        """Extract facts classified into 8 standardized trading domain sections."""
        categorized: Dict[str, List[str]] = {sec: [] for sec in TRADING_SUMMARY_SECTIONS}
        seen: set = set()

        for msg in messages:
            content = msg.get("content", "")
            text = ""
            if isinstance(content, str):
                text = content
            elif isinstance(content, list):
                text = " ".join(str(b.get("content", "")) for b in content if isinstance(b, dict))

            # Rule patterns mapped to sections
            section_patterns = [
                # 1. Market Regime
                ("market_regime", r"(DXY\s*[:=]\s*\d+\.?\d*)"),
                ("market_regime", r"(VIX\s*[:=]\s*\d+\.?\d*)"),
                ("market_regime", r"(regime\s*[:=]\s*[A-Z_]+)"),
                ("market_regime", r"(macro\s*[:=]\s*[^,\n\.]+)"),
                # 2. Technical Structure
                ("technical_structure", r"(ATR(?:_14)?\s*[:=]\s*\d+\.?\d*)"),
                ("technical_structure", r"(RSI(?:_14)?\s*[:=]\s*\d+\.?\d*)"),
                ("technical_structure", r"(BOS\s*[:=]\s*[^,\n\.]+)"),
                ("technical_structure", r"(ChoCH\s*[:=]\s*[^,\n\.]+)"),
                ("technical_structure", r"(trend\s*[:=]\s*(?:bullish|bearish|neutral|ranging))"),
                # 3. Liquidity POIs
                ("liquidity_pois", r"((?:order\s*block|OB)\s*[:=]\s*[^,\n\.]+)"),
                ("liquidity_pois", r"((?:FVG|fair\s*value\s*gap)\s*[:=]\s*[^,\n\.]+)"),
                ("liquidity_pois", r"((?:liquidity|sweep)\s*[:=]\s*[^,\n\.]+)"),
                ("liquidity_pois", r"(Asian\s*(?:range|high|low)\s*[:=]\s*[^,\n\.]+)"),
                # 4. Intermarket Sentiment
                ("intermarket_sentiment", r"((?:yield|10Y|treasury)\s*[:=]\s*[^,\n\.]+)"),
                ("intermarket_sentiment", r"(COT\s*[:=]\s*[^,\n\.]+)"),
                ("intermarket_sentiment", r"(sentiment\s*[:=]\s*[^,\n\.]+)"),
                # 5. Active Hypotheses
                ("active_hypotheses", r"(bias\s*[:=]\s*(?:bullish|bearish|neutral))"),
                ("active_hypotheses", r"(confluence(?:\s*score)?\s*[:=]\s*[^,\n\.]+)"),
                ("active_hypotheses", r"(thesis\s*[:=]\s*[^,\n\.]+)"),
                # 6. Established Levels
                ("established_levels", r"(\b[A-Z]{3,6}\b\s*price\s*[:=]\s*\d+\.?\d*)"),
                ("established_levels", r"(Stop\s*Loss\s*[:=]\s*\d+\.?\d*)"),
                ("established_levels", r"(Take\s*Profit\s*[:=]\s*\d+\.?\d*)"),
                ("established_levels", r"(invalidation\s*[:=]\s*[^,\n\.]+)"),
                ("established_levels", r"(entry\s*[:=]\s*\d+\.?\d*)"),
                # 7. Risk Constraints
                ("risk_constraints", r"((?:lot\s*size|lots)\s*[:=]\s*\d+\.?\d*)"),
                ("risk_constraints", r"(R:R\s*[:=]\s*\d+\.?\d*)"),
                ("risk_constraints", r"(ADR\s*[:=]\s*[^,\n\.]+)"),
                ("risk_constraints", r"(max\s*risk\s*[:=]\s*[^,\n\.]+)"),
                # 8. Completed Actions Evidence
                ("completed_actions_evidence", r"((?:action|verified|tool)\s*[:=]\s*[^,\n\.]+)"),
            ]

            for sec, pat in section_patterns:
                matches = re.findall(pat, text, re.IGNORECASE)
                for m in matches:
                    f = m.strip()
                    if f and f.lower() not in seen:
                        seen.add(f.lower())
                        categorized[sec].append(f)

        return categorized

    @staticmethod
    def _extract_message_text(msg: dict) -> str:
        """Flatten string or block-list message content cleanly into searchable plain text."""
        content = msg.get("content", "")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts: List[str] = []
            for block in content:
                if isinstance(block, dict):
                    parts.append(str(block.get("content", "") or block.get("text", "")))
                else:
                    parts.append(str(block))
            return " ".join(p for p in parts if p)
        return str(content or "")

    @staticmethod
    def _extract_tool_calls(msg: dict) -> List[Tuple[str, Dict[str, Any]]]:
        """Extract normalized `(tool_name, args_dict)` pairs from OpenAI or Anthropic tool blocks."""
        extracted: List[Tuple[str, Dict[str, Any]]] = []
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function", {}) if isinstance(tc, dict) else getattr(tc, "function", None)
            fn_name = str(fn.get("name", "") if isinstance(fn, dict) else getattr(fn, "name", ""))
            raw_args = fn.get("arguments", "{}") if isinstance(fn, dict) else getattr(fn, "arguments", "{}")
            parsed_args: Dict[str, Any] = {}
            if isinstance(raw_args, dict):
                parsed_args = raw_args
            elif isinstance(raw_args, str):
                try:
                    loaded = json.loads(raw_args)
                    if isinstance(loaded, dict):
                        parsed_args = loaded
                except Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")
            if fn_name:
                extracted.append((fn_name, parsed_args))
        content = msg.get("content")
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    nm = str(block.get("name", ""))
                    inp = block.get("input", {})
                    extracted.append((nm, inp if isinstance(inp, dict) else {}))
        return extracted

    def _extract_structured_coding_research_sections(
        self,
        messages: List[dict],
        todo_state: Optional[Any] = None,
        plan_state: Optional[Any] = None,
    ) -> Dict[str, List[str]]:
        """Extract facts classified into 8 general coding & research summary sections."""
        categorized: Dict[str, List[str]] = {sec: [] for sec in GENERAL_CODING_RESEARCH_SECTIONS}
        seen: Dict[str, set[str]] = {sec: set() for sec in GENERAL_CODING_RESEARCH_SECTIONS}

        def _add(sec: str, value: str, cap: int = 20) -> None:
            cleaned = value.strip()
            if not cleaned:
                return
            key = cleaned.lower()
            if key not in seen[sec] and len(categorized[sec]) < cap:
                seen[sec].add(key)
                categorized[sec].append(cleaned)

        for p in self._extract_read_files(messages):
            _add("read_files", p, cap=30)
        for p in self._extract_modified_files(messages):
            _add("modified_files", p, cap=30)

        if plan_state is not None:
            _add("task_goal_and_plan", f"PlanState: {str(plan_state)[:300]}")
        if todo_state is not None:
            _add("task_goal_and_plan", f"TodoState: {str(todo_state)[:300]}")

        for idx, msg in enumerate(messages):
            role = str(msg.get("role", "")).lower()
            text = self._extract_message_text(msg)
            if idx == 0 and role == "user" and text.strip():
                _add("task_goal_and_plan", f"Objective: {text.strip()[:240]}")

            for fn_name, parsed in self._extract_tool_calls(msg):
                low = fn_name.lower()
                if any(k in low for k in ("terminal", "execute_code", "run_saved_script")):
                    cmd = parsed.get("command") or parsed.get("cmd") or parsed.get("script_name") or parsed.get("code")
                    if cmd:
                        _add("commands_and_exit_codes", f"cmd[{fn_name}]: {str(cmd).strip()[:160]}")
                elif any(k in low for k in ("plan_mode", "propose_plan", "manage_todo", "todo_write")):
                    summary_arg = (
                        parsed.get("title") or parsed.get("plan") or parsed.get("todos") or parsed.get("status")
                    )
                    if summary_arg is not None:
                        _add("task_goal_and_plan", f"{fn_name}: {str(summary_arg)[:200]}")

            for m_exit in re.findall(
                r"(?:exit\s*code|returncode|Command\s+exited\s+with\s+code)[:=\s]+(-?\d+)",
                text,
                re.IGNORECASE,
            ):
                _add("commands_and_exit_codes", f"exit_code={m_exit}")
            if role == "tool":
                for line in text.splitlines():
                    if re.search(
                        r"(exit\s*code|returncode|status[:=]\s*(?:success|failed|error))", line, re.IGNORECASE
                    ):
                        _add("commands_and_exit_codes", line.strip()[:180])

            for pat in (
                r"(FAILED\s+[^\n]{4,180})",
                r"(\b\d+\s+failed(?:,\s*\d+\s+passed)?[^\n]{0,100})",
                r"((?:AssertionError|SyntaxError|TypeError|ValueError|RuntimeError)[^\n]{0,180})",
                r"(\b[A-Z][A-Za-z0-9_/\.\-]+\.py:\d+:\s*(?:error|[EWFI]\d{3,4})[^\n]{0,160})",
                r"(pyright[^\n]{0,120}\berror\b[^\n]{0,120})",
                r"(ruff[^\n]{0,120}(?:\b[EWFI]\d{3,4}\b|error)[^\n]{0,120})",
            ):
                for m_fail in re.findall(pat, text, re.IGNORECASE):
                    _add("test_lint_failures", m_fail[:200])

            for url in re.findall(r"https?://[^\s<>\"'\)\]]+", text):
                _add("research_citations_urls", url.rstrip(".,;"))
            for doi in re.findall(r"\bdoi:\s*10\.\d{4,9}/[^\s<>\"'\)]+", text, re.IGNORECASE):
                _add("research_citations_urls", doi)
            for arxiv in re.findall(r"\barXiv:\d{4}\.\d{4,5}(?:v\d+)?\b", text, re.IGNORECASE):
                _add("research_citations_urls", arxiv)

            for m_plan in re.findall(
                r"(?:<plan-mode>|PlanMode|TodoState|\[(in_progress|pending|completed)\])\s*([^\n]{3,180})",
                text,
                re.IGNORECASE,
            ):
                status_tag, detail = m_plan
                label = f"[{status_tag}] {detail}" if status_tag else detail
                if status_tag and status_tag.lower() in ("in_progress", "pending"):
                    _add("next_steps_pending", label[:180])
                _add("task_goal_and_plan", label[:180])

            for m_find in re.findall(
                r"(?:finding|decision|root\s+cause|conclusion|verified)\s*:\s*([^\n]{4,180})",
                text,
                re.IGNORECASE,
            ):
                _add("key_findings_decisions", m_find[:180])

            for m_next in re.findall(
                r"(?:next\s+step|remaining|todo)\s*:\s*([^\n]{4,180})",
                text,
                re.IGNORECASE,
            ):
                _add("next_steps_pending", m_next[:180])

        return categorized

    def _extract_deterministic_facts(
        self,
        messages: List[dict],
        domain_profile: Optional[str] = None,
    ) -> List[str]:
        """Fallback rule-based extraction when auxiliary LLM is unavailable."""
        resolved_profile = self._resolve_profile(domain_profile, messages=messages)
        if resolved_profile == "general_coding_research":
            categorized = self._extract_structured_coding_research_sections(messages)
            facts: List[str] = []
            for sec in (
                "task_goal_and_plan",
                "read_files",
                "modified_files",
                "commands_and_exit_codes",
                "test_lint_failures",
                "research_citations_urls",
                "key_findings_decisions",
                "next_steps_pending",
            ):
                for item in categorized.get(sec, []):
                    facts.append(f"[{sec}] {item}")
                    if len(facts) >= 25:
                        return facts
            return facts

        facts = []
        for msg in messages:
            content = msg.get("content", "")
            text = ""
            if isinstance(content, str):
                text = content
            elif isinstance(content, list):
                text = " ".join(str(b.get("content", "")) for b in content if isinstance(b, dict))

            # Extract key numbers, levels, indicators
            patterns = [
                r"(\b[A-Z]{3,6}\b\s*price\s*[:=]\s*\d+\.?\d*)",
                r"(ATR(?:_14)?\s*[:=]\s*\d+\.?\d*)",
                r"(RSI(?:_14)?\s*[:=]\s*\d+\.?\d*)",
                r"(DXY\s*[:=]\s*\d+\.?\d*)",
                r"(VIX\s*[:=]\s*\d+\.?\d*)",
                r"(Stop\s*Loss\s*[:=]\s*\d+\.?\d*)",
                r"(Take\s*Profit\s*[:=]\s*\d+\.?\d*)",
                r"(bias\s*[:=]\s*(?:bullish|bearish|neutral))",
                r"(regime\s*[:=]\s*[A-Z_]+)",
            ]
            for p in patterns:
                matches = re.findall(p, text, re.IGNORECASE)
                for m in matches:
                    f = m.strip()
                    if f and f not in facts:
                        facts.append(f)
                        if len(facts) >= 25:
                            return facts
        return facts

    def _extract_read_files(self, messages: List[dict]) -> List[str]:
        """Extract files read from tool arguments or text."""
        read_set = set()
        for m in messages:
            text_str = self._extract_message_text(m)
            for fn_name, parsed in self._extract_tool_calls(m):
                if any(k in fn_name.lower() for k in ("read", "view", "grep", "search_files")):
                    p = (
                        parsed.get("Path")
                        or parsed.get("path")
                        or parsed.get("file_path")
                        or parsed.get("target_file")
                        or parsed.get("TargetFile")
                        or parsed.get("filename")
                    )
                    if p:
                        read_set.add(str(p))
            for m_path in re.findall(
                r"(?:read|opened|reading|viewed)\s+[`'\"]?([a-zA-Z0-9_\-\./\\:]+\.[a-zA-Z0-9]{1,8})[`'\"]?",
                text_str,
                re.IGNORECASE,
            ):
                read_set.add(m_path.strip())
        return sorted(read_set)

    def _extract_modified_files(self, messages: List[dict]) -> List[str]:
        """Extract files modified or written from tool arguments or text."""
        mod_set = set()
        for m in messages:
            text_str = self._extract_message_text(m)
            for fn_name, parsed in self._extract_tool_calls(m):
                if any(k in fn_name.lower() for k in ("edit", "write", "patch", "modify", "apply_file_patch")):
                    p = (
                        parsed.get("Path")
                        or parsed.get("path")
                        or parsed.get("file_path")
                        or parsed.get("target_file")
                        or parsed.get("TargetFile")
                        or parsed.get("filename")
                    )
                    if p:
                        mod_set.add(str(p))
            for m_path in re.findall(
                r"(?:edited|modified|written|patched|\+\+\+\s+b/|Update File:|Add File:)\s*[`'\"]?([a-zA-Z0-9_\-\./\\:]+\.[a-zA-Z0-9]{1,8})[`'\"]?",
                text_str,
                re.IGNORECASE,
            ):
                mod_set.add(m_path.strip())
        return sorted(mod_set)

    @staticmethod
    def _build_summarization_directive(resolved_profile: str, *, replay_mode: bool = False) -> str:
        """Build domain-specific summarization prompt directive without duplicating templates."""
        target_ref = "the conversation ABOVE" if replay_mode else "the following intermediate conversation"
        if resolved_profile == "general_coding_research":
            return (
                f"You are an expert software engineering and deep-research context compactor. Summarize {target_ref} "
                "into the 8 standardized sections using concise Markdown engineering bullets "
                "(zero fluff; preserve exact file paths, command exit codes, failing test/lint diagnostics, URLs, DOIs, "
                "arXiv IDs, and active PlanMode/TodoState items verbatim):\n"
                "## Task Goal & Active Plan\n"
                "## Read Files\n"
                "## Modified Files\n"
                "## Commands & Exit Codes\n"
                "## Test & Lint Failures\n"
                "## Research Citations & URLs\n"
                "## Key Findings & Decisions\n"
                "## Next Steps & Pending Tasks\n"
                "Enclose the entire Markdown output within <compacted-summary>...</compacted-summary>."
            )
        return (
            f"You are an expert quantitative trading context compactor. Condense {target_ref} into "
            "the 8 standardized sections using concise Markdown engineering bullets "
            "(zero fluff, exact numbers, timestamps, and prices preserved verbatim):\n"
            "## Primary Objective & Active Thesis\n"
            "## Quantitative & Macro Regime\n"
            "## Market Structure & Liquidity POIs\n"
            "## Completed Actions & Established Evidence\n"
            "## Open Positions & Risk Gate Status\n"
            "## Pending Jobs & Deferred Tasks\n"
            "## Next Step\n"
            "## Critical Constraints & Context\n"
            "Enclose the entire Markdown output within <compacted-summary>...</compacted-summary>."
        )

    @staticmethod
    def _append_profile_meta_blocks(
        summary_str: str,
        resolved_profile: str,
        read_files: List[str],
        modified_files: List[str],
        categorized: Dict[str, List[str]],
    ) -> str:
        """Append deterministic XML meta-blocks if omitted by auxiliary LLM output."""
        if "<compacted-summary>" not in summary_str:
            summary_str = f"<compacted-summary>\n{summary_str}\n</compacted-summary>"

        extra_blocks: List[str] = []
        if read_files and "<read-files>" not in summary_str:
            extra_blocks.append("<read-files>\n" + "\n".join(f"- {f}" for f in read_files) + "\n</read-files>")
        if modified_files and "<modified-files>" not in summary_str:
            extra_blocks.append(
                "<modified-files>\n" + "\n".join(f"- {f}" for f in modified_files) + "\n</modified-files>"
            )

        if resolved_profile == "general_coding_research":
            cmd_exits = categorized.get("commands_and_exit_codes", [])
            if cmd_exits and "<commands-and-exit-codes>" not in summary_str:
                extra_blocks.append(
                    "<commands-and-exit-codes>\n"
                    + "\n".join(f"- {item}" for item in cmd_exits[:15])
                    + "\n</commands-and-exit-codes>"
                )
            failures = categorized.get("test_lint_failures", [])
            if failures and "<test-lint-failures>" not in summary_str:
                extra_blocks.append(
                    "<test-lint-failures>\n" + "\n".join(f"- {item}" for item in failures) + "\n</test-lint-failures>"
                )
            citations = categorized.get("research_citations_urls", [])
            if citations and "<research-citations>" not in summary_str:
                extra_blocks.append(
                    "<research-citations>\n" + "\n".join(f"- {item}" for item in citations) + "\n</research-citations>"
                )
            plan_items = categorized.get("task_goal_and_plan", []) + categorized.get("next_steps_pending", [])
            if plan_items and "<plan-todo-state>" not in summary_str:
                dedup_plan = list(dict.fromkeys(plan_items))
                extra_blocks.append(
                    "<plan-todo-state>\n" + "\n".join(f"- {item}" for item in dedup_plan[:15]) + "\n</plan-todo-state>"
                )
        else:
            established_levels = categorized.get("established_levels", [])
            if established_levels and "<established_levels>" not in summary_str:
                extra_blocks.append(
                    "<established_levels>\n"
                    + "\n".join(f"- {lvl}" for lvl in established_levels)
                    + "\n</established_levels>"
                )

        if extra_blocks:
            summary_str = f"{summary_str}\n" + "\n".join(extra_blocks)
        return summary_str

    async def summarize_middle(
        self,
        middle_messages: List[dict],
        domain_profile: Optional[str] = None,
    ) -> str:
        """Phase 3: Auxiliary Model Summarization with Iterative Chaining.

        Summarizes middle conversation turns into the active domain's 8-section structured schema
        using an ultra-cheap model (gemini-3.5-flash-lite, thinking: none)
        or falls back to rule extraction structured into the domain sections.
        """
        if not middle_messages:
            return "No intermediate turns to summarize."

        resolved_profile = self._resolve_profile(domain_profile, messages=middle_messages)
        existing_summary, clean_middle = self._extract_existing_summary(middle_messages)
        facts = self._extract_deterministic_facts(clean_middle, domain_profile=resolved_profile)
        if resolved_profile == "general_coding_research":
            categorized = self._extract_structured_coding_research_sections(clean_middle)
            section_order = GENERAL_CODING_RESEARCH_SECTIONS
            read_files = categorized.get("read_files", [])
            modified_files = categorized.get("modified_files", [])
        else:
            categorized = self._extract_structured_trading_sections(clean_middle)
            section_order = TRADING_SUMMARY_SECTIONS
            read_files = self._extract_read_files(clean_middle)
            modified_files = self._extract_modified_files(clean_middle)
        established_levels = categorized.get("established_levels", [])

        # Feasibility check: only invoke aux LLM if middle has substantial content or aux_client is explicitly provided
        should_call_llm = self.aux_client is not None or not self._feasibility_skip(clean_middle)

        client = self.aux_client
        if client is None and should_call_llm:
            try:
                from monika.application.bootstrap import resolve_port
                from monika.domain.ports.model_provider_port import ModelProviderGatewayPort

                provider_port = resolve_port("model_provider_port", ModelProviderGatewayPort)
                try:
                    client = provider_port.resolve_client_for_role("summarizer", self.settings or {})
                except Exception:
                    client = provider_port.resolve_client_for_role("context_compaction", self.settings or {})
            except Exception:
                client = None

        if should_call_llm and client and hasattr(client, "generate"):
            try:
                # Build concise middle text representation (up to 2,000 chars per message, up to 40 messages)
                snippets = []
                for m in clean_middle:
                    role = m.get("role", "unknown")
                    cnt = str(m.get("content", ""))[:2000]
                    snippets.append(f"[{role}]: {cnt}")
                chunk = "\n".join(snippets[:40])

                prompt_parts = []
                if existing_summary:
                    prompt_parts.append(f"PREVIOUS CONTEXT SUMMARY:\n{existing_summary}")
                prompt_parts.append(f"{self._build_summarization_directive(resolved_profile)}\n\n{chunk}")
                prompt = "\n\n".join(prompt_parts)
                summary = await client.generate(prompt, max_tokens=450)
                if summary and len(summary.strip()) > 30:
                    return self._append_profile_meta_blocks(
                        summary.strip(),
                        resolved_profile=resolved_profile,
                        read_files=read_files,
                        modified_files=modified_files,
                        categorized=categorized,
                    )
            except Exception as e:
                logger.debug(f"Auxiliary model summarization failed, falling back to rule extraction: {e}")

        # Fallback deterministic summary with 8-section structured format + read/modified files
        lines = [
            "Key established facts from prior turns:",
            "<compacted-summary>",
        ]
        if existing_summary:
            lines.append(f"  • Prior Summary: {existing_summary[:200]}")
        for sec in section_order:
            items = categorized.get(sec, [])
            if items:
                lines.append(f"  <{sec}>")
                for item in items:
                    lines.append(f"    • {item}")
                lines.append(f"  </{sec}>")
            elif sec == "established_levels" and established_levels:
                lines.append("  <established_levels>")
                for lvl in established_levels:
                    lines.append(f"    • {lvl}")
                lines.append("  </established_levels>")

        # If any unclassified flat facts remain, include them
        classified_items = {item for sublist in categorized.values() for item in sublist}
        unclassified = [f for f in facts if f not in classified_items]
        if unclassified:
            lines.extend(f"  • {f}" for f in unclassified)
        lines.append("</compacted-summary>")

        if read_files:
            lines.append("<read-files>\n" + "\n".join(f"- {f}" for f in read_files) + "\n</read-files>")
        if modified_files:
            lines.append("<modified-files>\n" + "\n".join(f"- {f}" for f in modified_files) + "\n</modified-files>")

        return "\n".join(lines)

    async def summarize_with_replay_prefix(
        self,
        head: List[dict],
        middle: List[dict],
        client: Optional[Any] = None,
        domain_profile: Optional[str] = None,
    ) -> str:
        """
        Phase 3 (Optimized): Replay-Prefix KV-Cache Preserving Summarization.
        Structures compaction as an append-only extension of the active conversation prefix (Head + Middle),
        achieving maximum KV-cache hit rate on primary models.
        Falls back cleanly to summarize_middle if client does not support message replay or fails.
        """
        resolved_profile = self._resolve_profile(domain_profile, messages=head + middle)
        if not client:
            return await self.summarize_middle(middle, domain_profile=resolved_profile)

        from collections.abc import Callable

        generate_fn: Optional[Callable[..., Any]] = getattr(client, "generate_from_messages", None) or getattr(
            client, "run_agent_from_messages", None
        )
        if not callable(generate_fn):
            return await self.summarize_middle(middle, domain_profile=resolved_profile)

        _existing_summary, clean_middle = self._extract_existing_summary(middle)
        if resolved_profile == "general_coding_research":
            categorized = self._extract_structured_coding_research_sections(clean_middle)
            read_files = categorized.get("read_files", [])
            modified_files = categorized.get("modified_files", [])
        else:
            categorized = self._extract_structured_trading_sections(clean_middle)
            read_files = self._extract_read_files(clean_middle)
            modified_files = self._extract_modified_files(clean_middle)

        compaction_directive = self._build_summarization_directive(resolved_profile, replay_mode=True)

        replay_messages = list(head) + list(clean_middle) + [{"role": "user", "content": compaction_directive}]
        try:
            resp = await generate_fn(messages=replay_messages, max_tokens=450)
            summary_text = getattr(resp, "content", str(resp))
            if isinstance(summary_text, list):
                summary_text = " ".join(
                    str(b.get("text", "")) for b in summary_text if isinstance(b, dict) and b.get("type") == "text"
                )
            summary_str = str(summary_text).strip()
            if len(summary_str) > 30:
                return self._append_profile_meta_blocks(
                    summary_str,
                    resolved_profile=resolved_profile,
                    read_files=read_files,
                    modified_files=modified_files,
                    categorized=categorized,
                )
        except Exception as e:
            logger.debug(
                f"[ContextCompressor] Replay prefix summarization failed, falling back to modular summarizer: {e}"
            )

        return await self.summarize_middle(middle, domain_profile=resolved_profile)

    async def compress(
        self,
        messages: List[dict],
        max_context_chars: int = 100000,
        tail_turns: int = 3,
        primary_client: Optional[Any] = None,
        domain_profile: Optional[str] = None,
    ) -> List[dict]:
        """Phase 4: Assembly.

        Executes full 4-phase context compression pipeline:
        1. Feasibility Skip: Ignore small contexts (< 1000 tokens / max_context_chars).
        2. Prune redundant tool outputs.
        3. Split into Head, Middle, Tail (tool-pair snapped).
        4. Summarize Middle via aux model / rules with iterative chaining (or replay-prefix).
        5. Assemble Head + [Condensed Summary Message] + Tail.
        """
        resolved_profile = self._resolve_profile(domain_profile, messages=messages)
        total_chars = sum(len(str(m.get("content", ""))) for m in messages)
        if total_chars <= max_context_chars:
            return messages

        # Phase 0: Offload historical high-res charts older than 2 turns to eliminate multimodal sinks
        messages = offload_historical_charts(messages, retain_recent_turns=2)

        # Stage 0: Deterministic model-free pruning of oversized tool results (> 8192 chars)
        messages = prune_oversized_tool_results(messages)

        total_chars = sum(len(str(m.get("content", ""))) for m in messages)
        if total_chars <= max_context_chars:
            return messages

        if time.time() < self._locked_until:
            logger.warning("[ContextCompressor] Anti-thrashing circuit breaker active; skipping compaction.")
            return messages

        # Phase 1: Deterministic Tool Pruning
        pruned = self.prune_deterministic_tools(messages)

        # Phase 2: Protected Boundary Split
        head, middle, tail = self.split_boundaries(pruned, tail_turns=tail_turns)
        if not middle:
            assembled = head + tail
            chars_after = sum(len(str(m.get("content", ""))) for m in assembled)
            reduction_ratio = (total_chars - chars_after) / max(total_chars, 1)
            if reduction_ratio < 0.10:
                self._ineffective_compression_count += 1
                if self._ineffective_compression_count >= 2:
                    self._locked_until = time.time() + self.cooldown_seconds
                    logger.warning(
                        f"[ContextCompressor] Anti-thrashing circuit breaker tripped: "
                        f"2 consecutive ineffective compactions ({reduction_ratio:.1%} reduction). "
                        f"Locked for {self.cooldown_seconds}s."
                    )
            else:
                self._ineffective_compression_count = 0
            return assembled

        # Phase 3: Auxiliary Model Summarization (with Replay-Prefix KV-Cache Optimization)
        if primary_client:
            summary_text = await self.summarize_with_replay_prefix(
                head, middle, client=primary_client, domain_profile=resolved_profile
            )
        else:
            summary_text = await self.summarize_middle(middle, domain_profile=resolved_profile)

        # Phase 4: Assembly
        summary_message = {
            "role": "user",
            "content": (
                "[CONDENSED CONTEXT SUMMARY — intermediate turns compressed for context budget]\n"
                f"{summary_text}\n"
                "[END SUMMARY — continue analysis with recent observations below]"
            ),
        }

        assembled = head + [summary_message] + tail
        chars_after = sum(len(str(m.get("content", ""))) for m in assembled)
        reduction_ratio = (total_chars - chars_after) / max(total_chars, 1)

        if reduction_ratio < 0.10:
            self._ineffective_compression_count += 1
            if self._ineffective_compression_count >= 2:
                self._locked_until = time.time() + self.cooldown_seconds
                logger.warning(
                    f"[ContextCompressor] Anti-thrashing circuit breaker tripped: "
                    f"2 consecutive ineffective compactions ({reduction_ratio:.1%} reduction). "
                    f"Locked for {self.cooldown_seconds}s."
                )
        else:
            self._ineffective_compression_count = 0

        logger.info(
            f"[ContextCompressor] Compressed {len(messages)} messages ({total_chars} chars) "
            f"-> {len(assembled)} messages ({chars_after} chars, {reduction_ratio:.1%} freed)."
        )
        return assembled

    async def recover_from_overflow_4stage(
        self,
        messages: List[dict],
        max_context_chars: int = 100000,
        primary_client: Optional[Any] = None,
        domain_profile: Optional[str] = None,
    ) -> Tuple[List[dict], int]:
        """
        Execute deterministic 4-stage context overflow recovery until within `max_context_chars`:
          Stage 1: Offload historical charts/images (retain only most recent turn).
          Stage 2: Prune oversized & redundant tool outputs.
          Stage 3: Replay-prefix / auxiliary summarization preserving mechanical anchors.
          Stage 4: Balanced message halving along tool-call boundaries.
        Returns `(recovered_messages, stage_reached)` where `stage_reached` is 0..4.
        """
        resolved_profile = self._resolve_profile(domain_profile, messages=messages)

        def _chars(msgs: List[dict]) -> int:
            return sum(len(str(m.get("content", ""))) for m in msgs)

        if _chars(messages) <= max_context_chars:
            return messages, 0

        # Stage 1: Image offload
        current = offload_historical_charts(messages, retain_recent_turns=1)
        if _chars(current) <= max_context_chars:
            return current, 1

        # Stage 2: Prune stale/oversized tool outputs
        current = prune_oversized_tool_results(current, threshold_chars=4096, head_chars=2048, tail_chars=512)
        current = self.prune_deterministic_tools(current)
        if _chars(current) <= max_context_chars:
            return current, 2

        # Stage 3: Replay-prefix / structured summary preserving mechanical anchors
        current = await self.compress(
            current,
            max_context_chars=max_context_chars,
            tail_turns=2,
            primary_client=primary_client,
            domain_profile=resolved_profile,
        )
        if _chars(current) <= max_context_chars:
            return current, 3

        # Stage 4: Balanced message halving on valid tool boundaries
        system_msgs = [m for m in current if m.get("role") in ("system", "developer")]
        non_sys = [m for m in current if m.get("role") not in ("system", "developer")]
        while len(non_sys) > 3 and _chars(system_msgs + non_sys) > max_context_chars:
            mid = max(1, len(non_sys) // 2)
            snapped = self._snap_boundary(non_sys, mid)
            if snapped >= len(non_sys):
                snapped = max(1, len(non_sys) - 1)
            dropped = non_sys[:snapped]
            anchors = self._extract_deterministic_facts(dropped, domain_profile=resolved_profile)
            anchor_note = f" Preserved anchors: {'; '.join(anchors[:8])}" if anchors else ""
            marker = {
                "role": "user",
                "content": f"[OVERFLOW RECOVERY STAGE 4: Balanced halving compacted {len(dropped)} messages.{anchor_note}]",
            }
            non_sys = [marker] + non_sys[snapped:]
        return system_msgs + non_sys, 4


is_balanced_tool_boundary = ContextCompressor.is_balanced_tool_boundary


class ContextCompressorRuntime:
    """Manages process singleton ContextCompressor instance."""

    compressor: Optional[ContextCompressor] = None

    @classmethod
    def get(
        cls,
        settings: Optional[Dict[str, Any]] = None,
        aux_client: Optional[Any] = None,
        domain_profile: Optional[str] = None,
    ) -> ContextCompressor:
        if cls.compressor is None:
            cls.compressor = ContextCompressor(
                settings=settings,
                aux_client=aux_client,
                domain_profile=domain_profile,
            )
        elif domain_profile is not None:
            cls.compressor.domain_profile = domain_profile
        return cls.compressor

    @classmethod
    def reset(cls) -> None:
        cls.compressor = None


def get_context_compressor(
    settings: Optional[Dict[str, Any]] = None,
    aux_client: Optional[Any] = None,
    domain_profile: Optional[str] = None,
) -> ContextCompressor:
    """Return process singleton or configured ContextCompressor instance."""
    return ContextCompressorRuntime.get(
        settings=settings,
        aux_client=aux_client,
        domain_profile=domain_profile,
    )


async def compress_context(
    messages: List[Dict[str, Any]],
    max_context_chars: int = 100000,
    tail_turns: int = 3,
    settings: Optional[Dict[str, Any]] = None,
    aux_client: Optional[Any] = None,
    domain_profile: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    Convenience function to compress messages list using canonical ContextCompressor.
    Applies deterministic tool pruning, protected boundary preservation, and summarization.
    """
    compressor = get_context_compressor(
        settings=settings,
        aux_client=aux_client,
        domain_profile=domain_profile,
    )
    return await compressor.compress(
        messages=messages,
        max_context_chars=max_context_chars,
        tail_turns=tail_turns,
        domain_profile=domain_profile,
    )


_TRAJECTORY_THINK_TAG_RE = re.compile(
    r"<(?:think|thought|cognitive[_-]anatomy|REASONING_SCRATCHPAD)>.*?"
    r"</(?:think|thought|cognitive[_-]anatomy|REASONING_SCRATCHPAD)>",
    re.DOTALL | re.IGNORECASE,
)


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
            # Emit user-role notice rather than mid-conversation system role (rejected by Anthropic/Gemini).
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
    "ContextCompressor",
    "ContextCompressorRuntime",
    "TrajectoryCompressor",
    "GENERAL_CODING_RESEARCH_SECTIONS",
    "TRADING_SUMMARY_SECTIONS",
    "compress_context",
    "get_context_compressor",
    "infer_compression_profile",
    "is_balanced_tool_boundary",
    "normalize_compression_profile",
    "offload_historical_charts",
    "prune_oversized_tool_results",
    "prune_tool_result_content",
    "safe_unicode_slice",
    "safe_unicode_tail",
]
