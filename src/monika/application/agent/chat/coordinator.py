# ==============================================================================
# File: application/agent/chat/coordinator.py
# ==============================================================================

"""
Main ChatAgent coordinator combining modular domain mixins.
"""

from __future__ import annotations

import asyncio
import re
from datetime import datetime
from typing import Any, AsyncContextManager, Optional, Union

from monika.core.primitives.async_tasks import cancel_and_await_task

from monika.application.agent.chat_tool_router import ChatToolRouter
from monika.application.analysis.tools.tools_definitions import (
    OPERATOR_INTERACTIVE_TOOLS,
)
from monika.application.agent.chat.base import _get_chat_runtime, _get_chat_store, logger
from monika.application.agent.chat.pending_actions import PendingAction
from monika.application.agent.chat.action_state import ActionStateComponent
from monika.application.agent.chat.action_execution import ActionExecutionComponent
from monika.application.agent.chat.prompt_builder import PromptBuilderComponent
from monika.application.agent.chat.streaming import StreamingComponent
from monika.application.agent.chat.tiers import ExecutionTiersComponent
from monika.application.agent.chat.history import HistoryComponent


def get_session() -> AsyncContextManager[Any]:
    """Open a managed persistence transaction via AgentChatStorePort."""
    return _get_chat_store().open_tx()


def get_client_for_task(task_role: str, settings: Optional[dict[str, Any]] = None) -> Any:
    """Resolve an LLM task-role client via AgentChatRuntimePort."""
    return _get_chat_runtime().get_client_for_task(task_role, settings=settings)


def _resolve_decision_fallbacks(settings: Optional[dict[str, Any]]) -> list[Any]:
    if not isinstance(settings, dict):
        return []
    llm_cfg = settings.get("llm")
    task_roles = llm_cfg.get("task_roles") if isinstance(llm_cfg, dict) else None
    role_cfg = task_roles.get("decision_chat_intent") if isinstance(task_roles, dict) else None
    fb_models = role_cfg.get("fallbacks") if isinstance(role_cfg, dict) else None
    if not isinstance(fb_models, (list, tuple)) or not fb_models:
        return []
    from monika.domain.ports.runtime_ports import create_llm_client

    out: list[Any] = []
    for raw_mod in fb_models:
        mod = str(raw_mod or "").strip()
        if not mod:
            continue
        try:
            cli = create_llm_client(mod, settings, {"task_role": "decision_chat_intent"})
            if cli is not None:
                out.append(cli)
        except Exception as exc:
            logger.debug("Decision intent fallback client '%s' skipped: %s", mod, exc)
            continue
    return out


class ChatAgent(
    ActionStateComponent,
    ActionExecutionComponent,
    PromptBuilderComponent,
    StreamingComponent,
    ExecutionTiersComponent,
    HistoryComponent,
):
    """
    Mengelola sesi percakapan dengan AI untuk user Telegram tertentu.
    Satu instance per user (disimpan di bot.py).
    """

    def __init__(
        self,
        settings: dict,
        user_id: int | str,
        is_admin: bool = False,
        interface: str = "telegram",
        execution_service: Optional[Any] = None,
        principal_id: Optional[str] = None,
    ):
        from monika.core.security.owner_principal import resolve_owner_principal_id

        self.settings = settings
        self.user_id = user_id
        self.is_admin = is_admin
        self.interface = interface
        self.execution_service = execution_service
        self.principal_id = resolve_owner_principal_id(
            user_id,
            settings=settings,
            is_admin=is_admin,
            interface=interface,
            explicit_principal=principal_id,
        )

        # Unified 4-tier Monika chat roles (zero split-brain across Web/CLI/Telegram):
        # Tier 1 (Fast/Simple): quick queries & low latency
        self._client_lite = get_client_for_task("chat_fast", settings)

        # Tier 2 (Medium): standard operations & execution queries
        self._client_medium = get_client_for_task("chat_medium", settings)

        # Tier 3 (Deep/Complex): deep analytical reasoning
        self._client_deep = get_client_for_task("chat_deep", settings)

        # Tier 4 (Deep Research): ad-hoc multi-source research & market intelligence
        self._client_research = get_client_for_task("deep_research", settings)

        # Fast-reflex intent tier router (<100ms) for Auto mode
        self._client_intent = get_client_for_task("decision_chat_intent", settings)
        self._client_intent_fallbacks = self._resolve_intent_fallbacks(settings)
        self._turn_intent_signals: Optional[dict[str, Any]] = None
        self._domain_role_clients: dict[str, Any] = {}

        self._pending_actions: dict[str, PendingAction] = {}
        self._pending_charts: list[Any] = []
        self._pending_files: list[tuple[str, Any]] = []
        self.last_active: Optional[datetime] = None
        self._tool_router = ChatToolRouter(OPERATOR_INTERACTIVE_TOOLS)

        from monika.application.analysis.tools.tool_guardrails import ToolGuardrailController

        self.guardrail_controller = ToolGuardrailController(self.settings)

        # HIGH-3: Session-Level Tool Approval Gate delegated to UserApprovalService SSoT (TTL 4h)
        self._approval_scope_id: str = f"chat:{self.user_id}:{id(self)}"
        self.SESSION_APPROVAL_TTL_HOURS: int = 4

        # M3: Denial Circuit Breaker
        self._consecutive_denials: int = 0
        self.DENIAL_BREAKER_THRESHOLD: int = 3
        self._proposals_paused: bool = False

        # 3-Tier Interruption State (steer, redirect, hard_cancel)
        self._active_task: Optional[asyncio.Task] = None
        self._interrupt_message: Optional[str] = None
        self._last_turn_context: dict[str, dict[str, Any]] = {}
        self._active_turn_session_key: Optional[str] = None
        self._steer_queue: list[str] = []
        self._hard_cancelled: bool = False

        # Tool event listener for dashboard WebSocket streaming
        self.tool_event_listener: Optional[Any] = None
        self._active_stream_delta_cb: Optional[Any] = None
        self._last_turn_streamed: bool = False
        self._turn_pending_actions: list[PendingAction] = []
        self._last_turn_extra_pendings: list[PendingAction] = []
        self._background_tasks: set[asyncio.Task[Any]] = set()

        # Sticky Session Model Affinity (preserves KV cache across multi-turn dialogue)
        self._active_session_tier: Optional[str] = None
        self._active_session_model: Optional[str] = None
        self._last_intent_decision: Optional[tuple[str, dict[str, Any]]] = None

    @property
    def _session_approvals(self) -> dict[str, datetime]:
        from monika.application.agent.harness.user_approval_service import get_user_approval_service

        scope_id = getattr(self, "_approval_scope_id", f"chat:{getattr(self, 'user_id', 'anon')}:{id(self)}")
        return get_user_approval_service().get_symbol_grant_store(scope_id)

    @_session_approvals.setter
    def _session_approvals(self, value: dict[str, datetime]) -> None:
        store = self._session_approvals
        store.clear()
        if isinstance(value, dict):
            store.update(value)

    @property
    def _last_intercepted_pending(self) -> Optional[PendingAction]:
        queue = getattr(self, "_turn_pending_actions", None)
        return queue[-1] if isinstance(queue, list) and queue else None

    @_last_intercepted_pending.setter
    def _last_intercepted_pending(self, value: Optional[PendingAction]) -> None:
        queue = getattr(self, "_turn_pending_actions", None)
        if not isinstance(queue, list):
            queue = []
            self._turn_pending_actions = queue
        if value is None:
            queue.clear()
        elif not any(getattr(p, "action_id", None) == getattr(value, "action_id", object()) for p in queue):
            queue.append(value)

    def consume_turn_pending_actions(self) -> list[PendingAction]:
        """Pop and return all PendingActions accumulated during the current turn in FIFO order."""
        queue = getattr(self, "_turn_pending_actions", None)
        if not isinstance(queue, list):
            return []
        items = list(queue)
        queue.clear()
        return items

    def pop_extra_pending_actions(self) -> list[PendingAction]:
        """Pop any additional interactive PendingActions queued beyond the primary returned pending item."""
        extras = getattr(self, "_last_turn_extra_pendings", None)
        if not isinstance(extras, list) or not extras:
            return []
        items = list(extras)
        extras.clear()
        return items

    async def reset(self, session_id: Optional[Union[str, int]] = None, hard_delete: bool = True) -> int:
        """
        Hard-resets current chat session:
        1. Purges conversation history from database & SessionDbWal.
        2. Clears all pending actions, charts, files, and session approvals.
        3. Clears denial breaker, steer queue, and sticky model affinity.
        """
        target_id = str(session_id) if session_id is not None else str(self.user_id)
        deleted_count = await self.reset_session(target_id, hard_delete=hard_delete)
        self.reset_state()
        logger.info(f"[ChatAgent] Hard reset complete for user/session '{target_id}' ({deleted_count} msgs deleted).")
        return deleted_count

    def reset_state(self) -> None:
        """Resets all in-memory operational state without dropping database history."""
        self._pending_actions.clear()
        self._pending_charts.clear()
        self._pending_files.clear()
        from monika.application.agent.harness.user_approval_service import get_user_approval_service

        get_user_approval_service().clear_symbol_session_store(self._approval_scope_id)
        self._consecutive_denials = 0
        self._proposals_paused = False
        self._steer_queue.clear()
        self._hard_cancelled = False
        self._active_session_tier = None
        self._active_session_model = None
        self._last_intent_decision = None
        self._domain_role_clients.clear()
        self._turn_pending_actions.clear()
        self._last_turn_extra_pendings.clear()
        self._last_turn_context.clear()
        self._active_turn_session_key = None
        self._interrupt_message = None

    @staticmethod
    def resolve_domain_task_role(domain_or_intent: str, *, plan_mode: bool = False) -> str:
        """Resolve a general/coding/research/CUA intent or hint to its canonical G9 task_role."""
        if plan_mode:
            return "plan_architect"
        key = (domain_or_intent or "").strip().lower()
        mapping = {
            "coding": "coding_agent",
            "coding_dev": "coding_agent",
            "coding_agent": "coding_agent",
            "code_review": "code_reviewer",
            "code_reviewer": "code_reviewer",
            "review": "code_reviewer",
            "plan": "plan_architect",
            "plan_architect": "plan_architect",
            "repo_research": "repo_researcher",
            "repo_researcher": "repo_researcher",
            "codebase_research": "repo_researcher",
            "cua": "cua_desktop_operator",
            "os_cua": "cua_desktop_operator",
            "desktop": "cua_desktop_operator",
            "cua_desktop_operator": "cua_desktop_operator",
            "research": "deep_research",
            "deep_research": "deep_research",
            "deep_research_synthesis": "deep_research_synthesizer",
            "deep_research_synthesizer": "deep_research_synthesizer",
            "devops": "coding_agent",
            "general": "chat_medium",
            "trading": "chat_medium",
            "chat": "chat_medium",
            "fast": "chat_fast",
            "medium": "chat_medium",
            "deep": "chat_deep",
            "chat_fast": "chat_fast",
            "chat_medium": "chat_medium",
            "chat_deep": "chat_deep",
            "chat_interactive_fast": "chat_fast",
            "chat_interactive_balanced": "chat_medium",
            "chat_interactive_reasoning": "chat_deep",
            "chat_interactive_pro": "deep_research",
            "chat_telegram": "chat_fast",
            "chat_telegram_medium": "chat_medium",
            "chat_telegram_complex": "chat_deep",
        }
        return mapping.get(key, "chat_medium")

    def get_domain_client(self, domain_or_intent: str, *, plan_mode: bool = False) -> Any:
        """Lazily resolve and cache an LLM client for a G9 domain task_role."""
        role = self.resolve_domain_task_role(domain_or_intent, plan_mode=plan_mode)
        if role not in self._domain_role_clients:
            self._domain_role_clients[role] = get_client_for_task(role, self.settings)
        return self._domain_role_clients[role]

    async def _resolve_tier_with_sticky(self, clean_message: str, preference: Optional[str] = "auto") -> str:
        """Resolves model tier respecting manual overrides, deep research intent, and sticky session affinity."""
        pref = preference or "auto"
        if pref != "auto":
            self._active_session_tier = pref
            return pref

        complexity = await self._classify_query_complexity(clean_message)
        if complexity == "deep_research":
            return "deep_research"

        resolved_tier = (
            "tier_lite" if complexity == "simple" else ("tier_medium" if complexity == "medium" else "tier_deep")
        )

        is_sticky_enabled = self.settings.get("llm", {}).get("chat_sticky_model", True)
        if is_sticky_enabled and self._active_session_tier and self._active_session_tier != "deep_research":
            tier_order = {"tier_lite": 1, "tier_medium": 2, "tier_deep": 3}
            if tier_order.get(resolved_tier, 1) > tier_order.get(self._active_session_tier, 1):
                self._active_session_tier = resolved_tier
            return self._active_session_tier

        if is_sticky_enabled:
            self._active_session_tier = resolved_tier
        return resolved_tier

    def is_busy(self) -> bool:
        """Check if chat agent is currently processing a turn."""
        return self._active_task is not None and not self._active_task.done()

    def steer(self, guidance: str) -> str:
        """
        Tier 1 Interruption: Injects guidance into current active turn without aborting.
        Guidance is consumed before the next tool call / model turn.
        """
        self._steer_queue.append(guidance)
        logger.info(f"[ChatAgent] Steer guidance queued for user {self.user_id}: {guidance}")
        return f"Steer guidance registered: '{guidance}'. It will guide the next analytical step."

    def redirect(self, new_task: str) -> bool:
        """
        Tier 2 Interruption: Gracefully cancels the current ongoing turn and sets up redirect message.
        """
        if self._active_task and not self._active_task.done():
            self._interrupt_message = f"Redirected to: {new_task}"
            self._active_task.cancel()
            self._active_task = None
            logger.info(f"[ChatAgent] Turn redirected for user {self.user_id}: {new_task}")
            return True
        return False

    def hard_cancel(self) -> bool:
        """
        Tier 3 Interruption: Hard-aborts current turn, clears steer queue, and resets agent state.
        """
        self._hard_cancelled = True
        self._steer_queue.clear()
        if self._active_task and not self._active_task.done():
            self._active_task.cancel()
            self._active_task = None
            logger.info(f"[ChatAgent] Hard cancel executed for user {self.user_id}.")
            return True
        return False

    def interrupt(self, redirect_message: str = "Turn interrupted by user") -> bool:
        """Backward compatibility: calls redirect."""
        return self.redirect(redirect_message)

    @staticmethod
    def _resolve_intent_fallbacks(settings: Optional[dict[str, Any]]) -> list[Any]:
        return _resolve_decision_fallbacks(settings)

    def pop_pending_charts(self) -> list[Any]:
        """Ambil dan bersihkan chart PNG buffer yang tertunda dikirim."""
        charts = list(self._pending_charts)
        self._pending_charts.clear()
        return charts

    def pop_pending_files(self) -> list[tuple[str, Any]]:
        """Ambil dan bersihkan file/dokumen yang tertunda dikirim ke user."""
        files = list(self._pending_files)
        self._pending_files.clear()
        return files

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
    ) -> tuple[str, Optional[PendingAction]]:
        """Memproses pesan dari user dengan dukungan active turn interruption, topic isolation, dan token streaming."""
        self._active_task = asyncio.current_task()
        self.was_last_turn_streamed = False
        self._last_turn_streamed = False
        try:
            effective_update = update
            if not isinstance(user_message, str):
                effective_update = user_message
                text = override_text or (
                    effective_update.message.text
                    if hasattr(effective_update, "message")
                    and effective_update.message
                    and effective_update.message.text
                    else ""
                )
            else:
                text = override_text if override_text is not None else user_message

            eff_replied = replied_message_text
            if not eff_replied and effective_update is not None:
                upd_msg = getattr(effective_update, "message", None)
                rep_obj = getattr(upd_msg, "reply_to_message", None) if upd_msg is not None else None
                if rep_obj is not None:
                    rt = getattr(rep_obj, "text", None)
                    rc = getattr(rep_obj, "caption", None)
                    eff_replied = (
                        rt.strip()
                        if isinstance(rt, str) and rt.strip()
                        else (rc.strip() if isinstance(rc, str) and rc.strip() else None)
                    )

            # Stream response if requested and update is available, provided it is not an action query requiring ToolExecutor and interactive cards
            is_action_query = bool(
                re.search(
                    r"\b(close|tutup|modify|ubah|override|batalkan|cancel|adjust|geser|buy|beli|sell|jual|trade|eksekusi|pause|jeda|hentikan|stop|resume|lanjutkan|emergency|panic)\b",
                    text,
                    re.IGNORECASE,
                )
            )
            if (
                stream
                and not is_action_query
                and not image_bytes
                and effective_update
                and (hasattr(effective_update, "message") or hasattr(effective_update, "reply_text"))
            ):
                return await self._handle_streaming(
                    update=effective_update,
                    context=context,
                    user_message=text,
                    session_id=session_id,
                    typing_callback=typing_callback,
                    status_callback=status_callback,
                    replied_message_text=eff_replied,
                )

            if token_callback and not is_action_query and not image_bytes:
                return await self._handle_token_callback_stream(
                    user_message=text,
                    token_callback=token_callback,
                    session_id=session_id,
                    typing_callback=typing_callback,
                    status_callback=status_callback,
                    replied_message_text=eff_replied,
                )

            return await self._handle_internal(
                user_message=text,
                typing_callback=typing_callback,
                status_callback=status_callback,
                session_id=session_id,
                image_bytes=image_bytes,
                replied_message_text=eff_replied,
            )
        except asyncio.CancelledError:
            interrupt_note = self._interrupt_message or "Turn was interrupted."
            self._interrupt_message = None
            logger.info(f"[ChatAgent] Turn interrupted for user {self.user_id}: {interrupt_note}")
            await self._close_durable_failed_turn(session_id=session_id, reason=interrupt_note)
            raise
        except Exception as unhandled_exc:
            from monika.application.agent.error_classifier import classify_api_error

            classified = classify_api_error(unhandled_exc)
            reason_str = classified.reason.value if classified.reason else "UNKNOWN"
            err_msg = f"Maaf, terjadi kendala teknis: {reason_str}. {classified.message}"
            logger.error(f"[ChatAgent] Unhandled turn exception: {unhandled_exc}", exc_info=True)
            await self._close_durable_failed_turn(session_id=session_id, reason=f"Error: {reason_str}")
            return f"[PERINGATAN] {err_msg}", None
        finally:
            self._active_task = None

    async def _handle_internal(
        self,
        user_message: str,
        typing_callback: Optional[Any] = None,
        status_callback: Optional[Any] = None,
        session_id: Optional[str] = None,
        image_bytes: Optional[bytes] = None,
        explicit_preference: Optional[str] = None,
        replied_message_text: Optional[str] = None,
    ) -> tuple[str, Optional[PendingAction]]:
        """Logika internal pemrosesan pesan dari user."""
        self._last_turn_streamed = False
        import re

        from monika.application.analysis.tools.tool_executor import ToolExecutor

        # Synchronize active MCP tools into ChatToolRouter
        await self._ensure_mcp_tools_synced()

        # Tentukan model
        clean_message = user_message
        if explicit_preference:
            preference = self._normalize_tier_preference(explicit_preference)
        else:
            raw_pref = self._detect_model_preference(user_message)
            clean_message = self._strip_tier_command_prefix(user_message, raw_pref)
            preference = self._normalize_tier_preference(raw_pref)

        if preference != "auto":
            self._active_session_tier = preference

        # Check hard cancel state
        if self._hard_cancelled:
            self._hard_cancelled = False
            return "[PERINGATAN] Sesi sebelumnya dibatalkan secara penuh (Hard Cancel).", None

        # Check and inject steer guidance if present
        if self._steer_queue:
            guidance_text = "\n".join(f"- {g}" for g in self._steer_queue)
            self._steer_queue.clear()
            clean_message = f"[OPERATOR STEERING GUIDANCE]:\n{guidance_text}\n\n{clean_message}"

        # Prompt injection safety pre-flight check
        try:
            from monika.core.security.prompt_injection_scanner import PromptInjectionScanner

            scan_res = PromptInjectionScanner.scan(clean_message, threshold=0.75)
            if not scan_res.is_safe:
                logger.warning(
                    f"[ChatAgent] Rejected hostile message from user {self.user_id}: {scan_res.rejection_reason}"
                )
                return (
                    f"[KEAMANAN] Pesan ditolak karena terdeteksi potensi prompt injection/adversarial jailbreak ({scan_res.rejection_reason}).",
                    None,
                )
            if scan_res.sanitized_text and scan_res.threat_score > 0.0:
                clean_message = scan_res.sanitized_text
        except Exception as scan_err:
            logger.debug(f"[ChatAgent] Prompt injection pre-flight non-fatal error: {scan_err}")

        explicit_domain = (
            "research"
            if (explicit_preference == "deep_research" or re.match(r"^\s*/research\b", user_message, re.IGNORECASE))
            else None
        )
        ctx_key = str(session_id or self.user_id)
        self._active_turn_session_key = ctx_key
        domain_profile, domain_task_role = self._resolve_domain_intent(
            clean_message,
            explicit_domain=explicit_domain,
        )

        # Trading interceptors (pause/resume/ad-hoc LangGraph rerun) apply strictly in trading domain
        if preference == "auto" and domain_profile == "trading":
            from monika.application.agent.chat._coordinator_response_verifier import (
                try_intercept_trading_command,
            )

            intercepted = await try_intercept_trading_command(
                self, clean_message, status_callback, session_id, get_session
            )
            if intercepted is not None:
                return intercepted
        self._last_intercepted_pending = None
        stripped_msg = clean_message.strip()
        is_pure_greeting = bool(
            len(stripped_msg) < 20
            and re.match(
                r"^(?:halo|hai|hi|hello|tes|ping|makasih|terima\s*kasih|thanks|ok|siap)[!.\s]*$",
                stripped_msg,
                re.I,
            )
        )
        turn_intent: Optional[dict[str, Any]] = None
        if stripped_msg and not stripped_msg.lstrip().startswith("/") and not is_pure_greeting:
            turn_intent = await self._ensure_intent_signals(
                clean_message,
                domain_hint=domain_profile,
                has_image=bool(image_bytes),
                replied_text=replied_message_text,
            )

        self._turn_intent_signals = turn_intent
        try:
            if domain_profile in ("trading", "general"):
                preference = await self._resolve_tier_with_sticky(clean_message, preference)
            elif preference == "auto":
                preference = "tier_deep"
        finally:
            self._turn_intent_signals = None

        if domain_profile in ("coding", "devops", "cua"):
            resolved_task_role = domain_task_role
            client = self.get_domain_client(resolved_task_role)
        elif domain_profile == "research":
            resolved_task_role = "deep_research_synthesizer" if preference == "deep_research" else "deep_research"
            if preference == "tier_lite":
                client = self._client_lite
            elif preference == "tier_medium":
                client = self._client_medium
            else:
                client = self._client_research
        elif preference == "deep_research":
            resolved_task_role = "deep_research"
            client = self._client_research
        elif preference == "tier_lite":
            resolved_task_role = "chat_fast"
            client = self._client_lite
        elif preference == "tier_medium":
            resolved_task_role = "chat_medium"
            client = self._client_medium
        else:
            resolved_task_role = "chat_deep"
            client = self._client_deep

        model_name = getattr(client, "model_name", None) or getattr(client, "model", "AI")
        model_label = f"{model_name}" if isinstance(model_name, str) and model_name else resolved_task_role

        # Progress Heartbeat & Typing Loop (runs every 4 seconds during tool/LLM processing)
        heartbeat_task = None
        if typing_callback:

            async def _heartbeat_loop():
                try:
                    while True:
                        await asyncio.sleep(4.0)
                        try:
                            res = typing_callback()
                            if asyncio.iscoroutine(res):
                                await res
                        except Exception as exc:
                            logger.debug("Chat coordinator typing callback skipped: %s", exc)
                except asyncio.CancelledError:
                    logger.debug("Chat coordinator typing heartbeat cancelled")
                    raise

            heartbeat_task = asyncio.create_task(_heartbeat_loop())

        if preference == "deep_research" and status_callback:
            try:
                res = status_callback(" Memulai riset mendalam...")
                if asyncio.iscoroutine(res):
                    await res
            except Exception as _st_err:
                logger.debug(f"Failed to send deep research status: {_st_err}")

        try:
            async with get_session() as session:
                history = await self._load_history(session, session_id=session_id)
                db_message = (
                    re.sub(
                        r"<volatile_overlay>[\s\S]*?</volatile_overlay>\s*"
                        r"|<context_snapshot>[\s\S]*?</context_snapshot>\s*"
                        r"|<untrusted_document[^>]*>[\s\S]*?</untrusted_document>\s*",
                        "[Uploaded document content omitted from history]\n",
                        clean_message,
                    ).strip()
                    or clean_message
                )
                await self._save_message(session, "user", db_message, session_id=session_id)
                effective_message = self._augment_with_session_plan(session_id, clean_message)
                system_prompt = await self._build_system_prompt(
                    session,
                    domain_profile=domain_profile,
                    task_role=resolved_task_role,
                    task_prompt=effective_message,
                    client=client,
                    replied_message_text=replied_message_text,
                )
                executor = ToolExecutor(session, settings=self.settings)
                executor.user_id = str(getattr(self, "user_id", "") or "") or None
                executor.principal_id = getattr(self, "principal_id", None) or executor.user_id
                executor.session_id = str(session_id) if session_id else None
                executor.is_admin = getattr(self, "is_admin", False)
                if "<untrusted_document" in clean_message:
                    from monika.core.security.provenance_taint import ProvenanceTag

                    executor.untrusted_content_ingested = True
                    executor.provenance_tags.append(
                        ProvenanceTag(kind="untrusted_external", source_tool="chat_document")
                    )
                self._instrument_executor(executor)

                if preference == "deep_research":
                    response = await self._run_tier_deep_research(
                        system_prompt,
                        history,
                        effective_message,
                        tool_executor=executor,
                        status_callback=status_callback,
                        domain_profile=domain_profile,
                        task_role=resolved_task_role,
                        session=session,
                    )
                elif preference == "tier_lite":
                    response = await self._run_tier_lite(
                        system_prompt,
                        history,
                        effective_message,
                        tool_executor=executor,
                        image_bytes=image_bytes,
                        domain_profile=domain_profile,
                        task_role=resolved_task_role,
                        session=session,
                    )
                elif preference == "tier_medium":
                    response = await self._run_tier_medium(
                        system_prompt,
                        history,
                        effective_message,
                        tool_executor=executor,
                        image_bytes=image_bytes,
                        domain_profile=domain_profile,
                        task_role=resolved_task_role,
                        session=session,
                    )
                else:
                    response = await self._run_tier_deep(
                        system_prompt,
                        history,
                        effective_message,
                        tool_executor=executor,
                        image_bytes=image_bytes,
                        domain_profile=domain_profile,
                        task_role=resolved_task_role,
                        session=session,
                    )

                if getattr(executor, "_pending_charts", None):
                    self._pending_charts.extend(executor._pending_charts.values())
                    executor._pending_charts.clear()
                if hasattr(executor, "pop_pending_files"):
                    self._pending_files.extend(executor.pop_pending_files())
        finally:
            await cancel_and_await_task(heartbeat_task, name="chat_coordinator.heartbeat", logger=logger)

        if isinstance(response, dict):
            ev_tools = [
                str(ev.get("tool"))
                for ev in (response.get("tool_evidence") or [])
                if isinstance(ev, dict) and ev.get("tool")
            ]
            last_map = getattr(self, "_last_turn_context", None)
            if not isinstance(last_map, dict):
                last_map = {}
                self._last_turn_context = last_map
            prev_entry = last_map.get(ctx_key) or {}
            last_map[ctx_key] = {
                "domain_profile": domain_profile,
                "preference": preference,
                "prior_tools": ev_tools or list(prev_entry.get("prior_tools") or ()),
                "query": clean_message[:200],
            }
        if isinstance(response, dict) and response.get("tool_evidence"):
            await self._save_tool_digests(session_id, list(response["tool_evidence"]))

        from monika.application.agent.chat._coordinator_response_verifier import (
            verify_and_finalize_chat_response,
        )

        return await verify_and_finalize_chat_response(
            self,
            clean_message=clean_message,
            response=response,
            preference=preference,
            domain_profile=domain_profile,
            resolved_task_role=resolved_task_role,
            model_label=model_label,
            system_prompt=system_prompt,
            history=history,
            session_id=session_id,
            get_session_fn=get_session,
            tool_executor_cls=ToolExecutor,
        )

    def reload_llm_settings(self, new_settings: dict[str, Any]) -> None:
        """Hot-reload chat tier LLM clients after a live model/task-role configuration update."""
        self.settings = new_settings
        self._client_lite = get_client_for_task("chat_fast", new_settings)
        self._client_medium = get_client_for_task("chat_medium", new_settings)
        self._client_deep = get_client_for_task("chat_deep", new_settings)
        self._client_research = get_client_for_task("deep_research", new_settings)
        self._client_intent = get_client_for_task("decision_chat_intent", new_settings)
        self._client_intent_fallbacks = self._resolve_intent_fallbacks(new_settings)
        self._domain_role_clients.clear()
        self._active_session_tier = None
        self._active_session_model = None
