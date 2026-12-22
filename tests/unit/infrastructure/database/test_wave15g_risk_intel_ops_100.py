"""Wave 15G tests closing exact residual gaps in _risk_trade_queries.py and tool_trade_intel_repository_ops.py."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import IntegrityError

from monika.infrastructure.database import db as db_mod
from monika.infrastructure.database.repositories import _risk_trade_queries as rtq_mod
from monika.infrastructure.database.repositories.tool_trade_intel_repository_ops import (
    _ToolTradeIntelOpsComponent,
)


class _NestedTx:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *_a: object) -> None:
        return None


@asynccontextmanager
async def _lock_ok(*_a: object, **_k: object):
    yield True


def _res(*, scalar: object = None, scalars_all: list[object] | None = None, rowcount: int = 1) -> object:
    return SimpleNamespace(
        scalar_one_or_none=lambda: scalar,
        scalar_one=lambda: scalar,
        scalars=lambda: SimpleNamespace(all=lambda: scalars_all if scalars_all is not None else []),
        rowcount=rowcount,
    )


@pytest.mark.asyncio
async def test_risk_trade_queries_pg_for_update_integrity_race_and_override_mismatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers _risk_trade_queries.py: 535 (PG with_for_update), 549-550 (IntegrityError race),
    # 645 (expected_value mismatch returns None)
    monkeypatch.setattr(db_mod, "transactional_advisory_lock", _lock_ok)
    now = datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc)
    existing_state = SimpleNamespace(
        id=1,
        daily_pnl=-5.0,
        current_drawdown=-5.0,
        trading_paused=False,
        reason=None,
    )

    class _PgRaceSess:
        def __init__(self) -> None:
            self._n = 0
            self._flushes = 0

        def get_bind(self) -> object:
            return SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

        async def execute(self, *_a: object, **_k: object) -> object:
            self._n += 1
            if self._n == 1:
                return _res(scalar=None)
            return _res(scalar=existing_state)

        def begin_nested(self) -> _NestedTx:
            return _NestedTx()

        def add(self, _o: object) -> None:
            return None

        async def flush(self) -> None:
            self._flushes += 1
            if self._flushes == 1:
                raise IntegrityError("INSERT", {}, Exception("dup"))

        async def refresh(self, _o: object) -> None:
            return None

    out = await rtq_mod._write_risk_state_pnl_delta(
        SimpleNamespace(),
        _PgRaceSess(),
        pnl_delta=-10.0,
        equity=10000.0,
        max_daily_drawdown_pct=5.0,
        today_start=now,
    )
    assert out["daily_pnl"] == -5.0

    class _OverrideSess:
        def get_bind(self) -> object:
            return SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))

        async def execute(self, *_a: object, **_k: object) -> object:
            return _res(scalar=SimpleNamespace(key="risk_override", value='{"ok": true}'))

    res_ov = await rtq_mod._write_consume_risk_override(
        SimpleNamespace(),
        _OverrideSess(),
        expected_value='{"different": true}',
    )
    assert res_ov is None


@pytest.mark.asyncio
async def test_tool_trade_intel_repo_ops_batch_close_attrs_and_sql_recovery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers tool_trade_intel_repository_ops.py: 251->253 (no exit_reason attr),
    # 253->255 (no accounting_status attr), 275->271 (pt.pnl_pct is not None), 491-492 (aborted tx retry)
    from monika.infrastructure.database import safe_ops as safe_ops_mod

    now = datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc)
    pos_bare = SimpleNamespace(id=1, status="open", pnl=15.0, closed_at=None, analysis_id=42)
    pt_with_pct = SimpleNamespace(status="open", closed_at=None, exit_reason=None, pnl_pct=1.2, accounting_status="ok")

    class _BatchSess:
        def __init__(self) -> None:
            self._n = 0

        async def execute(self, *_a: object, **_k: object) -> object:
            self._n += 1
            if self._n == 1:
                return _res(scalars_all=[pos_bare])
            return _res(scalars_all=[pt_with_pct])

        async def commit(self) -> None:
            return None

    ops = _ToolTradeIntelOpsComponent()
    closed = await ops.close_open_positions_batch(
        tx=_BatchSess(),
        filter_type="all",
        closed_at=now,
        is_paper=True,
    )
    assert closed == 1
    assert not hasattr(pos_bare, "exit_reason")
    assert not hasattr(pos_bare, "accounting_status")
    assert pt_with_pct.accounting_status == "ok"

    # Line 491-492: _try_recover_aborted_tx succeeds once then succeeds on retry
    calls = {"n": 0}

    @asynccontextmanager
    async def _fake_sp(_s: object):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("aborted tx")
        yield

    from monika.infrastructure.database.models import Position

    monkeypatch.setattr(safe_ops_mod, "isolated_savepoint", _fake_sp)
    monkeypatch.setattr(safe_ops_mod, "is_aborted_tx_error", lambda _err: True)
    ops.get_table_model_map = lambda: {"positions": Position}
    ops.serialize_table_row = lambda *, row, columns: {"id": getattr(row, "id", 1)}

    class _QuerySess:
        async def execute(self, *_a: object, **_k: object) -> object:
            return _res(scalars_all=[SimpleNamespace(id=9)])

        async def rollback(self) -> None:
            return None

    res = await ops.read_table_records(tx=_QuerySess(), table_name="positions", limit=5, offset=0)
    assert res["status"] == "success" and calls["n"] == 2
