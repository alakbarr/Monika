# ==============================================================================
# File: tests/unit/application/analysis/test_team_messaging_tools.py
# ==============================================================================

import json
import pytest

from monika.application.analysis.tools.domain.team_messaging_tools import (
    TeamBroadcastInput,
    TeamInterruptAgentInput,
    TeamReceiveMessagesInput,
    TeamSendMessageInput,
    handle_team_broadcast,
    handle_team_interrupt_agent,
    handle_team_receive_messages,
    handle_team_send_message,
)
from monika.application.analysis.tools.unified_registry import unified_tool_registry


@pytest.mark.asyncio
async def test_team_messaging_tools_registered():
    tools = [
        "team_send_message",
        "team_receive_messages",
        "team_broadcast",
        "team_interrupt_agent",
    ]
    for t in tools:
        assert unified_tool_registry.get_tool(t) is not None, f"Tool '{t}' not registered."


@pytest.mark.asyncio
async def test_team_messaging_tools_execution():
    # 1. Send message
    send_res_raw = await handle_team_send_message(
        TeamSendMessageInput(
            sender_agent_id="test_lead",
            recipient_agent_id="test_coder",
            content="Audit database migrations.",
            message_type="direct",
        )
    )
    send_data = json.loads(send_res_raw)
    assert send_data["status"] == "ok"
    assert send_data["delivered"] is True

    # 2. Receive message
    recv_res_raw = await handle_team_receive_messages(TeamReceiveMessagesInput(agent_id="test_coder", max_messages=5))
    recv_data = json.loads(recv_res_raw)
    assert recv_data["status"] == "ok"
    assert recv_data["count"] >= 1
    assert "Audit database migrations." in recv_data["messages"][0]["content"]

    # 3. Broadcast
    bcast_res_raw = await handle_team_broadcast(
        TeamBroadcastInput(sender_agent_id="test_lead", content="Daily session start.")
    )
    bcast_data = json.loads(bcast_res_raw)
    assert bcast_data["status"] == "ok"

    # 4. Interrupt
    int_res_raw = await handle_team_interrupt_agent(
        TeamInterruptAgentInput(
            sender_agent_id="test_lead",
            target_agent_id="test_coder",
            reason="Priority shift",
        )
    )
    int_data = json.loads(int_res_raw)
    assert int_data["status"] == "ok"
    assert int_data["target_agent_id"] == "test_coder"
