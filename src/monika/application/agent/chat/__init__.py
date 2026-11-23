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

from monika.application.agent.chat.base import _ChatAgentBase, _get_chat_runtime, _get_chat_store, logger
from monika.application.agent.chat.action_state import ActionStateComponent
from monika.application.agent.chat.action_execution import ActionExecutionComponent
from monika.application.agent.chat.prompt_builder import PromptBuilderComponent
from monika.application.agent.chat.streaming import StreamingComponent
from monika.application.agent.chat.tiers import ExecutionTiersComponent
from monika.application.agent.chat.history import HistoryComponent
from monika.application.agent.chat.coordinator import ChatAgent


def get_session() -> AsyncContextManager[Any]:
    """Open a managed persistence transaction via AgentChatStorePort."""
    return _get_chat_store().open_tx()


def get_client_for_task(task_role: str, settings: Optional[dict[str, Any]] = None) -> Any:
    """Resolve an LLM task-role client via AgentChatRuntimePort."""
    return _get_chat_runtime().get_client_for_task(task_role, settings=settings)


__all__ = [
    "ActionExecutionComponent",
    "ActionExecutionMixin",
    "ActionStateComponent",
    "ActionStateMixin",
    "ChatAgent",
    "ExecutionTiersComponent",
    "ExecutionTiersMixin",
    "HISTORY_WINDOW",
    "HistoryComponent",
    "HistoryMixin",
    "MAX_HISTORY_CHARS",
    "PendingAction",
    "PromptBuilderComponent",
    "PromptBuilderMixin",
    "SESSION_TIMEOUT_HOURS",
    "StreamingComponent",
    "StreamingMixin",
    "TELEGRAM_MAX_CHARS",
    "_ChatAgentBase",
    "_ChatAgentMixinBase",
    "_sanitize_chat_format",
    "_sanitize_telegram_format",
    "_sanitize_telegram_format_impl",
    "get_client_for_task",
    "get_session",
    "logger",
]

ActionExecutionMixin = ActionExecutionComponent
ActionStateMixin = ActionStateComponent
ExecutionTiersMixin = ExecutionTiersComponent
HistoryMixin = HistoryComponent
PromptBuilderMixin = PromptBuilderComponent
StreamingMixin = StreamingComponent
_ChatAgentMixinBase = _ChatAgentBase
