# ==============================================================================
# Package: monika.application.agent.harness
# File: stream_relay.py
# ==============================================================================

"""
LLM Transport, Streaming Delta Relay, Surface Event Seeding, and Response Normalization.
Manages provider method resolution, native token delta streaming, SessionSurface initial
event projection, operator steering drainage, schema synthesis, and token usage persistence.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from monika.application.agent.harness.response_normalizer import ResponseNormalizer
from monika.application.agent.harness.session_surface import SessionSurface

logger = logging.getLogger("Monika.Application.Agent.StreamRelay")


class StreamRelay:
    """Cohesive transport and event-stream relay for UnifiedAgentLoop."""

    @staticmethod
    def is_auto_sync_mock(value: Any) -> bool:
        """Return True when value is a plain sync test double with auto-attributes (not async)."""
        if not hasattr(value, "_mock_return_value") and not hasattr(value, "_mock_children"):
            return False
        return not inspect.iscoroutinefunction(value)

    @classmethod
    def get_real_client_method(cls, client: Any, name: str) -> Optional[Any]:
        """Return callable client method while skipping unconfigured auto-created test double attributes."""
        if client is None:
            return None
        is_test_double = hasattr(client, "_mock_children") or hasattr(client, "_mock_return_value")
        direct = getattr(client, "__dict__", {})
        if is_test_double:
            children = getattr(client, "_mock_children", {})
            if name not in direct and name not in children:
                return None

        fn = getattr(client, name, None)
        if fn is None or not callable(fn):
            return None
        is_fn_double = hasattr(fn, "_mock_return_value") or hasattr(fn, "_mock_children")
        if is_fn_double and name not in direct:
            if getattr(fn, "side_effect", None) is None and getattr(fn, "_mock_return_value", None) is None:
                return None
        if cls.is_auto_sync_mock(fn) and name not in direct:
            return None
        return fn

    @staticmethod
    def get_client_str_attr(client: Any, *names: str, default: str = "") -> str:
        """Read a string attribute from client without stringifying non-string placeholder objects."""
        if client is None:
            return default
        for name in names:
            val = getattr(client, name, None)
            if isinstance(val, str) and val.strip():
                return val.strip()
        return default

    @staticmethod
    def build_user_message_for_generate_content(messages: List[Dict[str, Any]]) -> str:
        """Serialize message history cleanly for string-based generate/generate_content calls."""
        if not messages:
            return ""
        non_system = [m for m in messages if str(m.get("role", "")).lower() != "system"]
        target_msgs = non_system or messages
        if len(target_msgs) == 1:
            raw_content = target_msgs[0].get("content", "")
            if isinstance(raw_content, str):
                return raw_content
        rendered_parts: List[str] = []
        for msg in target_msgs:
            role = str(msg.get("role", "user")).upper()
            content = msg.get("content", "")
            if isinstance(content, list):
                chunk_texts: List[str] = []
                for block in content:
                    if isinstance(block, dict):
                        if block.get("type") == "text":
                            chunk_texts.append(str(block.get("text", "")))
                        elif block.get("type") == "tool_result":
                            chunk_texts.append(f"[TOOL_RESULT]: {block.get('content', '')}")
                        else:
                            chunk_texts.append(str(block))
                    else:
                        chunk_texts.append(str(block))
                text_body = "\n".join(t for t in chunk_texts if t)
            else:
                text_body = str(content or "")
            if text_body:
                rendered_parts.append(f"[{role}]: {text_body}" if len(target_msgs) > 1 else text_body)
        return "\n\n".join(rendered_parts)

    @staticmethod
    def validate_json_against_schema(text: str, schema: Dict[str, Any]) -> Optional[str]:
        """Validate response text as JSON matching schema; returns error string or None if valid."""
        clean = (text or "").strip()
        if not clean:
            return "Empty response text for required JSON schema."
        if clean.startswith("```"):
            lines = clean.splitlines()[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            clean = "\n".join(lines).strip()
        try:
            parsed = json.loads(clean)
        except Exception as exc:
            return f"Invalid JSON output: {exc}"
        try:
            import jsonschema

            jsonschema.validate(instance=parsed, schema=schema)
        except ImportError:
            req = schema.get("required") or []
            if isinstance(parsed, dict) and isinstance(req, (list, tuple)):
                missing = [k for k in req if k not in parsed]
                if missing:
                    return f"Missing required fields: {missing}"
        except Exception as ve:
            return str(getattr(ve, "message", ve))
        return None

    @classmethod
    def normalize_response_content(
        cls,
        harness: Any,
        response: Any,
    ) -> Tuple[List[Dict[str, Any]], Optional[str], Optional[str], int, int, int, int]:
        """Legacy AgentHarness adapter returning (blocks, stop_reason, reasoning, in_tok, out_tok, c_tok, th_tok)."""
        return ResponseNormalizer.normalize_response_content(
            harness,
            response,
            str_attr_fn=cls.get_client_str_attr,
        )

    @classmethod
    async def invoke_generate_content(
        cls,
        harness: Any,
        gen_content_fn: Any,
        messages: List[Dict[str, Any]],
        system_prompt: Any,
        response_schema: Optional[Dict[str, Any]],
    ) -> Any:
        """Invoke schema-capable generate_content with signature-safe optional parameters."""
        user_msg = cls.build_user_message_for_generate_content(messages)
        sys_str = system_prompt if isinstance(system_prompt, str) else str(system_prompt or "")
        kw: Dict[str, Any] = {}
        temp_val = getattr(harness, "_active_temperature", None)
        max_tok_val = getattr(harness, "_active_max_tokens", None)
        try:
            params = inspect.signature(gen_content_fn).parameters
            has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        except ValueError, TypeError:
            params = {}
            has_var_kw = False
        if response_schema is not None and ("response_schema" in params or has_var_kw):
            kw["response_schema"] = response_schema
        if temp_val is not None and ("temperature" in params or has_var_kw):
            kw["temperature"] = temp_val
        if max_tok_val is not None and ("max_tokens" in params or has_var_kw):
            kw["max_tokens"] = max_tok_val
        txt = await gen_content_fn(system_prompt=sys_str, user_message=user_msg, **kw)
        if isinstance(txt, str) or txt is None:
            return type("TextResponse", (), {"content": txt or "", "usage": None})()
        return txt

    @classmethod
    async def invoke_llm_step(
        cls,
        harness: Any,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        system_prompt: Any,
    ) -> Any:
        """Invoke the active LLM client while forwarding next-turn tool_choice, max_tokens, and schema."""
        tool_choice = getattr(harness, "_next_turn_tool_choice", None)
        active_max_tokens = getattr(harness, "_active_max_tokens", None)
        active_temperature = getattr(harness, "_active_temperature", None)
        raw_prefix_hash = getattr(getattr(harness, "_active_surface", None), "prefix_hash", None)
        surface_prefix_hash = raw_prefix_hash if isinstance(raw_prefix_hash, str) and raw_prefix_hash else None

        def _optional_llm_kwargs(method: Any) -> Dict[str, Any]:
            extra: Dict[str, Any] = {}
            try:
                params = inspect.signature(method).parameters
                has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
                if tool_choice is not None and ("tool_choice" in params or has_var_kw):
                    extra["tool_choice"] = tool_choice
                if (
                    isinstance(active_max_tokens, int)
                    and not isinstance(active_max_tokens, bool)
                    and active_max_tokens > 0
                    and ("max_tokens" in params or has_var_kw)
                ):
                    extra["max_tokens"] = active_max_tokens
                if isinstance(active_temperature, (int, float)) and ("temperature" in params or has_var_kw):
                    extra["temperature"] = float(active_temperature)
                if surface_prefix_hash is not None and ("prefix_hash" in params or has_var_kw):
                    extra["prefix_hash"] = surface_prefix_hash
                return extra
            except ValueError, TypeError:
                return {}

        response_schema = getattr(harness, "_active_response_schema", None)
        delta_cb = getattr(harness, "_active_on_text_delta", None)
        if (
            getattr(harness, "_prefer_native_stream", False)
            and delta_cb is not None
            and not tools
            and response_schema is None
        ):
            stream_content_fn = harness._get_real_client_method(harness.llm_client, "generate_content_stream")
            stream_fn = harness._get_real_client_method(harness.llm_client, "generate_stream")
            if stream_content_fn is not None or stream_fn is not None:
                sys_str = (
                    system_prompt
                    if isinstance(system_prompt, str)
                    else str(getattr(system_prompt, "system_prompt", system_prompt) or "")
                )
                surface_msgs = (
                    harness._active_surface.derive_messages(include_system=False)
                    if harness._active_surface is not None
                    else []
                )
                stream_source = surface_msgs or messages
                hist_msgs = [dict(m) for m in stream_source[:-1]] if len(stream_source) > 1 else []
                last_user_msg = (
                    cls.build_user_message_for_generate_content([stream_source[-1]]) if stream_source else ""
                )

                async def _collect_stream(async_iter: Any) -> Any:
                    chunks: List[str] = []
                    captured_usage: Any = None
                    async for raw_chunk in async_iter:
                        chunk_usage = getattr(raw_chunk, "usage", None)
                        if chunk_usage is None:
                            chunk_usage = getattr(raw_chunk, "usage_metadata", None)
                        if chunk_usage is not None:
                            captured_usage = chunk_usage
                        text_chunk = (
                            raw_chunk if isinstance(raw_chunk, str) else getattr(raw_chunk, "text", str(raw_chunk))
                        )
                        if text_chunk:
                            chunks.append(text_chunk)
                            harness._active_streamed_deltas = True
                            cb_res = delta_cb(text_chunk)
                            if inspect.isawaitable(cb_res):
                                await cb_res
                    if captured_usage is None:
                        captured_usage = getattr(harness.llm_client, "_last_usage", None)
                    return type("TextResponse", (), {"content": "".join(chunks), "usage": captured_usage})()

                if stream_content_fn is not None:
                    extra_kw = _optional_llm_kwargs(stream_content_fn)
                    return await _collect_stream(
                        stream_content_fn(
                            system_prompt=sys_str,
                            user_message=last_user_msg,
                            conversation_history=hist_msgs or None,
                            **extra_kw,
                        )
                    )
                assert stream_fn is not None
                extra_kw = _optional_llm_kwargs(stream_fn)
                return await _collect_stream(
                    stream_fn(
                        cls.build_user_message_for_generate_content(stream_source),
                        system=sys_str,
                        **extra_kw,
                    )
                )

        run_tool_fn = harness._get_real_client_method(harness.llm_client, "run_tool_agent")
        if run_tool_fn is not None:
            extra_kw = _optional_llm_kwargs(run_tool_fn)
            return await run_tool_fn(messages, tools, system_prompt, **extra_kw)

        gen_tools_fn = harness._get_real_client_method(harness.llm_client, "generate_with_tools")
        gen_content_fn = harness._get_real_client_method(harness.llm_client, "generate_content")
        gen_fn = harness._get_real_client_method(harness.llm_client, "generate")

        if response_schema is not None and not tools and gen_content_fn is not None:
            return await harness._invoke_generate_content(gen_content_fn, messages, system_prompt, response_schema)

        if gen_tools_fn is not None:
            extra_kw = _optional_llm_kwargs(gen_tools_fn)
            return await gen_tools_fn(
                messages=messages,
                tools=tools,
                system_prompt=system_prompt,
                **extra_kw,
            )

        if response_schema is not None and gen_content_fn is not None:
            return await harness._invoke_generate_content(gen_content_fn, messages, system_prompt, response_schema)

        if gen_fn is not None:
            txt = await gen_fn(
                prompt=cls.build_user_message_for_generate_content(messages),
                system=system_prompt,
            )
            if isinstance(txt, str) or txt is None:
                return type("TextResponse", (), {"content": txt or "", "usage": None})()
            return txt

        if gen_content_fn is not None:
            return await harness._invoke_generate_content(gen_content_fn, messages, system_prompt, response_schema)

        raise RuntimeError("Configured LLM client has no compatible generation interface")

    @classmethod
    def seed_surface_initial_events(
        cls,
        harness: Any,
        active_surface: SessionSurface,
        system_prompt: Any,
        messages: List[Dict[str, Any]],
    ) -> None:
        """Seed system prompt and initial conversation messages onto a fresh SessionSurface."""
        volatile_overlay = ""
        self_check_tail = ""
        resolved_sys: Any = system_prompt
        if isinstance(system_prompt, tuple) and len(system_prompt) >= 2:
            resolved_sys = system_prompt[0]
            volatile_overlay = str(system_prompt[1] or "")
            self_check_tail = str(getattr(system_prompt, "self_check_suffix", "") or "").strip()
        else:
            assemble_fn = getattr(system_prompt, "assemble", None)
            if callable(assemble_fn):
                provider_name = cls.get_client_str_attr(
                    harness.llm_client, "provider_name", "provider", default="default"
                ).lower()
                resolved_sys = assemble_fn(provider=provider_name, quarantine_volatile=True)
                volatile_overlay = str(getattr(system_prompt, "tier3_volatile", "") or "")
            else:
                compiled_sys = getattr(system_prompt, "system_prompt", None)
                if isinstance(compiled_sys, str) and hasattr(system_prompt, "cache_prefix_sha256"):
                    resolved_sys = compiled_sys
                    volatile_overlay = str(getattr(system_prompt, "block3_volatile_user", "") or "")
                    self_check_tail = str(
                        getattr(system_prompt, "self_check_suffix", "")
                        or getattr(system_prompt, "block4_scaffold", "")
                        or ""
                    ).strip()

        system_update_note = ""
        if harness._surface_node_0 is None and resolved_sys:
            harness._surface_node_0 = resolved_sys
        elif harness._surface_node_0 is not None and resolved_sys and resolved_sys != harness._surface_node_0:
            system_update_note = f"[SYSTEM INSTRUCTION UPDATE]: {resolved_sys}"
        effective_sys = harness._surface_node_0 if harness._surface_node_0 is not None else resolved_sys
        if effective_sys:
            active_surface.append_event(
                event_type="system/message",
                message={"role": "system", "content": effective_sys},
                surface_op="append",
            )
        cloned_msgs = [dict(m) for m in messages]
        if volatile_overlay:
            overlay_needle = volatile_overlay.strip()
            already_present = any(
                isinstance(m_copy.get("content"), str)
                and (
                    "<volatile_overlay>" in m_copy["content"]
                    or (bool(overlay_needle) and overlay_needle in m_copy["content"])
                )
                for m_copy in cloned_msgs
            )
            if not already_present:
                overlay_block = f"<volatile_overlay>\n{volatile_overlay}\n</volatile_overlay>"
                injected_overlay = False
                for m_copy in reversed(cloned_msgs):
                    if m_copy.get("role") == "user" and isinstance(m_copy.get("content"), str):
                        m_copy["content"] = f"{m_copy['content']}\n\n{overlay_block}"
                        injected_overlay = True
                        break
                if not injected_overlay:
                    cloned_msgs.append({"role": "user", "content": overlay_block})
        if self_check_tail:
            injected_check = False
            for m_copy in reversed(cloned_msgs):
                if m_copy.get("role") == "user" and isinstance(m_copy.get("content"), str):
                    if self_check_tail[:40] not in m_copy["content"]:
                        m_copy["content"] = f"{m_copy['content']}\n\n{self_check_tail}"
                    injected_check = True
                    break
            if not injected_check:
                cloned_msgs.append({"role": "user", "content": self_check_tail})
        for m_copy in cloned_msgs:
            role = m_copy.get("role", "user")
            evt_type = "user/message" if role == "user" else "assistant/message"
            active_surface.append_event(
                event_type=evt_type,
                message=m_copy,
                surface_op="append",
            )
        if system_update_note:
            active_surface.append_event(
                event_type="user/message",
                message={"role": "user", "content": system_update_note},
                surface_op="append",
            )

    @staticmethod
    def drain_steering_directives(
        harness: Any,
        active_surface: SessionSurface,
        steering_queue: Optional[Any],
    ) -> None:
        """Drain queued in-flight steering messages and abort cleanly on ESTOP directives."""
        drained_steering = []
        while harness._steering_queue:
            drained_steering.append(harness._steering_queue.popleft())
        if steering_queue is not None:
            if hasattr(steering_queue, "popleft"):
                while steering_queue:
                    try:
                        drained_steering.append(steering_queue.popleft())
                    except IndexError:
                        break
            elif hasattr(steering_queue, "drain_steering"):
                drained_steering.extend(steering_queue.drain_steering())

        for s_msg in drained_steering:
            s_content = (
                s_msg.get("content", str(s_msg)) if isinstance(s_msg, dict) else getattr(s_msg, "content", str(s_msg))
            )
            s_sender = s_msg.get("sender") if isinstance(s_msg, dict) else getattr(s_msg, "sender", None)
            if re.search(r"\b(?:ESTOP|HALT_AGENT|ABORT_LOOP)\b", s_content.upper()):
                logger.critical(
                    f"[UnifiedAgentLoop] Emergency steering directive detected: {s_content}. Aborting loop."
                )
                raise asyncio.CancelledError(f"Emergency stop: {s_content}")

            directive_prefix = f"[{str(s_sender).upper()} STEERING DIRECTIVE]" if s_sender else "[OPERATOR DIRECTIVE]"
            active_surface.append_event(
                event_type="user/message",
                message={"role": "user", "content": f"{directive_prefix}: {s_content}"},
                surface_op="append",
            )

    @staticmethod
    def append_follow_up_event(
        harness: Any,
        active_surface: SessionSurface,
        turns: int,
        total_steps: int,
    ) -> None:
        """Pop one queued follow-up item and append it onto the surface for continuation."""
        f_msg = harness._follow_up_queue.popleft()
        f_content = (
            f_msg.get("content", str(f_msg)) if isinstance(f_msg, dict) else getattr(f_msg, "content", str(f_msg))
        )
        f_sender = f_msg.get("sender") if isinstance(f_msg, dict) else getattr(f_msg, "sender", None)
        f_prefix = f"[{str(f_sender).upper()} FOLLOW-UP TASK]" if f_sender else "[FOLLOW-UP]"
        active_surface.append_event(
            event_type="user/message",
            message={"role": "user", "content": f"{f_prefix}: {f_content}"},
            surface_op="append",
        )
        active_surface.append_event(
            event_type="turn/end",
            metadata={"turn": turns, "steps": total_steps, "status": "follow_up"},
        )

    @staticmethod
    def append_assistant_turn_message(
        active_surface: SessionSurface,
        response: Any,
        extracted_text: str,
        tool_calls: List[Dict[str, Any]],
    ) -> None:
        """Append normalized assistant turn payload onto SessionSurface."""
        assistant_msg: Dict[str, Any] = {"role": "assistant"}
        if extracted_text:
            assistant_msg["content"] = extracted_text
        resp_choices = getattr(response, "choices", None)
        if isinstance(resp_choices, (list, tuple)) and resp_choices:
            rc_msg = getattr(resp_choices[0], "message", None)
            rc_val = getattr(rc_msg, "reasoning_content", None) if rc_msg is not None else None
            if isinstance(rc_val, str) and rc_val:
                assistant_msg["reasoning_content"] = rc_val
        if tool_calls:
            serialized_tcs: List[Dict[str, Any]] = []
            for tc in tool_calls:
                tc_entry: Dict[str, Any] = {
                    "id": tc["id"],
                    "type": "function",
                    "function": {"name": tc["name"], "arguments": json.dumps(tc["input"])},
                }
                if isinstance(tc.get("thoughtSignature"), str) and tc["thoughtSignature"]:
                    tc_entry["thoughtSignature"] = tc["thoughtSignature"]
                serialized_tcs.append(tc_entry)
            assistant_msg["tool_calls"] = serialized_tcs
        active_surface.append_event(
            event_type="assistant/message",
            message=assistant_msg,
            surface_op="append",
        )

    @classmethod
    async def synthesize_phase2_schema_if_needed(
        cls,
        *,
        harness: Any,
        active_surface: SessionSurface,
        active_tools: List[Dict[str, Any]],
        system_prompt: Any,
        extracted_text: str,
        final_text: str,
        turns: int,
        total_steps: int,
        effective_max_turns: int,
        effective_timeout: float,
        phase2_schema_synthesized: bool,
    ) -> Tuple[bool, str, str, bool, int, int, int, int]:
        """Run Phase-2 JSON schema synthesis or repair turn when tools ran before terminal text."""
        schema = getattr(harness, "_active_response_schema", None)
        if schema is None or not active_tools or phase2_schema_synthesized:
            return False, extracted_text, final_text, phase2_schema_synthesized, 0, 0, 0, 0

        schema_err = cls.validate_json_against_schema(extracted_text or "", schema)
        if schema_err is None:
            return False, extracted_text, final_text, phase2_schema_synthesized, 0, 0, 0, 0

        phase2_schema_synthesized = True
        gen_content_fn = harness._get_real_client_method(harness.llm_client, "generate_content")
        if gen_content_fn is not None:
            sys_prompt_for_llm = harness._surface_node_0 if harness._surface_node_0 is not None else system_prompt
            synth_msgs = active_surface.derive_messages(include_system=False) + [
                {
                    "role": "user",
                    "content": (
                        "Synthesize all verified tool observations above strictly as valid JSON "
                        "matching the required response schema."
                    ),
                }
            ]
            async with asyncio.timeout(effective_timeout):
                synth_resp = await harness._invoke_generate_content(
                    gen_content_fn,
                    synth_msgs,
                    sys_prompt_for_llm,
                    schema,
                )
            _, synth_text, _, s_in, s_out, s_think, s_cache = harness._normalize_llm_response(synth_resp)
            if synth_text:
                extracted_text = synth_text
                final_text = synth_text
                active_surface.append_event(
                    event_type="assistant/message",
                    message={"role": "assistant", "content": synth_text},
                    surface_op="append",
                )
            return False, extracted_text, final_text, phase2_schema_synthesized, s_in, s_out, s_think, s_cache

        if turns < effective_max_turns:
            active_surface.append_event(
                event_type="user/message",
                message={
                    "role": "user",
                    "content": (
                        f"Schema validation failed ({schema_err}). "
                        "Return ONLY valid JSON conforming strictly to the required response schema."
                    ),
                },
                surface_op="append",
            )
            active_surface.append_event(
                event_type="turn/end",
                metadata={"turn": turns, "steps": total_steps, "status": "schema_repair"},
            )
            return True, extracted_text, final_text, phase2_schema_synthesized, 0, 0, 0, 0

        return False, extracted_text, final_text, phase2_schema_synthesized, 0, 0, 0, 0

    @staticmethod
    def serialize_final_context(active_surface: SessionSurface) -> List[Dict[str, Any]]:
        """Project SessionSurface messages into Anthropic/OpenAI-compatible context_messages list."""
        raw_context = active_surface.derive_messages(include_system=False)
        final_context: List[Dict[str, Any]] = []
        pending_tool_results: List[Dict[str, Any]] = []
        for msg in raw_context:
            if msg.get("role") == "tool":
                pending_tool_results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": msg.get("tool_call_id", ""),
                        "content": msg.get("content", ""),
                    }
                )
            else:
                if pending_tool_results:
                    final_context.append({"role": "user", "content": pending_tool_results})
                    pending_tool_results = []
                final_context.append(msg)
        if pending_tool_results:
            final_context.append({"role": "user", "content": pending_tool_results})
        return final_context

    @classmethod
    async def save_token_usage(
        cls,
        *,
        harness: Any,
        session: Optional[Any],
        stage_name: str,
        total_input_tokens: int,
        total_output_tokens: int,
        total_thinking_tokens: int,
        total_cached_tokens: int,
    ) -> None:
        """Persist aggregated loop token usage when the client exposes `_save_token_usage`."""
        save_usage_fn = harness._get_real_client_method(harness.llm_client, "_save_token_usage")
        if (total_input_tokens > 0 or total_output_tokens > 0) and save_usage_fn is not None:
            try:
                model_name_telemetry = cls.get_client_str_attr(harness.llm_client, "model_name", "model", default="")
                raw_prefix_hash = getattr(getattr(harness, "_active_surface", None), "prefix_hash", None)
                surface_prefix_hash = raw_prefix_hash if isinstance(raw_prefix_hash, str) and raw_prefix_hash else None
                save_kwargs: Dict[str, Any] = {
                    "model_name": model_name_telemetry,
                    "task_name": stage_name,
                    "input_tokens": total_input_tokens,
                    "output_tokens": total_output_tokens,
                    "session": session,
                    "task_role": harness.task_role or stage_name,
                    "cached_tokens": total_cached_tokens,
                    "thinking_tokens": total_thinking_tokens,
                    "from_agent_harness": True,
                }
                if surface_prefix_hash is not None:
                    try:
                        params = inspect.signature(save_usage_fn).parameters
                        has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
                        if "prefix_hash" in params or has_var_kw:
                            save_kwargs["prefix_hash"] = surface_prefix_hash
                    except (TypeError, ValueError) as sig_err:
                        logger.debug("Token usage save signature inspection skipped: %s", sig_err)
                save_res = save_usage_fn(**save_kwargs)
                if inspect.isawaitable(save_res):
                    await save_res
            except Exception as tok_err:
                logger.warning(f"[UnifiedAgentLoop] Token usage persistence failed: {tok_err}")

    @staticmethod
    async def emit_final_text_delta(
        on_text_delta: Optional[Callable[[str], Any]],
        final_text: str,
        streamed_already: bool,
    ) -> None:
        """Emit complete final_text via `on_text_delta` if native chunk streaming did not run."""
        if on_text_delta is not None and final_text and not streamed_already:
            try:
                delta_res = on_text_delta(final_text)
                if inspect.isawaitable(delta_res):
                    await delta_res
            except Exception as delta_err:
                logger.debug(f"[UnifiedAgentLoop] on_text_delta callback error (non-fatal): {delta_err}")


__all__ = ["ResponseNormalizer", "StreamRelay"]
