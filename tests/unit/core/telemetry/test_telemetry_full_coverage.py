from __future__ import annotations

import asyncio
import builtins
from dataclasses import dataclass
from datetime import UTC, date, datetime
import logging
import logging.handlers
from pathlib import Path
import subprocess
import sys
import threading
from typing import Any
import urllib.request

import aiohttp
import pytest

from monika.core.container import clear_container_singleton
from monika.core.telemetry import (
    activity_logger as activity_logger_mod,
    delegation_live_log,
    metrics_exporter,
    operator_feedback,
    report_writer,
    run_card,
    sinks,
    token_budgeter,
    trading_cycle_event_log,
)
from monika.core.telemetry.reporting import (
    docx_report_generator,
    pptx_deck_generator,
    tearsheet_generator,
)
from monika.core.telemetry.reporting.exceptions import MissingDependencyError
from monika.core.telemetry.tracing import context as trace_context
from monika.core.telemetry.tracing import exporters as trace_exporters
from monika.core.telemetry.tracing import otlp_exporter
from monika.core.telemetry.tracing import spans as trace_spans
from monika.core.telemetry.tracing import tracer as trace_tracer


class _DummySink:
    def __init__(self, *, fail_spans: bool = False, fail_bulk: bool = False) -> None:
        self.fail_spans = fail_spans
        self.fail_bulk = fail_bulk
        self.persisted_spans: list[list[Any]] = []
        self.persisted_bulk: list[list[dict[str, Any]]] = []
        self.persisted_activities: list[tuple[str, str, int | None, str, Any]] = []

    async def persist_activity(
        self,
        category: str,
        description: str,
        related_id: int | None = None,
        actor: str = "system",
        session: Any = None,
    ) -> int | None:
        self.persisted_activities.append((category, description, related_id, actor, session))
        return 1

    async def persist_activity_bulk(
        self,
        entries: list[dict[str, Any]],
        session: Any = None,
    ) -> int:
        if self.fail_bulk:
            raise RuntimeError("bulk sink failure")
        self.persisted_bulk.append(entries)
        return len(entries)

    async def persist_spans(self, spans: list[Any]) -> None:
        if self.fail_spans:
            raise RuntimeError("span sink failure")
        self.persisted_spans.append(spans)


@pytest.fixture(autouse=True)
def _isolate_telemetry_state():
    prev_sink = sinks.get_telemetry_sink()
    prev_trace_id = trace_context._current_trace_id.get()
    prev_span_id = trace_context._current_span_id.get()
    prev_cycle_id = trace_context._current_cycle_id.get()
    prev_baggage = trace_context._trace_baggage.get()
    prev_otlp_enabled = otlp_exporter.global_otlp_exporter._enabled

    yield

    sinks.set_telemetry_sink(prev_sink)
    trace_context._current_trace_id.set(prev_trace_id)
    trace_context._current_span_id.set(prev_span_id)
    trace_context._current_cycle_id.set(prev_cycle_id)
    trace_context._trace_baggage.set(prev_baggage)
    otlp_exporter.global_otlp_exporter._enabled = prev_otlp_enabled
    metrics_exporter.MetricsCollector.reset()
    operator_feedback.OperatorFeedbackManager.reset()
    trading_cycle_event_log.TradingCycleEventLog.reset()
    token_budgeter.TokenBudgetManager.reset()
    activity_logger_mod.ActivityLogger.reset()


# ---------------------------------------------------------------------------
# sinks.py
# ---------------------------------------------------------------------------


def test_telemetry_sink_registry_reset() -> None:
    sink = _DummySink()
    sinks.set_telemetry_sink(sink)
    assert sinks.get_telemetry_sink() is sink
    sinks.TelemetrySinkRegistry.reset()
    assert sinks.get_telemetry_sink() is None


# ---------------------------------------------------------------------------
# activity_logger.py
# ---------------------------------------------------------------------------


def test_close_and_clear_handlers_and_stop_listener_errors() -> None:
    class _BrokenCloseHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            return None

        def close(self) -> None:
            raise OSError("close failed")

    test_logger = logging.getLogger("TradingAgent.TestCloseErr")
    test_logger.handlers.clear()
    test_logger.addHandler(_BrokenCloseHandler())
    activity_logger_mod._close_and_clear_handlers(test_logger)
    assert test_logger.handlers == []

    class _FakeListener(logging.handlers.QueueListener):
        def __init__(self) -> None:
            pass

        def stop(self) -> None:
            raise RuntimeError("listener stop failed")

    activity_logger_mod.LoggingRuntime.stop_listener()
    activity_logger_mod.LoggingRuntime.queue_listener = _FakeListener()
    activity_logger_mod.LoggingRuntime.stop_listener()
    assert activity_logger_mod.LoggingRuntime.queue_listener is None


def test_safe_rotating_file_handler_permission_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    handler = activity_logger_mod._SafeRotatingFileHandler(
        str(tmp_path / "safe.log"), maxBytes=64, backupCount=1, encoding="utf-8"
    )
    try:
        called = False

        def _ok_rollover(_self: logging.handlers.RotatingFileHandler) -> None:
            nonlocal called
            called = True

        monkeypatch.setattr(logging.handlers.RotatingFileHandler, "doRollover", _ok_rollover)
        handler.doRollover()
        assert called

        def _failing_rollover(_self: logging.handlers.RotatingFileHandler) -> None:
            raise PermissionError("WinError 32")

        monkeypatch.setattr(logging.handlers.RotatingFileHandler, "doRollover", _failing_rollover)
        handler.doRollover()
    finally:
        handler.close()


def test_setup_logging_default_capture_dir_and_non_capture_queue_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = logging.getLogger()
    ta_logger = logging.getLogger("TradingAgent")
    saved_root_handlers = list(root.handlers)
    saved_root_level = root.level
    saved_ta_handlers = list(ta_logger.handlers)
    saved_ta_level = ta_logger.level
    saved_ta_propagate = ta_logger.propagate
    noisy_names = ("httpx", "httpcore", "asyncpg", "apscheduler", "urllib3", "watchfiles")
    saved_noisy = {name: logging.getLogger(name).level for name in noisy_names}

    monkeypatch.chdir(tmp_path)
    try:
        activity_logger_mod.setup_logging()
        assert (tmp_path / "logs" / "test_runs").is_dir()
        activity_logger_mod.shutdown_logging()

        root.handlers = []
        ta_logger.handlers = []
        non_capture_dir = str(tmp_path / "queue_logs")
        activity_logger_mod.setup_logging(log_dir=non_capture_dir)
        listener = activity_logger_mod.LoggingRuntime.queue_listener
        assert listener is not None
        inner_handlers = list(listener.handlers)
        activity_logger_mod.shutdown_logging()
        for h in inner_handlers:
            h.close()
    finally:
        activity_logger_mod.shutdown_logging()
        root.handlers = saved_root_handlers
        root.setLevel(saved_root_level)
        ta_logger.handlers = saved_ta_handlers
        ta_logger.setLevel(saved_ta_level)
        ta_logger.propagate = saved_ta_propagate
        for name, lvl in saved_noisy.items():
            logging.getLogger(name).setLevel(lvl)


@pytest.mark.asyncio
async def test_activity_logger_null_sink_fallback_and_bulk_errors() -> None:
    activity_logger_mod.ActivityLogger.reset()
    al = activity_logger_mod.get_activity_logger()

    sinks.set_telemetry_sink(None)
    assert await al.log("system", "no sink") is None
    assert await al.bulk([{"category": "system", "description": "x"}]) == 0

    sink = _DummySink(fail_bulk=True)
    sinks.set_telemetry_sink(sink)

    res1 = await al.log_fallback_event("fundamental", "slotA", "modelA", "slotB", "modelB", "timeout")
    res2 = await al.log_fallback_event("fundamental", "slotA", "modelA", "slotB", "modelB", "quota", cycle_id="cyc-42")
    assert res1 == 1 and res2 == 1
    assert "[Cycle: cyc-42]" in sink.persisted_activities[-1][1]
    assert await al.bulk([{"category": "system", "description": "fail"}]) == 0


# ---------------------------------------------------------------------------
# delegation_live_log.py
# ---------------------------------------------------------------------------


def test_live_transcript_writer_full_lifecycle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with delegation_live_log.LiveTranscriptWriter("agent/alpha:1", log_dir=tmp_path) as writer:
        assert writer.subagent_id == "agent_alpha_1"
        writer.emit_event("thought", "step 1", metadata={"k": "v"})
        writer.emit_event("finish", "done")

        with open(writer.log_path, "a", encoding="utf-8") as f:
            f.write("\n")
            f.write("{corrupt-json\n")

        events = writer.get_recent_events(limit=10)
        assert len(events) == 2
        assert events[0]["metadata"] == {"k": "v"}
        assert events[1]["metadata"] == {}

    writer.emit_event("error", "after close")
    writer.close()

    real_open = builtins.open

    def _fail_read_open(file: Any, mode: str = "r", *args: Any, **kwargs: Any):
        if Path(file) == writer.log_path and "r" in mode:
            raise OSError("cannot read")
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", _fail_read_open)
    assert writer.get_recent_events() == []
    monkeypatch.undo()

    writer.log_path.unlink()
    assert writer.get_recent_events() == []

    writer2 = delegation_live_log.LiveTranscriptWriter("agent_err", log_dir=tmp_path)
    writer2._file.close()

    class _FailingStream:
        closed = False

        def flush(self) -> None:
            raise OSError("flush boom")

        def close(self) -> None:
            raise OSError("close boom")

    monkeypatch.setattr(writer2, "_file", _FailingStream())
    writer2.close()


# ---------------------------------------------------------------------------
# metrics_exporter.py
# ---------------------------------------------------------------------------


def test_metrics_collector_unlabeled_counter_labeled_gauge_and_reset() -> None:
    clear_container_singleton(metrics_exporter.MetricsCollector._singleton_key)
    metrics_exporter.MetricsCollector.reset()

    collector = metrics_exporter.MetricsCollector()
    collector.inc_counter("orders_submitted", 3.0)
    collector.set_gauge("broker_latency_ms", 12.5, labels={"broker": "mt5"})
    collector.set_gauge("broker_latency_ms", 18.0, labels={"broker": "sim"})

    output = collector.generate_prometheus_metrics()
    assert "trading_agent_orders_submitted 3.0" in output
    assert 'trading_agent_broker_latency_ms{broker="mt5"} 12.5' in output
    assert 'trading_agent_broker_latency_ms{broker="sim"} 18.0' in output

    metrics_exporter.MetricsCollector.reset()
    reset_output = collector.generate_prometheus_metrics()
    assert "trading_agent_orders_submitted" not in reset_output


# ---------------------------------------------------------------------------
# operator_feedback.py
# ---------------------------------------------------------------------------


def test_operator_feedback_validation_and_singleton(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(trading_cycle_event_log, "get_data_dir", lambda: tmp_path)
    operator_feedback.OperatorFeedbackManager.reset()
    trading_cycle_event_log.TradingCycleEventLog.reset()

    mgr = operator_feedback.get_operator_feedback_manager()
    with pytest.raises(ValueError, match="Category must be a non-empty string"):
        mgr.submit_feedback(cycle_id="c1", rating=4, category="   ", note="empty cat")

    fb = mgr.submit_feedback(
        cycle_id="c1",
        rating=5,
        category="good_setup",
        note="clean entry",
        target_event_seq=2,
    )
    assert fb.category == "good_setup"
    assert len(mgr.get_feedback_for_cycle("c1")) == 1
    operator_feedback.OperatorFeedbackManager.reset()


# ---------------------------------------------------------------------------
# report_writer.py
# ---------------------------------------------------------------------------


def test_report_writer_debate_without_arguments(tmp_path: Path) -> None:
    writer = report_writer.ReportWriter(output_dir=str(tmp_path))
    writer.write_cycle_report("cyc_empty_debate", {"debate_states": {"EURUSD": {}}})
    dirs = list(tmp_path.iterdir())
    assert len(dirs) == 1
    assert (dirs[0] / "EURUSD").is_dir()
    assert not (dirs[0] / "EURUSD" / "02_bull_argument.md").exists()
    assert not (dirs[0] / "EURUSD" / "03_bear_argument.md").exists()


# ---------------------------------------------------------------------------
# reporting/docx_report_generator.py
# ---------------------------------------------------------------------------


def test_docx_report_generator_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert docx_report_generator._safe_fmt("not_num") == "N/A"
    assert docx_report_generator._safe_fmt(float("nan")) == "N/A"

    gen = docx_report_generator.DocxReportGenerator(output_dir=str(tmp_path))
    out_path = gen.generate_report(
        metrics={"initial_equity": 10000.0, "total_trades": 5},
        narrative_synthesis="First paragraph.\n\n   \n\nSecond paragraph.",
        recommendations=["Keep risk capped", "Review drawdowns"],
        filename="custom_report.docx",
    )
    assert Path(out_path).name == "custom_report.docx"
    assert Path(out_path).exists()

    monkeypatch.setitem(sys.modules, "docx", None)
    with pytest.raises(MissingDependencyError, match="python-docx is required"):
        gen.generate_report(metrics={})


# ---------------------------------------------------------------------------
# reporting/pptx_deck_generator.py
# ---------------------------------------------------------------------------


def test_pptx_deck_generator_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert pptx_deck_generator._safe_fmt(float("inf")) == "N/A"
    assert pptx_deck_generator._safe_fmt("bad_type") == "N/A"

    gen = pptx_deck_generator.PptxDeckGenerator(output_dir=str(tmp_path))
    out_path = gen.generate_pitch_deck(
        metrics={"total_return_pct": 12.5, "winning_trades": 4, "losing_trades": 1},
        filename="custom_deck.pptx",
    )
    assert Path(out_path).name == "custom_deck.pptx"
    assert Path(out_path).exists()

    monkeypatch.setitem(sys.modules, "pptx", None)
    with pytest.raises(MissingDependencyError, match="python-pptx is required"):
        gen.generate_pitch_deck(metrics={})


# ---------------------------------------------------------------------------
# reporting/tearsheet_generator.py
# ---------------------------------------------------------------------------


@dataclass
class _ObjTrade:
    pnl_usd: float | None = None
    pnl: float = 0.0
    pnl_pct: float = 0.0
    symbol: str = "XAUUSD"
    closed_at: Any = None


def test_tearsheet_standalone_html_and_export(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ts_profit = tearsheet_generator.TearsheetResult(
        initial_equity=10000.0,
        final_equity=11200.0,
        total_net_pnl=1200.0,
        total_return_pct=12.0,
        annualized_return_pct=24.0,
        annualized_sharpe=1.8,
        annualized_sortino=2.5,
        calmar_ratio=3.0,
        gain_to_pain_ratio=2.2,
        max_drawdown_pct=4.0,
        current_drawdown_pct=0.0,
        max_drawdown_duration_days=2.0,
        total_trades=2,
        winning_trades=1,
        losing_trades=1,
        win_rate_pct=50.0,
        profit_factor=2.0,
        payoff_ratio=2.0,
        expectancy_r=0.5,
        expectancy_usd=600.0,
        daily_mean_pct=0.4,
        daily_std_pct=0.2,
        skewness=0.1,
        kurtosis=0.2,
        best_trade_pct=15.0,
        worst_trade_pct=-3.0,
        best_day_pct=15.0,
        worst_day_pct=-3.0,
        equity_curve=[
            {"timestamp": "2026-01-01", "equity": 10000.0},
            {"timestamp": "2026-01-02", "equity": 11200.0},
        ],
        by_symbol={
            "EURUSD": {"trades": 1, "win_rate_pct": 100.0, "net_pnl": 1500.0},
            "GBPUSD": {"trades": 1, "win_rate_pct": 0.0, "net_pnl": -300.0},
        },
    )
    html_out = ts_profit.to_standalone_html(title="Test <Report>")
    assert "PROFITABLE" in html_out
    assert "Asset Performance Breakdown" in html_out
    assert "<polyline" in html_out

    ts_drawdown = tearsheet_generator.TearsheetResult(
        initial_equity=10000.0,
        final_equity=9500.0,
        total_net_pnl=-500.0,
        total_return_pct=-5.0,
        annualized_return_pct=-10.0,
        annualized_sharpe=-0.5,
        annualized_sortino=-0.6,
        calmar_ratio=-0.5,
        gain_to_pain_ratio=0.5,
        max_drawdown_pct=5.0,
        current_drawdown_pct=5.0,
        max_drawdown_duration_days=1.0,
        total_trades=1,
        winning_trades=0,
        losing_trades=1,
        win_rate_pct=0.0,
        profit_factor=0.0,
        payoff_ratio=0.0,
        expectancy_r=-1.0,
        expectancy_usd=-500.0,
        daily_mean_pct=-0.5,
        daily_std_pct=0.0,
        skewness=0.0,
        kurtosis=0.0,
        best_trade_pct=-5.0,
        worst_trade_pct=-5.0,
        best_day_pct=-5.0,
        worst_day_pct=-5.0,
        equity_curve=[{"timestamp": "2026-01-01", "equity": 10000.0}],
        by_symbol={},
    )
    html_dd = ts_drawdown.to_standalone_html()
    assert "DRAWDOWN" in html_dd
    assert "Asset Performance Breakdown" not in html_dd
    assert "<polyline" not in html_dd

    # Flat curve (max_e == min_e) and export_report with default and explicit path
    ts_drawdown.equity_curve = [
        {"timestamp": "2026-01-01", "equity": 10000.0},
        {"timestamp": "2026-01-02", "equity": 10000.0},
    ]
    assert "<polyline" in ts_drawdown.to_standalone_html()

    monkeypatch.chdir(tmp_path)
    default_exported = ts_drawdown.export_report()
    assert Path(default_exported).exists()
    explicit_path = str(tmp_path / "custom.html")
    assert ts_profit.export_report(explicit_path) == explicit_path
    assert Path(explicit_path).exists()


def test_tearsheet_generator_all_edge_branches() -> None:
    gen = tearsheet_generator.QuantTearsheetGenerator

    # Object trades with pnl_usd, pnl_pct-only, invalid closed_at, None closed_at,
    # secondary smaller drawdown, and weekend calendar gap
    trades_mixed = [
        _ObjTrade(pnl_usd=None, pnl=0.0, pnl_pct=5.0, closed_at=None),
        _ObjTrade(pnl_usd=None, pnl=0.0, pnl_pct=-10.0, closed_at="not-a-date"),
        _ObjTrade(pnl_usd=2000.0, pnl=0.0, pnl_pct=0.0, closed_at="2026-01-02T10:00:00+00:00"),
        _ObjTrade(pnl_usd=-1500.0, pnl=0.0, pnl_pct=0.0, closed_at="2026-01-05T10:00:00+00:00"),
        _ObjTrade(pnl_usd=500.0, pnl=0.0, pnl_pct=0.0, closed_at="2026-01-06T10:00:00+00:00"),
    ]
    res1 = gen.generate_from_trades(trades_mixed, initial_equity=10000.0)
    assert res1.total_trades == 5

    # Only undated trades and equal closed_at timestamps + explicit start_date > end_date
    res_undated = gen.generate_from_trades(
        [
            {"pnl": 0.0, "pnl_pct": 2.0, "closed_at": None},
            {"pnl": 0.0, "pnl_pct": -1.0, "closed_at": None},
        ],
        initial_equity=10000.0,
        start_date=datetime(2026, 1, 10, tzinfo=UTC),
        end_date=datetime(2026, 1, 5, tzinfo=UTC),
    )
    assert res_undated.profit_factor == 2.0

    # Equal timestamps on dated trades -> span == 0 branch
    same_dt = datetime(2026, 1, 5, 12, 0, tzinfo=UTC)
    res_same_dt = gen.generate_from_trades(
        [
            {"pnl": 100.0, "closed_at": same_dt},
            {"pnl": 0.0, "pnl_pct": 0.0, "closed_at": same_dt},
            {"pnl": -50.0, "closed_at": same_dt},
        ],
        initial_equity=10000.0,
    )
    assert res_same_dt.total_trades == 3

    # final_equity <= 0 -> cagr == -100.0
    res_wipeout = gen.generate_from_trades(
        [{"pnl": -12000.0, "closed_at": same_dt}],
        initial_equity=10000.0,
    )
    assert res_wipeout.cagr_pct == -100.0

    # initial_equity <= 0 and final_equity > 0 -> cagr == 0.0
    res_zero_init = gen.generate_from_trades(
        [{"pnl": 100.0, "pnl_pct": 10.0, "closed_at": same_dt}],
        initial_equity=0.0,
    )
    assert res_zero_init.cagr_pct == 0.0

    # NaN return -> tail_losses empty -> cvar_95_pct = var_95_pct
    res_nan = gen.generate_from_trades(
        [{"pnl": 10.0, "pnl_pct": float("nan"), "closed_at": same_dt}],
        initial_equity=10000.0,
    )
    assert res_nan.var_95_pct == 0.0
    assert res_nan.cvar_95_pct == 0.0

    # Weekend-only date range with weekday trade -> empty d_returns
    res_empty_d_returns = gen.generate_from_trades(
        [{"pnl": 100.0, "closed_at": "2026-01-05T10:00:00+00:00"}],
        initial_equity=10000.0,
        start_date=datetime(2026, 1, 3, tzinfo=UTC),
        end_date=datetime(2026, 1, 4, tzinfo=UTC),
    )
    assert res_empty_d_returns.var_95_pct == 0.0
    assert res_empty_d_returns.cvar_95_pct == 0.0


# ---------------------------------------------------------------------------
# run_card.py
# ---------------------------------------------------------------------------


def test_run_card_git_info_generate_verify_save_load(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def _mock_git_ok(cmd: list[str], **_kwargs: Any) -> str:
        if "HEAD" in cmd and "--abbrev-ref" not in cmd:
            return "abc1234\n"
        if "--abbrev-ref" in cmd:
            return "main\n"
        return " M dirty.py\n"

    monkeypatch.setattr(subprocess, "check_output", _mock_git_ok)
    info_ok = run_card._get_git_info(str(tmp_path))
    assert info_ok == {"commit_hash": "abc1234", "branch": "main", "is_dirty": True}

    def _mock_git_fail(*_args: Any, **_kwargs: Any) -> str:
        raise OSError("git unavailable")

    monkeypatch.setattr(subprocess, "check_output", _mock_git_fail)
    info_fail = run_card._get_git_info(str(tmp_path))
    assert info_fail == {"commit_hash": "unknown", "branch": "unknown", "is_dirty": False}

    assert run_card._compute_hash({"a": 1}) == run_card._compute_hash({"a": 1})
    assert run_card._compute_hash("scalar") != ""

    out_json = tmp_path / "sub" / "card.json"
    card = run_card.generate_run_card(
        settings={"trading": {"risk": {"risk_percent_per_trade": "invalid"}}},
        base_dir=str(tmp_path),
        output_path=str(out_json),
    )
    assert out_json.exists()
    assert card["invariant_checklist"]["fail_closed_risk_fortress"] is False

    ok, msg = run_card.verify_run_card(card)
    assert ok and "verified" in msg

    saved_path = run_card.RunCardGenerator.save(card, str(tmp_path / "saved" / "rc.json"))
    loaded = run_card.RunCardGenerator.load(saved_path)
    assert loaded["run_id"] == card["run_id"]

    # Generate without output_path
    card_mem = run_card.RunCardGenerator.generate(base_dir=str(tmp_path))
    assert run_card.verify_run_card(card_mem)[0]

    # Verify error paths
    non_dict: Any = "not-a-dict"
    assert run_card.verify_run_card(non_dict)[0] is False
    assert run_card.verify_run_card({})[0] is False
    assert run_card.verify_run_card({"signature": "deadbeef"})[0] is False
    tampered = dict(card)
    tampered["signature"] = "0" * 64
    assert run_card.verify_run_card(tampered)[0] is False


def test_backtest_run_card_and_fingerprint(tmp_path: Path) -> None:
    @dataclass
    class _Bar:
        timestamp: str
        close: float
        volume: int = 10

    fp = run_card.compute_data_fingerprint(
        [
            _Bar("2026-01-01", 1.1),
            {"timestamp": "2026-01-02", "close": 1.2, "volume": 5},
            "raw-bar",
        ]
    )
    assert len(fp) == 64

    brc = run_card.BacktestRunCard(
        run_id="bt_1",
        strategy_name="SMC_V1",
        git_commit="abc",
        created_at="2026-01-01T00:00:00Z",
        symbols=["EURUSD", "XAUUSD"],
        timeframe="H1",
        start_date="2025-01-01",
        end_date="2026-01-01",
        data_fingerprint=fp,
        cost_assumptions=run_card.CostAssumptions(swap_enabled=False),
        metrics=run_card.QuantitativeMetrics(
            sharpe_ratio=2.0,
            sortino_ratio=2.5,
            calmar_ratio=2.2,
            max_drawdown_pct=5.0,
            total_return_pct=18.0,
            win_rate_pct=60.0,
            profit_factor=1.8,
            total_trades=40,
        ),
    )
    assert brc.verify() is False
    brc.finalize()
    assert brc.verify() is True
    assert brc.to_dict()["run_id"] == "bt_1"
    md = brc.render_markdown()
    assert "[OK] PASS" in md
    j_path, m_path = brc.export(tmp_path / "bt_out")
    assert j_path.exists() and m_path.exists()


# ---------------------------------------------------------------------------
# token_budgeter.py
# ---------------------------------------------------------------------------


def test_token_budgeter_missing_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    token_budgeter.TokenBudgetManager.reset()
    mgr = token_budgeter.get_token_budgeter({"other": 1})
    assert mgr.daily_budget == token_budgeter.DEFAULT_DAILY_BUDGET

    # Update via get_instance with settings lacking daily_token_budget
    mgr2 = token_budgeter.TokenBudgetManager.get_instance({"llm": {}})
    assert mgr2 is mgr

    # Force daily reset on next call
    mgr.record_usage("stage1", 100, 50, model="m1")
    mgr._current_day = date(2000, 1, 1)
    assert mgr.can_spend("stage1", 10) is True
    assert mgr._total_spent == 0

    # Metrics exporter failure swallowed
    monkeypatch.setattr(
        metrics_exporter.metrics,
        "inc_counter",
        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("metrics down")),
    )
    mgr.record_usage("stage1", 10, 10, model="m1")

    # Exceed quota then record 0 tokens (excess <= 0 branch)
    quota = mgr.get_quota("stage1")
    mgr.record_usage("stage1", quota + 100, 0)
    mgr.record_usage("stage1", 0, 0)

    # Reserve and general cannot borrow from reserve when over quota
    assert mgr.can_spend("reserve", estimated_tokens=mgr.get_quota("reserve") + 1) is False
    assert mgr.can_spend("general", estimated_tokens=mgr.get_quota("general") + 1) is False


# ---------------------------------------------------------------------------
# tracing/context.py
# ---------------------------------------------------------------------------


def test_tracing_context_and_baggage() -> None:
    trace_context._trace_baggage.set(None)
    assert trace_context.get_baggage("missing", "fallback") == "fallback"

    trace_context.set_baggage("user", "alice")
    trace_context.set_baggage("role", "admin")
    assert trace_context.get_baggage("user") == "alice"
    assert trace_context.get_baggage("role") == "admin"

    trace_context.set_trace_context(trace_id="t-1", span_id="s-1", cycle_id="c-1")
    assert trace_context.get_current_trace_id() == "t-1"
    assert trace_context.get_current_span_id() == "s-1"
    assert trace_context.get_current_cycle_id() == "c-1"

    trace_context.set_trace_context(trace_id=None, span_id=None, cycle_id=None)
    assert trace_context.get_current_trace_id() == "t-1"


# ---------------------------------------------------------------------------
# tracing/exporters.py
# ---------------------------------------------------------------------------


def _make_record(
    idx: int, trace_id: str = "tr1", cycle_id: str = "cy1", kind: str = "node"
) -> trace_exporters.TraceRecord:
    return trace_exporters.TraceRecord(
        trace_id=trace_id,
        span_id=f"sp{idx}",
        parent_span_id=None,
        name=f"span-{idx}",
        kind=kind,
        start_time="2026-01-01T00:00:00Z",
        end_time="2026-01-01T00:00:01Z",
        duration_ms=10.0,
        attributes={"cycle_id": cycle_id},
    )


def test_in_memory_trace_store_sync_filters_and_eviction() -> None:
    store = trace_exporters.InMemoryTraceStore(capacity=2, evicted_flush_batch=1)
    assert store.get_trace_tree("missing") == []

    # No running loop -> _schedule_eviction_flush catches RuntimeError
    store.record_span(_make_record(1, trace_id="t1", cycle_id="c1", kind="node"))
    store.record_span(_make_record(2, trace_id="t2", cycle_id="c2", kind="tool"))
    store.record_span(_make_record(3, trace_id="t1", cycle_id="c1", kind="llm"))

    assert len(store._evicted_buffer) == 1
    assert len(store.search_spans(limit=1)) == 1
    assert len(store.get_spans(trace_id="t1", cycle_id="c1", kind="llm", limit=1)) == 1
    # Exercise mismatched trace_id/cycle_id/kind skip branches and limit break on >=2 spans
    store2 = trace_exporters.InMemoryTraceStore(capacity=10)
    store2.record_span(_make_record(0, trace_id="t1", cycle_id="c1", kind="node"))
    store2.record_span(_make_record(1, trace_id="t1", cycle_id="c1", kind="node"))
    store2.record_span(_make_record(2, trace_id="t1", cycle_id="c1", kind="tool"))
    store2.record_span(_make_record(3, trace_id="t1", cycle_id="other", kind="node"))
    store2.record_span(_make_record(4, trace_id="other", cycle_id="c1", kind="node"))
    assert len(store2.get_spans(trace_id="t1", cycle_id="c1", kind="node", limit=1)) == 1


@pytest.mark.asyncio
async def test_in_memory_trace_store_async_flush_and_race_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = trace_exporters.InMemoryTraceStore(capacity=1, evicted_flush_batch=2)
    assert await store.flush_evicted_to_db() == 0

    # First eviction below batch threshold
    store.record_span(_make_record(1))
    store.record_span(_make_record(2))
    assert len(store._evicted_buffer) == 1

    # Flush with sink is None
    sinks.set_telemetry_sink(None)
    assert await store.flush_evicted_to_db() == 0

    # Flush via scheduled task on running event loop with working sink
    sink = _DummySink()
    sinks.set_telemetry_sink(sink)
    store.record_span(_make_record(3))
    store.record_span(_make_record(4))
    await asyncio.sleep(0)
    assert len(sink.persisted_spans) == 1

    # Flush with failing sink
    store_fail = trace_exporters.InMemoryTraceStore(capacity=1, evicted_flush_batch=10)
    store_fail.record_span(_make_record(1))
    store_fail.record_span(_make_record(2))
    sinks.set_telemetry_sink(_DummySink(fail_spans=True))
    assert await store_fail.flush_evicted_to_db() == 0

    # Concurrent drain guard: IndexError on popleft -> to_flush empty -> return 0
    class _RacyEvictedBuffer:
        def __init__(self) -> None:
            self.checks = 0

        def __bool__(self) -> bool:
            self.checks += 1
            return self.checks <= 2

        def popleft(self) -> Any:
            raise IndexError("drained by another thread")

    store_race = trace_exporters.InMemoryTraceStore()
    monkeypatch.setattr(store_race, "_evicted_buffer", _RacyEvictedBuffer())
    assert await store_race.flush_evicted_to_db() == 0
    await store_race.aclose(timeout=0.5)


# ---------------------------------------------------------------------------
# tracing/otlp_exporter.py
# ---------------------------------------------------------------------------


def test_otlp_endpoint_helpers_and_lifecycle(monkeypatch: pytest.MonkeyPatch) -> None:
    assert otlp_exporter._is_loopback_endpoint("http://localhost:4318/v1/traces") is True
    assert otlp_exporter._is_loopback_endpoint("https://localhost/v1/traces") is True
    assert otlp_exporter._is_loopback_endpoint("https://example.com/v1/traces") is False

    with pytest.raises(ValueError, match="OTLP endpoint cannot be empty"):
        otlp_exporter._validate_otlp_endpoint("")
    assert otlp_exporter._validate_otlp_endpoint("http://127.0.0.1:4318/v1/traces") == "http://127.0.0.1:4318/v1/traces"

    monkeypatch.setattr(otlp_exporter, "validate_request_url", lambda url, **_kw: url)
    assert (
        otlp_exporter._validate_otlp_endpoint("https://otel.example.com:4318/v1/traces")
        == "https://otel.example.com:4318/v1/traces"
    )

    assert otlp_exporter.OTLPSpanExporter._iso_to_nano("") == 0
    assert otlp_exporter.OTLPSpanExporter._iso_to_nano("bad-iso") == 0
    assert otlp_exporter.OTLPSpanExporter._iso_to_nano("2026-01-01T00:00:00Z") > 0

    # Enabled init -> background thread -> shutdown
    exp = otlp_exporter.OTLPSpanExporter(
        enabled=True, endpoint="http://127.0.0.1:4318/v1/traces", batch_size=2, flush_interval_s=0.5
    )
    try:
        assert exp.is_enabled is True
        exp.configure(enabled=None, endpoint=None, batch_size=None, flush_interval_s=None)
        assert exp.is_enabled is False
        exp.configure(enabled=True, endpoint="http://localhost:4318/v1/traces", batch_size=2, flush_interval_s=0.5)
        assert exp.is_enabled is True
    finally:
        exp.shutdown()
        exp.shutdown()

    # _to_otlp_span attribute variants
    otlp_span = exp._to_otlp_span(
        {
            "trace_id": "t1",
            "span_id": "s1",
            "parent_span_id": None,
            "name": "op",
            "start_time": "2026-01-01T00:00:00Z",
            "end_time": "2026-01-01T00:00:01Z",
            "status": "ERROR",
            "error": "boom",
            "attributes": {"b": True, "i": 7, "f": 1.5, "s": "ok"},
        }
    )
    assert otlp_span["status"]["code"] == 2
    assert len(otlp_span["attributes"]) == 4

    # Sync export_span below batch and at batch (spawns thread) + shutdown with buffered items
    flushed_event = threading.Event()
    exp2 = otlp_exporter.OTLPSpanExporter(enabled=False, batch_size=2)
    exp2.configure(enabled=True, endpoint="http://127.0.0.1:4318/v1/traces", batch_size=2)
    monkeypatch.setattr(exp2, "_flush", lambda: flushed_event.set())
    exp2.export_span({"name": "s1", "attributes": {}})
    assert len(exp2._buffer) == 1
    exp2.export_span({"name": "s2", "attributes": {}})
    assert flushed_event.wait(timeout=2.0)
    exp2.shutdown()

    # Background flush loop tick
    loop_event = threading.Event()
    exp3 = otlp_exporter.OTLPSpanExporter(enabled=False, endpoint="http://127.0.0.1:4318/v1/traces")
    exp3._flush_interval = 0.01
    exp3._enabled = True
    monkeypatch.setattr(exp3, "_flush", lambda: loop_event.set())
    exp3._start_flush_thread()
    try:
        assert loop_event.wait(timeout=2.0)
    finally:
        exp3.shutdown()

    # Background flush loop exiting between wait timeout and inner _enabled check
    exp4 = otlp_exporter.OTLPSpanExporter(enabled=False, endpoint="http://127.0.0.1:4318/v1/traces")
    exp4._enabled = True

    class _ToggleStopEvent:
        def clear(self) -> None:
            return None

        def set(self) -> None:
            return None

        def wait(self, _timeout: float) -> bool:
            exp4._enabled = False
            return False

    monkeypatch.setattr(exp4, "_stop_event", _ToggleStopEvent())
    exp4._start_flush_thread()
    assert exp4._flush_thread is not None
    exp4._flush_thread.join(timeout=2.0)
    assert not exp4._flush_thread.is_alive()


def test_otlp_sync_flush_responses(monkeypatch: pytest.MonkeyPatch) -> None:
    exp = otlp_exporter.OTLPSpanExporter(enabled=False, endpoint="http://127.0.0.1:4318/v1/traces")
    # Empty buffer
    exp._flush()

    class _Resp:
        def __init__(self, status: int) -> None:
            self.status = status

        def __enter__(self) -> _Resp:
            return self

        def __exit__(self, *_args: Any) -> None:
            return None

    # 200 OK
    exp._buffer.append({"name": "ok"})
    monkeypatch.setattr(urllib.request, "urlopen", lambda *_a, **_kw: _Resp(200))
    exp._flush()
    assert len(exp._buffer) == 0

    # 500 error status
    exp._buffer.append({"name": "warn"})
    monkeypatch.setattr(urllib.request, "urlopen", lambda *_a, **_kw: _Resp(500))
    exp._flush()

    # Exception in urlopen
    exp._buffer.append({"name": "exc"})
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda *_a, **_kw: (_ for _ in ()).throw(OSError("network down")),
    )
    exp._flush()


@pytest.mark.asyncio
async def test_otlp_async_export_and_flush(monkeypatch: pytest.MonkeyPatch) -> None:
    exp = otlp_exporter.OTLPSpanExporter(enabled=False, endpoint="http://127.0.0.1:4318/v1/traces", batch_size=1)
    assert await exp.flush_async() is True

    class _FakeResp:
        def __init__(self, status: int) -> None:
            self.status = status

        async def __aenter__(self) -> _FakeResp:
            return self

        async def __aexit__(self, *_args: Any) -> None:
            return None

    class _FakeSession:
        def __init__(self, status: int = 200, fail: bool = False) -> None:
            self._status = status
            self._fail = fail

        async def __aenter__(self) -> _FakeSession:
            return self

        async def __aexit__(self, *_args: Any) -> None:
            return None

        def post(self, *_args: Any, **_kwargs: Any) -> _FakeResp:
            if self._fail:
                raise aiohttp.ClientError("async fail")
            return _FakeResp(self._status)

    # Loopback 200 via export_span inside running loop
    exp._enabled = True
    monkeypatch.setattr(aiohttp, "ClientSession", lambda **_kw: _FakeSession(status=200))
    exp.export_span({"name": "async-ok", "attributes": {}})
    if exp._inflight_tasks:
        await asyncio.gather(*list(exp._inflight_tasks))
    assert len(exp._buffer) == 0

    # Non-loopback 500 (SSRFPinningResolver connector path)
    exp._endpoint = "https://otel.example.com:4318/v1/traces"
    monkeypatch.setattr(otlp_exporter, "validate_request_url", lambda url, **_kw: url)
    monkeypatch.setattr(aiohttp, "TCPConnector", lambda **_kw: object())
    monkeypatch.setattr(aiohttp, "ClientSession", lambda **_kw: _FakeSession(status=500))
    exp._buffer.append({"name": "async-500"})
    assert await exp.flush_async() is False

    # Exception in flush_async
    monkeypatch.setattr(aiohttp, "ClientSession", lambda **_kw: _FakeSession(fail=True))
    exp._buffer.append({"name": "async-err"})
    assert await exp.flush_async() is False
    exp._enabled = False


# ---------------------------------------------------------------------------
# tracing/spans.py & tracing/tracer.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tracing_spans_and_tracer_missing_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    # node_span without cycle_id, tool_span without symbol, trade_span with & without optionals
    with trace_spans.node_span("no_cycle") as n_span:
        assert n_span.name == "node:no_cycle"
    with trace_spans.tool_span("no_sym") as t_span:
        assert t_span.name == "tool:no_sym"
    with trace_spans.trade_span(
        "EURUSD",
        "BUY",
        ticket=101,
        lot_size=0.2,
        slippage_points=1.5,
        mae_points=2.0,
        mfe_points=4.0,
    ) as tr_span:
        assert tr_span.attributes["ticket"] == 101
    with trace_spans.trade_span("EURUSD", "SELL") as tr_span2:
        assert tr_span2.attributes["slippage_points"] == 0.0

    # Span methods, double end(), OTLP export hook, exception recording, unentered __exit__, async ctx
    exported: list[dict[str, Any]] = []
    monkeypatch.setattr(otlp_exporter.global_otlp_exporter, "_enabled", True)
    monkeypatch.setattr(otlp_exporter.global_otlp_exporter, "export_span", exported.append)

    tracer = trace_tracer.AgentTracer()
    span = tracer.start_span("manual")
    span.set_attributes({"k1": 1, "k2": 2})
    span.set_status("OK")
    span.set_status("ERROR", error="manual_err")
    span.end()
    span.end()  # idempotent
    assert len(exported) == 1

    # __exit__ without __enter__
    unentered = tracer.start_span("unentered")
    unentered.__exit__(None, None, None)

    # Exception inside sync context
    with pytest.raises(ValueError, match="boom"):
        with tracer.start_span("sync-err"):
            raise ValueError("boom")

    # Async context manager
    async with tracer.start_span("async-op") as aspan:
        assert aspan.name == "async-op"

    # AgentTracer when opentelemetry missing
    monkeypatch.setitem(sys.modules, "opentelemetry", None)
    no_otel = trace_tracer.AgentTracer()
    assert no_otel._otel_tracer is None


# ---------------------------------------------------------------------------
# trading_cycle_event_log.py
# ---------------------------------------------------------------------------


def test_trading_cycle_event_log_missing_branches(tmp_path: Path) -> None:
    # compute_event_hash fallback when json.dumps raises ValueError (circular ref)
    circ: list[Any] = []
    circ.append(circ)
    h = trading_cycle_event_log.compute_event_hash("prev", 1, "c1", "type", "ts", {"circ": circ}, [])
    assert len(h) == 64

    # Persistence failure when target log file path is a directory
    log1 = trading_cycle_event_log.TradingCycleEventLog(storage_dir=tmp_path)
    (tmp_path / "blocked.jsonl").mkdir()
    ev_blocked = log1.record_event("blocked", "cycle/start", {"x": 1})
    assert ev_blocked.seq == 1

    # Missing file on disk
    assert log1.get_events_for_cycle("never_seen") == []

    # Diamond lineage DAG + missing target_seq
    e1 = log1.record_event("dag", "cycle/start", {"n": 1})
    e2 = log1.record_event("dag", "stage/fundamental", {"n": 2}, source_event_seqs=[e1.seq])
    e3 = log1.record_event("dag", "order/dispatch", {"n": 3}, source_event_seqs=[e1.seq, e2.seq])
    assert log1.trace_decision_lineage("dag", 999) == []
    lineage = log1.trace_decision_lineage("dag", e3.seq)
    assert [e.seq for e in lineage] == [1, 2, 3]

    # Reload from disk (including blank line) and corrupt JSON file handling
    dag_file = tmp_path / "dag.jsonl"
    with open(dag_file, "a", encoding="utf-8") as f:
        f.write("\n")
    log2 = trading_cycle_event_log.TradingCycleEventLog(storage_dir=tmp_path)
    reloaded = log2.get_events_for_cycle("dag")
    assert len(reloaded) == 3

    (tmp_path / "corrupt.jsonl").write_text("{not-json\n", encoding="utf-8")
    assert log2.get_events_for_cycle("corrupt") == []

    # verify_chain_integrity error branches
    assert trading_cycle_event_log.verify_chain_integrity([]) == (True, None)

    ev_no_prev = trading_cycle_event_log.CycleEvent(1, "c1", "t", "ts", {}, [], prev_hash=None, chain_hash="x")
    assert trading_cycle_event_log.verify_chain_integrity([ev_no_prev])[0] is False

    ev_no_chain = trading_cycle_event_log.CycleEvent(1, "c1", "t", "ts", {}, [], prev_hash="p", chain_hash=None)
    assert trading_cycle_event_log.verify_chain_integrity([ev_no_chain])[0] is False

    ev_bad_genesis = trading_cycle_event_log.CycleEvent(1, "c1", "t", "ts", {}, [], prev_hash="wrong", chain_hash="x")
    assert trading_cycle_event_log.verify_chain_integrity([ev_bad_genesis])[0] is False

    valid_first = reloaded[0]
    ev_seq_gap = trading_cycle_event_log.CycleEvent(
        3, "dag", "t", "ts", {}, [], prev_hash=valid_first.chain_hash, chain_hash="x"
    )
    assert trading_cycle_event_log.verify_chain_integrity([valid_first, ev_seq_gap])[0] is False

    ev_broken_prev = trading_cycle_event_log.CycleEvent(
        2, "dag", "t", "ts", {}, [], prev_hash="mismatch", chain_hash="x"
    )
    assert trading_cycle_event_log.verify_chain_integrity([valid_first, ev_broken_prev])[0] is False


def test_setup_logging_hermetic_pytest_redirect_and_non_test_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """setup_logging redirects absolute repo logs dir under MONIKA_ISOLATE_LOGS=1 and writes direct otherwise."""
    root = logging.getLogger()
    ta_logger = logging.getLogger("TradingAgent")
    saved_root_handlers = list(root.handlers)
    saved_root_level = root.level
    saved_ta_handlers = list(ta_logger.handlers)
    saved_ta_level = ta_logger.level
    saved_ta_propagate = ta_logger.propagate
    noisy_names = ("httpx", "httpcore", "asyncpg", "apscheduler", "urllib3", "watchfiles")
    saved_noisy = {name: logging.getLogger(name).level for name in noisy_names}

    fake_prod_logs = tmp_path / "prod_logs"
    fake_prod_logs.mkdir()
    monkeypatch.setattr("monika.core.paths.get_logs_dir", lambda: fake_prod_logs)

    try:
        # 1) Even without LogCaptureHandler on root, MONIKA_ISOLATE_LOGS=1 redirects absolute get_logs_dir() -> test_runs
        root.handlers = []
        ta_logger.handlers = []
        monkeypatch.setenv("MONIKA_ISOLATE_LOGS", "1")
        activity_logger_mod.setup_logging(log_dir=str(fake_prod_logs))
        assert (fake_prod_logs / "test_runs").is_dir()
        assert not (fake_prod_logs / "agent.log").exists()
        listener1 = activity_logger_mod.LoggingRuntime.queue_listener
        inner1 = list(listener1.handlers) if listener1 is not None else []
        activity_logger_mod.shutdown_logging()
        for h in inner1:
            h.close()

        # 2) Outside isolated log mode (no LogCaptureHandler, no MONIKA_ISOLATE_LOGS), writes directly to log_dir
        root.handlers = []
        ta_logger.handlers = []
        monkeypatch.delenv("MONIKA_ISOLATE_LOGS", raising=False)
        direct_logs = tmp_path / "direct_prod"
        activity_logger_mod.setup_logging(log_dir=str(direct_logs))
        listener2 = activity_logger_mod.LoggingRuntime.queue_listener
        inner2 = list(listener2.handlers) if listener2 is not None else []
        activity_logger_mod.shutdown_logging()
        for h in inner2:
            h.close()
        assert (direct_logs / "agent.log").exists()
        assert not (direct_logs / "test_runs").exists()
    finally:
        activity_logger_mod.shutdown_logging()
        root.handlers = saved_root_handlers
        root.setLevel(saved_root_level)
        ta_logger.handlers = saved_ta_handlers
        ta_logger.setLevel(saved_ta_level)
        ta_logger.propagate = saved_ta_propagate
        for name, lvl in saved_noisy.items():
            logging.getLogger(name).setLevel(lvl)
