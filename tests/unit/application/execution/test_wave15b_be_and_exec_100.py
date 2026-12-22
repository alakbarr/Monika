"""Wave 15B tests closing exact residual gaps in _position_breakeven_reconciler.py and tranche_executor.py."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.execution.service import _position_breakeven_reconciler as pbr_mod
from monika.application.execution.service import position_synchronizer as ps_mod
from monika.application.execution.service.executors import tranche_executor as te_mod
from monika.application.execution.service.submission_gateway import OrderSubmissionGateway
from monika.core.container import ServiceContainer
from monika.domain.ports.execution_store_port import ExecutionOrderStorePort, ExecutionSyncStorePort


class _DummyTx:
    async def __aenter__(self) -> object:
        return SimpleNamespace(commit=AsyncMock(), rollback=AsyncMock(), flush=AsyncMock())

    async def __aexit__(self, *_a: object) -> None:
        return None


def _swap(container: ServiceContainer, key: str, value: object) -> tuple[bool, object]:
    had = container.has(key)
    prev = container.get(key) if had else None
    container.register_instance(key, value)
    return had, prev


def _restore(container: ServiceContainer, key: str, had: bool, prev: object) -> None:
    if had and prev is not None:
        container.register_instance(key, prev)


@pytest.mark.asyncio
async def test_position_breakeven_reconciler_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers 117->121 (mt5_ticket is None), 119->121 (reloaded is None), 137-144 (sell fresh_sl <= BE),
    # 348->337 (bp mismatch loop continue), 426->420 (bo mismatch loop continue), 432->434 (pending_ticket None)
    container = ServiceContainer.get_instance()
    now = datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc)
    pos_no_ticket = SimpleNamespace(
        id=1,
        mt5_ticket=None,
        symbol="EURUSD",
        direction="sell",
        entry_price=1.1000,
        sl=1.1200,
        tp=1.0800,
        status="open",
        is_paper=True,
        analysis_id=None,
    )
    pos_sell_be = SimpleNamespace(
        id=2,
        mt5_ticket=202,
        symbol="EURUSD",
        direction="sell",
        entry_price=1.1000,
        sl=1.1200,
        tp=1.0800,
        status="open",
        is_paper=False,
        analysis_id=None,
    )
    pos_sell_fresh = SimpleNamespace(
        id=2,
        mt5_ticket=202,
        symbol="EURUSD",
        direction="sell",
        entry_price=1.1000,
        sl=1.0900,
        tp=1.0800,
        status="open",
        is_paper=False,
        analysis_id=None,
    )
    pos_no_reload = SimpleNamespace(
        id=3,
        mt5_ticket=303,
        symbol="EURUSD",
        direction="sell",
        entry_price=1.1000,
        sl=1.1200,
        tp=1.0800,
        status="open",
        is_paper=True,
        analysis_id=None,
    )

    fake_sync = MagicMock(spec=ExecutionSyncStorePort)
    fake_sync.list_open_positions = AsyncMock(return_value=[pos_no_ticket, pos_sell_be, pos_no_reload])
    fake_sync.get_position_by_ticket = AsyncMock(side_effect=lambda t, **_k: pos_sell_fresh if t == 202 else None)
    fake_sync.list_inflight_orders = AsyncMock(
        return_value=[
            SimpleNamespace(
                id=11,
                client_order_id="cid-missing",
                symbol="EURUSD",
                direction="buy",
                requested_volume=0.5,
                requested_price=1.1,
                analysis_id=None,
                mt5_ticket=None,
                is_paper=False,
                params_json=None,
                replay_policy="never",
            ),
            SimpleNamespace(
                id=12,
                client_order_id="cid-pend",
                symbol="GBPUSD",
                direction="buy",
                requested_volume=0.2,
                requested_price=1.25,
                analysis_id=None,
                mt5_ticket=None,
                is_paper=False,
                params_json=None,
                replay_policy="never",
            ),
        ]
    )
    fake_sync.ensure_reconciled_position = AsyncMock(return_value=True)
    fake_order = MagicMock(spec=ExecutionOrderStorePort)
    fake_order.commit_tx = AsyncMock()
    fake_order.open_transaction = lambda: _DummyTx()

    had_s, prev_s = _swap(container, "execution_sync_store", fake_sync)
    had_o, prev_o = _swap(container, "execution_order_store", fake_order)
    monkeypatch.setattr(ps_mod, "get_session", lambda **_k: _DummyTx())
    monkeypatch.setattr(ps_mod, "OrderLifecycleService", SimpleNamespace(transition_order_state=AsyncMock()))

    syncer = SimpleNamespace(
        settings={},
        dry_run=True,
        broker_adapter=None,
        mt5=SimpleNamespace(
            get_open_positions=AsyncMock(
                return_value=[{"ticket": 999, "symbol": "USDJPY", "direction": "sell", "volume": 0.1}]
            ),
            get_orders=AsyncMock(
                return_value=[
                    {"ticket": 888, "symbol": "USDJPY", "volume": 0.1},
                    {"ticket": None, "symbol": "GBPUSD", "volume": 0.2},
                ]
            ),
        ),
        _closing_tickets=set(),
    )
    try:
        res_be = await pbr_mod.apply_immediate_breakeven(syncer, False, symbol="EURUSD")
        assert any("already at/below BE" in str(s.get("reason", "")) for s in res_be["skipped"])

        res_rec = await pbr_mod.reconcile_inflight_orders(syncer)
        assert res_rec["reconciled"] == 1
        assert now.year == 2026
    finally:
        _restore(container, "execution_sync_store", had_s, prev_s)
        _restore(container, "execution_order_store", had_o, prev_o)


@pytest.mark.asyncio
async def test_tranche_executor_lock_fail_non_awaitable_commit_and_ambiguous(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers 146 (lock not acquired), 212->219 (no commit_sqlite_intent_if_durable),
    # 216->219 (non-awaitable commit_sqlite_intent_if_durable), 275 (no EffectGate), 304 (ambiguous leg1)
    from contextlib import asynccontextmanager

    container = ServiceContainer.get_instance()
    tr = te_mod.TrancheOrderComponent.__new__(te_mod.TrancheOrderComponent)
    tr.settings = {"paper_trading": {"enabled": False}}
    tr.dry_run = False
    tr.broker_adapter = None
    tr.effect_gate = None
    tr.idempotency_guard = SimpleNamespace()
    tr.gate = SimpleNamespace(
        check=AsyncMock(
            return_value=SimpleNamespace(approved=True, checks_passed=[], checks_failed=[], rejection_reasons=[])
        ),
        evaluate_proposal=AsyncMock(
            return_value=SimpleNamespace(approved=True, checks_passed=[], checks_failed=[], rejection_reasons=[])
        ),
    )
    tr.sizer = SimpleNamespace(
        calculate_with_session=AsyncMock(
            return_value=SimpleNamespace(
                is_valid=True,
                valid=True,
                recommended_lots=0.2,
                entry_price=1.1000,
                stop_loss=1.0950,
                take_profit=1.1100,
                risk_amount_usd=100.0,
                risk_percent=1.0,
                error=None,
                rejection_reason=None,
            )
        )
    )
    tr.mt5 = SimpleNamespace(place_order=AsyncMock())
    tr._transition_order_state = AsyncMock()
    tr._get_equity = AsyncMock(return_value=10000.0)

    analysis = SimpleNamespace(
        id=55,
        symbol="EURUSD",
        decision="buy",
        entry_price=1.1000,
        stop_loss=1.0900,
        take_profit=1.1200,
        pair_group_id=None,
        source_strategy_id="edge",
        decision_source="edge",
    )

    # 1) Lock acquisition fails -> line 146
    @asynccontextmanager
    async def _lock_false(*_a, **_k):
        yield False

    monkeypatch.setattr(OrderSubmissionGateway, "check_estop", staticmethod(lambda: None))
    monkeypatch.setattr(OrderSubmissionGateway, "acquire_idempotency", AsyncMock(return_value=(True, "idem-1", None)))
    monkeypatch.setattr(OrderSubmissionGateway, "acquire_symbol_locks", _lock_false)
    res_lock = await tr.execute_tranche_order(SimpleNamespace(), analysis, account_equity=10000.0)
    assert res_lock["success"] is False and "locked" in res_lock["reason"]

    # 2) Lock succeeds, order_store has NO commit_sqlite_intent_if_durable (212->219) + no EffectGate (275) + ambiguous leg1 (304)
    @asynccontextmanager
    async def _lock_true(*_a, **_k):
        yield True

    class _NoCommitStore:
        def add_record(self, _r: object, **_k: object) -> None:
            return None

        async def flush_tx(self, **_k: object) -> None:
            return None

        async def commit_tx(self, **_k: object) -> None:
            return None

        async def rollback_tx(self, **_k: object) -> None:
            return None

    fake_order_no = _NoCommitStore()
    monkeypatch.setattr(OrderSubmissionGateway, "acquire_symbol_locks", _lock_true)
    monkeypatch.setattr(OrderSubmissionGateway, "is_ambiguous_result", staticmethod(lambda _r: True))
    ambig_spy = AsyncMock()
    monkeypatch.setattr(OrderSubmissionGateway, "mark_idempotency_ambiguous", ambig_spy)
    monkeypatch.setattr(te_mod, "resolve_port", lambda *_a, **_k: fake_order_no)
    monkeypatch.setattr(
        te_mod.OrderCreator,
        "create_order",
        staticmethod(lambda **_k: SimpleNamespace(id=1, client_order_id="c1", status=te_mod.OrderStatus.ACCEPTED)),
    )
    had_o, prev_o = _swap(container, "execution_order_store", MagicMock(spec=ExecutionOrderStorePort))
    try:
        res_amb = await tr.execute_tranche_order(SimpleNamespace(), analysis, account_equity=10000.0)
        assert res_amb["success"] is False
        assert ambig_spy.await_count == 1

        # 3) Non-awaitable commit_sqlite_intent_if_durable (216->219)
        class _SyncCommitStore(_NoCommitStore):
            def commit_sqlite_intent_if_durable(self, **_k: object) -> bool:
                return False

        fake_order_sync = _SyncCommitStore()
        monkeypatch.setattr(te_mod, "resolve_port", lambda *_a, **_k: fake_order_sync)
        res_sync = await tr.execute_tranche_order(SimpleNamespace(), analysis, account_equity=10000.0)
        assert res_sync["success"] is False
    finally:
        _restore(container, "execution_order_store", had_o, prev_o)
