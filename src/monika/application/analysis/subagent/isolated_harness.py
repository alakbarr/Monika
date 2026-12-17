"""
Lightweight Async Subagent Isolation.

Each specialist gets a dedicated AgentHarness instance with:
- Own message history (zero context bleed)
- Own compaction engine state
- Timeout watchdog with clean cancellation
- Structured output contract (only final result reaches parent)
- KV cache sharing via completed turn prefix forking
"""

import asyncio
import contextvars
import copy
import json
import logging
import re
from typing import Any, Dict, List, Optional, Set, Tuple

_subagent_depth: contextvars.ContextVar[int] = contextvars.ContextVar("_subagent_depth", default=0)

from monika.core.container import (
    ContainerSingletonMeta,
    clear_container_singleton,
    resolve_container_singleton,
)
from monika.application.agent.harness.subagent_coordinator import (
    MAX_CONCURRENT_LLM_CALLS,
    MAX_SUBAGENT_DEPTH,
    SubagentCoordinator,
)

logger = logging.getLogger("TradingAgent.IsolatedSubagent")

DEFAULT_TIMEOUT = 600  # 10 minutes per specialist
HEARTBEAT_INTERVAL = 30  # Check liveness every 30s

MAX_TOTAL_CONCURRENT_AGENTS: int = MAX_CONCURRENT_LLM_CALLS


class TreeBudgetTracker(metaclass=ContainerSingletonMeta):
    """Tracks tree-wide concurrent subagent allocations via SubagentCoordinator."""

    _singleton_key = "singleton:tree_budget_tracker"

    def __init__(self, max_concurrent: int = MAX_TOTAL_CONCURRENT_AGENTS) -> None:
        self.max_concurrent = max_concurrent
        self.coordinator = SubagentCoordinator(
            max_concurrent_llm_calls=max_concurrent,
            max_depth=MAX_SUBAGENT_DEPTH,
        )

    @classmethod
    def get_instance(cls) -> TreeBudgetTracker:
        return resolve_container_singleton(cls._singleton_key, cls)

    @classmethod
    def reset(cls) -> None:
        clear_container_singleton(cls._singleton_key)

    @property
    def semaphore(self) -> asyncio.Semaphore:
        return self.coordinator.semaphore


def extract_completed_turn_prefix(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Returns a deep copy of messages up to the last complete turn boundary
    where all assistant tool_use / tool_calls have matching tool results.
    """
    if not messages:
        return []

    best_idx = 0
    for cut_idx in range(len(messages), 0, -1):
        candidate = messages[:cut_idx]
        called_ids: Set[str] = set()
        answered_ids: Set[str] = set()

        for m in candidate:
            role = m.get("role")
            if role in ("assistant", "model"):
                for tc in m.get("tool_calls", []):
                    if isinstance(tc, dict) and tc.get("id"):
                        called_ids.add(str(tc["id"]))
                content = m.get("content")
                if isinstance(content, list):
                    for b in content:
                        if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("id"):
                            called_ids.add(str(b["id"]))
            elif role == "tool" and m.get("tool_call_id"):
                answered_ids.add(str(m["tool_call_id"]))
            elif role == "user" and isinstance(m.get("content"), list):
                for b in m["content"]:
                    if isinstance(b, dict) and b.get("type") == "tool_result" and b.get("tool_use_id"):
                        answered_ids.add(str(b["tool_use_id"]))

        # If all called tools within the candidate slice are answered, it's a complete turn boundary
        if called_ids <= answered_ids:
            best_idx = cut_idx
            break

    if best_idx == 0:
        return []

    return [copy.deepcopy(m) for m in messages[:best_idx]]


def _extract_and_validate(
    text: str, schema: dict, jsonschema_module: Any = None
) -> Tuple[Optional[dict], Optional[str]]:
    """Extract JSON from text and validate against schema."""
    cleaned = text.strip()
    match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.DOTALL)
    if match:
        cleaned = match.group(1).strip()

    try:
        data = json.loads(cleaned)
    except Exception:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            try:
                data = json.loads(text[start : end + 1])
            except Exception as je:
                return None, f"JSON parse error: {je}"
        else:
            return None, "No valid JSON object found in response"

    if not isinstance(data, dict):
        return None, "Output is not a JSON dictionary"

    if jsonschema_module:
        try:
            jsonschema_module.validate(instance=data, schema=schema)
        except Exception as ve:
            return None, getattr(ve, "message", str(ve))
    else:
        req = schema.get("required", [])
        missing = [r for r in req if r not in data]
        if missing:
            return None, f"Missing required properties: {missing}"

    return data, None


class IsolatedSubagentRunner:
    """Run analysis subagents with dedicated harness instances."""

    def __init__(
        self,
        settings: Optional[dict] = None,
        coordinator: Optional[SubagentCoordinator] = None,
    ):
        self.settings = settings or {}
        self.coordinator = coordinator or TreeBudgetTracker.get_instance().coordinator

    async def run_isolated(
        self,
        role_name: str,
        llm_client: Any,
        system_prompt: str,
        messages: List[dict],
        tools: List[dict],
        stage_name: str = "isolated",
        timeout: int = DEFAULT_TIMEOUT,
        session: Any = None,
        output_schema: Optional[Dict[str, Any]] = None,
        fork_parent_context: bool = False,
        parent_messages: Optional[List[Dict[str, Any]]] = None,
        keep_tool_schema_invariant: bool = True,
        **kwargs,
    ) -> Dict[str, Any]:
        """
        Spawn a subagent with dedicated AgentHarness instance.

        Returns only the final structured result — intermediate tool calls,
        reasoning, and errors stay isolated within the subagent's context.
        """
        effective_max_depth = min(
            MAX_SUBAGENT_DEPTH,
            int(getattr(self.coordinator, "max_depth", MAX_SUBAGENT_DEPTH) or MAX_SUBAGENT_DEPTH),
        )
        current_depth = _subagent_depth.get()
        if current_depth >= effective_max_depth:
            logger.warning(
                f"[IsolatedSubagent:{role_name}] Maximum subagent delegation depth ({effective_max_depth}) reached. Rejecting spawn."
            )
            return {
                "success": False,
                "error": f"Maximum subagent delegation depth ({effective_max_depth}) reached.",
                "final_text": "",
                "tool_calls_made": 0,
                "turns": 0,
            }

        depth_token = _subagent_depth.set(current_depth + 1)

        from monika.core.security.tool_classification import is_broker_write_tool

        # Preserve exact tool schemas by default to share KV cache prefix with parent orchestrator;
        # always enforce runtime allow_broker_write=False fail-closed.
        if keep_tool_schema_invariant or fork_parent_context:
            isolated_tools = list(tools)
        else:
            isolated_tools = [
                t
                for t in tools
                if (t.get("name") if isinstance(t, dict) else getattr(t, "name", "")) != "delegate_specialist_analysis"
                and not is_broker_write_tool(str(t.get("name") if isinstance(t, dict) else getattr(t, "name", "")))
            ]

        # Context forking: share 100% of parent's (system_prompt, tools, messages_prefix) KV cache
        if fork_parent_context and parent_messages:
            prefix = extract_completed_turn_prefix(parent_messages)
            subagent_prompt = ""
            for m in messages:
                if m.get("role") == "user":
                    c = m.get("content", "")
                    if isinstance(c, str):
                        subagent_prompt = c
                    elif isinstance(c, list):
                        texts = [b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text"]
                        subagent_prompt = "\n".join(texts)
            tail_msg = {
                "role": "user",
                "content": f"<subagent_delegation>\nRole: {role_name}\nTask: {subagent_prompt}\n</subagent_delegation>",
            }
            active_messages = prefix + [tail_msg]
        else:
            active_messages = copy.deepcopy(messages)

        from monika.core.container import invoke_runtime_hook

        UnifiedAgentLoop = invoke_runtime_hook("get_unified_agent_loop_cls")

        merged_guard_context = dict(kwargs.pop("guard_context", {}) or {})
        merged_guard_context["allow_broker_write"] = False
        merged_guard_context.setdefault("autonomy_mode", "autonomous_workspace")
        isolated_harness = UnifiedAgentLoop(
            llm_client=llm_client,
            settings=self.settings,
            domain_profile=kwargs.pop("domain_profile", "subagent"),
            task_role=role_name,
            guard_context=merged_guard_context,
        )

        async def _heartbeat():
            try:
                while True:
                    await asyncio.sleep(HEARTBEAT_INTERVAL)
                    logger.debug(f"[IsolatedSubagent:{role_name}] Heartbeat: subagent execution active.")
            except asyncio.CancelledError:
                raise

        hb_task = asyncio.create_task(_heartbeat())
        parent_session_id = str(getattr(session, "session_id", None) or kwargs.get("parent_session_id") or "default")
        run_id = self.coordinator.record_run_start(
            parent_session_id=parent_session_id,
            role_name=role_name,
            depth=current_depth + 1,
        )

        DynamicToolLoader = invoke_runtime_hook("get_dynamic_tool_loader_cls")

        prepared_isolated_tools = DynamicToolLoader.ensure_deferred_dispatch_tool_if_caching(
            list(isolated_tools),
            llm_client,
            self.settings,
        )

        async def _run_child_with_slot() -> Dict[str, Any]:
            async with self.coordinator.llm_slot():
                raw_result = await asyncio.wait_for(
                    isolated_harness.run_agent_from_messages(
                        session=session,
                        system_prompt=system_prompt,
                        messages=active_messages,
                        tools=prepared_isolated_tools,
                        stage_name=f"{stage_name}_{role_name}",
                        guard_context=merged_guard_context,
                        **kwargs,
                    ),
                    timeout=timeout,
                )
                child_res: Dict[str, Any] = dict(raw_result)
                child_res["run_id"] = run_id

                # Output Schema Validation & 1-Turn Auto-Correction Contract
                if output_schema and child_res.get("success") and child_res.get("final_text"):
                    try:
                        import jsonschema
                    except ImportError:
                        jsonschema = None

                    parsed, err = _extract_and_validate(child_res["final_text"], output_schema, jsonschema)
                    if err:
                        logger.warning(
                            f"[IsolatedSubagent:{role_name}] Output failed schema validation: {err}. "
                            f"Attempting 1-turn auto-correction..."
                        )
                        correction_nudge = (
                            f"CRITICAL SCHEMA VALIDATION ERROR: Output failed schema contract validation.\n"
                            f"Error: {err}\n"
                            f"Target Schema:\n{json.dumps(output_schema, indent=2)}\n"
                            f"You MUST output ONLY a valid JSON object strictly conforming to this schema."
                        )
                        correction_messages = copy.deepcopy(active_messages) + [
                            {
                                "role": "assistant",
                                "content": [{"type": "text", "text": child_res.get("final_text", "")}],
                            },
                            {"role": "user", "content": correction_nudge},
                        ]
                        try:
                            corr_res = await isolated_harness.run_agent_from_messages(
                                session=session,
                                system_prompt=system_prompt,
                                messages=correction_messages,
                                tools=[],
                                stage_name=f"{stage_name}_{role_name}_correction",
                                max_turns=1,
                                guard_context=merged_guard_context,
                                **kwargs,
                            )
                            if corr_res.get("success") and corr_res.get("final_text"):
                                c_parsed, c_err = _extract_and_validate(
                                    corr_res["final_text"], output_schema, jsonschema
                                )
                                if not c_err:
                                    logger.info(f"[IsolatedSubagent:{role_name}] 1-turn auto-correction succeeded.")
                                    child_res["final_text"] = corr_res["final_text"]
                                    child_res["parsed_output"] = c_parsed
                                    child_res["schema_valid"] = True
                                else:
                                    child_res["schema_valid"] = False
                                    child_res["schema_error"] = c_err
                        except Exception as ce:
                            logger.warning(f"[IsolatedSubagent:{role_name}] Auto-correction failed: {ce}")
                            child_res["schema_valid"] = False
                            child_res["schema_error"] = err
                    else:
                        child_res["parsed_output"] = parsed
                        child_res["schema_valid"] = True
                return child_res

        try:
            result = await self.coordinator.wait_subagent(_run_child_with_slot())

            if result.get("success"):
                self.coordinator.record_run_finish(
                    run_id=run_id,
                    status="completed",
                    result_summary=str(result.get("final_text", ""))[:500],
                )
                logger.info(
                    f"[IsolatedSubagent:{role_name}] Completed in "
                    f"{result.get('turns', '?')} turns, "
                    f"{result.get('tool_calls_made', 0)} tool calls"
                )
            else:
                self.coordinator.record_run_finish(
                    run_id=run_id,
                    status="failed",
                    error=str(result.get("error", "unknown")),
                )
                logger.warning(f"[IsolatedSubagent:{role_name}] Failed: {result.get('error', 'unknown')}")

            return result

        except asyncio.CancelledError:
            self.coordinator.record_run_finish(
                run_id=run_id,
                status="cancelled",
                error=f"Specialist {role_name} cancelled",
            )
            raise
        except asyncio.TimeoutError:
            self.coordinator.record_run_finish(
                run_id=run_id,
                status="timed_out",
                error=f"Specialist {role_name} timed out after {timeout}s",
            )
            logger.error(
                f"[IsolatedSubagent:{role_name}] Timed out after {timeout}s — killing and returning partial result"
            )
            return {
                "success": False,
                "error": f"Specialist {role_name} timed out after {timeout}s",
                "final_text": "",
                "tool_calls_made": 0,
                "turns": 0,
            }
        except Exception as e:
            self.coordinator.record_run_finish(
                run_id=run_id,
                status="failed",
                error=str(e),
            )
            logger.error(
                f"[IsolatedSubagent:{role_name}] Unexpected error: {e}",
                exc_info=True,
            )
            return {
                "success": False,
                "error": str(e),
                "final_text": "",
            }
        finally:
            hb_task.cancel()
            await asyncio.gather(hb_task, return_exceptions=True)
            _subagent_depth.reset(depth_token)

    async def run_parallel_isolated(
        self,
        specs: List[Dict[str, Any]],
        timeout: int = DEFAULT_TIMEOUT,
        session: Any = None,
    ) -> List[Dict[str, Any]]:
        """
        Run multiple isolated subagents concurrently.

        Args:
            specs: List of dicts with keys:
                role_name, llm_client, system_prompt, messages, tools, stage_name
        """
        tasks = [self.run_isolated(session=session, timeout=timeout, **spec) for spec in specs]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        final = []
        for i, res in enumerate(results):
            if isinstance(res, Exception):
                logger.error(f"Subagent {specs[i].get('role_name', i)} raised: {res}")
                final.append({"success": False, "error": str(res)})
            else:
                final.append(res)
        return final


__all__ = [
    "IsolatedSubagentRunner",
    "extract_completed_turn_prefix",
    "_subagent_depth",
    "MAX_SUBAGENT_DEPTH",
    "MAX_TOTAL_CONCURRENT_AGENTS",
    "TreeBudgetTracker",
]
