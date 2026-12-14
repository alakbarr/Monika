# ==============================================================================
# Package: monika.application.agent.harness
# File: tool_outcome_processor.py
# ==============================================================================

"""
Tool Outcome Processor & Dynamic Tool Registration Helper.
Appends tool/result events to SessionSurface, sanitizes untrusted external outputs,
promotes dynamically loaded tool schemas, and attaches multimodal media blocks.
"""

from __future__ import annotations

from collections import deque
import json
import logging
from typing import Any, Dict, List, Optional, Set, Tuple

from monika.application.agent.harness._compaction_state_restoration import save_spill_safety_net
from monika.application.agent.harness._remediation_playbook import (
    classify_tool_error,
    extract_error_message_from_outcome,
    has_embedded_diagnostic,
)
from monika.application.agent.harness._task_completion_verifier import record_turn_outcome_effect
from monika.application.agent.harness.tool_scheduler import ToolCallOutcome, ToolCallRecovery
from monika.application.agent.harness.turn_tool_guards import UNTRUSTED_EXTERNAL_TOOLS
from monika.core.security.prompt_injection_scanner import PromptInjectionScanner

logger = logging.getLogger("Monika.Application.Agent.ToolOutcomeProcessor")


_TEXT_ONLY_MODEL_TOKENS = (
    "deepseek",
    "llama-3",
    "llama3",
    "mixtral",
    "mistral-",
    "codestral",
    "qwen-coder",
    "qwen2.5-coder",
    "qwen3-coder",
    "command-r",
    "phi-",
)
_VISION_MODEL_TOKENS = (
    "gemini",
    "claude",
    "gpt-4o",
    "gpt-4.1",
    "gpt-4.5",
    "gpt-5",
    "o1",
    "o3",
    "o4",
    "grok-2-vision",
    "grok-vision",
    "pixtral",
    "qwen-vl",
    "qwen2-vl",
    "qwen2.5-vl",
    "llava",
    "glm-4v",
)


def client_supports_vision(client: Any, settings: Optional[Dict[str, Any]] = None) -> bool:
    """Return True if a specific LLM client/model supports multimodal image attachments."""
    if client is None:
        return True
    explicit_flag = getattr(client, "supports_vision", None)
    if isinstance(explicit_flag, bool):
        return explicit_flag
    raw_model = getattr(client, "model_name", None)
    if not isinstance(raw_model, str):
        raw_model = getattr(client, "model", "")
    model_str = raw_model.strip().lower() if isinstance(raw_model, str) else ""
    if isinstance(settings, dict) and model_str:
        catalog = (settings.get("llm") or {}).get("model_catalog") or {}
        if isinstance(catalog, dict):
            for key, entry in catalog.items():
                if not isinstance(entry, dict):
                    continue
                e_name = str(entry.get("model_name") or key).strip().lower()
                if e_name == model_str or str(key).strip().lower() == model_str:
                    cat_sv = entry.get("supports_vision")
                    if isinstance(cat_sv, bool):
                        return cat_sv
    if model_str:
        try:
            from monika.core.models.resolver import resolve_model_entry
            from monika.core.models.store import ModelCatalogStore

            _, spec = resolve_model_entry(model_str, ModelCatalogStore.get_instance().get_snapshot())
            if spec is not None:
                return bool(spec.capabilities.supports_vision)
        except (OSError, ValueError, RuntimeError) as exc:
            logger.debug("Optional UDMC vision lookup skipped: %s", exc)
    if any(tok in model_str for tok in _TEXT_ONLY_MODEL_TOKENS):
        return False
    if any(tok in model_str for tok in _VISION_MODEL_TOKENS):
        return True
    return True


def _client_supports_vision(harness: Any) -> bool:
    """Return True if the active harness LLM client supports image attachments."""
    return client_supports_vision(getattr(harness, "llm_client", None), getattr(harness, "settings", None))


class ToolOutcomeProcessor:
    """Processes executed tool outcomes onto SessionSurface and updates dynamic tool registries."""

    @staticmethod
    def _sync_plan_and_todo_state(
        *,
        harness: Any,
        tool_name: str,
        payload: str,
        merged_guard_ctx: Optional[Dict[str, Any]] = None,
        loop_executor: Optional[Any] = None,
    ) -> None:
        """Synchronize PlanModeGuard and TodoListState onto harness/guard_context after tool execution."""
        if tool_name in ("enter_plan_mode", "exit_plan_mode"):
            parsed: Any = None
            try:
                parsed = json.loads(payload)
            except ValueError, TypeError:
                parsed = None
            if tool_name == "enter_plan_mode":
                active_pm = bool(parsed.get("is_plan_mode", True)) if isinstance(parsed, dict) else True
            elif isinstance(parsed, dict) and parsed.get("success") is True and parsed.get("is_plan_mode") is False:
                active_pm = False
            else:
                return
            plan_guard = getattr(getattr(harness, "guardrail_controller", None), "plan_mode", None)
            if plan_guard is not None and hasattr(plan_guard, "is_plan_mode"):
                plan_guard.is_plan_mode = active_pm
            for ctx_dict in (getattr(harness, "guard_context", None), merged_guard_ctx):
                if isinstance(ctx_dict, dict):
                    ctx_dict["is_plan_mode"] = active_pm
                    ctx_dict["plan_mode"] = active_pm
            return

        if tool_name in ("todo_write", "manage_todo"):
            from monika.application.agent.harness.interactive_todo import TodoListState

            for ex_cand in (loop_executor, getattr(harness, "tool_executor", None)):
                ex_todos = getattr(ex_cand, "todo_state", None) if ex_cand is not None else None
                if isinstance(ex_todos, TodoListState):
                    harness.todo_state = ex_todos
                    return
            try:
                parsed_todo = json.loads(payload)
            except ValueError, TypeError:
                parsed_todo = None
            if isinstance(parsed_todo, dict) and isinstance(parsed_todo.get("todos"), list):
                from monika.application.agent.harness.interactive_todo import TodoListState

                state = getattr(harness, "todo_state", None) or TodoListState()
                state.update_todos(parsed_todo["todos"])
                harness.todo_state = state

    @staticmethod
    def handle_dynamic_tool_load(
        harness: Any,
        outcome: ToolCallOutcome,
        active_surface: Any,
        active_tools: List[Dict[str, Any]],
        active_tool_name_set: Set[str],
        dynamic_tool_schemas: Dict[str, Dict[str, Any]],
        dynamic_promoted_lru: deque[str],
        deferred_schema_events: Optional[List[Dict[str, Any]]] = None,
    ) -> Optional[str]:
        from monika.core.security.tool_classification import is_autonomous_cron_safe_tool

        try:
            loaded_payload = json.loads(outcome.content)
            if not isinstance(loaded_payload, dict):
                return None
            new_schemas = loaded_payload.get("schemas")
            if new_schemas is None and isinstance(loaded_payload.get("tool"), dict):
                new_schemas = [loaded_payload["tool"]]
            loaded_cat = str(loaded_payload.get("category", "dynamic"))
            if not isinstance(new_schemas, list) or not new_schemas:
                return None

            allowed_schemas = harness._filter_loaded_tools_for_role(loaded_cat, new_schemas)
            guard_ctx = getattr(harness, "guard_context", None) or {}
            is_cron = (
                bool(guard_ctx.get("autonomous_cron"))
                or bool(guard_ctx.get("is_cron"))
                or "cron" in str(guard_ctx.get("trigger_source") or "").strip().lower()
            )
            if is_cron:
                allowed_schemas = [
                    s
                    for s in allowed_schemas
                    if isinstance(s, dict) and is_autonomous_cron_safe_tool(harness._schema_tool_name(s))
                ]

            if not allowed_schemas:
                loaded_payload["activated"] = False
                loaded_payload["reason"] = "ROLE_CAPABILITY_DENIED"
                return json.dumps(loaded_payload)

            already_active = False
            newly_registered: List[Dict[str, Any]] = []
            for s in allowed_schemas:
                if isinstance(s, dict):
                    s_name = harness._schema_tool_name(s)
                    if not s_name:
                        continue
                    if s_name in active_tool_name_set:
                        already_active = True
                    else:
                        newly_registered.append(s)

            if not newly_registered:
                if already_active:
                    loaded_payload["activated"] = True
                    return json.dumps(loaded_payload)
                return None

            newly_registered.sort(key=lambda item: harness._schema_tool_name(item))
            from monika.application.agent.harness.dynamic_tool_loader import DynamicToolLoader

            freeze_prefix = DynamicToolLoader.is_kv_cache_tool_freeze_enabled(
                getattr(harness, "llm_client", None),
                getattr(harness, "settings", None),
                active_tool_name_set=active_tool_name_set,
            )
            if freeze_prefix:
                native_additions = newly_registered
                loaded_payload["dispatch_mode"] = "invoke_deferred_tool"
            else:
                native_additions = harness._promote_dynamic_tools_with_lru(
                    active_tools,
                    active_tool_name_set,
                    newly_registered,
                    dynamic_promoted_lru,
                )
            if not native_additions:
                loaded_payload["activated"] = False
                loaded_payload["reason"] = "CAPACITY_FULL"
                return json.dumps(loaded_payload)

            for added in native_additions:
                s_name = harness._schema_tool_name(added)
                if s_name:
                    dynamic_tool_schemas[s_name] = added
            loaded_payload["activated"] = True
            loaded_payload["activated_tools"] = [harness._schema_tool_name(item) for item in native_additions]
            dispatch_attr = ' dispatch_via="invoke_deferred_tool"' if freeze_prefix else ""
            schema_msg = {
                "role": "user",
                "content": (
                    f'<loaded_tool_schemas category="{loaded_cat}"{dispatch_attr}>\n'
                    f"{json.dumps(native_additions)}\n"
                    "</loaded_tool_schemas>"
                ),
            }
            if deferred_schema_events is not None:
                deferred_schema_events.append(schema_msg)
            else:
                active_surface.append_event(
                    event_type="user/message",
                    message=schema_msg,
                    surface_op="append",
                )
            return json.dumps(loaded_payload)
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")
            return None

    @staticmethod
    def _auto_promote_spilled_reader(
        *,
        harness: Any,
        active_surface: Any,
        active_tools: List[Dict[str, Any]],
        active_tool_name_set: Set[str],
        dynamic_tool_schemas: Dict[str, Dict[str, Any]],
        dynamic_promoted_lru: deque[str],
        deferred_schema_events: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        """Promote retrieve_spilled_context dynamically whenever a spilled tool receipt enters context."""
        try:
            from monika.application.analysis.tools.unified_registry import unified_tool_registry

            entry = unified_tool_registry.get_tool("retrieve_spilled_context")
            if entry is None:
                return
            schema = entry.get_anthropic_schema()
            from monika.application.agent.harness.dynamic_tool_loader import DynamicToolLoader

            freeze_prefix = DynamicToolLoader.is_kv_cache_tool_freeze_enabled(
                getattr(harness, "llm_client", None),
                getattr(harness, "settings", None),
                active_tool_name_set=active_tool_name_set,
            )
            if freeze_prefix:
                added = [schema] if "retrieve_spilled_context" not in active_tool_name_set else []
            else:
                added = harness._promote_dynamic_tools_with_lru(
                    active_tools,
                    active_tool_name_set,
                    [schema],
                    dynamic_promoted_lru,
                )
                if not added and "retrieve_spilled_context" not in active_tool_name_set:
                    active_tools.append(schema)
                    active_tool_name_set.add("retrieve_spilled_context")
                    dynamic_promoted_lru.append("retrieve_spilled_context")
                    added = [schema]
            if added:
                dynamic_tool_schemas["retrieve_spilled_context"] = schema
                schema_msg = {
                    "role": "user",
                    "content": (
                        f'<loaded_tool_schemas category="spillover">\n{json.dumps(added)}\n</loaded_tool_schemas>'
                    ),
                }
                if deferred_schema_events is not None:
                    deferred_schema_events.append(schema_msg)
                else:
                    active_surface.append_event(
                        event_type="user/message",
                        message=schema_msg,
                        surface_op="append",
                    )
        except Exception as exc:
            logger.debug(f"Auto-promotion of retrieve_spilled_context skipped: {exc}")

    @classmethod
    def process_and_append_tool_outcomes(
        cls,
        harness: Any,
        *,
        outcomes: List[ToolCallOutcome],
        active_surface: Any,
        active_tools: List[Dict[str, Any]],
        active_tool_name_set: Set[str],
        dynamic_tool_schemas: Dict[str, Dict[str, Any]],
        dynamic_promoted_lru: deque[str],
        called_tools: Set[str],
        unpersisted_validation_failures: Set[str],
        mandatory_tool: Optional[str],
        turns: int,
        call_args_by_id: Dict[str, Any],
        max_tool_result_chars: int,
        tool_calls_made: int,
        escalation_steps: int,
        turn_state: Optional[Any] = None,
        merged_guard_ctx: Optional[Dict[str, Any]] = None,
        loop_executor: Optional[Any] = None,
    ) -> Tuple[int, int]:
        """Process tool outcomes, append tool/result events, and forward multimodal image blocks."""
        turn_media_blocks: List[Dict[str, Any]] = []
        turn_media_sources: List[str] = []
        deferred_schema_events: List[Dict[str, Any]] = []
        client_model = getattr(getattr(harness, "llm_client", None), "model", None)
        for outcome in outcomes:
            tool_calls_made += 1
            effective_content = outcome.content
            if turn_state is not None:
                record_turn_outcome_effect(turn_state, outcome.name, outcome.content, outcome.is_error)
            if outcome.is_error:
                escalation_steps += 1
                if not has_embedded_diagnostic(effective_content):
                    err_txt = extract_error_message_from_outcome(effective_content)
                    err_cls, _rc, rem = classify_tool_error(
                        outcome.name,
                        err_txt,
                        model_name=str(client_model) if isinstance(client_model, str) else None,
                    )
                    effective_content = f"[SELF-DIAGNOSIS | Class={err_cls.value}] {rem}\n{effective_content}"
            else:
                called_tools.add(outcome.name)
                if outcome.name in dynamic_promoted_lru:
                    dynamic_promoted_lru.remove(outcome.name)
                    dynamic_promoted_lru.append(outcome.name)
                if outcome.name == mandatory_tool:
                    unpersisted_validation_failures.discard(outcome.name)
                if outcome.name in ("load_tool_category", "describe_tool"):
                    updated_payload = cls.handle_dynamic_tool_load(
                        harness,
                        outcome,
                        active_surface,
                        active_tools,
                        active_tool_name_set,
                        dynamic_tool_schemas,
                        dynamic_promoted_lru,
                        deferred_schema_events=deferred_schema_events,
                    )
                    if updated_payload is not None:
                        effective_content = updated_payload
                cls._sync_plan_and_todo_state(
                    harness=harness,
                    tool_name=outcome.name,
                    payload=effective_content,
                    merged_guard_ctx=merged_guard_ctx,
                    loop_executor=loop_executor,
                )
            harness.stall_guard.record_call(
                outcome.name,
                effective_content,
                turn_idx=turns,
                tool_args=call_args_by_id.get(outcome.call_id),
            )
            is_spilled_envelope = (
                '"_spill_status": "truncated"' in str(effective_content)[:600]
                or '"status": "spilled_to_disk"' in str(effective_content)[:600]
                or "db://spill/" in str(effective_content)
            )
            raw_text = str(effective_content)
            safety_net_spill_path = ""
            if (
                not outcome.is_error
                and not is_spilled_envelope
                and outcome.name != "retrieve_spilled_context"
                and len(raw_text) > max(max_tool_result_chars, 5000)
            ):
                safety_net_spill_path = save_spill_safety_net(
                    session_id=str(getattr(active_surface, "session_id", None) or "harness"),
                    tool_name=outcome.name,
                    content=raw_text,
                )

            if is_spilled_envelope and len(raw_text) <= max(max_tool_result_chars, 24000):
                pruned_content = raw_text
            else:
                pruned_content = harness.general_tool_pruner.prune_by_tool_type(
                    outcome.name,
                    effective_content,
                    max_chars=max_tool_result_chars,
                )
            if safety_net_spill_path and safety_net_spill_path not in pruned_content:
                pruned_content = (
                    f"{pruned_content}\n"
                    f'[Full output ({len(raw_text)} chars) spilled to disk: "{safety_net_spill_path}". '
                    f'Inspect via retrieve_spilled_context(blob_id="{safety_net_spill_path}") or read_file.]'
                )
            if (
                not outcome.is_error
                and (
                    bool(safety_net_spill_path)
                    or is_spilled_envelope
                    or '"_spill_status": "truncated"' in pruned_content
                    or '"status": "spilled_to_disk"' in pruned_content
                )
                and "retrieve_spilled_context" not in active_tool_name_set
            ):
                cls._auto_promote_spilled_reader(
                    harness=harness,
                    active_surface=active_surface,
                    active_tools=active_tools,
                    active_tool_name_set=active_tool_name_set,
                    dynamic_tool_schemas=dynamic_tool_schemas,
                    dynamic_promoted_lru=dynamic_promoted_lru,
                    deferred_schema_events=deferred_schema_events,
                )
            if outcome.name in UNTRUSTED_EXTERNAL_TOOLS and "<untrusted_external_content" not in pruned_content:
                exec_ref = getattr(harness, "tool_executor", None)
                if exec_ref is not None and hasattr(exec_ref, "untrusted_content_ingested"):
                    setattr(exec_ref, "untrusted_content_ingested", True)
                harness_guard_ctx = getattr(harness, "guard_context", None)
                if isinstance(harness_guard_ctx, dict):
                    harness_guard_ctx["untrusted_content_ingested"] = True
                try:
                    pruned_content = PromptInjectionScanner.sanitize_or_block(pruned_content, source=outcome.name)
                except Exception as ex:
                    logger.warning(f"Prompt injection scanner failed for '{outcome.name}': {ex}. Quarantining content.")
                    pruned_content = (
                        f"[SECURITY WARNING: External content from '{outcome.name}' "
                        "quarantined due to safety scanner exception]"
                    )
                pruned_content = (
                    f'<untrusted_external_content source="{outcome.name}">\n'
                    f"{pruned_content}\n"
                    "</untrusted_external_content>"
                )
            active_surface.append_event(
                event_type="tool/result",
                message={"role": "tool", "tool_call_id": outcome.call_id, "content": pruned_content},
                surface_op="append",
            )
            if outcome.media_blocks:
                turn_media_blocks.extend(outcome.media_blocks)
                turn_media_sources.append(outcome.name)

        for schema_msg in deferred_schema_events:
            active_surface.append_event(
                event_type="user/message",
                message=schema_msg,
                surface_op="append",
            )
        if turn_media_blocks:
            sources_label = ", ".join(dict.fromkeys(turn_media_sources))
            if _client_supports_vision(harness):
                active_surface.append_event(
                    event_type="user/message",
                    message={
                        "role": "user",
                        "content": [
                            {"type": "text", "text": f"[Visual tool output attached from {sources_label}]"},
                            *turn_media_blocks,
                        ],
                    },
                    surface_op="append",
                )
            else:
                logger.info(
                    f"Skipping raw image attachment for text-only model ({sources_label}); queuing Vision Specialist fallback."
                )
                try:
                    setattr(
                        harness,
                        "_pending_vision_fallback",
                        {"media_blocks": list(turn_media_blocks), "sources_label": sources_label},
                    )
                except Exception as exc:
                    logger.debug(f"Unable to attach pending vision fallback state: {exc}")
        return tool_calls_made, escalation_steps

    @staticmethod
    def _resolve_vision_specialist_client(harness: Any) -> Any:
        explicit = getattr(harness, "vision_fallback_client", None)
        if explicit is not None:
            return explicit
        settings = getattr(harness, "settings", None)
        eff_settings = settings if isinstance(settings, dict) else None
        try:
            from monika.core.container import get_container
            from monika.domain.ports.agent_chat_runtime_port import AgentChatRuntimePort

            port = get_container().get_port("agent_chat_runtime_port")
            if isinstance(port, AgentChatRuntimePort):
                for role_cand in (
                    "vision_specialist",
                    "chat_deep",
                    "deep_research",
                    "specialist_technical",
                    "chat_medium",
                    "chat_fast",
                ):
                    try:
                        cand = port.get_client_for_task(role_cand, eff_settings)
                    except Exception:
                        cand = None
                    if cand is not None and client_supports_vision(cand, eff_settings):
                        return cand
        except Exception as exc:
            logger.debug(f"Vision specialist runtime port resolution note: {exc}")
        return None

    @staticmethod
    def _extract_response_text(resp: Any) -> str:
        if resp is None:
            return ""
        if isinstance(resp, str):
            return resp.strip()
        content = getattr(resp, "content", None)
        if isinstance(content, str):
            return content.strip()
        if isinstance(content, list):
            parts = []
            for blk in content:
                if isinstance(blk, dict) and blk.get("type") == "text":
                    parts.append(str(blk.get("text") or ""))
                elif getattr(blk, "type", None) == "text":
                    parts.append(str(getattr(blk, "text", "") or ""))
            return "\n".join(p for p in parts if p.strip()).strip()
        return str(resp).strip()

    @classmethod
    async def flush_pending_vision_fallback(
        cls,
        harness: Any,
        *,
        active_surface: Any,
        user_query: str = "",
    ) -> Optional[str]:
        """Delegate queued images to a vision-capable specialist when active chat model is text-only."""
        pending = getattr(harness, "_pending_vision_fallback", None)
        if not isinstance(pending, dict):
            return None
        try:
            setattr(harness, "_pending_vision_fallback", None)
        except Exception as exc:
            logger.debug(f"Unable to clear pending vision fallback state: {exc}")

        media_blocks = pending.get("media_blocks") or []
        sources_label = str(pending.get("sources_label") or "visual_tool")
        if not media_blocks:
            return None

        vision_sys = (
            "[VISION SPECIALIST FALLBACK]: You are an institutional technical chart & document visual analyst. "
            "Inspect every pixel in the attached image(s): exact timeframe/symbol headers, OHLC structure, support/resistance levels, "
            "user-drawn trendlines/rectangles/Fibonacci levels, active overlays/oscillators, and any text labels. "
            "Report ONLY directly observed visual facts concisely with exact numerals."
        )
        prompt_text = f"Analyze the visual output from `{sources_label}` accurately." + (
            f"\nUser focus context: {user_query[:500]}" if user_query.strip() else ""
        )

        import asyncio

        custom_analyzer = getattr(harness, "vision_fallback_analyzer", None)
        try:
            async with asyncio.timeout(45.0):
                if callable(custom_analyzer):
                    raw_out = custom_analyzer(
                        media_blocks=media_blocks, sources_label=sources_label, prompt=prompt_text
                    )
                    report_text = str(await raw_out if asyncio.iscoroutine(raw_out) else raw_out).strip()
                    model_label = "vision_specialist"
                else:
                    v_client = cls._resolve_vision_specialist_client(harness)
                    if v_client is None:
                        raise RuntimeError("No vision-capable model configured in routing catalog")
                    model_label = str(
                        getattr(v_client, "model_name", None) or getattr(v_client, "model", None) or "vision_specialist"
                    )
                    messages = [{"role": "user", "content": [{"type": "text", "text": prompt_text}, *media_blocks]}]
                    if callable(getattr(v_client, "run_tool_agent", None)):
                        resp = await v_client.run_tool_agent(messages=messages, tools=[], system_prompt=vision_sys)
                        report_text = cls._extract_response_text(resp)
                    elif callable(getattr(v_client, "generate_with_tools", None)):
                        resp = await v_client.generate_with_tools(messages=messages, tools=[], system_prompt=vision_sys)
                        report_text = cls._extract_response_text(resp)
                    elif callable(getattr(v_client, "generate_content", None)):
                        resp = await v_client.generate_content(
                            system_prompt=vision_sys,
                            user_message=prompt_text,
                            media_blocks=media_blocks,
                        )
                        report_text = cls._extract_response_text(resp)
                    else:
                        raise RuntimeError("Vision client lacks supported multimodal generation interface")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            err_msg = (
                f'<vision_specialist_unavailable source="{sources_label}">\n'
                f"Active model is text-only and Vision Specialist fallback could not analyze image(s): {exc}. "
                "Do NOT fabricate visual observations; rely strictly on structured chart/indicator metadata or ask the user to select a vision model.\n"
                "</vision_specialist_unavailable>"
            )
            active_surface.append_event(
                event_type="user/message",
                message={"role": "user", "content": err_msg},
                surface_op="append",
            )
            return err_msg

        if not report_text:
            report_text = "No visual observations returned by Vision Specialist."
        sanitized = PromptInjectionScanner.sanitize_or_block(report_text, source="vision_specialist_fallback")
        wrapped = (
            f'<vision_specialist_report source="{sources_label}" model="{model_label}">\n'
            f"{sanitized}\n"
            "</vision_specialist_report>"
        )
        active_surface.append_event(
            event_type="user/message",
            message={"role": "user", "content": wrapped},
            surface_op="append",
        )
        return wrapped

    @staticmethod
    def synthesize_recovery_results(active_surface: Any, recovery: ToolCallRecovery, *, aborted: bool) -> None:
        for synth in recovery.synthesize_missing_results(aborted=aborted):
            active_surface.append_event(
                event_type="tool/result",
                message={"role": "tool", "tool_call_id": synth.call_id, "content": synth.content},
                surface_op="append",
            )

    @staticmethod
    def evaluate_stall_and_completion(
        harness: Any,
        ctx: Any,
        outcomes: List[ToolCallOutcome],
        mandatory_tool: Optional[str],
    ) -> Optional[Tuple[str, Optional[str], str, bool]]:
        """Evaluate StallGuard, elastic turns, prefetch turn refund, and mandatory completion.

        Returns `(action, error_msg, termination_reason, loop_completed_cleanly)` if the
        turn should continue/break immediately, or None to proceed with normal turn continuation.
        """
        is_stalled, should_abort, stall_reason = harness.stall_guard.check_stall()
        if should_abort:
            return ("break", f"StallGuard aborted loop: {stall_reason}", "stalled_aborted", False)
        if is_stalled and ctx.stall_reminders_sent < 3:
            ctx.stall_reminders_sent += 1
            ctx.active_surface.append_event(
                event_type="user/message",
                message={
                    "role": "user",
                    "content": (
                        f"<system-reminder type='repeat-tool-reminder' count='{ctx.stall_reminders_sent}/3'>"
                        f"{stall_reason or 'Repeated tool calls without progress. Change approach or conclude.'}"
                        "</system-reminder>"
                    ),
                },
                surface_op="append",
            )
        elif is_stalled and ctx.stall_reminders_sent >= 3:
            return (
                "break",
                f"StallGuard blocked no-progress loop after 3 reminders: {stall_reason}",
                "stalled_aborted",
                False,
            )

        ctx.effective_max_turns, ctx.max_total_steps = harness._maybe_extend_elastic_turns(
            is_stalled=is_stalled,
            base_max_turns=ctx.base_max_turns,
            turns=ctx.turns,
            effective_max_turns=ctx.effective_max_turns,
            elastic_max_turns_ceiling=ctx.elastic_max_turns_ceiling,
            max_total_steps=ctx.max_total_steps,
            unpersisted_validation_failures=ctx.unpersisted_validation_failures,
            has_unverified_edits=bool(ctx.turn_state.stop_gate_context.has_unverified_file_edits),
        )

        if ctx.dedup_refunds_used < 2 and any(
            o.name in ctx.prefetch_tools or "already satisfied in prefetch bundle" in (o.content or "")
            for o in outcomes
        ):
            ctx.turns = max(0, ctx.turns - 1)
            ctx.dedup_refunds_used += 1

        if mandatory_tool and any(
            o.name == mandatory_tool
            and not o.is_error
            and any(
                tok in (o.content or "")
                for tok in (
                    '"status": "saved"',
                    '"status": "recorded"',
                    '"status": "submitted"',
                    '"status": "success"',
                )
            )
            for o in outcomes
        ):
            if harness._follow_up_queue:
                if ctx.turns >= ctx.effective_max_turns:
                    ctx.effective_max_turns += 1
                harness._append_follow_up_event(ctx.active_surface, ctx.turns, ctx.total_steps)
                return ("continue", None, "completed", False)
            if harness.todo_state and harness.todo_state.has_items():
                all_done, todo_audit_msg = harness.todo_state.audit_completion()
                if not all_done and ctx.turns < ctx.effective_max_turns:
                    ctx.active_surface.append_event(
                        event_type="user/message",
                        message={
                            "role": "user",
                            "content": (
                                f"[CRITICAL TODO AUDIT]: You have unfinished items in your TODO list:\n"
                                f"{todo_audit_msg}\nPlease complete or resolve them before finalizing."
                            ),
                        },
                        surface_op="append",
                    )
                    ctx.active_surface.append_event(
                        event_type="turn/end",
                        metadata={"turn": ctx.turns, "steps": ctx.total_steps, "status": "todo_audit"},
                    )
                    return ("continue", None, "completed", False)
            should_retry, ctx.final_text, ctx.slop_retry_done = harness._evaluate_anti_slop_retry(
                active_surface=ctx.active_surface,
                final_text=ctx.final_text,
                stage_name=ctx.stage_name,
                turns=ctx.turns,
                total_steps=ctx.total_steps,
                effective_max_turns=ctx.effective_max_turns,
                slop_retry_done=ctx.slop_retry_done,
                min_chars=160,
            )
            if should_retry:
                return ("continue", None, "completed", False)
            logger.info(
                f"[UnifiedAgentLoop] Mandatory tool '{mandatory_tool}' persisted on turn {ctx.turns}; concluding cleanly."
            )
            ctx.active_surface.append_event(
                event_type="turn/end",
                metadata={"turn": ctx.turns, "steps": ctx.total_steps, "status": "completed"},
            )
            return ("break", None, "completed", True)
        return None


__all__ = ["ToolOutcomeProcessor"]
