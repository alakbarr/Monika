# ==============================================================================
# File: tests/gateway/test_omnichannel_and_hitl.py
# ==============================================================================

import asyncio

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from monika.core.streaming.bot_loop_guard import BotLoopGuard
from monika.core.streaming.streaming_lease import (
    LeaseAcquisitionTimeoutError,
    StreamWriterLeaseCoordinator,
)
from monika.domain.ports.delivery_ledger_port import DeliveryStatus
from monika.domain.risk.approval_hub import ApprovalHub, ApprovalStatus
from monika.infrastructure.database.models import Base
from monika.infrastructure.database.repositories.delivery_ledger_repo import (
    SqlAlchemyDeliveryLedgerRepository,
)
from monika.interfaces.gateway.omnichannel_streamer import (
    balance_code_fences,
    scrub_thinking_tokens,
)


@pytest.mark.asyncio
async def test_delivery_ledger_idempotency_and_deduplication():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    try:
        ledger = SqlAlchemyDeliveryLedgerRepository(session_factory=maker)
        key = ledger.generate_idempotency_key("telegram", "chat_12345", "Trade EURUSD BUY 0.10")
        assert len(key) == 64

        is_new, rec = await ledger.register_intent(key, "telegram", "chat_12345", {"action": "trade"})
        assert is_new is True
        assert rec.status == DeliveryStatus.PENDING

        await ledger.mark_delivered(key)

        is_new_again, existing_rec = await ledger.register_intent(key, "telegram", "chat_12345", {"action": "trade"})
        assert is_new_again is False
        assert existing_rec.status == DeliveryStatus.DELIVERED
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_turn_lease_concurrency_fencing():
    coordinator = StreamWriterLeaseCoordinator(default_duration_sec=5.0)
    conv_id = "chat_convo_999"

    async with coordinator.acquire_lease(conv_id, owner="turn_A") as h_a:
        assert h_a.is_valid is True
        with pytest.raises(LeaseAcquisitionTimeoutError):
            async with coordinator.acquire_lease(conv_id, owner="turn_B", timeout_sec=0.05):
                pass
        h_a.heartbeat()
        assert h_a.is_valid is True

    async with coordinator.acquire_lease(conv_id, owner="turn_B", timeout_sec=0.1) as h_b:
        assert h_b.is_valid is True


def test_bot_loop_guard():
    guard = BotLoopGuard(window_seconds=3.0, max_messages=4)

    ok1, _ = guard.check_and_record("telegram", "chat_1", "user_1", "What is the market trend?")
    assert ok1 is True

    ok2, _ = guard.check_and_record("telegram", "chat_1", "user_1", "Show me current open positions.")
    assert ok2 is True

    ok_rep1, _ = guard.check_and_record("telegram", "chat_1", "bot_2", "Ping heartbeat")
    assert ok_rep1 is True

    ok_rep2, _ = guard.check_and_record("telegram", "chat_1", "bot_2", "Ping heartbeat")
    assert ok_rep2 is True

    ok_rep3, reason = guard.check_and_record("telegram", "chat_1", "bot_2", "Ping heartbeat")
    assert ok_rep3 is False
    assert "Bot loop detected" in reason

    ok_echo, echo_reason = guard.check_and_record("slack", "chan_general", "bot_x", "Hello [monika_echo] response")
    assert ok_echo is False
    assert "echo header" in echo_reason.lower()


@pytest.mark.asyncio
async def test_approval_hub_workflow():
    hub = ApprovalHub(default_ttl=10.0)

    req_l1 = hub.request_approval(
        action_type="OPEN_TRADE_STANDARD",
        level=1,
        description="Standard EURUSD BUY 0.05",
        details={"symbol": "EURUSD", "lots": 0.05},
    )
    assert req_l1.status == ApprovalStatus.APPROVED

    req_l2 = hub.request_approval(
        action_type="EXECUTE_TERMINAL_CMD",
        level=2,
        description="Execute database cleanup script",
        details={"command": "python scripts/db_vacuum.py"},
    )
    assert req_l2.status == ApprovalStatus.PENDING

    card_md = hub.format_card_markdown(req_l2.token)
    assert "HITL GATE" in card_md
    assert req_l2.token in card_md

    keyboard = hub.format_telegram_inline_keyboard(req_l2.token)
    assert len(keyboard) == 1
    assert keyboard[0][0]["callback_data"] == f"appr_yes:{req_l2.token}"

    async def approve_delayed():
        await asyncio.sleep(0.05)
        hub.decide(req_l2.token, approved=True, user_id="admin_user_01", reason="Manually verified.")

    asyncio.create_task(approve_delayed())
    approved, msg = await hub.await_decision(req_l2.token)
    assert approved is True
    assert "Manually verified" in msg
    assert req_l2.decided_by == "admin_user_01"


def test_stream_consumer_think_scrubbing_and_fence_balancing():
    raw_response = "<think>Analyzing market fundamentals and SMA cross...</think>Current EURUSD price is 1.0850 with bullish momentum."
    cleaned, thoughts = scrub_thinking_tokens(raw_response)

    assert "<think>" not in cleaned
    assert "Analyzing market fundamentals" in thoughts
    assert cleaned == "Current EURUSD price is 1.0850 with bullish momentum."

    unclosed_code = "Here is the calculation:\n```python\nx = 10\ny = 20"
    balanced = balance_code_fences(unclosed_code)
    assert balanced.endswith("\n```")
