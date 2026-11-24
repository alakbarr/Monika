"""Full statement and branch coverage tests for monika.core.contracts.plugin."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from monika.core.contracts.plugin import (
    BarClosedEvent,
    CircuitBreakerEvent,
    OrderStateChangedEvent,
    PluginMetadata,
    PluginState,
    RiskBreachEvent,
    TickPriceEvent,
    TradingPlugin,
)


class DummyPlugin(TradingPlugin):
    metadata = PluginMetadata(id="dummy_plugin", name="Dummy")


@pytest.mark.asyncio
async def test_trading_plugin_lifecycle_and_state() -> None:
    p1 = DummyPlugin({"a": 1})
    assert p1.config == {"a": 1}
    p2 = DummyPlugin("ctx", {"b": 2})
    assert p2.config == {"b": 2}
    p3 = DummyPlugin(config={"c": 3}, context="ctx3")
    assert p3.config == {"c": 3} and p3.context == "ctx3"
    p4 = DummyPlugin()
    assert p4.config == {}

    # status setter branches
    p4.status = PluginState.ACTIVE
    assert p4.state == PluginState.ACTIVE and p4.status == "ACTIVE"
    p4.status = "TIMEOUT_ERR"
    assert p4.state == PluginState.FAILED
    p4.status = "DEGRADED_MODE"
    assert p4.state == PluginState.DEGRADED
    p4.status = "STOP_NOW"
    assert p4.state == PluginState.STOPPED
    p4.status = "OTHER_CUSTOM"
    assert p4.state == PluginState.INITIALIZED

    # state setter branches (sync vs non-sync _status, non-enum delegation)
    p4.status = "CUSTOM_LABEL"
    p4.state = PluginState.RUNNING
    assert p4.status == "CUSTOM_LABEL" and p4.state == PluginState.RUNNING
    p4.status = PluginState.RUNNING.value
    p4.state = PluginState.PENDING
    assert p4.status == PluginState.PENDING.value
    p4.state = "FAIL_FAST"
    assert p4.state == PluginState.FAILED

    # disposers (LIFO sync + async + exception swallowed)
    order: list[str] = []

    def sync_disp() -> None:
        order.append("sync")

    async def async_disp() -> None:
        order.append("async")

    def fail_disp() -> None:
        raise RuntimeError("cleanup err")

    p4.add_disposer(sync_disp)
    p4.add_disposer(async_disp)
    p4.add_disposer(fail_disp)

    # default hooks
    p4.on_context_ready("new_ctx")
    assert p4.context == "new_ctx"
    dummy_ctr: Any = SimpleNamespace(get=lambda _n: None, register=lambda _n, _i: None)
    dummy_bus: Any = SimpleNamespace(publish=lambda _e: None, subscribe=lambda *_a: None)
    await p4.on_register(dummy_ctr, dummy_bus)
    assert await p4.on_preflight(dummy_ctr) == (True, [])
    await p4.on_recovery(dummy_ctr)
    await p4.on_start(dummy_ctr, None)
    await p4.on_tick(TickPriceEvent(symbol="EURUSD", bid=1.1, ask=1.1))
    await p4.on_bar(BarClosedEvent(symbol="EURUSD", timeframe="M15"))
    await p4.on_order_state(OrderStateChangedEvent(order_id="1", symbol="EURUSD", old_state="NEW", new_state="FILLED"))
    await p4.on_risk_breach(RiskBreachEvent(breach_type="max_dd", details={"reason": "test"}))
    await p4.on_circuit_breaker(CircuitBreakerEvent(component="risk", reason="halted"))
    await p4.on_config_reload({"reloaded": True})
    assert p4.config["reloaded"] is True

    await p4.on_stop()
    assert order == ["async", "sync"]
    assert p4.state == PluginState.STOPPED and p4.status == PluginState.STOPPED.value
