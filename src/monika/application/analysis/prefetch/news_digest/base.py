# ==============================================================================
# File: application/analysis/prefetch/news_digest/base.py
# ==============================================================================

"""
Shared logging, constants, and typing infrastructure for NewsDigestProcessor mixins.
"""

from __future__ import annotations

from datetime import datetime
import logging
import time
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Sequence, Tuple, Union

logger = logging.getLogger("TradingAgent.NewsDigest")


class _NewsDigestBase:
    """Type-checking base contract for NewsDigestProcessor modular mixins."""

    _active_pass_deadline: Optional[float] = None

    if TYPE_CHECKING:
        settings: dict
        _classifier: Any
        _digest_generator: Any
        _macro_synth: Any
        _verifier: Any
        _classification_verifier: Any
        _classification_escalation: Any
        _macro_context_cache: Any
        _macro_context_cache_time: Any
        _last_known_brief_id: Any
        _last_known_breaking_id: Any
        _flash_lite: Any
        _flash: Any
        CLASSIFICATION_FEW_SHOT_EXAMPLES: str

        def invalidate_macro_context_cache(self) -> None: ...
        async def _build_5day_macro_context(self, session: Any, now_utc: datetime) -> str: ...
        async def _build_7day_macro_grounding_context(self, session: Any, now_utc: datetime) -> str: ...
        def _detect_under_classification_candidates(
            self, batch: list[Any], validated_result: list, calendar_priors: dict
        ) -> list[tuple[dict, Any]]: ...
        async def _reverify_candidates(
            self, session: Any, candidates: list[tuple[dict, Any]], now_utc: datetime
        ) -> dict: ...
        async def _escalate_low_confidence_items(
            self, session: Any, low_conf_items: list[tuple[dict, Any]], now_utc: datetime
        ) -> dict: ...
        async def _get_calendar_impact_priors(
            self, session: Any, batch: list[Any], now_utc: datetime
        ) -> dict[int, Optional[str]]: ...
        def _is_potentially_relevant(self, title: Optional[str], summary: Optional[str]) -> bool: ...
        async def _verify_high_medium_boundary(self, session: Any, news_items: list[Any]) -> None: ...
        async def _get_recent_classified_titles(self, session: Any, hours: int = 12) -> list[str]: ...
        async def classify_unscored_news(self, session: Any, hours_back: int = 6) -> int: ...
        async def _validate_classification_batch(
            self,
            session: Any,
            result: list | dict,
            batch: list,
            now_utc: datetime,
            seen_breaking_titles: list,
            global_breaking_budget: dict,
            calendar_priors: dict,
        ) -> list: ...
        async def _is_duplicate_breaking_event(self, session: Any, news_item: Any, now_utc: datetime) -> bool: ...
        async def _cross_check_breaking_against_calendar(
            self, session: Any, news_item: Any, now_utc: datetime
        ) -> bool: ...
        async def _cross_check_breaking_surprise_magnitude(
            self, session: Any, news_item: Any, now_utc: datetime
        ) -> tuple[bool, str]: ...
        async def _track_classification_metrics(self, session: Any, classified_items: list) -> None: ...
        async def _should_use_cache(self, session: Any, cache_hours: float) -> tuple[bool, Optional[str]]: ...
        def _compute_quick_priced_in(self, news_items: Sequence[Any] | list, theme_counts: dict) -> dict: ...
        async def _build_structured_metadata_dict(
            self, session: Any, all_significant: Sequence[Any] | list
        ) -> dict: ...
        async def _build_structured_metadata(
            self, session: Any, all_significant: Sequence[Any] | list, *, metadata_dict: Optional[dict] = None
        ) -> str: ...
        def _extract_prior_metadata(self, text: str) -> dict: ...
        def _build_structured_delta(self, curr_meta: dict, prev_meta: dict) -> str: ...
        async def _build_currency_signals_summary(self, grouped_news: dict, target_currencies: list) -> str: ...
        async def create_news_digest(self, session: Any, hours_back: int = 12) -> Optional[str]: ...
        async def _check_digest_internal_consistency(self, digest_text: str) -> Optional[dict]: ...
        async def _reconcile_digest_contradictions(
            self, digest_text: str, contradictions: list[dict]
        ) -> Optional[str]: ...
        async def _compute_coverage_gaps(self, session: Any, digest_text: str) -> str: ...
        async def _cleanup_old_digests(self, session: Any) -> None: ...
        async def get_latest_digest(self, session: Any, hours_back: int = 12) -> Optional[str]: ...

    def _resolve_news_batch_size(self) -> int:
        """Resolve effective news classification batch size (news_classification -> task_roles -> 6), clamped 1..10."""
        settings = getattr(self, "settings", None) or {}
        nc_cfg = settings.get("news_classification", {}) or {}
        raw_bs = nc_cfg.get("batch_size")
        if raw_bs is None:
            raw_bs = (
                (settings.get("llm", {}) or {})
                .get("task_roles", {})
                .get("news_classification", {})
                .get("batch_size", 6)
            )
        return max(1, min(int(raw_bs), 10))

    def _resolve_news_call_timeout(self) -> Optional[float]:
        """Return bounded per-call timeout respecting batch_timeout and remaining pass deadline."""
        settings = getattr(self, "settings", None) or {}
        nc_cfg = settings.get("news_classification", {}) or {}
        batch_timeout = float(nc_cfg.get("batch_timeout_seconds", 45.0))
        pass_deadline = getattr(self, "_active_pass_deadline", None)
        if pass_deadline is None:
            return batch_timeout
        remaining = pass_deadline - time.monotonic()
        if remaining < 8.0:
            return None
        return min(batch_timeout, remaining)

    def _resolve_generation_client(self, primary_client: Any, default_role: str) -> tuple[Any, str]:
        """Route array-schema classify_json away from native Decision Models to news_classification_escalation."""
        if "classify_json" in getattr(primary_client, "__dict__", {}):
            return primary_client, default_role
        if getattr(primary_client, "supports_native_decisions", False) is True:
            esc = getattr(self, "_classification_escalation", None)
            if esc is not None and getattr(esc, "supports_native_decisions", False) is not True:
                return esc, "news_classification_escalation"
        return primary_client, default_role

    def _compile_generation_prompt(
        self,
        raw_system_prompt: str,
        routed_client: Any,
        routed_role: str,
        primary_client: Any,
        default_prompt: str,
    ) -> str:
        """Compile anchored system prompt only when routing shifted away from primary_client."""
        if routed_client is primary_client:
            return default_prompt
        from monika.application.analysis.prompt.prompt_compiler import PromptCompiler

        return PromptCompiler.compile_role_system_prompt(
            raw_system_prompt,
            task_role=routed_role,
            client=routed_client,
            settings=getattr(self, "settings", None),
            force_anchor_for_capable=True,
        )


_NewsDigestMixinBase = _NewsDigestBase
