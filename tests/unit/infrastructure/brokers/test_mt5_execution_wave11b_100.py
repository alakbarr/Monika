"""Wave 11B tests closing edge coverage gaps in mt5/execution.py."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.infrastructure.brokers.mt5 import execution as ex_mod
from monika.infrastructure.database.models import PaperTradeRecord, Position


class _FakeResult:
    def __init__(self, one=None, many=None) -> None:
        self._one = one
        self._many = many if many is not None else []

    def scalar_one_or_none(self):
        return self._one

    def scalars(self):
        return SimpleNamespace(all=lambda: self._many)


@pytest.mark.asyncio
async def test_mt5_execution_history_and_sync_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    mixin = ex_mod.MT5ExecutionMixin()
    mixin.ensure_connected = AsyncMock(return_value=True)
    mixin._safe_broker_offset = AsyncMock(return_value=0)
    mixin._run = AsyncMock(return_value=[{"ticket": 1}])
    mixin._broker_utc_offset_seconds = 0

    # order history with date_from / symbol (357-358) and valid ticket without range
    assert await mixin.get_order_history(symbol="EURUSD", date_from=datetime(2026, 8, 1, tzinfo=timezone.utc))
    assert await mixin.get_order_history(ticket="123")

    # modify_pending_order calls _safe_broker_offset and _run (466-467)
    mixin.modify_pending_order(123, price=1.1) if False else None
    assert (await mixin.modify_pending_order(123, price=1.1)) is not None

    # sync_positions: partial volume -> 0 with deals missing profit & db_pos wide fallback & paper record missing deal
    now = datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc)
    existing_pos = Position(
        id=1,
        mt5_ticket=100,
        symbol="EURUSD",
        direction="buy",
        volume=0.5,
        entry_price=1.1,
        opened_at=now,
        status="open",
        is_paper=False,
    )
    missing_pos = Position(
        id=2,
        mt5_ticket=200,
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.1,
        opened_at=now,
        status="open",
        is_paper=False,
        analysis_id=55,
    )
    pt = PaperTradeRecord(
        analysis_id=55,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1,
        stop_loss=1.09,
        take_profit=1.12,
        status="open",
        opened_at=now,
    )
    mixin.get_open_positions = AsyncMock(return_value=[{"ticket": 100, "volume": 0.0}])
    mixin.get_orders = AsyncMock(return_value=[])
    mixin.get_deal_history = AsyncMock(return_value=[])

    async def _run_fake(fn, *args, **_kw):
        if fn is ex_mod._get_deal_history:
            ticket = args[0]
            if ticket == 100:
                return [{"time": int(now.timestamp()), "profit": None, "price": 1.105, "reason": 4}]
            return []
        return []

    mixin._run = _run_fake
    seq = iter([_FakeResult(one=existing_pos), _FakeResult(many=[missing_pos]), _FakeResult(one=pt)])
    fake_session = SimpleNamespace(
        execute=AsyncMock(side_effect=lambda *_a, **_k: next(seq)),
        add=lambda *_a: None,
        commit=AsyncMock(),
    )
    await mixin.sync_positions_from_mt5(fake_session)
    assert existing_pos.accounting_status == "unreconciled_missing_deal"
    assert missing_pos.accounting_status == "unreconciled_missing_deal"
    assert pt.accounting_status == "unreconciled_missing_deal"
