"""Wave 3B-2b Batch 4C: 100% statement + branch coverage for domain macro/position/pretrade/sentiment/technical handlers."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.analysis.tools.domain import (
    macro_handlers,
    position_handlers,
    pretrade_math_handlers,
    sentiment_handlers,
    technical_handlers,
)


# ---------------------------------------------------------------------------
# macro_handlers.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_macro_handlers_full(monkeypatch):
    assert macro_handlers._safe_isoformat(None) is None
    assert macro_handlers._safe_isoformat(datetime(2026, 1, 1)) == "2026-01-01T00:00:00"
    assert macro_handlers._safe_isoformat(123) == "123"

    mh = macro_handlers.MacroToolHandlers(settings={"data_sources": {"calendar": {"allow_live_scraper": False}}})

    # get_market_session: naive dt, Tokyo/London/NY overlap & Off-peak
    s_tokyo = await mh.get_market_session(dt=datetime(2026, 11, 24, 3, 0, 0, tzinfo=timezone.utc))
    assert "Tokyo" in s_tokyo["active_sessions"]
    s_overlap = await mh.get_market_session(dt=datetime(2026, 11, 24, 14, 0, 0))
    assert s_overlap["overlap"] == "London-NY"
    s_offpeak = await mh.get_market_session(dt=datetime(2026, 11, 24, 22, 30, 0, tzinfo=timezone.utc))
    assert "Off-peak" in s_offpeak["active_sessions"]

    # get_economic_calendar: currency aliases, _is_past_event (naive vs aware, aware vs naive, non-dt), _fmt_wib (None, naive), DB error, live scraper ok & error
    past_naive = datetime(2026, 11, 20, 10, 0, 0)
    future_aware = datetime(2026, 11, 28, 10, 0, 0, tzinfo=timezone.utc)
    fake_rows = [
        SimpleNamespace(
            event_name="NFP",
            currency="USD",
            country="US",
            impact="high",
            actual="200k",
            forecast="180k",
            previous="150k",
            event_time=past_naive,
            surprise_score=1.5,
        ),
        SimpleNamespace(
            event_name="CPI",
            currency="EUR",
            country="EU",
            impact="high",
            actual="2.5%",
            forecast="2.4%",
            previous="2.4%",
            event_time=future_aware,
            surprise_score=0.0,
        ),
        SimpleNamespace(
            event_name="NoTime",
            currency="GBP",
            country="UK",
            impact="low",
            actual="1",
            forecast="1",
            previous="1",
            event_time=None,
            surprise_score=None,
        ),
    ]
    fake_store = SimpleNamespace(list_economic_calendar_events=AsyncMock(return_value=fake_rows))
    with (
        patch("monika.application.bootstrap.resolve_port", return_value=fake_store),
        patch("monika.core.primitives.clock.now", return_value=datetime(2026, 11, 24, 12, 0, 0, tzinfo=timezone.utc)),
    ):
        cal_res = await mh.get_economic_calendar(session=SimpleNamespace(), currency_filter="AUD,AU,GBP,UK,JPY,EUR")
        assert cal_res["count"] == 3
        assert cal_res["events"][0]["actual"] == "200k"
        assert cal_res["events"][2]["event_time_wib"] is None
        cal_usd = await mh.get_economic_calendar(session=SimpleNamespace(), currency_filter="USD")
        assert cal_usd["count"] == 3

    # Aware r_time vs naive curr_now
    fake_store2 = SimpleNamespace(list_economic_calendar_events=AsyncMock(return_value=[fake_rows[1]]))
    with (
        monkeypatch.context() as mp,
        patch("monika.core.primitives.clock.now", return_value=datetime(2026, 11, 24, 12, 0, 0)),
    ):
        mp.setattr(macro_handlers, "_market_store", lambda: fake_store2)
        await mh.get_economic_calendar(session=SimpleNamespace())

    # Empty/no session -> db_only without error when live scraper disabled
    no_sess_cal = await mh.get_economic_calendar(session=None)
    assert no_sess_cal["source"] == "db_only"
    assert "error" not in no_sess_cal

    # DB error -> db_only WITH fail-closed error when live scraper disabled
    fake_store_err = SimpleNamespace(list_economic_calendar_events=AsyncMock(side_effect=RuntimeError("db down")))
    with monkeypatch.context() as mp:
        mp.setattr(macro_handlers, "_market_store", lambda: fake_store_err)
        err_cal = await mh.get_economic_calendar(session=SimpleNamespace())
        assert err_cal["source"] == "db_only"
        assert "db down" in err_cal["error"]

    # Live scraper enabled: success + exception
    mh_live = macro_handlers.MacroToolHandlers(
        settings={"data_sources": {"calendar": {"allow_live_scraper": True, "scraper_timeout_seconds": 5}}}
    )

    class FakeScraperCtx:
        def __enter__(self):
            return SimpleNamespace(fetch_events=lambda: [SimpleNamespace(event="GDP"), {"event": "PMI"}])

        def __exit__(self, *a):
            return False

    fake_rt = SimpleNamespace(create_scraper=lambda *a, **kw: FakeScraperCtx(), create_data_fetcher=MagicMock())
    with monkeypatch.context() as mp:
        mp.setattr(macro_handlers, "_runtime_port", lambda: fake_rt)
        live_ok = await mh_live.get_economic_calendar(session=None)
        assert live_ok["count"] == 2

    class FakeAsyncScraperCtx:
        def __enter__(self):
            return SimpleNamespace(afetch_events=AsyncMock(return_value=[SimpleNamespace(event="CPI")]))

        def __exit__(self, *a):
            return False

    fake_rt_async = SimpleNamespace(
        create_scraper=lambda *a, **kw: FakeAsyncScraperCtx(), create_data_fetcher=MagicMock()
    )
    with monkeypatch.context() as mp:
        mp.setattr(macro_handlers, "_runtime_port", lambda: fake_rt_async)
        live_async_ok = await mh_live.get_economic_calendar(session=None)
        assert live_async_ok["count"] == 1

    fake_rt_err = SimpleNamespace(
        create_scraper=MagicMock(side_effect=RuntimeError("chrome crash")), create_data_fetcher=MagicMock()
    )
    with patch("monika.application.bootstrap.resolve_port", return_value=fake_rt_err):
        assert macro_handlers._runtime_port() is fake_rt_err

    with monkeypatch.context() as mp:
        mp.setattr(macro_handlers, "_runtime_port", lambda: fake_rt_err)
        live_err = await mh_live.get_economic_calendar(session=None)
        assert "chrome crash" in live_err["error"]

    # fetch=True (session present success + error + no session) & delegate branches for cot, bond_yield_spreads, vix, dxy, plus passthroughs
    fake_fetcher = SimpleNamespace(fetch_all=AsyncMock(return_value=5), fetch=AsyncMock(return_value=3))
    with monkeypatch.context() as mp:
        mp.setattr(
            macro_handlers, "_runtime_port", lambda: SimpleNamespace(create_data_fetcher=lambda *a, **kw: fake_fetcher)
        )
        assert (await mh.get_cot_report(session=SimpleNamespace(), fetch=True))["new_records"] == 5
        assert (await mh.get_bond_yield_spreads(session=SimpleNamespace(), fetch=True))["new_records"] == 3
        assert (await mh.get_vix(session=SimpleNamespace(), fetch=True))["new_records"] == 3
        assert (await mh.get_dxy(session=SimpleNamespace(), fetch=True))["new_records"] == 3

    fake_fetcher_err = SimpleNamespace(
        fetch_all=AsyncMock(side_effect=RuntimeError("f1")), fetch=AsyncMock(side_effect=RuntimeError("f2"))
    )
    with monkeypatch.context() as mp:
        mp.setattr(
            macro_handlers,
            "_runtime_port",
            lambda: SimpleNamespace(create_data_fetcher=lambda *a, **kw: fake_fetcher_err),
        )
        assert (await mh.get_cot_report(session=None, fetch=True))["status"] == "unavailable"
        assert (await mh.get_bond_yield_spreads(session=None, fetch=True))["status"] == "unavailable"
        assert (await mh.get_vix(session=None, fetch=True))["status"] == "unavailable"
        assert (await mh.get_dxy(session=None, fetch=True))["status"] == "unavailable"
        assert (await mh.get_cot_report(session=SimpleNamespace(), fetch=True))["status"] == "unavailable"
        assert (await mh.get_bond_yield_spreads(session=SimpleNamespace(), fetch=True))["status"] == "unavailable"
        assert (await mh.get_vix(session=SimpleNamespace(), fetch=True))["status"] == "unavailable"
        assert (await mh.get_dxy(session=SimpleNamespace(), fetch=True))["status"] == "unavailable"

    with (
        patch(
            "monika.application.analysis.tools.handlers.macro_tools.handle_get_cot_report",
            AsyncMock(return_value={"ok": 1}),
        ),
        patch(
            "monika.application.analysis.tools.handlers.macro_tools.handle_get_bond_yield_spreads",
            AsyncMock(return_value={"ok": 1}),
        ),
        patch(
            "monika.application.analysis.tools.handlers.macro_tools.handle_get_vix", AsyncMock(return_value={"ok": 1})
        ),
        patch(
            "monika.application.analysis.tools.handlers.macro_tools.handle_get_dxy", AsyncMock(return_value={"ok": 1})
        ),
        patch(
            "monika.application.analysis.tools.handlers.macro_tools.handle_get_funding_rate",
            AsyncMock(return_value={"ok": 1}),
        ),
        patch(
            "monika.application.analysis.tools.handlers.macro_tools.handle_get_fedwatch_probabilities",
            AsyncMock(return_value={"ok": 1}),
        ),
        patch(
            "monika.application.analysis.tools.handlers.macro_tools.handle_get_treasury_yields",
            AsyncMock(return_value={"ok": 1}),
        ),
        patch(
            "monika.application.analysis.tools.handlers.macro_tools.handle_get_interest_rates",
            AsyncMock(return_value={"ok": 1}),
        ),
        patch(
            "monika.application.analysis.tools.handlers.macro_tools.handle_get_precomputed_cot_signals",
            AsyncMock(return_value={"ok": 1}),
        ),
        patch(
            "monika.application.analysis.tools.handlers.macro_tools.handle_get_surprise_summary",
            AsyncMock(return_value={"ok": 1}),
        ),
        patch(
            "monika.application.analysis.tools.handlers.trade_intel.handle_get_market_correlations",
            AsyncMock(return_value={"ok": 1}),
        ),
        patch(
            "monika.application.analysis.tools.handlers.macro_tools.handle_get_indonesia_macro",
            AsyncMock(return_value={"ok": 1}),
        ),
    ):
        for fn in (
            mh.get_cot_report,
            mh.get_bond_yield_spreads,
            mh.get_vix,
            mh.get_dxy,
            mh.get_funding_rate,
            mh.get_fedwatch_probabilities,
            mh.get_treasury_yields,
            mh.get_interest_rates,
            mh.get_precomputed_cot_signals,
            mh.get_surprise_summary,
            mh.get_market_correlations,
            mh.get_indonesia_macro,
        ):
            assert await fn(session=None) == {"ok": 1}


# ---------------------------------------------------------------------------
# position_handlers.py & pretrade_math_handlers.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_position_and_pretrade_math_handlers_full(monkeypatch):
    ph = position_handlers.PositionToolHandlers(settings={"paper_trading": {"initial_balance": 10000.0}})

    # get_open_positions: MT5 error -> DB open positions (to_dict + plain attrs + missing symbol + price_current enrichment via client & DB) -> paper fallback -> DB error
    fake_client = SimpleNamespace(
        get_open_positions=AsyncMock(
            side_effect=[
                RuntimeError("mt5 down"),
                [
                    {"symbol": ""},
                    {
                        "symbol": "EURUSD",
                        "direction": "buy",
                        "entry_price": 1.1000,
                        "stop_loss": 1.0950,
                        "take_profit": 1.1100,
                        "lots": 0.1,
                    },
                ],
                [
                    {
                        "symbol": "EURUSD",
                        "direction": "sell",
                        "price_current": 1.1000,
                        "entry_price": 1.1020,
                        "pnl": 20.0,
                    }
                ],
            ]
        ),
        get_current_price=AsyncMock(side_effect=[RuntimeError("px err"), None, {"bid": 1.1050, "ask": 1.1052}]),
        get_orders=AsyncMock(side_effect=[RuntimeError("ord err"), [{"ticket": 1}]]),
        get_account_info=AsyncMock(
            side_effect=[
                RuntimeError("acc err"),
                {"balance": 5000.0, "equity": 5000.0},
                {"balance": 0.0, "equity": 0.0},
            ]
        ),
    )
    db_pos_rows = [
        SimpleNamespace(
            to_dict=lambda: {
                "ticket": 1,
                "symbol": "EURUSD",
                "direction": "buy",
                "entry_price": 1.1000,
                "stop_loss": 1.0950,
                "take_profit": 1.1100,
                "lots": 0.1,
            }
        ),
        SimpleNamespace(
            mt5_ticket=2,
            symbol="XAUUSD",
            direction="sell",
            volume=0.1,
            entry_price=2600.0,
            sl=2610.0,
            tp=2580.0,
            status="open",
            pnl=None,
        ),
    ]
    paper_rows = [
        SimpleNamespace(
            id=7,
            symbol="BTCUSD",
            direction="buy",
            requested_lot=0.05,
            entry_price=90000.0,
            stop_loss=89000.0,
            take_profit=92000.0,
            pnl_pct=1.0,
        ),
    ]
    fake_store = SimpleNamespace(
        list_open_positions=AsyncMock(side_effect=[db_pos_rows, [], RuntimeError("db err")]),
        list_open_paper_trades=AsyncMock(
            side_effect=[
                paper_rows,
                [
                    SimpleNamespace(pnl_usd=100.0, pnl_pct=None),
                    SimpleNamespace(pnl_usd=None, pnl_pct=2.0),
                    SimpleNamespace(pnl_usd=None, pnl_pct=None),
                ],
                RuntimeError("paper err"),
            ]
        ),
        get_latest_price_close=AsyncMock(side_effect=[RuntimeError("px db err"), 2595.0, 90500.0]),
        get_closed_paper_pnl_pct_sum=AsyncMock(return_value=5.0),
    )

    with patch(
        "monika.application.bootstrap.resolve_port",
        side_effect=lambda name, port: (
            fake_store if "store" in name else SimpleNamespace(get_broker_client=lambda *a, **kw: fake_client)
        ),
    ):
        pos_db = await ph.get_open_positions(session=SimpleNamespace())
        assert len(pos_db) == 2 and pos_db[1]["price_current"] == 2595.0

        pos_paper = await ph.get_open_positions(session=SimpleNamespace())
        assert len(pos_paper) == 2 and pos_paper[1]["price_current"] == 1.105

        fake_client.get_open_positions.side_effect = None
        fake_client.get_open_positions.return_value = []
        pos_paper2 = await ph.get_open_positions(session=SimpleNamespace())
        assert len(pos_paper2) == 1 and pos_paper2[0]["ticket"] == "PAPER-7"

        pos_err = await ph.get_open_positions(session=SimpleNamespace())
        assert pos_err == []

        assert await ph.get_pending_orders() == []
        assert await ph.get_pending_orders() == [{"ticket": 1}]

        # get_account_info: mt5 error -> paper calc, live ok, live zero -> paper error
        acc_paper = await ph.get_account_info(session=SimpleNamespace())
        assert acc_paper["mode"] == "paper_trading" and acc_paper["balance"] == 10500.0
        acc_live = await ph.get_account_info(session=SimpleNamespace())
        assert acc_live["balance"] == 5000.0
        acc_err = await ph.get_account_info(session=SimpleNamespace())
        assert acc_err["mode"] == "paper_trading"

        # Empty paper trades + position with price_current & without SL/TP/entry_price + closed_paper_pnl=None + price_info=None
        fake_store.list_open_positions.side_effect = None
        fake_store.list_open_positions.return_value = []
        fake_store.list_open_paper_trades.side_effect = None
        fake_store.list_open_paper_trades.return_value = []
        fake_client.get_open_positions.return_value = []
        assert await ph.get_open_positions(session=SimpleNamespace()) == []

        fake_client.get_open_positions.return_value = [
            {"symbol": "GBPUSD", "direction": "buy", "price_current": 1.2500}
        ]
        fake_client.get_current_price.side_effect = None
        fake_client.get_current_price.return_value = None
        pos_minimal = await ph.get_open_positions(session=SimpleNamespace())
        assert len(pos_minimal) == 1 and "stop_loss" not in pos_minimal[0]

        fake_store.get_closed_paper_pnl_pct_sum.return_value = None
        fake_client.get_account_info.side_effect = None
        fake_client.get_account_info.return_value = {"balance": 0.0}
        acc_none_sum = await ph.get_account_info(session=SimpleNamespace())
        assert acc_none_sum["balance"] == 10000.0
        assert (await ph.get_account_info(session=None))["balance"] == 10000.0

        with patch("monika.domain.risk.risk_gate.get_current_risk_state", AsyncMock(return_value={"halted": False})):
            assert (await ph.get_risk_state(session=None))["halted"] is False

    # client=None for get_open_positions, get_pending_orders, get_account_info
    with patch(
        "monika.application.bootstrap.resolve_port",
        side_effect=lambda name, port: (
            fake_store if "store" in name else SimpleNamespace(get_broker_client=lambda *a, **kw: None)
        ),
    ):
        fake_store.list_open_positions.side_effect = None
        fake_store.list_open_positions.return_value = [
            SimpleNamespace(to_dict=lambda: {"symbol": "USDJPY", "direction": "buy"})
        ]
        pos_noclient = await ph.get_open_positions(session=SimpleNamespace())
        assert len(pos_noclient) == 1
        assert await ph.get_pending_orders() == []
        assert (await ph.get_account_info(session=None))["mode"] == "paper_trading"

    # pretrade_math_handlers: _runtime(), settings=None, explicit position_sizer, get_spread_snapshot ok/spread/error, calculate_margin sync/async/unavailable
    emh = pretrade_math_handlers.ExecutionToolHandlers(settings={"k": 1})
    with (
        monkeypatch.context() as mp,
        patch("monika.application.bootstrap.resolve_shared_position_sizer", return_value=MagicMock()),
        patch("monika.domain.risk.position_sizing.calculate_lot_size", AsyncMock(return_value={"lots": 0.1})),
    ):
        mp.setattr(pretrade_math_handlers, "_runtime", MagicMock(side_effect=RuntimeError("no broker")))
        assert (await emh.calculate_position_size("EURUSD", 1.1, 1.09))["lots"] == 0.1
        assert (await emh.calculate_position_size("EURUSD", 1.1, 1.09, position_sizer=MagicMock()))["lots"] == 0.1
        emh_empty = pretrade_math_handlers.ExecutionToolHandlers(settings=None)
        assert (await emh_empty.calculate_position_size("EURUSD", 1.1, 1.09))["lots"] == 0.1

    with (
        patch(
            "monika.application.bootstrap.resolve_port",
            return_value=SimpleNamespace(
                get_broker_client=lambda s: SimpleNamespace(get_spread=AsyncMock(return_value={"spread": 0.9}))
            ),
        ),
        patch(
            "monika.application.analysis.tools.handlers.market_data_tools.handle_get_spread_snapshot",
            AsyncMock(return_value={"spread": 1.2}),
        ),
    ):
        assert (await emh.get_spread_snapshot("EURUSD"))["spread"] == 0.9
        assert (await emh.get_spread_snapshot("EURUSD", symbols=["EURUSD"]))["spread"] == 1.2

    with monkeypatch.context() as mp:
        mp.setattr(pretrade_math_handlers, "_runtime", lambda: SimpleNamespace(get_broker_client=lambda s: None))
        assert (await emh.get_spread_snapshot("EURUSD"))["status"] == "error"
        assert (await emh.calculate_margin("EURUSD", 0.1))["status"] == "error"

    sync_client = SimpleNamespace(calc_margin=lambda **kw: {"margin": 100.0})
    emh_sync = pretrade_math_handlers.ExecutionToolHandlers(mt5_client=sync_client)
    assert (await emh_sync.calculate_margin("EURUSD", 0.1))["margin"] == 100.0
    async_client = SimpleNamespace(calc_margin=AsyncMock(return_value={"margin": 55.0}))
    emh_async = pretrade_math_handlers.ExecutionToolHandlers(mt5_client=async_client)
    assert (await emh_async.calculate_margin("EURUSD", 0.1))["margin"] == 55.0


# ---------------------------------------------------------------------------
# sentiment_handlers.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sentiment_handlers_full(monkeypatch):
    now_dt = datetime(2026, 11, 24, 12, 0, 0, tzinfo=timezone.utc)
    with patch("monika.core.primitives.clock.now", return_value=now_dt):
        # _extract_sentiment_from_cached_json all branches
        assert sentiment_handlers._extract_sentiment_from_cached_json({}, "EURUSD") is None
        assert sentiment_handlers._extract_sentiment_from_cached_json({"timestamp": "bad-date"}, "EURUSD") is None
        assert (
            sentiment_handlers._extract_sentiment_from_cached_json(
                {"timestamp": (now_dt + timedelta(hours=1)).isoformat()}, "EURUSD"
            )
            is None
        )
        assert (
            sentiment_handlers._extract_sentiment_from_cached_json(
                {"timestamp": (now_dt - timedelta(days=10)).isoformat()}, "EURUSD"
            )
            is None
        )

        stale_ts = (now_dt - timedelta(hours=5)).replace(tzinfo=None).isoformat()
        res_sym = sentiment_handlers._extract_sentiment_from_cached_json(
            {"timestamp": stale_ts, "ratios": {"EURUSD": {"long": 60}}}, "EURUSD"
        )
        assert res_sym["stale"] is True and res_sym["cached"] is True

        res_single = sentiment_handlers._extract_sentiment_from_cached_json(
            {"timestamp": stale_ts, "symbol": "EURUSD", "long": 55}, "EURUSD"
        )
        assert res_single["stale"] is True

        fresh_ts = (now_dt - timedelta(minutes=10)).isoformat()
        assert (
            sentiment_handlers._extract_sentiment_from_cached_json(
                {"timestamp": stale_ts, "ratios": {"EURUSD": "not_dict"}}, "EURUSD"
            )
            is None
        )
        assert (
            sentiment_handlers._extract_sentiment_from_cached_json(
                {"timestamp": stale_ts, "symbol": "GBPUSD"}, "EURUSD"
            )
            is None
        )
        assert "stale" not in sentiment_handlers._extract_sentiment_from_cached_json(
            {"timestamp": fresh_ts, "symbol": "EURUSD"}, "EURUSD"
        )
        assert "stale" not in sentiment_handlers._extract_sentiment_from_cached_json(
            {"timestamp": fresh_ts, "ratios": {"EURUSD": {"long": 50}}}, ""
        )
        res_all_stale = sentiment_handlers._extract_sentiment_from_cached_json(
            {"timestamp": stale_ts, "ratios": {"EURUSD": {"long": 60}}}, ""
        )
        assert res_all_stale["stale"] is True
        assert sentiment_handlers._extract_sentiment_from_cached_json({"timestamp": stale_ts, "ratios": {}}, "") is None

    # _read_sentiment_cache exception, None value, res is None, & hit + _market_store/_runtime_port
    fake_store = SimpleNamespace(
        get_system_config_value=AsyncMock(
            side_effect=[
                RuntimeError("db"),
                None,
                "{bad_json",
                '{"timestamp": "2026-11-24T11:00:00+00:00", "ratios": {"EURUSD": {"long": 50}}}',
            ]
        ),
        list_recent_news_items_for_symbol=AsyncMock(
            side_effect=[
                [SimpleNamespace(title="T", source="S", url="U", published_at=now_dt)],
                RuntimeError("news err"),
            ]
        ),
    )
    with patch("monika.application.bootstrap.resolve_port", return_value=fake_store):
        assert sentiment_handlers._market_store() is fake_store
        assert sentiment_handlers._runtime_port() is fake_store

    sh = sentiment_handlers.SentimentToolHandlers()
    with monkeypatch.context() as mp, patch("monika.core.primitives.clock.now", return_value=now_dt):
        mp.setattr(sentiment_handlers, "_market_store", lambda: fake_store)
        assert (
            await sentiment_handlers._read_sentiment_cache(
                SimpleNamespace(), ["k1", "k_none", "k2", "k3"], "GBPUSD", "myfxbook"
            )
            is None
        )
        fake_store.get_system_config_value.side_effect = [
            '{"timestamp": "2026-11-24T11:00:00+00:00", "ratios": {"EURUSD": {"long": 50}}}'
        ]
        assert await sentiment_handlers._read_sentiment_cache(SimpleNamespace(), ["k3"], "EURUSD", "myfxbook") == {
            "long": 50,
            "cached": True,
        }

        # get_news_items: ok, error, no session
        assert (await sh.get_news_items("EURUSD", session=SimpleNamespace()))["count"] == 1
        assert (await sh.get_news_items("EURUSD", session=SimpleNamespace()))["status"] == "unavailable"
        assert (await sh.get_news_items("EURUSD", session=None))["status"] == "unavailable"

    # get_fear_greed: ok, error, no session
    fake_fg_fetcher = SimpleNamespace(fetch=AsyncMock(side_effect=[{"value": 50}, RuntimeError("fg fail")]))
    with monkeypatch.context() as mp, patch("asyncio.sleep", AsyncMock()):
        mp.setattr(
            sentiment_handlers,
            "_runtime_port",
            lambda: SimpleNamespace(create_data_fetcher=lambda *a, **kw: fake_fg_fetcher),
        )
        assert (await sh.get_fear_greed(session=SimpleNamespace()))["value"] == 50
        assert (await sh.get_fear_greed(session=SimpleNamespace()))["status"] == "unavailable"
        assert (await sh.get_fear_greed(session=None))["status"] == "unavailable"

    # get_retail_sentiment & get_fxssi_sentiment: cache hit, crypto branch, myfxbook -> fxssi fallback, re-check cache under lock, exception
    with monkeypatch.context() as mp:
        mp.setattr(sentiment_handlers, "_read_sentiment_cache", AsyncMock(return_value={"long": 70}))
        assert (await sh.get_retail_sentiment("EURUSD", session=SimpleNamespace()))["long"] == 70
        assert (await sh.get_fxssi_sentiment("EURUSD", session=SimpleNamespace()))["long"] == 70

    with monkeypatch.context() as mp:
        mp.setattr(
            sentiment_handlers,
            "_read_sentiment_cache",
            AsyncMock(side_effect=[RuntimeError("cache err"), {"long": 71}]),
        )
        mp.setattr(sentiment_handlers, "_runtime_port", lambda: SimpleNamespace(create_data_fetcher=MagicMock()))
        assert (await sh.get_retail_sentiment("EURUSD", session=SimpleNamespace()))["long"] == 71

    with monkeypatch.context() as mp:
        mp.setattr(
            sentiment_handlers,
            "_read_sentiment_cache",
            AsyncMock(side_effect=[RuntimeError("cache err"), {"long": 72}]),
        )
        mp.setattr(sentiment_handlers, "_runtime_port", lambda: SimpleNamespace(create_data_fetcher=MagicMock()))
        assert (await sh.get_fxssi_sentiment("EURUSD", session=SimpleNamespace()))["long"] == 72

    # Live fetchers: BTC -> binance, EURUSD -> myfxbook fail -> fxssi hit (cache under lock, then live, then exception)
    btc_fetcher = SimpleNamespace(fetch=AsyncMock(return_value={"btc": 1}))
    with monkeypatch.context() as mp:
        mp.setattr(sentiment_handlers, "_read_sentiment_cache", AsyncMock(return_value=None))
        mp.setattr(
            sentiment_handlers,
            "_runtime_port",
            lambda: SimpleNamespace(create_data_fetcher=lambda kind, **kw: btc_fetcher),
        )
        assert (await sh.get_retail_sentiment("BTCUSD", session=SimpleNamespace()))["btc"] == 1

    myfx_bad = SimpleNamespace(fetch=AsyncMock(return_value={"error": "blocked"}))
    fxssi_ok = SimpleNamespace(fetch=AsyncMock(return_value={"ratios": {"EURUSD": {"long": 80}}}))
    with monkeypatch.context() as mp:
        mp.setattr(sentiment_handlers, "_read_sentiment_cache", AsyncMock(return_value=None))
        mp.setattr(
            sentiment_handlers,
            "_runtime_port",
            lambda: SimpleNamespace(
                create_data_fetcher=lambda kind, **kw: myfx_bad if kind == "myfxbook_sentiment" else fxssi_ok
            ),
        )
        assert (await sh.get_retail_sentiment("EURUSD", session=SimpleNamespace()))["long"] == 80
        assert (await sh.get_fxssi_sentiment("EURUSD", session=SimpleNamespace()))["long"] == 80

    # Non-dict or missing symbol in ratios -> returns full res dict
    fxssi_plain = SimpleNamespace(fetch=AsyncMock(return_value={"source": "fxssi"}))
    with monkeypatch.context() as mp:
        mp.setattr(sentiment_handlers, "_read_sentiment_cache", AsyncMock(return_value=None))
        mp.setattr(
            sentiment_handlers,
            "_runtime_port",
            lambda: SimpleNamespace(
                create_data_fetcher=lambda kind, **kw: fxssi_plain if kind == "fxssi_sentiment" else myfx_bad
            ),
        )
        assert (await sh.get_retail_sentiment("GBPUSD", session=SimpleNamespace()))["source"] == "fxssi"
        assert (await sh.get_fxssi_sentiment("GBPUSD", session=SimpleNamespace()))["source"] == "fxssi"

    # Retail sentiment re-check cache under _FXSSI_LOCK
    with monkeypatch.context() as mp:
        mp.setattr(sentiment_handlers, "_read_sentiment_cache", AsyncMock(side_effect=[None, None, {"long": 90}]))
        mp.setattr(
            sentiment_handlers, "_runtime_port", lambda: SimpleNamespace(create_data_fetcher=lambda *a, **kw: myfx_bad)
        )
        assert (await sh.get_retail_sentiment("EURUSD", session=SimpleNamespace()))["long"] == 90

    # No session + myfxbook ratios hit + fxssi error return
    assert (await sh.get_retail_sentiment(session=None))["status"] == "unavailable"
    assert (await sh.get_fxssi_sentiment(session=None))["status"] == "unavailable"

    myfx_good = SimpleNamespace(fetch=AsyncMock(return_value={"ratios": {"EURUSD": {"long": 65}}}))
    with monkeypatch.context() as mp:
        mp.setattr(sentiment_handlers, "_read_sentiment_cache", AsyncMock(return_value=None))
        mp.setattr(
            sentiment_handlers,
            "_runtime_port",
            lambda: SimpleNamespace(create_data_fetcher=lambda kind, **kw: myfx_good),
        )
        assert (await sh.get_retail_sentiment("EURUSD", session=SimpleNamespace()))["long"] == 65
        assert (await sh.get_retail_sentiment("GBPUSD", session=SimpleNamespace()))["ratios"]["EURUSD"]["long"] == 65

    fxssi_err_res = SimpleNamespace(fetch=AsyncMock(return_value={"error": "blocked"}))
    with monkeypatch.context() as mp:
        mp.setattr(sentiment_handlers, "_read_sentiment_cache", AsyncMock(return_value=None))
        mp.setattr(
            sentiment_handlers,
            "_runtime_port",
            lambda: SimpleNamespace(
                create_data_fetcher=lambda kind, **kw: myfx_bad if kind == "myfxbook_sentiment" else fxssi_err_res
            ),
        )
        assert (await sh.get_retail_sentiment("EURUSD", session=SimpleNamespace()))["status"] == "unavailable"
        assert (await sh.get_fxssi_sentiment("EURUSD", session=SimpleNamespace()))["status"] == "unavailable"

    # Exception in live fetch
    with monkeypatch.context() as mp:
        mp.setattr(sentiment_handlers, "_read_sentiment_cache", AsyncMock(return_value=None))
        mp.setattr(
            sentiment_handlers,
            "_runtime_port",
            lambda: SimpleNamespace(create_data_fetcher=MagicMock(side_effect=RuntimeError("live fail"))),
        )
        assert (await sh.get_retail_sentiment("EURUSD", session=SimpleNamespace()))["status"] == "unavailable"
        assert (await sh.get_fxssi_sentiment("EURUSD", session=SimpleNamespace()))["status"] == "unavailable"

    # get_funding_rate & get_news_digest
    with (
        patch(
            "monika.application.analysis.tools.handlers.macro_tools.handle_get_funding_rate",
            AsyncMock(side_effect=[{"average_funding_rate": 0.01}, {"funding_rate": 0.02}]),
        ),
        patch(
            "monika.application.analysis.tools.handlers.news_tools.handle_get_news_digest",
            AsyncMock(return_value={"digest": "ok"}),
        ),
    ):
        fr = await sh.get_funding_rate()
        assert fr["funding_rate"] == 0.01
        fr2 = await sh.get_funding_rate()
        assert fr2["funding_rate"] == 0.02
        assert await sh.get_news_digest() == {"digest": "ok"}


# ---------------------------------------------------------------------------
# technical_handlers.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_technical_handlers_full():
    th = technical_handlers.TechnicalToolHandlers()

    # get_price_history: sync mt5_client vs async mt5_client vs handler fallback
    sync_cli = SimpleNamespace(get_rates=lambda **kw: [{"close": 1.1}])
    async_cli = SimpleNamespace(get_rates=AsyncMock(return_value=[{"close": 1.2}]))
    assert await th.get_price_history("EURUSD", mt5_client=sync_cli) == [{"close": 1.1}]
    assert await th.get_price_history("EURUSD", mt5_client=async_cli) == [{"close": 1.2}]

    with (
        patch(
            "monika.application.bootstrap.resolve_port", return_value=SimpleNamespace(get_broker_client=lambda s: None)
        ),
        patch(
            "monika.application.analysis.tools.handlers.market_data_tools.handle_get_price_history",
            AsyncMock(return_value={"bars": []}),
        ),
    ):
        assert technical_handlers._runtime_port() is not None
        assert await th.get_price_history("EURUSD") == {"bars": []}

    # get_atr: session with ATR_14, ATR fallback with 'atr' key, non-dict ATR, empty snapshot, no session
    with patch("monika.application.services.technical_indicator_service.TechnicalIndicatorService") as mock_svc_cls:
        mock_svc_cls.return_value.get_snapshot = AsyncMock(
            side_effect=[{"ATR": {"atr": 0.005}}, {"ATR": "nondict"}, None]
        )
        assert (await th.get_atr("EURUSD", session=SimpleNamespace()))["atr"] == 0.005
        assert (await th.get_atr("EURUSD", session=SimpleNamespace()))["atr"] is None
        assert (await th.get_atr("EURUSD", session=SimpleNamespace()))["atr"] is None
    assert (await th.get_atr("EURUSD", session=None))["status"] == "no_session"

    # get_smc_zones & get_structure_breaks (with session & without session)
    now_dt = datetime(2026, 11, 24, 12, 0, 0, tzinfo=timezone.utc)
    fake_store = SimpleNamespace(
        list_sr_zones=AsyncMock(return_value=[SimpleNamespace(price_high=1.2, price_low=1.1, strength=0.9)]),
        list_order_blocks=AsyncMock(
            return_value=[SimpleNamespace(price_high=1.2, price_low=1.1, direction="bull", mitigated_at=now_dt)]
        ),
        list_fvg_zones=AsyncMock(
            return_value=[SimpleNamespace(gap_high=1.2, gap_low=1.1, direction="bull", filled_at=now_dt)]
        ),
        list_structure_breaks=AsyncMock(
            return_value=[SimpleNamespace(type="BOS", direction="bull", price=1.15, formed_at="2026-11-24")]
        ),
    )
    with (
        patch("monika.application.bootstrap.resolve_port", return_value=fake_store),
        patch("monika.core.primitives.clock.now", return_value=now_dt),
    ):
        smc = await th.get_smc_zones("EURUSD", session=SimpleNamespace())
        assert smc["total_fvg_zones"] == 1
        sb = await th.get_structure_breaks("EURUSD", session=SimpleNamespace())
        assert sb["breaks"][0]["type"] == "BOS"
    assert (await th.get_smc_zones("EURUSD", session=None))["status"] == "no_session"
    assert (await th.get_structure_breaks("EURUSD", session=None))["status"] == "no_session"

    # Passthroughs
    with (
        patch(
            "monika.application.analysis.tools.handlers.market_data_tools.handle_get_market_quote",
            AsyncMock(return_value={"q": 1}),
        ),
        patch(
            "monika.application.analysis.tools.handlers.market_data_tools.handle_get_technical_indicators",
            AsyncMock(return_value={"ti": 1}),
        ),
        patch(
            "monika.application.analysis.tools.handlers.market_data_tools.handle_get_fibonacci_levels",
            AsyncMock(return_value={"fib": 1}),
        ),
        patch(
            "monika.application.analysis.tools.handlers.market_data_tools.handle_get_daily_range_context",
            AsyncMock(return_value={"dr": 1}),
        ),
        patch(
            "monika.application.analysis.tools.handlers.market_data_tools.handle_get_optimal_intraday_levels",
            AsyncMock(return_value={"opt": 1}),
        ),
        patch(
            "monika.application.analysis.tools.handlers.market_data_tools.handle_get_pivot_points",
            AsyncMock(return_value={"piv": 1}),
        ),
        patch(
            "monika.application.analysis.tools.handlers.market_data_tools.handle_get_ichimoku",
            AsyncMock(return_value={"ich": 1}),
        ),
        patch(
            "monika.application.analysis.tools.handlers.market_data_tools.handle_scan_chart_patterns",
            AsyncMock(return_value={"pat": 1}),
        ),
        patch(
            "monika.application.analysis.tools.handlers.market_data_tools.handle_get_seasonality",
            AsyncMock(return_value={"sea": 1}),
        ),
        patch(
            "monika.application.analysis.tools.handlers.market_data_tools.handle_get_divergences",
            AsyncMock(return_value={"div": 1}),
        ),
    ):
        assert await th.get_market_quote("EURUSD") == {"q": 1}
        assert await th.get_technical_indicators("EURUSD") == {"ti": 1}
        assert await th.get_fibonacci_levels("EURUSD") == {"fib": 1}
        assert await th.get_daily_range_context("EURUSD") == {"dr": 1}
        assert await th.get_optimal_intraday_levels("EURUSD") == {"opt": 1}
        assert await th.get_pivot_points("EURUSD") == {"piv": 1}
        assert await th.get_ichimoku("EURUSD") == {"ich": 1}
        assert await th.scan_chart_patterns("EURUSD") == {"pat": 1}
        assert await th.get_seasonality("EURUSD") == {"sea": 1}
        assert await th.get_divergences("EURUSD") == {"div": 1}
