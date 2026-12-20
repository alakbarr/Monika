# ==============================================================================
# File: infrastructure/database/repositories/paper_tracker_repository.py
# ==============================================================================

"""SQLAlchemy implementation of PaperTrackerStorePort."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any, Mapping, Optional, Sequence

from sqlalchemy import or_, select, update

from monika.domain.ports.analytics_store_port import (
    BarSnapshot,
    ClosedTradeSummary,
    ClosedTradeWithAnalysis,
    PaperTrackerStorePort,
    PaperTradeView,
)
from monika.infrastructure.database.models import (
    AssetAnalysis,
    ConfluenceFactorOutcome,
    EconomicCalendar,
    Order,
    OrderStatus,
    PaperTradeRecord,
    Position,
    PriceOHLCV,
    SystemConfig,
    TradePlan,
    TradePlanLeg,
)
from monika.infrastructure.database.repositories.analytics_query_repository import _to_closed_summary

logger = logging.getLogger(__name__)

_ALL_POSSIBLE_FACTORS: tuple[str, ...] = (
    "fundamental_bias",
    "dxy_confirms",
    "d1_trend",
    "rsi_neutral",
    "near_fvg",
    "near_order_block",
    "in_ote_zone",
    "near_sr_zone",
    "cot_aligned",
    "vix_ok",
    "post_event_entry",
    "session_prime",
)


def _to_bar_snapshot(bar: Any) -> BarSnapshot:
    return BarSnapshot(
        symbol=str(bar.symbol),
        timestamp=bar.timestamp,
        open=float(bar.open),
        high=float(bar.high),
        low=float(bar.low),
        close=float(bar.close),
    )


_CLASSIC_DECISION_SOURCES: frozenset[str] = frozenset(
    {"", "llm", "llm_debate", "llm_consensus", "ai_confluence", "classic_confluence"}
)
_CLASSIC_STRATEGY_IDS: frozenset[str] = frozenset({"", "ai_confluence", "classic_confluence"})


def _is_classic_confluence_analysis(analysis: AssetAnalysis) -> bool:
    """Return True only when an analysis comes from classic AI confluence (not S1-S5 quant/edge sleeves)."""
    decision_src = str(getattr(analysis, "decision_source", None) or "").strip().lower()
    strategy_id = str(getattr(analysis, "source_strategy_id", None) or "").strip().lower()
    return decision_src in _CLASSIC_DECISION_SOURCES and strategy_id in _CLASSIC_STRATEGY_IDS


def _parse_json_dict(raw: Optional[str]) -> Optional[dict[str, Any]]:
    """Parse raw JSON string into a dict if valid and object-shaped, else None."""
    if not raw or not raw.strip():
        return None
    try:
        parsed = json.loads(raw)
    except ValueError:
        return None
    return dict(parsed) if isinstance(parsed, dict) else None


def _merge_json_attribution(raw: Optional[str], prior_key: str, attribution: dict[str, Any]) -> str:
    """Safely merge outcome attribution into an existing text/JSON metadata column without DDL."""
    parsed = _parse_json_dict(raw)
    payload: dict[str, Any]
    if parsed is not None:
        payload = parsed
    elif raw and raw.strip():
        payload = {prior_key: raw}
    else:
        payload = {}
    payload["outcome_attribution"] = attribution
    return json.dumps(payload, default=str)


def _extract_outcome_attribution(
    analysis: AssetAnalysis,
    *,
    symbol: str,
    exit_reason: Optional[str],
    pnl_pct: Optional[float],
) -> dict[str, Any]:
    """Extract sleeve, macro regime, and cognitive telemetry attribution from persisted ORM columns."""
    spec_dict = _parse_json_dict(getattr(analysis, "specialist_biases_json", None)) or {}
    cf_dict = _parse_json_dict(getattr(analysis, "confluence_factors_json", None)) or {}
    cog_raw = spec_dict.get("cognitive_audit")
    cog = cog_raw if isinstance(cog_raw, dict) else {}
    qsc_raw = cf_dict.get("quant_scorecard")
    qsc = qsc_raw if isinstance(qsc_raw, dict) else {}
    macro_regime = getattr(analysis, "market_regime_at_analysis", None) or qsc.get("regime")
    return {
        "symbol": symbol,
        "source_strategy_id": getattr(analysis, "source_strategy_id", None),
        "decision_source": getattr(analysis, "decision_source", None),
        "macro_regime": macro_regime,
        "cognitive_track": cog.get("track"),
        "visual_conviction_tier": cog.get("conviction_tier"),
        "exit_reason": exit_reason,
        "pnl_pct": pnl_pct,
    }


class SqlAlchemyPaperTrackerRepository(PaperTrackerStorePort):
    """Concrete SQLAlchemy persistence store for PaperTracker."""

    async def update_linked_open_position_sl(
        self, analysis_id: int, new_sl: float, *, tx: Optional[object] = None
    ) -> None:
        session: Any = tx
        if session is None:
            return
        linked_pos = (
            await session.execute(
                select(Position).where(Position.analysis_id == analysis_id).where(Position.status == "open").limit(1)
            )
        ).scalar_one_or_none()
        if linked_pos is not None:
            linked_pos.sl = float(new_sl)

    async def get_open_paper_trade_by_analysis(
        self, analysis_id: int, *, tx: Optional[object] = None
    ) -> Optional[PaperTradeView]:
        session: Any = tx
        if session is None:
            return None
        row = (
            await session.execute(
                select(PaperTradeRecord)
                .where(PaperTradeRecord.analysis_id == analysis_id)
                .where(PaperTradeRecord.status == "open")
            )
        ).scalar_one_or_none()
        return row

    async def get_analysis_stop_loss(self, analysis_id: int, *, tx: Optional[object] = None) -> Optional[float]:
        session: Any = tx
        if session is None:
            return None
        val = (
            await session.execute(select(AssetAnalysis.stop_loss).where(AssetAnalysis.id == analysis_id))
        ).scalar_one_or_none()
        return float(val) if val is not None else None

    async def close_linked_position_and_plans(
        self,
        *,
        analysis_id: int,
        closed_at: datetime,
        pnl_usd: Optional[float],
        stop_loss: float,
        tx: Optional[object] = None,
    ) -> None:
        session: Any = tx
        if session is None:
            return
        pos = (
            await session.execute(
                select(Position)
                .where(Position.analysis_id == analysis_id)
                .where(Position.status == "open")
                .where(Position.is_paper.is_(True))
            )
        ).scalar_one_or_none()
        if pos is not None:
            eff_closed = closed_at.replace(tzinfo=UTC) if closed_at.tzinfo is None else closed_at
            opened = pos.opened_at.replace(tzinfo=UTC) if pos.opened_at.tzinfo is None else pos.opened_at
            if eff_closed < opened:
                eff_closed = opened
            # RC-37: Conditional atomic open->closed claim avoids double-close overwrites.
            await session.execute(
                update(Position)
                .where(Position.id == pos.id, Position.status == "open")
                .values(status="closed", closed_at=eff_closed, pnl=pnl_usd, sl=stop_loss)
                .execution_options(synchronize_session=False)
            )
            await session.refresh(pos)

        try:
            from monika.infrastructure.database.safe_ops import isolated_savepoint

            async with isolated_savepoint(session):
                plans = (
                    (await session.execute(select(TradePlan).where(TradePlan.analysis_id == analysis_id)))
                    .scalars()
                    .all()
                )
                open_plans = [p for p in plans if p.status != "CLOSED"]
                if open_plans:
                    for p in open_plans:
                        p.status = "CLOSED"
                    await session.execute(
                        update(TradePlanLeg)
                        .where(TradePlanLeg.plan_id.in_([p.id for p in open_plans]))
                        .where(TradePlanLeg.status.in_(["pending", "filled"]))
                        .values(status="closed")
                    )
        except Exception as tp_err:
            logger.debug(f"[PAPER] TradePlan close sync non-fatal: {tp_err}")

    async def get_latest_price_close(
        self,
        symbol: str,
        *,
        aliases: Sequence[str],
        preferred_timeframe: str = "H4",
        fallback_price: Optional[float] = None,
        tx: Optional[object] = None,
    ) -> Optional[float]:
        session: Any = tx
        if session is None:
            return fallback_price
        last_bar = (
            await session.execute(
                select(PriceOHLCV)
                .where(PriceOHLCV.symbol == symbol)
                .where(PriceOHLCV.timeframe == preferred_timeframe)
                .order_by(PriceOHLCV.timestamp.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if last_bar is not None and last_bar.close:
            return float(last_bar.close)
        if fallback_price is not None:
            return float(fallback_price)
        other_bar = (
            await session.execute(
                select(PriceOHLCV)
                .where(PriceOHLCV.symbol.in_(list(aliases)))
                .order_by(PriceOHLCV.timestamp.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        return float(other_bar.close) if other_bar is not None and other_bar.close else None

    async def create_paper_trade(
        self,
        fields: Mapping[str, object],
        *,
        tx: Optional[object] = None,
    ) -> None:
        session: Any = tx
        if session is None:
            return
        trade = PaperTradeRecord(**dict(fields))
        session.add(trade)
        await session.commit()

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
        session: Any = tx
        if session is None:
            return []
        time_filter = (PriceOHLCV.timestamp > start_time) if strict_after else (PriceOHLCV.timestamp >= start_time)
        rows = (
            (
                await session.execute(
                    select(PriceOHLCV)
                    .where(PriceOHLCV.symbol.in_(list(symbol_aliases)))
                    .where(PriceOHLCV.timeframe == timeframe)
                    .where(time_filter)
                    .where(PriceOHLCV.timestamp <= end_time)
                    .order_by(PriceOHLCV.timestamp.asc())
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )
        return [_to_bar_snapshot(r) for r in rows]

    async def has_high_impact_calendar_event(
        self,
        currencies: Sequence[str],
        *,
        start_time: datetime,
        end_time: datetime,
        tx: Optional[object] = None,
    ) -> bool:
        session: Any = tx
        if session is None:
            return False
        event = (
            await session.execute(
                select(EconomicCalendar)
                .where(EconomicCalendar.currency.in_(list(currencies)))
                .where(EconomicCalendar.impact == "high")
                .where(EconomicCalendar.event_time >= start_time)
                .where(EconomicCalendar.event_time <= end_time)
                .limit(1)
            )
        ).scalar_one_or_none()
        return event is not None

    async def list_recent_bars(
        self,
        symbol_aliases: Sequence[str],
        timeframe: str,
        *,
        as_of: datetime,
        limit: int,
        tx: Optional[object] = None,
    ) -> list[BarSnapshot]:
        session: Any = tx
        if session is None:
            return []
        rows = (
            (
                await session.execute(
                    select(PriceOHLCV)
                    .where(PriceOHLCV.symbol.in_(list(symbol_aliases)))
                    .where(PriceOHLCV.timeframe == timeframe)
                    .where(PriceOHLCV.timestamp <= as_of)
                    .order_by(PriceOHLCV.timestamp.desc())
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )
        return [_to_bar_snapshot(r) for r in reversed(rows)]

    async def list_open_paper_trades(self, *, tx: Optional[object] = None) -> list[PaperTradeView]:
        session: Any = tx
        if session is None:
            return []
        rows = (
            (await session.execute(select(PaperTradeRecord).where(PaperTradeRecord.status == "open"))).scalars().all()
        )
        return list(rows)

    async def get_latest_bar_close_fallback(
        self,
        symbol_aliases: Sequence[str],
        timeframes: Sequence[str],
        *,
        as_of: datetime,
        tx: Optional[object] = None,
    ) -> Optional[float]:
        session: Any = tx
        if session is None:
            return None
        for fb_tf in timeframes:
            last_bar = (
                await session.execute(
                    select(PriceOHLCV)
                    .where(PriceOHLCV.symbol.in_(list(symbol_aliases)))
                    .where(PriceOHLCV.timeframe == fb_tf)
                    .where(PriceOHLCV.timestamp <= as_of)
                    .order_by(PriceOHLCV.timestamp.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if last_bar is not None and last_bar.close:
                return float(last_bar.close)
        return None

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
        session: Any = tx
        if session is None:
            return
        analysis = (
            await session.execute(select(AssetAnalysis).where(AssetAnalysis.id == analysis_id))
        ).scalar_one_or_none()
        if not analysis:
            return
        attribution = _extract_outcome_attribution(
            analysis,
            symbol=symbol,
            exit_reason=exit_reason,
            pnl_pct=pnl_pct,
        )
        analysis.execution_notes = _merge_json_attribution(
            getattr(analysis, "execution_notes", None),
            "prior_notes",
            attribution,
        )
        if paper_trade_id is not None:
            trade_rec = (
                await session.execute(select(PaperTradeRecord).where(PaperTradeRecord.id == paper_trade_id))
            ).scalar_one_or_none()
            if trade_rec is not None:
                trade_rec.trailing_override_json = _merge_json_attribution(
                    getattr(trade_rec, "trailing_override_json", None),
                    "prior_trailing_override",
                    attribution,
                )
        if not _is_classic_confluence_analysis(analysis) or not analysis.confluence_factors_json:
            return
        factors_raw = json.loads(analysis.confluence_factors_json)
        if isinstance(factors_raw, list):
            active_factors = set(factors_raw)
        elif isinstance(factors_raw, dict):
            active_factors = {k for k, v in factors_raw.items() if v}
        else:
            active_factors = set()
        for factor in _ALL_POSSIBLE_FACTORS:
            session.add(
                ConfluenceFactorOutcome(
                    paper_trade_id=paper_trade_id,
                    analysis_id=analysis_id,
                    symbol=symbol,
                    factor_name=factor,
                    was_present=factor in active_factors,
                    trade_outcome=exit_reason,
                    pnl_pct=pnl_pct,
                )
            )

    async def get_analysis_strategy_id(self, analysis_id: int, *, tx: Optional[object] = None) -> Optional[str]:
        session: Any = tx
        if session is None:
            return None
        analysis = await session.get(AssetAnalysis, analysis_id)
        if analysis is None:
            res = await session.execute(select(AssetAnalysis).where(AssetAnalysis.id == analysis_id))
            analysis = res.scalar_one_or_none()
        sid = getattr(analysis, "source_strategy_id", None) if analysis is not None else None
        return str(sid) if sid is not None else None

    async def get_analysis_specialist_biases(
        self, analysis_id: int, *, tx: Optional[object] = None
    ) -> Optional[dict[str, object]]:
        session: Any = tx
        if session is None:
            return None
        analysis = await session.get(AssetAnalysis, analysis_id)
        if analysis is None:
            res = await session.execute(select(AssetAnalysis).where(AssetAnalysis.id == analysis_id))
            analysis = res.scalar_one_or_none()
        raw_json = getattr(analysis, "specialist_biases_json", None) if analysis is not None else None
        if not isinstance(raw_json, str) or not raw_json.strip():
            return None
        try:
            parsed = json.loads(raw_json)
        except ValueError, TypeError:
            return None
        return parsed if isinstance(parsed, dict) else None

    async def sync_pending_fill(
        self,
        *,
        trade: PaperTradeView,
        fill_time: datetime,
        fill_price: float,
        tx: Optional[object] = None,
    ) -> None:
        session: Any = tx
        if session is None or not trade.analysis_id:
            return
        orders = (
            (
                await session.execute(
                    select(Order)
                    .where(Order.analysis_id == trade.analysis_id)
                    .where(Order.status.in_([OrderStatus.ACCEPTED, OrderStatus.SUBMITTED]))
                )
            )
            .scalars()
            .all()
        )
        if trade.requested_lot is None or float(trade.requested_lot) <= 0.0:
            raise ValueError(
                f"Pending fill aborted (fail-closed): PaperTradeRecord id={trade.id} ({trade.symbol}) "
                f"has invalid requested_lot={trade.requested_lot!r}"
            )
        fill_lot = float(trade.requested_lot)
        for o in orders:
            o.status = OrderStatus.FILLED
            o.executed_price = fill_price
            o.updated_at = fill_time
            o.filled_volume = fill_lot

        pos = (
            (
                await session.execute(
                    select(Position).where(Position.analysis_id == trade.analysis_id).where(Position.status == "open")
                )
            )
            .scalars()
            .first()
        )
        if not pos:
            session.add(
                Position(
                    order_id=orders[0].id if orders else None,
                    analysis_id=trade.analysis_id,
                    mt5_ticket=orders[0].mt5_ticket if orders else None,
                    symbol=trade.symbol,
                    direction=trade.direction,
                    volume=fill_lot,
                    initial_volume=fill_lot,
                    requested_volume=fill_lot,
                    entry_price=fill_price,
                    sl=trade.stop_loss,
                    tp=trade.take_profit,
                    slippage_pips=0.0,
                    partially_filled=False,
                    opened_at=fill_time,
                    status="open",
                    is_paper=True,
                    source_strategy_id=trade.source_strategy_id,
                    decision_source=trade.decision_source,
                    trailing_override_json=trade.trailing_override_json,
                )
            )
        plans = (
            (await session.execute(select(TradePlan).where(TradePlan.analysis_id == trade.analysis_id))).scalars().all()
        )
        if plans:
            for p in plans:
                p.status = "CONFIRMED_SCALE_IN"
            await session.execute(
                update(TradePlanLeg)
                .where(TradePlanLeg.plan_id.in_([p.id for p in plans]))
                .where(TradePlanLeg.leg_type == "probe")
                .where(TradePlanLeg.status == "pending")
                .values(status="filled", actual_entry=fill_price, filled_at=fill_time)
            )

    async def list_statistics_pairs(
        self,
        *,
        now: datetime,
        days_back: Optional[int] = None,
        symbol: Optional[str] = None,
        strategy_ids: Optional[Sequence[str]] = None,
        tx: Optional[object] = None,
    ) -> list[tuple[ClosedTradeSummary, Optional[ClosedTradeWithAnalysis]]]:
        session: Any = tx
        if session is None:
            return []
        query = (
            select(PaperTradeRecord, AssetAnalysis)
            .outerjoin(AssetAnalysis, PaperTradeRecord.analysis_id == AssetAnalysis.id)
            .where(PaperTradeRecord.status == "closed")
            .where(PaperTradeRecord.accounting_status == "ok")
            .where(PaperTradeRecord.opened_at <= now)
            .where(PaperTradeRecord.closed_at <= now)
        )
        if days_back is not None:
            query = query.where(PaperTradeRecord.closed_at >= now - timedelta(days=days_back))
        if symbol is not None:
            query = query.where(PaperTradeRecord.symbol == symbol)
        if strategy_ids:
            sid_list = [str(s) for s in strategy_ids if s]
            if sid_list:
                query = query.where(
                    or_(
                        PaperTradeRecord.source_strategy_id.in_(sid_list),
                        AssetAnalysis.source_strategy_id.in_(sid_list),
                    )
                )
        results = (await session.execute(query)).all()
        pairs: list[tuple[ClosedTradeSummary, Optional[ClosedTradeWithAnalysis]]] = []
        for trade, analysis in results:
            summary = _to_closed_summary(trade)
            wrapped = (
                ClosedTradeWithAnalysis(
                    trade=summary,
                    decision=str(analysis.decision) if analysis.decision else None,
                    decision_source=str(analysis.decision_source) if analysis.decision_source else None,
                    was_debate_modified=bool(analysis.was_debate_modified),
                    confluence_score=int(analysis.confluence_score) if analysis.confluence_score is not None else None,
                    confluence_factors_json=analysis.confluence_factors_json,
                    priced_in_score=int(analysis.priced_in_score) if analysis.priced_in_score is not None else None,
                    ssvp_cds_score_at_analysis=float(analysis.ssvp_cds_score_at_analysis)
                    if analysis.ssvp_cds_score_at_analysis is not None
                    else None,
                    specialist_biases_json=analysis.specialist_biases_json,
                    analysis_source_strategy_id=analysis.source_strategy_id,
                    analysis_symbol=analysis.symbol,
                    rationale=analysis.rationale,
                )
                if analysis is not None
                else None
            )
            pairs.append((summary, wrapped))
        return pairs

    async def count_high_severity_autopsies(self, *, tx: Optional[object] = None) -> int:
        session: Any = tx
        if session is None:
            return 0
        rows = (
            (
                await session.execute(
                    select(SystemConfig.key)
                    .where(SystemConfig.key.like("autopsy_%"))
                    .where(SystemConfig.value.like('%"severity": "high"%'))
                )
            )
            .scalars()
            .all()
        )
        return len(rows)

    async def list_recent_sl_tp_exit_reasons(self, *, limit: int = 4, tx: Optional[object] = None) -> list[str]:
        session: Any = tx
        if session is None:
            return []
        rows = (
            (
                await session.execute(
                    select(PaperTradeRecord)
                    .where(PaperTradeRecord.status == "closed")
                    .where(PaperTradeRecord.exit_reason.in_(["sl_hit", "tp_hit"]))
                    .order_by(PaperTradeRecord.closed_at.desc())
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )
        return [str(r.exit_reason or "") for r in rows]

    async def list_ok_closed_trades(
        self, *, as_of: Optional[datetime] = None, tx: Optional[object] = None
    ) -> list[ClosedTradeSummary]:
        session: Any = tx
        if session is None:
            return []
        stmt = (
            select(PaperTradeRecord)
            .where(PaperTradeRecord.status == "closed")
            .where(PaperTradeRecord.accounting_status == "ok")
        )
        if as_of is not None:
            stmt = stmt.where(PaperTradeRecord.closed_at <= as_of)
        rows = (await session.execute(stmt.order_by(PaperTradeRecord.opened_at.asc()))).scalars().all()
        return [_to_closed_summary(r) for r in rows]

    async def commit_tx(self, tx: Optional[object] = None) -> None:
        session: Any = tx
        if session is not None and hasattr(session, "commit"):
            await session.commit()

    async def rollback_tx(self, tx: Optional[object] = None) -> None:
        session: Any = tx
        if session is not None and hasattr(session, "rollback"):
            await session.rollback()


__all__ = ["SqlAlchemyPaperTrackerRepository"]
