"""Correlated daily new-entry risk heat query (deduplicating Order -> Position -> Paper/Outcome)."""

from __future__ import annotations

from datetime import datetime
import logging
import math
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from monika.domain.entities.order import OrderStatus
from monika.domain.risk.defaults import resolve_risk_pct_per_trade
from monika.domain.risk.evaluators.dual_track import classify_track
from monika.domain.risk.instruments.instruments import get_instrument_spec
from monika.infrastructure.database.models import Order, PaperTradeRecord, Position, TradeOutcome

logger = logging.getLogger(__name__)

_ACTIVE_ORDER_STATUSES = (
    OrderStatus.PENDING_SUBMIT,
    OrderStatus.INTENT_COMMITTED,
    OrderStatus.SUBMITTED,
    OrderStatus.ACCEPTED,
    OrderStatus.PARTIALLY_FILLED,
)


def _estimate_risk_pct_from_levels(
    *,
    symbol: str,
    entry_price: float | None,
    stop_loss: float | None,
    volume: float | None,
    equity: float,
    fallback_risk_pct: float,
    row_tag: str,
) -> Optional[float]:
    if entry_price is not None and stop_loss is not None and volume is not None and equity > 0.0:
        if not (math.isfinite(float(entry_price)) and math.isfinite(float(stop_loss)) and math.isfinite(float(volume))):
            return None
        if float(entry_price) <= 0.0 or float(volume) <= 0.0:
            return None
        sl_dist = abs(float(entry_price) - float(stop_loss))
        spec = get_instrument_spec(symbol)
        if sl_dist > 0.0 and spec is not None and spec.contract_size > 0.0:
            risk_usd = sl_dist * float(volume) * float(spec.contract_size)
            pct = (risk_usd / equity) * 100.0
            return pct if (math.isfinite(pct) and pct > 0.0) else None
    logger.warning(
        "[DailyNewEntryHeat] Legacy/incomplete risk metadata on %s (%s); falling back to %.2f%%.",
        row_tag,
        symbol,
        fallback_risk_pct,
    )
    return fallback_risk_pct


def _validate_explicit_risk_pct(raw_val: Any, fallback_risk_pct: float, row_tag: str, symbol: str) -> Optional[float]:
    if raw_val is None:
        logger.warning(
            "[DailyNewEntryHeat] Legacy NULL initial_risk_pct on %s (%s); falling back to %.2f%%.",
            row_tag,
            symbol,
            fallback_risk_pct,
        )
        return fallback_risk_pct
    try:
        val = float(raw_val)
    except TypeError, ValueError:
        return None
    if not math.isfinite(val) or val <= 0.0:
        return None
    return val


def _other_track(track: Optional[str], row: Any) -> bool:
    """True when a track filter is active and the row belongs to the other track."""
    return track is not None and classify_track(row.source_strategy_id, row.decision_source) != track


async def query_daily_new_entry_heat_pct(
    repo: Any,
    session: AsyncSession,
    *,
    is_paper: bool,
    today_start: datetime,
    track: Optional[str] = None,
) -> Optional[float]:
    """Sum correlated daily new-entry risk % since `today_start` (optionally for one track) without double-counting."""
    settings = getattr(repo, "settings", None) or {}
    risk_cfg = (settings.get("trading") or {}).get("risk") or {}
    fallback_risk_pct = resolve_risk_pct_per_trade(risk_cfg)
    if not math.isfinite(fallback_risk_pct) or fallback_risk_pct <= 0.0:
        return None

    equity, _balance = await repo._query_account_equity_and_balance(session, is_paper)
    total_heat = 0.0
    seen_order_ids: set[str] = set()
    seen_analysis_ids: set[int] = set()
    seen_position_ids: set[int] = set()

    if is_paper:
        paper_rows = (
            (await session.execute(select(PaperTradeRecord).where(PaperTradeRecord.opened_at >= today_start)))
            .scalars()
            .all()
        )
        for p in paper_rows:
            if _other_track(track, p):
                continue
            raw_r = p.initial_risk_pct if p.initial_risk_pct is not None else p.risk_pct
            r_val = _validate_explicit_risk_pct(raw_r, fallback_risk_pct, f"paper:{p.id}", p.symbol)
            if r_val is None:
                return None
            total_heat += r_val
            if p.analysis_id is not None:
                seen_analysis_ids.add(int(p.analysis_id))

    pos_rows = (
        (
            await session.execute(
                select(Position).where(
                    Position.is_paper.is_(bool(is_paper)),
                    Position.opened_at >= today_start,
                )
            )
        )
        .scalars()
        .all()
    )
    for pos in pos_rows:
        if _other_track(track, pos):
            continue
        seen_position_ids.add(int(pos.id))
        if pos.order_id:
            seen_order_ids.add(str(pos.order_id))
        if pos.analysis_id is not None and int(pos.analysis_id) in seen_analysis_ids:
            continue
        if pos.analysis_id is not None:
            seen_analysis_ids.add(int(pos.analysis_id))
        est = _estimate_risk_pct_from_levels(
            symbol=pos.symbol,
            entry_price=pos.entry_price,
            stop_loss=pos.sl,
            volume=pos.initial_volume if pos.initial_volume is not None else pos.volume,
            equity=equity,
            fallback_risk_pct=fallback_risk_pct,
            row_tag=f"pos:{pos.id}",
        )
        if est is None:
            return None
        total_heat += est

    if not is_paper:
        outcome_rows = (
            (await session.execute(select(TradeOutcome).where(TradeOutcome.opened_at >= today_start))).scalars().all()
        )
        for out in outcome_rows:
            if _other_track(track, out):
                continue
            if out.position_id is not None and int(out.position_id) in seen_position_ids:
                continue
            if out.analysis_id is not None and int(out.analysis_id) in seen_analysis_ids:
                continue
            if out.analysis_id is not None:
                seen_analysis_ids.add(int(out.analysis_id))
            logger.warning(
                "[DailyNewEntryHeat] Unlinked TradeOutcome outcome:%s (%s); falling back to %.2f%%.",
                out.id,
                out.symbol,
                fallback_risk_pct,
            )
            total_heat += fallback_risk_pct

    order_rows = (
        (
            await session.execute(
                select(Order).where(
                    Order.is_paper.is_(bool(is_paper)),
                    Order.created_at >= today_start,
                    Order.status.in_(_ACTIVE_ORDER_STATUSES),
                )
            )
        )
        .scalars()
        .all()
    )
    for order in order_rows:
        if _other_track(track, order):
            continue
        if str(order.id) in seen_order_ids:
            continue
        if order.analysis_id is not None and int(order.analysis_id) in seen_analysis_ids:
            continue
        seen_order_ids.add(str(order.id))
        if order.analysis_id is not None:
            seen_analysis_ids.add(int(order.analysis_id))
        est = _estimate_risk_pct_from_levels(
            symbol=order.symbol,
            entry_price=order.executed_price if order.executed_price is not None else order.requested_price,
            stop_loss=order.stop_loss,
            volume=order.requested_volume,
            equity=equity,
            fallback_risk_pct=fallback_risk_pct,
            row_tag=f"order:{order.id}",
        )
        if est is None:
            return None
        total_heat += est

    return round(total_heat, 6) if math.isfinite(total_heat) else None


__all__ = ["query_daily_new_entry_heat_pct"]
