# ==============================================================================
# File: database/migrations/env.py
# ==============================================================================

import asyncio
from concurrent.futures import ThreadPoolExecutor
from logging.config import fileConfig
import logging
import os
import sys

from alembic import context
from dotenv import load_dotenv
from sqlalchemy import create_engine, event, pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from monika.infrastructure.database.models import Base

target_metadata = Base.metadata

# this is the Alembic Config object, which provides
# access to the values within the .ini file in use.
config = context.config

# Interpret the config file for Python logging.
# Preserve application loggers when running in-process inside the trading agent.
if config.config_file_name is not None and config.attributes.get("configure_logger", True):
    if not logging.getLogger("TradingAgent").handlers:
        fileConfig(config.config_file_name, disable_existing_loggers=False)

custom_url = config.attributes.get("sqlalchemy_url") or config.get_main_option("custom_sqlalchemy_url")
test_db_url = os.getenv("TEST_DATABASE_URL")

if custom_url:
    url = custom_url
elif test_db_url:
    url = test_db_url
else:
    from monika.infrastructure.database.db import is_running_under_test_suite, resolve_effective_database_url

    if not is_running_under_test_suite():
        from monika.core.paths import get_monika_env_file, is_packaged_runtime

        monika_env = get_monika_env_file()
        if monika_env.is_file():
            load_dotenv(dotenv_path=monika_env, override=False)
        elif not os.environ.get("MONIKA_HOME", "").strip() and not is_packaged_runtime():
            load_dotenv()
    configured_url = (config.get_main_option("sqlalchemy.url") or "").strip()
    if configured_url:
        url = configured_url
    else:
        url = resolve_effective_database_url()

if url.startswith("postgresql://") and "+asyncpg" not in url:
    url = url.replace("postgresql://", "postgresql+asyncpg://")
elif url.startswith("sqlite://") and "+aiosqlite" not in url:
    url = url.replace("sqlite://", "sqlite+aiosqlite://")

config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))


def include_object(object, name, type_, reflected, compare_to):
    # Ignore tables managed outside Alembic (e.g. LangGraph checkpointer, raw partition tables)
    if type_ == "table":
        if name in {
            "checkpoints",
            "wal_entries",
            "checkpoint_blobs",
            "checkpoint_writes",
            "checkpoint_migrations",
            "price_ohlcv_partitioned",
        } or (name.startswith("price_ohlcv_") and name != "price_ohlcv_rejected"):
            return False
    return True


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode."""
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        include_object=include_object,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        include_object=include_object,
        render_as_batch=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_sync_sqlite_migrations(target_url: str) -> None:
    """Run SQLite migrations directly on sync sqlite3 driver to avoid aiosqlite thread/greenlet overhead."""
    from monika.infrastructure.database.db import is_running_under_test_suite

    sync_url = target_url.replace("sqlite+aiosqlite://", "sqlite://", 1)
    connectable = create_engine(sync_url, poolclass=pool.NullPool)
    fast_test_sync = is_running_under_test_suite()

    @event.listens_for(connectable, "connect")
    def _sqlite_migration_connect_pragma(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=OFF")
        cursor.execute("PRAGMA legacy_alter_table=OFF")
        if fast_test_sync:
            cursor.execute("PRAGMA synchronous=OFF")
        cursor.close()

    try:
        with connectable.begin() as connection:
            do_run_migrations(connection)
        with connectable.connect() as check_conn:
            violations = check_conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
            check_conn.exec_driver_sql("PRAGMA foreign_keys=ON")
            check_conn.rollback()
            if violations:
                raise RuntimeError(
                    f"Alembic migration left {len(violations)} SQLite foreign key violation(s): {violations[:5]}"
                )
    finally:
        connectable.dispose()


async def run_async_migrations() -> None:
    """Create async Engine, guard SQLite FK batch rebuilds when called directly, and run migrations."""
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    is_sqlite = connectable.dialect.name == "sqlite"
    if is_sqlite:

        @event.listens_for(connectable.sync_engine, "connect")
        def _sqlite_migration_connect_pragma(dbapi_connection, _connection_record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=OFF")
            cursor.execute("PRAGMA legacy_alter_table=OFF")
            cursor.close()

    try:
        async with connectable.connect() as connection:
            await connection.run_sync(do_run_migrations)
            if connection.in_transaction():
                await connection.commit()

        if is_sqlite:
            async with connectable.connect() as check_conn:
                fk_res = await check_conn.exec_driver_sql("PRAGMA foreign_key_check")
                violations = fk_res.fetchall()
                await check_conn.exec_driver_sql("PRAGMA foreign_keys=ON")
                if check_conn.in_transaction():
                    await check_conn.rollback()
                if violations:
                    raise RuntimeError(
                        f"Alembic migration left {len(violations)} SQLite foreign key violation(s): {violations[:5]}"
                    )
    finally:
        await connectable.dispose()


def _run_async_migrations_in_new_loop() -> None:
    if sys.platform == "win32":
        asyncio.run(run_async_migrations(), loop_factory=asyncio.SelectorEventLoop)
    else:
        asyncio.run(run_async_migrations())


def run_migrations_online() -> None:
    """Run migrations in 'online' mode (sync sqlite3 fast path for SQLite; async engine for PostgreSQL)."""
    if url.startswith("sqlite") and getattr(context, "_proxy", None) is not None:
        run_sync_sqlite_migrations(url)
        return

    try:
        asyncio.get_running_loop()
        running_in_loop = True
    except RuntimeError:
        running_in_loop = False

    if running_in_loop:
        with ThreadPoolExecutor(max_workers=1) as pool_exec:
            pool_exec.submit(_run_async_migrations_in_new_loop).result()
    else:
        _run_async_migrations_in_new_loop()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
