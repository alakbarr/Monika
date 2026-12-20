"""SQLAlchemy 2.0 adapter implementing domain.ports.analysis_repository.AnalysisDataPort."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence

from sqlalchemy import delete, desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from monika.infrastructure.database.models import (
    AssetAnalysis,
    FVGZone,
    OrderBlock,
    PaperTradeRecord,
    PriceOHLCV,
    StructureBreak,
    SwingPoint,
    SystemConfig,
    TechnicalIndicator,
    TradeOutcome,
    UserPreference,
)
from monika.infrastructure.database.repositories import _analysis_macro_queries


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
        has_canonical = any(getattr(r, "canonical_timestamp", None) is not None for r in rows)
        if has_canonical:
            seen_canonical: set[Any] = set()
            clean_rows: list[Any] = []
            for r in rows:
                canon_ts = getattr(r, "canonical_timestamp", None)
                if canon_ts is None or canon_ts in seen_canonical:
                    continue
                seen_canonical.add(canon_ts)
                clean_rows.append(r)
            rows = clean_rows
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
            except Exception as exc:
                import logging as _logging

                _logging.getLogger(__name__).debug("Ignoring invalid indicator value_json payload: %s", exc)
        return {
            "symbol": getattr(row, "symbol", ""),
            "timeframe": getattr(row, "timeframe", ""),
            "indicator_name": getattr(row, "indicator_name", indicator_name),
            "value": val_json if isinstance(val_json, dict) else {"value": val_json},
            "value_json": getattr(row, "value_json", None),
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
            "analysis_id": row.id,
            "symbol": row.symbol,
            "decision": row.decision,
            "entry_price": getattr(row, "entry_price", None),
            "price_at_analysis": getattr(row, "price_at_analysis", None),
            "entry_zone": getattr(row, "entry_zone", None),
            "stop_loss": getattr(row, "stop_loss", None),
            "take_profit": getattr(row, "take_profit", None),
            "generated_at": getattr(row, "generated_at", None),
            "confluence_factors_json": getattr(row, "confluence_factors_json", None),
            "confidence": getattr(row, "confidence", None),
            "confluence_score": getattr(row, "confluence_score", None),
            "priced_in_score": getattr(row, "priced_in_score", None),
            "rationale": getattr(row, "rationale", None),
            "decision_source": getattr(row, "decision_source", None),
            "source_strategy_id": getattr(row, "source_strategy_id", None),
            "market_regime_at_analysis": getattr(row, "market_regime_at_analysis", None),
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
                "decision_source": getattr(r, "decision_source", None),
                "was_profitable": getattr(r, "was_profitable", None),
                "source_strategy_id": getattr(r, "source_strategy_id", None),
                "pnl_pct": r.pnl_pct,
                "entry_price": r.entry_price,
                "exit_price": r.exit_price,
                "opened_at": r.opened_at,
                "closed_at": r.closed_at,
                "holding_hours": getattr(r, "holding_hours", None),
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
                "decision_source": getattr(r, "decision_source", None),
                "pnl_pct": getattr(r, "pnl_pct", None),
                "was_profitable": getattr(r, "was_profitable", None),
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
                "price_at_analysis": getattr(r, "price_at_analysis", None),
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
        val = getattr(row, "value", None) if row is not None else None
        return str(val) if val is not None else None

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
        if row is not None and hasattr(row, "value"):
            row.value = value
        else:
            self._session.add(SystemConfig(key=key, value=value))
        await self._session.flush()

    upsert_system_config = set_system_config

    async def delete_system_config(self, key: str) -> None:
        await self._session.execute(delete(SystemConfig).where(SystemConfig.key == key))
        await self._session.flush()

    async def get_ohlcv_bars_window(
        self,
        symbol: str,
        timeframe: Optional[str],
        start_time: Optional[datetime] = None,
        end_time: Optional[datetime] = None,
        as_of: Optional[datetime] = None,
        limit: Optional[int] = 100,
        ascending: bool = True,
    ) -> List[Dict[str, Any]]:
        stmt = select(PriceOHLCV).where(PriceOHLCV.symbol == symbol)
        if timeframe:
            stmt = stmt.where(PriceOHLCV.timeframe == timeframe)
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
        return await _analysis_macro_queries.get_active_smc_zones(
            self, symbol, timeframes, as_of, formed_after, direction, limit
        )

    async def get_sr_zones(
        self,
        symbol: str,
        timeframes: Sequence[str],
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        return await _analysis_macro_queries.get_sr_zones(self, symbol, timeframes, as_of)

    async def get_liquidity_zones(
        self,
        symbol: str,
        timeframes: Sequence[str],
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        return await _analysis_macro_queries.get_liquidity_zones(self, symbol, timeframes, as_of)

    async def get_swing_points(
        self,
        symbol: str,
        timeframe: Optional[str] = None,
        timeframes: Optional[Sequence[str]] = None,
        limit: int = 24,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        return await _analysis_macro_queries.get_swing_points(self, symbol, timeframe, timeframes, limit, as_of)

    async def get_latest_pattern_screening(
        self,
        symbol: str,
        as_of: Optional[datetime] = None,
    ) -> Optional[Dict[str, Any]]:
        return await _analysis_macro_queries.get_latest_pattern_screening(self, symbol, as_of)

    async def resolve_chart_workspace_config(self, symbol: str) -> Dict[str, Any]:
        return await _analysis_macro_queries.resolve_chart_workspace_config(self, symbol)

    async def get_latest_fundamental_brief(self, as_of: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
        return await _analysis_macro_queries.get_latest_fundamental_brief(self, as_of)

    async def create_fundamental_brief(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        return await _analysis_macro_queries.create_fundamental_brief(self, payload)

    async def get_latest_news_digest(self, as_of: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
        return await _analysis_macro_queries.get_latest_news_digest(self, as_of)

    async def get_recent_news_items(self, limit: int = 8, as_of: Optional[datetime] = None) -> List[Dict[str, Any]]:
        return await _analysis_macro_queries.get_recent_news_items(self, limit, as_of)

    async def get_recent_symbol_news(
        self,
        symbol: str,
        *,
        since_utc: datetime,
        as_of: Optional[datetime] = None,
        limit: int = 5,
    ) -> List[Dict[str, Any]]:
        return await _analysis_macro_queries.get_recent_symbol_news(
            self, symbol, since_utc=since_utc, as_of=as_of, limit=limit
        )

    async def get_latest_telegram_user_message(self) -> Optional[str]:
        return await _analysis_macro_queries.get_latest_telegram_user_message(self)

    async def get_closed_trades_with_analyses(
        self, limit: int = 30, as_of: Optional[datetime] = None
    ) -> List[Dict[str, Any]]:
        return await _analysis_macro_queries.get_closed_trades_with_analyses(self, limit, as_of)

    async def get_closed_positions(
        self, symbol: Optional[str] = None, as_of: Optional[datetime] = None, limit: int = 100
    ) -> List[Dict[str, Any]]:
        return await _analysis_macro_queries.get_closed_positions(self, symbol, as_of, limit)

    async def get_open_positions(self, limit: int = 100) -> List[Dict[str, Any]]:
        return await _analysis_macro_queries.get_open_positions(self, limit)

    async def get_trade_or_position_for_counterfactual(self, trade_id: int) -> Dict[str, Any]:
        return await _analysis_macro_queries.get_trade_or_position_for_counterfactual(self, trade_id)

    async def save_pattern_screening_cache(self, payload: Dict[str, Any]) -> None:
        return await _analysis_macro_queries.save_pattern_screening_cache(self, payload)

    async def get_latest_fundamental_brief_entity(self, since: Optional[datetime] = None) -> Optional[Any]:
        return await _analysis_macro_queries.get_latest_fundamental_brief_entity(self, since)

    async def delete_fundamental_brief_by_id(self, brief_id: int) -> None:
        return await _analysis_macro_queries.delete_fundamental_brief_by_id(self, brief_id)

    async def get_active_user_market_intel(self, now_dt: datetime) -> List[Dict[str, Any]]:
        return await _analysis_macro_queries.get_active_user_market_intel(self, now_dt)

    async def get_latest_asset_analysis_entity(self, symbol: str, since: Optional[datetime] = None) -> Optional[Any]:
        return await _analysis_macro_queries.get_latest_asset_analysis_entity(self, symbol, since)

    async def create_asset_analysis_entity(self, payload: Dict[str, Any]) -> Any:
        return await _analysis_macro_queries.create_asset_analysis_entity(self, payload)

    async def get_paper_trade_by_analysis_id(self, analysis_id: int) -> Optional[Dict[str, Any]]:
        return await _analysis_macro_queries.get_paper_trade_by_analysis_id(self, analysis_id)

    async def log_prescreen_decision(
        self, symbol: str, decision: str, reason: str, price_at_check: Optional[float] = None
    ) -> None:
        return await _analysis_macro_queries.log_prescreen_decision(self, symbol, decision, reason, price_at_check)
