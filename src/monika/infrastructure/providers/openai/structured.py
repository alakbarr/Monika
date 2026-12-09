"""Structured JSON schema configuration, 1-shot micro-repair, and classify_json helpers."""

from __future__ import annotations

import asyncio
import json
from typing import Any, Optional

from monika.core.llm.upstream_banner_guard import UpstreamBannerError, detect_client_upstream_banner
from monika.infrastructure.providers.openai.stream_recovery import logger, record_response_usage
from monika.infrastructure.providers.openai_protocol import _extract_message_text, make_openai_strict_schema


def _append_user_hint(messages: list[dict[str, Any]], hint: str) -> None:
    """Append structured output hint text to the trailing user message."""
    if not messages:
        return
    user_msg = messages[-1]["content"]
    if isinstance(user_msg, str):
        messages[-1]["content"] = user_msg + hint
    elif isinstance(user_msg, list):
        user_msg.append({"type": "text", "text": hint})


def configure_schema_kwargs(
    provider_obj: Any,
    provider_name: str,
    kwargs: dict[str, Any],
    response_schema: dict[str, Any],
    is_array_schema: bool,
) -> None:
    """Configure response_format, grammar extras, and prompt JSON instructions per provider backend."""
    is_groq = "groq" in provider_obj.__class__.__name__.lower() or provider_name == "groq"
    is_openrouter = (
        "openrouter" in provider_obj.__class__.__name__.lower()
        or provider_name in ("openrouter", "9router")
        or "openrouter" in str(getattr(provider_obj.client, "base_url", "")).lower()
    )
    from monika.core.config.antigravity_spec import is_antigravity_provider

    is_antigravity = is_antigravity_provider(provider_name)
    is_ollama = provider_name == "ollama" or "ollama" in provider_obj.__class__.__name__.lower()

    if is_ollama:
        from monika.infrastructure.llm.constrained_sampling import (
            ConstrainedSamplingConfig,
            can_use_strict_schema,
            resolve_grammar_for_provider,
        )

        target_schema = (
            {"type": "object", "properties": {"items": response_schema}, "required": ["items"]}
            if is_array_schema
            else response_schema
        )
        use_strict = isinstance(target_schema, dict) and can_use_strict_schema(target_schema)
        grammar = resolve_grammar_for_provider(
            ConstrainedSamplingConfig(json_schema=target_schema, strict=use_strict),
            "ollama",
        )
        if grammar and "format" in grammar:
            existing_extra = kwargs.get("extra_body")
            extra_dict = dict(existing_extra) if isinstance(existing_extra, dict) else {}
            extra_dict["format"] = grammar["format"]
            kwargs["extra_body"] = extra_dict
            kwargs["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "structured_response", "schema": grammar["format"], "strict": False},
            }
        json_hint = (
            f"\n\nReturn ONLY valid JSON matching this schema (no markdown or commentary):\n{json.dumps(target_schema)}"
        )
        _append_user_hint(kwargs["messages"], json_hint)
        return

    if is_openrouter or is_antigravity or is_groq:
        if is_openrouter or is_antigravity:
            if provider_obj.thinking_level == "none" and not is_array_schema and not is_antigravity:
                kwargs["response_format"] = {"type": "json_object"}
        elif not is_array_schema:
            kwargs["response_format"] = {"type": "json_object"}
        json_hint = (
            f"\n\nYou MUST return valid JSON conforming to this schema without commentary, preamble, or markdown wrapper. "
            f"Do NOT emit XML tags, function call tags, or tool calls (e.g. <invoke>, <tool_call>, <dots_function_call>). "
            f"Output ONLY the raw JSON object:\n{json.dumps(response_schema)}"
        )
        _append_user_hint(kwargs["messages"], json_hint)
        return

    from monika.infrastructure.llm.constrained_sampling import can_use_strict_schema
    from monika.infrastructure.providers.capabilities import get_model_capabilities

    caps = get_model_capabilities(provider_obj.model)
    supports_structured = bool(getattr(caps, "supports_structured_output", True))
    is_strict_capable = (provider_name == "openai") or supports_structured

    target_schema = (
        {"type": "object", "properties": {"items": response_schema}, "required": ["items"]}
        if is_array_schema
        else response_schema
    )
    strict_ok = is_strict_capable and (not isinstance(target_schema, dict) or can_use_strict_schema(target_schema))
    if supports_structured or provider_name == "openai":
        final_schema = make_openai_strict_schema(target_schema) if is_strict_capable else target_schema
        kwargs["response_format"] = {
            "type": "json_schema",
            "json_schema": {
                "name": "structured_response",
                "schema": final_schema,
                "strict": strict_ok,
            },
        }
    elif not is_array_schema:
        kwargs["response_format"] = {"type": "json_object"}
    if is_array_schema:
        _append_user_hint(
            kwargs["messages"], "\n\nYou MUST return a JSON object with key 'items' containing the array."
        )


def validate_parsed_json_against_schema(
    parsed: Any,
    response_schema: dict[str, Any],
    *,
    is_array_schema: bool,
) -> Optional[str]:
    """Validate parsed JSON structurally against required keys/root type and return error or None."""
    if parsed is None:
        return "Output could not be parsed as valid JSON."
    if is_array_schema:
        if isinstance(parsed, dict) and isinstance(parsed.get("items"), list):
            return None
        if isinstance(parsed, list):
            return None
        return "Expected JSON array or object with 'items' array."
    if not isinstance(parsed, dict):
        return f"Expected JSON object, got {type(parsed).__name__}."
    required = response_schema.get("required") if isinstance(response_schema, dict) else None
    if isinstance(required, list):
        missing = [str(k) for k in required if isinstance(k, str) and k not in parsed]
        if missing:
            return f"Missing required schema keys: {', '.join(missing)}"
    return None


async def validate_or_repair_structured_content(
    provider_obj: Any,
    *,
    content: str,
    response_schema: dict[str, Any],
    base_kwargs: dict[str, Any],
    is_array_schema: bool,
) -> Optional[str]:
    """Extract/validate structured JSON and run 1-shot micro-repair on malformed/incomplete output."""
    from monika.infrastructure.providers.base_provider import extract_and_parse_json

    raw_text = (content or "").strip()
    provider_name = provider_obj._get_provider_name() if hasattr(provider_obj, "_get_provider_name") else ""
    banner_err = detect_client_upstream_banner(raw_text, provider_name=provider_name)
    if banner_err is not None:
        raise banner_err
    if raw_text:
        parsed = extract_and_parse_json(raw_text)
        validation_err = provider_obj._validate_parsed_json_against_schema(
            parsed, response_schema, is_array_schema=is_array_schema
        )
        if validation_err is None:
            return raw_text if raw_text.startswith(("{", "[")) else json.dumps(parsed)
    else:
        validation_err = "Empty response when structured JSON was required."

    repair_kwargs: dict[str, Any] = {
        k: v for k, v in base_kwargs.items() if k not in ("response_format", "extra_body", "temperature")
    }
    orig_msgs = list(base_kwargs.get("messages") or [])
    repair_instruction = (
        "Your previous output failed JSON schema validation.\n"
        f"Validation Error: {validation_err}\n"
        f"Previous Output Snippet:\n{(raw_text or '<empty>')[:1200]}\n\n"
        f"Target JSON Schema:\n{json.dumps(response_schema)}\n\n"
        "Repair the output and return ONLY a syntactically valid raw JSON value matching every required key."
    )
    repair_kwargs["messages"] = orig_msgs + [
        {"role": "assistant", "content": raw_text or "{}"},
        {"role": "user", "content": repair_instruction},
    ]
    repair_kwargs["temperature"] = 0.0
    try:
        async with asyncio.timeout(60.0):
            repair_resp = await provider_obj._create_chat_completion(repair_kwargs)
        if repair_resp:
            await record_response_usage(provider_obj, repair_resp, "generate_content_repair")
        if repair_resp and getattr(repair_resp, "choices", None):
            repaired_text = _extract_message_text(repair_resp.choices[0]).strip()
            repair_banner_err = detect_client_upstream_banner(repaired_text, provider_name=provider_name)
            if repair_banner_err is not None:
                raise repair_banner_err
            repaired_parsed = extract_and_parse_json(repaired_text)
            repair_err = provider_obj._validate_parsed_json_against_schema(
                repaired_parsed, response_schema, is_array_schema=is_array_schema
            )
            if repair_err is None and repaired_parsed is not None:
                return json.dumps(repaired_parsed)
            logger.warning(
                f"[{provider_obj.model}] generate_content 1-shot micro-repair still invalid ({repair_err}): {repaired_text[:100]}"
            )
    except UpstreamBannerError:
        raise
    except Exception as repair_exc:
        logger.warning(f"[{provider_obj.model}] generate_content micro-repair failed ({repair_exc})")
    return None


async def run_classify_json(
    provider_obj: Any,
    prompt: str,
    system_prompt: Optional[str] = None,
    schema: Optional[dict[str, Any]] = None,
    temperature: Optional[float] = None,
    max_tokens: Optional[int] = None,
    **kwargs: Any,
) -> Optional[dict[str, Any]]:
    """Run JSON classification with 1 retry and XML/preamble self-correction."""
    if not provider_obj.client:
        return None

    actual_schema = schema
    actual_sys_prompt = system_prompt
    if isinstance(actual_sys_prompt, dict) and actual_schema is None:
        actual_schema = actual_sys_prompt
        actual_sys_prompt = None

    sys_prompt = (
        str(actual_sys_prompt)
        if actual_sys_prompt
        else "You are a data classification assistant. Always output valid JSON conforming to the schema requested."
    )
    effective_schema = actual_schema if actual_schema is not None else {"type": "object"}

    current_prompt = prompt
    for attempt in range(2):
        try:
            override_tokens = min(int(max_tokens or 4096) * 2, 8192) if attempt > 0 else max_tokens
            result_text = await provider_obj.generate_content(
                sys_prompt,
                current_prompt,
                response_schema=effective_schema,
                temperature=temperature,
                max_tokens=override_tokens,
                **kwargs,
            )
            if not result_text:
                if attempt == 0:
                    await asyncio.sleep(1.0)
                    continue
                logger.warning(f"[{provider_obj.model}] classify_json: generate_content returned empty/None")
                return None

            from monika.infrastructure.providers.base_provider import extract_and_parse_json

            if len(result_text) > 20000:
                parsed = await asyncio.to_thread(extract_and_parse_json, result_text)
            else:
                parsed = extract_and_parse_json(result_text)
            if parsed is not None:
                return parsed
            logger.warning(f"[{provider_obj.model}] classify_json: parse failed on text: {result_text[:250]}")
            if attempt == 0:
                await asyncio.sleep(1.0)
                is_tool_call_hallucination = any(
                    tag in result_text for tag in ("<invoke", "<dots_function_call", "<function_calls", "<tool_call")
                )
                if is_tool_call_hallucination:
                    correction_suffix = (
                        "\n\n[CRITICAL CORRECTION]: Your previous response attempted to invoke a tool via XML tags. "
                        "Tools are NOT available in this evaluation mode. Do NOT emit any tool calls, function calls, "
                        "or XML tags (<invoke>, <tool_call>, <dots_function_call>). "
                        "Evaluate strictly based on the provided context and return ONLY a valid JSON object."
                    )
                else:
                    correction_suffix = (
                        "\n\n[CRITICAL CORRECTION]: Your previous response could not be parsed as valid JSON. "
                        "Do NOT emit preamble, commentary, markdown wrappers, or XML tags. "
                        "Output ONLY a raw, syntactically valid JSON object."
                    )
                current_prompt = prompt + correction_suffix
                continue
        except Exception as exc:
            logger.warning(f"[{provider_obj.model}] classify_json exception ({type(exc).__name__}): {exc}")
            raise
    return None


__all__ = [
    "configure_schema_kwargs",
    "run_classify_json",
    "validate_or_repair_structured_content",
    "validate_parsed_json_against_schema",
]
