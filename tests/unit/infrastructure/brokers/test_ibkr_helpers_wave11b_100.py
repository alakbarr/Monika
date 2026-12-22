"""Wave 11B tests closing edge coverage gaps in _ibkr_execution_helpers.py."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.infrastructure.brokers import _ibkr_execution_helpers as ibh


@pytest.mark.asyncio
async def test_ibkr_modify_pending_order_and_gtd_branches() -> None:
    # Disconnected returns False
    disc = SimpleNamespace(is_connected=AsyncMock(return_value=False), _ib=None)
    assert (await ibh.modify_pending_order(disc, 1))["success"] is False

    # Parent not found, skips trade with order=None (277->287, 280, 288)
    empty_ib = SimpleNamespace(openTrades=lambda: [SimpleNamespace(order=None)])
    adap_miss = SimpleNamespace(is_connected=AsyncMock(return_value=True), _ib=empty_ib)
    assert (await ibh.modify_pending_order(adap_miss, 999))["success"] is False

    # STP parent + unrelated child + SL/TP child modification with GTD expiration (294, 297-304, 317, 322)
    placed: list[object] = []
    p_ord = SimpleNamespace(
        orderId=10, permId=100, orderRef="ref10", orderType="STP", auxPrice=0.0, lmtPrice=0.0, tif="", goodTillDate=""
    )
    unrelated = SimpleNamespace(order=SimpleNamespace(orderId=99, parentId=88, orderRef="other", orderType="LMT"))
    sl_child = SimpleNamespace(
        order=SimpleNamespace(orderId=11, parentId=10, orderRef="ref10:sl", orderType="STP", auxPrice=0.0), contract="C"
    )
    tp_child = SimpleNamespace(
        order=SimpleNamespace(orderId=12, parentId=10, orderRef="ref10:tp", orderType="LMT", lmtPrice=0.0), contract="C"
    )
    p_trade = SimpleNamespace(order=p_ord, contract="C")
    ib_ok = SimpleNamespace(
        openTrades=lambda: [p_trade, unrelated, sl_child, tp_child],
        placeOrder=lambda _c, o: placed.append(o),
    )
    adap_ok = SimpleNamespace(is_connected=AsyncMock(return_value=True), _ib=ib_ok)
    exp = datetime(2026, 8, 20, 12, 0, tzinfo=timezone.utc)
    res = await ibh.modify_pending_order(adap_ok, 10, price=1.2, sl=1.1, tp=1.4, expiration_utc=exp)
    assert res["success"] is True and p_ord.auxPrice == 1.2 and p_ord.tif == "GTD"
    assert sl_child.order.auxPrice == 1.1 and tp_child.order.lmtPrice == 1.4

    # Exception path (333-335)
    ib_boom = SimpleNamespace(openTrades=lambda: (_ for _ in ()).throw(RuntimeError("ib down")))
    adap_boom = SimpleNamespace(is_connected=AsyncMock(return_value=True), _ib=ib_boom)
    res_err = await ibh.modify_pending_order(adap_boom, 10)
    assert res_err["success"] is False and "ib down" in res_err["error"]
