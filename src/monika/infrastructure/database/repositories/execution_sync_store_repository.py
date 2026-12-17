# ==============================================================================
# File: infrastructure/database/repositories/execution_sync_store_repository.py
# ==============================================================================

"""Concrete SQLAlchemy implementation of `ExecutionSyncStorePort` (PR R3.2 Wave A)."""

from __future__ import annotations

from datetime import datetime
import logging
from typing import Any, Mapping, Optional, Sequence

from sqlalchemy import func, select

from monika.domain.ports.execution_store_port import (
    ExecutionSyncStorePort,
    OrderRecordView,
    PaperTradeRecordView,
    PositionRecordView,
    RelatedAnalysisSummary,
)
from monika.infrastructure.database.models import (
    ActivityLog,
    AssetAnalysis,
    Order,
    OrderLog,
    OrderStatus,
    PaperTradeRecord,
    Position,
    PriceOHLCV,
    SystemConfig,
    TradeOutcome,
)
from monika.infrastructure.database.repositories.position_repository import PositionRepository


class SqlAlchemyExecutionSyncStoreRepository(ExecutionSyncStorePort):
    """Concrete SQLAlchemy repository backing ExecutionSyncStorePort."""

    async def get_position_by_ticket(
        self, broker_ticket: int, *, tx: Optional[object] = None
    ) -> Optional[PositionRecordView]:
        session: Any = tx
        if session is None:
            return None
        row = (await session.execute(select(Position).where(Position.mt5_ticket == broker_ticket))).scalar_one_or_none()
        return row

    async def list_open_positions(
        self,
        *,
        symbol: Optional[str] = None,
        broker_ticket_or_id: Optional[int] = None,
        is_paper: Optional[bool] = None,
        tx: Optional[object] = None,
    ) -> list[PositionRecordView]:
        session: Any = tx
        if session is None:
            return []
        stmt = select(Position).where(Position.status == "open")
        if is_paper is not None:
            stmt = stmt.where(Position.is_paper.is_(bool(is_paper)))
        if symbol:
            stmt = stmt.where(Position.symbol == symbol.strip().upper())
        if broker_ticket_or_id is not None:
            stmt = stmt.where((Position.mt5_ticket == broker_ticket_or_id) | (Position.id == broker_ticket_or_id))
        rows = (await session.execute(stmt)).scalars().all()
        return list(rows)

    async def update_position_volume_by_ticket(
        self,
        broker_ticket: int,
        *,
        volume: float,
        status: Optional[str] = None,
        tx: Optional[object] = None,
    ) -> None:
        session: Any = tx
        if session is None:
            return
        pos_repo = PositionRepository(session)
        await pos_repo.update_volume(ticket=broker_ticket, volume=volume, status=status)

    async def get_open_paper_trade_by_analysis(
        self, analysis_id: int, *, tx: Optional[object] = None
    ) -> Optional[PaperTradeRecordView]:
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

    async def list_open_paper_trades(self, *, tx: Optional[object] = None) -> list[PaperTradeRecordView]:
        session: Any = tx
        if session is None:
            return []
        rows = (
            (await session.execute(select(PaperTradeRecord).where(PaperTradeRecord.status == "open"))).scalars().all()
        )
        return list(rows)

    async def get_latest_price_close(
        self,
        symbol: str,
        *,
        timeframe: Optional[str] = None,
        as_of: Optional[datetime] = None,
        tx: Optional[object] = None,
    ) -> Optional[float]:
        session: Any = tx
        if session is None:
            return None
        stmt = select(PriceOHLCV).where(PriceOHLCV.symbol == symbol)
        if timeframe:
            stmt = stmt.where(PriceOHLCV.timeframe == timeframe)
        if as_of is not None:
            stmt = stmt.where(PriceOHLCV.timestamp <= as_of)
        row = (await session.execute(stmt.order_by(PriceOHLCV.timestamp.desc()).limit(1))).scalar_one_or_none()
        if row is None or row.close is None:
            return None
        return float(row.close)

    def add_order_log(
        self,
        *,
        action: str,
        symbol: str,
        params_json: str,
        requested_by: str,
        approved_by: str,
        result_json: str,
        tx: Optional[object] = None,
    ) -> None:
        session: Any = tx
        if session is None:
            return
        session.add(
            OrderLog(
                action=action,
                symbol=symbol,
                params_json=params_json,
                requested_by=requested_by,
                approved_by=approved_by,
                result=result_json,
            )
        )

    def add_activity_log(
        self,
        *,
        category: str,
        description: str,
        actor: str,
        related_id: Optional[int] = None,
        tx: Optional[object] = None,
    ) -> None:
        session: Any = tx
        if session is None:
            return
        kwargs: dict[str, Any] = {
            "category": category,
            "description": description,
            "actor": actor,
        }
        if related_id is not None:
            kwargs["related_id"] = related_id
        session.add(ActivityLog(**kwargs))

    async def clear_pause_and_kill_configs(self, keys: Sequence[str], *, tx: Optional[object] = None) -> None:
        session: Any = tx
        if session is None:
            return
        for key in keys:
            cfg = (await session.execute(select(SystemConfig).where(SystemConfig.key == key))).scalar_one_or_none()
            if cfg is not None:
                cfg.value = "false"

    async def find_latest_related_analysis(
        self,
        symbol: str,
        *,
        opened_at: datetime,
        tx: Optional[object] = None,
    ) -> Optional[RelatedAnalysisSummary]:
        session: Any = tx
        if session is None:
            return None
        row = (
            await session.execute(
                select(AssetAnalysis)
                .where(AssetAnalysis.symbol == symbol)
                .where(AssetAnalysis.generated_at <= opened_at)
                .where(AssetAnalysis.decision.in_(["buy", "sell"]))
                .order_by(AssetAnalysis.generated_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if row is None or row.id is None:
            return None
        return RelatedAnalysisSummary(
            analysis_id=int(row.id),
            confluence_score=int(row.confluence_score) if row.confluence_score is not None else None,
            priced_in_score=int(row.priced_in_score) if row.priced_in_score is not None else None,
            confidence=float(row.confidence) if row.confidence is not None else None,
            was_debate_modified=bool(getattr(row, "was_debate_modified", False)),
            decision_source=getattr(row, "decision_source", None),
        )

    def add_trade_outcome(self, fields: Mapping[str, object], *, tx: Optional[object] = None) -> None:
        session: Any = tx
        if session is None:
            return
        session.add(TradeOutcome(**dict(fields)))

    async def count_today_sl_hits(self, *, today_start: datetime, tx: Optional[object] = None) -> int:
        session: Any = tx
        if session is None:
            return 0
        paper_sl = (
            await session.execute(
                select(func.count(PaperTradeRecord.id))
                .where(PaperTradeRecord.closed_at >= today_start)
                .where(PaperTradeRecord.exit_reason == "sl_hit")
            )
        ).scalar_one_or_none() or 0
        live_sl = (
            await session.execute(
                select(func.count(TradeOutcome.id))
                .where(TradeOutcome.closed_at >= today_start)
                .where(TradeOutcome.exit_reason == "sl_hit")
            )
        ).scalar_one_or_none() or 0
        return int(paper_sl) + int(live_sl)

    async def list_inflight_orders(self, *, tx: Optional[object] = None) -> list[OrderRecordView]:
        session: Any = tx
        if session is None:
            return []
        rows = (
            (
                await session.execute(
                    select(Order).where(Order.status.in_([OrderStatus.INTENT_COMMITTED, OrderStatus.SUBMITTED]))
                )
            )
            .scalars()
            .all()
        )
        return list(rows)

    async def ensure_reconciled_position(
        self,
        fields: Mapping[str, object],
        *,
        broker_ticket: object,
        tx: Optional[object] = None,
    ) -> bool:
        session: Any = tx
        if session is None:
            return False
        from monika.infrastructure.database.safe_ops import isolated_savepoint

        existing_pos = None
        try:
            async with isolated_savepoint(session):
                pos_res = await session.execute(select(Position).where(Position.mt5_ticket == broker_ticket))
                existing_pos = pos_res.scalar_one_or_none() if hasattr(pos_res, "scalar_one_or_none") else None
        except Exception:
            existing_pos = None
        if existing_pos is not None:
            return False
        try:
            async with isolated_savepoint(session):
                session.add(Position(**dict(fields)))
                await session.flush()
        except Exception as exc:
            logging.getLogger(__name__).debug("Savepoint reconciled position insert skipped: %s", exc)
        return True

    async def cancel_pending_orders_on_kill(
        self,
        *,
        reason: str,
        is_paper: Optional[bool] = None,
        tx: Optional[object] = None,
    ) -> int:
        from monika.infrastructure.database.models import Order, OrderStatus

        session: Any = tx
        if session is None:
            return 0
        stmt = select(Order).where(
            Order.status.in_(
                (
                    OrderStatus.PENDING_SUBMIT,
                    OrderStatus.INTENT_COMMITTED,
                    OrderStatus.SUBMITTED,
                    OrderStatus.ACCEPTED,
                )
            )
        )
        if is_paper is not None:
            stmt = stmt.where(Order.is_paper == is_paper)
        rows = (await session.execute(stmt)).scalars().all()
        cancelled = 0
        for row in rows:
            evt = row.transition_to(OrderStatus.CANCELLED, reason=f"KillSwitch Cancel-Before-Flatten: {reason}")
            session.add(evt)
            cancelled += 1
        return cancelled


__all__ = ["SqlAlchemyExecutionSyncStoreRepository"]
