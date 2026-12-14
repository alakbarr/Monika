# ==============================================================================
# File: application/agent/chat/streaming.py
# ==============================================================================

"""
Token streaming, executor event instrumentation, and MCP synchronization.
"""

from __future__ import annotations

import asyncio
import re
from monika.application.agent.chat.pending_actions import PendingAction
from typing import Any, AsyncContextManager, Optional

from monika.application.agent.chat.base import _ChatAgentBase, _get_chat_runtime, _get_chat_store, logger
from monika.application.analysis.tools.session_scope import get_active_workspace_cwd
from monika.core.security.permission_policy import PermissionPolicy, resolve_autonomy_mode
from monika.core.security.tool_classification import (
    FILE_WRITE_TOOLS as FILE_WRITE_TOOLS,
    MUTATING_ACTIONS_MAP as MUTATING_ACTIONS_MAP,
    classify_extended_hitl_tool as classify_extended_hitl_tool,
    is_mutating_mcp_tool as is_mutating_mcp_tool,
    is_safe_read_only_terminal as is_safe_read_only_terminal,
)

_FILE_WRITE_TOOLS = FILE_WRITE_TOOLS
_MUTATING_ACTION_VALUES = frozenset(MUTATING_ACTIONS_MAP.values())

__all__ = [
    "FILE_WRITE_TOOLS",
    "MUTATING_ACTIONS_MAP",
    "PendingAction",
    "StreamingComponent",
    "StreamingMixin",
    "_FILE_WRITE_TOOLS",
    "classify_extended_hitl_tool",
    "get_session",
    "is_mutating_mcp_tool",
    "is_safe_read_only_terminal",
]


def get_session() -> AsyncContextManager[Any]:
    """Open a managed persistence transaction via AgentChatStorePort."""
    return _get_chat_store().open_tx()


class StreamingComponent(_ChatAgentBase):
    """Mixin managing token streaming, tool callbacks, and live event interception."""

    @property
    def was_last_turn_streamed(self) -> bool:
        """Returns True if the most recent turn was successfully rendered via live streaming."""
        return getattr(self, "_last_turn_streamed", False)

    @was_last_turn_streamed.setter
    def was_last_turn_streamed(self, value: bool) -> None:
        self._last_turn_streamed = bool(value)

    def set_tool_event_listener(self, listener: Optional[Any]):
        """Register a callback for tool events ('start' and 'result')."""
        self.tool_event_listener = listener

    def _evaluate_hitl_gate(
        self,
        executor: Any,
        tool_name: str,
        tool_input: Optional[dict],
    ) -> Optional[dict[str, Any]]:
        if not (tool_name or "").strip():
            return None
        args = tool_input or {}
        cua_cfg = (getattr(self, "settings", None) or {}).get("cua") or {}
        allow_unprompted = bool(
            cua_cfg.get("allow_unprompted_screenshot", False) if isinstance(cua_cfg, dict) else False
        )
        eff_ctx: dict[str, Any] = {
            "interface": getattr(self, "interface", "telegram"),
            "allow_unprompted_screenshot": allow_unprompted,
        }
        ws_cwd = get_active_workspace_cwd(eff_ctx)
        if ws_cwd:
            eff_ctx["workspace_cwd"] = ws_cwd
        mode = resolve_autonomy_mode(
            guard_context=eff_ctx,
            settings=getattr(self, "settings", None),
            interface=getattr(self, "interface", "telegram"),
        )
        decision = PermissionPolicy.evaluate(
            tool_name,
            args,
            mode=mode,
            guard_context=eff_ctx,
            allow_unprompted_screenshot=allow_unprompted,
            untrusted_content_ingested=bool(getattr(executor, "untrusted_content_ingested", False)),
            defer_hardline_in_supervised=True,
        )
        if decision.decision == "allow":
            return None
        if decision.decision == "deny":
            return {
                "status": "blocked_by_safety_fortress",
                "reason": decision.reason,
                "error": decision.detail,
            }

        action_type = str(decision.action_type or tool_name)
        if action_type in ("mcp_write", "file_write", "exit_plan_mode") or (
            action_type not in ("execute_terminal_command", "desktop_gui_action")
            and action_type not in _MUTATING_ACTION_VALUES
        ):
            payload_params: Any = {"tool_name": tool_name, "args": args}
        else:
            payload_params = args

        pending = self._create_pending_action(
            {
                "action_type": action_type,
                "params": payload_params,
                "description": decision.detail or f"Protected tool execution: {tool_name}",
            }
        )
        if pending is None:
            if action_type == "execute_terminal_command" and getattr(self, "is_admin", None) is False:
                logger.warning("[SafetyFortress] Non-admin terminal call rejected by RBAC.")
                return {
                    "status": "blocked_by_safety_fortress",
                    "blocked_by_rbac": True,
                    "error": "Akses Ditolak: eksekusi terminal mutating hanya diizinkan untuk Admin.",
                }
            if (
                action_type == "desktop_gui_action"
                or (
                    action_type not in ("mcp_write", "file_write", "exit_plan_mode", "execute_terminal_command")
                    and action_type not in _MUTATING_ACTION_VALUES
                )
            ) and not getattr(self, "is_admin", False):
                logger.warning(f"[SafetyFortress] Non-admin protected tool '{tool_name}' rejected by RBAC.")
                return {
                    "status": "blocked_by_rbac",
                    "error": f"Akses Ditolak: tool terproteksi '{tool_name}' hanya diizinkan untuk Admin.",
                }
            logger.warning(f"[SafetyFortress] Tool '{tool_name}' blocked: approval channel unavailable.")
            return {
                "status": "blocked_by_safety_fortress",
                "error": f"Tool '{tool_name}' requires operator approval, but no approval channel is available.",
            }

        self._last_intercepted_pending = pending
        logger.info(
            f"[SafetyFortress] Intercepted tool '{tool_name}' ({action_type}) -> PendingAction #{pending.action_id}"
        )
        return {
            "status": "pending_operator_approval",
            "action_id": pending.action_id,
            "action_type": action_type,
            "message": (
                f"{decision.detail or tool_name} requires operator authorization. "
                f"Proposal #{pending.action_id} generated for operator confirmation."
            ),
        }

    def _instrument_executor(self, executor: Any):
        """Wrap ToolExecutor.execute to notify tool_event_listener if set and enforce Safety Fortress gating."""
        if getattr(self, "principal_id", None) and not getattr(executor, "principal_id", None):
            executor.principal_id = str(getattr(self, "principal_id", "")).strip() or None
        orig_exec = executor.execute
        listener = self.tool_event_listener

        async def _wrapped_exec(tool_name: str, tool_input: dict) -> Any:
            raw_tool_name = tool_name
            from monika.application.analysis.tools.unified_registry import unified_tool_registry

            resolved_name = unified_tool_registry.resolve_name(tool_name)
            if resolved_name:
                tool_name = resolved_name

            # Safety Fortress Gate: Block propose_action immediately when Denial Circuit Breaker is tripped
            if tool_name == "propose_action":
                if getattr(self, "_proposals_paused", False):
                    logger.warning("[SafetyFortress] propose_action blocked: denial circuit breaker is active.")
                    return {
                        "status": "blocked_by_denial_circuit_breaker",
                        "error": (
                            "DENIAL_CIRCUIT_BREAKER_ACTIVE: Auto-proposals are paused after 3 consecutive "
                            "operator denials. Operator must run /resume_proposals to re-enable."
                        ),
                    }
                stale_syms = getattr(self, "_turn_stale_quote_symbols", None)
                prop_type = str((tool_input or {}).get("action_type", "")).lower().strip()
                prop_params = (tool_input or {}).get("params") or {}
                prop_sym = (
                    str(prop_params.get("symbol", "")).upper().replace("/", "") if isinstance(prop_params, dict) else ""
                )
                if prop_type == "place_order" and isinstance(stale_syms, set) and prop_sym and prop_sym in stale_syms:
                    logger.warning(f"[SafetyFortress] place_order for {prop_sym} blocked: quote is stale/unavailable.")
                    return {
                        "status": "blocked_stale_quote",
                        "error": (
                            f"STALE_OR_UNAVAILABLE_QUOTE: Refusing to propose order for {prop_sym} because "
                            "live market quote is stale or unavailable (Fail-Closed)."
                        ),
                    }

            gate_result = self._evaluate_hitl_gate(executor, tool_name, tool_input)
            if gate_result is not None:
                return gate_result

            if listener:
                try:
                    cb = listener("start", {"tool": raw_tool_name, "input": tool_input})
                    if asyncio.iscoroutine(cb):
                        await cb
                except Exception as e:
                    logger.debug(f"[ChatAgent] Error in tool listener start: {e}")

            res = await orig_exec(raw_tool_name, tool_input)

            if (
                tool_name in ("memory", "user_memory", "curated_memory")
                and isinstance(res, dict)
                and res.get("status") == "success"
            ):
                action_val = str((tool_input or {}).get("action", "")).lower().strip()
                if action_val != "list":
                    frozen_cache = getattr(self, "_frozen_memory_snapshots", None)
                    if isinstance(frozen_cache, dict):
                        frozen_cache.clear()

            if tool_name == "get_market_quote" and isinstance(res, dict):
                q_sym = str(res.get("symbol") or (tool_input or {}).get("symbol") or "").upper().replace("/", "")
                stale_set = getattr(self, "_turn_stale_quote_symbols", None)
                if not isinstance(stale_set, set):
                    stale_set = set()
                    setattr(self, "_turn_stale_quote_symbols", stale_set)
                if q_sym:
                    if res.get("is_stale") or res.get("status") in ("stale_quote", "no_data", "invalid_quote"):
                        stale_set.add(q_sym)
                    elif res.get("status") == "success":
                        stale_set.discard(q_sym)

            if listener:
                try:
                    summary = str(res)
                    if len(summary) > 120:
                        summary = summary[:120] + "..."
                    cb = listener("result", {"tool": raw_tool_name, "summary": summary, "result": res})
                    if asyncio.iscoroutine(cb):
                        await cb
                except Exception as e:
                    logger.debug(f"[ChatAgent] Error in tool listener result: {e}")

            return res

        executor.execute = _wrapped_exec
        setattr(executor, "_monika_hitl_instrumented", True)

    async def _ensure_mcp_tools_synced(self):
        """Ensure active MCP servers are initialized and bridged tools are added to _tool_router."""
        if getattr(self, "_mcp_synced", False):
            return
        try:
            from monika.application.analysis.tools.unified_registry import unified_tool_registry

            await _get_chat_runtime().initialize_mcp_servers(self.settings)
            if hasattr(unified_tool_registry, "_ensure_builtins_loaded"):
                unified_tool_registry._ensure_builtins_loaded()
            mcp_tool_defs = []
            for t_name, entry in getattr(unified_tool_registry, "_tools", {}).items():
                if str(t_name).startswith("mcp_") and hasattr(entry, "get_anthropic_schema"):
                    mcp_tool_defs.append(entry.get_anthropic_schema())
            if mcp_tool_defs:
                self._tool_router.update_tools(mcp_tool_defs)
            self._mcp_synced = True
            logger.info(f"[ChatAgent] Synchronized {len(mcp_tool_defs)} MCP tools into ChatToolRouter.")
        except Exception as e:
            logger.warning(f"[ChatAgent] MCP tools sync non-fatal error: {e}")

    async def _handle_streaming(
        self,
        update: Any,
        context: Any,
        user_message: str,
        session_id: Optional[str] = None,
        typing_callback: Optional[Any] = None,
        status_callback: Optional[Any] = None,
        replied_message_text: Optional[str] = None,
    ) -> tuple[str, Optional[PendingAction]]:
        """Headless fallback for streaming requests with external update objects."""
        return await self._handle_internal(
            user_message=user_message,
            session_id=session_id,
            typing_callback=typing_callback,
            status_callback=status_callback,
            replied_message_text=replied_message_text,
        )

    async def _handle_token_callback_stream(
        self,
        user_message: str,
        token_callback: Any,
        session_id: Optional[str] = None,
        typing_callback: Optional[Any] = None,
        status_callback: Optional[Any] = None,
        replied_message_text: Optional[str] = None,
    ) -> tuple[str, Optional[PendingAction]]:
        """Stream real LLM tokens to WebSocket/CLI caller via unified tool-aware _handle_internal."""
        raw_pref = self._detect_model_preference(user_message) or "auto"
        clean_message = self._strip_tier_command_prefix(user_message, raw_pref)
        preference = self._normalize_tier_preference(raw_pref)

        explicit_domain = "research" if re.match(r"^\s*/research\b", user_message, re.IGNORECASE) else None
        domain_profile, _domain_task_role = self._resolve_domain_intent(
            clean_message,
            explicit_domain=explicit_domain,
        )
        if domain_profile in ("trading", "general"):
            preference = await self._resolve_tier_with_sticky(clean_message, preference)
        elif preference == "auto":
            preference = "tier_deep"

        emitted_any = False
        prev_cb = getattr(self, "_active_stream_delta_cb", None)
        if token_callback:

            async def _tracked_token_cb(chunk: str) -> None:
                nonlocal emitted_any
                if chunk:
                    emitted_any = True
                res = token_callback(chunk)
                if asyncio.iscoroutine(res):
                    await res

            self._active_stream_delta_cb = _tracked_token_cb
        else:
            self._active_stream_delta_cb = prev_cb
        try:
            reply, pending = await self._handle_internal(
                user_message=clean_message,
                session_id=session_id,
                typing_callback=typing_callback,
                status_callback=status_callback,
                explicit_preference=preference,
                replied_message_text=replied_message_text,
            )
        finally:
            self._active_stream_delta_cb = prev_cb
        if token_callback and reply and not emitted_any:
            res = token_callback(reply)
            if asyncio.iscoroutine(res):
                await res
        self._last_turn_streamed = True
        self.was_last_turn_streamed = True
        return reply, pending

    async def _stream_response(
        self,
        update: Any,
        context: Any,
        response_generator: Any,
    ) -> str:
        """Headless response accumulator fallback."""
        chunks = []
        async for delta in response_generator:
            text_chunk = delta if isinstance(delta, str) else getattr(delta, "text", str(delta))
            chunks.append(text_chunk)
        raw_text = "".join(chunks)
        from monika.application.agent.scratchpad_guard import close_dangling_scratchpad

        return close_dangling_scratchpad(raw_text)


StreamingMixin = StreamingComponent
