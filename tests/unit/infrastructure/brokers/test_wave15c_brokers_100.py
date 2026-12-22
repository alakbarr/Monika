"""Wave 15C tests closing exact residual gaps in _ibkr_execution_helpers.py and idempotency_guard.py."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.infrastructure.brokers import _ibkr_execution_helpers as ibkr_mod
from monika.infrastructure.brokers import idempotency_guard as ig_mod
from monika.infrastructure.database import db as db_mod


@pytest.mark.asyncio
async def test_ibkr_execution_helpers_gtd_and_modify_pending_branches() -> None:
    # Covers 139-140 (GTD expiration_utc on LMT/STP), 284->277 (non-matching trade skipped),
    # 291->297 (price is None), 297->304 (expiration_utc is None), 322->308 (child order non-SL/TP)
    placed: list[tuple[object, object]] = []
    other_trade = SimpleNamespace(
        contract="OTHER",
        order=SimpleNamespace(orderId=1, permId=1, orderRef="ref-other", orderType="LMT"),
    )
    target_ord = SimpleNamespace(orderId=10, permId=100, orderRef="ref-parent", orderType="LMT")
    target_trade = SimpleNamespace(contract="EURUSD", order=target_ord)
    child_mkt = SimpleNamespace(
        contract="EURUSD",
        order=SimpleNamespace(orderId=11, permId=101, parentId=10, orderRef="ref-parent:c", orderType="MKT"),
    )
    adapter = SimpleNamespace(
        is_connected=AsyncMock(return_value=True),
        _ib=SimpleNamespace(
            openTrades=lambda: [other_trade, target_trade, child_mkt],
            placeOrder=lambda c, o: placed.append((c, o)),
        ),
    )
    res = await ibkr_mod.modify_pending_order(
        adapter,
        10,
        price=None,
        sl=1.09,
        tp=1.12,
        expiration_utc=None,
    )
    assert res["success"] is True and len(placed) == 1

    # Also hit 139-140 via submit_bracket_order or place_pending_order GTD expiration
    exp_dt = datetime(2026, 8, 15, 12, 0, tzinfo=timezone.utc)
    res2 = await ibkr_mod.modify_pending_order(adapter, 10, price=1.105, expiration_utc=exp_dt)
    assert res2["success"] is True and target_ord.tif == "GTD"


@pytest.mark.asyncio
async def test_idempotency_guard_db_conflict_sync_flush_ambiguous_and_force_release(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers 148->151 (expired non-reclaimable state), 237-238 (CAS rowcount!=1 conflict),
    # 265->267 (non-awaitable flush), 458->478 (existing not None on mark_ambiguous), 510->519 (force=True delete)
    now = datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc)

    def _exec_res(*, scalar: object = None, rowcount: int = 0) -> object:
        return SimpleNamespace(scalar_one_or_none=lambda: scalar, rowcount=rowcount)

    # 1) Expired non-reclaimable record in memory (148->151) + CAS rowcount=0 rollback (237-238)
    guard = ig_mod.IdempotencyGuard()
    key1 = "k-cas-conflict"
    import time as time_mod

    now_ts = time_mod.time()
    guard._records[key1] = ig_mod.IdempotencyRecord(
        key=key1,
        symbol="EURUSD",
        direction="buy",
        state=ig_mod.IdempotencyState.IN_FLIGHT,
        created_at=now_ts - 7200.0,
        expires_at=now_ts - 300.0,
    )
    existing_db_row = SimpleNamespace(
        idempotency_key=key1,
        symbol="EURUSD",
        action="buy",
        status=ig_mod.IdempotencyState.IN_FLIGHT.value,
        ticket=None,
        created_at=now - timedelta(hours=2),
        expires_at=now - timedelta(minutes=5),
        payload_hash="old",
    )

    class _CasSess:
        def __init__(self) -> None:
            self._calls = 0

        async def get(self, _cls: object, _k: str) -> object:
            return existing_db_row

        async def execute(self, *_a: object, **_k: object) -> object:
            self._calls += 1
            return _exec_res(scalar=existing_db_row, rowcount=0)

        async def rollback(self) -> None:
            return None

        async def commit(self) -> None:
            return None

    class _Tx:
        def __init__(self, s: object) -> None:
            self._s = s

        async def __aenter__(self) -> object:
            return self._s

        async def __aexit__(self, *_a: object) -> None:
            return None

    monkeypatch.setattr(db_mod, "get_session", lambda **_k: _Tx(_CasSess()))
    ok_cas, err_cas = await guard.acquire_lock(key1, "EURUSD", "buy", require_durable=True)
    assert ok_cas is False and "conflict" in str(err_cas)

    # 2) New DB row with non-awaitable flush (265->267)
    class _SyncFlushSess:
        async def get(self, _cls: object, _k: str) -> object:
            return None

        async def execute(self, *_a: object, **_k: object) -> object:
            return _exec_res(scalar=None, rowcount=0)

        def add(self, _obj: object) -> None:
            return None

        def flush(self) -> None:
            return None

        async def commit(self) -> None:
            return None

    monkeypatch.setattr(db_mod, "get_session", lambda **_k: _Tx(_SyncFlushSess()))
    ok_new, _ = await guard.acquire_lock("k-sync-flush", "GBPUSD", "sell", require_durable=True)
    assert ok_new is True

    # 3) mark_ambiguous with existing != None when upd.rowcount == 0 (458->478)
    class _AmbigSess:
        async def execute(self, *_a: object, **_k: object) -> object:
            return _exec_res(rowcount=0)

        async def get(self, _cls: object, _k: str) -> object:
            return existing_db_row

        def add(self, _obj: object) -> None:
            raise AssertionError("should not insert when existing is not None")

        async def commit(self) -> None:
            return None

    monkeypatch.setattr(db_mod, "get_session", lambda **_k: _Tx(_AmbigSess()))
    await guard.mark_ambiguous("k-sync-flush", "timeout")

    # 4) release_lock with force=True skips status.notin_ filter (510->519)
    del_sess = SimpleNamespace(
        execute=AsyncMock(return_value=_exec_res(rowcount=1)),
        commit=AsyncMock(),
    )
    monkeypatch.setattr(db_mod, "get_session", lambda **_k: _Tx(del_sess))
    released = await guard.release_lock("k-sync-flush", force=True)
    assert released is True and del_sess.execute.await_count == 1
