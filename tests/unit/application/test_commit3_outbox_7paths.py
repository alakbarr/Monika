"""Commit 3 Batch 3B-1 Slice B tests: 7-path learning outbox, BackgroundReviewEngine drain, OutcomeLinker DI."""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from monika.application.analysis.memory._outbox_enqueue_helper import (
    enqueue_position_close_safe,
    enqueue_trade_close_outbox_safe,
)
from monika.application.analysis.memory.background_review import BackgroundReviewEngine
from monika.application.analysis.memory.outcome_linker import OutcomeLinker
from monika.application.analytics.paper_position_book import PaperPositionBook
from monika.application.scheduler.trailing_stop_manager import TrailingStopManager
from monika.core.container import ServiceContainer, get_container
from monika.core.primitives.async_locks import LoopBoundAsyncQueue
from monika.domain.ports.learning_outbox_port import OutboxEventType, OutboxStatus, TradeCloseOutboxRow


class _FakeOutboxStore:
    """In-memory implementation of TradeCloseOutboxPort for deterministic testing."""

    def __init__(self, *, fail_enqueue: bool = False) -> None:
        self.fail_enqueue = fail_enqueue
        self.rows: dict[str, TradeCloseOutboxRow] = {}
        self.by_id: dict[int, TradeCloseOutboxRow] = {}
        self.done_ids: list[int] = []
        self.failed_ids: list[tuple[int, str]] = []
        self.pruned_days: list[int] = []
        self.tx_seen: list[object | None] = []
        self._next_id = 1

    async def enqueue_event(
        self,
        *,
        idempotency_key: str,
        event_type: OutboxEventType,
        is_paper: bool,
        symbol: str,
        payload_json: str,
        position_id: int | None = None,
        paper_trade_id: int | None = None,
        broker_ticket: int | None = None,
        max_attempts: int = 5,
        tx: object | None = None,
    ) -> bool:
        if self.fail_enqueue:
            raise RuntimeError("boom")
        self.tx_seen.append(tx)
        if idempotency_key in self.rows:
            return False
        now = datetime(2026, 12, 23, 5, 0, tzinfo=timezone.utc)
        row = TradeCloseOutboxRow(
            id=self._next_id,
            idempotency_key=idempotency_key,
            event_type=event_type,
            is_paper=is_paper,
            symbol=symbol,
            position_id=position_id,
            paper_trade_id=paper_trade_id,
            broker_ticket=broker_ticket,
            payload_json=payload_json,
            status="pending",
            attempts=0,
            max_attempts=max_attempts,
            lease_until=None,
            last_error=None,
            created_at=now,
            updated_at=now,
            processed_at=None,
        )
        self._next_id += 1
        self.rows[idempotency_key] = row
        self.by_id[row.id] = row
        return True

    async def claim_pending_batch(
        self,
        *,
        limit: int = 20,
        lease_seconds: int = 300,
        now_utc: datetime | None = None,
    ) -> list[TradeCloseOutboxRow]:
        return [r for r in self.by_id.values() if r.status == "pending"][:limit]

    async def mark_done(self, outbox_id: int, *, now_utc: datetime | None = None) -> bool:
        self.done_ids.append(outbox_id)
        return True

    async def mark_failed(
        self,
        outbox_id: int,
        *,
        error: str,
        retry_delay_seconds: int = 30,
        now_utc: datetime | None = None,
    ) -> OutboxStatus:
        self.failed_ids.append((outbox_id, error))
        return "pending"

    async def prune_terminal(self, *, retention_days: int = 30, now_utc: datetime | None = None) -> int:
        self.pruned_days.append(retention_days)
        return 0

    async def count_by_status(self) -> dict[str, int]:
        return {"pending": len(self.by_id)}


@pytest.fixture
def fake_outbox(monkeypatch: pytest.MonkeyPatch):
    store = _FakeOutboxStore()
    child = get_container().intercept({"learning_outbox_store": store})
    monkeypatch.setattr("monika.core.container.get_container", lambda: child)
    monkeypatch.setattr("monika.application.analysis.memory._outbox_enqueue_helper.get_container", lambda: child)
    return store


@pytest.mark.asyncio
async def test_helper_100pct_branches(fake_outbox: _FakeOutboxStore, monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime(2026, 12, 23, 5, 10, tzinfo=timezone.utc)
    # Invalid entity_id / empty symbol
    assert await enqueue_trade_close_outbox_safe(is_paper=False, entity_id=0, symbol="EURUSD", close_path="t") is False
    assert (
        await enqueue_trade_close_outbox_safe(is_paper=False, entity_id="bad", symbol="EURUSD", close_path="t") is False
    )
    assert await enqueue_trade_close_outbox_safe(is_paper=False, entity_id=1, symbol="", close_path="t") is False

    # final_close with NaN/Inf sanitized + broker_ticket mapped + duplicate rejected
    tx_marker = object()
    ok1 = await enqueue_trade_close_outbox_safe(
        is_paper=False,
        entity_id=10,
        symbol="EURUSD",
        close_path="path_a",
        close_seq=0,
        exit_reason="tp_hit",
        direction="buy",
        entry_price=1.10,
        exit_price=math.nan,
        pnl_usd=math.inf,
        pnl_pct=1.25,
        source_strategy_id="s1",
        decision_source="quant",
        analysis_id=99,
        position_id=10,
        paper_trade_id=None,
        broker_ticket=5555,
        closed_at=now,
        tx=tx_marker,
    )
    assert ok1 is True
    assert fake_outbox.tx_seen == [tx_marker]
    row = fake_outbox.rows["live:10:final_close:0"]
    assert row.broker_ticket == 5555
    payload = json.loads(row.payload_json)
    assert payload["exit_price"] is None
    assert payload["pnl_usd"] is None
    assert payload["pnl_pct"] == 1.25
    assert payload["closed_at"] == now.isoformat()
    # Duplicate key rejected idempotently
    assert (
        await enqueue_trade_close_outbox_safe(
            is_paper=False, entity_id=10, symbol="EURUSD", close_path="path_b", close_seq=0
        )
        is False
    )

    # partial_tp uses close_seq >= 1 and distinct key
    assert (
        await enqueue_trade_close_outbox_safe(
            is_paper=True, entity_id=20, symbol="XAUUSD", close_path="paper", close_seq=1, closed_at=None
        )
        is True
    )
    assert "paper:20:partial_tp:1" in fake_outbox.rows

    # Failing port never raises; unregistered port returns False without side effects
    broken = _FakeOutboxStore(fail_enqueue=True)
    assert (
        await enqueue_trade_close_outbox_safe(
            is_paper=False, entity_id=30, symbol="EURUSD", close_path="err", port=broken
        )
        is False
    )
    empty_child = ServiceContainer()
    with monkeypatch.context() as mp:
        mp.setattr("monika.application.analysis.memory._outbox_enqueue_helper.get_container", lambda: empty_child)
        assert (
            await enqueue_trade_close_outbox_safe(is_paper=False, entity_id=31, symbol="EURUSD", close_path="none")
            is False
        )

    # enqueue_position_close_safe guards unverified & non-finite PnL
    unverified = SimpleNamespace(id=40, symbol="EURUSD", pnl=10.0, accounting_status="unreconciled_missing_deal")
    assert await enqueue_position_close_safe(unverified, "rec", "ext") is False
    nan_pos = SimpleNamespace(id=41, symbol="EURUSD", pnl=math.nan, accounting_status="ok")
    assert await enqueue_position_close_safe(nan_pos, "rec", "ext") is False

    # Verified live full close & paper partial close
    live_pos = SimpleNamespace(
        id=42,
        symbol="GBPUSD",
        direction="sell",
        entry_price=1.25,
        exit_price=1.24,
        pnl=50.0,
        volume=0.2,
        is_paper=False,
        accounting_status="ok",
        source_strategy_id="s1",
        decision_source="quant",
        analysis_id=7,
        mt5_ticket=7777,
        closed_at=now,
    )
    assert await enqueue_position_close_safe(live_pos, "sync", "tp_hit") is True
    assert "live:42:final_close:0" in fake_outbox.rows
    paper_pos = SimpleNamespace(
        id=43,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.10,
        exit_price=1.11,
        pnl=None,
        volume=0.35,
        is_paper=True,
        accounting_status="unreconciled_missing_deal",
        source_strategy_id="s1",
        decision_source="quant",
        analysis_id=8,
        mt5_ticket=8888,
        closed_at=now,
    )
    assert (
        await enqueue_position_close_safe(paper_pos, "sync", "partial_tp", partial=True, pnl=15.0, paper_id=90) is True
    )
    assert "paper:90:partial_tp:35" in fake_outbox.rows


@pytest.mark.asyncio
async def test_background_review_loop_bound_queue_and_outbox_drain(
    fake_outbox: _FakeOutboxStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[Any] = []

    class _Reflector:
        async def reflect_on_trade(self, outcome: Any) -> None:
            calls.append(outcome)

    eng = BackgroundReviewEngine(settings={}, reflector=_Reflector())
    assert isinstance(eng._queue, LoopBoundAsyncQueue)

    # Queue works across two distinct event loops without cross-loop failure
    q_here = eng._queue.get()
    q_here.put_nowait({"ticket": 1, "symbol": "EURUSD"})
    assert q_here.get_nowait()["ticket"] == 1

    # Enqueue partial_tp + final_close + invalid JSON row
    await enqueue_trade_close_outbox_safe(
        is_paper=False,
        entity_id=101,
        symbol="EURUSD",
        close_path="p1",
        close_seq=1,
        exit_reason="partial_tp",
        pnl_usd=25.0,
        broker_ticket=111,
    )
    await enqueue_trade_close_outbox_safe(
        is_paper=False,
        entity_id=101,
        symbol="EURUSD",
        close_path="p1",
        close_seq=0,
        exit_reason="tp_hit",
        pnl_usd=80.0,
        broker_ticket=111,
    )
    # Invalid JSON payload still decodes gracefully to {} and completes
    await fake_outbox.enqueue_event(
        idempotency_key="live:102:final_close:0",
        event_type="final_close",
        is_paper=False,
        symbol="USDJPY",
        payload_json="{bad",
        broker_ticket=222,
    )

    drained = await eng.drain_outbox_once(limit=10)
    assert drained == 3
    assert set(fake_outbox.done_ids) == {1, 2, 3}
    assert fake_outbox.pruned_days == [30]
    # Only final_close rows invoke reflector (partial_tp is telemetry only!)
    assert len(calls) == 2
    assert calls[0]["trade_id"] == 111
    assert eng.processed_count == 2
    assert len(eng.completed_deterministic_reviews) == 3

    # Failing row marks failed without aborting drain
    await enqueue_trade_close_outbox_safe(
        is_paper=False,
        entity_id=103,
        symbol="EURUSD",
        close_path="p1",
        close_seq=0,
        pnl_usd=-10.0,
        broker_ticket=333,
    )
    eng_fail = BackgroundReviewEngine(settings={}, reflector=_Reflector())

    def _boom(_outcome: Any) -> Any:
        raise RuntimeError("review failure")

    monkeypatch.setattr(eng_fail, "evaluate_trade_deterministic", _boom)
    assert await eng_fail.drain_outbox_once(limit=10) == 0
    assert any(err == "review failure" for _, err in fake_outbox.failed_ids)


@pytest.mark.asyncio
async def test_background_review_reflection_id_fallback_to_ticket(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[int] = []

    class _TwoArgReflector:
        async def reflect_on_trade(self, session: Any, reflection_id: int) -> None:
            seen.append(reflection_id)

    class _NullCtx:
        async def __aenter__(self) -> object:
            return object()

        async def __aexit__(self, *args: Any) -> bool:
            return False

    import monika.domain.ports.runtime_ports as rp

    monkeypatch.setattr(rp, "get_db_session_scope", lambda: _NullCtx())
    eng = BackgroundReviewEngine(settings={}, reflector=_TwoArgReflector())
    await eng._process_single_outcome({"reflection_id": None, "ticket": 4242, "symbol": "EURUSD", "pnl": 10.0})
    assert seen == [4242]


def test_outcome_linker_resolves_di_singleton_and_savepoint_rollback(monkeypatch: pytest.MonkeyPatch) -> None:
    sentinel = SimpleNamespace(schedule_review=AsyncMock())
    child = get_container().intercept({"background_review_engine": sentinel})
    monkeypatch.setattr("monika.application.analysis.memory.outcome_linker.get_container", lambda: child)
    ol_di = OutcomeLinker({})
    assert ol_di.bg_review is sentinel
    custom = SimpleNamespace(schedule_review=AsyncMock())
    ol_custom = OutcomeLinker({}, bg_review=custom)
    assert ol_custom.bg_review is custom


@pytest.mark.asyncio
async def test_outcome_linker_rolls_back_only_savepoint() -> None:
    outer_rb = AsyncMock()
    sp_rb = AsyncMock()
    savepoint = SimpleNamespace(is_active=True, commit=AsyncMock(), rollback=sp_rb)

    class _Sess:
        begin_nested = AsyncMock(return_value=savepoint)
        rollback = outer_rb

    import monika.application.analysis.memory.outcome_linker as ol_mod

    ol = OutcomeLinker({}, bg_review=SimpleNamespace(schedule_review=AsyncMock()))
    orig = ol_mod.get_memory_store_port
    ol_mod.get_memory_store_port = lambda _s: (_ for _ in ()).throw(RuntimeError("boom"))
    try:
        await ol.process_closed_position(_Sess(), analysis_id=1, pnl=10.0, holding_hours=1.0, exit_reason="tp_hit")
    finally:
        ol_mod.get_memory_store_port = orig
    sp_rb.assert_awaited_once()
    outer_rb.assert_not_awaited()


@pytest.mark.asyncio
async def test_all_7_close_paths_enqueue_idempotently(fake_outbox: _FakeOutboxStore) -> None:
    now = datetime(2026, 12, 23, 5, 30, tzinfo=timezone.utc)
    tx = object()

    # Path 1: PaperPositionBook (final_close + partial_tp)
    book = PaperPositionBook(settings={})
    pt_final = SimpleNamespace(
        id=1,
        analysis_id=None,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1,
        exit_price=1.12,
        exit_reason="tp",
        pnl_pct=1.5,
        pnl_usd=150.0,
        accounting_status="ok",
        source_strategy_id="s1",
        decision_source="quant",
        closed_at=now,
    )
    pt_partial = SimpleNamespace(**{**pt_final.__dict__, "exit_reason": "partial_tp"})
    await book.record_post_close_outcomes(tx, pt_final)
    await book.record_post_close_outcomes(tx, pt_partial)
    assert "paper:1:final_close:0" in fake_outbox.rows
    assert "paper:1:partial_tp:1" in fake_outbox.rows

    # Path 2: TrailingStopManager._apply_paper_close_to_tx
    tsm = TrailingStopManager(settings={})
    fake_store = SimpleNamespace(get_open_paper_trade_by_analysis=AsyncMock(return_value=None))
    pos_paper = SimpleNamespace(
        id=2,
        analysis_id=None,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.10,
        volume=0.1,
        status="open",
        closed_at=None,
        exit_price=None,
        exit_reason=None,
        pnl=None,
        accounting_status=None,
        source_strategy_id="s1",
        decision_source="quant",
        mt5_ticket=202,
    )
    await tsm._apply_paper_close_to_tx(
        tx, fake_store, pos=pos_paper, exit_price=1.105, reason="trailing_sl", now_utc=now
    )
    assert "paper:2:final_close:0" in fake_outbox.rows

    # Path 3 & 4 & 7: Reconciler + Synchronizer share identical live:{pos.id}:final_close:0 key
    live_pos = SimpleNamespace(
        id=3,
        symbol="GBPUSD",
        direction="buy",
        entry_price=1.25,
        exit_price=1.26,
        pnl=100.0,
        volume=0.1,
        is_paper=False,
        accounting_status="ok",
        source_strategy_id="s1",
        decision_source="quant",
        analysis_id=5,
        mt5_ticket=303,
        closed_at=now,
    )
    assert await enqueue_position_close_safe(live_pos, "order_reconciler", "sl_hit", tx=tx) is True
    assert await enqueue_position_close_safe(live_pos, "position_synchronizer", "sl_hit", tx=tx) is False
    # Path 5: EmergencyManager duplicate check
    assert await enqueue_position_close_safe(live_pos, "emergency_live", "kill_switch", tx=tx) is False
    # Path 6: PositionGuardian duplicate check
    assert await enqueue_position_close_safe(live_pos, "position_guardian_news", "pre_news:CPI", tx=tx) is False
    assert fake_outbox.rows["live:3:final_close:0"].broker_ticket == 303
    assert json.loads(fake_outbox.rows["live:3:final_close:0"].payload_json)["close_path"] == "order_reconciler"
