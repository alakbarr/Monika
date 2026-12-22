"""Wave 14D tests closing exact residual gaps in emergency_manager, analysis_submission, paired_executor, and tranche_executor."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.execution.service import emergency_manager as em_mod
from monika.application.execution.service.executors import analysis_submission as as_mod
from monika.application.execution.service.executors import tranche_executor as te_mod
from monika.core.container import ServiceContainer
from monika.domain.ports.execution_store_port import ExecutionOrderStorePort, ExecutionSyncStorePort
from monika.domain.ports.notification_port import NotificationPort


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
async def test_emergency_manager_residual_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers 220-223, 232-233 (OutcomeLinker error), 378->383, 380->383 (no accounting_status attr),
    # 508->516 (no cancel_pending_orders_on_kill), 532 (ticket lock timeout), 537 & 786 (no get_ticket_lock)
    from monika.application.analysis.memory import outcome_linker as ol_mod

    container = ServiceContainer.get_instance()
    now = datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc)
    db_pos = SimpleNamespace(
        id=1,
        mt5_ticket=101,
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.1000,
        pnl=0.0,
        status="open",
        is_paper=False,
        analysis_id=77,
        opened_at=now,
        closed_at=now,
    )
    paper_pos = SimpleNamespace(
        id=2,
        mt5_ticket=202,
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.1000,
        pnl=0.0,
        status="open",
        is_paper=True,
        analysis_id=None,
        opened_at=now,
        closed_at=None,
    )

    class _NoCancelSync:
        async def get_position_by_ticket(self, _ticket: int, **_k: object) -> object:
            return db_pos

        async def list_open_positions(self, **_k: object) -> list[object]:
            return [paper_pos]

        async def claim_position_closed(self, **_k: object) -> bool:
            return True

        def add_activity_log(self, *_a: object, **_k: object) -> None:
            return None

        async def get_latest_price_close(self, *_a: object, **_k: object) -> float:
            return 1.1005

        def add_order_log(self, *_a: object, **_k: object) -> None:
            return None

        async def list_open_paper_trades(self, **_k: object) -> list[object]:
            return []

    fake_sync = MagicMock(spec=ExecutionSyncStorePort)
    fake_sync.get_position_by_ticket = AsyncMock(return_value=db_pos)
    fake_sync.list_open_positions = AsyncMock(return_value=[paper_pos])
    fake_sync.claim_position_closed = AsyncMock(return_value=True)
    fake_sync.cancel_pending_orders_on_kill = AsyncMock()
    fake_sync.add_activity_log = lambda *_a, **_k: None
    fake_sync.get_latest_price_close = AsyncMock(return_value=1.1005)
    fake_sync.add_order_log = lambda *_a, **_k: None
    fake_sync.list_open_paper_trades = AsyncMock(return_value=[])

    fake_order = MagicMock(spec=ExecutionOrderStorePort)
    fake_order.commit_tx = AsyncMock()
    fake_order.rollback_tx = AsyncMock()
    fake_order.open_transaction = lambda: _DummyTx()

    fake_notif = MagicMock(spec=NotificationPort)
    fake_notif.send_critical = AsyncMock()

    had_s, prev_s = _swap(container, "execution_sync_store", fake_sync)
    had_o, prev_o = _swap(container, "execution_order_store", fake_order)
    had_n, prev_n = _swap(container, "notification_port", fake_notif)
    monkeypatch.setattr(em_mod, "get_session", lambda **_k: _DummyTx())
    monkeypatch.setattr(em_mod, "claim_position_closed_safe", AsyncMock(return_value=True))
    monkeypatch.setattr(em_mod, "apply_live_ticket_close_accounting", AsyncMock(return_value=False))
    monkeypatch.setattr(
        ol_mod.OutcomeLinker,
        "process_closed_position",
        AsyncMock(side_effect=RuntimeError("linker fail")),
    )
    try:
        # Build minimal EmergencyManagerComponent with no get_ticket_lock override
        svc = em_mod.EmergencyManagerComponent.__new__(em_mod.EmergencyManagerComponent)
        svc.settings = {"paper_trading": {"enabled": True, "initial_balance": 10000.0}}
        svc.dry_run = False
        svc.gate = SimpleNamespace(update_risk_state=AsyncMock(), pause_trading=AsyncMock())
        svc.mt5 = SimpleNamespace(
            close_position=AsyncMock(return_value={"success": True, "profit": 5.0, "price": 1.1005}),
            get_open_positions=AsyncMock(return_value=[]),
            sync_positions_from_mt5=AsyncMock(),
        )
        svc.broker_adapter = None
        svc.execution_service = None
        svc._get_equity = AsyncMock(return_value=10005.0)
        svc.effect_gate = None

        res = await svc.close_position_by_ticket(101, requested_by="test", reason="manual")
        assert res["success"] is True

        # _close_paper_position without accounting_status attr: both known PnL (378->383) and None PnL (380->383)
        monkeypatch.setattr(em_mod, "compute_paper_position_pnl_usd", lambda **_k: 12.0)
        r_ok = await svc._close_paper_position(SimpleNamespace(), paper_pos, requested_by="t", reason="r")
        assert r_ok["success"] is True and not hasattr(paper_pos, "accounting_status")

        paper_pos2 = SimpleNamespace(**{**paper_pos.__dict__, "id": 3, "status": "open", "pnl": 0.0})
        monkeypatch.setattr(em_mod, "compute_paper_position_pnl_usd", lambda **_k: None)
        r_none = await svc._close_paper_position(SimpleNamespace(), paper_pos2, requested_by="t", reason="r")
        assert r_none["success"] is True and not hasattr(paper_pos2, "accounting_status")

        # kill_switch ticket lock timeout (532) — acquire re-entrant lock in a sibling task
        hold_ready = asyncio.Event()
        release_hold = asyncio.Event()

        async def _hold_lock() -> None:
            async with svc.get_ticket_lock(202):
                hold_ready.set()
                await release_hold.wait()

        holder = asyncio.create_task(_hold_lock())
        await hold_ready.wait()
        real_to = asyncio.timeout

        def _fast_to(sec: float | None):
            return real_to(0.01 if sec == 1.0 else sec)

        monkeypatch.setattr(em_mod.asyncio, "timeout", _fast_to)
        monkeypatch.setattr(
            em_mod,
            "resolve_port",
            lambda name, _cls: (
                _NoCancelSync()
                if name == "execution_sync_store"
                else (fake_order if name == "execution_order_store" else fake_notif)
            ),
        )
        try:
            k_res = await svc.kill_switch(reason="test_timeout")
            assert isinstance(k_res, dict)
        finally:
            release_hold.set()
            await holder
            monkeypatch.setattr(em_mod.asyncio, "timeout", real_to)

        # paper position with mt5_ticket=None and id=None hits lines 537 and 786
        paper_pos3 = SimpleNamespace(
            **{**paper_pos.__dict__, "id": None, "mt5_ticket": None, "status": "open", "pnl": 0.0}
        )
        fake_sync.list_open_positions = AsyncMock(return_value=[paper_pos3])
        monkeypatch.setattr(
            em_mod,
            "resolve_port",
            lambda name, _cls: (
                fake_sync
                if name == "execution_sync_store"
                else (fake_order if name == "execution_order_store" else fake_notif)
            ),
        )
        k_res2 = await svc.kill_switch(reason="test_nolock")
        assert isinstance(k_res2, dict)

        paper_pos4 = SimpleNamespace(
            **{**paper_pos.__dict__, "id": None, "mt5_ticket": None, "status": "open", "pnl": 0.0}
        )
        fake_sync.list_open_positions = AsyncMock(return_value=[paper_pos4])
        b_res = await svc.close_positions_batch(filter_type="all", requested_by="test", reason="batch")
        assert b_res["closed_count"] == 1
    finally:
        _restore(container, "execution_sync_store", had_s, prev_s)
        _restore(container, "execution_order_store", had_o, prev_o)
        _restore(container, "notification_port", had_n, prev_n)


@pytest.mark.asyncio
async def test_analysis_submission_leg_cap_and_tranche_rollback_cancel_err(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers analysis_submission.py:90 (leg cap fail), tranche_executor.py:517-524 (cancel error rollback)
    from monika.domain.risk.evaluators import _council_risk_helpers as crh_mod
    from monika.domain.risk import portfolio_correlation_gate as pcg_mod

    monkeypatch.setattr(pcg_mod, "fetch_open_exposure_positions", AsyncMock(return_value=[]))
    monkeypatch.setattr(crh_mod, "check_per_leg_position_cap", lambda *_a, **_k: (False, "leg cap hit"))

    sub = as_mod.AnalysisSubmissionComponent.__new__(as_mod.AnalysisSubmissionComponent)
    sub.settings = {"trading": {"risk": {"correlation_limit": 3}}}
    reason = await sub._check_concentration_recheck(
        object(), symbol="EURUSD", decision="buy", is_paper_mode=True, source_strategy_id="s", decision_source="edge"
    )
    assert reason == "leg cap hit"

    # tranche_executor.py:517-524
    container = ServiceContainer.get_instance()
    fake_order = MagicMock(spec=ExecutionOrderStorePort)
    fake_order.get_order_by_id = AsyncMock(return_value=SimpleNamespace(id=10, status=te_mod.OrderStatus.SUBMITTED))
    fake_order.commit_tx = AsyncMock(side_effect=RuntimeError("commit fail"))
    fake_order.rollback_tx = AsyncMock()
    had_o, prev_o = _swap(container, "execution_order_store", fake_order)
    try:
        tr = te_mod.TrancheOrderComponent.__new__(te_mod.TrancheOrderComponent)
        tr.settings = {}
        tr.dry_run = True
        tr.mt5 = SimpleNamespace(close_position=AsyncMock(return_value={"success": True}))
        tr._transition_order_state = AsyncMock()
        out = await tr._rollback_tranche_after_db_failure(
            session=SimpleNamespace(),
            order_store=fake_order,
            db_save_err=RuntimeError("db save fail"),
            legs=(("L1", 10, {"ticket": 101}),),
        )
        assert out["success"] is False
        assert fake_order.rollback_tx.await_count == 2
    finally:
        _restore(container, "execution_order_store", had_o, prev_o)
