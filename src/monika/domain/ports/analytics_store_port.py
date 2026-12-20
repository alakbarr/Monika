# ==============================================================================
# File: domain/ports/analytics_store_port.py
# ==============================================================================

"""
Typed Domain Persistence Ports for Application Analytics & Paper Trading Tracking.

Defines strictly typed Protocols and immutable Domain DTOs isolating all 13 modules in
`monika.application.analytics` from SQLAlchemy and ORM models (PR R3.2 Wave A).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Mapping, Optional, Protocol, Sequence, runtime_checkable


@dataclass(frozen=True)
class ClosedTradeSummary:
    """Detached closed paper trade summary for statistical analytics."""

    trade_id: int
    symbol: str
    direction: str
    entry_price: float
    stop_loss: Optional[float]
    take_profit: Optional[float]
    pnl_pct: Optional[float]
    exit_reason: Optional[str]
    opened_at: Optional[datetime]
    closed_at: Optional[datetime]
    holding_hours: Optional[float]
    source_strategy_id: Optional[str]
    accounting_status: str
    analysis_id: Optional[int]
    detection_method: Optional[str] = None
    decision_source: Optional[str] = None
    confluence_factors_json: Optional[str] = None


@dataclass(frozen=True)
class ClosedTradeWithAnalysis:
    """Detached join of Closed PaperTradeRecord and optional AssetAnalysis metadata."""

    trade: ClosedTradeSummary
    decision: Optional[str] = None
    decision_source: Optional[str] = None
    was_debate_modified: bool = False
    confluence_score: Optional[int] = None
    confluence_factors_json: Optional[str] = None
    priced_in_score: Optional[int] = None
    ssvp_cds_score_at_analysis: Optional[float] = None
    specialist_biases_json: Optional[str] = None
    analysis_source_strategy_id: Optional[str] = None
    analysis_symbol: Optional[str] = None
    rationale: Optional[str] = None
    confidence: Optional[float] = None


@dataclass(frozen=True)
class AnalysisDirectionSample:
    """Detached directional ground-truth evaluation record."""

    symbol: str
    decision: str
    confidence: Optional[float]
    direction_correct_4h: Optional[bool]
    direction_correct_24h: Optional[bool]
    generated_at: Optional[datetime]
    confluence_score: Optional[int]


@dataclass(frozen=True)
class BriefSample:
    """Detached FundamentalBrief sample for Stage 1 accuracy evaluation."""

    brief_id: int
    generated_at: Optional[datetime]
    structured_json: Optional[str]


@dataclass(frozen=True)
class BarSnapshot:
    """Detached OHLCV price bar snapshot."""

    symbol: str
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float


@dataclass(frozen=True)
class NewsOutcomeRecord:
    """Detached NewsClassificationOutcome row."""

    outcome_id: int
    symbol_checked: str
    classified_impact: str
    classified_at: datetime
    price_at_classification: Optional[float]
    price_2h_after: Optional[float]
    move_pct_2h: Optional[float]
    outcome_matched_classification: Optional[bool]
    checked_at: Optional[datetime]
    confidence: Optional[float] = None
    model_name: Optional[str] = None


@dataclass(frozen=True)
class AutopsyContext:
    """Detached context needed for post-trade autopsy pattern detection."""

    analysis_id: int
    brief_id: Optional[int]
    brief_generated_at: Optional[datetime]
    confluence_factors_json: Optional[str]
    vix_close_at_entry: Optional[float]


@dataclass(frozen=True)
class CandidateLessonRecord:
    """Detached shadow CandidateLesson row for OOS holdout evaluation."""

    lesson_id: int
    symbol: str
    lesson_text: str
    proposed_at: datetime
    condition_tags: Optional[str]
    trigger_condition: Optional[str]
    status: str


@runtime_checkable
class PaperTradeView(Protocol):
    """Typed structural view over a mutable open/closed paper trade record."""

    id: Optional[int]
    analysis_id: Optional[int]
    symbol: str
    direction: str
    entry_price: float
    stop_loss: float
    take_profit: float
    initial_stop_loss: Optional[float]
    initial_risk_pct: Optional[float]
    accounting_status: Optional[str]
    opened_at: datetime
    closed_at: Optional[datetime]
    filled_at: Optional[datetime]
    exit_price: Optional[float]
    exit_reason: Optional[str]
    pnl_pct: Optional[float]
    holding_hours: Optional[float]
    status: str
    risk_pct: Optional[float]
    slippage_applied: Optional[float]
    is_pending_fill: bool
    stated_entry_price: Optional[float]
    requested_lot: Optional[float]
    source_strategy_id: Optional[str]
    decision_source: Optional[str]
    trailing_override_json: Optional[str]
    detection_method: Optional[str]


@runtime_checkable
class TokenAuditStorePort(Protocol):
    """Typed aggregation store port for TokenAuditor."""

    async def get_summary(self, *, hours: int = 24, tx: Optional[object] = None) -> dict[str, object]: ...

    async def get_role_breakdown(self, *, hours: int = 24, tx: Optional[object] = None) -> list[dict[str, object]]: ...

    async def get_subsystem_breakdown(
        self, *, hours: int = 24, tx: Optional[object] = None
    ) -> list[dict[str, object]]: ...

    async def get_symbol_breakdown(
        self, *, hours: int = 24, tx: Optional[object] = None
    ) -> list[dict[str, object]]: ...

    async def get_provider_breakdown(
        self, *, hours: int = 24, tx: Optional[object] = None
    ) -> list[dict[str, object]]: ...

    async def get_recent_logs(self, *, limit: int = 50, tx: Optional[object] = None) -> list[dict[str, object]]: ...

    async def get_stage_and_slot_breakdown(
        self, *, hours: int = 24, tx: Optional[object] = None
    ) -> list[dict[str, object]]: ...

    async def get_cache_performance_audit(
        self, *, hours: int = 24, tx: Optional[object] = None
    ) -> dict[str, object]: ...

    async def get_cycle_cost_breakdown(
        self, *, cycle_id: Optional[str] = None, hours: int = 24, tx: Optional[object] = None
    ) -> dict[str, object]: ...


@runtime_checkable
class AnalyticsQueryStorePort(Protocol):
    """Typed query and configuration store port for analytics trackers, reviewers, and autopsy."""

    async def get_config_value(self, key: str, *, tx: Optional[object] = None) -> Optional[str]: ...

    async def upsert_config_value(
        self,
        key: str,
        value: str,
        *,
        description: Optional[str] = None,
        commit: bool = True,
        known_absent: bool = False,
        tx: Optional[object] = None,
    ) -> None: ...

    async def list_configs_by_prefix(
        self,
        prefix: str,
        *,
        order_by_updated: bool = False,
        limit: Optional[int] = None,
        tx: Optional[object] = None,
    ) -> list[tuple[str, str]]: ...

    async def prune_configs_by_prefix(
        self,
        prefix: str,
        *,
        keep_latest: int = 200,
        tx: Optional[object] = None,
    ) -> int: ...

    async def list_closed_trades(
        self,
        *,
        symbol: Optional[str] = None,
        symbol_candidates: Optional[Sequence[str]] = None,
        strategy_id: Optional[str] = None,
        exit_reasons: Optional[Sequence[str]] = None,
        closed_after: Optional[datetime] = None,
        closed_before: Optional[datetime] = None,
        closed_gte: Optional[datetime] = None,
        closed_lt: Optional[datetime] = None,
        order_asc: bool = False,
        limit: Optional[int] = None,
        tx: Optional[object] = None,
    ) -> list[ClosedTradeSummary]: ...

    async def get_closed_trade_by_analysis_id(
        self,
        analysis_id: int,
        *,
        closed_since: datetime,
        tx: Optional[object] = None,
    ) -> Optional[ClosedTradeSummary]: ...

    async def list_closed_trades_with_analysis(
        self,
        *,
        closed_since: Optional[datetime] = None,
        closed_until: Optional[datetime] = None,
        exit_reasons: Optional[Sequence[str]] = None,
        decision_source: Optional[str] = None,
        require_cds: bool = False,
        require_specialist_biases: bool = False,
        require_confluence_score: bool = False,
        inner_join: bool = False,
        order_asc: bool = False,
        order_desc: bool = False,
        limit: Optional[int] = None,
        tx: Optional[object] = None,
    ) -> list[ClosedTradeWithAnalysis]: ...

    async def list_direction_samples(
        self, *, since: datetime, tx: Optional[object] = None
    ) -> list[AnalysisDirectionSample]: ...

    async def list_confluence_score_samples(
        self, *, since: datetime, tx: Optional[object] = None
    ) -> list[tuple[datetime, int]]: ...

    async def list_recent_briefs(
        self, *, since: datetime, limit: int = 100, tx: Optional[object] = None
    ) -> list[BriefSample]: ...

    async def list_h4_closes(
        self,
        symbols: Sequence[str],
        *,
        since: datetime,
        tx: Optional[object] = None,
    ) -> list[tuple[str, datetime, float]]: ...

    async def get_latest_vix_close(
        self, *, on_or_before: Optional[datetime] = None, tx: Optional[object] = None
    ) -> Optional[float]: ...

    async def get_autopsy_context(
        self,
        analysis_id: int,
        *,
        opened_at: datetime,
        tx: Optional[object] = None,
    ) -> Optional[AutopsyContext]: ...

    async def get_latest_symbol_close(
        self,
        symbol: str,
        *,
        timeframe: Optional[str] = None,
        tx: Optional[object] = None,
    ) -> Optional[float]: ...

    async def get_latest_h4_atr_json(self, symbol: str, *, tx: Optional[object] = None) -> Optional[str]: ...

    async def get_latest_atr_json(
        self, symbol: str, *, timeframe: str = "H1", tx: Optional[object] = None
    ) -> Optional[str]: ...

    async def record_news_classification_outcome(
        self,
        *,
        news_item_id: int,
        symbol_checked: str,
        classified_impact: str,
        classified_at: datetime,
        price_at_classification: float,
        tx: Optional[object] = None,
    ) -> None: ...

    async def list_pending_news_outcomes(
        self, *, classified_before: datetime, limit: int = 200, tx: Optional[object] = None
    ) -> list[NewsOutcomeRecord]: ...

    async def get_news_window_bar_close(
        self,
        symbol: str,
        *,
        start_time: datetime,
        end_time: datetime,
        tx: Optional[object] = None,
    ) -> Optional[float]: ...

    async def get_news_window_price_extrema(
        self,
        symbol: str,
        *,
        start_time: datetime,
        end_time: datetime,
        tx: Optional[object] = None,
    ) -> Optional[tuple[float, float, float]]: ...

    async def mark_news_outcome_unresolvable(
        self,
        outcome_id: int,
        *,
        checked_at: datetime,
        tx: Optional[object] = None,
    ) -> None: ...

    async def resolve_news_outcome(
        self,
        outcome_id: int,
        *,
        price_2h_after: float,
        move_pct_2h: float,
        outcome_matched: bool,
        checked_at: datetime,
        tx: Optional[object] = None,
    ) -> None: ...

    async def list_resolved_news_outcomes(
        self, *, classified_since: datetime, tx: Optional[object] = None
    ) -> list[NewsOutcomeRecord]: ...

    async def list_shadow_candidate_lessons(self, *, tx: Optional[object] = None) -> list[CandidateLessonRecord]: ...

    async def update_candidate_lesson(
        self,
        lesson_id: int,
        *,
        evaluated_trades_count: int,
        win_rate_delta: Optional[float] = None,
        status: Optional[str] = None,
        promoted_at: Optional[datetime] = None,
        rejection_reason: Optional[str] = None,
        tx: Optional[object] = None,
    ) -> None: ...

    async def commit_tx(self, tx: Optional[object] = None) -> None: ...


@runtime_checkable
class PaperTrackerStorePort(Protocol):
    """Typed persistence port for PaperTracker open/fill/trail/close lifecycle and stats."""

    async def update_linked_open_position_sl(
        self, analysis_id: int, new_sl: float, *, tx: Optional[object] = None
    ) -> None: ...

    async def get_open_paper_trade_by_analysis(
        self, analysis_id: int, *, tx: Optional[object] = None
    ) -> Optional[PaperTradeView]: ...

    async def get_analysis_stop_loss(self, analysis_id: int, *, tx: Optional[object] = None) -> Optional[float]: ...

    async def close_linked_position_and_plans(
        self,
        *,
        analysis_id: int,
        closed_at: datetime,
        pnl_usd: Optional[float],
        stop_loss: float,
        tx: Optional[object] = None,
    ) -> None: ...

    async def get_latest_price_close(
        self,
        symbol: str,
        *,
        aliases: Sequence[str],
        preferred_timeframe: str = "H4",
        fallback_price: Optional[float] = None,
        tx: Optional[object] = None,
    ) -> Optional[float]: ...

    async def create_paper_trade(
        self,
        fields: Mapping[str, object],
        *,
        tx: Optional[object] = None,
    ) -> None: ...

    async def list_bars_since(
        self,
        symbol_aliases: Sequence[str],
        timeframe: str,
        *,
        start_time: datetime,
        strict_after: bool,
        end_time: datetime,
        limit: int,
        tx: Optional[object] = None,
    ) -> list[BarSnapshot]: ...

    async def has_high_impact_calendar_event(
        self,
        currencies: Sequence[str],
        *,
        start_time: datetime,
        end_time: datetime,
        tx: Optional[object] = None,
    ) -> bool: ...

    async def list_recent_bars(
        self,
        symbol_aliases: Sequence[str],
        timeframe: str,
        *,
        as_of: datetime,
        limit: int,
        tx: Optional[object] = None,
    ) -> list[BarSnapshot]: ...

    async def list_open_paper_trades(self, *, tx: Optional[object] = None) -> list[PaperTradeView]: ...

    async def get_latest_bar_close_fallback(
        self,
        symbol_aliases: Sequence[str],
        timeframes: Sequence[str],
        *,
        as_of: datetime,
        tx: Optional[object] = None,
    ) -> Optional[float]: ...

    async def record_factor_outcomes(
        self,
        *,
        paper_trade_id: Optional[int],
        analysis_id: int,
        symbol: str,
        exit_reason: Optional[str],
        pnl_pct: Optional[float],
        tx: Optional[object] = None,
    ) -> None: ...

    async def get_analysis_strategy_id(self, analysis_id: int, *, tx: Optional[object] = None) -> Optional[str]: ...

    async def get_analysis_specialist_biases(
        self, analysis_id: int, *, tx: Optional[object] = None
    ) -> Optional[dict[str, object]]: ...

    async def sync_pending_fill(
        self,
        *,
        trade: PaperTradeView,
        fill_time: datetime,
        fill_price: float,
        tx: Optional[object] = None,
    ) -> None: ...

    async def list_statistics_pairs(
        self,
        *,
        now: datetime,
        days_back: Optional[int] = None,
        symbol: Optional[str] = None,
        strategy_ids: Optional[Sequence[str]] = None,
        tx: Optional[object] = None,
    ) -> list[tuple[ClosedTradeSummary, Optional[ClosedTradeWithAnalysis]]]: ...

    async def count_high_severity_autopsies(self, *, tx: Optional[object] = None) -> int: ...

    async def list_recent_sl_tp_exit_reasons(self, *, limit: int = 4, tx: Optional[object] = None) -> list[str]: ...

    async def list_ok_closed_trades(
        self, *, as_of: Optional[datetime] = None, tx: Optional[object] = None
    ) -> list[ClosedTradeSummary]: ...

    async def commit_tx(self, tx: Optional[object] = None) -> None: ...

    async def rollback_tx(self, tx: Optional[object] = None) -> None: ...


__all__ = [
    "AnalysisDirectionSample",
    "AnalyticsQueryStorePort",
    "AutopsyContext",
    "BarSnapshot",
    "BriefSample",
    "CandidateLessonRecord",
    "ClosedTradeSummary",
    "ClosedTradeWithAnalysis",
    "NewsOutcomeRecord",
    "PaperTradeView",
    "PaperTrackerStorePort",
    "TokenAuditStorePort",
]
