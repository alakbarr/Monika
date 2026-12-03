# ==============================================================================
# File: infrastructure/database/repositories/tool_trade_intel_repository_query.py
# ==============================================================================

"""Read/query mixin for `SqlAlchemyToolTradeIntelRepository` (PR R3.4 Slice C)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional, Sequence

from sqlalchemy import and_, case, desc, func, or_, select

from monika.domain.entities.order_status import OrderStatus

from monika.infrastructure.database.models import (
    ActivityLog,
    AssetAnalysis,
    ContextSpillBlob,
    DecisionReflection,
    FundamentalBrief,
    MarketChronicle,
    Order,
    OrderLog,
    PaperTradeRecord,
    Position,
    PriceOHLCV,
    TelegramConversation,
    TradeOutcome,
    TradeTrigger,
    UserJournalEntry,
    UserMarketIntel,
)


class _ToolTradeIntelQueryComponent:
    """Read-only SQLAlchemy queries backing `ToolTradeIntelStorePort`."""

    async def list_activity_logs(
        self,
        *,
        tx: object,
        limit: int = 10,
        categories: Optional[Sequence[str]] = None,
        search: Optional[str] = None,
    ) -> list[object]:
        session: Any = tx
        stmt = select(ActivityLog)
        if categories:
            cat_list = list(categories)
            if len(cat_list) == 1:
                stmt = stmt.where(ActivityLog.category == cat_list[0])
            else:
                stmt = stmt.where(ActivityLog.category.in_(cat_list))
        if search:
            stmt = stmt.where(ActivityLog.description.ilike(f"%{search}%"))
        stmt = stmt.order_by(desc(ActivityLog.timestamp)).limit(limit)
        return list((await session.execute(stmt)).scalars().all())

    async def list_open_positions(
        self,
        *,
        tx: object,
        broker_ticket: Optional[int] = None,
        symbol: Optional[str] = None,
        is_paper: Optional[bool] = None,
    ) -> list[object]:
        session: Any = tx
        stmt = select(Position).where(Position.status == "open")
        if is_paper is not None:
            stmt = stmt.where(Position.is_paper.is_(bool(is_paper)))
        if broker_ticket is not None:
            stmt = stmt.where(Position.mt5_ticket == broker_ticket)
        if symbol:
            stmt = stmt.where(Position.symbol == symbol)
        return list((await session.execute(stmt)).scalars().all())

    async def list_pending_paper_orders(
        self,
        *,
        tx: object,
        symbol: Optional[str] = None,
    ) -> list[dict[str, object]]:
        session: Any = tx
        active_statuses = (
            OrderStatus.PENDING_SUBMIT,
            OrderStatus.INTENT_COMMITTED,
            OrderStatus.SUBMITTED,
            OrderStatus.ACCEPTED,
            OrderStatus.PARTIALLY_FILLED,
        )
        stmt = (
            select(Order)
            .where(
                Order.status.in_(active_statuses),
                or_(Order.is_paper.is_(True), Order.is_paper.is_(None)),
            )
            .order_by(Order.created_at.desc())
        )
        if symbol:
            clean_sym = symbol.strip().upper().replace("/", "")
            stmt = stmt.where(Order.symbol == clean_sym)
        rows = (await session.execute(stmt)).scalars().all()
        return [
            {
                "ticket": r.mt5_ticket or r.id,
                "order_id": r.id,
                "symbol": str(r.symbol),
                "type": str(r.order_type or "").lower(),
                "direction": str(r.direction or "").lower(),
                "volume": float(r.requested_volume or 0.0),
                "price_open": float(r.requested_price or 0.0),
                "status": str(getattr(r.status, "value", r.status)),
                "mode": "paper",
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ]

    async def list_open_paper_trades(self, *, tx: object) -> list[object]:
        session: Any = tx
        stmt = select(PaperTradeRecord).where(PaperTradeRecord.status == "open")
        return list((await session.execute(stmt)).scalars().all())

    async def get_latest_price_close(self, *, tx: object, symbol: str) -> Optional[float]:
        session: Any = tx
        stmt = select(PriceOHLCV).where(PriceOHLCV.symbol == symbol).order_by(PriceOHLCV.timestamp.desc()).limit(1)
        last_bar = (await session.execute(stmt)).scalar_one_or_none()
        if last_bar is None:
            return None
        return float(last_bar.close)

    async def get_closed_paper_pnl_pct_sum(self, *, tx: object) -> Optional[float]:
        session: Any = tx
        stmt = select(func.sum(PaperTradeRecord.pnl_pct)).where(PaperTradeRecord.status == "closed")
        val = (await session.execute(stmt)).scalar_one_or_none()
        return float(val) if val is not None else None

    async def list_order_slippage_samples(
        self,
        *,
        tx: object,
        symbol: str,
        cutoff: datetime,
    ) -> list[float]:
        session: Any = tx
        if session is None or not hasattr(session, "execute"):
            return []
        stmt = select(Order.slippage_pips).where(
            Order.symbol == symbol,
            Order.slippage_pips.is_not(None),
            Order.created_at >= cutoff,
        )
        res = await session.execute(stmt)
        samples: list[float] = []
        for val in res.scalars().all():
            if isinstance(val, (int, float)):
                samples.append(float(val))
        return samples

    async def list_paper_trade_history(
        self,
        *,
        tx: object,
        status: Optional[str] = None,
        symbol: Optional[str] = None,
        opened_since: Optional[datetime] = None,
        limit: int = 10,
    ) -> list[object]:
        session: Any = tx
        query = select(PaperTradeRecord)
        if status and status.lower() != "all":
            query = query.where(PaperTradeRecord.status == status.lower())
        if symbol:
            query = query.where(PaperTradeRecord.symbol == symbol)
        if opened_since is not None:
            query = query.where(PaperTradeRecord.opened_at >= opened_since)
        query = query.order_by(desc(PaperTradeRecord.opened_at)).limit(limit)
        return list((await session.execute(query)).scalars().all())

    async def list_position_history(
        self,
        *,
        tx: object,
        status: Optional[str] = None,
        is_paper: Optional[bool] = None,
        symbol: Optional[str] = None,
        opened_since: Optional[datetime] = None,
        closed_since: Optional[datetime] = None,
        order_by_closed: bool = False,
        limit: Optional[int] = None,
    ) -> list[object]:
        session: Any = tx
        query = select(Position)
        if status and status.lower() != "all":
            query = query.where(Position.status == status.lower())
        if is_paper is not None:
            query = query.where(Position.is_paper.is_(is_paper))
        if symbol:
            query = query.where(Position.symbol == symbol)
        if opened_since is not None:
            query = query.where(Position.opened_at >= opened_since)
        if closed_since is not None:
            query = query.where(Position.closed_at >= closed_since)
        if order_by_closed:
            query = query.order_by(Position.closed_at.desc())
        elif opened_since is not None or limit is not None:
            query = query.order_by(desc(Position.opened_at))
        if limit is not None:
            query = query.limit(limit)
        return list((await session.execute(query)).scalars().all())

    async def list_closed_paper_trades(
        self,
        *,
        tx: object,
        symbol: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> list[object]:
        session: Any = tx
        stmt = select(PaperTradeRecord).where(PaperTradeRecord.status == "closed")
        if symbol:
            stmt = stmt.where(PaperTradeRecord.symbol == symbol)
        if limit is not None:
            stmt = stmt.order_by(PaperTradeRecord.closed_at.desc()).limit(limit)
        return list((await session.execute(stmt)).scalars().all())

    async def get_latest_paper_trade(self, *, tx: object) -> Optional[object]:
        session: Any = tx
        stmt = select(PaperTradeRecord).order_by(PaperTradeRecord.id.desc()).limit(1)
        return (await session.execute(stmt)).scalar_one_or_none()

    async def get_paper_trade_by_id(self, *, tx: object, trade_id: int) -> Optional[object]:
        session: Any = tx
        stmt = select(PaperTradeRecord).where(PaperTradeRecord.id == trade_id)
        return (await session.execute(stmt)).scalar_one_or_none()

    async def get_position_by_id_or_ticket(
        self,
        *,
        tx: object,
        trade_id: int,
        is_paper: Optional[bool] = None,
    ) -> Optional[object]:
        session: Any = tx
        stmt = select(Position).where((Position.id == trade_id) | (Position.mt5_ticket == trade_id))
        if is_paper is not None:
            stmt = stmt.where(Position.is_paper.is_(bool(is_paper)))
        return (await session.execute(stmt)).scalar_one_or_none()

    async def aggregate_closed_position_pnl(
        self,
        *,
        tx: object,
        is_paper: bool,
        closed_since: datetime,
    ) -> tuple[float, int, int]:
        session: Any = tx
        stmt = select(
            func.coalesce(func.sum(Position.pnl), 0.0),
            func.count(Position.id),
            func.coalesce(func.sum(case((Position.pnl > 0, 1), else_=0)), 0),
        ).where(
            Position.status == "closed",
            Position.is_paper.is_(is_paper),
            Position.closed_at >= closed_since,
        )
        res = (await session.execute(stmt)).one()
        total_pnl, total_trades, win_trades = res
        return (float(total_pnl or 0.0), int(total_trades or 0), int(win_trades or 0))

    async def count_unreconciled_closed_positions(
        self,
        *,
        tx: object,
        is_paper: bool,
        closed_since: datetime,
    ) -> int:
        session: Any = tx
        stmt = select(func.count(Position.id)).where(
            Position.status == "closed",
            Position.is_paper.is_(is_paper),
            Position.closed_at >= closed_since,
            Position.pnl.is_(None),
        )
        val = await session.scalar(stmt)
        return int(val or 0)

    async def list_trade_outcomes_by_position_ids(
        self,
        *,
        tx: object,
        position_ids: Sequence[int],
    ) -> list[object]:
        clean_ids = [int(pid) for pid in position_ids if isinstance(pid, int) and not isinstance(pid, bool)]
        if not clean_ids:
            return []
        session: Any = tx
        stmt = select(TradeOutcome).where(TradeOutcome.position_id.in_(clean_ids))
        return list((await session.execute(stmt)).scalars().all())

    async def list_paper_positions_by_analysis_ids(
        self,
        *,
        tx: object,
        analysis_ids: Sequence[int],
    ) -> list[object]:
        clean_ids = [int(aid) for aid in analysis_ids if isinstance(aid, int) and not isinstance(aid, bool)]
        if not clean_ids:
            return []
        session: Any = tx
        stmt = select(Position).where(Position.is_paper.is_(True), Position.analysis_id.in_(clean_ids))
        return list((await session.execute(stmt)).scalars().all())

    async def list_forward_ohlcv_bars(
        self,
        *,
        tx: object,
        symbol: str,
        timeframe: str,
        after_ts: datetime,
        limit: int = 24,
    ) -> list[object]:
        session: Any = tx
        stmt = (
            select(PriceOHLCV)
            .where(PriceOHLCV.symbol == symbol, PriceOHLCV.timeframe == timeframe, PriceOHLCV.timestamp > after_ts)
            .order_by(PriceOHLCV.timestamp.asc())
            .limit(limit)
        )
        return list((await session.execute(stmt)).scalars().all())

    async def list_closed_trade_outcomes(
        self,
        *,
        tx: object,
        cutoff: datetime,
        symbol: Optional[str] = None,
    ) -> list[object]:
        session: Any = tx
        stmt = select(TradeOutcome).where(and_(TradeOutcome.closed_at.is_not(None), TradeOutcome.closed_at >= cutoff))
        if symbol:
            stmt = stmt.where(TradeOutcome.symbol == symbol)
        return list((await session.execute(stmt)).scalars().all())

    async def list_closed_positions_since(
        self,
        *,
        tx: object,
        cutoff: datetime,
        symbol: Optional[str] = None,
        is_paper: Optional[bool] = False,
    ) -> list[object]:
        session: Any = tx
        stmt = select(Position).where(
            and_(Position.status == "closed", Position.closed_at.is_not(None), Position.closed_at >= cutoff)
        )
        if is_paper is not None:
            stmt = stmt.where(Position.is_paper.is_(bool(is_paper)))
        if symbol:
            stmt = stmt.where(Position.symbol == symbol)
        return list((await session.execute(stmt)).scalars().all())

    async def list_order_logs_since(
        self,
        *,
        tx: object,
        cutoff: datetime,
        symbol: Optional[str] = None,
    ) -> list[object]:
        session: Any = tx
        stmt = select(OrderLog).where(OrderLog.timestamp >= cutoff)
        if symbol:
            stmt = stmt.where(OrderLog.symbol == symbol)
        return list((await session.execute(stmt.order_by(OrderLog.timestamp.desc()))).scalars().all())

    async def list_rejected_order_logs(
        self,
        *,
        tx: object,
        cutoff: datetime,
        limit: int,
        symbol: Optional[str] = None,
    ) -> list[object]:
        session: Any = tx
        stmt = (
            select(OrderLog)
            .where(
                OrderLog.timestamp >= cutoff,
                or_(
                    OrderLog.approved_by.is_(None),
                    OrderLog.approved_by != "risk_gate",
                    OrderLog.result.ilike("%reject%"),
                    OrderLog.result.ilike("%failed%"),
                    OrderLog.result.ilike("%breach%"),
                ),
            )
            .order_by(desc(OrderLog.timestamp))
            .limit(limit)
        )
        if symbol:
            stmt = stmt.where(OrderLog.symbol == symbol)
        return list((await session.execute(stmt)).scalars().all())

    async def list_active_market_intelligence(
        self,
        *,
        tx: object,
        now_utc: datetime,
    ) -> list[object]:
        session: Any = tx
        stmt = (
            select(UserMarketIntel)
            .where(UserMarketIntel.is_active.is_(True))
            .where(or_(UserMarketIntel.expires_at.is_(None), UserMarketIntel.expires_at >= now_utc))
            .order_by(UserMarketIntel.created_at.desc())
        )
        return list((await session.execute(stmt)).scalars().all())

    async def list_debate_analyses_since(
        self,
        *,
        tx: object,
        cutoff: datetime,
        symbol: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> list[object]:
        session: Any = tx
        stmt = (
            select(AssetAnalysis)
            .where(AssetAnalysis.generated_at >= cutoff)
            .where(AssetAnalysis.debate_verdict.isnot(None))
        )
        if symbol:
            stmt = stmt.where(AssetAnalysis.symbol == symbol)
        stmt = stmt.order_by(desc(AssetAnalysis.generated_at))
        if limit is not None:
            stmt = stmt.limit(limit)
        return list((await session.execute(stmt)).scalars().all())

    async def list_market_chronicles(
        self,
        *,
        tx: object,
        limit: int,
        start_dt: Optional[datetime] = None,
        end_dt: Optional[datetime] = None,
        category: Optional[str] = None,
    ) -> list[object]:
        session: Any = tx
        stmt = select(MarketChronicle).order_by(desc(MarketChronicle.event_date))
        if start_dt is not None and end_dt is not None:
            stmt = stmt.where(MarketChronicle.event_date >= start_dt).where(MarketChronicle.event_date <= end_dt)
        if category:
            stmt = stmt.where(MarketChronicle.category.ilike(f"%{category}%"))
        stmt = stmt.limit(limit)
        return list((await session.execute(stmt)).scalars().all())

    async def list_pending_decision_reflections(
        self,
        *,
        tx: object,
        since: datetime,
        limit: int = 20,
    ) -> list[object]:
        session: Any = tx
        stmt = (
            select(DecisionReflection)
            .where(DecisionReflection.status == "pending")
            .where(DecisionReflection.created_at >= since)
            .limit(limit)
        )
        return list((await session.execute(stmt)).scalars().all())

    async def get_latest_decision_reflection(
        self,
        *,
        tx: object,
        symbol: str,
        analysis_id: Optional[int] = None,
    ) -> Optional[object]:
        session: Any = tx
        conds: list[Any] = [DecisionReflection.symbol == symbol]
        if analysis_id is not None:
            conds.append(DecisionReflection.analysis_id == analysis_id)
        stmt = select(DecisionReflection).where(or_(*conds)).order_by(desc(DecisionReflection.created_at)).limit(1)
        return (await session.execute(stmt)).scalar_one_or_none()

    async def get_asset_analysis_by_id(self, *, tx: object, analysis_id: object) -> Optional[object]:
        session: Any = tx
        stmt = select(AssetAnalysis).where(AssetAnalysis.id == analysis_id)
        return (await session.execute(stmt)).scalar_one_or_none()

    async def list_asset_analyses(
        self,
        *,
        tx: object,
        symbol: Optional[str] = None,
        before_dt: Optional[datetime] = None,
        since_dt: Optional[datetime] = None,
        limit: int = 1,
    ) -> list[object]:
        session: Any = tx
        stmt = select(AssetAnalysis)
        if symbol:
            stmt = stmt.where(AssetAnalysis.symbol == symbol)
        if before_dt is not None:
            stmt = stmt.where(AssetAnalysis.generated_at <= before_dt)
        if since_dt is not None:
            stmt = stmt.where(AssetAnalysis.generated_at >= since_dt)
        stmt = stmt.order_by(desc(AssetAnalysis.generated_at)).limit(limit)
        return list((await session.execute(stmt)).scalars().all())

    async def list_signal_performance_pairs(
        self,
        *,
        tx: object,
        cutoff: datetime,
        min_confidence: float,
        max_confidence: float,
        outcome: str,
        symbol: Optional[str] = None,
        limit: int = 20,
    ) -> list[tuple[object, Optional[object]]]:
        session: Any = tx
        stmt = (
            select(AssetAnalysis, PaperTradeRecord)
            .outerjoin(PaperTradeRecord, PaperTradeRecord.analysis_id == AssetAnalysis.id)
            .where(AssetAnalysis.generated_at >= cutoff)
            .where(AssetAnalysis.confidence >= min_confidence)
            .where(AssetAnalysis.confidence <= max_confidence)
        )
        if symbol:
            stmt = stmt.where(AssetAnalysis.symbol == symbol)
        if outcome == "win":
            stmt = stmt.where(PaperTradeRecord.pnl_pct > 0)
        elif outcome == "loss":
            stmt = stmt.where(PaperTradeRecord.pnl_pct <= 0)
        rows = (await session.execute(stmt.order_by(desc(AssetAnalysis.generated_at)).limit(limit))).all()
        return [(row[0], row[1]) for row in rows]

    async def list_active_trade_triggers(
        self,
        *,
        tx: object,
        symbol: Optional[str] = None,
        limit: int = 20,
    ) -> list[tuple[object, Optional[object]]]:
        session: Any = tx
        query = (
            select(TradeTrigger, AssetAnalysis)
            .outerjoin(AssetAnalysis, TradeTrigger.asset_analysis_id == AssetAnalysis.id)
            .where(TradeTrigger.status == "pending")
        )
        if symbol:
            query = query.where(or_(AssetAnalysis.symbol == symbol, TradeTrigger.condition_json.like(f"%{symbol}%")))
        query = query.order_by(desc(TradeTrigger.created_at)).limit(limit)
        rows = (await session.execute(query)).all()
        return [(row[0], row[1]) for row in rows]

    async def list_recent_conversations(
        self,
        *,
        tx: object,
        limit: int = 10,
    ) -> list[object]:
        session: Any = tx
        stmt = select(TelegramConversation).order_by(desc(TelegramConversation.timestamp)).limit(limit)
        return list((await session.execute(stmt)).scalars().all())

    async def get_latest_fundamental_brief(self, *, tx: object) -> Optional[object]:
        session: Any = tx
        stmt = select(FundamentalBrief).order_by(desc(FundamentalBrief.generated_at)).limit(1)
        return (await session.execute(stmt)).scalar_one_or_none()

    async def export_named_dataset_rows(
        self,
        *,
        tx: object,
        table_name: str,
        limit: int = 2000,
    ) -> list[dict[str, object]]:
        session: Any = tx
        model_map: dict[str, Any] = {
            "paper_trades": PaperTradeRecord,
            "asset_analyses": AssetAnalysis,
            "chronicle": MarketChronicle,
        }
        target_model = model_map.get(table_name, PaperTradeRecord)
        rows = (await session.execute(select(target_model).limit(limit))).scalars().all()
        data: list[dict[str, object]] = []
        for row in rows:
            item = dict(row.__dict__)
            item.pop("_sa_instance_state", None)
            data.append(item)
        return data

    async def list_journal_entries(
        self,
        *,
        tx: object,
        symbol: Optional[str] = None,
        sentiment_tag: Optional[str] = None,
        limit: int = 20,
    ) -> list[object]:
        session: Any = tx
        query = select(UserJournalEntry)
        if symbol:
            query = query.where(UserJournalEntry.symbol == symbol)
        if sentiment_tag:
            query = query.where(UserJournalEntry.sentiment_tag == sentiment_tag)
        query = query.order_by(desc(UserJournalEntry.timestamp)).limit(limit)
        return list((await session.execute(query)).scalars().all())

    async def get_spilled_blob_payload(self, *, tx: object, blob_id: str) -> Optional[str]:
        from monika.infrastructure.database.safe_ops import isolated_savepoint

        session: Any = tx
        stmt = select(ContextSpillBlob.payload_text).where(ContextSpillBlob.blob_id == blob_id)
        async with isolated_savepoint(session):
            res = await session.execute(stmt)
            content = res.scalar_one_or_none()
        if content is None:
            return None
        return content if isinstance(content, str) else str(content)


_ToolTradeIntelQueryMixin = _ToolTradeIntelQueryComponent
