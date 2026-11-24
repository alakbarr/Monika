# ==============================================================================
# File: infrastructure/database/repositories/scheduler_risk_repository.py
# ==============================================================================

"""
SQLAlchemy Concrete Repository for SchedulerRiskStorePort
(PR R3.3 Wave B3 — Cluster S2a).
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime
import json
from typing import Any, AsyncContextManager, AsyncIterator, Mapping, Optional, Sequence

from sqlalchemy import or_, select

from monika.domain.ports.scheduler_risk_store_port import (
    ActiveSymbolSlotsResult,
    FlashCrashCandlePoint,
    PositionCacheRefreshSnapshot,
    SchedulerRiskStorePort,
)
from monika.infrastructure.database import db as db_mod
from monika.infrastructure.database.event_store import TradingEventStore
from monika.infrastructure.database.models import (
    ActivityLog,
    AssetAnalysis,
    PaperTradeRecord,
    Position,
    PriceOHLCV,
    SystemConfig,
    TechnicalIndicator,
    TradeTrigger,
    VIXData,
)


class SqlAlchemySchedulerRiskRepository(SchedulerRiskStorePort):
    """Concrete SQLAlchemy store for position state cache, exit review, flash crash, and edge runner."""

    def open_tx(self, *, read_only: bool = False) -> AsyncContextManager[object]:
        @asynccontextmanager
        async def _scope() -> AsyncIterator[object]:
            if read_only:
                async with db_mod.get_session(read_only=True) as session:
                    yield session
            else:
                async with db_mod.get_session() as session:
                    yield session

        return _scope()

    def is_tx_factory_initialized(self) -> bool:
        return db_mod._async_session_factory is not None

    async def fetch_position_cache_snapshot(
        self,
        *,
        is_paper: Optional[bool],
        tx: object,
    ) -> PositionCacheRefreshSnapshot:
        session: Any = tx
        stmt_cfg = select(SystemConfig).where(SystemConfig.key == "kill_switch")
        res_cfg = await session.execute(stmt_cfg)
        cfg_item = getattr(res_cfg, "scalar_one_or_none", None)
        cfg_val = cfg_item() if callable(cfg_item) else None
        db_kill = bool(cfg_val and str(getattr(cfg_val, "value", "")).lower() in ("true", "1", "yes"))

        stmt_pos = select(Position.symbol, Position.status).where(Position.status.in_(["open", "orphan_pending_close"]))
        if is_paper is not None:
            stmt_pos = stmt_pos.where(Position.is_paper.is_(bool(is_paper)))
        res_pos = await session.execute(stmt_pos)

        rows: list[Any] = []
        if hasattr(res_pos, "all"):
            rows = list(res_pos.all())
        elif hasattr(res_pos, "scalars"):
            sc = res_pos.scalars()
            rows = list(sc.all()) if hasattr(sc, "all") else []

        open_syms: list[str] = []
        orphan_syms: list[str] = []
        for item in rows:
            if isinstance(item, (tuple, list)) and len(item) >= 2:
                sym = str(item[0] or "")
                stat = str(item[1] or "")
            else:
                sym = str(getattr(item, "symbol", "") or "")
                stat = str(getattr(item, "status", "") or "")
            if not sym:
                continue
            if stat == "open":
                open_syms.append(sym)
            elif stat == "orphan_pending_close":
                orphan_syms.append(sym)
        return PositionCacheRefreshSnapshot(
            db_kill_active=db_kill,
            open_symbols=tuple(open_syms),
            orphan_symbols=tuple(orphan_syms),
        )

    async def get_system_config_value(self, *, key: str, tx: object) -> Optional[str]:
        session: Any = tx
        cfg = (await session.execute(select(SystemConfig).where(SystemConfig.key == key))).scalar_one_or_none()
        if cfg is not None and cfg.value is not None:
            return str(cfg.value)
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
        cfg = (await session.execute(select(SystemConfig).where(SystemConfig.key == key))).scalar_one_or_none()
        if cfg is not None:
            cfg.value = value
        else:
            session.add(SystemConfig(key=key, value=value))
        if commit:
            await session.commit()

    async def list_system_configs_by_prefix(
        self,
        *,
        prefix: str,
        tx: object,
    ) -> list[tuple[str, Optional[str]]]:
        session: Any = tx
        rows = (await session.execute(select(SystemConfig).where(SystemConfig.key.like(f"{prefix}%")))).scalars().all()
        return [(str(r.key), str(r.value) if r.value is not None else None) for r in rows]

    async def delete_system_configs_by_keys(
        self,
        *,
        keys: Sequence[str],
        tx: object,
        commit: bool = True,
    ) -> int:
        if not keys:
            return 0
        session: Any = tx
        rows = (await session.execute(select(SystemConfig).where(SystemConfig.key.in_(list(keys))))).scalars().all()
        deleted = 0
        for row in rows:
            await session.delete(row)
            deleted += 1
        if deleted and commit:
            await session.commit()
        return deleted

    async def list_open_positions(
        self,
        *,
        is_paper: Optional[bool] = None,
        symbol: Optional[str] = None,
        tx: object,
    ) -> list[object]:
        session: Any = tx
        stmt = select(Position).where(Position.status == "open")
        if symbol is not None:
            stmt = stmt.where(Position.symbol == symbol)
        if is_paper is not None:
            stmt = stmt.where(Position.is_paper.is_(bool(is_paper)))
        return list((await session.execute(stmt)).scalars().all())

    async def list_open_position_symbols(self, *, tx: object) -> list[str]:
        session: Any = tx
        rows = (await session.execute(select(Position.symbol).where(Position.status == "open"))).scalars().all()
        return [str(s) for s in rows if s]

    async def get_latest_price_bar(
        self,
        *,
        symbol: str,
        timeframe: Optional[str] = None,
        tx: object,
    ) -> Optional[tuple[float, Optional[datetime]]]:
        session: Any = tx
        stmt = select(PriceOHLCV).where(PriceOHLCV.symbol == symbol)
        if timeframe is not None:
            stmt = stmt.where(PriceOHLCV.timeframe == timeframe)
        stmt = stmt.order_by(PriceOHLCV.timestamp.desc()).limit(1)
        bar = (await session.execute(stmt)).scalar_one_or_none()
        if bar is None or getattr(bar, "close", None) is None:
            return None
        return (float(bar.close), getattr(bar, "timestamp", None))

    async def get_latest_atr_h1(
        self,
        *,
        symbol: str,
        as_of: datetime,
        tx: object,
    ) -> Optional[float]:
        session: Any = tx
        atr_row = (
            await session.execute(
                select(TechnicalIndicator)
                .where(TechnicalIndicator.symbol == symbol)
                .where(TechnicalIndicator.timeframe == "H1")
                .where(TechnicalIndicator.indicator_name == "ATR_14")
                .where(TechnicalIndicator.timestamp <= as_of)
                .order_by(TechnicalIndicator.timestamp.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if atr_row is None:
            return None
        try:
            atr_data = json.loads(atr_row.value_json)
            return float(atr_data.get("atr", atr_data)) if isinstance(atr_data, dict) else float(atr_data)
        except Exception:
            val_attr = getattr(atr_row, "value", None)
            return float(val_attr) if val_attr is not None else None

    async def list_recent_candles_since(
        self,
        *,
        symbol: str,
        timeframe: str,
        since: datetime,
        tx: object,
    ) -> list[FlashCrashCandlePoint]:
        session: Any = tx
        candles = (
            (
                await session.execute(
                    select(PriceOHLCV)
                    .where(PriceOHLCV.symbol == symbol)
                    .where(PriceOHLCV.timeframe == timeframe)
                    .where(PriceOHLCV.timestamp >= since)
                    .order_by(PriceOHLCV.timestamp.desc())
                )
            )
            .scalars()
            .all()
        )
        return [
            FlashCrashCandlePoint(
                open=float(c.open),
                high=float(c.high),
                low=float(c.low),
                close=float(c.close),
            )
            for c in candles
        ]

    async def record_flash_crash_audit(
        self,
        *,
        description: str,
        payload: Mapping[str, object],
        correlation_id: str,
        actor: str,
        tx: object,
    ) -> None:
        session: Any = tx
        session.add(ActivityLog(category="risk", description=description, actor=actor))
        await TradingEventStore.emit(
            session=session,
            event_type="risk.flash_crash",
            payload=dict(payload),
            correlation_id=correlation_id,
            actor=actor,
        )
        await session.commit()

    async def list_recent_closed_positions(
        self,
        *,
        symbol: str,
        limit: int = 5,
        tx: object,
    ) -> list[tuple[str, float]]:
        session: Any = tx
        rows = (
            (
                await session.execute(
                    select(Position)
                    .where(Position.symbol == symbol, Position.status == "closed")
                    .order_by(Position.closed_at.desc())
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )
        return [(str(getattr(pos, "exit_reason", "") or ""), float(getattr(pos, "pnl", 0.0) or 0.0)) for pos in rows]

    async def get_recent_strategy_analysis_time(
        self,
        *,
        symbol: str,
        strategy_id: str,
        cutoff: datetime,
        tx: object,
    ) -> Optional[datetime]:
        session: Any = tx
        return (
            await session.execute(
                select(AssetAnalysis.generated_at)
                .where(
                    AssetAnalysis.symbol == symbol,
                    AssetAnalysis.source_strategy_id == strategy_id,
                    AssetAnalysis.generated_at >= cutoff,
                )
                .order_by(AssetAnalysis.generated_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

    async def list_active_symbol_slots(
        self,
        *,
        symbol: str,
        is_paper: bool,
        tx: object,
    ) -> ActiveSymbolSlotsResult:
        session: Any = tx
        res_pos = await session.execute(
            select(Position.id, Position.source_strategy_id, Position.decision_source).where(
                Position.symbol == symbol,
                Position.status == "open",
                Position.is_paper == is_paper,
            )
        )
        res_paper = None
        if is_paper:
            res_paper = await session.execute(
                select(
                    PaperTradeRecord.id,
                    PaperTradeRecord.source_strategy_id,
                    PaperTradeRecord.decision_source,
                ).where(
                    PaperTradeRecord.symbol == symbol,
                    PaperTradeRecord.status.in_(["open", "pending"]),
                )
            )

        collected: list[tuple[Optional[str], Optional[str]]] = []
        legacy_block_all = False

        def _collect(res_obj: Any) -> None:
            nonlocal legacy_block_all
            if res_obj is None:
                return
            rows = res_obj.all() if hasattr(res_obj, "all") else None
            if isinstance(rows, (list, tuple)):
                for row in rows:
                    sid = str(row[1]) if len(row) > 1 and row[1] is not None else None
                    dec_src = str(row[2]) if len(row) > 2 and row[2] is not None else None
                    collected.append((sid, dec_src))
                return
            scalar = res_obj.scalar_one_or_none() if hasattr(res_obj, "scalar_one_or_none") else None
            if scalar is not None:
                legacy_block_all = True

        _collect(res_pos)
        _collect(res_paper)
        return ActiveSymbolSlotsResult(blocked_slots=tuple(collected), legacy_block_all=legacy_block_all)

    async def get_latest_vix_close(self, *, tx: object) -> Optional[float]:
        session: Any = tx
        vix_row = (await session.execute(select(VIXData).order_by(VIXData.date.desc()).limit(1))).scalar_one_or_none()
        if vix_row is not None and getattr(vix_row, "close", None):
            return float(vix_row.close)
        return None

    async def get_latest_llm_analysis_payload(
        self,
        *,
        symbol: str,
        tx: object,
    ) -> Optional[dict[str, object]]:
        session: Any = tx
        res = await session.execute(
            select(AssetAnalysis)
            .where(AssetAnalysis.symbol == symbol)
            .where(
                or_(
                    AssetAnalysis.decision_source.in_(
                        ["llm_debate", "llm_stage2", "langgraph_stage2", "ai_confluence"]
                    ),
                    AssetAnalysis.decision_source.like("%gemini%"),
                    AssetAnalysis.decision_source.like("%claude%"),
                    AssetAnalysis.source_strategy_id == "ai_confluence",
                    AssetAnalysis.source_strategy_id.is_(None),
                )
            )
            .order_by(AssetAnalysis.generated_at.desc())
            .limit(1)
        )
        recent_llm = res.scalar_one_or_none() if hasattr(res, "scalar_one_or_none") else None
        if isinstance(recent_llm, AssetAnalysis) and recent_llm.generated_at:
            return {
                "generated_at": recent_llm.generated_at,
                "decision": recent_llm.decision,
                "confidence": recent_llm.confidence,
                "risk_multiplier": recent_llm.risk_multiplier,
                "entry_zone": recent_llm.entry_zone,
                "stop_loss": recent_llm.stop_loss,
                "take_profit": recent_llm.take_profit,
                "rationale": recent_llm.rationale,
                "decision_source": recent_llm.decision_source,
            }
        return None

    def build_edge_asset_analysis(
        self,
        *,
        symbol: str,
        generated_at: datetime,
        decision: str,
        confidence: float,
        entry_zone: str,
        price_at_analysis: Optional[float],
        stop_loss: Optional[float],
        take_profit: Optional[float],
        invalidation: str,
        rationale: str,
        decision_source: str,
        risk_multiplier: float,
        source_strategy_id: str,
        pair_group_id: Optional[str] = None,
    ) -> object:
        analysis = AssetAnalysis(
            symbol=symbol,
            generated_at=generated_at,
            decision=decision,
            confidence=confidence,
            entry_zone=entry_zone,
            price_at_analysis=price_at_analysis,
            stop_loss=stop_loss,
            take_profit=take_profit,
            invalidation=invalidation,
            rationale=rationale,
            decision_source=decision_source,
            risk_multiplier=risk_multiplier,
        )
        analysis.source_strategy_id = source_strategy_id
        if pair_group_id:
            analysis.pair_group_id = pair_group_id
        return analysis

    def build_trade_trigger(
        self,
        *,
        asset_analysis_id: object,
        trigger_type: str,
        condition_json: str,
        status: str = "pending",
    ) -> object:
        aid: Any = asset_analysis_id
        return TradeTrigger(
            asset_analysis_id=aid,
            trigger_type=trigger_type,
            condition_json=condition_json,
            status=status,
        )


__all__ = ["SqlAlchemySchedulerRiskRepository"]
