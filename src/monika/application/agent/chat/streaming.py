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
from monika.core.security.tool_classification import (
    FILE_WRITE_TOOLS,
    MUTATING_ACTIONS_MAP,
    classify_extended_hitl_tool,
    is_mutating_mcp_tool,
    is_safe_read_only_terminal,
)

_FILE_WRITE_TOOLS = FILE_WRITE_TOOLS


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

            # Safety Fortress Gate: MCP tools that can mutate external state require approval.
            if is_mutating_mcp_tool(tool_name):
                pending = self._create_pending_action(
                    {
                        "action_type": "mcp_write",
                        "params": {"tool_name": tool_name, "args": tool_input or {}},
                        "description": f"MCP write tool: {tool_name}",
                    }
                )
                if pending is None:
                    logger.warning(f"[SafetyFortress] MCP tool '{tool_name}' blocked: approval channel unavailable.")
                    return {
                        "status": "blocked_by_safety_fortress",
                        "error": (
                            f"MCP tool '{tool_name}' requires operator approval, but no approval channel is available."
                        ),
                    }
                self._last_intercepted_pending = pending
                logger.info(
                    f"[SafetyFortress] Intercepted MCP write tool '{tool_name}' -> PendingAction #{pending.action_id}"
                )
                return {
                    "status": "pending_operator_approval",
                    "action_id": pending.action_id,
                    "action_type": "mcp_write",
                    "message": (
                        f"MCP tool '{tool_name}' can mutate external state and requires operator authorization. "
                        f"Proposal #{pending.action_id} generated for operator confirmation."
                    ),
                }

            # Safety Fortress Gate: Local file writes mutate the workspace and require approval.
            if tool_name in _FILE_WRITE_TOOLS:
                pending = self._create_pending_action(
                    {
                        "action_type": "file_write",
                        "params": {"tool_name": tool_name, "args": tool_input or {}},
                        "description": f"File write tool: {tool_name}",
                    }
                )
                if pending is None:
                    logger.warning(
                        f"[SafetyFortress] File write tool '{tool_name}' blocked: approval channel unavailable."
                    )
                    return {
                        "status": "blocked_by_safety_fortress",
                        "error": (
                            f"File write tool '{tool_name}' requires operator approval, "
                            "but no approval channel is available."
                        ),
                    }
                self._last_intercepted_pending = pending
                logger.info(
                    f"[SafetyFortress] Intercepted file write tool '{tool_name}' -> PendingAction #{pending.action_id}"
                )
                return {
                    "status": "pending_operator_approval",
                    "action_id": pending.action_id,
                    "action_type": "file_write",
                    "message": (
                        f"File write tool '{tool_name}' requires operator authorization. "
                        f"Proposal #{pending.action_id} generated for operator confirmation."
                    ),
                }

            # Safety Fortress Gate: Exiting Plan Mode requires explicit operator approval (HITL)
            if tool_name == "exit_plan_mode":
                pending = self._create_pending_action(
                    {
                        "action_type": "exit_plan_mode",
                        "params": {"tool_name": tool_name, "args": tool_input or {}},
                        "description": "Keluar dari Plan Mode dan mengaktifkan eksekusi mutasi penuh",
                    }
                )
                if pending is None:
                    logger.warning("[SafetyFortress] exit_plan_mode blocked: approval channel unavailable.")
                    return {
                        "status": "blocked_by_safety_fortress",
                        "error": ("exit_plan_mode requires operator approval, but no approval channel is available."),
                    }
                self._last_intercepted_pending = pending
                logger.info(f"[SafetyFortress] Intercepted exit_plan_mode -> PendingAction #{pending.action_id}")
                return {
                    "status": "pending_operator_approval",
                    "action_id": pending.action_id,
                    "action_type": "exit_plan_mode",
                    "message": (
                        f"exit_plan_mode requires operator confirmation. "
                        f"Proposal #{pending.action_id} generated for operator confirmation."
                    ),
                }

            # Safety Fortress Gate: Intercept direct mutating calls from chat LLM
            if tool_name in MUTATING_ACTIONS_MAP:
                action_type = MUTATING_ACTIONS_MAP[tool_name]
                pending = self._create_pending_action(
                    {
                        "action_type": action_type,
                        "params": tool_input or {},
                        "description": f"Mutasi {tool_name} ({action_type})",
                    }
                )
                if pending is None:
                    logger.warning(
                        f"[SafetyFortress] Mutating tool '{tool_name}' blocked: approval channel unavailable."
                    )
                    return {
                        "status": "blocked_by_safety_fortress",
                        "error": (
                            f"Action '{tool_name}' requires operator approval, but no approval channel is available."
                        ),
                    }
                self._last_intercepted_pending = pending
                logger.info(
                    f"[SafetyFortress] Intercepted mutating tool '{tool_name}' -> Created PendingAction #{pending.action_id}"
                )
                return {
                    "status": "pending_operator_approval",
                    "action_id": pending.action_id,
                    "action_type": action_type,
                    "message": (
                        f"Action '{tool_name}' involves capital mutation and cannot be executed directly. "
                        f"Proposal #{pending.action_id} has been generated and presented to the operator for confirmation."
                    ),
                }

            # Safety Fortress Gate: Intercept mutating terminal execution
            if tool_name == "terminal":
                cmd = str((tool_input or {}).get("command", "")).strip()
                if not is_safe_read_only_terminal(cmd):
                    action_type = "execute_terminal_command"
                    pending = self._create_pending_action(
                        {
                            "action_type": action_type,
                            "params": tool_input or {},
                            "description": f"Eksekusi Shell Command:\n• Command: `{cmd}`",
                        }
                    )
                    if pending is None:
                        if getattr(self, "is_admin", None) is False:
                            logger.warning(f"[SafetyFortress] Non-admin terminal command '{cmd}' rejected by RBAC.")
                            return {
                                "status": "blocked_by_safety_fortress",
                                "blocked_by_rbac": True,
                                "error": "Akses Ditolak: eksekusi terminal mutating hanya diizinkan untuk Admin.",
                            }
                        logger.warning(
                            f"[SafetyFortress] Terminal command '{cmd}' blocked: approval channel unavailable."
                        )
                        return {
                            "status": "blocked_by_safety_fortress",
                            "error": (
                                f"Terminal command '{cmd}' requires operator approval, "
                                "but no approval channel is available."
                            ),
                        }
                    self._last_intercepted_pending = pending
                    logger.info(
                        f"[SafetyFortress] Intercepted terminal command '{cmd}' -> PendingAction #{pending.action_id}"
                    )
                    return {
                        "status": "pending_operator_approval",
                        "action_id": pending.action_id,
                        "action_type": action_type,
                        "message": (
                            f"Terminal command '{cmd}' requires operator authorization. "
                            f"Proposal #{pending.action_id} generated for operator confirmation."
                        ),
                    }

            # Safety Fortress Gate: Intercept interactive computer_use GUI actions
            if tool_name == "computer_use":
                gui_action = str((tool_input or {}).get("action", "")).lower().strip()
                cua_cfg = (getattr(self, "settings", None) or {}).get("cua") or {}
                allow_unprompted_ss = bool(
                    cua_cfg.get("allow_unprompted_screenshot", False) if isinstance(cua_cfg, dict) else False
                )
                if gui_action != "screenshot" or not allow_unprompted_ss:
                    action_type = "desktop_gui_action"
                    coord = (tool_input or {}).get("coordinate")
                    txt = (tool_input or {}).get("text")
                    key = (tool_input or {}).get("key")
                    detail = f"• Aksi: {gui_action}"
                    if coord:
                        detail += f"\n• Koordinat: {coord}"
                    if txt:
                        detail += f"\n• Input Teks: {txt}"
                    if key:
                        detail += f"\n• Tombol Key: {key}"
                    pending = self._create_pending_action(
                        {
                            "action_type": action_type,
                            "params": tool_input or {},
                            "description": f"Desktop GUI Interaction:\n{detail}",
                        }
                    )
                    if pending is None:
                        if not getattr(self, "is_admin", False):
                            logger.warning("[SafetyFortress] Non-admin computer_use call rejected by RBAC.")
                            return {
                                "status": "blocked_by_rbac",
                                "error": "Akses Ditolak: kontrol desktop GUI (computer_use) hanya diizinkan untuk Admin.",
                            }
                        logger.warning(
                            f"[SafetyFortress] GUI action '{gui_action}' blocked: approval channel unavailable."
                        )
                        return {
                            "status": "blocked_by_safety_fortress",
                            "error": (
                                f"Desktop GUI action '{gui_action}' requires operator approval, "
                                "but no approval channel is available."
                            ),
                        }
                    self._last_intercepted_pending = pending
                    logger.info(
                        f"[SafetyFortress] Intercepted GUI action '{gui_action}' -> PendingAction #{pending.action_id}"
                    )
                    return {
                        "status": "pending_operator_approval",
                        "action_id": pending.action_id,
                        "action_type": action_type,
                        "message": (
                            f"Desktop GUI action '{gui_action}' requires operator authorization. "
                            f"Proposal #{pending.action_id} generated for operator confirmation."
                        ),
                    }

            # Safety Fortress Gate: Intercept extended HITL-protected tools (PTY, browser mutations, cron/skill/db writes)
            ext_action_type, ext_desc = classify_extended_hitl_tool(tool_name, tool_input or {})
            if ext_action_type is not None:
                pending = self._create_pending_action(
                    {
                        "action_type": ext_action_type,
                        "params": {"tool_name": tool_name, "args": tool_input or {}},
                        "description": ext_desc or f"Protected tool execution: {tool_name}",
                    }
                )
                if pending is None:
                    if not getattr(self, "is_admin", False):
                        logger.warning(f"[SafetyFortress] Non-admin protected tool '{tool_name}' rejected by RBAC.")
                        return {
                            "status": "blocked_by_rbac",
                            "error": f"Akses Ditolak: tool terproteksi '{tool_name}' hanya diizinkan untuk Admin.",
                        }
                    logger.warning(
                        f"[SafetyFortress] Protected tool '{tool_name}' blocked: approval channel unavailable."
                    )
                    return {
                        "status": "blocked_by_safety_fortress",
                        "error": (
                            f"Tool '{tool_name}' requires operator approval, but no approval channel is available."
                        ),
                    }
                self._last_intercepted_pending = pending
                logger.info(
                    f"[SafetyFortress] Intercepted protected tool '{tool_name}' -> PendingAction #{pending.action_id}"
                )
                return {
                    "status": "pending_operator_approval",
                    "action_id": pending.action_id,
                    "action_type": ext_action_type,
                    "message": (
                        f"Tool '{tool_name}' requires operator authorization. "
                        f"Proposal #{pending.action_id} generated for operator confirmation."
                    ),
                }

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
