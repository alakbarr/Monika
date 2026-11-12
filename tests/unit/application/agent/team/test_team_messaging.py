# ==============================================================================
# File: tests/unit/application/agent/team/test_team_messaging.py
# ==============================================================================

import asyncio
import pytest

from monika.application.agent.team.team_messaging import (
    TeamMessage,
    TeamMessagingRouter,
    TeamMessageType,
)


@pytest.mark.asyncio
async def test_direct_messaging_lifecycle():
    router = TeamMessagingRouter()
    await router.register_agent("lead")
    await router.register_agent("lead/quant_coder")

    # Send direct message from lead to coder
    msg = await router.send_message(
        sender_agent_id="lead",
        recipient_agent_id="lead/quant_coder",
        content="Refactor RiskGate invariant checks.",
        message_type=TeamMessageType.DIRECT,
    )
    assert msg.sender_agent_id == "lead"
    assert msg.recipient_agent_id == "lead/quant_coder"
    assert msg.message_type == TeamMessageType.DIRECT

    # Coder receives message
    received = await router.receive_messages("lead/quant_coder", max_messages=5)
    assert len(received) == 1
    assert received[0].content == "Refactor RiskGate invariant checks."

    # Lead inbox remains empty
    lead_received = await router.receive_messages("lead", max_messages=5)
    assert len(lead_received) == 0


@pytest.mark.asyncio
async def test_broadcast_messaging_to_all_agents():
    router = TeamMessagingRouter()
    await router.register_agent("lead")
    await router.register_agent("worker-1")
    await router.register_agent("worker-2")

    # Lead sends broadcast
    await router.send_message(
        sender_agent_id="lead",
        recipient_agent_id="*",
        content="Market volatility spike detected. Halt all open sizing.",
        message_type=TeamMessageType.BROADCAST,
    )

    # Both workers should receive the broadcast
    w1_msgs = await router.receive_messages("worker-1", max_messages=5)
    w2_msgs = await router.receive_messages("worker-2", max_messages=5)

    assert len(w1_msgs) == 1
    assert len(w2_msgs) == 1
    assert "volatility spike" in w1_msgs[0].content
    assert "volatility spike" in w2_msgs[0].content

    # Lead should NOT receive its own broadcast
    lead_msgs = await router.receive_messages("lead", max_messages=5)
    assert len(lead_msgs) == 0


@pytest.mark.asyncio
async def test_interrupt_agent():
    router = TeamMessagingRouter()
    await router.register_agent("worker-long")

    interrupt_msg = await router.interrupt_agent(
        sender_agent_id="lead",
        target_agent_id="worker-long",
        reason="Goal achieved by parallel worker.",
    )
    assert interrupt_msg.message_type == TeamMessageType.INTERRUPT

    msgs = await router.receive_messages("worker-long")
    assert len(msgs) == 1
    assert "[INTERRUPT REQUEST]" in msgs[0].content
