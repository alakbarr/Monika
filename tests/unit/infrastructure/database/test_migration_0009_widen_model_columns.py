"""Tests for Alembic migration 0009 widening model/provider columns."""

from __future__ import annotations

from contextlib import redirect_stdout
import importlib.util
import io
from pathlib import Path
from types import ModuleType

from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
import pytest
import sqlalchemy as sa

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())
MIGRATION_0008 = (
    REPO_ROOT
    / "src"
    / "monika"
    / "infrastructure"
    / "database"
    / "migrations"
    / "versions"
    / "0008_custom_indicators.py"
)
MIGRATION_0009 = (
    REPO_ROOT
    / "src"
    / "monika"
    / "infrastructure"
    / "database"
    / "migrations"
    / "versions"
    / "0009_widen_model_provider_columns.py"
)


def _load_mod(path: Path, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_migration_0009_sqlite_upgrade_idempotency_and_downgrade(tmp_path: Path) -> None:
    db_file = tmp_path / "m0009.db"
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option(
        "script_location", str(REPO_ROOT / "src" / "monika" / "infrastructure" / "database" / "migrations")
    )
    cfg.attributes["sqlalchemy_url"] = f"sqlite+aiosqlite:///{db_file.as_posix()}"
    cfg.attributes["configure_logger"] = False

    # Upgrade only to 0008 first
    command.upgrade(cfg, "0008_custom_indicators")

    eng = sa.create_engine(f"sqlite:///{db_file.as_posix()}")
    try:
        insp_before = sa.inspect(eng)
        tul_before = {c["name"]: getattr(c["type"], "length", None) for c in insp_before.get_columns("token_usage_log")}
        assert tul_before["provider"] == 20
        assert tul_before["model_name"] == 50

        # Upgrade to 0009 head and test idempotent second run
        command.upgrade(cfg, "head")
        m0009 = _load_mod(MIGRATION_0009, "m0009_test_mod")
        with eng.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                m0009.upgrade()

        insp_after = sa.inspect(eng)
        tul_after = {c["name"]: getattr(c["type"], "length", None) for c in insp_after.get_columns("token_usage_log")}
        bt_after = {c["name"]: getattr(c["type"], "length", None) for c in insp_after.get_columns("backtest_trade")}
        bm_after = {
            c["name"]: getattr(c["type"], "length", None) for c in insp_after.get_columns("llm_benchmark_result")
        }

        assert tul_after["provider"] == 64
        assert tul_after["model_name"] == 160
        assert tul_after["cost_source"] == 64
        assert tul_after["slot_name"] == 40
        assert bt_after["model_used"] == 160
        assert bm_after["provider"] == 64

        # Downgrade to 0008 + idempotent second downgrade
        command.downgrade(cfg, "0008_custom_indicators")
        with eng.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                m0009.downgrade()

        insp_down = sa.inspect(eng)
        tul_down = {c["name"]: getattr(c["type"], "length", None) for c in insp_down.get_columns("token_usage_log")}
        assert tul_down["provider"] == 20
        assert tul_down["model_name"] == 50
    finally:
        eng.dispose()


def test_migration_0009_missing_tables_and_offline_sql(tmp_path: Path) -> None:
    empty_db = tmp_path / "empty.db"
    eng = sa.create_engine(f"sqlite:///{empty_db.as_posix()}")
    m0009 = _load_mod(MIGRATION_0009, "m0009_empty_mod")
    try:
        with eng.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                m0009.upgrade()
                m0009.downgrade()
        assert sa.inspect(eng).get_table_names() == []
    finally:
        eng.dispose()

    # Offline SQL mode: both sqlite (skips reflection-bound batch) and postgresql (emits ALTER COLUMN)
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option(
        "script_location", str(REPO_ROOT / "src" / "monika" / "infrastructure" / "database" / "migrations")
    )
    cfg.attributes["configure_logger"] = False
    cfg.attributes["sqlalchemy_url"] = "sqlite:///:memory:"
    buf_up = io.StringIO()
    with redirect_stdout(buf_up):
        command.upgrade(cfg, "0008_custom_indicators:0009_widen_model_provider_columns", sql=True)
    assert "UPDATE alembic_version" in buf_up.getvalue()

    buf_down = io.StringIO()
    with redirect_stdout(buf_down):
        command.downgrade(cfg, "0009_widen_model_provider_columns:0008_custom_indicators", sql=True)
    assert "UPDATE alembic_version" in buf_down.getvalue()

    pg_cfg = Config(str(REPO_ROOT / "alembic.ini"))
    pg_cfg.set_main_option(
        "script_location", str(REPO_ROOT / "src" / "monika" / "infrastructure" / "database" / "migrations")
    )
    pg_cfg.attributes["configure_logger"] = False
    pg_cfg.attributes["sqlalchemy_url"] = "postgresql://monika:secret@localhost:5432/monika_test"
    pg_up = io.StringIO()
    with redirect_stdout(pg_up):
        command.upgrade(pg_cfg, "0008_custom_indicators:0009_widen_model_provider_columns", sql=True)
    assert "ALTER TABLE token_usage_log ALTER COLUMN model_name TYPE VARCHAR(160)" in pg_up.getvalue()

    pg_down = io.StringIO()
    with redirect_stdout(pg_down):
        command.downgrade(pg_cfg, "0009_widen_model_provider_columns:0008_custom_indicators", sql=True)
    assert "ALTER TABLE token_usage_log ALTER COLUMN model_name TYPE VARCHAR(50)" in pg_down.getvalue()
