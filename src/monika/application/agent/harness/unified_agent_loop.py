# ==============================================================================
# Package: monika.application.agent.harness
# File: unified_agent_loop.py
# ==============================================================================

"""
Unified Multi-Turn ReAct Agent Loop.
Single execution driver for all agent personas:
- Event-sourced turn & step projection via SessionSurface.
- Model-visible message derivation dynamically cached.
- Max 3 bounded in-step retries on transient errors without turn penalties.
- Deterministic fail-closed behavior on fatal errors.
- Financial Shield: wraps broker communication & risk checks in asyncio.shield().
- Interrupted-in-flight tracking and automatic broker reconciliation hook.
- Anti-orphan synthetic tool result generation via ToolCallRecovery.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator, Mapping
import copy
from dataclasses import dataclass, field
import inspect
import json
import logging
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple, Union

from sqlalchemy.ext.asyncio import AsyncSession

from monika.application.agent.harness.session_surface import (
    SessionSurface,
    deep_freeze_message,
)
from monika.application.agent.harness.tool_scheduler import (
    PlannedToolCall,
    ToolCallOutcome,
    ToolCallRecovery,
)
from monika.core.security.log_redactor import redact_sensitive_text

logger = logging.getLogger("Monika.Application.Agent.UnifiedAgentLoop")

MAX_IN_STEP_RETRIES: int = 3
DEFAULT_TURN_TIMEOUT_SECONDS: float = 360.0

PROTECTED_FINANCIAL_TOOLS: frozenset[str] = frozenset(
    {
        "place_order",
        "modify_order",
        "close_order",
        "close_all_positions",
        "cancel_order",
        "emergency_stop",
        "kill",
        "submit_asset_analysis",
    }
)


@dataclass
class AgentExecutionResult(Mapping[str, Any]):
    """
    Structured outcome of an agent execution loop.
    Implements Mapping protocol for backward-compatible dictionary access (e.g. res['final_text']).
    """

    success: bool
    final_text: str
    tool_calls_made: int
    turns: int
    steps: int
    input_tokens: int
    output_tokens: int
    thinking_tokens: int
    cached_tokens: int
    total_cost_usd: float
    context_messages: List[Dict[str, Any]]
    error: Optional[str] = None
    is_paid: bool = False
    is_billing_error: bool = False
    length_truncated: bool = False
    phase_latencies: Dict[str, float] = field(default_factory=dict)
    interrupted_tools: List[Dict[str, Any]] = field(default_factory=list)
    surface: Optional[SessionSurface] = None

    def to_dict(self) -> Dict[str, Any]:
        """Convert result to standard dictionary."""
        return {
            "success": self.success,
            "final_text": self.final_text,
            "tool_calls_made": self.tool_calls_made,
            "turns": self.turns,
            "steps": self.steps,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "thinking_tokens": self.thinking_tokens,
            "cached_tokens": self.cached_tokens,
            "total_cost_usd": self.total_cost_usd,
            "context_messages": self.context_messages,
            "error": self.error,
            "is_paid": self.is_paid,
            "is_billing_error": self.is_billing_error,
            "length_truncated": self.length_truncated,
            "phase_latencies": self.phase_latencies,
            "interrupted_tools": self.interrupted_tools,
        }

    def __getitem__(self, key: str) -> Any:
        return self.to_dict()[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self.to_dict())

    def __len__(self) -> int:
        return len(self.to_dict())


class UnifiedAgentLoop:
    """
    Unified agent turn/step execution loop backed by SessionSurface.
    Coordinates LLM generation, tool execution with Financial Shielding,
    anti-orphan recovery, and transient in-step retries.
    """

    def __init__(
        self,
        llm_client: Any,
        tool_executor: Optional[Any] = None,
        settings: Optional[Dict[str, Any]] = None,
        execution_service: Optional[Any] = None,
        order_reconciler: Optional[Any] = None,
        max_tool_turns: int = 10,
        per_turn_timeout_seconds: float = DEFAULT_TURN_TIMEOUT_SECONDS,
    ) -> None:
        self.llm_client = llm_client
        self.tool_executor = tool_executor
        self.settings = settings or {}
        self.execution_service = execution_service
        self.order_reconciler = order_reconciler
        self.max_tool_turns = max_tool_turns
        self.per_turn_timeout_seconds = per_turn_timeout_seconds

    @staticmethod
    def _is_transient_error(exc: Exception) -> bool:
        """Determine if an LLM or network error is transient and eligible for in-step retry."""
        msg = str(exc).lower()
        transient_signals = (
            "rate limit",
            "429",
            "too many requests",
            "overloaded",
            "500",
            "502",
            "503",
            "504",
            "bad gateway",
            "gateway timeout",
            "service unavailable",
            "connection reset",
            "timeout",
            "timed out",
            "temporary failure",
        )
        return any(sig in msg for sig in transient_signals)

    @staticmethod
    def _normalize_llm_response(
        response: Any,
    ) -> Tuple[List[Dict[str, Any]], str, Optional[str], int, int, int, int]:
        """
        Extract text, tool calls, stop reason, and token usage from provider response.
        """
        tool_calls: List[Dict[str, Any]] = []
        final_text = ""
        stop_reason: Optional[str] = None
        input_tokens = 0
        output_tokens = 0
        thinking_tokens = 0
        cached_tokens = 0

        # Handle MockResponse / OpenAI / Anthropic response objects
        if hasattr(response, "content"):
            content = response.content
            if isinstance(content, list):
                for block in content:
                    if hasattr(block, "type"):
                        if block.type == "text" and hasattr(block, "text"):
                            final_text += block.text
                        elif block.type == "tool_use":
                            call_dict = {
                                "id": getattr(block, "id", f"call_{len(tool_calls)}"),
                                "name": getattr(block, "name", ""),
                                "input": getattr(block, "input", {}),
                            }
                            tool_calls.append(call_dict)
                    elif isinstance(block, dict):
                        b_type = block.get("type", "")
                        if b_type == "text":
                            final_text += block.get("text", "")
                        elif b_type in ("tool_use", "tool_call"):
                            call_dict = {
                                "id": block.get("id", f"call_{len(tool_calls)}"),
                                "name": block.get("name", ""),
                                "input": block.get("input", block.get("arguments", {})),
                            }
                            tool_calls.append(call_dict)
            elif isinstance(content, str):
                final_text = content

        if hasattr(response, "tool_calls") and response.tool_calls:
            for tc in response.tool_calls:
                call_id = getattr(tc, "id", f"call_{len(tool_calls)}")
                fn = getattr(tc, "function", None)
                if fn:
                    name = getattr(fn, "name", "")
                    raw_args = getattr(fn, "arguments", {})
                    args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                else:
                    name = getattr(tc, "name", "")
                    args = getattr(tc, "arguments", {})
                tool_calls.append({"id": call_id, "name": name, "input": args})

        if hasattr(response, "usage") and response.usage:
            u = response.usage
            input_tokens = getattr(u, "input_tokens", getattr(u, "prompt_tokens", 0)) or 0
            output_tokens = getattr(u, "output_tokens", getattr(u, "completion_tokens", 0)) or 0
            thinking_tokens = getattr(u, "thinking_tokens", 0) or 0
            cached_tokens = (
                getattr(u, "cache_read_input_tokens", 0)
                or getattr(u, "cached_tokens", 0)
                or getattr(getattr(u, "prompt_tokens_details", None), "cached_tokens", 0)
                or 0
            )

        if hasattr(response, "stop_reason"):
            stop_reason = str(response.stop_reason)

        return (
            tool_calls,
            final_text,
            stop_reason,
            input_tokens,
            output_tokens,
            thinking_tokens,
            cached_tokens,
        )

    async def _execute_tool_with_financial_shield(
        self,
        call_id: str,
        tool_name: str,
        arguments: Dict[str, Any],
        session: Optional[AsyncSession] = None,
        interrupted_tracker: Optional[List[Dict[str, Any]]] = None,
    ) -> ToolCallOutcome:
        """
        Execute tool call under financial shield if protected, returning structured outcome.
        Guarantees that broker mutations complete even if outer turn task is cancelled.
        """
        is_protected = tool_name in PROTECTED_FINANCIAL_TOOLS

        async def _run() -> Any:
            if self.tool_executor is not None:
                if hasattr(self.tool_executor, "execute"):
                    sig = inspect.signature(self.tool_executor.execute)
                    if "session" in sig.parameters:
                        return await self.tool_executor.execute(tool_name, arguments, session=session)
                    return await self.tool_executor.execute(tool_name, arguments)
                elif callable(self.tool_executor):
                    res_call = self.tool_executor(tool_name, arguments)
                    if inspect.isawaitable(res_call):
                        return await res_call
                    return res_call
            return {"status": "error", "message": f"Tool executor not available for {tool_name}"}

        try:
            if is_protected:
                # Wrap protected broker/risk calls in asyncio.shield to prevent orphan order states
                res = await asyncio.shield(_run())
            else:
                res = await _run()

            content_str = json.dumps(res) if isinstance(res, (dict, list)) else str(res)
            return ToolCallOutcome(
                call_id=call_id,
                name=tool_name,
                content=content_str,
                is_error=False,
            )
        except asyncio.CancelledError:
            logger.warning(
                f"[UnifiedAgentLoop] Financial tool '{tool_name}' ({call_id}) interrupted in-flight by cancellation."
            )
            if interrupted_tracker is not None:
                interrupted_tracker.append({"call_id": call_id, "name": tool_name, "arguments": arguments})
            raise
        except Exception as ex:
            logger.error(f"[UnifiedAgentLoop] Tool '{tool_name}' raised execution exception: {ex}")
            return ToolCallOutcome(
                call_id=call_id,
                name=tool_name,
                content=f"Tool execution failed: {ex}",
                is_error=True,
                error_code="EXECUTION_EXCEPTION",
            )

    async def run_loop(
        self,
        session: Optional[AsyncSession],
        system_prompt: str,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        max_turns: Optional[int] = None,
        stage_name: str = "general",
        timeout_seconds: Optional[float] = None,
        surface: Optional[SessionSurface] = None,
    ) -> AgentExecutionResult:
        """
        Execute the unified ReAct loop.
        """
        effective_max_turns = max_turns or self.max_tool_turns
        effective_timeout = timeout_seconds or self.per_turn_timeout_seconds
        start_time = time.monotonic()
        deadline = start_time + effective_timeout

        active_surface = surface or SessionSurface()
        interrupted_tools: List[Dict[str, Any]] = []

        # Scoping Discipline: append system/message and initial messages strictly at session start
        if not active_surface.nodes:
            if system_prompt:
                active_surface.append_event(
                    event_type="system/message",
                    message={"role": "system", "content": system_prompt},
                    surface_op="append",
                )
            for m in messages:
                role = m.get("role", "user")
                evt_type = "user/message" if role == "user" else "assistant/message"
                active_surface.append_event(
                    event_type=evt_type,
                    message=m,
                    surface_op="append",
                )

        turns = 0
        steps = 0
        total_input_tokens = 0
        total_output_tokens = 0
        total_thinking_tokens = 0
        total_cached_tokens = 0
        tool_calls_made = 0
        final_text = ""
        error_msg: Optional[str] = None
        length_truncated = False
        phase_latencies: Dict[str, float] = {}

        try:
            while turns < effective_max_turns:
                now = time.monotonic()
                if now >= deadline:
                    error_msg = f"Turn loop timed out after {effective_timeout:.1f}s at turn {turns}"
                    break

                turns += 1
                turn_start = time.monotonic()
                active_surface.append_event(
                    event_type="turn/start",
                    metadata={"turn": turns, "stage": stage_name},
                )

                # Derive model-visible messages incrementally from surface
                current_messages = active_surface.derive_messages(include_system=False)

                # Step execution with bounded in-step retry for transient failures
                response = None
                in_step_retries = 0
                step_error: Optional[Exception] = None

                while in_step_retries <= MAX_IN_STEP_RETRIES:
                    steps += 1
                    active_surface.append_event(
                        event_type="step/start",
                        metadata={"turn": turns, "step": steps, "retry": in_step_retries},
                    )
                    try:
                        step_llm_start = time.monotonic()
                        if hasattr(self.llm_client, "run_tool_agent"):
                            response = await self.llm_client.run_tool_agent(
                                messages=current_messages,
                                tools=tools,
                                system_prompt=system_prompt,
                            )
                        elif hasattr(self.llm_client, "generate"):
                            # Text-only fallback
                            txt = await self.llm_client.generate(
                                prompt=current_messages[-1].get("content", "") if current_messages else "",
                                system=system_prompt,
                            )
                            response = type("TextResponse", (), {"content": txt, "usage": None})()
                        else:
                            raise RuntimeError("Configured LLM client has no compatible generation interface")

                        phase_latencies[f"turn_{turns}_llm"] = time.monotonic() - step_llm_start
                        step_error = None
                        break
                    except Exception as exc:
                        step_error = exc
                        if self._is_transient_error(exc) and in_step_retries < MAX_IN_STEP_RETRIES:
                            in_step_retries += 1
                            backoff = min(2.0**in_step_retries, 10.0)
                            logger.warning(
                                f"[UnifiedAgentLoop] Transient error on turn {turns} step {steps} "
                                f"({exc}). In-step retry {in_step_retries}/{MAX_IN_STEP_RETRIES} in {backoff:.1f}s."
                            )
                            await asyncio.sleep(backoff)
                        else:
                            logger.error(f"[UnifiedAgentLoop] Fatal error on turn {turns}: {exc}")
                            break

                if step_error is not None or response is None:
                    error_msg = f"LLM generation failed on turn {turns}: {step_error}"
                    break

                (
                    tool_calls,
                    extracted_text,
                    stop_reason,
                    in_tok,
                    out_tok,
                    think_tok,
                    cached_tok,
                ) = self._normalize_llm_response(response)

                total_input_tokens += in_tok
                total_output_tokens += out_tok
                total_thinking_tokens += think_tok
                total_cached_tokens += cached_tok
                if extracted_text:
                    final_text = extracted_text

                if stop_reason in ("length", "max_tokens"):
                    length_truncated = True

                # Append assistant message event
                assistant_msg: Dict[str, Any] = {"role": "assistant"}
                if extracted_text:
                    assistant_msg["content"] = extracted_text
                if tool_calls:
                    assistant_msg["tool_calls"] = [
                        {
                            "id": tc["id"],
                            "type": "function",
                            "function": {"name": tc["name"], "arguments": json.dumps(tc["input"])},
                        }
                        for tc in tool_calls
                    ]
                active_surface.append_event(
                    event_type="assistant/message",
                    message=assistant_msg,
                    surface_op="append",
                )

                # If no tool calls emitted, the assistant concluded its turn
                if not tool_calls:
                    active_surface.append_event(
                        event_type="turn/end",
                        metadata={"turn": turns, "status": "completed"},
                    )
                    break

                # Execute emitted tool calls with Anti-Orphan guarantees and Financial Shielding
                recovery = ToolCallRecovery()
                recovery.register_assistant_tool_calls(tool_calls)
                tool_start_time = time.monotonic()

                try:
                    for tc in tool_calls:
                        c_id = tc["id"]
                        c_name = tc["name"]
                        c_args = tc["input"]

                        recovery.mark_dispatched(c_id)
                        outcome = await self._execute_tool_with_financial_shield(
                            call_id=c_id,
                            tool_name=c_name,
                            arguments=c_args,
                            session=session,
                            interrupted_tracker=interrupted_tools,
                        )
                        recovery.mark_completed(c_id)
                        tool_calls_made += 1

                        # Append tool/result event to surface
                        tool_res_msg = {
                            "role": "tool",
                            "tool_call_id": outcome.call_id,
                            "content": outcome.content,
                        }
                        active_surface.append_event(
                            event_type="tool/result",
                            message=tool_res_msg,
                            surface_op="append",
                        )

                except asyncio.CancelledError:
                    # Synthesize missing results for any unfinished calls to keep LLM history balanced
                    missing = recovery.synthesize_missing_results(aborted=True)
                    for synth in missing:
                        active_surface.append_event(
                            event_type="tool/result",
                            message={
                                "role": "tool",
                                "tool_call_id": synth.call_id,
                                "content": synth.content,
                            },
                            surface_op="append",
                        )
                    # Record interrupted tool event for post-run reconciliation
                    active_surface.append_event(
                        event_type="turn/end",
                        metadata={"turn": turns, "status": "cancelled", "interrupted": len(interrupted_tools)},
                    )
                    raise
                except Exception as tool_ex:
                    logger.error(f"[UnifiedAgentLoop] Tool batch failed on turn {turns}: {tool_ex}")
                    missing = recovery.synthesize_missing_results(aborted=False)
                    for synth in missing:
                        active_surface.append_event(
                            event_type="tool/result",
                            message={
                                "role": "tool",
                                "tool_call_id": synth.call_id,
                                "content": synth.content,
                            },
                            surface_op="append",
                        )

                phase_latencies[f"turn_{turns}_tools"] = time.monotonic() - tool_start_time
                active_surface.append_event(
                    event_type="turn/end",
                    metadata={"turn": turns, "status": "continue"},
                )

        except asyncio.CancelledError:
            logger.warning(f"[UnifiedAgentLoop] Turn loop cancelled on turn {turns}.")
            error_msg = "Execution cancelled."
            raise
        finally:
            # Financial Reconciler Hook: If any protected broker tool was interrupted, invoke reconciliation
            if interrupted_tools and self.order_reconciler is not None:
                try:
                    logger.info("[UnifiedAgentLoop] Invoking broker reconciliation following in-flight interruption.")
                    if hasattr(self.order_reconciler, "reconcile_once"):
                        await self.order_reconciler.reconcile_once()
                except Exception as rec_err:
                    logger.critical(f"[UnifiedAgentLoop] Emergency broker reconciliation failed: {rec_err}")

        # Compute cost estimation
        cost_usd = 0.0
        if total_input_tokens > 0 or total_output_tokens > 0:
            # Conservative baseline $1.00/1M input, $3.00/1M output
            cost_usd = (total_input_tokens * 1.0 + total_output_tokens * 3.0) / 1_000_000.0

        final_context = active_surface.derive_messages(include_system=True)
        is_success = error_msg is None

        return AgentExecutionResult(
            success=is_success,
            final_text=final_text,
            tool_calls_made=tool_calls_made,
            turns=turns,
            steps=steps,
            input_tokens=total_input_tokens,
            output_tokens=total_output_tokens,
            thinking_tokens=total_thinking_tokens,
            cached_tokens=total_cached_tokens,
            total_cost_usd=round(cost_usd, 6),
            context_messages=final_context,
            error=error_msg,
            length_truncated=length_truncated,
            phase_latencies=phase_latencies,
            interrupted_tools=interrupted_tools,
            surface=active_surface,
        )
