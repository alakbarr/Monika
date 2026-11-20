# ==============================================================================
# Package: monika.application.agent.harness
# File: response_normalizer.py
# ==============================================================================

"""
LLM Response Normalizer & Cognitive Anatomy Extractor.
Extracts text, tool calls, stop reasons, usage tokens, reasoning blocks,
and thought signatures across diverse provider representations (OpenAI, Anthropic, Gemini, Mock).
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from monika.application.agent.harness.tool_repair import repair_tool_name

logger = logging.getLogger("TradingAgent.Agent.Harness.ResponseNormalizer")


class ResponseNormalizer:
    """Normalizes raw LLM response objects into canonical tuples and dictionaries."""

    @staticmethod
    def safe_int(val: Any) -> int:
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return int(val)
        return 0

    @staticmethod
    def parse_raw_arguments(raw_args: Any) -> Dict[str, Any]:
        """Safely parse raw arguments from string, dict, or JSON with repair fallback and fail-closed error signaling."""
        if raw_args is None:
            return {}
        if isinstance(raw_args, dict):
            return raw_args
        if isinstance(raw_args, str):
            stripped = raw_args.strip()
            if not stripped:
                return {}
            try:
                parsed = json.loads(stripped)
                if isinstance(parsed, dict):
                    return parsed
                return {
                    "__raw_args__": raw_args,
                    "__parse_error__": f"Expected JSON object arguments, got {type(parsed).__name__}",
                }
            except Exception as parse_err:
                from monika.application.agent.harness.tool_repair import repair_tool_arguments

                repaired = repair_tool_arguments(raw_args)
                if isinstance(repaired, dict) and repaired:
                    return repaired
                return {"__raw_args__": raw_args, "__parse_error__": str(parse_err)}
        try:
            return dict(raw_args)
        except Exception as conv_err:
            return {"__raw_args__": str(raw_args), "__parse_error__": str(conv_err)}

    @classmethod
    def normalize_llm_response(
        cls,
        response: Any,
    ) -> Tuple[List[Dict[str, Any]], str, Optional[str], int, int, int, int]:
        """
        Extract tool_calls, final_text, stop_reason, input_tokens, output_tokens,
        thinking_tokens, and cached_tokens from any supported provider response.
        """
        tool_calls: List[Dict[str, Any]] = []
        final_text = ""
        stop_reason: Optional[str] = None
        input_tokens = 0
        output_tokens = 0
        thinking_tokens = 0
        cached_tokens = 0

        def _attach_thought_sig(call_dict: Dict[str, Any], src: Any) -> Dict[str, Any]:
            ts = (
                src.get("thoughtSignature") or src.get("thought_signature")
                if isinstance(src, dict)
                else getattr(src, "thoughtSignature", None) or getattr(src, "thought_signature", None)
            )
            if isinstance(ts, str) and ts:
                call_dict["thoughtSignature"] = ts
            return call_dict

        def _extract_tool_calls(raw_calls: Any) -> None:
            for tc in raw_calls or []:
                call_id = (
                    getattr(tc, "id", None)
                    or (tc.get("id") if isinstance(tc, dict) else None)
                    or f"call_{len(tool_calls)}"
                )
                fn = getattr(tc, "function", None) if not isinstance(tc, dict) else tc.get("function")
                if fn is not None:
                    raw_name = getattr(fn, "name", "") if not isinstance(fn, dict) else fn.get("name", "")
                    name = repair_tool_name(str(raw_name))
                    raw_args = getattr(fn, "arguments", {}) if not isinstance(fn, dict) else fn.get("arguments", {})
                    args = cls.parse_raw_arguments(raw_args)
                else:
                    raw_name = getattr(tc, "name", "") if not isinstance(tc, dict) else tc.get("name", "")
                    name = repair_tool_name(str(raw_name))
                    raw_args = (
                        getattr(tc, "arguments", getattr(tc, "input", {}))
                        if not isinstance(tc, dict)
                        else tc.get("arguments", tc.get("input", {}))
                    )
                    args = cls.parse_raw_arguments(raw_args)
                tool_calls.append(
                    _attach_thought_sig(
                        {
                            "id": str(call_id),
                            "name": str(name),
                            "arguments": args,
                            "input": args,
                        },
                        tc,
                    )
                )

        # Handle dict response (scripted/eval clients)
        if isinstance(response, dict):
            content = response.get("content")
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict):
                        b_type = block.get("type", "")
                        if b_type == "text":
                            final_text += str(block.get("text", ""))
                        elif b_type in ("tool_use", "tool_call"):
                            raw_block_args = block.get("input", block.get("arguments", {}))
                            parsed_block_args = cls.parse_raw_arguments(raw_block_args)
                            tool_calls.append(
                                _attach_thought_sig(
                                    {
                                        "id": block.get("id", f"call_{len(tool_calls)}"),
                                        "name": repair_tool_name(str(block.get("name", ""))),
                                        "arguments": parsed_block_args,
                                        "input": parsed_block_args,
                                    },
                                    block,
                                )
                            )
            elif isinstance(content, str):
                final_text = content
            if response.get("tool_calls"):
                _extract_tool_calls(response.get("tool_calls"))
            u = response.get("usage")
            if isinstance(u, dict):
                input_tokens = cls.safe_int(u.get("input_tokens", u.get("prompt_tokens", 0)))
                output_tokens = cls.safe_int(u.get("output_tokens", u.get("completion_tokens", 0)))
                thinking_tokens = cls.safe_int(u.get("thinking_tokens", 0))
                cached_tokens = cls.safe_int(u.get("cache_read_input_tokens", u.get("cached_tokens", 0)))
            sr = response.get("stop_reason", response.get("finish_reason"))
            stop_reason = str(sr) if sr is not None else None
            return (tool_calls, final_text, stop_reason, input_tokens, output_tokens, thinking_tokens, cached_tokens)

        # Handle OpenAI ChatCompletion response objects
        if hasattr(response, "choices") and not isinstance(getattr(response, "content", None), (str, list)):
            choices = response.choices
            if not choices:
                raise ValueError("LLM response choices list is empty or None")
            choice = choices[0]
            msg = getattr(choice, "message", None)
            if msg is None:
                raise ValueError("LLM response choice missing message")
            msg_content = getattr(msg, "content", None)
            if isinstance(msg_content, str):
                final_text = msg_content
            msg_tcs = getattr(msg, "tool_calls", None)
            if msg_tcs and isinstance(msg_tcs, (list, tuple)):
                _extract_tool_calls(msg_tcs)
            fr = getattr(choice, "finish_reason", None)
            if fr is not None and isinstance(fr, str):
                stop_reason = fr
            if hasattr(response, "usage") and response.usage:
                u = response.usage
                input_tokens = cls.safe_int(getattr(u, "input_tokens", getattr(u, "prompt_tokens", 0)))
                output_tokens = cls.safe_int(getattr(u, "output_tokens", getattr(u, "completion_tokens", 0)))
                thinking_tokens = cls.safe_int(
                    getattr(u, "thinking_tokens", 0)
                    or getattr(getattr(u, "completion_tokens_details", None), "reasoning_tokens", 0)
                )
                cached_tokens = cls.safe_int(
                    getattr(u, "cache_read_input_tokens", 0)
                    or getattr(u, "cached_tokens", 0)
                    or getattr(getattr(u, "prompt_tokens_details", None), "cached_tokens", 0)
                )
            return (
                tool_calls,
                final_text,
                stop_reason,
                input_tokens,
                output_tokens,
                thinking_tokens,
                cached_tokens,
            )

        # Handle Anthropic / MockResponse objects
        if hasattr(response, "content"):
            content = response.content
            if isinstance(content, list):
                for block in content:
                    if hasattr(block, "type"):
                        if block.type == "text" and hasattr(block, "text"):
                            final_text += block.text
                        elif block.type == "tool_use":
                            raw_block_args = getattr(block, "input", getattr(block, "arguments", {}))
                            parsed_block_args = cls.parse_raw_arguments(raw_block_args)
                            call_dict = _attach_thought_sig(
                                {
                                    "id": getattr(block, "id", f"call_{len(tool_calls)}"),
                                    "name": repair_tool_name(str(getattr(block, "name", ""))),
                                    "arguments": parsed_block_args,
                                    "input": parsed_block_args,
                                },
                                block,
                            )
                            tool_calls.append(call_dict)
                    elif isinstance(block, dict):
                        b_type = block.get("type", "")
                        if b_type == "text":
                            final_text += block.get("text", "")
                        elif b_type in ("tool_use", "tool_call"):
                            raw_block_args = block.get("input", block.get("arguments", {}))
                            parsed_block_args = cls.parse_raw_arguments(raw_block_args)
                            call_dict = _attach_thought_sig(
                                {
                                    "id": block.get("id", f"call_{len(tool_calls)}"),
                                    "name": repair_tool_name(str(block.get("name", ""))),
                                    "arguments": parsed_block_args,
                                    "input": parsed_block_args,
                                },
                                block,
                            )
                            tool_calls.append(call_dict)
            elif isinstance(content, str):
                final_text = content

        if hasattr(response, "tool_calls") and isinstance(response.tool_calls, (list, tuple)) and response.tool_calls:
            _extract_tool_calls(response.tool_calls)

        if hasattr(response, "usage") and response.usage:
            u = response.usage
            if isinstance(u, dict):
                input_tokens = cls.safe_int(
                    u.get("input_tokens", u.get("prompt_tokens", u.get("prompt_token_count", 0)))
                )
                output_tokens = cls.safe_int(
                    u.get("output_tokens", u.get("completion_tokens", u.get("candidates_token_count", 0)))
                )
                thinking_tokens = cls.safe_int(u.get("thinking_tokens", u.get("thoughts_token_count", 0)))
                cached_tokens = cls.safe_int(
                    u.get("cache_read_input_tokens", u.get("cached_tokens", u.get("cached_content_token_count", 0)))
                )
            else:
                input_tokens = cls.safe_int(getattr(u, "input_tokens", getattr(u, "prompt_tokens", 0)))
                output_tokens = cls.safe_int(getattr(u, "output_tokens", getattr(u, "completion_tokens", 0)))
                thinking_tokens = cls.safe_int(getattr(u, "thinking_tokens", 0))
                cached_tokens = cls.safe_int(
                    getattr(u, "cache_read_input_tokens", 0)
                    or getattr(u, "cached_tokens", 0)
                    or getattr(getattr(u, "prompt_tokens_details", None), "cached_tokens", 0)
                )

        if hasattr(response, "stop_reason") and response.stop_reason is not None:
            stop_reason = str(response.stop_reason)

        return (
            tool_calls,
            final_text,
            stop_reason,
            input_tokens,
            output_tokens,
            thinking_tokens,
            cached_tokens,
        )


__all__ = ["ResponseNormalizer"]
