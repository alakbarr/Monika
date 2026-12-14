# ==============================================================================
# File: analysis/harness/context_compressor.py
# ==============================================================================

"""
Multi-Phase Hierarchical Context Compressor (HIGH-4) Coordinator Facade.
Delegates implementation across cohesive submodules:
- MediaTokenEstimator (`media_token_estimator.py`): multimodal token accounting & chart offload.
- MessageBudgeter (`message_budgeter.py`): deterministic pruning, boundary split, & TrajectoryCompressor.
- SummaryCompactor (`summary_compactor.py`): structured domain extraction & Phase-3 summarization.
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from monika.application.agent.harness.media_token_estimator import (
    MediaTokenEstimator,
    offload_historical_charts,
)
from monika.application.agent.harness.message_budgeter import (
    TOOL_PRUNE_MARKER,
    MessageBudgeter,
    TrajectoryCompressor,
    prune_oversized_tool_results,
    prune_tool_result_content,
    safe_unicode_slice,
    safe_unicode_tail,
)
from monika.application.agent.harness.summary_compactor import (
    GENERAL_CODING_RESEARCH_SECTIONS,
    TRADING_SUMMARY_SECTIONS,
    SummaryCompactor,
)
from monika.core.container import ContainerSingletonMeta
from monika.core.primitives.compaction import infer_compression_profile, normalize_compression_profile

logger = logging.getLogger("TradingAgent.ContextCompressor")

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
            val = float(m.group(2))
            bucket = price_levels.setdefault(tag, [])
            if val not in bucket:
                bucket.append(val)
        if price_levels:
            found["price_levels"] = price_levels

        lots = sorted({float(m.group(1)) for m in _LOT_REGEX.finditer(text)})
        if lots:
            found["lots"] = lots

        risks = sorted({float(m.group(1)) for m in _PERCENT_RISK_REGEX.finditer(text)})
        if risks:
            found["risk_percentages"] = risks

        for k, v in found.items():
            if isinstance(v, dict):
                dst = self._anchors.setdefault(k, {})
                for sub_k, sub_vals in v.items():
                    merged = dst.setdefault(sub_k, [])
                    for sv in sub_vals:
                        if sv not in merged:
                            merged.append(sv)
            else:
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
        raw_harness = self.settings.get("harness")
        harness_cfg: Dict[str, Any] = raw_harness if isinstance(raw_harness, dict) else {}
        self.cooldown_seconds: float = float(
            harness_cfg.get(
                "compaction_cooldown_seconds",
                self.settings.get("compaction_cooldown_seconds", 120.0),
            )
        )
        self.default_max_context_chars: int = int(
            harness_cfg.get("max_context_chars", self.settings.get("max_context_chars", 100000))
        )
        self.default_retain_recent_turns: int = int(
            harness_cfg.get("retain_recent_turns", self.settings.get("retain_recent_turns", 2))
        )
        self.media_estimator = MediaTokenEstimator()
        self.budgeter = MessageBudgeter()
        self.summary_compactor = SummaryCompactor(
            settings=self.settings,
            aux_client=self.aux_client,
            domain_profile=self.domain_profile,
        )

    def _resolve_ssot_engine(self, domain_profile: Optional[str] = None) -> Any:
        from monika.application.agent.harness._compaction_state_restoration import resolve_ssot_compaction_engine

        return resolve_ssot_compaction_engine(
            settings=self.settings,
            domain_profile=self._resolve_profile(domain_profile),
        )

    async def check_and_compact_async(
        self,
        messages: List[dict],
        context_window: int = 128000,
        system_prompt: Optional[Any] = None,
        tools: Optional[List[dict]] = None,
        settings: Optional[dict] = None,
        domain_profile: Optional[str] = None,
        active_client: Optional[Any] = None,
    ) -> List[dict]:
        """Thin delegation to canonical ContextCompactionEngine via AgentRuntimeOpsPort."""
        engine = self._resolve_ssot_engine(domain_profile=domain_profile)
        return await engine.check_and_compact_async(
            messages,
            context_window=context_window,
            system_prompt=system_prompt,
            tools=tools,
            settings=settings or self.settings,
            domain_profile=domain_profile or self.domain_profile,
            active_client=active_client or self.aux_client,
        )

    def _sync_compactor(self) -> SummaryCompactor:
        self.summary_compactor.settings = self.settings
        self.summary_compactor.aux_client = self.aux_client
        self.summary_compactor.domain_profile = self.domain_profile
        return self.summary_compactor

    def _resolve_profile(
        self,
        domain_profile: Optional[str] = None,
        messages: Optional[List[dict]] = None,
    ) -> str:
        return self._sync_compactor().resolve_profile(domain_profile, messages=messages)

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
        """Phase 1: Deterministic Tool Pruning & Deduplication."""
        return self.budgeter.prune_deterministic_tools(messages)

    @classmethod
    def distill_initial_bundle_after_turn_1(
        cls,
        messages: List[dict],
        turn: int = 1,
        preserve_kv_cache: bool = False,
    ) -> List[dict]:
        """Prune verbose raw prefetch bundle from messages[0] once Turn 1 has completed."""
        return MessageBudgeter.distill_initial_bundle_after_turn_1(
            messages,
            turn=turn,
            preserve_kv_cache=preserve_kv_cache,
        )

    @staticmethod
    def is_balanced_tool_boundary(messages: List[dict], split_idx: int) -> bool:
        """Verify whether splitting messages at split_idx keeps all tool-use/tool-result pairs balanced."""
        return MessageBudgeter.is_balanced_tool_boundary(messages, split_idx)

    def _snap_boundary(self, messages: List[dict], split_idx: int) -> int:
        """Snap split index to ensure tool-pair integrity."""
        return self.budgeter.snap_boundary(messages, split_idx)

    def _feasibility_skip(self, messages: List[dict], min_chars: int = 4000) -> bool:
        """Skip expensive auxiliary LLM summarization if middle turns are below `min_chars`."""
        return self.budgeter.feasibility_skip(messages, min_chars=min_chars)

    def _extract_existing_summary(self, middle_messages: List[dict]) -> Tuple[Optional[str], List[dict]]:
        """Extract existing condensed summary to chain iteratively across long multi-turn runs."""
        return SummaryCompactor.extract_existing_summary(middle_messages)

    def split_boundaries(self, messages: List[dict], tail_turns: int = 3) -> Tuple[List[dict], List[dict], List[dict]]:
        """Phase 2: Protected Boundary Split with Warm-Prefix Preservation and Tool-Pair Snap."""
        return self.budgeter.split_boundaries(messages, tail_turns=tail_turns)

    def _extract_structured_trading_sections(self, messages: List[dict]) -> Dict[str, List[str]]:
        """Extract facts classified into 8 standardized trading domain sections."""
        return SummaryCompactor.extract_structured_trading_sections(messages)

    @staticmethod
    def _extract_message_text(msg: dict) -> str:
        """Flatten string or block-list message content cleanly into searchable plain text."""
        return SummaryCompactor.extract_message_text(msg)

    @staticmethod
    def _extract_tool_calls(msg: dict) -> List[Tuple[str, Dict[str, Any]]]:
        """Extract normalized `(tool_name, args_dict)` pairs from OpenAI or Anthropic tool blocks."""
        return SummaryCompactor.extract_tool_calls(msg)

    def _extract_structured_coding_research_sections(
        self,
        messages: List[dict],
        todo_state: Optional[Any] = None,
        plan_state: Optional[Any] = None,
    ) -> Dict[str, List[str]]:
        """Extract facts classified into 8 general coding & research summary sections."""
        return SummaryCompactor.extract_structured_coding_research_sections(
            messages, todo_state=todo_state, plan_state=plan_state
        )

    def _extract_deterministic_facts(
        self,
        messages: List[dict],
        domain_profile: Optional[str] = None,
    ) -> List[str]:
        """Fallback rule-based extraction when auxiliary LLM is unavailable."""
        return self._sync_compactor().extract_deterministic_facts(messages, domain_profile=domain_profile)

    def _extract_read_files(self, messages: List[dict]) -> List[str]:
        """Extract files read from tool arguments or text."""
        return SummaryCompactor.extract_read_files(messages)

    def _extract_modified_files(self, messages: List[dict]) -> List[str]:
        """Extract files modified or written from tool arguments or text."""
        return SummaryCompactor.extract_modified_files(messages)

    @staticmethod
    def _build_summarization_directive(resolved_profile: str, *, replay_mode: bool = False) -> str:
        """Build domain-specific summarization prompt directive."""
        return SummaryCompactor.build_summarization_directive(resolved_profile, replay_mode=replay_mode)

    @staticmethod
    def _append_profile_meta_blocks(
        summary_str: str,
        resolved_profile: str,
        read_files: List[str],
        modified_files: List[str],
        categorized: Dict[str, List[str]],
    ) -> str:
        """Append deterministic XML meta-blocks if omitted by auxiliary LLM output."""
        return SummaryCompactor.append_profile_meta_blocks(
            summary_str,
            resolved_profile=resolved_profile,
            read_files=read_files,
            modified_files=modified_files,
            categorized=categorized,
        )

    async def summarize_middle(
        self,
        middle_messages: List[dict],
        domain_profile: Optional[str] = None,
    ) -> str:
        """Phase 3: Auxiliary Model Summarization with Iterative Chaining."""
        return await self._sync_compactor().summarize_middle(middle_messages, domain_profile=domain_profile)

    async def summarize_with_replay_prefix(
        self,
        head: List[dict],
        middle: List[dict],
        client: Optional[Any] = None,
        domain_profile: Optional[str] = None,
    ) -> str:
        """Phase 3 (Optimized): Replay-Prefix KV-Cache Preserving Summarization."""
        return await self._sync_compactor().summarize_with_replay_prefix(
            head, middle, client=client, domain_profile=domain_profile
        )

    def _record_compaction_efficiency(self, total_chars: int, assembled: List[dict]) -> float:
        chars_after = MediaTokenEstimator.estimate_messages_chars(assembled)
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
        return reduction_ratio

    async def compress(
        self,
        messages: List[dict],
        max_context_chars: Optional[int] = None,
        tail_turns: int = 3,
        primary_client: Optional[Any] = None,
        domain_profile: Optional[str] = None,
    ) -> List[dict]:
        """Phase 4: Assembly executing the full 4-phase context compression pipeline."""
        eff_max_chars = int(max_context_chars) if max_context_chars is not None else self.default_max_context_chars
        resolved_profile = self._resolve_profile(domain_profile, messages=messages)
        total_chars = MediaTokenEstimator.estimate_messages_chars(messages)
        if total_chars <= eff_max_chars:
            return messages

        messages = offload_historical_charts(messages, retain_recent_turns=self.default_retain_recent_turns)
        messages = prune_oversized_tool_results(messages)

        total_chars = MediaTokenEstimator.estimate_messages_chars(messages)
        if total_chars <= eff_max_chars:
            return messages

        if time.time() < self._locked_until:
            logger.warning("[ContextCompressor] Anti-thrashing circuit breaker active; skipping compaction.")
            return messages

        pruned = self.prune_deterministic_tools(messages)
        head, middle, tail = self.split_boundaries(pruned, tail_turns=tail_turns)
        if not middle:
            assembled = head + tail
            self._record_compaction_efficiency(total_chars, assembled)
            return assembled

        if primary_client:
            summary_text = await self.summarize_with_replay_prefix(
                head, middle, client=primary_client, domain_profile=resolved_profile
            )
        else:
            summary_text = await self.summarize_middle(middle, domain_profile=resolved_profile)

        summary_message = {
            "role": "user",
            "content": (
                "[CONDENSED CONTEXT SUMMARY — intermediate turns compressed for context budget]\n"
                f"{summary_text}\n"
                "[END SUMMARY — continue analysis with recent observations below]"
            ),
        }

        assembled = head + [summary_message] + tail
        reduction_ratio = self._record_compaction_efficiency(total_chars, assembled)
        chars_after = MediaTokenEstimator.estimate_messages_chars(assembled)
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
        """Execute deterministic 4-stage context overflow recovery until within `max_context_chars`."""
        resolved_profile = self._resolve_profile(domain_profile, messages=messages)

        if MediaTokenEstimator.estimate_messages_chars(messages) <= max_context_chars:
            return messages, 0

        current = offload_historical_charts(messages, retain_recent_turns=1)
        if MediaTokenEstimator.estimate_messages_chars(current) <= max_context_chars:
            return current, 1

        current = prune_oversized_tool_results(current, threshold_chars=4096, head_chars=2048, tail_chars=512)
        current = self.prune_deterministic_tools(current)
        if MediaTokenEstimator.estimate_messages_chars(current) <= max_context_chars:
            return current, 2

        current = await self.compress(
            current,
            max_context_chars=max_context_chars,
            tail_turns=2,
            primary_client=primary_client,
            domain_profile=resolved_profile,
        )
        if MediaTokenEstimator.estimate_messages_chars(current) <= max_context_chars:
            return current, 3

        system_msgs = [m for m in current if m.get("role") in ("system", "developer")]
        non_sys = [m for m in current if m.get("role") not in ("system", "developer")]
        latest_user_orig: Optional[dict] = None
        for orig_m in reversed(messages):
            if (
                isinstance(orig_m, dict)
                and orig_m.get("role") == "user"
                and isinstance(orig_m.get("content"), str)
                and "[OVERFLOW RECOVERY" not in orig_m.get("content", "")
            ):
                latest_user_orig = dict(orig_m, content=str(orig_m["content"])[:1500])
                break
        prev_chars = MediaTokenEstimator.estimate_messages_chars(system_msgs + non_sys)
        while len(non_sys) > 3 and prev_chars > max_context_chars:
            mid = max(1, len(non_sys) // 2)
            snapped = min(max(1, self._snap_boundary(non_sys, mid)), len(non_sys) - 1)
            if snapped == 1 and len(non_sys) > 2:
                next_cut = self._snap_boundary(non_sys, min(len(non_sys) - 1, mid + 1))
                snapped = next_cut if next_cut > 1 else min(2, len(non_sys) - 1)
            dropped = non_sys[:snapped]
            anchors = self._extract_deterministic_facts(dropped, domain_profile=resolved_profile)
            anchor_note = f" Preserved anchors: {'; '.join(anchors[:8])}" if anchors else ""
            marker = {
                "role": "user",
                "content": f"[OVERFLOW RECOVERY STAGE 4: Balanced halving compacted {len(dropped)} messages.{anchor_note}]",
            }
            candidate = [marker] + non_sys[snapped:]
            new_chars = MediaTokenEstimator.estimate_messages_chars(system_msgs + candidate)
            if new_chars >= prev_chars:
                break
            non_sys = candidate
            prev_chars = new_chars
        if latest_user_orig is not None and not any(
            isinstance(m, dict) and m.get("role") == "user" and m.get("content") == latest_user_orig["content"]
            for m in non_sys
        ):
            non_sys.append(latest_user_orig)
        return system_msgs + non_sys, 4


is_balanced_tool_boundary = ContextCompressor.is_balanced_tool_boundary


class _ContextCompressorRuntimeMeta(ContainerSingletonMeta):
    """Backs `ContextCompressorRuntime.compressor` onto ServiceContainer singleton storage."""

    @property
    def compressor(cls) -> Optional[ContextCompressor]:
        return cls._instance

    @compressor.setter
    def compressor(cls, value: Optional[ContextCompressor]) -> None:
        cls._instance = value


class ContextCompressorRuntime(metaclass=_ContextCompressorRuntimeMeta):
    """Manages container-scoped singleton ContextCompressor instance."""

    _singleton_key = "singleton:context_compressor"

    @classmethod
    def get(
        cls,
        settings: Optional[Dict[str, Any]] = None,
        aux_client: Optional[Any] = None,
        domain_profile: Optional[str] = None,
    ) -> ContextCompressor:
        current = cls.compressor
        if current is None:
            current = ContextCompressor(
                settings=settings,
                aux_client=aux_client,
                domain_profile=domain_profile,
            )
            cls.compressor = current
        elif domain_profile is not None:
            current.domain_profile = domain_profile
        return current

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
    """Convenience function to compress messages list using canonical ContextCompressor."""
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


__all__ = [
    "ContextCompressor",
    "ContextCompressorRuntime",
    "FinancialAnchorExtractor",
    "GENERAL_CODING_RESEARCH_SECTIONS",
    "MediaTokenEstimator",
    "MessageBudgeter",
    "SummaryCompactor",
    "TOOL_PRUNE_MARKER",
    "TRADING_SUMMARY_SECTIONS",
    "TrajectoryCompressor",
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
