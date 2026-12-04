"""Domain port for Workspace III (Terminal) & Workspace IV (Closed Trade History)."""

from __future__ import annotations

from datetime import datetime
from typing import Mapping, Optional, Protocol, Sequence, runtime_checkable


@runtime_checkable
class TerminalStorePort(Protocol):
    """Persistence port for chart drawings, manual pending orders, and closed trade history."""

    async def list_chart_drawings(
        self,
        symbol: str,
        *,
        timeframe: Optional[str] = None,
        tx: Optional[object] = None,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]: ...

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
    ) -> dict[str, object]: ...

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
    ) -> Optional[dict[str, object]]: ...

    async def delete_chart_drawing(
        self,
        drawing_id: str,
        *,
        tx: Optional[object] = None,
        tx_opener: Optional[object] = None,
    ) -> bool: ...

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
    ) -> dict[str, object]: ...

    async def list_active_pending_orders(
        self,
        *,
        symbol: Optional[str] = None,
        is_paper: Optional[bool] = None,
        tx: Optional[object] = None,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]: ...

    async def get_pending_order(
        self,
        ticket_or_id: object,
        *,
        tx: Optional[object] = None,
        tx_opener: Optional[object] = None,
    ) -> Optional[dict[str, object]]: ...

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
    ) -> Optional[dict[str, object]]: ...

    async def cancel_pending_order(
        self,
        ticket_or_id: object,
        *,
        reason: str = "Pending order cancelled by operator",
        expired: bool = False,
        tx: Optional[object] = None,
        tx_opener: Optional[object] = None,
    ) -> Optional[dict[str, object]]: ...

    async def evaluate_paper_pending_orders(
        self,
        market_bars_by_symbol: Mapping[str, Mapping[str, object]],
        *,
        now_utc: Optional[datetime] = None,
        tx: Optional[object] = None,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]: ...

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
    ) -> tuple[list[dict[str, object]], int]: ...


__all__ = ["TerminalStorePort"]
