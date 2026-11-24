"""Unit & SQLite integration tests for Targeted Event Store (H5)."""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from monika.infrastructure.database.event_store import TradingEventStore
from monika.infrastructure.database.models import TradingEvent


@pytest.mark.asyncio
async def test_h5_event_store_emit_and_get_chain(db_session: AsyncSession) -> None:
    """Emit parent & child events into real SQLite DB and verify causal chain retrieval."""
    event_id1 = await TradingEventStore.emit(
        session=db_session,
        event_type="cycle.started",
        payload={"cycle_id": "c_123", "symbols": ["EURUSD"]},
        correlation_id="c_123",
        actor="cycle_scheduler",
    )
    assert isinstance(event_id1, str) and len(event_id1) == 36

    event_id2 = await TradingEventStore.emit(
        session=db_session,
        event_type="risk.verdict",
        payload={"approved": True, "recommended_lots": 0.15},
        correlation_id="c_123",
        causation_id=event_id1,
        actor="risk_gate",
    )
    assert isinstance(event_id2, str) and len(event_id2) == 36
    await db_session.commit()

    chain = await TradingEventStore.get_chain(db_session, correlation_id="c_123")
    assert [e.id for e in chain] == [event_id1, event_id2]
    assert chain[0].correlation_id == "c_123"
    assert chain[0].causation_id is None
    assert chain[0].payload["symbols"] == ["EURUSD"]
    assert chain[1].causation_id == event_id1
    assert chain[1].actor == "risk_gate"


@pytest.mark.asyncio
async def test_h5_event_store_error_handling_and_sync_savepoint() -> None:
    """Cover non-nested begin_nested branch and strict vs non-strict flush failure handling."""

    class SyncSavepointSession:
        def __init__(self, fail_flush: bool = False) -> None:
            self.added: list[TradingEvent] = []
            self._fail_flush = fail_flush

        def begin_nested(self) -> object:
            return object()  # No __aenter__ -> exercises else branch

        def add(self, item: TradingEvent) -> None:
            self.added.append(item)

        async def flush(self) -> None:
            if self._fail_flush:
                raise RuntimeError("db flush failed")

    ok_sess: Any = SyncSavepointSession(fail_flush=False)
    ev_id = await TradingEventStore.emit(
        session=ok_sess,
        event_type="cycle.sync_path",
        payload={"ok": True},
        correlation_id="c_sync",
    )
    assert len(ev_id) == 36 and len(ok_sess.added) == 1

    fail_sess: Any = SyncSavepointSession(fail_flush=True)
    # Non-strict event returns empty string instead of raising
    res = await TradingEventStore.emit(
        session=fail_sess,
        event_type="cycle.non_strict",
        payload={"ok": False},
        correlation_id="c_fail",
    )
    assert res == ""

    # Strict event (risk.*/order.*/kill_switch*) re-raises failure
    with pytest.raises(RuntimeError, match="db flush failed"):
        await TradingEventStore.emit(
            session=fail_sess,
            event_type="risk.strict_fail",
            payload={"blocked": True},
            correlation_id="c_strict",
        )

    class AsyncBeginNestedSession:
        def __init__(self) -> None:
            self.added: list[TradingEvent] = []

        async def begin_nested(self) -> object:
            return object()

        def add(self, item: TradingEvent) -> None:
            self.added.append(item)

        async def flush(self) -> None:
            return None

    async_bn: Any = AsyncBeginNestedSession()
    ev_coro = await TradingEventStore.emit(
        session=async_bn,
        event_type="cycle.async_bn",
        payload={"ok": True},
        correlation_id="c_async_bn",
    )
    assert len(ev_coro) == 36 and len(async_bn.added) == 1
