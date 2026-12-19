# ==============================================================================
# File: infrastructure/database/repositories/service_market_store_repository.py
# ==============================================================================

"""Concrete SQLAlchemy implementation of `ServiceMarketStorePort` (PR R3.2 Wave A)."""

from __future__ import annotations

from datetime import datetime
import json
import logging
from typing import Any, AsyncContextManager, Mapping, Optional, Sequence

from sqlalchemy import desc, select, text

from monika.domain.entities.order import OrderEntity
from monika.domain.entities.position import PositionEntity
from monika.domain.ports.service_market_store_port import ServiceMarketStorePort
from monika.infrastructure.brokers.mt5_order_flow_adapter import Mt5OrderFlowAdapter
from monika.infrastructure.database import db as db_mod
from monika.infrastructure.database.models import (
    AssetAnalysis,
    EconomicCalendar,
    FVGZone,
    LiquidityZone,
    OrderBlock,
    PaperTradeRecord,
    Position,
    PriceOHLCV,
    RiskState,
    StructureBreak,
    TechnicalIndicator,
)
from monika.infrastructure.database.repositories import PositionRepository, SystemConfigRepository
from monika.infrastructure.database.repositories._common import open_repository_tx
from monika.infrastructure.database.repositories.user_preference_repository import (
    CHART_WORKSPACE_CATEGORY,
    SqlAlchemyUserPreferenceRepository,
)

logger = logging.getLogger("TradingAgent.Infrastructure.ServiceMarketStore")


def _open_tx(tx: Optional[object] = None, tx_opener: Optional[object] = None) -> AsyncContextManager[Any]:
    return open_repository_tx(tx=tx, tx_opener=tx_opener, default_opener=lambda: db_mod.AsyncSessionLocal())


async def _fetch_timesfm_cone(session: Any, symbol: str, timeframe: str) -> Optional[dict[str, object]]:
    try:
        from monika.core.config.settings import load_all_config
        from monika.infrastructure.ml.timesfm_engine import TimesFMEngine

        engine = TimesFMEngine(load_all_config())
        tf_upper = str(timeframe or "H1").upper()
        candidates = (
            (tf_upper,)
            if tf_upper in ("H1", "H4", "D1")
            else (("D1", "H4", "H1") if tf_upper in ("W1", "MN1") else ("H1", "H4", "D1"))
        )
        fc = None
        for tf_cand in candidates:
            max_age = 36.0 if tf_cand == "D1" else (18.0 if tf_cand == "H4" else 12.0)
            found = await engine.get_latest_forecast(session, symbol, timeframe=tf_cand, max_age_hours=max_age)
            if found and isinstance(found, dict) and not found.get("is_fallback", False):
                fc = found
                break
        if fc:
            return {
                "generated_at": fc.get("generated_at"),
                "quantiles": fc.get("quantiles", {}),
                "reachability_envelope": fc.get("reachability_envelope", []),
                "horizon_steps": fc.get("horizon_steps", 12),
                "drift": fc.get("drift", 0.0),
            }
    except Exception as exc:
        logger.debug("TimesFM prior forecast lookup fallback for %s: %s", symbol, exc)
    return None


class SqlAlchemyServiceMarketStoreRepository(ServiceMarketStorePort):
    """Concrete SQLAlchemy store backing market, portfolio, order flow, and workspace services."""

    async def probe_db_connectivity(self, *, tx: Optional[object] = None) -> bool:
        try:
            if tx is not None:
                session: Any = tx
                await session.execute(text("SELECT 1"))
            else:
                async with db_mod.get_session() as db_sess:
                    await db_sess.execute(text("SELECT 1"))
            return True
        except Exception as err:
            logger.warning("[ServiceMarketStore] DB connectivity probe failed: %s", err)
            return False

    async def get_open_positions(
        self,
        *,
        symbol: Optional[str] = None,
        is_paper: Optional[bool] = None,
        tx: Optional[object] = None,
    ) -> list[PositionEntity]:
        session: Any = tx
        repo = PositionRepository(session)
        return list(await repo.get_open_positions(symbol=symbol, is_paper=is_paper))

    async def get_closed_positions(
        self,
        *,
        limit: int = 50,
        symbol: Optional[str] = None,
        is_paper: Optional[bool] = None,
        tx: Optional[object] = None,
    ) -> list[PositionEntity]:
        session: Any = tx
        repo = PositionRepository(session)
        return list(await repo.get_closed_positions(limit=limit, symbol=symbol, is_paper=is_paper))

    async def get_portfolio_metrics(
        self,
        *,
        is_paper: Optional[bool] = None,
        tx: Optional[object] = None,
    ) -> dict[str, object]:
        session: Any = tx
        repo = PositionRepository(session)
        return dict(await repo.get_portfolio_metrics(is_paper=is_paper))

    async def get_active_orders(
        self,
        *,
        symbol: Optional[str] = None,
        limit: int = 50,
        tx: Optional[object] = None,
    ) -> list[OrderEntity]:
        session: Any = tx
        repo = PositionRepository(session)
        return list(await repo.get_active_orders(symbol=symbol, limit=limit))

    async def get_recent_order_logs(
        self,
        *,
        limit: int = 50,
        action: Optional[str] = None,
        tx: Optional[object] = None,
    ) -> list[object]:
        session: Any = tx
        repo = PositionRepository(session)
        return list(await repo.get_recent_order_logs(limit=limit, action=action))

    async def list_ohlcv_bars(
        self,
        symbol: str,
        timeframe: str,
        *,
        limit: int = 100,
        as_of: Optional[datetime] = None,
        tx: Optional[object] = None,
    ) -> list[dict[str, object]]:
        session: Any = tx
        if session is None:
            return []
        stmt = select(PriceOHLCV).where(
            PriceOHLCV.symbol == symbol.upper(),
            PriceOHLCV.timeframe == timeframe.upper(),
        )
        if as_of is not None:
            stmt = stmt.where(PriceOHLCV.timestamp <= as_of)
        rows = list((await session.execute(stmt.order_by(desc(PriceOHLCV.timestamp)).limit(limit))).scalars().all())
        return [
            {
                "symbol": r.symbol,
                "timeframe": r.timeframe,
                "open": float(r.open),
                "high": float(r.high),
                "low": float(r.low),
                "close": float(r.close),
                "volume": float(r.volume or 0.0),
                "timestamp": r.timestamp,
                "canonical_timestamp": getattr(r, "canonical_timestamp", None),
            }
            for r in reversed(rows)
        ]

    async def list_upcoming_calendar_events(
        self,
        *,
        as_of: datetime,
        currencies: Optional[Sequence[str]] = None,
        impact_levels: Optional[Sequence[str]] = None,
        limit: int = 20,
        tx: Optional[object] = None,
    ) -> list[dict[str, object]]:
        session: Any = tx
        if session is None:
            return []
        stmt = select(EconomicCalendar).where(EconomicCalendar.event_time >= as_of)
        if currencies:
            stmt = stmt.where(EconomicCalendar.currency.in_([c.upper() for c in currencies]))
        if impact_levels:
            stmt = stmt.where(EconomicCalendar.impact.in_([i.lower() for i in impact_levels]))
        rows = (await session.execute(stmt.order_by(EconomicCalendar.event_time.asc()).limit(limit))).scalars().all()
        return [
            {
                "event_name": r.event_name,
                "currency": r.currency,
                "impact": r.impact,
                "actual": r.actual,
                "forecast": r.forecast,
                "previous": r.previous,
                "event_time": r.event_time,
            }
            for r in rows
        ]

    async def fetch_dom_books_for_client(
        self,
        symbol: str,
        *,
        broker_client: object,
    ) -> list[object]:
        adapter = Mt5OrderFlowAdapter(mt5_client=broker_client)
        books = await adapter.fetch_dom_books(symbol)
        return list(books) if books else []

    async def get_latest_order_flow_json(
        self,
        symbol: str,
        *,
        as_of: Optional[datetime] = None,
        tx: Optional[object] = None,
    ) -> Optional[str]:
        session: Any = tx
        if session is None:
            return None
        stmt = (
            select(TechnicalIndicator)
            .where(TechnicalIndicator.symbol == symbol)
            .where(TechnicalIndicator.indicator_name == "ORDER_FLOW_SNAPSHOT")
        )
        if as_of is not None:
            stmt = stmt.where(TechnicalIndicator.timestamp <= as_of)
        row = (await session.execute(stmt.order_by(TechnicalIndicator.timestamp.desc()).limit(1))).scalar_one_or_none()
        raw = getattr(row, "value_json", None) if row is not None else None
        return str(raw) if raw else None

    async def get_technical_indicators_snapshot_rows(
        self,
        symbol: str,
        timeframe: str,
        *,
        limit: int = 20,
        tx_opener: Optional[object] = None,
    ) -> tuple[dict[str, object], bool]:
        async with _open_tx(tx_opener=tx_opener) as session:
            rows = (
                (
                    await session.execute(
                        select(TechnicalIndicator)
                        .where(TechnicalIndicator.symbol == symbol)
                        .where(TechnicalIndicator.timeframe == timeframe)
                        .order_by(TechnicalIndicator.timestamp.desc())
                        .limit(limit)
                    )
                )
                .scalars()
                .all()
            )
            indicators_map: dict[str, object] = {}
            for r in rows:
                if r.indicator_name not in indicators_map:
                    try:
                        val = json.loads(r.value_json) if isinstance(r.value_json, str) else r.value_json
                    except Exception:
                        val = r.value_json
                    indicators_map[r.indicator_name] = {
                        "value": val,
                        "timestamp": r.timestamp.isoformat() if r.timestamp else None,
                    }
            return indicators_map, bool(indicators_map)

    async def get_market_structure_snapshot(
        self,
        symbol: str,
        timeframe: str,
        *,
        include_liquidity: bool = False,
        tx: Optional[object] = None,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]:
        async with _open_tx(tx=tx, tx_opener=tx_opener) as session:
            ob_rows = (
                (
                    await session.execute(
                        select(OrderBlock)
                        .where(OrderBlock.symbol == symbol)
                        .where(OrderBlock.timeframe == timeframe)
                        .where(OrderBlock.mitigated_at.is_(None))
                        .order_by(OrderBlock.formed_at.desc())
                        .limit(10)
                    )
                )
                .scalars()
                .all()
            )
            sb_rows = (
                (
                    await session.execute(
                        select(StructureBreak)
                        .where(StructureBreak.symbol == symbol)
                        .where(StructureBreak.timeframe == timeframe)
                        .order_by(StructureBreak.formed_at.desc())
                        .limit(10)
                    )
                )
                .scalars()
                .all()
            )
            fvg_rows = (
                (
                    await session.execute(
                        select(FVGZone)
                        .where(FVGZone.symbol == symbol)
                        .where(FVGZone.timeframe == timeframe)
                        .where(FVGZone.filled_at.is_(None))
                        .order_by(FVGZone.formed_at.desc())
                        .limit(10)
                    )
                )
                .scalars()
                .all()
            )
            liq_rows = (
                (
                    await session.execute(
                        select(LiquidityZone)
                        .where(LiquidityZone.symbol == symbol)
                        .where(LiquidityZone.timeframe == timeframe)
                        .order_by(LiquidityZone.identified_at.desc())
                        .limit(10)
                    )
                )
                .scalars()
                .all()
                if include_liquidity
                else []
            )
            timesfm_cone = await _fetch_timesfm_cone(session, symbol, timeframe)
            return {
                "order_blocks": [
                    {
                        "id": ob.id,
                        "direction": ob.direction,
                        "price_high": float(ob.price_high),
                        "price_low": float(ob.price_low),
                        "formed_at": ob.formed_at.isoformat() if ob.formed_at else None,
                    }
                    for ob in ob_rows
                ],
                "structure_breaks": [
                    {
                        "id": sb.id,
                        "type": sb.type,
                        "direction": sb.direction,
                        "price": float(sb.price),
                        "time": int(sb.formed_at.timestamp())
                        if sb.formed_at and hasattr(sb.formed_at, "timestamp")
                        else None,
                        "formed_at": sb.formed_at.isoformat() if sb.formed_at else None,
                    }
                    for sb in sb_rows
                ],
                "fair_value_gaps": [
                    {
                        "id": f.id,
                        "direction": f.direction,
                        "gap_high": float(f.gap_high),
                        "gap_low": float(f.gap_low),
                        "formed_at": f.formed_at.isoformat() if f.formed_at else None,
                    }
                    for f in fvg_rows
                ],
                "liquidity_zones": [
                    {
                        "id": lq.id,
                        "type": lq.type,
                        "price": round((float(lq.zone_high) + float(lq.zone_low)) / 2.0, 5),
                        "zone_high": float(lq.zone_high),
                        "zone_low": float(lq.zone_low),
                        "identified_at": lq.identified_at.isoformat() if lq.identified_at else None,
                    }
                    for lq in liq_rows
                ],
                "timesfm_cone": timesfm_cone,
            }

    async def get_chart_workspace_bundle(
        self,
        *,
        tx: Optional[object] = None,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]:
        async with _open_tx(tx=tx, tx_opener=tx_opener) as session:
            repo = SqlAlchemyUserPreferenceRepository(session)
            return dict(await repo.get_chart_workspace_bundle())

    async def resolve_chart_workspace_config(
        self,
        symbol: str,
        *,
        tx: Optional[object] = None,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]:
        async with _open_tx(tx=tx, tx_opener=tx_opener) as session:
            repo = SqlAlchemyUserPreferenceRepository(session)
            return dict(await repo.resolve_chart_workspace_config(symbol))

    async def save_chart_workspace_preference(
        self,
        key: str,
        config: Mapping[str, object],
        *,
        tx: Optional[object] = None,
        tx_opener: Optional[object] = None,
    ) -> None:
        async with _open_tx(tx=tx, tx_opener=tx_opener) as session:
            repo = SqlAlchemyUserPreferenceRepository(session)
            await repo.set_preference(CHART_WORKSPACE_CATEGORY, key, dict(config))
            await session.commit()

    async def delete_chart_workspace_preference(
        self,
        key: str,
        *,
        tx: Optional[object] = None,
        tx_opener: Optional[object] = None,
    ) -> None:
        async with _open_tx(tx=tx, tx_opener=tx_opener) as session:
            repo = SqlAlchemyUserPreferenceRepository(session)
            await repo.delete_preference(CHART_WORKSPACE_CATEGORY, key)
            await session.commit()

    async def load_chart_workspace_db_bundle(
        self,
        symbol: str,
        *,
        timeframe: Optional[str] = None,
        fetch_count: int = 470,
        need_candles: bool = True,
        tx: Optional[object] = None,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]:
        async with _open_tx(tx=tx, tx_opener=tx_opener) as session:
            pref_repo = SqlAlchemyUserPreferenceRepository(session)
            raw_ws_cfg = await pref_repo.resolve_chart_workspace_config(symbol)
            tf = (timeframe or str(raw_ws_cfg.get("timeframe") or "H4")).strip().upper()
            candles: list[dict[str, object]] = []
            if need_candles:
                res_ohlcv = await session.execute(
                    select(PriceOHLCV)
                    .where(PriceOHLCV.symbol == symbol)
                    .where(PriceOHLCV.timeframe == tf)
                    .order_by(PriceOHLCV.timestamp.desc())
                    .limit(fetch_count)
                )
                for r in reversed(res_ohlcv.scalars().all()):
                    ts = r.canonical_timestamp or r.timestamp
                    t_val = int(ts.timestamp())
                    candles.append(
                        {
                            "time": t_val,
                            "open": float(r.open),
                            "high": float(r.high),
                            "low": float(r.low),
                            "close": float(r.close),
                            "volume": float(r.volume or 0.0),
                        }
                    )

            smc = await self.get_market_structure_snapshot(
                symbol,
                tf,
                include_liquidity=True,
                tx=session,
            )

            active_positions: list[dict[str, object]] = []
            seen_tickets: set[int] = set()
            pos_rows = (
                (
                    await session.execute(
                        select(Position)
                        .where(Position.symbol == symbol)
                        .where(Position.status.ilike("open"))
                        .order_by(Position.opened_at.desc())
                    )
                )
                .scalars()
                .all()
            )
            for p in pos_rows:
                ticket = p.mt5_ticket or p.id
                seen_tickets.add(int(ticket))
                sl_v = float(p.sl) if p.sl is not None else None
                tp_v = float(p.tp) if p.tp is not None else None
                pnl_v = float(p.pnl) if p.pnl is not None else 0.0
                active_positions.append(
                    {
                        "id": p.id,
                        "ticket": ticket,
                        "symbol": symbol,
                        "direction": (p.direction or "BUY").lower(),
                        "volume": float(p.volume),
                        "entry_price": float(p.entry_price),
                        "sl": sl_v,
                        "tp": tp_v,
                        "stop_loss": sl_v,
                        "take_profit": tp_v,
                        "pnl": pnl_v,
                        "unrealized_pnl": pnl_v,
                    }
                )

            paper_rows = (
                (
                    await session.execute(
                        select(PaperTradeRecord)
                        .where(PaperTradeRecord.symbol == symbol)
                        .where(PaperTradeRecord.status.ilike("open"))
                        .order_by(PaperTradeRecord.opened_at.desc())
                    )
                )
                .scalars()
                .all()
            )
            ref_equity: Optional[float] = None
            if paper_rows:
                risk_row = (
                    await session.execute(select(RiskState).order_by(RiskState.date.desc()).limit(1))
                ).scalar_one_or_none()
                cfg_repo = SystemConfigRepository(session)
                bal_cfg = await cfg_repo.get("account_balance") or await cfg_repo.get("initial_balance")
                if bal_cfg:
                    try:
                        b_val = float(bal_cfg)
                        if b_val > 0:
                            ref_equity = b_val
                    except (ValueError, TypeError) as exc:
                        logger.debug("Ignoring non-numeric initial paper balance %r: %s", bal_cfg, exc)
                if ref_equity is None and risk_row and getattr(risk_row, "starting_equity", None):
                    sb_val = float(risk_row.starting_equity)
                    if sb_val > 0:
                        ref_equity = sb_val
                if ref_equity is not None and risk_row and risk_row.daily_pnl is not None:
                    ref_equity = max(1.0, ref_equity + float(risk_row.daily_pnl))
            for pt in paper_rows:
                ticket = pt.id
                if ticket in seen_tickets:
                    continue
                sl_v = float(pt.stop_loss) if pt.stop_loss is not None else None
                tp_v = float(pt.take_profit) if pt.take_profit is not None else None
                pnl_pct_v = float(pt.pnl_pct) if pt.pnl_pct is not None else None
                pnl_usd_v = (
                    round(ref_equity * (pnl_pct_v / 100.0), 2)
                    if (ref_equity is not None and pnl_pct_v is not None)
                    else None
                )
                active_positions.append(
                    {
                        "id": pt.id,
                        "ticket": ticket,
                        "symbol": symbol,
                        "direction": (pt.direction or "BUY").lower(),
                        "volume": float(pt.requested_lot or 0.01),
                        "entry_price": float(pt.entry_price),
                        "sl": sl_v,
                        "tp": tp_v,
                        "stop_loss": sl_v,
                        "take_profit": tp_v,
                        "pnl": pnl_usd_v,
                        "unrealized_pnl": pnl_usd_v,
                        "pnl_pct": pnl_pct_v,
                    }
                )

            latest_row = (
                await session.execute(
                    select(AssetAnalysis)
                    .where(AssetAnalysis.symbol == symbol)
                    .where(AssetAnalysis.decision.in_(["buy", "sell", "BUY", "SELL"]))
                    .order_by(AssetAnalysis.generated_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if latest_row is None:
                latest_row = (
                    await session.execute(
                        select(AssetAnalysis)
                        .where(AssetAnalysis.symbol == symbol)
                        .order_by(AssetAnalysis.generated_at.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()

            latest_ai_proposal: Optional[dict[str, object]] = None
            if latest_row is not None:
                ts = getattr(latest_row, "timestamp", None) or getattr(latest_row, "generated_at", None)
                act = getattr(latest_row, "proposed_action", None) or getattr(latest_row, "decision", None) or "HOLD"
                entry_val: Optional[float] = None
                raw_entry_attr = getattr(latest_row, "entry_price", None)
                if isinstance(raw_entry_attr, (int, float)):
                    entry_val = float(raw_entry_attr)
                elif getattr(latest_row, "entry_zone", None):
                    try:
                        ez = json.loads(str(latest_row.entry_zone))
                        if isinstance(ez, dict) and isinstance(ez.get("price"), (int, float)):
                            entry_val = float(ez["price"])
                    except Exception as exc:
                        logger.debug("Ignoring malformed entry_zone JSON on latest analysis: %s", exc)
                raw_paa = getattr(latest_row, "price_at_analysis", None)
                if entry_val is None and isinstance(raw_paa, (int, float)):
                    entry_val = float(raw_paa)
                sl_v = float(latest_row.stop_loss) if latest_row.stop_loss is not None else None
                tp_v = float(latest_row.take_profit) if latest_row.take_profit is not None else None
                latest_ai_proposal = {
                    "analysis_id": latest_row.id,
                    "symbol": symbol,
                    "decision": str(act).lower(),
                    "action": str(act).upper(),
                    "entry_price": entry_val,
                    "sl": sl_v,
                    "tp": tp_v,
                    "stop_loss": sl_v,
                    "take_profit": tp_v,
                    "confidence": float(latest_row.confidence) if latest_row.confidence is not None else None,
                    "confluence_score": int(latest_row.confluence_score)
                    if latest_row.confluence_score is not None
                    else None,
                    "generated_at": ts.isoformat() if ts is not None else None,
                    "created_at": ts.isoformat() if ts is not None else None,
                }

            return {
                "raw_workspace_config": raw_ws_cfg,
                "candles": candles,
                "smc": smc,
                "active_positions": active_positions,
                "latest_ai_proposal": latest_ai_proposal,
            }


__all__ = ["SqlAlchemyServiceMarketStoreRepository"]
