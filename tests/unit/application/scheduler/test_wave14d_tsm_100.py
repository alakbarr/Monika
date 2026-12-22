"""Wave 14D tests closing exact residual gaps in trailing_stop_manager.py."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.scheduler import trailing_stop_manager as tsm_mod
from monika.core.container import ServiceContainer
from monika.domain.ports.scheduler_trade_store_port import SchedulerTradeStorePort


class _DummyTx:
    async def __aenter__(self) -> object:
        return SimpleNamespace(commit=AsyncMock(), rollback=AsyncMock())

    async def __aexit__(self, *_a: object) -> None:
        return None


@pytest.mark.asyncio
async def test_trailing_stop_manager_residual_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers 195 (fixed_horizon_only skips non-fixed pos), 243->252 (sl_syncs empty),
    # 326 (accounting_status='unreconciled_missing_deal'), 364-366 (deferred paper close),
    # 524 (mark_symbol_closed without gen_before)
    import json

    container = ServiceContainer.get_instance()
    had_s = container.has("scheduler_trade_store")
    prev_s = container.get("scheduler_trade_store") if had_s else None

    pos_non_fixed = SimpleNamespace(
        id=1,
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.1,
        mt5_ticket=None,
        pair_group_id=None,
        is_paper=True,
        trailing_override_json=json.dumps({"mode": "standard"}),
        source_strategy_id="edge",
        decision_source="edge",
        status="open",
        closed_at=None,
    )

    fake_store = MagicMock(spec=SchedulerTradeStorePort)
    fake_store.list_open_positions = AsyncMock(return_value=[pos_non_fixed])
    fake_store.list_open_positions_for_symbols = AsyncMock(return_value=[])
    fake_store.update_position_trailing_override = AsyncMock()
    container.register_instance("scheduler_trade_store", fake_store)

    monkeypatch.setattr(tsm_mod, "get_session", lambda **_k: _DummyTx())
    monkeypatch.setattr(tsm_mod.clock, "now", lambda: datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc))

    try:
        mgr = tsm_mod.TrailingStopManager(
            settings={
                "paper_trading": {"enabled": True},
                "trading": {"ai_engine": "macro_regime_council", "trailing_stop": {"enabled": False}},
            },
            execution_service=SimpleNamespace(dry_run=True),
        )
        mgr._is_forex_blocked = False
        fake_store.list_positions_by_status = AsyncMock(return_value=[pos_non_fixed])
        fake_store.get_latest_atr_indicator = AsyncMock(return_value=0.001)

        # 195: fixed_horizon_only skips non-fixed mode
        res = await mgr.run_once(prefetched_positions=[pos_non_fixed])
        assert res["adjustments"] == []

        # 243->252: flush with ov_updates non-empty, sl_syncs empty
        mgr._deferred_override_updates = [(1, "{}")]
        mgr._deferred_close_syncs = []
        mgr._deferred_paper_sl_syncs = []
        await mgr._flush_deferred_writes(fake_store)
        assert fake_store.update_position_trailing_override.await_count == 1

        # 326: unreconciled_missing_deal when usd_pnl is None
        from monika.domain.risk import position_math as pm_mod

        monkeypatch.setattr(pm_mod, "compute_paper_position_pnl_usd", lambda **_k: None)
        target = SimpleNamespace(
            symbol="EURUSD", direction="buy", entry_price=1.1, volume=0.1, pnl=0.0, accounting_status="pending"
        )
        await mgr._apply_paper_close_to_tx(
            SimpleNamespace(),
            fake_store,
            pos=target,
            exit_price=1.11,
            reason="sl",
            now_utc=datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc),
        )
        assert target.accounting_status == "unreconciled_missing_deal"

        # 364-366: deferred close sync inside sqlalchemy-typed session
        class _FakeSASess:
            __module__ = "sqlalchemy.ext.asyncio.session"

        mgr._defer_db_writes = True
        mgr._deferred_close_syncs = []
        mgr.execution_service = None
        closed_ok = await mgr._close_position_with_paper_sync(
            _FakeSASess(), pos_non_fixed, requested_by="test", reason="sl", exit_price=1.09
        )
        assert closed_ok is True and len(mgr._deferred_close_syncs) == 1

        # 524: on_tick with empty positions and gen_before is None
        closed_marks: list[str] = []
        mgr.enabled = True
        mgr.order_emulator = None
        fake_store.list_positions_by_status = AsyncMock(return_value=[])
        mgr.state_cache = SimpleNamespace(
            is_fresh=lambda: True,
            is_kill_fresh=lambda: True,
            has_open_position=lambda _s: True,
            mark_symbol_closed=lambda s, **_k: closed_marks.append(s),
            mark_symbol_open=lambda _s: None,
        )
        mgr._last_tick_check = {}
        evt = SimpleNamespace(symbol="EURUSD", bid=1.1, ask=1.1002, last=1.1001)
        await mgr.on_tick(evt)
        assert closed_marks == ["EURUSD"]
    finally:
        if had_s and prev_s is not None:
            container.register_instance("scheduler_trade_store", prev_s)
