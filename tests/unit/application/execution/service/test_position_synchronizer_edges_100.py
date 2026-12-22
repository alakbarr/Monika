"""Unit tests closing all remaining coverage gaps in position_synchronizer."""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.execution.service import position_synchronizer as ps_mod
from monika.core.container import get_container


class _FakeTxCtx:
    async def __aenter__(self):
        return object()

    async def __aexit__(self, _et, _ev, _tb):
        return None


@pytest.mark.asyncio
async def test_position_synchronizer_remaining_edge_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    svc = ps_mod.PositionSynchronizerComponent()
    svc.settings = {"trading": {"decision_mode": "hybrid", "risk": {"max_daily_sl_hits": 1}}}
    svc.dry_run = False
    svc.mt5 = SimpleNamespace(
        sync_positions_from_mt5=AsyncMock(),
        get_account_info=AsyncMock(side_effect=RuntimeError("acct fail")),
        modify_position=AsyncMock(return_value={"success": True}),
    )
    svc.sizer = SimpleNamespace(_get_instrument_spec=lambda _sym: SimpleNamespace(contract_size=100000.0, digits=5))
    svc.gate = SimpleNamespace(update_risk_state=AsyncMock(side_effect=RuntimeError("gate err")))
    svc.effect_gate = SimpleNamespace(is_aborted=True)

    monkeypatch.setattr(ps_mod, "get_session", lambda **_k: _FakeTxCtx())
    fake_order_store = SimpleNamespace(
        open_transaction=lambda: _FakeTxCtx(),
        commit_tx=AsyncMock(),
    )
    fake_sync_store = SimpleNamespace(
        claim_position_closed=AsyncMock(return_value=True),
        find_latest_related_analysis=AsyncMock(return_value=None),
        add_trade_outcome=lambda *_a, **_k: None,
        count_today_sl_hits=AsyncMock(return_value=5),
        add_order_log=lambda *_a, **_k: None,
        get_position_by_ticket=AsyncMock(
            return_value=SimpleNamespace(
                id=1,
                mt5_ticket=1001,
                symbol="EURUSD",
                direction="buy",
                entry_price=1.1,
                sl=1.09,
                tp=1.11,
                is_paper=False,
                status="open",
            )
        ),
    )
    monkeypatch.setattr(
        ps_mod,
        "resolve_port",
        lambda name, _cls: fake_order_store if "order" in name else fake_sync_store,
    )
    # modify_position_sl_tp blocked by aborted EffectGate (line 477)
    assert (await svc.modify_position_sl_tp(1001, sl=1.09, tp=1.11))["success"] is False
    # modify_position_sl_tp timeout branch (lines 500-501)
    svc.effect_gate = None
    svc.broker_adapter = None
    svc._ensure_mt5_connected = AsyncMock(return_value=True)
    svc.mt5.modify_position = AsyncMock(side_effect=TimeoutError("timeout"))
    timeout_res = await svc.modify_position_sl_tp(1001, sl=1.09, tp=1.11)
    assert timeout_res["success"] is False

    # modify_position_sl_tp falls back to self.mt5.modify_position (line 499)
    svc.mt5.modify_position = AsyncMock(return_value={"success": True})
    mod_res = await svc.modify_position_sl_tp(1001, sl=1.09, tp=1.11)
    assert mod_res["success"] is True

    # Closed position with naive timestamps, DEAL_REASON_TP, exit_price=None fallback, no related_analysis
    naive_now = datetime(2026, 8, 10, 14, 0)
    pos_tp = SimpleNamespace(
        id=901,
        mt5_ticket=9001,
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.1000,
        sl=1.0950,
        tp=1.1100,
        pnl=25.0,
        opened_at=naive_now - timedelta(hours=1),
        closed_at=naive_now,
        _mt5_close_reason=ps_mod.DEAL_REASON_TP,
        _mt5_exit_price=None,
        comment="",
    )
    pos_sl = SimpleNamespace(
        id=None,
        mt5_ticket=9002,
        symbol="EURUSD",
        direction="sell",
        volume=0.1,
        entry_price=1.1000,
        sl=1.1050,
        tp=1.0900,
        pnl=None,
        opened_at=None,
        closed_at=None,
        _mt5_close_reason=ps_mod.DEAL_REASON_SL,
        _mt5_exit_price=1.1050,
        comment="",
    )
    svc.mt5.sync_positions_from_mt5 = AsyncMock(return_value={"closed_positions": [pos_tp, pos_sl]})
    svc._handle_stop_loss_hit = AsyncMock()
    monkeypatch.setattr(ps_mod.clock, "now", lambda: naive_now)
    from monika.application.benchmark import trade_trajectory_logger as ttl_mod

    def _fail_traj(*_a, **_k):
        raise RuntimeError("traj err")

    monkeypatch.setattr(ttl_mod.TradeTrajectoryLogger, "update_trajectory_outcome", _fail_traj)
    from monika.application.scheduler import cppi_nav_sync as cppi_mod

    monkeypatch.setattr(cppi_mod, "refresh_cppi_nav_state", AsyncMock(side_effect=RuntimeError("cppi err")))

    await svc.sync_positions()
    svc._handle_stop_loss_hit.assert_awaited_once()

    # Exercise claim_position_closed non-callable (136->158), self.gate=None (177->192),
    # add_trade_outcome error (314-315), and hybrid macro_council daily SL isolation (381)
    fake_sync_store.claim_position_closed = None
    fake_sync_store.add_trade_outcome = lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("outcome err"))
    svc.gate = None
    svc.mt5.sync_positions_from_mt5 = AsyncMock(return_value={"closed_positions": [pos_tp]})
    await svc.sync_positions()

    svc.gate = SimpleNamespace(pause_trading=AsyncMock())
    await ps_mod.PositionSynchronizerComponent._handle_stop_loss_hit(
        svc,
        object(),
        SimpleNamespace(
            mt5_ticket=9003,
            symbol="EURUSD",
            source_strategy_id="macro_regime_council",
            decision_source="macro_regime_council",
        ),
    )
    svc.gate.pause_trading.assert_not_awaited()
    assert get_container() is not None
