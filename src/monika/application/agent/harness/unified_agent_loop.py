# ==============================================================================
# Package: monika.application.agent.harness
# File: unified_agent_loop.py
# ==============================================================================

"""
Unified Multi-Turn ReAct Agent Loop (Next-Generation).
Single execution driver for all agent personas:
- Decoupled Macro Turn vs. Micro Step lifecycles (EGM approved).
- Financial & Data Freshness Governors ($0.25/turn ceiling, 15s data age check).
- In-flight operator steering drainage with provider-compliant role normalization.
- High-throughput parallel tool scheduling via OrderedToolScheduler.
- Bounded intra-batch resource dependency detection (read-after-write barriers).
- Event-sourced turn & step projection via SessionSurface.
- Max 3 bounded in-step retries on transient errors without turn penalties.
- Deterministic fail-closed behavior on fatal errors.
- Financial Shield: wraps broker communication & risk checks in asyncio.shield().
- Interrupted-in-flight tracking and automatic broker reconciliation hook.
- Anti-orphan synthetic tool result generation via ToolCallRecovery.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Iterator, Mapping
import copy
from dataclasses import dataclass, field
from decimal import Decimal
import inspect
import json
import logging
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple, Union

from sqlalchemy.ext.asyncio import AsyncSession

from monika.core.security.tool_classification import is_broker_write_tool

from monika.application.agent.harness.session_surface import (
    SessionSurface,
    deep_freeze_message,
)
from monika.application.agent.harness.tool_scheduler import (
    OrderedToolScheduler,
    PlannedToolCall,
    ToolCallOutcome,
    ToolCallRecovery,
)
from monika.core.analytics.pricing import CanonicalUsage, cost_from_canonical
from monika.core.security.log_redactor import redact_sensitive_text

logger = logging.getLogger("Monika.Application.Agent.UnifiedAgentLoop")

MAX_IN_STEP_RETRIES: int = 3
DEFAULT_TURN_TIMEOUT_SECONDS: float = 360.0
DEFAULT_MAX_STEPS_PER_TURN: int = 20
DEFAULT_MAX_TURN_COST_USD: Optional[float] = 0.35
DEFAULT_MAX_TURN_WALL_CLOCK_SECONDS: Optional[float] = 45.0
DEFAULT_MAX_PARALLEL_TOOL_CALLS: int = 8

_DOMAIN_BUDGET_FALLBACKS: Dict[str, tuple[Optional[float], Optional[float]]] = {
    "trading": (0.35, 45.0),
    "coding": (3.50, 600.0),
    "research": (2.00, 300.0),
    "cua": (2.00, 300.0),
    "chat": (1.00, 120.0),
}


def resolve_domain_turn_budgets(
    settings: Optional[Dict[str, Any]],
    domain_profile: str = "trading",
    task_role: Optional[str] = None,
) -> tuple[Optional[float], Optional[float]]:
    """Resolve (max_turn_cost_usd, max_wall_clock_seconds) from harness.domain_budgets and TaskRoleConfig."""
    cfg = settings or {}
    harness_cfg = cfg.get("harness", {}) if isinstance(cfg, dict) else getattr(cfg, "harness", {}) or {}
    if not isinstance(harness_cfg, dict):
        harness_cfg = dict(harness_cfg)
    domain_budgets = harness_cfg.get("domain_budgets", {}) or {}
    prof_cfg = domain_budgets.get(domain_profile, {}) if isinstance(domain_budgets, dict) else {}
    if prof_cfg and not isinstance(prof_cfg, dict):
        prof_cfg = dict(prof_cfg)

    fb_cost, fb_wall = _DOMAIN_BUDGET_FALLBACKS.get(domain_profile, (0.35, 45.0))
    cost_cap = prof_cfg.get("max_turn_cost_usd", fb_cost) if isinstance(prof_cfg, dict) else fb_cost
    wall_cap = prof_cfg.get("max_wall_clock_seconds", fb_wall) if isinstance(prof_cfg, dict) else fb_wall

    if task_role:
        llm_cfg = cfg.get("llm", {}) if isinstance(cfg, dict) else getattr(cfg, "llm", {}) or {}
        if not isinstance(llm_cfg, dict):
            llm_cfg = dict(llm_cfg)
        roles = llm_cfg.get("task_roles", {}) or {}
        role_cfg = roles.get(task_role, {}) if isinstance(roles, dict) else {}
        if role_cfg and not isinstance(role_cfg, dict):
            role_cfg = dict(role_cfg)
        if isinstance(role_cfg, dict):
            if role_cfg.get("max_turn_cost_usd") is not None:
                cost_cap = role_cfg["max_turn_cost_usd"]
            if role_cfg.get("max_wall_clock_seconds") is not None:
                wall_cap = role_cfg["max_wall_clock_seconds"]

    # Explicit 0 disables the per-turn ceiling
    resolved_cost = None if cost_cap is None or float(cost_cap) <= 0 else float(cost_cap)
    resolved_wall = None if wall_cap is None or float(wall_cap) <= 0 else float(wall_cap)
    return resolved_cost, resolved_wall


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
        max_steps_per_turn: int = DEFAULT_MAX_STEPS_PER_TURN,
        per_turn_timeout_seconds: float = DEFAULT_TURN_TIMEOUT_SECONDS,
        max_turn_cost_usd: Optional[float] = None,
        max_turn_wall_clock_seconds: Optional[float] = None,
        max_parallel_tool_calls: int = DEFAULT_MAX_PARALLEL_TOOL_CALLS,
        domain_profile: str = "trading",
        task_role: Optional[str] = None,
    ) -> None:
        self.llm_client = llm_client
        self.tool_executor = tool_executor
        self.settings = settings or {}
        self.execution_service = execution_service
        self.order_reconciler = order_reconciler
        self.max_tool_turns = max_tool_turns
        self.max_steps_per_turn = max_steps_per_turn
        self.per_turn_timeout_seconds = per_turn_timeout_seconds
        self.domain_profile = domain_profile
        self.task_role = task_role
        cfg_cost, cfg_wall = resolve_domain_turn_budgets(self.settings, domain_profile, task_role)
        self.max_turn_cost_usd = (
            (None if max_turn_cost_usd <= 0 else float(max_turn_cost_usd))
            if max_turn_cost_usd is not None
            else cfg_cost
        )
        self.max_turn_wall_clock_seconds = (
            (None if max_turn_wall_clock_seconds <= 0 else float(max_turn_wall_clock_seconds))
            if max_turn_wall_clock_seconds is not None
            else cfg_wall
        )
        self.max_parallel_tool_calls = max_parallel_tool_calls
        self._follow_up_queue: deque = deque()
        self._next_turn_tool_choice: Optional[Any] = None

        from monika.application.agent.harness.physical_deliverable_gate import PhysicalDeliverableGate
        from monika.application.agent.harness.verification_evidence_ledger import VerificationEvidenceLedger

        self.verification_ledger = VerificationEvidenceLedger()
        self.physical_deliverable_gate = PhysicalDeliverableGate()
        self.todo_state: Optional[Any] = None

    def get_mandatory_tool_for_stage(self, stage_name: str) -> Optional[str]:
        """Return mandatory submission tool for trading analysis stages."""
        if self.domain_profile != "trading":
            return None
        s = (stage_name or "").lower()
        if s.startswith("per_asset_") or "stage_2" in s or "stage2" in s:
            return "submit_asset_analysis"
        return None

    def _is_tool_concurrency_safe(self, tool_name: str) -> bool:
        """
        Determine if a tool call is safe to run concurrently via fail-closed ToolBatchPlanner.
        """
        from monika.application.agent.harness.tool_batch_planner import ToolBatchPlanner

        if self.tool_executor is not None:
            reg = getattr(self.tool_executor, "registry", None) or getattr(self.tool_executor, "_registry", None)
        else:
            reg = None
        return ToolBatchPlanner(registry=reg).is_parallel_safe(tool_name)

    @staticmethod
    def _detect_intra_batch_dependencies(planned_calls: List[PlannedToolCall]) -> List[PlannedToolCall]:
        """
        Detect intra-batch read-after-write or write-after-write resource conflicts (EGM safeguard).
        If two calls touch the same target resource (file, symbol, or ticket) and at least one mutates it,
        demote subsequent calls to non-concurrency-safe barriers.
        """
        written_resources: Set[str] = set()
        resolved: List[PlannedToolCall] = []
        for call in planned_calls:
            args = call.arguments if isinstance(call.arguments, dict) else {}
            target_res = (
                str(args.get("file_path") or args.get("path") or args.get("symbol") or args.get("ticket") or "")
                .strip()
                .lower()
            )

            is_safe = call.is_concurrency_safe
            if target_res:
                if target_res in written_resources:
                    is_safe = False
                if not call.is_concurrency_safe:
                    written_resources.add(target_res)

            resolved.append(
                PlannedToolCall(
                    call_id=call.call_id,
                    name=call.name,
                    arguments=call.arguments,
                    is_concurrency_safe=is_safe,
                )
            )
        return resolved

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
        is_protected = is_broker_write_tool(tool_name)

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
        max_steps_per_turn: Optional[int] = None,
        stage_name: str = "general",
        timeout_seconds: Optional[float] = None,
        surface: Optional[SessionSurface] = None,
        steering_queue: Optional[Any] = None,
        max_turn_cost_usd: Optional[float] = None,
        max_turn_wall_clock_seconds: Optional[float] = None,
        max_parallel_tool_calls: Optional[int] = None,
        state: Optional[Any] = None,
    ) -> AgentExecutionResult:
        """
        Execute the unified ReAct loop with decoupled Macro Turns and Micro Steps (EGM approved).
        """
        effective_max_turns = max_turns or self.max_tool_turns
        effective_max_steps = max_steps_per_turn or self.max_steps_per_turn
        effective_timeout = timeout_seconds or self.per_turn_timeout_seconds
        if max_turn_cost_usd is not None:
            effective_turn_cost_limit = None if max_turn_cost_usd <= 0 else float(max_turn_cost_usd)
        else:
            effective_turn_cost_limit = self.max_turn_cost_usd
        if max_turn_wall_clock_seconds is not None:
            effective_wall_clock_limit = (
                None if max_turn_wall_clock_seconds <= 0 else float(max_turn_wall_clock_seconds)
            )
        else:
            effective_wall_clock_limit = self.max_turn_wall_clock_seconds
        effective_parallel_calls = (
            max_parallel_tool_calls if max_parallel_tool_calls is not None else self.max_parallel_tool_calls
        )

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
        total_steps = 0
        total_input_tokens = 0
        total_output_tokens = 0
        total_thinking_tokens = 0
        total_cached_tokens = 0
        tool_calls_made = 0
        final_text = ""
        error_msg: Optional[str] = None
        length_truncated = False
        phase_latencies: Dict[str, float] = {}

        turn_cost_dec = Decimal("0.000000")
        turn_cost_usd = 0.0
        slop_retry_done = False
        called_tools: Set[str] = set()
        unpersisted_validation_failures: Set[str] = set()
        stall_reminders_sent = 0

        from monika.application.agent.harness.stall_guard import StallGuard
        from monika.application.agent.harness.turn_stop_auditor import TurnStopAuditor
        from monika.application.agent.turn_phase_machine import TurnState

        stall_guard = StallGuard()
        last_user_text = ""
        if messages:
            last_user_text = str(messages[-1].get("content", "") or "")
        turn_state = TurnState(
            turn_id="turn_0",
            session_id=active_surface.session_id or "default",
            user_prompt=last_user_text,
        )

        if state is not None and hasattr(state, "mark_running"):
            state.mark_running()

        try:
            while turns < effective_max_turns and total_steps < effective_max_steps:
                now = time.monotonic()
                if now >= deadline:
                    error_msg = f"Turn loop timed out after {effective_timeout:.1f}s at turn {turns}"
                    break

                # Financial & Freshness Governor checks (EGM Safeguard; 0/None disables ceiling)
                if effective_turn_cost_limit is not None and turn_cost_usd >= effective_turn_cost_limit:
                    logger.warning(
                        f"[UnifiedAgentLoop] Turn {turns} hit financial governor limit "
                        f"(${turn_cost_usd:.4f} >= ${effective_turn_cost_limit:.2f}). Halting micro-steps."
                    )
                    break

                if (
                    effective_wall_clock_limit is not None
                    and (now - start_time) >= effective_wall_clock_limit
                    and stage_name not in ("offline", "test")
                ):
                    logger.warning(
                        f"[UnifiedAgentLoop] Turn {turns} hit freshness wall-clock limit "
                        f"({now - start_time:.1f}s >= {effective_wall_clock_limit:.1f}s). Halting micro-steps."
                    )
                    break

                turns += 1
                turn_start = time.monotonic()
                active_surface.append_event(
                    event_type="turn/start",
                    metadata={"turn": turns, "stage": stage_name},
                )

                # 1. In-Flight Steering Drainage with Emergency ESTOP check
                if steering_queue is not None:
                    drained_steering = []
                    if hasattr(steering_queue, "popleft"):
                        while steering_queue:
                            try:
                                drained_steering.append(steering_queue.popleft())
                            except IndexError:
                                break
                    elif hasattr(steering_queue, "drain_steering"):
                        drained_steering = steering_queue.drain_steering()

                    for s_msg in drained_steering:
                        s_content = getattr(s_msg, "content", str(s_msg))
                        if any(
                            marker in s_content.upper() for marker in ("ESTOP", "HALT", "EMERGENCY", "ABORT", "CANCEL")
                        ):
                            logger.critical(
                                f"[UnifiedAgentLoop] Emergency steering directive detected: {s_content}. Aborting loop."
                            )
                            raise asyncio.CancelledError(f"Emergency stop: {s_content}")

                        active_surface.append_event(
                            event_type="user/message",
                            message={"role": "user", "content": f"[OPERATOR DIRECTIVE]: {s_content}"},
                            surface_op="append",
                        )

                # Derive model-visible messages incrementally from surface
                current_messages = active_surface.derive_messages(include_system=False)

                # Step execution with bounded in-step retry for transient failures
                response = None
                in_step_retries = 0
                step_error: Optional[Exception] = None

                while in_step_retries <= MAX_IN_STEP_RETRIES:
                    total_steps += 1
                    active_surface.append_event(
                        event_type="step/start",
                        metadata={"turn": turns, "step": total_steps, "global_step": total_steps},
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

                        phase_latencies[f"turn_{turns}_step_{total_steps}_llm"] = time.monotonic() - step_llm_start
                        step_error = None
                        break
                    except Exception as exc:
                        step_error = exc
                        if self._is_transient_error(exc) and in_step_retries < MAX_IN_STEP_RETRIES:
                            in_step_retries += 1
                            backoff = min(2.0**in_step_retries, 10.0)
                            logger.warning(
                                f"[UnifiedAgentLoop] Transient error on turn {turns} step {total_steps} "
                                f"({exc}). In-step retry {in_step_retries}/{MAX_IN_STEP_RETRIES} in {backoff:.1f}s."
                            )
                            await asyncio.sleep(backoff)
                        else:
                            logger.error(f"[UnifiedAgentLoop] Fatal error on turn {turns}: {exc}")
                            break

                if step_error is not None or response is None:
                    error_msg = f"LLM generation failed on turn {turns} step {total_steps}: {step_error}"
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

                # Compute turn financial consumption via CanonicalUsage & Decimal pricing
                from monika.core.analytics.pricing import cost_decimal_from_canonical

                model_id = str(
                    getattr(self.llm_client, "model_name", None) or getattr(self.llm_client, "model", "") or ""
                )
                step_usage = CanonicalUsage(
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    cache_read_tokens=cached_tok,
                )
                step_cost_dec = cost_decimal_from_canonical(model_id, step_usage)
                if step_cost_dec <= Decimal("0") and (in_tok > 0 or out_tok > 0):
                    # Fail-closed conservative fallback when model_id is unregistered/empty
                    step_cost_dec = (
                        Decimal(str(in_tok)) * Decimal("1.0") + Decimal(str(out_tok)) * Decimal("3.0")
                    ) / Decimal("1000000")
                turn_cost_dec += step_cost_dec
                turn_cost_usd = float(turn_cost_dec)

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

                # If no tool calls emitted, audit completion via TurnStopAuditor
                if not tool_calls:
                    derived_msgs = active_surface.derive_messages(include_system=True)
                    pre_audit_len = len(derived_msgs)
                    active_tool_names = {str(t.get("name", "")) for t in (tools or []) if isinstance(t, dict)}
                    mandatory_for_stage = self.get_mandatory_tool_for_stage(stage_name)
                    audit_stage_name = (
                        stage_name
                        if (not mandatory_for_stage or mandatory_for_stage in active_tool_names)
                        else f"unequipped_{stage_name}"
                    )
                    stop_verdict = TurnStopAuditor.audit_completion(
                        harness=self,
                        current_messages=derived_msgs,
                        final_text=extracted_text or "",
                        stage_name=audit_stage_name,
                        stage_symbol=None,
                        turns=turns,
                        effective_max_turns=effective_max_turns,
                        called_tools=called_tools,
                        unpersisted_validation_failures=unpersisted_validation_failures,
                        turn_state=turn_state,
                        tool_calls_made=tool_calls_made,
                        emergency_recovery_turns_used=0,
                        max_emergency_recovery_turns=1,
                    )
                    if not stop_verdict.can_break and turns < effective_max_turns:
                        for new_msg in derived_msgs[pre_audit_len:]:
                            role = new_msg.get("role", "user")
                            evt_type = "user/message" if role == "user" else "assistant/message"
                            active_surface.append_event(
                                event_type=evt_type,
                                message=new_msg,
                                surface_op="append",
                            )
                        active_surface.append_event(
                            event_type="turn/end",
                            metadata={"turn": turns, "steps": total_steps, "status": "stop_gate_nudge"},
                        )
                        continue
                    final_text = stop_verdict.final_text or final_text

                    from monika.application.agent.harness.anti_slop_gate import AntiSlopQualityGate

                    if final_text and not slop_retry_done and turns < effective_max_turns:
                        slop_verdict = AntiSlopQualityGate.evaluate(
                            final_text,
                            stage_name=stage_name,
                            require_quantitative_grounding=(self.domain_profile == "trading"),
                            forbid_emojis=(self.domain_profile in ("trading", "coding")),
                        )
                        if not slop_verdict.passed:
                            slop_retry_done = True
                            active_surface.append_event(
                                event_type="user/message",
                                message={
                                    "role": "user",
                                    "content": (
                                        f"<system-reminder type='quality-gate'>"
                                        f"Output rejected by AntiSlopQualityGate ({'; '.join(slop_verdict.violations)}). "
                                        "Provide a grounded, concise, complete answer without placeholders or filler."
                                        "</system-reminder>"
                                    ),
                                },
                                surface_op="append",
                            )
                            active_surface.append_event(
                                event_type="turn/end",
                                metadata={"turn": turns, "steps": total_steps, "status": "quality_retry"},
                            )
                            continue
                    final_text = AntiSlopQualityGate.sanitize_surface_slop(final_text)

                    active_surface.append_event(
                        event_type="turn/end",
                        metadata={"turn": turns, "steps": total_steps, "status": "completed"},
                    )
                    break

                # Execute emitted tool calls using OrderedToolScheduler with Anti-Orphan guarantees and Financial Shielding
                recovery = ToolCallRecovery()
                recovery.register_assistant_tool_calls(tool_calls)

                tool_start_time = time.monotonic()
                try:
                    scheduler = OrderedToolScheduler(
                        max_parallel_tool_calls=effective_parallel_calls,
                    )
                    raw_planned = [
                        PlannedToolCall(
                            call_id=tc["id"],
                            name=tc["name"],
                            arguments=tc.get("input", {}),
                            is_concurrency_safe=self._is_tool_concurrency_safe(tc["name"]),
                        )
                        for tc in tool_calls
                    ]
                    planned_calls = self._detect_intra_batch_dependencies(raw_planned)

                    async def _execute_single_call(call: PlannedToolCall) -> ToolCallOutcome:
                        recovery.mark_dispatched(call.call_id)
                        outcome = await self._execute_tool_with_financial_shield(
                            call_id=call.call_id,
                            tool_name=call.name,
                            arguments=call.arguments,
                            session=session,
                            interrupted_tracker=interrupted_tools,
                        )
                        recovery.mark_completed(call.call_id)
                        return outcome

                    outcomes = await scheduler.execute_batch(
                        calls=planned_calls,
                        execute_fn=_execute_single_call,
                    )

                    for outcome in outcomes:
                        tool_calls_made += 1
                        called_tools.add(outcome.name)
                        stall_guard.record_call(outcome.name, outcome.content, turn_idx=turns)
                        self.verification_ledger.record_tool_execution(
                            outcome.name,
                            {},
                            {"content": outcome.content},
                        )
                        active_surface.append_event(
                            event_type="tool/result",
                            message={
                                "role": "tool",
                                "tool_call_id": outcome.call_id,
                                "content": outcome.content,
                            },
                            surface_op="append",
                        )

                    is_stalled, should_abort, stall_reason = stall_guard.check_stall()
                    if should_abort:
                        error_msg = f"StallGuard aborted loop: {stall_reason}"
                        break
                    if is_stalled and stall_reminders_sent < 3:
                        stall_reminders_sent += 1
                        active_surface.append_event(
                            event_type="user/message",
                            message={
                                "role": "user",
                                "content": (
                                    f"<system-reminder type='repeat-tool-reminder' count='{stall_reminders_sent}/3'>"
                                    f"{stall_reason or 'Repeated tool calls without progress. Change approach or conclude.'}"
                                    "</system-reminder>"
                                ),
                            },
                            surface_op="append",
                        )
                    elif is_stalled and stall_reminders_sent >= 3:
                        error_msg = f"StallGuard blocked no-progress loop after 3 reminders: {stall_reason}"
                        break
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
                    active_surface.append_event(
                        event_type="turn/end",
                        metadata={
                            "turn": turns,
                            "steps": total_steps,
                            "status": "cancelled",
                            "interrupted": len(interrupted_tools),
                        },
                    )
                    raise
                except Exception as tool_ex:
                    logger.error(f"[UnifiedAgentLoop] Tool batch failed on turn {turns} step {total_steps}: {tool_ex}")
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

            if turns >= effective_max_turns or total_steps >= effective_max_steps:
                active_surface.append_event(
                    event_type="turn/end",
                    metadata={"turn": turns, "steps": total_steps, "status": "max_steps"},
                )

        except asyncio.CancelledError:
            logger.warning(f"[UnifiedAgentLoop] Turn loop cancelled on turn {turns}.")
            error_msg = "Execution cancelled."
            raise
        finally:
            if state is not None and hasattr(state, "mark_idle"):
                state.mark_idle()
            # Financial Reconciler Hook: If any protected broker tool was interrupted, invoke reconciliation
            if interrupted_tools and self.order_reconciler is not None:
                try:
                    logger.info("[UnifiedAgentLoop] Invoking broker reconciliation following in-flight interruption.")
                    if hasattr(self.order_reconciler, "reconcile_once"):
                        await self.order_reconciler.reconcile_once()
                except Exception as rec_err:
                    logger.critical(f"[UnifiedAgentLoop] Emergency broker reconciliation failed: {rec_err}")

        # Use CanonicalUsage step-accumulated cost
        cost_usd = turn_cost_usd

        if state is not None:
            state.step_count = total_steps
            state.turn_cost_usd = turn_cost_usd
        final_context = active_surface.derive_messages(include_system=True)
        is_success = error_msg is None

        return AgentExecutionResult(
            success=is_success,
            final_text=final_text,
            tool_calls_made=tool_calls_made,
            turns=turns,
            steps=total_steps,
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

    async def run_agent_from_messages(
        self,
        session: Optional[AsyncSession],
        system_prompt: str,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        max_turns: Optional[int] = None,
        max_steps_per_turn: Optional[int] = None,
        stage_name: str = "general",
        timeout_seconds: Optional[float] = None,
        **kwargs: Any,
    ) -> AgentExecutionResult:
        """Compatibility wrapper routing legacy AgentHarness callers onto UnifiedAgentLoop."""
        return await self.run_loop(
            session=session,
            system_prompt=system_prompt,
            messages=messages,
            tools=tools,
            max_turns=max_turns,
            max_steps_per_turn=max_steps_per_turn,
            stage_name=stage_name,
            timeout_seconds=timeout_seconds,
            surface=kwargs.get("surface"),
            steering_queue=kwargs.get("steering_queue"),
            max_turn_cost_usd=kwargs.get("max_turn_cost_usd"),
            max_turn_wall_clock_seconds=kwargs.get("max_turn_wall_clock_seconds"),
            max_parallel_tool_calls=kwargs.get("max_parallel_tool_calls"),
            state=kwargs.get("state"),
        )
