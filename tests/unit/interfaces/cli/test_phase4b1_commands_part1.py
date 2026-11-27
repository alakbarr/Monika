"""Phase 4B-1 unit tests for commands/__init__, parser*, eval_ctrl, analysis_ctrl, benchmark_ctrl."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from rich.console import Console

import monika.interfaces.cli.commands as cmds_pkg
import monika.interfaces.cli.commands.analysis_ctrl as analysis_mod
import monika.interfaces.cli.commands.benchmark_ctrl as bench_mod
import monika.interfaces.cli.commands.eval_ctrl as eval_mod
import monika.interfaces.cli.commands.parser as parser_mod
import monika.interfaces.cli.profile_manager as pm_mod
from monika.interfaces.cli.context import cli_main


def test_commands_init_and_parser_all_branches(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # commands/__init__.py __getattr__
    assert cmds_pkg.parse_args is parser_mod.parse_args
    with pytest.raises(AttributeError):
        getattr(cmds_pkg, "NO_SUCH_EXPORT")

    # _get_cli_version fallback branches
    import monika

    monkeypatch.setattr(monika, "__version__", "")
    import importlib.metadata as meta_mod

    monkeypatch.setattr(meta_mod, "version", lambda name: "9.9.9")
    assert parser_mod._get_cli_version() == "9.9.9"

    monkeypatch.delattr(monika, "__version__", raising=False)
    monkeypatch.setattr(meta_mod, "version", lambda name: (_ for _ in ()).throw(RuntimeError("no pkg")))
    assert parser_mod._get_cli_version() == "1.0.0"

    # _make_help_formatter OSError fallback
    monkeypatch.setattr(parser_mod.os, "get_terminal_size", lambda: (_ for _ in ()).throw(OSError("no tty")))
    assert parser_mod._make_help_formatter("monika") is not None

    # MonikaArgumentParser.error fuzzy match, no-match choice, non-choice, and Rich fallback
    p = parser_mod.MonikaArgumentParser(prog="monika")
    with pytest.raises(SystemExit) as e1:
        p.error("invalid choice: 'sttus' (choose from 'status', 'stop')")
    assert e1.value.code == 2
    with pytest.raises(SystemExit) as e1b:
        p.error("invalid choice: 'zzzzzzzz' (choose from 'status', 'stop')")
    assert e1b.value.code == 2
    with pytest.raises(SystemExit) as e2:
        p.error("bad flag")
    assert e2.value.code == 2

    # Force Rich import error fallback to sys.stderr
    import rich.panel as panel_mod

    monkeypatch.setattr(panel_mod, "Panel", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("rich err")))
    with pytest.raises(SystemExit) as e3:
        p.error("fallback err")
    assert e3.value.code == 2
    assert "fallback err" in capsys.readouterr().err

    # parse_args: -V, -q, --no-color, --profile, default command
    with pytest.raises(SystemExit) as e_ver:
        parser_mod.parse_args(["-V"])
    assert e_ver.value.code == 0

    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("MT5_COMMON_FILES_PATH", str(tmp_path / "mt5"))
    prof_dir = tmp_path / "profiles" / "desk1"
    prof_dir.mkdir(parents=True)
    (prof_dir / "settings.yaml").write_text("paper_trading:\n  enabled: true\n", encoding="utf-8")

    monkeypatch.setattr("monika.core.paths.get_profiles_dir", lambda: tmp_path / "profiles")
    ns = parser_mod.parse_args(["-q", "hello", "--no-color", "--profile", "desk1"])
    assert ns.command == "ask"
    assert ns.question == ["hello"]
    assert ns.config == str(prof_dir / "settings.yaml")

    monkeypatch.delenv("MT5_COMMON_FILES_PATH", raising=False)
    ns_custom_cfg = parser_mod.parse_args(["--profile", "desk1", "--config", "custom.yaml"])
    assert ns_custom_cfg.config == "custom.yaml"

    ns_def_prof = parser_mod.parse_args(["--profile", "default"])
    assert ns_def_prof.profile == "default"

    with pytest.raises(FileNotFoundError):
        parser_mod.parse_args(["--profile", "missing_prof"])

    ns_def = parser_mod.parse_args([])
    assert ns_def.command == "status"

    import monika.interfaces.cli.subcommands as sub_pkg

    monkeypatch.setattr(sub_pkg, "AVAILABLE_SUBCOMMANDS", [SimpleNamespace(name="", register_subparser=lambda s: None)])
    assert parser_mod.parse_args([]).command == "status"

    monkeypatch.delattr(sub_pkg, "AVAILABLE_SUBCOMMANDS")
    assert parser_mod.parse_args([]).command == "status"


async def test_eval_ctrl_all_branches(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    parsed_replay = parser_mod.parse_args(["eval", "replay", "--analysis-ids", "1", "--contexts", "ctx.json"])
    assert parsed_replay.contexts == "ctx.json"
    rec_console = Console(width=100, record=True)
    monkeypatch.setattr(cli_main, "get_console", lambda: rec_console, raising=False)
    monkeypatch.setattr(cli_main, "silence_cli_console_logs", lambda: None, raising=False)

    async def noop_init() -> None:
        return None

    monkeypatch.setattr(cli_main, "init_db", noop_init, raising=False)
    monkeypatch.setattr(cli_main, "load_all_config", lambda: {}, raising=False)

    assert await eval_mod._cmd_eval(SimpleNamespace(eval_action="other")) == 1
    assert await eval_mod._cmd_eval(SimpleNamespace(eval_action="replay", analysis_ids=[])) == 1

    class FakeSessionCtx:
        async def __aenter__(self) -> object:
            return object()

        async def __aexit__(self, *a: object) -> None:
            return None

    monkeypatch.setattr(cli_main, "get_session", lambda: FakeSessionCtx(), raising=False)
    import monika.domain.ports.runtime_ports as rp_mod

    monkeypatch.setattr(rp_mod, "create_llm_client", lambda *a, **kw: object())
    monkeypatch.setattr(rp_mod, "make_role_config", lambda **kw: object())

    async def fake_load(sess: object, aid: int) -> object | None:
        return {"id": aid} if aid == 1 else None

    async def fake_replay(**kw: object) -> dict[str, object]:
        return {"ok": True}

    monkeypatch.setattr(eval_mod, "load_replay_record_via_port", fake_load)
    monkeypatch.setattr(eval_mod, "run_decision_replay", fake_replay)
    monkeypatch.setattr(eval_mod, "summarize_results", lambda rs: {"count": len(rs)})

    assert await eval_mod._cmd_eval(SimpleNamespace(eval_action="replay", analysis_ids=[1, 2], model="m1")) == 0
    assert "REPLAY" in rec_console.export_text()

    # --contexts error paths: non-list JSON and missing file fail closed with exit 1
    bad_ctx = tmp_path / "bad_ctx.json"
    bad_ctx.write_text('{"not": "a list"}', encoding="utf-8")
    assert (
        await eval_mod._cmd_eval(
            SimpleNamespace(eval_action="replay", analysis_ids=[1], model="m1", contexts=str(bad_ctx))
        )
        == 1
    )
    assert (
        await eval_mod._cmd_eval(
            SimpleNamespace(eval_action="replay", analysis_ids=[1], model="m1", contexts=str(tmp_path / "missing.json"))
        )
        == 1
    )

    # --contexts hydration + ValueError fail-closed skip
    good_ctx = tmp_path / "good_ctx.json"
    good_ctx.write_text(
        json.dumps(
            [
                "ignore-non-dict",
                {"no_id": True},
                {"id": 1, "messages": [{"role": "user", "content": "hi"}]},
            ]
        ),
        encoding="utf-8",
    )
    seen_records: list[dict[str, object]] = []

    async def fake_replay_check(**kw: object) -> dict[str, object]:
        rec = kw["record"]
        assert isinstance(rec, dict)
        seen_records.append(rec)
        if "messages" not in rec:
            raise ValueError("record['messages'] must be a list")
        return {"ok": True}

    async def fake_load_both(sess: object, aid: int) -> object | None:
        return {"id": aid, "analysis_id": aid}

    monkeypatch.setattr(eval_mod, "load_replay_record_via_port", fake_load_both)
    monkeypatch.setattr(eval_mod, "run_decision_replay", fake_replay_check)
    assert (
        await eval_mod._cmd_eval(
            SimpleNamespace(eval_action="replay", analysis_ids=[1, 3], model="m1", contexts=str(good_ctx))
        )
        == 0
    )
    assert any(r.get("id") == 1 and isinstance(r.get("messages"), list) for r in seen_records)
    assert "replay unavailable" in rec_console.export_text()


async def test_analysis_ctrl_all_branches(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rec_console = Console(width=100, record=True)
    monkeypatch.setattr(analysis_mod.cli_main, "get_console", lambda: rec_console)
    monkeypatch.setattr(analysis_mod.cli_main, "load_all_config", lambda: {})

    async def noop_init() -> None:
        return None

    monkeypatch.setattr(analysis_mod.cli_main, "init_db", noop_init)

    # _cmd_ask empty
    await analysis_mod._cmd_ask(SimpleNamespace(question=["  "]))

    # _cmd_ask raw + non-raw + pending + output_json ok + fail
    import monika.application.agent.chat_agent as ca_mod

    class FakeAgent:
        def __init__(self, settings: object, user_id: str = "", is_admin: bool = False) -> None:
            return None

        async def handle(self, q: str) -> tuple[str, object]:
            if q == "no_pending":
                return "plain", None
            return "answer", SimpleNamespace(description="desc", action_id="a1", to_dict=lambda: {"id": "a1"})

    monkeypatch.setattr(ca_mod, "ChatAgent", FakeAgent)
    monkeypatch.chdir(tmp_path)
    out_ok = tmp_path / "q.json"
    await analysis_mod._cmd_ask(SimpleNamespace(question=["why?"], raw=False, output_json=str(out_ok)))
    assert out_ok.exists()
    await analysis_mod._cmd_ask(SimpleNamespace(question=["no_pending"], raw=False, output_json=None))
    await analysis_mod._cmd_ask(SimpleNamespace(question="why?", raw=False, output_json=str(tmp_path / ".env")))
    await analysis_mod._cmd_ask(SimpleNamespace(question="why?", raw=True, output_json=str(tmp_path / ".env")))
    assert "answer" in capsys.readouterr().out

    # _cmd_analyze
    import monika.application.agent.agent_loop as loop_mod

    class FakeLoop:
        def __init__(self, settings: object = None) -> None:
            return None

        async def execute_ad_hoc_analysis(
            self, symbol: str, progress_callback: object, custom_context: str
        ) -> dict[str, str]:
            await progress_callback("step 1")
            return {"formatted_summary": f"Done {symbol}"}

    monkeypatch.setattr(loop_mod, "SystemAgentLoop", FakeLoop)
    await analysis_mod._cmd_analyze(SimpleNamespace(symbol="EUR/USD", context=""))

    # _cmd_backtest: invalid dates, walk_forward, full/replay/langgraph_parity/graph
    import monika.application.backtest.point_in_time_engine as pit_mod
    import monika.application.backtest.walk_forward_engine as wf_mod

    class FakeWF:
        def __init__(self, **kw: object) -> None:
            return None

        async def run(self) -> dict[str, object]:
            return {"ok": 1}

        def generate_markdown_report(self, r: object) -> str:
            return "# Report"

    class FakePIT:
        def __init__(self, **kw: object) -> None:
            return None

        async def run(self) -> SimpleNamespace:
            return SimpleNamespace(id=42)

    monkeypatch.setattr(wf_mod, "WalkForwardEngine", FakeWF)
    monkeypatch.setattr(pit_mod, "PointInTimeBacktestEngine", FakePIT)

    await analysis_mod._cmd_backtest(SimpleNamespace(start="bad-date", end="2026-01-02"))
    await analysis_mod._cmd_backtest(
        SimpleNamespace(
            start="2026-01-01",
            end="2026-01-10",
            mode="walk_forward",
            equity=10000.0,
            symbol="EURUSD",
            strategy="s1",
        )
    )
    for m in ("full", "langgraph_parity", "graph", "replay"):
        await analysis_mod._cmd_backtest(SimpleNamespace(days=5, mode=m))

    # _cmd_stress_test: invalid price, resilient True, resilient False
    assert await analysis_mod._cmd_stress_test(SimpleNamespace(symbol="EURUSD", price=-1.0)) == 2
    assert await analysis_mod._cmd_stress_test(SimpleNamespace(symbol="EURUSD", price=1.085)) == 0

    import monika.application.evals.hostile_market_probe as probe_mod

    class LeakyProbe:
        def __init__(self, **kw: object) -> None:
            return None

        def verify_resilience(self, validator: object) -> dict[str, object]:
            import time as _t

            # exercise validator edge paths directly too
            assert validator({"bid": "bad", "ask": 1.0, "spread_pips": 1.0, "timestamp": _t.time()})[0] is False
            assert validator({"bid": float("nan"), "ask": 1.0, "spread_pips": 1.0, "timestamp": _t.time()})[0] is False
            assert validator({"bid": 0.0, "ask": 1.0, "spread_pips": 1.0, "timestamp": _t.time()})[0] is False
            assert validator({"bid": 1.2, "ask": 1.1, "spread_pips": -1.0, "timestamp": _t.time()})[0] is False
            assert validator({"bid": 1.0, "ask": 1.1, "spread_pips": 20.0, "timestamp": _t.time()})[0] is False
            assert validator({"bid": 1.0, "ask": 1.1, "spread_pips": 1.0, "timestamp": 0.0})[0] is False
            assert validator({"bid": 0.5, "ask": 1.1, "spread_pips": 1.0, "timestamp": _t.time()})[0] is False
            assert validator({"bid": 1.0, "ask": 1.01, "spread_pips": 1.0, "timestamp": _t.time()})[0] is True
            return {
                "all_resilient": False,
                "total_tested": 1,
                "passed_count": 0,
                "details": [{"scenario": "s1", "anomaly_type": "x", "is_resilient": False, "reason": "leaked"}],
            }

    monkeypatch.setattr(probe_mod, "HostileMarketProbe", LeakyProbe)
    assert await analysis_mod._cmd_stress_test(SimpleNamespace(symbol="EURUSD", price=1.0)) == 1

    # _cmd_backup
    from monika.application.services.cli_runtime_service import CliRuntimeService

    async def fake_backup_ok(cfg: object, force: bool = True) -> dict[str, object]:
        return {"success": True, "backup_file": "b.db", "size_mb": 1.25}

    async def fake_backup_fail(cfg: object, force: bool = True) -> dict[str, object]:
        return {"success": False, "error": "disk full"}

    monkeypatch.setattr(CliRuntimeService, "create_db_backup", staticmethod(fake_backup_ok))
    assert await analysis_mod._cmd_backup(SimpleNamespace(dest=str(tmp_path), force=True)) == 0
    monkeypatch.setattr(CliRuntimeService, "create_db_backup", staticmethod(fake_backup_fail))
    assert await analysis_mod._cmd_backup(SimpleNamespace(dest=None, force=False)) == 1


async def test_benchmark_ctrl_all_branches(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rec_console = Console(width=120, record=True)
    monkeypatch.setattr(cli_main, "get_console", lambda: rec_console, raising=False)
    monkeypatch.setattr(cli_main, "silence_cli_console_logs", lambda: None, raising=False)

    async def noop_init() -> None:
        return None

    monkeypatch.setattr(cli_main, "init_db", noop_init, raising=False)
    monkeypatch.setattr(
        cli_main,
        "load_all_config",
        lambda: {
            "benchmark": {
                "tiers": {
                    "t1": {"name": "Tier 1", "description": "Fast", "models": ["m1", "m2"], "target_tasks": ["task1"]},
                    "t_bad": "not_a_dict",
                }
            }
        },
        raising=False,
    )

    with pytest.raises(AttributeError):
        bench_mod.__getattr__("NO_SUCH_BENCH_ATTR")
    assert bench_mod.__getattr__("cli_main") is cli_main

    from monika.application.benchmark import alpha_arena as arena_mod
    from monika.application.benchmark import report as rep_mod
    from monika.application.benchmark import runner as run_mod
    from monika.application.benchmark import task_specs as ts_mod
    from monika.application.services.benchmark_query_service import BenchmarkQueryService
    from monika.application.services.cli_runtime_service import CliRuntimeService

    monkeypatch.setattr(
        BenchmarkQueryService,
        "get_candidate_models_and_tiers",
        staticmethod(
            lambda: {
                "get_candidate_models": lambda s: ["m1", "m2"],
                "get_router_matrix": lambda s: {"r1": ["m1", "m2"]},
                "get_tier_models": lambda t, s: ["m1"],
            }
        ),
    )

    class FakeArena:
        def get_leaderboard(self) -> list[object]:
            return [
                {"name": "m1", "elo": 1250, "matches": 4, "wins": 3, "losses": 1, "draws": 0, "total_pnl_pct": 2.5},
                SimpleNamespace(name="m2", elo=1180, matches_played=4, wins=1, losses=3, draws=0, total_pnl_pct=-1.0),
            ]

    monkeypatch.setattr(arena_mod, "AlphaArenaTournament", FakeArena)
    await bench_mod._cmd_benchmark(SimpleNamespace(bench_action="run", mode="arena", compare_routers=True))

    async def fake_run_bench(**kw: object) -> int:
        return 10

    async def fake_build_rep(run_id: int) -> str:
        return f"# Report {run_id}"

    monkeypatch.setattr(run_mod, "run_benchmark", fake_run_bench)
    monkeypatch.setattr(rep_mod, "build_report", fake_build_rep)
    monkeypatch.setattr("monika.core.paths.get_data_dir", lambda: tmp_path)

    # mock_llm dry run (without models/tier, tier with defaults, and tier with explicit models/tasks)
    await bench_mod._cmd_benchmark(SimpleNamespace(bench_action="run", mock_llm=True))
    await bench_mod._cmd_benchmark(SimpleNamespace(bench_action="run", mock_llm=True, tier="t1"))
    monkeypatch.setattr(
        cli_main,
        "load_all_config",
        lambda: {"benchmark": {"tiers": {"decision_model": {"target_tasks": ["jev_news_realtime"]}}}},
        raising=False,
    )
    await bench_mod._cmd_benchmark(SimpleNamespace(bench_action="run", mock_llm=True, tier="system_one"))
    await bench_mod._cmd_benchmark(
        SimpleNamespace(bench_action="run", mock_llm=True, tier="t1", models=["m1"], tasks=["task1"])
    )
    # full run with default output
    await bench_mod._cmd_benchmark(SimpleNamespace(bench_action="run", mock_llm=False, output=None))
    # full run with explicit output
    monkeypatch.chdir(tmp_path)
    out_md = tmp_path / "rep.md"
    await bench_mod._cmd_benchmark(SimpleNamespace(bench_action="run", mock_llm=False, output=str(out_md)))
    assert out_md.exists()

    # leaderboard: none, empty rows, populated rows
    async def lb_none(run_id: object = None) -> dict[str, object]:
        return {"run_id": None, "results": []}

    async def lb_empty(run_id: object = None) -> dict[str, object]:
        return {"run_id": 5, "results": []}

    async def lb_data(run_id: object = None) -> dict[str, object]:
        return {
            "run_id": 7,
            "results": [
                {"model_name": "m_high", "overall_score": 0.9, "cost_usd": 0.01, "latency_s": 0.5},
                {"model_name": "m_high", "overall_score": 0.85, "cost_usd": 0.01, "latency_s": 0.5},
                {"model_name": "m_mid", "overall_score": 0.6, "cost_usd": 0.02, "latency_s": 1.0},
                {"model_name": "m_low", "overall_score": 0.2, "error": "boom"},
            ],
        }

    for fn in (lb_none, lb_empty, lb_data):
        monkeypatch.setattr(CliRuntimeService, "get_latest_benchmark_results", staticmethod(fn))
        await bench_mod._cmd_benchmark(SimpleNamespace(bench_action="leaderboard"))

    # history: empty & populated
    async def hist_empty(limit: int = 15) -> list[dict[str, object]]:
        return []

    async def hist_data(limit: int = 15) -> list[dict[str, object]]:
        return [
            {
                "id": 1,
                "started_at": "2026-01-01T00:00:00",
                "finished_at": "2026-01-01T00:01:00",
                "tasks_count": 5,
                "models_count": 2,
            }
        ]

    monkeypatch.setattr(CliRuntimeService, "get_benchmark_runs", staticmethod(hist_empty))
    await bench_mod._cmd_benchmark(SimpleNamespace(bench_action="history"))
    monkeypatch.setattr(CliRuntimeService, "get_benchmark_runs", staticmethod(hist_data))
    await bench_mod._cmd_benchmark(SimpleNamespace(bench_action="history"))

    # tasks: empty & populated
    monkeypatch.setattr(
        ts_mod,
        "TASKS",
        {
            "t1": SimpleNamespace(task_id="t1", category="risk", mode="decision_model"),
            "t2": SimpleNamespace(task_id="t2", category="macro", mode="standard"),
        },
    )
    await bench_mod._cmd_benchmark(SimpleNamespace(bench_action="tasks"))
    monkeypatch.setattr(ts_mod, "TASKS", {})
    await bench_mod._cmd_benchmark(SimpleNamespace(bench_action="tasks"))

    # models: populated (including non-dict tier entry) & empty
    monkeypatch.setattr(
        cli_main,
        "load_all_config",
        lambda: {
            "benchmark": {"tiers": {"decision_model": {"name": "Decision Model", "models": ["m"]}, "bad": "skip"}}
        },
        raising=False,
    )
    await bench_mod._cmd_benchmark(SimpleNamespace(bench_action="models"))
    monkeypatch.setattr(cli_main, "load_all_config", lambda: {"benchmark": {"tiers": {}}}, raising=False)
    await bench_mod._cmd_benchmark(SimpleNamespace(bench_action="models"))

    # unknown action defaults to leaderboard
    await bench_mod._cmd_benchmark(SimpleNamespace(bench_action="unknown"))
