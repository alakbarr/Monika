# ==============================================================================
# File: infrastructure/providers/openai_chat.py
# ==============================================================================

"""
OpenAI Chat and Tool Execution Mixin.
Handles message normalization, tool schema conversion, and multi-turn chat loops.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Optional

from monika.core.llm.upstream_banner_guard import detect_client_upstream_banner
from monika.infrastructure.providers.base_provider import (
    BaseLLMClient,
    _flatten_system_prompt,
    resolve_catalog_model_spec,
)

logger = logging.getLogger("TradingAgent.OpenAIProvider")


class OpenAIChatComponent(BaseLLMClient):
    """Mixin for multi-turn chat, tool orchestration, and message normalization."""

    if TYPE_CHECKING:
        client: Any
        model: str
        max_tokens: int
        default_temperature: float
        kwargs: dict[str, Any]
        settings: Any
        max_tool_turns: int

        def _get_provider_name(self) -> str: ...
        def _apply_reasoning_params(
            self,
            kwargs: dict[str, Any],
            *,
            thinking_level_override: Optional[str] = None,
            thinking_budget_override: Optional[int] = None,
        ) -> None: ...
        async def _create_chat_completion(self, kwargs: dict[str, Any]) -> Any: ...
        @staticmethod
        def _extract_usage(usage: Any) -> tuple[int, int, int, int, Optional[float], int]: ...

    def _convert_tools(self, tools: list) -> list:
        provider_name = self._get_provider_name()
        is_openrouter = (
            provider_name in ("openrouter", "9router")
            or "openrouter" in str(getattr(self.client, "base_url", "")).lower()
        )
        is_claude_or_qwen = any(k in self.model.lower() for k in ("claude", "anthropic", "qwen"))
        supports_cache_control = is_openrouter and is_claude_or_qwen

        from monika.infrastructure.providers.schema_normalizer import ToolSchemaNormalizer

        return ToolSchemaNormalizer.to_openai(tools, supports_cache_control=supports_cache_control)

    def _normalize_messages(self, messages: list) -> list:
        """Normalizes messages across heterogeneous provider formats (Anthropic/Gemini to OpenAI)."""
        call_id_to_name: dict[str, str] = {}
        for msg in messages:
            if not isinstance(msg, dict):
                continue
            for tc in msg.get("tool_calls", []):
                if isinstance(tc, dict):
                    cid = tc.get("id")
                    fn_name = tc.get("function", {}).get("name")
                    if cid and fn_name:
                        call_id_to_name[str(cid)] = str(fn_name)
            c = msg.get("content")
            if isinstance(c, list):
                for b in c:
                    if isinstance(b, dict) and b.get("type") == "tool_use":
                        bid = b.get("id")
                        bname = b.get("name")
                        if bid and bname:
                            call_id_to_name[str(bid)] = str(bname)

        norm_messages = []
        for m in messages:
            if not isinstance(m, dict):
                continue
            role = m.get("role", "user")
            content = m.get("content")

            if isinstance(content, list):
                text_parts = []
                image_parts: list[dict[str, Any]] = []
                tool_calls = []
                tool_results = []
                thinking_parts = []

                for block in content:
                    b_type = block.get("type") if isinstance(block, dict) else getattr(block, "type", None)
                    if b_type == "text":
                        text_val = block.get("text") if isinstance(block, dict) else getattr(block, "text", "")
                        if text_val:
                            text_parts.append(text_val)
                    elif b_type == "image":
                        source = block.get("source", {}) if isinstance(block, dict) else getattr(block, "source", {})
                        if isinstance(source, dict):
                            media_type = str(source.get("media_type", "image/jpeg"))
                            data = str(source.get("data", ""))
                            if data:
                                image_parts.append(
                                    {
                                        "type": "image_url",
                                        "image_url": {"url": f"data:{media_type};base64,{data}"},
                                    }
                                )
                    elif b_type == "image_url":
                        img_url_data = (
                            block.get("image_url", {}) if isinstance(block, dict) else getattr(block, "image_url", {})
                        )
                        if isinstance(img_url_data, dict) and img_url_data.get("url"):
                            image_parts.append(
                                {
                                    "type": "image_url",
                                    "image_url": {"url": str(img_url_data["url"])},
                                }
                            )
                        elif isinstance(img_url_data, str) and img_url_data:
                            image_parts.append(
                                {
                                    "type": "image_url",
                                    "image_url": {"url": img_url_data},
                                }
                            )
                    elif b_type in ("thinking", "thought"):
                        t_val = block.get("thinking") if isinstance(block, dict) else getattr(block, "thinking", None)
                        if not t_val:
                            t_val = block.get("text") if isinstance(block, dict) else getattr(block, "text", "")
                        if t_val:
                            thinking_parts.append(str(t_val))
                    elif b_type == "tool_result":
                        c_val = block.get("content") if isinstance(block, dict) else getattr(block, "content", "")
                        tid = (
                            block.get("tool_use_id")
                            if isinstance(block, dict)
                            else getattr(block, "tool_use_id", "call_0")
                        )
                        raw_tname = block.get("name") if isinstance(block, dict) else getattr(block, "name", None)
                        if not raw_tname or str(raw_tname).lower() == "none":
                            raw_tname = call_id_to_name.get(str(tid)) or "tool"
                        tname = str(raw_tname)
                        content_str = json.dumps(c_val, default=str) if not isinstance(c_val, str) else c_val
                        if (
                            "gemini" in self.model.lower()
                            or "google" in self.model.lower()
                            or getattr(self, "provider_name", "") == "google"
                        ):
                            try:
                                parsed = json.loads(content_str)
                                if not isinstance(parsed, (dict, list)):
                                    content_str = json.dumps({"output": content_str})
                            except Exception:
                                content_str = json.dumps({"output": content_str})

                        tool_results.append(
                            {
                                "role": "tool",
                                "tool_call_id": str(tid),
                                "name": tname,
                                "content": content_str,
                            }
                        )
                    elif b_type == "tool_use":
                        tname = block.get("name") if isinstance(block, dict) else getattr(block, "name", "tool")
                        tinput = block.get("input") if isinstance(block, dict) else getattr(block, "input", {})
                        tid = block.get("id") if isinstance(block, dict) else getattr(block, "id", "call_0")
                        tool_calls.append(
                            {
                                "id": str(tid),
                                "type": "function",
                                "function": {
                                    "name": tname,
                                    "arguments": json.dumps(tinput) if not isinstance(tinput, str) else tinput,
                                },
                            }
                        )

                if role == "assistant" or tool_calls:
                    ast_msg: dict[str, Any] = {"role": "assistant"}
                    ast_msg["content"] = " ".join(text_parts) if text_parts else ""
                    if tool_calls:
                        ast_msg["tool_calls"] = tool_calls
                    if m.get("reasoning_content"):
                        ast_msg["reasoning_content"] = m["reasoning_content"]
                    elif thinking_parts:
                        ast_msg["reasoning_content"] = "\n".join(thinking_parts)
                    for k in ("thought_signature", "thought", "reasoning_details", "extra_content"):
                        if k in m and m[k] is not None:
                            ast_msg[k] = m[k]
                    norm_messages.append(ast_msg)
                    if tool_results:
                        norm_messages.extend(tool_results)
                        tool_results = []
                else:
                    if tool_results:
                        norm_messages.extend(tool_results)
                        tool_results = []
                    if image_parts and role == "user":
                        content_payload: list[dict[str, Any]] = []
                        if text_parts:
                            content_payload.append({"type": "text", "text": " ".join(text_parts)})
                        content_payload.extend(image_parts)
                        norm_messages.append({"role": role, "content": content_payload})
                    elif text_parts:
                        norm_messages.append({"role": role, "content": " ".join(text_parts)})
            elif role == "tool":
                tid = m.get("tool_call_id", "")
                raw_name = m.get("name")
                m_copy = dict(m)
                if not raw_name or str(raw_name).lower() == "none":
                    m_copy["name"] = call_id_to_name.get(str(tid)) or "tool"
                c_val = m_copy.get("content", "")
                content_str = json.dumps(c_val, default=str) if not isinstance(c_val, str) else c_val
                if (
                    "gemini" in self.model.lower()
                    or "google" in self.model.lower()
                    or getattr(self, "provider_name", "") == "google"
                ):
                    try:
                        parsed = json.loads(content_str)
                        if not isinstance(parsed, (dict, list)):
                            content_str = json.dumps({"output": content_str})
                    except Exception:
                        content_str = json.dumps({"output": content_str})
                m_copy["content"] = content_str
                norm_messages.append(m_copy)
            else:
                norm_messages.append(dict(m))

        is_deepseek = (
            getattr(self, "_is_deepseek", False) is True
            or str(getattr(self, "provider_name", "") or "").lower() == "deepseek"
            or "deepseek" in str(getattr(self, "model", "") or "").lower()
            or "deepseek" in str(getattr(getattr(self, "client", None), "base_url", "") or "").lower()
        )
        if is_deepseek:
            # DeepSeek V3.2 reasoning_content hygiene: preserve on active user turn tool-use steps,
            # strip from assistant messages on prior completed user turns.
            last_user_idx = max((i for i, msg in enumerate(norm_messages) if msg.get("role") == "user"), default=-1)
            if last_user_idx > 0:
                for i in range(last_user_idx):
                    if norm_messages[i].get("role") == "assistant" and "reasoning_content" in norm_messages[i]:
                        norm_messages[i].pop("reasoning_content", None)
        return norm_messages

    def _supports_native_tool_calling(self) -> bool:
        """Return False when model config or UDMC catalog disables native function calling."""
        explicit = getattr(self, "supports_tool_calling", None)
        if isinstance(explicit, bool):
            return explicit
        model_name = str(getattr(self, "model", "") or "")
        settings = getattr(self, "settings", None)
        if isinstance(settings, dict):
            llm_cfg = settings.get("llm")
            catalog = llm_cfg.get("model_catalog") if isinstance(llm_cfg, dict) else None
            if isinstance(catalog, dict):
                clean_name = model_name.split(":", 1)[1] if ":" in model_name else model_name
                for candidate in (model_name, clean_name):
                    entry = catalog.get(candidate)
                    if isinstance(entry, dict) and isinstance(entry.get("supports_tool_calling"), bool):
                        return bool(entry["supports_tool_calling"])
        if model_name:
            provider_hint = self._get_provider_name() if hasattr(self, "_get_provider_name") else None
            spec = resolve_catalog_model_spec(model_name, provider_hint=provider_hint)
            if spec is not None:
                return bool(spec.capabilities.supports_tool_calling)
        return True

    @staticmethod
    def _extract_tool_name(tool: Any) -> str:
        """Extract canonical tool name from OpenAI, Anthropic, or raw dict schemas."""
        if isinstance(tool, dict):
            fn = tool.get("function")
            if isinstance(fn, dict) and fn.get("name"):
                return str(fn["name"]).strip()
            return str(tool.get("name") or "").strip()
        return str(getattr(tool, "name", "") or "").strip()

    @staticmethod
    def _format_pseudo_tool_grammar_block(
        capacity_tools: list,
        tool_choice: Optional[Any] = None,
    ) -> str:
        """Build a concise XML <tool_call> grammar + signature catalog for non-native models."""
        lines = [
            "<tool_calling_fallback>",
            "Native tool calls are disabled for this model. To call a tool, output:",
            '<tool_call name="TOOL_NAME">{"param": "value"}</tool_call>',
            "Rules:",
            "- Inside <tool_call>...</tool_call>, emit valid JSON arguments matching the signature.",
            "- Wait for the [TOOL RESULT] user message before drawing conclusions.",
            "- Only give a final answer without <tool_call> tags once tool work is complete.",
            "",
            "Available tools:",
        ]
        for t in capacity_tools:
            if isinstance(t, dict) and isinstance(t.get("function"), dict):
                fn = t["function"]
                name = str(fn.get("name") or "").strip()
                raw_desc = str(fn.get("description") or "").strip()
                params = fn.get("parameters") or {}
            elif isinstance(t, dict):
                name = str(t.get("name") or "").strip()
                raw_desc = str(t.get("description") or "").strip()
                params = t.get("input_schema") or t.get("parameters") or {}
            else:
                name = str(getattr(t, "name", "") or "").strip()
                raw_desc = str(getattr(t, "description", "") or "").strip()
                params = getattr(t, "input_schema", None) or getattr(t, "parameters", None) or {}
            if not name:
                continue
            desc = raw_desc.splitlines()[0][:140] if raw_desc else ""
            props = params.get("properties", {}) if isinstance(params, dict) else {}
            required = set(params.get("required") or []) if isinstance(params, dict) else set()
            arg_specs = []
            for p_name, p_meta in list(props.items())[:8]:
                p_type = p_meta.get("type", "any") if isinstance(p_meta, dict) else "any"
                req_mark = "*" if p_name in required else "?"
                arg_specs.append(f"{p_name}{req_mark}:{p_type}")
            sig = ", ".join(arg_specs)
            lines.append(f"- {name}({sig}): {desc}" if desc else f"- {name}({sig})")
        if isinstance(tool_choice, str) and tool_choice not in ("auto", "none", "required"):
            lines.append(f"Required next tool call: {tool_choice}")
        lines.append("</tool_calling_fallback>")
        return "\n".join(lines)

    @staticmethod
    def _convert_messages_for_pseudo_tools(norm_msgs: list) -> list:
        """Translate role='tool' / OpenAI tool_calls history into plain user/assistant XML turns."""
        converted: list[dict[str, Any]] = []
        for m in norm_msgs:
            msg = dict(m)
            role = msg.get("role")
            if role == "tool":
                tname = msg.get("name") or "tool"
                tid = msg.get("tool_call_id") or ""
                body = msg.get("content") or ""
                if not isinstance(body, str):
                    body = json.dumps(body, default=str)
                converted.append(
                    {
                        "role": "user",
                        "content": f"[TOOL RESULT name={tname} id={tid}]\n{body}",
                    }
                )
                continue
            if role == "assistant" and msg.get("tool_calls"):
                xml_parts = []
                for tc in msg.pop("tool_calls") or []:
                    fn = tc.get("function", {}) if isinstance(tc, dict) else getattr(tc, "function", None)
                    tname = fn.get("name", "") if isinstance(fn, dict) else getattr(fn, "name", "")
                    targs = fn.get("arguments", "{}") if isinstance(fn, dict) else getattr(fn, "arguments", "{}")
                    if tname:
                        xml_parts.append(f'<tool_call name="{tname}">{targs}</tool_call>')
                base_text = msg.get("content") or ""
                if xml_parts:
                    joined = "\n".join(xml_parts)
                    msg["content"] = f"{base_text}\n{joined}".strip() if base_text else joined
            converted.append(msg)
        return converted

    def _attach_pseudo_tool_calls_if_needed(self, response: Any, capacity_tools: list) -> Any:
        """Parse XML/JSON pseudo-tool invocations when native tool_calls are empty."""
        if not capacity_tools or response is None:
            return response
        choices = getattr(response, "choices", None)
        if not isinstance(choices, (list, tuple)) or not choices:
            return response
        choice = choices[0]
        msg = getattr(choice, "message", None)
        if msg is None or getattr(msg, "tool_calls", None):
            return response
        raw_content = getattr(msg, "content", None)
        if not isinstance(raw_content, str) or not raw_content.strip():
            return response

        from monika.domain.ports.llm_hooks import get_pseudo_tool_parser

        parser_fn = get_pseudo_tool_parser()
        if parser_fn is None:
            return response

        avail_names = {n for n in (self._extract_tool_name(t) for t in capacity_tools) if n}
        pseudo_calls = parser_fn(raw_content, avail_names or None, None)
        if not pseudo_calls:
            return response

        tc_objs = [
            SimpleNamespace(
                id=str(pc.get("id") or f"call_pseudo_{idx}"),
                type="function",
                function=SimpleNamespace(
                    name=str(pc.get("name") or ""),
                    arguments=json.dumps(
                        pc.get("input", {}) if isinstance(pc.get("input"), dict) else {},
                        ensure_ascii=False,
                    ),
                ),
            )
            for idx, pc in enumerate(pseudo_calls, start=1)
            if pc.get("name")
        ]
        if not tc_objs:
            return response

        cleaned_content = re.sub(
            r"<tool_call\b[^>]*>[\s\S]*?</tool_call>",
            "",
            raw_content,
            flags=re.IGNORECASE,
        ).strip()
        try:
            msg.tool_calls = tc_objs
            msg.content = cleaned_content if cleaned_content else None
            if hasattr(choice, "finish_reason"):
                choice.finish_reason = "tool_calls"
            return response
        except AttributeError, TypeError, ValueError:
            new_msg = SimpleNamespace(
                role=getattr(msg, "role", "assistant"),
                content=cleaned_content if cleaned_content else None,
                reasoning=getattr(msg, "reasoning", None),
                reasoning_content=getattr(msg, "reasoning_content", None),
                tool_calls=tc_objs,
            )
            new_choice = SimpleNamespace(
                message=new_msg,
                finish_reason="tool_calls",
                index=getattr(choice, "index", 0),
            )
            return SimpleNamespace(
                choices=[new_choice, *list(choices[1:])],
                usage=getattr(response, "usage", None),
                model=getattr(response, "model", self.model),
            )

    async def run_tool_agent(
        self,
        messages: list,
        tools: list,
        system_prompt: Any,
        tool_choice: Optional[Any] = None,
        **kwargs: Any,
    ):
        if not self.client:
            raise Exception("OpenAI API client not initialized")

        req_max_tokens = kwargs.get("max_tokens")
        req_temperature = kwargs.get("temperature")
        req_thinking_budget = kwargs.get("thinking_budget")
        req_thinking_level = kwargs.get("thinking_level")

        req_messages = []
        static_sys = system_prompt
        dynamic_sys = ""
        compile_fn = getattr(system_prompt, "compile_stable_system", None)
        if isinstance(system_prompt, tuple) and len(system_prompt) >= 2:
            static_sys = system_prompt[0]
            dynamic_sys = str(system_prompt[1]).strip() if system_prompt[1] else ""
        elif callable(compile_fn):
            static_sys = compile_fn()
            dynamic_sys = getattr(system_prompt, "tier3_volatile", "")

        flat_sys = _flatten_system_prompt(static_sys)
        provider_name = self._get_provider_name()
        if isinstance(flat_sys, str) and flat_sys:
            from monika.infrastructure.llm.prompt_tiers import compile_system_prompt_for_capacity

            flat_sys = compile_system_prompt_for_capacity(
                flat_sys,
                model_name=self.model,
                provider_name=provider_name,
                settings=getattr(self, "settings", None),
                max_tokens=(
                    req_max_tokens
                    if isinstance(req_max_tokens, int) and req_max_tokens > 0
                    else getattr(self, "max_tokens", None)
                ),
            )

        from monika.infrastructure.llm.prompt_tiers import filter_tool_schemas_for_capacity

        capacity_tools = (
            filter_tool_schemas_for_capacity(
                tools,
                model_name=self.model,
                provider_name=provider_name,
                settings=getattr(self, "settings", None),
                priority_names=kwargs.get("priority_names"),
                task_role=kwargs.get("task_role"),
                domain_profile=kwargs.get("domain_profile"),
            )
            if tools
            else []
        )
        native_tool_calling = self._supports_native_tool_calling()
        if capacity_tools and not native_tool_calling:
            grammar_block = self._format_pseudo_tool_grammar_block(capacity_tools, tool_choice=tool_choice)
            flat_sys = f"{flat_sys}\n\n{grammar_block}".strip() if flat_sys else grammar_block

        is_openrouter = (
            provider_name in ("openrouter", "9router")
            or "openrouter" in str(getattr(self.client, "base_url", "")).lower()
        )
        is_claude_or_qwen = any(k in self.model.lower() for k in ("claude", "anthropic", "qwen"))

        if flat_sys:
            if is_openrouter and is_claude_or_qwen:
                req_messages.append(
                    {
                        "role": "system",
                        "content": [{"type": "text", "text": flat_sys, "cache_control": {"type": "ephemeral"}}],
                    }
                )
            else:
                req_messages.append({"role": "system", "content": flat_sys})

        norm_msgs = self._normalize_messages(messages)
        if dynamic_sys and norm_msgs:
            last_user_idx = max((i for i, m in enumerate(norm_msgs) if m.get("role") == "user"), default=None)
            snapshot_text = f"<context_snapshot>\n{dynamic_sys}\n</context_snapshot>"
            if last_user_idx is not None and last_user_idx == len(norm_msgs) - 1:
                last_user = dict(norm_msgs[last_user_idx])
                user_content = last_user.get("content", "")
                if "<context_snapshot>" not in str(user_content):
                    if isinstance(user_content, str):
                        last_user["content"] = f"{user_content}\n\n{snapshot_text}"
                    elif isinstance(user_content, list):
                        last_user["content"] = list(user_content) + [{"type": "text", "text": f"\n\n{snapshot_text}"}]
                norm_msgs[last_user_idx] = last_user
            else:
                norm_msgs.append({"role": "user", "content": snapshot_text})

        if capacity_tools and not native_tool_calling:
            norm_msgs = self._convert_messages_for_pseudo_tools(norm_msgs)

        if is_openrouter and is_claude_or_qwen:
            from monika.infrastructure.llm.cache_breakpoint_manager import CacheBreakpointManager

            cbm = CacheBreakpointManager()
            max_msg_bp = 2 if (tools and native_tool_calling) else 3
            norm_msgs = cbm.apply_to_messages(norm_msgs, max_message_breakpoints=max_msg_bp)

        req_messages.extend(norm_msgs)
        from monika.infrastructure.providers.capabilities import (
            headroom_already_resolved,
            is_max_tokens_headroom_resolved,
            resolve_effective_max_tokens,
        )

        openai_tools = self._convert_tools(capacity_tools) if (capacity_tools and native_tool_calling) else None
        orig_thinking_budget = getattr(self, "thinking_budget", None)
        orig_thinking_level = getattr(self, "thinking_level", "none")
        eff_thinking_budget = req_thinking_budget if req_thinking_budget is not None else orig_thinking_budget
        eff_thinking_level = req_thinking_level if req_thinking_level is not None else orig_thinking_level
        has_req_max = isinstance(req_max_tokens, int) and not isinstance(req_max_tokens, bool) and req_max_tokens > 0
        base_self_max = getattr(self, "_base_max_tokens", None)
        requested_max_tok = (
            req_max_tokens
            if has_req_max
            else (
                base_self_max
                if isinstance(base_self_max, int) and not isinstance(base_self_max, bool)
                else self.max_tokens
            )
        )
        already_resolved = bool(is_max_tokens_headroom_resolved() and has_req_max)

        effective_max_tok = resolve_effective_max_tokens(
            model_name=self.model,
            provider_name=provider_name,
            requested_max_tokens=requested_max_tok,
            thinking_budget=eff_thinking_budget,
            thinking_level=eff_thinking_level,
            settings=getattr(self, "settings", None),
            max_tokens_includes_thinking=already_resolved,
        )

        eff_temp = (
            req_temperature if req_temperature is not None else self.kwargs.get("temperature", self.default_temperature)
        )

        call_kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": req_messages,
            "max_tokens": effective_max_tok,
            "temperature": eff_temp,
        }
        req_prefix_hash = kwargs.get("prefix_hash")
        if isinstance(req_prefix_hash, str) and req_prefix_hash:
            call_kwargs["prefix_hash"] = req_prefix_hash
        if openai_tools:
            call_kwargs["tools"] = openai_tools
            if tool_choice is not None:
                if isinstance(tool_choice, str):
                    if tool_choice in ("auto", "none", "required"):
                        call_kwargs["tool_choice"] = tool_choice
                    else:
                        call_kwargs["tool_choice"] = {"type": "function", "function": {"name": tool_choice}}
                elif isinstance(tool_choice, dict):
                    call_kwargs["tool_choice"] = tool_choice

        with headroom_already_resolved():
            self._apply_reasoning_params(
                call_kwargs,
                thinking_level_override=req_thinking_level,
                thinking_budget_override=req_thinking_budget,
            )

        response = await self._create_chat_completion(call_kwargs)
        adapted = self._attach_pseudo_tool_calls_if_needed(response, capacity_tools)
        choices = getattr(adapted, "choices", None) or []
        if choices:
            msg = getattr(choices[0], "message", None)
            tcs = getattr(msg, "tool_calls", None)
            content = getattr(msg, "content", None)
            if not tcs and isinstance(content, str) and content:
                banner_err = detect_client_upstream_banner(content, provider_name=provider_name)
                if banner_err is not None:
                    raise banner_err
        return adapted


OpenAIChatMixin = OpenAIChatComponent
