"""
Safe database operation helpers that prevent PendingRollbackError cascades.

When a caller catches exceptions inside `async with get_session()` and
continues the loop, the session stays in a failed transaction state.
Subsequent queries fail with PendingRollbackError.

This module provides `safe_db_op()` and `safe_nested_db_op()` which wrap individual
DB operations with proper savepoint/rollback isolation on failure.
"""

import asyncio
from contextlib import AbstractAsyncContextManager, asynccontextmanager
import inspect
import logging
import random
from typing import Any, AsyncIterator, Callable, Coroutine, Dict, List, Optional, TypeVar

from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession


from monika.core.primitives.async_session_lock import has_active_tx_context_manager, session_lock_scope


logger = logging.getLogger("TradingAgent.SafeOps")
T = TypeVar("T")


async def _safe_expunge_all(session: AsyncSession) -> None:
    """Expunges all identity map objects, safely awaiting if mock is async."""
    expunge_fn = getattr(session, "expunge_all", None)
    if callable(expunge_fn):
        try:
            res: Any = expunge_fn()
            if inspect.isawaitable(res):
                await res
        except Exception as exc:
            logger.debug("Safe expunge skipped: %s", exc)


def is_aborted_tx_error(exc: BaseException | str) -> bool:
    """Return True when an exception or message indicates an aborted PostgreSQL/SQLAlchemy transaction."""
    msg = str(exc).lower()
    return (
        "infailedsqltransactionerror" in msg
        or "current transaction is aborted" in msg
        or "pendingrollbackerror" in msg
        or "rollback() fully before proceeding" in msg
    )


@asynccontextmanager
async def isolated_savepoint(session: Any) -> AsyncIterator[None]:
    """Isolate a DB operation inside a SAVEPOINT when supported so SQL errors never abort the outer tx."""
    if session is None:
        yield
        return
    async with session_lock_scope(session):
        begin_nested = getattr(session, "begin_nested", None)
        if callable(begin_nested):
            ctx = begin_nested()
            if inspect.iscoroutine(ctx) or (inspect.isawaitable(ctx) and not hasattr(ctx, "__aenter__")):
                ctx = await ctx
            aenter = getattr(ctx, "__aenter__", None)
            if (
                isinstance(ctx, AbstractAsyncContextManager)
                and callable(aenter)
                and inspect.iscoroutinefunction(aenter)
            ):
                async with ctx:
                    yield
                return
        yield


async def safe_commit_or_flush(session: Any) -> None:
    """Flush inside an active transaction context manager; otherwise commit when supported."""
    if session is None:
        return
    if has_active_tx_context_manager(session):
        await session.flush()
        return
    if hasattr(session, "commit"):
        await session.commit()


async def _safe_rollback_and_expunge(session: Any, *, label: str, log_error: bool = False) -> None:
    """Roll back and expunge a session under its canonical lock unless an active tx context owns it."""
    async with session_lock_scope(session):
        if has_active_tx_context_manager(session):
            return
        try:
            await session.rollback()
            await _safe_expunge_all(session)
        except Exception as rb_err:
            if log_error:
                logger.error(f"safe_db_op [{label}] rollback failed: {rb_err}")
            else:
                logger.debug(f"safe_db_op [{label}] rollback skipped: {rb_err}")


def session_in_sync_transaction(session: Optional[AsyncSession]) -> bool:
    """Return True if session exposes a synchronous in_transaction() returning True."""
    in_tx_fn = getattr(session, "in_transaction", None)
    return callable(in_tx_fn) and not inspect.iscoroutinefunction(in_tx_fn) and (in_tx_fn() is True)


async def rollback_if_unowned_tx(session: Optional[AsyncSession], *, was_in_tx: bool) -> None:
    """Roll back only an implicit read snapshot opened by this helper, never a caller tx."""
    if not was_in_tx and session is not None and session_in_sync_transaction(session):
        try:
            await session.rollback()
        except Exception:
            logger.debug("Implicit read-snapshot rollback skipped")


async def safe_db_op(
    session: AsyncSession,
    operation: Callable,
    *args,
    default: Any = None,
    label: str = "db_op",
    nested: bool = False,
    **kwargs,
) -> Any:
    """Execute a DB operation with automatic rollback/savepoint isolation on failure.

    Prevents PendingRollbackError cascades. When `nested=True` is specified, wraps
    the operation in a SAVEPOINT (`session.begin_nested()`), ensuring that an inner
    failure rolls back ONLY to the savepoint without discarding uncommitted work
    in the outer parent transaction.

    Args:
        session: Active async session
        operation: Async callable that performs DB work
        default: Value to return on failure
        label: Human-readable label for logging
        nested: If True, uses session.begin_nested() (SAVEPOINT) to isolate from parent tx

    Returns:
        Operation result on success, `default` on failure.
    """
    if not getattr(session, "is_active", True):
        logger.warning(f"safe_db_op [{label}] skipped: session is inactive/closed.")
        return default

    if nested:
        try:
            async with isolated_savepoint(session):
                return await operation(session, *args, **kwargs)
        except asyncio.CancelledError:
            await _safe_rollback_and_expunge(session, label=label)
            raise
        except Exception as e:
            logger.warning(f"safe_db_op [{label}] nested sub-op failed (rolled back to savepoint): {e}")
            return default

    try:
        return await operation(session, *args, **kwargs)
    except asyncio.CancelledError:
        await _safe_rollback_and_expunge(session, label=label)
        raise
    except Exception as e:
        logger.warning(f"safe_db_op [{label}] failed: {e}")
        await _safe_rollback_and_expunge(session, label=label, log_error=True)
        return default


async def safe_nested_db_op(
    session: AsyncSession,
    operation: Callable,
    *args,
    default: Any = None,
    label: str = "nested_db_op",
    **kwargs,
) -> Any:
    """Convenience helper: Execute a DB operation isolated inside a SAVEPOINT.

    Guarantees that sub-operation failure never destroys parent transaction state.
    """
    return await safe_db_op(session, operation, *args, default=default, label=label, nested=True, **kwargs)


async def with_db_retry(
    operation: Callable[..., Coroutine[Any, Any, T]],
    *args: Any,
    max_retries: int = 3,
    base_delay: float = 0.05,
    max_delay: float = 0.5,
    label: str = "db_retry",
    **kwargs: Any,
) -> T:
    """Execute an asynchronous database operation with exponential backoff on transient lock collisions."""
    attempts = max(1, max_retries)
    attempt = 0
    while True:
        try:
            return await operation(*args, **kwargs)
        except OperationalError as oe:
            err_msg = str(oe).lower()
            if attempt < attempts - 1 and any(term in err_msg for term in ("locked", "busy", "timeout")):
                delay = min(base_delay * (2**attempt) + random.uniform(0.01, 0.05), max_delay)
                logger.warning(
                    f"with_db_retry [{label}] lock collision on attempt {attempt + 1}/{attempts}: {oe}. Retrying in {delay:.3f}s..."
                )
                await asyncio.sleep(delay)
                attempt += 1
                continue
            raise


async def safe_commit(session: AsyncSession, label: str = "commit") -> bool:
    """Commit an active transaction with guaranteed automatic rollback on failure.

    Guarantees clean rollback and expunge on failure, preventing PendingRollbackError cascades.
    Callers requiring full-transaction retries on SQLite lock collisions should wrap
    their unit of work with :func:`with_db_retry`.

    Returns:
        True if commit succeeded, False if failed and rolled back.
    """
    try:
        await session.commit()
        return True
    except asyncio.CancelledError:
        try:
            await asyncio.shield(session.rollback())
            await _safe_expunge_all(session)
        except Exception as rb_err:
            logger.debug("db_tx rollback cleanup skipped: %s", rb_err)
        raise
    except Exception as e:
        logger.warning(f"safe_commit [{label}] failed: {e}. Rolling back transaction cleanly.")
        try:
            await asyncio.shield(session.rollback())
            await _safe_expunge_all(session)
        except Exception as rb_err:
            logger.error(f"safe_commit [{label}] rollback failed: {rb_err}")
        return False


async def safe_upsert(
    session: AsyncSession,
    model: type,
    values: Dict[str, Any],
    index_elements: List[str],
    update_cols: Optional[List[str]] = None,
    extra_update_values: Optional[Dict[str, Any]] = None,
) -> None:
    """Execute an upsert statement compatible with PostgreSQL and SQLite.

    Uses native ON CONFLICT DO UPDATE when supported by dialect,
    falling back to check-and-update when dialect is unknown or custom.
    """
    from monika.infrastructure.database.domain_models.numeric_sync import (
        enrich_numeric_mirror_dict,
        mirrored_update_columns,
    )

    bind = getattr(session, "bind", None) or (session.get_bind() if hasattr(session, "get_bind") else None)
    dialect_name = getattr(getattr(bind, "dialect", None), "name", None)

    mirrored_values = enrich_numeric_mirror_dict(model, values)
    mirrored_extra = enrich_numeric_mirror_dict(model, extra_update_values) if extra_update_values else None
    cols_to_update = (
        mirrored_update_columns(model, update_cols)
        if update_cols is not None
        else [k for k in mirrored_values.keys() if k not in index_elements]
    )

    if dialect_name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        stmt = pg_insert(model).values(mirrored_values)
        set_dict: Dict[str, Any] = {col: getattr(stmt.excluded, col) for col in cols_to_update}
        if mirrored_extra:
            set_dict.update(mirrored_extra)
        stmt = stmt.on_conflict_do_update(index_elements=index_elements, set_=set_dict)
        await session.execute(stmt)
    elif dialect_name == "sqlite":
        from sqlalchemy.dialects.sqlite import insert as sqlite_insert

        stmt_sqlite = sqlite_insert(model).values(mirrored_values)
        set_dict = {col: getattr(stmt_sqlite.excluded, col) for col in cols_to_update}
        if mirrored_extra:
            set_dict.update(mirrored_extra)
        stmt_sqlite = stmt_sqlite.on_conflict_do_update(index_elements=index_elements, set_=set_dict)
        await session.execute(stmt_sqlite)
    else:
        filters = [getattr(model, col) == mirrored_values[col] for col in index_elements]
        existing = (await session.execute(select(model).where(*filters))).scalars().first()
        if existing:
            for col in cols_to_update:
                if col in mirrored_values:
                    setattr(existing, col, mirrored_values[col])
            if mirrored_extra:
                for col, val in mirrored_extra.items():
                    setattr(existing, col, val)
        else:
            session.add(model(**mirrored_values))


async def atomic_upsert_system_config(
    session: AsyncSession,
    key: str,
    value: str,
    description: Optional[str] = None,
) -> None:
    """Atomically upsert a key-value pair in SystemConfig table.

    Uses native ON CONFLICT (key) DO UPDATE to guarantee safety against concurrent race conditions.
    """
    from monika.infrastructure.database.models import SystemConfig

    await SystemConfig.upsert(session, key=key, value=value, description=description)


async def safe_bulk_upsert(
    session: AsyncSession,
    model: type,
    rows: List[Dict[str, Any]],
    index_elements: List[str],
    update_cols: Optional[List[str]] = None,
    extra_update_values: Optional[Dict[str, Any]] = None,
    chunk_size: int = 500,
) -> int:
    """Execute high-throughput Core bulk upsert without ORM identity_map overhead.

    Handles parameter chunking for SQLite limits and native PostgreSQL ON CONFLICT DO UPDATE.
    Returns the total count of rows upserted.
    """
    if not rows:
        return 0

    from monika.infrastructure.database.domain_models.numeric_sync import (
        enrich_numeric_mirror_dict,
        mirrored_update_columns,
    )

    bind = getattr(session, "bind", None) or (session.get_bind() if hasattr(session, "get_bind") else None)
    dialect_name = getattr(getattr(bind, "dialect", None), "name", None)

    mirrored_rows = [enrich_numeric_mirror_dict(model, r) for r in rows]
    mirrored_extra = enrich_numeric_mirror_dict(model, extra_update_values) if extra_update_values else None
    cols_to_update = (
        mirrored_update_columns(model, update_cols)
        if update_cols is not None
        else [k for k in mirrored_rows[0].keys() if k not in index_elements]
    )

    total_saved = 0
    safe_chunk = max(1, min(chunk_size, 1000))

    for i in range(0, len(mirrored_rows), safe_chunk):
        chunk = mirrored_rows[i : i + safe_chunk]
        if dialect_name == "postgresql":
            from sqlalchemy.dialects.postgresql import insert as pg_insert

            stmt = pg_insert(model).values(chunk)
            set_dict: Dict[str, Any] = {col: getattr(stmt.excluded, col) for col in cols_to_update}
            if mirrored_extra:
                set_dict.update(mirrored_extra)
            stmt = stmt.on_conflict_do_update(index_elements=index_elements, set_=set_dict)
            await session.execute(stmt)
        elif dialect_name == "sqlite":
            from sqlalchemy.dialects.sqlite import insert as sqlite_insert

            stmt_sqlite = sqlite_insert(model).values(chunk)
            set_dict = {col: getattr(stmt_sqlite.excluded, col) for col in cols_to_update}
            if mirrored_extra:
                set_dict.update(mirrored_extra)
            stmt_sqlite = stmt_sqlite.on_conflict_do_update(index_elements=index_elements, set_=set_dict)
            await session.execute(stmt_sqlite)
        else:
            for item in chunk:
                add_fn = getattr(session, "add", None)
                if callable(add_fn):
                    add_fn(model(**item))
        total_saved += len(chunk)

    return total_saved


safe_expunge_all = _safe_expunge_all
