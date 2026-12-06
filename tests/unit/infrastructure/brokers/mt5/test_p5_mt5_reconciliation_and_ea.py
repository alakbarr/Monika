"""Tests for P5-D MT5 10030 filling negotiation, broker-time snapshot reconciliation, EffectGate, and EA bridge."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.execution.service.self_healing_executor import MT5SelfHealingExecutor
from monika.infrastructure.brokers.mt5._order_reconciliation import (
    PreSubmitSnapshot,
    capture_pre_submit_snapshot,
    negotiate_filling_mode_order_check,
    reconcile_async_timeout_submission,
    reconcile_post_submit_state,
)
from monika.infrastructure.brokers.mt5.order_ops import _place_order


class _FakeEffectGate:
    def __init__(self) -> None:
        self.reasons: list[str] = []

    def require_reconciliation(self, reason: str) -> None:
        self.reasons.append(reason)


def test_capture_pre_submit_snapshot_handles_exceptions_and_deals() -> None:
    mt5_ok = SimpleNamespace(
        positions_get=lambda symbol=None: [SimpleNamespace(ticket=11), SimpleNamespace(ticket=True)],
        orders_get=lambda symbol=None: [SimpleNamespace(ticket=22)],
        history_deals_get=lambda _f, _t: [
            SimpleNamespace(ticket=31, symbol="EURUSD"),
            SimpleNamespace(ticket=32, symbol="USDJPY"),
        ],
    )
    snap = capture_pre_submit_snapshot(mt5_ok, "EURUSD", SimpleNamespace(time=1700000500))
    assert snap.pre_pos_tickets == frozenset({11})
    assert snap.pre_order_tickets == frozenset({22})
    assert snap.pre_deal_tickets == frozenset({31})
    assert snap.pre_submit_broker_time == 1700000500.0

    # Non-callable, None-returning, invalid-ticket, and non-finite tick.time paths
    mt5_none = SimpleNamespace(
        positions_get=lambda symbol=None: None,
        orders_get=lambda symbol=None: [SimpleNamespace(ticket=0)],
        history_deals_get=lambda _f, _t: [SimpleNamespace(ticket=0, symbol="EURUSD")],
    )
    snap_none = capture_pre_submit_snapshot(mt5_none, "EURUSD", SimpleNamespace(time=float("nan")))
    assert snap_none.pre_pos_tickets == frozenset()
    assert snap_none.pre_submit_broker_time == 0.0
    snap_bare = capture_pre_submit_snapshot(SimpleNamespace(), "EURUSD", SimpleNamespace(time=1700000500))
    assert snap_bare.pre_deal_tickets == frozenset()

    # Raising stubs never crash snapshot capture
    mt5_err = SimpleNamespace(
        positions_get=MagicMock(side_effect=RuntimeError("pos err")),
        orders_get=MagicMock(side_effect=RuntimeError("ord err")),
        history_deals_get=MagicMock(side_effect=RuntimeError("deal err")),
    )
    snap_err = capture_pre_submit_snapshot(mt5_err, "EURUSD", SimpleNamespace(time=None))
    assert snap_err.pre_pos_tickets == frozenset()
    assert snap_err.pre_submit_broker_time == 0.0


def test_negotiate_filling_mode_10030_readonly_and_single_order_send() -> None:
    # 1. 10030 recovers via read-only order_check on candidate IOC without calling order_send twice
    check_calls: list[int] = []

    def _order_check(req: dict):
        fill = req["type_filling"]
        check_calls.append(fill)
        return SimpleNamespace(retcode=0 if fill == 1 else 10030, comment="fill")

    req = {"symbol": "EURUSD", "type_filling": 0}
    mt5_obj = SimpleNamespace(
        ORDER_FILLING_FOK=0,
        ORDER_FILLING_IOC=1,
        ORDER_FILLING_RETURN=2,
        TRADE_RETCODE_INVALID_FILL=10030,
        order_check=_order_check,
    )
    err = negotiate_filling_mode_order_check(mt5_obj, "EURUSD", req, lambda rc, c: f"{rc}:{c}")
    assert err is None
    assert req["type_filling"] == 1
    assert check_calls == [0, 1]

    # 2. All probes fail or raise -> fail closed returning error dict
    def _always_10030(req: dict):
        if req["type_filling"] == 1:
            return None
        if req["type_filling"] == 2:
            raise RuntimeError("probe crash")
        return SimpleNamespace(retcode=10030, comment="invalid fill")

    mt5_fail = SimpleNamespace(
        ORDER_FILLING_FOK=0,
        ORDER_FILLING_IOC=1,
        ORDER_FILLING_RETURN=2,
        TRADE_RETCODE_INVALID_FILL=10030,
        order_check=_always_10030,
    )
    req2 = {"symbol": "EURUSD", "type_filling": 0}
    err2 = negotiate_filling_mode_order_check(mt5_fail, "EURUSD", req2, lambda rc, c: f"{rc}:{c}")
    assert err2 is not None and err2["retcode"] == 10030

    # Non-negotiable retcode 10019 + probe returning explicit invalid retcode 10030 + invalid type_filling
    mt5_fail2 = SimpleNamespace(
        ORDER_FILLING_FOK=0,
        ORDER_FILLING_IOC=1,
        ORDER_FILLING_RETURN=2,
        TRADE_RETCODE_INVALID_FILL=10030,
        order_check=lambda req: SimpleNamespace(retcode=10030, comment="nope"),
    )
    assert (
        negotiate_filling_mode_order_check(mt5_fail2, "EURUSD", {"type_filling": 0}, lambda rc, c: f"{rc}") is not None
    )
    assert (
        negotiate_filling_mode_order_check(
            SimpleNamespace(order_check=lambda _r: SimpleNamespace(retcode=10019, comment="no money")),
            "EURUSD",
            {"type_filling": 0},
            lambda rc, c: f"{rc}:{c}",
        )["retcode"]
        == 10019
    )

    # 3. End-to-end _place_order with 10030 negotiation submits order_send strictly ONCE
    sym_info = SimpleNamespace(
        volume_min=0.01,
        volume_max=100.0,
        volume_step=0.01,
        digits=5,
        trade_tick_size=0.00001,
        trade_mode=4,
        filling_mode=1,
    )
    tick = SimpleNamespace(bid=1.0850, ask=1.0852, time=1700000000)
    with (
        patch("MetaTrader5.symbol_info", return_value=sym_info),
        patch("MetaTrader5.symbol_info_tick", return_value=tick),
        patch("MetaTrader5.order_check", side_effect=_order_check),
        patch(
            "MetaTrader5.order_send",
            return_value=SimpleNamespace(retcode=10009, order=444, deal=445, price=1.0852, volume=0.1),
        ) as m_send,
    ):
        res = _place_order(
            symbol="EURUSD",
            direction="buy",
            volume=0.10,
            price=1.0852,
            sl=1.0800,
            tp=1.0900,
            comment="m:12345678",
            order_type="buy_limit",
            expiration_utc=datetime(2026, 6, 2, tzinfo=UTC),
        )
    assert res["success"] is True and res["ticket"] == 444
    assert m_send.call_count == 1 and m_send.call_args[0][0]["type_filling"] == 1


@pytest.mark.parametrize("broker_epoch", [1700000000 - 18000, 1700000000, 1700000000 + 10800])
def test_reconcile_post_submit_utc_offsets_partial_fills_and_ambiguity(broker_epoch: float) -> None:
    snap = PreSubmitSnapshot(
        pre_pos_tickets=frozenset({100}),
        pre_order_tickets=frozenset({200}),
        pre_deal_tickets=frozenset({300}),
        pre_submit_broker_time=broker_epoch,
    )

    # 1. Partial-fill deal deduplication under single (position_id, order_id) in UTC-5/UTC+0/UTC+3 broker clock
    mt5_partial = SimpleNamespace(
        positions_get=lambda symbol=None: [
            SimpleNamespace(
                ticket=100, magic=20250101, type=0, volume=0.10, time=broker_epoch - 500, price_open=1.08, comment="old"
            ),
        ],
        orders_get=lambda symbol=None: [
            SimpleNamespace(
                ticket=201,
                magic=999999,
                type=2,
                volume=0.10,
                time=broker_epoch + 1,
                price_open=1.08,
                comment="other_magic",
            ),
            SimpleNamespace(
                ticket=202,
                magic=20250101,
                type=3,
                volume=0.10,
                time=broker_epoch + 1,
                price_open=1.08,
                comment="wrong_dir",
            ),
            SimpleNamespace(
                ticket=203,
                magic=20250101,
                type=2,
                volume=0.10,
                time=broker_epoch + 999,
                price_open=1.08,
                comment="stale_ts",
            ),
        ],
        history_deals_get=lambda _f, _t: [
            SimpleNamespace(
                ticket=301,
                position_id=5001,
                order=6001,
                symbol="EURUSD",
                magic=20250101,
                type=0,
                volume=0.04,
                price=1.0850,
                time=broker_epoch + 1,
                comment="",
            ),
            SimpleNamespace(
                ticket=302,
                position_id=5001,
                order=6001,
                symbol="EURUSD",
                magic=20250101,
                type=0,
                volume=0.06,
                price=1.0852,
                time_msc=(broker_epoch + 2) * 1000.0,
                comment="",
            ),
        ],
    )
    res_partial = reconcile_post_submit_state(mt5_partial, "EURUSD", "buy", 0.10, None, snap)
    assert res_partial["success"] is True
    assert res_partial["ticket"] == 5001
    assert res_partial["price"] == pytest.approx(1.08512)

    # 2. Multiple distinct logical new fills MUST fail closed as AMBIGUOUS_MULTIPLE_NEW_FILLS,
    #    plus edge cases: ticket=0, position_id=0, wrong volume, no time attribute, zero price
    mt5_edge = SimpleNamespace(
        positions_get=lambda symbol=None: [
            SimpleNamespace(ticket=0, magic=20250101, type=0, volume=0.10, time=broker_epoch + 1, comment=""),
            SimpleNamespace(
                ticket=105,
                identifier=105,
                magic=20250101,
                type=0,
                volume=0.99,
                time=broker_epoch + 1,
                price_open=1.085,
                comment="",
            ),
            SimpleNamespace(ticket=106, identifier=106, magic=20250101, type=0, volume=0.10, comment="no_time"),
        ],
        orders_get=lambda symbol=None: [
            SimpleNamespace(
                ticket=205,
                magic=20250101,
                type=2,
                volume=0.99,
                time=broker_epoch + 1,
                price_open=0.0,
                price_current=0.0,
                comment="",
            ),
        ],
        history_deals_get=lambda _f, _t: [
            SimpleNamespace(
                ticket=305,
                position_id=0,
                order=0,
                symbol="EURUSD",
                magic=20250101,
                type=0,
                volume=0.02,
                price=1.085,
                time=broker_epoch + 1,
                comment="m:none",
            ),
            SimpleNamespace(
                ticket=306,
                position_id=5009,
                order=6009,
                symbol="EURUSD",
                magic=20250101,
                type=0,
                volume=0.03,
                price=1.085,
                time=broker_epoch + 1,
                comment="",
            ),
        ],
    )
    assert (
        reconcile_post_submit_state(mt5_edge, "EURUSD", "buy", 0.10, "m:nomatch", snap)["status"]
        == "AMBIGUOUS_RECONCILE_REQUIRED"
    )

    # Order snapshot recovery when zero price falls back safely
    mt5_order_snap = SimpleNamespace(
        positions_get=lambda symbol=None: [],
        orders_get=lambda symbol=None: [
            SimpleNamespace(
                ticket=211, magic=20250101, type=2, volume=0.10, time=broker_epoch + 1, price_open=1.081, comment=""
            ),
        ],
        history_deals_get=lambda _f, _t: [],
    )
    res_ord_snap = reconcile_post_submit_state(mt5_order_snap, "EURUSD", "buy", 0.10, None, snap)
    assert res_ord_snap["success"] is True and res_ord_snap["ticket"] == 211

    # Fallback candidate price when no price attributes exist + deal volume mismatch
    mt5_zero_px = SimpleNamespace(
        positions_get=lambda symbol=None: [
            SimpleNamespace(
                ticket=119, identifier=119, magic=20250101, type=0, volume=0.10, time=broker_epoch + 1, comment=""
            ),
        ],
        orders_get=lambda symbol=None: [],
        history_deals_get=lambda _f, _t: [],
    )
    assert reconcile_post_submit_state(mt5_zero_px, "EURUSD", "buy", 0.10, None, snap)["price"] is None

    mt5_multi = SimpleNamespace(
        positions_get=lambda symbol=None: [
            SimpleNamespace(
                ticket=101,
                identifier=101,
                magic=20250101,
                type=0,
                volume=0.10,
                time=broker_epoch + 1,
                price_open=1.0850,
                comment="",
            ),
            SimpleNamespace(
                ticket=102,
                identifier=102,
                magic=20250101,
                type=0,
                volume=0.10,
                time=broker_epoch + 2,
                price_open=1.0851,
                comment="",
            ),
        ],
        orders_get=lambda symbol=None: [],
        history_deals_get=lambda _f, _t: [],
    )
    res_multi = reconcile_post_submit_state(mt5_multi, "EURUSD", "buy", 0.10, None, snap)
    assert res_multi["success"] is False and res_multi["status"] == "AMBIGUOUS_MULTIPLE_NEW_FILLS"

    # 3. Nonce in single deal group vs multiple nonce deal groups vs active order
    # Single pass non-matching position followed by matching order with zero nonce_deal fallback (covers 258->257, 260->257)
    mt5_nonce_order = SimpleNamespace(
        positions_get=lambda symbol=None: [SimpleNamespace(ticket=10, comment="other")],
        orders_get=lambda symbol=None: [SimpleNamespace(ticket=20, price_open=1.08, comment="m:match123")],
        history_deals_get=lambda _f, _t: [],
    )
    assert reconcile_post_submit_state(mt5_nonce_order, "EURUSD", "buy", 0.10, "m:match123", snap)["ticket"] == 20

    # Nonce inside deal with zero lkey falls through cleanly
    mt5_nonce_zeroid = SimpleNamespace(
        positions_get=lambda symbol=None: [],
        orders_get=lambda symbol=None: [],
        history_deals_get=lambda _f, _t: [
            SimpleNamespace(ticket=0, position_id=0, order=0, symbol="EURUSD", comment="m:z")
        ],
    )
    assert (
        reconcile_post_submit_state(mt5_nonce_zeroid, "EURUSD", "buy", 0.10, "m:z", snap)["status"]
        == "AMBIGUOUS_RECONCILE_REQUIRED"
    )

    mt5_nonce_deal = SimpleNamespace(
        positions_get=lambda symbol=None: [],
        orders_get=lambda symbol=None: [],
        history_deals_get=lambda _f, _t: [
            SimpleNamespace(
                ticket=401, position_id=7001, order=8001, symbol="EURUSD", volume=0.10, price=1.09, comment="m:deadbeef"
            )
        ],
    )
    assert reconcile_post_submit_state(mt5_nonce_deal, "EURUSD", "buy", 0.10, "m:deadbeef", snap)["ticket"] == 7001

    mt5_nonce_multi = SimpleNamespace(
        positions_get=lambda symbol=None: [],
        orders_get=lambda symbol=None: [],
        history_deals_get=lambda _f, _t: [
            SimpleNamespace(
                ticket=401, position_id=7001, order=8001, symbol="EURUSD", volume=0.10, price=1.09, comment="m:deadbeef"
            ),
            SimpleNamespace(
                ticket=402, position_id=7002, order=8002, symbol="EURUSD", volume=0.10, price=1.09, comment="m:deadbeef"
            ),
        ],
    )
    assert (
        reconcile_post_submit_state(mt5_nonce_multi, "EURUSD", "buy", 0.10, "m:deadbeef", snap)["status"]
        == "AMBIGUOUS_MULTIPLE_NEW_FILLS"
    )


@pytest.mark.asyncio
async def test_async_timeout_multi_fill_and_self_healing_effect_gate() -> None:
    now_dt = datetime.now(UTC) - timedelta(seconds=1)
    pam = SimpleNamespace(mark_ambiguous=MagicMock(), commit_action=MagicMock())
    res_amb = await reconcile_async_timeout_submission(
        symbol="EURUSD",
        direction="buy",
        volume=0.10,
        expected_marker="",
        pending_act=SimpleNamespace(client_order_id="cid1"),
        pending_action_manager=pam,
        get_open_positions=AsyncMock(
            return_value=[
                {"ticket": 1, "direction": "buy", "volume": 0.10, "time": now_dt, "price_open": 1.1},
                {"ticket": 2, "direction": "buy", "volume": 0.10, "time": now_dt, "price_open": 1.1},
            ]
        ),
        get_orders=AsyncMock(return_value=[]),
    )
    assert res_amb["success"] is False and res_amb["status"] == "AMBIGUOUS_MULTIPLE_NEW_FILLS"
    assert pam.mark_ambiguous.called

    # Nonce recovery & multi-fill without pending_act (covers 397->401, 457->462)
    res_nonce_nopam = await reconcile_async_timeout_submission(
        symbol="EURUSD",
        direction="buy",
        volume=0.10,
        expected_marker="m:abc",
        pending_act=None,
        pending_action_manager=None,
        get_open_positions=AsyncMock(return_value=[{"ticket": 99, "comment": "m:abc", "price_open": 1.1}]),
        get_orders=AsyncMock(return_value=[]),
    )
    assert res_nonce_nopam["ticket"] == 99

    res_multi_nopam = await reconcile_async_timeout_submission(
        symbol="EURUSD",
        direction="buy",
        volume=0.10,
        expected_marker="",
        pending_act=None,
        pending_action_manager=None,
        get_open_positions=AsyncMock(
            return_value=[
                {"ticket": 1, "direction": "buy", "volume": 0.10, "time": now_dt, "price_open": 1.1},
                {"ticket": 2, "direction": "buy", "volume": 0.10, "time": now_dt, "price_open": 1.1},
            ]
        ),
        get_orders=AsyncMock(return_value=[]),
    )
    assert res_multi_nopam["status"] == "AMBIGUOUS_MULTIPLE_NEW_FILLS"

    # SelfHealingExecutor arms EffectGate on AMBIGUOUS_* status even if retcode == 0
    gate = _FakeEffectGate()
    healer = MT5SelfHealingExecutor(
        broker_adapter=SimpleNamespace(get_positions=AsyncMock(return_value=[]), get_orders=AsyncMock(return_value=[])),
        effect_gate=gate,
    )
    out = await healer.heal_and_reexecute(
        order=SimpleNamespace(symbol="EURUSD", client_order_id="c1"),
        sl=1.08,
        tp=1.09,
        mt5_result={"success": False, "retcode": 0, "status": "AMBIGUOUS_MULTIPLE_NEW_FILLS", "error": "dup fills"},
        comment="c1",
    )
    assert out["reconciliation_required"] is True
    assert len(gate.reasons) == 1


def test_mql5_ea_multi_chart_nonblocking_cmd_and_gmt_sl_contract() -> None:
    ea_path = Path("src/monika/infrastructure/brokers/ea_bridge/AIAgent_EA.mq5")
    src = ea_path.read_text(encoding="utf-8")

    # 1. Multi-chart iteration & indicator export
    assert "ChartFirst()" in src and "ChartNext(" in src
    assert "ChartIndicatorsTotal(" in src and "ChartIndicatorName(" in src
    for obj_tok in ("OBJ_CHANNEL", "OBJ_VLINE", "OBJ_TEXT", "OBJ_LABEL"):
        assert obj_tok in src

    # 2. Non-blocking screenshot command runs in OnTimer strictly AFTER EnforceSLOnAIPositions
    on_timer_match = re.search(r"void OnTimer\(\)\s*\{(?P<body>[\s\S]*?)^\}", src, re.MULTILINE)
    assert on_timer_match is not None
    on_timer_body = on_timer_match.group("body")
    assert "ProcessEACommandsNonBlocking();" in on_timer_body
    assert on_timer_body.index("EnforceSLOnAIPositions();") < on_timer_body.index("ProcessEACommandsNonBlocking();")
    assert "CAPTURE_SCREENSHOT" in src and "ChartScreenShot(" in src

    # 3. EnforceSLOnAIPositions uses TimeGMT(), NOT TimeCurrent(), plus 1x sl_guard sidecar TRADE_ACTION_SLTP
    sl_match = re.search(
        r"void EnforceSLOnAIPositions\(\)\s*\{(?P<body>[\s\S]*?)^// Backward-compatible", src, re.MULTILINE
    )
    assert sl_match is not None
    sl_body = sl_match.group("body")
    assert "TimeGMT()" in sl_body
    assert "TimeCurrent()" not in sl_body
    assert "TryReapplySLFromSidecar(" in sl_body
    assert "TRADE_ACTION_SLTP" in src and "sl_guard_" in src
