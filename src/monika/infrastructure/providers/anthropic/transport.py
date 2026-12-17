"""Anthropic SDK stream consumption and structured JSON-schema diagnostic retry."""

import asyncio
import logging
import time
from typing import Any, Callable, Optional

from anthropic import (
    APIConnectionError as AnthropicAPIConnectionError,
)
from anthropic import (
    APIStatusError as AnthropicAPIStatusError,
)
from anthropic import (
    APITimeoutError as AnthropicAPITimeoutError,
)
from anthropic import (
    RateLimitError as AnthropicRateLimitError,
)

from monika.core.primitives.liveness_context import advance_active_turn_generation
from monika.infrastructure.llm.rate_limiting.streaming import (
    StreamConfig,
    StreamSafetyTimeoutError,
    StreamTimeoutError,
)
from monika.infrastructure.providers.anthropic.message_builder import (
    _build_system_blocks,
    extract_structured_payload,
)

logger = logging.getLogger("TradingAgent.LLM")


async def consume_anthropic_stream(
    client: Any,
    model: str,
    create_kwargs: dict,
    config: StreamConfig,
    *,
    provider_obj: Any = None,
) -> Any:
    """Consume Anthropic async message stream with idle and safety timeout enforcement."""
    if not client:
        raise RuntimeError("Anthropic API client not initialized")

    start_time = time.monotonic()
    last_event_time = start_time
    is_first_chunk = True
    chunks_received = 0

    async with client.messages.stream(**create_kwargs) as stream:
        stream_iter = stream.__aiter__()
        while True:
            effective_timeout = config.first_chunk_timeout if is_first_chunk else config.idle_timeout
            try:
                await asyncio.wait_for(stream_iter.__anext__(), timeout=effective_timeout)
            except StopAsyncIteration:
                break
            except asyncio.TimeoutError as exc:
                now = time.monotonic()
                timeout_type = "first chunk" if is_first_chunk else "idle"
                raise StreamTimeoutError(
                    f"Anthropic streaming {timeout_type} timeout ({effective_timeout:.0f}s) "
                    f"for {model} after {chunks_received} events",
                    idle_seconds=now - last_event_time,
                    chunks_received=chunks_received,
                ) from exc

            now = time.monotonic()
            if (now - start_time) > config.safety_timeout:
                raise StreamSafetyTimeoutError(
                    f"Anthropic stream safety timeout {config.safety_timeout:.0f}s exceeded for {model}",
                    idle_seconds=now - last_event_time,
                    chunks_received=chunks_received,
                )

            last_event_time = now
            chunks_received += 1
            is_first_chunk = False
            advance_active_turn_generation(provider_obj, 1)

        return await stream.get_final_message()


async def classify_structured_schema(
    provider: Any,
    prompt: str,
    system_prompt: Optional[str],
    schema: dict,
    eff_temp: float,
    eff_tokens: int,
    dispatch_fn: Callable[[dict], Any],
    **kwargs: Any,
) -> Optional[dict]:
    """Execute structured tool-use classification with schema repair retry."""
    tool_def = {
        "name": "emit_structured_response",
        "description": "Emit the final structured JSON response conforming exactly to the schema.",
        "input_schema": schema,
    }
    use_thinking = bool(
        provider.thinking_level and str(provider.thinking_level).lower() != "none" and provider._is_thinking_capable()
    )

    from monika.infrastructure.llm.cache_breakpoint_manager import CacheBreakpointManager

    cbm = CacheBreakpointManager()
    sys_blocks, cached_tools = cbm.wrap_classify_json(system_prompt, tool_def, pad_to_cache_threshold=True)
    if not sys_blocks:
        sys_blocks = _build_system_blocks(system_prompt)
    if not cached_tools:
        cached_tools = [tool_def]

    create_kwargs: dict[str, Any] = {
        "model": provider.model,
        "system": sys_blocks,
        "tools": cached_tools,
        "messages": [{"role": "user", "content": prompt}],
    }
    telegraphic_directive = (
        "\n\n[TELEGRAPHIC THINKING PROTOCOL]: Think strictly in dense analytical bullet points. "
        "Verify math, test thesis against ATR/ADR boundaries, and conclude immediately. "
        "Zero conversational intros, retrospective meta-commentary, or rambling. "
        "After you finish reasoning, you MUST call the `emit_structured_response` tool exactly once with your final answer. "
        "Do not respond with plain text."
    )
    is_haiku = "haiku" in provider.model.lower()
    output_headroom = 4096 if is_haiku else 8192
    model_ceiling = 8192 if is_haiku else 64000
    if use_thinking:
        budget = getattr(provider, "thinking_budget", None) or provider.THINKING_BUDGETS.get(
            provider.thinking_level, 4096
        )
        create_kwargs["max_tokens"] = min(max(eff_tokens, budget + output_headroom), model_ceiling)
        if not kwargs.get("adaptive_only", False):
            create_kwargs["thinking"] = {"type": "enabled", "budget_tokens": budget}
        from monika.infrastructure.providers.capabilities import map_effort_for_model

        eff_out = map_effort_for_model(
            str(provider.thinking_level), model_name=provider.model, provider_name="anthropic"
        )
        if eff_out:
            create_kwargs["output_config"] = {"effort": eff_out}
        create_kwargs["temperature"] = 1.0
        create_kwargs["tool_choice"] = {"type": "auto"}
        create_kwargs["messages"][0]["content"] = prompt + telegraphic_directive
    else:
        create_kwargs["max_tokens"] = min(eff_tokens, model_ceiling)
        create_kwargs["temperature"] = eff_temp
        create_kwargs["tool_choice"] = {"type": "tool", "name": "emit_structured_response"}

    try:
        response = await dispatch_fn(create_kwargs)
    except (
        StreamTimeoutError,
        StreamSafetyTimeoutError,
        AnthropicAPITimeoutError,
        AnthropicAPIConnectionError,
        AnthropicRateLimitError,
        AnthropicAPIStatusError,
    ) as e:
        logger.warning(f"Anthropic classify_json error on {provider.model}: {e}")
        raise

    if not response:
        return None

    if hasattr(response, "usage") and response.usage:
        from monika.core.analytics.pricing import CanonicalUsage

        canonical = CanonicalUsage.from_anthropic(response.usage)
        outp_details = getattr(response.usage, "output_tokens_details", None)
        thinking = getattr(outp_details, "thinking_tokens", 0) or 0 if outp_details else 0
        inp = canonical.input_tokens + canonical.cache_read_tokens + canonical.cache_creation_tokens
        await provider._save_token_usage(
            provider.model,
            "classify_json_structured",
            inp,
            canonical.output_tokens,
            cached_tokens=canonical.cache_read_tokens,
            cache_creation_tokens=canonical.cache_creation_tokens,
            thinking_tokens=thinking,
        )

    req_keys = [str(k) for k in (schema.get("required") or []) if isinstance(k, str)]
    parsed = extract_structured_payload(response)
    missing_keys = [k for k in req_keys if not isinstance(parsed, dict) or k not in parsed or parsed.get(k) is None]
    if isinstance(parsed, dict) and not missing_keys:
        return parsed

    diag = (
        f"missing required keys {missing_keys}"
        if isinstance(parsed, dict) and missing_keys
        else "missing tool_use or invalid JSON"
    )
    logger.warning(
        f"[{provider.model}] classify_json structured validation failed ({diag}); retrying once with forced tool_choice."
    )
    repair_prompt = (
        f"{prompt}\n\n[SELF-CORRECTION REQUIRED]: Your previous response failed schema validation ({diag}). "
        f"Call `emit_structured_response` once with a valid JSON object containing every required field."
    )
    retry_kwargs = {
        "model": provider.model,
        "max_tokens": min(eff_tokens, model_ceiling),
        "temperature": eff_temp,
        "system": _build_system_blocks(system_prompt),
        "tools": cached_tools if not use_thinking else [tool_def],
        "tool_choice": {"type": "tool", "name": "emit_structured_response"},
        "messages": [{"role": "user", "content": repair_prompt}],
    }
    try:
        retry_response = await dispatch_fn(retry_kwargs)
        repaired = extract_structured_payload(retry_response)
        if isinstance(repaired, dict):
            return repaired
    except (
        StreamTimeoutError,
        StreamSafetyTimeoutError,
        AnthropicAPITimeoutError,
        AnthropicAPIConnectionError,
        AnthropicRateLimitError,
        AnthropicAPIStatusError,
    ):
        raise
    except Exception as re_err:
        logger.warning(f"Anthropic classify_json diagnostic retry failed with {provider.model}: {re_err}")
    return parsed if isinstance(parsed, dict) else None


__all__ = ["classify_structured_schema", "consume_anthropic_stream"]
