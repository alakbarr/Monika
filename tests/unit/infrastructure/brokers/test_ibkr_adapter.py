# ==============================================================================
# File: tests/execution/test_ibkr_adapter.py
# Description: Wave 6 full integration & behavioral tests for rebuilt IBKRBrokerAdapter
# ==============================================================================

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from monika.application.execution.broker_registry import BrokerAdapterRegistry
from monika.core.config import IBKRConfig, TradingAgentConfig, migrate_config
from monika.domain.execution.broker_plugin import OrderRequest
from monika.infrastructure.brokers.broker_adapter import create_broker_adapter_from_settings
from monika.infrastructure.brokers.ibkr_adapter import (
    IBKR_LIVE_PORTS,
    IBKRBrokerAdapter,
    IBKRClientProtocol,
    _deterministic_position_ticket,
)


class _FakeTrade:
    def __init__(self, contract, order, status="PreSubmitted", filled=0.0, avg_price=0.0):
        self.contract = contract
        self.order = order
        self.orderStatus = SimpleNamespace(status=status, filled=filled, avgFillPrice=avg_price)
        self._done = status in ("Filled", "Cancelled", "ApiCancelled", "Inactive")

    def isDone(self) -> bool:
        return self._done


class _FakeIBClient:
    """High-fidelity stateful in-memory IBKR client double satisfying IBKRClientProtocol."""

    def __init__(self) -> None:
        self._connected = False
        self.next_order_id = 101
        self.next_con_id = 9001
        self.fail_qualify = False
        self.mkt_data_calls: list[str] = []
        self.cancelled_mkt_data: list[str] = []
        self.placed_trades: list[_FakeTrade] = []
        self.cancelled_orders: list[int] = []
        self.ticks_by_symbol: dict[str, tuple[float, float, float]] = {}
        self.next_fill_status = "Filled"
        self.next_fill_price = 1.1002
        self.open_positions: list[Any] = []
        self.summary_items: list[Any] = [
            SimpleNamespace(tag="NetLiquidation", value="25000.50"),
            SimpleNamespace(tag="TotalCashValue", value="24100.25"),
            SimpleNamespace(tag="InitMarginReq", value="1250.00"),
            SimpleNamespace(tag="AvailableFunds", value="23750.50"),
            SimpleNamespace(tag="GrossPositionValue", value="50001.00"),
        ]

    def isConnected(self) -> bool:
        return self._connected

    async def connectAsync(self, host: str = "127.0.0.1", port: int = 7497, clientId: int = 1, timeout: float = 15.0):
        self._connected = True
        return self

    def disconnect(self) -> None:
        self._connected = False

    def managedAccounts(self) -> list[str]:
        return ["DU999999"]

    async def qualifyContractsAsync(self, *contracts: Any) -> list[Any]:
        if self.fail_qualify:
            return []
        out = []
        for c in contracts:
            if not getattr(c, "conId", 0):
                c.conId = self.next_con_id
                self.next_con_id += 1
            out.append(c)
        return out

    def reqMktData(
        self, contract: Any, genericTickList: str = "", snapshot: bool = False, regulatorySnapshot: bool = False
    ):
        sym = getattr(contract, "symbol", "UNKNOWN")
        self.mkt_data_calls.append(sym)
        bid, ask, last = self.ticks_by_symbol.get(sym, (1.1000, 1.1002, 1.1001))
        return SimpleNamespace(bid=bid, ask=ask, last=last, time=datetime.now(UTC))

    def cancelMktData(self, contract: Any) -> None:
        self.cancelled_mkt_data.append(getattr(contract, "symbol", "UNKNOWN"))

    def placeOrder(self, contract: Any, order: Any) -> _FakeTrade:
        oid = self.next_order_id
        self.next_order_id += 1
        order.orderId = oid
        order.permId = oid + 50000
        qty = float(getattr(order, "totalQuantity", 0.0))
        is_parent = int(getattr(order, "parentId", 0) or 0) == 0
        status = self.next_fill_status if is_parent else "PreSubmitted"
        filled = qty if status == "Filled" else 0.0
        avg = self.next_fill_price if status == "Filled" else 0.0
        trade = _FakeTrade(contract, order, status=status, filled=filled, avg_price=avg)
        self.placed_trades.append(trade)
        return trade

    def cancelOrder(self, order: Any) -> None:
        self.cancelled_orders.append(int(getattr(order, "orderId", 0)))

    def openTrades(self) -> list[_FakeTrade]:
        return [t for t in self.placed_trades if not t.isDone()]

    def positions(self, account: str = "") -> list[Any]:
        return list(self.open_positions)

    def accountSummary(self, account: str = "") -> list[Any]:
        return list(self.summary_items)


def test_ibkr_config_schema_migration_and_factory_wiring():
    """Verify IBKRConfig defaults, migration preservation, and settings factory instantiation."""
    cfg = IBKRConfig()
    assert cfg.port == 7497
    assert cfg.allow_live_ports is False
    assert cfg.require_bracket_sl is True

    raw = {
        "_config_version": 2,
        "execution": {
            "adapter_type": "ibkr",
            "broker": "legacy_dead",
            "ibkr": {"enabled": True, "port": 4002, "client_id": 7, "account": "DU123"},
        },
    }
    migrated, modified = migrate_config(raw)
    assert modified is True
    assert "broker" not in migrated["execution"]
    assert migrated["execution"]["ibkr"]["port"] == 4002
    validated = TradingAgentConfig.model_validate(migrated)
    assert validated.execution is not None and validated.execution.ibkr is not None

    adapter = create_broker_adapter_from_settings(migrated)
    assert isinstance(adapter, IBKRBrokerAdapter)
    assert adapter.port == 4002
    assert adapter.client_id == 7
    assert adapter.account == "DU123"
    assert isinstance(BrokerAdapterRegistry.get("ibkr"), IBKRBrokerAdapter)


@pytest.mark.asyncio
async def test_ibkr_live_port_guard_blocks_live_ports_by_default():
    """Connecting to IBKR live ports (7496, 4001) fails closed unless allow_live_ports=True."""
    for live_port in IBKR_LIVE_PORTS:
        client = _FakeIBClient()
        adapter = IBKRBrokerAdapter(port=live_port, allow_live_ports=False, ib_client=client)
        assert isinstance(client, IBKRClientProtocol)
        assert await adapter.connect() is False
        assert await adapter.is_connected() is False
        with pytest.raises(PermissionError):
            adapter.validate_port_safety()

    allowed = IBKRBrokerAdapter(port=7496, allow_live_ports=True, ib_client=_FakeIBClient())
    assert await allowed.connect() is True
    assert await allowed.is_connected() is True


@pytest.mark.asyncio
async def test_ibkr_tick_validation_lru_eviction_and_disconnect_cleanup():
    """Verify bounded ticker cache evicts oldest subscriptions and disconnect cancels active feeds."""
    client = _FakeIBClient()
    adapter = IBKRBrokerAdapter(port=7497, max_active_tickers=2, ib_client=client)
    assert await adapter.connect() is True

    t1 = await adapter.get_tick("EURUSD")
    assert t1["status"] == "success"
    assert t1["bid"] == pytest.approx(1.1000)

    await adapter.get_tick("#AAPL")
    await adapter.get_tick("XAUUSD")
    assert len(client.cancelled_mkt_data) == 1

    # Invalid crossed quote fails closed
    client.ticks_by_symbol["MSFT"] = (200.0, 199.0, 0.0)
    bad = await adapter.get_tick("MSFT")
    assert bad["status"] == "invalid_quote"
    assert bad["bid"] == 0.0

    await adapter.disconnect()
    assert await adapter.is_connected() is False
    assert len(client.cancelled_mkt_data) >= 3


@pytest.mark.asyncio
async def test_ibkr_submit_order_bracket_sl_and_real_fill_wait():
    """Require SL on entries, transmit parent+TP+SL bracket atomically, and fail closed on missing/invalid SL."""
    client = _FakeIBClient()
    adapter = IBKRBrokerAdapter(port=7497, require_bracket_sl=True, fill_wait_timeout_seconds=0.5, ib_client=client)
    await adapter.connect()

    # 1. Missing SL rejected
    no_sl_res = await adapter.submit_order(
        OrderRequest(symbol="EURUSD", direction="buy", volume=0.10, price=1.1000, order_type="MARKET")
    )
    assert no_sl_res["success"] is False
    assert "stop_loss required" in no_sl_res["error"]

    # 2. Wrong-side SL rejected
    bad_sl_res = await adapter.submit_order(
        OrderRequest(symbol="EURUSD", direction="buy", volume=0.10, price=1.1000, sl=1.1050, order_type="MARKET")
    )
    assert bad_sl_res["success"] is False
    assert "Invalid SL" in bad_sl_res["error"]

    # 3. Valid bracket order -> 3 legs transmitted together
    res = await adapter.submit_order(
        OrderRequest(
            symbol="EURUSD",
            direction="buy",
            volume=0.10,
            price=1.1000,
            sl=1.0950,
            tp=1.1100,
            order_type="MARKET",
            client_order_id="ib_ord_1",
        )
    )
    assert res["success"] is True
    assert res["status"] == "Filled"
    assert res["executed_volume"] == pytest.approx(0.10)
    assert res["price"] == pytest.approx(1.1002)
    assert len(res["bracket_order_ids"]) == 3

    parent_ord = client.placed_trades[0].order
    tp_ord = client.placed_trades[1].order
    sl_ord = client.placed_trades[2].order
    assert parent_ord.transmit is False
    assert tp_ord.transmit is False
    assert sl_ord.transmit is True
    assert tp_ord.parentId == parent_ord.orderId
    assert sl_ord.parentId == parent_ord.orderId
    assert sl_ord.ocaGroup == f"monika_oca_{parent_ord.orderId}"

    # 4. Pending limit timeout fail-closed when stuck unsubmitted
    client.next_fill_status = "PendingSubmit"
    timeout_res = await adapter.submit_order(
        OrderRequest(
            symbol="EURUSD",
            direction="buy",
            volume=0.10,
            price=1.0980,
            sl=1.0930,
            order_type="LIMIT",
            client_order_id="ib_lmt_timeout",
        )
    )
    assert timeout_res["success"] is False
    assert timeout_res["status"] == "AMBIGUOUS_RECONCILE_REQUIRED"


@pytest.mark.asyncio
async def test_ibkr_positions_account_cancel_and_close_position():
    """Verify deterministic position tickets, decimal account parsing, order cancel, and reduce-only close."""
    client = _FakeIBClient()
    adapter = IBKRBrokerAdapter(port=7497, require_bracket_sl=True, ib_client=client)
    await adapter.connect()

    contract = SimpleNamespace(symbol="EURUSD", secType="CASH", conId=12087792)
    client.open_positions.append(
        SimpleNamespace(account="DU999999", contract=contract, position=20000.0, avgCost=1.0985)
    )

    positions = await adapter.get_positions()
    assert len(positions) == 1
    assert positions[0]["ticket"] == 12087792
    assert positions[0]["volume"] == pytest.approx(0.20)
    assert _deterministic_position_ticket("DU1", 0, "EURUSD", "CASH") == _deterministic_position_ticket(
        "DU1", 0, "EURUSD", "CASH"
    )

    acc = await adapter.get_account_info()
    assert acc["balance"] == pytest.approx(24100.25)
    assert acc["equity"] == pytest.approx(25000.50)
    assert acc["leverage"] == pytest.approx(2.0)

    # Cancel active order by orderRef
    client.placed_trades.append(
        _FakeTrade(
            contract,
            SimpleNamespace(
                orderId=301,
                permId=90301,
                action="BUY",
                orderType="LMT",
                totalQuantity=10000,
                lmtPrice=1.09,
                orderRef="cancel_me",
            ),
            status="Submitted",
        )
    )
    assert await adapter.cancel_order("cancel_me") is True
    assert 301 in client.cancelled_orders

    # Close unknown ticket fails closed
    missing_close = await adapter.close_position(99999999)
    assert missing_close["success"] is False

    # Close existing position (reduce-only allowed without bracket SL)
    client.next_fill_status = "Filled"
    client.next_fill_price = 1.1010
    closed = await adapter.close_position(12087792)
    assert closed["success"] is True
    assert closed["ticket"] == 12087792
    assert closed["price"] == pytest.approx(1.1010)
