"""Concurrency regression tests for SimulatedBrokerAdapter (RC-05)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from monika.infrastructure.brokers.simulated_broker_adapter import SimulatedBrokerAdapter


@pytest.mark.asyncio
async def test_simulated_broker_concurrent_submit_and_close_balance_integrity() -> None:
    """20 concurrent submits and closes must never lose balance/margin or double-close."""
    adapter = SimulatedBrokerAdapter(
        initial_balance=100_000.0,
        leverage=100.0,
        fill_latency_ms=0.0,
    )

    orders = [
        SimpleNamespace(
            client_order_id=f"conc-{i}",
            symbol="EURUSD",
            direction="buy",
            volume=0.01,
            order_type="market",
            requested_price=None,
            sl=None,
            tp=None,
            comment=f"c{i}",
        )
        for i in range(20)
    ]

    submit_results = await asyncio.gather(*(adapter.submit_order(o) for o in orders))
    tickets = [int(r["ticket"]) for r in submit_results if r.get("success")]
    assert len(tickets) == 20

    positions = await adapter.get_positions()
    assert len(positions) == 20
    info = await adapter.get_account_info()
    assert info["margin"] > 0.0

    # Fire two concurrent close requests per ticket: strictly one succeeds per ticket.
    close_calls = [adapter.close_position(t) for t in tickets for _ in range(2)]
    close_results = await asyncio.gather(*close_calls)
    success_count = sum(1 for r in close_results if r.get("success"))
    assert success_count == 20
    assert len(await adapter.get_positions()) == 0
    final_info = await adapter.get_account_info()
    assert final_info["margin"] == 0.0
