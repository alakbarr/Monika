"""Wave 14D tests closing exact residual gaps in infrastructure/database/db.py and migrations/env.py."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from monika.infrastructure.database import db as db_mod


@pytest.mark.asyncio
async def test_init_db_operational_migration_retry_and_import_error(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers 441->457, 445-456 (transient retry + sleep), 462-463 (legacy import error logged)
    import alembic.command as alembic_cmd
    from monika.infrastructure.database import alembic_runner as ar_mod
    from monika.infrastructure.database import legacy_runtime_importer as lri_mod

    monkeypatch.setattr(db_mod, "is_running_under_test_suite", lambda: False)
    monkeypatch.setattr(db_mod, "_is_transient_db_boot_error", lambda _e: True)
    monkeypatch.setattr(ar_mod, "build_programmatic_alembic_config", lambda **_k: object())

    attempts = {"n": 0}

    def _flaky_upgrade(_cfg: object, _rev: str) -> None:
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise RuntimeError("database is locked")

    monkeypatch.setattr(alembic_cmd, "upgrade", _flaky_upgrade)
    sleeps: list[float] = []

    async def _fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    monkeypatch.setattr(db_mod.asyncio, "sleep", _fake_sleep)
    monkeypatch.setattr(
        lri_mod,
        "run_one_time_legacy_runtime_import",
        lambda: (_ for _ in ()).throw(RuntimeError("legacy import boom")),
    )
    fake_eng = SimpleNamespace(url="sqlite:///dummy.db")
    monkeypatch.setattr(db_mod, "engine", fake_eng)
    await db_mod.init_db()
    assert attempts["n"] == 2
    assert sleeps == [2.0]


@pytest.mark.asyncio
async def test_advisory_lock_cancel_and_close_db_active_lock(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # Covers 718->exit, 724-727 (CancelledError releases guard), 755->753 (active lock kept in close_db)
    from monika.core import paths as paths_mod

    monkeypatch.setattr(paths_mod, "get_data_dir", lambda: tmp_path)
    fake_sess = SimpleNamespace(get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name="sqlite")))

    real_to_thread = asyncio.to_thread
    first = {"yes": True}

    async def _cancel_first(fn, *args, **kwargs):
        if first["yes"]:
            first["yes"] = False
            raise asyncio.CancelledError()
        return await real_to_thread(fn, *args, **kwargs)

    monkeypatch.setattr(db_mod.asyncio, "to_thread", _cancel_first)
    with pytest.raises(asyncio.CancelledError):
        async with db_mod.transactional_advisory_lock(fake_sess, 987654):
            pytest.fail("should have cancelled")

    # Active lock stays in _IN_MEMORY_EXECUTION_LOCKS during close_db (755->753)
    fake_lock = SimpleNamespace(locked=lambda: True)
    k = (asyncio.get_running_loop(), 55555)
    db_mod._IN_MEMORY_EXECUTION_LOCKS[k] = fake_lock
    monkeypatch.setattr(db_mod, "engine", None)
    try:
        await db_mod.close_db()
        assert k in db_mod._IN_MEMORY_EXECUTION_LOCKS
    finally:
        db_mod._IN_MEMORY_EXECUTION_LOCKS.pop(k, None)


def test_migrations_env_sqlite_pragmas_and_fk_branches(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # Covers migrations/env.py lines 42->50, 47, 48->50, 152-155, 161, 169, 170->175
    import importlib.util

    import alembic.context as alembic_ctx
    import dotenv
    from monika.core import paths as paths_mod
    from sqlalchemy.ext.asyncio import async_engine_from_config as real_aefc

    env_path = Path("src/monika/infrastructure/database/migrations/env.py")
    env_file = tmp_path / ".env"
    env_file.write_text("# dummy\n", encoding="utf-8")

    monkeypatch.delenv("MONIKA_DB_URL", raising=False)
    monkeypatch.delenv("TEST_DATABASE_URL", raising=False)
    monkeypatch.setattr(db_mod, "is_running_under_test_suite", lambda: False)
    monkeypatch.setattr(paths_mod, "get_monika_env_file", lambda: env_file)
    monkeypatch.setattr(paths_mod, "is_packaged_runtime", lambda: False)

    loaded_paths: list[object] = []
    monkeypatch.setattr(dotenv, "load_dotenv", lambda dotenv_path=None, **_k: loaded_paths.append(dotenv_path))

    sqlite_url = f"sqlite+aiosqlite:///{(tmp_path / 'mig_env.db').as_posix()}"

    class _FakeCfg:
        config_file_name = None
        config_ini_section = "alembic"
        attributes: dict[str, object] = {}

        def get_main_option(self, key: str, default=None):
            if key == "sqlalchemy.url":
                return sqlite_url
            return default

        def set_main_option(self, _key: str, _val: str) -> None:
            return None

        def get_section(self, _name: str, default=None):
            return {"sqlalchemy.url": sqlite_url}

    monkeypatch.setattr(alembic_ctx, "config", _FakeCfg(), raising=False)
    monkeypatch.setattr(alembic_ctx, "is_offline_mode", lambda: True, raising=False)
    monkeypatch.setattr(alembic_ctx, "configure", lambda **_k: None, raising=False)
    monkeypatch.setattr(alembic_ctx, "begin_transaction", lambda: _NullCtx(), raising=False)
    monkeypatch.setattr(alembic_ctx, "run_migrations", lambda: None, raising=False)

    # 1) monika_env.is_file() -> line 47
    spec = importlib.util.spec_from_file_location("monika_mig_env_test1", env_path)
    assert spec is not None and spec.loader is not None
    mod1 = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod1)
    assert loaded_paths == [env_file]

    # 2) monika_env missing + MONIKA_HOME set -> line 48->50
    missing_env = tmp_path / "absent.env"
    monkeypatch.setattr(paths_mod, "get_monika_env_file", lambda: missing_env)
    monkeypatch.setenv("MONIKA_HOME", str(tmp_path))
    spec2 = importlib.util.spec_from_file_location("monika_mig_env_test2", env_path)
    assert spec2 is not None and spec2.loader is not None
    mod2 = importlib.util.module_from_spec(spec2)
    spec2.loader.exec_module(mod2)
    assert loaded_paths == [env_file]

    # 3) is_running_under_test_suite() == True -> skips .env loading (42->50)
    monkeypatch.setattr(db_mod, "is_running_under_test_suite", lambda: True)
    spec3 = importlib.util.spec_from_file_location("monika_mig_env_test3", env_path)
    assert spec3 is not None and spec3.loader is not None
    mod3 = importlib.util.module_from_spec(spec3)
    spec3.loader.exec_module(mod3)
    assert loaded_paths == [env_file]

    # 4) Run run_async_migrations against real SQLite file (hits 152-155, 161, 169, 170->175)
    monkeypatch.setattr(mod2, "async_engine_from_config", real_aefc)
    monkeypatch.setattr(
        mod2, "do_run_migrations", lambda conn: conn.exec_driver_sql("CREATE TABLE IF NOT EXISTS _t (id INT)")
    )
    asyncio.run(mod2.run_async_migrations())


class _NullCtx:
    def __enter__(self) -> object:
        return None

    def __exit__(self, *_a: object) -> None:
        return None
