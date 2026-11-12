# ==============================================================================
# Package: monika.application.agent.team
# File: __init__.py
# ==============================================================================

"""
Multi-Agent Team & Subagent Swarm Collaboration Package.
Provides peer-to-peer messaging, broadcast dispatch, hierarchical routing, and task coordination.
"""

from monika.application.agent.team.team_messaging import (
    TeamMessage,
    TeamMessagingRouter,
    TeamMessageType,
    get_team_messaging_router,
)

__all__ = [
    "TeamMessage",
    "TeamMessagingRouter",
    "TeamMessageType",
    "get_team_messaging_router",
]
