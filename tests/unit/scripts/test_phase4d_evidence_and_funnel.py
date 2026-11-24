"""Phase 4D unit tests for bootstrap_strategy_evidence.py and report_execution_funnel.py."""

from __future__ import annotations

from argparse import Namespace
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import importlib
import json
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = REPO_ROOT / "scripts"


def _load_script(monkeypatch, name: str):
    src_dir = str(REPO_ROOT / "src")
    if src_dir not in sys.path:
        monkeypatch.setattr(sys, "path", [src_dir, *sys.path])
    if str(SCRIPTS_DIR) not in sys.path:
        monkeypatch.setattr(sys, "path", [str(SCRIPTS_DIR), *sys.path])
    mod = importlib.import_module(name)
    return importlib.reload(mod)


class _Result:
    def __init__(self, *, scalar_val=None, items=None):
        self._scalar = scalar_val
        self._items = list(items or [])

    def scalar_one_or_none(self):
        return self._scalar

    def scalars(self):
        return self

    def all(self):
        return self._items


# ---------------------------------------------------------------------------
# 1. scripts/bootstrap_strategy_evidence.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_bootstrap_strategy_evidence_helpers(monkeypatch, tmp_path: Path) -> None:
    src_dir = str(REPO_ROOT / "src")
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p != src_dir])
    mod = _load_script(monkeypatch, "bootstrap_strategy_evidence")

    class _StratA:
        applicable_symbols = ["GBPUSD", "EURUSD"]

    assert mod._primary_symbol(_StratA, {"EURUSD"}) == "EURUSD"
    assert mod._primary_symbol(_StratA, {"XAUUSD"}) is None
    assert mod._target_symbols(_StratA, {"EURUSD", "GBPUSD"}, single=True) == ["EURUSD"]
    assert mod._target_symbols(_StratA, {"EURUSD", "GBPUSD"}, single=False) == ["EURUSD", "GBPUSD"]

    # _pool_metrics: zero trades, all wins (PF=99), mixed wins/losses, duplicate error samples
    m_empty = SimpleNamespace(
        trade_returns=[],
        total_trades=0,
        sharpe_ratio=0.0,
        win_rate_pct=0.0,
        max_drawdown_pct=0.0,
        evaluation_errors=0,
        error_samples=[],
        window_days=None,
    )
    assert mod._pool_metrics({"EURUSD": m_empty})["profit_factor"] == 0.0

    m_win = SimpleNamespace(
        trade_returns=[0.02, 0.03],
        total_trades=2,
        sharpe_ratio=1.5,
        win_rate_pct=100.0,
        max_drawdown_pct=1.0,
        evaluation_errors=1,
        error_samples=["e1", "e1"],
        window_days=30.0,
    )
    assert mod._pool_metrics({"EURUSD": m_win})["profit_factor"] == 99.0

    m_loss = SimpleNamespace(
        trade_returns=[-0.01],
        total_trades=1,
        sharpe_ratio=-0.5,
        win_rate_pct=0.0,
        max_drawdown_pct=5.0,
        evaluation_errors=0,
        error_samples=["e1"],
        window_days=None,
    )
    pooled = mod._pool_metrics({"EURUSD": m_win, "GBPUSD": m_loss})
    assert pooled["profit_factor"] == pytest.approx(5.0)
    assert pooled["error_samples"] == ["e1"]

    # _available_symbols & _latest_bar_end & _evaluate_strategy
    class _Sess:
        def __init__(self, res):
            self._res = res

        async def execute(self, stmt):
            return self._res

    @asynccontextmanager
    async def _gs_avail(read_only=True):
        yield _Sess(_Result(items=["eurusd", "", None]))

    monkeypatch.setattr(mod, "get_session", _gs_avail)
    async with mod.get_session(read_only=True) as sess:
        assert await mod._available_symbols(sess) == {"EURUSD"}

    @asynccontextmanager
    async def _gs_none(read_only=True):
        yield _Sess(_Result(scalar_val=None))

    monkeypatch.setattr(mod, "get_session", _gs_none)
    assert len(await mod._latest_bar_end("EURUSD")) == 10

    @asynccontextmanager
    async def _gs_row(read_only=True):
        yield _Sess(_Result(scalar_val="2026-01-15T12:00:00Z"))

    monkeypatch.setattr(mod, "get_session", _gs_row)
    assert await mod._latest_bar_end("EURUSD") == "2026-01-15"

    class _FakeHarness:
        def __init__(self, strategy_cls, symbol, settings):
            pass

        async def run_simulation(self, session, lookback_candles):
            return "sim_ok"

    monkeypatch.setattr(mod, "IsolatedStrategyBacktestHarness", _FakeHarness)
    assert await mod._evaluate_strategy(_StratA, "EURUSD", 100, {}) == "sim_ok"


def test_load_synthesized_all_branches(monkeypatch, tmp_path: Path) -> None:
    mod = _load_script(monkeypatch, "bootstrap_strategy_evidence")
    synth_dir = tmp_path / "synth"
    monkeypatch.setattr(mod.StrategyRegistry, "SYNTHESIZED_DIR", synth_dir)

    # Non-existent dir
    assert mod._load_synthesized(5) == {}

    # Existing dir with valid, non-matching, broken, and spec=None files
    synth_dir.mkdir()
    (synth_dir / "alpha_valid.py").write_text("class S:\n    strategy_id = 'alpha_valid'\n", encoding="utf-8")
    (synth_dir / "alpha_nomatch.py").write_text("class Other:\n    strategy_id = 'other'\n", encoding="utf-8")
    (synth_dir / "alpha_broken.py").write_text("raise RuntimeError('bad alpha')\n", encoding="utf-8")
    (synth_dir / "alpha_nospec.py").write_text("x = 1\n", encoding="utf-8")

    import importlib.util

    orig_spec = importlib.util.spec_from_file_location

    def custom_spec(name, path):
        if str(path).endswith("alpha_nospec.py"):
            return None
        return orig_spec(name, path)

    monkeypatch.setattr(importlib.util, "spec_from_file_location", custom_spec)
    loaded = mod._load_synthesized(10)
    assert list(loaded.keys()) == ["alpha_valid"]


@pytest.mark.asyncio
async def test_bootstrap_strategy_evidence_run_and_main(monkeypatch, tmp_path: Path, capsys) -> None:
    mod = _load_script(monkeypatch, "bootstrap_strategy_evidence")

    import monika.core.config.settings as settings_mod

    monkeypatch.setattr(settings_mod, "load_settings", lambda: {})
    monkeypatch.setattr(mod, "DEFAULT_EVIDENCE_FILE", tmp_path / "evidence.json")
    monkeypatch.setattr(mod, "_available_symbols", lambda sess: _async_val({"EURUSD", "GBPUSD"}))
    monkeypatch.setattr(mod, "_latest_bar_end", lambda sym: _async_val("2026-01-20"))

    @asynccontextmanager
    async def _noop_gs(read_only=True):
        yield object()

    monkeypatch.setattr(mod, "get_session", _noop_gs)

    class _StratQ:
        applicable_symbols = ["EURUSD"]

    class _StratNoSym:
        applicable_symbols = ["USDJPY"]

    class _StratRaise:
        applicable_symbols = ["EURUSD"]

    class _StratEvalErr:
        applicable_symbols = ["EURUSD"]

    class _StratSmall:
        applicable_symbols = ["EURUSD"]

    class _StratNeg:
        applicable_symbols = ["EURUSD"]

    class _StratLowT:
        applicable_symbols = ["EURUSD"]

    class _StratPass:
        applicable_symbols = ["EURUSD", "GBPUSD"]

    monkeypatch.setattr(mod.StrategyRegistry, "QUARANTINED_STRATEGY_IDS", {"q_strat"})
    monkeypatch.setattr(
        mod.StrategyRegistry,
        "_registry",
        {
            "q_strat": _StratQ,
            "nosym_strat": _StratNoSym,
            "raise_strat": _StratRaise,
            "evalerr_strat": _StratEvalErr,
            "small_strat": _StratSmall,
            "neg_strat": _StratNeg,
            "lowt_strat": _StratLowT,
            "pass_strat": _StratPass,
        },
    )
    monkeypatch.setattr(mod, "_load_synthesized", lambda n: {})

    async def _fake_eval(cls, sym, lookback, settings):
        if cls is _StratRaise:
            raise RuntimeError("harness fail")
        if cls is _StratEvalErr:
            return SimpleNamespace(
                trade_returns=[],
                total_trades=0,
                sharpe_ratio=0.0,
                win_rate_pct=0.0,
                max_drawdown_pct=0.0,
                evaluation_errors=2,
                error_samples=["errA"],
                window_days=30.0,
            )
        if cls is _StratSmall:
            return SimpleNamespace(
                trade_returns=[0.01],
                total_trades=1,
                sharpe_ratio=1.0,
                win_rate_pct=100.0,
                max_drawdown_pct=0.0,
                evaluation_errors=0,
                error_samples=[],
                window_days=10.0,
            )
        if cls is _StratNeg:
            return SimpleNamespace(
                trade_returns=[-0.02] * 12,
                total_trades=12,
                sharpe_ratio=-1.0,
                win_rate_pct=0.0,
                max_drawdown_pct=10.0,
                evaluation_errors=0,
                error_samples=[],
                window_days=30.0,
            )
        if cls is _StratLowT:
            return SimpleNamespace(
                trade_returns=[0.01] * 6 + [-0.008] * 6,
                total_trades=12,
                sharpe_ratio=0.2,
                win_rate_pct=50.0,
                max_drawdown_pct=2.0,
                evaluation_errors=0,
                error_samples=[],
                window_days=30.0,
            )
        # _StratPass: varied positive returns -> high t-statistic
        return SimpleNamespace(
            trade_returns=[0.03, 0.025, 0.035, 0.028, 0.032, 0.027],
            total_trades=6,
            sharpe_ratio=3.0,
            win_rate_pct=100.0,
            max_drawdown_pct=0.5,
            evaluation_errors=0,
            error_samples=[],
            window_days=30.0,
        )

    monkeypatch.setattr(mod, "_evaluate_strategy", _fake_eval)

    # Dry-run with --reset and --include-synthesized
    args_dry = Namespace(
        lookback=100,
        min_trades=12,
        min_t_statistic=1.5,
        include_synthesized=1,
        single_symbol=False,
        dry_run=True,
        reset=True,
    )
    assert await mod._run(args_dry) == 0
    assert "(DRY RUN)" in capsys.readouterr().out

    # Execute mode (records evidence into tmp_path store)
    args_exec = Namespace(
        lookback=100,
        min_trades=12,
        min_t_statistic=1.5,
        include_synthesized=0,
        single_symbol=False,
        dry_run=False,
        reset=False,
    )
    assert await mod._run(args_exec) == 0
    out_exec = capsys.readouterr().out
    assert "recorded" in out_exec
    assert (tmp_path / "evidence.json").exists()


async def _async_val(val):
    return val


def test_bootstrap_strategy_evidence_main_and_guard(monkeypatch, tmp_path: Path, capsys) -> None:
    import monika.application.analysis.strategies.evidence_store as es_mod
    from monika.application.analysis.strategies.registry import StrategyRegistry
    import monika.core.config.settings as settings_mod
    import monika.infrastructure.database.db as db_mod

    monkeypatch.setattr(es_mod, "DEFAULT_EVIDENCE_FILE", tmp_path / "ev.json")
    monkeypatch.setattr(settings_mod, "load_settings", lambda: {})
    monkeypatch.setattr(StrategyRegistry, "_registry", {})

    class _MinSess:
        async def execute(self, stmt):
            return _Result(items=[])

    @asynccontextmanager
    async def _min_gs(read_only=True):
        yield _MinSess()

    monkeypatch.setattr(db_mod, "get_session", _min_gs)
    src_dir = str(REPO_ROOT / "src")
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p != src_dir])
    monkeypatch.setattr(sys, "argv", ["bootstrap_strategy_evidence.py", "--dry-run"])
    with pytest.raises(SystemExit) as exc:
        runpy.run_path(str(SCRIPTS_DIR / "bootstrap_strategy_evidence.py"), run_name="__main__")
    assert exc.value.code == 0
    assert "STRATEGY EVIDENCE BOOTSTRAP (DRY RUN)" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# 2. scripts/report_execution_funnel.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_report_execution_funnel_helpers_and_eval(monkeypatch, tmp_path: Path, capsys) -> None:
    src_dir = str(REPO_ROOT / "src")
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p != src_dir])
    mod = _load_script(monkeypatch, "report_execution_funnel")

    # _parse_ts
    assert mod._parse_ts(None) is None
    assert mod._parse_ts("not-a-date") is None
    assert mod._parse_ts("2026-01-01T12:00:00").tzinfo == timezone.utc
    assert mod._parse_ts("2026-01-01T12:00:00+00:00").year == 2026

    # _settings success & exception
    import monika.core.config.settings as settings_mod

    monkeypatch.setattr(settings_mod, "load_settings", lambda: {"trading": {}})
    assert mod._settings() == {"trading": {}}
    monkeypatch.setattr(settings_mod, "load_settings", lambda: (_ for _ in ()).throw(RuntimeError("err")))
    assert mod._settings() == {}

    # _load_json valid & invalid
    bad_json = tmp_path / "bad.json"
    bad_json.write_text('{"not": "list"}', encoding="utf-8")
    with pytest.raises(ValueError, match="does not contain a list"):
        mod._load_json(bad_json)
    good_json = tmp_path / "good.json"
    good_json.write_text('[{"decision": "hold"}]', encoding="utf-8")
    assert len(mod._load_json(good_json)) == 1

    # _entry_price variants
    assert mod._entry_price({"entry_price": 1.25}) == 1.25
    assert mod._entry_price({"entry_price": "bad"}) is None
    assert mod._entry_price({"entry_zone": '{"price": 1.5}'}) == 1.5
    assert mod._entry_price({"entry_zone": "{bad"}) is None
    assert mod._entry_price({"entry_zone": {"price": "bad"}}) is None
    assert mod._entry_price({"entry_zone": {"price": 0}}) is None
    assert mod._entry_price({}) is None

    # _rr_ratio variants
    assert mod._rr_ratio({"entry_price": 1.0}) is None
    assert mod._rr_ratio({"entry_price": 1.0, "stop_loss": "x", "take_profit": 2.0}) is None
    assert mod._rr_ratio({"entry_price": 1.0, "stop_loss": 1.0, "take_profit": 2.0}) is None
    assert mod._rr_ratio({"entry_price": 1.0, "stop_loss": 0.9, "take_profit": 1.3}) == pytest.approx(3.0)

    # _load_live with days=None and days=7
    row_obj = SimpleNamespace(
        id=1,
        symbol="EURUSD",
        generated_at=datetime.now(timezone.utc),
        decision="buy",
        confidence=0.9,
        entry_price=1.1,
        stop_loss=1.0,
        take_profit=1.4,
        confluence_score=4,
        priced_in_score=0.1,
        decision_source="quant",
        source_strategy_id="s1",
        confluence_factors_json="{}",
    )

    class _FakeSess:
        async def execute(self, stmt):
            return _Result(items=[row_obj])

    @asynccontextmanager
    async def _gs(read_only=True):
        yield _FakeSess()

    monkeypatch.setattr("monika.infrastructure.database.db.get_session", _gs)
    assert len(await mod._load_live(None)) == 1
    assert len(await mod._load_live(7)) == 1

    # _evaluate covering non-actionable, scorecard fail, evidence fail, rr fail, quant confidence fail, and pass
    class _FakeGate:
        def __init__(self, settings):
            pass

        async def _check_analysis_quality_scores(self, analysis, session=None):
            if getattr(analysis, "id", None) == 2:
                return False, "low quality"
            return True, "ok"

        async def _check_evidence_gate(self, session, symbol, analysis=None):
            if getattr(analysis, "id", None) == 2:
                return False, "no evidence"
            return True, "ok"

    monkeypatch.setattr(mod, "RiskGate", _FakeGate)
    monkeypatch.setattr(mod, "is_quantitative_source", lambda s: s == "quant")
    monkeypatch.setattr(mod, "extract_quant_scorecard", lambda a: None if getattr(a, "id", None) == 2 else {"ok": 1})

    rows = [
        {"id": 1, "decision": "hold", "decision_source": "llm"},
        {
            "id": 2,
            "symbol": "EURUSD",
            "decision": "buy",
            "decision_source": "quant",
            "entry_price": 1.0,
            "stop_loss": 0.9,
            "take_profit": 1.05,
            "confidence": "bad",
        },
        {
            "id": 3,
            "symbol": "EURUSD",
            "decision": "sell",
            "decision_source": "llm",
            "entry_price": 1.0,
            "stop_loss": 1.1,
            "take_profit": 0.6,
            "confidence": 0.9,
        },
        {
            "id": 4,
            "symbol": "EURUSD",
            "decision": "buy",
            "decision_source": "quant",
            "entry_price": 1.0,
            "stop_loss": 0.9,
            "take_profit": 1.3,
            "confidence": 0.95,
        },
    ]
    report = await mod._evaluate(rows, {"trading": {"auto_execute_min_confidence": 0.6, "risk": {"min_rr_ratio": 1.5}}})
    assert report["not_actionable"] == 1
    assert report["passed"] == 2
    assert report["rejected"] == 1
    assert report["missing_quant_scorecard"] == 1
    mod._print_report(report)
    assert "EXECUTION FUNNEL" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_report_execution_funnel_main_and_guard(monkeypatch, tmp_path: Path, capsys) -> None:
    mod = _load_script(monkeypatch, "report_execution_funnel")
    json_path = tmp_path / "rows.json"
    json_path.write_text(json.dumps([{"decision": "hold"}]), encoding="utf-8")

    monkeypatch.setattr(mod, "_settings", lambda: {})
    # --source json without --path -> parser.error (SystemExit(2))
    monkeypatch.setattr(sys, "argv", ["report_execution_funnel.py", "--source", "json"])
    with pytest.raises(SystemExit) as exc_bad:
        await mod._main()
    assert exc_bad.value.code == 2

    # --source json --path ... --json
    monkeypatch.setattr(
        sys, "argv", ["report_execution_funnel.py", "--source", "json", "--path", str(json_path), "--json"]
    )
    assert await mod._main() == 0
    assert '"total_rows": 1' in capsys.readouterr().out

    # --source live (text output)
    monkeypatch.setattr(mod, "_load_live", lambda days: _async_val([]))
    monkeypatch.setattr(sys, "argv", ["report_execution_funnel.py", "--source", "live"])
    assert await mod._main() == 0
    assert "EXECUTION FUNNEL" in capsys.readouterr().out


def test_report_execution_funnel_main_guard(monkeypatch, tmp_path: Path, capsys) -> None:
    json_path = tmp_path / "rows.json"
    json_path.write_text(json.dumps([{"decision": "hold"}]), encoding="utf-8")
    monkeypatch.setattr("monika.core.config.settings.load_settings", lambda: {})
    src_dir = str(REPO_ROOT / "src")
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p != src_dir])
    monkeypatch.setattr(
        sys, "argv", ["report_execution_funnel.py", "--source", "json", "--path", str(json_path), "--json"]
    )
    with pytest.raises(SystemExit) as exc_main:
        runpy.run_path(str(SCRIPTS_DIR / "report_execution_funnel.py"), run_name="__main__")
    assert exc_main.value.code == 0
    assert '"total_rows": 1' in capsys.readouterr().out
