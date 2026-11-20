"""Shared OpenAI Responses API wire-protocol builder and SSE stream parser.

Used by both ``CodexProvider`` (ChatGPT Codex backend) and ``OpenCodeProvider``
(``responses`` dialect) so streaming, schema sanitization, and error mapping share
one canonical implementation via ``streaming.streaming_request``.
"""

from __future__ import annotations

import json
import logging
import re
import time
import uuid
from typing import Any, Callable, Optional

from monika.infrastructure.llm.rate_limiting.http_retry import APIStatusError, RateLimitError
from monika.infrastructure.llm.rate_limiting.streaming import (
    IncompleteStreamError,
    StreamConfig,
    StreamResult,
    streaming_request,
)
from monika.infrastructure.providers.base_provider import MockBlock, MockResponse
from monika.infrastructure.providers.schema_normalizer import ToolSchemaNormalizer

logger = logging.getLogger("TradingAgent.Providers.ResponsesProtocol")

CODEX_RESPONSES_ALLOWED_KEYS: frozenset[str] = frozenset(
    {
        "model",
        "input",
        "instructions",
        "tools",
        "tool_choice",
        "stream",
        "store",
        "reasoning",
        "service_tier",
        "include",
        "prompt_cache_key",
        "client_metadata",
        "text",
    }
)

OPENCODE_RESPONSES_ALLOWED_KEYS: frozenset[str] = CODEX_RESPONSES_ALLOWED_KEYS | frozenset(
    {
        "temperature",
        "top_p",
        "max_output_tokens",
    }
)

_CODEX_ID_PREFIX_RE = re.compile(r"^(?:rs|fc|resp|msg)_")
_UNICODE_PROP_ESCAPE_RE = re.compile(r"\\[pP]\{[^}]+\}")
_REASONING_SUFFIXES = ("-xhigh", "-minimal", "-medium", "-high", "-none", "-low")
_OVERLOAD_MARKERS = (
    "server_is_overloaded",
    "service_unavailable_error",
    "selected model is at capacity",
    "model_at_capacity",
)


def strip_unicode_property_escapes(schema: Any) -> Any:
    """Recursively strip Unicode property escapes (\\p{...}/\\P{...}) from schema regex patterns."""
    if isinstance(schema, dict):
        cleaned: dict[str, Any] = {}
        for k, v in schema.items():
            if k == "pattern" and isinstance(v, str):
                cleaned[k] = _UNICODE_PROP_ESCAPE_RE.sub(".", v)
            else:
                cleaned[k] = strip_unicode_property_escapes(v)
        return cleaned
    if isinstance(schema, list):
        return [strip_unicode_property_escapes(item) for item in schema]
    return schema


def extract_codex_reasoning_suffix(model: str) -> tuple[str, Optional[str]]:
    """Strip Codex effort suffix (-none/-minimal/-low/-medium/-high/-xhigh) if present."""
    clean = (model or "").strip()
    lower = clean.lower()
    for suffix in _REASONING_SUFFIXES:
        if lower.endswith(suffix) and len(clean) > len(suffix):
            return clean[: -len(suffix)], suffix.lstrip("-")
    return clean, None


def flatten_instructions(system_prompt: Any, fallback: str = "You are a helpful assistant.") -> str:
    """Flatten string, tuple, or Anthropic-style content blocks into plain text instructions."""
    if system_prompt is None:
        return fallback
    if isinstance(system_prompt, tuple):
        parts = [flatten_instructions(part, fallback="") for part in system_prompt]
        joined = "\n\n".join(p for p in parts if p).strip()
        return joined or fallback
    if isinstance(system_prompt, list):
        texts: list[str] = []
        for item in system_prompt:
            if isinstance(item, str) and item.strip():
                texts.append(item.strip())
            elif isinstance(item, dict):
                txt = item.get("text") or item.get("content")
                if isinstance(txt, str) and txt.strip():
                    texts.append(txt.strip())
        joined = "\n\n".join(texts).strip()
        return joined or fallback
    text = str(system_prompt).strip()
    return text or fallback


def normalize_responses_tools(tools: Optional[list[Any]]) -> list[dict[str, Any]]:
    """Normalize tool definitions into OpenAI Responses flat function format."""
    if not tools:
        return []
    openai_tools = ToolSchemaNormalizer.to_openai(tools, supports_cache_control=False)
    flattened: list[dict[str, Any]] = []
    for tool in openai_tools:
        if not isinstance(tool, dict):
            continue
        fn = tool.get("function") if tool.get("type") == "function" else tool
        if not isinstance(fn, dict):
            continue
        name = str(fn.get("name") or "").strip()[:128]
        if not name:
            continue
        params = strip_unicode_property_escapes(fn.get("parameters") or {"type": "object", "properties": {}})
        flattened.append(
            {
                "type": "function",
                "name": name,
                "description": str(fn.get("description") or ""),
                "parameters": params,
            }
        )
    return flattened


def normalize_responses_tool_choice(tool_choice: Any) -> Any:
    """Normalize tool_choice for OpenAI Responses API."""
    if tool_choice is None:
        return None
    if isinstance(tool_choice, str):
        norm = tool_choice.strip().lower()
        if norm == "any":
            return "required"
        if norm in ("auto", "none", "required"):
            return norm
        return {"type": "function", "name": tool_choice.strip()[:128]}
    if isinstance(tool_choice, dict):
        tc_type = str(tool_choice.get("type") or "").strip().lower()
        if tc_type in ("auto", "none", "required"):
            return tc_type
        if tc_type == "any":
            return "required"
        if tc_type in ("function", "tool"):
            fn = tool_choice.get("function")
            name = (fn.get("name") if isinstance(fn, dict) else None) or tool_choice.get("name") or ""
            name_str = str(name).strip()[:128]
            if name_str:
                return {"type": "function", "name": name_str}
            return "auto"
    return None


def _translate_image_part(part: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Convert OpenAI/Anthropic/Gemini image content parts into Responses input_image."""
    ptype = str(part.get("type") or "").lower()
    if ptype == "input_image" and part.get("image_url"):
        return {"type": "input_image", "image_url": str(part["image_url"])}
    if ptype == "image_url":
        img = part.get("image_url")
        url = img.get("url") if isinstance(img, dict) else img
        if url:
            return {"type": "input_image", "image_url": str(url)}
    if ptype == "image":
        src = part.get("source")
        if isinstance(src, dict) and src.get("data"):
            mime = src.get("media_type") or "image/png"
            return {"type": "input_image", "image_url": f"data:{mime};base64,{src['data']}"}
    inline = part.get("inlineData") or part.get("inline_data")
    if isinstance(inline, dict) and inline.get("data"):
        mime = inline.get("mimeType") or inline.get("mime_type") or "image/png"
        return {"type": "input_image", "image_url": f"data:{mime};base64,{inline['data']}"}
    return None


def messages_to_responses_input(messages: list[Any], *, strip_codex_ids: bool = True) -> list[dict[str, Any]]:
    """Transform canonical Monika message list into OpenAI Responses `input` items."""
    items: list[dict[str, Any]] = []
    for msg in messages or []:
        if not isinstance(msg, dict):
            continue
        if msg.get("type") == "item_reference":
            continue
        role = str(msg.get("role") or "user").strip().lower()
        content = msg.get("content")

        if role == "tool":
            call_id = str(msg.get("tool_call_id") or msg.get("call_id") or f"call_{uuid.uuid4().hex[:12]}")
            out_val = content if isinstance(content, str) else json.dumps(content or "")
            items.append({"type": "function_call_output", "call_id": call_id, "output": out_val})
            continue

        if role in ("system", "developer"):
            txt = flatten_instructions(content, fallback="")
            if txt:
                items.append({"role": "developer", "content": [{"type": "input_text", "text": txt}]})
            continue

        if role == "assistant":
            reasoning_out: list[dict[str, Any]] = []
            text_parts: list[dict[str, Any]] = []
            tool_calls_out: list[dict[str, Any]] = []

            for r_item in msg.get("reasoning_items") or []:
                if isinstance(r_item, dict) and r_item.get("encrypted_content"):
                    reasoning_out.append({"type": "reasoning", "encrypted_content": str(r_item["encrypted_content"])})

            if isinstance(content, str):
                if content:
                    text_parts.append({"type": "output_text", "text": content})
            elif isinstance(content, list):
                for block in content:
                    if isinstance(block, str) and block:
                        text_parts.append({"type": "output_text", "text": block})
                    elif isinstance(block, dict):
                        btype = str(block.get("type") or "").lower()
                        if btype == "reasoning" and block.get("encrypted_content"):
                            reasoning_out.append(
                                {"type": "reasoning", "encrypted_content": str(block["encrypted_content"])}
                            )
                        elif btype in ("text", "output_text") and block.get("text"):
                            text_parts.append({"type": "output_text", "text": str(block["text"])})
                        elif btype == "tool_use":
                            cid = str(block.get("id") or f"call_{uuid.uuid4().hex[:12]}")
                            if strip_codex_ids and _CODEX_ID_PREFIX_RE.match(cid):
                                cid = f"call_{cid}"
                            args = block.get("input", {})
                            args_str = args if isinstance(args, str) else json.dumps(args)
                            tool_calls_out.append(
                                {
                                    "type": "function_call",
                                    "call_id": cid,
                                    "name": str(block.get("name") or "")[:128],
                                    "arguments": args_str,
                                }
                            )

            for tc in msg.get("tool_calls") or []:
                if not isinstance(tc, dict):
                    continue
                raw_fn = tc.get("function")
                fn = raw_fn if isinstance(raw_fn, dict) else tc
                cid = str(tc.get("id") or tc.get("call_id") or f"call_{uuid.uuid4().hex[:12]}")
                if strip_codex_ids and _CODEX_ID_PREFIX_RE.match(cid):
                    cid = f"call_{cid}"
                raw_args = fn.get("arguments", {})
                args_str = raw_args if isinstance(raw_args, str) else json.dumps(raw_args)
                tool_calls_out.append(
                    {
                        "type": "function_call",
                        "call_id": cid,
                        "name": str(fn.get("name") or "")[:128],
                        "arguments": args_str,
                    }
                )

            if reasoning_out:
                items.extend(reasoning_out)
            if text_parts:
                items.append({"role": "assistant", "content": text_parts})
            items.extend(tool_calls_out)
            continue

        # Default: user turn (handles text, images, and Anthropic tool_result blocks)
        user_parts: list[dict[str, Any]] = []
        pending_outputs: list[dict[str, Any]] = []
        if isinstance(content, str):
            if content:
                user_parts.append({"type": "input_text", "text": content})
        elif isinstance(content, list):
            for block in content:
                if isinstance(block, str) and block:
                    user_parts.append({"type": "input_text", "text": block})
                elif isinstance(block, dict):
                    btype = str(block.get("type") or "").lower()
                    if btype in ("text", "input_text") and block.get("text"):
                        user_parts.append({"type": "input_text", "text": str(block["text"])})
                    elif btype == "tool_result":
                        cid = str(block.get("tool_use_id") or block.get("call_id") or f"call_{uuid.uuid4().hex[:12]}")
                        raw_out = block.get("content", "")
                        out_str = raw_out if isinstance(raw_out, str) else json.dumps(raw_out)
                        pending_outputs.append({"type": "function_call_output", "call_id": cid, "output": out_str})
                    else:
                        img_part = _translate_image_part(block)
                        if img_part is not None:
                            user_parts.append(img_part)

        items.extend(pending_outputs)
        if user_parts:
            items.append({"role": "user", "content": user_parts})

    if not items:
        items.append({"role": "user", "content": [{"type": "input_text", "text": "Continue."}]})
    return items


def build_responses_payload(
    *,
    model: str,
    messages: list[Any],
    system_prompt: Any = None,
    tools: Optional[list[Any]] = None,
    tool_choice: Any = None,
    thinking_level: Optional[str] = None,
    reasoning_effort: Optional[str] = None,
    prompt_cache_key: Optional[str] = None,
    response_format: Optional[dict[str, Any]] = None,
    temperature: Optional[float] = None,
    top_p: Optional[float] = None,
    max_output_tokens: Optional[int] = None,
    is_codex_backend: bool = True,
) -> dict[str, Any]:
    """Build a strictly whitelisted OpenAI Responses API payload."""
    base_model, suffix_effort = extract_codex_reasoning_suffix(model)
    effective_effort = reasoning_effort or suffix_effort
    if not effective_effort and thinking_level and thinking_level.lower() not in ("none", "off", ""):
        effective_effort = thinking_level.lower()

    payload: dict[str, Any] = {
        "model": base_model,
        "input": messages_to_responses_input(messages, strip_codex_ids=is_codex_backend),
        "instructions": flatten_instructions(system_prompt),
        "stream": True,
        "store": False,
    }

    norm_tools = normalize_responses_tools(tools)
    if norm_tools:
        payload["tools"] = norm_tools
        norm_tc = normalize_responses_tool_choice(tool_choice)
        if norm_tc is not None:
            payload["tool_choice"] = norm_tc

    if effective_effort:
        payload["reasoning"] = {"effort": effective_effort, "summary": "auto"}
        payload["include"] = ["reasoning.encrypted_content"]

    if prompt_cache_key:
        payload["prompt_cache_key"] = prompt_cache_key

    if isinstance(response_format, dict):
        rf_type = response_format.get("type")
        if rf_type == "json_schema" and isinstance(response_format.get("json_schema"), dict):
            js = response_format["json_schema"]
            payload["text"] = {
                "format": {
                    "type": "json_schema",
                    "name": str(js.get("name") or "response_schema")[:64],
                    "schema": strip_unicode_property_escapes(js.get("schema") or {}),
                    "strict": bool(js.get("strict", True)),
                }
            }
        elif rf_type == "json_object":
            payload["text"] = {"format": {"type": "json_object"}}

    if not is_codex_backend:
        if temperature is not None:
            payload["temperature"] = temperature
        if top_p is not None:
            payload["top_p"] = top_p
        if max_output_tokens is not None:
            payload["max_output_tokens"] = max_output_tokens

    allowed = CODEX_RESPONSES_ALLOWED_KEYS if is_codex_backend else OPENCODE_RESPONSES_ALLOWED_KEYS
    return {k: v for k, v in payload.items() if k in allowed}


def _extract_retry_seconds_from_error(err_obj: dict[str, Any]) -> Optional[float]:
    resets_in = err_obj.get("resets_in_seconds")
    if isinstance(resets_in, (int, float)) and resets_in > 0:
        return float(resets_in)
    resets_at = err_obj.get("resets_at")
    if isinstance(resets_at, (int, float)) and resets_at > 0:
        return max(1.0, float(resets_at) - time.time())
    return None


def make_responses_sse_parser(
    stream_state: dict[str, Any],
    on_delta: Optional[Callable[[str], Any]] = None,
) -> Callable[[dict[str, Any], StreamResult], bool]:
    """Build SSE event parser compatible with `streaming.streaming_request`."""
    active_calls: dict[str, dict[str, Any]] = {}

    def _raise_for_sse_error(err_payload: Any) -> None:
        err_dict = err_payload if isinstance(err_payload, dict) else {"message": str(err_payload)}
        code = str(err_dict.get("code") or err_dict.get("type") or "").lower()
        message = str(err_dict.get("message") or json.dumps(err_dict))
        combined = f"{code} {message}".lower()
        retry_after = _extract_retry_seconds_from_error(err_dict)

        if "usage_limit_reached" in combined or "rate_limit" in combined or "too_many_requests" in combined:
            raise RateLimitError(message, body=json.dumps(err_dict), retry_after=retry_after, status=429)
        if any(marker in combined for marker in _OVERLOAD_MARKERS):
            raise APIStatusError(
                status=503,
                message=message,
                body=json.dumps(err_dict),
                retry_after=retry_after,
            )
        if any(k in combined for k in ("invalid_api_key", "unauthorized", "authentication", "token_expired")):
            raise APIStatusError(status=401, message=message, body=json.dumps(err_dict), retry_after=retry_after)
        if any(k in combined for k in ("insufficient_quota", "billing", "credit", "payment_required")):
            raise APIStatusError(status=402, message=message, body=json.dumps(err_dict), retry_after=retry_after)
        if any(k in combined for k in ("not_entitled", "permission_denied", "model_entitlement", "forbidden")):
            raise APIStatusError(status=403, message=message, body=json.dumps(err_dict), retry_after=retry_after)
        if any(k in combined for k in ("model_not_found", "not_found_error", "does not exist")):
            raise APIStatusError(status=404, message=message, body=json.dumps(err_dict), retry_after=retry_after)
        if any(k in combined for k in ("invalid_request", "bad_request", "context_length_exceeded", "schema")):
            raise APIStatusError(status=400, message=message, body=json.dumps(err_dict), retry_after=retry_after)
        raise APIStatusError(
            status=500,
            message=message,
            body=json.dumps(err_dict),
            retry_after=retry_after,
        )

    def _parser(event: dict[str, Any], result: StreamResult) -> bool:
        etype = str(event.get("type") or "")

        if etype == "error":
            _raise_for_sse_error(event.get("error") or event)

        if etype == "response.failed":
            raw_resp = event.get("response")
            resp_obj = raw_resp if isinstance(raw_resp, dict) else {}
            _raise_for_sse_error(resp_obj.get("error") or event)

        if etype == "response.output_text.delta":
            delta = event.get("delta") or ""
            if isinstance(delta, str) and delta:
                result.text += delta
                if on_delta is not None:
                    on_delta(delta)
            return False

        if etype in ("response.reasoning_summary_text.delta", "response.reasoning_text.delta"):
            delta = event.get("delta") or ""
            if isinstance(delta, str) and delta:
                result.thinking_text += delta
            return False

        if etype == "response.output_item.added":
            item = event.get("item")
            if isinstance(item, dict) and item.get("type") == "function_call":
                item_id = str(item.get("id") or item.get("call_id") or "")
                if item_id:
                    active_calls[item_id] = {
                        "id": str(item.get("call_id") or item_id),
                        "name": str(item.get("name") or ""),
                        "arguments": str(item.get("arguments") or ""),
                    }
            return False

        if etype == "response.function_call_arguments.delta":
            item_id = str(event.get("item_id") or "")
            delta = str(event.get("delta") or "")
            if item_id in active_calls:
                active_calls[item_id]["arguments"] += delta
            return False

        if etype == "response.output_item.done":
            item = event.get("item")
            if isinstance(item, dict):
                itype = item.get("type")
                if itype == "function_call":
                    item_id = str(item.get("id") or item.get("call_id") or "")
                    entry = active_calls.pop(item_id, None) or {
                        "id": str(item.get("call_id") or item_id or f"call_{uuid.uuid4().hex[:12]}"),
                        "name": str(item.get("name") or ""),
                        "arguments": "",
                    }
                    if item.get("arguments"):
                        entry["arguments"] = str(item["arguments"])
                    if item.get("name"):
                        entry["name"] = str(item["name"])
                    if item.get("call_id"):
                        entry["id"] = str(item["call_id"])
                    result.tool_calls.append(entry)
                elif itype == "reasoning" and item.get("encrypted_content"):
                    stream_state.setdefault("reasoning_items", []).append(
                        {"type": "reasoning", "encrypted_content": item["encrypted_content"]}
                    )
            return False

        if etype in ("response.completed", "response.done"):
            raw_resp = event.get("response")
            resp_obj = raw_resp if isinstance(raw_resp, dict) else {}
            raw_usage = resp_obj.get("usage")
            usage = raw_usage if isinstance(raw_usage, dict) else {}
            if usage:
                input_details = usage.get("input_tokens_details") or {}
                output_details = usage.get("output_tokens_details") or {}
                result.usage = {
                    "input_tokens": int(usage.get("input_tokens") or 0),
                    "output_tokens": int(usage.get("output_tokens") or 0),
                    "cached_tokens": int(input_details.get("cached_tokens") or 0),
                    "thinking_tokens": int(output_details.get("reasoning_tokens") or 0),
                    "cost": usage.get("cost"),
                    "opencode": usage.get("opencode"),
                }
            incomplete = resp_obj.get("incomplete_details")
            if isinstance(incomplete, dict) and incomplete.get("reason") == "max_output_tokens":
                stream_state["stop_reason"] = "max_tokens"
            else:
                stream_state["stop_reason"] = "tool_use" if result.tool_calls else "end_turn"
            stream_state["completed"] = True
            return True

        return False

    return _parser


def stream_result_to_mock_response(stream_result: StreamResult, stream_state: dict[str, Any]) -> MockResponse:
    """Convert accumulated Responses SSE `StreamResult` into canonical `MockResponse`."""
    blocks: list[MockBlock] = []
    if stream_result.thinking_text:
        blocks.append(MockBlock(type="thinking", text=stream_result.thinking_text))
    if stream_result.text:
        blocks.append(MockBlock(type="text", text=stream_result.text))

    has_tools = False
    for tc in stream_result.tool_calls or []:
        if not isinstance(tc, dict):
            continue
        raw_args = tc.get("arguments", "{}")
        if isinstance(raw_args, dict):
            parsed_args = raw_args
        else:
            try:
                parsed_args = json.loads(raw_args or "{}")
            except Exception:
                parsed_args = {}
        blocks.append(
            MockBlock(
                type="tool_use",
                id=str(tc.get("id") or f"call_{uuid.uuid4().hex[:12]}"),
                name=str(tc.get("name") or ""),
                input=parsed_args if isinstance(parsed_args, dict) else {},
            )
        )
        has_tools = True

    usage = stream_result.usage or {}
    stop_reason = stream_state.get("stop_reason") or ("tool_use" if has_tools else "end_turn")
    resp = MockResponse(
        content=blocks,
        stop_reason=stop_reason,
        input_tokens=int(usage.get("input_tokens") or 0),
        output_tokens=int(usage.get("output_tokens") or 0),
        thinking_tokens=int(usage.get("thinking_tokens") or 0),
        cached_tokens=int(usage.get("cached_tokens") or 0),
    )
    reasoning_items = list(stream_state.get("reasoning_items") or [])
    if reasoning_items:
        resp.reasoning_items = reasoning_items
    return resp


async def execute_responses_request(
    *,
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    stream_config: StreamConfig,
    model_name: str,
    touch_callback: Optional[Callable[[], Any]] = None,
    on_delta: Optional[Callable[[str], Any]] = None,
) -> tuple[StreamResult, dict[str, Any]]:
    """Execute a streaming OpenAI Responses request and fail closed on incomplete SSE EOF."""
    stream_state: dict[str, Any] = {"completed": False, "stop_reason": "end_turn"}
    parser = make_responses_sse_parser(stream_state, on_delta=on_delta)
    result = await streaming_request(
        url=url,
        payload=payload,
        headers=headers,
        config=stream_config,
        parser=parser,
        model_name=model_name,
        touch_callback=touch_callback,
    )
    if not stream_state.get("completed"):
        raise IncompleteStreamError(
            f"Responses SSE stream closed before response.completed/done for {model_name}",
            partial_result=result,
        )
    return result, stream_state
