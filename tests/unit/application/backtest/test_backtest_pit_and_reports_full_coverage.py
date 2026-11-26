from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Collection, Dict, List, Optional, Sequence
import concurrent.futures

import pytest

from monika.application.analysis.strategies.base_strategy import EdgeSignal, EdgeStrategy
from monika.application.analysis.strategies.registry import StrategyRegistry
import monika.application.backtest.batch_scenario_runner as bsr_mod
from monika.application.backtest.batch_scenario_runner import (
    BatchScenarioRunner,
    MarketScenario,
    ScenarioResult,
    _execute_single_scenario_worker,
)
import monika.application.backtest.pit_ai_runner as pit_ai_mod
import monika.application.backtest.pit_quant_runner as pit_quant_mod
import monika.application.backtest.pit_replay_runner as pit_replay_mod
import monika.application.backtest.point_in_time_engine as pit_mod
from monika.application.backtest.outcome_evaluator import OutcomeEvaluator
from monika.application.backtest.point_in_time_engine import PointInTimeBacktestEngine
from monika.application.backtest.report_generator import ReportGenerator
from monika.core.risk.quant_scorecard import AI_DISCRETIONARY_SLOT
import monika.domain.ports.backtest_port as backtest_port_mod
from monika.domain.ports.backtest_port import BacktestRunRecord, BacktestTradeRecord
import monika.domain.ports.runtime_ports as runtime_ports_mod


class _PitSession:
    def __init__(self) -> None:
        self.info: Dict[str, Any] = {}


class _PitBacktestPort:
    def __init__(
        self,
        *,
        ohlcv_rows: Optional[List[Dict[str, Any]]] = None,
        ohlcv_by_tf: Optional[Dict[str, List[Dict[str, Any]]]] = None,
        analyses: Optional[List[Dict[str, Any]]] = None,
        pit_records: Optional[List[Any]] = None,
    ) -> None:
        self.ohlcv_rows = ohlcv_rows if ohlcv_rows is not None else []
        self.ohlcv_by_tf = ohlcv_by_tf or {}
        self.analyses = analyses or []
        self.pit_records = pit_records or []
        self.created_runs: List[BacktestRunRecord] = []
        self.saved_runs: List[tuple[BacktestRunRecord, Sequence[BacktestTradeRecord]]] = []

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
        if "EMPTY_SYM" in sym_set:
            return []
        tf_up = timeframe.upper()
        base = self.ohlcv_by_tf.get(tf_up, self.ohlcv_rows)
        if not base:
            return []
        rows: List[Dict[str, Any]] = []
        for r in base:
            ts = r["timestamp"]
            r_sym = str(r.get("symbol") or "").upper()
            if r_sym and sym_set and r_sym not in sym_set:
                continue
            if start_date is not None and ts < start_date:
                continue
            if end_date is not None and ts > end_date:
                continue
            if as_of is not None and ts > as_of:
                continue
            rows.append(dict(r))
        rows.sort(key=lambda x: x["timestamp"], reverse=not ascending)
        if limit is not None:
            rows = rows[:limit]
        return rows

    async def get_closed_paper_trades(self, since: datetime, as_of: datetime) -> List[Dict[str, Any]]:
        return []

    async def get_replay_analyses(
        self,
        start_date: datetime,
        end_date: datetime,
        *,
        symbols: Optional[Sequence[str]] = None,
        strategies: Optional[Sequence[str]] = None,
    ) -> List[Dict[str, Any]]:
        return list(self.analyses)

    async def create_backtest_run(self, run_record: BacktestRunRecord) -> int:
        run_record.id = len(self.created_runs) + 1
        self.created_runs.append(run_record)
        return run_record.id

    async def save_backtest_run_and_trades(
        self, run_record: BacktestRunRecord, trades: Sequence[BacktestTradeRecord]
    ) -> None:
        self.saved_runs.append((run_record, list(trades)))

    async def query_point_in_time_records(
        self,
        model_cls: Any,
        start_win: datetime,
        effective_cutoff: datetime,
        symbol: Optional[str] = None,
    ) -> List[Any]:
        return list(self.pit_records)


@pytest.fixture()
def pit_ports(monkeypatch: pytest.MonkeyPatch):
    prev_bt = backtest_port_mod._BACKTEST_DATA_PORT_FACTORY
    prev_sess = runtime_ports_mod._SESSION_SCOPE_FACTORY

    def _install(port: Optional[_PitBacktestPort], *, sess_obj: Optional[_PitSession] = None):
        backtest_port_mod.register_backtest_data_port_factory((lambda _s=None: port) if port is not None else None)

        @asynccontextmanager
        async def _scope():
            yield (sess_obj if sess_obj is not None else _PitSession())

        runtime_ports_mod.register_db_session_scope_factory(_scope)

    yield _install

    backtest_port_mod.register_backtest_data_port_factory(prev_bt)
    runtime_ports_mod.register_db_session_scope_factory(prev_sess)


class _FakeSizer:
    def __init__(self, *, valid: bool = True, lots: float = 0.1):
        self.risk_percent = 1.0
        self.valid = valid
        self.lots = lots

    async def calculate_with_session(self, **kwargs):
        return SimpleNamespace(is_valid=self.valid, recommended_lots=self.lots)


class _FakeGate:
    def __init__(self, *, approved: bool = True, explode: bool = False):
        self.approved = approved
        self.explode = explode

    async def check(self, **kwargs):
        if self.explode:
            raise RuntimeError("gate unavailable")
        return SimpleNamespace(approved=self.approved, rejection_reasons=["risk veto"])


def test_batch_scenario_runner_worker_and_orchestrator(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. Synthetic ticks >= 2 with wins + losses triggering passed and vetoed
    sc_ticks = MarketScenario(
        scenario_id="sc1",
        title="Flash",
        symbol="EURUSD",
        timeframe="H1",
        event_type="flash_crash",
        start_time="",
        end_time="",
        synthetic_ticks=[{"price_delta": 10.0}, {"price_delta": -2.0}, {"price_delta": 5.0}],
    )
    out_ticks = _execute_single_scenario_worker(
        {
            "scenario_id": sc_ticks.scenario_id,
            "symbol": sc_ticks.symbol,
            "synthetic_ticks": sc_ticks.synthetic_ticks,
        }
    )
    assert out_ticks["status"] == "passed"
    assert out_ticks["total_trades"] == 3

    # Single tick -> sharpe = 0.0 branch; huge loss triggers max_dd >= 500 -> vetoed
    out_veto = _execute_single_scenario_worker(
        {
            "scenario_id": "sc_veto",
            "symbol": "XAUUSD",
            "synthetic_ticks": [{"price_delta": -700.0}],
        }
    )
    assert out_veto["status"] == "vetoed"
    assert out_veto["sharpe_ratio"] == 0.0

    # Exception branch inside worker
    out_err = _execute_single_scenario_worker(
        {"scenario_id": "sc_err", "symbol": "EURUSD", "synthetic_ticks": [{"price_delta": "bad-float"}]}
    )
    assert out_err["status"] == "error"

    # DB-backed path (naive ISO strings normalized to UTC + mocked engine.run)
    class _StubDBEngine:
        def __init__(self, start_date, end_date, symbols=None, settings=None):
            self.start_date = start_date
            self.end_date = end_date

        async def run(self):
            return BacktestRunRecord(
                initial_equity=10000.0,
                final_equity=10500.0,
                max_drawdown_pct=2.0,
                total_trades=4,
                win_rate=75.0,
                sharpe_ratio=1.5,
            )

    monkeypatch.setattr("monika.application.backtest.point_in_time_engine.PointInTimeBacktestEngine", _StubDBEngine)
    for ts_pair in (("2025-01-01T00:00:00", "2025-01-02T00:00:00"), ("2025-01-01T00:00:00Z", "2025-01-02T00:00:00Z")):
        out_db = _execute_single_scenario_worker(
            {
                "scenario_id": "sc_db",
                "symbol": "EURUSD",
                "start_time": ts_pair[0],
                "end_time": ts_pair[1],
                "parameters": {},
            }
        )
        assert out_db["status"] == "passed"
        assert out_db["net_pnl_usd"] == pytest.approx(500.0)

    # BatchScenarioRunner validation & in-process executor (thread pool avoids spawn overhead under coverage)
    runner = BatchScenarioRunner(output_dir=tmp_path, max_workers=1)
    with pytest.raises(ValueError, match="Invalid output file name"):
        runner.run_scenarios([sc_ticks], output_file_name="../escape.jsonl")

    # Monkeypatch resolve only on one scenario call to test out_path.is_relative_to guard
    real_resolve = Path.resolve

    def _escaped_resolve(p: Path, *a, **kw):
        res = real_resolve(p, *a, **kw)
        if res.name == "escape_check.jsonl":
            return res.parent.parent / "escape_check.jsonl"
        return res

    monkeypatch.setattr(Path, "resolve", _escaped_resolve)
    with pytest.raises(ValueError, match="escapes benchmark directory"):
        runner.run_scenarios([sc_ticks], output_file_name="escape_check.jsonl")
    monkeypatch.undo()

    # Inline ThreadPoolExecutor replacement via public ProcessPoolExecutor attribute
    class _InlineThreadPool(concurrent.futures.ThreadPoolExecutor):
        pass

    monkeypatch.setattr(bsr_mod.concurrent.futures, "ProcessPoolExecutor", _InlineThreadPool)
    results = runner.run_scenarios(
        [sc_ticks, MarketScenario("sc2", "S2", "EURUSD", "H1", "rate_hike", "", "", [{"price_delta": 1.0}])],
        output_file_name="results.jsonl",
    )
    assert len(results) == 2
    assert (tmp_path / "results.jsonl").exists()

    # Worker future exception path inside run_scenarios
    class _ExplodingPool:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def submit(self, fn, payload):
            f: concurrent.futures.Future = concurrent.futures.Future()
            f.set_exception(RuntimeError("worker crashed"))
            return f

    monkeypatch.setattr(bsr_mod.concurrent.futures, "ProcessPoolExecutor", _ExplodingPool)
    err_results = runner.run_scenarios([sc_ticks], output_file_name="results.jsonl")
    assert err_results == []


def test_report_generator_remaining_edges(capsys: pytest.CaptureFixture[str]) -> None:
    d0 = datetime(2025, 1, 6, 10, 0, tzinfo=timezone.utc)
    d1 = d0 + timedelta(days=5)

    # _get_trade_usd via `.pnl` and `.pnl_equity_pct` + downside_std <= 1e-8 Sortino fallback + inferred dates + date parser fallbacks
    t_pnl = SimpleNamespace(
        symbol="EURUSD",
        entry_time=d0,
        exit_time=d0 + timedelta(days=1),
        pnl=200.0,
        pnl_pct=2.0,
    )
    t_eq_pct = SimpleNamespace(
        symbol="EURUSD",
        entry_time=d0 + timedelta(days=2),
        exit_time=d1,
        pnl_equity_pct=-5.0,
        pnl_pct=-5.0,
    )
    run_obj = BacktestRunRecord(mode="replay", initial_equity=10000.0, start_date=None, end_date=None)
    curve = [
        10000.0,  # non-dict point skipped by resampler (303->302)
        {"timestamp": None, "equity": 10000.0},
        {"timestamp": (d0 + timedelta(days=1)).strftime("%Y-%m-%d") + " EXTRA", "equity": 10200.0},
        {"timestamp": "unparseable-date", "equity": 9700.0},
        {"timestamp": 12345, "equity": 9700.0},
        {"timestamp": d1, "equity": 9700.0},
    ]
    rg = ReportGenerator(
        run=run_obj,
        trades=[t_pnl, t_eq_pct],
        equity_curve=curve,
        start_date=None,
        end_date=None,
        benchmark_returns=[0.001, 0.002, -0.001, 0.003],
        benchmark_symbol="SPX",
    )
    rg.calculate_metrics()
    d = rg.to_dict()
    assert d["total_trades"] == 2
    assert rg.compute_benchmark_comparison(benchmark_returns=[]) is None
    assert rg.benchmark_metrics is not None

    # Micro-negative downside_std <= 1e-8 branch (line 139) while preserving > 1e-8 run above
    rg_tiny_loss = ReportGenerator(
        run=BacktestRunRecord(initial_equity=10000.0),
        trades=[SimpleNamespace(symbol="EURUSD", entry_time=d0, exit_time=d1, pnl=-1e-9, pnl_pct=-1e-9)],
        equity_curve=[{"timestamp": d0, "equity": 10000.0}, {"timestamp": d1, "equity": 10000.0 - 1e-9}],
        start_date=d0,
        end_date=d1,
    )
    rg_tiny_loss.calculate_metrics()
    assert rg_tiny_loss.sortino_ratio == 0.0

    # No strat returns (single day span and no trade times -> empty strat_rets -> returns None at line 388)
    t_no_times = SimpleNamespace(symbol="EURUSD", entry_time=None, exit_time=None, pnl=100.0, pnl_pct=1.0)
    rg_short = ReportGenerator(
        run=BacktestRunRecord(initial_equity=10000.0), trades=[t_no_times], start_date=d0, end_date=d0
    )
    assert rg_short.compute_benchmark_comparison(benchmark_returns=[0.01, 0.02, 0.03]) is None

    # All-None equity_curve -> equities == [] else branch (lines 179-180)
    rg_null_curve = ReportGenerator(
        run=BacktestRunRecord(initial_equity=10000.0),
        trades=[t_pnl],
        equity_curve=[None],
        start_date=d0,
        end_date=d1,
    )
    rg_null_curve.calculate_metrics()
    assert rg_null_curve.run.max_drawdown_pct == 0.0

    # build_run_card (datetime and non-datetime dates) & print_summary without monte_carlo_results or run dates
    card = rg.build_run_card("test_strat", ["EURUSD"], timeframe="H1")
    assert card.strategy_name == "test_strat"
    rg_print = ReportGenerator(
        run=BacktestRunRecord(
            mode="full",
            initial_equity=10000.0,
            final_equity=10200.0,
            total_trades=1,
            win_rate=100.0,
            profit_factor=1.0,
            sharpe_ratio=1.0,
            max_drawdown_pct=0.0,
        ),
        trades=[t_pnl],
    )
    rg_print.print_summary()
    captured = capsys.readouterr().out
    assert "INSTITUTIONAL BACKTEST REPORT" in captured


@pytest.mark.asyncio
async def test_point_in_time_engine_core_replay_and_parity(pit_ports, monkeypatch: pytest.MonkeyPatch) -> None:
    t0 = datetime(2025, 1, 6, 10, 0)  # naive intentionally
    t1 = datetime(2025, 1, 7, 10, 0)  # naive intentionally

    # Test fail-closed gate init error when enforce_risk_gate=True vs suppressed when False
    def _boom_gate(**kw):
        raise RuntimeError("broken gate")

    monkeypatch.setattr("monika.application.bootstrap.resolve_shared_risk_gate", _boom_gate)
    with pytest.raises(RuntimeError, match="RiskGate initialization failed"):
        PointInTimeBacktestEngine(t0, t1, settings={"backtest": {"enforce_risk_gate": True}})

    # When enforce_risk_gate=False & broken broker/exec factories -> falls back cleanly
    def _boom_adapter(*a, **kw):
        raise RuntimeError("no adapter")

    monkeypatch.setattr(
        "monika.application.bootstrap.resolve_shared_execution_service",
        lambda **kw: (_ for _ in ()).throw(RuntimeError("no exec")),
    )
    monkeypatch.setattr(pit_mod, "create_simulated_broker_adapter", _boom_adapter)
    eng_fb = PointInTimeBacktestEngine(
        t0,
        t1,
        settings={"backtest": {"enforce_risk_gate": False}},
        position_sizer=_FakeSizer(),
    )
    assert eng_fb.gate is None and eng_fb.broker_adapter is None and eng_fb.execution_service is None
    # execute_trade_parity returns None if execution_service is None
    assert await eng_fb.execute_trade_parity(_PitSession(), SimpleNamespace()) is None
    monkeypatch.undo()

    # Check start_date >= end_date validation
    with pytest.raises(ValueError, match="must be earlier"):
        PointInTimeBacktestEngine(t1, t0)

    # _evaluation_kwargs_for_trade across all strategy ids & hybrid discretionary slot
    for sid, exp_tf in [
        ("connors_rsi2_equity", "D1"),
        ("asia_brk_metals", "M15"),
        ("metals_donchian_trend", "H4"),
        ("london_gold_breakout", "H1"),
    ]:
        kw = PointInTimeBacktestEngine._evaluation_kwargs_for_trade(
            BacktestTradeRecord(symbol="EURUSD", source_strategy_id=sid)
        )
        assert kw["timeframe"] == exp_tf
    kw_hybrid = PointInTimeBacktestEngine._evaluation_kwargs_for_trade(
        BacktestTradeRecord(symbol="EURUSD", decision_source="ai_confluence"),
        decision_mode="hybrid",
    )
    assert kw_hybrid["timeframe"] == "M15"
    assert PointInTimeBacktestEngine._evaluation_kwargs_for_trade(BacktestTradeRecord(symbol="EURUSD")) == {}

    # Replay mode with use_execution_service=True: missing SL/TP skipped, rejected execution, executed trade
    class _FakeBroker:
        symbol_spread_pips = {"EURUSD": 1.2}
        default_spread_pips = 1.5

        def __init__(self) -> None:
            self.ticks: List[Any] = []

        def set_tick(self, symbol, bid, ask, timestamp=None):
            self.ticks.append((symbol, bid, ask, timestamp))

    class _FakeExecService:
        def __init__(self) -> None:
            self.calls = 0

        async def execute_analysis(self, session, analysis, account_equity):
            self.calls += 1
            if self.calls == 1:
                return SimpleNamespace(executed=False, risk_approved=False, summary=lambda: "denied")
            return SimpleNamespace(
                executed=True,
                risk_approved=True,
                executed_price=None,
                executed_lots=None,
                sizing=SimpleNamespace(recommended_lots=0.2),
                summary=lambda: "ok",
            )

    t0_utc = datetime(2025, 1, 6, 10, 0, tzinfo=timezone.utc)
    t1_utc = datetime(2025, 1, 7, 10, 0, tzinfo=timezone.utc)
    analyses_exec = [
        {
            "symbol": "EURUSD",
            "decision": "buy",
            "generated_at": t0_utc,
            "price_at_analysis": None,
            "entry_price": 1.1,
            "stop_loss": None,
            "take_profit": 1.12,
            "confidence": 0.8,
            "confluence_score": 8,
            "rationale": "",
        },
        {
            "symbol": "EURUSD",
            "decision": "buy",
            "generated_at": t0_utc,
            "price_at_analysis": 1.10,
            "stop_loss": 1.09,
            "take_profit": 1.12,
            "confidence": 0.8,
            "confluence_score": 8,
            "rationale": "deny",
        },
        {
            "symbol": "EURUSD",
            "decision": "buy",
            "generated_at": t0_utc + timedelta(hours=1),
            "price_at_analysis": 1.10,
            "stop_loss": 1.09,
            "take_profit": 1.12,
            "confidence": 0.8,
            "confluence_score": 8,
            "rationale": "ok",
        },
    ]
    bars_h1 = [
        {
            "symbol": "EURUSD",
            "timestamp": t0_utc + timedelta(hours=2),
            "open": 1.10,
            "high": 1.125,
            "low": 1.095,
            "close": 1.12,
            "volume": 100.0,
        },
    ]
    port = _PitBacktestPort(ohlcv_by_tf={"H1": bars_h1}, analyses=analyses_exec)
    pit_ports(port)

    broker = _FakeBroker()
    eng_parity = PointInTimeBacktestEngine(
        t0_utc,
        t1_utc,
        mode="replay",
        broker_adapter=broker,
        execution_service=_FakeExecService(),
        use_execution_service=True,
        position_sizer=_FakeSizer(),
        risk_gate=_FakeGate(approved=True),
    )
    run_rec = await eng_parity.run()
    assert len(broker.ticks) == 2
    assert len(port.created_runs) == 1 and len(port.saved_runs) == 1
    assert run_rec.total_trades == 1

    # Replay mode with use_execution_service=False: invalid SL, invalid sizing, gate veto, gate exception, evaluator error fallback -> resolved in run()
    analyses_std = [
        {
            "symbol": "EURUSD",
            "decision": "buy",
            "generated_at": t0_utc,
            "price_at_analysis": 1.1,
            "entry_price": 1.1,
            "stop_loss": None,
            "take_profit": 1.12,
            "confidence": 0.8,
            "confluence_score": 8,
            "rationale": "skip",
        },
        {
            "symbol": "EURUSD",
            "decision": "buy",
            "generated_at": t0_utc,
            "price_at_analysis": 1.1,
            "entry_price": 1.1,
            "stop_loss": 1.09,
            "take_profit": 1.12,
            "confidence": 0.8,
            "confluence_score": 8,
            "rationale": "go",
        },
    ]
    port_std = _PitBacktestPort(ohlcv_by_tf={"H1": bars_h1}, analyses=analyses_std)
    pit_ports(port_std)
    eng_bad_sz = PointInTimeBacktestEngine(
        t0_utc,
        t1_utc,
        mode="replay",
        position_sizer=_FakeSizer(valid=False),
        risk_gate=_FakeGate(approved=True),
        broker_adapter=broker,
        execution_service=_FakeExecService(),
    )
    await eng_bad_sz.run()
    assert len(eng_bad_sz.trades) == 0

    eng_veto = PointInTimeBacktestEngine(
        t0_utc,
        t1_utc,
        mode="replay",
        position_sizer=_FakeSizer(valid=True),
        risk_gate=_FakeGate(approved=False),
        broker_adapter=broker,
        execution_service=_FakeExecService(),
    )
    await eng_veto.run()
    assert len(eng_veto.trades) == 0

    eng_gate_err = PointInTimeBacktestEngine(
        t0_utc,
        t1_utc,
        mode="replay",
        position_sizer=_FakeSizer(valid=True),
        risk_gate=_FakeGate(explode=True),
        broker_adapter=broker,
        execution_service=_FakeExecService(),
    )
    await eng_gate_err.run()
    assert len(eng_gate_err.trades) == 0

    # Evaluator raises during inline eval -> appended unresolved -> settled by _resolve_trade in run()
    eng_eval_err = PointInTimeBacktestEngine(
        t0_utc,
        t1_utc,
        mode="replay",
        position_sizer=_FakeSizer(valid=True),
        risk_gate=_FakeGate(approved=True),
        broker_adapter=broker,
        execution_service=_FakeExecService(),
    )
    orig_calib = OutcomeEvaluator.calibrate_from_db

    async def _boom_calib(self, *a, **kw):
        raise RuntimeError("calib failed")

    eval_calls = 0
    orig_eval = OutcomeEvaluator.evaluate_trade

    async def _first_boom_eval(self, trade, **kw):
        nonlocal eval_calls
        eval_calls += 1
        if eval_calls == 1:
            raise RuntimeError("inline boom")
        return await orig_eval(self, trade, **kw)

    monkeypatch.setattr(OutcomeEvaluator, "calibrate_from_db", _boom_calib)
    monkeypatch.setattr(OutcomeEvaluator, "evaluate_trade", _first_boom_eval)
    await eng_eval_err.run()
    assert len(eng_eval_err.trades) == 1
    assert eng_eval_err.trades[0].exit_reason == "tp_hit"

    # Coverage for Replay Parity Mode evaluator exception + Replay no-evaluator / 0-lots / None entry_price in parity
    class _ApproveExecService:
        async def execute_analysis(self, session, analysis, account_equity):
            return SimpleNamespace(
                executed=True,
                risk_approved=True,
                executed_price=1.1,
                executed_lots=0.1,
                sizing=None,
                summary=lambda: "ok",
            )

    eng_no_eval_parity = PointInTimeBacktestEngine(
        t0_utc,
        t1_utc,
        mode="replay",
        broker_adapter=broker,
        execution_service=_ApproveExecService(),
        use_execution_service=True,
        position_sizer=_FakeSizer(),
        risk_gate=_FakeGate(approved=True),
    )
    assert (
        await eng_no_eval_parity.execute_trade_parity(
            _PitSession(),
            SimpleNamespace(
                symbol="EURUSD",
                decision="buy",
                price_at_analysis=None,
                entry_price=None,
                generated_at=None,
                stop_loss=1.09,
                take_profit=1.12,
                confidence=0.8,
                confluence_score=8,
                rationale="x",
            ),
        )
        is not None
    )

    monkeypatch.setattr(
        OutcomeEvaluator, "evaluate_trade", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("eval err"))
    )
    eng_no_eval_parity._evaluator = OutcomeEvaluator()
    await eng_no_eval_parity._run_replay_mode()

    # Standard replay with _evaluator=None and lots=0.0 -> lines 151 & 153->78
    eng_std_no_eval = PointInTimeBacktestEngine(
        t0_utc,
        t1_utc,
        mode="replay",
        broker_adapter=broker,
        execution_service=_ApproveExecService(),
        position_sizer=_FakeSizer(valid=True, lots=0.0),
        risk_gate=_FakeGate(approved=True),
    )
    await eng_std_no_eval._run_replay_mode()

    # Restore original evaluate_trade cleanly before _record_and_evaluate_trade / None DB port run
    monkeypatch.setattr(OutcomeEvaluator, "evaluate_trade", orig_eval)
    eng_lazy_eval = PointInTimeBacktestEngine(
        t0_utc,
        t1_utc,
        mode="replay",
        position_sizer=_FakeSizer(),
        risk_gate=_FakeGate(),
        broker_adapter=broker,
        execution_service=_ApproveExecService(),
    )
    assert eng_lazy_eval._evaluator is None
    await eng_lazy_eval._record_and_evaluate_trade(
        BacktestTradeRecord(
            symbol="EURUSD",
            direction="buy",
            entry_time=t0_utc,
            entry_price=1.1,
            stop_loss=1.09,
            take_profit=1.12,
            executed_lots=0.1,
        )
    )
    assert eng_lazy_eval._evaluator is not None

    # PointInTimeBacktestEngine.run() with bt_port=None (registered AFTER construction!)
    eng_no_port = PointInTimeBacktestEngine(
        t0_utc,
        t1_utc,
        mode="replay",
        position_sizer=_FakeSizer(),
        risk_gate=_FakeGate(),
        broker_adapter=broker,
        execution_service=_ApproveExecService(),
    )
    pit_ports(None)
    await eng_no_port.run()

    # _settle_trades_up_to fallback pnl_pct->pnl_usd & _resolve_trade fallback
    eng_settle = PointInTimeBacktestEngine(t0_utc, t1_utc, position_sizer=_FakeSizer(), risk_gate=_FakeGate())
    t_unset = BacktestTradeRecord(
        symbol="EURUSD", entry_time=t0_utc, exit_time=t0_utc + timedelta(hours=1), pnl_pct=2.0
    )
    t_future = BacktestTradeRecord(
        symbol="EURUSD", entry_time=t0_utc, exit_time=t1_utc + timedelta(hours=5), pnl_pct=1.0
    )
    eng_settle._unsettled_trades = [(t_unset, {"pnl_usd": None}), (t_future, {"pnl_usd": 10.0})]
    eng_settle._settle_trades_up_to(t1_utc)
    assert eng_settle.equity == pytest.approx(10200.0)
    assert len(eng_settle._unsettled_trades) == 1
    assert (
        len(
            eng_settle._active_positions_snapshot(
                {"k": {"expiry": t1_utc + timedelta(hours=1), "symbol": "EURUSD"}}, t1_utc
            )
        )
        == 1
    )

    class _MinEval(OutcomeEvaluator):
        async def evaluate_trade(self, trade, apply_costs=True, **kw):
            return {
                "exit_time": None,
                "exit_price": 1.1,
                "exit_reason": "timeout",
                "pnl_pips": 0.0,
                "pnl_pct": 1.0,
                "pnl_usd": None,
            }

    resolved_usd = await eng_settle._resolve_trade(BacktestTradeRecord(symbol="EURUSD", entry_time=t0_utc), _MinEval())
    assert resolved_usd > 0.0


@pytest.mark.asyncio
async def test_pit_ai_and_langgraph_runners(pit_ports, monkeypatch: pytest.MonkeyPatch) -> None:
    t0 = datetime(2025, 1, 6, 10, 0, tzinfo=timezone.utc)
    t1 = datetime(2025, 1, 6, 16, 0, tzinfo=timezone.utc)

    # 1. get_point_in_time_data (with port & None port — register None AFTER engine init so bootstrap doesn't overwrite)
    eng_none = PointInTimeBacktestEngine(
        t0, t1, settings={"backtest": {"enforce_risk_gate": False}}, position_sizer=_FakeSizer(), risk_gate=None
    )
    pit_ports(None)
    assert await eng_none.get_point_in_time_data(_PitSession(), object, t0, vintage_date=t0 - timedelta(days=1)) == []

    bars = [
        {
            "symbol": "EURUSD",
            "timestamp": t0 - timedelta(hours=1),
            "open": 1.1,
            "high": 1.11,
            "low": 1.09,
            "close": 1.105,
            "volume": 10.0,
        },
        {
            "symbol": "EURUSD",
            "timestamp": t0 + timedelta(hours=1),
            "open": 1.105,
            "high": 1.12,
            "low": 1.10,
            "close": 1.118,
            "volume": 10.0,
        },
        {
            "symbol": "GBPUSD",
            "timestamp": t0 - timedelta(hours=1),
            "open": 1.2,
            "high": 1.21,
            "low": 1.19,
            "close": 1.205,
            "volume": 10.0,
        },
        {
            "symbol": "GBPUSD",
            "timestamp": t0 + timedelta(hours=1),
            "open": 1.205,
            "high": 1.22,
            "low": 1.18,
            "close": 1.19,
            "volume": 10.0,
        },
        {
            "symbol": "XAUUSD",
            "timestamp": t0 - timedelta(hours=1),
            "open": 2000.0,
            "high": 2005.0,
            "low": 1995.0,
            "close": 2002.0,
            "volume": 10.0,
        },
        {
            "symbol": "XAUUSD",
            "timestamp": t0 + timedelta(hours=1),
            "open": 2002.0,
            "high": 2010.0,
            "low": 1990.0,
            "close": 2008.0,
            "volume": 10.0,
        },
        {
            "symbol": "XAGUSD",
            "timestamp": t0 - timedelta(hours=10),
            "open": 30.0,
            "high": 31.0,
            "low": 29.0,
            "close": 30.5,
            "volume": 10.0,
        },
        {
            "symbol": "AAPL.NAS",
            "timestamp": t0 - timedelta(days=1),
            "open": 200.0,
            "high": 202.0,
            "low": 198.0,
            "close": 201.0,
            "volume": 10.0,
        },
    ]
    pit_ports(_PitBacktestPort(ohlcv_by_tf={"H1": bars, "D1": bars}, pit_records=["rec1"]))
    assert await eng_none.get_point_in_time_data(_PitSession(), object, t0, symbol="EURUSD") == ["rec1"]

    # 2. Full mode AI confluence step exercising all branches cleanly
    conf_mode = "buy_infer"

    async def _fake_conf(**kw):
        sym = kw["symbol"]
        if conf_mode == "boom":
            raise RuntimeError("conf boom")
        if sym == "EURUSD":
            return {"buy_potential_score": 16, "sell_potential_score": 2, "dominant_direction": None}
        if sym == "GBPUSD":
            return {"buy_potential_score": 2, "sell_potential_score": 16, "dominant_direction": "sell"}
        if sym == "XAUUSD":
            return {"buy_potential_score": 16, "sell_potential_score": 2, "dominant_direction": "buy"}
        if sym == "XAGUSD":
            return {"buy_potential_score": 16, "sell_potential_score": 2, "dominant_direction": "buy"}
        return {"buy_potential_score": 5, "sell_potential_score": 5, "dominant_direction": "neutral"}

    thresh_boom = False

    async def _fake_thresh(*a, **kw):
        if thresh_boom:
            raise RuntimeError("no thresh")
        return 12, {}

    regime_mode = "normal"

    async def _fake_regime(*a, **kw):
        if regime_mode == "chop":
            return {"regime": "VOLATILE_CHOP", "volatility_chop": {"chop_block": True}}
        if regime_mode == "boom":
            raise RuntimeError("regime crash")
        return {"regime": "TREND", "volatility_chop": {"chop_block": False}}

    adr_mode = "target"

    async def _fake_adr(*a, **kw):
        if adr_mode == "target":
            return {"target_sl_max_distance": 0.005}
        if adr_mode == "adr":
            return {"adr": 0.01}
        return {"error": "none"}

    monkeypatch.setattr(
        "monika.application.analysis.calculators.confluence_calculator.calculate_confluence", _fake_conf
    )
    monkeypatch.setattr(
        "monika.application.analysis.calculators.unified_threshold_calculator.compute_unified_confluence_threshold",
        _fake_thresh,
    )
    monkeypatch.setattr(
        "monika.application.analysis.calculators.technical_regime_calculator.classify_market_regime", _fake_regime
    )
    monkeypatch.setattr(
        "monika.application.analysis.calculators.daily_range_calculator.compute_daily_range_context", _fake_adr
    )

    eng_ai = PointInTimeBacktestEngine(
        t0,
        t1,
        mode="full",
        step_hours=6,
        settings={
            "trading": {
                "decision_mode": "ai_only",
                "strategy_profile": "ai_only",
                "allow_hedging": False,
                "risk": {"metals_max_concurrent": 1},
            }
        },
        symbols=["EURUSD", "GBPUSD", "XAUUSD", "XAGUSD", "AAPL.NAS", "EMPTY_SYM"],
        position_sizer=_FakeSizer(valid=True, lots=0.1),
        risk_gate=_FakeGate(approved=True),
    )
    active: Dict[str, Any] = {
        f"XAGUSD:{AI_DISCRETIONARY_SLOT}": {"symbol": "XAGUSD", "expiry": t0 + timedelta(hours=10), "direction": "buy"},
        f"GBPUSD:other": {
            "symbol": "GBPUSD",
            "expiry": t0 + timedelta(hours=10),
            "direction": "buy",
        },  # triggers allow_hedging=False skip on GBPUSD sell
    }
    sess = _PitSession()
    eng_ai._evaluator = OutcomeEvaluator()
    await eng_ai._run_ai_confluence_step(sess, ["EURUSD", "GBPUSD", "XAUUSD", "AAPL.NAS", "EMPTY_SYM"], t0, active)
    # Empty next bar on XAGUSD (has bar at t0 - 1h so not stale, no bar >= t0 -> line 170)
    bars_with_fresh_xag = [
        *bars,
        {
            "symbol": "XAGUSD",
            "timestamp": t0 - timedelta(hours=1),
            "open": 30.0,
            "high": 31.0,
            "low": 29.0,
            "close": 30.5,
            "volume": 10.0,
        },
    ]
    pit_ports(
        _PitBacktestPort(ohlcv_by_tf={"H1": bars_with_fresh_xag, "D1": bars_with_fresh_xag}, pit_records=["rec1"])
    )
    await eng_ai._run_ai_confluence_step(sess, ["XAGUSD"], t0, {})
    # Restore stale XAGUSD + active slot already open + metals cap reached
    pit_ports(_PitBacktestPort(ohlcv_by_tf={"H1": bars, "D1": bars}, pit_records=["rec1"]))
    await eng_ai._run_ai_confluence_step(sess, ["EURUSD", "XAUUSD", "XAGUSD"], t0, active)

    # Exercise error/fallback branches: threshold exception, regime exception, adr fallback, no next bar, gate veto/boom, evaluator None
    thresh_boom = True
    regime_mode = "boom"
    adr_mode = "none"
    eng_ai._evaluator = None
    await eng_ai._run_ai_confluence_step(
        sess,
        ["GBPUSD"],
        t0,
        {"XAGUSD:other": {"symbol": "XAGUSD", "expiry": t0}},
        eff_settings={"trading": {"allow_hedging": True}},
        eff_sizer=_FakeSizer(),
        eff_gate=_FakeGate(approved=False),
    )
    adr_mode = "adr"
    await eng_ai._run_ai_confluence_step(
        sess,
        ["GBPUSD"],
        t0,
        {},
        eff_settings={"trading": {"allow_hedging": True}},
        eff_sizer=_FakeSizer(),
        eff_gate=_FakeGate(explode=True),
    )
    regime_mode = "chop"
    await eng_ai._run_ai_confluence_step(sess, ["EURUSD"], t0, {})
    # Low confluence < threshold (161), empty next bar (170), invalid sizing (208), cfg_gate=None (210->244), inline eval error (261-266)
    thresh_boom = False
    regime_mode = "normal"
    adr_mode = "adr_zero"
    orig_calc_conf = _fake_conf

    async def _low_conf(**kw):
        return {"buy_potential_score": 5, "sell_potential_score": 2, "dominant_direction": "buy"}

    monkeypatch.setattr("monika.application.analysis.calculators.confluence_calculator.calculate_confluence", _low_conf)
    await eng_ai._run_ai_confluence_step(sess, ["EURUSD"], t0, {})
    monkeypatch.setattr(
        "monika.application.analysis.calculators.confluence_calculator.calculate_confluence", orig_calc_conf
    )

    # Empty next bar on XAGUSD (has past bar, no future bar)
    await eng_ai._run_ai_confluence_step(sess, ["XAGUSD"], t0, {})

    # ADR with adr == 0.0 -> 0.75% fallback (178->181), invalid sizing (208), enforce_risk_gate=False + eval error (210->244, 261-266)
    async def _zero_adr(*a, **kw):
        return {"adr": 0.0}

    monkeypatch.setattr(
        "monika.application.analysis.calculators.daily_range_calculator.compute_daily_range_context", _zero_adr
    )
    await eng_ai._run_ai_confluence_step(
        sess,
        ["EURUSD"],
        t0,
        {},
        eff_settings={"trading": {"allow_hedging": True}, "backtest": {"enforce_risk_gate": False}},
        eff_sizer=_FakeSizer(valid=False),
        eff_gate=None,
    )

    orig_eval_fn = OutcomeEvaluator.evaluate_trade
    eng_ai._evaluator = OutcomeEvaluator()
    monkeypatch.setattr(
        OutcomeEvaluator, "evaluate_trade", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("inline ai eval err"))
    )
    await eng_ai._run_ai_confluence_step(
        sess,
        ["EURUSD"],
        t0,
        {},
        eff_settings={"trading": {"allow_hedging": True}, "backtest": {"enforce_risk_gate": False}},
        eff_sizer=_FakeSizer(valid=True),
        eff_gate=None,
    )
    monkeypatch.setattr(OutcomeEvaluator, "evaluate_trade", orig_eval_fn)

    # _evaluator is None path (line 268) appends trade directly
    eng_ai._evaluator = None
    await eng_ai._run_ai_confluence_step(
        sess,
        ["EURUSD"],
        t0,
        {},
        eff_settings={"trading": {"allow_hedging": True}, "backtest": {"enforce_risk_gate": False}},
        eff_sizer=_FakeSizer(valid=True),
        eff_gate=None,
    )

    conf_mode = "boom"
    await eng_ai._run_ai_confluence_step(sess, ["EURUSD"], t0, {})
    # _run_full_mode end-to-end
    await eng_ai.run()

    # 3. LangGraph parity mode (scheduler helper properties + valid/invalid/veto/error/no-eval/bad-coords)
    class _StubGraph:
        def __init__(self, mode="ok"):
            self.mode = mode

        async def ainvoke(self, state, config=None):
            sched = config["configurable"]["scheduler"]
            _ = sched.fundamental_stage, sched.per_asset_stage, sched.paper_tracker
            await sched.should_skip_full_cycle()
            await sched._should_skip_full_cycle()
            await sched.log(state["session"], "hi")
            await sched._log(state["session"], "hi")
            await sched._get_symbol_paper_stats(state["session"], "EURUSD")
            await sched._refresh_data_sources(state["session"])
            await sched._pre_cycle_setup()
            await sched.paper_tracker.check_and_suspend_poor_performers()
            await sched.paper_tracker.get_suspended_symbols()
            await sched.paper_tracker.open_paper_trade()
            await sched.fundamental_stage.run()
            if self.mode == "boom":
                raise RuntimeError("graph boom")
            return {
                "actionable_trades": [
                    ("EURUSD", {"decision": "buy", "entry_price": 0.0, "stop_loss": 1.09, "take_profit": 1.12}),
                    (
                        "EURUSD",
                        {
                            "decision": "buy",
                            "entry_price": 1.1,
                            "stop_loss": 1.09,
                            "take_profit": 1.12,
                            "confidence": 80,
                        },
                    ),
                    {"symbol": "GBPUSD", "decision": "wait"},
                ]
            }

    monkeypatch.setattr("monika.application.graph.workflow.build_trading_graph", lambda: _StubGraph("ok"))
    # Test valid + evaluator error + evaluator=None + enforce_risk_gate=False + invalid sizing
    eng_lg = PointInTimeBacktestEngine(
        t0,
        t0 + timedelta(hours=1),
        mode="langgraph_parity",
        symbols=["EURUSD"],
        position_sizer=_FakeSizer(),
        risk_gate=_FakeGate(approved=True),
    )
    eng_lg._unsettled_trades = [(BacktestTradeRecord(symbol="EURUSD", direction="buy", executed_lots=0.1), {})]
    await eng_lg.run()
    assert len(eng_lg.trades) >= 1

    eng_lg_no_gate = PointInTimeBacktestEngine(
        t0,
        t0 + timedelta(hours=1),
        mode="langgraph_parity",
        symbols=["EURUSD"],
        settings={"backtest": {"enforce_risk_gate": False}},
        position_sizer=_FakeSizer(),
        risk_gate=None,
    )
    await eng_lg_no_gate._run_langgraph_parity_mode()
    assert len(eng_lg_no_gate.trades) == 1

    eng_lg_bad_sz = PointInTimeBacktestEngine(
        t0,
        t0 + timedelta(hours=1),
        mode="langgraph_parity",
        symbols=["EURUSD"],
        position_sizer=_FakeSizer(valid=False),
        risk_gate=_FakeGate(),
    )
    await eng_lg_bad_sz._run_langgraph_parity_mode()

    eng_lg_veto = PointInTimeBacktestEngine(
        t0,
        t0 + timedelta(hours=1),
        mode="langgraph_parity",
        symbols=["EURUSD"],
        position_sizer=_FakeSizer(),
        risk_gate=_FakeGate(approved=False),
    )
    await eng_lg_veto._run_langgraph_parity_mode()
    # Evaluator exception inside LangGraph parity (lines 358-360)
    eng_lg_eval_err = PointInTimeBacktestEngine(
        t0,
        t0 + timedelta(hours=1),
        mode="langgraph_parity",
        symbols=["EURUSD"],
        position_sizer=_FakeSizer(),
        risk_gate=_FakeGate(approved=True),
    )
    eng_lg_eval_err._evaluator = OutcomeEvaluator()
    monkeypatch.setattr(
        OutcomeEvaluator, "evaluate_trade", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("lg eval err"))
    )
    await eng_lg_eval_err._run_langgraph_parity_mode()
    monkeypatch.setattr(OutcomeEvaluator, "evaluate_trade", orig_eval_fn)

    eng_lg_gerr = PointInTimeBacktestEngine(
        t0,
        t0 + timedelta(hours=1),
        mode="langgraph_parity",
        symbols=["EURUSD"],
        position_sizer=_FakeSizer(),
        risk_gate=_FakeGate(explode=True),
    )
    await eng_lg_gerr._run_langgraph_parity_mode()
    monkeypatch.setattr("monika.application.graph.workflow.build_trading_graph", lambda: _StubGraph("boom"))
    await eng_lg_gerr._run_langgraph_parity_mode()


@pytest.mark.asyncio
async def test_pit_quant_runner_full_branches(pit_ports, monkeypatch: pytest.MonkeyPatch) -> None:
    t0 = datetime(2025, 1, 6, 6, 0, tzinfo=timezone.utc)
    t1 = datetime(2025, 1, 7, 18, 0, tzinfo=timezone.utc)

    # Custom strategies covering: valid with compatible_regimes, raising evaluate, invalid sig, missing SL, <=0 entry
    class _QuantOkStrategy(EdgeStrategy):
        strategy_id = "test_quant_ok"
        compatible_regimes = ("TREND",)
        applicable_symbols = ("XAUUSD",)

        def __init__(self, settings=None):
            super().__init__(settings or {})
            self.cfg = {}

        def is_enabled(self, symbol: str) -> bool:
            return True

        def is_regime_compatible(self, regime: str) -> bool:
            return regime == "TREND"

        async def evaluate(self, session, symbol, settings, as_of=None):
            return EdgeSignal(
                strategy_id=self.strategy_id,
                symbol=symbol,
                valid=True,
                direction="buy",
                entry_price=2000.0,
                stop_loss=1990.0,
                take_profit=2030.0,
                confidence=0.8,
                max_hold_minutes=60,
                meta={},
            )

    class _QuantBadStrategy(EdgeStrategy):
        strategy_id = "test_quant_bad"
        compatible_regimes = ("RANGE",)

        def __init__(self, settings=None):
            super().__init__(settings or {})
            self.cfg = {}

        def is_enabled(self, symbol: str) -> bool:
            return True

        def is_regime_compatible(self, regime: str) -> bool:
            return False

        async def evaluate(self, session, symbol, settings, as_of=None):
            if as_of and as_of.hour == 0:
                raise RuntimeError("strategy eval boom")
            if as_of and as_of.hour == 1:
                return EdgeSignal(
                    strategy_id=self.strategy_id,
                    symbol=symbol,
                    valid=False,
                    direction="neutral",
                    entry_price=2000.0,
                    stop_loss=None,
                    take_profit=None,
                    confidence=0.1,
                )
            if as_of and as_of.hour == 2:
                return EdgeSignal(
                    strategy_id=self.strategy_id,
                    symbol=symbol,
                    valid=True,
                    direction="buy",
                    entry_price=2000.0,
                    stop_loss=None,
                    take_profit=2010.0,
                    confidence=0.5,
                )
            return EdgeSignal(
                strategy_id=self.strategy_id,
                symbol=symbol,
                valid=True,
                direction="buy",
                entry_price=0.0,
                stop_loss=1.0,
                take_profit=2.0,
                confidence=0.5,
            )

    bars_m15 = [
        {
            "symbol": "XAUUSD",
            "timestamp": t0 + timedelta(minutes=15 * k),
            "open": 2000.0,
            "high": 2035.0,
            "low": 1995.0,
            "close": 2025.0,
            "volume": 100.0,
        }
        for k in range(40)
    ]
    # Add gap > 18h in D1 to populate session.info["price_series_gaps"]
    bars_d1 = [
        {
            "symbol": "XAUUSD",
            "timestamp": t0 - timedelta(days=5),
            "open": 2000.0,
            "high": 2005.0,
            "low": 1995.0,
            "close": 2000.0,
            "volume": 10.0,
        },
        {
            "symbol": "XAUUSD",
            "timestamp": t0,
            "open": 2000.0,
            "high": 2005.0,
            "low": 1995.0,
            "close": 2000.0,
            "volume": 10.0,
        },
    ]
    port = _PitBacktestPort(ohlcv_by_tf={"M15": bars_m15, "H1": bars_m15, "H4": bars_m15, "D1": bars_d1})
    pit_ports(port)

    orig_get_strategy = StrategyRegistry.get_strategy
    custom_strats = {"test_quant_ok": _QuantOkStrategy, "test_quant_bad": _QuantBadStrategy}
    monkeypatch.setattr(
        StrategyRegistry, "get_strategy", classmethod(lambda cls, sid: custom_strats.get(sid) or orig_get_strategy(sid))
    )
    monkeypatch.setattr(
        "monika.application.analysis.calculators.technical_regime_calculator.classify_market_regime",
        lambda *a, **kw: __import__("asyncio").sleep(0, result={"regime": "TREND"}),
    )
    monkeypatch.setattr(
        "monika.application.bootstrap.resolve_shared_position_sizer", lambda **kw: _FakeSizer(valid=True, lots=0.1)
    )
    monkeypatch.setattr("monika.application.bootstrap.resolve_shared_risk_gate", lambda **kw: _FakeGate(approved=True))

    settings_quant = {
        "trading": {
            "decision_mode": "hybrid",
            "strategy_profile": "unknown_custom_profile",
            "quant_universe": ["XAUUSD", "AAPL.NAS"],
            "edge_strategy": {
                "extra_flag": True,
                "strategies": {
                    "connors_rsi2_equity": {"enabled": True},
                    "asia_brk_metals": {"enabled": True},
                    "metals_donchian_trend": {"enabled": True},
                    "london_gold_breakout": {"enabled": True},
                    "test_quant_ok": {"enabled": True},
                    "test_quant_bad": {"enabled": True},
                },
            },
            "risk": {
                "slot_decay_weights": [1.0, 0.75],
                "metals_max_concurrent": 2,
                "us_equity_max_concurrent": 1,
                "max_concurrent_positions": 3,
            },
        }
    }
    eng_q = PointInTimeBacktestEngine(
        t0,
        t1,
        mode="full",
        step_hours=12,
        symbols=["XAUUSD", "AAPL.NAS"],
        strategies=["test_quant_ok", "test_quant_bad", "connors_rsi2_equity"],
        settings=settings_quant,
        position_sizer=_FakeSizer(),
        risk_gate=_FakeGate(approved=True),
    )
    run_res = await eng_q.run()
    assert run_res is not None
    assert len(eng_q.trades) >= 1

    # Cover remaining pit_quant_runner branches thoroughly
    # 1. Known STRATEGY_PROFILES key ("profile_b_optimal") + connors disabled + explicit quant_universe without symbols
    eng_prof = PointInTimeBacktestEngine(
        datetime(2025, 4, 18, 6, 0, tzinfo=timezone.utc),  # Good Friday NYSE holiday!
        datetime(2025, 4, 21, 16, 0, tzinfo=timezone.utc),  # Across weekend -> Monday
        mode="full",
        settings={
            "backtest": {"enforce_risk_gate": False},
            "trading": {
                "strategy_profile": "profile_b_optimal",
                "quant_universe": ["AAPL.NAS"],
                "asset_universe": ["EURUSD"],
                "edge_strategy": {
                    "custom_scalar": 1,
                    "strategies": {
                        "connors_rsi2_equity": {"enabled": True},
                        "asia_brk_metals": {"enabled": True},
                        "metals_donchian_trend": {"enabled": True},
                        "london_gold_breakout": {"enabled": True},
                        "unknown_strategy_xyz": {"enabled": True},
                        "non_dict_cfg": None,
                    },
                },
            },
        },
        position_sizer=_FakeSizer(),
        risk_gate=_FakeGate(),
    )
    eff_prof = eng_prof._effective_quant_settings()
    assert eff_prof["trading"]["strategy_profile"] == "profile_b_optimal"
    univ_explicit = eng_prof._resolve_quant_universe(eff_prof)
    assert "AAPL.NAS" in univ_explicit and "EURUSD" in univ_explicit

    eff_no_connors = {
        "trading": {
            "asset_universe": ["EURUSD"],
            "edge_strategy": {"strategies": {"connors_rsi2_equity": {"enabled": False}}},
        }
    }
    assert eng_prof._resolve_quant_universe(eff_no_connors) == ["EURUSD"]

    # 2. _preload_quant_candle_series non-dict session.info guard + no-metals branch
    await eng_prof._preload_quant_candle_series(object(), [], [])
    await eng_prof._preload_quant_candle_series(_PitSession(), ["AAPL.NAS"], [])

    # 3. _build_quant_checkpoints covering all strategy IDs, holidays/weekends, out-of-range _mark, custom IDs, & empty AI-disabled checkpoints
    cps_all = eng_prof._build_quant_checkpoints(
        {"connors_rsi2_equity", "asia_brk_metals", "metals_donchian_trend", "london_gold_breakout", "custom_other"},
        include_ai_steps=False,
    )
    assert len(cps_all) > 0
    cps_none = eng_prof._build_quant_checkpoints(set(), include_ai_steps=False)
    assert cps_none == []

    # 4. Run full quant mode with mixed conditions (hour 0..6 checkpoints via test_quant_bad, disabled, regime edge, caps, invalid sizing, gate fail, gate boom, eval boom, eval=None)
    class _QuantDisabled(EdgeStrategy):
        strategy_id = "test_q_disabled"

        def __init__(self, settings=None):
            super().__init__(settings or {})

        def is_enabled(self, symbol: str) -> bool:
            return False

        async def evaluate(self, session, symbol, settings, as_of=None):
            return EdgeSignal(strategy_id=self.strategy_id, symbol=symbol, valid=False, direction=None, confidence=0.0)

    class _QuantNonMetal(EdgeStrategy):
        strategy_id = "test_q_eurusd"
        applicable_symbols = ("XAUUSD", "XAGUSD", "EURUSD")

        def __init__(self, settings=None):
            super().__init__(settings or {})

        def is_enabled(self, symbol: str) -> bool:
            return True

        async def evaluate(self, session, symbol, settings, as_of=None):
            sig = EdgeSignal(
                strategy_id=self.strategy_id,
                symbol=symbol,
                valid=True,
                direction="buy",
                entry_price=2000.0,
                stop_loss=1990.0,
                take_profit=2030.0,
                confidence=0.8,
            )
            setattr(sig, "meta", None)
            return sig

    class _QuantZeroEntry(_QuantBadStrategy):
        strategy_id = "test_q_hours"
        compatible_regimes = ("TREND",)

        def is_regime_compatible(self, regime: str) -> bool:
            return True

        async def evaluate(self, session, symbol, settings, as_of=None):
            h = as_of.hour if as_of else 0
            if h == 0:
                raise RuntimeError("boom at h=0")
            if h == 1:
                return EdgeSignal(
                    strategy_id=self.strategy_id,
                    symbol=symbol,
                    valid=False,
                    direction="buy",
                    entry_price=2000.0,
                    stop_loss=1990.0,
                    take_profit=2010.0,
                    confidence=0.5,
                )
            if h == 2:
                return EdgeSignal(
                    strategy_id=self.strategy_id,
                    symbol=symbol,
                    valid=True,
                    direction="buy",
                    entry_price=2000.0,
                    stop_loss=None,
                    take_profit=2010.0,
                    confidence=0.5,
                )
            if h == 3:
                return EdgeSignal(
                    strategy_id=self.strategy_id,
                    symbol=symbol,
                    valid=True,
                    direction="buy",
                    entry_price=0.0,
                    stop_loss=1.0,
                    take_profit=2.0,
                    confidence=0.5,
                )
            return EdgeSignal(
                strategy_id=self.strategy_id,
                symbol=symbol,
                valid=True,
                direction="buy",
                entry_price=2000.0,
                stop_loss=1990.0,
                take_profit=2030.0,
                confidence=0.8,
                meta={"regime": "TREND"},
            )

    class _QuantConnorsCustom(EdgeStrategy):
        strategy_id = "connors_rsi2_equity"

        def __init__(self, settings=None):
            super().__init__(settings or {})

        def is_enabled(self, symbol: str) -> bool:
            return True

        async def evaluate(self, session, symbol, settings, as_of=None):
            return EdgeSignal(
                strategy_id=self.strategy_id,
                symbol=symbol,
                valid=True,
                direction="buy",
                entry_price=200.0,
                stop_loss=190.0,
                take_profit=220.0,
                confidence=0.8,
            )

    custom_strats_2 = {
        **custom_strats,
        "test_q_disabled": _QuantDisabled,
        "test_q_eurusd": _QuantNonMetal,
        "test_q_hours": _QuantZeroEntry,
        "connors_rsi2_equity": _QuantConnorsCustom,
        "nonexistent_strat": None,
    }
    monkeypatch.setattr(
        StrategyRegistry,
        "get_strategy",
        classmethod(lambda cls, sid: custom_strats_2[sid] if sid in custom_strats_2 else orig_get_strategy(sid)),
    )

    t_day_s = datetime(2025, 1, 6, 0, 0, tzinfo=timezone.utc)
    t_day_e = datetime(2025, 1, 6, 20, 0, tzinfo=timezone.utc)
    bars_xag = [dict(b, symbol="XAGUSD") for b in bars_m15]
    bars_aapl = [dict(b, symbol="AAPL.NAS", open=200.0, high=205.0, low=195.0, close=202.0) for b in bars_d1]
    bars_msft = [dict(b, symbol="MSFT.NAS", open=200.0, high=205.0, low=195.0, close=202.0) for b in bars_d1]
    port_q2 = _PitBacktestPort(
        ohlcv_by_tf={
            "M15": bars_m15 + bars_xag,
            "H1": bars_m15 + bars_xag,
            "H4": bars_m15 + bars_xag,
            "D1": bars_d1 + bars_xag + bars_aapl + bars_msft,
        }
    )
    pit_ports(port_q2)

    # First: resolve_shared_risk_gate raises -> falls back to self.gate; classify_market_regime raises -> suppressed; invalid sizing & gate veto/boom
    monkeypatch.setattr(
        "monika.application.bootstrap.resolve_shared_risk_gate",
        lambda **kw: (_ for _ in ()).throw(RuntimeError("gate fail")),
    )
    monkeypatch.setattr(
        "monika.application.analysis.calculators.technical_regime_calculator.classify_market_regime",
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("regime fail")),
    )
    eng_q2 = PointInTimeBacktestEngine(
        t_day_s,
        t_day_e,
        mode="full",
        symbols=["XAUUSD", "XAGUSD", "AAPL.NAS", "MSFT.NAS"],
        strategies=None,
        settings={
            "trading": {
                "decision_mode": "quant_profile",
                "strategy_profile": "unknown_custom",
                "edge_strategy": {
                    "strategies": {
                        "nonexistent_strat": {"enabled": True},
                        "test_q_disabled": {"enabled": True},
                        "test_q_hours": {"enabled": True},
                        "test_q_eurusd": {"enabled": True},
                        "connors_rsi2_equity": {"enabled": True},
                    }
                },
                "risk": {
                    "slot_decay_weights": [1.0, 0.5],
                    "metals_max_concurrent": 1,
                    "us_equity_max_concurrent": 1,
                    "max_concurrent_positions": 2,
                },
            }
        },
        position_sizer=_FakeSizer(),
        risk_gate=_FakeGate(approved=False),
    )
    eng_q2._evaluator = None
    await eng_q2._run_quant_profile_full_mode("quant_profile")

    # Second: enforce_risk_gate=False (eff_gate=None) + invalid sizing + equity/metals/total caps + _evaluator=None + _evaluator boom + EURUSD slot_mult=1.0
    monkeypatch.setattr("monika.application.bootstrap.resolve_shared_risk_gate", lambda **kw: _FakeGate(explode=True))
    eng_q3 = PointInTimeBacktestEngine(
        t_day_s,
        t_day_e,
        mode="full",
        symbols=["XAUUSD", "XAGUSD", "AAPL.NAS", "MSFT.NAS"],
        settings={
            "backtest": {"enforce_risk_gate": False},
            "trading": {
                "decision_mode": "quant_profile",
                "strategy_profile": "unknown_custom",
                "edge_strategy": {
                    "strategies": {
                        "test_q_hours": {"enabled": True},
                        "test_q_eurusd": {"enabled": True},
                        "connors_rsi2_equity": {"enabled": True},
                    }
                },
                "risk": {
                    "slot_decay_weights": [],
                    "metals_max_concurrent": 1,
                    "us_equity_max_concurrent": 1,
                    "max_concurrent_positions": 5,
                },
            },
        },
        position_sizer=_FakeSizer(),
        risk_gate=None,
    )
    # Invalid sizing then valid sizing on later call -> covers eq_cap (332), default slot_mult=1.0 (386), invalid sizing (409), _evaluator is None (492)
    sz_calls = 0

    class _ToggleSizer(_FakeSizer):
        async def calculate_with_session(self, **kwargs):
            nonlocal sz_calls
            sz_calls += 1
            return SimpleNamespace(is_valid=(sz_calls > 1), recommended_lots=0.1)

    monkeypatch.setattr("monika.application.bootstrap.resolve_shared_position_sizer", lambda **kw: _ToggleSizer())
    eng_q3._evaluator = None
    await eng_q3._run_quant_profile_full_mode("quant_profile")

    # Gate exception + evaluator exception + classify_market_regime empty dict on XAUUSD
    monkeypatch.setattr(
        "monika.application.analysis.calculators.technical_regime_calculator.classify_market_regime",
        lambda *a, **kw: __import__("asyncio").sleep(0, result={"regime": ""}),
    )
    monkeypatch.setattr(
        "monika.application.bootstrap.resolve_shared_position_sizer", lambda **kw: _FakeSizer(valid=True, lots=0.1)
    )
    monkeypatch.setattr("monika.application.bootstrap.resolve_shared_risk_gate", lambda **kw: _FakeGate(explode=True))
    eng_q4 = PointInTimeBacktestEngine(
        t_day_s,
        t_day_e,
        mode="full",
        symbols=["XAUUSD"],
        settings={
            "trading": {
                "decision_mode": "quant_profile",
                "strategy_profile": "unknown_custom",
                "edge_strategy": {"strategies": {"test_q_hours": {"enabled": True}}},
            }
        },
        position_sizer=_FakeSizer(),
        risk_gate=_FakeGate(explode=True),
    )
    await eng_q4._run_quant_profile_full_mode("quant_profile")

    monkeypatch.setattr("monika.application.bootstrap.resolve_shared_risk_gate", lambda **kw: _FakeGate(approved=True))
    eng_q4._evaluator = OutcomeEvaluator()
    orig_eval_q = OutcomeEvaluator.evaluate_trade
    monkeypatch.setattr(
        OutcomeEvaluator, "evaluate_trade", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("quant eval err"))
    )
    await eng_q4._run_quant_profile_full_mode("quant_profile")
    monkeypatch.setattr(OutcomeEvaluator, "evaluate_trade", orig_eval_q)

    # Regime non-empty with pre-populated sig.meta["regime"] (366->368) + open_total >= total_cap break (327)
    monkeypatch.setattr(
        "monika.application.analysis.calculators.technical_regime_calculator.classify_market_regime",
        lambda *a, **kw: __import__("asyncio").sleep(0, result={"regime": "TREND"}),
    )
    eng_q5 = PointInTimeBacktestEngine(
        t_day_s,
        t_day_e,
        mode="full",
        symbols=["XAUUSD", "XAGUSD"],
        settings={
            "trading": {
                "decision_mode": "quant_profile",
                "strategy_profile": "unknown_custom",
                "edge_strategy": {"strategies": {"test_q_hours": {"enabled": True}}},
                "risk": {"metals_max_concurrent": 2, "max_concurrent_positions": 1},
            }
        },
        position_sizer=_FakeSizer(),
        risk_gate=_FakeGate(approved=True),
    )
    await eng_q5._run_quant_profile_full_mode("quant_profile")

    # Also test build_aligned_market_matrix + checkpoint branches + _resolve_quant_universe with no explicit symbols
    mat = await eng_q.build_aligned_market_matrix(_PitSession(), ["XAUUSD"], timeframe="D1")
    assert mat.instruments == ("XAUUSD",)
    eng_univ = PointInTimeBacktestEngine(
        t0,
        t1,
        mode="full",
        settings={
            "trading": {
                "strategy_profile": "profile_b_optimal",
                "asset_universe": ["EURUSD"],
                "edge_strategy": {"strategies": {"connors_rsi2_equity": {"enabled": True}}},
            }
        },
        position_sizer=_FakeSizer(),
        risk_gate=_FakeGate(),
    )
    eff = eng_univ._effective_quant_settings()
    resolved = eng_univ._resolve_quant_universe(eff)
    assert "EURUSD" in resolved and len(resolved) > 1
