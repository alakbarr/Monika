"""SQLAlchemy 2.0 adapter implementing domain.ports.analysis_repository.AnalysisDataPort."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence

from sqlalchemy import delete, desc, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from monika.infrastructure.database.models import (
    AssetAnalysis,
    FVGZone,
    LiquidityZone,
    OrderBlock,
    PaperTradeRecord,
    PatternScreeningCache,
    PriceOHLCV,
    SRZone,
    StructureBreak,
    SwingPoint,
    SystemConfig,
    TechnicalIndicator,
    TradeOutcome,
    UserPreference,
)


class SqlAlchemyAnalysisDataRepository:
    """Concrete SQLAlchemy 2.0 implementation of AnalysisDataPort."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_ohlcv_bars(
        self,
        symbol: str,
        timeframe: str,
        limit: int = 100,
        as_of: Optional[datetime] = None,
        closed_before: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        stmt = select(PriceOHLCV).where(PriceOHLCV.symbol == symbol, PriceOHLCV.timeframe == timeframe)
        if closed_before is not None:
            stmt = stmt.where(PriceOHLCV.timestamp < closed_before)
        elif as_of is not None:
            stmt = stmt.where(PriceOHLCV.timestamp <= as_of)
        stmt = stmt.order_by(desc(PriceOHLCV.timestamp)).limit(limit)
        rows = (await self._session.execute(stmt)).scalars().all()
        return [
            {
                "timestamp": getattr(r, "timestamp", None),
                "open": float(getattr(r, "open", 0.0) or 0.0),
                "high": float(getattr(r, "high", 0.0) or 0.0),
                "low": float(getattr(r, "low", 0.0) or 0.0),
                "close": float(getattr(r, "close", 0.0) or 0.0),
                "volume": float(getattr(r, "volume", 0.0) or 0.0),
            }
            for r in reversed(rows)
        ]

    async def get_latest_indicator(
        self,
        symbol: str,
        timeframe: Optional[str],
        indicator_name: str,
        as_of: Optional[datetime] = None,
    ) -> Optional[Dict[str, Any]]:
        stmt = select(TechnicalIndicator).where(
            TechnicalIndicator.symbol == symbol,
            TechnicalIndicator.indicator_name == indicator_name,
        )
        if timeframe is not None:
            stmt = stmt.where(TechnicalIndicator.timeframe == timeframe)
        if as_of is not None:
            stmt = stmt.where(TechnicalIndicator.timestamp <= as_of)
        stmt = stmt.order_by(desc(TechnicalIndicator.timestamp)).limit(1)
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        if row is None:
            return None
        val_json: Any = getattr(row, "value_json", None)
        if isinstance(val_json, str):
            try:
                val_json = json.loads(val_json)
            except Exception:
                pass
        return {
            "symbol": getattr(row, "symbol", ""),
            "timeframe": getattr(row, "timeframe", ""),
            "indicator_name": getattr(row, "indicator_name", indicator_name),
            "value": val_json if isinstance(val_json, dict) else {"value": val_json},
            "timestamp": getattr(row, "timestamp", None),
        }

    async def get_latest_indicators_batch(
        self,
        symbol: str,
        timeframe: Optional[str] = None,
        limit: int = 20,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        stmt = select(TechnicalIndicator).where(TechnicalIndicator.symbol == symbol)
        if timeframe:
            stmt = stmt.where(TechnicalIndicator.timeframe == timeframe)
        if as_of is not None:
            stmt = stmt.where(TechnicalIndicator.timestamp <= as_of)
        rows = (
            (await self._session.execute(stmt.order_by(desc(TechnicalIndicator.timestamp)).limit(limit)))
            .scalars()
            .all()
        )
        return [
            {
                "indicator_name": r.indicator_name,
                "value_json": getattr(r, "value_json", None),
                "timeframe": r.timeframe,
                "timestamp": r.timestamp,
            }
            for r in rows
        ]

    async def get_analysis_by_id(self, analysis_id: int) -> Optional[Dict[str, Any]]:
        row = await self._session.get(AssetAnalysis, analysis_id)
        if row is None:
            return None
        return {
            "id": row.id,
            "symbol": row.symbol,
            "decision": row.decision,
            "entry_price": getattr(row, "entry_price", None),
            "price_at_analysis": getattr(row, "price_at_analysis", None),
            "entry_zone": getattr(row, "entry_zone", None),
            "stop_loss": getattr(row, "stop_loss", None),
            "take_profit": getattr(row, "take_profit", None),
            "generated_at": getattr(row, "generated_at", None),
        }

    async def get_smc_zones(
        self,
        symbol: str,
        timeframe: Optional[str] = None,
        limit: int = 20,
        as_of: Optional[datetime] = None,
    ) -> Dict[str, List[Dict[str, Any]]]:
        fvgs_stmt = select(FVGZone).where(FVGZone.symbol == symbol)
        obs_stmt = select(OrderBlock).where(OrderBlock.symbol == symbol)
        sbs_stmt = select(StructureBreak).where(StructureBreak.symbol == symbol)
        if timeframe:
            fvgs_stmt = fvgs_stmt.where(FVGZone.timeframe == timeframe)
            obs_stmt = obs_stmt.where(OrderBlock.timeframe == timeframe)
            sbs_stmt = sbs_stmt.where(StructureBreak.timeframe == timeframe)
        if as_of is not None:
            fvgs_stmt = fvgs_stmt.where(FVGZone.formed_at <= as_of)
            obs_stmt = obs_stmt.where(OrderBlock.formed_at <= as_of)
            sbs_stmt = sbs_stmt.where(StructureBreak.formed_at <= as_of)
        fvg_rows = (
            (await self._session.execute(fvgs_stmt.order_by(desc(FVGZone.formed_at)).limit(limit))).scalars().all()
        )
        ob_rows = (
            (await self._session.execute(obs_stmt.order_by(desc(OrderBlock.formed_at)).limit(limit))).scalars().all()
        )
        sb_rows = (
            (await self._session.execute(sbs_stmt.order_by(desc(StructureBreak.formed_at)).limit(limit)))
            .scalars()
            .all()
        )
        return {
            "fvg_zones": [
                {"direction": r.direction, "low": r.gap_low, "high": r.gap_high, "timeframe": r.timeframe}
                for r in fvg_rows
            ],
            "order_blocks": [
                {"direction": r.direction, "low": r.price_low, "high": r.price_high, "timeframe": r.timeframe}
                for r in ob_rows
            ],
            "structure_breaks": [
                {
                    "direction": r.direction,
                    "break_type": getattr(r, "break_type", ""),
                    "price": getattr(r, "price", None),
                    "timeframe": r.timeframe,
                }
                for r in sb_rows
            ],
        }

    async def get_paper_trades(
        self,
        symbol: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 50,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        stmt = select(PaperTradeRecord)
        if symbol:
            stmt = stmt.where(PaperTradeRecord.symbol == symbol)
        if status:
            stmt = stmt.where(PaperTradeRecord.status == status)
        if as_of is not None:
            stmt = stmt.where(PaperTradeRecord.opened_at <= as_of)
        rows = (await self._session.execute(stmt.order_by(desc(PaperTradeRecord.id)).limit(limit))).scalars().all()
        return [
            {
                "id": r.id,
                "symbol": r.symbol,
                "direction": r.direction,
                "status": r.status,
                "exit_reason": getattr(r, "exit_reason", None),
                "source_strategy_id": getattr(r, "source_strategy_id", None),
                "pnl_pct": r.pnl_pct,
                "entry_price": r.entry_price,
                "exit_price": r.exit_price,
                "opened_at": r.opened_at,
                "closed_at": r.closed_at,
            }
            for r in rows
        ]

    async def get_trade_outcomes(
        self,
        symbol: Optional[str] = None,
        limit: int = 50,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        stmt = select(TradeOutcome).where(TradeOutcome.exit_reason.is_not(None))
        if symbol:
            stmt = stmt.where(TradeOutcome.symbol == symbol)
        if as_of is not None:
            stmt = stmt.where(TradeOutcome.closed_at <= as_of)
        rows = (await self._session.execute(stmt.order_by(desc(TradeOutcome.closed_at)).limit(limit))).scalars().all()
        return [
            {
                "id": r.id,
                "symbol": r.symbol,
                "exit_reason": r.exit_reason,
                "source_strategy_id": getattr(r, "source_strategy_id", None),
                "closed_at": r.closed_at,
            }
            for r in rows
        ]

    async def get_latest_swing_point(
        self,
        symbol: str,
        swing_type_like: str = "low",
        as_of: Optional[datetime] = None,
    ) -> Optional[Dict[str, Any]]:
        stmt = select(SwingPoint).where(
            SwingPoint.symbol == symbol,
            SwingPoint.type.ilike(f"%{swing_type_like}%"),
        )
        if as_of is not None:
            stmt = stmt.where(SwingPoint.timestamp <= as_of)
        row = (await self._session.execute(stmt.order_by(desc(SwingPoint.timestamp)).limit(1))).scalar_one_or_none()
        if row is None:
            return None
        return {"timestamp": row.timestamp, "price": float(row.price), "type": row.type}

    async def get_recent_analyses(
        self,
        symbol: Optional[str] = None,
        limit: int = 20,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        stmt = select(AssetAnalysis)
        if symbol:
            stmt = stmt.where(AssetAnalysis.symbol == symbol)
        if as_of is not None:
            stmt = stmt.where(AssetAnalysis.generated_at <= as_of)
        rows = (
            (await self._session.execute(stmt.order_by(desc(AssetAnalysis.generated_at)).limit(limit))).scalars().all()
        )
        return [
            {
                "id": r.id,
                "symbol": r.symbol,
                "decision": r.decision,
                "confidence": r.confidence,
                "generated_at": r.generated_at,
            }
            for r in rows
        ]

    async def get_user_preference(self, key: str) -> Optional[str]:
        row = (
            await self._session.execute(select(UserPreference).where(UserPreference.key == key))
        ).scalar_one_or_none()
        return str(row.value_json) if row is not None and row.value_json is not None else None

    async def get_system_config(self, key: str) -> Optional[str]:
        row = (await self._session.execute(select(SystemConfig).where(SystemConfig.key == key))).scalar_one_or_none()
        return str(row.value) if row is not None and row.value is not None else None

    async def list_system_configs_by_prefix(
        self, prefix: str, as_of: Optional[datetime] = None
    ) -> List[Dict[str, Any]]:
        stmt = select(SystemConfig).where(SystemConfig.key.like(f"{prefix}%"))
        if as_of is not None:
            stmt = stmt.where(SystemConfig.updated_at <= as_of)
        rows = (await self._session.execute(stmt)).scalars().all()
        return [{"key": r.key, "value": r.value, "updated_at": getattr(r, "updated_at", None)} for r in rows]

    async def set_system_config(self, key: str, value: str) -> None:
        row = (await self._session.execute(select(SystemConfig).where(SystemConfig.key == key))).scalar_one_or_none()
        if row is not None:
            row.value = value
        else:
            self._session.add(SystemConfig(key=key, value=value))
        await self._session.flush()

    async def delete_system_config(self, key: str) -> None:
        await self._session.execute(delete(SystemConfig).where(SystemConfig.key == key))
        await self._session.flush()

    async def get_ohlcv_bars_window(
        self,
        symbol: str,
        timeframe: str,
        start_time: Optional[datetime] = None,
        end_time: Optional[datetime] = None,
        as_of: Optional[datetime] = None,
        limit: Optional[int] = 100,
        ascending: bool = True,
    ) -> List[Dict[str, Any]]:
        stmt = select(PriceOHLCV).where(PriceOHLCV.symbol == symbol, PriceOHLCV.timeframe == timeframe)
        if start_time is not None:
            stmt = stmt.where(PriceOHLCV.timestamp >= start_time)
        if end_time is not None:
            stmt = stmt.where(PriceOHLCV.timestamp < end_time)
        if as_of is not None:
            stmt = stmt.where(PriceOHLCV.timestamp <= as_of)
        stmt = stmt.order_by(PriceOHLCV.timestamp.asc() if ascending else desc(PriceOHLCV.timestamp))
        if limit is not None:
            stmt = stmt.limit(limit)
        rows = (await self._session.execute(stmt)).scalars().all()
        return [
            {
                "timestamp": getattr(r, "timestamp", None),
                "timeframe": getattr(r, "timeframe", None),
                "open": float(getattr(r, "open", 0.0) or 0.0),
                "high": float(getattr(r, "high", 0.0) or 0.0),
                "low": float(getattr(r, "low", 0.0) or 0.0),
                "close": float(getattr(r, "close", 0.0) or 0.0),
                "volume": float(getattr(r, "volume", 0.0) or 0.0),
            }
            for r in rows
        ]

    async def get_indicator_history(
        self,
        symbol: str,
        timeframe: str,
        indicator_name: str,
        limit: int = 20,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        stmt = select(TechnicalIndicator).where(
            TechnicalIndicator.symbol == symbol,
            TechnicalIndicator.timeframe == timeframe,
            TechnicalIndicator.indicator_name == indicator_name,
        )
        if as_of is not None:
            stmt = stmt.where(TechnicalIndicator.timestamp <= as_of)
        rows = (
            (await self._session.execute(stmt.order_by(desc(TechnicalIndicator.timestamp)).limit(limit)))
            .scalars()
            .all()
        )
        return [
            {
                "value_json": getattr(r, "value_json", None),
                "timestamp": r.timestamp,
            }
            for r in rows
        ]

    async def get_active_smc_zones(
        self,
        symbol: str,
        timeframes: Sequence[str],
        as_of: Optional[datetime] = None,
        formed_after: Optional[datetime] = None,
        direction: Optional[str] = None,
        limit: int = 50,
    ) -> Dict[str, List[Dict[str, Any]]]:
        tf_list = list(timeframes)
        sb_stmt = select(StructureBreak).where(
            StructureBreak.symbol == symbol,
            StructureBreak.timeframe.in_(tf_list),
        )
        ob_stmt = select(OrderBlock).where(OrderBlock.symbol == symbol, OrderBlock.timeframe.in_(tf_list))
        fvg_stmt = select(FVGZone).where(FVGZone.symbol == symbol, FVGZone.timeframe.in_(tf_list))

        if direction is not None:
            sb_stmt = sb_stmt.where(StructureBreak.direction == direction)
            ob_stmt = ob_stmt.where(OrderBlock.direction == direction)
            fvg_stmt = fvg_stmt.where(FVGZone.direction == direction)

        if formed_after is not None:
            sb_stmt = sb_stmt.where(StructureBreak.formed_at >= formed_after)
            ob_stmt = ob_stmt.where(OrderBlock.formed_at >= formed_after)
            fvg_stmt = fvg_stmt.where(FVGZone.formed_at >= formed_after)

        if as_of is not None:
            sb_stmt = sb_stmt.where(StructureBreak.formed_at <= as_of)
            ob_stmt = ob_stmt.where(
                OrderBlock.formed_at <= as_of,
                or_(OrderBlock.mitigated_at.is_(None), OrderBlock.mitigated_at > as_of),
            )
            fvg_stmt = fvg_stmt.where(
                FVGZone.formed_at <= as_of,
                or_(FVGZone.filled_at.is_(None), FVGZone.filled_at > as_of),
            )
        else:
            ob_stmt = ob_stmt.where(OrderBlock.mitigated_at.is_(None))
            fvg_stmt = fvg_stmt.where(FVGZone.filled_at.is_(None))

        order_dir = "asc" if formed_after is not None else "desc"
        sb_order = StructureBreak.formed_at.asc() if order_dir == "asc" else StructureBreak.formed_at.desc()
        ob_order = OrderBlock.formed_at.asc() if order_dir == "asc" else OrderBlock.formed_at.desc()
        fvg_order = FVGZone.formed_at.asc() if order_dir == "asc" else FVGZone.formed_at.desc()

        sb_rows = (await self._session.execute(sb_stmt.order_by(sb_order).limit(limit))).scalars().all()
        ob_rows = (await self._session.execute(ob_stmt.order_by(ob_order).limit(limit))).scalars().all()
        fvg_rows = (await self._session.execute(fvg_stmt.order_by(fvg_order).limit(limit))).scalars().all()

        return {
            "structure_breaks": [
                {
                    "direction": getattr(r, "direction", ""),
                    "timeframe": getattr(r, "timeframe", None),
                    "formed_at": getattr(r, "formed_at", None),
                }
                for r in sb_rows
            ],
            "order_blocks": [
                {
                    "direction": getattr(r, "direction", ""),
                    "price_low": float(getattr(r, "price_low", 0.0) or 0.0),
                    "price_high": float(getattr(r, "price_high", 0.0) or 0.0),
                    "timeframe": getattr(r, "timeframe", None),
                    "formed_at": getattr(r, "formed_at", None),
                }
                for r in ob_rows
            ],
            "fvg_zones": [
                {
                    "direction": getattr(r, "direction", ""),
                    "gap_low": float(getattr(r, "gap_low", 0.0) or 0.0),
                    "gap_high": float(getattr(r, "gap_high", 0.0) or 0.0),
                    "timeframe": getattr(r, "timeframe", None),
                    "formed_at": getattr(r, "formed_at", None),
                }
                for r in fvg_rows
            ],
        }

    async def get_sr_zones(
        self,
        symbol: str,
        timeframes: Sequence[str],
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        stmt = select(SRZone).where(SRZone.symbol == symbol, SRZone.timeframe.in_(list(timeframes)))
        if as_of is not None:
            stmt = stmt.where(or_(SRZone.last_touched.is_(None), SRZone.last_touched <= as_of))
        rows = (await self._session.execute(stmt)).scalars().all()
        return [
            {
                "price_low": float(getattr(r, "price_low", 0.0) or 0.0),
                "price_high": float(getattr(r, "price_high", 0.0) or 0.0),
                "strength": float(getattr(r, "strength", 1.0) or 1.0),
                "timeframe": getattr(r, "timeframe", None),
                "last_touched": getattr(r, "last_touched", None),
            }
            for r in rows
        ]

    async def get_liquidity_zones(
        self,
        symbol: str,
        timeframes: Sequence[str],
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        stmt = select(LiquidityZone).where(
            LiquidityZone.symbol == symbol, LiquidityZone.timeframe.in_(list(timeframes))
        )
        if as_of is not None:
            stmt = stmt.where(LiquidityZone.identified_at <= as_of)
        rows = (await self._session.execute(stmt)).scalars().all()
        return [
            {
                "type": getattr(r, "type", ""),
                "zone_low": float(getattr(r, "zone_low", 0.0) or 0.0),
                "zone_high": float(getattr(r, "zone_high", 0.0) or 0.0),
                "timeframe": getattr(r, "timeframe", None),
                "identified_at": getattr(r, "identified_at", None),
            }
            for r in rows
        ]

    async def get_swing_points(
        self,
        symbol: str,
        timeframe: Optional[str] = None,
        timeframes: Optional[Sequence[str]] = None,
        limit: int = 24,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        stmt = select(SwingPoint).where(SwingPoint.symbol == symbol)
        if timeframe is not None:
            stmt = stmt.where(SwingPoint.timeframe == timeframe)
        elif timeframes is not None:
            stmt = stmt.where(SwingPoint.timeframe.in_(list(timeframes)))
        if as_of is not None:
            stmt = stmt.where(SwingPoint.timestamp <= as_of)
        rows = (await self._session.execute(stmt.order_by(desc(SwingPoint.timestamp)).limit(limit))).scalars().all()
        return [
            {
                "type": getattr(r, "type", ""),
                "price": float(getattr(r, "price", 0.0) or 0.0),
                "timestamp": getattr(r, "timestamp", None),
                "timeframe": getattr(r, "timeframe", None),
            }
            for r in rows
        ]

    async def get_latest_pattern_screening(
        self,
        symbol: str,
        as_of: Optional[datetime] = None,
    ) -> Optional[Dict[str, Any]]:
        stmt = select(PatternScreeningCache).where(PatternScreeningCache.symbol == symbol)
        if as_of is not None:
            stmt = stmt.where(PatternScreeningCache.screened_at <= as_of)
        row = (
            await self._session.execute(stmt.order_by(desc(PatternScreeningCache.screened_at)).limit(1))
        ).scalar_one_or_none()
        if row is None:
            return None
        return {
            "confidence": getattr(row, "confidence", ""),
            "overall_bias": getattr(row, "overall_bias", "neutral"),
            "screened_at": getattr(row, "screened_at", None),
        }

    async def resolve_chart_workspace_config(self, symbol: str) -> Dict[str, Any]:
        from monika.infrastructure.database.repositories.user_preference_repository import (
            SqlAlchemyUserPreferenceRepository,
        )

        return await SqlAlchemyUserPreferenceRepository(self._session).resolve_chart_workspace_config(symbol)
