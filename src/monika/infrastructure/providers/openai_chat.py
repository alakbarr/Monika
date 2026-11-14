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
from typing import TYPE_CHECKING, Any, Optional

from monika.infrastructure.providers.base_provider import BaseLLMClient, _flatten_system_prompt

logger = logging.getLogger("TradingAgent.OpenAIProvider")


class OpenAIChatMixin(BaseLLMClient):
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
        def _apply_reasoning_params(self, kwargs: dict[str, Any]) -> None: ...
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
                if not raw_name or str(raw_name).lower() == "none":
                    m_copy = dict(m)
                    m_copy["name"] = call_id_to_name.get(str(tid)) or "tool"
                    norm_messages.append(m_copy)
                else:
                    norm_messages.append(dict(m))
            else:
                norm_messages.append(dict(m))
        return norm_messages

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
            if last_user_idx is not None:
                last_user = dict(norm_msgs[last_user_idx])
                user_content = last_user.get("content", "")
                if "<context_snapshot>" not in str(user_content):
                    if isinstance(user_content, str):
                        last_user["content"] = (
                            f"{user_content}\n\n<context_snapshot>\n{dynamic_sys}\n</context_snapshot>"
                        )
                    elif isinstance(user_content, list):
                        last_user["content"] = list(user_content) + [
                            {"type": "text", "text": f"\n\n<context_snapshot>\n{dynamic_sys}\n</context_snapshot>"}
                        ]
                norm_msgs[last_user_idx] = last_user

        if is_openrouter and is_claude_or_qwen:
            from monika.infrastructure.llm.cache_breakpoint_manager import CacheBreakpointManager

            cbm = CacheBreakpointManager()
            max_msg_bp = 2 if tools else 3
            norm_msgs = cbm.apply_to_messages(norm_msgs, max_message_breakpoints=max_msg_bp)

        req_messages.extend(norm_msgs)
        from monika.infrastructure.llm.prompt_tiers import filter_tool_schemas_for_capacity
        from monika.infrastructure.providers.capabilities import (
            headroom_already_resolved,
            is_max_tokens_headroom_resolved,
            resolve_effective_max_tokens,
        )

        capacity_tools = (
            filter_tool_schemas_for_capacity(
                tools,
                model_name=self.model,
                provider_name=provider_name,
                settings=getattr(self, "settings", None),
            )
            if tools
            else []
        )
        openai_tools = self._convert_tools(capacity_tools) if capacity_tools else None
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

        has_tb = hasattr(self, "thinking_budget")
        has_tl = hasattr(self, "thinking_level")
        try:
            # Synchronous-only override around _apply_reasoning_params (no await inside)
            if req_thinking_budget is not None:
                self.thinking_budget = req_thinking_budget
            if req_thinking_level is not None:
                self.thinking_level = req_thinking_level
            with headroom_already_resolved():
                self._apply_reasoning_params(call_kwargs)
        finally:
            if req_thinking_budget is not None:
                if has_tb:
                    self.thinking_budget = orig_thinking_budget
                elif hasattr(self, "thinking_budget"):
                    delattr(self, "thinking_budget")
            if req_thinking_level is not None and has_tl:
                self.thinking_level = orig_thinking_level

        response = await self._create_chat_completion(call_kwargs)
        return response
