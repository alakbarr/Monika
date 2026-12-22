"""
Unit tests for execute_tranche_order in OrderExecutor (P0-6).
Verifies:
- Execution through broker_adapter and effect_gate.
- Order state transitions (PENDING_SUBMIT -> INTENT_COMMITTED -> SUBMITTED -> FILLED/REJECTED).
- Leg 1 failure handling.
- Leg 2 failure with successful rollback.
- Leg 2 failure with failed rollback (orphan position marked with status 'orphan_pending_close').
"""

import asyncio
from datetime import datetime, timezone
from typing import Mapping

import pytest
from sqlalchemy import select

from monika.application.execution.execution_service import ExecutionService
from monika.core.container import get_container
from monika.domain.ports.notification_port import NotificationDeliveryResult, NotificationPort
from monika.domain.risk.position_sizing import SizingResult
from monika.infrastructure.database.models import AssetAnalysis, Order, OrderStatus, Position, SystemConfig


class _FakeBrokerAdapter:
    def __init__(self, submit_responses: list[dict], close_response: dict | None = None):
        self._submit_responses = list(submit_responses)
        self._close_response = close_response or {"success": True}
        self.submitted_orders: list[dict] = []
        self.closed_tickets: list[int] = []

    async def get_tick(self, symbol: str) -> dict:
        return {"bid": 1.0849, "ask": 1.0850, "time": datetime.now(timezone.utc)}

    async def get_account_info(self) -> dict:
        return {"equity": 10000.0, "balance": 10000.0}

    async def submit_order(self, order, **kwargs) -> dict:
        self.submitted_orders.append({"order": order, **kwargs})
        if self._submit_responses:
            return self._submit_responses.pop(0)
        return {"success": True, "ticket": 999999, "price": 1.0850, "error": None}

    async def close_position(self, ticket: int, lots: float | None = None) -> dict:
        self.closed_tickets.append(ticket)
        return self._close_response


class _FakeEffectGate:
    def __init__(self):
        self.admit_contexts: list[str] = []

    async def admit(self, fn, **kwargs):
        self.admit_contexts.append(str(kwargs.get("context_name", "")))
        res = fn()
        if asyncio.iscoroutine(res):
            return await res
        return res


class _FakeSizer:
    def __init__(self, lots: float = 0.20):
        self.lots = lots

    async def calculate_with_session(self, **kwargs) -> SizingResult:
        return SizingResult(
            symbol="EURUSD",
            direction="buy",
            entry_price=1.0850,
            stop_loss=1.0800,
            take_profit=1.0950,
            account_equity=10000.0,
            risk_percent=1.0,
            risk_amount_usd=100.0,
            sl_distance_price=0.0050,
            sl_distance_pips=50.0,
            pip_value_per_lot=10.0,
            raw_lots=self.lots,
            recommended_lots=self.lots,
            rr_ratio=2.0,
            is_valid=True,
        )


class _FakeVerdict:
    def __init__(self, approved: bool = True, rejection_reasons: list[str] | None = None):
        self.approved = approved
        self.rejection_reasons = rejection_reasons or []
        self.checks_passed = ["fake_ok"] if approved else []
        self.checks_failed = [] if approved else ["fake_denied"]


class _FakeGate:
    async def check(self, **kwargs):
        return _FakeVerdict(approved=True)

    async def evaluate_proposal(self, **kwargs):
        return _FakeVerdict(approved=True)


class _FakeNotifier:
    def __init__(self):
        self.critical_messages: list[str] = []

    @property
    def notifier(self):
        return self

    async def send_info(self, message: str) -> NotificationDeliveryResult:
        return NotificationDeliveryResult(delivered=True)

    async def send_markdown(self, message: str) -> NotificationDeliveryResult:
        return NotificationDeliveryResult(delivered=True)

    async def send_warning(self, message: str) -> NotificationDeliveryResult:
        return NotificationDeliveryResult(delivered=True)

    async def send_critical(self, message: str) -> NotificationDeliveryResult:
        self.critical_messages.append(message)
        return NotificationDeliveryResult(delivered=True)

    async def send_proposal(self, message: str, *, analysis_id: int | None = None) -> NotificationDeliveryResult:
        return NotificationDeliveryResult(delivered=True)

    async def send_cycle_summary(self, summary: Mapping[str, object]) -> NotificationDeliveryResult:
        return NotificationDeliveryResult(delivered=True)

    async def flush_outbox(self) -> int:
        return 0

    def create_notifier(self):
        return self

    def get_notifier_factory(self) -> object:
        return _FakeNotifier


class _FakeIdempotencyGuard:
    def generate_key(self, **kwargs) -> str:
        return f"idem_{kwargs.get('symbol')}_{kwargs.get('analysis_id')}"

    async def acquire_lock(self, **kwargs) -> tuple[bool, str | None]:
        return True, None

    async def release_lock(self, key: str) -> None:
        return None

    async def mark_confirmed(self, key: str, ticket: int | None = None) -> None:
        return None

    async def mark_failed(self, key: str, reason: str = "") -> None:
        return None


def _make_service(settings: dict, broker_adapter=None, effect_gate=None, lots: float = 0.20, dry_run: bool = False):
    svc = ExecutionService(
        settings=settings,
        mt5_client=broker_adapter,
        dry_run=dry_run,
        broker_adapter=broker_adapter,
    )
    if effect_gate is not None:
        svc.effect_gate = effect_gate
    svc.idempotency_guard = _FakeIdempotencyGuard()
    svc.sizer = _FakeSizer(lots=lots)
    svc.gate = _FakeGate()
    return svc


async def _seed_analysis(db_session, decision: str = "buy", analysis_id: int = 1001) -> AssetAnalysis:
    analysis = AssetAnalysis(
        id=analysis_id,
        symbol="EURUSD",
        decision=decision,
        confidence=0.85,
        confluence_score=8,
        priced_in_score=3,
        decision_source="quant_strategy",
        stop_loss=1.0800,
        take_profit=1.0950,
        execution_status="pending",
        execution_notes=None,
        price_at_analysis=1.0850,
        generated_at=datetime.now(timezone.utc),
    )
    db_session.add(analysis)
    await db_session.commit()
    return analysis


@pytest.mark.asyncio
async def test_tranche_order_success(db_session):
    """Verify normal tranche execution submits both legs through broker adapter and effect gate."""
    analysis = await _seed_analysis(db_session, analysis_id=2001)
    settings = {"paper_trading": {"enabled": False}, "execution": {"max_spread_multiplier": {"EURUSD": 10.0}}}
    adapter = _FakeBrokerAdapter(
        submit_responses=[
            {"success": True, "ticket": 111111, "price": 1.0850, "error": None},
            {"success": True, "ticket": 222222, "price": 1.0850, "error": None},
        ]
    )
    effect_gate = _FakeEffectGate()
    executor = _make_service(settings, broker_adapter=adapter, effect_gate=effect_gate, lots=0.20, dry_run=False)

    res = await executor.execute_tranche_order(db_session, analysis, account_equity=10000.0)

    assert res["success"] is True
    assert res["tickets"] == [111111, 222222]
    assert res["lots"] == [0.10, 0.10]
    assert len(adapter.submitted_orders) == 2
    assert len(effect_gate.admit_contexts) == 2

    orders = (await db_session.execute(select(Order).order_by(Order.mt5_ticket))).scalars().all()
    assert len(orders) == 2
    assert all(o.status == OrderStatus.FILLED for o in orders)

    positions = (await db_session.execute(select(Position).order_by(Position.mt5_ticket))).scalars().all()
    assert len(positions) == 2
    assert [p.mt5_ticket for p in positions] == [111111, 222222]
    assert all(p.pair_group_id == res["tranche_group_id"] for p in positions)


@pytest.mark.asyncio
async def test_tranche_order_leg1_failure(db_session):
    """Verify Leg 1 failure rejects order, halts, and does not submit Leg 2."""
    analysis = await _seed_analysis(db_session, analysis_id=2002)
    settings = {"paper_trading": {"enabled": False}, "execution": {"max_spread_multiplier": {"EURUSD": 10.0}}}
    adapter = _FakeBrokerAdapter(submit_responses=[{"success": False, "error": "Insufficient margin"}])
    effect_gate = _FakeEffectGate()
    executor = _make_service(settings, broker_adapter=adapter, effect_gate=effect_gate, lots=0.20, dry_run=False)

    res = await executor.execute_tranche_order(db_session, analysis, account_equity=10000.0)

    assert res["success"] is False
    assert "Leg 1 order failed" in res["reason"]
    assert len(adapter.submitted_orders) == 1

    orders = (await db_session.execute(select(Order))).scalars().all()
    assert len(orders) == 1
    assert orders[0].status == OrderStatus.REJECTED


@pytest.mark.asyncio
async def test_tranche_order_leg2_failure_rollback_success(db_session):
    """Verify Leg 2 failure triggers Leg 1 rollback close via broker adapter."""
    analysis = await _seed_analysis(db_session, analysis_id=2003)
    settings = {"paper_trading": {"enabled": False}, "execution": {"max_spread_multiplier": {"EURUSD": 10.0}}}
    adapter = _FakeBrokerAdapter(
        submit_responses=[
            {"success": True, "ticket": 333333, "price": 1.0850, "error": None},
            {"success": False, "error": "Broker timeout"},
        ],
        close_response={"success": True},
    )
    effect_gate = _FakeEffectGate()
    executor = _make_service(settings, broker_adapter=adapter, effect_gate=effect_gate, lots=0.20, dry_run=False)

    res = await executor.execute_tranche_order(db_session, analysis, account_equity=10000.0)

    assert res["success"] is False
    assert "Leg 2 order failed" in res["reason"]
    assert adapter.closed_tickets == [333333]
    assert analysis.execution_status == "rolled_back"


@pytest.mark.asyncio
async def test_tranche_order_leg2_failure_rollback_failed_persists_orphan(db_session):
    """Verify Leg 2 failure with failed Leg 1 rollback persists orphan record with status 'orphan_pending_close'."""
    analysis = await _seed_analysis(db_session, analysis_id=2004)
    settings = {"paper_trading": {"enabled": False}, "execution": {"max_spread_multiplier": {"EURUSD": 10.0}}}
    adapter = _FakeBrokerAdapter(
        submit_responses=[
            {"success": True, "ticket": 444444, "price": 1.0850, "error": None},
            {"success": False, "error": "Order rejected by gateway"},
        ],
        close_response={"success": False, "error": "Terminal disconnected"},
    )
    effect_gate = _FakeEffectGate()
    fake_notifier = _FakeNotifier()
    assert isinstance(fake_notifier, NotificationPort)

    executor = _make_service(settings, broker_adapter=adapter, effect_gate=effect_gate, lots=0.20, dry_run=False)
    get_container().register_instance("notification_port", fake_notifier)

    res = await executor.execute_tranche_order(db_session, analysis, account_equity=10000.0)

    assert res["success"] is False
    assert "Leg 1 rollback failed" in res["reason"]
    assert analysis.execution_status == "orphan_emergency"
    assert adapter.closed_tickets == [444444]

    orphan_pos = (await db_session.execute(select(Position).where(Position.mt5_ticket == 444444))).scalar_one()
    assert orphan_pos.status == "orphan_pending_close"
    assert len(fake_notifier.critical_messages) == 1
    assert "444444" in fake_notifier.critical_messages[0]


@pytest.mark.asyncio
async def test_tranche_order_untradeable_decision(db_session):
    """Verify non-tradeable decision (e.g. 'wait') is rejected immediately."""
    analysis = await _seed_analysis(db_session, decision="wait", analysis_id=2005)
    executor = _make_service({}, dry_run=True)
    res = await executor.execute_tranche_order(db_session, analysis, account_equity=10000.0)
    assert res["success"] is False
    assert "not tradeable" in res["reason"]


class _FakeEvidenceVerifier:
    async def pre_trade_assertions(self, **kwargs):
        return True, []

    async def post_execution_reconciliation(self, **kwargs):
        return {"verified": True, "issues": []}


@pytest.mark.asyncio
async def test_tranche_order_tiny_lots_fallback_to_single(db_session):
    """Verify total lots too small (< 0.02) triggers single execution fallback."""
    analysis = await _seed_analysis(db_session, analysis_id=2006)
    analysis.decision_source = "llm"
    db_session.add(
        SystemConfig(key="adversarial_outcome_2006", value='{"hard_block": false, "recommend_block": false}')
    )
    await db_session.commit()
    adapter = _FakeBrokerAdapter(submit_responses=[{"success": True, "ticket": 555555, "price": 1.0850, "error": None}])
    effect_gate = _FakeEffectGate()
    settings = {
        "trading": {"risk": {"confluence_verifier_enabled": False}},
        "adversarial_check": {"enabled": False},
    }
    executor = _make_service(settings, broker_adapter=adapter, effect_gate=effect_gate, lots=0.01, dry_run=True)
    executor.evidence_verifier = _FakeEvidenceVerifier()

    res = await executor.execute_tranche_order(db_session, analysis, account_equity=10000.0)
    assert res["single_execution"] is True
    assert res["result"].risk_rejection_reasons == []
    assert res["result"].mt5_error is None
    assert res["success"] is True
    assert res["result"].executed is True
    assert len(adapter.submitted_orders) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("close_response", "expected_leg2_status"),
    [
        ({"success": True}, OrderStatus.CANCELLED),
        ({"success": False, "error": "broker timeout"}, OrderStatus.SUBMITTED),
    ],
)
async def test_tranche_db_save_failure_durable_sqlite_order_recovery(tmp_path, close_response, expected_leg2_status):
    """Durable SQLite intent commit + DB save failure cancels SUBMITTED leg only when close succeeds."""
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

    from monika.infrastructure.database.models import Base
    from monika.infrastructure.database.repositories.execution_order_store_repository import (
        SqlAlchemyExecutionOrderStoreRepository,
    )

    class _FailSaveOrderStore(SqlAlchemyExecutionOrderStoreRepository):
        async def save_executed_position(self, **_kwargs):
            raise RuntimeError("simulated disk full")

    db_file = tmp_path / f"tranche_{expected_leg2_status.value}.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sm = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    container = get_container()
    prev_store = container.resolve("execution_order_store")
    try:
        async with sm() as session:
            analysis = await _seed_analysis(session, analysis_id=2010)
            settings = {"paper_trading": {"enabled": False}, "execution": {"max_spread_multiplier": {"EURUSD": 10.0}}}
            adapter = _FakeBrokerAdapter(
                submit_responses=[
                    {"success": True, "ticket": 777001, "price": 1.0850, "error": None},
                    {"success": True, "ticket": 777002, "price": 1.0850, "error": None},
                ],
                close_response=close_response,
            )
            executor = _make_service(
                settings, broker_adapter=adapter, effect_gate=_FakeEffectGate(), lots=0.20, dry_run=False
            )
            container.register_instance("execution_order_store", _FailSaveOrderStore())
            res = await executor.execute_tranche_order(session, analysis, account_equity=10000.0)
            assert res["success"] is False
            assert "Database save failed" in res["reason"]
            assert adapter.closed_tickets == [777001, 777002]

        async with sm() as verify_session:
            orders = (await verify_session.execute(select(Order).order_by(Order.created_at, Order.id))).scalars().all()
            assert len(orders) == 2
            assert orders[1].status == expected_leg2_status
    finally:
        container.register_instance("execution_order_store", prev_store)
        await engine.dispose()
