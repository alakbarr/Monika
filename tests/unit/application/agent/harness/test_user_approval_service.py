# ==============================================================================
# File: tests/unit/application/agent/harness/test_user_approval_service.py
# ==============================================================================

import asyncio
import pytest

from monika.application.agent.harness.user_approval_service import (
    ApprovalOutcome,
    UserApprovalService,
)


@pytest.mark.asyncio
async def test_fail_closed_when_no_answerer_registered():
    service = UserApprovalService()
    # No answerer registered -> must fail closed (UNAVAILABLE)
    outcome = await service.request_approval(
        action_type="delete_database_table",
        description="DROP TABLE sensitive_data",
        details={"table": "sensitive_data"},
    )
    assert outcome == ApprovalOutcome.UNAVAILABLE

    # Verify audit record was created
    history = await service.get_audit_history(limit=5)
    assert len(history) >= 1
    assert history[0]["action_type"] == "delete_database_table"
    assert history[0]["outcome"] == ApprovalOutcome.UNAVAILABLE


@pytest.mark.asyncio
async def test_approval_granted_by_answerer():
    service = UserApprovalService()

    async def mock_answerer(action: str, desc: str, details: dict) -> ApprovalOutcome:
        if action == "execute_trade" and details.get("symbol") == "EURUSD":
            return ApprovalOutcome.ALLOWED_ONCE
        return ApprovalOutcome.REJECTED

    service.register_answerer(mock_answerer)

    # 1. Test allowed action
    outcome_allow = await service.request_approval(
        action_type="execute_trade",
        description="Buy 0.1 lots EURUSD",
        details={"symbol": "EURUSD"},
    )
    assert outcome_allow == ApprovalOutcome.ALLOWED_ONCE

    # 2. Test rejected action
    outcome_reject = await service.request_approval(
        action_type="execute_trade",
        description="Sell 5.0 lots XAUUSD",
        details={"symbol": "XAUUSD"},
    )
    assert outcome_reject == ApprovalOutcome.REJECTED


@pytest.mark.asyncio
async def test_approval_timeout_fails_closed():
    service = UserApprovalService(default_timeout_seconds=0.05)

    async def slow_answerer(action: str, desc: str, details: dict) -> ApprovalOutcome:
        await asyncio.sleep(0.5)  # Exceeds timeout
        return ApprovalOutcome.ALLOWED_ONCE

    service.register_answerer(slow_answerer)

    outcome = await service.request_approval(
        action_type="modify_broker_settings",
        description="Alter MT5 leverage",
        timeout_seconds=0.05,
    )
    # Slow answerer must fail closed
    assert outcome == ApprovalOutcome.UNAVAILABLE
