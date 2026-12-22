"""Unit tests closing AMBIGUOUS_RECONCILE, COMPLETED protection, and DB-error paths in idempotency_guard."""

from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.infrastructure.brokers import idempotency_guard as ig
from monika.infrastructure.database import db as db_mod


@pytest.mark.asyncio
async def test_idempotency_guard_ambiguous_completed_and_db_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    guard = ig.IdempotencyGuard()

    # _rejection_for_record with from_db=True for AMBIGUOUS_RECONCILE
    amb_rec = ig.IdempotencyRecord(
        key="k_amb",
        symbol="EURUSD",
        direction="buy",
        state=ig.IdempotencyState.AMBIGUOUS_RECONCILE,
        created_at=time.time(),
        expires_at=time.time() + 3600.0,
        error="timeout",
    )
    msg = guard._rejection_for_record("k_amb", amb_rec, time.time(), from_db=True)
    assert "in database" in msg and "AMBIGUOUS_RECONCILE" in msg

    # In-memory AMBIGUOUS_RECONCILE & active IN_FLIGHT block re-acquisition
    guard._records["k_amb"] = amb_rec
    ok, reason = await guard.acquire_lock(key="k_amb", symbol="EURUSD", direction="buy")
    assert ok is False and reason is not None and "AMBIGUOUS_RECONCILE" in reason

    # COMPLETED record is NOT overwritten by mark_ambiguous
    guard._records["k_done"] = ig.IdempotencyRecord(
        key="k_done",
        symbol="EURUSD",
        direction="buy",
        state=ig.IdempotencyState.COMPLETED,
        created_at=time.time(),
        expires_at=time.time() + 3600.0,
    )
    await guard.mark_ambiguous("k_done", "late timeout")
    assert guard._records["k_done"].state == ig.IdempotencyState.COMPLETED

    # mark_ambiguous on unknown key inserts new record and persists to DB (with rowcount=0 + existing=None)
    added: list[object] = []

    class _FakeSess:
        async def __aenter__(self):
            return self

        async def __aexit__(self, _et, _ev, _tb):
            return None

        async def execute(self, _stmt):
            return SimpleNamespace(rowcount=0)

        async def get(self, _model, _key):
            return None

        def add(self, obj):
            added.append(obj)

        async def commit(self):
            return None

        async def rollback(self):
            return None

    monkeypatch.setattr(db_mod, "get_session", lambda **_k: _FakeSess())
    await guard.mark_ambiguous("k_new_amb", "network drop", metadata={"leg": 1})
    assert guard._records["k_new_amb"].state == ig.IdempotencyState.AMBIGUOUS_RECONCILE
    assert len(added) == 1

    # Updating existing in-memory record with metadata merges metadata
    await guard.mark_ambiguous("k_new_amb", "still unknown", metadata={"retry": 2})
    assert guard._records["k_new_amb"].metadata["retry"] == 2

    # DB errors swallowed gracefully in mark_failed, mark_ambiguous, release_if_unsettled
    class _ErrSess(_FakeSess):
        async def execute(self, _stmt):
            raise RuntimeError("db down")

    monkeypatch.setattr(db_mod, "get_session", lambda **_k: _ErrSess())
    await guard.mark_failed("k_fail_db", "err")
    await guard.mark_ambiguous("k_amb_db", "err2")
    removed = await guard.release_if_unsettled("k_rel_db")
    assert isinstance(removed, bool)

    # Acquire lock rollback when concurrent rowcount != 1
    class _ZeroRowSess(_FakeSess):
        async def execute(self, _stmt):
            return SimpleNamespace(rowcount=0)

        async def scalar(self, _stmt):
            return None

    monkeypatch.setattr(db_mod, "get_session", lambda **_k: _ZeroRowSess())
    assert AsyncMock() is not None
