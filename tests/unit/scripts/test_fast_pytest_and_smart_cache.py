"""Tests for fast_pytest LPT sharding, ast_index, monika_fast_plugin, and Merkle smart_cache."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

from scripts import fast_pytest
from tests.support import ast_index, monika_fast_plugin, smart_cache


def _seed_mini_repo(root: Path) -> None:
    (root / "src" / "monika" / "pkg").mkdir(parents=True)
    (root / "tests" / "unit").mkdir(parents=True)
    (root / "tests" / "architecture").mkdir(parents=True)
    (root / "config").mkdir(parents=True)
    (root / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (root / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    (root / "config" / "settings.example.yaml").write_text("paper_trading:\n  enabled: true\n", encoding="utf-8")
    (root / "tests" / "conftest.py").write_text("# conftest\n", encoding="utf-8")
    (root / "src" / "monika" / "__init__.py").write_text("", encoding="utf-8")
    (root / "src" / "monika" / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (root / "src" / "monika" / "pkg" / "leaf.py").write_text("VAL = 1\n", encoding="utf-8")
    (root / "src" / "monika" / "pkg" / "mid.py").write_text(
        "from monika.pkg.leaf import VAL\ndef compute(): return VAL + 1\n", encoding="utf-8"
    )
    (root / "tests" / "unit" / "test_a.py").write_text(
        "from monika.pkg.mid import compute\ndef test_a(): assert compute() == 2\n", encoding="utf-8"
    )
    (root / "tests" / "unit" / "test_b.py").write_text("def test_b(): assert 1 == 1\n", encoding="utf-8")
    (root / "tests" / "architecture" / "test_arch.py").write_text("def test_arch(): assert True\n", encoding="utf-8")


def test_smart_cache_merkle_invalidation_and_fail_closed(tmp_path: Path) -> None:
    _seed_mini_repo(tmp_path)
    all_tests = ["tests/unit/test_a.py", "tests/unit/test_b.py", "tests/architecture/test_arch.py"]

    # 1. Missing cache forces cold fallback
    plan0 = smart_cache.plan_smart_run(tmp_path, all_tests)
    assert plan0.mode == "cold_fallback"
    assert plan0.to_run == tuple(all_tests)

    # 2. Record green baseline
    smart_cache.update_smart_cache(
        tmp_path,
        plan0.global_salt,
        {
            "tests/unit/test_a.py": {"duration_s": 0.1, "outcome": "passed", "deps": []},
            "tests/unit/test_b.py": {"duration_s": 0.1, "outcome": "passed", "deps": []},
            "tests/architecture/test_arch.py": {"duration_s": 0.1, "outcome": "passed", "deps": []},
        },
        full_cold_run=True,
    )

    # 3. Unchanged repo hits 100% cache
    plan1 = smart_cache.plan_smart_run(tmp_path, all_tests)
    assert plan1.mode == "smart"
    assert plan1.to_run == ()
    assert plan1.cached_count == 3

    # 4. Transitive leaf change invalidates test_a and sentinel test_arch, keeps test_b cached
    (tmp_path / "src" / "monika" / "pkg" / "leaf.py").write_text("VAL = 99\n", encoding="utf-8")
    plan2 = smart_cache.plan_smart_run(tmp_path, all_tests)
    assert plan2.mode == "smart"
    assert "tests/unit/test_a.py" in plan2.to_run
    assert "tests/architecture/test_arch.py" in plan2.to_run
    assert "tests/unit/test_b.py" not in plan2.to_run
    assert plan2.cached_count == 1

    # 5. Failed outcome is never cached on subsequent run
    smart_cache.update_smart_cache(
        tmp_path,
        plan2.global_salt,
        {"tests/unit/test_b.py": {"duration_s": 0.1, "outcome": "failed", "deps": []}},
        full_cold_run=False,
    )
    plan3 = smart_cache.plan_smart_run(tmp_path, all_tests)
    assert "tests/unit/test_b.py" in plan3.to_run

    # 6. Global salt mutation (conftest.py) triggers full cold fallback
    (tmp_path / "tests" / "conftest.py").write_text("# modified conftest\n", encoding="utf-8")
    plan4 = smart_cache.plan_smart_run(tmp_path, all_tests)
    assert plan4.mode == "cold_fallback"
    assert plan4.to_run == tuple(all_tests)

    # 7. Corrupt SQLite DB triggers fail-closed cold fallback
    db_path = tmp_path / smart_cache.CACHE_DB_REL
    db_path.write_bytes(b"not-a-sqlite-db")
    plan5 = smart_cache.plan_smart_run(tmp_path, all_tests)
    assert plan5.mode == "cold_fallback"


def test_smart_cache_durations_roundtrip(tmp_path: Path) -> None:
    smart_cache.save_file_durations(tmp_path, {"tests/unit/test_a.py": 1.25, "tests/unit/test_b.py": -5.0})
    loaded = smart_cache.load_file_durations(tmp_path)
    assert loaded == {"tests/unit/test_a.py": 1.25, "tests/unit/test_b.py": 0.0}
    (tmp_path / smart_cache.DURATIONS_REL).write_text("{corrupt", encoding="utf-8")
    assert smart_cache.load_file_durations(tmp_path) == {}


def test_fast_pytest_lpt_packing_and_worker_choice(tmp_path: Path) -> None:
    files = ["tests/t1.py", "tests/t2.py", "tests/t3.py", "tests/t4.py"]
    durations = {"tests/t1.py": 10.0, "tests/t2.py": 9.0, "tests/t3.py": 2.0, "tests/t4.py": 1.0}
    shards = fast_pytest.lpt_pack_shards(files, durations, 2, tmp_path)
    assert len(shards) == 2
    assert set(shards[0]) | set(shards[1]) == set(files)
    # Longest two files must land in distinct shards
    assert ("tests/t1.py" in shards[0]) != ("tests/t1.py" in shards[1]) or ("tests/t2.py" in shards[0]) != (
        "tests/t2.py" in shards[1]
    )
    assert ("tests/t1.py" in shards[0] and "tests/t2.py" in shards[1]) or (
        "tests/t2.py" in shards[0] and "tests/t1.py" in shards[1]
    )
    assert fast_pytest.choose_worker_count(16, 3) == 3
    assert fast_pytest.choose_worker_count(None, 1) == 1
    assert fast_pytest.lpt_pack_shards([], {}, 4, tmp_path) == []


def test_ast_index_manifest_invalidation(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(ast_index, "CACHE_DIR", tmp_path / "cache")
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    sample = src_dir / "mod.py"
    sample.write_text('import os\nX = os.getenv("FOO_BAR_ENV", "")\n', encoding="utf-8")

    found1 = ast_index.extract_src_env_vars_cached(src_dir)
    assert found1 == {"FOO_BAR_ENV"}
    # Warm hit
    found2 = ast_index.extract_src_env_vars_cached(src_dir)
    assert found2 == {"FOO_BAR_ENV"}
    # Invalidated on modification
    sample.write_text('import os\nX = os.getenv("BAZ_QUX_ENV", "")\n', encoding="utf-8")
    found3 = ast_index.extract_src_env_vars_cached(src_dir)
    assert found3 == {"BAZ_QUX_ENV"}


def test_monika_fast_plugin_reports_outcomes_and_deps(tmp_path: Path) -> None:
    report_path = tmp_path / "report.json"
    plugin = monika_fast_plugin._FastTelemetryPlugin(record_deps=False, report_path=str(report_path))
    plugin.pytest_collection_finish(None)
    plugin.pytest_runtest_protocol(SimpleNamespace(nodeid="tests/unit/test_x.py::test_one"), None)
    plugin.pytest_runtest_logreport(
        SimpleNamespace(
            nodeid="tests/unit/test_x.py::test_one",
            when="call",
            duration=0.25,
            passed=True,
            failed=False,
            skipped=False,
        )
    )
    plugin.pytest_runtest_logreport(
        SimpleNamespace(
            nodeid="tests/unit/test_y.py::test_two", when="call", duration=0.5, passed=False, failed=True, skipped=False
        )
    )
    plugin.pytest_runtest_logreport(
        SimpleNamespace(
            nodeid="tests/unit/test_z.py::test_three",
            when="setup",
            duration=0.01,
            passed=False,
            failed=False,
            skipped=True,
        )
    )
    plugin.pytest_sessionfinish(None, 1)

    payload = json.loads(report_path.read_text(encoding="utf-8"))
    assert payload["passed"] == 1
    assert payload["failed"] == 1
    assert payload["skipped"] == 1
    assert payload["files"]["tests/unit/test_x.py"]["outcome"] == "passed"
    assert payload["files"]["tests/unit/test_y.py"]["outcome"] == "failed"
    assert sqlite3.sqlite_version


def test_smart_cache_deselected_marker_and_content_manifest(tmp_path: Path) -> None:
    _seed_mini_repo(tmp_path)
    all_tests = ["tests/unit/test_a.py", "tests/unit/test_b.py", "tests/architecture/test_arch.py"]

    plan0 = smart_cache.plan_smart_run(tmp_path, all_tests, marker="not live")
    assert plan0.mode == "cold_fallback"
    smart_cache.update_smart_cache(
        tmp_path,
        plan0.global_salt,
        {
            "tests/unit/test_a.py": {"duration_s": 0.1, "outcome": "passed", "deps": []},
            "tests/unit/test_b.py": {"duration_s": 0.0, "outcome": "deselected", "deps": []},
            "tests/architecture/test_arch.py": {"duration_s": 0.1, "outcome": "passed", "deps": []},
        },
        full_cold_run=True,
        marker="not live",
    )

    # Matching marker caches deselected file cleanly
    plan_same = smart_cache.plan_smart_run(tmp_path, all_tests, marker="not live")
    assert plan_same.mode == "smart"
    assert plan_same.to_run == ()
    assert plan_same.cached_count == 3

    # Changing marker forces fail-closed cold fallback
    plan_marker = smart_cache.plan_smart_run(tmp_path, all_tests, marker="")
    assert plan_marker.mode == "cold_fallback"

    # Rewriting leaf.py with identical bytes (mtime bumped only) keeps sentinels cached
    leaf = tmp_path / "src" / "monika" / "pkg" / "leaf.py"
    leaf.write_text(leaf.read_text(encoding="utf-8"), encoding="utf-8")
    plan_touch = smart_cache.plan_smart_run(tmp_path, all_tests, marker="not live")
    assert plan_touch.mode == "smart"
    assert plan_touch.to_run == ()

    # Adding a brand-new module in src/monika invalidates sentinel test_arch but not unrelated test_b
    (tmp_path / "src" / "monika" / "pkg" / "brand_new.py").write_text("Z = 1\n", encoding="utf-8")
    plan_new = smart_cache.plan_smart_run(tmp_path, all_tests, marker="not live")
    assert plan_new.mode == "smart"
    assert "tests/architecture/test_arch.py" in plan_new.to_run
    assert "tests/unit/test_b.py" not in plan_new.to_run


def test_monika_fast_plugin_tracks_deselected_only_files(tmp_path: Path) -> None:
    report_path = tmp_path / "desel.json"
    plugin = monika_fast_plugin._FastTelemetryPlugin(record_deps=False, report_path=str(report_path))
    plugin.pytest_deselected(
        [
            SimpleNamespace(nodeid="tests/e2e/test_live_only.py::test_1"),
            SimpleNamespace(nodeid="tests/unit/test_mixed.py::test_live"),
        ]
    )
    plugin.pytest_runtest_logreport(
        SimpleNamespace(
            nodeid="tests/unit/test_mixed.py::test_offline",
            when="call",
            duration=0.1,
            passed=True,
            failed=False,
            skipped=False,
        )
    )
    plugin.pytest_sessionfinish(None, 0)
    payload = json.loads(report_path.read_text(encoding="utf-8"))
    assert payload["files"]["tests/e2e/test_live_only.py"]["outcome"] == "deselected"
    assert payload["files"]["tests/unit/test_mixed.py"]["outcome"] == "passed"


def test_sync_facade_patches_does_not_clobber_direct_submodule_patch(monkeypatch) -> None:
    import importlib

    judge_mod = importlib.import_module("monika.application.graph.nodes.debate.debate_judge_node")
    hlp_mod = importlib.import_module("monika.application.graph.nodes.debate.helpers")
    facade_mod = importlib.import_module("monika.application.graph.nodes.debate_node")

    orig_eval = facade_mod.evaluate_debate
    hlp_mod.sync_facade_patches()

    # Simulate Test A patching facade and calling sync_facade_patches, then exiting without re-syncing
    facade_patch = object()
    monkeypatch.setattr(facade_mod, "evaluate_debate", facade_patch)
    hlp_mod.sync_facade_patches()
    assert judge_mod.evaluate_debate is facade_patch
    monkeypatch.setattr(facade_mod, "evaluate_debate", orig_eval)

    # Simulate Test B directly patching debate_judge_node.evaluate_debate before sync_facade_patches runs
    direct_patch = object()
    monkeypatch.setattr(judge_mod, "evaluate_debate", direct_patch)
    hlp_mod.sync_facade_patches()
    assert judge_mod.evaluate_debate is direct_patch
