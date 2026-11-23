# ==============================================================================
# File: infrastructure/database/repositories/graph_repository.py
# ==============================================================================

"""
SQLAlchemy Concrete Repository for GraphStorePort (PR R3.5 Slice D2).
"""

from __future__ import annotations

import inspect
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any, AsyncContextManager, AsyncIterator, Mapping, Optional

from sqlalchemy import func, select

from monika.domain.ports.graph_store_port import (
    GraphPositionSnapshot,
    GraphRiskStateSnapshot,
    GraphStorePort,
)
from monika.infrastructure.database import cost_tracker as _cost_tracker_mod
from monika.infrastructure.database import db as db_mod
from monika.infrastructure.database import event_store as _event_store_mod
from monika.infrastructure.database.models import (
    ActivityLog,
    AssetAnalysis,
    DebateTranscript,
    FundamentalBrief,
    Position,
    SwingPoint,
    SystemConfig,
)
from monika.infrastructure.database.repositories import _graph_repository_helpers as _helpers


async def _maybe_await(result: Any) -> Any:
    if inspect.isawaitable(result):
        return await result
    return result


class SqlAlchemyGraphRepository(GraphStorePort):
    """Concrete SQLAlchemy store backing `application/graph/**` nodes and workflows."""

    def open_tx(self) -> AsyncContextManager[object]:
        @asynccontextmanager
        async def _scope() -> AsyncIterator[object]:
            async with db_mod.get_session() as session:
                yield session

        return _scope()

    async def commit_tx(self, *, tx: object) -> None:
        session: Any = tx
        commit_fn = getattr(session, "commit", None)
        if callable(commit_fn):
            await _maybe_await(commit_fn())

    async def rollback_tx(self, *, tx: object) -> None:
        session: Any = tx
        rollback_fn = getattr(session, "rollback", None)
        if callable(rollback_fn):
            await _maybe_await(rollback_fn())

    async def flush_tx(self, *, tx: object) -> None:
        session: Any = tx
        flush_fn = getattr(session, "flush", None)
        if callable(flush_fn):
            await _maybe_await(flush_fn())

    async def get_system_config_value(self, key: str, *, tx: object) -> Optional[str]:
        session: Any = tx
        cfg = (await session.execute(select(SystemConfig).where(SystemConfig.key == key))).scalar_one_or_none()
        raw_val = getattr(cfg, "value", None) if cfg is not None else None
        return raw_val if isinstance(raw_val, str) else None

    async def get_latest_system_config_value_by_prefix(
        self,
        key_prefix: str,
        *,
        tx: object,
    ) -> Optional[str]:
        session: Any = tx
        cfg = (
            await session.execute(
                select(SystemConfig)
                .where(SystemConfig.key.like(f"{key_prefix}%"))
                .order_by(SystemConfig.updated_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        raw_val = getattr(cfg, "value", None) if cfg is not None else None
        return raw_val if isinstance(raw_val, str) else None

    async def upsert_system_config(
        self,
        key: str,
        value: str,
        *,
        tx: object,
        commit: bool = True,
    ) -> None:
        session: Any = tx
        cfg = (await session.execute(select(SystemConfig).where(SystemConfig.key == key))).scalar_one_or_none()
        if cfg is not None:
            cfg.value = value
        else:
            session.add(SystemConfig(key=key, value=value))
        if commit:
            await self.commit_tx(tx=tx)

    async def get_latest_calendar_fetch_time(
        self,
        *,
        as_of: datetime,
        tx: object,
    ) -> Optional[datetime]:
        return await _helpers.fetch_calendar_fetch_time(as_of=as_of, session=tx)

    async def has_calendar_coverage(
        self,
        *,
        window_start: datetime,
        window_end: datetime,
        tx: object,
    ) -> bool:
        return await _helpers.check_calendar_coverage(
            window_start=window_start,
            window_end=window_end,
            session=tx,
        )

    async def count_swing_points(
        self,
        *,
        symbol: str,
        timeframe: str,
        tx: object,
    ) -> int:
        session: Any = tx
        count_val = (
            await session.execute(
                select(func.count(SwingPoint.id)).where(
                    SwingPoint.symbol == symbol,
                    SwingPoint.timeframe == timeframe,
                )
            )
        ).scalar_one()
        return int(count_val) if isinstance(count_val, (int, float)) and not isinstance(count_val, bool) else 0

    async def list_structural_sl_levels(
        self,
        *,
        symbol: str,
        direction: str,
        as_of: datetime,
        limit: int = 5,
        tx: object,
    ) -> list[float]:
        return await _helpers.fetch_structural_sl_levels(
            symbol=symbol,
            direction=direction,
            as_of=as_of,
            limit=limit,
            session=tx,
        )

    async def get_latest_price_close(
        self,
        *,
        symbol: str,
        timeframe: str,
        as_of: datetime,
        tx: object,
    ) -> Optional[float]:
        return await _helpers.fetch_latest_price_close(
            symbol=symbol,
            timeframe=timeframe,
            as_of=as_of,
            session=tx,
        )

    async def list_recent_hlc_bars(
        self,
        *,
        symbol: str,
        timeframe: str,
        limit: int = 15,
        tx: object,
    ) -> list[tuple[float, float, float]]:
        return await _helpers.fetch_recent_hlc_bars(
            symbol=symbol,
            timeframe=timeframe,
            limit=limit,
            session=tx,
        )

    async def get_latest_vix_close(
        self,
        *,
        as_of: Optional[datetime] = None,
        tx: object,
    ) -> Optional[float]:
        return await _helpers.fetch_latest_vix_close(as_of=as_of, session=tx)

    async def list_recent_dxy_closes(
        self,
        *,
        as_of: datetime,
        limit: int = 5,
        tx: object,
    ) -> list[float]:
        return await _helpers.fetch_recent_dxy_closes(as_of=as_of, limit=limit, session=tx)

    async def list_active_user_market_intel(
        self,
        *,
        now: datetime,
        max_age_cutoff: datetime,
        tx: object,
    ) -> list[dict[str, object]]:
        return await _helpers.fetch_active_user_market_intel(
            now=now,
            max_age_cutoff=max_age_cutoff,
            session=tx,
        )

    async def get_latest_fundamental_brief(
        self,
        *,
        as_of: Optional[datetime] = None,
        offset: int = 0,
        tx: object,
    ) -> Optional[object]:
        session: Any = tx
        stmt = select(FundamentalBrief)
        if as_of is not None:
            stmt = stmt.where(FundamentalBrief.generated_at <= as_of)
        stmt = stmt.order_by(FundamentalBrief.generated_at.desc())
        if offset > 0:
            stmt = stmt.offset(offset)
        return (await session.execute(stmt.limit(1))).scalar_one_or_none()

    async def get_fundamental_brief_by_id(
        self,
        brief_id: object,
        *,
        tx: object,
    ) -> Optional[object]:
        session: Any = tx
        return (
            await session.execute(select(FundamentalBrief).where(FundamentalBrief.id == brief_id))
        ).scalar_one_or_none()

    async def get_asset_analysis(
        self,
        analysis_id: object,
        *,
        tx: object,
    ) -> Optional[object]:
        session: Any = tx
        return await session.get(AssetAnalysis, analysis_id)

    async def find_asset_analysis_by_id(
        self,
        analysis_id: object,
        *,
        tx: object,
    ) -> Optional[object]:
        session: Any = tx
        res = await session.execute(select(AssetAnalysis).where(AssetAnalysis.id == analysis_id))
        scalar_one = getattr(res, "scalar_one_or_none", None)
        if callable(scalar_one):
            return scalar_one()
        return None

    async def create_asset_analysis(
        self,
        *,
        symbol: str,
        brief_id: Optional[int],
        decision: str,
        confidence: float,
        risk_multiplier: float,
        entry_price: Optional[float],
        stop_loss: Optional[float],
        take_profit: Optional[float],
        decision_source: str,
        source_strategy_id: str,
        arbitration_reason: str,
        market_regime_at_analysis: str,
        tx: object,
    ) -> object:
        session: Any = tx
        ana = AssetAnalysis(
            symbol=symbol,
            brief_id=brief_id,
            decision=decision,
            confidence=confidence,
            risk_multiplier=risk_multiplier,
            stop_loss=stop_loss,
            take_profit=take_profit,
            decision_source=decision_source,
            source_strategy_id=source_strategy_id,
            arbitration_reason=arbitration_reason,
            market_regime_at_analysis=market_regime_at_analysis,
        )
        if entry_price is not None:
            ana.entry_price = entry_price
        session.add(ana)
        await self.flush_tx(tx=tx)
        return ana

    async def count_open_positions(self, *, tx: object) -> int:
        session: Any = tx
        count_val = (
            await session.execute(select(func.count(Position.id)).where(Position.status == "open"))
        ).scalar_one_or_none()
        return int(count_val) if isinstance(count_val, (int, float)) and not isinstance(count_val, bool) else 0

    async def list_open_positions(self, *, tx: object) -> list[GraphPositionSnapshot]:
        return await _helpers.fetch_open_positions(session=tx)

    async def list_recent_closed_paper_exit_reasons(
        self,
        *,
        symbol: str,
        limit: int = 5,
        tx: object,
    ) -> list[str]:
        return await _helpers.fetch_recent_closed_paper_exit_reasons(
            symbol=symbol,
            limit=limit,
            session=tx,
        )

    async def get_latest_risk_state_since(
        self,
        *,
        since: datetime,
        tx: object,
    ) -> Optional[GraphRiskStateSnapshot]:
        return await _helpers.fetch_latest_risk_state_since(since=since, session=tx)

    async def record_activity_log(
        self,
        *,
        timestamp: datetime,
        category: str,
        actor: str,
        description: str,
        tx: object,
        commit: bool = True,
    ) -> None:
        session: Any = tx
        act = ActivityLog(
            timestamp=timestamp,
            category=category,
            actor=actor,
            description=description,
        )
        session.add(act)
        if commit:
            await self.commit_tx(tx=tx)

    async def add_debate_transcript(
        self,
        *,
        cycle_id: str,
        symbol: str,
        timeframe: str,
        bull_perspective: object,
        bear_perspective: object,
        judge_adjudication: object,
        final_decision: str,
        confidence: float,
        confluence_score: float,
        risk_multiplier: float,
        meta: Mapping[str, object],
        tx: object,
        flush: bool = False,
    ) -> Optional[int]:
        session: Any = tx
        record = DebateTranscript(
            cycle_id=cycle_id,
            symbol=symbol,
            timeframe=timeframe,
            bull_perspective=bull_perspective,
            bear_perspective=bear_perspective,
            judge_adjudication=judge_adjudication,
            final_decision=final_decision,
            confidence=confidence,
            confluence_score=confluence_score,
            risk_multiplier=risk_multiplier,
            meta=dict(meta),
        )
        session.add(record)
        if flush:
            await self.flush_tx(tx=tx)
        return _helpers.as_optional_int(getattr(record, "id", None))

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
        await _event_store_mod.TradingEventStore.emit(
            session=session,
            event_type=event_type,
            payload=dict(payload),
            correlation_id=correlation_id,
            actor=actor,
        )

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
        cost = await _cost_tracker_mod.CostTracker.log_cycle_cost(
            session,
            stage1_in,
            stage1_out,
            stage2_in,
            stage2_out,
            settings=dict(settings),
            cycle_id=cycle_id,
        )
        return float(cost)


__all__ = ["SqlAlchemyGraphRepository"]
