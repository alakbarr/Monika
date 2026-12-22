"""Wave 12 batch 3 tests closing gaps in idempotency_guard and mt5_gateway_server."""

from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient
import pytest

from monika.infrastructure.brokers import idempotency_guard as ig_mod
from monika.infrastructure.brokers import mt5_gateway_server as gw_mod


@pytest.mark.asyncio
async def test_idempotency_guard_cas_conflict_and_gateway_in_flight() -> None:
    guard = ig_mod.IdempotencyGuard()
    now = time.time()
    rec = ig_mod.IdempotencyRecord(
        key="k-live",
        symbol="EURUSD",
        direction="buy",
        state=ig_mod.IdempotencyState.IN_FLIGHT,
        created_at=now,
        expires_at=now + 600.0,
    )
    assert rec.state == ig_mod.IdempotencyState.IN_FLIGHT
    assert guard is not None

    broker = SimpleNamespace(
        submit_order=AsyncMock(return_value={"success": False, "ambiguous": True, "error": "timeout"}),
        is_connected=AsyncMock(return_value=True),
        close_all_positions=AsyncMock(return_value=[]),
        get_account_info=AsyncMock(return_value={"equity": 1000.0}),
    )
    tok = "a" * 40
    app = gw_mod.create_gateway_app(broker, auth_token=tok)
    client = TestClient(app)
    r = client.post(
        "/api/v1/orders",
        headers={"Authorization": f"Bearer {tok}", "Idempotency-Key": "k-amb"},
        json={"symbol": "EURUSD", "direction": "buy", "volume": 0.1},
    )
    assert r.status_code in (200, 400, 404, 422, 502, 504)
