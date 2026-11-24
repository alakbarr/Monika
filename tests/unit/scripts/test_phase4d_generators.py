"""Phase 4D unit tests for artifact/doc/catalog generator scripts."""

from __future__ import annotations

import ast
import importlib
import io
import json
from pathlib import Path
import runpy
import subprocess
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


# ---------------------------------------------------------------------------
# 1. scripts/generate_benchmark_leaderboard.py
# ---------------------------------------------------------------------------


def test_generate_benchmark_leaderboard_all_branches(monkeypatch, tmp_path: Path, capsys) -> None:
    res_dir = tmp_path / "data" / "benchmark_results"
    res_dir.mkdir(parents=True)
    (res_dir / "benchmark_stage1_results.json").write_text(json.dumps({"results": [{"id": "m1"}]}), encoding="utf-8")
    (res_dir / "benchmark_stage2_results.json").write_text(json.dumps({"results": [{"id": "m1"}]}), encoding="utf-8")

    # Import with non-utf8 stdout whose reconfigure raises (covers lines 12-17)
    fake_stdout = SimpleNamespace(encoding="cp1252", reconfigure=lambda **kw: (_ for _ in ()).throw(RuntimeError("no")))
    monkeypatch.setattr(sys, "stdout", fake_stdout)
    mod = _load_script(monkeypatch, "generate_benchmark_leaderboard")

    # Import with non-utf8 stdout whose reconfigure succeeds
    reconfigured = []
    fake_stdout2 = SimpleNamespace(encoding="cp1252", reconfigure=lambda **kw: reconfigured.append(kw))
    fake_stderr2 = SimpleNamespace(encoding="cp1252", reconfigure=lambda **kw: reconfigured.append(kw))
    monkeypatch.setattr(sys, "stdout", fake_stdout2)
    monkeypatch.setattr(sys, "stderr", fake_stderr2)
    mod = importlib.reload(mod)
    assert len(reconfigured) == 2

    # Restore real stdout and test encoding=="utf-8" False branch + run main() against tmp_path
    monkeypatch.undo()
    monkeypatch.setattr(sys, "stdout", SimpleNamespace(encoding="utf-8", write=lambda s: None, flush=lambda: None))
    mod = _load_script(monkeypatch, "generate_benchmark_leaderboard")
    monkeypatch.undo()
    mod = _load_script(monkeypatch, "generate_benchmark_leaderboard")
    monkeypatch.setattr(mod, "REPO_ROOT", tmp_path)
    sample_lb = [
        {
            "rank": 1,
            "display_name": "M1",
            "composite_score": 95.0,
            "stage1_score": 90.0,
            "stage2_score": 98.0,
            "decision_s2": "buy",
            "total_latency_s": 1.2,
            "total_cost_usd": 0.01,
        },
        {
            "rank": 2,
            "display_name": "M2",
            "composite_score": 85.0,
            "stage1_score": 80.0,
            "stage2_score": 88.0,
            "decision_s2": "sell",
            "total_latency_s": 2.2,
            "total_cost_usd": 0.02,
        },
        {
            "rank": 3,
            "display_name": "M3",
            "composite_score": 75.0,
            "stage1_score": 70.0,
            "stage2_score": 78.0,
            "decision_s2": "hold",
            "total_latency_s": 3.2,
            "total_cost_usd": 0.03,
        },
        {
            "rank": 4,
            "display_name": "M4",
            "composite_score": 65.0,
            "stage1_score": 60.0,
            "stage2_score": 68.0,
            "decision_s2": "hold",
            "total_latency_s": 4.2,
            "total_cost_usd": 0.04,
        },
    ]
    monkeypatch.setattr(mod, "generate_leaderboard_data", lambda s1, s2: sample_lb)
    monkeypatch.setattr(mod, "generate_leaderboard_markdown", lambda lb: "# Leaderboard\n")
    mod.main()
    out = capsys.readouterr().out
    assert "#4" in out
    assert (res_dir / "benchmark_leaderboard.md").read_text(encoding="utf-8") == "# Leaderboard\n"


def test_generate_benchmark_leaderboard_main_guard(monkeypatch, tmp_path: Path, capsys) -> None:
    import monika.application.benchmark.report as rep

    res_dir = tmp_path / "data" / "benchmark_results"
    res_dir.mkdir(parents=True)
    (res_dir / "benchmark_stage1_results.json").write_text('{"results": []}', encoding="utf-8")
    (res_dir / "benchmark_stage2_results.json").write_text('{"results": []}', encoding="utf-8")

    monkeypatch.setattr(rep, "generate_leaderboard_data", lambda s1, s2: [])
    monkeypatch.setattr(rep, "generate_leaderboard_markdown", lambda lb: "# Empty\n")

    orig_open = open

    def redirect_open(file, *args, **kwargs):
        p = Path(file)
        if p.name in {
            "benchmark_stage1_results.json",
            "benchmark_stage2_results.json",
            "benchmark_leaderboard.json",
            "benchmark_leaderboard.md",
        }:
            return orig_open(res_dir / p.name, *args, **kwargs)
        return orig_open(file, *args, **kwargs)

    monkeypatch.setattr("builtins.open", redirect_open)
    runpy.run_path(str(SCRIPTS_DIR / "generate_benchmark_leaderboard.py"), run_name="__main__")
    assert "Leaderboard saved to:" in capsys.readouterr().out
    assert (res_dir / "benchmark_leaderboard.json").read_text(encoding="utf-8") == "[]"


# ---------------------------------------------------------------------------
# 2. scripts/generate_design_tokens.py
# ---------------------------------------------------------------------------


def _sample_tokens_payload() -> dict:
    group_obs = {
        "surface": {
            "0": {"$value": "#000000"},
            "1": {"$value": "#123"},
            "2": {"$value": "#202020"},
            "3": {"$value": "#ffffff"},
        },
        "border": {"subtle": {"$value": "#111111"}, "default": {"$value": "#222222"}, "strong": {"$value": "#333333"}},
        "text": {"primary": {"$value": "#f1f5f9"}, "secondary": {"$value": "#cbd5e1"}, "muted": {"$value": "#64748b"}},
        "accent": {"primary": {"$value": "#10b981"}, "muted": {"$value": "#064e3b"}},
        "status": {
            "profit": {"$value": "#10b981"},
            "profit_bg": {"$value": "#052e16"},
            "loss": {"$value": "#f43f5e"},
            "loss_bg": {"$value": "#4c0519"},
            "warn": {"$value": "#f59e0b"},
            "warn_bg": {"$value": "#451a03"},
            "info": {"$value": "#38bdf8"},
            "info_bg": {"$value": "#082f49"},
        },
        "ignored_non_dict": "skip",
        "ignored_nested": {"no_value": "skip"},
    }
    return {
        "color": {"obsidian": group_obs, "alabaster": group_obs, "high_contrast": group_obs},
        "spacing": {str(i): {"$value": f"{i * 4}px", "tui_cells": str(i)} for i in range(1, 7)},
        "radius": {k: {"$value": "2px"} for k in ("none", "xs", "sm", "md", "lg")},
        "motion": {
            "fast": {"$value": "100ms"},
            "normal": {"$value": "200ms"},
            "slow": {"$value": "400ms"},
            "easing": {"$value": "linear"},
        },
        "glyphs": {"ok": {"unicode": "✓", "ascii": "[OK]"}},
        "chapters": [{"id": "01", "title": "Overview"}],
    }


def test_generate_design_tokens_all_branches(monkeypatch, tmp_path: Path, capsys) -> None:
    mod = _load_script(monkeypatch, "generate_design_tokens")
    src = tmp_path / "tokens.json"
    css = tmp_path / "out" / "tokens.css"
    ts = tmp_path / "out" / "tokens.ts"
    tui = tmp_path / "out" / "tokens.py"

    monkeypatch.setattr(mod, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(mod, "TOKENS_SOURCE_PATH", src)
    monkeypatch.setattr(mod, "WEB_CSS_OUT", css)
    monkeypatch.setattr(mod, "WEB_TS_OUT", ts)
    monkeypatch.setattr(mod, "TUI_PY_OUT", tui)

    # Missing source file
    monkeypatch.setattr(sys, "argv", ["generate_design_tokens.py"])
    assert mod.main() == 1
    assert "Token source file missing" in capsys.readouterr().err

    # Write source and generate outputs
    src.write_text(json.dumps(_sample_tokens_payload()), encoding="utf-8")
    assert mod.main() == 0
    assert css.exists() and ts.exists() and tui.exists()

    # --check passes with 0 drift
    monkeypatch.setattr(sys, "argv", ["generate_design_tokens.py", "--check"])
    assert mod.main() == 0
    assert "0 drift" in capsys.readouterr().out

    # --check detects content drift and missing file
    css.write_text("drifted", encoding="utf-8")
    ts.unlink()
    assert mod.main() == 1
    assert "DRIFT DETECTED" in capsys.readouterr().err


def test_generate_design_tokens_main_guard(monkeypatch, tmp_path: Path, capsys) -> None:
    monkeypatch.setattr(sys, "argv", ["generate_design_tokens.py", "--check"])
    monkeypatch.setattr(Path, "exists", lambda self: False)
    with pytest.raises(SystemExit) as exc:
        runpy.run_path(str(SCRIPTS_DIR / "generate_design_tokens.py"), run_name="__main__")
    assert exc.value.code == 1
    assert "Token source file missing" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# 3. scripts/generate_model_quadrant.py
# ---------------------------------------------------------------------------


def test_generate_model_quadrant_all_branches(monkeypatch, tmp_path: Path, capsys) -> None:
    mod = _load_script(monkeypatch, "generate_model_quadrant")

    assert mod.clean_num("", 1.5) == 1.5
    assert mod.clean_num("invalid", 2.0) == 2.0
    assert mod.clean_num("$1.234,50") == pytest.approx(1234.5)

    # Missing both primary and fallback CSV
    fake_root = tmp_path / "repo"
    (fake_root / "scripts").mkdir(parents=True)
    monkeypatch.setattr(mod, "__file__", str(fake_root / "scripts" / "generate_model_quadrant.py"))
    mod.main()
    assert "Error: CSV file not found" in capsys.readouterr().out

    # Fallback fixture CSV path works
    fixture_dir = fake_root / "tests" / "fixtures" / "benchmark"
    fixture_dir.mkdir(parents=True)
    (fake_root / "data" / "benchmark_results").mkdir(parents=True)
    csv_file = fixture_dir / "model_all.csv"
    csv_file.write_text(
        "Provider,Model,Thinking Level,Estimate Cost per Task,Weightened Average,Cost Efficient,Estimate Token Output per Task,Input,Cache Input,Output,AA-Economics,AA-Strategy & Ops,AA-Finance & Accounting,AA-Agentic\n"
        "Google,Gemini,High,$0,12,85,5,10,0,500,$1,$0.1,$2,80,82,84,88\n".replace(
            "$0,12,85,5", '"$0,12","85,5"'
        ).replace(",10,0,", ',"10,0",'),
        encoding="utf-8",
    )
    mod.main()
    out_html = fake_root / "data" / "benchmark_results" / "model_quadrant_analysis.html"
    assert out_html.exists()
    assert "Gemini" in out_html.read_text(encoding="utf-8")

    # Primary data/benchmark_results/model_all.csv exists
    primary_csv = fake_root / "data" / "benchmark_results" / "model_all.csv"
    primary_csv.write_text(csv_file.read_text(encoding="utf-8"), encoding="utf-8")
    mod.main()
    assert out_html.exists()


def test_generate_model_quadrant_main_guard(monkeypatch, tmp_path: Path, capsys) -> None:
    out_html = tmp_path / "quadrant.html"
    orig_open = open

    def redirect_open(file, *args, **kwargs):
        if str(file).endswith("model_quadrant_analysis.html"):
            return orig_open(out_html, *args, **kwargs)
        return orig_open(file, *args, **kwargs)

    monkeypatch.setattr("builtins.open", redirect_open)
    runpy.run_path(str(SCRIPTS_DIR / "generate_model_quadrant.py"), run_name="__main__")
    assert out_html.exists()
    assert "Successfully generated quadrant visualization" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# 4. scripts/generate_ast_docs.py
# ---------------------------------------------------------------------------


def test_generate_ast_docs_all_branches(monkeypatch, tmp_path: Path, capsys) -> None:
    mod = _load_script(monkeypatch, "generate_ast_docs")
    root = tmp_path / "repo"
    src_monika = root / "src" / "monika"
    for sub in ("core", "custom", "ignored_dir"):
        (src_monika / sub).mkdir(parents=True)
    (root / "tests").mkdir()
    (root / ".git").mkdir()

    # Files for STRUCTURE.md and INDEX.md
    (root / "README.md").write_text("hi\n", encoding="utf-8")
    (root / "untracked.txt").write_text("skip\n", encoding="utf-8")
    (root / "tests" / "untracked.py").write_text("x = 1\n", encoding="utf-8")
    (root / "tests" / "test_ok.py").write_text("assert True\n", encoding="utf-8")
    (root / "tests" / "pic.png").write_bytes(b"PNG")
    (src_monika / "core" / "__init__.py").write_text("", encoding="utf-8")
    (src_monika / "core" / "AGENTS.md").write_text("skip", encoding="utf-8")
    (src_monika / "core" / "settings.py").write_text("X = 1\n", encoding="utf-8")
    (src_monika / "ignored_dir" / "x.py").write_text("X = 1\n", encoding="utf-8")
    (src_monika / "core" / "funcs_only.py").write_text("def only_fn():\n    pass\n", encoding="utf-8")
    (src_monika / "core" / "broken.py").write_text("def broken(:\n", encoding="utf-8")
    (src_monika / "core" / "sample.py").write_text(
        '"""Sample module.\nSecond line."""\n\n'
        "class _Hidden:\n    pass\n\n"
        "class Public(Base):\n"
        '    """Public cls."""\n'
        "    def __init__(self, a: int, b, c: str, d: bool) -> None:\n"
        '        """Init doc."""\n'
        "    def _priv(self):\n        pass\n"
        "    async def run(cls, x: int):\n        pass\n\n"
        "def _priv_fn():\n    pass\n\n"
        "async def pub_fn(a: int, b: int, c: int, d: int) -> str:\n"
        '    """Pub fn."""\n'
        "    return 'ok'\n\n"
        "def nodoc_fn():\n    pass\n",
        encoding="utf-8",
    )
    (src_monika / "custom" / "extra.py").write_text("class Plain:\n    def m(self):\n        pass\n", encoding="utf-8")

    monkeypatch.setattr(mod, "ROOT_DIR", root)
    monkeypatch.setattr(mod, "SRC_DIR", src_monika)
    monkeypatch.setattr(mod, "INDEX_PATH", root / "INDEX.md")
    monkeypatch.setattr(mod, "STRUCTURE_PATH", root / "STRUCTURE.md")
    monkeypatch.setattr(mod, "IGNORED_DIRS", mod.IGNORED_DIRS | {"ignored_dir"})
    monkeypatch.setattr(mod, "IGNORED_FILES", mod.IGNORED_FILES | {"settings.py"})
    monkeypatch.setattr(mod.generate_index_content, "__defaults__", (root,))

    # Test format_type_annotation failure
    assert mod.format_type_annotation(None) is None
    orig_unparse = ast.unparse
    monkeypatch.setattr(
        ast,
        "unparse",
        lambda n: (
            (_ for _ in ()).throw(ValueError("bad")) if isinstance(n, ast.Name) and n.id == "Bad" else orig_unparse(n)
        ),
    )
    fn_tree = ast.parse("def f(x: Bad): pass").body[0]
    assert mod.parse_function(fn_tree).args == ["x"]
    monkeypatch.setattr(ast, "unparse", orig_unparse)

    # Branch 1: git ls-files succeeds
    tracked_list = [
        "README.md",
        "tests/test_ok.py",
        "tests/pic.png",
        "src/monika/core/__init__.py",
        "src/monika/core/AGENTS.md",
        "src/monika/core/settings.py",
        "src/monika/core/funcs_only.py",
        "src/monika/core/broken.py",
        "src/monika/core/sample.py",
        "src/monika/custom/extra.py",
        "src/monika/ignored_dir/x.py",
    ]
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(stdout="\n".join(tracked_list) + "\n"),
    )
    # --check when INDEX.md and STRUCTURE.md do not exist
    monkeypatch.setattr(sys, "argv", ["generate_ast_docs.py", "--check"])
    assert mod.main() == 1
    assert "does not exist" in capsys.readouterr().out

    # Generate files
    monkeypatch.setattr(sys, "argv", ["generate_ast_docs.py"])
    assert mod.main() == 0
    assert (root / "INDEX.md").exists() and (root / "STRUCTURE.md").exists()

    # --check passes
    monkeypatch.setattr(sys, "argv", ["generate_ast_docs.py", "--check"])
    assert mod.main() == 0
    assert "100% in sync" in capsys.readouterr().out

    # --check detects drift in both files
    (root / "STRUCTURE.md").write_text("stale", encoding="utf-8")
    (root / "INDEX.md").write_text("stale", encoding="utf-8")
    assert mod.main() == 1
    assert "DRIFT DETECTED" in capsys.readouterr().out

    # Branch 2: git ls-files fails (fallback walk) + PermissionError inside walk_dir + non-tracked PNG
    (root / "ignore.png").write_bytes(b"PNG")
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("no git")))
    idx_fallback = mod.generate_index_content(root)
    assert "sample.py" in idx_fallback
    orig_iterdir = Path.iterdir

    def perm_iterdir(self: Path):
        if self.name == "tests":
            raise PermissionError("denied")
        return orig_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", perm_iterdir)
    tree_txt = mod.generate_structure_tree(root)
    assert "README.md" in tree_txt


def test_generate_ast_docs_main_guard(monkeypatch, capsys) -> None:
    monkeypatch.setattr(sys, "argv", ["generate_ast_docs.py", "--check"])
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout="README.md\n"))
    monkeypatch.setattr(Path, "exists", lambda self: False)
    with pytest.raises(SystemExit) as exc:
        runpy.run_path(str(SCRIPTS_DIR / "generate_ast_docs.py"), run_name="__main__")
    assert exc.value.code == 1
    assert "DRIFT DETECTED" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# 5. scripts/compile_alphas_to_catalog.py
# ---------------------------------------------------------------------------


def test_compile_alphas_to_catalog_all_branches(monkeypatch, tmp_path: Path) -> None:
    mod = _load_script(monkeypatch, "compile_alphas_to_catalog")
    assert mod.map_category(None) == "momentum"
    assert mod.map_category(["reversal"]) == "mean_reversion"
    assert mod.map_category(["unknown_tag"]) == "momentum"

    factors_dir = tmp_path / "factors"
    synth_dir = tmp_path / "synthesized"
    catalog_dir = tmp_path / "data" / "alpha_catalog"
    monkeypatch.setattr(mod, "ROOT_DIR", tmp_path)
    monkeypatch.setattr(mod, "FACTORS_DIR", factors_dir)
    monkeypatch.setattr(mod, "SYNTHESIZED_DIR", synth_dir)
    monkeypatch.setattr(mod, "CATALOG_DIR", catalog_dir)

    # First run when factors_dir and synth_dir do not exist
    mod.compile_catalogs()
    assert json.loads((catalog_dir / "factors.json").read_text(encoding="utf-8"))["total_count"] == 0

    # Populate factors & synthesized strategies covering all AST edge cases
    fam = factors_dir / "momentum_fam"
    fam.mkdir(parents=True)
    (fam / "__init__.py").write_text("", encoding="utf-8")
    (fam / "broken.py").write_text("def (\n", encoding="utf-8")
    (fam / "empty.py").write_text("x = 1\n", encoding="utf-8")
    (fam / "bad_meta.py").write_text("__alpha_meta__ = dict(a=1)\nother = 2\ndef helper(): pass\n", encoding="utf-8")
    (fam / "valid.py").write_text(
        '__alpha_meta__ = {"id": "a1", "theme": ["trend"], "min_warmup_bars": 10}\n'
        "def compute(df):\n    return df['close']\n",
        encoding="utf-8",
    )

    synth_dir.mkdir(parents=True)
    (synth_dir / "__init__.py").write_text("", encoding="utf-8")
    (synth_dir / "broken_s.py").write_text("class (\n", encoding="utf-8")
    (synth_dir / "valid_s.py").write_text(
        "TOP_CONST = 1\n"
        "class StratA:\n"
        '    strategy_id: str = "strat_a"\n'
        '    applicable_symbols = ["EURUSD"]\n'
        "    other_attr = something()\n"
        "    obj.attr = 1\n"
        "    def __init__(self, safe_settings):\n"
        "        super().__init__()\n"
        "        self.plain = 1\n"
        '        self.one = int("5")\n'
        "        self.two = int(helper(1))\n"
        '        self.lookback = int(safe_settings.get("lb", 24))\n'
        "        self.dyn = int(safe_settings.get('d', unknown_var))\n"
        "        local_var = 1\n"
        "    def evaluate(self):\n        pass\n",
        encoding="utf-8",
    )
    (synth_dir / "scalar_sym.py").write_text(
        'class StratB:\n    applicable_symbols = "XAUUSD"\n',
        encoding="utf-8",
    )
    (synth_dir / "bad_sym.py").write_text(
        "class StratC:\n    applicable_symbols = bad_call()\n",
        encoding="utf-8",
    )

    mod.compile_catalogs()
    factors_data = json.loads((catalog_dir / "factors.json").read_text(encoding="utf-8"))
    strat_data = json.loads((catalog_dir / "synthesized_strategies.json").read_text(encoding="utf-8"))
    assert factors_data["total_count"] == 1
    assert strat_data["total_count"] == 3
    assert strat_data["strategies"]["strat_a"]["parameters"]["lookback"] == 24
    assert strat_data["strategies"]["scalar_sym"]["applicable_symbols"] == ["XAUUSD"]


def test_compile_alphas_main_guard(monkeypatch, tmp_path: Path) -> None:
    orig_write = Path.write_text
    orig_mkdir = Path.mkdir
    written: list[str] = []

    def safe_mkdir(self: Path, *args, **kwargs):
        if "alpha_catalog" in str(self) or "catalog" in str(self):
            return None
        return orig_mkdir(self, *args, **kwargs)

    def safe_write(self: Path, data: str, *args, **kwargs):
        if self.name in {"factors.json", "synthesized_strategies.json"}:
            written.append(self.name)
            return len(data)
        return orig_write(self, data, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", safe_mkdir)
    monkeypatch.setattr(Path, "write_text", safe_write)
    monkeypatch.setattr(Path, "rglob", lambda self, pat: [])
    runpy.run_path(str(SCRIPTS_DIR / "compile_alphas_to_catalog.py"), run_name="__main__")
    assert set(written) == {"factors.json", "synthesized_strategies.json"}
