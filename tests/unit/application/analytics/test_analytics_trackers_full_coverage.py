from __future__ import annotations

import json
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Mapping, Optional, Sequence

import pytest

from monika.application.analysis.journal.journal_parser import BrokerTrade
from monika.application.analytics import token_auditor
from monika.application.analytics.adversarial_outcome_tracker import compute_adversarial_check_correlation
from monika.application.analytics.agent_performance_monitor import (
    compute_agent_accuracy_report,
    compute_agent_accuracy_report_multi_horizon,
    compute_dynamic_escalation_threshold,
    get_currency_confidence_ceiling,
)
from monika.application.analytics.analysis_tracker import (
    analyze_debate_impact,
    compute_and_persist_factor_point_overrides,
    compute_dynamic_factor_weights,
    compute_factor_effectiveness,
    compute_factor_weights_recommendation,
    compute_model_source_performance,
    detect_score_inflation,
    get_adaptive_threshold_hints,
    get_confluence_calibration_status,
    get_direction_accuracy_report,
    get_per_asset_bias_report,
)
from monika.application.analytics.cds_outcome_tracker import (
    auto_calibrate_cds_threshold,
    compute_cds_outcome_correlation,
    is_cds_trade_win,
)
from monika.application.analytics.edge_tracker import compute_edge_status
from monika.application.analytics.news_classification_tracker import (
    compute_and_apply_tier_calibration,
    compute_news_classification_calibration,
    resolve_pending_news_outcomes,
    snapshot_classification_for_tracking,
)
from monika.application.analytics.specialist_tracker import (
    check_specialist_model_quality,
    compute_specialist_reliability,
)
from monika.application.analytics.strategy_edge_tracker import apply_disable_flags
from monika.application.analytics.token_auditor import TokenAuditor
from monika.application.analytics.trade_autopsy import (
    _prune_excess_autopsies,
    _update_factor_failure_stats,
    calculate_disposition_effect,
    calculate_overtrading_drag,
    calculate_price_anchoring,
    diagnose_behavioral_biases,
    extract_shadow_rules_from_trades,
    run_trade_autopsy,
    summarize_recent_patterns,
)
from monika.core.container import get_container
from monika.domain.ports.analytics_store_port import (
    AnalysisDirectionSample,
    AutopsyContext,
    BriefSample,
    CandidateLessonRecord,
    ClosedTradeSummary,
    ClosedTradeWithAnalysis,
    NewsOutcomeRecord,
)
from monika.domain.ports.notification_port import NotificationDeliveryResult


class _FakeNotifier:
    async def send_message(self, text: str, parse_mode: str = "HTML") -> bool:
        return True

    async def send_photo(self, photo_bytes: bytes, caption: str = "", parse_mode: str = "HTML") -> bool:
        return True

    async def send_trade_proposal(
        self,
        analysis_id: int,
        message: str,
        parse_mode: str = "HTML",
    ) -> bool:
        return True


class _FakeNotificationPort:
    def __init__(self, *, fail_critical: bool = False) -> None:
        self._notifier = _FakeNotifier()
        self.fail_critical = fail_critical
        self.critical_messages: list[str] = []

    @property
    def notifier(self) -> _FakeNotifier:
        return self._notifier

    async def send_info(self, message: str) -> NotificationDeliveryResult:
        return NotificationDeliveryResult(delivered=True)

    async def send_markdown(self, message: str) -> NotificationDeliveryResult:
        return NotificationDeliveryResult(delivered=True)

    async def send_warning(self, message: str) -> NotificationDeliveryResult:
        return NotificationDeliveryResult(delivered=True)

    async def send_critical(self, message: str) -> NotificationDeliveryResult:
        if self.fail_critical:
            raise RuntimeError("notification delivery error")
        self.critical_messages.append(message)
        return NotificationDeliveryResult(delivered=True)

    async def send_proposal(self, message: str, *, analysis_id: Optional[int] = None) -> NotificationDeliveryResult:
        return NotificationDeliveryResult(delivered=True)

    async def send_cycle_summary(self, summary: Mapping[str, object]) -> NotificationDeliveryResult:
        return NotificationDeliveryResult(delivered=True)

    async def flush_outbox(self) -> int:
        return 0

    def create_notifier(self) -> _FakeNotifier:
        return self._notifier

    def get_notifier_factory(self) -> object:
        return _FakeNotifier


class _FakeAnalyticsStore:
    def __init__(self) -> None:
        self.configs: dict[str, str] = {}
        self.closed_trades: list[ClosedTradeSummary] = []
        self.closed_by_analysis: dict[int, ClosedTradeSummary] = {}
        self.trades_with_analysis: list[ClosedTradeWithAnalysis] = []
        self.direction_samples: list[AnalysisDirectionSample] = []
        self.confluence_samples: list[tuple[datetime, int]] = []
        self.briefs: list[BriefSample] = []
        self.h4_closes: list[tuple[str, datetime, float]] = []
        self.vix_close: Optional[float] = None
        self.raise_vix: bool = False
        self.autopsy_ctx: Optional[AutopsyContext] = None
        self.symbol_closes: dict[tuple[str, Optional[str]], Optional[float]] = {}
        self.h4_atr_jsons: dict[str, Optional[str]] = {}
        self.atr_jsons: dict[tuple[str, str], Optional[str]] = {}
        self.recorded_news: list[dict[str, Any]] = []
        self.raise_record_news: bool = False
        self.pending_news: list[NewsOutcomeRecord] = []
        self.news_window_closes: dict[str, Optional[float]] = {}
        self.news_window_extrema: dict[str, Optional[tuple[float, float, float]]] = {}
        self.unresolvable_ids: list[int] = []
        self.resolved_news_updates: list[dict[str, Any]] = []
        self.resolved_news_rows: list[NewsOutcomeRecord] = []
        self.pruned_calls: int = 0
        self.commits: int = 0
        self.raise_prune: bool = False
        self.raise_upsert: bool = False
        self.raise_list_prefix: bool = False

    async def get_config_value(self, key: str, *, tx: Optional[object] = None) -> Optional[str]:
        return self.configs.get(key)

    async def upsert_config_value(
        self,
        key: str,
        value: str,
        *,
        description: Optional[str] = None,
        commit: bool = True,
        known_absent: bool = False,
        tx: Optional[object] = None,
    ) -> None:
        if self.raise_upsert:
            raise RuntimeError("upsert failure")
        self.configs[key] = value

    async def list_configs_by_prefix(
        self,
        prefix: str,
        *,
        order_by_updated: bool = False,
        limit: Optional[int] = None,
        tx: Optional[object] = None,
    ) -> list[tuple[str, str]]:
        if self.raise_list_prefix:
            raise RuntimeError("prefix scan failure")
        matched = [(k, v) for k, v in self.configs.items() if k.startswith(prefix)]
        return matched[:limit] if limit is not None else matched

    async def prune_configs_by_prefix(self, prefix: str, *, keep_latest: int = 200, tx: Optional[object] = None) -> int:
        if self.raise_prune:
            raise RuntimeError("prune failure")
        self.pruned_calls += 1
        return 0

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
    ) -> list[ClosedTradeSummary]:
        return list(self.closed_trades)

    async def get_closed_trade_by_analysis_id(
        self, analysis_id: int, *, closed_since: datetime, tx: Optional[object] = None
    ) -> Optional[ClosedTradeSummary]:
        return self.closed_by_analysis.get(analysis_id)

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
        tx: Optional[object] = None,
    ) -> list[ClosedTradeWithAnalysis]:
        return list(self.trades_with_analysis)

    async def list_direction_samples(
        self, *, since: datetime, tx: Optional[object] = None
    ) -> list[AnalysisDirectionSample]:
        return list(self.direction_samples)

    async def list_confluence_score_samples(
        self, *, since: datetime, tx: Optional[object] = None
    ) -> list[tuple[datetime, int]]:
        return list(self.confluence_samples)

    async def list_recent_briefs(
        self, *, since: datetime, limit: int = 100, tx: Optional[object] = None
    ) -> list[BriefSample]:
        return list(self.briefs)

    async def list_h4_closes(
        self, symbols: Sequence[str], *, since: datetime, tx: Optional[object] = None
    ) -> list[tuple[str, datetime, float]]:
        return [row for row in self.h4_closes if row[0] in symbols]

    async def get_latest_vix_close(
        self, *, on_or_before: Optional[datetime] = None, tx: Optional[object] = None
    ) -> Optional[float]:
        if self.raise_vix:
            raise RuntimeError("vix lookup error")
        return self.vix_close

    async def get_autopsy_context(
        self, analysis_id: int, *, opened_at: datetime, tx: Optional[object] = None
    ) -> Optional[AutopsyContext]:
        return self.autopsy_ctx

    async def get_latest_symbol_close(
        self, symbol: str, *, timeframe: Optional[str] = None, tx: Optional[object] = None
    ) -> Optional[float]:
        return self.symbol_closes.get((symbol, timeframe), self.symbol_closes.get((symbol, None)))

    async def get_latest_h4_atr_json(self, symbol: str, *, tx: Optional[object] = None) -> Optional[str]:
        return self.h4_atr_jsons.get(symbol)

    async def get_latest_atr_json(
        self, symbol: str, *, timeframe: str = "H1", tx: Optional[object] = None
    ) -> Optional[str]:
        return self.atr_jsons.get((symbol, timeframe))

    async def record_news_classification_outcome(
        self,
        *,
        news_item_id: int,
        symbol_checked: str,
        classified_impact: str,
        classified_at: datetime,
        price_at_classification: float,
        tx: Optional[object] = None,
    ) -> None:
        if self.raise_record_news:
            raise RuntimeError("record error")
        self.recorded_news.append(
            {
                "news_item_id": news_item_id,
                "symbol_checked": symbol_checked,
                "classified_impact": classified_impact,
                "price": price_at_classification,
            }
        )

    async def list_pending_news_outcomes(
        self, *, classified_before: datetime, limit: int = 200, tx: Optional[object] = None
    ) -> list[NewsOutcomeRecord]:
        return list(self.pending_news)

    async def get_news_window_bar_close(
        self, symbol: str, *, start_time: datetime, end_time: datetime, tx: Optional[object] = None
    ) -> Optional[float]:
        return self.news_window_closes.get(symbol)

    async def get_news_window_price_extrema(
        self, symbol: str, *, start_time: datetime, end_time: datetime, tx: Optional[object] = None
    ) -> Optional[tuple[float, float, float]]:
        return self.news_window_extrema.get(symbol)

    async def mark_news_outcome_unresolvable(
        self, outcome_id: int, *, checked_at: datetime, tx: Optional[object] = None
    ) -> None:
        self.unresolvable_ids.append(outcome_id)

    async def resolve_news_outcome(
        self,
        outcome_id: int,
        *,
        price_2h_after: float,
        move_pct_2h: float,
        outcome_matched: bool,
        checked_at: datetime,
        tx: Optional[object] = None,
    ) -> None:
        self.resolved_news_updates.append(
            {
                "outcome_id": outcome_id,
                "price_2h_after": price_2h_after,
                "move_pct_2h": move_pct_2h,
                "outcome_matched": outcome_matched,
            }
        )

    async def list_resolved_news_outcomes(
        self, *, classified_since: datetime, tx: Optional[object] = None
    ) -> list[NewsOutcomeRecord]:
        return list(self.resolved_news_rows)

    async def list_shadow_candidate_lessons(self, *, tx: Optional[object] = None) -> list[CandidateLessonRecord]:
        return []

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
    ) -> None:
        return None

    async def commit_tx(self, tx: Optional[object] = None) -> None:
        self.commits += 1


class _FakeTokenAuditStore:
    def __init__(self) -> None:
        self.seen_tx: list[Optional[object]] = []

    async def get_summary(self, *, hours: int = 24, tx: Optional[object] = None) -> dict[str, object]:
        self.seen_tx.append(tx)
        return {"hours": hours, "total_cost_usd": 1.23}

    async def get_role_breakdown(self, *, hours: int = 24, tx: Optional[object] = None) -> list[dict[str, object]]:
        self.seen_tx.append(tx)
        return [{"role": "technical", "tokens": 100}]

    async def get_subsystem_breakdown(self, *, hours: int = 24, tx: Optional[object] = None) -> list[dict[str, object]]:
        self.seen_tx.append(tx)
        return [{"subsystem": "stage2", "tokens": 50}]

    async def get_symbol_breakdown(self, *, hours: int = 24, tx: Optional[object] = None) -> list[dict[str, object]]:
        self.seen_tx.append(tx)
        return [{"symbol": "XAUUSD", "tokens": 75}]

    async def get_provider_breakdown(self, *, hours: int = 24, tx: Optional[object] = None) -> list[dict[str, object]]:
        self.seen_tx.append(tx)
        return [{"provider": "gemini", "tokens": 90}]

    async def get_recent_logs(self, *, limit: int = 50, tx: Optional[object] = None) -> list[dict[str, object]]:
        self.seen_tx.append(tx)
        return [{"id": 1, "limit": limit}]

    async def get_stage_and_slot_breakdown(
        self, *, hours: int = 24, tx: Optional[object] = None
    ) -> list[dict[str, object]]:
        self.seen_tx.append(tx)
        return [{"stage": "debate", "slot": "primary"}]

    async def get_cache_performance_audit(self, *, hours: int = 24, tx: Optional[object] = None) -> dict[str, object]:
        self.seen_tx.append(tx)
        return {"cache_hit_pct": 42.0}

    async def get_cycle_cost_breakdown(
        self, *, cycle_id: Optional[str] = None, hours: int = 24, tx: Optional[object] = None
    ) -> dict[str, object]:
        self.seen_tx.append(tx)
        return {"cycle_id": cycle_id, "hours": hours}


def _make_closed_trade(
    trade_id: int = 1,
    *,
    symbol: str = "XAUUSD",
    direction: str = "buy",
    entry_price: float = 2000.0,
    stop_loss: Optional[float] = 1990.0,
    take_profit: Optional[float] = 2020.0,
    pnl_pct: Optional[float] = 1.0,
    exit_reason: Optional[str] = "tp_hit",
    opened_at: Optional[datetime] = None,
    closed_at: Optional[datetime] = None,
    holding_hours: Optional[float] = 4.0,
    source_strategy_id: Optional[str] = "strat_a",
    analysis_id: Optional[int] = 10,
    decision_source: Optional[str] = "primary",
) -> ClosedTradeSummary:
    now = datetime.now(UTC)
    return ClosedTradeSummary(
        trade_id=trade_id,
        symbol=symbol,
        direction=direction,
        entry_price=entry_price,
        stop_loss=stop_loss,
        take_profit=take_profit,
        pnl_pct=pnl_pct,
        exit_reason=exit_reason,
        opened_at=opened_at or (now - timedelta(hours=holding_hours or 4.0)),
        closed_at=closed_at or now,
        holding_hours=holding_hours,
        source_strategy_id=source_strategy_id,
        accounting_status="ok",
        analysis_id=analysis_id,
        decision_source=decision_source,
    )


def _make_trade_with_analysis(
    trade_id: int = 1,
    *,
    pnl_pct: Optional[float] = 1.0,
    exit_reason: str = "tp_hit",
    decision: str = "buy",
    decision_source: Optional[str] = "primary",
    was_debate_modified: bool = False,
    confluence_score: Optional[int] = 7,
    confluence_factors_json: Optional[str] = None,
    ssvp_cds_score_at_analysis: Optional[float] = 0.2,
    specialist_biases_json: Optional[str] = None,
    strategy_id: Optional[str] = "strat_a",
    symbol: str = "XAUUSD",
) -> ClosedTradeWithAnalysis:
    return ClosedTradeWithAnalysis(
        trade=_make_closed_trade(
            trade_id,
            symbol=symbol,
            pnl_pct=pnl_pct,
            exit_reason=exit_reason,
            source_strategy_id=strategy_id,
            decision_source=decision_source,
        ),
        decision=decision,
        decision_source=decision_source,
        was_debate_modified=was_debate_modified,
        confluence_score=confluence_score,
        confluence_factors_json=confluence_factors_json,
        ssvp_cds_score_at_analysis=ssvp_cds_score_at_analysis,
        specialist_biases_json=specialist_biases_json,
        analysis_source_strategy_id=strategy_id,
        analysis_symbol=symbol,
    )


@dataclass
class _NewsItem:
    id: int
    impact: Optional[str]
    currency_tags: Optional[str]
    published_at: Optional[datetime] = None


@dataclass
class _AutopsyTrade:
    id: int
    analysis_id: Optional[int]
    symbol: str
    opened_at: Optional[datetime]
    holding_hours: Optional[float]
    exit_reason: str
    pnl_pct: float
    realized_pnl: Optional[float] = None


@dataclass
class _AltTrade:
    pnl: Optional[float] = None
    realized_pnl: Optional[float] = None
    open_time: Optional[datetime] = None
    opened_at: Optional[datetime] = None
    entry_time: Optional[datetime] = None
    close_time: Optional[datetime] = None
    closed_at: Optional[datetime] = None
    holding_seconds: Optional[float] = None
    open_price: Optional[float] = None
    entry_price: Optional[float] = None
    symbol: str = "EURUSD"


@pytest.mark.asyncio
async def test_strategy_edge_and_adversarial_outcome_trackers() -> None:
    store = _FakeAnalyticsStore()
    store.trades_with_analysis = [
        _make_trade_with_analysis(1, pnl_pct=2.0, strategy_id="healthy", symbol="XAUUSD"),
        _make_trade_with_analysis(2, pnl_pct=1.0, strategy_id="healthy", symbol="XAUUSD"),
        _make_trade_with_analysis(3, pnl_pct=0.0, strategy_id="flat", symbol="GBPUSD"),
        _make_trade_with_analysis(4, pnl_pct=-1.0, strategy_id="weak", symbol="EURUSD"),
        _make_trade_with_analysis(5, pnl_pct=-1.5, strategy_id="weak", symbol="EURUSD"),
    ]
    disabled = await apply_disable_flags(
        object(), {"trading": {"edge_strategy": {"stats_tracker": {"min_sample_size": 2}}}}, store=store
    )
    assert disabled == ["weak_EURUSD"]
    assert store.configs["strategy_disabled_healthy_XAUUSD"] == "false"
    assert store.configs["strategy_disabled_flat_GBPUSD"] == "false"
    assert store.configs["strategy_disabled_weak_EURUSD"] == "true"

    container = get_container()
    container.register_instance("analytics_query_store", store)
    try:
        # Malformed JSON, missing analysis_id, missing trade, predictive >=5 flagged + >=5 clean
        store.configs["adversarial_outcome_bad"] = "{broken"
        store.configs["adversarial_outcome_noid"] = json.dumps({"recommend_block": True})
        store.configs["adversarial_outcome_missing"] = json.dumps({"analysis_id": 999, "recommend_block": True})
        for idx in range(1, 6):
            store.configs[f"adversarial_outcome_f{idx}"] = json.dumps({"analysis_id": idx, "recommend_block": True})
            store.closed_by_analysis[idx] = _make_closed_trade(idx, pnl_pct=-1.0, exit_reason="sl_hit", analysis_id=idx)
        for idx in range(6, 11):
            store.configs[f"adversarial_outcome_c{idx}"] = json.dumps({"analysis_id": idx, "recommend_block": False})
            store.closed_by_analysis[idx] = _make_closed_trade(idx, pnl_pct=1.5, exit_reason="tp_hit", analysis_id=idx)

        predictive = await compute_adversarial_check_correlation(object(), days_back=30)
        assert predictive["status"] == "analyzed"
        assert predictive["is_predictive"] is True

        # Non-predictive: flagged trades all win, clean trades all lose
        for idx in range(1, 6):
            store.closed_by_analysis[idx] = _make_closed_trade(idx, pnl_pct=2.0, exit_reason="tp_hit", analysis_id=idx)
        for idx in range(6, 11):
            store.closed_by_analysis[idx] = _make_closed_trade(idx, pnl_pct=-1.0, exit_reason="sl_hit", analysis_id=idx)
        not_pred = await compute_adversarial_check_correlation(object(), days_back=30, store=store)
        assert not_pred["status"] == "analyzed"
        assert not_pred["is_predictive"] is False
    finally:
        container.reset()


@pytest.mark.asyncio
async def test_specialist_tracker_all_branches() -> None:
    store = _FakeAnalyticsStore()
    container = get_container()
    container.register_instance("analytics_query_store", store)
    try:
        rows: list[ClosedTradeWithAnalysis] = [
            _make_trade_with_analysis(100, specialist_biases_json="", decision="buy"),
            _make_trade_with_analysis(101, specialist_biases_json="{bad", decision="buy"),
            _make_trade_with_analysis(
                102,
                specialist_biases_json=json.dumps({"biases": {"other": "bullish", "technical": "neutral"}}),
                decision="buy",
            ),
        ]
        # 20 samples for technical: 5 agreed+win, 15 agreed+loss => acc=0.25 (<0.40, total>=20 => chronically_unreliable & alert)
        # 16 samples for sentiment: 13 agreed+win, 3 agreed+loss => acc=0.8125 (>=0.65, total>=15 => ceiling 1.3)
        # 8 samples for macro: 4 agreed+win, 4 agreed+loss => acc=0.50 (8<=total<15)
        for idx in range(20):
            biases: dict[str, str] = {"technical": "bullish"}
            tech_win = idx < 5
            if idx < 16:
                if idx < 5 or idx == 15:
                    biases["sentiment"] = "bullish"
                else:
                    biases["sentiment"] = "bearish"
            if idx < 8:
                biases["macro"] = (
                    "bullish" if (idx % 2 == 0 and tech_win) or (idx % 2 == 1 and not tech_win) else "bearish"
                )
            rows.append(
                _make_trade_with_analysis(
                    idx + 1,
                    pnl_pct=1.0 if tech_win else -1.0,
                    exit_reason="tp_hit" if tech_win else "sl_hit",
                    decision="buy",
                    specialist_biases_json=json.dumps({"biases": biases}),
                )
            )
        store.trades_with_analysis = rows
        rep = await compute_specialist_reliability(object(), days_back=45)
        assert rep["specialists"]["technical"]["chronically_unreliable"] is True
        assert rep["specialists"]["sentiment"]["trust_weight"] == 1.3
        assert rep["specialists"]["macro"]["total"] == 8

        quality = await check_specialist_model_quality(
            object(),
            {"llm": {"task_roles": {"specialist_technical": {"primary": "gemini-flash"}}}},
            store=store,
        )
        assert len(quality["alerts"]) == 1
        assert "gemini-flash" in quality["alerts"][0]
    finally:
        container.reset()


@pytest.mark.asyncio
async def test_cds_outcome_tracker_all_branches() -> None:
    assert is_cds_trade_win({"pnl_pct": 1.0}) is False  # dict uses getattr; verify ClosedTradeSummary & SimpleNamespace
    assert is_cds_trade_win(_make_closed_trade(pnl_pct=0.5)) is True
    assert is_cds_trade_win(_make_closed_trade(pnl_pct=-0.5)) is False
    assert is_cds_trade_win(_make_closed_trade(pnl_pct=None, exit_reason="take_profit")) is True
    assert is_cds_trade_win(_make_closed_trade(pnl_pct=None, exit_reason="tp_hit")) is True
    assert is_cds_trade_win(_make_closed_trade(pnl_pct=None, exit_reason="sl_hit")) is False

    store = _FakeAnalyticsStore()
    container = get_container()
    container.register_instance("analytics_query_store", store)
    try:
        # < 10 insufficient
        store.trades_with_analysis = [_make_trade_with_analysis(i, ssvp_cds_score_at_analysis=0.1) for i in range(5)]
        thresh, msg = await auto_calibrate_cds_threshold(object())
        assert thresh == 0.30 and "Insufficient" in msg

        # Non-predictive: only low_cds present
        store.trades_with_analysis = [_make_trade_with_analysis(i, ssvp_cds_score_at_analysis=0.1) for i in range(10)]
        res_low_only = await compute_cds_outcome_correlation(object(), store=store)
        assert res_low_only["high_cds"]["count"] == 0
        assert res_low_only["cds_is_predictive"] is False
        _, msg_np = await auto_calibrate_cds_threshold(object(), store=store)
        assert "not yet predictive" in msg_np

        # Non-predictive: only high_cds present
        store.trades_with_analysis = [_make_trade_with_analysis(i, ssvp_cds_score_at_analysis=0.5) for i in range(10)]
        res_high_only = await compute_cds_outcome_correlation(object(), store=store)
        assert res_high_only["low_cds"]["count"] == 0
        assert res_high_only["cds_is_predictive"] is False

        # Predictive with wr_gap > 20: high 0/5 (0%), low 5/5 (100%)
        store.trades_with_analysis = [
            *[_make_trade_with_analysis(i, pnl_pct=-1.0, ssvp_cds_score_at_analysis=0.45) for i in range(5)],
            *[_make_trade_with_analysis(i + 10, pnl_pct=2.0, ssvp_cds_score_at_analysis=0.10) for i in range(5)],
        ]
        new_t, msg_hi = await auto_calibrate_cds_threshold(object(), current_threshold=0.30, store=store)
        assert new_t == pytest.approx(0.35)
        assert "raising threshold" in msg_hi

        # Predictive with 5 < wr_gap <= 20: high 5/10 (50%), low 6/10 (60%) => gap=10%
        store.trades_with_analysis = [
            *[
                _make_trade_with_analysis(i, pnl_pct=1.0 if i < 5 else -1.0, ssvp_cds_score_at_analysis=0.45)
                for i in range(10)
            ],
            *[
                _make_trade_with_analysis(i + 20, pnl_pct=1.0 if i < 6 else -1.0, ssvp_cds_score_at_analysis=0.10)
                for i in range(10)
            ],
        ]
        opt_t, msg_opt = await auto_calibrate_cds_threshold(object(), current_threshold=0.30, store=store)
        assert opt_t == 0.30 and "threshold optimal" in msg_opt
    finally:
        container.reset()


@pytest.mark.asyncio
async def test_edge_tracker_all_branches() -> None:
    store = _FakeAnalyticsStore()
    notifier = _FakeNotificationPort()
    container = get_container()
    container.register_instance("analytics_query_store", store)
    container.register_instance("notification_port", notifier)
    try:
        # 1. Uncertain edge with >=10 R:R records plus zero sl_dist / tp_dist records (72 False branch)
        # R:R = 1:1 => breakeven 50%; 16/30 wins => 53.3% => z ≈ 0.36 (0 <= z <= 1.645 -> uncertain)
        records: list[ClosedTradeSummary] = []
        for idx in range(30):
            is_win = idx < 16
            sl = 2000.0 if idx == 0 else 1990.0  # sl_dist == 0 when idx==0
            tp = 2000.0 if idx == 1 else 2010.0  # tp_dist == 0 when idx==1
            records.append(
                _make_closed_trade(
                    idx + 1,
                    entry_price=2000.0,
                    stop_loss=sl,
                    take_profit=tp,
                    pnl_pct=1.0 if is_win else -1.0,
                    exit_reason="tp_hit" if is_win else "sl_hit",
                )
            )
        store.closed_trades = records
        uncertain_res = await compute_edge_status(object())
        assert uncertain_res["status"] == "uncertain"

        # 2. Positive edge with >=10 R:R records
        store.closed_trades = [
            _make_closed_trade(
                i + 1,
                entry_price=2000.0,
                stop_loss=1990.0,
                take_profit=2020.0,
                pnl_pct=2.0 if i < 25 else -1.0,
                exit_reason="tp_hit" if i < 25 else "sl_hit",
            )
            for i in range(30)
        ]
        pos_res = await compute_edge_status(object(), store=store)
        assert pos_res["status"] == "positive_edge"

        # 3. No edge with z < -1.0: auto-pause triggers + send_critical succeeds
        store.closed_trades = [
            _make_closed_trade(
                i + 1,
                entry_price=2000.0,
                stop_loss=1990.0,
                take_profit=2010.0,
                pnl_pct=1.0 if i < 5 else -1.0,
                exit_reason="tp_hit" if i < 5 else "sl_hit",
            )
            for i in range(30)
        ]
        paused_res = await compute_edge_status(object(), store=store)
        assert paused_res["auto_paused"] is True
        assert len(notifier.critical_messages) == 1

        # 4. Already paused -> skip upsert & alert
        already_res = await compute_edge_status(object(), store=store)
        assert "auto_paused" not in already_res

        # 5. Notification failure caught cleanly
        store.configs.clear()
        bad_notifier = _FakeNotificationPort(fail_critical=True)
        notif_fail_res = await compute_edge_status(object(), store=store, notification_port=bad_notifier)
        assert notif_fail_res["auto_paused"] is True

        # 6. Auto-pause upsert error caught cleanly
        store.configs.clear()
        store.raise_upsert = True
        upsert_fail_res = await compute_edge_status(object(), store=store, notification_port=notifier)
        assert upsert_fail_res["status"] == "no_edge" and "auto_paused" not in upsert_fail_res
    finally:
        container.reset()


@pytest.mark.asyncio
async def test_news_classification_tracker_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.application.analytics.news_classification_tracker as nct_mod

    weekday_now = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)  # Tuesday
    assert nct_mod._utc_now().tzinfo is not None
    clock_state = {"now": weekday_now}
    monkeypatch.setattr(nct_mod, "_utc_now", lambda: clock_state["now"])

    store = _FakeAnalyticsStore()
    container = get_container()
    container.register_instance("analytics_query_store", store)
    try:
        # snapshot guards (low impact, unknown tag, no close price, stale >60m published_at)
        await snapshot_classification_for_tracking(object(), _NewsItem(1, "LOW", "USD"), store=store)
        await snapshot_classification_for_tracking(object(), _NewsItem(2, "HIGH", "ZZZ"), store=store)
        await snapshot_classification_for_tracking(object(), _NewsItem(3, "HIGH", "EUR"), store=store)
        await snapshot_classification_for_tracking(
            object(),
            _NewsItem(31, "HIGH", "USD", published_at=weekday_now - timedelta(minutes=90)),
            store=store,
        )
        assert store.recorded_news == []

        # Fresh published_at anchoring + universe-aware proxy selection (picks US500 from active universe)
        container.register_instance("settings", {"trading": {"asset_universe": ["US500", "EU50", "BTCUSD"]}})
        store.symbol_closes[("US500", None)] = 7350.0
        store.symbol_closes[("EURUSD", None)] = 1.1000
        await snapshot_classification_for_tracking(
            object(),
            _NewsItem(4, "BREAKING", "INVALID, USD", published_at=weekday_now - timedelta(minutes=10)),
        )
        assert len(store.recorded_news) == 1
        assert store.recorded_news[0]["symbol_checked"] == "US500"

        # Explicit asset_universe override + future published_at clamped to now + duplicate tag dedup
        store.symbol_closes[("EU50", None)] = 5100.0
        await snapshot_classification_for_tracking(
            object(),
            _NewsItem(41, "HIGH", "EUR, EUR", published_at=weekday_now + timedelta(minutes=5)),
            store=store,
            asset_universe=["EU50"],
        )
        assert store.recorded_news[-1]["symbol_checked"] == "EU50"

        # Non-dict / non-list settings branch covered cleanly
        container.register_instance("settings", {"trading": {"asset_universe": "not-a-list"}})
        await snapshot_classification_for_tracking(object(), _NewsItem(42, "MEDIUM", "EUR"), store=store)
        assert store.recorded_news[-1]["symbol_checked"] == "EURUSD"
        container.register_instance("settings", {"trading": "bad"})
        await snapshot_classification_for_tracking(object(), _NewsItem(43, "MEDIUM", "EUR"), store=store)

        # Weekend TradFi skip vs 24/7 BTC allowed on Saturday
        clock_state["now"] = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)  # Saturday
        store.symbol_closes[("BTCUSD", None)] = 95000.0
        pre_weekend_cnt = len(store.recorded_news)
        await snapshot_classification_for_tracking(object(), _NewsItem(44, "HIGH", "EUR"), store=store)
        assert len(store.recorded_news) == pre_weekend_cnt
        await snapshot_classification_for_tracking(object(), _NewsItem(45, "HIGH", "BTC"), store=store)
        assert len(store.recorded_news) == pre_weekend_cnt + 1
        clock_state["now"] = weekday_now

        # Error during record_news_classification_outcome caught cleanly
        store.raise_record_news = True
        await snapshot_classification_for_tracking(object(), _NewsItem(5, "MEDIUM", "USD"), store=store)
        store.raise_record_news = False

        # resolve_pending_news_outcomes: zero resolved (missing fresh bar -> kept pending; invalid p0=0 -> retired; >48h missing bar -> expired)
        now = weekday_now
        store.pending_news = [
            NewsOutcomeRecord(1, "GBPUSD", "HIGH", now - timedelta(hours=3), 1.25, None, None, None, None),
            NewsOutcomeRecord(2, "EURUSD", "HIGH", now - timedelta(hours=3), 0.0, None, None, None, None),
            NewsOutcomeRecord(3, "GBPUSD", "HIGH", now - timedelta(hours=50), 1.25, None, None, None, None),
        ]
        assert await resolve_pending_news_outcomes(object(), store=store) == 0
        assert set(store.unresolvable_ids) == {2, 3}
        assert store.commits == 1

        # Zero resolved and zero expired -> no commit
        store.pending_news = [
            NewsOutcomeRecord(4, "GBPUSD", "HIGH", now - timedelta(hours=3), 1.25, None, None, None, None),
        ]
        assert await resolve_pending_news_outcomes(object(), store=store) == 0
        assert store.commits == 1

        # resolve_pending_news_outcomes: extrema whipsaw + H1 ATR primary + H4 dict/scalar/bad/None fallback + naive timestamp
        store.pending_news = [
            NewsOutcomeRecord(
                10, "EURUSD", "BREAKING", (now - timedelta(hours=3)).replace(tzinfo=None), 1.0, None, None, None, None
            ),
            NewsOutcomeRecord(11, "GBPUSD", "HIGH", now - timedelta(hours=3), 1.0, None, None, None, None),
            NewsOutcomeRecord(12, "USDJPY", "MEDIUM", now - timedelta(hours=3), 100.0, None, None, None, None),
            NewsOutcomeRecord(13, "AUDUSD", "HIGH", now - timedelta(hours=3), 0.65, None, None, None, None),
            NewsOutcomeRecord(14, "US500", "HIGH", now - timedelta(hours=3), 5000.0, None, None, None, None),
        ]
        store.atr_jsons[("US500", "H1")] = json.dumps({"atr": 15.0})
        store.symbol_closes[("US500", "H1")] = 5000.0
        store.atr_jsons[("EURUSD", "H1")] = json.dumps({"atr": 0.001})
        store.symbol_closes[("EURUSD", "H1")] = None  # forces H4 fallback
        store.symbol_closes[("EURUSD", "H4")] = 1.0
        store.symbol_closes[("GBPUSD", "H4")] = 1.0
        store.symbol_closes[("USDJPY", "H4")] = 100.0
        store.symbol_closes[("AUDUSD", "H4")] = 0.0  # forces static fallback even if atr exists
        store.h4_atr_jsons["EURUSD"] = json.dumps({"atr": 0.002})
        store.h4_atr_jsons["GBPUSD"] = json.dumps(0.001)
        store.h4_atr_jsons["USDJPY"] = "{broken"
        store.atr_jsons[("GBPUSD", "H1")] = json.dumps({"atr": 0.0})  # non-positive ATR ignored
        store.h4_atr_jsons["AUDUSD"] = json.dumps({"atr": 0.01})
        # Intrabar whipsaw on US500: returns to 5000 close, but spiked to 5025 (0.50% excursion >= H1 2h ATR * 0.75)
        store.news_window_extrema["US500"] = (5025.0, 4995.0, 5000.0)
        store.news_window_closes = {"EURUSD": 1.005, "GBPUSD": 1.002, "USDJPY": 100.5, "AUDUSD": 0.655}
        assert await resolve_pending_news_outcomes(object(), store=store) == 5
        assert store.commits == 2
        us500_update = next(u for u in store.resolved_news_updates if u["outcome_id"] == 14)
        assert us500_update["move_pct_2h"] == 0.5
        assert us500_update["outcome_matched"] is True

        # Calibration < 15 still refreshes computed_at and clears stale directives
        store.resolved_news_rows = [
            NewsOutcomeRecord(i, "EURUSD", "HIGH", now, 1.0, 1.01, 1.0, True, now) for i in range(5)
        ]
        insuf = await compute_news_classification_calibration(object(), store=store)
        assert insuf["status"] == "insufficient_data"
        insuf_cfg = json.loads(store.configs["news_tier_calibration_directives"])
        assert insuf_cfg["directives"] == []
        assert insuf_cfg["computed_at"] == weekday_now.isoformat()

        # Calibration over-classified BREAKING (<40%, >=8), HIGH (<35%, >=12), MEDIUM (<30%, >=15) -> English directives
        rows_over: list[NewsOutcomeRecord] = []
        for i in range(8):
            rows_over.append(NewsOutcomeRecord(i, "EURUSD", "BREAKING", now, 1.0, 1.0, 0.01, i == 0, now))
        for i in range(12):
            rows_over.append(NewsOutcomeRecord(100 + i, "EURUSD", "HIGH", now, 1.0, 1.0, 0.01, i < 2, now))
        for i in range(15):
            rows_over.append(NewsOutcomeRecord(200 + i, "EURUSD", "MEDIUM", now, 1.0, 1.0, 0.01, i < 2, now))
        store.resolved_news_rows = rows_over
        cal_over = await compute_and_apply_tier_calibration(object(), store=store)
        assert cal_over["over_classification_suspected"] is True
        assert len(cal_over["directives"]) == 2
        assert all("hanya" not in d.lower() for d in cal_over["directives"])
        assert "Review BREAKING" in cal_over["recommendation"]

        # Healthy cohort -> OK & no directives (with <min_samples branch too)
        store.resolved_news_rows = [
            *[NewsOutcomeRecord(i, "EURUSD", "BREAKING", now, 1.0, 1.01, 1.0, True, now) for i in range(15)],
        ]
        cal_ok_small = await compute_and_apply_tier_calibration(object(), store=store)
        assert cal_ok_small["directives"] == []

        store.resolved_news_rows = [
            *[NewsOutcomeRecord(i, "EURUSD", "HIGH", now, 1.0, 1.01, 1.0, True, now) for i in range(12)],
            *[NewsOutcomeRecord(50 + i, "EURUSD", "MEDIUM", now, 1.0, 1.01, 0.5, True, now) for i in range(15)],
        ]
        cal_ok = await compute_and_apply_tier_calibration(object(), store=store)
        assert cal_ok["over_classification_suspected"] is False
        assert cal_ok["directives"] == []
    finally:
        container.reset()


@pytest.mark.asyncio
async def test_agent_performance_monitor_all_branches() -> None:
    store = _FakeAnalyticsStore()
    container = get_container()
    container.register_instance("analytics_query_store", store)
    try:
        # 1. Empty briefs
        empty_rep = await compute_agent_accuracy_report(object())
        assert empty_rep["stage1_bias_accuracy"]["overall"] == 0

        # 2. Briefs exist, all generated_at None -> valid_times empty branch
        store.briefs = [BriefSample(1, None, "{}"), BriefSample(2, None, None)]
        none_times = await compute_agent_accuracy_report(object(), store=store)
        assert none_times["stage1_bias_accuracy"]["total_checked"] == 0

        # 3. Naive + aware brief timestamps and candle timestamps + bad JSON + neutral + missing price
        base_naive = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=2)
        base_aware = base_naive.replace(tzinfo=UTC) - timedelta(hours=10)
        briefs: list[BriefSample] = [
            BriefSample(1, base_naive, "{bad_json"),
            BriefSample(99, datetime.now(UTC), None),
        ]
        candles: list[tuple[str, datetime, float]] = [
            # Proxy candles for EURUSD (EUR normal, USD inverted), GBPUSD, USDJPY (inverted), AUDUSD, XAUUSD
            ("EURUSD", base_naive, 1.1000),
            ("EURUSD", base_naive + timedelta(hours=5), 1.1100),
            ("EURUSD", base_aware, 1.1000),
            ("EURUSD", base_aware + timedelta(hours=5), 1.1100),  # EUR up (USD down)
            ("GBPUSD", base_naive, 1.2500),
            ("GBPUSD", base_naive + timedelta(hours=5), 1.2400),
            ("GBPUSD", base_aware, 1.2500),
            ("GBPUSD", base_aware + timedelta(hours=5), 1.2400),  # GBP down
            ("USDJPY", base_naive, 150.0),
            ("USDJPY", base_naive + timedelta(hours=5), 149.0),
            ("USDJPY", base_aware, 150.0),
            ("USDJPY", base_aware + timedelta(hours=5), 149.0),  # USDJPY down => JPY bullish
            ("AUDUSD", base_naive, 0.6500),
            ("AUDUSD", base_naive + timedelta(hours=5), 0.6600),
            ("AUDUSD", base_aware, 0.6500),
            ("AUDUSD", base_aware + timedelta(hours=5), 0.6600),  # AUD up
        ]
        store.h4_closes = candles

        # 6 briefs to hit >=5 per currency cleanly across accuracy levels:
        # EUR: 6/6 bullish -> 100% (>=60 -> 0.95)
        # USD: 3 bearish (correct since EURUSD up) + 3 bullish (wrong) -> 50% (45..59 -> 0.8)
        # GBP: 2 bearish (correct) + 4 bullish (wrong) -> 33.3% (30..44 -> 0.65)
        # JPY: 1 bullish (correct) + 5 bearish (wrong) -> 16.7% (<30 -> 0.5)
        # AUD: only on short horizon (<5 on long? Test short-only fallback via separate horizon!)
        for idx in range(6):
            biases = {
                "EUR": "bullish",
                "USD": "bearish" if idx < 3 else "bullish",
                "GBP": "bearish" if idx < 2 else "bullish",
                "JPY": "bullish" if idx < 1 else "bearish",
                "AUD": "bullish" if idx == 0 else "neutral",
                "CHF": "bullish",  # ignored currency
                "XAU": "bullish",  # no candles -> missing price_at_brief/price_after
            }
            ts = base_naive if idx == 0 else base_aware
            briefs.append(
                BriefSample(
                    idx + 2,
                    ts,
                    json.dumps({"confidence": 0.7, "currency_bias": biases}),
                )
            )
        store.briefs = briefs
        rep_mix = await compute_agent_accuracy_report(object(), days_back=10, store=store)
        assert rep_mix["stage1_bias_accuracy"]["interpretation"] == "ACCEPTABLE"
        assert "EUR" in rep_mix["stage1_bias_accuracy"]["by_currency"]

        # Trigger EXCELLENT (>=60), GOOD (>=55 & <60 -> e.g. 11/19 = 57.9%), BELOW_RANDOM (<50)
        # For GOOD: 19 EUR predictions, 11 bullish, 8 bearish -> 57.9%
        store.h4_closes = [
            ("EURUSD", base_aware, 1.1000),
            ("EURUSD", base_aware + timedelta(hours=5), 1.1100),
            ("GBPUSD", base_aware + timedelta(hours=26), 1.2600),  # Only long horizon!
            ("GBPUSD", base_aware, 1.2500),
        ]
        store.briefs = [
            BriefSample(
                i + 1,
                base_aware,
                json.dumps({"confidence": 0.6, "currency_bias": {"EUR": "bullish" if i < 11 else "bearish"}}),
            )
            for i in range(19)
        ]
        rep_good = await compute_agent_accuracy_report(object(), days_back=10, store=store)
        assert rep_good["stage1_bias_accuracy"]["interpretation"] == "GOOD"

        store.briefs = [
            BriefSample(i + 1, base_aware, json.dumps({"confidence": 0.8, "currency_bias": {"EUR": "bullish"}}))
            for i in range(5)
        ]
        rep_exc = await compute_agent_accuracy_report(object(), days_back=10, store=store)
        assert rep_exc["stage1_bias_accuracy"]["interpretation"] == "EXCELLENT"

        # BELOW_RANDOM + VIX >=30, >=20, <20, raise_vix
        store.briefs = [
            BriefSample(i + 1, base_aware, json.dumps({"confidence": 0.8, "currency_bias": {"EUR": "bearish"}}))
            for i in range(5)
        ]
        store.vix_close = 32.0
        assert await compute_dynamic_escalation_threshold(object(), base_limit=1, store=store) == 4
        store.vix_close = 22.0
        assert await compute_dynamic_escalation_threshold(object(), base_limit=1, store=store) == 3
        store.vix_close = 15.0
        assert await compute_dynamic_escalation_threshold(object(), base_limit=1, store=store) == 2
        store.vix_close = None
        assert await compute_dynamic_escalation_threshold(object(), base_limit=1, store=store) == 2
        # overall_acc >= 45 does not increment escalation limit (174->179 False branch)
        store.briefs = [
            BriefSample(i + 1, base_aware, json.dumps({"confidence": 0.8, "currency_bias": {"EUR": "bullish"}}))
            for i in range(5)
        ]
        assert await compute_dynamic_escalation_threshold(object(), base_limit=1, store=store) == 1
        store.raise_vix = True
        assert await compute_dynamic_escalation_threshold(object(), base_limit=2, store=store) == 2
        store.raise_vix = False

        # Multi-horizon: both 0, short only, long only, both>0
        saved_briefs = store.briefs
        store.briefs = []
        mh_none = await compute_agent_accuracy_report_multi_horizon(object(), store=store)
        assert mh_none["combined_overall_accuracy"] is None

        store.briefs = saved_briefs
        mh_short_only = await compute_agent_accuracy_report_multi_horizon(object(), store=store)
        assert mh_short_only["combined_overall_accuracy"] == 100.0

        store.briefs = [
            BriefSample(i + 1, base_aware, json.dumps({"confidence": 0.7, "currency_bias": {"GBP": "bullish"}}))
            for i in range(5)
        ]
        mh_long_only = await compute_agent_accuracy_report_multi_horizon(object(), store=store)
        assert mh_long_only["combined_overall_accuracy"] == 100.0

        # Both horizons populated + short-only currency fallback in get_currency_confidence_ceiling
        store.h4_closes = [
            ("EURUSD", base_aware, 1.1000),
            ("EURUSD", base_aware + timedelta(hours=5), 1.1100),  # short only (EUR bullish = 100%)
            ("GBPUSD", base_aware, 1.2500),
            ("GBPUSD", base_aware + timedelta(hours=5), 1.2600),
            ("GBPUSD", base_aware + timedelta(hours=26), 1.2400),  # long down
            ("USDJPY", base_aware, 150.0),
            ("USDJPY", base_aware + timedelta(hours=26), 149.0),  # JPY bullish
            ("AUDUSD", base_aware, 0.6500),
            ("AUDUSD", base_aware + timedelta(hours=26), 0.6600),  # AUD bullish
        ]
        store.briefs = [
            BriefSample(
                i + 1,
                base_aware,
                json.dumps(
                    {
                        "confidence": 0.7,
                        "currency_bias": {
                            "EUR": "bullish",  # short only => 100% -> 0.95
                            "GBP": "bullish"
                            if i < 1
                            else "bearish",  # short=20% long=80%? wait long down => bearish=win 5/6=83%; reverse to hit <30 and 30..45
                            "JPY": "bullish" if i < 2 else "bearish",  # long 2/6 = 33.3% -> 0.65
                            "AUD": "bullish" if i < 3 else "bearish",  # long 3/6 = 50% -> 0.8
                        },
                    }
                ),
            )
            for i in range(6)
        ]
        ceilings = await get_currency_confidence_ceiling(object(), days_back=10, store=store)
        assert ceilings["EUR"] == 0.95
        assert ceilings["JPY"] == 0.65
        assert ceilings["AUD"] == 0.8
        # Also verify <30% tier (0.5)
        store.briefs = [
            BriefSample(i + 1, base_aware, json.dumps({"confidence": 0.7, "currency_bias": {"GBP": "bullish"}}))
            for i in range(5)
        ]
        ceil_low = await get_currency_confidence_ceiling(object(), days_back=10, store=store)
        assert ceil_low["GBP"] == 0.5
    finally:
        container.reset()


@pytest.mark.asyncio
async def test_token_auditor_all_methods_with_and_without_session_hook() -> None:
    store = _FakeTokenAuditStore()
    container = get_container()
    container.register_instance("token_audit_store", store)
    old_hook = token_auditor.get_session
    try:
        token_auditor.get_session = None
        assert (await TokenAuditor.get_summary(hours=12))["hours"] == 12
        assert (await TokenAuditor.get_role_breakdown(hours=12, store=store))[0]["role"] == "technical"
        assert (await TokenAuditor.get_subsystem_breakdown(hours=12, store=store))[0]["subsystem"] == "stage2"
        assert (await TokenAuditor.get_symbol_breakdown(hours=12, store=store))[0]["symbol"] == "XAUUSD"
        assert (await TokenAuditor.get_provider_breakdown(hours=12, store=store))[0]["provider"] == "gemini"
        assert (await TokenAuditor.get_recent_logs(limit=10, store=store))[0]["limit"] == 10
        assert (await TokenAuditor.get_stage_and_slot_breakdown(hours=12, store=store))[0]["stage"] == "debate"
        assert (await TokenAuditor.get_cache_performance_audit(hours=12, store=store))["cache_hit_pct"] == 42.0
        assert (await TokenAuditor.get_cycle_cost_breakdown(cycle_id="c1", hours=12, store=store))["cycle_id"] == "c1"
        assert all(tx is None for tx in store.seen_tx)

        sentinel_tx = object()

        @asynccontextmanager
        async def _fake_get_session() -> Any:
            yield sentinel_tx

        store.seen_tx.clear()
        token_auditor.get_session = _fake_get_session
        await TokenAuditor.get_summary(hours=6, store=store)
        await TokenAuditor.get_role_breakdown(hours=6, store=store)
        await TokenAuditor.get_subsystem_breakdown(hours=6, store=store)
        await TokenAuditor.get_symbol_breakdown(hours=6, store=store)
        await TokenAuditor.get_provider_breakdown(hours=6, store=store)
        await TokenAuditor.get_recent_logs(limit=5, store=store)
        await TokenAuditor.get_stage_and_slot_breakdown(hours=6, store=store)
        await TokenAuditor.get_cache_performance_audit(hours=6, store=store)
        await TokenAuditor.get_cycle_cost_breakdown(cycle_id="c2", hours=6, store=store)
        assert store.seen_tx == [sentinel_tx] * 9
    finally:
        token_auditor.get_session = old_hook
        container.reset()


@pytest.mark.asyncio
async def test_analysis_tracker_all_branches() -> None:
    store = _FakeAnalyticsStore()
    container = get_container()
    container.register_instance("analytics_query_store", store)
    try:
        # Threshold hints & per-asset bias: missing / bad JSON / >=30% WR skipped
        assert await get_adaptive_threshold_hints(object()) == {}
        assert await get_per_asset_bias_report(object(), store=store) == {"flagged_combinations": {}, "raw_data": {}}

        store.configs["analysis_quality_report"] = "{bad"
        assert await get_adaptive_threshold_hints(object(), store=store) == {}
        assert await get_per_asset_bias_report(object(), store=store) == {"flagged_combinations": {}, "raw_data": {}}

        store.configs["analysis_quality_report"] = json.dumps(
            {
                "by_symbol": {"USDJPY": {"win_rate": 50.0, "total": 20}},
                "by_symbol_direction": {
                    "XAUUSD_sell": {"total": 2, "win_rate": 0.0},
                    "USDJPY_buy": {"total": 6, "win_rate": 50.0},
                },
            }
        )
        hints = await get_adaptive_threshold_hints(object(), store=store)
        assert hints["USDJPY"]["reason"] == "acceptable_performance"
        bias = await get_per_asset_bias_report(object(), store=store)
        assert bias["flagged_combinations"] == {}

        # analyze_debate_impact
        assert await analyze_debate_impact(object(), store=store) == {"insufficient_data": True}
        store.trades_with_analysis = [
            _make_trade_with_analysis(1, pnl_pct=2.0, was_debate_modified=False),
            _make_trade_with_analysis(2, pnl_pct=-1.0, was_debate_modified=False),
        ]
        debate_only_orig = await analyze_debate_impact(object(), store=store)
        assert debate_only_orig["debate_modified"]["total"] == 0
        store.trades_with_analysis.append(_make_trade_with_analysis(3, pnl_pct=1.0, was_debate_modified=True))
        debate_mixed = await analyze_debate_impact(object(), store=store)
        assert debate_mixed["debate_modified"]["total"] == 1

        # compute_factor_effectiveness: empty, bad json/non-list/non-str/minor + p0=0 edge + full FDR
        store.trades_with_analysis = []
        assert (await compute_factor_effectiveness(object(), store=store))["insufficient_data"] is True

        store.trades_with_analysis = [
            _make_trade_with_analysis(1, pnl_pct=-1.0, confluence_factors_json=None),
            _make_trade_with_analysis(2, pnl_pct=-1.0, confluence_factors_json="{bad"),
            _make_trade_with_analysis(3, pnl_pct=-1.0, confluence_factors_json=json.dumps({"not": "list"})),
            _make_trade_with_analysis(4, pnl_pct=-1.0, confluence_factors_json=json.dumps([123, "f_zero"])),
            *[
                _make_trade_with_analysis(5 + i, pnl_pct=-1.0, confluence_factors_json=json.dumps(["f_zero"]))
                for i in range(4)
            ],
        ]
        eff_p0_zero = await compute_factor_effectiveness(object(), store=store)
        assert eff_p0_zero["factor_effectiveness"]["f_zero"]["p_value"] == 1.0

        # Cohort with min_trades=30 covering strong/neg/insig/keep/decrease/drop and overrides -2,-1,skip,+1,+2
        # Build 40 trades:
        # baseline p0 = 20/40 = 0.50
        # f_strong (+2, >=65%): 10/10 win (WR=100%, sig -> STRONG_PREDICTOR, increase_weight, +2)
        # f_neg (-2, <30%): 0/10 win (WR=0%, sig -> NEGATIVE_PREDICTOR, drop_factors, -2)
        # f_drop_mild (-1, 30..34.9%): 3/9 win -> 33.3% (drop_factors, -1)
        # f_weak (-1, 35..39.9%): 3/8 win -> 37.5% (<45 -> decrease_weight, <40 -> -1)
        # f_keep (none, 45..54.9%): 5/10 win -> 50% (keep_as_is, no override)
        # f_mid (+1, 55..64.9%): 6/10 win -> 60% (increase_weight, +1)
        # f_small (<5): 3 trades (ignored)
        cohort: list[ClosedTradeWithAnalysis] = []
        for idx in range(40):
            win = idx < 20
            factors: list[str] = []
            if idx < 10:
                factors.append("f_strong")
            if 20 <= idx < 30:
                factors.append("f_neg")
            if (0 <= idx < 3) or (20 <= idx < 26):
                factors.append("f_drop_mild")
            if (3 <= idx < 6) or (26 <= idx < 31):
                factors.append("f_weak")
            if (6 <= idx < 11) or (31 <= idx < 36):
                factors.append("f_keep")
            if (11 <= idx < 17) or (36 <= idx < 40):
                factors.append("f_mid")
            if idx < 3:
                factors.append("f_small")
            cohort.append(
                _make_trade_with_analysis(
                    idx + 1,
                    pnl_pct=1.0 if win else -1.0,
                    exit_reason="tp_hit" if win else "sl_hit",
                    confluence_score=None if idx == 0 else (3 if idx < 5 else 9),
                    confluence_factors_json=json.dumps(factors),
                    decision_source=None if idx < 5 else ("fallback" if idx < 12 else "minor"),
                )
            )
        store.trades_with_analysis = cohort
        recs = await compute_factor_weights_recommendation(object(), min_trades=30, store=store)
        assert "f_strong" in recs["recommendations"]["increase_weight"]
        assert "f_neg" in recs["recommendations"]["drop_factors"]
        assert "f_weak" in recs["recommendations"]["decrease_weight"]
        assert "f_keep" in recs["recommendations"]["keep_as_is"]

        dyn_note = await compute_dynamic_factor_weights(
            object(), store=store
        )  # default min_trades=50 -> insufficient ""
        assert dyn_note == ""
        store.trades_with_analysis = cohort + [
            _make_trade_with_analysis(100 + i, pnl_pct=1.0 if i < 5 else -1.0, confluence_factors_json="[]")
            for i in range(10)
        ]
        dyn_both = await compute_dynamic_factor_weights(object(), store=store)
        assert "HEAVILY WEIGHT" in dyn_both and "IGNORE OR PENALIZE" in dyn_both

        ovr_applied = await compute_and_persist_factor_point_overrides(object(), min_trades=30, store=store)
        assert ovr_applied["overrides"]["f_strong"] == 2
        assert ovr_applied["overrides"]["f_mid"] == 1
        assert ovr_applied["overrides"]["f_neg"] == -2
        assert ovr_applied["overrides"]["f_weak"] == -1
        assert "f_keep" not in ovr_applied["overrides"]

        # Test skipped when < min_trades & empty recs branch when only f_keep exists
        store.trades_with_analysis = [
            _make_trade_with_analysis(
                i, pnl_pct=1.0 if i < 25 else -1.0, confluence_factors_json=json.dumps(["f_keep"])
            )
            for i in range(50)
        ]
        assert await compute_dynamic_factor_weights(object(), store=store) == ""
        assert await compute_and_persist_factor_point_overrides(object(), min_trades=999, store=store) == {
            "status": "skipped"
        }
        # Only increase branch without drop_factors
        store.trades_with_analysis = [
            _make_trade_with_analysis(
                i, pnl_pct=1.0 if i < 40 else -1.0, confluence_factors_json=json.dumps(["f_good"])
            )
            for i in range(50)
        ]
        recs_no_drop = await compute_factor_weights_recommendation(object(), min_trades=30, store=store)
        assert recs_no_drop["prompt_update_suggestion"] == "Current factor weights are performing adequately."
        assert "IGNORE" not in await compute_dynamic_factor_weights(object(), store=store)

        # Only drop branch without increase_weight
        store.trades_with_analysis = [
            _make_trade_with_analysis(i, pnl_pct=-1.0 if i < 40 else 1.0, confluence_factors_json=json.dumps(["f_bad"]))
            for i in range(50)
        ]
        dyn_drop_only = await compute_dynamic_factor_weights(object(), store=store)
        assert "IGNORE OR PENALIZE" in dyn_drop_only and "HEAVILY WEIGHT" not in dyn_drop_only

        # Confluence calibration: <30, DECREASE_TO, INCREASE_TO, MAINTAIN
        store.trades_with_analysis = cohort[:20]
        assert (await get_confluence_calibration_status(object(), store=store))["status"] == "insufficient_data"

        store.trades_with_analysis = [
            _make_trade_with_analysis(i, pnl_pct=1.0, confluence_score=None if i == 0 else 4) for i in range(30)
        ]
        cal_dec = await get_confluence_calibration_status(object(), store=store)
        assert cal_dec["recommendation"] == "DECREASE_TO_4"

        store.trades_with_analysis = [_make_trade_with_analysis(i, pnl_pct=1.0, confluence_score=9) for i in range(30)]
        cal_inc = await get_confluence_calibration_status(object(), store=store)
        assert cal_inc["recommendation"] == "INCREASE_TO_9"

        store.trades_with_analysis = [_make_trade_with_analysis(i, pnl_pct=-1.0, confluence_score=5) for i in range(30)]
        cal_maint = await get_confluence_calibration_status(object(), store=store)
        assert cal_maint["recommendation"] == "MAINTAIN"

        # Direction accuracy report: empty + direction_correct_24h None vs set
        store.direction_samples = []
        assert await get_direction_accuracy_report(object(), store=store) == {"insufficient_data": True}
        store.direction_samples = [
            AnalysisDirectionSample("XAUUSD", "buy", 0.7, True, None, datetime.now(UTC), 7),
            AnalysisDirectionSample("XAUUSD", "sell", 0.6, False, False, datetime.now(UTC), 6),
        ]
        dir_rep = await get_direction_accuracy_report(object(), store=store)
        assert dir_rep["total_evaluated_24h"] == 1

        # Score inflation: <20, INFLATING, DEFLATING, STABLE
        now = datetime.now(UTC)
        store.confluence_samples = [(now, 7)] * 10
        assert await detect_score_inflation(object(), store=store) == {"insufficient_data": True}

        store.confluence_samples = [(now, 5)] * 10 + [(now, 8)] * 10
        assert (await detect_score_inflation(object(), store=store))["direction"] == "INFLATING"
        store.confluence_samples = [(now, 8)] * 10 + [(now, 5)] * 10
        assert (await detect_score_inflation(object(), store=store))["direction"] == "DEFLATING"
        store.confluence_samples = [(now, 7)] * 20
        assert (await detect_score_inflation(object(), store=store))["direction"] == "STABLE"

        # Model source performance: None source & >=5 vs <5
        store.trades_with_analysis = [
            *[_make_trade_with_analysis(i, exit_reason="tp_hit", decision_source=None) for i in range(5)],
            *[_make_trade_with_analysis(20 + i, exit_reason="sl_hit", decision_source="minor") for i in range(2)],
        ]
        src_rep = await compute_model_source_performance(object(), store=store)
        assert "unknown" in src_rep["by_decision_source"]
        assert "minor" not in src_rep["by_decision_source"]
    finally:
        container.reset()


@pytest.mark.asyncio
async def test_trade_autopsy_and_behavioral_diagnostics_full_coverage() -> None:
    store = _FakeAnalyticsStore()
    container = get_container()
    container.register_instance("analytics_query_store", store)
    try:
        # _prune_excess_autopsies fail-safe
        store.raise_prune = True
        await _prune_excess_autopsies(object(), store=store)
        store.raise_prune = False

        # run_trade_autopsy early exits & full pattern paths
        no_aid = _AutopsyTrade(1, None, "XAUUSD", None, 1.0, "sl_hit", -1.0)
        assert await run_trade_autopsy(object(), no_aid, store=store) == {}

        with_aid = _AutopsyTrade(2, 55, "XAUUSD", datetime(2026, 1, 5, 22, 0, tzinfo=UTC), 1.0, "sl_hit", -1.5)
        store.autopsy_ctx = None
        assert await run_trade_autopsy(object(), with_aid, store=store) == {}

        # Invalid confluence_factors_json + all 4 patterns + commit=True
        store.autopsy_ctx = AutopsyContext(
            analysis_id=55,
            brief_id=9,
            brief_generated_at=datetime(2026, 1, 5, 16, 0, tzinfo=UTC),  # 6h old -> STALE_BRIEF_LOSS
            confluence_factors_json="{bad",
            vix_close_at_entry=25.0,  # >22 -> HIGH_VIX_LOSS
        )
        res_patterns = await run_trade_autopsy(object(), with_aid, commit=True)
        names = {p["pattern"] for p in res_patterns["patterns"]}
        assert names == {"HIGH_VIX_LOSS", "STALE_BRIEF_LOSS", "QUICK_SL_HIT", "OFF_PEAK_LOSS"}
        assert store.pruned_calls == 1 and store.commits == 1

        # Valid confluence factors + fresh factor_failure_stats (raw_val None + was_loss=True) + win trade + commit=False
        await _update_factor_failure_stats(object(), ["OB"], "XAUUSD", was_loss=True, store=store)
        assert json.loads(store.configs["factor_failure_stats"])["XAUUSD_OB"] == {"failures": 1, "total": 1}
        store.configs["factor_failure_stats"] = "{corrupt"
        await _update_factor_failure_stats(object(), ["FVG"], "XAUUSD", was_loss=False, store=store)
        assert json.loads(store.configs["factor_failure_stats"])["XAUUSD_FVG"] == {"failures": 0, "total": 1}

        no_open_ts_trade = _AutopsyTrade(5, 55, "XAUUSD", None, 1.0, "sl_hit", -1.0)
        res_no_open = await run_trade_autopsy(object(), no_open_ts_trade, commit=False, store=store)
        assert {p["pattern"] for p in res_no_open["patterns"]} == {"HIGH_VIX_LOSS", "QUICK_SL_HIT"}

        win_trade = _AutopsyTrade(3, 55, "XAUUSD", datetime(2026, 1, 5, 10, 0, tzinfo=UTC), 5.0, "tp_hit", 2.0)
        store.autopsy_ctx = AutopsyContext(
            analysis_id=55,
            brief_id=9,
            brief_generated_at=datetime(2026, 1, 5, 9, 0, tzinfo=UTC),
            confluence_factors_json=json.dumps(["FVG", "OB"]),
            vix_close_at_entry=15.0,
        )
        res_win = await run_trade_autopsy(object(), win_trade, commit=False, store=store)
        assert res_win["patterns"] == []

        # Loss outside patterns + commit=False
        loss_quiet = _AutopsyTrade(4, 55, "XAUUSD", datetime(2026, 1, 5, 10, 0, tzinfo=UTC), 5.0, "sl_hit", -1.0)
        store.autopsy_ctx = AutopsyContext(55, 9, datetime(2026, 1, 5, 9, 0, tzinfo=UTC), None, 25.0)
        res_nc = await run_trade_autopsy(object(), loss_quiet, commit=False, store=store)
        assert len(res_nc["patterns"]) == 1 and store.commits == 1

        # summarize_recent_patterns: corrupt json, missing analyzed_at, old date, medium sev, high sev, outer exception
        now = datetime.now(UTC)
        store.configs.clear()
        store.configs["autopsy_bad"] = "{broken"
        store.configs["autopsy_no_ts"] = json.dumps({"patterns": []})
        store.configs["autopsy_old"] = json.dumps(
            {
                "analyzed_at": (now - timedelta(hours=48)).isoformat(),
                "patterns": [{"severity": "high", "pattern": "OLD"}],
            }
        )
        store.configs["autopsy_med"] = json.dumps(
            {"analyzed_at": now.isoformat(), "patterns": [{"severity": "medium", "pattern": "MED"}]}
        )
        store.configs["autopsy_hi"] = json.dumps(
            {"analyzed_at": now.isoformat(), "patterns": [{"severity": "high", "pattern": "HI", "detail": "detail"}]}
        )
        summary = await summarize_recent_patterns(object(), hours_back=24, store=store)
        assert summary["has_critical_patterns"] is True
        assert summary["pattern_count"] == 1

        store.raise_list_prefix = True
        summary_err = await summarize_recent_patterns(object(), store=store)
        assert summary_err["has_critical_patterns"] is False
        store.raise_list_prefix = False

        # Behavioral bias calculators & fallbacks
        assert diagnose_behavioral_biases([]).total_trades == 0
        assert calculate_price_anchoring([]) == (0.0, "LOW")

        d0 = datetime(2026, 1, 1, 10, 0, tzinfo=UTC)
        # Missing attributes/pnl=0/no timestamps
        assert calculate_disposition_effect([_AltTrade()]) == (1.0, "LOW")
        assert calculate_overtrading_drag([_AltTrade(pnl=10.0, open_time=d0)], initial_equity=0.0) == (0.0, "LOW")

        # SEVERE disposition (>=2.0), SEVERE drag (<-2.0%), SEVERE chasing (>=0.25), SEVERE anchoring (>=0.45)
        severe_trades: list[Any] = [
            # 3 calm days (1 win each -> +1.0% / day each; short winning hold 60s)
            _AltTrade(
                realized_pnl=100.0, opened_at=d0, closed_at=d0 + timedelta(seconds=60), open_price=1.1000
            ),  # 1.1000 round
            _AltTrade(
                realized_pnl=100.0, entry_time=d0 + timedelta(days=1), holding_seconds=60.0, entry_price=1.1050
            ),  # round
            _AltTrade(
                pnl=100.0,
                open_time=d0 + timedelta(days=2),
                close_time=d0 + timedelta(days=2, seconds=60),
                open_price=1.1012,
            ),
            # 1 busy day with 4 losing trades -> -4.0% on busy day (drag = -4 - 1 = -5% -> SEVERE); holding 240s <= 300s -> chasing!
            _AltTrade(
                pnl=-100.0,
                open_time=d0 + timedelta(days=3, hours=1),
                close_time=d0 + timedelta(days=3, hours=1, seconds=240),
                open_price=1.1000,
            ),
            _AltTrade(
                pnl=-100.0,
                open_time=d0 + timedelta(days=3, hours=2),
                close_time=d0 + timedelta(days=3, hours=2, seconds=240),
                open_price=1.1050,
            ),
            _AltTrade(
                pnl=-100.0,
                open_time=d0 + timedelta(days=3, hours=3),
                close_time=d0 + timedelta(days=3, hours=3, seconds=240),
                open_price=1.1100,
            ),
            _AltTrade(
                pnl=-100.0,
                open_time=d0 + timedelta(days=3, hours=4),
                close_time=d0 + timedelta(days=3, hours=4, seconds=240),
                open_price=1.1150,
            ),
            # non-positive price ignored in anchoring
            _AltTrade(pnl=-10.0, open_price=0.0),
        ]
        diag_sev = diagnose_behavioral_biases(severe_trades, initial_equity=10000.0)
        assert diag_sev.disposition_severity == "SEVERE"
        assert diag_sev.overtrading_severity == "SEVERE"
        assert diag_sev.chasing_severity == "SEVERE"
        assert diag_sev.price_anchoring_severity == "SEVERE"

        # MODERATE bands for disposition (1.4..1.99), drag (-2.0..-0.5), chasing (0.12..0.24), anchoring (0.30..0.44)
        # Also test no-busy-day calm-only (<=2 trades/day across >=3 days)
        calm_only = [
            _AltTrade(pnl=50.0, open_time=d0 + timedelta(days=i), holding_seconds=1000.0, open_price=1.1013)
            for i in range(3)
        ]
        assert calculate_overtrading_drag(calm_only) == (0.0, "LOW")

        moderate_trades: list[Any] = [
            # 3 calm days: each +1 trade +100 (+1%) & hold 1000s (round price on 2 trades + non-round on others)
            _AltTrade(pnl=100.0, open_time=d0, holding_seconds=1000.0, open_price=1.1000),
            _AltTrade(pnl=100.0, open_time=d0 + timedelta(days=1), holding_seconds=1000.0, open_price=1.1000),
            _AltTrade(pnl=100.0, open_time=d0 + timedelta(days=2), holding_seconds=1000.0, open_price=1.1013),
            # busy day: 3 losses total -25 (+1%-? wait net 0%? no -20 total -> avg_busy=-0.2%, avg_calm=+1.0% -> drag=-1.2% MODERATE)
            # loss hold: 1 trade 200s (chasing 1/6=0.17 MODERATE) + 2 trades 2200s => avg loss=(200+2200+2200)/3=1533s => ratio=1.53 MODERATE!
            _AltTrade(pnl=-10.0, open_time=d0 + timedelta(days=3, hours=1), holding_seconds=200.0, open_price=1.1013),
            _AltTrade(pnl=-5.0, open_time=d0 + timedelta(days=3, hours=2), holding_seconds=2200.0, open_price=1.1017),
            _AltTrade(pnl=-5.0, open_time=d0 + timedelta(days=3, hours=3), holding_seconds=2200.0, open_price=1.1021),
        ]
        diag_mod = diagnose_behavioral_biases(moderate_trades, initial_equity=10000.0)
        assert diag_mod.disposition_severity == "MODERATE"
        assert diag_mod.overtrading_severity == "MODERATE"
        assert diag_mod.chasing_severity == "MODERATE"
        assert diag_mod.price_anchoring_severity == "MODERATE"

        # LOW bands cleanly across busy/calm days
        low_trades: list[Any] = [
            _AltTrade(pnl=10.0, open_time=d0, holding_seconds=1000.0, open_price=1.1013),
            _AltTrade(pnl=10.0, open_time=d0 + timedelta(days=1), holding_seconds=1000.0, open_price=1.1017),
            _AltTrade(pnl=10.0, open_time=d0 + timedelta(days=2), holding_seconds=1000.0, open_price=1.1021),
            _AltTrade(pnl=50.0, open_time=d0 + timedelta(days=3, hours=1), holding_seconds=1000.0, open_price=1.1023),
            _AltTrade(pnl=-5.0, open_time=d0 + timedelta(days=3, hours=2), holding_seconds=1000.0, open_price=1.1027),
            _AltTrade(pnl=-5.0, open_time=d0 + timedelta(days=3, hours=3), holding_seconds=1000.0, open_price=1.1029),
        ]
        diag_low = diagnose_behavioral_biases(low_trades, initial_equity=10000.0)
        assert diag_low.primary_vulnerability == "Minimal systemic cognitive bias detected."

        # extract_shadow_rules_from_trades
        b_trades = [
            BrokerTrade(
                ticket=str(i),
                symbol="EURUSD",
                action="buy",
                lots=0.1,
                open_time=datetime(2026, 1, 5, 10, 0, tzinfo=UTC),
                close_time=datetime(2026, 1, 5, 12, 0, tzinfo=UTC),
                open_price=1.1000,
                close_price=1.1050,
                pnl=50.0,
                holding_seconds=7200.0,
            )
            for i in range(6)
        ]
        rules = extract_shadow_rules_from_trades(b_trades, min_cluster_trades=5)
        assert len(rules) == 1
    finally:
        container.reset()
