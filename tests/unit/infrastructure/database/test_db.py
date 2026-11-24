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
