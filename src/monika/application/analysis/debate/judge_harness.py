"""Shared two-phase dialectical judge execution helper.

Runs Phase 1 active tool-based verification via ``UnifiedAgentLoop`` when agentic
mode and verification tools are available, extracts JSON cleanly with
``extract_and_parse_json``, and falls back seamlessly to Phase 2 schema-forced
extraction (preserving any Phase 1 verified observations).
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from typing import Any, Dict, List, Optional, Sequence, Tuple

from monika.core.container import invoke_runtime_hook
from monika.domain.ports.runtime_ports import extract_and_parse_json

logger = logging.getLogger("TradingAgent.JudgeHarness")


def _resolve_unified_agent_loop() -> Any:
    override = globals().get("UnifiedAgentLoop")
    return override if override is not None else invoke_runtime_hook("get_unified_agent_loop_cls")


def __getattr__(name: str) -> Any:
    if name == "UnifiedAgentLoop":
        return invoke_runtime_hook("get_unified_agent_loop_cls")
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


async def execute_two_phase_judge(
    *,
    client: Any,
    system_prompt: str,
    user_prompt: str,
    agentic_prompt: str,
    schema: Dict[str, Any],
    required_keys: Sequence[str],
    stage_name: str,
    task_role: str = "debate_judge",
    domain_profile: str = "trading",
    is_agentic: bool = False,
    tool_executor: Optional[Any] = None,
    tools: Optional[List[Dict[str, Any]]] = None,
    settings: Optional[Dict[str, Any]] = None,
    max_tool_turns: int = 5,
    max_tokens: Optional[int] = None,
    max_attempts: int = 1,
    required_methods_for_loop: Tuple[str, ...] = ("run_tool_agent", "generate_with_tools"),
    log_prefix: str = "[Judge]",
) -> Optional[Dict[str, Any]]:
    """Execute tool-grounded verification followed by schema-forced JSON extraction."""
    UnifiedAgentLoop = _resolve_unified_agent_loop()
    loop_notes = ""
    has_unified = any(
        UnifiedAgentLoop._get_real_client_method(client, m) is not None for m in required_methods_for_loop
    )

    if is_agentic and tool_executor is not None and tools and has_unified:
        try:
            harness = UnifiedAgentLoop(
                llm_client=client,
                tool_executor=tool_executor,
                settings=settings if isinstance(settings, dict) else {},
                max_tool_turns=max_tool_turns,
                domain_profile=domain_profile,
                task_role=task_role,
                guard_context={
                    "allow_broker_write": False,
                    "task_role": task_role,
                    "domain_profile": domain_profile,
                },
            )
            DynamicToolLoader = invoke_runtime_hook("get_dynamic_tool_loader_cls")

            prepared_tools = DynamicToolLoader.ensure_deferred_dispatch_tool_if_caching(
                list(tools),
                client,
                settings if isinstance(settings, dict) else {},
            )
            loop_res = await harness.run_loop(
                session=None,
                system_prompt=system_prompt,
                messages=[{"role": "user", "content": agentic_prompt}],
                tools=prepared_tools,
                stage_name=stage_name,
            )
            content = str(loop_res.get("final_text") or "").strip()
            if content:
                cand = extract_and_parse_json(content)
                if isinstance(cand, dict) and all(k in cand for k in required_keys):
                    return cand
                loop_notes = content[:2500]
        except Exception as ag_err:
            logger.debug(f"{log_prefix} Agentic fact-checking turn fallback: {ag_err}")

    extraction_prompt = (
        user_prompt if not loop_notes else f"{user_prompt}\n\n[VERIFIED TOOL OBSERVATIONS / DRAFT NOTES]:\n{loop_notes}"
    )
    attempts = max(1, int(max_attempts))

    for attempt in range(attempts):
        try:
            parsed: Optional[Dict[str, Any]] = None
            classify_fn = getattr(client, "classify_json", None)
            generate_fn = getattr(client, "generate_content", None)
            if callable(classify_fn):
                classify_kwargs: Dict[str, Any] = {
                    "system_prompt": system_prompt,
                    "schema": schema,
                    "task_role": task_role,
                }
                if max_tokens is not None:
                    classify_kwargs["max_tokens"] = max_tokens
                raw_res = classify_fn(extraction_prompt, **classify_kwargs)
                raw = await raw_res if inspect.isawaitable(raw_res) else raw_res
                if isinstance(raw, dict):
                    parsed = raw
                elif isinstance(raw, str):
                    parsed = extract_and_parse_json(raw)
            elif callable(generate_fn):
                gen_kwargs: Dict[str, Any] = {
                    "system_prompt": system_prompt,
                    "user_message": extraction_prompt,
                    "response_schema": schema,
                    "task_role": task_role,
                }
                if max_tokens is not None:
                    gen_kwargs["max_tokens"] = max_tokens
                resp_res = generate_fn(**gen_kwargs)
                resp = await resp_res if inspect.isawaitable(resp_res) else resp_res
                if isinstance(resp, dict):
                    parsed = resp
                elif isinstance(resp, str) and resp.strip():
                    parsed = extract_and_parse_json(resp)
            if isinstance(parsed, dict) and parsed:
                return parsed
        except Exception as err:
            if attempt < attempts - 1:
                logger.warning(f"{log_prefix} Call failed (attempt {attempt + 1}/{attempts}: {err}). Retrying...")
                await asyncio.sleep(0.5 * (attempt + 1))
            else:
                logger.error(f"{log_prefix} Retry exhausted (attempt {attempt + 1}/{attempts}): {err}")
    return None
