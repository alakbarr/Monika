"""Wave 11B tests closing edge coverage gaps in db.py and _sqlite_concurrency.py."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from sqlalchemy.ext.asyncio import AsyncSession

from monika.infrastructure.database import _sqlite_concurrency as sc_mod
from monika.infrastructure.database import db as db_mod


@pytest.mark.asyncio
async def test_sqlite_concurrency_guards_and_refresh(monkeypatch: pytest.MonkeyPatch) -> None:
    # Already-attached DML tracker early return (65)
    eng = SimpleNamespace(_monika_dml_tracker_attached=True)
    sc_mod.attach_sqlite_dml_tracker(eng)

    # refresh_sqlite_session_for_write guard branches (124, 128, 134, 137, 149-154)
    assert await sc_mod.refresh_sqlite_session_for_write(SimpleNamespace()) is False

    class _BaseSess(AsyncSession):
        new = ()
        dirty = ()
        deleted = ()

        def __init__(self, dialect: str = "sqlite", nested: bool = False, expire: bool = False) -> None:
            self._dialect = dialect
            self._nested = nested
            self.sync_session = SimpleNamespace(expire_on_commit=expire)
            self.commit = AsyncMock()

        def get_bind(self):
            return SimpleNamespace(dialect=SimpleNamespace(name=self._dialect), url="sqlite:///test.db")

        def in_nested_transaction(self) -> bool:
            return self._nested

        def in_transaction(self) -> bool:
            return True

        async def connection(self, execution_options=None):
            if execution_options:
                calls.append(dict(execution_options))
            return SimpleNamespace(sync_connection=SimpleNamespace(info={"has_dml_writes": False}))

    calls: list[dict] = []
    assert await sc_mod.refresh_sqlite_session_for_write(_BaseSess(dialect="postgresql")) is False
    assert await sc_mod.refresh_sqlite_session_for_write(_BaseSess(nested=True)) is False
    assert await sc_mod.refresh_sqlite_session_for_write(_BaseSess(expire=True)) is False

    # Also hit missing get_bind (124)
    class _NoBindSess(_BaseSess):
        get_bind = None

    assert await sc_mod.refresh_sqlite_session_for_write(_NoBindSess()) is False

    # Happy paths for both immediate_write=True and immediate_write=False (149-154)
    s_ok = _BaseSess()
    assert await sc_mod.refresh_sqlite_session_for_write(s_ok, immediate_write=True) is True
    assert await sc_mod.refresh_sqlite_session_for_write(s_ok, immediate_write=False) is True
    assert calls[0]["immediate_write"] is True and calls[1]["read_only"] is True


@pytest.mark.asyncio
async def test_db_advisory_lock_pg_wait_and_sqlite_cancel(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # PG advisory lock retry sleep then acquire (675)
    pg_results = iter([SimpleNamespace(scalar=lambda: False), SimpleNamespace(scalar=lambda: True)])
    pg_sess = SimpleNamespace(
        get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name="postgresql")),
        execute=AsyncMock(side_effect=lambda *_a, **_k: next(pg_results)),
    )
    async with db_mod.transactional_advisory_lock(pg_sess, "k_pg", wait_timeout=0.5) as ok_pg:
        assert ok_pg is True

    # SQLite FileLockGuard acquire failure returns False (734-735)
    from monika.core import paths as paths_mod
    from monika.core.primitives import file_lock as fl_mod

    monkeypatch.setattr(paths_mod, "get_data_dir", lambda: tmp_path)
    monkeypatch.setattr(db_mod, "refresh_sqlite_session_for_write", AsyncMock(return_value=True))

    class _CancelGuard:
        def __init__(self, *_a, cancel_event=None, **_k) -> None:
            self._cancel = cancel_event

        def __enter__(self):
            if self._cancel is not None:
                self._cancel.set()
            return self

        def __exit__(self, *_a) -> None:
            return None

    monkeypatch.setattr(fl_mod, "FileLockGuard", _CancelGuard)
    sq_sess = SimpleNamespace(get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name="sqlite")))
    async with db_mod.transactional_advisory_lock(sq_sess, "k_sq", wait_timeout=0.1) as ok_sq:
        assert ok_sq is False

    # close_db pops closed loop entry (755->753)
    class _ClosedLoop:
        def is_closed(self) -> bool:
            return True

    fake_loop = _ClosedLoop()
    db_mod._IN_MEMORY_EXECUTION_LOCKS[(fake_loop, 99999)] = asyncio.Lock()
    orig_eng = db_mod.engine
    db_mod.engine = None
    try:
        await db_mod.close_db()
    finally:
        db_mod.engine = orig_eng
    assert (fake_loop, 99999) not in db_mod._IN_MEMORY_EXECUTION_LOCKS
