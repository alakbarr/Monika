"""Comprehensive 100% statement & branch coverage tests for MT5 market_data, _market_data_ticks_dom, and execution."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pandas as pd
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import monika.core.primitives.event_bus as eb_mod
import monika.domain.market.candle_ring_buffer as rb_mod
import monika.infrastructure.brokers.ea_bridge.heartbeat_writer as hb_mod
import monika.infrastructure.brokers.mt5._market_data_ticks_dom as md_helpers
from monika.infrastructure.brokers.mt5.broker_time import BrokerTimeResolver
from monika.infrastructure.brokers.mt5.client import MT5Client
import monika.infrastructure.brokers.mt5.market_data as md_mod
from monika.infrastructure.brokers.mt5.market_data import MT5MarketDataComponent
from monika.infrastructure.database.models import PaperTradeRecord, Position, PriceOHLCV
import monika.infrastructure.database.safe_ops as safe_ops_mod


# ---------------------------------------------------------------------------
# 1. MT5MarketDataComponent & _market_data_ticks_dom
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mt5_market_data_and_ticks_dom_full_coverage(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    MT5Client.reset()
    BrokerTimeResolver.reset_cache()
    try:
        client = MT5Client(settings={"trading": {"mt5": {"broker_utc_offset_hours": 0}}})

        # Disconnected fallbacks
        monkeypatch.setattr(client, "ensure_connected", AsyncMock(return_value=False))
        assert await client.get_account_info() is None
        assert await client.get_symbol_info("EURUSD") is None
        assert await client.get_latest_tick("EURUSD") is None
        assert await client.copy_ticks_range("EURUSD", datetime.now(timezone.utc), datetime.now(timezone.utc)) == []
        assert await client.get_ohlcv("EURUSD", "H1", 10) is None
        assert (
            await client.copy_rates_range("EURUSD", "H1", datetime.now(timezone.utc), datetime.now(timezone.utc))
            is None
        )
        assert await client.get_current_price("EURUSD") is None
        assert await client.market_book_add("EURUSD") is False
        assert await client.market_book_get("EURUSD") is None
        assert await client.market_book_release("EURUSD") is False
        assert (await client.calculate_dom_vwap("EURUSD", "buy", 1.0))["has_dom"] is False

        # Connected None returns & settings non-dict branch
        monkeypatch.setattr(client, "ensure_connected", AsyncMock(return_value=True))
        monkeypatch.setattr(client, "_run", AsyncMock(return_value=None))
        assert await client.get_account_info() is None
        assert await client.get_symbol_info("EURUSD") is None
        assert await client.get_current_price("EURUSD") is None

        bad_settings: Any = "not-a-dict"
        client.settings = bad_settings
        monkeypatch.setattr(
            client,
            "_run",
            AsyncMock(
                return_value=SimpleNamespace(
                    login=1,
                    balance=100.0,
                    equity=100.0,
                    margin=0.0,
                    margin_free=100.0,
                    margin_level=0.0,
                    currency="USD",
                    leverage=100,
                    server="Demo",
                )
            ),
        )
        assert (await client.get_account_info())["is_cent_account"] is False
        client.settings = {"trading": {"risk": {"is_cent_account": True}}}
        assert (await client.get_account_info())["is_cent_account"] is True
        client.settings = {"trading": {"mt5": {"broker_utc_offset_hours": 0}}}

        monkeypatch.setattr(
            client,
            "_run",
            AsyncMock(
                return_value=SimpleNamespace(
                    name="EURUSD",
                    digits=5,
                    point=0.00001,
                    trade_tick_size=0.00001,
                    trade_tick_value=1.0,
                    trade_contract_size=100000.0,
                    volume_min=0.01,
                    volume_max=100.0,
                    volume_step=0.01,
                    bid=1.1,
                    ask=1.1002,
                    spread=20,
                )
            ),
        )
        assert (await client.get_symbol_info("EURUSD"))["symbol"] == "EURUSD"

        # client WITH _run hits lines 173 & 192; standalone without _run hits loop.run_in_executor (174-175, 201-202)
        monkeypatch.setattr(client, "_run", AsyncMock(return_value=SimpleNamespace(bid=1.1, ask=1.1002)))
        assert (await client.get_latest_tick("EURUSD")).bid == 1.1
        monkeypatch.setattr(client, "_run", AsyncMock(return_value=[{"bid": 1.1}]))
        assert await client.copy_ticks_range("EURUSD", datetime.now(timezone.utc), datetime.now(timezone.utc)) == [
            {"bid": 1.1}
        ]

        standalone_md: Any = SimpleNamespace(ensure_connected=AsyncMock(return_value=True))
        monkeypatch.setattr(md_mod, "_get_last_tick", lambda _s: SimpleNamespace(bid=1.1, ask=1.1002))
        monkeypatch.setattr(md_mod, "_copy_ticks_range", lambda *_a: [{"bid": 1.1}])
        assert (await MT5MarketDataComponent.get_latest_tick(standalone_md, "EURUSD")).bid == 1.1
        assert await MT5MarketDataComponent.copy_ticks_range(
            standalone_md, "EURUSD", datetime.now(timezone.utc), datetime.now(timezone.utc)
        ) == [{"bid": 1.1}]

        # get_broker_utc_offset_seconds: cached _broker_utc_offset_seconds (212->216, 217), cached fresh hit, via _run, and via asyncio.to_thread (229)
        client._broker_utc_offset_seconds = 3600
        client.settings = {}
        assert await client.get_broker_utc_offset_seconds() == 3600
        client.settings = {"trading": {"mt5": {"broker_utc_offset_hours": 0}}}
        client._broker_utc_offset_seconds = None

        monkeypatch.setattr(BrokerTimeResolver, "get_cached_offset_if_fresh", classmethod(lambda cls, _s=None: 3600))
        assert await client.get_broker_utc_offset_seconds() == 3600

        monkeypatch.setattr(BrokerTimeResolver, "get_cached_offset_if_fresh", classmethod(lambda cls, _s=None: None))
        with monkeypatch.context() as mp_bt_res:
            mp_bt_res.setattr(BrokerTimeResolver, "resolve_offset_seconds", classmethod(lambda cls, _s=None: 1800))
            assert await client.get_broker_utc_offset_seconds() == 1800

        fake_worker_task: Any = SimpleNamespace()
        client._worker_task = fake_worker_task
        monkeypatch.setattr(client, "_run", AsyncMock(return_value=7200))
        assert await client.get_broker_utc_offset_seconds() == 7200
        client._worker_task = None

        # get_ohlcv & get_rates branches: unknown tf, <= chunk empty/populated, > chunk full/empty/short/all-empty, non-int offset
        monkeypatch.setattr(client, "_resolve_timeframe", lambda tf: None if tf == "BAD" else 16385)
        assert await client.get_ohlcv("EURUSD", "BAD", 10) is None
        assert await client.get_rates("EURUSD", "BAD", 10) == []

        monkeypatch.setattr(client, "_run", AsyncMock(return_value=[]))
        assert await client.get_ohlcv("EURUSD", "H1", 10) is None
        assert await client.get_ohlcv("EURUSD", "H1", 50, chunk_size=10) is None

        bar = {"time": 1700000000, "open": 1, "high": 2, "low": 1, "close": 1.5, "tick_volume": 5}
        monkeypatch.setattr(client, "_run", AsyncMock(return_value=[bar]))
        monkeypatch.setattr(client, "get_broker_utc_offset_seconds", AsyncMock(return_value=0))
        assert len(await client.get_rates("EURUSD", "H1", 10)) == 1

        monkeypatch.setattr(client, "_run", AsyncMock(side_effect=[[bar, bar], [bar, bar]]))
        assert len(await client.get_ohlcv("EURUSD", "H1", 4, chunk_size=2)) == 1

        monkeypatch.setattr(
            client,
            "_run",
            AsyncMock(side_effect=[[bar], []]),
        )
        monkeypatch.setattr(client, "get_broker_utc_offset_seconds", AsyncMock(return_value="bad"))
        df_short = await client.get_ohlcv("EURUSD", "H1", 50, chunk_size=10)
        assert df_short is not None and len(df_short) == 1

        # copy_rates_range branches: unknown tf, non-numeric offset, chunked empty/all-empty, single empty
        monkeypatch.setattr(client, "_resolve_timeframe", lambda tf: None if tf == "BAD" else 16385)
        assert (
            await client.copy_rates_range("EURUSD", "BAD", datetime.now(timezone.utc), datetime.now(timezone.utc))
            is None
        )

        dt_start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        dt_end = datetime(2026, 1, 20, tzinfo=timezone.utc)
        monkeypatch.setattr(client, "_run", AsyncMock(return_value=[]))
        assert await client.copy_rates_range("EURUSD", "H1", dt_start, dt_end, chunk_days=5) is None
        assert (
            await client.copy_rates_range("EURUSD", "H1", dt_start, dt_start + timedelta(days=1), chunk_days=5) is None
        )

        # Chunk loop with one empty chunk and one populated chunk
        monkeypatch.setattr(
            client,
            "_run",
            AsyncMock(
                side_effect=[
                    [],
                    [{"time": 1700000000, "open": 1, "high": 2, "low": 1, "close": 1.5, "tick_volume": 5}],
                    [],
                ]
            ),
        )
        cr_df = await client.copy_rates_range("EURUSD", "H1", dt_start, dt_start + timedelta(days=12), chunk_days=5)
        assert cr_df is not None and len(cr_df) == 1

        # save_ohlcv full branches with real db_session SQLite:
        # 1) Empty / None df -> 0
        assert await client.save_ohlcv(db_session, "EURUSD", "H1", None) == 0
        assert await client.save_ohlcv(db_session, "EURUSD", "H1", pd.DataFrame()) == 0

        # 2) Single row (len == 1 -> non-bulk query) + object time column (no .dt) + naive datetime + RingBuffer/EventBus exceptions
        monkeypatch.setattr(client, "get_broker_utc_offset_seconds", AsyncMock(return_value=0))
        t1 = datetime(2026, 2, 1, 1, 0)  # naive
        df_obj = pd.DataFrame(
            {
                "time": pd.Series([t1], dtype=object),
                "open": [1.10],
                "high": [1.12],
                "low": [1.09],
                "close": [1.11],
                "volume": [100.0],
            }
        )
        monkeypatch.setattr(
            rb_mod.RingBufferHub, "get_instance", classmethod(lambda cls: (_ for _ in ()).throw(RuntimeError("rb err")))
        )
        monkeypatch.setattr(eb_mod, "get_event_bus", lambda: (_ for _ in ()).throw(RuntimeError("eb err")))
        assert await client.save_ohlcv(db_session, "EURUSD", "H1", df_obj) == 1

        # 3) Legacy row with canonical_timestamp=None + unchanged vs changed vs newly inserted OHLCV + healthy RingBuffer (lines 335, 387->382, 410, 439, 447)
        t_rec_1 = datetime(2026, 2, 1, 2, 0, tzinfo=timezone.utc)
        t_rec_2 = datetime(2026, 2, 1, 3, 0, tzinfo=timezone.utc)
        t_rec_new = datetime(2026, 2, 1, 5, 0, tzinfo=timezone.utc)
        rec_unchanged = PriceOHLCV(
            symbol="EURUSD",
            timeframe="H1",
            timestamp=t_rec_1,
            canonical_timestamp=t_rec_1,
            open=1.10,
            high=1.12,
            low=1.09,
            close=1.11,
            volume=100.0,
        )
        rec_changed = PriceOHLCV(
            symbol="EURUSD",
            timeframe="H1",
            timestamp=t_rec_2,
            canonical_timestamp=None,
            open=1.10,
            high=1.12,
            low=1.09,
            close=1.10,
            volume=100.0,
        )
        rec_empty_ts = SimpleNamespace(canonical_timestamp=None, timestamp=None)
        aware_sess: Any = SimpleNamespace(
            execute=AsyncMock(
                return_value=SimpleNamespace(
                    scalars=lambda: SimpleNamespace(all=lambda: [rec_unchanged, rec_changed, rec_empty_ts]),
                    scalar_one_or_none=lambda: None,
                )
            ),
            add=MagicMock(),
            commit=AsyncMock(),
        )
        df_bulk = pd.DataFrame(
            {
                "time": pd.Series(
                    [pd.Timestamp(t_rec_1), pd.Timestamp(t_rec_2), pd.Timestamp(t_rec_new)], dtype=object
                ),
                "open": [1.10, 1.10, 1.20],
                "high": [1.12, 1.12, 1.25],
                "low": [1.09, 1.09, 1.15],
                "close": [1.11, 1.15, 1.22],
                "volume": [100.0, 100.0, 50.0],
            }
        )
        rb_mod.RingBufferHub.reset() if hasattr(rb_mod.RingBufferHub, "reset") else None
        fake_buf = SimpleNamespace(append_bulk=MagicMock())
        with monkeypatch.context() as mp_rb_ok:
            mp_rb_ok.setattr(
                rb_mod.RingBufferHub,
                "get_instance",
                classmethod(lambda cls: SimpleNamespace(get_buffer=lambda *_a: fake_buf)),
            )
            assert await client.save_ohlcv(aware_sess, "EURUSD", "H1", df_bulk) == 2
        assert rec_changed.canonical_timestamp == t_rec_2
        fake_buf.append_bulk.assert_called_once()

        # Also test non-bulk 0-saved branch (`481->490` False) using unchanged 1-row DataFrame
        df_one_unchanged = pd.DataFrame(
            {
                "time": [t_rec_1],
                "open": [1.10],
                "high": [1.12],
                "low": [1.09],
                "close": [1.11],
                "volume": [100.0],
            }
        )
        one_sess: Any = SimpleNamespace(
            execute=AsyncMock(return_value=SimpleNamespace(scalar_one_or_none=lambda: rec_unchanged)),
            add=MagicMock(),
            commit=AsyncMock(),
        )
        assert await client.save_ohlcv(one_sess, "EURUSD", "H1", df_one_unchanged) == 0

        # 4) Custom scalars() non-list + safe_commit returning False (lines 380->390, 489)
        t3 = datetime(2026, 2, 1, 3, 0, tzinfo=timezone.utc)
        t4 = datetime(2026, 2, 1, 4, 0, tzinfo=timezone.utc)
        fake_sess: Any = SimpleNamespace(
            execute=AsyncMock(
                return_value=SimpleNamespace(
                    scalars=lambda: SimpleNamespace(all=lambda: None), scalar_one_or_none=lambda: None
                )
            ),
            add=MagicMock(),
        )
        monkeypatch.setattr(safe_ops_mod, "safe_commit", AsyncMock(return_value=False))
        df_two = pd.DataFrame(
            {
                "time": [t3, t4],
                "open": [1.1, 1.2],
                "high": [1.2, 1.3],
                "low": [1.0, 1.1],
                "close": [1.15, 1.25],
                "volume": [10.0, 20.0],
            }
        )
        assert await client.save_ohlcv(fake_sess, "EURUSD", "H1", df_two) == 0

        # fetch_and_save_all branches: df saved, df None, exception with healthy rollback, exception + rollback failing
        monkeypatch.setattr(client, "get_ohlcv", AsyncMock(side_effect=[df_two, None, RuntimeError("fetch err")]))
        monkeypatch.setattr(client, "save_ohlcv", AsyncMock(return_value=2))
        sync_clean_rb = await client.fetch_and_save_all(db_session, ["EURUSD", "GBPUSD", "USDJPY"], ["H1"])
        assert sync_clean_rb == {"EURUSD/H1": 2, "GBPUSD/H1": 0, "USDJPY/H1": 0}

        monkeypatch.setattr(client, "get_ohlcv", AsyncMock(side_effect=[df_two, None, RuntimeError("fetch err")]))
        monkeypatch.setattr(db_session, "rollback", AsyncMock(side_effect=RuntimeError("rb fail")))
        sync_res = await client.fetch_and_save_all(db_session, ["EURUSD", "GBPUSD", "USDJPY"], ["H1"])
        assert sync_res == {"EURUSD/H1": 2, "GBPUSD/H1": 0, "USDJPY/H1": 0}

        # copy_rates_range non-empty single chunk + numeric epoch range + int & non-numeric broker_offset (42->44, 72)
        monkeypatch.setattr(client, "_resolve_timeframe", lambda _tf: 16385)
        monkeypatch.setattr(client, "get_broker_utc_offset_seconds", AsyncMock(side_effect=["bad-off", 0]))
        monkeypatch.setattr(
            client,
            "_run",
            AsyncMock(
                return_value=[
                    {"time": 1700000000, "open": 1.1, "high": 1.2, "low": 1.0, "close": 1.15, "tick_volume": 5}
                ]
            ),
        )
        cr_num = await client.copy_rates_range("EURUSD", "H1", 1700000000, 1700003600)
        assert cr_num is not None and len(cr_num) == 1
        cr_int = await client.copy_rates_range("EURUSD", "H1", 1700000000, 1700003600)
        assert cr_int is not None and len(cr_int) == 1
        monkeypatch.setattr(client, "get_broker_utc_offset_seconds", AsyncMock(return_value=0))

        # get_current_price with broker_offset==0 & broker_utc_offset_hours configured (success & error), empty dict & non-dict settings (125->132, 127->132)
        client._broker_utc_offset_seconds = 0
        monkeypatch.setattr(
            client, "_run", AsyncMock(return_value=SimpleNamespace(bid=1.1, ask=1.1002, last=1.1001, time=1700000000))
        )
        monkeypatch.setattr(
            client, "get_broker_utc_offset_seconds", AsyncMock(side_effect=[3600, RuntimeError("off err")])
        )
        assert (await client.get_current_price("EURUSD"))["bid"] == 1.1
        assert (await client.get_current_price("EURUSD"))["bid"] == 1.1
        client.settings = {}
        assert (await client.get_current_price("EURUSD"))["bid"] == 1.1
        non_dict_cfg: Any = "not-a-dict"
        client.settings = non_dict_cfg
        assert (await client.get_current_price("EURUSD"))["bid"] == 1.1
        client.settings = {"trading": {"mt5": {"broker_utc_offset_hours": 0}}}

        # calc_margin full branches
        # Disconnected path (154->191)
        monkeypatch.setattr(client, "ensure_connected", AsyncMock(return_value=False))
        assert (await client.calc_margin("EURUSD", 0.1, action="buy", price=1.10))["required_margin_usd"] is not None
        monkeypatch.setattr(client, "ensure_connected", AsyncMock(return_value=True))

        # Connected path with tick ask/last, symbol_info fallback, D1 empty vs non-empty & order_calc_margin (negative -> None fallback)
        fake_mt5_cm = SimpleNamespace(
            ORDER_TYPE_BUY=0,
            ORDER_TYPE_SELL=1,
            TIMEFRAME_D1=16408,
            symbol_info_tick=MagicMock(
                side_effect=[
                    SimpleNamespace(ask=0.0, bid=0.0, last=0.0),
                    SimpleNamespace(ask=1.12, bid=1.11, last=1.115),
                    None,
                    SimpleNamespace(ask=0.0, bid=0.0, last=0.0),
                ]
            ),
            symbol_info=MagicMock(
                side_effect=[
                    SimpleNamespace(ask=0.0, bid=0.0, last=0.0),
                    SimpleNamespace(ask=1.13, bid=0.0, last=0.0),
                    None,
                ]
            ),
            copy_rates_from_pos=MagicMock(side_effect=[[{"close": 1.10}], []]),
            order_calc_margin=MagicMock(side_effect=[110.0, 112.0, 113.0, -5.0, None]),
        )
        monkeypatch.setitem(sys.modules, "MetaTrader5", fake_mt5_cm)

        async def _run_sync(fn: Any, *_a: Any, **_kw: Any) -> Any:
            return fn()

        monkeypatch.setattr(client, "_run", _run_sync)
        cm_ok = await client.calc_margin("EURUSD", 0.1, action="buy", price=None)
        assert cm_ok["required_margin_usd"] == 110.0
        assert (await client.calc_margin("EURUSD", 0.1, action="buy", price=None))["required_margin_usd"] == 112.0
        assert (await client.calc_margin("EURUSD", 0.1, action="sell", price=None))["required_margin_usd"] == 113.0
        assert (await client.calc_margin("EURUSD", 0.1, action="buy", price=1.10))["required_margin_usd"] is not None
        assert (await client.calc_margin("EURUSD", 0.1, action="buy", price=None))["error"] is not None

        # When order_calc_margin returns None, falls back to spec (standard FX -> equity CFD rate/lev/fail -> unknown spec -> no price)
        cm_fx = await client.calc_margin("EURUSD", 0.1, action="sell", price=1.10)
        assert cm_fx["required_margin_usd"] is not None

        # Exception in MT5 _run -> fallback unknown spec & missing price
        monkeypatch.setattr(client, "_run", AsyncMock(side_effect=RuntimeError("cm fail")))
        assert "error" in await client.calc_margin("TOTALLY_UNKNOWN", 0.1, price=1.0)
        assert "error" in await client.calc_margin("EURUSD", 0.1, price=None)

        # Equity CFD branches: rate, leverage, fail-closed
        client.settings = {"trading": {"equity_cfd_margin_rate": 0.2}}
        assert (await client.calc_margin("AAPL.US", 1.0, price=100.0))["required_margin_usd"] is not None
        client.settings = {"trading": {"equity_cfd_leverage": 5.0}}
        assert (await client.calc_margin("AAPL.US", 1.0, price=100.0))["required_margin_usd"] is not None
        client.settings = {"trading": {}}
        assert "error" in await client.calc_margin("AAPL.US", 1.0, price=100.0)

        # get_spread: found (ask>bid vs fallback to spread*point) & None
        monkeypatch.setattr(client, "get_symbol_info", AsyncMock(return_value=None))
        assert "error" in await client.get_spread("EURUSD")
        monkeypatch.setattr(
            client,
            "get_symbol_info",
            AsyncMock(return_value={"bid": 1.1000, "ask": 1.1002, "spread": 20, "point": 0.00001}),
        )
        assert (await client.get_spread("EURUSD"))["spread_cost"] == pytest.approx(0.0002)
        monkeypatch.setattr(
            client,
            "get_symbol_info",
            AsyncMock(return_value={"bid": 0.0, "ask": 0.0, "spread": 20, "point": 0.00001}),
        )
        assert (await client.get_spread("EURUSD"))["spread_cost"] == pytest.approx(0.0002)

        # Non-dict settings on get_broker_utc_offset_seconds with cached _broker_utc_offset_seconds (market_data.py:212->216)
        monkeypatch.delattr(client, "get_broker_utc_offset_seconds", raising=False)
        non_dict_off: Any = "bad"
        client.settings = non_dict_off
        client._broker_utc_offset_seconds = 3600
        assert await client.get_broker_utc_offset_seconds() == 3600
        client.settings = {"trading": {"mt5": {"broker_utc_offset_hours": 0}}}
        client._broker_utc_offset_seconds = None

        # Tick poller & DOM helpers
        monkeypatch.delattr(client, "_resolve_timeframe", raising=False)
        assert client._timeframe_to_mt5("H1") == 16385
        client._timeframe_map = {}
        assert client._resolve_timeframe("H1") == 16385
        assert client._resolve_timeframe("H1") == 16385  # already populated cache hit (431->437)
        client._timeframe_map = {}
        monkeypatch.setattr(md_mod, "_build_timeframe_map", MagicMock(side_effect=RuntimeError("tf map err")))
        assert client._resolve_timeframe("H1") is None

        # start_tick_poller: already running, explicit args, normal start without event_bus/loop, stop_tick_poller with alive thread (312)
        fake_poller_thread: Any = SimpleNamespace(is_alive=lambda: True, join=MagicMock())
        client._tick_poller_thread = fake_poller_thread
        client.start_tick_poller()
        client.stop_tick_poller()
        fake_poller_thread.join.assert_called_once()

        with monkeypatch.context() as mp_tp:
            mp_tp.setattr(client, "_tick_poller_worker", lambda *_a: None)
            client.start_tick_poller(
                symbols=["EURUSD"],
                interval_seconds=0.2,
                event_bus=SimpleNamespace(),
                loop=SimpleNamespace(),
            )
            client.stop_tick_poller()

            mp_tp.setattr(eb_mod, "get_event_bus", MagicMock(side_effect=RuntimeError("no eb")))
            mp_tp.setattr(asyncio, "get_running_loop", MagicMock(side_effect=RuntimeError("no loop")))
            client.start_tick_poller(symbols=["EURUSD"], interval_seconds=None)
            client.stop_tick_poller()

        # fetch_ticks_sync & poll_ticks (non-list & list 346)
        monkeypatch.setattr(
            md_mod,
            "_get_last_tick",
            MagicMock(side_effect=[None, RuntimeError("t err"), SimpleNamespace(bid=1.1, ask=1.1002, last=1.1)]),
        )
        assert len(client._fetch_ticks_sync(["A", "B", "C"])) == 1
        assert await client._poll_ticks([]) == []
        monkeypatch.setattr(client, "_run", AsyncMock(return_value="not-a-list"))
        assert await client._poll_ticks(["EURUSD"]) == []
        monkeypatch.setattr(
            client, "_run", AsyncMock(return_value=[("EURUSD", SimpleNamespace(bid=1.1, ask=1.1002, last=1.1))])
        )
        assert len(await client._poll_ticks(["EURUSD"])) == 1

        # _tick_poller_worker direct execution (without real thread wait)
        class _StopAfterN:
            def __init__(self, n: int) -> None:
                self.n = n

            def is_set(self) -> bool:
                self.n -= 1
                return self.n < 0

            def wait(self, _iv: float) -> bool:
                return True

        class _SyncAndAsyncBus:
            def get_subscribers(self, _tp: Any) -> list[Any]:
                async def _async_h(_e: Any) -> None:
                    return None

                def _ok_sync(_e: Any) -> None:
                    return None

                def _bad_sync(_e: Any) -> None:
                    raise RuntimeError("sub err")

                return [
                    SimpleNamespace(handler=_async_h),
                    SimpleNamespace(handler=_ok_sync),
                    SimpleNamespace(handler=_bad_sync),
                ]

            def publish_threadsafe(self, *_a: Any, **_kw: Any) -> None:
                return None

        client._connected = False
        client._tick_poller_stop_event = _StopAfterN(1)
        client._tick_poller_worker(["EURUSD"], 0.01, None, None)  # covers market_data.py:552 too

        client._connected = True
        client._last_ticks.clear()
        monkeypatch.setattr(
            client,
            "_fetch_ticks_sync",
            MagicMock(
                side_effect=[
                    [
                        ("ZERO", SimpleNamespace(bid=0.0, ask=0.0, last=0.0)),
                        ("EURUSD", SimpleNamespace(bid=1.1, ask=1.1002, last=1.1)),
                        ("EURUSD", SimpleNamespace(bid=1.1, ask=1.1002, last=1.1)),
                        ("BAD", SimpleNamespace(bid="not_float", ask=1.0, last=1.0)),
                    ],
                    RuntimeError("loop err"),
                ]
            ),
        )
        client._tick_poller_stop_event = _StopAfterN(2)
        md_helpers.tick_poller_worker(client, ["ZERO", "EURUSD", "BAD"], 0.01, _SyncAndAsyncBus(), None)

        # Clean subscriber loop exit (395->371) & no event_bus branch (389->371)
        class _CleanBus:
            def get_subscribers(self, _tp: Any) -> list[Any]:
                def _ok_s(_e: Any) -> None:
                    return None

                return [SimpleNamespace(handler=_ok_s)]

        client._last_ticks.clear()
        monkeypatch.setattr(
            client,
            "_fetch_ticks_sync",
            MagicMock(
                side_effect=[
                    [("EURUSD", SimpleNamespace(bid=1.15, ask=1.1502, last=1.15))],
                    [("EURUSD", SimpleNamespace(bid=1.16, ask=1.1602, last=1.16))],
                ]
            ),
        )
        client._tick_poller_stop_event = _StopAfterN(1)
        md_helpers.tick_poller_worker(client, ["EURUSD"], 0.01, _CleanBus(), None)
        client._tick_poller_stop_event = _StopAfterN(1)
        md_helpers.tick_poller_worker(client, ["EURUSD"], 0.01, None, None)

        # Running event loop path in tick_poller_worker (367-368, 391)
        pub_bus: Any = SimpleNamespace(publish_threadsafe=MagicMock())
        running_loop: Any = SimpleNamespace(is_running=lambda: True)

        def _fake_rcts(coro: Any, _loop: Any) -> Any:
            coro.close()
            return SimpleNamespace(
                result=lambda timeout=5.5: [("EURUSD", SimpleNamespace(bid=1.2, ask=1.2002, last=1.2))]
            )

        with monkeypatch.context() as mp_rcts:
            mp_rcts.setattr(asyncio, "run_coroutine_threadsafe", _fake_rcts)
            client._tick_poller_stop_event = _StopAfterN(1)
            md_helpers.tick_poller_worker(client, ["EURUSD"], 0.01, pub_bus, running_loop)
        pub_bus.publish_threadsafe.assert_called_once()

        # Connected DOM helpers (415, 446, 455, 464)
        monkeypatch.setattr(client, "ensure_connected", AsyncMock(return_value=True))
        client._connected = True
        monkeypatch.setattr(
            client,
            "_run",
            AsyncMock(side_effect=[{"has_dom": False}, True, [{"price": 1.1}], True]),
        )
        assert await client.calculate_dom_vwap("EURUSD", "buy", 1.0) == {"has_dom": False}
        assert await client.market_book_add("EURUSD") is True
        assert await client.market_book_get("EURUSD") == [{"price": 1.1}]
        assert await client.market_book_release("EURUSD") is True
    finally:
        MT5Client.reset()
        BrokerTimeResolver.reset_cache()


# ---------------------------------------------------------------------------
# 2. MT5ExecutionComponent (incl. real db_session SQLite sync_positions_from_mt5)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mt5_execution_component_full_coverage(
    db_session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    MT5Client.reset()
    try:
        client = MT5Client(settings={"execution": {"max_spread_multiplier": {"EURUSD": 4.0}}})
        monkeypatch.setattr(asyncio, "sleep", AsyncMock())

        # _safe_broker_offset branches
        delattr_client: Any = SimpleNamespace()
        safe_offset_fn: Any = getattr(client, "_safe_broker_offset")
        assert await safe_offset_fn.__func__(delattr_client) == 0
        monkeypatch.setattr(client, "get_broker_utc_offset_seconds", lambda: False)
        assert await client._safe_broker_offset() == 0
        monkeypatch.setattr(client, "get_broker_utc_offset_seconds", lambda: "bad")
        assert await client._safe_broker_offset() == 0
        monkeypatch.setattr(client, "get_broker_utc_offset_seconds", AsyncMock(return_value=7200))
        assert await client._safe_broker_offset() == 7200
        monkeypatch.setattr(client, "get_broker_utc_offset_seconds", AsyncMock(side_effect=RuntimeError("err")))
        assert await client._safe_broker_offset() == 0

        # Disconnected returns across all execution methods
        monkeypatch.setattr(client, "ensure_connected", AsyncMock(return_value=False))
        assert (await client.place_order("EURUSD", "buy", 0.1))["success"] is False
        assert (await client.modify_position(1, 1.0, 1.2))["success"] is False
        assert (await client.close_position(1))["success"] is False
        assert await client.get_open_positions() == []
        assert await client.get_orders() == []
        assert (await client.cancel_order(1))["success"] is False
        assert await client.get_order_history(1) == []
        assert await client.get_deal_history(1) == []
        assert (await client.close_all_positions())["total"] == 0
        assert (await client.capture_chart_screenshot("EURUSD"))["success"] is False

        # Connected execution paths
        monkeypatch.setattr(client, "ensure_connected", AsyncMock(return_value=True))
        monkeypatch.setattr(client, "get_broker_utc_offset_seconds", AsyncMock(return_value=0))

        # place_order: begin_action raises, timeout with heuristic position & order fallback, recon error, ambiguous
        client.pending_action_manager = SimpleNamespace(
            begin_action=MagicMock(side_effect=RuntimeError("pam boom")),
            mark_unconfirmed=MagicMock(),
            mark_ambiguous=MagicMock(),
            commit_action=MagicMock(),
            fail_action=MagicMock(),
        )
        monkeypatch.setattr(client, "_run", AsyncMock(side_effect=TimeoutError("place to")))
        now_dt = datetime.now(timezone.utc)
        monkeypatch.setattr(
            client,
            "get_open_positions",
            AsyncMock(
                side_effect=[
                    [{"ticket": 501, "direction": "buy", "volume": 0.1, "time": now_dt, "price_open": 1.1}],
                    [],
                    RuntimeError("recon boom"),
                ]
            ),
        )
        monkeypatch.setattr(
            client,
            "get_orders",
            AsyncMock(
                side_effect=[
                    [],
                    [{"ticket": 502, "direction": "sell", "volume": 0.1, "time": now_dt, "price_open": 1.1}],
                ]
            ),
        )
        assert (await client.place_order("EURUSD", "buy", 0.1))["ticket"] == 501
        assert (await client.place_order("EURUSD", "sell", 0.1))["ticket"] == 502
        assert (await client.place_order("EURUSD", "buy", 0.1))["status"] == "AMBIGUOUS_RECONCILE_REQUIRED"

        # place_order timeout with valid pending_action_manager & nonce reconciliation (non-match -> match + unconfirmed)
        from monika.infrastructure.storage.pending_action import PendingActionManager

        pam = PendingActionManager()
        client.pending_action_manager = pam
        captured_nonces: list[str] = []
        orig_begin = pam.begin_action

        def _cap_begin(*a: Any, **kw: Any) -> Any:
            act = orig_begin(*a, **kw)
            captured_nonces.append(act.nonce[:16])
            return act

        monkeypatch.setattr(pam, "begin_action", _cap_begin)
        monkeypatch.setattr(
            client,
            "get_open_positions",
            AsyncMock(
                side_effect=[
                    [{"ticket": 601, "comment": "other"}],
                    [],
                ]
            ),
        )
        # Non-matching -> ambiguous
        monkeypatch.setattr(client, "get_orders", AsyncMock(return_value=[]))
        amb_res = await client.place_order("EURUSD", "buy", 0.1, max_spread_multiplier=5.0)
        assert amb_res["status"] == "AMBIGUOUS_RECONCILE_REQUIRED"

        # Dynamic nonce match on open position after skipping mismatched comment (133->134, 135-151, 139->143)
        async def _dyn_positions(_sym: str | None = None) -> list[dict[str, Any]]:
            return [
                {"ticket": 600, "comment": "unrelated"},
                {"ticket": 602, "comment": f"tag m:{captured_nonces[-1]}", "price_open": 1.1},
            ]

        monkeypatch.setattr(client, "get_open_positions", _dyn_positions)
        rec_nonce_res = await client.place_order("EURUSD", "buy", 0.1)
        assert rec_nonce_res["ticket"] == 602 and rec_nonce_res["recovered_from_timeout"] is True

        async def _dyn_positions_clear_pam(_sym: str | None = None) -> list[dict[str, Any]]:
            client.pending_action_manager = None
            return [{"ticket": 603, "comment": f"tag m:{captured_nonces[-1]}", "price_open": 1.1}]

        monkeypatch.setattr(client, "get_open_positions", _dyn_positions_clear_pam)
        assert (await client.place_order("EURUSD", "buy", 0.1))["ticket"] == 603

        # Timeout heuristic when pending_act truthy with empty nonce (expected_marker == ""): covers 170, 196
        client.pending_action_manager = SimpleNamespace(
            begin_action=lambda **_kw: SimpleNamespace(client_order_id="cid_h", nonce=""),
            mark_unconfirmed=MagicMock(),
            mark_ambiguous=MagicMock(),
            commit_action=MagicMock(),
        )
        monkeypatch.setattr(
            client,
            "get_open_positions",
            AsyncMock(
                side_effect=[
                    [{"ticket": 705, "direction": "buy", "volume": 0.1, "time": now_dt, "price_open": 1.1}],
                    [],
                ]
            ),
        )
        monkeypatch.setattr(
            client,
            "get_orders",
            AsyncMock(
                side_effect=[
                    [],
                    [{"ticket": 706, "direction": "buy", "volume": 0.1, "time": now_dt, "price_open": 1.1}],
                ]
            ),
        )
        assert (await client.place_order("EURUSD", "buy", 0.1))["ticket"] == 705
        assert (await client.place_order("EURUSD", "buy", 0.1))["ticket"] == 706

        # Timeout heuristic when pending_action_manager is None (expected_marker == ""): covers 161->154, 183->210, 187->183
        client.pending_action_manager = None
        monkeypatch.setattr(
            client,
            "get_open_positions",
            AsyncMock(
                side_effect=[
                    [
                        {"ticket": 701, "direction": "buy", "volume": 9.9, "time": now_dt, "price_open": 1.1},
                        {"ticket": 702, "direction": "buy", "volume": 0.1, "time": now_dt, "price_open": 1.1},
                    ],
                    [],
                    [],
                ]
            ),
        )
        monkeypatch.setattr(
            client,
            "get_orders",
            AsyncMock(
                side_effect=[
                    [],
                    [
                        {"ticket": 703, "direction": "buy", "volume": 9.9, "time": now_dt, "price_open": 1.1},
                        {"ticket": 704, "direction": "buy", "volume": 0.1, "time": now_dt, "price_open": 1.1},
                    ],
                    [],
                ]
            ),
        )
        assert (await client.place_order("EURUSD", "buy", 0.1))["ticket"] == 702
        assert (await client.place_order("EURUSD", "buy", 0.1))["ticket"] == 704
        assert (await client.place_order("EURUSD", "buy", 0.1))["status"] == "AMBIGUOUS_RECONCILE_REQUIRED"

        # General exception in place_order: with pending_action_manager active vs None (222->226)
        monkeypatch.setattr(client, "_run", AsyncMock(side_effect=ValueError("bad arg")))
        client.pending_action_manager = pam
        with pytest.raises(ValueError, match="bad arg"):
            await client.place_order("EURUSD", "buy", 0.1)
        client.pending_action_manager = None
        with pytest.raises(ValueError, match="bad arg"):
            await client.place_order("EURUSD", "buy", 0.1)

        # Result success / AMBIGUOUS_RECONCILE_REQUIRED / normal failure WITH & WITHOUT pending_action_manager (230, 245)
        client.pending_action_manager = pam
        monkeypatch.setattr(client, "_run", AsyncMock(return_value={"success": True, "ticket": 710, "price": 1.1}))
        assert (await client.place_order("EURUSD", "buy", 0.1))["ticket"] == 710
        monkeypatch.setattr(client, "_run", AsyncMock(return_value={"success": False, "error": "rej"}))
        assert (await client.place_order("EURUSD", "buy", 0.1))["success"] is False

        monkeypatch.setattr(
            client,
            "_run",
            AsyncMock(return_value={"success": False, "status": "AMBIGUOUS_RECONCILE_REQUIRED", "error": "amb"}),
        )
        assert (await client.place_order("EURUSD", "buy", 0.1))["status"] == "AMBIGUOUS_RECONCILE_REQUIRED"
        client.pending_action_manager = None
        monkeypatch.setattr(client, "_run", AsyncMock(return_value={"success": True, "ticket": 700, "price": 1.1}))
        assert (await client.place_order("EURUSD", "buy", 0.1))["ticket"] == 700
        monkeypatch.setattr(client, "_run", AsyncMock(return_value={"success": False, "error": "rej"}))
        assert (await client.place_order("EURUSD", "buy", 0.1))["success"] is False

        # modify_position, modify_order, close_position branches WITH & WITHOUT pending_action_manager
        client.pending_action_manager = SimpleNamespace(
            begin_action=MagicMock(side_effect=RuntimeError("pam err")),
            mark_unconfirmed=MagicMock(),
            commit_action=MagicMock(),
            fail_action=MagicMock(),
        )
        assert (await client.modify_position("bad", 1.0, 1.2))["success"] is False
        monkeypatch.setattr(client, "_run", AsyncMock(side_effect=TimeoutError("mod to")))
        assert (await client.modify_position(10, 1.0, 1.2))["retcode"] == -999
        monkeypatch.setattr(client, "_run", AsyncMock(return_value={"success": False, "error": "mod err"}))
        assert (await client.modify_order(10, 1.0, 1.2))["success"] is False
        client.pending_action_manager = pam
        monkeypatch.setattr(client, "_run", AsyncMock(side_effect=TimeoutError("mod to2")))
        assert (await client.modify_position(10, 1.0, 1.2))["retcode"] == -999
        monkeypatch.setattr(client, "_run", AsyncMock(return_value={"success": False, "error": "mod fail"}))
        assert (await client.modify_position(10, 1.0, 1.2))["success"] is False
        monkeypatch.setattr(client, "_run", AsyncMock(return_value={"success": True}))
        assert (await client.modify_position(10, 1.0, 1.2))["success"] is True
        client.pending_action_manager = None
        monkeypatch.setattr(client, "_run", AsyncMock(side_effect=TimeoutError("mod to3")))
        assert (await client.modify_position(10, 1.0, 1.2))["retcode"] == -999
        monkeypatch.setattr(client, "_run", AsyncMock(return_value={"success": True}))
        assert (await client.modify_position(10, 1.0, 1.2))["success"] is True
        monkeypatch.setattr(client, "_run", AsyncMock(return_value={"success": False, "error": "mod fail2"}))
        assert (await client.modify_position(10, 1.0, 1.2))["success"] is False

        # close_position branches (invalid ticket, pam error, marker already in comment 327->333, timeout/success/fail with & without pam)
        assert (await client.close_position("bad"))["success"] is False
        client.pending_action_manager = SimpleNamespace(begin_action=MagicMock(side_effect=RuntimeError("pam err")))
        monkeypatch.setattr(client, "_run", AsyncMock(side_effect=TimeoutError("close to")))
        assert (await client.close_position(10, comment=""))["retcode"] == -999
        client.pending_action_manager = pam
        monkeypatch.setattr(client, "_run", AsyncMock(side_effect=TimeoutError("close to2")))
        assert (await client.close_position(10, comment=""))["retcode"] == -999
        monkeypatch.setattr(client, "_run", AsyncMock(return_value={"success": False, "error": "close err"}))
        assert (await client.close_position(10, lots=0.05))["success"] is False
        monkeypatch.setattr(client, "_run", AsyncMock(return_value={"success": True, "price": 1.1, "profit": 5.0}))
        assert (await client.close_position(10))["success"] is True
        with monkeypatch.context() as mp_marker:
            mp_marker.setattr(
                pam,
                "begin_action",
                lambda **_kw: SimpleNamespace(client_order_id="cid_fixed", nonce="fixednonce123456"),
            )
            assert (await client.close_position(10, comment="m:fixednonce123456"))["success"] is True
        client.pending_action_manager = None
        monkeypatch.setattr(client, "_run", AsyncMock(return_value={"success": True, "price": 1.1, "profit": 5.0}))
        assert (await client.close_position(10))["success"] is True
        monkeypatch.setattr(client, "_run", AsyncMock(return_value={"success": False, "error": "close fail2"}))
        assert (await client.close_position(10))["success"] is False

        # get_open_positions, get_orders (lines 371-373), cancel_order, cancel_all_pending_orders, history, close_all/emergency/kill_switch
        monkeypatch.delattr(client, "get_open_positions", raising=False)
        monkeypatch.delattr(client, "get_orders", raising=False)
        monkeypatch.setattr(client, "_run", AsyncMock(return_value=[{"ticket": 1}]))
        assert await client.get_open_positions("EURUSD") == [{"ticket": 1}]
        assert await client.get_orders("EURUSD") == [{"ticket": 1}]
        assert (await client.cancel_order("bad"))["success"] is False
        monkeypatch.setattr(client, "_run", AsyncMock(return_value={"success": True}))
        assert (await client.cancel_order(1))["success"] is True

        monkeypatch.setattr(client, "get_orders", AsyncMock(return_value=[{"ticket": 1}, {"ticket": 2}, {}]))
        monkeypatch.setattr(
            client, "cancel_order", AsyncMock(side_effect=[{"success": True}, {"success": False, "error": "err"}])
        )
        canc_all = await client.cancel_all_pending_orders("EURUSD")
        assert canc_all == {"total": 3, "canceled": 1, "failed": 1, "errors": ["err"]}

        bad_ticket_arg: Any = "bad"
        assert await client.get_order_history(None) == []
        assert await client.get_order_history(bad_ticket_arg) == []
        monkeypatch.setattr(client, "_run", AsyncMock(return_value=["oh"]))
        assert await client.get_order_history(12) == ["oh"]

        assert await client.get_deal_history(None) == []
        assert await client.get_deal_history(bad_ticket_arg) == []
        monkeypatch.setattr(client, "_run", AsyncMock(return_value=["dh"]))
        assert await client.get_deal_history(position=12) == ["dh"]

        monkeypatch.setattr(client, "_run", AsyncMock(return_value=[{"ticket": 1}, {"ticket": 2}]))
        monkeypatch.setattr(
            client,
            "close_position",
            AsyncMock(side_effect=[{"success": True}, {"success": False, "error": "fail"}]),
        )
        monkeypatch.setattr(client, "disconnect", AsyncMock())
        ks_res = await client.kill_switch()
        assert ks_res == {"closed": 1, "failed": 1, "total": 2}
        monkeypatch.setattr(
            client, "close_all_positions", AsyncMock(return_value={"closed": 0, "failed": 0, "total": 0})
        )
        assert (await client.emergency_close_all())["total"] == 0

        # capture_chart_screenshot & get_chart_objects
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(client, "_timeframe_to_mt5", lambda _tf: 16385)
        monkeypatch.setattr(client, "_run", AsyncMock(return_value={"success": True}))
        assert (await client.capture_chart_screenshot("EURUSD"))["success"] is True
        assert (await client.capture_chart_screenshot("EURUSD", filepath=str(tmp_path / "shot.png")))["success"] is True

        monkeypatch.setattr(hb_mod.HeartbeatManager, "get_common_path", lambda _self: None)
        assert client.get_chart_objects("EURUSD")["status"] == "unavailable"
        monkeypatch.setattr(hb_mod.HeartbeatManager, "get_common_path", lambda _self: str(tmp_path))
        assert client.get_chart_objects("EURUSD")["status"] == "not_found"
        (tmp_path / "chart_objects_EURUSD.json").write_text(json.dumps({"objects": [{"id": 1}]}), encoding="utf-8")
        assert client.get_chart_objects("EURUSD")["status"] == "success"
        (tmp_path / "chart_objects_EURUSD.json").write_text("{bad json", encoding="utf-8")
        assert client.get_chart_objects("EURUSD")["status"] == "error"

        # sync_positions_from_mt5 with real db_session SQLite
        # Create existing positions:
        #  - ticket 1001: live partial close to 0.0 -> closed
        #  - ticket 1002: paper position -> skipped
        #  - ticket 1003: closed in MT5, has PaperTradeRecord with valid stop_loss -> sl_hit
        #  - ticket 1004: closed in MT5, has PaperTradeRecord with invalid_initial_stop -> tp_hit & invalid_initial_stop
        #  - ticket 1005: closed in MT5, deals empty, no analysis_id -> skipped PaperTradeRecord
        #  - ticket 1006: closed in MT5, analysis_id=999999 raises in PaperTradeRecord sync (no wait, query returns None; force exception)
        p_partial = Position(
            mt5_ticket=1001,
            symbol="EURUSD",
            direction="buy",
            volume=0.20,
            entry_price=1.10,
            status="open",
            is_paper=False,
        )
        p_paper = Position(
            mt5_ticket=1002,
            symbol="EURUSD",
            direction="buy",
            volume=0.10,
            entry_price=1.10,
            status="open",
            is_paper=True,
        )
        pt_sl = PaperTradeRecord(
            symbol="NZDUSD",
            direction="buy",
            entry_price=1.1000,
            stop_loss=1.0950,
            take_profit=1.1100,
            initial_stop_loss=1.0950,
            initial_risk_pct=1.0,
            status="open",
            opened_at=now_dt - timedelta(hours=2),
        )
        pt_bad = PaperTradeRecord(
            symbol="GBPUSD",
            direction="buy",
            entry_price=1.2000,
            stop_loss=1.2500,  # wrong side stop for buy -> compute_risk_anchored_pnl_pct returns None
            take_profit=1.2100,
            status="open",
            opened_at=now_dt - timedelta(hours=1),
        )
        db_session.add_all([p_partial, p_paper, pt_sl, pt_bad])
        await db_session.flush()

        p_closed_sl = Position(
            mt5_ticket=1003,
            analysis_id=101,
            symbol="NZDUSD",
            direction="buy",
            volume=0.10,
            entry_price=1.10,
            status="open",
            is_paper=False,
        )
        pt_sl.analysis_id = 101
        p_closed_tp = Position(
            mt5_ticket=1004,
            analysis_id=102,
            symbol="GBPUSD",
            direction="buy",
            volume=0.10,
            entry_price=1.20,
            status="open",
            is_paper=False,
        )
        pt_bad.analysis_id = 102
        p_closed_no_aid = Position(
            mt5_ticket=1005,
            symbol="USDJPY",
            direction="sell",
            volume=0.10,
            entry_price=150.0,
            status="open",
            is_paper=False,
        )
        p_closed_ea = Position(
            mt5_ticket=1006,
            analysis_id=103,
            symbol="XAUUSD",
            direction="buy",
            volume=0.10,
            entry_price=2300.0,
            status="open",
            is_paper=False,
        )
        p_unchanged = Position(
            mt5_ticket=1008,
            symbol="NZDJPY",
            direction="buy",
            volume=0.10,
            entry_price=90.0,
            status="open",
            is_paper=False,
        )
        p_part2 = Position(
            mt5_ticket=1009,
            symbol="EURCHF",
            direction="sell",
            volume=0.20,
            entry_price=0.95,
            status="open",
            is_paper=False,
        )
        pt_ea_no_open = PaperTradeRecord(
            symbol="XAUUSD",
            direction="buy",
            entry_price=2300.0,
            stop_loss=2290.0,
            take_profit=2320.0,
            analysis_id=103,
            status="open",
            opened_at=None,
        )
        db_session.add_all(
            [p_closed_sl, p_closed_tp, p_closed_no_aid, p_closed_ea, p_unchanged, p_part2, pt_ea_no_open]
        )
        await db_session.commit()

        monkeypatch.setattr(
            client,
            "get_open_positions",
            AsyncMock(
                return_value=[
                    {"ticket": 1001, "symbol": "EURUSD", "type": 0, "volume": 0.0, "price_open": 1.10, "time": now_dt},
                    {"ticket": 1008, "symbol": "NZDJPY", "type": 0, "volume": 0.10, "price_open": 90.0, "time": now_dt},
                    {"ticket": 1009, "symbol": "EURCHF", "type": 1, "volume": 0.05, "price_open": 0.95, "time": now_dt},
                    {"ticket": 2001, "symbol": "AUDUSD", "type": 1, "volume": 0.1, "price_open": 0.65, "time": now_dt},
                ]
            ),
        )
        monkeypatch.setattr(client, "get_orders", AsyncMock(return_value=[{"ticket": 3001}]))

        async def _fake_deals(_fn: Any, ticket: int) -> list[Any]:
            if ticket == 1003:
                return [SimpleNamespace(profit=-50.0, reason=4, price=1.0950)]
            if ticket == 1004:
                return [SimpleNamespace(profit=100.0, reason=5, price=1.2100)]
            if ticket == 1006:
                return [SimpleNamespace(profit=10.0, reason=3, price=None)]
            return []

        monkeypatch.setattr(client, "_run", _fake_deals)
        sync_out = await client.sync_positions_from_mt5(db_session)
        assert sync_out["synced"] == 1
        assert sync_out["closed_in_db"] == 4

        # Verify DB state updated for PaperTradeRecord
        refreshed_pt = (
            await db_session.execute(select(PaperTradeRecord).where(PaperTradeRecord.id == pt_sl.id))
        ).scalar_one()
        assert refreshed_pt.exit_reason == "sl_hit"
        assert refreshed_pt.accounting_status == "ok"
        refreshed_bad = (
            await db_session.execute(select(PaperTradeRecord).where(PaperTradeRecord.id == pt_bad.id))
        ).scalar_one()
        assert refreshed_bad.exit_reason == "tp_hit"
        assert refreshed_bad.accounting_status == "invalid_initial_stop"

        # Cover PaperTradeRecord sync exception branch (lines 664-665)
        p_err = Position(
            mt5_ticket=1007,
            analysis_id=104,
            symbol="CADJPY",
            direction="buy",
            volume=0.10,
            entry_price=110.0,
            status="open",
        )
        db_session.add(p_err)
        await db_session.commit()
        monkeypatch.setattr(client, "get_open_positions", AsyncMock(return_value=[]))
        monkeypatch.setattr(client, "get_orders", AsyncMock(return_value=[]))
        orig_execute = db_session.execute

        async def _flaky_exec(stmt: Any, *a: Any, **kw: Any) -> Any:
            if "paper_trade_records" in str(stmt):
                raise RuntimeError("pt query boom")
            return await orig_execute(stmt, *a, **kw)

        monkeypatch.setattr(db_session, "execute", _flaky_exec)
        sync_err_out = await client.sync_positions_from_mt5(db_session)
        assert sync_err_out["closed_in_db"] == 4

        # Synthetic sync covering pt_record is None (618->667) & opened_at is None (662->667)
        db_pos_no_pt = SimpleNamespace(
            id=1, mt5_ticket=8888, analysis_id=999999, is_paper=False, status="open", closed_at=None, pnl=0.0
        )
        db_pos_no_open = SimpleNamespace(
            id=2, mt5_ticket=8889, analysis_id=888, is_paper=False, status="open", closed_at=None, pnl=0.0
        )
        pt_no_open = SimpleNamespace(
            direction="buy",
            entry_price=1.10,
            stop_loss=1.095,
            take_profit=1.11,
            initial_stop_loss=None,
            initial_risk_pct=None,
            risk_pct=1.0,
            opened_at=None,
            status="open",
            closed_at=None,
            exit_price=None,
            exit_reason=None,
            pnl_pct=None,
            accounting_status=None,
            holding_hours=None,
        )
        monkeypatch.setattr(
            client, "_run", AsyncMock(return_value=[SimpleNamespace(profit=5.0, reason=6, price=1.105)])
        )
        synth_calls = 0

        async def _synth_exec(_stmt: Any) -> Any:
            nonlocal synth_calls
            synth_calls += 1
            if synth_calls == 1:
                return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: [db_pos_no_pt, db_pos_no_open]))
            if synth_calls == 2:
                return SimpleNamespace(scalar_one_or_none=lambda: None)
            return SimpleNamespace(scalar_one_or_none=lambda: pt_no_open)

        synth_sess: Any = SimpleNamespace(execute=_synth_exec, commit=AsyncMock())
        synth_out = await client.sync_positions_from_mt5(synth_sess)
        assert synth_out["closed_in_db"] == 2
        assert pt_no_open.exit_reason == "broker_close"
        assert pt_no_open.holding_hours is None
    finally:
        MT5Client.reset()
        BrokerTimeResolver.reset_cache()
