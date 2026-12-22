"""Unit tests closing remaining coverage gaps in monika.infrastructure.brokers."""

from __future__ import annotations

from datetime import datetime, timezone
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.infrastructure.brokers import _gateway_idempotency as gi
from monika.infrastructure.brokers import mt5_live_adapter as mla
from monika.infrastructure.brokers import simulated_broker_adapter as sba
from monika.infrastructure.brokers.broker_adapter import BrokerAdapter
from monika.infrastructure.brokers.mt5 import primitives as mt5_prim


@pytest.mark.asyncio
async def test_simulated_broker_mt5_adapter_primitives_and_idempotency_edges(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # simulated_broker_adapter.py: modify_pending_order fallback attrs, close missing ticket, get_deals filters
    sim = sba.SimulatedBrokerAdapter(initial_balance=10000.0)
    ord_obj = SimpleNamespace(
        client_order_id="cid_1",
        symbol="EURUSD",
        direction="buy",
        requested_volume=0.1,
        requested_price=1.1000,
        stop_loss=1.0950,
        take_profit=1.1100,
        order_type="limit",
    )
    sim.pending_orders["cid_1"] = ord_obj
    sim.pending_order_kwargs["cid_1"] = {}
    mod_res = await sim.modify_pending_order("cid_1", price=1.1010, sl=1.0960, tp=1.1120)
    assert mod_res.get("success") is True or ord_obj.requested_price == 1.1010

    miss_close = await sim.close_position(999999)
    assert miss_close["success"] is False

    sim.deal_history = [
        {"position_id": 1, "ticket": 11, "order": 111, "symbol": "EUR/USD"},
        {"position_id": 2, "ticket": 22, "order": 222, "symbol": "GBPUSD"},
    ]
    assert len(await sim.get_deal_history(ticket=1, symbol="EURUSD")) == 1
    assert await sim.get_deal_history(ticket=1, symbol="USDJPY") == []

    # mt5_live_adapter.py: place_order expiration_utc + modify_pending_order supported & unsupported
    exp_dt = datetime(2026, 9, 1, 12, 0, tzinfo=timezone.utc)
    fake_mt5 = SimpleNamespace(
        place_order=AsyncMock(return_value={"success": True, "ticket": 1001}),
        modify_pending_order=AsyncMock(return_value={"success": True, "ticket": 1001}),
    )
    adapter = mla.MT5LiveAdapter(mt5_client=fake_mt5)
    o_place = SimpleNamespace(
        symbol="EURUSD",
        direction="buy",
        requested_volume=0.1,
        requested_price=1.1000,
        order_type="limit",
        client_order_id="c_exp",
        expiration_utc=exp_dt,
    )
    await adapter.submit_order(order=o_place, sl=1.09, tp=1.11, expiration_utc=exp_dt)
    assert fake_mt5.place_order.call_args.kwargs.get("expiration_utc") == exp_dt

    assert (await adapter.modify_pending_order(1001, price=1.101, sl=1.095, tp=1.111, expiration_utc=exp_dt))[
        "success"
    ] is True
    adapter_no_mod = mla.MT5LiveAdapter(mt5_client=SimpleNamespace())
    assert (await adapter_no_mod.modify_pending_order(1001, price=1.101))["success"] is False

    # mt5/primitives.py: _is_connected when account_info is None or terminal_info.connected is False
    fake_mt5_none = SimpleNamespace(account_info=lambda: None)
    monkeypatch.setitem(sys.modules, "MetaTrader5", fake_mt5_none)
    assert mt5_prim._is_connected() is False
    fake_mt5_disc = SimpleNamespace(
        account_info=lambda: SimpleNamespace(login=1, trade_mode=0),
        terminal_info=lambda: SimpleNamespace(connected=False),
    )
    monkeypatch.setitem(sys.modules, "MetaTrader5", fake_mt5_disc)
    assert mt5_prim._is_connected() is False

    # broker_adapter.py default get_deal_history returns []
    assert await BrokerAdapter.get_deal_history(sim) == []

    # _gateway_idempotency.py eviction breaks cleanly when all entries are AMBIGUOUS_RECONCILE
    cache = gi.GatewayIdempotencyCache(max_entries=16)
    for i in range(16):
        k = f"amb_{i}"
        await cache.begin(k)
        await cache.mark_ambiguous(k, "timeout")
    cache._prune_unlocked(9e9)
    assert len(cache._entries) == 16
