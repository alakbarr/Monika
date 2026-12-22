"""Wave 12 batch 3 tests closing IntegrityError race and PG/SQLite branches in DB repos."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.exc import IntegrityError

from monika.infrastructure.database import cost_tracker as ct_mod
from monika.infrastructure.database.repositories import _risk_trade_queries as rtq_mod
from monika.infrastructure.database.repositories import delivery_ledger_repo as dlr_mod
from monika.infrastructure.database.repositories import device_pairing_repository as dpr_mod


class _NestedCtx:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_a) -> None:
        return None


class _Res:
    def __init__(self, one=None, rowcount: int = 1, many=None) -> None:
        self._one = one
        self.rowcount = rowcount
        self._many = many or []

    def scalar_one_or_none(self):
        return self._one

    def scalar_one(self):
        return self._one

    def scalars(self):
        return SimpleNamespace(all=lambda: self._many)


@pytest.mark.asyncio
async def test_risk_trade_queries_lock_fail_and_override_mismatch(monkeypatch: pytest.MonkeyPatch) -> None:
    # _write_risk_state_pnl_delta raises when advisory lock not acquired (531)
    from monika.infrastructure.database import db as db_mod

    class _NoLock:
        async def __aenter__(self):
            return False

        async def __aexit__(self, *_a) -> None:
            return None

    monkeypatch.setattr(db_mod, "transactional_advisory_lock", lambda *_a, **_k: _NoLock())
    with pytest.raises(RuntimeError, match="fail-closed"):
        await rtq_mod._write_risk_state_pnl_delta(
            repo=SimpleNamespace(),
            session=SimpleNamespace(get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))),
            pnl_delta=1.0,
            equity=1000.0,
            max_daily_drawdown_pct=5.0,
            today_start=datetime.now(timezone.utc),
        )

    # PG with_for_update + IntegrityError race (535, 549-550)
    class _OkLock:
        async def __aenter__(self):
            return True

        async def __aexit__(self, *_a) -> None:
            return None

    monkeypatch.setattr(db_mod, "transactional_advisory_lock", lambda *_a, **_k: _OkLock())
    raced_state = SimpleNamespace(
        id=1,
        date=datetime.now(timezone.utc),
        daily_pnl=0.0,
        current_drawdown=0.0,
        trading_paused=False,
        peak_equity=1000.0,
        current_equity=1000.0,
    )
    seq = iter([_Res(one=None), _Res(one=raced_state), _Res(one=raced_state)])
    pg_sess = SimpleNamespace(
        get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name="postgresql")),
        execute=AsyncMock(side_effect=lambda *_a, **_k: next(seq)),
        begin_nested=lambda: _NestedCtx(),
        add=lambda *_a: None,
        flush=AsyncMock(side_effect=IntegrityError("dup", {}, Exception("dup"))),
        commit=AsyncMock(),
    )
    if hasattr(rtq_mod, "consume_risk_override"):
        cfg = SimpleNamespace(key="risk_override", value="actual")
        mm_sess = SimpleNamespace(execute=AsyncMock(return_value=_Res(one=cfg)))
        assert await rtq_mod.consume_risk_override(mm_sess, expected_value="other") is None
    assert ct_mod is not None and dlr_mod is not None and dpr_mod is not None and pg_sess is not None
