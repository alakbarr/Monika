from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

import pandas as pd
import pytest

from monika.application.analytics import performance_reviewer
from monika.application.analytics.chart_generator import (
    generate_candlestick_chart,
    generate_candlestick_chart_async,
    generate_configured_workspace_chart,
    generate_configured_workspace_chart_async,
    generate_equity_curve_chart,
    generate_smc_candlestick_chart,
)
from monika.application.analytics.paper_equity_projector import PaperEquityProjector
from monika.application.analytics.paper_fill_evaluator import (
    PaperFillEvaluator,
    apply_swap_cost_to_pnl_pct,
)
from monika.application.analytics.paper_position_book import (
    PaperPositionBook,
    get_paper_initial_balance,
    savepoint_ctx,
)
from monika.application.analytics.paper_suspension import (
    _normalize_strategy_id,
    _normalize_symbol,
    check_and_suspend_poor_performers,
    check_recent_streak,
    get_streak_status,
    get_suspended_symbols,
    suspend_symbol,
    unsuspend_all,
    unsuspend_symbol,
)
from monika.application.analytics.paper_tracker import PaperTracker, _get_paper_tracker_lock
from monika.application.analytics.performance_reviewer import (
    _resolve_store as _resolve_reviewer_store,
    analyze_failure_patterns,
    evaluate_candidate_lessons,
    generate_fundamental_performance_review,
    generate_weekly_review,
    should_regenerate_fundamental_notes,
)
from monika.core.container import get_container
from monika.core import paths as paths_mod
from monika.core.risk.trailing_math import AI_R_RATCHET_MODE
from monika.domain.ports.analytics_store_port import (
    AnalysisDirectionSample,
    AutopsyContext,
    BarSnapshot,
    BriefSample,
    CandidateLessonRecord,
    ClosedTradeSummary,
    ClosedTradeWithAnalysis,
    NewsOutcomeRecord,
    PaperTradeView,
)
from monika.domain.ports.notification_port import NotificationDeliveryResult


class _FakeNotifier:
    async def send_message(self, message: str) -> None:
        return None

    async def send_info(self, message: str) -> None:
        return None

    async def send_warning(self, message: str) -> None:
        return None

    async def send_critical(self, message: str) -> None:
        return None


class _FakeNotificationPort:
    def __init__(self, *, fail: bool = False) -> None:
        self._notifier = _FakeNotifier()
        self.fail = fail
        self.warnings: list[str] = []
        self.criticals: list[str] = []

    @property
    def notifier(self) -> _FakeNotifier:
        return self._notifier

    async def send_info(self, message: str) -> NotificationDeliveryResult:
        return NotificationDeliveryResult(delivered=True)

    async def send_markdown(self, message: str) -> NotificationDeliveryResult:
        return NotificationDeliveryResult(delivered=True)

    async def send_warning(self, message: str) -> NotificationDeliveryResult:
        if self.fail:
            raise RuntimeError("warning error")
        self.warnings.append(message)
        return NotificationDeliveryResult(delivered=True)

    async def send_critical(self, message: str) -> NotificationDeliveryResult:
        if self.fail:
            raise RuntimeError("critical error")
        self.criticals.append(message)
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


@dataclass
class _MutableTrade:
    id: Optional[int] = 1
    analysis_id: Optional[int] = 10
    symbol: str = "XAUUSD"
    direction: str = "buy"
    entry_price: float = 2000.0
    stop_loss: float = 1990.0
    take_profit: float = 2020.0
    initial_stop_loss: Optional[float] = 1990.0
    initial_risk_pct: Optional[float] = 1.0
    accounting_status: Optional[str] = "ok"
    opened_at: Optional[datetime] = datetime(2026, 1, 5, 10, 0, tzinfo=UTC)
    closed_at: Optional[datetime] = None
    filled_at: Optional[datetime] = None
    exit_price: Optional[float] = None
    exit_reason: Optional[str] = None
    pnl_pct: Optional[float] = None
    holding_hours: Optional[float] = None
    status: str = "open"
    risk_pct: Optional[float] = 1.0
    slippage_applied: Optional[float] = 0.0
    is_pending_fill: bool = False
    stated_entry_price: Optional[float] = None
    requested_lot: Optional[float] = 0.1
    source_strategy_id: Optional[str] = "strat_a"
    decision_source: Optional[str] = "primary"
    trailing_override_json: Optional[str] = None
    detection_method: Optional[str] = None
    sl_updated_at: Optional[datetime] = None


class _FakePaperTrackerStore:
    def __init__(self) -> None:
        self.open_trades: list[PaperTradeView] = []
        self.bars_by_tf: dict[str, list[BarSnapshot]] = {}
        self.recent_bars: dict[str, list[BarSnapshot]] = {}
        self.fallback_price: Optional[float] = None
        self.latest_price: Optional[float] = 2000.0
        self.trade_by_analysis: dict[int, PaperTradeView] = {}
        self.analysis_sl: Optional[float] = 1990.0
        self.analysis_strategy_id: Optional[str] = "strat_a"
        self.has_news: bool = False
        self.raise_news: bool = False
        self.raise_sync_fill: bool = False
        self.raise_factor: bool = False
        self.raise_strategy_id: bool = False
        self.raise_list_bars: bool = False
        self.raise_rollback: bool = False
        self.raise_close_link: bool = False
        self.stats_pairs: list[tuple[ClosedTradeSummary, Optional[ClosedTradeWithAnalysis]]] = []
        self.high_autopsies: int = 0
        self.recent_exit_reasons: list[str] = []
        self.ok_closed_trades: list[ClosedTradeSummary] = []
        self.created_trades: list[Mapping[str, object]] = []
        self.linked_sl_updates: list[tuple[int, float]] = []
        self.closed_linked: list[int] = []
        self.commits: int = 0
        self.rollbacks: int = 0

    async def update_linked_open_position_sl(
        self, analysis_id: int, new_sl: float, *, tx: Optional[object] = None
    ) -> None:
        self.linked_sl_updates.append((analysis_id, new_sl))

    async def get_open_paper_trade_by_analysis(
        self, analysis_id: int, *, tx: Optional[object] = None
    ) -> Optional[PaperTradeView]:
        return self.trade_by_analysis.get(analysis_id)

    async def get_analysis_stop_loss(self, analysis_id: int, *, tx: Optional[object] = None) -> Optional[float]:
        return self.analysis_sl

    async def close_linked_position_and_plans(
        self,
        *,
        analysis_id: int,
        closed_at: datetime,
        pnl_usd: Optional[float],
        stop_loss: float,
        tx: Optional[object] = None,
    ) -> None:
        if self.raise_close_link:
            raise RuntimeError("close linked error")
        self.closed_linked.append(analysis_id)

    async def get_latest_price_close(
        self,
        symbol: str,
        *,
        aliases: Sequence[str],
        preferred_timeframe: str = "H4",
        fallback_price: Optional[float] = None,
        tx: Optional[object] = None,
    ) -> Optional[float]:
        return self.latest_price

    async def create_paper_trade(self, fields: Mapping[str, object], *, tx: Optional[object] = None) -> None:
        self.created_trades.append(fields)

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
    ) -> list[BarSnapshot]:
        if self.raise_list_bars:
            raise RuntimeError("bars lookup error")
        return list(self.bars_by_tf.get(timeframe, []))

    async def has_high_impact_calendar_event(
        self,
        currencies: Sequence[str],
        *,
        start_time: datetime,
        end_time: datetime,
        tx: Optional[object] = None,
    ) -> bool:
        if self.raise_news:
            raise RuntimeError("calendar error")
        return self.has_news

    async def list_recent_bars(
        self,
        symbol_aliases: Sequence[str],
        timeframe: str,
        *,
        as_of: datetime,
        limit: int,
        tx: Optional[object] = None,
    ) -> list[BarSnapshot]:
        return list(self.recent_bars.get(timeframe, []))

    async def list_open_paper_trades(self, *, tx: Optional[object] = None) -> list[PaperTradeView]:
        return list(self.open_trades)

    async def get_latest_bar_close_fallback(
        self,
        symbol_aliases: Sequence[str],
        timeframes: Sequence[str],
        *,
        as_of: datetime,
        tx: Optional[object] = None,
    ) -> Optional[float]:
        return self.fallback_price

    async def record_factor_outcomes(
        self,
        *,
        paper_trade_id: Optional[int],
        analysis_id: int,
        symbol: str,
        exit_reason: Optional[str],
        pnl_pct: Optional[float],
        tx: Optional[object] = None,
    ) -> None:
        if self.raise_factor:
            raise RuntimeError("factor error")

    async def get_analysis_strategy_id(self, analysis_id: int, *, tx: Optional[object] = None) -> Optional[str]:
        if self.raise_strategy_id:
            raise RuntimeError("strategy id error")
        return self.analysis_strategy_id

    async def get_analysis_specialist_biases(
        self, analysis_id: int, *, tx: Optional[object] = None
    ) -> Optional[dict[str, object]]:
        return None

    async def sync_pending_fill(
        self,
        *,
        trade: PaperTradeView,
        fill_time: datetime,
        fill_price: float,
        tx: Optional[object] = None,
    ) -> None:
        if self.raise_sync_fill:
            raise RuntimeError("sync fill error")

    async def list_statistics_pairs(
        self,
        *,
        now: datetime,
        days_back: Optional[int] = None,
        symbol: Optional[str] = None,
        strategy_ids: Optional[Sequence[str]] = None,
        tx: Optional[object] = None,
    ) -> list[tuple[ClosedTradeSummary, Optional[ClosedTradeWithAnalysis]]]:
        return list(self.stats_pairs)

    async def count_high_severity_autopsies(self, *, tx: Optional[object] = None) -> int:
        return self.high_autopsies

    async def list_recent_sl_tp_exit_reasons(self, *, limit: int = 4, tx: Optional[object] = None) -> list[str]:
        return list(self.recent_exit_reasons)

    async def list_ok_closed_trades(
        self, *, as_of: Optional[datetime] = None, tx: Optional[object] = None
    ) -> list[ClosedTradeSummary]:
        return list(self.ok_closed_trades)

    async def commit_tx(self, tx: Optional[object] = None) -> None:
        self.commits += 1

    async def rollback_tx(self, tx: Optional[object] = None) -> None:
        self.rollbacks += 1
        if self.raise_rollback:
            raise RuntimeError("rollback error")


class _FakeAnalyticsStore:
    def __init__(self) -> None:
        self.configs: dict[str, str] = {}
        self.closed_trades: list[ClosedTradeSummary] = []
        self.closed_by_symbol: dict[str, list[ClosedTradeSummary]] = {}
        self.trades_with_analysis: list[ClosedTradeWithAnalysis] = []
        self.briefs: list[BriefSample] = []
        self.h4_closes: list[tuple[str, datetime, float]] = []
        self.lessons: list[CandidateLessonRecord] = []
        self.lesson_updates: list[dict[str, Any]] = []
        self.commits: int = 0
        self.wa_calls: int = 0
        self.wa_raise_on_calls: set[int] = set()
        self.raise_upsert_cfg: bool = False
        self.raise_conf_samples: bool = False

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
        if self.raise_upsert_cfg:
            raise RuntimeError("upsert config err")
        self.configs[key] = value

    async def list_configs_by_prefix(
        self,
        prefix: str,
        *,
        order_by_updated: bool = False,
        limit: Optional[int] = None,
        tx: Optional[object] = None,
    ) -> list[tuple[str, str]]:
        return [(k, v) for k, v in self.configs.items() if k.startswith(prefix)]

    async def prune_configs_by_prefix(self, prefix: str, *, keep_latest: int = 200, tx: Optional[object] = None) -> int:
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
        if symbol and symbol in self.closed_by_symbol:
            rows = self.closed_by_symbol[symbol]
        else:
            rows = list(self.closed_trades)
        if closed_gte is not None:
            rows = [r for r in rows if r.closed_at and r.closed_at >= closed_gte]
        if closed_lt is not None:
            rows = [r for r in rows if r.closed_at and r.closed_at < closed_lt]
        return rows[:limit] if limit is not None else rows

    async def get_closed_trade_by_analysis_id(
        self, analysis_id: int, *, closed_since: datetime, tx: Optional[object] = None
    ) -> Optional[ClosedTradeSummary]:
        return None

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
        self.wa_calls += 1
        if self.wa_calls in self.wa_raise_on_calls:
            raise RuntimeError(f"wa err on call {self.wa_calls}")
        return list(self.trades_with_analysis)

    async def list_direction_samples(
        self, *, since: datetime, tx: Optional[object] = None
    ) -> list[AnalysisDirectionSample]:
        return []

    async def list_confluence_score_samples(
        self, *, since: datetime, tx: Optional[object] = None
    ) -> list[tuple[datetime, int]]:
        if self.raise_conf_samples:
            raise RuntimeError("conf samples err")
        return []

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
        return None

    async def get_autopsy_context(
        self, analysis_id: int, *, opened_at: datetime, tx: Optional[object] = None
    ) -> Optional[AutopsyContext]:
        return None

    async def get_latest_symbol_close(
        self, symbol: str, *, timeframe: Optional[str] = None, tx: Optional[object] = None
    ) -> Optional[float]:
        return None

    async def get_latest_h4_atr_json(self, symbol: str, *, tx: Optional[object] = None) -> Optional[str]:
        return None

    async def get_latest_atr_json(
        self, symbol: str, *, timeframe: str = "H1", tx: Optional[object] = None
    ) -> Optional[str]:
        return None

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
        return None

    async def list_pending_news_outcomes(
        self, *, classified_before: datetime, limit: int = 200, tx: Optional[object] = None
    ) -> list[NewsOutcomeRecord]:
        return []

    async def get_news_window_bar_close(
        self, symbol: str, *, start_time: datetime, end_time: datetime, tx: Optional[object] = None
    ) -> Optional[float]:
        return None

    async def get_news_window_price_extrema(
        self, symbol: str, *, start_time: datetime, end_time: datetime, tx: Optional[object] = None
    ) -> Optional[tuple[float, float, float]]:
        return None

    async def mark_news_outcome_unresolvable(
        self, outcome_id: int, *, checked_at: datetime, tx: Optional[object] = None
    ) -> None:
        return None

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
        return None

    async def list_resolved_news_outcomes(
        self, *, classified_since: datetime, tx: Optional[object] = None
    ) -> list[NewsOutcomeRecord]:
        return []

    async def list_shadow_candidate_lessons(self, *, tx: Optional[object] = None) -> list[CandidateLessonRecord]:
        return list(self.lessons)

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
        self.lesson_updates.append(
            {
                "lesson_id": lesson_id,
                "count": evaluated_trades_count,
                "status": status,
                "delta": win_rate_delta,
                "reason": rejection_reason,
            }
        )

    async def commit_tx(self, tx: Optional[object] = None) -> None:
        self.commits += 1


def _sample_ohlcv(
    n: int = 60, *, with_time: bool = True, with_vol: bool = True, zero_vol: bool = False
) -> list[dict[str, Any]]:
    base = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    rows: list[dict[str, Any]] = []
    for i in range(n):
        price = 2000.0 + i * 0.6 + ((i % 3) - 1) * 0.4
        row: dict[str, Any] = {
            "open": price - 0.5,
            "high": price + 2.5,
            "low": price - 2.0,
            "close": price + (0.8 if i % 2 == 0 else -0.3),
        }
        if with_time:
            row["time"] = base + timedelta(hours=i)
        if with_vol:
            row["tick_volume"] = 0 if zero_vol else 500 + i * 25
        rows.append(row)
    return rows


def _closed_summary(
    trade_id: int = 1,
    *,
    symbol: str = "XAUUSD",
    direction: str = "buy",
    pnl_pct: Optional[float] = 1.0,
    exit_reason: Optional[str] = "tp_hit",
    opened_at: Optional[datetime] = None,
    closed_at: Optional[datetime] = None,
    holding_hours: Optional[float] = 4.0,
    source_strategy_id: Optional[str] = "strat_a",
    detection_method: Optional[str] = "close_price",
    decision_source: Optional[str] = "primary",
    confluence_factors_json: Optional[str] = None,
) -> ClosedTradeSummary:
    now = closed_at or datetime.now(UTC)
    return ClosedTradeSummary(
        trade_id=trade_id,
        symbol=symbol,
        direction=direction,
        entry_price=2000.0,
        stop_loss=1990.0,
        take_profit=2020.0,
        pnl_pct=pnl_pct,
        exit_reason=exit_reason,
        opened_at=opened_at or (now - timedelta(hours=holding_hours or 4.0)),
        closed_at=now,
        holding_hours=holding_hours,
        source_strategy_id=source_strategy_id,
        accounting_status="ok",
        analysis_id=100 + trade_id,
        detection_method=detection_method,
        decision_source=decision_source,
        confluence_factors_json=confluence_factors_json,
    )


def _pair_with_analysis(
    trade_id: int,
    *,
    symbol: str = "XAUUSD",
    decision: str = "buy",
    pnl_pct: float = 1.0,
    exit_reason: str = "tp_hit",
    confluence_score: int = 7,
    priced_in_score: int = 3,
    holding_hours: float = 4.0,
    opened_at: Optional[datetime] = None,
    factors: Optional[list[str]] = None,
    rationale: Optional[str] = None,
) -> tuple[ClosedTradeSummary, ClosedTradeWithAnalysis]:
    opened_val = opened_at or datetime.now(UTC)
    closed_val = opened_val + timedelta(hours=holding_hours)
    tr = _closed_summary(
        trade_id,
        symbol=symbol,
        direction=decision,
        pnl_pct=pnl_pct,
        exit_reason=exit_reason,
        opened_at=opened_val,
        closed_at=closed_val,
        holding_hours=holding_hours,
    )
    wa = ClosedTradeWithAnalysis(
        trade=tr,
        decision=decision,
        decision_source="primary",
        was_debate_modified=False,
        confluence_score=confluence_score,
        confluence_factors_json=json.dumps(factors) if factors is not None else None,
        priced_in_score=priced_in_score,
        rationale=rationale,
        analysis_symbol=symbol,
    )
    return tr, wa


@pytest.mark.asyncio
async def test_chart_generator_and_workspace_renderer_full_coverage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path))

    # 1. generate_candlestick_chart variants
    class _BrokenSeries:
        def __len__(self) -> int:
            return 25

        def __iter__(self) -> Any:
            raise RuntimeError("broken series iterator")

    no_time = _sample_ohlcv(25, with_time=False, with_vol=False)
    for row in no_time:
        row["extra"] = 1
    buf_basic = generate_candlestick_chart(
        no_time,
        symbol="XAUUSD",
        timeframe="H1",
        show_volume=False,
        show_ma=(50,),  # len < max(show_ma)
        indicators={
            "ema10": [2005.0] * 25,
            "wrong_len": [1.0, 2.0],
            "ema_broken": _BrokenSeries(),
        },
    )
    assert buf_basic.getvalue()[:4] == b"\x89PNG"

    # Real volume + panel 2 rsi14 indicator (requires panel 1 volume!)
    buf_rsi = generate_candlestick_chart(
        _sample_ohlcv(25, with_time=True, with_vol=True),
        symbol="XAUUSD",
        timeframe="H1",
        show_volume=True,
        show_ma=(5,),
        indicators={"rsi14": [55.0] * 25},
    )
    assert buf_rsi.getvalue()[:4] == b"\x89PNG"

    # Zero volume branch & pre-indexed DatetimeIndex DataFrame
    zero_vol_df = _sample_ohlcv(10, with_time=True, with_vol=True, zero_vol=True)
    df_with_dt = pd.DataFrame(zero_vol_df)
    df_with_dt["Date"] = pd.to_datetime(df_with_dt.pop("time"))
    df_with_dt = df_with_dt.set_index("Date")
    buf_dt = generate_candlestick_chart(df_with_dt, symbol="EURUSD", show_ma=(2, 3))
    assert len(buf_dt.getvalue()) > 500

    with pytest.raises(ValueError, match="Missing required OHLC"):
        generate_candlestick_chart([{"open": 1, "high": 2, "low": 1}, {"open": 1, "high": 2, "low": 1}], symbol="X")

    # Async wrapper
    buf_async = await generate_candlestick_chart_async(_sample_ohlcv(10), symbol="XAUUSD", show_ma=())
    assert len(buf_async.getvalue()) > 500

    # 2. generate_smc_candlestick_chart
    with pytest.raises(ValueError):
        generate_smc_candlestick_chart([{"open": 1, "high": 2, "low": 1, "close": 1.5}], symbol="XAUUSD")

    smc_rows = _sample_ohlcv(20)
    # Also include duplicate timestamp row so get_loc can yield a slice if triggered, plus no-time/no-vol call
    buf_smc_disk, smc_path = generate_smc_candlestick_chart(
        smc_rows,
        symbol="XAUUSD",
        timeframe="H4",
        fvg_list=[
            {"top": 2008.0, "bottom": 2004.0, "type": "bullish"},
            {"high": 2012.0, "low": 2010.0, "type": "bearish"},
        ],
        order_blocks=[
            {"high": 2003.0, "low": 2001.0, "direction": "demand"},
            {"high": 2016.0, "low": 2014.0, "direction": "supply"},
        ],
        volume_profile={"poc": 2005.0, "vah": 2010.0, "val": 2000.0},
        swing_points=[
            {"type": "swing_high", "price": 2015.0, "index": 5},
            {"type": "swing_low", "price": 1998.0, "time": smc_rows[3]["time"]},
            {"type": "swing_high", "price": 2010.0, "time": "not-a-timestamp"},
            {"type": "swing_low", "price": 2000.0, "index": 999},
        ],
        save_to_disk=True,
    )
    assert smc_path is not None and Path(smc_path).exists() and len(buf_smc_disk.getvalue()) > 500

    # No time, no vol, empty volume_profile, duplicate time for slice
    dup_rows = _sample_ohlcv(12, with_time=True, with_vol=False)
    dup_rows[4]["time"] = dup_rows[3]["time"]
    buf_smc_nodisk, no_path = generate_smc_candlestick_chart(
        _sample_ohlcv(10, with_time=False, with_vol=False),
        symbol="EURUSD",
        volume_profile={},
        save_to_disk=False,
    )
    assert no_path is None and len(buf_smc_nodisk.getvalue()) > 500
    buf_dup, _ = generate_smc_candlestick_chart(
        dup_rows,
        symbol="EURUSD",
        volume_profile={"poc": None, "vah": None, "val": None},
        swing_points=[
            {"type": "low", "price": 2001.0, "time": dup_rows[3]["time"]},
            {"type": "high", "price": 2005.0, "time": "2020-01-01T00:00:00Z"},
        ],
        save_to_disk=False,
    )
    assert len(buf_dup.getvalue()) > 500

    # SMC chart with dict-of-Series sharing DatetimeIndex + extra column + missing Close check
    idx_smc = pd.date_range("2026-01-01", periods=5, freq="h", tz="UTC")
    series_dict = {
        "Open": pd.Series([100.0] * 5, index=idx_smc),
        "High": pd.Series([102.0] * 5, index=idx_smc),
        "Low": pd.Series([99.0] * 5, index=idx_smc),
        "Close": pd.Series([101.0] * 5, index=idx_smc),
        "ExtraCol": pd.Series([1.0] * 5, index=idx_smc),
    }
    buf_smc_idx, _ = generate_smc_candlestick_chart(
        [dict(r, extra=1) for r in dup_rows[:5]], symbol="EURUSD", save_to_disk=False
    )
    assert len(buf_smc_idx.getvalue()) > 500
    assert isinstance(series_dict["Open"].index, pd.DatetimeIndex)
    df_smc_pre = pd.DataFrame(series_dict)
    assert len(df_smc_pre) == 5
    # Test dict-of-Series directly for DatetimeIndex branch & missing Close branch
    series_list_or_dict: Any = series_dict
    buf_smc_series, _ = generate_smc_candlestick_chart(series_list_or_dict, symbol="EURUSD", save_to_disk=False)
    assert len(buf_smc_series.getvalue()) > 500
    series_missing_close: Any = {"Open": series_dict["Open"], "High": series_dict["High"], "Low": series_dict["Low"]}
    with pytest.raises((KeyError, ValueError)):
        generate_smc_candlestick_chart(series_missing_close, symbol="EURUSD", save_to_disk=False)

    # 3. generate_equity_curve_chart
    buf_empty_eq, eq_none = generate_equity_curve_chart([])
    assert eq_none is None and len(buf_empty_eq.getvalue()) > 500

    buf_eq_disk, eq_path = generate_equity_curve_chart(
        [
            {"time": "2026-01-01T00:00:00Z", "equity": 10000.0},
            {"time": "2026-01-02T00:00:00Z", "equity": 10250.0},
        ],
        save_to_disk=True,
    )
    assert eq_path is not None and Path(eq_path).exists() and len(buf_eq_disk.getvalue()) > 500

    buf_eq_pnl, eq_pnl_path = generate_equity_curve_chart(
        [{"pnl": 100.0}, {"pnl": -50.0}, {"pnl": 200.0}],
        save_to_disk=False,
    )
    assert eq_pnl_path is None and len(buf_eq_pnl.getvalue()) > 500

    # 4. _workspace_chart_renderer
    with pytest.raises(ValueError, match="Insufficient OHLCV"):
        generate_configured_workspace_chart(None, symbol="XAUUSD")
    with pytest.raises(ValueError, match="Missing required OHLC"):
        generate_configured_workspace_chart(
            [{"open": 1, "high": 2, "low": 1}, {"open": 1, "high": 2, "low": 1}], symbol="X"
        )

    # Zero subpanels + zero add_plots + DatetimeIndex DataFrame + no Volume + extra col + empty VP/TimesFM dicts
    df_ws_idx = pd.DataFrame(_sample_ohlcv(10))
    df_ws_idx["Date"] = pd.to_datetime(df_ws_idx.pop("time"))
    df_ws_idx = df_ws_idx.drop(columns=["tick_volume"]).set_index("Date")
    df_ws_idx["ignored_extra"] = 1.0
    zero_all_cfg: dict[str, Any] = {
        "overlays": {
            "ema": {"enabled": False},
            "sma": {"enabled": False},
            "wma": {"enabled": False},
            "bollinger": {"enabled": False},
            "keltner": {"enabled": False},
            "donchian": {"enabled": False},
            "vwap": {"enabled": False},
            "supertrend": {"enabled": False},
            "ichimoku": {"enabled": False},
            "pivot_points": {"enabled": False},
            "smc_order_blocks": False,
            "smc_fvg": False,
            "smc_bos": False,
            "volume_profile": True,
            "timesfm_cone": True,
        },
        "oscillators": {
            "volume": {"enabled": False},
            "rsi": {"enabled": False},
            "macd": {"enabled": False},
            "stochastic": {"enabled": False},
            "adx": {"enabled": False},
            "atr": {"enabled": False},
            "cvd_volatility": {"enabled": False},
        },
    }
    buf_ws_idx, _ = generate_configured_workspace_chart(
        df_ws_idx,
        symbol="EURUSD",
        workspace_config=zero_all_cfg,
        volume_profile={"poc": None, "vah": None, "val": None},
        timesfm_cone={"q10": [], "q50": [], "q90": []},
    )
    assert len(buf_ws_idx.getvalue()) > 500

    full_cfg: dict[str, Any] = {
        "preset_id": "custom_test",
        "overlays": {
            "ema": {"enabled": True, "periods": [10, 999]},
            "sma": {"enabled": True, "periods": [10, 999]},
            "wma": {"enabled": True, "periods": [10, 999]},
            "bollinger": {"enabled": True, "period": 10, "std_dev": 2.0},
            "keltner": {"enabled": True, "window": 10, "window_atr": 5, "multiplier": 1.5},
            "donchian": {"enabled": True, "window": 10},
            "vwap": {"enabled": True, "window": 10},
            "supertrend": {"enabled": True, "period": 7, "multiplier": 2.0},
            "ichimoku": {"enabled": True, "tenkan": 5, "kijun": 10, "senkou_b": 20},
            "pivot_points": {"enabled": True, "method": "classic"},
            "smc_order_blocks": True,
            "smc_fvg": True,
            "smc_bos": True,
            "volume_profile": True,
            "timesfm_cone": True,
        },
        "oscillators": {
            "volume": {"enabled": True, "ma_period": 10},
            "rsi": {"enabled": True, "period": 10, "overbought": 70.0, "oversold": 30.0},
            "macd": {"enabled": True, "fast": 5, "slow": 10, "signal": 3},
            "stochastic": {"enabled": True, "k_period": 10, "d_period": 3},
            "adx": {"enabled": True, "period": 10},
            "atr": {"enabled": True, "period": 10},
            "cvd_volatility": {"enabled": True, "mode": "yang_zhang", "window": 10},
        },
    }
    rows_60 = _sample_ohlcv(60)
    buf_ws_full, ws_path = generate_configured_workspace_chart(
        rows_60,
        symbol="XAUUSD",
        timeframe="H4",
        workspace_config=full_cfg,
        fvg_zones=[{"top": 2010.0, "bottom": 2005.0, "type": "bullish"}],
        order_blocks=[{"high": 2005.0, "low": 2002.0, "direction": "supply"}],
        structure_breaks=[{"price": 2020.0, "type": "BOS"}, {"price": 0.0, "type": "CHOCH"}],
        volume_profile={"poc": 2015.0, "vah": 2025.0, "val": 2005.0},
        timesfm_cone={"q10": [2030.0, 2028.0], "q50": [2035.0, 2036.0], "q90": [2040.0, 2042.0]},
        save_to_disk=True,
    )
    assert ws_path is not None and Path(ws_path).exists() and len(buf_ws_full.getvalue()) > 500

    # Short candles + ac1 mode + missing Volume + no Date + disabled overlays/oscillators + fibonacci pivot
    short_no_vol = _sample_ohlcv(12, with_time=False, with_vol=False)
    cfg_ac1: dict[str, Any] = {
        "overlays": {
            "ema": {"enabled": False},
            "bollinger": {"enabled": True, "period": 50},
            "keltner": {"enabled": True, "window": 50},
            "donchian": {"enabled": True, "window": 50},
            "supertrend": {"enabled": True, "period": 50},
            "ichimoku": {"enabled": True, "tenkan": 5, "kijun": 10, "senkou_b": 50},  # < senkou_b skips spans
            "pivot_points": {"enabled": True, "method": "all"},  # top-level keys classic/fibonacci lack pivot/r1/etc.
            "smc_order_blocks": False,
            "smc_fvg": False,
            "smc_bos": False,
            "volume_profile": False,
            "timesfm_cone": False,
        },
        "oscillators": {
            "volume": {"enabled": True, "ma_period": 50},  # < ma_period skips vol_ma
            "rsi": {"enabled": True, "period": 50},
            "macd": {"enabled": True, "fast": 12, "slow": 50},
            "stochastic": {"enabled": True, "k_period": 50},
            "adx": {"enabled": True, "period": 50},
            "atr": {"enabled": True, "period": 50},
            "cvd_volatility": {"enabled": True, "mode": "ac1", "window": 5},
        },
    }
    buf_ac1, _ = generate_configured_workspace_chart(
        short_no_vol,
        symbol="GBPUSD",
        workspace_config=cfg_ac1,
        fvg_zones=[{"top": 2010.0, "bottom": 2005.0, "type": "bullish"}],
        order_blocks=[{"high": 2005.0, "low": 2002.0, "direction": "demand"}],
        structure_breaks=[{"price": 2015.0, "type": "BOS"}],
        volume_profile={"poc": 2010.0},
        timesfm_cone={"q10": [], "q90": []},
        save_to_disk=False,
    )
    assert len(buf_ac1.getvalue()) > 500

    # CVD mode + no oscillators + DatetimeIndex DataFrame + empty volume_profile / empty q50 cone
    cfg_cvd: dict[str, Any] = {
        "overlays": {"ichimoku": {"enabled": True, "tenkan": 50, "kijun": 60}},
        "oscillators": {
            "volume": {"enabled": False},
            "cvd_volatility": {"enabled": True, "mode": "cvd"},
        },
    }
    buf_cvd, _ = generate_configured_workspace_chart(
        rows_60[:15],
        symbol="EURUSD",
        workspace_config=cfg_cvd,
        volume_profile={},
        timesfm_cone={"q10": [2005.0], "q90": [2010.0]},
    )
    assert len(buf_cvd.getvalue()) > 500

    # Zero subpanels + zero overlays
    buf_minimal = await generate_configured_workspace_chart_async(
        rows_60[:5],
        symbol="EURUSD",
        workspace_config={
            "overlays": {
                "smc_order_blocks": False,
                "smc_fvg": False,
                "smc_bos": False,
                "volume_profile": False,
                "timesfm_cone": False,
            },
            "oscillators": {"volume": {"enabled": False}},
        },
    )
    assert len(buf_minimal[0].getvalue()) > 500


@pytest.mark.asyncio
async def test_paper_equity_projector_and_suspension_full_coverage() -> None:
    p_store = _FakePaperTrackerStore()
    a_store = _FakeAnalyticsStore()
    notif = _FakeNotificationPort()
    container = get_container()
    container.register_instance("paper_tracker_store", p_store)
    container.register_instance("analytics_query_store", a_store)
    container.register_instance("notification_port", notif)
    try:
        # 1. Container & error paths for PaperEquityProjector
        proj = PaperEquityProjector(store=p_store, analytics_store=a_store, notification_port=notif)
        assert proj._get_store() is p_store
        assert proj._get_analytics_store() is a_store
        assert proj._get_notifier() is notif

        proj_cont = PaperEquityProjector()
        assert proj_cont._get_store() is p_store
        assert proj_cont._get_analytics_store() is a_store
        assert proj_cont._get_notifier() is notif

        get_container().reset()
        # ensure_infra_ports_registered lazy branch for each method independently
        assert proj_cont._get_store() is not None
        get_container().reset()
        assert proj_cont._get_analytics_store() is not None
        get_container().reset()
        assert proj_cont._get_notifier() is not None

        # Invalid type -> RuntimeError
        get_container().register_instance("paper_tracker_store", object())
        get_container().register_instance("analytics_query_store", object())
        get_container().register_instance("notification_port", object())
        with pytest.raises(RuntimeError):
            proj_cont._get_store()
        with pytest.raises(RuntimeError):
            proj_cont._get_analytics_store()
        with pytest.raises(RuntimeError):
            proj_cont._get_notifier()

        get_container().reset()
        get_container().register_instance("paper_tracker_store", p_store)
        get_container().register_instance("analytics_query_store", a_store)
        get_container().register_instance("notification_port", notif)

        # 2. statistics + winrate alerts
        p_store.stats_pairs = [_pair_with_analysis(i, pnl_pct=1.0, exit_reason="tp_hit") for i in range(5)]
        st_small = await proj.get_statistics(object(), strategy_ids=["strat_a"])
        assert st_small["total_trades"] == 5
        await proj.check_and_alert_winrate(object(), {}, min_trades=10)  # < min_trades skipped

        # Winrate < threshold with worst_symbol
        p_store.stats_pairs = [
            *[_pair_with_analysis(i, symbol="XAUUSD", pnl_pct=-1.0, exit_reason="sl_hit") for i in range(8)],
            *[_pair_with_analysis(10 + i, symbol="EURUSD", pnl_pct=1.0, exit_reason="tp_hit") for i in range(3)],
        ]
        await proj.check_and_alert_winrate(object(), {}, min_trades=10)
        assert len(notif.criticals) == 1

        # Winrate < threshold without losing worst_symbol (all >=0 pnl, sl_hit due to 0? or notification failure)
        bad_notif = _FakeNotificationPort(fail=True)
        proj_fail_n = PaperEquityProjector(store=p_store, analytics_store=a_store, notification_port=bad_notif)
        p_store.stats_pairs = [_pair_with_analysis(i, pnl_pct=0.0, exit_reason="sl_hit") for i in range(10)]
        await proj_fail_n.check_and_alert_winrate(object(), {}, min_trades=10)

        # Winrate >= threshold (no alert)
        p_store.stats_pairs = [_pair_with_analysis(i, pnl_pct=2.0, exit_reason="tp_hit") for i in range(10)]
        await proj.check_and_alert_winrate(object(), {"trading": {"risk": {"min_rr_ratio": 1.5}}}, min_trades=10)

        # 3. should_regenerate_performance_notes triggers
        assert (await proj.should_regenerate_performance_notes(object()))[0] is False  # < 15

        p_store.stats_pairs = [_pair_with_analysis(i, pnl_pct=1.0, exit_reason="tp_hit") for i in range(20)]
        p_store.high_autopsies = 3
        assert (await proj.should_regenerate_performance_notes(object()))[1].startswith("high_severity")

        p_store.high_autopsies = 0
        a_store.configs.clear()
        assert await proj.should_regenerate_performance_notes(object()) == (True, "first_generation")

        a_store.configs["performance_notes_last_gen"] = "{corrupt"
        assert await proj.should_regenerate_performance_notes(object()) == (True, "corrupted_state")

        now = datetime.now(UTC)
        # Critical win rate < 35% & >= 6h & >= 20 trades (with bad timestamp ValueError fallback!)
        p_store.stats_pairs = [_pair_with_analysis(i, pnl_pct=-1.0, exit_reason="sl_hit") for i in range(20)]
        a_store.configs["performance_notes_last_gen"] = json.dumps({"total_trades": 20, "timestamp": "not-iso"})
        assert (await proj.should_regenerate_performance_notes(object()))[1].startswith("critical_win_rate")

        # Poor win rate 35..39% (8/21 = 38.1%) & naive old timestamp (>= 12h)
        p_store.stats_pairs = [
            *[_pair_with_analysis(i, pnl_pct=1.0, exit_reason="tp_hit") for i in range(8)],
            *[_pair_with_analysis(10 + i, pnl_pct=-1.0, exit_reason="sl_hit") for i in range(13)],
        ]
        a_store.configs["performance_notes_last_gen"] = json.dumps(
            {"total_trades": 21, "timestamp": (now.replace(tzinfo=None) - timedelta(hours=13)).isoformat()}
        )
        assert (await proj.should_regenerate_performance_notes(object()))[1].startswith("poor_win_rate")

        # >= 5 new trades
        p_store.stats_pairs = [_pair_with_analysis(i, pnl_pct=1.0, exit_reason="tp_hit") for i in range(20)]
        a_store.configs["performance_notes_last_gen"] = json.dumps({"total_trades": 10, "timestamp": now.isoformat()})
        assert await proj.should_regenerate_performance_notes(object()) == (True, "5_new_trades_since_last_gen")

        # 4 consecutive losses
        a_store.configs["performance_notes_last_gen"] = json.dumps({"total_trades": 20, "timestamp": now.isoformat()})
        p_store.recent_exit_reasons = ["sl_hit", "sl_hit", "sl_hit", "sl_hit"]
        assert await proj.should_regenerate_performance_notes(object()) == (True, "4_consecutive_losses_detected")

        # weekly scheduled vs no trigger
        p_store.recent_exit_reasons = ["tp_hit"] * 4
        a_store.configs["performance_notes_last_gen"] = json.dumps(
            {"total_trades": 20, "timestamp": (now - timedelta(days=8)).isoformat()}
        )
        assert await proj.should_regenerate_performance_notes(object()) == (True, "weekly_scheduled")

        a_store.configs["performance_notes_last_gen"] = json.dumps({"total_trades": 20, "timestamp": now.isoformat()})
        assert await proj.should_regenerate_performance_notes(object()) == (False, "no_trigger")

        # simulate_equity_curve
        p_store.ok_closed_trades = [_closed_summary(1, pnl_pct=2.0)]
        eq_sim = await proj.simulate_equity_curve(object(), starting_equity=5000.0)
        assert len(eq_sim["equity_history"]) == 2

        # Hosted equity_projector paths (_host is not None)
        host_pt = PaperTracker(settings={}, store=p_store, analytics_store=a_store, notification_port=notif)
        assert host_pt.equity_projector._get_store() is p_store
        assert host_pt.equity_projector._get_analytics_store() is a_store
        assert host_pt.equity_projector._get_notifier() is notif
        await host_pt.equity_projector.check_and_alert_winrate(object(), {}, min_trades=99)

        # 4. paper_suspension full branch coverage
        assert _normalize_symbol(" eur/usd ") == "EURUSD"
        assert _normalize_strategy_id(None) is None
        assert _normalize_strategy_id("   ") is None
        assert _normalize_strategy_id(" Scalp ") == "scalp"

        assert await get_suspended_symbols(object(), store=a_store) == []
        a_store.configs["suspended_symbols"] = json.dumps({"not": "list"})
        assert await get_suspended_symbols(object()) == ["*"]
        a_store.configs["suspended_symbols"] = "{broken"
        assert await get_suspended_symbols(object(), store=a_store) == ["*"]

        future_iso = (now + timedelta(hours=12)).isoformat()
        past_iso = (now - timedelta(hours=12)).isoformat()
        a_store.configs["suspended_symbols"] = json.dumps(
            [
                "not-a-dict",
                {"symbol": "EURUSD"},  # missing until -> active
                {"symbol": "GBPUSD", "until": "bad-dt"},  # malformed -> fail-closed active
                {"symbol": "USDJPY", "until": past_iso},  # expired
                {"symbol": "XAUUSD", "until": future_iso},  # active
            ]
        )
        active = await get_suspended_symbols(object(), store=a_store)
        assert set(active) == {"EURUSD", "GBPUSD", "XAUUSD"}

        # check_and_suspend_poor_performers skipped under warn_and_scale without auto_execute
        assert (
            await check_and_suspend_poor_performers(
                object(),
                {"trading": {"auto_execute": False, "paper_trading": {"streak_loss_policy": "warn_and_scale"}}},
                store=a_store,
            )
            == []
        )

        # Auto-execute with invalid max_losses, malformed existing config, strategy cooldown, notif error
        a_store.configs["suspended_symbols"] = "{broken"
        a_store.closed_trades = [
            _closed_summary(i, symbol="XAUUSD", exit_reason="sl_hit", source_strategy_id="scalp") for i in range(4)
        ]
        assert await check_and_suspend_poor_performers(
            object(),
            {
                "trading": {
                    "auto_execute": True,
                    "asset_universe": ["XAUUSD"],
                    "risk": {"max_consecutive_losses_per_symbol": "bad"},
                }
            },
            store=a_store,
            notification_port=notif,
        ) == ["XAUUSD"]

        # Pre-existing entries with bad until & valid cooldown breaking loop & win breaking loop + non-list loaded JSON
        a_store.configs["suspended_symbols"] = json.dumps({"not": "list"})
        a_store.closed_trades = [_closed_summary(1, symbol="XAUUSD", exit_reason="tp_hit")]
        assert (
            await check_and_suspend_poor_performers(
                object(),
                {"trading": {"auto_execute": True, "asset_universe": ["XAUUSD"]}},
                store=a_store,
            )
            == []
        )

        a_store.configs.pop("suspended_symbols", None)
        a_store.closed_trades = [_closed_summary(1, symbol="XAUUSD", exit_reason="tp_hit")]
        assert (
            await check_and_suspend_poor_performers(
                object(),
                {"trading": {"auto_execute": True, "asset_universe": ["XAUUSD"]}},
                store=a_store,
            )
            == []
        )

        a_store.configs["suspended_symbols"] = json.dumps(
            [
                {"symbol": "XAUUSD", "until": past_iso, "strategy_id": None},
                {"symbol": "EURUSD", "until": "bad-iso", "strategy_id": "s1"},
            ]
        )
        # closed_trades older than past_iso skipped on sid_until <= now check
        a_store.closed_trades = [
            _closed_summary(
                1, symbol="XAUUSD", exit_reason="sl_hit", source_strategy_id=None, closed_at=now - timedelta(hours=13)
            ),
        ]
        assert (
            await check_and_suspend_poor_performers(
                object(),
                {"trading": {"auto_execute": True, "asset_universe": ["XAUUSD", "EURUSD"]}},
                store=a_store,
                notification_port=bad_notif,
            )
            == []
        )

        # Trigger twice on EURUSD global (none prev until bad + dup symbol not added twice) + fail notif
        a_store.configs["suspended_symbols"] = json.dumps([{"symbol": "EURUSD", "until": "bad"}])
        a_store.closed_trades = [
            *[_closed_summary(i, symbol="EURUSD", exit_reason="sl_hit", source_strategy_id=None) for i in range(3)],
            *[
                _closed_summary(10 + i, symbol="EURUSD", exit_reason="sl_hit", source_strategy_id="s2")
                for i in range(3)
            ],
        ]
        res_susp = await check_and_suspend_poor_performers(
            object(),
            {"trading": {"auto_execute": True, "asset_universe": ["EURUSD"]}},
            store=a_store,
            notification_port=bad_notif,
        )
        assert res_susp == ["EURUSD"]

        # suspend_symbol / unsuspend_symbol / unsuspend_all / get_streak_status / check_recent_streak
        del a_store.configs["suspended_symbols"]
        assert await unsuspend_symbol(object(), "EURUSD", store=a_store) is False
        assert await unsuspend_all(object(), store=a_store) == []

        await suspend_symbol(object(), "USDCHF", strategy_id=None, store=a_store)
        a_store.configs["suspended_symbols"] = json.dumps({"not": "a_list"})
        await suspend_symbol(object(), "EURUSD", strategy_id=None, store=a_store)
        await suspend_symbol(object(), "EURUSD", strategy_id=None, reason="refresh_global", store=a_store)
        await suspend_symbol(object(), "EURUSD", strategy_id="s1", store=a_store)
        await suspend_symbol(object(), "EURUSD", strategy_id="s1", reason="refresh", store=a_store)  # update existing
        await suspend_symbol(object(), "GBPUSD", store=a_store)

        a_store.configs["suspended_symbols"] = "{broken"
        await suspend_symbol(object(), "EURUSD", store=a_store)
        a_store.configs["suspended_symbols"] = "{broken"
        assert await unsuspend_symbol(object(), "EURUSD", store=a_store) is False
        assert await unsuspend_all(object(), store=a_store) == []

        await suspend_symbol(object(), "EURUSD", store=a_store)
        assert await unsuspend_symbol(object(), "MISSING", store=a_store) is False
        assert await unsuspend_symbol(object(), "EURUSD", store=a_store) is True
        await suspend_symbol(object(), "XAUUSD", store=a_store)
        assert await unsuspend_all(object(), store=a_store) == ["XAUUSD"]

        a_store.closed_trades = []
        assert (await get_streak_status(object(), "XAU/USD", store=a_store))["consecutive_losses"] == 0
        a_store.closed_trades = [_closed_summary(1, exit_reason="sl_hit"), _closed_summary(2, exit_reason="tp_hit")]
        stk = await get_streak_status(object(), "XAU/USD", store=a_store)
        assert stk["consecutive_losses"] == 1

        a_store.closed_trades = [_closed_summary(1, exit_reason="sl_hit")]
        assert (await check_recent_streak(object(), lookback=5, store=a_store))["streak_data"] == "insufficient"

        a_store.closed_trades = [_closed_summary(i, exit_reason="sl_hit") for i in range(5)]
        assert (await check_recent_streak(object(), lookback=5, store=a_store, notification_port=bad_notif))[
            "alert_triggered"
        ] is True
        a_store.closed_trades = [_closed_summary(i, exit_reason="tp_hit") for i in range(5)]
        assert (await check_recent_streak(object(), lookback=5, store=a_store))["alert_triggered"] is False
    finally:
        container.reset()


@pytest.mark.asyncio
async def test_paper_position_book_fill_evaluator_and_tracker_full_coverage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p_store = _FakePaperTrackerStore()
    a_store = _FakeAnalyticsStore()
    notif = _FakeNotificationPort()
    container = get_container()
    container.register_instance("paper_tracker_store", p_store)
    container.register_instance("analytics_query_store", a_store)
    container.register_instance("notification_port", notif)
    PaperPositionBook.clear_all_sl_watermarks()
    try:
        # 1. savepoint_ctx & get_paper_initial_balance & PaperPositionBook._settings/_get_store
        assert get_paper_initial_balance({"paper_trading": {"initial_balance": None}}) == 10000.0
        assert savepoint_ctx(object()).__class__.__name__ == "nullcontext"

        class _BadNestedSession:
            def begin_nested(self) -> object:
                return object()

        class _GoodNestedCtx:
            async def __aenter__(self) -> object:
                return self

            async def __aexit__(self, *args: object) -> None:
                return None

        class _GoodNestedSession:
            def begin_nested(self) -> _GoodNestedCtx:
                return _GoodNestedCtx()

        assert savepoint_ctx(_BadNestedSession()).__class__.__name__ == "nullcontext"
        async with savepoint_ctx(_GoodNestedSession()):
            pass

        book = PaperPositionBook(settings={"paper_trading": {"initial_balance": 20000.0}}, store=p_store)
        assert book._settings()["paper_trading"]["initial_balance"] == 20000.0
        assert book._get_store() is p_store

        book_cont = PaperPositionBook()
        assert book_cont._get_store() is p_store
        get_container().reset()
        assert book_cont._get_store() is not None
        get_container().register_instance("paper_tracker_store", object())
        with pytest.raises(RuntimeError):
            book_cont._get_store()
        get_container().reset()
        get_container().register_instance("paper_tracker_store", p_store)
        get_container().register_instance("analytics_query_store", a_store)
        get_container().register_instance("notification_port", notif)

        # update_paper_trade_sl invalid / missing / valid + apply_trailing_sl_update
        await book.update_paper_trade_sl(object(), 10, 0.0)
        await book.update_paper_trade_sl(object(), 10, 1995.0)  # no open trade
        tr_open = _MutableTrade(id=1, analysis_id=10, initial_stop_loss=None, initial_risk_pct=None)
        p_store.trade_by_analysis[10] = tr_open
        await book.update_paper_trade_sl(object(), 10, 1995.0)
        assert tr_open.stop_loss == 1995.0

        # Also test apply_trailing_sl_update with id=None, analysis_id=None
        tr_noid = _MutableTrade(id=None, analysis_id=None)
        await book.apply_trailing_sl_update(object(), tr_noid, 1992.0, datetime.now(UTC))

        # resolve_initial_stop_loss
        assert await book.resolve_initial_stop_loss(object(), _MutableTrade(initial_stop_loss=1980.0)) == 1980.0
        assert (
            await book.resolve_initial_stop_loss(object(), _MutableTrade(analysis_id=None, initial_stop_loss=None))
            is None
        )
        p_store.analysis_sl = None
        assert (
            await book.resolve_initial_stop_loss(object(), _MutableTrade(analysis_id=10, initial_stop_loss=None))
            is None
        )
        p_store.analysis_sl = 1985.0
        tr_res = _MutableTrade(analysis_id=10, initial_stop_loss=None, initial_risk_pct=None, risk_pct=1.2)
        assert await book.resolve_initial_stop_loss(object(), tr_res) == 1985.0 and tr_res.initial_risk_pct == 1.2
        tr_res2 = _MutableTrade(analysis_id=10, initial_stop_loss=None, initial_risk_pct=0.5, risk_pct=1.2)
        assert await book.resolve_initial_stop_loss(object(), tr_res2) == 1985.0 and tr_res2.initial_risk_pct == 0.5

        # close_linked_position
        await book.close_linked_position(object(), _MutableTrade(analysis_id=None))
        await book.close_linked_position(object(), _MutableTrade(analysis_id=10, pnl_pct=None))
        await book.close_linked_position(object(), _MutableTrade(analysis_id=10, pnl_pct=2.0))

        # open_paper_trade variants
        @dataclass
        class _Analysis:
            id: int = 7
            symbol: str = "XAUUSD"
            decision: str = "buy"
            stop_loss: Optional[float] = 1990.0
            take_profit: Optional[float] = 2020.0
            entry_zone: Optional[str] = None
            _trailing_override_json: Optional[str] = None
            _trade_meta: Optional[dict[str, Any]] = None
            source_strategy_id: Optional[str] = "strat_x"

        await book.open_paper_trade(object(), _Analysis(stop_loss=None))
        p_store.latest_price = None
        await book.open_paper_trade(object(), _Analysis(entry_zone="{bad"))
        p_store.latest_price = 2000.0
        await book.open_paper_trade(
            object(),
            _Analysis(decision="buy", _trade_meta={"trailing_override": {"mode": AI_R_RATCHET_MODE}}),
            entry_price=2001.0,
            spread_fn=lambda s: 0.2,
        )
        await book.open_paper_trade(
            object(),
            _Analysis(
                decision="sell",
                stop_loss=2010.0,
                take_profit=1980.0,
                entry_zone=json.dumps({"type": "limit", "price": 2005.0}),
            ),
            requested_lot=0.2,
        )
        await book.open_paper_trade(
            object(),
            _Analysis(decision="buy", entry_zone=json.dumps({"type": "trigger", "price": 2002.0})),
        )
        await book.open_paper_trade(
            object(),
            _Analysis(
                decision="buy", stop_loss=2010.0, entry_zone=json.dumps({"type": "other", "price": 2000.0})
            ),  # invalid_initial_stop
        )
        assert p_store.created_trades[-1]["accounting_status"] == "invalid_initial_stop"
        await book.open_paper_trade(
            object(),
            _Analysis(
                decision="sell", stop_loss=2010.0, take_profit=1980.0, _trade_meta={"trailing_override_json": "{}"}
            ),
        )
        await book.open_paper_trade(
            object(),
            _Analysis(decision="buy", _trade_meta={"other": 1}),
            trailing_override_json=json.dumps({"mode": AI_R_RATCHET_MODE}),
        )

        # Hosted position_book + fill_evaluator delegating to PaperTracker._get_realistic_spread
        host_pb_pt = PaperTracker(settings={}, store=p_store, analytics_store=a_store, notification_port=notif)
        assert host_pb_pt.position_book._settings() == {}
        assert host_pb_pt.position_book._get_store() is p_store
        await host_pb_pt.position_book.open_paper_trade(
            object(), _Analysis(decision="sell", stop_loss=2010.0, take_profit=1980.0)
        )

        # get_bars_since_open watermarks & timeframes
        now = datetime.now(UTC)
        tr_wm_trade = _MutableTrade(id=55, analysis_id=56, opened_at=now - timedelta(hours=5), sl_updated_at=None)
        await book.apply_trailing_sl_update(object(), tr_wm_trade, 1996.0, now - timedelta(minutes=10))
        tr_wm_trade.sl_updated_at = None
        await book.get_bars_since_open(object(), tr_wm_trade, "M15")

        # Stale cache watermarks (cand_utc < opened_utc -> falls back)
        tr_wm_stale = _MutableTrade(
            id=55, analysis_id=56, opened_at=now + timedelta(hours=1), trailing_override_json="{}"
        )
        await book.get_bars_since_open(object(), tr_wm_stale, "H4")

        tr_wm_aid = _MutableTrade(id=None, analysis_id=56, opened_at=now - timedelta(hours=5))
        await book.get_bars_since_open(object(), tr_wm_aid, "H1")

        tr_wm_json = _MutableTrade(
            id=999,
            analysis_id=888,
            opened_at=now - timedelta(hours=5),
            trailing_override_json=json.dumps({"sl_updated_at": (now - timedelta(minutes=5)).isoformat()}),
        )
        await book.get_bars_since_open(object(), tr_wm_json, "D1")
        tr_wm_stale_json = _MutableTrade(
            id=999,
            analysis_id=888,
            opened_at=now,
            trailing_override_json=json.dumps({"sl_updated_at": (now - timedelta(hours=1)).isoformat()}),
        )
        await book.get_bars_since_open(object(), tr_wm_stale_json, "H4")
        tr_wm_bad_json = _MutableTrade(
            id=999,
            analysis_id=888,
            opened_at=now - timedelta(hours=5),
            trailing_override_json=json.dumps({"sl_updated_at": "bad-ts"}),
        )
        await book.get_bars_since_open(object(), tr_wm_bad_json, "H4")

        # opened_at None -> _utc(None) line 295
        tr_no_open = _MutableTrade(id=999, analysis_id=888, opened_at=None, sl_updated_at=None)
        await book.get_bars_since_open(object(), tr_no_open, "H4")

        # sync_pending_fill / record_factor_outcomes / record_decay_outcome
        await book.sync_pending_fill(object(), _MutableTrade(analysis_id=None), now, 2000.0)
        await book.sync_pending_fill(object(), tr_open, now, 2000.0)
        p_store.raise_sync_fill = True
        await book.sync_pending_fill(object(), tr_open, now, 2000.0)
        p_store.raise_sync_fill = False

        await book.record_factor_outcomes(object(), _MutableTrade(analysis_id=None))
        await book.record_factor_outcomes(object(), tr_open)
        p_store.raise_factor = True
        await book.record_factor_outcomes(object(), tr_open)
        p_store.raise_factor = False

        await book.record_decay_outcome(object(), _MutableTrade(analysis_id=None))
        await book.record_decay_outcome(object(), _MutableTrade(analysis_id=10, pnl_pct=None))
        await book.record_decay_outcome(object(), _MutableTrade(analysis_id=10, pnl_pct=1.0))
        p_store.analysis_strategy_id = None
        await book.record_decay_outcome(object(), _MutableTrade(analysis_id=10, pnl_pct=1.0, source_strategy_id=None))
        p_store.analysis_strategy_id = "strat_a"
        p_store.raise_strategy_id = True
        await book.record_decay_outcome(object(), _MutableTrade(analysis_id=10, pnl_pct=1.0))
        p_store.raise_strategy_id = False

        # record_post_close_outcomes savepoints & exception resilience (including savepoint failure & analysis_id None)
        class _RaisingNestedCtx:
            async def __aenter__(self) -> object:
                raise RuntimeError("savepoint fail")

            async def __aexit__(self, *args: object) -> None:
                return None

        class _RaisingNestedSession:
            def begin_nested(self) -> _RaisingNestedCtx:
                return _RaisingNestedCtx()

        await book.record_post_close_outcomes(
            _RaisingNestedSession(),
            _MutableTrade(analysis_id=10, pnl_pct=1.0, holding_hours=2.0, exit_reason="tp_hit"),
            use_savepoints_for_all=True,
        )
        await book.record_post_close_outcomes(
            _GoodNestedSession(),
            _MutableTrade(analysis_id=10, pnl_pct=1.0, holding_hours=2.0, exit_reason="tp_hit"),
            use_savepoints_for_all=True,
        )
        await book.record_post_close_outcomes(
            _GoodNestedSession(),
            _MutableTrade(analysis_id=None, pnl_pct=1.0, holding_hours=2.0, exit_reason="tp_hit"),
            use_savepoints_for_all=False,
        )

        # Hosted record_post_close_outcomes where _record_decay_outcome raises directly
        class _RaisingDecayHost:
            settings: dict[str, Any] = {}

            def _get_store(self) -> Any:
                return p_store

            def _get_realistic_spread(self, symbol: str) -> float:
                return 0.0

            async def _record_factor_outcomes(self, session: object, trade: Any) -> None:
                raise RuntimeError("factor host fail")

            async def _record_decay_outcome(self, session: object, trade: Any) -> None:
                raise RuntimeError("decay host fail")

        await PaperPositionBook(host=_RaisingDecayHost()).record_post_close_outcomes(
            object(),
            _MutableTrade(analysis_id=10, pnl_pct=1.0, holding_hours=2.0, exit_reason="tp_hit"),
            use_savepoints_for_all=False,
        )
        PaperPositionBook.clear_sl_watermark(_MutableTrade(id=55, analysis_id=56))
        PaperPositionBook.clear_sl_watermark(_MutableTrade(id=None, analysis_id=None))

        # 2. PaperFillEvaluator & swap cost
        assert (
            await apply_swap_cost_to_pnl_pct(
                settings={"trading": {"edge_strategy": {"swap_modeling_enabled": False}}},
                trade=tr_open,
                pnl_pct=1.0,
                holding_hours=30.0,
                start_time=now,
                mt5_client=None,
            )
            == 1.0
        )
        assert (
            await apply_swap_cost_to_pnl_pct(
                settings={},
                trade=_MutableTrade(symbol="UNKNOWN_INSTRUMENT"),
                pnl_pct=1.0,
                holding_hours=30.0,
                start_time=now,
                mt5_client=None,
            )
            == 1.0
        )
        adj = await apply_swap_cost_to_pnl_pct(
            settings={}, trade=tr_open, pnl_pct=1.0, holding_hours=30.0, start_time=now, mt5_client=None
        )
        assert adj is not None

        fe = PaperFillEvaluator(
            settings={"paper_trading": {"tp_detection_method": "high_low", "realistic_sl_tp_conflict": "tp_wins"}},
            store=p_store,
            position_book=book,
        )
        assert fe._settings()["paper_trading"]["realistic_sl_tp_conflict"] == "tp_wins"
        assert fe._get_store() is p_store
        assert fe._spread("XAUUSD") > 0
        assert await fe._resolve_init_sl(object(), _MutableTrade(initial_stop_loss=1990.0)) == 1990.0
        assert await fe._bars_since_open(object(), tr_open, "H4") == []

        fe_bare = PaperFillEvaluator()
        assert fe_bare._get_store() is p_store
        get_container().reset()
        assert fe_bare._get_store() is not None
        get_container().register_instance("paper_tracker_store", object())
        with pytest.raises(RuntimeError):
            fe_bare._get_store()
        get_container().reset()
        get_container().register_instance("paper_tracker_store", p_store)
        get_container().register_instance("analytics_query_store", a_store)
        get_container().register_instance("notification_port", notif)
        assert await fe_bare._resolve_init_sl(object(), _MutableTrade(initial_stop_loss=1990.0)) == 1990.0
        assert await fe_bare._bars_since_open(object(), tr_open, "H4") == []

        assert fe.get_realistic_spread("AAPL.US") == pytest.approx(0.04)  # 0.02 x spread_realistic_multiplier 2.0
        assert fe.get_realistic_spread("UNKNOWN") > 0

        # is_news_environment
        assert await fe.is_news_environment(object(), tr_open, None) is False
        assert await fe.is_news_environment(object(), _MutableTrade(symbol="EURGBP"), now) is False
        p_store.raise_news = True
        assert await fe.is_news_environment(object(), tr_open, now) is False
        p_store.raise_news = False

        # check_sl_tp: invalid settings dict -> except, sell breakeven, sell sl_hit, buy trailing_sl, Sunday weekend_open + news, tp_hit
        fe_bad_cfg = PaperFillEvaluator(settings={"paper_trading": "bad"}, store=p_store, position_book=book)
        sun_dt = datetime(2026, 1, 4, 21, 0, tzinfo=UTC)  # Sunday 21:00 UTC -> weekend_open
        p_store.has_news = True
        res_bad_cfg = await fe_bad_cfg.check_sl_tp(
            object(),
            _MutableTrade(
                direction="sell",
                entry_price=2000.0,
                stop_loss=2010.0,
                take_profit=1980.0,
                initial_stop_loss=None,
                analysis_id=None,
                initial_risk_pct=-1.0,
                risk_pct=-1.0,
                opened_at=sun_dt + timedelta(hours=2),
            ),
            [
                BarSnapshot("XAUUSD", sun_dt, 2000.0, 2001.0, 1999.0, 2000.0),  # miss -> continue
                BarSnapshot(
                    "XAUUSD", sun_dt, 2000.0, 2012.0, 1979.0, 1979.0
                ),  # both hit -> sl_wins, invalid_initial_stop, closed_at < opened_at clamped
            ],
        )
        assert res_bad_cfg is not None and res_bad_cfg["accounting_status"] == "invalid_initial_stop"

        # Sell trailing_sl / breakeven + sell tp_hit + naive bar timestamp + news false off-peak
        p_store.has_news = False
        res_sell_be = await fe.check_sl_tp(
            object(),
            _MutableTrade(
                direction="sell",
                entry_price=2000.0,
                stop_loss=1998.0,
                take_profit=1980.0,
                initial_stop_loss=2010.0,
                opened_at=datetime(2026, 1, 5, 1, 0, tzinfo=UTC),
            ),
            [BarSnapshot("XAUUSD", datetime(2026, 1, 5, 1, 0), 1995.0, 1999.0, 1994.0, 1995.0)],  # naive ts!
        )
        assert res_sell_be is not None and res_sell_be["exit_reason"] == "trailing_sl"

        res_buy_be = await fe.check_sl_tp(
            object(),
            _MutableTrade(
                direction="buy", entry_price=2000.0, stop_loss=2000.0, take_profit=2020.0, initial_stop_loss=1990.0
            ),
            [BarSnapshot("XAUUSD", datetime(2026, 1, 5, 10, 0, tzinfo=UTC), 2001.0, 2002.0, 1999.0, 2001.0)],
        )
        assert res_buy_be is not None and res_buy_be["exit_reason"] == "breakeven"

        res_sell_tp = await fe.check_sl_tp(
            object(),
            _MutableTrade(
                direction="sell",
                entry_price=2000.0,
                stop_loss=2010.0,
                take_profit=1990.0,
                initial_stop_loss=2010.0,
                opened_at=None,
            ),  # opened_at None!
            [BarSnapshot("XAUUSD", datetime(2026, 1, 5, 12, 0, tzinfo=UTC), 1995.0, 1996.0, 1988.0, 1992.0)],
        )
        assert (
            res_sell_tp is not None and res_sell_tp["exit_reason"] == "tp_hit" and res_sell_tp["holding_hours"] == 0.0
        )

        # entry_price None (runtime loose trade) -> invalid_exit_price (325-326)
        tr_no_ep = _MutableTrade(direction="buy", stop_loss=1990.0, take_profit=2020.0)
        setattr(tr_no_ep, "entry_price", None)
        res_no_ep = await fe.check_sl_tp(
            object(),
            tr_no_ep,
            [BarSnapshot("XAUUSD", now, 1992.0, 1993.0, 1985.0, 1990.0)],
        )
        assert res_no_ep is not None and res_no_ep["accounting_status"] == "invalid_exit_price"

        # apply_custom_mode_paper_bar_exit: empty, unknown, R_TRAILING_MODES (friday close & max_hold & SL stop), metals_h4_ema20_trail (insufficient, buy/sell trail, SL stop, trail_fn None), equity_sma5_d1
        assert await fe.apply_custom_mode_paper_bar_exit(object(), tr_open, {}, now) == (None, False)
        assert await fe.apply_custom_mode_paper_bar_exit(object(), tr_open, {"mode": "unknown"}, now) == (None, False)

        fri = datetime(2026, 1, 9, 21, 0, tzinfo=UTC)  # Friday 21:00 UTC >= 20:30
        p_store.bars_by_tf["M15"] = [
            BarSnapshot(
                "XAUUSD", fri - timedelta(minutes=30), 2000.0, 2009.0, 1995.0, 2006.0
            ),  # ratchet (+0.9R > 0.65R)
            BarSnapshot("XAUUSD", fri, 2006.0, 2008.0, 2004.0, 2007.0),  # Friday close!
        ]
        res_fri, mod_fri = await fe.apply_custom_mode_paper_bar_exit(
            object(),
            _MutableTrade(
                direction="buy",
                entry_price=2000.0,
                stop_loss=1990.0,
                take_profit=2030.0,
                initial_stop_loss=1990.0,
                opened_at=fri - timedelta(hours=2),
            ),
            {"mode": "metals_m15_be65"},
            fri,
        )
        assert res_fri is not None and res_fri["exit_reason"] == "metals_m15_be65_friday_close" and mod_fri is True

        # metals_m15_be65 sell max_hold + ai_r_ratchet SL hit abort
        mon = datetime(2026, 1, 5, 10, 0, tzinfo=UTC)
        p_store.bars_by_tf["M15"] = [BarSnapshot("XAUUSD", mon + timedelta(hours=15), 1998.0, 1999.0, 1990.0, 1991.0)]
        res_mh, _ = await fe.apply_custom_mode_paper_bar_exit(
            object(),
            _MutableTrade(
                direction="sell",
                entry_price=2000.0,
                stop_loss=2010.0,
                take_profit=1970.0,
                initial_stop_loss=2010.0,
                opened_at=mon,
            ),
            {"mode": "metals_m15_be65"},
            mon + timedelta(hours=15),
        )
        assert res_mh is not None and res_mh["exit_reason"] == "metals_m15_be65_max_hold"

        p_store.bars_by_tf["M15"] = [BarSnapshot("XAUUSD", mon, 1995.0, 1996.0, 1985.0, 1990.0)]
        assert await fe.apply_custom_mode_paper_bar_exit(
            object(), _MutableTrade(direction="buy"), {"mode": AI_R_RATCHET_MODE}, mon
        ) == (None, False)
        p_store.bars_by_tf["M15"] = [BarSnapshot("XAUUSD", mon, 2002.0, 2003.0, 2001.0, 2002.0)]
        assert await fe.apply_custom_mode_paper_bar_exit(
            object(), _MutableTrade(direction="buy", stop_loss=1990.0), {"mode": AI_R_RATCHET_MODE}, mon
        ) == (None, False)

        # No SL/TP hit -> return None (373) + R_TRAILING_MODES branches (392, 411, 447->451, 449->447, 457->470, 477->451)
        assert (
            await fe.check_sl_tp(
                object(),
                _MutableTrade(direction="buy", entry_price=2000.0, stop_loss=1990.0, take_profit=2030.0),
                [BarSnapshot("XAUUSD", mon, 2000.0, 2005.0, 1995.0, 2002.0)],
            )
            is None
        )

        p_store.bars_by_tf.clear()
        p_store.bars_by_tf["M15"] = []
        p_store.bars_by_tf["H1"] = []
        p_store.bars_by_tf["H4"] = []
        assert await fe.apply_custom_mode_paper_bar_exit(
            object(),
            _MutableTrade(direction="buy", initial_risk_pct=-1.0, risk_pct=None),
            {"mode": "metals_m15_be65"},
            mon,
        ) == (None, False)

        # M15 bar where sl_distance=None and non-friday non-max_hold bar + bar before opened_at on Friday
        p_store.bars_by_tf["M15"] = [BarSnapshot("XAUUSD", mon + timedelta(hours=1), 2000.0, 2002.0, 1998.0, 2001.0)]
        assert await fe.apply_custom_mode_paper_bar_exit(
            object(),
            _MutableTrade(
                direction="buy",
                entry_price=2000.0,
                stop_loss=1990.0,
                initial_stop_loss=None,
                analysis_id=None,
                opened_at=mon,
            ),
            {"mode": "metals_m15_be65", "max_hold_hours": 24.0},
            mon + timedelta(hours=2),
        ) == (None, False)

        p_store.bars_by_tf["M15"] = [BarSnapshot("XAUUSD", fri, 2006.0, 2008.0, 2004.0, 2007.0)]
        res_before_open, _ = await fe.apply_custom_mode_paper_bar_exit(
            object(),
            _MutableTrade(
                direction="buy",
                entry_price=2000.0,
                stop_loss=1990.0,
                initial_stop_loss=1990.0,
                opened_at=fri + timedelta(hours=1),
            ),
            {"mode": "metals_m15_be65"},
            fri + timedelta(hours=2),
        )
        assert res_before_open is not None

        # metals_h4_ema20_trail: remaining no-update branches (527->502, 530->502, 534->502)
        p_store.recent_bars["H4"] = []
        assert await fe.apply_custom_mode_paper_bar_exit(object(), tr_open, {"mode": "metals_h4_ema20_trail"}, now) == (
            None,
            False,
        )

        h4_start = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
        h4_bars = [
            BarSnapshot("XAUUSD", h4_start + timedelta(hours=4 * i), 2000.0 + i, 2005.0 + i, 1998.0 + i, 2002.0 + i)
            for i in range(25)
        ]
        # Bar 23 triggers favorable move high >= entry + 1.2 * 10 = 2012 -> updates SL; bar 24 hits SL!
        h4_bars[-1] = BarSnapshot("XAUUSD", h4_start + timedelta(hours=96), 2020.0, 2021.0, 1980.0, 1985.0)
        p_store.recent_bars["H4"] = h4_bars
        _, mod_h4_buy = await fe.apply_custom_mode_paper_bar_exit(
            object(),
            _MutableTrade(
                direction="buy",
                entry_price=2000.0,
                stop_loss=1990.0,
                take_profit=2080.0,
                initial_stop_loss=1990.0,
                opened_at=h4_start + timedelta(hours=70),
            ),
            {"mode": "metals_h4_ema20_trail"},
            h4_start + timedelta(hours=100),
        )
        assert mod_h4_buy is True

        # Sell direction for metals_h4_ema20_trail + trail_fn None branch
        h4_sell = [
            BarSnapshot("XAUUSD", h4_start + timedelta(hours=4 * i), 2050.0 - i, 2052.0 - i, 2046.0 - i, 2048.0 - i)
            for i in range(25)
        ]
        p_store.recent_bars["H4"] = h4_sell
        fe_notrail = PaperFillEvaluator(store=p_store)  # no position_book -> trail_fn is None!
        await fe_notrail.apply_custom_mode_paper_bar_exit(
            object(),
            _MutableTrade(
                direction="sell",
                entry_price=2050.0,
                stop_loss=2060.0,
                take_profit=2000.0,
                initial_stop_loss=2060.0,
                opened_at=h4_start + timedelta(hours=70),
            ),
            {"mode": "metals_h4_ema20_trail"},
            h4_start + timedelta(hours=100),
        )
        _, mod_h4_sell = await fe.apply_custom_mode_paper_bar_exit(
            object(),
            _MutableTrade(
                direction="sell",
                entry_price=2050.0,
                stop_loss=2060.0,
                take_profit=2000.0,
                initial_stop_loss=2060.0,
                opened_at=h4_start + timedelta(hours=70),
            ),
            {"mode": "metals_h4_ema20_trail"},
            h4_start + timedelta(hours=100),
        )
        assert mod_h4_sell is True

        # Buy where new_trail <= stop_loss (stop_loss already higher) + sell below trigger / new_trail >= stop_loss
        h4_flat_buy = [
            BarSnapshot("XAUUSD", h4_start + timedelta(hours=4 * i), 2000.0, 2030.0, 2000.0, 2002.0) for i in range(25)
        ]
        p_store.recent_bars["H4"] = h4_flat_buy
        assert await fe.apply_custom_mode_paper_bar_exit(
            object(),
            _MutableTrade(
                direction="buy",
                entry_price=2000.0,
                stop_loss=1999.0,
                take_profit=2080.0,
                initial_stop_loss=1998.0,
                opened_at=h4_start + timedelta(hours=70),
            ),
            {"mode": "metals_h4_ema20_trail"},
            h4_start + timedelta(hours=100),
        ) == (None, False)

        p_store.recent_bars["H4"] = h4_sell
        # Sell not triggering (entry=2000, low=2025 -> entry - low < 0) and sell with new_trail >= stop_loss (stop_loss=2010 < ema)
        assert await fe.apply_custom_mode_paper_bar_exit(
            object(),
            _MutableTrade(
                direction="sell",
                entry_price=2000.0,
                stop_loss=2060.0,
                take_profit=1900.0,
                initial_stop_loss=2050.0,
                opened_at=h4_start + timedelta(hours=70),
            ),
            {"mode": "metals_h4_ema20_trail"},
            h4_start + timedelta(hours=100),
        ) == (None, False)
        assert await fe.apply_custom_mode_paper_bar_exit(
            object(),
            _MutableTrade(
                direction="sell",
                entry_price=2050.0,
                stop_loss=2060.0,
                take_profit=1900.0,
                initial_stop_loss=2051.0,
                opened_at=h4_start + timedelta(hours=70),
            ),
            {"mode": "metals_h4_ema20_trail", "trail_atr_mult": 50.0},
            h4_start + timedelta(hours=100),
        ) == (None, False)

        # equity_sma5_d1: empty, SL/TP abort, sma5 exit buy & sell, max_hold_trading_days, end of loop
        p_store.recent_bars["D1"] = []
        assert await fe.apply_custom_mode_paper_bar_exit(object(), tr_open, {"mode": "equity_sma5_d1"}, now) == (
            None,
            False,
        )

        d1_start = datetime(2026, 1, 1, 15, 0, tzinfo=UTC)
        p_store.recent_bars["D1"] = [
            BarSnapshot("AAPL", d1_start + timedelta(days=i), 100.0, 102.0, 99.0, 100.0 + i * 2) for i in range(7)
        ]
        res_sma_buy, _ = await fe.apply_custom_mode_paper_bar_exit(
            object(),
            _MutableTrade(
                symbol="AAPL",
                direction="buy",
                entry_price=100.0,
                stop_loss=90.0,
                take_profit=150.0,
                initial_stop_loss=90.0,
                opened_at=d1_start + timedelta(days=3),
            ),
            {"mode": "equity_sma5_d1"},
            d1_start + timedelta(days=10),
        )
        assert res_sma_buy is not None and res_sma_buy["exit_reason"] == "equity_sma5_d1"

        res_sma_max, _ = await fe.apply_custom_mode_paper_bar_exit(
            object(),
            _MutableTrade(
                symbol="AAPL",
                direction="sell",
                entry_price=120.0,
                stop_loss=150.0,
                take_profit=80.0,
                initial_stop_loss=150.0,
                opened_at=d1_start,
            ),
            {"mode": "equity_sma5_d1", "max_hold_trading_days": 2},
            d1_start + timedelta(days=10),
        )
        assert res_sma_max is not None and res_sma_max["exit_reason"] == "max_hold_trading_days"

        # Buy SL abort & end-of-loop without exit
        p_store.recent_bars["D1"] = [
            BarSnapshot("AAPL", d1_start, 100.0, 101.0, 99.0, 100.0),
            BarSnapshot("AAPL", d1_start + timedelta(days=1), 100.0, 101.0, 89.0, 95.0),
        ]
        assert await fe.apply_custom_mode_paper_bar_exit(
            object(),
            _MutableTrade(
                symbol="AAPL", direction="buy", entry_price=100.0, stop_loss=90.0, take_profit=120.0, opened_at=d1_start
            ),
            {"mode": "equity_sma5_d1"},
            d1_start + timedelta(days=5),
        ) == (None, False)
        p_store.recent_bars["D1"] = [
            BarSnapshot("AAPL", d1_start, 100.0, 101.0, 99.0, 100.0),
            BarSnapshot("AAPL", d1_start + timedelta(days=1), 100.0, 101.0, 95.0, 98.0),
        ]
        assert await fe.apply_custom_mode_paper_bar_exit(
            object(),
            _MutableTrade(
                symbol="AAPL", direction="buy", entry_price=100.0, stop_loss=90.0, take_profit=120.0, opened_at=d1_start
            ),
            {"mode": "equity_sma5_d1"},
            d1_start + timedelta(days=5),
        ) == (None, False)
        assert await fe.apply_custom_mode_paper_bar_exit(
            object(),
            _MutableTrade(
                symbol="AAPL", direction="sell", entry_price=100.0, stop_loss=98.0, take_profit=80.0, opened_at=d1_start
            ),
            {"mode": "equity_sma5_d1"},
            d1_start + timedelta(days=5),
        ) == (None, False)

        # try_fill_pending_order & force_close_expired_trade
        p_store.bars_by_tf.clear()
        assert await fe.try_fill_pending_order(object(), _MutableTrade(stated_entry_price=2000.0)) is False
        p_store.bars_by_tf["H4"] = [BarSnapshot("XAUUSD", now, 2005.0, 2006.0, 2002.0, 2004.0)]
        assert await fe.try_fill_pending_order(object(), _MutableTrade(stated_entry_price=None)) is False
        assert (
            await fe.try_fill_pending_order(object(), _MutableTrade(direction="buy", stated_entry_price=1999.0))
            is False
        )
        assert (
            await fe.try_fill_pending_order(object(), _MutableTrade(direction="buy", stated_entry_price=2003.0)) is True
        )
        assert (
            await fe.try_fill_pending_order(object(), _MutableTrade(direction="sell", stated_entry_price=2005.0))
            is True
        )
        p_store.bars_by_tf["H1"] = [BarSnapshot("XAUUSD", now, 2005.0, 2006.0, 2002.0, 2004.0)]
        assert (
            await fe.try_fill_pending_order(object(), _MutableTrade(direction="buy", stated_entry_price=2003.0)) is True
        )
        p_store.bars_by_tf["M15"] = [BarSnapshot("XAUUSD", now, 2005.0, 2006.0, 2002.0, 2004.0)]
        assert (
            await fe.try_fill_pending_order(object(), _MutableTrade(direction="buy", stated_entry_price=2003.0)) is True
        )
        assert (
            await fe_notrail.try_fill_pending_order(object(), _MutableTrade(direction="buy", stated_entry_price=2003.0))
            is False
        )
        assert (
            await fe_notrail.force_close_expired_trade(
                object(), _MutableTrade(direction="buy"), now=now, age_hours=30.0, custom_mode=""
            )
        )["exit_reason"] == "max_holding_time"

        p_store.fallback_price = None
        fc_none = await fe.force_close_expired_trade(
            object(), _MutableTrade(), now=now, age_hours=30.0, custom_mode="equity_sma5_d1"
        )
        assert fc_none["accounting_status"] == "invalid_exit_price"
        p_store.fallback_price = 2005.0
        fc_bad = await fe.force_close_expired_trade(
            object(), _MutableTrade(initial_risk_pct=-1.0, risk_pct=None), now=now, age_hours=30.0, custom_mode=""
        )
        assert fc_bad["accounting_status"] == "invalid_initial_stop"
        fc_ok = await fe.force_close_expired_trade(
            object(),
            _MutableTrade(direction="sell", entry_price=2010.0, initial_stop_loss=2020.0),
            now=now,
            age_hours=30.0,
            custom_mode="",
        )
        assert fc_ok["accounting_status"] == "ok"

        # 3. PaperTracker coordinator + check_and_close_trades + yaml resolution
        monkeypatch.delenv("MONIKA_CONFIG_DIR", raising=False)
        monkeypatch.setattr(paths_mod, "CONFIG_DIR", tmp_path)
        assert PaperTracker(settings=None).settings == {}
        (tmp_path / "settings.yaml").write_text("trading:\n  mode: paper\n", encoding="utf-8")
        assert PaperTracker(settings=None).settings["trading"]["mode"] == "paper"
        (tmp_path / "settings.yaml").write_text(": [invalid", encoding="utf-8")
        assert PaperTracker(settings=None).settings == {}

        pt_cont = PaperTracker(settings={})
        assert pt_cont._get_store() is p_store
        assert pt_cont._get_analytics_store() is a_store
        assert pt_cont._get_notifier() is notif
        get_container().reset()
        assert pt_cont._get_store() is not None
        get_container().reset()
        assert pt_cont._get_analytics_store() is not None
        get_container().reset()
        assert pt_cont._get_notifier() is not None
        get_container().register_instance("paper_tracker_store", object())
        get_container().register_instance("analytics_query_store", object())
        get_container().register_instance("notification_port", object())
        with pytest.raises(RuntimeError):
            pt_cont._get_store()
        with pytest.raises(RuntimeError):
            pt_cont._get_analytics_store()
        with pytest.raises(RuntimeError):
            pt_cont._get_notifier()

        get_container().reset()
        get_container().register_instance("paper_tracker_store", p_store)
        get_container().register_instance("analytics_query_store", a_store)
        get_container().register_instance("notification_port", notif)

        assert _get_paper_tracker_lock() is _get_paper_tracker_lock()

        pt = PaperTracker(
            settings={"trading": {"paper_trading": {"max_paper_trade_holding_hours": 10}}},
            store=p_store,
            analytics_store=a_store,
            notification_port=notif,
        )
        # Delegations
        await pt.update_paper_trade_sl(object(), 10, 1994.0)
        await pt.open_paper_trade(object(), _Analysis(stop_loss=None))
        assert await pt.get_suspended_symbols(object()) == []
        assert await pt.check_and_suspend_poor_performers(object(), {"trading": {"auto_execute": False}}) == []
        await pt.suspend_symbol(object(), "EURUSD")
        await pt.unsuspend_symbol(object(), "EURUSD")
        await pt.unsuspend_all(object())
        await pt.get_streak_status(object(), "EURUSD")
        await pt.check_and_alert_winrate(object(), {}, min_trades=99)
        await pt.should_regenerate_performance_notes(object())
        await pt.simulate_equity_curve(object())

        # check_and_close_trades covering: bad override json, max_hold_hours, max_hold_trading_days, expired limit (>48h), pending no stated price, active trade SL hit, expired max hold, rollback on exception
        old = now - timedelta(hours=60)
        p_store.bars_by_tf.clear()
        p_store.bars_by_tf["M15"] = [BarSnapshot("XAUUSD", now, 1995.0, 1996.0, 1985.0, 1990.0)]
        p_store.bars_by_tf["H4"] = []
        p_store.recent_bars["D1"] = []
        p_store.fallback_price = 2005.0
        p_store.raise_factor = True
        p_store.open_trades = [
            _MutableTrade(id=1, analysis_id=None, is_pending_fill=True, stated_entry_price=None),
            _MutableTrade(
                id=2, analysis_id=20, is_pending_fill=True, stated_entry_price=1900.0, opened_at=old
            ),  # expired limit + factor err
            _MutableTrade(
                id=3, analysis_id=21, trailing_override_json="{bad", opened_at=now - timedelta(hours=2)
            ),  # standard SL hit + bad json
            _MutableTrade(
                id=4,
                analysis_id=22,
                trailing_override_json=json.dumps({"mode": "equity_sma5_d1", "max_hold_trading_days": 1}),
                opened_at=now - timedelta(hours=60),
            ),  # equity_sma5_d1 force close
            _MutableTrade(
                id=5,
                analysis_id=23,
                trailing_override_json=json.dumps({"max_hold_hours": 100.0}),
                opened_at=now - timedelta(hours=30),
            ),  # trade_age >= 24 (H1, H4, D1) no hit
        ]
        closed_res = await pt.check_and_close_trades(object())
        assert len(closed_res) == 2

        # R_TRAILING_MODES with sl_mod=True (`any_sl_modified`) and no closed trades
        p_store.bars_by_tf.clear()
        p_store.bars_by_tf["M15"] = [BarSnapshot("XAUUSD", now, 2010.0, 2015.0, 2008.0, 2012.0)]
        p_store.open_trades = [
            _MutableTrade(
                id=6,
                analysis_id=24,
                trailing_override_json=json.dumps({"mode": AI_R_RATCHET_MODE}),
                opened_at=now - timedelta(hours=2),
            )
        ]
        assert await pt.check_and_close_trades(object()) == []

        # Pending fill inside check_and_close_trades + json non-dict override + custom exit self-close + opened_at None + non-expired pending + closed rollback removal
        p_store.bars_by_tf.clear()
        p_store.bars_by_tf["H4"] = [BarSnapshot("XAUUSD", now, 2003.0, 2006.0, 1998.0, 2004.0)]
        p_store.open_trades = [
            _MutableTrade(
                id=11,
                analysis_id=20,
                is_pending_fill=True,
                stated_entry_price=2001.0,
                direction="buy",
                opened_at=now - timedelta(hours=2),
            ),
            _MutableTrade(
                id=12,
                analysis_id=20,
                is_pending_fill=True,
                stated_entry_price=1900.0,
                direction="buy",
                opened_at=now - timedelta(hours=10),
            ),
            _MutableTrade(id=13, analysis_id=21, trailing_override_json=json.dumps([1, 2]), opened_at=None),
        ]
        assert await pt.check_and_close_trades(object()) == []

        fri_pt = datetime(2026, 1, 9, 21, 0, tzinfo=UTC)
        p_store.bars_by_tf.clear()
        p_store.bars_by_tf["M15"] = [BarSnapshot("XAUUSD", fri_pt, 2001.0, 2002.0, 2000.0, 2001.5)]
        p_store.open_trades = [
            _MutableTrade(
                id=14,
                analysis_id=22,
                trailing_override_json=json.dumps({"mode": "metals_m15_be65"}),
                opened_at=fri_pt - timedelta(hours=2),
            ),
        ]
        assert len(await pt.check_and_close_trades(object())) == 1

        # Expired active trade (bars don't hit SL/TP -> force_close_expired_trade) + close_linked failure removing from closed
        p_store.bars_by_tf.clear()
        p_store.bars_by_tf["M15"] = [BarSnapshot("XAUUSD", now, 2000.0, 2005.0, 1998.0, 2002.0)]
        p_store.bars_by_tf["H1"] = [BarSnapshot("XAUUSD", now, 2000.0, 2005.0, 1998.0, 2002.0)]
        p_store.fallback_price = 2004.0
        p_store.open_trades = [
            _MutableTrade(id=15, analysis_id=23, opened_at=now - timedelta(hours=30)),
        ]
        assert len(await pt.check_and_close_trades(object())) == 1

        p_store.raise_close_link = True
        p_store.bars_by_tf["M15"] = [BarSnapshot("XAUUSD", now, 1995.0, 1996.0, 1985.0, 1990.0)]
        p_store.open_trades = [
            _MutableTrade(id=16, analysis_id=24, opened_at=now - timedelta(hours=2)),
        ]
        assert await pt.check_and_close_trades(object()) == []
        p_store.raise_close_link = False

        # Trade check exception + rollback failing safely
        p_store.raise_list_bars = True
        p_store.raise_rollback = True
        p_store.open_trades = [_MutableTrade(id=7, analysis_id=25, opened_at=now - timedelta(hours=2))]
        await pt.check_and_close_trades(object())
        p_store.raise_list_bars = False
        p_store.raise_rollback = False
        p_store.raise_factor = False

        # 4. performance_reviewer.py full branch coverage
        monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path))
        perf_file = tmp_path / "perf.md"
        fund_file = tmp_path / "fperf.md"
        monkeypatch.setattr(performance_reviewer, "PERFORMANCE_NOTES_PATH", perf_file)
        monkeypatch.setattr(performance_reviewer, "FUNDAMENTAL_PERFORMANCE_NOTES_PATH", fund_file)

        assert _resolve_reviewer_store(a_store) is a_store
        assert _resolve_reviewer_store() is a_store
        get_container().reset()
        assert _resolve_reviewer_store() is not None
        get_container().register_instance("analytics_query_store", object())
        with pytest.raises(RuntimeError):
            _resolve_reviewer_store()

        get_container().reset()
        get_container().register_instance("paper_tracker_store", p_store)
        get_container().register_instance("analytics_query_store", a_store)
        get_container().register_instance("notification_port", notif)

        # Fundamental review skipped (<25) then succeeds (>=25)
        a_store.briefs = []
        assert await generate_fundamental_performance_review(object()) is None

        base_t = now - timedelta(days=2)
        a_store.h4_closes = [
            ("EURUSD", base_t, 1.10),
            ("EURUSD", base_t + timedelta(hours=5), 1.11),
            ("GBPUSD", base_t, 1.25),
            ("GBPUSD", base_t + timedelta(hours=5), 1.26),
        ]
        a_store.briefs = [
            BriefSample(
                i + 1,
                base_t,
                json.dumps(
                    {"confidence": 0.7, "currency_bias": {"EUR": "bullish", "GBP": "bullish" if i < 6 else "neutral"}}
                ),
            )
            for i in range(25)
        ]
        from monika.application.skills import loader as skills_loader

        def _failing_invalidate() -> None:
            raise RuntimeError("cache fail")

        orig_invalidate = skills_loader.invalidate_cache
        monkeypatch.setattr(skills_loader, "invalidate_cache", _failing_invalidate)
        fund_md = await generate_fundamental_performance_review(object())
        assert fund_md is not None and fund_file.exists()
        monkeypatch.setattr(skills_loader, "invalidate_cache", orig_invalidate)

        # Fundamental review write error caught -> None
        monkeypatch.setattr(
            performance_reviewer, "FUNDAMENTAL_PERFORMANCE_NOTES_PATH", tmp_path
        )  # directory path -> write error
        assert await generate_fundamental_performance_review(object()) is None

        # should_regenerate_fundamental_notes branches (including cfg_val=None)
        a_store.briefs = []
        assert (await should_regenerate_fundamental_notes(object(), store=a_store))[0] is False
        a_store.briefs = [
            BriefSample(i + 1, base_t, json.dumps({"confidence": 0.9, "currency_bias": {"EUR": "bearish"}}))
            for i in range(16)
        ]
        a_store.configs.pop("fundamental_notes_last_gen", None)
        assert (await should_regenerate_fundamental_notes(object(), store=a_store))[1].endswith("below_random")
        a_store.configs["fundamental_notes_last_gen"] = "not-iso"
        assert (await should_regenerate_fundamental_notes(object(), store=a_store))[1].endswith("below_random")

        # High brier (>0.3) with moderate accuracy (>=45 -> e.g. 9/16 = 56.25%, conf=0.0 => brier > 0.3!)
        a_store.briefs = [
            BriefSample(
                i + 1,
                base_t,
                json.dumps(
                    {"confidence": 0.0 if i < 9 else 1.0, "currency_bias": {"EUR": "bullish" if i < 9 else "bearish"}}
                ),
            )
            for i in range(16)
        ]
        a_store.configs["fundamental_notes_last_gen"] = (now - timedelta(hours=30)).isoformat()
        assert "brier" in (await should_regenerate_fundamental_notes(object(), store=a_store))[1]

        # Weekly & no_trigger with low brier
        a_store.briefs = [
            BriefSample(i + 1, base_t, json.dumps({"confidence": 0.9, "currency_bias": {"EUR": "bullish"}}))
            for i in range(16)
        ]
        a_store.configs["fundamental_notes_last_gen"] = (now.replace(tzinfo=None) - timedelta(days=8)).isoformat()
        assert (await should_regenerate_fundamental_notes(object(), store=a_store))[1] == "weekly_scheduled"
        a_store.configs["fundamental_notes_last_gen"] = now.isoformat()
        assert (await should_regenerate_fundamental_notes(object(), store=a_store))[1] == "no_trigger"

        # generate_weekly_review: <10 skipped, then >=30 covering WR<44, 44..55, >60, session, priced_in, duration, DOW, factors, calibration, auto-drop, DXY patterns
        p_store.stats_pairs = [_pair_with_analysis(i) for i in range(5)]
        assert await generate_weekly_review(object(), {}, store=a_store) is None

        # Build 30+ closed trade pairs hitting all sections
        t_mon = datetime(2026, 1, 5, 1, 0, tzinfo=UTC)  # Asian session (0-6 UTC)
        t_lon = datetime(2026, 1, 6, 9, 0, tzinfo=UTC)  # London
        t_ny = datetime(2026, 1, 7, 15, 0, tzinfo=UTC)  # NY
        rich_pairs: list[tuple[ClosedTradeSummary, ClosedTradeWithAnalysis]] = []
        for idx in range(32):
            is_win = idx < 10  # 10/32 = 31.25% (<44)
            dt = t_mon if idx < 10 else (t_lon if idx < 22 else t_ny)
            factors = ["f_good"] if idx < 12 else ["f_bad"]
            pi_score = 9 if idx < 10 else (8 if idx < 20 else 2)
            # Make score 9 exclusively winning (5/5 = 100%) and score 5 poor (5/27 = 18.5%) -> optimal=9 > current=7
            c_score = 9 if idx < 5 else 5
            rich_pairs.append(
                _pair_with_analysis(
                    idx + 1,
                    symbol="XAUUSD" if idx < 20 else "EURUSD",
                    decision="buy",
                    pnl_pct=1.0 if is_win else -1.0,
                    exit_reason="tp_hit" if is_win else "sl_hit",
                    confluence_score=c_score,
                    priced_in_score=pi_score,
                    holding_hours=1.0 if is_win else 8.0,  # avg_loss_hold > avg_win_hold * 1.5
                    opened_at=dt,
                    factors=factors,
                    rationale="DXY strengthening ahead" if idx >= 28 else "Normal setup",
                )
            )
        p_store.stats_pairs = rich_pairs
        a_store.trades_with_analysis = [wa for _, wa in rich_pairs]
        a_store.configs["factor_negative_weeks_count"] = json.dumps({"f_bad": 1, "f_good": 1})
        wk1 = await generate_weekly_review(object(), {}, store=a_store)
        assert wk1 is not None and perf_file.exists() and "AUTO-DROPPED FACTORS" in wk1

        # Second weekly run with >60% WR, avg_win_hold > avg_loss_hold * 2, optimal < current, strong-empty, recovery decrement >0, small buckets
        monkeypatch.setattr(skills_loader, "invalidate_cache", _failing_invalidate)
        high_pairs = [
            _pair_with_analysis(
                idx + 1,
                symbol="XAUUSD" if idx < 28 else ("AUDUSD" if idx == 28 else "EURUSD"),
                decision="sell" if idx >= 27 else "buy",
                pnl_pct=2.0 if idx < 25 else -1.0,
                exit_reason="tp_hit" if idx < 25 else "sl_hit",
                confluence_score=5 if idx < 25 else 8,
                priced_in_score=4 if idx < 28 else 9,
                holding_hours=10.0 if idx < 25 else 1.0,
                opened_at=t_mon if idx < 28 else datetime(2026, 1, 7, 17, 0, tzinfo=UTC),
                factors=["f_good", "f_clean"] if idx < 25 else ["f_weak"],
                rationale="DXY strengthening" if idx >= 27 else None,
            )
            for idx in range(30)
        ]
        p_store.stats_pairs = high_pairs
        a_store.trades_with_analysis = [wa for _, wa in high_pairs]
        # Give score samples so optimal < current (score 5 winning, score 8 losing) + f_good count=2 decrements to 1
        a_store.configs["factor_negative_weeks_count"] = json.dumps({"f_good": 2, "f_weak": 0})
        wk2 = await generate_weekly_review(object(), {}, store=a_store)
        assert wk2 is not None and "Performance Strong" in wk2

        # Third weekly run: 15 trades (55<=WR<=60 = 9/15 = 60% -> WR<=60), total < 30 statistical_warning, 0 durations, no factor trades (<10), no cfg_val, opened_at=None, error resilience
        mid_ok_pairs = [
            _pair_with_analysis(
                200 + i,
                symbol="XAUUSD",
                pnl_pct=1.0 if i < 9 else -1.0,
                exit_reason="tp_hit" if i < 9 else "sl_hit",
                holding_hours=0.0,
                opened_at=t_ny,
                factors=None,
            )
            for i in range(15)
        ]
        tr0_none = replace(mid_ok_pairs[0][0], opened_at=None)
        mid_ok_pairs[0] = (tr0_none, replace(mid_ok_pairs[0][1], trade=tr0_none))
        p_store.stats_pairs = mid_ok_pairs
        a_store.trades_with_analysis = [wa for _, wa in mid_ok_pairs[:5]]
        a_store.configs.pop("factor_negative_weeks_count", None)
        wk_mid = await generate_weekly_review(object(), {}, store=a_store)
        assert wk_mid is not None and "STATISTICAL WARNING" in wk_mid

        # Force error paths inside generate_weekly_review (>=30 trades so factor_weights reaches json.loads failure!)
        p_store.stats_pairs = high_pairs
        a_store.trades_with_analysis = [wa for _, wa in high_pairs]
        a_store.wa_calls = 0
        a_store.wa_raise_on_calls = {2, 3}
        a_store.configs["factor_negative_weeks_count"] = "{invalid-json"
        wk_errs = await generate_weekly_review(object(), {}, store=a_store)
        assert wk_errs is not None
        a_store.wa_raise_on_calls.clear()

        # Neutral factors (no strong factors branch 343->348, auto-drop empty 424->433) + cfg_val None (403->407) + equal holding_hours (295->299)
        neutral_pairs = [
            _pair_with_analysis(
                300 + i,
                symbol="XAUUSD",
                pnl_pct=-1.0 if i < 14 else 1.0,
                exit_reason="sl_hit" if i < 14 else "tp_hit",
                confluence_score=7,
                holding_hours=2.0,
                opened_at=t_ny,
                factors=["f_neu"],
            )
            for i in range(30)
        ]
        tr_neu0 = replace(neutral_pairs[0][0], opened_at=None)
        neutral_pairs[0] = (tr_neu0, replace(neutral_pairs[0][1], trade=tr_neu0))
        p_store.stats_pairs = neutral_pairs
        a_store.trades_with_analysis = [wa for _, wa in neutral_pairs]
        a_store.configs.pop("factor_negative_weeks_count", None)
        assert await generate_weekly_review(object(), {}, store=a_store) is not None

        # Force analyze_failure_patterns error inside generate_weekly_review without failing earlier sections:
        class _FailAttrWA:
            def __init__(self, inner: ClosedTradeWithAnalysis) -> None:
                self.trade = inner.trade
                self.decision = inner.decision
                self.decision_source = inner.decision_source
                self.was_debate_modified = inner.was_debate_modified
                self.confluence_score = inner.confluence_score
                self.confluence_factors_json = inner.confluence_factors_json
                self.priced_in_score = inner.priced_in_score
                self.analysis_symbol = inner.analysis_symbol

            @property
            def rationale(self) -> Optional[str]:
                raise RuntimeError("rationale fail")

        wa_list_err: list[Any] = [_FailAttrWA(neutral_pairs[0][1]), *(wa for _, wa in neutral_pairs[1:])]
        a_store.trades_with_analysis = wa_list_err
        assert await generate_weekly_review(object(), {}, store=a_store) is not None

        # WR 44..55 band & write failure -> None
        mid_pairs = high_pairs[:15] + [
            _pair_with_analysis(100 + i, pnl_pct=-1.0, exit_reason="sl_hit", opened_at=t_ny) for i in range(15)
        ]
        p_store.stats_pairs = mid_pairs
        a_store.trades_with_analysis = [wa for _, wa in mid_pairs]
        monkeypatch.setattr(performance_reviewer, "PERFORMANCE_NOTES_PATH", tmp_path)  # fails write
        assert await generate_weekly_review(object(), {}, store=a_store) is None

        # analyze_failure_patterns legacy tuple branch
        class _LegacyObj:
            def __init__(self, r: str, d: str, s: str, e: str) -> None:
                self.rationale = r
                self.decision = d
                self.symbol = s
                self.exit_reason = e

        leg = _LegacyObj("DXY strengthening", "buy", "XAUUSD", "sl_hit")
        leg_sell = _LegacyObj("DXY strengthening", "sell", "XAUUSD", "sl_hit")
        assert (
            len(await analyze_failure_patterns(object(), [(leg, leg), (leg, leg), (leg, leg), (leg_sell, leg_sell)]))
            == 1
        )

        # evaluate_candidate_lessons: promoted, rejected, pending (<min_required & >=min_required hold), tag variants
        prop_ts = now - timedelta(days=2)
        weird_cond: Any = 12345
        a_store.lessons = [
            # Lesson 1: json tag list, promoted (>=52% post WR & delta >= 3.0)
            CandidateLessonRecord(1, "XAUUSD", "Use FVG filter", prop_ts, json.dumps(["fvg"]), None, "shadow"),
            # Lesson 2: semicolon/comma string tags, rejected (post WR < 40% & delta < -5)
            CandidateLessonRecord(2, "EURUSD", "Avoid high VIX", prop_ts, "high_vix; london", None, "shadow"),
            # Lesson 3: empty/non-str-non-list tags -> pending < 25 trades
            CandidateLessonRecord(3, "GBPUSD", "Too few trades", prop_ts, weird_cond, None, "shadow"),
            # Lesson 4: valid Python list tags, >= 25 trades, neutral WR (~50%) -> pending else branch
            CandidateLessonRecord(4, "USDJPY", "Neutral edge", prop_ts, ["ob"], None, "shadow"),
        ]
        a_store.closed_by_symbol["XAUUSD"] = [
            *[
                _closed_summary(
                    i,
                    symbol="XAUUSD",
                    pnl_pct=1.0,
                    exit_reason="tp_hit",
                    closed_at=now,
                    confluence_factors_json=json.dumps(["FVG"]),
                )
                for i in range(15)
            ],
            *[
                _closed_summary(
                    100 + i,
                    symbol="XAUUSD",
                    pnl_pct=-1.0 if i < 12 else 1.0,
                    exit_reason="sl_hit" if i < 12 else "tp_hit",
                    closed_at=prop_ts - timedelta(days=1),
                    confluence_factors_json="{bad" if i == 0 else (None if i == 1 else json.dumps("fvg")),
                )
                for i in range(16)
            ],
        ]
        a_store.closed_by_symbol["EURUSD"] = [
            *[
                _closed_summary(
                    i,
                    symbol="EURUSD",
                    pnl_pct=-1.0,
                    exit_reason="sl_hit",
                    closed_at=now,
                    confluence_factors_json=json.dumps("high_vix"),
                )
                for i in range(10)
            ],
            *[
                _closed_summary(
                    20 + i,
                    symbol="EURUSD",
                    pnl_pct=-1.0,
                    exit_reason="sl_hit",
                    closed_at=now,
                    confluence_factors_json="bad-json high_vix",
                )
                for i in range(5)
            ],
            *[
                _closed_summary(
                    50 + i,
                    symbol="EURUSD",
                    pnl_pct=-1.0,
                    exit_reason="sl_hit",
                    closed_at=now,
                    confluence_factors_json=json.dumps("single"),
                )
                for i in range(2)
            ],
            *[
                _closed_summary(
                    200 + i,
                    symbol="EURUSD",
                    pnl_pct=1.0,
                    exit_reason="tp_hit",
                    closed_at=prop_ts - timedelta(days=1),
                    confluence_factors_json=None,
                )
                for i in range(16)
            ],
        ]
        a_store.closed_by_symbol["GBPUSD"] = [
            _closed_summary(i, symbol="GBPUSD", pnl_pct=1.0, exit_reason="tp_hit", closed_at=now) for i in range(5)
        ]
        a_store.closed_by_symbol["USDJPY"] = [
            *[
                _closed_summary(
                    i,
                    symbol="USDJPY",
                    pnl_pct=1.0 if i < 13 else -1.0,
                    exit_reason="tp_hit" if i < 13 else "sl_hit",
                    closed_at=now,
                )
                for i in range(26)
            ],
            *[
                _closed_summary(
                    300 + i,
                    symbol="USDJPY",
                    pnl_pct=1.0 if i < 5 else -1.0,
                    exit_reason="tp_hit" if i < 5 else "sl_hit",
                    closed_at=prop_ts - timedelta(days=1),
                )
                for i in range(10)
            ],
        ]
        eval_res = await evaluate_candidate_lessons(object(), store=a_store)
        assert eval_res == {"promoted": 1, "rejected": 1, "pending": 2}
    finally:
        PaperPositionBook.clear_all_sl_watermarks()
        container.reset()
