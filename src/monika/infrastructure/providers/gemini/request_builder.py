"""Gemini payload construction, thinkingConfig builders, and multi-turn wire conversion."""

from __future__ import annotations

import base64
from collections.abc import Sequence
import json
from typing import Any, Optional

from monika.infrastructure.providers.base_provider import _flatten_system_prompt
from monika.infrastructure.providers.gemini_protocol import _sanitize_schema_for_gemini


def is_gemma_model(model_name: Any) -> bool:
    """Return True when the resolved model identifier belongs to the Gemma family."""
    return "gemma" in str(model_name or "").strip().lower()


def should_omit_sampling_params(model_name: Any) -> bool:
    """Return True for Gemini 3.x/4.x and Gemma 4 families where custom temperature degrades reasoning."""
    resolved = str(model_name or "").strip().lower()
    if is_gemma_model(resolved):
        return True
    return any(tok in resolved for tok in ("3.", "3-", "4.", "4-", "argon", "carbon", "helium", "neon", "hydrogen"))


def _is_batch_array_schema(response_schema: Optional[dict[str, Any]]) -> bool:
    """Return True when a JSON schema represents a root array or an object wrapping an items array."""
    if not isinstance(response_schema, dict):
        return False
    if str(response_schema.get("type", "")).upper() == "ARRAY":
        return True
    props = response_schema.get("properties")
    if isinstance(props, dict):
        items_prop = props.get("items")
        if isinstance(items_prop, dict) and str(items_prop.get("type", "")).upper() == "ARRAY":
            return True
    return False


def build_thinking_config(
    provider_obj: Any,
    eff_max_tokens: Optional[int] = None,
    thinking_level_override: Optional[str] = None,
    thinking_budget_override: Optional[int] = None,
) -> Optional[dict[str, Any]]:
    """Build model-compatible Gemini thinkingConfig for 2.5 vs 3.x/4.x series (excluding Gemma)."""
    resolved = str(getattr(provider_obj, "resolved_model", None) or provider_obj.model).lower()
    if is_gemma_model(resolved):
        return None
    eff_level = thinking_level_override if thinking_level_override is not None else provider_obj.thinking_level
    is_thinking_off = str(eff_level or "none").lower() in ("none", "off")

    if not any(k in resolved for k in ("2.5", "3.", "3-", "4.", "4-", "argon", "carbon", "helium", "neon")):
        return None

    if "2.5" in resolved:
        if is_thinking_off:
            return {"thinkingBudget": 0}
        raw_budget = max(
            0,
            (thinking_budget_override if thinking_budget_override is not None else provider_obj.thinking_budget) or 0,
        )
        max_v25_budget = 24576 if "flash" in resolved else 32768
        raw_budget = min(raw_budget, max_v25_budget)
        if isinstance(eff_max_tokens, int) and eff_max_tokens > 0:
            from monika.infrastructure.llm.adaptive_thinking import clamp_thinking_budget_to_answer_room

            raw_budget = clamp_thinking_budget_to_answer_room(raw_budget, eff_max_tokens, min_answer_tokens=1024)
        return {"thinkingBudget": raw_budget}

    if "3.8" in resolved and is_thinking_off:
        return None
    if is_thinking_off:
        return {"thinkingLevel": "MINIMAL"}
    if thinking_level_override is not None:
        from monika.infrastructure.providers.gemini_protocol import resolve_gemini_thinking_level

        override_str = str(thinking_level_override).strip().lower()
        if override_str in ("minimal", "low", "medium", "high", "xhigh", "extended", "max"):
            return {"thinkingLevel": resolve_gemini_thinking_level(resolved, override_str)}
        return {"thinkingLevel": provider_obj.resolved_thinking_level}
    return {"thinkingLevel": provider_obj.resolved_thinking_level}


def resolve_recovery_max_tokens(provider_obj: Any, requested_max: Optional[int], is_v25: bool) -> int:
    """Compute bounded recovery output tokens on MAX_TOKENS truncation without exceeding model caps."""
    from monika.infrastructure.providers.capabilities import resolve_effective_max_tokens

    return resolve_effective_max_tokens(
        model_name=provider_obj.model,
        provider_name="gemini",
        requested_max_tokens=requested_max or getattr(provider_obj, "max_tokens", None) or 65536,
        thinking_budget=0 if is_v25 else None,
        thinking_level="minimal",
        settings=getattr(provider_obj, "settings", None),
    )


def _content_block_to_gemini_part(block: Any) -> Optional[dict[str, Any]]:
    """Convert a text, image (flat or nested source), or base64 image_url block to a Gemini Part."""
    b_type = block.get("type") if isinstance(block, dict) else getattr(block, "type", "text")
    if b_type == "text":
        txt = block.get("text") if isinstance(block, dict) else getattr(block, "text", "")
        return {"text": "" if txt is None else str(txt)}
    if b_type == "image":
        source = block.get("source") if isinstance(block, dict) else getattr(block, "source", None)
        if isinstance(source, dict) and source.get("data"):
            mime = str(source.get("media_type") or source.get("mime_type") or "image/jpeg")
            return {"inlineData": {"mimeType": mime, "data": str(source.get("data", ""))}}
        flat_data = block.get("data") if isinstance(block, dict) else getattr(block, "data", None)
        if flat_data:
            flat_mime = (
                block.get("mime_type") or block.get("media_type")
                if isinstance(block, dict)
                else (getattr(block, "mime_type", None) or getattr(block, "media_type", None))
            )
            return {"inlineData": {"mimeType": str(flat_mime or "image/jpeg"), "data": str(flat_data)}}
        return None
    if b_type == "image_url":
        img_data = block.get("image_url", {}) if isinstance(block, dict) else getattr(block, "image_url", {})
        url = img_data.get("url", "") if isinstance(img_data, dict) else str(img_data)
        if url.startswith("data:") and ";base64," in url:
            header, b64_data = url.split(";base64,", 1)
            mime_type = header[5:] if header.startswith("data:") else "image/jpeg"
            if b64_data:
                return {"inlineData": {"mimeType": mime_type, "data": b64_data}}
    return None


def _blocks_to_gemini_parts(blocks: Sequence[Any]) -> list[dict[str, Any]]:
    """Normalize a sequence of multimodal content blocks into Gemini REST parts (stripping unsupported keys)."""
    parts: list[dict[str, Any]] = []
    for block in blocks:
        part = _content_block_to_gemini_part(block)
        if part is not None:
            parts.append(part)
    return parts


def build_generate_payload(
    provider_obj: Any,
    prompt: str,
    system: Any,
    temperature: Optional[float],
    max_tokens: Optional[int],
    response_schema: Optional[dict[str, Any]],
    thinking_level_override: Optional[str] = None,
    blocks: Optional[Sequence[Any]] = None,
) -> tuple[dict[str, Any], int]:
    """Assemble Gemini generate / generateContent JSON payload and resolved token cap."""
    static_sys, dynamic_sys = (
        (system[0], str(system[1]).strip() if system[1] else "")
        if isinstance(system, tuple) and len(system) >= 2
        else (system, "")
    )
    flat_sys = _flatten_system_prompt(static_sys)
    resolved_model = str(getattr(provider_obj, "resolved_model", None) or provider_obj.model).lower()
    gemma_model = is_gemma_model(resolved_model)
    use_gemma_prompted_json = bool(response_schema and gemma_model)

    actual_prompt = f"{prompt}\n\n{dynamic_sys}" if dynamic_sys else prompt
    if use_gemma_prompted_json:
        compact_schema = json.dumps(_sanitize_schema_for_gemini(response_schema or {}), ensure_ascii=False)
        actual_prompt = (
            f"{actual_prompt}\n\n<json_output_format>\n"
            f"Return ONLY valid JSON matching this schema (no markdown commentary outside JSON):\n"
            f"{compact_schema}\n</json_output_format>"
        )
    user_parts: list[dict[str, Any]] = _blocks_to_gemini_parts(blocks) if blocks else []
    if actual_prompt or not user_parts:
        user_parts.append({"text": actual_prompt})
    contents = [{"role": "user", "parts": user_parts}]

    from monika.infrastructure.providers.capabilities import (
        is_max_tokens_headroom_resolved,
        resolve_effective_max_tokens,
    )

    has_explicit_max = isinstance(max_tokens, int) and not isinstance(max_tokens, bool) and max_tokens > 0
    base_self_max = getattr(provider_obj, "_base_max_tokens", None)
    req_tok = (
        max_tokens
        if max_tokens is not None
        else (
            base_self_max
            if isinstance(base_self_max, int) and not isinstance(base_self_max, bool)
            else getattr(provider_obj, "max_tokens", None)
        )
    )
    eff_thinking = thinking_level_override if thinking_level_override is not None else provider_obj.thinking_level
    eff_max_tokens = resolve_effective_max_tokens(
        model_name=provider_obj.model,
        provider_name="gemini",
        requested_max_tokens=req_tok,
        thinking_budget=getattr(provider_obj, "thinking_budget", None),
        thinking_level=eff_thinking,
        settings=getattr(provider_obj, "settings", None),
        min_answer_headroom=2048 if response_schema else 4096,
        max_tokens_includes_thinking=bool(is_max_tokens_headroom_resolved() and has_explicit_max),
    )
    if gemma_model:
        min_gemma_tok = 16384 if _is_batch_array_schema(response_schema) else 8192
        eff_max_tokens = max(eff_max_tokens, min_gemma_tok)
    eff_max_tokens = min(eff_max_tokens, 65536)
    gen_cfg: dict[str, Any] = {"maxOutputTokens": eff_max_tokens}
    if not should_omit_sampling_params(resolved_model):
        eff_temp = temperature if temperature is not None else provider_obj.default_temperature
        gen_cfg["temperature"] = eff_temp
    payload: dict[str, Any] = {
        "contents": contents,
        "generationConfig": gen_cfg,
    }
    thinking_cfg = provider_obj._build_thinking_config(
        eff_max_tokens=eff_max_tokens,
        thinking_level_override=thinking_level_override,
    )
    if thinking_cfg is not None:
        payload["generationConfig"]["thinkingConfig"] = thinking_cfg
    if flat_sys:
        payload["systemInstruction"] = {"parts": [{"text": flat_sys}]}
    if response_schema and not use_gemma_prompted_json:
        payload["generationConfig"]["responseMimeType"] = "application/json"
        payload["generationConfig"]["responseSchema"] = _sanitize_schema_for_gemini(response_schema)
    return payload, eff_max_tokens


def _parse_tool_response_payload(content_val: Any) -> Any:
    if isinstance(content_val, str):
        try:
            return json.loads(content_val)
        except Exception:
            return {"result": content_val}
    if isinstance(content_val, dict):
        return content_val
    return {"result": str(content_val)}


def _is_native_gemini_id(token_id: str) -> bool:
    return not (
        token_id.startswith("gemini_tool_fallback_") or token_id.startswith("call_") or token_id.startswith("toolu_")
    )


def _encode_thought_signature(sig: Any) -> str:
    if isinstance(sig, bytes):
        return base64.b64encode(sig).decode("utf-8")
    str_sig = str(sig).strip()
    try:
        base64.b64decode(str_sig, validate=True)
        return str_sig
    except Exception:
        return base64.b64encode(str_sig.encode("utf-8")).decode("utf-8")


def messages_to_gemini_contents(messages: list[Any], dynamic_note: str) -> list[dict[str, Any]]:
    """Convert OpenAI/Anthropic canonical messages into Gemini contents parts preserving thought signatures."""
    gemini_contents: list[dict[str, Any]] = []
    tool_id_to_name: dict[str, str] = {}

    for msg in messages:
        role = "user" if msg.get("role") in ("user", "tool") else "model"
        parts: list[dict[str, Any]] = []

        if msg.get("role") == "tool":
            tc_id = msg.get("tool_call_id")
            tname = msg.get("name") or tool_id_to_name.get(tc_id, "unknown_tool")
            parsed_content = _parse_tool_response_payload(msg.get("content", ""))
            parts.append({"functionResponse": {"name": tname, "response": {"name": tname, "content": parsed_content}}})
        elif msg.get("tool_calls"):
            for tc in msg["tool_calls"]:
                fn = tc.get("function", {})
                fn_name = fn.get("name", "")
                fn_args = fn.get("arguments", {})
                if isinstance(fn_args, str):
                    try:
                        fn_args = json.loads(fn_args)
                    except Exception:
                        fn_args = {}
                tc_id = tc.get("id")
                if tc_id:
                    tool_id_to_name[tc_id] = fn_name
                part_fc: dict[str, Any] = {"functionCall": {"name": fn_name, "args": fn_args}}
                raw_ts = tc.get("thoughtSignature") or tc.get("thought_signature")
                if not raw_ts and isinstance(tc_id, str) and tc_id and _is_native_gemini_id(tc_id):
                    raw_ts = tc_id
                if isinstance(raw_ts, str) and raw_ts:
                    part_fc["thoughtSignature"] = raw_ts
                parts.append(part_fc)
            if msg.get("content"):
                parts.insert(0, {"text": str(msg["content"])})
        else:
            raw_blocks = msg.get("content")
            blocks = (
                raw_blocks
                if isinstance(raw_blocks, list)
                else ([{"type": "text", "text": str(raw_blocks)}] if raw_blocks is not None else [])
            )
            for block in blocks:
                b_type = block.get("type") if isinstance(block, dict) else getattr(block, "type", "text")
                if b_type == "tool_result":
                    content_val = block.get("content", "") if isinstance(block, dict) else getattr(block, "content", "")
                    tool_use_id = (
                        block.get("tool_use_id") if isinstance(block, dict) else getattr(block, "tool_use_id", None)
                    )
                    tid_str = str(tool_use_id) if tool_use_id is not None else ""
                    tname = tool_id_to_name.get(tid_str, "unknown_tool") if tid_str else "unknown_tool"
                    parsed_content = _parse_tool_response_payload(content_val)
                    part_dict: dict[str, Any] = {
                        "functionResponse": {"name": tname, "response": {"name": tname, "content": parsed_content}}
                    }
                    parts.append(part_dict)
                elif b_type == "tool_use":
                    raw_name = block.get("name") if isinstance(block, dict) else getattr(block, "name", "")
                    name_val = str(raw_name) if raw_name is not None else ""
                    input_val = block.get("input") if isinstance(block, dict) else getattr(block, "input", {})
                    tool_id = block.get("id") if isinstance(block, dict) else getattr(block, "id", None)
                    if tool_id is not None and str(tool_id):
                        tool_id_to_name[str(tool_id)] = name_val
                    part_dict = {"functionCall": {"name": name_val, "args": input_val}}
                    if tool_id and _is_native_gemini_id(str(tool_id)):
                        part_dict["thoughtSignature"] = str(tool_id)
                    parts.append(part_dict)
                elif b_type in ("thinking", "thought"):
                    thinking_txt = (
                        block.get("thinking", "") if isinstance(block, dict) else getattr(block, "thinking", "")
                    ) or (block.get("text", "") if isinstance(block, dict) else getattr(block, "text", ""))
                    sig = (
                        (block.get("signature", "") if isinstance(block, dict) else getattr(block, "signature", ""))
                        or (
                            block.get("thought_signature", "")
                            if isinstance(block, dict)
                            else getattr(block, "thought_signature", "")
                        )
                        or (
                            block.get("thoughtSignature", "")
                            if isinstance(block, dict)
                            else getattr(block, "thoughtSignature", "")
                        )
                    )
                    if thinking_txt:
                        part_dict = {"text": str(thinking_txt), "thought": True}
                        if sig:
                            part_dict["thoughtSignature"] = _encode_thought_signature(sig)
                        parts.append(part_dict)
                elif b_type in ("text", "image", "image_url"):
                    converted = _content_block_to_gemini_part(block)
                    if converted is not None:
                        parts.append(converted)

        if parts:
            if gemini_contents and gemini_contents[-1].get("role") == role:
                gemini_contents[-1]["parts"].extend(parts)
            else:
                gemini_contents.append({"role": role, "parts": parts})

    if dynamic_note:
        injected = False
        for gc in reversed(gemini_contents):
            if gc.get("role") == "user":
                user_parts = list(gc.get("parts", []))
                for idx in range(len(user_parts) - 1, -1, -1):
                    part = user_parts[idx]
                    if isinstance(part, dict) and "text" in part and not part.get("thought"):
                        user_parts[idx] = dict(part, text=f"{part['text']}\n\n{dynamic_note}")
                        injected = True
                        break
                if injected:
                    gc["parts"] = user_parts
                    break
        if not injected and gemini_contents:
            if gemini_contents[-1].get("role") == "model":
                gemini_contents.append({"role": "user", "parts": [{"text": dynamic_note}]})
            else:
                gemini_contents[-1]["parts"] = list(gemini_contents[-1].get("parts", [])) + [{"text": dynamic_note}]

    if gemini_contents and gemini_contents[-1].get("role") == "model":
        gemini_contents.append({"role": "user", "parts": [{"text": "Continue."}]})

    return gemini_contents


def build_tool_agent_payload(
    provider_obj: Any,
    messages: list[Any],
    tools: list[Any],
    system_prompt: Any,
    tool_choice: Optional[Any],
    kwargs: dict[str, Any],
) -> tuple[dict[str, Any], int]:
    """Assemble Gemini generateContent / streamGenerateContent payload for multi-turn tool agent."""
    gemini_tools = []
    if tools:
        from monika.infrastructure.providers.schema_normalizer import ToolSchemaNormalizer

        gemini_tools = ToolSchemaNormalizer.to_gemini(tools)

    static_sys, dynamic_note = (
        (system_prompt[0], str(system_prompt[1]).strip() if system_prompt[1] else "")
        if isinstance(system_prompt, tuple) and len(system_prompt) >= 2
        else (system_prompt, "")
    )
    flat_sys = _flatten_system_prompt(static_sys)
    gemini_contents = messages_to_gemini_contents(messages, dynamic_note)

    req_max_tokens = kwargs.get("max_tokens")
    req_temperature = kwargs.get("temperature")
    req_thinking_level = kwargs.get("thinking_level")
    req_thinking_budget = kwargs.get("thinking_budget")

    eff_thinking_level = req_thinking_level if req_thinking_level is not None else provider_obj.thinking_level
    is_thinking_active = str(eff_thinking_level or "none").lower() not in ("none", "off")
    eff_temperature = provider_obj.default_temperature if req_temperature is None else req_temperature

    from monika.infrastructure.providers.capabilities import (
        DEFAULT_CAPABILITIES,
        get_model_capabilities,
        is_max_tokens_headroom_resolved,
        resolve_effective_max_tokens,
    )

    has_req_max = isinstance(req_max_tokens, int) and not isinstance(req_max_tokens, bool) and req_max_tokens > 0
    base_self_max = getattr(provider_obj, "_base_max_tokens", None)
    raw_req_tok = (
        req_max_tokens
        if has_req_max
        else (
            base_self_max
            if isinstance(base_self_max, int) and not isinstance(base_self_max, bool)
            else (getattr(provider_obj, "max_tokens", None) or 36000)
        )
    )
    eff_tb = (
        req_thinking_budget
        if req_thinking_budget is not None
        else (0 if not is_thinking_active else getattr(provider_obj, "thinking_budget", None))
    )
    eff_max_tokens = resolve_effective_max_tokens(
        model_name=provider_obj.model,
        provider_name="gemini",
        requested_max_tokens=raw_req_tok,
        thinking_budget=eff_tb,
        thinking_level=eff_thinking_level,
        settings=getattr(provider_obj, "settings", None),
        max_tokens_includes_thinking=bool(is_max_tokens_headroom_resolved() and has_req_max),
    )
    gem_caps = get_model_capabilities(provider_obj.model)
    model_cap = (
        min(gem_caps.max_output_tokens, 65536)
        if gem_caps is not DEFAULT_CAPABILITIES and gem_caps.max_output_tokens
        else 65536
    )
    resolved_model = str(getattr(provider_obj, "resolved_model", None) or provider_obj.model).lower()
    if is_gemma_model(resolved_model):
        eff_max_tokens = max(eff_max_tokens, 8192)
    eff_max_tokens = min(eff_max_tokens, model_cap)

    gen_cfg: dict[str, Any] = {"maxOutputTokens": eff_max_tokens}
    if not should_omit_sampling_params(resolved_model):
        gen_cfg["temperature"] = eff_temperature
    payload: dict[str, Any] = {
        "contents": gemini_contents,
        "generationConfig": gen_cfg,
    }
    thinking_cfg = provider_obj._build_thinking_config(
        eff_max_tokens=eff_max_tokens,
        thinking_level_override=req_thinking_level,
        thinking_budget_override=req_thinking_budget,
    )
    if thinking_cfg is not None:
        payload["generationConfig"]["thinkingConfig"] = thinking_cfg
    if flat_sys:
        from monika.infrastructure.llm.cache_breakpoint_manager import CacheBreakpointManager

        anchored_sys = CacheBreakpointManager.pad_system_prompt_to_threshold(
            flat_sys,
            model_name=provider_obj.model,
            provider_name="gemini",
            task_role=getattr(provider_obj, "task_role", None),
            settings=getattr(provider_obj, "settings", None),
        )
        payload["systemInstruction"] = {"parts": [{"text": anchored_sys}]}
    if gemini_tools:
        payload["tools"] = gemini_tools
        if tool_choice is not None:
            fn_name = None
            if isinstance(tool_choice, str):
                if tool_choice not in ("auto", "none", "required"):
                    fn_name = tool_choice
            elif isinstance(tool_choice, dict) and tool_choice.get("type") == "function":
                fn_name = tool_choice.get("function", {}).get("name")
            if fn_name:
                payload["toolConfig"] = {"functionCallingConfig": {"mode": "ANY", "allowedFunctionNames": [fn_name]}}
            elif tool_choice == "required":
                payload["toolConfig"] = {"functionCallingConfig": {"mode": "ANY"}}
            elif tool_choice == "none":
                payload["toolConfig"] = {"functionCallingConfig": {"mode": "NONE"}}
    return payload, eff_max_tokens


__all__ = [
    "build_generate_payload",
    "build_thinking_config",
    "build_tool_agent_payload",
    "is_gemma_model",
    "messages_to_gemini_contents",
    "resolve_recovery_max_tokens",
    "should_omit_sampling_params",
]
