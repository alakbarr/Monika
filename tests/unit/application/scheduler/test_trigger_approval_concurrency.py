"""Deterministic WAL concurrency tests for HITL approve_trade and TriggerChecker (RC-29, RC-30)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from monika.application.services._dashboard_risk_approvals import approve_trade
from monika.infrastructure.database.models import AssetAnalysis, TradeTrigger
from monika.infrastructure.database.repositories.scheduler_trigger_repository import (
    SqlAlchemySchedulerTriggerRepository,
)
from monika.infrastructure.database.repositories.service_dashboard_trading_repository import (
    SqlAlchemyServiceDashboardTradingRepository,
)


class _FakeOpStore:
    def __init__(self, sm: Any) -> None:
        self._sm = sm

    def open_tx(self, tx_opener: Any = None) -> Any:
        return self._sm()


@pytest.mark.asyncio
async def test_approve_trade_concurrent_double_click_executes_once(wal_db_engine: Any) -> None:
    sm = async_sessionmaker(wal_db_engine, class_=AsyncSession, expire_on_commit=False)
    now = datetime.now(timezone.utc)
    async with sm() as seed:
        ana = AssetAnalysis(
            symbol="EURUSD",
            decision="buy",
            confidence=0.8,
            confluence_score=14,
            priced_in_score=2,
            stop_loss=1.09,
            take_profit=1.12,
            price_at_analysis=1.10,
            generated_at=now,
        )
        seed.add(ana)
        await seed.flush()
        trig = TradeTrigger(
            trigger_type="price_level",
            condition_json='{"symbol": "EURUSD"}',
            asset_analysis_id=ana.id,
            status="pending_approval",
            created_at=now,
        )
        seed.add(trig)
        await seed.commit()
        trig_id = int(trig.id)

    exec_calls = 0
    exec_entered = asyncio.Event()
    release_exec = asyncio.Event()

    class _FakeExecSvc:
        async def execute_by_analysis_id(self, _aid: int) -> Any:
            nonlocal exec_calls
            exec_calls += 1
            exec_entered.set()
            await release_exec.wait()
            return SimpleNamespace(executed=True, mt5_ticket=9999, risk_rejection_reasons=[], mt5_error=None)

    store = SqlAlchemyServiceDashboardTradingRepository()
    op_store = _FakeOpStore(sm)
    exec_svc = _FakeExecSvc()

    t1 = asyncio.create_task(
        approve_trade(
            trade_id=trig_id,
            exec_svc=exec_svc,
            risk_gate=None,
            trading_store_fn=lambda: store,
            op_store_fn=lambda: op_store,
            session_factory=lambda: sm(),
        )
    )
    await exec_entered.wait()

    code2, body2 = await approve_trade(
        trade_id=trig_id,
        exec_svc=exec_svc,
        risk_gate=None,
        trading_store_fn=lambda: store,
        op_store_fn=lambda: op_store,
        session_factory=lambda: sm(),
    )
    release_exec.set()
    code1, _body1 = await t1

    assert code1 == 200
    assert code2 == 409, f"Expected 409 conflict on concurrent approval, got {code2}: {body2}"
    assert exec_calls == 1


@pytest.mark.asyncio
async def test_scheduler_trigger_atomic_claim_exactly_once(wal_db_engine: Any) -> None:
    sm = async_sessionmaker(wal_db_engine, class_=AsyncSession, expire_on_commit=False)
    now = datetime.now(timezone.utc)
    async with sm() as seed:
        trig = TradeTrigger(
            trigger_type="price_level",
            condition_json='{"symbol": "GBPUSD"}',
            status="pending",
            created_at=now,
        )
        seed.add(trig)
        await seed.commit()
        trig_id = int(trig.id)

    repo = SqlAlchemySchedulerTriggerRepository()
    barrier = asyncio.Barrier(4)

    async def _claim() -> bool:
        async with sm() as sess:
            await barrier.wait()
            won = await repo.claim_trigger_for_execution(
                trigger_id=trig_id,
                allowed_statuses=("pending",),
                new_status="fired",
                fired_at=now,
                tx=sess,
            )
            await sess.commit()
            return won

    results = await asyncio.gather(*[_claim() for _ in range(4)])
    assert sum(1 for r in results if r) == 1
    async with sm() as verify:
        row = (await verify.execute(select(TradeTrigger).where(TradeTrigger.id == trig_id))).scalar_one()
        assert row.status == "fired"
