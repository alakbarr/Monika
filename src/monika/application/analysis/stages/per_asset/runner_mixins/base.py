# ==============================================================================
# File: analysis/stages/per_asset/runner_mixins/base.py
# Description: Base mixin typing and helpers for PerAssetRunner
# ==============================================================================

import asyncio
import sys
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import monika.core.primitives.clock as clock


def _get_asyncio():
    return asyncio


def _get_clock():
    return clock


class _RunnerComponentBase:
    """Base mixin defining typed attributes and cross-mixin methods for PerAssetRunner."""

    settings: Dict[str, Any]
    mt5_client: Optional[object]
    context_builder: Any
    specialist_pipeline: Any
    verifiers: Any
    _specialist_weights_cache: Dict[str, Any]
    primary_client: Any
    session_trigger_client: Any
    secondary_client: Any
    _prescreen_client: Optional[Any]
    asset_universe: List[str]
    always_open_assets: Set[str]
    run_parallel: bool
    _last_analysis_time: Dict[str, datetime]
    _min_reanalysis_minutes: int
    consent_callback: Optional[Callable[..., Any]]
    is_fallback_always_approved: Optional[Callable[[], bool]]
    _skip_preflight: bool
    _last_threshold_reason: str
    verification_ledger: Any
    tool_executor: Any

    async def _fetch_stage1_confidence(self, session: Any) -> float: ...

    async def _log(self, session: Any, description: str, category: str = "analysis") -> None: ...

    async def _recover_missing_analysis(
        self,
        session: Any,
        symbol: str,
        user_message: str,
        result: dict,
        active_client: Any,
        system_prompt: Any,
        dynamic_tools: list,
        start_time: datetime,
        prefetch_satisfied_tools: Optional[set] = None,
    ) -> Optional[Any]: ...

    async def _post_process_analysis_verifications(
        self,
        session: Any,
        symbol: str,
        analysis: Optional[Any],
        decision: str,
        confidence: float,
        raw_bundle_data: Any,
        active_client: Any,
        effective_threshold: Any,
        specialist_biases: dict[str, str],
        specialist_confidence: dict[str, str],
        specialist_trust: dict[str, float],
    ) -> Tuple[str, float]: ...

    async def _run_prescreen(self, session: Any, symbol: str) -> Tuple[bool, str]: ...

    async def run_one(
        self,
        session: Any,
        symbol: str,
        extra_context: Optional[str] = None,
        skip_cooldown: bool = False,
        is_secondary: bool = False,
        bypass_prescreen: bool = False,
        use_session_trigger_client: bool = False,
        stage1_confidence: float | None = None,
    ) -> dict: ...

    async def run_all(
        self,
        session_factory: Any,
        symbols: Optional[list[str]] = None,
        extra_context: Optional[str] = None,
        per_symbol_contexts: Optional[dict] = None,
        is_secondary: bool = False,
        use_session_trigger_client: bool = False,
        skip_cooldown: bool = False,
        bypass_prescreen: bool = False,
        user_market_intel: Optional[list] = None,
    ) -> dict[str, dict]: ...

    # Methods provided by ContextBuilderComponent
    async def _check_brief_freshness_and_quality(
        self, session: Any, symbol: str, start_time: datetime
    ) -> Tuple[Optional[dict], Optional[Any], List[Tuple[str, str]]]: ...

    async def _compute_ssvp_coherence(self, session: Any, symbol: str, brief_check: Any) -> Optional[str]: ...

    async def _fetch_stage2_bundle(
        self, session: Any, symbol: str, cot_code: str
    ) -> Tuple[Optional[str], dict, bool, str]: ...

    def _compose_stage2_system_prompt(
        self,
        symbol: str,
        cot_code: Optional[str],
        effective_threshold: int,
        tool_order_guidance: str,
        detected_regime: Optional[str] = None,
        active_playbook: Optional[str] = None,
    ) -> tuple[tuple[str, str] | str, Optional[dict]]: ...

    def _build_user_message(self, symbol: str) -> str: ...
    def _build_trimmed_user_message(self, symbol: str) -> str: ...

    async def _build_stage2_context_blocks(
        self,
        session: Any,
        symbol: str,
        brief_check: Optional[Any],
        start_time: datetime,
        extra_context: Optional[str],
        stage1_confidence: Optional[float],
        coherence_injection: str,
    ) -> list[tuple[str, str]]: ...

    async def _fetch_precomputed_data(self, session: Any, symbol: str) -> str: ...

    # Methods provided by VerifiersComponent
    async def _check_minimum_data_quality(self, session: Any, symbol: str) -> Tuple[bool, str]: ...

    async def _check_data_coherence_for_analysis(self, session: Any, symbol: str) -> Tuple[bool, str]: ...

    async def _verify_data_currency(self, session: Any, symbol: str) -> Tuple[bool, str]: ...

    async def _get_symbol_sl_streak(self, session: Any, symbol: str) -> int: ...

    async def _run_second_opinion_check(self, session: Any, symbol: str, analysis: Any) -> dict: ...

    # Methods provided by SpecialistPipelineComponent
    async def _execute_specialist_debate_pipeline(
        self, session: Any, symbol: str, raw_bundle_data: Any
    ) -> Tuple[str, Dict[str, str], Dict[str, str], Dict[str, float]]: ...


_RunnerMixinBase = _RunnerComponentBase
