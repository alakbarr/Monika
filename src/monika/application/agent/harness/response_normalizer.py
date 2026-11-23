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
from typing import Any, Callable, Dict, List, Optional, Tuple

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

    @staticmethod
    def normalize_response_content(
        harness: Any,
        response: Any,
        *,
        str_attr_fn: Optional[Callable[..., str]] = None,
    ) -> Tuple[List[Dict[str, Any]], Optional[str], Optional[str], int, int, int, int]:
        """Legacy AgentHarness adapter returning (blocks, stop_reason, reasoning, in_tok, out_tok, c_tok, th_tok)."""
        from monika.application.agent.scratchpad_guard import close_dangling_scratchpad

        def _get_str(client: Any, *names: str, default: str = "") -> str:
            if str_attr_fn is not None:
                return str_attr_fn(client, *names, default=default)
            if client is None:
                return default
            for nm in names:
                val = getattr(client, nm, None)
                if isinstance(val, str) and val.strip():
                    return val.strip()
            return default

        try:
            tool_calls, final_text, stop_reason, in_tok, out_tok, think_tok, cached_tok = (
                harness._normalize_llm_response(response)
            )
        except ValueError as err:
            if "choices" in str(err).lower():
                prov = _get_str(harness.llm_client, "provider_name", "provider", default="unknown")
                mdl = _get_str(harness.llm_client, "model", "model_name", default="unknown")
                harness.empty_response_guard.record_empty_response(prov, mdl, "empty_choices")
            raise

        reasoning: Optional[str] = None
        extra_meta: Dict[str, Any] = {}
        choices = getattr(response, "choices", None)
        if isinstance(choices, (list, tuple)) and choices:
            msg_obj = getattr(choices[0], "message", None)
            if msg_obj is not None:
                rc = getattr(msg_obj, "reasoning_content", None)
                if isinstance(rc, str) and rc.strip():
                    reasoning = rc.strip()
                tsig = getattr(msg_obj, "thought_signature", None)
                if tsig is not None:
                    extra_meta["thought_signature"] = tsig
                rdet = getattr(msg_obj, "reasoning_details", None)
                if rdet is not None:
                    extra_meta["reasoning_details"] = rdet
                mextra = getattr(msg_obj, "model_extra", None)
                if isinstance(mextra, dict) and "extra_content" in mextra:
                    extra_meta["extra_content"] = mextra["extra_content"]
        harness._last_normalized_extra = extra_meta

        if reasoning is None and final_text and ("<think>" in final_text or "<scratchpad>" in final_text):
            closed = close_dangling_scratchpad(final_text)
            m = re.search(r"<(?:think|scratchpad)>(.*?)</(?:think|scratchpad)>", closed, re.DOTALL)
            if m:
                reasoning = m.group(1).strip()

        blocks: List[Dict[str, Any]] = []
        raw_content = getattr(response, "content", None)
        if isinstance(raw_content, list):
            for b in raw_content:
                b_type = b.get("type") if isinstance(b, dict) else getattr(b, "type", None)
                if b_type == "thinking":
                    blocks.append(
                        {
                            "type": "thinking",
                            "thinking": b.get("thinking", "") if isinstance(b, dict) else getattr(b, "thinking", ""),
                            "signature": b.get("signature") if isinstance(b, dict) else getattr(b, "signature", None),
                        }
                    )
                elif b_type == "redacted_thinking":
                    blocks.append(
                        {
                            "type": "redacted_thinking",
                            "data": b.get("data", "") if isinstance(b, dict) else getattr(b, "data", ""),
                        }
                    )
                elif b_type == "text":
                    txt_val = b.get("text", "") if isinstance(b, dict) else getattr(b, "text", "")
                    if txt_val:
                        blocks.append({"type": "text", "text": txt_val})
                elif b_type in ("tool_use", "tool_call"):
                    blocks.append(
                        {
                            "type": "tool_use",
                            "id": b.get("id", "") if isinstance(b, dict) else getattr(b, "id", ""),
                            "name": b.get("name", "") if isinstance(b, dict) else getattr(b, "name", ""),
                            "input": b.get("input", {}) if isinstance(b, dict) else getattr(b, "input", {}),
                        }
                    )
        else:
            if final_text:
                blocks.append({"type": "text", "text": final_text})
            for tc in tool_calls:
                blocks.append({"type": "tool_use", "id": tc["id"], "name": tc["name"], "input": tc.get("input", {})})
        return (blocks, stop_reason, reasoning, in_tok, out_tok, cached_tok, think_tok)


__all__ = ["ResponseNormalizer"]
