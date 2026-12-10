"""Portability tests for MONIKA_HOME, packaged runtime, seed configs, and programmatic Alembic."""

from __future__ import annotations

from contextlib import ExitStack
import importlib
import json
import os
import runpy
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from monika.core import paths as core_paths


def _reset_monika_path_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "MONIKA_HOME",
        "MONIKA_DATA_DIR",
        "MONIKA_LOGS_DIR",
        "MONIKA_CONFIG_DIR",
        "MONIKA_RUNTIME_DATA_DIR",
        "MONIKA_PACKAGED",
        "MONIKA_CONFIG_SEED_DIR",
        "MONIKA_TIER",
        "DATABASE_URL",
    ):
        monkeypatch.delenv(key, raising=False)


def test_monika_home_and_packaged_paths_from_foreign_cwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _reset_monika_path_env(monkeypatch)
    foreign_cwd = tmp_path / "foreign_cwd"
    foreign_cwd.mkdir()
    monkeypatch.chdir(foreign_cwd)

    mhome = tmp_path / "isolated_monika_home"
    monkeypatch.setenv("MONIKA_HOME", str(mhome))
    monkeypatch.setenv("MONIKA_PACKAGED", "1")

    assert core_paths.is_packaged_runtime() is True
    assert core_paths.get_base_dir() == mhome.resolve()
    assert core_paths.get_data_dir() == (mhome / "data").resolve()
    assert core_paths.get_logs_dir() == (mhome / "logs").resolve()
    assert core_paths.get_config_dir() == (mhome / "config").resolve()
    assert core_paths.get_profiles_dir() == (mhome / "profiles").resolve()
    assert core_paths.get_subagent_logs_dir() == (mhome / "logs" / "subagents").resolve()
    assert core_paths.get_skills_dir() == (mhome / "skills").resolve()
    assert core_paths.get_builtin_skills_dir() == (mhome / "skills").resolve()
    assert core_paths.get_monika_env_file() == (mhome / ".env").resolve()
    assert core_paths.get_tier_marker_path() == (mhome / ".monika_tier").resolve()
    assert core_paths.get_quarantine_dir() == (mhome / "data" / "quarantine").resolve()
    assert core_paths.get_node_identity_path() == (mhome / "data" / "node_identity.json").resolve()
    assert core_paths.get_backups_dir() == (mhome / "backups").resolve()
    assert core_paths.get_alembic_migrations_dir().is_dir()

    # Packaged via sys.frozen
    monkeypatch.delenv("MONIKA_PACKAGED", raising=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert core_paths.is_packaged_runtime() is True
    monkeypatch.delattr(sys, "frozen", raising=False)

    # Seed dir resolution: env override -> packaged config_seed -> repo config
    override_seed = tmp_path / "seed_override"
    override_seed.mkdir()
    monkeypatch.setenv("MONIKA_CONFIG_SEED_DIR", str(override_seed))
    assert core_paths.get_config_seed_dir() == override_seed.resolve()
    monkeypatch.delenv("MONIKA_CONFIG_SEED_DIR", raising=False)

    pkg_root = tmp_path / "fake_pkg"
    (pkg_root / "config_seed").mkdir(parents=True)
    monkeypatch.setattr(core_paths, "PACKAGE_ROOT", pkg_root)
    assert core_paths.get_config_seed_dir() == (pkg_root / "config_seed").resolve()

    monkeypatch.setattr(core_paths, "PACKAGE_ROOT", tmp_path / "no_pkg_seed")
    assert core_paths.get_config_seed_dir() == (core_paths.get_repo_root() / "config").resolve()

    # Packaged runtime without MONIKA_HOME resolves base_dir to platform default MONIKA_HOME
    monkeypatch.delenv("MONIKA_HOME", raising=False)
    monkeypatch.setenv("MONIKA_PACKAGED", "1")
    assert core_paths.get_base_dir() == core_paths.get_default_monika_home().resolve()

    # atomic_write_text with fsync=False & resolve_models_catalog_path branches & get_models_seed_path repo fallback
    monkeypatch.setenv("MONIKA_HOME", str(mhome))
    target_nofsync = tmp_path / "nofsync.txt"
    core_paths.atomic_write_text(target_nofsync, "hello", fsync=False)
    assert target_nofsync.read_text(encoding="utf-8") == "hello"

    empty_seed = tmp_path / "empty_seed"
    empty_seed.mkdir()
    monkeypatch.setenv("MONIKA_CONFIG_SEED_DIR", str(empty_seed))
    assert core_paths.get_models_seed_path() == (core_paths.get_repo_root() / "config" / "models.seed.yaml").resolve()

    prof_dir = core_paths.get_profiles_dir()
    (prof_dir / "alpha").mkdir(parents=True)
    (prof_dir / "alpha" / "models.yaml").write_text("schema_version: 1\n", encoding="utf-8")
    marker = prof_dir / "active_profile"
    marker.write_text("default", encoding="utf-8")
    assert core_paths.resolve_models_catalog_path() == (mhome / "config" / "models.yaml").resolve()
    (prof_dir / "beta_empty").mkdir(parents=True)
    marker.write_text("beta_empty", encoding="utf-8")
    assert core_paths.resolve_models_catalog_path() == (mhome / "config" / "models.yaml").resolve()
    marker.write_text("alpha", encoding="utf-8")
    assert core_paths.resolve_models_catalog_path() == (prof_dir / "alpha" / "models.yaml").resolve()
    with monkeypatch.context() as mp:
        mp.setattr(Path, "read_text", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("denied")))
        assert core_paths.resolve_models_catalog_path() == (mhome / "config" / "models.yaml").resolve()

    # load_curated_equity_universe_file when non-isolated and MONIKA_CONFIG_DIR unset
    _reset_monika_path_env(monkeypatch)
    core_paths.load_curated_equity_universe_file.cache_clear()
    try:
        ex_repo, _ca_repo = core_paths.load_curated_equity_universe_file()
        assert len(ex_repo) > 0
    finally:
        core_paths.load_curated_equity_universe_file.cache_clear()


def test_seed_monika_home_configs_idempotent_and_safe(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _reset_monika_path_env(monkeypatch)
    # Dev mode without MONIKA_HOME/MONIKA_CONFIG_DIR returns no-op to protect tracked config/
    assert core_paths.seed_monika_home_configs() == []

    seed_src = tmp_path / "seed_src"
    seed_src.mkdir()
    for rel in core_paths.CANONICAL_CONFIG_SEEDS:
        f = seed_src / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        content = (
            '{"symbols": [{"symbol": "AAPL", "canonical": "AAPL"}]}'
            if rel.endswith(".json")
            else "paper_trading:\n  enabled: true\n"
        )
        f.write_text(content, encoding="utf-8")

    mhome = tmp_path / "home"
    monkeypatch.setenv("MONIKA_HOME", str(mhome))
    monkeypatch.setenv("MONIKA_CONFIG_SEED_DIR", str(seed_src))

    seeded_first = core_paths.seed_monika_home_configs()
    assert len(seeded_first) == len(core_paths.CANONICAL_CONFIG_SEEDS) + 1
    assert "settings.yaml" in seeded_first

    # User edits settings.yaml; second call must not overwrite it
    user_settings = core_paths.get_config_dir() / "settings.yaml"
    user_settings.write_text("custom_user: true\n", encoding="utf-8")
    assert core_paths.seed_monika_home_configs() == []
    assert user_settings.read_text(encoding="utf-8") == "custom_user: true\n"

    # Same src & dst or missing src is safe no-op
    assert core_paths.seed_monika_home_configs(target_config_dir=seed_src, seed_dir=seed_src) == []
    assert core_paths.seed_monika_home_configs(target_config_dir=tmp_path / "x", seed_dir=tmp_path / "missing") == []


def test_config_env_atomic_and_models_paths_isolated(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from monika.core.config.atomic_writer import AtomicConfigWriter
    from monika.core.config.env_file_manager import EnvFileManager
    from monika.core.config import settings as settings_mod

    _reset_monika_path_env(monkeypatch)
    foreign_cwd = tmp_path / "cwd"
    foreign_cwd.mkdir()
    monkeypatch.chdir(foreign_cwd)
    # Plant trap CWD files that isolated mode MUST ignore
    (foreign_cwd / "config").mkdir()
    (foreign_cwd / "config" / "settings.yaml").write_text("trap: true\n", encoding="utf-8")
    (foreign_cwd / ".monika_tier").write_text("full", encoding="utf-8")

    mhome = tmp_path / "mhome"
    seed_dir = tmp_path / "seed_dir"
    seed_dir.mkdir()
    (seed_dir / "settings.example.yaml").write_text("paper_trading:\n  enabled: true\n", encoding="utf-8")
    (seed_dir / "models.seed.yaml").write_text("schema_version: 1\n", encoding="utf-8")
    (seed_dir / "universes").mkdir()
    (seed_dir / "universes" / "us_equities_303.json").write_text(
        json.dumps({"symbols": [{"symbol": "MSFT", "canonical": "MSFT"}]}),
        encoding="utf-8",
    )
    monkeypatch.setenv("MONIKA_HOME", str(mhome))
    monkeypatch.setenv("MONIKA_CONFIG_SEED_DIR", str(seed_dir))

    assert EnvFileManager.get_default_env_path() == str((mhome / ".env").resolve())
    assert EnvFileManager.get_active_env_path() == str((mhome / ".env").resolve())

    # AtomicConfigWriter relative path anchors to MONIKA_HOME
    writer = AtomicConfigWriter("custom/cfg.yaml")
    resolved_target = getattr(writer, "_resolve_target_path")()
    assert str(resolved_target).startswith(str(mhome.resolve()))

    # resolve_config_path uses seed_example in isolated mode when MONIKA_HOME/config is empty
    assert settings_mod.resolve_config_path() == str((seed_dir / "settings.example.yaml").resolve())
    assert core_paths.resolve_config_path("settings.example.yaml") == (seed_dir / "settings.example.yaml").resolve()
    assert core_paths.get_models_seed_path() == (seed_dir / "models.seed.yaml").resolve()
    assert core_paths.resolve_models_catalog_path() == (mhome / "config" / "models.yaml").resolve()

    core_paths.load_curated_equity_universe_file.cache_clear()
    try:
        ex, ca = core_paths.load_curated_equity_universe_file()
        assert "MSFT" in ex
        assert "MSFT" in ca
    finally:
        core_paths.load_curated_equity_universe_file.cache_clear()

    # Tier marker inside MONIKA_HOME takes priority over CWD trap
    (mhome / ".monika_tier").write_text("trial", encoding="utf-8")
    assert settings_mod.get_installation_tier() == "trial"


def test_programmatic_alembic_runner_and_doctor_from_foreign_cwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from monika.application.diagnostics._doctor_db_probes import check_database_url_and_offline_integrity
    from monika.application.diagnostics.doctor import SystemDoctor
    from monika.infrastructure.database import alembic_runner

    _reset_monika_path_env(monkeypatch)
    foreign_cwd = tmp_path / "foreign_alembic_cwd"
    foreign_cwd.mkdir()
    monkeypatch.chdir(foreign_cwd)
    monkeypatch.setenv("MONIKA_HOME", str(tmp_path / "mhome"))
    monkeypatch.setenv("MONIKA_PACKAGED", "1")

    head = alembic_runner.get_alembic_script_head()
    assert isinstance(head, str) and len(head) > 0

    sqlite_db = tmp_path / "migrated.db"
    ok, msg = alembic_runner.run_alembic_upgrade_sync(target_url=f"sqlite:///{sqlite_db.as_posix()}")
    assert ok is True, msg
    assert "migrated:" in msg

    conn = sqlite3.connect(str(sqlite_db))
    try:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert {"alembic_version", "orders", "positions", "system_config"}.issubset(tables)
    finally:
        conn.close()

    # Doctor offline probe uses programmatic alembic in packaged mode without alembic.ini
    (tmp_path / "mhome" / "logs").mkdir(parents=True, exist_ok=True)
    (tmp_path / "mhome" / "logs" / "trading_agent.pid").write_text("999999", encoding="utf-8")
    doc = SystemDoctor(fix=False, live_probes=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://localhost:5432/monika")
    check_database_url_and_offline_integrity(doc)
    assert any(d.name == "Alembic-Head" and d.status == "OK" for d in doc.diagnostics)

    doc.check_runtime_environment()
    assert any(d.name == "DataDir-Writable" for d in doc.diagnostics)

    # Missing migrations dir triggers fail-closed WARN / False
    monkeypatch.setattr(alembic_runner, "get_alembic_migrations_dir", lambda: tmp_path / "missing_mig")
    ok_fail, err_msg = alembic_runner.run_alembic_upgrade_sync(target_url=f"sqlite:///{sqlite_db.as_posix()}")
    assert ok_fail is False
    assert "missing_mig" in err_msg

    monkeypatch.setattr(core_paths, "get_alembic_migrations_dir", lambda: tmp_path / "missing_mig")
    doc_warn = SystemDoctor(fix=False, live_probes=False)
    check_database_url_and_offline_integrity(doc_warn)
    assert any(d.name == "Alembic-Head" and d.status == "WARN" for d in doc_warn.diagnostics)


def test_ffi_loader_and_path_leak_modules_respect_monika_home(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from monika.application.analysis.strategies import connors_rsi2_equity as rsi2_mod
    from monika.application.analysis.strategies import evidence_store as ev_mod
    from monika.application.services import pairing_service as pair_mod
    from monika.core.native import _ffi_loader as ffi_mod
    from monika.infrastructure.database import db as db_mod

    _reset_monika_path_env(monkeypatch)
    mhome = tmp_path / "app_home"
    monkeypatch.setenv("MONIKA_HOME", str(mhome))
    monkeypatch.setenv("MONIKA_PACKAGED", "1")
    monkeypatch.setenv("MONIKA_DISABLE_RUST_BUILD", "1")

    # _ffi_loader respects packaged sibling shared library
    fake_mod_dir = tmp_path / "fake_native"
    fake_mod_dir.mkdir()
    lib_name = (
        "monika_core_rs.dll"
        if sys.platform.startswith("win")
        else ("libmonika_core_rs.dylib" if sys.platform.startswith("darwin") else "libmonika_core_rs.so")
    )
    fake_lib = fake_mod_dir / lib_name
    fake_lib.write_bytes(b"stub")
    monkeypatch.setattr(ffi_mod, "__file__", str(fake_mod_dir / "_ffi_loader.py"))
    assert ffi_mod._get_shared_lib_path() == fake_lib

    # db.get_database_url / get_tier under isolated runtime (outside test-suite detection)
    monkeypatch.setattr(db_mod, "is_running_under_test_suite", lambda: False)
    monkeypatch.setattr("monika.core.config.settings.load_settings", lambda: {})
    assert str((mhome / "data" / "monika.db").resolve().as_posix()) in db_mod.get_database_url()

    (mhome / ".monika_tier").write_text("full", encoding="utf-8")
    monkeypatch.setattr(
        "monika.core.config.settings.get_installation_tier", lambda: (_ for _ in ()).throw(RuntimeError("fallback"))
    )
    assert db_mod.get_tier() == "full"

    # PairingManager default store anchors inside MONIKA_HOME/data
    pm = pair_mod.PairingManager()
    assert str(Path(pm.store_path).resolve()).startswith(str((mhome / "data").resolve()))

    # StrategyEvidenceStore default anchors inside MONIKA_HOME/data
    store = ev_mod.StrategyEvidenceStore()
    assert str(store.file_path.resolve()).startswith(str((mhome / "data").resolve()))

    # connors_rsi2_equity loads from config seed dir when config dir has no universe file
    seed_dir = tmp_path / "uni_seed"
    (seed_dir / "universes").mkdir(parents=True)
    (seed_dir / "universes" / "us_equities_303.json").write_text(
        json.dumps({"symbols": [{"symbol": "NVDA", "canonical": "NVDA"}]}),
        encoding="utf-8",
    )
    monkeypatch.setenv("MONIKA_CONFIG_SEED_DIR", str(seed_dir))
    rsi2_mod._load_equity_universe_symbols.cache_clear()
    try:
        syms = rsi2_mod._load_equity_universe_symbols()
        assert "NVDA" in syms
        empty_seed = tmp_path / "empty_seed"
        empty_seed.mkdir()
        monkeypatch.setattr(core_paths, "REPO_ROOT", empty_seed)
        monkeypatch.setenv("MONIKA_CONFIG_SEED_DIR", str(empty_seed))
        rsi2_mod._load_equity_universe_symbols.cache_clear()
        assert rsi2_mod._load_equity_universe_symbols() == set()
    finally:
        rsi2_mod._load_equity_universe_symbols.cache_clear()

    # Reload db module under MONIKA_HOME to exercise isolated .env discovery branch
    (mhome / ".env").write_text("# isolated\n", encoding="utf-8")
    import monika.core.paths as paths_pkg

    _ = paths_pkg
    try:
        importlib.reload(db_mod)
    finally:
        _reset_monika_path_env(monkeypatch)
        importlib.reload(db_mod)


@pytest.mark.asyncio
async def test_execution_handlers_and_cli_main_packaged_sys_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from monika.application.analysis.tools.handlers.execution_handlers import handle_compile_mql5_ea

    fake_pkg = tmp_path / "pkg"
    ea_dir = fake_pkg / "infrastructure" / "brokers" / "ea_bridge"
    ea_dir.mkdir(parents=True)
    (ea_dir / "AIAgent_EA.mq5").write_text("// stub", encoding="utf-8")
    monkeypatch.setenv("MONIKA_PACKAGED", "1")
    monkeypatch.setattr(core_paths, "PACKAGE_ROOT", fake_pkg)
    monkeypatch.setattr("shutil.which", lambda _cmd: None)
    monkeypatch.setattr(Path, "exists", lambda self: str(self).endswith("AIAgent_EA.mq5"))
    res = await handle_compile_mql5_ea({})
    assert res["status"] in ("unavailable", "error")

    # Verify packaged runtime branch in interfaces/cli/main.py without reloading sys.modules
    import monika.interfaces.cli.main as cli_main_mod

    assert cli_main_mod.__file__ is not None
    pkg_src = Path(cli_main_mod.__file__).resolve().parents[2]
    monkeypatch.setattr(sys, "path", [p for p in sys.path if Path(p).resolve() != pkg_src])
    with ExitStack():
        ns = runpy.run_path(str(cli_main_mod.__file__), run_name="test_packaged_cli")
        assert ns["_is_packaged"] is True
        assert any(Path(p).resolve() == pkg_src for p in sys.path)
        ns_again = runpy.run_path(str(cli_main_mod.__file__), run_name="test_packaged_cli_cached")
        assert ns_again["_is_packaged"] is True


@pytest.mark.asyncio
async def test_repo_alembic_and_migrations_env_non_isolated(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from monika.infrastructure.database import alembic_runner
    from monika.infrastructure.database import db as db_mod
    from monika.infrastructure.database.repositories.service_operator_store_repository import (
        SqlAlchemyServiceOperatorStoreRepository,
    )

    repo = SqlAlchemyServiceOperatorStoreRepository()
    sqlite_repo_db = tmp_path / "repo_mig.db"
    monkeypatch.setattr(alembic_runner, "run_alembic_upgrade_sync", lambda **kw: (True, f"ok:{kw.get('target_url')}"))
    ok_repo, msg_repo = await repo.run_alembic_upgrade(target_url=f"sqlite+aiosqlite:///{sqlite_repo_db.as_posix()}")
    assert ok_repo is True and "repo_mig.db" in msg_repo

    _reset_monika_path_env(monkeypatch)
    monkeypatch.delenv("TEST_DATABASE_URL", raising=False)
    monkeypatch.setenv("MONIKA_PACKAGED", "0")
    monkeypatch.setattr(core_paths, "get_monika_env_file", lambda: tmp_path / "nonexistent.env")
    monkeypatch.setattr(db_mod, "is_running_under_test_suite", lambda: False)
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{sqlite_repo_db.as_posix()}")
    assert alembic_runner.__file__ is not None
    cfg = alembic_runner.build_programmatic_alembic_config(sqlalchemy_url=None)
    cfg.set_main_option("custom_sqlalchemy_url", "")
    env_py = Path(alembic_runner.__file__).resolve().parent / "migrations" / "env.py"
    with (
        patch("alembic.context.config", cfg, create=True),
        patch("alembic.context.is_offline_mode", return_value=False, create=True),
        patch("asyncio.run", side_effect=lambda coro, **kw: coro.close()),
    ):
        runpy.run_path(str(env_py), run_name="__main__")


def test_load_monika_dotenv_isolates_monika_home_and_falls_back_in_dev(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _reset_monika_path_env(monkeypatch)
    mhome = tmp_path / "isolated_dotenv_home"
    mhome.mkdir()
    monkeypatch.setenv("MONIKA_HOME", str(mhome))
    monkeypatch.delenv("MONIKA_DEMO_VAR_X", raising=False)

    # Absent MONIKA_HOME/.env returns False without touching repo/CWD .env
    assert core_paths.load_monika_dotenv() is False
    assert "MONIKA_DEMO_VAR_X" not in os.environ

    # Present MONIKA_HOME/.env loads cleanly
    (mhome / ".env").write_text("MONIKA_DEMO_VAR_X=isolated_ok\n", encoding="utf-8")
    assert core_paths.load_monika_dotenv() is True
    assert os.environ.get("MONIKA_DEMO_VAR_X") == "isolated_ok"

    # Dev fallback mode (no MONIKA_HOME): invokes fallback_paths
    _reset_monika_path_env(monkeypatch)
    monkeypatch.setenv("MONIKA_PACKAGED", "0")
    monkeypatch.delenv("MONIKA_DEV_FALLBACK_VAR", raising=False)
    fb_env = tmp_path / "fallback.env"
    fb_env.write_text("MONIKA_DEV_FALLBACK_VAR=dev_fb_ok\n", encoding="utf-8")
    missing_fb = tmp_path / "missing_fb.env"
    dev_cwd = tmp_path / "empty_dev_cwd"
    dev_cwd.mkdir()
    monkeypatch.chdir(dev_cwd)
    assert core_paths.load_monika_dotenv(fallback_paths=(missing_fb, fb_env)) is True
    assert os.environ.get("MONIKA_DEV_FALLBACK_VAR") == "dev_fb_ok"
