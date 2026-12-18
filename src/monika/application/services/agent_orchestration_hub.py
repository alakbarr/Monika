# ==============================================================================
# File: application/services/agent_orchestration_hub.py
# ==============================================================================

"""
Unified Agent Orchestration Hub executing room & directive turns via UnifiedAgentLoop.

Upgrades static 1-shot room chats into tool-capable `UnifiedAgentLoop` sessions with
Mechanical Fortress (`allow_broker_write=False`), `PromptInjectionScanner`, hop-depth &
cycle guards, concurrent task ref-counting (`AgentInterruptRegistry`), and clean fallback
for lightweight provider clients/test doubles.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import logging
from typing import Any, Awaitable, Callable, Dict, Iterable, Optional, Protocol, runtime_checkable

from monika.application.agent.chat_tool_router import ChatToolRouter
from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
from monika.application.analysis.prompt.prompt_compiler import compile_four_block_prompt
from monika.application.analysis.tools.definitions.groups import OPERATOR_INTERACTIVE_TOOLS
from monika.application.analysis.tools.executor import ToolExecutor
from monika.application.services.agent_interrupt_registry import get_agent_interrupt_registry
from monika.core.config.role_profiles import get_role_capability_profile
from monika.core.container import get_container, resolve_port
from monika.core.security.prompt_injection_scanner import PromptInjectionScanner
from monika.domain.agents.hierarchy import AgentGroupSpec, MONIKA_AGENT_ID
from monika.domain.ports.execution_store_port import ExecutionOrderStorePort

logger = logging.getLogger("TradingAgent.Services.AgentOrchestrationHub")

BroadcastFn = Callable[[str, Dict[str, Any]], Awaitable[None]]


def _extract_response_text(response: Any) -> str:
    if isinstance(response, str):
        return response.strip()
    if isinstance(response, dict):
        for key in ("final_text", "text", "content", "response", "message"):
            val = response.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    content_attr = getattr(response, "content", None)
    if isinstance(content_attr, str) and content_attr.strip():
        return content_attr.strip()
    return str(response).strip()


@runtime_checkable
class _GenerateResponseClient(Protocol):
    async def generate_response(self, *, system_prompt: str, user_message: str) -> object: ...


@runtime_checkable
class _GeneratePromptClient(Protocol):
    async def generate(self, *, prompt: str) -> object: ...


async def invoke_text_llm_client(client: object, *, system_prompt: str, user_prompt: str) -> object:
    """Invoke a lightweight text LLM client supporting `generate_response` or `generate`."""
    if isinstance(client, _GenerateResponseClient):
        return await client.generate_response(system_prompt=system_prompt, user_message=user_prompt)
    if isinstance(client, _GeneratePromptClient):
        return await client.generate(prompt=f"{system_prompt}\n\n{user_prompt}")
    raise RuntimeError("LLM client lacks generate_response/generate method.")


@asynccontextmanager
async def _open_optional_tx(session_factory: Optional[Callable[[], Any]] = None) -> AsyncIterator[Any]:
    if callable(session_factory):
        async with session_factory() as sess:
            yield sess
        return
    if get_container().has("execution_order_store"):
        store = resolve_port("execution_order_store", ExecutionOrderStorePort)
        async with store.open_transaction() as sess:
            yield sess
        return
    yield None


class AgentOrchestrationHub:
    """Executes bounded hierarchical turns for room chat, directives, and agent swarms."""

    @classmethod
    def validate_delegation_guard(
        cls,
        *,
        content: str,
        target_role: str,
        hop_count: int = 0,
        max_hops: int = 3,
        visited_roles: Optional[Iterable[str]] = None,
    ) -> None:
        """Enforce PromptInjectionScanner, hop limit, and anti-cycle guard before execution."""
        scan = PromptInjectionScanner.scan(content)
        if not scan.is_safe:
            raise ValueError(f"Prompt blocked by PromptInjectionScanner (score={scan.threat_score:.2f}).")
        if hop_count > max_hops:
            raise ValueError(f"Delegation hop limit exceeded ({hop_count} > {max_hops}).")
        visited = {str(r).strip().lower() for r in (visited_roles or ())}
        if target_role.strip().lower() in visited:
            raise ValueError(f"Cyclic delegation detected for role '{target_role}'.")

    @classmethod
    async def execute_agent_turn(
        cls,
        *,
        spec: AgentGroupSpec,
        sender_role: str,
        target_role: str,
        content: str,
        client: Any,
        history_lines: Optional[list[str]] = None,
        memory_block: str = "",
        settings: Optional[dict[str, Any]] = None,
        broadcast_fn: Optional[BroadcastFn] = None,
        session_factory: Optional[Callable[[], Any]] = None,
        hop_count: int = 0,
        max_hops: int = 3,
        visited_roles: Optional[Iterable[str]] = None,
    ) -> tuple[str, Optional[str]]:
        """Execute a target agent turn with task tracking and UnifiedAgentLoop when tool-capable."""
        cls.validate_delegation_guard(
            content=content,
            target_role=target_role,
            hop_count=hop_count,
            max_hops=max_hops,
            visited_roles=visited_roles,
        )
        llm_role = "chat_medium" if target_role == MONIKA_AGENT_ID else target_role
        model_used = getattr(client, "model_name", None) or getattr(client, "model", None)
        reg = get_agent_interrupt_registry()
        cur_task = asyncio.current_task()
        if cur_task is not None:
            reg.register_running_task(spec.group_id, cur_task)
        if broadcast_fn is not None:
            try:
                await broadcast_fn(
                    "agent_room_event",
                    {"event": "running_state", "group_id": spec.group_id, "running": True, "role": target_role},
                )
            except Exception as exc:
                logger.debug("[OrchestrationHub] Running start broadcast skipped: %s", exc)

        try:
            system_prompt = (
                f"You are Monika role '{target_role}' inside room '{spec.label}' ({spec.description}). "
                f"Stay strictly within your group hierarchy ({', '.join(spec.members)}). "
                "Never claim order execution directly — all orders pass deterministic RiskGate."
            )
            user_parts: list[str] = []
            if memory_block:
                user_parts.append(memory_block)
            if history_lines:
                user_parts.append("Recent room context:\n" + "\n".join(history_lines))
            user_parts.append(f"Direct message from {sender_role}:\n{content}")
            user_prompt = "\n\n".join(user_parts)

            has_tool_loop = (
                callable(getattr(type(client), "generate_with_tools", None))
                or "generate_with_tools" in getattr(client, "__dict__", {})
            ) and callable(getattr(client, "generate_with_tools", None))
            if has_tool_loop:
                profile = get_role_capability_profile(llm_role)
                router = ChatToolRouter(list(OPERATOR_INTERACTIVE_TOOLS))
                routed_tools = list(router.route_tools_for_query(content, domain=profile.domain_profile))
                compiled = compile_four_block_prompt(
                    task_role=llm_role,
                    domain_profile=profile.domain_profile,
                    role_directive=system_prompt,
                    task_prompt=content,
                    extra_volatile=user_parts[:-1] or None,
                    settings=settings,
                    model_name=str(model_used or ""),
                    include_skills_index=False,
                    include_workspace_instructions=False,
                )
                async with _open_optional_tx(session_factory) as db_sess:
                    tool_exec = ToolExecutor(
                        session=db_sess,
                        settings=settings or {},
                        model_name=str(model_used) if model_used else None,
                    )
                    loop = UnifiedAgentLoop(
                        llm_client=client,
                        tool_executor=tool_exec,
                        settings=settings or {},
                        max_tool_turns=profile.max_turns,
                        domain_profile=profile.domain_profile,
                        task_role=llm_role,
                        db_session=db_sess,
                        guard_context={
                            "allow_broker_write": False,
                            "interactive_chat": False,
                            "task_role": llm_role,
                            "group_id": spec.group_id,
                        },
                    )
                    async with asyncio.timeout(60.0):
                        loop_res = await loop.run_loop(
                            session=db_sess,
                            system_prompt=compiled.system_prompt,
                            messages=compiled.apply_to_messages([], task_text=user_prompt),
                            tools=routed_tools,
                            stage_name=f"room_{spec.group_id}",
                        )
                    reply_text = _extract_response_text(loop_res) or f"[{target_role}] Acknowledged."
                    return reply_text, str(model_used) if model_used else None

            async with asyncio.timeout(45.0):
                raw_res = await invoke_text_llm_client(client, system_prompt=system_prompt, user_prompt=user_prompt)
            reply_text = _extract_response_text(raw_res) or f"[{target_role}] Acknowledged."
            return reply_text, str(model_used) if model_used else None
        finally:
            if cur_task is not None:
                reg.unregister_running_task(spec.group_id, cur_task)
            if broadcast_fn is not None:
                try:
                    still_running = spec.group_id in reg.status_snapshot()["running_groups"]
                    await broadcast_fn(
                        "agent_room_event",
                        {
                            "event": "running_state",
                            "group_id": spec.group_id,
                            "running": still_running,
                            "role": target_role,
                        },
                    )
                except Exception as exc:
                    logger.debug("[OrchestrationHub] Running end broadcast skipped: %s", exc)


__all__ = ["AgentOrchestrationHub"]
