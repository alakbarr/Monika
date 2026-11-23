"""
Integration and Concurrency Tests for Transactional Advisory Lock in ExecutionService.
"""

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import AsyncContextManager, Optional

import pytest

from monika.application.execution.execution_service import ExecutionService
from monika.core.container import get_container
from monika.infrastructure.database.models import AssetAnalysis
from monika.infrastructure.database.repositories.execution_order_store_repository import (
    SqlAlchemyExecutionOrderStoreRepository,
)


class _FakeMt5Client:
    async def get_current_price(self, symbol: str) -> dict:
        return {"bid": 1.0849, "ask": 1.0850, "time": datetime.now(timezone.utc)}

    async def get_account_info(self) -> dict:
        return {"equity": 10000.0, "balance": 10000.0}


class _LockedExecutionOrderStore(SqlAlchemyExecutionOrderStoreRepository):
    @asynccontextmanager
    async def _blocked_lock(self):
        yield False

    def acquire_advisory_lock(self, key: str, *, tx: Optional[object] = None) -> AsyncContextManager[bool]:
        return self._blocked_lock()


@pytest.mark.asyncio
async def test_execution_service_lock_contention_handling(db_session):
    """Verify that when transactional_advisory_lock fails to acquire, ExecutionResult is rejected safely."""
    service = ExecutionService(
        settings={
            "trading": {
                "risk": {
                    "max_concurrent_positions": 5,
                    "news_window_minutes": 0,
                }
            }
        },
        mt5_client=_FakeMt5Client(),
        dry_run=True,
    )
    get_container().register_instance("execution_order_store", _LockedExecutionOrderStore())

    analysis = AssetAnalysis(
        id=999,
        symbol="EURUSD",
        decision="buy",
        confidence=0.85,
        take_profit=1.1000,
        stop_loss=1.0800,
        risk_multiplier=1.0,
        entry_zone=None,
        generated_at=datetime.now(timezone.utc),
        brief_id=None,
        priced_in_score=None,
    )
    db_session.add(analysis)
    await db_session.flush()

    result = await service.execute_analysis(
        session=db_session,
        analysis=analysis,
        account_equity=10000.0,
    )

    assert result.risk_approved is False
    assert result.executed is False
    assert "advisory_lock_contention" in result.risk_checks_failed
    assert "Concurrent execution locked" in result.risk_rejection_reasons[0]
