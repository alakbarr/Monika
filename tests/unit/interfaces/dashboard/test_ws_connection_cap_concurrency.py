"""Concurrency regression tests for WebSocket capacity slot reservations (RC-14)."""

from __future__ import annotations

import asyncio

import pytest

from monika.interfaces.dashboard.routes.ws.common import (
    _PENDING_WS_RESERVATIONS,
    promote_ws_reservation,
    release_ws_reservation,
    try_reserve_ws_slot,
)


@pytest.mark.asyncio
async def test_ws_slot_reservation_enforces_hard_cap_across_concurrent_handshakes() -> None:
    """20 concurrent handshakes against limit=5 must admit strictly <=5 sockets."""
    _PENDING_WS_RESERVATIONS.clear()
    active: set[object] = set()
    limit = 5
    admitted: list[object] = []

    async def _handshake(idx: int) -> bool:
        ws = object()
        if not try_reserve_ws_slot(ws, active, limit=limit):
            return False
        try:
            # Simulate async accept() + auth handshake delay where TOCTOU used to over-admit.
            await asyncio.sleep(0.01)
            if idx % 7 == 0:
                raise PermissionError("auth failed")
            promote_ws_reservation(ws, active)
            admitted.append(ws)
            return True
        except PermissionError:
            return False
        finally:
            release_ws_reservation(ws)

    results = await asyncio.gather(*(_handshake(i) for i in range(20)))
    assert len(admitted) <= limit
    assert sum(1 for ok in results if ok) == len(admitted)
    assert len(_PENDING_WS_RESERVATIONS) == 0
    assert len(active) == len(admitted)
