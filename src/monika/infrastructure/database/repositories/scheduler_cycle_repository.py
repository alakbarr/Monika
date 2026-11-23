# ==============================================================================
# File: infrastructure/database/repositories/scheduler_cycle_repository.py
# ==============================================================================

"""SQLAlchemy implementation of SchedulerCycleStorePort."""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any, AsyncContextManager, Mapping, Optional

from sqlalchemy import func, or_, select

from monika.domain.ports.scheduler_cycle_store_port import SchedulerCycleStorePort
from monika.infrastructure.database import backup as backup_mod
from monika.infrastructure.database import cleanup as cleanup_mod
from monika.infrastructure.database import cost_tracker as cost_tracker_mod
from monika.infrastructure.database import db as db_mod
from monika.infrastructure.database.event_store import TradingEventStore
from monika.infrastructure.database.models import (
    ActivityLog,
    AssetAnalysis,
    CyclePerformance,
    EconomicCalendar,
    FundamentalBrief,
    PaperTradeRecord,
    Position,
    PriceOHLCV,
    SystemConfig,
    TechnicalIndicator,
    TradeOutcome,
    UserMarketIntel,
    VIXData,
)


class SqlAlchemySchedulerCycleRepository(SchedulerCycleStorePort):
    """Concrete SQLAlchemy store backing CycleScheduler & GraphCycleScheduler."""

    def open_tx(self, *, read_only: bool = False) -> AsyncContextManager[object]:
        if read_only:
            return db_mod.get_session(read_only=True)
        return db_mod.get_session()

    async def commit_tx(self, *, tx: object) -> None:
        session: Any = tx
        await session.commit()

    def add_activity_log(
        self,
        *,
        category: str,
        description: str,
        actor: str,
        tx: object,
    ) -> None:
        session: Any = tx
        session.add(ActivityLog(category=category, description=description, actor=actor))

    async def is_budget_paused(
        self,
        *,
        settings: Mapping[str, object],
        force_recheck: bool = True,
        tx: object,
    ) -> bool:
        session: Any = tx
        cfg = settings if isinstance(settings, dict) else dict(settings)
        return bool(
            await cost_tracker_mod.CostTracker.is_budget_paused(session, settings=cfg, force_recheck=force_recheck)
        )

    async def get_rolling_7day_cost(self, *, tx: object) -> dict[str, object]:
        session: Any = tx
        res = await cost_tracker_mod.CostTracker.get_rolling_7day_cost(session)
        return dict(res) if isinstance(res, Mapping) else {}

    async def log_cycle_cost(
        self,
        *,
        stage1_in: int,
        stage1_out: int,
        stage2_in: int,
        stage2_out: int,
        settings: Mapping[str, object],
        cycle_id: Optional[str],
        tx: object,
    ) -> float:
        session: Any = tx
        cfg = settings if isinstance(settings, dict) else dict(settings)
        return float(
            await cost_tracker_mod.CostTracker.log_cycle_cost(
                session,
                stage1_in,
                stage1_out,
                stage2_in,
                stage2_out,
                settings=cfg,
                cycle_id=cycle_id,
            )
        )

    async def emit_trading_event(
        self,
        *,
        event_type: str,
        payload: Mapping[str, object],
        correlation_id: str,
        actor: str,
        tx: object,
    ) -> None:
        session: Any = tx
        await TradingEventStore.emit(
            session=session,
            event_type=event_type,
            payload=dict(payload),
            correlation_id=correlation_id,
            actor=actor,
        )

    async def get_system_config_row(self, *, key: str, tx: object) -> Optional[object]:
        session: Any = tx
        return (await session.execute(select(SystemConfig).where(SystemConfig.key == key))).scalar_one_or_none()

    async def get_system_config_value(self, *, key: str, tx: object) -> Optional[str]:
        row: Any = await self.get_system_config_row(key=key, tx=tx)
        if row is not None and row.value is not None:
            return str(row.value)
        return None

    async def upsert_system_config(
        self,
        *,
        key: str,
        value: str,
        tx: object,
        commit: bool = True,
    ) -> None:
        session: Any = tx
        existing: Any = await self.get_system_config_row(key=key, tx=tx)
        if existing is not None:
            existing.value = value
        else:
            session.add(SystemConfig(key=key, value=value))
        if commit:
            await session.commit()

    async def list_system_configs_by_prefix(self, *, prefix: str, tx: object) -> list[object]:
        session: Any = tx
        return list(
            (await session.execute(select(SystemConfig).where(SystemConfig.key.like(f"{prefix}%")))).scalars().all()
        )

    async def list_system_config_keys_like(self, *, pattern: str, tx: object) -> list[str]:
        session: Any = tx
        rows = (await session.execute(select(SystemConfig.key).where(SystemConfig.key.like(pattern)))).scalars().all()
        return [str(k) for k in rows]

    async def list_closed_paper_trades(
        self,
        *,
        symbol: Optional[str] = None,
        exit_reasons: Optional[list[str]] = None,
        since: Optional[datetime] = None,
        limit: Optional[int] = None,
        order_desc: bool = False,
        tx: object,
    ) -> list[object]:
        session: Any = tx
        stmt = select(PaperTradeRecord).where(PaperTradeRecord.status == "closed")
        if symbol is not None:
            stmt = stmt.where(PaperTradeRecord.symbol == symbol)
        if exit_reasons:
            stmt = stmt.where(PaperTradeRecord.exit_reason.in_(exit_reasons))
        if since is not None:
            stmt = stmt.where(PaperTradeRecord.closed_at >= since)
        if order_desc:
            stmt = stmt.order_by(PaperTradeRecord.closed_at.desc().nullslast(), PaperTradeRecord.id.desc())
        if limit is not None:
            stmt = stmt.limit(limit)
        res = await session.execute(stmt)
        sc = res.scalars() if hasattr(res, "scalars") else None
        if asyncio.iscoroutine(sc):
            sc = await sc
        rows = sc.all() if (sc is not None and hasattr(sc, "all")) else []
        if asyncio.iscoroutine(rows):
            rows = await rows
        if not isinstance(rows, list):
            rows = list(rows) if hasattr(rows, "__iter__") else []
        return rows

    async def get_latest_vix(self, *, tx: object) -> Optional[object]:
        session: Any = tx
        return (await session.execute(select(VIXData).order_by(VIXData.date.desc()).limit(1))).scalar_one_or_none()

    async def get_latest_indicator(
        self,
        *,
        symbol: str,
        timeframe: str,
        indicator_name: str,
        tx: object,
    ) -> Optional[object]:
        session: Any = tx
        return (
            await session.execute(
                select(TechnicalIndicator)
                .where(TechnicalIndicator.symbol == symbol)
                .where(TechnicalIndicator.timeframe == timeframe)
                .where(TechnicalIndicator.indicator_name == indicator_name)
                .order_by(TechnicalIndicator.timestamp.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

    async def list_open_positions(
        self,
        *,
        is_paper: Optional[bool] = None,
        tx: object,
    ) -> list[object]:
        session: Any = tx
        stmt = select(Position).where(Position.status == "open")
        if is_paper is not None:
            stmt = stmt.where(Position.is_paper == bool(is_paper))
        return list((await session.execute(stmt)).scalars().all())

    async def list_trade_outcomes_since(self, *, since: datetime, tx: object) -> list[object]:
        session: Any = tx
        return list(
            (await session.execute(select(TradeOutcome).where(TradeOutcome.closed_at >= since))).scalars().all()
        )

    async def list_high_impact_events(
        self,
        *,
        start: datetime,
        end: datetime,
        tx: object,
    ) -> list[object]:
        session: Any = tx
        return list(
            (
                await session.execute(
                    select(EconomicCalendar)
                    .where(EconomicCalendar.event_time >= start)
                    .where(EconomicCalendar.event_time <= end)
                    .where(EconomicCalendar.impact == "high")
                    .order_by(EconomicCalendar.event_time.asc())
                )
            )
            .scalars()
            .all()
        )

    async def list_cycle_performances(
        self,
        *,
        since: datetime,
        limit: Optional[int] = None,
        tx: object,
    ) -> list[object]:
        session: Any = tx
        stmt = select(CyclePerformance).where(CyclePerformance.cycle_at >= since)
        if limit is not None:
            stmt = stmt.order_by(CyclePerformance.cycle_at.desc()).limit(limit)
        return list((await session.execute(stmt)).scalars().all())

    def add_cycle_performance(self, *, record: Mapping[str, object], tx: object) -> None:
        session: Any = tx
        session.add(CyclePerformance(**dict(record)))

    async def list_recent_actionable_analyses(self, *, limit: int = 3, tx: object) -> list[object]:
        session: Any = tx
        return list(
            (
                await session.execute(
                    select(AssetAnalysis)
                    .where(AssetAnalysis.decision.in_(["buy", "sell"]))
                    .order_by(AssetAnalysis.generated_at.desc())
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )

    async def has_recent_actionable_analysis(self, *, since: datetime, tx: object) -> bool:
        session: Any = tx
        first_id = (
            (
                await session.execute(
                    select(AssetAnalysis.id).where(
                        AssetAnalysis.generated_at >= since,
                        AssetAnalysis.decision.in_(["buy", "sell", "BUY", "SELL"]),
                    )
                )
            )
            .scalars()
            .first()
        )
        return bool(first_id)

    async def count_price_bars_since(self, *, timeframe: str, since: datetime, tx: object) -> int:
        session: Any = tx
        val = (
            await session.execute(
                select(func.count(PriceOHLCV.id))
                .where(PriceOHLCV.timeframe == timeframe)
                .where(PriceOHLCV.timestamp >= since)
            )
        ).scalar_one_or_none()
        return int(val or 0)

    async def list_pending_ground_truth_analyses(self, *, cutoff: datetime, tx: object) -> list[object]:
        session: Any = tx
        return list(
            (
                await session.execute(
                    select(AssetAnalysis)
                    .where(func.lower(AssetAnalysis.decision).in_(["buy", "sell"]))
                    .where(AssetAnalysis.price_at_analysis.is_not(None))
                    .where(
                        or_(
                            AssetAnalysis.direction_correct_4h.is_(None),
                            AssetAnalysis.direction_correct_24h.is_(None),
                        )
                    )
                    .where(AssetAnalysis.generated_at < cutoff)
                )
            )
            .scalars()
            .all()
        )

    async def list_price_bars_in_window(
        self,
        *,
        symbol: str,
        timeframes: list[str],
        start: datetime,
        end: datetime,
        tx: object,
    ) -> list[object]:
        session: Any = tx
        return list(
            (
                await session.execute(
                    select(PriceOHLCV)
                    .where(PriceOHLCV.symbol == symbol)
                    .where(PriceOHLCV.timeframe.in_(timeframes))
                    .where(PriceOHLCV.timestamp >= start)
                    .where(PriceOHLCV.timestamp <= end)
                )
            )
            .scalars()
            .all()
        )

    async def list_closed_papers_with_missing_ground_truth(
        self,
        *,
        tx: object,
    ) -> list[tuple[object, object]]:
        session: Any = tx
        rows = (
            await session.execute(
                select(PaperTradeRecord, AssetAnalysis)
                .outerjoin(AssetAnalysis, PaperTradeRecord.analysis_id == AssetAnalysis.id)
                .where(PaperTradeRecord.status == "closed")
                .where(PaperTradeRecord.exit_reason.in_(["sl_hit", "tp_hit"]))
                .where(
                    or_(
                        AssetAnalysis.direction_correct_4h.is_(None),
                        AssetAnalysis.direction_correct_24h.is_(None),
                    )
                )
                .where(AssetAnalysis.price_at_analysis.is_(None))
            )
        ).all()
        return [(row[0], row[1]) for row in rows]

    async def get_latest_fundamental_brief(self, *, tx: object) -> Optional[object]:
        session: Any = tx
        return (
            await session.execute(select(FundamentalBrief).order_by(FundamentalBrief.generated_at.desc()).limit(1))
        ).scalar_one_or_none()

    async def create_database_backup(self, *, settings: Mapping[str, object]) -> dict[str, object]:
        cfg = settings if isinstance(settings, dict) else dict(settings)
        res = await backup_mod.create_backup(cfg)
        return dict(res) if isinstance(res, Mapping) else {}

    async def cleanup_old_records(self, *, settings: Mapping[str, object], tx: object) -> None:
        session: Any = tx
        cfg = settings if isinstance(settings, dict) else dict(settings)
        await cleanup_mod.cleanup_old_data(session, settings=cfg)

    async def run_post_cleanup_maintenance(self) -> None:
        await cleanup_mod.run_post_cleanup_maintenance()

    async def list_active_user_intel_for_cleanup(
        self,
        *,
        now: datetime,
        tx: object,
    ) -> tuple[list[object], list[object]]:
        session: Any = tx
        next_cycle_stmt = select(UserMarketIntel).where(
            UserMarketIntel.is_active == True,
            UserMarketIntel.target_cycle == "next_cycle_only",
        )
        next_cycle_rows = list((await session.execute(next_cycle_stmt)).scalars().all())
        expired_stmt = select(UserMarketIntel).where(
            UserMarketIntel.is_active == True,
            UserMarketIntel.expires_at.is_not(None),
            UserMarketIntel.expires_at <= now,
        )
        expired_rows = list((await session.execute(expired_stmt)).scalars().all())
        return next_cycle_rows, expired_rows


__all__ = ["SqlAlchemySchedulerCycleRepository"]
