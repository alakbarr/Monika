"""Wave 16A tests closing exact residual gaps in _preplanned_order_helpers.py and multi_account_adapter.py."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.execution.effect_gate import AbortRequested
from monika.application.execution.service import multi_account_adapter as maa_mod
from monika.application.execution.service.executors import _preplanned_order_helpers as poh_mod
from monika.application.execution.service.executors import preplanned_executor as pe_mod
from monika.application.execution.service.submission_gateway import OrderSubmissionGateway
from monika.core.container import ServiceContainer
from monika.domain.ports.execution_store_port import ExecutionOrderStorePort


@asynccontextmanager
async def _locked(*_a: object, **_k: object):
    yield True


@pytest.mark.asyncio
async def test_preplanned_order_helpers_leg_cap_and_intent_commit_branches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers _preplanned_order_helpers.py: 277-278 (not leg_ok),
    # 391->398 (missing commit_sqlite_intent_if_durable), 395->398 (sync commit_sqlite_intent_if_durable)
    from monika.domain.risk.evaluators import _council_risk_helpers as crh_mod

    now = datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(OrderSubmissionGateway, "acquire_symbol_locks", _locked)
    monkeypatch.setattr(pe_mod, "resolve_effective_strategy_slot", lambda *_a, **_k: "s")
    monkeypatch.setattr(pe_mod, "find_open_symbol_conflict", AsyncMock(return_value=None))
    monkeypatch.setattr(poh_mod, "fetch_open_exposure_positions", AsyncMock(return_value=[]))

    class _SyncCommitStore:
        def add_record(self, rec: SimpleNamespace, **_k: object) -> None:
            rec.id = 10

        async def flush_tx(self, **_k: object) -> None:
            return None

        async def get_analysis_by_id(self, *_a: object, **_k: object) -> object:
            return None

        def commit_sqlite_intent_if_durable(self, **_k: object) -> None:
            return None

    class _NoCommitStore:
        def add_record(self, rec: SimpleNamespace, **_k: object) -> None:
            rec.id = 11

        async def flush_tx(self, **_k: object) -> None:
            return None

        async def get_analysis_by_id(self, *_a: object, **_k: object) -> object:
            return None

    store_holder: dict[str, object] = {"store": _SyncCommitStore()}
    monkeypatch.setattr(pe_mod, "resolve_port", lambda _n, _c: store_holder["store"])

    executor = SimpleNamespace(
        settings={"paper_trading": {"enabled": True}, "trading": {"risk": {"max_concurrent_positions": 5}}},
        dry_run=True,
        broker_adapter=SimpleNamespace(submit_order=AsyncMock(return_value={"success": True, "ticket": 1})),
        effect_gate=SimpleNamespace(admit=AsyncMock(side_effect=AbortRequested("stop"))),
        rate_throttler=None,
        gate=SimpleNamespace(
            check=AsyncMock(
                return_value=SimpleNamespace(
                    approved=True, checks_passed=["ok"], checks_failed=[], rejection_reasons=[]
                )
            ),
            evaluate_proposal=AsyncMock(
                return_value=SimpleNamespace(
                    approved=True, checks_passed=["ok"], checks_failed=[], rejection_reasons=[]
                )
            ),
        ),
        _count_open_positions=AsyncMock(return_value=0),
        _transition_order_state=AsyncMock(),
        _log_result=AsyncMock(),
    )
    sizing = SimpleNamespace(
        recommended_lots=0.1,
        entry_price=1.1000,
        stop_loss=1.0950,
        take_profit=1.1100,
        is_valid=True,
        rejection_reasons=[],
    )
    base_kw: dict[str, object] = {
        "session": SimpleNamespace(),
        "symbol": "EURUSD",
        "order_plan": {"confidence": 0.8, "confluence_score": 4},
        "trigger_id": None,
        "eff_analysis_id": None,
        "decision": "buy",
        "target_price": 1.1000,
        "current_price": 1.1000,
        "sl_price": 1.0950,
        "tp_price": 1.1100,
        "order_type": "market",
        "sizing": sizing,
        "account_equity": 10000.0,
        "start": now,
    }

    # Case 1: leg_ok=False hits 277-278
    monkeypatch.setattr(crh_mod, "check_per_leg_position_cap", lambda *_a, **_k: (False, "cap full"))
    res1 = await poh_mod.evaluate_gate_and_submit_preplanned(executor, **base_kw)
    assert "per_leg_position_cap" in res1.risk_checks_failed

    # Case 2: leg_ok=True with sync commit_sqlite_intent_if_durable (395->398)
    monkeypatch.setattr(crh_mod, "check_per_leg_position_cap", lambda *_a, **_k: (True, ""))
    res2 = await poh_mod.evaluate_gate_and_submit_preplanned(executor, **base_kw)
    assert res2.executed is False

    # Case 3: store without commit_sqlite_intent_if_durable (391->398)
    store_holder["store"] = _NoCommitStore()
    res3 = await poh_mod.evaluate_gate_and_submit_preplanned(executor, **base_kw)
    assert res3.executed is False


@pytest.mark.asyncio
async def test_multi_account_adapter_ambiguous_slave_and_abort_release_branches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers multi_account_adapter.py: 293 (ambiguous slave result),
    # 314->318 (sync release_if_unsettled), 317 (no release_if_unsettled -> release_lock)
    monkeypatch.setattr(OrderSubmissionGateway, "check_estop", staticmethod(lambda: None))
    monkeypatch.setattr(OrderSubmissionGateway, "is_ambiguous_result", staticmethod(lambda _r: True))
    mark_amb = AsyncMock()
    monkeypatch.setattr(OrderSubmissionGateway, "mark_idempotency_ambiguous", mark_amb)

    container = ServiceContainer.get_instance()
    fake_store = MagicMock(spec=ExecutionOrderStorePort)
    fake_store.record_slave_order_log = AsyncMock()
    had_o = container.has("execution_order_store")
    prev_o = container.get("execution_order_store") if had_o else None
    container.register_instance("execution_order_store", fake_store)

    req = SimpleNamespace(symbol="EURUSD", direction="buy", volume=0.1, price=1.1, comment="m")
    master = SimpleNamespace(
        submit_order=AsyncMock(return_value={"success": True, "ticket": 100}),
        get_account_info=AsyncMock(return_value={"equity": 10000.0}),
    )
    slave_amb = SimpleNamespace(
        get_account_info=AsyncMock(return_value={"equity": 10000.0, "free_margin": 9000.0}),
        submit_order=AsyncMock(return_value={"success": False, "error": "timeout"}),
    )

    class _SyncRelGuard:
        def __init__(self) -> None:
            self.released = 0

        def generate_key(self, **_k: object) -> str:
            return "k-base"

        async def acquire_lock(self, **_k: object) -> tuple[bool, str]:
            return True, ""

        async def mark_completed(self, *_a: object, **_k: object) -> None:
            return None

        async def mark_failed(self, *_a: object, **_k: object) -> None:
            return None

        def release_if_unsettled(self, _k: str) -> None:
            self.released += 1

    class _NoRelIfUnsettledGuard:
        def __init__(self) -> None:
            self.release_lock = AsyncMock()

        def generate_key(self, **_k: object) -> str:
            return "k-base"

        async def acquire_lock(self, **_k: object) -> tuple[bool, str]:
            return True, ""

        async def mark_completed(self, *_a: object, **_k: object) -> None:
            return None

        async def mark_failed(self, *_a: object, **_k: object) -> None:
            return None

    try:
        # Case 1: ambiguous slave outcome (293)
        g1 = _SyncRelGuard()
        ad1 = maa_mod.MultiAccountBrokerAdapter(
            master_adapter=master,
            slaves={"s1": slave_amb},
            idempotency_guard=g1,
        )
        r1 = await ad1.submit_order(req)
        assert r1["slaves_replicated"]["s1"]["success"] is False
        assert mark_amb.await_count == 1

        # Case 2: AbortRequested with sync release_if_unsettled (314->318)
        ad2 = maa_mod.MultiAccountBrokerAdapter(
            master_adapter=master,
            slaves={"s1": slave_amb},
            idempotency_guard=g1,
            effect_gate=SimpleNamespace(admit=AsyncMock(side_effect=AbortRequested("stop"))),
        )
        r2 = await ad2.submit_order(req)
        assert r2["slaves_replicated"]["s1"]["success"] is False and g1.released == 1

        # Case 3: AbortRequested without release_if_unsettled -> release_lock (317)
        g3 = _NoRelIfUnsettledGuard()
        ad3 = maa_mod.MultiAccountBrokerAdapter(
            master_adapter=master,
            slaves={"s1": slave_amb},
            idempotency_guard=g3,
            effect_gate=SimpleNamespace(admit=AsyncMock(side_effect=AbortRequested("stop"))),
        )
        r3 = await ad3.submit_order(req)
        assert r3["slaves_replicated"]["s1"]["success"] is False and g3.release_lock.await_count == 1
    finally:
        if had_o and prev_o is not None:
            container.register_instance("execution_order_store", prev_o)
