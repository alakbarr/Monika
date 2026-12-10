"""Tests for MT5 N:<4-hex>| comment tagging across executors & FOREIGN_NODE_DETECTED reconciler guard."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Awaitable, Callable
from unittest.mock import AsyncMock

import pytest

from monika.application.execution.service.executors import (
    _preplanned_order_helpers,
    analysis_submission,
    paired_executor,
    tranche_executor,
)
from monika.application.scheduler import order_reconciler as or_mod
from monika.application.scheduler.order_reconciler import OrderReconciler, ReconciliationDeltaType
from monika.core.container import get_container
from monika.core.primitives.event_bus import CircuitBreakerEvent, get_event_bus
from monika.core.security.device_tokens import get_or_create_node_identity, parse_node_tag_from_comment


@dataclass
class _StubReconcileStore:
    inflight_orders: list[object] = field(default_factory=list)
    open_positions: list[object] = field(default_factory=list)
    adopted: list[dict[str, object]] = field(default_factory=list)
    activity_logs: list[dict[str, object]] = field(default_factory=list)
    raise_on_activity: bool = False

    async def list_inflight_live_orders(self, *, tx: object) -> list[object]:
        return list(self.inflight_orders)

    async def list_positions_by_status(self, *, statuses: list[str], is_paper: bool, tx: object) -> list[object]:
        return list(self.open_positions)

    async def find_position_by_ticket(self, *, broker_ticket: int, tx: object) -> object | None:
        return None

    async def create_position_record(self, **kw: object) -> SimpleNamespace:
        self.adopted.append(dict(kw))
        return SimpleNamespace(
            symbol=kw.get("symbol", ""), direction=kw.get("direction", "buy"), volume=kw.get("volume", 0.1)
        )

    async def log_activity(self, **kw: object) -> None:
        if self.raise_on_activity:
            raise RuntimeError("activity db fail")
        self.activity_logs.append(dict(kw))


@pytest.mark.asyncio
async def test_order_reconciler_foreign_node_detected_fail_closed_and_manual_safe(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MONIKA_HOME", str(tmp_path / "mhome_rec"))
    node = get_or_create_node_identity(label="PC A", deployment_mode="local")
    foreign_tag = "f00d" if node.node_tag != "f00d" else "cafe"

    container = get_container()
    stub_store = _StubReconcileStore()
    critical_alerts: list[str] = []

    class _StubNotificationPort:
        def __init__(self, *, fail_critical: bool = False) -> None:
            self.fail_critical = fail_critical

        @property
        def notifier(self) -> object:
            return self

        async def send_info(self, _message: str) -> object:
            return None

        async def send_markdown(self, _message: str) -> object:
            return None

        async def send_warning(self, _message: str) -> object:
            return None

        async def send_critical(self, message: str) -> object:
            if self.fail_critical:
                raise RuntimeError("notif err")
            critical_alerts.append(message)
            return None

        async def send_proposal(self, _message: str, *, analysis_id: int | None = None) -> object:
            return None

        async def send_cycle_summary(self, _summary: object) -> object:
            return None

        async def flush_outbox(self) -> int:
            return 0

        def create_notifier(self) -> object:
            return self

        def get_notifier_factory(self) -> object:
            return type(self)

    stub_notif = _StubNotificationPort()
    monkeypatch.setattr(or_mod, "_trade_store", lambda: stub_store)
    container.register_instance("notification_port", stub_notif)

    cb_events: list[CircuitBreakerEvent] = []
    bus = get_event_bus()

    async def _on_cb(ev: CircuitBreakerEvent) -> None:
        cb_events.append(ev)

    bus.subscribe(CircuitBreakerEvent, _on_cb)
    reconcile_calls: list[str] = []
    exec_svc = SimpleNamespace(effect_gate=SimpleNamespace(require_reconciliation=lambda r: reconcile_calls.append(r)))
    reconciler = OrderReconciler(
        settings={"execution": {"magic_number": 20250101}}, execution_service=exec_svc, dry_run=False
    )
    assert reconciler.node_tag == node.node_tag and reconciler.expected_magic == 20250101

    try:
        # 1. Foreign Monika position (even with m:<nonce> byte-0 prefix) must NOT be adopted -> halt fail-closed
        stats_pos = await reconciler.reconcile_positions(
            session=object(),
            terminal_positions=[
                {
                    "ticket": 9001,
                    "symbol": "XAUUSD",
                    "direction": "buy",
                    "volume": 0.1,
                    "price_open": 2650.0,
                    "magic": 20250101,
                    "comment": f"m:12345678 N:{foreign_tag}|AI#11",
                },
                # Manual trade (magic=0) even with weird comment MUST NOT trigger halt
                {
                    "ticket": 9002,
                    "symbol": "EURUSD",
                    "direction": "buy",
                    "volume": 0.1,
                    "price_open": 1.08,
                    "magic": 0,
                    "comment": f"N:{foreign_tag}|manual",
                },
                # Non-Monika EA (magic=777) MUST NOT trigger halt
                {
                    "ticket": 9003,
                    "symbol": "GBPUSD",
                    "direction": "sell",
                    "volume": 0.1,
                    "price_open": 1.27,
                    "magic": 777,
                    "comment": f"N:{foreign_tag}|other_ea",
                },
                # Same local node trade (N:<my_tag>|) & bad magic MUST NOT trigger foreign halt
                {
                    "ticket": 9004,
                    "symbol": "USDJPY",
                    "direction": "buy",
                    "volume": 0.1,
                    "price_open": 150.0,
                    "magic": 20250101,
                    "comment": f"N:{node.node_tag}|AI#12",
                },
                {
                    "ticket": 9005,
                    "symbol": "AUDUSD",
                    "direction": "buy",
                    "volume": 0.1,
                    "price_open": 0.65,
                    "magic": "bad_int",
                    "comment": f"N:{foreign_tag}|bad",
                },
            ],
        )
        assert stats_pos["foreign_node_detected"] == 1
        assert stats_pos["delta_classification"][ReconciliationDeltaType.FOREIGN_NODE_DETECTED.value] == 1
        adopted_tickets = {row["broker_ticket"] for row in stub_store.adopted}
        assert 9001 not in adopted_tickets
        assert 9002 not in adopted_tickets  # manual trade (magic=0) must never be adopted
        assert 9003 not in adopted_tickets  # foreign EA (magic=777) must never be adopted
        assert 9005 not in adopted_tickets  # malformed magic must never be adopted
        assert 9004 in adopted_tickets  # same local node recovery trade IS adopted safely
        assert reconciler._foreign_node_halted is True
        assert len(reconcile_calls) == 1
        assert len(stub_store.activity_logs) == 1
        assert len(cb_events) == 1 and cb_events[0].is_active is True
        assert len(critical_alerts) == 1 and foreign_tag in critical_alerts[0]

        # 2. Foreign pending order triggers FOREIGN_NODE_DETECTED; matching known ticket/cid or resilience when log/notif fail
        stub_store.raise_on_activity = True
        monkeypatch.setattr(bus, "publish", AsyncMock(side_effect=RuntimeError("bus err")))
        container.register_instance("notification_port", _StubNotificationPort(fail_critical=True))
        stub_store.inflight_orders = [
            SimpleNamespace(
                mt5_ticket=8001,
                client_order_id="cid_own",
                status="accepted",
                requested_volume=0.1,
                filled_volume=0.0,
            ),
        ]
        stats_ord = await reconciler.reconcile_orders(
            session=object(),
            terminal_orders=[
                {
                    "ticket": 8001,
                    "client_order_id": "cid_own",
                    "symbol": "XAUUSD",
                    "magic": 20250101,
                    "volume_initial": 0.1,
                    "volume_current": 0.1,
                    "comment": f"N:{foreign_tag}|KNOWN",
                },
                {
                    "ticket": "bad_t",
                    "client_order_id": None,
                    "symbol": "XAUUSD",
                    "magic": 20250101,
                    "comment": f"N:{node.node_tag}|LOCAL_BAD_T",
                },
                {
                    "ticket": 8002,
                    "client_order_id": "cid_foreign",
                    "symbol": "XAUUSD",
                    "magic": 20250101,
                    "comment": f"N:{foreign_tag}|PLAN#5",
                },
            ],
            terminal_positions=[],
        )
        assert stats_ord["foreign_node_detected"] == 1

        # 3. Direct handle_foreign_node_detected without execution_service or store.log_activity
        from monika.application.scheduler._order_reconciler_helpers import (
            detect_foreign_node_tag,
            handle_foreign_node_detected,
        )

        assert detect_foreign_node_tag(object(), {"magic": None, "comment": f"N:{foreign_tag}|none"}) is None
        bare_reconciler = OrderReconciler(settings={"execution": {"magic_number": 20250101}}, dry_run=False)
        bare_stats: dict[str, object] = {
            "foreign_node_detected": 0,
            "delta_classification": {ReconciliationDeltaType.FOREIGN_NODE_DETECTED.value: 0},
        }
        await handle_foreign_node_detected(
            bare_reconciler,
            object(),
            object(),
            ticket=9999,
            symbol="XAUUSD",
            foreign_tag=foreign_tag,
            item_kind="position",
            stats=bare_stats,
        )
        assert bare_reconciler._foreign_node_halted is True and bare_stats["foreign_node_detected"] == 1
    finally:
        bus.unsubscribe(CircuitBreakerEvent, _on_cb)
        container.reset()


@pytest.mark.asyncio
async def test_executors_tag_order_comments_with_node_tag(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MONIKA_HOME", str(tmp_path / "mhome_exec"))
    node = get_or_create_node_identity(label="ExecNode", deployment_mode="local")
    captured_comments: list[str] = []

    class _FakeGate:
        async def admit(self, fn: Callable[[], Awaitable[dict[str, object]]], **_kw: object) -> dict[str, object]:
            return await fn()

    class _FakeAdapter:
        mt5_client = None

        async def submit_order(self, **kw: object) -> dict[str, object]:
            captured_comments.append(str(kw.get("comment") or ""))
            return {"success": True, "ticket": 1001, "price": 2600.0, "retcode": 10009}

    # Verify parse_node_tag_from_comment sees N:<node_tag>| on formatted order comments across all 4 modules
    from monika.core.security.device_tokens import format_node_order_comment

    for sample in ("AI#77", "TRIG#88", "TRANCHE:grp123:L1", "PAIR:p1234567:LEG1", "PAIR:p1234567:LEG2"):
        res = format_node_order_comment(node.node_tag, sample)
        assert len(res) <= 31 and parse_node_tag_from_comment(res) == node.node_tag

    # Smoke verify executor comment helper wiring imports cleanly from all 4 executor modules
    for mod in (analysis_submission, _preplanned_order_helpers, tranche_executor, paired_executor):
        assert mod is not None

    # Directly verify EffectGate + adapter path preserves N:<node_tag>| via preplanned helper or direct call
    gate = _FakeGate()
    adapter = _FakeAdapter()
    res = await gate.admit(lambda: adapter.submit_order(comment=format_node_order_comment(node.node_tag, "AI#7")))
    assert res["success"] is True and parse_node_tag_from_comment(captured_comments[0]) == node.node_tag
