"""Comprehensive unit and integration tests for Fase 3 core strategies and pipeline coexistence."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import monika.core.primitives.clock as clock
from monika.application.analysis.arbitration.signal_arbitrator import SignalArbitrator
from monika.application.analysis.strategies.asia_brk_metals import AsiaBrkMetalsStrategy
from monika.application.analysis.strategies.base_strategy import CandleDict, EdgeSignal, StrategyTier
from monika.application.analysis.strategies.connors_rsi2_equity import ConnorsRsi2EquityStrategy
from monika.application.analysis.strategies.evidence_store import StrategyEvidenceStore
from monika.application.analysis.strategies.metals_donchian_trend import MetalsDonchianTrendStrategy
from monika.application.analysis.strategies.pretrade_gate import evaluate_pretrade_gate
from monika.application.analysis.strategies.registry import StrategyRegistry
from monika.application.graph.nodes.execution_node import execution_node
from monika.application.graph.nodes.risk.quant_arbitration import run_quant_arbitration
from monika.application.scheduler.edge_strategy_runner import EdgeStrategyRunner
from monika.application.scheduler.graph_cycle_scheduler import GraphCycleScheduler
from monika.application.scheduler.market_data_scheduler import MarketDataScheduler
from monika.infrastructure.database.models import PaperTradeRecord, Position, PriceOHLCV, SystemConfig
from tests.conftest import create_mock_async_session


def _make_d1_series(
    days: int,
    start_price: float,
    step: float,
    end_dt: datetime,
    tail_closes: list[float] | None = None,
    spread_half: float = 1.2,
) -> list[CandleDict]:
    bars: list[CandleDict] = []
    # Build business days backwards so none collide with weekends
    day_list: list[datetime] = []
    cur = end_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    while len(day_list) < days:
        if cur.weekday() < 5:
            day_list.append(cur)
        cur -= timedelta(days=1)
    day_list.reverse()

    for idx, dt in enumerate(day_list):
        c = start_price + idx * step
        o = c - 0.5
        h = max(o, c) + spread_half
        lo = min(o, c) - spread_half
        bars.append(CandleDict(timestamp=dt, open=o, high=h, low=lo, close=c, volume=100000.0))

    if tail_closes:
        offset = len(bars) - len(tail_closes)
        for i, tc in enumerate(tail_closes):
            b = bars[offset + i]
            prev_c = bars[offset + i - 1].close if offset + i > 0 else tc
            bars[offset + i] = CandleDict(
                timestamp=b.timestamp,
                open=prev_c,
                high=max(prev_c, tc) + max(1.5, spread_half),
                low=min(prev_c, tc) - max(1.5, spread_half),
                close=tc,
                volume=100000.0,
            )
    return bars


@pytest.mark.asyncio
async def test_connors_rsi2_equity_causal_signal_and_guards():
    strat = ConnorsRsi2EquityStrategy(settings={"trading": {"decision_mode": "hybrid"}})
    nyse_open_utc = datetime(2026, 1, 15, 14, 35, tzinfo=timezone.utc)  # 09:35 ET (EST)
    prior_close_dt = datetime(2026, 1, 14, 0, 0, tzinfo=timezone.utc)

    # Stock uptrend over 160 D1 bars then 3-day sharp RSI(2) capitulation still above SMA150 (~135)
    eq_bars = _make_d1_series(
        160,
        start_price=100.0,
        step=0.45,
        end_dt=prior_close_dt,
        tail_closes=[171.0, 165.0, 158.0],
        spread_half=3.2,
    )
    # Include a forming "today" bar that must be ignored for closed indicator computation
    eq_bars.append(CandleDict(timestamp=nyse_open_utc, open=158.5, high=159.0, low=158.0, close=158.5, volume=5000.0))
    spx_bars = _make_d1_series(
        60, start_price=5000.0, step=15.0, end_dt=prior_close_dt, tail_closes=[5860.0, 5810.0, 5740.0]
    )
    fake_macro = MagicMock(
        get_vix_series=AsyncMock(return_value=[{"close": 16.5}]),
        has_upcoming_high_impact_event=AsyncMock(return_value=False),
        has_active_earnings_blackout=AsyncMock(return_value=False),
    )

    async def _fake_hist(session, symbol, timeframe, limit, as_of=None, closed_only=True):
        if symbol == "US500":
            return spx_bars
        return eq_bars

    settings = {
        "trading": {
            "decision_mode": "hybrid",
            "quant_universe": ["#ABBV"],
            "risk": {"min_rr_ratio": 1.5},
            "_live_ticks": {
                "#ABBV": {"bid": 155.9, "ask": 156.0},
                "US500": {"bid": 5739.0, "ask": 5740.0},
            },
        }
    }

    with (
        patch.object(strat, "get_historical_candles", side_effect=_fake_hist),
        patch(
            "monika.application.analysis.strategies.connors_rsi2_equity.get_macro_data_port", return_value=fake_macro
        ),
    ):
        sig = await strat.evaluate(create_mock_async_session(), "#ABBV", settings=settings, as_of=nyse_open_utc)

    assert sig.valid is True
    assert sig.direction == "buy"
    assert sig.stop_loss is not None and sig.stop_loss > 0
    assert sig.take_profit is not None and sig.take_profit > sig.entry_price
    assert (sig.take_profit - sig.entry_price) >= 1.5 * (sig.entry_price - sig.stop_loss)
    assert sig.exit_style == "equity_sma5_d1"
    assert sig.meta["slot_decay_eligible"] is True
    assert sig.meta["trend_aligned_pullback"] is True
    assert sig.meta["macro_gate_exempt"] is True
    assert sig.meta["pretrade_profile"] == "equity_d1_mr"
    assert sig.meta["trailing_override"]["mode"] == "equity_sma5_d1"

    # Outside NYSE cash open (e.g. 11:00 ET = 16:00 UTC) must reject
    outside_utc = datetime(2026, 1, 15, 16, 0, tzinfo=timezone.utc)
    with patch.object(strat, "get_historical_candles", side_effect=_fake_hist):
        sig_out = await strat.evaluate(create_mock_async_session(), "#ABBV", settings=settings, as_of=outside_utc)
    assert sig_out.valid is False
    assert "Outside NYSE cash open" in sig_out.rationale

    # Split anomaly (>35% jump in recent 5 D1 bars) must reject
    split_eq = _make_d1_series(
        160, start_price=100.0, step=0.45, end_dt=prior_close_dt, tail_closes=[170.0, 240.0, 158.0]
    )
    with patch.object(
        strat,
        "get_historical_candles",
        side_effect=lambda sess, sym, tf, lim, as_of=None, closed_only=True: spx_bars if sym == "US500" else split_eq,
    ):
        sig_split = await strat.evaluate(create_mock_async_session(), "#ABBV", settings=settings, as_of=nyse_open_utc)
    assert sig_split.valid is False
    assert "Split/anomaly" in sig_split.rationale

    # Large opening gap (> 1.5 * ATR14) must reject
    gap_settings = {
        "trading": {
            "decision_mode": "hybrid",
            "quant_universe": ["#ABBV"],
            "risk": {"min_rr_ratio": 1.5},
            "_live_ticks": {
                "#ABBV": {"bid": 195.0, "ask": 195.1},
                "US500": {"bid": 5739.0, "ask": 5740.0},
            },
        }
    }
    with patch.object(strat, "get_historical_candles", side_effect=_fake_hist):
        sig_gap = await strat.evaluate(create_mock_async_session(), "#ABBV", settings=gap_settings, as_of=nyse_open_utc)
    assert sig_gap.valid is False
    assert "gap" in sig_gap.rationale.lower()


@pytest.mark.asyncio
async def test_connors_rsi2_mt5_midnight_and_broker_shifted_d1_causality():
    from datetime import date
    from monika.application.analysis.strategies.connors_rsi2_equity import _bar_et_date

    # Verify MT5 midnight UTC and UTC+2/+3 broker-shifted D1 timestamps map to exact NYSE date
    assert _bar_et_date(
        CandleDict(timestamp=datetime(2026, 1, 15, 0, 0, tzinfo=timezone.utc), open=1, high=1, low=1, close=1)
    ) == date(2026, 1, 15)
    assert _bar_et_date(
        CandleDict(timestamp=datetime(2026, 1, 14, 22, 0, tzinfo=timezone.utc), open=1, high=1, low=1, close=1)
    ) == date(2026, 1, 15)
    assert _bar_et_date(
        CandleDict(timestamp=datetime(2026, 1, 15, 14, 35, tzinfo=timezone.utc), open=1, high=1, low=1, close=1)
    ) == date(2026, 1, 15)

    strat = ConnorsRsi2EquityStrategy(settings={"trading": {"decision_mode": "hybrid"}})
    nyse_open_utc = datetime(2026, 1, 15, 14, 35, tzinfo=timezone.utc)  # 09:35 ET
    prior_close_dt = datetime(2026, 1, 14, 0, 0, tzinfo=timezone.utc)
    spx_bars = _make_d1_series(
        60, start_price=5000.0, step=15.0, end_dt=prior_close_dt, tail_closes=[5860.0, 5810.0, 5740.0]
    )
    fake_macro = MagicMock(
        get_vix_series=AsyncMock(return_value=[{"close": 16.5}]),
        has_upcoming_high_impact_event=AsyncMock(return_value=False),
        has_active_earnings_blackout=AsyncMock(return_value=False),
    )

    # Prior closed D1 series ends in strong rally (RSI2 > 20), but forming "today" 00:00 UTC bar collapses to 120.
    # Strategy MUST NOT peek at today's forming bar close (would trigger false signal if leaked).
    eq_no_pullback = _make_d1_series(160, start_price=100.0, step=0.45, end_dt=prior_close_dt)
    eq_with_today_midnight = eq_no_pullback + [
        CandleDict(
            timestamp=datetime(2026, 1, 15, 0, 0, tzinfo=timezone.utc),
            open=171.5,
            high=172.0,
            low=120.0,
            close=120.0,
            volume=1000.0,
        )
    ]
    settings = {
        "trading": {
            "decision_mode": "hybrid",
            "quant_universe": ["#ABBV"],
            "risk": {"min_rr_ratio": 1.5},
            "_live_ticks": {"US500": {"bid": 5739.0, "ask": 5740.0}},
        }
    }

    with (
        patch.object(
            strat,
            "get_historical_candles",
            side_effect=lambda sess, sym, tf, lim, as_of=None, closed_only=True: (
                spx_bars if sym == "US500" else eq_with_today_midnight
            ),
        ),
        patch(
            "monika.application.analysis.strategies.connors_rsi2_equity.get_macro_data_port", return_value=fake_macro
        ),
    ):
        sig = await strat.evaluate(create_mock_async_session(), "#ABBV", settings=settings, as_of=nyse_open_utc)
    assert sig.valid is False
    assert "Connors RSI(2)" in sig.rationale

    # Conversely, when prior closed bars DO pull back, today's 22:00 UTC (UTC+2 server midnight) forming bar
    # supplies entry open (not close) without lookahead rejection.
    eq_pullback = _make_d1_series(
        160,
        start_price=100.0,
        step=0.45,
        end_dt=prior_close_dt,
        tail_closes=[171.0, 165.0, 158.0],
        spread_half=3.2,
    ) + [
        CandleDict(
            timestamp=datetime(2026, 1, 14, 22, 0, tzinfo=timezone.utc),
            open=156.0,
            high=165.0,
            low=155.8,
            close=164.0,
            volume=1000.0,
        )
    ]
    with (
        patch.object(
            strat,
            "get_historical_candles",
            side_effect=lambda sess, sym, tf, lim, as_of=None, closed_only=True: (
                spx_bars if sym == "US500" else eq_pullback
            ),
        ),
        patch(
            "monika.application.analysis.strategies.connors_rsi2_equity.get_macro_data_port", return_value=fake_macro
        ),
    ):
        sig_ok = await strat.evaluate(create_mock_async_session(), "#ABBV", settings=settings, as_of=nyse_open_utc)
    assert sig_ok.valid is True
    assert sig_ok.entry_price == 156.0


@pytest.mark.asyncio
async def test_asia_brk_metals_and_donchian_trend_signals():
    # Test AsiaBrkMetalsStrategy on XAUUSD at 06:32 UTC after clean Asia range 01:00-05:59 UTC
    now_utc = datetime(2026, 1, 15, 6, 32, tzinfo=timezone.utc)
    m15_bars: list[CandleDict] = []
    # Prior bars + 01:00-05:45 UTC Asia range [2600, 2608]
    t = datetime(2026, 1, 14, 21, 0, tzinfo=timezone.utc)
    while t < datetime(2026, 1, 15, 6, 15, tzinfo=timezone.utc):
        # Range bounded inside [2600, 2608] with reasonable ATR
        m15_bars.append(CandleDict(timestamp=t, open=2603.0, high=2608.0, low=2600.0, close=2605.0, volume=100.0))
        t += timedelta(minutes=15)
    # 06:15 UTC closed M15 candle breaking above 2608 cleanly with zero gap
    m15_bars.append(
        CandleDict(
            timestamp=datetime(2026, 1, 15, 6, 15, tzinfo=timezone.utc),
            open=2605.2,
            high=2612.0,
            low=2605.0,
            close=2611.0,
            volume=150.0,
        )
    )
    # Forming 06:30 UTC bar must be excluded causally
    m15_bars.append(
        CandleDict(
            timestamp=datetime(2026, 1, 15, 6, 30, tzinfo=timezone.utc),
            open=2611.0,
            high=2615.0,
            low=2610.0,
            close=2614.0,
            volume=50.0,
        )
    )

    h4_bars = [
        CandleDict(
            timestamp=datetime(2026, 1, 10, 0, 0, tzinfo=timezone.utc) + timedelta(hours=4 * i),
            open=2590.0 + i * 0.5,
            high=2600.0 + i * 0.5,
            low=2588.0 + i * 0.5,
            close=2595.0 + i * 0.5,
            volume=500.0,
        )
        for i in range(25)
    ]
    d1_bars = _make_d1_series(
        265, start_price=1950.0, step=2.5, end_dt=datetime(2026, 1, 14, 0, 0, tzinfo=timezone.utc)
    )

    asia_strat = AsiaBrkMetalsStrategy(settings={"trading": {"decision_mode": "hybrid"}})

    async def _hist_asia(session, symbol, tf, limit, as_of=None, closed_only=True):
        if tf == "M15":
            return m15_bars
        if tf == "H4":
            return h4_bars
        return d1_bars

    with patch.object(asia_strat, "get_historical_candles", side_effect=_hist_asia):
        asia_sig = await asia_strat.evaluate(create_mock_async_session(), "XAUUSD", as_of=now_utc)

    assert asia_sig.valid is True
    assert asia_sig.direction == "buy"
    assert asia_sig.exit_style == "metals_m15_be65"
    assert asia_sig.stop_loss is not None and asia_sig.take_profit is not None
    assert asia_sig.meta["pretrade_profile"] == "metals_m15_brk"

    # Test MetalsDonchianTrendStrategy H4 shift(1) causal breakout at 08:05 UTC
    don_now = datetime(2026, 1, 15, 8, 5, tzinfo=timezone.utc)
    don_h4: list[CandleDict] = []
    # 25 closed H4 bars ending 04:00 UTC (last closed bar) where prior highs capped at 2620, final closed breaks 2630
    base_h4_start = datetime(2026, 1, 11, 0, 0, tzinfo=timezone.utc)
    for i in range(25):
        bts = base_h4_start + timedelta(hours=4 * i)
        if i == 24:
            # 04:00 UTC bar closed at 08:00 UTC breaking Donchian(20) shift(1) high
            don_h4.append(CandleDict(timestamp=bts, open=2618.0, high=2632.0, low=2617.0, close=2630.5, volume=400.0))
        else:
            don_h4.append(CandleDict(timestamp=bts, open=2605.0, high=2620.0, low=2600.0, close=2617.5, volume=400.0))

    don_strat = MetalsDonchianTrendStrategy(settings={"trading": {"decision_mode": "hybrid"}})
    fake_macro_don = MagicMock(
        get_vix_series=AsyncMock(return_value=[{"close": 16.5}]),
        get_latest_dxy=AsyncMock(return_value=[{"close": 100.0}] * 50),
        has_upcoming_high_impact_event=AsyncMock(return_value=False),
    )
    with (
        patch.object(
            don_strat,
            "get_historical_candles",
            side_effect=lambda sess, sym, tf, lim, as_of=None, closed_only=True: don_h4 if tf == "H4" else d1_bars,
        ),
        patch(
            "monika.application.analysis.strategies.metals_donchian_trend.get_macro_data_port",
            return_value=fake_macro_don,
        ),
    ):
        don_sig = await don_strat.evaluate(create_mock_async_session(), "XAUUSD", as_of=don_now)

    assert don_sig.valid is True
    assert don_sig.direction == "buy"
    assert don_sig.exit_style == "metals_h4_ema20_trail"
    assert don_sig.meta["pretrade_profile"] == "metals_h4_don20"
    assert don_sig.stop_loss is not None and don_sig.take_profit is not None
    sl_d = abs(don_sig.entry_price - don_sig.stop_loss)
    tp_d = abs(don_sig.take_profit - don_sig.entry_price)
    assert tp_d == pytest.approx(5.0 * sl_d, abs=0.05)


@pytest.mark.asyncio
async def test_registry_symbol_key_parsing_isolation_and_evidence_store(tmp_path):
    # Dynamic param key parsing supports 1-2 char tickers and #/#.US suffixes
    rows = [
        SystemConfig(key="strategy_params_connors_rsi2_equity_#A", value=json.dumps({"rsi_entry_max": 12.0})),
        SystemConfig(key="strategy_params_connors_rsi2_equity_#ADM.US", value=json.dumps({"rsi_entry_max": 14.0})),
        SystemConfig(key="strategy_params_connors_rsi2_equity_F", value=json.dumps({"rsi_entry_max": 11.0})),
    ]
    mock_sess = create_mock_async_session()
    sc1 = MagicMock()
    sc1.scalars.return_value.all.return_value = rows
    sc_empty = MagicMock()
    sc_empty.scalars.return_value.all.return_value = []
    mock_sess.execute.side_effect = [sc1, sc_empty, sc_empty]

    with patch("monika.application.analysis.strategies.decay_monitor.get_strategy_decay_monitor") as mock_dec:
        mock_dec.return_value.load_from_db = AsyncMock()
        await StrategyRegistry.load_dynamic_parameters(mock_sess)

    assert StrategyRegistry._dynamic_symbol_params[("connors_rsi2_equity", "#A")]["rsi_entry_max"] == 12.0
    assert StrategyRegistry._dynamic_symbol_params[("connors_rsi2_equity", "#ADM.US")]["rsi_entry_max"] == 14.0
    assert StrategyRegistry._dynamic_symbol_params[("connors_rsi2_equity", "F")]["rsi_entry_max"] == 11.0

    # StrategyEvidenceStore multi-symbol preservation + seeded production evidence validation
    ev_file = tmp_path / "ev.json"
    ev_file.write_text(
        json.dumps(
            [
                {
                    "strategy_id": "asia_brk_metals",
                    "symbol": "XAUUSD",
                    "timeframe": "M15",
                    "total_trades": 400,
                    "win_rate": 0.65,
                    "profit_factor": 2.1,
                    "sharpe_ratio": 2.4,
                    "sortino_ratio": 3.0,
                    "calmar_ratio": 2.5,
                    "max_drawdown": 0.12,
                    "t_statistic": 5.2,
                    "p_value": 0.0001,
                    "break_even_fee_bps": 18.0,
                    "last_validated": "2026-11-15T00:00:00+00:00",
                    "is_reliable": True,
                    "validation_status": "FRESH",
                },
                {
                    "strategy_id": "asia_brk_metals",
                    "symbol": "XAGUSD",
                    "timeframe": "M15",
                    "total_trades": 320,
                    "win_rate": 0.62,
                    "profit_factor": 1.9,
                    "sharpe_ratio": 2.0,
                    "sortino_ratio": 2.6,
                    "calmar_ratio": 2.1,
                    "max_drawdown": 0.14,
                    "t_statistic": 4.5,
                    "p_value": 0.0001,
                    "break_even_fee_bps": 15.0,
                    "last_validated": "2026-11-15T00:00:00+00:00",
                    "is_reliable": True,
                    "validation_status": "FRESH",
                },
            ]
        ),
        encoding="utf-8",
    )
    store = StrategyEvidenceStore(ev_file)
    assert store.get_evidence("asia_brk_metals", "XAUUSD").symbol == "XAUUSD"
    assert store.get_evidence("asia_brk_metals", "XAGUSD").symbol == "XAGUSD"

    prod_store = StrategyEvidenceStore()
    for sid in ("connors_rsi2_equity", "asia_brk_metals", "metals_donchian_trend"):
        eligible, msg = prod_store.validate_strategy_for_trade(sid)
        assert eligible is True, f"{sid} failed evidence check: {msg}"


@pytest.mark.asyncio
async def test_market_data_scheduler_two_tier_d1_only_batching(db_session):
    settings = {
        "trading": {
            "asset_universe": ["XAUUSD"],
            "quant_universe": ["#A", "#ABBV", "#ADM.US"],
            "mt5": {"timeframes": ["M15", "H1", "H4", "D1"]},
        }
    }
    mock_mt5 = AsyncMock()
    mock_mt5.ensure_connected.return_value = True
    mock_mt5.fetch_and_save_all.return_value = {}
    mock_mt5.get_current_price.return_value = None

    sched = MarketDataScheduler(settings=settings, mt5_client=mock_mt5)
    open_utc = datetime(2026, 1, 15, 14, 35, tzinfo=timezone.utc)  # 09:35 ET open slot

    with (
        patch("monika.application.scheduler.market_data_scheduler.datetime") as mock_dt,
        patch("monika.application.scheduler.market_data_scheduler.TechnicalIndicatorCalculator") as mock_calc_cls,
        patch("monika.application.scheduler.market_data_scheduler.MarketStructureAnalyzer") as mock_ana_cls,
    ):
        mock_dt.now.return_value = open_utc
        mock_dt.side_effect = lambda *a, **k: datetime(*a, **k)

        calc_inst = AsyncMock()
        calc_inst.compute_all_symbols.return_value = {}
        mock_calc_cls.return_value = calc_inst

        ana_inst = AsyncMock()
        ana_inst.analyze_all.return_value = {}
        mock_ana_cls.return_value = ana_inst

        res = await sched.sync_now(session=db_session)

    assert res["status"] == "success"
    # Tier-2 fetched D1 only (never M15 or MarketStructureAnalyzer)
    tier2_fetch_calls = [c for c in mock_mt5.fetch_and_save_all.call_args_list if c.kwargs.get("timeframes") == ["D1"]]
    assert len(tier2_fetch_calls) == 1
    assert set(tier2_fetch_calls[0].kwargs["symbols"]) == {"#A", "#ABBV", "#ADM.US", "US500"}
    # MarketStructureAnalyzer ran ONLY on Tier-1 ["XAUUSD"]
    mock_ana_cls.return_value.analyze_all.assert_awaited_once_with(["XAUUSD"], ["M15", "H1", "H4", "D1"])
    # Second call in same slot skips duplicate Tier-2 ingestion
    mock_mt5.fetch_and_save_all.reset_mock()
    with (
        patch("monika.application.scheduler.market_data_scheduler.datetime") as mock_dt,
        patch("monika.application.scheduler.market_data_scheduler.TechnicalIndicatorCalculator") as mock_calc_cls,
        patch("monika.application.scheduler.market_data_scheduler.MarketStructureAnalyzer") as mock_ana_cls,
    ):
        mock_dt.now.return_value = open_utc
        mock_calc_cls.return_value.compute_all_symbols = AsyncMock(return_value={})
        mock_ana_cls.return_value.analyze_all = AsyncMock(return_value={})
        await sched.sync_now(session=db_session)
    tier2_again = [c for c in mock_mt5.fetch_and_save_all.call_args_list if c.kwargs.get("timeframes") == ["D1"]]
    assert tier2_again == []


@pytest.mark.asyncio
async def test_edge_strategy_runner_parallel_metals_and_trailing_payload(db_session):
    # Seed an open AsiaBrkMetals position on XAUUSD; MetalsDonchianTrend must STILL execute on XAUUSD!
    pos = Position(
        symbol="XAUUSD",
        direction="buy",
        volume=0.05,
        entry_price=2610.0,
        stop_loss=2595.0,
        take_profit=2635.0,
        mt5_ticket=99001,
        status="open",
        is_paper=True,
        source_strategy_id="asia_brk_metals",
    )
    db_session.add(pos)
    await db_session.commit()

    settings = {
        "trading": {
            "decision_mode": "hybrid",
            "paper_trading": {"enabled": True},
            "asset_universe": ["XAUUSD"],
            "quant_universe": ["#ABBV"],
        }
    }
    runner = EdgeStrategyRunner(settings=settings, execution_service=MagicMock())

    sig_asia = EdgeSignal(
        strategy_id="asia_brk_metals",
        symbol="XAUUSD",
        direction="buy",
        valid=True,
        confidence=0.78,
        entry_price=2611.0,
        stop_loss=2596.0,
        take_profit=2634.0,
        meta={"pretrade_profile": "metals_m15_brk"},
    )
    sig_don = EdgeSignal(
        strategy_id="metals_donchian_trend",
        symbol="XAUUSD",
        direction="buy",
        valid=True,
        confidence=0.80,
        entry_price=2630.0,
        stop_loss=2615.0,
        take_profit=2705.0,
        meta={
            "pretrade_profile": "metals_h4_don20",
            "macro_gate_exempt": True,
            "trailing_override": {"mode": "metals_h4_ema20_trail", "skip_trade_plan": True},
        },
    )

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def _sess_ctx():
        yield db_session

    async def _fake_eval(sess, sym, st, current_regime=None):
        return [sig_asia, sig_don] if sym == "XAUUSD" else []

    routed_states: list[dict] = []

    class _RecordingGraph:
        async def ainvoke(self, state, config=None):
            routed_states.append(state)
            return state

    with (
        patch("monika.application.scheduler.edge_strategy_runner.get_session", _sess_ctx),
        patch(
            "monika.application.scheduler.edge_strategy_runner.validate_data_freshness",
            AsyncMock(return_value={"ready": True, "errors": []}),
        ),
        patch(
            "monika.application.scheduler.edge_strategy_runner.StrategyRegistry.evaluate_all",
            side_effect=_fake_eval,
        ),
        patch(
            "monika.application.scheduler.edge_strategy_runner.evaluate_pretrade_gate",
            AsyncMock(return_value=(True, "ok")),
        ),
        patch("monika.application.graph.reactive_graph.get_reactive_graph", return_value=_RecordingGraph()),
    ):
        await runner.run_once()

    # asia_brk_metals blocked by its own open Position on XAUUSD, metals_donchian_trend proceeds!
    assert len(routed_states) == 1
    analyses = routed_states[0]["event_data"]["analyses"]
    assert len(analyses) == 1
    assert analyses[0].source_strategy_id == "metals_donchian_trend"


@pytest.mark.asyncio
async def test_pretrade_gate_arbitrator_decision_mode_and_execution_node():
    # 1. PreTradeGate passes equity_d1_mr within 20% spread floor and rejects wide spread
    eq_sig_ok = EdgeSignal(
        strategy_id="connors_rsi2_equity",
        symbol="#ABBV",
        direction="buy",
        valid=True,
        confidence=0.82,
        entry_price=150.0,
        stop_loss=142.0,  # SL dist = 8.0, RT cost ~0.075 (0.9% << 20%)
        take_profit=162.5,
        meta={"pretrade_profile": "equity_d1_mr"},
    )
    ok, reason = await evaluate_pretrade_gate(
        create_mock_async_session(),
        "#ABBV",
        {"trading": {"risk": {"rollover_protection_enabled": False}}},
        "mean_reversion_equity",
        as_of=datetime(2026, 1, 15, 14, 35, tzinfo=timezone.utc),
        signal=eq_sig_ok,
    )
    assert ok is True and reason == "ok:equity_d1_mr"

    # Spread-survival floor STILL blocks unsafe tight SL even with pretrade_profile
    eq_sig_tight = EdgeSignal(
        strategy_id="connors_rsi2_equity",
        symbol="#ABBV",
        direction="buy",
        valid=True,
        confidence=0.82,
        entry_price=150.0,
        stop_loss=149.85,  # 0.15 SL dist; RT cost >= 0.075 -> > 20%
        take_profit=150.30,
        meta={"pretrade_profile": "equity_d1_mr"},
    )
    ok_tight, reason_tight = await evaluate_pretrade_gate(
        create_mock_async_session(),
        "#ABBV",
        {"trading": {"risk": {"rollover_protection_enabled": False}}},
        "mean_reversion_equity",
        as_of=datetime(2026, 1, 15, 14, 35, tzinfo=timezone.utc),
        signal=eq_sig_tight,
    )
    assert ok_tight is False and "spread_survival_floor_breached" in reason_tight

    # 2. SignalArbitrator allows trend_aligned_pullback=True during trending_bullish regime
    arb_hybrid = SignalArbitrator({"trading": {"decision_mode": "hybrid"}})
    res_trend = await arb_hybrid.arbitrate(
        session=None,
        symbol="#ABBV",
        quant_signal=EdgeSignal(
            strategy_id="connors_rsi2_equity",
            symbol="#ABBV",
            direction="buy",
            valid=True,
            confidence=0.82,
            entry_price=150.0,
            stop_loss=142.0,
            take_profit=162.5,
            tags=["mean_reversion"],
            meta={"trend_aligned_pullback": True, "pretrade_profile": "equity_d1_mr"},
        ),
        llm_decision={"decision": "wait", "confidence": 0.5, "rationale": "neutral"},
        regime_info={"regime": "trending_bullish"},
        timesfm_skew=0.25,
    )
    assert res_trend.decision == "buy"

    # 3. SignalArbitrator in quant_profile bypasses stale LLM wait without requiring FR-3.5 skew
    arb_q = SignalArbitrator({"trading": {"decision_mode": "quant_profile"}})
    res_q = await arb_q.arbitrate(
        session=None,
        symbol="XAUUSD",
        quant_signal=eq_sig_ok,
        llm_decision={"decision": "wait", "confidence": 0.5, "rationale": "neutral"},
        regime_info={"regime": "normal"},
        timesfm_skew=0.0,
    )
    assert res_q.decision == "buy"
    assert res_q.selected_source == "quant"

    # 4. GraphCycleScheduler skips periodic LLM cycle in quant_profile when not forced
    sched_q = GraphCycleScheduler.__new__(GraphCycleScheduler)
    sched_q.settings = {"trading": {"decision_mode": "quant_profile"}}
    sched_res = await sched_q.run_once(forced=False)
    assert sched_res["status"] == "skipped"
    assert sched_res["reason"] == "decision_mode_quant_profile"

    # 5. run_quant_arbitration skips in ai_only mode
    dummy_sched = MagicMock()
    dummy_sched.settings = {"trading": {"decision_mode": "ai_only"}}
    act_in = [("XAUUSD", {"decision": "buy"})]
    filtered, rejected = await run_quant_arbitration(dummy_sched, act_in, {}, {})
    assert filtered == act_in and rejected == []


@pytest.mark.asyncio
async def test_technical_indicator_service_skips_ffill_on_equity_cfd(db_session):
    from monika.application.services.technical_indicator_service import TechnicalIndicatorService

    # Two non-adjacent trading days (Friday + Monday across weekend); no synthetic Sat/Sun rows may appear
    fri = datetime(2026, 1, 9, 0, 0, tzinfo=timezone.utc)
    mon = datetime(2026, 1, 12, 0, 0, tzinfo=timezone.utc)
    db_session.add_all(
        [
            PriceOHLCV(
                symbol="#ABBV",
                timeframe="D1",
                timestamp=fri,
                open=140.0,
                high=142.0,
                low=139.0,
                close=141.0,
                volume=100.0,
            ),
            PriceOHLCV(
                symbol="#ABBV",
                timeframe="D1",
                timestamp=mon,
                open=142.0,
                high=145.0,
                low=141.0,
                close=144.0,
                volume=120.0,
            ),
        ]
    )
    await db_session.commit()

    svc = TechnicalIndicatorService(db_session, {})
    df = await svc._load_ohlcv("#ABBV", "D1", as_of=datetime(2026, 1, 13, 0, 0, tzinfo=timezone.utc))
    assert df is not None
    assert len(df) == 2


@pytest.mark.asyncio
async def test_mt5_poll_ticks_chunks_at_48_max():
    from types import SimpleNamespace
    from monika.infrastructure.brokers.mt5.client import MT5Client

    client = MT5Client()
    ticks_fetched: list[str] = []

    def _fake_tick(sym: str):
        ticks_fetched.append(sym)
        return SimpleNamespace(bid=1.0, ask=1.0, last=1.0, time=1700000000)

    try:
        with (
            patch("MetaTrader5.symbol_info", create=True, return_value=SimpleNamespace(visible=True)),
            patch("MetaTrader5.symbol_select", create=True, return_value=True),
            patch("MetaTrader5.symbol_info_tick", create=True, side_effect=_fake_tick),
        ):
            res = await client._poll_ticks([f"SYM{i}" for i in range(100)], chunk_size=120)
        assert len(res) == 100
        assert len(ticks_fetched) == 100
    finally:
        await client.disconnect()


@pytest.mark.asyncio
async def test_execution_node_outside_hours_wr_exempt_and_trailing_forward(db_session):
    from monika.infrastructure.database.models import AssetAnalysis

    now_dt = datetime(2026, 1, 15, 6, 15, tzinfo=timezone.utc)  # Outside 07..22 UTC, valid AsiaBrk time
    ana = AssetAnalysis(
        symbol="XAUUSD",
        generated_at=now_dt,
        decision="buy",
        confidence=0.82,
        entry_zone=json.dumps({"type": "market", "price": 2610.0}),
        price_at_analysis=2610.0,
        stop_loss=2595.0,
        take_profit=2635.0,
        decision_source="edge_registry",
        source_strategy_id="asia_brk_metals",
    )
    db_session.add(ana)
    await db_session.commit()
    await db_session.refresh(ana)

    mock_exec_res = MagicMock()
    mock_exec_res.executed = True
    mock_exec_res.risk_approved = True
    mock_exec_res.summary.return_value = "EXECUTED [XAUUSD] BUY"

    mock_sched = MagicMock()
    mock_sched.settings = {
        "trading": {
            "auto_execute": True,
            "auto_execute_min_confidence": 0.60,
            "schedule": {"active_hours_start_utc": 7, "active_hours_end_utc": 22},
        },
        "adversarial_check": {"enabled": False},
    }
    mock_sched._mt5 = MagicMock()
    mock_sched._mt5.get_account_info = AsyncMock(return_value={"equity": 10000.0})
    mock_sched._get_symbol_paper_stats = AsyncMock(return_value={"blocked": True, "win_rate": 20.0})
    mock_sched.execution_service = MagicMock()
    captured_ana_trailing: list[str | None] = []

    async def _fake_exec(sess, a, eq):
        captured_ana_trailing.append(getattr(a, "_trailing_override_json", None))
        return mock_exec_res

    mock_sched.execution_service.execute_analysis = AsyncMock(side_effect=_fake_exec)

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def _sess_ctx():
        yield db_session

    state = {
        "summary": {},
        "approved_trades": [
            (
                "XAUUSD",
                {
                    "analysis_id": ana.id,
                    "decision": "buy",
                    "confidence": 0.82,
                    "entry_price": 2610.0,
                    "stop_loss": 2595.0,
                    "take_profit": 2635.0,
                    "source_strategy_id": "asia_brk_metals",
                    "trailing_override": {"mode": "metals_m15_be65", "skip_trade_plan": True},
                },
            )
        ],
    }

    with (
        clock.frozen_time(now_dt),
        patch("monika.application.graph.nodes.execution_node.get_session", _sess_ctx),
        patch(
            "monika.application.calibration.confidence_calibrator.get_calibrated_confidence",
            AsyncMock(return_value=0.82),
        ),
        patch(
            "monika.domain.risk.execution_simulator.ExecutionSimulator.simulate_execution",
            AsyncMock(return_value=MagicMock(resilient=True)),
        ),
    ):
        out = await execution_node(state, config={"configurable": {"scheduler": mock_sched}})

    assert out["summary"]["execution_stats"]["executed"] == 1
    assert "EXECUTED" in out["summary"]["execution"]["XAUUSD"]
    assert captured_ana_trailing and "metals_m15_be65" in str(captured_ana_trailing[0])
