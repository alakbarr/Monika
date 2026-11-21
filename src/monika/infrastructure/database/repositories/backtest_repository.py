"""SQLAlchemy implementation of BacktestDataPort."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Collection, Dict, List, Optional, Sequence

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from monika.domain.ports.backtest_port import BacktestDataPort, BacktestRunRecord, BacktestTradeRecord
from monika.infrastructure.database.models import (
    AssetAnalysis,
    BacktestRun,
    BacktestTrade,
    PaperTradeRecord,
    PriceOHLCV,
)


class SqlAlchemyBacktestDataRepository(BacktestDataPort):
    """Concrete SQLAlchemy repository for backtest OHLCV, replay analyses, and persistence."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_ohlcv_bars(
        self,
        symbols: Collection[str],
        timeframe: str,
        *,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        as_of: Optional[datetime] = None,
        limit: Optional[int] = None,
        ascending: bool = True,
        use_canonical_ts: bool = False,
    ) -> List[Dict[str, Any]]:
        sym_list = [s for s in symbols if s]
        stmt = select(PriceOHLCV).where(PriceOHLCV.timeframe == timeframe.upper())
        if len(sym_list) == 1:
            stmt = stmt.where(PriceOHLCV.symbol == sym_list[0])
        elif len(sym_list) > 1:
            stmt = stmt.where(PriceOHLCV.symbol.in_(sym_list))

        if use_canonical_ts:
            if start_date is not None:
                stmt = stmt.where(
                    (PriceOHLCV.canonical_timestamp >= start_date)
                    | (PriceOHLCV.canonical_timestamp.is_(None) & (PriceOHLCV.timestamp >= start_date))
                )
            if end_date is not None:
                stmt = stmt.where(
                    (PriceOHLCV.canonical_timestamp <= end_date)
                    | (PriceOHLCV.canonical_timestamp.is_(None) & (PriceOHLCV.timestamp <= end_date))
                )
            if as_of is not None:
                stmt = stmt.where(
                    (PriceOHLCV.canonical_timestamp <= as_of)
                    | (PriceOHLCV.canonical_timestamp.is_(None) & (PriceOHLCV.timestamp <= as_of))
                )
            if ascending:
                stmt = stmt.order_by(PriceOHLCV.canonical_timestamp.asc().nulls_last(), PriceOHLCV.timestamp.asc())
            else:
                stmt = stmt.order_by(PriceOHLCV.canonical_timestamp.desc().nulls_last(), PriceOHLCV.timestamp.desc())
        else:
            if start_date is not None:
                stmt = stmt.where(PriceOHLCV.timestamp >= start_date)
            if end_date is not None:
                stmt = stmt.where(PriceOHLCV.timestamp <= end_date)
            if as_of is not None:
                stmt = stmt.where(PriceOHLCV.timestamp <= as_of)
            if ascending:
                stmt = stmt.order_by(PriceOHLCV.symbol.asc(), PriceOHLCV.timestamp.asc())
            else:
                stmt = stmt.order_by(PriceOHLCV.timestamp.desc())

        if limit is not None:
            stmt = stmt.limit(limit)

        rows = (await self._session.execute(stmt)).scalars().all()
        return [
            {
                "symbol": getattr(r, "symbol", None),
                "timeframe": getattr(r, "timeframe", None),
                "timestamp": getattr(r, "timestamp", None),
                "canonical_timestamp": getattr(r, "canonical_timestamp", None),
                "open": getattr(r, "open", None),
                "high": getattr(r, "high", None),
                "low": getattr(r, "low", None),
                "close": getattr(r, "close", None),
                "volume": getattr(r, "volume", 0.0),
            }
            for r in rows
        ]

    async def get_closed_paper_trades(
        self,
        since: datetime,
        as_of: datetime,
    ) -> List[Dict[str, Any]]:
        stmt = (
            select(PaperTradeRecord)
            .where(PaperTradeRecord.status == "closed")
            .where(PaperTradeRecord.closed_at >= since)
            .where(PaperTradeRecord.closed_at <= as_of)
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [
            {
                "symbol": getattr(r, "symbol", None),
                "slippage_applied": getattr(r, "slippage_applied", None),
                "slippage_pips": getattr(r, "slippage_pips", None),
                "spread_pips": getattr(r, "spread_pips", None),
            }
            for r in rows
        ]

    async def get_replay_analyses(
        self,
        start_date: datetime,
        end_date: datetime,
        *,
        symbols: Optional[Sequence[str]] = None,
        strategies: Optional[Sequence[str]] = None,
    ) -> List[Dict[str, Any]]:
        stmt = (
            select(AssetAnalysis)
            .where(AssetAnalysis.generated_at >= start_date)
            .where(AssetAnalysis.generated_at < end_date)
            .where(AssetAnalysis.decision.in_(["buy", "sell"]))
        )
        if symbols:
            stmt = stmt.where(AssetAnalysis.symbol.in_(list(symbols)))
        if strategies:
            strat_list = list(strategies)
            stmt = stmt.where(
                or_(
                    AssetAnalysis.source_strategy_id.in_(strat_list),
                    AssetAnalysis.decision_source.in_(strat_list),
                )
            )
        rows = (await self._session.execute(stmt.order_by(AssetAnalysis.generated_at))).scalars().all()
        return [
            {
                "id": getattr(r, "id", None),
                "symbol": getattr(r, "symbol", None),
                "decision": getattr(r, "decision", None),
                "generated_at": getattr(r, "generated_at", None),
                "price_at_analysis": getattr(r, "price_at_analysis", None),
                "entry_price": getattr(r, "entry_price", None),
                "stop_loss": getattr(r, "stop_loss", None),
                "take_profit": getattr(r, "take_profit", None),
                "confluence_score": getattr(r, "confluence_score", None),
                "confidence": getattr(r, "confidence", None),
                "rationale": getattr(r, "rationale", None),
                "entry_zone": getattr(r, "entry_zone", None),
                "decision_source": getattr(r, "decision_source", None),
                "source_strategy_id": getattr(r, "source_strategy_id", None),
                "executed_lots": getattr(r, "executed_lots", None),
            }
            for r in rows
        ]

    async def create_backtest_run(self, run_record: BacktestRunRecord) -> int:
        allowed = {c.name for c in BacktestRun.__table__.columns if c.name != "id"}
        payload = {k: getattr(run_record, k) for k in allowed if hasattr(run_record, k)}
        orm_run = BacktestRun(**payload)
        self._session.add(orm_run)
        await self._session.flush()
        await self._session.commit()
        run_record.id = orm_run.id
        return int(orm_run.id or 0)

    async def save_backtest_run_and_trades(
        self, run_record: BacktestRunRecord, trades: Sequence[BacktestTradeRecord]
    ) -> None:
        run_cols = {c.name for c in BacktestRun.__table__.columns if c.name != "id"}
        if run_record.id is not None:
            orm_run = await self._session.get(BacktestRun, run_record.id)
            if orm_run is not None:
                for k in run_cols:
                    if hasattr(run_record, k):
                        setattr(orm_run, k, getattr(run_record, k))
        else:
            payload = {k: getattr(run_record, k) for k in run_cols if hasattr(run_record, k)}
            orm_run = BacktestRun(**payload)
            self._session.add(orm_run)
            await self._session.flush()
            run_record.id = orm_run.id

        trade_cols = {c.name for c in BacktestTrade.__table__.columns if c.name != "id"}
        for t in trades:
            t.run_id = run_record.id
            t_payload = {k: getattr(t, k) for k in trade_cols if hasattr(t, k)}
            self._session.add(BacktestTrade(**t_payload))
        await self._session.commit()

    async def query_point_in_time_records(
        self,
        model_cls: Any,
        start_win: datetime,
        effective_cutoff: datetime,
        symbol: Optional[str] = None,
    ) -> List[Any]:
        ts_col = (
            getattr(model_cls, "timestamp", None)
            or getattr(model_cls, "generated_at", None)
            or getattr(model_cls, "release_date", None)
        )
        if ts_col is None:
            return []
        stmt = select(model_cls).where(ts_col >= start_win).where(ts_col < effective_cutoff)
        if symbol and hasattr(model_cls, "symbol"):
            stmt = stmt.where(model_cls.symbol == symbol)
        stmt = stmt.order_by(ts_col.desc())
        return list((await self._session.execute(stmt)).scalars().all())
