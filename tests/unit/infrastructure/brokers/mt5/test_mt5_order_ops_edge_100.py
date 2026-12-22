"""Branch-coverage tests for MT5 order_ops equity-short margin and history fallback paths."""

from __future__ import annotations

from datetime import datetime, timezone
import sys
from types import SimpleNamespace

from monika.infrastructure.brokers.mt5 import order_ops


def test_mt5_order_ops_equity_short_margin_and_history_edges(monkeypatch) -> None:
    fake_info = SimpleNamespace(
        visible=True,
        trade_mode=4,
        filling_mode=1,
        volume_min=0.01,
        volume_max=100.0,
        volume_step=0.01,
        digits=2,
        point=0.01,
        stops_level=0,
        trade_stops_level=0,
        spread=10,
        ask=150.0,
        bid=149.9,
        trade_tick_size=0.01,
    )
    fake_mt5 = SimpleNamespace(
        SYMBOL_TRADE_MODE_SHORTONLY=2,
        SYMBOL_TRADE_MODE_FULL=4,
        ORDER_TYPE_BUY=0,
        ORDER_TYPE_SELL=1,
        ORDER_FILLING_FOK=0,
        ORDER_FILLING_IOC=1,
        ORDER_FILLING_RETURN=2,
        TRADE_ACTION_DEAL=1,
        TRADE_ACTION_PENDING=5,
        ORDER_TIME_GTC=0,
        TRADE_RETCODE_DONE=10009,
        symbol_info=lambda _s: fake_info,
        symbol_info_tick=lambda _s: SimpleNamespace(bid=149.9, ask=150.0, last=149.95, time=1700000000),
        symbol_select=lambda _s, _v: True,
        order_check=lambda _r: SimpleNamespace(retcode=0),
        order_send=lambda _r: SimpleNamespace(retcode=10009, order=1, deal=2, price=149.9, comment="ok"),
        positions_get=lambda **_k: (),
        orders_get=lambda **_k: (),
        last_error=lambda: (0, "ok"),
        history_deals_get=lambda *a, **k: (),
        history_orders_get=lambda *a, **k: (),
    )
    monkeypatch.setitem(sys.modules, "MetaTrader5", fake_mt5)
    monkeypatch.setattr(order_ops, "_resolve_broker_symbol", lambda s: s)

    # 1. Equity CFD short when order_calc_margin is missing -> fail-closed
    res_no_fn = order_ops._place_order("#AAPL", "sell", 1.0, None, 160.0, 130.0, "t", "MARKET")
    assert res_no_fn["success"] is False and res_no_fn["error"] == "mt5_equity_short_margin_unavailable"

    # 2. Equity CFD short when order_calc_margin raises -> fail-closed
    fake_mt5.order_calc_margin = lambda *_a: (_ for _ in ()).throw(RuntimeError("calc err"))
    res_err = order_ops._place_order("#AAPL", "sell", 1.0, None, 160.0, 130.0, "t", "MARKET")
    assert res_err["success"] is False and res_err["error"] == "mt5_equity_short_margin_unavailable"

    # 3. Equity CFD short when order_calc_margin returns non-positive/invalid -> fail-closed
    fake_mt5.order_calc_margin = lambda *_a: float("nan")
    res_nan = order_ops._place_order("#AAPL", "sell", 1.0, None, 160.0, 130.0, "t", "MARKET")
    assert res_nan["success"] is False and res_nan["error"] == "mt5_equity_short_margin_unavailable"

    # 4. _get_deal_history: ticket fallback -> range + symbol group fallback -> filter + as_dicts
    deal_match = {
        "ticket": 11,
        "order": 22,
        "position_id": 777,
        "symbol": "EURUSD",
        "time": 1700000000,
        "profit": 10.0,
        "volume": 0.1,
        "price": 1.1,
    }
    deal_other_sym = {**deal_match, "ticket": 12, "symbol": "GBPUSD"}
    deal_other_tkt = {**deal_match, "ticket": 99, "order": 98, "position_id": 97}
    deal_calls = {"n": 0}

    def _deals_get(*args, **kwargs):
        deal_calls["n"] += 1
        if "position" in kwargs or "ticket" in kwargs or "group" in kwargs:
            return ()
        return (deal_other_sym, deal_other_tkt, deal_match)

    fake_mt5.history_deals_get = _deals_get
    dt = datetime(2026, 9, 1, tzinfo=timezone.utc)
    deals_out = order_ops._get_deal_history(ticket=777, symbol="EURUSD", date_from=dt, date_to=dt, as_dicts=True)
    assert len(deals_out) == 1 and deals_out[0]["ticket"] == 11

    deals_all = order_ops._get_deal_history(ticket=None, as_dicts=False)
    assert len(deals_all) == 3

    # 5. _get_order_history: position fallback -> range + symbol group fallback -> filter + as_dicts
    ord_match = {"ticket": 777, "position_id": 777, "symbol": "EURUSD", "time_setup": 1700000000, "volume_initial": 0.1}
    ord_other_sym = {**ord_match, "ticket": 778, "symbol": "GBPUSD"}
    ord_other_tkt = {**ord_match, "ticket": 888, "position_id": 889}

    def _orders_get(*args, **kwargs):
        if "ticket" in kwargs or "position" in kwargs or "group" in kwargs:
            return ()
        return (ord_other_sym, ord_other_tkt, ord_match)

    fake_mt5.history_orders_get = _orders_get
    ords_out = order_ops._get_order_history(ticket=777, symbol="EURUSD", date_from=dt, date_to=dt, as_dicts=True)
    assert len(ords_out) == 1 and ords_out[0]["ticket"] == 777

    ords_all = order_ops._get_order_history(ticket=None, as_dicts=False)
    assert len(ords_all) == 3

    # Non-numeric ticket falls back to 0 cleanly
    assert list(order_ops._get_deal_history(ticket="bad")) == []
    assert list(order_ops._get_order_history(ticket="bad")) == []
