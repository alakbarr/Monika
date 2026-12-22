"""Wave 15D tests closing exact residual gaps in _ibkr_execution_helpers.py and mt5/execution.py."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.infrastructure.brokers import _ibkr_execution_helpers as ibkr_mod
from monika.infrastructure.brokers.mt5 import execution as ex_mod
from monika.infrastructure.database.models import PaperTradeRecord, Position


class _FakeResult:
    def __init__(self, one: object = None, many: list[object] | None = None) -> None:
        self._one = one
        self._many = many if many is not None else []

    def scalar_one_or_none(self) -> object:
        return self._one

    def scalars(self) -> object:
        return SimpleNamespace(all=lambda: self._many)


@pytest.mark.asyncio
async def test_ibkr_submit_order_sets_gtd_expiration_for_limit_order() -> None:
    # Covers _ibkr_execution_helpers.py:139-140 (GTD expiration_utc on LMT/STP submit_order)
    made_orders: list[SimpleNamespace] = []

    def _make_ib_order(**kw: object) -> SimpleNamespace:
        ord_obj = SimpleNamespace(orderId=42, permId=420, tif="DAY", goodTillDate="", **kw)
        made_orders.append(ord_obj)
        return ord_obj

    async def _sleep(_s: float) -> None:
        return None

    parent_trade = SimpleNamespace(
        order=SimpleNamespace(orderId=42, permId=420),
        orderStatus=SimpleNamespace(status="PreSubmitted", avgFillPrice=0.0, filled=0.0),
    )
    adapter = SimpleNamespace(
        is_connected=AsyncMock(return_value=True),
        require_bracket_sl=False,
        fill_wait_timeout_seconds=1.0,
        _qualify_contract=AsyncMock(return_value=SimpleNamespace(symbol="EUR")),
        _make_ib_order=_make_ib_order,
        _ib=SimpleNamespace(
            placeOrder=lambda _c, _o: parent_trade,
            sleep=_sleep,
        ),
    )
    order = SimpleNamespace(
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        order_type="LIMIT",
        price=1.1000,
        sl=None,
        tp=None,
        client_order_id="cid-gtd-1",
        expiration_utc=datetime(2026, 8, 20, 14, 30, tzinfo=timezone.utc),
    )
    res = await ibkr_mod.submit_order(adapter, order)
    assert len(made_orders) == 1
    assert made_orders[0].tif == "GTD"
    assert made_orders[0].goodTillDate == "20260820 14:30:00 UTC"
    assert isinstance(res, dict)


@pytest.mark.asyncio
async def test_mt5_sync_positions_deal_summary_edge_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers mt5/execution.py: 612->614 (z_close_dt None), 616-617 (z_prof not None),
    # 620->622 (z_px None), 678-679 (d_prof None with accounting_status), 687->690 (no deals & no accounting_status)
    import monika.domain.risk.position_math as pm_mod

    now = datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc)
    existing_pos = Position(
        id=1,
        mt5_ticket=100,
        symbol="EURUSD",
        direction="buy",
        volume=0.5,
        entry_price=1.1000,
        opened_at=now,
        status="open",
        is_paper=False,
    )
    missing_with_deals = Position(
        id=2,
        mt5_ticket=200,
        symbol="EURUSD",
        direction="buy",
        volume=0.2,
        entry_price=1.1000,
        opened_at=now,
        status="open",
        is_paper=False,
        analysis_id=88,
    )
    missing_no_attr = SimpleNamespace(
        id=3,
        mt5_ticket=300,
        symbol="GBPUSD",
        direction="sell",
        volume=0.1,
        entry_price=1.2500,
        opened_at=now,
        closed_at=None,
        status="open",
        is_paper=False,
        analysis_id=None,
    )
    pt = PaperTradeRecord(
        analysis_id=88,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1000,
        stop_loss=1.0900,
        take_profit=1.1200,
        status="open",
        opened_at=now,
    )

    mixin = ex_mod.MT5ExecutionMixin()
    mixin.ensure_connected = AsyncMock(return_value=True)
    mixin._safe_broker_offset = AsyncMock(return_value=0)
    mixin._broker_utc_offset_seconds = 0
    mixin.get_open_positions = AsyncMock(return_value=[{"ticket": 100, "volume": 0.0}])
    mixin.get_orders = AsyncMock(return_value=[])
    mixin.get_deal_history = AsyncMock(return_value=[])

    async def _fake_run(_fn: object, ticket: int = 0, *_a: object, **_k: object) -> list[dict[str, object]]:
        if ticket == 100:
            return [{"ticket": 1, "profit": 25.5}]
        if ticket == 200:
            return [{"ticket": 2, "profit": None}]
        return []

    mixin._run = AsyncMock(side_effect=_fake_run)
    monkeypatch.setattr(pm_mod, "extract_mt5_close_deal_utc", lambda *_a, **_k: None)

    def _summarize(deals: list[dict[str, object]]) -> tuple[float | None, float | None, int]:
        if deals and deals[0].get("ticket") == 1:
            return 25.5, None, 4
        return None, None, 0

    monkeypatch.setattr(pm_mod, "summarize_mt5_close_deals", _summarize)
    monkeypatch.setattr(pm_mod, "map_mt5_deal_reason", lambda _r: "tp")

    class _Sess:
        def __init__(self) -> None:
            self._n = 0

        async def execute(self, *_a: object, **_k: object) -> _FakeResult:
            self._n += 1
            if self._n == 1:
                return _FakeResult(one=existing_pos)
            if self._n == 2:
                return _FakeResult(many=[missing_with_deals, missing_no_attr])
            return _FakeResult(one=pt)

        def add(self, _o: object) -> None:
            return None

        async def commit(self) -> None:
            return None

    await mixin.sync_positions_from_mt5(_Sess())
    assert existing_pos.pnl == 25.5
    assert existing_pos.accounting_status == "ok"
    assert missing_with_deals.accounting_status == "unreconciled_missing_deal"
    assert not hasattr(missing_no_attr, "accounting_status")
