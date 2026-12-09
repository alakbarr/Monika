# ==============================================================================
# File: infrastructure/database/repositories/_tool_submission_queries.py
# ==============================================================================

"""
Read-only SQLAlchemy macro, brief, portfolio, trigger, and health queries for
SqlAlchemyToolSubmissionRepository (PR R3.4 Slice B).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional, Sequence

from sqlalchemy import func, or_, select

from monika.domain.ports.tool_submission_store_port import (
    ToolCotReport,
    ToolEconomicEvent,
    ToolFundamentalBrief,
    ToolLivePositionRecord,
    ToolPaperTradeRecord,
    ToolRiskState,
    ToolTriggerWithAnalysis,
)
from monika.infrastructure.database.models import (
    ActivityLog,
    AssetAnalysis,
    COTReport,
    EconomicCalendar,
    FundamentalBrief,
    NewsItem,
    PaperTradeRecord,
    Position,
    RiskState,
    TradeTrigger,
    VIXData,
)


def _to_brief_dto(row: Any) -> ToolFundamentalBrief:
    return ToolFundamentalBrief(
        brief_id=getattr(row, "id", None),
        generated_at=getattr(row, "generated_at", None),
        valid_until=getattr(row, "valid_until", None),
        structured_json=getattr(row, "structured_json", None),
        confidence=getattr(row, "confidence", None),
        risk_sentiment=getattr(row, "risk_sentiment", None),
    )


class _ToolSubmissionMacroTradeQueryComponent:
    """Read-only SQLAlchemy queries for briefs, macro data, trades, triggers, and health."""

    async def get_latest_fundamental_brief(self, *, tx: object) -> Optional[ToolFundamentalBrief]:
        session: Any = tx
        row = (
            await session.execute(select(FundamentalBrief).order_by(FundamentalBrief.generated_at.desc()).limit(1))
        ).scalar_one_or_none()
        if row is None or not hasattr(row, "structured_json"):
            return None
        return _to_brief_dto(row)

    async def get_latest_fundamental_brief_id(self, *, tx: object) -> Optional[int]:
        session: Any = tx
        return (
            await session.execute(select(FundamentalBrief.id).order_by(FundamentalBrief.generated_at.desc()).limit(1))
        ).scalar_one_or_none()

    async def list_recent_fundamental_briefs(
        self,
        *,
        limit: int,
        tx: object,
    ) -> list[ToolFundamentalBrief]:
        session: Any = tx
        rows = (
            (
                await session.execute(
                    select(FundamentalBrief).order_by(FundamentalBrief.generated_at.desc()).limit(limit)
                )
            )
            .scalars()
            .all()
        )
        return [_to_brief_dto(r) for r in rows]

    async def get_previous_fundamental_brief_record(
        self,
        *,
        exclude_brief_id: Optional[int],
        tx: object,
    ) -> Optional[object]:
        session: Any = tx
        return (
            await session.execute(
                select(FundamentalBrief)
                .where(FundamentalBrief.id != exclude_brief_id)
                .order_by(FundamentalBrief.generated_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

    async def get_latest_cot_report(
        self,
        *,
        market_code: str,
        tx: object,
        as_of: Optional[datetime] = None,
    ) -> Optional[ToolCotReport]:
        session: Any = tx
        stmt = select(COTReport).where(COTReport.market_code == market_code)
        if as_of is not None:
            cutoff = as_of.replace(tzinfo=timezone.utc) if as_of.tzinfo is None else as_of.astimezone(timezone.utc)
            stmt = stmt.where(COTReport.report_date <= cutoff)
        row = (await session.execute(stmt.order_by(COTReport.report_date.desc()).limit(1))).scalar_one_or_none()
        if row is None:
            return None
        return ToolCotReport(
            market_code=str(getattr(row, "market_code", market_code) or market_code),
            report_date=getattr(row, "report_date", None),
            leveraged_long=float(row.leveraged_long or 0),
            leveraged_short=float(row.leveraged_short or 0),
        )

    async def get_latest_vix_close(self, *, tx: object) -> Optional[float]:
        session: Any = tx
        row = (await session.execute(select(VIXData).order_by(VIXData.date.desc()).limit(1))).scalar_one_or_none()
        if row is None or getattr(row, "close", None) is None:
            return None
        return float(row.close)

    async def list_high_impact_events(
        self,
        *,
        start_time: datetime,
        end_time: datetime,
        limit: int,
        tx: object,
    ) -> list[ToolEconomicEvent]:
        session: Any = tx
        res = await session.execute(
            select(EconomicCalendar)
            .where(EconomicCalendar.impact == "high")
            .where(EconomicCalendar.event_time >= start_time)
            .where(EconomicCalendar.event_time <= end_time)
            .limit(limit)
        )
        if limit == 1:
            row = res.scalar_one_or_none()
            rows = [row] if row is not None else []
        else:
            rows = list(res.scalars().all())
        return [
            ToolEconomicEvent(
                event_name=str(getattr(ev, "event_name", "") or ""),
                currency=getattr(ev, "currency", None),
                event_time=getattr(ev, "event_time", None),
            )
            for ev in rows
        ]

    async def count_recent_breaking_news_and_high_events(
        self,
        *,
        since: datetime,
        until: datetime,
        tx: object,
    ) -> int:
        session: Any = tx
        recent_high_news = (
            await session.execute(
                select(func.count(NewsItem.id))
                .where(NewsItem.fetched_at >= since)
                .where(or_(NewsItem.title.ilike("%BREAKING%"), NewsItem.title.ilike("%URGENT%")))
            )
        ).scalar() or 0
        recent_high_econ = (
            await session.execute(
                select(func.count(EconomicCalendar.id))
                .where(EconomicCalendar.event_time >= since)
                .where(EconomicCalendar.event_time <= until)
                .where(EconomicCalendar.impact == "high")
            )
        ).scalar() or 0
        return int(recent_high_news) + int(recent_high_econ)

    async def list_paper_trades(
        self,
        *,
        symbol: Optional[str],
        status: Optional[str],
        closed_since: Optional[datetime],
        limit: Optional[int],
        order_by_opened_desc: bool = True,
        tx: object,
    ) -> list[ToolPaperTradeRecord]:
        session: Any = tx
        stmt = select(PaperTradeRecord)
        if status is not None:
            stmt = stmt.where(PaperTradeRecord.status == status)
        if symbol:
            stmt = stmt.where(PaperTradeRecord.symbol == symbol)
        if closed_since is not None:
            stmt = stmt.where(PaperTradeRecord.closed_at >= closed_since)
        if order_by_opened_desc:
            stmt = stmt.order_by(PaperTradeRecord.opened_at.desc())
        if limit is not None:
            stmt = stmt.limit(limit)
        rows = (await session.execute(stmt)).scalars().all()
        return [
            ToolPaperTradeRecord(
                trade_id=getattr(r, "id", None),
                symbol=str(r.symbol),
                direction=str(r.direction),
                entry_price=getattr(r, "entry_price", None),
                exit_price=getattr(r, "exit_price", None),
                stop_loss=getattr(r, "stop_loss", None),
                take_profit=getattr(r, "take_profit", None),
                status=str(getattr(r, "status", "")),
                exit_reason=getattr(r, "exit_reason", None),
                pnl_pct=getattr(r, "pnl_pct", None),
                holding_hours=getattr(r, "holding_hours", None),
                opened_at=getattr(r, "opened_at", None),
                closed_at=getattr(r, "closed_at", None),
                analysis_id=getattr(r, "analysis_id", None),
            )
            for r in rows
        ]

    async def list_live_positions(
        self,
        *,
        symbol: Optional[str],
        status: Optional[str],
        opened_since: Optional[datetime],
        limit: Optional[int],
        order_by_opened_desc: bool = True,
        tx: object,
    ) -> list[ToolLivePositionRecord]:
        session: Any = tx
        stmt = select(Position).where(Position.is_paper.is_(False))
        if status is not None:
            stmt = stmt.where(Position.status == status)
        if symbol:
            stmt = stmt.where(Position.symbol == symbol)
        if opened_since is not None:
            stmt = stmt.where(Position.opened_at >= opened_since)
        if order_by_opened_desc:
            stmt = stmt.order_by(Position.opened_at.desc())
        if limit is not None:
            stmt = stmt.limit(limit)
        rows = (await session.execute(stmt)).scalars().all()
        return [
            ToolLivePositionRecord(
                position_id=getattr(r, "id", None),
                broker_ticket=getattr(r, "mt5_ticket", None),
                symbol=str(r.symbol),
                direction=str(r.direction),
                volume=getattr(r, "volume", None),
                entry_price=getattr(r, "entry_price", None),
                exit_price=getattr(r, "exit_price", None),
                sl=getattr(r, "sl", None),
                tp=getattr(r, "tp", None),
                status=str(getattr(r, "status", "")),
                close_reason=getattr(r, "close_reason", None),
                pnl=getattr(r, "pnl", None),
                opened_at=getattr(r, "opened_at", None),
                closed_at=getattr(r, "closed_at", None),
            )
            for r in rows
        ]

    async def list_trade_triggers_with_analysis(
        self,
        *,
        symbol: Optional[str],
        status: Optional[str],
        limit: int,
        tx: object,
    ) -> list[ToolTriggerWithAnalysis]:
        session: Any = tx
        stmt = select(TradeTrigger, AssetAnalysis).join(
            AssetAnalysis, TradeTrigger.asset_analysis_id == AssetAnalysis.id
        )
        if symbol:
            stmt = stmt.where(AssetAnalysis.symbol == symbol)
        if status is not None:
            stmt = stmt.where(TradeTrigger.status == status)
        stmt = stmt.order_by(TradeTrigger.created_at.desc()).limit(limit)
        results = (await session.execute(stmt)).all()
        return [
            ToolTriggerWithAnalysis(
                trigger_id=getattr(trigger, "id", None),
                trigger_type=str(trigger.trigger_type),
                status=str(trigger.status),
                condition_json=getattr(trigger, "condition_json", None),
                created_at=getattr(trigger, "created_at", None),
                analysis_id=getattr(analysis, "id", None),
                symbol=str(analysis.symbol),
                decision=str(analysis.decision),
                confidence=getattr(analysis, "confidence", None),
                invalidation_price=getattr(analysis, "invalidation_price", None),
            )
            for trigger, analysis in results
        ]

    async def get_latest_risk_state_since(
        self,
        *,
        since: datetime,
        tx: object,
    ) -> Optional[ToolRiskState]:
        session: Any = tx
        row = (
            await session.execute(
                select(RiskState).where(RiskState.date >= since).order_by(RiskState.date.desc()).limit(1)
            )
        ).scalar_one_or_none()
        if row is None:
            return None
        return ToolRiskState(
            trading_paused=bool(row.trading_paused),
            daily_pnl=float(row.daily_pnl or 0.0),
            current_drawdown=float(row.current_drawdown or 0.0),
        )

    async def count_recent_error_logs(
        self,
        *,
        since: datetime,
        categories: Sequence[str],
        limit: int,
        tx: object,
    ) -> int:
        session: Any = tx
        rows = (
            (
                await session.execute(
                    select(ActivityLog)
                    .where(ActivityLog.timestamp >= since)
                    .where(ActivityLog.category.in_(list(categories)))
                    .order_by(ActivityLog.timestamp.desc())
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )
        return len(rows)


__all__ = ["_ToolSubmissionMacroTradeQueryComponent", "_ToolSubmissionMacroTradeQueryMixin"]

_ToolSubmissionMacroTradeQueryMixin = _ToolSubmissionMacroTradeQueryComponent
