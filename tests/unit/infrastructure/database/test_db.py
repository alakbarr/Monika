from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import monika.infrastructure.database.db as db_mod
from monika.infrastructure.database.db import close_db, get_db, get_session, init_db, shrink_sqlite_memory
from monika.infrastructure.database.models import Base, SystemConfig


class _PostgresStubEngine:
    """Non-SQLite engine stub verifying shrink_sqlite_memory stays a no-op."""

    url = "postgresql+asyncpg://user:pass@localhost/monika"

    def __init__(self) -> None:
        self.connect_calls = 0

    def connect(self):
        self.connect_calls += 1
        raise AssertionError("connect must not be called for non-sqlite engines")


class TestDB:
    @pytest.mark.asyncio
    async def test_init_db_success(self, tmp_path: Path, monkeypatch, db_session):
        db_file = tmp_path / "init_ok.db"
        monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file.as_posix()}")
        await close_db()
        try:
            await init_db()
            eng = db_mod.get_engine()
            async with eng.connect() as conn:
                rows = await conn.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))
                tables = {row[0] for row in rows.fetchall()}
            assert "system_config" in tables
            assert "asset_analysis" in tables
        finally:
            await close_db()

    @pytest.mark.asyncio
    async def test_init_db_error(self, tmp_path: Path, monkeypatch, db_session):
        bad_db = tmp_path / "missing_dir" / "nested" / "bad.db"
        monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{bad_db.as_posix()}")
        await close_db()
        try:
            with pytest.raises(OperationalError):
                await init_db()
        finally:
            await close_db()

    @pytest.mark.asyncio
    async def test_get_db(self, tmp_path: Path, monkeypatch):
        engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'get_db.db').as_posix()}")
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        sm = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
        monkeypatch.setattr(db_mod, "AsyncSessionLocal", sm)

        try:
            gen = get_db()
            session = await anext(gen)
            assert isinstance(session, AsyncSession)
            val = (await session.execute(text("SELECT 1"))).scalar()
            assert val == 1

            with pytest.raises(StopAsyncIteration):
                await anext(gen)
        finally:
            await engine.dispose()

    @pytest.mark.asyncio
    async def test_get_session_success(self, tmp_path: Path, monkeypatch):
        engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'session_ok.db').as_posix()}")
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        sm = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
        monkeypatch.setattr(db_mod, "AsyncSessionLocal", sm)

        try:
            async with get_session(read_only=False) as session:
                session.add(SystemConfig(key="db_test_key", value="saved_val"))
                await session.commit()

            async with get_session() as read_session:
                row = (
                    await read_session.execute(select(SystemConfig).where(SystemConfig.key == "db_test_key"))
                ).scalar_one_or_none()
                assert row is not None
                assert row.value == "saved_val"
        finally:
            await engine.dispose()

    @pytest.mark.asyncio
    async def test_get_session_error(self, tmp_path: Path, monkeypatch):
        engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'session_err.db').as_posix()}")
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        sm = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
        monkeypatch.setattr(db_mod, "AsyncSessionLocal", sm)

        try:
            with pytest.raises(RuntimeError, match="Test Error"):
                async with get_session(read_only=False) as session:
                    session.add(SystemConfig(key="rolled_back_key", value="should_not_persist"))
                    await session.flush()
                    raise RuntimeError("Test Error")

            async with get_session() as verify_session:
                row = (
                    await verify_session.execute(select(SystemConfig).where(SystemConfig.key == "rolled_back_key"))
                ).scalar_one_or_none()
                assert row is None
        finally:
            await engine.dispose()

    @pytest.mark.asyncio
    async def test_close_db(self, tmp_path: Path, monkeypatch):
        monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{(tmp_path / 'close.db').as_posix()}")
        await close_db()
        eng = db_mod.get_engine()
        assert db_mod.engine is eng

        await close_db()
        assert db_mod.engine is None

    @pytest.mark.asyncio
    async def test_async_session_local_proxy_callable(self):
        from monika.infrastructure.database.db import AsyncSessionLocal

        assert callable(AsyncSessionLocal)
        assert bool(AsyncSessionLocal) is True

    @pytest.mark.asyncio
    async def test_async_session_local_remains_callable_after_close_db(self, tmp_path: Path, monkeypatch):
        from monika.infrastructure.database.db import AsyncSessionLocal

        monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{(tmp_path / 'proxy_close.db').as_posix()}")
        await close_db()
        _ = db_mod.get_engine()
        await close_db()
        assert callable(AsyncSessionLocal)
        assert AsyncSessionLocal is not None

    @pytest.mark.asyncio
    async def test_async_session_local_proxy_forwards_to_real_sessionmaker(self, tmp_path: Path, monkeypatch):
        engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'proxy_fwd.db').as_posix()}")
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        sm = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
        monkeypatch.setattr(db_mod, "AsyncSessionLocal", sm)

        try:
            async with db_mod.AsyncSessionLocal() as session:
                val = (await session.execute(text("SELECT 1"))).scalar()
                assert val == 1
        finally:
            await engine.dispose()

    @pytest.mark.asyncio
    async def test_init_db_alembic_preserves_existing_loggers(self):
        import logging
        import runpy
        from alembic.config import Config

        startup_logger = logging.getLogger("TradingAgent.StartupChecks")
        cli_logger = logging.getLogger("TradingAgent.CLI")
        agent_root = logging.getLogger("TradingAgent")
        startup_logger.disabled = False
        cli_logger.disabled = False
        dummy_handler = logging.NullHandler()
        agent_root.addHandler(dummy_handler)

        try:
            alembic_ini = (
                next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file()) / "alembic.ini"
            )
            cfg = Config(str(alembic_ini))
            env_py = (
                next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())
                / "src"
                / "monika"
                / "infrastructure"
                / "database"
                / "migrations"
                / "env.py"
            )

            with (
                patch("alembic.context.config", cfg, create=True),
                patch("alembic.context.is_offline_mode", return_value=False, create=True),
                patch("asyncio.run", side_effect=lambda coro, **kw: coro.close()),
            ):
                runpy.run_path(str(env_py), run_name="__main__")

            assert startup_logger.disabled is False
            assert cli_logger.disabled is False
        finally:
            startup_logger.disabled = False
            cli_logger.disabled = False
            agent_root.removeHandler(dummy_handler)

    @pytest.mark.asyncio
    async def test_shrink_sqlite_memory(self, tmp_path: Path):
        engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'shrink.db').as_posix()}")
        try:
            async with engine.begin() as conn:
                await conn.exec_driver_sql("CREATE TABLE t (x INTEGER)")
                await conn.exec_driver_sql("INSERT INTO t (x) VALUES (1)")
            await shrink_sqlite_memory(target_engine=engine)
            async with engine.connect() as conn:
                val = (await conn.execute(text("SELECT x FROM t"))).scalar()
                assert val == 1
        finally:
            await engine.dispose()

    @pytest.mark.asyncio
    async def test_shrink_sqlite_memory_noop_on_postgres(self):
        stub_engine = _PostgresStubEngine()
        await shrink_sqlite_memory(target_engine=stub_engine)
        assert stub_engine.connect_calls == 0

    @pytest.mark.asyncio
    async def test_init_db_operational_alembic_preserves_postgres_password(self):
        from sqlalchemy.engine import make_url

        pg_url = "postgresql+asyncpg://postgres:s3cr3t%40p%25ss@localhost:5432/market_intelligence"
        pg_engine = create_async_engine(pg_url)
        captured_cfg = {}

        def _capture_upgrade(alembic_cfg, revision: str) -> None:
            captured_cfg["revision"] = revision
            captured_cfg["attr_url"] = alembic_cfg.attributes.get("sqlalchemy_url")
            captured_cfg["option_url"] = alembic_cfg.get_main_option("sqlalchemy.url")

        try:
            with (
                patch.object(db_mod, "is_running_under_test_suite", return_value=False),
                patch.object(db_mod, "engine", pg_engine),
                patch("alembic.command.upgrade", side_effect=_capture_upgrade),
            ):
                await init_db()

            assert captured_cfg["revision"] == "head"
            assert captured_cfg["attr_url"] == pg_url
            assert captured_cfg["option_url"] == pg_url
            assert "***" not in captured_cfg["option_url"]
            assert make_url(captured_cfg["option_url"]).password == "s3cr3t@p%ss"
        finally:
            await pg_engine.dispose()

    def test_migrations_env_preserves_percent_encoded_postgres_password(self, monkeypatch):
        from alembic.config import Config
        from sqlalchemy.engine import make_url

        repo = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())
        env_py = repo / "src" / "monika" / "infrastructure" / "database" / "migrations" / "env.py"
        raw_pg_url = "postgresql://postgres:s3cr3t%40p%25ss@localhost:5432/market_intelligence"
        expected_async_url = "postgresql+asyncpg://postgres:s3cr3t%40p%25ss@localhost:5432/market_intelligence"

        cfg = Config(str(repo / "alembic.ini"))
        cfg.attributes["configure_logger"] = False
        monkeypatch.setenv("TEST_DATABASE_URL", raw_pg_url)

        captured_offline: dict[str, object] = {}

        def _capture_configure(**kwargs) -> None:
            captured_offline.update(kwargs)

        with (
            patch("alembic.context.config", cfg, create=True),
            patch("alembic.context.is_offline_mode", return_value=True, create=True),
            patch("alembic.context.configure", side_effect=_capture_configure, create=True),
            patch("alembic.context.begin_transaction", create=True),
            patch("alembic.context.run_migrations", create=True),
        ):
            ns: dict[str, object] = {"__file__": str(env_py), "__name__": "alembic_env_pg_password_test"}
            exec(compile(env_py.read_text(encoding="utf-8"), str(env_py), "exec"), ns)

        assert captured_offline["url"] == expected_async_url
        assert cfg.get_section(cfg.config_ini_section, {})["sqlalchemy.url"] == expected_async_url
        assert make_url(str(captured_offline["url"])).password == "s3cr3t@p%ss"

    @pytest.mark.asyncio
    async def test_init_db_operational_alembic_runs_env_with_unmasked_postgres_url(self, monkeypatch):
        from contextlib import asynccontextmanager
        from types import SimpleNamespace

        from sqlalchemy.engine import make_url

        pg_url = "postgresql+asyncpg://postgres:s3cr3t%40p%25ss@localhost:5432/market_intelligence"
        pg_engine = create_async_engine(pg_url)
        captured_engine_cfg: dict[str, object] = {}

        class _FakePgConn:
            def in_transaction(self) -> bool:
                return False

            async def run_sync(self, _fn) -> None:
                return None

        class _FakePgConnectable:
            dialect = SimpleNamespace(name="postgresql")
            sync_engine = object()

            @asynccontextmanager
            async def connect(self):
                yield _FakePgConn()

            async def dispose(self) -> None:
                return None

        def _fake_async_engine_from_config(configuration, **_kwargs):
            captured_engine_cfg.update(configuration)
            return _FakePgConnectable()

        monkeypatch.delenv("TEST_DATABASE_URL", raising=False)
        try:
            with (
                patch.object(db_mod, "is_running_under_test_suite", return_value=False),
                patch.object(db_mod, "engine", pg_engine),
                patch("sqlalchemy.ext.asyncio.async_engine_from_config", side_effect=_fake_async_engine_from_config),
            ):
                await init_db()

            passed_url = str(captured_engine_cfg["sqlalchemy.url"])
            assert passed_url == pg_url
            assert "***" not in passed_url
            assert make_url(passed_url).password == "s3cr3t@p%ss"
        finally:
            await pg_engine.dispose()

    @pytest.mark.asyncio
    async def test_postgres_pool_defaults_adapt_to_host_ram(self, monkeypatch):
        from types import SimpleNamespace
        import psutil

        captured_kwargs: list[dict[str, object]] = []

        def _fake_create_engine(_url, **kwargs):
            captured_kwargs.append(dict(kwargs))
            return SimpleNamespace(url=_url, dialect=SimpleNamespace(name="postgresql"))

        import monika.core.config.settings as settings_mod

        monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@localhost:5432/monika")
        monkeypatch.setattr(db_mod, "create_async_engine", _fake_create_engine)
        monkeypatch.setattr(settings_mod, "load_settings", lambda: {})

        # 1) Low-RAM host (14 GiB) -> pool_size=8, max_overflow=8
        monkeypatch.setattr(db_mod, "engine", None)
        monkeypatch.setattr(psutil, "virtual_memory", lambda: SimpleNamespace(total=14 * 1024**3))
        db_mod.get_engine()
        assert captured_kwargs[-1]["pool_size"] == 8
        assert captured_kwargs[-1]["max_overflow"] == 8

        # 2) High-RAM host (32 GiB) -> pool_size=15, max_overflow=15
        monkeypatch.setattr(db_mod, "engine", None)
        monkeypatch.setattr(psutil, "virtual_memory", lambda: SimpleNamespace(total=32 * 1024**3))
        db_mod.get_engine()
        assert captured_kwargs[-1]["pool_size"] == 15
        assert captured_kwargs[-1]["max_overflow"] == 15

        # 3) psutil failure -> fails safe to 15/15
        def _boom():
            raise RuntimeError("psutil unavailable")

        monkeypatch.setattr(db_mod, "engine", None)
        monkeypatch.setattr(psutil, "virtual_memory", _boom)
        db_mod.get_engine()
        assert captured_kwargs[-1]["pool_size"] == 15
        assert captured_kwargs[-1]["max_overflow"] == 15
        monkeypatch.setattr(db_mod, "engine", None)
        monkeypatch.setattr(db_mod, "_engine_loop", None)

    @pytest.mark.asyncio
    async def test_dispose_replaced_engine_respects_closed_loop(self, monkeypatch, db_session):
        """Replacing cached engine calls dispose(close=False) for closed loops and close=True for open loops."""
        _ = db_session
        from types import SimpleNamespace

        dispose_calls: list[bool] = []

        class _FakeSyncEngine:
            def dispose(self, *, close: bool = True) -> None:
                dispose_calls.append(close)

        class _FakeAsyncEngine:
            def __init__(self) -> None:
                self.sync_engine = _FakeSyncEngine()

        class _FakeLoop:
            def __init__(self, closed: bool) -> None:
                self._closed = closed

            def is_closed(self) -> bool:
                return self._closed

        # 1) get_engine() replacing an engine whose loop is closed -> dispose(close=False)
        monkeypatch.setattr(db_mod, "engine", _FakeAsyncEngine())
        monkeypatch.setattr(db_mod, "_engine_loop", _FakeLoop(closed=True))
        monkeypatch.setattr(db_mod, "_async_session_factory", None)
        monkeypatch.setattr(db_mod, "create_async_engine", lambda *_a, **_kw: _FakeAsyncEngine())
        monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@localhost:5432/monika")
        db_mod.get_engine()
        assert dispose_calls == [False]

        # 2) get_sessionmaker() replacing an engine whose loop is still open -> dispose(close=True)
        monkeypatch.setattr(db_mod, "engine", _FakeAsyncEngine())
        monkeypatch.setattr(db_mod, "_engine_loop", _FakeLoop(closed=False))
        monkeypatch.setattr(db_mod, "_async_session_factory", SimpleNamespace())
        monkeypatch.setattr(db_mod, "async_sessionmaker", lambda **_kw: SimpleNamespace(ok=True))
        sm = db_mod.get_sessionmaker()
        assert sm.ok is True
        assert dispose_calls == [False, True]

        monkeypatch.setattr(db_mod, "engine", None)
        monkeypatch.setattr(db_mod, "_engine_loop", None)
        monkeypatch.setattr(db_mod, "_async_session_factory", None)
