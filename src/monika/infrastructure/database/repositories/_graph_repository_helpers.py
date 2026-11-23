# ==============================================================================
# File: infrastructure/database/repositories/_graph_repository_helpers.py
# ==============================================================================

"""
Query helper functions delegated to by `SqlAlchemyGraphRepository` (PR R3.5 Slice D2).

Uses plain module-level async functions (composition/delegation, no Mixin classes)
to keep `graph_repository.py` concise and well under the 650-LOC threshold.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import and_, func, or_, select

from monika.domain.ports.graph_store_port import (
    GraphPositionSnapshot,
    GraphRiskStateSnapshot,
)
from monika.infrastructure.database.models import (
    DXYData,
    EconomicCalendar,
    OrderBlock,
    PaperTradeRecord,
    Position,
    PriceOHLCV,
    RiskState,
    SwingPoint,
    UserMarketIntel,
    VIXData,
)


def as_optional_float(value: object) -> Optional[float]:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return None


def as_optional_int(value: object) -> Optional[int]:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


async def fetch_calendar_fetch_time(*, as_of: datetime, session: Any) -> Optional[datetime]:
    max_fetched = (
        await session.execute(select(func.max(EconomicCalendar.fetched_at)).where(EconomicCalendar.fetched_at <= as_of))
    ).scalar_one_or_none()
    if not isinstance(max_fetched, datetime):
        return None
    return max_fetched.replace(tzinfo=timezone.utc) if max_fetched.tzinfo is None else max_fetched


async def check_calendar_coverage(*, window_start: datetime, window_end: datetime, session: Any) -> bool:
    future_cov = (
        await session.execute(
            select(EconomicCalendar.id)
            .where(EconomicCalendar.event_time >= window_start)
            .where(EconomicCalendar.event_time <= window_end)
            .limit(1)
        )
    ).scalar_one_or_none()
    return future_cov is not None


async def fetch_structural_sl_levels(
    *,
    symbol: str,
    direction: str,
    as_of: datetime,
    limit: int,
    session: Any,
) -> list[float]:
    if not hasattr(session, "execute"):
        return []
    dec = direction.lower()
    if dec == "buy":
        swing_stmt = (
            select(SwingPoint.price)
            .where(SwingPoint.symbol == symbol)
            .where(SwingPoint.type.in_(["low", "SWING_LOW", "LL", "HL"]))
            .where(SwingPoint.timestamp <= as_of)
            .order_by(SwingPoint.timestamp.desc())
            .limit(limit)
        )
        ob_stmt = (
            select(OrderBlock.price_low)
            .where(OrderBlock.symbol == symbol)
            .where(OrderBlock.direction.in_(["bullish", "BULLISH", "demand", "DEMAND"]))
            .where(OrderBlock.formed_at <= as_of)
            .order_by(OrderBlock.formed_at.desc())
            .limit(limit)
        )
    elif dec == "sell":
        swing_stmt = (
            select(SwingPoint.price)
            .where(SwingPoint.symbol == symbol)
            .where(SwingPoint.type.in_(["high", "SWING_HIGH", "HH", "LH"]))
            .where(SwingPoint.timestamp <= as_of)
            .order_by(SwingPoint.timestamp.desc())
            .limit(limit)
        )
        ob_stmt = (
            select(OrderBlock.price_high)
            .where(OrderBlock.symbol == symbol)
            .where(OrderBlock.direction.in_(["bearish", "BEARISH", "supply", "SUPPLY"]))
            .where(OrderBlock.formed_at <= as_of)
            .order_by(OrderBlock.formed_at.desc())
            .limit(limit)
        )
    else:
        return []

    swing_pts = (await session.execute(swing_stmt)).scalars().all()
    ob_pts = (await session.execute(ob_stmt)).scalars().all()
    levels: list[float] = []
    for pt in list(swing_pts) + list(ob_pts):
        val = as_optional_float(pt)
        if val is not None:
            levels.append(val)
    return levels


async def fetch_latest_price_close(
    *,
    symbol: str,
    timeframe: str,
    as_of: datetime,
    session: Any,
) -> Optional[float]:
    bar_close = (
        await session.execute(
            select(PriceOHLCV.close)
            .where(PriceOHLCV.symbol == symbol)
            .where(PriceOHLCV.timeframe == timeframe)
            .where(PriceOHLCV.timestamp <= as_of)
            .order_by(PriceOHLCV.timestamp.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    return as_optional_float(bar_close)


async def fetch_recent_hlc_bars(
    *,
    symbol: str,
    timeframe: str,
    limit: int,
    session: Any,
) -> list[tuple[float, float, float]]:
    rows = (
        await session.execute(
            select(PriceOHLCV.high, PriceOHLCV.low, PriceOHLCV.close)
            .where(PriceOHLCV.symbol == symbol)
            .where(PriceOHLCV.timeframe == timeframe)
            .order_by(PriceOHLCV.timestamp.desc())
            .limit(limit)
        )
    ).all()
    bars: list[tuple[float, float, float]] = []
    for row in rows:
        high_v = as_optional_float(row[0])
        low_v = as_optional_float(row[1])
        close_v = as_optional_float(row[2])
        if high_v is not None and low_v is not None and close_v is not None:
            bars.append((high_v, low_v, close_v))
    return bars


async def fetch_latest_vix_close(*, as_of: Optional[datetime], session: Any) -> Optional[float]:
    stmt = select(VIXData)
    if as_of is not None:
        stmt = stmt.where(VIXData.date <= as_of)
    row = (await session.execute(stmt.order_by(VIXData.date.desc()).limit(1))).scalar_one_or_none()
    if row is None:
        return None
    return as_optional_float(getattr(row, "close", None))


async def fetch_recent_dxy_closes(*, as_of: datetime, limit: int, session: Any) -> list[float]:
    rows = (
        (await session.execute(select(DXYData).where(DXYData.date <= as_of).order_by(DXYData.date.desc()).limit(limit)))
        .scalars()
        .all()
    )
    closes: list[float] = []
    for row in rows:
        val = as_optional_float(getattr(row, "close", None))
        if val is not None:
            closes.append(val)
    return closes


async def fetch_active_user_market_intel(
    *,
    now: datetime,
    max_age_cutoff: datetime,
    session: Any,
) -> list[dict[str, object]]:
    stmt = (
        select(UserMarketIntel)
        .where(
            UserMarketIntel.is_active.is_(True),
            UserMarketIntel.created_at <= now,
            or_(
                UserMarketIntel.expires_at > now,
                and_(UserMarketIntel.expires_at.is_(None), UserMarketIntel.created_at >= max_age_cutoff),
            ),
        )
        .order_by(UserMarketIntel.created_at.desc())
    )
    intel_rows = (await session.execute(stmt)).scalars().all()
    items: list[dict[str, object]] = []
    for row in intel_rows:
        affected = (
            row.affected_symbols_list
            if hasattr(row, "affected_symbols_list")
            else (
                row.affected_symbols.split(",")
                if isinstance(row.affected_symbols, str)
                else (row.affected_symbols or [])
            )
        )
        items.append(
            {
                "id": row.id,
                "intel_type": row.intel_type,
                "title": row.title,
                "summary": row.summary,
                "full_content": row.full_content,
                "affected_symbols": affected,
                "directive": row.directive,
                "target_cycle": row.target_cycle,
                "created_at": row.created_at.isoformat() if row.created_at else None,
                "expires_at": row.expires_at.isoformat() if row.expires_at else None,
                "metadata": row.metadata_dict if hasattr(row, "metadata_dict") else (row.metadata_json or {}),
            }
        )
    return items


async def fetch_open_positions(*, session: Any) -> list[GraphPositionSnapshot]:
    rows = (await session.execute(select(Position).where(Position.status == "open"))).scalars().all()
    snapshots: list[GraphPositionSnapshot] = []
    for pos in rows:
        snapshots.append(
            GraphPositionSnapshot(
                symbol=str(getattr(pos, "symbol", "") or ""),
                direction=str(getattr(pos, "direction", "") or ""),
                broker_ticket=as_optional_int(getattr(pos, "mt5_ticket", None)),
                entry_price=as_optional_float(getattr(pos, "entry_price", None)),
                stop_loss=as_optional_float(getattr(pos, "sl", None)),
                volume=as_optional_float(getattr(pos, "volume", None)) or 0.0,
            )
        )
    return snapshots


async def fetch_recent_closed_paper_exit_reasons(
    *,
    symbol: str,
    limit: int,
    session: Any,
) -> list[str]:
    recent = (
        (
            await session.execute(
                select(PaperTradeRecord)
                .where(PaperTradeRecord.symbol == symbol)
                .where(PaperTradeRecord.status == "closed")
                .where(PaperTradeRecord.exit_reason.in_(["sl_hit", "tp_hit"]))
                .order_by(PaperTradeRecord.closed_at.desc())
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return [str(r.exit_reason) for r in recent if getattr(r, "exit_reason", None)]


async def fetch_latest_risk_state_since(
    *,
    since: datetime,
    session: Any,
) -> Optional[GraphRiskStateSnapshot]:
    row = (
        await session.execute(select(RiskState).where(RiskState.date >= since).order_by(RiskState.date.desc()).limit(1))
    ).scalar_one_or_none()
    if row is None:
        return None
    return GraphRiskStateSnapshot(
        daily_pnl=as_optional_float(getattr(row, "daily_pnl", None)) or 0.0,
        current_drawdown=as_optional_float(getattr(row, "current_drawdown", None)) or 0.0,
    )
