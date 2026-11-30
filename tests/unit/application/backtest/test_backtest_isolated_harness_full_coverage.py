from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Collection, Dict, List, Optional, Sequence

import numpy as np
import pytest

from monika.application.analysis.calculators.quant_plateau_optimizer import ParameterSpec
from monika.application.analysis.strategies.base_strategy import CandleDict, EdgeSignal, EdgeStrategy
from monika.application.backtest.alpha_validation import AlphaValidation
from monika.application.backtest.isolated_harness_models import (
    HarnessMetrics,
    MockIndicatorRow,
    MockStructureBreakRow,
    MockTimesFMForecastRow,
    StrategyTradeRecord,
    _PriceRow,
    _coerce_candle_dt,
    _get_parsed_from,
    _get_parsed_indicator,
    resample_candles,
)
from monika.application.backtest.isolated_harness_session import ZeroLookaheadSliceSession
from monika.application.backtest.isolated_strategy_harness import IsolatedStrategyBacktestHarness
import monika.domain.ports.backtest_port as backtest_port_mod
from monika.domain.ports.backtest_port import BacktestRunRecord, BacktestTradeRecord


def _make_candles(
    n: int = 40, *, start: Optional[datetime] = None, step_hours: int = 1, base: float = 1.1000
) -> List[CandleDict]:
    t0 = start or datetime(2025, 1, 6, 0, 0, tzinfo=timezone.utc)
    out: List[CandleDict] = []
    for k in range(n):
        ts = t0 + timedelta(hours=k * step_hours)
        px = base + (k % 5) * 0.0005
        out.append(
            CandleDict(
                {
                    "timestamp": ts,
                    "time": ts,
                    "open": px,
                    "high": px + 0.0020,
                    "low": px - 0.0020,
                    "close": px + 0.0005,
                    "volume": 100.0 + k,
                }
            )
        )
    return out


class _FakeHarnessPort:
    def __init__(
        self,
        rows_by_tf: Optional[Dict[str, List[Dict[str, Any]]]] = None,
        *,
        us500_rows: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        self.rows_by_tf = rows_by_tf or {}
        self.us500_rows = us500_rows or []

    async def get_ohlcv_bars(
        self,
        symbols: Collection[str],
        timeframe: str,
        *,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        as_of: Optional[datetime] = None,
        limit: Optional[int] = None,
        ascending: bool = True,
        use_canonical_ts: bool = False,
    ) -> List[Dict[str, Any]]:
        sym_set = {str(s).upper() for s in symbols}
        tf_up = timeframe.upper()
        if "US500" in sym_set and self.us500_rows:
            rows = list(self.us500_rows)
        else:
            rows = list(self.rows_by_tf.get(tf_up, []))
        if limit is not None:
            rows = rows[:limit]
        return rows if ascending else list(reversed(rows))

    async def get_closed_paper_trades(self, since: datetime, as_of: datetime) -> List[Dict[str, Any]]:
        return []

    async def get_replay_analyses(
        self, start_date: datetime, end_date: datetime, *, symbols=None, strategies=None
    ) -> List[Dict[str, Any]]:
        return []

    async def create_backtest_run(self, run_record: BacktestRunRecord) -> int:
        return 1

    async def save_backtest_run_and_trades(
        self, run_record: BacktestRunRecord, trades: Sequence[BacktestTradeRecord]
    ) -> None:
        return None

    async def query_point_in_time_records(
        self, model_cls: Any, start_win: datetime, effective_cutoff: datetime, symbol: Optional[str] = None
    ) -> List[Any]:
        return []


def test_isolated_harness_models_and_resample(monkeypatch: pytest.MonkeyPatch) -> None:
    # Parsing cache hit & miss for all indicator kinds & FROM tables
    assert _get_parsed_indicator("SELECT * FROM ti WHERE metric='EMA_20'") == ("EMA", 20)
    assert _get_parsed_indicator("SELECT * FROM ti WHERE metric='EMA_20'") == ("EMA", 20)
    assert _get_parsed_indicator("SELECT * FROM ti WHERE metric='SMA_50'") == ("SMA", 50)
    assert _get_parsed_indicator("SELECT * FROM ti WHERE metric='RSI_14'") == ("RSI", 14)
    assert _get_parsed_indicator("SELECT * FROM ti WHERE metric='MACD'") == ("UNKNOWN", 0)

    assert _get_parsed_from("SELECT * FROM price_ohlcv") == "price_ohlcv"
    assert _get_parsed_from("SELECT * FROM price_ohlcv") == "price_ohlcv"
    assert _get_parsed_from("no from clause") == ""
    for k in range(505):
        _get_parsed_indicator(f"SELECT * FROM ti_{k} WHERE metric='EMA_20'")
        _get_parsed_from(f"SELECT * FROM tbl_{k}")

    hm = HarnessMetrics(1, 100.0, 2.0, 1.5, 2.0, 1.0, 5.0, evaluation_errors=0)
    assert hm.is_evaluable is True
    assert hm.to_dict()["total_trades"] == 1
    assert HarnessMetrics(0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, evaluation_errors=1).is_evaluable is False

    # _coerce_candle_dt branches
    dt_naive = datetime(2025, 1, 6, 12, 0)
    dt_a = _coerce_candle_dt(CandleDict({"time": dt_naive}))
    dt_b = _coerce_candle_dt(CandleDict({"timestamp": "2025-01-06T12:00:00Z"}))
    dt_c = _coerce_candle_dt(CandleDict({"timestamp": "2025-01-06T12:00:00"}))
    assert dt_a is not None and dt_a.tzinfo == timezone.utc
    assert dt_b is not None and dt_b.tzinfo == timezone.utc
    assert dt_c is not None and dt_c.tzinfo == timezone.utc
    assert _coerce_candle_dt(CandleDict({"timestamp": "bad-dt"})) is None
    assert _coerce_candle_dt(CandleDict({"timestamp": 12345})) is None

    # resample_candles: empty, calendar-grouped (with None time + partial < factor min_close_bar_time), Rust fast-path & Python fallback
    assert resample_candles([], 4) == []
    t0 = datetime(2025, 1, 6, 0, 0, tzinfo=timezone.utc)
    cal_bars = [
        CandleDict({"timestamp": t0, "time": t0, "open": 1.0, "high": 1.2, "low": 0.9, "close": 1.1, "volume": 10.0}),
        CandleDict(
            {"timestamp": "bad", "time": "bad", "open": 1.1, "high": 1.2, "low": 1.0, "close": 1.1, "volume": 5.0}
        ),
        CandleDict(
            {
                "timestamp": t0 + timedelta(hours=5),
                "time": t0 + timedelta(hours=5),
                "open": 1.1,
                "high": 1.3,
                "low": 1.0,
                "close": 1.2,
                "volume": 10.0,
            }
        ),
    ]
    cal_h4 = resample_candles(cal_bars, 4)
    assert len(cal_h4) == 2
    assert resample_candles(cal_bars, 24)[0]["time"] >= t0 + timedelta(hours=23)
    # Partial H4 chunk whose final candle already satisfies >= t0 + 3h (branch 247->249)
    cal_partial_ok = [
        CandleDict({"timestamp": t0, "time": t0, "open": 1.0, "high": 1.1, "low": 0.9, "close": 1.05, "volume": 1.0}),
        CandleDict(
            {
                "timestamp": t0 + timedelta(hours=3),
                "time": t0 + timedelta(hours=3),
                "open": 1.05,
                "high": 1.2,
                "low": 1.0,
                "close": 1.1,
                "volume": 1.0,
            }
        ),
    ]
    assert resample_candles(cal_partial_ok, 4)[0]["time"] == t0 + timedelta(hours=3)

    int_bars = [
        CandleDict(
            {
                "timestamp": 1000 + k,
                "time": t0 + timedelta(hours=k),
                "open": 1.0,
                "high": 1.1,
                "low": 0.9,
                "close": 1.05,
                "volume": 5.0,
            }
        )
        for k in range(7)
    ]
    assert resample_candles(int_bars[:2], 5) == []  # n_c < factor branch (200->232)
    res_rust = resample_candles(int_bars, 3)
    assert len(res_rust) == 2
    monkeypatch.setattr("monika.core.native.rust_bridge.resample_candles_f64", lambda *a, **kw: None)
    res_py = resample_candles(int_bars, 3)
    assert len(res_py) == 2
    monkeypatch.setattr(
        "monika.core.native.rust_bridge.resample_candles_f64",
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("rust err")),
    )
    assert len(resample_candles(int_bars, 3)) == 2

    # Mock row dataclasses & _PriceRow protocol
    ir = MockIndicatorRow('{"value": 1.0}')
    sb = MockStructureBreakRow("bullish")
    tf = MockTimesFMForecastRow("EURUSD")
    assert ir.value_json and sb.direction == "bullish" and tf.symbol == "EURUSD"

    pr = _PriceRow(CandleDict({"time": t0, "open": 1.0, "high": 1.2, "low": 0.9, "close": 1.1, "volume": 5.0}))
    u_ts, u_close = pr
    assert u_ts == t0 and u_close == 1.1 and pr[0] == t0 and len(pr) == 2 and "_PriceRow" in repr(pr)


@pytest.mark.asyncio
async def test_zero_lookahead_slice_session_queries() -> None:
    t0 = datetime(2025, 1, 6, 0, 0, tzinfo=timezone.utc)
    candles_25 = _make_candles(25, start=t0)
    candles_up = [CandleDict({**dict(c), "close": 1.1 + k * 0.001}) for k, c in enumerate(candles_25)]
    candles_mixed = [
        CandleDict({**dict(c), "close": 1.1 + (0.01 if k % 2 == 0 else -0.005)}) for k, c in enumerate(candles_25)
    ]
    candles_flat = [CandleDict({**dict(c), "close": 1.1}) for c in candles_25]
    candles_bad_ts = [
        *candles_up,
        CandleDict(
            {"time": "bad-ts", "timestamp": "bad-ts", "open": 1.1, "high": 1.2, "low": 1.0, "close": 1.1, "volume": 1.0}
        ),
        CandleDict(
            {"time": 12345, "timestamp": 12345, "open": 1.1, "high": 1.2, "low": 1.0, "close": 1.1, "volume": 1.0}
        ),
    ]
    cache = {
        ("EURUSD", "H1"): candles_up,
        ("GBPUSD", "H1"): candles_flat,
        ("USDCAD", "H1"): candles_mixed,
        ("USDCHF", "H1"): candles_bad_ts,
        ("USDJPY", "M15"): candles_25[:5],
        ("AUDUSD", "H4"): candles_25[:6],
    }
    none_asof: Any = None
    sess_none_asof = ZeroLookaheadSliceSession({("EURUSD", "H1"): candles_25}, as_of_time=none_asof, symbol="EURUSD")
    sess_empty = ZeroLookaheadSliceSession({}, as_of_time=t0, symbol="EURUSD")
    sess = ZeroLookaheadSliceSession(cache, as_of_time=candles_up[-1].time, symbol="EURUSD")
    assert sess.info["candle_cache"]
    await sess.commit()
    await sess.rollback()

    class _FakeStmt:
        def __init__(
            self, sql: str, selected: Sequence[str] = (), *, fail_compile: bool = False, fail_cols: bool = False
        ):
            self._sql = sql
            self._fail = fail_compile
            self._fail_cols = fail_cols
            self._selected = [SimpleNamespace(name=n) for n in selected]

        @property
        def selected_columns(self):
            if self._fail_cols:
                raise RuntimeError("no selected_columns")
            return self._selected

        def compile(self, **kw):
            if self._fail:
                raise RuntimeError("cannot literal compile")
            return self._sql

        def __str__(self) -> str:
            return self._sql

    assert len((await sess_none_asof.execute(_FakeStmt("SELECT * FROM price_ohlcv"))).all()) == len(candles_25)
    assert (await sess_empty.execute(_FakeStmt("SELECT * FROM price_ohlcv"))).all() == []

    # 1. Indicators: ATR (>=15 & <15), EMA (>= & <), SMA (>= & <), RSI (all-gain / flat / mixed / <period), BB (>=20 & <20), ADX, UNKNOWN
    for sql in [
        "SELECT * FROM technical_indicator WHERE symbol = 'EURUSD' AND metric = 'ATR'",
        "SELECT * FROM technical_indicator WHERE symbol IN ('USDJPY', '', 'USDJPY', 'EURUSD') AND timeframe = 'M15' AND metric = 'ATR'",
        "SELECT * FROM technical_indicator WHERE metric = 'EMA_5'",
        "SELECT * FROM technical_indicator WHERE symbol = 'USDJPY' AND timeframe = 'M15' AND metric = 'EMA_20'",
        "SELECT * FROM technical_indicator WHERE metric = 'SMA_5'",
        "SELECT * FROM technical_indicator WHERE symbol = 'USDJPY' AND timeframe = 'M15' AND metric = 'SMA_20'",
        "SELECT * FROM technical_indicator WHERE metric = 'RSI_5'",
        "SELECT * FROM technical_indicator WHERE symbol = 'GBPUSD' AND metric = 'RSI_5'",
        "SELECT * FROM technical_indicator WHERE symbol = 'USDCAD' AND metric = 'RSI_5'",
        "SELECT * FROM technical_indicator WHERE symbol = 'USDJPY' AND timeframe = 'M15' AND metric = 'RSI_14'",
        "SELECT * FROM technical_indicator WHERE metric = 'BOLLINGER_20'",
        "SELECT * FROM technical_indicator WHERE symbol = 'USDJPY' AND timeframe = 'M15' AND metric = 'BB'",
        "SELECT * FROM technical_indicator WHERE metric = 'ADX_14'",
        "SELECT * FROM technical_indicator WHERE metric = 'CUSTOM_IND'",
    ]:
        r = await sess.execute(_FakeStmt(sql))
        assert r.scalars().scalar_one_or_none() is not None
        assert len(r.scalars().all()) == 1

    # 2. Structure break (bullish/bearish & empty) + TimesFM + auxiliary table
    res_sb = await sess.execute(_FakeStmt("SELECT * FROM structure_break WHERE symbol = 'EURUSD'"))
    assert res_sb.scalar_one_or_none().direction == "bullish"
    res_sb_empty = await sess.execute(_FakeStmt("SELECT * FROM structure_break WHERE symbol = 'MISSING_SYM'"))
    assert res_sb_empty.first() is None
    res_tfm = await sess.execute(_FakeStmt("SELECT * FROM timesfm_forecast WHERE symbol = 'EURUSD'"))
    assert res_tfm.scalar_one_or_none() is not None
    res_aux = await sess.execute(_FakeStmt("SELECT * FROM order_blocks WHERE symbol = 'EURUSD'"))
    assert res_aux.all() == []

    # 3. OHLCV resampling H4/D1 from H1, fallback alt_tf, compile fallback, time filters & selected_columns
    sess_fallback = ZeroLookaheadSliceSession(
        {("EURUSD", "H4"): candles_25[:6]}, as_of_time=t0 + timedelta(hours=10), symbol="EURUSD"
    )
    res_alt = await sess_fallback.execute(_FakeStmt("SELECT * FROM price_ohlcv", selected=["close"], fail_compile=True))
    assert len(res_alt.all()) == 6

    res_h4 = await sess.execute(
        _FakeStmt(
            "SELECT close FROM price_ohlcv WHERE symbol = 'EURUSD' AND timeframe = 'H4' ORDER BY timestamp ASC",
            selected=["close"],
        )
    )
    assert len(res_h4.all()) > 0
    res_m15_fb = await sess.execute(
        _FakeStmt("SELECT * FROM price_ohlcv WHERE symbol = 'EURUSD' AND timeframe = 'M15'", fail_cols=True)
    )
    assert len(res_m15_fb.all()) == len(candles_up)
    res_d1 = await sess.execute(
        _FakeStmt("SELECT volume FROM price_ohlcv WHERE symbol = 'EURUSD' AND timeframe = 'D1'", selected=["volume"])
    )
    assert len(res_d1.all()) > 0

    t_lo = (t0 + timedelta(hours=2)).isoformat()
    t_hi = (t0 + timedelta(hours=10)).isoformat()
    t_past = (t0 + timedelta(hours=100)).isoformat()
    res_filt = await sess.execute(
        _FakeStmt(
            f"SELECT timestamp, close FROM price_ohlcv WHERE symbol = 'USDCHF' AND timestamp >= '{t_lo}' AND timestamp > '{t_lo}' AND timestamp < '{t_hi}' ORDER BY timestamp ASC",
            selected=["timestamp", "close"],
        )
    )
    rows_pr = res_filt.all()
    assert rows_pr and isinstance(rows_pr[0], _PriceRow)
    res_lte_hit = await sess.execute(
        _FakeStmt(f"SELECT * FROM price_ohlcv WHERE symbol = 'EURUSD' AND timestamp <= '{t_past}'", selected=[])
    )
    assert len(res_lte_hit.all()) == len(candles_up)
    res_lte_filt = await sess.execute(
        _FakeStmt(f"SELECT * FROM price_ohlcv WHERE symbol = 'EURUSD' AND timestamp <= '{t_lo}'", selected=[])
    )
    assert len(res_lte_filt.all()) == 3

    # Time filter error -> RuntimeError fail-closed
    with pytest.raises(RuntimeError, match="failed to parse time filter"):
        await sess.execute(_FakeStmt("SELECT * FROM price_ohlcv WHERE timestamp >= 'invalid-iso-date'"))


class _FlexStrategy(EdgeStrategy):
    strategy_id = "flex_test_strat"
    execution_timeframe = "H1"

    def __init__(self, settings=None, *, sig_mode: str = "buy_ok"):
        super().__init__(settings or {})
        self.cfg = {"sl_atr_multiplier": 1.5, "tp_sl_multiplier": 2.0}
        self.sig_mode = sig_mode

    async def _inner_eval(self, session, symbol, settings, as_of=None):
        if self.sig_mode == "boom":
            raise RuntimeError("eval boom")
        if self.sig_mode == "non_signal":
            return {"not": "an_edge_signal"}
        if self.sig_mode == "err_tag":
            return EdgeSignal(
                strategy_id=self.strategy_id,
                symbol=symbol,
                direction="buy",
                valid=True,
                confidence=0.5,
                tags=["evaluation_error"],
            )
        if self.sig_mode == "neutral":
            return EdgeSignal(
                strategy_id=self.strategy_id, symbol=symbol, direction="neutral", valid=False, confidence=0.1
            )
        if self.sig_mode == "no_sl":
            return EdgeSignal(strategy_id=self.strategy_id, symbol=symbol, direction="buy", valid=True, confidence=0.8)
        if self.sig_mode == "buy_ok":
            return EdgeSignal(
                strategy_id=self.strategy_id,
                symbol=symbol,
                direction="buy",
                valid=True,
                confidence=0.8,
                entry_price=1.1000,
                stop_loss=1.0950,
                take_profit=1.1100,
                meta={"sl_atr_multiplier": 1.0, "tp_sl_multiplier": 2.0},
            )
        return EdgeSignal(
            strategy_id=self.strategy_id,
            symbol=symbol,
            direction="sell",
            valid=True,
            confidence=0.8,
            entry_price=1.1000,
            stop_loss=1.1050,
            take_profit=1.0900,
        )

    async def evaluate(self, session, symbol, settings, as_of=None):
        return await self._inner_eval(session, symbol, settings, as_of=as_of)


class _NoAsOfFlexStrategy(_FlexStrategy):
    async def evaluate(self, session, symbol, settings):
        return await self._inner_eval(session, symbol, settings, as_of=None)


class _NoArgStrategy(EdgeStrategy):
    strategy_id = "noarg_strat"

    def __init__(self):
        super().__init__({})

    async def evaluate(self, session, symbol, settings, as_of=None):
        return EdgeSignal(strategy_id=self.strategy_id, symbol=symbol, direction="neutral", valid=False, confidence=0.0)


class _KwArgStrategy(EdgeStrategy):
    strategy_id = "kwarg_strat"

    def __init__(self, *, custom_flag: bool = True):
        super().__init__({"custom_flag": custom_flag})

    async def evaluate(self, session, symbol, settings, as_of=None):
        return EdgeSignal(strategy_id=self.strategy_id, symbol=symbol, direction="neutral", valid=False, confidence=0.0)


@pytest.mark.asyncio
async def test_isolated_strategy_harness_core_and_candle_sim(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValueError, match="must be provided"):
        IsolatedStrategyBacktestHarness(strategy=None, strategy_cls=None)

    h_eq = IsolatedStrategyBacktestHarness(
        strategy=_FlexStrategy(),
        symbol="AAPL.NAS",
        custom_friction_profile={"OTHER": {"spread_pips": 3.0, "slippage_pips": 1.0}},
        strategy_params={"sl_atr_multiplier": 2.0, "tp_sl_multiplier": 3.0},
    )
    assert h_eq.spread_cost > 0

    h_kw = IsolatedStrategyBacktestHarness(
        strategy_cls=_KwArgStrategy, settings={"custom_flag": False}, symbol="EURUSD"
    )
    assert h_kw._get_strategy_instance().settings["custom_flag"] is False
    h_noarg = IsolatedStrategyBacktestHarness(strategy_cls=_NoArgStrategy, settings={"unexpected": 1}, symbol="EURUSD")
    assert h_noarg._get_strategy_instance().strategy_id == "noarg_strat"

    # _calculate_atr & _calculate_trade_pnl edge branches
    assert h_eq._calculate_atr([]) == 0.001
    c_10 = _make_candles(10)
    assert h_eq._calculate_atr(c_10, period=14) > 0
    assert h_eq._calculate_atr(_make_candles(20), period=14) > 0
    assert h_eq._calculate_trade_pnl("buy", 1.1, 1.11, 1.1)[0] > 0
    assert h_eq._calculate_trade_pnl("buy", 0.0, 1.1, 0.0) == (0.0, 0.0, 0.0)

    # _compute_metrics: empty, zero-loss, Rust None fallback
    assert h_eq._compute_metrics([], []).total_trades == 0
    t0 = datetime(2025, 1, 6, 0, 0, tzinfo=timezone.utc)
    recs = [
        StrategyTradeRecord(
            "EURUSD", "buy", t0, 1.1, t0 + timedelta(days=k + 1), 1.11, 1.09, 1.12, 1.0, "take_profit", 1, 0.8, "s"
        )
        for k in range(3)
    ]
    m_wins = h_eq._compute_metrics([0.01, 0.02, 0.01], recs)
    assert m_wins.profit_factor == 10.0

    monkeypatch.setattr("monika.core.native.rust_bridge.sim_equity_and_drawdown_f64", lambda *a: None)
    m_py = h_eq._compute_metrics([0.02, -0.01, 0.01], recs)
    assert m_py.max_drawdown_pct > 0

    # _resolve_sl_tp branches (sell, buy with multipliers, None meta)
    s_no = _FlexStrategy(sig_mode="no_sl")
    s_no.cfg = {}
    h_n = IsolatedStrategyBacktestHarness(strategy=s_no)
    assert h_n._resolve_sl_tp(EdgeSignal("s", "EURUSD", "buy", True, 0.8), 1.1, 0.01, s_no) == (None, None)
    h_p = IsolatedStrategyBacktestHarness(
        strategy=s_no, strategy_params={"sl_atr_multiplier": 1.0, "tp_sl_multiplier": 2.0}
    )
    sl_p, tp_p = h_p._resolve_sl_tp(EdgeSignal("s", "EURUSD", "sell", True, 0.8), 1.1, 0.01, s_no)
    assert sl_p is not None and tp_p is not None and sl_p > 1.1 > tp_p
    sig_meta_none = EdgeSignal("s", "EURUSD", "buy", True, 0.8)
    setattr(sig_meta_none, "meta", None)
    sl_b, tp_b = h_p._resolve_sl_tp(sig_meta_none, 1.1, 0.01, s_no)
    assert sl_b is not None and tp_b is not None and sl_b < 1.1 < tp_b

    # fetch_historical_candles (None port, descending rows, ascending rows, None timestamps)
    prev_bt = backtest_port_mod._BACKTEST_DATA_PORT_FACTORY
    try:
        backtest_port_mod.register_backtest_data_port_factory(None)
        assert await h_eq.fetch_historical_candles(None) == []

        c_rows = [dict(c) for c in _make_candles(20)]
        backtest_port_mod.register_backtest_data_port_factory(
            lambda _s=None: _FakeHarnessPort(rows_by_tf={"H1": c_rows})
        )
        fetched = await h_eq.fetch_historical_candles(None, limit=5)
        assert len(fetched) == 5 and h_eq.last_gap_report is not None

        # Already-ascending branch (line 175) via port returning ascending=False in ascending order
        class _AscFakePort(_FakeHarnessPort):
            async def get_ohlcv_bars(self, *a, **kw):
                return list(self.rows_by_tf.get("H1", []))

        backtest_port_mod.register_backtest_data_port_factory(
            lambda _s=None: _AscFakePort(rows_by_tf={"H1": c_rows[:5]})
        )
        assert len(await h_eq.fetch_historical_candles(None, limit=5)) == 5

        none_ts_rows = [
            {"timestamp": None, "open": 1.1, "high": 1.2, "low": 1.0, "close": 1.1, "volume": 1.0} for _ in range(2)
        ]
        backtest_port_mod.register_backtest_data_port_factory(
            lambda _s=None: _FakeHarnessPort(rows_by_tf={"H1": none_ts_rows})
        )
        assert len(await h_eq.fetch_historical_candles(None, limit=5)) == 2
    finally:
        backtest_port_mod.register_backtest_data_port_factory(prev_bt)

    # _run_simulation_on_candles: <25 guard, neutral signal skip, TypeError 3-arg evaluate, errors/no-SL fail_fast, BUY/SELL all exit collisions, parity_mode, markdown report
    assert (await h_eq._run_simulation_on_candles(_make_candles(10))).total_trades == 0
    h_neutral_cs = IsolatedStrategyBacktestHarness(strategy=_FlexStrategy(sig_mode="neutral"), symbol="EURUSD")
    assert (await h_neutral_cs._run_simulation_on_candles(_make_candles(28))).total_trades == 0
    h_boom = IsolatedStrategyBacktestHarness(strategy=_NoAsOfFlexStrategy(sig_mode="boom"), symbol="EURUSD")
    m_boom = await h_boom._run_simulation_on_candles(_make_candles(35))
    assert m_boom.evaluation_errors >= 1

    h_nosl_ff = IsolatedStrategyBacktestHarness(strategy=s_no, fail_fast_on_error=True)
    assert (await h_nosl_ff._run_simulation_on_candles(_make_candles(30))).total_trades == 0
    h_nosl_keep = IsolatedStrategyBacktestHarness(strategy=s_no, fail_fast_on_error=False)
    assert (await h_nosl_keep._run_simulation_on_candles(_make_candles(30))).total_trades == 0

    # Mock parity sizer & gate (public bootstrap functions)
    class _OkSizer:
        async def calculate_with_session(self, **kw):
            return SimpleNamespace(is_valid=True, recommended_lots=0.1)

    class _OkGate:
        async def check(self, **kw):
            return SimpleNamespace(approved=True)

    monkeypatch.setattr("monika.application.bootstrap.resolve_shared_position_sizer", lambda **kw: _OkSizer())
    monkeypatch.setattr("monika.application.bootstrap.resolve_shared_risk_gate", lambda **kw: _OkGate())

    # Craft 60 bars forcing: BUY gap SL, BUY collision (low<=SL & high>=TP), BUY SL, BUY TP, SELL gap SL, SELL collision, SELL SL, SELL TP, time_exit
    c_sim = _make_candles(60, base=1.1000)
    # Bar 16 triggers BUY -> bar 17 gap open <= 1.0950
    c_sim[17]["open"] = 1.0900
    # Bar 18 triggers BUY -> bar 19 intra-bar collision (low<=1.0950 and high>=1.1100)
    c_sim[19]["low"] = 1.0940
    c_sim[19]["high"] = 1.1150
    # Bar 20 triggers BUY -> bar 21 normal SL (low<=1.0950, high<1.1100)
    c_sim[21]["low"] = 1.0940
    c_sim[21]["high"] = 1.1020
    # Bar 22 triggers BUY -> bar 23 TP (high>=1.1100)
    c_sim[23]["low"] = 1.0990
    c_sim[23]["high"] = 1.1120

    h_parity_buy = IsolatedStrategyBacktestHarness(
        strategy=_FlexStrategy(sig_mode="buy_ok"), symbol="EURUSD", parity_mode=True
    )
    m_p_buy = await h_parity_buy._run_simulation_on_candles(c_sim)
    assert m_p_buy.total_trades >= 4

    c_sell = _make_candles(60, base=1.1000)
    c_sell[17]["open"] = 1.1080  # gap >= 1.1050
    c_sell[19]["high"] = 1.1080
    c_sell[19]["low"] = 1.0880  # collision
    c_sell[21]["high"] = 1.1070
    c_sell[21]["low"] = 1.0980  # SL only
    c_sell[23]["high"] = 1.1010
    c_sell[23]["low"] = 1.0880  # TP only
    h_sell = IsolatedStrategyBacktestHarness(
        strategy=_FlexStrategy(sig_mode="sell_ok"), symbol="EURUSD", parity_mode=False
    )
    m_sell = await h_sell._run_simulation_on_candles(c_sell)
    assert any(t.exit_reason == "take_profit" for t in m_sell.trades) and any(
        t.exit_reason == "time_exit" for t in m_sell.trades
    )
    with monkeypatch.context() as mp:
        mp.setattr("monika.core.native.rust_bridge.sim_trade_outcome_f64", lambda *a, **kw: None)
        m_buy_fb = await IsolatedStrategyBacktestHarness(
            strategy=_FlexStrategy(sig_mode="buy_ok"), symbol="EURUSD", parity_mode=False
        )._run_simulation_on_candles(c_sim)
        m_sell_fb = await h_sell._run_simulation_on_candles(c_sell)
        assert m_buy_fb.total_trades >= 4 and m_sell_fb.total_trades >= 4

    # Bad sizing & gate rejection in _run_simulation_on_candles parity_mode
    class _BadSizer:
        async def calculate_with_session(self, **kw):
            return SimpleNamespace(is_valid=False, recommended_lots=0.0)

    monkeypatch.setattr("monika.application.bootstrap.resolve_shared_position_sizer", lambda **kw: _BadSizer())
    assert (await h_parity_buy._run_simulation_on_candles(c_sim)).total_trades == 0
    monkeypatch.setattr("monika.application.bootstrap.resolve_shared_position_sizer", lambda **kw: _OkSizer())
    monkeypatch.setattr(
        "monika.application.bootstrap.resolve_shared_risk_gate",
        lambda **kw: SimpleNamespace(
            check=lambda **kw: __import__("asyncio").sleep(0, result=SimpleNamespace(approved=False))
        ),
    )
    assert (await h_parity_buy._run_simulation_on_candles(c_sim)).total_trades == 0

    md_no_val = h_sell.generate_markdown_report(
        {"overall_wfe": 0.4, "aggregate_is_sharpe": 0.5, "aggregate_oos_sharpe": 0.2, "dsr": 0.1, "all_oos_trades": []}
    )
    assert "FAIL" in md_no_val
    md_with_val = h_sell.generate_markdown_report(
        {
            "overall_wfe": 0.8,
            "aggregate_is_sharpe": 1.5,
            "aggregate_oos_sharpe": 1.2,
            "dsr": 0.9,
            "all_oos_trades": m_sell.trades,
            "alpha_validation": AlphaValidation(True, True, True, True, 0.5, 1.0, 1.0, 10.0, "ok"),
        }
    )
    assert "Validation Details: ok" in md_with_val


@pytest.mark.asyncio
async def test_isolated_harness_simulation_and_walkforward(monkeypatch: pytest.MonkeyPatch) -> None:
    prev_bt = backtest_port_mod._BACKTEST_DATA_PORT_FACTORY
    try:
        # 1. Equity D1 Connors branch + US500 + run_single_window + Rust None fallback + parity_mode + fail_fast branches
        d1_rows = [dict(c) for c in _make_candles(80, step_hours=24, base=200.0)]
        h1_rows = [dict(c) for c in _make_candles(80, step_hours=1, base=1.1000)]

        class _EquityConnorsStub(EdgeStrategy):
            strategy_id = "connors_rsi2_equity"
            execution_timeframe = "D1"

            def __init__(self, settings=None):
                super().__init__(settings or {})

            async def evaluate(self, session, symbol, settings, as_of=None):
                return EdgeSignal(
                    strategy_id=self.strategy_id,
                    symbol=symbol,
                    direction="buy",
                    valid=True,
                    confidence=0.8,
                    entry_price=200.0,
                    stop_loss=190.0,
                    take_profit=220.0,
                )

        backtest_port_mod.register_backtest_data_port_factory(
            lambda _s=None: _FakeHarnessPort(rows_by_tf={"D1": d1_rows}, us500_rows=d1_rows)
        )
        monkeypatch.setattr(
            "monika.application.bootstrap.resolve_shared_position_sizer",
            lambda **kw: SimpleNamespace(
                calculate_with_session=lambda **kw: __import__("asyncio").sleep(
                    0, result=SimpleNamespace(is_valid=True, recommended_lots=0.1)
                )
            ),
        )
        monkeypatch.setattr(
            "monika.application.bootstrap.resolve_shared_risk_gate",
            lambda **kw: SimpleNamespace(
                check=lambda **kw: __import__("asyncio").sleep(0, result=SimpleNamespace(approved=True))
            ),
        )

        h_d1 = IsolatedStrategyBacktestHarness(strategy=_EquityConnorsStub(), symbol="AAPL.NAS", parity_mode=True)
        m_d1 = await h_d1.run_single_window(None, min_candles=20, burn_in_bars=5, max_hold_bars=3)
        assert m_d1.total_trades > 0

        # Insufficient candles -> returns empty HarnessMetrics
        assert (await h_d1.run_simulation(None, min_candles=500)).total_trades == 0

        # Fallback Python trade outcome simulation (`sim_trade_outcome_f64` -> None) for BUY & SELL collisions + M15/H4 exec_tf branches
        monkeypatch.setattr("monika.core.native.rust_bridge.sim_trade_outcome_f64", lambda **kw: None)
        h1_buy_sim = [dict(c) for c in _make_candles(45, base=1.1000)]
        h1_buy_sim[22]["open"] = 1.0900
        h1_buy_sim[24]["low"] = 1.0940
        h1_buy_sim[24]["high"] = 1.1150
        h1_buy_sim[26]["low"] = 1.0940
        h1_buy_sim[26]["high"] = 1.1010
        h1_buy_sim[28]["high"] = 1.1150
        h1_buy_sim[28]["low"] = 1.0990
        backtest_port_mod.register_backtest_data_port_factory(
            lambda _s=None: _FakeHarnessPort(rows_by_tf={"H1": h1_buy_sim, "M15": h1_buy_sim, "H4": h1_buy_sim[:30]})
        )

        for exec_tf_val in ("M15", "H4", "H1"):
            s_buy = _NoAsOfFlexStrategy(sig_mode="buy_ok") if exec_tf_val == "M15" else _FlexStrategy(sig_mode="buy_ok")
            s_buy.execution_timeframe = exec_tf_val
            h_fb_buy = IsolatedStrategyBacktestHarness(
                strategy=s_buy, symbol="EURUSD", parity_mode=(exec_tf_val == "H1")
            )
            res_fb = await h_fb_buy.run_simulation(None, min_candles=15, burn_in_bars=20, max_hold_bars=2)
            assert res_fb.total_trades >= 1

        h1_sell_sim = [dict(c) for c in _make_candles(45, base=1.1000)]
        h1_sell_sim[22]["open"] = 1.1080
        h1_sell_sim[24]["high"] = 1.1080
        h1_sell_sim[24]["low"] = 1.0880
        h1_sell_sim[26]["high"] = 1.1070
        h1_sell_sim[26]["low"] = 1.0990
        h1_sell_sim[28]["low"] = 1.0880
        h1_sell_sim[28]["high"] = 1.1010
        backtest_port_mod.register_backtest_data_port_factory(
            lambda _s=None: _FakeHarnessPort(rows_by_tf={"H1": h1_sell_sim})
        )
        h_fb_sell = IsolatedStrategyBacktestHarness(strategy=_FlexStrategy(sig_mode="sell_ok"), symbol="EURUSD")
        res_fb_sell = await h_fb_sell.run_simulation(None, min_candles=15, burn_in_bars=20, max_hold_bars=2)
        assert res_fb_sell.total_trades >= 1

        # fail_fast_on_error for exception, non-EdgeSignal, error tag, missing SL/TP, neutral + non-fail-fast + bad parity sizing/gate veto + D1 fallback when H1 empty
        backtest_port_mod.register_backtest_data_port_factory(
            lambda _s=None: _FakeHarnessPort(rows_by_tf={"D1": d1_rows})
        )
        h_d1_fb = IsolatedStrategyBacktestHarness(strategy=_FlexStrategy(sig_mode="neutral"), symbol="EURUSD")
        assert (await h_d1_fb.run_simulation(None, min_candles=15, burn_in_bars=20)).total_trades == 0

        backtest_port_mod.register_backtest_data_port_factory(
            lambda _s=None: _FakeHarnessPort(rows_by_tf={"H1": h1_sell_sim})
        )
        for mode, ff in [
            ("boom", True),
            ("boom", False),
            ("non_signal", True),
            ("non_signal", False),
            ("err_tag", True),
            ("err_tag", False),
            ("no_sl", True),
            ("no_sl", False),
        ]:
            s_guard = _FlexStrategy(sig_mode=mode)
            s_guard.cfg = {}
            h_g = IsolatedStrategyBacktestHarness(strategy=s_guard, symbol="EURUSD", fail_fast_on_error=ff)
            await h_g.run_simulation(None, min_candles=15, burn_in_bars=20)

        monkeypatch.setattr(
            "monika.application.bootstrap.resolve_shared_position_sizer",
            lambda **kw: SimpleNamespace(
                calculate_with_session=lambda **kw: __import__("asyncio").sleep(
                    0, result=SimpleNamespace(is_valid=False, recommended_lots=0.0)
                )
            ),
        )
        h_par_bad = IsolatedStrategyBacktestHarness(
            strategy=_FlexStrategy(sig_mode="buy_ok"), symbol="EURUSD", parity_mode=True
        )
        assert (await h_par_bad.run_simulation(None, min_candles=15, burn_in_bars=20)).total_trades == 0
        monkeypatch.setattr(
            "monika.application.bootstrap.resolve_shared_position_sizer",
            lambda **kw: SimpleNamespace(
                calculate_with_session=lambda **kw: __import__("asyncio").sleep(
                    0, result=SimpleNamespace(is_valid=True, recommended_lots=0.1)
                )
            ),
        )
        monkeypatch.setattr(
            "monika.application.bootstrap.resolve_shared_risk_gate",
            lambda **kw: SimpleNamespace(
                check=lambda **kw: __import__("asyncio").sleep(0, result=SimpleNamespace(approved=False))
            ),
        )
        assert (await h_par_bad.run_simulation(None, min_candles=15, burn_in_bars=20)).total_trades == 0

        # 2. run_walk_forward branches: < min_candles, H1 fallback, fold skip (<20 is_candles), plateau optimizer ok & exception, >=3 OOS trades DSR & <3 DSR
        backtest_port_mod.register_backtest_data_port_factory(
            lambda _s=None: _FakeHarnessPort(rows_by_tf={"H1": _make_candles(40)})
        )
        s_m15 = _FlexStrategy(sig_mode="buy_ok")
        s_m15.execution_timeframe = "M15"
        h_wf_short = IsolatedStrategyBacktestHarness(strategy=s_m15, symbol="EURUSD")
        wf_fail = await h_wf_short.run_walk_forward(None, min_candles=100)
        assert wf_fail["passed"] is False and "Insufficient candles" in wf_fail["reason"]

        backtest_port_mod.register_backtest_data_port_factory(
            lambda _s=None: _FakeHarnessPort(rows_by_tf={"H1": _make_candles(220, base=1.1000)})
        )
        h_wf_full = IsolatedStrategyBacktestHarness(strategy=_FlexStrategy(sig_mode="buy_ok"), symbol="EURUSD")
        # Fold skip branch (n_folds=4, is_ratio=0.05 -> is_size < 20 skipped!)
        wf_skip = await h_wf_full.run_walk_forward(None, n_folds=2, is_ratio=0.05, min_candles=50)
        assert wf_skip["total_oos_trades"] == 0

        # Normal walk-forward without param_specs (99->129) and with plateau optimization param_specs + >=3 OOS trades DSR branch
        wf_no_specs = await h_wf_full.run_walk_forward(None, n_folds=2, is_ratio=0.5, min_candles=100, param_specs=None)
        assert wf_no_specs["total_oos_trades"] > 0
        specs = [ParameterSpec("sl_atr_multiplier", "float", 1.0, 2.0, step=0.5)]
        wf_ok = await h_wf_full.run_walk_forward(None, n_folds=2, is_ratio=0.5, min_candles=100, param_specs=specs)
        assert wf_ok["total_oos_trades"] > 0

        # QuantPlateauOptimizer returning found_plateau=False (120->129) + exception handled cleanly
        monkeypatch.setattr(
            "monika.application.analysis.calculators.quant_plateau_optimizer.QuantPlateauOptimizer.optimize",
            lambda *a, **kw: __import__("asyncio").sleep(
                0, result=SimpleNamespace(found_plateau=False, best_parameters=None)
            ),
        )
        wf_no_plateau = await h_wf_full.run_walk_forward(
            None, n_folds=2, is_ratio=0.5, min_candles=100, param_specs=specs
        )
        assert "overall_wfe" in wf_no_plateau

        monkeypatch.setattr(
            "monika.application.analysis.calculators.quant_plateau_optimizer.QuantPlateauOptimizer.optimize",
            lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("opt err")),
        )
        wf_opt_err = await h_wf_full.run_walk_forward(
            None, n_folds=2, is_ratio=0.65, min_candles=100, param_specs=specs
        )
        assert "overall_wfe" in wf_opt_err
    finally:
        backtest_port_mod.register_backtest_data_port_factory(prev_bt)


def test_candle_prefix_view_all_branches() -> None:
    from monika.application.backtest.isolated_harness_candle_sim import _CandlePrefixView

    candles = _make_candles(5)
    view = _CandlePrefixView(candles, 3)
    empty_view = _CandlePrefixView(candles, 0)

    assert len(view) == 3
    assert bool(view) is True
    assert bool(empty_view) is False
    assert view[0] is candles[0]
    assert view[-1] is candles[2]
    assert list(view) == candles[:3]
    assert list(view[1:3]) == candles[1:3]
    assert list(view[::-1]) == list(reversed(candles[:3]))

    with pytest.raises(IndexError):
        _ = view[3]
    with pytest.raises(IndexError):
        _ = view[-4]


@pytest.mark.asyncio
async def test_isolated_harness_time_budgeted_cooperative_yield(monkeypatch: pytest.MonkeyPatch) -> None:
    """Both candle_sim and run_simulation cooperatively yield via asyncio.sleep(0.005) when a slice exceeds 15ms."""
    from unittest.mock import AsyncMock
    import monika.application.backtest.isolated_harness_candle_sim as candle_sim_mod
    import monika.application.backtest.isolated_harness_simulation as sim_mod
    from monika.application.analysis.strategies.base_strategy import EdgeSignal, EdgeStrategy
    from monika.application.backtest.isolated_strategy_harness import IsolatedStrategyBacktestHarness

    class _NoopStrat(EdgeStrategy):
        strategy_id = "yield_noop"

        async def evaluate(self, session, symbol, settings, as_of=None):
            return EdgeSignal(
                strategy_id=self.strategy_id,
                symbol=symbol,
                direction=None,
                valid=False,
                confidence=0.0,
                rationale="hold",
            )

    sleeps: list[float] = []
    real_sleep = __import__("asyncio").sleep

    async def _recording_sleep(delay: float, *a: Any, **kw: Any) -> Any:
        sleeps.append(delay)
        return await real_sleep(0, *a, **kw)

    # Advance monotonic clock in 20ms jumps so slice budget >= 0.015s triggers deterministically
    ticks = iter([float(k) * 0.020 for k in range(200)])
    monkeypatch.setattr(candle_sim_mod.time, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(candle_sim_mod.asyncio, "sleep", _recording_sleep)

    candles = _make_candles(30)
    harness = IsolatedStrategyBacktestHarness(strategy=_NoopStrat, symbol="EURUSD", settings={})
    m1 = await harness._run_simulation_on_candles(candles)
    assert m1.total_trades == 0
    assert any(d == pytest.approx(0.005) for d in sleeps)

    # Same verification for run_simulation()
    sleeps.clear()
    ticks2 = iter([float(k) * 0.020 for k in range(200)])
    monkeypatch.setattr(sim_mod.time, "monotonic", lambda: next(ticks2))
    monkeypatch.setattr(sim_mod.asyncio, "sleep", _recording_sleep)
    monkeypatch.setattr(harness, "fetch_historical_candles", AsyncMock(return_value=candles))
    m2 = await harness.run_simulation(session=None, min_candles=20, burn_in_bars=15)
    assert m2.total_trades == 0
    assert any(d == pytest.approx(0.005) for d in sleeps)
