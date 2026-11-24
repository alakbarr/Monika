"""Full-coverage unit tests for application/governance/run_manifest.py."""

from __future__ import annotations

import importlib
import importlib.metadata
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from monika.application.governance import RunManifest, RunManifestGenerator
from monika.application.governance import run_manifest as rm_mod
from monika.application.governance.run_manifest import register_strategy_names_provider


def test_run_manifest_full_coverage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # 1. _get_git_commit: success, non-zero returncode, exception
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout="deadbeef\n"))
    assert RunManifestGenerator._get_git_commit() == "deadbeef"

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=1, stdout=""))
    assert RunManifestGenerator._get_git_commit() is None

    def _boom_run(*a, **k):
        raise OSError("no git")

    monkeypatch.setattr(subprocess, "run", _boom_run)
    assert RunManifestGenerator._get_git_commit() is None

    # 2. _get_dependency_versions: metadata hit, __version__ fallback, not_installed fallback
    orig_meta = importlib.metadata.version
    orig_import = importlib.import_module

    def _fake_meta_version(dist_name: str) -> str:
        if dist_name == "MetaTrader5":
            raise importlib.metadata.PackageNotFoundError(dist_name)
        if dist_name == "PyYAML":
            raise importlib.metadata.PackageNotFoundError(dist_name)
        return orig_meta(dist_name)

    def _fake_import_mod(name: str, package=None):
        if name == "MetaTrader5":
            return SimpleNamespace(__version__="5.0.1")
        if name == "yaml":
            raise ImportError("no yaml")
        return orig_import(name, package)

    monkeypatch.setattr(importlib.metadata, "version", _fake_meta_version)
    monkeypatch.setattr(importlib, "import_module", _fake_import_mod)
    deps = RunManifestGenerator._get_dependency_versions()
    assert deps["MetaTrader5"] == "5.0.1" and deps["yaml"] == "not_installed"

    # 3. _get_registered_strategies: unset, callable success, callable exception
    orig_provider = rm_mod._strategy_names_provider
    try:
        rm_mod._strategy_names_provider = None
        assert RunManifestGenerator._get_registered_strategies() == []

        register_strategy_names_provider(lambda: ["z_strat", "a_strat"])
        assert RunManifestGenerator._get_registered_strategies() == ["a_strat", "z_strat"]

        register_strategy_names_provider(lambda: (_ for _ in ()).throw(RuntimeError("err")))
        assert RunManifestGenerator._get_registered_strategies() == []

        # 4. _get_active_skills: present dir with .md, SKILL.md, .py, __init__.py, .hidden; missing dir; exception
        skills_dir = tmp_path / "skills"
        (skills_dir / "nested").mkdir(parents=True)
        (skills_dir / "alpha.md").write_text("x", encoding="utf-8")
        (skills_dir / ".hidden.md").write_text("x", encoding="utf-8")
        (skills_dir / "nested" / "SKILL.md").write_text("x", encoding="utf-8")
        (skills_dir / "helper.py").write_text("x", encoding="utf-8")
        (skills_dir / "__init__.py").write_text("x", encoding="utf-8")
        (skills_dir / ".hidden.py").write_text("x", encoding="utf-8")

        monkeypatch.setattr("monika.core.paths.get_skills_dir", lambda: skills_dir)
        active = RunManifestGenerator._get_active_skills()
        assert active == ["alpha", "helper", "nested"]

        monkeypatch.setattr("monika.core.paths.get_skills_dir", lambda: tmp_path / "missing_skills")
        assert RunManifestGenerator._get_active_skills() == []

        monkeypatch.setattr(
            "monika.core.paths.get_skills_dir",
            lambda: (_ for _ in ()).throw(RuntimeError("paths err")),
        )
        assert RunManifestGenerator._get_active_skills() == []

        # 5. generate (with/without settings, explicit strategy_names) & save_manifest (explicit & default DATA_DIR)
        m1 = RunManifestGenerator.generate(
            system_prompt="sys",
            extra_metadata={"tag": "t1"},
            settings={"paper_trading": {"enabled": False}, "trading": {"symbols": ["EURUSD"]}},
            strategy_names=["s2", "s1"],
        )
        assert isinstance(m1, RunManifest)
        assert m1.registered_strategies == ["s1", "s2"] and m1.metadata["paper_trading"] is False

        m2 = RunManifestGenerator.generate(system_prompt="sys2")
        assert m2.registered_strategies == []

        out_explicit = RunManifestGenerator.save_manifest(m1, directory=tmp_path / "out_dir")
        assert out_explicit.is_file() and m1.manifest_id[:16] in out_explicit.name

        monkeypatch.setattr("monika.core.paths.DATA_DIR", tmp_path / "data_dir")
        out_default = RunManifestGenerator.save_manifest(m2)
        assert out_default.is_file() and (tmp_path / "data_dir" / "manifests").is_dir()
    finally:
        rm_mod._strategy_names_provider = orig_provider
