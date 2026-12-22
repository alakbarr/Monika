"""Wave 15C tests closing exact residual gaps in _order_reconciler_helpers.py."""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.scheduler import _order_reconciler_helpers as orh_mod


@pytest.mark.asyncio
async def test_order_reconciler_helpers_naive_dates_no_acct_status_and_closing_active(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers 325 (naive open_ref), 372->374 (no accounting_status attr on None profit),
    # 375->379 (deal_exit_px None), 420-421 (closing_active -> claimed_close=False), 432 (naive closed_ref)
    from monika.domain.risk import position_math as pm_mod

    naive_open = datetime(2026, 8, 9, 10, 0)
    naive_closed = datetime(2026, 8, 10, 11, 0)

    # Position 1: no accounting_status attr, naive opened_at, deal_profit=None, deal_exit_px=None
    pos1 = SimpleNamespace(
        id=1,
        mt5_ticket=101,
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        opened_at=naive_open,
        closed_at=None,
        pnl=None,
        exit_price=None,
        exit_reason=None,
        status="open",
        is_paper=False,
        analysis_id=None,
    )
    # Position 2: in _closing_tickets (420-421)
    pos2 = SimpleNamespace(
        id=2,
        mt5_ticket=202,
        symbol="GBPUSD",
        direction="buy",
        volume=0.1,
        opened_at=naive_open,
        closed_at=naive_closed,
        pnl=25.0,
        accounting_status="ok",
        exit_price=1.25,
        exit_reason=None,
        status="open",
        is_paper=False,
        analysis_id=None,
    )
    # Position 3: naive closed_at with claimed_close=True hits line 432
    pos3 = SimpleNamespace(
        id=3,
        mt5_ticket=303,
        symbol="USDJPY",
        direction="buy",
        volume=0.1,
        opened_at=naive_open,
        closed_at=naive_closed,
        pnl=10.0,
        accounting_status="ok",
        exit_price=150.0,
        exit_reason=None,
        status="open",
        is_paper=False,
        analysis_id=None,
    )

    store = SimpleNamespace(
        list_open_positions=AsyncMock(return_value=[pos1, pos2, pos3]),
        list_positions_by_status=AsyncMock(return_value=[pos1, pos2, pos3]),
        claim_position_closed=AsyncMock(return_value=True),
        commit_tx=AsyncMock(),
    )

    def _deals(_d, **_k):
        return (None, None, None)

    monkeypatch.setattr(pm_mod, "extract_mt5_close_deal_utc", lambda *_a, **_k: None)
    monkeypatch.setattr(
        pm_mod,
        "summarize_mt5_close_deals",
        lambda ds: (25.0, 1.25, "tp") if ds == ["d2"] else ((10.0, 150.0, "tp") if ds == ["d3"] else _deals(ds)),
    )
    monkeypatch.setattr(pm_mod, "map_mt5_deal_reason", lambda _r: "tp")

    async def _get_sym_deals(symbol: str = "", **_k: object) -> list[object]:
        if symbol == "EURUSD":
            return [{"position_id": 101}]
        return []

    closing_set: set[int] = set()
    acct_calls = {"n": 0}

    async def _get_acct() -> dict[str, float]:
        acct_calls["n"] += 1
        if acct_calls["n"] == 2:
            closing_set.add(202)
        return {"equity": 10000.0}

    from monika.application.scheduler import order_reconciler as or_mod

    monkeypatch.setattr(or_mod.clock, "now", lambda: naive_closed)

    reconciler = SimpleNamespace(
        settings={},
        broker_adapter=None,
        mt5_client=SimpleNamespace(
            get_open_positions=AsyncMock(return_value=[]),
            get_deal_history=_get_sym_deals,
            get_account_info=_get_acct,
            _broker_utc_offset_seconds=0,
        ),
        execution_service=SimpleNamespace(
            _closing_tickets=closing_set,
            gate=SimpleNamespace(update_risk_state=AsyncMock()),
        ),
        _store=store,
    )

    from unittest.mock import MagicMock

    from monika.core.container import ServiceContainer
    from monika.domain.ports.scheduler_trade_store_port import SchedulerTradeStorePort

    container = ServiceContainer.get_instance()
    had_s = container.has("scheduler_trade_store")
    prev_s = container.get("scheduler_trade_store") if had_s else None
    fake_store = MagicMock(spec=SchedulerTradeStorePort)
    fake_store.list_positions_by_status = AsyncMock(return_value=[pos1, pos2, pos3])
    fake_store.list_open_positions = AsyncMock(return_value=[pos1, pos2, pos3])
    fake_store.claim_position_closed = AsyncMock(return_value=True)
    fake_store.get_open_paper_trade_by_analysis = AsyncMock(return_value=None)
    fake_store.commit_tx = AsyncMock()
    container.register_instance("scheduler_trade_store", fake_store)

    try:
        stats = await orh_mod.reconcile_positions(
            reconciler,
            SimpleNamespace(),
            [],
        )
    finally:
        if had_s and prev_s is not None:
            container.register_instance("scheduler_trade_store", prev_s)
    assert isinstance(stats, dict) and stats["positions_checked"] == 3
