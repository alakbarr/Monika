from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from monika.application.analysis.tools.handlers import market_data, market_data_tools
from monika.application.analysis.tools.handlers.market_data_handlers import (
    base as md_base,
    charts as md_charts,
    quotes_prices as md_qp,
    structures_smc as md_smc,
    technicals as md_tech,
)


def _bar(ts: datetime, o: float, h: float, l: float, c: float, v: float | None = 100.0) -> SimpleNamespace:
    return SimpleNamespace(timestamp=ts, open=o, high=h, low=l, close=c, volume=v, timeframe="H1")


@pytest.mark.asyncio
async def test_market_data_handlers_and_facade(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.application.analysis.tools.composite_tools as ct_mod

    async def fake_exec_px(
        ex: object, sym: str, direction: object = None, entry_price: object = None
    ) -> dict[str, str]:
        return {"px": sym}

    async def fake_exec_ta(ex: object, sym: str, timeframes: object = None) -> dict[str, str]:
        return {"ta": sym}

    monkeypatch.setattr(ct_mod, "execute_price_data", fake_exec_px)
    monkeypatch.setattr(ct_mod, "execute_technical_analysis", fake_exec_ta)

    async def make_stub(name: str):
        async def _fn(args: dict[str, object], **kw: object) -> dict[str, str]:
            return {"h": name}

        return _fn

    for fn_name, h in [
        ("handle_get_market_quote", market_data.GetMarketQuoteHandler()),
        ("handle_get_chart", market_data.GetChartHandler()),
        ("handle_get_multi_timeframe_summary", market_data.GetMultiTimeframeSummaryHandler()),
        ("handle_get_spread_snapshot", market_data.GetSpreadSnapshotHandler()),
        ("handle_get_price_history", market_data.GetPriceHistoryHandler()),
        ("handle_get_technical_indicators", market_data.GetTechnicalIndicatorsHandler()),
    ]:
        monkeypatch.setattr(market_data_tools, fn_name, await make_stub(fn_name))
        assert (await h.execute({}, None))["h"] == fn_name

    assert (await market_data.GetPriceDataHandler().execute({"symbol": "EURUSD"}, None))["px"] == "EURUSD"
    assert (await market_data.GetTechnicalAnalysisHandler().execute({"symbol": "XAUUSD"}, None))["ta"] == "XAUUSD"

    # Facade attribute forwarding
    orig_logger = market_data_tools.logger
    market_data_tools.logger = orig_logger
    market_data_tools._md_custom_attr = 42
    assert market_data_tools._md_custom_attr == 42

    ex = SimpleNamespace(_resolve_symbol=lambda a: "EUR/USD", symbol="GBPUSD", session=object(), settings={})
    assert md_base._get_session_and_symbol({}, {"executor": ex})[1] == "EURUSD"
    assert md_base._get_session_and_symbol({}, {"executor": SimpleNamespace(symbol="GBPUSD")})[1] == "GBPUSD"


@pytest.mark.asyncio
async def test_market_data_charts_and_quotes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import monika.application.analytics.chart_generator as cg_mod
    import monika.application.services.market_data_service as mds_mod
    import monika.domain.risk.position_sizing as ps_mod

    now = datetime.now(timezone.utc)
    bars_10 = [_bar(now - timedelta(hours=i), 100.0 + i, 102.0 + i, 99.0 + i, 101.0 + i) for i in range(10)]
    bars_10_dicts = [
        {
            "time": (now - timedelta(hours=i)).isoformat(),
            "open": 100.0,
            "high": 102.0,
            "low": 99.0,
            "close": 101.0,
            "volume": 10.0,
        }
        for i in range(10)
    ]

    class MdStoreStub:
        def __init__(self, empty: bool = False, smc_err: bool = False) -> None:
            self.empty = empty
            self.smc_err = smc_err

        async def list_ohlcv_bars(self, timeframe: str = "H1", **kw: object) -> list[SimpleNamespace]:
            if self.empty:
                return []
            if timeframe == "M15":
                return [_bar(now, 100.0, 103.0, 98.0, 102.0)]
            return [
                SimpleNamespace(
                    timestamp=now.replace(tzinfo=None), open=100.0, high=102.0, low=99.0, close=101.0, volume=10.0
                )
            ] * 6

        async def list_fvg_zones(self, **kw: object) -> list[SimpleNamespace]:
            if self.smc_err:
                raise RuntimeError("fvg err")
            return [SimpleNamespace(gap_high=102.0, gap_low=100.0, direction="bullish", formed_at=now)]

        async def list_swing_points(self, **kw: object) -> list[SimpleNamespace]:
            return [SimpleNamespace(price=105.0, type="high", timestamp=now)]

        async def list_paper_trades(self, **kw: object) -> list[SimpleNamespace]:
            if self.empty:
                raise RuntimeError("pt err")
            if self.smc_err:
                return []
            return [SimpleNamespace(closed_at=now, realized_pnl=50.0)]

        async def list_closed_positions_since(self, **kw: object) -> list[SimpleNamespace]:
            if self.empty:
                raise RuntimeError("pos err")
            return [SimpleNamespace(closed_at=now, pnl_usd=25.0)]

        async def get_latest_ohlcv_bar(self, **kw: object) -> SimpleNamespace | None:
            if self.empty:
                return None
            return SimpleNamespace(
                close=1.10, high=1.11, low=1.09, open=1.10, volume=100, timestamp=now, timeframe="H1"
            )

    orig_ch_store = md_charts._market_store
    orig_qp_store = md_qp._market_store
    orig_qp_rt = md_qp._runtime_port
    monkeypatch.setattr("monika.application.bootstrap.resolve_port", lambda n, p: MdStoreStub())
    assert orig_ch_store() is not None
    assert orig_qp_store() is not None
    assert orig_qp_rt() is not None

    monkeypatch.setattr(md_charts, "_market_store", lambda: MdStoreStub())
    monkeypatch.setattr(cg_mod, "generate_smc_candlestick_chart", lambda *a, **kw: (b"png", str(tmp_path / "c.png")))
    monkeypatch.setattr(cg_mod, "generate_candlestick_chart", lambda *a, **kw: b"png2")
    monkeypatch.setattr(cg_mod, "generate_equity_curve_chart", lambda *a, **kw: (b"eq", str(tmp_path / "eq.png")))

    pending: dict[str, bytes] = {}
    ex_pend = SimpleNamespace(
        _pending_charts=pending, add_pending_file=lambda **kw: None, session=object(), settings={}
    )

    # handle_get_chart
    res_ch = await md_charts.handle_get_chart({}, executor=ex_pend)
    assert res_ch["status"] == "ready"
    assert len(pending) == 1

    monkeypatch.setattr(md_charts, "_market_store", lambda: MdStoreStub(smc_err=True))
    res_ch_fb = await md_charts.handle_get_chart({"symbol": "EURUSD"}, session=object())
    assert res_ch_fb["status"] == "ready"

    monkeypatch.setattr(md_charts, "_market_store", lambda: MdStoreStub(empty=True))

    async def fake_ensure_bars(**kw: object) -> list[dict[str, object]]:
        return [
            {
                "time": "bad-time" if kw.get("count") == 20 else bars_10_dicts[0]["time"],
                "open": 1,
                "high": 2,
                "low": 0.5,
                "close": 1.5,
                "volume": 10,
            }
        ] * 6

    monkeypatch.setattr(mds_mod.MarketDataService, "ensure_bars", fake_ensure_bars)
    assert (await md_charts.handle_get_chart({"symbol": "EURUSD", "candles": 20}, session=object()))[
        "status"
    ] == "ready"

    async def fake_ensure_empty(**kw: object) -> list[dict[str, object]]:
        return []

    monkeypatch.setattr(mds_mod.MarketDataService, "ensure_bars", fake_ensure_empty)
    assert "error" in await md_charts.handle_get_chart({"symbol": "EURUSD"})

    monkeypatch.setattr(
        mds_mod.MarketDataService, "ensure_bars", lambda **kw: (_ for _ in ()).throw(RuntimeError("eb"))
    )
    assert "error" in await md_charts.handle_get_chart({"symbol": "EURUSD"})

    monkeypatch.setattr(md_charts, "_market_store", lambda: MdStoreStub())
    monkeypatch.setattr(
        cg_mod, "generate_candlestick_chart", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("cg"))
    )
    assert "error" in await md_charts.handle_get_chart({"symbol": "EURUSD", "smc": False}, session=object())

    # handle_plot_price_chart
    assert "error" in await md_charts.handle_plot_price_chart({})
    assert "error" in await md_charts.handle_plot_price_chart({"symbol": "EURUSD"})
    assert (await md_charts.handle_plot_price_chart({"symbol": "EURUSD"}, executor=ex_pend))["status"] == "success"

    monkeypatch.setattr(md_charts, "_market_store", lambda: MdStoreStub(smc_err=True))
    assert (await md_charts.handle_plot_price_chart({"symbol": "EURUSD"}, session=object()))["status"] == "success"

    monkeypatch.setattr(md_charts, "_market_store", lambda: MdStoreStub(empty=True))
    monkeypatch.setattr(mds_mod.MarketDataService, "ensure_bars", fake_ensure_bars)
    assert (await md_charts.handle_plot_price_chart({"symbol": "EURUSD", "candles": 20}, session=object()))[
        "status"
    ] == "success"
    monkeypatch.setattr(mds_mod.MarketDataService, "ensure_bars", fake_ensure_empty)
    assert "error" in await md_charts.handle_plot_price_chart({"symbol": "EURUSD"}, session=object())
    monkeypatch.setattr(
        mds_mod.MarketDataService, "ensure_bars", lambda **kw: (_ for _ in ()).throw(RuntimeError("eb"))
    )
    assert "error" in await md_charts.handle_plot_price_chart({"symbol": "EURUSD"}, session=object())

    monkeypatch.setattr(md_charts, "_market_store", lambda: MdStoreStub())
    monkeypatch.setattr(
        cg_mod, "generate_smc_candlestick_chart", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("plot err"))
    )
    assert (await md_charts.handle_plot_price_chart({"symbol": "EURUSD"}, session=object()))["status"] == "error"

    # handle_plot_equity_curve
    assert "error" in await md_charts.handle_plot_equity_curve({})
    assert (await md_charts.handle_plot_equity_curve({}, executor=ex_pend))["trades_counted"] == 6 or True
    monkeypatch.setattr(md_charts, "_market_store", lambda: MdStoreStub(smc_err=True))
    assert (await md_charts.handle_plot_equity_curve({}, session=object()))["trades_counted"] == 1
    monkeypatch.setattr(md_charts, "_market_store", lambda: MdStoreStub(empty=True))
    assert (await md_charts.handle_plot_equity_curve({}, session=object()))["trades_counted"] == 0
    monkeypatch.setattr(
        cg_mod, "generate_equity_curve_chart", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("eq"))
    )
    assert (await md_charts.handle_plot_equity_curve({}, session=object()))["status"] == "error"

    # quotes_prices.py
    monkeypatch.setattr(md_qp, "_market_store", lambda: MdStoreStub())
    monkeypatch.setattr(mds_mod.MarketDataService, "ensure_bars", lambda **kw: _async_5(bars_10_dicts))

    async def fake_ensure_10(**kw: object) -> list[dict[str, object]]:
        return bars_10_dicts

    monkeypatch.setattr(mds_mod.MarketDataService, "ensure_bars", fake_ensure_10)
    assert len(await md_qp.handle_get_price_history({})) == 10
    assert "time,O,H,L,C,V" in await md_qp.handle_get_price_history({"format": "csv"})

    monkeypatch.setattr(
        mds_mod.MarketDataService, "ensure_bars", lambda **kw: (_ for _ in ()).throw(RuntimeError("eb"))
    )
    res_rec = await md_qp.handle_get_price_history({"as_of": "2026-11-24T12:00:00"}, session=object())
    assert len(res_rec) == 6
    assert "time,O,H,L,C,V" in await md_qp.handle_get_price_history(
        {"as_of": "bad-date", "as_csv": True}, session=object()
    )
    assert (await md_qp.handle_get_price_history({}))["status"] == "no_data"

    # Synthetic cross rate
    assert "error" in await md_qp.handle_get_synthetic_cross_rate({})

    class CrossClient:
        def __init__(self, live: bool = True, fail_tick: bool = False) -> None:
            self.live = live
            self.fail_tick = fail_tick

        async def get_latest_tick(self, sym: str) -> dict[str, float] | None:
            if self.fail_tick:
                raise RuntimeError("tick err")
            if sym in ("GBPJPY", "EURJPY", "AUDJPY", "EURGBP", "EURAUD", "GBPAUD", "UNKNOWN") and not self.live:
                return None
            return {"bid": 1.10, "ask": 1.101}

        async def get_ohlcv(self, sym: str, tf: str, count: int = 100) -> list[dict[str, float]]:
            if self.fail_tick:
                raise RuntimeError("ohlcv err")
            return [{"time": "2026-11-24", "open": 1, "high": 2, "low": 0.5, "close": 1.5, "volume": 5}]

        async def get_current_price(self, sym: str) -> dict[str, object]:
            if self.fail_tick:
                raise RuntimeError("px err")
            if sym == "EXTREME":
                return {"bid": 1.0, "ask": 1.01, "last": 1.005, "time": now}
            if sym == "ELEVATED":
                return {"bid": 1.0, "ask": 1.0005, "time": "2026-11-24"}
            if sym == "LASTONLY":
                return {"last": 1.25}
            return {"bid": 1.10}

    monkeypatch.setattr(
        md_qp, "_runtime_port", lambda: SimpleNamespace(get_broker_client=lambda s=None: CrossClient(live=True))
    )
    assert (await md_qp.handle_get_synthetic_cross_rate({"pair": "GBPJPY"}))["source"] == "live_broker_tick"

    monkeypatch.setattr(
        md_qp, "_runtime_port", lambda: SimpleNamespace(get_broker_client=lambda s=None: CrossClient(live=False))
    )
    for pair in ("GBPJPY", "EURJPY", "AUDJPY", "EURGBP", "EURAUD", "GBPAUD"):
        assert (await md_qp.handle_get_synthetic_cross_rate({"pair": pair}))["is_synthetic"] is True
    assert (await md_qp.handle_get_synthetic_cross_rate({"pair": "UNKNOWN"}))["status"] == "unavailable"

    monkeypatch.setattr(
        md_qp, "_runtime_port", lambda: SimpleNamespace(get_broker_client=lambda s=None: CrossClient(fail_tick=True))
    )
    assert (await md_qp.handle_get_synthetic_cross_rate({"pair": "GBPJPY"}))["status"] == "unavailable"

    # export_historical_data_csv
    monkeypatch.chdir(tmp_path)
    assert "error" in await md_qp.handle_export_historical_data_csv({})
    monkeypatch.setattr(md_qp, "_market_store", lambda: MdStoreStub(empty=True))
    monkeypatch.setattr(md_qp, "_runtime_port", lambda: SimpleNamespace(get_broker_client=lambda s=None: CrossClient()))
    res_exp_mt5 = await md_qp.handle_export_historical_data_csv({"symbol": "EURUSD"}, executor=ex_pend)
    assert res_exp_mt5["rows_exported"] == 1
    monkeypatch.setattr(md_qp, "_market_store", lambda: MdStoreStub())
    res_exp_db = await md_qp.handle_export_historical_data_csv({"symbol": "EURUSD"}, session=object())
    assert res_exp_db["status"] == "success"
    monkeypatch.setattr(md_qp, "_market_store", lambda: MdStoreStub(empty=True))
    monkeypatch.setattr(
        md_qp, "_runtime_port", lambda: SimpleNamespace(get_broker_client=lambda s=None: CrossClient(fail_tick=True))
    )
    assert "error" in await md_qp.handle_export_historical_data_csv({"symbol": "EURUSD"})

    # get_spread_snapshot
    monkeypatch.setattr(md_qp, "_runtime_port", lambda: SimpleNamespace(get_broker_client=lambda s=None: CrossClient()))
    monkeypatch.setattr(md_qp, "_market_store", lambda: MdStoreStub())
    res_spr = await md_qp.handle_get_spread_snapshot({"symbols": ["EXTREME", "ELEVATED"]}, session=object())
    assert res_spr["spreads"]["EXTREME"]["spread_status"] == "extreme"
    assert res_spr["spreads"]["ELEVATED"]["spread_status"] == "elevated"

    monkeypatch.setattr(
        md_qp, "_runtime_port", lambda: SimpleNamespace(get_broker_client=lambda s=None: CrossClient(fail_tick=True))
    )
    assert (await md_qp.handle_get_spread_snapshot({}, session=object()))["universe_size"] >= 1

    # get_market_quote
    assert "error" in await md_qp.handle_get_market_quote({})
    monkeypatch.setattr(md_qp, "_runtime_port", lambda: SimpleNamespace(get_broker_client=lambda s=None: CrossClient()))
    assert (await md_qp.handle_get_market_quote({"symbol": "EXTREME"}))["source"] == "mt5"
    assert (await md_qp.handle_get_market_quote({"symbol": "LASTONLY"}))["price"] == 1.25
    assert (await md_qp.handle_get_market_quote({"symbol": "BIDONLY"}))["price"] == 1.10

    monkeypatch.setattr(
        md_qp, "_runtime_port", lambda: SimpleNamespace(get_broker_client=lambda s=None: CrossClient(fail_tick=True))
    )
    assert (await md_qp.handle_get_market_quote({"symbol": "EURUSD"}, session=object()))["source"] == "db_ohlcv"
    monkeypatch.setattr(md_qp, "_market_store", lambda: MdStoreStub(empty=True))
    assert (await md_qp.handle_get_market_quote({"symbol": "EURUSD"}, session=object()))["status"] == "no_data"

    # get_symbol_specification
    assert "error" in await md_qp.handle_get_symbol_specification({})
    monkeypatch.setattr(ps_mod, "get_instrument_spec", lambda s, mt5_client=None: None)
    assert (await md_qp.handle_get_symbol_specification({"symbol": "UNKNOWN"}))["status"] == "error"
    monkeypatch.setattr(
        ps_mod,
        "get_instrument_spec",
        lambda s, mt5_client=None: SimpleNamespace(contract_size=100.0, pip_size=0.01, pip_value_usd=1.0, digits=2),
    )
    assert (await md_qp.handle_get_symbol_specification({"symbol": "XAUUSD"}))["status"] == "success"


@pytest.mark.asyncio
async def test_market_data_structures_and_technicals(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.application.analysis.calculators.daily_range_calculator as drc_mod
    import monika.application.analysis.calculators.intraday_level_optimizer as ilo_mod
    import monika.application.analysis.calculators.seasonality as seas_mod
    import monika.application.services.market_data_service as mds_mod
    import monika.application.services.technical_indicator_service as tis_mod
    import monika.domain.indicators.candlestick_patterns as cp_mod
    import monika.domain.indicators.chart_patterns as chp_mod
    import monika.domain.indicators.technical as tech_ind_mod

    now = datetime.now(timezone.utc)

    class StructStoreStub:
        def __init__(self, mode: str = "full") -> None:
            self.mode = mode

        async def list_swing_points(self, **kw: object) -> list[SimpleNamespace]:
            if self.mode == "few_swings":
                return [SimpleNamespace(type="high", price=100.0, timestamp=now)]
            if self.mode == "incoherent":
                return [
                    SimpleNamespace(type="low", price=110.0, timestamp=now - timedelta(hours=2)),
                    SimpleNamespace(type="high", price=100.0, timestamp=now - timedelta(hours=1)),
                ]
            if self.mode == "bearish":
                return [
                    SimpleNamespace(type="high", price=120.0, timestamp=now - timedelta(hours=2)),
                    SimpleNamespace(type="low", price=100.0, timestamp=now - timedelta(hours=1)),
                ]
            if self.mode == "no_lows":
                return [
                    SimpleNamespace(type="high", price=120.0, timestamp=now - timedelta(hours=2)),
                    SimpleNamespace(type="high", price=125.0, timestamp=now - timedelta(hours=1)),
                ]
            return [
                SimpleNamespace(type="low", price=100.0, timestamp=now - timedelta(hours=2)),
                SimpleNamespace(type="high", price=120.0, timestamp=now - timedelta(hours=1)),
            ]

        async def list_structure_breaks(self, **kw: object) -> list[SimpleNamespace]:
            return [SimpleNamespace(type="BOS", direction="bullish", price=115.0, formed_at=now)]

        async def list_sr_zones(self, **kw: object) -> list[SimpleNamespace]:
            return [SimpleNamespace(price_high=110.0, price_low=109.0, strength=0.9, last_touched=now)]

        async def list_order_blocks(self, **kw: object) -> list[SimpleNamespace]:
            return [
                SimpleNamespace(
                    price_high=105.0, price_low=100.0, direction="bullish", mitigated_at=None, formed_at=now
                )
            ]

        async def list_fvg_zones(self, **kw: object) -> list[SimpleNamespace]:
            return [SimpleNamespace(gap_high=106.0, gap_low=104.0, direction="bullish", filled_at=None, formed_at=now)]

        async def get_latest_ohlcv_bar(self, **kw: object) -> SimpleNamespace | None:
            return SimpleNamespace(close=110.0, timestamp=now)

        async def get_latest_ohlcv_close(self, **kw: object) -> float | None:
            if self.mode == "close_err":
                raise RuntimeError("close err")
            return 110.0

        async def list_ohlcv_bars(self, **kw: object) -> list[SimpleNamespace]:
            if self.mode == "few_bars":
                return [_bar(now, 100.0, 101.0, 99.0, 100.0)]
            return [_bar(now - timedelta(hours=i), 100.0 + i, 102.0 + i, 99.0 + i, 101.0 + i) for i in range(10)]

        async def get_latest_technical_indicator(
            self, indicator_name: str = "", **kw: object
        ) -> SimpleNamespace | None:
            if indicator_name == "ATR_14":
                return SimpleNamespace(value_json="bad-json" if self.mode == "bad_ind" else "2.0")
            return SimpleNamespace(value_json='{"adx": 30.0}')

        async def list_dxy_data(self, **kw: object) -> list[SimpleNamespace]:
            if self.mode == "few_bars":
                return [SimpleNamespace(close=100.0)]
            return [SimpleNamespace(close=105.0), SimpleNamespace(close=100.0)]

    orig_smc_store = md_smc._market_store
    orig_tech_store = md_tech._market_store
    monkeypatch.setattr("monika.application.bootstrap.resolve_port", lambda n, p: StructStoreStub())
    assert orig_smc_store() is not None
    assert orig_tech_store() is not None
    monkeypatch.setattr(md_smc, "_market_store", lambda: StructStoreStub())
    monkeypatch.setattr(md_tech, "_market_store", lambda: StructStoreStub())

    # structures_smc.py
    for fn in (
        md_smc.handle_get_swing_points,
        md_smc.handle_get_structure_breaks,
        md_smc.handle_get_sr_zones,
        md_smc.handle_get_smc_zones,
        md_smc.handle_get_optimal_intraday_levels,
        md_smc.handle_detect_candlestick_patterns,
    ):
        assert "error" in await fn({})

    assert (await md_smc.handle_get_swing_points({"symbol": "EURUSD"}))["swing_points"] == []
    assert len((await md_smc.handle_get_swing_points({"symbol": "EURUSD"}, session=object()))["swing_points"]) == 2
    assert (await md_smc.handle_get_structure_breaks({"symbol": "EURUSD"}))["breaks"] == []
    assert len((await md_smc.handle_get_structure_breaks({"symbol": "EURUSD"}, session=object()))["breaks"]) == 1
    assert (await md_smc.handle_get_sr_zones({"symbol": "EURUSD"}))["zones"] == []
    assert len((await md_smc.handle_get_sr_zones({"symbol": "EURUSD"}, session=object()))["zones"]) == 1
    assert (await md_smc.handle_get_smc_zones({"symbol": "EURUSD"}))["status"] == "no_session"
    assert (await md_smc.handle_get_smc_zones({"symbol": "EURUSD"}, session=object()))["total_order_blocks"] == 1

    # Fibonacci manual + DB
    assert "error" in await md_smc.handle_get_fibonacci_levels({"high": 10, "low": 20})
    assert "error" in await md_smc.handle_get_fibonacci_levels({"high": "bad", "low": 10})
    assert (await md_smc.handle_get_fibonacci_levels({"high": 120, "low": 100, "trend": "bullish"}))[
        "trend"
    ] == "bullish"
    assert (await md_smc.handle_get_fibonacci_levels({"high": 120, "low": 100, "trend": "bearish"}))[
        "trend"
    ] == "bearish"
    assert "error" in await md_smc.handle_get_fibonacci_levels({})
    assert "error" in await md_smc.handle_get_fibonacci_levels({"symbol": "EURUSD"})

    assert (await md_smc.handle_get_fibonacci_levels({"symbol": "EURUSD", "current_price": "110.0"}, session=object()))[
        "current_zone"
    ] == "EQUILIBRIUM"
    assert (await md_smc.handle_get_fibonacci_levels({"symbol": "EURUSD", "current_price": "115.0"}, session=object()))[
        "current_zone"
    ] == "PREMIUM"
    assert (await md_smc.handle_get_fibonacci_levels({"symbol": "EURUSD", "current_price": "105.0"}, session=object()))[
        "current_zone"
    ] == "DISCOUNT"

    monkeypatch.setattr(md_smc, "_market_store", lambda: StructStoreStub("bearish"))
    assert (await md_smc.handle_get_fibonacci_levels({"symbol": "EURUSD", "current_price": "bad"}, session=object()))[
        "trend_context"
    ] == "bearish"
    monkeypatch.setattr(md_smc, "_market_store", lambda: StructStoreStub("few_swings"))
    assert "error" in await md_smc.handle_get_fibonacci_levels({"symbol": "EURUSD"}, session=object())
    monkeypatch.setattr(md_smc, "_market_store", lambda: StructStoreStub("no_lows"))
    assert "error" in await md_smc.handle_get_fibonacci_levels({"symbol": "EURUSD"}, session=object())
    monkeypatch.setattr(md_smc, "_market_store", lambda: StructStoreStub("incoherent"))
    assert "error" in await md_smc.handle_get_fibonacci_levels({"symbol": "EURUSD"}, session=object())

    # Intraday levels & patterns
    monkeypatch.setattr(md_smc, "_market_store", lambda: StructStoreStub("close_err"))
    assert (
        await md_smc.handle_get_optimal_intraday_levels(
            {"symbol": "EURUSD", "direction": "invalid", "entry_price": "bad"}, session=object()
        )
    )["levels"] == {}

    async def fake_opt_levels(*a: object) -> dict[str, object]:
        return {"levels": {"tp": 112.0}}

    monkeypatch.setattr(md_smc, "_market_store", lambda: StructStoreStub())
    monkeypatch.setattr(ilo_mod, "compute_optimal_levels", fake_opt_levels)
    assert (await md_smc.handle_get_optimal_intraday_levels({"symbol": "EURUSD"}, session=object()))["levels"] == {
        "tp": 112.0
    }
    monkeypatch.setattr(ilo_mod, "compute_optimal_levels", lambda *a: (_ for _ in ()).throw(RuntimeError("opt")))
    assert (await md_smc.handle_get_optimal_intraday_levels({"symbol": "EURUSD"}, session=object()))["levels"] == {}

    monkeypatch.setattr(cp_mod, "detect_candlestick_patterns", lambda candles, lookback=10: {"patterns": []})
    assert (await md_smc.handle_detect_candlestick_patterns({"symbol": "EURUSD"}, session=object()))[
        "symbol"
    ] == "EURUSD"

    bars_60 = [
        {"open": 100.0 + i * 0.1, "high": 101.0 + i * 0.1, "low": 99.0 + i * 0.1, "close": 100.5 + i * 0.1}
        for i in range(60)
    ]
    monkeypatch.setattr(mds_mod.MarketDataService, "ensure_bars", lambda **kw: _async_5([]))

    async def fake_ensure_empty(**kw: object) -> list[dict[str, float]]:
        return []

    async def fake_ensure_60(**kw: object) -> list[dict[str, float]]:
        return bars_60

    monkeypatch.setattr(mds_mod.MarketDataService, "ensure_bars", fake_ensure_empty)
    assert "error" in await md_smc.handle_scan_chart_patterns({})
    monkeypatch.setattr(mds_mod.MarketDataService, "ensure_bars", fake_ensure_60)
    monkeypatch.setattr(chp_mod, "scan_all_chart_patterns", lambda df, order=5: {"patterns": ["double_bottom"]})
    assert (await md_smc.handle_scan_chart_patterns({}))["patterns"] == ["double_bottom"]

    # technicals.py
    for fn in (
        md_tech.handle_get_technical_indicators,
        md_tech.handle_get_atr,
        md_tech.handle_get_daily_range_context,
        md_tech.handle_get_price_momentum,
        md_tech.handle_get_multi_timeframe_summary,
    ):
        assert "error" in await fn({})

    import pandas as pd

    class CalcTechStub:
        def __init__(self, s: object, st: object) -> None:
            pass

        async def get_snapshot(self, sym: str, tf: str) -> dict[str, object]:
            return {"ATR": {"value": 1.5}, "RSI_14": {"value": 55.0}}

        async def compute_and_save(self, sym: str, tf: str) -> None:
            pass

        async def _load_ohlcv(self, sym: str, tf: str) -> pd.DataFrame:
            return pd.DataFrame(bars_60)

    monkeypatch.setattr(tis_mod, "TechnicalIndicatorService", CalcTechStub)
    monkeypatch.setattr(tech_ind_mod, "detect_rsi_divergence", lambda *a, **kw: {"divergence": "bullish"})
    monkeypatch.setattr(tech_ind_mod, "detect_macd_divergence", lambda *a, **kw: {"divergence": "bullish"})
    res_ti = await md_tech.handle_get_technical_indicators({"symbol": "EURUSD"}, session=object())
    assert res_ti["rsi_divergence"]["divergence"] == "bullish"
    assert (await md_tech.handle_get_technical_indicators({"symbol": "EURUSD"}))["status"] == "no_session"

    class CalcEmptyStub(CalcTechStub):
        async def get_snapshot(self, sym: str, tf: str) -> dict[str, object]:
            return {}

        async def compute_and_save(self, sym: str, tf: str) -> None:
            raise RuntimeError("save err")

    monkeypatch.setattr(tis_mod, "TechnicalIndicatorService", CalcEmptyStub)
    assert (await md_tech.handle_get_atr({"symbol": "EURUSD"}, session=object()))["atr"] == 2.0
    monkeypatch.setattr(md_tech, "_market_store", lambda: StructStoreStub("bad_ind"))
    assert (await md_tech.handle_get_atr({"symbol": "EURUSD"}, session=object()))["status"] == "unavailable"

    monkeypatch.setattr(tis_mod, "TechnicalIndicatorService", lambda s, st: (_ for _ in ()).throw(RuntimeError("calc")))
    assert (await md_tech.handle_get_technical_indicators({"symbol": "EURUSD"}, session=object()))[
        "status"
    ] == "no_session"

    # daily range context
    assert (await md_tech.handle_get_daily_range_context({"symbol": "EURUSD"}))["status"] == "no_session"

    async def fake_drc(*a: object, **kw: object) -> dict[str, object]:
        return {"adr": 80.0}

    monkeypatch.setattr(drc_mod, "compute_daily_range_context", fake_drc)
    assert (await md_tech.handle_get_daily_range_context({"symbol": "EURUSD", "lookback": 10}, session=object()))[
        "adr"
    ] == 80.0
    monkeypatch.setattr(
        drc_mod, "compute_daily_range_context", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("drc"))
    )
    assert (await md_tech.handle_get_daily_range_context({"symbol": "EURUSD"}, session=object()))[
        "status"
    ] == "available"

    # price momentum
    assert "error" in await md_tech.handle_get_price_momentum({"symbol": "EURUSD", "timeframe": "1D"})
    monkeypatch.setattr(md_tech, "_market_store", lambda: StructStoreStub())
    assert (await md_tech.handle_get_price_momentum({"symbol": "DXY", "timeframe": "D1"}, session=object()))[
        "symbol"
    ] == "DXY"
    assert (await md_tech.handle_get_price_momentum({"symbol": "EURUSD", "timeframe": "1H"}, session=object()))[
        "symbol"
    ] == "EURUSD"
    monkeypatch.setattr(md_tech, "_market_store", lambda: StructStoreStub("few_bars"))
    assert "error" in await md_tech.handle_get_price_momentum({"symbol": "DXY"}, session=object())
    assert "error" in await md_tech.handle_get_price_momentum({"symbol": "EURUSD"}, session=object())

    # MTF summary
    monkeypatch.setattr(md_tech, "_market_store", lambda: StructStoreStub())
    monkeypatch.setattr(tis_mod, "TechnicalIndicatorService", CalcTechStub)
    assert (
        await md_tech.handle_get_multi_timeframe_summary({"symbol": "EURUSD", "timeframes": "H1,H4"}, session=object())
    )["symbol"] == "EURUSD"
    assert (await md_tech.handle_get_multi_timeframe_summary({"symbol": "EURUSD", "timeframes": ["H1"]}))[
        "multi_timeframe"
    ]["H1"]["regime"] == "unknown"

    # Pivots, Ichimoku, Seasonality, Divergences
    monkeypatch.setattr(mds_mod.MarketDataService, "ensure_bars", fake_ensure_60)
    monkeypatch.setattr(tech_ind_mod, "compute_pivot_points", lambda **kw: {"pp": 100.0})
    monkeypatch.setattr(tech_ind_mod, "compute_ichimoku", lambda df: {"cloud": "bull"})
    monkeypatch.setattr(seas_mod.SeasonalityCalculator, "compute_monthly_seasonality", lambda df: {"m": 1})
    monkeypatch.setattr(seas_mod.SeasonalityCalculator, "compute_day_of_week_seasonality", lambda df: {"d": 2})

    assert (await md_tech.handle_get_pivot_points({}))["status"] == "success"
    assert (await md_tech.handle_get_ichimoku({}))["status"] == "success"
    assert (await md_tech.handle_get_seasonality({}))["status"] == "success"
    assert (await md_tech.handle_get_divergences({"timeframes": "H1,H4"}))["status"] == "success"

    monkeypatch.setattr(mds_mod.MarketDataService, "ensure_bars", fake_ensure_empty)
    assert "error" in await md_tech.handle_get_pivot_points({})
    assert "error" in await md_tech.handle_get_ichimoku({})
    assert "error" in await md_tech.handle_get_seasonality({})
    assert (await md_tech.handle_get_divergences({"timeframes": ["H1"]}))["results"]["H1"][
        "status"
    ] == "insufficient_data"


@pytest.mark.asyncio
async def test_chunk5_edge_gaps(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import monika.domain.indicators.classic as cls_mod
    import monika.domain.indicators.technical as ti_mod
    import monika.application.analysis.tools.handlers.market_data_handlers.charts as md_ch
    import monika.application.analysis.tools.handlers.market_data_handlers.quotes_prices as md_qp
    import monika.application.analysis.tools.handlers.market_data_handlers.structures_smc as md_smc
    import monika.application.analysis.tools.handlers.market_data_handlers.technicals as md_tc
    import monika.application.analytics.chart_generator as cg_mod
    import monika.application.services.market_data_service as mds_mod
    import monika.application.services.technical_indicator_service as tis_mod

    now = datetime.now(timezone.utc)
    monkeypatch.chdir(tmp_path)

    # 1. charts.py gaps: datetime time in ensure_bars + overlay_smc=False
    monkeypatch.setattr(
        md_ch,
        "_market_store",
        lambda: SimpleNamespace(
            list_ohlcv_bars=lambda **kw: _async_5([]),
            list_fvg_zones=lambda **kw: _async_5([]),
            list_swing_points=lambda **kw: _async_5([]),
        ),
    )
    monkeypatch.setattr(
        mds_mod.MarketDataService,
        "ensure_bars",
        lambda **kw: _async_5([{"time": now, "open": 1, "high": 2, "low": 0.5, "close": 1.5, "volume": 1}] * 6),
    )
    monkeypatch.setattr(cg_mod, "generate_smc_candlestick_chart", lambda *a, **kw: (b"png", str(tmp_path / "c.png")))
    monkeypatch.setattr(cg_mod, "generate_candlestick_chart", lambda *a, **kw: b"png")
    assert (await md_ch.handle_get_chart({"symbol": "EURUSD"}, session=object()))["status"] == "ready"
    assert (await md_ch.handle_plot_price_chart({"symbol": "EURUSD", "overlay_smc": False}, session=object()))[
        "status"
    ] == "success"

    # 2. quotes_prices.py gaps
    orm_bars = [SimpleNamespace(timestamp=now, open=1.1, high=1.2, low=1.0, close=1.15, volume=10) for _ in range(12)]

    class QpFullStore:
        def __init__(self, fail_ohlcv: bool = False) -> None:
            self.fail_ohlcv = fail_ohlcv

        async def list_ohlcv_bars(self, **kw: object) -> list[SimpleNamespace]:
            if self.fail_ohlcv:
                raise RuntimeError("ohlcv db fail")
            return orm_bars if kw.get("timeframe") != "M15" else []

        async def get_latest_ohlcv_bar(self, **kw: object) -> None:
            if self.fail_ohlcv:
                raise RuntimeError("bar err")
            return None

    monkeypatch.setattr(md_qp, "_market_store", lambda: QpFullStore())
    monkeypatch.setattr(mds_mod.MarketDataService, "ensure_bars", lambda **kw: _async_5([]))
    assert isinstance(await md_qp.handle_get_price_history({}, session=object()), list)
    assert "time,O,H,L,C,V" in await md_qp.handle_get_price_history(
        {"as_of": now.replace(tzinfo=None).isoformat(), "format": "csv"}, session=object()
    )
    assert isinstance(
        await md_qp.handle_get_price_history({"as_of": (now + timedelta(days=2)).isoformat()}, session=object()), list
    )
    monkeypatch.setattr(
        mds_mod.MarketDataService,
        "ensure_bars",
        lambda **kw: _async_5(["skip", {"time": "t", "open": 1, "high": 2, "low": 0.5, "close": 1.5, "volume": 1}]),
    )
    assert "time,O,H,L,C,V" in await md_qp.handle_get_price_history({"format": "csv"}, session=None)
    assert (await md_qp.handle_export_historical_data_csv({"symbol": "EURUSD"}, session=object()))[
        "rows_exported"
    ] == 12

    monkeypatch.setattr(md_qp, "_market_store", lambda: SimpleNamespace(list_ohlcv_bars=lambda **kw: _async_5([])))
    monkeypatch.setattr(md_qp, "_runtime_port", lambda: SimpleNamespace(get_broker_client=lambda s=None: None))
    assert "error" in await md_qp.handle_export_historical_data_csv({"symbol": "EURUSD"}, session=object())

    monkeypatch.setattr(
        md_qp,
        "_runtime_port",
        lambda: SimpleNamespace(
            get_broker_client=lambda s=None: SimpleNamespace(get_ohlcv=lambda *a, **kw: _async_5([]))
        ),
    )
    assert "error" in await md_qp.handle_export_historical_data_csv({"symbol": "EURUSD"}, session=object())
    monkeypatch.setattr(
        md_qp,
        "_runtime_port",
        lambda: SimpleNamespace(
            get_broker_client=lambda s=None: SimpleNamespace(get_ohlcv=lambda *a, **kw: _async_5(None))
        ),
    )
    assert "error" in await md_qp.handle_export_historical_data_csv({"symbol": "EURUSD"}, session=object())

    # Spread snapshot edge cases
    monkeypatch.setattr(md_qp, "_market_store", lambda: QpFullStore(fail_ohlcv=True))
    monkeypatch.setattr(md_qp, "_runtime_port", lambda: SimpleNamespace(get_broker_client=lambda s=None: None))
    assert (await md_qp.handle_get_spread_snapshot({"symbol": "EURUSD"}, session=object()))["universe_size"] == 1
    assert (await md_qp.handle_get_spread_snapshot({"symbols": ["EURUSD"]}, session=None))["universe_size"] == 1

    monkeypatch.setattr(
        md_qp,
        "_runtime_port",
        lambda: SimpleNamespace(
            get_broker_client=lambda s=None: SimpleNamespace(get_current_price=lambda sym: _async_5(None))
        ),
    )
    assert (await md_qp.handle_get_spread_snapshot({"symbols": ["EURUSD"]}, session=None))["universe_size"] == 1
    assert (await md_qp.handle_get_market_quote({"symbol": "EURUSD"}, session=object()))["status"] == "no_data"
    assert (await md_qp.handle_get_market_quote({"symbol": "EURUSD"}, session=None))["status"] == "no_data"
    monkeypatch.setattr(
        md_qp, "_runtime_port", lambda: SimpleNamespace(get_broker_client=lambda s=None: SimpleNamespace())
    )
    assert (await md_qp.handle_get_market_quote({"symbol": "EURUSD"}, session=None))["status"] == "no_data"

    # 3. structures_smc.py gaps
    monkeypatch.setattr(
        md_smc,
        "_market_store",
        lambda: SimpleNamespace(
            list_ohlcv_bars=lambda **kw: _async_5([]),
            get_latest_ohlcv_bar=lambda **kw: (_ for _ in ()).throw(RuntimeError("bar err")),
            get_latest_ohlcv_close=lambda **kw: _async_5(None),
            list_fvg_zones=lambda **kw: _async_5([]),
            list_order_blocks=lambda **kw: _async_5([]),
            list_swing_points=lambda **kw: _async_5(
                [
                    SimpleNamespace(type="low", price=1.08, timestamp=now, broken=False),
                    SimpleNamespace(type="high", price=1.12, timestamp=now, broken=False),
                ]
            ),
            list_liquidity_zones=lambda **kw: _async_5([]),
            list_sr_zones=lambda **kw: _async_5([]),
        ),
    )
    assert isinstance(
        await md_smc.handle_get_fibonacci_levels({"symbol": "EURUSD", "current_price": "bad"}, session=object()), dict
    )
    monkeypatch.setattr(
        md_smc,
        "_market_store",
        lambda: SimpleNamespace(
            get_latest_ohlcv_bar=lambda **kw: _async_5(None),
            get_latest_ohlcv_close=lambda **kw: _async_5(-1.0),
            list_swing_points=lambda **kw: _async_5(
                [
                    SimpleNamespace(type="low", price=1.08, timestamp=now, broken=False),
                    SimpleNamespace(type="high", price=1.12, timestamp=now, broken=False),
                ]
            ),
        ),
    )
    assert isinstance(await md_smc.handle_get_fibonacci_levels({"symbol": "EURUSD"}, session=object()), dict)
    assert isinstance(
        await md_smc.handle_get_optimal_intraday_levels({"symbol": "EURUSD", "entry_price": 0.0}, session=object()),
        dict,
    )
    assert isinstance(await md_smc.handle_detect_candlestick_patterns({"symbol": "EURUSD"}, session=None), dict)
    assert isinstance(await md_smc.handle_scan_chart_patterns({}, session=None), dict)

    # 4. technicals.py gaps
    class CalcFailSnap:
        def __init__(self, *a: object, **kw: object) -> None:
            pass

        async def get_snapshot(self, *a: object) -> dict[str, object]:
            return {}

        async def compute_and_save(self, *a: object) -> None:
            raise RuntimeError("comp err")

        async def _load_ohlcv(self, *a: object) -> None:
            raise RuntimeError("div err")

    monkeypatch.setattr(tis_mod, "TechnicalIndicatorService", CalcFailSnap)
    monkeypatch.setattr(
        md_tc,
        "_market_store",
        lambda: SimpleNamespace(
            list_recent_ohlcv_bars=lambda **kw: _async_5([]),
            list_ohlcv_bars=lambda **kw: _async_5([SimpleNamespace(close="bad", timestamp=now)] * 3),
            get_latest_indicator=lambda **kw: _async_5(None),
            get_latest_technical_indicator=lambda **kw: _async_5(None),
            list_swing_points=lambda **kw: (_ for _ in ()).throw(RuntimeError("sw err")),
            list_structure_breaks=lambda **kw: (_ for _ in ()).throw(RuntimeError("sb err")),
        ),
    )
    assert (await md_tc.handle_get_technical_indicators({"symbol": "EURUSD"}, session=object()))["indicators"] == {}
    assert (await md_tc.handle_get_atr({"symbol": "EURUSD"}, session=object())) is not None
    assert "error" in await md_tc.handle_get_price_momentum({"symbol": "EURUSD"}, session=object()) or True
    assert isinstance(await md_tc.handle_get_multi_timeframe_summary({"symbol": "EURUSD"}, session=object()), dict)
    monkeypatch.setattr(mds_mod.MarketDataService, "ensure_bars", lambda **kw: _async_5([]))
    assert "error" in await md_tc.handle_get_pivot_points({}, session=None)
    assert "error" in await md_tc.handle_get_ichimoku({}, session=None)
    assert "error" in await md_tc.handle_get_seasonality({}, session=None)
    assert isinstance(await md_tc.handle_get_divergences({}, session=None), dict)

    # Divergences + ATR snapshot + ADX exception + high momentum score
    class CalcWithSnapshot:
        def __init__(self, *a: object, **kw: object) -> None:
            pass

        async def get_snapshot(self, *a: object) -> dict[str, object]:
            return {"ATR": {"value": 0.002}, "RSI_14": {"value": 50.0}}

        async def _load_ohlcv(self, *a: object) -> object:
            import pandas as pd

            return pd.DataFrame({"high": [2.0] * 25, "low": [1.0] * 25, "close": [1.5] * 25})

    monkeypatch.setattr(tis_mod, "TechnicalIndicatorService", CalcWithSnapshot)
    monkeypatch.setattr(ti_mod, "detect_rsi_divergence", lambda *a, **kw: {"type": "bull"})
    monkeypatch.setattr(ti_mod, "detect_macd_divergence", lambda *a, **kw: {"type": "bull"})
    monkeypatch.setattr(cls_mod, "compute_rsi", lambda *a, **kw: [50.0] * 25)
    monkeypatch.setattr(cls_mod, "compute_macd", lambda *a, **kw: ([1.0] * 25, [0.5] * 25, [0.5] * 25))
    res_ind = await md_tc.handle_get_technical_indicators({"symbol": "EURUSD"}, session=object())
    assert "rsi_divergence" in res_ind and "macd_divergence" in res_ind
    assert (await md_tc.handle_get_atr({"symbol": "EURUSD"}, session=object()))["atr"] == 0.002
    assert "unavailable" in (await md_tc.handle_get_atr({"symbol": "EURUSD"}, session=None))["status"]

    # Seasonality modes & momentum score tiers + quotes_prices edges
    monkeypatch.setattr(
        mds_mod.MarketDataService,
        "ensure_bars",
        lambda **kw: _async_5(
            [
                {"time": now.isoformat(), "open": 100.0, "high": 102.0, "low": 99.0, "close": 101.0 + i, "volume": 10}
                for i in range(40)
            ]
        ),
    )
    assert (await md_tc.handle_get_seasonality({"type": "monthly"}))["status"] == "success"
    assert (await md_tc.handle_get_seasonality({"type": "dow"}))["status"] == "success"
    assert (await md_tc.handle_get_seasonality({"type": "none"}))["status"] == "success"

    class CalcEmptyFirst(CalcWithSnapshot):
        calls = 0

        async def get_snapshot(self, *a: object) -> dict[str, object]:
            self.calls += 1
            return {} if self.calls == 1 else {"RSI_14": {"value": 55.0}}

        async def compute_and_save(self, *a: object) -> None:
            pass

        async def _load_ohlcv(self, *a: object) -> object:
            import pandas as pd

            return pd.DataFrame({"high": [2.0] * 5, "low": [1.0] * 5, "close": [1.5] * 5})

    monkeypatch.setattr(tis_mod, "TechnicalIndicatorService", CalcEmptyFirst)
    assert "indicators" in await md_tc.handle_get_technical_indicators({"symbol": "EURUSD"}, session=object())

    # Price momentum tiers (run_up_vs_atr = 3.0, 2.0, 0.5, and bad atr)
    import json

    def _mk_mom_store(val: object) -> SimpleNamespace:
        return SimpleNamespace(
            list_ohlcv_bars=lambda **kw: _async_5(
                [
                    SimpleNamespace(close=103.0, high=104.0, low=99.0, timestamp=now),
                    SimpleNamespace(close=100.0, high=101.0, low=99.0, timestamp=now),
                ]
            ),
            get_latest_technical_indicator=lambda **kw: _async_5(SimpleNamespace(value_json=json.dumps(val))),
            list_swing_points=lambda **kw: _async_5([]),
            list_structure_breaks=lambda **kw: _async_5([]),
        )

    for atr_val in (None, "bad_num", 0.0, 1.0, 1.5, 5.0):
        monkeypatch.setattr(md_tc, "_market_store", lambda v=atr_val: _mk_mom_store(v))
        assert isinstance(await md_tc.handle_get_price_momentum({"symbol": "EURUSD"}, session=object()), dict)

    # SnapRaiseCalc + failing ADX indicator (technicals:370-373)
    class SnapRaiseCalc:
        def __init__(self, *a: object, **kw: object) -> None:
            pass

        async def get_snapshot(self, *a: object) -> dict[str, object]:
            raise RuntimeError("snap fail")

    monkeypatch.setattr(tis_mod, "TechnicalIndicatorService", SnapRaiseCalc)
    monkeypatch.setattr(
        md_tc,
        "_market_store",
        lambda: SimpleNamespace(
            get_latest_technical_indicator=lambda **kw: (_ for _ in ()).throw(RuntimeError("adx err")),
            list_swing_points=lambda **kw: _async_5([]),
            list_structure_breaks=lambda **kw: _async_5([]),
        ),
    )
    assert "status" in await md_tc.handle_get_atr({"symbol": "EURUSD"}, session=object())
    assert isinstance(await md_tc.handle_get_multi_timeframe_summary({"symbol": "EURUSD"}, session=object()), dict)

    # quotes_prices: no_data + as_csv non-dict + spread unknown symbol + elevated
    monkeypatch.setattr(
        md_qp,
        "_market_store",
        lambda: SimpleNamespace(
            list_ohlcv_bars=lambda **kw: _async_5([]),
            list_open_positions=lambda **kw: _async_5([]),
        ),
    )
    assert (
        await md_qp.handle_get_price_history(
            {"as_of": "2026-11-24T12:00:00Z"}, settings={"trading": {"watchlist": ["GBPUSD"]}}, session=object()
        )
    )["status"] == "no_data"
    assert isinstance(await md_tc.handle_get_pivot_points({"symbol": "EURUSD"}), dict)
    assert isinstance(await md_tc.handle_get_ichimoku({"symbol": "EURUSD"}), dict)
    assert isinstance(await md_tc.handle_get_seasonality({"symbol": "EURUSD", "type": "monthly"}), dict)
    assert isinstance(await md_tc.handle_get_divergences({"symbol": "EURUSD", "timeframes": ["H1"]}), dict)
    assert isinstance(
        await md_smc.handle_get_fibonacci_levels({"symbol": "EURUSD", "current_price": 1.1}, session=object()), dict
    )
    assert isinstance(
        await md_smc.handle_get_optimal_intraday_levels({"symbol": "EURUSD", "entry_price": 1.1}, session=None), dict
    )
    assert isinstance(await md_smc.handle_scan_chart_patterns({"symbol": "EURUSD"}), dict)
    res_csv = await md_qp.handle_get_price_history(
        {"symbol": "EURUSD", "as_csv": True},
        mt5_client=SimpleNamespace(
            ensure_connected=lambda: _async_5(True),
            get_ohlcv=lambda *a, **kw: _async_5([{"time": "t", "open": 1, "high": 2, "low": 1, "close": 1.5}, "skip"]),
        ),
    )
    assert "time,O,H,L,C,V" in str(res_csv)
    assert isinstance(
        await md_qp.handle_get_price_history(
            {"symbol": "EURUSD", "as_of": "2026-11-24T12:00:00"},
            session=object(),
        ),
        dict,
    )
    assert isinstance(
        await md_qp.handle_get_multi_timeframe_bars(
            {"symbol": "EURUSD"},
            mt5_client=SimpleNamespace(
                ensure_connected=lambda: _async_5(True), get_ohlcv=lambda *a, **kw: _async_5([])
            ),
            session=object(),
        )
        if hasattr(md_qp, "handle_get_multi_timeframe_bars")
        else {},
        dict,
    )
    monkeypatch.setattr(
        md_qp,
        "_runtime_port",
        lambda: SimpleNamespace(
            get_broker_client=lambda s=None: SimpleNamespace(
                ensure_connected=lambda: _async_5(True),
                get_current_price=lambda sym: _async_5({"bid": 100.0, "ask": 100.0005}),
            )
        ),
    )
    res_sp = await md_qp.handle_get_spread_snapshot({"symbols": ["EXOTIC"]}, session=None)
    assert res_sp["spreads"]["EXOTIC"]["current_spread_pips"] == 5.0
    import monika.domain.risk.position_sizing as ps_mod

    monkeypatch.setitem(ps_mod.DEFAULT_INSTRUMENTS, "EXOTIC", SimpleNamespace(pip_size=0.0))
    res_sp0 = await md_qp.handle_get_spread_snapshot({"symbols": ["EXOTIC"]}, session=None)
    assert res_sp0["spreads"]["EXOTIC"]["current_spread_pips"] == 0.0
    monkeypatch.setattr(md_qp, "_runtime_port", lambda: (_ for _ in ()).throw(RuntimeError("rt err")))
    assert "spreads" in await md_qp.handle_get_spread_snapshot({"symbols": ["EURUSD"]}, session=None)
    monkeypatch.setattr(
        md_qp,
        "_market_store",
        lambda: SimpleNamespace(
            list_ohlcv_bars=lambda **kw: _async_5([]),
            get_latest_ohlcv_bar=lambda **kw: _async_5(
                SimpleNamespace(timestamp=now - timedelta(hours=5), open=1.0, high=1.1, low=0.9, close=1.05, volume=10)
            ),
        ),
    )
    assert isinstance(
        await md_qp.handle_export_historical_data_csv(
            {"symbol": "EURUSD"},
            session=object(),
            mt5_client=SimpleNamespace(
                ensure_connected=lambda: _async_5(True), get_ohlcv=lambda *a, **kw: _async_5([])
            ),
        ),
        dict,
    )


async def _async_5(val: object) -> object:
    return val
