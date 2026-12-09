"""Wire message converters and prompt formatters for OpenCode OpenAI/Anthropic/Gemini dialects."""

from __future__ import annotations

import json
import secrets
from typing import Any, Optional

from monika.core.primitives.prompt_primitives import _flatten_system_prompt


def parse_json_dict(raw: Any) -> dict[str, Any]:
    """Parse dict or JSON string safely into a dictionary."""
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}
    return {}


def format_system_prompt_text(system_prompt: Any) -> str:
    """Flatten strings, (static, dynamic) tuples, or dict blocks cleanly without JSON-dumping tuples."""
    return _flatten_system_prompt(system_prompt).strip()


def format_anthropic_system_payload(system_prompt: Any) -> Any:
    """Preserve Anthropic ephemeral cache blocks for 2-tuple/list prompts, else flatten cleanly."""
    if not system_prompt:
        return None
    if isinstance(system_prompt, list) and all(isinstance(b, dict) for b in system_prompt):
        return system_prompt
    if isinstance(system_prompt, tuple):
        blocks: list[dict[str, Any]] = []
        for idx, part in enumerate(system_prompt):
            txt = _flatten_system_prompt(part).strip()
            if not txt:
                continue
            blk: dict[str, Any] = {"type": "text", "text": txt}
            if idx == 0:
                blk["cache_control"] = {"type": "ephemeral"}
            blocks.append(blk)
        return blocks or None
    return _flatten_system_prompt(system_prompt).strip() or None


def messages_to_openai_wire(messages: list[Any], system_prompt: Any) -> list[dict[str, Any]]:
    """Translate canonical message history into OpenAI Chat Completions wire messages."""
    wire_messages: list[dict[str, Any]] = []
    sys_text = format_system_prompt_text(system_prompt)
    if sys_text:
        wire_messages.append({"role": "system", "content": sys_text})

    for msg in messages:
        if not isinstance(msg, dict):
            wire_messages.append({"role": "user", "content": str(msg)})
            continue
        role = str(msg.get("role", "user")).lower()
        if role == "tool":
            wire_messages.append(
                {
                    "role": "tool",
                    "tool_call_id": str(msg.get("tool_call_id") or ""),
                    "content": str(msg.get("content", "")),
                }
            )
            continue
        content = msg.get("content", "")
        if msg.get("tool_calls"):
            copied = {k: v for k, v in msg.items() if k not in ("reasoning", "reasoning_signature")}
            if isinstance(content, list):
                text_parts = [
                    str(blk.get("text", "")) for blk in content if isinstance(blk, dict) and blk.get("type") == "text"
                ]
                copied["content"] = "\n".join(p for p in text_parts if p) or None
            wire_messages.append(copied)
        elif isinstance(content, list):
            text_parts: list[str] = []
            tool_calls_out: list[dict[str, Any]] = []
            tool_results_out: list[dict[str, Any]] = []
            for blk in content:
                if not isinstance(blk, dict):
                    text_parts.append(str(blk))
                    continue
                btype = blk.get("type")
                if btype == "text":
                    text_parts.append(str(blk.get("text", "")))
                elif btype == "tool_use":
                    tool_calls_out.append(
                        {
                            "id": str(blk.get("id", f"call_{secrets.token_hex(4)}")),
                            "type": "function",
                            "function": {
                                "name": str(blk.get("name", "")),
                                "arguments": json.dumps(blk.get("input", {})),
                            },
                        }
                    )
                elif btype == "tool_result":
                    rc = blk.get("content", "")
                    if isinstance(rc, list):
                        rc = "\n".join(str(x.get("text", x)) if isinstance(x, dict) else str(x) for x in rc)
                    tool_results_out.append(
                        {"role": "tool", "tool_call_id": str(blk.get("tool_use_id", "")), "content": str(rc)}
                    )
            if text_parts or tool_calls_out:
                item: dict[str, Any] = {"role": role, "content": "\n".join(p for p in text_parts if p) or None}
                if tool_calls_out:
                    item["tool_calls"] = tool_calls_out
                wire_messages.append(item)
            if tool_results_out:
                wire_messages.extend(tool_results_out)
        else:
            copied = dict(msg)
            copied.pop("reasoning", None)
            copied.pop("reasoning_signature", None)
            wire_messages.append(copied)
    return wire_messages


def messages_to_anthropic_wire(messages: list[Any]) -> list[dict[str, Any]]:
    """Translate canonical message history into Anthropic Messages wire messages."""
    wire_messages: list[dict[str, Any]] = []
    for msg in messages:
        if not isinstance(msg, dict):
            wire_messages.append({"role": "user", "content": str(msg)})
            continue
        role = str(msg.get("role", "user")).lower()
        if role == "system":
            continue
        if role == "tool":
            tr_block = {
                "type": "tool_result",
                "tool_use_id": str(msg.get("tool_call_id") or ""),
                "content": str(msg.get("content", "")),
            }
            if (
                wire_messages
                and wire_messages[-1].get("role") == "user"
                and isinstance(wire_messages[-1].get("content"), list)
            ):
                wire_messages[-1]["content"].append(tr_block)
            else:
                wire_messages.append({"role": "user", "content": [tr_block]})
            continue
        content = msg.get("content", "")
        if msg.get("tool_calls"):
            blocks: list[dict[str, Any]] = []
            if isinstance(content, list):
                for blk in content:
                    if isinstance(blk, dict) and blk.get("type") == "text" and blk.get("text"):
                        blocks.append({"type": "text", "text": str(blk["text"])})
            elif content:
                blocks.append({"type": "text", "text": str(content)})
            for tc in msg["tool_calls"]:
                fn = tc.get("function", {}) if isinstance(tc, dict) else {}
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": str(tc.get("id") or f"call_{secrets.token_hex(4)}"),
                        "name": str(fn.get("name", "")),
                        "input": parse_json_dict(fn.get("arguments", {})),
                    }
                )
            wire_messages.append({"role": "assistant", "content": blocks})
        elif isinstance(content, list):
            cleaned: list[dict[str, Any]] = []
            for blk in content:
                if isinstance(blk, dict):
                    b = dict(blk)
                    if b.get("type") == "thinking" and not b.get("signature"):
                        continue
                    cleaned.append(b)
                else:
                    cleaned.append({"type": "text", "text": str(blk)})
            if cleaned:
                wire_messages.append({"role": role, "content": cleaned})
        else:
            wire_messages.append({"role": role, "content": str(content)})
    return wire_messages


def messages_to_gemini_wire(messages: list[Any]) -> list[dict[str, Any]]:
    """Translate canonical message history into Gemini generateContent contents."""
    contents: list[dict[str, Any]] = []
    tool_names_by_id: dict[str, str] = {}
    for msg in messages:
        if not isinstance(msg, dict):
            contents.append({"role": "user", "parts": [{"text": str(msg)}]})
            continue
        raw_role = str(msg.get("role", "user")).lower()
        if raw_role == "system":
            continue
        if raw_role == "tool":
            call_id = str(msg.get("tool_call_id") or "")
            fn_name = str(msg.get("name") or tool_names_by_id.get(call_id) or call_id or "tool")
            part = {"functionResponse": {"name": fn_name, "response": {"result": str(msg.get("content", ""))}}}
            if contents and contents[-1].get("role") == "user":
                contents[-1]["parts"].append(part)
            else:
                contents.append({"role": "user", "parts": [part]})
            continue

        role = "model" if raw_role in ("assistant", "model") else "user"
        content = msg.get("content", "")
        parts: list[dict[str, Any]] = []
        if isinstance(content, list):
            for blk in content:
                if not isinstance(blk, dict):
                    parts.append({"text": str(blk)})
                    continue
                btype = blk.get("type")
                if btype == "text" and blk.get("text"):
                    parts.append({"text": str(blk["text"])})
                elif btype == "tool_use":
                    tname = str(blk.get("name", ""))
                    tid = str(blk.get("id", ""))
                    if tid and tname:
                        tool_names_by_id[tid] = tname
                    parts.append({"functionCall": {"name": tname, "args": blk.get("input", {})}})
                elif btype == "tool_result":
                    tid = str(blk.get("tool_use_id", ""))
                    tname = str(blk.get("name") or tool_names_by_id.get(tid) or tid or "tool")
                    rc = blk.get("content", "")
                    if isinstance(rc, list):
                        rc = "\n".join(str(x.get("text", x)) if isinstance(x, dict) else str(x) for x in rc)
                    parts.append({"functionResponse": {"name": tname, "response": {"result": str(rc)}}})
        elif content:
            parts.append({"text": str(content)})

        for tc in msg.get("tool_calls") or []:
            if not isinstance(tc, dict):
                continue
            fn = tc.get("function", {})
            tname = str(fn.get("name", ""))
            tid = str(tc.get("id", ""))
            if tid and tname:
                tool_names_by_id[tid] = tname
            parts.append({"functionCall": {"name": tname, "args": parse_json_dict(fn.get("arguments", {}))}})

        if parts:
            contents.append({"role": role, "parts": parts})
    return contents


async def generate_structured_opencode(
    provider_obj: Any,
    logger: Any,
    system_prompt: Any,
    user_message: str,
    json_schema: dict[str, Any],
    schema_name: str = "output",
    temperature: Optional[float] = None,
    task_name: str = "opencode_structured",
    **kwargs: Any,
) -> tuple[dict[str, Any], Any]:
    """Run structured JSON generation with 400 fallback and 1-shot micro-repair for OpenCode."""
    from monika.infrastructure.llm.constrained_sampling import can_use_strict_schema
    from monika.infrastructure.llm.rate_limiting.http_retry import APIStatusError
    from monika.infrastructure.providers.base_provider import extract_and_parse_json
    from monika.infrastructure.providers.openai_protocol import make_openai_strict_schema

    sys_text = provider_obj._format_system_prompt_text(system_prompt)
    schema_hint = f"\nReturn ONLY valid JSON matching schema '{schema_name}':\n{json.dumps(json_schema)}"
    eff_sys = f"{sys_text}\n{schema_hint}".strip() if sys_text else schema_hint.strip()

    if provider_obj.model_spec.supports_structured_output and provider_obj.model_spec.dialect in (
        "chat-completions",
        "responses",
        "generate-content",
    ):
        is_openai_dialect = provider_obj.model_spec.dialect in ("chat-completions", "responses")
        strict_ok = is_openai_dialect and can_use_strict_schema(json_schema)
        final_schema = make_openai_strict_schema(json_schema) if is_openai_dialect else json_schema
        response_format = {
            "type": "json_schema",
            "json_schema": {"name": schema_name, "strict": strict_ok, "schema": final_schema},
        }
        try:
            resp = await provider_obj._generate_raw(
                messages=[{"role": "user", "content": user_message}],
                system_prompt=system_prompt,
                response_format=response_format,
                temperature=temperature,
                task_name=task_name,
                **kwargs,
            )
        except APIStatusError as exc:
            if exc.status not in (400, 422):
                raise
            logger.warning(
                "[OpenCode:%s] Structured response_format rejected (%s); falling back to prompt-only JSON.",
                provider_obj.model,
                exc.status,
            )
            resp = await provider_obj._generate_raw(
                messages=[{"role": "user", "content": user_message}],
                system_prompt=eff_sys,
                temperature=temperature,
                task_name=task_name,
                **kwargs,
            )
    else:
        resp = await provider_obj._generate_raw(
            messages=[{"role": "user", "content": user_message}],
            system_prompt=eff_sys,
            temperature=temperature,
            task_name=task_name,
            **kwargs,
        )

    from monika.core.llm.upstream_banner_guard import detect_client_upstream_banner

    text = provider_obj._extract_text_from_response(resp)
    banner_err = detect_client_upstream_banner(text, provider_name="opencode")
    if banner_err is not None:
        raise banner_err
    parsed = extract_and_parse_json(text)
    if isinstance(parsed, dict) and parsed:
        return parsed, resp.usage

    repair_prompt = (
        f"Original request:\n{user_message}\n\n"
        f"Previous invalid output:\n{(text or '<empty>')[:1200]}\n\n"
        f"Validation error: output was not a valid non-empty JSON object matching schema '{schema_name}'.\n"
        f"Schema:\n{json.dumps(json_schema)}\n\n"
        "Return ONLY a syntactically valid raw JSON object (no markdown fences or commentary)."
    )
    repair_resp = await provider_obj._generate_raw(
        messages=[{"role": "user", "content": repair_prompt}],
        system_prompt=sys_text or None,
        temperature=0.0,
        task_name=f"{task_name}_repair",
        **kwargs,
    )
    repaired_text = provider_obj._extract_text_from_response(repair_resp)
    repair_banner_err = detect_client_upstream_banner(repaired_text, provider_name="opencode")
    if repair_banner_err is not None:
        raise repair_banner_err
    repaired = extract_and_parse_json(repaired_text) or {}
    return (repaired if isinstance(repaired, dict) else {}), repair_resp.usage


__all__ = [
    "format_anthropic_system_payload",
    "format_system_prompt_text",
    "generate_structured_opencode",
    "messages_to_anthropic_wire",
    "messages_to_gemini_wire",
    "messages_to_openai_wire",
    "parse_json_dict",
]
