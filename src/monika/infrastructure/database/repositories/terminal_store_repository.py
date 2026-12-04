"""SQLAlchemy repository backing `TerminalStorePort` (Chart Drawings, Pending Orders, Closed Trade History)."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone
import json
from typing import Any, AsyncIterator, Mapping, Optional, Sequence

from sqlalchemy import select

from monika.core.risk.quant_scorecard import is_quantitative_source
from monika.domain.entities.order_status import OrderStatus
from monika.domain.execution.order_emulator import evaluate_pending_order
from monika.infrastructure.database import db as _db
from monika.infrastructure.database.models import (
    ActivityLog,
    ChartDrawing,
    DecisionReflection,
    Order,
    OrderEvent,
    PaperTradeRecord,
    Position,
    TradeOutcome,
)

_PENDING_ORDER_TYPES = frozenset({"BUY_LIMIT", "SELL_LIMIT", "BUY_STOP", "SELL_STOP", "LIMIT", "STOP"})
_ACTIVE_PENDING_STATUSES = (
    OrderStatus.PENDING_SUBMIT,
    OrderStatus.INTENT_COMMITTED,
    OrderStatus.SUBMITTED,
    OrderStatus.ACCEPTED,
)


def _utc_iso(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc).isoformat()
    return dt.astimezone(timezone.utc).isoformat()


def _utc_dt(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _norm_symbol(symbol: str) -> str:
    return symbol.strip().upper().replace("/", "")


@asynccontextmanager
async def _open_tx(
    *, tx: Optional[object] = None, tx_opener: Optional[object] = None
) -> AsyncIterator[tuple[Any, bool]]:
    if tx is not None:
        yield tx, False
        return
    if callable(tx_opener):
        opener: Any = tx_opener
        async with opener() as session:
            yield session, True
        return
    async with _db.AsyncSessionLocal() as session:
        yield session, True


def _drawing_to_dict(row: ChartDrawing) -> dict[str, object]:
    try:
        points = json.loads(row.points_json) if row.points_json else []
    except Exception:
        points = []
    try:
        style = json.loads(row.style_json) if row.style_json else {}
    except Exception:
        style = {}
    return {
        "id": row.id,
        "symbol": row.symbol,
        "timeframe": row.timeframe,
        "drawing_type": row.drawing_type,
        "points": points if isinstance(points, list) else [],
        "style": style if isinstance(style, dict) else {},
        "label": row.label,
        "created_at": _utc_iso(row.created_at),
        "updated_at": _utc_iso(row.updated_at),
    }


def _pending_order_to_dict(row: Order) -> dict[str, object]:
    status_val = row.status.value if isinstance(row.status, OrderStatus) else str(row.status)
    return {
        "id": row.id,
        "client_order_id": row.client_order_id,
        "ticket": row.mt5_ticket,
        "symbol": row.symbol,
        "order_type": str(row.order_type).lower(),
        "direction": str(row.direction).lower(),
        "trigger_price": float(row.requested_price),
        "volume": float(row.requested_volume),
        "sl": float(row.stop_loss) if row.stop_loss is not None else None,
        "tp": float(row.take_profit) if row.take_profit is not None else None,
        "expiration_utc": _utc_iso(row.expiration_utc),
        "status": status_val,
        "is_paper": bool(row.is_paper) if row.is_paper is not None else True,
        "decision_source": row.decision_source,
        "source_strategy_id": row.source_strategy_id,
        "created_at": _utc_iso(row.created_at),
        "updated_at": _utc_iso(row.updated_at),
    }


def _classify_source(decision_source: Optional[str], source_strategy_id: Optional[str]) -> str:
    dec = str(decision_source or "").strip().lower()
    if dec == "manual":
        return "manual"
    if is_quantitative_source(decision_source) or (
        source_strategy_id and dec not in ("ai_confluence", "llm_debate", "llm_stage2", "macro_regime_council")
    ):
        return "quant"
    return "ai"


def _resolve_eval_pending_type(order_type: str, direction: str) -> str:
    up = order_type.strip().upper()
    d = direction.strip().lower()
    if up == "LIMIT":
        return f"{d}_limit"
    if up == "STOP":
        return f"{d}_stop"
    return up.lower()


async def _find_order_row(session: Any, ticket_or_id: object) -> Optional[Order]:
    raw_key = str(ticket_or_id).strip()
    if raw_key.lstrip("-").isdigit():
        by_ticket = (await session.execute(select(Order).where(Order.mt5_ticket == int(raw_key)))).scalar_one_or_none()
        if by_ticket is not None:
            return by_ticket
    row = (await session.execute(select(Order).where(Order.id == raw_key))).scalar_one_or_none()
    if row is not None:
        return row
    return (await session.execute(select(Order).where(Order.client_order_id == raw_key))).scalar_one_or_none()


class SqlAlchemyTerminalStoreRepository:
    """SQLAlchemy persistence implementation for Terminal drawings, pending orders, and trade history."""

    async def list_chart_drawings(
        self,
        symbol: str,
        *,
        timeframe: Optional[str] = None,
        tx: Optional[object] = None,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        sym = _norm_symbol(symbol)
        async with _open_tx(tx=tx, tx_opener=tx_opener) as (session, _own):
            stmt = select(ChartDrawing).where(ChartDrawing.symbol == sym)
            if timeframe and timeframe.strip():
                stmt = stmt.where(ChartDrawing.timeframe == timeframe.strip().upper())
            stmt = stmt.order_by(ChartDrawing.created_at.asc(), ChartDrawing.id.asc())
            rows = (await session.execute(stmt)).scalars().all()
            return [_drawing_to_dict(r) for r in rows]

    async def create_chart_drawing(
        self,
        *,
        symbol: str,
        timeframe: str,
        drawing_type: str,
        points: Sequence[Mapping[str, object]],
        style: Optional[Mapping[str, object]] = None,
        label: Optional[str] = None,
        tx: Optional[object] = None,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]:
        now = datetime.now(timezone.utc)
        row = ChartDrawing(
            symbol=_norm_symbol(symbol),
            timeframe=timeframe.strip().upper(),
            drawing_type=drawing_type.strip().lower(),
            points_json=json.dumps([dict(pt) for pt in points]),
            style_json=json.dumps(dict(style)) if style is not None else None,
            label=label,
            created_at=now,
            updated_at=now,
        )
        async with _open_tx(tx=tx, tx_opener=tx_opener) as (session, own_tx):
            session.add(row)
            await session.flush()
            if own_tx:
                await session.commit()
            return _drawing_to_dict(row)

    async def update_chart_drawing(
        self,
        drawing_id: str,
        *,
        points: Optional[Sequence[Mapping[str, object]]] = None,
        style: Optional[Mapping[str, object]] = None,
        label: Optional[str] = None,
        timeframe: Optional[str] = None,
        tx: Optional[object] = None,
        tx_opener: Optional[object] = None,
    ) -> Optional[dict[str, object]]:
        async with _open_tx(tx=tx, tx_opener=tx_opener) as (session, own_tx):
            row = (
                await session.execute(select(ChartDrawing).where(ChartDrawing.id == drawing_id))
            ).scalar_one_or_none()
            if row is None:
                return None
            if points is not None:
                row.points_json = json.dumps([dict(pt) for pt in points])
            if style is not None:
                row.style_json = json.dumps(dict(style))
            if label is not None:
                row.label = label
            if timeframe is not None and timeframe.strip():
                row.timeframe = timeframe.strip().upper()
            row.updated_at = datetime.now(timezone.utc)
            await session.flush()
            if own_tx:
                await session.commit()
            return _drawing_to_dict(row)

    async def delete_chart_drawing(
        self,
        drawing_id: str,
        *,
        tx: Optional[object] = None,
        tx_opener: Optional[object] = None,
    ) -> bool:
        async with _open_tx(tx=tx, tx_opener=tx_opener) as (session, own_tx):
            row = (
                await session.execute(select(ChartDrawing).where(ChartDrawing.id == drawing_id))
            ).scalar_one_or_none()
            if row is None:
                return False
            await session.delete(row)
            await session.flush()
            if own_tx:
                await session.commit()
            return True

    async def create_manual_pending_order(
        self,
        *,
        symbol: str,
        order_type: str,
        direction: str,
        trigger_price: float,
        volume: float,
        stop_loss: float,
        take_profit: Optional[float] = None,
        expiration_utc: Optional[datetime] = None,
        ticket: Optional[int] = None,
        is_paper: bool = True,
        reason: str = "Pending order placed by operator",
        tx: Optional[object] = None,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]:
        sym = _norm_symbol(symbol)
        otype = order_type.strip().upper()
        dir_upper = direction.strip().upper()
        exp_dt = _utc_dt(expiration_utc)
        order = Order(
            symbol=sym,
            order_type=otype,
            direction=dir_upper,
            requested_price=float(trigger_price),
            requested_volume=float(volume),
            stop_loss=float(stop_loss),
            take_profit=float(take_profit) if take_profit is not None else None,
            expiration_utc=exp_dt,
            mt5_ticket=ticket,
            is_paper=bool(is_paper),
            decision_source="manual",
            status=OrderStatus.PENDING_SUBMIT,
        )
        evt_commit = order.transition_to(OrderStatus.INTENT_COMMITTED, reason="Manual pending order intent committed")
        evt_submit = order.transition_to(
            OrderStatus.SUBMITTED,
            reason="Manual pending order submitted",
            ticket=ticket,
        )
        evt_accept = order.transition_to(
            OrderStatus.ACCEPTED,
            reason=reason,
            executed_price=float(trigger_price),
            ticket=ticket,
            filled_volume=0.0,
        )
        mode_tag = "PAPER" if is_paper else "LIVE"
        async with _open_tx(tx=tx, tx_opener=tx_opener) as (session, own_tx):
            session.add(order)
            session.add(evt_commit)
            session.add(evt_submit)
            session.add(evt_accept)
            session.add(
                ActivityLog(
                    category="EXECUTION",
                    description=f"[{mode_tag}] Pending {otype} {volume} {sym} @ {trigger_price} (Ticket: {ticket})",
                    actor="operator:dashboard",
                )
            )
            await session.flush()
            if own_tx:
                await session.commit()
            return _pending_order_to_dict(order)

    async def list_active_pending_orders(
        self,
        *,
        symbol: Optional[str] = None,
        is_paper: Optional[bool] = None,
        tx: Optional[object] = None,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        async with _open_tx(tx=tx, tx_opener=tx_opener) as (session, _own):
            stmt = select(Order).where(
                Order.status.in_(_ACTIVE_PENDING_STATUSES),
                Order.order_type.in_(tuple(_PENDING_ORDER_TYPES)),
            )
            if symbol and symbol.strip():
                stmt = stmt.where(Order.symbol == _norm_symbol(symbol))
            if is_paper is not None:
                stmt = stmt.where(Order.is_paper == is_paper)
            stmt = stmt.order_by(Order.created_at.desc())
            rows = (await session.execute(stmt)).scalars().all()
            return [_pending_order_to_dict(r) for r in rows]

    async def get_pending_order(
        self,
        ticket_or_id: object,
        *,
        tx: Optional[object] = None,
        tx_opener: Optional[object] = None,
    ) -> Optional[dict[str, object]]:
        async with _open_tx(tx=tx, tx_opener=tx_opener) as (session, _own):
            row = await _find_order_row(session, ticket_or_id)
            return _pending_order_to_dict(row) if row is not None else None

    async def update_pending_order(
        self,
        ticket_or_id: object,
        *,
        trigger_price: Optional[float] = None,
        sl: Optional[float] = None,
        tp: Optional[float] = None,
        expiration_utc: Optional[datetime] = None,
        clear_expiration: bool = False,
        reason: str = "Pending order modified by operator",
        tx: Optional[object] = None,
        tx_opener: Optional[object] = None,
    ) -> Optional[dict[str, object]]:
        async with _open_tx(tx=tx, tx_opener=tx_opener) as (session, own_tx):
            row = await _find_order_row(session, ticket_or_id)
            if row is None or row.is_terminal:
                return None
            if trigger_price is not None:
                row.requested_price = float(trigger_price)
            if sl is not None:
                row.stop_loss = float(sl)
            if tp is not None:
                row.take_profit = float(tp)
            if clear_expiration:
                row.expiration_utc = None
            elif expiration_utc is not None:
                row.expiration_utc = _utc_dt(expiration_utc)
            now = datetime.now(timezone.utc)
            row.updated_at = now
            curr_val = row.status.value if isinstance(row.status, OrderStatus) else str(row.status)
            session.add(
                OrderEvent(
                    order_id=row.id,
                    from_status=curr_val,
                    to_status=curr_val,
                    reason=reason,
                    timestamp=now,
                )
            )
            session.add(
                ActivityLog(
                    category="EXECUTION",
                    description=f"Modified pending {row.order_type} {row.symbol} (#{row.mt5_ticket or row.client_order_id}): {reason}",
                    actor="operator:dashboard",
                )
            )
            await session.flush()
            if own_tx:
                await session.commit()
            return _pending_order_to_dict(row)

    async def cancel_pending_order(
        self,
        ticket_or_id: object,
        *,
        reason: str = "Pending order cancelled by operator",
        expired: bool = False,
        tx: Optional[object] = None,
        tx_opener: Optional[object] = None,
    ) -> Optional[dict[str, object]]:
        async with _open_tx(tx=tx, tx_opener=tx_opener) as (session, own_tx):
            row = await _find_order_row(session, ticket_or_id)
            if row is None or row.is_terminal:
                return None
            target_status = OrderStatus.EXPIRED if expired else OrderStatus.CANCELLED
            evt = row.transition_to(target_status, reason=reason)
            session.add(evt)
            session.add(
                ActivityLog(
                    category="EXECUTION",
                    description=f"{target_status.value.upper()} pending {row.order_type} {row.symbol} (#{row.mt5_ticket or row.client_order_id}): {reason}",
                    actor="operator:dashboard",
                )
            )
            await session.flush()
            if own_tx:
                await session.commit()
            return _pending_order_to_dict(row)

    async def evaluate_paper_pending_orders(
        self,
        market_bars_by_symbol: Mapping[str, Mapping[str, object]],
        *,
        now_utc: Optional[datetime] = None,
        tx: Optional[object] = None,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]:
        now = _utc_dt(now_utc) or datetime.now(timezone.utc)
        norm_bars = {_norm_symbol(k): v for k, v in market_bars_by_symbol.items()}
        filled_orders: list[dict[str, object]] = []
        expired_tickets: list[object] = []
        evaluated = 0

        async with _open_tx(tx=tx, tx_opener=tx_opener) as (session, own_tx):
            stmt = select(Order).where(
                Order.is_paper.is_(True),
                Order.status.in_((OrderStatus.SUBMITTED, OrderStatus.ACCEPTED)),
                Order.order_type.in_(tuple(_PENDING_ORDER_TYPES)),
            )
            rows = (await session.execute(stmt)).scalars().all()
            for row in rows:
                evaluated += 1
                exp_dt = _utc_dt(row.expiration_utc)
                if exp_dt is not None and now >= exp_dt:
                    evt_exp = row.transition_to(OrderStatus.EXPIRED, reason="Paper pending order GTD expired")
                    session.add(evt_exp)
                    session.add(
                        ActivityLog(
                            category="EXECUTION",
                            description=f"[PAPER] Pending {row.order_type} {row.symbol} (#{row.mt5_ticket or row.client_order_id}) expired at {_utc_iso(now)}",
                            actor="paper_pending_evaluator",
                        )
                    )
                    expired_tickets.append(row.mt5_ticket or row.id)
                    continue

                bar = norm_bars.get(_norm_symbol(row.symbol))
                if not bar:
                    continue
                eval_type = _resolve_eval_pending_type(row.order_type, row.direction)
                raw_spread = bar.get("spread")
                spread_val = (
                    float(raw_spread)
                    if isinstance(raw_spread, (int, float)) and not isinstance(raw_spread, bool)
                    else None
                )
                match = evaluate_pending_order(
                    {"type": eval_type, "price": float(row.requested_price)},
                    dict(bar),
                    spread=spread_val,
                )
                if not match:
                    continue

                fill_price = float(match["fill_price"])
                evt_fill = row.transition_to(
                    OrderStatus.FILLED,
                    reason=f"Paper pending triggered at {fill_price}",
                    executed_price=fill_price,
                    filled_volume=float(row.requested_volume),
                )
                session.add(evt_fill)
                pos = Position(
                    order_id=row.id,
                    mt5_ticket=row.mt5_ticket,
                    symbol=row.symbol,
                    direction=str(row.direction).lower(),
                    volume=float(row.requested_volume),
                    initial_volume=float(row.requested_volume),
                    requested_volume=float(row.requested_volume),
                    entry_price=fill_price,
                    sl=row.stop_loss,
                    tp=row.take_profit,
                    opened_at=now,
                    status="open",
                    is_paper=True,
                    source_strategy_id=row.source_strategy_id,
                    decision_source=row.decision_source or "manual",
                )
                session.add(pos)
                session.add(
                    ActivityLog(
                        category="EXECUTION",
                        description=f"[PAPER] Pending {row.order_type} filled: {row.direction} {row.requested_volume} {row.symbol} @ {fill_price} (Ticket: {row.mt5_ticket})",
                        actor="paper_pending_evaluator",
                    )
                )
                filled_orders.append(
                    {
                        "order_id": row.id,
                        "ticket": row.mt5_ticket,
                        "symbol": row.symbol,
                        "fill_price": fill_price,
                        "gap_slippage": bool(match.get("gap_slippage")),
                    }
                )

            await session.flush()
            if own_tx:
                await session.commit()

        return {
            "evaluated": evaluated,
            "filled_count": len(filled_orders),
            "expired_count": len(expired_tickets),
            "filled_orders": filled_orders,
            "expired_tickets": expired_tickets,
        }

    async def list_closed_trade_history(
        self,
        *,
        symbol: Optional[str] = None,
        mode: str = "all",
        source: str = "all",
        strategy_id: Optional[str] = None,
        date_from: Optional[datetime] = None,
        date_to: Optional[datetime] = None,
        limit: int = 50,
        offset: int = 0,
        tx: Optional[object] = None,
        tx_opener: Optional[object] = None,
    ) -> tuple[list[dict[str, object]], int]:
        sym_filter = _norm_symbol(symbol) if symbol and symbol.strip() else None
        mode_norm = mode.strip().lower()
        source_norm = source.strip().lower()
        strat_filter = strategy_id.strip().lower() if strategy_id and strategy_id.strip() else None
        df_utc = _utc_dt(date_from)
        dt_utc = _utc_dt(date_to)

        async with _open_tx(tx=tx, tx_opener=tx_opener) as (session, _own):
            outcomes = (await session.execute(select(TradeOutcome))).scalars().all()
            outcome_by_pos: dict[int, TradeOutcome] = {}
            outcome_by_ana: dict[int, TradeOutcome] = {}
            for o in outcomes:
                if o.position_id is not None:
                    outcome_by_pos[o.position_id] = o
                if o.analysis_id is not None and o.analysis_id not in outcome_by_ana:
                    outcome_by_ana[o.analysis_id] = o

            reflections = (await session.execute(select(DecisionReflection))).scalars().all()
            refl_by_pos: dict[int, DecisionReflection] = {}
            refl_by_ana: dict[int, DecisionReflection] = {}
            for rf in reflections:
                if rf.position_id is not None:
                    refl_by_pos[rf.position_id] = rf
                if rf.analysis_id is not None and rf.analysis_id not in refl_by_ana:
                    refl_by_ana[rf.analysis_id] = rf

            combined: list[tuple[datetime, dict[str, object]]] = []
            seen_paper_keys: set[tuple[int, str, str]] = set()

            pos_rows = (await session.execute(select(Position).where(Position.status == "closed"))).scalars().all()
            for pos in pos_rows:
                out = outcome_by_pos.get(pos.id) or (
                    outcome_by_ana.get(pos.analysis_id) if pos.analysis_id is not None else None
                )
                rf = refl_by_pos.get(pos.id) or (
                    refl_by_ana.get(pos.analysis_id) if pos.analysis_id is not None else None
                )
                row_mode = "paper" if bool(pos.is_paper) else "live"
                src_cat = _classify_source(pos.decision_source, pos.source_strategy_id)
                pnl_usd = (
                    round(float(pos.pnl), 2)
                    if pos.pnl is not None
                    else (round(float(out.pnl_usd), 2) if out and out.pnl_usd is not None else None)
                )
                holding_h = out.holding_hours if out else None
                closed_u = _utc_dt(pos.closed_at)
                opened_u = _utc_dt(pos.opened_at)
                if holding_h is None and closed_u is not None and opened_u is not None:
                    holding_h = round((closed_u - opened_u).total_seconds() / 3600.0, 2)

                if pos.is_paper and pos.analysis_id is not None:
                    seen_paper_keys.add((int(pos.analysis_id), _norm_symbol(pos.symbol), str(pos.direction).lower()))

                sort_ts = _utc_dt(pos.closed_at) or _utc_dt(pos.opened_at) or datetime.min.replace(tzinfo=timezone.utc)
                item: dict[str, object] = {
                    "id": f"pos:{pos.id}",
                    "record_type": "position",
                    "ticket": pos.mt5_ticket,
                    "analysis_id": pos.analysis_id,
                    "reflection_id": rf.id if rf is not None else None,
                    "symbol": pos.symbol,
                    "direction": str(pos.direction).lower(),
                    "mode": row_mode,
                    "source_category": src_cat,
                    "decision_source": pos.decision_source,
                    "strategy_id": pos.source_strategy_id,
                    "volume": float(pos.volume) if pos.volume is not None else None,
                    "entry_price": float(pos.entry_price) if pos.entry_price is not None else None,
                    "exit_price": float(pos.exit_price)
                    if pos.exit_price is not None
                    else (float(out.exit_price) if out and out.exit_price is not None else None),
                    "sl": float(pos.sl) if pos.sl is not None else None,
                    "tp": float(pos.tp) if pos.tp is not None else None,
                    "pnl_usd": pnl_usd,
                    "pnl_pct": None,
                    "exit_reason": getattr(pos, "exit_reason", None) or (out.exit_reason if out else None),
                    "holding_hours": holding_h,
                    "mae_pips": pos.mae_pips,
                    "mfe_pips": pos.mfe_pips,
                    "slippage_pips": pos.slippage_pips,
                    "opened_at": _utc_iso(pos.opened_at),
                    "closed_at": _utc_iso(pos.closed_at),
                }
                combined.append((sort_ts, item))

            paper_rows = (
                (await session.execute(select(PaperTradeRecord).where(PaperTradeRecord.status == "closed")))
                .scalars()
                .all()
            )
            for ptr in paper_rows:
                if getattr(ptr, "accounting_status", "ok") == "not_filled":
                    continue
                if ptr.analysis_id is not None and (
                    (int(ptr.analysis_id), _norm_symbol(ptr.symbol), str(ptr.direction).lower()) in seen_paper_keys
                ):
                    continue
                out = outcome_by_ana.get(ptr.analysis_id) if ptr.analysis_id is not None else None
                rf = refl_by_ana.get(ptr.analysis_id) if ptr.analysis_id is not None else None
                src_cat = _classify_source(ptr.decision_source, ptr.source_strategy_id)
                sort_ts = _utc_dt(ptr.closed_at) or _utc_dt(ptr.opened_at) or datetime.min.replace(tzinfo=timezone.utc)
                item = {
                    "id": f"paper:{ptr.id}",
                    "record_type": "paper_trade",
                    "ticket": None,
                    "analysis_id": ptr.analysis_id,
                    "reflection_id": rf.id if rf is not None else None,
                    "symbol": ptr.symbol,
                    "direction": str(ptr.direction).lower(),
                    "mode": "paper",
                    "source_category": src_cat,
                    "decision_source": ptr.decision_source,
                    "strategy_id": ptr.source_strategy_id,
                    "volume": float(ptr.requested_lot) if ptr.requested_lot is not None else None,
                    "entry_price": float(ptr.entry_price) if ptr.entry_price is not None else None,
                    "exit_price": float(ptr.exit_price) if ptr.exit_price is not None else None,
                    "sl": float(ptr.stop_loss) if ptr.stop_loss is not None else None,
                    "tp": float(ptr.take_profit) if ptr.take_profit is not None else None,
                    "pnl_usd": round(float(out.pnl_usd), 2) if out and out.pnl_usd is not None else None,
                    "pnl_pct": round(float(ptr.pnl_pct), 4) if ptr.pnl_pct is not None else None,
                    "exit_reason": ptr.exit_reason,
                    "holding_hours": ptr.holding_hours,
                    "mae_pips": ptr.mae_pips,
                    "mfe_pips": ptr.mfe_pips,
                    "slippage_pips": ptr.sl_slippage_pips,
                    "opened_at": _utc_iso(ptr.opened_at),
                    "closed_at": _utc_iso(ptr.closed_at),
                }
                combined.append((sort_ts, item))

            filtered: list[tuple[datetime, dict[str, object]]] = []
            for sort_ts, row in combined:
                if sym_filter and _norm_symbol(str(row["symbol"])) != sym_filter:
                    continue
                if mode_norm in ("paper", "live") and row["mode"] != mode_norm:
                    continue
                if source_norm in ("ai", "quant", "manual") and row["source_category"] != source_norm:
                    continue
                if strat_filter and strat_filter not in str(row.get("strategy_id") or "").lower():
                    continue
                if df_utc and sort_ts < df_utc:
                    continue
                if dt_utc and sort_ts > dt_utc:
                    continue
                filtered.append((sort_ts, row))

            filtered.sort(key=lambda pair: (pair[0], str(pair[1]["id"])), reverse=True)
            total = len(filtered)
            page = [row for _ts, row in filtered[offset : offset + limit]]
            return page, total


__all__ = ["SqlAlchemyTerminalStoreRepository"]
