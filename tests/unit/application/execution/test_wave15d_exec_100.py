"""Wave 15D tests closing exact residual gaps in analysis_submission.py and paired_executor.py."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.execution.effect_gate import AbortRequested
from monika.application.execution.service.executors import analysis_submission as as_mod
from monika.application.execution.service.executors import paired_executor as pe_mod
from monika.application.execution.service.submission_gateway import OrderSubmissionGateway
from monika.domain.entities.order_status import OrderStatus
from monika.domain.ports.broker_gateway_port import BrokerGatewayPort


@asynccontextmanager
async def _locked(*_a: object, **_k: object):
    yield True


@pytest.mark.asyncio
async def test_analysis_submission_council_override_lock_conflict_and_intent_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers analysis_submission.py: 158-161, 462-472, 552->559, 556->559
    from monika.application.execution.service.executors import _analysis_order_builder as aob_mod

    now = datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc)
    fake_broker = MagicMock(spec=BrokerGatewayPort)

    class _SyncCommitStore:
        def __init__(self) -> None:
            self.added: list[object] = []

        def add_record(self, rec: SimpleNamespace, **_k: object) -> None:
            rec.id = 101
            self.added.append(rec)

        async def flush_tx(self, **_k: object) -> None:
            return None

        async def has_position_for_analysis(self, *_a: object, **_k: object) -> bool:
            return False

        async def count_active_exposure(self, **_k: object) -> tuple[int, int]:
            return (1, 0)

        def commit_sqlite_intent_if_durable(self, **_k: object) -> None:
            return None

    class _NoCommitStore:
        def add_record(self, rec: SimpleNamespace, **_k: object) -> None:
            rec.id = 102

        async def flush_tx(self, **_k: object) -> None:
            return None

        async def has_position_for_analysis(self, *_a: object, **_k: object) -> bool:
            return False

        async def count_active_exposure(self, **_k: object) -> tuple[int, int]:
            return (0, 0)

    def _make_ctx() -> object:
        return SimpleNamespace(
            start=now,
            symbol="EURUSD",
            decision="buy",
            sizing=SimpleNamespace(recommended_lots=0.1, is_valid=True, rejection_reasons=[]),
            verdict=SimpleNamespace(approved=True, checks_passed=["ok"], checks_failed=[], rejection_reasons=[]),
            order_type="market",
            entry_price=1.1000,
            sl_price=1.0950,
            tp_price=1.1100,
            max_spread_multiplier=2.0,
            comment="test",
            is_limit_or_stop=False,
        )

    def _make_analysis(aid: int) -> object:
        return SimpleNamespace(
            id=aid,
            symbol="EURUSD",
            decision="buy",
            source_strategy_id="macro_council",
            decision_source="macro_council",
            _trailing_override_json=None,
            _trade_meta={},
        )

    monkeypatch.setattr(aob_mod, "verify_pre_trade_evidence_assertions", AsyncMock(return_value=None))
    monkeypatch.setattr(OrderSubmissionGateway, "acquire_symbol_locks", _locked)
    monkeypatch.setattr(as_mod, "is_macro_council_source", lambda *_a, **_k: True)
    monkeypatch.setattr(as_mod, "extract_macro_council_scorecard", lambda _a: {"asset_class": "fx"})
    monkeypatch.setattr(as_mod, "build_macro_council_exit_override", lambda _ac: {"skip_trade_plan": True})

    store_sync = _SyncCommitStore()
    store_holder: dict[str, object] = {"order": store_sync}
    monkeypatch.setattr(
        as_mod,
        "resolve_port",
        lambda name, _cls: store_holder["order"] if name == "execution_order_store" else fake_broker,
    )
    try:
        sub = as_mod.AnalysisSubmissionComponent.__new__(as_mod.AnalysisSubmissionComponent)
        sub.settings = {"paper_trading": {"enabled": True}, "trading": {"risk": {"max_concurrent_positions": 5}}}
        sub.dry_run = True
        sub.broker_adapter = SimpleNamespace(submit_order=AsyncMock(return_value={"success": True, "ticket": 1}))
        sub.effect_gate = SimpleNamespace(admit=AsyncMock(side_effect=AbortRequested("stop")))
        sub._transition_order_state = AsyncMock()
        sub._check_concentration_recheck = AsyncMock(return_value=None)

        # Case 1: council override (158-161) + lock_conflict on 2nd check (462-472)
        calls = {"n": 0}

        async def _conflict_second(*_a: object, **_k: object) -> int | None:
            calls["n"] += 1
            return None if calls["n"] == 1 else 777

        monkeypatch.setattr(as_mod, "find_open_symbol_conflict", _conflict_second)
        ana1 = _make_analysis(1)
        res1 = await sub._submit_and_record_order(SimpleNamespace(), ana1, _make_ctx())
        assert ana1._trailing_override_json is not None
        assert "pre_mt5_duplicate_guard" in res1.risk_checks_failed

        # Case 2: sync commit_sqlite_intent_if_durable (556->559)
        monkeypatch.setattr(as_mod, "find_open_symbol_conflict", AsyncMock(return_value=None))
        res2 = await sub._submit_and_record_order(SimpleNamespace(), _make_analysis(2), _make_ctx())
        assert "effect_gate_aborted" in res2.risk_checks_failed

        # Case 3: store without commit_sqlite_intent_if_durable (552->559)
        store_holder["order"] = _NoCommitStore()
        res3 = await sub._submit_and_record_order(SimpleNamespace(), _make_analysis(3), _make_ctx())
        assert "effect_gate_aborted" in res3.risk_checks_failed
    finally:
        pass


@pytest.mark.asyncio
async def test_paired_executor_effect_gate_ambiguous_commit_and_dry_rollback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers paired_executor.py: 277->284, 281->284, 343, 365, 416->423, 420->423, 472, 495
    monkeypatch.setattr(OrderSubmissionGateway, "check_estop", staticmethod(lambda: None))
    monkeypatch.setattr(
        OrderSubmissionGateway,
        "acquire_idempotency",
        AsyncMock(return_value=(True, "idem-p", None)),
    )
    monkeypatch.setattr(OrderSubmissionGateway, "acquire_symbol_locks", _locked)
    mark_amb = AsyncMock()
    mark_fail = AsyncMock()
    monkeypatch.setattr(OrderSubmissionGateway, "mark_idempotency_ambiguous", mark_amb)
    monkeypatch.setattr(OrderSubmissionGateway, "mark_idempotency_failed", mark_fail)

    class _SyncCommitStore:
        def add_record(self, rec: object, **_k: object) -> None:
            return None

        async def flush_tx(self, **_k: object) -> None:
            return None

        async def commit_tx(self, **_k: object) -> None:
            return None

        def commit_sqlite_intent_if_durable(self, **_k: object) -> None:
            return None

    class _NoCommitStore:
        def add_record(self, rec: object, **_k: object) -> None:
            return None

        async def flush_tx(self, **_k: object) -> None:
            return None

        async def commit_tx(self, **_k: object) -> None:
            return None

    def _make_pair() -> tuple[object, object]:
        p = SimpleNamespace(
            id=1,
            symbol="EURUSD",
            decision="buy",
            entry_zone={"price": 1.1},
            stop_loss=1.09,
            take_profit=1.12,
            execution_status="",
            execution_notes="",
        )
        h = SimpleNamespace(
            id=2,
            symbol="GBPUSD",
            decision="sell",
            entry_zone={"price": 1.25},
            stop_loss=1.26,
            take_profit=1.23,
            execution_status="",
            execution_notes="",
        )
        return p, h

    def _make_svc(*, dry_run: bool, effect_gate: object, mt5: object) -> object:
        svc = pe_mod.PairedOrderComponent.__new__(pe_mod.PairedOrderComponent)
        svc.settings = {
            "paper_trading": {"enabled": True, "initial_balance": 10000.0},
            "trading": {"risk": {"max_concurrent_positions": 5}},
        }
        svc.dry_run = dry_run
        svc.broker_adapter = None
        svc.effect_gate = effect_gate
        svc.idempotency_guard = SimpleNamespace()
        svc.mt5 = mt5
        svc.sizer = SimpleNamespace(
            calculate_with_session=AsyncMock(
                side_effect=[
                    SimpleNamespace(
                        is_valid=True,
                        recommended_lots=0.1,
                        entry_price=1.1000,
                        stop_loss=1.0950,
                        take_profit=1.1100,
                        risk_amount_usd=100.0,
                        risk_percent=1.0,
                        rejection_reasons=[],
                    ),
                    SimpleNamespace(
                        is_valid=True,
                        recommended_lots=0.1,
                        entry_price=1.2500,
                        stop_loss=1.2550,
                        take_profit=1.2400,
                        risk_amount_usd=100.0,
                        risk_percent=1.0,
                        rejection_reasons=[],
                    ),
                ]
            )
        )
        svc.gate = SimpleNamespace(
            check=AsyncMock(return_value=SimpleNamespace(approved=True, rejection_reasons=[])),
            evaluate_proposal=AsyncMock(return_value=SimpleNamespace(approved=True, rejection_reasons=[])),
        )
        svc._count_open_positions = AsyncMock(return_value=0)
        svc._transition_order_state = AsyncMock()
        return svc

    mt5_info = SimpleNamespace(
        get_symbol_info=AsyncMock(
            return_value={"contract_size": 100000, "volume_step": 0.01, "volume_min": 0.01, "volume_max": 100.0}
        ),
        place_order=AsyncMock(return_value={"success": True, "ticket": 55, "price": 1.1}),
        close_position=AsyncMock(return_value={"success": True}),
    )

    pair_store_holder: dict[str, object] = {"order": _SyncCommitStore()}
    monkeypatch.setattr(pe_mod, "resolve_port", lambda _name, _cls: pair_store_holder["order"])
    try:
        # Case 1: LEG1 live with effect_gate=None (343) + sync commit (281->284) + ambiguous result (365)
        monkeypatch.setattr(OrderSubmissionGateway, "is_ambiguous_result", staticmethod(lambda _r: True))
        svc1 = _make_svc(dry_run=False, effect_gate=None, mt5=mt5_info)
        p1, h1 = _make_pair()
        r1 = await svc1.execute_paired_analyses(SimpleNamespace(), p1, h1, "pair-group-1", account_equity=10000.0)
        assert r1["success"] is False
        assert mark_amb.await_count == 1

        # Case 2: LEG1 fills in dry_run=True (effect_gate=None), then flip dry_run=False before LEG2 -> AbortRequested (472)
        monkeypatch.setattr(OrderSubmissionGateway, "is_ambiguous_result", staticmethod(lambda _r: False))
        svc2 = _make_svc(dry_run=True, effect_gate=None, mt5=mt5_info)

        async def _flip_live(_sess: object, _ord: object, status: OrderStatus, **_k: object) -> None:
            if status == OrderStatus.FILLED:
                svc2.dry_run = False

        svc2._transition_order_state = AsyncMock(side_effect=_flip_live)
        p2, h2 = _make_pair()
        r2 = await svc2.execute_paired_analyses(SimpleNamespace(), p2, h2, "pair-group-2", account_equity=10000.0)
        assert r2["success"] is False
        assert mt5_info.close_position.await_count == 1

        # Case 3: NoCommitStore (277->284 & 416->423) + dry_run=True LEG2 blocked by EffectGate -> dry rollback (495)
        pair_store_holder["order"] = _NoCommitStore()
        # Force LEG2 to fail via AbortRequested by monkeypatching OrderCreator? Better: dry_run=True, set effect_gate so LEG1 uses dry_run path and LEG2 triggers AbortRequested via format_node_order_comment?
        # Easier: flip svc3.dry_run=False? Wait: line 495 requires self.dry_run True on rollback! Flip dry_run inside format_node_order_comment on 2nd call!
        from monika.core.security import device_tokens as dt_mod

        orig_fmt = dt_mod.format_node_order_comment
        svc3 = _make_svc(dry_run=True, effect_gate=None, mt5=mt5_info)

        def _flip_for_leg2(tag: str, cmt: str) -> str:
            if "LEG2" in cmt:
                # Raise AbortRequested isn't caught from format_node_order_comment — instead trigger inside LEG2 try
                raise AbortRequested("leg2 abort")
            return orig_fmt(tag, cmt)

        monkeypatch.setattr(dt_mod, "format_node_order_comment", _flip_for_leg2)
        p3, h3 = _make_pair()
        r3 = await svc3.execute_paired_analyses(SimpleNamespace(), p3, h3, "pair-group-3", account_equity=10000.0)
        assert r3["success"] is False
        assert p3.execution_status != "orphan_emergency"
    finally:
        pass
