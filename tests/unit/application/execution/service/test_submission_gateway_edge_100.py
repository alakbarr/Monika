"""Unit tests closing edge, signature-fallback, lock, and idempotency paths in submission_gateway."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.execution.service import submission_gateway as sg


class _AsyncLockCtx:
    def __init__(self, acquire_ok: bool = True, exit_raises: bool = False) -> None:
        self._acquire_ok = acquire_ok
        self._exit_raises = exit_raises

    async def __aenter__(self) -> bool:
        return self._acquire_ok

    async def __aexit__(self, _exc_type, _exc, _tb) -> None:
        if self._exit_raises:
            raise RuntimeError("unlock fail")


@pytest.mark.asyncio
async def test_transactional_advisory_lock_and_invoke_lock_fn_variants(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, dict]] = []

    def _full_lock(key: str, *, tx=None, wait_timeout: float = 0.0, upgrade_sqlite_write: bool = False):
        seen.append((key, {"tx": tx, "wait_timeout": wait_timeout, "upgrade_sqlite_write": upgrade_sqlite_write}))
        return _AsyncLockCtx(True)

    store_full = SimpleNamespace(acquire_advisory_lock=_full_lock)
    monkeypatch.setattr(sg, "resolve_port", lambda _name, _cls: store_full)
    async with sg.transactional_advisory_lock(object(), "k1", wait_timeout=1.5, upgrade_sqlite_write=True) as ok:
        assert ok is True
    assert seen[-1][1]["wait_timeout"] == 1.5 and seen[-1][1]["upgrade_sqlite_write"] is True

    # Store acquire_advisory_lock without optional kwargs
    store_min = SimpleNamespace(acquire_advisory_lock=lambda key, *, tx=None: _AsyncLockCtx(True))
    monkeypatch.setattr(sg, "resolve_port", lambda _name, _cls: store_min)
    async with sg.transactional_advisory_lock(object(), "k2") as ok:
        assert ok is True

    # inspect.signature raises ValueError -> fallback to fn(lock_key, tx=session)
    monkeypatch.setattr(sg.inspect, "signature", lambda _fn: (_ for _ in ()).throw(ValueError("no sig")))
    async with sg.transactional_advisory_lock(object(), "k3") as ok:
        assert ok is True
    monkeypatch.undo()

    # _invoke_lock_fn with _orig_db_advisory_lock, custom full, custom minimal, and signature error
    monkeypatch.setattr(sg, "resolve_port", lambda _name, _cls: store_full)
    async with sg._invoke_lock_fn(
        sg._orig_db_advisory_lock, object(), "k4", wait_timeout=0.5, upgrade_sqlite_write=True
    ) as ok:
        assert ok is True

    def _custom_full(sess, key, *, wait_timeout: float = 0.0, upgrade_sqlite_write: bool = False):
        return _AsyncLockCtx(wait_timeout == 0.25 and upgrade_sqlite_write is True)

    async with sg._invoke_lock_fn(_custom_full, object(), "k5", wait_timeout=0.25, upgrade_sqlite_write=True) as ok:
        assert ok is True

    def _custom_min(sess, key):
        return _AsyncLockCtx(True)

    async with sg._invoke_lock_fn(_custom_min, object(), "k6") as ok:
        assert ok is True

    monkeypatch.setattr(sg.inspect, "signature", lambda _fn: (_ for _ in ()).throw(TypeError("bad sig")))
    async with sg._invoke_lock_fn(_custom_min, object(), "k7") as ok:
        assert ok is True


@pytest.mark.asyncio
async def test_idempotency_gateway_fallbacks_and_error_guards(monkeypatch: pytest.MonkeyPatch) -> None:
    gw = sg.OrderSubmissionGateway
    await gw.mark_idempotency_completed(object(), "")
    await gw.mark_idempotency_failed(object(), "")
    await gw.mark_idempotency_ambiguous(object(), "")
    await gw.release_idempotency_if_unsettled(object(), "")

    monkeypatch.setattr(sg, "resolve_port", lambda _name, _cls: SimpleNamespace(idempotency=None))
    await gw.mark_idempotency_completed(None, "k1")
    await gw.mark_idempotency_failed(None, "k1", "err")
    await gw.mark_idempotency_ambiguous(None, "k1", "amb")
    await gw.release_idempotency_if_unsettled(None, "k1")

    pos_calls: list[tuple] = []

    class _PosCompletedGuard:
        async def mark_completed(self, key: str, ticket=None, **_kwargs):
            if _kwargs:
                raise TypeError("no kwargs")
            pos_calls.append((key, ticket))

    await gw.mark_idempotency_completed(_PosCompletedGuard(), "k_pos", ticket=123, metadata={"a": 1})
    assert pos_calls == [("k_pos", 123)]

    await gw.mark_idempotency_completed(SimpleNamespace(), "k_none", ticket=1)

    bad_fail = SimpleNamespace(mark_failed=AsyncMock(side_effect=RuntimeError("db down")))
    await gw.mark_idempotency_failed(bad_fail, "k_fail", "boom")

    fallback_amb = SimpleNamespace(mark_failed=AsyncMock())
    await gw.mark_idempotency_ambiguous(fallback_amb, "k_amb", "timeout")
    fallback_amb.mark_failed.assert_awaited_once_with("k_amb", "AMBIGUOUS_RECONCILE: timeout")
    bad_amb = SimpleNamespace(mark_ambiguous=AsyncMock(side_effect=RuntimeError("amb err")))
    await gw.mark_idempotency_ambiguous(bad_amb, "k_amb2", "timeout")

    bad_rel = SimpleNamespace(release_lock=AsyncMock(side_effect=RuntimeError("rel err")))
    await gw.release_idempotency_if_unsettled(bad_rel, "k_rel")


@pytest.mark.asyncio
async def test_acquire_symbol_locks_exec_mutex_contention_refresh_and_exit_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from monika.application.execution.service import order_executor as oe_mod

    class _BadReleaseMutex:
        def __init__(self) -> None:
            self.acquired = False

        async def acquire(self) -> None:
            self.acquired = True

        def release(self) -> None:
            raise RuntimeError("mutex release fail")

    mutex = _BadReleaseMutex()
    monkeypatch.setattr(oe_mod, "transactional_advisory_lock", lambda *_a, **_k: _AsyncLockCtx(True, exit_raises=True))
    monkeypatch.setattr(
        sg,
        "resolve_port",
        lambda _name, _cls: SimpleNamespace(refresh_tx_for_write=AsyncMock(side_effect=RuntimeError("wal busy"))),
    )
    async with sg.OrderSubmissionGateway.acquire_symbol_locks(
        object(),
        ["EURUSD"],
        include_portfolio_lock=True,
        exec_lock=mutex,
        auto_release_idempotency=False,
    ) as ok:
        assert ok is True and mutex.acquired is True

    lock_results = iter([True, False])
    monkeypatch.setattr(
        oe_mod,
        "transactional_advisory_lock",
        lambda *_a, **_k: _AsyncLockCtx(next(lock_results)),
    )
    monkeypatch.setattr(
        sg,
        "resolve_port",
        lambda _name, _cls: SimpleNamespace(refresh_tx_for_write=lambda **_k: None),
    )
    async with sg.OrderSubmissionGateway.acquire_symbol_locks(
        object(),
        ["EURUSD"],
        include_portfolio_lock=True,
        exec_lock=asyncio.Lock(),
        auto_release_idempotency=False,
    ) as ok:
        assert ok is False

    monkeypatch.setattr(oe_mod, "transactional_advisory_lock", lambda *_a, **_k: _AsyncLockCtx(True))
    monkeypatch.setattr(sg, "resolve_port", lambda _name, _cls: SimpleNamespace(refresh_tx_for_write=None))
    async with sg.OrderSubmissionGateway.acquire_symbol_locks(
        object(),
        ["EURUSD"],
        include_portfolio_lock=False,
        auto_release_idempotency=False,
    ) as ok:
        assert ok is True
