"""Anthropic model aliases, message normalization, cache blocks, and usage extraction."""

import json
from typing import Any, Optional

ANTHROPIC_MODEL_ALIASES: dict[str, str] = {
    "opus-5.5": "claude-opus-5.5",
    "opus-5": "claude-opus-5",
    "opus-4.8": "claude-opus-4-8",
    "claude-opus-4.8": "claude-opus-4-8",
    "opus-4.7": "claude-opus-4-7",
    "claude-opus-4.7": "claude-opus-4-7",
    "opus-4.6": "claude-opus-4-6",
    "claude-opus-4.6": "claude-opus-4-6",
    "opus-4.5": "claude-opus-4-5",
    "claude-opus-4.5": "claude-opus-4-5",
    "sonnet-5.5": "claude-sonnet-5.5",
    "sonnet-5": "claude-sonnet-5",
    "sonnet-4.6": "claude-sonnet-4-6",
    "claude-sonnet-4.6": "claude-sonnet-4-6",
    "sonnet-4.5": "claude-sonnet-4-5",
    "claude-sonnet-4.5": "claude-sonnet-4-5",
    "haiku-5.5": "claude-haiku-5.5",
    "haiku-4.5": "claude-haiku-4-5-20251001",
    "claude-haiku-4.5": "claude-haiku-4-5-20251001",
    "claude-haiku-4-5": "claude-haiku-4-5-20251001",
    "fable-5.1": "claude-fable-5.1",
    "fable-5": "claude-fable-5",
}

THINKING_CAPABLE_MODELS = [
    "claude-opus-5.5",
    "claude-sonnet-5.5",
    "claude-fable-5.1",
    "claude-sonnet-5",
    "claude-opus-5",
    "claude-opus-4-8",
    "claude-opus-4-7",
    "claude-sonnet-4-6",
    "claude-opus-4-6",
    "claude-3-7-sonnet",
]

THINKING_BUDGETS = {
    "minimal": 1024,
    "low": 2048,
    "medium": 4096,
    "high": 10000,
    "xhigh": 16000,
    "extended": 16000,
    "max": 32000,
}


def _build_system_blocks(system_prompt: Any, cache_ttl: Optional[str] = None) -> list[dict]:
    """
    Accept system_prompt as:
      - list of dicts (from CacheBreakpointManager.wrap_system_tiers()), OR
      - plain str (backward compatible, cached as one block), OR
      - tuple (static_cacheable_text, dynamic_per_call_text)
    """
    if not system_prompt:
        return []
    cc: dict[str, Any] = {"type": "ephemeral"}
    if cache_ttl in ("5m", "1h") or cache_ttl:
        cc["ttl"] = cache_ttl

    if isinstance(system_prompt, list):
        out = []
        for b in system_prompt:
            if isinstance(b, dict) and b.get("text", "").strip():
                b_copy = dict(b)
                if cache_ttl and "cache_control" in b_copy:
                    b_copy["cache_control"] = dict(cc)
                out.append(b_copy)
        return out
    if isinstance(system_prompt, tuple):
        static_text, dynamic_text = system_prompt
        blocks = []
        if static_text and static_text.strip():
            blocks.append({"type": "text", "text": static_text, "cache_control": dict(cc)})
        if dynamic_text and dynamic_text.strip():
            blocks.append({"type": "text", "text": dynamic_text})
        return blocks
    if isinstance(system_prompt, str) and not system_prompt.strip():
        return []
    return [{"type": "text", "text": system_prompt, "cache_control": dict(cc)}]


def sanitize_anthropic_messages(messages: list[dict], preserve_historical_thinking: bool = True) -> list[dict]:
    """Sanitize messages for Anthropic API submission preserving signed thinking blocks."""
    last_user_idx = -1
    for i, m in enumerate(messages):
        if isinstance(m, dict) and m.get("role") == "user":
            last_user_idx = i

    sanitized: list[dict] = []
    for msg_idx, m in enumerate(messages):
        if not isinstance(m, dict):
            sanitized.append(m)
            continue
        if m.get("role") != "assistant":
            sanitized.append(dict(m))
            continue

        content = m.get("content")
        if not isinstance(content, list):
            sanitized.append(dict(m))
            continue

        new_content = []
        for block in content:
            if not isinstance(block, dict):
                new_content.append(block)
                continue

            b_type = block.get("type")
            if b_type == "thinking":
                sig = block.get("signature") or getattr(block, "signature", None)
                if msg_idx >= last_user_idx or (preserve_historical_thinking and sig):
                    new_content.append(dict(block))
            elif b_type == "redacted_thinking":
                data = block.get("data") or getattr(block, "data", None)
                if msg_idx >= last_user_idx or (preserve_historical_thinking and data):
                    new_content.append(dict(block))
            else:
                new_content.append(dict(block))

        m_copy = dict(m)
        m_copy["content"] = new_content
        sanitized.append(m_copy)

    return sanitized


def normalize_agent_messages(messages: list) -> list[dict]:
    """Convert OpenAI-style tool/assistant messages into Anthropic content-block turns."""
    normalized_messages: list[dict] = []
    for m in messages:
        if m.get("role") == "tool":
            tool_res_block = {
                "type": "tool_result",
                "tool_use_id": m.get("tool_call_id", ""),
                "content": str(m.get("content", "")),
            }
            if (
                normalized_messages
                and normalized_messages[-1].get("role") == "user"
                and isinstance(normalized_messages[-1].get("content"), list)
            ):
                normalized_messages[-1]["content"].append(tool_res_block)
            else:
                normalized_messages.append({"role": "user", "content": [tool_res_block]})
        elif m.get("tool_calls"):
            content_blocks: list[dict[str, Any]] = []
            if m.get("content"):
                content_blocks.append({"type": "text", "text": str(m["content"])})
            for tc in m["tool_calls"]:
                fn = tc.get("function", {})
                fn_name = fn.get("name", "")
                fn_args = fn.get("arguments", {})
                if isinstance(fn_args, str):
                    try:
                        fn_args = json.loads(fn_args)
                    except Exception:
                        fn_args = {}
                content_blocks.append(
                    {"type": "tool_use", "id": tc.get("id", f"toolu_{fn_name}"), "name": fn_name, "input": fn_args}
                )
            normalized_messages.append({"role": "assistant", "content": content_blocks})
        else:
            normalized_messages.append(m)
    return normalized_messages


def resolve_anthropic_tool_choice(tool_choice: Any) -> Optional[dict[str, Any]]:
    """Map generic tool_choice spec into Anthropic Messages API tool_choice structure."""
    if tool_choice is None:
        return None
    if isinstance(tool_choice, str):
        if tool_choice in ("auto", "none"):
            return {"type": tool_choice}
        if tool_choice == "required":
            return {"type": "any"}
        return {"type": "tool", "name": tool_choice}
    if isinstance(tool_choice, dict):
        if tool_choice.get("type") == "function":
            fn_name = tool_choice.get("function", {}).get("name")
            if fn_name:
                return {"type": "tool", "name": fn_name}
            return None
        return tool_choice
    return None


def extract_structured_payload(resp_obj: Any) -> Optional[dict]:
    """Extract JSON payload from Anthropic tool_use or text content blocks."""
    from monika.infrastructure.providers.base_provider import extract_and_parse_json

    text_parts: list[str] = []
    for blk in getattr(resp_obj, "content", None) or []:
        if getattr(blk, "type", None) == "tool_use":
            blk_in = getattr(blk, "input", None)
            if isinstance(blk_in, dict):
                return blk_in
            if blk_in:
                parsed_blk = extract_and_parse_json(str(blk_in))
                if isinstance(parsed_blk, dict):
                    return parsed_blk
        elif getattr(blk, "type", None) == "text" and getattr(blk, "text", None):
            text_parts.append(str(blk.text))
    if text_parts:
        parsed_txt = extract_and_parse_json("\n".join(text_parts))
        if isinstance(parsed_txt, dict):
            return parsed_txt
    return None


__all__ = [
    "ANTHROPIC_MODEL_ALIASES",
    "THINKING_BUDGETS",
    "THINKING_CAPABLE_MODELS",
    "_build_system_blocks",
    "extract_structured_payload",
    "normalize_agent_messages",
    "resolve_anthropic_tool_choice",
    "sanitize_anthropic_messages",
]
