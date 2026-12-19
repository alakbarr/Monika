"""Deterministic concurrency tests for close vs modify SL/TP and breakeven monotonic SL (RC-18, RC-35)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

import pytest

from monika.application.execution.execution_service import ExecutionService
from monika.application.execution.service._position_breakeven_reconciler import (
    apply_immediate_breakeven,
    reconcile_inflight_orders,
)
from monika.infrastructure.brokers.simulated_broker_adapter import SimulatedBrokerAdapter
from monika.infrastructure.database import db as database_db
from monika.infrastructure.database.models import Order, OrderStatus, Position


@pytest.mark.asyncio
async def test_close_waits_for_modify_sl_instead_of_false_reject(
    db_session: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def _sess_ctx(*_a: Any, **_kw: Any) -> Any:
        yield db_session

    monkeypatch.setattr(database_db, "get_session", _sess_ctx)

    adapter = SimulatedBrokerAdapter(initial_balance=10000.0)
    adapter.set_tick("EURUSD", bid=1.1000, ask=1.1002)
    pos_row = Position(
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.1000,
        sl=1.0950,
        tp=1.1100,
        mt5_ticket=7001,
        status="open",
        is_paper=False,
        opened_at=datetime.now(timezone.utc),
    )
    db_session.add(pos_row)
    await db_session.commit()

    adapter.positions[7001] = {
        "ticket": 7001,
        "symbol": "EURUSD",
        "direction": "buy",
        "volume": 0.1,
        "price_open": 1.1000,
        "sl": 1.0950,
        "tp": 1.1100,
    }

    mod_entered = asyncio.Event()
    release_mod = asyncio.Event()

    async def _slow_modify(ticket: int, sl: float | None = None, tp: float | None = None) -> dict[str, Any]:
        mod_entered.set()
        await release_mod.wait()
        if ticket in adapter.positions:
            if sl is not None:
                adapter.positions[ticket]["sl"] = sl
            if tp is not None:
                adapter.positions[ticket]["tp"] = tp
            return {"success": True, "ticket": ticket, "sl": sl, "tp": tp}
        return {"success": False, "error": "not found"}

    monkeypatch.setattr(adapter, "modify_position", _slow_modify, raising=False)

    svc = ExecutionService(
        settings={"paper_trading": {"enabled": True, "initial_balance": 10000.0}, "trading": {"risk": {}}},
        mt5_client=adapter,
        broker_adapter=adapter,
        dry_run=False,
    )

    t_mod = asyncio.create_task(svc.modify_position_sl_tp(7001, sl=1.0980, requested_by="trailing"))
    await mod_entered.wait()

    t_close = asyncio.create_task(svc.close_position_by_ticket(7001, requested_by="operator", reason="manual"))
    await asyncio.sleep(0.05)
    assert not t_close.done(), "close_position_by_ticket must wait for modify_position_sl_tp instead of failing early"

    release_mod.set()
    mod_res, close_res = await asyncio.gather(t_mod, t_close)
    assert mod_res["success"] is True
    assert close_res["success"] is True


@pytest.mark.asyncio
async def test_breakeven_never_widens_trailing_profit_lock_and_reconcile_respects_grace(
    db_session: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def _sess_ctx(*_a: Any, **_kw: Any) -> Any:
        yield db_session

    monkeypatch.setattr(database_db, "get_session", _sess_ctx)

    adapter = SimulatedBrokerAdapter(initial_balance=10000.0)
    adapter.set_tick("EURUSD", bid=1.1100, ask=1.1102)
    pos = Position(
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.1000,
        sl=1.0950,
        tp=1.1200,
        mt5_ticket=8001,
        status="open",
        is_paper=False,
        opened_at=datetime.now(timezone.utc),
    )
    # Two identical in-flight orders: one brand-new (inside grace window), two old competing for 1 broker ticket
    now = datetime.now(timezone.utc)
    o_fresh = Order(
        client_order_id="cid_fresh",
        symbol="GBPUSD",
        order_type="market",
        direction="buy",
        requested_price=1.25,
        requested_volume=0.1,
        status=OrderStatus.SUBMITTED,
        replay_policy="never",
        is_paper=False,
        created_at=now,
        updated_at=now,
    )
    db_session.add_all([pos, o_fresh])
    await db_session.commit()

    # Simulate TrailingStopManager advancing SL above entry while breakeven runs
    svc = ExecutionService(
        settings={"paper_trading": {"enabled": True, "initial_balance": 10000.0}, "trading": {"risk": {}}},
        mt5_client=adapter,
        broker_adapter=adapter,
        dry_run=False,
    )
    orig_price = adapter.get_current_price

    async def _advancing_price(sym: str) -> dict[str, Any]:
        pos.sl = 1.1050  # profit lock above entry 1.1000!
        await db_session.commit()
        return await orig_price(sym)

    monkeypatch.setattr(adapter, "get_current_price", _advancing_price)

    be_res = await apply_immediate_breakeven(svc, only_profit=True, symbol="EURUSD")
    assert be_res["updated_count"] == 0
    assert pos.sl == pytest.approx(1.1050)

    # Runtime reconcile must NOT kill fresh in-flight order inside grace window
    rec_res = await reconcile_inflight_orders(svc, cold_boot=False, inflight_grace_seconds=30.0)
    assert rec_res["interrupted"] == 0
    assert o_fresh.status == OrderStatus.SUBMITTED
