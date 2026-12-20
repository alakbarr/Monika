"""SMC, macro, fundamental brief, news, and position query helpers for SqlAlchemyAnalysisDataRepository."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence

from sqlalchemy import desc, or_, select

from monika.infrastructure.database.models import (
    AssetAnalysis,
    FVGZone,
    LiquidityZone,
    OrderBlock,
    PaperTradeRecord,
    PatternScreeningCache,
    SRZone,
    StructureBreak,
    SwingPoint,
)


async def get_active_smc_zones(
    repo: Any,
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

    sb_rows = (await repo._session.execute(sb_stmt.order_by(sb_order).limit(limit))).scalars().all()
    ob_rows = (await repo._session.execute(ob_stmt.order_by(ob_order).limit(limit))).scalars().all()
    fvg_rows = (await repo._session.execute(fvg_stmt.order_by(fvg_order).limit(limit))).scalars().all()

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
    repo: Any,
    symbol: str,
    timeframes: Sequence[str],
    as_of: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    stmt = select(SRZone).where(SRZone.symbol == symbol, SRZone.timeframe.in_(list(timeframes)))
    if as_of is not None:
        stmt = stmt.where(or_(SRZone.last_touched.is_(None), SRZone.last_touched <= as_of))
    rows = (await repo._session.execute(stmt)).scalars().all()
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
    repo: Any,
    symbol: str,
    timeframes: Sequence[str],
    as_of: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    stmt = select(LiquidityZone).where(LiquidityZone.symbol == symbol, LiquidityZone.timeframe.in_(list(timeframes)))
    if as_of is not None:
        stmt = stmt.where(LiquidityZone.identified_at <= as_of)
    rows = (await repo._session.execute(stmt)).scalars().all()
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
    repo: Any,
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
    rows = (await repo._session.execute(stmt.order_by(desc(SwingPoint.timestamp)).limit(limit))).scalars().all()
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
    repo: Any,
    symbol: str,
    as_of: Optional[datetime] = None,
) -> Optional[Dict[str, Any]]:
    stmt = select(PatternScreeningCache).where(PatternScreeningCache.symbol == symbol)
    if as_of is not None:
        stmt = stmt.where(PatternScreeningCache.screened_at <= as_of)
    row = (
        await repo._session.execute(stmt.order_by(desc(PatternScreeningCache.screened_at)).limit(1))
    ).scalar_one_or_none()
    if row is None:
        return None
    return {
        "confidence": getattr(row, "confidence", ""),
        "overall_bias": getattr(row, "overall_bias", "neutral"),
        "screened_at": getattr(row, "screened_at", None),
    }


async def resolve_chart_workspace_config(repo: Any, symbol: str) -> Dict[str, Any]:
    from monika.infrastructure.database.repositories.user_preference_repository import (
        SqlAlchemyUserPreferenceRepository,
    )

    return await SqlAlchemyUserPreferenceRepository(repo._session).resolve_chart_workspace_config(symbol)


def _extract_currency_bias(row: Any) -> Dict[str, Any]:
    raw_bias = getattr(row, "currency_bias", None)
    return raw_bias if isinstance(raw_bias, dict) else {}


async def get_latest_fundamental_brief(repo: Any, as_of: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    from monika.infrastructure.database.models import FundamentalBrief

    stmt = select(FundamentalBrief)
    if as_of is not None:
        stmt = stmt.where(FundamentalBrief.generated_at <= as_of)
    row = (
        await repo._session.execute(stmt.order_by(desc(FundamentalBrief.generated_at)).limit(1))
    ).scalar_one_or_none()
    if row is None:
        return None
    cur_bias = _extract_currency_bias(row)
    return {
        "id": getattr(row, "id", None),
        "generated_at": getattr(row, "generated_at", None),
        "valid_until": getattr(row, "valid_until", None),
        "content_markdown": getattr(row, "content_markdown", None),
        "structured_json": getattr(row, "structured_json", None),
        "confidence": getattr(row, "confidence", None),
        "risk_sentiment": getattr(row, "risk_sentiment", None),
        "macro_regime": getattr(row, "macro_regime", None),
        "currency_bias": cur_bias,
    }


async def create_fundamental_brief(repo: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    from monika.infrastructure.database.models import FundamentalBrief

    row = FundamentalBrief(**payload)
    repo._session.add(row)
    await repo._session.commit()
    await repo._session.refresh(row)
    cur_bias = _extract_currency_bias(row)
    return {
        "id": getattr(row, "id", None),
        "generated_at": getattr(row, "generated_at", None),
        "valid_until": getattr(row, "valid_until", None),
        "content_markdown": getattr(row, "content_markdown", None),
        "structured_json": getattr(row, "structured_json", None),
        "confidence": getattr(row, "confidence", None),
        "risk_sentiment": getattr(row, "risk_sentiment", None),
        "macro_regime": getattr(row, "macro_regime", None),
        "currency_bias": cur_bias,
    }


async def get_latest_news_digest(repo: Any, as_of: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    from monika.infrastructure.database.models import NewsDigest

    stmt = select(NewsDigest)
    if as_of is not None:
        stmt = stmt.where(NewsDigest.generated_at <= as_of)
    row = (await repo._session.execute(stmt.order_by(desc(NewsDigest.generated_at)).limit(1))).scalar_one_or_none()
    if row is None:
        return None
    return {
        "id": getattr(row, "id", None),
        "generated_at": getattr(row, "generated_at", None),
        "content_markdown": getattr(row, "content_markdown", None),
        "structured_json": getattr(row, "structured_json", None),
    }


async def get_recent_news_items(repo: Any, limit: int = 8, as_of: Optional[datetime] = None) -> List[Dict[str, Any]]:
    from monika.infrastructure.database.models import NewsItem

    stmt = select(NewsItem)
    if as_of is not None:
        stmt = stmt.where(NewsItem.fetched_at <= as_of)
    rows = (await repo._session.execute(stmt.order_by(desc(NewsItem.fetched_at)).limit(limit))).scalars().all()
    return [
        {
            "id": getattr(r, "id", None),
            "title": getattr(r, "title", None),
            "summary": getattr(r, "summary", None),
            "source": getattr(r, "source", None),
            "url": getattr(r, "url", None),
            "fetched_at": getattr(r, "fetched_at", None),
            "published_at": getattr(r, "published_at", None),
        }
        for r in rows
    ]


async def get_recent_symbol_news(
    repo: Any,
    symbol: str,
    *,
    since_utc: datetime,
    as_of: Optional[datetime] = None,
    limit: int = 5,
) -> List[Dict[str, Any]]:
    from monika.domain.market.instrument_identity import canonical_symbol
    from monika.infrastructure.database.models import NewsItem

    raw_sym = str(symbol or "").strip().upper()
    canon = canonical_symbol(raw_sym).lstrip("#").split(".", 1)[0].upper()
    tokens = [tok for tok in dict.fromkeys([raw_sym, canon]) if len(tok) >= 2]
    if not tokens:
        return []
    conds = []
    for tok in tokens:
        conds.append(NewsItem.currency_tags.ilike(f"%{tok}%"))
        conds.append(NewsItem.title.ilike(f"%{tok}%"))
    stmt = select(NewsItem).where(NewsItem.fetched_at >= since_utc).where(or_(*conds))
    if as_of is not None:
        stmt = stmt.where(NewsItem.fetched_at <= as_of)
    rows = (
        (await repo._session.execute(stmt.order_by(desc(NewsItem.fetched_at)).limit(max(1, int(limit)))))
        .scalars()
        .all()
    )
    return [
        {
            "id": getattr(r, "id", None),
            "title": str(getattr(r, "title", "") or "")[:160],
            "summary": str(getattr(r, "summary", "") or "")[:160],
            "impact": getattr(r, "impact", None),
            "sentiment": getattr(r, "sentiment", None),
            "fetched_at": getattr(r, "fetched_at", None),
        }
        for r in rows
    ]


async def get_latest_telegram_user_message(repo: Any) -> Optional[str]:
    from monika.infrastructure.database.models import TelegramConversation

    row = (
        await repo._session.execute(
            select(TelegramConversation)
            .where(TelegramConversation.role == "user")
            .order_by(desc(TelegramConversation.timestamp))
            .limit(1)
        )
    ).scalar_one_or_none()
    return getattr(row, "message", None) if row is not None else None


async def get_closed_trades_with_analyses(
    repo: Any, limit: int = 30, as_of: Optional[datetime] = None
) -> List[Dict[str, Any]]:
    stmt = (
        select(PaperTradeRecord, AssetAnalysis)
        .outerjoin(AssetAnalysis, PaperTradeRecord.analysis_id == AssetAnalysis.id)
        .where(PaperTradeRecord.status == "closed")
        .where(PaperTradeRecord.exit_reason.in_(["sl_hit", "tp_hit"]))
    )
    if as_of is not None:
        stmt = stmt.where(PaperTradeRecord.closed_at <= as_of)
    stmt = stmt.order_by(PaperTradeRecord.closed_at.desc()).limit(limit)
    rows = (await repo._session.execute(stmt)).all()
    out: List[Dict[str, Any]] = []
    for t, a in rows:
        out.append(
            {
                "trade": {
                    "symbol": getattr(t, "symbol", None),
                    "exit_reason": getattr(t, "exit_reason", None),
                    "pnl_pct": getattr(t, "pnl_pct", None),
                    "decision_source": getattr(t, "decision_source", None),
                },
                "analysis": (
                    {
                        "confidence": getattr(a, "confidence", None),
                        "decision_source": getattr(a, "decision_source", None),
                        "source_strategy_id": getattr(a, "source_strategy_id", None),
                    }
                    if a is not None
                    else None
                ),
            }
        )
    return out


async def get_closed_positions(
    repo: Any, symbol: Optional[str] = None, as_of: Optional[datetime] = None, limit: int = 100
) -> List[Dict[str, Any]]:
    from monika.infrastructure.database.models import Position

    stmt = select(Position).where(Position.status == "closed")
    if symbol:
        stmt = stmt.where(Position.symbol == symbol)
    if as_of is not None:
        stmt = stmt.where(Position.opened_at <= as_of)
    rows = (await repo._session.execute(stmt.limit(limit))).scalars().all()
    return [
        {
            "symbol": getattr(r, "symbol", None),
            "pnl": getattr(r, "pnl", None),
            "opened_at": getattr(r, "opened_at", None),
        }
        for r in rows
    ]


async def get_open_positions(repo: Any, limit: int = 100) -> List[Dict[str, Any]]:
    from monika.infrastructure.database.models import Position

    rows = (await repo._session.execute(select(Position).where(Position.status == "open").limit(limit))).scalars().all()
    return [{"symbol": getattr(r, "symbol", None)} for r in rows]


async def get_trade_or_position_for_counterfactual(repo: Any, trade_id: int) -> Dict[str, Any]:
    from monika.infrastructure.database.models import Position

    trade = await repo._session.get(PaperTradeRecord, trade_id)
    pos = None
    if trade is None:
        pos = (
            await repo._session.execute(
                select(Position).where((Position.mt5_ticket == trade_id) | (Position.id == trade_id))
            )
        ).scalar_one_or_none()
    return {
        "trade": (
            {
                "symbol": getattr(trade, "symbol", None),
                "direction": getattr(trade, "direction", None),
                "entry_price": getattr(trade, "entry_price", None),
                "stop_loss": getattr(trade, "stop_loss", None),
                "take_profit": getattr(trade, "take_profit", None),
                "exit_price": getattr(trade, "exit_price", None),
                "lot_size": getattr(trade, "lot_size", None),
                "exit_reason": getattr(trade, "exit_reason", None),
                "opened_at": getattr(trade, "opened_at", None),
                "closed_at": getattr(trade, "closed_at", None),
            }
            if trade is not None
            else None
        ),
        "position": (
            {
                "symbol": getattr(pos, "symbol", None),
                "direction": getattr(pos, "direction", None),
                "entry_price": getattr(pos, "entry_price", None),
                "sl": getattr(pos, "sl", None),
                "tp": getattr(pos, "tp", None),
                "exit_price": getattr(pos, "exit_price", None),
                "volume": getattr(pos, "volume", None),
                "pnl": getattr(pos, "pnl", None),
                "exit_reason": getattr(pos, "exit_reason", None),
                "opened_at": getattr(pos, "opened_at", None),
                "closed_at": getattr(pos, "closed_at", None),
            }
            if pos is not None
            else None
        ),
    }


async def save_pattern_screening_cache(repo: Any, payload: Dict[str, Any]) -> None:
    from monika.infrastructure.database.models import PatternScreeningCache

    repo._session.add(PatternScreeningCache(**payload))
    await repo._session.commit()


async def get_latest_fundamental_brief_entity(repo: Any, since: Optional[datetime] = None) -> Optional[Any]:
    from monika.infrastructure.database.models import FundamentalBrief

    stmt = select(FundamentalBrief)
    if since is not None:
        stmt = stmt.where(FundamentalBrief.generated_at >= since)
    return (
        await repo._session.execute(stmt.order_by(desc(FundamentalBrief.generated_at)).limit(1))
    ).scalar_one_or_none()


async def delete_fundamental_brief_by_id(repo: Any, brief_id: int) -> None:
    from sqlalchemy import delete

    from monika.infrastructure.database.models import FundamentalBrief

    await repo._session.execute(delete(FundamentalBrief).where(FundamentalBrief.id == brief_id))
    await repo._session.commit()


async def get_active_user_market_intel(repo: Any, now_dt: datetime) -> List[Dict[str, Any]]:
    from sqlalchemy import or_

    from monika.infrastructure.database.models import UserMarketIntel

    rows = (
        (
            await repo._session.execute(
                select(UserMarketIntel)
                .where(
                    UserMarketIntel.is_active == True,
                    or_(UserMarketIntel.expires_at.is_(None), UserMarketIntel.expires_at > now_dt),
                )
                .order_by(UserMarketIntel.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    return [
        {
            "id": getattr(r, "id", None),
            "intel_type": getattr(r, "intel_type", ""),
            "directive": getattr(r, "directive", ""),
            "title": getattr(r, "title", ""),
            "summary": getattr(r, "summary", ""),
            "affected_symbols": getattr(r, "affected_symbols", ""),
            "affected_symbols_list": (
                r.affected_symbols_list
                if hasattr(r, "affected_symbols_list")
                else [s.strip() for s in (getattr(r, "affected_symbols", "") or "").split(",") if s.strip()]
            ),
            "created_at": getattr(r, "created_at", None),
            "expires_at": getattr(r, "expires_at", None),
        }
        for r in rows
    ]


async def get_latest_asset_analysis_entity(repo: Any, symbol: str, since: Optional[datetime] = None) -> Optional[Any]:
    stmt = select(AssetAnalysis).where(AssetAnalysis.symbol == symbol)
    if since is not None:
        stmt = stmt.where(AssetAnalysis.generated_at >= since)
    return (await repo._session.execute(stmt.order_by(desc(AssetAnalysis.generated_at)).limit(1))).scalar_one_or_none()


async def create_asset_analysis_entity(repo: Any, payload: Dict[str, Any]) -> Any:
    row = AssetAnalysis(**payload)
    repo._session.add(row)
    await repo._session.commit()
    return row


async def get_paper_trade_by_analysis_id(repo: Any, analysis_id: int) -> Optional[Dict[str, Any]]:
    row = (
        await repo._session.execute(
            select(PaperTradeRecord)
            .where(PaperTradeRecord.analysis_id == analysis_id)
            .order_by(desc(PaperTradeRecord.opened_at))
            .limit(1)
        )
    ).scalar_one_or_none()
    if row is None:
        return None
    return {
        "id": getattr(row, "id", None),
        "symbol": getattr(row, "symbol", None),
        "status": getattr(row, "status", None),
        "exit_reason": getattr(row, "exit_reason", None),
        "pnl_pct": getattr(row, "pnl_pct", None),
        "holding_hours": getattr(row, "holding_hours", None),
        "entry_price": getattr(row, "entry_price", None),
        "opened_at": getattr(row, "opened_at", None),
    }


async def log_prescreen_decision(
    repo: Any, symbol: str, decision: str, reason: str, price_at_check: Optional[float] = None
) -> None:
    from monika.infrastructure.database.models import PrescreenLog

    repo._session.add(
        PrescreenLog(
            symbol=symbol,
            decision=decision,
            reason=reason,
            price_at_check=price_at_check,
        )
    )
    await repo._session.commit()
