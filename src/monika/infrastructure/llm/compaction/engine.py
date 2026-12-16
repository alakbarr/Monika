"""ContextCompactionEngine coordinator delegating to focused compaction submodules."""

from typing import Any, Dict, List, Optional

from monika.infrastructure.llm.compaction.pruning import (
    micro_prune_output,
    prune_indicator_output,
    prune_news_output,
    prune_ohlcv_output,
    prune_order_response,
    prune_traceback,
)
from monika.infrastructure.llm.compaction.spill import (
    PRUNE_HEAD_CHARS,
    PRUNE_MARKER,
    PRUNE_TAIL_CHARS,
    PRUNE_THRESHOLD_CHARS,
    find_tool_pairing_balanced_cut,
    prune_session_tool_results,
    prune_tool_result_text,
)
from monika.infrastructure.llm.compaction.state_anchors import (
    DEFAULT_FAMILY_QUOTA,
    FAMILY_QUOTAS,
    TOOL_FAMILIES,
    calculate_history_tokens,
    check_tool_family_quota,
    extract_decisive_state,
    is_clean_boundary,
    snap_tool_boundary,
)
from monika.infrastructure.llm.compaction.summary import (
    run_compact_with_summary_model,
    run_emergency_compact,
    run_emergency_guard,
    run_mask_aged_observations,
)


class ContextCompactionEngine:
    """Manage context hygiene and compaction across agent execution turns."""

    PRUNE_THRESHOLD_CHARS = PRUNE_THRESHOLD_CHARS
    PRUNE_HEAD_CHARS = PRUNE_HEAD_CHARS
    PRUNE_TAIL_CHARS = PRUNE_TAIL_CHARS
    PRUNE_MARKER = PRUNE_MARKER

    SYNTHESIS_THRESHOLD = 0.50
    EMERGENCY_THRESHOLD = 0.85
    SYNTHESIS_THRESHOLD_ABSOLUTE = 28000
    EMERGENCY_THRESHOLD_ABSOLUTE = 45000

    TOOL_FAMILIES = TOOL_FAMILIES
    FAMILY_QUOTAS = FAMILY_QUOTAS
    DEFAULT_FAMILY_QUOTA = DEFAULT_FAMILY_QUOTA

    @staticmethod
    def prune_tool_result_text(
        text: str,
        threshold_chars: int = PRUNE_THRESHOLD_CHARS,
        head_chars: int = PRUNE_HEAD_CHARS,
        tail_chars: int = PRUNE_TAIL_CHARS,
    ) -> tuple[str, bool]:
        return prune_tool_result_text(text, threshold_chars, head_chars, tail_chars)

    @staticmethod
    def prune_session_tool_results(
        messages: list[dict[str, Any]],
        threshold_chars: int = PRUNE_THRESHOLD_CHARS,
        head_chars: int = PRUNE_HEAD_CHARS,
        tail_chars: int = PRUNE_TAIL_CHARS,
    ) -> tuple[list[dict[str, Any]], int]:
        return prune_session_tool_results(messages, threshold_chars, head_chars, tail_chars)

    @staticmethod
    def find_tool_pairing_balanced_cut(
        messages: list[dict[str, Any]], target_keep_from_idx: int, min_first_idx: int = 1
    ) -> int:
        return find_tool_pairing_balanced_cut(messages, target_keep_from_idx, min_first_idx)

    @classmethod
    def check_tool_family_quota(
        cls,
        tool_name: str,
        session_calls: List[str],
        max_quota: Optional[int] = None,
        tool_args: Optional[Dict[str, Any]] = None,
    ) -> tuple[bool, Optional[str]]:
        return check_tool_family_quota(tool_name, session_calls, max_quota=max_quota, tool_args=tool_args)

    def __init__(self, settings: Optional[dict] = None, domain_profile: Optional[str] = None):
        self.settings = settings or {}
        self.domain_profile = (
            domain_profile if domain_profile is not None else self.settings.get("domain_profile", "trading")
        )
        self.last_compaction_mode: str = "noop"

    def _resolve_profile(
        self,
        domain_profile: Optional[str] = None,
        messages: Optional[List[Dict[str, Any]]] = None,
    ) -> str:
        from monika.core.primitives.compaction import normalize_compression_profile

        effective = domain_profile if domain_profile is not None else self.domain_profile
        return normalize_compression_profile(effective, messages=messages)

    @staticmethod
    def _extract_domain_anchors(trimmed_msgs: List[Dict[str, Any]], resolved_profile: str) -> List[str]:
        """Delegate coding/research anchor extraction via registered Domain Port hook."""
        if resolved_profile != "general_coding_research":
            return []
        from monika.domain.ports.llm_hooks import get_context_fact_extractor

        extractor = get_context_fact_extractor()
        if extractor is None:
            return []
        return extractor(trimmed_msgs, resolved_profile)

    def micro_prune(self, tool_output: str, tool_name: str = "") -> str:
        """Apply deterministic micro-compaction to raw tool output."""
        return micro_prune_output(tool_output, tool_name=tool_name)

    def _prune_order_response(self, text: str) -> str:
        return prune_order_response(text)

    def _prune_ohlcv_output(self, text: str) -> str:
        return prune_ohlcv_output(text)

    def _prune_indicator_output(self, text: str) -> str:
        return prune_indicator_output(text)

    def _prune_news_output(self, text: str) -> str:
        return prune_news_output(text)

    def _prune_traceback(self, text: str) -> str:
        return prune_traceback(text)

    def calculate_history_tokens(
        self,
        messages: List[Dict[str, Any]],
        last_usage_tokens: Optional[int] = None,
        trailing_delta_count: Optional[int] = None,
    ) -> int:
        return calculate_history_tokens(
            messages,
            last_usage_tokens=last_usage_tokens,
            trailing_delta_count=trailing_delta_count,
        )

    def _extract_decisive_state(self, tool_name: str, raw_content: Any) -> str:
        return extract_decisive_state(tool_name, raw_content)

    def mask_aged_observations(
        self, messages: List[Dict[str, Any]], keep_recent_turns: int = 2, turns_to_keep: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        return run_mask_aged_observations(messages, keep_recent_turns=keep_recent_turns, turns_to_keep=turns_to_keep)

    @staticmethod
    def _is_clean_boundary(messages: List[Dict[str, Any]], i: int) -> bool:
        return is_clean_boundary(messages, i)

    def _snap_tool_boundary(self, messages: List[Dict[str, Any]], target_idx: int, min_idx: int, max_idx: int) -> int:
        return snap_tool_boundary(messages, target_idx, min_idx, max_idx)

    def emergency_guard(
        self,
        messages: List[Dict[str, Any]],
        context_window: int = 128000,
        domain_profile: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        del context_window
        resolved_profile = self._resolve_profile(domain_profile, messages=messages)
        return run_emergency_guard(
            messages,
            resolved_profile=resolved_profile,
            snap_boundary_fn=self._snap_tool_boundary,
            extract_anchors_fn=self._extract_domain_anchors,
        )

    def check_and_compact(
        self,
        messages: List[Dict[str, Any]],
        context_window: int = 128000,
        reserved_output_tokens: int = 4096,
        headroom_tokens: int = 2048,
        domain_profile: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Evaluate context pressure and apply Layer 1/2/3 defense."""
        if not messages or context_window <= 0:
            return messages

        current_tokens = self.calculate_history_tokens(messages)
        high_watermark = min(
            int(context_window * 0.80),
            max(1000, context_window - reserved_output_tokens - headroom_tokens),
        )

        if current_tokens >= high_watermark:
            ratio = current_tokens / context_window
            if ratio >= self.EMERGENCY_THRESHOLD or current_tokens >= self.EMERGENCY_THRESHOLD_ABSOLUTE:
                return self.emergency_guard(messages, context_window, domain_profile=domain_profile)
            return self.mask_aged_observations(messages, keep_recent_turns=1)

        return messages

    def emergency_compact(
        self,
        messages: List[Dict[str, Any]],
        context_window: int = 128000,
        target_reduction: float = 0.50,
        domain_profile: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        del context_window
        resolved_profile = self._resolve_profile(domain_profile, messages=messages)
        return run_emergency_compact(
            messages,
            target_reduction=target_reduction,
            resolved_profile=resolved_profile,
            snap_boundary_fn=self._snap_tool_boundary,
            extract_anchors_fn=self._extract_domain_anchors,
        )

    async def compact_with_summary_model(
        self,
        messages: List[Dict[str, Any]],
        context_window: int = 128000,
        settings: Optional[dict] = None,
        system_prompt: Optional[Any] = None,
        tools: Optional[List[Dict[str, Any]]] = None,
        active_client: Optional[Any] = None,
        domain_profile: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Layer 2 synthesis with model offload and warm-prefix replay."""
        if not messages or len(messages) <= 6 or context_window <= 0:
            return messages

        current_tokens = self.calculate_history_tokens(messages)
        ratio = current_tokens / context_window
        if ratio < self.SYNTHESIS_THRESHOLD and current_tokens < self.SYNTHESIS_THRESHOLD_ABSOLUTE:
            return messages

        resolved_profile = self._resolve_profile(domain_profile, messages=messages)
        cfg = settings or self.settings or {}
        return await run_compact_with_summary_model(
            messages,
            resolved_profile=resolved_profile,
            cfg=cfg,
            system_prompt=system_prompt,
            tools=tools,
            active_client=active_client,
        )

    async def check_and_compact_async(
        self,
        messages: List[Dict[str, Any]],
        context_window: int = 128000,
        reserved_output_tokens: int = 4096,
        headroom_tokens: int = 2048,
        system_prompt: Optional[Any] = None,
        tools: Optional[List[Dict[str, Any]]] = None,
        settings: Optional[dict] = None,
        domain_profile: Optional[str] = None,
        active_client: Optional[Any] = None,
    ) -> List[Dict[str, Any]]:
        """Async context evaluation with Layer 2 synthesis offload and deterministic fallback."""
        self.last_compaction_mode = "noop"
        if not messages or context_window <= 0:
            return messages

        resolved_profile = self._resolve_profile(domain_profile, messages=messages)
        current_tokens = self.calculate_history_tokens(messages)
        trigger_tokens = min(int(context_window * self.SYNTHESIS_THRESHOLD), self.SYNTHESIS_THRESHOLD_ABSOLUTE)
        active_messages = messages
        if current_tokens >= trigger_tokens:
            # Tier 1: zero-cost observation masking with spill pointers before invoking summary LLM.
            masked = self.mask_aged_observations(messages, keep_recent_turns=2)
            post_mask_tokens = self.calculate_history_tokens(masked)
            if post_mask_tokens < current_tokens:
                active_messages = masked
                current_tokens = post_mask_tokens
                self.last_compaction_mode = "observation_mask"
                if current_tokens < trigger_tokens:
                    return active_messages

        if current_tokens >= trigger_tokens:
            compacted = await self.compact_with_summary_model(
                active_messages,
                context_window=context_window,
                settings=settings,
                system_prompt=system_prompt,
                tools=tools,
                active_client=active_client,
                domain_profile=resolved_profile,
            )
            if compacted is not active_messages and len(compacted) <= len(active_messages):
                self.last_compaction_mode = "summary_model"
                return compacted

        checked = self.check_and_compact(
            active_messages,
            context_window=context_window,
            reserved_output_tokens=reserved_output_tokens,
            headroom_tokens=headroom_tokens,
            domain_profile=resolved_profile,
        )
        if checked is not active_messages:
            self.last_compaction_mode = "heuristic_fallback"
            return checked
        if current_tokens >= trigger_tokens and len(active_messages) > 4:
            self.last_compaction_mode = "emergency"
            return self.emergency_compact(
                active_messages,
                context_window=context_window,
                domain_profile=resolved_profile,
            )
        return active_messages


__all__ = ["ContextCompactionEngine"]
