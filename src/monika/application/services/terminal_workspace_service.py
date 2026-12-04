"""Application facade for Chart Drawings, Pending Orders CRUD, and Closed Trade History."""

from __future__ import annotations

import csv
from datetime import datetime, timezone
import io
from typing import Any, Callable, Mapping, Optional, Sequence

from monika.application.bootstrap import resolve_port
from monika.application.services.trading_service_pending import (
    cancel_pending_order as _svc_cancel_pending,
    modify_pending_order as _svc_modify_pending,
    neutralize_csv_cell,
)
from monika.domain.ports.service_operator_store_port import ServiceOperatorStorePort
from monika.domain.ports.terminal_store_port import TerminalStorePort

_VALID_TIMEFRAMES = frozenset({"M1", "M5", "M15", "M30", "H1", "H4", "D1", "W1", "MN1"})
_VALID_DRAWING_TYPES = frozenset({"trendline", "horizontal", "ray", "rect", "fib", "text"})


def _parse_optional_iso(raw: Optional[str]) -> Optional[datetime]:
    if not raw or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


class TerminalWorkspaceService:
    """Unified application service for Workspace III (Terminal) and Workspace IV (Trade History)."""

    @staticmethod
    async def list_drawings(
        symbol: str,
        *,
        timeframe: Optional[str] = None,
        session: Any = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> dict[str, Any]:
        store = resolve_port("terminal_store", TerminalStorePort)
        items = await store.list_chart_drawings(symbol, timeframe=timeframe, tx=session, tx_opener=session_factory)
        return {"symbol": symbol.strip().upper().replace("/", ""), "timeframe": timeframe, "items": items}

    @staticmethod
    async def create_drawing(
        *,
        symbol: str,
        timeframe: str,
        drawing_type: str,
        points: Sequence[Mapping[str, Any]],
        style: Optional[Mapping[str, Any]] = None,
        label: Optional[str] = None,
        session: Any = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> dict[str, Any]:
        tf_up = timeframe.strip().upper()
        if tf_up not in _VALID_TIMEFRAMES:
            raise ValueError(f"Invalid timeframe '{tf_up}'.")
        dtype_low = drawing_type.strip().lower()
        if dtype_low not in _VALID_DRAWING_TYPES:
            raise ValueError(f"Invalid drawing_type '{dtype_low}'.")
        if not points:
            raise ValueError("Drawing requires at least 1 anchor point.")
        store = resolve_port("terminal_store", TerminalStorePort)
        return dict(
            await store.create_chart_drawing(
                symbol=symbol,
                timeframe=tf_up,
                drawing_type=dtype_low,
                points=points,
                style=style,
                label=label,
                tx=session,
                tx_opener=session_factory,
            )
        )

    @staticmethod
    async def update_drawing(
        drawing_id: str,
        *,
        points: Optional[Sequence[Mapping[str, Any]]] = None,
        style: Optional[Mapping[str, Any]] = None,
        label: Optional[str] = None,
        timeframe: Optional[str] = None,
        session: Any = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Optional[dict[str, Any]]:
        if timeframe is not None and timeframe.strip():
            tf_up = timeframe.strip().upper()
            if tf_up not in _VALID_TIMEFRAMES:
                raise ValueError(f"Invalid timeframe '{tf_up}'.")
        store = resolve_port("terminal_store", TerminalStorePort)
        updated = await store.update_chart_drawing(
            drawing_id,
            points=points,
            style=style,
            label=label,
            timeframe=timeframe,
            tx=session,
            tx_opener=session_factory,
        )
        return dict(updated) if updated is not None else None

    @staticmethod
    async def delete_drawing(
        drawing_id: str,
        *,
        session: Any = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> bool:
        store = resolve_port("terminal_store", TerminalStorePort)
        return await store.delete_chart_drawing(drawing_id, tx=session, tx_opener=session_factory)

    @staticmethod
    async def list_pending_orders(
        *,
        symbol: Optional[str] = None,
        is_paper: Optional[bool] = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> dict[str, Any]:
        store = resolve_port("terminal_store", TerminalStorePort)
        items = await store.list_active_pending_orders(symbol=symbol, is_paper=is_paper, tx_opener=session_factory)
        return {"items": items, "total": len(items)}

    @staticmethod
    async def modify_pending_order(
        ticket_or_id: object,
        *,
        trigger_price: Optional[float] = None,
        sl: Optional[float] = None,
        tp: Optional[float] = None,
        expiration_utc: Optional[str] = None,
        clear_expiration: bool = False,
        mt5_client: Any = None,
        risk_gate: Any = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> tuple[int, dict[str, Any]]:
        op_store = resolve_port("service_operator_store", ServiceOperatorStorePort)
        async with op_store.open_tx(tx_opener=session_factory) as session:
            return await _svc_modify_pending(
                session=session,
                ticket_or_id=ticket_or_id,
                trigger_price=trigger_price,
                sl=sl,
                tp=tp,
                expiration_utc=expiration_utc,
                clear_expiration=clear_expiration,
                broker_adapter=mt5_client,
                risk_gate=risk_gate,
            )

    @staticmethod
    async def cancel_pending_order(
        ticket_or_id: object,
        *,
        mt5_client: Any = None,
        reason: str = "Cancelled by operator",
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> tuple[int, dict[str, Any]]:
        op_store = resolve_port("service_operator_store", ServiceOperatorStorePort)
        async with op_store.open_tx(tx_opener=session_factory) as session:
            return await _svc_cancel_pending(
                session=session,
                ticket_or_id=ticket_or_id,
                broker_adapter=mt5_client,
                reason=reason,
            )

    @staticmethod
    async def evaluate_paper_pending_orders(
        market_bars_by_symbol: Mapping[str, Mapping[str, object]],
        *,
        now_utc: Optional[datetime] = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> dict[str, Any]:
        store = resolve_port("terminal_store", TerminalStorePort)
        return dict(
            await store.evaluate_paper_pending_orders(
                market_bars_by_symbol,
                now_utc=now_utc,
                tx_opener=session_factory,
            )
        )

    @staticmethod
    async def get_trade_history(
        *,
        symbol: Optional[str] = None,
        mode: str = "all",
        source: str = "all",
        strategy_id: Optional[str] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> dict[str, Any]:
        df = _parse_optional_iso(date_from)
        dt = _parse_optional_iso(date_to)
        store = resolve_port("terminal_store", TerminalStorePort)
        items, total = await store.list_closed_trade_history(
            symbol=symbol,
            mode=mode,
            source=source,
            strategy_id=strategy_id,
            date_from=df,
            date_to=dt,
            limit=limit,
            offset=offset,
            tx_opener=session_factory,
        )
        return {"items": items, "total": total, "limit": limit, "offset": offset}

    @staticmethod
    async def export_trade_history_csv(
        *,
        symbol: Optional[str] = None,
        mode: str = "all",
        source: str = "all",
        strategy_id: Optional[str] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> str:
        res = await TerminalWorkspaceService.get_trade_history(
            symbol=symbol,
            mode=mode,
            source=source,
            strategy_id=strategy_id,
            date_from=date_from,
            date_to=date_to,
            limit=5000,
            offset=0,
            session_factory=session_factory,
        )
        buf = io.StringIO()
        writer = csv.writer(buf)
        headers = [
            "id",
            "ticket",
            "symbol",
            "direction",
            "mode",
            "source_category",
            "strategy_id",
            "volume",
            "entry_price",
            "exit_price",
            "sl",
            "tp",
            "pnl_usd",
            "pnl_pct",
            "exit_reason",
            "holding_hours",
            "opened_at",
            "closed_at",
        ]
        writer.writerow(headers)
        for row in res["items"]:
            writer.writerow([neutralize_csv_cell(row.get(col)) for col in headers])
        return buf.getvalue()


__all__ = ["TerminalWorkspaceService"]
