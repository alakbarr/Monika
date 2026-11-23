# ==============================================================================
# File: application/agent/chat/__init__.py
# ==============================================================================

"""
Modular package for conversational chat agent and interaction management.
"""

from __future__ import annotations

from monika.application.agent.chat.constants import (
    HISTORY_WINDOW,
    MAX_HISTORY_CHARS,
    SESSION_TIMEOUT_HOURS,
    TELEGRAM_MAX_CHARS,
    _sanitize_chat_format,
    _sanitize_telegram_format,
    _sanitize_telegram_format_impl,
)
from monika.application.agent.chat.pending_actions import PendingAction
from typing import Any, AsyncContextManager, Optional

from monika.application.agent.chat.base import _ChatAgentMixinBase, _get_chat_runtime, _get_chat_store, logger
from monika.application.agent.chat.action_state import ActionStateMixin
from monika.application.agent.chat.action_execution import ActionExecutionMixin
from monika.application.agent.chat.prompt_builder import PromptBuilderMixin
from monika.application.agent.chat.streaming import StreamingMixin
from monika.application.agent.chat.tiers import ExecutionTiersMixin
from monika.application.agent.chat.history import HistoryMixin
from monika.application.agent.chat.coordinator import ChatAgent


def get_session() -> AsyncContextManager[Any]:
    """Open a managed persistence transaction via AgentChatStorePort."""
    return _get_chat_store().open_tx()


def get_client_for_task(task_role: str, settings: Optional[dict[str, Any]] = None) -> Any:
    """Resolve an LLM task-role client via AgentChatRuntimePort."""
    return _get_chat_runtime().get_client_for_task(task_role, settings=settings)


__all__ = [
    "ActionExecutionMixin",
    "ActionStateMixin",
    "ChatAgent",
    "ExecutionTiersMixin",
    "HISTORY_WINDOW",
    "HistoryMixin",
    "MAX_HISTORY_CHARS",
    "PendingAction",
    "PromptBuilderMixin",
    "SESSION_TIMEOUT_HOURS",
    "StreamingMixin",
    "TELEGRAM_MAX_CHARS",
    "_ChatAgentMixinBase",
    "_sanitize_chat_format",
    "_sanitize_telegram_format",
    "_sanitize_telegram_format_impl",
    "get_client_for_task",
    "get_session",
    "logger",
]
