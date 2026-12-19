"""Concurrency regression tests for ClientOrderEmulator partial TP1 locking (RC-31, RC-33)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from monika.domain.execution.order_emulator import ClientOrderEmulator, TrackedPosition


@pytest.mark.asyncio
async def test_order_emulator_tp1_close_runs_outside_lock_without_deadlock_or_duplicate() -> None:
    """close_fn may re-enter sync_positions while concurrent ticks arrive; TP1 fires once."""
    close_calls: list[int] = []

    class _FakeExecService:
        def __init__(self) -> None:
            self.emulator: ClientOrderEmulator | None = None
            self._partial_tp1_done_tickets: set[int] = set()

        async def close_position_by_ticket(self, ticket: int, **kwargs) -> dict:
            close_calls.append(int(ticket))
            assert self.emulator is not None
            # Re-entering sync_positions would deadlock if self._lock were still held!
            async with asyncio.timeout(1.0):
                await self.emulator.sync_positions(list(self.emulator._positions.values()))
            await asyncio.sleep(0.02)
            return {"success": True, "lots": kwargs.get("lots")}

    exec_svc = _FakeExecService()
    emu = ClientOrderEmulator(
        execution_service=exec_svc,
        settings={
            "trading": {
                "trailing_stop": {
                    "enabled": True,
                    "partial_tp_enabled": True,
                    "partial_tp1_fraction": 0.5,
                    "partial_tp1_atr_multiple": 1.0,
                    "partial_tp1_be_buffer_atr": 0.05,
                    "breakeven_atr_multiple": 1.8,
                }
            }
        },
    )
    exec_svc.emulator = emu

    pos = TrackedPosition(
        ticket=9001,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1000,
        current_sl=1.0980,
        current_tp=1.1060,
        atr=0.0010,
        total_volume=1.0,
    )
    emu._positions[9001] = pos

    tick = SimpleNamespace(symbol="EURUSD", bid=1.1015, ask=1.1016, last=1.1015)
    await asyncio.gather(emu.on_tick(tick), emu.on_tick(tick), emu.on_tick(tick))

    assert close_calls == [9001]
    assert pos.partial_tp1_executed is True
    assert 9001 in exec_svc._partial_tp1_done_tickets
