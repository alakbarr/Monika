# ==============================================================================
# File: application/agent/chat/base.py
# ==============================================================================

"""
Shared logging, constants, and typing infrastructure for ChatAgent mixins.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import TYPE_CHECKING, Any, AsyncGenerator, Dict, List, Optional, Set, Tuple, Union

from monika.domain.ports.agent_chat_runtime_port import AgentChatRuntimePort
from monika.domain.ports.agent_chat_store_port import AgentChatStorePort

if TYPE_CHECKING:
    from monika.application.agent.chat_tool_router import ChatToolRouter
    from monika.application.agent.chat.pending_actions import PendingAction

logger = logging.getLogger("TradingAgent.ChatAgent")


def _get_chat_store() -> AgentChatStorePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("agent_chat_store", AgentChatStorePort)


def _get_chat_runtime() -> AgentChatRuntimePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("agent_chat_runtime_port", AgentChatRuntimePort)


class _ChatAgentBase:
    """Type-checking base contract for ChatAgent modular mixins."""

    if TYPE_CHECKING:
        settings: dict
        user_id: int | str
        principal_id: str
        is_admin: bool
        _client_lite: Any
        _client_medium: Any
        _client_deep: Any
        _client_research: Any
        _client_intent: Any
        _pending_actions: dict[str, PendingAction]
        _pending_charts: list[Any]
        _pending_files: list[tuple[str, Any]]
        last_active: Optional[datetime]
        _tool_router: ChatToolRouter
        guardrail_controller: Any
        execution_service: Optional[Any]
        interface: str
        _active_stream_delta_cb: Optional[Any]
        _domain_role_clients: dict[str, Any]
        _active_session_tier: Optional[str]
        _active_session_model: Optional[str]
        _last_intent_decision: Optional[tuple[str, dict[str, Any]]]
        SESSION_APPROVAL_TTL_HOURS: int
        _consecutive_denials: int
        DENIAL_BREAKER_THRESHOLD: int
        _proposals_paused: bool
        _active_task: Optional[asyncio.Task]
        _interrupt_message: Optional[str]
        _steer_queue: list[str]
        _hard_cancelled: bool
        tool_event_listener: Optional[Any]
        _last_turn_streamed: bool
        _turn_pending_actions: list[PendingAction]
        _last_turn_extra_pendings: list[PendingAction]

        @property
        def _session_approvals(self) -> dict[str, datetime]: ...
        @_session_approvals.setter
        def _session_approvals(self, value: dict[str, datetime]) -> None: ...
        @property
        def _last_intercepted_pending(self) -> Optional[PendingAction]: ...
        @_last_intercepted_pending.setter
        def _last_intercepted_pending(self, value: Optional[PendingAction]) -> None: ...
        def consume_turn_pending_actions(self) -> list[PendingAction]: ...
        def pop_extra_pending_actions(self) -> list[PendingAction]: ...

        @property
        def was_last_turn_streamed(self) -> bool: ...
        @was_last_turn_streamed.setter
        def was_last_turn_streamed(self, value: bool) -> None: ...
        def set_tool_event_listener(self, listener: Optional[Any]) -> None: ...
        def _instrument_executor(self, executor: Any) -> None: ...
        async def _ensure_mcp_tools_synced(self) -> None: ...
        def is_symbol_session_approved(self, symbol: str) -> bool: ...
        def add_session_approval(self, symbol: str) -> datetime: ...
        async def _persist_pending_action(self, action: PendingAction) -> None: ...
        async def _delete_persisted_pending_action(self, action_id: str) -> None: ...
        async def get_pending_action(self, action_id: str) -> Optional[PendingAction]: ...
        def has_pending_action_in_memory(self, action_id: str) -> bool: ...
        async def expire_pending_action(self, action_id: str) -> Optional[PendingAction]: ...
        async def approve_for_session(self, action_id: str) -> tuple[bool, str]: ...
        def is_proposals_paused(self) -> bool: ...
        def is_busy(self) -> bool: ...
        def record_denial(self) -> tuple[bool, str]: ...
        def steer(self, guidance: str) -> str: ...
        def redirect(self, new_task: str) -> bool: ...
        def hard_cancel(self) -> bool: ...
        def interrupt(self) -> bool: ...
        async def reset(self, session_id: Optional[Union[str, int]] = None, hard_delete: bool = True) -> int: ...
        def reset_state(self) -> None: ...
        async def reset_session(
            self, session_id: Optional[Union[str, int]] = None, hard_delete: bool = True
        ) -> int: ...
        async def _resolve_tier_with_sticky(self, clean_message: str, preference: Optional[str] = "auto") -> str: ...
        def resume_proposals(self) -> str: ...
        def pop_pending_charts(self) -> list[Any]: ...
        def pop_pending_files(self) -> list[tuple[str, Any]]: ...
        def _detect_model_preference(self, msg: str) -> Optional[str]: ...
        @staticmethod
        def _strip_tier_command_prefix(user_message: str, preference: str) -> str: ...
        @staticmethod
        def _normalize_tier_preference(preference: Optional[str]) -> str: ...
        def get_domain_client(self, domain_or_intent: str, *, plan_mode: bool = False) -> Any: ...
        def _resolve_domain_intent(
            self, msg: str, *, explicit_domain: Optional[str] = None, plan_mode: bool = False
        ) -> tuple[str, str]: ...
        def _augment_with_session_plan(self, session_id: Optional[str], message: str) -> str: ...
        def _is_macro_event_query(self, text: str) -> bool: ...
        def _inject_macro_playbooks(
            self, system_prompt: Union[str, tuple[str, str]], user_query: str = ""
        ) -> Union[str, tuple[str, str]]: ...
        async def _classify_query_complexity(self, msg: str) -> str: ...
        async def _ensure_intent_signals(self, msg: str) -> Optional[dict[str, Any]]: ...
        def _prepare_cache_invariant_prompt(self, system_prompt: Any, message: str) -> tuple[str, str]: ...
        def _format_user_message_payload(self, user_msg: str, image_bytes: Optional[bytes] = None) -> Any: ...
        async def _build_system_prompt(
            self,
            session: Any,
            *,
            domain_profile: str = "trading",
            task_role: Optional[str] = None,
            task_prompt: str = "",
            client: Optional[Any] = None,
            replied_message_text: Optional[str] = None,
        ) -> tuple[str, str] | str: ...
        def _build_lean_system_prompt(
            self,
            *,
            task_role: str = "chat_fast",
            domain_profile: str = "trading",
            client: Optional[Any] = None,
        ) -> str: ...
        async def _handle_streaming(
            self,
            update: Any,
            context: Any,
            user_message: str,
            session_id: Optional[str] = None,
            typing_callback: Optional[Any] = None,
            status_callback: Optional[Any] = None,
            replied_message_text: Optional[str] = None,
        ) -> tuple[str, Optional[PendingAction]]: ...
        async def _handle_token_callback_stream(
            self,
            user_message: str,
            token_callback: Any,
            session_id: Optional[str] = None,
            typing_callback: Optional[Any] = None,
            status_callback: Optional[Any] = None,
            replied_message_text: Optional[str] = None,
        ) -> tuple[str, Optional[PendingAction]]: ...
        async def _stream_response(
            self,
            update: Any,
            context: Any,
            response_generator: Any,
        ) -> str: ...
        async def _handle_internal(
            self,
            user_message: str,
            typing_callback: Optional[Any] = None,
            status_callback: Optional[Any] = None,
            session_id: Optional[str] = None,
            image_bytes: Optional[bytes] = None,
            explicit_preference: Optional[str] = None,
            replied_message_text: Optional[str] = None,
        ) -> tuple[str, Optional[PendingAction]]: ...
        async def handle(
            self,
            user_message: Union[str, Any],
            context: Optional[Any] = None,
            typing_callback: Optional[Any] = None,
            status_callback: Optional[Any] = None,
            session_id: Optional[str] = None,
            override_text: Optional[str] = None,
            stream: bool = False,
            update: Optional[Any] = None,
            token_callback: Optional[Any] = None,
            image_bytes: Optional[bytes] = None,
            replied_message_text: Optional[str] = None,
            **kwargs: Any,
        ) -> tuple[str, Optional[PendingAction]]: ...
        async def _run_tier_deep_research(
            self,
            system_prompt: Any,
            history: Any,
            message: Any,
            tool_executor: Any = None,
            status_callback: Any = None,
            *,
            domain_profile: str = "trading",
            task_role: Optional[str] = None,
            session: Optional[Any] = None,
        ) -> dict: ...
        async def _run_tier_lite(
            self,
            system_prompt: Any,
            history: Any,
            message: Any,
            tool_executor: Any = None,
            image_bytes: Optional[bytes] = None,
            *,
            domain_profile: str = "trading",
            task_role: Optional[str] = None,
            session: Optional[Any] = None,
        ) -> dict: ...
        async def _run_tier_medium(
            self,
            system_prompt: Any,
            history: Any,
            message: Any,
            tool_executor: Any = None,
            image_bytes: Optional[bytes] = None,
            *,
            domain_profile: str = "trading",
            task_role: Optional[str] = None,
            session: Optional[Any] = None,
        ) -> dict: ...
        async def _run_tier_deep(
            self,
            system_prompt: Any,
            history: Any,
            message: Any,
            tool_executor: Any = None,
            image_bytes: Optional[bytes] = None,
            *,
            domain_profile: str = "trading",
            task_role: Optional[str] = None,
            session: Optional[Any] = None,
        ) -> dict: ...
        def _run_tier_lite_stream(
            self,
            system_prompt: Any,
            history: Any,
            message: Any,
            tool_executor: Any = None,
            *,
            domain_profile: str = "trading",
            task_role: Optional[str] = None,
            session: Optional[Any] = None,
        ) -> AsyncGenerator[str, None]: ...
        def _run_tier_medium_stream(
            self,
            system_prompt: Any,
            history: Any,
            message: Any,
            tool_executor: Any = None,
            *,
            domain_profile: str = "trading",
            task_role: Optional[str] = None,
            session: Optional[Any] = None,
        ) -> AsyncGenerator[str, None]: ...
        def _run_tier_deep_stream(
            self,
            system_prompt: Any,
            history: Any,
            message: Any,
            tool_executor: Any = None,
            *,
            domain_profile: str = "trading",
            task_role: Optional[str] = None,
            session: Optional[Any] = None,
        ) -> AsyncGenerator[str, None]: ...
        async def _run_with_gemini(
            self,
            system_prompt: Any,
            history: Any,
            message: Any,
            tool_executor: Any = None,
            stream: bool = False,
            session: Optional[Any] = None,
        ) -> Any: ...
        async def _run_with_claude(
            self,
            system_prompt: Any,
            history: Any,
            message: Any,
            tool_executor: Any = None,
            stream: bool = False,
            session: Optional[Any] = None,
        ) -> Any: ...
        async def confirm_action(self, action_id: str) -> tuple[bool, str]: ...
        async def reject_action(self, action_id: str) -> str: ...
        async def _execute_action(self, action: PendingAction) -> str: ...
        async def _execute_db_mutation(self, params: dict) -> str: ...
        def _create_pending_action(self, proposed: dict) -> Optional[PendingAction]: ...
        async def _close_durable_failed_turn(
            self, session_id: Optional[str] = None, reason: str = "Turn aborted before completion"
        ) -> None: ...
        async def _save_message(
            self, session: Any, role: str, message: str, session_id: Optional[str] = None
        ) -> None: ...
        async def _load_history(self, session: Any, session_id: Optional[str] = None) -> list[dict]: ...


_ChatAgentMixinBase = _ChatAgentBase
