from tests.conftest import create_mock_async_session
import pytest
from unittest.mock import AsyncMock, patch, MagicMock
from monika.infrastructure.database.db import init_db, get_db, get_session, close_db


class TestDB:
    @pytest.mark.asyncio
    @patch("monika.infrastructure.database.db.engine")
    @patch("monika.infrastructure.database.db.Base")
    async def test_init_db_success(self, mock_base, mock_engine):
        mock_conn = AsyncMock()
        mock_ctx = AsyncMock()
        mock_ctx.__aenter__.return_value = mock_conn
        mock_engine.begin.return_value = mock_ctx

        await init_db()

        mock_engine.begin.assert_called_once()
        mock_conn.run_sync.assert_awaited_once_with(mock_base.metadata.create_all)

    @pytest.mark.asyncio
    @patch("monika.infrastructure.database.db.engine")
    async def test_init_db_error(self, mock_engine):
        mock_ctx = AsyncMock()
        mock_ctx.__aenter__.side_effect = Exception("DB Init Error")
        mock_engine.begin.return_value = mock_ctx

        with pytest.raises(Exception, match="DB Init Error"):
            await init_db()

    @pytest.mark.asyncio
    @patch("monika.infrastructure.database.db.AsyncSessionLocal")
    async def test_get_db(self, mock_sessionmaker):
        mock_session = create_mock_async_session()
        mock_session.add = MagicMock()
        mock_ctx = AsyncMock()
        mock_ctx.__aenter__.return_value = mock_session
        mock_sessionmaker.return_value = mock_ctx

        gen = get_db()
        session = await anext(gen)

        assert session is mock_session

        with pytest.raises(StopAsyncIteration):
            await anext(gen)

    @pytest.mark.asyncio
    @patch("monika.infrastructure.database.db.AsyncSessionLocal")
    async def test_get_session_success(self, mock_sessionmaker):
        mock_session = create_mock_async_session()
        mock_session.add = MagicMock()
        mock_ctx = AsyncMock()
        mock_ctx.__aenter__.return_value = mock_session
        mock_sessionmaker.return_value = mock_ctx

        async with get_session() as session:
            assert session is mock_session

    @pytest.mark.asyncio
    @patch("monika.infrastructure.database.db.AsyncSessionLocal")
    async def test_get_session_error(self, mock_sessionmaker):
        mock_session = create_mock_async_session()
        mock_session.add = MagicMock()
        mock_ctx = AsyncMock()
        mock_ctx.__aenter__.return_value = mock_session
        mock_sessionmaker.return_value = mock_ctx

        with pytest.raises(Exception, match="Test Error"):
            async with get_session() as session:
                raise Exception("Test Error")

        mock_session.rollback.assert_awaited_once()

    @pytest.mark.asyncio
    @patch("monika.infrastructure.database.db.engine")
    async def test_close_db(self, mock_engine):
        mock_engine.dispose = AsyncMock()

        await close_db()

        mock_engine.dispose.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_async_session_local_proxy_callable(self):
        from monika.infrastructure.database.db import AsyncSessionLocal

        assert callable(AsyncSessionLocal)
        assert bool(AsyncSessionLocal) is True

    @pytest.mark.asyncio
    async def test_async_session_local_remains_callable_after_close_db(self):
        from monika.infrastructure.database.db import AsyncSessionLocal, close_db

        with patch("monika.infrastructure.database.db.engine") as mock_engine:
            mock_engine.dispose = AsyncMock()
            await close_db()
            assert callable(AsyncSessionLocal)
            assert AsyncSessionLocal is not None

    @pytest.mark.asyncio
    async def test_async_session_local_proxy_forwards_to_mock(self):
        from monika.infrastructure.database.db import AsyncSessionLocal

        with patch("monika.infrastructure.database.db.AsyncSessionLocal") as mock_sessionmaker:
            mock_session = create_mock_async_session()
            mock_ctx = AsyncMock()
            mock_ctx.__aenter__.return_value = mock_session
            mock_sessionmaker.return_value = mock_ctx

            async with AsyncSessionLocal() as session:
                assert session is mock_session

    @pytest.mark.asyncio
    async def test_init_db_alembic_preserves_existing_loggers(self):
        import logging
        import runpy
        from pathlib import Path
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
    async def test_shrink_sqlite_memory(self):
        from monika.infrastructure.database.db import shrink_sqlite_memory

        mock_engine = MagicMock()
        mock_engine.url = "sqlite+aiosqlite:///monika.db"
        mock_conn = AsyncMock()
        mock_engine.connect.return_value.__aenter__ = AsyncMock(return_value=mock_conn)
        mock_engine.connect.return_value.__aexit__ = AsyncMock(return_value=None)

        await shrink_sqlite_memory(target_engine=mock_engine)
        mock_conn.exec_driver_sql.assert_awaited_once_with("PRAGMA shrink_memory;")

    @pytest.mark.asyncio
    async def test_shrink_sqlite_memory_noop_on_postgres(self):
        from monika.infrastructure.database.db import shrink_sqlite_memory

        mock_engine = MagicMock()
        mock_engine.url = "postgresql+asyncpg://user:pass@localhost/monika"
        await shrink_sqlite_memory(target_engine=mock_engine)
        mock_engine.connect.assert_not_called()
