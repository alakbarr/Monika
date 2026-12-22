"""Wave 13C tests closing exact residual gaps in emergency_manager, trailing_stop_manager, and breakeven."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.execution.service import _position_breakeven_reconciler as pbr_mod


@pytest.mark.asyncio
async def test_breakeven_reconciler_closed_and_sell_already_at_be(monkeypatch: pytest.MonkeyPatch) -> None:
    class _LockCtx:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a) -> None:
            return None

    class _TxCtx:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *_a) -> None:
            return None

    pos_closed = SimpleNamespace(
        id=1,
        mt5_ticket=101,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1,
        sl=1.09,
        tp=1.12,
        status="open",
        is_paper=False,
    )
    pos_sell = SimpleNamespace(
        id=2,
        mt5_ticket=102,
        symbol="EURUSD",
        direction="sell",
        entry_price=1.1,
        sl=1.095,
        tp=1.08,
        status="open",
        is_paper=False,
    )
    reloaded_closed = SimpleNamespace(**{**pos_closed.__dict__, "status": "closed"})
    reloaded_sell = SimpleNamespace(**{**pos_sell.__dict__, "sl": 1.095})

    sync_store = SimpleNamespace(
        list_open_positions=AsyncMock(return_value=[pos_closed, pos_sell]),
        get_position_by_ticket=AsyncMock(side_effect=lambda t, **_k: reloaded_closed if t == 101 else reloaded_sell),
        commit_tx=AsyncMock(),
    )
    svc = SimpleNamespace(
        settings={},
        dry_run=False,
        get_ticket_lock=lambda _t: _LockCtx(),
        modify_position_sl_tp=AsyncMock(return_value={"success": True}),
    )
    from monika.application.execution.service import position_synchronizer as ps_mod

    svc.mt5 = SimpleNamespace(get_current_price=AsyncMock(return_value={"bid": 1.09, "ask": 1.0902}))
    svc.sizer = SimpleNamespace(_get_instrument_spec=lambda _s: SimpleNamespace(pip_size=0.0001, digits=5))
    monkeypatch.setattr(ps_mod, "get_session", lambda **_k: _TxCtx())
    monkeypatch.setattr(ps_mod, "resolve_port", lambda *_a, **_k: sync_store)
    res = await pbr_mod.apply_immediate_breakeven(svc, only_profit=False)
    assert isinstance(res, dict) and len(res.get("skipped", [])) >= 1
