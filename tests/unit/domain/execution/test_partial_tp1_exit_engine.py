"""Unit & regression tests for Milestone 4B fail-closed Partial-TP1 + Runner exit engine."""

from __future__ import annotations

import json
import math
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from monika.application.scheduler import _trailing_stop_evaluators as tse_mod
from monika.application.scheduler import trailing_stop_manager as tsm_mod
from monika.core.primitives.event_bus import TickPriceEvent
from monika.core.risk.trailing_math import compute_partial_tp1_plan
from monika.domain.execution.order_emulator import ClientOrderEmulator


def test_compute_partial_tp1_plan_fail_closed_and_round_down_invariants() -> None:
    # Disabled -> untriggered
    disabled = compute_partial_tp1_plan(
        direction="buy",
        entry_price=2650.0,
        current_price=2680.0,
        current_sl=2630.0,
        atr=10.0,
        total_volume=0.50,
        partial_tp_enabled=False,
    )
    assert disabled["triggered"] is False
    assert disabled["should_partial_close"] is False

    # Invalid direction / NaN / zero inputs fail closed
    assert (
        compute_partial_tp1_plan(
            direction="invalid", entry_price=100.0, current_price=110.0, current_sl=95.0, atr=5.0, total_volume=0.5
        )["triggered"]
        is False
    )
    assert (
        compute_partial_tp1_plan(
            direction="buy", entry_price=100.0, current_price=float("nan"), current_sl=95.0, atr=5.0, total_volume=0.5
        )["triggered"]
        is False
    )

    # Not yet at 1.0 ATR profit
    sub_tp1 = compute_partial_tp1_plan(
        direction="buy", entry_price=2650.0, current_price=2658.0, current_sl=2630.0, atr=10.0, total_volume=0.50
    )
    assert sub_tp1["triggered"] is False

    # BUY triggered at >= 1.0 ATR -> 0.50 * 0.60 = 0.30 lots closed, 0.20 runner, BE +0.05 ATR
    buy_plan = compute_partial_tp1_plan(
        direction="buy",
        entry_price=2650.0,
        current_price=2662.0,
        current_sl=2635.0,
        atr=10.0,
        total_volume=0.50,
        volume_min=0.01,
        volume_step=0.01,
    )
    assert buy_plan["triggered"] is True
    assert buy_plan["should_partial_close"] is True
    assert buy_plan["partial_lots"] == pytest.approx(0.30)
    assert buy_plan["runner_lots"] == pytest.approx(0.20)
    assert buy_plan["be_sl"] == pytest.approx(2650.5)
    assert buy_plan["runner_tp2_price"] == pytest.approx(2672.5)

    # Non-multiple total lot rounds DOWN strictly (0.17 * 0.60 = 0.102 -> 0.10 partial, 0.07 runner)
    step_down = compute_partial_tp1_plan(
        direction="sell",
        entry_price=1.1000,
        current_price=1.0890,
        current_sl=1.1150,
        atr=0.0100,
        total_volume=0.17,
        volume_min=0.01,
        volume_step=0.01,
    )
    assert step_down["triggered"] is True
    assert step_down["should_partial_close"] is True
    assert step_down["partial_lots"] == pytest.approx(0.10)
    assert step_down["runner_lots"] == pytest.approx(0.07)
    assert step_down["be_sl"] == pytest.approx(1.0995)
    assert step_down["runner_tp2_price"] == pytest.approx(1.0775)

    # Minimum lot 0.01 cannot split cleanly -> skips partial close fail-closed, retains full BE move!
    tiny_plan = compute_partial_tp1_plan(
        direction="buy",
        entry_price=2650.0,
        current_price=2665.0,
        current_sl=2630.0,
        atr=10.0,
        total_volume=0.01,
        volume_min=0.01,
        volume_step=0.01,
    )
    assert tiny_plan["triggered"] is True
    assert tiny_plan["should_partial_close"] is False
    assert tiny_plan["partial_lots"] == 0.0
    assert tiny_plan["runner_lots"] == pytest.approx(0.01)
    assert tiny_plan["skip_reason"] == "insufficient_volume_for_split"
    assert tiny_plan["be_sl"] == pytest.approx(2650.5)

    # Tight stops_level rejects BE SL if too close to current_price; BUY & SELL current_sl already tighter skips BE
    already_tight_sell = compute_partial_tp1_plan(
        direction="sell",
        entry_price=1.1000,
        current_price=1.0880,
        current_sl=1.0950,
        atr=0.0100,
        total_volume=0.20,
        stops_level_distance=0.05,
    )
    assert already_tight_sell["be_sl"] is None

    already_tight_buy = compute_partial_tp1_plan(
        direction="buy",
        entry_price=1.1000,
        current_price=1.1120,
        current_sl=1.1050,
        atr=0.0100,
        total_volume=0.20,
    )
    assert already_tight_buy["be_sl"] is None


@pytest.mark.asyncio
async def test_order_emulator_executes_partial_tp1_then_be_idempotently() -> None:
    closed_calls: list[dict[str, Any]] = []
    sl_calls: list[tuple[int, float]] = []

    class _FakeExec:
        async def close_position_by_ticket(self, ticket: int, **kwargs: Any) -> dict[str, Any]:
            closed_calls.append({"ticket": ticket, **kwargs})
            return {"success": True}

        async def modify_position_sl_tp(self, ticket: int, sl: float, tp: Any = None, **_kw: Any) -> dict[str, Any]:
            sl_calls.append((ticket, sl))
            return {"success": True}

    em = ClientOrderEmulator(
        execution_service=_FakeExec(),
        settings={
            "trading": {
                "trailing_stop": {
                    "enabled": True,
                    "breakeven_atr_multiple": 1.8,
                    "partial_tp_enabled": True,
                    "partial_tp1_fraction": 0.60,
                    "partial_tp1_atr_multiple": 1.00,
                    "partial_tp1_be_buffer_atr": 0.05,
                    "runner_tp2_atr_multiple": 2.25,
                }
            }
        },
    )
    await em.register_position(
        ticket=9001,
        symbol="XAUUSD",
        direction="buy",
        entry_price=2650.0,
        current_sl=2635.0,
        atr=10.0,
        current_tp=2675.0,
        metadata={"volume": 0.50, "volume_min": 0.01, "volume_step": 0.01},
    )
    res1 = await em.on_tick(TickPriceEvent(symbol="XAUUSD", bid=2661.0, ask=2661.3, last=2661.0))
    assert len(res1) == 1
    assert len(closed_calls) == 1
    assert math.isclose(closed_calls[0]["lots"], 0.30, rel_tol=1e-6)
    assert sl_calls == [(9001, 2650.5)]
    pos = em.get_tracked_position(9001)
    assert pos is not None
    assert pos.partial_tp1_executed is True
    assert pos.total_volume == pytest.approx(0.20)

    # Next tick MUST NOT re-close partial lots
    await em.on_tick(TickPriceEvent(symbol="XAUUSD", bid=2663.0, ask=2663.3, last=2663.0))
    assert len(closed_calls) == 1

    # Also exercise SELL + fallback when partial close raises & tiny 0.01 lot
    class _FailingCloseExec(_FakeExec):
        async def close_position_by_ticket(self, ticket: int, **kwargs: Any) -> dict[str, Any]:
            raise RuntimeError("close timeout")

    em_fail = ClientOrderEmulator(
        execution_service=_FailingCloseExec(),
        settings={"trading": {"trailing_stop": {"enabled": True, "partial_tp_enabled": True}}},
    )
    await em_fail.register_position(
        ticket=9002,
        symbol="EURUSD",
        direction="sell",
        entry_price=1.1000,
        current_sl=1.1150,
        atr=0.0100,
        metadata={"volume": 0.20, "volume_min": 0.01, "volume_step": 0.01},
    )
    await em_fail.on_tick(TickPriceEvent(symbol="EURUSD", bid=1.0890, ask=1.0892, last=1.0890))
    pos_fail = em_fail.get_tracked_position(9002)
    assert pos_fail is not None and pos_fail.partial_tp1_executed is False

    # Tiny 0.01 lot -> BE fallback cleanly without calling close_position_by_ticket
    await em.register_position(
        ticket=9003,
        symbol="EURUSD",
        direction="sell",
        entry_price=1.1000,
        current_sl=1.1150,
        atr=0.0100,
        metadata={"volume": 0.01, "volume_min": 0.01, "volume_step": 0.01},
    )
    # First tick below 1.0 ATR -> untriggered (547->563)
    await em.on_tick(TickPriceEvent(symbol="EURUSD", bid=1.0950, ask=1.0952, last=1.0950))
    await em.on_tick(TickPriceEvent(symbol="EURUSD", bid=1.0890, ask=1.0892, last=1.0890))
    assert len(closed_calls) == 1
    assert sl_calls[-1] == (9003, 1.0995)

    # Edge: close returns {"success": False}, current_sl already tighter -> be_sl None (550->563, 575->581)
    class _FailStatusExec(_FakeExec):
        async def close_position_by_ticket(self, ticket: int, **kwargs: Any) -> dict[str, Any]:
            return {"success": False}

    em_false = ClientOrderEmulator(
        execution_service=_FailStatusExec(),
        settings={"trading": {"trailing_stop": {"enabled": True, "partial_tp_enabled": True}}},
    )
    await em_false.register_position(
        ticket=9004,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1000,
        current_sl=1.1050,
        atr=0.0100,
        metadata={"volume": 0.40, "volume_min": 0.01, "volume_step": 0.01},
    )
    await em_false.on_tick(TickPriceEvent(symbol="EURUSD", bid=1.1120, ask=1.1122, last=1.1120))
    pos_false = em_false.get_tracked_position(9004)
    assert pos_false is not None and pos_false.partial_tp1_executed is False

    # Edge: execution_service without close_position_by_ticket + pre-tightened SL skips BE (565->581)
    em_no_close = ClientOrderEmulator(
        execution_service=SimpleNamespace(),
        on_sl_adjustment=AsyncMock(return_value={"success": True}),
        settings={
            "trading": {
                "trailing_stop": {
                    "enabled": True,
                    "partial_tp_enabled": True,
                    "breakeven_atr_multiple": 1.0,
                    "trail_atr_multiple": 0.4,
                }
            }
        },
    )
    await em_no_close.register_position(
        ticket=9005,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1000,
        current_sl=1.0800,
        atr=0.0100,
        metadata={"volume": 0.40, "volume_min": 0.01, "volume_step": 0.01},
    )
    res_nc = await em_no_close.on_tick(TickPriceEvent(symbol="EURUSD", bid=1.1250, ask=1.1252, last=1.1250))
    assert len(res_nc) == 1
    assert "trailing_stop" in res_nc[0]["reason"]

    # Sync positions preserves volume & partial_tp1_executed flag across DB sync cycles
    pos_synced = em.get_tracked_position(9001)
    assert pos_synced is not None and pos_synced.partial_tp1_executed is True
    await em.sync_positions(
        [
            SimpleNamespace(
                mt5_ticket=9001,
                symbol="XAUUSD",
                direction="buy",
                entry_price=2650.0,
                sl=2650.5,
                tp=2675.0,
                volume=0.20,
            )
        ],
        atr_lookup={"XAUUSD": 10.0},
    )
    pos_after_sync = em.get_tracked_position(9001)
    assert pos_after_sync is not None
    assert pos_after_sync.partial_tp1_executed is True
    assert pos_after_sync.total_volume == pytest.approx(0.20)


@pytest.mark.asyncio
async def test_trailing_stop_manager_executes_config_partial_tp1(monkeypatch: pytest.MonkeyPatch) -> None:
    closed_calls: list[dict[str, Any]] = []
    sl_calls: list[dict[str, Any]] = []

    exec_svc = SimpleNamespace(
        dry_run=False,
        close_position_by_ticket=AsyncMock(
            side_effect=lambda *a, **kw: closed_calls.append({"args": a, **kw}) or {"success": True}
        ),
        modify_position_sl_tp=AsyncMock(
            side_effect=lambda *a, **kw: sl_calls.append({"args": a, **kw}) or {"success": True}
        ),
    )
    tsm = tsm_mod.TrailingStopManager(
        settings={
            "paper_trading": {"enabled": False},
            "trading": {
                "trailing_stop": {
                    "enabled": True,
                    "partial_tp_enabled": True,
                    "partial_tp1_fraction": 0.60,
                    "partial_tp1_atr_multiple": 1.00,
                    "partial_tp1_be_buffer_atr": 0.05,
                    "runner_tp2_atr_multiple": 2.25,
                }
            },
        },
        execution_service=exec_svc,
    )
    fake_store = SimpleNamespace(
        list_upcoming_calendar_events=AsyncMock(return_value=[]),
        get_latest_atr_indicator=AsyncMock(return_value=10.0),
        get_latest_indicator=AsyncMock(return_value={"value_json": json.dumps({"atr": 10.0})}),
        get_latest_trade_plan_with_legs=AsyncMock(return_value=None),
        update_position_sl_tp=AsyncMock(return_value=None),
        update_position_sl=AsyncMock(return_value=None),
        list_kill_switch_values=AsyncMock(return_value=[]),
    )
    fake_sess = SimpleNamespace(commit=AsyncMock(return_value=None))
    monkeypatch.setattr(tsm_mod, "_trade_store", lambda: fake_store)
    monkeypatch.setattr(tsm_mod, "_get_pip_size", lambda _s: 0.01)

    pos = SimpleNamespace(
        symbol="XAUUSD",
        direction="buy",
        entry_price=2650.0,
        sl=2635.0,
        tp=2680.0,
        mt5_ticket=8801,
        analysis_id=50,
        volume=0.50,
        is_paper=False,
    )
    await tse_mod.check_position(tsm, fake_sess, pos, current_price_override=2662.0)
    assert len(closed_calls) == 1
    assert closed_calls[0]["lots"] == pytest.approx(0.30)
    assert 8801 in tsm._partial_tp1_done_tickets
    assert len(sl_calls) == 1
    assert sl_calls[0]["sl"] == pytest.approx(2650.5)

    # Error path in close_position_by_ticket on another SELL position recovers safely to BE SL move
    exec_svc.close_position_by_ticket = AsyncMock(side_effect=RuntimeError("mt5 close error"))
    pos_sell = SimpleNamespace(
        symbol="EURUSD",
        direction="sell",
        entry_price=1.1000,
        sl=1.1150,
        tp=1.0700,
        mt5_ticket=8802,
        analysis_id=51,
        volume=0.20,
        is_paper=False,
    )
    fake_store.get_latest_atr_indicator = AsyncMock(return_value=0.01)
    fake_store.get_latest_indicator = AsyncMock(return_value={"value_json": json.dumps({"atr": 0.01})})
    await tse_mod.check_position(tsm, fake_sess, pos_sell, current_price_override=1.0890)
    assert 8802 not in tsm._partial_tp1_done_tickets
    assert len(sl_calls) == 2
    assert sl_calls[1]["sl"] == pytest.approx(1.0995)

    # Profit >> 2*BE_mult so trailing_stop computes tighter new_sl > be_cand -> keeps trailing_stop (422->428)
    pos_runner = SimpleNamespace(
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1000,
        sl=1.0850,
        tp=1.2000,
        mt5_ticket=8803,
        analysis_id=52,
        volume=0.50,
        is_paper=False,
    )
    await tse_mod.check_position(tsm, fake_sess, pos_runner, current_price_override=1.1400)
    assert len(sl_calls) == 3
    assert sl_calls[2]["sl"] > 1.1005

    # Tiny 0.01 volume skips partial close cleanly while still moving SL to BE (407->420)
    pos_tiny = SimpleNamespace(
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1000,
        sl=1.0850,
        tp=1.1300,
        mt5_ticket=8804,
        analysis_id=53,
        volume=0.01,
        is_paper=False,
    )
    await tse_mod.check_position(tsm, fake_sess, pos_tiny, current_price_override=1.1120)
    assert len(sl_calls) == 4
    assert sl_calls[3]["sl"] == pytest.approx(1.1005)

    # close_position_by_ticket returning success=False leaves ticket out of done_tickets (416->420)
    exec_svc.close_position_by_ticket = AsyncMock(return_value={"success": False})
    pos_fail_status = SimpleNamespace(
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1000,
        sl=1.0850,
        tp=1.1300,
        mt5_ticket=8805,
        analysis_id=54,
        volume=0.30,
        is_paper=False,
    )
    await tse_mod.check_position(tsm, fake_sess, pos_fail_status, current_price_override=1.1120)
    assert 8805 not in tsm._partial_tp1_done_tickets
    assert len(sl_calls) == 5
