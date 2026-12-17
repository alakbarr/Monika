# ==============================================================================
# Package: monika.application.agent.team
# File: team_messaging.py
# ==============================================================================

"""
Hierarchical Subagent Swarm Messaging Engine.
Provides peer-to-peer messaging, broadcast coordination, and agent interruption:
  - Slash-separated hierarchical agent naming ('lead', 'lead/analyst', 'lead/coder').
  - Isolated bounded inboxes per subagent to prevent unbounded memory growth.
  - Prioritized interrupt signaling to halt runaway or superseded tasks.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import asdict, dataclass
from enum import Enum
from typing import Any, Dict, List, Optional

from monika.application.agent.harness.harness_state import SteeringMessage, push_steering_message

logger = logging.getLogger("TradingAgent.Team.Messaging")


class TeamMessageType(str, Enum):
    """Classification of team inter-agent messages."""

    DIRECT = "direct"
    BROADCAST = "broadcast"
    INTERRUPT = "interrupt"


@dataclass
class TeamMessage:
    """Represents a message sent between agents within a swarm."""

    id: str
    sender_agent_id: str
    recipient_agent_id: str
    message_type: TeamMessageType
    content: str
    timestamp_utc: float
    correlation_id: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class TeamMessagingRouter:
    """
    Coordinates asynchronous message delivery and buffering across subagents.
    """

    def __init__(self, max_inbox_size: int = 200):
        self.max_inbox_size = max_inbox_size
        self._inboxes: Dict[str, asyncio.Queue[TeamMessage]] = {}
        self._registered_agents: set[str] = set()
        self._steering_queues: Dict[str, Any] = {}
        self._lock = asyncio.Lock()

    def attach_steering_queue(self, agent_id: str, steering_queue: Any) -> None:
        """Bind a target HarnessState/UnifiedAgentLoop/Queue for reactive team message wakeups."""
        clean_id = str(agent_id or "").strip()
        if clean_id and steering_queue is not None:
            self._steering_queues[clean_id] = steering_queue

    def detach_steering_queue(self, agent_id: str) -> None:
        """Remove any bound reactive steering queue for an agent."""
        self._steering_queues.pop(str(agent_id or "").strip(), None)

    def _forward_to_steering_queue(self, target_agent_id: str, msg: TeamMessage) -> None:
        target_q = self._steering_queues.get(target_agent_id)
        if target_q is None:
            return
        steer = SteeringMessage(
            content=f"[team:{msg.sender_agent_id}->{target_agent_id}] {msg.content}",
            sender=msg.sender_agent_id or "team",
            mode="immediate",
            source_channel="team",
        )
        push_steering_message(target_q, steer)

    def _get_or_create_inbox(self, agent_id: str) -> asyncio.Queue[TeamMessage]:
        clean_id = agent_id.strip()
        if clean_id not in self._inboxes:
            self._inboxes[clean_id] = asyncio.Queue(maxsize=self.max_inbox_size)
            self._registered_agents.add(clean_id)
        return self._inboxes[clean_id]

    async def register_agent(self, agent_id: str) -> None:
        """Explicitly registers an active agent worker to receive team messages."""
        async with self._lock:
            self._get_or_create_inbox(agent_id)
            logger.info(f"[TeamMessagingRouter] Registered agent '{agent_id}'.")

    async def unregister_agent(self, agent_id: str) -> None:
        """Cleans up and removes an agent inbox upon worker retirement."""
        async with self._lock:
            clean_id = agent_id.strip()
            self._registered_agents.discard(clean_id)
            self._steering_queues.pop(clean_id, None)
            inbox = self._inboxes.pop(clean_id, None)
            if inbox:
                # Drain queue to drop pending messages
                while not inbox.empty():
                    try:
                        inbox.get_nowait()
                        inbox.task_done()
                    except asyncio.QueueEmpty, ValueError:
                        break
            logger.info(f"[TeamMessagingRouter] Unregistered agent '{agent_id}'.")

    async def send_message(
        self,
        sender_agent_id: str,
        recipient_agent_id: str,
        content: str,
        message_type: TeamMessageType = TeamMessageType.DIRECT,
        correlation_id: Optional[str] = None,
    ) -> TeamMessage:
        """Dispatches a direct, broadcast, or interrupt message to recipient inbox(es)."""
        msg = TeamMessage(
            id=f"msg-{uuid.uuid4().hex[:8]}",
            sender_agent_id=sender_agent_id.strip(),
            recipient_agent_id=recipient_agent_id.strip(),
            message_type=message_type,
            content=content,
            timestamp_utc=time.time(),
            correlation_id=correlation_id,
        )

        async with self._lock:
            # Handle broadcast to all registered agents
            if recipient_agent_id in ("*", "all") or message_type == TeamMessageType.BROADCAST:
                delivered = 0
                for a_id in list(self._registered_agents):
                    if a_id != sender_agent_id:
                        inbox = self._get_or_create_inbox(a_id)
                        if inbox.full():
                            # Drop oldest if saturated
                            try:
                                inbox.get_nowait()
                                inbox.task_done()
                            except (asyncio.QueueEmpty, ValueError) as exc:
                                logger.debug("Agent team direct queue drop-oldest skipped: %s", exc)
                        await inbox.put(msg)
                        self._forward_to_steering_queue(a_id, msg)
                        delivered += 1
                logger.info(
                    f"[TeamMessagingRouter] Broadcast from '{sender_agent_id}' delivered to {delivered} agents."
                )
                return msg

            # Direct delivery
            inbox = self._get_or_create_inbox(recipient_agent_id)
            if inbox.full():
                try:
                    inbox.get_nowait()
                    inbox.task_done()
                except (asyncio.QueueEmpty, ValueError) as exc:
                    logger.debug("Agent team broadcast queue drop-oldest skipped: %s", exc)
            await inbox.put(msg)
            self._forward_to_steering_queue(recipient_agent_id.strip(), msg)
            logger.info(
                f"[TeamMessagingRouter] Delivered {message_type.value} from '{sender_agent_id}' to '{recipient_agent_id}'."
            )
            return msg

    async def receive_messages(
        self,
        agent_id: str,
        max_messages: int = 10,
        timeout_seconds: float = 0.0,
    ) -> List[TeamMessage]:
        """Reads up to max_messages from the agent inbox with optional timeout."""
        clean_id = agent_id.strip()
        inbox = None
        async with self._lock:
            inbox = self._get_or_create_inbox(clean_id)

        messages: List[TeamMessage] = []

        # If empty and timeout specified, await at least one message
        if inbox.empty() and timeout_seconds > 0.0:
            try:
                first_msg = await asyncio.wait_for(inbox.get(), timeout=timeout_seconds)
                messages.append(first_msg)
                inbox.task_done()
            except asyncio.TimeoutError:
                return []

        # Drain any available messages up to max_messages
        while len(messages) < max_messages:
            try:
                m = inbox.get_nowait()
                messages.append(m)
                inbox.task_done()
            except asyncio.QueueEmpty:
                break

        return messages

    async def interrupt_agent(
        self,
        sender_agent_id: str,
        target_agent_id: str,
        reason: str,
    ) -> TeamMessage:
        """Sends an urgent interrupt signal to halt or supersede an active subagent task."""
        return await self.send_message(
            sender_agent_id=sender_agent_id,
            recipient_agent_id=target_agent_id,
            content=f"[INTERRUPT REQUEST]: {reason}",
            message_type=TeamMessageType.INTERRUPT,
        )


_GLOBAL_MESSAGING_ROUTER = TeamMessagingRouter()


def get_team_messaging_router() -> TeamMessagingRouter:
    """Return process singleton TeamMessagingRouter."""
    return _GLOBAL_MESSAGING_ROUTER
