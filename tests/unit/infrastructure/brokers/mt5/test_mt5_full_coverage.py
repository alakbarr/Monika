"""Comprehensive 100% statement & branch coverage tests for MT5 client, constants, broker_time, primitives, order_ops, connection."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import contextlib
from datetime import datetime, timezone
import sys
import threading
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pandas as pd
import pytest

from monika.core.exceptions import BrokerConnectionError
import monika.core.telemetry.metrics_exporter as metrics_mod
import monika.infrastructure.brokers.mt5 as mt5_pkg
import monika.infrastructure.brokers.mt5.broker_time as bt_mod
from monika.infrastructure.brokers.mt5.broker_time import BrokerTimeResolver
import monika.infrastructure.brokers.mt5.client as client_mod
from monika.infrastructure.brokers.mt5.client import MT5Client, get_mt5_client
import monika.infrastructure.brokers.mt5.constants as const_mod
from monika.infrastructure.brokers.mt5.constants import (
    PRIORITY_BACKGROUND,
    PRIORITY_CRITICAL,
    PRIORITY_STANDARD,
    MT5ProfileMismatchError,
    _BROKER_SYMBOL_CACHE,
    _build_timeframe_map,
    _resolve_broker_symbol,
)
import monika.infrastructure.brokers.mt5.order_ops as ops_mod
import monika.infrastructure.brokers.mt5.primitives as prim_mod


# ---------------------------------------------------------------------------
# 1. mt5/client.py & mt5/constants.py
# ---------------------------------------------------------------------------


def test_mt5_client_singleton_facade_and_constants(monkeypatch: pytest.MonkeyPatch) -> None:
    MT5Client.reset()
    try:
        c1 = get_mt5_client({"paper_trading": {"enabled": True}})
        c2 = MT5Client.get_instance()
        assert c1 is c2
        # _MT5ClientModule.__setattr__ updates submodule attributes & handles unknown attrs
        orig_pri = const_mod.PRIORITY_NORMAL
        client_mod.PRIORITY_NORMAL = 7
        assert const_mod.PRIORITY_NORMAL == 7
        client_mod.PRIORITY_NORMAL = orig_pri
        client_mod._custom_facade_probe = "ok"
        assert getattr(client_mod, "_custom_facade_probe") == "ok"
        delattr(client_mod, "_custom_facade_probe")
    finally:
        MT5Client.reset()

    # _resolve_broker_symbol wildcard exact match (visible=False), root match, and exception fallback
    _BROKER_SYMBOL_CACHE.clear()
    try:
        fake_mt5 = SimpleNamespace(
            symbol_info=MagicMock(return_value=None),
            symbol_select=MagicMock(return_value=True),
            symbols_get=MagicMock(
                side_effect=[
                    [SimpleNamespace(name="#AAPL", visible=False)],
                    [SimpleNamespace(name="AUDUSD", visible=True), SimpleNamespace(name="A.NYSE", visible=False)],
                    [SimpleNamespace(name="FOOBAR_X", visible=False)],
                    [],
                    [SimpleNamespace(name="EXACT_VIS", visible=True)],
                ]
            ),
        )
        monkeypatch.setitem(sys.modules, "MetaTrader5", fake_mt5)
        assert _resolve_broker_symbol("AAPL") == "#AAPL"
        fake_mt5.symbol_select.assert_called_with("#AAPL", True)
        assert _resolve_broker_symbol("A") == "A.NYSE"
        assert _resolve_broker_symbol("FOOBAR") == "FOOBAR_X"
        assert _resolve_broker_symbol("NO_MATCH") == "NO_MATCH"
        assert _resolve_broker_symbol("EXACT_VIS") == "EXACT_VIS"

        # Direct symbol_info matches (cached hit, #HASH prefix, US500 fallback, already visible)
        fake_mt5.symbol_info = MagicMock(
            side_effect=[
                SimpleNamespace(name="DIRECT", visible=True),
                SimpleNamespace(name="#HASH", visible=True),
                None,
                SimpleNamespace(name="#US500", visible=False),
            ]
        )
        assert _resolve_broker_symbol("DIRECT") == "DIRECT"
        assert _resolve_broker_symbol("#HASH") == "#HASH"
        assert _resolve_broker_symbol("US500") == "#US500"

        # Exception inside _resolve_broker_symbol returns clean_sym
        fake_mt5.symbol_info = MagicMock(side_effect=RuntimeError("mt5 down"))
        assert _resolve_broker_symbol("EURUSD") == "EURUSD"

        # _build_timeframe_map success & exception fallback
        tf_mt5 = SimpleNamespace(
            TIMEFRAME_M1=1,
            TIMEFRAME_M5=5,
            TIMEFRAME_M15=15,
            TIMEFRAME_M30=30,
            TIMEFRAME_H1=16385,
            TIMEFRAME_H4=16388,
            TIMEFRAME_D1=16408,
            TIMEFRAME_W1=32769,
            TIMEFRAME_MN1=49153,
        )
        monkeypatch.setitem(sys.modules, "MetaTrader5", tf_mt5)
        assert _build_timeframe_map()["H4"] == 16388
        monkeypatch.setitem(sys.modules, "MetaTrader5", SimpleNamespace())
        tf_fallback = _build_timeframe_map()
        assert tf_fallback["H1"] == 16385
        assert mt5_pkg.PRIORITY_STANDARD == PRIORITY_STANDARD
    finally:
        _BROKER_SYMBOL_CACHE.clear()


# ---------------------------------------------------------------------------
# 2. mt5/broker_time.py
# ---------------------------------------------------------------------------


def test_broker_time_resolver_full_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    BrokerTimeResolver.reset_cache()
    try:
        # 1. load_settings error in get_configured_offset_hours(None)
        import monika.core.config.settings as settings_mod

        monkeypatch.setattr(settings_mod, "load_settings", MagicMock(side_effect=RuntimeError("no yaml")))
        with pytest.raises(ValueError, match="without valid settings"):
            BrokerTimeResolver.get_configured_offset_hours(None)

        # 2. Live tick verification: stale residual ignored, matching tick verified, auto-adjust drift
        fake_now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc)
        now_ts = fake_now.timestamp()

        class _FixedDt(datetime):
            @classmethod
            def now(cls, tz: Any = None) -> datetime:
                return fake_now

        with monkeypatch.context() as mp_dt:
            mp_dt.setattr(bt_mod, "datetime", _FixedDt)

            fake_mt5 = SimpleNamespace(
                symbol_info_tick=MagicMock(
                    side_effect=[
                        # stale tick (residual=120s >= 60), then matching UTC+3 tick
                        SimpleNamespace(time=now_ts + 3 * 3600 + 120),
                        SimpleNamespace(time=now_ts + 3 * 3600 + 5),
                        None,
                        None,
                        None,
                        None,
                    ]
                )
            )
            mp_dt.setitem(sys.modules, "MetaTrader5", fake_mt5)
            off_match = BrokerTimeResolver.resolve_offset_seconds({"trading": {"mt5": {"broker_utc_offset_hours": 3}}})
            assert off_match == 10800

            # Fresh cache hit branches:
            assert (
                BrokerTimeResolver.resolve_offset_seconds({"trading": {"mt5": {"broker_utc_offset_hours": 3}}}) == 10800
            )
            assert BrokerTimeResolver.get_cached_offset_if_fresh(None) == 10800
            assert (
                BrokerTimeResolver.get_cached_offset_if_fresh({"trading": {"mt5": {"broker_utc_offset_hours": 2}}})
                is None
            )
            assert (
                BrokerTimeResolver.get_cached_offset_if_fresh({"trading": {"mt5": {"broker_utc_offset_hours": "bad"}}})
                is None
            )

            # Auto-adjust live tick drift (+2h when configured +3h) -> stays fresh with auto-adjusted 7200s offset
            fake_mt5.symbol_info_tick = MagicMock(
                side_effect=[SimpleNamespace(time=now_ts + 2 * 3600 + 5), None, None, None, None, None]
            )
            off_adj = BrokerTimeResolver.resolve_offset_seconds(
                {"trading": {"mt5": {"broker_utc_offset_hours": 3}}}, force_refresh=True
            )
            assert off_adj == 7200
            assert (
                BrokerTimeResolver.get_cached_offset_if_fresh({"trading": {"mt5": {"broker_utc_offset_hours": 3}}})
                == 7200
            )

            # Stale cache (> 900s) -> returns None
            mp_dt.setattr(bt_mod, "_LAST_VALIDATED_AT", datetime(2026, 6, 1, 11, 0, 0, tzinfo=timezone.utc))
            assert BrokerTimeResolver.get_cached_offset_if_fresh(None) is None

            # Worker thread branch (in_worker=True -> 128->138) & MT5Client._instance executor branch (139)
            BrokerTimeResolver.reset_cache()
            fake_mt5.symbol_info_tick = MagicMock(return_value=SimpleNamespace(time=now_ts + 3600))
            worker_res: list[int] = []
            t = threading.Thread(
                target=lambda: worker_res.append(
                    BrokerTimeResolver.resolve_offset_seconds({"mt5": {"broker_utc_offset_hours": 1}})
                ),
                name="MT5Worker-probe",
            )
            t.start()
            t.join(timeout=2.0)
            assert worker_res == [3600]

            with ThreadPoolExecutor(max_workers=1) as ex:
                mp_dt.setattr(MT5Client, "_instance", SimpleNamespace(_connected=True, _executor=ex), raising=False)
                assert (
                    BrokerTimeResolver.resolve_offset_seconds(
                        {"mt5": {"broker_utc_offset_hours": 1}}, force_refresh=True
                    )
                    == 3600
                )
                mp_dt.setattr(
                    client_mod, "MT5Client", SimpleNamespace(_instance=SimpleNamespace(_connected=True, _executor=None))
                )
                fake_mt5.symbol_info_tick = MagicMock(side_effect=RuntimeError("tick probe err"))
                assert (
                    BrokerTimeResolver.resolve_offset_seconds(
                        {"mt5": {"broker_utc_offset_hours": 1}}, force_refresh=True
                    )
                    == 3600
                )
                mp_dt.setattr(client_mod, "MT5Client", MT5Client)

            # Force lines 135-136 explicitly via broken MT5Client proxy in client module
            class _BoomMeta:
                def __getattr__(self, _name: str) -> object:
                    raise RuntimeError("client lookup boom")

            mp_dt.setattr(client_mod, "MT5Client", _BoomMeta())
            assert (
                BrokerTimeResolver.resolve_offset_seconds({"mt5": {"broker_utc_offset_hours": 1}}, force_refresh=True)
                == 3600
            )
            mp_dt.setattr(client_mod, "MT5Client", MT5Client)
            mp_dt.setattr(MT5Client, "_instance", None, raising=False)

            # Cached check with raw_val=None + live tick verified + stale refresh with same offset_sec (168->170 False)
            BrokerTimeResolver.reset_cache()
            fake_mt5.symbol_info_tick = MagicMock(return_value=SimpleNamespace(time=now_ts + 3600))
            assert (
                BrokerTimeResolver.resolve_offset_seconds({"mt5": {"broker_utc_offset_hours": 1}}, force_refresh=True)
                == 3600
            )
            assert BrokerTimeResolver.get_cached_offset_if_fresh({"mt5": {}}) == 3600
            mp_dt.setattr(bt_mod, "_LAST_VALIDATED_AT", datetime(2026, 6, 1, 11, 0, 0, tzinfo=timezone.utc))
            assert (
                BrokerTimeResolver.resolve_offset_seconds({"mt5": {"broker_utc_offset_hours": 1}}, force_refresh=False)
                == 3600
            )

        import monika.core.config.settings as cfg_mod

        with monkeypatch.context() as mp_cfg:
            mp_cfg.setattr(cfg_mod, "load_settings", lambda: {"trading": {"mt5": {"broker_utc_offset_hours": 2}}})
            assert BrokerTimeResolver.get_configured_offset_hours(None) == 2.0
            mp_cfg.setattr(cfg_mod, "load_settings", lambda: {"mt5": {"broker_utc_offset_hours": 3}})
            assert BrokerTimeResolver.get_configured_offset_hours(None) == 3.0
            mp_cfg.setattr(cfg_mod, "load_settings", lambda: {})
            with pytest.raises(ValueError, match="not configured"):
                BrokerTimeResolver.get_configured_offset_hours(None)

        with pytest.raises(ValueError, match="must be numeric"):
            BrokerTimeResolver.get_configured_offset_hours({"mt5": {"broker_utc_offset_hours": "abc"}})

        # to_canonical_bar_timestamp across all input types & timeframes
        cfg = {"trading": {"mt5": {"broker_utc_offset_hours": 0}}}
        epoch = datetime(2026, 6, 6, 10, 17, 45, tzinfo=timezone.utc).timestamp()  # Saturday 10:17 UTC
        assert BrokerTimeResolver.to_canonical_bar_timestamp(epoch, "M1").second == 0
        assert BrokerTimeResolver.to_canonical_bar_timestamp(pd.Timestamp("2026-06-06 10:17:45"), "M5").minute == 15
        assert BrokerTimeResolver.to_canonical_bar_timestamp(datetime(2026, 6, 6, 10, 17, 45), "M15").minute == 15
        assert BrokerTimeResolver.to_canonical_bar_timestamp(datetime(2026, 6, 6, 10, 47, 45), "M30").minute == 30
        assert (
            BrokerTimeResolver.to_canonical_bar_timestamp(datetime(2026, 6, 6, 10, 47, 45), "H4", settings=cfg).hour
            == 8
        )
        assert BrokerTimeResolver.to_canonical_bar_timestamp(epoch, "H4", offset_seconds=0).hour == 8
        assert (
            BrokerTimeResolver.to_canonical_bar_timestamp(datetime(2026, 6, 6, 10, 47, 45), "D1", settings=cfg).hour
            == 0
        )
        assert BrokerTimeResolver.to_canonical_bar_timestamp(epoch, "D1", offset_seconds=0).hour == 0
        # W1 branches: Saturday < 20:00 (Monday June 1), Saturday >= 20:00 (Monday June 8), Sunday (Monday June 8), weekday (Monday June 1)
        assert BrokerTimeResolver.to_canonical_bar_timestamp(epoch, "W1").day == 1
        assert (
            BrokerTimeResolver.to_canonical_bar_timestamp(datetime(2026, 6, 6, 21, 0, tzinfo=timezone.utc), "W1").day
            == 8
        )
        assert (
            BrokerTimeResolver.to_canonical_bar_timestamp(datetime(2026, 6, 7, 1, 0, tzinfo=timezone.utc), "W1").day
            == 8
        )
        assert (
            BrokerTimeResolver.to_canonical_bar_timestamp(datetime(2026, 6, 3, 12, 0, tzinfo=timezone.utc), "W1").day
            == 1
        )
        assert BrokerTimeResolver.to_canonical_bar_timestamp(epoch, "MN1").day == 1
        assert BrokerTimeResolver.to_canonical_bar_timestamp(epoch, "CUSTOM").microsecond == 0
        assert bt_mod.get_broker_utc_offset_seconds({"mt5": {"broker_utc_offset_hours": 1}}) == 3600
        assert bt_mod.to_canonical_timestamp(epoch, "H1", offset_seconds=0).minute == 0
        with pytest.raises(TypeError, match="Unsupported timestamp"):
            BrokerTimeResolver.to_canonical_bar_timestamp("2026-01-01", "H1")
    finally:
        BrokerTimeResolver.reset_cache()


# ---------------------------------------------------------------------------
# 3. mt5/primitives.py
# ---------------------------------------------------------------------------


def test_mt5_primitives_full_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    # Exception paths for market_book_*
    bad_mt5 = SimpleNamespace(
        market_book_add=MagicMock(side_effect=RuntimeError("add err")),
        market_book_get=MagicMock(side_effect=RuntimeError("get err")),
        market_book_release=MagicMock(side_effect=RuntimeError("rel err")),
    )
    monkeypatch.setitem(sys.modules, "MetaTrader5", bad_mt5)
    assert prim_mod._market_book_add("EURUSD") is False
    assert prim_mod._market_book_get("EURUSD") is None
    assert prim_mod._market_book_release("EURUSD") is False

    # _connect edge paths: initialize fail, path win32/strip, login fail, account_info None, login pinning & trade_mode mismatches, expected_trade_mode=""
    monkeypatch.delenv("MT5_EXPECTED_TRADE_MODE", raising=False)
    conn_mt5 = SimpleNamespace(
        initialize=MagicMock(side_effect=[False, True, True, True, True, True, True]),
        login=MagicMock(side_effect=[False, True, True, True, True, True]),
        account_info=MagicMock(
            side_effect=[
                None,
                SimpleNamespace(login=999, trade_mode=0),
                SimpleNamespace(login=1, trade_mode=2),
                SimpleNamespace(login=1, trade_mode=0, balance=100.0, currency="USD"),
                SimpleNamespace(login=1),
                SimpleNamespace(login=1),
            ]
        ),
        shutdown=MagicMock(),
        last_error=MagicMock(return_value=(-1, "err")),
        symbol_info=MagicMock(
            side_effect=[
                RuntimeError("sym err"),
                SimpleNamespace(name="EURUSD", visible=False),
                SimpleNamespace(name="EURUSD", visible=True),
                SimpleNamespace(name="EURUSD", visible=True),
                SimpleNamespace(name="EURUSD", visible=True),
                SimpleNamespace(name="EURUSD", visible=True),
                SimpleNamespace(name="EURUSD", visible=True),
                SimpleNamespace(name="EURUSD", visible=True),
                SimpleNamespace(name="EURUSD", visible=True),
            ]
        ),
        symbol_select=MagicMock(),
        copy_rates_from_pos=MagicMock(return_value=[{"time": 1700000000}]),
        copy_rates_range=MagicMock(return_value=[{"time": 1700000000}]),
        symbol_info_tick=MagicMock(return_value=SimpleNamespace(bid=1.1, ask=1.1002)),
        copy_ticks_range=MagicMock(side_effect=[None, [{"time": 1700000000, "bid": 1.1}], [{"bid": 1.1}]]),
        market_book_get=MagicMock(
            side_effect=[
                [],
                [(1, 1.1005, 1.0), (1, 1.1010, 1.0)],
                [(2, 1.1000, 1.0)],  # buy request with only BID entries -> empty ladder
                [(1, 1.1005, 0.5)],  # remaining > 1e-6 after loop
                [(1, 1.1005, 0.0)],  # filled_vol == 0
            ]
        ),
    )
    monkeypatch.setitem(sys.modules, "MetaTrader5", conn_mt5)
    assert prim_mod._connect("", 1, "pw", "srv") is False  # initialize False (-1 err)
    with monkeypatch.context() as mp_auth:
        auth_mt5 = SimpleNamespace(
            initialize=MagicMock(side_effect=[False, True, False, False]),
            login=MagicMock(return_value=True),
            account_info=MagicMock(return_value=SimpleNamespace(login=1)),
            shutdown=MagicMock(),
            last_error=MagicMock(return_value=(-6, "Terminal: Authorization failed")),
        )
        mp_auth.setitem(sys.modules, "MetaTrader5", auth_mt5)
        assert prim_mod._connect("C:/MT5/terminal64.exe", 1, "pw", "srv") is True
        assert auth_mt5.initialize.call_count == 2
        assert prim_mod._connect("C:/MT5/terminal64.exe", 1, "pw", "srv") is False
        assert auth_mt5.initialize.call_count == 4
    with monkeypatch.context() as mp_plat:
        mp_plat.setattr(sys, "platform", "linux")
        assert prim_mod._connect("/nonexistent/mt5.exe", 1, "pw", "srv") is False  # login False
    with monkeypatch.context() as mp_win:
        mp_win.setattr(sys, "platform", "win32")
        assert prim_mod._connect("C:/MT5/terminal64.exe", 1, "pw", "srv") is False  # account_info None
    with pytest.raises(MT5ProfileMismatchError, match="Login Pinning"):
        prim_mod._connect("", 1, "pw", "srv")
    with pytest.raises(MT5ProfileMismatchError, match="Trade Mode Mismatch"):
        prim_mod._connect("", 1, "pw", "srv", expected_trade_mode="DEMO")
    assert prim_mod._connect("", 1, "pw", "srv", expected_trade_mode="DEMO") is True
    assert prim_mod._connect("", 1, "pw", "srv") is True
    conn_mt5.account_info = MagicMock(return_value=SimpleNamespace(login=1, trade_mode=0))
    conn_mt5.terminal_info = MagicMock(return_value=SimpleNamespace(connected=True))
    assert prim_mod._is_connected() is True
    assert prim_mod._is_connected(expected_account=1, expected_trade_mode="DEMO") is True
    assert prim_mod._is_connected(expected_account=999) is False
    assert prim_mod._is_connected(expected_trade_mode="REAL") is False
    conn_mt5.terminal_info = MagicMock(return_value=SimpleNamespace(connected=False))
    assert prim_mod._is_connected() is False
    delattr(conn_mt5, "terminal_info")
    assert prim_mod._get_account_info().login == 1

    # _resolve_and_select exception, visible=True branch, _get_symbol_info, _copy_rates_from_pos, _copy_rates_range, _get_last_tick
    assert prim_mod._resolve_and_select(conn_mt5, "EURUSD") == "EURUSD"
    assert prim_mod._get_symbol_info("EURUSD").name == "EURUSD"
    assert len(prim_mod._copy_rates_from_pos("EURUSD", 16385, 0, 1)) == 1
    assert len(prim_mod._copy_rates_range("EURUSD", 16385, 0, 1)) == 1
    assert prim_mod._get_last_tick("EURUSD").bid == 1.1

    # _copy_ticks_range: empty, with "time", without "time"
    dt1 = datetime(2026, 1, 1, 0, 0)
    dt2 = datetime(2026, 1, 1, 1, 0, tzinfo=timezone.utc)
    assert prim_mod._copy_ticks_range("EURUSD", dt1, dt2) == []
    ticks_with_time = prim_mod._copy_ticks_range("EURUSD", dt1, dt2)
    assert len(ticks_with_time) == 1
    ticks_no_time = prim_mod._copy_ticks_range("EURUSD", dt1, dt2)
    assert len(ticks_no_time) == 1

    # _calculate_dom_vwap branches (tuples, objects with attr, sell bids, empty ladder)
    conn_mt5.symbol_info = MagicMock(return_value=SimpleNamespace(name="EURUSD", visible=True, point=0.00001, digits=5))
    conn_mt5.market_book_get = MagicMock(
        side_effect=[
            [],
            [(1, 1.1005, 1.0), (1, 1.1010, 1.0)],
            [(2, 1.1000, 1.0)],
            [(1, 1.1005, 0.5)],
            [(1, 1.1005, 0.0)],
            [SimpleNamespace(type=2, price=1.1000, volume_dbl=1.0)],
            [SimpleNamespace(type=1, price=1.1005, volume=1.0)],
        ]
    )
    assert prim_mod._calculate_dom_vwap("EURUSD", "buy", 1.0)["has_dom"] is False
    assert prim_mod._calculate_dom_vwap("EURUSD", "buy", 2.0)["has_dom"] is True
    assert prim_mod._calculate_dom_vwap("EURUSD", "buy", 1.0)["has_dom"] is False
    assert prim_mod._calculate_dom_vwap("EURUSD", "buy", 2.0)["filled_pct"] == 0.25
    assert prim_mod._calculate_dom_vwap("EURUSD", "buy", 1.0)["filled_pct"] == 0.0
    assert prim_mod._calculate_dom_vwap("EURUSD", "sell", 1.0)["has_dom"] is True
    assert prim_mod._calculate_dom_vwap("EURUSD", "sell", 1.0)["has_dom"] is False

    # _capture_chart_screenshot branches (lines 319-350)
    monkeypatch.setitem(sys.modules, "MetaTrader5", SimpleNamespace())
    assert prim_mod._capture_chart_screenshot("EURUSD", 16385, 800, 600, "a.png")["success"] is False

    ss_mt5 = SimpleNamespace(
        charts_get=MagicMock(
            side_effect=[
                [SimpleNamespace(symbol="GBPUSD", id=1), SimpleNamespace(symbol="EURUSD", chart_id=42)],
                [],
                [],
                [],
            ]
        ),
        chart_open=MagicMock(side_effect=[99, None]),
        chart_screenshot=MagicMock(side_effect=[True, False]),
    )
    monkeypatch.setitem(sys.modules, "MetaTrader5", ss_mt5)
    assert prim_mod._capture_chart_screenshot("EURUSD", 16385, 800, 600, "a.png")["chart_id"] == 42
    assert prim_mod._capture_chart_screenshot("EURUSD", 16385, 800, 600, "a.png")["success"] is False
    assert prim_mod._capture_chart_screenshot("EURUSD", 16385, 800, 600, "a.png")["success"] is False


# ---------------------------------------------------------------------------
# 4. mt5/order_ops.py
# ---------------------------------------------------------------------------


def test_mt5_order_ops_full_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    _BROKER_SYMBOL_CACHE.clear()
    info_base = SimpleNamespace(
        name="EURUSD",
        visible=True,
        volume_step=0.01,
        volume_min=0.01,
        volume_max=100.0,
        trade_tick_size=0.00001,
        digits=5,
        point=0.00001,
        filling_mode=1,
    )
    mt5_mock = MagicMock()
    mt5_mock.TRADE_ACTION_DEAL = 1
    mt5_mock.TRADE_ACTION_PENDING = 5
    mt5_mock.TRADE_ACTION_SLTP = 6
    mt5_mock.TRADE_ACTION_REMOVE = 8
    mt5_mock.ORDER_TYPE_BUY = 0
    mt5_mock.ORDER_TYPE_SELL = 1
    mt5_mock.ORDER_TYPE_BUY_LIMIT = 2
    mt5_mock.ORDER_TYPE_SELL_LIMIT = 3
    mt5_mock.ORDER_TYPE_BUY_STOP = 4
    mt5_mock.ORDER_TYPE_SELL_STOP = 5
    mt5_mock.ORDER_FILLING_FOK = 0
    mt5_mock.ORDER_FILLING_IOC = 1
    mt5_mock.ORDER_FILLING_RETURN = 2
    mt5_mock.ORDER_TIME_GTC = 0
    mt5_mock.POSITION_TYPE_BUY = 0
    mt5_mock.TRADE_RETCODE_DONE = 10009
    mt5_mock.TRADE_RETCODE_PLACED = 10008
    mt5_mock.TRADE_RETCODE_DONE_PARTIAL = 10010
    mt5_mock.TRADE_RETCODE_NO_CHANGES = 10025
    monkeypatch.setitem(sys.modules, "MetaTrader5", mt5_mock)

    # _place_order guards
    mt5_mock.symbol_info.return_value = None
    assert ops_mod._place_order("EURUSD", "buy", 0.1, 1.1, None, None, "", "market")["success"] is False

    mt5_mock.symbol_info.return_value = info_base
    mt5_mock.symbol_info_tick.return_value = None
    assert ops_mod._place_order("EURUSD", "buy", 0.1, 1.1, None, None, "", "market")["success"] is False

    mt5_mock.symbol_info_tick.return_value = SimpleNamespace(bid="bad", ask=1.1)
    assert ops_mod._place_order("EURUSD", "buy", 0.1, 1.1, None, None, "", "market")["success"] is False

    # Spread limit exceeded (unknown symbol uses max_spread_multiplier -> line 131, 137)
    mt5_mock.symbol_info_tick.return_value = SimpleNamespace(bid=1.0000, ask=1.0500)
    assert (
        ops_mod._place_order("UNKSYM", "buy", 0.1, 1.05, None, None, "", "market", max_spread_multiplier=1.0)["success"]
        is False
    )

    # Large lot >= 1.0 DOM VWAP warning & exception, invalid direction, invalid order price
    mt5_mock.symbol_info_tick.return_value = SimpleNamespace(bid=1.1000, ask=1.1001)
    monkeypatch.setattr(
        ops_mod,
        "_calculate_dom_vwap",
        lambda *_a: {"has_dom": True, "slippage_pts": 50.0, "vwap": 1.11, "bbo_price": 1.10},
    )
    assert ops_mod._place_order("EURUSD", "hold", 1.0, 1.1, None, None, "", "market")["success"] is False

    monkeypatch.setattr(ops_mod, "_calculate_dom_vwap", MagicMock(side_effect=RuntimeError("dom fail")))
    assert ops_mod._place_order("EURUSD", "buy", 1.0, 0.0, None, None, "", "buy_limit")["success"] is False

    # Pending order variants, filling_mode 2 (IOC) & 0 (RETURN), nonce comment, order_check reject/None/exception
    mt5_mock.order_check.return_value = SimpleNamespace(retcode=10013, comment="bad req")
    assert (
        ops_mod._place_order("EURUSD", "sell", 0.1, 1.11, None, None, "m:12345678 rest", "sell_limit")["retcode"]
        == 10013
    )

    mt5_mock.order_check.side_effect = [
        None,
        RuntimeError("check err"),
        SimpleNamespace(retcode=0),
        SimpleNamespace(retcode=0),
        SimpleNamespace(retcode=0),
        SimpleNamespace(retcode=0),
    ]
    mt5_mock.order_send.return_value = SimpleNamespace(retcode=10009, order=0, deal=999, price=1.1001, volume=0.1)
    info_ioc = SimpleNamespace(**{**vars(info_base), "filling_mode": 2})
    info_ret = SimpleNamespace(**{**vars(info_base), "filling_mode": 0})
    mt5_mock.symbol_info.return_value = info_ioc
    assert ops_mod._place_order("EURUSD", "buy", 0.1, 1.12, None, None, "m:abcdef12", "buy_stop")["ticket"] == 999
    mt5_mock.symbol_info.return_value = info_ret
    assert ops_mod._place_order("EURUSD", "sell", 0.1, 1.09, None, None, "plain", "sell_stop")["success"] is True

    # order_send None -> reconciliation via position/order, exception, AMBIGUOUS_RECONCILE_REQUIRED
    mt5_mock.order_check.side_effect = None
    mt5_mock.order_check.return_value = SimpleNamespace(retcode=0)
    mt5_mock.order_send.return_value = None
    mt5_mock.positions_get.return_value = [SimpleNamespace(ticket=8080, price_open=1.10, comment="m:aabbccdd")]
    mt5_mock.orders_get.return_value = []
    rec_ok = ops_mod._place_order("EURUSD", "sell", 0.1, 1.10, None, None, "m:aabbccdd", "market")
    assert rec_ok["ticket"] == 8080

    mt5_mock.positions_get.return_value = [SimpleNamespace(ticket=8081, price_open=1.10, comment="other")]
    rec_amb = ops_mod._place_order("EURUSD", "buy", 0.1, 1.10, None, None, "m:aabbccdd", "market")
    assert rec_amb["status"] == "AMBIGUOUS_RECONCILE_REQUIRED"

    mt5_mock.positions_get.side_effect = RuntimeError("recon err")
    assert (
        ops_mod._place_order("EURUSD", "buy", 0.1, 1.10, None, None, "m:aabbccdd", "market")["status"]
        == "AMBIGUOUS_RECONCILE_REQUIRED"
    )
    mt5_mock.positions_get.side_effect = None
    # Empty positions/orders on None order_send + valid volume below min + low DOM slippage + non-zero order id + modify tick_size + close RETURN/fail/profit=None
    mt5_mock.positions_get.return_value = []
    mt5_mock.orders_get.return_value = []
    assert (
        ops_mod._place_order("EURUSD", "buy", 0.1, 1.10, None, None, "", "market")["status"]
        == "AMBIGUOUS_RECONCILE_REQUIRED"
    )
    assert ops_mod._place_order("EURUSD", "buy", 0.001, 1.10, None, None, "", "market")["success"] is False

    monkeypatch.setattr(ops_mod, "_calculate_dom_vwap", lambda *_a: {"has_dom": True, "slippage_pts": 5.0})
    mt5_mock.order_send.return_value = SimpleNamespace(retcode=10009, order=12345, price=1.1001, volume=1.0)
    assert ops_mod._place_order("EURUSD", "buy", 1.0, 1.10, None, None, "", "market")["ticket"] == 12345

    # _modify_position
    assert ops_mod._modify_position("bad", 1.0, 1.2)["success"] is False
    mt5_mock.positions_get.return_value = []
    assert ops_mod._modify_position(123, 1.0, 1.2)["success"] is False
    mt5_mock.positions_get.return_value = [SimpleNamespace(symbol="EURUSD", sl=1.09, tp=1.12)]
    mt5_mock.symbol_info.return_value = None
    mt5_mock.order_send.return_value = None
    assert ops_mod._modify_position(123, None, None)["success"] is False
    assert ops_mod._modify_position(123, 1.095, None)["success"] is False
    mt5_mock.symbol_info.return_value = info_base
    mt5_mock.order_send.return_value = SimpleNamespace(retcode=10025, comment="no change")
    assert ops_mod._modify_position(123, 1.095, 1.125)["success"] is True

    # _close_position branches
    assert ops_mod._close_position("bad", None, "c")["success"] is False
    mt5_mock.positions_get.return_value = []
    assert ops_mod._close_position(123, None, "c", lots=0.1)["success"] is False

    mt5_mock.positions_get.return_value = [SimpleNamespace(symbol="EURUSD", type=0, volume=0.10, profit=25.0)]
    mt5_mock.symbol_info_tick.return_value = None
    mt5_mock.symbol_info.return_value = None
    assert ops_mod._close_position(123, None, "c")["success"] is False

    mt5_mock.symbol_info.return_value = SimpleNamespace(
        bid=1.10, ask=1.1002, filling_mode="bad", volume_step=0.01, volume_min=0.05
    )
    assert ops_mod._close_position(123, 0.01, "c")["success"] is False  # < min_vol 0.05
    assert ops_mod._close_position(123, 0.08, "c")["success"] is False  # remainder 0.02 < 0.05
    mt5_mock.order_send.return_value = SimpleNamespace(retcode=10006, comment="rej")
    assert ops_mod._close_position(123, None, "c")["success"] is False  # filling_mode='bad' -> 0 (line 466)

    # Sell position + tick fallback to symbol_info + IOC filling + order_send None & success with orig_vol=0 (line 515)
    mt5_mock.positions_get.return_value = [SimpleNamespace(symbol="EURUSD", type=1, volume=0.0, profit=5.0)]
    mt5_mock.symbol_info.return_value = SimpleNamespace(
        bid=1.10, ask=1.1002, filling_mode=2, volume_step=0.01, volume_min=0.01
    )
    mt5_mock.order_send.return_value = None
    assert ops_mod._close_position(123, None, "c")["status"] == "AMBIGUOUS_RECONCILE_REQUIRED"
    mt5_mock.order_send.return_value = SimpleNamespace(retcode=10009, price=1.10)
    assert ops_mod._close_position(123, None, "c")["profit"] == 5.0

    # filling_mode=0 (RETURN), failure retcode, and profit=None success
    mt5_mock.symbol_info_tick.return_value = SimpleNamespace(bid=1.10, ask=1.1002)
    mt5_mock.symbol_info.return_value = SimpleNamespace(
        bid=1.10, ask=1.1002, filling_mode=0, volume_step=0.01, volume_min=0.01
    )
    mt5_mock.order_send.return_value = SimpleNamespace(retcode=10006, comment="rej")
    assert ops_mod._close_position(123, None, "c")["success"] is False

    mt5_mock.positions_get.return_value = [SimpleNamespace(symbol="EURUSD", type=0, volume=0.10, profit=None)]
    mt5_mock.symbol_info.return_value = SimpleNamespace(
        bid=1.10, ask=1.1002, filling_mode=1, volume_step=0.01, volume_min=0.01
    )
    mt5_mock.order_send.return_value = SimpleNamespace(retcode=10009, price=1.1002)
    assert ops_mod._close_position(123, None, "c")["profit"] is None

    mt5_mock.positions_get.return_value = [SimpleNamespace(symbol="EURUSD", type=0, volume=0.10, profit=10.0)]
    assert ops_mod._close_position(123, 0.05, "c")["profit"] == 5.0

    # _get_open_positions, _get_orders, _cancel_order, _get_deal_history, _get_order_history
    mt5_mock.positions_get.return_value = None
    assert ops_mod._get_open_positions("EURUSD") == []
    mt5_mock.positions_get.return_value = [
        SimpleNamespace(
            ticket=1,
            symbol="EURUSD",
            type=1,
            volume=0.1,
            price_open=1.1,
            price_current=1.1,
            sl=0,
            tp=0,
            profit=0,
            swap=0,
            comment="",
            magic=1,
            time=1700000000,
        )
    ]
    assert len(ops_mod._get_open_positions()) == 1

    mt5_mock.orders_get.return_value = None
    assert ops_mod._get_orders("EURUSD") == []
    mt5_mock.orders_get.return_value = [SimpleNamespace(ticket=2, symbol="EURUSD", type=2, time_setup=0)]
    assert ops_mod._get_orders()[0]["direction"] == "buy"

    mt5_mock.order_send.return_value = None
    assert ops_mod._cancel_order("bad")["success"] is False
    mt5_mock.order_send.return_value = SimpleNamespace(retcode=10009)
    assert ops_mod._cancel_order(2)["success"] is True

    mt5_mock.history_deals_get.return_value = None
    assert ops_mod._get_deal_history("bad") == []
    mt5_mock.history_deals_get.return_value = ["d1"]
    assert ops_mod._get_deal_history(2) == ["d1"]

    mt5_mock.history_orders_get.return_value = None
    assert ops_mod._get_order_history("bad") == []
    mt5_mock.history_orders_get.return_value = ["o1"]
    assert ops_mod._get_order_history(2) == ["o1"]


# ---------------------------------------------------------------------------
# 5. mt5/connection.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mt5_connection_component_full_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    MT5Client.reset()
    try:
        # __init__ cred resolution: settings string, invalid ints, vault hit
        import monika.core.security.credential_vault as vault_mod

        monkeypatch.setattr(vault_mod.vault, "get_secret", lambda k: "vault_pw" if k == "MT5_PASSWORD" else None)
        client = MT5Client(
            settings={
                "execution": {
                    "mt5_account": "bad_int",
                    "mt5_secondary_account": "bad_sec",
                    "mt5_server": "DemoServer",
                },
                "paper_trading": {"enabled": True},
            }
        )
        assert client.account == 0
        assert client.secondary_account == 0
        assert client.password == "vault_pw"
        assert client.trade_mode is None
        assert client.is_demo_account is False

        # connect() success with metrics enabled + last_mode=None, plus secondary gateway params & shutdown executor recreate
        client.secondary_account = 222
        client.secondary_server = "SecSrv"
        client.active_gateway = "secondary"
        assert client.get_current_gateway_params()[1] == 222
        client.active_gateway = "primary"
        client._executor.shutdown(wait=True)
        monkeypatch.setattr(prim_mod, "_LAST_CONNECTED_TRADE_MODE", None)
        monkeypatch.setattr(client, "_run", AsyncMock(return_value=True))
        assert await client.connect() is True
        monkeypatch.setattr(client, "_run", AsyncMock(return_value=False))
        assert await client.connect() is False
        monkeypatch.setattr(client, "_run", AsyncMock(side_effect=MT5ProfileMismatchError("mismatch")))
        with pytest.raises(MT5ProfileMismatchError):
            await client.connect()
        monkeypatch.setattr(client, "_run", AsyncMock(side_effect=TimeoutError("to")))
        assert await client.connect() is False
        monkeypatch.setattr(client, "_run", AsyncMock(side_effect=ValueError("unexpected")))
        assert await client.connect() is False

        # connect() exception branches + metrics raising
        monkeypatch.setattr(metrics_mod.metrics, "set_gauge", MagicMock(side_effect=RuntimeError("metrics down")))
        monkeypatch.setattr(client, "_run", AsyncMock(side_effect=MT5ProfileMismatchError("mismatch")))
        with pytest.raises(MT5ProfileMismatchError):
            await client.connect()

        monkeypatch.setattr(client, "_run", AsyncMock(side_effect=TimeoutError("to")))
        assert await client.connect() is False

        monkeypatch.setattr(client, "_run", AsyncMock(side_effect=ValueError("unexpected")))
        assert await client.connect() is False

        monkeypatch.setattr(client, "_run", AsyncMock(return_value=False))
        assert await client.connect() is False

        monkeypatch.setattr(prim_mod, "_LAST_CONNECTED_TRADE_MODE", 0)
        monkeypatch.setattr(client, "_run", AsyncMock(return_value=True))
        assert await client.connect() is True
        assert client.is_demo_account is True

        # failover_to_secondary & fallback_to_primary (with notifier=None, healthy notifier, raising notifier)
        client.secondary_account = 0
        assert await client.failover_to_secondary() is False
        client.secondary_account = 222
        client.secondary_server = "SecSrv"
        monkeypatch.setattr(client, "disconnect", AsyncMock())
        monkeypatch.setattr(client, "connect", AsyncMock(return_value=True))
        client.notifier = None
        assert await client.failover_to_secondary() is True
        assert await client.fallback_to_primary() is True
        client.notifier = SimpleNamespace(send_warning=AsyncMock(), send_info=AsyncMock())
        assert await client.failover_to_secondary() is True
        assert await client.fallback_to_primary() is True
        await asyncio.sleep(0)

        client.notifier = SimpleNamespace(
            send_warning=MagicMock(side_effect=RuntimeError("warn err")),
            send_info=MagicMock(side_effect=RuntimeError("info err")),
        )
        monkeypatch.setattr(client, "connect", AsyncMock(side_effect=[True, False, True, False, True]))
        assert await client.failover_to_secondary() is True
        await asyncio.sleep(0)
        assert await client.failover_to_secondary() is False
        assert await client.fallback_to_primary() is True
        await asyncio.sleep(0)
        assert await client.fallback_to_primary() is False

        # Restore real disconnect & test queue drain (done + pending + malformed item), worker cancel, done/pending bg tasks, executor shutdown error
        MT5Client.reset()
        c_disc = MT5Client(settings={"paper_trading": {"enabled": True}})
        c_disc._connected = True
        q: asyncio.PriorityQueue[Any] = asyncio.PriorityQueue()
        done_fut = asyncio.get_running_loop().create_future()
        done_fut.set_result(None)
        dangling_fut = asyncio.get_running_loop().create_future()
        q.put_nowait((0, 0, lambda: None, (), {}, done_fut))
        q.put_nowait((0, 1, lambda: None, (), {}, dangling_fut))
        c_disc._priority_queue = q
        c_disc._worker_task = asyncio.create_task(asyncio.sleep(10))
        done_bg = asyncio.create_task(asyncio.sleep(0))
        await done_bg
        bg_task = asyncio.create_task(asyncio.sleep(10))
        c_disc._background_tasks.update({done_bg, bg_task})
        bad_exec: Any = SimpleNamespace(shutdown=MagicMock(side_effect=RuntimeError("exec shutdown err")))
        c_disc._executor = bad_exec
        monkeypatch.setattr(c_disc, "_run", AsyncMock(side_effect=RuntimeError("disc err")))
        await c_disc.disconnect()
        assert dangling_fut.done()

        # disconnect queue.get_nowait exception break branch (line 306-307) & _executor=None
        c_disc2 = MT5Client(settings={})
        c_disc2._executor.shutdown(wait=True)
        bad_disc_q: Any = SimpleNamespace(
            empty=lambda: False, get_nowait=MagicMock(side_effect=RuntimeError("q break"))
        )
        bad_disc_exec: Any = None
        c_disc2._priority_queue = bad_disc_q
        c_disc2._executor = bad_disc_exec
        monkeypatch.setattr(c_disc2, "_run", AsyncMock())
        await c_disc2.disconnect()

        # is_connected & ensure_connected branches
        MT5Client.reset()
        c_conn = MT5Client(settings={"paper_trading": {"enabled": False}})
        real_sleep = asyncio.sleep

        async def _fast_sleep(_sec: float) -> None:
            await real_sleep(0)

        monkeypatch.setattr(asyncio, "sleep", _fast_sleep)
        assert await c_conn.is_connected() is False
        c_conn._connected = True
        monkeypatch.setattr(c_conn, "_run", AsyncMock(side_effect=[True, False, True]))
        assert await c_conn.is_connected() is True
        assert await c_conn.is_connected() is False
        c_conn._connected = True
        c_conn.account = 12345
        assert await c_conn.is_connected() is True
        c_conn.account = 0
        c_conn._connected = False
        c_conn._last_connected_ok_mono = 0.0

        # ensure_connected healthy path when mt5_fail_count == 0 (329->341)
        monkeypatch.setattr(c_conn, "is_connected", AsyncMock(return_value=True))
        c_conn.mt5_fail_count = 0
        assert await c_conn.ensure_connected() is True

        # Reconnect ok & mt5_fail_count > 0 alert (None notifier + raising notifier)
        c_conn.mt5_fail_count = 1
        import monika.domain.ports.risk_ports as rp_mod

        monkeypatch.setattr(rp_mod, "get_default_notifier", lambda: None)
        assert await c_conn.ensure_connected() is True

        c_conn.mt5_fail_count = 1
        monkeypatch.setattr(
            rp_mod,
            "get_default_notifier",
            lambda: SimpleNamespace(
                send_info=AsyncMock(side_effect=RuntimeError("info fail")),
                send_critical=AsyncMock(side_effect=RuntimeError("crit fail")),
            ),
        )
        assert await c_conn.ensure_connected() is True
        assert c_conn.mt5_fail_count == 0

        # ensure_connected reconnect succeeds, secondary failover, paper_trading=True offline, paper_trading=False alerts
        monkeypatch.setattr(c_conn, "is_connected", AsyncMock(return_value=False))
        monkeypatch.setattr(c_conn, "connect", AsyncMock(return_value=True))
        assert await c_conn.ensure_connected() is True

        monkeypatch.setattr(c_conn, "connect", AsyncMock(return_value=False))
        c_conn.secondary_account = 999
        monkeypatch.setattr(c_conn, "failover_to_secondary", AsyncMock(return_value=False))
        assert await c_conn.ensure_connected() is False

        c_conn.secondary_account = 0
        c_conn.paper_trading = True
        assert await c_conn.ensure_connected() is False

        c_conn.paper_trading = False
        c_conn.mt5_fail_count = 0
        assert await c_conn.ensure_connected() is False  # fail_count == 1 -> %6 == 1
        assert await c_conn.ensure_connected() is False  # fail_count == 2 -> %6 != 1
        c_conn.mt5_fail_count = 6
        monkeypatch.setattr(rp_mod, "get_default_notifier", lambda: None)
        assert await c_conn.ensure_connected() is False  # fail_count == 7, notifier is None

        # _log_missing_ohlcv_throttled suppresses repeated warnings within 15 minutes
        c_ohlcv = MT5Client(settings={})
        c_ohlcv._log_missing_ohlcv_throttled("SOLUSD", "M15")
        c_ohlcv._log_missing_ohlcv_throttled("SOLUSD", "M15")
        MT5Client.reset()

        # _ensure_worker, _priority_worker_loop, _resolve_priority, _run QueueFull & 3 timeouts, _run_in_executor
        MT5Client.reset()
        c_wrk = MT5Client(settings={})
        c_wrk._executor.shutdown(wait=True)
        q_real = c_wrk._ensure_worker()
        assert isinstance(q_real, asyncio.PriorityQueue)
        assert c_wrk._resolve_priority(lambda: None, PRIORITY_CRITICAL) == PRIORITY_CRITICAL
        assert c_wrk._resolve_priority(ops_mod._place_order) == PRIORITY_CRITICAL
        assert c_wrk._resolve_priority(prim_mod._copy_rates_from_pos) == PRIORITY_BACKGROUND
        assert c_wrk._resolve_priority(prim_mod._get_last_tick) == PRIORITY_STANDARD
        assert await c_wrk._run_in_executor(lambda x: x + 1, 2) == 3

        # Cancelled future skipped in worker loop (including task_done exception) & exception in worker task (cancelled vs pending future)
        fut_canc = asyncio.get_running_loop().create_future()
        fut_canc.cancel()
        q_real.put_nowait((5, 999, lambda: 1, (), {}, fut_canc))
        with pytest.raises(RuntimeError, match="boom worker"):
            await c_wrk._run(MagicMock(side_effect=RuntimeError("boom worker")))

        # Cancelled future + failing task_done + exception when future already cancelled + CancelledError with pending & cancelled future + task_done fail
        async def _run_synthetic_worker_cases() -> None:
            loop = asyncio.get_running_loop()
            f_pre_canc = loop.create_future()
            f_pre_canc.cancel()
            f_err_canc = loop.create_future()
            f_ce_pend = loop.create_future()
            f_ce_canc = loop.create_future()

            def _raise_val_canc() -> None:
                f_err_canc.cancel()
                raise ValueError("worker err")

            def _raise_ce() -> None:
                raise asyncio.CancelledError

            def _raise_ce_canc() -> None:
                f_ce_canc.cancel()
                raise asyncio.CancelledError

            # Use a fake loop.run_in_executor by calling _priority_worker_loop with controlled items
            items = iter(
                [
                    (0, 1, lambda: 1, (), {}, f_pre_canc),
                    (0, 2, _raise_val_canc, (), {}, f_err_canc),
                    (0, 3, _raise_ce, (), {}, f_ce_pend),
                ]
            )
            step = 0

            async def _synth_get() -> Any:
                nonlocal step
                step += 1
                await real_sleep(0)
                return next(items)

            synth_q: Any = SimpleNamespace(get=_synth_get, task_done=MagicMock(side_effect=ValueError("td err")))
            c_wrk._priority_queue = synth_q
            orig_get_loop = asyncio.get_running_loop

            class _FakeLoop:
                def run_in_executor(self, _ex: Any, fn_call: Any) -> Any:
                    async def _coro() -> Any:
                        return fn_call()

                    return _coro()

            monkeypatch.setattr(asyncio, "get_running_loop", lambda: _FakeLoop())
            await c_wrk._priority_worker_loop()
            assert f_ce_pend.done()

            # CancelledError when future is cancelled during execution (426->428) + result when future already cancelled
            f_ok_canc = loop.create_future()
            items2 = [
                (0, 4, lambda: (f_ok_canc.cancel(), 1)[1], (), {}, f_ok_canc),
                (0, 5, _raise_ce_canc, (), {}, f_ce_canc),
            ]
            idx2 = 0

            async def _synth_get2() -> Any:
                nonlocal idx2
                await real_sleep(0)
                if idx2 >= len(items2):
                    c_wrk._priority_queue = None
                    return (0,)
                item = items2[idx2]
                idx2 += 1
                return item

            synth_q2: Any = SimpleNamespace(
                get=_synth_get2,
                task_done=MagicMock(side_effect=ValueError("td err2")),
            )
            c_wrk._priority_queue = synth_q2
            await c_wrk._priority_worker_loop()
            monkeypatch.setattr(asyncio, "get_running_loop", orig_get_loop)

        await _run_synthetic_worker_cases()

        # Queue retrieval exception + queue is None exit
        q_calls = 0

        async def _bad_q_get() -> Any:
            nonlocal q_calls
            q_calls += 1
            await real_sleep(0)
            if q_calls == 1:
                raise RuntimeError("q err")
            c_wrk._priority_queue = None
            return (0,)

        bad_q: Any = SimpleNamespace(
            get=_bad_q_get,
            task_done=MagicMock(side_effect=ValueError("already done")),
        )
        c_wrk._priority_queue = bad_q
        await c_wrk._priority_worker_loop()

        # CancelledError inside run_in_executor branch (lines 429-438)
        c_canc = MT5Client(settings={})
        started = threading.Event()
        release = threading.Event()

        def _blocking() -> None:
            started.set()
            release.wait(timeout=1.0)

        run_task = asyncio.create_task(c_canc._run(_blocking, timeout=5.0))
        while not started.is_set():
            await real_sleep(0.001)
        assert c_canc._worker_task is not None
        c_canc._worker_task.cancel()
        release.set()
        with contextlib.suppress(BaseException):
            await run_task
        await c_canc.disconnect()

        # QueueFull & 3 consecutive timeouts (lines 494-495, 502-524)
        c_to = MT5Client(settings={})
        full_q = asyncio.PriorityQueue(maxsize=1)
        full_q.put_nowait((0, 0, lambda: None, (), {}, asyncio.get_running_loop().create_future()))
        monkeypatch.setattr(c_to, "_ensure_worker", lambda: full_q)
        with pytest.raises(BrokerConnectionError, match="queue full"):
            await c_to._run(lambda: None)

        empty_q: asyncio.PriorityQueue[Any] = asyncio.PriorityQueue(maxsize=10)
        monkeypatch.setattr(c_to, "_ensure_worker", lambda: empty_q)
        bad_exec_to: Any = SimpleNamespace(shutdown=MagicMock(side_effect=RuntimeError("sh err")))
        c_to._executor = bad_exec_to
        for _ in range(3):
            with pytest.raises(TimeoutError, match="timed out"):
                await c_to._run(lambda: None, timeout=0.001)
        await c_to.disconnect()
    finally:
        MT5Client.reset()
