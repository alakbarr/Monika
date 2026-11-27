"""Full-coverage unit tests for application/benchmark core modules."""

from __future__ import annotations

import asyncio
import builtins
import json
import sys
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from monika.application.analysis.tools.tool_executor import ToolExecutor
from monika.application.benchmark import (
    alpha_arena,
    config as bench_config,
    db_access,
    deterministic,
    fixture_loader,
    invoker,
    judge,
    paired_evaluator,
    prompt_evolution,
    report as bench_report,
    runner as bench_runner,
    decision_model_scorer,
    token_drift_tracker,
    trade_trajectory_logger,
)
from monika.application.benchmark.task_specs import TASKS, BenchmarkCase


class _MemBenchPort:
    def __init__(self) -> None:
        self.runs: list[dict[str, Any]] = []
        self.rows: list[dict[str, Any]] = []
        self.updated: list[tuple[str, dict[str, Any]]] = []
        self.evo_ts: Any = None
        self.raise_evo: bool = False
        self.fail_save: bool = False

    async def create_benchmark_run(self, data: dict[str, Any]) -> str:
        self.runs.append(data)
        return str(len(self.runs))

    async def save_benchmark_result(self, row: dict[str, Any]) -> None:
        if self.fail_save:
            raise RuntimeError("save fail")
        self.rows.append(row)

    async def get_benchmark_results(self, run_id: str) -> list[dict[str, Any]]:
        return list(self.rows)

    async def update_benchmark_run(self, run_id: str, updates: dict[str, Any]) -> None:
        self.updated.append((run_id, updates))

    async def get_latest_evolution_timestamp(self, component: str) -> Any:
        if self.raise_evo:
            raise RuntimeError("evo ts err")
        return self.evo_ts


class _MemAnalysisPort:
    def __init__(self) -> None:
        self.cfg: dict[str, str] = {}
        self.analyses: list[dict[str, Any]] = []
        self.brief: dict[str, Any] | None = None
        self.digest: dict[str, Any] | None = None
        self.news: list[dict[str, Any]] = []
        self.user_msg: str | None = None

    async def upsert_system_config(self, key: str, value: str) -> None:
        self.cfg[key] = value

    async def get_system_config(self, key: str) -> str | None:
        return self.cfg.get(key)

    async def get_recent_analyses(self, symbol: str | None = None, limit: int = 25) -> list[dict[str, Any]]:
        return list(self.analyses)

    async def get_latest_fundamental_brief(self) -> dict[str, Any] | None:
        return self.brief

    async def get_latest_news_digest(self) -> dict[str, Any] | None:
        return self.digest

    async def get_recent_news_items(self, limit: int = 8) -> list[dict[str, Any]]:
        return list(self.news)

    async def get_latest_telegram_user_message(self) -> str | None:
        return self.user_msg


class _MemStorePort:
    def __init__(self) -> None:
        self.reflections: list[dict[str, Any]] = []
        self.lessons: list[dict[str, Any]] = []
        self.fail_save: bool = False

    async def get_recent_reflections(self, status: str = "resolved", limit: int = 1) -> list[dict[str, Any]]:
        return list(self.reflections)

    async def save_candidate_lesson(self, payload: dict[str, Any]) -> int:
        if self.fail_save:
            raise RuntimeError("lesson save err")
        self.lessons.append(payload)
        return len(self.lessons)


def test_config_deterministic_decision_model_and_drift_tracker() -> None:
    assert bench_config.DEFAULT_SEED == 42
    assert deterministic.verify_invariant_compliance("")[0] is False
    ok_inv, reasons_inv = deterministic.verify_invariant_compliance(
        "Follow rules for decision, stop_loss, take_profit, risk with full institutional discipline."
    )
    assert ok_inv is True and reasons_inv == []
    bad_inv, bad_reasons = deterministic.verify_invariant_compliance("A" * 60)
    assert bad_inv is False and len(bad_reasons) == 4

    # decision_model_scorer
    assert decision_model_scorer._score_accuracy({}, {"a": 1}, None) == 0.0
    assert decision_model_scorer._score_accuracy({"a": 1}, {"a_tolerance": 0.1}, None) == 0.0
    assert decision_model_scorer._score_accuracy({"a": None}, {"a": 1}, None) == 0.0
    assert decision_model_scorer._score_accuracy({"tag": "yes"}, {"tag": "YES"}, None) == 10.0
    assert decision_model_scorer._score_accuracy({"impact": "HIGH"}, {"impact": "medium"}, None) == 7.5
    assert decision_model_scorer._score_accuracy({"impact": "BREAKING"}, {"impact": "LOW"}, None) == 0.0
    assert decision_model_scorer._score_accuracy({"val": 10.05}, {"val": 10.0, "val_tolerance": 0.1}, None) == 10.0
    assert decision_model_scorer._score_accuracy({"val": 12.0}, {"val": 10.0, "val_tolerance": 0.1}, None) == 0.0

    assert decision_model_scorer._score_latency(0.05) == 10.0
    assert decision_model_scorer._score_latency(2.0) == 0.0
    assert 0.0 < decision_model_scorer._score_latency(0.55) < 10.0

    assert decision_model_scorer._score_calibration({}, {"a": 1}) == 0.0
    assert decision_model_scorer._score_calibration({"a": 1}, {"a": 1}) == 10.0
    cal = decision_model_scorer._score_calibration(
        {"a": "YES", "a_confidence": "bad", "b": 2, "b_confidence": 0.9},
        {"a": "yes", "a_confidence_min": 0.5, "b": 3, "b_confidence_min": 0.5},
    )
    assert 0.0 <= cal <= 10.0

    assert decision_model_scorer._score_schema({}, None) == 0.0
    assert (
        decision_model_scorer._score_schema(
            {"note": "Here is the analysis ```json```"},
            [{"name": "q1"}, "q2"],
        )
        < 10.0
    )
    s1 = decision_model_scorer.score_decision_model(
        {"impact": "HIGH", "val": 1},
        {"impact": "MEDIUM", "val": 1},
        latency_s=0.2,
        questions=[{"name": "impact"}, {"name": "val"}],
    )
    assert s1["ordinal_tier_distance"] == 1 and s1["is_adjacent_match"] is True
    s1_non_ord = decision_model_scorer.score_decision_model({"impact": 1}, {"impact": 2}, latency_s=0.01)
    assert s1_non_ord["ordinal_tier_distance"] == 0

    # token_drift_tracker
    snap_actual = token_drift_tracker.PromptSnapshot.from_prompts(
        "s1", "sys prompt", "user prompt", actual_input_tokens=100, cached_tokens=20
    )
    snap_est = token_drift_tracker.PromptSnapshot.from_prompts("s1", "sys prompt", "user prompt")
    assert snap_actual.cached_tokens == 20 and snap_est.system_prompt_tokens_est >= 1

    tracker = token_drift_tracker.TokenDriftTracker(max_drift_pct=10.0)
    tracker.set_baseline(snap_est)
    tracker.set_baseline(snap_est)  # duplicate stage hits False on stage not in _history
    first_auto = tracker.record_run(token_drift_tracker.PromptSnapshot.from_prompts("s2", "sys", "usr"))
    assert first_auto.is_drift_detected is False
    bloat = tracker.record_run(token_drift_tracker.PromptSnapshot.from_prompts("s1", "changed " * 50, "usr " * 50))
    assert bloat.is_drift_detected is True and bloat.is_cache_invalidated is True
    ok_rep = tracker.record_run(snap_est)
    assert ok_rep.is_drift_detected is False and "s1" in tracker.get_summary()


@pytest.mark.asyncio
async def test_alpha_arena_deterministic_and_report_full_coverage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. alpha_arena draws, pnl-tiebreak, persistence, loading
    arena = alpha_arena.AlphaArenaTournament()
    res_pnl_win = arena.record_match(
        "a", "b", {"pnl_pct": 2.0, "sharpe_ratio": 0.0}, {"pnl_pct": 0.5, "sharpe_ratio": 0.0}
    )
    assert res_pnl_win.winner == "a"
    res_loss = arena.record_match(
        "a", "b", {"pnl_pct": 0.1, "sharpe_ratio": 0.0}, {"pnl_pct": 2.0, "sharpe_ratio": 0.0}
    )
    assert res_loss.winner == "b"
    res_draw = arena.record_match(
        "a", "b", {"pnl_pct": 1.0, "sharpe_ratio": 0.0}, {"pnl_pct": 1.05, "sharpe_ratio": 0.0}
    )
    assert res_draw.winner is None

    analysis_port = _MemAnalysisPort()
    monkeypatch.setattr(
        "monika.domain.ports.analysis_repository.get_analysis_data_port",
        lambda s: analysis_port,
    )
    monkeypatch.setattr("monika.core.paths.get_data_dir", lambda: tmp_path)
    await alpha_arena.persist_tournament_leaderboard(arena, object())
    loaded = await alpha_arena.load_arena_leaderboard(object())
    assert len(loaded) == 2

    # test file write error branch + corrupt JSON + empty config + None port
    blocker = tmp_path / "file_not_dir"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setattr("monika.core.paths.get_data_dir", lambda: blocker)
    await alpha_arena.persist_tournament_leaderboard(arena, object())

    analysis_port.cfg["alpha_arena_leaderboard"] = "{bad-json"
    assert await alpha_arena.load_arena_leaderboard(object()) == []
    analysis_port.cfg.clear()
    assert await alpha_arena.load_arena_leaderboard(object()) == []
    monkeypatch.setattr("monika.domain.ports.analysis_repository.get_analysis_data_port", lambda s: None)
    await alpha_arena.persist_tournament_leaderboard(arena, object())
    assert await alpha_arena.load_arena_leaderboard(object()) == []

    # 2. deterministic.py async score_trade_payload
    res_wait_good = await deterministic.score_trade_payload(
        None, {}, "EURUSD", {"decision": "wait", "rationale": "Elevated spread during illiquid Asian session." * 2}
    )
    assert res_wait_good["checks"]["cites_specific_reason"] is True
    res_wait_lazy = await deterministic.score_trade_payload(
        None, {}, "EURUSD", {"decision": "avoid", "rationale": "nothing to do"}
    )
    assert res_wait_lazy["checks"]["not_lazy_generic"] is False

    monkeypatch.setattr(
        deterministic,
        "compute_daily_range_context",
        lambda s, sym, settings: asyncio.sleep(
            0, result={"target_tp_min_distance": 0.002, "target_tp_max_distance": 0.01, "target_sl_max_distance": 0.005}
        ),
    )
    res_buy_ok = await deterministic.score_trade_payload(
        None,
        {},
        "EURUSD",
        {
            "decision": "buy",
            "entry_condition": {"price": 1.08},
            "stop_loss": 1.077,
            "take_profit": 1.086,
            "invalidation": "1.076",
            "confluence_score": 12,
            "priced_in_score": 4,
        },
    )
    assert res_buy_ok["checks"]["tp_within_adr_band"] is True

    monkeypatch.setattr(
        deterministic,
        "compute_daily_range_context",
        lambda s, sym, settings: asyncio.sleep(0, result={"error": "no adr"}),
    )
    res_buy_err = await deterministic.score_trade_payload(
        None, {}, "EURUSD", {"decision": "sell", "entry_price": 1.08, "stop_loss": 1.09, "take_profit": 1.06}
    )
    assert "tp_within_adr_band" not in res_buy_err["checks"]
    res_buy_no_sl = await deterministic.score_trade_payload(None, {}, "EURUSD", {"decision": "buy"})
    assert res_buy_no_sl["checks"]["has_sl_tp"] is False
    res_unknown = await deterministic.score_trade_payload(None, {}, "EURUSD", {"decision": "hold"})
    assert res_unknown["checks"]["has_decision"] is False

    # 3. report.py build_report & deterministic stage scorers
    bench_port = _MemBenchPort()

    @asynccontextmanager
    async def _fake_scope():
        yield object()

    monkeypatch.setattr(bench_report, "get_db_session_scope", _fake_scope)
    monkeypatch.setattr(bench_report, "get_benchmark_repository_port", lambda s: None)
    assert await bench_report.build_report(1) == "Tidak ada hasil."

    monkeypatch.setattr(bench_report, "get_benchmark_repository_port", lambda s: bench_port)
    bench_port.rows = [
        {
            "task_id": "t1",
            "model_name": "m_free",
            "overall_score": 8.5,
            "deterministic_score": 0.9,
            "error": None,
            "schema_valid": True,
            "input_tokens": 100,
            "output_tokens": 50,
            "cost_usd": 0.0,
            "latency_s": 1.2,
        },
        {
            "task_id": "t1",
            "model_name": "m_none_score",
            "overall_score": None,
            "deterministic_score": None,
            "error": None,
            "schema_valid": True,
            "input_tokens": None,
            "output_tokens": None,
            "cost_usd": 0.01,
            "latency_s": None,
        },
        {
            "task_id": "t1",
            "model_name": "m_err",
            "overall_score": None,
            "deterministic_score": None,
            "error": "timeout",
            "schema_valid": False,
            "input_tokens": 10,
            "output_tokens": 0,
            "cost_usd": 0.002,
            "latency_s": 5.0,
        },
    ]
    rep_md = await bench_report.build_report(7)
    assert "inf (gratis)" in rep_md and "Leaderboard" in rep_md

    assert bench_report.score_stage1_fundamental(None, {})["total_score"] == 0.0
    s1_full = bench_report.score_stage1_fundamental(
        {
            "macro_narrative": "DXY 101 NFP payrolls 10Y yield VIX fear FedWatch hold WTI oil geopolit",
            "currency_bias": {"USD": "bullish", "EUR": "neutral"},
            "invalidation_conditions": {"USD": "Close below DXY 99.50 invalidates USD thesis cleanly."},
            "priced_in_assessment": {
                "dominant_driver": "Fed plateau higher for longer regime",
                "priced_in_score": 7,
                "sell_the_news_risk": "medium",
            },
            "strongest_counter_thesis": "Reversal if Core PCE breaks below 2.0% and US yields drop sharply by 35bps.",
        },
        {"latency_s": 120.0, "input_tokens": 30000, "output_tokens": 20000},
    )
    assert s1_full["total_score"] > 50.0
    s1_short_counter = bench_report.score_stage1_fundamental(
        {
            "macro_narrative": "",
            "currency_bias": {"USD": "bullish"},
            "invalidation_conditions": {"USD": "short"},
            "priced_in_assessment": {},
            "strongest_counter_thesis": "Short counter 25 chars.",
        },
        {"latency_s": 700.0, "input_tokens": 0, "output_tokens": 0},
    )
    assert s1_short_counter["priced_in_score"] == 4.0
    s1_no_kw_counter = bench_report.score_stage1_fundamental(
        {"macro_narrative": "", "currency_bias": {}, "priced_in_assessment": {}, "strongest_counter_thesis": "Q" * 55},
        {"latency_s": 700.0},
    )
    assert s1_no_kw_counter["priced_in_score"] == 7.0
    s1_tiny_counter = bench_report.score_stage1_fundamental(
        {"macro_narrative": "", "currency_bias": {}, "priced_in_assessment": {}, "strongest_counter_thesis": "tiny"},
        {"latency_s": 10.0},
    )
    assert s1_tiny_counter["priced_in_score"] == 0.0

    assert bench_report.score_stage2_per_asset(None, {})["total_score"] == 0.0
    s2_buy = bench_report.score_stage2_per_asset(
        {
            "decision": "buy",
            "entry_condition": {"price": 1.08},
            "stop_loss": 1.075,
            "take_profit": 1.09,
            "rationale": "H4 FVG and BOS confirmation.",
            "confluence_score": 14,
            "invalidation_price": 1.074,
            "reevaluation_trigger": "Close below 1.075",
        },
        {"latency_s": 300.0},
        sizing_info={"suggested_lots": 0.2},
    )
    assert s2_buy["total_score"] > 60.0
    s2_buy_no_sizing = bench_report.score_stage2_per_asset(
        {
            "decision": "sell",
            "entry_condition": {"price": 1.08},
            "stop_loss": 1.09,
            "take_profit": 1.06,
            "rationale": "x",
        },
        {"latency_s": 700.0},
        sizing_info=None,
    )
    assert s2_buy_no_sizing["execution_sizing_score"] == 8.0
    assert (
        bench_report.score_stage2_per_asset({"decision": "buy", "entry_condition": "bad"}, {}, None)["risk_math_score"]
        == 0.0
    )
    assert (
        bench_report.score_stage2_per_asset(
            {"decision": "buy", "entry_condition": {"price": 1.08}, "stop_loss": 1.09, "take_profit": 1.10}, {}, None
        )["risk_math_score"]
        == 0.0
    )
    assert (
        bench_report.score_stage2_per_asset(
            {"decision": "buy", "entry_condition": {"price": 1.08}, "stop_loss": 1.06, "take_profit": 1.085}, {}, None
        )["risk_math_score"]
        == 15.0
    )
    assert (
        bench_report.score_stage2_per_asset({"decision": "wait", "rationale": "short"}, {}, None)["risk_math_score"]
        == 0.0
    )
    assert bench_report.score_stage2_per_asset({"decision": "hold"}, {}, None)["risk_math_score"] == 0.0
    lb_data = bench_report.generate_leaderboard_data(
        [{"name": "m1", "captured_payload": None, "latency_s": 1.0, "cost_usd": 0.01}],
        [
            {
                "name": "m1",
                "captured_payload": {"decision": "wait", "rationale": "W" * 70},
                "latency_s": 1.0,
                "cost_usd": 0.01,
            }
        ],
    )
    lb_md = bench_report.generate_leaderboard_markdown(lb_data)
    assert "Leaderboard" in lb_md


def test_paired_evaluator_and_trade_trajectory_full_coverage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. paired_evaluator
    assert paired_evaluator._t_distribution_p_value(float("nan"), 5) == 1.0
    assert paired_evaluator._t_distribution_p_value(1.0, 0) == 1.0
    assert paired_evaluator._t_distribution_p_value(1e200, 5) == 1.0
    assert paired_evaluator._t_distribution_p_value(0.0, 5) == 0.0
    assert paired_evaluator._t_distribution_p_value(1e153, 10**307) == 0.0
    assert 0.0 <= paired_evaluator._t_distribution_p_value(0.5, 10) <= 1.0
    assert 0.0 <= paired_evaluator._t_distribution_p_value(10.0, 2) <= 1.0
    assert 0.0 <= paired_evaluator._t_distribution_p_value(0.001, 10**8) <= 1.0

    m0 = paired_evaluator.PairedStrategyEvaluator._compute_metrics("empty", [])
    assert m0.to_dict()["total_trades"] == 0
    m1 = paired_evaluator.PairedStrategyEvaluator._compute_metrics("zero", [{"pnl": 0.0}], None)
    assert m1.total_trades == 1 and m1.winning_trades == 0

    ev = paired_evaluator.PairedStrategyEvaluator()
    rep_sync = ev.evaluate_pairwise(
        lambda s: {"pnl": 10.0},
        lambda s: {"pnl": 10.0},
        [{"id": 1}, {"id": 2}, {"id": 3}],
    )
    assert rep_sync.to_dict()["p_value"] == 1.0
    rep_short = ev.evaluate_pairwise(lambda s: {"trade": {"pnl": 5.0}}, lambda s: {"trade": {"pnl": 6.0}}, [{"id": 1}])
    assert rep_short.p_value == 1.0

    # 2. trade_trajectory_logger POSIX branch, default log_path, rotation, and edge errors
    fake_logs = tmp_path / "logs"
    monkeypatch.setattr("monika.core.paths.get_logs_dir", lambda: fake_logs)
    default_logger = trade_trajectory_logger.TradeTrajectoryLogger()
    assert default_logger.log_path.parent == fake_logs

    # POSIX fcntl mock + exception paths inside file_lock
    calls: list[int] = []
    fake_fcntl = SimpleNamespace(LOCK_EX=2, LOCK_UN=8, flock=lambda fd, op: calls.append(op))
    monkeypatch.setitem(sys.modules, "fcntl", fake_fcntl)
    monkeypatch.setattr(sys, "platform", "linux")

    log_file = tmp_path / "traj.jsonl"
    tl = trade_trajectory_logger.TradeTrajectoryLogger(log_path=str(log_file), max_bytes=1, backup_count=3)
    tl.log_trajectory("INIT", "WAIT")
    log_file.unlink()  # remove so next log hits missing-file check at L106
    assert tl.update_trajectory_outcome(ticket=1) is False
    assert tl.load_recent_trajectories() == []

    # backup_count=1 with pre-existing .1 covers target.exists() unlink (L118)
    tl_single = trade_trajectory_logger.TradeTrajectoryLogger(log_path=str(log_file), max_bytes=1, backup_count=1)
    log_file.write_text('{"symbol": "EURUSD"}\n', encoding="utf-8")
    (tmp_path / "traj.jsonl.1").write_text("old1", encoding="utf-8")
    tl_single.log_trajectory("EURUSD", "BUY", ticket=10)

    # backup_count=3 with pre-existing .1, .2, .3 covers rotation loop with dst.exists() (L113-115)
    log_file.write_text('{"symbol": "EURUSD"}\n', encoding="utf-8")
    (tmp_path / "traj.jsonl.1").write_text("b1", encoding="utf-8")
    (tmp_path / "traj.jsonl.2").write_text("b2", encoding="utf-8")
    (tmp_path / "traj.jsonl.3").write_text("b3", encoding="utf-8")

    class _HugeObj:
        def __str__(self) -> str:
            return "Z" * 5000

    rec = tl.log_trajectory("EURUSD", "BUY", fundamental_brief={"obj": _HugeObj(), "small": object()}, ticket=11)
    assert "... [truncated]" in rec["fundamental_brief"]["obj"]
    assert len(calls) >= 2

    # Failing fcntl.flock hits debug/suppressed handlers cleanly
    def _bad_flock(fd: int, op: int) -> None:
        raise OSError("flock unsupported")

    fake_fcntl.flock = _bad_flock
    log_file.write_text(
        '\n{bad json}\n{"symbol": "OTHER", "ticket": 1}\n'
        + json.dumps({"symbol": "EURUSD", "ticket": 22, "reflection_tags": ["t1"]})
        + "\n",
        encoding="utf-8",
    )
    assert tl.update_trajectory_outcome(ticket=999) is False
    assert (
        tl.update_trajectory_outcome(symbol="EURUSD", mae_points=5.0, mfe_points=10.0, reflection_tags=["t1", "t2"])
        is True
    )
    assert tl.update_trajectory_outcome(ticket=22) is True
    assert tl.load_recent_trajectories() == []  # corrupt json line triggers L241-242 cleanly
    log_file.write_text(
        '\n{"symbol": "EURUSD", "ticket": 22}\n' + json.dumps({"symbol": "GBPUSD", "ticket": 23}) + "\n",
        encoding="utf-8",
    )
    assert len(tl.load_recent_trajectories()) == 2

    # Force OSError when rotating (non-empty dir at .1) and when opening directory log_path (max_bytes=10**9)
    rot_err_file = tmp_path / "rot_err.jsonl"
    rot_err_file.write_text('{"x": 1}\n', encoding="utf-8")
    rot_target_dir = tmp_path / "rot_err.jsonl.1"
    rot_target_dir.mkdir()
    (rot_target_dir / "keep.txt").write_text("lock", encoding="utf-8")
    tl_rot_err = trade_trajectory_logger.TradeTrajectoryLogger(log_path=str(rot_err_file), max_bytes=1, backup_count=1)
    tl_rot_err.log_trajectory("EURUSD", "WAIT")

    dir_path = tmp_path / "dir_as_log"
    dir_path.mkdir()
    bad_tl = trade_trajectory_logger.TradeTrajectoryLogger(log_path=str(dir_path), max_bytes=10**9)
    bad_tl.log_trajectory("EURUSD", "WAIT")
    assert bad_tl.update_trajectory_outcome(ticket=1) is False
    assert bad_tl.load_recent_trajectories() == []

    # Windows msvcrt error handler coverage
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(
        sys.modules,
        "msvcrt",
        SimpleNamespace(LK_LOCK=1, LK_UNLCK=2, locking=lambda *a: (_ for _ in ()).throw(OSError("lock err"))),
    )
    with open(log_file, "r", encoding="utf-8") as fh:
        with trade_trajectory_logger.file_lock(fh):
            pass


@pytest.mark.asyncio
async def test_paired_evaluator_async_and_fixture_loader_and_db_access_full_coverage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. paired_evaluator async
    ev = paired_evaluator.PairedStrategyEvaluator()

    async def _cand(s: dict[str, Any]) -> dict[str, Any]:
        return {"pnl": s["c"], "tokens": 10, "cost_usd": 0.01}

    rep_async = await ev.evaluate_pairwise_async(
        lambda s: {"pnl": s["b"]},
        _cand,
        [{"b": 1.0, "c": 5.0}, {"b": 1.0, "c": 8.0}, {"b": 2.0, "c": 12.0}, {"b": 1.0, "c": 9.0}],
    )
    assert rep_async.is_candidate_superior is True and rep_async.p_value < 0.05

    rep_async_no_sig = await ev.evaluate_pairwise_async(
        lambda s: {"trade": {"pnl": 5.0}} if s["b"] else {},
        lambda s: {"trade": {"pnl": 5.0}} if s["b"] else {},
        [{"b": 1}, {"b": 1}, {"b": 1}],
    )
    assert rep_async_no_sig.is_statistically_significant is False
    ev.evaluate_pairwise(lambda s: {}, lambda s: {}, [{"id": 1}])
    await ev.evaluate_pairwise_async(lambda s: {}, lambda s: {}, [{"b": 0}])

    # 2. fixture_loader: both golden disk paths and missing-fixture fallback paths
    assert fixture_loader.load_fixture_json("nonexistent_xyz.json", default={"fb": 1}) == {"fb": 1}
    assert isinstance(fixture_loader.get_golden_macro_stage1(), dict)
    assert isinstance(fixture_loader.get_synthetic_market_snapshot(), dict)
    assert isinstance(fixture_loader.get_stage1_fixture_bundle_dict(), dict)
    assert isinstance(fixture_loader.get_synthetic_stage1_bundle(), str)
    assert isinstance(fixture_loader.get_synthetic_fundamental_brief(), dict)
    assert isinstance(fixture_loader.get_golden_asset_bundle("EURUSD"), dict)
    assert isinstance(fixture_loader.get_golden_asset_bundle("NONEXISTENT_PAIR"), dict)
    assert isinstance(fixture_loader.get_golden_prescreen_matrix(), dict)
    assert len(fixture_loader.get_synthetic_stage2_bundle("EURUSD")[0]) > 10
    assert isinstance(fixture_loader.get_golden_technical_indicators(), dict)
    assert isinstance(fixture_loader.get_golden_sentiment_matrix(), dict)
    assert isinstance(fixture_loader.get_golden_pattern_case(), dict)
    assert isinstance(fixture_loader.get_golden_debate_case(), dict)
    assert isinstance(fixture_loader.get_golden_adjudication_case(), dict)
    assert isinstance(fixture_loader.get_golden_decision_debate_clash(), dict)
    assert len(fixture_loader.get_synthetic_debate_claims()) == 2
    assert isinstance(fixture_loader.get_golden_risk_state("defensive"), dict)
    assert isinstance(fixture_loader.get_golden_risk_state("baseline"), dict)
    assert isinstance(fixture_loader.get_golden_adversarial_case(), dict)
    assert isinstance(fixture_loader.get_golden_trade_reflection(), dict)
    assert isinstance(fixture_loader.get_production_decision_reflections(), list)
    assert isinstance(fixture_loader.get_golden_concurrent_orders(), dict)
    assert isinstance(fixture_loader.get_synthetic_risk_context("EURUSD"), dict)
    assert isinstance(fixture_loader.get_golden_news_batch(), list)
    assert isinstance(fixture_loader.get_golden_breaking_news(), dict)
    assert isinstance(fixture_loader.get_production_news_1000(), list)
    assert isinstance(fixture_loader.get_golden_news_digest(), dict)
    assert isinstance(fixture_loader.get_synthetic_news_digest(), str)
    assert isinstance(fixture_loader.get_synthetic_news_items(), list)
    assert isinstance(fixture_loader.get_golden_decision_reflexes(), dict)
    assert isinstance(fixture_loader.get_golden_decision_confluence(), dict)
    assert isinstance(fixture_loader.get_golden_decision_timing(), dict)
    assert isinstance(fixture_loader.get_golden_telegram_dialogues(), dict)
    assert isinstance(fixture_loader.get_golden_voice_transcripts(), list)
    assert isinstance(fixture_loader.get_golden_reasoning_prompts(), list)
    assert len(fixture_loader.get_synthetic_compaction_payload()) > 100
    assert len(fixture_loader.get_synthetic_session_reports_payload()) > 100
    assert len(fixture_loader.get_synthetic_fomc_transcript_payload()) > 100
    assert len(fixture_loader.get_synthetic_macro_anomaly_payload()) > 100
    assert len(fixture_loader.get_synthetic_sentiment_feed_payload()) > 100

    # Exercise fallback code paths inside fixture_loader via isolated FIXTURES_DIR + txt overrides
    empty_fix = tmp_path / "empty_fix"
    empty_fix.mkdir()
    (empty_fix / "bad.json").write_text("{corrupt", encoding="utf-8")
    (empty_fix / "digest_only.json").write_text(json.dumps({"digest_text": "alt digest"}), encoding="utf-8")
    sub_macro = empty_fix / "macro"
    sub_macro.mkdir()
    (sub_macro / "in_subdir").with_suffix(".json").write_text(json.dumps({"sub": 1}), encoding="utf-8")
    monkeypatch.setattr(fixture_loader, "FIXTURES_DIR", empty_fix)
    assert fixture_loader.load_fixture_json("bad") == {}
    assert fixture_loader.load_fixture_json("in_subdir") == {"sub": 1}

    # Test snapshot/bundle/brief with missing vs present keys in isolated dir
    assert isinstance(fixture_loader.get_synthetic_market_snapshot(), dict)
    assert "GLOBAL MACROECONOMIC" in fixture_loader.get_synthetic_stage1_bundle()
    assert fixture_loader.get_synthetic_fundamental_brief()["macro_regime"] == "risk_off"

    (sub_macro / "golden_macro_stage1_20261001.json").write_text(
        json.dumps(
            {
                "volatility": {"vix": 15.0},
                "fx_prices": {"EURUSD": 1.1},
                "high_impact_news": [{"title": "N", "impact": "HIGH"}],
                "upcoming_calendar": [{"currency": "USD", "event": "CPI"}],
                "fundamental_brief": {"structured_json": {"macro_regime": "custom_ok"}},
            }
        ),
        encoding="utf-8",
    )
    assert fixture_loader.get_synthetic_market_snapshot()["volatility"]["vix"] == 15.0
    assert "N" in fixture_loader.get_synthetic_stage1_bundle()
    assert fixture_loader.get_synthetic_fundamental_brief()["macro_regime"] == "custom_ok"

    per_dir = empty_fix / "per_asset"
    per_dir.mkdir()
    (per_dir / "eurusd_golden_bundle.json").write_text(
        json.dumps({"formatted_text_bundle": "GOLD_FMT"}), encoding="utf-8"
    )
    assert fixture_loader.get_synthetic_stage2_bundle("EURUSD")[0] == "GOLD_FMT"
    (per_dir / "full_production_stage2_bundles.json").write_text(
        json.dumps({"EURUSD": {"technical": {"rsi": 50}, "formatted_text_bundle": "PROD_FMT"}}),
        encoding="utf-8",
    )
    assert fixture_loader.get_synthetic_stage2_bundle("EURUSD")[0] == "PROD_FMT"
    (per_dir / "eurusd_golden_bundle.json").unlink()
    (per_dir / "full_production_stage2_bundles.json").unlink()
    assert len(fixture_loader.get_synthetic_stage2_bundle("XAUUSD")[0]) > 50

    assert fixture_loader.get_production_decision_reflections() == []
    (empty_fix / "risk").mkdir()
    (empty_fix / "risk" / "curated_decision_reflections.json").write_text(
        json.dumps([{"note": "no pnl"}]), encoding="utf-8"
    )
    assert fixture_loader.get_golden_trade_reflection() == {"note": "no pnl"}
    (empty_fix / "risk" / "curated_decision_reflections.json").write_text(
        json.dumps([{"outcome_pnl_usd": 50.0}]), encoding="utf-8"
    )
    assert fixture_loader.get_golden_trade_reflection()["outcome_pnl_usd"] == 50.0
    (empty_fix / "risk" / "curated_decision_reflections.json").unlink()
    (empty_fix / "risk" / "trade_reflection_postmortem.json").write_text(json.dumps({"fb": True}), encoding="utf-8")
    assert fixture_loader.get_golden_trade_reflection() == {"fb": True}
    assert fixture_loader.get_production_decision_reflections() == [{"fb": True}]

    (empty_fix / "news").mkdir()
    (empty_fix / "news" / "production_curated_news_digest.json").write_text(
        json.dumps({"formatted_digest": "fmt digest"}), encoding="utf-8"
    )
    assert fixture_loader.get_synthetic_news_digest() == "fmt digest"
    (empty_fix / "news" / "production_curated_news_digest.json").write_text(
        json.dumps({"digest_text": "plain digest"}), encoding="utf-8"
    )
    assert fixture_loader.get_synthetic_news_digest() == "plain digest"
    (empty_fix / "news" / "production_curated_news_digest.json").unlink()
    assert fixture_loader.get_synthetic_news_digest() == ""

    (empty_fix / "news" / "raw_news_batch_25.json").write_text(
        json.dumps([{"title": "N1", "summary": "S1"}]), encoding="utf-8"
    )
    assert len(fixture_loader.get_synthetic_news_items()) == 1
    orig_exists = Path.exists
    with monkeypatch.context() as mp_txt:
        mp_txt.setattr(Path, "exists", lambda self: False if str(self).endswith(".txt") else orig_exists(self))
        assert "COMPREHENSIVE ECONOMIC CALENDAR" in fixture_loader.get_synthetic_compaction_payload()
        assert "End-of-Day NY Rollover" in fixture_loader.get_synthetic_session_reports_payload()
        assert "CHAIR POWELL" in fixture_loader.get_synthetic_fomc_transcript_payload()

        (sub_macro / "raw_unfiltered_transcript_12p.txt").write_text("x", encoding="utf-8")
        (sub_macro / "fomc_press_conference_transcript.txt").write_text("x", encoding="utf-8")
        mp_txt.setattr(Path, "exists", lambda self: True if str(self).endswith(".txt") else orig_exists(self))
        real_open = builtins.open

        def _boom_open(file: Any, *args: Any, **kwargs: Any) -> Any:
            if str(file).endswith(".txt"):
                raise OSError("cant open txt")
            return real_open(file, *args, **kwargs)

        mp_txt.setattr(builtins, "open", _boom_open)
        assert "COMPREHENSIVE ECONOMIC CALENDAR" in fixture_loader.get_synthetic_compaction_payload()
        assert "CHAIR POWELL" in fixture_loader.get_synthetic_fomc_transcript_payload()

    (empty_fix / "news" / "raw_news_batch_25.json").unlink()
    (empty_fix / "production_news_snapshot.json").write_text(
        json.dumps({"news_items": [{"title": "ProdNews"}]}), encoding="utf-8"
    )
    assert len(fixture_loader.get_synthetic_news_items()) == 1
    (empty_fix / "production_news_snapshot.json").unlink()
    assert fixture_loader.get_synthetic_news_items() == []

    # Restore real FIXTURES_DIR before db_access dispatcher uses it
    monkeypatch.undo()
    monkeypatch.setattr(
        "monika.domain.ports.analysis_repository.get_analysis_data_port",
        lambda s: _MemAnalysisPort(),
    )

    # 3. db_access: BenchmarkToolExecutor, guarded_tool_executor, ALL handlers, DB helpers
    async def _noop_super_exec(self: Any, tool_name: str, tool_input: dict[str, Any]) -> dict[str, Any]:
        return {"status": "super_ok", "tool": tool_name}

    monkeypatch.setattr(ToolExecutor, "execute", _noop_super_exec)
    bex = db_access.BenchmarkToolExecutor(None, {})
    assert (await bex.execute("get_macro_rates", {}))["status"] == "super_ok"
    assert (await bex.execute("get_vix", {}))["status"] == "success"
    delattr(bex, "called_tools")
    assert (await bex.execute("get_vix", {}))["status"] == "success"
    assert (await bex.execute("submit_fundamental_brief", {}))["status"] == "validation_failed"
    assert (
        await bex.execute(
            "submit_fundamental_brief",
            {
                "macro_bias": "bearish",
                "macro_narrative": "Valid macro narrative for benchmark testing with concrete yield detail.",
                "macro_regime": "risk_off",
                "currency_bias": {"USD": "bullish", "EUR": "bearish"},
                "currency_confidence": {"USD": 0.8, "EUR": 0.75},
                "risk_sentiment": "risk-off",
                "confidence": 0.8,
                "priced_in_assessment": {
                    "dominant_driver": "Fed rate expectations",
                    "priced_in_score": 5,
                    "sell_the_news_risk": "low",
                },
                "strongest_counter_thesis": (
                    "If Friday NFP beats consensus above 250k, USD bullish repricing reverses bearish thesis rapidly."
                ),
            },
        )
    )["status"] == "saved"
    assert (await bex.execute("submit_asset_analysis", {}))["status"] == "validation_failed"
    assert (
        await bex.execute(
            "submit_asset_analysis",
            {
                "symbol": "EURUSD",
                "decision": "wait",
                "confidence": 0.7,
                "rationale": "Consolidation range without clear displacement.",
                "confluence_score": 5,
                "priced_in_score": 3,
                "invalidation": "Break above 1.10",
            },
        )
    )["status"] == "saved"
    assert (await bex.execute("propose_action", {"action_type": "buy", "params": {}}))["status"] == "proposed"
    assert (await bex.execute("unknown_super_tool", {}))["status"] == "super_ok"

    # Cover remaining dispatcher branches
    db_access.BenchmarkFixtureDispatcher._bundle = {
        "economic_calendar": [
            {"currency": "USD", "impact": "high", "event": "NFP Payrolls"},
            {"currency": "EUR", "impact": "medium", "event": "CPI Flash"},
        ],
        "interest_rates": [{"central_bank": "FED", "rate": 4.0}],
    }
    assert (
        db_access.BenchmarkFixtureDispatcher.dispatch(
            "get_economic_calendar", {"currency_filter": "USD", "impact_filter": "high_and_medium", "event_name": "NFP"}
        )["count"]
        == 1
    )
    assert (
        db_access.BenchmarkFixtureDispatcher.dispatch("get_economic_calendar", {"impact_filter": "high"})["count"] == 1
    )
    assert (
        db_access.BenchmarkFixtureDispatcher.dispatch("get_economic_calendar", {"impact_filter": "all"})["count"] == 2
    )
    assert (
        db_access.BenchmarkFixtureDispatcher.dispatch("get_economic_calendar", {"impact_filter": "other"})["count"] == 2
    )
    assert db_access.BenchmarkFixtureDispatcher.dispatch("get_interest_rates", {"central_bank": "FED"})["count"] == 1
    assert db_access.BenchmarkFixtureDispatcher.dispatch("get_interest_rates", {})["count"] == 1
    for tool_name, payload in [
        ("get_treasury_yields", {}),
        ("get_bond_yield_spreads", {}),
        ("get_fedwatch_probabilities", {}),
        ("get_central_bank_expectations", {}),
        ("get_news_digest", {}),
        ("get_news_items", {"limit": 2}),
        ("get_vix", {}),
        ("get_dxy", {}),
        ("get_fear_greed", {}),
        ("get_eia_oil_inventory", {}),
        ("get_market_session", {}),
        ("get_surprise_summary", {}),
        ("get_cot_signals", {}),
        ("get_economic_surprise", {}),
        ("get_price_momentum", {}),
        ("get_funding_rate", {}),
        ("web_search", {"query": "NFP"}),
        ("save_market_intelligence", {}),
        ("list_active_intelligence", {}),
        ("archive_market_intelligence", {"intel_id": 5}),
        ("inspect_economic_report", {}),
        ("diff_central_bank_documents", {}),
        ("get_macro_cross_report_synthesis", {}),
        ("get_g10_macro_divergence", {}),
        ("get_fed_net_liquidity_and_stress", {}),
        ("get_treasury_auction_results", {}),
        ("get_market_quote", {"symbol": "XAUUSD"}),
        ("calculate_position_size", {"symbol": "USDJPY", "entry_price": 150.0, "stop_loss": 149.5}),
        ("get_optimal_intraday_levels", {"symbol": "USDJPY", "direction": "sell", "entry_price": 150.0}),
        ("get_spread_snapshot", {"symbol": "USDJPY"}),
        ("get_technical_analysis", {"symbol": "EURUSD"}),
        ("get_institutional_data", {"symbol": "EURUSD"}),
        ("update_scratchpad", {"symbol": "EURUSD", "notes": "note1"}),
        ("read_scratchpad", {"symbol": "EURUSD"}),
        ("scan_pattern_similarity", {"symbol": "EURUSD"}),
        ("nonexistent_dispatch", {}),
    ]:
        assert isinstance(db_access.BenchmarkFixtureDispatcher.dispatch(tool_name, payload), dict)
    db_access.BenchmarkFixtureDispatcher._bundle = None
    assert isinstance(db_access.BenchmarkFixtureDispatcher.get_bundle(), dict)

    # guarded_tool_executor context manager + out-of-context call
    saved_guarded = None
    with db_access.guarded_tool_executor() as box:
        tex = ToolExecutor(None, {})
        saved_guarded = ToolExecutor.execute
        assert (await tex.execute("get_vix", {}))["status"] == "success"
        assert (await tex.execute("submit_fundamental_brief", {}))["status"] == "validation_failed"
        assert (
            await tex.execute(
                "submit_fundamental_brief",
                {
                    "macro_bias": "bearish",
                    "macro_narrative": "Valid macro narrative for benchmark testing with concrete yield detail.",
                    "macro_regime": "risk_off",
                    "currency_bias": {"USD": "bullish", "EUR": "bearish"},
                    "currency_confidence": {"USD": 0.8, "EUR": 0.75},
                    "risk_sentiment": "risk-off",
                    "confidence": 0.8,
                    "priced_in_assessment": {
                        "dominant_driver": "Fed rate expectations",
                        "priced_in_score": 5,
                        "sell_the_news_risk": "low",
                    },
                    "strongest_counter_thesis": (
                        "If Friday NFP beats consensus above 250k, USD bullish repricing reverses bearish thesis rapidly."
                    ),
                },
            )
        )["status"] == "saved"
        assert (await tex.execute("submit_asset_analysis", {}))["status"] == "validation_failed"
        assert (
            await tex.execute(
                "submit_asset_analysis",
                {
                    "symbol": "EURUSD",
                    "decision": "wait",
                    "confidence": 0.7,
                    "rationale": "Consolidation range without clear displacement.",
                    "confluence_score": 5,
                    "priced_in_score": 3,
                    "invalidation": "Break above 1.10",
                },
            )
        )["status"] == "saved"
        await tex.execute("propose_action", {"action_type": "wait", "params": {}})
        assert box["result"]["tool"] == "propose_action"
        delattr(tex, "called_tools")
        assert (await tex.execute("unknown_tool", {}))["status"] == "super_ok"
    assert saved_guarded is not None
    assert (await saved_guarded(ToolExecutor(None, {}), "unknown_tool", {}))["status"] == "super_ok"

    # DB loaders
    a_port = _MemAnalysisPort()
    m_port = _MemStorePort()
    monkeypatch.setattr("monika.application.benchmark.db_access.get_analysis_data_port", lambda s: a_port)
    monkeypatch.setattr("monika.application.benchmark.db_access.get_memory_store_port", lambda s: m_port)

    with pytest.raises(RuntimeError):
        await db_access.pick_asset_analysis(object(), "EURUSD")
    a_port.analyses = [
        {
            "id": 1,
            "symbol": "EURUSD",
            "decision": "wait",
            "entry_zone": '{"price": 1.08}',
            "confluence_factors_json": '["BOS"]',
            "rationale": "r",
            "confluence_score": 10,
            "stop_loss": 1.07,
            "take_profit": 1.1,
            "invalidation": "inv",
            "price_at_analysis": 1.08,
        }
    ]
    row_wait = await db_access.pick_asset_analysis(object(), "EURUSD", need_tradeable=True)
    assert row_wait.id == 1
    ctx = db_access.entry_context(row_wait)
    assert ctx["entry_price"] == 1.08

    with pytest.raises(RuntimeError):
        await db_access.latest_brief(object())
    a_port.brief = {"id": 2}
    assert (await db_access.latest_brief(object())).id == 2
    assert await db_access.latest_digest(object()) is None
    a_port.digest = {"id": 3}
    assert (await db_access.latest_digest(object())).id == 3
    with pytest.raises(RuntimeError):
        await db_access.recent_news(object())
    a_port.news = [{"title": "T"}]
    assert len(await db_access.recent_news(object())) == 1
    assert await db_access.resolved_reflection(object()) is None
    m_port.reflections = [{"id": 4}]
    assert (await db_access.resolved_reflection(object())).id == 4
    a_port.user_msg = "hi"
    assert await db_access.latest_user_message(object()) == "hi"

    assert db_access._safe_json_loads("", {}) == {}
    assert db_access._safe_json_loads({"x": 1}, {}) == {"x": 1}
    assert db_access._safe_json_loads("{bad", []) == []

    monkeypatch.setattr("monika.application.benchmark.db_access.get_analysis_data_port", lambda s: None)
    monkeypatch.setattr("monika.application.benchmark.db_access.get_memory_store_port", lambda s: None)
    assert await db_access.latest_user_message(object()) is None
    assert await db_access.resolved_reflection(object()) is None


@pytest.mark.asyncio
async def test_invoker_judge_prompt_evolution_and_runner_full_coverage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    @asynccontextmanager
    async def _fake_scope():
        yield SimpleNamespace()

    monkeypatch.setattr(invoker, "get_db_session_scope", _fake_scope)

    class _FakeLLMClient:
        def __init__(self, mode: str = "ok") -> None:
            self.mode = mode

        async def generate(self, prompt: str, system: str = "") -> str | None:
            await self._save_token_usage("m", "t", 10, 5, cached_tokens=2, thinking_tokens=1)
            if self.mode == "none":
                return None
            if self.mode == "err":
                raise RuntimeError("gen err")
            if self.mode == "raw_str":
                return "not-json"
            return '{"ok": true}'

        async def classify_json(self, prompt: str, system_prompt: str = "", schema: Any = None, **kwargs: Any) -> Any:
            await self._save_token_usage("m", "t", 20, 10)
            if self.mode == "none":
                return None
            if self.mode == "err":
                raise RuntimeError("cls err")
            if self.mode == "bad_judge":
                raise RuntimeError("judge err")
            return {
                "notes": "n",
                "hallucination_risk": "none",
                "grounding_score": 9,
                "accuracy_score": 8,
                "actionability_score": 8,
                "consistency_score": 9,
            }

        async def run_agent(self, **kwargs: Any) -> dict[str, Any]:
            if self.mode == "err":
                raise RuntimeError("agent err")
            if self.mode == "fail":
                return {"success": False, "error": "blocked"}
            return {"success": True, "input_tokens": 30, "output_tokens": 15, "tool_calls_made": 1, "turns": 2}

    class _TypeSafeJEVClient:
        async def classify_json(self, **kwargs: Any) -> dict[str, Any]:
            return {"impact": "HIGH"}

    class _GenContentClient:
        def __init__(self, out: Any) -> None:
            self.out = out

        async def generate_content(self, **kwargs: Any) -> Any:
            return self.out

    class _BareGenerateClient:
        def __init__(self, out: str) -> None:
            self.out = out

        async def generate(self, prompt: str, system: str = "") -> str:
            return self.out

    class _ChatLoopClient:
        def __init__(self, reply: str, fail: bool = False) -> None:
            self.model = "test-model"
            self.provider = "test"
            self.reply = reply
            self.fail = fail

        async def run_tool_agent(
            self, messages: list, tools: list, system_prompt: str, **kwargs: Any
        ) -> dict[str, Any]:
            if self.fail:
                return {"content": "", "tool_calls": [], "stop_reason": "error"}
            return {"content": self.reply, "tool_calls": [], "usage": {"input_tokens": 12, "output_tokens": 6}}

    # 1. invoker tests
    client_box: list[Any] = [_FakeLLMClient("ok")]
    monkeypatch.setattr(invoker, "create_client", lambda m, s, rc: client_box[0])
    assert (await invoker.invoke_text("m", {}, "sys", "p")).raw_output == '{"ok": true}'
    client_box[0] = _FakeLLMClient("none")
    assert (await invoker.invoke_text("m", {}, "sys", "p")).error is not None
    assert (await invoker.invoke_json("m", {}, "sys", "p", {})).error is not None
    client_box[0] = _FakeLLMClient("err")
    assert (await invoker.invoke_text("m", {}, "sys", "p")).error == "gen err"
    assert (await invoker.invoke_json("m", {}, "sys", "p", {})).error == "cls err"
    assert (await invoker.invoke_agent("m", {}, None, "sys", "u", [], "s")).error == "agent err"
    client_box[0] = _FakeLLMClient("ok")
    assert (await invoker.invoke_json("m", {}, "sys", "p", {})).error is None
    assert (await invoker.invoke_agent("m", {}, None, "sys", "u", [], "s")).error is None
    client_box[0] = _FakeLLMClient("fail")
    assert (await invoker.invoke_agent("m", {}, None, "sys", "u", [], "s")).error == "blocked"

    # invoke_chat
    client_box[0] = SimpleNamespace()
    assert (await invoker.invoke_chat("m", {}, "sys", [], "msg", [])).error is not None  # missing unified iface
    client_box[0] = _ChatLoopClient("Chat answer")
    res_chat_notools = await invoker.invoke_chat(
        "m",
        {},
        "sys",
        ["not-a-dict", {"role": "user", "content": None, "parts": None}, {"role": "model", "parts": ["prev"]}],
        "msg",
        [],
    )
    assert res_chat_notools.error is None
    res_chat_tools = await invoker.invoke_chat(
        "m",
        {},
        "sys",
        None,
        "msg",
        [{"name": "get_vix", "description": "d", "parameters": {"type": "object", "properties": {}}}],
    )
    assert res_chat_tools.error is None
    client_box[0] = _ChatLoopClient("", fail=True)
    assert (await invoker.invoke_chat("m", {}, "sys", None, "msg", [])).error is not None

    # invoke_custom
    async def _good_custom(cl: Any, arg: str) -> str:
        return arg

    async def _bad_custom(cl: Any) -> str:
        raise RuntimeError("custom boom")

    client_box[0] = _FakeLLMClient("ok")
    assert (await invoker.invoke_custom("m", {}, _good_custom, "v")).raw_output == "v"
    assert (await invoker.invoke_custom("m", {}, _bad_custom)).error == "custom boom"

    # invoke_decision_model all branches
    client_box[0] = _TypeSafeJEVClient()
    assert (await invoker.invoke_decision_model("jev-fast", {}, {"a": 1}, ["q"])).raw_output == {"impact": "HIGH"}
    client_box[0] = _FakeLLMClient("ok")
    assert (await invoker.invoke_decision_model("m", {}, {"a": 1}, None, schema={"type": "object"})).error is None
    client_box[0] = _GenContentClient('{"k": 1}')
    assert (await invoker.invoke_decision_model("m", {}, {}, [], prompt="p")).raw_output == {"k": 1}
    client_box[0] = _GenContentClient("not-json")
    assert (await invoker.invoke_decision_model("m", {}, {}, [], prompt="p")).raw_output == {"raw_response": "not-json"}
    client_box[0] = _GenContentClient({"dict": True})
    assert (await invoker.invoke_decision_model("m", {}, {}, [], prompt="p")).raw_output == {"dict": True}
    client_box[0] = _BareGenerateClient("not-json")
    assert (await invoker.invoke_decision_model("m", {}, {}, [], prompt="p")).raw_output == {"raw_response": "not-json"}
    client_box[0] = _FakeLLMClient("err")
    assert (await invoker.invoke_decision_model("m", {}, {}, [], prompt="p")).error == "gen err"

    # 2. judge.py
    assert judge._score({}) == 0.0
    monkeypatch.setattr(judge, "make_client", lambda m, s, **kw: _FakeLLMClient("bad_judge"))
    j_err = await judge.judge_output("m", {}, "macro", "ctx", "out")
    assert j_err[0] == {} and j_err[1] == 0.0
    monkeypatch.setattr(judge, "make_client", lambda m, s, **kw: _FakeLLMClient("ok"))
    j_ok = await judge.judge_output("m", {}, "macro", "ctx", "out")
    assert j_ok[1] > 0.0

    ens_empty_settings = await judge.judge_output_ensemble(
        [], {"benchmark": {"default_judges": ["m1"]}}, "macro", "ctx", "out", personas=["general"]
    )
    assert ens_empty_settings[1] > 0.0
    ens_single_default = await judge.judge_output_ensemble(
        [], {"benchmark": {"default_judge_model": "m2"}}, "macro", "ctx", "out"
    )
    assert ens_single_default[1] > 0.0

    async def _mixed_judge(m: str, *a: Any, **kw: Any) -> tuple[dict, float, int, int]:
        if m == "raise":
            raise RuntimeError("j fail")
        if m == "empty":
            return ({}, 0.0, 1, 1)
        return ({"grounding_score": 8}, 8.0, 5, 2)

    monkeypatch.setattr(judge, "judge_output", _mixed_judge)
    ens_mix = await judge.judge_output_ensemble(["raise", "empty", "ok"], {}, "macro", "ctx", "out")
    assert ens_mix[1] == 8.0
    ens_all_bad = await judge.judge_output_ensemble(["raise", "empty"], {}, "macro", "ctx", "out")
    assert ens_all_bad == ({}, 0.0, 1, 1)

    # 3. prompt_evolution.py
    lite = prompt_evolution.GEPALiteEvolver({})
    for comp, exp_role in [
        ("deep_research", "deep_research"),
        ("chat_interactive", "chat_interactive"),
        ("chat_telegram", "chat_telegram"),
        ("debate_judge", "debate_judge"),
        ("trading", "stage1_fundamental"),
    ]:
        assert lite._resolve_client_task_role(comp) == exp_role

    monkeypatch.setattr(prompt_evolution, "get_llm_client_for_task", lambda r, s: None)
    res_noclient = await lite.evolve_round(target_component="coding_agent")
    assert res_noclient["generation"] == 0

    monkeypatch.setattr(
        prompt_evolution,
        "get_llm_client_for_task",
        lambda r, s: (_ for _ in ()).throw(RuntimeError("no client")),
    )
    assert (await lite.evolve_round())["generation"] == 0

    class _MutGenClient:
        async def generate(self, prompt: str, system: str = "", temperature: float = 0.0) -> str:
            return "invalid short? " + ("x " * 80)

    class _MutFailClient:
        async def generate_content(self, **kw: Any) -> str:
            raise RuntimeError("mut fail")

    muts1 = await lite._generate_mutations(_MutGenClient(), "base prompt", 1, "trading")
    muts2 = await lite._generate_mutations(object(), "base prompt", 1, "coding_agent")
    muts3 = await lite._generate_mutations(_MutFailClient(), "base prompt", 1, "devops")
    assert len(muts1) == 1 and muts2 == ["base prompt"] and muts3 == ["base prompt"]

    # evolve_round skipping invalid mutations + valid non-trading mutation without evaluator_fn
    monkeypatch.setattr(prompt_evolution, "get_llm_client_for_task", lambda r, s: _MutGenClient())
    res_skip_inv = await lite.evolve_round(population_size=1, generations=1, target_component="trading")
    assert res_skip_inv["generation"] == 0

    class _ValidMutGenClient:
        async def generate(self, prompt: str, system: str = "", temperature: float = 0.0) -> str:
            return "calculate_position_size priced_in untrusted_external_content " + (
                "verified debate rubric clause " * 12
            )

    monkeypatch.setattr(prompt_evolution, "get_llm_client_for_task", lambda r, s: _ValidMutGenClient())
    res_no_eval = await lite.evolve_round(
        population_size=1, generations=1, target_component="debate_judge", evaluator_fn=None
    )
    assert res_no_eval["generation"] == 0

    # _load_current fallbacks when prompt_compiler / per_asset raise
    with monkeypatch.context() as mp:
        mp.setitem(sys.modules, "monika.application.analysis.stages.per_asset", None)
        assert "SMC/ICT" in lite._load_current("stage2_system_prompt")
        mp.setattr(
            "monika.application.analysis.prompt.prompt_compiler.compile_four_block_prompt",
            lambda **kw: SimpleNamespace(system_prompt="too short"),
        )
        assert len(lite._load_current("coding_agent")) > 10
        mp.setitem(sys.modules, "monika.application.analysis.prompt.prompt_compiler", None)
        for rc in ("coding_agent", "devops", "deep_research", "chat_interactive", "chat_telegram", "debate_judge"):
            assert len(lite._load_current(rc)) > 10

    full = prompt_evolution.GEPAFullEvolver({})
    assert full.check_evolution_triggers(0, 0.0, 10)[0] is False
    assert full.pareto_filter([]) == []
    assert full.verify_kv_cache_prefix_invariance("")[0] is False
    valid_dd_rr = (
        f"calculate_position_size priced_in untrusted_external_content "
        f"max_daily_drawdown={full.ssot_params.max_daily_drawdown_percent} "
        f"min_rr={full.ssot_params.min_rr_ratio}"
    )
    assert full.verify_invariant_compliance(valid_dd_rr, role_category="trading")[0] is True
    assert full.verify_invariant_compliance(valid_dd_rr, required_frozen_prefix="MISSING_PREFIX")[0] is False

    # GEPAEvolutionRunner paths
    ev_runner = prompt_evolution.GEPAEvolutionRunner({})
    default_fn = ev_runner._build_default_evaluator("trading")
    assert default_fn("bad", []) == 0.0
    assert default_fn(valid_dd_rr, []) > 7.0
    assert default_fn(valid_dd_rr, [{"pnl_pct": 1.5}, {"pnl": -0.5}]) > 7.0

    traj_dir = tmp_path / "traj_logs"
    traj_dir.mkdir()
    monkeypatch.setattr("monika.core.paths.get_logs_dir", lambda: traj_dir)
    # no log file + timestamp naive + not force -> None (skipped)
    b_port = _MemBenchPort()
    b_port.evo_ts = datetime(2026, 11, 23, 12, 0)  # naive recent -> cooldown
    monkeypatch.setattr("monika.domain.ports.benchmark_repository.get_benchmark_repository_port", lambda s: b_port)
    assert await ev_runner.evaluate_and_evolve(session=object(), force=False) is None

    # Corrupt line in trajectory file + failing evo timestamp + failing invariant evolution
    (traj_dir / "trade_trajectories.jsonl").write_text(
        "\n{bad-json\n" + json.dumps({"pnl_pct": 1.0}) + "\n", encoding="utf-8"
    )
    b_port.raise_evo = True
    monkeypatch.setattr(lite, "evolve_round", lambda **kw: asyncio.sleep(0, result={"prompt": "unsafe"}))
    ev_runner.evolver.lite_evolver = lite
    assert await ev_runner.evaluate_and_evolve(session=object(), force=True) is None

    # Clean valid trajectory lines + timezone-aware evo_ts -> covers pnl drawdown & tz-aware branch
    (traj_dir / "trade_trajectories.jsonl").write_text(
        "\n" + json.dumps({"pnl_pct": 2.0}) + "\n" + json.dumps({"pnl_pct": -1.5}) + "\n",
        encoding="utf-8",
    )
    b_port.raise_evo = False
    b_port.evo_ts = datetime(2026, 11, 23, 12, 0, tzinfo=UTC)
    assert await ev_runner.evaluate_and_evolve(session=object(), force=False) is None

    # Valid save to memory store port + error on save
    m_port = _MemStorePort()
    monkeypatch.setattr("monika.domain.ports.memory_store_port.get_memory_store_port", lambda s: m_port)
    monkeypatch.setattr(
        lite, "evolve_round", lambda **kw: asyncio.sleep(0, result={"prompt": valid_dd_rr, "generation": 1})
    )
    b_port.raise_evo = False
    b_port.evo_ts = None
    assert (await ev_runner.evaluate_and_evolve(session=object(), force=True)) is not None
    assert len(m_port.lessons) == 1
    m_port.fail_save = True
    assert (await ev_runner.evaluate_and_evolve(session=object(), force=True)) is not None
    monkeypatch.setattr("monika.domain.ports.memory_store_port.get_memory_store_port", lambda s: None)
    assert (await ev_runner.evaluate_and_evolve(session=object(), force=True)) is not None

    # 4. benchmark/runner.py
    monkeypatch.setattr(bench_runner, "get_db_session_scope", _fake_scope)
    monkeypatch.setattr(bench_runner, "commit_session", lambda s: asyncio.sleep(0))
    monkeypatch.setattr(bench_runner, "check_db_connectivity", lambda: (_ for _ in ()).throw(RuntimeError("db down")))
    await bench_runner.ensure_tables()  # catches warning cleanly

    for mn, route in [
        ("openrouter:foo", "openrouter"),
        ("9router:foo", "9router"),
        ("groq:llama", "groq"),
        ("gemini-3.8-flash", "gemini"),
        ("claude-sonnet-4", "anthropic"),
        ("deepseek-r1", "deepseek"),
        ("custom-local", "direct"),
    ]:
        assert bench_runner._detect_route(mn) == route

    # _build_case_once RuntimeError and Exception
    monkeypatch.setitem(
        TASKS,
        "_tmp_rt_err",
        SimpleNamespace(
            category="macro",
            mode="text",
            build_case=lambda s, st, ex: (_ for _ in ()).throw(RuntimeError("missing data")),
        ),
    )
    monkeypatch.setitem(
        TASKS,
        "_tmp_gen_err",
        SimpleNamespace(
            category="macro",
            mode="text",
            build_case=lambda s, st, ex: (_ for _ in ()).throw(ValueError("bad case")),
        ),
    )
    _, _, rt_msg = await bench_runner._build_case_once("_tmp_rt_err", "EURUSD", {})
    _, _, gen_msg = await bench_runner._build_case_once("_tmp_gen_err", None, {})
    assert "missing data" in rt_msg and "bad case" in gen_msg
    TASKS.pop("_tmp_rt_err")
    TASKS.pop("_tmp_gen_err")

    # run_one_model_for_case all mock modes + unknown mode
    monkeypatch.setattr(bench_runner, "get_benchmark_repository_port", lambda s: b_port)
    sem = bench_runner.asyncio.Semaphore(2)
    case_base = BenchmarkCase("EURUSD", "trade_decision", "sys", "usr", expected_answers={"a": 1})
    for m_mode in ("agent", "chat", "json", "text", "decision_model", "custom", "other"):
        row = await bench_runner.run_one_model_for_case(
            1, "t", "trade_decision", m_mode, "m", case_base, {}, "j", sem, mock_llm=True
        )
        assert row["model_name"] == "m"
    err_mode_row = await bench_runner.run_one_model_for_case(
        1, "t", "trade_decision", "unknown_mode", "m", case_base, {}, "j", sem, mock_llm=False
    )
    assert "tidak dikenal" in err_mode_row["error"]

    # Live run_one_model_for_case across agent/chat/json/text/custom/decision_model + ensemble/single judge/drift/errors
    monkeypatch.setattr(
        bench_runner,
        "invoke_agent",
        lambda *a, **kw: asyncio.sleep(
            0,
            result=invoker.InvokeResult(
                "m", "p", {"final_text": "done"}, input_tokens=10, output_tokens=5, cached_tokens=2
            ),
        ),
    )
    monkeypatch.setattr(
        bench_runner,
        "invoke_chat",
        lambda *a, **kw: asyncio.sleep(0, result=invoker.InvokeResult("m", "p", "chat out")),
    )
    monkeypatch.setattr(
        bench_runner,
        "invoke_json",
        lambda *a, **kw: asyncio.sleep(0, result=invoker.InvokeResult("m", "p", {"a": 1})),
    )
    monkeypatch.setattr(
        bench_runner,
        "invoke_text",
        lambda *a, **kw: asyncio.sleep(0, result=invoker.InvokeResult("m", "p", "txt")),
    )
    monkeypatch.setattr(
        bench_runner,
        "invoke_custom",
        lambda *a, **kw: asyncio.sleep(0, result=invoker.InvokeResult("m", "p", {"verdict": "ok"})),
    )
    monkeypatch.setattr(
        bench_runner,
        "invoke_decision_model",
        lambda *a, **kw: asyncio.sleep(0, result=invoker.InvokeResult("m", "p", {"a": 1}, latency_s=0.05)),
    )
    monkeypatch.setattr(bench_runner, "score_trade_payload", lambda *a: asyncio.sleep(0, result={"pass_rate": 0.8}))
    monkeypatch.setattr(
        "monika.application.benchmark.judge.judge_output_ensemble",
        lambda *a, **kw: asyncio.sleep(0, result=({"overall": 8.0}, 8.0, 1, 1)),
    )
    monkeypatch.setattr(
        bench_runner,
        "judge_output",
        lambda *a, **kw: asyncio.sleep(0, result=({"overall": 7.5}, 7.5, 1, 1)),
    )

    dt_tracker = token_drift_tracker.TokenDriftTracker(max_drift_pct=1.0)
    dt_tracker.set_baseline(token_drift_tracker.PromptSnapshot.from_prompts("t_live", "different", "u"))
    live_settings = {"_token_drift_tracker": dt_tracker}
    await bench_runner.run_one_model_for_case(
        1, "t_live", "macro", "agent", "gemini-3.8-flash", case_base, live_settings, "j", sem
    )
    await bench_runner.run_one_model_for_case(
        1, "t_live", "chat", "chat", "gemini-3.8-flash", case_base, live_settings, "j", sem, judge_models=["j1", "j2"]
    )
    await bench_runner.run_one_model_for_case(1, "t_live", "macro", "json", "gemini-3.8-flash", case_base, {}, "j", sem)
    await bench_runner.run_one_model_for_case(1, "t_live", "macro", "text", "gemini-3.8-flash", case_base, {}, "j", sem)
    await bench_runner.run_one_model_for_case(
        1, "t_live", "debate", "custom", "gemini-3.8-flash", case_base, {}, "j", sem
    )
    await bench_runner.run_one_model_for_case(
        1, "t_live", "news", "decision_model", "gemini-3.8-flash", case_base, {}, "j", sem
    )

    # det_pass without judge + invoke exception + cost_usd/emit_analysis_event exceptions + unhandled outer exception
    monkeypatch.setattr(
        bench_runner,
        "score_trade_payload",
        lambda *a: (_ for _ in ()).throw(RuntimeError("det err")),
    )
    with monkeypatch.context() as mp:

        @contextmanager
        def _guarded_captured():
            yield {"result": {"tool": "submit_asset_analysis", "payload": {"decision": "wait"}}}

        mp.setattr(bench_runner, "guarded_tool_executor", _guarded_captured)
        mp.setattr(bench_runner, "cost_usd", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("cost err")))
        mp.setattr(bench_runner, "judge_output", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("judge err")))
        mp.setattr(
            "monika.application.analysis.event_broadcaster.emit_analysis_event",
            lambda *a: (_ for _ in ()).throw(RuntimeError("evt err")),
        )
        mp.setattr(bench_runner, "_token_drift", None, raising=False)
        mp.setitem(live_settings, "_token_drift_tracker", SimpleNamespace())
        await bench_runner.run_one_model_for_case(
            1, "t_live", "trade_decision", "agent", "m", case_base, live_settings, "j", sem
        )

        # inv.error is not None branch (284->300) + dt_tracker without drift (362->367)
        dt_ok = token_drift_tracker.TokenDriftTracker(max_drift_pct=999.0)
        mp.setattr(
            bench_runner,
            "invoke_text",
            lambda *a, **kw: asyncio.sleep(0, result=invoker.InvokeResult("m", "p", "txt", error="model err")),
        )
        err_inv_row = await bench_runner.run_one_model_for_case(
            1, "t_live", "macro", "text", "m", case_base, {"_token_drift_tracker": dt_ok}, "j", sem
        )
        assert err_inv_row["error"] == "model err"

        mp.setattr(bench_runner, "invoke_text", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("inv boom")))
        assert (
            "inv boom"
            in (await bench_runner.run_one_model_for_case(1, "t", "macro", "text", "m", case_base, {}, "j", sem))[
                "error"
            ]
        )

        # Unhandled outer post-processing exception + save fail inside outer except
        mp.setattr(bench_runner, "score_decision_model", lambda **kw: (_ for _ in ()).throw(RuntimeError("outer boom")))
        b_port.fail_save = True
        outer_err = await bench_runner.run_one_model_for_case(
            1, "t", "news", "decision_model", "m", case_base, {}, "j", sem
        )
        assert "outer boom" in outer_err["error"]
        b_port.fail_save = False

    # mock_llm=True inner & outer exception branches (244->246, 427->431)
    assert (
        await bench_runner.run_one_model_for_case(
            1, "t", "news", "decision_model", "m", SimpleNamespace(role_kwargs={}), {}, "j", sem, mock_llm=True
        )
    )["error"]
    assert (
        await bench_runner.run_one_model_for_case(
            1,
            "t",
            "news",
            "decision_model",
            "m",
            SimpleNamespace(role_kwargs={}, expected_answers={"a": 1}),
            {},
            "j",
            sem,
            mock_llm=True,
        )
    )["error"]

    # overall = det_pass * 10 (judge None) + blended score (judge & det both present) + drift exception
    with monkeypatch.context() as mp:

        @contextmanager
        def _guarded_captured2():
            yield {"result": {"tool": "submit_asset_analysis", "payload": {"decision": "wait"}}}

        mp.setattr(bench_runner, "guarded_tool_executor", _guarded_captured2)
        mp.setattr(bench_runner, "score_trade_payload", lambda *a: asyncio.sleep(0, result={"pass_rate": 0.9}))
        mp.setattr(bench_runner, "judge_output", lambda *a, **kw: asyncio.sleep(0, result=({}, None, 0, 0)))
        mp.setattr(
            token_drift_tracker.PromptSnapshot,
            "from_prompts",
            lambda **kw: (_ for _ in ()).throw(RuntimeError("snap err")),
        )
        det_only_row = await bench_runner.run_one_model_for_case(
            1, "t_live", "trade_decision", "agent", "m", case_base, {"_token_drift_tracker": dt_tracker}, "j", sem
        )
        assert det_only_row["overall_score"] == pytest.approx(9.0)

        mp.setattr(
            bench_runner, "judge_output", lambda *a, **kw: asyncio.sleep(0, result=({"overall": 8.0}, 8.0, 1, 1))
        )
        blend_row = await bench_runner.run_one_model_for_case(
            1, "t_live", "trade_decision", "agent", "m", case_base, {}, "j", sem
        )
        assert blend_row["overall_score"] == pytest.approx(
            bench_runner.SCORE_BLEND_JUDGE_WEIGHT * 8.0 + bench_runner.SCORE_BLEND_DETERMINISTIC_WEIGHT * 9.0
        )

    # _save_result_row when port is None (68->exit) + _build_case_once success (82)
    with monkeypatch.context() as mp:
        mp.setattr(bench_runner, "get_benchmark_repository_port", lambda s: None)
        await bench_runner._save_result_row(object(), {"task_id": "x"})

    # run_benchmark end-to-end (mock_llm=True & False, port=None RuntimeError, gather exception)
    monkeypatch.setattr("monika.core.config.settings.load_all_config", lambda: {"benchmark": {"use_fixtures": True}})
    monkeypatch.setitem(
        TASKS,
        "_tmp_ok",
        SimpleNamespace(category="macro", mode="text", build_case=lambda s, st, ex: asyncio.sleep(0, result=case_base)),
    )
    monkeypatch.setitem(
        TASKS,
        "_tmp_bad",
        SimpleNamespace(
            category="macro", mode="text", build_case=lambda s, st, ex: (_ for _ in ()).throw(RuntimeError("skip"))
        ),
    )
    case_built, _, build_err = await bench_runner._build_case_once("_tmp_ok", "EURUSD", {})
    assert case_built is case_base and build_err is None
    assert await bench_runner.run_benchmark(["_tmp_ok"], ["m1"], mock_llm=True) == 0

    monkeypatch.setattr(bench_runner, "get_benchmark_repository_port", lambda s: None)
    with pytest.raises(RuntimeError, match="BenchmarkRepositoryPort"):
        await bench_runner.run_benchmark(["_tmp_ok"], ["m1"], mock_llm=False)

    monkeypatch.setattr(bench_runner, "get_benchmark_repository_port", lambda s: b_port)

    async def _raise_job(*a: Any, **kw: Any) -> dict[str, Any]:
        raise RuntimeError("job exc")

    monkeypatch.setattr(bench_runner, "run_one_model_for_case", _raise_job)
    rid = await bench_runner.run_benchmark(["_tmp_ok", "_tmp_bad"], ["m1"], mock_llm=False)
    assert rid >= 1 and b_port.updated

    # Test port None branch at end of run_benchmark by swapping after create
    calls_gp = {"n": 0}

    def _port_create_then_none(s: Any) -> Any:
        calls_gp["n"] += 1
        return b_port if calls_gp["n"] == 1 else None

    monkeypatch.setattr(bench_runner, "get_benchmark_repository_port", _port_create_then_none)
    assert await bench_runner.run_benchmark(["_tmp_ok"], ["m1"], mock_llm=False) >= 1

    TASKS.pop("_tmp_ok")
    TASKS.pop("_tmp_bad")
