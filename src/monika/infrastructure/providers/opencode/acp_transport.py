"""High-level ACP transport dispatcher bridging OpenCodeProvider to OpenCodeACPWorker."""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Optional

from monika.infrastructure.providers.base_provider import MockBlock, MockResponse
from monika.infrastructure.providers.circuit_breaker import HOT_PATH_ROLES
from monika.infrastructure.providers.opencode.openai_transports import record_and_finalize_response
from monika.infrastructure.providers.opencode.wire_formatters import format_system_prompt_text

logger = logging.getLogger("TradingAgent.Providers.OpenCode.ACPTransport")

_HOT_PATH_WARN_LATENCY_MS = 10_000


def _augment_system_for_response_format(system_prompt: Any, response_format: Optional[dict[str, Any]]) -> Any:
    """Embed structured JSON schema instructions into system prompt for ACP turns."""
    if not isinstance(response_format, dict):
        return system_prompt
    rf_type = response_format.get("type")
    if rf_type == "json_schema" and isinstance(response_format.get("json_schema"), dict):
        js = response_format["json_schema"]
        schema_name = str(js.get("name") or "output")
        schema_body = json.dumps(js.get("schema", {}))
        hint = (
            f"Return ONLY a single valid JSON object matching schema '{schema_name}' "
            f"(no markdown fences, no commentary):\n{schema_body}"
        )
    elif rf_type == "json_object":
        hint = "Return ONLY a single valid JSON object (no markdown fences, no commentary)."
    else:
        return system_prompt

    base_text = format_system_prompt_text(system_prompt)
    return f"{base_text}\n\n{hint}".strip() if base_text else hint


def _is_tool_choice_none(tool_choice: Any) -> bool:
    if isinstance(tool_choice, str):
        return tool_choice.strip().lower() == "none"
    if isinstance(tool_choice, dict):
        return str(tool_choice.get("type", "")).strip().lower() == "none"
    return False


async def dispatch_acp(
    provider_obj: Any,
    *,
    messages: list[Any],
    system_prompt: Any = None,
    tools: Optional[list[Any]] = None,
    tool_choice: Any = None,
    response_format: Optional[dict[str, Any]] = None,
    temperature: Optional[float] = None,
    max_tokens: Optional[int] = None,
    thinking_level: Optional[str] = None,
    on_delta: Optional[Any] = None,
    task_name: str = "opencode_acp",
) -> MockResponse:
    """Execute an OpenCode turn over the local isolated ACP worker (keyless Free Tier or signed CLI)."""
    del temperature, max_tokens
    eff_sys = _augment_system_for_response_format(system_prompt, response_format)
    effective_tools = None if _is_tool_choice_none(tool_choice) else tools
    eff_thinking = thinking_level if thinking_level is not None else provider_obj.thinking_level
    effort = provider_obj._clamp_reasoning_effort(eff_thinking)

    worker = provider_obj._get_acp_worker()
    start_ts = time.monotonic()
    turn = await worker.execute_turn(
        wire_model=provider_obj.model,
        messages=messages,
        system_prompt=eff_sys,
        tools=effective_tools,
        effort=effort,
        stream_config=provider_obj._build_stream_config(),
        on_delta=on_delta,
        touch_callback=provider_obj._touch_watchdog,
    )

    latency_ms = int((time.monotonic() - start_ts) * 1000)
    role_name = getattr(provider_obj, "role", None)
    if role_name in HOT_PATH_ROLES and latency_ms > _HOT_PATH_WARN_LATENCY_MS:
        logger.warning(
            "[OpenCode ACP:%s] Hot-path role '%s' took %dms (>%dms).",
            provider_obj.model,
            role_name,
            latency_ms,
            _HOT_PATH_WARN_LATENCY_MS,
        )

    blocks: list[MockBlock] = []
    if turn.thinking:
        blocks.append(MockBlock(type="thinking", thinking=turn.thinking, text=turn.thinking))
    if turn.text:
        blocks.append(MockBlock(type="text", text=turn.text))
    blocks.extend(turn.tool_calls)

    if turn.tool_calls:
        stop_reason = "tool_use"
    elif turn.stop_reason in ("max_tokens", "length"):
        stop_reason = "max_tokens"
    else:
        stop_reason = "end_turn"

    is_free_turn = provider_obj.model_spec.is_free and turn.cost_usd == 0.0
    billing_source = "free" if is_free_turn else ("balance" if turn.cost_usd > 0.0 else "")
    raw_cost = 0.0 if is_free_turn else (turn.cost_usd if turn.cost_usd > 0.0 else None)
    cost_source_override = "opencode_acp_free" if is_free_turn else None

    return await record_and_finalize_response(
        provider_obj,
        blocks,
        stop_reason,
        turn.input_tokens,
        turn.output_tokens,
        turn.cached_tokens,
        raw_cost,
        billing_source,
        task_name,
        start_ts,
        input_is_uncached=True,
        thinking_tokens=turn.thinking_tokens,
        cost_source_override=cost_source_override,
    )


__all__ = ["dispatch_acp"]
