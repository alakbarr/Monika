# ==============================================================================
# File: analysis/tools/domain/team_messaging_tools.py
# ==============================================================================

"""
Subagent Swarm & Team Collaboration Domain Tools.
Provides inter-agent messaging, broadcast updates, and interrupt signals across subagents:
  - team_send_message: Send targeted message to another agent or lead.
  - team_receive_messages: Drain or inspect received messages in the agent inbox.
  - team_broadcast: Broadcast important announcements to all registered team agents.
  - team_interrupt_agent: Send urgent interrupt directive to halt a subagent task.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

from monika.application.agent.team.team_messaging import TeamMessageType, get_team_messaging_router
from monika.application.analysis.tools.unified_registry import unified_tool_registry

logger = logging.getLogger("TradingAgent.Tools.TeamMessaging")


class TeamSendMessageInput(BaseModel):
    sender_agent_id: str = Field(..., description="Identifier of the sending agent (e.g. 'lead', 'analyst').")
    recipient_agent_id: str = Field(..., description="Target recipient agent ID (e.g. 'lead/coder', 'lead/auditor').")
    content: str = Field(..., description="Message body or query string.")
    message_type: Literal["direct", "broadcast", "interrupt"] = Field(
        "direct", description="Message type: 'direct', 'broadcast', or 'interrupt'."
    )
    correlation_id: Optional[str] = Field(None, description="Optional correlation ID for conversation threading.")


class TeamReceiveMessagesInput(BaseModel):
    agent_id: str = Field(..., description="Identifier of the receiving agent.")
    max_messages: int = Field(10, ge=1, le=50, description="Maximum messages to retrieve.")
    timeout_seconds: float = Field(
        0.0, ge=0.0, le=60.0, description="Optional wait timeout in seconds if inbox is empty."
    )


class TeamBroadcastInput(BaseModel):
    sender_agent_id: str = Field(..., description="Identifier of the broadcasting agent.")
    content: str = Field(..., description="Announcement content dispatched to all active swarm agents.")


class TeamInterruptAgentInput(BaseModel):
    sender_agent_id: str = Field(..., description="Identifier of the commanding agent (e.g. 'lead').")
    target_agent_id: str = Field(..., description="Identifier of the target subagent to interrupt.")
    reason: str = Field(
        ..., description="Reason for the interruption (e.g. 'Task cancelled', 'Duplicate work detected')."
    )


@unified_tool_registry.register(
    name="team_send_message",
    category="SYSTEM",
    input_model=TeamSendMessageInput,
)
async def handle_team_send_message(
    params: TeamSendMessageInput,
    context: Optional[Any] = None,
) -> str:
    """Send point-to-point, broadcast, or interrupt message to another agent in the swarm."""
    router = get_team_messaging_router()
    msg_type = TeamMessageType(params.message_type)
    msg = await router.send_message(
        sender_agent_id=params.sender_agent_id,
        recipient_agent_id=params.recipient_agent_id,
        content=params.content,
        message_type=msg_type,
        correlation_id=params.correlation_id,
    )
    return json.dumps(
        {
            "status": "ok",
            "message": msg.to_dict(),
            "delivered": True,
        },
        indent=2,
    )


@unified_tool_registry.register(
    name="team_receive_messages",
    category="SYSTEM",
    input_model=TeamReceiveMessagesInput,
)
async def handle_team_receive_messages(
    params: TeamReceiveMessagesInput,
    context: Optional[Any] = None,
) -> str:
    """Retrieve and drain incoming messages from the agent inbox."""
    router = get_team_messaging_router()
    messages = await router.receive_messages(
        agent_id=params.agent_id,
        max_messages=params.max_messages,
        timeout_seconds=params.timeout_seconds,
    )
    return json.dumps(
        {
            "status": "ok",
            "agent_id": params.agent_id,
            "count": len(messages),
            "messages": [m.to_dict() for m in messages],
        },
        indent=2,
    )


@unified_tool_registry.register(
    name="team_broadcast",
    category="SYSTEM",
    input_model=TeamBroadcastInput,
)
async def handle_team_broadcast(
    params: TeamBroadcastInput,
    context: Optional[Any] = None,
) -> str:
    """Broadcast an announcement to all active subagents in the swarm."""
    router = get_team_messaging_router()
    msg = await router.send_message(
        sender_agent_id=params.sender_agent_id,
        recipient_agent_id="*",
        content=params.content,
        message_type=TeamMessageType.BROADCAST,
    )
    return json.dumps(
        {
            "status": "ok",
            "broadcast_id": msg.id,
            "sender_agent_id": params.sender_agent_id,
            "message": "Broadcast delivered to active swarm agents.",
        },
        indent=2,
    )


@unified_tool_registry.register(
    name="team_interrupt_agent",
    category="SYSTEM",
    input_model=TeamInterruptAgentInput,
)
async def handle_team_interrupt_agent(
    params: TeamInterruptAgentInput,
    context: Optional[Any] = None,
) -> str:
    """Send an urgent interrupt directive to halt a running subagent."""
    router = get_team_messaging_router()
    msg = await router.interrupt_agent(
        sender_agent_id=params.sender_agent_id,
        target_agent_id=params.target_agent_id,
        reason=params.reason,
    )
    return json.dumps(
        {
            "status": "ok",
            "interrupt_id": msg.id,
            "target_agent_id": params.target_agent_id,
            "reason": params.reason,
            "message": f"Interrupt directive delivered to agent '{params.target_agent_id}'.",
        },
        indent=2,
    )
